#!/usr/bin/env python3
"""Pure-function Stage-A v36.8 Orthogonal Operators & New Raw Meteorological Channels.

Pure-function production Stage-A orthogonal operator module (zero mutable global state).
Strict backward-compatible superset of LIVE `Stage-A v36.7 C3` (`HEAD 002d0c418`):
  - `wspd_anom_mode`:
      - "legacy" (default, 0.0 drift vs live v36.7 C3)
      - "signed" (`phi[:, 15] = clip((wspd_obs - fc_wspd) / 5.0, -1.5, 1.5) * rem`, bound `<= 0`)
      - "split"  (`phi[:, 15] = clip(max(0, fc - obs) / 5.0, 0, 1.5) * rem` `>= 0`;
                  `phi[:, 17] = clip(max(0, obs - fc) / 5.0, 0, 1.5) * rem` `<= 0`)
  - `dp_syn_mode`:
      - "legacy" (default, 0.0 drift vs live v36.7 C3)
      - "signed" (`phi[:, 25] = clip(dP_syn_dt / 1.5, -1.5, 1.5) * rem`, bound `<= 0`, atomic 3h pressure tendency)
  - `dtd_rise_mode`:
      - "legacy"  (default, 0.0 drift vs live v36.7 C3)
      - "pos_act" (`phi[:, 23] = clip(max(0, dTd_dt) / 2.0, 0, 1.5) * act`, bound `>= 0`, 2h warm-moist surge)
"""
from __future__ import annotations

import math
from typing import Any, Mapping

import numpy as np

ORTHO_V36_4_SCHEMA = "stage_a_v36_4_ortho_operators_v1"
ORTHO_V36_5_SCHEMA = "stage_a_v36_5_ortho_operators_v1"
ORTHO_V36_6_SCHEMA = "stage_a_v36_6_ortho_operators_v1"
ORTHO_V36_7_SCHEMA = "stage_a_v36_7_ortho_operators_v1"
ORTHO_V36_8_SCHEMA = "stage_a_v36_8_ortho_operators_v1"
SAT_ZERO_SLOTS: tuple[int, ...] = (0, 1, 2, 3, 4)
VALID_CAP_LOCK_MODES: tuple[str, ...] = ("lid_lo_cold_noadv", "lid_deck_cold", "lid_deck_noadv")
TDEV_REQUIRED_CAP_LOCK_MODES: tuple[str, ...] = ("lid_lo_cold_noadv", "lid_deck_cold")
VALID_WARM_ADV_MODES: tuple[str, ...] = ("legacy", "retire", "obs_cap20", "obs_nocap")
VALID_SCALE_DEV_MODES: tuple[str, ...] = ("legacy", "cold_dev", "abs_dev")
VALID_FOEHN_MODES: tuple[str, ...] = ("legacy", "retire", "obs_gate")
VALID_RAIN_MODES: tuple[str, ...] = ("legacy", "retire", "obs_gate")
VALID_WSPD_ANOM_MODES: tuple[str, ...] = ("legacy", "signed", "split")
VALID_DP_SYN_MODES: tuple[str, ...] = ("legacy", "signed")
VALID_DTD_RISE_MODES: tuple[str, ...] = ("legacy", "pos_act")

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
    return out


def v36_7_reactivated_scale_bounds(cfg: Mapping[str, Any] | None) -> dict[int, tuple[float, float]]:
    if not isinstance(cfg, Mapping) or not bool(cfg.get("enabled")):
        return {}
    sm = str(cfg.get("scale_dev_mode", "legacy"))
    if sm in ("cold_dev", "abs_dev"):
        return {5: (0.0, 2.0)}
    return {}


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

    phi = np.asarray(phi_in, dtype=np.float64).copy()
    xsc = np.asarray(xsc_in, dtype=np.float64).copy()
    rem_c = np.clip(np.asarray(rem, dtype=np.float64), 0.0, 1.0)
    act_c = np.clip(compute_act_orig_vec(tau_orig), 0.0, 1.0)

    if metar_only:
        for sj in SAT_ZERO_SLOTS:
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

    if rain_mode == "retire":
        phi[:, 4] = 0.0
    elif rain_mode == "obs_gate":
        if tdev is None:
            raise ValueError("rain_mode='obs_gate' requires finite tdev")
        td_r = np.asarray(tdev, dtype=np.float64)
        if not np.all(np.isfinite(td_r)):
            raise ValueError("rain_mode='obs_gate' received non-finite tdev")
        phi[:, 4] = 0.0 if metar_only else (np.maximum(0.0, phi[:, 4]) * np.clip(-td_r / RAIN_OBS_SCALE_C, 0.0, 1.0))

    if foehn_mode == "retire":
        phi[:, 6] = 0.0
    elif foehn_mode == "obs_gate":
        if tdev is None:
            raise ValueError("foehn_mode='obs_gate' requires finite tdev")
        td_f = np.asarray(tdev, dtype=np.float64)
        if not np.all(np.isfinite(td_f)):
            raise ValueError("foehn_mode='obs_gate' received non-finite tdev")
        phi[:, 6] = np.maximum(0.0, phi[:, 6]) * np.clip(td_f / FOEHN_OBS_SCALE_C, 0.0, 1.0)

    if cap_lock_enabled:
        phi, xsc = _apply_cap_lock_vec(
            phi, xsc, rem_c=rem_c, act_c=act_c, act_ok=act_ok,
            lo_unit=lo_unit, g_reb=g_reb, metar_only=metar_only,
            cap_lock_mode=cap_lock_mode, tdev=tdev,
        )

    if warm_adv_mode == "retire":
        phi[:, 20] = 0.0
    elif warm_adv_mode in ("obs_cap20", "obs_nocap"):
        if tdev is None:
            raise ValueError(f"warm_adv_mode={warm_adv_mode!r} requires finite tdev")
        td_a = np.asarray(tdev, dtype=np.float64)
        if not np.all(np.isfinite(td_a)):
            raise ValueError(f"warm_adv_mode={warm_adv_mode!r} received non-finite tdev")
        g_warm_obs = np.clip(td_a / WARM_ADV_OBS_SCALE_C, 0.0, 1.0)
        if warm_adv_mode == "obs_cap20":
            phi[:, 20] = np.maximum(0.0, phi[:, 20]) * g_warm_obs
        else:
            if ua_adv_raw is None:
                phi[:, 20] = 0.0
            else:
                ua_a = np.asarray(ua_adv_raw, dtype=np.float64)
                if not np.all(np.isfinite(ua_a)):
                    raise ValueError("warm_adv_mode='obs_nocap' received non-finite ua_adv_raw")
                phi[:, 20] = np.maximum(0.0, ua_a) * g_warm_obs * act_c

    if cold_adv_enabled:
        if tdev is None:
            raise ValueError("cold_adv_enabled=True requires finite tdev/t_dev_eff (fail closed)")
        td_a = np.asarray(tdev, dtype=np.float64)
        if not np.all(np.isfinite(td_a)):
            raise ValueError("cold_adv_enabled=True received non-finite tdev")
        if ua_adv_raw is None:
            phi[:, 21] = 0.0
        else:
            ua_a = np.asarray(ua_adv_raw, dtype=np.float64)
            if not np.all(np.isfinite(ua_a)):
                raise ValueError("cold_adv_enabled=True received non-finite ua_adv_raw")
            cold_mag = np.maximum(0.0, -ua_a)
            g_cold_obs = np.clip(-td_a / COLD_ADV_OBS_SCALE_C, 0.0, 1.0)
            phi[:, 21] = cold_mag * g_cold_obs * act_c

    # v36.7 Physics-Kernel Scale Upgrade: xsc[:, 5]
    if scale_dev_mode != "legacy":
        if tdev is None:
            raise ValueError(f"scale_dev_mode={scale_dev_mode!r} requires finite tdev")
        td_s = np.asarray(tdev, dtype=np.float64)
        if not np.all(np.isfinite(td_s)):
            raise ValueError(f"scale_dev_mode={scale_dev_mode!r} received non-finite tdev")
        if scale_dev_mode == "cold_dev":
            xsc[:, 5] = np.tanh(np.maximum(0.0, -td_s) / SCALE_COLD_DEV_C) * rem_c
        elif scale_dev_mode == "abs_dev":
            xsc[:, 5] = np.tanh(np.abs(td_s) / SCALE_ABS_DEV_C) * rem_c

    # v36.8 Shot #2 New Raw Meteorological Channels (100% METAR-native, dual-mode identical, missing -> 0.0)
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
) -> tuple[np.ndarray, np.ndarray]:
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
    return phi, xsc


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
) -> tuple[np.ndarray, np.ndarray]:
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
    )
    return p2[0], x2[0]


def validate_v36_4_sign_hygiene(
    doc: Mapping[str, Any],
    *,
    seb_p1_mod: Any = None,
    tol: float = 1e-9,
) -> dict[str, Any]:
    if seb_p1_mod is None:
        from . import seb_bayes_p1 as seb_p1_mod
    cfg = get_v36_4_ortho_cfg(doc)
    react = v36_4_reactivated_mean_bounds(cfg)
    warm_mode = str((cfg or {}).get("warm_adv_mode", "legacy"))
    foehn_mode = str((cfg or {}).get("foehn_mode", "legacy"))
    rain_mode = str((cfg or {}).get("rain_mode", "legacy"))

    mean_bounds = dict(seb_p1_mod.V22_THETA_SIGN_BOUNDS)
    if warm_mode == "retire":
        mean_bounds[20] = (0.0, 0.0)
    if foehn_mode == "retire":
        mean_bounds[6] = (0.0, 0.0)
    if rain_mode == "retire":
        mean_bounds[4] = (0.0, 0.0)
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
                for sj in SAT_ZERO_SLOTS:
                    if abs(float(vec[4 + sj])) > tol:
                        mean_bad.append(f"{mode_name}:{key}:sat_phi[{sj}]={float(vec[4 + sj]):.6f}!=0")

    scale_bad = seb_p1_mod.v29_scale_sign_violations(doc, modes=("FULL_SAT", "METAR_ONLY_NO_SAT"), tol=tol)
    react_tags = tuple(f":phi[{int(sl)}]=" for sl in react)
    raw_dual = seb_p1_mod.stage_a_dual_mode_sign_violations(doc, modes=("FULL_SAT", "METAR_ONLY_NO_SAT"), tol=tol)
    dual_bad = [msg for msg in raw_dual if not (react_tags and any(rt in msg for rt in react_tags))]

    return {
        "ok": (len(mean_bad) == 0 and len(scale_bad) == 0 and len(dual_bad) == 0),
        "mean_violations": len(mean_bad),
        "scale_violations": len(scale_bad),
        "dual_violations": len(dual_bad),
        "samples": (mean_bad + list(scale_bad) + dual_bad)[:5],
    }


def attach_v36_4_ortho_config_to_artifact(
    base_art: Mapping[str, Any],
    *,
    full_sat_mode_doc: Mapping[str, Any],
    metar_only_mode_doc: Mapping[str, Any],
    p2_full_sat: Mapping[str, Any],
    p2_metar_only: Mapping[str, Any],
    version_tag: str,
    arm_label: str,
    rebound_enabled: bool = True,
    cap_lock_enabled: bool = True,
    cap_lock_mode: str = "lid_lo_cold_noadv",
    cold_adv_enabled: bool = True,
    warm_adv_mode: str = "obs_cap20",
    scale_dev_mode: str = "abs_dev",
    foehn_mode: str = "retire",
    rain_mode: str = "retire",
    wspd_anom_mode: str = "legacy",
    dp_syn_mode: str = "legacy",
    dtd_rise_mode: str = "legacy",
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

    react_slots = sorted(
        ([14] if rebound_enabled else [])
        + ([10] if cap_lock_enabled else [])
        + ([21] if cold_adv_enabled else [])
        + ([15] if wspd_anom_mode == "signed" else ([15, 17] if wspd_anom_mode == "split" else []))
        + ([25] if dp_syn_mode == "signed" else [])
        + ([23] if dtd_rise_mode == "pos_act" else [])
    )
    react_scale_slots = [5] if scale_dev_mode in ("cold_dev", "abs_dev") else []
    is_v36_8 = (wspd_anom_mode != "legacy" or dp_syn_mode != "legacy" or dtd_rise_mode != "legacy")
    is_v36_7 = (scale_dev_mode != "legacy" or foehn_mode != "legacy" or rain_mode != "legacy")
    out["stage_a_ortho_v36_4"] = {
        "schema": ORTHO_V36_8_SCHEMA if is_v36_8 else (ORTHO_V36_7_SCHEMA if is_v36_7 else ORTHO_V36_6_SCHEMA),
        "enabled": True,
        "rebound_enabled": bool(rebound_enabled),
        "cap_lock_enabled": bool(cap_lock_enabled),
        "cap_lock_mode": str(cap_lock_mode) if cap_lock_enabled else "disabled",
        "cold_adv_enabled": bool(cold_adv_enabled),
        "cold_adv_obs_scale_c": float(COLD_ADV_OBS_SCALE_C) if cold_adv_enabled else None,
        "warm_adv_mode": str(warm_adv_mode),
        "warm_adv_obs_scale_c": float(WARM_ADV_OBS_SCALE_C) if warm_adv_mode in ("obs_cap20", "obs_nocap") else None,
        "scale_dev_mode": str(scale_dev_mode),
        "scale_dev_scale_c": (float(SCALE_COLD_DEV_C) if scale_dev_mode == "cold_dev" else (float(SCALE_ABS_DEV_C) if scale_dev_mode == "abs_dev" else None)),
        "foehn_mode": str(foehn_mode),
        "foehn_obs_scale_c": float(FOEHN_OBS_SCALE_C) if foehn_mode == "obs_gate" else None,
        "rain_mode": str(rain_mode),
        "rain_obs_scale_c": float(RAIN_OBS_SCALE_C) if rain_mode == "obs_gate" else None,
        "wspd_anom_mode": str(wspd_anom_mode),
        "dp_syn_mode": str(dp_syn_mode),
        "dtd_rise_mode": str(dtd_rise_mode),
        "reactivated_mean_slots": react_slots,
        "reactivated_scale_slots": react_scale_slots,
        "sat_zero_slots_metar_only": list(SAT_ZERO_SLOTS),
        "dof_full_sat_96ss": dof_full_sat,
        "dof_metar_only_96ss": dof_no_sat,
    }
    if seb_p1_mod is not None:
        return seb_p1_mod._seal(out)
    return out
