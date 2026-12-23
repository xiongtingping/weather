"""Regression tests for:
1. native_ensemble_oos._load_cases falling back to calibration_station_market_timezone_binding
   when a retired station (e.g. KBKF) has rolled out of basket_target_market_registry.
2. production_worker.run_maintenance_oos_step skipping stations rolled out of the hot
   market registry and reporting station_id on blocked_fail_closed receipts.
3. native_ensemble_store.ingest_forward_packet using BEGIN IMMEDIATE (not bare SAVEPOINT /
   implicit DEFERRED upgrade) so SQLite waits out busy_timeout instead of failing instantly
   with SQLITE_BUSY under a competing writer.
"""

from __future__ import annotations

import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import native_ensemble_oos as oos  # noqa: E402
from bayes_basket_target import native_ensemble_store as store  # noqa: E402
from bayes_basket_target import production_worker as pw  # noqa: E402
from bayes_basket_target.contracts import ContractError, content_sha256  # noqa: E402
from bayes_basket_target.ssot import (  # noqa: E402
    apply_native_ensemble_foundation_schema,
    apply_production_ssot_schema,
)


def _minimal_oos_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    apply_production_ssot_schema(conn)
    apply_native_ensemble_foundation_schema(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS basket_target_market_registry ("
        "station_id TEXT NOT NULL, settlement_timezone TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO calibration_station_registry("
        "station_id, icao_code, city_label, timezone_name, source_lane, "
        "settlement_definition, registry_version, source_role, content_sha256) "
        "VALUES('KBKF', 'KBKF', '', 'America/New_York', 'AWC', "
        "'official_daily_tmax_c', 'bayes_basket_target_calibration_evidence_v1', "
        "'CANONICAL_AMSC_AWC_INGRESS', ?)",
        ("a" * 64,),
    )
    conn.commit()
    return conn


def test_load_cases_falls_back_to_canonical_timezone_binding_when_registry_rolled_out():
    conn = _minimal_oos_db()
    conn.execute(
        "INSERT INTO calibration_station_market_timezone_binding("
        "binding_id, station_id, settlement_timezone, market_registry_timezone_count, "
        "historical_truth_evidence_sha256, binding_version, bound_at_utc, content_sha256) "
        "VALUES('b1', 'KBKF', 'America/Denver', 1, NULL, 'v1', '2026-07-30T17:45:00Z', ?)",
        ("b" * 64,),
    )
    conn.commit()
    # basket_target_market_registry has 0 rows for KBKF -> must not raise
    cases = oos._load_cases(conn, station_id="KBKF", as_of_utc="2026-12-23T01:00:00Z")
    assert cases == {}


def test_load_cases_still_fails_closed_when_both_registry_and_binding_missing():
    conn = _minimal_oos_db()
    with pytest.raises(ContractError, match="native_ensemble_oos_market_timezone_not_unique"):
        oos._load_cases(conn, station_id="KBKF", as_of_utc="2026-12-23T01:00:00Z")


def test_load_cases_still_fails_closed_when_registry_has_multiple_timezones():
    conn = _minimal_oos_db()
    conn.execute(
        "INSERT INTO basket_target_market_registry(station_id, settlement_timezone) "
        "VALUES('KBKF', 'America/Denver')"
    )
    conn.execute(
        "INSERT INTO basket_target_market_registry(station_id, settlement_timezone) "
        "VALUES('KBKF', 'America/Chicago')"
    )
    conn.commit()
    with pytest.raises(ContractError, match="native_ensemble_oos_market_timezone_not_unique"):
        oos._load_cases(conn, station_id="KBKF", as_of_utc="2026-12-23T01:00:00Z")


def test_maintenance_step_skips_retired_station_and_includes_station_id_on_failure(monkeypatch, tmp_path):
    worker = object.__new__(pw.TargetProductionWorker)
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE basket_target_market_registry ("
        "station_id TEXT NOT NULL, settlement_timezone TEXT NOT NULL)"
    )
    conn.execute("INSERT INTO basket_target_market_registry VALUES('ZHHH', 'Asia/Shanghai')")
    conn.commit()
    worker.commit_conn = conn

    monkeypatch.setattr(pw, "_candidate_ensemble_station_ids", lambda _c, limit: ["KBKF", "ZHHH"])
    monkeypatch.setattr(
        pw, "_native_ensemble_truth_signatures", lambda _c: {"KBKF": "s1", "ZHHH": "s2"}
    )
    monkeypatch.setattr(
        pw,
        "_native_ensemble_artifact_vintage_by_station",
        lambda _c: {"KBKF": "2026-11-20T00:00:00Z", "ZHHH": "2026-12-21T00:00:00Z"},
    )
    monkeypatch.setattr(pw, "MAINTENANCE_OOS_HANDOFF_PATH", tmp_path / "handoff.json")

    seen: list[str] = []

    def fail_build(_conn, *, station_id, **_kw):
        seen.append(station_id)
        raise RuntimeError("injected_failure")

    monkeypatch.setattr(pw, "build_native_ensemble_oos", fail_build)
    receipt = worker.run_maintenance_oos_step(now_utc="2026-12-23T01:00:00Z")
    # KBKF is rolled out of basket_target_market_registry -> skipped; ZHHH selected
    assert seen == ["ZHHH"]
    assert receipt["state"] == "blocked_fail_closed"
    assert receipt["station_id"] == "ZHHH"
    assert "injected_failure" in receipt["reason"]


def test_ingest_forward_packet_waits_for_busy_timeout_under_competing_writer(tmp_path):
    """Bare SAVEPOINT used to start a DEFERRED txn and fail in 0ms on SELECT->INSERT upgrade."""
    db_path = tmp_path / "ssot.db"
    setup = sqlite3.connect(str(db_path), isolation_level=None)
    setup.execute("PRAGMA journal_mode=WAL")
    apply_production_ssot_schema(setup)
    apply_native_ensemble_foundation_schema(setup)
    setup.execute(
        "INSERT INTO calibration_station_registry("
        "station_id, icao_code, city_label, timezone_name, source_lane, "
        "settlement_definition, registry_version, source_role, content_sha256) "
        "VALUES('ZHHH', 'ZHHH', '', 'Asia/Shanghai', 'AWC', "
        "'official_daily_tmax_c', 'bayes_basket_target_calibration_evidence_v1', "
        "'CANONICAL_AMSC_AWC_INGRESS', ?)",
        ("a" * 64,),
    )
    setup.close()

    system_id = "ECMWF_IFS_ENS_GLOBAL"
    cfg = store.ENSEMBLE_SYSTEMS[system_id]
    n_members = int(cfg["expected_member_count"])
    members = [
        {"member_id": f"m{i:02d}", "member_role": "CONTROL" if i == 0 else "PERTURBED", "raw_tmax_c": 10.0}
        for i in range(n_members)
    ]
    member_set_sha = content_sha256({"members": members})
    bucket_intervals = {"10°C or below": [None, 10.5], "11°C or higher": [10.5, None]}
    bucket_contract_sha = content_sha256({"bucket_intervals": bucket_intervals})
    packet_body = {
        "schema": store.SCHEMA,
        "station_id": "ZHHH",
        "event_date": "2026-12-24",
        "settlement_timezone": "Asia/Shanghai",
        "aggregator_snapshot_at_utc": "2026-12-23T01:00:00Z",
        "bucket_contract_sha256": bucket_contract_sha,
        "bucket_intervals": bucket_intervals,
        "request_url": "https://example.invalid/open-meteo",
        "response_sha256": "c" * 64,
        "snapshot_content_sha256": "d" * 64,
        "evidence_role": store.OBSERVATIONAL_EVIDENCE_ROLE,
        "oos_event_temporal_scope": store.FORWARD_OOS_TEMPORAL_SCOPE,
        "strict_oos_sample_eligible": False,
        "can_substitute_for_formal_promotion": False,
        "source_authority": {
            "source_role": "aggregator_republisher",
            "native_run_init_known": False,
            "native_publication_at_known": False,
            "native_arrival_index_eligible": False,
            "formal_p0_eligible": False,
            "production_no_live_calibration_candidate": True,
            "evidence_role": store.OBSERVATIONAL_EVIDENCE_ROLE,
            "oos_event_temporal_scope": store.FORWARD_OOS_TEMPORAL_SCOPE,
            "counts_as_strict_oos": False,
            "historical_oos_contract_bound": False,
            "can_substitute_for_formal_promotion": False,
        },
        "systems": [
            {
                "ensemble_system_id": system_id,
                "independence_family_id": cfg["independence_family_id"],
                "member_count": n_members,
                "member_set_sha256": member_set_sha,
                "raw_bucket_probabilities": {"10°C or below": 1.0, "11°C or higher": 0.0},
                "members": members,
            }
        ],
    }
    packet = {**packet_body, "packet_content_sha256": content_sha256(packet_body)}

    locked = threading.Event()

    def hold_write_lock():
        holder = sqlite3.connect(str(db_path), isolation_level=None)
        holder.execute("PRAGMA busy_timeout=5000")
        holder.execute("BEGIN IMMEDIATE")
        locked.set()
        try:
            time.sleep(0.25)
        finally:
            holder.execute("ROLLBACK")
            holder.close()

    t = threading.Thread(target=hold_write_lock, daemon=True)
    t.start()
    assert locked.wait(timeout=2.0)

    writer = sqlite3.connect(str(db_path), isolation_level=None)
    writer.execute("PRAGMA busy_timeout=5000")
    try:
        t0 = time.monotonic()
        receipt = store.ingest_forward_packet(writer, packet)
        elapsed = time.monotonic() - t0
    finally:
        t.join(timeout=2.0)
        writer.close()

    assert receipt["state"] == "COMMITTED"
    assert receipt["counts"]["member_runs"] == n_members
    assert elapsed >= 0.20
