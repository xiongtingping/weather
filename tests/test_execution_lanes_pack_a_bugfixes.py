"""Regression unit tests for Red-Team Pack A deterministic engineering bugfixes."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import build_live_regime_l2_v29_panel as panel_builder  # noqa: E402
from bayes_basket_target import (  # noqa: E402
    account_equity,
    certain_win_recycle as cwr,
    exit_orders,
    lane_common,
    lane_orders,
    obs_vs_fc_shift_lane as obs_lane,
    production_worker as pw,
    resting_ladder_lifecycle as rll,
    seb_edge_stop_lane as seb_lane,
)
from bayes_basket_target.atomic_ledger import apply_target_ledger_schema  # noqa: E402
from bayes_basket_target.execution_reconciliation import record_order_event  # noqa: E402


@contextlib.contextmanager
def _null_write():
    yield


def _new_ledger_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    apply_target_ledger_schema(conn)
    obs_lane.ensure_lane_schema(conn)
    seb_lane.ensure_lane_schema(conn)
    return conn


def test_a1_obs_sub_lanes_case_and_alias_normalization() -> None:
    assert obs_lane._normalize_sub_lanes(None) is None
    assert obs_lane._normalize_sub_lanes(("A",)) == {obs_lane.SUB_LANE_A}
    assert obs_lane._normalize_sub_lanes(("b",)) == {obs_lane.SUB_LANE_B}
    assert obs_lane._normalize_sub_lanes(("C",)) == {obs_lane.SUB_LANE_C}
    assert obs_lane._normalize_sub_lanes((obs_lane.SUB_LANE_A, obs_lane.SUB_LANE_B)) == {
        obs_lane.SUB_LANE_A,
        obs_lane.SUB_LANE_B,
    }
    assert obs_lane._normalize_sub_lanes(("A_MORNING_1B", "b_afternoon_2b")) == {
        obs_lane.SUB_LANE_A,
        obs_lane.SUB_LANE_B,
    }
    with pytest.raises(ValueError, match="obs_vs_fc_shift_sub_lane_unknown"):
        obs_lane._normalize_sub_lanes(("INVALID_SUB",))


def test_a2_transport_exceptions_never_leave_stranded_prepared_intents(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _new_ledger_conn()
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "egress_send_gate", lambda: {"hold": False})

    def _boom_transport(_path: str, _payload: Any) -> dict[str, Any]:
        raise RuntimeError("socket_reset_mid_post")

    buy_res = lane_orders.send_lane_buy(
        conn,
        lane="seb_edge_stop",
        intent_id="sebedge_crash_buy_1",
        station_id="EGLC",
        event_date="2026-12-24",
        settlement_timezone="Europe/London",
        bucket="10°C",
        token_id="tok_eglc_10",
        price=0.40,
        shares=5.0,
        execution_candidate="TAKER_FOK",
        fok_price_cap=0.40,
        tick_size=0.01,
        intent_body={"order_type": "FOK", "post_only": False, "strategy_id": "bayes_basket_target_v1"},
        transport=_boom_transport,
        live_submit_authorized=True,
        decision_details={"plan": {"bucket": "10°C"}},
    )
    assert buy_res["state"] == "reconcile_required"
    assert buy_res["event_type"] == "UNKNOWN_POST"
    st_buy = conn.execute(
        "SELECT state FROM basket_target_order_intents WHERE order_intent_id='sebedge_crash_buy_1'"
    ).fetchone()[0]
    assert st_buy == "reconcile_required"

    sell_res = exit_orders.send_exit_sell(
        conn,
        lane="seb_edge_stop",
        intent_id="sebedge_crash_sell_1",
        station_id="EGLC",
        event_date="2026-12-24",
        settlement_timezone="Europe/London",
        bucket="11°C",
        token_id="tok_eglc_11",
        price=0.30,
        shares=5.0,
        order_type="FAK",
        post_only=False,
        tick_size=0.01,
        fok_price_floor=0.30,
        intent_body={"rule": "test"},
        transport=_boom_transport,
        live_submit_authorized=True,
    )
    assert sell_res["state"] == "reconcile_required"
    assert sell_res["event_type"] == "UNKNOWN_POST"


def test_a2_stranded_direct_prepared_intents_reconcile_active_and_retire_settled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _new_ledger_conn()
    # 1) Historical settled-day SELL orphan (exact SBGR 2026-10-11 shape: redeemed so held=0 while prior BUY recorded=28.62)
    conn.execute(
        "INSERT INTO basket_target_execution_cycles(cycle_id,plan_id,station_id,event_date,settlement_timezone,"
        "strategy_lane,plan_sha256,requested_reserve_usdc,state,created_at,updated_at)"
        " VALUES('cyc_old','plan_old','SBGR','2026-10-11','America/Sao_Paulo','basket',?,0.0,'submitting',"
        "'2026-10-11T14:39:14Z','2026-10-11T14:39:14Z')",
        ("a" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('recycle998_old_orphan','dec_old','cyc_old','28°C','tok_sbgr','YES','SELL',0.999,28.62,28.59138,"
        "'prepared',1,'recycle998_old_orphan','{}',?,'2026-10-11T14:39:14Z')",
        ("b" * 64,),
    )
    # 2) Active-day BUY orphan (>120s old, no version_vector, no reconciliation row yet)
    conn.execute(
        "INSERT INTO basket_target_execution_cycles(cycle_id,plan_id,station_id,event_date,settlement_timezone,"
        "strategy_lane,plan_sha256,requested_reserve_usdc,state,created_at,updated_at)"
        " VALUES('cyc_open','plan_open','UUWW','2026-12-24','Europe/Moscow','basket',?,0.0,'submitting',"
        "'2026-12-24T07:21:38Z','2026-12-24T07:21:38Z')",
        ("c" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('sebedge_open_orphan','dec_open','cyc_open','0°C','tok_uuww','YES','BUY',0.64,5.0,3.20,"
        "'prepared',1,'sebedge_open_orphan','{}',?,'2026-12-24T07:21:38Z')",
        ("d" * 64,),
    )
    conn.commit()

    worker = pw.TargetProductionWorker.__new__(pw.TargetProductionWorker)
    worker.commit_conn = conn

    # Retire pass retires >=24h settled-day orphan cleanly to cancelled, leaving active-day orphan for reconciliation.
    ret_rec = worker._retire_stranded_prepared_intents(as_of_utc="2026-12-24T07:25:00Z")
    assert ret_rec["retired"] == 1
    st_old = conn.execute(
        "SELECT state FROM basket_target_order_intents WHERE order_intent_id='recycle998_old_orphan'"
    ).fetchone()[0]
    assert st_old == "cancelled"
    st_active_pre = conn.execute(
        "SELECT state FROM basket_target_order_intents WHERE order_intent_id='sebedge_open_orphan'"
    ).fetchone()[0]
    assert st_active_pre == "prepared"

    class _FakeGatewayClient:
        def __init__(self, timeout_seconds: float = 20.0) -> None:
            pass

        def _post(self, path: str, payload: Any) -> dict[str, Any]:
            assert path == "/reconcile-order"
            return {"ok": False, "found": False}

        def lookup_open_orders(self, _req: Any) -> dict[str, Any]:
            return {"ok": True, "complete": True, "open_orders": [], "total_open_orders": 0}

        def lookup_position(self, _req: Any) -> dict[str, Any]:
            return {"ok": True, "shares": 0.0, "balance_raw": "0", "decimals": 6}

    import clob_order_service_client as gw_mod

    monkeypatch.setattr(gw_mod, "ClobOrderServiceClient", _FakeGatewayClient)
    rec_res = worker._reconcile_unresolved_intents(as_of_utc="2026-12-24T07:25:00Z")
    assert rec_res["closed"] == 1
    st_active_post, r_state = conn.execute(
        "SELECT i.state, r.state FROM basket_target_order_intents i"
        " JOIN basket_target_order_reconciliations r USING(order_intent_id)"
        " WHERE i.order_intent_id='sebedge_open_orphan'"
    ).fetchone()
    assert (st_active_post, r_state) == ("failed", "resolved_not_placed")


def test_a3_cancel_not_found_resolves_immediately_with_charter_110_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _new_ledger_conn()
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "egress_send_gate", lambda: {"hold": False})
    # Book a 10-share BUY fill first so ledger recorded_fills_for_token == 10.0
    conn.execute(
        "INSERT INTO basket_target_execution_cycles(cycle_id,plan_id,station_id,event_date,settlement_timezone,"
        "strategy_lane,plan_sha256,requested_reserve_usdc,state,created_at,updated_at)"
        " VALUES('cyc_b','plan_b','EGLC','2026-12-24','Europe/London','basket',?,4.0,'settled',"
        "'2026-12-24T09:00:00Z','2026-12-24T09:00:00Z')",
        ("1" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('buy_eglc','dec_b','cyc_b','10°C','tok_10','YES','BUY',0.40,10.0,4.0,'filled',1,'buy_eglc','{}',?,"
        "'2026-12-24T09:00:00Z')",
        ("2" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_reconciliations(order_intent_id,exchange_order_id,state,filled_size,"
        "filled_notional_usdc,updated_at) VALUES('buy_eglc','0xbuy','resolved_filled',10.0,4.0,'2026-12-24T09:00:01Z')"
    )
    # Post a resting 0.999 recycle SELL
    exit_orders.send_exit_sell(
        conn,
        lane="recycle998",
        intent_id="recycle998_offer_1",
        station_id="EGLC",
        event_date="2026-12-24",
        settlement_timezone="Europe/London",
        bucket="10°C",
        token_id="tok_10",
        price=0.999,
        shares=10.0,
        order_type="GTC",
        post_only=False,
        tick_size=0.001,
        intent_body={"rule": cwr.RULE_VERSION},
        transport=lambda _p, _pl: {"ok": True, "orderID": "0xrec1", "status": "live"},
        live_submit_authorized=True,
    )

    class _FullClient:
        def cancel_order(self, _req: Any) -> dict[str, Any]:
            return {"ok": True}

        def lookup_exchange_order(self, _req: Any) -> dict[str, Any]:
            return {"ok": True, "status": "cancelled", "status_inferred_from_not_found": True}

        def lookup_open_orders(self, _req: Any) -> dict[str, Any]:
            return {"ok": True, "complete": True, "open_orders": [], "total_open_orders": 0}

        def lookup_position(self, _req: Any) -> dict[str, Any]:
            return {"ok": True, "shares": 10.0, "balance_raw": "10000000", "decimals": 6}

    res = cwr.retire_token_offers_for_stop(
        conn, token_id="tok_10", now_utc="2026-12-24T10:00:00Z", client=_FullClient()
    )
    assert res == {"attempted": 1, "closed": 1, "pending": []}
    st_rec = conn.execute(
        "SELECT state FROM basket_target_order_intents WHERE order_intent_id='recycle998_offer_1'"
    ).fetchone()[0]
    assert st_rec == "cancelled"


def test_a4_stop_sends_by_bucket_ignores_unsent_local_holds() -> None:
    conn = _new_ledger_conn()
    for idx in range(5):
        seb_lane._record(
            conn,
            {
                "action": seb_lane.ACTION_SELL_STOP,
                "execution_mode": "SELL_STOP_FAK",
                "rule_version": seb_lane.RULE_VERSION,
                "station_id": "WSSS",
                "event_date": "2026-12-24",
                "bucket": "31°C",
                "evidence_hour": 14,
                "evaluated_at_utc": f"2026-12-24T06:0{idx}:00Z",
                "sent": 0,
                "filled_shares": 0.0,
                "refusal": "send:egress_unhealthy_hold",
                "order_intent_id": f"sebedge_stop_hold_{idx}",
            },
        )
    hist = seb_lane._history(conn, "WSSS", "2026-12-24")
    assert hist["stop_sends_by_bucket"].get("31°C", 0) == 0
    assert hist["stop_total_sends_by_bucket"].get("31°C", 0) == 0

    seb_lane._record(
        conn,
        {
            "action": seb_lane.ACTION_SELL_STOP,
            "execution_mode": "SELL_STOP_FAK",
            "rule_version": seb_lane.RULE_VERSION,
            "station_id": "WSSS",
            "event_date": "2026-12-24",
            "bucket": "31°C",
            "evidence_hour": 14,
            "evaluated_at_utc": "2026-12-24T06:09:00Z",
            "sent": 1,
            "filled_shares": 0.0,
            "refusal": "send:killed",
            "order_intent_id": "sebedge_stop_sent_1",
        },
    )
    hist2 = seb_lane._history(conn, "WSSS", "2026-12-24")
    assert hist2["stop_sends_by_bucket"].get("31°C") == 1
    assert hist2["stop_total_sends_by_bucket"].get("31°C") == 1


def test_a5_day_closed_key_and_invalid_tz_do_not_crash() -> None:
    conn = _new_ledger_conn()
    conn.execute(
        "CREATE TABLE basket_probability_envelope ("
        " envelope_id TEXT PRIMARY KEY, station_id TEXT, event_date TEXT,"
        " settlement_timezone TEXT, stage TEXT, state TEXT, decision_at_utc TEXT, payload_json TEXT)"
    )
    # Closed day (2026-12-23 vs now 2026-12-24T12:05Z) and bad timezone
    conn.execute(
        "INSERT INTO basket_probability_envelope VALUES ('e1','EGLC','2026-12-23','Europe/London','P1','COMMITTED','2026-12-24T12:00:00Z','{}')"
    )
    conn.execute(
        "INSERT INTO basket_probability_envelope VALUES ('e2','ZZZZ','2026-12-24','Invalid/Zone','P1','COMMITTED','2026-12-24T12:00:00Z','{}')"
    )
    planned = seb_lane.plan_seb_edge_stop(
        conn,
        None,
        now_utc="2026-12-24T12:05:00Z",
        cfg={**seb_lane.SEB_EDGE_STOP_DEFAULT_SETTINGS, "lookback_days": 2},
        gate=lambda _st, _c: {"admitted": True},
        manifest_root=lambda: None,
        read_inputs=lambda *_a: (None, "should_not_reach"),
    )
    assert planned["skipped"].get("day_closed") == 1
    assert planned["skipped"].get("timezone_invalid") == 1


def test_a6_default_position_reader_no_fake_zero_and_cross_lane_sell_deducted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import clob_order_service_client as gw_mod

    class _TimeoutGateway:
        def __init__(self, timeout_seconds: float = 10.0) -> None:
            pass

        def lookup_position(self, _req: Any) -> dict[str, Any]:
            return {"ok": False, "error": "gateway_transport:TimeoutError"}

    monkeypatch.setattr(gw_mod, "ClobOrderServiceClient", _TimeoutGateway)
    monkeypatch.setattr(cwr, "_read_account_positions", lambda: {})
    cwr._ACCOUNT_POSITIONS.update(at=0.0, at_utc="", positions=None, error=None)

    # Gateway failed + Data-API has 0 shares -> MUST return ok=False, NOT fake ok=True/shares=0.0!
    r_err = exit_orders.default_position_reader("tok_new_buy")
    assert r_err.get("ok") is False

    # Gateway succeeded with 0.0 shares while >5s old Data-API cache still had 12.0 shares -> forces refresh to 0.0!
    class _ZeroGateway:
        def __init__(self, timeout_seconds: float = 10.0) -> None:
            pass

        def lookup_position(self, _req: Any) -> dict[str, Any]:
            return {"ok": True, "shares": 0.0, "zero": True}

    monkeypatch.setattr(gw_mod, "ClobOrderServiceClient", _ZeroGateway)
    cwr._ACCOUNT_POSITIONS.update(
        at=time.monotonic() - 30.0,
        at_utc="2026-12-24T10:00:00Z",
        positions={"tok_just_sold": 12.0},
        error=None,
    )
    monkeypatch.setattr(cwr, "_read_account_positions", lambda: {})
    r_zero = exit_orders.default_position_reader("tok_just_sold")
    assert r_zero.get("ok") is True
    assert float(r_zero.get("shares") or 0.0) == 0.0

    # Cross-lane SELL_STOP fill is counted in cwr._own_sells.sold_after_cache without incrementing recycle sends!
    conn = _new_ledger_conn()
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(exit_orders, "wall_clock_utc", lambda: "2026-12-24T10:05:00Z")
    cwr._ACCOUNT_POSITIONS.update(
        at=time.monotonic(),
        at_utc="2026-12-24T10:04:00Z",
        positions={"tok_cross": 10.0},
        error=None,
    )
    exit_orders.send_exit_sell(
        conn,
        lane="seb_edge_stop",
        intent_id="sebedge_stop_cross_1",
        station_id="EGLC",
        event_date="2026-12-24",
        settlement_timezone="Europe/London",
        bucket="10°C",
        token_id="tok_cross",
        price=0.25,
        shares=10.0,
        order_type="FAK",
        post_only=False,
        tick_size=0.01,
        fok_price_floor=0.25,
        intent_body={"rule": "stop"},
        transport=lambda _p, _pl: {
            "ok": True,
            "orderID": "0xstop1",
            "status": "matched",
            "shares_matched": 10.0,
            "size_matched": 10.0,
        },
        live_submit_authorized=True,
    )
    assert float((cwr._ACCOUNT_POSITIONS["positions"] or {}).get("tok_cross") or 0.0) == 0.0
    own = cwr._own_sells(
        conn,
        station_id="EGLC",
        event_date="2026-12-24",
        bucket="10°C",
        counted=set(),
        side="YES",
        sold_since_utc="2026-12-24T10:04:00Z",
    )
    assert own["sends"] == 0
    assert own["sold_after_cache"] == pytest.approx(10.0)


def test_a7_reconciled_sell_sync_budget_release_price_improvement_and_cash_deduction() -> None:
    conn = _new_ledger_conn()
    # 1) Reconciled SELL_STOP fill syncs back to seb_edge_stop_lane_evaluation and unblocks OBS_B overlap
    conn.execute(
        "INSERT INTO basket_target_execution_cycles(cycle_id,plan_id,station_id,event_date,settlement_timezone,"
        "strategy_lane,plan_sha256,requested_reserve_usdc,state,created_at,updated_at)"
        " VALUES('c_s1','p_s1','EHAM','2026-12-24','Europe/Amsterdam','basket',?,0.0,'settled',"
        "'2026-12-24T10:00:00Z','2026-12-24T10:00:00Z')",
        ("e" * 64,),
    )
    seb_lane._record(
        conn,
        {
            "action": seb_lane.ACTION_BUY,
            "rule_version": seb_lane.RULE_VERSION,
            "station_id": "EHAM",
            "event_date": "2026-12-24",
            "bucket": "9°C",
            "evidence_hour": 10,
            "evaluated_at_utc": "2026-12-24T09:00:00Z",
            "price": 0.40,
            "shares": 6.0,
            "cost_usdc": 2.40,
            "sent": 1,
            "filled_shares": 6.0,
            "order_intent_id": "sebedge_buy_eham",
        },
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('sebedge_stop_eham','d_s1','c_s1','9°C','tok_eham','YES','SELL',0.25,6.0,1.50,'filled',1,"
        "'sebedge_stop_eham','{}',?,'2026-12-24T10:00:00Z')",
        ("f" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_reconciliations(order_intent_id,exchange_order_id,state,filled_size,"
        "filled_notional_usdc,updated_at) VALUES('sebedge_stop_eham','0xsell','resolved_filled',6.0,1.50,"
        "'2026-12-24T10:01:00Z')"
    )
    seb_lane._record(
        conn,
        {
            "action": seb_lane.ACTION_SELL_STOP,
            "rule_version": seb_lane.RULE_VERSION,
            "station_id": "EHAM",
            "event_date": "2026-12-24",
            "bucket": "9°C",
            "evidence_hour": 11,
            "evaluated_at_utc": "2026-12-24T10:00:00Z",
            "price": 0.25,
            "shares": 6.0,
            "sent": 1,
            "filled_shares": 0.0,
            "refusal": "send:UNKNOWN_POST:gateway_transport:TimeoutError",
            "order_intent_id": "sebedge_stop_eham",
        },
    )
    # Also an UNKNOWN_POST BUY later reconciled to failed (NEVER_REACHED_EXCHANGE) -> releases daily budget!
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('sebedge_buy_timeout','d_s1','c_s1','10°C','tok_eham10','YES','BUY',0.50,6.0,3.00,'failed',1,"
        "'sebedge_buy_timeout','{}',?,'2026-12-24T10:02:00Z')",
        ("9" * 64,),
    )
    conn.execute(
        "INSERT INTO basket_target_order_reconciliations(order_intent_id,exchange_order_id,state,filled_size,"
        "filled_notional_usdc,updated_at) VALUES('sebedge_buy_timeout',NULL,'resolved_not_placed',0.0,0.0,"
        "'2026-12-24T10:03:00Z')"
    )
    seb_lane._record(
        conn,
        {
            "action": seb_lane.ACTION_BUY,
            "rule_version": seb_lane.RULE_VERSION,
            "station_id": "EHAM",
            "event_date": "2026-12-24",
            "bucket": "10°C",
            "evidence_hour": 11,
            "evaluated_at_utc": "2026-12-24T10:02:00Z",
            "price": 0.50,
            "shares": 6.0,
            "cost_usdc": 3.00,
            "sent": 1,
            "filled_shares": 0.0,
            "refusal": "send:UNKNOWN_POST:gateway_transport:TimeoutError",
            "send_json": json.dumps({"state": "reconcile_required", "event_type": "UNKNOWN_POST"}),
            "order_intent_id": "sebedge_buy_timeout",
        },
    )
    assert seb_lane._sync_resting_evaluations(conn, now_utc="2026-12-24T10:04:00Z") == 2
    hist = seb_lane._history(conn, "EHAM", "2026-12-24")
    assert hist["stop_filled_count"] == 1
    assert "9°C" in hist["exited_buckets"]
    overlap = obs_lane._cross_lane_seb_overlap(
        conn,
        station_id="EHAM",
        event_date="2026-12-24",
        dedup_mode="decouple_a_yield_b",
        station_open_orders=[],
    )
    assert "9°C" not in overlap["active_buckets"]
    # Only the real 2.40 fill counts toward daily budget, NOT the 3.00 failed timeout order!
    assert seb_lane.lane_cost_today(conn, now_utc="2026-12-24T10:05:00Z", event_date="2026-12-24") == pytest.approx(
        2.40
    )

    # 2) Price improvement (> requested_size) preserved by sync_resting_intent
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('pi_buy_1','d_s1','c_s1','8°C','tok_pi','YES','BUY',0.40,5.0,2.00,'submitted',1,"
        "'pi_buy_1','{}',?,'2026-12-24T10:05:00Z')",
        ("8" * 64,),
    )
    record_order_event(
        conn,
        order_intent_id="pi_buy_1",
        event={
            "event_type": "POST_ACK",
            "exchange_order_id": "0xpi1",
            "observed_at": "2026-12-24T10:05:01Z",
            "matched_size": 0.0,
            "matched_notional_usdc": 0.0,
            "event_payload": {},
        },
    )
    pi_sync = rll.sync_resting_intent(
        conn,
        intent={
            "order_intent_id": "pi_buy_1",
            "requested_size": 5.0,
            "filled_size": 0.0,
            "filled_notional_usdc": 0.0,
            "limit_price": 0.40,
            "exchange_order_id": "0xpi1",
        },
        view={"ok": True, "status": "matched", "size_matched": 6.346154, "error": ""},
        as_of_utc="2026-12-24T10:05:05Z",
        write=_null_write,
    )
    assert pi_sync["state"] == "filled"
    pi_filled, pi_notional = conn.execute(
        "SELECT filled_size, filled_notional_usdc FROM basket_target_order_reconciliations WHERE order_intent_id='pi_buy_1'"
    ).fetchone()
    assert pi_filled == pytest.approx(6.346154)
    assert pi_notional == pytest.approx(2.00)

    # 3) In-memory & post-snapshot cash spend deduction blocks oversubscription, and prunes on fresh snapshot
    account_equity.ensure_account_equity_table(conn)
    conn.execute(
        "INSERT INTO basket_target_account_equity(equity_id,observed_at_utc,cash_usdc,positions_value_usdc,"
        "equity_usdc,resting_buy_usdc,source_json,content_sha256,created_at_utc)"
        " VALUES('eq1','2026-12-24T10:00:00Z',4.00,0,4.00,0,'{}',?,'2026-12-24T10:00:00Z')",
        ("7" * 64,),
    )
    assert lane_common._cash_refusal(conn, now_utc="2026-12-24T10:06:00Z", needed=3.50, reserved_usdc=0.0) is None
    assert (
        lane_common._cash_refusal(conn, now_utc="2026-12-24T10:06:00Z", needed=3.50, reserved_usdc=3.50)
        == "insufficient_cash:0.50<3.50"
    )
    lane_common.record_cash_spend(conn, observed_at_utc="2026-12-24T10:06:01Z", spent_usdc=3.50)
    assert (
        lane_common._cash_refusal(conn, now_utc="2026-12-24T10:06:02Z", needed=1.00)
        == "insufficient_cash:0.50<1.00"
    )
    # Once a fresh equity snapshot arrives after 10:06:01Z, prior spend is pruned automatically
    conn.execute(
        "INSERT INTO basket_target_account_equity(equity_id,observed_at_utc,cash_usdc,positions_value_usdc,"
        "equity_usdc,resting_buy_usdc,source_json,content_sha256,created_at_utc)"
        " VALUES('eq2','2026-12-24T10:07:00Z',5.00,0,5.00,0,'{}',?,'2026-12-24T10:07:00Z')",
        ("6" * 64,),
    )
    assert lane_common._cash_refusal(conn, now_utc="2026-12-24T10:07:05Z", needed=4.50) is None


def test_a7_panel_builder_has_zero_hardcoded_brain_paths() -> None:
    src = (ROOT / "scripts" / "build_live_regime_l2_v29_panel.py").read_text(encoding="utf-8")
    assert ".gemini/antigravity/brain" not in src
    synced = panel_builder.sync_clob_replay_frame(
        {"station": "EGLC"},
        ordered_buckets=["10°C", "11°C"],
        p1_vec=[0.6, 0.4],
        pseb_vec=[0.55, 0.45],
        extra_fields={"tau": 0.42},
    )
    assert synced["p1_map"] == {"10°C": 0.6, "11°C": 0.4}
    assert synced["pseb_map"] == {"10°C": 0.55, "11°C": 0.45}
