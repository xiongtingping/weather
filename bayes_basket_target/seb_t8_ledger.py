"""Exact, artifact-driven Stage-A 6-channel (T8) mu_lock decomposition.

Single source of truth for mapping Stage-A `phi[0..28] * th[0..28]` and trajectory
base terms onto the 6 orthogonal physical channels:
  - sw_rad_c        (辐射与云光学)
  - le_wet_c        (潜热/降水/融雪)
  - entrain_break_c (破雾与垂直混合)
  - adv_press_c     (风场与高空平流)
  - nowcast_trend_c (对流冷池与雨后反弹)
  - traj_base_c     (热力初值与轨迹)

Zero hardcoded retired/active version lists: slot-to-channel routing, Chinese labels,
and active-feature flags are derived dynamically from the loaded artifact's metadata
(`stage_a_ortho_v36_4`, `retired_mean_slots`, `stage_a_soft_season`) and the exact
same pure-function `phi` transforms executed by `seb_bayes_p1.infer()`.
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np

from . import seb_bayes_p1 as seb_p1
from . import stage_a_v36_2_soft_season as soft_season
from . import stage_a_v36_4_ortho_operators as ortho_ops

T8_CHANNEL_KEYS: tuple[str, ...] = (
    "traj_base_c",
    "sw_rad_c",
    "le_wet_c",
    "entrain_break_c",
    "adv_press_c",
    "nowcast_trend_c",
)

# Canonical single source of truth for the 6 active T8 orthogonal physical channels
# (shared by station-day T8 ledger and Model Whitebox dashboard overview).
T8_CHANNEL_META: dict[str, dict[str, Any]] = {
    "traj_base_c": {
        "name_zh": "热力初值与轨迹",
        "icon": "📈",
        "desc": "管实况温差留存、日内快报 NWP 余窗修正、过峰波峰刹车与日落热力耗竭",
        "live_keys": ("p_peak_locked",),
    },
    "sw_rad_c": {
        "name_zh": "辐射与云光学",
        "icon": "☀️",
        "desc": "管阳光短波强弱、上风向 40km 云墙平流、晴夜冷池消散、低云雾霾与盆地冷池封盖",
        "live_keys": ("sky_c", "rad_c"),
    },
    "le_wet_c": {
        "name_zh": "潜热/降水/融雪",
        "icon": "💧",
        "desc": "管干爽低湿鲍文显热增强、0°C 融雪相变钉温与 2h 暖湿露点飙升",
        "live_keys": ("snow_pin",),
    },
    "entrain_break_c": {
        "name_zh": "破雾与垂直混合",
        "icon": "🌫️",
        "desc": "管高空浅层逆温锁顶、深混合冲顶与低云底/雾抬升夹卷破盖",
        "live_keys": ("entrain_c", "shallow_inv_c"),
    },
    "adv_press_c": {
        "name_zh": "风场与高空平流",
        "icon": "💨",
        "desc": "管海/湖风向岸冷涌、实况风速异常、3h 潮汐变压与高空实况冷/暖平流",
        "live_keys": ("wind_c", "upper_air_c", "post_pk_adv"),
    },
    "nowcast_trend_c": {
        "name_zh": "对流冷池与雨后反弹",
        "icon": "⛈️",
        "desc": "管阵雨/短时降温砸坑后的放晴二次回暖反弹及对流冷池响应",
        "live_keys": (),
    },
}

# Canonical default (channel_key, label_zh) for each fixed 29-dim slot index.
# Mode-dependent reactivated slots are resolved dynamically in `resolve_t8_channel_catalog`.
_BASE_SLOT_CHANNEL_SPEC: dict[int, tuple[str, str]] = {
    0: ("sw_rad_c", "持久辐射异常"),
    1: ("sw_rad_c", "实时短波异常"),
    2: ("sw_rad_c", "短波辐射斜率"),
    3: ("sw_rad_c", "雾霾视障遮光"),
    4: ("le_wet_c", "日间降水吸热"),
    5: ("adv_press_c", "海/湖风降温"),
    6: ("adv_press_c", "焚风下坡增温"),
    7: ("traj_base_c", "升温斜率异常"),
    8: ("traj_base_c", "昨日误差项"),
    9: ("le_wet_c", "干热鲍文增温"),
    10: ("sw_rad_c", "盆地封盖低云冷池"),
    11: ("sw_rad_c", "2h低云消散"),
    12: ("traj_base_c", "过峰回落压温"),
    13: ("traj_base_c", "后段预报折扣"),
    14: ("nowcast_trend_c", "阵雨/降温后放晴反弹"),
    15: ("adv_press_c", "实况风速异常混合"),
    16: ("sw_rad_c", "低云覆盖遮挡"),
    17: ("adv_press_c", "偏大风强混合抑峰"),
    18: ("entrain_break_c", "浅逆温盖压制"),
    19: ("entrain_break_c", "深混合冲顶"),
    20: ("adv_press_c", "高空暖平流"),
    21: ("adv_press_c", "高空冷平流压温"),
    22: ("le_wet_c", "0°C融雪钉温"),
    23: ("adv_press_c", "2h暖湿露点飙升"),
    24: ("entrain_break_c", "破雾夹卷增温"),
    25: ("adv_press_c", "3h潮汐修正变压平流"),
    26: ("nowcast_trend_c", "雷暴/强降水冷池"),
    27: ("adv_press_c", "过峰暖平流"),
    28: ("traj_base_c", "过峰热力衰减"),
}


def _resolve_artifact_slot_counts(artifact: Mapping[str, Any] | None) -> tuple[int, int, int]:
    """Count (total, active, retired) mean slots directly from trained artifact weights."""
    if not isinstance(artifact, Mapping):
        return (0, 0, 0)
    try:
        caps = seb_p1.resolve_schema_capabilities(artifact)
        _, req_phi_dim, _, _ = seb_p1._artifact_dims(caps.schema)
    except Exception:
        req_phi_dim = len(_BASE_SLOT_CHANNEL_SPEC)
    modes = artifact.get("modes")
    phys_map = None
    if isinstance(modes, Mapping):
        for mk in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            md = modes.get(mk)
            if isinstance(md, Mapping) and isinstance(md.get("physics_by_station_season"), Mapping):
                phys_map = md["physics_by_station_season"]
                break
    if not isinstance(phys_map, Mapping) or not phys_map:
        retired = set(artifact.get("retired_mean_slots") or ())
        ortho_cfg = ortho_ops.get_v36_4_ortho_cfg(artifact) or {}
        retired -= set(ortho_cfg.get("reactivated_mean_slots") or ())
        n_ret = sum(1 for j in retired if 0 <= int(j) < req_phi_dim)
        return (req_phi_dim, max(0, req_phi_dim - n_ret), n_ret)
    active = 0
    for j in range(req_phi_dim):
        idx = 4 + j
        is_nz = False
        for vec in phys_map.values():
            if isinstance(vec, Sequence) and idx < len(vec):
                try:
                    if abs(float(vec[idx])) > 1e-9:
                        is_nz = True
                        break
                except (TypeError, ValueError):
                    pass
        if is_nz:
            active += 1
    return (req_phi_dim, active, max(0, req_phi_dim - active))


def resolve_t8_active_flags(artifact: Mapping[str, Any] | None) -> dict[str, Any]:
    """Derive active orthogonal channel flags and slot counts dynamically from artifact metadata."""
    total_slots, active_slots, retired_slots = _resolve_artifact_slot_counts(artifact)
    ortho_cfg = ortho_ops.get_v36_4_ortho_cfg(artifact)
    if not ortho_cfg:
        return {
            "ortho_enabled": False,
            "dp_syn_active": False,
            "wspd_anom_active": False,
            "dtd_rise_active": False,
            "cold_adv_active": False,
            "cap_lock_active": False,
            "rebound_active": False,
            "total_mean_slots": total_slots,
            "active_mean_slots": active_slots,
            "retired_mean_slots": retired_slots,
        }
    return {
        "ortho_enabled": True,
        "dp_syn_active": str(ortho_cfg.get("dp_syn_mode") or "legacy") != "legacy",
        "wspd_anom_active": str(ortho_cfg.get("wspd_anom_mode") or "legacy") != "legacy",
        "dtd_rise_active": str(ortho_cfg.get("dtd_rise_mode") or "legacy") != "legacy",
        "cold_adv_active": bool(ortho_cfg.get("cold_adv_enabled", False)),
        "cap_lock_active": bool(ortho_cfg.get("cap_lock_enabled", False)),
        "rebound_active": bool(ortho_cfg.get("rebound_enabled", True)),
        "total_mean_slots": total_slots,
        "active_mean_slots": active_slots,
        "retired_mean_slots": retired_slots,
    }


def resolve_t8_channel_catalog(artifact: Mapping[str, Any] | None) -> dict[int, tuple[str, str]]:
    """Build dynamic slot_idx -> (channel_key, label_zh) map from artifact metadata."""
    catalog = dict(_BASE_SLOT_CHANNEL_SPEC)
    ortho_cfg = ortho_ops.get_v36_4_ortho_cfg(artifact)
    if not ortho_cfg:
        return catalog

    warm_adv_mode = str(ortho_cfg.get("warm_adv_mode") or "legacy")
    if warm_adv_mode in ("obs_cap20", "obs_nocap"):
        catalog[20] = ("adv_press_c", "实况高空暖平流")

    foehn_mode = str(ortho_cfg.get("foehn_mode") or "legacy")
    if foehn_mode == "obs_gate":
        catalog[6] = ("adv_press_c", "实况焚风/离岸增温")

    wspd_mode = str(ortho_cfg.get("wspd_anom_mode") or "legacy")
    if wspd_mode == "signed":
        catalog[15] = ("adv_press_c", "实况风速异常混合")
    elif wspd_mode == "split":
        catalog[15] = ("adv_press_c", "偏静风抑通风增温")
        catalog[17] = ("adv_press_c", "偏大风强混合抑峰")

    if str(ortho_cfg.get("dp_syn_mode") or "legacy") == "signed":
        catalog[25] = ("adv_press_c", "3h潮汐修正变压平流")

    if str(ortho_cfg.get("dtd_rise_mode") or "legacy") == "pos_act":
        catalog[23] = ("adv_press_c", "2h暖湿露点飙升")

    if bool(ortho_cfg.get("cold_adv_enabled", False)):
        catalog[21] = ("adv_press_c", "高空冷平流压温")

    if bool(ortho_cfg.get("cap_lock_enabled", False)):
        catalog[10] = ("sw_rad_c", "盆地封盖低云冷池")

    if bool(ortho_cfg.get("rebound_enabled", True)):
        catalog[14] = ("nowcast_trend_c", "阵雨/降温后放晴反弹")
    if str(ortho_cfg.get("clr_cp_mode") or "legacy") != "legacy":
        catalog[17] = ("sw_rad_c", "晴夜辐射冷池消散")
    if str(ortho_cfg.get("upwind_kt_mode") or "legacy") == "gsol_40km":
        catalog[26] = ("sw_rad_c", "上风向40km云墙平流")
    if str(ortho_cfg.get("peak_brake_mode") or "legacy") != "legacy":
        catalog[6] = ("traj_base_c", "过峰波峰过冲刹车")
    if str(ortho_cfg.get("fast4_nwp_mode") or "legacy") != "legacy":
        catalog[4] = ("traj_base_c", "日内快报NWP余窗修正")
    if str(ortho_cfg.get("lo_stagnant_mode") or "legacy") in ("wspd_3p2", "floor07_wspd_3p2"):
        catalog[16] = ("sw_rad_c", "静风滞留低云压温")

    return catalog


def _expit_scalar(z: float) -> float:
    zc = max(-30.0, min(30.0, float(z)))
    return 1.0 / (1.0 + math.exp(-zc))


def _prepare_phi_and_scalars(
    artifact: Mapping[str, Any],
    infer_kwargs: Mapping[str, Any],
) -> dict[str, Any]:
    """Mirror `seb_bayes_p1.infer()` exact feature purification & ortho transform."""
    caps = seb_p1.resolve_schema_capabilities(artifact)
    art_schema = caps.schema
    st = str(infer_kwargs["station_id"]).strip().upper()
    evidence_mode = str(infer_kwargs["evidence_mode"])
    mode_doc = artifact["modes"][evidence_mode]
    mode_stage_a_schema = seb_p1.resolve_mode_stage_a_physics_schema(artifact, evidence_mode)
    is_v34_ou_nis = mode_stage_a_schema == seb_p1.STAGE_A_PHYSICS_SCHEMA_V34

    req_phys_dim, req_phi_dim, req_sc_dim, _ = seb_p1._artifact_dims(art_schema)
    raw_phi = infer_kwargs.get("phi_mean")
    if raw_phi is None:
        raw_phi = infer_kwargs.get("phi_18")
    phi_list = [float(v) for v in (raw_phi or ())]
    if len(phi_list) < req_phi_dim:
        phi_list = phi_list + [0.0] * (req_phi_dim - len(phi_list))
    elif len(phi_list) > req_phi_dim:
        phi_list = phi_list[:req_phi_dim]

    if caps.is_v24_plus:
        phi_list = seb_p1.v24_purify_phi(phi_list, st, metar_only=(evidence_mode != "FULL_SAT"))
    elif art_schema in {seb_p1.ARTIFACT_SCHEMA_V22, seb_p1.ARTIFACT_SCHEMA_V23}:
        phi_list = seb_p1.v22_purify_phi(phi_list, st, metar_only=(evidence_mode != "FULL_SAT"))
    elif art_schema in {seb_p1.ARTIFACT_SCHEMA_V19, seb_p1.ARTIFACT_SCHEMA_V20, seb_p1.ARTIFACT_SCHEMA_V21}:
        phi_list = seb_p1.v19_purify_phi(phi_list, st, metar_only=(evidence_mode != "FULL_SAT"))
    elif art_schema == seb_p1.ARTIFACT_SCHEMA_V18:
        phi_list = seb_p1.v18_purify_phi(phi_list, st) if evidence_mode == "FULL_SAT" else seb_p1.v15_purify_phi(phi_list, st)
    elif art_schema in {seb_p1.ARTIFACT_SCHEMA_V15, seb_p1.ARTIFACT_SCHEMA_V16, seb_p1.ARTIFACT_SCHEMA_V17}:
        phi_list = seb_p1.v15_purify_phi(phi_list, st)

    phi = np.asarray(phi_list, dtype=np.float64)
    if is_v34_ou_nis:
        for rj in seb_p1.V34_FULL_SAT_RETIRED_MEAN_SLOTS:
            if rj < req_phi_dim:
                phi[rj] = 0.0

    tv = max(0.0, min(1.0, float(infer_kwargs["tau"])))
    rem = 1.0 - tv
    cool = max(0.0, float(infer_kwargs.get("cool_from_peak_c") or 0.0))
    hrs = max(0.0, float(infer_kwargs.get("hours_since_peak") or 0.0))
    t_dev_01 = infer_kwargs.get("t_dev_01_c")
    td = float(t_dev_01) if (caps.is_v11_plus and t_dev_01 is not None) else float(infer_kwargs["t_dev_c"])
    cfut = float(infer_kwargs["c_fut_max_c"])
    yd = max(-4.0, min(4.0, float(infer_kwargs.get("yday_err_c") or 0.0)))
    is_int = bool(infer_kwargs.get("is_integer_metar"))

    is_v22_fs = bool(caps.is_v24_plus or (caps.is_v22_plus and evidence_mode == "FULL_SAT"))
    tv0_raw = infer_kwargs.get("tau_orig")
    tv0 = max(0.0, min(1.0, float(tv0_raw))) if tv0_raw is not None else tv
    tv_reb = tv0 if caps.is_v12_plus else tv
    if is_v22_fs:
        t_dev_eff = td + seb_p1.compute_v22_midday_rebound_c(
            tau_orig=tv_reb, cool=cool, hrs=hrs, is_integer_metar=is_int
        )
    else:
        t_dev_eff = td + (
            0.65 * cool
            if ((caps.is_v11_plus or is_int) and 0.35 <= tv_reb < 0.78 and 0.0 < cool <= 1.05 and hrs <= 1.5)
            else 0.0
        )

    ortho_cfg = ortho_ops.get_v36_4_ortho_cfg(artifact)
    if ortho_cfg is not None:
        dummy_xsc = np.zeros(req_sc_dim, dtype=np.float64)
        ua_sc_raw = infer_kwargs.get("x_scale_ua")
        if ua_sc_raw is not None:
            for k_u, v_u in enumerate(ua_sc_raw):
                idx_sc = 8 + k_u
                if idx_sc < req_sc_dim and v_u is not None and math.isfinite(float(v_u)):
                    dummy_xsc[idx_sc] = float(v_u)
        phi, _ = ortho_ops.apply_v36_4_ortho_scalar(
            phi,
            dummy_xsc,
            tau_orig=tv0,
            rem=rem,
            metar_only=(evidence_mode != "FULL_SAT"),
            cfg=ortho_cfg,
            t_dev_eff=t_dev_eff,
            ua_adv_raw=infer_kwargs.get("ua_adv_raw"),
            wspd_anom_ms=infer_kwargs.get("wspd_anom_ms"),
            dp_syn_dt=infer_kwargs.get("dp_syn_dt"),
            dtd_dt=infer_kwargs.get("dtd_dt"),
            is_integer_metar=bool(is_int),
            rh_obs_pct=infer_kwargs.get("rh_obs_pct"),
            lo_6h=infer_kwargs.get("lo_6h"),
            upwind_kt_40km_gsol=infer_kwargs.get("upwind_kt_40km_gsol"),
            hours_to_peak=infer_kwargs.get("hours_to_peak"),
            dt_1h_c=infer_kwargs.get("dt_1h_c"),
            cool_rmax_c=infer_kwargs.get("cool_from_peak_c"),
            solar_elev_deg=infer_kwargs.get("solar_elev_deg"),
            elev_m=(
                infer_kwargs.get("elev_m")
                if infer_kwargs.get("elev_m") is not None
                else seb_p1._load_station_elevations().get(st)
            ),
            fast4_nwp_phi=infer_kwargs.get("fast4_nwp_phi"),
            wspd_obs_ms=infer_kwargs.get("wspd_obs_ms"),
            local_hour=infer_kwargs.get("local_hour"),
            peak_hour_local=infer_kwargs.get("peak_hour_local"),
            post_pk_adv_true=infer_kwargs.get("post_pk_adv_true"),
            post_pk_adv=infer_kwargs.get("post_pk_adv"),
        )

    u_bsm = 0.0
    if caps.is_v8_art:
        gear_params = mode_doc["rho_gearbox_params"]
        rho_gear_seq = infer_kwargs.get("rho_gear_seq")
        eff_gear_seq: Sequence[Sequence[float]] = (
            rho_gear_seq
            if rho_gear_seq is not None
            else (
                seb_p1.compute_rho_gearbox_features(
                    t_dev_eff,
                    phi,
                    cool,
                    metar_only=(evidence_mode == "METAR_ONLY_NO_SAT"),
                ),
            )
        )
        u_bsm = seb_p1.eval_rho_gearbox_logit(eff_gear_seq, gear_params)

    m4_kap = float(mode_doc.get("m4_rho_damp_kappa") or 0.0) if caps.is_v14_plus else 0.0
    g_m4_v = (
        max(0.0, min(1.0, float(infer_kwargs.get("m4_convergence_gate") or 0.0)))
        if m4_kap > 0.0
        else 0.0
    )
    v32_1_phys = (
        mode_doc.get("v32_1_stage_a_physics")
        if isinstance(mode_doc.get("v32_1_stage_a_physics"), Mapping)
        else None
    )
    v32_1_k_air = float(v32_1_phys.get("h1_cold_k_air") or 0.0) if v32_1_phys is not None else 0.0
    v32_1_piv = (
        float(v32_1_phys.get("h1_cold_pivot_c", seb_p1.V32_1_H1_COLD_PIVOT_C))
        if v32_1_phys is not None
        else seb_p1.V32_1_H1_COLD_PIVOT_C
    )
    v32_1_k_pec = float(v32_1_phys.get("a2b_peclet_k") or 0.0) if v32_1_phys is not None else 0.0
    v32_1_woff = (
        float(v32_1_phys.get("peclet_wspd_offset_ms", seb_p1.V32_1_PECLET_WSPD_OFFSET_MS))
        if v32_1_phys is not None
        else seb_p1.V32_1_PECLET_WSPD_OFFSET_MS
    )
    v32_1_wcf = (
        float(v32_1_phys.get("peclet_wspd_coef", seb_p1.V32_1_PECLET_WSPD_COEF))
        if v32_1_phys is not None
        else seb_p1.V32_1_PECLET_WSPD_COEF
    )
    v32_1_f_pec = (
        seb_p1.compute_v32_1_a2b_peclet_m4_mult(
            phi_sb=float(phi[5]),
            wspd_obs_ms=infer_kwargs.get("wspd_obs_ms"),
            k_pec=v32_1_k_pec,
            wspd_offset_ms=v32_1_woff,
            wspd_coef=v32_1_wcf,
        )
        if (m4_kap > 0.0 and v32_1_k_pec > 0.0)
        else 1.0
    )
    v32_1_g_h1 = (
        seb_p1.compute_v32_1_h1_cold_yday_gate(
            yday_err_c=yd,
            dt_airmass_24h_c=infer_kwargs.get("dt_airmass_24h_c"),
            k_air=v32_1_k_air,
            pivot_c=v32_1_piv,
        )
        if v32_1_k_air > 0.0
        else 1.0
    )

    p2_params = (
        mode_doc.get("v34_0_p2_kalman_params")
        if isinstance(mode_doc.get("v34_0_p2_kalman_params"), Mapping)
        else artifact.get("v34_0_p2_kalman_params")
    )
    w_beta_kf = float(p2_params.get("w_beta") or 0.0) if (is_v34_ou_nis and isinstance(p2_params, Mapping)) else 0.0

    act_orig = (0.15 + 0.85 * min(1.0, tv0 / 0.18)) * (1.0 - tv0)
    return {
        "caps": caps,
        "mode_doc": mode_doc,
        "evidence_mode": evidence_mode,
        "is_v34_ou_nis": is_v34_ou_nis,
        "req_phi_dim": req_phi_dim,
        "req_phys_dim": req_phys_dim,
        "phi": phi,
        "tv": tv,
        "tv0": tv0,
        "rem": rem,
        "act_orig": act_orig,
        "cool": cool,
        "hrs": hrs,
        "td": td,
        "is_int": is_int,
        "cfut": cfut,
        "yd": yd,
        "t_dev_eff": t_dev_eff,
        "u_bsm": u_bsm,
        "m4_kap": m4_kap,
        "g_m4_v": g_m4_v,
        "v32_1_k_air": v32_1_k_air,
        "v32_1_k_pec": v32_1_k_pec,
        "v32_1_f_pec": v32_1_f_pec,
        "v32_1_g_h1": v32_1_g_h1,
        "w_beta_kf": w_beta_kf,
    }


def _decompose_single_head(
    params_raw: Sequence[float],
    ctx: Mapping[str, Any],
    kalman_b_hat: float,
    *,
    w_beta_override: float | None = None,
) -> dict[str, Any]:
    """Compute exact additive °C terms for one Stage-A parameter head."""
    params = np.asarray(params_raw, dtype=np.float64)
    caps = ctx["caps"]
    req_phi_dim = int(ctx["req_phi_dim"])
    phi = ctx["phi"]
    tv = float(ctx["tv"])
    rem = float(ctx["rem"])
    yd = float(ctx["yd"])
    t_dev_eff = float(ctx["t_dev_eff"])
    u_bsm = float(ctx["u_bsm"])
    m4_kap = float(ctx["m4_kap"])
    g_m4_v = float(ctx["g_m4_v"])
    v32_1_k_air = float(ctx["v32_1_k_air"])
    v32_1_k_pec = float(ctx["v32_1_k_pec"])
    v32_1_f_pec = float(ctx["v32_1_f_pec"])
    v32_1_g_h1 = float(ctx["v32_1_g_h1"])
    w_beta_kf = float(ctx["w_beta_kf"]) if w_beta_override is None else float(w_beta_override)
    is_v34_ou_nis = bool(ctx["is_v34_ou_nis"])

    a0, a1, a2 = float(params[0]), float(params[1]), float(params[2])
    th = params[4 : 4 + req_phi_dim]
    rho0 = _expit_scalar(max(-15.0, min(15.0, a0 + a1 * tv + a2 * tv * tv + u_bsm)))
    g_m4_eff = g_m4_v * v32_1_f_pec
    rho = rho0 * (1.0 - m4_kap * g_m4_eff)
    b0_rem = (float(params[3]) * rem) if caps.is_v12_plus else 0.0

    if is_v34_ou_nis:
        rho_base = rho0 * (1.0 - m4_kap * g_m4_v)
        tdev_term = rho_base * t_dev_eff
        yday_base = float(th[8]) * (yd * (1.0 - rho_base))
        yday_term = yday_base * v32_1_g_h1 if v32_1_k_air > 0.0 else yday_base
        kf_term = w_beta_kf * float(kalman_b_hat) * rem
        pec_term = (
            (rho0 * m4_kap * g_m4_v) * (t_dev_eff - float(th[8]) * yd) * (1.0 - v32_1_f_pec)
            if (m4_kap > 0.0 and v32_1_k_pec > 0.0)
            else 0.0
        )
    else:
        tdev_term = rho * t_dev_eff
        yday_term = float(th[8]) * (yd * v32_1_g_h1 * (1.0 - rho))
        kf_term = 0.0
        pec_term = 0.0

    slot_terms = phi * th
    return {
        "rho0": rho0,
        "rho": rho,
        "b0": float(params[3]),
        "th": th,
        "tdev_term": float(tdev_term),
        "b0_rem": float(b0_rem),
        "yday_term": float(yday_term),
        "kf_term": float(kf_term),
        "pec_term": float(pec_term),
        "slot_terms": slot_terms,
    }


def _finite_float(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        fv = float(v)
        return fv if math.isfinite(fv) else None
    except (TypeError, ValueError):
        return None


def _fmt_hhmm(h: float | None) -> str:
    if h is None or not math.isfinite(h):
        return "—"
    m = int(round(((h % 24.0) + 24.0) % 24.0 * 60.0))
    return f"{(m // 60) % 24:02d}:{m % 60:02d}"


def _ev_chip(
    *,
    label: str,
    active: bool,
    tone: str,
    gate_note: str,
    text: str | None = None,
    val: float | None = None,
    val2: float | None = None,
    val3: float | None = None,
    unit_kind: str = "text",
    decimals: int = 2,
    contrib_c: float = 0.0,
    source_key: str = "",
) -> dict[str, Any]:
    # Conservation lock: inactive/zero-contribution readings NEVER emit active highlight tones.
    if active:
        eff_tone = "warm" if contrib_c > 0.0 else ("cool" if contrib_c < 0.0 else "muted")
    else:
        eff_tone = "dormant" if tone == "dormant" else "muted"
    out: dict[str, Any] = {
        "label": label,
        "unit_kind": unit_kind,
        "decimals": int(decimals),
        "active": bool(active),
        "tone": eff_tone,
        "gate_note": gate_note,
    }
    if text is not None:
        out["text"] = text
    if val is not None:
        out["val"] = round(float(val), 4)
    if val2 is not None:
        out["val2"] = round(float(val2), 4)
    if val3 is not None:
        out["val3"] = round(float(val3), 5)
    if active and abs(contrib_c) >= 1e-6:
        out["contrib_c"] = round(float(contrib_c), 5)
    if source_key:
        out["source_key"] = source_key
    return out


def _build_t8_evidence(
    *,
    ctx: Mapping[str, Any],
    comp: Mapping[str, Any],
    infer_kwargs: Mapping[str, Any],
    infer_res: Mapping[str, Any],
    channels_raw: Mapping[str, float],
    subitems: Mapping[str, list[dict[str, Any]]],
    catalog: Mapping[int, tuple[str, str]],
    active_flags: Mapping[str, Any],
    obs_context: Mapping[str, Any] | None,
) -> dict[str, list[dict[str, Any]]]:
    """Derive gate-conserved raw-reading evidence chips directly from active Stage-A terms.

    Guarantees:
      1. Every active subitem in `subitems[ch]` produces >=1 active driver chip in `t8_evidence[ch]`.
      2. When `subitems[ch]` is empty (channel contribution == 0), ZERO chips carry active highlights,
         and daytime-gated channels explicitly surface their dormant gate state (`act == 0`).
      3. Zero hardcoded slot lists: driven entirely by `comp`, `phi`, `th`, `catalog`, and `obs_context`.
    """
    obs = obs_context if isinstance(obs_context, Mapping) else {}
    flux = obs.get("flux") if isinstance(obs.get("flux"), Mapping) else {}
    f16 = obs.get("f16") if isinstance(obs.get("f16"), Mapping) else {}
    m16 = obs.get("m16") if isinstance(obs.get("m16"), Mapping) else {}
    l2_lat = obs.get("l2_latest") if isinstance(obs.get("l2_latest"), Mapping) else None

    phi = ctx["phi"]
    th = comp["th"]
    tv = float(ctx["tv"])
    rem = float(ctx["rem"])
    act_orig = float(ctx["act_orig"])
    daytime_closed = act_orig <= 1e-4
    cool_val = float(ctx["cool"])
    hrs_val = float(ctx["hrs"])
    td_val = float(ctx["td"])
    t_dev_eff = float(ctx["t_dev_eff"])
    yd_val = float(ctx["yd"])
    rho_eff = float(comp["rho"])
    rho0 = float(comp["rho0"])
    b0_val = float(comp["b0"])
    m4_gate = float(ctx["g_m4_v"])
    m4_kap = float(ctx["m4_kap"])
    f_pec = float(ctx["v32_1_f_pec"])
    w_beta_kf = float(ctx.get("w_beta_kf", 0.0))
    kf_st = infer_res.get("kalman_state") if isinstance(infer_res.get("kalman_state"), Mapping) else {}
    kf_b_hat = _finite_float(kf_st.get("b_hat")) if kf_st.get("enabled") else None

    t_obs_c = _finite_float(obs.get("t_obs_c"))
    if t_obs_c is None:
        t_obs_c = _finite_float(f16.get("temp_c"))
    td_obs_c = _finite_float(obs.get("td_obs_c"))
    if td_obs_c is None:
        td_obs_c = _finite_float(f16.get("dew_c"))
    is_subdeg = bool(f16.get("is_subdegree")) if f16 else (not bool(ctx["is_int"]))
    rmax_c = _finite_float(infer_kwargs.get("rmax_c"))
    if rmax_c is None:
        rmax_c = _finite_float(obs.get("rmax_c"))
    hours_to_peak = _finite_float(infer_kwargs.get("hours_to_peak"))
    hrs_past_peak = hrs_val if hrs_val > 1e-6 else (abs(hours_to_peak) if (hours_to_peak is not None and hours_to_peak < 0.0) else 0.0)

    cbase_ft = _finite_float(obs.get("cloud_base_ft"))
    if cbase_ft is None:
        cbase_ft = _finite_float(f16.get("ceiling_ft") if f16.get("ceiling_ft") is not None else f16.get("lowest_base_ft"))
    vis_m = _finite_float(f16.get("vis_m")) if f16 else _finite_float(obs.get("vis_m"))
    inv_c = _finite_float(flux.get("inversion_strength_c"))
    blh_m = _finite_float(obs.get("blh_m"))
    z_brk = _finite_float(obs.get("z_brk"))
    if z_brk is None:
        z_brk = _finite_float(m16.get("z_brk"))
    gust_ex = _finite_float(f16.get("gust_excess_mps")) if f16 else _finite_float(obs.get("gust_excess"))
    da_adv = _finite_float(flux.get("da_advection_drive"))
    dt850_c = _finite_float(obs.get("dt850_c"))
    ua_adv_raw = _finite_float(infer_kwargs.get("ua_adv_raw"))
    wspd_anom = _finite_float(infer_kwargs.get("wspd_anom_ms"))
    dp_syn = _finite_float(infer_kwargs.get("dp_syn_dt"))
    if dp_syn is None:
        dp_syn = _finite_float(m16.get("dP_syn_dt"))
    dtd_dt = _finite_float(infer_kwargs.get("dtd_dt"))
    if dtd_dt is None:
        dtd_dt = _finite_float(m16.get("dTd_dt"))
    lo_6h_val = _finite_float(infer_kwargs.get("lo_6h"))
    upwind_kt_val = _finite_float(infer_kwargs.get("upwind_kt_40km_gsol"))
    dt_1h_val = _finite_float(infer_kwargs.get("dt_1h_c"))
    fast4_phi_val = _finite_float(infer_kwargs.get("fast4_nwp_phi"))
    fast4_delta_val = _finite_float(obs.get("fast4_nwp_delta_c"))
    snow_pin = _finite_float(infer_res.get("snow_melt_pin"))
    post_pk_adv = _finite_float(obs.get("post_pk_adv"))
    if post_pk_adv is None:
        post_pk_adv = _finite_float(infer_res.get("post_pk_adv"))
    cutoff_h = _finite_float(obs.get("cutoff_hour"))
    cb_tcu = str(obs.get("cb_tcu") or "")
    if not cb_tcu and f16:
        cb_tcu = "CB" if (f16.get("has_cb") or f16.get("has_thunder")) else ("TCU" if f16.get("has_tcu") else "")
    is_speci = bool(obs.get("is_speci") or f16.get("is_speci"))
    sensor_maint = bool(obs.get("sensor_maint") or f16.get("sensor_maint_dollar"))
    tr_sig = _finite_float(f16.get("trend_forcing")) if f16 else _finite_float(obs.get("trend_sig"))

    l2_fresh = bool(l2_lat and l2_lat.get("fresh") is not False and _finite_float(l2_lat.get("sw_wm2")) is not None)
    l2_sw_wm2 = _finite_float(l2_lat.get("sw_wm2")) if l2_fresh else None
    l2_badge = ""
    if l2_lat:
        if l2_fresh:
            l2_badge = str(l2_lat.get("badge") or ("葵花 L1b 10m" if l2_lat.get("source") == "himawari_l1b" else "葵花 L2 10m"))
        else:
            l2_badge = "葵花 10m 离线"
    mode_zh = {
        "FULL_SAT_MOS": "全证据（卫星+地面报）",
        "FULL_SAT": "全证据（卫星+地面报）",
        "METAR_ONLY_NO_SAT": "仅地面报",
    }.get(str(obs.get("mode_label") or ctx.get("evidence_mode") or ""), "仅地面报")

    out: dict[str, list[dict[str, Any]]] = {k: [] for k in T8_CHANNEL_KEYS}
    covered: dict[str, set[str]] = {k: set() for k in T8_CHANNEL_KEYS}

    def _add(ch_key: str, tag: str | None, chip: dict[str, Any]) -> None:
        out[ch_key].append(chip)
        if tag:
            covered[ch_key].add(tag)

    def _fmt_sig(v: float, signed: bool = True) -> str:
        prec = 3 if (0.0 < abs(v) < 0.01) else 2
        return f"{v:+.{prec}f}" if signed else f"{v:.{prec}f}"

    def _slot_note(j: int, lbl: str, val: float, extra: str = "") -> str:
        base = f"驱动「{lbl}」({val:+.3f}°C)：φ[{j}]={float(phi[j]):+.3f} × θ[{j}]={float(th[j]):+.3f}"
        return f"{base}；{extra}" if extra else base

    # 1) Law 1: Emit exact active driver chip(s) for EVERY active subitem (in exact subitem order).
    for ch_key in T8_CHANNEL_KEYS:
        for item in subitems.get(ch_key) or ():
            val = float(item["val"])
            lbl = str(item["label"])
            skey = str(item.get("key") or "")
            if skey == "base:tdev":
                tdev_lbl = "较预期偏暖" if td_val >= 0.0 else "较预期偏冷"
                _add(
                    ch_key,
                    "tdev",
                    _ev_chip(
                        label=tdev_lbl,
                        val=abs(td_val),
                        unit_kind="abs_delta_c",
                        decimals=2,
                        active=True,
                        tone="warm" if val > 0 else "cool",
                        contrib_c=val,
                        source_key=skey,
                        gate_note=f"驱动「{lbl}」({val:+.3f}°C)：实况温差 {t_dev_eff:+.2f}°C × 留存度 {rho_eff * 100:.1f}%",
                    ),
                )
                rho_txt = f"{rho_eff * 100:.0f}%{' M4↓' if m4_gate > 0.05 else ''}"
                rho_note = (
                    f"驱动「{lbl}」({val:+.3f}°C)：M4 晴空收敛动态阻尼 ρ₀ {rho0 * 100:.0f}% → ρ_eff {rho_eff * 100:.0f}% (g_m4={m4_gate * 100:.0f}%, κ={m4_kap:.2f})"
                    if m4_gate > 0.05
                    else f"驱动「{lbl}」({val:+.3f}°C)：ρ(τ) 当前温差保留到收盘最高温的比例"
                )
                _add(
                    ch_key,
                    "rho",
                    _ev_chip(
                        label="实况留存度",
                        text=rho_txt,
                        unit_kind="text",
                        active=True,
                        tone="warm" if val > 0 else "cool",
                        contrib_c=val,
                        source_key=skey,
                        gate_note=rho_note,
                    ),
                )
            elif skey == "base:b0_rem":
                _add(
                    ch_key,
                    "b0_rem",
                    _ev_chip(
                        label="早盘偏置",
                        val=b0_val,
                        val2=rem * 100.0,
                        unit_kind="b0_rem",
                        decimals=2,
                        active=True,
                        tone="warm" if val > 0 else "cool",
                        contrib_c=val,
                        source_key=skey,
                        gate_note=f"驱动「{lbl}」({val:+.3f}°C)：站点早盘静态偏置 b₀={b0_val:+.3f}°C × 24h余窗 {rem * 100:.1f}%",
                    ),
                )
            elif skey == "base:yday":
                _add(
                    ch_key,
                    "yday",
                    _ev_chip(
                        label="昨日误差",
                        val=yd_val,
                        unit_kind="delta_c",
                        decimals=2,
                        active=True,
                        tone="warm" if val > 0 else "cool",
                        contrib_c=val,
                        source_key=skey,
                        gate_note=f"驱动「{lbl}」({val:+.3f}°C)：昨日误差 {yd_val:+.2f}°C × (1−ρ)={1.0 - rho_eff:.2f}",
                    ),
                )
            elif skey == "base:kf":
                _add(
                    ch_key,
                    "kf",
                    _ev_chip(
                        label="卡尔曼漂移",
                        val=kf_b_hat if kf_b_hat is not None else 0.0,
                        val2=rem * 100.0,
                        val3=w_beta_kf,
                        unit_kind="kf_bhat",
                        decimals=2,
                        active=True,
                        tone="warm" if val > 0 else "cool",
                        contrib_c=val,
                        source_key=skey,
                        gate_note=f"驱动「{lbl}」({val:+.3f}°C)：OU 卡尔曼状态漂移 b_hat={kf_b_hat or 0.0:+.3f}°C × 权重 w_β={w_beta_kf * 100:.2f}% × 24h余窗 {rem * 100:.1f}%",
                    ),
                )
            elif skey == "base:pec":
                _add(
                    ch_key,
                    "pec",
                    _ev_chip(
                        label="M4佩克莱阻尼",
                        text=f"{f_pec:.2f}×",
                        unit_kind="text",
                        active=True,
                        tone="warm" if val > 0 else "cool",
                        contrib_c=val,
                        source_key=skey,
                        gate_note=f"驱动「{lbl}」({val:+.3f}°C)：海风佩克莱阻尼倍率 {f_pec:.3f}×",
                    ),
                )
            elif skey.startswith("slot:"):
                j = int(skey.split(":", 1)[1])
                if j == 28:
                    _add(
                        ch_key,
                        "hrs",
                        _ev_chip(
                            label="已过峰",
                            text=f"{hrs_past_peak:.1f}h",
                            unit_kind="text",
                            active=True,
                            tone="cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"距峰值已过 {hrs_past_peak:.2f}h"),
                        ),
                    )
                elif j == 12:
                    extra = f"自今日已出最高 {rmax_c:.1f}°C 回落 {cool_val:.1f}°C" if rmax_c is not None else f"较峰回落 {cool_val:.1f}°C"
                    _add(
                        ch_key,
                        "cool",
                        _ev_chip(
                            label="自日高回落",
                            val=cool_val,
                            unit_kind="abs_delta_c",
                            decimals=1,
                            active=True,
                            tone="cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, extra),
                        ),
                    )
                elif j in (0, 1):
                    if l2_sw_wm2 is not None and "l2_sw" not in covered[ch_key]:
                        _add(
                            ch_key,
                            "l2_sw",
                            _ev_chip(
                                label=l2_badge or "卫星短波",
                                text=f"{round(l2_sw_wm2)}W/m²",
                                unit_kind="text",
                                active=True,
                                tone="warm" if val > 0 else "cool",
                                contrib_c=val,
                                source_key=skey,
                                gate_note=_slot_note(j, lbl, val, f"卫星实测落地阳光 {round(l2_sw_wm2)} W/m²"),
                            ),
                        )
                    else:
                        _add(
                            ch_key,
                            f"slot_{j}",
                            _ev_chip(
                                label=lbl,
                                text=f"信号 {_fmt_sig(float(phi[j]))}",
                                unit_kind="text",
                                active=True,
                                tone="warm" if val > 0 else "cool",
                                contrib_c=val,
                                source_key=skey,
                                gate_note=_slot_note(j, lbl, val),
                            ),
                        )
                elif j == 3:
                    if vis_m is not None:
                        _add(
                            ch_key,
                            "vis",
                            _ev_chip(
                                label="低能见度",
                                text=f"{vis_m / 1000.0:.1f}km",
                                unit_kind="text",
                                active=True,
                                tone="cool",
                                contrib_c=val,
                                source_key=skey,
                                gate_note=_slot_note(j, lbl, val, f"水平能见度 {round(vis_m)}m"),
                            ),
                        )
                    else:
                        _add(
                            ch_key,
                            "vis",
                            _ev_chip(
                                label="雾霾视障",
                                text=f"信号 {_fmt_sig(float(phi[j]))}",
                                unit_kind="text",
                                active=True,
                                tone="cool",
                                contrib_c=val,
                                source_key=skey,
                                gate_note=_slot_note(j, lbl, val),
                            ),
                        )
                elif j == 4 and ch_key == "traj_base_c":
                    _add(
                        ch_key,
                        "fast4_nwp_rem",
                        _ev_chip(
                            label="四快NWP余窗",
                            text=(f"{fast4_delta_val:+.2f}°C" if fast4_delta_val is not None else f"{float(phi[j]):+.2f}"),
                            unit_kind="text",
                            active=True,
                            tone="warm" if val > 0 else "cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(
                                j, lbl, val,
                                f"ICON/ARPEGE/HRRR/ICON-EU 盘中余窗 Δ={fast4_delta_val:+.2f}°C"
                                if fast4_delta_val is not None
                                else f"四快NWP余窗信号 φ[4]={fast4_phi_val:+.3f}" if fast4_phi_val is not None else "",
                            ),
                        ),
                    )
                elif j == 6 and ch_key == "traj_base_c":
                    _add(
                        ch_key,
                        "peak_brake_crest",
                        _ev_chip(
                            label="过峰波峰刹车",
                            text=(f"1h {dt_1h_val:+.1f}°C" if dt_1h_val is not None else f"信号 {_fmt_sig(float(phi[j]), signed=False)}"),
                            unit_kind="text",
                            active=True,
                            tone="cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(
                                j, lbl, val,
                                f"过峰午后贴顶平台防外推过冲（dT_1h={dt_1h_val:+.2f}°C/h）"
                                if dt_1h_val is not None else "过峰午后贴顶平台防外推过冲",
                            ),
                        ),
                    )
                elif j == 5 and da_adv is not None:
                    _add(
                        ch_key,
                        "wind_adv",
                        _ev_chip(
                            label="地面风输送",
                            val=da_adv,
                            unit_kind="delta_c_per_h",
                            decimals=2,
                            active=True,
                            tone="cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val),
                        ),
                    )
                elif j == 9 and t_obs_c is not None and td_obs_c is not None:
                    _add(
                        ch_key,
                        "dd",
                        _ev_chip(
                            label="温露差",
                            val=max(0.0, t_obs_c - td_obs_c),
                            unit_kind="abs_delta_c",
                            decimals=1,
                            active=True,
                            tone="warm",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"干空气温露差 {max(0.0, t_obs_c - td_obs_c):.1f}°C"),
                        ),
                    )
                elif j == 10:
                    if cbase_ft is not None and cbase_ft < 20000.0 and inv_c is not None and inv_c > 0.05:
                        _add(
                            ch_key,
                            "cap_lock",
                            _ev_chip(
                                label="封盖低云·逆温",
                                val=inv_c,
                                val2=cbase_ft,
                                unit_kind="cap_lock",
                                decimals=1,
                                active=True,
                                tone="cool",
                                contrib_c=val,
                                source_key=skey,
                                gate_note=_slot_note(j, lbl, val, f"低云底 {round(cbase_ft)}ft + 逆温 {inv_c:+.1f}°C"),
                            ),
                        )
                        covered[ch_key].add("cbase")
                    else:
                        _add(
                            ch_key,
                            "cap_lock",
                            _ev_chip(
                                label="盆地低云封盖",
                                text=f"信号 {_fmt_sig(float(phi[j]), signed=False)}",
                                unit_kind="text",
                                active=True,
                                tone="cool",
                                contrib_c=val,
                                source_key=skey,
                                gate_note=_slot_note(j, lbl, val),
                            ),
                        )
                elif j == 17 and ch_key == "sw_rad_c":
                    _add(
                        ch_key,
                        "clr_cp_reb",
                        _ev_chip(
                            label="晴夜6h低云",
                            text=f"{round(lo_6h_val * 100)}%" if lo_6h_val is not None else f"信号 {_fmt_sig(float(phi[j]), signed=False)}",
                            unit_kind="text",
                            active=True,
                            tone="warm",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"过去6h平均低云量 {round(lo_6h_val * 100)}%" if lo_6h_val is not None else ""),
                        ),
                    )
                elif j in (15, 17) and wspd_anom is not None:
                    _add(
                        ch_key,
                        "wspd_anom",
                        _ev_chip(
                            label="风速异常",
                            text=f"{wspd_anom:+.1f}m/s",
                            unit_kind="text",
                            active=True,
                            tone="warm" if val > 0 else "cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"实况较预报风速异常 {wspd_anom:+.2f} m/s"),
                        ),
                    )
                elif j == 16 and cbase_ft is not None and cbase_ft < 20000.0:
                    _add(
                        ch_key,
                        "cbase",
                        _ev_chip(
                            label="低云底",
                            text=f"{round(cbase_ft)}ft",
                            unit_kind="text",
                            active=True,
                            tone="cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"最低有效云底 {round(cbase_ft)}ft"),
                        ),
                    )
                elif j == 18 and inv_c is not None:
                    _add(
                        ch_key,
                        "inv",
                        _ev_chip(
                            label="头顶逆温",
                            val=inv_c,
                            unit_kind="delta_c",
                            decimals=1,
                            active=True,
                            tone="cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"低空逆温暖盖 {inv_c:+.1f}°C"),
                        ),
                    )
                elif j == 19 and blh_m is not None:
                    _add(
                        ch_key,
                        "blh",
                        _ev_chip(
                            label="混合高度",
                            text=f"{round(blh_m)}m",
                            unit_kind="text",
                            active=True,
                            tone="warm",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"边界层混合高度 BLH={round(blh_m)}m"),
                        ),
                    )
                elif j in (20, 21):
                    if ua_adv_raw is not None:
                        _add(
                            ch_key,
                            "ua_adv",
                            _ev_chip(
                                label="高空平流",
                                val=ua_adv_raw,
                                unit_kind="delta_c",
                                decimals=2,
                                active=True,
                                tone="warm" if val > 0 else "cool",
                                contrib_c=val,
                                source_key=skey,
                                gate_note=_slot_note(j, lbl, val, f"高空温度平流信号 {ua_adv_raw:+.2f}°C"),
                            ),
                        )
                    elif dt850_c is not None:
                        _add(
                            ch_key,
                            "ua_adv",
                            _ev_chip(
                                label="高空温变",
                                val=dt850_c,
                                unit_kind="delta_c",
                                decimals=1,
                                active=True,
                                tone="warm" if val > 0 else "cool",
                                contrib_c=val,
                                source_key=skey,
                                gate_note=_slot_note(j, lbl, val),
                            ),
                        )
                    else:
                        _add(
                            ch_key,
                            "ua_adv",
                            _ev_chip(
                                label=lbl,
                                text=f"信号 {_fmt_sig(float(phi[j]))}",
                                unit_kind="text",
                                active=True,
                                tone="warm" if val > 0 else "cool",
                                contrib_c=val,
                                source_key=skey,
                                gate_note=_slot_note(j, lbl, val),
                            ),
                        )
                elif j == 22 and snow_pin is not None:
                    _add(
                        ch_key,
                        "snow",
                        _ev_chip(
                            label="融雪吸热",
                            text=f"{snow_pin:.2f}",
                            unit_kind="text",
                            active=True,
                            tone="cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"冰雪融化相变钉温信号 {snow_pin:.2f}"),
                        ),
                    )
                elif j == 23 and dtd_dt is not None:
                    _add(
                        ch_key,
                        "dtd_dt",
                        _ev_chip(
                            label="2h露点变",
                            val=dtd_dt,
                            unit_kind="delta_c_per_h",
                            decimals=2,
                            active=True,
                            tone="warm",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"2h 露点变化率 {dtd_dt:+.2f}°C/h"),
                        ),
                    )
                elif j == 24 and z_brk is not None:
                    _add(
                        ch_key,
                        "z_brk",
                        _ev_chip(
                            label="破雾信号",
                            text=f"{z_brk:+.2f}",
                            unit_kind="text",
                            active=True,
                            tone="warm",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"z_brk={z_brk:+.2f}"),
                        ),
                    )
                elif j == 25 and dp_syn is not None:
                    _add(
                        ch_key,
                        "dp_syn",
                        _ev_chip(
                            label="气压平流",
                            text=f"{dp_syn:+.2f} hPa/h",
                            unit_kind="text",
                            active=True,
                            tone="warm" if val > 0 else "cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"扣潮汐 3h 变压 dP_syn/dt={dp_syn:+.2f} hPa/h"),
                        ),
                    )
                elif j == 26 and ch_key == "sw_rad_c":
                    _add(
                        ch_key,
                        "upwind_kt_40km",
                        _ev_chip(
                            label="上风向40km云墙",
                            text=f"{upwind_kt_val:+.2f}" if upwind_kt_val is not None else f"{float(phi[j]):+.2f}",
                            unit_kind="text",
                            active=True,
                            tone="warm" if val > 0 else "cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val, f"上风向40km云梯度投影 Δkt·g_sol={upwind_kt_val:+.3f}" if upwind_kt_val is not None else ""),
                        ),
                    )
                elif j == 26:
                    txt26 = "雷暴积雨云" if cb_tcu == "CB" else ("浓积云对流" if cb_tcu == "TCU" else ("突发报冷池" if is_speci else f"对流信号 {float(phi[j]):.2f}"))
                    _add(
                        ch_key,
                        "cb_tcu",
                        _ev_chip(
                            label=txt26,
                            text="",
                            unit_kind="text",
                            active=True,
                            tone="cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val),
                        ),
                    )
                elif j == 27 and post_pk_adv is not None:
                    _add(
                        ch_key,
                        "post_pk_adv",
                        _ev_chip(
                            label="峰后暖平流",
                            val=post_pk_adv,
                            unit_kind="abs_delta_c",
                            decimals=3 if (0.0 < abs(post_pk_adv) < 0.01) else 2,
                            active=True,
                            tone="warm",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val),
                        ),
                    )
                else:
                    # Generic automatic fallback for any other / future active slot (zero hardcoding!)
                    _add(
                        ch_key,
                        f"slot_{j}",
                        _ev_chip(
                            label=lbl,
                            text=f"信号 {_fmt_sig(float(phi[j]))}",
                            unit_kind="text",
                            active=True,
                            tone="warm" if val > 0 else "cool",
                            contrib_c=val,
                            source_key=skey,
                            gate_note=_slot_note(j, lbl, val),
                        ),
                    )

    # 2) Law 2: Dormant gate marker + muted non-duplicated background reference chips.
    def _ref_reason(ch_key: str) -> str:
        ch_active = bool(subitems.get(ch_key)) or abs(float(channels_raw.get(ch_key, 0.0))) >= 0.0005
        if not ch_active and ch_key != "traj_base_c" and daytime_closed:
            return "仅参考（贡献 0.00°C）：过峰后余昼 0%，白昼活跃门 act=0 已关闭"
        if not ch_active:
            return "仅参考（贡献 0.00°C）：本通道当前未触发物理门控或权重归零"
        return "背景参考读数（本项未单独触发额外子项贡献）"

    for ch_key in T8_CHANNEL_KEYS:
        if ch_key != "traj_base_c" and not subitems.get(ch_key) and abs(float(channels_raw.get(ch_key, 0.0))) < 0.0005 and daytime_closed:
            out[ch_key].insert(
                0,
                _ev_chip(
                    label="日照余昼 0% · 门控关",
                    text="",
                    unit_kind="text",
                    active=False,
                    tone="dormant",
                    gate_note=f"日照活跃门 act=0 已关闭（24h 进度 τ={tv * 100:.0f}%），本通道日间物理算子全部归零，右侧原始读数仅供实况参考",
                ),
            )

    # traj_base_c context
    if t_obs_c is not None:
        _add(
            "traj_base_c",
            "t_obs",
            _ev_chip(
                label="高精温露" if is_subdeg else "实况温露",
                val=t_obs_c,
                val2=td_obs_c,
                unit_kind="temp_dew_c",
                decimals=1 if is_subdeg else 0,
                active=False,
                tone="muted",
                gate_note="最新实况气温与露点（参考读数）",
            ),
        )
    if "tdev" not in covered["traj_base_c"]:
        _add(
            "traj_base_c",
            "tdev",
            _ev_chip(
                label="较预期偏暖" if td_val >= 0.0 else "较预期偏冷",
                val=abs(td_val),
                unit_kind="abs_delta_c",
                decimals=2,
                active=False,
                tone="muted",
                gate_note=_ref_reason("traj_base_c"),
            ),
        )
    if "rho" not in covered["traj_base_c"]:
        _add(
            "traj_base_c",
            "rho",
            _ev_chip(
                label="实况留存度",
                text=f"{rho_eff * 100:.0f}%",
                unit_kind="text",
                active=False,
                tone="muted",
                gate_note=_ref_reason("traj_base_c"),
            ),
        )

    # sw_rad_c context
    r_sw = _ref_reason("sw_rad_c")
    if "l2_sw" not in covered["sw_rad_c"]:
        if l2_sw_wm2 is not None:
            _add("sw_rad_c", "l2_sw", _ev_chip(label=l2_badge, text=f"{round(l2_sw_wm2)}W/m²", active=False, tone="muted", gate_note=f"卫星实测落地阳光功率；{r_sw}"))
        else:
            _add("sw_rad_c", "l2_sw", _ev_chip(label=mode_zh, text="", active=False, tone="muted", gate_note=r_sw))
    if "cbase" not in covered["sw_rad_c"] and "cap_lock" not in covered["sw_rad_c"]:
        if cbase_ft is not None:
            cb_lbl = "晴空无低云" if cbase_ft >= 20000.0 else f"低云底 {round(cbase_ft)}ft"
            _add("sw_rad_c", "cbase", _ev_chip(label=cb_lbl, text="", active=False, tone="muted", gate_note=f"最低有效云底高度；{r_sw}"))
        elif obs:
            _add("sw_rad_c", "cbase", _ev_chip(label="云底未知", text="", active=False, tone="muted", gate_note=r_sw))
    if cutoff_h is not None:
        _add("sw_rad_c", "cutoff", _ev_chip(label="日照截止", text=_fmt_hhmm(cutoff_h), active=False, tone="muted", gate_note=f"午后停止日照净增温时刻；{r_sw}"))

    # le_wet_c context
    r_le = _ref_reason("le_wet_c")
    if "dd" not in covered["le_wet_c"] and t_obs_c is not None and td_obs_c is not None:
        _add("le_wet_c", "dd", _ev_chip(label="温露差", val=max(0.0, t_obs_c - td_obs_c), unit_kind="abs_delta_c", decimals=1, active=False, tone="muted", gate_note=f"温露差越小空气越潮湿；{r_le}"))
    if "snow" not in covered["le_wet_c"]:
        if snow_pin is not None and snow_pin >= 0.02:
            _add("le_wet_c", "snow", _ev_chip(label="融雪吸热", text=f"{snow_pin:.2f}", active=False, tone="muted", gate_note=r_le))
        else:
            _add("le_wet_c", "snow", _ev_chip(label="无融雪相变", text="", active=False, tone="muted", gate_note=r_le))

    # entrain_break_c context
    r_ent = _ref_reason("entrain_break_c")
    if "z_brk" not in covered["entrain_break_c"] and z_brk is not None:
        _add("entrain_break_c", "z_brk", _ev_chip(label="破雾信号", text=f"{z_brk:+.2f}", active=False, tone="muted", gate_note=f"z_brk 破雾指数；{r_ent}"))
    if gust_ex is not None:
        _add(
            "entrain_break_c",
            "gust",
            _ev_chip(
                label=f"阵风 +{gust_ex:.1f}m/s" if gust_ex > 0.05 else "无阵风",
                text="",
                active=False,
                tone="muted",
                gate_note=f"阵风超额；{r_ent}",
            ),
        )
    if "inv" not in covered["entrain_break_c"] and inv_c is not None:
        _add("entrain_break_c", "inv", _ev_chip(label="头顶逆温", val=inv_c, unit_kind="delta_c", decimals=1, active=False, tone="muted", gate_note=f"低空逆温暖盖强度；{r_ent}"))
    if "blh" not in covered["entrain_break_c"] and blh_m is not None:
        _add("entrain_break_c", "blh", _ev_chip(label="混合高度", text=f"{round(blh_m)}m", active=False, tone="muted", gate_note=f"边界层垂直混合高度 BLH；{r_ent}"))

    # adv_press_c context
    r_adv = _ref_reason("adv_press_c")
    if "wind_adv" not in covered["adv_press_c"] and da_adv is not None:
        _add("adv_press_c", "wind_adv", _ev_chip(label="地面风输送", val=da_adv, unit_kind="delta_c_per_h", decimals=2, active=False, tone="muted", gate_note=r_adv))
    if "wspd_anom" not in covered["adv_press_c"] and wspd_anom is not None and abs(wspd_anom) >= 0.5 and active_flags.get("wspd_anom_active"):
        _add("adv_press_c", "wspd_anom", _ev_chip(label="风速异常", text=f"{wspd_anom:+.1f}m/s", active=False, tone="muted", gate_note=r_adv))
    if "ua_adv" not in covered["adv_press_c"] and dt850_c is not None:
        _add("adv_press_c", "ua_adv", _ev_chip(label="高空温变", val=dt850_c, unit_kind="delta_c", decimals=1, active=False, tone="muted", gate_note=f"850hPa 相对早间温变；{r_adv}"))
    if "post_pk_adv" not in covered["adv_press_c"] and post_pk_adv is not None and post_pk_adv >= 0.08:
        _add("adv_press_c", "post_pk_adv", _ev_chip(label="峰后暖平流", val=post_pk_adv, unit_kind="abs_delta_c", decimals=2, active=False, tone="muted", gate_note=r_adv))
    if "dp_syn" not in covered["adv_press_c"] and dp_syn is not None and abs(dp_syn) >= 0.01:
        dp_lbl = "气压平流" if active_flags.get("dp_syn_active") else "气压参考"
        _add("adv_press_c", "dp_syn", _ev_chip(label=dp_lbl, text=f"{dp_syn:+.2f} hPa/h", active=False, tone="muted", gate_note=f"扣潮汐 3h 变压 dP_syn/dt；{r_adv}"))
    if "dtd_dt" not in covered["adv_press_c"] and dtd_dt is not None and abs(dtd_dt) >= 0.05 and active_flags.get("dtd_rise_active"):
        _add("adv_press_c", "dtd_dt", _ev_chip(label="2h露点变", val=dtd_dt, unit_kind="delta_c_per_h", decimals=2, active=False, tone="muted", gate_note=f"2h 暖湿平流露点变化率；{r_adv}"))

    # nowcast_trend_c context
    r_now = _ref_reason("nowcast_trend_c")
    if "cb_tcu" not in covered["nowcast_trend_c"]:
        cb_lbl = "雷暴积雨云" if cb_tcu == "CB" else ("浓积云对流" if cb_tcu == "TCU" else "无对流雷暴")
        _add("nowcast_trend_c", "cb_tcu", _ev_chip(label=cb_lbl, text="", active=False, tone="muted", gate_note=r_now))
    if is_speci:
        _add("nowcast_trend_c", "speci", _ev_chip(label="突发报", text="", active=False, tone="muted", gate_note=f"最新报文为 SPECI 特殊天气报；{r_now}"))
    if tr_sig is not None and abs(tr_sig) >= 0.05:
        _add("nowcast_trend_c", "trend", _ev_chip(label="机场2h趋势", text=f"{tr_sig:+.2f}", active=False, tone="muted", gate_note=f"TREND 临近预报参考读数；{r_now}"))
    _add(
        "nowcast_trend_c",
        "maint",
        _ev_chip(
            label="⚠ 传感器维护告警" if sensor_maint else "传感器正常",
            text="",
            active=False,
            tone="muted",
            gate_note="报文含 $ 或 /// 缺测" if sensor_maint else "报文传感器状态正常",
        ),
    )

    return out


def decompose_exact_mu_lock(
    *,
    artifact: Mapping[str, Any],
    infer_kwargs: Mapping[str, Any],
    infer_res: Mapping[str, Any],
    obs_context: Mapping[str, Any] | None = None,
    include_evidence: bool = True,
) -> dict[str, Any]:
    """Return exact 6-channel °C breakdown, sub-items & gate-conserved evidence closing to `mu_fut_c`.

    Guarantees `c_fut_max_c + sum(t8_channels.values()) == infer_res['mu_fut_c']`
    under all artifact generations (v11..v37.0+, Stage-B v2/v3, Exact ProbMix soft
    season, or legacy parameter interpolation), with zero hardcoded slot retirement.
    """
    ctx = _prepare_phi_and_scalars(artifact, infer_kwargs)
    caps = ctx["caps"]
    mode_doc = ctx["mode_doc"]
    phys_map = mode_doc["physics_by_station_season"]
    st = str(infer_kwargs["station_id"]).strip().upper()
    ev_date = str(infer_kwargs["event_date"])

    kf_st = infer_res.get("kalman_state") if isinstance(infer_res.get("kalman_state"), Mapping) else None
    kf_b_hat = float(kf_st.get("b_hat") or 0.0) if (kf_st is not None and kf_st.get("enabled")) else 0.0

    ss_cfg = artifact.get("stage_a_soft_season") if isinstance(artifact.get("stage_a_soft_season"), Mapping) else None
    pw = phys_map.get(f"{st}:warm")
    pc = phys_map.get(f"{st}:cool")
    req_phys_dim = int(ctx["req_phys_dim"])
    exact_probmix = (
        isinstance(ss_cfg, Mapping)
        and ss_cfg.get("enabled") is True
        and ss_cfg.get("mode") == soft_season.EXACT_PROBMIX_MODE
        and pw is not None
        and pc is not None
        and len(pw) == req_phys_dim
        and len(pc) == req_phys_dim
    )

    w6_cfg = artifact.get("stage_a_ortho_w6_weather") if isinstance(artifact.get("stage_a_ortho_w6_weather"), Mapping) else None
    w6_info = None
    if isinstance(w6_cfg, Mapping) and w6_cfg.get("enabled") is True:
        from . import stage_a_w6_ortho_weather_experts as _w6_wx
        w6_info = _w6_wx.compute_w6_expert_weights_and_state(artifact, infer_kwargs)

    if w6_info is not None:
        from . import stage_a_w6_ortho_weather_experts as _w6_wx
        wb_bg = float((w6_info["bg_m_doc"].get("v34_0_p2_kalman_params") or {}).get("w_beta") or 0.0) if ctx["is_v34_ou_nis"] else 0.0
        wb_wx = float((w6_info["wx_m_doc"].get("v34_0_p2_kalman_params_wx") or {}).get("w_beta") or 0.0) if ctx["is_v34_ou_nis"] else 0.0
        raw_heads = [
            (w6_info["raw_weights"][0], w6_info["p_warm"], wb_bg),
            (w6_info["raw_weights"][1], w6_info["p_cool"], wb_bg),
            (w6_info["raw_weights"][2], w6_info["p_rad"], wb_wx),
            (w6_info["raw_weights"][3], w6_info["p_supp"], wb_wx),
        ]
        act_heads = [(float(wh), vec_h, wbh) for wh, vec_h, wbh in raw_heads if float(wh) > _w6_wx.BOUNDARY_EPS]
        w_tot = sum(wh for wh, _, _ in act_heads)
        decomps = [(wh / w_tot, _decompose_single_head(vec_h, ctx, kf_b_hat, w_beta_override=wbh)) for wh, vec_h, wbh in act_heads]
        comp = {
            k_c: sum(wn * d_h[k_c] for wn, d_h in decomps)
            for k_c in ("rho0", "rho", "b0", "th", "tdev_term", "b0_rem", "yday_term", "kf_term", "pec_term", "slot_terms")
        }
    elif exact_probmix:
        ww = soft_season.compute_soft_warm_weight(
            st,
            ev_date,
            float(infer_kwargs["p0_mu_c"]),
            ss_cfg.get("station_climatology_c") or {},
            decl_k=float(ss_cfg.get("decl_k", soft_season.DEFAULT_DECL_K)),
            therm_k=float(ss_cfg.get("therm_k", soft_season.DEFAULT_THERM_K)),
        )
        wc = 1.0 - ww
        dw = _decompose_single_head(pw, ctx, kf_b_hat)
        dc = _decompose_single_head(pc, ctx, kf_b_hat)
        comp = {
            "rho0": ww * dw["rho0"] + wc * dc["rho0"],
            "rho": ww * dw["rho"] + wc * dc["rho"],
            "b0": ww * dw["b0"] + wc * dc["b0"],
            "th": ww * dw["th"] + wc * dc["th"],
            "tdev_term": ww * dw["tdev_term"] + wc * dc["tdev_term"],
            "b0_rem": ww * dw["b0_rem"] + wc * dc["b0_rem"],
            "yday_term": ww * dw["yday_term"] + wc * dc["yday_term"],
            "kf_term": ww * dw["kf_term"] + wc * dc["kf_term"],
            "pec_term": ww * dw["pec_term"] + wc * dc["pec_term"],
            "slot_terms": ww * dw["slot_terms"] + wc * dc["slot_terms"],
        }
    else:
        if (
            isinstance(ss_cfg, Mapping)
            and ss_cfg.get("enabled") is True
            and pw is not None
            and pc is not None
            and len(pw) == req_phys_dim
            and len(pc) == req_phys_dim
        ):
            ww = soft_season.compute_soft_warm_weight(
                st,
                ev_date,
                float(infer_kwargs["p0_mu_c"]),
                ss_cfg.get("station_climatology_c") or {},
                decl_k=float(ss_cfg.get("decl_k", soft_season.DEFAULT_DECL_K)),
                therm_k=float(ss_cfg.get("therm_k", soft_season.DEFAULT_THERM_K)),
            )
            params_raw = soft_season.interpolate_stage_a_params(pw, pc, ww)
        else:
            cool_flag = seb_p1.is_cool_season(ev_date, st) if caps.is_v9_plus else seb_p1.is_cool_season(ev_date)
            s_key = "cool" if cool_flag else "warm"
            params_raw = phys_map.get(f"{st}:{s_key}") or phys_map.get(f"{st}:all") or mode_doc.get("physics_fleet")
        comp = _decompose_single_head(params_raw, ctx, kf_b_hat)

    catalog = resolve_t8_channel_catalog(artifact)
    channels_raw: dict[str, float] = {k: 0.0 for k in T8_CHANNEL_KEYS}
    subitems: dict[str, list[dict[str, Any]]] = {k: [] for k in T8_CHANNEL_KEYS}

    # Base trajectory terms belong to traj_base_c
    base_traj_items = (
        ("base:tdev", "实况温差留存", comp["tdev_term"]),
        ("base:b0_rem", "站点剩余升温偏置", comp["b0_rem"]),
        ("base:yday", "昨日误差延续", comp["yday_term"]),
        ("base:kf", "日内卡尔曼漂移", comp["kf_term"]),
        ("base:pec", "M4佩克莱修正", comp["pec_term"]),
    )
    warm_total_raw = 0.0
    cool_total_raw = 0.0
    for skey, lbl, val in base_traj_items:
        fval = float(val)
        channels_raw["traj_base_c"] += fval
        if fval > 0.0:
            warm_total_raw += fval
        elif fval < 0.0:
            cool_total_raw += fval
        if abs(fval) >= 0.0005:
            subitems["traj_base_c"].append({"key": skey, "label": lbl, "val": round(fval, 5)})

    slot_terms = comp["slot_terms"]
    for j in range(len(slot_terms)):
        val = float(slot_terms[j])
        ch_key, lbl = catalog.get(j, ("traj_base_c", f"物理槽#{j}"))
        if ch_key not in channels_raw:
            ch_key = "traj_base_c"
        channels_raw[ch_key] += val
        if val > 0.0:
            warm_total_raw += val
        elif val < 0.0:
            cool_total_raw += val
        if abs(val) >= 0.0005:
            subitems[ch_key].append({"key": f"slot:{j}", "label": lbl, "val": round(val, 5)})

    for ch_key in T8_CHANNEL_KEYS:
        subitems[ch_key].sort(key=lambda x: -abs(float(x["val"])))

    t8_channels = {k: round(channels_raw[k], 5) for k in T8_CHANNEL_KEYS}
    mu_reconstructed = float(ctx["cfut"]) + sum(channels_raw.values())
    mu_target = float(infer_res.get("mu_fut_c", mu_reconstructed))
    closure_err_c = abs(mu_reconstructed - mu_target)
    active_flags = resolve_t8_active_flags(artifact)
    t8_evidence = (
        _build_t8_evidence(
            ctx=ctx,
            comp=comp,
            infer_kwargs=infer_kwargs,
            infer_res=infer_res,
            channels_raw=channels_raw,
            subitems=subitems,
            catalog=catalog,
            active_flags=active_flags,
            obs_context=obs_context,
        )
        if include_evidence
        else {k: [] for k in T8_CHANNEL_KEYS}
    )

    return {
        "t8_channels": t8_channels,
        "t8_subitems": subitems,
        "t8_evidence": t8_evidence,
        "t8_warm_total_c": round(warm_total_raw, 5),
        "t8_cool_total_c": round(cool_total_raw, 5),
        "rho_static": float(comp["rho0"]),
        "rho_effective": float(comp["rho"]),
        "mu_reconstructed_c": round(mu_reconstructed, 10),
        "closure_err_c": round(closure_err_c, 10),
        "t8_active_flags": active_flags,
    }
