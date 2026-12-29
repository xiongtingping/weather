"""Pure-domain Four-Layer Decoupled Probability Engine for Daily Minimum Temperature (`Daily T_min`).

Implements:
  - Layer 1 (`P0-Tmin`): Strict rolling-60d (`max_fit_end_minus_eval_day == -1`) Bimodal AM/PM +
    Nocturnal Cloud/Longwave NGR distributional regression over native ensemble trajectories and
    native deterministic hourly curves, on exact contract bucket geometry (`1°C` or `2°F`).
  - Layer 2 (`Stage-A-Tmin` / `seb_sbl_tmin`): Closed-form Upper-Censored Bimodal State-Space
    Nocturnal Stable Boundary Layer (SBL) physical kernel:
        P(T_min >= x) = P(R_t^min >= x) * P(T_rem(t) >= x)
    with 6 orthogonal atomic SBL mechanisms (`phi[0..5]`), native L-BFGS-B monotone sign bounds
    (`sign_violations == 0`), and integer-METAR rounding uncertainty preservation (Iron Law #7).
  - Layer 3 (`Stage-B-Tmin`): Pure-probability (`P0_cens x P_sbl -> P1_tmin`) zero-physical-leakage
    monotone Tempered-Bayes + tail-mixture fusion fitted strictly on causal `< day` rolling OOS.

Zero touches on live `T_max` modules, databases, or trading configs.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, logsumexp, stdtr

PROB_FLOOR: float = 1e-3

# Stage-A 6 orthogonal SBL operators and their strict physical sign bounds (Iron Law #5 & #6):
#   phi[0] >= 0: Decaying current trajectory thermal anomaly (DeltaT_now * exp(-dh/6))
#   phi[1] >= 0: Nocturnal cloud / downward-LW blanket anomaly ((C_obs - C_fc) * g_night)
#   phi[2] >= 0: Richardson wind-shear turbulent mixing of inversion warm reserve
#   phi[3] >= 0: Near-saturation / radiation-fog latent heat floor braking
#   phi[4] <= 0: Synoptic cold-front surge (pressure jump + 925hPa cooling * wind * evening_rem)
#   phi[5] <= 0: Active precipitation wet-bulb evaporative / melting cooling
STAGE_A_OPERATOR_NAMES: tuple[str, ...] = (
    "ch0_persistence_decay",
    "ch1_lw_cloud_blanket",
    "ch2_richardson_turb_mix",
    "ch3_dew_fog_latent_floor",
    "ch4_frontal_cold_advection",
    "ch5_precip_wetbulb_cool",
)
STAGE_A_PHI_BOUNDS: tuple[tuple[float, float], ...] = (
    (0.00, 1.25),   # phi[0] >= 0
    (0.00, 3.00),   # phi[1] >= 0
    (0.00, 2.50),   # phi[2] >= 0
    (0.00, 2.00),   # phi[3] >= 0
    (-3.00, 0.00),  # phi[4] <= 0
    (-2.50, 0.00),  # phi[5] <= 0
)

_CLOUD_WEIGHTS = {
    "OVC": 1.00,
    "VV": 1.00,
    "BKN": 0.75,
    "SCT": 0.44,
    "FEW": 0.18,
    "CLR": 0.00,
    "SKC": 0.00,
    "CAVOK": 0.00,
    "NSC": 0.05,
    "NCD": 0.00,
}
_CLOUD_TOK_RE = re.compile(r"\b(OVC|VV|BKN|SCT|FEW|CLR|SKC|CAVOK|NSC|NCD)(?:\d{3}|///)?\b")
_FOG_TOK_RE = re.compile(r"\b(?:FG|MIFG|BCFG|PRFG|FZFG|BR)\b")
_PRECIP_TOK_RE = re.compile(r"(?:\b|\+|-)(?:RA|SN|SHRA|SHSN|TSRA|DZ|RASN|FZRA|PL|GR|GS)\b")
_WIND_RE = re.compile(r"\b(?:\d{3}|VRB)(?P<spd>\d{2,3})(?:G(?P<gst>\d{2,3}))?(?P<unit>KT|MPS)\b")
_QNH_RE = re.compile(r"\b(?:Q(?P<q>\d{4})|A(?P<a>\d{4}))\b")
_BODY_TD_RE = re.compile(r"\b(?P<t>M?\d{2})/(?P<d>M?\d{2})\b")


def build_synthetic_market_geometry_c(center_int: int, unit: str, n_buckets: int = 11) -> tuple[np.ndarray, np.ndarray, list[tuple[int, int]]]:
    """Build realistic 11-bucket Polymarket geometry (`1°C` or `2°F`) in exact Celsius thresholds `(lo_c, hi_c)`.

    Under positive half-up rounding `floor(x + 0.5)`:
      - `1°C` integer bucket `k` settles when `T_c in [k - 0.5, k + 0.5)`.
      - `2°F` integer pair `[f_lo, f_lo + 1]` settles when `T_f in [f_lo - 0.5, f_lo + 1.5)`,
        i.e. `T_c in [(f_lo - 0.5 - 32)*5/9, (f_lo + 1.5 - 32)*5/9)`.
    First bucket is open-left `(-inf, hi_0)`, last bucket is open-right `[lo_{K-1}, +inf)`.
    """
    u = str(unit or "C").strip().upper()
    half = n_buckets // 2
    lo_c = np.empty(n_buckets, dtype=np.float64)
    hi_c = np.empty(n_buckets, dtype=np.float64)
    int_ranges: list[tuple[int, int]] = []

    if u == "C":
        c0 = int(center_int) - half
        for i in range(n_buckets):
            val = c0 + i
            lo_c[i] = -np.inf if i == 0 else (val - 0.5)
            hi_c[i] = np.inf if i == n_buckets - 1 else (val + 0.5)
            int_ranges.append((-9999 if i == 0 else val, 9999 if i == n_buckets - 1 else val))
    elif u == "F":
        # Align 2°F pair parity (e.g. 34-35°F even-odd pairs)
        base_even = (int(center_int) // 2) * 2 - 2 * half
        for i in range(n_buckets):
            f_lo = base_even + 2 * i
            f_hi = f_lo + 1
            lo_c[i] = -np.inf if i == 0 else ((f_lo - 0.5 - 32.0) * 5.0 / 9.0)
            hi_c[i] = np.inf if i == n_buckets - 1 else ((f_hi + 0.5 - 32.0) * 5.0 / 9.0)
            int_ranges.append((-9999 if i == 0 else f_lo, 9999 if i == n_buckets - 1 else f_hi))
    else:
        raise ValueError(f"unsupported_unit:{unit}")
    return lo_c, hi_c, int_ranges


def winning_bucket_index(settled_int: int, int_ranges: Sequence[tuple[int, int]]) -> int:
    for idx, (lo_i, hi_i) in enumerate(int_ranges):
        if lo_i <= settled_int <= hi_i:
            return idx
    return 0 if settled_int < int_ranges[0][0] else len(int_ranges) - 1


def floor_and_normalize_probs(raw_probs: np.ndarray, floor: float = PROB_FLOOR) -> np.ndarray:
    k = len(raw_probs)
    eff_floor = min(floor, 0.25 / max(1, k))
    p = np.maximum(np.asarray(raw_probs, dtype=np.float64), eff_floor)
    s = float(np.sum(p))
    return p / s if s > 0.0 else np.full(k, 1.0 / k, dtype=np.float64)


def student_t_bucket_probs(
    mu_c: float,
    sd_c: float,
    df: float,
    lo_c: np.ndarray,
    hi_c: np.ndarray,
    *,
    floor: float = PROB_FLOOR,
) -> np.ndarray:
    """Evaluate heavy-tailed Student-t bucket probabilities on exact `(lo_c, hi_c)` geometry."""
    sd = max(0.18, float(sd_c))
    nu = max(2.5, float(df))
    cdf_hi = np.where(np.isposinf(hi_c), 1.0, stdtr(nu, (hi_c - mu_c) / sd))
    cdf_lo = np.where(np.isneginf(lo_c), 0.0, stdtr(nu, (lo_c - mu_c) / sd))
    raw = np.maximum(0.0, cdf_hi - cdf_lo)
    return floor_and_normalize_probs(raw, floor=floor)


def crps_discrete_buckets(probs: np.ndarray, win_idx: int) -> float:
    cdf = np.cumsum(probs)
    obs = np.where(np.arange(len(probs)) >= int(win_idx), 1.0, 0.0)
    return float(np.sum(np.square(cdf[:-1] - obs[:-1])))


def decode_metar_sbl_observables(raw_text: str) -> dict[str, float | None]:
    """Decode cloud cover `[0,1]`, wind speed `m/s`, QNH `hPa`, dew-point depression `°C`, fog & precip flags."""
    txt = " ".join(str(raw_text or "").split())
    body = txt.split(" RMK ", 1)[0]

    clouds = [_CLOUD_WEIGHTS[m.group(1)] for m in _CLOUD_TOK_RE.finditer(body)]
    cloud_frac = max(clouds) if clouds else None

    wind_mps = None
    mw = _WIND_RE.search(body)
    if mw:
        spd = float(mw.group("spd"))
        if mw.group("gst"):
            spd = 0.7 * spd + 0.3 * float(mw.group("gst"))
        wind_mps = spd * 0.514444 if mw.group("unit") == "KT" else spd

    qnh_hpa = None
    mq = _QNH_RE.search(txt)
    if mq:
        if mq.group("q"):
            qnh_hpa = float(mq.group("q"))
        elif mq.group("a"):
            qnh_hpa = float(mq.group("a")) * 0.3386389

    dew_dep_c = None
    md = _BODY_TD_RE.search(body)
    if md:
        t_s, d_s = md.group("t"), md.group("d")
        t_v = -float(t_s[1:]) if t_s.startswith("M") else float(t_s)
        d_v = -float(d_s[1:]) if d_s.startswith("M") else float(d_s)
        dew_dep_c = max(0.0, t_v - d_v)

    has_fog = 1.0 if _FOG_TOK_RE.search(body) else 0.0
    has_precip = 1.0 if _PRECIP_TOK_RE.search(body) else 0.0

    return {
        "cloud_frac": cloud_frac,
        "wind_mps": wind_mps,
        "qnh_hpa": qnh_hpa,
        "dew_dep_c": dew_dep_c,
        "has_fog": has_fog,
        "has_precip": has_precip,
    }


# ============================================================================
# Layer 1: P0-Tmin (Bimodal AM/PM + Nocturnal LW/Cloud Rolling-60d NGR)
# ============================================================================

# P0-Tmin parameter vector theta_p0 (9 bounded DOF):
#   0: a0           global intercept (°C)                     [-2.5, +2.5]
#   1: w_det        deterministic vs ensemble blend weight    [0.00, 1.00]
#   2: b_bimodal    AM/PM dual-trough competition shift (<=0) [-2.0, 0.00]
#   3: b_lw_cloud   nocturnal cloud/LW blanket slope (>=0)    [0.00, 2.50]
#   4: c0_log_sd    base log scale                            [-1.2, +1.2]
#   5: c1_log_se    ensemble spread log-coupling (>=0)        [0.00, 1.20]
#   6: c2_z_det     inter-det disagreement slope (>=0)        [0.00, 0.80]
#   7: c3_bimodal   dual-trough scale compression             [-0.6, +0.6]
#   8: log_dnu      df = 3.0 + exp(log_dnu)                   [-2.0, +3.5]
P0_TMIN_DEFAULT_THETA = np.array([0.0, 0.45, -0.25, 0.35, 0.25, 0.45, 0.15, 0.0, 1.6], dtype=np.float64)
P0_TMIN_BOUNDS: tuple[tuple[float, float], ...] = (
    (-2.50, 2.50),
    (0.00, 1.00),
    (-2.00, 0.00),  # monotone <= 0: two competing troughs can only pull expected minimum down
    (0.00, 2.50),   # monotone >= 0: thicker nocturnal cloud/LW blanket warms T_min
    (-1.20, 1.20),
    (0.00, 1.20),
    (0.00, 0.80),
    (-0.60, 0.60),
    (-2.00, 3.50),
)


def predict_p0_tmin_single(
    rec: Mapping[str, Any],
    theta: np.ndarray,
    *,
    bimodal_enabled: bool = True,
) -> tuple[np.ndarray, float, float, float]:
    """Return `(probs, mu_c, sd_c, df)` for one pre-day `P0-Tmin` record."""
    mu_e = float(rec["mu_ens_c"])
    se = max(0.25, float(rec["sd_ens_c"]))
    f_det = float(rec["f_det_c"])
    z_det = float(rec["z_det_c"])
    kappa_bi = float(rec["kappa_bimodal"]) if bimodal_enabled else 0.0
    r_lw = float(rec["r_lw_anom"]) if bimodal_enabled else 0.0

    mu = (
        mu_e
        + theta[0]
        + theta[1] * (f_det - mu_e)
        + theta[2] * kappa_bi
        + theta[3] * r_lw
    )
    sd = math.exp(
        theta[4]
        + theta[5] * math.log(se)
        + theta[6] * z_det
        + theta[7] * kappa_bi
    )
    df = 3.0 + math.exp(float(np.clip(theta[8], -2.0, 3.5)))
    probs = student_t_bucket_probs(mu, sd, df, rec["lo_c"], rec["hi_c"])
    return probs, mu, sd, df


def fit_p0_tmin_theta(
    train_records: Sequence[Mapping[str, Any]],
    *,
    bimodal_enabled: bool = True,
    l2_reg: float = 1e-3,
    init_theta: np.ndarray | None = None,
) -> np.ndarray:
    """Fit bounded Student-t NGR `theta_p0` by proper LogScore MLE on strictly prior rolling-60d records."""
    if len(train_records) < 40:
        th = P0_TMIN_DEFAULT_THETA.copy()
        if not bimodal_enabled:
            th[2], th[3], th[7] = 0.0, 0.0, 0.0
        return th

    prior_center = P0_TMIN_DEFAULT_THETA.copy()
    x0 = init_theta.copy() if init_theta is not None else P0_TMIN_DEFAULT_THETA.copy()
    bounds = list(P0_TMIN_BOUNDS)
    if not bimodal_enabled:
        prior_center[2], prior_center[3], prior_center[7] = 0.0, 0.0, 0.0
        x0[2], x0[3], x0[7] = 0.0, 0.0, 0.0
        bounds[2] = (0.0, 0.0)
        bounds[3] = (0.0, 0.0)
        bounds[7] = (0.0, 0.0)

    mu_e = np.array([float(r["mu_ens_c"]) for r in train_records], dtype=np.float64)
    log_se = np.log(np.maximum(0.25, np.array([float(r["sd_ens_c"]) for r in train_records], dtype=np.float64)))
    f_det = np.array([float(r["f_det_c"]) for r in train_records], dtype=np.float64)
    z_det = np.array([float(r["z_det_c"]) for r in train_records], dtype=np.float64)
    k_bi = np.array([float(r["kappa_bimodal"]) if bimodal_enabled else 0.0 for r in train_records], dtype=np.float64)
    r_lw = np.array([float(r["r_lw_anom"]) if bimodal_enabled else 0.0 for r in train_records], dtype=np.float64)
    win_lo = np.array([float(r["lo_c"][r["win_idx"]]) for r in train_records], dtype=np.float64)
    win_hi = np.array([float(r["hi_c"][r["win_idx"]]) for r in train_records], dtype=np.float64)

    def loss(th: np.ndarray) -> float:
        mu = mu_e + th[0] + th[1] * (f_det - mu_e) + th[2] * k_bi + th[3] * r_lw
        sd = np.maximum(0.18, np.exp(th[4] + th[5] * log_se + th[6] * z_det + th[7] * k_bi))
        nu = 3.0 + math.exp(float(np.clip(th[8], -2.0, 3.5)))
        c_hi = np.where(np.isposinf(win_hi), 1.0, stdtr(nu, (win_hi - mu) / sd))
        c_lo = np.where(np.isneginf(win_lo), 0.0, stdtr(nu, (win_lo - mu) / sd))
        p_win = np.maximum(1e-6, c_hi - c_lo)
        nll = -float(np.mean(np.log(p_win)))
        pen = l2_reg * float(np.sum(np.square(th - prior_center)))
        return nll + pen

    res = minimize(loss, x0, method="L-BFGS-B", bounds=bounds, options={"maxiter": 80, "ftol": 1e-6})
    return np.asarray(res.x, dtype=np.float64)


# ============================================================================
# Layer 2: Stage-A-Tmin (`seb_sbl_tmin` Upper-Censored Bimodal SBL Kernel)
# ============================================================================

# Stage-A parameter vector theta_a (10 bounded DOF = 6 physical slopes + 4 scale/df params):
#   0..5: phi[0..5] (locked to STAGE_A_PHI_BOUNDS)
#   6: s0_log_scale  base residual scale multiplier   [-0.80, +0.80]
#   7: gamma_tau     progress variance decay (>=0)    [0.10,  1.50]
#   8: s1_anom_wid   surprise broadening (>=0)        [0.00,  0.50]
#   9: log_dnu_a     df = 3.0 + exp(log_dnu_a)        [-2.00, +3.50]
STAGE_A_DEFAULT_THETA = np.array([0.55, 0.45, 0.30, 0.20, -0.35, -0.25, 0.0, 0.55, 0.08, 1.5], dtype=np.float64)
STAGE_A_ALL_BOUNDS: tuple[tuple[float, float], ...] = STAGE_A_PHI_BOUNDS + (
    (-0.80, 0.80),
    (0.10, 1.50),
    (0.00, 0.50),
    (-2.00, 3.50),
)


def validate_stage_a_tmin_sign_hygiene(theta_a: Sequence[float]) -> dict[str, Any]:
    """Enforce SEB Orthogonal Iron Law #6: `sign_violations == 0` across all 6 SBL channels."""
    violations: list[str] = []
    for idx, (name, (lo, hi)) in enumerate(zip(STAGE_A_OPERATOR_NAMES, STAGE_A_PHI_BOUNDS)):
        val = float(theta_a[idx])
        if val < lo - 1e-9 or val > hi + 1e-9:
            violations.append(f"{name}={val:.6f} outside [{lo},{hi}]")
    return {
        "sign_violations": len(violations),
        "violations": violations,
        "verdict": "PASS" if not violations else "FAIL",
    }


def running_ceiling_survival_prob(
    x_thresh_c: np.ndarray,
    r_min_c: float,
    r_resolution_c: float,
) -> np.ndarray:
    """Closed-form `P(R_t^min >= x)` preserving `1°C` integer-METAR rounding uncertainty (Iron Law #7).

    - When sub-degree `RMK Tsnnnsnnn` (`0.1°C`) is present: exact step `1.0` if `r_min_c >= x` else `0.0`
      (with `0.1°C` micro-width `[r - 0.05, r + 0.05]`).
    - When only whole-degree body `TT/DD` (`1.0°C`) is present: true reading lies in `[r - 0.5, r + 0.5)`,
      so `P(R_true >= x) = clip((r + 0.5 - x) / 1.0, 0.0, 1.0)`.
    """
    half_w = 0.05 if r_resolution_c <= 0.15 else 0.50
    width = 2.0 * half_w
    return np.clip((float(r_min_c) + half_w - x_thresh_c) / width, 0.0, 1.0)


def upper_censored_tmin_bucket_probs(
    *,
    mu_rem_c: float,
    sd_rem_c: float,
    df: float,
    r_min_c: float,
    r_resolution_c: float,
    lo_c: np.ndarray,
    hi_c: np.ndarray,
    floor: float = 1e-4,
) -> np.ndarray:
    """Exact closed-form `P(min(R_t^min, T_rem) in [lo_k, hi_k))` via survival product `S_R(x) * S_rem(x)`."""
    sd = max(0.15, float(sd_rem_c))
    nu = max(2.5, float(df))

    def survival_total(x_arr: np.ndarray) -> np.ndarray:
        out = np.empty_like(x_arr, dtype=np.float64)
        neg_inf = np.isneginf(x_arr)
        pos_inf = np.isposinf(x_arr)
        fin = ~(neg_inf | pos_inf)
        out[neg_inf] = 1.0
        out[pos_inf] = 0.0
        if np.any(fin):
            xf = x_arr[fin]
            s_r = running_ceiling_survival_prob(xf, r_min_c, r_resolution_c)
            s_rem = 1.0 - stdtr(nu, (xf - mu_rem_c) / sd)
            out[fin] = s_r * s_rem
        return out

    s_lo = survival_total(lo_c)
    s_hi = survival_total(hi_c)
    raw = np.maximum(0.0, s_lo - s_hi)

    # Apply tiny floor ONLY to physically alive buckets (`S_R(lo_k) > 0`) so dead upper buckets stay strictly 0!
    alive = np.where(np.isneginf(lo_c), 1.0, running_ceiling_survival_prob(lo_c, r_min_c, r_resolution_c)) > 1e-9
    n_alive = int(np.sum(alive))
    if n_alive == 0:
        raw[0] = 1.0
        return raw
    eff_fl = min(floor, 0.10 / n_alive)
    p = np.where(alive, np.maximum(raw, eff_fl), 0.0)
    tot = float(np.sum(p))
    return p / tot if tot > 0.0 else np.where(alive, 1.0 / n_alive, 0.0)


def predict_stage_a_tmin_frame(
    frame: Mapping[str, Any],
    theta_a: np.ndarray,
    *,
    active_channel_mask: Sequence[bool] = (True, True, True, True, True, True),
) -> tuple[np.ndarray, float, float]:
    """Predict `P_sbl(B_k)` and `(mu_rem_c, sd_rem_c)` for one intraday frame."""
    x_vec = np.asarray(frame["x6"], dtype=np.float64)
    phi = np.asarray(theta_a[:6], dtype=np.float64) * np.asarray(active_channel_mask, dtype=np.float64)
    delta_c = float(np.dot(phi, x_vec))
    mu_rem = float(frame["mu_rem_base_c"]) + delta_c

    tau = float(np.clip(frame["tau_info"], 0.0, 0.98))
    sd0 = max(0.25, float(frame["p0_sd_c"]))
    sd_rem = sd0 * ((1.0 - tau) ** float(theta_a[7])) * math.exp(
        float(theta_a[6]) + float(theta_a[8]) * min(6.0, abs(float(frame["dt_now_c"])))
    )
    df = 3.0 + math.exp(float(np.clip(theta_a[9], -2.0, 3.5)))
    probs = upper_censored_tmin_bucket_probs(
        mu_rem_c=mu_rem,
        sd_rem_c=sd_rem,
        df=df,
        r_min_c=float(frame["r_min_c"]),
        r_resolution_c=float(frame["r_res_c"]),
        lo_c=frame["lo_c"],
        hi_c=frame["hi_c"],
    )
    return probs, mu_rem, sd_rem


def fit_stage_a_tmin_theta(
    train_frames: Sequence[Mapping[str, Any]],
    *,
    active_channel_mask: Sequence[bool] = (True, True, True, True, True, True),
    l2_reg: float = 2e-3,
) -> np.ndarray:
    """Fit bounded 6-channel upper-censored SBL kernel on strictly prior historical station-days."""
    if len(train_frames) < 100:
        th = STAGE_A_DEFAULT_THETA.copy()
        for i, m in enumerate(active_channel_mask):
            if not m:
                th[i] = 0.0
        return th

    x0 = STAGE_A_DEFAULT_THETA.copy()
    bounds = list(STAGE_A_ALL_BOUNDS)
    for i, m in enumerate(active_channel_mask):
        if not m:
            x0[i] = 0.0
            bounds[i] = (0.0, 0.0)

    x_mat = np.array([f["x6"] for f in train_frames], dtype=np.float64)
    mu_base = np.array([float(f["mu_rem_base_c"]) for f in train_frames], dtype=np.float64)
    tau = np.clip(np.array([float(f["tau_info"]) for f in train_frames], dtype=np.float64), 0.0, 0.98)
    sd0 = np.maximum(0.25, np.array([float(f["p0_sd_c"]) for f in train_frames], dtype=np.float64))
    abs_dt = np.minimum(6.0, np.abs(np.array([float(f["dt_now_c"]) for f in train_frames], dtype=np.float64)))
    r_min = np.array([float(f["r_min_c"]) for f in train_frames], dtype=np.float64)
    r_hw = np.where(np.array([float(f["r_res_c"]) for f in train_frames]) <= 0.15, 0.05, 0.50)
    w_lo = np.array([float(f["lo_c"][f["win_idx"]]) for f in train_frames], dtype=np.float64)
    w_hi = np.array([float(f["hi_c"][f["win_idx"]]) for f in train_frames], dtype=np.float64)

    def _surv_vec(x_thr: np.ndarray, mu_r: np.ndarray, sd_r: np.ndarray, nu: float) -> np.ndarray:
        out = np.empty_like(x_thr, dtype=np.float64)
        ninf = np.isneginf(x_thr)
        pinf = np.isposinf(x_thr)
        fin = ~(ninf | pinf)
        out[ninf] = 1.0
        out[pinf] = 0.0
        if np.any(fin):
            sr = np.clip((r_min[fin] + r_hw[fin] - x_thr[fin]) / (2.0 * r_hw[fin]), 0.0, 1.0)
            srem = 1.0 - stdtr(nu, (x_thr[fin] - mu_r[fin]) / sd_r[fin])
            out[fin] = sr * srem
        return out

    def loss(th: np.ndarray) -> float:
        mu_r = mu_base + x_mat @ th[:6]
        sd_r = np.maximum(0.15, sd0 * ((1.0 - tau) ** th[7]) * np.exp(th[6] + th[8] * abs_dt))
        nu = 3.0 + math.exp(float(np.clip(th[9], -2.0, 3.5)))
        p_win = np.maximum(1e-5, _surv_vec(w_lo, mu_r, sd_r, nu) - _surv_vec(w_hi, mu_r, sd_r, nu))
        return -float(np.mean(np.log(p_win))) + l2_reg * float(np.sum(np.square(th - x0)))

    res = minimize(loss, x0, method="L-BFGS-B", bounds=bounds, options={"maxiter": 140, "ftol": 1e-7})
    return np.asarray(res.x, dtype=np.float64)


# ============================================================================
# Layer 3: Stage-B-Tmin v2 (U-Shaped Bimodal Trough-Proximity Pure-Probability Fusion)
# ============================================================================

# Stage-B v2 parameter vector theta_b (6 bounded pure-probability DOF, zero physical feature leakage):
#   0: w_trough       logit Stage-A weight at dawn & midnight troughs [ 0.50, +6.50]
#   1: w_mid_dip      midday plateau shrinkage toward P0_rem (>= 0)   [ 0.00, +5.50]
#   2: gamma_p0       P0_rem log-odds calibration exponent            [ 0.65, +1.35]
#   3: gamma_psbl     Stage-A log-odds calibration exponent           [ 0.75, +1.30]
#   4: c_dis_damp     JS-divergence disagreement tempering (>= 0)     [ 0.00, +1.50]
#   5: lam_tail_logit linear mixture tail-protection logit            [-8.00, +0.50]
STAGE_B_DEFAULT_THETA = np.array([5.8, 2.2, 1.0, 1.0, 0.15, -6.0], dtype=np.float64)
STAGE_B_BOUNDS: tuple[tuple[float, float], ...] = (
    (0.50, 8.50),   # high Stage-A trust when directly observing dawn (<=8.5h) or night (>=20.5h) cooling
    (0.00, 6.50),   # monotone >= 0: midday plateau (11-16h, ~10h ahead of 23:59 trough) shrinks toward P0_rem
    (0.65, 1.35),
    (0.75, 1.30),
    (0.00, 1.50),   # monotone >= 0: strong inter-model disagreement tempers overconfidence
    (-9.00, 0.50),  # allows near-zero linear tail leakage at dawn while permitting fat-tail cushion if needed
)


def bimodal_midday_distance(local_hour: float) -> float:
    """Dimensionless U-shaped distance from the two nocturnal T_min windows (`0.0` strictly at `<=8.5h` & `>=20.5h`, `1.0` at `14.5h`)."""
    u = float(np.clip((float(local_hour) - 8.5) / 12.0, 0.0, 1.0))
    if u <= 0.0 or u >= 1.0:
        return 0.0
    s = math.sin(math.pi * u)
    return s * s


def censor_p0_with_running_ceiling(
    p0_mu_c: float,
    p0_sd_c: float,
    p0_df: float,
    r_min_c: float,
    r_resolution_c: float,
    lo_c: np.ndarray,
    hi_c: np.ndarray,
) -> np.ndarray:
    """Condition unmasked `P0-Tmin` solely on the observed running ceiling `R_t^min` (`0` physical operators)."""
    return upper_censored_tmin_bucket_probs(
        mu_rem_c=p0_mu_c,
        sd_rem_c=p0_sd_c,
        df=p0_df,
        r_min_c=r_min_c,
        r_resolution_c=r_resolution_c,
        lo_c=lo_c,
        hi_c=hi_c,
    )


def fuse_stage_b_tmin(
    p0_cens: np.ndarray,
    p_sbl: np.ndarray,
    tau_info: float,
    theta_b: np.ndarray,
    *,
    local_hour: float | None = None,
) -> np.ndarray:
    """Pure-probability U-shaped Tempered-Bayes + tail-protection fusion `P0_cens x P_sbl -> P1_tmin`."""
    alive = (p0_cens > 0.0) | (p_sbl > 0.0)
    if int(np.sum(alive)) <= 1:
        out = np.where(alive, 1.0, 0.0)
        return out / max(1e-12, float(np.sum(out)))

    p0_safe = np.maximum(p0_cens, 1e-9)
    pa_safe = np.maximum(p_sbl, 1e-9)
    m_mid = 0.5 * (p0_safe + pa_safe)
    js_div = 0.5 * float(np.sum(p0_safe * np.log(p0_safe / m_mid) + pa_safe * np.log(pa_safe / m_mid)))

    if local_hour is not None:
        m_dist = bimodal_midday_distance(local_hour)
    else:
        # Fallback parabolic bridge `4 * tau * (1 - tau)` peaking at midday tau=0.5
        t_c = float(np.clip(tau_info, 0.0, 1.0))
        m_dist = 4.0 * t_c * (1.0 - t_c)

    w_a = float(expit(theta_b[0] - theta_b[1] * m_dist))
    damp = 1.0 / (1.0 + float(theta_b[4]) * max(0.0, js_div))

    log_pool = damp * (
        (1.0 - w_a) * float(theta_b[2]) * np.log(p0_safe)
        + w_a * float(theta_b[3]) * np.log(pa_safe)
    )
    log_pool = np.where(alive, log_pool, -1e30)
    log_pool -= float(logsumexp(log_pool[alive]))
    p_logpool = np.where(alive, np.exp(log_pool), 0.0)

    p_lin = (1.0 - w_a) * p0_cens + w_a * p_sbl
    lam = float(expit(theta_b[5]))
    p_mix = (1.0 - lam) * p_logpool + lam * p_lin

    # Enforce 1e-4 floor across alive buckets matching Stage-A scale
    n_alive = int(np.sum(alive))
    fl = min(1e-4, 0.10 / n_alive)
    p_out = np.where(alive, np.maximum(p_mix, fl), 0.0)
    return p_out / float(np.sum(p_out))


def fit_stage_b_tmin_theta(
    oos_stage_a_frames: Sequence[Mapping[str, Any]],
    *,
    l2_reg: float = 5e-4,
) -> np.ndarray:
    """Fit 6-DOF U-shaped Stage-B strictly on causal out-of-sample `(p0_cens, p_sbl, h_eval, win_idx)` tuples."""
    if len(oos_stage_a_frames) < 80:
        return STAGE_B_DEFAULT_THETA.copy()

    x0 = STAGE_B_DEFAULT_THETA.copy()
    p0_mat = np.array([fr["p0_cens"] for fr in oos_stage_a_frames], dtype=np.float64)
    pa_mat = np.array([fr["p_sbl"] for fr in oos_stage_a_frames], dtype=np.float64)
    m_vec = np.array(
        [
            bimodal_midday_distance(float(fr["h_eval"]))
            if "h_eval" in fr
            else 4.0 * float(fr["tau_info"]) * (1.0 - float(fr["tau_info"]))
            for fr in oos_stage_a_frames
        ],
        dtype=np.float64,
    )[:, None]
    win_vec = np.array([int(fr["win_idx"]) for fr in oos_stage_a_frames], dtype=np.int64)
    rows_idx = np.arange(len(oos_stage_a_frames))

    alive = (p0_mat > 0.0) | (pa_mat > 0.0)
    p0_s = np.maximum(p0_mat, 1e-9)
    pa_s = np.maximum(pa_mat, 1e-9)
    lp0 = np.log(p0_s)
    lpa = np.log(pa_s)
    m_mid = 0.5 * (p0_s + pa_s)
    js_vec = 0.5 * np.maximum(0.0, np.sum(p0_s * (lp0 - np.log(m_mid)) + pa_s * (lpa - np.log(m_mid)), axis=1))[:, None]

    def loss(th: np.ndarray) -> float:
        w_a = expit(th[0] - th[1] * m_vec)
        damp = 1.0 / (1.0 + th[4] * js_vec)
        log_pool = damp * ((1.0 - w_a) * th[2] * lp0 + w_a * th[3] * lpa)
        log_pool = np.where(alive, log_pool, -1e30)
        lse = np.max(log_pool, axis=1, keepdims=True)
        lse = lse + np.log(np.maximum(1e-30, np.sum(np.where(alive, np.exp(log_pool - lse), 0.0), axis=1, keepdims=True)))
        p_lp = np.where(alive, np.exp(log_pool - lse), 0.0)
        p_lin = (1.0 - w_a) * p0_mat + w_a * pa_mat
        lam = float(expit(th[5]))
        p_mix = (1.0 - lam) * p_lp + lam * p_lin
        p_win = np.maximum(1e-7, p_mix[rows_idx, win_vec])
        return -float(np.mean(np.log(p_win))) + l2_reg * float(np.sum(np.square(th - x0)))

    res = minimize(loss, x0, method="L-BFGS-B", bounds=STAGE_B_BOUNDS, options={"maxiter": 90, "ftol": 1e-7})
    return np.asarray(res.x, dtype=np.float64)
