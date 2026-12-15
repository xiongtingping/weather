import math
from typing import Dict, List, Optional, Tuple
from .schemas import (
    PriorConfig,
    TerrainArchetype,
    TerrainProfile,
    HourlyForecast,
    ObservationFrame,
    SEBFluxState,
    GateStatus,
)
from .seb_physics import (
    compute_inversion_strength,
    compute_solar_thermal_progress,
    frame_has_station_precip,
    has_dry_lithometeor,
    has_freezing_or_snow_wx,
    has_upper_air_forecast,
    has_wet_mist_or_fog,
    resolve_radiation_forecast,
    snow_melt_pin_strength,
)

ALL_GATE_KEYS: Tuple[str, ...] = (
    "gate1_advective_ignition",
    "gate2_cloud_breakup",
    "gate3_mist_to_haze_dry",
    "gate4_cold_precip_cap",
    "gate5_marine_outflow_cap",
    "gate6_snow_melt_pin_cap",
    "gate7_foehn_dryline_ignition",
    "gate8_nocturnal_warm_surge",
    "gate9_predawn_max_lock",
    "gate10_heat_dome_superheat",
    "gate11_arctic_low_sun_lw_lock",
)

REGIME_DESCRIPTIONS: Dict[str, str] = {
    "R1_COLD_POOL_LOCK": "R1 真·浓雾逆温死锁",
    "R2_SYNOPTIC_RAIN_OVC": "R2 大尺度锋面阴雨",
    "R3_WARM_ADV_HAZE_PLATEAU": "R3 暖夜平流破局+干霾锁台",
    "R4_CLEAN_BREAKUP_SURGE": "R4 破雾裂云晴空暴走",
    "R5_RADIATIVE_SWING": "R5 晴夜冷底+白天高日较差",
    "R6_LATE_BREAKUP": "R6 迟滞层云/温和海湖风压制",
    "R7_FOEHN_SUBSIDENCE": "R7 干暖焚风/干线绝热下沉",
    "R8_PREFRONTAL_CRASH": "R8 冷锋/强海湖风/雷暴腰斩",
    "R9_SUNNY_COLD_ADVECTION": "R9 晴空冷高压/强冷平流压温",
    "R10_NOCTURNAL_WARM_FRONT": "R10 暖锋输送带/夜间逆序冲顶",
    "R11_SNOW_MELT_ISOTHERMAL": "R11 积雪反照率/0°C融雪钉死",
    "R12_TROPICAL_CUMULUS_EQUIL": "R12 热带/盛夏副高湿热积云均衡",
    "R13_PREDAWN_FRONTAL_LOCK": "R13 凌晨锋前倒挂峰（全天走低）",
    "R14_HEAT_DOME_SUPERHEAT": "R14 副高热穹顶/干热超绝热暴晒",
    "R15_ARCTIC_LOW_SUN_LW": "R15 极寒/极低太阳角长波静稳",
    "R16_CONVECTIVE_SHOWER_REBOUND": "R16 午后局地热对流阵雨/过云反弹",
}

ALL_REGIME_KEYS: Tuple[str, ...] = tuple(REGIME_DESCRIPTIONS.keys())

_ARID_DUST_STATIONS = frozenset({"OEJN", "LLBG", "OPKC", "VILK", "LEMD", "LTAC", "ZBAA", "WSSS", "WMKK", "RPLL", "NZWN"})
_SNOW_FREE_MARITIME = frozenset({"FACT", "KLAX", "KSFO", "LLBG", "NZWN"})


def resolve_station_capabilities(terrain: TerrainProfile) -> Tuple[List[str], List[str]]:
    """返回站点全气候支持的能力白名单 (G1–G11, R1–R16)。

    若 `terrain.applicable_gates / applicable_regimes` 已由 2 年实况校准固化则直接读取；
    否则按地理/海拔/风扇区兜底派生。
    """
    abs_lat = abs(float(terrain.latitude_deg))
    elev = float(terrain.elevation_m)
    sid = str(terrain.station_id or "").upper()
    has_onshore = bool(terrain.seabreeze_onshore_sectors)
    has_foehn = bool(terrain.foehn_downslope_sectors)
    is_cold_snow_zone = ((abs_lat >= 28.0) or (elev >= 1400.0)) and (sid not in _SNOW_FREE_MARITIME)
    is_temperate_frontal = abs_lat >= 19.0
    is_arctic_low_sun = abs_lat >= 34.0 or elev >= 1400.0
    is_muggy_summer = abs_lat <= 42.0 and elev < 1000.0
    is_heat_dome_zone = elev < 1500.0 and abs_lat <= 50.0
    is_haze_or_dust_prone = (
        terrain.has_persistent_cold_pool
        or sid in _ARID_DUST_STATIONS
        or abs_lat >= 18.0
    )

    if terrain.applicable_gates:
        gates = [g for g in ALL_GATE_KEYS if g in set(terrain.applicable_gates)]
    else:
        gates = []
        if terrain.has_persistent_cold_pool or is_temperate_frontal or elev >= 600.0:
            gates.append("gate1_advective_ignition")
        gates.append("gate2_cloud_breakup")
        if is_haze_or_dust_prone:
            gates.append("gate3_mist_to_haze_dry")
        gates.append("gate4_cold_precip_cap")
        if has_onshore or terrain.convective_outflow_sensitive:
            gates.append("gate5_marine_outflow_cap")
        if is_cold_snow_zone:
            gates.append("gate6_snow_melt_pin_cap")
        if has_foehn:
            gates.append("gate7_foehn_dryline_ignition")
        if is_temperate_frontal:
            gates.append("gate8_nocturnal_warm_surge")
            gates.append("gate9_predawn_max_lock")
        if is_heat_dome_zone:
            gates.append("gate10_heat_dome_superheat")
        if is_arctic_low_sun and sid not in _SNOW_FREE_MARITIME:
            gates.append("gate11_arctic_low_sun_lw_lock")

    if terrain.applicable_regimes:
        regimes = [r for r in ALL_REGIME_KEYS if r in set(terrain.applicable_regimes)]
    else:
        regimes = []
        if terrain.has_persistent_cold_pool or is_temperate_frontal or elev >= 600.0:
            regimes.append("R1_COLD_POOL_LOCK")
        regimes.extend([
            "R2_SYNOPTIC_RAIN_OVC",
            "R3_WARM_ADV_HAZE_PLATEAU",
            "R4_CLEAN_BREAKUP_SURGE",
        ])
        if abs_lat >= 15.0 or elev >= 700.0:
            regimes.append("R5_RADIATIVE_SWING")
        regimes.append("R6_LATE_BREAKUP")
        if has_foehn:
            regimes.append("R7_FOEHN_SUBSIDENCE")
        regimes.append("R8_PREFRONTAL_CRASH")
        if abs_lat >= 20.0:
            regimes.append("R9_SUNNY_COLD_ADVECTION")
        if is_temperate_frontal:
            regimes.append("R10_NOCTURNAL_WARM_FRONT")
        if is_cold_snow_zone:
            regimes.append("R11_SNOW_MELT_ISOTHERMAL")
        if is_muggy_summer:
            regimes.append("R12_TROPICAL_CUMULUS_EQUIL")
        if is_temperate_frontal:
            regimes.append("R13_PREDAWN_FRONTAL_LOCK")
        if is_heat_dome_zone:
            regimes.append("R14_HEAT_DOME_SUPERHEAT")
        if is_arctic_low_sun and sid not in _SNOW_FREE_MARITIME:
            regimes.append("R15_ARCTIC_LOW_SUN_LW")
        regimes.append("R16_CONVECTIVE_SHOWER_REBOUND")

    return gates, regimes


def resolve_daily_active_capabilities(
    terrain: TerrainProfile,
    forecasts: Optional[List[HourlyForecast]] = None,
) -> Tuple[List[str], List[str], List[str], List[str], List[str], List[str]]:
    """在站点气候支持集基础上，按当日预报温湿背景与太阳高度角切分「当日激活」与「当季休眠」。

    返回:
      (station_gates, station_regimes, active_gates, active_regimes, dormant_gates, dormant_regimes)
    - 避免冬季给 35°C 热穹顶或热带湿热积云混入底权，也避免盛夏给 0°C 融雪或极寒长波混入底权；
    - 看板据此清晰区分：正常激活 / 当季休眠（柔和灰）/ 本站未启用（虚线灰）。
    """
    st_gates, st_regimes = resolve_station_capabilities(terrain)
    if not forecasts:
        return st_gates, st_regimes, list(st_gates), list(st_regimes), [], []

    p0_temps = [float(f.p0_temp_c) for f in forecasts]
    d1_dews = [float(f.d1_dewpoint_c) for f in forecasts]
    noon_elev = max(float(f.solar_elevation_deg) for f in forecasts)
    t_min_fc = min(p0_temps)
    t_max_fc = max(p0_temps)
    dew_max_fc = max(d1_dews)

    dormant_g: set[str] = set()
    dormant_r: set[str] = set()

    # 1. 0°C 融雪相变：当日预报最低温 > 7.0°C 且最高温 > 11.0°C 时当季休眠
    if t_min_fc > 7.0 and t_max_fc > 11.0:
        dormant_g.add("gate6_snow_melt_pin_cap")
        dormant_r.add("R11_SNOW_MELT_ISOTHERMAL")

    # 2. 副高热穹顶 / 沙漠干热超绝热：当日预报最高温 < 26.0°C 时当季休眠
    if t_max_fc < 26.0:
        dormant_g.add("gate10_heat_dome_superheat")
        dormant_r.add("R14_HEAT_DOME_SUPERHEAT")

    # 3. 极寒 / 极低太阳角长波静稳：正午太阳高度角 >= 18° 且预报最低温 > -3.0°C 时当季休眠
    if noon_elev >= 18.0 and t_min_fc > -3.0:
        dormant_g.add("gate11_arctic_low_sun_lw_lock")
        dormant_r.add("R15_ARCTIC_LOW_SUN_LW")

    # 4. 热带/盛夏湿热积云均衡：非低纬站若当日预报最高温 < 24.0°C 或露点 < 16.0°C 时当季休眠
    if abs(float(terrain.latitude_deg)) > 20.0 and (t_max_fc < 24.0 or dew_max_fc < 16.0):
        dormant_r.add("R12_TROPICAL_CUMULUS_EQUIL")

    # 5. 浓雾冷池死锁：当日最低温 >= 23.0°C（盛夏热带酷暑夜）时当季休眠
    if t_min_fc >= 23.0:
        dormant_r.add("R1_COLD_POOL_LOCK")

    # 6. 午后局地热对流阵雨：冷季高纬低温（最高温 < 12.0°C）时当季休眠
    if t_max_fc < 12.0:
        dormant_r.add("R16_CONVECTIVE_SHOWER_REBOUND")

    active_gates = [g for g in st_gates if g not in dormant_g]
    active_regimes = [r for r in st_regimes if r not in dormant_r]
    dormant_gates = [g for g in st_gates if g in dormant_g]
    dormant_regimes = [r for r in st_regimes if r in dormant_r]
    return st_gates, st_regimes, active_gates, active_regimes, dormant_gates, dormant_regimes


def _frame_has_station_precip(obs: ObservationFrame) -> bool:
    return frame_has_station_precip(obs)


def update_turning_point_gates(
    gates: GateStatus,
    terrain: TerrainProfile,
    fcst: HourlyForecast,
    obs_history: List[ObservationFrame],
    seb: SEBFluxState,
    forecasts: Optional[List[HourlyForecast]] = None,
    fallback_sunset: float = 17.5,
) -> GateStatus:
    """
    全站自适应八大物理转正/封顶节点更新（G1–G8, v2.4）：
    - 按站点 `applicable_gates` 白名单启停节点（非本站适用节点恒为 False）；
    - 太阳热力进度 tau(h) 取代固定钟表时，支持全节点物理相变可逆复位；
    - 新增 G6 冰雪融化 0°C 潜热钉死、G7 背风坡焚风/干线点火、G8 非日间夜间暖锋冲顶。
    """
    _, _, active_gates, _, _, _ = resolve_daily_active_capabilities(terrain, forecasts)
    active_gset = set(active_gates)
    curr = obs_history[-1]
    traj_err = curr.temp_obs_c - fcst.p0_temp_c
    tau, sunrise_h, cutoff_h, sunset_h = compute_solar_thermal_progress(
        forecasts, curr.local_hour, fallback_sunset=fallback_sunset
    )
    noon_h = 0.5 * (sunrise_h + cutoff_h)

    if len(obs_history) >= 2:
        dt_h = max(curr.local_hour - obs_history[-2].local_hour, 0.25)
        slope_cph = (curr.temp_obs_c - obs_history[-2].temp_obs_c) / dt_h
        dew_slope_cph = (curr.dewpoint_obs_c - obs_history[-2].dewpoint_obs_c) / dt_h
    else:
        slope_cph = 0.0
        dew_slope_cph = 0.0

    is_raining = frame_has_station_precip(curr)
    synoptic_da = seb.da_advection_drive - seb.seabreeze_pull_cph
    strong_cold_adv = synoptic_da <= -0.85
    rad_fcst = resolve_radiation_forecast(fcst, curr, forecasts)

    # G1：无日照暖平流/混合破局转正
    if "gate1_advective_ignition" in active_gset:
        in_g1_window = (0.02 <= tau <= 0.45) if forecasts else (8.5 <= curr.local_hour <= 11.5)
        if not gates.gate1_advective_ignition and in_g1_window and not is_raining:
            if curr.sat_rad_wm2 is not None and rad_fcst.d1_rad_wm2 >= 80.0:
                truly_dim = curr.sat_rad_wm2 < min(65.0, 0.38 * rad_fcst.d1_rad_wm2)
            else:
                truly_dim = curr.low_cloud_pct >= 85.0 and fcst.solar_elevation_deg >= 8.0
            morn_min = min((o.temp_obs_c for o in obs_history if o.local_hour <= sunrise_h + 1.5), default=curr.temp_obs_c)
            cloud_ignition = (
                truly_dim
                and curr.low_cloud_pct >= 70.0
                and slope_cph >= 1.0
                and traj_err >= 0.5
                and (curr.temp_obs_c - morn_min) >= 1.2
            )
            adv_ignition = traj_err >= 0.8 and seb.da_advection_drive >= 0.30
            if cloud_ignition or adv_ignition:
                gates.gate1_advective_ignition = True
                gates.gate1_triggered_at = curr.local_hour
        elif gates.gate1_advective_ignition and strong_cold_adv and traj_err <= -0.5:
            gates.gate1_advective_ignition = False
    else:
        gates.gate1_advective_ignition = False

    # G2：云层撕裂相变破雾
    if "gate2_cloud_breakup" in active_gset:
        in_g2_window = (0.08 <= tau <= 0.92) if forecasts else (9.5 <= curr.local_hour <= 16.5)
        if not gates.gate2_cloud_breakup and in_g2_window:
            morn_frames = [o for o in obs_history[:-1] if o.local_hour >= max(6.0, sunrise_h - 1.0)]
            heavy_flags = [
                (o.low_cloud_pct >= 70.0 or o.vis_m <= 2500.0)
                for o in morn_frames
            ]
            heavy_cnt = sum(heavy_flags)
            if len(morn_frames) >= 3:
                # 常规多帧序列（如实盘半小时/整点报）：须至少持续 2 帧厚低云/浓雾，
                # 且晨间累计占比 >= 35% 或破云前紧邻连续 2 帧均为厚云/雾，避免晴天单帧过云误触发。
                recent_sustained = len(heavy_flags) >= 2 and heavy_flags[-1] and heavy_flags[-2]
                had_heavy_deck = heavy_cnt >= 2 and (
                    (heavy_cnt / len(morn_frames)) >= 0.35 or recent_sustained
                )
            elif morn_frames:
                # 稀疏早期序列（1–2 帧，如刚开盘或稀疏整点报）：须真满云(OVC)或低能见度/雾覆盖。
                had_heavy_deck = any(
                    o.low_cloud_pct >= 85.0
                    or o.vis_m <= 2500.0
                    or has_wet_mist_or_fog(o.wx_phenomena)
                    for o in morn_frames
                )
            else:
                had_heavy_deck = False
            min_morning_vis = min((o.vis_m for o in morn_frames), default=curr.vis_m)
            sat_confirms_sun = (
                curr.sat_rad_wm2 is None
                or rad_fcst.d1_rad_wm2 < 120.0
                or curr.sat_rad_wm2 >= max(150.0, 0.52 * rad_fcst.d1_rad_wm2)
            )
            if (
                had_heavy_deck
                and curr.low_cloud_pct <= 45.0
                and sat_confirms_sun
                and not is_raining
                and (curr.vis_m >= min_morning_vis + 300.0 or curr.vis_m >= 3000.0)
            ):
                gates.gate2_cloud_breakup = True
                gates.gate2_triggered_at = curr.local_hour
        elif gates.gate2_cloud_breakup:
            cloud_refilled = curr.low_cloud_pct >= 75.0 and (
                curr.sat_rad_wm2 is None or rad_fcst.d1_rad_wm2 < 80.0 or curr.sat_rad_wm2 < 0.60 * rad_fcst.d1_rad_wm2
            )
            if cloud_refilled or is_raining:
                gates.gate2_cloud_breakup = False

    # G3：雾转干霾/沙尘削峰换血
    if "gate3_mist_to_haze_dry" in active_gset:
        in_g3_window = (0.20 <= tau <= 0.96) if forecasts else (11.0 <= curr.local_hour <= 16.5)
        is_dry_aerosol_now = has_dry_lithometeor(curr.wx_phenomena) and (
            not has_wet_mist_or_fog(curr.wx_phenomena) or curr.rh_obs_pct <= 75.0
        )
        if not gates.gate3_mist_to_haze_dry and in_g3_window:
            morn_humid_frames = [o for o in obs_history if sunrise_h - 1.0 <= o.local_hour <= noon_h + 0.5]
            peak_morning_dew = max((o.dewpoint_obs_c for o in morn_humid_frames), default=curr.dewpoint_obs_c)
            had_morning_mist = any(
                has_wet_mist_or_fog(o.wx_phenomena) or o.vis_m <= 4500.0 for o in morn_humid_frames
            )
            dried_out = curr.rh_obs_pct <= 70.0 or (peak_morning_dew - curr.dewpoint_obs_c) >= 1.5
            auto_station_haze = had_morning_mist and dried_out and curr.vis_m <= 6500.0 and not is_raining
            if (is_dry_aerosol_now and dried_out) or auto_station_haze:
                gates.gate3_mist_to_haze_dry = True
                gates.gate3_triggered_at = curr.local_hour
        elif gates.gate3_mist_to_haze_dry and curr.vis_m >= 8500.0 and not is_dry_aerosol_now:
            gates.gate3_mist_to_haze_dry = False
    else:
        gates.gate3_mist_to_haze_dry = False

    # G4：大尺度冷锋或实况降水硬封顶
    if "gate4_cold_precip_cap" in active_gset and curr.local_hour >= max(7.5, sunrise_h):
        recent_precip = any(
            frame_has_station_precip(o)
            for o in obs_history
            if o.local_hour >= curr.local_hour - 1.5
        )
        warming_recovery = (
            len(obs_history) >= 2
            and curr.temp_obs_c > obs_history[-2].temp_obs_c
            and not is_raining
            and not strong_cold_adv
        )
        if is_raining or strong_cold_adv:
            if not gates.gate4_cold_precip_cap:
                gates.gate4_triggered_at = curr.local_hour
            gates.gate4_cold_precip_cap = True
        elif gates.gate4_cold_precip_cap:
            cleared_dry = (not recent_precip) and (not strong_cold_adv) and (curr.low_cloud_pct < 85.0 or traj_err > -0.5)
            if warming_recovery or cleared_dry:
                gates.gate4_cold_precip_cap = False

    # G5：向岸海/湖风锋切入 或 TCU/CB/SQ 对流阵风锋软封顶
    if "gate5_marine_outflow_cap" in active_gset and (tau >= 0.18 or curr.local_hour >= sunrise_h):
        stalled_or_cooling = len(obs_history) >= 2 and curr.temp_obs_c <= obs_history[-2].temp_obs_c
        seabreeze_hit = tau >= 0.18 and (
            seb.seabreeze_pull_cph <= -0.45
            or (seb.seabreeze_pull_cph <= -0.30 and stalled_or_cooling)
        )
        gust_jump = (
            len(obs_history) >= 2
            and (curr.wind_speed_mps - obs_history[-2].wind_speed_mps) >= 3.0
        )
        convective_outflow_hit = (
            terrain.convective_outflow_sensitive
            and curr.has_convective_cloud
            and (
                (curr.wind_gust_mps is not None and curr.wind_gust_mps >= 7.0)
                or gust_jump
                or (len(obs_history) >= 2 and curr.temp_obs_c < obs_history[-2].temp_obs_c)
            )
        )
        if seabreeze_hit or convective_outflow_hit:
            if not gates.gate5_marine_outflow_cap:
                gates.gate5_triggered_at = curr.local_hour
            gates.gate5_marine_outflow_cap = True
        elif gates.gate5_marine_outflow_cap:
            rebounding = (
                len(obs_history) >= 2
                and curr.temp_obs_c > obs_history[-2].temp_obs_c
                and seb.seabreeze_pull_cph > -0.15
                and not (curr.has_convective_cloud and is_raining)
            )
            if rebounding:
                gates.gate5_marine_outflow_cap = False

    # G6：冰雪融化 / 0°C 冰点潜热钉死封顶（仅寒区/高海拔站）。
    # 与 P1 `phi[22]` 同源：逐帧读取唯一定义 snow_melt_pin_strength，无锁存、无独立温度带。
    if "gate6_snow_melt_pin_cap" in active_gset:
        had_snow_or_fz = any(has_freezing_or_snow_wx(o.wx_phenomena) for o in obs_history)
        pin_now = snow_melt_pin_strength(curr.temp_obs_c, had_snow_or_fz, has_freezing_or_snow_wx(curr.wx_phenomena))
        if pin_now > 0.0:
            if not gates.gate6_snow_melt_pin_cap:
                gates.gate6_triggered_at = curr.local_hour
            gates.gate6_snow_melt_pin_cap = True
        else:
            gates.gate6_snow_melt_pin_cap = False
    else:
        gates.gate6_snow_melt_pin_cap = False

    # G7：背风坡焚风 / 干线绝热下沉点火转正（仅 13 个背风坡/干线站）
    if "gate7_foehn_dryline_ignition" in active_gset:
        dd_obs = curr.temp_obs_c - curr.dewpoint_obs_c
        foehn_hit = seb.foehn_boost_cph >= 0.35 and dd_obs >= 5.0 and not is_raining and not strong_cold_adv
        if foehn_hit:
            if not gates.gate7_foehn_dryline_ignition:
                gates.gate7_triggered_at = curr.local_hour
            gates.gate7_foehn_dryline_ignition = True
        elif gates.gate7_foehn_dryline_ignition and (seb.foehn_boost_cph < 0.10 or is_raining or strong_cold_adv):
            gates.gate7_foehn_dryline_ignition = False
    else:
        gates.gate7_foehn_dryline_ignition = False

    # G8：非日间夜间暖锋逆序冲顶激活（仅温带锋面站）
    if "gate8_nocturnal_warm_surge" in active_gset:
        all_p0_peak_h = (
            max(forecasts, key=lambda f: f.p0_temp_c).local_hour
            if forecasts else 15.0
        )
        future_p0_max = max(
            (f.p0_temp_c for f in (forecasts or []) if f.local_hour >= curr.local_hour),
            default=fcst.p0_temp_c,
        )
        fc_night_peak = all_p0_peak_h >= sunset_h + 0.5 and (future_p0_max - fcst.p0_temp_c) >= 0.8
        late_warm_climb = (
            curr.local_hour >= cutoff_h - 0.5
            and curr.local_hour <= 22.5
            and (
                (slope_cph >= 0.4 and not strong_cold_adv)
                or (synoptic_da >= 0.25 and dew_slope_cph >= 0.3)
                or (fc_night_peak and slope_cph >= 0.0)
            )
        )
        if late_warm_climb or (curr.local_hour >= cutoff_h - 1.5 and fc_night_peak and traj_err >= -0.5):
            if not gates.gate8_nocturnal_warm_surge:
                gates.gate8_triggered_at = curr.local_hour
            gates.gate8_nocturnal_warm_surge = True
        elif gates.gate8_nocturnal_warm_surge and (strong_cold_adv or slope_cph <= -0.6):
            gates.gate8_nocturnal_warm_surge = False
    else:
        gates.gate8_nocturnal_warm_surge = False

    # G9：凌晨倒挂 / 跨日冷锋晨前锁顶（严格要求晨前峰确已压过日间预报峰，绝不误伤正常晴夜辐射降温晨底）
    if "gate9_predawn_max_lock" in active_gset:
        predawn_frames = [o for o in obs_history if o.local_hour <= min(7.0, sunrise_h)]
        if predawn_frames and tau >= 0.22:
            predawn_max = max(o.temp_obs_c for o in predawn_frames)
            fut_p0_max = max(
                (f.p0_temp_c for f in (forecasts or []) if f.local_hour >= curr.local_hour),
                default=fcst.p0_temp_c,
            )
            drop_from_predawn = predawn_max - curr.temp_obs_c
            if (
                drop_from_predawn >= 2.0
                and predawn_max >= fut_p0_max - 0.3
                and (predawn_max >= fut_p0_max + 0.4 or synoptic_da <= -0.45)
                and not gates.gate1_advective_ignition
                and not gates.gate7_foehn_dryline_ignition
            ):
                if not gates.gate9_predawn_max_lock:
                    gates.gate9_triggered_at = curr.local_hour
                gates.gate9_predawn_max_lock = True
            elif gates.gate9_predawn_max_lock and (
                curr.temp_obs_c >= predawn_max - 0.5
                or fut_p0_max >= predawn_max + 1.0
                or (slope_cph >= 1.0 and traj_err >= 0.5)
            ):
                gates.gate9_predawn_max_lock = False
    else:
        gates.gate9_predawn_max_lock = False

    # G10：副高热穹顶 / 沙漠干热超绝热暴晒转正
    if "gate10_heat_dome_superheat" in active_gset:
        dd_obs = curr.temp_obs_c - curr.dewpoint_obs_c
        blh_ok = fcst.d1_blh_m is None or fcst.d1_blh_m >= 1400.0
        heat_dome_hit = (
            tau >= 0.20
            and curr.temp_obs_c >= 31.0
            and dd_obs >= 11.0
            and curr.low_cloud_pct <= 35.0
            and not is_raining
            and not gates.gate4_cold_precip_cap
            and not gates.gate5_marine_outflow_cap
            and blh_ok
            and (seb.sn_shortwave_drive >= -0.15 or traj_err >= 0.3)
        )
        if heat_dome_hit:
            if not gates.gate10_heat_dome_superheat:
                gates.gate10_triggered_at = curr.local_hour
            gates.gate10_heat_dome_superheat = True
        elif gates.gate10_heat_dome_superheat and (is_raining or gates.gate4_cold_precip_cap or gates.gate5_marine_outflow_cap or curr.low_cloud_pct >= 70.0):
            gates.gate10_heat_dome_superheat = False
    else:
        gates.gate10_heat_dome_superheat = False

    # G11：极寒 / 极低太阳角长波主导锁温
    if "gate11_arctic_low_sun_lw_lock" in active_gset:
        noon_elev = max((f.solar_elevation_deg for f in (forecasts or [])), default=fcst.solar_elevation_deg)
        arctic_hit = (
            (curr.temp_obs_c <= -8.0 or noon_elev <= 13.5)
            and not gates.gate7_foehn_dryline_ignition
            and seb.da_advection_drive < 0.45
        )
        if arctic_hit:
            if not gates.gate11_arctic_low_sun_lw_lock:
                gates.gate11_triggered_at = curr.local_hour
            gates.gate11_arctic_low_sun_lw_lock = True
        elif gates.gate11_arctic_low_sun_lw_lock and (curr.temp_obs_c >= -3.0 and noon_elev > 15.0):
            gates.gate11_arctic_low_sun_lw_lock = False
    else:
        gates.gate11_arctic_low_sun_lw_lock = False

    return gates


def compute_initial_regime_priors(
    prior: PriorConfig, terrain: TerrainProfile, forecasts: List[HourlyForecast]
) -> Dict[str, float]:
    """结合站点气候支持集与当季激活集生成 16 大天气体制盘前先验（非适用/当季休眠体制严格为 0.0）"""
    _, _, _, active_regimes, _, _ = resolve_daily_active_capabilities(terrain, forecasts)
    active_set = set(active_regimes)

    sunrise_h, cutoff_h, sunset_h = (
        compute_solar_thermal_progress(forecasts, 12.0, fallback_sunset=prior.sunset_hour)[1:]
        if forecasts else (6.5, 16.5, 17.5)
    )
    morning_f = [f for f in forecasts if sunrise_h - 0.5 <= f.local_hour <= sunrise_h + 3.5] or forecasts[:3]
    mean_dd_morn = sum(max(0.0, f.p0_temp_c - f.d1_dewpoint_c) for f in morning_f) / max(len(morning_f), 1)
    mean_t_morn = sum(f.p0_temp_c for f in morning_f) / max(len(morning_f), 1)
    max_t_day = max((f.p0_temp_c for f in forecasts), default=mean_t_morn)
    min_t_day = min((f.p0_temp_c for f in forecasts), default=mean_t_morn)
    max_dew_day = max((f.d1_dewpoint_c for f in forecasts), default=10.0)
    noon_elev = max((f.solar_elevation_deg for f in forecasts), default=35.0)
    all_peak_h = max(forecasts, key=lambda f: f.p0_temp_c).local_hour if forecasts else 15.0
    day_peak_t = max((f.p0_temp_c for f in forecasts if f.local_hour >= 9.0), default=max_t_day)
    predawn_peak_t = max((f.p0_temp_c for f in forecasts if f.local_hour <= 7.0), default=min_t_day)

    inv_vals = []
    for f in morning_f:
        inv_v = compute_inversion_strength(terrain, f, f.p0_temp_c)
        if inv_v != 0.0:
            inv_vals.append(inv_v)
    mean_inv_morn = sum(inv_vals) / len(inv_vals) if inv_vals else 0.0
    total_rain = sum(f.d1_precip_mm for f in forecasts)

    logits: Dict[str, float] = {}
    if mean_t_morn >= 20.0:
        cold_pool_base = -2.6
    elif terrain.has_persistent_cold_pool:
        cold_pool_base = -0.35
    else:
        cold_pool_base = -1.35
    inv_term = 0.22 * max(0.0, min(6.0, mean_inv_morn - 1.5))

    raw_logits = {
        "R1_COLD_POOL_LOCK": (
            cold_pool_base
            - 1.0 * prior.rad_z
            + inv_term
            + (0.6 if mean_dd_morn < 2.0 else -0.5)
            - (1.5 if total_rain > 1.0 else 0.0)
        ),
        "R2_SYNOPTIC_RAIN_OVC": -0.7 * prior.rad_z + (1.0 if total_rain >= 2.5 else (0.35 if total_rain >= 0.4 else -0.6)),
        "R3_WARM_ADV_HAZE_PLATEAU": 0.20 - 0.25 * abs(prior.rad_z) + 0.12 * inv_term,
        "R4_CLEAN_BREAKUP_SURGE": 0.85 * prior.rad_z + 0.15,
        "R5_RADIATIVE_SWING": 1.0 * prior.rad_z - (0.6 if mean_dd_morn < 2.0 else 0.0),
        "R6_LATE_BREAKUP": (0.30 if terrain.seabreeze_onshore_sectors else -0.10) - 0.35 * abs(prior.rad_z + 0.3),
        "R7_FOEHN_SUBSIDENCE": (
            (0.55 if terrain.archetype == TerrainArchetype.PIEDMONT_FOEHN.value else 0.05)
            + 0.45 * prior.rad_z
            + (0.55 if mean_dd_morn > 5.0 else -0.5)
        ),
        "R8_PREFRONTAL_CRASH": (0.15 if (terrain.seabreeze_onshore_sectors or terrain.convective_outflow_sensitive) else -0.5) + (0.5 if total_rain > 1.0 else -0.4),
        "R9_SUNNY_COLD_ADVECTION": (0.35 if prior.rad_z > 0.2 and mean_t_morn < 12.0 else -0.75) - (0.6 if total_rain > 1.0 else 0.0),
        "R10_NOCTURNAL_WARM_FRONT": (0.85 if all_peak_h >= sunset_h + 0.5 else -1.10) + (0.3 if total_rain >= 0.5 else 0.0),
        # R11 不再因“盘前最高温接近 0°C”单独加分：融雪钉只由实况证据（与 P1 phi[22] 同源）驱动。
        "R11_SNOW_MELT_ISOTHERMAL": (0.0 if (-3.0 <= max_t_day <= 3.5) else -2.5),
        "R12_TROPICAL_CUMULUS_EQUIL": (
            (0.85 if abs(terrain.latitude_deg) <= 18.0 else (0.45 if max_t_day >= 28.0 and max_dew_day >= 21.0 else -0.35))
            - 0.20 * abs(prior.rad_z)
        ),
        "R13_PREDAWN_FRONTAL_LOCK": (1.10 if (predawn_peak_t - day_peak_t >= 1.2) else -1.80),
        "R14_HEAT_DOME_SUPERHEAT": (
            (0.85 if (max_t_day >= 33.0 and mean_dd_morn >= 6.0) else -1.35)
            + 0.40 * max(0.0, prior.rad_z)
            - (1.2 if total_rain >= 2.0 else 0.0)
        ),
        "R15_ARCTIC_LOW_SUN_LW": (0.80 if (min_t_day <= -8.0 or noon_elev <= 13.5) else -1.90),
        "R16_CONVECTIVE_SHOWER_REBOUND": (
            (0.35 if (max_t_day >= 24.0 and max_dew_day >= 17.0 and total_rain >= 0.3) else -0.90)
        ),
    }

    for k in ALL_REGIME_KEYS:
        if k in active_set:
            logits[k] = raw_logits[k]

    max_l = max(logits.values())
    exps = {k: math.exp(v - max_l) for k, v in logits.items()}
    s = sum(exps.values())
    return {k: (exps[k] / s if k in active_set else 0.0) for k in ALL_REGIME_KEYS}


def bayesian_update_regime_weights(
    prev_weights: Dict[str, float],
    terrain: TerrainProfile,
    fcst: HourlyForecast,
    obs_history: List[ObservationFrame],
    seb: SEBFluxState,
    gates: GateStatus,
    forecasts: Optional[List[HourlyForecast]] = None,
    fallback_sunset: float = 17.5,
    gate_shock: bool = False,
) -> Dict[str, float]:
    """全站全季自适应 16 体制贝叶斯状态机更新（仅在当日激活体制支撑集上更新与混底）"""
    _, _, _, active_regimes, _, _ = resolve_daily_active_capabilities(terrain, forecasts)
    active_set = set(active_regimes)

    curr = obs_history[-1]
    traj_err = curr.temp_obs_c - fcst.p0_temp_c
    tau, _, cutoff_h, _ = compute_solar_thermal_progress(
        forecasts, curr.local_hour, fallback_sunset=fallback_sunset
    )
    has_haze = has_dry_lithometeor(curr.wx_phenomena)
    has_mist_fog = has_wet_mist_or_fog(curr.wx_phenomena)
    is_raining = frame_has_station_precip(curr)
    post_solar_cutoff = (tau >= 1.0 - 1e-6) and (curr.local_hour > cutoff_h + 1e-6)
    if post_solar_cutoff and not gates.gate8_nocturnal_warm_surge and not gate_shock and not is_raining:
        # Daytime solar heating has closed with no nocturnal warm-front or new inflection shock:
        # freeze the settled daytime regime attribution instead of letting clear night skies
        # artificially inflate R4/R5/R12/R14 to >95%.
        active_sum = sum(max(0.0, float(prev_weights.get(k, 0.0))) for k in active_regimes)
        if active_sum > 0.0:
            return {
                k: (max(0.0, float(prev_weights.get(k, 0.0))) / active_sum if k in active_set else 0.0)
                for k in ALL_REGIME_KEYS
            }
    had_snow_fz = any(has_freezing_or_snow_wx(o.wx_phenomena) for o in obs_history)
    melting_pin = snow_melt_pin_strength(curr.temp_obs_c, had_snow_fz, has_freezing_or_snow_wx(curr.wx_phenomena)) > 0.0
    synoptic_da = seb.da_advection_drive - seb.seabreeze_pull_cph
    max_obs_sofar = max(o.temp_obs_c for o in obs_history)

    log_lik = {k: 0.0 for k in ALL_REGIME_KEYS}

    # R1 真·浓雾/高雾/冻雾逆温死锁
    inv_confirmed = (
        seb.inversion_strength_c > 2.2
        or (not has_upper_air_forecast(fcst) and (curr.vis_m <= 1500.0 or has_mist_fog))
    )
    if (
        curr.temp_obs_c >= 21.0
        or gates.gate1_advective_ignition
        or gates.gate2_cloud_breakup
        or gates.gate7_foehn_dryline_ignition
        or traj_err > 0.5
    ):
        log_lik["R1_COLD_POOL_LOCK"] -= 2.6
    elif tau >= 0.18 and traj_err <= -0.3 and (curr.low_cloud_pct >= 75.0 or curr.vis_m <= 1500.0) and inv_confirmed and not melting_pin:
        log_lik["R1_COLD_POOL_LOCK"] += 1.5 if terrain.has_persistent_cold_pool else 1.1

    # R2 大尺度锋面阴雨 / 厚层云封盖
    if is_raining and not gates.gate8_nocturnal_warm_surge:
        log_lik["R2_SYNOPTIC_RAIN_OVC"] += 2.0
    elif tau >= 0.25 and curr.low_cloud_pct >= 85.0 and seb.sn_shortwave_drive <= -0.25 and not gates.gate1_advective_ignition and not gates.gate8_nocturnal_warm_surge:
        log_lik["R2_SYNOPTIC_RAIN_OVC"] += 0.9
    elif (gates.gate2_cloud_breakup and curr.low_cloud_pct <= 45.0) or traj_err > 0.8:
        log_lik["R2_SYNOPTIC_RAIN_OVC"] -= 1.5

    # R3 暖夜 + 暖平流破局 + 干霾锁台
    is_cold_base = seb.delta_g0_c is not None and seb.delta_g0_c <= -1.2
    is_warm_base = seb.delta_g0_c is None or seb.delta_g0_c >= -0.3
    if seb.g0_base_bonus_c >= 0.8 or (seb.delta_g0_c is not None and seb.delta_g0_c >= 0.6):
        log_lik["R3_WARM_ADV_HAZE_PLATEAU"] += 0.65
    if is_cold_base and not gates.gate1_advective_ignition:
        log_lik["R3_WARM_ADV_HAZE_PLATEAU"] -= 1.4
    if gates.gate1_advective_ignition:
        log_lik["R3_WARM_ADV_HAZE_PLATEAU"] += 1.25
    if synoptic_da >= 0.25 and traj_err >= 0.3 and not is_cold_base and not gates.gate8_nocturnal_warm_surge:
        log_lik["R3_WARM_ADV_HAZE_PLATEAU"] += 0.70
    if gates.gate3_mist_to_haze_dry and (has_haze or curr.vis_m <= 5000.0):
        if is_warm_base or gates.gate1_advective_ignition or seb.g0_base_bonus_c >= 0.30:
            log_lik["R3_WARM_ADV_HAZE_PLATEAU"] += 1.35

    # R4 破雾裂云晴空暴走
    if (
        gates.gate2_cloud_breakup
        and curr.low_cloud_pct <= 45.0
        and not gates.gate5_marine_outflow_cap
        and not is_raining
        and synoptic_da > -0.30
        and not melting_pin
    ):
        if curr.vis_m >= 6000.0 and not has_haze:
            log_lik["R4_CLEAN_BREAKUP_SURGE"] += 1.5
        elif (has_haze or curr.vis_m <= 4500.0) and tau >= 0.45:
            log_lik["R4_CLEAN_BREAKUP_SURGE"] -= 1.1
    if curr.low_cloud_pct >= 70.0 and tau >= 0.45:
        log_lik["R4_CLEAN_BREAKUP_SURGE"] -= 1.6

    # R5 晴夜冷底高日较差（含 R5_HAZE）
    cold_adv_sunny = (
        not is_raining
        and curr.low_cloud_pct <= 35.0
        and (synoptic_da <= -0.35 or (tau >= 0.40 and traj_err <= -0.9 and seb.sn_shortwave_drive >= -0.15))
    )
    if seb.g0_base_bonus_c >= 0.8 or cold_adv_sunny or melting_pin:
        log_lik["R5_RADIATIVE_SWING"] -= 1.6
    elif is_cold_base and curr.low_cloud_pct <= 35.0 and not gates.gate5_marine_outflow_cap and not is_raining:
        log_lik["R5_RADIATIVE_SWING"] += 1.15
        if gates.gate3_mist_to_haze_dry and (has_haze or curr.vis_m <= 5500.0):
            log_lik["R5_RADIATIVE_SWING"] += 0.85
    elif curr.low_cloud_pct <= 20.0 and curr.vis_m >= 7000.0 and not gates.gate5_marine_outflow_cap and not is_raining:
        log_lik["R5_RADIATIVE_SWING"] += 0.75

    # R6 迟滞层云 / 温和海湖风软压制
    if gates.gate5_marine_outflow_cap and seb.seabreeze_pull_cph > -0.80 and not curr.has_convective_cloud:
        log_lik["R6_LATE_BREAKUP"] += 1.55
    elif not gates.gate2_cloud_breakup and 0.35 <= tau <= 0.75 and curr.low_cloud_pct >= 70.0 and not is_raining:
        log_lik["R6_LATE_BREAKUP"] += 0.75
    elif gates.gate2_cloud_breakup and curr.low_cloud_pct <= 45.0:
        log_lik["R6_LATE_BREAKUP"] -= 1.2

    # R7 干暖焚风 / 干线绝热下沉（由 G7 与真实焚风扇区驱动）
    dd_obs = curr.temp_obs_c - curr.dewpoint_obs_c
    if gates.gate7_foehn_dryline_ignition or seb.foehn_boost_cph >= 0.35 or (
        synoptic_da >= 0.35 and dd_obs >= 8.5 and traj_err >= 1.0 and not is_raining
    ):
        log_lik["R7_FOEHN_SUBSIDENCE"] += 2.3
    else:
        log_lik["R7_FOEHN_SUBSIDENCE"] -= 0.55

    # R8 冷锋 / 强海湖风锋 / 雷暴冷出流腰斩
    cool_drop = max_obs_sofar - curr.temp_obs_c
    intraday_crash = (
        tau < 0.85
        and cool_drop >= 2.5
        and (is_raining or synoptic_da <= -0.45 or seb.seabreeze_pull_cph <= -0.45 or curr.has_convective_cloud)
    )
    thermal_suppression = (
        is_raining
        or curr.has_convective_cloud
        or cool_drop >= 0.4
        or traj_err <= -0.4
    )
    if intraday_crash or (
        thermal_suppression
        and (
            (gates.gate4_cold_precip_cap and synoptic_da <= -0.75)
            or (gates.gate5_marine_outflow_cap and (seb.seabreeze_pull_cph <= -0.75 or curr.has_convective_cloud))
        )
    ):
        log_lik["R8_PREFRONTAL_CRASH"] += 2.6
    elif not (gates.gate4_cold_precip_cap or gates.gate5_marine_outflow_cap) and cool_drop < 1.5:
        log_lik["R8_PREFRONTAL_CRASH"] -= 1.8 if (cool_drop <= 0.2 or traj_err >= -0.2) else 1.2

    # R9 晴空冷高压 / 强冷平流压温（独立承接晴朗大风晒不暖日）
    if cold_adv_sunny and not melting_pin:
        log_lik["R9_SUNNY_COLD_ADVECTION"] += 2.0
    elif traj_err >= 0.6 or synoptic_da >= 0.25 or is_raining:
        log_lik["R9_SUNNY_COLD_ADVECTION"] -= 1.2

    # R10 暖锋输送带 / 夜间逆序冲顶（由 G8 与高空/地面晚间暖平流驱动）
    if gates.gate8_nocturnal_warm_surge:
        log_lik["R10_NOCTURNAL_WARM_FRONT"] += 2.5
    elif synoptic_da >= 0.25 and curr.low_cloud_pct >= 70.0 and traj_err >= 0.2:
        log_lik["R10_NOCTURNAL_WARM_FRONT"] += 1.0
    elif tau >= 0.70 and not gates.gate8_nocturnal_warm_surge and traj_err <= -0.3:
        log_lik["R10_NOCTURNAL_WARM_FRONT"] -= 1.1

    # R11 积雪高反照率 / 0°C 融雪潜热钉死（由 G6 驱动）
    if melting_pin:
        log_lik["R11_SNOW_MELT_ISOTHERMAL"] += 2.6
    elif curr.temp_obs_c >= 4.0:
        log_lik["R11_SNOW_MELT_ISOTHERMAL"] -= 2.2

    # R12 热带信风 / 盛夏副高湿热积云平顶均衡
    if (
        curr.temp_obs_c >= 26.0
        and curr.dewpoint_obs_c >= 20.0
        and 15.0 <= curr.low_cloud_pct <= 75.0
        and abs(traj_err) <= 0.9
        and not is_raining
        and not gates.gate5_marine_outflow_cap
        and not gates.gate10_heat_dome_superheat
    ):
        log_lik["R12_TROPICAL_CUMULUS_EQUIL"] += 1.35
    elif is_raining or abs(traj_err) >= 1.8 or gates.gate10_heat_dome_superheat:
        log_lik["R12_TROPICAL_CUMULUS_EQUIL"] -= 0.95

    # R13 凌晨锋前倒挂峰（全天走低锁顶，由 G9 驱动）
    if gates.gate9_predawn_max_lock:
        log_lik["R13_PREDAWN_FRONTAL_LOCK"] += 2.7
    elif traj_err >= 0.6 or curr.temp_obs_c >= max_obs_sofar - 0.2:
        log_lik["R13_PREDAWN_FRONTAL_LOCK"] -= 1.8

    # R14 副高热穹顶 / 沙漠干热超绝热暴晒（由 G10 驱动，承接暖夜干热冲顶）
    if gates.gate10_heat_dome_superheat:
        log_lik["R14_HEAT_DOME_SUPERHEAT"] += 2.2
    elif is_raining or curr.low_cloud_pct >= 65.0 or (curr.temp_obs_c - curr.dewpoint_obs_c) <= 6.0:
        log_lik["R14_HEAT_DOME_SUPERHEAT"] -= 1.6

    # R15 极寒 / 极低太阳角长波静稳（由 G11 驱动）
    if gates.gate11_arctic_low_sun_lw_lock:
        log_lik["R15_ARCTIC_LOW_SUN_LW"] += 2.0
    elif curr.temp_obs_c >= 0.0 and not gates.gate11_arctic_low_sun_lw_lock:
        log_lik["R15_ARCTIC_LOW_SUN_LW"] -= 1.8

    # R16 午后局地热对流阵雨 / 过云雨瞬时冷坑反弹
    local_conv_shower = (
        tau < 0.80
        and (curr.has_convective_cloud or any("SH" in w.upper() or "TS" in w.upper() for w in curr.wx_phenomena))
        and (max_obs_sofar - curr.temp_obs_c) >= 1.0
        and curr.temp_obs_c >= 16.0
    )
    if local_conv_shower:
        log_lik["R16_CONVECTIVE_SHOWER_REBOUND"] += 2.1
    elif curr.low_cloud_pct <= 20.0 and not curr.has_convective_cloud and not is_raining:
        log_lik["R16_CONVECTIVE_SHOWER_REBOUND"] -= 0.9

    if post_solar_cutoff:
        # Even during nocturnal warm-front (G8) or night rain/gate-shock updates,
        # strictly forbid daytime solar-heating regimes from gaining positive likelihood after dark.
        for solar_rk in (
            "R1_COLD_POOL_LOCK",
            "R3_WARM_ADV_HAZE_PLATEAU",
            "R4_CLEAN_BREAKUP_SURGE",
            "R5_RADIATIVE_SWING",
            "R6_LATE_BREAKUP",
            "R7_FOEHN_SUBSIDENCE",
            "R9_SUNNY_COLD_ADVECTION",
            "R12_TROPICAL_CUMULUS_EQUIL",
            "R14_HEAT_DOME_SUPERHEAT",
            "R16_CONVECTIVE_SHOWER_REBOUND",
        ):
            if log_lik[solar_rk] > 0.0:
                log_lik[solar_rk] = 0.0

    if len(obs_history) >= 2:
        dt_h = max(0.25, min(1.25, curr.local_hour - obs_history[-2].local_hour))
    else:
        dt_h = 1.0
    # FIX4 (2026-12-07): boost damping to 0.80 on the exact frame a major
    # physical inflection gate (G2/G4/G7/G8) first flips False -> True so
    # posterior regime weights adapt in 1-2 frames instead of lagging ~3.5h.
    damping = 0.80 if gate_shock else (0.35 * min(1.0, dt_h))

    unnorm: Dict[str, float] = {}
    for k in active_regimes:
        w_prev = prev_weights.get(k, 1.0 / max(len(active_regimes), 1))
        unnorm[k] = max(w_prev, 1e-4) * math.exp(damping * log_lik[k])
    total = sum(unnorm.values())
    n_act = max(len(active_regimes), 1)
    floor_mix = 0.016
    return {
        k: ((1.0 - floor_mix) * (unnorm[k] / total) + floor_mix / n_act if k in active_set else 0.0)
        for k in ALL_REGIME_KEYS
    }
