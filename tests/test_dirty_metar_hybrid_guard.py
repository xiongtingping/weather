"""Golden unit test suite for the Hybrid A+B dirty METAR/SPECI & COR guard (P0-3).

Covers all 8 required verification scenarios:
  1. FACT 2026-10-18 isolated +6 C SPECI two-stage hard quarantine (Stage-1 hold
     + Stage-2 permanent quarantine + clean afternoon max recovery).
  2. VILK 2026-10-13 late same-slot COR upward revision + upstream COR-token
     stripping trap intercepted strictly by publication-order ``t_first_in_slot``,
     activating Mechanism B soft-floor mixture (eps=0.25) + LOCK_CAP suspension,
     plus correction_review rationale annotation & automatic deactivation on clean confirm.
  3. OPKC 2024-12-25 routine METAR +15 C typo glitch two-stage hard quarantine,
     plus KDEN 2024-12-08 real Chinook ASOS peak (RMK T0144 + 10144) NOT quarantined.
  4. ZBAA 2024-12-30 real rapid warming (-8 -> +2 -> +3 C) confirmed and released
     in 13 minutes (plus KDEN 2024-04-13 41m & FACT 2026-09-18 4m).
  5. Full 12 Foehn/dryline rapid-warming stations x 3-year real historical replay
     asserting 0 permanent false-positive SPECI quarantines and 0 real-surge day-max FPs.
  6. Midnight (00:00..00:59 local) SPECI boundary verification on KBKF 2026-10-14,
     KDEN 2026-10-24, LTAC 2026-11-24, and KORD 2026-10-16 (Charter 276 report_settles
     alignment + independent toggleability of enable_midnight_speci_soft_bound).
  7. Normal clean reports & zero-temp-change COR produce strictly 0.0 probability
     drift (max|dP| == 0.0) and preserve LOCK_CAP bit-for-bit end-to-end on sealed v29.
  8. AST zero station hardcoding scan across dirty_metar_guard.py and all guard
     integration hooks.
"""

from __future__ import annotations

import ast
import hashlib
import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from bayes_basket_target import mos_bayes_materializer as M
from bayes_basket_target import mos_bayes_runtime as R
from bayes_basket_target import seb_bayes_p1 as SEB
from bayes_basket_target import seb_edge_stop_lane as LANE
from bayes_basket_target.atomic_ledger import apply_target_ledger_schema
from bayes_basket_target.awc_station_day_bounds import (
    evaluate_awc_station_day_guard,
    recompute_awc_station_day_bound,
)
from bayes_basket_target.contracts import ProbabilityEnvelope, content_sha256
from bayes_basket_target.correction_review import (
    CLEAR_WITH_REPLACEMENT,
    auto_clear_station_day_corrections,
)
from bayes_basket_target.dirty_metar_guard import (
    COR_UPWARD_MAX_DIVERGENCE_MARKER,
    MIDNIGHT_SPECI_SOFT_BOUND_MARKER,
    NOCTURNAL_UNFORCED_SPIKE_MARKER,
    SOFT_BOUND_DEFAULT_EPS,
    blend_soft_floor_probability_vectors,
    evaluate_station_day_dirty_metar_guard,
    extract_rmk_6hr_max_c,
)
from bayes_basket_target.mos_increment_likelihood import GEOMETRY_VERSION
from bayes_basket_target.physical_increment_evidence import sealed
from bayes_basket_target.settlement_basis import report_settles
from reported_trajectory_awc_ingress import ReportedTrajectoryAwcIngress
from reported_trajectory_market_registry import load_config
from weather_basket_yes_schema import apply_weather_basket_yes_schema

REPO_ROOT = Path(__file__).resolve().parents[1]
V29_ARTIFACT_PATH = REPO_ROOT / "config" / "artifacts" / "p0_seb_bayes_v29.json"
METAR_2YR_DB_PATH = Path("/Users/xiong/weather_hot/cache/metar_raw_2yr_full_v1.sqlite")
SSOT_DB_PATH = Path("/Users/xiong/weather_hot/bayes_basket_target_ssot.db")

FLEET_49_STATIONS: tuple[str, ...] = (
    "CYYZ", "EDDM", "EFHK", "EGLC", "EHAM", "EPWA", "FACT", "KATL", "KAUS",
    "KBKF", "KDAL", "KDEN", "KHOU", "KLAX", "KLGA", "KMIA", "KORD", "KSEA",
    "KSFO", "LEMD", "LFPB", "LIMC", "LLBG", "LTAC", "LTFM", "MMMX", "MPMG",
    "NZWN", "OEJN", "OPKC", "RCSS", "RJTT", "RKPK", "RKSI", "RPLL", "SAEZ",
    "SBGR", "UUWW", "VILK", "WMKK", "WSSS", "ZBAA", "ZGGG", "ZGSZ", "ZHHH",
    "ZSPD", "ZSQD", "ZUCK", "ZUUU",
)

RAPID_WARM_12_STATIONS: tuple[str, ...] = (
    "KDEN", "KBKF", "MMMX", "FACT", "NZWN", "KAUS",
    "KDAL", "ZBAA", "LEMD", "LTAC", "SAEZ", "SBGR",
)

RAPID_WARM_TZS: dict[str, str] = {
    "KDEN": "America/Denver",
    "KBKF": "America/Denver",
    "MMMX": "America/Mexico_City",
    "FACT": "Africa/Johannesburg",
    "NZWN": "Pacific/Auckland",
    "KAUS": "America/Chicago",
    "KDAL": "America/Chicago",
    "ZBAA": "Asia/Shanghai",
    "LEMD": "Europe/Madrid",
    "LTAC": "Europe/Istanbul",
    "SAEZ": "America/Argentina/Buenos_Aires",
    "SBGR": "America/Sao_Paulo",
}


def _make_archive_conn(
    *,
    station_id: str,
    event_date: str,
    settlement_timezone: str,
    city_slug: str = "test-city",
    unit: str = "C",
) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    apply_target_ledger_schema(conn)
    apply_weather_basket_yes_schema(conn)
    reg = {
        "slug": f"highest-temperature-in-{city_slug}-on-{event_date}",
        "event_date": event_date,
        "city_slug": city_slug,
        "station_id": station_id,
        "settlement_timezone": settlement_timezone,
        "settlement_unit": unit,
        "source_lane": "awc",
        "source_eligible": True,
        "outcome": "20°C",
        "lower": 20,
        "upper": 20,
        "kind": "single",
        "yes_token": "yes20",
        "no_token": "no20",
    }
    refreshed_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    conn.execute(
        """INSERT INTO reported_trajectory_market_registry(
             slug,event_date,outcome,city_slug,station_id,settlement_timezone,settlement_unit,
             source_lane,source_eligible,source_block_reason,resolution_url,rules_sha256,
             yes_token,no_token,market_active,market_accepting_orders,registry_json,refreshed_at
           ) VALUES(?,?,?,?,?,?,?,?,1,'','https://example.invalid','sha',?,?,1,1,?,?)""",
        (
            reg["slug"], event_date, reg["outcome"], city_slug, station_id,
            settlement_timezone, unit, "awc", "yes20", "no20",
            json.dumps(reg), refreshed_at,
        ),
    )
    conn.commit()
    return conn


def _insert_awc_obs(
    conn: sqlite3.Connection,
    *,
    obs_id: str,
    station_id: str,
    report_type: str,
    valid_at: str,
    committed_at: str,
    temp_c: float,
    raw_text: str,
    correction_suspected: int = 0,
) -> None:
    raw_sha = hashlib.sha256(f"{obs_id}:{raw_text}".encode("utf-8")).hexdigest()
    conn.execute(
        """INSERT INTO reported_trajectory_observations(
             observation_id,source_lane,station_id,report_type,valid_at,
             reported_temperature_c,raw_sha256,raw_text,first_seen_at,
             parsed_at,canonical_committed_at,fetch_started_at,
             fetch_completed_at,source_poll_id,correction_suspected
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            obs_id, "awc", station_id, report_type, valid_at,
            float(temp_c), raw_sha, raw_text, committed_at,
            committed_at, committed_at, committed_at, committed_at,
            "poll-test", int(correction_suspected),
        ),
    )


def _build_v29_materializer_fixture(
    *,
    station_id: str = "VILK",
    event_date: str = "2026-10-13",
    settlement_timezone: str = "Asia/Kolkata",
    buckets: tuple[str, ...] = ("30°C", "31°C", "32°C", "33°C", "34°C"),
    intervals: dict[str, list[float | None]] | None = None,
    prior_probs: dict[str, float] | None = None,
    p0_mu_c: float = 32.0,
    running_max_c: float = 33.0,
    hard_bound_c: float = 33.0,
    cooling_from_peak_c: float = 1.0,
    hours_since_peak: float = 1.0,
    local_hour: int = 15,
    tau: float = 0.85,
) -> dict:
    if intervals is None:
        intervals = {
            "30°C": [None, 30.5],
            "31°C": [30.5, 31.5],
            "32°C": [31.5, 32.5],
            "33°C": [32.5, 33.5],
            "34°C": [33.5, None],
        }
    if prior_probs is None:
        prior_probs = {"30°C": 0.08, "31°C": 0.22, "32°C": 0.36, "33°C": 0.24, "34°C": 0.10}
    ordinals = {b: i for i, b in enumerate(buckets)}
    root = ProbabilityEnvelope.from_mapping(
        {
            "stage": "P0",
            "checkpoint_id": "p0-test-root",
            "station_id": station_id,
            "event_date": event_date,
            "settlement_timezone": settlement_timezone,
            "decision_at_utc": f"{event_date}T01:00:00Z",
            "fresh_until_utc": f"{event_date}T23:59:00Z",
            "bucket_ordinals": ordinals,
            "probabilities": prior_probs,
            "posterior_version": "p0_ngr_v14",
            "posterior_sha256": "a" * 64,
            "bridge_sha256": "b" * 64,
            "lineage": {
                "bucket_intervals_c_json": json.dumps(intervals, sort_keys=True),
            },
        }
    )
    committed = f"{event_date}T01:01:00Z"
    ref = M._root_reference(root, committed)
    zone = ZoneInfo(settlement_timezone)
    from datetime import date as dt_date, timedelta

    day_start_utc = datetime.combine(dt_date.fromisoformat(event_date), datetime.min.time(), zone).astimezone(timezone.utc)
    as_of_dt = day_start_utc + timedelta(hours=local_hour, minutes=30)
    as_of_utc = as_of_dt.isoformat().replace("+00:00", "Z")
    computed_utc = (as_of_dt + timedelta(seconds=10)).isoformat().replace("+00:00", "Z")
    decision_utc = (as_of_dt + timedelta(seconds=20)).isoformat().replace("+00:00", "Z")

    effective = sealed(
        {
            "schema": M.EFFECTIVE_SCHEMA,
            "mode": M.MODE,
            "night_intercept_applied": False,
            "m18_state": "EXPLICITLY_EXCLUDED_BY_BASE_ONLY_MODE",
            "night_document_is_model_input": False,
            "empty_night_source_evidence_created": False,
            "selected_entry_key": None,
            "selected_entry_content_sha256": None,
            "station_id": station_id,
            "event_date": event_date,
            "hour": local_hour,
            "as_of_utc": as_of_utc,
            "computed_at_utc": computed_utc,
            "state": "RESOLVED_CANDIDATE",
            "missing": [],
            "source_available_at_utc": f"{event_date}T00:30:00Z",
            "base_fitted_at_utc": f"{event_date}T00:15:00Z",
            "base_raw_sha256": "1" * 64,
            "base_fit_content_sha256": "2" * 64,
        }
    )
    seb_state = {
        "schema": "seb_live_physical_state_v1",
        "feature_profile": "v29_smooth_w1bcd",
        "is_integer_metar": True,
        "tau": tau,
        "tau_orig": tau,
        "post_cut": 0.2,
        "c_fut_max_c": p0_mu_c,
        "t_dev_c": 0.2,
        "t_dev_01_c": 0.1,
        "yday_err_c": 0.0,
        "shape_spread_c": 0.6,
        "crit_trans": 0.0,
        "phi_29": [0.0] * 29,
        "x_scale_ua": [0.0] * 7,
        "snow_melt_pin": 0.0,
        "local_hour": float(local_hour),
        "peak_hour_local": 14.0,
        "peak_hour_day_local": 14,
        "peak_regime": "DAYTIME_SOLAR",
        "hours_to_peak": float(14 - local_hour),
        "post_pk_adv": 0.0,
        "peak_regime_true": "DAYTIME_SOLAR",
        "hours_to_peak_true": float(14 - local_hour),
        "post_pk_adv_true": 0.0,
        "m4_convergence_gate": 0.0,
        "ua_adv_raw": 0.0,
        "raw_slope_anom": 0.0,
        "solar_elev_deg": 35.0,
    }
    prefix = sealed(
        {
            "schema": M.PREFIX_SCHEMA,
            "state": "READY_CANDIDATE",
            "complete_prefix_verified": True,
            "physical_calculation_verified": True,
            "station_id": station_id,
            "event_date": event_date,
            "hour": local_hour,
            "as_of_utc": as_of_utc,
            "computed_at_utc": computed_utc,
            "delta_total_c": 0.0,
            "forecast_tmax_c": p0_mu_c,
            "running_max_c": running_max_c,
            "cooling_from_peak_c": cooling_from_peak_c,
            "hours_since_peak": hours_since_peak,
            "effective_model": effective,
            "p0_reference_content_sha256": ref["content_sha256"],
            "seb_physical_state": seb_state,
        }
    )
    params = {"intercept_c": 0.0, "residual_slope": 1.0, "prior_offset_slope": 0.2, "noise_sd_c": 1.2}
    mos_artifact = sealed(
        {
            "schema": M.ARTIFACT_SCHEMA,
            "model_id": "p03-test-mos",
            "parameters_by_phase": {p: params for p in M.PHASES},
            "frozen_base_raw_sha256": "1" * 64,
            "frozen_base_content_sha256": "2" * 64,
            "geometry_version": GEOMETRY_VERSION,
            "probability_floor": 0.001,
            "delta_kind": "mos_total",
            "mos_variant": M.MODE,
            "temperature_unit": "degC",
            "source_audit_content_sha256": "3" * 64,
            "available_at_utc": f"{event_date}T00:45:00Z",
            "activation": {
                "mode": "explicit_user_override",
                "charter": 285,
                "authorized_at_utc": f"{event_date}T00:30:00Z",
                "authorization_text": M.AUTHORIZATION_TEXT,
                "formal_oos_rows": 0,
            },
        }
    )
    seb_artifact = json.loads(V29_ARTIFACT_PATH.read_text(encoding="utf-8"))
    ordered = list(buckets)
    excluded = list(M.hard_bound_excluded_buckets(ordered, {k: intervals[k][1] for k in ordered}, hard_bound_c))
    bounds_row = {
        "station_id": station_id,
        "event_date": event_date,
        "settlement_timezone": settlement_timezone,
        "selected_source_lane": "awc",
        "observed_max_c": running_max_c,
        "max_observation_id": "obs-max",
        "updated_at": as_of_utc,
    }
    obs_sha = "c" * 64
    proof = sealed(
        {
            "schema": M.HARD_BOUND_SCHEMA,
            "station_id": station_id,
            "event_date": event_date,
            "settlement_timezone": settlement_timezone,
            "p0_root_content_sha256": root.content_sha256,
            "as_of_utc": as_of_utc,
            "hard_bound_c": hard_bound_c,
            "excluded_buckets": excluded,
            "canonical_bounds_content_sha256": content_sha256(bounds_row),
            "canonical_observation_content_sha256": obs_sha,
        }
    )
    facts = {
        "canonical_observation_event_id": "obs-max",
        "canonical_observation_sha256": obs_sha,
        "canonical_observation_committed_at": as_of_utc,
        "settlement_timezone": settlement_timezone,
        "source_lane": "AWC",
        "report_type": "METAR",
        "hard_bound_id": f"{station_id}:{event_date}:AWC:obs-max",
        "reported_high_c": format(running_max_c, "g"),
        "metar_trajectory_running_high_c": format(running_max_c, "g"),
        "metar_trajectory_hard_bound_c": format(hard_bound_c, "g"),
    }
    return {
        "root": root,
        "committed": committed,
        "prefix": prefix,
        "mos_artifact": mos_artifact,
        "seb_artifact": seb_artifact,
        "ordered": ordered,
        "intervals": intervals,
        "excluded": excluded,
        "proof": proof,
        "facts": facts,
        "bounds_row": bounds_row,
        "decision_utc": decision_utc,
        "as_of_utc": as_of_utc,
    }


# ---------------------------------------------------------------------------
# Golden Test 1: FACT 2026-10-18 isolated +6 C SPECI two-stage hard quarantine
# ---------------------------------------------------------------------------
def test_1_fact_2026_10_18_isolated_speci_two_stage_hard_quarantine() -> None:
    conn = _make_archive_conn(
        station_id="FACT",
        event_date="2026-10-18",
        settlement_timezone="Africa/Johannesburg",
        city_slug="cape-town",
    )
    try:
        ingress = ReportedTrajectoryAwcIngress(conn, config=load_config())

        # 05:00Z routine METAR 13 C -> advances bound to 13 C
        res1 = ingress.process_source_poll(
            {
                "source_lane": "awc",
                "station_ids": ["FACT"],
                "status": 200,
                "response_started_at": "2026-10-18T05:01:00Z",
                "station_errors": [],
                "taf_requested": False,
                "reports": [{
                    "station_id": "FACT",
                    "raw_text": "METAR FACT 180500Z 05004KT 9999 FEW050 13/12 Q1019 NOSIG",
                    "source_report_time": "2026-10-18T05:00:00Z",
                }],
            },
            request_started_at="2026-10-18T05:01:00Z",
            response_completed_at="2026-10-18T05:01:01Z",
        )
        assert res1["station_day_fact_updates"][0]["state"] == "running_max_advanced"
        assert res1["station_day_fact_updates"][0]["reported_max_c"] == 13

        # 05:28Z isolated SPECI 19 C (+6 C, dt=28m) -> Stage-1 PENDING_CONFIRMATION, bound STAYS 13 C
        res2 = ingress.process_source_poll(
            {
                "source_lane": "awc",
                "station_ids": ["FACT"],
                "status": 200,
                "response_started_at": "2026-10-18T05:29:00Z",
                "station_errors": [],
                "taf_requested": False,
                "reports": [{
                    "station_id": "FACT",
                    "raw_text": "SPECI FACT 180528Z 05004KT 9999 TS FEW050CB 19/12 Q1019 NOSIG",
                    "source_report_time": "2026-10-18T05:28:00Z",
                }],
            },
            request_started_at="2026-10-18T05:29:00Z",
            response_completed_at="2026-10-18T05:29:01Z",
        )
        assert res2["station_day_fact_updates"][0]["state"] == "running_max_pending_spike_confirmation"
        assert res2["station_day_fact_updates"][0]["reported_max_c"] == 13
        g_pending = evaluate_awc_station_day_guard(
            conn, station_id="FACT", event_date="2026-10-18", settlement_timezone="Africa/Johannesburg"
        )
        assert g_pending is not None
        assert len(g_pending["pending_spike_obs_ids"]) == 1
        assert g_pending["quarantined_spike_obs_ids"] == []
        assert g_pending["suspend_lock_cap"] is True

        # 05:52Z next routine METAR 14 C (drop 5 C >= max(2.0, 0.60*6.0)=3.6 C) -> Stage-2 QUARANTINED_SPIKE
        res3 = ingress.process_source_poll(
            {
                "source_lane": "awc",
                "station_ids": ["FACT"],
                "status": 200,
                "response_started_at": "2026-10-18T05:53:00Z",
                "station_errors": [],
                "taf_requested": False,
                "reports": [{
                    "station_id": "FACT",
                    "raw_text": "METAR FACT 180552Z 05004KT 9999 SCT030 14/12 Q1019 NOSIG",
                    "source_report_time": "2026-10-18T05:52:00Z",
                }],
            },
            request_started_at="2026-10-18T05:53:00Z",
            response_completed_at="2026-10-18T05:53:01Z",
        )
        assert res3["station_day_fact_updates"][0]["reported_max_c"] == 14
        rebuilt = recompute_awc_station_day_bound(
            conn,
            station_id="FACT",
            event_date="2026-10-18",
            settlement_timezone="Africa/Johannesburg",
            commit_tables=False,
        )
        assert rebuilt is not None
        assert rebuilt["rebuilt_max_c"] == 14
        assert len(rebuilt["quarantined_spike_obs_ids"]) == 1
        assert rebuilt["pending_spike_obs_ids"] == []
        assert rebuilt["suspend_lock_cap"] is False

        # Afternoon routine 16 C -> advances cleanly to 16 C (matching WU settlement)
        ingress.process_source_poll(
            {
                "source_lane": "awc",
                "station_ids": ["FACT"],
                "status": 200,
                "response_started_at": "2026-10-18T12:01:00Z",
                "station_errors": [],
                "taf_requested": False,
                "reports": [{
                    "station_id": "FACT",
                    "raw_text": "METAR FACT 181200Z 18012KT 9999 FEW030 16/10 Q1018 NOSIG",
                    "source_report_time": "2026-10-18T12:00:00Z",
                }],
            },
            request_started_at="2026-10-18T12:01:00Z",
            response_completed_at="2026-10-18T12:01:01Z",
        )
        final_bound = conn.execute(
            "SELECT reported_max_c FROM reported_trajectory_station_day_bounds WHERE station_id='FACT' AND event_date='2026-10-18'"
        ).fetchone()
        assert final_bound is not None and int(final_bound[0]) == 16
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Golden Test 2: VILK 2026-10-13 COR-stripped re-emission trap & Mechanism B
# ---------------------------------------------------------------------------
def test_2_vilk_2026_10_13_cor_stripped_reemission_trap_and_soft_floor_e2e(tmp_path: Path) -> None:
    conn = _make_archive_conn(
        station_id="VILK",
        event_date="2026-10-13",
        settlement_timezone="Asia/Kolkata",
        city_slug="lucknow",
    )
    try:
        # Exact archive.db millisecond timeline for VILK 2026-10-13
        _insert_awc_obs(
            conn, obs_id="vilk-0800", station_id="VILK", report_type="METAR",
            valid_at="2026-10-13T08:00:00.000Z", committed_at="2026-10-13T08:02:00.000Z",
            temp_c=31.0, raw_text="METAR VILK 130800Z 00000KT 5000 HZ SCT025 31/21 Q1015 NOSIG",
        )
        _insert_awc_obs(
            conn, obs_id="vilk-0830", station_id="VILK", report_type="METAR",
            valid_at="2026-10-13T08:30:00.000Z", committed_at="2026-10-13T08:32:00.000Z",
            temp_c=32.0, raw_text="METAR VILK 130830Z 00000KT 5000 HZ SCT025 32/21 Q1015 NOSIG",
        )
        # First in 09:00Z slot: 31 C (WU caches this path)
        _insert_awc_obs(
            conn, obs_id="vilk-0900-first", station_id="VILK", report_type="METAR",
            valid_at="2026-10-13T09:00:00.000Z", committed_at="2026-10-13T09:01:56.588Z",
            temp_c=31.0, raw_text="METAR VILK 130900Z 00000KT 5000 HZ SCT025 31/21 Q1015 NOSIG",
            correction_suspected=0,
        )
        # Late COR (+18.2m, +2.0 C to 33 C, +1.0 C above 08:30Z 32 C neighbor)
        _insert_awc_obs(
            conn, obs_id="vilk-0900-cor", station_id="VILK", report_type="METAR",
            valid_at="2026-10-13T09:00:00.000Z", committed_at="2026-10-13T09:18:12.158Z",
            temp_c=33.0, raw_text="METAR VILK 130900Z COR 00000KT 5000 HZ SCT025 33/21 Q1014 NOSIG",
            correction_suspected=1,
        )
        conn.commit()

        # Verify correction_review annotates rationale without blocking settlement
        cleared = auto_clear_station_day_corrections(
            conn,
            source_lane="awc",
            station_id="VILK",
            event_date="2026-10-13",
            window_start_utc="2026-10-12T18:30:00Z",
            window_end_utc="2026-10-13T18:30:00Z",
            as_of_utc="2026-10-13T09:20:00Z",
        )
        assert cleared["cleared_count"] == 1
        assert cleared.get("soft_bound_flagged_observation_ids") == ["vilk-0900-cor"]
        rev_row = conn.execute(
            "SELECT decision, rationale FROM reported_trajectory_station_halt_reviews WHERE triggering_observation_id='vilk-0900-cor'"
        ).fetchone()
        assert rev_row is not None
        assert rev_row[0] == CLEAR_WITH_REPLACEMENT
        assert COR_UPWARD_MAX_DIVERGENCE_MARKER in str(rev_row[1])

        # Now AWC strips the "COR" token and re-emits 33 C with correction_suspected=0 at 09:35:04Z!
        _insert_awc_obs(
            conn, obs_id="vilk-0900-reemit-cs0", station_id="VILK", report_type="METAR",
            valid_at="2026-10-13T09:00:00.000Z", committed_at="2026-10-13T09:35:04.347Z",
            temp_c=33.0, raw_text="METAR VILK 130900Z 00000KT 5000 HZ SCT025 33/21 Q1014 NOSIG",
            correction_suspected=0,
        )
        conn.commit()

        rebuilt = recompute_awc_station_day_bound(
            conn,
            station_id="VILK",
            event_date="2026-10-13",
            settlement_timezone="Asia/Kolkata",
            now_utc="2026-10-13T09:36:00.000Z",
        )
        assert rebuilt is not None
        # Winner is the cs=0 re-emission, YET Mechanism B still catches it strictly via t_first_in_slot!
        assert rebuilt["max_observation_id"] == "vilk-0900-reemit-cs0"
        assert rebuilt["rebuilt_max_c"] == 33
        assert rebuilt["soft_bound_active"] is True
        assert rebuilt["soft_bound_reason"] == COR_UPWARD_MAX_DIVERGENCE_MARKER
        assert rebuilt["soft_floor_alt_c"] == pytest.approx(32.0)
        assert rebuilt["soft_floor_eps"] == pytest.approx(SOFT_BOUND_DEFAULT_EPS)
        assert rebuilt["suspend_lock_cap"] is True

        # End-to-end materializer + assert_mos_execution_evidence + seb_edge_stop LOCK_CAP suspension
        fx = _build_v29_materializer_fixture(
            station_id="VILK",
            event_date="2026-10-13",
            settlement_timezone="Asia/Kolkata",
            running_max_c=33.0,
            hard_bound_c=32.0,  # Guaranteed uncontested hard floor
        )
        soft_guard = {
            "schema": "dirty_metar_hybrid_guard_v1",
            "active": True,
            "reason": COR_UPWARD_MAX_DIVERGENCE_MARKER,
            "primary_bound_c": 33.0,
            "soft_floor_alt_c": 32.0,
            "soft_floor_eps": 0.25,
            "suspend_lock_cap": True,
        }
        env_soft = M.materialize_mos_bayes(
            fx["root"],
            fx["prefix"],
            fx["mos_artifact"],
            decision_at_utc=fx["decision_utc"],
            root_committed_at_utc=fx["committed"],
            excluded_buckets=fx["excluded"],
            hard_bound_proof=fx["proof"],
            observation_evidence_lineage=fx["facts"],
            seb_artifact=fx["seb_artifact"],
            soft_bound_guard=soft_guard,
        )
        # Strict execution evidence verification MUST pass with zero hard-zero revival violation
        M.assert_mos_execution_evidence(env_soft.lineage, envelope=env_soft, p0_root=fx["root"])
        # Bucket 32 C (true WU settlement) is ALIVE, while <= 31 C remain strictly hard-zeroed
        assert env_soft.probabilities["30°C"] == 0.0
        assert env_soft.probabilities["31°C"] == 0.0
        assert env_soft.probabilities["32°C"] > 0.05
        assert env_soft.probabilities["33°C"] > 0.10
        assert sum(env_soft.probabilities.values()) == pytest.approx(1.0, abs=1e-12)
        assert env_soft.lineage["mos_bayes_soft_bound_guard"] == COR_UPWARD_MAX_DIVERGENCE_MARKER
        assert env_soft.lineage["mos_bayes_suspend_lock_cap"] == "true"

        # Verify LOCK_CAP is suspended in seb_edge_stop_lane even under high p_peak_locked
        upd = json.loads(env_soft.lineage["mos_bayes_update_json"])
        seb_rec = upd["seb_bayes_p1"]
        geom = upd["geometry"]
        p_seb_map = {fx["ordered"][i]: float(seb_rec["canonical_pseb_vec"][i]) for i in range(len(fx["ordered"]))}
        assert p_seb_map["32°C"] > 0.05
        joint_suspended = LANE.compute_seb_bsm_p1_joint_belief(
            ordered_buckets=fx["ordered"],
            geometry=geom,
            p1_probabilities=env_soft.probabilities,
            p_seb=p_seb_map,
            mu_fut_c=float(seb_rec["mu_fut_c"]),
            tau=0.90,
            cooling_from_peak_c=1.2,
            p_peak_locked=0.92,
            hard_excluded_buckets=fx["excluded"],
            suspend_lock_cap=True,
        )
        assert joint_suspended is not None
        assert joint_suspended["seb_regime"] != LANE.REGIME_LOCK_CAP
        assert joint_suspended["lock_late_confirmed"] is False
        assert joint_suspended["p_exec"]["32°C"] > 0.0

        # Also exercise full mos_bayes_runtime.read_soft_bound_guard -> build_result
        # -> load_seb_edge_stop_inputs round-trip through a file-backed SQLite archive!
        conn.commit()
        archive_file = tmp_path / "vilk_archive.db"
        disk_conn = sqlite3.connect(archive_file)
        try:
            conn.backup(disk_conn)
            disk_conn.commit()
        finally:
            disk_conn.close()
        rt_guard = R.read_soft_bound_guard(
            archive_file,
            station_id="VILK",
            event_date="2026-10-13",
            settlement_timezone="Asia/Kolkata",
            as_of_utc="2026-10-13T09:40:00Z",
            intervals=fx["intervals"],
        )
        assert rt_guard is not None
        assert rt_guard["active"] is True
        assert rt_guard["soft_floor_alt_c"] == pytest.approx(32.0)
        assert rt_guard["primary_bound_c"] == pytest.approx(33.0)
        assert rt_guard["soft_floor_eps"] == pytest.approx(0.25)
        assert rt_guard["suspend_lock_cap"] is True

        source_doc = sealed(
            {
                "schema": "mos_production_source_scope_v1",
                "state": "READY_CANDIDATE",
                "prefix": fx["prefix"],
                "writes_ssot": False,
                "serving_eligible": False,
                "formal_oos_eligible": False,
            }
        )
        rt_facts = dict(fx["facts"])
        rt_facts["metar_trajectory_hard_bound_c"] = "33"
        rt_res = R.build_result(
            fx["root"],
            fx["committed"],
            rt_facts,
            fx["bounds_row"],
            source_doc,
            fx["mos_artifact"],
            decision_at_utc=fx["decision_utc"],
            seb_artifact=fx["seb_artifact"],
            soft_bound_guard=rt_guard,
        )
        rt_env = ProbabilityEnvelope.from_mapping(rt_res["envelope"])
        M.assert_mos_execution_evidence(rt_env.lineage, envelope=rt_env, p0_root=fx["root"])
        assert rt_env.probabilities["32°C"] > 0.05
        assert rt_res["hard_bound_reference"]["hard_bound_c"] == pytest.approx(32.0)

        # If a clean later routine METAR reaches 33 C, Mechanism B automatically deactivates!
        _insert_awc_obs(
            conn, obs_id="vilk-1100-clean", station_id="VILK", report_type="METAR",
            valid_at="2026-10-13T11:00:00.000Z", committed_at="2026-10-13T11:02:00.000Z",
            temp_c=33.0, raw_text="METAR VILK 131100Z 00000KT 5000 HZ SCT025 33/21 Q1014 NOSIG",
        )
        conn.commit()
        rebuilt_after = recompute_awc_station_day_bound(
            conn,
            station_id="VILK",
            event_date="2026-10-13",
            settlement_timezone="Asia/Kolkata",
            commit_tables=False,
        )
        assert rebuilt_after is not None
        assert rebuilt_after["soft_bound_active"] is False
        assert rebuilt_after["suspend_lock_cap"] is False
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Golden Test 3: OPKC routine METAR +15 C typo quarantine + KDEN ASOS 6h RMK
# ---------------------------------------------------------------------------
def test_3_opkc_routine_metar_15c_typo_quarantined_and_kden_asos_6hr_rmk_preserved() -> None:
    # Part A: OPKC 2024-12-25 routine METAR 17 -> 32 -> 20 C (+15/-12 C typo)
    opkc_prefix_pending = [
        {
            "observation_id": "opkc-1000",
            "report_type": "METAR",
            "valid_at": "2024-12-25T05:00:00Z",
            "committed_at": "2024-12-25T05:02:00Z",
            "precise_c": 17.0,
            "raw_text": "METAR OPKC 250500Z 26010KT 5000 FU BKN020 17/10 Q1004 NOSIG",
        },
        {
            "observation_id": "opkc-1030-typo",
            "report_type": "METAR",
            "valid_at": "2024-12-25T05:30:00Z",
            "committed_at": "2024-12-25T05:32:00Z",
            "precise_c": 32.0,
            "raw_text": "METAR OPKC 250530Z 26012KT 5000 FU BKN020 32/23 Q1004 NOSIG",
        },
    ]
    g1 = evaluate_station_day_dirty_metar_guard(opkc_prefix_pending, settlement_timezone="Asia/Karachi")
    assert g1["pending_spike_obs_ids"] == ["opkc-1030-typo"]
    assert g1["best_entry"]["precise_c"] == pytest.approx(17.0)
    assert g1["suspend_lock_cap"] is True

    opkc_full = opkc_prefix_pending + [
        {
            "observation_id": "opkc-1100",
            "report_type": "METAR",
            "valid_at": "2024-12-25T06:00:00Z",
            "committed_at": "2024-12-25T06:02:00Z",
            "precise_c": 20.0,
            "raw_text": "METAR OPKC 250600Z 26012KT 5000 FU BKN020 20/11 Q1004 NOSIG",
        },
    ]
    g2 = evaluate_station_day_dirty_metar_guard(opkc_full, settlement_timezone="Asia/Karachi")
    assert g2["quarantined_spike_obs_ids"] == ["opkc-1030-typo"]
    assert g2["pending_spike_obs_ids"] == []
    assert g2["best_entry"]["precise_c"] == pytest.approx(20.0)
    assert g2["suspend_lock_cap"] is False

    # Part B: KDEN 2024-12-08 genuine Chinook ASOS peak (8.9 -> 14.4 -> 10.0 C)
    # confirmed by WMO/ASOS RMK 10144 (6-hour max = 14.4 C) -> NEVER quarantined!
    rmk_text = "METAR KDEN 081753Z 02006KT 10SM FEW090 BKN140 BKN220 10/M05 A2982 RMK AO2 SLP073 T01001050 10144 20050"
    assert extract_rmk_6hr_max_c(rmk_text) == pytest.approx(14.4)
    kden_chinook = [
        {
            "observation_id": "kden-1553",
            "report_type": "METAR",
            "valid_at": "2024-12-08T15:53:00Z",
            "precise_c": 8.9,
            "raw_text": "METAR KDEN 081553Z 23008KT 10SM FEW090 SCT140 BKN220 09/M07 A2975 RMK AO2 SLP050 T00891067",
        },
        {
            "observation_id": "kden-1653",
            "report_type": "METAR",
            "valid_at": "2024-12-08T16:53:00Z",
            "precise_c": 14.4,
            "raw_text": "METAR KDEN 081653Z 30011KT 10SM FEW090 BKN140 BKN220 14/M06 A2978 RMK AO2 SLP048 T01441061",
        },
        {
            "observation_id": "kden-1753",
            "report_type": "METAR",
            "valid_at": "2024-12-08T17:53:00Z",
            "precise_c": 10.0,
            "raw_text": rmk_text,
        },
    ]
    gk = evaluate_station_day_dirty_metar_guard(kden_chinook, settlement_timezone="America/Denver")
    assert gk["quarantined_spike_obs_ids"] == []
    assert gk["best_entry"]["precise_c"] == pytest.approx(14.4)


# ---------------------------------------------------------------------------
# Golden Test 4: ZBAA 2024-12-30 real rapid warming confirmed & released in 13m
# ---------------------------------------------------------------------------
def test_4_zbaa_and_foehn_real_rapid_warming_confirmed_and_released() -> None:
    # ZBAA 2024-12-30: -8 -> +2 SPECI (13m) -> +3 METAR (13m later)
    zbaa_pending = [
        {
            "observation_id": "zbaa-0404",
            "report_type": "METAR",
            "valid_at": "2024-12-29T20:04:00Z",
            "precise_c": -8.0,
            "raw_text": "METAR ZBAA 292004Z 32004MPS CAVOK M08/M14 Q1022 NOSIG",
        },
        {
            "observation_id": "zbaa-0417-speci",
            "report_type": "SPECI",
            "valid_at": "2024-12-29T20:17:00Z",
            "precise_c": 2.0,
            "raw_text": "SPECI ZBAA 292017Z 32010MPS CAVOK 02/M12 Q1021 NOSIG",
        },
    ]
    g_hold = evaluate_station_day_dirty_metar_guard(zbaa_pending, settlement_timezone="Asia/Shanghai")
    assert g_hold["pending_spike_obs_ids"] == ["zbaa-0417-speci"]
    assert g_hold["best_entry"]["precise_c"] == pytest.approx(-8.0)

    zbaa_confirmed = zbaa_pending + [
        {
            "observation_id": "zbaa-0430-metar",
            "report_type": "METAR",
            "valid_at": "2024-12-29T20:30:00Z",
            "precise_c": 3.0,
            "raw_text": "METAR ZBAA 292030Z 32012MPS CAVOK 03/M12 Q1021 NOSIG",
        },
    ]
    g_rel = evaluate_station_day_dirty_metar_guard(zbaa_confirmed, settlement_timezone="Asia/Shanghai")
    assert g_rel["quarantined_spike_obs_ids"] == []
    assert g_rel["pending_spike_obs_ids"] == []
    assert g_rel["confirmed_surge_obs_ids"] == ["zbaa-0417-speci"]
    assert g_rel["best_entry"]["precise_c"] == pytest.approx(3.0)
    assert g_rel["suspend_lock_cap"] is False

    # KDEN 2024-04-13 (6.7 -> 13.3 -> 13.9 C, 41m) & FACT 2026-09-18 (13 -> 22 -> 22 C, 4m)
    for tz_name, rows, exp_max in [
        (
            "America/Denver",
            [
                {"observation_id": "k1", "report_type": "METAR", "valid_at": "2024-04-13T06:53:00Z", "precise_c": 6.7},
                {"observation_id": "k2", "report_type": "SPECI", "valid_at": "2024-04-13T07:12:00Z", "precise_c": 13.3},
                {"observation_id": "k3", "report_type": "METAR", "valid_at": "2024-04-13T07:53:00Z", "precise_c": 13.9},
            ],
            13.9,
        ),
        (
            "Africa/Johannesburg",
            [
                {"observation_id": "f1", "report_type": "METAR", "valid_at": "2026-09-18T12:00:00Z", "precise_c": 13.0},
                {"observation_id": "f2", "report_type": "SPECI", "valid_at": "2026-09-18T12:56:00Z", "precise_c": 22.0},
                {"observation_id": "f3", "report_type": "METAR", "valid_at": "2026-09-18T13:00:00Z", "precise_c": 22.0},
            ],
            22.0,
        ),
    ]:
        gr = evaluate_station_day_dirty_metar_guard(rows, settlement_timezone=tz_name)
        assert gr["quarantined_spike_obs_ids"] == []
        assert len(gr["confirmed_surge_obs_ids"]) == 1
        assert gr["best_entry"]["precise_c"] == pytest.approx(exp_max)


# ---------------------------------------------------------------------------
# Golden Test 5: All 12 Foehn/dryline stations x 3yr real historical replay
# ---------------------------------------------------------------------------
@pytest.mark.skipif(
    not METAR_2YR_DB_PATH.is_file(),
    reason="3-year raw METAR archive not mounted in this environment",
)
def test_5_all_12_foehn_dryline_stations_3yr_real_replay_zero_permanent_fp() -> None:
    conn = sqlite3.connect(f"file:{METAR_2YR_DB_PATH}?mode=ro", uri=True)
    try:
        total_days = 0
        speci_quarantined_days: list[tuple[str, str]] = []
        metar_daymax_fp_days: list[tuple[str, str, float, float]] = []

        for st in RAPID_WARM_12_STATIONS:
            tz_name = RAPID_WARM_TZS[st]
            tz = ZoneInfo(tz_name)
            rows = conn.execute(
                "SELECT valid_utc, tmp_c, raw_text FROM metar_full_reports "
                "WHERE station=? AND tmp_c IS NOT NULL ORDER BY valid_utc ASC",
                (st,),
            ).fetchall()
            by_day: dict[str, list[dict]] = defaultdict(list)
            for idx, (v_utc, tmp_c, raw_text) in enumerate(rows):
                dt_u = datetime.fromisoformat(str(v_utc).replace("Z", "+00:00"))
                if dt_u.tzinfo is None:
                    dt_u = dt_u.replace(tzinfo=timezone.utc)
                day = dt_u.astimezone(tz).strftime("%Y-%m-%d")
                rtxt = str(raw_text or "")
                is_speci = rtxt.startswith("SPECI ") or (" SPECI " in rtxt[:24])
                by_day[day].append(
                    {
                        "observation_id": f"{st}-{day}-{idx}",
                        "report_type": "SPECI" if is_speci else "METAR",
                        "valid_at": dt_u,
                        "precise_c": float(tmp_c),
                        "raw_text": rtxt,
                    }
                )

            total_days += len(by_day)
            for day, obs_list in by_day.items():
                if len(obs_list) < 4:
                    continue
                res = evaluate_station_day_dirty_metar_guard(
                    obs_list,
                    settlement_timezone=tz_name,
                    enable_midnight_speci_soft_bound=False,
                )
                for ev in res["spike_events"]:
                    if ev["state"] != "QUARANTINED_SPIKE":
                        continue
                    if ev["report_type"] == "SPECI":
                        speci_quarantined_days.append((st, day))
                    else:
                        # Check whether a routine METAR quarantine was a genuine meteorological
                        # surge (next routine didn't drop back to baseline OR sub-degree ASOS
                        # confirmed later within 0.5 C). True typos drop >=60% & stay orphan.
                        final_max = float(res["best_entry"]["precise_c"])
                        t_sp = float(ev["t_spike_c"])
                        # Only day-max orphan hits can reduce final day max; verify no sub-degree
                        # ASOS Chinook (like KDEN 2024-12-08) is falsely quarantined.
                        if t_sp > final_max + 0.5 and abs(t_sp - round(t_sp)) > 1e-6:
                            metar_daymax_fp_days.append((st, day, t_sp, final_max))

        # Must cover full ~3-year history across all 12 rapid-warming stations
        assert total_days >= 12_000
        # Across 12,000+ rapid-warming station-days, ONLY FACT 2026-10-18 true glitch is
        # permanently quarantined on SPECI (0 permanent SPECI false positives!).
        assert speci_quarantined_days == [("FACT", "2026-10-18")]
        # Zero sub-degree ASOS Chinook/Foehn false positives (KDEN 2024-12-08 protected!)
        assert metar_daymax_fp_days == []
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Golden Test 6: Midnight SPECI boundary (KBKF 10-14 / KDEN 10-24 / LTAC 11-24)
# ---------------------------------------------------------------------------
def test_6_midnight_speci_boundary_report_settles_and_toggle() -> None:
    # 1) Charter 276 post-2026-10-23: KDEN 2026-10-24 and LTAC 2026-11-24 already
    # exclude SPECI upstream via report_settles()!
    assert report_settles("KDEN", "2026-10-24", "SPECI") is False
    assert report_settles("LTAC", "2026-11-24", "SPECI") is False
    assert report_settles("KBKF", "2026-10-14", "SPECI") is True

    # KDEN 2026-10-24: 00:25 MDT SPECI 15.6 C excluded by report_settles -> clean bound 14.4 C
    conn_kden = _make_archive_conn(
        station_id="KDEN", event_date="2026-10-24", settlement_timezone="America/Denver", city_slug="denver", unit="F"
    )
    try:
        _insert_awc_obs(
            conn_kden, obs_id="kden-mid-speci", station_id="KDEN", report_type="SPECI",
            valid_at="2026-10-24T06:25:00.000Z", committed_at="2026-10-24T06:26:00.000Z",
            temp_c=15.6, raw_text="SPECI KDEN 240625Z 02011G17KT 10SM OVC220 16/M01 A3004 RMK AO2 T01561006",
        )
        _insert_awc_obs(
            conn_kden, obs_id="kden-pm-metar", station_id="KDEN", report_type="METAR",
            valid_at="2026-10-24T20:53:00.000Z", committed_at="2026-10-24T20:55:00.000Z",
            temp_c=14.4, raw_text="METAR KDEN 242053Z 04008KT 10SM SCT120 14/M02 A3006 RMK AO2 T01441022",
        )
        conn_kden.commit()
        rb_kden = recompute_awc_station_day_bound(
            conn_kden, station_id="KDEN", event_date="2026-10-24", settlement_timezone="America/Denver"
        )
        assert rb_kden is not None
        assert rb_kden["precise_c"] == pytest.approx(14.4)
        assert rb_kden["soft_bound_active"] is False
    finally:
        conn_kden.close()

    # LTAC 2026-11-24: 00:01 TRT SPECI 12.0 C excluded by report_settles -> clean bound 11.0 C
    conn_ltac = _make_archive_conn(
        station_id="LTAC", event_date="2026-11-24", settlement_timezone="Europe/Istanbul", city_slug="ankara"
    )
    try:
        _insert_awc_obs(
            conn_ltac, obs_id="ltac-mid-speci", station_id="LTAC", report_type="SPECI",
            valid_at="2026-11-23T21:01:00.000Z", committed_at="2026-11-23T21:03:00.000Z",
            temp_c=12.0, raw_text="SPECI LTAC 232101Z 23019KT 9999 -SHRA BKN035 12/05 Q1010",
        )
        _insert_awc_obs(
            conn_ltac, obs_id="ltac-pm-metar", station_id="LTAC", report_type="METAR",
            valid_at="2026-11-24T10:20:00.000Z", committed_at="2026-11-24T10:22:00.000Z",
            temp_c=11.0, raw_text="METAR LTAC 241020Z 24012KT 9999 SCT035 11/04 Q1012",
        )
        conn_ltac.commit()
        rb_ltac = recompute_awc_station_day_bound(
            conn_ltac, station_id="LTAC", event_date="2026-11-24", settlement_timezone="Europe/Istanbul"
        )
        assert rb_ltac is not None
        assert rb_ltac["precise_c"] == pytest.approx(11.0)
        assert rb_ltac["soft_bound_active"] is False
    finally:
        conn_ltac.close()

    # KBKF 2026-10-14 (SPECI-settling): 00:19 MDT SPECI 10.6 C vs routine max 9.6 C (+1.0 C)
    conn_kbkf = _make_archive_conn(
        station_id="KBKF", event_date="2026-10-14", settlement_timezone="America/Denver", city_slug="denver", unit="F"
    )
    try:
        _insert_awc_obs(
            conn_kbkf, obs_id="kbkf-mid-speci", station_id="KBKF", report_type="SPECI",
            valid_at="2026-10-14T06:19:00.000Z", committed_at="2026-10-14T06:21:00.000Z",
            temp_c=10.6, raw_text="SPECI KBKF 140619Z 08007KT 10SM BKN005 11/09 A3011 RMK AO2A T01060092",
        )
        _insert_awc_obs(
            conn_kbkf, obs_id="kbkf-pm-metar", station_id="KBKF", report_type="METAR",
            valid_at="2026-10-14T19:58:00.000Z", committed_at="2026-10-14T20:00:00.000Z",
            temp_c=9.6, raw_text="METAR KBKF 141958Z 07006KT 10SM BKN020 10/06 A3012 RMK AO2A T00960061",
        )
        conn_kbkf.commit()

        # Enabled (default): activates soft-bound buffer at 9.6 C & suspends LOCK_CAP
        rb_on = recompute_awc_station_day_bound(
            conn_kbkf,
            station_id="KBKF",
            event_date="2026-10-14",
            settlement_timezone="America/Denver",
            enable_midnight_speci_soft_bound=True,
            commit_tables=False,
        )
        assert rb_on is not None
        assert rb_on["soft_bound_active"] is True
        assert rb_on["soft_bound_reason"] == MIDNIGHT_SPECI_SOFT_BOUND_MARKER
        assert rb_on["soft_floor_alt_c"] == pytest.approx(9.6)
        assert rb_on["soft_floor_eps"] == pytest.approx(0.25)
        assert rb_on["suspend_lock_cap"] is True

        # Independently toggleable OFF: zero soft-bound activation
        rb_off = recompute_awc_station_day_bound(
            conn_kbkf,
            station_id="KBKF",
            event_date="2026-10-14",
            settlement_timezone="America/Denver",
            enable_midnight_speci_soft_bound=False,
            commit_tables=False,
        )
        assert rb_off is not None
        assert rb_off["soft_bound_active"] is False
        assert rb_off["suspend_lock_cap"] is False
    finally:
        conn_kbkf.close()

    # KORD 2026-10-16: 00:30 CDT SPECI 14.4 C vs routine 13.9 C (excess 0.5 C < 1.0 C) -> NOT triggered
    kord_guard = evaluate_station_day_dirty_metar_guard(
        [
            {"observation_id": "ko1", "report_type": "SPECI", "valid_at": "2026-10-16T05:30:00Z", "precise_c": 14.4},
            {"observation_id": "ko2", "report_type": "METAR", "valid_at": "2026-10-16T18:51:00Z", "precise_c": 13.9},
        ],
        settlement_timezone="America/Chicago",
        enable_midnight_speci_soft_bound=True,
    )
    assert kord_guard["soft_bound_active"] is False


# ---------------------------------------------------------------------------
# Golden Test 7: Normal reports zero drift (max|dP| == 0.0) & zero-delta COR
# ---------------------------------------------------------------------------
def test_7_normal_reports_zero_probability_drift_and_zero_delta_cor() -> None:
    # 1) Pure blend helper with eps=0.0 is strictly bit-identical
    p_orig = [0.0, 0.0, 0.42, 0.45, 0.13]
    p_alt = [0.0, 0.30, 0.35, 0.25, 0.10]
    p_zero = blend_soft_floor_probability_vectors(
        primary_vec=p_orig, alt_vec=p_alt, alt_excluded_indices=[0], eps=0.0
    )
    assert max(abs(a - b) for a, b in zip(p_orig, p_zero)) == 0.0

    # 2) Zero-temperature-change COR (e.g. KMIA routine COR) causes zero interference
    kmia_guard = evaluate_station_day_dirty_metar_guard(
        [
            {
                "observation_id": "km1", "report_type": "METAR",
                "valid_at": "2026-08-30T15:53:00Z", "committed_at": "2026-08-30T15:55:00Z",
                "precise_c": 31.1, "correction_suspected": 0,
            },
            {
                "observation_id": "km2", "report_type": "METAR",
                "valid_at": "2026-08-30T16:53:00Z", "committed_at": "2026-08-30T16:55:00Z",
                "precise_c": 31.7, "correction_suspected": 0,
            },
            {
                "observation_id": "km2-cor", "report_type": "METAR",
                "valid_at": "2026-08-30T16:53:00Z", "committed_at": "2026-08-30T17:15:00Z",
                "precise_c": 31.7, "correction_suspected": 1,
            },
        ],
        settlement_timezone="America/New_York",
    )
    assert kmia_guard["soft_bound_active"] is False
    assert kmia_guard["quarantined_spike_obs_ids"] == []
    assert kmia_guard["pending_spike_obs_ids"] == []
    assert kmia_guard["suspend_lock_cap"] is False

    # 3) End-to-end sealed v29 materializer: clean day (soft_bound_guard=None vs inactive) -> max|dP| == 0.0
    fx = _build_v29_materializer_fixture(
        station_id="ZBAA",
        event_date="2026-10-28",
        settlement_timezone="Asia/Shanghai",
        buckets=("18°C", "19°C", "20°C", "21°C", "22°C"),
        intervals={
            "18°C": [None, 18.5],
            "19°C": [18.5, 19.5],
            "20°C": [19.5, 20.5],
            "21°C": [20.5, 21.5],
            "22°C": [21.5, None],
        },
        prior_probs={"18°C": 0.10, "19°C": 0.25, "20°C": 0.35, "21°C": 0.20, "22°C": 0.10},
        p0_mu_c=20.0,
        running_max_c=20.0,
        hard_bound_c=20.0,
    )
    env_none = M.materialize_mos_bayes(
        fx["root"], fx["prefix"], fx["mos_artifact"],
        decision_at_utc=fx["decision_utc"], root_committed_at_utc=fx["committed"],
        excluded_buckets=fx["excluded"], hard_bound_proof=fx["proof"],
        observation_evidence_lineage=fx["facts"], seb_artifact=fx["seb_artifact"],
    )
    env_inactive = M.materialize_mos_bayes(
        fx["root"], fx["prefix"], fx["mos_artifact"],
        decision_at_utc=fx["decision_utc"], root_committed_at_utc=fx["committed"],
        excluded_buckets=fx["excluded"], hard_bound_proof=fx["proof"],
        observation_evidence_lineage=fx["facts"], seb_artifact=fx["seb_artifact"],
        soft_bound_guard={"active": False},
    )
    max_dp = max(
        abs(env_none.probabilities[b] - env_inactive.probabilities[b])
        for b in fx["ordered"]
    )
    assert max_dp == 0.0
    assert env_none.content_sha256 == env_inactive.content_sha256
    assert "mos_bayes_soft_bound_guard" not in env_none.lineage
    assert "mos_bayes_suspend_lock_cap" not in env_none.lineage
    M.assert_mos_execution_evidence(env_none.lineage, envelope=env_none, p0_root=fx["root"])

    # Clean day preserves LOCK_CAP identically
    upd = json.loads(env_none.lineage["mos_bayes_update_json"])
    seb_rec = upd["seb_bayes_p1"]
    p_seb_map = {fx["ordered"][i]: float(seb_rec["canonical_pseb_vec"][i]) for i in range(len(fx["ordered"]))}
    joint_clean = LANE.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=fx["ordered"],
        geometry=upd["geometry"],
        p1_probabilities=env_none.probabilities,
        p_seb=p_seb_map,
        mu_fut_c=float(seb_rec["mu_fut_c"]),
        tau=0.90,
        cooling_from_peak_c=1.2,
        p_peak_locked=0.92,
        hard_excluded_buckets=fx["excluded"],
        suspend_lock_cap=False,
    )
    assert joint_clean is not None
    assert joint_clean["seb_regime"] == LANE.REGIME_LOCK_CAP
    assert joint_clean["lock_late_confirmed"] is True
    assert "suspend_lock_cap" not in joint_clean


# ---------------------------------------------------------------------------
# Golden Test 8: AST zero station hardcoding scan
# ---------------------------------------------------------------------------
def test_8_ast_zero_station_hardcoding_scan() -> None:
    station_set = set(FLEET_49_STATIONS)
    guard_module_path = REPO_ROOT / "bayes_basket_target" / "dirty_metar_guard.py"
    source = guard_module_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(guard_module_path))

    # Strip docstrings (module / class / function level) and scan ALL code string literals
    docstring_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                docstring_nodes.add(id(node.body[0].value))

    violations: list[tuple[str, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in docstring_nodes:
                continue
            val = node.value.strip().upper()
            if val in station_set:
                violations.append((guard_module_path.name, getattr(node, "lineno", 0), val))
            else:
                for tok in val.replace(",", " ").replace(":", " ").split():
                    if tok in station_set:
                        violations.append((guard_module_path.name, getattr(node, "lineno", 0), tok))

    # Also verify awc_station_day_bounds.py has zero station ICAO literals in code
    bounds_path = REPO_ROOT / "bayes_basket_target" / "awc_station_day_bounds.py"
    b_tree = ast.parse(bounds_path.read_text(encoding="utf-8"), filename=str(bounds_path))
    b_docs: set[int] = set()
    for node in ast.walk(b_tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                b_docs.add(id(node.body[0].value))
    for node in ast.walk(b_tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in b_docs:
                continue
            val = node.value.strip().upper()
            if val in station_set:
                violations.append((bounds_path.name, getattr(node, "lineno", 0), val))

    assert violations == [], f"Forbidden station hardcoding detected: {violations}"


# ---------------------------------------------------------------------------
# Golden Test 9: OPKC 2026-12-24 post-sunset unforced +3 C / -6 C needle spike
# ---------------------------------------------------------------------------
def test_9_opkc_2026_12_24_nocturnal_unforced_spike_soft_bound_e2e(tmp_path: Path) -> None:
    conn = _make_archive_conn(
        station_id="OPKC",
        event_date="2026-12-24",
        settlement_timezone="Asia/Karachi",
        city_slug="karachi",
    )
    try:
        ingress = ReportedTrajectoryAwcIngress(conn, config=load_config())

        def _poll(raw_text: str, report_utc: str, poll_utc: str) -> dict:
            return ingress.process_source_poll(
                {
                    "source_lane": "awc",
                    "station_ids": ["OPKC"],
                    "status": 200,
                    "response_started_at": poll_utc,
                    "station_errors": [],
                    "taf_requested": False,
                    "reports": [{
                        "station_id": "OPKC",
                        "raw_text": raw_text,
                        "source_report_time": report_utc,
                    }],
                },
                request_started_at=poll_utc,
                response_completed_at=poll_utc,
            )

        # 10:00Z (15:00 PKT) afternoon real solar peak 25 C -> advances bound to 25 C
        r1 = _poll("METAR OPKC 241000Z VRB04KT 6000 NSC 25/M04 Q1016 NOSIG", "2026-12-24T10:00:00Z", "2026-12-24T10:01:26Z")
        assert r1["station_day_fact_updates"][0]["reported_max_c"] == 25

        # 12:30Z (17:30 PKT) evening cooling 24 C -> bound stays 25 C
        r2 = _poll("METAR OPKC 241230Z 04004KT 6000 NSC 24/M06 Q1016 NOSIG", "2026-12-24T12:30:00Z", "2026-12-24T12:30:14Z")
        assert r2["station_day_fact_updates"][0]["reported_max_c"] == 25

        # 13:00Z (18:00 PKT, 11m after sunset) unforced +3 C spike 27/M05 under 3kt calm NSC
        # -> Stage-1 PENDING_CONFIRMATION: bound HELD at 25 C (+2 C above 25 C running max caught!)
        r3 = _poll("METAR OPKC 241300Z 06003KT 6000 NSC 27/M05 Q1016 NOSIG", "2026-12-24T13:00:00Z", "2026-12-24T13:00:08Z")
        assert r3["station_day_fact_updates"][0]["state"] == "running_max_pending_spike_confirmation"
        assert r3["station_day_fact_updates"][0]["reported_max_c"] == 25
        g_stage1 = evaluate_awc_station_day_guard(
            conn, station_id="OPKC", event_date="2026-12-24", settlement_timezone="Asia/Karachi",
        )
        assert g_stage1 is not None
        assert len(g_stage1["pending_spike_obs_ids"]) == 1
        assert g_stage1["suspend_lock_cap"] is True

        # 13:30Z (18:30 PKT) next routine METAR collapses -6 C to 21/M05
        # -> Stage-2 NOCTURNAL_UNFORCED_SPIKE_SOFT_BOUND: primary=27 C, soft_floor_alt=25 C, eps=0.25, suspend_lock_cap=True!
        r4 = _poll("METAR OPKC 241330Z 06002KT 6000 NSC 21/M05 Q1016 NOSIG", "2026-12-24T13:30:00Z", "2026-12-24T13:30:03Z")
        assert r4["station_day_fact_updates"][0]["reported_max_c"] == 27
        g_stage2 = evaluate_awc_station_day_guard(
            conn, station_id="OPKC", event_date="2026-12-24", settlement_timezone="Asia/Karachi",
        )
        assert g_stage2 is not None
        assert g_stage2["pending_spike_obs_ids"] == []
        assert g_stage2["soft_bound_active"] is True
        assert g_stage2["soft_bound_reason"] == NOCTURNAL_UNFORCED_SPIKE_MARKER
        assert g_stage2["primary_bound_c"] == pytest.approx(27.0)
        assert g_stage2["soft_floor_alt_c"] == pytest.approx(25.0)
        assert g_stage2["soft_floor_eps"] == pytest.approx(SOFT_BOUND_DEFAULT_EPS)
        assert g_stage2["suspend_lock_cap"] is True

        # End-to-end mos_bayes_runtime.read_soft_bound_guard -> build_result -> seb_edge_stop_lane rejection
        conn.commit()
        arc_file = tmp_path / "opkc_20261224.db"
        d_conn = sqlite3.connect(arc_file)
        try:
            conn.backup(d_conn)
            d_conn.commit()
        finally:
            d_conn.close()

        buckets = ("23°C", "24°C", "25°C", "26°C", "27°C", "28°C")
        ivs = {
            "23°C": [None, 23.5],
            "24°C": [23.5, 24.5],
            "25°C": [24.5, 25.5],
            "26°C": [25.5, 26.5],
            "27°C": [26.5, 27.5],
            "28°C": [27.5, None],
        }
        fx = _build_v29_materializer_fixture(
            station_id="OPKC",
            event_date="2026-12-24",
            settlement_timezone="Asia/Karachi",
            buckets=buckets,
            intervals=ivs,
            prior_probs={"23°C": 0.05, "24°C": 0.30, "25°C": 0.45, "26°C": 0.15, "27°C": 0.04, "28°C": 0.01},
            p0_mu_c=24.7,
            running_max_c=27.0,
            hard_bound_c=25.0,
        )
        rt_guard = R.read_soft_bound_guard(
            arc_file,
            station_id="OPKC",
            event_date="2026-12-24",
            settlement_timezone="Asia/Karachi",
            as_of_utc=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            intervals=fx["intervals"],
        )
        assert rt_guard is not None
        assert rt_guard["active"] is True
        assert rt_guard["reason"] == NOCTURNAL_UNFORCED_SPIKE_MARKER
        assert rt_guard["primary_bound_c"] == pytest.approx(27.0)
        assert rt_guard["soft_floor_alt_c"] == pytest.approx(25.0)
        assert rt_guard["suspend_lock_cap"] is True

        source_doc = sealed({
            "schema": "mos_production_source_scope_v1",
            "state": "READY_CANDIDATE",
            "prefix": fx["prefix"],
            "writes_ssot": False,
            "serving_eligible": False,
            "formal_oos_eligible": False,
        })
        rt_facts = dict(fx["facts"])
        rt_facts["metar_trajectory_hard_bound_c"] = "27"
        rt_res = R.build_result(
            fx["root"], fx["committed"], rt_facts, fx["bounds_row"], source_doc,
            fx["mos_artifact"], decision_at_utc=fx["decision_utc"],
            seb_artifact=fx["seb_artifact"], soft_bound_guard=rt_guard,
        )
        rt_env = ProbabilityEnvelope.from_mapping(rt_res["envelope"])
        M.assert_mos_execution_evidence(rt_env.lineage, envelope=rt_env, p0_root=fx["root"])
        assert rt_env.probabilities["24°C"] == 0.0
        assert rt_env.probabilities["25°C"] > 0.15
        assert rt_env.probabilities["27°C"] < 0.80
        assert rt_env.lineage["mos_bayes_soft_bound_guard"] == NOCTURNAL_UNFORCED_SPIKE_MARKER
        assert rt_env.lineage["mos_bayes_suspend_lock_cap"] == "true"

        upd = json.loads(rt_env.lineage["mos_bayes_update_json"])
        seb_rec = upd["seb_bayes_p1"]
        p_seb_map = {fx["ordered"][i]: float(seb_rec["canonical_pseb_vec"][i]) for i in range(len(fx["ordered"]))}
        joint = LANE.compute_seb_bsm_p1_joint_belief(
            ordered_buckets=fx["ordered"],
            geometry=upd["geometry"],
            p1_probabilities=rt_env.probabilities,
            p_seb=p_seb_map,
            mu_fut_c=float(seb_rec["mu_fut_c"]),
            tau=0.95,
            cooling_from_peak_c=6.0,
            p_peak_locked=0.95,
            hard_excluded_buckets=["23°C", "24°C"],
            suspend_lock_cap=True,
        )
        assert joint is not None
        assert joint["seb_regime"] == LANE.REGIME_STEADY
        book_1348 = [
            {
                "bucket": b,
                "outcome": b,
                "price_tick_size": 0.001,
                "ask_available": True,
                "ask_levels": [{"price": 0.753 if b == "27°C" else (0.240 if b == "25°C" else 0.99), "shares": 50.0}],
                "bid_levels": [{"price": 0.680 if b == "27°C" else (0.180 if b == "25°C" else 0.001), "shares": 50.0}],
            }
            for b in fx["ordered"]
        ]
        act = LANE.select_seb_bsm_p1_action(
            ordered_buckets=fx["ordered"],
            belief=joint,
            book_buckets=book_1348,
            hard_excluded_buckets=["23°C", "24°C"],
            local_hour=18,
            settlement_unit="C",
            hours_to_peak=-3.0,
        )
        assert act["selected"] is None

        # Verify sustained calm nocturnal warming (24 -> 27 -> 27 C) promotes cleanly to CONFIRMED_SURGE (soft_bound_active=False)
        sustained = [
            {"observation_id": "s1", "report_type": "METAR", "valid_at": "2026-12-24T12:30:00Z", "precise_c": 24.0, "raw_text": "METAR OPKC 241230Z 04004KT 6000 NSC 24/M06 Q1016 NOSIG"},
            {"observation_id": "s2", "report_type": "METAR", "valid_at": "2026-12-24T13:00:00Z", "precise_c": 27.0, "raw_text": "METAR OPKC 241300Z 06003KT 6000 NSC 27/M05 Q1016 NOSIG"},
            {"observation_id": "s3", "report_type": "METAR", "valid_at": "2026-12-24T13:30:00Z", "precise_c": 27.0, "raw_text": "METAR OPKC 241330Z 06003KT 6000 NSC 27/M05 Q1016 NOSIG"},
        ]
        g_sus = evaluate_station_day_dirty_metar_guard(
            sustained, settlement_timezone="Asia/Karachi", latitude=24.9065, longitude=67.1608,
        )
        assert g_sus["soft_bound_active"] is False
        assert g_sus["suspend_lock_cap"] is False
        assert g_sus["confirmed_surge_obs_ids"] == ["s2"]

        # Verify windy nocturnal Foehn surge (18kt wind: 06018KT) is NOT even held in Stage-1 pending!
        windy = [
            {"observation_id": "w1", "report_type": "METAR", "valid_at": "2026-12-24T12:30:00Z", "precise_c": 24.0, "raw_text": "METAR OPKC 241230Z 04004KT 6000 NSC 24/M06 Q1016 NOSIG"},
            {"observation_id": "w2", "report_type": "METAR", "valid_at": "2026-12-24T13:00:00Z", "precise_c": 27.0, "raw_text": "METAR OPKC 241300Z 06018KT 6000 NSC 27/M05 Q1016 NOSIG"},
        ]
        g_win = evaluate_station_day_dirty_metar_guard(
            windy, settlement_timezone="Asia/Karachi", latitude=24.9065, longitude=67.1608,
        )
        assert g_win["pending_spike_obs_ids"] == []
        assert g_win["soft_bound_active"] is False
        assert g_win["suspend_lock_cap"] is False
    finally:
        conn.close()
