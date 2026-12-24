"""Current-version training evidence must have a contemporaneous official book."""
from __future__ import annotations

import sqlite3

import pytest

import json

from bayes_basket_target import current_model_scope, realisation_store, stage_authority


@pytest.fixture
def evidence(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
    CREATE TABLE basket_probability_envelope (
      envelope_id TEXT, content_sha256 TEXT, created_at TEXT, state TEXT,
      station_id TEXT, event_date TEXT, stage TEXT, settlement_timezone TEXT, posterior_sha256 TEXT);
    CREATE TABLE basket_probability_bridge_history (
      history_id TEXT, checkpoint_id TEXT, envelope_content_sha256 TEXT,
      state TEXT, station_id TEXT, event_date TEXT, stage TEXT);
    CREATE TABLE basket_official_ws_snapshot (
      snapshot_id TEXT, quote_source TEXT, quote_observed_at TEXT, quote_expires_at TEXT,
      created_at TEXT, state TEXT, station_id TEXT, event_date TEXT, settlement_timezone TEXT, content_sha256 TEXT);
    INSERT INTO basket_probability_envelope VALUES
      ('e','sha','2026-11-29T12:00:00Z','COMMITTED','TEST','2026-11-30','P0','UTC','post');
    INSERT INTO basket_probability_bridge_history VALUES
      ('h','e','sha','COMMITTED','TEST','2026-11-30','P0');
    INSERT INTO basket_official_ws_snapshot VALUES
      ('q','OFFICIAL_CLOB_WS','2026-11-29T12:00:01Z','2026-11-29T12:01:00Z',
       '2026-11-29T12:00:02Z','COMMITTED','TEST','2026-11-30','UTC','quote');
    """)
    monkeypatch.setattr(current_model_scope, "history_is_current", lambda *a, **k: True)
    monkeypatch.setattr(stage_authority, "served_belief_row", lambda *a, **k: {"history_id": "h", "stage": "P0"})
    yield conn
    conn.close()


def current(conn, at="2026-11-29T12:00:03Z"):
    return realisation_store._fact_evidence_is_current(
        conn, station="TEST", day="2026-11-30", stage="P0", decided=at,
        timezone="UTC", envelope_id="e", snapshot_id="q", posterior_sha="post", quote_sha="quote")


def test_valid_quote_and_time_edges(evidence):
    assert current(evidence)
    assert not current(evidence, "2026-11-29T12:00:01Z")  # not yet committed
    assert current(evidence, "2026-11-29T12:00:59.999999Z")
    assert not current(evidence, "2026-11-29T12:01:00Z")
    assert current(evidence, "2026-11-29T12:00:03Z")  # return to valid instant


@pytest.mark.parametrize("sql", [
    "UPDATE basket_official_ws_snapshot SET quote_source='REST'",
    "UPDATE basket_official_ws_snapshot SET state='DRAFT'",
    "UPDATE basket_official_ws_snapshot SET station_id='OTHER'",
    "UPDATE basket_official_ws_snapshot SET settlement_timezone='Asia/Shanghai'",
    "UPDATE basket_official_ws_snapshot SET quote_observed_at='2026-11-29T11:59:59Z'",
    "UPDATE basket_probability_bridge_history SET envelope_content_sha256='wrong'",
    "UPDATE basket_probability_envelope SET posterior_sha256='wrong'",
    "UPDATE basket_official_ws_snapshot SET content_sha256='wrong'",
    "UPDATE basket_probability_envelope SET stage='P1'",
])
def test_invalid_lineage_quote_and_scope_are_refused(evidence, sql):
    evidence.execute(sql)
    assert not current(evidence)


def test_current_authority_is_always_rechecked(evidence, monkeypatch):
    assert current(evidence)
    monkeypatch.setattr(current_model_scope, "history_is_current", lambda *a, **k: False)
    assert not current(evidence)


def test_another_stage_or_checkpoint_supersedes_the_fact(evidence, monkeypatch):
    assert current(evidence)
    monkeypatch.setattr(stage_authority, "served_belief_row", lambda *a, **k: {"history_id": "new", "stage": "P0"})
    assert not current(evidence)
    monkeypatch.setattr(stage_authority, "served_belief_row", lambda *a, **k: {"history_id": "h", "stage": "P1"})
    assert not current(evidence)


def test_population_uses_only_closed_current_version_evidence(evidence, monkeypatch):
    from bayes_basket_target import current_model_scope  # noqa: PLC0415

    monkeypatch.undo()  # exercise the real probability authority and truth checks
    monkeypatch.setattr(realisation_store, "_load_population_cache", lambda stage: {})
    monkeypatch.setattr(realisation_store, "_save_population_cache", lambda *args: None)
    monkeypatch.setattr(current_model_scope, "segment_start_utc", lambda: "2026-11-28T00:00:00Z")
    monkeypatch.setattr(current_model_scope, "event_floor", lambda: "2026-11-28")
    monkeypatch.setattr(current_model_scope, "_active_p0_rule", lambda: "p0_ngr_v15")
    evidence.executescript("""
      ALTER TABLE basket_probability_envelope ADD COLUMN decision_at_utc TEXT;
      ALTER TABLE basket_probability_envelope ADD COLUMN fresh_until_utc TEXT;
      ALTER TABLE basket_probability_envelope ADD COLUMN posterior_version TEXT;
      ALTER TABLE basket_probability_envelope ADD COLUMN lineage_json TEXT;
      ALTER TABLE basket_probability_envelope ADD COLUMN probabilities_json TEXT;
      ALTER TABLE basket_probability_bridge_history ADD COLUMN decision_at_utc TEXT;
      ALTER TABLE basket_probability_bridge_history ADD COLUMN created_at_utc TEXT;
      ALTER TABLE basket_official_ws_snapshot ADD COLUMN buckets_json TEXT;
      CREATE TABLE calibration_station_registry(station_id TEXT);
      INSERT INTO calibration_station_registry VALUES('TEST');
      CREATE TABLE basket_policy_training_fact(station_id TEXT,event_date TEXT,decision_at_utc TEXT,
        probability_envelope_id TEXT,ws_snapshot_id TEXT,settlement_timezone TEXT,stage TEXT,
        posterior_sha256 TEXT,quote_sha256 TEXT);
      INSERT INTO basket_policy_training_fact VALUES('TEST','2026-11-30','2026-11-29T12:00:03Z',
        'e','q','UTC','P0','post','quote');
      CREATE TABLE basket_station_day_settlement_label(station_id TEXT,event_date TEXT,settled_bucket TEXT,
        known_at_utc TEXT,truth_content_sha256 TEXT,truth_revision_no INTEGER,created_at_utc TEXT);
      INSERT INTO basket_station_day_settlement_label VALUES('TEST','2026-11-30','20°C',
        '2026-12-01T00:10:00Z','truth',1,'2026-12-01T00:10:00Z');
      CREATE TABLE calibration_station_daily_high_truth(station_id TEXT,local_date TEXT,content_sha256 TEXT,
        canonical_committed_at_utc TEXT,settlement_timezone TEXT,revision_no INTEGER,qc_status TEXT,source_lane TEXT);
      INSERT INTO calibration_station_daily_high_truth VALUES('TEST','2026-11-30','truth',
        '2026-12-01T00:10:00Z','UTC',1,'ACCEPTED','AWC');
      UPDATE basket_probability_envelope SET decision_at_utc='2026-11-29T12:00:00Z',
        fresh_until_utc='2026-11-29T13:00:00Z',posterior_version='outer',
        lineage_json='{"p0_ngr_json":{"rule":"p0_ngr_v15","state":"SERVED"}}',
        probabilities_json='{"19°C":0.2,"20°C":0.5,"21°C":0.3}';
      UPDATE basket_probability_bridge_history SET decision_at_utc='2026-11-29T12:00:00Z',
        created_at_utc='2026-11-29T12:00:00Z';
    """)
    ladder = [{"bucket": b, "ordinal": i, "bid_levels": [{"price": p-.01, "shares": 10}],
               "ask_levels": [{"price": p+.01, "shares": 10}], "ask_available": True}
              for i, (b, p) in enumerate((("19°C", .2), ("20°C", .5), ("21°C", .3)))]
    evidence.execute("UPDATE basket_official_ws_snapshot SET buckets_json=?", (json.dumps(ladder),))
    rows, counts = realisation_store.population(evidence, cutoff_utc="2026-12-01T01:00:00Z", stage="P0")
    assert len(rows) == counts["decisions"] == 1
    assert rows[0]["weight"] == 1.0
    evidence.execute("UPDATE basket_probability_envelope SET lineage_json=?",
                     (json.dumps({"p0_ngr_json": {"rule": "p0_ngr_v10", "state": "SERVED"}}),))
    rows, counts = realisation_store.population(evidence, cutoff_utc="2026-12-01T01:00:00Z", stage="P0")
    assert not rows and counts["invalid_current_evidence"] == 1
    evidence.execute("UPDATE basket_probability_envelope SET lineage_json=?",
                     (json.dumps({"p0_ngr_json": {"rule": "p0_ngr_v15", "state": "SERVED"}}),))
    rows, _ = realisation_store.population(evidence, cutoff_utc="2026-12-01T01:00:00Z", stage="P0")
    assert len(rows) == 1
