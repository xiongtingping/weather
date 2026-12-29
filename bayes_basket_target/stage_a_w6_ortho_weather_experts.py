"""Pure-function Stage-A v38.0 (`W6`) Orthogonal 4-Expert Weather-Regime + Scale/Tail Kernel.

Upgrades Stage-A (`P_seb`) from a 2-head slow thermal-declination background mixture (`:warm` / `:cool`)
to an orthogonal 4-expert Exact ProbMix combining:
  1) Slow solar/land-sea thermal background heads (`{st}:warm`, `{st}:cool`), weighted by `w_warm`;
  2) Fast boundary-layer physical weather-regime heads (`{st}:rad` deep-BLH clear/dry radiative mixing
     vs `{st}:supp` shallow-BLH cloudy/humid/capped), weighted by `w_rad = sigmoid(kappa_wx * I_wx)`;
  3) Monotonic 4-parameter weather-regime scale & dynamic Student-t heavy-tail law:
       eta_sigma(G_wx) = eta_rad * G_rad + eta_syn * G_syn          (eta_rad <= 0, eta_syn >= 0)
       nu(G_wx)        = 2.5 + exp(clip(c_0 - d_ln_nu_turb * G_turb, -2.0, 3.0))  (d_ln_nu_turb >= 0)

100% train-inference homologous (`正交铁律 7`, golden-sample vector-scalar parity < 1e-13):
  - Uses ONLY native inputs present identically in the 2-year training corpus, `zero_leakage_panel_v2`,
    60d & post-cutoff L2 panels (`infer_kw_base`), `seb_bsm_board.py`, and live `mos_bayes_materializer.py`.
  - Zero satellite dependency in regime routing (`FULL_SAT` & `METAR_ONLY_NO_SAT` share identical `I_wx`
    and `G_wx`), eliminating daytime/nighttime or satellite-dropout regime jumps.
  - Fail-closed zero-drift passthrough: any artifact without `stage_a_ortho_w6_weather.enabled == True`
    executes the exact v36.3..v37.4 code path bit-for-bit (`max|dP1| == 0.0`).
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import functools
import inspect
import math
from typing import Any, Iterator, Mapping, Sequence

import numpy as np
from scipy.special import expit

from . import seb_bayes_p1 as seb_p1
from . import stage_a_v36_2_soft_season as soft_season
from . import stage_a_v36_4_ortho_operators as ortho_ops

W6_SCHEMA_V1 = "stage_a_w6_ortho_4expert_wx_v1"
DEFAULT_WX_SHARE = 0.50
DEFAULT_KAPPA_WX = 1.60
DEFAULT_DTR_WEIGHT = 0.35
BOUNDARY_EPS = 1e-6

# Station climatology dispersion floors preventing noise amplification at constant-climate stations
SD_FLOOR_DTR = 1.20
SD_FLOOR_BDEEP = 0.18
SD_FLOOR_LO = 0.20
SD_FLOOR_RH = 8.0
SD_FLOOR_UWX = 0.35
SD_FLOOR_SP = 0.20
SD_FLOOR_DTAIR = 1.80


def extract_bdeep_from_xsc8_vec(xsc8: np.ndarray, rem: np.ndarray) -> np.ndarray:
    """Recover dimensionless deep-BLH index `clip((blh_pk - 700)/550, -1.2, 1.0)` smoothly for `rem in [0, 1]`."""
    r = np.maximum(np.asarray(rem, dtype=np.float64), 0.0)
    r_safe = np.maximum(r, 0.02)
    taper = np.minimum(1.0, r / 0.02)
    raw = -np.clip(np.asarray(xsc8, dtype=np.float64) / r_safe, -1.2, 1.0)
    return raw * taper


def extract_bdeep_from_xsc8_scalar(xsc8_val: float, rem_val: float) -> float:
    r = max(float(rem_val), 0.0)
    r_safe = max(r, 0.02)
    taper = min(1.0, r / 0.02)
    raw = -max(-1.2, min(1.0, float(xsc8_val) / r_safe))
    return float(raw * taper)


def resolve_lo_eff_from_infer_kwargs(raw_kw: Mapping[str, Any]) -> float | None:
    """Extract homologous 6h/instantaneous low-cloud fraction `[0, 1]` from canonical `infer()` kwargs."""
    lo6_in = raw_kw.get("lo_6h")
    if lo6_in is not None and math.isfinite(float(lo6_in)):
        return max(0.0, min(1.0, float(lo6_in)))
    tau_v = max(0.0, min(1.0, float(raw_kw.get("tau", 0.0))))
    phi_in = raw_kw.get("phi_mean") if raw_kw.get("phi_mean") is not None else raw_kw.get("phi_18")
    tv0_v = max(0.0, min(1.0, float(raw_kw["tau_orig"]))) if raw_kw.get("tau_orig") is not None else tau_v
    act_o = (0.15 + 0.85 * min(1.0, tv0_v / 0.18)) * (1.0 - tv0_v)
    if phi_in is not None and len(phi_in) > 16 and act_o > 1e-4:
        return max(0.0, min(1.0, float(phi_in[16]) / act_o))
    return None


def fit_station_wx_climatology_vec(
    *,
    train_mask: np.ndarray,
    st_idx: np.ndarray,
    st_list: Sequence[str],
    xsc8: np.ndarray,
    rem: np.ndarray,
    lo_eff: np.ndarray,
    rh_obs: np.ndarray,
    shape_spread: np.ndarray,
    dt_airmass_24h: np.ndarray,
    dtr_fc: np.ndarray | None = None,
    dtr_weight: float = 0.0,
) -> dict[str, dict[str, Any]]:
    """Strictly causal per-station weather-regime climatology fitted on ``train_mask`` ONLY."""
    bdeep = extract_bdeep_from_xsc8_vec(xsc8, rem)
    tm = np.asarray(train_mask, dtype=bool)
    w_dtr = max(0.0, min(1.0, float(dtr_weight)))
    use_dtr = (dtr_fc is not None) and (w_dtr > 0.0)
    dtr_arr = np.asarray(dtr_fc, dtype=np.float64) if dtr_fc is not None else None

    clim: dict[str, dict[str, Any]] = {}
    for si, st_raw in enumerate(st_list):
        st_u = str(st_raw).strip().upper()
        mt = tm & (st_idx == si)
        if not np.any(mt):
            continue

        bd_tr = bdeep[mt & np.isfinite(bdeep)]
        med_bd = float(np.median(bd_tr)) if len(bd_tr) > 10 else 0.0
        sd_bd = max(float(np.std(bd_tr)), SD_FLOOR_BDEEP) if len(bd_tr) > 10 else 0.45

        lo_tr = lo_eff[mt & np.isfinite(lo_eff)]
        med_lo = float(np.median(lo_tr)) if len(lo_tr) > 10 else 0.25
        sd_lo = max(float(np.std(lo_tr)), SD_FLOOR_LO) if len(lo_tr) > 10 else 0.30

        rh_tr = rh_obs[mt & np.isfinite(rh_obs)]
        med_rh = float(np.median(rh_tr)) if len(rh_tr) > 10 else 68.0
        sd_rh = max(float(np.std(rh_tr)), SD_FLOOR_RH) if len(rh_tr) > 10 else 15.0

        med_dtr, sd_dtr = 7.5, 2.2
        if dtr_arr is not None:
            dt_tr = dtr_arr[mt & np.isfinite(dtr_arr)]
            if len(dt_tr) > 10:
                med_dtr = float(np.median(dt_tr))
                sd_dtr = max(float(np.std(dt_tr)), SD_FLOOR_DTR)

        z_bd = np.clip((bdeep[mt] - med_bd) / sd_bd, -3.5, 3.5)
        lo_m = lo_eff[mt]
        z_nl = np.where(np.isfinite(lo_m), np.clip(-(lo_m - med_lo) / sd_lo, -3.5, 3.5), 0.0)
        rh_m = rh_obs[mt]
        z_dr = np.where(np.isfinite(rh_m), np.clip(-(rh_m - med_rh) / sd_rh, -3.5, 3.5), 0.0)
        u_base = 0.50 * z_bd + 0.30 * z_nl + 0.20 * z_dr
        if use_dtr and dtr_arr is not None:
            dtr_m = dtr_arr[mt]
            z_dtr = np.where(np.isfinite(dtr_m), np.clip((dtr_m - med_dtr) / sd_dtr, -3.5, 3.5), 0.0)
            u_tr = w_dtr * z_dtr + (1.0 - w_dtr) * u_base
        else:
            u_tr = u_base
        med_u = float(np.median(u_tr))
        sd_u = max(float(np.std(u_tr)), SD_FLOOR_UWX)

        sp_tr = shape_spread[mt & np.isfinite(shape_spread)]
        med_sp = float(np.median(sp_tr)) if len(sp_tr) > 10 else 0.65
        sd_sp = max(float(np.std(sp_tr)), SD_FLOOR_SP) if len(sp_tr) > 10 else 0.30

        dta_tr = dt_airmass_24h[mt & np.isfinite(dt_airmass_24h)]
        sd_dta = max(float(np.std(dta_tr)), SD_FLOOR_DTAIR) if len(dta_tr) > 10 else 2.50

        entry: dict[str, Any] = {
            "bdeep": [round(med_bd, 5), round(sd_bd, 5)],
            "lo": [round(med_lo, 5), round(sd_lo, 5)],
            "rh": [round(med_rh, 4), round(sd_rh, 4)],
            "u_wx": [round(med_u, 5), round(sd_u, 5)],
            "sp": [round(med_sp, 5), round(sd_sp, 5)],
            "dtair_sd": round(sd_dta, 5),
        }
        if dtr_arr is not None:
            entry["dtr"] = [round(med_dtr, 5), round(sd_dtr, 5)]
        clim[st_u] = entry

    if "KBKF" in clim and "KDEN" not in clim:
        clim["KDEN"] = dict(clim["KBKF"])
    return clim


def eval_w6_wx_state_vec(
    *,
    st_idx: np.ndarray,
    st_list: Sequence[str],
    station_wx_clim: Mapping[str, Mapping[str, Any]],
    xsc8: np.ndarray,
    rem: np.ndarray,
    lo_eff: np.ndarray,
    rh_obs: np.ndarray,
    shape_spread: np.ndarray,
    dt_airmass_24h: np.ndarray,
    ua_adv: np.ndarray,
    dp_syn_dt: np.ndarray,
    dt_1h_c: np.ndarray,
    cool_c: np.ndarray,
    dtd_dt: np.ndarray,
    p0_mu_c: np.ndarray,
    dtr_fc: np.ndarray | None = None,
    dtr_weight: float = 0.0,
    kappa_wx: float = DEFAULT_KAPPA_WX,
) -> dict[str, np.ndarray]:
    """Vectorized evaluation of W6 weather index `i_wx`, `w_rad`, and 4 physical gates `(g_rad, g_cap, g_syn, g_conv)`."""
    n = len(st_idx)
    bdeep = extract_bdeep_from_xsc8_vec(xsc8, rem)
    i_wx = np.zeros(n, dtype=np.float64)
    z_dta = np.zeros(n, dtype=np.float64)
    z_sp = np.zeros(n, dtype=np.float64)
    w_dtr = max(0.0, min(1.0, float(dtr_weight)))
    use_dtr = (dtr_fc is not None) and (w_dtr > 0.0)
    dtr_arr = np.asarray(dtr_fc, dtype=np.float64) if use_dtr else None

    for si, st in enumerate(st_list):
        ms = st_idx == si
        if not np.any(ms):
            continue
        c = station_wx_clim.get(str(st).strip().upper())
        if c is None:
            continue
        med_bd, sd_bd = float(c["bdeep"][0]), max(float(c["bdeep"][1]), SD_FLOOR_BDEEP)
        med_lo, sd_lo = float(c["lo"][0]), max(float(c["lo"][1]), SD_FLOOR_LO)
        med_rh, sd_rh = float(c["rh"][0]), max(float(c["rh"][1]), SD_FLOOR_RH)
        med_u, sd_u = float(c["u_wx"][0]), max(float(c["u_wx"][1]), SD_FLOOR_UWX)
        med_sp, sd_sp = float(c["sp"][0]), max(float(c["sp"][1]), SD_FLOOR_SP)
        sd_dta = max(float(c["dtair_sd"]), SD_FLOOR_DTAIR)

        z_bd = np.clip((bdeep[ms] - med_bd) / sd_bd, -3.5, 3.5)
        lo_m = lo_eff[ms]
        z_nl = np.where(np.isfinite(lo_m), np.clip(-(lo_m - med_lo) / sd_lo, -3.5, 3.5), 0.0)
        rh_m = rh_obs[ms]
        z_dr = np.where(np.isfinite(rh_m), np.clip(-(rh_m - med_rh) / sd_rh, -3.5, 3.5), 0.0)
        u_base = 0.50 * z_bd + 0.30 * z_nl + 0.20 * z_dr
        if use_dtr and dtr_arr is not None and "dtr" in c:
            med_dtr, sd_dtr = float(c["dtr"][0]), max(float(c["dtr"][1]), SD_FLOOR_DTR)
            dtr_m = dtr_arr[ms]
            z_dtr = np.where(np.isfinite(dtr_m), np.clip((dtr_m - med_dtr) / sd_dtr, -3.5, 3.5), 0.0)
            u_m = w_dtr * z_dtr + (1.0 - w_dtr) * u_base
        elif use_dtr:
            u_m = (1.0 - w_dtr) * u_base
        else:
            u_m = u_base
        i_wx[ms] = np.clip((u_m - med_u) / sd_u, -3.5, 3.5)

        dta_m = dt_airmass_24h[ms]
        z_dta[ms] = np.where(np.isfinite(dta_m), np.clip(np.abs(dta_m) / sd_dta, 0.0, 4.0), 0.0)
        sp_m = shape_spread[ms]
        z_sp[ms] = np.where(np.isfinite(sp_m), np.clip((sp_m - med_sp) / sd_sp, -2.0, 4.0), 0.0)

    w_rad = expit(np.clip(float(kappa_wx) * i_wx, -20.0, 20.0))

    lo_safe = np.where(np.isfinite(lo_eff), np.clip(lo_eff, 0.0, 1.0), 0.25)
    rh_safe = np.where(np.isfinite(rh_obs), np.clip(rh_obs, 0.0, 100.0), 68.0)
    ua_safe = np.where(np.isfinite(ua_adv), np.abs(ua_adv), 0.0)
    dp_safe = np.where(np.isfinite(dp_syn_dt), np.abs(dp_syn_dt), 0.0)
    dt1_drop = np.where(np.isfinite(dt_1h_c), np.maximum(0.0, -dt_1h_c), 0.0)
    cool_safe = np.where(np.isfinite(cool_c), np.clip(cool_c, 0.0, 3.0), 0.0)
    dtd_pos = np.where(np.isfinite(dtd_dt), np.maximum(0.0, dtd_dt), 0.0)
    p0_safe = np.where(np.isfinite(p0_mu_c), p0_mu_c, 18.0)

    g_rad = expit(1.25 * i_wx)
    g_cap = expit(-1.25 * i_wx) * expit(((lo_safe - 0.35) / 0.22) + ((rh_safe - 74.0) / 14.0))
    g_syn = expit(z_dta + 0.55 * np.maximum(0.0, z_sp) + 0.60 * np.minimum(ua_safe + 0.50 * dp_safe, 3.5) - 1.60)
    g_conv = expit(
        ((rh_safe - 72.0) / 12.0)
        + 1.20 * np.minimum(dt1_drop, 2.5)
        + 0.80 * cool_safe
        + 1.20 * np.minimum(dtd_pos, 2.0)
        - 1.60
    ) * expit((p0_safe - 16.0) / 5.0)
    g_turb = np.maximum.reduce([g_cap, g_syn, g_conv])

    return {
        "i_wx": i_wx,
        "w_rad": w_rad,
        "g_rad": g_rad,
        "g_cap": g_cap,
        "g_syn": g_syn,
        "g_conv": g_conv,
        "g_turb": g_turb,
    }


def eval_w6_wx_state_scalar(
    *,
    station_id: str,
    station_wx_clim: Mapping[str, Mapping[str, Any]],
    xsc8_val: float,
    rem_val: float,
    lo_eff_val: float | None,
    rh_obs_val: float | None,
    shape_spread_val: float | None,
    dt_airmass_24h_val: float | None,
    ua_adv_val: float | None,
    dp_syn_dt_val: float | None,
    dt_1h_c_val: float | None,
    cool_c_val: float | None,
    dtd_dt_val: float | None,
    p0_mu_c_val: float,
    dtr_fc_val: float | None = None,
    dtr_weight: float = 0.0,
    kappa_wx: float = DEFAULT_KAPPA_WX,
) -> dict[str, float]:
    """Exact scalar counterpart of `eval_w6_wx_state_vec` (< 1e-14 floating-point parity)."""
    def _expit_s(x: float) -> float:
        xc = max(-20.0, min(20.0, float(x)))
        return 1.0 / (1.0 + math.exp(-xc))

    def _is_fin(v: float | None) -> bool:
        return v is not None and math.isfinite(float(v))

    bdeep = extract_bdeep_from_xsc8_scalar(xsc8_val, rem_val)
    w_dtr = max(0.0, min(1.0, float(dtr_weight)))
    c = station_wx_clim.get(str(station_id).strip().upper())
    if c is not None:
        med_bd, sd_bd = float(c["bdeep"][0]), max(float(c["bdeep"][1]), SD_FLOOR_BDEEP)
        med_lo, sd_lo = float(c["lo"][0]), max(float(c["lo"][1]), SD_FLOOR_LO)
        med_rh, sd_rh = float(c["rh"][0]), max(float(c["rh"][1]), SD_FLOOR_RH)
        med_u, sd_u = float(c["u_wx"][0]), max(float(c["u_wx"][1]), SD_FLOOR_UWX)
        med_sp, sd_sp = float(c["sp"][0]), max(float(c["sp"][1]), SD_FLOOR_SP)
        sd_dta = max(float(c["dtair_sd"]), SD_FLOOR_DTAIR)

        z_bd = max(-3.5, min(3.5, (bdeep - med_bd) / sd_bd))
        z_nl = max(-3.5, min(3.5, -(float(lo_eff_val) - med_lo) / sd_lo)) if _is_fin(lo_eff_val) else 0.0
        z_dr = max(-3.5, min(3.5, -(float(rh_obs_val) - med_rh) / sd_rh)) if _is_fin(rh_obs_val) else 0.0
        u_base = 0.50 * z_bd + 0.30 * z_nl + 0.20 * z_dr
        if w_dtr > 0.0 and "dtr" in c:
            med_dtr, sd_dtr = float(c["dtr"][0]), max(float(c["dtr"][1]), SD_FLOOR_DTR)
            z_dtr = max(-3.5, min(3.5, (float(dtr_fc_val) - med_dtr) / sd_dtr)) if _is_fin(dtr_fc_val) else 0.0
            u_v = w_dtr * z_dtr + (1.0 - w_dtr) * u_base
        elif w_dtr > 0.0:
            u_v = (1.0 - w_dtr) * u_base
        else:
            u_v = u_base
        i_wx = max(-3.5, min(3.5, (u_v - med_u) / sd_u))

        z_dta = max(0.0, min(4.0, abs(float(dt_airmass_24h_val)) / sd_dta)) if _is_fin(dt_airmass_24h_val) else 0.0
        z_sp = max(-2.0, min(4.0, (float(shape_spread_val) - med_sp) / sd_sp)) if _is_fin(shape_spread_val) else 0.0
    else:
        i_wx, z_dta, z_sp = 0.0, 0.0, 0.0

    w_rad = _expit_s(float(kappa_wx) * i_wx)
    lo_safe = max(0.0, min(1.0, float(lo_eff_val))) if _is_fin(lo_eff_val) else 0.25
    rh_safe = max(0.0, min(100.0, float(rh_obs_val))) if _is_fin(rh_obs_val) else 68.0
    ua_safe = abs(float(ua_adv_val)) if _is_fin(ua_adv_val) else 0.0
    dp_safe = abs(float(dp_syn_dt_val)) if _is_fin(dp_syn_dt_val) else 0.0
    dt1_drop = max(0.0, -float(dt_1h_c_val)) if _is_fin(dt_1h_c_val) else 0.0
    cool_safe = max(0.0, min(3.0, float(cool_c_val))) if _is_fin(cool_c_val) else 0.0
    dtd_pos = max(0.0, float(dtd_dt_val)) if _is_fin(dtd_dt_val) else 0.0
    p0_safe = float(p0_mu_c_val) if _is_fin(p0_mu_c_val) else 18.0

    g_rad = _expit_s(1.25 * i_wx)
    g_cap = _expit_s(-1.25 * i_wx) * _expit_s(((lo_safe - 0.35) / 0.22) + ((rh_safe - 74.0) / 14.0))
    g_syn = _expit_s(z_dta + 0.55 * max(0.0, z_sp) + 0.60 * min(ua_safe + 0.50 * dp_safe, 3.5) - 1.60)
    g_conv = _expit_s(
        ((rh_safe - 72.0) / 12.0)
        + 1.20 * min(dt1_drop, 2.5)
        + 0.80 * cool_safe
        + 1.20 * min(dtd_pos, 2.0)
        - 1.60
    ) * _expit_s((p0_safe - 16.0) / 5.0)
    g_turb = max(g_cap, g_syn, g_conv)

    return {
        "i_wx": float(i_wx),
        "w_rad": float(w_rad),
        "g_rad": float(g_rad),
        "g_cap": float(g_cap),
        "g_syn": float(g_syn),
        "g_conv": float(g_conv),
        "g_turb": float(g_turb),
    }


def compute_w6_expert_weights_and_state(
    artifact: Mapping[str, Any],
    raw_kw: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Compute exact normalized 4-expert weights and physical weather state for `infer()` & T8 ledger."""
    w6_cfg = artifact.get("stage_a_ortho_w6_weather") if isinstance(artifact, Mapping) else None
    if not isinstance(w6_cfg, Mapping) or w6_cfg.get("enabled") is not True:
        return None

    st_u = str(raw_kw.get("station_id") or "").strip().upper()
    ev_date = str(raw_kw.get("event_date") or "")
    ev_mode = str(raw_kw.get("evidence_mode") or "")
    p0_mu = raw_kw.get("p0_mu_c")
    if not st_u or not ev_date or ev_mode not in seb_p1.EVIDENCE_MODES or p0_mu is None or not math.isfinite(float(p0_mu)):
        return None

    bg_m_doc = (artifact.get("modes") or {}).get(ev_mode)
    wx_m_doc = (w6_cfg.get("modes") or {}).get(ev_mode)
    if not isinstance(bg_m_doc, Mapping) or not isinstance(wx_m_doc, Mapping):
        return None

    bg_map = bg_m_doc.get("physics_by_station_season") or {}
    wx_map = wx_m_doc.get("physics_by_station_wx") or {}
    p_warm = bg_map.get(f"{st_u}:warm")
    p_cool = bg_map.get(f"{st_u}:cool")
    p_rad = wx_map.get(f"{st_u}:rad")
    p_supp = wx_map.get(f"{st_u}:supp")
    if p_warm is None or p_cool is None or p_rad is None or p_supp is None:
        return None

    ss_cfg = artifact.get("stage_a_soft_season") or {}
    w_warm = soft_season.compute_soft_warm_weight(
        st_u,
        ev_date,
        float(p0_mu),
        ss_cfg.get("station_climatology_c") or {},
        decl_k=float(ss_cfg.get("decl_k", soft_season.DEFAULT_DECL_K)),
        therm_k=float(ss_cfg.get("therm_k", soft_season.DEFAULT_V36_3_THERM_K)),
    )

    tau_v = max(0.0, min(1.0, float(raw_kw.get("tau", 0.0))))
    rem_v = 1.0 - tau_v
    xua = list(raw_kw.get("x_scale_ua") or (0.0, 0.0))
    xsc8_v = float(xua[0]) if len(xua) >= 1 else 0.0
    lo_eff_v = resolve_lo_eff_from_infer_kwargs(raw_kw)

    use_dtr_fc = bool(w6_cfg.get("use_dtr_fc", False))
    dtr_w_eff = float(w6_cfg.get("dtr_weight", DEFAULT_DTR_WEIGHT)) if use_dtr_fc else 0.0
    wx_st = eval_w6_wx_state_scalar(
        station_id=st_u,
        station_wx_clim=w6_cfg.get("station_wx_climatology") or {},
        xsc8_val=xsc8_v,
        rem_val=rem_v,
        lo_eff_val=lo_eff_v,
        rh_obs_val=raw_kw.get("rh_obs_pct"),
        shape_spread_val=raw_kw.get("shape_spread_c"),
        dt_airmass_24h_val=raw_kw.get("dt_airmass_24h_c"),
        ua_adv_val=raw_kw.get("ua_adv_raw"),
        dp_syn_dt_val=raw_kw.get("dp_syn_dt"),
        dt_1h_c_val=raw_kw.get("dt_1h_c"),
        cool_c_val=raw_kw.get("cool_from_peak_c"),
        dtd_dt_val=raw_kw.get("dtd_dt"),
        p0_mu_c_val=float(p0_mu),
        dtr_fc_val=raw_kw.get("dtr_fc_c") if use_dtr_fc else None,
        dtr_weight=dtr_w_eff,
        kappa_wx=float(w6_cfg.get("kappa_wx", DEFAULT_KAPPA_WX)),
    )
    w_rad = wx_st["w_rad"]

    st4 = [float(x) for x in wx_m_doc["scale_tail_4p"]]
    eta_wx = st4[0] * wx_st["g_rad"] + st4[1] * wx_st["g_syn"]
    raw_ln_nu_wx = max(-2.0, min(3.0, st4[2] - st4[3] * wx_st["g_turb"]))
    nu_eff = 2.5 + math.exp(raw_ln_nu_wx)

    wx_share = max(0.0, min(1.0, float(w6_cfg.get("wx_share", DEFAULT_WX_SHARE))))
    bg_share = 1.0 - wx_share
    raw_weights = (
        bg_share * w_warm,
        bg_share * (1.0 - w_warm),
        wx_share * w_rad,
        wx_share * (1.0 - w_rad),
    )

    return {
        "station_id": st_u,
        "event_date": ev_date,
        "evidence_mode": ev_mode,
        "p0_mu_c": float(p0_mu),
        "bg_m_doc": bg_m_doc,
        "wx_m_doc": wx_m_doc,
        "p_warm": p_warm,
        "p_cool": p_cool,
        "p_rad": p_rad,
        "p_supp": p_supp,
        "w_warm": w_warm,
        "w_rad": w_rad,
        "wx_state": wx_st,
        "eta_wx": eta_wx,
        "raw_ln_nu_wx": raw_ln_nu_wx,
        "nu_eff": nu_eff,
        "raw_weights": raw_weights,
    }


def _build_forced_head_artifact_view(
    artifact: Mapping[str, Any],
    *,
    station_id: str,
    event_date: str,
    evidence_mode: str,
    head_vec: Sequence[float],
    s_cal_3: Sequence[float],
    adv_mix_3: Sequence[float],
    p2_kalman: Mapping[str, Any],
    eta_sig_wx: float,
    raw_ln_nu_wx: float,
) -> dict[str, Any]:
    """Zero-deepcopy shallow artifact view routing `infer()` to one specific expert head + dynamic `(eta_sig_wx, nu_wx)`."""
    modes = artifact["modes"]
    m_doc = modes[evidence_mode]
    st_u = str(station_id).strip().upper()
    hard_key = f"{st_u}:{'cool' if seb_p1.is_cool_season(event_date, st_u) else 'warm'}"

    vec_mod = list(head_vec)
    vec_mod[48] = max(-2.0, min(3.0, float(raw_ln_nu_wx)))

    new_phys = dict(m_doc["physics_by_station_season"])
    new_phys[hard_key] = vec_mod

    s_cal_mod = [float(s_cal_3[0]) + float(eta_sig_wx), float(s_cal_3[1]), float(s_cal_3[2])]

    new_m = dict(m_doc)
    new_m["physics_by_station_season"] = new_phys
    new_m["s_cal_oof_3"] = s_cal_mod
    new_m["adv_mixture_params"] = [float(x) for x in adv_mix_3]
    new_m["v34_0_p2_kalman_params"] = dict(p2_kalman)

    new_modes = dict(modes)
    new_modes[evidence_mode] = new_m

    new_art = dict(artifact)
    new_art["modes"] = new_modes
    new_art.pop("stage_a_soft_season", None)
    new_art.pop("stage_a_ortho_w6_weather", None)
    return new_art


def blend_receipts_multi_expert_probmix(
    head_receipts: Sequence[tuple[float, Mapping[str, Any]]],
    *,
    ordered_buckets: Sequence[str],
    bucket_intervals_c: Mapping[str, Any],
    p0_mu_c: float,
    artifact_sha256: str,
    w_warm_bg: float,
    w_rad_wx: float,
    i_wx: float,
    nu_eff: float,
) -> dict[str, Any]:
    """Exact N-expert probability mixture + Law of Total Variance + Axiom-5 SSOT expectation + T8 conservation."""
    w_sum_raw = sum(max(0.0, float(w)) for w, _ in head_receipts)
    items = [(max(0.0, float(w)) / w_sum_raw, r) for w, r in head_receipts if float(w) > 0.0]
    ord_b = list(ordered_buckets)
    k_cnt = len(ord_b)

    p1_m = np.zeros(k_cnt, dtype=np.float64)
    ps_m = np.zeros(k_cnt, dtype=np.float64)
    for w, r in items:
        p1_m += w * np.asarray(r["probabilities_vec"], dtype=np.float64)
        ps_m += w * np.asarray(r.get("canonical_pseb_vec") or r["probabilities_vec"], dtype=np.float64)

    p1_m = np.clip(p1_m, 0.0, 1.0)
    if float(p1_m.sum()) > 0.0:
        p1_m /= float(p1_m.sum())

    ps_m = np.clip(ps_m, 0.0, 1.0)
    if float(ps_m.sum()) > 0.0:
        ps_m /= float(ps_m.sum())

    mus = [float(r["mu_fut_c"]) for _, r in items]
    mu_m = sum(w * m for (w, _), m in zip(items, mus))

    def _ltv_sigma(key: str) -> float:
        var_within = sum(w * (float(r[key]) ** 2) for w, r in items)
        var_between = sum(w * ((m - mu_m) ** 2) for (w, _), m in zip(items, mus))
        return math.sqrt(max(1e-12, var_within + var_between))

    sig_raw_m = _ltv_sigma("sigma_fut_c")
    sig_eff_m = _ltv_sigma("sigma_fut_eff_c")
    sig_half_m = _ltv_sigma("sigma_fut_half_eff_c")

    t_imp_ssot = seb_p1.compute_discrete_bucket_expectation_c(
        ordered_buckets=ord_b,
        bucket_intervals_c=bucket_intervals_c,
        probabilities_vec=ps_m,
    )
    delta_total = float(t_imp_ssot - float(p0_mu_c))

    dom_r = max(items, key=lambda t: t[0])[1]
    out = dict(dom_r)
    out.pop("content_sha256", None)
    out["probabilities"] = {ord_b[i]: float(p1_m[i]) for i in range(k_cnt)}
    out["probabilities_vec"] = [float(v) for v in p1_m]
    out["canonical_pseb_bucket_probabilities"] = {ord_b[i]: float(ps_m[i]) for i in range(k_cnt)}
    out["canonical_pseb_vec"] = [float(v) for v in ps_m]
    out["raw_expected_tmax_c"] = float(t_imp_ssot)
    out["expected_tmax_eff_c"] = float(t_imp_ssot)
    out["implied_tmax_c"] = float(t_imp_ssot)
    out["delta_total_c"] = float(delta_total)
    out["mu_fut_c"] = round(mu_m, 10)
    out["mu_fut_eff_c"] = round(mu_m, 10)
    out["mixture_mu_lock_c"] = round(mu_m, 10)
    out["sigma_fut_c"] = round(sig_raw_m, 6)
    out["sigma_fut_eff_c"] = round(sig_eff_m, 10)
    out["sigma_fut_half_eff_c"] = round(sig_half_m, 10)
    out["nu"] = round(float(nu_eff), 4)

    b0 = int(out.get("b0_index", 0))
    if 0 <= b0 < len(ps_m):
        out["p_peak_locked"] = round(float(ps_m[b0]), 5)

    for k, nd in (
        ("continuous_censored_tmax_c", 5),
        ("sky_forcing_c", 5),
        ("rad_forcing_c", 5),
        ("wind_forcing_c", 5),
        ("wspd_anom_forcing_c", 5),
        ("upper_air_forcing_c", 5),
        ("shallow_inv_forcing_c", 5),
        ("entrain_forcing_c", 5),
        ("pressure_forcing_c", 5),
        ("rem_climb_c", 5),
        ("w_seb", 5),
        ("lam_lin", 5),
        ("rho_effective", 5),
    ):
        if all((k in r and r[k] is not None) for _, r in items):
            out[k] = round(sum(w * float(r[k]) for w, r in items), nd)

    out["artifact_content_sha256"] = str(artifact_sha256 or "")
    out["soft_season_w_warm"] = round(float(w_warm_bg), 5)
    out["w6_w_rad_wx"] = round(float(w_rad_wx), 5)
    out["w6_i_wx"] = round(float(i_wx), 5)
    out["soft_season_mode"] = W6_SCHEMA_V1
    return seb_p1._seal(out)


_INFER_PARAM_NAMES: frozenset[str] | None = None


def maybe_infer_w6_4expert_probmix(infer_fn: Any, raw_kw: Mapping[str, Any]) -> dict[str, Any] | None:
    """Native 4-Expert Orthogonal Weather-Regime + Background Exact ProbMix dispatcher."""
    global _INFER_PARAM_NAMES
    if _INFER_PARAM_NAMES is None:
        _INFER_PARAM_NAMES = frozenset(inspect.signature(infer_fn).parameters.keys())

    art = raw_kw.get("artifact")
    if not isinstance(art, Mapping):
        return None
    w6_info = compute_w6_expert_weights_and_state(art, raw_kw)
    if w6_info is None:
        return None

    st_u = w6_info["station_id"]
    ev_date = w6_info["event_date"]
    ev_mode = w6_info["evidence_mode"]
    bg_m_doc = w6_info["bg_m_doc"]
    wx_m_doc = w6_info["wx_m_doc"]
    w0, w1, w2, w3 = w6_info["raw_weights"]

    head_specs = (
        (
            w0,
            w6_info["p_warm"],
            bg_m_doc["s_cal_oof_3"],
            bg_m_doc["adv_mixture_params"],
            bg_m_doc["v34_0_p2_kalman_params"],
        ),
        (
            w1,
            w6_info["p_cool"],
            bg_m_doc["s_cal_oof_3"],
            bg_m_doc["adv_mixture_params"],
            bg_m_doc["v34_0_p2_kalman_params"],
        ),
        (
            w2,
            w6_info["p_rad"],
            wx_m_doc["s_cal_oof_3_wx"],
            wx_m_doc["adv_mixture_params_wx"],
            wx_m_doc["v34_0_p2_kalman_params_wx"],
        ),
        (
            w3,
            w6_info["p_supp"],
            wx_m_doc["s_cal_oof_3_wx"],
            wx_m_doc["adv_mixture_params_wx"],
            wx_m_doc["v34_0_p2_kalman_params_wx"],
        ),
    )

    base_kw = {k: raw_kw[k] for k in _INFER_PARAM_NAMES if k in raw_kw}
    head_receipts: list[tuple[float, Mapping[str, Any]]] = []
    for w_h, vec_h, scal_h, adv_h, p2k_h in head_specs:
        if w_h <= BOUNDARY_EPS:
            continue
        kw_h = dict(base_kw)
        kw_h["artifact"] = _build_forced_head_artifact_view(
            art,
            station_id=st_u,
            event_date=ev_date,
            evidence_mode=ev_mode,
            head_vec=vec_h,
            s_cal_3=scal_h,
            adv_mix_3=adv_h,
            p2_kalman=p2k_h,
            eta_sig_wx=w6_info["eta_wx"],
            raw_ln_nu_wx=w6_info["raw_ln_nu_wx"],
        )
        head_receipts.append((w_h, infer_fn(**kw_h)))

    return blend_receipts_multi_expert_probmix(
        head_receipts,
        ordered_buckets=list(base_kw["ordered_buckets"]),
        bucket_intervals_c=base_kw["bucket_intervals_c"],
        p0_mu_c=w6_info["p0_mu_c"],
        artifact_sha256=str(art.get("content_sha256") or ""),
        w_warm_bg=w6_info["w_warm"],
        w_rad_wx=w6_info["w_rad"],
        i_wx=w6_info["wx_state"]["i_wx"],
        nu_eff=w6_info["nu_eff"],
    )


@contextmanager
def w6_infer_hook(enabled: bool = True) -> Iterator[dict[str, int]]:
    """Backwards-compatible context manager (no-op overhead when native dispatch is active)."""
    stats = {"calls": 0, "w6_applied": 0, "passthrough": 0}
    if not enabled:
        yield stats
        return
    orig_infer = seb_p1.infer

    @functools.wraps(orig_infer)
    def _wrapped_infer(*args: Any, **kwargs: Any) -> dict[str, Any]:
        stats["calls"] += 1
        if not args:
            out = maybe_infer_w6_4expert_probmix(orig_infer, kwargs)
            if out is not None:
                stats["w6_applied"] += 1
                return out
        stats["passthrough"] += 1
        return orig_infer(*args, **kwargs)

    seb_p1.infer = _wrapped_infer  # type: ignore[assignment]
    try:
        yield stats
    finally:
        seb_p1.infer = orig_infer  # type: ignore[assignment]


def validate_w6_artifact_hygiene(art: Mapping[str, Any]) -> dict[str, Any]:
    """Validate both slow background heads and fast weather-regime heads across FULL_SAT & METAR_ONLY_NO_SAT."""
    seb_p1.validate_artifact(art, expected_sha256=str(art["content_sha256"]), strict_dual_mode_stage_a=True)
    sv_bg = ortho_ops.validate_v36_4_sign_hygiene(art, seb_p1_mod=seb_p1)
    if not sv_bg["ok"]:
        raise seb_p1.ContractError(f"seb_p1_w6_bg_sign_violation:{sv_bg}")

    w6_cfg = art.get("stage_a_ortho_w6_weather")
    if not isinstance(w6_cfg, Mapping) or w6_cfg.get("enabled") is not True:
        raise seb_p1.ContractError("seb_p1_w6_config_missing")
    if w6_cfg.get("use_dtr_fc") is True:
        dw_chk = float(w6_cfg.get("dtr_weight", DEFAULT_DTR_WEIGHT))
        if not (0.0 < dw_chk < 1.0):
            raise seb_p1.ContractError(f"seb_p1_w6_dtr_weight_invalid:{dw_chk}")
        clim_chk = w6_cfg.get("station_wx_climatology") or {}
        for st_k, c_doc in clim_chk.items():
            dtr_pair = c_doc.get("dtr") if isinstance(c_doc, Mapping) else None
            if not (isinstance(dtr_pair, Sequence) and len(dtr_pair) == 2 and float(dtr_pair[1]) >= SD_FLOOR_DTR - 1e-6):
                raise seb_p1.ContractError(f"seb_p1_w6_dtr_clim_invalid:{st_k}")

    wx_clone = copy.deepcopy(dict(art))
    wx_clone.pop("content_sha256", None)
    wx_clone.pop("stage_a_ortho_w6_weather", None)
    st4_audit: dict[str, list[float]] = {}
    for m_nm in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        wmd = (w6_cfg.get("modes") or {}).get(m_nm)
        if not isinstance(wmd, Mapping):
            raise seb_p1.ContractError(f"seb_p1_w6_mode_missing:{m_nm}")
        wx_map = wmd.get("physics_by_station_wx") or {}
        if len(wx_map) != 98:
            raise seb_p1.ContractError(f"seb_p1_w6_wx_count_invalid:{m_nm}:{len(wx_map)}")
        proj_map: dict[str, list[float]] = {}
        for sk, vec in wx_map.items():
            st, rg = str(sk).split(":", 1)
            if rg not in ("rad", "supp"):
                raise seb_p1.ContractError(f"seb_p1_w6_regime_key_invalid:{m_nm}:{sk}")
            mapped_sn = "cool" if rg == "supp" else "warm"
            proj_map[f"{st}:{mapped_sn}"] = [float(x) for x in vec]
        wx_clone["modes"][m_nm]["physics_fleet"] = [float(x) for x in wmd["physics_fleet_wx"]]
        wx_clone["modes"][m_nm]["physics_by_station_season"] = proj_map
        wx_clone["modes"][m_nm]["s_cal_oof_3"] = [float(x) for x in wmd["s_cal_oof_3_wx"]]
        wx_clone["modes"][m_nm]["adv_mixture_params"] = [float(x) for x in wmd["adv_mixture_params_wx"]]
        wx_clone["modes"][m_nm]["v34_0_p2_kalman_params"] = dict(wmd["v34_0_p2_kalman_params_wx"])

        st4 = [float(x) for x in wmd["scale_tail_4p"]]
        if len(st4) != 4:
            raise seb_p1.ContractError(f"seb_p1_w6_scale_tail_4p_dim:{m_nm}")
        if st4[0] > 1e-9 or st4[1] < -1e-9 or st4[3] < -1e-9:
            raise seb_p1.ContractError(f"seb_p1_w6_scale_tail_4p_sign_invalid:{m_nm}:{st4}")
        st4_audit[m_nm] = [round(x, 5) for x in st4]

    wx_sealed = seb_p1._seal(wx_clone)
    seb_p1.validate_artifact(wx_sealed, expected_sha256=str(wx_sealed["content_sha256"]), strict_dual_mode_stage_a=True)
    sv_wx = ortho_ops.validate_v36_4_sign_hygiene(wx_sealed, seb_p1_mod=seb_p1)
    if not sv_wx["ok"]:
        raise seb_p1.ContractError(f"seb_p1_w6_wx_sign_violation:{sv_wx}")

    return {
        "ok": True,
        "bg_sign_hygiene": "0/0/0",
        "wx_sign_hygiene": "0/0/0",
        "scale_tail_4p": st4_audit,
    }
