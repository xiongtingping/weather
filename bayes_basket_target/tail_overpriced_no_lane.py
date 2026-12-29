"""Dual-Model + Bayesian-Posterior Thermodynamic Overpriced-Bucket NO-Buy Lane (``tail_overpriced_no``).

Supports both:
  1. ``selection_mode = "legacy_v1"`` (2026-12-11 Tier-A dual-model prototype, backwards-compatible).
  2. ``selection_mode = "zero_magic_w3"`` (2026-12-29 User-Approved Scheme W3 High-Win-Rate 5-Order Canary):
     - Full 4.0U flat stake / 4.50U leg ceiling (``NO_ask <= 0.85``, ``spread <= 0.10``).
     - Strict zero-conflict station-day complement (``station_day_complement = True``): yields completely
       whenever ``obs_vs_fc_shift`` or ``seb_edge_stop`` has entered or holds an in-flight YES order on
       ``(station_id, event_date)``, and executes strictly AFTER all YES lanes in every cycle.
     - 0-magic Model x Market Bayes Product Posterior ``pi_Bayes(k) propto P1(k) * q_mid(k)`` combined with
       Half-Kelly compound falsification: ``p_yes_eff = max(P1(k), P_seb(k), pi_Bayes(k)) <= 0.5 * f_K (0.14)``,
       plus ``forbid_mkt_mode = True`` and ``forbid_upper_open_bucket = True``.
     - 0-magic Thermodynamic Running-Max Ratchet (``warm_side_guard = "cold_or_locked"``):
       cold-side buckets (``k < p1_mode_idx``) allowed at ``tau >= 0.25`` (or overnight locked);
       warm-side buckets (``k > p1_mode_idx``) allowed ONLY after diurnal peak is physically locked/cooled
       (``p_peak_locked >= 1 - f_K`` or ``cooling_from_peak_c >= max(0.15, sigma_fut_eff_c)``).
     - Continuous Kelly net-EV gate with normalized Shannon entropy brake ``c_H = 0.025``, causal 60m YES
       surge brake ``no_drop_60m``, post-5-share-rounding net EV check, and ``0.999`` recycle friction.
     - Hard live canary order latch ``max_live_filled_orders_cap`` (set to ``5`` for live canary test).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo

from . import lane_orders
from .certain_win_recycle import _registry_rows
from .contracts import content_sha256
from .exit_orders import Transport
from .lane_common import (
    DEFAULT_MIN_ORDER_SHARES,
    DEPTH_HEADROOM_FRACTION,
    MIN_MARKETABLE_NOTIONAL_USDC,
    PAUSE_FLAG_PATH,
    _book,
    _cash_refusal,
    _levels,
    _sendable_shares,
    _ws_manifest_root,
    canonical_observation_freshness_refusal,
    open_buy_orders_on_station_day,
    settle_stuck_lane_cycles,
    taker_fee_usdc,
    yes_quote,
)
from .lane_orders import send_lane_buy
from .live_station_scope import admission as live_station_admission
from .obs_vs_fc_shift_lane import _active_v10_scopes, _finite_float
from .seb_edge_stop_lane import (
    CERTAIN_WIN_RECYCLE_FRICTION_PER_SHARE,
    _is_fok_unfilled_refusal,
    _latest_seb_physical_inputs,
    _normalize_inputs_belief,
    _table_exists,
)
from .settlement_time import hours_to_settlement
from .strategy_lanes import (
    LANE_OBS_VS_FC_SHIFT,
    LANE_SEB_EDGE_STOP,
    LANE_TAIL_OVERPRICED_NO,
    TAIL_OVERPRICED_NO_DEFAULT_SETTINGS,
    lane_settings,
    resolve_kelly_leg_sizing,
)

LANE = LANE_TAIL_OVERPRICED_NO
STRATEGY_ID = "bayes_basket_target_v1"
SCHEMA = "tail_overpriced_no_lane_plan_v1"
RULE = "tail_overpriced_no_tier_a_v1"
RULE_VERSION = "tail_overpriced_no_tier_a_v1"
W3_RULE_VERSION = "tail_overpriced_no_w3_therm_lock_bayes_v1"
SELECTION_MODE_LEGACY = "legacy_v1"
SELECTION_MODE_W3 = "zero_magic_w3"
EXECUTION_CANDIDATE = "TAKER_FOK"
EVALUATION_TABLE = "tail_overpriced_no_lane_evaluation"
INTENT_PREFIX = "tailno"
TITLE = "双模证伪NO线"


def _utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _z(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def ensure_lane_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {EVALUATION_TABLE} (
            evaluation_id TEXT PRIMARY KEY,
            lane TEXT NOT NULL,
            station_id TEXT NOT NULL,
            event_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            evaluated_at_utc TEXT NOT NULL,
            local_time TEXT,
            local_hour INTEGER,
            evidence_hour INTEGER,
            rule_version TEXT NOT NULL,
            posterior_version TEXT,
            settlement_timezone TEXT,
            hours_to_settlement REAL,
            evidence_mode TEXT,
            satellite_source_mode TEXT,
            p0_root_checkpoint_id TEXT,
            model_envelope_id TEXT,
            model_decision_at_utc TEXT,
            p1_prob REAL,
            p_seb REAL,
            max_model_prob REAL,
            yes_bid REAL,
            yes_ask REAL,
            spread REAL,
            no_price REAL,
            no_edge REAL,
            bid_depth_shares REAL,
            no_depth_usdc REAL,
            snapshot_id TEXT,
            book_source TEXT,
            book_observed_at TEXT,
            book_age_seconds REAL,
            price REAL,
            shares REAL,
            cost_usdc REAL,
            fee_usdc_est REAL,
            refusal TEXT,
            order_intent_id TEXT,
            sent INTEGER NOT NULL DEFAULT 0,
            filled_shares REAL NOT NULL DEFAULT 0.0,
            send_json TEXT,
            features_json TEXT
        )
        """
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_{EVALUATION_TABLE}_scope"
        f" ON {EVALUATION_TABLE}(lane, station_id, event_date, evaluated_at_utc)"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_{EVALUATION_TABLE}_intent"
        f" ON {EVALUATION_TABLE}(order_intent_id)"
    )


def _record(conn: sqlite3.Connection, row: Mapping[str, Any]) -> dict[str, Any]:
    body = dict(row)
    body["lane"] = LANE
    body.setdefault("side", "NO")
    body.setdefault("sent", 0)
    body.setdefault("filled_shares", 0.0)
    ev_id = str(
        body.get("evaluation_id")
        or f"{INTENT_PREFIX}_eval_"
        + content_sha256(
            {
                "st": body.get("station_id"),
                "d": body.get("event_date"),
                "b": body.get("bucket"),
                "at": body.get("evaluated_at_utc"),
                "ref": body.get("refusal"),
                "oid": body.get("order_intent_id"),
            }
        )[:28]
    )
    body["evaluation_id"] = ev_id
    cols = (
        "evaluation_id", "lane", "station_id", "event_date", "bucket", "side",
        "evaluated_at_utc", "local_time", "local_hour", "evidence_hour",
        "rule_version", "posterior_version", "settlement_timezone", "hours_to_settlement",
        "evidence_mode", "satellite_source_mode", "p0_root_checkpoint_id",
        "model_envelope_id", "model_decision_at_utc",
        "p1_prob", "p_seb", "max_model_prob",
        "yes_bid", "yes_ask", "spread", "no_price", "no_edge",
        "bid_depth_shares", "no_depth_usdc",
        "snapshot_id", "book_source", "book_observed_at", "book_age_seconds",
        "price", "shares", "cost_usdc", "fee_usdc_est",
        "refusal", "order_intent_id", "sent", "filled_shares", "send_json", "features_json",
    )
    qmarks = ",".join("?" for _ in cols)
    conn.execute(
        f"INSERT OR REPLACE INTO {EVALUATION_TABLE} ({','.join(cols)}) VALUES ({qmarks})",
        tuple(body.get(c) for c in cols),
    )
    return body


def lane_cost_today(
    conn: sqlite3.Connection,
    *,
    now_utc: str,
    event_date: str | None = None,
) -> float:
    if not _table_exists(conn, EVALUATION_TABLE):
        return 0.0
    day = str(event_date).strip() if event_date else _utc(now_utc).date().isoformat()
    row = conn.execute(
        f"SELECT COALESCE(SUM(CASE"
        f"  WHEN filled_shares > 0 THEN"
        f"    (CASE"
        f"       WHEN COALESCE(json_extract(send_json, '$.matched_notional_usdc'), 0.0) > 0.0 THEN"
        f"         CASE WHEN COALESCE(cost_usdc, 0.0) > 0.0"
        f"              THEN MIN(CAST(json_extract(send_json, '$.matched_notional_usdc') AS REAL), cost_usdc)"
        f"              ELSE CAST(json_extract(send_json, '$.matched_notional_usdc') AS REAL) END"
        f"       WHEN COALESCE(cost_usdc, 0.0) > 0.0 THEN MIN(filled_shares * price, cost_usdc)"
        f"       ELSE filled_shares * price"
        f"     END) + COALESCE(fee_usdc_est, 0)"
        f"  WHEN json_extract(send_json, '$.event_type') IN ('EXPIRED','CANCELLED','REJECTED','FAILED') THEN 0"
        f"  ELSE COALESCE(cost_usdc, 0) + COALESCE(fee_usdc_est, 0) END), 0)"
        f" FROM {EVALUATION_TABLE} WHERE lane=? AND sent=1 AND event_date=?",
        (LANE, day),
    ).fetchone()
    return float(row[0] or 0.0)


def count_live_canary_no_orders(
    conn: sqlite3.Connection,
    *,
    since_utc: str | None = None,
) -> dict[str, int]:
    """Count live ``tail_overpriced_no`` filled and in-flight orders for hard canary capping.

    Takes the maximum across ``basket_target_order_intents`` (canonical exchange ledger) and
    ``tail_overpriced_no_lane_evaluation`` so neither ledger can ever undercount. Unfilled
    FOK kills (``failed`` / ``cancelled`` with ``filled_shares == 0``) do not consume a filled
    test slot, while any ``filled`` OR non-terminal in-flight order counts immediately.
    """
    since_s = str(since_utc or "").strip()
    intent_filled_ids: set[str] = set()
    intent_inflight_ids: set[str] = set()
    if _table_exists(conn, "basket_target_order_intents"):
        has_rec = _table_exists(conn, "basket_target_order_reconciliations")
        rec_join = (
            " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id = i.order_intent_id"
            if has_rec
            else ""
        )
        rec_fill_col = "COALESCE(r.filled_size, 0.0)" if has_rec else "0.0"
        where_since = " AND i.created_at >= ?" if since_s else ""
        params: tuple[Any, ...] = (LANE, f"{INTENT_PREFIX}_%", since_s) if since_s else (LANE, f"{INTENT_PREFIX}_%")
        rows = conn.execute(
            f"SELECT i.order_intent_id, i.state, {rec_fill_col}"
            f" FROM basket_target_order_intents i"
            f"{rec_join}"
            f" WHERE i.order_action='BUY' AND UPPER(i.side)='NO'"
            f"   AND (COALESCE(json_extract(i.intent_json, '$.lane'), '') = ? OR i.order_intent_id LIKE ?)"
            f"{where_since}",
            params,
        ).fetchall()
        for oid, st_raw, f_sz in rows:
            oid_s = str(oid or "")
            st_s = str(st_raw or "").strip().lower()
            if st_s == "filled" or float(f_sz or 0.0) > 0.0:
                intent_filled_ids.add(oid_s)
            elif st_s not in {"failed", "cancelled"}:
                intent_inflight_ids.add(oid_s)

    eval_filled = 0
    if _table_exists(conn, EVALUATION_TABLE):
        if since_s:
            row = conn.execute(
                f"SELECT COUNT(*) FROM {EVALUATION_TABLE}"
                f" WHERE lane=? AND filled_shares > 0 AND evaluated_at_utc >= ?",
                (LANE, since_s),
            ).fetchone()
        else:
            row = conn.execute(
                f"SELECT COUNT(*) FROM {EVALUATION_TABLE} WHERE lane=? AND filled_shares > 0",
                (LANE,),
            ).fetchone()
        eval_filled = int((row[0] if row else 0) or 0)

    filled_cnt = max(len(intent_filled_ids), eval_filled)
    inflight_cnt = len(intent_inflight_ids - intent_filled_ids)
    return {
        "filled": filled_cnt,
        "inflight": inflight_cnt,
        "active_total": filled_cnt + inflight_cnt,
    }


def _own_yes_held_buckets(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    include_exited_station_day_entries: bool = False,
) -> set[str]:
    """Buckets held or entered on the YES side by our own active YES lanes on ``(station_id, event_date)``."""
    held: set[str] = set()
    yes_lanes = {LANE_OBS_VS_FC_SHIFT, LANE_SEB_EDGE_STOP}
    if _table_exists(conn, "basket_target_order_intents") and _table_exists(conn, "auto_trade_decisions"):
        has_rec = _table_exists(conn, "basket_target_order_reconciliations")
        rec_join = (
            " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id = i.order_intent_id"
            if has_rec
            else ""
        )
        filled_expr = (
            "(i.state = 'filled' OR COALESCE(r.filled_size, 0.0) > 0.0"
            " OR i.state NOT IN ('failed','cancelled'))"
            if has_rec
            else "(i.state NOT IN ('failed','cancelled'))"
        )
        rows = conn.execute(
            f"SELECT i.bucket, i.decision_id, json_extract(i.intent_json, '$.lane')"
            f" FROM basket_target_order_intents i"
            f" JOIN auto_trade_decisions d ON d.decision_id = i.decision_id"
            f"{rec_join}"
            f" WHERE d.station_id=? AND d.event_date=? AND i.order_action='BUY' AND UPPER(i.side)='YES'"
            f" AND {filled_expr}",
            (station_id, event_date),
        ).fetchall()
        for bkt, dec_id, json_lane in rows:
            ln = str(json_lane or "").strip()
            if not ln:
                dec_s = str(dec_id or "")
                for cand in yes_lanes:
                    if dec_s.startswith(f"{cand}_decision_"):
                        ln = cand
                        break
            if ln in yes_lanes and bkt:
                held.add(str(bkt))
    if _table_exists(conn, "obs_vs_fc_shift_lane_evaluation"):
        for (bkt,) in conn.execute(
            "SELECT DISTINCT bucket FROM obs_vs_fc_shift_lane_evaluation"
            " WHERE lane=? AND station_id=? AND event_date=? AND shadow_control=0 AND filled_shares > 0",
            (LANE_OBS_VS_FC_SHIFT, station_id, event_date),
        ).fetchall():
            if bkt:
                held.add(str(bkt))
    if _table_exists(conn, "seb_edge_stop_lane_evaluation"):
        bought: dict[str, float] = {}
        sold: dict[str, float] = {}
        for act, bkt, f_sh in conn.execute(
            "SELECT action, bucket, COALESCE(filled_shares, 0.0)"
            " FROM seb_edge_stop_lane_evaluation"
            " WHERE lane=? AND station_id=? AND event_date=?",
            (LANE_SEB_EDGE_STOP, station_id, event_date),
        ).fetchall():
            b_s = str(bkt or "").strip()
            act_s = str(act or "BUY").strip().upper()
            sh = float(f_sh or 0.0)
            if not b_s or sh <= 0.0:
                continue
            if act_s == "BUY":
                bought[b_s] = bought.get(b_s, 0.0) + sh
                if include_exited_station_day_entries:
                    held.add(b_s)
            elif act_s in {"SELL_STOP", "SELL_TP"}:
                sold[b_s] = sold.get(b_s, 0.0) + sh
        if not include_exited_station_day_entries:
            for b_s, b_sh in bought.items():
                if b_sh - sold.get(b_s, 0.0) >= DEFAULT_MIN_ORDER_SHARES - 1e-6:
                    held.add(b_s)
    return held


def _own_yes_recently_attempting(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    now_utc: str,
    window_seconds: float = 360.0,
) -> bool:
    """True when an active YES lane attempted a BUY YES order on ``(station_id, event_date)``
    within ``window_seconds`` (e.g. during FOK unfilled retries), so NO yields instead of
    queue-jumping into the station-day while YES is actively retrying.
    """
    if float(window_seconds) <= 0.0:
        return False
    now_dt = _utc(now_utc)
    cutoff_z = _z(now_dt - timedelta(seconds=float(window_seconds)))
    yes_lanes = {LANE_OBS_VS_FC_SHIFT, LANE_SEB_EDGE_STOP}
    if _table_exists(conn, "basket_target_order_intents") and _table_exists(conn, "auto_trade_decisions"):
        rows = conn.execute(
            "SELECT i.decision_id, json_extract(i.intent_json, '$.lane')"
            " FROM basket_target_order_intents i"
            " JOIN auto_trade_decisions d ON d.decision_id = i.decision_id"
            " WHERE d.station_id=? AND d.event_date=? AND i.order_action='BUY' AND UPPER(i.side)='YES'"
            "   AND i.created_at >= ?",
            (station_id, event_date, cutoff_z),
        ).fetchall()
        for dec_id, json_lane in rows:
            ln = str(json_lane or "").strip()
            if not ln:
                dec_s = str(dec_id or "")
                for cand in yes_lanes:
                    if dec_s.startswith(f"{cand}_decision_"):
                        ln = cand
                        break
            if ln in yes_lanes:
                return True
    if _table_exists(conn, "seb_edge_stop_lane_evaluation"):
        try:
            row = conn.execute(
                "SELECT 1 FROM seb_edge_stop_lane_evaluation"
                " WHERE lane=? AND station_id=? AND event_date=?"
                "   AND COALESCE(UPPER(action), 'BUY')='BUY'"
                "   AND (sent=1 OR order_intent_id IS NOT NULL)"
                "   AND evaluated_at_utc >= ? LIMIT 1",
                (LANE_SEB_EDGE_STOP, station_id, event_date, cutoff_z),
            ).fetchone()
            if row is not None:
                return True
        except sqlite3.OperationalError:
            pass
    if _table_exists(conn, "obs_vs_fc_shift_lane_evaluation"):
        try:
            row = conn.execute(
                "SELECT 1 FROM obs_vs_fc_shift_lane_evaluation"
                " WHERE lane=? AND station_id=? AND event_date=? AND shadow_control=0"
                "   AND (sent=1 OR order_intent_id IS NOT NULL)"
                "   AND evaluated_at_utc >= ? LIMIT 1",
                (LANE_OBS_VS_FC_SHIFT, station_id, event_date, cutoff_z),
            ).fetchone()
            if row is not None:
                return True
        except sqlite3.OperationalError:
            pass
    return False


def _history(conn: sqlite3.Connection, station_id: str, event_date: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "entries_filled": 0,
        "held_buckets": set(),
        "sends_by_bucket": {},
        "orders_by_bucket": {},
        "unsent_at_by_bucket": {},
        "fok_unfilled_at_by_bucket": {},
        "refusals_by_key": set(),
    }
    if not _table_exists(conn, EVALUATION_TABLE):
        return out
    rows = conn.execute(
        f"SELECT bucket, evidence_hour, evaluated_at_utc, sent, filled_shares, refusal, order_intent_id"
        f" FROM {EVALUATION_TABLE} WHERE lane=? AND station_id=? AND event_date=?"
        f" ORDER BY evaluated_at_utc ASC",
        (LANE, station_id, event_date),
    ).fetchall()
    for bkt, ev_h, at_utc, sent, filled, refusal, intent_id in rows:
        b = str(bkt or "")
        if float(filled or 0.0) > 0.0:
            out["entries_filled"] += 1
            if b:
                out["held_buckets"].add(b)
        if int(sent or 0) == 1:
            out["orders_by_bucket"][b] = out["orders_by_bucket"].get(b, 0) + 1
            if float(filled or 0.0) <= 0.0 and _is_fok_unfilled_refusal(refusal):
                out["fok_unfilled_at_by_bucket"][b] = str(at_utc or "")
            else:
                out["sends_by_bucket"][b] = out["sends_by_bucket"].get(b, 0) + 1
        elif intent_id:
            out["unsent_at_by_bucket"][b] = str(at_utc or "")
        if refusal:
            out["refusals_by_key"].add((ev_h, b, str(refusal).split(":", 1)[0]))
    return out


def _no_depth_at_limit(book_row: Mapping[str, Any] | None, *, no_limit_price: float) -> tuple[float, float]:
    """Return ``(shares, no_usdc)`` available to BUY NO at ``<= no_limit_price`` from YES ``bid_levels``."""
    bids = _levels((book_row or {}).get("bid_levels"))
    if not bids:
        return 0.0, 0.0
    min_yes_bid = round(1.0 - float(no_limit_price), 6)
    d_shares = sum(sh for bp, sh in bids if bp >= min_yes_bid - 1e-9)
    return round(d_shares, 6), round(d_shares * float(no_limit_price), 6)


def size_no_taker_take(
    book_row: Mapping[str, Any] | None,
    target_stake_usdc: float,
    *,
    hard_cap_usdc: float,
    tick_size: Any,
    min_shares: float = DEFAULT_MIN_ORDER_SHARES,
    walk_ticks: int = 1,
    min_bid_depth_shares: float = 5.0,
    min_no_depth_usdc: float = 2.0,
    max_no_price_cap: float = 0.90,
) -> dict[str, Any]:
    """Size a single-bucket FOK BUY NO honoring real YES ``bid_levels`` depth & hard notional cap.

    Prefers 0-tick top-of-book execution (``1 - best_yes_bid``) whenever top-of-book satisfies
    minimum shares & depth; walks up to ``walk_ticks`` only if needed.
    """
    out: dict[str, Any] = {
        "limit_price": None,
        "shares": None,
        "cost_usdc": None,
        "yes_bid": None,
        "yes_ask": None,
        "bid_depth_shares": None,
        "no_depth_usdc": None,
        "refusal": None,
    }
    q = yes_quote(book_row)
    best_bid = q.get("bid")
    best_ask = q.get("ask")
    out["yes_bid"] = best_bid
    out["yes_ask"] = best_ask
    if best_bid is None or not (0.0 < float(best_bid) < 1.0):
        out["refusal"] = "no_yes_bid"
        return out
    best_no_ask = round(1.0 - float(best_bid), 6)
    tick = _finite_float(tick_size)
    step = (max(tick, 0.01) if tick < 0.01 else tick) if (tick is not None and tick > 0.0) else 0.01
    hard_cap = float(hard_cap_usdc)
    eff_target = min(float(target_stake_usdc), hard_cap)

    def _try_no_price(no_px: float) -> tuple[float | None, float, float, str | None]:
        if no_px > float(max_no_price_cap) + 1e-9 or not (0.01 <= no_px <= 0.99):
            return None, 0.0, 0.0, f"no_price_above_cap:{no_px:.3f}>{float(max_no_price_cap):.3f}"
        d_sh, d_usd = _no_depth_at_limit(book_row, no_limit_price=no_px)
        if d_sh < float(min_bid_depth_shares) - 1e-9:
            return None, d_sh, d_usd, f"thin_bid_depth_shares:{d_sh:.2f}<{float(min_bid_depth_shares):.2f}"
        if d_usd < float(min_no_depth_usdc) - 1e-9:
            return None, d_sh, d_usd, f"thin_no_depth_usdc:{d_usd:.2f}<{float(min_no_depth_usdc):.2f}"
        min_notional_sh = float(math.ceil(MIN_MARKETABLE_NOTIONAL_USDC / no_px - 1e-12))
        min_venue_sh = max(float(min_shares), min_notional_sh)
        if round(min_venue_sh * no_px, 6) > hard_cap + 1e-9:
            return None, d_sh, d_usd, f"above_leg_notional_cap:{min_venue_sh * no_px:.2f}>{hard_cap:.2f}"
        desired_sh = min(max(min_venue_sh, eff_target / no_px), hard_cap / no_px)
        usable = min(d_sh * DEPTH_HEADROOM_FRACTION, d_sh - 1.0)
        afford_sh = min(desired_sh, max(usable, 0.0))
        sh = _sendable_shares(no_px, afford_sh)
        if sh is None or sh < float(min_shares):
            return None, d_sh, d_usd, f"thin_no_usable:{d_sh:.2f}"
        cost_v = round(no_px * float(sh), 6)
        if cost_v < MIN_MARKETABLE_NOTIONAL_USDC - 1e-9:
            return None, d_sh, d_usd, f"below_min_notional:{cost_v:.2f}"
        if cost_v > hard_cap + 1e-9:
            return None, d_sh, d_usd, f"above_leg_notional_cap:{cost_v:.2f}>{hard_cap:.2f}"
        return float(sh), d_sh, d_usd, None

    cand_px = best_no_ask
    sh, d_sh, d_usd, ref = _try_no_price(cand_px)
    if ref is not None and int(walk_ticks) > 0:
        for stp in range(1, int(walk_ticks) + 1):
            w_px = round(best_no_ask + stp * step, 6)
            if w_px > float(max_no_price_cap) + 1e-9 or w_px >= 1.0:
                break
            w_sh, w_dsh, w_dusd, w_ref = _try_no_price(w_px)
            cand_px, sh, d_sh, d_usd, ref = w_px, w_sh, w_dsh, w_dusd, w_ref
            if ref is None:
                break

    out["bid_depth_shares"] = d_sh
    out["no_depth_usdc"] = d_usd
    if ref is not None or sh is None:
        out["refusal"] = ref or "thin_no_usable"
        return out
    out["limit_price"] = cand_px
    out["shares"] = float(sh)
    out["cost_usdc"] = round(cand_px * float(sh), 6)
    return out


def _normalized_shannon_entropy(
    ordered_buckets: Sequence[str],
    p1_probabilities: Mapping[str, float],
    hard_ex_set: set[str],
) -> float:
    live_ps = [
        max(0.0, float(_finite_float(p1_probabilities.get(str(b))) or 0.0))
        for b in ordered_buckets
        if str(b) not in hard_ex_set
    ]
    n_live = len(live_ps)
    if n_live <= 1:
        return 0.0
    s = sum(live_ps)
    if s <= 1e-12:
        return 0.0
    h = 0.0
    for pv in live_ps:
        q = pv / s
        if q > 1e-15:
            h -= q * math.log(q)
    return min(1.0, max(0.0, h / math.log(float(n_live))))


def _is_upper_open_bucket(
    idx: int,
    n_buckets: int,
    geometry: Mapping[str, Any] | None,
    bucket_label: str,
) -> bool:
    if idx != n_buckets - 1:
        return False
    lbl = str(bucket_label or "").lower()
    if "or higher" in lbl or ">=" in lbl or "≥" in lbl or "+" in lbl:
        return True
    if isinstance(geometry, Mapping):
        uppers = geometry.get("upper") or geometry.get("uppers")
        if isinstance(uppers, Sequence) and idx < len(uppers):
            u = uppers[idx]
            if u is None or (isinstance(u, (int, float)) and not math.isfinite(float(u))):
                return True
            return False
    return True


def _compute_bayes_posterior_and_mkt_mode(
    *,
    ordered_buckets: Sequence[str],
    p1_probabilities: Mapping[str, float],
    by_bucket: Mapping[str, Mapping[str, Any]],
    live_idxs: Sequence[int],
    max_spread_cap: float = 0.10,
) -> tuple[list[float], int | None]:
    K = len(ordered_buckets)
    sp_cap = max(0.01, float(max_spread_cap))
    mids = [0.0] * K
    mkt_mode_idx: int | None = None
    best_bid_backed_mid = -1.0
    fallback_mode_idx: int | None = None
    best_fallback_mid = -1.0
    for i in live_idxs:
        b = str(ordered_buckets[i])
        brow = by_bucket.get(b)
        q = yes_quote(brow)
        yb, ya = q.get("bid"), q.get("ask")
        tk = _finite_float((brow or {}).get("price_tick_size")) or 0.01
        floor_q = 0.5 * float(tk)
        has_bid = yb is not None and math.isfinite(float(yb)) and float(yb) > 0.0
        has_ask = ya is not None and math.isfinite(float(ya)) and float(ya) > 0.0
        if has_bid and has_ask:
            yb_f = float(yb)
            eff_ya = min(float(ya), min(1.0, max(yb_f, yb_f + sp_cap)))
            m = max(floor_q, 0.5 * (yb_f + eff_ya))
        elif has_bid:
            m = max(floor_q, float(yb))
        elif has_ask:
            # Unquoted bid side (`bid=None, ask=0.98`): cap effective ask at `sp_cap` so zombie asks never fake mid=0.49
            m = max(floor_q, 0.5 * min(float(ya), sp_cap))
        else:
            m = floor_q
        mids[i] = m
        if has_bid and m > best_bid_backed_mid + 1e-12:
            best_bid_backed_mid = m
            mkt_mode_idx = i
        if m > best_fallback_mid + 1e-12:
            best_fallback_mid = m
            fallback_mode_idx = i
    if mkt_mode_idx is None:
        mkt_mode_idx = fallback_mode_idx
    prods = [0.0] * K
    s_prod = 0.0
    for i in live_idxs:
        p1_v = max(0.0, float(_finite_float(p1_probabilities.get(str(ordered_buckets[i]))) or 0.0))
        pr = p1_v * mids[i]
        prods[i] = pr
        s_prod += pr
    if s_prod <= 1e-12:
        return [
            max(0.0, float(_finite_float(p1_probabilities.get(str(ordered_buckets[i]))) or 0.0))
            for i in range(K)
        ], mkt_mode_idx
    return [prods[i] / s_prod for i in range(K)], mkt_mode_idx


def select_zero_magic_w3_no_candidate(
    *,
    ordered_buckets: Sequence[str],
    p1_probabilities: Mapping[str, float],
    p_seb: Mapping[str, float],
    book_buckets: Sequence[Mapping[str, Any]],
    hard_excluded_buckets: Sequence[str] = (),
    blocked_buckets: Sequence[str] = (),
    geometry: Mapping[str, Any] | None = None,
    tau: float | None = None,
    p_peak_locked: float | None = None,
    post_pk_adv: float | None = None,
    peak_regime: str | None = None,
    cooling_from_peak_c: float | None = None,
    sigma_fut_eff_c: float | None = None,
    cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Zero-magic First-Principles Scheme W3 candidate selector (100% parity with L2 judge)."""
    c = {**TAIL_OVERPRICED_NO_DEFAULT_SETTINGS, **dict(cfg or {})}
    min_tau = float(c.get("min_entry_tau", 0.25))
    c_h = float(c.get("brake_entropy_c", 0.025))
    f_k = float(c.get("steady_min_kelly_f", 0.28))
    kelly_mult = float(c.get("max_yes_prob_kelly_mult", 0.5))
    max_yes_prob_cap = (
        float(c["max_yes_prob_cap"])
        if c.get("max_yes_prob_cap") is not None
        else round(kelly_mult * f_k, 6)
    )
    sp_pen_k = float(c.get("spread_penalty_k", 0.35))
    sp_free = float(c.get("spread_free_allowance", 0.04))
    fk_k = float(c.get("falling_knife_k", 0.35))
    max_no_ask = float(c.get("max_no_ask", 0.85))
    max_sp = float(c.get("max_spread", 0.10))
    use_dual_pseb = bool(c.get("use_dual_pseb", True))
    use_bayes_max = bool(c.get("use_bayes_posterior_max", True))
    forbid_mkt_mode = bool(c.get("forbid_mkt_mode", True))
    forbid_upper_open = bool(c.get("forbid_upper_open_bucket", True))
    warm_guard = str(c.get("warm_side_guard", "cold_or_locked") or "none").strip().lower()

    p_pk = float(p_peak_locked) if p_peak_locked is not None and math.isfinite(float(p_peak_locked)) else 0.0
    post_adv = float(post_pk_adv) if post_pk_adv is not None and math.isfinite(float(post_pk_adv)) else 0.0
    cool_c = float(cooling_from_peak_c) if cooling_from_peak_c is not None and math.isfinite(float(cooling_from_peak_c)) else 0.0
    sig_fut = max(
        0.15,
        float(sigma_fut_eff_c) if sigma_fut_eff_c is not None and math.isfinite(float(sigma_fut_eff_c)) else 0.8,
    )
    is_noct_adv = (
        str(peak_regime or "").strip().upper() == "NOCTURNAL_WARM_ADV"
        or post_adv > 0.05 + 1e-9
    )
    overnight_locked = bool(p_pk >= 0.999 and not is_noct_adv)
    if tau is not None and math.isfinite(float(tau)):
        if float(tau) < min_tau - 1e-9 and not overnight_locked:
            return {"selected": None, "refusal": f"solar_tau_below_min:{float(tau):.3f}<{min_tau:.2f}"}

    is_peak_passed = (not is_noct_adv) and ((p_pk >= (1.0 - f_k) - 1e-9) or (cool_c >= sig_fut - 1e-9))

    hard_set = {str(b) for b in (hard_excluded_buckets or ())}
    blocked_set = {str(b) for b in (blocked_buckets or ())}
    K = len(ordered_buckets)
    live_idxs = [i for i in range(K) if str(ordered_buckets[i]) not in hard_set]
    if not live_idxs:
        return {"selected": None, "refusal": "no_live_buckets"}

    by_bucket = {str(r.get("bucket")): r for r in (book_buckets or ()) if isinstance(r, Mapping)}
    h_norm = _normalized_shannon_entropy(ordered_buckets, p1_probabilities, hard_set)
    p1_mode_idx = max(
        live_idxs,
        key=lambda i: float(_finite_float(p1_probabilities.get(str(ordered_buckets[i]))) or 0.0),
    )
    pi_bayes_vec, mkt_mode_idx = _compute_bayes_posterior_and_mkt_mode(
        ordered_buckets=ordered_buckets,
        p1_probabilities=p1_probabilities,
        by_bucket=by_bucket,
        live_idxs=live_idxs,
        max_spread_cap=max_sp,
    )

    eff_win_payout = 1.0 - float(CERTAIN_WIN_RECYCLE_FRICTION_PER_SHARE)
    best: dict[str, Any] | None = None
    last_reason = "no_qualifying_w3_no"

    for i in live_idxs:
        b = str(ordered_buckets[i])
        if b in blocked_set:
            last_reason = "blocked_own_yes_or_held"
            continue
        if i == p1_mode_idx:
            continue
        if forbid_mkt_mode and mkt_mode_idx is not None and i == mkt_mode_idx:
            last_reason = "forbid_mkt_mode_favorite"
            continue
        if forbid_upper_open and _is_upper_open_bucket(i, K, geometry, b):
            last_reason = "forbid_upper_open_bucket"
            continue

        if i > p1_mode_idx and warm_guard != "none":
            if warm_guard == "cold_only":
                last_reason = "warm_side_forbidden"
                continue
            if warm_guard == "cold_or_locked" and not is_peak_passed:
                last_reason = "warm_side_pre_peak_ratchet"
                continue
            if warm_guard == "cold_or_tau50":
                tau_f = float(tau) if tau is not None and math.isfinite(float(tau)) else 0.0
                if not (is_peak_passed or tau_f >= 0.50 - 1e-9):
                    last_reason = "warm_side_pre_tau50_ratchet"
                    continue

        p1_v = _finite_float(p1_probabilities.get(b))
        ps_v = _finite_float(p_seb.get(b))
        if p1_v is None or ps_v is None:
            continue
        p_model_yes = max(float(p1_v), float(ps_v)) if use_dual_pseb else float(p1_v)
        if p_model_yes > max_yes_prob_cap + 1e-12:
            continue
        pi_b = float(pi_bayes_vec[i])
        p_yes_eff = max(p_model_yes, pi_b) if use_bayes_max else p_model_yes
        if p_yes_eff > max_yes_prob_cap + 1e-12:
            last_reason = "bayes_posterior_above_cap"
            continue

        brow = by_bucket.get(b)
        q = yes_quote(brow)
        yb, ya = q.get("bid"), q.get("ask")
        if yb is None or ya is None:
            last_reason = "missing_two_sided_quote"
            continue
        yb_f, ya_f = float(yb), float(ya)
        sp = round(ya_f - yb_f, 6)
        if sp < -1e-9 or sp > max_sp + 1e-12:
            last_reason = "spread_too_wide"
            continue
        no_ask_top = round(1.0 - yb_f, 6)
        if not (0.01 <= no_ask_top <= max_no_ask + 1e-12):
            last_reason = "no_price_outside_range"
            continue

        p_no_raw = 1.0 - p_yes_eff
        p_no_exec = max(0.0, p_no_raw - c_h * h_norm)
        sp_pen = sp_pen_k * max(0.0, sp - sp_free)
        d60 = max(0.0, float(_finite_float((brow or {}).get("no_drop_60m")) or 0.0))
        fk_pen_top = fk_k * d60 * max(0.0, 1.0 - no_ask_top)

        adj_edge_top = p_no_exec * eff_win_payout - no_ask_top - sp_pen
        req_top = f_k * max(0.0, eff_win_payout - no_ask_top) + fk_pen_top
        if adj_edge_top < req_top - 1e-12:
            last_reason = "no_kelly_edge_below_req"
            continue

        denom_top = max(0.02, eff_win_payout - no_ask_top)
        kelly_score = adj_edge_top / denom_top
        cand = {
            "bucket": b,
            "bucket_idx": i,
            "side_vs_mode": "COLD" if i < p1_mode_idx else "WARM",
            "is_peak_passed": bool(is_peak_passed),
            "p1": round(float(p1_v), 6),
            "p_seb": round(float(ps_v), 6),
            "pi_bayes_yes": round(pi_b, 6),
            "max_model_prob": round(p_yes_eff, 6),
            "p_no_exec": round(p_no_exec, 6),
            "h_norm": round(h_norm, 6),
            "yes_bid": yb_f,
            "yes_ask": ya_f,
            "spread": sp,
            "sp_pen": round(sp_pen, 6),
            "no_drop_60m": round(d60, 6),
            "no_ask_top": no_ask_top,
            "no_edge": round(adj_edge_top, 6),
            "req_edge": round(req_top, 6),
            "kelly_score": round(kelly_score, 6),
            "book_row": brow,
        }
        if best is None or cand["kelly_score"] > best["kelly_score"] + 1e-12:
            best = cand

    return {"selected": best, "refusal": (None if best is not None else last_reason)}


def select_tail_overpriced_no_candidate(
    *,
    ordered_buckets: Sequence[str],
    p1_probabilities: Mapping[str, float],
    p_seb: Mapping[str, float],
    book_buckets: Sequence[Mapping[str, Any]],
    hard_excluded_buckets: Sequence[str] = (),
    blocked_buckets: Sequence[str] = (),
    geometry: Mapping[str, Any] | None = None,
    tau: float | None = None,
    p_peak_locked: float | None = None,
    post_pk_adv: float | None = None,
    peak_regime: str | None = None,
    cooling_from_peak_c: float | None = None,
    sigma_fut_eff_c: float | None = None,
    cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Dispatch to Scheme W3 zero-magic selector or legacy Tier-A selector per ``selection_mode``."""
    c = {**TAIL_OVERPRICED_NO_DEFAULT_SETTINGS, **dict(cfg or {})}
    if str(c.get("selection_mode") or SELECTION_MODE_LEGACY).strip().lower() == SELECTION_MODE_W3:
        return select_zero_magic_w3_no_candidate(
            ordered_buckets=ordered_buckets,
            p1_probabilities=p1_probabilities,
            p_seb=p_seb,
            book_buckets=book_buckets,
            hard_excluded_buckets=hard_excluded_buckets,
            blocked_buckets=blocked_buckets,
            geometry=geometry,
            tau=tau,
            p_peak_locked=p_peak_locked,
            post_pk_adv=post_pk_adv,
            peak_regime=peak_regime,
            cooling_from_peak_c=cooling_from_peak_c,
            sigma_fut_eff_c=sigma_fut_eff_c,
            cfg=c,
        )

    max_p = float(c.get("max_model_prob", 0.10))
    min_bid = float(c.get("min_yes_bid", 0.18))
    max_bid = float(c.get("max_yes_bid", 0.85))
    max_sp = float(c.get("max_spread", 0.12))
    min_no_edge = float(c.get("min_no_edge", 0.06))

    hard_set = {str(b) for b in (hard_excluded_buckets or ())}
    blocked_set = {str(b) for b in (blocked_buckets or ())}
    by_bucket = {str(r.get("bucket")): r for r in (book_buckets or ()) if isinstance(r, Mapping)}

    best: dict[str, Any] | None = None
    last_reason = "no_qualifying_tail_no"
    for bkt in ordered_buckets:
        b = str(bkt)
        if b in hard_set:
            continue
        if b in blocked_set:
            last_reason = "blocked_own_yes_or_held"
            continue
        p1_v = _finite_float(p1_probabilities.get(b))
        ps_v = _finite_float(p_seb.get(b))
        if p1_v is None or ps_v is None:
            continue
        max_mp = max(float(p1_v), float(ps_v))
        if max_mp > max_p + 1e-12:
            continue
        brow = by_bucket.get(b)
        q = yes_quote(brow)
        yb, ya = q.get("bid"), q.get("ask")
        if yb is None or ya is None:
            last_reason = "missing_two_sided_quote"
            continue
        yb_f, ya_f = float(yb), float(ya)
        sp = round(ya_f - yb_f, 6)
        if not (min_bid - 1e-12 <= yb_f <= max_bid + 1e-12):
            last_reason = "yes_bid_outside_range"
            continue
        if sp > max_sp + 1e-12:
            last_reason = "spread_too_wide"
            continue
        no_edge = round(yb_f - max_mp, 6)
        if no_edge < min_no_edge - 1e-12:
            last_reason = "no_edge_below_min"
            continue
        cand = {
            "bucket": b,
            "p1": round(float(p1_v), 6),
            "p_seb": round(float(ps_v), 6),
            "max_model_prob": round(max_mp, 6),
            "yes_bid": yb_f,
            "yes_ask": ya_f,
            "spread": sp,
            "no_ask_top": round(1.0 - yb_f, 6),
            "no_edge": no_edge,
            "kelly_score": no_edge,
            "book_row": brow,
        }
        if best is None or cand["no_edge"] > best["no_edge"] + 1e-12:
            best = cand
    return {"selected": best, "refusal": (None if best is not None else last_reason)}


def _resolve_no_token(
    target_conn: sqlite3.Connection,
    canonical_conn: sqlite3.Connection | None,
    *,
    station_id: str,
    event_date: str,
    bucket: str,
    market_row: Mapping[str, Any],
) -> str:
    raw_json = market_row.get("registry_json")
    if raw_json:
        try:
            parsed = json.loads(str(raw_json))
            nt = str(parsed.get("no_token") or "").strip()
            if nt:
                return nt
        except ValueError:
            pass
    for conn, tbl in (
        (target_conn, "basket_target_market_registry"),
        (canonical_conn, "reported_trajectory_market_registry"),
    ):
        if conn is None or not _table_exists(conn, tbl):
            continue
        try:
            row = conn.execute(
                f"SELECT no_token FROM {tbl} WHERE station_id=? AND event_date=? AND outcome=?"
                f" ORDER BY rowid DESC LIMIT 1",
                (station_id, event_date, bucket),
            ).fetchone()
            if row and row[0]:
                return str(row[0]).strip()
        except sqlite3.Error:
            continue
    return ""


def execute_tail_overpriced_no(
    target_conn: sqlite3.Connection,
    canonical_conn: sqlite3.Connection | None = None,
    *,
    transport: Transport,
    now_utc: str,
    live_submit_authorized: bool,
    settings: Mapping[str, Any] | None = None,
    config_path: Path | str | None = None,
    ws_manifest_path: Path | str | None = None,
    admission: Callable[[str, sqlite3.Connection], Mapping[str, Any]] | None = None,
    pause_flag_path: Path | None = PAUSE_FLAG_PATH,
    only_scopes: set[tuple[str, str]] | None = None,
    read_inputs: Callable[[sqlite3.Connection, str, str, str], tuple[dict[str, Any] | None, str | None]] | None = None,
) -> dict[str, Any]:
    """Plan and execute ``tail_overpriced_no`` FOK BUY NO orders across active scopes."""
    cfg = {
        **TAIL_OVERPRICED_NO_DEFAULT_SETTINGS,
        **(dict(settings) if settings is not None else lane_settings(LANE, config_path)),
    }
    sel_mode = str(cfg.get("selection_mode") or SELECTION_MODE_LEGACY).strip().lower()
    is_w3 = sel_mode == SELECTION_MODE_W3
    active_rule = str(cfg.get("rule") or (W3_RULE_VERSION if is_w3 else RULE))

    out: dict[str, Any] = {
        "schema": "tail_overpriced_no_lane_receipt_v1",
        "lane": LANE,
        "title": TITLE,
        "rule": active_rule,
        "selection_mode": sel_mode,
        "state": "ok",
        "settings": dict(cfg),
        "evaluated": 0,
        "planned": 0,
        "submitted": 0,
        "filled": 0,
        "skipped": {},
        "refusals": [],
        "cycles_settled": 0,
        "receipts": [],
    }
    if cfg.get("enabled") is not True:
        out["state"] = "lane_paused"
        return out
    if pause_flag_path is not None and Path(pause_flag_path).exists():
        out["state"] = "live_paused"
        return out
    if live_submit_authorized and not lane_orders.live_intent_armed():
        out["state"] = "live_intent_disarmed"
        return out

    ensure_lane_schema(target_conn)
    out["cycles_settled"] = settle_stuck_lane_cycles(target_conn)

    # Hard Canary Order Latch (e.g. strictly 5 live orders total)
    canary_cap = max(0, int(cfg.get("max_live_filled_orders_cap") or 0))
    canary_since = str(cfg.get("canary_started_at_utc") or "").strip() or None
    canary_counts = count_live_canary_no_orders(target_conn, since_utc=canary_since)
    out["canary_orders"] = {
        "cap": canary_cap if canary_cap > 0 else None,
        "since_utc": canary_since,
        **canary_counts,
    }
    if canary_cap > 0 and canary_counts["active_total"] >= canary_cap:
        out["state"] = "canary_order_cap_reached"
        return out
    remaining_canary_slots = (
        (canary_cap - canary_counts["active_total"]) if canary_cap > 0 else None
    )

    now = _utc(now_utc)
    lookback = max(0, int(cfg.get("lookback_days", 1)))
    entry_hours = {int(h) for h in (cfg.get("entry_local_hours") or range(10, 18))}
    max_ev_lag = max(0, int(cfg.get("max_evidence_lag_hours", 0)))
    max_model_age = float(cfg.get("max_model_age_seconds", 1800.0))
    max_entries_sd = max(1, int(cfg.get("max_entries_per_station_day", 1)))
    walk_ticks = max(0, int(cfg.get("walk_ticks", 1)))
    fee_rate = float(cfg.get("taker_fee_rate", 0.0))
    fok_retry_sec = max(0.0, float(cfg.get("fok_retry_seconds", 5.0)))
    forbid_own_yes = bool(cfg.get("forbid_own_yes_same_bucket", True))
    sd_complement = bool(cfg.get("station_day_complement", False))
    yes_retry_yield_sec = max(0.0, float(_finite_float(cfg.get("yes_retry_yield_seconds")) or 0.0))
    require_consistent_sat = bool(cfg.get("require_consistent_sat_mode", False))

    dial_stake = float(cfg.get("stake_usdc", 4.0 if is_w3 else 6.0))
    explicit_leg_cap = _finite_float(cfg.get("max_leg_notional_usdc"))
    fallback_leg_cap = max(dial_stake, float(explicit_leg_cap)) if explicit_leg_cap is not None else dial_stake
    eff_cfg_kelly = {
        **cfg,
        "kelly_max_leg_notional_usdc": dial_stake,
    }
    daily_cap = float(cfg.get("max_daily_cost_usdc", 60.0))
    budget_left_by_day: dict[str, float] = {}

    def _budget_left(ev_day: str) -> float:
        if ev_day not in budget_left_by_day:
            budget_left_by_day[ev_day] = daily_cap - lane_cost_today(
                target_conn, now_utc=now_utc, event_date=ev_day
            )
        return budget_left_by_day[ev_day]

    reader = read_inputs or (
        lambda conn, st, day, at_utc: _latest_seb_physical_inputs(
            conn,
            st,
            day,
            at_utc,
            enable_subint_quantization=bool(cfg.get("enable_subint_quantization", True)),
        )
    )
    gate = admission or (lambda st, conn: live_station_admission(st, conn=conn))
    live = cfg.get("live_ws_book", True) is True
    manifest: dict[str, Any] = {}

    def manifest_root() -> Mapping[str, Any] | None:
        if "root" not in manifest:
            manifest["root"] = _ws_manifest_root(ws_manifest_path) if live else None
        return manifest["root"]

    scopes = _active_v10_scopes(
        target_conn,
        now_utc=now_utc,
        lookback_days=lookback,
        only_scopes=only_scopes,
    )

    skipped: dict[str, int] = {}
    candidate_bundles: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    evaluations: list[dict[str, Any]] = []

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    with target_conn if not target_conn.in_transaction else nullcontext():
        for station_id, event_date, tz_name in scopes:
            try:
                local_dt = now.astimezone(ZoneInfo(tz_name))
            except Exception:
                skip("timezone_invalid")
                continue
            if local_dt.date().isoformat() != str(event_date):
                skip("not_local_event_day")
                continue
            local_hour = int(local_dt.hour)
            if local_hour not in entry_hours:
                skip("outside_entry_window")
                continue

            history = _history(target_conn, station_id, event_date)
            if history["entries_filled"] >= max_entries_sd:
                skip("max_entries_reached")
                continue

            own_yes_bkts = (
                _own_yes_held_buckets(
                    target_conn,
                    station_id=station_id,
                    event_date=event_date,
                    include_exited_station_day_entries=sd_complement,
                )
                if (forbid_own_yes or sd_complement)
                else set()
            )
            if sd_complement and own_yes_bkts:
                skip("own_yes_active_on_station_day")
                continue
            if (
                sd_complement
                and yes_retry_yield_sec > 0.0
                and _own_yes_recently_attempting(
                    target_conn,
                    station_id=station_id,
                    event_date=event_date,
                    now_utc=now_utc,
                    window_seconds=yes_retry_yield_sec,
                )
            ):
                skip("own_yes_fok_retrying_on_station_day")
                continue

            inputs, in_err = reader(target_conn, station_id, event_date, now_utc)
            if inputs is None:
                skip(str(in_err or "seb_inputs_missing"))
                continue

            ev_hour = int(inputs["evidence_hour"])
            ev_lag = local_hour - ev_hour
            if ev_lag < 0 or ev_lag > max_ev_lag:
                skip("evidence_hour_stale")
                continue
            dec_at = inputs.get("model_decision_at_utc")
            if dec_at:
                try:
                    m_age = (now - _utc(str(dec_at))).total_seconds()
                except ValueError:
                    m_age = None
                if m_age is None or m_age > max_model_age:
                    skip("model_envelope_stale")
                    continue
            obs_fresh_ref = canonical_observation_freshness_refusal(
                canonical_conn,
                station_id=station_id,
                event_date=event_date,
                envelope_observation_id=inputs.get("canonical_observation_event_id"),
                envelope_decision_at_utc=inputs.get("model_decision_at_utc"),
                now_utc=now_utc,
                max_observation_age_seconds=_finite_float(cfg.get("max_observation_age_seconds")),
            )
            if obs_fresh_ref is not None:
                skip(obs_fresh_ref)
                continue
            if require_consistent_sat and bool(inputs.get("satellite_degraded_today")):
                skip("sat_mode_degraded_dropout")
                continue

            book, book_err = _book(
                target_conn,
                manifest_root(),
                station_id=station_id,
                event_date=event_date,
                now_utc=now_utc,
                fresh_seconds=float(cfg.get("send_book_fresh_seconds", 60.0)),
                live=cfg.get("live_ws_book", True) is True,
            )
            if book is None:
                skip(str(book_err or "book_unavailable"))
                continue

            belief = _normalize_inputs_belief(inputs, cfg=cfg)
            if belief is None:
                skip("seb_belief_invalid")
                continue

            tau_val = _finite_float(inputs.get("tau"))
            if tau_val is None:
                tau_val = _finite_float(belief.get("tau"))
            p_pk_val = _finite_float(inputs.get("p_peak_locked"))
            if p_pk_val is None:
                p_pk_val = _finite_float(belief.get("p_peak_locked"))
            post_adv_val = _finite_float(inputs.get("post_pk_adv"))
            if post_adv_val is None:
                post_adv_val = _finite_float(belief.get("post_pk_adv"))
            cool_val = _finite_float(inputs.get("cooling_from_peak_c"))
            if cool_val is None:
                cool_val = _finite_float(belief.get("cooling_from_peak_c"))
            sig_eff_val = _finite_float(inputs.get("sigma_fut_full_eff_c"))
            if sig_eff_val is None:
                sig_eff_val = _finite_float(inputs.get("sigma_fut_c"))

            blocked_bkts = sorted(set(history["held_buckets"]) | own_yes_bkts)
            sel = select_tail_overpriced_no_candidate(
                ordered_buckets=inputs["ordered_buckets"],
                p1_probabilities=belief["p1"],
                p_seb=belief["p_seb"],
                book_buckets=book["buckets"],
                hard_excluded_buckets=inputs["hard_excluded_buckets"],
                blocked_buckets=blocked_bkts,
                geometry=inputs.get("geometry") if isinstance(inputs.get("geometry"), Mapping) else None,
                tau=tau_val,
                p_peak_locked=p_pk_val,
                post_pk_adv=post_adv_val,
                peak_regime=str(inputs.get("peak_regime") or "") or None,
                cooling_from_peak_c=cool_val,
                sigma_fut_eff_c=sig_eff_val,
                cfg=cfg,
            )
            selected = sel["selected"]
            if selected is None:
                skip(str(sel["refusal"] or "no_qualifying_tail_no"))
                continue

            bucket = str(selected["bucket"])
            hours_left = hours_to_settlement(event_date, as_of_utc=now_utc, settlement_timezone=tz_name)
            feat_meta: dict[str, Any] = {
                "rule": active_rule,
                "selection_mode": sel_mode,
                "own_yes_held_buckets": sorted(own_yes_bkts),
                "tau": tau_val if tau_val is not None else belief.get("tau"),
                "seb_regime": belief.get("seb_regime"),
                "kelly_sizing_enabled": bool(cfg.get("kelly_sizing_enabled", not is_w3)),
            }
            if is_w3:
                feat_meta.update(
                    {
                        "side_vs_mode": selected.get("side_vs_mode"),
                        "is_peak_passed": selected.get("is_peak_passed"),
                        "pi_bayes_yes": selected.get("pi_bayes_yes"),
                        "p_no_exec": selected.get("p_no_exec"),
                        "h_norm": selected.get("h_norm"),
                        "no_drop_60m": selected.get("no_drop_60m"),
                        "req_edge": selected.get("req_edge"),
                        "kelly_score": selected.get("kelly_score"),
                    }
                )
            else:
                feat_meta.update(
                    {
                        "max_model_prob_gate": float(cfg.get("max_model_prob", 0.10)),
                        "min_yes_bid_gate": float(cfg.get("min_yes_bid", 0.18)),
                    }
                )

            base_eval: dict[str, Any] = {
                "station_id": station_id,
                "event_date": event_date,
                "bucket": bucket,
                "side": "NO",
                "evaluated_at_utc": now_utc,
                "local_time": local_dt.isoformat(timespec="seconds"),
                "local_hour": local_hour,
                "evidence_hour": ev_hour,
                "rule_version": active_rule,
                "posterior_version": inputs.get("posterior_version"),
                "settlement_timezone": tz_name,
                "hours_to_settlement": round(float(hours_left), 3),
                "evidence_mode": inputs.get("evidence_mode"),
                "satellite_source_mode": inputs.get("satellite_source_mode"),
                "p0_root_checkpoint_id": inputs.get("p0_root_checkpoint_id"),
                "model_envelope_id": inputs.get("model_envelope_id"),
                "model_decision_at_utc": inputs.get("model_decision_at_utc"),
                "p1_prob": selected["p1"],
                "p_seb": selected["p_seb"],
                "max_model_prob": selected["max_model_prob"],
                "yes_bid": selected["yes_bid"],
                "yes_ask": selected["yes_ask"],
                "spread": selected["spread"],
                "no_price": selected["no_ask_top"],
                "no_edge": selected["no_edge"],
                "snapshot_id": book.get("snapshot_id"),
                "book_source": book.get("book_source"),
                "book_observed_at": book.get("observed_at"),
                "book_age_seconds": book.get("age_seconds"),
                "features_json": json.dumps(feat_meta, ensure_ascii=False, sort_keys=True),
            }

            def refuse(reason: str, extra: Mapping[str, Any] | None = None) -> None:
                key = (ev_hour, bucket, reason.split(":", 1)[0])
                if key not in history["refusals_by_key"]:
                    row = _record(target_conn, {**base_eval, **dict(extra or {}), "refusal": reason})
                    evaluations.append(row)
                    history["refusals_by_key"].add(key)

            verdict = gate(station_id, target_conn)
            if verdict.get("admitted") is not True:
                refuse(f"station_not_admitted:{verdict.get('reason') or 'refused'}")
                continue

            open_orders = [
                o for o in open_buy_orders_on_station_day(target_conn, station_id, event_date)
                if str(o.get("lane")) == LANE or str(o.get("bucket")) == bucket
            ]
            if open_orders:
                refuse(f"open_buy_order:{open_orders[0]['state']}")
                continue

            sends = history["sends_by_bucket"].get(bucket, 0)
            if sends >= int(cfg.get("max_attempts_per_bucket", 3)):
                refuse("attempt_cap_reached")
                continue
            if history["orders_by_bucket"].get(bucket, 0) >= int(cfg.get("max_orders_per_bucket", 6)):
                refuse("order_cap_reached")
                continue
            last_unsent = history["unsent_at_by_bucket"].get(bucket)
            if last_unsent:
                try:
                    if (now - _utc(last_unsent)).total_seconds() < float(cfg.get("unsent_retry_seconds", 180.0)):
                        refuse("unsent_retry_cooldown")
                        continue
                except ValueError:
                    pass
            last_fok = history["fok_unfilled_at_by_bucket"].get(bucket)
            if last_fok:
                try:
                    if (now - _utc(last_fok)).total_seconds() < fok_retry_sec:
                        skip("fok_retry_cooldown")
                        continue
                except ValueError:
                    pass

            market = _registry_rows(
                target_conn, canonical_conn, station_id=station_id, event_date=event_date, outcome=bucket
            ).get(bucket) or {}
            if not market:
                refuse("market_missing")
                continue
            if market.get("accepting_orders") is not None and int(market["accepting_orders"] or 0) != 1:
                refuse("market_closed")
                continue
            no_token = _resolve_no_token(
                target_conn,
                canonical_conn,
                station_id=station_id,
                event_date=event_date,
                bucket=bucket,
                market_row=market,
            )
            if not no_token:
                refuse("no_token_missing")
                continue

            target_stake, hard_cap = resolve_kelly_leg_sizing(
                eff_edge=float(selected["no_edge"]),
                price=float(selected["no_ask_top"]),
                cfg=eff_cfg_kelly,
                fallback_stake=dial_stake,
                fallback_max_leg_notional=fallback_leg_cap,
            )
            feat_meta["kelly_target_stake_usdc"] = target_stake
            feat_meta["kelly_max_leg_notional_usdc"] = hard_cap
            base_eval["features_json"] = json.dumps(feat_meta, ensure_ascii=False, sort_keys=True)

            min_shares = _finite_float(market.get("min_size")) or DEFAULT_MIN_ORDER_SHARES
            if is_w3:
                max_no_px = min(0.95, float(cfg.get("max_no_ask", 0.85)))
            else:
                max_no_px = min(
                    0.95,
                    round(1.0 - float(selected["max_model_prob"]) - float(cfg.get("min_no_edge", 0.06)), 6),
                )
            sized = size_no_taker_take(
                selected["book_row"],
                target_stake,
                hard_cap_usdc=hard_cap,
                tick_size=market.get("tick_size"),
                min_shares=min_shares,
                walk_ticks=walk_ticks,
                min_bid_depth_shares=float(cfg.get("min_bid_depth_shares", 5.0)),
                min_no_depth_usdc=float(cfg.get("min_no_depth_usdc", 2.0)),
                max_no_price_cap=max_no_px,
            )
            size_extra = {
                "bid_depth_shares": sized.get("bid_depth_shares"),
                "no_depth_usdc": sized.get("no_depth_usdc"),
            }
            if sized.get("refusal"):
                refuse(str(sized["refusal"]), size_extra)
                continue

            price = float(sized["limit_price"])
            shares = float(sized["shares"])
            cost = float(sized["cost_usdc"])
            fee = taker_fee_usdc(price, shares, fee_rate)

            if is_w3:
                eff_win_payout = 1.0 - float(CERTAIN_WIN_RECYCLE_FRICTION_PER_SHARE)
                f_k_w = float(cfg.get("steady_min_kelly_f", 0.28))
                fk_k_w = float(cfg.get("falling_knife_k", 0.35))
                d60_w = float(selected.get("no_drop_60m") or 0.0)
                p_no_exec_w = float(selected["p_no_exec"])
                sp_pen_w = float(selected.get("sp_pen") or 0.0)
                fk_pen_w = fk_k_w * d60_w * max(0.0, 1.0 - price)
                ev_net_sh = shares * (p_no_exec_w * eff_win_payout - sp_pen_w) - cost
                req_net_sh = shares * (f_k_w * max(0.0, eff_win_payout - price) + fk_pen_w)
                realized_edge = round(ev_net_sh / max(1.0, shares), 6)
                if ev_net_sh < req_net_sh - 1e-9:
                    refuse(f"no_post_walk_kelly_ev_low:{ev_net_sh:.4f}<{req_net_sh:.4f}", size_extra)
                    continue
                score_rank = float(realized_edge / max(0.02, eff_win_payout - price))
            else:
                realized_edge = round((1.0 - price) - float(selected["max_model_prob"]), 6)
                if realized_edge < float(cfg.get("min_no_edge", 0.06)) - 1e-12:
                    refuse(f"no_edge_low_after_walk:{realized_edge:.3f}", size_extra)
                    continue
                score_rank = float(realized_edge)

            day_budget_left = _budget_left(event_date)
            if cost + fee > day_budget_left + 1e-9:
                refuse(f"daily_budget_exhausted:{day_budget_left:.2f}<{cost + fee:.2f}", size_extra)
                continue
            cash_err = _cash_refusal(target_conn, now_utc=now_utc, needed=cost + fee)
            if cash_err:
                refuse(cash_err, size_extra)
                continue

            plan: dict[str, Any] = {
                "schema": SCHEMA,
                "rule": active_rule,
                "rule_name": active_rule,
                "selection_mode": sel_mode,
                "lane": LANE,
                "title": TITLE,
                "station_id": station_id,
                "event_date": event_date,
                "settlement_timezone": tz_name,
                "stage": "P1",
                "bucket": bucket,
                "side": "NO",
                "token_id": no_token,
                "execution_candidate": EXECUTION_CANDIDATE,
                "order_type": "FOK",
                "post_only": False,
                "limit_price": price,
                "fok_price_cap": price,
                "shares": shares,
                "cost_usdc": cost,
                "fee_usdc_est": fee,
                "taker_fee_rate": fee_rate,
                "tick_size": market.get("tick_size"),
                "min_size": market.get("min_size"),
                "stake_usdc": target_stake,
                "attempt": sends + 1,
                "p1_prob": selected["p1"],
                "p_seb": selected["p_seb"],
                "max_model_prob": selected["max_model_prob"],
                "yes_bid": selected["yes_bid"],
                "yes_ask": selected["yes_ask"],
                "no_edge": realized_edge,
                "snapshot_id": book.get("snapshot_id"),
                "model_envelope_id": inputs.get("model_envelope_id"),
                "model_envelope_sha256": inputs.get("model_envelope_sha256"),
                "model_decision_at_utc": inputs.get("model_decision_at_utc"),
                "p0_root_checkpoint_id": inputs.get("p0_root_checkpoint_id"),
                "p0_root_content_sha256": inputs.get("p0_root_content_sha256"),
            }
            intent_id = f"{INTENT_PREFIX}_{content_sha256({'plan': plan, 'at': now_utc})[:32]}"
            plan["order_intent_id"] = intent_id
            eval_body = {
                **base_eval,
                **size_extra,
                "no_price": price,
                "no_edge": realized_edge,
                "price": price,
                "shares": shares,
                "cost_usdc": cost,
                "fee_usdc_est": fee,
                "refusal": None,
                "order_intent_id": intent_id,
            }
            candidate_bundles.append((score_rank, plan, eval_body))

        # Enforce remaining canary order slots strictly (highest Kelly score first)
        if remaining_canary_slots is not None and len(candidate_bundles) > remaining_canary_slots:
            candidate_bundles.sort(key=lambda x: x[0], reverse=True)
            overflow = candidate_bundles[remaining_canary_slots:]
            candidate_bundles = candidate_bundles[:remaining_canary_slots]
            for _sc, _pl, _ev in overflow:
                skip("canary_order_cap_deferred")

        plans: list[dict[str, Any]] = []
        for _sc, plan, eval_body in candidate_bundles:
            ev_day = str(plan["event_date"])
            tot_need = float(plan["cost_usdc"]) + float(plan["fee_usdc_est"])
            day_left = _budget_left(ev_day)
            if tot_need > day_left + 1e-9:
                evaluations.append(
                    _record(
                        target_conn,
                        {
                            **eval_body,
                            "order_intent_id": None,
                            "refusal": f"daily_budget_exhausted:{day_left:.2f}<{tot_need:.2f}",
                        },
                    )
                )
                continue
            evaluations.append(_record(target_conn, eval_body))
            plans.append(plan)
            budget_left_by_day[ev_day] = day_left - tot_need

    out["evaluated"] = len(evaluations)
    out["planned"] = len(plans)
    out["skipped"] = skipped
    out["refusals"] = [
        {"station_id": e["station_id"], "event_date": e["event_date"], "bucket": e["bucket"], "refusal": e["refusal"]}
        for e in evaluations
        if e.get("refusal")
    ]

    for plan in plans:
        decision_details = {
            "schema": "tail_overpriced_no_lane_decision_v1",
            "lane": LANE,
            "title": TITLE,
            "rule": str(plan["rule_name"]),
            "decision_signature": {
                "stage": "P1",
                "lane": LANE,
                "rule": str(plan["rule_name"]),
            },
            "forward_evidence_binding": {
                "decision_at_utc": now_utc,
                "probability_stage": "P1",
                "probability_decision_at_utc": plan.get("model_decision_at_utc"),
                "probability_artifact_sha256": plan.get("model_envelope_sha256"),
                "probability_envelope_id": plan.get("model_envelope_id"),
                "p0_root_envelope_id": plan.get("p0_root_checkpoint_id"),
                "ws_snapshot_id": plan.get("snapshot_id"),
            },
            "plan": plan,
        }
        entry = send_lane_buy(
            target_conn,
            lane=LANE,
            intent_id=plan["order_intent_id"],
            station_id=plan["station_id"],
            event_date=plan["event_date"],
            settlement_timezone=plan["settlement_timezone"],
            bucket=plan["bucket"],
            token_id=plan["token_id"],
            price=float(plan["limit_price"]),
            shares=float(plan["shares"]),
            execution_candidate=EXECUTION_CANDIDATE,
            intent_body={
                "schema": SCHEMA,
                "rule": str(plan["rule_name"]),
                "strategy_id": STRATEGY_ID,
                "plan": plan,
            },
            transport=transport,
            live_submit_authorized=live_submit_authorized,
            decision_details=decision_details,
            fok_price_cap=float(plan["fok_price_cap"]),
            tick_size=_finite_float(plan.get("tick_size")),
            side="NO",
        )
        sent = bool(entry.get("exchange_post_started"))
        matched = float(entry.get("matched_size") or 0.0)
        out["submitted"] += int(sent)
        out["filled"] += int(matched > 0.0)
        if matched > 0.0:
            outcome = None
        elif not sent:
            outcome = f"send:{entry.get('reason') or entry.get('state')}"
        else:
            outcome = f"send:{entry.get('event_type') or 'killed'}:{entry.get('reason') or ''}".rstrip(":")
        send_meta = {
            "state": entry.get("state"),
            "event_type": entry.get("event_type"),
            "reason": entry.get("reason"),
            "matched_size": matched,
            "matched_notional_usdc": float(entry.get("matched_notional_usdc") or 0.0),
            "exchange_post_started": sent,
            "at": now_utc,
        }
        with target_conn if not target_conn.in_transaction else nullcontext():
            target_conn.execute(
                f"UPDATE {EVALUATION_TABLE} SET sent=?, filled_shares=?, refusal=?, send_json=?"
                " WHERE order_intent_id=?",
                (
                    int(sent),
                    matched,
                    outcome,
                    json.dumps(send_meta, ensure_ascii=False, sort_keys=True),
                    plan["order_intent_id"],
                ),
            )
        out["receipts"].append(
            {
                "lane": LANE,
                "station_id": plan["station_id"],
                "event_date": plan["event_date"],
                "bucket": plan["bucket"],
                "side": "NO",
                "price": float(plan["limit_price"]),
                "shares": float(plan["shares"]),
                "cost_usdc": float(plan["cost_usdc"]),
                "order_intent_id": plan["order_intent_id"],
                **send_meta,
            }
        )
    out["canary_orders"] = {
        "cap": canary_cap if canary_cap > 0 else None,
        "since_utc": canary_since,
        **count_live_canary_no_orders(target_conn, since_utc=canary_since),
    }
    return out
