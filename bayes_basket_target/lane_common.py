"""Shared orderbook, sizing, cash-gate, and cycle-settlement helpers for active lanes.

Used by ``obs_vs_fc_shift_lane`` (实况偏移线) and ``certain_win_recycle`` (0.999 回收).
Extracted so active lanes carry zero imports from retired strategy lane modules.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import time
from typing import Any
from zoneinfo import ZoneInfo

from .account_equity import (
    TABLE as ACCOUNT_EQUITY_TABLE,
    capture_account_equity,
    load_account_equity,
)
from .contracts import content_sha256
from .database import resolve_target_ws_manifest
from .market_ingress import (
    TOKEN_SCHEMA,
    _load_registry,
    _quote_is_complete,
    _scope_quote_values,
    _verify_hash,
    load_official_ws_quotes_payload,
)
from .metar_trajectory import SOFT_PATH_SOURCE_LANES
from .resource_bounds import load_bounded_json

MIN_MARKETABLE_NOTIONAL_USDC = 1.0
DEFAULT_MIN_ORDER_SHARES = 5.0
DEPTH_HEADROOM_FRACTION = 0.8
SEND_COST_DECIMALS = 2
SEND_SHARE_DECIMALS = 4
LIVE_BOOK_PREFIX = "wslive_"
PAUSE_FLAG_PATH = Path(__file__).resolve().parents[1] / "data" / "live_paused.flag"
LANE_CYCLE_PREFIXES: tuple[str, ...] = (
    "obs_vs_fc_shift_cycle_",
    "obsshift_cycle_",
    "seb_edge_stop_cycle_",
    "tail_overpriced_no_cycle_",
    "recycle998_cycle_",
    "tiebreak_cycle_",
    "misbuyexit_cycle_",
    "p1_tail_cycle_",
    "p1_consensus_cycle_",
    "tail_short_cycle_",
    "copy_follow_cycle_",
)


def _utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _z(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _mode_index(vector: Sequence[float]) -> int:
    """The largest mass, the lower rung on a tie."""

    return max(range(len(vector)), key=lambda i: (float(vector[i]), -i))


def taker_fee_usdc(price: float, shares: float, rate: float) -> float:
    """Polymarket's taker fee: shares x rate x p x (1 - p), in USDC."""

    return round(float(shares) * float(rate) * float(price) * (1.0 - float(price)), 6)


def _levels(raw: Any) -> list[tuple[float, float]]:
    out = []
    for level in raw or ():
        try:
            price = float(level.get("price"))
            shares = float(level.get("shares") or 0.0)
        except (AttributeError, TypeError, ValueError):
            continue
        if math.isfinite(price) and 0.0 < price < 1.0 and shares > 0.0:
            out.append((price, shares))
    return out


def yes_quote(book_row: Mapping[str, Any] | None) -> dict[str, Any]:
    """The YES book's best bid with the shares resting there, and the best ask."""

    bids = _levels((book_row or {}).get("bid_levels"))
    asks = _levels((book_row or {}).get("ask_levels"))
    best_bid = max((p for p, _s in bids), default=None)
    return {
        "bid": best_bid,
        "bid_size": (sum(s for p, s in bids if abs(p - best_bid) < 1e-9) if best_bid is not None else None),
        "ask": (min(p for p, _s in asks) if asks and (book_row or {}).get("ask_available", True) else None),
    }


def book_features(book_row: Mapping[str, Any] | None) -> dict[str, Any]:
    """The bucket's own book: best ask and its size, best bid, spread."""

    out: dict[str, Any] = {"best_ask": None, "best_bid": None, "spread": None, "ask_depth_shares": None}
    if not book_row:
        return out
    asks = []
    for level in book_row.get("ask_levels") or ():
        try:
            price = float(level.get("price"))
            size = float(level.get("shares") or 0.0)
        except (TypeError, ValueError, AttributeError):
            continue
        if size > 0 and math.isfinite(price) and 0.0 < price < 1.0:
            asks.append((price, size))
    bids = []
    for level in book_row.get("bid_levels") or ():
        try:
            price = float(level.get("price"))
            size = float(level.get("shares") or 0.0)
        except (TypeError, ValueError, AttributeError):
            continue
        if size > 0 and math.isfinite(price) and 0.0 < price < 1.0:
            bids.append(price)
    if asks and book_row.get("ask_available", True):
        asks.sort()
        out["best_ask"] = asks[0][0]
        out["ask_depth_shares"] = asks[0][1]
    if bids:
        out["best_bid"] = max(bids)
    if out["best_ask"] is not None and out["best_bid"] is not None:
        out["spread"] = round(out["best_ask"] - out["best_bid"], 6)
    return out


def _sendable_shares(price: float, affordable: float) -> float | None:
    """The largest BUY share count at ``price`` the venue will take (whole shares preferred)."""

    def legal(candidate: float) -> bool:
        if candidate <= 0.0:
            return False
        cost = candidate * price
        return (
            abs(cost * 10 ** SEND_COST_DECIMALS - round(cost * 10 ** SEND_COST_DECIMALS)) < 1e-6
            and abs(candidate * 10 ** SEND_SHARE_DECIMALS - round(candidate * 10 ** SEND_SHARE_DECIMALS)) < 1e-6
        )

    whole = float(math.floor(affordable + 1e-9))
    for step in range(0, 100):
        candidate = whole - step
        if candidate <= 0.0:
            break
        if legal(candidate):
            return candidate
    grid = 10 ** SEND_SHARE_DECIMALS
    start = math.floor(affordable * grid + 1e-6)
    for offset in range(0, 10000):
        candidate = (start - offset) / grid
        if candidate <= 0.0:
            break
        if legal(candidate):
            return candidate
    return None


def _sendable_sell_shares(price: float, held_shares: float) -> float | None:
    """The largest 2-decimal SELL share count at ``price`` (eliminates fractional share dust on exits)."""

    def legal_sell(candidate: float) -> bool:
        if candidate <= 0.0:
            return False
        proceeds = candidate * price
        return (
            abs(candidate * 100.0 - round(candidate * 100.0)) < 1e-6
            and abs(proceeds * 10 ** SEND_SHARE_DECIMALS - round(proceeds * 10 ** SEND_SHARE_DECIMALS)) < 1e-6
        )

    start_cents = math.floor(float(held_shares) * 100.0 + 1e-6)
    for offset in range(0, 10000):
        candidate = (start_cents - offset) / 100.0
        if candidate <= 0.0:
            break
        if legal_sell(candidate):
            return candidate
    return None


def _latest_snapshot(
    conn: sqlite3.Connection, station_id: str, event_date: str
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT snapshot_id, buckets_json, observed_at FROM basket_official_ws_snapshot"
        " WHERE station_id=? AND event_date=? AND state='COMMITTED'"
        " ORDER BY sequence DESC LIMIT 1",
        (station_id, event_date),
    ).fetchone()
    if row is None:
        return None
    try:
        buckets = json.loads(row[1] or "[]") or []
    except ValueError:
        return None
    return {
        "snapshot_id": str(row[0]),
        "buckets": buckets,
        "observed_at": str(row[2]),
    }


_WS_MANIFEST_CACHE: dict[str, tuple[tuple[int, int, int], Mapping[str, Any]]] = {}
_WS_MANIFEST_SHARD_DIRS: dict[int, Path] = {}

# Bounded real-time official CLOB WS rolling best-ask & mid ring buffer (strictly live WS only,
# never touching retired cold snapshot tables; <2MB RSS, <=2400 keys x <=96 points).
_LIVE_WS_RING_WINDOW_HI_SEC: float = 4500.0
_LIVE_WS_RING_WINDOW_LO_SEC: float = 300.0
_LIVE_WS_RING_SHORT_LO_SEC: float = 45.0
_LIVE_WS_RING_RETENTION_SEC: float = 5400.0
_LIVE_WS_RING_MIN_STEP_SEC: float = 45.0
_LIVE_WS_RING_FLUSH_INTERVAL_SEC: float = 45.0
_LIVE_WS_RING_MAX_KEYS: int = 2400
_LIVE_WS_RING_MAX_PTS: int = 96
_LIVE_WS_ASK_RING: dict[tuple[str, str, str], deque[tuple[float, float, float]]] = {}
_LIVE_WS_RING_LOADED_PATH: str | None = None
_LIVE_WS_RING_LAST_FLUSH_MONO: float = 0.0


def _resolve_live_ws_ring_path(shard_dir: Path | None) -> Path | None:
    env_p = os.environ.get("PM_LIVE_WS_ASK_RING_PATH", "").strip()
    if env_p == "0":
        return None
    if env_p:
        return Path(env_p)
    if shard_dir is None:
        return None
    return shard_dir.parent / "live_ws_ask_ring_v1.json"


_LIVE_WS_RING_LOADED_MTIME_NS: int | None = None


def _maybe_load_live_ws_ring(ring_path: Path | None, ref_ts: float) -> None:
    global _LIVE_WS_RING_LOADED_PATH, _LIVE_WS_RING_LOADED_MTIME_NS
    if ring_path is None:
        return
    p_str = str(ring_path)
    if not ring_path.is_file():
        return
    try:
        cur_mtime = ring_path.stat().st_mtime_ns
    except OSError:
        return
    if _LIVE_WS_RING_LOADED_PATH == p_str and _LIVE_WS_RING_LOADED_MTIME_NS == cur_mtime:
        return
    _LIVE_WS_RING_LOADED_PATH = p_str
    _LIVE_WS_RING_LOADED_MTIME_NS = cur_mtime
    try:
        doc = load_bounded_json(ring_path)
        if not isinstance(doc, Mapping) or doc.get("schema") != "live_ws_ask_ring_v1":
            return
        entries = doc.get("series")
        if not isinstance(entries, Mapping):
            return
        cutoff = ref_ts - _LIVE_WS_RING_RETENTION_SEC
        for raw_k, pts in entries.items():
            parts = str(raw_k).split("|", 2)
            if len(parts) != 3 or not isinstance(pts, list):
                continue
            dq: deque[tuple[float, float, float, float, float]] = deque(maxlen=_LIVE_WS_RING_MAX_PTS)
            for item in pts[-_LIVE_WS_RING_MAX_PTS:]:
                if not isinstance(item, (list, tuple)) or len(item) not in (2, 3, 5):
                    continue
                ts_v, px_v = float(item[0]), float(item[1])
                mid_v = float(item[2]) if len(item) >= 3 else px_v
                if len(item) == 5:
                    lo_bk_v = float(item[3])
                    lo_mk_v = float(item[4])
                else:
                    # Legacy 2/3-tuple compatibility: when mid_v == px_v, bid was absent/equal; never > px_v
                    lo_bk_v = 0.0 if abs(mid_v - px_v) <= 1e-9 else max(0.0, min(1.0, 2.0 * mid_v - px_v))
                    lo_mk_v = 0.5 * px_v if abs(mid_v - px_v) <= 1e-9 else mid_v
                if (
                    math.isfinite(ts_v)
                    and math.isfinite(px_v)
                    and math.isfinite(mid_v)
                    and math.isfinite(lo_bk_v)
                    and math.isfinite(lo_mk_v)
                    and ts_v >= cutoff
                    and 0.0 < px_v < 1.0
                    and 0.0 < mid_v < 1.0
                    and 0.0 <= lo_bk_v < 1.0
                    and 0.0 < lo_mk_v < 1.0
                ):
                    dq.append((ts_v, px_v, mid_v, lo_bk_v, lo_mk_v))
            if dq:
                _LIVE_WS_ASK_RING[(parts[0], parts[1], parts[2])] = dq
                if len(_LIVE_WS_ASK_RING) >= _LIVE_WS_RING_MAX_KEYS:
                    break
    except Exception:  # noqa: BLE001
        return


def _maybe_flush_live_ws_ring(ring_path: Path | None, ref_ts: float) -> None:
    global _LIVE_WS_RING_LAST_FLUSH_MONO, _LIVE_WS_RING_LOADED_PATH, _LIVE_WS_RING_LOADED_MTIME_NS
    if ring_path is None:
        return
    now_m = time.monotonic()
    if now_m - _LIVE_WS_RING_LAST_FLUSH_MONO < _LIVE_WS_RING_FLUSH_INTERVAL_SEC:
        return
    _LIVE_WS_RING_LAST_FLUSH_MONO = now_m
    cutoff = ref_ts - _LIVE_WS_RING_RETENTION_SEC
    try:
        series_out: dict[str, list[list[float]]] = {}
        for (st, ev_d, bkt), dq in list(_LIVE_WS_ASK_RING.items()):
            kept = [
                [
                    round(pt[0], 1),
                    round(pt[1], 4),
                    round(pt[2], 4),
                    round(pt[3] if len(pt) >= 5 else max(0.0, min(1.0, 2.0 * pt[2] - pt[1])), 4),
                    round(pt[4] if len(pt) >= 5 else pt[2], 4),
                ]
                for pt in dq
                if pt[0] >= cutoff
            ]
            if kept:
                series_out[f"{st}|{ev_d}|{bkt}"] = kept
            else:
                _LIVE_WS_ASK_RING.pop((st, ev_d, bkt), None)
        tmp_p = ring_path.with_suffix(".json.tmp")
        tmp_p.write_text(
            json.dumps({"schema": "live_ws_ask_ring_v1", "updated_ts": round(ref_ts, 1), "series": series_out}, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(tmp_p, ring_path)
        _LIVE_WS_RING_LOADED_PATH = str(ring_path)
        try:
            _LIVE_WS_RING_LOADED_MTIME_NS = ring_path.stat().st_mtime_ns
        except OSError:
            pass
    except Exception:  # noqa: BLE001
        return


def record_and_compute_live_ws_ask_drops(
    *,
    station_id: str,
    event_date: str,
    buckets: Sequence[Mapping[str, Any]],
    observed_at: str,
    shard_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Update bounded live-WS rolling ask ring and attach causal ``ask_drop_60m`` to each bucket row.

    Matches the offline 60d Real Multi-Point L2 benchmark definition verbatim:
    ``ask_drop_60m = current_ask - max(prior_asks in [obs_ts - 4500s, obs_ts - 300s])``
    (``0.0`` when no prior sample exists in ``[5m, 75m]``).
    """
    try:
        obs_ts = _utc(observed_at).timestamp()
    except Exception:  # noqa: BLE001
        return [dict(r) for r in buckets]

    ring_path = _resolve_live_ws_ring_path(shard_dir)
    _maybe_load_live_ws_ring(ring_path, obs_ts)
    cutoff = obs_ts - _LIVE_WS_RING_RETENTION_SEC

    if len(_LIVE_WS_ASK_RING) > _LIVE_WS_RING_MAX_KEYS:
        for k_old, dq_old in list(_LIVE_WS_ASK_RING.items()):
            if not dq_old or dq_old[-1][0] < cutoff:
                _LIVE_WS_ASK_RING.pop(k_old, None)
        while len(_LIVE_WS_ASK_RING) > _LIVE_WS_RING_MAX_KEYS:
            _LIVE_WS_ASK_RING.pop(next(iter(_LIVE_WS_ASK_RING)), None)

    enriched: list[dict[str, Any]] = []
    for raw_row in buckets:
        row = dict(raw_row)
        bkt = str(row.get("bucket") or "")
        q = yes_quote(row)
        cur_ask = q.get("ask")
        cur_bid = q.get("bid")
        need_any = any(
            k not in row for k in ("ask_drop_60m", "mid_drop_60m", "ask_drop_short", "mid_drop_short", "no_drop_60m")
        )
        if need_any:
            drop_val = 0.0
            mid_drop_val = 0.0
            ask_short_val = 0.0
            mid_short_val = 0.0
            no_drop_val = 0.0
            if bkt and cur_ask is not None and math.isfinite(float(cur_ask)):
                ak = float(cur_ask)
                has_valid_bid = (
                    cur_bid is not None and math.isfinite(float(cur_bid)) and 0.0 < float(cur_bid) < 1.0
                )
                bk_f = float(cur_bid) if has_valid_bid else None
                mk = 0.5 * (float(bk_f) + ak) if bk_f is not None else ak
                # True low-side bid/mid watermarks for NO-leg falling-knife detection:
                # empty YES bid book (`bk_f is None`) has true best bid `0.0` and mid `0.5 * ak` (never `ak`!).
                cur_lo_bk = float(bk_f) if bk_f is not None else 0.0
                cur_lo_mk = mk if bk_f is not None else (0.5 * ak)
                rkey = (station_id, event_date, bkt)
                dq = _LIVE_WS_ASK_RING.get(rkey)
                if dq is None:
                    dq = deque(maxlen=_LIVE_WS_RING_MAX_PTS)
                    _LIVE_WS_ASK_RING[rkey] = dq
                while dq and dq[0][0] < cutoff:
                    dq.popleft()
                prior_hi_ask: float | None = None
                prior_hi_mid: float | None = None
                prior_lo_bid: float | None = None
                prior_lo_mid: float | None = None
                short_hi_ask: float | None = None
                short_hi_mid: float | None = None
                for pt in dq:
                    prev_ts, prev_ak, prev_mk = pt[0], pt[1], pt[2]
                    if len(pt) >= 5:
                        prev_bk = float(pt[3])
                        prev_lo_mk = float(pt[4])
                    else:
                        prev_bk = 0.0 if abs(prev_mk - prev_ak) <= 1e-9 else max(0.0, min(1.0, 2.0 * float(prev_mk) - float(prev_ak)))
                        prev_lo_mk = (0.5 * float(prev_ak)) if abs(prev_mk - prev_ak) <= 1e-9 else float(prev_mk)
                    dt = obs_ts - prev_ts
                    if _LIVE_WS_RING_WINDOW_LO_SEC <= dt <= _LIVE_WS_RING_WINDOW_HI_SEC:
                        if prior_hi_ask is None or prev_ak > prior_hi_ask:
                            prior_hi_ask = prev_ak
                        if prior_hi_mid is None or prev_mk > prior_hi_mid:
                            prior_hi_mid = prev_mk
                        if prior_lo_bid is None or prev_bk < prior_lo_bid:
                            prior_lo_bid = prev_bk
                        if prior_lo_mid is None or prev_lo_mk < prior_lo_mid:
                            prior_lo_mid = prev_lo_mk
                    elif _LIVE_WS_RING_SHORT_LO_SEC <= dt < _LIVE_WS_RING_WINDOW_LO_SEC:
                        if short_hi_ask is None or prev_ak > short_hi_ask:
                            short_hi_ask = prev_ak
                        if short_hi_mid is None or prev_mk > short_hi_mid:
                            short_hi_mid = prev_mk
                if prior_hi_ask is not None:
                    drop_val = round(ak - prior_hi_ask, 6)
                if prior_hi_mid is not None:
                    mid_drop_val = round(mk - prior_hi_mid, 6)
                if short_hi_ask is not None:
                    ask_short_val = round(ak - short_hi_ask, 6)
                if short_hi_mid is not None:
                    mid_short_val = round(mk - short_hi_mid, 6)
                surge_b = (float(bk_f) - float(prior_lo_bid)) if (bk_f is not None and prior_lo_bid is not None) else 0.0
                surge_m = (mk - float(prior_lo_mid)) if (bk_f is not None and prior_lo_mid is not None) else 0.0
                no_drop_val = round(max(0.0, surge_b, surge_m), 6)
                if not dq or (obs_ts - dq[-1][0]) >= _LIVE_WS_RING_MIN_STEP_SEC:
                    dq.append((obs_ts, ak, mk, cur_lo_bk, cur_lo_mk))
                elif obs_ts >= dq[-1][0] - 1e-6:
                    last_pt = dq[-1]
                    last_lo_bk = float(last_pt[3]) if len(last_pt) >= 5 else (
                        0.0 if abs(last_pt[2] - last_pt[1]) <= 1e-9 else max(0.0, min(1.0, 2.0 * float(last_pt[2]) - float(last_pt[1])))
                    )
                    last_lo_mk = float(last_pt[4]) if len(last_pt) >= 5 else (
                        (0.5 * float(last_pt[1])) if abs(last_pt[2] - last_pt[1]) <= 1e-9 else float(last_pt[2])
                    )
                    if (
                        ak > last_pt[1]
                        or mk > last_pt[2]
                        or cur_lo_bk < last_lo_bk
                        or cur_lo_mk < last_lo_mk
                    ):
                        dq[-1] = (
                            max(last_pt[0], obs_ts),
                            max(last_pt[1], ak),
                            max(last_pt[2], mk),
                            min(last_lo_bk, cur_lo_bk),
                            min(last_lo_mk, cur_lo_mk),
                        )
            if "ask_drop_60m" not in row:
                row["ask_drop_60m"] = drop_val
            if "mid_drop_60m" not in row:
                row["mid_drop_60m"] = mid_drop_val
            if "ask_drop_short" not in row:
                row["ask_drop_short"] = ask_short_val
            if "mid_drop_short" not in row:
                row["mid_drop_short"] = mid_short_val
            if "no_drop_60m" not in row:
                row["no_drop_60m"] = no_drop_val
        enriched.append(row)

    _maybe_flush_live_ws_ring(ring_path, obs_ts)
    return enriched


def _resolve_quote_shard_dir(manifest_path: Path) -> Path | None:
    env_dir = os.environ.get("PM_MARKET_WS_QUOTE_SHARD_DIR", "").strip()
    candidate = Path(env_dir) if env_dir else (manifest_path.parent / "market_ws_quote_shards")
    return candidate if candidate.is_dir() else None


_WS_SHARD_VERIFIED_CACHE: dict[str, tuple[tuple[int, int, int], Mapping[str, Any]]] = {}
_WS_SHARD_VERIFIED_CACHE_MAX = 4096


def _load_verified_quote_shard_cached(shard_path: Path) -> Mapping[str, Any] | None:
    """Load and hash-verify a per-token WS shard, reusing the verified payload
    across cycles while its ``(st_ino, st_mtime_ns, st_size)`` has not moved."""

    st = shard_path.stat()
    sig = (int(st.st_ino), int(st.st_mtime_ns), int(st.st_size))
    key = str(shard_path)
    cached = _WS_SHARD_VERIFIED_CACHE.get(key)
    if cached is not None and cached[0] == sig:
        return cached[1]
    payload = load_bounded_json(shard_path)
    if not isinstance(payload, Mapping):
        return None
    _verify_hash(TOKEN_SCHEMA, payload)
    if len(_WS_SHARD_VERIFIED_CACHE) >= _WS_SHARD_VERIFIED_CACHE_MAX:
        _WS_SHARD_VERIFIED_CACHE.clear()
    _WS_SHARD_VERIFIED_CACHE[key] = (sig, payload)
    return payload


def _overlay_live_quote_shards(
    quotes: Mapping[str, Mapping[str, Any]],
    *,
    shard_dir: Path | None,
    now_utc: str,
) -> tuple[dict[str, dict[str, Any]], int]:
    """Overlay newer verified per-token official WS shards onto a scope's manifest quotes.

    The multi-scope manifest rewrites on a ~35-45s cadence while the resident WS
    listener updates per-token shards on every price change.  Only tokens already
    present in the verified scope manifest are checked, each shard must pass the
    official ``clob_ws_token_quote_snapshot_v1`` hash/lineage checks, and only
    strictly newer timestamps replace the manifest entry.
    """

    merged: dict[str, dict[str, Any]] = {k: dict(v) for k, v in quotes.items()}
    if shard_dir is None or not shard_dir.is_dir():
        return merged, 0
    try:
        max_allowed = _utc(now_utc) + timedelta(seconds=60)
    except Exception:  # noqa: BLE001
        max_allowed = None
    updated = 0
    for token_id, base_quote in quotes.items():
        shard_path = shard_dir / f"{hashlib.sha256(token_id.encode('utf-8')).hexdigest()}.json"
        try:
            payload = _load_verified_quote_shard_cached(shard_path)
            if not isinstance(payload, Mapping):
                continue
            if payload.get("schema") != TOKEN_SCHEMA:
                continue
            if payload.get("source") != "official_polymarket_clob_websocket":
                continue
            if payload.get("evidence_only") is not True or payload.get("authorizes_order") is not False:
                continue
            if payload.get("shard_active") is not True:
                continue
            if str(payload.get("token_id") or "").strip() != token_id:
                continue
            raw_quote = payload.get("quote")
            if not _quote_is_complete(raw_quote):
                continue
            quote_value = dict(raw_quote)
            if str(quote_value.get("token_id") or token_id).strip() != token_id:
                continue
            if str(quote_value.get("side") or "YES").upper() != "YES":
                continue
            shard_ts_raw = str(quote_value.get("book_observed_at") or quote_value.get("created_at") or "").strip()
            base_ts_raw = str(base_quote.get("book_observed_at") or base_quote.get("created_at") or "").strip()
            if not shard_ts_raw or not base_ts_raw:
                continue
            shard_ts = _utc(shard_ts_raw)
            base_ts = _utc(base_ts_raw)
            if shard_ts <= base_ts:
                continue
            if max_allowed is not None and shard_ts > max_allowed:
                continue
            if payload.get("shard_generation") is not None:
                quote_value["_shard_generation"] = int(payload["shard_generation"])
            if payload.get("shard_index") is not None:
                quote_value["_shard_index"] = int(payload["shard_index"])
            base_confirmed = str(base_quote.get("_stream_confirmed_at") or "").strip()
            if base_confirmed:
                try:
                    confirmed_ts = max(_utc(base_confirmed), shard_ts)
                    quote_value["_stream_confirmed_at"] = _z(confirmed_ts)
                except Exception:  # noqa: BLE001
                    quote_value["_stream_confirmed_at"] = base_confirmed
            merged[token_id] = quote_value
            updated += 1
        except Exception:  # noqa: BLE001 -- unreadable or transient shard falls back to manifest
            continue
    return merged, updated


def _ws_manifest_root(path: Path | str | None) -> Mapping[str, Any] | None:
    """The WS publisher's multi-scope manifest (mtime-cached), or None when unreadable."""

    try:
        resolved = resolve_target_ws_manifest(
            path or os.environ.get("PM_TARGET_MARKET_MANIFEST") or None
        )
        st = resolved.stat()
        sig = (st.st_ino, st.st_mtime_ns, st.st_size)
        key = str(resolved)
        cached = _WS_MANIFEST_CACHE.get(key)
        if cached is not None and cached[0] == sig:
            root = cached[1]
        else:
            root = load_bounded_json(resolved)
            if isinstance(root, Mapping):
                if cached is not None:
                    _WS_MANIFEST_SHARD_DIRS.pop(id(cached[1]), None)
                _WS_MANIFEST_CACHE[key] = (sig, root)
        if isinstance(root, Mapping):
            shard_dir = _resolve_quote_shard_dir(resolved)
            if shard_dir is not None:
                _WS_MANIFEST_SHARD_DIRS[id(root)] = shard_dir
    except Exception:  # noqa: BLE001 -- no manifest is no live book, not a failure
        return None
    if not isinstance(root, Mapping) or root.get("state") != "connected":
        return None
    return root


def live_ws_snapshot(
    target_conn: sqlite3.Connection,
    root: Mapping[str, Any] | None,
    *,
    station_id: str,
    event_date: str,
    now_utc: str,
    include_listing_days: bool = False,
    quote_shard_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    """This station-day's ladder as the WS publisher holds it now, or None."""

    if not isinstance(root, Mapping):
        return None
    key = f"{station_id}|{event_date}"
    nested = (root.get("scope_manifests") or {}).get(key)
    if (
        not isinstance(nested, Mapping)
        or str(nested.get("scope_key") or "") != key
        or str(nested.get("target_local_date") or "") != event_date
    ):
        return None
    shard_dir = Path(quote_shard_dir) if quote_shard_dir is not None else _WS_MANIFEST_SHARD_DIRS.get(id(root))
    try:
        verified, quotes = load_official_ws_quotes_payload(nested)
        rows = _load_registry(
            target_conn, station_id=station_id, event_date=event_date,
            as_of_utc=now_utc, include_listing_days=include_listing_days,
        ).get(key)
        if not rows:
            return None
        merged_quotes, shard_updates = _overlay_live_quote_shards(
            quotes, shard_dir=shard_dir, now_utc=now_utc,
        )
        if shard_updates > 0:
            try:
                buckets, observed_at = _scope_quote_values(rows, merged_quotes, verified)
            except Exception:  # noqa: BLE001 -- transient shard defect falls back to manifest
                buckets, observed_at = _scope_quote_values(rows, quotes, verified)
        else:
            buckets, observed_at = _scope_quote_values(rows, quotes, verified)
    except Exception:  # noqa: BLE001
        return None
    snap_id = LIVE_BOOK_PREFIX + content_sha256({
        "schema": "p1_tail_live_ws_book_v1",
        "station_id": station_id,
        "event_date": event_date,
        "buckets": buckets,
    })[:40]
    enriched_buckets = record_and_compute_live_ws_ask_drops(
        station_id=station_id,
        event_date=event_date,
        buckets=buckets,
        observed_at=observed_at,
        shard_dir=shard_dir,
    )
    enriched_buckets = _apply_consumed_ask_depth_overlay(
        target_conn,
        station_id=station_id,
        event_date=event_date,
        buckets=enriched_buckets,
        observed_at=observed_at,
    )
    return {
        "snapshot_id": snap_id,
        "buckets": enriched_buckets,
        "observed_at": observed_at,
        "book_source": "ws_publisher_manifest",
    }


def _book(
    conn: sqlite3.Connection,
    root: Mapping[str, Any] | None,
    *,
    station_id: str,
    event_date: str,
    now_utc: str,
    fresh_seconds: float,
    live: bool,
) -> tuple[dict[str, Any] | None, str | None]:
    """The freshest ladder: the WS publisher's own, else the committed one."""

    now = _utc(now_utc)

    def fresh(book: Mapping[str, Any]) -> dict[str, Any] | None:
        try:
            age = (now - _utc(book["observed_at"])).total_seconds()
        except (TypeError, ValueError, KeyError):
            return None
        return {**book, "age_seconds": round(age, 1)} if age <= float(fresh_seconds) else None

    seen = False
    if live:
        book = live_ws_snapshot(
            conn, root, station_id=station_id, event_date=event_date,
            now_utc=now_utc, include_listing_days=True,
        )
        if book is not None:
            seen = True
            taken = fresh(book)
            if taken is not None:
                return taken, None
        # P1-8: Live path NEVER falls back to retired cold table `basket_official_ws_snapshot`.
        return None, ("book_stale" if seen else "book_unavailable")
    committed = _latest_snapshot(conn, station_id, event_date)
    if committed is not None:
        seen = True
        taken = fresh({**committed, "book_source": "committed_snapshot"})
        if taken is not None:
            return taken, None
    return None, ("book_stale" if seen else "book_unavailable")


def open_buy_orders_on_station_day(
    conn: sqlite3.Connection, station_id: str, event_date: str
) -> list[dict[str, Any]]:
    """Every BUY of any lane the venue has not answered for, newest first."""

    rows = conn.execute(
        "SELECT i.order_intent_id, i.bucket, i.state,"
        "       json_extract(i.intent_json,'$.lane'), json_extract(i.intent_json,'$.post_only'),"
        "       COALESCE(UPPER(i.side), 'YES')"
        " FROM basket_target_order_intents AS i"
        " JOIN auto_trade_decisions AS d ON d.decision_id=i.decision_id"
        " WHERE d.station_id=? AND d.event_date=? AND i.order_action='BUY'"
        "   AND i.state NOT IN ('filled','failed','cancelled')"
        " ORDER BY i.created_at DESC",
        (station_id, event_date),
    ).fetchall()
    return [
        {"order_intent_id": str(r[0]), "bucket": str(r[1] or ""), "state": str(r[2] or ""),
         "lane": str(r[3] or ""), "post_only": r[4] in (1, True, "true"), "side": str(r[5] or "YES")}
        for r in rows
    ]


def own_no_held_buckets(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
) -> set[str]:
    """Buckets on ``(station_id, event_date)`` where we hold or have an in-flight BUY NO order.

    Prevents YES lanes (``obs_vs_fc_shift``, ``seb_edge_stop``) from ever buying YES on the
    exact same bucket where our account already bought NO (anti-self-hedge floor).
    """
    held: set[str] = set()
    has_intents = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='basket_target_order_intents' LIMIT 1"
        ).fetchone()
        is not None
    )
    has_decisions = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auto_trade_decisions' LIMIT 1"
        ).fetchone()
        is not None
    )
    if has_intents and has_decisions:
        has_rec = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='basket_target_order_reconciliations' LIMIT 1"
            ).fetchone()
            is not None
        )
        rec_join = (
            " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id = i.order_intent_id"
            if has_rec
            else ""
        )
        filled_or_open_expr = (
            "(i.state = 'filled' OR COALESCE(r.filled_size, 0.0) > 0.0"
            " OR i.state NOT IN ('failed','cancelled'))"
            if has_rec
            else "(i.state NOT IN ('failed','cancelled'))"
        )
        rows = conn.execute(
            f"SELECT i.bucket"
            f" FROM basket_target_order_intents i"
            f" JOIN auto_trade_decisions d ON d.decision_id = i.decision_id"
            f"{rec_join}"
            f" WHERE d.station_id=? AND d.event_date=? AND i.order_action='BUY' AND UPPER(i.side)='NO'"
            f"   AND {filled_or_open_expr}",
            (station_id, event_date),
        ).fetchall()
        for (bkt,) in rows:
            if bkt:
                held.add(str(bkt))
    has_no_eval = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tail_overpriced_no_lane_evaluation' LIMIT 1"
        ).fetchone()
        is not None
    )
    if has_no_eval:
        for (bkt,) in conn.execute(
            "SELECT bucket FROM tail_overpriced_no_lane_evaluation"
            " WHERE station_id=? AND event_date=? AND filled_shares > 0",
            (station_id, event_date),
        ).fetchall():
            if bkt:
                held.add(str(bkt))
    return held


def rests_on_another_bucket(order: Mapping[str, Any], bucket: str, *, own_lane: str = "") -> bool:
    """Whether an open BUY is another lane's acknowledged resting rung on a different bucket."""

    return (
        order.get("post_only") is True
        and str(order.get("state")) == "submitted"
        and str(order.get("lane")) != str(own_lane)
        and str(order.get("bucket")) != str(bucket)
    )


def settle_stuck_lane_cycles(conn: sqlite3.Connection) -> int:
    """Move lane cycles left at ``submitting``/``submitted`` to ``settled``
    once every intent on them is terminal."""

    like = " OR ".join("c.cycle_id LIKE ?" for _ in LANE_CYCLE_PREFIXES)
    rows = conn.execute(
        f"SELECT c.cycle_id FROM basket_target_execution_cycles c"
        f" WHERE c.state IN ('submitting','submitted') AND ({like})"
        " AND NOT EXISTS (SELECT 1 FROM basket_target_order_intents i"
        "   WHERE i.cycle_id=c.cycle_id AND i.state NOT IN ('filled','failed','cancelled'))",
        tuple(f"{prefix}%" for prefix in LANE_CYCLE_PREFIXES),
    ).fetchall()
    now = _z(datetime.now(timezone.utc))
    for (cycle_id,) in rows:
        conn.execute(
            "UPDATE basket_target_execution_cycles SET state='settled', updated_at=? WHERE cycle_id=?",
            (now, str(cycle_id)),
        )
    return len(rows)


def _budget_dial() -> float | None:
    try:
        from .production import PRODUCTION_EXECUTION_MODE  # noqa: PLC0415
        from .runtime_config import resolve_target_remaining_budget  # noqa: PLC0415

        return float(resolve_target_remaining_budget(execution_mode=PRODUCTION_EXECUTION_MODE))
    except Exception:  # noqa: BLE001
        return None


def account_equity_table_present(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (ACCOUNT_EQUITY_TABLE,),
    ).fetchone()
    return row is not None


_RECENT_CASH_SPEND: dict[str, list[tuple[str, float]]] = {}
_RECENT_ASK_DEPTH_SPEND: dict[str, dict[tuple[str, str, str], list[tuple[str, float]]]] = {}


def _cash_scope_key(conn: sqlite3.Connection) -> str:
    try:
        for row in conn.execute("PRAGMA database_list"):
            if str(row[1]) == "main":
                db_path = str(row[2] or "").strip()
                if db_path:
                    return db_path
    except sqlite3.Error:
        pass
    return f"mem:{id(conn)}"


def record_consumed_ask_depth(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    bucket: str,
    observed_at_utc: str,
    consumed_usdc: float,
) -> None:
    """Record live top-of-book ask notional just consumed by a fill so a same-cycle
    downstream lane (e.g. OBS_A -> SEB -> OBS_B) reading the same pre-fill WS snapshot
    sees the reduced L2 depth immediately, auto-expiring once a newer WS snapshot arrives."""
    amt = float(consumed_usdc or 0.0)
    ts = str(observed_at_utc or "").strip()
    st, day, bkt = str(station_id or "").strip(), str(event_date or "").strip(), str(bucket or "").strip()
    if amt <= 1e-9 or not ts or not st or not day or not bkt:
        return
    scope_map = _RECENT_ASK_DEPTH_SPEND.setdefault(_cash_scope_key(conn), {})
    entries = scope_map.setdefault((st, day, bkt), [])
    entries.append((ts, amt))
    if len(entries) > 32:
        del entries[:-32]


def _ts_ge(fill_ts: str, obs_ts: str) -> bool:
    """Compare UTC ISO timestamps chronologically (avoids ASCII mismatch like 'Z' > '.')."""
    try:
        return _utc(fill_ts) >= _utc(obs_ts)
    except (ValueError, TypeError):
        return fill_ts >= obs_ts


def _apply_consumed_ask_depth_overlay(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    buckets: Sequence[Mapping[str, Any]],
    observed_at: str,
) -> list[dict[str, Any]]:
    """Deduct intra-cycle consumed ask USDC from any bucket whose WS snapshot ``book_observed_at``
    (or scope ``observed_at``) is older than or equal to the fill timestamp; auto-prunes once WS
    advances past the fill."""
    scope_map = _RECENT_ASK_DEPTH_SPEND.get(_cash_scope_key(conn))
    if not scope_map:
        return [dict(b) for b in buckets]
    scope_obs_ts = str(observed_at or "").strip()
    out: list[dict[str, Any]] = []
    for row in buckets:
        bkt = str(row.get("bucket") or "").strip()
        key = (str(station_id), str(event_date), bkt)
        entries = scope_map.get(key)
        if not entries:
            out.append(dict(row))
            continue
        obs_ts = str(row.get("book_observed_at") or scope_obs_ts).strip()
        if obs_ts:
            entries[:] = [(ts, amt) for ts, amt in entries if _ts_ge(ts, obs_ts)]
        if not entries:
            scope_map.pop(key, None)
            out.append(dict(row))
            continue
        rem_u = sum(amt for _ts, amt in entries)
        if rem_u <= 1e-9:
            out.append(dict(row))
            continue
        r2 = dict(row)
        lvls = r2.get("ask_levels")
        if isinstance(lvls, Sequence) and lvls:
            parsed_lvls: list[tuple[float, float, dict[str, Any]]] = []
            for lv in lvls:
                if not isinstance(lv, Mapping):
                    continue
                px = float(lv.get("price") or 0.0)
                sh = float(lv.get("shares") or 0.0)
                if px > 0.0 and sh > 0.0:
                    parsed_lvls.append((px, sh, dict(lv)))
            parsed_lvls.sort(key=lambda item: item[0])
            new_lvls: list[dict[str, Any]] = []
            for px, sh, orig in parsed_lvls:
                lv_usd = px * sh
                if rem_u >= lv_usd - 1e-9:
                    rem_u -= lv_usd
                    continue
                if rem_u > 0.0:
                    sh = max(0.0, (lv_usd - rem_u) / px)
                    rem_u = 0.0
                if sh > 1e-6:
                    new_lvls.append({**orig, "price": px, "shares": round(sh, 4)})
            r2["ask_levels"] = new_lvls
            r2["ask_available"] = bool(new_lvls)
            if new_lvls:
                r2["ask_price"] = float(new_lvls[0]["price"])
                r2["best_ask"] = float(new_lvls[0]["price"])
                r2["ask_size"] = float(new_lvls[0]["shares"])
            else:
                r2["ask_price"] = None
                r2["best_ask"] = None
                r2["ask_size"] = 0.0
        out.append(r2)
    return out


def record_cash_spend(conn: sqlite3.Connection, *, observed_at_utc: str, spent_usdc: float) -> None:
    """Record live USDC committed after the last cached account-equity snapshot."""
    amt = float(spent_usdc or 0.0)
    ts = str(observed_at_utc or "").strip()
    if amt <= 1e-9 or not ts:
        return
    bucket = _RECENT_CASH_SPEND.setdefault(_cash_scope_key(conn), [])
    bucket.append((ts, amt))
    if len(bucket) > 256:
        del bucket[:-256]


def _cash_refusal(
    conn: sqlite3.Connection,
    *,
    now_utc: str,
    needed: float,
    reserved_usdc: float = 0.0,
) -> str | None:
    """Charter 141's reading: a store with the account table but no fresh read refuses."""

    if not account_equity_table_present(conn):
        return None
    row = load_account_equity(conn, as_of_utc=now_utc)
    if row is None:
        try:
            capture_account_equity(
                conn, as_of_utc=now_utc, write=nullcontext,
                budget_usdc=_budget_dial(),
            )
        except Exception:  # noqa: BLE001
            pass
        row = load_account_equity(conn, as_of_utc=now_utc)
    if row is None:
        return "account_equity_stale"
    snap_at = str(row.get("observed_at_utc") or row.get("observed_at") or "").strip()
    recent_spent = 0.0
    scope_key = _cash_scope_key(conn)
    entries = _RECENT_CASH_SPEND.get(scope_key)
    if entries:
        if snap_at:
            entries[:] = [(ts, amt) for ts, amt in entries if ts > snap_at]
        recent_spent = sum(amt for _ts, amt in entries)
    cash = max(0.0, float(row.get("cash_usdc") or 0.0) - recent_spent - max(0.0, float(reserved_usdc)))
    if cash + 1e-9 < float(needed):
        return f"insufficient_cash:{cash:.2f}<{float(needed):.2f}"
    return None


_STATION_META_CACHE: tuple[tuple[int, int], dict[str, dict[str, str]]] | None = None
_AWC_INGRESS_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "trading" / "awc_truth_ingress_v1.json"


def _station_contract_meta() -> dict[str, dict[str, str]]:
    """Cached station_id -> {unit, settlement_timezone} from awc_truth_ingress_v1.json."""
    global _STATION_META_CACHE
    try:
        st = _AWC_INGRESS_CONFIG_PATH.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _STATION_META_CACHE is not None and _STATION_META_CACHE[0] == sig:
        return _STATION_META_CACHE[1]
    try:
        doc = json.loads(_AWC_INGRESS_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    tz_by_city = doc.get("settlement_timezones") or {}
    cities = ((doc.get("settlement_source_contract") or {}).get("cities") or {})
    meta: dict[str, dict[str, str]] = {}
    for city_slug, entry in cities.items():
        if not isinstance(entry, Mapping):
            continue
        unit = str(entry.get("unit") or "C").strip().upper()
        tz = str(tz_by_city.get(city_slug) or "").strip()
        st_id = str(entry.get("station_id") or "").strip().upper()
        if st_id:
            meta[st_id] = {"unit": unit, "settlement_timezone": tz}
        prev = entry.get("previous_station")
        if isinstance(prev, Mapping):
            prev_id = str(prev.get("station_id") or "").strip().upper()
            if prev_id and prev_id not in meta:
                meta[prev_id] = {"unit": unit, "settlement_timezone": tz}
    _STATION_META_CACHE = (sig, meta)
    return meta


def station_unit_and_timezone(
    conn: sqlite3.Connection | None,
    station_id: str,
    *,
    tz_hint: str | None = None,
) -> tuple[str, str]:
    """Resolve (unit, settlement_timezone) for a station; prefers SSOT timezone binding."""
    st = str(station_id or "").strip().upper()
    meta = _station_contract_meta().get(st) or {}
    unit = str(meta.get("unit") or ("F" if st.startswith("K") and len(st) == 4 else "C")).upper()
    tz = str(tz_hint or "").strip()
    if not tz and conn is not None:
        try:
            row = conn.execute(
                "SELECT settlement_timezone FROM calibration_station_market_timezone_binding"
                " WHERE station_id=? LIMIT 1",
                (st,),
            ).fetchone()
            if row and row[0]:
                tz = str(row[0]).strip()
        except sqlite3.Error:
            pass
    if not tz:
        tz = str(meta.get("settlement_timezone") or "").strip()
    return unit, tz


def active_window_tags_for_scope(
    *,
    station_id: str,
    event_date: str,
    tz_name: str,
    unit: str,
    now_utc_dt: datetime,
    cfg_obs: Mapping[str, Any] | None = None,
    cfg_seb: Mapping[str, Any] | None = None,
    cfg_no: Mapping[str, Any] | None = None,
    has_open_seb_position: bool = False,
) -> list[str]:
    """Return active strategy window tags (A/B/C/RB/STOP) for a station-day at ``now_utc_dt``.

    Empty list means the station is outside every enabled live trading window
    (and holds no open stop-loss position), so neither FastReact nor the live
    strategy monitor needs to spend work on it.
    """
    if not tz_name:
        return []
    try:
        loc = now_utc_dt.astimezone(ZoneInfo(str(tz_name)))
    except Exception:
        return []
    if loc.date().isoformat() != str(event_date):
        return []
    h = int(loc.hour)
    u = str(unit or "C").strip().upper()
    tags: list[str] = []
    if isinstance(cfg_obs, Mapping) and bool(cfg_obs.get("enabled")):
        if bool(cfg_obs.get("enable_sub_lane_a", True)):
            hrs_a = {int(x) for x in (cfg_obs.get("entry_local_hours_a") or (10, 11, 12))}
            units_a = {str(x).strip().upper() for x in (cfg_obs.get("allowed_units_a") or ("C",))}
            if h in hrs_a and u in units_a:
                tags.append("A")
        if bool(cfg_obs.get("enable_sub_lane_b", True)):
            hrs_b = {int(x) for x in (cfg_obs.get("entry_local_hours_b") or (13, 14, 15, 16, 17))}
            if h in hrs_b:
                tags.append("B")
        if bool(cfg_obs.get("enable_sub_lane_c", False)):
            hrs_c = {int(x) for x in (cfg_obs.get("entry_local_hours_c") or ())}
            if h in hrs_c:
                tags.append("C")
    if isinstance(cfg_seb, Mapping) and bool(cfg_seb.get("enabled")):
        hrs_rb = {int(x) for x in (cfg_seb.get("entry_local_hours") or (10, 11, 12, 13, 14, 15, 16, 17))}
        if h in hrs_rb:
            tags.append("RB")
        if has_open_seb_position:
            # Always keep STOP active on event day for open positions so confirmed
            # physical dead buckets can exit 24h (including nocturnal 23:00-06:59 warm advection).
            tags.append("STOP")
    if isinstance(cfg_no, Mapping) and bool(cfg_no.get("enabled")):
        hrs_no = {int(x) for x in (cfg_no.get("entry_local_hours") or (10, 11, 12, 13, 14, 15, 16, 17))}
        if h in hrs_no:
            tags.append("NO")
    return tags


def canonical_observation_freshness_refusal(
    canonical_conn: sqlite3.Connection | None,
    *,
    station_id: str,
    event_date: str,
    envelope_observation_id: str | None = None,
    envelope_decision_at_utc: str | None = None,
    now_utc: str | None = None,
    max_observation_age_seconds: float | None = None,
) -> str | None:
    """Block orders when archive.db already committed a newer observation than the served P1 envelope,
    or when the underlying ground observation report is older than ``max_observation_age_seconds``.
    """
    if canonical_conn is None:
        return None
    try:
        has_tbl = canonical_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='reported_trajectory_canonical_station_day_bounds'"
        ).fetchone()
        if has_tbl is None:
            return None
        row = canonical_conn.execute(
            "SELECT max_observation_id, updated_at, selected_source_lane"
            " FROM reported_trajectory_canonical_station_day_bounds"
            " WHERE station_id=? AND event_date=? LIMIT 1",
            (str(station_id), str(event_date)),
        ).fetchone()
        if row is None:
            return None
        cur_obs_id, updated_at, src_lane = str(row[0] or ""), str(row[1] or ""), str(row[2] or "").strip().lower()
        if src_lane in SOFT_PATH_SOURCE_LANES:
            has_awc_bounds = canonical_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='reported_trajectory_station_day_bounds'"
            ).fetchone()
            if has_awc_bounds is not None:
                awc_row = canonical_conn.execute(
                    "SELECT max_observation_id, updated_at"
                    " FROM reported_trajectory_station_day_bounds"
                    " WHERE source_lane='awc' AND station_id=? AND event_date=? LIMIT 1",
                    (str(station_id), str(event_date)),
                ).fetchone()
                if awc_row is not None:
                    cur_obs_id = str(awc_row[0] or "")
                    updated_at = str(awc_row[1] or "")
        env_obs = str(envelope_observation_id or "").strip()
        if env_obs and cur_obs_id and cur_obs_id != env_obs:
            return "envelope_behind_canonical_observation"
        if (
            not env_obs
            and envelope_decision_at_utc
            and updated_at
            and _utc(updated_at) > _utc(envelope_decision_at_utc)
        ):
            return "envelope_behind_canonical_observation"
        has_obs = canonical_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='reported_trajectory_observations'"
        ).fetchone()
        if has_obs is not None and now_utc:
            obs_row = canonical_conn.execute(
                "SELECT valid_at, canonical_committed_at"
                " FROM reported_trajectory_observations"
                " WHERE source_lane='awc' AND station_id=? AND valid_at<=?"
                " ORDER BY valid_at DESC LIMIT 1",
                (str(station_id), str(now_utc)),
            ).fetchone()
            if obs_row is not None:
                latest_valid_at, latest_committed_at = str(obs_row[0] or ""), str(obs_row[1] or "")
                if (
                    envelope_decision_at_utc
                    and latest_committed_at
                    and _utc(latest_committed_at) > _utc(envelope_decision_at_utc)
                ):
                    return "envelope_behind_canonical_observation"
                if (
                    max_observation_age_seconds is not None
                    and float(max_observation_age_seconds) > 0.0
                    and (src_lane == "awc" or src_lane in SOFT_PATH_SOURCE_LANES)
                    and latest_valid_at
                ):
                    obs_age = (_utc(now_utc) - _utc(latest_valid_at)).total_seconds()
                    if obs_age > float(max_observation_age_seconds):
                        return "ground_observation_report_stale"
    except Exception:  # noqa: BLE001
        return "observation_freshness_db_error"
    return None


def awc_observation_cadence_and_age(
    canonical_conn: sqlite3.Connection | None,
    *,
    station_id: str,
    now_utc: str | None,
) -> tuple[float | None, float]:
    """Return ``(awc_age_seconds, cadence_seconds)`` strictly as of ``now_utc``.

    Infers 30-min (1800s) vs 60-min (3600s) routine METAR cadence from the
    station's recent committed AWC report intervals; fails soft to
    ``(None, 3600.0)`` when no AWC observation table/rows are present.
    """
    if canonical_conn is None or not now_utc:
        return None, 3600.0
    try:
        has_obs = canonical_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='reported_trajectory_observations'"
        ).fetchone()
        if has_obs is None:
            return None, 3600.0
        now_dt = _utc(now_utc)
        rows = canonical_conn.execute(
            "SELECT valid_at, canonical_committed_at"
            " FROM reported_trajectory_observations"
            " WHERE source_lane='awc' AND station_id=? AND valid_at<=?"
            " ORDER BY valid_at DESC LIMIT 10",
            (str(station_id), str(now_utc)),
        ).fetchall()
        committed_dts: list[datetime] = []
        for va_raw, ca_raw in rows:
            if not va_raw:
                continue
            if ca_raw and _utc(str(ca_raw)) > now_dt:
                continue
            committed_dts.append(_utc(str(va_raw)))
        if not committed_dts:
            return None, 3600.0
        committed_dts.sort()
        age_sec = max(0.0, (now_dt - committed_dts[-1]).total_seconds())
        cadence_sec = 3600.0
        if len(committed_dts) >= 3:
            diffs = sorted(
                (committed_dts[i] - committed_dts[i - 1]).total_seconds()
                for i in range(1, len(committed_dts))
                if 900.0 <= (committed_dts[i] - committed_dts[i - 1]).total_seconds() <= 4500.0
            )
            if diffs and diffs[len(diffs) // 2] <= 2160.0:
                cadence_sec = 1800.0
        return age_sec, cadence_sec
    except Exception:  # noqa: BLE001
        return -1.0, 3600.0


def observation_transit_or_stale_floor_refusal(
    canonical_conn: sqlite3.Connection | None,
    *,
    station_id: str,
    now_utc: str | None,
    is_active_floor_bucket: bool = False,
    transit_lead_seconds: float = 120.0,
    max_active_floor_age_seconds: float = 1440.0,
) -> str | None:
    """Causally defer execution when a routine METAR is due/in-flight
    (``awc_age >= cadence - transit_lead_seconds``) or when buying the active
    un-cooled running-high floor bucket (``buy == min_live_bucket`` &
    ``cool < 0.15°C``) on an observation older than ``max_active_floor_age_seconds``.
    """
    age_sec, cadence_sec = awc_observation_cadence_and_age(
        canonical_conn, station_id=station_id, now_utc=now_utc
    )
    if age_sec is None:
        return None
    if age_sec < 0.0:
        return "observation_transit_db_error"
    if transit_lead_seconds >= 0.0 and age_sec >= max(600.0, cadence_sec - float(transit_lead_seconds)):
        return "due_metar_report_in_transit"
    if (
        is_active_floor_bucket
        and max_active_floor_age_seconds > 0.0
        and age_sec >= float(max_active_floor_age_seconds)
    ):
        return "active_floor_observation_stale"
    return None


def madis_soft_bucket_exceeded_refusal(
    canonical_conn: sqlite3.Connection | None,
    *,
    station_id: str,
    bucket_upper_c: float | None,
    now_utc: str | None,
    max_madis_age_seconds: float = 1200.0,
) -> str | None:
    """Soft-path intra-hour MADIS 5-min bucket-exceedance guard (never alters hard ``b0``).

    Inspects only ``qc_eligible=1`` MADIS 5-min observations strictly *after* the
    latest committed AWC report (``observed_at_utc > latest_awc_valid_at``) and
    no older than ``max_madis_age_seconds``.  When the intra-hour MADIS peak has
    already reached or exceeded the target bucket's exact upper settlement
    boundary ``bucket_upper_c`` (e.g. ``hi + 0.5°F`` on US ASOS markets), defers
    entry (``'madis_soft_bucket_exceeded'``) until the next formal AWC report
    settles.  Fails soft (returns ``None``) whenever MADIS data are absent or
    the target bucket has no upper bound.
    """
    if (
        canonical_conn is None
        or not now_utc
        or bucket_upper_c is None
        or not math.isfinite(float(bucket_upper_c))
    ):
        return None
    try:
        has_madis = canonical_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='reported_trajectory_madis_hfmetar_observations'"
        ).fetchone()
        has_obs = canonical_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='reported_trajectory_observations'"
        ).fetchone()
        if has_madis is None or has_obs is None:
            return None
        now_dt = _utc(now_utc)
        now_hi = (now_dt + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        awc_rows = canonical_conn.execute(
            "SELECT valid_at, canonical_committed_at"
            " FROM reported_trajectory_observations"
            " WHERE source_lane='awc' AND station_id=? AND valid_at<=?"
            " ORDER BY valid_at DESC LIMIT 8",
            (str(station_id), now_hi),
        ).fetchall()
        latest_awc_dt: datetime | None = None
        for va_raw, ca_raw in awc_rows:
            if not va_raw:
                continue
            va_dt = _utc(str(va_raw))
            if va_dt > now_dt:
                continue
            if ca_raw and _utc(str(ca_raw)) > now_dt:
                continue
            if latest_awc_dt is None or va_dt > latest_awc_dt:
                latest_awc_dt = va_dt
        if latest_awc_dt is None:
            return None

        madis_rows = canonical_conn.execute(
            "SELECT observed_at_utc, temperature_c, canonical_committed_at_utc"
            " FROM reported_trajectory_madis_hfmetar_observations"
            " WHERE station_id=? AND qc_eligible=1 AND observed_at_utc<=?"
            " ORDER BY observed_at_utc DESC LIMIT 24",
            (str(station_id), now_hi),
        ).fetchall()
        if not madis_rows:
            return None
        latest_madis_dt: datetime | None = None
        since_awc_temps: list[float] = []
        for obs_raw, temp_raw, comm_raw in madis_rows:
            if not obs_raw or temp_raw is None:
                continue
            obs_dt = _utc(str(obs_raw))
            if obs_dt > now_dt:
                continue
            if comm_raw and _utc(str(comm_raw)) > now_dt:
                continue
            if latest_madis_dt is None or obs_dt > latest_madis_dt:
                latest_madis_dt = obs_dt
            if obs_dt > latest_awc_dt:
                temp_v = float(temp_raw)
                if math.isfinite(temp_v):
                    since_awc_temps.append(temp_v)
        if latest_madis_dt is None or not since_awc_temps:
            return None
        madis_age = (now_dt - latest_madis_dt).total_seconds()
        if madis_age < 0.0 or madis_age > float(max_madis_age_seconds):
            return None
        if max(since_awc_temps) >= float(bucket_upper_c) - 1e-4:
            return "madis_soft_bucket_exceeded"
    except Exception:  # noqa: BLE001
        return "madis_soft_check_db_error"
    return None


# ---------------------------------------------------------------------------
# Frozen Morning Solar-Progress Gate (Combination 1: SEB_2 + OBS_3b)
# PARAMETER BUDGET FROZEN: shared breakup constant tau = 0.12, SEB dawn floor
# tau = 0.05 + near-0°C frost latent-heat gate, and overnight frontal lock
# exemption. Do NOT stack station/geographic or piecemeal temperature patches.
# ---------------------------------------------------------------------------
MORNING_SOLAR_TAU_BREAKUP: float = 0.12
SEB_SOLAR_TAU_DAWN_FLOOR: float = 0.05
FROST_LATENT_PIN_MAX_TEMP_C: float = 3.0
FROST_LATENT_PIN_MIN_REM_CLIMB_C: float = 1.20
OVERNIGHT_LOCK_MIN_COOL_C: float = 0.80
OVERNIGHT_LOCK_MAX_REM_CLIMB_C: float = 0.80


def is_overnight_frontal_peak_locked(
    *,
    rmax_c: float | None,
    cooling_from_peak_c: float | None,
    p0_mu_c: float | None,
) -> bool:
    """True when an overnight cold front already set T_max near/above P0_mu and cooled >= 0.80°C."""
    if (
        rmax_c is None
        or p0_mu_c is None
        or not math.isfinite(float(rmax_c))
        or not math.isfinite(float(p0_mu_c))
    ):
        return False
    cool = (
        max(0.0, float(cooling_from_peak_c))
        if (cooling_from_peak_c is not None and math.isfinite(float(cooling_from_peak_c)))
        else 0.0
    )
    rem_p0_climb = float(p0_mu_c) - float(rmax_c)
    return bool(cool >= OVERNIGHT_LOCK_MIN_COOL_C and rem_p0_climb <= OVERNIGHT_LOCK_MAX_REM_CLIMB_C)


def morning_solar_tau_requirement(
    *,
    lane_kind: str,
    tau: float | None,
    rmax_c: float | None,
    cooling_from_peak_c: float | None,
    p0_mu_c: float | None,
    snow_melt_pin: float | None = 0.0,
) -> float:
    """Return required minimum morning solar progress ``tau`` under frozen Combination 1 (or ``-1.0`` if exempt).

    - Overnight frontal peak exemption: ``cool >= 0.80°C`` and ``p0_mu - rmax <= 0.80°C`` -> ``-1.0``.
    - ``obs_vs_fc_shift_a`` (``OBS_3b``): unified ``tau >= 0.12`` across all stations (zero geographic splits).
    - ``seb_edge_stop`` (``SEB_2``): ``tau >= 0.12`` during near-0°C frost / snow-melt latent pinning
      (``T_obs <= 3.0°C`` with ``p0_mu - rmax > 1.20°C``, or ``snow_melt_pin > 0.05``), else ``tau >= 0.05``.
    """
    if tau is None or not math.isfinite(float(tau)):
        return -1.0
    if is_overnight_frontal_peak_locked(
        rmax_c=rmax_c,
        cooling_from_peak_c=cooling_from_peak_c,
        p0_mu_c=p0_mu_c,
    ):
        return -1.0
    if lane_kind == "obs_vs_fc_shift_a":
        return MORNING_SOLAR_TAU_BREAKUP
    if lane_kind == "seb_edge_stop":
        cool = (
            max(0.0, float(cooling_from_peak_c))
            if (cooling_from_peak_c is not None and math.isfinite(float(cooling_from_peak_c)))
            else 0.0
        )
        snow_pin = (
            max(0.0, float(snow_melt_pin))
            if (snow_melt_pin is not None and math.isfinite(float(snow_melt_pin)))
            else 0.0
        )
        has_bounds = (
            rmax_c is not None
            and p0_mu_c is not None
            and math.isfinite(float(rmax_c))
            and math.isfinite(float(p0_mu_c))
        )
        is_frost_pin = bool(
            (
                has_bounds
                and (float(rmax_c) - cool) <= FROST_LATENT_PIN_MAX_TEMP_C
                and (float(p0_mu_c) - float(rmax_c)) > FROST_LATENT_PIN_MIN_REM_CLIMB_C
            )
            or snow_pin > 0.05
        )
        return MORNING_SOLAR_TAU_BREAKUP if is_frost_pin else SEB_SOLAR_TAU_DAWN_FLOOR
    return -1.0


def morning_solar_tau_refusal(
    *,
    lane_kind: str,
    local_hour: int,
    tau: float | None,
    rmax_c: float | None,
    cooling_from_peak_c: float | None,
    p0_mu_c: float | None,
    snow_melt_pin: float | None = 0.0,
    max_morning_hour: int = 13,
) -> str | None:
    """Return ``'morning_solar_tau_below_breakup'`` when morning ``tau`` is below frozen physical threshold."""
    if int(local_hour) > int(max_morning_hour) or tau is None or not math.isfinite(float(tau)):
        return None
    req_tau = morning_solar_tau_requirement(
        lane_kind=lane_kind,
        tau=tau,
        rmax_c=rmax_c,
        cooling_from_peak_c=cooling_from_peak_c,
        p0_mu_c=p0_mu_c,
        snow_melt_pin=snow_melt_pin,
    )
    if req_tau > 0.0 and float(tau) < req_tau - 1e-9:
        return "morning_solar_tau_below_breakup"
    return None
