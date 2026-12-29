"""Build the local read-only SEB-BSM station board from committed P1 receipts."""
from bisect import bisect_left
from contextlib import closing
from datetime import datetime, timedelta, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import signal
import shutil
import tempfile
import time
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo

from scipy.special import expit

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target import seb_t8_ledger as t8_ledger
from bayes_basket_target import strategy_lanes
from bayes_basket_target.awc_meteorology import (
    decode_full_metar_16cat,
    extract_canonical_report_temperature,
    summarize_settling_temperature_trajectory,
)
from bayes_basket_target.forecast_upper_air_asof import resolve_upper_air_hourly_as_of
from bayes_basket_target.metar_precision import (
    REMARK_RESOLUTION_C,
    WHOLE_DEGREE_RESOLUTION_C,
)
from bayes_basket_target.metar_trajectory import (
    hard_bound_excluded_buckets,
    quantization_safe_hard_bound_c,
)
from bayes_basket_target.mos_prefix_acceptance import (
    decode_metar_physics,
    hourly_axis,
    match_hours,
    report_settles,
)
from bayes_basket_target.seb_bsm.l2_swr import load_station_l2_swr, maybe_refresh_l2_once
from bayes_basket_target.seb_bsm.upper_air import fetch_or_load_upper_air
from scripts import replay_seb_bsm as model

OUT = model.ROOT / "tmp/seb_bsm_board.json"
YESTERDAY_OUT = model.ROOT / "tmp/seb_bsm_yesterday.json"
EVIDENCE = model.ROOT / "data/mos_bayes_production/evidence"
SEB_CONFIG_PATH = model.ROOT / "config/trading/seb_bayes_p1_v1.json"
MOS_PROD_CONFIG_PATH = model.ROOT / "config/trading/mos_bayes_production_v1.json"


def _active_seb_config() -> tuple[Path, str, str]:
    """Resolve the active live SEB artifact path, posterior version, and SHA-256.

    Prefers the live runtime config (`mos_bayes_production_v1.json`, referenced by
    `live_runtime_config_path`) so co-existing hot-upgrades (e.g. v36 -> v36.1 -> v36.2)
    stay 100% aligned with production P1 without waiting on shadow config updates.
    """
    seb_cfg: dict[str, Any] = {}
    try:
        seb_cfg = model.bounded_json(SEB_CONFIG_PATH)
    except Exception:
        seb_cfg = {}

    live_rel = str(seb_cfg.get("live_runtime_config_path") or "").strip()
    live_cfg_path = (
        (Path(live_rel) if Path(live_rel).is_absolute() else (model.ROOT / live_rel))
        if live_rel
        else MOS_PROD_CONFIG_PATH
    )
    try:
        if live_cfg_path.is_file():
            live_cfg = model.bounded_json(live_cfg_path)
            rel = str(live_cfg.get("seb_artifact_path") or "").strip()
            ver = str(live_cfg.get("posterior_version") or seb_cfg.get("posterior_version") or "").strip()
            sha = str(live_cfg.get("seb_artifact_content_sha256") or "").strip()
            if rel and ver:
                p = Path(rel)
                resolved = p if p.is_absolute() else (model.ROOT / p)
                if resolved.is_file():
                    return resolved, ver, sha
    except Exception:
        pass

    try:
        rel = str(seb_cfg.get("artifact_path") or "").strip()
        ver = str(seb_cfg.get("posterior_version") or "").strip()
        sha = str(seb_cfg.get("artifact_content_sha256") or "").strip()
        if rel and ver:
            p = Path(rel)
            return (p if p.is_absolute() else (model.ROOT / p)), ver, sha
    except Exception:
        pass
    return model.ROOT / "config/artifacts/p0_seb_bayes_v9.json", "p0_seb_bayes_v9", ""


SEB_V9_ARTIFACT, ENGINE_VERSION, ENGINE_ARTIFACT_SHA256 = _active_seb_config()
SCHEMA = "seb_bsm_board_v2"
_BOARD_VERSIONS_SQL = ", ".join(
    f"'{v}'" for v in (*reversed(seb_p1.SUPPORTED_POSTERIOR_VERSIONS), "p0_mos_bayes_v10")
)
LATEST = f"""SELECT checkpoint_id, content_sha256, decision_at_utc, created_at, settlement_timezone, posterior_version
FROM basket_probability_envelope INDEXED BY basket_probability_envelope_publisher_scope_idx
WHERE station_id=? AND event_date=? AND stage='P1' AND state='COMMITTED'
AND posterior_version IN ({_BOARD_VERSIONS_SQL}) AND decision_at_utc<=? AND created_at<=?
ORDER BY decision_at_utc DESC, checkpoint_id DESC LIMIT 1"""


@lru_cache(maxsize=1)
def _base_seb_v3_artifact() -> dict:
    return seb_p1.validate_artifact(model.bounded_json(SEB_V9_ARTIFACT))


def _seb_v3_artifact() -> dict:
    from bayes_basket_target import stage_b_runtime as _sb_rt

    overlaid, _ = _sb_rt.maybe_overlay_active_stage_b(_base_seb_v3_artifact())
    return overlaid


T8_CHANNEL_INDICES: dict[str, tuple[int, ...]] = {
    "sw_rad_c": (0, 1, 3, 11, 16),          # 辐射与云光学: 卫星短波持久/实时、纯地面视障、纯2h低云消散、低云覆盖（v18 退役槽 2）
    "le_wet_c": (4, 9, 22),                 # 潜热/降水/干湿与0°C融雪钉: 纯累计雨占比、露点差Bowen、融雪相变（v15 退役槽 17）
    "entrain_break_c": (18, 19, 24),        # 破雾夹卷与边界层混合: 浅逆温盖、深混合冲顶、v19原子破盖（v19 退役盘前槽 21）
    "adv_press_c": (5, 6, 20, 27),          # 风场与高空平流: 向岸海湖风、焚风暖风、高空平流、v12过峰暖平流（v15 退役 23、v18 退役 25）
    "nowcast_trend_c": (26,),               # 对流冷池预警: v19纯雷暴CB/SPECI强降水冷池（<=0，退役TREND）
    "traj_base_c": (7, 8, 12, 13, 28),      # 热力初值与轨迹/过峰锁顶 (+ rho*t_dev_eff + b0*rem + th[8]*yday*(1-rho)；v15退役15、v19退役10/14)
}


T8_SLOT_LABELS: dict[int, str] = {
    0: "持久辐射异常",
    1: "实时短波异常",
    3: "雾霾视障遮光",
    4: "日间降水吸热",
    5: "海/湖风降温",
    6: "焚风下坡增温",
    7: "升温斜率异常",
    8: "昨日误差项",
    9: "干热鲍文增温",
    11: "2h低云消散",
    12: "过峰回落压温",
    13: "后段预报余温",
    16: "低云覆盖遮挡",
    18: "浅逆温盖压制",
    19: "深混合冲顶",
    20: "高空冷暖平流",
    22: "0°C融雪钉温",
    24: "破雾夹卷增温",
    26: "雷暴/强降水冷池",
    27: "过峰暖平流",
    28: "过峰热力衰减",
}


def _compute_t8_subitems(
    *,
    phi: list[float] | tuple[float, ...],
    th: list[float] | tuple[float, ...],
    rho_eff: float,
    t_dev_eff: float,
    yday_err_c: float,
    b0_rem_c: float = 0.0,
    kalman_ou_shift_c: float = 0.0,
    yday_h1_adj_c: float = 0.0,
) -> dict[str, list[dict[str, str | float]]]:
    """Exact per-channel sub-item °C breakdown closing to ``sum == t8_channels[ch]``."""
    n_p = min(len(phi), len(th))
    yd = max(-4.0, min(4.0, float(yday_err_c)))
    th8 = float(th[8]) if len(th) > 8 else 0.0
    assigned = {j for idxs in T8_CHANNEL_INDICES.values() for j in idxs}
    unassigned = tuple(j for j in range(n_p) if j not in assigned)

    out: dict[str, list[dict[str, str | float]]] = {}
    for ch_key, idxs in T8_CHANNEL_INDICES.items():
        items: list[dict[str, str | float]] = []
        if ch_key == "traj_base_c":
            for lbl, val in (
                ("实况温差留存", float(rho_eff) * float(t_dev_eff)),
                ("站点剩余升温偏置", float(b0_rem_c)),
                ("昨日误差延续", th8 * (yd * (1.0 - float(rho_eff))) + float(yday_h1_adj_c)),
                ("日内卡尔曼漂移", float(kalman_ou_shift_c)),
            ):
                if abs(val) >= 0.0005:
                    items.append({"label": lbl, "val": round(val, 5)})
        for j in idxs:
            if j < n_p:
                val = float(phi[j]) * float(th[j])
                if abs(val) >= 0.0005:
                    items.append({"label": T8_SLOT_LABELS.get(j, f"物理槽#{j}"), "val": round(val, 5)})
        if ch_key == "traj_base_c":
            rem_un = float(sum((float(phi[j]) * float(th[j]) for j in unassigned), 0.0))
            if abs(rem_un) >= 0.0005:
                items.append({"label": "其他轨迹项", "val": round(rem_un, 5)})
        items.sort(key=lambda x: -abs(float(x["val"])))
        out[ch_key] = items
    return out


def _compute_t8_channels(
    *,
    phi: list[float] | tuple[float, ...],
    th: list[float] | tuple[float, ...],
    rho_eff: float,
    t_dev_eff: float,
    yday_err_c: float,
    b0_rem_c: float = 0.0,
    kalman_ou_shift_c: float = 0.0,
    yday_h1_adj_c: float = 0.0,
) -> dict[str, float]:
    """Exact T8 Stage-A 6-channel orthogonal °C decomposition closing to ``c_fut_max_c + sum == mu_lock_c``."""
    n_p = min(len(phi), len(th))
    yd = max(-4.0, min(4.0, float(yday_err_c)))

    def _dot(idxs: tuple[int, ...]) -> float:
        return float(sum((float(phi[j]) * float(th[j]) for j in idxs if j < n_p), 0.0))

    sw_c = _dot(T8_CHANNEL_INDICES["sw_rad_c"])
    le_c = _dot(T8_CHANNEL_INDICES["le_wet_c"])
    ent_c = _dot(T8_CHANNEL_INDICES["entrain_break_c"])
    adv_c = _dot(T8_CHANNEL_INDICES["adv_press_c"])
    now_c = _dot(T8_CHANNEL_INDICES["nowcast_trend_c"])
    th8 = float(th[8]) if len(th) > 8 else 0.0
    # Retired slots (v15: 15/17/23, frozen to zero in place) belong to no channel; anything a legacy
    # artifact still carries there folds into the trajectory base so the waterfall always closes.
    assigned = {j for idxs in T8_CHANNEL_INDICES.values() for j in idxs}
    unassigned = tuple(j for j in range(n_p) if j not in assigned)
    traj_c = (
        float(rho_eff) * float(t_dev_eff)
        + float(b0_rem_c)
        + th8 * (yd * (1.0 - float(rho_eff)))
        + float(yday_h1_adj_c)
        + float(kalman_ou_shift_c)
        + _dot(T8_CHANNEL_INDICES["traj_base_c"])
        + _dot(unassigned)
    )
    return {
        "sw_rad_c": round(sw_c, 5),
        "le_wet_c": round(le_c, 5),
        "entrain_break_c": round(ent_c, 5),
        "adv_press_c": round(adv_c, 5),
        "nowcast_trend_c": round(now_c, 5),
        "traj_base_c": round(traj_c, 5),
    }


def _decode_rep_16cat(rep: dict, raw_map: dict) -> tuple[dict, str | None]:
    raw_t = rep.get("raw_text") or (raw_map.get(rep.get("observation_id")) if isinstance(raw_map, dict) else None)
    raw_str = str(raw_t) if isinstance(raw_t, str) and raw_t.strip() else None
    f16 = rep.get("full_metar_16cat")
    if isinstance(f16, dict) and f16.get("valid") is True:
        return f16, raw_str
    if raw_str:
        try:
            dec = decode_full_metar_16cat(raw_str)
            if isinstance(dec, dict) and dec.get("valid") is True:
                return dec, raw_str
        except Exception:
            pass
    return {}, raw_str


def _posterior_quantile_c(probs: list[float], geom: dict, q: float) -> float:
    total = sum(probs)
    if total <= 0.0:
        return 0.0
    cdf = 0.0
    for p, lo, hi in zip(probs, geom["slo"], geom["shi"]):
        pn = float(p) / total
        if cdf + pn >= q:
            frac = (q - cdf) / max(pn, 1e-12)
            return float(lo + min(max(frac, 0.0), 1.0) * (hi - lo))
        cdf += pn
    return float(geom["shi"][-1])


def _compute_stage_a_bsm_fusion(
    *,
    doc: dict,
    inputs: tuple,
    geom: dict,
    conn,
    station: str,
    day: str,
    zone: str,
    effective_cut: str,
    live_extended: bool,
    ua_doc: dict | None,
    timeline: list[dict] | None = None,
    flux_doc: dict | None = None,
    l2_latest: dict | None = None,
    cutoff_hour: float | None = None,
) -> tuple[list[float], dict, dict]:
    """Compute Stage-A x SEB-BSM (p0_seb_bayes_v9) fused posterior, persistence diagnostics,
    and per-frame evolution across ``timeline``.
    """
    env, tmax_fc, shape, fc, merged_rows, raw_map, _, new_proof = inputs
    buckets = list(geom["ordered_buckets"])
    centers = [0.5 * (lo + hi) for lo, hi in zip(geom["slo"], geom["shi"])]
    upd_raw = env.get("lineage", {}).get("mos_bayes_update_json")
    upd = json.loads(upd_raw) if isinstance(upd_raw, str) and upd_raw else {}
    committed_seb = upd.get("seb_bayes_p1") if isinstance(upd.get("seb_bayes_p1"), dict) else {}

    p0_id = env.get("lineage", {}).get("p0_root_checkpoint_id") or upd.get("root_checkpoint_id")
    p0_row = conn.execute(
        "SELECT probabilities_json FROM basket_probability_envelope WHERE checkpoint_id=? LIMIT 1",
        (p0_id,),
    ).fetchone() if p0_id else None
    if p0_row is not None and p0_row[0]:
        p0_map = json.loads(p0_row[0])
        prior_p0 = [float(p0_map[b]) for b in buckets]
    else:
        prior_p0 = [float(v) for v in (upd.get("math_receipt", {}).get("masked_prior") or [1.0 / len(buckets)] * len(buckets))]

    tz = ZoneInfo(zone)
    axis = hourly_axis(day, zone)
    prefix_doc = doc.get("source", {}).get("prefix") or {}
    swobs_by_hour: dict[int, float] = {}
    for hk, hv in (prefix_doc.get("swr_evidence") or {}).items():
        if isinstance(hv, dict) and hv.get("value") is not None:
            swobs_by_hour[int(hk)] = float(hv["value"])

    ua_series, ua_rec = resolve_upper_air_hourly_as_of(
        conn, station_id=station, local_date=day, cutoff_utc=effective_cut
    )
    if ua_rec.get("state") != "RESOLVED" or ua_series is None:
        ua_hourly = (ua_doc or {}).get("hourly")
        if isinstance(ua_hourly, dict):
            ua_series = ua_hourly

    yday_ua_series = None
    try:
        yday_day = (datetime.strptime(day, "%Y-%m-%d").date() - timedelta(days=1)).isoformat()
        _yday_ua, _yday_rec = resolve_upper_air_hourly_as_of(
            conn, station_id=station, local_date=yday_day, cutoff_utc=effective_cut
        )
        if _yday_rec.get("state") == "RESOLVED" and _yday_ua is not None:
            yday_ua_series = _yday_ua
    except Exception:
        yday_ua_series = None

    prev_seb_state = prefix_doc.get("seb_physical_state") or {}
    yday_err_c = float(prev_seb_state.get("yday_err_c", 0.0) or 0.0)
    c_nat_24h = [float(tmax_fc) + float(v) for v in shape["shape_c_24"]]
    spread_24 = shape.get("shape_spread_c_24") or [0.5] * 24
    ev_mode = str(env.get("lineage", {}).get("mos_bayes_evidence_mode") or "METAR_ONLY_NO_SAT")
    seb_mode = "METAR_ONLY_NO_SAT" if ev_mode == "METAR_ONLY_NO_SAT" else "FULL_SAT"
    metar_only = seb_mode == "METAR_ONLY_NO_SAT"
    p0_mu_c = float(upd.get("forecast_tmax_c", max(c_nat_24h)))
    hard_bound_c = float(new_proof["hard_bound_c"])
    final_excluded_buckets = list(new_proof.get("excluded_buckets") or [])
    final_excluded_indices = [buckets.index(b) for b in final_excluded_buckets if b in buckets]

    art = _seb_v3_artifact()
    caps = seb_p1.resolve_schema_capabilities(art)
    art_schema = caps.schema
    req_phys_dim, req_phi_dim, _, _ = seb_p1._artifact_dims(art_schema)
    is_v9_art = caps.version_num == 9
    is_v24_art = caps.is_v24_plus
    is_v23_art = caps.is_v23_plus
    is_v22_art = caps.is_v22_plus
    is_v21_art = caps.is_v21_plus
    is_v14_art = caps.is_v14_plus
    is_v15_art = caps.version_num in (15, 16, 17)
    is_v18_art = caps.version_num == 18
    is_v19_art = caps.version_num in (19, 20, 21)
    is_v12_art = caps.is_v12_plus
    is_v11_art = caps.is_v11_plus
    continuous_obs_clock = bool(art.get("continuous_obs_clock", False))
    is_v34_ou_nis = (
        seb_p1.resolve_mode_stage_a_physics_schema(art, seb_mode)
        == seb_p1.STAGE_A_PHYSICS_SCHEMA_V34
    )
    mode_doc = art["modes"][seb_mode]
    v34_p2_params = (
        mode_doc.get("v34_0_p2_kalman_params")
        if isinstance(mode_doc.get("v34_0_p2_kalman_params"), dict)
        else (art.get("v34_0_p2_kalman_params") if isinstance(art.get("v34_0_p2_kalman_params"), dict) else {})
    )
    v34_w_beta = float(v34_p2_params.get("w_beta") or 0.0) if is_v34_ou_nis else 0.0
    adv_par_raw = mode_doc.get("adv_mixture_params") if is_v21_art else None
    has_adv_branch = bool(isinstance(adv_par_raw, (list, tuple)) and len(adv_par_raw) == seb_p1.N_ADV_MIXTURE_PARAMS_V21)
    season_key = "cool" if (seb_p1.is_cool_season(day, station) if (is_v9_art or is_v11_art) else seb_p1.is_cool_season(day)) else "warm"
    phys_map = mode_doc["physics_by_station_season"]
    st_up = str(station).strip().upper()
    ss_cfg = art.get("stage_a_soft_season")
    if isinstance(ss_cfg, dict) and ss_cfg.get("enabled") is True:
        from bayes_basket_target import stage_a_v36_2_soft_season as _soft_season
        _pw_ss = phys_map.get(f"{st_up}:warm")
        _pc_ss = phys_map.get(f"{st_up}:cool")
        if _pw_ss is not None and _pc_ss is not None and len(_pw_ss) == req_phys_dim and len(_pc_ss) == req_phys_dim:
            _w_warm_ss = _soft_season.compute_soft_warm_weight(
                st_up,
                day,
                float(p0_mu_c),
                ss_cfg.get("station_climatology_c") or {},
                decl_k=float(ss_cfg.get("decl_k", _soft_season.DEFAULT_DECL_K)),
                therm_k=float(ss_cfg.get("therm_k", _soft_season.DEFAULT_THERM_K)),
            )
            params_raw = _soft_season.interpolate_stage_a_params(_pw_ss, _pc_ss, _w_warm_ss)
        else:
            params_raw = phys_map.get(f"{st_up}:{season_key}") or phys_map.get(f"{st_up}:all") or mode_doc.get("physics_fleet")
    else:
        params_raw = phys_map.get(f"{st_up}:{season_key}") or phys_map.get(f"{st_up}:all") or mode_doc.get("physics_fleet")
    a0, a1, a2 = float(params_raw[0]), float(params_raw[1]), float(params_raw[2])
    th_params = [float(v) for v in params_raw[4 : 4 + req_phi_dim]]

    enriched_rows: list[dict] = []
    for rep in merged_rows:
        f16_r, raw_r = _decode_rep_16cat(rep, raw_map)
        if ("full_metar_16cat" in rep and rep["full_metar_16cat"]) and ("raw_text" in rep or raw_r is None):
            enriched_rows.append(rep)
        else:
            rec_copy = dict(rep)
            if raw_r is not None and not rec_copy.get("raw_text"):
                rec_copy["raw_text"] = raw_r
            if f16_r:
                rec_copy["full_metar_16cat"] = f16_r
            enriched_rows.append(rec_copy)

    cut_dt_final = model.instant(effective_cut)
    cut_local_hour_final = max(0, min(23, int(cut_dt_final.astimezone(tz).hour)))
    tl_list = timeline if isinstance(timeline, list) else []

    last_state: dict = {}
    last_res: dict = {}
    last_rho_0 = 0.5
    last_rho_eff = 0.5
    last_feats = [0.0] * seb_p1.N_RHO_GEARBOX_FEATS
    last_channels: dict[str, float] = {k: 0.0 for k in t8_ledger.T8_CHANNEL_KEYS}
    last_subitems: dict[str, list[dict[str, Any]]] = {k: [] for k in t8_ledger.T8_CHANNEL_KEYS}
    last_evidence: dict[str, list[dict[str, Any]]] = {k: [] for k in t8_ledger.T8_CHANNEL_KEYS}
    last_warm_total_c = 0.0
    last_cool_total_c = 0.0
    last_active_flags: dict[str, Any] = t8_ledger.resolve_t8_active_flags(art)
    last_f16: dict = {}
    last_raw_text: str | None = None
    last_act = 0.0

    _legacy_ua_fb_board: dict[str, Any] | None = None
    if caps.is_v31_plus and isinstance(ua_series, dict):
        try:
            _blh_arr = ua_series.get("blh_m") or ()
            _t925_arr = ua_series.get("t925_c") or ()
            _t850_arr = ua_series.get("t850_c") or ()
            _t700_arr = ua_series.get("t700_c") or ()
            _day_idxs = [
                k for k in range(9, min(19, len(_blh_arr)))
                if _blh_arr[k] is not None and math.isfinite(float(_blh_arr[k]))
            ]
            if _day_idxs:
                _k_pk = max(_day_idxs, key=lambda k: float(_blh_arr[k]))
                if _k_pk < len(_t925_arr) and _k_pk < len(_t850_arr) and _k_pk < len(_t700_arr):
                    _legacy_ua_fb_board = {
                        "blh_pk_m": _blh_arr[_k_pk],
                        "t925_c": _t925_arr[_k_pk],
                        "t850_c": _t850_arr[_k_pk],
                        "t700_c": _t700_arr[_k_pk],
                    }
        except Exception:
            _legacy_ua_fb_board = None

    def _query_board_gfs_profile(cut_dt: datetime) -> dict[str, Any] | None:
        if not caps.is_v31_plus:
            return None
        try:
            from bayes_basket_target.gfs025_upper_air_live_stream import query_asof_upper_air_profile
            _gfs_prof = query_asof_upper_air_profile(
                station_id=station,
                local_date=day,
                decision_utc=cut_dt,
                settlement_timezone=zone,
                legacy_fallback=_legacy_ua_fb_board,
            )
            return {
                "state": _gfs_prof.state,
                "g_deep": _gfs_prof.g_deep,
                "blh_pk_m": _gfs_prof.blh_pk_m,
                "dtdz_k_per_km": _gfs_prof.dtdz_k_per_km,
                "t925_c": getattr(_gfs_prof, "t925_c", None),
                "t850_c": getattr(_gfs_prof, "t850_c", None),
                "t700_c": getattr(_gfs_prof, "t700_c", None),
            }
        except Exception:
            return None

    _sat_lag_minutes = 26.0 if str(station).upper() in {"OEJN", "LLBG"} else 20.0
    _ub_map_board = {bk: geom["bucket_intervals_c"][bk][1] for bk in buckets}

    n_rows = len(enriched_rows)
    for idx, rep in enumerate(enriched_rows):
        is_last = idx == (n_rows - 1)
        rows_p = enriched_rows[: idx + 1]
        rep_local_h = max(0, min(23, int(rep["valid_at"].astimezone(tz).hour)))
        match_cap_h = cut_local_hour_final if is_last else rep_local_h
        matched_all = match_hours(rows_p, axis, match_cap_h)
        if matched_all:
            hour_i = max(matched_all)
            matched_i = {h: r for h, r in matched_all.items() if h <= hour_i}
        else:
            hour_i = rep_local_h
            matched_i = {hour_i: rep}
        latest_local_h_i = seb_p1.resolve_obs_local_hour(
            hour_i,
            axis[hour_i],
            rep,
            continuous_obs_clock=continuous_obs_clock,
        )
        frame_cut_dt = (
            cut_dt_final
            if is_last
            else max(axis[hour_i], rep["valid_at"], rep.get("source_available_at") or rep["valid_at"])
        )
        as_of_local_h_i = (
            float(hour_i) + max(
                0.0,
                min(0.92, (frame_cut_dt - axis[hour_i]).total_seconds() / 3600.0 - 0.133333),
            )
            if not continuous_obs_clock
            else None
        )
        traj_i = summarize_settling_temperature_trajectory(
            rows_p,
            ref_time=None if continuous_obs_clock else axis[hour_i],
        )
        rmax_obs_i = float(traj_i["running_max_c"])
        cool_i = float(traj_i["cooling_from_peak_c"])
        cool_unc_i = float(traj_i["cooling_uncertainty_c"])
        hrs_since_i = float(traj_i["hours_since_peak"])
        shape_spread_i = float(spread_24[hour_i])
        swobs_i = (
            swobs_by_hour
            if is_last
            else {
                hk: hv
                for hk, hv in swobs_by_hour.items()
                if hk <= hour_i
                and 0 <= hk < len(axis)
                and frame_cut_dt >= (axis[hk] + timedelta(minutes=_sat_lag_minutes))
            }
        )
        if is_last:
            rmax_eff_i = float(hard_bound_c)
            ex_idx_i = final_excluded_indices
        else:
            peak_res_i = REMARK_RESOLUTION_C if bool(traj_i.get("peak_is_subdegree")) else WHOLE_DEGREE_RESOLUTION_C
            hb_i = float(quantization_safe_hard_bound_c(rmax_obs_i, _ub_map_board, resolution_c=peak_res_i))
            rmax_eff_i = hb_i
            ex_names_i = set(hard_bound_excluded_buckets(buckets, _ub_map_board, hb_i))
            ex_idx_i = [bi for bi, bk in enumerate(buckets) if bk in ex_names_i]

        gfs_ua_profile_i = _query_board_gfs_profile(frame_cut_dt)

        use_committed_seb_state = (
            is_last
            and not live_extended
            and env.get("posterior_version") == ENGINE_VERSION
            and isinstance(prev_seb_state, dict)
            and prev_seb_state.get("schema") == "seb_live_physical_state_v1"
            and (
                not caps.is_v29_plus
                or str(prev_seb_state.get("feature_profile") or "") == caps.feature_profile
            )
        )
        if use_committed_seb_state:
            st_i = dict(prev_seb_state)
            if st_i.get("dtr_fc_c") is None and len(c_nat_24h) == 24:
                _c24_b = np.asarray(c_nat_24h, dtype=float)
                if np.isfinite(_c24_b).all():
                    st_i["dtr_fc_c"] = round(max(0.0, float(np.max(_c24_b) - np.min(_c24_b))), 5)
        else:
            st_i = seb_p1.build_live_seb_state(
                station_id=station,
                event_date=day,
                tz_name=zone,
                hour=hour_i,
                c_nat_24h=c_nat_24h,
                matched_reports=matched_i,
                forecast_by_hour=fc,
                swobs_by_hour=swobs_i,
                running_max_c=rmax_obs_i,
                cooling_from_peak_c=cool_i,
                hours_since_peak=hrs_since_i,
                yday_err_c=yday_err_c,
                shape_spread_c=shape_spread_i,
                upper_air_24h=ua_series,
                yday_upper_air_24h=yday_ua_series,
                latest_report=rep,
                latest_local_hour=latest_local_h_i,
                as_of_local_hour=as_of_local_h_i,
                all_settling_reports=rows_p,
                cooling_uncertainty_c=cool_unc_i,
                continuous_obs_clock=continuous_obs_clock,
                feature_profile=caps.feature_profile,
                gfs_upper_air_profile=gfs_ua_profile_i,
                _include_gear_history=False,
            )
            _obs_utc_board = (
                rep.get("valid_at")
                if (isinstance(rep, dict) and isinstance(rep.get("valid_at"), datetime))
                else frame_cut_dt
            )
            try:
                from bayes_basket_target import sat_kt_ring_store as _kt_ring_store_board
                _kt_ring_store_board.hydrate_v37_1_live_state_ro_safe(
                    st_i,
                    station_id=station,
                    obs_utc=_obs_utc_board,
                )
            except Exception:
                pass
            try:
                from bayes_basket_target import fast4_nwp_live_lookup as _fast4_nwp_board
                _fast4_nwp_board.hydrate_v37_2_live_state_ro_safe(
                    st_i,
                    station_id=station,
                    target_local_date=str(day),
                    obs_utc=_obs_utc_board,
                    timezone_name=str(zone),
                    rmax_c=rmax_obs_i,
                    reports=rows_p,
                    fast4_mode="fut",
                )
            except Exception:
                pass
        infer_kw_i = seb_p1.build_canonical_infer_kwargs(
            artifact=art,
            station_id=station,
            event_date=day,
            evidence_mode=seb_mode,
            ordered_buckets=buckets,
            bucket_intervals_c=geom["bucket_intervals_c"],
            prior_p0=prior_p0,
            p0_mu_c=p0_mu_c,
            excluded_indices=ex_idx_i,
            seb_state=st_i,
            rmax_c=rmax_eff_i,
            cool_from_peak_c=cool_i,
            hours_since_peak=hrs_since_i,
        )
        cool_used_i = float(infer_kw_i["cool_from_peak_c"])
        hrs_used_i = float(infer_kw_i["hours_since_peak"])
        res_i = seb_p1.infer(**infer_kw_i)
        tau_i = max(0.0, min(1.0, float(infer_kw_i["tau"])))
        tau_orig_i = max(0.0, min(1.0, float(st_i["tau"])))
        rem_i = 1.0 - tau_i
        act_i = (0.15 + 0.85 * min(1.0, tau_i / 0.18)) * rem_i
        act_orig_i = (0.15 + 0.85 * min(1.0, tau_orig_i / 0.18)) * (1.0 - tau_orig_i) if is_v12_art else act_i
        is_int_i = bool(st_i["is_integer_metar"])
        td_i = float(st_i["t_dev_c"])
        td_01_i = st_i.get("t_dev_01_c")
        td_used_i = float(infer_kw_i["t_dev_c"])
        tv_reb_i = tau_orig_i if is_v12_art else tau_i
        if is_v24_art or (is_v22_art and not metar_only):
            t_dev_eff_i = td_used_i + seb_p1.compute_v22_midday_rebound_c(
                tau_orig=tv_reb_i, cool=cool_used_i, hrs=hrs_used_i, is_integer_metar=is_int_i
            )
        else:
            t_dev_eff_i = td_used_i + (
                0.65 * cool_used_i
                if ((is_v11_art or is_int_i) and 0.35 <= tv_reb_i < 0.78 and 0.0 < cool_used_i <= 1.05 and hrs_used_i <= 1.5)
                else 0.0
            )
        m16_ch_i = st_i.get("metar_16cat_channels") if isinstance(st_i.get("metar_16cat_channels"), dict) else {}
        f16_i = rep.get("full_metar_16cat") if isinstance(rep.get("full_metar_16cat"), dict) else {}
        phi27_i = st_i.get("phi_27") or ()
        z_brk_i = max(-2.0, min(2.5, float(phi27_i[24]) / max(act_orig_i, 1e-4))) if len(phi27_i) > 24 else 0.0
        cbase_i = f16_i.get("ceiling_ft") if f16_i.get("ceiling_ft") is not None else f16_i.get("lowest_base_ft")
        cb_i = "CB" if (f16_i.get("has_cb") or f16_i.get("has_thunder")) else ("TCU" if f16_i.get("has_tcu") else "")
        maint_i = bool(f16_i.get("sensor_maint_dollar")) or ("///" in str(rep.get("raw_text") or ""))
        obs_ctx_i: dict[str, Any] | None = None
        if is_last:
            last_tl_row = tl_list[idx] if (idx < len(tl_list) and isinstance(tl_list[idx], dict)) else (tl_list[-1] if tl_list else {})
            dt850_last = None
            if isinstance(last_tl_row, dict) and last_tl_row.get("t850") is not None:
                b8 = next((x for x in tl_list if isinstance(x, dict) and (x.get("h") or 0) >= 8 and x.get("t850") is not None), None)
                if b8 is None:
                    b8 = next((x for x in tl_list if isinstance(x, dict) and x.get("t850") is not None), None)
                if b8 is not None and b8.get("t850") is not None:
                    dt850_last = float(last_tl_row["t850"]) - float(b8["t850"])
            obs_ctx_i = {
                "flux": flux_doc or {},
                "f16": f16_i,
                "m16": m16_ch_i,
                "l2_latest": l2_latest,
                "cutoff_hour": cutoff_hour,
                "mode_label": ev_mode,
                "t_obs_c": f16_i.get("temp_c") if f16_i.get("temp_c") is not None else (last_tl_row.get("t") if isinstance(last_tl_row, dict) else st_i.get("t_obs_c")),
                "td_obs_c": f16_i.get("dew_c") if f16_i.get("dew_c") is not None else (last_tl_row.get("td") if isinstance(last_tl_row, dict) else None),
                "rmax_c": rmax_obs_i,
                "blh_m": last_tl_row.get("blh") if isinstance(last_tl_row, dict) else None,
                "dt850_c": dt850_last,
                "z_brk": z_brk_i,
                "cloud_base_ft": cbase_i,
                "cb_tcu": cb_i,
                "is_speci": bool(f16_i.get("is_speci")),
                "sensor_maint": maint_i,
                "post_pk_adv": st_i.get("post_pk_adv"),
            }
        # Single-source-of-truth exact mu_lock decomposition (zero hardcoding; covers v36.4..v37.0+ ortho & soft-season).
        t8_dec_i = t8_ledger.decompose_exact_mu_lock(
            artifact=art,
            infer_kwargs=infer_kw_i,
            infer_res=res_i,
            obs_context=obs_ctx_i,
            include_evidence=is_last,
        )
        rho_0_i = float(t8_dec_i["rho_static"])
        rho_eff_i = float(res_i.get("rho_effective", t8_dec_i["rho_effective"]))
        ch_i = t8_dec_i["t8_channels"]
        pi_brk_i = float(res_i.get("mixture_pi_break") or 0.0)
        dmu_brk_i = float(res_i.get("mixture_dmu_break_c") or 0.0)
        mu_brk_i = float(res_i.get("mixture_mu_break_c", res_i.get("mu_fut_c", 0.0)))
        pi_adv_i = float(res_i.get("mixture_pi_adv") or 0.0)
        dmu_adv_i = float(res_i.get("mixture_dmu_adv_c") or 0.0)
        mu_adv_i = float(res_i.get("mixture_mu_adv_c", res_i.get("mu_fut_c", 0.0)))
        sub_t01_i = round(float(f16_i["temp_c"]), 1) if (f16_i.get("is_subdegree") and f16_i.get("temp_c") is not None) else None
        sub_td01_i = round(float(f16_i["dew_c"]), 1) if (f16_i.get("is_subdegree") and f16_i.get("dew_c") is not None) else None
        feats_i = (
            [
                float(x)
                for x in seb_p1.compute_rho_gearbox_features(
                    t_dev_eff_i, st_i["phi_24"], cool_i, metar_only=metar_only
                )
            ]
            if (is_last and caps.is_v8_art)
            else last_feats
        )

        p1_ev_i = float(sum(p * c for p, c in zip(res_i["probabilities_vec"], centers)))
        if idx < len(tl_list) and isinstance(tl_list[idx], dict):
            tl_list[idx].update({
                "timp": round(float(res_i["raw_expected_tmax_c"]), 2),
                "mu_fut": round(float(res_i["mu_fut_c"]), 2),
                "sig_fut": round(float(res_i["sigma_fut_c"]), 2),
                "p1_ev": round(p1_ev_i, 2),
                "tau": round(tau_i, 3),
                "t_dev": round(td_i, 2),
                "rho_0": round(rho_0_i, 4),
                "rho_eff": round(rho_eff_i, 4),
                "g_m4": round(float(res_i.get("m4_convergence_gate") or 0.0), 4),
                "m4_kap": round(float(res_i.get("m4_rho_damp_kappa") or 0.0), 4),
                "w_seb": round(float(res_i["w_seb"]), 3),
                "p_lock": round(float(res_i["p_peak_locked"]), 3),
                "f_rad": round(float(res_i["rad_forcing_c"]), 2),
                "f_wind": round(float(res_i["wind_forcing_c"]), 2),
                "f_ua": round(float(res_i["upper_air_forcing_c"]), 2),
                "f_ent": round(float(res_i.get("entrain_forcing_c", 0.0)), 3),
                "f_prs": round(float(res_i.get("pressure_forcing_c", 0.0)), 3),
                "pi_brk": round(pi_brk_i, 4),
                "dmu_brk": round(dmu_brk_i, 3),
                "mu_brk": round(mu_brk_i, 3),
                "pi_adv": round(pi_adv_i, 4),
                "dmu_adv": round(dmu_adv_i, 3),
                "mu_adv": round(mu_adv_i, 3),
                "ch_sw": round(ch_i["sw_rad_c"], 3),
                "ch_le": round(ch_i["le_wet_c"], 3),
                "ch_ent": round(ch_i["entrain_break_c"], 3),
                "ch_adv": round(ch_i["adv_press_c"], 3),
                "ch_now": round(ch_i["nowcast_trend_c"], 3),
                "ch_traj": round(ch_i["traj_base_c"], 3),
                "t_dev01": round(float(td_01_i), 3) if td_01_i is not None else None,
                "dp_syn": round(float(m16_ch_i.get("dP_syn_dt") or 0.0), 3),
                "gust": round(float(f16_i.get("gust_excess_mps") or 0.0), 2),
                "trend": round(float(f16_i.get("trend_forcing") or 0.0), 2),
                "speci": bool(f16_i.get("is_speci")),
                "cig_ft": int(cbase_i) if cbase_i is not None else None,
                "vis_m": int(round(float(f16_i["vis_m"]))) if f16_i.get("vis_m") is not None else None,
                "cb": cb_i,
                "maint": maint_i,
                "z_brk": round(float(z_brk_i), 2),
                "t01": sub_t01_i,
                "td01": sub_td01_i,
                "cfut": round(float(st_i["c_fut_max_c"]), 3),
            })

        if is_last:
            last_state = st_i
            last_res = res_i
            last_rho_0 = rho_0_i
            last_rho_eff = rho_eff_i
            last_feats = feats_i
            last_channels = ch_i
            last_subitems = t8_dec_i["t8_subitems"]
            last_evidence = t8_dec_i["t8_evidence"]
            last_warm_total_c = float(t8_dec_i["t8_warm_total_c"])
            last_cool_total_c = float(t8_dec_i["t8_cool_total_c"])
            last_active_flags = t8_dec_i["t8_active_flags"]
            last_f16 = f16_i
            last_raw_text = rep.get("raw_text")
            last_act = act_i

    if not live_extended and env.get("posterior_version") == ENGINE_VERSION:
        probs = [float(env["probabilities"][b]) for b in buckets]
        eff_seb_doc = committed_seb if committed_seb else last_res
    else:
        probs = [float(v) for v in last_res["probabilities_vec"]]
        eff_seb_doc = last_res

    mu_lk_last = float(last_res.get("mixture_mu_lock_c", last_res.get("mu_fut_c", p0_mu_c)))
    dmu_bk_last = float(last_res.get("mixture_dmu_break_c") or 0.0)
    mu_bk_last = float(last_res.get("mixture_mu_break_c", mu_lk_last + dmu_bk_last))
    pi_bk_last = float(last_res.get("mixture_pi_break") or 0.0)
    dmu_adv_last = float(last_res.get("mixture_dmu_adv_c") or 0.0)
    mu_adv_last = float(last_res.get("mixture_mu_adv_c", mu_lk_last + dmu_adv_last))
    pi_adv_last = float(last_res.get("mixture_pi_adv") or 0.0)
    w_lk_last = max(0.0, 1.0 - pi_bk_last - pi_adv_last)
    w_tail_last = float(last_res.get("a2floor_w_tail") or 0.0)
    sig_eff_last = float(last_res.get("sigma_fut_eff_c", last_res.get("sigma_fut_c", 0.5)))
    m16_last = last_state.get("metar_16cat_channels") if isinstance(last_state.get("metar_16cat_channels"), dict) else {}
    phi27_last = last_state.get("phi_27") or ()
    z_brk_last = max(-2.0, min(2.5, float(phi27_last[24]) / max(last_act, 1e-4))) if len(phi27_last) > 24 else 0.0
    cbase_last = last_f16.get("ceiling_ft") if last_f16.get("ceiling_ft") is not None else last_f16.get("lowest_base_ft")
    cb_tcu_last = "CB" if (last_f16.get("has_cb") or last_f16.get("has_thunder")) else ("TCU" if last_f16.get("has_tcu") else "")
    maint_last = bool(last_f16.get("sensor_maint_dollar")) or ("///" in str(last_raw_text or ""))

    stage_a_bsm = {
        "posterior_version": str(last_res.get("posterior_version") or ENGINE_VERSION),
        "evidence_mode": seb_mode,
        "tau": round(float(last_res.get("tau", 0.0)), 4),
        "solar_phase": str(last_res.get("solar_phase") or "growth"),
        "p0_mu_c": round(p0_mu_c, 3),
        "c_fut_max_c": round(float(last_res.get("c_fut_max_c", p0_mu_c)), 5),
        "rmax_c": round(float(last_res.get("rmax_c", 0.0)), 3),
        "t_obs_c": round(float(last_state.get("t_obs_c", 0.0)), 2),
        "t_dev_c": round(float(last_state.get("t_dev_c", 0.0)), 3),
        "t_imp_c": round(float(last_res.get("raw_expected_tmax_c", p0_mu_c)), 3),
        "delta_total_c": round(float(last_res.get("delta_total_c", 0.0)), 3),
        "mu_fut_c": round(float(last_res.get("mu_fut_c", p0_mu_c)), 5),
        "sigma_fut_c": round(float(last_res.get("sigma_fut_c", 0.5)), 3),
        "nu": round(float(last_res.get("nu", 6.0)), 2),
        "w_seb": round(float(last_res.get("w_seb", 0.5)), 4),
        "p_peak_locked": round(float(last_res.get("p_peak_locked", 0.0)), 4),
        "rad_forcing_c": round(float(last_res.get("rad_forcing_c", 0.0)), 3),
        "wind_forcing_c": round(float(last_res.get("wind_forcing_c", 0.0)), 3),
        "upper_air_forcing_c": round(float(last_res.get("upper_air_forcing_c", 0.0)), 3),
        "shallow_inv_forcing_c": round(float(last_res.get("shallow_inv_forcing_c", 0.0)), 3),
        "snow_melt_pin": round(float(last_res.get("snow_melt_pin", 0.0)), 3),
        "yday_err_c": round(float(last_state.get("yday_err_c", 0.0)), 3),
        "shape_spread_c": round(float(last_state.get("shape_spread_c", 0.0)), 3),
        "clim_rem_sd_log": last_res.get("clim_rem_sd_log"),
        "clim_tail_ext": last_res.get("clim_tail_ext"),
        "k_dis_cold_term": last_res.get("k_dis_cold_term"),
        "lam_lin": last_res.get("lam_lin"),
        "mixture_pi_break": last_res.get("mixture_pi_break"),
        "mixture_dmu_break_c": last_res.get("mixture_dmu_break_c"),
        "mixture_mu_lock_c": last_res.get("mixture_mu_lock_c"),
        "mixture_mu_break_c": last_res.get("mixture_mu_break_c"),
        "mixture_pi_adv": last_res.get("mixture_pi_adv"),
        "mixture_dmu_adv_c": last_res.get("mixture_dmu_adv_c"),
        "mixture_mu_adv_c": last_res.get("mixture_mu_adv_c"),
        "a2floor_w_tail": last_res.get("a2floor_w_tail"),
        "a2floor_loc_c": last_res.get("a2floor_loc_c"),
        "a2floor_sigma_c": last_res.get("a2floor_sigma_c"),
        "a2floor_nu": last_res.get("a2floor_nu"),
        "climate_group": last_res.get("climate_group"),
        "rho_static": round(last_rho_0, 4),
        "rho_effective": round(last_rho_eff, 4),
        "m4_convergence_gate": round(float(last_res.get("m4_convergence_gate") or 0.0), 4),
        "m4_rho_damp_kappa": round(float(last_res.get("m4_rho_damp_kappa") or 0.0), 4),
        "peak_hour_local": last_state.get("peak_hour_local"),
        "peak_hour_day_local": last_state.get("peak_hour_day_local"),
        "peak_regime": last_state.get("peak_regime"),
        "hours_to_peak": last_state.get("hours_to_peak"),
        "post_pk_adv": last_state.get("post_pk_adv"),
        "local_hour_now": last_state.get("local_hour_for_tail"),
        "t8_channels": last_channels,
        "t8_subitems": last_subitems,
        "t8_evidence": last_evidence,
        "t8_warm_total_c": last_warm_total_c,
        "t8_cool_total_c": last_cool_total_c,
        "t8_active_flags": last_active_flags,
        "kalman_state": last_res.get("kalman_state"),
        "mixture": {
            "mu_lock_c": round(mu_lk_last, 5),
            "mu_break_c": round(mu_bk_last, 5),
            "dmu_break_c": round(dmu_bk_last, 5),
            "pi_break": round(pi_bk_last, 5),
            "mu_adv_c": round(mu_adv_last, 5),
            "dmu_adv_c": round(dmu_adv_last, 5),
            "pi_adv": round(pi_adv_last, 5),
            "w_lock": round(w_lk_last, 5),
            "w_tail": round(w_tail_last, 5),
            "has_adv_branch": bool(has_adv_branch),
            "sigma_eff_c": round(sig_eff_last, 5),
            "t_dev_01_c": round(float(last_state["t_dev_01_c"]), 4) if last_state.get("t_dev_01_c") is not None else None,
            "is_v11": bool(is_v11_art),
            "is_three_state": bool(is_v21_art),
        },
        "metar_16cat": {
            "matched": bool(m16_last.get("matched")),
            "is_subdegree": bool(last_f16.get("is_subdegree")),
            "temp_01_c": round(float(last_f16["temp_c"]), 1) if last_f16.get("temp_c") is not None else None,
            "dew_01_c": round(float(last_f16["dew_c"]), 1) if last_f16.get("dew_c") is not None else None,
            "dp_syn_hpa_h": round(float(m16_last.get("dP_syn_dt") or 0.0), 3),
            "dtd_dt": round(float(m16_last["dTd_dt"]), 3) if m16_last.get("dTd_dt") is not None else None,
            "gust_excess": round(float(last_f16.get("gust_excess_mps") or 0.0), 2),
            "cloud_base_ft": int(cbase_last) if cbase_last is not None else None,
            "cb_tcu": cb_tcu_last,
            "trend_sig": round(float(last_f16.get("trend_forcing") or 0.0), 3),
            "z_brk": round(float(z_brk_last), 3),
            "sensor_maint": maint_last,
            "is_speci": bool(last_f16.get("is_speci")),
            "phi_entrain": round(float(m16_last.get("phi_entrain") or 0.0), 4),
            "phi_adv_syn": round(float(m16_last.get("phi_adv_syn") or 0.0), 4),
            "phi_now": round(float(m16_last.get("phi_now") or 0.0), 4),
        },
        "s3_pooling": {
            "w_seb": round(float(last_res.get("w_seb", 0.5)), 4),
            "lam_lin": round(float(last_res.get("lam_lin") or 0.0), 4),
            "p_peak_locked": round(float(last_res.get("p_peak_locked", 0.0)), 4),
            "n_params": int(seb_p1.N_POOL_S3_V11 if is_v11_art else seb_p1.N_POOL_PARAMS),
            "n_active_params": int(
                (seb_p1.N_POOL_S3_V11 - len(seb_p1.V23_RETIRED_POOL_SLOTS))
                if is_v23_art
                else (seb_p1.N_POOL_S3_V11 if is_v11_art else seb_p1.N_POOL_PARAMS)
            ),
            "schema": "S3_COND_M1_PRESERVE_P0_11" if is_v11_art else "LEGACY_STAGE_B",
            "prior_p0": [round(float(v), 6) for v in prior_p0],
        },
        "gear_features": {
            "sun_burn_cold": round(last_feats[0], 4),
            "sun_clear": round(last_feats[1], 4),
            "cloud_wet_cap": round(last_feats[2], 4),
            "adv_wind": round(last_feats[3], 4),
            "slope_align": round(last_feats[4], 4),
            "post_cool": round(last_feats[5], 4),
        },
    }
    return probs, eff_seb_doc, stage_a_bsm


def _unified_seb_v2_posterior(
    *,
    doc: dict,
    inputs: tuple,
    geom: dict,
    conn,
    station: str,
    day: str,
    zone: str,
    effective_cut: str,
    live_extended: bool,
    ua_doc: dict | None,
) -> tuple[list[float], dict]:
    probs, seb_doc, _ = _compute_stage_a_bsm_fusion(
        doc=doc,
        inputs=inputs,
        geom=geom,
        conn=conn,
        station=station,
        day=day,
        zone=zone,
        effective_cut=effective_cut,
        live_extended=live_extended,
        ua_doc=ua_doc,
        timeline=None,
    )
    return probs, seb_doc


def _compute_board_seb_and_exec(
    *,
    env: dict,
    geom: dict,
    seb_doc: dict,
    unified_probs: list[float],
    inputs: tuple,
) -> tuple[list[float] | None, list[float] | None, dict | None]:
    """Compute exact pure-physical ``P_seb`` and trading joint belief ``P_exec`` using
    the live ``seb_edge_stop_lane`` equations and configured ``disagree_penalty_k``.
    """
    buckets = list(geom["ordered_buckets"])
    upd_raw = env.get("lineage", {}).get("mos_bayes_update_json")
    upd = json.loads(upd_raw) if isinstance(upd_raw, str) and upd_raw else {}
    math_rec = upd.get("math_receipt") if isinstance(upd.get("math_receipt"), dict) else {}
    merged_rows = inputs[4]
    new_proof = inputs[7]

    mu_fut_c = seb_doc.get("mu_fut_c")
    if mu_fut_c is None:
        mu_fut_c = math_rec.get("mu_fut_c")
    sigma_fut_c = seb_doc.get("sigma_fut_c")
    if sigma_fut_c is None:
        sigma_fut_c = math_rec.get("effective_noise_sd_c")
    nu = seb_doc.get("nu")
    if nu is None:
        nu = math_rec.get("nu")
    if mu_fut_c is None or sigma_fut_c is None or nu is None:
        return None, None, None

    ex_indices = seb_doc.get("excluded_indices")
    if not isinstance(ex_indices, (list, tuple)):
        ex_indices = math_rec.get("excluded_indices") or ()
    hard_excluded = list(new_proof.get("excluded_buckets") or ())
    if not hard_excluded:
        raw_hx = str(env.get("lineage", {}).get("hard_excluded_buckets") or "NONE")
        if raw_hx != "NONE":
            hard_excluded = [x.strip() for x in raw_hx.split(",") if x.strip()]

    tau = seb_doc.get("tau")
    if tau is None:
        tau = math_rec.get("tau")
    traj_exec = summarize_settling_temperature_trajectory(merged_rows) if merged_rows else {}
    if traj_exec.get("cooling_from_peak_c") is not None:
        cool_c = float(traj_exec["cooling_from_peak_c"])
    else:
        cool_c = float(math_rec.get("cooling_from_peak_c") or 0.0)
    rad_f = seb_doc.get("rad_forcing_c")
    if rad_f is None:
        rad_f = math_rec.get("sky_forcing_c") if math_rec.get("sky_forcing_c") is not None else upd.get("sky_forcing_c", 0.0)
    wind_f = seb_doc.get("wind_forcing_c")
    if wind_f is None:
        wind_f = math_rec.get("wind_forcing_c", 0.0)
    ua_f = seb_doc.get("upper_air_forcing_c", 0.0)
    inv_f = float(seb_doc.get("shallow_inv_forcing_c") or 0.0)
    snow_pin = float(seb_doc.get("snow_melt_pin") or 0.0)
    rem_climb = seb_doc.get("rem_climb_c")
    if rem_climb is None and seb_doc.get("c_fut_max_c") is not None and seb_doc.get("rmax_c") is not None:
        rem_climb = float(seb_doc["c_fut_max_c"]) - float(seb_doc["rmax_c"])

    try:
        lane_cfg = dict(strategy_lanes.lane_settings(strategy_lanes.LANE_SEB_EDGE_STOP))
    except Exception:
        lane_cfg = {}
    dis_k = float(lane_cfg.get("disagree_penalty_k", 0.0))
    b_mode = str(lane_cfg.get("brake_mode", "p1_entropy_brake")).strip().lower() or "p1_entropy_brake"
    b_ent_c = float(lane_cfg.get("brake_entropy_c", 0.055))
    b_lam = float(lane_cfg.get("brake_lcb_lambda", 0.75))
    b_c0 = float(lane_cfg.get("brake_var_c0", 0.06))
    b_c1 = float(lane_cfg.get("brake_center_c1", 0.02))
    enable_subint = bool(lane_cfg.get("enable_subint_quantization", True))

    canon_pseb = seb_doc.get("canonical_pseb_vec")
    canon_ok = False
    if isinstance(canon_pseb, (list, tuple)) and len(canon_pseb) == len(buckets):
        try:
            _hs = set(hard_excluded)
            _cv = [0.0 if buckets[i] in _hs else max(0.0, float(canon_pseb[i])) for i in range(len(buckets))]
            _cs = sum(_cv)
            if _cs > 0.0 and all(math.isfinite(v) for v in _cv):
                if abs(_cs - 1.0) > 1e-12:
                    _cv = [v / _cs for v in _cv]
                canonical_map = {buckets[i]: float(_cv[i]) for i in range(len(buckets))}
                p_seb_lane_a_map = canonical_map
                p_seb_hybrid_map = canonical_map
                canon_ok = True
        except (TypeError, ValueError):
            canon_ok = False

    mix_pi_bk = seb_doc.get("mixture_pi_break")
    if mix_pi_bk is None:
        mix_pi_bk = math_rec.get("mixture_pi_break")
    mix_dmu_bk = seb_doc.get("mixture_dmu_break_c")
    if mix_dmu_bk is None:
        mix_dmu_bk = math_rec.get("mixture_dmu_break_c")
    mix_pi_adv = seb_doc.get("mixture_pi_adv")
    if mix_pi_adv is None:
        mix_pi_adv = math_rec.get("mixture_pi_adv")
    mix_dmu_adv = seb_doc.get("mixture_dmu_adv_c")
    if mix_dmu_adv is None:
        mix_dmu_adv = math_rec.get("mixture_dmu_adv_c")

    if canon_ok:
        pass
    elif mix_pi_bk is not None and mix_dmu_bk is not None:
        # Canonical v11/v21 Stage-A mixture single-authority P_seb (ZERO 0.14 magic bias)
        sig_eff_v = seb_doc.get("sigma_fut_eff_c")
        if sig_eff_v is None:
            sig_eff_v = math_rec.get("sigma_fut_eff_c")
        if sig_eff_v is None:
            sig_eff_v = sigma_fut_c
        a2f_w_v = float(seb_doc.get("a2floor_w_tail") or 0.0)
        a2f_loc_v = seb_doc.get("a2floor_loc_c")
        a2f_sig_v = seb_doc.get("a2floor_sigma_c")
        a2f_nu_v = seb_doc.get("a2floor_nu")
        boxcar_mode_v = str(seb_doc.get("boxcar_mode") or math_rec.get("boxcar_mode") or "LEGACY")
        computed_can = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(
            geometry=geom,
            mu_lock_c=float(mu_fut_c),
            dmu_break_c=float(mix_dmu_bk),
            pi_break=float(mix_pi_bk),
            dmu_adv_c=float(mix_dmu_adv or 0.0),
            pi_adv=float(mix_pi_adv or 0.0),
            sigma_fut_eff_c=float(sig_eff_v),
            nu=float(nu),
            tau=float(tau) if tau is not None else None,
            excluded_indices=ex_indices,
            hard_excluded_buckets=hard_excluded,
            w_tail=a2f_w_v,
            loc_tail_c=float(a2f_loc_v) if a2f_loc_v is not None else None,
            sigma_tail_c=float(a2f_sig_v) if a2f_sig_v is not None else 1.25,
            nu_tail=float(a2f_nu_v) if a2f_nu_v is not None else 5.0,
            boxcar_mode=boxcar_mode_v,
        )
        if computed_can is None:
            return None, None, None
        _, canonical_map = computed_can
        p_seb_lane_a_map = canonical_map
        p_seb_hybrid_map = canonical_map
    else:
        # Legacy v9 fallback:
        # 1) Lane-A B1 display vector: remaining-heating-scaled (1 - tau)/12 quantization
        computed_lane_a = seb_lane.compute_subint_seb_probabilities(
            geometry=geom,
            mu_fut_c=float(mu_fut_c),
            sigma_fut_c=float(sigma_fut_c),
            nu=float(nu),
            tau=float(tau) if tau is not None else None,
            cooling_from_peak_c=float(cool_c),
            rad_forcing_c=float(rad_f or 0.0),
            wind_forcing_c=float(wind_f or 0.0),
            upper_air_forcing_c=float(ua_f or 0.0),
            shallow_inv_forcing_c=inv_f,
            excluded_indices=ex_indices,
            hard_excluded_buckets=hard_excluded,
            scale_by_remaining_heating=True,
        )
        # 2) Hybrid seb_edge_stop belief input: full 1/12 quantization when enabled
        if enable_subint:
            computed_hybrid = seb_lane.compute_subint_seb_probabilities(
                geometry=geom,
                mu_fut_c=float(mu_fut_c),
                sigma_fut_c=float(sigma_fut_c),
                nu=float(nu),
                tau=float(tau) if tau is not None else None,
                cooling_from_peak_c=float(cool_c),
                rad_forcing_c=float(rad_f or 0.0),
                wind_forcing_c=float(wind_f or 0.0),
                upper_air_forcing_c=float(ua_f or 0.0),
                shallow_inv_forcing_c=inv_f,
                excluded_indices=ex_indices,
                hard_excluded_buckets=hard_excluded,
                scale_by_remaining_heating=False,
            )
        else:
            computed_hybrid = seb_lane.compute_pure_seb_probabilities(
                geometry=geom,
                mu_fut_c=float(mu_fut_c),
                sigma_fut_c=float(sigma_fut_c),
                nu=float(nu),
                excluded_indices=ex_indices,
                hard_excluded_buckets=hard_excluded,
            )
        if computed_lane_a is None or computed_hybrid is None:
            return None, None, None
        _, p_seb_lane_a_map = computed_lane_a
        _, p_seb_hybrid_map = computed_hybrid

    p1_map = {b: float(p) for b, p in zip(buckets, unified_probs)}
    p_lk = seb_doc.get("p_peak_locked") if seb_doc.get("p_peak_locked") is not None else math_rec.get("p_peak_locked")
    pk_reg = str(seb_doc["peak_regime"]).strip().upper() if seb_doc.get("peak_regime") else None
    padv = float(seb_doc.get("post_pk_adv") or 0.0)
    joint = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=buckets,
        geometry=geom,
        p1_probabilities=p1_map,
        p_seb=p_seb_hybrid_map,
        mu_fut_c=float(mu_fut_c),
        tau=float(tau) if tau is not None else None,
        cooling_from_peak_c=float(cool_c),
        rad_forcing_c=float(rad_f or 0.0),
        wind_forcing_c=float(wind_f or 0.0),
        upper_air_forcing_c=float(ua_f or 0.0),
        shallow_inv_forcing_c=inv_f,
        snow_melt_pin=snow_pin,
        rem_climb_c=float(rem_climb) if rem_climb is not None else None,
        p_peak_locked=float(p_lk) if p_lk is not None else None,
        peak_regime=pk_reg,
        post_pk_adv=padv,
        hard_excluded_buckets=hard_excluded,
        disagree_penalty_k=dis_k,
        brake_mode=b_mode,
        brake_entropy_c=b_ent_c,
        brake_lcb_lambda=b_lam,
        brake_var_c0=b_c0,
        brake_center_c1=b_c1,
    )
    p_seb_vec = [round(float(p_seb_lane_a_map.get(b, 0.0)), 6) for b in buckets]
    hard_set = set(hard_excluded)
    live_b_indices = [i for i, b in enumerate(buckets) if b not in hard_set and i not in set(int(x) for x in ex_indices)]
    seb_mode_bucket = (
        buckets[max(live_b_indices, key=lambda idx: (p_seb_vec[idx], -idx))]
        if live_b_indices
        else (buckets[int(max(range(len(buckets)), key=lambda idx: p_seb_vec[idx]))] if buckets else None)
    )
    if joint is None:
        return p_seb_vec, None, ({"seb_mode_bucket": seb_mode_bucket} if seb_mode_bucket else None)
    p_exec_vec = [round(float(joint["p_exec"].get(b, 0.0)), 6) for b in buckets]
    meta = {
        "regime": joint["seb_regime"],
        "alpha_seb": joint["alpha_seb"],
        "disagree_penalty_k": joint["disagree_penalty_k"],
        "brake_mode": joint.get("brake_mode"),
        "brake_entropy_c": joint.get("brake_entropy_c"),
        "p1_entropy_norm": joint.get("p1_entropy_norm"),
        "brake_lcb_lambda": joint.get("brake_lcb_lambda"),
        "brake_var_c0": joint.get("brake_var_c0"),
        "brake_center_c1": joint.get("brake_center_c1"),
        "mode_bucket": joint["mode_bucket"],
        "seb_mode_bucket": seb_mode_bucket,
        "tau": joint["tau"],
    }
    return p_seb_vec, p_exec_vec, meta


def _attach_live_adj_edge(
    conn,
    manifest_root,
    *,
    station: str,
    day: str,
    zone: str,
    now_utc: str,
    now_dt: datetime,
    rec: dict,
    cfg: dict,
) -> None:
    """Attach read-only WS-book ``adj_edge`` (identical to ``seb_edge_stop_lane``) to a ready station."""
    buckets = rec.get("buckets")
    p_exec = rec.get("p_exec")
    meta = rec.get("seb_exec_meta")
    if not isinstance(buckets, list) or not isinstance(p_exec, list) or len(buckets) != len(p_exec):
        return
    try:
        local_hour = int(now_dt.astimezone(ZoneInfo(zone)).hour)
    except Exception:
        local_hour = 12
    regime = str((meta or {}).get("regime") or seb_lane.REGIME_STEADY)
    tau = (meta or {}).get("tau")
    steady_kf = max(0.0, float(cfg.get("steady_min_kelly_f") or 0.0))
    req_edge_base = round(
        float(seb_lane.regime_required_edge(seb_regime=regime, local_hour=local_hour, tau=tau, cfg=cfg)),
        4,
    )

    sp_pen = float(cfg.get("spread_penalty_k", 0.35))
    sp_free = float(cfg.get("spread_free_allowance", 0.04))
    book = None
    try:
        book, _ = seb_lane._book(
            conn,
            manifest_root,
            station_id=station,
            event_date=day,
            now_utc=now_utc,
            fresh_seconds=600.0,
            live=manifest_root is not None,
        )
    except Exception:
        book = None
    by_b = {
        str(row["bucket"]): row
        for row in ((book or {}).get("buckets") or ())
        if isinstance(row, dict) and row.get("bucket") is not None
    }
    adj_vec: list[float | None] = []
    ask_vec: list[float | None] = []
    sp_vec: list[float | None] = []
    mode_bkt = str((meta or {}).get("mode_bucket") or "")
    mode_ask_for_req: float | None = None
    for b, pe_v in zip(buckets, p_exec):
        feat = seb_lane.book_features(by_b.get(str(b)))
        ba = seb_lane._finite_float(feat.get("best_ask"))
        sp = seb_lane._finite_float(feat.get("spread"))
        if ba is None or not (0.0 < ba < 1.0):
            adj_vec.append(None)
            ask_vec.append(None)
            sp_vec.append(None)
            continue
        if str(b) == mode_bkt:
            mode_ask_for_req = ba
        eff_sp = sp if sp is not None else 0.08
        raw_ed = float(pe_v) - ba
        adj_ed = round(raw_ed - sp_pen * max(0.0, eff_sp - sp_free), 6)
        adj_vec.append(adj_ed)
        ask_vec.append(round(ba, 4))
        sp_vec.append(round(eff_sp, 4))
    rec["adj_edge"] = adj_vec
    rec["book_ask"] = ask_vec
    rec["book_spread"] = sp_vec
    if isinstance(meta, dict):
        if steady_kf > 0.0 and mode_ask_for_req is not None:
            meta["req_edge"] = round(steady_kf * max(0.0, 1.0 - mode_ask_for_req), 4)
        else:
            meta["req_edge"] = req_edge_base
        meta["book_observed_at"] = (book or {}).get("observed_at") or (book or {}).get("observed_at_utc")


_MTIME_CACHE: dict[tuple[Path, str], float] = {}
_HOT_ROOT = Path.home() / "weather_hot"
_DEFAULT_EVIDENCE = EVIDENCE
_CP_INDEX_PATH = _HOT_ROOT / "mos_evidence_checkpoint_index.jsonl" if _HOT_ROOT.is_dir() else None
_MTIME_DISK_PATH = _HOT_ROOT / "seb_bsm_evidence_mtimes.json" if _HOT_ROOT.is_dir() else None
_CP_INDEX_STATE: dict[str, object] = {"ino": None, "offset": 0, "size": 0, "map": {}}
_MTIME_DISK_LOADED = False


def _refresh_cp_index() -> dict[str, str]:
    idx_path = _CP_INDEX_PATH
    if idx_path is None:
        return {}
    try:
        st = idx_path.stat()
    except OSError:
        return dict(_CP_INDEX_STATE["map"])
    s = _CP_INDEX_STATE
    cp_map: dict[str, str] = s["map"]
    if s["ino"] == st.st_ino and s["size"] == st.st_size:
        return cp_map
    incremental = s["ino"] == st.st_ino and int(s["offset"]) > 0 and st.st_size >= int(s["offset"])
    if not incremental:
        cp_map = {}
    start_off = int(s["offset"]) if incremental else 0
    new_off = start_off
    try:
        with idx_path.open("rb") as fh:
            if start_off:
                fh.seek(start_off)
            while True:
                raw = fh.readline()
                if not raw or not raw.endswith(b"\n"):
                    break
                new_off = fh.tell()
                try:
                    rec = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                cp, fname = rec.get("cp"), rec.get("file")
                if isinstance(cp, str) and isinstance(fname, str) and cp and fname.endswith(".json"):
                    cp_map[cp] = fname
    except OSError:
        pass
    s.update(ino=st.st_ino, offset=new_off, size=st.st_size, map=cp_map)
    return cp_map


def _append_cp_index(entries: dict[str, Path]) -> None:
    idx_path = _CP_INDEX_PATH
    if idx_path is None or not entries:
        return
    try:
        now_t = time.time()
        with idx_path.open("a", encoding="utf-8") as fh:
            for cp, path in entries.items():
                fh.write(json.dumps({"cp": cp, "file": path.name, "mtime": now_t}, separators=(",", ":")) + "\n")
    except OSError:
        pass


def _load_mtime_disk_cache(ev_dir: Path) -> None:
    global _MTIME_DISK_LOADED
    if _MTIME_DISK_LOADED or _MTIME_DISK_PATH is None:
        return
    _MTIME_DISK_LOADED = True
    try:
        raw = json.loads(_MTIME_DISK_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for name, mt in raw.items():
                if isinstance(name, str) and isinstance(mt, (int, float)):
                    _MTIME_CACHE[(ev_dir, name)] = float(mt)
    except (OSError, ValueError, TypeError):
        pass


def _save_mtime_disk_cache(ev_dir: Path) -> None:
    if _MTIME_DISK_PATH is None:
        return
    try:
        data = {name: mt for (d, name), mt in _MTIME_CACHE.items() if d == ev_dir}
        if not data:
            return
        tmp = _MTIME_DISK_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, _MTIME_DISK_PATH)
    except OSError:
        pass


def receipt_candidates(issued):
    # mtime only narrows disk reads. Identity comes from the sealed receipt and SSOT.
    # Receipt files are content-addressed immutable <sha256>.json. Check the O(1) SSD
    # checkpoint index first so we avoid scanning thousands of HDD files on restart.
    ev_dir = Path(EVIDENCE)
    is_prod_dir = ev_dir == Path(_DEFAULT_EVIDENCE)
    found: dict[str, Path] = {}
    remaining = []
    if is_prod_dir:
        cp_map = _refresh_cp_index()
        for row in issued:
            key = row["checkpoint_id"]
            fname = cp_map.get(key)
            if fname:
                cand = ev_dir / fname
                try:
                    with cand.open("rb") as f:
                        match = model.CHECKPOINT.search(f.read(8192))
                    if match and match[1].decode() == key:
                        found[key] = cand
                        continue
                except OSError:
                    pass
            remaining.append(row)
    else:
        remaining = list(issued)
    if not remaining:
        return found

    use_cache = True
    if is_prod_dir:
        _load_mtime_disk_cache(ev_dir)
    entries = []
    seen_names: set[str] = set()
    dirty_mtimes = False
    with os.scandir(ev_dir) as files:
        names = []
        for i, f in enumerate(files):
            model.require(i < 65536, "receipt_directory_cap")
            if f.name.endswith(".json"):
                names.append(f)
        if len(names) <= 256:
            use_cache = False
        for f in names:
            key = (ev_dir, f.name)
            seen_names.add(f.name)
            mtime = _MTIME_CACHE.get(key) if use_cache else None
            if mtime is None:
                try:
                    mtime = f.stat().st_mtime
                except FileNotFoundError:
                    continue
                if use_cache:
                    _MTIME_CACHE[key] = mtime
                    dirty_mtimes = True
            entries.append((mtime, Path(f.path)))
    if use_cache and len(_MTIME_CACHE) > len(seen_names) + 4096:
        for k in [k for k in _MTIME_CACHE if k[0] == ev_dir and k[1] not in seen_names]:
            _MTIME_CACHE.pop(k, None)
            dirty_mtimes = True
    if is_prod_dir and use_cache and dirty_mtimes:
        _save_mtime_disk_cache(ev_dir)
    entries.sort()
    times = [t for t, _ in entries]
    headers = {}
    newly_found: dict[str, Path] = {}
    for row in remaining:
        key = row["checkpoint_id"]
        candidates = {}
        for field in ("decision_at_utc", "created_at"):
            timestamp = model.instant(row[field]).timestamp()
            idx = bisect_left(times, timestamp)
            for t, path in entries[max(0, idx-14):idx+14]:
                candidates[path] = min(abs(t-timestamp), candidates.get(path, float("inf")))
        for path in sorted(candidates, key=candidates.get):
            if path not in headers:
                try:
                    with path.open("rb") as f:
                        match = model.CHECKPOINT.search(f.read(8192))
                except FileNotFoundError:
                    match = None
                headers[path] = match[1].decode() if match else None
            if headers[path] == key:
                found[key] = path
                newly_found[key] = path
                break
    if is_prod_dir and newly_found:
        _append_cp_index(newly_found)
    return found


def _archive_metar_sig(archive, station: str, day: str, zone: str) -> str:
    """Fast indexed signature of committed AWC METAR/SPECI rows for station/day."""
    axis = model.hourly_axis(day, zone)
    start_s = axis[0].strftime("%Y-%m-%dT%H:%M:%S")
    end_s = (axis[0] + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    row = archive.execute(
        "SELECT COUNT(*), MAX(valid_at), MAX(canonical_committed_at) "
        "FROM reported_trajectory_observations "
        "WHERE station_id=? AND source_lane='awc' AND correction_suspected=0 "
        "AND valid_at>=? AND valid_at<?",
        (station, start_s, end_s),
    ).fetchone()
    if not row:
        return "0||"
    return f"{int(row[0] or 0)}|{row[1] or ''}|{row[2] or ''}"


def _extend_inputs_with_live_metar(inputs, archive, station: str, day: str, zone: str):
    """Append newer committed AWC METAR/SPECI from archive.db onto the latest P1 receipt.

    Strictly read-only for the SEB-BSM diagnostic board so newly arrived reports
    appear immediately without waiting for the next full production P1 cycle.
    """
    env, tmax, shape, fc, rows, raw, sat, proof = inputs
    last_valid = rows[-1]["valid_at"]
    axis = model.hourly_axis(day, zone)
    start_s = last_valid.strftime("%Y-%m-%dT%H:%M:%S")
    end_s = (axis[0] + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    tz = ZoneInfo(zone)
    db_rows = archive.execute(
        "SELECT observation_id, report_type, valid_at, raw_text, canonical_committed_at "
        "FROM reported_trajectory_observations "
        "WHERE station_id=? AND source_lane='awc' AND correction_suspected=0 "
        "AND valid_at>=? AND valid_at<? "
        "ORDER BY valid_at ASC, canonical_committed_at ASC, observation_id ASC LIMIT 256",
        (station, start_s, end_s),
    ).fetchall()
    extra_by_slot = {}
    merged_raw = dict(raw)
    existing_ids = {r["observation_id"] for r in rows}
    for r in db_rows:
        obs_id = str(r["observation_id"] or "")
        if not obs_id or obs_id in existing_ids:
            continue
        try:
            at = model.instant(r["valid_at"])
        except Exception:
            continue
        if at <= last_valid or at.astimezone(tz).date().isoformat() != day:
            continue
        raw_text = str(r["raw_text"] or "")
        raw_head = raw_text.strip().split()[:1]
        is_speci = (str(r["report_type"] or "").strip().upper() == "SPECI") or (raw_head == ["SPECI"])
        eff_type = "SPECI" if is_speci else "METAR"
        if not report_settles(station, day, eff_type):
            continue
        try:
            decoded = decode_metar_physics(raw_text)
        except Exception:
            continue
        if decoded.get("station_id") != station or decoded.get("correction_in_body") or decoded.get("report_is_nil"):
            continue
        v = decoded.get("values") or {}
        if (
            v.get("temp_c") is None
            or v.get("dew_c") is None
            or v.get("rh_pct") is None
            or v.get("wind_mps") is None
        ):
            continue
        extra_by_slot[at] = {
            "valid_at": at,
            "source_available_at": model.instant(r["canonical_committed_at"]),
            "observation_id": obs_id,
            "raw_sha256": decoded["raw_sha256"],
            "raw_text": raw_text,
            "values": v,
            "weather_tokens": list(decoded.get("weather_tokens") or ()),
            "decoded_content_sha256": decoded["content_sha256"],
            "full_metar_16cat": decode_full_metar_16cat(raw_text),
        }
        merged_raw[obs_id] = raw_text
    if not extra_by_slot:
        return inputs, False, last_valid

    merged_rows = list(rows) + [extra_by_slot[k] for k in sorted(extra_by_slot)]
    new_proof = dict(proof)
    old_bound = model.number(proof["hard_bound_c"])
    ordered = sorted(env["bucket_ordinals"], key=env["bucket_ordinals"].get)
    intervals = json.loads(env["lineage"]["bucket_intervals_c_json"])
    ub_map_ext = {b: intervals[b][1] for b in ordered}
    traj_ext = summarize_settling_temperature_trajectory(merged_rows)
    peak_c_ext = traj_ext.get("running_max_c")
    if peak_c_ext is not None:
        peak_res_ext = REMARK_RESOLUTION_C if bool(traj_ext.get("peak_is_subdegree")) else WHOLE_DEGREE_RESOLUTION_C
        hb_ext = float(quantization_safe_hard_bound_c(float(peak_c_ext), ub_map_ext, resolution_c=peak_res_ext))
    else:
        hb_ext = old_bound
    new_bound = max(old_bound, hb_ext)
    if new_bound > old_bound:
        new_proof["hard_bound_c"] = float(new_bound)
        new_proof["excluded_buckets"] = list(hard_bound_excluded_buckets(ordered, ub_map_ext, new_bound))
    return (env, tmax, shape, fc, merged_rows, merged_raw, sat, new_proof), True, merged_rows[-1]["valid_at"]


def project(path, issued, station, day, meta, heights, archetypes, conn, archive):
    doc = model.bounded_json(path)
    model.verify(doc, "mos_bayes_runtime_result_v1")
    env = doc["envelope"]
    model.require(doc["content_sha256"] == path.stem and env["station_id"] == station
                  and env["event_date"] == day and env["checkpoint_id"] == issued["checkpoint_id"]
                  and env["settlement_timezone"] == issued["settlement_timezone"]
                  and model.ProbabilityEnvelope.from_mapping(env).content_sha256 == issued["content_sha256"],
                  "ssot_envelope_mismatch")
    cut = doc["source"]["prefix"]["as_of_utc"]
    model.require(all(model.instant(m["built_at_utc"]) <= model.instant(cut) for m in (archetypes, heights)),
                  "terrain_metadata_after_cut")
    elevation = {model.number(v[station]["station_elevation_m"]) for v in heights["systems"].values()
                 if station in v and v[station].get("station_elevation_m") is not None}
    model.require(len(elevation) == 1, "station_elevation_unbound")
    inputs = model.retained_inputs(doc)
    receipt_obs_iso = inputs[4][-1]["valid_at"].isoformat()
    inputs, live_extended, last_obs_at = _extend_inputs_with_live_metar(
        inputs, archive, station, day, issued["settlement_timezone"]
    )
    last_avail_at = inputs[4][-1].get("source_available_at") or last_obs_at
    effective_cut_dt = max(model.instant(cut), last_obs_at, last_avail_at)
    effective_cut = effective_cut_dt.isoformat(timespec="milliseconds").replace("+00:00", "Z") if live_extended else cut
    ua_doc, ua_status = fetch_or_load_upper_air(
        station, day, issued["settlement_timezone"], meta["latitude"], meta["longitude"]
    )
    l2_info = load_station_l2_swr(
        station,
        cutoff_utc=effective_cut_dt,
        display_until_utc=max(effective_cut_dt, datetime.now(timezone.utc)),
    )
    geom, bsm_mc_pred, audit = model.predict(
        inputs, conn, archive, meta, elevation.pop(),
        diagnose=True, upper_air=ua_doc, l2_swr_scans=l2_info["scans"],
    )
    buckets = geom["ordered_buckets"]
    tl_rows = audit.get("timeline", [])
    unified_probs, seb_doc, stage_a_bsm = _compute_stage_a_bsm_fusion(
        doc=doc,
        inputs=inputs,
        geom=geom,
        conn=conn,
        station=station,
        day=day,
        zone=issued["settlement_timezone"],
        effective_cut=effective_cut,
        live_extended=bool(live_extended),
        ua_doc=ua_doc,
        timeline=tl_rows,
        flux_doc=audit.get("seb_flux"),
        l2_latest=l2_info.get("latest"),
        cutoff_hour=audit.get("cutoff_hour"),
    )
    p_seb_vec, p_exec_vec, seb_exec_meta = _compute_board_seb_and_exec(
        env=env,
        geom=geom,
        seb_doc=seb_doc,
        unified_probs=unified_probs,
        inputs=inputs,
    )
    centers = [0.5 * (lo + hi) for lo, hi in zip(geom["slo"], geom["shi"])]
    ev_c = round(float(sum(p * c for p, c in zip(unified_probs, centers))), 3)
    med_c = round(_posterior_quantile_c(unified_probs, geom, 0.50), 3)
    p10_c = round(_posterior_quantile_c(unified_probs, geom, 0.10), 3)
    p90_c = round(_posterior_quantile_c(unified_probs, geom, 0.90), 3)
    seb_basis = p_seb_vec if isinstance(p_seb_vec, list) and len(p_seb_vec) == len(buckets) else unified_probs
    seb_ev_c = round(float(sum(p * c for p, c in zip(seb_basis, centers))), 3)
    seb_med_c = round(_posterior_quantile_c(seb_basis, geom, 0.50), 3)
    seb_p10_c = round(_posterior_quantile_c(seb_basis, geom, 0.10), 3)
    seb_p90_c = round(_posterior_quantile_c(seb_basis, geom, 0.90), 3)
    return dict(status="ready", engine_version=ENGINE_VERSION, engine_artifact_sha256=ENGINE_ARTIFACT_SHA256, cutoff=effective_cut, p1_cutoff=cut,
                receipt=path.stem, observation=inputs[4][-1]["valid_at"].isoformat(),
                p1_observation=receipt_obs_iso, live_obs_extended=bool(live_extended),
                fresh_until=env["fresh_until_utc"], report_hour=audit["last_report_hour"],
                cutoff_hour=audit.get("cutoff_hour"), dominant_regime=audit.get("dominant_regime"),
                ev=ev_c, median=med_c, low=p10_c, high=p90_c,
                seb_ev=seb_ev_c, seb_median=seb_med_c, seb_low=seb_p10_c, seb_high=seb_p90_c,
                seb_timp_c=seb_doc.get("raw_expected_tmax_c", stage_a_bsm.get("t_imp_c")),
                upper_air_forcing_c=seb_doc.get("upper_air_forcing_c", stage_a_bsm.get("upper_air_forcing_c")),
                stage_a_bsm=stage_a_bsm,
                regimes=audit["regime_weights"], gates=audit["gates"], flux=audit["seb_flux"],
                applicable_gates=audit.get("applicable_gates"),
                applicable_regimes=audit.get("applicable_regimes"),
                active_gates=audit.get("active_gates"),
                active_regimes=audit.get("active_regimes"),
                dormant_gates=audit.get("dormant_gates"),
                dormant_regimes=audit.get("dormant_regimes"),
                archetype=str(meta.get("archetype") or stage_a_bsm.get("climate_group") or ""),
                climate=audit.get("climate"),
                terrain_tags=audit.get("terrain_tags"),
                month_context=audit.get("month_context"),
                timeline=audit.get("timeline", []),
                upper_air=dict(
                    active=bool(audit.get("upper_air_active")),
                    status=ua_status,
                    level=audit.get("inversion_ref_level", "850"),
                    fetched_at=(ua_doc or {}).get("fetched_at_utc"),
                ),
                l2_swr=dict(
                    covered=l2_info["covered"],
                    scan_count=len(l2_info["scans"]),
                    filled_frames=int(audit.get("l2_swr_fill_count", 0)),
                    latest=l2_info["latest"],
                ),
                buckets=buckets, probabilities=unified_probs,
                p_seb=p_seb_vec, p_exec=p_exec_vec, seb_exec_meta=seb_exec_meta,
                bsm_mc_probabilities=bsm_mc_pred.tolist(),
                mos=[env["probabilities"][b] for b in buckets],
                posterior_version=env.get("posterior_version") or issued["posterior_version"],
                mode=env["lineage"]["mos_bayes_evidence_mode"])


def check_updates(*, station: str | None = None) -> dict:
    """Fast read-only check (~15ms) whether SSOT P1 or archive METAR advanced."""
    now = datetime.now(timezone.utc)
    stamp = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    st = str(station or "").strip().upper() or None
    board_updated: str | None = None
    board_checkpoint: str | None = None
    board_issued: str | None = None
    board_obs_sig: str | None = None
    board_status: str | None = None
    board_art_sha: str | None = None
    if OUT.is_file():
        try:
            old = model.bounded_json(OUT)
            if old.get("schema") == SCHEMA:
                board_updated = old.get("updated")
                if st:
                    rec = (old.get("stations") or {}).get(st) or {}
                    board_checkpoint = rec.get("checkpoint")
                    board_issued = rec.get("issued")
                    board_obs_sig = rec.get("obs_sig")
                    board_status = rec.get("status")
                    board_art_sha = rec.get("engine_artifact_sha256")
        except (model.ContractError, OSError, ValueError):
            pass

    latest_checkpoint: str | None = None
    latest_issued: str | None = None
    latest_obs_sig: str | None = None
    needs_rebuild = False
    if st:
        with closing(model.readonly("bayes_basket_target_ssot.db")) as conn, closing(model.readonly("archive.db")) as archive:
            zrow = conn.execute(
                "SELECT settlement_timezone FROM calibration_station_market_timezone_binding WHERE station_id=? LIMIT 1",
                (st,),
            ).fetchone()
            if zrow and zrow[0]:
                zone = str(zrow[0])
                day = now.astimezone(ZoneInfo(zone)).date().isoformat()
                row = conn.execute(LATEST, (st, day, stamp, stamp)).fetchone()
                latest_obs_sig = _archive_metar_sig(archive, st, day, zone)
                if row is not None:
                    latest_checkpoint = str(row["checkpoint_id"])
                    latest_issued = str(row["decision_at_utc"])
                    if (
                        latest_checkpoint != board_checkpoint
                        or latest_obs_sig != board_obs_sig
                        or board_status != "ready"
                        or (ENGINE_ARTIFACT_SHA256 and board_art_sha != ENGINE_ARTIFACT_SHA256)
                    ):
                        needs_rebuild = True
    return {
        "ok": True,
        "station": st,
        "latest_checkpoint": latest_checkpoint,
        "latest_issued": latest_issued,
        "latest_obs_sig": latest_obs_sig,
        "board_checkpoint": board_checkpoint,
        "board_issued": board_issued,
        "board_obs_sig": board_obs_sig,
        "board_updated": board_updated,
        "needs_rebuild": needs_rebuild,
    }


def sync_updated_stations(*, l2_join_timeout_seconds: float = 0.0) -> list[str]:
    """Incrementally rebuild ONLY stations whose P1 checkpoint or archive METAR advanced.

    Returns the list of rebuilt station IDs (empty list in ~20ms when nothing changed).
    Designed to run every 15s in a background watcher thread inside live_control_server
    so SEB-BSM updates immediately whenever a new METAR/SPECI arrives or P1 lands.
    """
    now = datetime.now(timezone.utc)
    stamp = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if not OUT.is_file():
        build(l2_join_timeout_seconds=l2_join_timeout_seconds)
        return ["*"]
    try:
        old = model.bounded_json(OUT)
    except (model.ContractError, OSError, ValueError):
        build(l2_join_timeout_seconds=l2_join_timeout_seconds)
        return ["*"]
    if old.get("schema") != SCHEMA or not isinstance(old.get("stations"), dict):
        build(l2_join_timeout_seconds=l2_join_timeout_seconds)
        return ["*"]

    cached = old["stations"]
    archetypes = model.bounded_json(model.ARCTYPES)
    changed: list[str] = []
    with closing(model.readonly("bayes_basket_target_ssot.db")) as conn, closing(model.readonly("archive.db")) as archive:
        zones = dict(conn.execute("SELECT station_id,settlement_timezone FROM calibration_station_market_timezone_binding"))
        for station, meta in archetypes["stations"].items():
            zone = zones.get(station)
            if not zone or zone != meta["settlement_timezone"]:
                continue
            day = now.astimezone(ZoneInfo(zone)).date().isoformat()
            row = conn.execute(LATEST, (station, day, stamp, stamp)).fetchone()
            if row is None:
                continue
            obs_sig = _archive_metar_sig(archive, station, day, zone)
            prev = cached.get(station) or {}
            if (
                prev.get("status") != "ready"
                or prev.get("engine_version") != ENGINE_VERSION
                or (ENGINE_ARTIFACT_SHA256 and prev.get("engine_artifact_sha256") != ENGINE_ARTIFACT_SHA256)
                or prev.get("day") != day
                or prev.get("checkpoint") != row["checkpoint_id"]
                or prev.get("digest") != row["content_sha256"]
                or prev.get("obs_sig") != obs_sig
            ):
                changed.append(station)
    if not changed:
        return []
    build(l2_join_timeout_seconds=l2_join_timeout_seconds)
    return changed


def build(
    *,
    only_station: str | None = None,
    force: bool = False,
    l2_join_timeout_seconds: float = 25.0,
) -> dict:
    """Build or incrementally refresh the read-only SEB-BSM board snapshot."""
    OUT.parent.mkdir(parents=True, exist_ok=True)
    lock_path = OUT.with_suffix(".lock")
    with lock_path.open("a+") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        return _build_unlocked(
            only_station=only_station,
            force=force,
            l2_join_timeout_seconds=l2_join_timeout_seconds,
        )


_YESTERDAY_BACKFILL_TRIED: set[tuple[str, str]] = set()


def _update_yesterday_archive(
    *,
    cached: dict[str, dict],
    zones: dict[str, str],
    archetypes: dict,
    heights: dict,
    conn,
    archive,
    now: datetime,
    stamp: str,
    allow_backfill: bool = True,
) -> dict[str, dict]:
    """Persist each station's latest closed yesterday SEB-BSM snapshot to ``YESTERDAY_OUT``.

    Keeps at most one yesterday record per station in a separate file (bounded
    below ``LIMIT_BYTES`` and isolated from live today ``OUT``) so yesterday
    station-day tabs retain the full SEB-BSM state machine and timeline across
    midnight rollovers.
    """
    try:
        prev_doc = model.bounded_json(YESTERDAY_OUT) if YESTERDAY_OUT.is_file() else {}
    except (model.ContractError, OSError, ValueError):
        prev_doc = {}
    existing = (
        dict(prev_doc.get("stations") or {})
        if isinstance(prev_doc, dict) and prev_doc.get("schema") == SCHEMA
        else {}
    )
    next_stations: dict[str, dict] = {}
    missing_yday: list[tuple[str, str, str, object]] = []

    for station, meta in archetypes["stations"].items():
        zone = zones.get(station)
        if not zone or zone != meta.get("settlement_timezone"):
            continue
        yday_iso = (now.astimezone(ZoneInfo(zone)).date() - timedelta(days=1)).isoformat()

        # 1) Capture the live cache's closed yesterday record on midnight rollover.
        prev_live = cached.get(station)
        if (
            isinstance(prev_live, dict)
            and prev_live.get("status") == "ready"
            and prev_live.get("day") == yday_iso
        ):
            next_stations[station] = prev_live
            continue

        # 2) Retain an already-archived yesterday snapshot for this station.
        prev_arch = existing.get(station)
        if (
            isinstance(prev_arch, dict)
            and prev_arch.get("status") == "ready"
            and prev_arch.get("day") == yday_iso
        ):
            next_stations[station] = prev_arch
            continue

        # 3) Opportunistically backfill yesterday if its P1 receipt is still in hot evidence.
        if allow_backfill and (station, yday_iso) not in _YESTERDAY_BACKFILL_TRIED:
            _YESTERDAY_BACKFILL_TRIED.add((station, yday_iso))
            row = conn.execute(LATEST, (station, yday_iso, stamp, stamp)).fetchone()
            if row is not None:
                missing_yday.append((station, yday_iso, zone, row))

    if missing_yday and Path(EVIDENCE) == Path(_DEFAULT_EVIDENCE):
        cp_map = _refresh_cp_index()
        for station, yday_iso, zone, row in missing_yday:
            fname = cp_map.get(row["checkpoint_id"])
            if not fname:
                continue
            cand = Path(EVIDENCE) / fname
            if not cand.is_file():
                continue
            try:
                model._memory()
                rec = dict(
                    day=yday_iso,
                    zone=zone,
                    status="no_committed_p1",
                    checkpoint=row["checkpoint_id"],
                    issued=row["decision_at_utc"],
                    digest=row["content_sha256"],
                    obs_sig=_archive_metar_sig(archive, station, yday_iso, zone),
                )
                rec.update(
                    project(
                        cand,
                        row,
                        station,
                        yday_iso,
                        archetypes["stations"][station],
                        heights,
                        archetypes,
                        conn,
                        archive,
                    )
                )
                if rec.get("status") == "ready":
                    next_stations[station] = rec
            except (model.ContractError, OSError, ValueError, KeyError, TypeError):
                continue

    if not YESTERDAY_OUT.is_file() or next_stations != existing:
        doc = dict(schema=SCHEMA, updated=stamp, stations=next_stations)
        payload = json.dumps(doc, allow_nan=False).encode()
        if len(payload) <= model.LIMIT_BYTES and shutil.disk_usage(YESTERDAY_OUT.parent).free > 512 << 20:
            YESTERDAY_OUT.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=YESTERDAY_OUT.parent, delete=False) as f:
                try:
                    f.write(payload)
                    f.flush()
                    os.chmod(f.name, 0o644)
                    os.replace(f.name, YESTERDAY_OUT)
                finally:
                    Path(f.name).unlink(missing_ok=True)
    return next_stations


def _build_unlocked(
    *,
    only_station: str | None = None,
    force: bool = False,
    l2_join_timeout_seconds: float = 25.0,
) -> dict:
    now = datetime.now(timezone.utc)
    stamp = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    l2_refresh_status = (
        maybe_refresh_l2_once(
            now_utc=now,
            join_timeout_seconds=float(l2_join_timeout_seconds),
        )
        if float(l2_join_timeout_seconds) > 0.0
        else "skipped"
    )
    archetypes, heights = map(model.bounded_json, (model.ARCTYPES, model.HEIGHTS))
    old = model.bounded_json(OUT) if OUT.is_file() else {}
    cached = old.get("stations", {}) if old.get("schema") == SCHEMA else {}
    target_station = str(only_station or "").strip().upper() or None
    if target_station and (target_station not in archetypes["stations"] or not cached):
        target_station = None

    stations, pending = {}, {}
    with closing(model.readonly("bayes_basket_target_ssot.db")) as conn, closing(model.readonly("archive.db")) as archive:
        zones = dict(conn.execute("SELECT station_id,settlement_timezone FROM calibration_station_market_timezone_binding"))
        for station, meta in archetypes["stations"].items():
            if target_station and station != target_station:
                if station in cached:
                    stations[station] = cached[station]
                    continue
            zone = zones.get(station)
            if not zone or zone != meta["settlement_timezone"]:
                stations[station] = dict(status="timezone_binding_missing")
                continue
            day = now.astimezone(ZoneInfo(zone)).date().isoformat()
            rec = stations[station] = dict(day=day, zone=zone, status="no_committed_p1")
            row = conn.execute(LATEST, (station, day, stamp, stamp)).fetchone()
            if row is None:
                continue
            obs_sig = _archive_metar_sig(archive, station, day, zone)
            rec.update(checkpoint=row["checkpoint_id"], issued=row["decision_at_utc"], digest=row["content_sha256"], obs_sig=obs_sig)
            prev = cached.get(station, {})
            prev_l2 = prev.get("l2_swr") if isinstance(prev.get("l2_swr"), dict) else None
            live_l2 = (
                load_station_l2_swr(station, cutoff_utc=now, display_until_utc=now)
                if prev_l2 is not None
                else None
            )
            prev_lat = (prev_l2 or {}).get("latest") or {}
            live_lat = (live_l2 or {}).get("latest") or {}
            l2_sig_same = (
                prev_l2 is not None
                and live_l2 is not None
                and bool(prev_l2.get("covered")) == bool(live_l2.get("covered"))
                and prev_lat.get("scan_utc") == live_lat.get("scan_utc")
                and bool(prev_lat.get("fresh")) == bool(live_lat.get("fresh"))
                and prev_lat.get("source") == live_lat.get("source")
            )
            if (not force
                    and prev.get("status") == "ready" and prev.get("engine_version") == ENGINE_VERSION
                    and (not ENGINE_ARTIFACT_SHA256 or prev.get("engine_artifact_sha256") == ENGINE_ARTIFACT_SHA256)
                    and isinstance(prev.get("stage_a_bsm"), dict)
                    and "alpha_mem" not in prev["stage_a_bsm"]
                    and isinstance(prev["stage_a_bsm"].get("t8_channels"), dict)
                    and isinstance(prev["stage_a_bsm"].get("t8_subitems"), dict)
                    and isinstance(prev["stage_a_bsm"].get("t8_evidence"), dict)
                    and "t8_warm_total_c" in prev["stage_a_bsm"]
                    and isinstance(prev["stage_a_bsm"].get("mixture"), dict)
                    and "kalman_state" in prev["stage_a_bsm"]
                    and "pi_adv" in prev["stage_a_bsm"]["mixture"]
                    and "w_lock" in prev["stage_a_bsm"]["mixture"]
                    and "cutoff_hour" in prev and "dominant_regime" in prev
                    and "timeline" in prev and isinstance(prev.get("upper_air"), dict)
                    and prev["upper_air"].get("active")
                    and l2_sig_same
                    and isinstance(prev.get("climate"), dict) and bool(prev["climate"].get("koppen"))
                    and isinstance(prev.get("p_seb"), list) and isinstance(prev.get("p_exec"), list)
                    and isinstance(prev.get("seb_ev"), (int, float))
                    and isinstance((prev.get("seb_exec_meta") or {}).get("seb_mode_bucket"), str)
                    and l2_refresh_status != "refreshed"
                    and all(prev.get(k) == v for k, v in rec.items() if k != "status")):
                stations[station] = prev
            else:
                pending[station] = row
        paths: dict[str, Path] = {}
        need_lookup = []
        for station, row in pending.items():
            prev = cached.get(station, {})
            prev_receipt = prev.get("receipt")
            if prev.get("checkpoint") == row["checkpoint_id"] and prev_receipt:
                direct = Path(EVIDENCE) / f"{prev_receipt}.json"
                if direct.is_file():
                    paths[row["checkpoint_id"]] = direct
                    continue
            need_lookup.append(row)
        if need_lookup:
            paths.update(receipt_candidates(need_lookup))
        for station, row in pending.items():
            model._memory()
            rec = stations[station]
            try:
                path = paths.get(row["checkpoint_id"])
                model.require(path is not None, "receipt_not_located")
                rec.update(project(path, row, station, rec["day"], archetypes["stations"][station],
                                   heights, archetypes, conn, archive))
            except (model.ContractError, OSError, ValueError, KeyError, TypeError) as exc:
                rec["status"] = str(exc) if isinstance(exc, model.ContractError) else type(exc).__name__
        try:
            seb_cfg = strategy_lanes.lane_settings(strategy_lanes.LANE_SEB_EDGE_STOP)
        except Exception:
            seb_cfg = dict(strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS)
        try:
            ws_root = seb_lane._ws_manifest_root(None)
        except Exception:
            ws_root = None
        for station, rec in stations.items():
            if rec.get("status") == "ready" and rec.get("day") and rec.get("zone"):
                _attach_live_adj_edge(
                    conn,
                    ws_root,
                    station=station,
                    day=rec["day"],
                    zone=rec["zone"],
                    now_utc=stamp,
                    now_dt=now,
                    rec=rec,
                    cfg=seb_cfg,
                )
        _update_yesterday_archive(
            cached=cached,
            zones=zones,
            archetypes=archetypes,
            heights=heights,
            conn=conn,
            archive=archive,
            now=now,
            stamp=stamp,
            allow_backfill=(target_station is None),
        )
    doc = dict(schema=SCHEMA, updated=stamp, stations=stations)
    payload = json.dumps(doc, allow_nan=False).encode()
    model.require(len(payload) <= model.LIMIT_BYTES and shutil.disk_usage(OUT.parent).free > 512 << 20, "output_capacity")
    with tempfile.NamedTemporaryFile(dir=OUT.parent, delete=False) as f:
        try:
            f.write(payload)
            f.flush()
            os.chmod(f.name, 0o644)
            os.replace(f.name, OUT)
        finally:
            Path(f.name).unlink(missing_ok=True)
    return doc


if __name__ == "__main__":
    signal.alarm(240)
    build()
    page = OUT.with_name("seb_bsm.html")
    if not page.exists():
        page.symlink_to("../scripts/seb_bsm_assets/board.html")
