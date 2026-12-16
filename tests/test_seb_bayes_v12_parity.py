"""Bit-exact parity, dual-mode contract, and fallback verification for `p0_seb_bayes_v12` (P7_V12_FINAL)."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from scipy.special import expit, logsumexp, stdtr

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.mos_increment_likelihood import finite_geometry

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_V12_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v12.json"
ARTIFACT_V11_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v11.json"


def _ref_p7_infer(
    *,
    art: dict,
    mode: str,
    st: str,
    event_date: str,
    ordered: list[str],
    intervals_map: dict[str, tuple[float | None, float | None]],
    prior_p0: list[float],
    ex_idx: list[int],
    is_int: bool,
    tau_orig: float,
    tau_24: float,
    post_cut_24: float,
    c_fut_max: float,
    t_dev: float,
    rmax: float,
    cool: float,
    hrs: float,
    yday: float,
    sp: float,
    ct: float,
    phi_29: list[float],
    x_scale_v12_tail7: list[float],
    local_h: float,
    floor: float = seb_p1.PROBABILITY_FLOOR,
) -> tuple[np.ndarray, np.ndarray]:
    """Independent reference implementation of P7_V12_FINAL matching `p7_v12_final_four_gate.py`."""
    md = art["modes"][mode]
    sk = f"{st}:{'cool' if seb_p1.is_cool_season(event_date, st) else 'warm'}"
    par = np.asarray(md["physics_by_station_season"][sk], dtype=float)
    a0, a1, a2, b0 = float(par[0]), float(par[1]), float(par[2]), float(par[3])
    th = par[4 : 4 + 29]
    sc = par[4 + 29 : 4 + 29 + 15]
    nu = 2.5 + math.exp(float(np.clip(par[4 + 29 + 15], -2.0, 3.0)))
    mp = [float(x) for x in md["mixture_params"]]
    s_cal = [float(x) for x in md["s_cal_oof_3"]]
    eta = [float(x) for x in md["pooling_s3_global"]]

    tv = max(0.0, min(1.0, float(tau_24)))
    tv0 = max(0.0, min(1.0, float(tau_orig)))
    rem = 1.0 - tv
    t_dev_eff = t_dev + (0.65 * cool if (0.35 <= tv0 < 0.78 and 0.0 < cool <= 1.05 and hrs <= 1.5) else 0.0)
    sig_fl = 0.20 if is_int else 0.14

    rho = float(expit(max(-15.0, min(15.0, a0 + a1 * tv + a2 * tv * tv))))
    phi_v = np.asarray(phi_29, dtype=float)
    xsc_v = np.array(
        [1.0, rem, rem * rem, max(0.0, min(6.0, post_cut_24)), sp, ct, min(cool, 6.0), min(hrs, 8.0) if tv0 >= 0.40 else 0.0]
        + list(x_scale_v12_tail7),
        dtype=float,
    )
    mu_lk = c_fut_max + rho * t_dev_eff + b0 * rem + float(phi_v @ th) + float(th[8]) * yday * (1.0 - rho)
    sig_raw = sig_fl + math.exp(max(-4.5, min(2.5, float(xsc_v @ sc))))
    sb = max(sig_raw * math.exp(max(-0.85, min(0.85, s_cal[0] + s_cal[1] * rem + s_cal[2] * tv * rem))), 1e-4)
    sig_e = math.sqrt(sb * sb + ((1.0 / 12.0) * rem if is_int else 0.0))

    act = (0.15 + 0.85 * min(1.0, tv / 0.18)) * rem
    act0 = (0.15 + 0.85 * min(1.0, tv0 / 0.18)) * (1.0 - tv0)
    lo_h = min(1.0, max(0.0, float(phi_v[16]) / max(act0, 1e-4)))
    zb_h = max(-2.0, min(2.5, float(phi_v[24]) / max(act0, 1e-4)))
    ag_h = float(expit((0.82 - tv) / 0.08))
    pi_bk = min(0.55, max(0.0, lo_h * ag_h * float(expit(max(-8.0, min(8.0, mp[0] + mp[1] * zb_h))))))
    dmu_bk = max(0.0, -float(phi_v[16] * th[16])) + max(0.0, float(mp[3])) * lo_h * act
    mu_bk = mu_lk + dmu_bk

    a2f = art["a2floor_params"]
    w_t = (
        float(a2f["eps_tail"]) * math.sqrt(max(0.0, min(1.0, (23.0 - local_h) / 23.0)))
        if local_h < 23.0
        else 0.0
    )
    sig_t = float(a2f["sigma_tail_c"])
    nu_t = float(a2f["nu_tail"])

    geom = finite_geometry(ordered, intervals_map)
    k_cnt = len(ordered)
    ex_set = set(ex_idx)
    live = np.array([i not in ex_set for i in range(k_cnt)], dtype=bool)
    live_idx = [i for i in range(k_cnt) if live[i]]
    b0_i = live_idx[0]
    slo = np.array([-1e6 if intervals_map[b][0] is None else float(intervals_map[b][0]) for b in ordered], float)
    shi = np.array([1e6 if intervals_map[b][1] is None else float(intervals_map[b][1]) for b in ordered], float)
    mid = 0.5 * (np.asarray(geom["slo"], float) + np.asarray(geom["shi"], float))

    c_hi_s = (1.0 - pi_bk) * stdtr(nu, (shi - mu_lk) / sig_e) + pi_bk * stdtr(nu, (shi - mu_bk) / sig_e)
    c_lo_s = (1.0 - pi_bk) * stdtr(nu, (slo - mu_lk) / sig_e) + pi_bk * stdtr(nu, (slo - mu_bk) / sig_e)
    if w_t > 0.0:
        lt = max(mu_lk, rmax)
        c_hi_s = (1.0 - w_t) * c_hi_s + w_t * stdtr(nu_t, (shi - lt) / sig_t)
        c_lo_s = (1.0 - w_t) * c_lo_s + w_t * stdtr(nu_t, (slo - lt) / sig_t)
    q_u = np.maximum(c_hi_s - c_lo_s, 1e-12)
    q_u /= float(q_u.sum())
    p_seb = np.zeros(k_cnt, dtype=float)
    p_seb[live] = q_u[live]
    p_seb[b0_i] += float(np.sum(q_u[~live]))
    p_seb /= float(p_seb[live].sum())
    if floor > 0.0 and len(live_idx) > 1:
        p_seb[live] = np.maximum(p_seb[live], floor)
        p_seb[~live] = 0.0
        p_seb /= float(p_seb[live].sum())

    p0_n = np.maximum(np.asarray(prior_p0, float), 1e-12)
    p0_n /= float(p0_n.sum())
    p0_L = np.where(live, p0_n, 0.0)
    p0_L /= float(p0_L.sum())
    mu0_L = float(np.dot(p0_L, mid))
    sig0_L = math.sqrt(max(float(np.dot(p0_L, (mid - mu0_L) ** 2)), 0.04))
    mm = mu_lk + pi_bk * dmu_bk
    rprec_L = max(-2.5, min(2.5, math.log(max(sig0_L, 0.15) / max(sig_e, 0.15))))
    dis_L = min(4.0, abs(mm - mu0_L))
    log_sig0_t = max(-1.6, min(1.4, math.log(max(sig0_L, 0.25) / 1.2)))
    w_raw = float(expit(max(-12.0, min(12.0, eta[0] + eta[1] * tv + eta[2] * tv * tv + eta[3] * rprec_L))))
    log_g = eta[4] + eta[5] * rem + eta[6] * (tv * rem) + eta[7] * rem * log_sig0_t + eta[8] * dis_L
    inv_g = math.exp(-max(-0.95, min(1.15, log_g)))
    a0_w = 1.0 - w_raw
    as_w = w_raw * inv_g
    w_eff = as_w / max(a0_w + as_w, 1e-6)
    shift_c = eta[9] * (1.0 - w_raw) * (mm - mu0_L)
    lam_lin = 0.35 * float(expit(max(-12.0, min(12.0, eta[10]))))

    mlk_c = mu_lk + shift_c
    mbk_c = mlk_c + dmu_bk
    c_hi_p = (1.0 - pi_bk) * stdtr(nu, (shi - mlk_c) / sig_e) + pi_bk * stdtr(nu, (shi - mbk_c) / sig_e)
    c_lo_p = (1.0 - pi_bk) * stdtr(nu, (slo - mlk_c) / sig_e) + pi_bk * stdtr(nu, (slo - mbk_c) / sig_e)
    if w_t > 0.0:
        lt_p = max(mlk_c, rmax)
        c_hi_p = (1.0 - w_t) * c_hi_p + w_t * stdtr(nu_t, (shi - lt_p) / sig_t)
        c_lo_p = (1.0 - w_t) * c_lo_p + w_t * stdtr(nu_t, (slo - lt_p) / sig_t)
    c_hi_p[k_cnt - 1] = 1.0
    c_lo_p[b0_i] = 0.0
    ps_L = np.where(live, np.maximum(c_hi_p - c_lo_p, 1e-12), 0.0)
    ps_L /= float(ps_L.sum())

    lp = np.full(k_cnt, -1e9, dtype=float)
    lp[live] = a0_w * np.log(np.maximum(p0_L[live], 1e-12)) + as_w * np.log(np.maximum(ps_L[live], 1e-12))
    p_geo = np.zeros(k_cnt, dtype=float)
    p_geo[live] = np.exp(lp[live] - float(logsumexp(lp[live])))
    out = np.where(live, (1.0 - lam_lin) * p_geo + lam_lin * ((1.0 - w_eff) * p0_L + w_eff * ps_L), 0.0)
    out /= float(out.sum())
    if floor > 0.0 and len(live_idx) > 1:
        out[live] = np.maximum(out[live], floor)
        out[~live] = 0.0
        out /= float(out[live].sum())
    return p_seb, out


def test_v12_dual_mode_artifact_contract_and_v11_preserved():
    assert ARTIFACT_V12_PATH.is_file(), "p0_seb_bayes_v12.json missing"
    assert ARTIFACT_V11_PATH.is_file(), "p0_seb_bayes_v11.json must be preserved for rollback"
    art12 = seb_p1.validate_artifact(json.loads(ARTIFACT_V12_PATH.read_text(encoding="utf-8")))
    art11 = seb_p1.validate_artifact(json.loads(ARTIFACT_V11_PATH.read_text(encoding="utf-8")))
    assert art12["schema"] == seb_p1.ARTIFACT_SCHEMA_V12
    assert art12["posterior_version"] == seb_p1.POSTERIOR_VERSION_V12
    assert art11["posterior_version"] == seb_p1.POSTERIOR_VERSION_V11
    assert art12["n_physics_params"] == 49
    assert art12["n_mean_flux"] == 29
    assert art12["n_scale_feat"] == 15
    assert art12["a2floor_params"]["eps_tail"] == pytest.approx(0.008)
    assert art12["a2floor_params"]["sigma_tail_c"] == pytest.approx(1.25)

    for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = art12["modes"][mode]
        phys = md["physics_by_station_season"]
        assert len(phys) >= 96
        assert len(md["physics_fleet"]) == 49
        assert len(md["pooling_s3_global"]) == 11
        assert len(md["s_cal_oof_3"]) == 3
        assert len(md["mixture_params"]) == 4
        if mode == "METAR_ONLY_NO_SAT":
            assert md["physics_fleet"][4] == 0.0 and md["physics_fleet"][5] == 0.0
            for sk, vec in phys.items():
                assert vec[4] == 0.0 and vec[5] == 0.0, f"sat weight non-zero in {sk}"


@pytest.mark.parametrize(
    "case_name,mode,st,ev_date,is_int,h,c24,sr,ss,elev,tau0,rmax,cool,hrs,ex_idx",
    [
        (
            "morning_normal_c",
            "FULL_SAT",
            "ZUUU",
            "2026-12-11",
            True,
            9.0,
            [6, 6, 5.5, 5.5, 5.5, 6, 6.5, 7, 8, 9, 10.5, 12, 13, 13.8, 14.2, 14.0, 13.2, 12.0, 10.5, 9.5, 9.0, 8.5, 8.0, 7.5],
            7.8,
            18.0,
            16.0,
            0.22,
            9.0,
            0.0,
            0.0,
            [0],
        ),
        (
            "early_cold_front",
            "FULL_SAT",
            "KORD",
            "2026-12-11",
            False,
            10.0,
            [14.0, 14.5, 13.5, 12.0, 10.5, 9.0, 8.0, 7.5, 7.0, 6.5, 6.0, 5.5, 5.0, 4.5, 4.0, 3.5, 3.0, 2.5, 2.0, 1.5, 1.0, 0.5, 0.0, -0.5],
            7.1,
            16.3,
            20.0,
            0.35,
            14.2,
            8.2,
            9.0,
            [0, 1, 2],
        ),
        (
            "evening_plateau",
            "FULL_SAT",
            "LFPB",
            "2026-12-11",
            True,
            18.0,
            [5, 5, 5, 5, 5, 5, 5.5, 6, 7, 8.5, 10, 11.5, 12.5, 13.2, 13.5, 13.0, 12.0, 11.0, 10.2, 9.5, 9.0, 8.5, 8.0, 7.8],
            8.5,
            16.9,
            -8.0,
            0.96,
            13.0,
            0.0,
            0.0,
            [0, 1, 2],
        ),
        (
            "nocturnal_warm_front",
            "FULL_SAT",
            "KSEA",
            "2026-12-11",
            False,
            19.0,
            [6, 6, 6, 6, 6, 6, 6, 6.5, 7, 8, 9, 10, 10.5, 10.8, 10.6, 10.2, 10.0, 10.4, 11.0, 11.8, 12.8, 13.6, 14.2, 14.6],
            7.8,
            16.3,
            -25.0,
            0.98,
            11.0,
            0.0,
            0.0,
            [0, 1],
        ),
        (
            "settlement_h23_zero_tail",
            "FULL_SAT",
            "LIMC",
            "2026-12-11",
            True,
            23.0,
            [4, 4, 4, 4, 4, 4, 4, 5, 6, 8, 10, 11, 12, 12.5, 12.2, 11.5, 10.5, 9.5, 8.5, 8.0, 7.5, 7.0, 6.5, 6.0],
            7.9,
            16.7,
            -55.0,
            1.0,
            12.0,
            6.0,
            9.0,
            [0, 1, 2],
        ),
        (
            "metar_only_no_sat_us_f",
            "METAR_ONLY_NO_SAT",
            "KLGA",
            "2026-12-11",
            False,
            14.0,
            [4, 4, 4, 4, 4, 4, 4.5, 5, 6, 7.5, 9, 10.5, 11.8, 12.4, 12.6, 12.2, 11.2, 10.0, 9.0, 8.2, 7.5, 7.0, 6.5, 6.0],
            7.2,
            16.5,
            24.0,
            0.78,
            12.2,
            0.4,
            1.0,
            [0, 1],
        ),
    ],
)
def test_v12_bit_exact_parity_across_regimes(
    case_name, mode, st, ev_date, is_int, h, c24, sr, ss, elev, tau0, rmax, cool, hrs, ex_idx
):
    art12 = seb_p1.validate_artifact(json.loads(ARTIFACT_V12_PATH.read_text(encoding="utf-8")))
    ordered = ["<=9", "10", "11", "12", "13", "14", ">=15"]
    intervals_map = {
        "<=9": (None, 9.5),
        "10": (9.5, 10.5),
        "11": (10.5, 11.5),
        "12": (11.5, 12.5),
        "13": (12.5, 13.5),
        "14": (13.5, 14.5),
        ">=15": (14.5, None),
    }
    prior_p0 = [0.05, 0.10, 0.20, 0.28, 0.20, 0.12, 0.05]

    tau_24, post_24, _fg, padv, texh = seb_p1.compute_p7_peak_hour_features(
        c24, h, sr, ss, tau0, elev, post_cut_orig=max(0.0, h - ss),
    )
    if case_name == "morning_normal_c":
        assert tau_24 == pytest.approx(tau0, abs=1e-12)
        assert padv < 0.05
        assert texh < 0.05
    if case_name == "nocturnal_warm_front":
        assert padv > 1.5
        assert tau_24 < tau0
    if case_name == "early_cold_front":
        assert tau_24 > tau0

    act0 = (0.15 + 0.85 * min(1.0, tau0 / 0.18)) * (1.0 - tau0)
    phi_27 = [0.0] * 27
    phi_27[0] = 0.25 * act0
    phi_27[1] = -0.10 * act0
    phi_27[16] = 0.65 * act0
    phi_27[24] = 0.35 * act0
    phi_29 = phi_27 + [padv, texh]
    xsc_tail7 = [0.1, 0.2, 0.05, 0.15, 0.10, padv * 0.25, texh]

    res = seb_p1.infer(
        artifact=art12,
        station_id=st,
        event_date=ev_date,
        evidence_mode=mode,
        ordered_buckets=ordered,
        bucket_intervals_c=intervals_map,
        prior_p0=prior_p0,
        p0_mu_c=12.1,
        excluded_indices=ex_idx,
        is_integer_metar=is_int,
        tau=tau_24,
        post_cut=post_24,
        c_fut_max_c=float(max(c24[int(h) :])),
        t_dev_c=0.4,
        rmax_c=rmax,
        cool_from_peak_c=cool,
        hours_since_peak=hrs,
        yday_err_c=-0.3,
        shape_spread_c=0.45,
        crit_trans=0.2,
        phi_mean=phi_29,
        x_scale_ua=xsc_tail7,
        tau_orig=tau0,
        local_hour=h,
    )

    ref_pseb, ref_p1 = _ref_p7_infer(
        art=art12,
        mode=mode,
        st=st,
        event_date=ev_date,
        ordered=ordered,
        intervals_map=intervals_map,
        prior_p0=prior_p0,
        ex_idx=ex_idx,
        is_int=is_int,
        tau_orig=tau0,
        tau_24=tau_24,
        post_cut_24=post_24,
        c_fut_max=float(max(c24[int(h) :])),
        t_dev=0.4,
        rmax=rmax,
        cool=cool,
        hrs=hrs,
        yday=-0.3,
        sp=0.45,
        ct=0.2,
        phi_29=phi_29,
        x_scale_v12_tail7=xsc_tail7,
        local_h=h,
    )

    prod_pseb = np.asarray(res["canonical_pseb_vec"], dtype=float)
    prod_p1 = np.asarray(res["probabilities_vec"], dtype=float)
    assert abs(float(prod_pseb.sum()) - 1.0) < 1e-12
    assert abs(float(prod_p1.sum()) - 1.0) < 1e-12
    assert float(np.max(np.abs(prod_pseb - ref_pseb))) < 1e-9, f"{case_name} P_seb parity failed"
    assert float(np.max(np.abs(prod_p1 - ref_p1))) < 1e-9, f"{case_name} P1 parity failed"

    if case_name == "settlement_h23_zero_tail":
        assert res["a2floor_w_tail"] == 0.0
    else:
        assert res["a2floor_w_tail"] > 0.0

    # Downstream canonical P_seb helper must match infer() to < 1e-9
    geom = {"ordered_buckets": ordered, "bucket_intervals_c": intervals_map}
    comp = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(
        geometry=geom,
        mu_lock_c=res["mixture_mu_lock_c"],
        dmu_break_c=res["mixture_dmu_break_c"],
        pi_break=res["mixture_pi_break"],
        sigma_fut_eff_c=res["sigma_fut_eff_c"],
        nu=res["nu"],
        tau=res["tau"],
        excluded_indices=res["excluded_indices"],
        is_integer_metar=is_int,
        w_tail=res["a2floor_w_tail"],
        loc_tail_c=res["a2floor_loc_c"],
        sigma_tail_c=res["a2floor_sigma_c"],
        nu_tail=res["a2floor_nu"],
    )
    assert comp is not None
    helper_vec = np.array([comp[1][b] for b in ordered], dtype=float)
    assert float(np.max(np.abs(helper_vec - prod_pseb))) < 1e-9


def test_v12_graceful_fallback_when_c_nat_24h_missing_or_nan():
    t24, p24, fg, padv, texh = seb_p1.compute_p7_peak_hour_features(None, 14.0, 7.0, 17.0, 0.72, 15.0, post_cut_orig=0.5)
    assert (t24, p24, fg, padv, texh) == (0.72, 0.5, 0.0, 0.0, 0.0)

    t24_n, p24_n, fg_n, padv_n, texh_n = seb_p1.compute_p7_peak_hour_features([float("nan")] * 24, 14.0, 7.0, 17.0, 0.65, 10.0, post_cut_orig=0.2)
    assert (t24_n, p24_n, fg_n, padv_n, texh_n) == (0.65, 0.2, 0.0, 0.0, 0.0)


def test_v12_decouples_predawn_warm_peak_from_daytime_post_peak_signal():
    """Predawn 00:53 warm-night peak (21.5°C) stays as hard floor (rmax_c), while
    morning warming (17.2°C -> 19.4°C at 10:53 local) must NOT trigger post_peak_signal!
    """
    from datetime import datetime, timezone

    c24 = [21.0, 20.5, 19.8, 19.0, 18.2, 17.6, 17.2, 17.5, 18.2, 19.2, 20.4, 21.5, 22.4, 23.0, 23.3, 23.0, 22.2, 21.0, 20.0, 19.2, 18.6, 18.0, 17.6, 17.2]
    # US Eastern (UTC-5 in Dec): 00:53 local = 05:53Z, 07:53 local = 12:53Z, 10:53 local = 15:53Z
    matched = {
        0: {"values": {"temp_c": 21.5}, "valid_at": datetime(2026, 12, 11, 5, 53, tzinfo=timezone.utc)},
        7: {"values": {"temp_c": 17.2}, "valid_at": datetime(2026, 12, 11, 12, 53, tzinfo=timezone.utc)},
        8: {"values": {"temp_c": 17.8}, "valid_at": datetime(2026, 12, 11, 13, 53, tzinfo=timezone.utc)},
        9: {"values": {"temp_c": 18.6}, "valid_at": datetime(2026, 12, 11, 14, 53, tzinfo=timezone.utc)},
        10: {"values": {"temp_c": 19.4}, "valid_at": datetime(2026, 12, 11, 15, 53, tzinfo=timezone.utc)},
    }
    st_morn = seb_p1.build_live_seb_state(
        station_id="KATL",
        event_date="2026-12-11",
        tz_name="America/New_York",
        hour=10,
        c_nat_24h=c24,
        matched_reports=matched,
        forecast_by_hour={},
        swobs_by_hour={},
        running_max_c=21.5,
        cooling_from_peak_c=2.1,
        hours_since_peak=10.0,
        yday_err_c=0.0,
        shape_spread_c=0.3,
        latest_local_hour=10.8833,
    )
    assert st_morn["cool_day_c"] == 0.0
    assert st_morn["hrs_since_day_peak"] == 0.0
    assert st_morn["phi_29"][12] == 0.0
    # Legacy phi_27[12] would have been 2.1 + 0.35*8 = 4.90
    assert st_morn["phi_27"][12] > 4.0

    # Genuine afternoon cooling (14:53 peak 24.0°C -> 16:53 22.0°C) MUST still activate smoothly
    matched_pm = {
        **matched,
        14: {"values": {"temp_c": 24.0}, "valid_at": datetime(2026, 12, 11, 19, 53, tzinfo=timezone.utc)},
        15: {"values": {"temp_c": 23.2}, "valid_at": datetime(2026, 12, 11, 20, 53, tzinfo=timezone.utc)},
        16: {"values": {"temp_c": 22.0}, "valid_at": datetime(2026, 12, 11, 21, 53, tzinfo=timezone.utc)},
    }
    st_pm = seb_p1.build_live_seb_state(
        station_id="KATL",
        event_date="2026-12-11",
        tz_name="America/New_York",
        hour=16,
        c_nat_24h=c24,
        matched_reports=matched_pm,
        forecast_by_hour={},
        swobs_by_hour={},
        running_max_c=24.0,
        cooling_from_peak_c=2.0,
        hours_since_peak=2.0,
        yday_err_c=0.0,
        shape_spread_c=0.3,
        latest_local_hour=16.8833,
    )
    assert st_pm["cool_day_c"] == pytest.approx(2.0, abs=1e-4)
    assert st_pm["hrs_since_day_peak"] == pytest.approx(2.0, abs=0.05)
    assert st_pm["phi_29"][12] > 1.9  # v20 D3a_P12_COOL_ONLY: gate_post_day (~0.988) * min(cool_day=2.0, 6.0)


def test_v12_same_report_wall_clock_refresh_is_bit_idempotent():
    """Repeated refreshes across wall-clock as_of_local_hour on the same report must produce bit-identical state & probabilities."""
    from datetime import datetime, timezone

    art = seb_p1.validate_artifact(
        json.loads((ROOT / "config/artifacts/p0_seb_bayes_v12.json").read_text(encoding="utf-8"))
    )
    c24 = [8.0 + 6.0 * math.sin(max(0.0, min(1.0, (h - 7.0) / 10.0)) * math.pi) for h in range(24)]
    rep_1653 = {
        "valid_at": datetime(2026, 12, 11, 23, 53, tzinfo=timezone.utc),
        "raw_text": "METAR KSEA 112353Z 18008KT 10SM FEW030 11/06 A3005 RMK AO2 T01110061 56012",
        "values": {
            "temp_c": 11.1,
            "dew_c": 6.1,
            "rh_pct": 71.0,
            "wind_mps": 4.1,
            "wind_direction_deg": 180.0,
            "visibility_m": 16093.0,
            "mos_low_cloud_proxy": 0.25,
            "mos_eff_cloud_proxy": 0.25,
            "optical_obscuration_proxy": 0.0,
            "precip_reported_in_body": 0,
        },
    }
    common = dict(
        station_id="KSEA",
        event_date="2026-12-11",
        tz_name="America/Los_Angeles",
        hour=16,
        c_nat_24h=c24,
        matched_reports={16: rep_1653},
        forecast_by_hour={},
        swobs_by_hour={},
        running_max_c=13.3,
        cooling_from_peak_c=2.2,
        hours_since_peak=2.0,
        yday_err_c=0.0,
        shape_spread_c=0.4,
        latest_report=rep_1653,
        latest_local_hour=16.8833,
        all_settling_reports=[rep_1653],
    )
    st_early = seb_p1.build_live_seb_state(**common, as_of_local_hour=16.90)
    st_late = seb_p1.build_live_seb_state(**common, as_of_local_hour=17.85)
    assert st_early["local_hour_for_tail"] == st_late["local_hour_for_tail"] == pytest.approx(16.8833, abs=1e-4)
    assert st_early["tau"] == st_late["tau"]
    assert st_early["tau_24h"] == st_late["tau_24h"]
    assert st_early["phi_29"] == st_late["phi_29"]
    assert st_early["x_scale_v12"] == st_late["x_scale_v12"]

    buckets = ["10°C or below", "11°C", "12°C", "13°C", "14°C or higher"]
    intervals = {
        "10°C or below": (None, 10.5),
        "11°C": (10.5, 11.5),
        "12°C": (11.5, 12.5),
        "13°C": (12.5, 13.5),
        "14°C or higher": (13.5, None),
    }
    prior = [0.05, 0.15, 0.30, 0.35, 0.15]
    probs = []
    for st_obj in (st_early, st_late):
        res = seb_p1.infer(
            artifact=art,
            station_id="KSEA",
            event_date="2026-12-11",
            evidence_mode="FULL_SAT",
            ordered_buckets=buckets,
            bucket_intervals_c=intervals,
            prior_p0=prior,
            p0_mu_c=max(c24),
            excluded_indices=[0, 1, 2],
            is_integer_metar=False,
            tau=st_obj["tau_24h"],
            post_cut=st_obj["post_cut_24h"],
            c_fut_max_c=st_obj["c_fut_max_c"],
            t_dev_c=st_obj["t_dev_01_c"] if st_obj["t_dev_01_c"] is not None else st_obj["t_dev_c"],
            rmax_c=13.3,
            cool_from_peak_c=st_obj["cool_day_c"],
            hours_since_peak=st_obj["hrs_since_day_peak"],
            yday_err_c=0.0,
            shape_spread_c=0.4,
            crit_trans=st_obj["crit_trans"],
            phi_mean=st_obj["phi_29"],
            x_scale_ua=st_obj["x_scale_v12"],
            t_dev_01_c=st_obj["t_dev_01_c"],
            tau_orig=st_obj["tau"],
            local_hour=st_obj["local_hour_for_tail"],
        )
        probs.append(res["probabilities"])
    max_dp = max(abs(probs[0][b] - probs[1][b]) for b in buckets)
    assert max_dp == 0.0


def test_p7_peak_hour_features_continuous_without_floor_jump():
    """compute_p7_peak_hour_features must be bit-identical at integer hours and continuous across integer boundaries."""
    c24 = [10.0] * 11 + [20.76, 22.65, 23.66, 23.74, 23.49, 22.8, 21.5, 20.0, 18.5, 17.0, 16.0, 15.0, 14.0]
    out_exact = seb_p1.compute_p7_peak_hour_features(c24, 12.0, 6.8, 16.7, 0.55, 32.0, post_cut_orig=0.0)
    out_just_before = seb_p1.compute_p7_peak_hour_features(c24, 11.999, 6.8, 16.7, 0.55, 32.0, post_cut_orig=0.0)
    # No 1-hour floor discontinuity in fut_gain or post_pk_adv across 11.999 -> 12.0
    assert abs(out_exact[2] - out_just_before[2]) < 0.01
    assert abs(out_exact[3] - out_just_before[3]) < 0.01


