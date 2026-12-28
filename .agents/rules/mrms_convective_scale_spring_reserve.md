---
trigger: always_on
description: 春季对流活跃期前战略储备记忆：启用北美 13 站 2 年 NOAA MRMS 1km 雷达库（xsc[14] 命中/擦肩分岔尺度算子）与 Stage-B 联合迭代，禁重走已证伪的雨前均值压温路线
---

## 春季对流季战略储备：北美 2 年 `MRMS` 雷达分岔尺度算子与 `Stage-B` 联合迭代

1. **触发时机与核心指令**：
   - 待入春北美对流活跃期前（每年 `3–4 月` 备战 `4–9 月` 暖对流季），或启动下一代 `Stage-A + Stage-B` 联合重拟时，择机启用本次建成的 **`75 MB` 北美 13 站（12 美国 ASOS + `CYYZ`）完整 2 年 `NOAA MRMS 1km` 多普勒雷达库**与 **`Stage-B` 融合层**做联合迭代与实时采集上线评估。

2. **已验证物理结论与禁走死胡同（防重复踩坑）**：
   - **严禁重走已证伪的传感器与“雨未落地前压低均值（`phi <= 0`）”路线**：
     - 30 站卫星上风 `40 km` 1h 暗墙（`Cand-6B1`）与 `MRMS 30–40 dBZ` 上风雷达均值冷池（`Track 2A`）均已严格双门证伪淘汰（`P0` 25km 网格已提前均摊降水致盘前偏冷 `+0.52°C`，而孤立雷雨核约 `50%–60%` 擦肩未命中跑道，强压均值严重误伤擦肩暴晒帧）。
     - 同期已双门证伪淘汰项（勿重复勘探）：`GFS/Noah-MP 0–10cm` 表层土壤温湿直采（25km 植被网格过蒸发冷偏 vs 机场硬化跑道快排）、静止卫星 `10.4µm` 红外冷云顶（高空卷云砧虚警）、全向干报文 `VCTS/CB/TCU`。
   - **唯一立项正交机制——对流“命中锁顶 vs 擦肩暴晒”双向分岔尺度算子（`Track 2B`，挂退役槽 `xsc[14]` / `pidx=47`，`1 DOF`，`>= 0`）**：
     - **公式**：`S_ANY_DBZ30_SMOOTH = clip((max(loc_10km_dbz, ring_15_45km_dbz) - 25.0) / 25.0, 0.0, 1.5) * g_day * rem`（零高空引导风依赖，与现役 15 个 `x_scale` 槽最大相关 `|r| <= 0.164`，未触发或非北美站严格 `== 0.0`）。
     - **实测基准（锚定 `P0 v17.7` 2yr `406,541` 帧）**：2yr 3 折因果 CV 全队 `FS = -2.52 bps / MO = -2.53 bps`（`3/3` 折全胜，`P = 99.6%`），北美 12 站 **`-9.60 bps`**（**`4–9 月` 暖季 `-12.30 bps`**，`12/12` 站、`21/24` 月全正；扣除全局 `g0*rem` 漂移后仍净赢 `-7.48 bps`）；秋冬 `BLIND >= 10-23` 北美物理核 `ΔP_seb = -4.06 bps`。

3. **春季启用必解耦合点（为何必须 `Stage-A + Stage-B` 联合迭代）**：
   - 冻结 `Stage-B v4` 按精度加权融合 `P0` 与 `P_seb`：当 `Stage-A` 诚实拉宽对流分岔 `σ_seb` 时，旧 `Stage-B v4` 会机械降低 `P_seb` 权重倒向窄尾 `P0`，吞掉大部分 `P_seb` 尺度增益（致秋冬淡季全队 `ΔP1` 衰减至 `-0.02 ~ -0.08 bps`）。
   - **联合迭代三步走**：① 让 `Stage-B` 显式兼容物理分岔扩宽（避免把真实雷暴路径分岔误判为 `Stage-A` 失准而退回窄 `P0`），在暖季滚动窗与闭日盲窗重验 `ΔP1` 双门；② 放开 `validate_v36_4_sign_hygiene` 对 `xsc[14]` 的退役零锁（改为 `>= 0` 单调正界）；③ 待暖季全链 `P1` 双门过关后，再部署轻量级 AWS S3 `MRMS` 流式实时拉取侧车。

4. **受保护本地战略资产（清理 `scratch/` 时严禁误删）**：
   - 2 年白天雷达主库（`75 MB`, `143,637` 行, `2024-11-01..2026-09-22`, SHA256 `56f83c2328f905275d48f8638d1447af650ad17d0ea7a711f03546fe0a1b8d94`）：`/Users/xiong/weather_ssd/scratch/v37_5_ch6_dual_breakthrough_arena/path2_6a2_mrms_2yr/mrms_na13_2yr_daytime.sqlite`
   - 近 84 天雷达衔接库（`3.7 MB`, `17,446` 行, `2026-09-23..2026-12-15`, SHA256 `dc6237ecdf6340032ead5673bf1e7251d4e4506009a0ec396cff683818feeb04`）：`/Users/xiong/weather_ssd/scratch/v37_5_ch6_radar_ch3_soil_poc/ch6_convective_precursor/mrms_na13_84d.sqlite`（合入共 `161,083` 严格 `valid_utc <= obs_ts - 60s` 站时）
   - 验真报告、候补制品与复现脚本：`/Users/xiong/weather_ssd/scratch/v37_5_ch6_dual_breakthrough_arena/path2_6a2_mrms_2yr/path2_mrms_2yr_report.json`、`p0_seb_bayes_v37_5_path2_mrms_scale_candidate.json`、`step1_fetch_mrms_2yr_and_gfs_steer.py`、`step2_step3_mrms_2yr_xray_and_dual_gate.py`。
