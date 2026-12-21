# 实盘体制多档位 L2 多时点 CLOB 回测与防伪规范（Live-Regime Multi-Point L2 Protocol）

本规范固化执行车道（`obs_vs_fc_shift` 子车道 A/B、`seb_edge_stop` `TAKER_1B`/`TAKER_2B` 及全组合）的**唯一合法离线 CLOB 回测体制、反虚假回测五项铁律、五项残余偏差披露标准与上线后前向对账规程**，彻底杜绝因假盘口深度、小时末单点抽样、偷看未达报文或凑参过拟合导致的“回测暴利、实盘失血”。

---

## 一、常驻只读裁判与权威入口

1. **单线与体制对齐裁判**：`scripts/replay_live_regime_clob.py`
   - 基于 `100% zero_leakage_panel_v2` 真实多档位官方 Polymarket CLOB WebSocket L2 盘口面板（60 天，覆盖秋季与冬季严格盲测）；默认自动解析并按 SHA256 同步现役 `mos_bayes_production_v1.json` 对应版本面板（`/Users/xiong/weather_hot/cache/live_regime_l2_clob_60d_current.pkl` + `live_regime_l2_clob_current.json`，由 `scripts/build_live_regime_l2_v29_panel.py --auto` 托管；遇未知新 `feature_profile` 立即 fail closed）。
2. **四子车道全组合联合回测与消融器**：`scripts/optimize_joint_portfolio_l2.py`
   - 在同一真实多档 L2 多时点面板上联合仿真 `OBS_A` + `OBS_B` + `SEB_1B` + `SEB_2B` 的跨线去重/解耦、同帧共享盘口深度扣减、日预算上限与五大地形簇（`C1..C5`）表现。
3. **只读硬约束**：所有回测与消融脚本必须 `100%` 只读（SQLite `mode=ro`、独立进程运行，严禁占用 SSOT 写者槽，严禁回写生产配置或 SSOT 表）。

---

## 二、反虚假回测五项硬铁律（违反任一条即判无效虚假回测）

### 铁律 1：永久废除合成固定深度 L1 与小时末单点快照（`LEGACY_EOH`）
- **历史教训**：用合成 100 股 L1 假深度 + 每小时末单次拍照（`LEGACY_EOH`）会掩盖薄盘滑点、低价残次流动性与早盘开窗接飞刀，曾将实盘亏损或微利基线虚增至 `+22% ROI`。
- **强制标准**：
  1. 必须使用真实官方 CLOB WS 多档位 L2 盘口（至少保留 `ask_levels` 前 5 档、`bid_levels` 前 2 档与真实 `price_tick_size`）；
  2. 每当地小时必须至少按 **3 个日内真实时间截面**（`sub=0` `:03` 窗口 `[:00..:10]` 抓开窗暴冲与早盘飞刀、`sub=1` `:25` 窗口 `[:11..:35]` 抓半点前动态、`sub=2` `:45` 窗口 `[:36..:58]` 抓半点报后稳态）因果重放，条件具备时优先加密至每 5 分钟（12 帧/小时）。

### 铁律 2：双时钟 Strict-as-of 硬隔离（零未来泄露）
- **实况与死桶因果重算**：在每一帧盘口精确观测时刻 `obs_ts` 处，只准读取 `valid_utc <= obs_ts - 60s`（预留 60 秒传输与落库延迟）的历史已达报文重算当日已测最高温 `rmax_asof` 与物理死桶集合 `causal_ex_idx`。
- **模型帧因果门控（必须复用 `mos_prefix_acceptance.match_hours`）**：必须调用 `replay_live_regime_clob.resolve_checkpoint_evidence_hour` 读取 `matched_metar_h`（将 `[axis[H]-1500s, min(obs_ts-60s, axis[H]+1800s)]` 内 `:40–:56` 常规报文归入整点 `H` 槽），**严禁用 `int(loc.hour)` 截断美站 ASOS/`MMMX`/欧洲 `:50–:55` 报文**；并按 `max_evidence_lag_hours` 在全部 `sub ∈ {0,1,2}` 严格截断（**严禁硬编码 `sub==0` 放行滞后 1h 的 `H-1` 帧**）。
- **盘前热峰曲线因果重建**：`hours_to_peak` 与 `peak_regime` 只准由盘前预报日变化曲线因果计算，**严禁使用当日事后实测最高温出现时刻**。
- **盘前价格动量因果窗口**：飞刀指标 `ask_drop_60m` 严格定义为 `current_ask - max(prior_asks in [obs_ts - 4500s, obs_ts - 300s])`，严禁混入 `obs_ts` 之后或 `<5m` 同帧噪声。

### 铁律 3：100% 调用生产原装撮合、仓位与止损纯函数（零重写漂移）
- 严禁在回测脚本中手写简化的“按 `best_ask` 买固定金额”逻辑；必须直接 `import` 生产模块（`bayes_basket_target.obs_vs_fc_shift_lane`、`bayes_basket_target.seb_edge_stop_lane`、`bayes_basket_target.strategy_lanes`）：
  1. 逐笔调用 `small_stake_taker_take` / `dual_bucket_equal_payout_take` / `resolve_kelly_leg_sizing`（强制执行 `80%` 卖盘深度安全垫、`5` 股与 `$1.00` 最小名义额、`walk_ticks` 跨档吃单与单腿/双腿名义上限）；
  2. 同一时间帧内多车道先后命中同一桶时，必须通过 `_consume_book_rows` 真实扣减已消耗 L2 档位深度；
  3. `SELL_STOP` 止损必须调用生产 `evaluate_stop_loss_mid`，并受真实 L2 买一深度 `bid_depth_sh` 与 `stop_walk_ticks` 滑点约束；
  4. 结算赢单必须扣除 `certain_win_recycle` `0.999` 回收摩擦（`0.001 USDC / 股`）；
  5. **零外层重复扣罚与完整入参透传**：`materialize_book_rows` 必须携带 `"ask_drop_60m"`，`attach_joint_auxiliary_fields` 必须透传 `tau / rmax_c / cooling_from_peak_c / p0_mu_c`；所有消融参数（`disagree_penalty_k`、`open_peak_edge_floor`、`steady_min_kelly_f`、`falling_knife_low_px_k`、`spread_penalty_k`、`min_entry_tau`、`max_spread`）须经 `cfg` 原生传入 `select_seb_bsm_p1_action` **只算一次**，严禁外层事后截断阻断原生 `TAKER_1B -> TAKER_2B` 回落。
- **12 月实盘反事实（`DecLive`）铁律**：必须直接读取成交当刻持久化在 `seb_edge_stop_lane_evaluation.features_json["req_edge"]` 的精确门槛，严禁拿裸 `{0.085, 0.115, 0.135}` 手工近似。

### 铁律 4：消融前必须先过「现役基线实盘病灶复现门」
- 在评估任何新策略或新阈值之前，必须先用回放裁判无修改运行现役生产配置（`00_LIVE_HEAD_BASE`），并与近期实盘 SSOT 账本逐项核对：
  - 日均笔数、总体胜率、成交均价（尤其 `<40¢` 低价桶占比）、平均 `P_exec - 实测胜率` 虚高差、主要亏损时段/盘前跌价切片是否同向吻合；
  - 若离线基线跑出远高于实盘的虚假暴利或未能复现实盘核心亏损结构，**立即判定回放裁判仍漏失真摩擦，先修裁判，严禁在失真裁判上做参数优化**。

### 铁律 5：跨季盲测、五簇无短板、邻域平坦高原与防萎缩订单留存护栏
- **严禁砍单换表面胜率**：订单留存率（参考 `≥90%`）作防叠补丁萎缩护栏、非唯一核心指标，策略评判须综合 `PnL`、`ROI`、`Sharpe`、`MaxDD` 并逐笔拆解**「规避历史亏单 + 误杀历史赢单 + 新解锁赢单/亏单」**四本账。
- **跨季与五大地形簇（`C1..C5`）同披露**：必须同时报告秋季严格 OOS、冬季严格 OOS、全样本、在役站与全部 49 站，以及 `C1_COAST`、`C2_BASIN`、`C3_HIGHLAND`、`C4_HIGHLAT`、`C5_DRYLINE_MONSOON` 五簇净利与回撤，严禁拿单季或大盘均值掩盖局部退化。
- **低维连续物理坐标与平坦高原检验**：严禁硬编码民用钟点（`10h/11h/12h/15h`）、单站代码特判或细碎价格补丁；所有候选参数必须做邻域扰动检验（确认处于宽平坦盈利高原而非孤立过拟合尖峰）并报告日级 Bootstrap `P(Δ>0)`。

---

## 三、五项客观残余偏差必披露与预期折现准则（报告必填项）

即使严格遵守上述五项铁律，离散离线回放与 `35s` 连续实盘之间仍存在以下 **5 项客观物理与统计残余边界**。每次向熊先生呈交回测报告时，**必须逐条显式评估并折现预期，严禁报喜不报忧**：

1. **【时间粒度与逆向选择损耗（Adverse Selection）】3 帧/小时 vs 实盘 `~100` 次/小时（每 `35s`）**
   - 实盘每 `35s` 连续轮询盘口，一旦做市商在两抽样点之间（如 `:08` 或 `:17`）瞬时砸盘产生短命虚高 `edge`，实盘会第一时间接单，而每 20 分钟抽样 1 次的 `:03/:25/:45` 离线面板会漏掉部分瞬时飞刀；这使离线回放天然比连续实盘偏乐观。
   - 同时，实盘 `lane_common.record_and_compute_live_ws_ask_drops` 按 30 秒粒度采集 60m 前高，抓到的历史最高卖一价 `>=` 离线 3 点采样值，实盘飞刀惩罚触发比离线略微更灵敏。
2. **【季节样本权重失衡与换季断档】**
   - 必须披露各季节在总笔数中的真实占比（如 `45d OOS` 中秋季 34d 占 `~85%` 笔数、冬季 11d 仅占 `~15%` 笔数，且存在换季未采样空窗）。
   - 对近期实盘 SSOT 已发生订单做的离线重筛（如 `DecLive`）只能精确证明“拦住了哪些旧亏单、保住了哪些旧赢单”，**不能替代未覆盖日期的全量盘口新增单模拟**，二者必须在报告中严格区分表头。
3. **【执行超参二次接触历史集的统计均值回归（Selection Shrinkage）】**
   - 即使底层 `P0/P1` 概率模型在评估窗内严格 OOS，只要执行层阈值是在参考了该历史窗消融表现后选定的，进入未来未知样本后必然发生统计均值回归。
   - **硬性折现准则**：向熊先生汇报实盘预期净 ROI 时，必须按离线回测字面 ROI 的 **5~7 折**给出审慎区间，绝不允许将离线最优档 ROI 原样承诺为实盘收益。
4. **【整点基础帧 vs 实盘亚小时实时情报流差异】**
   - 离线基础面板按每站每整数小时预计算模型帧，而实盘额外运行 `:30` 半点报/`:31–:59` 晚发 SPECI、美国 ASOS 站 IEM 1m / MADIS 5m 软越界停买（`madis_soft_bucket_exceeded`）、例行报在途退避（`due_metar_report_in_transit`）及白天 `FULL_SAT_MOS` 丢星停牌保护；此外须核对离线面板存储时窗（如 `08..21h`）与生产兜底外框（如 `07..20h`）在南半球长昼站的早盘边界差异。
5. **【FOK 瞬时撮合假设 vs 实盘抢单与双腿滑腿敞口】**
   - 离线默认满足 `80%` L2 深度余量即 `100%` 按限价成交；实盘快市存在 FOK 被抢空 `KILLED`，以及双桶策略（`OBS_B` / `SEB_2B`）第 1 腿（薄深度腿）成交后第 2 腿瞬间跳价失败导致单腿裸露的残余摩擦。

---

## 四、上线后纯前向盲测（True Walk-Forward）与闭日裁判对账闭环

1. **参数冻结盲测期**：任何获批上线的策略版本，在积累满 **`100 ~ 120` 笔纯未来实盘订单**前严禁微调参数或叠打局部补丁，用零污染未来样本检验净 ROI 是否落在折现后的目标正期望带内。
2. **闭日同口径回放对账**：每积累 5~7 个完整闭日，将热层新增官方 WS L2 快照并入回放裁判跑同日回放，逐笔比对「实盘真实成交 vs 离线裁判模拟成交」的重合率、成交均价差与逆向选择损耗；若 `35s` 连续轮询与 3 点抽样偏差扩大，立即将回放裁判升级为每 5 分钟（12 帧/小时）高密 L2 面板。

---

## 五、防漂移执行硬门禁（每次回测前必跑，零例外）

1. **回测前必过双裁判回归单测**：每次执行回测/消融或修改回放脚本前，必须先跑通：
   ```bash
   /Users/xiong/weather_hot/.venv/bin/python -m pytest -q tests/test_l2_replay_judge_parity.py tests/test_clob_replay_disagree_k_parity.py
   ```
   任一断言失败即立即停跑排障，严禁带病出表。
2. **禁止自写临时回测分叉**：新消融只准调用 `scripts/replay_live_regime_clob.py` 与 `scripts/optimize_joint_portfolio_l2.py` 的公共 API，严禁复制改写撮合/时钟/门控循环；对比 `HEAD` 与工作区时必须在内存中显式隔离模块与完整配置字典，严禁混读磁盘 `strategy_lanes_v1.json` 制造假基线。
3. **每份回测报告必填「可复现指纹头」**：须显式列明 ① `git rev-parse --short HEAD` 与目标文件脏状态；② 时钟口径（`match_hours` + `max_evidence_lag_hours`）与有效帧数；③ 面板来源与版本（`zero_leakage_panel_v2` / 现役 `mos_bayes_production_v1.json` 对应版本）；④ 关键配置全量快照（`brake_mode`、`disagree_penalty_k`、`open_peak_edge_floor`、`steady_min_kelly_f`、`falling_knife_low_px_k`、`spread_penalty_k`、`min_entry_tau`、`max_spread`、`dedup_mode`）；⑤ 评估维度（`SEB_ONLY` vs `JOINT_4LANE`、`Active-45` vs `All-49`、剔除封禁站清单）。
