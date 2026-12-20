#!/usr/bin/env python3
"""Production Stage-B 100% Pure-NumPy Serial PCHIP CDF-Shift & Narrow-Protected D3 Core (v32).

STRICT ARCHITECTURAL ISOLATION CONTRACT (AST-verifiable):
  - Imports ONLY ``__future__``, ``typing``, and ``numpy``.
  - ZERO imports of ``scipy``, ``seb_bayes_p1``, or any parametric CDF / Student-t / Boxcar kernel.
  - Operates EXCLUSIVELY on pure discrete CDF arrays ``F_u(x_j)`` evaluated on uniform fine grids
    ``x_j = x0 + j * dx``, market bucket widths ``w_bin``, and conditional prior vectors ``P0_L``
    over live buckets ``{k >= b0}``.

Implements Form-3 (04B+ ``04B_PLUS_COMBO085``):
  1. Stage-A standalone narrow-protected D3 fine-grid temperature calibration (``c_nar = 0.85``):
       gate_nar  = sig_u^2 / (sig_u^2 + (c_nar * w_bin)^2)
       inv_t_eff = 1 + (inv_t_raw - 1) * gate_nar
       q_cal     propto q_fine^(inv_t_eff),  F_cal = cumsum(q_cal)[:, :G]
     Emits canonical calibrated ``P_seb_cal`` at unshifted market edges via PCHIP + left-censoring.
  2. Condition-First Outer-Temp Serial Log-Odds Fusion on live buckets ``{k >= b0}``:
       shift_c = s3[9] * (1 - w_raw) * (mu_seb_u - mu0_L_ref)
       ps_L    = left_censor(PCHIP(F_cal; shi_mkt - shift_c))
       log q1  = inv_g * [ log P0_L + w_raw * (log ps_L - log P0_L_ref) ]
       P1      = apply_floor_live((1 - lam) * softmax(log q1) + lam * ((1 - w_raw)*P0_L + w_raw*ps_L))
  3. Supports asynchronous intra-day ``P0`` root refresh (``p0_L != p0_L_ref``) with exact zero
     stale-prior leakage under zero innovation, ``max_dead_prob == 0.0``, and ``|sum(P) - 1| < 1e-12``.
"""
from __future__ import annotations

from typing import Mapping, Sequence

import numpy as np

PAD_DEFAULT: int = 6
STEP_FRAC_DEFAULT: float = 0.125
PROB_FLOOR_DEFAULT: float = 1e-3
D3_CNAR_DEFAULT: float = 0.85


def expit_np(x: np.ndarray | float) -> np.ndarray:
    """Numerically stable pure-NumPy logistic sigmoid."""
    arr = np.asarray(x, dtype=float)
    return 1.0 / (1.0 + np.exp(-np.clip(arr, -30.0, 30.0)))


def logsumexp_np(a: np.ndarray, axis: int = -1, keepdims: bool = True) -> np.ndarray:
    """Numerically stable pure-NumPy logsumexp."""
    a_max = np.max(a, axis=axis, keepdims=True)
    safe_max = np.where(np.isfinite(a_max), a_max, 0.0)
    out = safe_max + np.log(np.sum(np.exp(a - safe_max), axis=axis, keepdims=True))
    if not keepdims:
        out = np.squeeze(out, axis=axis)
    return out


def pchip_precompute_slopes(F_grid: np.ndarray) -> np.ndarray:
    """Fritsch-Carlson monotone cubic Hermite slopes on uniform grid (normalized step h = 1).

    Guarantees shape-preserving monotonicity (zero overshoot, zero CDF inversion).
    """
    d = np.maximum(F_grid[:, 1:] - F_grid[:, :-1], 0.0)
    m = np.zeros_like(F_grid, dtype=float)
    d0 = d[:, :-1]
    d1 = d[:, 1:]
    pos = (d0 > 0.0) & (d1 > 0.0)
    m[:, 1:-1] = np.where(pos, 2.0 * d0 * d1 / np.maximum(d0 + d1, 1e-300), 0.0)
    m0 = 1.5 * d[:, 0] - 0.5 * d[:, 1]
    m[:, 0] = np.where(m0 <= 0.0, 0.0, np.minimum(m0, 3.0 * d[:, 0]))
    m_end = 1.5 * d[:, -1] - 0.5 * d[:, -2]
    m[:, -1] = np.where(m_end <= 0.0, 0.0, np.minimum(m_end, 3.0 * d[:, -1]))
    return m


def pchip_eval_batch_np(
    x0: np.ndarray,
    dx: np.ndarray,
    F_grid: np.ndarray,
    xq: np.ndarray,
    slopes: np.ndarray | None = None,
) -> np.ndarray:
    """Vectorized pure-NumPy Fritsch-Carlson PCHIP evaluation F(xq) on uniform grid x_j = x0 + j*dx."""
    n_rows, g_len = F_grid.shape
    m = pchip_precompute_slopes(F_grid) if slopes is None else slopes
    u = (xq - x0[:, None]) / dx[:, None]
    u_safe = np.clip(u, 0.0, float(g_len - 1) - 1e-12)
    idx = np.clip(np.floor(u_safe).astype(np.int64), 0, g_len - 2)
    t = np.clip(u - idx, 0.0, 1.0)
    rows = np.arange(n_rows)[:, None]

    y0 = F_grid[rows, idx]
    y1 = F_grid[rows, idx + 1]
    s0 = m[rows, idx]
    s1 = m[rows, idx + 1]

    t2 = t * t
    t3 = t2 * t
    val = (
        (2.0 * t3 - 3.0 * t2 + 1.0) * y0
        + (t3 - 2.0 * t2 + t) * s0
        + (-2.0 * t3 + 3.0 * t2) * y1
        + (t3 - t2) * s1
    )
    val = np.where(u <= 0.0, F_grid[:, 0:1], np.where(u >= float(g_len - 1), F_grid[:, -1:], val))
    return np.clip(val, 0.0, 1.0)


def fine_cdf_to_density_mean_sd(
    x0: np.ndarray,
    dx: np.ndarray,
    F_grid: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Convert monotone fine CDF F_grid (N, G) to (G+1)-bin discrete density, midpoints, mean, SD."""
    n_rows, g_len = F_grid.shape
    q = np.empty((n_rows, g_len + 1), dtype=float)
    q[:, 0] = np.maximum(F_grid[:, 0], 0.0)
    q[:, 1:g_len] = np.maximum(F_grid[:, 1:g_len] - F_grid[:, : g_len - 1], 0.0)
    q[:, g_len] = np.maximum(1.0 - F_grid[:, g_len - 1], 0.0)
    q /= np.maximum(q.sum(axis=1, keepdims=True), 1e-300)

    offsets = np.arange(g_len + 1, dtype=float) - 0.5
    mid_fine = x0[:, None] + offsets[None, :] * dx[:, None]
    mu_u = np.sum(q * mid_fine, axis=1)
    var_u = np.maximum(np.sum(q * (mid_fine - mu_u[:, None]) ** 2, axis=1), 1e-6)
    sig_u = np.sqrt(var_u)
    return q, mid_fine, mu_u, sig_u


def apply_d3_temp_fine_cdf_narrow(
    x0: np.ndarray,
    dx: np.ndarray,
    F_grid: np.ndarray,
    w_bin: np.ndarray,
    t_params: Sequence[float],
    tau: np.ndarray,
    *,
    c_nar: float = D3_CNAR_DEFAULT,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Stage-A standalone D3 temperature calibration on pure fine-grid discrete density with narrow guard.

    Pure-array formula (zero Stage-A internal state):
      inv_t_raw = exp(-clip(c0 + c1*(1-tau) + c2*tau*(1-tau), -0.95, 1.15))
      gate_nar  = sig_u^2 / (sig_u^2 + (max(0, c_nar) * w_bin)^2)
      inv_t_eff = 1.0 + (inv_t_raw - 1.0) * gate_nar
      q_cal     = softmax(inv_t_eff * log(max(q_fine, 1e-15)))
      F_cal     = cumsum(q_cal)[:, :G]
    """
    tv = np.asarray(tau, dtype=float)
    rem = np.maximum(0.0, 1.0 - tv)
    c0, c1, c2 = float(t_params[0]), float(t_params[1]), float(t_params[2])
    cn = max(0.0, float(c_nar))

    q_fine, mid_fine, _, sig_u = fine_cdf_to_density_mean_sd(x0, dx, F_grid)
    inv_t_raw = np.exp(-np.clip(c0 + c1 * rem + c2 * tv * rem, -0.95, 1.15))
    if cn > 0.0:
        wb = np.asarray(w_bin, dtype=float)
        gate_nar = (sig_u * sig_u) / np.maximum(sig_u * sig_u + (cn * wb) ** 2, 1e-12)
        inv_t_eff = 1.0 + (inv_t_raw - 1.0) * gate_nar
    else:
        inv_t_eff = inv_t_raw

    lp = inv_t_eff[:, None] * np.log(np.maximum(q_fine, 1e-15))
    q_cal = np.exp(lp - logsumexp_np(lp, axis=1, keepdims=True))
    q_cal /= np.maximum(q_cal.sum(axis=1, keepdims=True), 1e-300)

    g_len = F_grid.shape[1]
    F_cal = np.clip(np.cumsum(q_cal, axis=1)[:, :g_len], 0.0, 1.0)
    F_cal = np.maximum.accumulate(F_cal, axis=1)
    mu_cal = np.sum(q_cal * mid_fine, axis=1)
    sig_cal = np.sqrt(np.maximum(np.sum(q_cal * (mid_fine - mu_cal[:, None]) ** 2, axis=1), 1e-6))
    return F_cal, mu_cal, sig_cal, inv_t_eff


def cdf_edges_to_live_probs(
    c_hi: np.ndarray,
    k_cnt: np.ndarray,
    live_mask: np.ndarray,
    b0: np.ndarray,
    n_live: np.ndarray,
    *,
    floor: float = 0.0,
) -> np.ndarray:
    """Convert right-edge CDF values c_hi (N, Kmax) to left-censored live probabilities {k >= b0}."""
    m_rows = c_hi.shape[0]
    im = np.arange(m_rows)
    kc = np.asarray(k_cnt, dtype=int)
    b0_i = np.asarray(b0, dtype=int)
    lm = np.asarray(live_mask, dtype=bool)
    nl_i = np.asarray(n_live, dtype=int)
    if np.any(~np.any(lm, axis=1)) or np.any(nl_i <= 0):
        raise ValueError("stage_b_serial_pchip_empty_live_mask")
    if np.any((b0_i < 0) | (b0_i >= kc)):
        raise ValueError("stage_b_serial_pchip_b0_out_of_range")

    ch = c_hi.copy()
    ch[im, kc - 1] = 1.0
    cl = np.zeros_like(ch)
    cl[:, 1:] = ch[:, :-1]
    cl[im, b0_i] = 0.0

    ps = np.where(lm, np.maximum(ch - cl, 1e-12), 0.0)
    ps /= np.maximum(ps.sum(axis=1, keepdims=True), 1e-300)
    if floor > 0.0:
        gt1 = (nl_i > 1)[:, None]
        ps = np.where(gt1 & lm, np.maximum(ps, float(floor)), np.where(lm, ps, 0.0))
        ps /= np.maximum(ps.sum(axis=1, keepdims=True), 1e-300)
    return ps


def extract_market_pseb_from_cdf(
    x0: np.ndarray,
    dx: np.ndarray,
    F_grid: np.ndarray,
    shi_mkt: np.ndarray,
    k_cnt: np.ndarray,
    live_mask: np.ndarray,
    b0: np.ndarray,
    n_live: np.ndarray,
    *,
    floor: float = PROB_FLOOR_DEFAULT,
    slopes: np.ndarray | None = None,
) -> np.ndarray:
    """Extract canonical left-censored P_seb (or P_seb_cal) from fine CDF at unshifted market edges."""
    c_hi = pchip_eval_batch_np(x0, dx, F_grid, shi_mkt, slopes=slopes)
    return cdf_edges_to_live_probs(c_hi, k_cnt, live_mask, b0, n_live, floor=floor)


def compute_norm_entropy_live(p: np.ndarray, live_mask: np.ndarray, n_live: np.ndarray) -> np.ndarray:
    """Normalized Shannon entropy H(p) / log(n_live) in [0, 1] over live_mask."""
    lm = np.asarray(live_mask, dtype=bool)
    nl = np.asarray(n_live, dtype=int)
    p_safe = np.where(lm, np.maximum(p, 1e-12), 1.0)
    ent = -np.sum(np.where(lm, p * np.log(p_safe), 0.0), axis=1)
    denom = np.log(np.maximum(nl.astype(float), 2.0))
    return np.clip(np.where(nl > 1, ent / denom, 0.0), 0.0, 1.0)


def apply_floor_live(
    p: np.ndarray,
    live_mask: np.ndarray,
    n_live: np.ndarray,
    floor: float = PROB_FLOOR_DEFAULT,
) -> np.ndarray:
    """Apply live-bucket probability floor with strict zero mass on dead buckets."""
    lm = np.asarray(live_mask, dtype=bool)
    out = np.where(lm, np.maximum(p, 0.0), 0.0)
    out /= np.maximum(out.sum(axis=1, keepdims=True), 1e-300)
    if floor > 0.0:
        gt1 = (np.asarray(n_live, dtype=int) > 1)[:, None]
        out = np.where(gt1 & lm, np.maximum(out, float(floor)), np.where(lm, out, 0.0))
        out /= np.maximum(out.sum(axis=1, keepdims=True), 1e-300)
    return out


def verify_probability_invariants(p: np.ndarray, live_mask: np.ndarray) -> dict[str, float]:
    """Audit zero dead-bucket probability leak and exact unit simplex normalization."""
    lm = np.asarray(live_mask, dtype=bool)
    dead = p[~lm]
    return {
        "max_dead_prob": float(np.max(np.abs(dead))) if dead.size > 0 else 0.0,
        "max_sum_err": float(np.max(np.abs(p.sum(axis=1) - 1.0))),
        "min_prob": float(np.min(p)),
    }


def forward_arm04b_plus(
    *,
    x0: np.ndarray,
    dx: np.ndarray,
    F_u: np.ndarray,
    mu_seb_u: np.ndarray,
    sig_seb_u: np.ndarray,
    w_bin: np.ndarray,
    shi_mkt: np.ndarray,
    p0_L: np.ndarray,
    mu0_L: np.ndarray,
    sig0_L: np.ndarray,
    k_cnt: np.ndarray,
    live_mask: np.ndarray,
    b0: np.ndarray,
    n_live: np.ndarray,
    tau: np.ndarray,
    g_pk: np.ndarray,
    s3: Sequence[float],
    s_nar: float = 0.0,
    s_ent: float = 0.0,
    p0_L_ref: np.ndarray | None = None,
    mu0_L_ref: np.ndarray | None = None,
    slopes: np.ndarray | None = None,
    floor: float = PROB_FLOOR_DEFAULT,
) -> dict[str, np.ndarray]:
    """Vectorized Form-3 (04B+) Stage-B pure-NumPy PCHIP rigid CDF shift + outer-temp serial fusion."""
    lm = np.asarray(live_mask, dtype=bool)
    tv = np.asarray(tau, dtype=float)
    rem = np.maximum(0.0, 1.0 - tv)
    gpk = np.asarray(g_pk, dtype=float)
    p0_ref = p0_L if p0_L_ref is None else p0_L_ref
    m0_ref = mu0_L if mu0_L_ref is None else mu0_L_ref
    ls0 = np.clip(np.log(np.maximum(np.asarray(sig0_L, dtype=float), 0.25) / 1.2), -1.6, 1.4)

    sl = pchip_precompute_slopes(F_u) if slopes is None else slopes

    diff_live = mu_seb_u - m0_ref
    dis_f = np.minimum(4.0, np.abs(diff_live))

    wb = np.asarray(w_bin, dtype=float)
    nar_term = max(0.0, float(s_nar)) * np.maximum(0.0, np.log(wb / np.maximum(sig_seb_u, 0.25 * wb)))
    if float(s_ent) > 0.0:
        ps_unsh = extract_market_pseb_from_cdf(x0, dx, F_u, shi_mkt, k_cnt, lm, b0, n_live, floor=0.0, slopes=sl)
        ent_term = max(0.0, float(s_ent)) * (1.0 - compute_norm_entropy_live(ps_unsh, lm, n_live))
    else:
        ent_term = 0.0

    w_raw = expit_np(np.clip(float(s3[0]) + float(s3[1]) * tv + max(0.0, float(s3[2])) * gpk, -12.0, 12.0))
    log_g = np.clip(
        float(s3[4])
        + float(s3[5]) * rem
        + float(s3[6]) * tv * rem
        + float(s3[7]) * rem * ls0
        + max(0.0, float(s3[8])) * dis_f
        + nar_term
        + ent_term,
        -0.95,
        1.15,
    )
    inv_g = np.exp(-log_g)
    lam_v = float(0.35 * expit_np(max(-12.0, min(12.0, float(s3[10])))))

    shift_c = float(s3[9]) * (1.0 - w_raw) * diff_live
    c_hi_p = pchip_eval_batch_np(x0, dx, F_u, shi_mkt - shift_c[:, None], slopes=sl)
    ps_L = cdf_edges_to_live_probs(c_hi_p, k_cnt, lm, b0, n_live, floor=0.0)

    log_p0 = np.where(lm, np.log(np.maximum(p0_L, 1e-12)), -1e9)
    log_p0_ref = np.where(lm, np.log(np.maximum(p0_ref, 1e-12)), -1e9)
    log_ps = np.where(lm, np.log(np.maximum(ps_L, 1e-12)), -1e9)

    lp = np.where(lm, inv_g[:, None] * (log_p0 + w_raw[:, None] * (log_ps - log_p0_ref)), -1e9)
    p_geo = np.where(lm, np.exp(lp - logsumexp_np(lp, axis=1, keepdims=True)), 0.0)

    w_eff = w_raw[:, None]
    p1_raw = np.where(lm, (1.0 - lam_v) * p_geo + lam_v * ((1.0 - w_eff) * p0_L + w_eff * ps_L), 0.0)
    p1 = apply_floor_live(p1_raw, lm, n_live, floor=floor)

    return {
        "p1": p1,
        "ps_L_shifted": ps_L,
        "w_raw": w_raw,
        "inv_g": inv_g,
        "lam": np.full_like(tv, lam_v),
        "dis": dis_f,
        "shift_c": shift_c,
    }


def build_fine_grid_1d(
    shi_raw: np.ndarray,
    slo_raw: np.ndarray,
    k_cnt: int,
    *,
    pad: int = PAD_DEFAULT,
    step_frac: float = STEP_FRAC_DEFAULT,
) -> tuple[float, float, float, np.ndarray]:
    """Construct uniform fine CDF evaluation grid x_fine = x0 + j*dx for a single market frame."""
    k_i = int(k_cnt)
    if k_i > 2:
        w_bin = float(np.median(shi_raw[1 : k_i - 1] - slo_raw[1 : k_i - 1]))
    else:
        w_bin = 1.0
    k_span = max(k_i, 11)
    n_steps = int(round((k_span - 2 + 2 * int(pad)) / float(step_frac)))
    g_len = n_steps + 1
    dx = w_bin * float(step_frac)
    x0 = float(shi_raw[0]) - float(pad) * w_bin
    x_fine = x0 + np.arange(g_len, dtype=float) * dx
    return x0, dx, w_bin, x_fine


def infer_v32_serial_pchip_frame(
    *,
    x0: float,
    dx: float,
    w_bin: float,
    F_u_1d: np.ndarray,
    shi_raw: np.ndarray,
    p0_L_1d: np.ndarray,
    mu0_L: float,
    sig0_L: float,
    k_cnt: int,
    live_mask_1d: np.ndarray,
    b0: int,
    n_live: int,
    tau: float,
    g_pk: float,
    s3: Sequence[float],
    d3_params: Mapping[str, object] | None = None,
    s_nar: float = 0.0,
    s_ent: float = 0.0,
    p0_L_ref_1d: np.ndarray | None = None,
    mu0_L_ref: float | None = None,
    floor: float = PROB_FLOOR_DEFAULT,
) -> dict[str, np.ndarray | float]:
    """Single-frame production entry point for v32 decoupled Stage-A D3 + Stage-B serial PCHIP fusion."""
    x0_a = np.array([float(x0)], dtype=float)
    dx_a = np.array([float(dx)], dtype=float)
    wb_a = np.array([float(w_bin)], dtype=float)
    F_a = np.maximum.accumulate(np.clip(np.asarray(F_u_1d, dtype=float)[None, :], 0.0, 1.0), axis=1)
    shi_a = np.asarray(shi_raw, dtype=float)[None, :]
    p0_a = np.asarray(p0_L_1d, dtype=float)[None, :]
    lm_a = np.asarray(live_mask_1d, dtype=bool)[None, :]
    kc_a = np.array([int(k_cnt)], dtype=int)
    b0_a = np.array([int(b0)], dtype=int)
    nl_a = np.array([int(n_live)], dtype=int)
    tv_a = np.array([float(tau)], dtype=float)
    gpk_a = np.array([float(g_pk)], dtype=float)
    m0_a = np.array([float(mu0_L)], dtype=float)
    s0_a = np.array([float(sig0_L)], dtype=float)

    if d3_params is not None and isinstance(d3_params.get("params"), Sequence):
        t_vec = [float(v) for v in d3_params["params"]]  # type: ignore[union-attr]
        c_nar = float(d3_params.get("c_nar", D3_CNAR_DEFAULT))  # type: ignore[arg-type]
        F_cal, mu_cal, sig_cal, inv_t_eff = apply_d3_temp_fine_cdf_narrow(
            x0_a, dx_a, F_a, wb_a, t_vec, tv_a, c_nar=c_nar,
        )
    else:
        _, _, mu_cal, sig_cal = fine_cdf_to_density_mean_sd(x0_a, dx_a, F_a)
        F_cal = F_a
        inv_t_eff = np.ones(1, dtype=float)

    slopes_cal = pchip_precompute_slopes(F_cal)
    p_seb_cal = extract_market_pseb_from_cdf(
        x0_a, dx_a, F_cal, shi_a, kc_a, lm_a, b0_a, nl_a, floor=floor, slopes=slopes_cal,
    )

    p0_ref_a = None if p0_L_ref_1d is None else np.asarray(p0_L_ref_1d, dtype=float)[None, :]
    m0_ref_a = None if mu0_L_ref is None else np.array([float(mu0_L_ref)], dtype=float)
    out = forward_arm04b_plus(
        x0=x0_a,
        dx=dx_a,
        F_u=F_cal,
        mu_seb_u=mu_cal,
        sig_seb_u=sig_cal,
        w_bin=wb_a,
        shi_mkt=shi_a,
        p0_L=p0_a,
        mu0_L=m0_a,
        sig0_L=s0_a,
        k_cnt=kc_a,
        live_mask=lm_a,
        b0=b0_a,
        n_live=nl_a,
        tau=tv_a,
        g_pk=gpk_a,
        s3=s3,
        s_nar=s_nar,
        s_ent=s_ent,
        p0_L_ref=p0_ref_a,
        mu0_L_ref=m0_ref_a,
        slopes=slopes_cal,
        floor=floor,
    )
    return {
        "p1": out["p1"][0],
        "p_seb_cal": p_seb_cal[0],
        "w_raw": float(out["w_raw"][0]),
        "inv_g": float(out["inv_g"][0]),
        "inv_t_seb": float(inv_t_eff[0]),
        "lam_lin": float(out["lam"][0]),
        "shift_c": float(out["shift_c"][0]),
        "dis": float(out["dis"][0]),
        "mu_seb_cal_u": float(mu_cal[0]),
        "sig_seb_cal_u": float(sig_cal[0]),
    }
