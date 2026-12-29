"""Regression tests for 2026-12-29 system-health 1200s cycle-hang & sweep timeout fixes."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

import bayes_basket_target.lane_common as lane_common
import bayes_basket_target.market_ingress as market_ingress
import bayes_basket_target.native_ensemble_p0 as nep0
import bayes_basket_target.production_worker as pw
import bayes_basket_target.seb_edge_stop_lane as seb_lane
from bayes_basket_target.contracts import content_sha256
from bayes_basket_target.production_worker import TargetProductionWorker


def _make_forecast_only_worker(tmp_path: Path) -> TargetProductionWorker:
    worker = object.__new__(TargetProductionWorker)
    worker.conn = sqlite3.connect(":memory:")
    worker.commit_conn = None
    worker._forecast_lane_skip_p0_compile = True
    worker.canonical_source_db_path = tmp_path / "canonical.db"
    worker.nwp_runtime_root = tmp_path / "runtime"
    worker.nwp_runtime_root.mkdir(parents=True, exist_ok=True)
    worker.p0_inbox_path = tmp_path / "p0-inbox.json"
    worker.db_path = tmp_path / "target.db"
    worker.station_allowlist = ()
    worker.event_date_allowlist = ()
    worker._native_ensemble_scope_cursor = 0
    worker._nwp_rotation_state = None
    worker.nwp_rotation_state_path = tmp_path / "rotation-state.json"
    return worker


def test_forecast_only_worker_skips_discarded_p0_compilation_and_advances_cursor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _make_forecast_only_worker(tmp_path)
    official_packet: dict[str, Any] = {
        "schema": pw.OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA,
        "station_id": "EGLC",
        "event_date": "2026-12-30",
        "captured_at_utc": "2026-12-29T08:00:00Z",
        "snapshot_content_sha256": "a" * 64,
        "systems": [
            {
                "ensemble_system_id": "ECMWF_IFS_ENS_OPEN_PF50",
                "run_init_utc": "2026-12-29T00:00:00Z",
            }
        ],
    }
    inbox_path = worker.nwp_runtime_root / "official_native_ensemble_forward_inbox.json"
    inbox_payload = {
        "schema": "official_native_ensemble_forward_inbox_v1",
        "packets": [official_packet],
    }
    inbox_payload["content_sha256"] = content_sha256(inbox_payload)
    inbox_path.write_text(json.dumps(inbox_payload), encoding="utf-8")

    registry_identity: dict[str, Any] = {
        "schema": "bayes_basket_target_market_registry_snapshot_v1",
        "row_count": 1,
        "source_database_path": "/canonical.db",
        "rows": [
            {
                "station_id": "EGLC",
                "event_date": "2026-12-30",
                "settlement_timezone": "Europe/London",
                "outcome": "10C",
                "source_eligible": 1,
                "market_active": 1,
                "market_accepting_orders": 1,
            }
        ],
    }
    registry_doc = {
        **registry_identity,
        "snapshot_sha256": content_sha256(registry_identity),
    }

    def _fake_export(**kwargs: Any) -> dict[str, Any]:
        kwargs["output_path"].parent.mkdir(parents=True, exist_ok=True)
        kwargs["output_path"].write_text("{}", encoding="utf-8")
        return {"state": "EXPORTED", "snapshot_sha256": registry_doc["snapshot_sha256"]}

    compile_calls: list[Any] = []

    def _forbid_compile(*args: Any, **kwargs: Any) -> dict[str, Any]:
        compile_calls.append((args, kwargs))
        raise AssertionError("forecast-only worker with commit_conn=None must not compile P0")

    monkeypatch.setattr(pw, "export_shared_live_registry", _fake_export)
    monkeypatch.setattr(pw, "load_market_registry_snapshot", lambda _p: registry_doc)
    monkeypatch.setattr(
        pw,
        "registry_capture_scopes",
        lambda *_a, **_k: [
            {
                "event_date": "2026-12-30",
                "settlement_timezone": "Europe/London",
                "station_ids": ["EGLC"],
                "lead_days": 1,
            }
        ],
    )
    monkeypatch.setattr(pw, "_compile_native_ensemble_p0_runtime", _forbid_compile)
    monkeypatch.setattr(pw, "_load_native_forward_inbox", lambda *_a, **_k: [official_packet])
    monkeypatch.setattr(pw, "_native_forward_packet_is_stale", lambda *_a, **_k: False)
    monkeypatch.setattr(pw, "_official_native_run_ladder", lambda **_k: [])
    monkeypatch.setattr(worker, "_latest_p0_weighted_systems", lambda *_a, **_k: {})
    monkeypatch.setattr(worker, "_retry_icon_held_captures", lambda **_k: None)

    drain = worker._drain_fresh_official_native_arrivals(
        worker.conn,
        as_of_utc="2026-12-29T08:30:00Z",
    )
    assert drain["compiled_count"] == 0
    assert drain["delegated_to_production_writer"] is True

    result = worker.refresh_resident_nwp(as_of_utc="2026-12-29T08:30:00Z")
    assert compile_calls == []
    assert result["state"] == "official_native_reused"
    assert result["station_id"] == "EGLC"
    assert worker.nwp_rotation_state_path.is_file()


def test_verified_quote_shard_cache_reuses_unchanged_and_reloads_on_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lane_common._WS_SHARD_VERIFIED_CACHE.clear()
    token_id = "tok_health_test_1"
    shard_name = f"{hashlib.sha256(token_id.encode('utf-8')).hexdigest()}.json"
    shard_path = tmp_path / shard_name

    def _write_shard(ask: float, obs_at: str) -> None:
        body: dict[str, Any] = {
            "schema": lane_common.TOKEN_SCHEMA,
            "source": "official_polymarket_clob_websocket",
            "evidence_only": True,
            "authorizes_order": False,
            "shard_active": True,
            "token_id": token_id,
            "quote": {
                "token_id": token_id,
                "side": "YES",
                "best_ask": ask,
                "best_bid": round(ask - 0.02, 3),
                "book_observed_at": obs_at,
            },
        }
        body["snapshot_sha256"] = hashlib.sha256(market_ingress._canonical(body)).hexdigest()
        shard_path.write_text(json.dumps(body), encoding="utf-8")

    _write_shard(0.42, "2026-12-29T08:20:00Z")
    load_count = 0
    real_load = lane_common.load_bounded_json

    def _counted_load(p: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal load_count
        load_count += 1
        return real_load(p, *args, **kwargs)

    monkeypatch.setattr(lane_common, "load_bounded_json", _counted_load)
    p1 = lane_common._load_verified_quote_shard_cached(shard_path)
    p2 = lane_common._load_verified_quote_shard_cached(shard_path)
    assert p1 is not None and p2 is p1
    assert load_count == 1

    # Mutate shard on disk (size + mtime change) -> cache must invalidate & reload.
    _write_shard(0.55, "2026-12-29T08:21:15.123Z")
    p3 = lane_common._load_verified_quote_shard_cached(shard_path)
    assert p3 is not None and p3["quote"]["best_ask"] == 0.55
    assert load_count == 2


def test_warm_live_ws_ask_ring_uses_manifest_scopes_without_envelope_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE basket_probability_envelope (station_id TEXT)")

    def _forbid_envelope_scan(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("_warm_live_ws_ask_ring_readonly must not scan basket_probability_envelope")

    monkeypatch.setattr(seb_lane, "_active_v10_scopes", _forbid_envelope_scan)
    monkeypatch.setattr(
        seb_lane,
        "_ws_manifest_root",
        lambda _p: {
            "state": "connected",
            "scope_manifests": {"EGLC|2026-12-29": {}, "ZUUU|2026-12-30": {}},
        },
    )
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        seb_lane,
        "live_ws_snapshot",
        lambda _c, _r, *, station_id, event_date, **_kw: (
            seen.append((station_id, event_date)) or {"ok": True}
        ),
    )
    seb_lane._LAST_PAUSED_RING_WARM_MONO = 0.0
    seb_lane._LAST_PAUSED_RING_WARM_KEY = ""
    warmed = seb_lane._warm_live_ws_ask_ring_readonly(
        conn,
        ws_manifest_path="custom_test_manifest",
        now_utc="2026-12-29T08:30:00Z",
    )
    assert warmed == 2
    assert seen == [("EGLC", "2026-12-29"), ("ZUUU", "2026-12-30")]


def test_fit_p0_ngr_hosted_sweep_timeout_accommodates_v17_runtime() -> None:
    src = (Path(__file__).resolve().parents[1] / "scripts" / "weather_basket_yes_daemon.py").read_text(
        encoding="utf-8"
    )
    assert '"fit_p0_ngr",\n        "scripts/fit_p0_ngr_sweep.sh",\n        86400.0,\n        3600.0,' in src


def test_latest_full_day_member_values_cache_preserves_asof_and_tracks_appends(
    tmp_path: Path,
) -> None:
    nep0._FULL_DAY_MEMBER_VALUES_CACHE.clear()
    db_path = tmp_path / "hist_members.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE calibration_native_ensemble_historical_member_run (
            station_id TEXT NOT NULL,
            target_local_date TEXT NOT NULL,
            ensemble_system_id TEXT NOT NULL,
            qc_status TEXT NOT NULL,
            native_run_init_utc TEXT,
            archive_query_at_utc TEXT NOT NULL,
            member_id TEXT NOT NULL,
            raw_tmax_c REAL
        )
        """
    )
    for m_idx in range(6):
        conn.execute(
            "INSERT INTO calibration_native_ensemble_historical_member_run VALUES (?,?,?,?,?,?,?,?)",
            (
                "EGLC",
                "2026-12-29",
                "ECMWF_IFS_ENS_OPEN_PF50",
                "ACCEPTED",
                "2026-12-28T18:00:00Z",
                "2026-12-28T23:00:00Z",
                f"m{m_idx}",
                10.0 + m_idx,
            ),
        )
        # Future-queried 00Z run must remain invisible before 05:00Z strict-as-of
        conn.execute(
            "INSERT INTO calibration_native_ensemble_historical_member_run VALUES (?,?,?,?,?,?,?,?)",
            (
                "EGLC",
                "2026-12-29",
                "ECMWF_IFS_ENS_OPEN_PF50",
                "ACCEPTED",
                "2026-12-29T00:00:00Z",
                "2026-12-29T05:00:00Z",
                f"m{m_idx}",
                20.0 + m_idx,
            ),
        )
    conn.commit()

    early = nep0._latest_full_day_member_values(
        conn,
        station_id="EGLC",
        event_date="2026-12-29",
        system_id="ECMWF_IFS_ENS_OPEN_PF50",
        timezone_name="Europe/London",
        decision_at_utc="2026-12-29T02:00:00Z",
    )
    assert early is not None
    assert early[1] == "2026-12-28T18:00:00Z"
    assert sorted(early[0]) == [10.0, 11.0, 12.0, 13.0, 14.0, 15.0]
    assert len(nep0._FULL_DAY_MEMBER_VALUES_CACHE) == 1

    later = nep0._latest_full_day_member_values(
        conn,
        station_id="EGLC",
        event_date="2026-12-29",
        system_id="ECMWF_IFS_ENS_OPEN_PF50",
        timezone_name="Europe/London",
        decision_at_utc="2026-12-29T06:00:00Z",
    )
    assert later is not None
    assert later[1] == "2026-12-29T00:00:00Z"
    assert sorted(later[0]) == [20.0, 21.0, 22.0, 23.0, 24.0, 25.0]

    # Appending new rows moves MAX(rowid) and immediately invalidates the old cache key
    for m_idx in range(6):
        conn.execute(
            "INSERT INTO calibration_native_ensemble_historical_member_run VALUES (?,?,?,?,?,?,?,?)",
            (
                "EGLC",
                "2026-12-29",
                "ECMWF_IFS_ENS_OPEN_PF50",
                "ACCEPTED",
                "2026-12-29T00:00:00Z",
                "2026-12-29T06:30:00Z",
                f"m{m_idx}",
                30.0 + m_idx,
            ),
        )
    conn.commit()
    refreshed = nep0._latest_full_day_member_values(
        conn,
        station_id="EGLC",
        event_date="2026-12-29",
        system_id="ECMWF_IFS_ENS_OPEN_PF50",
        timezone_name="Europe/London",
        decision_at_utc="2026-12-29T07:00:00Z",
    )
    assert refreshed is not None
    assert sorted(refreshed[0]) == [30.0, 31.0, 32.0, 33.0, 34.0, 35.0]
    conn.close()

