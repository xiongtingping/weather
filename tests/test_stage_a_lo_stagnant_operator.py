#!/usr/bin/env python3
"""Regression tests for Stage-A `lo_stagnant_mode = "wspd_3p2"` dynamic wind-stagnation gate.

Verifies:
1. Bit-exact `0.0` drift on active live `v38.0` artifact when `lo_stagnant_mode` is omitted or `"legacy"`.
2. Vector-vs-scalar parity (`< 1e-12`) across calm (`0 m/s -> 2.0x`), fleet median (`3.2 m/s -> 1.0x`),
   windy (`6.4 m/s -> 0.4x`), and missing/NaN (`-> 1.0x`).
3. Strict sister-operator invariance (`g_reb` on `phi[12]/phi[14]`, `phi[10] cap_lock`, `phi[17] clr_cp`,
   `phi[18] nobase`, `phi[6] peak_brake`, and `W6` `resolve_lo_eff_from_infer_kwargs`).
4. Fail-closed `ValueError` on unknown `lo_stagnant_mode`.
5. End-to-end `seb_bayes_p1.infer` + `seb_t8_ledger.decompose_exact_mu_lock` `< 1e-6°C` closure across
   both `FULL_SAT` and `METAR_ONLY_NO_SAT` on 4-expert `W6` artifacts.
"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_t8_ledger as t8_ledger
from bayes_basket_target import stage_a_v36_4_ortho_operators as ortho_ops
from bayes_basket_target import stage_a_w6_ortho_weather_experts as w6_mod

ROOT = Path(__file__).resolve().parents[1]
PROD_CFG_PATH = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"


def _make_sample_phi_xsc() -> tuple[np.ndarray, np.ndarray]:
    phi = np.zeros(29, dtype=np.float64)
    phi[0] = -0.20
    phi[3] = 0.25
    phi[11] = 0.10
    phi[12] = 0.35
    phi[16] = 0.42
    phi[18] = 0.30
    phi[27] = 0.80
    xsc = np.ones(15, dtype=np.float64) * 0.25
    return phi, xsc


def test_lo_stagnant_wspd_3p2_parity_sister_invariance_and_fail_closed() -> None:
    wspds = [0.0, 1.6, 3.2, 6.4, float("nan")]
    phis = np.stack([_make_sample_phi_xsc()[0] for _ in wspds], axis=0)
    xscs = np.stack([_make_sample_phi_xsc()[1] for _ in wspds], axis=0)
    n = len(wspds)

    common = dict(
        tau_orig=np.full(n, 0.42, dtype=np.float64),
        rem=np.full(n, 0.58, dtype=np.float64),
        metar_only=False,
        rebound_enabled=True,
        cap_lock_enabled=True,
        cap_lock_mode="lid_lo_cold_noadv",
        tdev=np.full(n, -1.1, dtype=np.float64),
        cold_adv_enabled=True,
        ua_adv_raw=np.full(n, -0.5, dtype=np.float64),
        warm_adv_mode="retire",
        scale_dev_mode="abs_dev_sqrt_rem",
        foehn_mode="retire",
        rain_mode="retire",
        phi7_mode="retire",
        phi18_mode="nobase",
        rh_obs_pct=np.full(n, 78.0, dtype=np.float64),
        clr_cp_mode="full",
        lo_6h=np.full(n, 0.20, dtype=np.float64),
        peak_brake_mode="v7_sun10_crest",
        h_minus_tpk=np.full(n, 0.3, dtype=np.float64),
        dt_1h_c=np.full(n, 0.2, dtype=np.float64),
        cool_rmax_c=np.full(n, 0.1, dtype=np.float64),
        solar_elev_deg=np.full(n, 28.0, dtype=np.float64),
        post_pk_adv_mode="tanh_1p5",
    )

    p_leg, x_leg = ortho_ops.apply_v36_4_ortho_vec(phis, xscs, lo_stagnant_mode="legacy", wspd_obs_ms=np.array(wspds), **common)
    p_stg, x_stg = ortho_ops.apply_v36_4_ortho_vec(phis, xscs, lo_stagnant_mode="wspd_3p2", wspd_obs_ms=np.array(wspds), **common)

    # Every scale slot and every mean slot EXCEPT slot 16 must be bit-for-bit identical
    assert np.array_equal(x_leg, x_stg)
    for j in range(29):
        if j != 16:
            assert np.array_equal(p_leg[:, j], p_stg[:, j]), f"Sister slot phi[{j}] drifted"

    expected_mults = [2.0, 2.0 / 1.25, 1.0, 2.0 / 5.0, 1.0]
    cfg_stg = {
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
        "clr_cp_mode": "full",
        "peak_brake_mode": "v7_sun10_crest",
        "post_pk_adv_mode": "tanh_1p5",
        "lo_stagnant_mode": "wspd_3p2",
    }
    for i, (ws_v, mult) in enumerate(zip(wspds, expected_mults)):
        assert math.isclose(float(p_stg[i, 16]), float(p_leg[i, 16]) * mult, rel_tol=0.0, abs_tol=1e-12)
        p_sc, x_sc = ortho_ops.apply_v36_4_ortho_scalar(
            phis[i],
            xscs[i],
            tau_orig=0.42,
            rem=0.58,
            metar_only=False,
            cfg=cfg_stg,
            t_dev_eff=-1.1,
            ua_adv_raw=-0.5,
            rh_obs_pct=78.0,
            lo_6h=0.20,
            hours_to_peak=-0.3,
            dt_1h_c=0.2,
            cool_rmax_c=0.1,
            solar_elev_deg=28.0,
            wspd_obs_ms=(None if math.isnan(ws_v) else ws_v),
        )
        assert float(np.max(np.abs(p_stg[i] - p_sc))) < 1e-12
        assert float(np.max(np.abs(x_stg[i] - x_sc))) < 1e-12

    # Also verify `floor07_wspd_3p2` (`0.70 + 0.60 / (1 + (u/3.2)^2)`) radiative optical-blocking floor `[0.70, 1.30]`
    p_f07, x_f07 = ortho_ops.apply_v36_4_ortho_vec(phis, xscs, lo_stagnant_mode="floor07_wspd_3p2", wspd_obs_ms=np.array(wspds), **common)
    assert np.array_equal(x_leg, x_f07)
    for j in range(29):
        if j != 16:
            assert np.array_equal(p_leg[:, j], p_f07[:, j])
    expected_f07 = [1.30, 0.70 + 0.60 / 1.25, 1.00, 0.70 + 0.60 / 5.0, 1.00]
    cfg_f07 = dict(cfg_stg, lo_stagnant_mode="floor07_wspd_3p2")
    for i, (ws_v, mult) in enumerate(zip(wspds, expected_f07)):
        assert math.isclose(float(p_f07[i, 16]), float(p_leg[i, 16]) * mult, rel_tol=0.0, abs_tol=1e-12)
        p_sc7, _ = ortho_ops.apply_v36_4_ortho_scalar(
            phis[i], xscs[i], tau_orig=0.42, rem=0.58, metar_only=False, cfg=cfg_f07,
            t_dev_eff=-1.1, ua_adv_raw=-0.5, rh_obs_pct=78.0, lo_6h=0.20,
            hours_to_peak=-0.3, dt_1h_c=0.2, cool_rmax_c=0.1, solar_elev_deg=28.0,
            wspd_obs_ms=(None if math.isnan(ws_v) else ws_v),
        )
        assert float(np.max(np.abs(p_f07[i] - p_sc7))) < 1e-12

    with pytest.raises(ValueError, match="Unknown lo_stagnant_mode"):
        ortho_ops.apply_v36_4_ortho_scalar(
            phis[0], xscs[0], tau_orig=0.42, rem=0.58, metar_only=False,
            cfg={"enabled": True, "lo_stagnant_mode": "bad_mode"},
            t_dev_eff=-1.1,
        )


def test_w6_infer_zero_drift_legacy_and_t8_closure_with_lo_stagnant() -> None:
    prod_cfg = mbr.load_config(PROD_CFG_PATH)
    live_art = json.loads((ROOT / str(prod_cfg["seb_artifact_path"])).read_text(encoding="utf-8"))

    buckets = ["6°C", "7°C", "8°C", "9°C", "10°C", "11°C", "12°C"]
    intervals = {
        "6°C": (None, 6.5),
        "7°C": (6.5, 7.5),
        "8°C": (7.5, 8.5),
        "9°C": (8.5, 9.5),
        "10°C": (9.5, 10.5),
        "11°C": (10.5, 11.5),
        "12°C": (11.5, None),
    }
    prior = [0.05, 0.14, 0.28, 0.26, 0.16, 0.07, 0.04]
    phi, _ = _make_sample_phi_xsc()

    for ev_mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        kw_base = dict(
            artifact=live_art,
            station_id="ZUUU",
            event_date="2026-12-20",
            evidence_mode=ev_mode,
            ordered_buckets=buckets,
            bucket_intervals_c=intervals,
            prior_p0=prior,
            p0_mu_c=8.6,
            excluded_indices=[],
            rmax_c=7.0,
            c_fut_max_c=8.6,
            t_dev_c=-0.8,
            t_dev_01_c=-0.8,
            tau=0.40,
            tau_orig=0.40,
            post_cut=0.0,
            yday_err_c=-0.3,
            phi_mean=phi.tolist(),
            x_scale_ua=[0.25, 0.12, 0.0, -0.05, 0.02, 0.0, 0.0],
            cool_from_peak_c=0.1,
            hours_since_peak=0.2,
            shape_spread_c=0.55,
            crit_trans=0.1,
            is_integer_metar=True,
            local_hour=12.0,
            hours_to_peak=2.5,
            m4_convergence_gate=0.25,
            ua_adv_raw=-0.3,
            wspd_obs_ms=1.2,
            wspd_anom_ms=-1.5,
            dp_syn_dt=0.2,
            dtd_dt=0.1,
            rh_obs_pct=84.0,
            dt_airmass_24h_c=-0.6,
            kalman_b_hat=-0.2,
            kalman_v_hat=0.9,
            kalman_nis=1.1,
            kalman_n_obs=4,
        )
        res_omit = seb_p1.infer(**kw_base)

        art_leg = copy.deepcopy(live_art)
        art_leg["stage_a_ortho_v36_4"]["lo_stagnant_mode"] = "legacy"
        res_leg = seb_p1.infer(**dict(kw_base, artifact=art_leg))
        assert res_omit["probabilities_vec"] == res_leg["probabilities_vec"]

        art_stg = copy.deepcopy(live_art)
        art_stg["stage_a_ortho_v36_4"]["lo_stagnant_mode"] = "wspd_3p2"
        kw_calm = dict(kw_base, artifact=art_stg, wspd_obs_ms=1.0)
        kw_wind = dict(kw_base, artifact=art_stg, wspd_obs_ms=6.4)
        # W6 lo_eff reads raw_kw before infer() mutates phi[16], so lo_eff is wind-invariant
        assert w6_mod.resolve_lo_eff_from_infer_kwargs(kw_calm) == pytest.approx(
            w6_mod.resolve_lo_eff_from_infer_kwargs(kw_wind)
        )
        res_calm = seb_p1.infer(**kw_calm)
        res_wind = seb_p1.infer(**kw_wind)
        # Calm wind (1.0 m/s -> 1.82x low-cloud suppression) must suppress mu_fut_c more strongly than windy (6.4 m/s -> 0.40x)
        assert float(res_calm["mu_fut_c"]) < float(res_wind["mu_fut_c"])

        dec_calm = t8_ledger.decompose_exact_mu_lock(artifact=art_stg, infer_kwargs=kw_calm, infer_res=res_calm)
        assert dec_calm["closure_err_c"] < 1e-6, f"T8 closure drift under wspd_3p2 ({ev_mode}): {dec_calm}"
        cat = t8_ledger.resolve_t8_channel_catalog(art_stg)
        assert cat[16] == ("sw_rad_c", "静风滞留低云压温")
