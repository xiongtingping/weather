"""Regression unit tests for approved Pack-B COMBO_SAFE_FL55 execution/microstructure fixes."""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import (  # noqa: E402
    exit_orders,
    lane_common,
    lane_orders,
    obs_vs_fc_shift_lane as obs_lane,
    seb_edge_stop_lane as seb_lane,
    strategy_lanes,
)
from bayes_basket_target.atomic_ledger import apply_target_ledger_schema  # noqa: E402


def _new_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    apply_target_ledger_schema(conn)
    obs_lane.ensure_lane_schema(conn)
    seb_lane.ensure_lane_schema(conn)
    return conn


def test_b2_active_window_keeps_stop_24h_and_canonical_dead_bypasses_hours_and_read_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) active_window_tags_for_scope keeps STOP active at 23:00 and 03:00 local for open positions
    tags_23 = lane_common.active_window_tags_for_scope(
        station_id="EGLC",
        event_date="2026-12-24",
        tz_name="Europe/London",
        unit="C",
        now_utc_dt=datetime(2026, 12, 24, 23, 30, tzinfo=timezone.utc),
        cfg_seb={"enabled": True, "entry_local_hours": [7, 8, 9, 10], "stop_local_hours": [7, 8, 9, 10]},
        has_open_seb_position=True,
    )
    assert "STOP" in tags_23

    # 2) Canonical physical dead bucket executes SELL_STOP at 23:30 local even when read_inputs returns None!
    conn = _new_db()
    canonical = sqlite3.connect(":memory:")
    canonical.execute(
        "CREATE TABLE reported_trajectory_canonical_station_day_bounds"
        " (station_id TEXT, event_date TEXT, observed_max_c REAL)"
    )
    canonical.execute(
        "INSERT INTO reported_trajectory_canonical_station_day_bounds VALUES ('EGLC','2026-12-24',12.0)"
    )
    conn.execute(
        "CREATE TABLE basket_target_market_registry ("
        " station_id TEXT, event_date TEXT, outcome TEXT, yes_token TEXT, market_accepting_orders INTEGER,"
        " tick_size REAL, min_size REAL, registry_json TEXT, refreshed_at TEXT)"
    )
    conn.execute(
        "INSERT INTO basket_target_market_registry VALUES ('EGLC','2026-12-24','10°C','tok_10',1,0.01,5.0,?,'2026-12-24T23:00:00Z')",
        (json.dumps({"upper": 10.0, "settlement_unit": "C", "accepting_orders": True}),),
    )
    # Seed filled SEB_1B buy of 10 shares
    conn.execute(
        "INSERT INTO basket_target_execution_cycles(cycle_id,plan_id,station_id,event_date,settlement_timezone,"
        "strategy_lane,plan_sha256,requested_reserve_usdc,state,created_at,updated_at)"
        " VALUES('c1','p1','EGLC','2026-12-24','Europe/London','basket',?,4.0,'settled','2026-12-24T10:00:00Z','2026-12-24T10:00:00Z')",
        ("a" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('sebedge_b1','d1','c1','10°C','tok_10','YES','BUY',0.40,10.0,4.0,'filled',1,'sebedge_b1','{}',?,'2026-12-24T10:00:00Z')",
        ("b" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_reconciliations(order_intent_id,exchange_order_id,state,filled_size,"
        "filled_notional_usdc,updated_at) VALUES('sebedge_b1','0xb1','resolved_filled',10.0,4.0,'2026-12-24T10:00:01Z')"
    )
    seb_lane._record(
        conn,
        {
            "action": seb_lane.ACTION_BUY,
            "rule_version": seb_lane.RULE_VERSION,
            "station_id": "EGLC",
            "event_date": "2026-12-24",
            "settlement_timezone": "Europe/London",
            "bucket": "10°C",
            "evidence_hour": 10,
            "evaluated_at_utc": "2026-12-24T10:00:00Z",
            "price": 0.40,
            "shares": 10.0,
            "cost_usdc": 4.0,
            "sent": 1,
            "filled_shares": 10.0,
            "order_intent_id": "sebedge_b1",
        },
    )

    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(
        seb_lane,
        "_book",
        lambda *_a, **_kw: (
            {
                "snapshot_id": "snap1",
                "book_source": "ws",
                "observed_at": "2026-12-24T23:30:00Z",
                "age_seconds": 1.0,
                "buckets": [
                    {
                        "bucket": "10°C",
                        "bid_price": 0.15,
                        "ask_price": 0.18,
                        "bid_size": 20.0,
                        "price_tick_size": 0.01,
                        "bid_levels": [{"price": 0.15, "shares": 20.0}],
                    }
                ],
            },
            None,
        ),
    )

    sent_payloads: list[dict[str, Any]] = []

    def _ok_sell(_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        sent_payloads.append(payload)
        return {"ok": True, "orderID": "0xs1", "status": "matched", "shares_matched": payload["size"], "size_matched": payload["size"]}

    res = seb_lane._run_stop_loss_pass(
        conn,
        canonical,
        now_utc="2026-12-24T23:30:00Z",
        cfg={**seb_lane.SEB_EDGE_STOP_DEFAULT_SETTINGS, "stop_local_hours": [7, 8, 9, 10, 22]},
        manifest_root=lambda: None,
        transport=_ok_sell,
        live_submit_authorized=True,
        read_inputs=lambda *_a: (None, "p0_root_switching"),
        position_reader=lambda _t: {"ok": True, "shares": 10.0},
    )
    assert res["triggered"] == 1
    assert res["filled"] == 1
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["size"] == pytest.approx(10.0)


def test_canonical_dead_bucket_uses_half_step_upper_edge_and_settlement_unit() -> None:
    """Regression for live EHAM 12°C & CYYZ 14°C false stop_loss_dead_bucket exits (2026-12-24):
    production registry_json carries closed integer ``upper`` + ``settlement_unit``, so the
    continuous Celsius exclusion boundary is ``(upper + 0.5)`` converted to °C."""
    conn = sqlite3.connect(":memory:")
    canonical = sqlite3.connect(":memory:")
    canonical.execute(
        "CREATE TABLE reported_trajectory_canonical_station_day_bounds"
        " (station_id TEXT, event_date TEXT, observed_max_c REAL)"
    )
    conn.execute(
        "CREATE TABLE basket_target_market_registry ("
        " station_id TEXT, event_date TEXT, outcome TEXT, yes_token TEXT, market_accepting_orders INTEGER,"
        " tick_size REAL, min_size REAL, registry_json TEXT, refreshed_at TEXT)"
    )
    # EHAM 12°C: observed_max_c = 12.0 is ALIVE (upper edge is 12.5°C); 12.5°C is DEAD.
    conn.execute(
        "INSERT INTO basket_target_market_registry VALUES ('EHAM','2026-12-24','12°C','t12',1,0.01,5.0,?,'2026-12-24T12:00:00Z')",
        (json.dumps({"lower": 12.0, "upper": 12.0, "settlement_unit": "C"}),),
    )
    canonical.execute("INSERT INTO reported_trajectory_canonical_station_day_bounds VALUES ('EHAM','2026-12-24',12.0)")
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="EHAM", event_date="2026-12-24", bucket="12°C"
    ) is False
    canonical.execute("UPDATE reported_trajectory_canonical_station_day_bounds SET observed_max_c=12.5 WHERE station_id='EHAM'")
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="EHAM", event_date="2026-12-24", bucket="12°C"
    ) is True

    # US °F bucket 54-55°F (settlement_unit='F'): upper edge = (55.5 - 32)*5/9 = 13.0556°C.
    conn.execute(
        "INSERT INTO basket_target_market_registry VALUES ('KLGA','2026-12-24','54-55°F','t55',1,0.01,5.0,?,'2026-12-24T12:00:00Z')",
        (json.dumps({"lower": 54.0, "upper": 55.0, "settlement_unit": "F"}),),
    )
    canonical.execute("INSERT INTO reported_trajectory_canonical_station_day_bounds VALUES ('KLGA','2026-12-24',12.8)")
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="KLGA", event_date="2026-12-24", bucket="54-55°F"
    ) is False
    canonical.execute("UPDATE reported_trajectory_canonical_station_day_bounds SET observed_max_c=13.3 WHERE station_id='KLGA'")
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="KLGA", event_date="2026-12-24", bucket="54-55°F"
    ) is True

    # Open-top bucket (upper=None) & missing settlement_unit must both return False (fail closed).
    conn.execute(
        "INSERT INTO basket_target_market_registry VALUES ('EHAM','2026-12-24','16°C or higher','t16',1,0.01,5.0,?,'2026-12-24T12:00:00Z')",
        (json.dumps({"lower": 16.0, "upper": None, "settlement_unit": "C"}),),
    )
    conn.execute(
        "INSERT INTO basket_target_market_registry VALUES ('EHAM','2026-12-24','11°C','t11',1,0.01,5.0,?,'2026-12-24T12:00:00Z')",
        (json.dumps({"lower": 11.0, "upper": 11.0}),),
    )
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="EHAM", event_date="2026-12-24", bucket="16°C or higher"
    ) is False
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="EHAM", event_date="2026-12-24", bucket="11°C"
    ) is False
    conn.close()
    canonical.close()


def test_canonical_dead_bucket_us_fahrenheit_quantization_safe_and_rmk_tgroup_parity() -> None:
    """Regression for live KDAL 2026-12-26 false ``stop_loss_dead_bucket`` exit on ``70°F to 71°F``:
    ``reported_trajectory_canonical_station_day_bounds.observed_max_c`` stored whole-degree ``22.0°C``
    (``71.6°F > 71.5°F`` upper edge ``21.9444°C``) while ``reported_trajectory_observations`` had
    ``RMK AO2 ... T02171011`` (``21.7°C = 71.06°F``, inside ``70-71°F`` with ``P1 = 0.906``).
    Even without an RMK T-group, a whole-degree ``22°C`` METAR carries ``±0.5°C`` rounding uncertainty
    (``[21.5, 22.5)°C``) and MUST shift down to ``21.5°C`` via ``quantization_safe_hard_bound_c``.
    """
    conn = sqlite3.connect(":memory:")
    canonical = sqlite3.connect(":memory:")
    canonical.execute(
        "CREATE TABLE reported_trajectory_canonical_station_day_bounds ("
        " station_id TEXT, event_date TEXT, settlement_timezone TEXT, selected_source_lane TEXT,"
        " observed_max_c REAL, max_observation_id TEXT)"
    )
    canonical.execute(
        "CREATE TABLE reported_trajectory_station_day_bounds ("
        " source_lane TEXT, station_id TEXT, event_date TEXT, settlement_timezone TEXT,"
        " reported_max_c REAL, max_observation_id TEXT)"
    )
    canonical.execute(
        "CREATE TABLE reported_trajectory_observations ("
        " observation_id TEXT PRIMARY KEY, source_lane TEXT, station_id TEXT, report_type TEXT,"
        " valid_at TEXT, reported_temperature_c REAL, raw_text TEXT, correction_suspected INTEGER)"
    )
    conn.execute(
        "CREATE TABLE basket_target_market_registry ("
        " station_id TEXT, event_date TEXT, outcome TEXT, yes_token TEXT, market_accepting_orders INTEGER,"
        " tick_size REAL, min_size REAL, registry_json TEXT, refreshed_at TEXT)"
    )
    for outcome, lo_f, hi_f, tok in (
        ("68°F to 69°F", 68.0, 69.0, "t69"),
        ("70°F to 71°F", 70.0, 71.0, "t71"),
    ):
        conn.execute(
            "INSERT INTO basket_target_market_registry VALUES ('KDAL','2026-12-26',?,?,1,0.001,5.0,?,'2026-12-26T20:00:00Z')",
            (
                outcome,
                tok,
                json.dumps(
                    {
                        "lower": lo_f,
                        "upper": hi_f,
                        "settlement_unit": "F",
                        "settlement_timezone": "America/Chicago",
                    }
                ),
            ),
        )

    # Case 1: Exact KDAL 2026-12-26 incident (bounds=22.0°C whole-degree, obs=21.7°C RMK T02171011).
    # 68-69°F (upper 20.833°C) IS dead; 70-71°F (upper 21.944°C) MUST remain alive!
    canonical.execute(
        "INSERT INTO reported_trajectory_canonical_station_day_bounds VALUES"
        " ('KDAL','2026-12-26','America/Chicago','awc',22.0,'rtobs_kdal_2053')"
    )
    canonical.execute(
        "INSERT INTO reported_trajectory_observations VALUES"
        " ('rtobs_kdal_2053','awc','KDAL','METAR','2026-12-26T20:53:00Z',21.7,"
        "  'METAR KDAL 262053Z 25013G25KT 10SM FEW050 22/M01 A2997 RMK AO2 SLP146 T02171011',0)"
    )
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="KDAL", event_date="2026-12-26", bucket="68°F to 69°F"
    ) is True
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="KDAL", event_date="2026-12-26", bucket="70°F to 71°F"
    ) is False

    # Case 2: Whole-degree 22°C METAR WITHOUT RMK T-group -> quantization_safe_hard_bound_c shifts to 21.5°C -> ALIVE!
    canonical.execute(
        "UPDATE reported_trajectory_observations SET reported_temperature_c=22.0,"
        " raw_text='METAR KDAL 262053Z 25013G25KT 10SM FEW050 22/M01 A2997' WHERE observation_id='rtobs_kdal_2053'"
    )
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="KDAL", event_date="2026-12-26", bucket="70°F to 71°F"
    ) is False

    # Case 3: Sub-degree RMK T0220 (exact 22.0°C = 71.6°F > 71.5°F) -> resolution_c=0.1 -> genuinely DEAD!
    canonical.execute(
        "UPDATE reported_trajectory_observations SET reported_temperature_c=22.0,"
        " raw_text='METAR KDAL 262053Z 25013G25KT 10SM FEW050 22/M01 A2997 RMK AO2 T02201011'"
        " WHERE observation_id='rtobs_kdal_2053'"
    )
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="KDAL", event_date="2026-12-26", bucket="70°F to 71°F"
    ) is True

    # Case 4: Unreviewed correction_suspected=1 on T0222 MUST NOT bypass P1 to hard-stop prematurely.
    canonical.execute(
        "UPDATE reported_trajectory_observations SET reported_temperature_c=22.2,"
        " raw_text='METAR COR KDAL 262053Z 25013G25KT 10SM FEW050 22/M01 A2997 RMK AO2 T02221011',"
        " correction_suspected=1 WHERE observation_id='rtobs_kdal_2053'"
    )
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="KDAL", event_date="2026-12-26", bucket="70°F to 71°F"
    ) is False

    # Case 5: SOFT_PATH_SOURCE_LANES (e.g. madis_hfmetar spike 23.0°C) falls back to official AWC bound (21.7°C).
    canonical.execute(
        "UPDATE reported_trajectory_observations SET reported_temperature_c=21.7,"
        " raw_text='METAR KDAL 262053Z 25013G25KT 10SM FEW050 22/M01 A2997 RMK AO2 T02171011',"
        " correction_suspected=0 WHERE observation_id='rtobs_kdal_2053'"
    )
    canonical.execute(
        "UPDATE reported_trajectory_canonical_station_day_bounds"
        " SET selected_source_lane='madis_hfmetar', observed_max_c=23.0, max_observation_id='madis_1'"
        " WHERE station_id='KDAL' AND event_date='2026-12-26'"
    )
    canonical.execute(
        "INSERT INTO reported_trajectory_station_day_bounds VALUES"
        " ('awc','KDAL','2026-12-26','America/Chicago',22.0,'rtobs_kdal_2053')"
    )
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="KDAL", event_date="2026-12-26", bucket="70°F to 71°F"
    ) is False

    # Case 6: Whole-degree 23°C METAR without RMK (safe bound 22.5°C > 21.944°C) -> genuinely DEAD!
    canonical.execute(
        "UPDATE reported_trajectory_canonical_station_day_bounds"
        " SET selected_source_lane='awc', observed_max_c=23.0, max_observation_id='rtobs_kdal_2053'"
        " WHERE station_id='KDAL' AND event_date='2026-12-26'"
    )
    canonical.execute(
        "UPDATE reported_trajectory_observations SET reported_temperature_c=23.0,"
        " raw_text='METAR KDAL 262153Z 25013G25KT 10SM FEW050 23/M01 A2997'"
        " WHERE observation_id='rtobs_kdal_2053'"
    )
    assert seb_lane._is_bucket_physically_dead_from_canonical(
        canonical, conn, station_id="KDAL", event_date="2026-12-26", bucket="70°F to 71°F"
    ) is True

    conn.close()
    canonical.close()


def test_b3_short_fill_499_visibility_and_l2_stop_anti_dust_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _new_db()
    # 1) Unsold 4.99-share short-filled buy MUST remain visible in _open_own_positions & _cross_lane_seb_overlap
    conn.execute(
        "INSERT INTO basket_target_execution_cycles(cycle_id,plan_id,station_id,event_date,settlement_timezone,"
        "strategy_lane,plan_sha256,requested_reserve_usdc,state,created_at,updated_at)"
        " VALUES('c499','p499','WSSS','2026-12-24','Asia/Singapore','basket',?,2.0,'settled','2026-12-24T04:00:00Z','2026-12-24T04:00:00Z')",
        ("1" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('sebedge_499','d499','c499','31°C','tok_31','YES','BUY',0.40,5.0,2.0,'filled',1,'sebedge_499','{}',?,'2026-12-24T04:00:00Z')",
        ("2" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_reconciliations(order_intent_id,exchange_order_id,state,filled_size,"
        "filled_notional_usdc,updated_at) VALUES('sebedge_499','0x499','resolved_filled',4.99,1.996,'2026-12-24T04:00:01Z')"
    )
    seb_lane._record(
        conn,
        {
            "action": seb_lane.ACTION_BUY,
            "rule_version": seb_lane.RULE_VERSION,
            "station_id": "WSSS",
            "event_date": "2026-12-24",
            "settlement_timezone": "Asia/Singapore",
            "bucket": "31°C",
            "evidence_hour": 12,
            "evaluated_at_utc": "2026-12-24T04:00:00Z",
            "price": 0.40,
            "shares": 5.0,
            "cost_usdc": 2.0,
            "sent": 1,
            "filled_shares": 4.99,
            "order_intent_id": "sebedge_499",
        },
    )
    own_pos = seb_lane._open_own_positions(
        conn, now_utc="2026-12-24T05:00:00Z", lookback_days=1, include_unsellable_short_fills=True
    )
    assert len(own_pos) == 1 and own_pos[0]["remaining_shares"] == pytest.approx(4.99)
    # Default stop-loss/daemon view ignores unsellable <5-share legs to avoid 24h spin-wakeups
    assert seb_lane._open_own_positions(conn, now_utc="2026-12-24T05:00:00Z", lookback_days=1) == []
    ov = obs_lane._cross_lane_seb_overlap(
        conn, station_id="WSSS", event_date="2026-12-24", dedup_mode="decouple_a_yield_b", station_open_orders=[]
    )
    assert "31°C" in ov["active_buckets"]

    # 2) _walked_bid_depth sums multi-level L2 bids >= sell_price accurately
    row = {
        "bid_levels": [
            {"price": 0.30, "shares": 4.0},
            {"price": 0.29, "shares": 8.0},
            {"price": 0.28, "shares": 50.0},
        ]
    }
    assert seb_lane._walked_bid_depth(row, best_bid=0.30, sell_price=0.29) == pytest.approx(12.0)

    # 3) Anti-<5-share dust guard: 15.2 shares with 11.57 bid depth trims to 10.20 (leaving 5.00 sellable)
    conn2 = _new_db()
    conn2.execute(
        "CREATE TABLE basket_target_market_registry ("
        " station_id TEXT, event_date TEXT, outcome TEXT, yes_token TEXT, market_accepting_orders INTEGER,"
        " tick_size REAL, min_size REAL, registry_json TEXT, refreshed_at TEXT)"
    )
    conn2.execute(
        "INSERT INTO basket_target_market_registry VALUES ('WSSS','2026-12-24','31°C','tok_31',1,0.01,5.0,'{}','2026-12-24T05:00:00Z')"
    )
    conn2.execute(
        "INSERT INTO basket_target_execution_cycles(cycle_id,plan_id,station_id,event_date,settlement_timezone,"
        "strategy_lane,plan_sha256,requested_reserve_usdc,state,created_at,updated_at)"
        " VALUES('c15','p15','WSSS','2026-12-24','Asia/Singapore','basket',?,6.0,'settled','2026-12-24T04:00:00Z','2026-12-24T04:00:00Z')",
        ("3" * 64,),
    )
    conn2.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('sebedge_15','d15','c15','31°C','tok_31','YES','BUY',0.40,15.2,6.08,'filled',1,'sebedge_15','{}',?,'2026-12-24T04:00:00Z')",
        ("4" * 64,),
    )
    conn2.execute(
        "INSERT INTO basket_target_order_reconciliations(order_intent_id,exchange_order_id,state,filled_size,"
        "filled_notional_usdc,updated_at) VALUES('sebedge_15','0x15','resolved_filled',15.2,6.08,'2026-12-24T04:00:01Z')"
    )
    seb_lane._record(
        conn2,
        {
            "action": seb_lane.ACTION_BUY,
            "rule_version": seb_lane.RULE_VERSION,
            "station_id": "WSSS",
            "event_date": "2026-12-24",
            "settlement_timezone": "Asia/Singapore",
            "bucket": "31°C",
            "evidence_hour": 12,
            "evaluated_at_utc": "2026-12-24T04:00:00Z",
            "price": 0.40,
            "shares": 15.2,
            "cost_usdc": 6.08,
            "sent": 1,
            "filled_shares": 15.2,
            "order_intent_id": "sebedge_15",
        },
    )
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(
        seb_lane,
        "_book",
        lambda *_a, **_kw: (
            {
                "snapshot_id": "snap_wsss",
                "book_source": "ws",
                "observed_at": "2026-12-24T05:30:00Z",
                "age_seconds": 1.0,
                "buckets": [
                    {
                        "bucket": "31°C",
                        "bid_price": 0.30,
                        "ask_price": 0.32,
                        "bid_size": 11.57,
                        "price_tick_size": 0.01,
                        "bid_levels": [{"price": 0.30, "shares": 11.57}],
                    }
                ],
            },
            None,
        ),
    )
    sent_sz: list[float] = []
    seb_lane._run_stop_loss_pass(
        conn2,
        None,
        now_utc="2026-12-24T05:30:00Z",
        cfg={**seb_lane.SEB_EDGE_STOP_DEFAULT_SETTINGS, "stop_local_hours": [13]},
        manifest_root=lambda: None,
        transport=lambda _p, pl: sent_sz.append(pl["size"]) or {"ok": True, "orderID": "0xs2", "status": "matched", "shares_matched": pl["size"], "size_matched": pl["size"]},
        live_submit_authorized=True,
        read_inputs=lambda *_a: ({"evidence_hour": 13, "p_seb": {"31°C": 0.05}, "p1": {"31°C": 0.05}, "p_exec": {"31°C": 0.05}, "hard_excluded_buckets": []}, None),
        position_reader=lambda _t: {"ok": True, "shares": 15.2},
    )
    assert len(sent_sz) == 1
    assert sent_sz[0] == pytest.approx(10.20)  # leaves 5.00 sellable instead of 3.63 dead dust!


def test_b4_obs_b_lower_bound_lock_022_and_orphan_stop_custody() -> None:
    # 1) Live config & defaults carry max_bypassed_b0_mass_b == 0.22
    lanes = strategy_lanes.load_strategy_lanes()["lanes"]
    assert lanes["obs_vs_fc_shift"]["max_bypassed_b0_mass_b"] == pytest.approx(0.22)

    # 2) select_entangled_pair_b rejects bypassing a 48% alive b0 even if max_bypassed_b0_mass_b omitted when lock=True
    sel = obs_lane.select_entangled_pair_b(
        ordered=["20°C", "21°C", "22°C"],
        rows_by_bucket={
            "20°C": {"best_ask": 0.45, "best_bid": 0.43, "ask_levels": [{"price": 0.45, "shares": 50}]},
            "21°C": {"best_ask": 0.30, "best_bid": 0.28, "ask_levels": [{"price": 0.30, "shares": 50}]},
            "22°C": {"best_ask": 0.20, "best_bid": 0.18, "ask_levels": [{"price": 0.20, "shares": 50}]},
        },
        registry_rows={
            "20°C": {"tick_size": 0.01, "min_size": 5.0},
            "21°C": {"tick_size": 0.01, "min_size": 5.0},
            "22°C": {"tick_size": 0.01, "min_size": 5.0},
        },
        p1_probs={"20°C": 0.48, "21°C": 0.30, "22°C": 0.22},
        seb_probs={"20°C": 0.48, "21°C": 0.30, "22°C": 0.22},
        hard_excluded_buckets=[],
        min_live_idx=0,
        stake_b=3.0,
        cfg={"require_lower_bound_locked_b": True, "use_pure_p1_b": True, "afternoon_min_leg_ask": 0.15, "min_seb_pair_edge_b": 0.04},
    )
    # Must NOT pick ("21°C", "22°C") bypassing 48% mass on "20°C"!
    assert sel.get("buckets") != ("21°C", "22°C")

    # 3) OBS_B single-leg orphan is picked up by seb_lane._open_own_positions(include_obs_b_orphans=True)
    conn = _new_db()
    conn.execute(
        "INSERT INTO basket_target_execution_cycles(cycle_id,plan_id,station_id,event_date,settlement_timezone,"
        "strategy_lane,plan_sha256,requested_reserve_usdc,state,created_at,updated_at)"
        " VALUES('c_ob','p_ob','ZGSZ','2026-12-24','Asia/Shanghai','basket',?,1.1,'settled','2026-12-24T06:00:00Z','2026-12-24T06:00:00Z')",
        ("5" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('obsshift_leg1','d_ob','c_ob','21°C','tok_zgsz_21','YES','BUY',0.15,7.33,1.10,'filled',1,'obsshift_leg1','{}',?,'2026-12-24T06:00:00Z')",
        ("6" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_reconciliations(order_intent_id,exchange_order_id,state,filled_size,"
        "filled_notional_usdc,updated_at) VALUES('obsshift_leg1','0xob1','resolved_filled',7.33,1.10,'2026-12-24T06:00:01Z')"
    )
    obs_lane._record(
        conn,
        {
            "sub_lane": obs_lane.SUB_LANE_B,
            "pair_group_id": "obsshift_pair_test1",
            "pair_leg_index": 1,
            "pair_other_bucket": "22°C",
            "station_id": "ZGSZ",
            "event_date": "2026-12-24",
            "settlement_timezone": "Asia/Shanghai",
            "bucket": "21°C",
            "evidence_hour": 14,
            "zone": 0,
            "evaluated_at_utc": "2026-12-24T06:00:00Z",
            "rule_version": obs_lane.RULE_VERSION,
            "price": 0.15,
            "shares": 7.33,
            "cost_usdc": 1.10,
            "sent": 1,
            "filled_shares": 7.33,
            "order_intent_id": "obsshift_leg1",
        },
    )
    # Own positions without orphans = 0; with orphans = 1 (7.33 shares)
    assert seb_lane._open_own_positions(conn, now_utc="2026-12-24T07:00:00Z", lookback_days=1, include_obs_b_orphans=False) == []
    orphans = seb_lane._open_own_positions(conn, now_utc="2026-12-24T07:00:00Z", lookback_days=1, include_obs_b_orphans=True)
    assert len(orphans) == 1
    assert orphans[0]["source_lane"] == "obs_vs_fc_shift_orphan_b"
    assert orphans[0]["remaining_shares"] == pytest.approx(7.33)


def test_b5_headroom_floor_55_and_intra_cycle_consumed_ask_depth_overlay() -> None:
    # 1) 5.5~6.2 shares at 0.50 ask now pass for 5.0-share venue floor, while 5.0 exact stays refused (0.5 cushion)
    bk_50 = {"best_ask": 0.50, "best_bid": 0.48, "ask_levels": [{"price": 0.50, "shares": 5.0}]}
    bk_55 = {"best_ask": 0.50, "best_bid": 0.48, "ask_levels": [{"price": 0.50, "shares": 5.5}]}
    r50 = obs_lane.small_stake_taker_take(bk_50, 3.0, tick_size=0.01, min_shares=5.0, min_ask_depth_usdc=2.0)
    r55 = obs_lane.small_stake_taker_take(bk_55, 3.0, tick_size=0.01, min_shares=5.0, min_ask_depth_usdc=2.0)
    assert r50["refusal"] is not None
    assert r55["refusal"] is None and r55["shares"] == pytest.approx(5.0)

    # 2) Intra-cycle consumed ask-depth overlay deducts top level until WS observed_at advances past fill
    conn = _new_db()
    lane_common.record_consumed_ask_depth(
        conn,
        station_id="EGLC",
        event_date="2026-12-24",
        bucket="10°C",
        observed_at_utc="2026-12-24T10:00:05Z",
        consumed_usdc=2.50,
    )
    raw_bkts = [
        {
            "bucket": "10°C",
            "ask_price": 0.50,
            "best_ask": 0.50,
            "ask_size": 5.0,
            "ask_levels": [{"price": 0.50, "shares": 5.0}, {"price": 0.52, "shares": 10.0}],
        }
    ]
    # Pre-fill snapshot (10:00:02Z <= 10:00:05Z): top 0.50 level fully consumed -> moves to 0.52!
    deducted = lane_common._apply_consumed_ask_depth_overlay(
        conn, station_id="EGLC", event_date="2026-12-24", buckets=raw_bkts, observed_at="2026-12-24T10:00:02Z"
    )
    assert deducted[0]["ask_price"] == pytest.approx(0.52)
    assert deducted[0]["ask_levels"][0]["shares"] == pytest.approx(10.0)
    # Post-fill snapshot (10:00:08Z > 10:00:05Z): overlay auto-expires!
    fresh = lane_common._apply_consumed_ask_depth_overlay(
        conn, station_id="EGLC", event_date="2026-12-24", buckets=raw_bkts, observed_at="2026-12-24T10:00:08Z"
    )
    assert fresh[0]["ask_price"] == pytest.approx(0.50)


def test_b6_obs_b_max_leg_spread_010_isomorphic_guard_and_judge_parity() -> None:
    """Verify 0-DOF max_leg_spread_b=0.10 blocks UUWW-style (0.18, 0.01) wide legs
    while passing balanced (0.09, 0.09) pairs in both production kernel and L2 judge."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import optimize_joint_portfolio_l2 as ojp  # noqa: PLC0415

    lanes = strategy_lanes.load_strategy_lanes()["lanes"]
    cfg_obs = lanes["obs_vs_fc_shift"]
    assert cfg_obs["max_leg_spread_b"] == pytest.approx(0.10)
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["max_leg_spread_b"] == pytest.approx(0.10)

    ordered = ["11°C", "12°C", "13°C", "14°C"]
    probs = {"11°C": 0.02, "12°C": 0.56, "13°C": 0.40, "14°C": 0.02}
    p1_vec = [probs[b] for b in ordered]

    def _mk_row(bkt: str, ask: float, bid: float) -> dict[str, Any]:
        return {
            "bucket": bkt,
            "ask_available": True,
            "ask_levels": [{"price": ask, "shares": 50.0}],
            "bid_levels": [{"price": bid, "shares": 50.0}],
            "price_tick_size": 0.01,
        }

    # 1) UUWW-style sp=(0.18, 0.01) -> sum=0.19 <= 0.24, MUST be refused by max_leg_spread_b=0.10!
    rows_asym = {
        "11°C": _mk_row("11°C", 0.05, 0.03),
        "12°C": _mk_row("12°C", 0.48, 0.30),  # sp=0.18 > 0.10
        "13°C": _mk_row("13°C", 0.28, 0.27),  # sp=0.01 <= 0.10 -> sum=0.19 <= 0.24
        "14°C": _mk_row("14°C", 0.05, 0.03),
    }
    sel_prod = obs_lane.select_entangled_pair_b(
        ordered=ordered,
        rows_by_bucket=rows_asym,
        registry_rows={},
        p1_probs=probs,
        seb_probs=probs,
        hard_excluded_buckets=("11°C",),
        min_live_idx=1,
        stake_b=4.0,
        cfg=cfg_obs,
    )
    assert sel_prod["selected"] is False
    assert str(sel_prod["refusal"]).startswith("pair_leg_spread_too_wide:0.180>0.100")

    sel_judge = ojp.select_entangled_pair_b(
        ordered=ordered,
        book_rows=[rows_asym[b] for b in ordered],
        asks=[0.05, 0.48, 0.28, 0.05],
        p1_vec=p1_vec,
        pseb_vec=p1_vec,
        ex_set={0},
        min_live_idx=1,
        mkt_mode_idx=1,
        cfg_obs=cfg_obs,
        entangled_cfg={"use_pure_p1_b": True},
    )
    assert sel_judge is None

    # 2) Balanced sp=(0.09, 0.09) -> sum=0.18 <= 0.24 and max leg=0.09 <= 0.10 -> passes both!
    rows_bal = {
        "11°C": _mk_row("11°C", 0.05, 0.03),
        "12°C": _mk_row("12°C", 0.48, 0.39),  # sp=0.09 <= 0.10
        "13°C": _mk_row("13°C", 0.28, 0.19),  # sp=0.09 <= 0.10
        "14°C": _mk_row("14°C", 0.05, 0.03),
    }
    sel_prod_ok = obs_lane.select_entangled_pair_b(
        ordered=ordered,
        rows_by_bucket=rows_bal,
        registry_rows={},
        p1_probs=probs,
        seb_probs=probs,
        hard_excluded_buckets=("11°C",),
        min_live_idx=1,
        stake_b=4.0,
        cfg=cfg_obs,
    )
    assert sel_prod_ok["selected"] is True
    assert (sel_prod_ok["b1_name"], sel_prod_ok["b2_name"]) == ("12°C", "13°C")

    sel_judge_ok = ojp.select_entangled_pair_b(
        ordered=ordered,
        book_rows=[rows_bal[b] for b in ordered],
        asks=[0.05, 0.48, 0.28, 0.05],
        p1_vec=p1_vec,
        pseb_vec=p1_vec,
        ex_set={0},
        min_live_idx=1,
        mkt_mode_idx=1,
        cfg_obs=cfg_obs,
        entangled_cfg={"use_pure_p1_b": True},
    )
    assert sel_judge_ok is not None
    assert (sel_judge_ok[0], sel_judge_ok[1]) == (1, 2)


def test_consumed_ask_depth_overlay_sorts_levels_and_compares_per_bucket_timestamps() -> None:
    conn = sqlite3.connect(":memory:")
    lane_common.record_consumed_ask_depth(
        conn,
        station_id="EHAM",
        event_date="2026-12-24",
        bucket="12°C",
        observed_at_utc="2026-12-24T12:00:01Z",
        consumed_usdc=2.0,
    )
    # Unsorted ask_levels & older per-bucket book_observed_at despite newer scope observed_at
    # must deduct from best ask (0.50), NOT deep ask (0.60), and must NOT expire prematurely!
    out = lane_common._apply_consumed_ask_depth_overlay(
        conn,
        station_id="EHAM",
        event_date="2026-12-24",
        buckets=[{
            "bucket": "12°C",
            "book_observed_at": "2026-12-24T12:00:00.500Z",
            "ask_levels": [{"price": 0.60, "shares": 10.0}, {"price": 0.50, "shares": 6.0}],
        }],
        observed_at="2026-12-24T12:00:05.000Z",
    )
    assert out[0]["best_ask"] == pytest.approx(0.50)
    assert out[0]["ask_levels"][0]["shares"] == pytest.approx(2.0)
    assert out[0]["ask_levels"][1]["shares"] == pytest.approx(10.0)

    # Different ISO format (12:00:01.500Z is chronologically AFTER fill 12:00:01Z even though ASCII '.' < 'Z')
    # must expire the overlay cleanly.
    out2 = lane_common._apply_consumed_ask_depth_overlay(
        conn,
        station_id="EHAM",
        event_date="2026-12-24",
        buckets=[{
            "bucket": "12°C",
            "book_observed_at": "2026-12-24T12:00:01.500Z",
            "ask_levels": [{"price": 0.50, "shares": 6.0}],
        }],
        observed_at="2026-12-24T12:00:01.500Z",
    )
    assert out2[0]["ask_levels"][0]["shares"] == pytest.approx(6.0)
    conn.close()


def test_obs_b_orphan_custody_waits_for_inflight_partner_leg() -> None:
    conn = _new_db()
    conn.execute(
        "INSERT INTO basket_target_execution_cycles(cycle_id,plan_id,station_id,event_date,settlement_timezone,"
        "strategy_lane,plan_sha256,requested_reserve_usdc,state,created_at,updated_at)"
        " VALUES('cb','pb','EHAM','2026-12-24','Europe/Amsterdam','basket',?,4.0,'settled','2026-12-24T12:00:00Z','2026-12-24T12:00:00Z')",
        ("c" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('ob1','d1','cb','12°C','t12','YES','BUY',0.40,6.0,2.4,'filled',1,'ob1','{}',?,'2026-12-24T12:00:00Z')",
        ("d" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('ob2','d2','cb','13°C','t13','YES','BUY',0.35,6.0,2.1,'reconcile_required',1,'ob2','{}',?,'2026-12-24T12:00:01Z')",
        ("e" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_reconciliations(order_intent_id,exchange_order_id,state,filled_size,"
        "filled_notional_usdc,updated_at) VALUES('ob1','0x1','resolved_filled',6.0,2.4,'2026-12-24T12:00:01Z')"
    )
    for eid, bkt, px, fill, iid, ts in (
        ("ev_ob1", "12°C", 0.40, 6.0, "ob1", "2026-12-24T12:00:00Z"),
        ("ev_ob2", "13°C", 0.35, 0.0, "ob2", "2026-12-24T12:00:01Z"),
    ):
        conn.execute(
            "INSERT INTO obs_vs_fc_shift_lane_evaluation("
            " evaluation_id, lane, sub_lane, shadow_control, sent, pair_group_id,"
            " station_id, event_date, settlement_timezone, bucket, side, rule_version,"
            " evidence_hour, price, filled_shares, order_intent_id, evaluated_at_utc)"
            " VALUES(?,'obs_vs_fc_shift','B_afternoon_2b',0,1,'pg1','EHAM','2026-12-24',"
            " 'Europe/Amsterdam',?,'YES','v14',13,?,?,?,?)",
            (eid, bkt, px, fill, iid, ts),
        )
    # Leg 2 is still reconcile_required -> Leg 1 MUST NOT be treated as an unhedged orphan yet!
    assert seb_lane._open_own_positions(
        conn, now_utc="2026-12-24T12:05:00Z", lookback_days=1, include_obs_b_orphans=True
    ) == []
    # Once Leg 2 settles with 0 fill -> Leg 1 IS an unhedged orphan under stop-loss custody!
    conn.execute("UPDATE basket_target_order_intents SET state='cancelled' WHERE order_intent_id='ob2'")
    pos = seb_lane._open_own_positions(
        conn, now_utc="2026-12-24T12:05:00Z", lookback_days=1, include_obs_b_orphans=True
    )
    assert len(pos) == 1 and pos[0]["bucket"] == "12°C" and pos[0]["source_lane"] == "obs_vs_fc_shift_orphan_b"
    conn.close()

