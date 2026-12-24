"""Regression tests for Track 1 pure-engineering P1/fast-react latency fixes."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import reported_trajectory_sources as sources
from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import obs_vs_fc_shift_lane as obs_lane
from bayes_basket_target import seb_edge_stop_lane as seb_lane


def test_lane_schema_creates_partial_sent_and_intent_indexes_used_by_planner() -> None:
    conn = sqlite3.connect(":memory:")
    obs_lane.ensure_lane_schema(conn)
    seb_lane.ensure_lane_schema(conn)
    conn.execute(
        "CREATE TABLE basket_target_order_intents ("
        " order_intent_id TEXT PRIMARY KEY, token_id TEXT, limit_price REAL,"
        " state TEXT, requested_size REAL, decision_id TEXT, order_action TEXT, intent_json TEXT)"
    )
    conn.execute(
        "CREATE TABLE basket_target_order_reconciliations ("
        " order_intent_id TEXT PRIMARY KEY, filled_size REAL, filled_notional_usdc REAL,"
        " state TEXT, exchange_order_id TEXT)"
    )

    obs_sync_plan = " ".join(
        str(row[3])
        for row in conn.execute(
            "EXPLAIN QUERY PLAN"
            " SELECT e.order_intent_id, e.shares, e.filled_shares, e.refusal, i.state,"
            "        COALESCE(r.filled_size, 0.0), COALESCE(r.state, '')"
            " FROM obs_vs_fc_shift_lane_evaluation e"
            " JOIN basket_target_order_intents i ON i.order_intent_id = e.order_intent_id"
            " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id = e.order_intent_id"
            " WHERE e.lane='obs_vs_fc_shift' AND e.sent=1 AND e.order_intent_id IS NOT NULL"
        ).fetchall()
    )
    assert "obs_vs_fc_shift_lane_evaluation_sent_idx" in obs_sync_plan

    obs_orphan_plan = " ".join(
        str(row[3])
        for row in conn.execute(
            "EXPLAIN QUERY PLAN"
            " SELECT e.station_id"
            " FROM obs_vs_fc_shift_lane_evaluation e"
            " JOIN basket_target_order_intents i ON i.order_intent_id = e.order_intent_id"
            " WHERE e.lane='obs_vs_fc_shift' AND e.sub_lane='B_afternoon_2b'"
            "   AND e.shadow_control=0 AND e.sent=1 AND e.event_date>='2026-12-21'"
        ).fetchall()
    )
    assert "obs_vs_fc_shift_lane_evaluation_sent_idx" in obs_orphan_plan

    seb_sync_plan = " ".join(
        str(row[3])
        for row in conn.execute(
            "EXPLAIN QUERY PLAN"
            " SELECT e.action, e.order_intent_id"
            " FROM seb_edge_stop_lane_evaluation e"
            " JOIN basket_target_order_intents i ON i.order_intent_id = e.order_intent_id"
            " WHERE e.lane='seb_edge_stop' AND e.sent=1 AND e.order_intent_id IS NOT NULL"
        ).fetchall()
    )
    assert "seb_edge_stop_lane_evaluation_sent_idx" in seb_sync_plan

    seb_open_plan = " ".join(
        str(row[3])
        for row in conn.execute(
            "EXPLAIN QUERY PLAN"
            " SELECT e.station_id"
            " FROM seb_edge_stop_lane_evaluation e"
            " JOIN basket_target_order_intents i ON i.order_intent_id = e.order_intent_id"
            " WHERE e.lane='seb_edge_stop' AND e.action='BUY' AND e.sent=1 AND e.event_date>='2026-12-21'"
        ).fetchall()
    )
    assert "seb_edge_stop_lane_evaluation_sent_idx" in seb_open_plan

    obs_upd_plan = " ".join(
        str(row[3])
        for row in conn.execute(
            "EXPLAIN QUERY PLAN"
            " UPDATE obs_vs_fc_shift_lane_evaluation SET filled_shares=1.0 WHERE order_intent_id='x'"
        ).fetchall()
    )
    assert "obs_vs_fc_shift_lane_evaluation_intent_idx" in obs_upd_plan

    seb_upd_plan = " ".join(
        str(row[3])
        for row in conn.execute(
            "EXPLAIN QUERY PLAN"
            " UPDATE seb_edge_stop_lane_evaluation SET filled_shares=1.0 WHERE order_intent_id='x'"
        ).fetchall()
    )
    assert "seb_edge_stop_lane_evaluation_intent_idx" in seb_upd_plan


def test_sublane_a_dynamic_schedule_short_circuits_without_envelope_scan() -> None:
    class _ForbiddenConn:
        def execute(self, *_args, **_kwargs):
            raise AssertionError("SQL scan should not execute when base_min_h is already eligible")

    h_start, eff = obs_lane._resolve_sublane_a_dynamic_schedule_as_of(
        _ForbiddenConn(),  # type: ignore[arg-type]
        station_id="ZGGG",
        event_date="2026-12-24",
        at_utc="2026-12-24T02:30:00Z",
        hours_a={10, 11, 12},
        hours_b={14, 15, 16},
        hours_c={14, 15, 16},
        past={"zone0_hours": set(), "locked_hours_a": set()},
        current_ev_hour=10,
        current_is_eligible=True,
    )
    assert h_start == 10
    assert eff == {10, 11, 12}

    h_start2, eff2 = obs_lane._resolve_sublane_a_dynamic_schedule_as_of(
        _ForbiddenConn(),  # type: ignore[arg-type]
        station_id="ZGGG",
        event_date="2026-12-24",
        at_utc="2026-12-24T05:30:00Z",
        hours_a={10, 11, 12},
        hours_b={14, 15, 16},
        hours_c={14, 15, 16},
        past={"zone0_hours": {10}, "locked_hours_a": set()},
    )
    assert h_start2 == 10
    assert eff2 == {10, 11, 12}


def test_active_daytime_includes_0700_local_hour() -> None:
    assert 7 in mbr.ACTIVE_DAYTIME_LOCAL_HOURS
    assert 6 not in mbr.ACTIVE_DAYTIME_LOCAL_HOURS
    scope = {"settlement_timezone": "Asia/Shanghai"}
    # 2026-12-24 23:15 UTC on Dec 23 -> 07:15 Asia/Shanghai on Dec 24
    dt_0715 = datetime(2026, 12, 23, 23, 15, tzinfo=timezone.utc)
    dt_0615 = datetime(2026, 12, 23, 22, 15, tzinfo=timezone.utc)
    assert mbr._station_in_active_daytime(scope, now_utc_dt=dt_0715) is True
    assert mbr._station_in_active_daytime(scope, now_utc_dt=dt_0615) is False


def test_build_direct_https_opener_passes_proxy_and_https_handlers(monkeypatch) -> None:
    captured: list[tuple[object, ...]] = []

    def fake_build_opener(*handlers):
        captured.append(handlers)
        return "fake-opener"

    monkeypatch.setattr(sources.urllib.request, "build_opener", fake_build_opener)
    opener = sources._build_direct_https_opener()
    assert opener == "fake-opener"
    assert len(captured) == 1
    assert isinstance(captured[0][0], sources.urllib.request.ProxyHandler)
