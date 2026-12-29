"""Unit and integration tests for Dual-Model Overpriced-Tail NO-Buy Lane (``tail_overpriced_no``)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bayes_basket_target import lane_common as LC  # noqa: E402
from bayes_basket_target import lane_orders  # noqa: E402
from bayes_basket_target import seb_edge_stop_lane as SEB  # noqa: E402
from bayes_basket_target import strategy_lanes  # noqa: E402
from bayes_basket_target import tail_overpriced_no_lane as NO  # noqa: E402
from bayes_basket_target.contracts import (  # noqa: E402
    P0_MOS_POSTERIOR_VERSION,
    ProbabilityEnvelope,
    content_sha256,
)
from bayes_basket_target.mos_increment_likelihood import finite_geometry  # noqa: E402
from bayes_basket_target.ssot import apply_production_ssot_schema  # noqa: E402

ORDERED_C = ["<=18°C", "19°C", "20°C", "21°C", "22°C", "23°C", ">=24°C"]
INTERVALS_C = {
    "<=18°C": [None, 18.5],
    "19°C": [18.5, 19.5],
    "20°C": [19.5, 20.5],
    "21°C": [20.5, 21.5],
    "22°C": [21.5, 22.5],
    "23°C": [22.5, 23.5],
    ">=24°C": [23.5, None],
}
GEOM_C = finite_geometry(ORDERED_C, INTERVALS_C)


def _fill_transport(sent: list, *, fill: bool = True):
    def transport(path: str, payload: dict[str, Any]) -> dict[str, Any]:
        sent.append((path, payload))
        if not fill:
            return {"ok": True, "orderID": f"0xkill{len(sent)}", "status": "unmatched"}
        notional = round(float(payload["size"]) * float(payload["price"]), 2)
        return {
            "ok": True,
            "orderID": f"0xfill{len(sent)}",
            "status": "matched",
            "size_matched": payload["size"],
            "exchange_response": {"makingAmount": notional, "takingAmount": payload["size"]},
        }

    return transport


def _book_rows(
    ordered: list[str],
    asks: dict[str, float],
    bids: dict[str, float],
    bid_levels_map: dict[str, list[dict[str, float]]] | None = None,
    bid_depths: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    rows = []
    for idx, b in enumerate(ordered):
        ba = asks[b]
        bp = bids[b]
        bsz = float((bid_depths or {}).get(b, 80.0))
        b_lvls = (bid_levels_map or {}).get(b) or [{"price": bp, "shares": bsz}]
        rows.append(
            {
                "ordinal": idx,
                "bucket": b,
                "best_ask": ba,
                "bid_price": bp,
                "ask_available": True,
                "bid_available": True,
                "ask_levels": [{"price": ba, "shares": 80.0}],
                "bid_levels": b_lvls,
                "price_tick_size": 0.01,
                "min_order_size": 5.0,
            }
        )
    return rows


def _seed_store(
    tmp_path: Path,
    *,
    conn: sqlite3.Connection | None = None,
    station: str = "ZUUU",
    day: str = "2026-12-01",
    tz: str = "Asia/Shanghai",
    mu_fut_c: float = 20.0,
    sigma_fut_c: float = 0.50,
    nu: float = 8.0,
    evidence_hour: int = 12,
    decision_at_utc: str = "2026-12-01T04:05:00Z",
    fresh_until_utc: str = "2026-12-01T06:05:00Z",
    book_observed_at: str = "2026-12-01T04:06:00Z",
    p1_probabilities: dict[str, float] | None = None,
    asks: dict[str, float] | None = None,
    bids: dict[str, float] | None = None,
    bid_depths: dict[str, float] | None = None,
    bid_levels_map: dict[str, list[dict[str, float]]] | None = None,
    cash_usdc: float = 100.0,
) -> sqlite3.Connection:
    if conn is None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(tmp_path / "ssot.db", isolation_level=None)
        apply_production_ssot_schema(conn)
    ordinals = {b: i for i, b in enumerate(ORDERED_C)}
    p0_vec = {
        "<=18°C": 0.02,
        "19°C": 0.14,
        "20°C": 0.56,
        "21°C": 0.22,
        "22°C": 0.04,
        "23°C": 0.015,
        ">=24°C": 0.005,
    }
    p0_env = ProbabilityEnvelope.from_mapping(
        {
            "checkpoint_id": f"p0_root_no_{station}",
            "stage": "P0",
            "station_id": station,
            "event_date": day,
            "settlement_timezone": tz,
            "decision_at_utc": "2026-12-01T00:00:00Z",
            "fresh_until_utc": "2026-12-01T16:00:00Z",
            "bucket_ordinals": ordinals,
            "probabilities": p0_vec,
            "posterior_version": "p0_ngr_v11",
            "posterior_sha256": "b" * 64,
            "bridge_sha256": "c" * 64,
            "lineage": {"kind": "test_p0"},
        }
    )
    conn.execute(
        "INSERT INTO basket_probability_envelope(checkpoint_id,stage,station_id,event_date,"
        "settlement_timezone,decision_at_utc,fresh_until_utc,bucket_ordinals_json,"
        "probabilities_json,posterior_version,posterior_sha256,bridge_sha256,"
        "lineage_json,content_sha256,state,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'COMMITTED',?)",
        (
            p0_env.checkpoint_id,
            p0_env.stage,
            p0_env.station_id,
            p0_env.event_date,
            p0_env.settlement_timezone,
            p0_env.decision_at_utc,
            p0_env.fresh_until_utc,
            json.dumps(p0_env.bucket_ordinals),
            json.dumps(p0_env.probabilities),
            p0_env.posterior_version,
            p0_env.posterior_sha256,
            p0_env.bridge_sha256,
            json.dumps(p0_env.lineage),
            p0_env.content_sha256,
            p0_env.decision_at_utc,
        ),
    )

    p1_probs = p1_probabilities or {
        "<=18°C": 0.01,
        "19°C": 0.14,
        "20°C": 0.65,
        "21°C": 0.16,
        "22°C": 0.025,
        "23°C": 0.01,
        ">=24°C": 0.005,
    }
    upd = {
        "schema": "mos_bayes_update_v10",
        "evidence_hour": int(evidence_hour),
        "forecast_tmax_c": 20.5,
        "delta_total_c": round(mu_fut_c - 20.5, 4),
        "sky_forcing_c": 0.0,
        "geometry": GEOM_C,
        "root_checkpoint_id": p0_env.checkpoint_id,
        "root_content_sha256": p0_env.content_sha256,
        "seb_bayes_p1": {
            "mu_fut_c": float(mu_fut_c),
            "sigma_fut_c": float(sigma_fut_c),
            "nu": float(nu),
            "excluded_indices": [],
            "tau": 0.55,
            "rad_forcing_c": 0.0,
            "wind_forcing_c": 0.0,
            "upper_air_forcing_c": 0.0,
            "raw_expected_tmax_c": float(mu_fut_c),
        },
        "math_receipt": {
            "mu_fut_c": float(mu_fut_c),
            "effective_noise_sd_c": float(sigma_fut_c),
            "nu": float(nu),
            "tau": 0.55,
            "cooling_from_peak_c": 0.0,
            "sky_forcing_c": 0.0,
            "wind_forcing_c": 0.0,
            "excluded_indices": [],
        },
    }
    p1_env = ProbabilityEnvelope.from_mapping(
        {
            "checkpoint_id": f"p1_no_test_h12_{station}",
            "stage": "P1",
            "station_id": station,
            "event_date": day,
            "settlement_timezone": tz,
            "decision_at_utc": decision_at_utc,
            "fresh_until_utc": fresh_until_utc,
            "bucket_ordinals": ordinals,
            "probabilities": p1_probs,
            "posterior_version": P0_MOS_POSTERIOR_VERSION,
            "posterior_sha256": "d" * 64,
            "bridge_sha256": "e" * 64,
            "lineage": {
                "p0_root_checkpoint_id": p0_env.checkpoint_id,
                "p0_root_content_sha256": p0_env.content_sha256,
                "mos_evidence_valid_until_utc": fresh_until_utc,
                "mos_bayes_evidence_mode": "FULL_SAT_MOS",
                "mos_satellite_source_mode": "HIMAWARI_L2",
                "mos_bayes_sky_forcing_c": "0.0",
                "mos_bayes_native_shape_systems": "IFS,GFS,ICON",
                "hard_excluded_buckets": "NONE",
                "mos_bayes_update_json": json.dumps(upd, sort_keys=True),
            },
        }
    )
    conn.execute(
        "INSERT INTO basket_probability_envelope(checkpoint_id,stage,station_id,event_date,"
        "settlement_timezone,decision_at_utc,fresh_until_utc,bucket_ordinals_json,"
        "probabilities_json,posterior_version,posterior_sha256,bridge_sha256,"
        "lineage_json,content_sha256,state,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'COMMITTED',?)",
        (
            p1_env.checkpoint_id,
            p1_env.stage,
            p1_env.station_id,
            p1_env.event_date,
            p1_env.settlement_timezone,
            p1_env.decision_at_utc,
            p1_env.fresh_until_utc,
            json.dumps(p1_env.bucket_ordinals),
            json.dumps(p1_env.probabilities),
            p1_env.posterior_version,
            p1_env.posterior_sha256,
            p1_env.bridge_sha256,
            json.dumps(p1_env.lineage),
            p1_env.content_sha256,
            decision_at_utc,
        ),
    )

    default_bids = bids or {
        "<=18°C": 0.02,
        "19°C": 0.14,
        "20°C": 0.42,
        "21°C": 0.18,
        "22°C": 0.28,
        "23°C": 0.22,
        ">=24°C": 0.02,
    }
    default_asks = asks or {b: min(0.99, round(v + 0.03, 2)) for b, v in default_bids.items()}
    rows = _book_rows(
        ORDERED_C,
        default_asks,
        default_bids,
        bid_levels_map=bid_levels_map,
        bid_depths=bid_depths,
    )
    snap_id = f"snap_{station}_{day}_1"
    conn.execute(
        "INSERT INTO basket_official_ws_snapshot("
        " snapshot_id, market_id, station_id, event_date, settlement_timezone, sequence,"
        " observed_at, quote_version, quote_observed_at, quote_expires_at,"
        " quote_freshness_policy_sha256, quote_source, inventory_version, order_state_version,"
        " remaining_budget_usdc, buckets_json, cash_phase_input_json, content_sha256,"
        " state, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            snap_id,
            f"mkt_{station}_{day}",
            station,
            day,
            tz,
            1,
            book_observed_at,
            "qv1",
            book_observed_at,
            "2026-12-01T16:00:00Z",
            "d" * 64,
            "OFFICIAL_CLOB_WS",
            "iv1",
            "ov1",
            float(cash_usdc),
            json.dumps(rows),
            "{}",
            content_sha256({"s": snap_id, "r": rows}),
            "COMMITTED",
            book_observed_at,
        ),
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS basket_target_market_registry ("
        " station_id TEXT, event_date TEXT, outcome TEXT, settlement_unit TEXT,"
        " yes_token TEXT, no_token TEXT, registry_json TEXT, market_accepting_orders INTEGER, refreshed_at TEXT)"
    )
    for i, b in enumerate(ORDERED_C):
        reg_json = json.dumps(
            {
                "order_min_size": 5.0,
                "order_price_min_tick_size": 0.01,
                "no_token": f"tok_no_{station}_{i}",
            }
        )
        conn.execute(
            "INSERT INTO basket_target_market_registry(station_id,event_date,outcome,"
            "settlement_unit,yes_token,no_token,registry_json,market_accepting_orders,refreshed_at)"
            " VALUES(?,?,?,?,?,?,?,1,?)",
            (station, day, b, "C", f"tok_yes_{station}_{i}", f"tok_no_{station}_{i}", reg_json, book_observed_at),
        )
    return conn


# ---------------------------------------------------------------------------
# 1. Production config & dial contract


def test_shipped_production_config_has_v1_disabled_and_v2_w2_five_order_canary() -> None:
    # Legacy fallback v1 remains disabled
    v1_cfg = strategy_lanes.load_strategy_lanes(strategy_lanes.DEFAULT_PATH)["lanes"][
        strategy_lanes.LANE_TAIL_OVERPRICED_NO
    ]
    assert v1_cfg["enabled"] is False, "v1 fallback must stay disabled"
    assert v1_cfg["rule"] == "tail_overpriced_no_tier_a_v1"

    # Active v2 pointer serves Scheme W2 + 5-order live canary hard latch
    cfg = strategy_lanes.lane_settings(strategy_lanes.LANE_TAIL_OVERPRICED_NO)
    assert strategy_lanes.LANE_TAIL_OVERPRICED_NO in strategy_lanes.KNOWN_LANES
    assert cfg["enabled"] is True
    assert cfg["rule"] == "tail_overpriced_no_w2_therm_tau50_bayes_v1"
    assert cfg["selection_mode"] == "zero_magic_w3"
    assert cfg["stake_usdc"] == 4.0
    assert cfg["max_leg_notional_usdc"] == 4.5
    assert cfg["kelly_sizing_enabled"] is False
    assert cfg["station_day_complement"] is True
    assert cfg["forbid_upper_open_bucket"] is True
    assert cfg["forbid_mkt_mode"] is True
    assert cfg["use_bayes_posterior_max"] is True
    assert cfg["warm_side_guard"] == "cold_or_tau50"
    assert cfg["steady_min_kelly_f"] == pytest.approx(0.28)
    assert cfg["max_yes_prob_kelly_mult"] == pytest.approx(1.0)
    assert cfg["max_model_prob"] == pytest.approx(0.28)
    assert cfg["max_no_ask"] == pytest.approx(0.85)
    assert cfg["max_spread"] == pytest.approx(0.10)
    assert cfg["max_live_filled_orders_cap"] == 5
    assert cfg["entry_local_hours"] == list(range(7, 21))
    assert cfg["max_daily_cost_usdc"] == 50.0

    # Dials registered & bounded
    assert strategy_lanes.STAKE_DIALS[strategy_lanes.LANE_TAIL_OVERPRICED_NO]["bounds"] == (3.0, 100.0)
    assert strategy_lanes.DAILY_COST_DIALS[strategy_lanes.LANE_TAIL_OVERPRICED_NO]["bounds"] == (10.0, 10000.0)
    assert strategy_lanes.validate_lane_stake("tail_overpriced_no", 4.0) == 4.0
    assert strategy_lanes.validate_lane_daily_cost("tail_overpriced_no", 50.0) == 50.0


def test_active_window_tags_for_scope_respects_tail_no_flag_and_hours() -> None:
    cfg_off = {"enabled": False}
    cfg_no_on = {"enabled": True, "entry_local_hours": list(range(10, 18))}
    assert LC.active_window_tags_for_scope(
        station_id="ZUUU",
        event_date="2026-12-01",
        tz_name="Asia/Shanghai",
        unit="C",
        now_utc_dt=datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc),  # 12:00 local
        cfg_obs=cfg_off,
        cfg_seb=cfg_off,
        cfg_no=cfg_no_on,
    ) == ["NO"]
    assert LC.active_window_tags_for_scope(
        station_id="ZUUU",
        event_date="2026-12-01",
        tz_name="Asia/Shanghai",
        unit="C",
        now_utc_dt=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),  # 18:00 local (outside 10..17h)
        cfg_obs=cfg_off,
        cfg_seb=cfg_off,
        cfg_no=cfg_no_on,
    ) == []
    assert LC.active_window_tags_for_scope(
        station_id="ZUUU",
        event_date="2026-12-01",
        tz_name="Asia/Shanghai",
        unit="C",
        now_utc_dt=datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc),
        cfg_obs=cfg_off,
        cfg_seb=cfg_off,
        cfg_no={"enabled": False, "entry_local_hours": list(range(10, 18))},
    ) == []


# ---------------------------------------------------------------------------
# 2. Candidate selection & NO liquidity sizing


def test_select_tail_overpriced_no_candidate_dual_model_and_anti_hedge() -> None:
    p1 = {"<=18°C": 0.01, "19°C": 0.15, "20°C": 0.60, "21°C": 0.12, "22°C": 0.04, "23°C": 0.05, ">=24°C": 0.03}
    p_seb = {"<=18°C": 0.01, "19°C": 0.14, "20°C": 0.58, "21°C": 0.08, "22°C": 0.05, "23°C": 0.12, ">=24°C": 0.02}
    # 21°C: P1=0.12 > 0.10 -> rejected
    # 23°C: P_seb=0.12 > 0.10 -> rejected even though P1=0.05
    # 22°C: max=0.05 <= 0.10, bid=0.30, edge=0.25 -> highest qualifying
    # >=24°C: max=0.03 <= 0.10, bid=0.22, edge=0.19 -> second qualifying
    bids = {"<=18°C": 0.05, "19°C": 0.15, "20°C": 0.45, "21°C": 0.25, "22°C": 0.30, "23°C": 0.35, ">=24°C": 0.22}
    asks = {b: round(v + 0.04, 2) for b, v in bids.items()}
    book = _book_rows(ORDERED_C, asks, bids)

    res = NO.select_tail_overpriced_no_candidate(
        ordered_buckets=ORDERED_C,
        p1_probabilities=p1,
        p_seb=p_seb,
        book_buckets=book,
    )
    assert res["refusal"] is None
    assert res["selected"]["bucket"] == "22°C"
    assert res["selected"]["max_model_prob"] == 0.05
    assert res["selected"]["no_edge"] == 0.25

    # Blocking 22°C (own YES held) falls back cleanly to >=24°C
    res_blocked = NO.select_tail_overpriced_no_candidate(
        ordered_buckets=ORDERED_C,
        p1_probabilities=p1,
        p_seb=p_seb,
        book_buckets=book,
        blocked_buckets=["22°C"],
    )
    assert res_blocked["selected"]["bucket"] == ">=24°C"

    # Wide spread (> 0.12) is rejected
    wide_asks = {**asks, "22°C": 0.45, ">=24°C": 0.38}
    res_wide = NO.select_tail_overpriced_no_candidate(
        ordered_buckets=ORDERED_C,
        p1_probabilities=p1,
        p_seb=p_seb,
        book_buckets=_book_rows(ORDERED_C, wide_asks, bids),
    )
    assert res_wide["selected"] is None
    assert res_wide["refusal"] == "spread_too_wide"


def test_size_no_taker_take_prefers_zero_tick_and_walks_one_tick_when_thin() -> None:
    # Healthy top-of-book YES bid 0.30 -> NO ask = 0.70, 50 shares available -> 0-tick fill
    book_deep = {
        "bid_price": 0.30,
        "best_ask": 0.33,
        "bid_levels": [{"price": 0.30, "shares": 50.0}],
        "ask_levels": [{"price": 0.33, "shares": 50.0}],
    }
    sz = NO.size_no_taker_take(book_deep, 5.5, hard_cap_usdc=6.0, tick_size=0.01)
    assert sz["refusal"] is None
    assert sz["limit_price"] == 0.70
    assert sz["shares"] >= 5.0
    assert sz["cost_usdc"] <= 6.0 + 1e-9

    # Thin top-of-book YES bid (only 3 shares at 0.30), but 20 shares at 0.29 -> walks 1 tick to NO=0.71
    book_thin_top = {
        "bid_price": 0.30,
        "best_ask": 0.33,
        "bid_levels": [
            {"price": 0.30, "shares": 3.0},
            {"price": 0.29, "shares": 20.0},
        ],
        "ask_levels": [{"price": 0.33, "shares": 50.0}],
    }
    sz_walk = NO.size_no_taker_take(book_thin_top, 5.5, hard_cap_usdc=6.0, tick_size=0.01, walk_ticks=1)
    assert sz_walk["refusal"] is None
    assert sz_walk["limit_price"] == 0.71
    assert sz_walk["cost_usdc"] <= 6.0 + 1e-9

    # If walk_ticks=0, refuses thin top-of-book
    sz_no_walk = NO.size_no_taker_take(book_thin_top, 5.5, hard_cap_usdc=6.0, tick_size=0.01, walk_ticks=0)
    assert sz_no_walk["refusal"].startswith("thin_bid_depth_shares")


# ---------------------------------------------------------------------------
# 3. End-to-end execution: disabled guard, anti-hedge, FOK BUY NO, budget caps


def test_execute_tail_overpriced_no_paused_when_disabled(tmp_path: Path) -> None:
    conn = _seed_store(tmp_path)
    sent: list = []
    rec = NO.execute_tail_overpriced_no(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T04:06:10Z",
        live_submit_authorized=True,
        settings={"enabled": False},
        pause_flag_path=tmp_path / "no_pause.flag",
    )
    assert rec["state"] == "lane_paused"
    assert sent == []
    assert rec["submitted"] == 0


def test_execute_tail_overpriced_no_happy_path_and_anti_hedge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(SEB, "assert_mos_current_root", lambda *a, **kw: None)
    conn = _seed_store(tmp_path)

    # Simulate obs_vs_fc_shift already holding YES on 22°C (the highest-edge NO bucket).
    conn.execute(
        "CREATE TABLE IF NOT EXISTS obs_vs_fc_shift_lane_evaluation ("
        " lane TEXT, station_id TEXT, event_date TEXT, bucket TEXT, shadow_control INTEGER, filled_shares REAL)"
    )
    conn.execute(
        "INSERT INTO obs_vs_fc_shift_lane_evaluation VALUES (?,?,?,?,0,10.0)",
        (strategy_lanes.LANE_OBS_VS_FC_SHIFT, "ZUUU", "2026-12-01", "22°C"),
    )

    sent: list = []
    rec = NO.execute_tail_overpriced_no(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T04:06:10Z",
        live_submit_authorized=True,
        settings={
            "enabled": True,
            "selection_mode": "legacy_v1",
            "station_day_complement": False,
            "max_live_filled_orders_cap": 0,
            "live_ws_book": False,
            "stake_usdc": 6.0,
            "max_daily_cost_usdc": 60.0,
        },
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=tmp_path / "no_pause.flag",
    )
    assert rec["state"] == "ok"
    assert rec["planned"] == 1
    assert rec["submitted"] == 1
    assert rec["filled"] == 1
    assert len(sent) == 1

    _, payload = sent[0]
    # Must NOT hedge 22°C; falls cleanly onto 23°C
    assert rec["receipts"][0]["bucket"] == "23°C"
    assert payload["outcome_side"] == "NO"
    assert payload["side"] == "BUY"
    assert payload["order_type"] == "FOK"
    assert payload["post_only"] is False
    assert payload["token_id"] == "tok_no_ZUUU_5"
    assert round(float(payload["price"]) * float(payload["size"]), 6) <= 6.0 + 1e-6

    # Persisted evaluation row
    row = conn.execute(
        f"SELECT bucket, side, sent, filled_shares, refusal FROM {NO.EVALUATION_TABLE}"
    ).fetchone()
    assert row is not None
    assert row[0] == "23°C"
    assert row[1] == "NO"
    assert row[2] == 1
    assert float(row[3]) > 0.0
    assert row[4] is None

    # Second call same station-day hits max_entries_reached (1 entry per station-day)
    rec2 = NO.execute_tail_overpriced_no(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T04:06:20Z",
        live_submit_authorized=True,
        settings={
            "enabled": True,
            "selection_mode": "legacy_v1",
            "station_day_complement": False,
            "max_live_filled_orders_cap": 0,
            "live_ws_book": False,
            "stake_usdc": 6.0,
        },
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=tmp_path / "no_pause.flag",
    )
    assert rec2["skipped"].get("max_entries_reached") == 1
    assert len(sent) == 1


def test_execute_tail_overpriced_no_respects_operator_stake_dial_and_daily_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(SEB, "assert_mos_current_root", lambda *a, **kw: None)

    # Dial lowered to 4.0U -> leg notional strictly <= 4.0U
    conn = _seed_store(tmp_path / "dial4")
    sent: list = []
    rec = NO.execute_tail_overpriced_no(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T04:06:10Z",
        live_submit_authorized=True,
        settings={"enabled": True, "live_ws_book": False, "stake_usdc": 4.0, "max_daily_cost_usdc": 60.0},
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=tmp_path / "no_pause.flag",
    )
    assert rec["filled"] == 1
    assert rec["receipts"][0]["cost_usdc"] <= 4.0 + 1e-6

    # Daily budget cap tighter than cost -> refused with daily_budget_exhausted
    conn_cap = _seed_store(tmp_path / "cap")
    sent_cap: list = []
    rec_cap = NO.execute_tail_overpriced_no(
        conn_cap,
        transport=_fill_transport(sent_cap),
        now_utc="2026-12-01T04:06:10Z",
        live_submit_authorized=True,
        settings={"enabled": True, "live_ws_book": False, "stake_usdc": 6.0, "max_daily_cost_usdc": 2.0},
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=tmp_path / "no_pause.flag",
    )
    assert rec_cap["planned"] == 0
    assert sent_cap == []
    assert any(r["refusal"].startswith("daily_budget_exhausted") for r in rec_cap["refusals"])


# ---------------------------------------------------------------------------
# 4. Live control server & frontend switch/budget buttons


def test_live_control_server_switch_and_budget_dials_for_tail_no(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import live_control_server as lcs

    lanes_file = tmp_path / "strategy_lanes_v1.json"
    lanes_file.write_text(
        json.dumps(
            {
                "schema": strategy_lanes.SCHEMA,
                "lanes": {
                    "obs_vs_fc_shift": {"enabled": True, "stake_usdc": 6.0, "stake_usdc_a": 6.0, "stake_usdc_b": 6.0, "max_daily_cost_usdc": 100.0},
                    "seb_edge_stop": {"enabled": True, "stake_usdc": 6.0, "max_daily_cost_usdc": 100.0},
                    "tail_overpriced_no": {"enabled": False, "stake_usdc": 6.0, "max_daily_cost_usdc": 60.0},
                    "certain_win_recycle": {"enabled": True},
                },
            }
        ),
        encoding="utf-8",
    )
    audit_file = tmp_path / "audit.jsonl"
    monkeypatch.setattr(lcs, "STRATEGY_LANES_PATH", lanes_file)
    monkeypatch.setattr(lcs, "AUDIT_PATH", audit_file)
    monkeypatch.setattr(
        lcs,
        "state",
        lambda: {
            "strategy_lanes": lcs._strategy_lanes_state(),
            "lane_stakes": lcs._lane_stakes_state(),
            "lane_daily_costs": lcs._lane_daily_costs_state(),
        },
    )

    st_on = lcs.set_lane_enabled("tail_overpriced_no", True, by="test")
    assert st_on["strategy_lanes"]["lanes"]["tail_overpriced_no"]["enabled"] is True

    st_stake = lcs.set_lane_stake("tail_overpriced_no", 8.0)
    assert st_stake["lane_stakes"]["tail_overpriced_no"]["stake_usdc"] == 8.0

    st_day = lcs.set_lane_daily_cost("tail_overpriced_no", 90.0)
    assert st_day["lane_daily_costs"]["tail_overpriced_no"]["max_daily_cost_usdc"] == 90.0

    st_off = lcs.set_lane_enabled("tail_overpriced_no", False, by="test")
    assert st_off["strategy_lanes"]["lanes"]["tail_overpriced_no"]["enabled"] is False

    saved = json.loads(lanes_file.read_text(encoding="utf-8"))
    assert saved["lanes"]["tail_overpriced_no"]["enabled"] is False
    assert saved["lanes"]["tail_overpriced_no"]["stake_usdc"] == 8.0
    assert saved["lanes"]["tail_overpriced_no"]["max_daily_cost_usdc"] == 90.0
    assert len(audit_file.read_text(encoding="utf-8").strip().splitlines()) == 4


def test_dashboard_assets_wire_tail_no_switch_and_budget_knobs() -> None:
    js02 = (ROOT / "scripts/dashboard_assets/app_02_lanes_and_money.js").read_text(encoding="utf-8")
    js01 = (ROOT / "scripts/dashboard_assets/app_01_core_and_lanes.js").read_text(encoding="utf-8")
    for token in (
        'tail_overpriced_no: lcStakeKnob("tail_overpriced_no", "lc-tail-overpriced-no"',
        'tail_overpriced_no_daily: lcDailyCostKnob("tail_overpriced_no", "lc-tail-overpriced-no-daily"',
        'laneSwitch("tail_overpriced_no")',
        'obsStakeKnob("tail_overpriced_no"',
        'dailyCostKnob("tail_overpriced_no", "tail_overpriced_no_daily"',
        'tail_overpriced_no: {name:"双模证伪 NO 线"',
    ):
        assert token in js02, f"missing control token in app_02_lanes_and_money.js: {token}"
    assert 'tail_overpriced_no:"双模证伪NO线"' in js01


def test_tail_no_lane_cost_today_uses_actual_notional_and_event_date_isolation() -> None:
    conn = sqlite3.connect(":memory:")
    NO.ensure_lane_schema(conn)
    # FOK price-improved fill on 2026-12-10: filled_shares * price = 6.20 > matched_notional_usdc = 5.90
    conn.execute(
        f"INSERT INTO {NO.EVALUATION_TABLE}(evaluation_id, lane, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, price, shares, cost_usdc, fee_usdc_est, sent, filled_shares, send_json)"
        " VALUES('day10_fill', ?, 'KMIA', '2026-12-10', '84-85°F', 'NO', '2026-12-10T18:00:00Z', 12, 'v1', 0.62, 9.5, 5.90, 0.0, 1, 10.0,"
        " '{\"event_type\":\"FILL\",\"matched_notional_usdc\":5.90}')",
        (NO.LANE,),
    )
    # Cross-UTC-midnight 2026-12-11 NZWN order evaluated at 2026-12-10T21:59:00Z
    conn.execute(
        f"INSERT INTO {NO.EVALUATION_TABLE}(evaluation_id, lane, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, price, shares, cost_usdc, fee_usdc_est, sent, filled_shares, send_json)"
        " VALUES('day11_nzwn', ?, 'NZWN', '2026-12-11', '21°C', 'NO', '2026-12-10T21:59:00Z', 10, 'v1', 0.70, 5.0, 3.50, 0.0, 1, 5.2, '{}')",
        (NO.LANE,),
    )
    assert NO.lane_cost_today(conn, now_utc="2026-12-10T22:00:00Z", event_date="2026-12-10") == pytest.approx(5.90)
    assert NO.lane_cost_today(conn, now_utc="2026-12-10T22:00:00Z", event_date="2026-12-11") == pytest.approx(3.50)


# ---------------------------------------------------------------------------
# 5. Scheme W3 (Thermodynamic Ratchet + Bayes Posterior + 5-Order Canary + End-to-End Live Book)


def test_w3_thermodynamic_ratchet_bayes_veto_and_open_tail_guard() -> None:
    # Mode is 20°C (0.72).
    # Cold-side "<=18°C" (idx 0 < mode 2): P1=0.02, P_seb=0.02, YES_bid=0.25 -> NO=0.75 (allowed even pre-peak!)
    # Warm-side "22°C" (idx 4 > mode 2): P1=0.02, P_seb=0.02, YES_bid=0.35 -> NO=0.65 (higher edge, MUST block pre-peak!)
    # Upper-open ">=24°C" (idx 6): P1=0.01, YES_bid=0.38 -> MUST block unconditionally!
    p1 = {"<=18°C": 0.02, "19°C": 0.14, "20°C": 0.72, "21°C": 0.09, "22°C": 0.02, "23°C": 0.005, ">=24°C": 0.005}
    p_seb = dict(p1)
    bids = {"<=18°C": 0.25, "19°C": 0.12, "20°C": 0.55, "21°C": 0.10, "22°C": 0.35, "23°C": 0.03, ">=24°C": 0.38}
    asks = {b: round(v + 0.03, 2) for b, v in bids.items()}
    book = _book_rows(ORDERED_C, asks, bids)
    w3_cfg = {
        "selection_mode": "zero_magic_w3",
        "steady_min_kelly_f": 0.28,
        "max_yes_prob_kelly_mult": 0.5,
        "brake_entropy_c": 0.025,
        "max_no_ask": 0.85,
        "max_spread": 0.10,
        "forbid_upper_open_bucket": True,
        "forbid_mkt_mode": True,
        "use_bayes_posterior_max": True,
        "warm_side_guard": "cold_or_locked",
    }

    # Pre-peak (tau=0.35, p_peak_locked=0.10, cooling=0.0): warm-side 22°C & open >=24°C blocked -> picks cold "<=18°C"
    pre = NO.select_tail_overpriced_no_candidate(
        ordered_buckets=ORDERED_C,
        p1_probabilities=p1,
        p_seb=p_seb,
        book_buckets=book,
        geometry=GEOM_C,
        tau=0.35,
        p_peak_locked=0.10,
        cooling_from_peak_c=0.0,
        sigma_fut_eff_c=0.60,
        cfg=w3_cfg,
    )
    assert pre["refusal"] is None
    assert pre["selected"]["bucket"] == "<=18°C"
    assert pre["selected"]["side_vs_mode"] == "COLD"

    # Post-peak (p_peak_locked=0.80 >= 0.72): warm-side "22°C" unlocks and beats "<=18°C", while ">=24°C" stays blocked!
    post = NO.select_tail_overpriced_no_candidate(
        ordered_buckets=ORDERED_C,
        p1_probabilities=p1,
        p_seb=p_seb,
        book_buckets=book,
        geometry=GEOM_C,
        tau=0.65,
        p_peak_locked=0.80,
        cooling_from_peak_c=0.2,
        sigma_fut_eff_c=0.60,
        cfg=w3_cfg,
    )
    assert post["refusal"] is None
    assert post["selected"]["bucket"] == "22°C"
    assert post["selected"]["side_vs_mode"] == "WARM"

    # Market-mode & Bayes posterior veto: if market bids "22°C" up to 0.70 (making 22°C market's #1 favorite), W3 vetoes 22°C!
    bids_mkt_fav = {**bids, "<=18°C": 0.02, "20°C": 0.25, "22°C": 0.70}
    asks_mkt_fav = {b: round(v + 0.03, 2) for b, v in bids_mkt_fav.items()}
    veto = NO.select_tail_overpriced_no_candidate(
        ordered_buckets=ORDERED_C,
        p1_probabilities=p1,
        p_seb=p_seb,
        book_buckets=_book_rows(ORDERED_C, asks_mkt_fav, bids_mkt_fav),
        geometry=GEOM_C,
        tau=0.65,
        p_peak_locked=0.85,
        cooling_from_peak_c=0.8,
        sigma_fut_eff_c=0.60,
        cfg=w3_cfg,
    )
    assert veto["selected"] is None


def test_w2_tau50_ratchet_kelly_prob_cap_and_nocturnal_zombie_ask_guards() -> None:
    # Live EGLC-style cold-side bucket ("19°C"): P1=0.08, P_seb=0.162, YES=0.26/0.30 (NO=0.74, sp=0.04)
    # Under W3 (0.5*f_K=0.14), P_seb=0.162 was hard-clipped; under W2 (1.0*f_K=0.28), Kelly f_K=0.28 admits it!
    p1 = {"<=18°C": 0.01, "19°C": 0.08, "20°C": 0.75, "21°C": 0.12, "22°C": 0.03, "23°C": 0.005, ">=24°C": 0.005}
    p_seb = {**p1, "19°C": 0.162}
    bids = {"<=18°C": 0.02, "19°C": 0.26, "20°C": 0.56, "21°C": 0.10, "22°C": 0.34, "23°C": 0.02, ">=24°C": 0.01}
    asks = {b: round(v + 0.04, 2) for b, v in bids.items()}
    w2_cfg = strategy_lanes.lane_settings(strategy_lanes.LANE_TAIL_OVERPRICED_NO)

    # 1. Morning tau=0.30 (un-locked): warm-side "22°C" blocked by cold_or_tau50; cold-side "19°C" (p_seb=0.162) selected!
    morn = NO.select_tail_overpriced_no_candidate(
        ordered_buckets=ORDERED_C,
        p1_probabilities=p1,
        p_seb=p_seb,
        book_buckets=_book_rows(ORDERED_C, asks, bids),
        geometry=GEOM_C,
        tau=0.30,
        p_peak_locked=0.05,
        cooling_from_peak_c=0.0,
        sigma_fut_eff_c=0.60,
        cfg=w2_cfg,
    )
    assert morn["refusal"] is None
    assert morn["selected"]["bucket"] == "19°C"
    assert morn["selected"]["side_vs_mode"] == "COLD"

    # 2. Afternoon tau=0.52 (even before p_peak_locked reaches 0.72): warm-side "22°C" unlocks and beats "19°C"!
    aft = NO.select_tail_overpriced_no_candidate(
        ordered_buckets=ORDERED_C,
        p1_probabilities=p1,
        p_seb=p_seb,
        book_buckets=_book_rows(ORDERED_C, asks, bids),
        geometry=GEOM_C,
        tau=0.52,
        p_peak_locked=0.25,
        cooling_from_peak_c=0.0,
        sigma_fut_eff_c=0.60,
        cfg=w2_cfg,
    )
    assert aft["refusal"] is None
    assert aft["selected"]["bucket"] == "22°C"
    assert aft["selected"]["side_vs_mode"] == "WARM"

    # 3. Zombie unquoted ask (bid=None, ask=0.98 on "23°C") never steals mkt_mode_idx from real bid-backed favorite
    zombie_rows = _book_rows(ORDERED_C, asks, bids)
    for r in zombie_rows:
        if r["bucket"] == "23°C":
            r["bid_price"] = None
            r["bid_available"] = False
            r["bid_levels"] = []
            r["best_ask"] = 0.98
            r["ask_levels"] = [{"price": 0.98, "shares": 10.0}]
    z_res = NO.select_tail_overpriced_no_candidate(
        ordered_buckets=ORDERED_C,
        p1_probabilities=p1,
        p_seb=p_seb,
        book_buckets=zombie_rows,
        geometry=GEOM_C,
        tau=0.52,
        p_peak_locked=0.25,
        cfg=w2_cfg,
    )
    assert z_res["refusal"] is None
    assert z_res["selected"]["bucket"] == "22°C"


def test_w3_end_to_end_live_book_zero_conflict_and_five_order_canary_latch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import live_book

    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(SEB, "assert_mos_current_root", lambda *a, **kw: None)

    # Seed 6 distinct stations on 2026-12-01 (cold-side "<=18°C" overpriced at YES_bid=0.28 -> NO=0.72)
    conn = _seed_store(
        tmp_path / "w3_canary",
        station="ZUUU",
        bids={"<=18°C": 0.28, "19°C": 0.10, "20°C": 0.52, "21°C": 0.10, "22°C": 0.03, "23°C": 0.02, ">=24°C": 0.01},
    )
    extra_stations = ["ZBAA", "ZSPD", "ZGGG", "RJTT", "RKSI", "WSSS"]
    for st in extra_stations:
        _seed_store(
            tmp_path / "w3_canary",
            conn=conn,
            station=st,
            bids={"<=18°C": 0.28, "19°C": 0.10, "20°C": 0.52, "21°C": 0.10, "22°C": 0.03, "23°C": 0.02, ">=24°C": 0.01},
        )

    # Mark ZUUU as having an active YES entry from seb_edge_stop -> station_day_complement MUST skip ZUUU!
    conn.execute(
        "CREATE TABLE IF NOT EXISTS seb_edge_stop_lane_evaluation ("
        " action TEXT, lane TEXT, station_id TEXT, event_date TEXT, bucket TEXT, filled_shares REAL)"
    )
    conn.execute(
        "INSERT INTO seb_edge_stop_lane_evaluation VALUES ('BUY', ?, 'ZUUU', '2026-12-01', '20°C', 6.0)",
        (strategy_lanes.LANE_SEB_EDGE_STOP,),
    )

    w3_live_settings = {
        **strategy_lanes.lane_settings(strategy_lanes.LANE_TAIL_OVERPRICED_NO),
        "live_ws_book": False,
        "canary_started_at_utc": "2026-12-01T00:00:00Z",
        "max_live_filled_orders_cap": 5,
    }
    sent: list = []
    rec1 = NO.execute_tail_overpriced_no(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T04:06:10Z",
        live_submit_authorized=True,
        settings=w3_live_settings,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=tmp_path / "no_pause.flag",
    )
    # Out of 7 stations: ZUUU skipped due to own_yes_active_on_station_day; 6 qualify, capped strictly at 5!
    assert rec1["state"] == "ok"
    assert rec1["skipped"].get("own_yes_active_on_station_day") == 1
    assert rec1["skipped"].get("canary_order_cap_deferred") == 1
    assert rec1["planned"] == 5
    assert rec1["submitted"] == 5
    assert rec1["filled"] == 5
    assert len(sent) == 5
    assert rec1["canary_orders"]["filled"] == 5
    assert all(r["station_id"] != "ZUUU" for r in rec1["receipts"])
    assert all(r["cost_usdc"] <= 4.5 + 1e-6 for r in rec1["receipts"])

    # Verify zero consumed YES ask depth written by NO orders!
    has_consumed = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='lane_consumed_ask_depth'"
    ).fetchone()[0]
    if has_consumed:
        assert conn.execute("SELECT COUNT(*) FROM lane_consumed_ask_depth").fetchone()[0] == 0

    # Verify end-to-end auto_trade_decisions & live_book visibility!
    legs = live_book.load_legs(conn)
    no_legs = [lg for lg in legs if lg["side"] == "NO"]
    assert len(no_legs) == 5
    assert all(live_book.intent_lane(lg["decision_id"]) == "tail_overpriced_no" for lg in no_legs)

    # Next cycle: hard latch immediately halts at canary_order_cap_reached with ZERO new orders!
    rec2 = NO.execute_tail_overpriced_no(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T04:07:10Z",
        live_submit_authorized=True,
        settings=w3_live_settings,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=tmp_path / "no_pause.flag",
    )
    assert rec2["state"] == "canary_order_cap_reached"
    assert rec2["submitted"] == 0
    assert len(sent) == 5


def test_scheme_a_no_yields_during_yes_fok_retry_and_yes_blocks_same_bucket_no(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(SEB, "assert_mos_current_root", lambda *a, **kw: None)

    conn = _seed_store(
        tmp_path / "scheme_a",
        station="LIMC",
        bids={"<=18°C": 0.28, "19°C": 0.10, "20°C": 0.52, "21°C": 0.10, "22°C": 0.03, "23°C": 0.02, ">=24°C": 0.01},
        asks={"<=18°C": 0.31, "19°C": 0.13, "20°C": 0.50, "21°C": 0.13, "22°C": 0.06, "23°C": 0.05, ">=24°C": 0.04},
    )

    # 1. Simulate seb_edge_stop having fired an unfilled FOK BUY YES 11 seconds ago (filled_shares=0.0, sent=1)
    SEB.ensure_lane_schema(conn)
    conn.execute(
        "INSERT INTO seb_edge_stop_lane_evaluation("
        " evaluation_id, lane, action, execution_mode, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, sent, filled_shares, refusal, order_intent_id)"
        " VALUES('seb_try_1', ?, 'BUY', 'TAKER_1B', 'LIMC', '2026-12-01', '20°C', 'YES',"
        " '2026-12-01T04:05:59Z', 12, 'v3', 1, 0.0, 'send:killed', 'seb_int_1')",
        (strategy_lanes.LANE_SEB_EDGE_STOP,),
    )

    w2_settings = {
        **strategy_lanes.lane_settings(strategy_lanes.LANE_TAIL_OVERPRICED_NO),
        "live_ws_book": False,
        "canary_started_at_utc": "2026-12-01T00:00:00Z",
        "yes_retry_yield_seconds": 360.0,
    }
    sent: list = []

    # 11s after YES's unfilled FOK attempt: NO MUST yield with own_yes_fok_retrying_on_station_day!
    rec_yield = NO.execute_tail_overpriced_no(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T04:06:10Z",
        live_submit_authorized=True,
        settings=w2_settings,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=tmp_path / "no_pause.flag",
    )
    assert rec_yield["submitted"] == 0
    assert rec_yield["skipped"].get("own_yes_fok_retrying_on_station_day") == 1
    assert sent == []

    # 7 minutes later (after YES stopped retrying > 360s): NO unlocks and fills "<=18°C" NO cleanly!
    rows_seq2 = _book_rows(
        ORDERED_C,
        asks={"<=18°C": 0.31, "19°C": 0.13, "20°C": 0.50, "21°C": 0.13, "22°C": 0.06, "23°C": 0.05, ">=24°C": 0.04},
        bids={"<=18°C": 0.28, "19°C": 0.10, "20°C": 0.47, "21°C": 0.10, "22°C": 0.03, "23°C": 0.02, ">=24°C": 0.01},
    )
    conn.execute(
        "INSERT INTO basket_official_ws_snapshot("
        " snapshot_id, market_id, station_id, event_date, settlement_timezone, sequence,"
        " observed_at, quote_version, quote_observed_at, quote_expires_at,"
        " quote_freshness_policy_sha256, quote_source, inventory_version, order_state_version,"
        " remaining_budget_usdc, buckets_json, cash_phase_input_json, content_sha256,"
        " state, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "snap_LIMC_2026-12-01_2",
            "mkt_LIMC_2026-12-01",
            "LIMC",
            "2026-12-01",
            "Asia/Shanghai",
            2,
            "2026-12-01T04:12:50Z",
            "qv2",
            "2026-12-01T04:12:50Z",
            "2026-12-01T16:00:00Z",
            "d" * 64,
            "OFFICIAL_CLOB_WS",
            "iv1",
            "ov1",
            100.0,
            json.dumps(rows_seq2),
            "{}",
            content_sha256({"s": "snap_LIMC_2", "r": rows_seq2}),
            "COMMITTED",
            "2026-12-01T04:12:50Z",
        ),
    )
    rec_fill = NO.execute_tail_overpriced_no(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T04:13:00Z",
        live_submit_authorized=True,
        settings=w2_settings,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=tmp_path / "no_pause.flag",
    )
    assert rec_fill["filled"] == 1
    assert rec_fill["receipts"][0]["bucket"] == "<=18°C"
    assert LC.own_no_held_buckets(conn, station_id="LIMC", event_date="2026-12-01") == {"<=18°C"}

    # 2. Anti-self-hedge floor: if YES (seb_edge_stop) evaluates, it MUST block buying "<=18°C" YES,
    #    while still allowing SEB to buy a DIFFERENT bucket ("20°C" YES)!
    seb_cfg = {
        **strategy_lanes.lane_settings(strategy_lanes.LANE_SEB_EDGE_STOP),
        "live_ws_book": False,
    }
    rows_seq3 = _book_rows(
        ORDERED_C,
        asks={"<=18°C": 0.30, "19°C": 0.13, "20°C": 0.35, "21°C": 0.13, "22°C": 0.06, "23°C": 0.05, ">=24°C": 0.04},
        bids={"<=18°C": 0.27, "19°C": 0.10, "20°C": 0.32, "21°C": 0.10, "22°C": 0.03, "23°C": 0.02, ">=24°C": 0.01},
    )
    conn.execute(
        "INSERT INTO basket_official_ws_snapshot("
        " snapshot_id, market_id, station_id, event_date, settlement_timezone, sequence,"
        " observed_at, quote_version, quote_observed_at, quote_expires_at,"
        " quote_freshness_policy_sha256, quote_source, inventory_version, order_state_version,"
        " remaining_budget_usdc, buckets_json, cash_phase_input_json, content_sha256,"
        " state, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "snap_LIMC_2026-12-01_3",
            "mkt_LIMC_2026-12-01",
            "LIMC",
            "2026-12-01",
            "Asia/Shanghai",
            3,
            "2026-12-01T04:13:02Z",
            "qv3",
            "2026-12-01T04:13:02Z",
            "2026-12-01T16:00:00Z",
            "d" * 64,
            "OFFICIAL_CLOB_WS",
            "iv1",
            "ov1",
            100.0,
            json.dumps(rows_seq3),
            "{}",
            content_sha256({"s": "snap_LIMC_3", "r": rows_seq3}),
            "COMMITTED",
            "2026-12-01T04:13:02Z",
        ),
    )
    plan_diff = SEB.plan_seb_edge_stop(
        conn,
        None,
        now_utc="2026-12-01T04:13:05Z",
        cfg=seb_cfg,
        gate=lambda st, c: {"admitted": True},
        manifest_root=lambda: None,
    )
    assert len(plan_diff["plans"]) == 1
    assert plan_diff["plans"][0]["bucket"] == "20°C"

    # Same bucket: simulate holding NO on "20°C" -> SEB 1B MUST NOT plan "20°C" YES!
    conn.execute(
        f"INSERT INTO {NO.EVALUATION_TABLE}(evaluation_id, lane, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, sent, filled_shares)"
        " VALUES('no_20c', ?, 'LIMC', '2026-12-01', '20°C', 'NO', '2026-12-01T04:13:01Z', 12, 'w2', 1, 5.0)",
        (NO.LANE,),
    )
    assert "20°C" in LC.own_no_held_buckets(conn, station_id="LIMC", event_date="2026-12-01")
    plan_same = SEB.plan_seb_edge_stop(
        conn,
        None,
        now_utc="2026-12-01T04:13:06Z",
        cfg=seb_cfg,
        gate=lambda st, c: {"admitted": True},
        manifest_root=lambda: None,
    )
    assert all(p["bucket"] != "20°C" for p in plan_same["plans"])


