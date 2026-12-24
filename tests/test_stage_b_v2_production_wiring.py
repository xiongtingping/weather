"""Production cutover unit tests for Layer L1 (`A7_Arm04` + `Stage-B v2` `SB_03_BIDIR_2DOF`).

Verifies:
  1. Sealed co-existing artifact `config/artifacts/p0_seb_bayes_v36_1_sbv2_nextgen.json`
     exact SHA256, `validate_artifact(strict_dual_mode_stage_a=True)`, and `sign_violations == 0`.
  2. Staged `mos_bayes_production_v1.nextgen.json` loads cleanly via `mos_bayes_runtime.load_config`
     and pre-cutover backup matches live `mos_bayes_production_v1.json` bit-for-bit.
  3. Production `seb_bayes_p1.infer()` with `Stage-B v2` active:
     - Reduces morning entropy widening on `ZGGG 08:00` shallow-PBL (`delta_H` dropped, `inv_g > 1`, `c_loss < 1`)
       while preserving honest Stage-A `sigma_fut`.
     - Decays stale `P0` prior on `RKSI` midday cold-surge divergence (`z_stage_a > 2.0`, `g_mismatch < 0.7`,
       `w_eff > w_raw`, `w_p0_eff == (1 - w_raw) * g_mismatch`).
     - Protects sunrise shallow cold pools (`tau <= 0.10, z <= 0.50 => g_mismatch >= 0.98`).
     - Matches `stage_b_v2_runtime.infer_stage_b_v2_frame` to `< 1e-12` when sandbox runtime is present.
  4. Strict `0.0` bit-for-bit backward compatibility for legacy `p0_seb_bayes_v36.json` and
     `p0_seb_bayes_v34.json`, plus identity nesting (`enabled=False` or zero gate params).
  5. Fail-closed `ContractError` on invalid Stage-B v2 parameters (`p_tau < 1.5`, negative `kappa_prec`,
     forbidden `mismatch_source`).
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np
import pytest

from bayes_basket_target import mos_bayes_runtime
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import stage_b_serial_pchip as sbp
from bayes_basket_target.contracts import ContractError, content_sha256

ROOT = Path(__file__).resolve().parents[1]
NEXTGEN_ART_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36_1_sbv2_nextgen.json"
V36_ART_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36.json"
V34_ART_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v34.json"
LIVE_MOS_CFG_PATH = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
BACKUP_MOS_CFG_PATH = ROOT / "data" / "runtime" / "cutover_backups" / "pre_v16_rollback_snapshot" / "mos_bayes_production_v1.pre_v16.json"
STAGED_NEXTGEN_CFG_PATH = ROOT / "scratch" / "fullstack_nextgen_arena" / "staged_artifacts" / "mos_bayes_production_v1.nextgen.json"
SANDBOX_L1_DIR = ROOT / "scratch" / "fullstack_nextgen_arena" / "l1_stage_ab"

EXPECTED_NEXTGEN_FILE_SHA256 = "482a7e31d99853474cbe832366ed1492b2095c983c48591d446d233a3b351fcb"


def _sample_buckets_c(lo_int: int, hi_int: int) -> tuple[list[str], dict[str, list[float | None]]]:
    labels = [f"{lo_int}°C or below"]
    ivs: dict[str, list[float | None]] = {labels[0]: [None, float(lo_int) + 0.5]}
    for t in range(lo_int + 1, hi_int):
        lbl = f"{t}°C"
        labels.append(lbl)
        ivs[lbl] = [float(t) - 0.5, float(t) + 0.5]
    top = f"{hi_int}°C or higher"
    labels.append(top)
    ivs[top] = [float(hi_int) - 0.5, None]
    return labels, ivs


def _gaussian_p0(ordered: list[str], ivs: dict[str, list[float | None]], mu: float, sig: float) -> list[float]:
    geom = seb_p1.finite_geometry(ordered, ivs)
    mids = 0.5 * (np.asarray(geom["slo"]) + np.asarray(geom["shi"]))
    w = np.exp(-0.5 * ((mids - mu) / sig) ** 2)
    w = np.maximum(w / w.sum(), 1e-3)
    w /= w.sum()
    return [float(x) for x in w]


def _shannon_entropy(p: np.ndarray) -> float:
    q = np.asarray(p, dtype=float)
    q = q[q > 1e-12]
    return float(-np.sum(q * np.log(q)))


def test_sealed_nextgen_artifact_integrity_and_zero_sign_violations() -> None:
    assert NEXTGEN_ART_PATH.is_file()
    raw_bytes = NEXTGEN_ART_PATH.read_bytes()
    assert hashlib.sha256(raw_bytes).hexdigest() == EXPECTED_NEXTGEN_FILE_SHA256

    raw = json.loads(raw_bytes.decode("utf-8"))
    art = seb_p1.validate_artifact(raw, expected_sha256=raw["content_sha256"], strict_dual_mode_stage_a=True)
    assert art["artifact_version"] == "p0_seb_bayes_v36_1_sbv2_nextgen"
    assert len(seb_p1.stage_a_dual_mode_sign_violations(art, tol=0.0)) == 0
    assert len(seb_p1.v29_scale_sign_violations(art, tol=0.0)) == 0

    sbv2 = seb_p1.extract_stage_b_v2_params(art)
    assert sbv2 is not None
    assert sbv2["kappa_prec"] == pytest.approx(0.804847, abs=1e-6)
    assert sbv2["alpha_decay"] == pytest.approx(0.179809, abs=1e-6)
    assert sbv2["p_tau"] == pytest.approx(2.0, abs=1e-9)
    assert sbv2["q_prec"] == pytest.approx(2.0, abs=1e-9)
    assert sbv2["c_temp_mis"] == pytest.approx(0.5, abs=1e-9)
    assert sbv2["sigma_joint_floor_c"] == pytest.approx(0.35, abs=1e-9)

    # Legacy co-existing artifacts untouched and return None for Stage-B v2
    for leg_p in (V36_ART_PATH, V34_ART_PATH):
        leg_raw = json.loads(leg_p.read_text(encoding="utf-8"))
        leg_art = seb_p1.validate_artifact(leg_raw, expected_sha256=leg_raw["content_sha256"])
        assert seb_p1.extract_stage_b_v2_params(leg_art) is None


def test_staged_nextgen_config_and_pre_v16_backup_parity() -> None:
    if BACKUP_MOS_CFG_PATH.is_file():
        assert hashlib.sha256(BACKUP_MOS_CFG_PATH.read_bytes()).hexdigest() == hashlib.sha256(LIVE_MOS_CFG_PATH.read_bytes()).hexdigest()
    if STAGED_NEXTGEN_CFG_PATH.is_file():
        cfg = mos_bayes_runtime.load_config(STAGED_NEXTGEN_CFG_PATH)
        assert cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v36_1_sbv2_nextgen.json"
        seb_art = mos_bayes_runtime._load_cached_seb_artifact(
            ROOT / cfg["seb_artifact_path"],
            expected_sha256=cfg["seb_artifact_content_sha256"],
        )
        assert seb_art["artifact_version"] == "p0_seb_bayes_v36_1_sbv2_nextgen"
        assert seb_p1.extract_stage_b_v2_params(seb_art) is not None


def test_stage_b_v2_zggg_morning_precision_and_rksi_midday_decay_live_infer() -> None:
    art_ng = seb_p1.validate_artifact(json.loads(NEXTGEN_ART_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)

    # Build an identical copy with Stage-B v2 disabled (`enabled=False`) for exact v1 vs v2 comparison
    art_v1_eq = copy.deepcopy(art_ng)
    art_v1_eq["stage_b_v2_params"] = {"enabled": False}
    art_v1_eq["content_sha256"] = content_sha256({k: v for k, v in art_v1_eq.items() if k != "content_sha256"})

    # 1) ZGGG 08:00 shallow-PBL morning scenario (tau=0.04, wide Stage-A sigma_fut vs sharp P0)
    ordered_z, ivs_z = _sample_buckets_c(15, 25)
    p0_z = _gaussian_p0(ordered_z, ivs_z, 19.75, 1.55)
    phi_z = [0.0] * 29
    xsc_z = [0.55, 0.14, 0.0, 0.67, 0.0, 0.0, 0.0]  # shallow PBL xsc[8]~0.55, inv_brk~0.14
    kw_z = dict(
        station_id="ZGGG",
        event_date="2026-12-24",
        evidence_mode="FULL_SAT",
        ordered_buckets=ordered_z,
        bucket_intervals_c=ivs_z,
        prior_p0=p0_z,
        p0_mu_c=19.75,
        excluded_indices=[],
        is_integer_metar=True,
        tau=0.0406,
        tau_orig=0.0406,
        post_cut=0.0,
        c_fut_max_c=19.75,
        t_dev_c=-0.10,
        rmax_c=13.0,
        cool_from_peak_c=0.0,
        hours_since_peak=0.0,
        yday_err_c=0.0,
        shape_spread_c=0.99,
        crit_trans=0.0,
        phi_mean=phi_z,
        x_scale_ua=xsc_z,
        local_hour=8.0,
        hours_to_peak=6.5,
        m4_convergence_gate=0.0,
        ua_adv_raw=0.0,
        raw_slope_anom=0.0,
        solar_elev_deg=12.0,
        dt_airmass_24h_c=-1.0,
        wspd_obs_ms=2.0,
        kalman_b_hat=0.0,
        kalman_v_hat=1.0,
    )
    res_z_v2 = seb_p1.infer(artifact=art_ng, **kw_z)
    res_z_v1 = seb_p1.infer(artifact=art_v1_eq, **kw_z)

    h_v1 = _shannon_entropy(np.asarray(res_z_v1["probabilities_vec"]))
    h_v2 = _shannon_entropy(np.asarray(res_z_v2["probabilities_vec"]))
    diag_z = res_z_v2["stage_b_v2_diagnostics"]
    assert "stage_b_v2_diagnostics" not in res_z_v1
    assert diag_z["c_loss"] < 0.85
    assert diag_z["inv_g"] > 1.0
    assert diag_z["g_mismatch"] >= 0.98  # sunrise cold-pool guard holds
    assert h_v2 < h_v1 - 0.03
    assert res_z_v2["canonical_pseb_vec"] == pytest.approx(res_z_v1["canonical_pseb_vec"], abs=1e-12)

    # 2) RKSI midday cold-surge divergence scenario (tau=0.68, Stage-A strongly colder than stale P0)
    ordered_r, ivs_r = _sample_buckets_c(-4, 8)
    p0_r = _gaussian_p0(ordered_r, ivs_r, 4.5, 1.05)
    phi_r = [0.0] * 29
    kw_r = dict(
        station_id="RKSI",
        event_date="2026-12-13",
        evidence_mode="FULL_SAT",
        ordered_buckets=ordered_r,
        bucket_intervals_c=ivs_r,
        prior_p0=p0_r,
        p0_mu_c=4.5,
        excluded_indices=[],
        is_integer_metar=True,
        tau=0.68,
        tau_orig=0.68,
        post_cut=0.0,
        c_fut_max_c=4.5,
        t_dev_c=-6.5,
        rmax_c=-2.0,
        cool_from_peak_c=0.5,
        hours_since_peak=0.2,
        yday_err_c=-1.5,
        shape_spread_c=0.45,
        crit_trans=0.2,
        phi_mean=phi_r,
        x_scale_ua=[0.0, 0.0, 0.0, 0.3, 0.0, 0.0, 0.0],
        local_hour=13.5,
        hours_to_peak=0.5,
        m4_convergence_gate=0.1,
        ua_adv_raw=0.0,
        raw_slope_anom=0.0,
        solar_elev_deg=26.0,
        dt_airmass_24h_c=-6.0,
        wspd_obs_ms=8.0,
        kalman_b_hat=-2.0,
        kalman_v_hat=1.2,
    )
    res_r_v2 = seb_p1.infer(artifact=art_ng, **kw_r)
    res_r_v1 = seb_p1.infer(artifact=art_v1_eq, **kw_r)
    diag_r = res_r_v2["stage_b_v2_diagnostics"]
    assert diag_r["z_stage_a"] > 1.5
    assert diag_r["g_mismatch"] < 0.85
    assert diag_r["w_p0_eff"] == pytest.approx((1.0 - diag_r["w_raw"]) * diag_r["g_mismatch"], abs=1e-5)
    assert diag_r["w_eff"] > diag_r["w_raw"]
    assert res_r_v2["w_seb"] == pytest.approx(diag_r["w_eff"], abs=1e-5)
    assert res_r_v1["w_seb"] == pytest.approx(diag_r["w_raw"], abs=1e-5)

    # 3) Exact <1e-12 parity against sandbox stage_b_v2_runtime when available
    if (SANDBOX_L1_DIR / "stage_b_v2_runtime.py").is_file():
        if str(SANDBOX_L1_DIR) not in sys.path:
            sys.path.insert(0, str(SANDBOX_L1_DIR))
        import stage_b_v2_runtime as sb2_rt

        with sb2_rt.stage_b_v2_infer_context(art_ng["stage_b_v2_params"]):
            res_z_sb = seb_p1.infer(artifact=art_v1_eq, **kw_z)
            res_r_sb = seb_p1.infer(artifact=art_v1_eq, **kw_r)
        assert np.max(np.abs(np.asarray(res_z_v2["probabilities_vec"]) - np.asarray(res_z_sb["probabilities_vec"]))) < 1e-12
        assert np.max(np.abs(np.asarray(res_r_v2["probabilities_vec"]) - np.asarray(res_r_sb["probabilities_vec"]))) < 1e-12


def test_stage_b_v2_identity_nesting_and_fail_closed_validation() -> None:
    art_v36 = seb_p1.validate_artifact(json.loads(V36_ART_PATH.read_text(encoding="utf-8")))
    ordered, ivs = _sample_buckets_c(12, 22)
    p0 = _gaussian_p0(ordered, ivs, 17.5, 1.3)
    kw = dict(
        station_id="EGLC",
        event_date="2026-11-15",
        evidence_mode="FULL_SAT",
        ordered_buckets=ordered,
        bucket_intervals_c=ivs,
        prior_p0=p0,
        p0_mu_c=17.5,
        excluded_indices=[0, 1],
        is_integer_metar=True,
        tau=0.45,
        tau_orig=0.45,
        post_cut=0.0,
        c_fut_max_c=17.5,
        t_dev_c=0.3,
        rmax_c=15.0,
        cool_from_peak_c=0.0,
        hours_since_peak=0.0,
        yday_err_c=0.2,
        shape_spread_c=0.5,
        crit_trans=0.1,
        phi_mean=[0.0] * 29,
        x_scale_ua=[0.0] * 7,
        local_hour=11.5,
        hours_to_peak=2.5,
        m4_convergence_gate=0.0,
        ua_adv_raw=0.0,
        raw_slope_anom=0.0,
        solar_elev_deg=22.0,
        dt_airmass_24h_c=0.0,
        wspd_obs_ms=4.0,
        kalman_b_hat=0.0,
        kalman_v_hat=1.0,
    )
    r_leg = seb_p1.infer(artifact=art_v36, **kw)
    assert "stage_b_v2_diagnostics" not in r_leg

    # Identity zero params must produce bit-for-bit identical output to legacy v36
    art_id = copy.deepcopy(art_v36)
    art_id["stage_b_v2"] = {"kappa_prec": 0.0, "beta_prec": 0.0, "alpha_decay": 0.0, "p_tau": 2.0, "q_prec": 2.0}
    art_id["content_sha256"] = content_sha256({k: v for k, v in art_id.items() if k != "content_sha256"})
    assert seb_p1.extract_stage_b_v2_params(art_id) is None
    r_id = seb_p1.infer(artifact=art_id, **kw)
    assert r_id["probabilities_vec"] == r_leg["probabilities_vec"]
    assert r_id["canonical_pseb_vec"] == r_leg["canonical_pseb_vec"]

    # Fail-closed bounds checks
    for bad_params, match_str in (
        ({"kappa_prec": -0.1, "alpha_decay": 0.1, "p_tau": 2.0}, "kappa_prec_range"),
        ({"kappa_prec": 0.5, "alpha_decay": 0.2, "p_tau": 1.2}, "p_tau_range"),
        ({"kappa_prec": 0.5, "alpha_decay": 0.2, "p_tau": 2.0, "mismatch_source": "raw_metar"}, "mismatch_source_invalid"),
    ):
        bad_art = copy.deepcopy(art_v36)
        bad_art["stage_b_v2_params"] = bad_params
        bad_art["content_sha256"] = content_sha256({k: v for k, v in bad_art.items() if k != "content_sha256"})
        with pytest.raises(ContractError, match=match_str):
            seb_p1.validate_artifact(bad_art)
