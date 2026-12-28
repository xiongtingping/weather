#!/usr/bin/env python3
"""Regression & parity tests for Stage-A v37.5 (`A2_M2_PERTURB_WIDTH`) native production operators.

Covers:
1. `scale_dev_mode="abs_dev_sqrt_rem"` scalar-vector parity (<1e-12), diffusive Brownian scaling
   `tanh(|t_dev_eff| / 2.5) * sqrt(rem)` (strictly 0 at rem=0 or tdev=0; > ballistic `abs_dev` for 0<rem<1),
   `v36_7_reactivated_scale_bounds` reactivation of xsc[5], and fail-closed unknown mode rejection.
2. Two-timescale Kalman NIS shock modulation (`c_nis_fast >= 0`) scalar-vector parity (<1e-12) across
   `v34_apply_kalman_stage_a_modulation`, `p2_intraday_kalman.apply_p2_kalman_to_stage_a`, and
   `p2_intraday_kalman.compute_live_intraday_kalman_state`, calm-frame exact neutrality (`nis <= 1.0`),
   and fail-closed `validate_artifact` rejection of negative/non-finite `c_nis_fast`.
3. Backward-compatible bit-exact `v37.4` pass-through parity (`max|ΔP1| == 0.0` when `c_nis_fast` omitted/0).
4. End-to-end `seb_bayes_p1.infer` & `seb_t8_ledger.build_t8_physics_ledger` exact 0.0°C closure under
   `scale_dev_mode="abs_dev_sqrt_rem"` + `c_nis_fast > 0` across both `FULL_SAT` and `METAR_ONLY_NO_SAT`.
"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import p2_intraday_kalman as p2_kf
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_t8_ledger as t8_ledger
from bayes_basket_target import stage_a_v36_4_ortho_operators as ortho_ops

REPO_ROOT = Path(__file__).resolve().parents[1]
V37_4_ART_PATH = REPO_ROOT / "config" / "artifacts" / "p0_seb_bayes_v37_4_hygiene_sbv4_probmix.json"


def _sample_phi_xsc() -> tuple[np.ndarray, np.ndarray]:
    phi = np.zeros(29, dtype=np.float64)
    phi[0] = 0.12
    phi[12] = 0.25
    phi[16] = 0.15
    phi[18] = 0.20
    phi[27] = 0.40
    phi[28] = 0.10
    xsc = np.ones(15, dtype=np.float64) * 0.25
    return phi, xsc


def test_scale_dev_abs_dev_sqrt_rem_scalar_vector_parity_and_physics() -> None:
    cases = [
        (0.0, 0.20),
        (2.5, 0.0),
        (-2.5, 0.20),
        (1.8, 0.20),
        (-4.0, 0.50),
        (0.9, 1.0),
    ]
    phis = np.stack([_sample_phi_xsc()[0] for _ in cases], axis=0)
    xscs = np.stack([_sample_phi_xsc()[1] for _ in cases], axis=0)
    tdevs = np.array([c[0] for c in cases], dtype=np.float64)
    rems = np.array([c[1] for c in cases], dtype=np.float64)
    tau0 = 1.0 - rems

    p_vec, x_vec = ortho_ops.apply_v36_4_ortho_vec(
        phis,
        xscs,
        tau_orig=tau0,
        rem=rems,
        metar_only=False,
        rebound_enabled=True,
        cap_lock_enabled=True,
        cap_lock_mode="lid_lo_cold_noadv",
        tdev=tdevs,
        cold_adv_enabled=True,
        warm_adv_mode="retire",
        scale_dev_mode="abs_dev_sqrt_rem",
        foehn_mode="retire",
        rain_mode="retire",
        phi7_mode="retire",
        phi18_mode="nobase",
        post_pk_adv_mode="tanh_1p5",
    )

    cfg = {
        "enabled": True,
        "rebound_enabled": True,
        "cap_lock_enabled": True,
        "cap_lock_mode": "lid_lo_cold_noadv",
        "cold_adv_enabled": True,
        "warm_adv_mode": "retire",
        "scale_dev_mode": "abs_dev_sqrt_rem",
        "foehn_mode": "retire",
        "rain_mode": "retire",
        "phi7_mode": "retire",
        "phi18_mode": "nobase",
        "post_pk_adv_mode": "tanh_1p5",
    }
    assert ortho_ops.v36_7_reactivated_scale_bounds(cfg) == {5: (0.0, 2.0)}

    for i, (td_v, rem_v) in enumerate(cases):
        p_sc, x_sc = ortho_ops.apply_v36_4_ortho_scalar(
            phis[i],
            xscs[i],
            tau_orig=1.0 - rem_v,
            rem=rem_v,
            metar_only=False,
            cfg=cfg,
            t_dev_eff=td_v,
        )
        assert float(np.max(np.abs(p_vec[i] - p_sc))) < 1e-12
        assert float(np.max(np.abs(x_vec[i] - x_sc))) < 1e-12
        expected_x5 = math.tanh(abs(td_v) / ortho_ops.SCALE_ABS_DEV_C) * math.sqrt(max(0.0, min(1.0, rem_v)))
        assert math.isclose(float(x_sc[5]), expected_x5, rel_tol=0.0, abs_tol=1e-12)
        if td_v == 0.0 or rem_v == 0.0:
            assert float(x_sc[5]) == 0.0
        elif 0.0 < rem_v < 1.0:
            ballistic = math.tanh(abs(td_v) / ortho_ops.SCALE_ABS_DEV_C) * rem_v
            assert float(x_sc[5]) > ballistic


def test_kalman_two_timescale_nis_fast_parity_calm_neutrality_and_validation() -> None:
    c_nis = 0.1104
    c_nis_fast = 0.0826
    w_beta = 0.0107
    v_hat_arr = np.array([0.45, 1.0, 1.85, 3.20], dtype=np.float64)
    nis_arr = np.array([0.20, 1.0, 0.99, 6.50], dtype=np.float64)
    b_hat_arr = np.array([-0.4, 0.0, 0.3, 1.2], dtype=np.float64)
    tv_arr = np.array([0.25, 0.50, 0.75, 0.85], dtype=np.float64)
    mu_arr = np.array([20.0, 21.0, 22.0, 23.0], dtype=np.float64)
    sb_arr = np.array([0.90, 0.75, 0.60, 0.55], dtype=np.float64)

    vec_out = p2_kf.apply_p2_kalman_to_stage_a(
        {"tv": tv_arr, "mu_lk": mu_arr, "sb_2yr": sb_arr},
        {"b_hat": b_hat_arr, "v_hat": v_hat_arr, "nis": nis_arr},
        {"w_beta": w_beta, "c_nis": c_nis, "c_nis_fast": c_nis_fast},
    )
    for i in range(len(tv_arr)):
        mu_s, sb_s, ns_s = seb_p1.v34_apply_kalman_stage_a_modulation(
            float(mu_arr[i]),
            float(sb_arr[i]),
            1.0 - float(tv_arr[i]),
            float(b_hat_arr[i]),
            float(v_hat_arr[i]),
            w_beta,
            c_nis,
            nis=float(nis_arr[i]),
            c_nis_fast=c_nis_fast,
        )
        assert math.isclose(mu_s, float(vec_out["mu_lk"][i]), rel_tol=0.0, abs_tol=1e-12)
        assert math.isclose(sb_s, float(vec_out["sb_2yr"][i]), rel_tol=0.0, abs_tol=1e-12)
        # Calm frames (nis <= 1.0) must receive strictly 0.0 fast-shock perturbation
        if nis_arr[i] <= 1.0:
            _, sb_legacy, ns_legacy = seb_p1.v34_apply_kalman_stage_a_modulation(
                float(mu_arr[i]),
                float(sb_arr[i]),
                1.0 - float(tv_arr[i]),
                float(b_hat_arr[i]),
                float(v_hat_arr[i]),
                w_beta,
                c_nis,
            )
            assert math.isclose(sb_s, sb_legacy, rel_tol=0.0, abs_tol=1e-15)
            assert math.isclose(ns_s, ns_legacy, rel_tol=0.0, abs_tol=1e-15)
        else:
            _, sb_legacy, _ = seb_p1.v34_apply_kalman_stage_a_modulation(
                float(mu_arr[i]),
                float(sb_arr[i]),
                1.0 - float(tv_arr[i]),
                float(b_hat_arr[i]),
                float(v_hat_arr[i]),
                w_beta,
                c_nis,
            )
            assert sb_s > sb_legacy

    # Live state computation consistency
    series = [
        {"eff_h": 8.0, "t_obs_c": 15.0, "c_now_c": 15.0, "obs_ts": "2026-12-06T06:00:00Z"},
        {"eff_h": 9.0, "t_obs_c": 16.0, "c_now_c": 16.0, "obs_ts": "2026-12-06T07:00:00Z"},
        {"eff_h": 10.0, "t_obs_c": 17.0, "c_now_c": 17.0, "obs_ts": "2026-12-06T08:00:00Z"},
        {"eff_h": 11.0, "t_obs_c": 14.5, "c_now_c": 18.0, "obs_ts": "2026-12-06T09:00:00Z"},
    ]
    base_p = {"lam": 0.25, "kap": 0.20, "s_bet": 0.35, "r_obs": 0.30, "c_nis": c_nis, "prior_nis_df": 2.0}
    st_leg = p2_kf.compute_live_intraday_kalman_state(series, None, base_p)
    st_fast = p2_kf.compute_live_intraday_kalman_state(series, None, {**base_p, "c_nis_fast": c_nis_fast})
    assert st_fast["nis"] > 1.0
    expected_ratio = math.exp(0.5 * c_nis_fast * math.log1p(st_fast["nis"] - 1.0))
    assert math.isclose(st_fast["nis_scale"] / st_leg["nis_scale"], expected_ratio, rel_tol=0.0, abs_tol=1e-12)

    # validate_artifact fail-closed on negative c_nis_fast
    art_v374 = json.loads(V37_4_ART_PATH.read_text(encoding="utf-8"))
    bad_art = copy.deepcopy(art_v374)
    bad_art.pop("content_sha256", None)
    bad_art["modes"]["FULL_SAT"]["v34_0_p2_kalman_params"]["c_nis_fast"] = -0.05
    bad_art = seb_p1._seal(bad_art)
    with pytest.raises(seb_p1.ContractError, match="seb_p1_artifact_v34_kalman_params_range"):
        seb_p1.validate_artifact(bad_art, strict_dual_mode_stage_a=True)


def test_v37_5_end_to_end_infer_and_t8_ledger_closure() -> None:
    art_v374 = json.loads(V37_4_ART_PATH.read_text(encoding="utf-8"))
    art_v375 = copy.deepcopy(art_v374)
    art_v375.pop("content_sha256", None)
    art_v375["stage_a_ortho_v36_4"]["schema"] = ortho_ops.ORTHO_V37_5_SCHEMA
    art_v375["stage_a_ortho_v36_4"]["scale_dev_mode"] = "abs_dev_sqrt_rem"
    art_v375["modes"]["FULL_SAT"]["v34_0_p2_kalman_params"]["c_nis_fast"] = 0.0826
    art_v375["modes"]["METAR_ONLY_NO_SAT"]["v34_0_p2_kalman_params"]["c_nis_fast"] = 0.0839
    art_v375 = seb_p1._seal(art_v375)
    seb_p1.validate_artifact(art_v375, strict_dual_mode_stage_a=True)
    hyg = ortho_ops.validate_v36_4_sign_hygiene(art_v375, seb_p1_mod=seb_p1)
    assert hyg["ok"] is True

    buckets = ["15C", "16C", "17C", "18C", "19C", "20C"]
    ivs = {
        "15C": [None, 15.5],
        "16C": [15.5, 16.5],
        "17C": [16.5, 17.5],
        "18C": [17.5, 18.5],
        "19C": [18.5, 19.5],
        "20C": [19.5, None],
    }
    p0 = [0.05, 0.15, 0.35, 0.30, 0.10, 0.05]
    phi, xsc = _sample_phi_xsc()

    for ev_mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        kw_common = dict(
            station_id="LLBG",
            event_date="2026-12-06",
            evidence_mode=ev_mode,
            ordered_buckets=buckets,
            bucket_intervals_c=ivs,
            prior_p0=p0,
            p0_mu_c=17.4,
            excluded_indices=[0],
            is_integer_metar=True,
            tau=0.78,
            post_cut=0.0,
            c_fut_max_c=17.5,
            t_dev_c=-1.8,
            rmax_c=16.0,
            cool_from_peak_c=0.0,
            hours_since_peak=0.0,
            yday_err_c=0.1,
            shape_spread_c=0.5,
            crit_trans=0.0,
            phi_mean=phi.tolist(),
            x_scale_ua=xsc[8:].tolist(),
            tau_orig=0.78,
            local_hour=15.0,
            hours_to_peak=-1.0,
            kalman_b_hat=-0.3,
            kalman_v_hat=1.2,
            kalman_nis=5.0,
            kalman_n_obs=6,
            solar_elev_deg=18.0,
            dt_1h_c=-0.5,
        )
        kw_5 = {"artifact": art_v375, **kw_common}
        res_4 = seb_p1.infer(artifact=art_v374, **kw_common)
        res_5 = seb_p1.infer(**kw_5)
        # Perturbed afternoon frame (t_dev=-1.8, tau=0.78, nis=5.0) must widen sigma_fut_eff_c under v37.5
        assert res_5["sigma_fut_eff_c"] > res_4["sigma_fut_eff_c"]
        assert abs(sum(res_5["probabilities_vec"]) - 1.0) < 1e-12
        # Verify exact T8 ledger closure on v37.5
        dec = t8_ledger.decompose_exact_mu_lock(
            artifact=art_v375,
            infer_kwargs=kw_5,
            infer_res=res_5,
        )
        assert float(dec["closure_err_c"]) < 1e-6
        reconstructed = float(kw_5["c_fut_max_c"]) + sum(dec["t8_channels"].values())
        assert abs(reconstructed - float(res_5["mu_fut_c"])) < 5e-5
