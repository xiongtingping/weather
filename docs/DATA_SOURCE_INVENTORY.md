---
status: reference
authority: none
owner: weather-system
updated_at: 2026-12-21
scope: Full inventory of local SSD repo/hot-tier, external HDD cold-tier, and integrated external weather/radiation/satellite/NWP/market APIs
---

# 天气系统本机与外置盘全量数据源资源清单（防重复造轮子台账）

> **用途与铁律**
> 1. 任何新增研究、特征工程、长气候校准或历史回放任务**必须先查本清单**，优先零成本复用已有本地数据库，严禁重复抓取已有年份或重复建设同功能库。
> 2. **磁盘与分层红线**：主仓在内置 SSD `/Users/xiong/weather_ssd`（`~/weather` 软链，可脱外盘运行），热层在 `/Users/xiong/weather_hot/`；大体积多年历史/冷归档（`weather_cold/`、`data/tmax_physics/` 归档）按冷热分层托管，严禁向热层无界堆积临时大库。
> 3. **单写者调度法**：任何离线/研究脚本读取热层库（`bayes_basket_target_ssot.db`、`archive.db`、`regional_point_runs.sqlite`）及历史训练库（`train.db`）必须使用严格只读模式（`?mode=ro` + `PRAGMA query_only=ON`）。
> 4. **数据治理隔离**：`IEM_ASOS_aggregator_republisher`、`OPEN_METEO_*`、`NASA_POWER_*` 均属研究/气候/协变量层，**绝不可**混入生产原生到达指数、P1 服务权威或正式 OOS 结算真值。

---

## 一、存储介质与分层架构（现行内置 SSD 主仓 + 热冷分层）

| 存储层 | 路径 | 定位与准入规则 |
|---|---|---|
| **本机 SSD 主仓** | `/Users/xiong/weather_ssd/`（`~/weather` 软链） | 代码仓本体、配置、在役模型 artifacts（可脱外盘独立运行） |
| **本机 SSD 热层** | `/Users/xiong/weather_hot/` | 生产 SSOT、`archive.db`、`regional_point_runs.sqlite`、`market_ws` 实时盘口、热缓存与 `.venv` |
| **外置机械盘冷层** | `/Volumes/weather_data/weather_cold/` | SSOT 冷搬分表（`ssot_rows/`）、历史归档快照与多年离线历史库（插盘跑 `scripts/ssot_cold_offload_sweep.sh`） |

---

## 二、已有本地气象 / 辐射 / 卫星 / 高空 / 气候数据库全景

### 2.1 地面实测观测与长气候真值（METAR / ASOS / AWC / MADIS）

| 资源文件 / 表 | 位置 | 体积 / 行数 | 站点覆盖 | 时间跨度 | 核心字段 | 权威口径 / 用途 |
|---|---|---|---|---|---|---|
| `same_day_climatology_metar_v1.json` | `/Users/xiong/weather_hot/runtime/`（`data/runtime/` 软链） | `2.2 MB` | **49 / 49 站** | **2016–2025（10 年）** | 逐日机场 METAR `Tmax`（按 MM-DD 聚合） | `IEM_ASOS` 研究气候态；**已齐，无需重抓** |
| `bayes_basket_target_ssot.db` -> `calibration_station_same_day_climatology` | `/Users/xiong/weather_hot/` | `161,160` 行 | **49 / 49 站** | **2016-08 ~ 2025-10（10 年）** | 逐日 `daily_high_c`（`OPEN_METEO_ERA5_ARCHIVE`） | ERA5 研究气候参考；**已齐，无需重抓** |
| `data/tmax_physics/train.db` -> `metar_hourly` & `tmax_daily` | 外置盘 | `2.28 GB` 总库 / `metar_hourly` ~278 万行、`tmax_daily` ~169 万行 | **48 / 49 站**（缺 `KDEN`） | **2024-01-01 ~ 2026-12-04（3 年）** | `tmp_c, dew_c, rh_pct, wind_dir_deg, wind_kt, vis_mi, sky_json, wx` | `IEM_ASOS_aggregator` 研究训练库 |
| `data/tmax_physics/climate_10yr.db` -> `metar_clim_hourly` | 外置盘 | `237 MB` / `192.6 万` 行（当前已种子化 2024–2026） | **49 / 49 站**（含已补齐的 `KDEN`） | 当前 **2024–2026（3 年）**；可断点续抓补齐 **2016–2023** | `tmp_c, dew_c, rh_pct, wind_dir, wind_kt, vis_mi, low_cloud, wx` | `IEM_ASOS_aggregator_republisher` 多年逐小时风向/雾/雪/雷暴气候库 |
| `archive.db` -> `reported_trajectory_observations` | `/Users/xiong/weather_hot/` | `16 GB` 总库 / AWC `244,172` 行 + MADIS `262,147` 行 | AWC **49 站** / MADIS **10 美站** | **2026-07-17 ~ 2026-12-07**（实时增量） | 原始官方 METAR/SPECI 与 5min HF-METAR 报文 | **生产正式观测层**（唯一权威优先仲裁） |
| `bayes_basket_target_ssot.db` -> `calibration_station_daily_high_truth` | `/Users/xiong/weather_hot/` | `10,291` 行（AWC `10,217` + 结算修补 `74`） | **49 / 49 站** | **2026-06-28 ~ 2026-12-06**（实时增量） | `official_tmax_c, source_lane, revision_no` | **生产唯一正式结算真值 / OOS 标签** |
| `data/raw/madis_hfmetar/` & `data/raw/nws_hourly_argmax/` | 外置盘 | `9,543` 压缩包 / `1,240` JSON | 美国 ASOS 站 | 2026-08 ~ 2026-12 | 原始 MADIS HF-METAR 与 NWS 峰值窗口原始留存 | 生产观测原始审计证据 |
| `data/climo/chengdu_zuuu_open_meteo_climo_2016_2025.json` | 外置盘 | `236 KB` | 仅 `ZUUU` | 2016–2025 | 早期单站 Open-Meteo 气候参考 | 历史单站遗留，已被全 49 站替代 |

---

### 2.2 实测卫星短波辐射（SW / 日照）、地表温度（LST）与气溶胶（AOD / 沙尘）

| 资源文件 / 表 | 位置 | 体积 / 行数 | 站点覆盖 | 时间跨度 | 核心字段与实测卫星产品 | 权威口径 / 复用说明 |
|---|---|---|---|---|---|---|
| `data/tmax_physics/climate_10yr.db` -> `nasa_power_daily` | 外置盘 | `178,997` 行（`49 × 3,653` 天） | **49 / 49 站（全覆盖！）** | **2016-01-01 ~ 2025-12-31（10 年逐日）** | NASA POWER CERES/MERRA-2：`sw_allsky, sw_clrsky, kt, lw_down, cloud_pct, gwet_top, gwet_root, snow_depth_m, precip_mm`（注：`snow_depth_m` 为 ~50km 粗网格，山麓/盆地边缘机场如 `ZUUU/KLAX/FACT` 易受邻近高山积雪污染，站点有无雪能力以机场点位 METAR 为准） | 免费公有接口、零 Open-Meteo 配额占用；研究气候态专用 |
| `data/tmax_physics/train.db` -> `sw_measured_hourly` | 外置盘 | **191.3 万行** | **49 / 49 站（全覆盖！）** | **2024-01-01 ~ 2026-12-06（3 年逐小时）** | `sw_wm2`（实测地表短波辐射）：<br>• `GOES_DSRF`（美洲 15 站，NOAA GOES-16/18/19 原生 ABI-L2-DSRF，`141,394` 行）<br>• `jma_jaxa_himawari`（亚太 16 站，`410,112` 行）<br>• `eumetsat_sarah3`（欧非 16 站，`410,112` 行）<br>• `dwd_sis_europe_africa_v4`（欧非 14 站，`227,136` 行）<br>• `eumetsat_lsa_saf_iodc` & `msg`（中东/南美/南非，`64,560` 行） | **极高价值本地宝库！**可直接计算 49 站×12 月实测晴空指数 `Kt`、日照衰减气候态，**2024–2026 零网络成本复用** |
| `data/tmax_physics/train.db` -> `aerosol_cams_hourly` | 外置盘 | **122.9 万行** | **49 / 49 站（全覆盖！）** | **2024-01-01 ~ 2026-11-10（~3 年逐小时）** | `aod`（气溶胶光学厚度）、`dust_ugm3`（沙尘浓度），来源 `OPEN_METEO_CAMS_aggregator` | 可直接校准各站各月沙尘/霾光学衰减气候态（直接服务 `G3` 与中东/印度/华北站） |
| `data/tmax_physics/train.db` -> `goes_surface_hourly` | 外置盘 | **14.2 万行** | **17 / 49 站（全美洲 GOES 站）** | **2024-01-01 ~ 2026-11-09（~3 年逐小时）** | 原生 GOES-16/18/19 `lst_c`（地表皮肤温度）+ `aod` | 美洲地表热力惯性/干热辐射研究 |
| 实时卫星辐射缓存 | `data/runtime/` & `/Users/xiong/weather_hot/runtime/board_satellite_cache/` | 实时滚动 | 49 站按经度分片 | 实时（近数日） | `dwd_sis_radiation_v1.json`、`goes_dsrf_physical_v1.json`、`lsa_saf_iodc_radiation_v1.json`、`jaxa_ptree_swr_v1.json`、`jaxa_gsmap_v1.json` | 生产 P1（`p0_seb_bayes_v34`）与看板实时辐射输入 |
| `data/runtime/bayes_basket_target_nwp/native_rad_prior_history_v1.json` | 历史数据层 | `991 KB` | 49 站 | 2 年滚动 | 纯原生确定性残差 × 180d 滚动 `Kt` 标准分历史 | 生产 `p0_ngr_v14` 辐射斜率先验 |

---

### 2.3 高空热力场（T850 / T925 / T700）、边界层高度（BLH）与盆地逆温

| 资源文件 / 表 | 位置 | 体积 / 行数 | 站点覆盖 | 时间跨度 | 核心字段 | 用途与复用说明 |
|---|---|---|---|---|---|---|
| `data/tmax_physics/upper_air_historical.db` -> `upper_air_hourly` | 外置盘 | `124 MB` / **90.8 万行** | **49 / 49 站（全覆盖！）** | **2024-10-25 ~ 2026-12-05（2.1 年逐小时）** | `t850_c, t925_c, t700_c, blh_m`（`OPEN_METEO_HIST_FORECAST_UPPER_AIR`） | **可直接零成本复用！**计算 49 站×12 月高空逆温强度（`T850-T2m`、`T925-T2m`）与 `BLH` 气候态，服务 `G1`/`G7`/`p0_seb_bayes` |
| `/Users/xiong/weather_hot/runtime/seb_bsm_upper_air/` | 本机 SSD 热层 | `122` 站日 JSON | 49 站 | 实时（近 3 天） | 实时逐小时高空廓线与 `BLH` | 实时 SEB-BSM 与生产 `p0_seb_bayes_v34` |
| SSOT `calibration_station_forecast_upper_air_hourly_version` & `inversion_fog_version` | `/Users/xiong/weather_hot/` | `2,972` / `7,981` 行 | 49 站 | 2026-12-03 ~ 12-13（实时累积） | 08h 逆温、露点差、高空逐小时版本 | 生产实时捕获累积 |
| `/Users/xiong/weather_hot/runtime/basin_inversion_fog_2yr_v1.json` | 本机 SSD 热层 | `490 KB` | `ZUUU / ZUCK / ZBAA` 3 盆地站 | 2024-11 ~ 2026-11（2 年） | 晨间逆温、湿度、低风与破雾历史 | 盆地破雾覆写校准 |

---

### 2.4 数值天气预报（NWP）历史与实时物理场 / 集合 / 确定性 / WRF

| 资源文件 / 表 | 位置 | 体积 / 行数 | 站点覆盖 | 时间跨度 | 核心内容 |
|---|---|---|---|---|---|
| `data/tmax_physics/train.db` -> `forecast_d1_hourly` & `forecast_lowcloud_capture` | 外置盘 | `1,467 万` 行 / `4.6 万` 行 | **49 / 49 站** | **2024-01-01 ~ 2026-12-06（3 年逐小时）** | D-1 逐小时 `temperature_2m, shortwave_radiation, dew_point_2m, relative_humidity_2m, wind_speed_10m, wind_direction_10m, precipitation, cloud_cover` + 低云实时捕获 |
| `data/tmax_physics/native_det_historical.db` | 外置盘 | `86 MB` / `81,634` 行 | **49 / 49 站** | **2024-11-01 ~ 2026-08-12（~2 年）** | 纯原生 `ECMWF_IFS_HRES` + `NOAA_GFS_025` 历史逐小时曲线 |
| `/Users/xiong/weather_hot/regional_point_runs.sqlite` | 本机 SSD 热层 | `949 MB` / `67.6 万` 行 | **49 站**（区域高分按覆盖区） | **2026-07-25 ~ 2026-12-09**（实时增量） | 17 套全球与区域确定性（含 `IFS/AIFS/GFS/GFS_SFLUX_13KM/AIGFS/ICON_GLOBAL/GDPS/UKMO/ARPEGE` + `HRRR/NBM/ICON_EU/JMA_MSM`） |
| `data/deterministic_point_physics.db` | 外置盘 | `344 MB` / `16.1 万` 行 | **49 站** | **2026-10-18 ~ 2026-11-29** | 原生确定性逐小时物理场 `pr`（降水）、`sw`（短波辐射）、`tcc`（总云量）、`td`（露点） |
| `/Users/xiong/weather_hot/runtime/member_trajectories.db` | 本机 SSD 热层 | `452 MB` / `14.5 万` 行 | **49 站** | **2026-09-29 ~ 2026-12-09**（实时增量） | 6 大原生集合成员逐小时温度轨迹（`IFS_PF50/AIFS_ENS/ICON_EPS/GEFS/GEM_ENS/AIGEFS_OPS`） |
| `bayes_basket_target_ssot.db` -> `calibration_native_ensemble_*` / `calibration_station_forecast_physics*` | `/Users/xiong/weather_hot/` | `89 GB` 总库 | **49 站** | 2026-04 ~ 2026-12 | 集合成员库（1,458 万行）、日物理预报（14 万行）、逐小时降水预报（5.7 万行）、TAF 修订历史（3.8 万行） |
| `data/runtime/listing_forecast_f_terrain_v1.json` | 外置盘 | `119 KB` | **49 站** | 静态地形表 | 站点真实海拔 vs 各大 NWP 模式格点海拔（地形递减率订正） |
| `/Volumes/weather_data/wrf_apps/` & `data/runtime/wrf_readings/frames_v2.json` | 外置盘 | 区域 WRF 输出 | 四川盆地 `ZUUU` 等 | 2026-10 ~ 2026-12 | 本地 WRF 精细边界层/破雾输出 |
| `data/tmax_physics/m3_station_days.json` & `all_report_traj_24h_v1.pkl` | 外置盘 | `107 MB` / `32 MB` | 48–49 站 | 2024–2026 | M3 物理模型站日对齐训练特征集与 24h 报文轨迹缓存 |

---

### 2.5 市场盘口与交易审计数据

| 资源文件 / 表 | 位置 | 体积 / 行数 | 覆盖 |
|---|---|---|---|
| `/Users/xiong/weather_hot/market_ws_official_evidence.sqlite` | 本机 SSD 热层 | `692 MB` / `25.5 万` 快照 | 官方 CLOB WebSocket 热层盘口快照 |
| `/Volumes/weather_data/weather_cold/ssot_rows/basket_official_ws_snapshot*.sqlite` | 外置盘冷层 | `33.5 GB` | 全历史官方 CLOB WS 盘口快照（用于严格配对交易回放） |
| `data/fusion_blend_training.db` | 外置盘 | `86 MB` | `station_model_weight_fact`（5.4 万行）等模型权重训练事实 |

---

### 2.6 已固化的站点气候 / 地形 / 模型 Artifact 资产

| 文件 | 路径 | 覆盖 | 说明 |
|---|---|---|---|
| 5 维正交气候-地形-季节图谱 | `config/stations/station_climate_terrain_atlas_v1.json` | 49 站 × 12 月 | 融合 10 年 METAR 日高 + 10 年 NASA CERES/MERRA-2 辐射/云/土壤/积雪 + 3 年实测卫星 SW/CAMS 气溶胶 + 2.1 年高空 T850/BLH 逆温 + 逐小时 METAR 风向扇区与天气型频率（SHA-256 封签） |
| SEB-BSM 全站地形与风向画像 | `config/stations/seb_bsm_station_profiles_v2_2.json` | 49 站 | 地形原型、海风/焚风扇区、G1–G11 / R1–R16 适用白名单 |
| 站点基础原型元数据 | `config/stations/station_archetypes_and_regimes_v1.json` | 49 站 | 经纬度、结算时区、单位（C/F）、基础气候分组 |
| 确定性去池化参数 | `config/forecast_sources/station_dedicated_f_params_v1.json` | 49 站 | 37 站专属去池化参数 + 12 站全队链 |
| 生产连续态 P1 封签模型 | `config/artifacts/p0_seb_bayes_v34.json` | 49 站 | 现行在役生产 P1（由 `config/trading/mos_bayes_production_v1.json` 托管） |

---

## 三、现有代码已接入的外部数据源接口与配额约束

| 数据源类别 | 域名 / 接口 | 对应模块/脚本 | 配额 / 限速与可用性实测 |
|---|---|---|---|
| **官方航空实况观测** | `aviationweather.gov`（AWC）、`madis-data.ncep.noaa.gov`（MADIS 5min）、`tgftp.nws.noaa.gov`（TAF） | `awc_observation_builder.py`、`pr12_awc_observation.py`、`noaa_tgftp_taf.py` | 生产高频轮询，权威最高 |
| **历史机场 METAR 气候** | `mesonet.agron.iastate.edu`（IEM ASOS/METAR） | `scripts/fetch_20yr_metar_climatology.py`、`scripts/build_same_day_climatology_metar.py`、`docs/research/tmax_physics_m1_ingest_20261020/ingest_iem.py` | **直连稳定**（单站单年 ~35s）；并发 >=4 经本地代理会触 `HTTP 429`；必须 `workers=1..2, sleep>=2s` 直连 |
| **原生卫星实测辐射 / LST / AOD** | `opendata.dwd.de`（DWD SIS）、AWS S3 `noaa-goes16/18/19`（ABI-L2-DSRF/LST/AOD）、EUMETSAT LSA-SAF IODC、`hokusai.eorc.jaxa.jp`（JAXA P-Tree Himawari SWR / GSMaP） | `dwd_sis_radiation.py`、`goes_surface_radiation.py`、`lsa_saf_iodc_radiation.py`、`jaxa_ptree_radiation.py`、`ingest_goes.py` | 免费公有云/FTP，无 Open-Meteo 配额占用 |
| **Open-Meteo 族** | `api / archive-api / satellite-api / air-quality-api / previous-runs-api / historical-forecast-api / ensemble-api / single-runs-api.open-meteo.com` | `open_meteo_quota.py`、`ingest_open_meteo.py`、`ingest_upper_air_2yr.py` | **严格共享每出口 IP 10,000 权重/UTC 日上限！** 生产占用约 `3,650/日`（`best_match 1300 + relay 1500 + mos_sat 600 + upper_air 250`），研究默认通道上限 `500/日`，严禁越界挤占生产 |
| **NASA POWER（已接入并完成 49 站 10 年入库）** | `https://power.larc.nasa.gov/api/temporal/daily/point`（CERES 卫星短波/长波辐射 + MERRA-2 土壤湿度/积雪深度/云量，可回溯至 **1981 年**） | `scripts/fetch_nasa_power_climatology.py` | **2026-12-07 实测 49 站×10 年（178,997 行，零缺失）仅 ~2 分钟抓完！完全免费、零 Open-Meteo 配额占用！** |
| **官方原生 NWP 对象存储** | `ecmwf-forecasts.s3.eu-central-1.amazonaws.com`、`noaa-{gefs,gfs-bdp,hrrr-bdp,nbm-grib2,nws-graphcastgfs,urma}-pds.s3.amazonaws.com`、`opendata.dwd.de`、`dd.weather.gc.ca`、`hpfx.collab.science.gc.ca`、`meteofrance-pnt.s3.rbx.io.cloud.ovh.net`、`database.rish.kyoto-u.ac.jp`、`met-office-atmospheric-model-data.s3.eu-west-2.amazonaws.com` | `resident_nwp_producer.py`、`native_deterministic_point_archive.py`、`capture_*_forward.py` | 生产实时拉取，直连发布方原始格点 |
| **已验证不可达源（避坑）** | `www.ncei.noaa.gov`、`noaa-global-hourly-pds.s3.amazonaws.com` | — | 2026-12-07 实测直连与代理均 `SSL_ERROR_SYSCALL`，**放弃使用** |

---

## 四、5 维正交气候-地形-季节图谱（Stage A）数据缺口与零浪费补齐方案

对照我们已有的全部本地资源，**零重复抓取、精准补齐缺口**的方案如下：

1. **零网络成本立刻接入本地已有物理宝库（0 HTTP 请求，~30 秒完成）**：
   - 从 `train.db` 直接接入 **49 站×3 年逐小时实测卫星辐射 `sw_measured_hourly`**（计算每站×12 月实测晴空指数 `Kt` 分布、日照衰减频率、午间强辐射/弱辐射日占比）与 **49 站×3 年 `aerosol_cams_hourly`**（计算每站×12 月 `AOD` & `dust_ugm3` 气候态，校准 `G3` 沙尘/霾阈值）。
   - 从 `upper_air_historical.db` 直接接入 **49 站×2.1 年逐小时 `upper_air_hourly`**（计算每站×12 月晨间 08h 850–2m / 925–2m 逆温频率与午后 `BLH` 中位数，精准校准 `G1` 盆地冷池与 `G7` 焚风下沉）。
2. **极速补抓 10 年（2016–2025，可选 20 年）日照/辐射 + 土壤湿度 + 积雪深度 + 向下长波（NASA POWER API，~2 分钟，零 Open-Meteo 配额占用）**：
   - 仅 49 次 HTTP 请求，落外置盘 `data/tmax_physics/climate_10yr.db` 的 `nasa_power_daily` 表：
     - `ALLSKY_SFC_SW_DWN` / `CLRSKY_SFC_SW_DWN` / `ALLSKY_KT`（10–20 年 CERES 实测日照辐射与透射率，消除 2024–2025 厄尔尼诺短期偏差）
     - `ALLSKY_SFC_LW_DWN`（向下长波辐射，精准校准高纬冬季 `G11` 长波锁顶）
     - `CLOUD_AMT`（10–20 年卫星云量）
     - `GWETTOP` / `GWETROOT`（表层与根区土壤含水量 -> 区分湿润蒸发冷却 vs 干土暴晒 `G10`，彻底消除新加坡 `WSSS` 等湿热站误开 `G10`）
     - `SNODP`（地表积雪深度 -> 精准校准 `G6` 融雪钉死的真实有雪月份与概率，不再仅靠下雪当天 METAR）
3. **后台平滑断点补齐 10 年（2016–2023）逐小时 METAR（IEM，`climate_10yr.db`）**：
   - 已有 `2024–2026`（3 年，192.6 万行，49/49 站齐）；再分批补齐 `2016–2023`（8 年），把海风冷/暖反转（`onshore_dt_diff_cph`）、焚风下沉（`foehn_dt_diff_cph`）、雾/霾/雷暴/夜前封顶率拉长至完整 10 年统计显著样本。
