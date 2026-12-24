from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

import numpy as np

from bayes_basket_target import realisation_layer, realisation_observation as obs, realisation_store
from bayes_basket_target.contracts import ContractError, content_sha256


@pytest.fixture
def sample(tmp_path, monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
      CREATE TABLE basket_probability_envelope(envelope_id TEXT,stage TEXT,station_id TEXT,event_date TEXT,
        decision_at_utc TEXT,created_at TEXT,fresh_until_utc TEXT,posterior_version TEXT,lineage_json TEXT,
        content_sha256 TEXT,state TEXT,settlement_timezone TEXT);
      CREATE TABLE basket_probability_bridge_history(history_id TEXT,checkpoint_id TEXT,stage TEXT,station_id TEXT,
        event_date TEXT,decision_at_utc TEXT,created_at_utc TEXT,envelope_content_sha256 TEXT,state TEXT);
      INSERT INTO basket_probability_envelope VALUES('env','P0','TEST','2026-12-01',
        '2026-11-30T12:00:00Z','2026-11-30T12:00:00Z','2026-11-30T13:00:00Z','outer',
        '{"p0_ngr_json":{"rule":"p0_ngr_v15","state":"SERVED"}}','envsha','COMMITTED','UTC');
      INSERT INTO basket_probability_bridge_history VALUES('hist','env','P0','TEST','2026-12-01',
        '2026-11-30T12:00:00Z','2026-11-30T12:00:00Z','envsha','COMMITTED');
    """)
    conn.executescript(obs.DDL)
    rows = [{"station_id": "TEST", "event_date": "2026-12-01", "settlement_timezone": "UTC",
             "outcome": "20°C", "slug": "market", "yes_token": "token",
             "order_min_size": 5, "order_price_min_tick_size": .01, "lower": 19.5, "upper": 20.5}]
    from bayes_basket_target import current_model_scope  # noqa: PLC0415

    monkeypatch.setattr(obs, "_load_registry", lambda *a, **k: {"TEST|2026-12-01": rows})
    monkeypatch.setattr(obs, "segment_start_utc", lambda: "2026-11-28T00:00:00Z")
    monkeypatch.setattr(current_model_scope, "segment_start_utc", lambda: "2026-11-28T00:00:00Z")
    monkeypatch.setattr(current_model_scope, "event_floor", lambda: "2026-11-28")
    monkeypatch.setattr(current_model_scope, "_active_p0_rule", lambda: "p0_ngr_v15")
    quote = {"token_id": "token", "side": "YES", "slug": "market", "event_date": "2026-12-01",
             "outcome": "20°C", "bids": [{"price": .4, "size": 10}],
             "asks": [{"price": .42, "size": 10}], "book_observed_at": "2026-11-30T12:00:01Z",
             "created_at": "2026-11-30T12:00:01Z"}
    root = {"schema": "clob_ws_latest_quote_snapshot_v1", "state": "connected", "source": "official_polymarket_clob_websocket",
            "evidence_only": True, "authorizes_order": False, "active_shards": [0], "expected_shards": 1,
            "quote_storage": "inline_v1", "quotes_by_token": {"token": quote}, "unmaterialized_tokens": [],
            "market_registry_scope": {"event_date": "2026-12-01", "station_allowlist": ["TEST"],
                "settlement_timezones_by_station": {"TEST": "UTC"}, "markets_by_token": {
                    "token": {"station_id": "TEST", "event_date": "2026-12-01",
                              "settlement_timezone": "UTC", "outcome": "20°C", "slug": "market"}}}}
    root["snapshot_sha256"] = hashlib.sha256(json.dumps(root, ensure_ascii=False, sort_keys=True,
                                                        separators=(",", ":")).encode()).hexdigest()
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(root), encoding="utf-8")
    yield conn, path
    conn.close()


def _prepare(conn, path, at="2026-11-30T12:00:03Z"):
    return obs.prepare(conn, manifest_path=path, station="TEST", day="2026-12-01", decided_at_utc=at)


def test_observation_is_not_a_decision_and_is_idempotent(sample):
    conn, path = sample
    result = _prepare(conn, path)
    assert result["evidence_class"] == "OBSERVATIONAL_CANDIDATE_NOT_OOS"
    receipt = obs.commit(conn, result, committed_at_utc="2026-11-30T12:00:04Z")
    assert receipt["state"] == "committed" and receipt["orders_submitted"] == 0
    assert receipt["calls_order_gateway"] is False and receipt["authorizes_order"] is False
    assert obs.commit(conn, result, committed_at_utc="2026-11-30T12:00:05Z")["state"] == "already_observed"
    assert conn.execute(f"SELECT COUNT(*) FROM {obs.TABLE}").fetchone()[0] == 1


def test_stale_future_wrong_root_and_rehashed_forgery_fail_closed(sample):
    conn, path = sample
    with pytest.raises(ContractError, match="quote_clock_invalid"):
        _prepare(conn, path, at="2026-11-30T12:01:01Z")
    result = _prepare(conn, path)
    with pytest.raises(ContractError, match="expired_before_commit"):
        obs.commit(conn, result, committed_at_utc="2026-11-30T12:01:01Z")
    forged = {**result, "buckets_json": "[]"}
    digest = content_sha256({k: v for k, v in forged.items() if k not in {"content_sha256", "observation_id"}})
    forged.update(content_sha256=digest, observation_id="realobs_" + digest[:40])
    with pytest.raises(ContractError, match="manifest_drift"):
        obs.commit(conn, forged, committed_at_utc="2026-11-30T12:00:04Z")
    conn.execute("UPDATE basket_probability_envelope SET lineage_json=? WHERE envelope_id='env'",
                 (json.dumps({"p0_ngr_json": {"rule": "p0_ngr_v8", "state": "SERVED"}}),))
    with pytest.raises(ContractError, match="current_probability_missing"):
        obs.commit(conn, result, committed_at_utc="2026-11-30T12:00:04Z")
    assert conn.execute(f"SELECT COUNT(*) FROM {obs.TABLE}").fetchone()[0] == 0


def test_row_cap_and_atomic_failure_do_not_leave_observations(sample, monkeypatch):
    conn, path = sample
    result = _prepare(conn, path)
    monkeypatch.setattr(obs, "MAX_HOT_ROWS", 0)
    with pytest.raises(ContractError, match="hot_row_cap"):
        obs.commit(conn, result, committed_at_utc="2026-11-30T12:00:04Z")
    assert conn.execute(f"SELECT COUNT(*) FROM {obs.TABLE}").fetchone()[0] == 0
    monkeypatch.setattr(obs, "MAX_HOT_ROWS", 10)
    conn.execute(f"CREATE TRIGGER fail_insert BEFORE INSERT ON {obs.TABLE} BEGIN SELECT RAISE(ABORT,'test_failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match="test_failure"):
        obs.commit(conn, result, committed_at_utc="2026-11-30T12:00:04Z")
    assert conn.execute(f"SELECT COUNT(*) FROM {obs.TABLE}").fetchone()[0] == 0


def test_independent_observation_identity_does_not_hold_live_decision_key(sample):
    conn, path = sample
    conn.execute("CREATE TABLE basket_policy_training_fact(decision_scope_key TEXT UNIQUE)")
    result = _prepare(conn, path)
    obs.commit(conn, result, committed_at_utc="2026-11-30T12:00:04Z")
    conn.execute("INSERT INTO basket_policy_training_fact VALUES ('live-economic-scope')")
    assert conn.execute("SELECT COUNT(*) FROM basket_policy_training_fact").fetchone()[0] == 1


def test_quote_from_future_never_becomes_observed_evidence(sample):
    conn, path = sample
    root = json.loads(path.read_text(encoding="utf-8"))
    root["quotes_by_token"]["token"]["book_observed_at"] = "2026-11-30T12:00:04Z"
    root.pop("snapshot_sha256")
    root["snapshot_sha256"] = hashlib.sha256(json.dumps(root, ensure_ascii=False, sort_keys=True,
                                                        separators=(",", ":")).encode()).hexdigest()
    path.write_text(json.dumps(root), encoding="utf-8")
    with pytest.raises(ContractError, match="quote_clock_invalid"):
        _prepare(conn, path, at="2026-11-30T12:00:03Z")


def test_manifest_registry_cannot_silently_relabel_the_token(sample):
    conn, path = sample
    root = json.loads(path.read_text(encoding="utf-8"))
    root["market_registry_scope"]["markets_by_token"]["token"]["outcome"] = "21°C"
    root.pop("snapshot_sha256")
    root["snapshot_sha256"] = hashlib.sha256(json.dumps(root, ensure_ascii=False, sort_keys=True,
                                                        separators=(",", ":")).encode()).hexdigest()
    path.write_text(json.dumps(root), encoding="utf-8")
    with pytest.raises(ContractError, match="manifest_registry_drift"):
        _prepare(conn, path)


def test_closed_observation_population_is_separate_from_oos(sample, monkeypatch):
    conn, path = sample
    conn.execute("ALTER TABLE basket_probability_envelope ADD COLUMN probabilities_json TEXT")
    conn.execute("UPDATE basket_probability_envelope SET probabilities_json=? WHERE envelope_id='env'",
                 (json.dumps({"20°C": 1.0}),))
    result = _prepare(conn, path)
    obs.commit(conn, result, committed_at_utc="2026-11-30T12:00:04Z")
    conn.executescript("""
      CREATE TABLE basket_station_day_settlement_label(station_id TEXT,event_date TEXT,settled_bucket TEXT,
        known_at_utc TEXT,truth_content_sha256 TEXT,truth_revision_no INTEGER,created_at_utc TEXT);
      INSERT INTO basket_station_day_settlement_label VALUES('TEST','2026-12-01','20°C',
        '2026-12-02T00:10:00Z','truth',1,'2026-12-02T00:10:00Z');
      CREATE TABLE calibration_station_daily_high_truth(station_id TEXT,local_date TEXT,content_sha256 TEXT,
        canonical_committed_at_utc TEXT,settlement_timezone TEXT,revision_no INTEGER,qc_status TEXT,source_lane TEXT);
      INSERT INTO calibration_station_daily_high_truth VALUES('TEST','2026-12-01','truth',
        '2026-12-02T00:10:00Z','UTC',1,'ACCEPTED','AWC');
    """)
    monkeypatch.setattr(realisation_store.run_change, "family_runs", lambda *a, **k: {})
    monkeypatch.setattr(realisation_store, "_ladder_inputs", lambda *a, **k: {
        "state": "ok", "order": ["20°C"], "features": {
            "terms": np.zeros((1, len(realisation_layer.PARAM_NAMES))), "q": np.ones(1), "mode": 0,
            "centres_agree": True}})
    rows, before = realisation_store.observation_population(conn, cutoff_utc="2026-12-01T23:59:00Z", stage="P0")
    assert rows == [] and before["state"] == "no_closed_truth"
    statements = []
    conn.set_trace_callback(statements.append)
    rows, after = realisation_store.observation_population(conn, cutoff_utc="2026-12-02T01:00:00Z", stage="P0")
    conn.set_trace_callback(None)
    assert len(rows) == after["decisions"] == 1
    assert rows[0]["weight"] == 1 and rows[0]["evidence_class"] == "OBSERVATIONAL_CANDIDATE_NOT_OOS"
    label_queries = [sql for sql in statements if "FROM basket_station_day_settlement_label" in sql]
    assert label_queries and all("station_id=" in sql and "event_date=" in sql for sql in label_queries)

    # Crossing the population limit must refuse the whole fit, not silently
    # train on whichever rows happened to be read first.
    monkeypatch.setattr(realisation_store, "MAX_OBSERVATION_ROWS", 0)
    rows, limited = realisation_store.observation_population(conn, cutoff_utc="2026-12-02T01:00:00Z", stage="P0")
    assert rows == [] and limited["state"] == "resource_limit"
    monkeypatch.setattr(realisation_store, "MAX_OBSERVATION_ROWS", 5000)

    # A later revision cannot leak into an earlier fit, nor may an old label
    # stand in for a correction which the truth lane has already accepted.
    conn.execute("INSERT INTO basket_station_day_settlement_label VALUES(?,?,?,?,?,?,?)",
                 ("TEST", "2026-12-01", "21°C", "2026-12-02T02:00:00Z", "truth2", 2,
                  "2026-12-02T02:00:00Z"))
    conn.execute("INSERT INTO calibration_station_daily_high_truth VALUES(?,?,?,?,?,?,?,?)",
                 ("TEST", "2026-12-01", "truth2", "2026-12-02T02:00:00Z", "UTC", 2, "ACCEPTED", "AWC"))
    rows, state = realisation_store.observation_population(conn, cutoff_utc="2026-12-02T01:00:00Z", stage="P0")
    assert rows == [] and state["state"] == "no_closed_truth"


def test_observations_cannot_promote_formal_gate(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(realisation_store, "population", lambda *a, **k: ([], {"decisions": 0}))
    fake = [{"event_date": f"2026-11-{day:02}", "observation_id": str(day)} for day in range(20, 28)]
    monkeypatch.setattr(realisation_store, "observation_population", lambda *a, **k: (fake, {"decisions": len(fake)}))
    monkeypatch.setattr(realisation_store.layer, "stack", lambda rows: {})
    monkeypatch.setattr(realisation_store, "fit_supported", lambda arrays: (np.zeros(len(realisation_layer.PARAM_NAMES)), []))
    monkeypatch.setattr(realisation_store, "shadow_realisation", lambda *a, **k: {})
    out = realisation_store.refit(conn, cutoff_utc="2026-11-30T12:00:00Z", stage="P0")
    assert out["gate"]["state"] == realisation_store.STATE_ACCUMULATING and out["theta"] is None
    assert out["observational_candidate"]["state"] == "CANDIDATE_NOT_OOS"
    assert out["observational_candidate"]["counts_as_oos"] is False
    assert out["observational_candidate"]["authorizes_order"] is False
    conn.close()
