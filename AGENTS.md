# Polymarket Auto Buyer（本地）

## 目标与现行生产车道
- **总纲**：实盘无自动买 NO 车道；`basket` 永久停买（`enabled=false`），仅驱 P0/P1 生产链；开关与预算（`STAKE_DIALS`，宪章 252）由 `config/trading/strategy_lanes_v1.json`（`strategy_lanes.py`）托管。
- **`obs_vs_fc_shift`（`bayes_basket_target/obs_vs_fc_shift_lane.py`）**：衔接 SEB-BSM×P1，`max_evidence_lag_hours=0`，`decouple_a_resonance_b` 跨线解耦，曾有 `FULL_SAT` 拒白天 `METAR_ONLY_NO_SAT`；A（37 `C` 站早盘 `tau∈[0.30,0.50)` 单桶买 YES，`0` 桶 `shadow_control=1`），B（49 站午后 `tau≥0.45` 纠缠双桶，允许 A 死桶后入）。
- **`seb_edge_stop`（`bayes_basket_target/seb_edge_stop_lane.py`）**：仅消费校准 `P1`（`p0_seb_bayes_v34`，`enable_d3=true`），经 1-DOF 归一化香农熵刹车（`p1_entropy_brake`：`brake_entropy_c=0.055`，零 Stage-A `P_seb` 耦合）与纯凯利连续方程 49 站 `TAKER_1B/2B` 买 YES（`max_evidence_lag_hours=0`），`p1_mid` 或死桶 FOK 止损。
- **`certain_win_recycle`（宪章 100/264，`bayes_basket_target/certain_win_recycle.py`）**：已锁必胜份额在新鲜官方 `0.001` tick 盘口挂 `0.999` GTC 卖出回笼资金。

## 概率引擎与预报源
- **盘前 P0（宪章 281，现行 `p0_ngr_v14` / `calibrated_native_cross_ensemble_p0_v40`）**：
  - 6 套原生全球集合＋11 家原生确定性四层全规范见 `docs/P0_FULL_CHAIN_CALIBRATION_V11.md`（训练/门控/服务共用 `p0_ngr.predict_batch`，宪章 224 地板 `1e-3`）。
  - **零回退与解耦重拟**：`fallback_probabilities` 已删，未过宪章 240 门或缺输入抛 `FAIL_CLOSED_NO_P0` 停牌；每日 `03:36Z` 只读 `fit_p0_ngr` 走增量缓存与 SSD 侧车库，零 HDD IOPS。
- **日内 P1（宪章 285，现行 `p0_seb_bayes_v34`）**：
  - 状态空间贝叶斯引擎（`seb_bayes_p1.py` / `p2_intraday_kalman.py` / `mos_bayes_production_v1.json`，协同 `p0_mos_bayes_v10`），以无掩码 P0 为先验根。
  - 融合全结算报文（含 `:30` 及 `:31–:59` 晚发结算报，`ALL_SETTLING_REPORTS_UP_TO_CEILING`）、卫星辐射与边界层强迫，输出校准概率与闭式预期最高温；缺证据/过期/换根即等待。
- **概率读取与双层校准**：
  - 读概率一律走 `stage_authority.served_belief_row`（`P1 > P0`；宪章 260/283）。
  - 双层校准（宪章 259）：A 评整条 `P(T=k)`（宪章 211/240：LogScore 主裁、CRPS、Brier、PIT）；B 评交易桶（对市场前推 LogLoss＋可靠性图），不进校准链。

## 工程原则（必须遵守）
- **沟通与推进**：
  - 中文回应并称呼“熊先生”；聚焦当前要求，不复述历史噪声。
  - 长任务先写可验证终点线（Goal），阶段复盘“已完成/仍阻断/下一步”，收尾说明“下一个主线任务”。
  - 主线默认推进到闭环（策略/执行/补丁改动、扩范围或不可逆外部变更必停下待批）；退役代码删净不留分叉，已否定根因不重提。
  - **改后二次自审（复杂非前端任务）**：每次改完代码且测试通过后，须对照目标再次审查整体方案与代码改动是否符合预期；若发现偏差、隐患或未达预期，须主动提出问题与熊先生讨论，禁带病交付。
- **改码分级与回测铁律（最高禁令）**：
  - **纯工程 Bug 可修**：不改策略口径的确定性代码缺陷，全链路定位根因后做最小修复并验证。
  - **交易/执行策略与打补丁严禁擅改**：凡改变信号、定价、执行或过滤的改动，**严禁自行改码**；须先出回测报告呈熊先生**充分确认批准**后方可实施。
  - **敬畏盈亏同源，防叠补丁饿死**：严禁为堵局部亏单层层打补丁致订单萎缩饿死；**订单留存率（参考 `≥90%`）仅作防叠补丁萎缩护栏，不是唯一核心指标**，策略评判须综合考量 `PnL`、`ROI`、`Sharpe`、`MaxDD` 与被误杀盈利单拆解，禁拿核心净利换表面胜率。
  - **上下游严格分离**：上游（`P0`/Stage-A/Stage-B）只追求物理真实与全分布校准，**只认四门与五簇 OOS LogLoss 胜出及上游门槛，不优先考虑实盘订单**，绝不为迁就下游扭曲概率；下游专注市场微结构、逆向选择防御、仓位与入场物理门。
  - **回测真实可靠，数据经得起考证**：须全样本 strict-as-of，**严禁挑选样本、未来泄露、凑参过拟合**；底层数据、时戳与口径血缘须真实可溯源、经得起逐笔核验。
  - **执行车道回放先对齐现役**：`seb_edge_stop` 回测须先逐项对齐现行 `bayes_basket_target/seb_edge_stop_lane.py` 与 `config/trading/strategy_lanes_v1.json`（信念公式与入参、连续方程门槛、`min_entry_tau`、`max_spread` 与止损开关），签名漂移须报错不得静默；`peak_regime` 只准用盘前预报曲线因果重建，禁用实测峰值时刻。
  - **真实多档 L2 多时点裁判（`docs/LIVE_REGIME_L2_BACKTEST_PROTOCOL.md`）**：CLOB 回测必走 `scripts/replay_live_regime_clob.py` 与 `scripts/optimize_joint_portfolio_l2.py`（官方 WS 多档 L2、`:03/:25/:45` 多时点、`<=obs_ts-60s` 因果重算死桶、直接调生产撮合/止损核、同帧扣深度与 `0.999` 摩擦）；**严禁合成 L1 假深度或单点 `LEGACY_EOH`**，基线须先复现实盘病灶。
  - **L2 评估面板 SHA256 自动同步**：回放默认经 `scripts/build_live_regime_l2_v29_panel.py` 按生产制品 SHA256 自动校验重刷 `zero_leakage_panel_v2` 当前面板与清单（不支持的未来 `feature_profile` 即 fail closed，零常驻进程，**禁拿旧版面板回测**）；看板只读显式展示同步态与 5m 归档侧车。
  - **回测五项残余偏差必披露与前向对账**：报告须显式披露并折现——（1）离散抽样 vs 实盘 `35s` 连续轮询逆向选择损耗；（2）跨季样本权重与断档期；（3）执行参数接触历史集的均值回归（预期 ROI 按 5–7 折评估，验邻域平坦高原与日级 Bootstrap）；（4）整点帧 vs 亚小时 `:30`/SPECI/MADIS/丢星实时流；（5）FOK 抢单与双腿滑腿敞口；上线后冻结参数前向盲测并做闭日回放对账。
- **SEB 物理与建模红线（正交八铁律）**：
  1. **低自由度与禁过拟合**：坚持奥卡姆剃刀、少参数（新增自由度须有物理依据与显著稳健 OOS 收益）；优先无量纲物理状态连续映射，禁无物理推导的硬编码常数、魔法补丁与细碎硬阈值切分。
  2. **分层正交与跨层联动**：Stage-A（`P_seb`）垄断全部实况物理算子且全链唯一口径；Stage-B/C 仅做基于进度与精度的纯信息融合，禁冻结有偏内层在外层二次掺入物理特征打补丁或开单站池化特例；改 Stage-A 须拆净外层旧补丁并同步重拟 Stage-A/B/C 与整链 OOS/CLOB 核验（改外层可冻结 A 单独重拟）。
  3. **算术守恒与账本完备**：物理先验中心严格等于 `盘前基准 + ∑各通道贡献`（禁隐性折扣、静默截断或幽灵偏移），并与后验截断期望（Censored Floor）在层级和 UI 严格解耦；禁下游算子替上游缺失项反号顶包，缺失机制（如 `ΔLW↓`）须在对应通道显式建模。
  4. **相对异常与乘性连续门控**：日内算子围绕相对 P0 预期的异常增量与边际变化率（`Δ/Δt`）构建，禁无实况异常门控的纯盘前背景量或裸绝对状态量二次计入/重扣；条件算子须用无量纲连续乘性阀门 `g(state) ∈ [0, 1]`，前提不存在时严格归 `0`（禁 `c0 + c1·state` 常数底薪与硬编码 `if-else` 站点/日期特判）。
  5. **一槽一原子机制**：每个活跃 `phi[i]` 仅表征单一不可再分物理机制；禁 `A + c·B` 手工加权拼接跨层/异质变量或正负异质事件（如 `TREND` 与 `TS/CB`）共用斜率；禁在温湿/平流特征中代数偷渡 `T_obs`/`ΔT`。
  6. **拟合器锁单调边界与卡零回溯**：所有参数拟合器须在优化求解期原生锁定物理单调/符号边界（`>=0` 或 `<=0`，禁无约束拟合后事后硬截断或放开约束）；除显式备案双向先验项外，活跃算子落盘前强校验 `sign_violations == 0` 且 6 大通道各自满足物理方向；权重卡死 `0` 边界须回溯剥离上游混杂/共线或原地冻结退役（固定 29 维下标不顺移）。
  7. **训练-推理同源与统一精度**：训练与线上须同源存原始报文、共用唯一全字段无损解码器（覆盖半点/`SPECI`、主报、近期天气、`TREND`、`RMK` 亚度/变压/极值/降水/告警，禁漏列截断）、同一结算报文序列与纯函数特征核及 strict-as-of 连续 `P0` 锚点，黄金样本逐槽误差 `< 1e-9`；有 `RMK` 必用亚度值，仅整度时保留舍入不确定性（两整度差 `2°C` 实为 `1–3°C`，禁单凭差值判跨 `1.5°C` 硬阈值）；入模经高精度恒等替换（0 增参）、SEB 正交通道聚合与逐通道 OOS 消融淘汰。
  8. **禁单站特权与严苛 OOS**：普适斜率全局/气候原型共享，禁全特征单站分裂、单站特权正则或对站点代码（如 `if station == 'ZUUU'`）开后门；单站调优仅走两级分水岭：（1）连续物理/地形坐标（优先），（2）分层贝叶斯收缩（Empirical Bayes / 部分池化）。任何算子/门控/约束变更禁凭单场案例上线，必经全站 strict-as-of 前向消融（CRPS / LogLoss、分桶校准度、反号消除率）并获批后落盘。
- **反全局平均掩护与地形分簇门禁（`verify_four_gate` 固化）**：
  1. **`G2-Cluster` 分簇无短板**：全局算子/先验改动除过 49 站 `ΔP_seb_LL ≤ 0`、`ΔP1_LL ≤ 0` 与 `Win15` 冬季门外，须披露五大地形簇（`C1` 海岸冷涌、`C2` 封闭盆地、`C3` 高原焚风对流、`C4` 高纬锋面、`C5` 干线季风）分簇 OOS LogLoss；禁以大盘微增掩盖局部退化，任一簇盲测 `ΔP1_LL > +0.0010` 即一票否决封版（上游严守四门与五簇校准口径，不以实盘订单左右上游概率）。
  2. **`G1-Regime` 三维相态解耦**：地面云/雾/风/温湿效应依赖边界层三维结构（`BLH`、逆温顶盖、`ρ/ρ₀`、`sin α☉`）；涉边界层相变（破雾/锁盖、高空平流下传/冷池阻隔、干对流/湿冷池下击）算子须用连续无量纲物理交叉坐标显式解耦，并在深/浅 `BLH`、干/湿露点亏缺等条件切片验残差无偏性，破除正负相抵的线性折叠误差。
  3. **`G1-Forcing` 源体制隔离与激活审计**：引入依赖 NWP 廓线/卫星字段的门控前，须审计 49 站高分区域 vs 全球网格的真实非零激活率与缓存回填完整性，严禁拿默认死值（`blh=700m`）或恒零字段（`s_inv=0`）作门控；分层经验贝叶斯（稀疏槽 `L_{s,k} < 25` 收缩）仅限同 NWP 高空源分辨率体制与同构物理原型内，禁跨洲/跨分辨率混池。
  4. **`G1-Dynamics` 单调/反代偿/防鞭打三重锁**：乘性门控高值区裸耦合斜率须经删失 MLE 实证大于低值区，禁拍脑袋阻尼；高杠杆槽（`L_{s,k} ≥ 25`）若季内稳健离群 `|Z_rob| > 3.5` 且平均门控压制比 `< 0.4×`，判门控错配代偿须修门控禁放任极值；站内高共线同向算子（`|corr| > 0.85`）须监控 2h 摆动 `|Δ_2h μ_lock|`，防局部微扰共振洗盘。
- **单站物理机制解剖与 Atlas 连续泛化**：以亏损单站为显微镜，定位缺失的局地静态地形参数或边界层结构相态，遵循「单站诊断找病根 → 提取客观地形/边界层连续坐标 → 全网通用 0 增参（或极低维）连续物理方程零特判验证」闭环；靠静态客观地理常数（Atlas）而非拟合自由参数实现千站千面，严禁单站手调特判（如 `if station == 'ZUCK'`）或单站独立过拟合。
- **单写者调度法（2026-08-29）**：
  - 写者轮转只放真写 SSOT 车道；**只读工作走独立 executor，不占写者槽**；新增 sweep 不写或超长不进队。
  - 维护车道在生产到期时**禁连占两槽**；单槽 `>300s` 须拆分或移出；WAL `>256M` 且空闲自动 `TRUNCATE`。
- **数据治理与严格 OOS**：
  - 同一事实经唯一 canonical schema 与 lineage 入 SSOT，失配即 fail closed（禁改名/猜测/默认补值/跨表兼容）。
  - OOS 只认闭日 strict-as-of 真值（ASOS 优先/AWC 后备或宪章 225 修补）；forward 标 `observational_candidate_not_oos` 不入 OOS。
  - 旧回放/记录按**宪章 255** 标版本分段报；仅**现行段服务记录**或现行链 strict-as-of 重放可作依据。
- **观测仲裁与聚合源边界**：
  - ASOS 站依次选新鲜 IEM 1m（220，`aggregator_republisher`）、MADIS 5m（210，`official_republisher`）、AWC METAR/SPECI（100）；非 ASOS 选 AWC；唯一赢家由 `reported_trajectory_canonical_station_day_bounds` 给出，禁混源取最大。
  - Open-Meteo 显式标 `aggregator_republisher`（宪章 285 非温湿度辐射云量参考例外），绝不冒充 native。
- **用户域服务与热冷分层**：
  - 核心三常驻（`weather_basket_yes` / `market_ws` / `clob_order_service`）、看板与看门狗运行于 `gui/$(id -u)`，经 `scripts/launchd_exec.py` 启动；禁双活与 `sudo`。
  - 主仓在内置 SSD `/Users/xiong/weather_ssd`（`~/weather` 软链，可脱外盘运行）；热层 `/Users/xiong/weather_hot/`（SSOT/`archive.db`/`regional_point_runs`/`market_ws`/缓存/`.venv`）；冷归档插盘跑 `scripts/ssot_cold_offload_sweep.sh` 至 `weather_cold`。
  - `.venv` 载入重编 SQLite 3.54.1 `_sqlite3`；重建必跑 `bash scripts/sqlite_override/install.sh`，`<3.51.3` 禁开 SSOT。
- **AGENTS.md 治理铁律（`tests/test_agents_md_governance.py` 门控）**：
  - **三维上限**：UTF-8 `≤20,480B`、`≤160` 行、单行 `≤300` 字（禁堆砌），反引号路径须存在。
  - **替换不追加**：只记不变量、在役版与文档指针；升版/退役原地覆盖删旧，禁写演进史、分数、日记或超参表。
  - **核心红线禁删改**：重要规则、宪章、禁止令**严禁擅自精简、弱化、覆盖或删除**；确需修订须先经熊先生明确批准。
  - **禁绑单测**：业务/宪章单测只准断言 `docs/constitution/SYSTEM_CHARTER.md`，禁绑 `AGENTS.md`。

## 上下游评估解耦原则
1. **禁止用锁死旧参数的 L2 否决新模型**：下游执行层参数是在旧模型概率尺度上共同演化调出来的历史阈值，不是绝对真理；不能因上游校准改善引发下游风控尺度排异，就判定上游架构失败。
2. **上游只归纯概率指标管**：上游模型准入仅以严格适当评分规则（`LogLoss`、`ECE`、跨版免重训稳健性）为准，不迁就下游交易阈值。
3. **下游评估必须做因果尺度对齐**：上游概率锐度变化时，L2 回测必须基于训练集做分歧尺度守恒映射或时间折前向重标定（严禁偷看测试集），公平对比新旧模型。
4. **下游极简顺流原则（禁补丁代偿上游）**：下游执行策略只做上游信念概率的顺流兑现与市场微结构/交易所硬护栏（最小成单、盘口新鲜度、深度/点差、物理死桶、必胜回收），严禁堆砌魔法补丁、魔法数字或硬编码决策树去弥补上游概率缺陷；非护栏逻辑坚持极低自由度、少参数、无锚点，禁止网格搜出来的过拟合点、禁止典型离散特判，确保上游概率提升自动转化为下游收益，任何执行改动须经零泄露多档 L2 消融（4 折 + 五簇 + DecLive）呈报批准。
5. **物理护栏单调/平坦高原铁律**：真正稳健的物理/微结构护栏在参数邻域须呈单调或平坦高原，严禁接受非单调凹坑或孤立单点尖峰。

## 事实与执行口径（硬规则）
- **集合注册表**：
  - active registry 仅 6 套原生全球集合：`ECMWF_IFS_ENS_OPEN_PF50`、`ECMWF_AIFS_ENS_GLOBAL`、`DWD_ICON_GLOBAL_EPS`、`NOAA_GEFS_05`、`ECCC_GEM_GLOBAL_ENS`、`NOAA_AIGEFS_OPS_025`（宪章 212/270）。
  - 正式 P0 每 scope 须 `≥2` 套不同 `independence_family_id` 正权组合，绑定原生成员、arrival 与闭日 OOS。
- **49 站全域与量纲（宪章 53）**：
  - 49 站 = 37 `C` 站（`1°C`）+ 12 美国 ASOS `F` 站（`2°F=1.111°C`，清单见 registry）。
  - 丹佛 10-23 起按 `KDEN` 结算（读 `settlement_basis.settled_station`）；香港、郑州、济南不入全域。
  - 桶宽只从 `registry_json` 的 `lower/upper` 现算，禁硬编码；`°C` 量跨站前必换算，序数桶规则不换算。
- **热路径、资源与执行铁律**：
  - 前端禁增热路径读写；阻断原因唯一源 `auto_trade_decisions`。
  - 观测、`station_day_bounds`、decision、intent 与资本预留须原子提交。
  - 重复报文内存去重零写入；无新报文诊断每源 `≥60s`。
  - 采集/解码/测试资源有界（RSS/响应/落盘/余盘＋流式，超限 fail closed），只留最小原始对象与回执。
  - 盘口只认官方 CLOB WS（读盘口车道全关自动停订）；下单只经本机唯一 gateway，写锁外取盘口。
  - 更正/修订报使站日停牌复核，禁自动反手；封禁站由 `config/trading/live_station_exclusions_v1.json` 维护。
- **统计日口径**：统计日固定 ET（`America/New_York`）。

## 读 SSOT 前必查（命名口径）
- **列名不承诺量纲，先 `SELECT DISTINCT` 再写 `WHERE`**：
  - `station_id`：真 ICAO / `*` / 空串并存（registry 含空串），join 或 `GROUP BY` 易漏行或出 `*`。
  - `season_bin`：`summer/winter`、`JJA`、宪章 62 `PEAK/DESCENT/TROUGH/ASCENT/ALLYEAR` 并存（南半球 `JJA`=`TROUGH`），禁混组。
  - `lead_bucket`：`d0..d2_fallback` 与 `h00_12..h48_plus` 共存（宪章 47 认后者）。
  - `run_cycle`：混用 `00Z..18Z`、`PREVIOUS_DAY1/2` 与哨兵，先查分布。
  - **真值双车道（宪章 225）**：含 `AWC` 与 `SETTLEMENT_SOURCE`，必用 `canonical_contract.FORMAL_TRUTH_LANES_SQL`。
  - **站点时区**：只读 `calibration_station_market_timezone_binding` 或 `basket_target_market_registry`；禁读 `calibration_station_registry.timezone_name`。
  - **实时盘口与冷快照禁混**：实时盘口只走 `lane_common.live_ws_snapshot`（`weather_hot/market_ws`）；严禁读已下沉/停写的冷快照表（`basket_official_ws_snapshot`、`market_ws_official_evidence.sqlite`）旧数据。

## 多会话同时开工（并行防冲突）
- **有改动默认提交**：凡对仓内代码/配置/单测做出已验证且获批的实质改动，收尾默认立即单路径 `git commit`（遇 `.git/index.lock` 被占用 `GIT_INDEX_FILE=$(mktemp)` 隔离提交），禁把已生效改动滞留未提交工作区致跨会话误还原；仅明确要求暂不提交时例外。
- **重启唯一入口**：只走 `bash scripts/restart_resident.sh "理由" --who <会话名>`（10m 合并窗，排队码 `0`，看排队与旗标 `--pending`，单服务 `--only clob_order_service`，不改 `data/live_paused.flag`）；禁 `launchctl kickstart`，`targetctl.sh restart` 仅限安装/刷新 plist。
- **归属与占号**：用 `git show --stat <sha>` 判归属；立宪章先查 `SYSTEM_CHARTER.md` **单行提交占号**（撞号禁改他人引用）；动手前 `git status --porcelain -- <路径>`，不碰他人改动。
- **共享 `.git/index` 五铁律**：
  1. 底层 index 操作必设 `GIT_INDEX_FILE=$(mktemp)`；提交后仅对所提路径跑 `git update-index --add --cacheinfo 100644,$(git rev-parse HEAD:<路径>),<路径>` 同步。
  2. 禁 `git reset` 与 `git checkout` 还原；**唯一不碰 index 还原是 `git show HEAD:<文件> > <文件>`**。
  3. 限定路径提交（`git commit --only <路径>`，新文件单路径 `git add`），禁 `git add -A`。
  4. 他人 `D ` + `?? ` 禁代恢复，先 `git ls-files` 与 `git diff HEAD -- <文件>` 核实。
  5. 仅 `0` 字节、`lsof` 空、无 git 进程且 `>10m` 的 `.git/index.lock` 可删。
