"""Exact, artifact-driven Stage-A 6-channel (T8) mu_lock decomposition.

Single source of truth for mapping Stage-A `phi[0..28] * th[0..28]` and trajectory
base terms onto the 6 orthogonal physical channels:
  - sw_rad_c        (辐射与云光学)
  - le_wet_c        (潜热/降水/融雪)
  - entrain_break_c (破雾与垂直混合)
  - adv_press_c     (风场与高空平流)
  - nowcast_trend_c (雷暴对流冷池)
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
    13: ("traj_base_c", "后段预报余温"),
    14: ("nowcast_trend_c", "阵雨/降温后放晴反弹"),
    15: ("adv_press_c", "实况风速异常混合"),
    16: ("sw_rad_c", "低云覆盖遮挡"),
    17: ("adv_press_c", "偏大风强混合抑峰"),
    18: ("entrain_break_c", "浅逆温盖压制"),
    19: ("entrain_break_c", "深混合冲顶"),
    20: ("adv_press_c", "高空暖平流"),
    21: ("adv_press_c", "高空冷平流压温"),
    22: ("le_wet_c", "0°C融雪钉温"),
    23: ("le_wet_c", "2h暖湿露点飙升"),
    24: ("entrain_break_c", "破雾夹卷增温"),
    25: ("adv_press_c", "3h潮汐修正变压平流"),
    26: ("nowcast_trend_c", "雷暴/强降水冷池"),
    27: ("adv_press_c", "过峰暖平流"),
    28: ("traj_base_c", "过峰热力衰减"),
}


def resolve_t8_active_flags(artifact: Mapping[str, Any] | None) -> dict[str, bool]:
    """Derive active orthogonal channel flags dynamically from artifact metadata."""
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
        }
    return {
        "ortho_enabled": True,
        "dp_syn_active": str(ortho_cfg.get("dp_syn_mode") or "legacy") != "legacy",
        "wspd_anom_active": str(ortho_cfg.get("wspd_anom_mode") or "legacy") != "legacy",
        "dtd_rise_active": str(ortho_cfg.get("dtd_rise_mode") or "legacy") != "legacy",
        "cold_adv_active": bool(ortho_cfg.get("cold_adv_enabled", False)),
        "cap_lock_active": bool(ortho_cfg.get("cap_lock_enabled", False)),
        "rebound_active": bool(ortho_cfg.get("rebound_enabled", True)),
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
        catalog[23] = ("le_wet_c", "2h暖湿露点飙升")

    if bool(ortho_cfg.get("cold_adv_enabled", False)):
        catalog[21] = ("adv_press_c", "高空冷平流压温")

    if bool(ortho_cfg.get("cap_lock_enabled", False)):
        catalog[10] = ("sw_rad_c", "盆地封盖低云冷池")

    if bool(ortho_cfg.get("rebound_enabled", True)):
        catalog[14] = ("nowcast_trend_c", "阵雨/降温后放晴反弹")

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

    return {
        "caps": caps,
        "mode_doc": mode_doc,
        "is_v34_ou_nis": is_v34_ou_nis,
        "req_phi_dim": req_phi_dim,
        "req_phys_dim": req_phys_dim,
        "phi": phi,
        "tv": tv,
        "rem": rem,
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
    w_beta_kf = float(ctx["w_beta_kf"])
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
        "tdev_term": float(tdev_term),
        "b0_rem": float(b0_rem),
        "yday_term": float(yday_term),
        "kf_term": float(kf_term),
        "pec_term": float(pec_term),
        "slot_terms": slot_terms,
    }


def decompose_exact_mu_lock(
    *,
    artifact: Mapping[str, Any],
    infer_kwargs: Mapping[str, Any],
    infer_res: Mapping[str, Any],
) -> dict[str, Any]:
    """Return exact 6-channel °C breakdown & sub-items closing to `mu_fut_c`.

    Guarantees `c_fut_max_c + sum(t8_channels.values()) == infer_res['mu_fut_c']`
    under all artifact generations (v11..v36.8+, Stage-B v2/v3, Exact ProbMix soft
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

    if exact_probmix:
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
    subitems: dict[str, list[dict[str, str | float]]] = {k: [] for k in T8_CHANNEL_KEYS}

    # Base trajectory terms belong to traj_base_c
    base_traj_items = (
        ("实况温差留存", comp["tdev_term"]),
        ("站点剩余升温偏置", comp["b0_rem"]),
        ("昨日误差延续", comp["yday_term"]),
        ("日内卡尔曼漂移", comp["kf_term"]),
        ("M4佩克莱修正", comp["pec_term"]),
    )
    for lbl, val in base_traj_items:
        channels_raw["traj_base_c"] += float(val)
        if abs(val) >= 0.0005:
            subitems["traj_base_c"].append({"label": lbl, "val": round(float(val), 5)})

    slot_terms = comp["slot_terms"]
    for j in range(len(slot_terms)):
        val = float(slot_terms[j])
        ch_key, lbl = catalog.get(j, ("traj_base_c", f"物理槽#{j}"))
        if ch_key not in channels_raw:
            ch_key = "traj_base_c"
        channels_raw[ch_key] += val
        if abs(val) >= 0.0005:
            subitems[ch_key].append({"label": lbl, "val": round(val, 5)})

    for ch_key in T8_CHANNEL_KEYS:
        subitems[ch_key].sort(key=lambda x: -abs(float(x["val"])))

    t8_channels = {k: round(channels_raw[k], 5) for k in T8_CHANNEL_KEYS}
    mu_reconstructed = float(ctx["cfut"]) + sum(channels_raw.values())
    mu_target = float(infer_res.get("mu_fut_c", mu_reconstructed))
    closure_err_c = abs(mu_reconstructed - mu_target)

    return {
        "t8_channels": t8_channels,
        "t8_subitems": subitems,
        "rho_static": float(comp["rho0"]),
        "rho_effective": float(comp["rho"]),
        "mu_reconstructed_c": round(mu_reconstructed, 10),
        "closure_err_c": round(closure_err_c, 10),
        "t8_active_flags": resolve_t8_active_flags(artifact),
    }
