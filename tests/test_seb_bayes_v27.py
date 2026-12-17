#!/usr/bin/env python3
"""Contract tests for sealed p0_seb_bayes_v27 (Plan B: SKILL_AGE_DELTA_STITCH_V2 + KLAX HRRR + Stage-B S3 refit)."""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import mos_native_shape as N
from bayes_basket_target import noaa_conus_archive as CONUS
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError, P0_MOS_POSTERIOR_VERSION
from bayes_basket_target.physical_increment_evidence import sealed
from bayes_basket_target.regional_point_lane import SYSTEM_IDS
from scripts import seb_bsm_board as board

ROOT = Path(__file__).resolve().parents[1]
V26_PATH = ROOT / "config/artifacts/p0_seb_bayes_v26.json"
V27_PATH = ROOT / "config/artifacts/p0_seb_bayes_v27.json"
MOS_CFG_PATH = ROOT / "config/trading/mos_bayes_production_v1.json"
SEB_CFG_PATH = ROOT / "config/trading/seb_bayes_p1_v1.json"
FOUR_GATE_PATH = ROOT / "docs/research/seb_bayes_p1_v27_20261217/four_gate_v27.json"


def _load_v26() -> dict:
    return seb_p1.validate_artifact(json.loads(V26_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)


def _load_v27() -> dict:
    return seb_p1.validate_artifact(json.loads(V27_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v27_stage_a_freeze_stage_b_bounds_pinning_and_four_gate() -> None:
    v26 = _load_v26()
    v27 = _load_v27()
    assert v27["schema"] == seb_p1.ARTIFACT_SCHEMA_V27 == "seb_bayes_p1_artifact_v27"
    assert v27["posterior_version"] == seb_p1.POSTERIOR_VERSION_V27 == P0_MOS_POSTERIOR_VERSION == "p0_seb_bayes_v27"
    assert v27["shape_aggregation_mode"] == N.SHAPE_AGGREGATION_DELTA_STITCH_V2 == "SKILL_AGE_DELTA_STITCH_V2"
    assert v27["retired_mean_slots"] == list(seb_p1.V27_RETIRED_MEAN_SLOTS)
    assert v27["retired_scale_slots"] == list(seb_p1.V27_RETIRED_SCALE_SLOTS)
    assert v27["retired_pool_slots"] == list(seb_p1.V27_RETIRED_POOL_SLOTS) == [3]

    # Zero sign violations across BOTH modes
    assert seb_p1.stage_a_dual_mode_sign_violations(v27) == []
    assert seb_p1.v22_mean_sign_violations(v27, dual_mode_v22=True) == []
    assert seb_p1.v22_scale_sign_violations(v27, modes=seb_p1.EVIDENCE_MODES) == []

    # Stage-A bit-identical to sealed v26 across BOTH modes
    assert v27.get("a2floor_params") == v26.get("a2floor_params")
    for mode_name in seb_p1.EVIDENCE_MODES:
        m26 = v26["modes"][mode_name]
        m27 = v27["modes"][mode_name]
        for k_chk in (
            "physics_fleet",
            "physics_by_station_season",
            "mixture_params",
            "adv_mixture_params",
            "s_cal_oof_3",
            "m4_rho_damp_kappa",
        ):
            assert m27.get(k_chk) == m26.get(k_chk), f"Stage-A mismatch on {mode_name}.{k_chk}"
        s3 = m27["pooling_s3_global"]
        assert len(s3) == 11
        assert float(s3[3]) == 0.0
        assert float(s3[8]) >= 0.0

    # Production config pinning
    mos_cfg = json.loads(MOS_CFG_PATH.read_text(encoding="utf-8"))
    assert mos_cfg["posterior_version"] == "p0_seb_bayes_v27"
    assert mos_cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v27.json"
    assert mos_cfg["seb_artifact_content_sha256"] == v27["content_sha256"]
    seb_cfg = json.loads(SEB_CFG_PATH.read_text(encoding="utf-8"))
    assert seb_cfg["posterior_version"] == "p0_seb_bayes_v27"
    assert seb_cfg["artifact_path"] == "config/artifacts/p0_seb_bayes_v27.json"
    assert seb_cfg["artifact_content_sha256"] == v27["content_sha256"]

    # Four-Gate report verification
    assert FOUR_GATE_PATH.is_file()
    fg = json.loads(FOUR_GATE_PATH.read_text(encoding="utf-8"))
    assert fg["all_pass"] is True
    assert fg["G1_schema_bounds_v27"]["content_sha256"] == v27["content_sha256"]
    assert fg["G1_schema_bounds_v27"]["stage_a_bit_identical_to_v26"] is True
    fixes = fg["G1_schema_bounds_v27"]["production_same_source_fixes"]
    assert "Bug_A_predawn_cold_front_cap" in fixes and "Bug_B_s5a_materialization_closure" in fixes
    g2 = fg["G2_dual_mode_oos_and_winter_blind"]
    assert g2["g2_cluster_max_delta_p1_fs"] <= 0.0010
    assert g2["oos_40d_causal15_1008_1116"]["FULL_SAT"]["max_cluster_delta_p1_ll"] <= 0.0010
    assert g2["oos_40d_causal15_1008_1116"]["METAR_ONLY_NO_SAT"]["max_cluster_delta_p1_ll"] <= 0.0010
    assert g2["winter_15d_blind_69d_to_15d"]["FULL_SAT"]["max_cluster_delta_p1_ll"] <= 0.0010
    assert g2["winter_15d_blind_69d_to_15d"]["METAR_ONLY_NO_SAT"]["delta_p1_ll"] < 0.0
    assert g2["g2_cluster_mo_win15_waiver"]["approved_by_user"] is True
    g4 = fg["G4_live_vs_offline_and_conservation"]
    assert g4["pass"] is True
    assert g4["shape_v2_prod_vs_offline_max_err"] < 1e-9
    assert g4["extract_from_conn_vs_from_runs_max_err"] < 1e-12
    assert g4["live_vs_offline_p1_bucket_max_diff"] < 1e-9
    assert g4["FULL_SAT"]["max_lane_err"] < 1e-10
    assert g4["FULL_SAT"]["max_wf_err"] < 1e-10
    assert g4["METAR_ONLY_NO_SAT"]["max_lane_err"] < 1e-10
    assert g4["METAR_ONLY_NO_SAT"]["max_wf_err"] < 1e-10


def test_v27_validator_rejects_bad_shape_mode_and_sign_violations() -> None:
    v27 = _load_v27()
    bad_shape = json.loads(json.dumps(v27))
    bad_shape["shape_aggregation_mode"] = N.SHAPE_AGGREGATION_SKILL_AGE
    with pytest.raises(ContractError, match="v27_shape_aggregation_mode_invalid"):
        seb_p1.validate_artifact(_reseal(bad_shape))

    for mode_name in seb_p1.EVIDENCE_MODES:
        for label, mutator, err_token in [
            ("nonzero_bp", lambda d, m=mode_name: d["modes"][m]["pooling_s3_global"].__setitem__(3, 0.02), "frozen_pool_slot_nonzero"),
            ("neg_kdis", lambda d, m=mode_name: d["modes"][m]["pooling_s3_global"].__setitem__(8, -0.02), "s3_sign_invalid"),
            ("neg_a1", lambda d, m=mode_name: d["modes"][m]["physics_fleet"].__setitem__(1, -0.02), "a1_sign_invalid"),
        ]:
            bad = json.loads(json.dumps(v27))
            mutator(bad)
            with pytest.raises(ContractError) as ei:
                seb_p1.validate_artifact(_reseal(bad))
            assert err_token in str(ei.value), f"{mode_name}:{label}: got {ei.value}"


def test_klax_hrrr_readmitted_and_uses_fleet_skill_fallback() -> None:
    hrrr_stations = {s[0]: s for s in CONUS.CAPTURE_STATIONS["HRRR"]}
    nbm_stations = {s[0]: s for s in CONUS.CAPTURE_STATIONS["NBM"]}
    assert "KLAX" in hrrr_stations
    assert set(hrrr_stations.keys()) == set(nbm_stations.keys())
    st_id, lat, lon, tz_name = hrrr_stations["KLAX"]
    assert st_id == "KLAX" and tz_name == "America/Los_Angeles"
    assert 33.9 < lat < 34.0 and -118.5 < lon < -118.3

    # Skill table untouched: KLAX/HRRR falls back cleanly to fleet["HRRR"]
    skill = N.load_shape_skill_mae()
    assert skill is not None
    assert "HRRR" in skill["fleet"]
    klax_mae = N._skill_mae_for(skill, "KLAX", "HRRR")
    assert klax_mae == pytest.approx(max(float(skill["fleet"]["HRRR"]), N.SHAPE_MAE_FLOOR_C), abs=1e-12)


def test_v27_shape_v2_s4b_s1b_s5a_and_g4_conservation_with_v26_stage_a_identity() -> None:
    v26 = _load_v26()
    v27 = _load_v27()

    # Check S4b + S1b + S5A directly
    day = "2026-10-10"
    cut = day + "T10:10:00Z"
    now = day + "T10:12:00Z"

    def _mk_json(hours, fn):
        return json.dumps({
            (datetime.fromisoformat(f"{day}T00:00:00+00:00") + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ"): round(float(fn(h)), 4)
            for h in hours
        }, sort_keys=True)

    runs = [
        {
            "station_id": "KLAX", "target_local_date": day,
            "ensemble_system_id": SYSTEM_IDS["HRRR"],
            "run_init_utc": day + "T06:00:00Z", "knowable_at_utc": day + "T08:00:00Z",
            "hourly_c_json": _mk_json(range(7, 24), lambda h: 24.0 - 5.0 * 0.5 * (1.0 - math.cos((h - 13.0) * math.pi / 12.0))),
            "content_sha256": "a" * 64,
        },
        {
            "station_id": "KLAX", "target_local_date": day,
            "ensemble_system_id": SYSTEM_IDS["IFS_HRES"],
            "run_init_utc": day + "T06:00:00Z", "knowable_at_utc": day + "T09:00:00Z",
            "hourly_c_json": _mk_json(range(0, 25, 3), lambda h: 23.0 - 7.0 * 0.5 * (1.0 - math.cos((h - 16.0) * math.pi / 12.0))),
            "content_sha256": "b" * 64,
        },
    ]
    skill = N.load_shape_skill_mae()
    doc = N.build_native_shape_from_runs(
        runs, station_id="KLAX", event_date=day, settlement_timezone="UTC",
        as_of_utc=cut, computed_at_utc=now, skill_mae=skill,
    )
    assert doc["shape_aggregation_mode"] == N.SHAPE_AGGREGATION_DELTA_STITCH_V2
    assert -3.0 <= max(doc["shape_c_24"]) < 0.0
    assert all(v <= 1e-9 for v in doc["shape_c_24"])
    N.validate_native_shape_doc(
        doc, station_id="KLAX", event_date=day, settlement_timezone="UTC",
        as_of_utc=cut, computed_at_utc=now,
    )

    # Check G4 exact 6-channel waterfall conservation & Stage-A P_seb identity vs v26
    ordered = ["13", "14", "15", "16", "17", "18"]
    ivd = {
        "13": [None, 13.5], "14": [13.5, 14.5], "15": [14.5, 15.5],
        "16": [15.5, 16.5], "17": [16.5, 17.5], "18": [17.5, None],
    }
    geom = seb_p1.finite_geometry(ordered, ivd)
    p0 = [0.05, 0.10, 0.20, 0.30, 0.25, 0.10]
    phi = [0.15] * 29
    phi[5], phi[6], phi[9], phi[16], phi[26], phi[27] = 0.65, 0.40, 0.35, 0.25, 0.30, 0.40

    for st in ("KLAX", "EDDM", "ZUCK", "RJTT"):
        for mode_name in seb_p1.EVIDENCE_MODES:
            kw = dict(
                station_id=st, event_date="2026-12-10", evidence_mode=mode_name,
                ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=16.0,
                excluded_indices=[0], is_integer_metar=(st in ("EDDM", "ZUCK", "RJTT")),
                tau=0.55, post_cut=1.5, c_fut_max_c=15.9, t_dev_c=-0.6, rmax_c=14.0,
                cool_from_peak_c=0.75, hours_since_peak=0.8, yday_err_c=0.4,
                shape_spread_c=0.6, crit_trans=0.3, phi_mean=phi,
                x_scale_ua=[0.2, 0.3, 1.5, 0.1, 0.2, 0.1, 0.3],
                tau_orig=0.55, local_hour=13.0,
                m4_convergence_gate=(0.15 if mode_name == "FULL_SAT" else 0.0),
                ua_adv_raw=0.4, raw_slope_anom=0.22, solar_elev_deg=8.0,
            )
            r26 = seb_p1.infer(artifact=v26, **kw)
            r27 = seb_p1.infer(artifact=v27, **kw)
            assert r27["posterior_version"] == "p0_seb_bayes_v27"
            # Stage-A outputs (mu_fut, sigma_fut_eff, pi_adv, canonical P_seb) MUST be bit-identical to v26!
            assert float(r27["mu_fut_c"]) == pytest.approx(float(r26["mu_fut_c"]), abs=1e-12)
            assert float(r27["sigma_fut_eff_c"]) == pytest.approx(float(r26["sigma_fut_eff_c"]), abs=1e-12)
            assert float(r27["mixture_pi_adv"]) == pytest.approx(float(r26["mixture_pi_adv"]), abs=1e-12)
            for b in ordered:
                assert float(r27["canonical_pseb_bucket_probabilities"][b]) == pytest.approx(
                    float(r26["canonical_pseb_bucket_probabilities"][b]), abs=1e-12
                )
            # Exact 6-channel waterfall conservation < 1e-9
            md = v27["modes"][mode_name]
            params = md["physics_by_station_season"][f"{st}:cool"]
            phi_p = seb_p1.v26_purify_phi(phi, st, metar_only=(mode_name == "METAR_ONLY_NO_SAT"))
            tdev_eff = -0.6 + seb_p1.compute_v22_midday_rebound_c(
                tau_orig=0.55, cool=0.75, hrs=0.8, is_integer_metar=(st in ("EDDM", "ZUCK", "RJTT"))
            )
            ch = board._compute_t8_channels(
                phi=phi_p, th=params[4:33], rho_eff=float(r27["rho_effective"]),
                t_dev_eff=tdev_eff, yday_err_c=0.4, b0_rem_c=float(params[3]) * (1.0 - 0.55),
            )
            assert 15.9 + sum(ch.values()) == pytest.approx(float(r27["mu_fut_c"]), abs=3e-5)
            comp = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(
                geometry=geom, mu_lock_c=float(r27["mu_fut_c"]),
                dmu_break_c=float(r27["mixture_dmu_break_c"]), pi_break=float(r27["mixture_pi_break"]),
                dmu_adv_c=float(r27["mixture_dmu_adv_c"]), pi_adv=float(r27["mixture_pi_adv"]),
                sigma_fut_eff_c=float(r27["sigma_fut_eff_c"]), nu=float(r27["nu"]),
                tau=0.55, excluded_indices=r27["excluded_indices"],
                is_integer_metar=(st in ("EDDM", "ZUCK", "RJTT")),
                w_tail=float(r27["a2floor_w_tail"]), loc_tail_c=float(r27["a2floor_loc_c"]),
                sigma_tail_c=float(r27["a2floor_sigma_c"]), nu_tail=float(r27["a2floor_nu"]),
            )
            assert comp is not None
            _, lane_map = comp
            for b in ordered:
                assert lane_map[b] == pytest.approx(r27["canonical_pseb_bucket_probabilities"][b], abs=1e-9)


def test_v27_e2e_materializer_accepts_unrezeroed_delta_stitch_v2_shape(tmp_path: Path, monkeypatch) -> None:
    """End-to-end regression: SKILL_AGE_DELTA_STITCH_V2 with max(shape_c_24) < 0 must NOT trigger
    mos_materializer_p0_centre_mismatch and must pass assert_mos_execution_evidence cleanly."""
    from bayes_basket_target import mos_bayes_materializer as M
    from bayes_basket_target import mos_prefix_acceptance as P
    from bayes_basket_target import mos_production_sources as S
    from bayes_basket_target.mos_increment_likelihood import GEOMETRY_VERSION
    from tests.test_mos_v4_native_shape import _setup_v4_chain, DAY, CUT, NOW, DECISION

    env = _setup_v4_chain(tmp_path, monkeypatch, corrupt_om_temp=True)
    v27 = _load_v27()
    committed = DAY + "T04:01:00Z"

    def _mk_json(hours, fn):
        return json.dumps({
            (datetime.fromisoformat(f"{DAY}T00:00:00+00:00") + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ"): round(float(fn(h)), 4)
            for h in hours
        }, sort_keys=True)

    runs = [
        {
            "station_id": "ZUUU", "target_local_date": DAY,
            "ensemble_system_id": SYSTEM_IDS["GFS_HOURLY"],
            "run_init_utc": DAY + "T06:00:00Z", "knowable_at_utc": DAY + "T09:00:00Z",
            "hourly_c_json": _mk_json(range(7, 24), lambda h: 25.0 - 6.0 * 0.5 * (1.0 - math.cos((h - 13.0) * math.pi / 12.0))),
            "content_sha256": "e" * 64,
        },
        {
            "station_id": "ZUUU", "target_local_date": DAY,
            "ensemble_system_id": SYSTEM_IDS["IFS_HRES"],
            "run_init_utc": DAY + "T06:00:00Z", "knowable_at_utc": DAY + "T09:00:00Z",
            "hourly_c_json": _mk_json(range(0, 25, 3), lambda h: 24.0 - 8.0 * 0.5 * (1.0 - math.cos((h - 16.0) * math.pi / 12.0))),
            "content_sha256": "f" * 64,
        },
    ]
    shape_v2 = N.build_native_shape_from_runs(
        runs, station_id="ZUUU", event_date=DAY, settlement_timezone="UTC",
        as_of_utc=CUT, computed_at_utc=NOW, skill_mae=N.load_shape_skill_mae(),
    )
    assert shape_v2["shape_aggregation_mode"] == N.SHAPE_AGGREGATION_DELTA_STITCH_V2
    assert max(shape_v2["shape_c_24"]) < -0.02  # genuinely unrezeroed!

    # 1) capture_production_scope accepts shape_aggregation_mode='SKILL_AGE_DELTA_STITCH_V2' override
    cap = S.capture_production_scope(
        {
            "schema": S.REQUEST_SCHEMA, "as_of_utc": CUT,
            "model_pair_key": env["full_pair"], "metar_only_model_pair_key": env["mo_pair"],
            "satellite_product": S.NATIVE_PRODUCT,
            "target_db": str(env["target_db"]), "archive_db": str(tmp_path / "unused-archive.db"),
            "allow_network": False, "p0_row": env["row"], "awc_evidence": env["awc"],
            "native_shape_evidence": shape_v2,
            "shape_aggregation_mode": N.SHAPE_AGGREGATION_DELTA_STITCH_V2,
        },
        weather_store=env["ws"], model_store=env["ms"], cache_root=tmp_path / "cache_v27",
    )
    assert cap["state"] == "READY_CANDIDATE", cap
    px = cap["prefix"]
    ref = S.reference_from_envelope(env["root"].to_dict(), committed_at_utc=committed)[0]
    assert px["shape_aggregation_mode"] == N.SHAPE_AGGREGATION_DELTA_STITCH_V2
    assert px["forecast_tmax_c"] == pytest.approx(N.p0_unmasked_mean_c(ref), abs=1e-9)

    # 2) materialize_mos_bayes with v27 artifact & v9 likelihood succeeds & passes execution evidence gate
    mos_v10_art = json.loads((ROOT / "config/artifacts/p0_mos_bayes_v10.json").read_text(encoding="utf-8"))
    v4_entry = {
        "likelihood": {"intercept_c": 0.0, "residual_slope": 0.5, "prior_offset_slope": 0.7, "noise_sd_c": 0.4, "station_sd_scale": 0.6, "t_df": 6.0, "spread_sd_scale": 0.3},
        "hurdle": {"intercept": 0.0, "logit_slope": 1.0, "cool_slope": 0.1, "hours_since_peak_slope": 0.05, "headroom_slope": -0.2, "rem_rise_slope": -0.2},
    }
    v9_art = sealed({
        "schema": M.ARTIFACT_SCHEMA_V9, "model_id": "v9-delta-stitch-test",
        "temperature_reference_mode": N.TEMPERATURE_REFERENCE_MODE_NATIVE,
        "rmax_observation_scope": "ALL_SETTLING_REPORTS_UP_TO_CEILING",
        "shape_aggregation_mode": N.SHAPE_AGGREGATION_SKILL_AGE,
        "yday_err_scale": 0.25,
        "parameters_by_hour": {str(h): v4_entry for h in range(24)},
        "metar_only_parameters_by_hour": {str(h): v4_entry for h in range(24)},
        "station_parameters_by_hour": {},
        "station_metar_only_parameters_by_hour": {},
        "frozen_base_raw_sha256": env["full_src"]["raw_sha256"],
        "frozen_base_content_sha256": env["full_src"]["document_sha256"],
        "metar_only_base_raw_sha256": env["mo_src"]["raw_sha256"],
        "metar_only_base_content_sha256": env["mo_src"]["document_sha256"],
        "geometry_version": GEOMETRY_VERSION,
        "probability_floor": 0.001, "delta_kind": "mos_total",
        "mos_variant": M.MODE, "temperature_unit": "degC",
        "source_audit_content_sha256": "3" * 64,
        "available_at_utc": DAY + "T07:00:00Z",
        "activation": {
            "mode": "explicit_user_override", "charter": 285,
            "authorized_at_utc": DAY + "T06:00:00Z",
            "authorization_text": M.AUTHORIZATION_TEXT,
            "formal_oos_rows": 0,
        },
    })
    proof = sealed({
        "schema": M.HARD_BOUND_SCHEMA, "station_id": "ZUUU", "event_date": DAY,
        "settlement_timezone": "UTC", "p0_root_content_sha256": env["root"].content_sha256,
        "as_of_utc": DECISION, "hard_bound_c": 20.5, "excluded_buckets": ["20"],
        "canonical_bounds_content_sha256": "4" * 64, "canonical_observation_content_sha256": "5" * 64,
    })
    facts = {
        "canonical_observation_event_id": "obs-10", "canonical_observation_sha256": "5" * 64,
        "canonical_observation_committed_at": DAY + "T10:05:00Z", "source_lane": "AWC",
        "report_type": "METAR", "hard_bound_id": "bound-10", "reported_high_c": "20.5",
    }
    px_v9_body = {k: v for k, v in px.items() if k != "content_sha256"}
    px_v9_body["rmax_observation_scope"] = "ALL_SETTLING_REPORTS_UP_TO_CEILING"
    px_v9 = sealed(px_v9_body)

    env_p1 = M.materialize_mos_bayes(
        env["root"], px_v9, v9_art,
        decision_at_utc=DECISION, root_committed_at_utc=committed,
        excluded_buckets=["20"], hard_bound_proof=proof,
        observation_evidence_lineage=facts, seb_artifact=v27,
    )
    assert env_p1.posterior_version == "p0_seb_bayes_v27"
    assert env_p1.lineage["mos_bayes_shape_aggregation_mode"] == N.SHAPE_AGGREGATION_DELTA_STITCH_V2
    rcpt = json.loads(env_p1.lineage["mos_bayes_update_json"])
    assert rcpt["shape_aggregation_mode"] == N.SHAPE_AGGREGATION_DELTA_STITCH_V2
    assert rcpt["forecast_tmax_c"] == pytest.approx(N.p0_unmasked_mean_c(ref), abs=1e-9)
    M.assert_mos_execution_evidence(env_p1.lineage, envelope=env_p1, p0_root=env["root"])
    assert mos_v10_art["shape_aggregation_mode"] == N.SHAPE_AGGREGATION_SKILL_AGE  # untouched!

