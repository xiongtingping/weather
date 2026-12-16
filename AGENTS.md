# Polymarket Auto Buyer（本地）

## 目标与现行生产车道
- **车道总纲**：
  - 实盘无自动买 NO 车道；`basket` 永久停买（`enabled=false`），仅驱 P0/P1 生产链；开关与预算（`STAKE_DIALS`，宪章 252）由 `config/trading/strategy_lanes_v1.json`（`strategy_lanes.py`）托管。
- **`obs_vs_fc_shift`（实况偏移线，`bayes_basket_target/obs_vs_fc_shift_lane.py`）**：
  - 衔接 SEB-BSM×P1，强制当小时新鲜证据（`max_evidence_lag_hours=0`）；曾有 `FULL_SAT` 拒白天丢星 `METAR_ONLY_NO_SAT`；与 `seb_edge_stop` 同站日残差去重。
  - **子车道 A**（37 `C` 站早盘）：`p0_mu_bucket` 基准，`P_seb` 众数偏移（`±1/±2`）单桶买 YES；`0` 桶记 `shadow_control=1`（具体时窗与门槛见代码）。
  - **子车道 B**（49 站午后且 A 未入）：`MKT_mode` 基准，`zone=0`、下界锁死且正组合 SEB Edge，相邻双桶独立股数买 YES。
- **`seb_edge_stop`（SEB-BSM × P1 混合线，`bayes_basket_target/seb_edge_stop_lane.py`）**：
  - 融合 P1（`p0_seb_bayes_v20`）与删失 Student-t `P_seb` 保守信念 `P_exec`，按 `LOCK_CAP` / `SURGE_SWING` / `STEADY` 三态控方向与动态 Edge。
  - **开仓**：49 站跑 `TAKER_1B` 众数/并列众数单桶买 YES（`max_evidence_lag_hours=0`，时窗与早盘门见代码）。
  - **止损**：浮亏且双模同证伪（`P1,P_seb≤mid`）或死桶，FOK `SELL_STOP`。
- **`certain_win_recycle`（确定赢单回收线，宪章 100/264，`bayes_basket_target/certain_win_recycle.py`）**：
  - 已锁必胜份额在新鲜官方 `0.001` tick 盘口挂 `0.999` GTC 卖出回笼资金。

## 概率引擎与预报源
- **盘前 P0（宪章 281，现行 `p0_ngr_v12` / `calibrated_native_cross_ensemble_p0_v38`）**：
  - 6 套原生全球集合＋11 家原生确定性四层全规范见 `docs/P0_FULL_CHAIN_CALIBRATION_V11.md`（训练/门控/服务共用 `p0_ngr.predict_batch`，宪章 224 地板 `1e-3`）。
  - **零回退与解耦重拟**：`fallback_probabilities` 已删，未过宪章 240 门或缺输入抛 `FAIL_CLOSED_NO_P0` 停牌；每日 `03:36Z` 只读 `fit_p0_ngr` 走增量缓存与 SSD 侧车库，零 HDD IOPS。
- **日内 P1（宪章 285，现行 `p0_seb_bayes_v20`）**：
  - 状态空间贝叶斯引擎（`seb_bayes_p1.py` / `mos_bayes_production_v1.json`，协同 `p0_mos_bayes_v10`），以无掩码 P0 为先验根。
  - 融合全结算报文（含 `:30` 及 `:31–:59` 晚发结算报，`ALL_SETTLING_REPORTS_UP_TO_CEILING`）、卫星辐射与边界层强迫，输出校准概率与闭式预期最高温；缺证据/过期/换根即等待。
  - **跨层耦合注意联动评估**：Stage-A 与 Stage-B/C 在尺度、辐射、降温锁顶与太阳进度权重上存在强联动甚至反向纠偏；修改 Stage-A 参数时须同步关注对 Stage-B/C 的传导影响，按需连带重拟并做整链 OOS 核验（外层 Stage-B/C 可冻结 A 单独重拟）。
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
  - **敬畏盈亏同源，防叠补丁饿死**：严禁为堵局部亏单层层打补丁致订单萎缩饿死；改动后**订单降幅须 `≤10%`（保留 `≥90%`）**，须拆解被误杀盈利单，尽量不伤盈利单、禁拿核心净利换表面胜率。
  - **回测真实可靠，数据经得起考证**：须全样本 strict-as-of，**严禁挑选样本、未来泄露、凑参过拟合**；底层数据、时戳与口径血缘须真实可溯源、经得起逐笔核验。
  - **执行车道回放先对齐现役**：`seb_edge_stop` 回测须先逐项对齐现行 `bayes_basket_target/seb_edge_stop_lane.py` 与 `config/trading/strategy_lanes_v1.json`（信念公式与入参、入场窗、`hours_to_peak` 峰值门、早盘门开关），签名漂移须报错不得静默；`peak_regime` 只准用盘前预报曲线因果重建，禁用实测峰值时刻。
  - **低自由度、少参数与禁过拟合**：坚持奥卡姆剃刀，建模与策略设计尽量追求低自由度、少参数（新增自由度须有物理依据与显著稳健的 OOS 收益）；优先以无量纲物理状态变量做连续函数映射，主动识别并禁止无物理推导的硬编码常数/魔法数字、魔法补丁与细碎硬阈值切分，严防自由度爆炸与阈值窥探。
  - **分层正交与禁外层叠物理补丁**：物理核（Stage-A / `P_seb`）垄断全部实况物理算子并保持全链唯一口径；外层池化（Stage-B/C）仅做基于进度与相对精度的纯信息融合，严禁冻结有偏内层而在外层二次掺入物理特征打补丁或开单站池化特例（防跨层正反互搏及左删失折叠一票否决）；内层升级必拆净外层旧补丁并整链重拟。
  - **相对预期异常建模与禁跨层双重扣减**：训练基准锚点须与实盘先验（P0）同构对齐；日内物理算子须围绕相对盘前预期的异常增量（实况减预报）与日内边际变化率（`Δ/Δt`）构建，严禁在已隐含当日天气背景的先验上拿裸绝对状态量（如裸云量）二次重扣。
  - **报文全字段同源解码与正交分层防自由度爆炸**：训练与实时须同源保存原始报文并共用唯一全字段无损解码器（覆盖半点/`SPECI` 连续序列、主报、近期天气、`TREND` 与 `RMK` 亚度温露点/变压/极值/降水/告警，禁漏列与硬截断）；入模必经同源高精度恒等替换（0 增参）、SEB 正交物理通道聚合、普适斜率全局/气候原型共享（禁全特征单站分裂或单站特权正则）、热力学符号单调边界及逐通道 OOS 消融淘汰。
  - **统一观测精度与消除整度/亚度口径分裂**：训练与实盘须用同一解码器、同一条结算报文序列计算最高点、当前温度、降温和升温斜率，消除整度/亚度口径分裂；有 `RMK` 必用报出亚度值，仅整度时保留舍入不确定性（如两整度读数差 `2°C` 实为约 `1–3°C`，不足以单凭差值确认跨过 `1.5°C` 等硬阈值）。
  - **单站调优分水岭与禁站点特权**：后期升级、尤其解决“某个具体站点总是算不准”问题时，永远调“导致该站点特殊的连续物理特征”，**绝对禁止给站点代码（如 `if station == 'ZUUU'`）开后门写死特权**：
    1. 第一优先级：把“站点名字”翻译成“连续物理/地形坐标”（零单站特权，全网受益）。
    2. 第二优先级：分层贝叶斯收缩（Hierarchical Empirical Bayes / 部分池化）。
  - **SEB 物理与概率引擎开发宪章**：
    1. **算术契约守恒（Additivity）**：物理先验中心必须严格等于 `盘前基准 + ∑各通道贡献`。严禁在通道展示值之外掺杂隐性折扣、静默截断或未显式拆解的幽灵偏移；先验物理中心与后验观测截断期望（Censored Floor）必须在层级与 UI 上严格解耦。
    2. **能量账本完备（Completeness）**：禁止让下游算子替上游缺失的物理项“反号顶包”（如用降水/融雪正权重去代偿冬季厚云的长波保温）。缺失的对冲机制（如 `ΔLW↓`）必须在对应物理通道内显式建模。
    3. **实况状态门控（State Gating）**：盘中算子必须受当前真实边界层状态连续可微门控（无云不兑现破云、厚云阻尼 NWP 晴空深混合 `blh_pk`、无逆温不发夹卷底薪、低云封盖阻尼高空暖平流下传）。严禁使用破坏连续性的硬编码 `if-else` 站点/日期特判补丁。
    4. **热力学单调约束（Sign Bounds）**：离线拟合优化器必须对单向热力学算子施加硬符号边界（如融雪/升华 `θ≤0`、降水湿润 `θ≤0`、浅逆温锁冷 `θ≤0`、深对流冲顶 `θ≥0`）。若拟合权重卡死 `0` 边界，必须回溯排查上游共线性而非放开约束。
    5. **严苛样本外核验（Strict-as-of OOS）**：任何算子门控或约束变更，严禁仅凭单场案例上线；必须通过全站点 strict-as-of 前向消融实验（核验 CRPS / LogLoss、分桶校准度及反号消除率）并获批准后方可落盘。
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
  - **三维上限**：UTF-8 `≤16,384B`、`≤160` 行、单行 `≤300` 字（禁堆砌），反引号路径须存在。
  - **替换不追加**：只记不变量、在役版与文档指针；升版/退役原地覆盖删旧，禁写演进史、分数、日记或超参表。
  - **核心红线禁删改**：重要规则、宪章、禁止令**严禁擅自精简、弱化、覆盖或删除**；确需修订须先经熊先生明确批准。
  - **禁绑单测**：业务/宪章单测只准断言 `docs/constitution/SYSTEM_CHARTER.md`，禁绑 `AGENTS.md`。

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
- **重启唯一入口**：只走 `bash scripts/restart_resident.sh "理由" --who <会话名>`（10m 合并窗，排队码 `0`，看排队与旗标 `--pending`，单服务 `--only clob_order_service`，不改 `data/live_paused.flag`）；禁 `launchctl kickstart`，`targetctl.sh restart` 仅限安装/刷新 plist。
- **归属与占号**：用 `git show --stat <sha>` 判归属；立宪章先查 `SYSTEM_CHARTER.md` **单行提交占号**（撞号禁改他人引用）；动手前 `git status --porcelain -- <路径>`，不碰他人改动。
- **共享 `.git/index` 五铁律**：
  1. 底层 index 操作必设 `GIT_INDEX_FILE=$(mktemp)`；提交后仅对所提路径跑 `git update-index --add --cacheinfo 100644,$(git rev-parse HEAD:<路径>),<路径>` 同步。
  2. 禁 `git reset` 与 `git checkout` 还原；**唯一不碰 index 还原是 `git show HEAD:<文件> > <文件>`**。
  3. 限定路径提交（`git commit --only <路径>`，新文件单路径 `git add`），禁 `git add -A`。
  4. 他人 `D ` + `?? ` 禁代恢复，先 `git ls-files` 与 `git diff HEAD -- <文件>` 核实。
  5. 仅 `0` 字节、`lsof` 空、无 git 进程且 `>10m` 的 `.git/index.lock` 可删。
