#!/usr/bin/env python3
"""Pure-Function Stage-A v37.0 Orthogonal Operators (ZERO Mutable Global / TLS State).

Strictly isolated in `/Users/xiong/weather_ssd/scratch/v37_0_inner_bleed_cleanup_arena/`.
Superset of production `bayes_basket_target/stage_a_v36_4_ortho_operators.py` (v36.8 F4) adding
strictly pure-function, backward-compatible v37.0 switches (all defaults produce exact 0.0 drift vs v36.8 F4):
  - `rescue_phi3_metar_only`: False (legacy zero [0,1,2,3,4]) vs True (zero [0,1,2,4], keep METAR-native phi[3])
  - `phi7_mode`: "legacy" | "retire" (phi[7]=0) | "subdeg_only" (phi[7]=0 when is_integer_metar; fail-closed ValueError if None)
  - `phi18_mode`:
      - "legacy"       : untouched v36.8 F4 phi[18]
      - "retire"       : zero phi[18] AFTER phi[10] cap_lock reads raw inv_u
      - "nobase"       : strip hardcoded 0.30 moist_trap floor via `m / (0.30 + 0.70 * m)` where `m = max(lo_unit, rh_wet)` (0 DOF)
      - "ortho_cap10"  : multiply phi[18] by `(1 - l_cap)` AFTER phi[10] computes `l_cap` (0 DOF, strictly orthogonal to cap_lock)
      - "nobase_ortho" : apply BOTH `nobase` AND `(1 - l_cap)` (0 DOF)
  - `phi13_mode`: "legacy" | "retire"
  - `coldpool_phi26_mode`: "legacy" | "obs_gate"
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np

ORTHO_V36_4_SCHEMA = "stage_a_v36_4_ortho_operators_v1"
ORTHO_V36_5_SCHEMA = "stage_a_v36_5_ortho_operators_v1"
ORTHO_V36_6_SCHEMA = "stage_a_v36_6_ortho_operators_v1"
ORTHO_V36_7_SCHEMA = "stage_a_v36_7_ortho_operators_v1"
ORTHO_V36_8_SCHEMA = "stage_a_v36_8_ortho_operators_v1"
ORTHO_V37_0_SCHEMA = "stage_a_v37_0_ortho_operators_v1"
ORTHO_V37_1_SCHEMA = "stage_a_v37_1_ortho_operators_v1"

SAT_ZERO_SLOTS: tuple[int, ...] = (0, 1, 2, 3, 4)
SAT_ZERO_SLOTS_RESCUE_PHI3: tuple[int, ...] = (0, 1, 2, 4)

VALID_CAP_LOCK_MODES: tuple[str, ...] = ("lid_lo_cold_noadv", "lid_deck_cold", "lid_deck_noadv")
TDEV_REQUIRED_CAP_LOCK_MODES: tuple[str, ...] = ("lid_lo_cold_noadv", "lid_deck_cold")
VALID_WARM_ADV_MODES: tuple[str, ...] = ("legacy", "retire", "obs_cap20", "obs_nocap")
VALID_SCALE_DEV_MODES: tuple[str, ...] = ("legacy", "cold_dev", "abs_dev", "abs_dev_sqrt_rem")
VALID_FOEHN_MODES: tuple[str, ...] = ("legacy", "retire", "obs_gate")
VALID_RAIN_MODES: tuple[str, ...] = ("legacy", "retire", "obs_gate")
VALID_WSPD_ANOM_MODES: tuple[str, ...] = ("legacy", "signed", "split")
VALID_DP_SYN_MODES: tuple[str, ...] = ("legacy", "signed")
VALID_DTD_RISE_MODES: tuple[str, ...] = ("legacy", "pos_act")
VALID_PHI7_MODES: tuple[str, ...] = ("legacy", "retire", "subdeg_only")
VALID_PHI18_MODES: tuple[str, ...] = ("legacy", "retire", "nobase", "ortho_cap10", "nobase_ortho")
VALID_PHI13_MODES: tuple[str, ...] = ("legacy", "retire")
VALID_COLDPOOL_MODES: tuple[str, ...] = ("legacy", "obs_gate")
VALID_CLR_CP_MODES: tuple[str, ...] = ("legacy", "full", "ov_only", "sun_now_ctl")
VALID_UPWIND_KT_MODES: tuple[str, ...] = ("legacy", "gsol_40km")
VALID_PEAK_BRAKE_MODES: tuple[str, ...] = ("legacy", "v9_slope", "v7_sun10_crest", "v7_sun10_crest_elev")
VALID_FAST4_NWP_MODES: tuple[str, ...] = ("legacy", "fut_med", "rem_med")
VALID_POST_PK_ADV_MODES: tuple[str, ...] = ("legacy", "tanh_1p5")
VALID_LO_STAGNANT_MODES: tuple[str, ...] = ("legacy", "wspd_3p2", "floor07_wspd_3p2")
ORTHO_V37_2_SCHEMA: str = "stage_a_v37_2_ortho_operators_v1"
ORTHO_V37_4_SCHEMA: str = "stage_a_v37_4_ortho_operators_v1"
ORTHO_V37_5_SCHEMA: str = "stage_a_v37_5_ortho_operators_v1"
ORTHO_V38_2_SCHEMA: str = "stage_a_v38_2_ortho_operators_v1"
POST_PK_ADV_TANH_SCALE: float = 1.50
LO_STAGNANT_WSPD_SCALE_MS: float = 3.20
LO_STAGNANT_OPTICAL_FLOOR: float = 0.70
PEAK_BRAKE_ELEV_SCALE_M: float = 1200.0
CLR_CP_TDEV_SCALE_C: float = 2.0

ACT_BASE: float = 0.15
ACT_SPAN: float = 0.85
ACT_TAU_RAMP: float = 0.18
REB_SW_SCALE: float = 0.20
REB_CLR_SCALE: float = 0.25
REB_SLOPE_SCALE: float = 0.25
REB_LO_DAMP: float = 0.65
DIP_COOL_COEF: float = 0.65
DIP_RAIN_COEF: float = 1.50
XSC6_REB_GAIN: float = 0.50
XSC7_REB_GAIN: float = 0.35
COLD_ADV_OBS_SCALE_C: float = 1.50
WARM_ADV_OBS_SCALE_C: float = 1.50
FOEHN_OBS_SCALE_C: float = 1.50
RAIN_OBS_SCALE_C: float = 1.50
COLDPOOL_TDEV_SCALE_C: float = 1.50
COLDPOOL_COOL_SCALE_C: float = 1.00
SCALE_COLD_DEV_C: float = 2.00
SCALE_ABS_DEV_C: float = 2.50
WSPD_ANOM_SCALE_MS: float = 5.00
DP_SYN_SCALE_HPA_H: float = 1.50
DTD_RISE_SCALE_C_H: float = 2.00
NEW_CHAN_CLIP: float = 1.50
ACT_EPS: float = 1e-4


def compute_act_orig_vec(tau_orig: np.ndarray) -> np.ndarray:
    tv0 = np.clip(np.asarray(tau_orig, dtype=np.float64), 0.0, 1.0)
    return (ACT_BASE + ACT_SPAN * np.clip(tv0 / ACT_TAU_RAMP, 0.0, 1.0)) * (1.0 - tv0)


def get_v36_4_ortho_cfg(artifact: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(artifact, Mapping):
        return None
    cfg = artifact.get("stage_a_ortho_v36_4")
    if not isinstance(cfg, Mapping) or not bool(cfg.get("enabled")):
        return None
    return dict(cfg)


def get_sat_zero_slots(cfg: Mapping[str, Any] | None) -> tuple[int, ...]:
    base_z = SAT_ZERO_SLOTS_RESCUE_PHI3 if (isinstance(cfg, Mapping) and bool(cfg.get("rescue_phi3_metar_only", False))) else SAT_ZERO_SLOTS
    if isinstance(cfg, Mapping) and str(cfg.get("fast4_nwp_mode", "legacy")) != "legacy":
        return tuple(s for s in base_z if s != 4)
    return base_z


def v36_4_reactivated_mean_bounds(cfg: Mapping[str, Any] | None) -> dict[int, tuple[float, float]]:
    if not isinstance(cfg, Mapping) or not bool(cfg.get("enabled")):
        return {}
    out: dict[int, tuple[float, float]] = {}
    if bool(cfg.get("rebound_enabled", True)):
        out[14] = (0.0, 6.0)
    if bool(cfg.get("cap_lock_enabled", False)):
        out[10] = (-6.0, 0.0)
    if bool(cfg.get("cold_adv_enabled", False)):
        out[21] = (-6.0, 0.0)
    w_mode = str(cfg.get("wspd_anom_mode", "legacy"))
    if w_mode == "signed":
        out[15] = (-6.0, 0.0)
    elif w_mode == "split":
        out[15] = (0.0, 6.0)
        out[17] = (-6.0, 0.0)
    if str(cfg.get("dp_syn_mode", "legacy")) == "signed":
        out[25] = (-6.0, 0.0)
    if str(cfg.get("dtd_rise_mode", "legacy")) == "pos_act":
        out[23] = (0.0, 6.0)
    if str(cfg.get("coldpool_phi26_mode", "legacy")) == "obs_gate":
        out[26] = (-6.0, 0.0)
    if str(cfg.get("clr_cp_mode", "legacy")) != "legacy":
        if w_mode == "split":
            raise ValueError("clr_cp_mode conflicts with wspd_anom_mode='split' on phi[17]")
        out[17] = (0.0, 6.0)
    if str(cfg.get("upwind_kt_mode", "legacy")) == "gsol_40km":
        if str(cfg.get("coldpool_phi26_mode", "legacy")) == "obs_gate":
            raise ValueError("upwind_kt_mode conflicts with coldpool_phi26_mode='obs_gate' on phi[26]")
        out[26] = (0.0, 6.0)
    if str(cfg.get("peak_brake_mode", "legacy")) != "legacy":
        if str(cfg.get("foehn_mode", "retire")) == "obs_gate":
            raise ValueError("peak_brake_mode conflicts with foehn_mode='obs_gate' on phi[6]")
        out[6] = (-6.0, 0.0)
    if str(cfg.get("fast4_nwp_mode", "legacy")) != "legacy":
        if str(cfg.get("rain_mode", "retire")) == "obs_gate":
            raise ValueError("fast4_nwp_mode conflicts with rain_mode='obs_gate' on phi[4]")
        out[4] = (0.0, 6.0)
    return out


def v36_7_reactivated_scale_bounds(cfg: Mapping[str, Any] | None) -> dict[int, tuple[float, float]]:
    if not isinstance(cfg, Mapping) or not bool(cfg.get("enabled")):
        return {}
    sm = str(cfg.get("scale_dev_mode", "legacy"))
    if sm in ("cold_dev", "abs_dev", "abs_dev_sqrt_rem"):
        return {5: (0.0, 2.0)}
    return {}


def _expit_np(x: np.ndarray) -> np.ndarray:
    xc = np.clip(np.asarray(x, dtype=np.float64), -20.0, 20.0)
    return 1.0 / (1.0 + np.exp(-xc))


def compute_peak_brake_phi6_vec(
    *,
    peak_brake_mode: str,
    tau_orig: np.ndarray,
    phi_in: np.ndarray,
    h_minus_tpk: np.ndarray | None,
    dt_1h_c: np.ndarray | None,
    cool_rmax_c: np.ndarray | None = None,
    solar_elev_deg: np.ndarray | None = None,
    dp_syn_dt: np.ndarray | None = None,
    elev_m: np.ndarray | None = None,
) -> np.ndarray:
    if peak_brake_mode not in VALID_PEAK_BRAKE_MODES:
        raise ValueError(f"Unknown peak_brake_mode: {peak_brake_mode!r}")
    n = len(tau_orig)
    if peak_brake_mode == "legacy" or h_minus_tpk is None:
        return np.zeros(n, dtype=np.float64)
    ht = np.asarray(h_minus_tpk, dtype=np.float64)
    ht_ok = np.isfinite(ht)
    g_post = np.where(ht_ok, _expit_np(ht / 0.8), 0.0)
    if peak_brake_mode == "v9_slope":
        if dt_1h_c is None:
            return np.zeros(n, dtype=np.float64)
        dt1 = np.asarray(dt_1h_c, dtype=np.float64)
        g_climb = np.where(np.isfinite(dt1), np.tanh(np.maximum(0.0, dt1) / 1.0), 0.0)
        act_c = np.clip(compute_act_orig_vec(tau_orig), 0.0, 1.0)
        act_ok = act_c > ACT_EPS
        lo_u = np.where(act_ok, np.clip(np.maximum(0.0, phi_in[:, 16]) / np.maximum(act_c, ACT_EPS), 0.0, 1.0), 0.5)
        return np.where(ht_ok, g_post * g_climb * np.clip(1.0 - lo_u, 0.0, 1.0), 0.0)
    if cool_rmax_c is None or solar_elev_deg is None:
        return np.zeros(n, dtype=np.float64)
    cl = np.asarray(cool_rmax_c, dtype=np.float64)
    se = np.asarray(solar_elev_deg, dtype=np.float64)
    ok = ht_ok & np.isfinite(cl) & np.isfinite(se)
    g_pin = np.where(ok, np.exp(-np.maximum(0.0, cl) / 0.5), 0.0)
    g_sun10 = np.where(ok, _expit_np((se - 10.0) / 3.0), 0.0)
    if dt_1h_c is None:
        g_rf = np.full(n, 0.5, dtype=np.float64)
    else:
        dt1 = np.asarray(dt_1h_c, dtype=np.float64)
        g_rf = np.where(np.isfinite(dt1), _expit_np(dt1 / 0.4), 0.5)
    if dp_syn_dt is None:
        g_dp = np.zeros(n, dtype=np.float64)
    else:
        dp = np.asarray(dp_syn_dt, dtype=np.float64)
        g_dp = np.where(np.isfinite(dp), np.clip((dp * 3.0) / 2.0, 0.0, 1.0), 0.0)
    base_v7 = np.where(ok, g_post * g_pin * g_sun10 * g_rf * (1.0 - g_dp), 0.0)
    if peak_brake_mode == "v7_sun10_crest_elev":
        if elev_m is None:
            return np.zeros(n, dtype=np.float64)
        ev = np.asarray(elev_m, dtype=np.float64)
        ev_ok = np.isfinite(ev)
        z_e = np.maximum(0.0, np.where(ev_ok, ev, 0.0)) / PEAK_BRAKE_ELEV_SCALE_M
        return base_v7 * np.where(ev_ok, np.exp(-(z_e * z_e)), 0.0)
    return base_v7


def apply_v36_4_ortho_vec(
    phi_in: np.ndarray,
    xsc_in: np.ndarray,
    *,
    tau_orig: np.ndarray,
    rem: np.ndarray,
    metar_only: bool = False,
    rebound_enabled: bool = True,
    cap_lock_enabled: bool = False,
    cap_lock_mode: str = "lid_lo_cold_noadv",
    tdev: np.ndarray | None = None,
    cold_adv_enabled: bool = False,
    ua_adv_raw: np.ndarray | None = None,
    warm_adv_mode: str = "legacy",
    scale_dev_mode: str = "legacy",
    foehn_mode: str = "legacy",
    rain_mode: str = "legacy",
    wspd_anom_mode: str = "legacy",
    wspd_anom_ms: np.ndarray | None = None,
    dp_syn_mode: str = "legacy",
    dp_syn_dt: np.ndarray | None = None,
    dtd_rise_mode: str = "legacy",
    dtd_dt: np.ndarray | None = None,
    rescue_phi3_metar_only: bool = False,
    phi7_mode: str = "legacy",
    is_int: np.ndarray | None = None,
    phi18_mode: str = "legacy",
    rh_obs_pct: np.ndarray | None = None,
    phi13_mode: str = "legacy",
    coldpool_phi26_mode: str = "legacy",
    phi26_raw: np.ndarray | None = None,
    clr_cp_mode: str = "legacy",
    lo_6h: np.ndarray | None = None,
    upwind_kt_mode: str = "legacy",
    upwind_kt_40km_gsol: np.ndarray | None = None,
    peak_brake_mode: str = "legacy",
    h_minus_tpk: np.ndarray | None = None,
    dt_1h_c: np.ndarray | None = None,
    cool_rmax_c: np.ndarray | None = None,
    solar_elev_deg: np.ndarray | None = None,
    elev_m: np.ndarray | None = None,
    fast4_nwp_mode: str = "legacy",
    fast4_nwp_phi: np.ndarray | None = None,
    post_pk_adv_mode: str = "legacy",
    lo_stagnant_mode: str = "legacy",
    wspd_obs_ms: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    if warm_adv_mode not in VALID_WARM_ADV_MODES:
        raise ValueError(f"Unknown warm_adv_mode: {warm_adv_mode!r}")
    if scale_dev_mode not in VALID_SCALE_DEV_MODES:
        raise ValueError(f"Unknown scale_dev_mode: {scale_dev_mode!r}")
    if foehn_mode not in VALID_FOEHN_MODES:
        raise ValueError(f"Unknown foehn_mode: {foehn_mode!r}")
    if rain_mode not in VALID_RAIN_MODES:
        raise ValueError(f"Unknown rain_mode: {rain_mode!r}")
    if wspd_anom_mode not in VALID_WSPD_ANOM_MODES:
        raise ValueError(f"Unknown wspd_anom_mode: {wspd_anom_mode!r}")
    if dp_syn_mode not in VALID_DP_SYN_MODES:
        raise ValueError(f"Unknown dp_syn_mode: {dp_syn_mode!r}")
    if dtd_rise_mode not in VALID_DTD_RISE_MODES:
        raise ValueError(f"Unknown dtd_rise_mode: {dtd_rise_mode!r}")
    if phi7_mode not in VALID_PHI7_MODES:
        raise ValueError(f"Unknown phi7_mode: {phi7_mode!r}")
    if phi18_mode not in VALID_PHI18_MODES:
        raise ValueError(f"Unknown phi18_mode: {phi18_mode!r}")
    if phi13_mode not in VALID_PHI13_MODES:
        raise ValueError(f"Unknown phi13_mode: {phi13_mode!r}")
    if coldpool_phi26_mode not in VALID_COLDPOOL_MODES:
        raise ValueError(f"Unknown coldpool_phi26_mode: {coldpool_phi26_mode!r}")
    if clr_cp_mode not in VALID_CLR_CP_MODES:
        raise ValueError(f"Unknown clr_cp_mode: {clr_cp_mode!r}")
    if upwind_kt_mode not in VALID_UPWIND_KT_MODES:
        raise ValueError(f"Unknown upwind_kt_mode: {upwind_kt_mode!r}")
    if clr_cp_mode != "legacy" and wspd_anom_mode == "split":
        raise ValueError("clr_cp_mode conflicts with wspd_anom_mode='split' on phi[17]")
    if upwind_kt_mode != "legacy" and coldpool_phi26_mode == "obs_gate":
        raise ValueError("upwind_kt_mode conflicts with coldpool_phi26_mode='obs_gate' on phi[26]")

    phi = np.asarray(phi_in, dtype=np.float64).copy()
    xsc = np.asarray(xsc_in, dtype=np.float64).copy()
    rem_c = np.clip(np.asarray(rem, dtype=np.float64), 0.0, 1.0)
    act_c = np.clip(compute_act_orig_vec(tau_orig), 0.0, 1.0)

    sat_zeros = SAT_ZERO_SLOTS_RESCUE_PHI3 if rescue_phi3_metar_only else SAT_ZERO_SLOTS
    if metar_only:
        for sj in sat_zeros:
            phi[:, sj] = 0.0

    act_ok = act_c > ACT_EPS
    lo_unit = np.where(act_ok, np.clip(np.maximum(0.0, phi[:, 16]) / np.maximum(act_c, ACT_EPS), 0.0, 1.0), 0.5)
    rain_pos = np.zeros_like(act_c) if metar_only else np.maximum(0.0, phi[:, 4])
    rain_unit = np.where(act_ok, rain_pos / np.maximum(act_c, ACT_EPS), 0.0)
    cool_day = np.maximum(0.0, phi[:, 12])

    sw_pos = np.zeros_like(act_c) if metar_only else np.maximum(0.0, phi[:, 0])
    clr_pos = np.maximum(0.0, phi[:, 11])
    slp_pos = np.maximum(0.0, phi[:, 7])
    reb_drive = (sw_pos / REB_SW_SCALE) + (clr_pos / REB_CLR_SCALE) + (slp_pos / REB_SLOPE_SCALE)
    g_reb = (reb_drive / (1.0 + reb_drive)) * (1.0 - REB_LO_DAMP * lo_unit)

    if rebound_enabled:
        g_persist = 1.0 - g_reb
        phi[:, 12] = cool_day * g_persist
        phi[:, 4] = 0.0 if metar_only else (rain_pos * g_persist)
        phi[:, 14] = np.tanh(DIP_COOL_COEF * cool_day + DIP_RAIN_COEF * rain_unit) * g_reb * act_c
        xsc[:, 6] = xsc[:, 6] * (1.0 + XSC6_REB_GAIN * g_reb)
        xsc[:, 7] = xsc[:, 7] * (1.0 + XSC7_REB_GAIN * g_reb)

    # A2: phi[7] cleanup applied AFTER g_reb (strictly orthogonal single-knife test of phi[7] mean slot!)
    if phi7_mode == "retire":
        phi[:, 7] = 0.0
    elif phi7_mode == "subdeg_only":
        if is_int is None:
            raise ValueError("phi7_mode='subdeg_only' requires explicit bool array is_int (fail closed)")
        int_m = np.asarray(is_int, dtype=bool)
        phi[:, 7] = np.where(int_m, 0.0, phi[:, 7])

    if rain_mode == "retire":
        phi[:, 4] = 0.0
    elif rain_mode == "obs_gate":
        if tdev is None:
            raise ValueError("rain_mode='obs_gate' requires finite tdev")
        td_r = np.asarray(tdev, dtype=np.float64)
        phi[:, 4] = 0.0 if metar_only else (np.maximum(0.0, phi[:, 4]) * np.clip(-td_r / RAIN_OBS_SCALE_C, 0.0, 1.0))

    if foehn_mode == "retire":
        phi[:, 6] = 0.0
    elif foehn_mode == "obs_gate":
        if tdev is None:
            raise ValueError("foehn_mode='obs_gate' requires finite tdev")
        td_f = np.asarray(tdev, dtype=np.float64)
        phi[:, 6] = np.maximum(0.0, phi[:, 6]) * np.clip(td_f / FOEHN_OBS_SCALE_C, 0.0, 1.0)

    l_cap = np.zeros_like(act_c)
    if cap_lock_enabled:
        phi, xsc, l_cap = _apply_cap_lock_vec(
            phi, xsc, rem_c=rem_c, act_c=act_c, act_ok=act_ok,
            lo_unit=lo_unit, g_reb=g_reb, metar_only=metar_only,
            cap_lock_mode=cap_lock_mode, tdev=tdev,
        )

    # A3 / A6: Surgical phi[18] decoupling applied AFTER phi[10] cap_lock reads raw inv_u!
    if phi18_mode == "retire":
        phi[:, 18] = 0.0
    elif phi18_mode in ("nobase", "ortho_cap10", "nobase_ortho"):
        p18_eff = np.maximum(0.0, phi[:, 18])
        if phi18_mode in ("nobase", "nobase_ortho"):
            # Strip hardcoded 0.30 pre-day floor from moist_trap = 0.30 + 0.70 * m -> pure m = max(lo_unit, rh_wet)
            lo_clean = np.where(act_ok, lo_unit, 0.0)
            if rh_obs_pct is None:
                rh_wet = np.zeros_like(act_c)
            else:
                rh_a = np.asarray(rh_obs_pct, dtype=np.float64)
                rh_wet = np.where(np.isfinite(rh_a), np.clip((rh_a - 60.0) / 40.0, 0.0, 1.0), 0.0)
            m_obs = np.clip(np.maximum(lo_clean, rh_wet), 0.0, 1.0)
            p18_eff = p18_eff * (m_obs / (0.30 + 0.70 * m_obs))
        if phi18_mode in ("ortho_cap10", "nobase_ortho"):
            # Strictly orthogonal to phi[10] cap_lock: cold basin low-cloud cap -> phi[10], residual dry/clear inversion -> phi[18]
            p18_eff = p18_eff * np.clip(1.0 - l_cap, 0.0, 1.0)
        phi[:, 18] = p18_eff

    if phi13_mode == "retire":
        phi[:, 13] = 0.0

    if warm_adv_mode == "retire":
        phi[:, 20] = 0.0
    elif warm_adv_mode in ("obs_cap20", "obs_nocap"):
        if tdev is None:
            raise ValueError(f"warm_adv_mode={warm_adv_mode!r} requires finite tdev")
        td_a = np.asarray(tdev, dtype=np.float64)
        g_warm_obs = np.clip(td_a / WARM_ADV_OBS_SCALE_C, 0.0, 1.0)
        if warm_adv_mode == "obs_cap20":
            phi[:, 20] = np.maximum(0.0, phi[:, 20]) * g_warm_obs
        else:
            if ua_adv_raw is None:
                phi[:, 20] = 0.0
            else:
                ua_a = np.asarray(ua_adv_raw, dtype=np.float64)
                phi[:, 20] = np.maximum(0.0, ua_a) * g_warm_obs * act_c

    if cold_adv_enabled:
        if tdev is None:
            raise ValueError("cold_adv_enabled=True requires finite tdev/t_dev_eff")
        td_a = np.asarray(tdev, dtype=np.float64)
        if ua_adv_raw is None:
            phi[:, 21] = 0.0
        else:
            ua_a = np.asarray(ua_adv_raw, dtype=np.float64)
            cold_mag = np.maximum(0.0, -ua_a)
            g_cold_obs = np.clip(-td_a / COLD_ADV_OBS_SCALE_C, 0.0, 1.0)
            phi[:, 21] = cold_mag * g_cold_obs * act_c

    if scale_dev_mode != "legacy":
        if tdev is None:
            raise ValueError(f"scale_dev_mode={scale_dev_mode!r} requires finite tdev")
        td_s = np.asarray(tdev, dtype=np.float64)
        if scale_dev_mode == "cold_dev":
            xsc[:, 5] = np.tanh(np.maximum(0.0, -td_s) / SCALE_COLD_DEV_C) * rem_c
        elif scale_dev_mode == "abs_dev":
            xsc[:, 5] = np.tanh(np.abs(td_s) / SCALE_ABS_DEV_C) * rem_c
        elif scale_dev_mode == "abs_dev_sqrt_rem":
            xsc[:, 5] = np.tanh(np.abs(td_s) / SCALE_ABS_DEV_C) * np.sqrt(rem_c)

    if wspd_anom_mode != "legacy":
        if wspd_anom_ms is None:
            phi[:, 15] = 0.0
            if wspd_anom_mode == "split":
                phi[:, 17] = 0.0
        else:
            wa = np.asarray(wspd_anom_ms, dtype=np.float64)
            wa_ok = np.where(np.isfinite(wa), wa, 0.0)
            if wspd_anom_mode == "signed":
                phi[:, 15] = np.clip(wa_ok / WSPD_ANOM_SCALE_MS, -NEW_CHAN_CLIP, NEW_CHAN_CLIP) * rem_c
            else:
                phi[:, 15] = np.clip(np.maximum(0.0, -wa_ok) / WSPD_ANOM_SCALE_MS, 0.0, NEW_CHAN_CLIP) * rem_c
                phi[:, 17] = np.clip(np.maximum(0.0, wa_ok) / WSPD_ANOM_SCALE_MS, 0.0, NEW_CHAN_CLIP) * rem_c

    if dp_syn_mode == "signed":
        if dp_syn_dt is None:
            phi[:, 25] = 0.0
        else:
            dp = np.asarray(dp_syn_dt, dtype=np.float64)
            dp_ok = np.where(np.isfinite(dp), dp, 0.0)
            phi[:, 25] = np.clip(dp_ok / DP_SYN_SCALE_HPA_H, -NEW_CHAN_CLIP, NEW_CHAN_CLIP) * rem_c

    if dtd_rise_mode == "pos_act":
        if dtd_dt is None:
            phi[:, 23] = 0.0
        else:
            dt = np.asarray(dtd_dt, dtype=np.float64)
            dt_ok = np.where(np.isfinite(dt), dt, 0.0)
            phi[:, 23] = np.clip(np.maximum(0.0, dt_ok) / DTD_RISE_SCALE_C_H, 0.0, NEW_CHAN_CLIP) * act_c

    if coldpool_phi26_mode == "obs_gate":
        if tdev is None or phi26_raw is None:
            phi[:, 26] = 0.0
        else:
            td_cp = np.asarray(tdev, dtype=np.float64)
            p26_a = np.asarray(phi26_raw, dtype=np.float64)
            p26_ok = np.where(np.isfinite(p26_a), np.maximum(0.0, p26_a), 0.0)
            g_obs_cold = np.clip(
                np.maximum(-td_cp / COLDPOOL_TDEV_SCALE_C, cool_day / COLDPOOL_COOL_SCALE_C),
                0.0,
                1.0,
            )
            phi[:, 26] = p26_ok * g_obs_cold

    if clr_cp_mode != "legacy":
        if tdev is None:
            raise ValueError(f"clr_cp_mode={clr_cp_mode!r} requires finite tdev")
        lo_unit_cp = np.where(act_ok, lo_unit, 1.0)
        g_sun_cp = np.where(act_ok, np.clip(1.0 - lo_unit_cp, 0.0, 1.0), 0.0)
        td_cp_v = np.asarray(tdev, dtype=np.float64)
        g_cold_cp = np.where(np.isfinite(td_cp_v), np.tanh(np.maximum(0.0, -td_cp_v) / CLR_CP_TDEV_SCALE_C), 0.0)
        if clr_cp_mode == "sun_now_ctl":
            phi[:, 17] = g_sun_cp * g_cold_cp * rem_c
        elif lo_6h is None:
            phi[:, 17] = 0.0
        else:
            lo6_a = np.asarray(lo_6h, dtype=np.float64)
            ov_clr = np.where(np.isfinite(lo6_a), np.clip(1.0 - lo6_a, 0.0, 1.0), 0.0)
            phi[:, 17] = (ov_clr * g_sun_cp * g_cold_cp * rem_c) if clr_cp_mode == "full" else (ov_clr * g_cold_cp * rem_c)

    if upwind_kt_mode == "gsol_40km":
        if upwind_kt_40km_gsol is None:
            phi[:, 26] = 0.0
        else:
            uk_a = np.asarray(upwind_kt_40km_gsol, dtype=np.float64)
            phi[:, 26] = np.where(np.isfinite(uk_a), uk_a, 0.0)

    if peak_brake_mode not in VALID_PEAK_BRAKE_MODES:
        raise ValueError(f"Unknown peak_brake_mode: {peak_brake_mode!r}")
    if fast4_nwp_mode not in VALID_FAST4_NWP_MODES:
        raise ValueError(f"Unknown fast4_nwp_mode: {fast4_nwp_mode!r}")
    if post_pk_adv_mode not in VALID_POST_PK_ADV_MODES:
        raise ValueError(f"Unknown post_pk_adv_mode: {post_pk_adv_mode!r}")
    if lo_stagnant_mode not in VALID_LO_STAGNANT_MODES:
        raise ValueError(f"Unknown lo_stagnant_mode: {lo_stagnant_mode!r}")
    if peak_brake_mode != "legacy":
        phi[:, 6] = compute_peak_brake_phi6_vec(
            peak_brake_mode=peak_brake_mode,
            tau_orig=np.asarray(tau_orig, dtype=np.float64),
            phi_in=np.asarray(phi_in, dtype=np.float64),
            h_minus_tpk=h_minus_tpk,
            dt_1h_c=dt_1h_c,
            cool_rmax_c=cool_rmax_c,
            solar_elev_deg=solar_elev_deg,
            dp_syn_dt=dp_syn_dt,
            elev_m=elev_m,
        )
    if fast4_nwp_mode != "legacy":
        if fast4_nwp_phi is None:
            phi[:, 4] = 0.0
        else:
            f4_a = np.asarray(fast4_nwp_phi, dtype=np.float64)
            phi[:, 4] = np.where(np.isfinite(f4_a), np.clip(f4_a, -1.0, 1.0), 0.0)
    if post_pk_adv_mode == "tanh_1p5":
        phi[:, 27] = POST_PK_ADV_TANH_SCALE * np.tanh(
            np.maximum(0.0, phi[:, 27]) / POST_PK_ADV_TANH_SCALE
        )
    # Applied strictly AFTER all sister operators (`g_reb`, `cap_lock`, `phi[18] nobase`, `clr_cp`, `peak_brake`)
    # read raw `lo_unit`, keeping every sister channel 100% invariant.
    if lo_stagnant_mode in ("wspd_3p2", "floor07_wspd_3p2"):
        if wspd_obs_ms is not None:
            ws_a = np.asarray(wspd_obs_ms, dtype=np.float64)
            w_ok = np.where(np.isfinite(ws_a), np.maximum(0.0, ws_a), LO_STAGNANT_WSPD_SCALE_MS)
            if lo_stagnant_mode == "floor07_wspd_3p2":
                fl_opt = LO_STAGNANT_OPTICAL_FLOOR
                phi[:, 16] = phi[:, 16] * (fl_opt + 2.0 * (1.0 - fl_opt) / (1.0 + (w_ok / LO_STAGNANT_WSPD_SCALE_MS) ** 2))
            else:
                phi[:, 16] = phi[:, 16] * (2.0 / (1.0 + (w_ok / LO_STAGNANT_WSPD_SCALE_MS) ** 2))

    return phi, xsc


def _apply_cap_lock_vec(
    phi: np.ndarray,
    xsc: np.ndarray,
    *,
    rem_c: np.ndarray,
    act_c: np.ndarray,
    act_ok: np.ndarray,
    lo_unit: np.ndarray,
    g_reb: np.ndarray,
    metar_only: bool,
    cap_lock_mode: str,
    tdev: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if cap_lock_mode not in VALID_CAP_LOCK_MODES:
        raise ValueError(f"Unknown cap_lock_mode: {cap_lock_mode!r}")
    if cap_lock_mode in TDEV_REQUIRED_CAP_LOCK_MODES and tdev is None:
        raise ValueError(f"cap_lock_mode={cap_lock_mode!r} requires finite tdev/t_dev_eff")

    denom_a = np.maximum(act_c, 0.10)
    lo_cap = np.where(act_ok, lo_unit, 0.0)
    inv_u = np.where(act_ok, np.maximum(0.0, phi[:, 18]) / denom_a, 0.0)
    sh_blh = np.where(rem_c > ACT_EPS, np.maximum(0.0, xsc[:, 8]) / np.maximum(rem_c, 0.10), 0.0)
    sw_pos = np.zeros_like(act_c) if metar_only else np.maximum(0.0, phi[:, 0])
    g_unbroken = (1.0 - g_reb) / (1.0 + 4.0 * sw_pos)
    g_not_dry = 1.0 / (1.0 + 3.0 * np.maximum(0.0, phi[:, 9]))
    g_lid = np.tanh(1.25 * inv_u + 0.85 * sh_blh)

    if cap_lock_mode == "lid_lo_cold_noadv":
        td_a = np.asarray(tdev, dtype=np.float64)
        cold_pool = np.tanh(np.maximum(0.0, -td_a) / 0.80)
        l_cap = g_lid * lo_cap * cold_pool * g_not_dry * g_unbroken
    else:
        vis_u = np.zeros_like(act_c) if metar_only else np.where(act_ok, np.maximum(0.0, phi[:, 3]) / denom_a, 0.0)
        sw_neg = np.zeros_like(act_c) if metar_only else np.maximum(0.0, -phi[:, 0])
        g_deck = np.tanh(1.10 * lo_cap + 1.40 * vis_u + 0.80 * sw_neg)
        if cap_lock_mode == "lid_deck_cold":
            td_a = np.asarray(tdev, dtype=np.float64)
            cold_pool = np.tanh(np.maximum(0.0, -td_a) / 0.80)
            l_cap = g_lid * g_deck * cold_pool * g_unbroken
        else:
            l_cap = g_lid * g_deck * g_not_dry * g_unbroken

    phi[:, 10] = l_cap * act_c
    return phi, xsc, np.clip(l_cap, 0.0, 1.0)


def compute_homologous_h_minus_tpk_scalar(
    *,
    local_hour: float | None = None,
    peak_hour_local: float | None = None,
    hours_to_peak: float | None = None,
    post_pk_adv_true: float | None = None,
    post_pk_adv: float | None = None,
) -> float | None:
    """Training-homologous nocturnal-warm-advection damped ``h_minus_tpk`` for ``phi[6]`` crest brake.

    Matches the 2-year corpus ``phi28_post_pk_p3d_unit`` -> ``0.75 + 0.6 * logit(p28_unit)`` construction:
      - When ``post_pk_adv_true == 0`` (pure solar peak), equals ``local_hour - peak_hour_local`` (or ``-hours_to_peak``).
      - When nocturnal warm advection arrives after afternoon solar crest (``post_pk_adv_true > 0``),
        ``exp(-post_pk_adv_true / 0.5)`` smoothly damps ``g_post -> 0`` so ``phi[6]`` never falsely brakes a warm front.
      - Backward-compatible passthrough (``-hours_to_peak``) when legacy unit tests omit both ``peak_hour_local``
        and ``post_pk_adv_true`` / ``post_pk_adv``.
    """
    has_24h_clock = (
        local_hour is not None
        and peak_hour_local is not None
        and math.isfinite(float(local_hour))
        and math.isfinite(float(peak_hour_local))
    )
    if has_24h_clock:
        raw_ht = float(local_hour) - float(peak_hour_local)  # type: ignore[arg-type]
    elif hours_to_peak is not None and math.isfinite(float(hours_to_peak)):
        raw_ht = -float(hours_to_peak)
    else:
        return None

    has_adv_arg = (
        (post_pk_adv_true is not None and math.isfinite(float(post_pk_adv_true)))
        or (post_pk_adv is not None and math.isfinite(float(post_pk_adv)))
    )
    if not has_24h_clock and not has_adv_arg:
        return raw_ht

    adv_raw = (
        float(post_pk_adv_true)
        if (post_pk_adv_true is not None and math.isfinite(float(post_pk_adv_true)))
        else (float(post_pk_adv) if (post_pk_adv is not None and math.isfinite(float(post_pk_adv))) else 0.0)
    )
    adv_pos = max(0.0, adv_raw)
    u = max(-20.0, min(20.0, (raw_ht - 0.75) / 0.6))
    p28_unit = (1.0 / (1.0 + math.exp(-u))) * math.exp(-adv_pos / 0.5)
    p28_c = max(1e-8, min(1.0 - 1e-8, p28_unit))
    return 0.75 + 0.6 * math.log(p28_c / (1.0 - p28_c))


def apply_v36_4_ortho_scalar(
    phi_1d: np.ndarray,
    xsc_1d: np.ndarray,
    *,
    tau_orig: float,
    rem: float,
    metar_only: bool,
    cfg: Mapping[str, Any],
    t_dev_eff: float | None = None,
    ua_adv_raw: float | None = None,
    wspd_anom_ms: float | None = None,
    dp_syn_dt: float | None = None,
    dtd_dt: float | None = None,
    is_integer_metar: bool | None = None,
    rh_obs_pct: float | None = None,
    phi26_raw: float | None = None,
    lo_6h: float | None = None,
    upwind_kt_40km_gsol: float | None = None,
    hours_to_peak: float | None = None,
    dt_1h_c: float | None = None,
    cool_rmax_c: float | None = None,
    solar_elev_deg: float | None = None,
    elev_m: float | None = None,
    fast4_nwp_phi: float | None = None,
    wspd_obs_ms: float | None = None,
    local_hour: float | None = None,
    peak_hour_local: float | None = None,
    post_pk_adv_true: float | None = None,
    post_pk_adv: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    phi7_mode = str(cfg.get("phi7_mode", "legacy"))
    if phi7_mode == "subdeg_only" and is_integer_metar is None:
        raise ValueError("apply_v36_4_ortho_scalar: phi7_mode='subdeg_only' requires explicit bool is_integer_metar (fail closed)")

    tdev_arr = (
        np.array([float(t_dev_eff)], dtype=np.float64)
        if (t_dev_eff is not None and math.isfinite(float(t_dev_eff)))
        else None
    )
    if ua_adv_raw is not None:
        u_f = float(ua_adv_raw)
        if not math.isfinite(u_f):
            raise ValueError("apply_v36_4_ortho_scalar received non-finite ua_adv_raw")
        ua_arr: np.ndarray | None = np.array([u_f], dtype=np.float64)
    else:
        ua_arr = None

    wa_arr = np.array([float(wspd_anom_ms)], dtype=np.float64) if wspd_anom_ms is not None else None
    dp_arr = np.array([float(dp_syn_dt)], dtype=np.float64) if dp_syn_dt is not None else None
    dt_arr = np.array([float(dtd_dt)], dtype=np.float64) if dtd_dt is not None else None
    is_int_arr = np.array([bool(is_integer_metar)], dtype=bool) if is_integer_metar is not None else None
    rh_arr = np.array([float(rh_obs_pct)], dtype=np.float64) if (rh_obs_pct is not None and math.isfinite(float(rh_obs_pct))) else None
    p26_arr = np.array([float(phi26_raw)], dtype=np.float64) if (phi26_raw is not None and math.isfinite(float(phi26_raw))) else None
    lo6_arr = np.array([float(lo_6h)], dtype=np.float64) if (lo_6h is not None and math.isfinite(float(lo_6h))) else None
    uk_arr = np.array([float(upwind_kt_40km_gsol)], dtype=np.float64) if (upwind_kt_40km_gsol is not None and math.isfinite(float(upwind_kt_40km_gsol))) else None
    htpk_eff = compute_homologous_h_minus_tpk_scalar(
        local_hour=local_hour,
        peak_hour_local=peak_hour_local,
        hours_to_peak=hours_to_peak,
        post_pk_adv_true=post_pk_adv_true,
        post_pk_adv=post_pk_adv,
    )

    p2, x2 = apply_v36_4_ortho_vec(
        np.asarray(phi_1d, dtype=np.float64)[None, :],
        np.asarray(xsc_1d, dtype=np.float64)[None, :],
        tau_orig=np.array([float(tau_orig)], dtype=np.float64),
        rem=np.array([float(rem)], dtype=np.float64),
        metar_only=bool(metar_only),
        rebound_enabled=bool(cfg.get("rebound_enabled", True)),
        cap_lock_enabled=bool(cfg.get("cap_lock_enabled", False)),
        cap_lock_mode=str(cfg.get("cap_lock_mode", "lid_lo_cold_noadv")),
        tdev=tdev_arr,
        cold_adv_enabled=bool(cfg.get("cold_adv_enabled", False)),
        ua_adv_raw=ua_arr,
        warm_adv_mode=str(cfg.get("warm_adv_mode", "legacy")),
        scale_dev_mode=str(cfg.get("scale_dev_mode", "legacy")),
        foehn_mode=str(cfg.get("foehn_mode", "legacy")),
        rain_mode=str(cfg.get("rain_mode", "legacy")),
        wspd_anom_mode=str(cfg.get("wspd_anom_mode", "legacy")),
        wspd_anom_ms=wa_arr,
        dp_syn_mode=str(cfg.get("dp_syn_mode", "legacy")),
        dp_syn_dt=dp_arr,
        dtd_rise_mode=str(cfg.get("dtd_rise_mode", "legacy")),
        dtd_dt=dt_arr,
        rescue_phi3_metar_only=bool(cfg.get("rescue_phi3_metar_only", False)),
        phi7_mode=phi7_mode,
        is_int=is_int_arr,
        phi18_mode=str(cfg.get("phi18_mode", "legacy")),
        rh_obs_pct=rh_arr,
        phi13_mode=str(cfg.get("phi13_mode", "legacy")),
        coldpool_phi26_mode=str(cfg.get("coldpool_phi26_mode", "legacy")),
        phi26_raw=p26_arr,
        clr_cp_mode=str(cfg.get("clr_cp_mode", "legacy")),
        lo_6h=lo6_arr,
        upwind_kt_mode=str(cfg.get("upwind_kt_mode", "legacy")),
        upwind_kt_40km_gsol=uk_arr,
        peak_brake_mode=str(cfg.get("peak_brake_mode", "legacy")),
        h_minus_tpk=(np.array([float(htpk_eff)], dtype=np.float64) if (htpk_eff is not None and math.isfinite(float(htpk_eff))) else None),
        dt_1h_c=(np.array([float(dt_1h_c)], dtype=np.float64) if (dt_1h_c is not None and math.isfinite(float(dt_1h_c))) else None),
        cool_rmax_c=(np.array([float(cool_rmax_c)], dtype=np.float64) if (cool_rmax_c is not None and math.isfinite(float(cool_rmax_c))) else None),
        solar_elev_deg=(np.array([float(solar_elev_deg)], dtype=np.float64) if (solar_elev_deg is not None and math.isfinite(float(solar_elev_deg))) else None),
        elev_m=(np.array([float(elev_m)], dtype=np.float64) if (elev_m is not None and math.isfinite(float(elev_m))) else None),
        fast4_nwp_mode=str(cfg.get("fast4_nwp_mode", "legacy")),
        fast4_nwp_phi=(np.array([float(fast4_nwp_phi)], dtype=np.float64) if (fast4_nwp_phi is not None and math.isfinite(float(fast4_nwp_phi))) else None),
        post_pk_adv_mode=str(cfg.get("post_pk_adv_mode", "legacy")),
        lo_stagnant_mode=str(cfg.get("lo_stagnant_mode", "legacy")),
        wspd_obs_ms=(np.array([float(wspd_obs_ms)], dtype=np.float64) if (wspd_obs_ms is not None and math.isfinite(float(wspd_obs_ms))) else None),
    )
    return p2[0], x2[0]


def validate_v36_4_sign_hygiene(
    doc: Mapping[str, Any],
    *,
    seb_p1_mod: Any = None,
    tol: float = 1e-9,
) -> dict[str, Any]:
    if seb_p1_mod is None:
        from bayes_basket_target import seb_bayes_p1 as seb_p1_mod
    cfg = get_v36_4_ortho_cfg(doc)
    react = v36_4_reactivated_mean_bounds(cfg)
    sat_zeros = get_sat_zero_slots(cfg)
    rescue_phi3 = bool((cfg or {}).get("rescue_phi3_metar_only", False))

    mean_bounds = dict(seb_p1_mod.V22_THETA_SIGN_BOUNDS)
    if str((cfg or {}).get("warm_adv_mode", "legacy")) == "retire":
        mean_bounds[20] = (0.0, 0.0)
    if str((cfg or {}).get("foehn_mode", "legacy")) == "retire":
        mean_bounds[6] = (0.0, 0.0)
    if str((cfg or {}).get("rain_mode", "legacy")) == "retire":
        mean_bounds[4] = (0.0, 0.0)
    if str((cfg or {}).get("phi7_mode", "legacy")) == "retire":
        mean_bounds[7] = (0.0, 0.0)
    if str((cfg or {}).get("phi18_mode", "legacy")) == "retire":
        mean_bounds[18] = (0.0, 0.0)
    if str((cfg or {}).get("phi13_mode", "legacy")) == "retire":
        mean_bounds[13] = (0.0, 0.0)
    for sl, (lo_b, hi_b) in react.items():
        mean_bounds[int(sl)] = (
            0.0 if lo_b >= 0.0 else None,
            0.0 if hi_b <= 0.0 else None,
        )

    mean_bad: list[str] = []
    for mode_name in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        mdoc = doc["modes"][mode_name]
        vecs = [("fleet", mdoc["physics_fleet"])] + list(sorted(mdoc["physics_by_station_season"].items()))
        for key, vec in vecs:
            for j, (lo, hi) in mean_bounds.items():
                val = float(vec[4 + j])
                if lo is not None and val < lo - tol:
                    mean_bad.append(f"{mode_name}:{key}:phi[{j}]={val:.6f}<{lo}")
                if hi is not None and val > hi + tol:
                    mean_bad.append(f"{mode_name}:{key}:phi[{j}]={val:.6f}>{hi}")
            if mode_name == "METAR_ONLY_NO_SAT":
                for sj in sat_zeros:
                    if abs(float(vec[4 + sj])) > tol:
                        mean_bad.append(f"{mode_name}:{key}:sat_phi[{sj}]={float(vec[4 + sj]):.6f}!=0")

    scale_bad = seb_p1_mod.v29_scale_sign_violations(doc, modes=("FULL_SAT", "METAR_ONLY_NO_SAT"), tol=tol)
    exempt_tags = [f":phi[{int(sl)}]=" for sl in react]
    if rescue_phi3:
        exempt_tags.append(":phi[3]=")
    if str((cfg or {}).get("fast4_nwp_mode", "legacy")) != "legacy":
        exempt_tags.append(":sat_phi[4]=")
    raw_dual = seb_p1_mod.stage_a_dual_mode_sign_violations(doc, modes=("FULL_SAT", "METAR_ONLY_NO_SAT"), tol=tol)
    dual_bad = [msg for msg in raw_dual if not (exempt_tags and any(et in msg for et in exempt_tags))]

    return {
        "ok": (len(mean_bad) == 0 and len(scale_bad) == 0 and len(dual_bad) == 0),
        "mean_violations": len(mean_bad),
        "scale_violations": len(scale_bad),
        "dual_violations": len(dual_bad),
        "samples": (mean_bad + list(scale_bad) + dual_bad)[:5],
    }


def attach_v37_0_ortho_config_to_artifact(
    base_art: Mapping[str, Any],
    *,
    full_sat_mode_doc: Mapping[str, Any],
    metar_only_mode_doc: Mapping[str, Any],
    p2_full_sat: Mapping[str, Any],
    p2_metar_only: Mapping[str, Any],
    version_tag: str,
    arm_label: str,
    rescue_phi3_metar_only: bool = False,
    phi7_mode: str = "legacy",
    phi18_mode: str = "legacy",
    phi13_mode: str = "legacy",
    phi19_tier_a: bool = False,
    phi13_tier_a: bool = False,
    coldpool_phi26_mode: str = "legacy",
    dof_full_sat: int | None = None,
    dof_no_sat: int | None = None,
    seb_p1_mod: Any = None,
) -> dict[str, Any]:
    out = dict(base_art)
    out.pop("content_sha256", None)
    out["artifact_version"] = str(version_tag)
    out["posterior_version"] = str(version_tag)
    out["stage_a_champion_arm"] = str(arm_label)

    modes_new: dict[str, Any] = {}
    for m_nm, src_m, p2_m in (
        ("FULL_SAT", full_sat_mode_doc, p2_full_sat),
        ("METAR_ONLY_NO_SAT", metar_only_mode_doc, p2_metar_only),
    ):
        md = dict(base_art["modes"][m_nm])
        md["physics_fleet"] = [float(x) for x in src_m["physics_fleet"]]
        md["physics_by_station_season"] = {
            str(k): [float(x) for x in v]
            for k, v in sorted(src_m["physics_by_station_season"].items())
        }
        for k_opt in ("s_cal_oof_3", "mixture_params", "adv_mixture_params"):
            if k_opt in src_m:
                md[k_opt] = [float(x) for x in src_m[k_opt]]
        if "m4_rho_damp_kappa" in src_m:
            md["m4_rho_damp_kappa"] = float(src_m["m4_rho_damp_kappa"])
        md["v34_0_p2_kalman_params"] = dict(p2_m)
        modes_new[m_nm] = md

    out["modes"] = modes_new
    out["v34_0_p2_kalman_params"] = dict(p2_full_sat)

    react_slots = sorted([10, 14, 15, 21, 23, 25] + ([26] if coldpool_phi26_mode == "obs_gate" else []))
    sat_zeros = list(SAT_ZERO_SLOTS_RESCUE_PHI3 if rescue_phi3_metar_only else SAT_ZERO_SLOTS)
    out["stage_a_ortho_v36_4"] = {
        "schema": ORTHO_V37_0_SCHEMA,
        "enabled": True,
        "rebound_enabled": True,
        "cap_lock_enabled": True,
        "cap_lock_mode": "lid_lo_cold_noadv",
        "cold_adv_enabled": True,
        "cold_adv_obs_scale_c": float(COLD_ADV_OBS_SCALE_C),
        "warm_adv_mode": "obs_cap20",
        "warm_adv_obs_scale_c": float(WARM_ADV_OBS_SCALE_C),
        "scale_dev_mode": "abs_dev",
        "scale_dev_scale_c": float(SCALE_ABS_DEV_C),
        "foehn_mode": "retire",
        "foehn_obs_scale_c": None,
        "rain_mode": "retire",
        "rain_obs_scale_c": None,
        "wspd_anom_mode": "signed",
        "dp_syn_mode": "signed",
        "dtd_rise_mode": "pos_act",
        "rescue_phi3_metar_only": bool(rescue_phi3_metar_only),
        "phi7_mode": str(phi7_mode),
        "phi18_mode": str(phi18_mode),
        "phi13_mode": str(phi13_mode),
        "phi19_tier_a": bool(phi19_tier_a),
        "phi13_tier_a": bool(phi13_tier_a),
        "coldpool_phi26_mode": str(coldpool_phi26_mode),
        "reactivated_mean_slots": react_slots,
        "reactivated_scale_slots": [5],
        "sat_zero_slots_metar_only": sat_zeros,
        "dof_full_sat_96ss": dof_full_sat,
        "dof_metar_only_96ss": dof_no_sat,
    }
    if seb_p1_mod is not None:
        return seb_p1_mod._seal(out)
    return out


def attach_v37_1_ortho_config_to_artifact(
    base_art: Mapping[str, Any],
    *,
    version_tag: str,
    arm_label: str,
    clr_cp_mode: str = "legacy",
    clr_cp_tier: str | None = None,
    upwind_kt_mode: str = "legacy",
    upwind_kt_beta: float = 0.0,
    upwind_kt_stations: Sequence[str] = (),
    seb_p1_mod: Any = None,
) -> dict[str, Any]:
    """Attach v37.1 joint Wave 1A (`phi[26]`) + Wave 1B (`phi[17]`) ortho metadata & weights cleanly."""
    import copy
    out = copy.deepcopy(dict(base_art))
    out.pop("content_sha256", None)
    out["artifact_version"] = str(version_tag)
    out["posterior_version"] = str(version_tag)
    out["stage_a_champion_arm"] = str(arm_label)

    if upwind_kt_mode == "gsol_40km":
        st_set = {str(s).strip().upper() for s in upwind_kt_stations}
        for m_nm in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            md = out["modes"][m_nm]
            fl = list(md["physics_fleet"])
            fl[4 + 26] = float(upwind_kt_beta)
            md["physics_fleet"] = fl
            ss_map = md["physics_by_station_season"]
            for sk, vec in ss_map.items():
                st_u = str(sk).split(":", 1)[0].split("|", 1)[0].upper()
                nv = list(vec)
                nv[4 + 26] = float(upwind_kt_beta) if (not st_set or st_u in st_set) else 0.0
                ss_map[sk] = nv

    oc = dict(out.get("stage_a_ortho_v36_4") or {})
    oc["schema"] = ORTHO_V37_1_SCHEMA
    oc["clr_cp_mode"] = str(clr_cp_mode)
    if clr_cp_tier is not None:
        oc["clr_cp_tier"] = str(clr_cp_tier)
    oc["clr_cp_tdev_scale_c"] = float(CLR_CP_TDEV_SCALE_C)
    oc["upwind_kt_mode"] = str(upwind_kt_mode)
    oc["upwind_kt_beta_global"] = float(upwind_kt_beta) if upwind_kt_mode == "gsol_40km" else 0.0
    react = set(oc.get("reactivated_mean_slots") or (10, 14, 15, 21, 23, 25))
    if clr_cp_mode != "legacy":
        react.add(17)
    if upwind_kt_mode == "gsol_40km":
        react.add(26)
    oc["reactivated_mean_slots"] = sorted(react)
    out["stage_a_ortho_v36_4"] = oc

    if seb_p1_mod is None:
        from bayes_basket_target import seb_bayes_p1 as seb_p1_mod
    return seb_p1_mod._seal(out)
