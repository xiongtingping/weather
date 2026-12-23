"""Regression unit tests for Track B live safety-guardrail fixes (P0-1/2/3/9, P1-1/2/3/5/6/7/8)."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest

from bayes_basket_target import awc_meteorology as awc
from bayes_basket_target import certain_win_recycle as cwr
from bayes_basket_target import lane_common as lc
from bayes_basket_target import live_station_scope as lss
from bayes_basket_target import production_worker as pw
from bayes_basket_target import regional_point_debias as rpd
from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target import truth_exclusions as tex
from bayes_basket_target.atomic_ledger import apply_target_ledger_schema

ROOT = Path(__file__).resolve().parents[1]


class _DummyClient:
    def __init__(self, *, held: float, open_orders=()):
        self._held = float(held)
        self._open = list(open_orders)

    def lookup_open_orders(self, req):
        return {"ok": True, "complete": True, "open_orders": self._open, "total_open_orders": len(self._open)}

    def lookup_position(self, req):
        return {"ok": True, "shares": self._held, "balance_raw": str(int(self._held * 1_000_000)), "decimals": 6}


def test_p0_1_signed_sell_reconciliation_unlocks_fact_20260921() -> None:
    """Timed-out filled SELL (exact FACT 2026-09-21 scenario) MUST emit FILL instead of wedging."""
    conn = sqlite3.connect(":memory:")
    apply_target_ledger_schema(conn)
    conn.execute(
        "INSERT INTO basket_target_execution_cycles(cycle_id,plan_id,station_id,event_date,settlement_timezone,"
        "strategy_lane,plan_sha256,requested_reserve_usdc,state,created_at,updated_at)"
        " VALUES('c1','p1','FACT','2026-09-21','Africa/Johannesburg','basket',?,?, 'submitted','2026-09-21T12:00:00Z','2026-09-21T12:00:00Z')",
        ("a" * 64, 5.0),
    )
    tok = "65479734003826345560200079855179560327986793350112549426270023505910591536762"
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('buy1','d1','c1','26°C',?,'YES','BUY',0.80,6.0,4.8,'filled',1,'k_buy','{}',?,'2026-09-21T12:04:58Z')",
        (tok, "b" * 64),
    )
    conn.execute(
        "INSERT INTO basket_target_order_reconciliations(order_intent_id,exchange_order_id,state,filled_size,filled_notional_usdc,updated_at)"
        " VALUES('buy1','ex_buy1','resolved_filled',6.078945,4.86,'2026-09-21T12:05:00Z')"
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,token_id,side,order_action,"
        "limit_price,requested_size,requested_notional_usdc,state,live_submit_authorized,idempotency_key,intent_json,"
        "intent_sha256,created_at)"
        " VALUES('recycle998','d2','c1','26°C',?,'YES','SELL',0.99,6.07,6.0093,'reconcile_required',1,'k_sell','{}',?,'2026-09-22T01:30:23Z')",
        (tok, "c" * 64),
    )
    conn.execute(
        "INSERT INTO basket_target_order_reconciliations(order_intent_id,exchange_order_id,state,filled_size,filled_notional_usdc,updated_at)"
        " VALUES('recycle998',NULL,'unknown',0.0,0.0,'2026-09-22T01:30:24Z')"
    )
    conn.commit()

    worker = pw.TargetProductionWorker.__new__(pw.TargetProductionWorker)
    worker.commit_conn = conn
    verdict = worker._book_verdict_for_intent(
        client=_DummyClient(held=0.0),
        intent_id="recycle998",
        token_id=tok,
        requested_size=6.07,
        limit_price=0.99,
        order_action="SELL",
        idempotency_key="k_sell",
        as_of_utc="2026-12-23T07:00:00Z",
    )
    assert verdict.get("event") is not None
    assert verdict["event"]["event_type"] == "FILL"
    assert verdict["event"]["matched_size"] == pytest.approx(6.07, abs=1e-4)
    assert verdict["event"]["event_payload"]["recovered_by"] == "intent_reconcile_book_facts_sell"

    verdict_unfilled = worker._book_verdict_for_intent(
        client=_DummyClient(held=6.078945),
        intent_id="recycle998",
        token_id=tok,
        requested_size=6.07,
        limit_price=0.99,
        order_action="SELL",
        idempotency_key="k_sell",
        as_of_utc="2026-12-23T07:00:00Z",
    )
    assert verdict_unfilled["event"]["event_type"] == "NEVER_REACHED_EXCHANGE"


def test_p0_9_regional_db_signature_changes_on_wal_write(tmp_path: Path) -> None:
    db = tmp_path / "regional_point_runs.sqlite"
    wal = tmp_path / "regional_point_runs.sqlite-wal"
    db.write_bytes(b"db1")
    sig1 = pw._regional_point_db_signature(db)
    wal.write_bytes(b"new_wn3_commit_payload")
    sig2 = pw._regional_point_db_signature(db)
    assert sig1 != sig2
    fp1 = pw._d2_p0_input_fingerprint({"schema": "s", "content_sha256": "abc"}, ngr_sig="1:2", reg_sig=sig1)
    fp2 = pw._d2_p0_input_fingerprint({"schema": "s", "content_sha256": "abc"}, ngr_sig="1:2", reg_sig=sig2)
    assert fp1 != fp2


def test_p1_2_max_model_age_enforced_when_lag_zero() -> None:
    cfg = {"max_evidence_lag_hours": 0, "max_model_age_seconds": 600.0}
    assert seb_lane._evidence_clock_refusal(local_hour=12, ev_hour=12, model_age_seconds=120.0, cfg=cfg) is None
    assert seb_lane._evidence_clock_refusal(local_hour=12, ev_hour=12, model_age_seconds=900.0, cfg=cfg) == "model_envelope_stale"


def test_p1_3_fail_closed_on_db_error_and_corrupt_exclusion_file(tmp_path: Path) -> None:
    class _BrokenConn:
        def execute(self, *args, **kwargs):
            raise sqlite3.OperationalError("database is locked")

    assert lc.canonical_observation_freshness_refusal(
        _BrokenConn(), station_id="ZGGG", event_date="2026-12-22", now_utc="2026-12-22T06:00:00Z",
        envelope_decision_at_utc="2026-12-22T05:55:00Z", max_observation_age_seconds=2100.0,
    ) == "observation_freshness_db_error"
    assert lc.observation_transit_or_stale_floor_refusal(
        _BrokenConn(), station_id="ZGGG", now_utc="2026-12-22T06:00:00Z",
    ) == "observation_transit_db_error"
    assert lc.madis_soft_bucket_exceeded_refusal(
        _BrokenConn(), station_id="KLGA", now_utc="2026-12-22T18:00:00Z", bucket_upper_c=10.5,
    ) == "madis_soft_check_db_error"

    bad_excl = tmp_path / "bad_excl.json"
    bad_excl.write_text("{CORRUPT_JSON", encoding="utf-8")
    barred = lss.barred_stations(bad_excl)
    assert "*" in barred


def test_p1_8_live_book_and_recycle_never_fallback_to_cold_ws_table(tmp_path: Path) -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE basket_official_ws_snapshot (station_id TEXT, event_date TEXT, state TEXT, observed_at TEXT, sequence INT, buckets_json TEXT, settlement_timezone TEXT)"
    )
    conn.execute(
        "INSERT INTO basket_official_ws_snapshot VALUES ('EGLC','2026-12-22','COMMITTED','2026-12-22T12:00:00Z',1,?,'Europe/London')",
        (json.dumps([{"bucket": "10°C", "best_bid": 0.999, "price_tick_size": 0.001, "ask_levels": [{"price": 0.999, "shares": 100}]}]),),
    )
    conn.commit()
    bk_live, err_live = lc._book(conn, tmp_path, station_id="EGLC", event_date="2026-12-22", now_utc="2026-12-22T12:00:10Z", fresh_seconds=60.0, live=True)
    assert bk_live is None and err_live == "book_unavailable"
    rec_live = cwr._latest_book(conn, station_id="EGLC", event_date="2026-12-22", now_utc="2026-12-22T12:00:10Z", ws_root=tmp_path)
    assert rec_live["legs"] == {}
    rec_off = cwr._latest_book(conn, station_id="EGLC", event_date="2026-12-22", now_utc="2026-12-22T12:00:10Z", ws_root=None)
    assert "10°C" in rec_off["legs"]


def test_p1_6_cache_mtime_and_no_negative_cache(tmp_path: Path) -> None:
    p = tmp_path / "debias.json"
    p.write_text("{BROKEN", encoding="utf-8")
    assert rpd._load(p, rpd.SCHEMA, "t::") is None
    p.write_text(json.dumps({"schema": rpd.SCHEMA, "v": 1}), encoding="utf-8")
    d1 = rpd._load(p, rpd.SCHEMA, "t::")
    assert d1 is not None and d1["v"] == 1
    time.sleep(0.02)
    p.write_text(json.dumps({"schema": rpd.SCHEMA, "v": 2}), encoding="utf-8")
    d2 = rpd._load(p, rpd.SCHEMA, "t::")
    assert d2 is not None and d2["v"] == 2

    tp = tmp_path / "truth_ex.json"
    tp.write_text(json.dumps({"schema": tex.SCHEMA, "excluded_station_days": [{"station_id": "ZGGG", "event_date": "2026-12-01"}]}))
    s1 = tex.load_truth_exclusions(tp)
    assert ("ZGGG", "2026-12-01") in s1
    time.sleep(0.02)
    tp.write_text(json.dumps({"schema": tex.SCHEMA, "excluded_station_days": [{"station_id": "EGLC", "event_date": "2026-12-02"}]}))
    s2 = tex.load_truth_exclusions(tp)
    assert ("EGLC", "2026-12-02") in s2 and ("ZGGG", "2026-12-01") not in s2


def test_p0_3_zero_meter_fog_and_vv000_preserved_not_cavok() -> None:
    fog_seq = [
        {"valid": True, "valid_ts": 1000.0, "vis_m": 0.0, "ceiling_ft": 0, "lowest_base_ft": 0, "wet_fog_score": 1.0, "gust_excess_mps": 0.0},
        {"valid": True, "valid_ts": 4600.0, "vis_m": 400.0, "ceiling_ft": 300, "lowest_base_ft": 300, "wet_fog_score": 0.6, "gust_excess_mps": 0.0},
    ]
    res = awc.extract_seb_16cat_channels(
        reports_16cat=fog_seq, tau=0.35, hour=10, lat_deg=35.0, lon_deg=0.0, c_now_c=10.0, phi_24=[0.0] * 24
    )
    assert float(res["phi_entrain"]) > 0.25


def test_p0_2_mmmx_explicitly_barred_and_kbkf_pruned_from_waivers() -> None:
    excl = json.loads((ROOT / "config/trading/live_station_exclusions_v1.json").read_text(encoding="utf-8"))
    mmmx = [r for r in (excl.get("excluded_stations") or []) if str(r.get("station")).upper() == "MMMX"]
    assert len(mmmx) == 1
    assert "S0-CRITICAL (9分)" in str(mmmx[0].get("note") or "")
    assert "released_utc" not in mmmx[0]

    intent = json.loads((ROOT / "config/trading/live_intent_v1.json").read_text(encoding="utf-8"))
    waivers = {str(s).upper() for s in (intent.get("station_probation_waivers") or [])}
    assert "KBKF" not in waivers
    assert "MMMX" not in waivers


def test_p1_7_watchdog_uses_restart_resident_sh() -> None:
    wd_src = (ROOT / "scripts/weather_basket_yes_watchdog.py").read_text(encoding="utf-8")
    assert '"kickstart"' not in wd_src
    assert "restart_resident.sh" in wd_src
    assert '"--who", "watchdog"' in wd_src
