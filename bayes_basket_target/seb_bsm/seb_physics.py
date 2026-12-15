import math
from typing import List, Optional, Sequence, Tuple
from .schemas import PriorConfig, TerrainProfile, HourlyForecast, ObservationFrame, SEBFluxState
from .terrain_profiles import is_angle_in_sector

_DRY_LITHOMETEOR_SUBSTRINGS = ("HZ", "FU", "DU", "SA", "SS", "DS", "VA", "PO")
_WET_FOG_MIST_SUBSTRINGS = ("BR", "FG")
_PRECIP_SUBSTRINGS = ("RA", "DZ", "SN", "SG", "PL", "GR", "GS", "IC", "UP")
_FROZEN_WX_SUBSTRINGS = ("SN", "SG", "PL", "IC", "FZ")


def has_dry_lithometeor(wx_phenomena: Sequence[str]) -> bool:
    """识别干霾、烟幕、浮尘、扬沙、沙尘暴及组合现象（如 FUHZ, HZFU, BLDU, +SS）。"""
    return any(
        (not w.startswith("VC")) and any(sub in w for sub in _DRY_LITHOMETEOR_SUBSTRINGS)
        for w in wx_phenomena
    )


def has_wet_mist_or_fog(wx_phenomena: Sequence[str]) -> bool:
    """识别本场轻雾与浓雾/冻雾/浅雾（BR, FG, MIFG, BCFG, PRFG, FZFG）。"""
    return any(
        (not w.startswith("VC")) and any(sub in w for sub in _WET_FOG_MIST_SUBSTRINGS)
        for w in wx_phenomena
    )


def frame_has_station_precip(obs: ObservationFrame) -> bool:
    """识别本场实况液态/固态降水（兼容毫米雨量与全球 METAR/ASOS 降水天气码）。"""
    if obs.precip_obs_mm > 0.0:
        return True
    return any(
        (not w.startswith("VC")) and any(sub in w for sub in _PRECIP_SUBSTRINGS)
        for w in obs.wx_phenomena
    )


def has_freezing_or_snow_wx(wx_phenomena: Sequence[str]) -> bool:
    """识别降雪、冰粒、冻雨、冻雾等冰相过程（用于 0°C 融雪潜热钉死与雪面反照率保护）。"""
    return any(
        (not w.startswith("VC")) and any(sub in w for sub in _FROZEN_WX_SUBSTRINGS)
        for w in wx_phenomena
    )


def snow_melt_pin_strength(t_obs_c: Optional[float], snow_seen_today: bool, frozen_now: bool) -> float:
    """0°C 融雪潜热钉强度：P1 `phi[22]` 与看板 G6/R11 共用的唯一定义。

    当天已出现冰相天气（SN/SG/PL/IC/FZ）且当前实况落在 [-2.5, 3.0]°C 融冰带内时，
    按以 0.3°C 为中心的高斯核取值（当前仍在降雪/冻相为满强度，否则 0.65），无锁存。
    """
    if not snow_seen_today or t_obs_c is None:
        return 0.0
    t = float(t_obs_c)
    if not (-2.5 <= t <= 3.0):
        return 0.0
    kern = math.exp(-(((t - 0.3) / 1.8) ** 2))
    return min(1.2, kern * (1.0 if frozen_now else 0.65))


def has_upper_air_forecast(fcst: HourlyForecast) -> bool:
    return any(v is not None for v in (fcst.d1_t925_c, fcst.d1_t850_c, fcst.d1_t700_c))


def compute_zero_crossing_hours(
    forecasts: List[HourlyForecast], fallback_sunset: float = 17.5
) -> Tuple[float, float, float]:
    """
    从当日盘前逐小时预报动态计算 (t_sunrise, t_cutoff, t_sunset)：
    - t_cutoff（有效升温关门时刻）：午后太阳高度角跌破 18°（高纬冬季太阳正午高度不足时按 0.55×noon_elev 自适应）
      或预报短波辐射跌破 220 W/m²（仅当日峰辐射 > 220 W/m² 时参与判定）的较早者；
    - t_sunset：午后太阳高度角过 0° 时刻（未覆盖时回退 fallback_sunset）。
    """
    if not forecasts:
        sunset = fallback_sunset
        return max(5.0, sunset - 11.5), max(13.0, sunset - 1.2), sunset

    fc_sorted = sorted(forecasts, key=lambda x: x.local_hour)
    noon_idx = max(range(len(fc_sorted)), key=lambda i: fc_sorted[i].solar_elevation_deg)
    t_noon = fc_sorted[noon_idx].local_hour
    noon_elev = fc_sorted[noon_idx].solar_elevation_deg

    t_sunrise: Optional[float] = None
    for i in range(noon_idx):
        f0, f1 = fc_sorted[i], fc_sorted[i + 1]
        if f0.solar_elevation_deg < 0.0 <= f1.solar_elevation_deg:
            denom = max(f1.solar_elevation_deg - f0.solar_elevation_deg, 1e-6)
            t_sunrise = f0.local_hour + (0.0 - f0.solar_elevation_deg) / denom * (f1.local_hour - f0.local_hour)
            break
    if t_sunrise is None:
        t_sunrise = max(4.5, t_noon - 6.0)

    t_sunset: Optional[float] = None
    for i in range(noon_idx, len(fc_sorted) - 1):
        f0, f1 = fc_sorted[i], fc_sorted[i + 1]
        if f0.solar_elevation_deg >= 0.0 > f1.solar_elevation_deg:
            denom = max(f0.solar_elevation_deg - f1.solar_elevation_deg, 1e-6)
            t_sunset = f0.local_hour + f0.solar_elevation_deg / denom * (f1.local_hour - f0.local_hour)
            break
    if t_sunset is None:
        t_sunset = fallback_sunset

    # v2.2: 废除 d1_rad_wm2 < 220 导致冬季/阴天中午 12:30 早关门的缺陷。
    # 以太阳高度角跌破 min(12°, 0.40×noon_elev) 为基础，且绝不早于 P0 日型峰值后 0.75h。
    elev_thresh = min(12.0, 0.40 * noon_elev) if noon_elev > 2.0 else 0.0
    t_elev_cut: Optional[float] = None
    for i in range(noon_idx, len(fc_sorted) - 1):
        f0, f1 = fc_sorted[i], fc_sorted[i + 1]
        if f0.solar_elevation_deg >= elev_thresh > f1.solar_elevation_deg:
            denom = max(f0.solar_elevation_deg - f1.solar_elevation_deg, 1e-6)
            t_elev_cut = f0.local_hour + (f0.solar_elevation_deg - elev_thresh) / denom * (f1.local_hour - f0.local_hour)
            break

    day_fc = [f for f in fc_sorted if t_sunrise <= f.local_hour <= min(23.0, t_sunset + 2.0)] or fc_sorted
    t_p0_peak = max(day_fc, key=lambda f: f.p0_temp_c).local_hour
    base_cut = t_elev_cut if t_elev_cut is not None else max(t_noon + 2.0, t_sunset - 0.75)
    t_cutoff = max(base_cut, t_p0_peak + 0.75)
    t_cutoff = max(t_noon + 1.5, min(max(t_noon + 1.5, t_sunset + 0.5), t_cutoff))
    return t_sunrise, t_cutoff, t_sunset


def compute_solar_thermal_progress(
    forecasts: Optional[List[HourlyForecast]],
    local_hour: float,
    fallback_sunset: float = 17.5,
) -> Tuple[float, float, float, float]:
    """计算连续太阳热力进度 tau(h) in [0, 1]，自适应全球全纬度冬夏与偏西时区站。

    返回 (tau, t_sunrise, t_cutoff, t_sunset)。
    """
    t_sr, t_cut, t_ss = compute_zero_crossing_hours(forecasts or [], fallback_sunset=fallback_sunset)
    if local_hour <= t_sr:
        return 0.0, t_sr, t_cut, t_ss
    if local_hour >= t_cut:
        return 1.0, t_sr, t_cut, t_ss
    span = max(t_cut - t_sr, 1.0)
    if not forecasts:
        return max(0.0, min(1.0, (local_hour - t_sr) / span)), t_sr, t_cut, t_ss

    # Integrate max(0, sin(solar_elevation)) on 15-min grid from t_sr to t_cut
    n_steps = max(8, int(round(span * 4.0)))
    dt = span / n_steps
    cum = [0.0]
    prev_s = max(0.0, math.sin(math.radians(interpolate_hourly_forecast(forecasts, t_sr).solar_elevation_deg)))
    for i in range(1, n_steps + 1):
        hh = t_sr + i * dt
        cur_s = max(0.0, math.sin(math.radians(interpolate_hourly_forecast(forecasts, hh).solar_elevation_deg)))
        cum.append(cum[-1] + 0.5 * (prev_s + cur_s) * dt)
        prev_s = cur_s
    tot = cum[-1]
    if tot <= 0.05:
        # Polar winter / near-zero solar elevation fallback: smooth linear progress
        return max(0.0, min(1.0, (local_hour - t_sr) / span)), t_sr, t_cut, t_ss
    pos = (local_hour - t_sr) / dt
    idx = min(n_steps - 1, max(0, int(pos)))
    frac = max(0.0, min(1.0, pos - idx))
    val = cum[idx] + frac * (cum[idx + 1] - cum[idx])
    return max(0.0, min(1.0, val / tot)), t_sr, t_cut, t_ss


def _interp_opt(v0: Optional[float], v1: Optional[float], w: float) -> Optional[float]:
    if v0 is not None and v1 is not None:
        return v0 + w * (v1 - v0)
    return v0 if v0 is not None else v1


def interpolate_hourly_forecast(
    forecasts: List[HourlyForecast], target_hour: float
) -> HourlyForecast:
    """线性插值获取任意半点/整点时刻的盘前基准物理预报（支持 925/850/700hPa 与 BLH）"""
    if not forecasts:
        raise ValueError("HourlyForecast 列表不能为空")
    forecasts_sorted = sorted(forecasts, key=lambda x: x.local_hour)
    if target_hour <= forecasts_sorted[0].local_hour:
        return forecasts_sorted[0]
    if target_hour >= forecasts_sorted[-1].local_hour:
        return forecasts_sorted[-1]

    for i in range(len(forecasts_sorted) - 1):
        f0, f1 = forecasts_sorted[i], forecasts_sorted[i + 1]
        if f0.local_hour <= target_hour <= f1.local_hour:
            span = max(f1.local_hour - f0.local_hour, 1e-6)
            w = (target_hour - f0.local_hour) / span
            return HourlyForecast(
                local_hour=target_hour,
                solar_elevation_deg=f0.solar_elevation_deg + w * (f1.solar_elevation_deg - f0.solar_elevation_deg),
                p0_temp_c=f0.p0_temp_c + w * (f1.p0_temp_c - f0.p0_temp_c),
                d1_rad_wm2=f0.d1_rad_wm2 + w * (f1.d1_rad_wm2 - f0.d1_rad_wm2),
                d1_cloud_total_pct=f0.d1_cloud_total_pct + w * (f1.d1_cloud_total_pct - f0.d1_cloud_total_pct),
                d1_rh_pct=f0.d1_rh_pct + w * (f1.d1_rh_pct - f0.d1_rh_pct),
                d1_dewpoint_c=f0.d1_dewpoint_c + w * (f1.d1_dewpoint_c - f0.d1_dewpoint_c),
                d1_precip_mm=f0.d1_precip_mm + w * (f1.d1_precip_mm - f0.d1_precip_mm),
                d1_t850_c=_interp_opt(f0.d1_t850_c, f1.d1_t850_c, w),
                d1_t700_c=_interp_opt(f0.d1_t700_c, f1.d1_t700_c, w),
                d1_t925_c=_interp_opt(f0.d1_t925_c, f1.d1_t925_c, w),
                d1_blh_m=_interp_opt(f0.d1_blh_m, f1.d1_blh_m, w),
            )
    return forecasts_sorted[-1]


def resolve_radiation_forecast(
    fcst: HourlyForecast,
    obs: ObservationFrame,
    forecasts: Optional[List[HourlyForecast]],
) -> HourlyForecast:
    """将卫星短波实测对齐到同相位 HourlyForecast（L3 前一小时均值对齐 valid_end_hour，L2 10m 瞬时扫描对齐 scan_hour+0.5）。"""
    if forecasts and obs.sat_ref_hour is not None:
        return interpolate_hourly_forecast(forecasts, float(obs.sat_ref_hour))
    return fcst


def compute_inversion_strength(
    terrain: TerrainProfile, fcst: HourlyForecast, temp_2m_c: float
) -> float:
    """
    v2.3 全高度层自适应高空逆温盖强度计算：
    - 低海拔站 (<550m) 同时评估 T_925 (760m 浅薄辐射雾/冻雾逆温) 与 T_850 (1500m)，取较强逆温盖；
    - 中海拔站 (550~950m) 使用 T_850；高海拔站 (>=950m) 自动切换至 T_700；
    - 季节自适应递减率（冷季 5.0°C/km 平滑过渡至暖季 6.4°C/km）；
    - 若目标层全部缺省，返回中性值 0.0。
    """
    warm_frac = max(0.0, min(1.0, (temp_2m_c - 5.0) / 15.0))
    lapse_rate = 5.0 + 1.4 * warm_frac

    candidates: List[float] = []
    if terrain.inversion_ref_level == "700" or terrain.elevation_m >= 950.0:
        if fcst.d1_t700_c is not None:
            dz_km = max(0.2, (3000.0 - terrain.elevation_m) / 1000.0)
            candidates.append((fcst.d1_t700_c - temp_2m_c) + dz_km * lapse_rate)
        elif fcst.d1_t850_c is not None:
            dz_km = max(0.2, (1500.0 - terrain.elevation_m) / 1000.0)
            candidates.append((fcst.d1_t850_c - temp_2m_c) + dz_km * lapse_rate)
    else:
        if terrain.elevation_m < 550.0 and fcst.d1_t925_c is not None:
            dz_925 = max(0.15, (760.0 - terrain.elevation_m) / 1000.0)
            candidates.append((fcst.d1_t925_c - temp_2m_c) + dz_925 * lapse_rate)
        if fcst.d1_t850_c is not None:
            dz_850 = max(0.2, (1500.0 - terrain.elevation_m) / 1000.0)
            candidates.append((fcst.d1_t850_c - temp_2m_c) + dz_850 * lapse_rate)
        elif fcst.d1_t700_c is not None:
            dz_700 = max(0.2, (3000.0 - terrain.elevation_m) / 1000.0)
            candidates.append((fcst.d1_t700_c - temp_2m_c) + dz_700 * lapse_rate)

    if not candidates:
        return 0.0
    return max(-4.0, min(10.0, max(candidates)))


def compute_seb_flux_state(
    prior: PriorConfig,
    terrain: TerrainProfile,
    fcst: HourlyForecast,
    obs_history: List[ObservationFrame],
    forecasts: Optional[List[HourlyForecast]] = None,
    event_month: Optional[int] = None,
) -> SEBFluxState:
    """
    全地形全气候感知版地表能量收支（SEB）实时微分求解器（v2.3）：
    H = Sn + Ln - LE - G + ΔA (含暖平流、背风坡焚风、海湖风锋、冷锋、沙尘削峰与冰点融雪锁温)
    """
    curr = obs_history[-1]
    tau, sunrise_h, _, _ = compute_solar_thermal_progress(
        forecasts, curr.local_hour, fallback_sunset=prior.sunset_hour
    )
    morn_ceil_h = max(8.5, min(10.0, sunrise_h + 1.5))

    # 1. G0 夜间底座热储优势 (°C)：自适应高纬晚日出与早日出晨底窗口
    night_obs = [o for o in obs_history if o.local_hour <= morn_ceil_h]
    delta_g0_c: Optional[float] = None
    if night_obs:
        tmin_night = min(o.temp_obs_c for o in night_obs)
        if len(night_obs) >= 3:
            dt_span = max(night_obs[-1].local_hour - night_obs[0].local_hour, 1.0)
            night_cooling_slope = (night_obs[-1].temp_obs_c - night_obs[0].temp_obs_c) / dt_span
        else:
            night_cooling_slope = -0.2
        flat_bonus = 0.35 if night_cooling_slope >= -0.08 else 0.0

        if forecasts:
            night_fcsts = [f for f in forecasts if f.local_hour <= morn_ceil_h]
            if night_fcsts:
                p0_tmin = min(f.p0_temp_c for f in night_fcsts)
                delta_g0_c = tmin_night - p0_tmin

        if delta_g0_c is not None:
            if delta_g0_c <= -1.2:
                # 严格锁死为辐射冷坑：不给底座热储与走平加分
                g0_base_bonus_c = 0.0
            else:
                g0_base_bonus_c = max(0.0, delta_g0_c * 0.35) + flat_bonus
        else:
            g0_base_bonus_c = max(0.0, (tmin_night - prior.clim_tmin_c) * 0.25) + flat_bonus
    else:
        delta_g0_c = curr.temp_obs_c - fcst.p0_temp_c
        g0_base_bonus_c = 0.0 if delta_g0_c <= -1.2 else max(0.0, delta_g0_c * 0.3)

    # 2. 自适应逆温层强度 (925 / 850 / 700hPa)
    inversion_strength_c = compute_inversion_strength(terrain, fcst, curr.temp_obs_c)

    # 3. Sn 有效短波收入算子（覆盖干霾/沙尘组合码与冰雪高反照率）
    has_haze = has_dry_lithometeor(curr.wx_phenomena)
    has_mist_fog = has_wet_mist_or_fog(curr.wx_phenomena)
    had_snow_or_fz = any(has_freezing_or_snow_wx(o.wx_phenomena) for o in obs_history)
    melting_pin_active = (-1.5 <= curr.temp_obs_c <= 2.2) and had_snow_or_fz

    if fcst.solar_elevation_deg <= 2.0:
        sn_shortwave_drive = 0.0
    else:
        sin_elev = max(0.0, math.sin(math.radians(fcst.solar_elevation_deg)))
        rad_fcst = resolve_radiation_forecast(fcst, curr, forecasts)
        if curr.sat_rad_wm2 is not None and rad_fcst.d1_rad_wm2 > 20.0:
            rad_ratio = curr.sat_rad_wm2 / rad_fcst.d1_rad_wm2
            if curr.low_cloud_pct <= 45.0 and has_haze and not has_mist_fog:
                # 强沙尘暴/低能见度浮尘（vis < 2500m）严禁虚抬透光保底率
                if curr.vis_m >= 2500.0:
                    effective_ratio = max(rad_ratio, terrain.haze_forward_scatter_Floor) * 0.94
                else:
                    effective_ratio = min(rad_ratio, 0.72)
            else:
                effective_ratio = rad_ratio
            sn_shortwave_drive = max(-1.2, min(1.2, (effective_ratio - 1.0) * 1.15 * sin_elev))
        else:
            obs_trans = (1.0 - 0.68 * (curr.low_cloud_pct / 100.0)) * min(1.0, 0.72 + 0.28 * (curr.vis_m / 6000.0))
            fc_trans = max(0.28, 1.0 - 0.55 * (fcst.d1_cloud_total_pct / 100.0))
            rel_ratio = obs_trans / fc_trans
            if curr.low_cloud_pct <= 45.0 and has_haze and not has_mist_fog and curr.vis_m >= 2500.0:
                rel_ratio = max(rel_ratio, 0.90)
            sn_shortwave_drive = max(-0.75, min(0.75, (rel_ratio - 1.0) * 0.75 * sin_elev))
        if melting_pin_active:
            sn_shortwave_drive = min(sn_shortwave_drive, 0.22)

    # 4. Ln 云雾霾长波温室保温算子
    cloud_blanket = curr.low_cloud_pct / 100.0
    aerosol_blanket = max(0.0, min(1.0, (5000.0 - curr.vis_m) / 3500.0))
    ln_longwave_lock = min(1.0, 0.65 * cloud_blanket + 0.55 * aerosol_blanket)

    # 5. LE 蒸发/融雪潜热拖累算子
    dd_obs = max(0.0, curr.temp_obs_c - curr.dewpoint_obs_c)
    is_raining = frame_has_station_precip(curr)
    fc_raining = fcst.d1_precip_mm >= 0.2
    if is_raining:
        le_raw = 0.35 if fc_raining else 0.75
    elif has_mist_fog and dd_obs <= 1.8:
        le_raw = 0.35 * (1.0 - dd_obs / 2.5)
    elif dd_obs >= 4.0 or (has_haze and curr.rh_obs_pct <= 70.0):
        le_raw = 0.0
    else:
        dd_fc = max(0.0, fcst.p0_temp_c - fcst.d1_dewpoint_c)
        le_raw = max(0.0, 0.16 * (1.0 - dd_obs / 4.0)) if dd_obs < dd_fc - 0.5 else 0.0
    if melting_pin_active:
        le_raw = max(le_raw, 0.45)
    # 阶段 B：按 10 年 MERRA-2 当月土壤湿度动态调节潜热拖累权重（干夏减压、湿季保压）
    eff_soil_sens = terrain.soil_latent_sensitivity
    if event_month is not None and terrain.monthly_climate_context:
        m_ctx = terrain.monthly_climate_context.get(str(event_month)) or {}
        m_soil = m_ctx.get("soil_wetness_p50")
        if m_soil is not None:
            m_sens = max(0.72, min(1.25, 0.70 + 0.54 * float(m_soil)))
            eff_soil_sens = 0.5 * eff_soil_sens + 0.5 * m_sens
    le_latent_drag = le_raw * eff_soil_sens

    # 6. ΔA 地形感知水平平流与垂直下沉算子
    qnh_trend_hpah = 0.0
    qnh_frames = [o for o in obs_history if o.qnh_hpa is not None and o.local_hour >= curr.local_hour - 2.5]
    if len(qnh_frames) >= 2:
        dt_q = max(qnh_frames[-1].local_hour - qnh_frames[0].local_hour, 0.5)
        qnh_trend_hpah = (qnh_frames[-1].qnh_hpa - qnh_frames[0].qnh_hpa) / dt_q

    dew_excess_c = curr.dewpoint_obs_c - fcst.d1_dewpoint_c
    dew_1h_change = 0.0
    temp_1h_slope = 0.0
    if len(obs_history) >= 2:
        prev = obs_history[-2]
        dt_h = max(curr.local_hour - prev.local_hour, 0.25)
        dew_1h_change = curr.dewpoint_obs_c - prev.dewpoint_obs_c
        temp_1h_slope = (curr.temp_obs_c - prev.temp_obs_c) / dt_h

    da_advection_drive = 0.0
    seabreeze_pull_cph = 0.0
    foehn_boost_cph = 0.0
    warm_sector_gain = 0.0

    wdir = curr.wind_dir_deg
    wspd = curr.wind_speed_mps

    # (a) 暖平流扇区匹配
    for rule in terrain.warm_advection_sectors:
        if is_angle_in_sector(wdir, rule.start_deg, rule.end_deg) and rule.min_speed_mps <= wspd <= rule.max_speed_mps:
            if (not rule.requires_drying) or dd_obs >= 4.0:
                warm_sector_gain += rule.advection_gain_cph * min(1.8, wspd / max(rule.min_speed_mps, 1.0))

    # 热带半日气压潮 (|lat|<=22°) 与高海拔站 (>=900m) 午间存在自然降压，收紧暖槽判据避免假阳性
    qnh_warm_thresh = -1.4 if (abs(terrain.latitude_deg) <= 22.0 or terrain.elevation_m >= 900.0) else -0.85
    if qnh_trend_hpah <= qnh_warm_thresh and dew_excess_c >= 1.2:
        da_advection_drive += 0.35

    # (b) 无日照自发超预期升温反推隐性暖平流
    if len(obs_history) >= 2:
        if (curr.sat_rad_wm2 is not None and curr.sat_rad_wm2 <= 25.0) and curr.low_cloud_pct >= 65.0:
            if temp_1h_slope >= 1.2:
                da_advection_drive += 0.55

    # (c) 山麓背风坡焚风 / 干下沉扇区匹配（与重合暖扇区取 max 去重，防止 Santa Ana / Berg 双重计分）
    for rule in terrain.foehn_downslope_sectors:
        if is_angle_in_sector(wdir, rule.start_deg, rule.end_deg) and rule.min_speed_mps <= wspd <= rule.max_speed_mps:
            if qnh_trend_hpah < 1.0 and ((not rule.requires_drying) or dd_obs >= 5.0):
                boost = rule.advection_gain_cph * min(2.0, max(0.8, wspd / max(rule.min_speed_mps, 1.0)))
                foehn_boost_cph += boost

    if foehn_boost_cph > 0.0 and warm_sector_gain > 0.0:
        da_advection_drive += max(warm_sector_gain, foehn_boost_cph)
    else:
        da_advection_drive += warm_sector_gain + foehn_boost_cph

    # (d) 沿海/大湖向岸风锋扇区匹配（太阳进度 tau >= 0.18 自适应开启；结合当月多年实测向岸风冷暖反转）
    # 中高纬冷凉气团 (<16°C) 或实测冬季湖/海风偏暖月份（如 CYYZ 12月 +0.14°C/h、ZSQD 12月 -0.003°C/h）
    # 不再误按夏季海风冷锋压温；强海风冷却月（如 LLBG 6月 -1.32°C/h、OEJN -1.07°C/h）按实测强度自适应放大
    monthly_on_dt: Optional[float] = None
    if event_month is not None and terrain.monthly_onshore_dt_cph:
        raw_on = terrain.monthly_onshore_dt_cph.get(str(event_month))
        if raw_on is not None:
            monthly_on_dt = float(raw_on)

    cool_air_marine_moderation = (
        abs(terrain.latitude_deg) >= 24.0
        and curr.temp_obs_c < 16.0
        and temp_1h_slope >= -0.1
        and curr.temp_obs_c >= fcst.p0_temp_c - 0.5
    )
    surging_warm_advection = (curr.temp_obs_c >= fcst.p0_temp_c + 0.8) and (temp_1h_slope >= 0.4)
    if tau >= 0.18 and not surging_warm_advection:
        for rule in terrain.seabreeze_onshore_sectors:
            if is_angle_in_sector(wdir, rule.start_deg, rule.end_deg) and wspd >= rule.min_speed_mps:
                # 1. 冬季大湖/暖海流反转月（实测向岸风温效 >= +0.05°C/h，如 CYYZ 12月）
                if monthly_on_dt is not None and monthly_on_dt >= 0.05 and curr.temp_obs_c < 14.0:
                    if temp_1h_slope >= 0.0:
                        warm_buf = min(0.25, monthly_on_dt) * min(1.5, wspd / max(rule.min_speed_mps, 1.0))
                        da_advection_drive += warm_buf
                    continue
                if cool_air_marine_moderation:
                    continue
                moist_ok = (not rule.requires_moistening) or (dew_1h_change >= 0.3 or curr.rh_obs_pct >= fcst.d1_rh_pct + 4.0)
                if moist_ok:
                    pull = rule.advection_gain_cph * min(1.8, wspd / rule.min_speed_mps)
                    if monthly_on_dt is not None:
                        if monthly_on_dt > -0.08:
                            # 实测中性过渡月（如 ZSQD/KORD 12月）：仅在实况真正在掉温时才保留全量冷却，否则衰减至 0.30x
                            if not (temp_1h_slope <= -0.3 and curr.temp_obs_c < fcst.p0_temp_c):
                                pull *= 0.30
                        elif monthly_on_dt <= -0.35:
                            # 实测强海风冷却月（如 LLBG/OEJN/ZSQD 6月）：温和放大至最高 1.35x
                            pull *= min(1.35, 1.0 + 0.45 * (abs(monthly_on_dt) - 0.35))
                    seabreeze_pull_cph += pull
                    da_advection_drive += pull

    # (e) 大尺度冷锋扇区匹配（支持气压升速 >= +0.8 hPa/h 或无压传感器/缓升压下强风实况骤冷兜底）
    traj_err = curr.temp_obs_c - fcst.p0_temp_c
    for rule in terrain.synoptic_cold_sectors:
        if is_angle_in_sector(wdir, rule.start_deg, rule.end_deg) and wspd >= rule.min_speed_mps:
            if (not rule.requires_qnh_rise) or qnh_trend_hpah >= 0.85:
                da_advection_drive += rule.advection_gain_cph * min(2.2, wspd / rule.min_speed_mps)
            elif wspd >= rule.min_speed_mps + 1.5 and traj_err <= -1.2 and temp_1h_slope <= -0.5:
                da_advection_drive += 0.70 * rule.advection_gain_cph * min(2.0, wspd / rule.min_speed_mps)

    net_sensible_anom_cph = (
        sn_shortwave_drive
        + 0.20 * ln_longwave_lock
        - le_latent_drag
        + da_advection_drive
    )

    return SEBFluxState(
        g0_base_bonus_c=round(g0_base_bonus_c, 3),
        sn_shortwave_drive=round(sn_shortwave_drive, 3),
        ln_longwave_lock=round(ln_longwave_lock, 3),
        le_latent_drag=round(le_latent_drag, 3),
        da_advection_drive=round(da_advection_drive, 3),
        inversion_strength_c=round(inversion_strength_c, 3),
        seabreeze_pull_cph=round(seabreeze_pull_cph, 3),
        foehn_boost_cph=round(foehn_boost_cph, 3),
        net_sensible_anom_cph=round(net_sensible_anom_cph, 3),
        delta_g0_c=round(delta_g0_c, 3) if delta_g0_c is not None else None,
    )
