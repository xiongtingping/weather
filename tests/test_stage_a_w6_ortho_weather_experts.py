"""Production regression tests for Stage-A v38.0 (`W6`) Orthogonal 4-Expert Weather-Regime Kernel."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_t8_ledger as t8_ledger
from bayes_basket_target import stage_a_w6_ortho_weather_experts as w6_wx
from bayes_basket_target.physical_increment_evidence import verify

REPO_ROOT = Path(__file__).resolve().parents[1]
PROD_CFG_PATH = REPO_ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
V38_0_ART_PATH = REPO_ROOT / "config" / "artifacts" / "p0_seb_bayes_v38_0_w6_ortho_4expert_sbv4.json"
V37_5_ART_PATH = REPO_ROOT / "config" / "artifacts" / "p0_seb_bayes_v37_5_perturb_width_sbv4_probmix.json"
V37_4_ART_PATH = REPO_ROOT / "config" / "artifacts" / "p0_seb_bayes_v37_4_hygiene_sbv4_probmix.json"


def _sample_infer_kw(
    art: dict,
    *,
    station_id: str = "KSFO",
    event_date: str = "2026-07-18",
    ev_mode: str = "FULL_SAT",
    xsc8: float = -0.55,
    lo_6h: float = 0.05,
    rh_obs_pct: float = 38.0,
    dt_airmass_24h_c: float = 0.4,
    shape_spread_c: float = 0.50,
    kalman_b_hat: float = 0.35,
) -> dict:
    ord_b = ["<=16C", "17C", "18C", "19C", "20C", "21C", ">=22C"]
    ivd = {
        "<=16C": (None, 16.5),
        "17C": (16.5, 17.5),
        "18C": (17.5, 18.5),
        "19C": (18.5, 19.5),
        "20C": (19.5, 20.5),
        "21C": (20.5, 21.5),
        ">=22C": (21.5, None),
    }
    p0 = [0.04, 0.10, 0.22, 0.30, 0.20, 0.10, 0.04]
    phi = [0.0] * 29
    phi[0], phi[3], phi[11], phi[12], phi[16], phi[18], phi[19], phi[27] = (
        0.18, 0.10, 0.15, 0.20, lo_6h * 0.4, 0.15, 0.22, 0.35
    )
    xsc_ua = [xsc8, 0.12, 0.0, 0.20, 0.08, 0.0, 0.0]
    return dict(
        artifact=art,
        station_id=station_id,
        event_date=event_date,
        evidence_mode=ev_mode,
        ordered_buckets=ord_b,
        bucket_intervals_c=ivd,
        prior_p0=p0,
        p0_mu_c=19.1,
        excluded_indices=[0],
        is_integer_metar=False,
        tau=0.45,
        tau_orig=0.45,
        post_cut=0.0,
        c_fut_max_c=19.2,
        t_dev_c=0.42,
        rmax_c=17.4,
        cool_from_peak_c=0.15,
        hours_since_peak=0.2,
        yday_err_c=0.15,
        shape_spread_c=shape_spread_c,
        crit_trans=0.0,
        phi_mean=phi,
        x_scale_ua=xsc_ua,
        local_hour=13.5,
        hours_to_peak=1.5,
        m4_convergence_gate=0.2,
        ua_adv_raw=-0.25,
        dt_airmass_24h_c=dt_airmass_24h_c,
        rh_obs_pct=rh_obs_pct,
        wspd_anom_ms=-0.8,
        dp_syn_dt=-0.15,
        dtd_dt=0.35,
        solar_elev_deg=52.0,
        lo_6h=lo_6h,
        upwind_kt_40km_gsol=0.12 if ev_mode == "FULL_SAT" else 0.0,
        dt_1h_c=0.4,
        fast4_nwp_phi=0.22,
        kalman_b_hat=kalman_b_hat,
        kalman_v_hat=1.15,
        kalman_nis=1.10,
        kalman_n_obs=4,
    )


def test_w6_wx_state_vec_scalar_golden_parity_and_monotonic_gates() -> None:
    art = json.loads(V38_0_ART_PATH.read_text(encoding="utf-8"))
    clim = art["stage_a_ortho_w6_weather"]["station_wx_climatology"]
    st_list = ["KSFO", "ZSQD", "ZUUU", "SAEZ", "WSSS", "FACT"]

    rng = np.random.default_rng(20261228)
    n = 120
    st_idx = rng.integers(0, len(st_list), size=n)
    rem = rng.uniform(0.0, 1.0, size=n)
    rem[0], rem[1] = 0.0, 0.005  # boundary taper check
    xsc8 = rng.uniform(-0.8, 0.9, size=n) * np.maximum(rem, 0.01)
    lo_eff = rng.uniform(0.0, 1.0, size=n)
    rh_obs = rng.uniform(20.0, 99.0, size=n)
    sp = rng.uniform(0.3, 1.6, size=n)
    dta = rng.normal(0.0, 3.2, size=n)
    ua = rng.normal(0.0, 1.0, size=n)
    dp = rng.normal(0.0, 0.8, size=n)
    dt1 = rng.normal(0.0, 1.1, size=n)
    cool = rng.uniform(0.0, 2.0, size=n)
    dtd = rng.normal(0.0, 0.7, size=n)
    p0m = rng.uniform(2.0, 34.0, size=n)

    # Inject NaNs to verify identical missing-value fallbacks
    lo_eff[5] = np.nan
    rh_obs[7] = np.nan
    sp[9] = np.nan
    dta[11] = np.nan

    vec_out = w6_wx.eval_w6_wx_state_vec(
        st_idx=st_idx,
        st_list=st_list,
        station_wx_clim=clim,
        xsc8=xsc8,
        rem=rem,
        lo_eff=lo_eff,
        rh_obs=rh_obs,
        shape_spread=sp,
        dt_airmass_24h=dta,
        ua_adv=ua,
        dp_syn_dt=dp,
        dt_1h_c=dt1,
        cool_c=cool,
        dtd_dt=dtd,
        p0_mu_c=p0m,
    )

    for i in range(n):
        sc_out = w6_wx.eval_w6_wx_state_scalar(
            station_id=st_list[int(st_idx[i])],
            station_wx_clim=clim,
            xsc8_val=float(xsc8[i]),
            rem_val=float(rem[i]),
            lo_eff_val=None if np.isnan(lo_eff[i]) else float(lo_eff[i]),
            rh_obs_val=None if np.isnan(rh_obs[i]) else float(rh_obs[i]),
            shape_spread_val=None if np.isnan(sp[i]) else float(sp[i]),
            dt_airmass_24h_val=None if np.isnan(dta[i]) else float(dta[i]),
            ua_adv_val=float(ua[i]),
            dp_syn_dt_val=float(dp[i]),
            dt_1h_c_val=float(dt1[i]),
            cool_c_val=float(cool[i]),
            dtd_dt_val=float(dtd[i]),
            p0_mu_c_val=float(p0m[i]),
        )
        for k in ("i_wx", "w_rad", "g_rad", "g_cap", "g_syn", "g_conv", "g_turb"):
            assert abs(float(vec_out[k][i]) - float(sc_out[k])) < 1e-13, f"mismatch on {k} at row {i}"

    # Monotonic directional sanity on KSFO: clear deep-BLH vs marine-layer fog cap
    st_clear = w6_wx.eval_w6_wx_state_scalar(
        station_id="KSFO", station_wx_clim=clim, xsc8_val=-0.50, rem_val=0.55,
        lo_eff_val=0.02, rh_obs_val=32.0, shape_spread_val=0.45, dt_airmass_24h_val=0.3,
        ua_adv_val=0.1, dp_syn_dt_val=0.05, dt_1h_c_val=0.6, cool_c_val=0.0, dtd_dt_val=-0.2, p0_mu_c_val=24.0,
    )
    st_fog = w6_wx.eval_w6_wx_state_scalar(
        station_id="KSFO", station_wx_clim=clim, xsc8_val=+0.45, rem_val=0.55,
        lo_eff_val=0.92, rh_obs_val=94.0, shape_spread_val=0.55, dt_airmass_24h_val=-0.5,
        ua_adv_val=-0.2, dp_syn_dt_val=0.1, dt_1h_c_val=0.0, cool_c_val=0.2, dtd_dt_val=0.1, p0_mu_c_val=15.0,
    )
    assert st_clear["w_rad"] > 0.80 and st_clear["g_rad"] > 0.75
    assert st_fog["w_rad"] < 0.20 and st_fog["g_cap"] > 0.60


def test_v38_0_w6_production_artifact_hygiene_and_config_pointer() -> None:
    assert V38_0_ART_PATH.is_file(), "v38.0 W6 production artifact missing"
    assert V37_5_ART_PATH.is_file(), "v37.5 rollback artifact must remain coexisting"
    assert V37_4_ART_PATH.is_file(), "v37.4 rollback artifact must remain coexisting"

    prod_cfg = mbr.load_config(PROD_CFG_PATH)
    art = json.loads(V38_0_ART_PATH.read_text(encoding="utf-8"))
    assert prod_cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v38_0_w6_ortho_4expert_sbv4.json"
    assert prod_cfg["seb_artifact_content_sha256"] == art["content_sha256"]

    assert art["stage_a_ortho_v36_4"]["scale_dev_mode"] == "abs_dev_sqrt_rem"
    assert art["stage_a_ortho_w6_weather"]["merged_with_v37_5_perturb_width"] is True
    for m_nm in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        assert float(art["modes"][m_nm]["v34_0_p2_kalman_params"]["c_nis_fast"]) > 0.0
        assert float(art["stage_a_ortho_w6_weather"]["modes"][m_nm]["v34_0_p2_kalman_params_wx"]["c_nis_fast"]) > 0.0

    hyg = w6_wx.validate_w6_artifact_hygiene(art)
    assert hyg["ok"] is True
    assert hyg["bg_sign_hygiene"] == "0/0/0"
    assert hyg["wx_sign_hygiene"] == "0/0/0"
    assert len(art["stage_a_ortho_w6_weather"]["station_wx_climatology"]) == 49


@pytest.mark.parametrize("station_id,event_date", [("KSFO", "2026-07-18"), ("ZUUU", "2026-12-20"), ("SAEZ", "2026-07-15")])
@pytest.mark.parametrize("ev_mode", ["FULL_SAT", "METAR_ONLY_NO_SAT"])
def test_v38_0_native_infer_dual_mode_and_t8_ledger_exact_closure(station_id: str, event_date: str, ev_mode: str) -> None:
    art = json.loads(V38_0_ART_PATH.read_text(encoding="utf-8"))

    # Clear-sky radiative regime vs capped/frontal turbulent regime
    kw_rad = _sample_infer_kw(art, station_id=station_id, event_date=event_date, ev_mode=ev_mode, xsc8=-0.50, lo_6h=0.02, rh_obs_pct=30.0, dt_airmass_24h_c=0.2)
    kw_turb = _sample_infer_kw(art, station_id=station_id, event_date=event_date, ev_mode=ev_mode, xsc8=+0.48, lo_6h=0.90, rh_obs_pct=93.0, dt_airmass_24h_c=-6.5, shape_spread_c=1.35)

    res_rad = seb_p1.infer(**kw_rad)
    res_turb = seb_p1.infer(**kw_turb)

    for kw, res in ((kw_rad, res_rad), (kw_turb, res_turb)):
        verify(res, seb_p1.INFERENCE_SCHEMA)
        assert res["soft_season_mode"] == w6_wx.W6_SCHEMA_V1
        assert math.isclose(sum(res["probabilities_vec"]), 1.0, rel_tol=0.0, abs_tol=1e-9)
        assert math.isclose(sum(res["canonical_pseb_vec"]), 1.0, rel_tol=0.0, abs_tol=1e-9)
        assert math.isclose(float(kw["p0_mu_c"]) + float(res["delta_total_c"]), float(res["implied_tmax_c"]), rel_tol=0.0, abs_tol=1e-10)
        dec = t8_ledger.decompose_exact_mu_lock(artifact=art, infer_kwargs=kw, infer_res=res)
        assert dec["closure_err_c"] < 1e-9, f"T8 closure drift on {station_id} {ev_mode}: {dec['closure_err_c']}"

    # Dynamic Student-t nu must be strictly heavier-tailed (smaller nu) in turbulent/capped frontal regime than clear sky
    assert float(res_turb["nu"]) < float(res_rad["nu"])


def test_v37_4_rollback_artifact_passthrough_zero_drift() -> None:
    art_374 = json.loads(V37_4_ART_PATH.read_text(encoding="utf-8"))
    kw = _sample_infer_kw(art_374, station_id="KSFO", event_date="2026-10-15", ev_mode="FULL_SAT")
    res = seb_p1.infer(**kw)
    verify(res, seb_p1.INFERENCE_SCHEMA)
    assert res["soft_season_mode"] == "exact_probmix"
    assert "w6_w_rad_wx" not in res
    dec = t8_ledger.decompose_exact_mu_lock(artifact=art_374, infer_kwargs=kw, infer_res=res)
    assert dec["closure_err_c"] < 1e-9
