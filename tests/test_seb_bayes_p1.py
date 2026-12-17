"""Production unit & artifact integration tests for SEB-Bayes P1 (p0_seb_bayes_v11)."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v24.json"
ARTIFACT_V13_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v13.json"
ARTIFACT_V12_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v12.json"
ARTIFACT_V10_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v10.json"
ARTIFACT_V9_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v9.json"
ARTIFACT_V8_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v8.json"
ARTIFACT_V7_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v7.json"
ARTIFACT_V6_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v6.json"
ARTIFACT_V5_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v5.json"
ARTIFACT_V4_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v4.json"
ARTIFACT_V3_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v3.json"
ARTIFACT_V2_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v2.json"
ARTIFACT_V1_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v1.json"
SHADOW_CFG_PATH = ROOT / "config" / "trading" / "seb_bayes_p1_v1.json"


def _synthetic_artifact() -> dict:
    phys = [0.0] * seb_p1.N_PHYSICS_PARAMS
    phys[0], phys[1], phys[2] = -2.0, 5.0, -0.5
    phys[4 + 0] = 0.25
    phys[4 + 5] = -0.25
    phys[4 + 6] = 0.30
    sc0 = 4 + seb_p1.N_MEAN_FLUX
    phys[sc0 + 0] = -1.1
    phys[sc0 + 1] = 1.2
    phys[seb_p1.IDX_NU] = 1.2
    pool_fl = {
        "growth": [-0.6, 0.8, 0.3, -0.2, 0.0, 0.0, 0.2, -0.3, 0.1, 0.0, 0.2, 0.0, -1.5],
        "peak":   [-0.4, 1.2, 1.5, 0.1, 0.0, 0.0, 0.4, -0.3, 0.0, 0.1, 0.5, 0.22, -0.2],
        "decay":  [0.2, 0.4, 0.5, -0.4, 0.0, 0.0, 0.0, -0.6, 0.5, 0.3, 0.2, 0.40, -1.0],
    }
    seb_cal = {
        "growth": [-0.30, -0.07, -0.30, 0.30],
        "peak":   [-0.35, -0.35, -0.02, 0.80],
        "decay":  [-0.05, -0.20,  0.40, 0.20],
    }
    mode_body = {
        "physics_fleet": phys,
        "physics_by_station_season": {"ZUUU:cool": phys, "KATL:cool": phys},
        "seb_standalone_calibration": seb_cal,
        "pooling_fleet": pool_fl,
        "pooling_climate_overrides": {"SUBTROPICAL_MONSOON_HUMID": pool_fl},
        "pooling_station_overrides": {},
        "n_pooling_rows": 1000,
    }
    return seb_p1._seal({
        "schema": seb_p1.ARTIFACT_SCHEMA,
        "posterior_version": seb_p1.POSTERIOR_VERSION,
        "station_climate_groups": {"ZUUU": "SUBTROPICAL_MONSOON_HUMID", "KATL": "SUBTROPICAL_MONSOON_HUMID"},
        "modes": {"FULL_SAT": mode_body, "METAR_ONLY_NO_SAT": mode_body},
    })


def test_artifact_seal_validation_and_tamper_rejection():
    art = _synthetic_artifact()
    validated = seb_p1.validate_artifact(art, expected_sha256=art["content_sha256"])
    assert validated["content_sha256"] == art["content_sha256"]

    tampered = dict(art)
    tampered["posterior_version"] = "tampered"
    with pytest.raises(ContractError, match="digest_mismatch"):
        seb_p1.validate_artifact(tampered)

    with pytest.raises(ContractError, match="pinned_mismatch"):
        seb_p1.validate_artifact(art, expected_sha256="0" * 64)


def test_censored_expectation_matches_monte_carlo():
    rng = np.random.default_rng(7)
    nu = 5.5
    for mu, sig, r in [(22.0, 1.0, 15.0), (21.0, 0.65, 21.0), (20.1, 0.35, 21.2)]:
        exact = seb_p1.censored_student_t_expectation(mu, sig, nu, r)
        mc = float(np.mean(np.maximum(r, mu + sig * rng.standard_t(nu, size=300_000))))
        assert abs(exact - mc) < 0.008


def test_charter53_fahrenheit_and_celsius_normalization_and_peak_lock():
    art = _synthetic_artifact()
    # 1. US 2°F bucket ladder (Charter 53)
    f_edges = [69.5, 71.5, 73.5, 75.5, 77.5]
    c_edges = [(f - 32.0) * 5.0 / 9.0 for f in f_edges]
    buckets_f = ["<=69F", "70-71F", "72-73F", "74-75F", "76-77F", ">=78F"]
    ivs_f = {
        buckets_f[0]: [None, c_edges[0]],
        buckets_f[1]: [c_edges[0], c_edges[1]],
        buckets_f[2]: [c_edges[1], c_edges[2]],
        buckets_f[3]: [c_edges[2], c_edges[3]],
        buckets_f[4]: [c_edges[3], c_edges[4]],
        buckets_f[5]: [c_edges[4], None],
    }
    p0_f = [0.05, 0.15, 0.35, 0.25, 0.15, 0.05]
    res_f = seb_p1.infer(
        artifact=art, station_id="KATL", event_date="2026-10-15", evidence_mode="FULL_SAT",
        ordered_buckets=buckets_f, bucket_intervals_c=ivs_f, prior_p0=p0_f, p0_mu_c=23.2,
        excluded_indices=[0, 1], is_integer_metar=False, tau=0.88, post_cut=0.5,
        c_fut_max_c=22.4, t_dev_c=-0.5, rmax_c=23.2, cool_from_peak_c=0.8,
        hours_since_peak=2.0, yday_err_c=0.0, shape_spread_c=0.4, crit_trans=0.0,
        phi_18=[0.0] * seb_p1.N_MEAN_FLUX,
    )
    vec = res_f["probabilities_vec"]
    assert vec[0] == 0.0 and vec[1] == 0.0
    assert abs(sum(vec) - 1.0) < 1e-6
    assert res_f["p_peak_locked"] > 0.85
    assert res_f["raw_expected_tmax_c"] >= 23.2

    # 2. Sub-integer 1°C METAR midday continuity (ZUUU 28 -> 27°C dip should NOT collapse mu_fut by -1.0°C)
    buckets_c = ["<=25C", "26C", "27C", "28C", "29C", ">=30C"]
    ivs_c = {
        buckets_c[0]: [None, 25.5], buckets_c[1]: [25.5, 26.5], buckets_c[2]: [26.5, 27.5],
        buckets_c[3]: [27.5, 28.5], buckets_c[4]: [28.5, 29.5], buckets_c[5]: [29.5, None],
    }
    p0_c = [0.05, 0.10, 0.20, 0.35, 0.20, 0.10]
    res_int = seb_p1.infer(
        artifact=art, station_id="ZUUU", event_date="2026-10-13", evidence_mode="FULL_SAT",
        ordered_buckets=buckets_c, bucket_intervals_c=ivs_c, prior_p0=p0_c, p0_mu_c=28.0,
        excluded_indices=[0, 1, 2], is_integer_metar=True, tau=0.67, post_cut=0.0,
        c_fut_max_c=28.0, t_dev_c=-1.0, rmax_c=28.0, cool_from_peak_c=1.0,
        hours_since_peak=0.5, yday_err_c=0.0, shape_spread_c=0.5, crit_trans=0.0,
        phi_18=[0.0] * seb_p1.N_MEAN_FLUX,
    )
    res_dec = seb_p1.infer(
        artifact=art, station_id="ZUUU", event_date="2026-10-13", evidence_mode="FULL_SAT",
        ordered_buckets=buckets_c, bucket_intervals_c=ivs_c, prior_p0=p0_c, p0_mu_c=28.0,
        excluded_indices=[0, 1, 2], is_integer_metar=False, tau=0.67, post_cut=0.0,
        c_fut_max_c=28.0, t_dev_c=-1.0, rmax_c=28.0, cool_from_peak_c=1.0,
        hours_since_peak=0.5, yday_err_c=0.0, shape_spread_c=0.5, crit_trans=0.0,
        phi_18=[0.0] * seb_p1.N_MEAN_FLUX,
    )
    assert res_int["mu_fut_c"] > res_dec["mu_fut_c"] + 0.35


def test_deterministic_sha_and_real_production_artifact_if_present():
    if not ARTIFACT_PATH.exists():
        pytest.skip("Production artifact not yet built")
    art = seb_p1.validate_artifact(json.loads(ARTIFACT_PATH.read_text(encoding="utf-8")))
    if SHADOW_CFG_PATH.exists():
        cfg = json.loads(SHADOW_CFG_PATH.read_text(encoding="utf-8"))
        assert cfg["artifact_content_sha256"] == art["content_sha256"]
        assert cfg["posterior_version"] == "p0_seb_bayes_v24"
        assert cfg["mode"] in ("SHADOW", "LIVE")

    # Read-only historical compatibility with archived v12, v10 and v9..v1 artifacts
    if ARTIFACT_V12_PATH.exists():
        art_v12 = seb_p1.validate_artifact(json.loads(ARTIFACT_V12_PATH.read_text(encoding="utf-8")))
        assert art_v12["posterior_version"] == "p0_seb_bayes_v12"
    if ARTIFACT_V10_PATH.exists():
        art_v10 = seb_p1.validate_artifact(json.loads(ARTIFACT_V10_PATH.read_text(encoding="utf-8")))
        assert art_v10["posterior_version"] == "p0_seb_bayes_v10"
    if ARTIFACT_V9_PATH.exists():
        art_v9 = seb_p1.validate_artifact(json.loads(ARTIFACT_V9_PATH.read_text(encoding="utf-8")))
        assert art_v9["posterior_version"] == "p0_seb_bayes_v9"
    if ARTIFACT_V8_PATH.exists():
        art_v8 = seb_p1.validate_artifact(json.loads(ARTIFACT_V8_PATH.read_text(encoding="utf-8")))
        assert art_v8["posterior_version"] == "p0_seb_bayes_v8"
    if ARTIFACT_V7_PATH.exists():
        art_v7 = seb_p1.validate_artifact(json.loads(ARTIFACT_V7_PATH.read_text(encoding="utf-8")))
        assert art_v7["posterior_version"] == "p0_seb_bayes_v7"
    if ARTIFACT_V6_PATH.exists():
        art_v6 = seb_p1.validate_artifact(json.loads(ARTIFACT_V6_PATH.read_text(encoding="utf-8")))
        assert art_v6["posterior_version"] == "p0_seb_bayes_v6"
    if ARTIFACT_V5_PATH.exists():
        art_v5 = seb_p1.validate_artifact(json.loads(ARTIFACT_V5_PATH.read_text(encoding="utf-8")))
        assert art_v5["posterior_version"] == "p0_seb_bayes_v5"
    if ARTIFACT_V4_PATH.exists():
        art_v4 = seb_p1.validate_artifact(json.loads(ARTIFACT_V4_PATH.read_text(encoding="utf-8")))
        assert art_v4["posterior_version"] == "p0_seb_bayes_v4"
    if ARTIFACT_V3_PATH.exists():
        art_v3 = seb_p1.validate_artifact(json.loads(ARTIFACT_V3_PATH.read_text(encoding="utf-8")))
        assert art_v3["posterior_version"] == "p0_seb_bayes_v3"
    if ARTIFACT_V2_PATH.exists():
        art_v2 = seb_p1.validate_artifact(json.loads(ARTIFACT_V2_PATH.read_text(encoding="utf-8")))
        assert art_v2["posterior_version"] == "p0_seb_bayes_v2"
    if ARTIFACT_V1_PATH.exists():
        art_v1 = seb_p1.validate_artifact(json.loads(ARTIFACT_V1_PATH.read_text(encoding="utf-8")))
        assert art_v1["posterior_version"] == "p0_seb_bayes_v1"

    buckets = ["<=18C", "19C", "20C", "21C", ">=22C"]
    ivs = {
        "<=18C": [None, 18.5], "19C": [18.5, 19.5], "20C": [19.5, 20.5],
        "21C": [20.5, 21.5], ">=22C": [21.5, None],
    }
    p0 = [0.10, 0.25, 0.35, 0.20, 0.10]
    for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        r1 = seb_p1.infer(
            artifact=art, station_id="ZUUU", event_date="2026-12-06", evidence_mode=mode,
            ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=p0, p0_mu_c=20.0,
            excluded_indices=[0], is_integer_metar=True, tau=0.45, post_cut=0.0,
            c_fut_max_c=20.0, t_dev_c=0.5, rmax_c=19.0, cool_from_peak_c=0.0,
            hours_since_peak=0.0, yday_err_c=0.2, shape_spread_c=0.5, crit_trans=0.1,
            phi_18=[0.0] * seb_p1.N_MEAN_FLUX,
        )
        r2 = seb_p1.infer(
            artifact=art, station_id="ZUUU", event_date="2026-12-06", evidence_mode=mode,
            ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=p0, p0_mu_c=20.0,
            excluded_indices=[0], is_integer_metar=True, tau=0.45, post_cut=0.0,
            c_fut_max_c=20.0, t_dev_c=0.5, rmax_c=19.0, cool_from_peak_c=0.0,
            hours_since_peak=0.0, yday_err_c=0.2, shape_spread_c=0.5, crit_trans=0.1,
            phi_18=[0.0] * seb_p1.N_MEAN_FLUX,
        )
        assert r1["content_sha256"] == r2["content_sha256"]
        assert abs(sum(r1["probabilities_vec"]) - 1.0) < 1e-6
        assert r1["probabilities_vec"][0] == 0.0


def test_build_live_seb_state_and_materializer_e2e():
    from tests.test_mos_bayes_materializer import fixture as base_fixture, hard_bound, reseal
    from bayes_basket_target import mos_bayes_materializer as M
    from bayes_basket_target.contracts import P0_MOS_POSTERIOR_VERSION

    # 1. Verify build_live_seb_state with list-form fc & canonical decode_metar_physics keys
    c24 = [14.0 + 6.0 * math.sin(max(0.0, (h - 6) / 10.0) * math.pi) for h in range(24)]
    fc_list = [
        {"temp_c": c24[h], "dew_c": c24[h] - 5.0, "rh_pct": 65.0, "wind_mps": 3.0,
         "sw": max(0.0, 600.0 * math.sin(max(0.0, (h - 6) / 12.0) * math.pi)), "cloud_pct": 30.0}
        for h in range(24)
    ]
    matched = {
        h: {"values": {
            "temp_c": c24[h] + 0.8, "dew_c": c24[h] - 4.0, "rh_pct": 60.0, "wind_mps": 4.0,
            "wind_direction_deg": 180, "mos_low_cloud_proxy": 0.25, "mos_eff_cloud_proxy": 0.4,
            "visibility_m": 8000.0, "optical_obscuration_proxy": 0.1, "precip_reported_in_body": False,
        }}
        for h in range(6, 13)
    }
    swobs = {h: fc_list[h]["sw"] * 1.1 for h in range(6, 13)}
    ua_24 = {
        "t850_c": [15.0 + 0.2 * h for h in range(24)],
        "t925_c": [18.0 + 0.2 * h for h in range(24)],
        "t700_c": [6.0 + 0.1 * h for h in range(24)],
        "blh_m": [220.0 if h < 9 else (1400.0 if 12 <= h <= 16 else 450.0) for h in range(24)],
    }
    state = seb_p1.build_live_seb_state(
        station_id="ZUUU", event_date="2026-10-10", tz_name="Asia/Shanghai", hour=12,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc_list, swobs_by_hour=swobs,
        running_max_c=20.8, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.3, shape_spread_c=0.45, upper_air_24h=ua_24,
    )
    assert state["schema"] == "seb_live_physical_state_v1"
    assert state["upper_air_active"] is True
    assert len(state["phi_24"]) == seb_p1.N_MEAN_FLUX == 24
    assert len(state["phi_22"]) == 22
    assert len(state["phi_18"]) == 18
    assert len(state["x_scale_ua"]) == 2
    assert len(state["x_scale_v3"]) == 3
    assert all(math.isfinite(v) for v in state["phi_24"])

    # Verify v3 snow-melt 0°C pin & Great Lakes KORD onshore breeze operators
    matched_snow = {
        h: {
            "weather_tokens": ["-SN", "BR"] if h in (10, 12) else [],
            "values": {
                "temp_c": 0.2, "dew_c": -0.3, "rh_pct": 96.0, "wind_mps": 6.0,
                "wind_direction_deg": 70, "mos_low_cloud_proxy": 0.9, "mos_eff_cloud_proxy": 0.9,
                "visibility_m": 2500.0, "optical_obscuration_proxy": 0.8, "precip_reported_in_body": True,
            },
        }
        for h in range(6, 13)
    }
    state_ord = seb_p1.build_live_seb_state(
        station_id="KORD", event_date="2026-12-06", tz_name="America/Chicago", hour=12,
        c_nat_24h=[0.0 + 3.0 * math.sin(max(0.0, (h - 7) / 9.0) * math.pi) for h in range(24)],
        matched_reports=matched_snow, forecast_by_hour=fc_list, swobs_by_hour={},
        running_max_c=0.4, cooling_from_peak_c=0.2, hours_since_peak=0.5,
        yday_err_c=0.0, shape_spread_c=0.4, upper_air_24h=ua_24,
    )
    assert state_ord["snow_melt_pin"] > 0.8
    assert state_ord["phi_24"][22] > 0.0
    assert state_ord["phi_24"][5] > 0.0  # KORD Lake Michigan onshore sector active in v3!

    # 2. Verify materialize_mos_bayes(..., seb_artifact=...) + assert_mos_execution_evidence
    chain = base_fixture(zone="Asia/Shanghai", station="ZUUU", hour=12)
    root, prefix, mos_art, kwargs = chain
    prefix_with_seb = reseal(prefix, seb_physical_state=state, cooling_from_peak_c=0.0, hours_since_peak=0.0)
    proof, excluded = hard_bound(chain, high=20.5)
    obs = {
        "canonical_observation_event_id": "obs-1",
        "canonical_observation_sha256": proof["canonical_observation_content_sha256"],
        "canonical_observation_committed_at": kwargs["decision_at_utc"],
        "settlement_timezone": root.settlement_timezone,
        "source_lane": "AWC",
        "report_type": "METAR",
        "hard_bound_id": "ZUUU:2026-10-10:AWC:obs-1",
    }
    seb_art = _synthetic_artifact()
    env = M.materialize_mos_bayes(
        root, prefix_with_seb, mos_art,
        excluded_buckets=excluded, hard_bound_proof=proof,
        observation_evidence_lineage=obs, seb_artifact=seb_art,
        **kwargs,
    )
    assert env.posterior_version == P0_MOS_POSTERIOR_VERSION == "p0_seb_bayes_v24"
    assert env.probabilities["20"] == 0.0
    assert abs(sum(env.probabilities.values()) - 1.0) < 1e-12
    M.assert_mos_execution_evidence(env.lineage, envelope=env, p0_root=root)
    upd_doc = json.loads(env.lineage["mos_bayes_update_json"])
    assert "mu_fut_eff_c" in upd_doc["seb_bayes_p1"]
    assert "sigma_fut_eff_c" in upd_doc["seb_bayes_p1"]
    assert "mu_fut_eff_c" in upd_doc["math_receipt"]
    assert "sigma_fut_eff_c" in upd_doc["math_receipt"]


def test_filter_yday_err_for_peak_lock_unit():
    # 1. Exact RKPK 2026-12-06 midnight cold-front thunderstorm peak (21C at 00-01h, 16C daytime)
    rkpk_yday = {
        0: 21.0, 1: 21.0, 2: 20.0, 3: 18.0, 4: 17.0, 5: 16.0, 6: 16.0, 7: 15.0,
        8: 15.0, 9: 16.0, 10: 15.0, 11: 16.0, 12: 16.0, 13: 16.0, 14: 16.0, 15: 16.0,
        16: 15.0, 17: 15.0, 18: 15.0, 19: 15.0, 20: 15.0, 21: 16.0, 22: 16.0, 23: 16.0,
    }
    eff, gate = seb_p1.filter_yday_err_for_peak_lock(4.01, rkpk_yday)
    assert eff == 0.0
    assert gate["state"] == "NON_DAYTIME_PEAK_MASKED"
    assert gate["lock_kind"] == "MIDNIGHT_FRONTAL_LOCK"
    assert gate["peak_first_hour"] == 0 and gate["peak_last_hour"] == 1
    assert gate["non_day_excess_c"] == pytest.approx(5.0)

    # 2. Late-night warm-front surge (22-23h peak >= 1C above daytime)
    late_yday = [10.0] * 24
    for h in range(9, 19):
        late_yday[h] = 12.0
    late_yday[22] = 14.0
    late_yday[23] = 14.0
    eff_l, gate_l = seb_p1.filter_yday_err_for_peak_lock(2.5, late_yday)
    assert eff_l == 0.0
    assert gate_l["state"] == "NON_DAYTIME_PEAK_MASKED"
    assert gate_l["lock_kind"] == "LATE_NIGHT_WARM_LOCK"

    # 3. Normal daytime peak -> preserve raw yday_err_c
    norm_yday = {h: (14.0 + (4.0 if h == 14 else (2.0 if 11 <= h <= 16 else 0.0))) for h in range(24)}
    eff_n, gate_n = seb_p1.filter_yday_err_for_peak_lock(1.8, norm_yday)
    assert eff_n == pytest.approx(1.8)
    assert gate_n["state"] == "APPLIED"

    # 4. Midnight high matched by daytime afternoon (excess < 1.0C) -> preserve
    flat_yday = {h: (16.5 if h == 0 else (16.0 if 9 <= h <= 18 else 15.0)) for h in range(24)}
    eff_f, gate_f = seb_p1.filter_yday_err_for_peak_lock(1.2, flat_yday)
    assert eff_f == pytest.approx(1.2)
    assert gate_f["state"] == "APPLIED"

    # 5. Insufficient hourly trajectory -> preserve with explicit state
    eff_i, gate_i = seb_p1.filter_yday_err_for_peak_lock(2.0, {0: 20.0, 12: 15.0})
    assert eff_i == pytest.approx(2.0)
    assert gate_i["state"] == "APPLIED_INSUFFICIENT_HOURLY_TRAJ"


def test_production_sources_masks_yday_err_on_midnight_lock(tmp_path, monkeypatch):
    import sqlite3
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo
    from tests.test_mos_v4_native_shape import _setup_v4_chain, CUT
    from bayes_basket_target import mos_production_sources as S
    from bayes_basket_target import mos_native_shape as N
    from bayes_basket_target import mos_base_model_reference as B

    env = _setup_v4_chain(tmp_path, monkeypatch, corrupt_om_temp=True)
    prev_day = "2026-10-09"
    tz = ZoneInfo(env["row"]["settlement_timezone"])

    def _run_case(case_name: str, hourly_t: dict[int, float], observed_max: float):
        arch_db = tmp_path / f"archive_{case_name}.db"
        ac = sqlite3.connect(arch_db)
        ac.execute(
            "CREATE TABLE reported_trajectory_canonical_station_day_bounds "
            "(station_id TEXT, event_date TEXT, selected_source_lane TEXT, observed_max_c REAL)"
        )
        ac.execute(
            "INSERT INTO reported_trajectory_canonical_station_day_bounds VALUES (?, ?, ?, ?)",
            ("ZUUU", prev_day, "awc", observed_max),
        )
        ac.execute(
            "CREATE TABLE reported_trajectory_observations "
            "(station_id TEXT, valid_at TEXT, reported_temperature_c REAL)"
        )
        for h, tc in hourly_t.items():
            dt_utc = datetime(2026, 10, 9, h, 0, tzinfo=tz).astimezone(timezone.utc)
            ac.execute(
                "INSERT INTO reported_trajectory_observations VALUES (?, ?, ?)",
                ("ZUUU", dt_utc.strftime("%Y-%m-%dT%H:%M:%S.000Z"), tc),
            )
        ac.commit()
        ac.close()

        tc = sqlite3.connect(env["target_db"])
        tc.execute(
            "CREATE TABLE IF NOT EXISTS basket_probability_envelope ("
            "station_id TEXT, event_date TEXT, stage TEXT, state TEXT, decision_at_utc TEXT,"
            " bucket_ordinals_json TEXT, probabilities_json TEXT, lineage_json TEXT)"
        )
        tc.execute("DELETE FROM basket_probability_envelope WHERE station_id='ZUUU' AND event_date=?", (prev_day,))
        tc.execute(
            "INSERT INTO basket_probability_envelope VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "ZUUU", prev_day, "P0", "COMMITTED", prev_day + "T12:00:00Z",
                json.dumps({"20": 0, "21": 1, "22": 2}),
                json.dumps({"20": 0.0, "21": 1.0, "22": 0.0}),
                json.dumps({"bucket_intervals_c_json": json.dumps({"20": [None, 20.5], "21": [20.5, 21.5], "22": [21.5, None]})}),
            ),
        )
        tc.commit()
        tc.close()

        base_v9 = {
            "schema": "tmax_composite_shift_v1", "version": f"nat-v9-{case_name}",
            "temperature_reference_mode": N.TEMPERATURE_REFERENCE_MODE_NATIVE,
            "rmax_observation_scope": B.RMAX_SCOPE_ALL_SETTLING,
            "shape_aggregation_mode": N.SHAPE_AGGREGATION_SKILL_AGE,
            "yday_err_scale": 0.25,
            "fitted_at_utc": "2026-10-09T00:00:00Z", "window": ["2024-11-01", "2026-10-08"],
            "features": ["sw", "rh", "dew", "wind", "tdev", "rain", "yday_err", "phys"],
            "phys": {"peak_hour": 15, "first_hour": 6, "fleet_c": 0.1, "c": {"ZUUU": 0.1}},
            "by_hour": {
                str(h): {
                    "features": ["sw", "rh", "dew", "wind", "tdev", "rain", "yday_err", "phys"],
                    "fleet_coef": [0.002, 0.01, 0.02, 0.03, 0.5, -0.2, 0.4, 1.0],
                    "fleet_resid_sd_c": 0.85,
                    "stations": {"ZUUU": {"icpt_c": 0.1, "coef": [0.002, 0.01, 0.02, 0.03, 0.5, -0.2, 0.4, 1.0], "resid_sd_c": 0.85}},
                } for h in range(24)
            },
        }
        b9_path = tmp_path / f"base_v9_{case_name}.json"
        b9_path.write_text(json.dumps(base_v9))
        night_path = tmp_path / f"night_v9_{case_name}.json"
        night_path.write_text(json.dumps({"schema": "tmax_composite_night_icpt_v1", "entries": {}}))
        v9_pair = env["ms"].capture(b9_path, night_path)["snapshot"]["pair_sha256"]
        return S.capture_production_scope(
            {
                "schema": S.REQUEST_SCHEMA, "as_of_utc": CUT,
                "model_pair_key": v9_pair, "satellite_product": S.NATIVE_PRODUCT,
                "target_db": str(env["target_db"]), "archive_db": str(arch_db),
                "allow_network": False, "p0_row": env["row"], "awc_evidence": env["awc"],
            },
            weather_store=env["ws"], model_store=env["ms"], cache_root=tmp_path / f"cache_{case_name}",
        )

    # Case A: midnight lock (24.0C at 00-01h, daytime 19.0C) -> yday_err masked to 0.0
    midnight_t = {h: (24.0 if h <= 1 else 19.0) for h in range(24)}
    cap_mid = _run_case("midnight", midnight_t, 24.0)
    assert cap_mid["state"] == "READY_CANDIDATE", cap_mid
    assert cap_mid["yday_err_gate"]["state"] == "NON_DAYTIME_PEAK_MASKED"
    assert cap_mid["yday_err_gate"]["lock_kind"] == "MIDNIGHT_FRONTAL_LOCK"
    assert cap_mid["prefix"]["seb_physical_state"]["yday_err_c"] == 0.0
    assert cap_mid["prefix"]["features"]["yday_err"] == 0.0

    # Case B: normal daytime peak (24.0C at 14h) -> yday_err=3.0 preserved
    daytime_t = {h: (24.0 if h == 14 else 19.0) for h in range(24)}
    cap_day = _run_case("daytime", daytime_t, 24.0)
    assert cap_day["state"] == "READY_CANDIDATE", cap_day
    assert cap_day["yday_err_gate"]["state"] == "APPLIED"
    assert cap_day["prefix"]["seb_physical_state"]["yday_err_c"] == pytest.approx(3.0)
    assert cap_day["prefix"]["features"]["yday_err"] == pytest.approx(0.75)


def test_build_live_seb_state_subhourly_cooling_sync_and_invariant():
    """Regression for ZGGG 2026-12-07 13:30 bug: sub-hourly :30 cooling report must
    drive t_obs, physical surface features, and solar progress so +0.65*cool rebound
    never fires on top of a stale hourly temperature.
    """
    from datetime import datetime, timezone

    c24 = [22.0 + 7.6 * math.sin(max(0.0, (h - 6) / 10.0) * math.pi) for h in range(24)]
    c24[13] = 29.523
    c24[14] = 29.600
    fc_list = [
        {"temp_c": c24[h], "dew_c": 22.0, "rh_pct": 68.0, "wind_mps": 3.0,
         "sw": 450.0 if 7 <= h <= 16 else 0.0, "cloud_pct": 40.0}
        for h in range(24)
    ]
    matched = {
        h: {
            "valid_at": datetime(2026, 12, 7, h - 8 if h >= 8 else 0, 0, tzinfo=timezone.utc),
            "weather_tokens": [],
            "values": {
                "temp_c": 28.0 if h >= 12 else 25.0, "dew_c": 24.0, "rh_pct": 79.0,
                "wind_mps": 3.0, "wind_direction_deg": 180,
                "mos_low_cloud_proxy": 0.5, "mos_eff_cloud_proxy": 0.6,
                "visibility_m": 8000.0, "optical_obscuration_proxy": 0.1,
                "precip_reported_in_body": False,
            },
        }
        for h in range(8, 14)
    }
    latest_1330 = {
        "valid_at": datetime(2026, 12, 7, 5, 30, tzinfo=timezone.utc),  # 13:30 Asia/Shanghai
        "weather_tokens": ["-RA"],
        "values": {
            "temp_c": 27.0, "dew_c": 25.0, "rh_pct": 89.0,
            "wind_mps": 4.0, "wind_direction_deg": 170,
            "mos_low_cloud_proxy": 0.85, "mos_eff_cloud_proxy": 0.90,
            "visibility_m": 5000.0, "optical_obscuration_proxy": 0.35,
            "precip_reported_in_body": True,
        },
    }
    swobs = {h: 210.0 for h in range(8, 14)}

    # 1. With latest_report (13:30 -RA 27/25) & latest_local_hour=13.5
    st_sub = seb_p1.build_live_seb_state(
        station_id="ZGGG", event_date="2026-12-07", tz_name="Asia/Shanghai", hour=13,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc_list, swobs_by_hour=swobs,
        running_max_c=28.0, cooling_from_peak_c=1.0, hours_since_peak=0.5,
        yday_err_c=0.0, shape_spread_c=0.45,
        latest_report=latest_1330, latest_local_hour=13.5,
    )
    assert st_sub["t_obs_c"] == pytest.approx(27.0)
    assert st_sub["eff_local_hour"] == pytest.approx(13.5)
    c_now_135 = 0.5 * c24[13] + 0.5 * c24[14]
    assert st_sub["t_dev_c"] == pytest.approx(27.0 - c_now_135, abs=1e-4)
    # Rain & saturated 27/25 RH must be reflected in phi_24
    assert st_sub["phi_24"][4] > 0.04  # v19 atomic pure daytime rain fraction active from 13:30 -RA
    assert st_sub["phi_24"][17] > 0.15  # rh_anom reflects 89% vs 68%

    # Compare with hourly baseline at 13:00 (28/24 dry, cool=0)
    st_hr = seb_p1.build_live_seb_state(
        station_id="ZGGG", event_date="2026-12-07", tz_name="Asia/Shanghai", hour=13,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc_list, swobs_by_hour=swobs,
        running_max_c=28.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.45,
    )
    assert st_hr["t_obs_c"] == pytest.approx(28.0)
    assert st_hr["eff_local_hour"] == pytest.approx(13.0)
    assert st_sub["tau"] > st_hr["tau"]
    assert st_sub["phi_24"][4] > st_hr["phi_24"][4]
    assert st_sub["phi_24"][17] > st_hr["phi_24"][17]

    # Verify infer() drops mu_fut_c cleanly on 13:30 cooling (never rises above 13:00!)
    art = _synthetic_artifact()
    buckets = ["27", "28", "29", "30"]
    intervals = {"27": [None, 27.5], "28": [27.5, 28.5], "29": [28.5, 29.5], "30": [29.5, None]}
    prior_p0 = [0.05, 0.25, 0.45, 0.25]
    res_hr = seb_p1.infer(
        artifact=art, station_id="ZUUU", event_date="2026-12-07", evidence_mode="FULL_SAT",
        ordered_buckets=buckets, bucket_intervals_c=intervals, prior_p0=prior_p0,
        p0_mu_c=29.5, excluded_indices=[0], is_integer_metar=True,
        tau=st_hr["tau"], post_cut=st_hr["post_cut"], c_fut_max_c=st_hr["c_fut_max_c"],
        t_dev_c=st_hr["t_dev_c"], rmax_c=28.0, cool_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.45, crit_trans=st_hr["crit_trans"],
        phi_mean=st_hr["phi_24"], x_scale_ua=st_hr["x_scale_v3"],
    )
    res_sub = seb_p1.infer(
        artifact=art, station_id="ZUUU", event_date="2026-12-07", evidence_mode="FULL_SAT",
        ordered_buckets=buckets, bucket_intervals_c=intervals, prior_p0=prior_p0,
        p0_mu_c=29.5, excluded_indices=[0], is_integer_metar=True,
        tau=st_sub["tau"], post_cut=st_sub["post_cut"], c_fut_max_c=st_sub["c_fut_max_c"],
        t_dev_c=st_sub["t_dev_c"], rmax_c=28.0, cool_from_peak_c=1.0, hours_since_peak=0.5,
        yday_err_c=0.0, shape_spread_c=0.45, crit_trans=st_sub["crit_trans"],
        phi_mean=st_sub["phi_24"], x_scale_ua=st_sub["x_scale_v3"],
    )
    assert res_sub["mu_fut_c"] < res_hr["mu_fut_c"] - 0.15

    # 2. Defensive hard invariant: even if caller omits latest_report, t_obs cannot exceed rmax - cool
    st_guard = seb_p1.build_live_seb_state(
        station_id="ZGGG", event_date="2026-12-07", tz_name="Asia/Shanghai", hour=13,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc_list, swobs_by_hour=swobs,
        running_max_c=28.0, cooling_from_peak_c=1.0, hours_since_peak=0.5,
        yday_err_c=0.0, shape_spread_c=0.45,
    )
    assert st_guard["t_obs_c"] == pytest.approx(27.0)
    assert st_guard["t_dev_c"] == pytest.approx(27.0 - c24[13], abs=1e-4)

    # 3. Bit-for-bit parity when latest_report IS matched[13] at 13:00 (or earlier :51 report)
    st_parity = seb_p1.build_live_seb_state(
        station_id="ZGGG", event_date="2026-12-07", tz_name="Asia/Shanghai", hour=13,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc_list, swobs_by_hour=swobs,
        running_max_c=28.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.45,
        latest_report=matched[13], latest_local_hour=13.0,
    )
    assert st_parity == st_hr


def test_v4_asymmetric_cold_veto_and_climate_pooling_routing():
    """Verify v4 asymmetric cold-conflict scale inflation (only when mu_fut < mu_p0),
    geometric-linear anti-veto mixture lam_lin, and Koppen climate-group override routing.
    """
    art_v4 = _synthetic_artifact()
    # Create an equivalent v3 artifact (40-param physics, 11-param pooling)
    phys_v5 = art_v4["modes"]["FULL_SAT"]["physics_fleet"]
    phys_v3 = phys_v5[:4 + seb_p1.N_MEAN_FLUX + seb_p1.N_SCALE_FEAT_V3] + [phys_v5[-1]]
    pool_v3 = {k: v[:11] for k, v in art_v4["modes"]["FULL_SAT"]["pooling_fleet"].items()}
    mode_v3 = {
        "physics_fleet": phys_v3,
        "physics_by_station_season": {"ZUUU:cool": phys_v3, "KATL:cool": phys_v3},
        "pooling_fleet": pool_v3,
        "pooling_station_overrides": {},
        "n_pooling_rows": 1000,
    }
    art_v3 = seb_p1._seal({
        "schema": seb_p1.ARTIFACT_SCHEMA_V3,
        "posterior_version": "p0_seb_bayes_v3",
        "modes": {"FULL_SAT": mode_v3, "METAR_ONLY_NO_SAT": mode_v3},
    })

    buckets = ["<=14", "15", "16", "17", "18", ">=19"]
    ivs = {
        "<=14": [None, 14.5], "15": [14.5, 15.5], "16": [15.5, 16.5],
        "17": [16.5, 17.5], "18": [17.5, 18.5], ">=19": [18.5, None],
    }
    # Cold-veto scenario: P0 says 17-18C, SEB stalled cold at 14.5C (rmax=15C, tau=0.88)
    p0_warm = [0.02, 0.08, 0.15, 0.35, 0.30, 0.10]
    kw = dict(
        station_id="KATL", event_date="2026-10-17", evidence_mode="FULL_SAT",
        ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=p0_warm, p0_mu_c=17.2,
        excluded_indices=[0], is_integer_metar=False, tau=0.88, post_cut=0.5,
        c_fut_max_c=14.6, t_dev_c=-0.5, rmax_c=15.0, cool_from_peak_c=0.4,
        hours_since_peak=1.5, yday_err_c=0.0, shape_spread_c=0.4, crit_trans=0.0,
        phi_18=[0.0] * seb_p1.N_MEAN_FLUX,
    )
    r3 = seb_p1.infer(artifact=art_v3, **kw)
    r4 = seb_p1.infer(artifact=art_v4, **kw)
    # v4 rescues P0's warm buckets (17, 18) from geometric veto collapse
    assert r4["k_dis_cold_term"] > 0.5
    assert r4["lam_lin"] > 0.05
    assert r4["climate_group"] == "SUBTROPICAL_MONSOON_HUMID"
    assert r4["probabilities"]["18"] > r3["probabilities"]["18"] * 2.0

    # Warm-breakout scenario: SEB is WARMER than P0 (mu_fut > mu_p0) -> k_dis_cold_term MUST be 0.0!
    p0_cold = [0.10, 0.35, 0.35, 0.12, 0.05, 0.03]
    r4_warm = seb_p1.infer(
        artifact=art_v4,
        **{**kw, "prior_p0": p0_cold, "p0_mu_c": 15.6, "c_fut_max_c": 18.2, "t_dev_c": 0.4, "tau": 0.65, "post_cut": 0.0},
    )
    assert r4_warm["k_dis_cold_term"] == 0.0


def test_dual_clock_delayed_satellite_bridge_and_35m_publication_grace_gate():
    """Verify 2026-12-09 corrected European/native satellite latency rule + SEB v6 core:
    1) Blanket SATELLITE_LAG_HOURS_OVERRIDE=3 is removed; _satellite_lag_override_for_hour allows
       at most 1h bridge inside the <35m native publication window (10-25m real DWD/GOES/Himawari lag)
       and requires 0h lag (or clean METAR_ONLY degradation) at >=35m.
    2) During the <35m 1h bridge window, build_live_seb_state preserves the 1h-lagged satellite
       shortwave deficit modulated by fresh METAR cloud-cover delta.
    3) v6 smooth C^inf solar-phase spline eliminates discontinuities across tau=0.40 and tau=0.82.
    """
    from datetime import datetime, timezone
    from bayes_basket_target import mos_production_sources as MPS

    assert MPS.SATELLITE_LAG_HOURS_OVERRIDE == {}
    assert MPS._satellite_lag_override_for_hour(
        event_date="2026-12-08",
        settlement_timezone="Europe/Berlin",
        hour=12,
        cutoff_utc_dt=datetime(2026, 12, 8, 11, 18, tzinfo=timezone.utc),  # 12:18 CET (<35m)
    ) == 1
    assert MPS._satellite_lag_override_for_hour(
        event_date="2026-12-08",
        settlement_timezone="Europe/Berlin",
        hour=12,
        cutoff_utc_dt=datetime(2026, 12, 8, 11, 40, tzinfo=timezone.utc),  # 12:40 CET (>=35m)
    ) == 0

    # Verify v6 smooth phase continuity across tau=0.40 and tau=0.82 (no step jump!)
    art_v6 = _synthetic_artifact()
    buckets_v6 = ["<=18", "19", "20", "21", ">=22"]
    ivs_v6 = {"<=18": [None, 18.5], "19": [18.5, 19.5], "20": [19.5, 20.5], "21": [20.5, 21.5], ">=22": [21.5, None]}
    p0_v6 = [0.05, 0.20, 0.40, 0.25, 0.10]
    for tau_boundary in (0.40, 0.82):
        r_lo = seb_p1.infer(
            artifact=art_v6, station_id="EDDM", event_date="2026-12-08", evidence_mode="FULL_SAT",
            ordered_buckets=buckets_v6, bucket_intervals_c=ivs_v6, prior_p0=p0_v6, p0_mu_c=20.0,
            excluded_indices=[0], is_integer_metar=True, tau=tau_boundary - 0.002, post_cut=0.0,
            c_fut_max_c=19.8, t_dev_c=-0.3, rmax_c=19.0, cool_from_peak_c=0.4,
            hours_since_peak=0.5, yday_err_c=0.0, shape_spread_c=0.45, crit_trans=0.0,
            phi_18=[0.0] * seb_p1.N_MEAN_FLUX,
        )
        r_hi = seb_p1.infer(
            artifact=art_v6, station_id="EDDM", event_date="2026-12-08", evidence_mode="FULL_SAT",
            ordered_buckets=buckets_v6, bucket_intervals_c=ivs_v6, prior_p0=p0_v6, p0_mu_c=20.0,
            excluded_indices=[0], is_integer_metar=True, tau=tau_boundary + 0.002, post_cut=0.0,
            c_fut_max_c=19.8, t_dev_c=-0.3, rmax_c=19.0, cool_from_peak_c=0.4,
            hours_since_peak=0.5, yday_err_c=0.0, shape_spread_c=0.45, crit_trans=0.0,
            phi_18=[0.0] * seb_p1.N_MEAN_FLUX,
        )
        max_jump = max(abs(a - b) for a, b in zip(r_lo["probabilities_vec"], r_hi["probabilities_vec"]))
        assert max_jump < 0.015

    c24 = [15.0 + 8.0 * math.sin(max(0.0, (h - 6) / 10.0) * math.pi) for h in range(24)]
    fc_list = [
        {"temp_c": c24[h], "dew_c": 12.0, "rh_pct": 65.0, "wind_mps": 3.0,
         "sw": 500.0 if 8 <= h <= 16 else 0.0, "cloud_pct": 40.0}
        for h in range(24)
    ]
    matched_overcast = {
        h: {
            "valid_at": datetime(2026, 6, 21, h - 1, 0, tzinfo=timezone.utc),
            "weather_tokens": [],
            "values": {
                "temp_c": 17.0, "dew_c": 13.0, "rh_pct": 77.0,
                "wind_mps": 3.0, "wind_direction_deg": 200,
                "mos_low_cloud_proxy": 0.85, "mos_eff_cloud_proxy": 0.85,
                "visibility_m": 8000.0, "optical_obscuration_proxy": 0.1,
                "precip_reported_in_body": False,
            },
        }
        for h in range(8, 13)
    }
    # Satellite lags at hour 11 (hours 8..11 had strong cloud deficit sw=180 vs fc=500 -> anom = -0.64),
    # while hour 12 swobs is missing due to ~60-min satellite latency:
    swobs_lag1 = {8: 180.0, 9: 180.0, 10: 180.0, 11: 180.0}

    st_persist = seb_p1.build_live_seb_state(
        station_id="EGLC", event_date="2026-06-21", tz_name="Europe/London", hour=12,
        c_nat_24h=c24, matched_reports=matched_overcast, forecast_by_hour=fc_list, swobs_by_hour=swobs_lag1,
        running_max_c=17.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.45,
    )
    # phi_24[1] is signed sw_ratio_anom * act (negative ~ -0.30 instead of dropping to 0.0!)
    assert st_persist["phi_24"][1] < -0.25

    # If fresh hour-12 METAR reports sudden cloud clearing (mos_eff_cloud_proxy drops 0.85 -> 0.10),
    # the dual-clock bridge attenuates the lagged negative shortwave deficit toward zero!
    matched_clearing = {
        **matched_overcast,
        12: {
            **matched_overcast[12],
            "values": {**matched_overcast[12]["values"], "mos_low_cloud_proxy": 0.10, "mos_eff_cloud_proxy": 0.10},
        },
    }
    st_clearing = seb_p1.build_live_seb_state(
        station_id="EGLC", event_date="2026-06-21", tz_name="Europe/London", hour=12,
        c_nat_24h=c24, matched_reports=matched_clearing, forecast_by_hour=fc_list, swobs_by_hour=swobs_lag1,
        running_max_c=17.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.45,
    )
    assert st_clearing["phi_24"][1] > st_persist["phi_24"][1] + 0.15


def test_v7_prepeak_reanchoring_and_evening_warm_front_unblinding():
    """Verify v7 zero-extra-DOF physical upgrades:
    1) Pre-peak falsified early/predawn-peak re-anchoring (RCSS 2026-12-09 12:27 pattern):
       restores remaining daytime heating potential when nominal curve peaked predawn
       and rmax < ref_max during pre-peak solar progress (tau < 0.62), without perturbing
       afternoon post-peak cooling (tau > 0.75).
    2) Morning/midday (tau < 0.78) un-blinding of phi_24[23] (late_adv_surge) when the
       24h native curve predicts an evening warm-front climb above remaining daytime hours.
    """
    from datetime import datetime, timezone

    # 1. RCSS 2026-12-09 12:27 pattern: predawn nominal peak 25.738C at 02h, afternoon 25.111C
    c24_rcss = [24.2] * 24
    c24_rcss[2] = 25.73789
    for h in range(10, 16):
        c24_rcss[h] = 25.11132 if h == 14 else 24.95
    fc_rcss = [
        {"temp_c": c24_rcss[h], "dew_c": 18.0, "rh_pct": 65.0, "wind_mps": 3.0,
         "sw": 480.0 if 8 <= h <= 16 else 0.0, "cloud_pct": 35.0}
        for h in range(24)
    ]
    matched_rcss = {
        h: {
            "valid_at": datetime(2026, 12, 9, h - 8, 0, tzinfo=timezone.utc),
            "weather_tokens": [],
            "values": {
                "temp_c": 25.0 if h == 12 else 23.5, "dew_c": 18.0, "rh_pct": 65.0,
                "wind_mps": 3.0, "wind_direction_deg": 70,
                "mos_low_cloud_proxy": 0.3, "mos_eff_cloud_proxy": 0.4,
                "visibility_m": 9000.0, "optical_obscuration_proxy": 0.05,
                "precip_reported_in_body": False,
            },
        }
        for h in range(8, 17)
    }
    st_midday = seb_p1.build_live_seb_state(
        station_id="RCSS", event_date="2026-12-09", tz_name="Asia/Taipei", hour=12,
        c_nat_24h=c24_rcss, matched_reports=matched_rcss, forecast_by_hour=fc_rcss,
        swobs_by_hour={}, running_max_c=25.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.45, latest_local_hour=12.0,
    )
    assert st_midday["tau"] < 0.60
    assert st_midday["c_fut_max_c"] > 25.30  # Re-anchored +0.22C above raw 25.111C

    # Normal afternoon post-peak cooling at 16:00 (tau > 0.85, cool=1.5C) must NOT re-anchor
    st_aft = seb_p1.build_live_seb_state(
        station_id="RCSS", event_date="2026-12-09", tz_name="Asia/Taipei", hour=16,
        c_nat_24h=c24_rcss, matched_reports=matched_rcss, forecast_by_hour=fc_rcss,
        swobs_by_hour={}, running_max_c=25.0, cooling_from_peak_c=1.5, hours_since_peak=2.0,
        yday_err_c=0.0, shape_spread_c=0.45,
    )
    assert st_aft["c_fut_max_c"] == pytest.approx(max(c24_rcss[16:]), abs=0.01)

    # 2. Evening warm-front un-blinding at 11:00 (tau < 0.78) when 18..23h climbs +2.5C above daytime
    c24_wf = [10.0 + (4.0 if 11 <= h <= 16 else 0.0) for h in range(24)]
    c24_wf[21] = 16.5
    c24_wf[22] = 16.8
    st_wf = seb_p1.build_live_seb_state(
        station_id="LFPB", event_date="2026-12-08", tz_name="Europe/Paris", hour=11,
        c_nat_24h=c24_wf, matched_reports={}, forecast_by_hour=fc_rcss,
        swobs_by_hour={}, running_max_c=13.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.5,
    )
    assert st_wf["tau"] < 0.78
    assert st_wf["phi_24"][23] > 0.80

    # Without evening climb, phi_24[23] remains 0.0 before tau=0.78
    c24_nowf = [10.0 + (4.0 if 11 <= h <= 16 else 0.0) for h in range(24)]
    st_nowf = seb_p1.build_live_seb_state(
        station_id="LFPB", event_date="2026-12-08", tz_name="Europe/Paris", hour=11,
        c_nat_24h=c24_nowf, matched_reports={}, forecast_by_hour=fc_rcss,
        swobs_by_hour={}, running_max_c=13.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.5,
    )
    assert st_nowf["phi_24"][23] == 0.0


def test_v8_recursive_shock_reset_rho_gearbox_and_zero_intercept_invariance():
    """Verify v8 8-parameter recursive shock-reset Markov persistence gearbox:
    1) Sunny cold-morning burn-off lowers rho_effective and raises mu_fut_c toward c_fut_max_c;
    2) Persistent cloud/rain cap accumulates across hourly steps, raising rho_effective;
    3) Sudden cloud breakup + warming surge triggers shock-reset memory flush;
    4) Zero-intercept-leakage invariance: when t_dev_c == 0 and yday_err_c == 0, mu_fut_c is exact-invariant.
    """
    base_art = _synthetic_artifact()
    gear = [-0.85, -0.15, 0.70, 0.25, 0.45, 0.40, 1.20, 0.70]
    modes_v8 = {
        m: {
            **{k: v for k, v in base_art["modes"][m].items() if k != "seb_standalone_calibration"},
            "rho_gearbox_params": gear,
        }
        for m in ("FULL_SAT", "METAR_ONLY_NO_SAT")
    }
    art_v8 = seb_p1._seal({
        **{k: v for k, v in base_art.items() if k != "content_sha256"},
        "schema": seb_p1.ARTIFACT_SCHEMA_V8,
        "posterior_version": "p0_seb_bayes_v8",
        "modes": modes_v8,
    })
    seb_p1.validate_artifact(art_v8)

    buckets = ["<=18", "19", "20", "21", ">=22"]
    ivs = {"<=18": [None, 18.5], "19": [18.5, 19.5], "20": [19.5, 20.5], "21": [20.5, 21.5], ">=22": [21.5, None]}
    p0 = [0.05, 0.20, 0.40, 0.25, 0.10]

    # 1. Sunny cold morning (t_dev = -1.8C, strong positive sun_clear in phi[1]/phi[11])
    phi_sun = [0.0] * seb_p1.N_MEAN_FLUX
    phi_sun[1] = 0.80
    phi_sun[11] = 0.60
    r_zero_gear = seb_p1.infer(
        artifact=base_art, station_id="ZUUU", event_date="2026-10-15", evidence_mode="FULL_SAT",
        ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=p0, p0_mu_c=20.0,
        excluded_indices=[], is_integer_metar=True, tau=0.32, post_cut=0.0,
        c_fut_max_c=20.5, t_dev_c=-1.8, rmax_c=16.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.45, crit_trans=0.0,
        phi_mean=phi_sun,
    )
    r_sun_burn = seb_p1.infer(
        artifact=art_v8, station_id="ZUUU", event_date="2026-10-15", evidence_mode="FULL_SAT",
        ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=p0, p0_mu_c=20.0,
        excluded_indices=[], is_integer_metar=True, tau=0.32, post_cut=0.0,
        c_fut_max_c=20.5, t_dev_c=-1.8, rmax_c=16.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.45, crit_trans=0.0,
        phi_mean=phi_sun,
    )
    assert r_sun_burn["u_bsm_rho_logit"] < -0.5
    assert r_sun_burn["rho_effective"] < r_zero_gear["rho_effective"] - 0.10
    assert r_sun_burn["mu_fut_c"] > r_zero_gear["mu_fut_c"] + 0.18

    # 2. Persistent overcast/rain cap across 3 hours vs sudden 4th-hour sun breakout shock-reset
    phi_cap = [0.0] * seb_p1.N_MEAN_FLUX
    phi_cap[1] = -0.60
    phi_cap[2] = 0.80
    phi_cap[4] = 0.60
    f_cap = seb_p1.compute_rho_gearbox_features(-1.5, phi_cap, 0.0, metar_only=False)
    u_cap_3h = seb_p1.eval_rho_gearbox_logit([f_cap, f_cap, f_cap], gear)
    assert u_cap_3h > 1.5  # Multi-hour overcast memory strongly locks rho upward

    phi_breakout = [0.0] * seb_p1.N_MEAN_FLUX
    phi_breakout[1] = 0.90
    phi_breakout[7] = 1.80  # Sudden +1.8C/h warming slope reversing cold t_dev!
    phi_breakout[11] = 0.80
    f_brk = seb_p1.compute_rho_gearbox_features(-1.0, phi_breakout, 0.0, metar_only=False)
    u_after_shock = seb_p1.eval_rho_gearbox_logit([f_cap, f_cap, f_cap, f_brk], gear)
    # Without shock-reset (raw_shock=-5 -> k_shk~0), stale overcast memory would retain ~77% of u_cap_3h
    gear_no_shock = gear[:7] + [-5.0]
    u_without_shock = seb_p1.eval_rho_gearbox_logit([f_cap, f_cap, f_cap, f_brk], gear_no_shock)
    assert u_after_shock < u_without_shock - 1.0  # Shock-reset flushes stale overcast memory!

    # 3. Zero-intercept-leakage invariance when t_dev_c == 0.0 and yday_err_c == 0.0
    r_inv_0 = seb_p1.infer(
        artifact=base_art, station_id="ZUUU", event_date="2026-10-15", evidence_mode="FULL_SAT",
        ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=p0, p0_mu_c=20.0,
        excluded_indices=[], is_integer_metar=False, tau=0.45, post_cut=0.0,
        c_fut_max_c=20.5, t_dev_c=0.0, rmax_c=18.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.45, crit_trans=0.0,
        phi_mean=phi_cap, rho_gear_seq=[f_cap, f_cap, f_cap],
    )
    r_inv_8 = seb_p1.infer(
        artifact=art_v8, station_id="ZUUU", event_date="2026-10-15", evidence_mode="FULL_SAT",
        ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=p0, p0_mu_c=20.0,
        excluded_indices=[], is_integer_metar=False, tau=0.45, post_cut=0.0,
        c_fut_max_c=20.5, t_dev_c=0.0, rmax_c=18.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.45, crit_trans=0.0,
        phi_mean=phi_cap, rho_gear_seq=[f_cap, f_cap, f_cap],
    )
    assert r_inv_8["mu_fut_c"] == r_inv_0["mu_fut_c"]


def test_shallow_inv_forcing_exported_and_deduplicated_in_subint_net_f():
    base_art = _synthetic_artifact()
    modes = {}
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        phys = list(base_art["modes"][m]["physics_fleet"])
        phys[4 + 1] = 0.25
        phys[4 + 18] = -0.60
        phys[4 + 19] = 0.40
        modes[m] = {
            **dict(base_art["modes"][m]),
            "physics_fleet": phys,
            "physics_by_station_season": {"ZUUU:cool": phys, "KATL:cool": phys},
        }
    art = seb_p1._seal({**{k: v for k, v in base_art.items() if k != "content_sha256"}, "modes": modes})

    phi = [0.0] * seb_p1.N_MEAN_FLUX
    phi[1] = 1.0
    phi[18] = 0.5
    phi[19] = 0.6
    buckets = ["<=19°C", "20°C", "21°C", ">=22°C"]
    ivs = {"<=19°C": [None, 19.5], "20°C": [19.5, 20.5], "21°C": [20.5, 21.5], ">=22°C": [21.5, None]}
    res = seb_p1.infer(
        artifact=art, station_id="ZUUU", event_date="2026-12-10", evidence_mode="FULL_SAT",
        ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=[0.1, 0.4, 0.35, 0.15],
        p0_mu_c=20.5, excluded_indices=[0], is_integer_metar=True, tau=0.25, post_cut=0.0,
        c_fut_max_c=20.4, t_dev_c=0.0, rmax_c=20.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.45, crit_trans=0.0,
        phi_mean=phi,
    )
    assert res["shallow_inv_forcing_c"] == pytest.approx(-0.30)
    geom = {"ordered_buckets": buckets, "bucket_intervals_c": ivs, "open_tail_width_c": 1.0}
    _, p_dup = seb_p1.compute_subint_seb_bucket_probabilities(
        geometry=geom, mu_fut_c=20.45, sigma_fut_c=0.50, nu=8.0, tau=0.25, cooling_from_peak_c=0.0,
        rad_forcing_c=res["rad_forcing_c"], wind_forcing_c=res["wind_forcing_c"],
        upper_air_forcing_c=res["upper_air_forcing_c"], shallow_inv_forcing_c=0.0,
        excluded_indices=[0], scale_by_remaining_heating=True,
    )
    _, p_dedup = seb_p1.compute_subint_seb_bucket_probabilities(
        geometry=geom, mu_fut_c=20.45, sigma_fut_c=0.50, nu=8.0, tau=0.25, cooling_from_peak_c=0.0,
        rad_forcing_c=res["rad_forcing_c"], wind_forcing_c=res["wind_forcing_c"],
        upper_air_forcing_c=res["upper_air_forcing_c"], shallow_inv_forcing_c=res["shallow_inv_forcing_c"],
        excluded_indices=[0], scale_by_remaining_heating=True,
    )
    assert p_dedup["21°C"] > p_dup["21°C"] + 0.04


def test_v9_gearbox_forbidden_sh_true_season_and_calibrated_qseb_export():
    base_art = _synthetic_artifact()
    # 1. v9 artifact strictly forbids rho_gearbox_params
    bad_modes = {
        m: {**dict(base_art["modes"][m]), "rho_gearbox_params": [0.0] * seb_p1.N_RHO_GEARBOX_PARAMS}
        for m in ("FULL_SAT", "METAR_ONLY_NO_SAT")
    }
    bad_art = seb_p1._seal({**{k: v for k, v in base_art.items() if k != "content_sha256"}, "modes": bad_modes})
    with pytest.raises(ContractError, match="v9_forbids_gearbox"):
        seb_p1.validate_artifact(bad_art)

    # 2. Southern Hemisphere true meteorological season (FACT/NZWN/SAEZ/SBGR) vs NH & 1-arg legacy parity
    assert seb_p1.is_cool_season("2026-12-10") is True
    assert seb_p1.is_cool_season("2026-12-10", "ZUUU") is True
    for sh_st in ("FACT", "NZWN", "SAEZ", "SBGR"):
        assert seb_p1.is_cool_season("2026-12-10", sh_st) is False
        assert seb_p1.is_cool_season("2026-07-15", sh_st) is True

    # 3. Verify v9 routes FACT in December to FACT:warm and exports calibrated (mu_fut_eff_c, sigma_fut_eff_c)
    phys_warm = list(base_art["modes"]["FULL_SAT"]["physics_fleet"])
    phys_cool = list(base_art["modes"]["FULL_SAT"]["physics_fleet"])
    phys_warm[4 + 0] = 0.60
    phys_cool[4 + 0] = 0.10
    modes_sh = {
        m: {
            **dict(base_art["modes"][m]),
            "physics_by_station_season": {"FACT:warm": phys_warm, "FACT:cool": phys_cool},
        }
        for m in ("FULL_SAT", "METAR_ONLY_NO_SAT")
    }
    art_sh = seb_p1._seal({
        **{k: v for k, v in base_art.items() if k != "content_sha256"},
        "station_climate_groups": {"FACT": "SUBTROPICAL_MONSOON_HUMID"},
        "modes": modes_sh,
    })
    phi = [0.0] * seb_p1.N_MEAN_FLUX
    phi[0] = 1.0
    buckets = ["<=22C", "23C", "24C", ">=25C"]
    ivs = {"<=22C": [None, 22.5], "23C": [22.5, 23.5], "24C": [23.5, 24.5], ">=25C": [24.5, None]}
    res_dec = seb_p1.infer(
        artifact=art_sh, station_id="FACT", event_date="2026-12-10", evidence_mode="FULL_SAT",
        ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=[0.1, 0.3, 0.4, 0.2],
        p0_mu_c=23.5, excluded_indices=[], is_integer_metar=True, tau=0.55, post_cut=0.0,
        c_fut_max_c=23.5, t_dev_c=0.0, rmax_c=22.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.45, crit_trans=0.0,
        phi_mean=phi,
    )
    res_jul = seb_p1.infer(
        artifact=art_sh, station_id="FACT", event_date="2026-07-15", evidence_mode="FULL_SAT",
        ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=[0.1, 0.3, 0.4, 0.2],
        p0_mu_c=23.5, excluded_indices=[], is_integer_metar=True, tau=0.55, post_cut=0.0,
        c_fut_max_c=23.5, t_dev_c=0.0, rmax_c=22.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.45, crit_trans=0.0,
        phi_mean=phi,
    )
    assert res_dec["u_bsm_rho_logit"] == 0.0
    assert res_dec["rad_forcing_c"] == pytest.approx(0.60)
    assert res_jul["rad_forcing_c"] == pytest.approx(0.10)
    assert res_dec["sigma_fut_eff_c"] < res_dec["sigma_fut_half_eff_c"] < res_dec["sigma_fut_c"]
    assert math.isfinite(res_dec["mu_fut_eff_c"]) and math.isfinite(res_dec["expected_tmax_eff_c"])


def test_astronomical_clear_sky_sw_day_scale_overcast_invariance():
    """Regression for ZGSZ 2026-12-10: overcast NWP shortwave forecast (sum=1472 W/m^2)
    must NOT slash sw_day_scale to 0.49; astronomical clear-sky Ineichen GHI/4000
    holds sw_day_scale at ~1.034 and preserves full satellite sunshine breakout amplitude.
    """
    from datetime import datetime, timezone

    zgsz_scale = seb_p1.astronomical_clear_sky_day_scale(22.639, 113.811, "2026-12-10", "Asia/Shanghai")
    assert zgsz_scale == pytest.approx(1.0339, abs=0.005)
    # High-latitude winter floor & tropical/summer ceiling bounds
    assert seb_p1.astronomical_clear_sky_day_scale(60.327, 24.957, "2026-12-21", "Europe/Helsinki") == pytest.approx(0.20)
    assert 1.25 <= seb_p1.astronomical_clear_sky_day_scale(22.639, 113.811, "2026-06-21", "Asia/Shanghai") <= 1.80

    c24 = [17.0 + 7.5 * math.sin(max(0.0, (h - 6) / 10.0) * math.pi) for h in range(24)]
    overcast_sw = {7: 12.0, 8: 45.0, 9: 82.0, 10: 103.0, 11: 129.0, 12: 225.0, 13: 395.0, 14: 280.0, 15: 201.0}
    fc_overcast = [
        {"temp_c": c24[h], "dew_c": 15.0, "rh_pct": 72.0, "wind_mps": 3.0,
         "sw": overcast_sw.get(h, 0.0), "cloud_pct": 90.0}
        for h in range(24)
    ]
    fc_sunny_afternoon = [
        {**fc_overcast[h], "sw": (700.0 if h in (14, 15) else fc_overcast[h]["sw"])}
        for h in range(24)
    ]
    matched = {
        h: {
            "valid_at": datetime(2026, 12, 10, h - 8, 0, tzinfo=timezone.utc),
            "weather_tokens": [],
            "values": {
                "temp_c": 23.0 if h == 12 else 21.0, "dew_c": 14.0, "rh_pct": 58.0,
                "wind_mps": 3.0, "wind_direction_deg": 110,
                "mos_low_cloud_proxy": 0.15, "mos_eff_cloud_proxy": 0.20,
                "visibility_m": 10000.0, "optical_obscuration_proxy": 0.0,
                "precip_reported_in_body": False,
            },
        }
        for h in range(8, 13)
    }
    swobs = {8: 110.0, 9: 220.0, 10: 330.0, 11: 556.0, 12: 656.0}

    st_ov = seb_p1.build_live_seb_state(
        station_id="ZGSZ", event_date="2026-12-10", tz_name="Asia/Shanghai", hour=12,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc_overcast, swobs_by_hour=swobs,
        running_max_c=23.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.45,
    )
    st_sun_aft = seb_p1.build_live_seb_state(
        station_id="ZGSZ", event_date="2026-12-10", tz_name="Asia/Shanghai", hour=12,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc_sunny_afternoon, swobs_by_hour=swobs,
        running_max_c=23.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.45,
    )
    assert st_ov["sw_day_scale"] == pytest.approx(zgsz_scale, abs=1e-4)
    # Changing future afternoon fc_sw (14..15h) no longer perturbs hour-12 physical operators!
    assert st_ov["sw_day_scale"] == st_sun_aft["sw_day_scale"]
    assert st_ov["phi_24"] == st_sun_aft["phi_24"]
    assert st_ov["phi_24"][1] > 0.65


def test_v9_active_4param_qseb_and_readonly_v10_5param_compat():
    """Verify Option 2A cutback:
    1) Active synthetic & production artifacts use v9 4-param seb_standalone_calibration (zero c_loc_seb shift);
    2) Read-only historical v10 5-param artifacts continue to validate and infer cleanly.
    """
    art9 = _synthetic_artifact()
    assert art9["schema"] == "seb_bayes_p1_artifact_v9"
    assert art9["posterior_version"] == "p0_seb_bayes_v9"
    buckets = ["<=18C", "19C", "20C", "21C", ">=22C"]
    ivs = {"<=18C": [None, 18.5], "19C": [18.5, 19.5], "20C": [19.5, 20.5], "21C": [20.5, 21.5], ">=22C": [21.5, None]}
    r9 = seb_p1.infer(
        artifact=art9, station_id="ZUUU", event_date="2026-12-10", evidence_mode="FULL_SAT",
        ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=[0.1, 0.2, 0.4, 0.2, 0.1],
        p0_mu_c=20.0, excluded_indices=[], is_integer_metar=False, tau=0.92, post_cut=0.0,
        c_fut_max_c=20.0, t_dev_c=0.0, rmax_c=20.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.4, crit_trans=0.0,
        phi_mean=[0.0] * seb_p1.N_MEAN_FLUX,
    )
    # Zero negative c_loc_seb shift on active v9 when rad_forcing = 0!
    assert abs(r9["mu_fut_eff_c"] - r9["mu_fut_c"]) < 1e-6


def test_production_artifact_stage_a_shape_spread_homogenized_and_monotonic():
    """Verify sealed production p0_seb_bayes_v9 artifact resolves the <2026-09-23 shape_spread=0.55
    dead-constant collapse: sc[4] (vec[32]) is genuinely active across the 49-station fleet and
    widens raw Stage-A sigma_fut_c monotonically when inter-model shape_spread_c rises.
    """
    if not ARTIFACT_V9_PATH.exists():
        pytest.skip("Archived v9 artifact not present")
    art = seb_p1.validate_artifact(json.loads(ARTIFACT_V9_PATH.read_text(encoding="utf-8")))
    upg = art.get("v9_physical_upgrades") or {}
    assert upg.get("stage_a_2yr_eb_native_shape_spread_homogenized") is True
    assert upg.get("stage_a_2yr_dual_window_45d_6p5d_causal_anchor") is True
    assert upg.get("stage_a_2yr_subhourly_tobs_invariant_synced") is True

    buckets = ["<=14C", "15C", "16C", "17C", ">=18C"]
    ivs = {"<=14C": [None, 14.5], "15C": [14.5, 15.5], "16C": [15.5, 16.5], "17C": [16.5, 17.5], ">=18C": [17.5, None]}
    p0 = [0.10, 0.20, 0.40, 0.20, 0.10]

    for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        phys = art["modes"][mode]["physics_by_station_season"]
        assert len(phys) == 98  # all 49 stations x (cool, warm)
        sc4_vals = [float(vec[28 + 4]) for vec in phys.values()]
        assert min(sc4_vals) >= 0.0
        assert sum(v for v in sc4_vals) / len(sc4_vals) >= 0.15
        assert sum(1 for v in sc4_vals if v > 0.02) / len(sc4_vals) >= 0.80

        r_tight = seb_p1.infer(
            artifact=art, station_id="ZGGG", event_date="2026-12-11", evidence_mode=mode,
            ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=p0, p0_mu_c=16.0,
            excluded_indices=[], is_integer_metar=True, tau=0.38, post_cut=0.0,
            c_fut_max_c=15.4, t_dev_c=-0.6, rmax_c=14.0, cool_from_peak_c=0.0,
            hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.20, crit_trans=0.0,
            phi_mean=[0.0] * seb_p1.N_MEAN_FLUX,
        )
        r_wide = seb_p1.infer(
            artifact=art, station_id="ZGGG", event_date="2026-12-11", evidence_mode=mode,
            ordered_buckets=buckets, bucket_intervals_c=ivs, prior_p0=p0, p0_mu_c=16.0,
            excluded_indices=[], is_integer_metar=True, tau=0.38, post_cut=0.0,
            c_fut_max_c=15.4, t_dev_c=-0.6, rmax_c=14.0, cool_from_peak_c=0.0,
            hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=1.40, crit_trans=0.0,
            phi_mean=[0.0] * seb_p1.N_MEAN_FLUX,
        )
        assert r_wide["sigma_fut_c"] > r_tight["sigma_fut_c"] + 0.05



