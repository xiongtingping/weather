---
status: reference
authority: none
owner: weather-system
updated_at: 2026-12-21
scope: Verified inventory of all local SSD (repo + hot-tier) and external HDD (cold-tier + research archives) databases, caches, model assets, and external weather/satellite/NWP/market APIs
---

# 天气系统全量数据库与资源清单（含本机 SSD + 外置硬盘 · 防重复下载/造轮子台账）

> **排查时间**：`2026-12-21`（全部体积、行数、站点数与时间跨度均经只读实测核验）  
> **使用铁律**：
> 1. 任何新增研究、特征工程、长气候校准或历史回放任务**必须先查本清单**，优先零成本复用已有本地/外置库，严禁重复抓取已有年份或重复建设同功能库。
> 2. **严格只读与单写者隔离**：读取热层库（`bayes_basket_target_ssot.db`、`archive.db`、`regional_point_runs.sqlite`）及外置历史库时，一律使用 `?mode=ro` + `PRAGMA query_only=ON`，严禁阻塞生产写者或钉住 WAL。
> 3. **数据治理隔离**：`IEM_ASOS_aggregator_republisher`、`OPEN_METEO_*`、`NASA_POWER_*` 均属研究/气候/协变量层，**绝不可**混入生产原生到达指数、P1 服务权威或正式 OOS 结算真值。
> 4. **实时盘口禁混冷快照**：实时盘口唯一合法来源为 `weather_hot/market_ws/` 分片（`lane_common.live_ws_snapshot`），严禁混读停写的 `market_ws_official_evidence.sqlite` 或冷层 `basket_official_ws_snapshot*.sqlite`。

---

## 一、存储介质与空间现状（2026-12-21 实测）

| 存储层 | 物理路径 | 总容量 / 可用 / 使用率 | 定位与说明 |
|---|---|---|---|
| **本机 SSD 主仓** | `/Users/xiong/weather_ssd/`（`~/weather` 软链） | `228 GiB` / **`21 GiB` 可用**（90%） | 代码仓本体、配置、在役 artifacts、`data/tmax_physics/`、`data/runtime/`（可脱外盘独立运行） |
| **本机 SSD 热层** | `/Users/xiong/weather_hot/` | 同上共用 `21 GiB` 可用 | 生产 `SSOT (49G)`、`archive.db (18G)`、`regional_point_runs.sqlite (1.1G)`、`market_ws/`、`l2_archive/`、`runtime/`、`cache/ (2.54G)`、`.venv` |
| **外置机械盘冷层** | `/Volumes/weather_data/weather_cold/` | `3.6 TiB` / **`1.8 TiB` 可用**（49%） | SSOT 冷搬分表（`ssot_rows/` 27 个 `.sqlite` 共 **`161.64 GiB`**）、压缩前/历史库备份、冷研究库、`t1_cache_offload_20261219/`、AIFS/AIGEFS 历史研究库 |
| **外置盘其他目录** | `/Volumes/weather_data/wrf_apps/` 等 | 共用 `1.8 TiB` 可用 | 区域 WRF 运行与回放归档（`run/` 74 项、`archive/hindcast_20261022/`）；**另存 12-10 旧主仓副本 `/Volumes/weather_data/weather/`（勿误读）** |

> 另注：`weather_ssd/data/` 与 `weather_hot/` 下存在 18 个 `0B` 历史占位 `.db/.sqlite` 空壳（如 `facts.db`、`target.db`、`weather.db`、`ssot.sqlite` 等），无数据价值，勿误用。

---

## 二、地面实测观测、气候真值与结算标签

| 资源 / 表 | 存储层与完整路径 | 体积 / 行数 | 站点 | 时间跨度 | 核心字段与说明 | 权威口径 |
|---|---|---|---|---|---|---|
| **11 年逐小时机场 METAR 气候库** | `weather_ssd/data/tmax_physics/climate_10yr.db` → `metar_clim_hourly` | `893.9 MiB`（总库）/ **`7,046,922` 行**（`fetch_log` 539 项全 `ok`） | **49 / 49** | **2016–2026（已齐 11 年！）** | `tmp_c, dew_c, rh_pct, wind_dir, wind_kt, vis_mi, low_cloud, wx` | `IEM_ASOS_aggregator_republisher`（研究气候态，**无需重抓 2016–2023！**） |
| **10 年 METAR 同日日高 JSON** | `weather_hot/runtime/same_day_climatology_metar_v1.json`（`data/runtime/` 软链） | `2.2 MiB` | **49 / 49** | **2016–2025** | 按 `MM-DD` 聚合日最高温 | `IEM_ASOS` 研究气候参考 |
| **10 年 ERA5 同日气候表** | `weather_hot/bayes_basket_target_ssot.db` → `calibration_station_same_day_climatology` | `161,160` 行 | **49 / 49** | **2016-08-14 ~ 2025-10-21** | `daily_high_c`（`OPEN_METEO_ERA5_ARCHIVE`） | ERA5 研究气候参考 |
| **2–3 年全字段原始 METAR 报文库** | `weather_hot/cache/metar_raw_2yr_full_v1.sqlite` → `metar_full_reports` | `474.3 MiB` / **`1,910,598` 行** | **49 / 49（含 `KDEN`）** | **2024-01-01 ~ 2026-12-11** | `tmp_c, dew_c, rh_pct, wind_dir_deg, wind_mps, gust_mps, peak_gust_mps, qnh_hpa, mslp_hpa, p01_mm, vis_sm, wxcodes, raw_text` | **推荐优先复用！**全 49 站带 `raw_text` |
| **2–3 年研究训练库 METAR** | `weather_ssd/data/tmax_physics/train.db` → `metar_hourly` & `tmax_daily` | `2,285.7 MiB`（总库）/ `1,909,453` & `50,937` 行 | **48 / 49**（缺 `KDEN`） | **2024-01-01 ~ 2026-12-08** | 常规地面要素与日高 | `IEM_ASOS` 研究训练库（缺 `KDEN` 时改查上面 `metar_raw_2yr_full_v1.sqlite`） |
| **生产实时官方观测库** | `weather_hot/archive.db` → `reported_trajectory_observations` | `18 GiB`（总库）/ AWC `271,876` + MADIS `300,467` + AMSC `2,190` | AWC **49** / MADIS **11 美站** | AWC **07-17 ~ 12-21**；MADIS **08-28 ~ 12-21**（实时增量） | 原始官方 METAR/SPECI 与 5m HF-METAR（含 `raw_text`、`canonical_committed_at`） | **生产唯一正式观测层** |
| **生产唯一结算真值 / OOS 标签** | `weather_hot/bayes_basket_target_ssot.db` → `calibration_station_daily_high_truth` | `10,994` 行（`AWC` `10,920` + `SETTLEMENT_SOURCE` `74`） | **49 / 49** | **2026-06-28 ~ 2026-12-21**（实时增量） | `official_tmax_c, source_lane, revision_no` | **生产唯一正式结算真值**（必用 `FORMAL_TRUTH_LANES_SQL`） |
| **MADIS 5m 原始压缩包** | `weather_ssd/data/raw/madis_hfmetar/` | **`1.4 GiB`** / `2,379` 项 | 美国 ASOS 站 | 实时增量至 **12-21** | 原始 MADIS HF-METAR 留存证据 | 生产原始审计 |
| **单站历史遗留气候文件** | `weather_ssd/data/climo/chengdu_zuuu_open_meteo_climo_2016_2025.json` | `236 KiB` | 仅 `ZUUU` | 2016–2025 | 早期单站 Open-Meteo 参考 | 已被全 49 站替代 |

---

## 三、卫星实测辐射（SW / LW）、地表温度（LST）、气溶胶与气候 reanalysis

| 资源 / 表 | 存储层与完整路径 | 体积 / 行数 | 站点 | 时间跨度 | 核心字段与覆盖明细 |
|---|---|---|---|---|---|
| **10 年 NASA POWER CERES/MERRA-2** | `weather_ssd/data/tmax_physics/climate_10yr.db` → `nasa_power_daily` | `178,997` 行（49/49 `ok`） | **49 / 49** | **2016–2025（10 年逐日）** | `sw_allsky, sw_clrsky, kt, lw_down, cloud_pct, gwet_top, gwet_root, snow_depth_m, precip_mm, t2m_max_c`（免费零 Open-Meteo 配额；注意 `snow_depth_m` ~50km 粗网格易受邻山污染） |
| **3 年实测卫星短波辐射 SW** | `weather_ssd/data/tmax_physics/train.db` → `sw_measured_hourly` | **`1,289,371` 行** | **49 / 49** | **2024-01-01 ~ 2026-12-08** | • `jma_jaxa_himawari`（16 站，`410,880` 行）<br>• `eumetsat_sarah3`（16 站，`410,880` 行）<br>• `dwd_sis_europe_africa_v4`（14 站，`227,808` 行）<br>• `GOES_DSRF`（15 站，`141,680` 行，另 `V01_0P5DEG` `14,555`）<br>• `eumetsat_lsa_saf_msg`（2 站，`33,888`）& `iodc`（2 站，`30,864`）<br>• `ERA5_PROXY`（14 站，`18,816`，仅补 2024-01..02） |
| **3 年气溶胶 AOD & 沙尘** | `weather_ssd/data/tmax_physics/train.db` → `aerosol_cams_hourly` | **`1,228,920` 行** | **49 / 49** | **2024-01-01 ~ 2026-11-10** | `aod, dust_ugm3`（`OPEN_METEO_CAMS_aggregator`） |
| **3 年原生 GOES 地表温度 LST & AOD** | `weather_ssd/data/tmax_physics/train.db` → `goes_surface_hourly` | **`141,969` 行** | **17 / 49（美洲）** | **2024-01-01 ~ 2026-11-09** | NOAA GOES-16/18/19 原生 `ABI-L2-LST2KMF` (`lst_c`) 与 `ABI-L2-AODF` (`aod`) |
| **2 年近天底卫星 SW 专项库（冷层）** | `/Volumes/weather_data/weather_cold/v30_near_nadir_sat_2yr.db` → `near_nadir_sat_hourly` | `17.2 MiB` / **`74,922` 行** | **4 站**（`LLBG/OEJN/SAEZ/SBGR`） | **2024-10-01 ~ 2026-12-16** | `sw_obs_wm2, sat_source (IODC_LSA_SAF_OM/IODC_MDSSFTD_NATIVE/GOES16/19_ABI_DSRF), vza_deg` |
| **实时卫星辐射缓存** | `weather_hot/runtime/board_satellite_cache/`（`data/runtime/` 软链） | `110` 文件（实时滚动） | 49 站分片 | 实时滚动 | DWD SIS / GOES DSRF / LSA-SAF IODC / Himawari SWR 实时帧；另 `data/runtime/seb_bsm_himawari_l1b_live_frames_v1.json` |
| **2 年纯原生辐射斜率先验历史** | `weather_ssd/data/runtime/bayes_basket_target_nwp/native_rad_prior_history_v1.json` | `991 KiB` | 49 站 | 2 年滚动 | 供 `p0_ngr_v14` 辐射斜率先验 |

---

## 四、高空热力场（T925 / T850 / T700）、边界层（BLH）、低云与逆温

| 资源 / 表 | 存储层与完整路径 | 体积 / 行数 | 站点 | 时间跨度 | 核心字段与说明 |
|---|---|---|---|---|---|
| **2 年原生 GFS 0.25° 高空与低云库（冷层 · 零泄露推荐）** | `/Volumes/weather_data/weather_cold/gfs025_upper_air_2yr.db` → `gfs025_upper_air` | `69.1 MiB` / **`209,524` 行** | **49 / 49** | **2024-10-24 ~ 2026-12-17** | `t925_c, t850_c, t700_c, blh_m, lcdc_pct, dlwrf_wm2, knowable_at_utc`（原生 GFS 0.25° strict-as-of，`station_grid_cells` 49 站齐） |
| **实时原生 GFS 0.25° 高空库（热层）** | `weather_hot/gfs025_upper_air_live.db` → `gfs025_upper_air_live` | `1.4 MiB` / `5,292` 行 | **49 / 49** | **2026-12-18 ~ 2026-12-23**（实时增量） | 接续上面 2 年冷层库，含 `published_at_utc, source_provider` |
| **2.1 年历史高空廓线库（Open-Meteo）** | `weather_ssd/data/tmax_physics/upper_air_historical.db` → `upper_air_hourly` | `124.2 MiB` / **`907,872` 行** | **49 / 49** | **2024-10-24 ~ 2026-12-05** | `t850_c, t925_c, t700_c, blh_m`（注意：属历史拼接预报，**严禁用于 strict-D1 零泄露回测**，研究气候态可用） |
| **SSOT 实时高空 / 逆温雾 / 低云 / 降水 / 日物理表** | `weather_hot/bayes_basket_target_ssot.db` → `calibration_station_forecast_*_version` | • `physics`: `165,331`<br>• `precip_hourly`: `71,079`<br>• `upper_air_hourly`: `43,212`<br>• `inversion_fog`: `42,861`<br>• `lowcloud_hourly`: `10,754` | **49 / 49** | • `physics`: **04-15 ~ 12-28**<br>• `precip`: **07-13 ~ 12-28**<br>• `upper_air`: **12-05 ~ 12-28**<br>• `inv_fog`: **12-03 ~ 12-28**<br>• `lowcloud`: **12-16 ~ 12-28** | 生产前向捕获版本化特征库（实时增量） |
| **实时高空缓存 & 盆地逆温雾 2 年库** | `weather_hot/runtime/seb_bsm_upper_air/`（`808` 项）& `basin_inversion_fog_2yr_v1.json`（`490 KiB`） | `808` 项 + `490 KiB` | 49 站 / 3 盆地站 | 实时滚动 / 2024-11..2026-11 | 实时 SEB-BSM 高空廓线；`ZUUU/ZUCK/ZBAA` 晨间破雾历史 |
| **2 年 GFS 0.50° 先验缓存（冷层归档）** | `/Volumes/weather_data/weather_cold/t1_cache_offload_20261219/brain/231dd332.../scratch/gfs_0p50_priors_v1.sqlite` | `17 MiB` | — | 2026-12-16 归档 | 同期归档有 74d P0 消融预计算 `.pkl` 集（总约 `380 MiB`） |

---

## 五、数值天气预报（NWP）确定性、集合成员轨迹、TAF 与 WRF

| 资源 / 表 | 存储层与完整路径 | 体积 / 行数 | 站点 | 时间跨度 | 内容与说明 |
|---|---|---|---|---|---|
| **热层 17 套全球+区域确定性点预报库** | `weather_hot/regional_point_runs.sqlite` → `calibration_regional_point_run` | `1,092.4 MiB` / **`782,160` 行** | **49 / 49** | **2026-07-25 ~ 2026-12-24**（实时增量） | 含 `IFS_HRES/AIFS_SINGLE/GFS_025/GFS_025_HOURLY/GFS_SFLUX_13KM/AIGFS_025/ICON_GLOBAL_13KM/GDPS_15KM/UKMO_GLOBAL_10KM/ARPEGE_025` + `HRRR/NBM/ICON_EU/JMA_MSM` + 3 家中继 |
| **2 年原生确定性历史曲线库** | `weather_ssd/data/tmax_physics/native_det_historical.db` → `calibration_regional_point_run` | `85.5 MiB` / **`81,634` 行** | **49 / 49** | **2024-11-01 ~ 2026-08-12** | 纯原生 `ECMWF_IFS_HRES` + `NOAA_GFS_025` 历史 |
| **原生确定性逐小时物理场（已冷迁）** | `/Volumes/weather_data/weather_cold/t1_cache_offload_20261219/weather_ssd_data/deterministic_point_physics.db` | `343.9 MiB` / **`161,145` 行** | **49 / 49** | **2026-07-25 ~ 2026-11-29** | `pr, sw, tcc, td` 等逐小时物理场（注：12-19 已从 `weather_ssd/data/` 迁入冷层） |
| **3 年 D-1 逐小时预报与低云捕获** | `weather_ssd/data/tmax_physics/train.db` → `forecast_d1_hourly` & `forecast_lowcloud_capture` | `9,901,248` & `50,568` 行 | **49 / 49** | **2024-01-01 ~ 2026-12-11** | D-1 逐小时全要素预报 + 低云前向捕获 |
| **6 大集合成员逐小时轨迹（⚠️ 双份分叉）** | ① `weather_hot/runtime/member_trajectories.db`（旧停更）<br>② `weather_ssd/data/runtime/bayes_basket_target_nwp/member_trajectories.db`（在写） | ① `477.1 MiB` / `153,310` 行<br>② `105.9 MiB` / `34,303` 行 | **49 / 48** | ① **09-29 ~ 12-11**<br>② **09-19 ~ 12-23**（在写） | 后续复用请注意两库时间衔接与去重！ |
| **AIFS 集合历史全轮次研究库（冷层）** | `/Volumes/weather_data/weather_cold/aifs_ens_research/aifs_ens_allruns.db` & `aifs_ens_members.db` | `2.44 GiB` (`2,507,262` 行) + `854 MiB` (`854,505` 行) | 45–49 站 | 2026-09 封存（`384` runs） | 含 `research_aifs_step_values` 压缩温度格点与历史成员日高 |
| **AIGEFS 集合历史全轮次研究库（冷层）** | `/Volumes/weather_data/weather_cold/aigefs_ens_research/aigefs_ens_allruns.db` | `1.49 GiB` / `1,556,448` 行 | 45–49 站 | 2026-09 封存（`392` runs） | 含 `research_aigefs_step_values` 压缩格点 |
| **NWP 原始归档包 & 历史冷捕（冷层）** | `/Volumes/weather_data/weather_cold/nwp_raw_tar_20261029/` & `nwp_cold/` | `752 MiB` tar + `captures/` + `taf_revision_training/` | — | 2026-07 ~ 10 | `official_nwp_sources_gefs_pf50_older_7d.tar` 等 |
| **TAF 历史前向捕获** | `weather_hot/bayes_basket_target_ssot.db` → `calibration_forward_taf_capture` | `30,875` 行 | **49 / 49** | **2026-07-28 ~ 2026-10-27** | 修订序列与原始发报时间 |
| **局部 WRF 运行与回放归档（外置盘）** | `/Volumes/weather_data/wrf_apps/`（`run/` 74 项、`archive/hindcast_20261022/`） | 外置盘 | 四川盆地 `ZUUU` 等 | 2026-10 ~ 11 | 另本机 `weather_hot/wrf_static/` 含静态地形 |
| **静态地形海拔表 / M3 训练特征集** | `data/runtime/listing_forecast_f_terrain_v1.json` & `data/tmax_physics/m3_station_days.json` / `all_report_traj_24h_v1.pkl` | `119 KiB` / `107 MiB` / `32 MiB` | **49 / 48–49** | 静态 / 2024–2026 | NWP 模式格点海拔订正与 M3 轨迹特征缓存 |

---

## 六、生产 SSOT、冷搬分表、市场 L2 盘口与回测面板

| 资源 / 表 | 存储层与完整路径 | 体积 / 行数 | 覆盖与说明 |
|---|---|---|---|
| **生产主 SSOT（热层）** | `weather_hot/bayes_basket_target_ssot.db`（`data/` 软链） | **`49 GiB`**（+64M WAL） | 现行生产唯一主库；含 `obs_vs_fc_shift_lane_evaluation` (`13,287` 行，12-01..21)、`seb_edge_stop_lane_evaluation` (`632` 行，12-06..21)、集合成员、真值、前向物理特征等 |
| **SSOT 冷搬分表（冷层，27 个库）** | `/Volumes/weather_data/weather_cold/ssot_rows/*.sqlite` | **`161.64 GiB`** | 含：`basket_official_ws_snapshot.sqlite` (`32G` + `2026_12` `2.6G`)、`calibration_cross_native_ensemble_oos_prediction.sqlite` (`33G`)、`oos_evaluation.sqlite` (`23G`)、`basket_probability_envelope.sqlite` (`16G`)、`basket_p0_preselection_plan.sqlite` (`15G`)、`basket_policy_training_fact.sqlite` (`10G`)、`historical_member_run` (`4.1G`)、`update_proof` (`3.8G`)、`inventory_snapshot` (`3.4G`) 等 |
| **SSOT 历史备份与快照（冷层）** | `/Volumes/weather_data/weather_cold/` 下：<br>• `ssot_compact_20261209/bayes_basket_target_ssot.pre_compact_backup.db`<br>• `archive_snapshots/archive_full_20261108.db`<br>• `ssot_reclaim_20261209/`（11 个 reclaimed 分表）<br>• `retired_archive_tables_20260930/`（4 个 `.sql.gz`）<br>• `ssot_preselection_rolling/`（151 个 `.jsonl.gz`） | • **`89 GiB`**<br>• **`20 GiB`**<br>• **`~11.5 GiB`**<br>• **`~703 MiB`**<br>• **`~1.6 GiB`** | 压缩/清理前全量保险快照，非日常查询入口 |
| **实时官方 CLOB WS 盘口（唯一实时源）** | `weather_hot/market_ws/`（`market_ws_quote_shards/` 1,575 分片 + manifest） | 实时滚动至 **12-21 20:44** | 生产唯一合法实时盘口来源 |
| **实时官方 L2 帧月度归档侧车（热层 · 新）** | `weather_hot/l2_archive/official_l2_frames_2026_12.sqlite` | `55.6 MiB` / **`71,849` 行**（`616` slots） | 48 站，**2026-12-19 04:40Z ~ 12-21 12:40Z**（5m 级实时官方多档 L2，压缩 `buckets_zlib`） |
| **停写冷快照盘口库（禁作实时源）** | `weather_hot/market_ws_official_evidence.sqlite`（12-10 停写） | `756.1 MiB` / `79,592` 快照 | 2026-07-28 ~ 2026-12-10；仅作历史回放参考 |
| **L2 零泄露回测面板与缓存（热层）** | `weather_hot/cache/`（总计 **`2.54 GiB`**） | • `zero_leakage_panel_v2.pkl` (`192M`) + `_zero_leak_*.pkl` (`337M`)<br>• `live_regime_l2_clob_60d_v32_1.pkl` (`263M`, 现软链指向) + 4 份旧 `60d*.pkl` (`949M`)<br>• `v32_clean_panel_f1_f6.pkl` (`79M`)、`v32_clean_l2_stage_a_60d.pkl` (`34M`) | **⚠️ 注意**：`live_regime_l2_clob_current.json` 当前仍绑定 `p0_seb_bayes_v32_1`（落后于现役 `v34`） |
| **服务负载 / 保留索引 / 权重训练库** | • `weather_hot/runtime/serving_payload_cache.db` (`396.8M`, 停在 12-07) vs `data/runtime/.../serving_payload_cache.db` (`23.6M`, 12-01..18)<br>• `weather_hot/runtime/native_retention_ref_cache.sqlite` (`165.5M`)<br>• `weather_hot/runtime/p0_admitted_scope_memo_v1.sqlite` (`87.0M`, 在写至 12-21)<br>• `data/fusion_blend_training.db` (`85.5M`, 含 `station_model_weight_fact` `54,295` 行)<br>• `data/runtime/bayes_basket_target_cash_phase/forward_observations.sqlite3` (`45.1M`)<br>• `data/clob_order_service_idempotency.sqlite` (`1.1M`, 实时订单幂等库) | 详见左列 | 另有历史纸盘库 `paper_ledger.db` (`8.7M`)、`paper_ledger_aligned.db` (`8.1M`)、`tiebreak_cell_shadow.db` (`0.3M`) |

---

## 七、已固化站点静态图谱、模型 Artifacts 与外部接口配额

### 7.1 核心静态配置与在役模型（`weather_ssd/config/`）
- **站点气候/地形/风向资产**：`config/stations/station_climate_terrain_atlas_v1.json`（`1,095 KiB`）、`station_8yr_hourly_clim_v1.json`（`717 KiB`）、`seb_bsm_station_profiles_v2_2.json`（`439 KiB`）、`station_archetypes_and_regimes_v1.json`（`29 KiB`）、`config/forecast_sources/station_dedicated_f_params_v1.json`（`19 KiB`）
- **现役生产模型与运行缓存**：
  - 盘前 P0：`p0_ngr_v14`（`data/runtime/bayes_basket_target_nwp/p0_ngr_fit.json`，`39 KiB`，`n_records=8,352`，`2026-12-21T05:44:56Z` 拟；附增量缓存 `p0_ngr_records_cache_v1.json` `35M`、`p0_ngr_det_history_cache_v1.json` `1.2M`）
  - 日内 P1：`config/trading/mos_bayes_production_v1.json` 托管 **`p0_seb_bayes_v34`**（`config/artifacts/p0_seb_bayes_v34.json` `273 KiB`，协同 `p0_mos_bayes_v10.json` `37 KiB`）；`config/artifacts/` 下另留存 `v1..v32_1` 历史封签件。
  - 执行车道：`config/trading/strategy_lanes_v1.json`（现行唯一生产配置；`strategy_lanes_v2.json` 为 v32 RC1 遗留双轨件，仍被旧单测断言）。

### 7.2 外部数据源接口与配额约束（严禁重复抢配额）

| 数据源类别 | 域名 / 接口 | 对应模块 / 脚本 | 配额与避坑规则 |
|---|---|---|---|
| **官方航空实况** | `aviationweather.gov` (AWC)、`madis-data.ncep.noaa.gov` (MADIS 5m)、`tgftp.nws.noaa.gov` (TAF) | `awc_observation_builder.py`、`pr12_awc_observation.py`、`noaa_tgftp_taf.py` | 生产高频轮询，最高权威 |
| **历史机场 METAR** | `mesonet.agron.iastate.edu` (IEM) | `scripts/fetch_20yr_metar_climatology.py`、`scripts/build_same_day_climatology_metar.py` | **2016–2026 已全齐（704.7 万行），勿重抓！** 后续增量必直连、`workers=1..2, sleep>=2s`（经代理并发 `>=4` 易触 `429`） |
| **NASA POWER** | `power.larc.nasa.gov/api/temporal/daily/point` | `scripts/fetch_nasa_power_climatology.py` | **2016–2025 已全齐（49 站 `178,997` 行），零 Open-Meteo 配额！** |
| **原生卫星云/辐射/LST/AOD** | `opendata.dwd.de` (DWD SIS)、AWS S3 `noaa-goes16/18/19`、EUMETSAT LSA-SAF IODC、`hokusai.eorc.jaxa.jp` (Himawari) | `dwd_sis_radiation.py`、`goes_surface_radiation.py`、`lsa_saf_iodc_radiation.py`、`jaxa_ptree_radiation.py` | 免费公有云/FTP，零 Open-Meteo 配额占用 |
| **Open-Meteo 族** | `*.open-meteo.com` | `bayes_basket_target/open_meteo_quota.py` | **共享出口 IP `10,000` 权重/UTC 日上限！** 日常固定预留：`deterministic_relay=1,500`、`best_match_hourly=1,300`、`mos_production_satellite=600`、`seb_bsm_upper_air=250`（合计 `3,650`）；其他研究默认上限 **`500/日`**，严禁越界 |
| **官方原生 NWP 对象存储** | ECMWF Open Data S3、NOAA (`gefs/gfs-bdp/hrrr-bdp/nbm-grib2/nws-graphcastgfs/urma`)、DWD、ECCC、Meteo-France、RISH (JMA MSM)、UKMO AWS | `resident_nwp_producer.py`、`native_deterministic_point_archive.py`、`capture_*_forward.py` | 生产直连发布方原始格点 |
| **已放弃/不可达源** | `www.ncei.noaa.gov`、`noaa-global-hourly-pds.s3.amazonaws.com` | — | 实测 `SSL_ERROR_SYSCALL`，放弃使用 |

---

## 八、本轮盘点发现的 4 项资源治理提醒（未擅动，供参考）

1. **双份分叉库**：`member_trajectories.db`（热层 `477M` 停于 12-11 vs 主仓 `106M` 在写至 12-23）与 `serving_payload_cache.db`（热层 `397M` 停于 12-07 vs 主仓 `24M` 12-01..18）存在两处物理副本，写脚本前请显式核对路径。
2. **SSD 可释放候选（当前余 `21 GiB`）**：`weather_hot/cache/` 下保留了 4 份旧 `live_regime_l2_clob_60d*.pkl`（合计 ~`950 MiB`），及 12-10 已停写的 `market_ws_official_evidence.sqlite`（`756 MiB`），如 SSD 再次紧张可优先考虑冷迁。
3. **L2 面板版本待同步**：`weather_hot/cache/live_regime_l2_clob_current.json` 仍指 `p0_seb_bayes_v32_1`，后续跑 L2 回放前需随现役 `p0_seb_bayes_v34` 同步刷新。
4. **外置盘旧仓副本**：`/Volumes/weather_data/weather/` 为 12-10 迁移前的旧主仓副本，仅作历史冷备，避免误当主仓读取。
