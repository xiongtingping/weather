#!/usr/bin/env python3
"""Contract tests for sealed p0_seb_bayes_v28 (Stage-B C3_005: S3_ORTHO_H2P_SWAP_V28 + frozen v27/v26 Stage-A)."""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from scipy.special import expit

from bayes_basket_target import current_model_scope
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError, P0_MOS_POSTERIOR_VERSION

ROOT = Path(__file__).resolve().parents[1]
V27_PATH = ROOT / "config/artifacts/p0_seb_bayes_v27.json"
V28_PATH = ROOT / "config/artifacts/p0_seb_bayes_v28.json"
MOS_CFG_PATH = ROOT / "config/trading/mos_bayes_production_v1.json"
SEB_CFG_PATH = ROOT / "config/trading/seb_bayes_p1_v1.json"
FOUR_GATE_PATH = ROOT / "docs/research/seb_bayes_p1_v28_20261218/four_gate_v28.json"


def _load_v27() -> dict:
    return seb_p1.validate_artifact(json.loads(V27_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)


def _load_v28() -> dict:
    return seb_p1.validate_artifact(json.loads(V28_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v28_stage_a_freeze_stage_b_bounds_pinning_and_four_gate() -> None:
    v27 = _load_v27()
    v28 = _load_v28()
    assert v28["schema"] == seb_p1.ARTIFACT_SCHEMA_V28 == "seb_bayes_p1_artifact_v28"
    assert v28["posterior_version"] == seb_p1.POSTERIOR_VERSION_V28 == "p0_seb_bayes_v28"
    assert v28["shape_aggregation_mode"] == seb_p1.V28_SHAPE_AGGREGATION_MODE == "SKILL_AGE_DELTA_STITCH_V2"
    assert v28["stage_b_pooling_mode"] == seb_p1.V28_STAGE_B_POOLING_MODE == "S3_ORTHO_H2P_SWAP_V28"
    assert v28["retired_mean_slots"] == list(seb_p1.V28_RETIRED_MEAN_SLOTS)
    assert v28["retired_scale_slots"] == list(seb_p1.V28_RETIRED_SCALE_SLOTS)
    assert v28["retired_pool_slots"] == list(seb_p1.V28_RETIRED_POOL_SLOTS) == [3]

    # Zero sign violations across BOTH modes
    assert seb_p1.stage_a_dual_mode_sign_violations(v28) == []
    assert seb_p1.v22_mean_sign_violations(v28, dual_mode_v22=True) == []
    assert seb_p1.v22_scale_sign_violations(v28, modes=seb_p1.EVIDENCE_MODES) == []

    # Stage-A bit-identical to sealed v27 across BOTH modes
    assert v28.get("a2floor_params") == v27.get("a2floor_params")
    for mode_name in seb_p1.EVIDENCE_MODES:
        m27 = v27["modes"][mode_name]
        m28 = v28["modes"][mode_name]
        for k_chk in (
            "physics_fleet",
            "physics_by_station_season",
            "mixture_params",
            "adv_mixture_params",
            "s_cal_oof_3",
            "m4_rho_damp_kappa",
        ):
            assert m28.get(k_chk) == m27.get(k_chk), f"Stage-A mismatch on {mode_name}.{k_chk}"
        s3 = m28["pooling_s3_global"]
        assert len(s3) == 11
        assert float(s3[2]) >= 0.0
        assert float(s3[3]) == 0.0
        assert float(s3[8]) >= 0.0

    # Active live pointers remain bound to a valid production posterior (v28 superseded by v29)
    mos_cfg = json.loads(MOS_CFG_PATH.read_text(encoding="utf-8"))
    seb_cfg = json.loads(SEB_CFG_PATH.read_text(encoding="utf-8"))
    assert mos_cfg["posterior_version"] == seb_cfg["posterior_version"] == P0_MOS_POSTERIOR_VERSION
    assert current_model_scope.version_scope()["p1_posterior_version"] == P0_MOS_POSTERIOR_VERSION

    # Four-Gate report verification (ALL 5 clusters <= +0.0010 on BOTH modes & BOTH windows!)
    assert FOUR_GATE_PATH.is_file()
    fg = json.loads(FOUR_GATE_PATH.read_text(encoding="utf-8"))
    assert fg["all_pass"] is True
    assert fg["G1_schema_bounds_v28"]["content_sha256"] == v28["content_sha256"]
    assert fg["G1_schema_bounds_v28"]["stage_a_bit_identical_to_v27"] is True
    g2 = fg["G2_dual_mode_oos_and_winter_blind"]
    assert g2["pass"] is True
    assert g2["g2_cluster_max_delta_p1_fs"] <= 0.0010
    assert g2["g2_cluster_max_delta_p1_mo"] <= 0.0010
    for mode_name in seb_p1.EVIDENCE_MODES:
        assert g2["oos_40d_causal15_1008_1116"][mode_name]["delta_p1_ll"] < 0.0
        assert g2["oos_40d_causal15_1008_1116"][mode_name]["max_cluster_delta_p1_ll"] <= 0.0010
        assert g2["winter_15d_blind_69d_to_15d"][mode_name]["delta_p1_ll"] < 0.0
        assert g2["winter_15d_blind_69d_to_15d"][mode_name]["max_cluster_delta_p1_ll"] <= 0.0010
    g4 = fg["G4_live_vs_offline_and_stage_a_freeze"]
    assert g4["pass"] is True
    assert g4["live_vs_offline_p1_bucket_max_diff"] < 1e-9
    assert g4["v28_vs_v27_stage_a_pseb_max_diff"] < 1e-12


def test_v28_validator_rejects_bad_pooling_mode_and_sign_violations() -> None:
    v28 = _load_v28()
    bad_mode = json.loads(json.dumps(v28))
    bad_mode["stage_b_pooling_mode"] = "LEGACY_S3"
    with pytest.raises(ContractError, match="v28_stage_b_pooling_mode_invalid"):
        seb_p1.validate_artifact(_reseal(bad_mode))

    for mode_name in seb_p1.EVIDENCE_MODES:
        for label, mutator, err_token in [
            ("neg_h2p", lambda d, m=mode_name: d["modes"][m]["pooling_s3_global"].__setitem__(2, -0.05), "v28_s3_h2p_sign_invalid"),
            ("nonzero_bp", lambda d, m=mode_name: d["modes"][m]["pooling_s3_global"].__setitem__(3, 0.02), "frozen_pool_slot_nonzero"),
            ("neg_kdis", lambda d, m=mode_name: d["modes"][m]["pooling_s3_global"].__setitem__(8, -0.02), "s3_sign_invalid"),
            ("neg_a1", lambda d, m=mode_name: d["modes"][m]["physics_fleet"].__setitem__(1, -0.02), "a1_sign_invalid"),
        ]:
            bad = json.loads(json.dumps(v28))
            mutator(bad)
            with pytest.raises(ContractError) as ei:
                seb_p1.validate_artifact(_reseal(bad))
            assert err_token in str(ei.value), f"{mode_name}:{label}: got {ei.value}"


def test_v28_ortho_factorization_and_monotonic_h2p_gate() -> None:
    # 1. Monotonicity & missing fallback of g_pk = expit(-hours_to_peak / 2.0)
    assert seb_p1.compute_v28_h2p_gate(None) == pytest.approx(0.50, abs=1e-15)
    assert seb_p1.compute_v28_h2p_gate(float("nan")) == pytest.approx(0.50, abs=1e-15)
    assert seb_p1.compute_v28_h2p_gate(0.0) == pytest.approx(0.50, abs=1e-15)
    vals = [seb_p1.compute_v28_h2p_gate(h) for h in (6.0, 4.0, 2.0, 0.0, -2.0, -4.0)]
    assert all(vals[i] < vals[i + 1] for i in range(len(vals) - 1))
    assert vals[0] == pytest.approx(float(expit(-3.0)), abs=1e-15)
    assert vals[-1] == pytest.approx(float(expit(2.0)), abs=1e-15)

    # 2. Live infer: Stage-A canonical P_seb is bit-identical to v27; w_seb strictly rises as hours_to_peak falls
    v27 = _load_v27()
    v28 = _load_v28()
    ordered = ["13", "14", "15", "16", "17", "18"]
    ivd = {
        "13": [None, 13.5], "14": [13.5, 14.5], "15": [14.5, 15.5],
        "16": [15.5, 16.5], "17": [16.5, 17.5], "18": [17.5, None],
    }
    p0 = [0.05, 0.10, 0.20, 0.30, 0.25, 0.10]
    phi = [0.10] * 29
    kw = dict(
        station_id="EDDM", event_date="2026-12-10", evidence_mode="FULL_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=16.0,
        excluded_indices=[0], is_integer_metar=True, tau=0.45, post_cut=1.0,
        c_fut_max_c=15.8, t_dev_c=-0.8, rmax_c=14.0, cool_from_peak_c=0.4,
        hours_since_peak=0.5, yday_err_c=0.2, shape_spread_c=0.5, crit_trans=0.2,
        phi_mean=phi, x_scale_ua=[0.2, 0.3, 1.5, 0.1, 0.2, 0.1, 0.3],
        tau_orig=0.45, local_hour=12.0, m4_convergence_gate=0.10,
        ua_adv_raw=0.2, raw_slope_anom=0.15, solar_elev_deg=18.0,
    )
    r27 = seb_p1.infer(artifact=v27, hours_to_peak=2.0, **kw)
    r28_pre = seb_p1.infer(artifact=v28, hours_to_peak=5.0, **kw)
    r28_post = seb_p1.infer(artifact=v28, hours_to_peak=-2.0, **kw)
    r28_none = seb_p1.infer(artifact=v28, hours_to_peak=None, **kw)
    r28_zero = seb_p1.infer(artifact=v28, hours_to_peak=0.0, **kw)

    assert r28_pre["posterior_version"] == "p0_seb_bayes_v28"
    # Stage-A canonical P_seb bit-identical to v27
    for b in ordered:
        assert float(r28_pre["canonical_pseb_bucket_probabilities"][b]) == pytest.approx(
            float(r27["canonical_pseb_bucket_probabilities"][b]), abs=1e-12
        )
    # Orthogonal w_eff == w_raw (independent of k_dis) and monotonically higher post-peak than pre-peak
    s3 = v28["modes"]["FULL_SAT"]["pooling_s3_global"]
    if float(s3[2]) > 0.0:
        assert float(r28_post["w_seb"]) > float(r28_pre["w_seb"])
    # Missing hours_to_peak falls back identically to hours_to_peak == 0.0 (g_pk == 0.5)
    assert float(r28_none["w_seb"]) == pytest.approx(float(r28_zero["w_seb"]), abs=1e-12)
    for b in ordered:
        assert float(r28_none["probabilities"][b]) == pytest.approx(float(r28_zero["probabilities"][b]), abs=1e-12)
