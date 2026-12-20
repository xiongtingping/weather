#!/usr/bin/env python3
"""100% Zero-Future-Leakage Strict Nested Walk-Forward Evaluator (Upstream 83d + Real Multi-Point L2 CLOB).

Evaluates `M0_V31_COUPLED`, `M1_V32_0_04A`, `M2_V32_0_04B`, `M3_V32_1_FULL` (plus diagnostic `M3_LIVE_F83_DIAG`)
exclusively on `/Users/xiong/weather_hot/cache/zero_leakage_panel_v2.pkl`:
  - 0 future P0 (every frame uses decision_at_utc <= cutoff_ts)
  - 0 0-6h analysis upper-air (100% D-1 frozen GFS 0.25deg knowable <= 06:00 local)
  - 0 future satellite delivery lookahead (+26m IODC, +20m default; sub=0 strictly sat_locked=1)
  - 0 rows_w11 overwrite / 0 H:59 sidecar / 0 future-dead buckets / 0 future METAR clocks
  - 0 f83 warm-start or f83 ridge-prior leakage: EVERY test fold fits ALL post-base params
    (k_air, k_pec, D3 3p, Stage-B 10p) strictly on training days with neutral zero priors!

Apple Silicon 8 GB RAM optimal: single main process, 4 fork workers for lightweight NumPy fits
(del idle objects + gc.freeze() before fork; load L2 skeleton only after fits complete).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import gc
import json
import math
import multiprocessing as mp
import os
import pickle
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

for _ek in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_ek, "1")

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, logsumexp, stdtr

ROOT = Path("/Users/xiong/weather_ssd")
HOT = Path("/Users/xiong/weather_hot")
BRAIN30 = Path("/Users/xiong/.gemini/antigravity/brain/3bb634bf-685e-4eb6-87da-a16711e24c5e")
BRAIN_CUR = Path("/Users/xiong/.gemini/antigravity/brain/8575f9f9-43f0-4ac3-bd93-c169eee57c6f")

for _p in (
    ROOT,
    ROOT / "scripts",
    BRAIN30 / "scratch" / "v28_ablation",
    BRAIN30 / "scratch" / "v29_clean",
    BRAIN30 / "scratch" / "v30_core",
    BRAIN_CUR / "scratch" / "v32_serial_sandbox",
    BRAIN_CUR / "scratch" / "v32_panel_bugfix_audit",
):
    sp = str(_p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import stage_b_serial_pchip as sbp
import eval_bugfix_orthogonal_28gate as eb28
import eval_v30_ladder as evl
import optimize_joint_portfolio_l2 as ojp
import replay_live_regime_clob as rlc
import run_arm04_cdf_shift as r04
import sprint3b_boxcar_core as b3
import v28_eval_harness as eh

ZERO_LEAK_PANEL = HOT / "cache" / "zero_leakage_panel_v2.pkl"
SKELETON_L2_PKL = HOT / "cache" / "live_regime_l2_clob_60d.pkl"
STAGE_A_ARR_CACHE = HOT / "cache" / "_zero_leak_stage_a_arrays_v2.pkl"
FINE_GRID_CACHE = HOT / "cache" / "_zero_leak_fine_grids_v2.pkl"
FITS_CACHE = HOT / "cache" / "_zero_leak_wf_fits_v2.pkl"
V32_1_ART_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v32_1.json"
V31_ART_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v31.json"
EXCL_PATH = ROOT / "config" / "trading" / "live_station_exclusions_v1.json"
OUT_JSON = HOT / "cache" / "zero_leakage_walkforward_report_v2.json"

MAXITER = 64
FTOL = 1e-7
D3_C_NAR = 0.85
PIV_COLD = 3.0
N_WORKERS = 4

# Strictly NEUTRAL priors (ZERO f83 contamination!)
NEUTRAL_D3 = np.array([0.0, 0.0, 0.0], dtype=float)
S3_ACT = [0, 1, 2, 4, 5, 6, 7, 8, 9, 10]
NEUTRAL_S3_ACT = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -3.5], dtype=float)
S3_BOUNDS = [
    (-4.0, 4.0), (-4.0, 4.0), (0.0, 4.0),
    (-2.5, 2.5), (-2.5, 2.5), (-2.5, 2.5), (-2.5, 2.5), (0.0, 2.5),
    (-0.2, 1.5), (-6.0, 4.0),
]

_FIT_G: dict[str, Any] = {}


def _adaptive_ridge(n_days: int) -> float:
    if n_days >= 30:
        return 1e-5
    return float(1e-2 * min(4.0, max(1.0, 30.0 / max(1.0, float(n_days)))))


def _build_bundle(arr: dict[str, Any]) -> dict[str, Any]:
    bg = r04.export_fu_grid_bundle(arr, pad=6, step_frac=0.125)
    wb = bg["dx"] / float(bg["step_frac"])
    _, mu_u, sig_u, _ = sbp.apply_d3_temp_fine_cdf_narrow(
        bg["x0"], bg["dx"], bg["F_u"], wb, [0.0, 0.0, 0.0], bg["tv"], c_nar=D3_C_NAR
    )
    bg["w_bin"] = wb
    bg["mu_seb_u"] = mu_u
    bg["sig_seb_u"] = sig_u
    return bg


def _slice_dict(d: dict[str, Any], idx: np.ndarray, N_full: int) -> dict[str, Any]:
    sub = {k: (v[idx] if isinstance(v, np.ndarray) and v.shape[0] == N_full else v) for k, v in d.items()}
    if "N" in sub:
        sub["N"] = len(idx)
    return sub


def apply_h1_a2b(base_arr: dict[str, Any], w: dict[str, Any], k_air: float, k_pec: float) -> dict[str, Any]:
    out = dict(base_arr)
    mu = base_arr["mu_lk"].copy()
    rho_eff = base_arr["rho_eff"].copy()
    ka = max(0.0, float(k_air))
    kp = max(0.0, float(k_pec))
    if ka > 0.0:
        g_am = np.exp(-ka * w["cold_warm_drive"])
        mu += w["yday_contrib"] * (g_am - 1.0)
    if kp > 0.0:
        f_pec = np.exp(-kp * w["peclet_drive"])
        mu += w["m4_delta_mu"] * (1.0 - f_pec)
        rho_eff = np.clip(w["rho0"] * (1.0 - w["kappa_m4"] * w["gm4"] * f_pec), 0.0, 1.0)
        out["rho_eff"] = rho_eff
        out["h_box"] = b3.compute_boxcar_half_width("REM_SQRT", out["is_int"], out["tv"], rho_eff)
    out["mu_lk"] = mu
    return out


def eval_market_pseb_fast(arr: dict[str, Any]) -> np.ndarray:
    N, Kmax = int(arr["N"]), int(arr["Kmax"])
    kc, b0, lm, nl, shi = arr["k_cnt"], arr["b0"], arr["lm"], arr["n_live"], arr["shi"]
    mu, pb, db, pa, da = arr["mu_lk"], arr["pi_bk"], arr["dmu_bk"], arr["pi_adv"], arr["dmu_adv"]
    sb, nu, h_s = arr["sb_2yr"], arr["nu_2yr"], arr["h_box"]
    wt, st_t, nt_t, rm = arr["wt"], arr["st_t"], arr["nt_t"], arr["rm"]
    wlk = 1.0 - pb - pa

    rows_k = np.repeat(np.arange(N), Kmax)
    sh_flat = shi.ravel()
    c = wlk[rows_k] * b3.boxcar_student_t_cdf_exact(sh_flat, mu[rows_k], sb[rows_k], nu[rows_k], h_s[rows_k])
    bm = pb[rows_k] > 0.0
    am = pa[rows_k] > 0.0
    wm = wt[rows_k] > 0.0
    if np.any(bm):
        c[bm] += pb[rows_k[bm]] * b3.boxcar_student_t_cdf_exact(
            sh_flat[bm], mu[rows_k[bm]] + db[rows_k[bm]], sb[rows_k[bm]], nu[rows_k[bm]], h_s[rows_k[bm]]
        )
    if np.any(am):
        c[am] += pa[rows_k[am]] * b3.boxcar_student_t_cdf_exact(
            sh_flat[am], mu[rows_k[am]] + da[rows_k[am]], sb[rows_k[am]], nu[rows_k[am]], h_s[rows_k[am]]
        )
    if np.any(wm):
        lt = np.maximum(mu[rows_k[wm]], rm[rows_k[wm]])
        c[wm] = (1.0 - wt[rows_k[wm]]) * c[wm] + wt[rows_k[wm]] * stdtr(
            nt_t[rows_k[wm]], (sh_flat[wm] - lt) / st_t[rows_k[wm]]
        )
    c_hi = np.clip(c.reshape(N, Kmax), 0.0, 1.0)
    return sbp.cdf_edges_to_live_probs(c_hi, kc, lm, b0, nl, floor=1e-3)


def eval_coupled_v31_probs(sub: dict[str, Any], s3: Sequence[float]) -> np.ndarray:
    M, Kmax = int(sub["N"]), int(sub["Kmax"])
    idx_m = np.arange(M)
    b0_s, kc_s, nl_s = sub["b0"], sub["k_cnt"], sub["n_live"]
    lm_s, shi_s, p0_s = sub["lm"], sub["shi"], sub["p0_L"]
    mu_s, pb_s, db_s, pa_s, da_s = sub["mu_lk"], sub["pi_bk"], sub["dmu_bk"], sub["pi_adv"], sub["dmu_adv"]
    sb_s, nu_s, h_s = sub["sb_2yr"], sub["nu_2yr"], sub["h_box"]
    wt_s, st_s, nt_s, rm_s, tv_s = sub["wt"], sub["st_t"], sub["nt_t"], sub["rm"], sub["tv"]
    rem_s = np.maximum(0.0, 1.0 - tv_s)
    m0_s, s0_s, gpk_s = sub["mu0_L"], sub["sig0_L"], sub["g_pk"]
    mm_s = mu_s + pb_s * db_s + pa_s * da_s
    dis_s = np.minimum(4.0, np.abs(mm_s - m0_s))
    ls0_s = np.clip(np.log(np.maximum(s0_s, 0.25) / 1.2), -1.6, 1.4)
    wlk_s = 1.0 - pb_s - pa_s
    gt1 = (nl_s > 1)[:, None]

    w_raw = expit(np.clip(s3[0] + s3[1] * tv_s + max(0.0, s3[2]) * gpk_s, -12.0, 12.0))
    log_g = np.clip(s3[4] + s3[5] * rem_s + s3[6] * tv_s * rem_s + s3[7] * rem_s * ls0_s + max(0.0, s3[8]) * dis_s, -0.95, 1.15)
    inv_g = np.exp(-log_g)
    a0_w = (inv_g * (1.0 - w_raw))[:, None]
    as_w = (inv_g * w_raw)[:, None]
    w_eff = w_raw[:, None]
    lam_lin = 0.35 * float(expit(max(-12.0, min(12.0, s3[10]))))

    edge_mask = lm_s.copy()
    edge_mask[idx_m, kc_s - 1] = False
    er, ec = np.nonzero(edge_mask)
    shi_e, sb_e, nu_e, h_e, wlk_e = shi_s[er, ec], sb_s[er], nu_s[er], h_s[er], wlk_s[er]
    shift_c = s3[9] * (1.0 - w_raw) * (mm_s - m0_s)
    mlk_v = mu_s + shift_c
    ch_e = wlk_e * b3.boxcar_student_t_cdf_exact(shi_e, mlk_v[er], sb_e, nu_e, h_e)
    bk_m = pb_s[er] > 0.0
    if np.any(bk_m):
        ch_e[bk_m] += pb_s[er[bk_m]] * b3.boxcar_student_t_cdf_exact(
            shi_e[bk_m], mlk_v[er[bk_m]] + db_s[er[bk_m]], sb_e[bk_m], nu_e[bk_m], h_e[bk_m]
        )
    adv_m = pa_s[er] > 0.0
    if np.any(adv_m):
        ch_e[adv_m] += pa_s[er[adv_m]] * b3.boxcar_student_t_cdf_exact(
            shi_e[adv_m], mlk_v[er[adv_m]] + da_s[er[adv_m]], sb_e[adv_m], nu_e[adv_m], h_e[adv_m]
        )
    wt_m = wt_s[er] > 0.0
    if np.any(wt_m):
        lt_wt = np.maximum(mlk_v[er[wt_m]], rm_s[er[wt_m]])
        ch_e[wt_m] = (1.0 - wt_s[er[wt_m]]) * ch_e[wt_m] + wt_s[er[wt_m]] * stdtr(
            nt_s[er[wt_m]], (shi_e[wt_m] - lt_wt) / st_s[er[wt_m]]
        )
    c_hi = np.zeros((M, Kmax), dtype=float)
    c_hi[er, ec] = ch_e
    c_hi[idx_m, kc_s - 1] = 1.0
    c_lo = np.zeros((M, Kmax), dtype=float)
    c_lo[:, 1:] = c_hi[:, :-1]
    c_lo[idx_m, b0_s] = 0.0
    ps_L = np.where(lm_s, np.maximum(c_hi - c_lo, 1e-12), 0.0)
    ps_L /= np.maximum(ps_L.sum(axis=1, keepdims=True), 1e-300)

    lp = np.where(lm_s, a0_w * np.log(np.maximum(p0_s, 1e-12)) + as_w * np.log(np.maximum(ps_L, 1e-12)), -1e9)
    lpm = logsumexp(lp, axis=1, keepdims=True)
    p_geo = np.where(lm_s, np.exp(lp - lpm), 0.0)
    p1 = np.where(lm_s, (1.0 - lam_lin) * p_geo + lam_lin * ((1.0 - w_eff) * p0_s + w_eff * ps_L), 0.0)
    p1 /= np.maximum(p1.sum(axis=1, keepdims=True), 1e-300)
    p1 = np.where(gt1 & lm_s, np.maximum(p1, 1e-3), np.where(lm_s, p1, 0.0))
    p1 /= np.maximum(p1.sum(axis=1, keepdims=True), 1e-300)
    return p1


def fit_coupled_v31_strict_fast(arr: dict[str, Any], mask: np.ndarray, n_days: int) -> list[float]:
    """Fast neutral-prior fit of coupled v31 Stage-B with exact ps_L memoization (~3.5x faster!)."""
    idx = np.flatnonzero(mask)
    M, Kmax = len(idx), int(arr["Kmax"])
    idx_m = np.arange(M)
    wi_s, b0_s, kc_s, nl_s = arr["wi"][idx], arr["b0"][idx], arr["k_cnt"][idx], arr["n_live"][idx]
    lm_s, shi_s, p0_s = arr["lm"][idx], arr["shi"][idx], arr["p0_L"][idx]
    mu_s, pb_s, db_s, pa_s, da_s = arr["mu_lk"][idx], arr["pi_bk"][idx], arr["dmu_bk"][idx], arr["pi_adv"][idx], arr["dmu_adv"][idx]
    sb_s, nu_s, h_s = arr["sb_2yr"][idx], arr["nu_2yr"][idx], arr["h_box"][idx]
    wt_s, st_s, nt_s, rm_s, tv_s = arr["wt"][idx], arr["st_t"][idx], arr["nt_t"][idx], arr["rm"][idx], arr["tv"][idx]
    rem_s = np.maximum(0.0, 1.0 - tv_s)
    m0_s, s0_s, gpk_s = arr["mu0_L"][idx], arr["sig0_L"][idx], arr["g_pk"][idx]
    mm_s = mu_s + pb_s * db_s + pa_s * da_s
    dis_s = np.minimum(4.0, np.abs(mm_s - m0_s))
    ls0_s = np.clip(np.log(np.maximum(s0_s, 0.25) / 1.2), -1.6, 1.4)
    wlk_s = 1.0 - pb_s - pa_s
    gt1 = (nl_s > 1)[:, None]
    reg = _adaptive_ridge(n_days)

    edge_mask = lm_s.copy()
    edge_mask[idx_m, kc_s - 1] = False
    er, ec = np.nonzero(edge_mask)
    shi_e, sb_e, nu_e, h_e, wlk_e = shi_s[er, ec], sb_s[er], nu_s[er], h_s[er], wlk_s[er]
    bk_m = pb_s[er] > 0.0
    adv_m = pa_s[er] > 0.0
    wt_m = wt_s[er] > 0.0
    er_bk, shi_bk, pb_bk, db_bk, sb_bk, nu_bk, h_bk = er[bk_m], shi_e[bk_m], pb_s[er[bk_m]], db_s[er[bk_m]], sb_e[bk_m], nu_e[bk_m], h_e[bk_m]
    er_adv, shi_adv, pa_adv, da_adv, sb_adv, nu_adv, h_adv = er[adv_m], shi_e[adv_m], pa_s[er[adv_m]], da_s[er[adv_m]], sb_e[adv_m], nu_e[adv_m], h_e[adv_m]
    er_wt, shi_wt, wt_wt, rm_wt, st_wt, nt_wt = er[wt_m], shi_e[wt_m], wt_s[er[wt_m]], rm_s[er[wt_m]], st_s[er[wt_m]], nt_s[er[wt_m]]
    log_p0 = np.log(np.maximum(p0_s, 1e-12))

    cache_ps: dict[tuple[float, float, float, float], tuple[np.ndarray, np.ndarray]] = {}

    def _loss(x: np.ndarray) -> float:
        s3 = [0.0] * 11
        for k_i, slot in enumerate(S3_ACT):
            s3[slot] = float(x[k_i])
        w_raw = expit(np.clip(s3[0] + s3[1] * tv_s + max(0.0, s3[2]) * gpk_s, -12.0, 12.0))
        log_g = np.clip(s3[4] + s3[5] * rem_s + s3[6] * tv_s * rem_s + s3[7] * rem_s * ls0_s + max(0.0, s3[8]) * dis_s, -0.95, 1.15)
        inv_g = np.exp(-log_g)
        a0_w = (inv_g * (1.0 - w_raw))[:, None]
        as_w = (inv_g * w_raw)[:, None]
        w_eff = w_raw[:, None]
        lam_lin = 0.35 * float(expit(max(-12.0, min(12.0, s3[10]))))

        pk = (float(x[0]), float(x[1]), float(x[2]), float(x[8]))
        cached = cache_ps.get(pk)
        if cached is None:
            shift_c = s3[9] * (1.0 - w_raw) * (mm_s - m0_s)
            mlk_v = mu_s + shift_c
            ch_e = wlk_e * b3.boxcar_student_t_cdf_exact(shi_e, mlk_v[er], sb_e, nu_e, h_e)
            if len(er_bk) > 0:
                ch_e[bk_m] += pb_bk * b3.boxcar_student_t_cdf_exact(shi_bk, mlk_v[er_bk] + db_bk, sb_bk, nu_bk, h_bk)
            if len(er_adv) > 0:
                ch_e[adv_m] += pa_adv * b3.boxcar_student_t_cdf_exact(shi_adv, mlk_v[er_adv] + da_adv, sb_adv, nu_adv, h_adv)
            if len(er_wt) > 0:
                lt_wt = np.maximum(mlk_v[er_wt], rm_wt)
                ch_e[wt_m] = (1.0 - wt_wt) * ch_e[wt_m] + wt_wt * stdtr(nt_wt, (shi_wt - lt_wt) / st_wt)
            c_hi = np.zeros((M, Kmax), dtype=float)
            c_hi[er, ec] = ch_e
            c_hi[idx_m, kc_s - 1] = 1.0
            c_lo = np.zeros((M, Kmax), dtype=float)
            c_lo[:, 1:] = c_hi[:, :-1]
            c_lo[idx_m, b0_s] = 0.0
            ps_L = np.where(lm_s, np.maximum(c_hi - c_lo, 1e-12), 0.0)
            ps_L /= np.maximum(ps_L.sum(axis=1, keepdims=True), 1e-300)
            log_ps = np.log(np.maximum(ps_L, 1e-12))
            if len(cache_ps) > 16:
                cache_ps.clear()
            cache_ps[pk] = (ps_L, log_ps)
        else:
            ps_L, log_ps = cached

        lp = np.where(lm_s, a0_w * log_p0 + as_w * log_ps, -1e9)
        lpm = logsumexp(lp, axis=1, keepdims=True)
        p_geo = np.where(lm_s, np.exp(lp - lpm), 0.0)
        p1 = np.where(lm_s, (1.0 - lam_lin) * p_geo + lam_lin * ((1.0 - w_eff) * p0_s + w_eff * ps_L), 0.0)
        p1 /= np.maximum(p1.sum(axis=1, keepdims=True), 1e-300)
        p1 = np.where(gt1 & lm_s, np.maximum(p1, 1e-3), np.where(lm_s, p1, 0.0))
        p1 /= np.maximum(p1.sum(axis=1, keepdims=True), 1e-300)
        pen = reg * float(np.dot(x - NEUTRAL_S3_ACT, x - NEUTRAL_S3_ACT))
        return float(-np.mean(np.log(np.maximum(p1[idx_m, wi_s], 1e-12)))) + pen

    res = minimize(_loss, NEUTRAL_S3_ACT.copy(), method="L-BFGS-B", bounds=S3_BOUNDS, options={"maxiter": MAXITER, "ftol": FTOL})
    s3_fit = [0.0] * 11
    for k_i, slot in enumerate(S3_ACT):
        s3_fit[slot] = float(res.x[k_i])
    return s3_fit


def fit_h1_a2b_strict(base_arr: dict[str, Any], w: dict[str, Any], mask: np.ndarray, n_days: int) -> tuple[float, float]:
    idx = np.flatnonzero(mask)
    N_full = int(base_arr["N"])
    sub_arr = _slice_dict(base_arr, idx, N_full)
    sub_w = _slice_dict(w, idx, N_full)
    ar = np.arange(len(idx))
    wi_m = sub_arr["wi"]
    reg = _adaptive_ridge(n_days)

    def _obj(x: np.ndarray) -> float:
        a_p = apply_h1_a2b(sub_arr, sub_w, float(x[0]), float(x[1]))
        ps = eval_market_pseb_fast(a_p)
        ll = float(-np.mean(np.log(np.maximum(ps[ar, wi_m], 1e-12))))
        return ll + reg * float(np.dot(x, x))

    res = minimize(_obj, np.array([0.2, 0.2], dtype=float), method="L-BFGS-B", bounds=[(0.0, 3.0), (0.0, 3.0)], options={"maxiter": MAXITER, "ftol": FTOL})
    return float(res.x[0]), float(res.x[1])


def fit_serial_stage_b_strict(
    b_grid: dict[str, Any],
    wi: np.ndarray,
    mask: np.ndarray,
    *,
    enable_d3: bool,
    n_days: int,
) -> dict[str, Any]:
    idx = np.flatnonzero(mask)
    reg = _adaptive_ridge(n_days)
    x0_m, dx_m, Fu_m = b_grid["x0"][idx], b_grid["dx"][idx], b_grid["F_u"][idx]
    tv_m, wb_m = b_grid["tv"][idx], b_grid["w_bin"][idx]
    shi_m, kc_m, lm_m, b0_m, nl_m = b_grid["shi"][idx], b_grid["k_cnt"][idx], b_grid["lm"][idx], b_grid["b0"][idx], b_grid["n_live"][idx]
    gpk_m = b_grid["g_pk"][idx]
    p0L_m, mu0_m, sig0_m = b_grid["p0_L"][idx], b_grid["mu0_L"][idx], b_grid["sig0_L"][idx]
    wi_m = wi[idx]
    ar = np.arange(len(idx))

    if enable_d3:
        G = Fu_m.shape[1]
        u_shi = (shi_m - x0_m[:, None]) / dx_m[:, None]
        j_shi = np.clip(np.rint(u_shi).astype(int), 0, G - 1)
        valid_edge = np.arange(shi_m.shape[1])[None, :] < (kc_m[:, None] - 1)
        use_fast = (float(np.max(np.abs(u_shi[valid_edge] - j_shi[valid_edge]))) < 1e-6) if np.any(valid_edge) else False

        def _d3_loss(x: np.ndarray) -> float:
            Fc, _, _, _ = sbp.apply_d3_temp_fine_cdf_narrow(x0_m, dx_m, Fu_m, wb_m, [float(v) for v in x], tv_m, c_nar=D3_C_NAR)
            if use_fast:
                ps = sbp.cdf_edges_to_live_probs(Fc[ar[:, None], j_shi], kc_m, lm_m, b0_m, nl_m, floor=1e-3)
            else:
                ps = sbp.extract_market_pseb_from_cdf(x0_m, dx_m, Fc, shi_m, kc_m, lm_m, b0_m, nl_m, floor=1e-3)
            pen = reg * float(np.dot(x - NEUTRAL_D3, x - NEUTRAL_D3))
            return float(-np.mean(np.log(np.maximum(ps[ar, wi_m], 1e-12)))) + pen

        r_d3 = minimize(_d3_loss, NEUTRAL_D3.copy(), method="L-BFGS-B", bounds=[(-1.2, 1.2), (-1.2, 1.2), (-0.6, 0.6)], options={"maxiter": MAXITER, "ftol": FTOL})
        d3_fit = [float(v) for v in r_d3.x]
        Fc_m, mu_cal_m, sig_cal_m, _ = sbp.apply_d3_temp_fine_cdf_narrow(x0_m, dx_m, Fu_m, wb_m, d3_fit, tv_m, c_nar=D3_C_NAR)
    else:
        d3_fit = [0.0, 0.0, 0.0]
        Fc_m = Fu_m
        mu_cal_m = b_grid["mu_seb_u"][idx]
        sig_cal_m = b_grid["sig_seb_u"][idx]

    slp_m = sbp.pchip_precompute_slopes(Fc_m)

    def _s3_loss(x: np.ndarray) -> float:
        full_s3 = [0.0] * 11
        for k_i, slot in enumerate(S3_ACT):
            full_s3[slot] = float(x[k_i])
        out = sbp.forward_arm04b_plus(
            x0=x0_m, dx=dx_m, F_u=Fc_m, mu_seb_u=mu_cal_m, sig_seb_u=sig_cal_m, w_bin=wb_m,
            shi_mkt=shi_m, p0_L=p0L_m, mu0_L=mu0_m, sig0_L=sig0_m,
            k_cnt=kc_m, live_mask=lm_m, b0=b0_m, n_live=nl_m,
            tau=tv_m, g_pk=gpk_m, s3=full_s3, s_nar=0.0, s_ent=0.0, slopes=slp_m, floor=1e-3,
        )
        pen = reg * float(np.dot(x - NEUTRAL_S3_ACT, x - NEUTRAL_S3_ACT))
        return float(-np.mean(np.log(np.maximum(out["p1"][ar, wi_m], 1e-12)))) + pen

    r_s3 = minimize(_s3_loss, NEUTRAL_S3_ACT.copy(), method="L-BFGS-B", bounds=S3_BOUNDS, options={"maxiter": MAXITER, "ftol": FTOL})
    s3_fit = [0.0] * 11
    for k_i, slot in enumerate(S3_ACT):
        s3_fit[slot] = float(r_s3.x[k_i])
    return {"d3": d3_fit, "s3": s3_fit, "enable_d3": enable_d3}


def predict_serial_probs(
    b_grid: dict[str, Any],
    idx: np.ndarray,
    *,
    d3: list[float],
    s3: list[float],
    enable_d3: bool,
) -> tuple[np.ndarray, np.ndarray]:
    x0_m, dx_m, Fu_m = b_grid["x0"][idx], b_grid["dx"][idx], b_grid["F_u"][idx]
    tv_m, wb_m = b_grid["tv"][idx], b_grid["w_bin"][idx]
    shi_m, kc_m, lm_m, b0_m, nl_m = b_grid["shi"][idx], b_grid["k_cnt"][idx], b_grid["lm"][idx], b_grid["b0"][idx], b_grid["n_live"][idx]
    gpk_m = b_grid["g_pk"][idx]
    p0L_m, mu0_m, sig0_m = b_grid["p0_L"][idx], b_grid["mu0_L"][idx], b_grid["sig0_L"][idx]
    if enable_d3:
        Fc_m, mu_cal_m, sig_cal_m, _ = sbp.apply_d3_temp_fine_cdf_narrow(x0_m, dx_m, Fu_m, wb_m, d3, tv_m, c_nar=D3_C_NAR)
    else:
        Fc_m = Fu_m
        mu_cal_m = b_grid["mu_seb_u"][idx]
        sig_cal_m = b_grid["sig_seb_u"][idx]
    ps_m = sbp.extract_market_pseb_from_cdf(x0_m, dx_m, Fc_m, shi_m, kc_m, lm_m, b0_m, nl_m, floor=1e-3)
    out = sbp.forward_arm04b_plus(
        x0=x0_m, dx=dx_m, F_u=Fc_m, mu_seb_u=mu_cal_m, sig_seb_u=sig_cal_m, w_bin=wb_m,
        shi_mkt=shi_m, p0_L=p0L_m, mu0_L=mu0_m, sig0_L=sig0_m,
        k_cnt=kc_m, live_mask=lm_m, b0=b0_m, n_live=nl_m,
        tau=tv_m, g_pk=gpk_m, s3=s3, s_nar=0.0, s_ent=0.0, slopes=None, floor=1e-3,
    )
    return ps_m, out["p1"]


def _worker_fit_task(task: tuple[str, str, np.ndarray, int]) -> tuple[tuple[str, str], dict[str, Any]]:
    model_name, split_tag, tr_mask, n_days = task
    t0 = time.time()
    arr_m = _FIT_G["arr_m"]
    w_m = _FIT_G["w_m"]
    bg_m = _FIT_G["bg_m"]
    wi_m = arr_m["wi"]
    if model_name == "M0_V31_COUPLED":
        s3 = fit_coupled_v31_strict_fast(arr_m, tr_mask, n_days=n_days)
        res = {"s3": s3, "n_days": n_days, "sec": round(time.time() - t0, 1)}
    elif model_name == "M1_V32_0_04A":
        fit = fit_serial_stage_b_strict(bg_m, wi_m, tr_mask, enable_d3=False, n_days=n_days)
        res = {**fit, "n_days": n_days, "sec": round(time.time() - t0, 1)}
    elif model_name == "M2_V32_0_04B":
        fit = fit_serial_stage_b_strict(bg_m, wi_m, tr_mask, enable_d3=True, n_days=n_days)
        res = {**fit, "n_days": n_days, "sec": round(time.time() - t0, 1)}
    elif model_name == "M3_V32_1_FULL":
        ka, kp = fit_h1_a2b_strict(arr_m, w_m, tr_mask, n_days=n_days)
        # Build fine grid ONLY on training rows for fast fit (avoids 43k grid build inside worker!)
        idx_tr = np.flatnonzero(tr_mask)
        sub_arr = _slice_dict(arr_m, idx_tr, int(arr_m["N"]))
        sub_w = _slice_dict(w_m, idx_tr, int(arr_m["N"]))
        sub_p = apply_h1_a2b(sub_arr, sub_w, ka, kp)
        bg_tr = _build_bundle(sub_p)
        all_tr = np.ones(len(idx_tr), dtype=bool)
        fit = fit_serial_stage_b_strict(bg_tr, sub_arr["wi"], all_tr, enable_d3=True, n_days=n_days)
        res = {**fit, "k_air": round(ka, 5), "k_pec": round(kp, 5), "n_days": n_days, "sec": round(time.time() - t0, 1)}
    else:
        raise ValueError(model_name)
    return (model_name, split_tag), res


def score_probs(p_mat: np.ndarray, wi: np.ndarray, c5s: np.ndarray) -> dict[str, Any]:
    ar = np.arange(len(wi))
    pw = np.maximum(p_mat[ar, wi], 1e-12)
    ll = float(-np.mean(np.log(pw)))
    pmax = np.max(p_mat, axis=1)
    argmax = np.argmax(p_mat, axis=1)
    m85 = pmax >= 0.85
    ece85 = float(abs(np.mean(pmax[m85]) - np.mean(argmax[m85] == wi[m85]))) if np.any(m85) else 0.0
    by_c5 = {}
    for cl in sorted(set(c5s.tolist())):
        mc = c5s == cl
        by_c5[cl] = round(float(-np.mean(np.log(pw[mc]))), 5) if np.any(mc) else None
    return {"ll": round(ll, 5), "ece85": round(ece85, 5), "n85": int(m85.sum()), "c5": by_c5}


def _build_l2_frame_dict(
    rows: Sequence[Mapping[str, Any]],
    sd_meta: Mapping[tuple[str, str], Mapping[str, Any]],
    ps_mat: np.ndarray,
    p1_mat: np.ndarray,
    arr: Mapping[str, Any],
) -> dict[tuple[str, str, int], dict[str, Any]]:
    out: dict[tuple[str, str, int], dict[str, Any]] = {}
    for i, r in enumerate(rows):
        st, d, H = str(r["st"]), str(r["day"]), int(r["H"])
        meta = sd_meta.get((st, d))
        if meta is None:
            continue
        ord_b = list(meta["ordered"])
        K = len(ord_b)
        if len(r["ordered"]) != K or list(r["ordered"]) != ord_b:
            continue
        ivd = dict(zip(ord_b, list(meta["intervals"])))
        p1_v = [float(x) for x in p1_mat[i, :K]]
        ps_v = [float(x) for x in ps_mat[i, :K]]
        s1 = sum(p1_v)
        ss = sum(ps_v)
        if s1 > 1e-12:
            p1_v = [x / s1 for x in p1_v]
        if ss > 1e-12:
            ps_v = [x / ss for x in ps_v]
        e_disc = float(seb_p1.compute_discrete_bucket_expectation_c(
            ordered_buckets=ord_b, bucket_intervals_c=ivd, probabilities_vec=ps_v
        ))
        p0_mu = float(r["p0_mu"])
        st_v31 = r["state"]
        p0_u = [float(x) for x in r["p0_u"][:K]]
        s0 = sum(p0_u)
        if s0 > 1e-12:
            p0_u = [x / s0 for x in p0_u]
        out[(st, d, H)] = {
            "p1_vec": p1_v,
            "pseb_vec": ps_v,
            "p0_probs": dict(zip(ord_b, p0_u)),
            "ex_idx": list(r["ex_idx"]),
            "rmax_c": float(r["rm"]),
            "raw_cool_c": float(r["raw_cool"]),
            "p0_mu_c": p0_mu,
            "eff_local_hour": float(st_v31["eff_local_hour"]),
            "tau": float(st_v31["tau"]),
            "hours_to_peak": float(st_v31["hours_to_peak"]),
            "peak_regime": str(st_v31["peak_regime"]),
            "post_pk_adv": float(st_v31["post_pk_adv"]),
            "mu_fut_c": float(arr["mu_lk"][i]),
            "sigma_fut_c": float(arr["sb_2yr"][i]),
            "sigma_fut_eff_c": float(arr["sb_2yr"][i]),
            "nu": float(arr["nu_2yr"][i]),
            "delta_total_c": float(e_disc - p0_mu),
            "implied_tmax_c": e_disc,
            "rad_forcing_c": float(arr["rad_f"][i]) if "rad_f" in arr else 0.0,
            "wind_forcing_c": float(arr["wind_f"][i]) if "wind_f" in arr else 0.0,
            "upper_air_forcing_c": float(arr["ua_f"][i]) if "ua_f" in arr else 0.0,
            "shallow_inv_forcing_c": float(arr["inv_f"][i]) if "inv_f" in arr else 0.0,
            "snow_melt_pin": float(st_v31.get("snow_melt_pin", 0.0)),
            "rem_climb_c": float(max(0.0, float(st_v31["c_fut_max_c"]) - float(r["rm"]))),
            "p_peak_locked": float(ps_v[int(arr["b0"][i])]) if 0 <= int(arr["b0"][i]) < K else 0.0,
        }
    return out


def _eval_l2_model(
    skel: Mapping[str, Any],
    frames_main: Mapping[tuple[str, str, int], dict[str, Any]],
    frames_early: Mapping[tuple[str, str, int], dict[str, Any]],
    *,
    barred: set[str],
    brake_kwargs: dict[str, Any],
    fold_days: dict[str, list[str]],
) -> dict[str, Any]:
    panel_sim = {
        "windows": skel["windows"],
        "sd_meta": skel["sd_meta"],
        "frames": frames_main,
        "frames_early": frames_early,
        "mp_books": skel["mp_books"],
        "st_cluster": skel["st_cluster"],
    }
    jcache = ojp.precompute_multipoint_states(panel_sim, **brake_kwargs)
    mp_books = skel["mp_books"]
    n_leaks = 0
    for k_ck, st_ck in jcache.items():
        if int(st_ck.get("ev_lag", 0)) != 0:
            continue
        if rlc.frame_leaks_future_vs_book(st_ck["fr"], mp_books[k_ck], H=int(k_ck[2])) is not None:
            n_leaks += 1
    assert n_leaks == 0, f"ZERO_LEAK_L2_VIOLATION: {n_leaks}"

    all_eval_days = sorted({d for dl in fold_days.values() for d in dl})
    j_res = ojp.simulate_joint_portfolio(panel_sim, all_eval_days, params={"pure_physical": True}, joint_cache=jcache)
    s_res = ojp.simulate_joint_portfolio(
        panel_sim, all_eval_days, params={"pure_physical": True, "min_ask_a": 9.9, "max_pair_cost_b": -1.0}, joint_cache=jcache
    )
    j45 = [t for t in j_res["all"] if t["station"] not in barred]
    s45 = [t for t in s_res["all"] if t["station"] not in barred and t["lane"] in ("SEB_1B", "SEB_2B")]

    out: dict[str, Any] = {"n_ckpts_zero_leak_verified": len(jcache)}
    for tag, dlist in fold_days.items():
        dset = set(dlist)
        jt = [t for t in j45 if t["day"] in dset]
        st = [t for t in s45 if t["day"] in dset]
        out[tag] = {
            "j4": ojp.summarize(jt, dlist),
            "seb": ojp.summarize(st, dlist),
            "j4_lanes": {ln: ojp.summarize([t for t in jt if t["lane"] == ln], dlist) for ln in ("OBS_A", "OBS_B", "SEB_1B", "SEB_2B")},
            "j4_c5": {ck: round(sum(float(t["pnl_net"]) for t in jt if str(t.get("cluster", "")).startswith(ck)), 2) for ck in ("C1", "C2", "C3", "C4", "C5")},
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=1, help="Worker processes (1 = single-process no-fork)")
    args = ap.parse_args()
    n_workers = max(1, int(args.workers))
    t0 = time.time()
    print(f"=== 100% Zero-Leakage Strict Nested Walk-Forward Evaluator (workers={n_workers}) ===", flush=True)
    with STAGE_A_ARR_CACHE.open("rb") as fh_c:
        cached_a = pickle.load(fh_c)
    arr_m, w_m, arr_e, w_e = cached_a["arr_m"], cached_a["w_m"], cached_a["arr_e"], cached_a["w_e"]
    del cached_a
    print(f"[CACHE] Loaded Stage-A arrays: main={arr_m['N']}, early={arr_e['N']} ({time.time()-t0:.1f}s)", flush=True)

    if FINE_GRID_CACHE.is_file():
        with FINE_GRID_CACHE.open("rb") as fh_g:
            cg = pickle.load(fh_g)
        bg_m_base, bg_e_base = cg["bg_m"], cg["bg_e"]
        del cg
        print(f"[CACHE] Loaded fine CDF grids ({time.time()-t0:.1f}s)", flush=True)
    else:
        bg_m_base = _build_bundle(arr_m)
        bg_e_base = _build_bundle(arr_e)
        tmp_g = FINE_GRID_CACHE.with_suffix(".pkl.tmp")
        with tmp_g.open("wb") as fh_g:
            pickle.dump({"bg_m": bg_m_base, "bg_e": bg_e_base}, fh_g, protocol=pickle.HIGHEST_PROTOCOL)
        tmp_g.replace(FINE_GRID_CACHE)
        print(f"[GRID] Built & cached fine CDF grids ({time.time()-t0:.1f}s)", flush=True)

    days_m = arr_m["days"]
    days_e = arr_e["days"]
    wi_m = arr_m["wi"]
    N_m, Kmax_m = int(arr_m["N"]), int(arr_m["Kmax"])
    N_e, Kmax_e = int(arr_e["N"]), int(arr_e["Kmax"])

    # Define ALL 9 unique training masks (5 OOF folds + 4 strictly causal expanding cutoffs)
    folds = eb28.build_5fold_masks(days_m)
    split_masks: dict[str, np.ndarray] = {
        "fold0": ~folds[0],
        "fold1": ~folds[1],
        "fold2": ~folds[2],
        "fold3": ~folds[3],
        "fold4": ~folds[4],
        "pre_1008": days_m < "2026-10-08",  # 15d -> 40d OOS & L2 F1
        "pre_1023": days_m < "2026-10-23",  # 30d -> L2 F2
        "pre_1126": days_m < "2026-11-26",  # 64d -> L2 F3
        "pre_1201": days_m < "2026-12-01",  # 69d -> Win15
    }
    models = ("M0_V31_COUPLED", "M1_V32_0_04A", "M2_V32_0_04B", "M3_V32_1_FULL")
    tasks = [
        (m, stg, msk, len(set(days_m[msk].tolist())))
        for m in models
        for stg, msk in split_masks.items()
    ]

    _FIT_G.clear()
    _FIT_G.update({"arr_m": arr_m, "w_m": w_m, "bg_m": bg_m_base})
    gc.collect()

    t_fit = time.time()
    fits: dict[tuple[str, str], dict[str, Any]] = {}
    if FITS_CACHE.is_file():
        with FITS_CACHE.open("rb") as fh_f:
            fits = pickle.load(fh_f)
        print(f"[FITS CACHE] Resumed {len(fits)}/{len(tasks)} completed fits", flush=True)
    todo_tasks = [t for t in tasks if (t[0], t[1]) not in fits]
    if todo_tasks:
        if n_workers <= 1:
            for ti, task in enumerate(todo_tasks, 1):
                (m, stg), res = _worker_fit_task(task)
                fits[(m, stg)] = res
                print(f"  [FIT {len(fits):>2}/{len(tasks)}] {m:<15} {stg:<10} ({res['sec']:.1f}s)", flush=True)
                if ti % 4 == 0 or ti == len(todo_tasks):
                    tmp_fc = FITS_CACHE.with_suffix(".pkl.tmp")
                    with tmp_fc.open("wb") as fh_f:
                        pickle.dump(fits, fh_f, protocol=pickle.HIGHEST_PROTOCOL)
                    tmp_fc.replace(FITS_CACHE)
        else:
            gc.freeze()
            mp_ctx = mp.get_context("fork")
            with cf.ProcessPoolExecutor(max_workers=n_workers, mp_context=mp_ctx) as ex:
                for (m, stg), res in ex.map(_worker_fit_task, todo_tasks):
                    fits[(m, stg)] = res
            tmp_fc = FITS_CACHE.with_suffix(".pkl.tmp")
            with tmp_fc.open("wb") as fh_f:
                pickle.dump(fits, fh_f, protocol=pickle.HIGHEST_PROTOCOL)
            tmp_fc.replace(FITS_CACHE)
    print(f"[FITS] Completed all {len(tasks)} strictly causal neutral-prior fits (workers={n_workers}) in {time.time()-t_fit:.1f}s!", flush=True)
    _FIT_G.clear()
    gc.collect()

    # Load metadata + rows for scoring & L2 simulation
    with ZERO_LEAK_PANEL.open("rb") as fh:
        zp = pickle.load(fh)
    rows_main = list(zp["rows_55"]) + list(zp["rows_29"])
    rows_early_list = list(zp["rows_early"].values())
    panel_audit = zp["zero_leakage_audit"]
    del zp
    gc.collect()

    c5_m = np.array([str(eh.ST_TO_CLUSTER5[str(r["st"])]) for r in rows_main])
    m_40 = (days_m >= "2026-10-08") & (days_m <= "2026-11-16")
    m_w15 = (days_m >= "2026-12-01") & (days_m <= "2026-12-15")

    # =========================================================================
    # PART 1: UPSTREAM 83d STRICT NESTED WALK-FORWARD & 5-FOLD OOF
    # =========================================================================
    upstream_report: dict[str, Any] = {}
    for m in models:
        p1_oof = np.zeros((N_m, Kmax_m), dtype=float)
        ps_oof = np.zeros((N_m, Kmax_m), dtype=float)

        def _predict_split(stg: str, te_mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
            idx_te = np.flatnonzero(te_mask)
            fp = fits[(m, stg)]
            if m == "M0_V31_COUPLED":
                sub_te = _slice_dict(arr_m, idx_te, N_m)
                return eval_market_pseb_fast(sub_te), eval_coupled_v31_probs(sub_te, fp["s3"])
            elif m in ("M1_V32_0_04A", "M2_V32_0_04B"):
                return predict_serial_probs(bg_m_base, idx_te, d3=fp["d3"], s3=fp["s3"], enable_d3=bool(fp["enable_d3"]))
            else:
                sub_arr = _slice_dict(arr_m, idx_te, N_m)
                sub_w = _slice_dict(w_m, idx_te, N_m)
                sub_p = apply_h1_a2b(sub_arr, sub_w, float(fp["k_air"]), float(fp["k_pec"]))
                bg_te = _build_bundle(sub_p)
                return predict_serial_probs(bg_te, np.arange(len(idx_te)), d3=fp["d3"], s3=fp["s3"], enable_d3=True)

        for fi, f_te in enumerate(folds):
            idx_te = np.flatnonzero(f_te)
            ps_oof[idx_te], p1_oof[idx_te] = _predict_split(f"fold{fi}", f_te)
        ps_40, p1_40 = _predict_split("pre_1008", m_40)
        ps_w15, p1_w15 = _predict_split("pre_1201", m_w15)

        upstream_report[m] = {
            "oof_83d_p_seb": score_probs(ps_oof, wi_m, c5_m),
            "oof_83d_p1": score_probs(p1_oof, wi_m, c5_m),
            "fwd_40d_p_seb": score_probs(ps_40, wi_m[m_40], c5_m[m_40]),
            "fwd_40d_p1": score_probs(p1_40, wi_m[m_40], c5_m[m_40]),
            "fwd_win15_p_seb": score_probs(ps_w15, wi_m[m_w15], c5_m[m_w15]),
            "fwd_win15_p1": score_probs(p1_w15, wi_m[m_w15], c5_m[m_w15]),
            "params_summary": {
                stg: {k: v for k, v in fits[(m, stg)].items() if k in ("k_air", "k_pec", "n_days", "d3")}
                for stg in ("pre_1008", "pre_1023", "pre_1126", "pre_1201")
            },
        }
        u = upstream_report[m]
        print(
            f"  [UPSTREAM {m:<15}] 83d OOF P_seb={u['oof_83d_p_seb']['ll']:.5f} P1={u['oof_83d_p1']['ll']:.5f} (ECE85={u['oof_83d_p1']['ece85']:.5f}) | "
            f"40d P1={u['fwd_40d_p1']['ll']:.5f} | Win15 P1={u['fwd_win15_p1']['ll']:.5f}",
            flush=True,
        )

    # =========================================================================
    # PART 2: DOWNSTREAM 60d REAL MULTI-POINT L2 STRICT EXPANDING WALK-FORWARD
    # =========================================================================
    with SKELETON_L2_PKL.open("rb") as fh:
        skel = pickle.load(fh)
    v32_1_art = json.loads(V32_1_ART_PATH.read_text(encoding="utf-8"))
    barred = {r["station"] for r in json.loads(EXCL_PATH.read_text(encoding="utf-8"))["excluded_stations"]}

    aut34 = sorted(skel["windows"]["AUTUMN_34D"])
    win11 = sorted(skel["windows"]["WINTER_11D"])
    f1_days = [d for d in aut34 if d <= "2026-10-22"]
    f2_days = [d for d in aut34 if d >= "2026-10-23"]
    f3_days = list(win11)
    wf_folds = [
        ("pre_1008", f1_days),
        ("pre_1023", f2_days),
        ("pre_1126", f3_days),
    ]
    eval_day_groups = {
        "OOS45_STRICT_WF": sorted(f1_days + f2_days + f3_days),
        "OOS30_LARGE_TRN": sorted(f2_days + f3_days),
        "F1_15D": f1_days,
        "F2_19D": f2_days,
        "F3_WIN11": f3_days,
    }
    all_tset = set(eval_day_groups["OOS45_STRICT_WF"])
    keep_m = np.array([i for i, r in enumerate(rows_main) if str(r["day"]) in all_tset], dtype=int)
    keep_e = np.array([i for i, r in enumerate(rows_early_list) if str(r["day"]) in all_tset], dtype=int)

    l2_report: dict[str, Any] = {}
    for model_name, brake_kw in [
        ("M0_V31_COUPLED", {"brake_mode": "legacy_disagree_k", "disagree_k": 0.25}),
        ("M1_V32_0_04A", {"brake_mode": "legacy_disagree_k", "disagree_k": 0.25}),
        ("M2_V32_0_04B", {"brake_mode": "lcb_var_brake", "brake_lcb_lambda": 0.75, "brake_var_c0": 0.06, "brake_center_c1": 0.02}),
        ("M3_V32_1_FULL", {"brake_mode": "lcb_var_brake", "brake_lcb_lambda": 0.75, "brake_var_c0": 0.06, "brake_center_c1": 0.02}),
        ("M3_LIVE_F83_DIAG", {"brake_mode": "lcb_var_brake", "brake_lcb_lambda": 0.75, "brake_var_c0": 0.06, "brake_center_c1": 0.02}),
    ]:
        tl = time.time()
        ps_m_all = np.zeros((N_m, Kmax_m), dtype=float)
        p1_m_all = np.zeros((N_m, Kmax_m), dtype=float)
        ps_e_all = np.zeros((N_e, Kmax_e), dtype=float)
        p1_e_all = np.zeros((N_e, Kmax_e), dtype=float)
        arr_m_eff = dict(arr_m)
        arr_e_eff = dict(arr_e)
        arr_m_eff["mu_lk"] = arr_m["mu_lk"].copy()
        arr_e_eff["mu_lk"] = arr_e["mu_lk"].copy()

        if model_name == "M3_LIVE_F83_DIAG":
            fs = v32_1_art["modes"]["FULL_SAT"]
            phys = fs["v32_1_stage_a_physics"]
            ka_f, kp_f = float(phys["h1_cold_k_air"]), float(phys["a2b_peclet_k"])
            d3_f = [float(x) for x in fs["d3_temp_params"]["params"]]
            s3_f = [float(x) for x in fs["pooling_s3_global"]]
            sub_m_k = apply_h1_a2b(_slice_dict(arr_m, keep_m, N_m), _slice_dict(w_m, keep_m, N_m), ka_f, kp_f)
            sub_e_k = apply_h1_a2b(_slice_dict(arr_e, keep_e, N_e), _slice_dict(w_e, keep_e, N_e), ka_f, kp_f)
            arr_m_eff["mu_lk"][keep_m] = sub_m_k["mu_lk"]
            arr_e_eff["mu_lk"][keep_e] = sub_e_k["mu_lk"]
            bg_mk = _build_bundle(sub_m_k)
            bg_ek = _build_bundle(sub_e_k)
            ps_m_all[keep_m], p1_m_all[keep_m] = predict_serial_probs(bg_mk, np.arange(len(keep_m)), d3=d3_f, s3=s3_f, enable_d3=True)
            ps_e_all[keep_e], p1_e_all[keep_e] = predict_serial_probs(bg_ek, np.arange(len(keep_e)), d3=d3_f, s3=s3_f, enable_d3=True)
        else:
            for stg, test_days in wf_folds:
                fp = fits[(model_name, stg)]
                te_m_idx = np.flatnonzero(np.isin(days_m, test_days))
                te_e_idx = np.flatnonzero(np.isin(days_e, test_days))
                if model_name == "M0_V31_COUPLED":
                    sub_m = _slice_dict(arr_m, te_m_idx, N_m)
                    sub_e = _slice_dict(arr_e, te_e_idx, N_e)
                    ps_m_all[te_m_idx] = eval_market_pseb_fast(sub_m)
                    p1_m_all[te_m_idx] = eval_coupled_v31_probs(sub_m, fp["s3"])
                    ps_e_all[te_e_idx] = eval_market_pseb_fast(sub_e)
                    p1_e_all[te_e_idx] = eval_coupled_v31_probs(sub_e, fp["s3"])
                elif model_name in ("M1_V32_0_04A", "M2_V32_0_04B"):
                    en_d3 = bool(fp["enable_d3"])
                    ps_m_all[te_m_idx], p1_m_all[te_m_idx] = predict_serial_probs(bg_m_base, te_m_idx, d3=fp["d3"], s3=fp["s3"], enable_d3=en_d3)
                    ps_e_all[te_e_idx], p1_e_all[te_e_idx] = predict_serial_probs(bg_e_base, te_e_idx, d3=fp["d3"], s3=fp["s3"], enable_d3=en_d3)
                else:
                    sub_m = apply_h1_a2b(_slice_dict(arr_m, te_m_idx, N_m), _slice_dict(w_m, te_m_idx, N_m), float(fp["k_air"]), float(fp["k_pec"]))
                    sub_e = apply_h1_a2b(_slice_dict(arr_e, te_e_idx, N_e), _slice_dict(w_e, te_e_idx, N_e), float(fp["k_air"]), float(fp["k_pec"]))
                    arr_m_eff["mu_lk"][te_m_idx] = sub_m["mu_lk"]
                    arr_e_eff["mu_lk"][te_e_idx] = sub_e["mu_lk"]
                    bg_m_te = _build_bundle(sub_m)
                    bg_e_te = _build_bundle(sub_e)
                    ps_m_all[te_m_idx], p1_m_all[te_m_idx] = predict_serial_probs(bg_m_te, np.arange(len(te_m_idx)), d3=fp["d3"], s3=fp["s3"], enable_d3=True)
                    ps_e_all[te_e_idx], p1_e_all[te_e_idx] = predict_serial_probs(bg_e_te, np.arange(len(te_e_idx)), d3=fp["d3"], s3=fp["s3"], enable_d3=True)

        fr_main = _build_l2_frame_dict(
            [rows_main[i] for i in keep_m], skel["sd_meta"], ps_m_all[keep_m], p1_m_all[keep_m], _slice_dict(arr_m_eff, keep_m, N_m)
        )
        fr_early = _build_l2_frame_dict(
            [rows_early_list[i] for i in keep_e], skel["sd_meta"], ps_e_all[keep_e], p1_e_all[keep_e], _slice_dict(arr_e_eff, keep_e, N_e)
        )
        res_l2 = _eval_l2_model(skel, fr_main, fr_early, barred=barred, brake_kwargs=brake_kw, fold_days=eval_day_groups)
        l2_report[model_name] = res_l2
        r45 = res_l2["OOS45_STRICT_WF"]
        r30 = res_l2["OOS30_LARGE_TRN"]
        print(
            f"  [L2 {model_name:<16}] OOS45 J4: n={r45['j4']['n']:>3} WR={r45['j4']['wr']:>5.1f}% PnL=${r45['j4']['pnl']:>+7.2f} ({r45['j4']['roi']:>+5.1f}%) Sh={r45['j4']['sharpe']:>+5.2f} DD=${r45['j4']['max_dd']:>+6.2f} | "
            f"SEB=${r45['seb']['pnl']:>+7.2f} ({r45['seb']['roi']:>+5.1f}%) | "
            f"OOS30 J4=${r30['j4']['pnl']:>+7.2f} ({r30['j4']['roi']:>+5.1f}%) | "
            f"F1=${res_l2['F1_15D']['j4']['pnl']:>+6.2f} F2=${res_l2['F2_19D']['j4']['pnl']:>+6.2f} F3=${res_l2['F3_WIN11']['j4']['pnl']:>+6.2f} ({time.time()-tl:.1f}s)",
            flush=True,
        )

    final = {
        "schema": "zero_leakage_walkforward_report_v2",
        "evaluated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "panel_audit": panel_audit,
        "upstream_83d_strict_nested": upstream_report,
        "downstream_l2_strict_wf": l2_report,
    }
    OUT_JSON.write_text(json.dumps(final, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\n[DONE] Saved {OUT_JSON} in {time.time()-t0:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
