---
status: production
authority: charter_240_281_zero_fallback
owner: weather-system
updated_at: 2026-12-18
posterior_version: calibrated_native_cross_ensemble_p0_v40
ngr_rule_version: p0_ngr_v14
scope: Full-chain 4-layer P0 probability calibration architecture (Single-Model -> Deterministic Features -> Cross-Paradigm Fusion -> Skewed-t + Copula Distributional Layer) and zero-fallback decoupled serving/fitting specification
---

# P0 全链四层校准升级与零回退架构技术规范（`p0_ngr_v14` / `v40`）

> **生产铁律摘要**
> 1. **零回退解耦（Fail-Closed）**：旧 P0 后处理链（共识桥、直方图辐射平移、邻站倾斜、`center_width` / `station_width` 表、`f_far_tail` / `mode_shoulder` / `peak_ceiling`、`fallback_probabilities`）已彻底删除。`p0_ngr.serve` 为生产 P0 唯一概率出口；拟合缺失、宪章 240 前推未过门或缺关键气象输入时一律抛 `ContractError("FAIL_CLOSED_NO_P0:p0_ngr_<reason>")` 停牌，**严禁静默退化至任何旧链**。
> 2. **唯一计算路径**：训练打分、前推门控（`fit_p0_ngr.py`）与实时编译服务（`p0_ngr.serve`）调用同一个向量化函数 `p0_ngr.predict_batch`，训练—服务算术逐位一致（误差 `< 1e-12`）。
> 3. **热冷解耦与零 WAL 驻留**：每日 `03:36Z` 托管只读重拟（`fit_p0_ngr`）对热库 SSOT 只开 `< 1s` 只读快照即关，依托按真值校验的闭日增量缓存（`p0_ngr_records_cache_v1.json` 与 `p0_ngr_det_history_cache_v1.json`）及区域点预报 SSD 侧车库运行，日常重拟 **0 机械盘 IOPS、零 SSOT WAL 阻塞**。

---

## 一、全链四层拓扑与上下游交接

```mermaid
flowchart TD
    subgraph L1["① 单模型校准层 (Single-Model Calibration)"]
        E1["6套官方原生全球集合 (IFS/AIFS/GEFS/AIGEFS/ICON/GEM)<br/>60d滚动: 5d矩去偏 + 15d整数桶LogLoss核宽度 + 3d前向OOS + 同网格准入 + SLP"]
        E2["家族矩对齐: 同站日成对 ens_band_offset 去漂移<br/>+ 全提前量(含lt12)站点x家族收缩技能乘子 ens_skill_mult (1/RMSE^2.0, N0=20, 地板0.40°C)"]
        D1["11家纯原生确定性 (7全球 + <=36h 4区域高分)<br/>发布方陆地格点 L1高程递减率订正 + 因果优选 13km GFS_SFLUX (32站)"]
        D2["确定性单源对齐: 同站日成对 det_band_offset<br/>+ 全49站 120d长窗 + 6.5d短窗因果双窗去偏 (训练批单向LOO) + 收缩MAE"]
        E1 --> E2
        D1 --> D2
    end

    subgraph L2["② 确定性特征与辐射强迫层 (Deterministic & Physics Features)"]
        F1["起报账龄新鲜度衰减 exp(-min(max(age-3,0),30)/36)<br/>+ <=24h 区域高分邻近线性提权 (+35%) -> 合成 (F, Z, S_det)"]
        F2["180d滚动晴空指数 Kt 标准分 r (<06h凌晨峰值 0.5x 阻尼)<br/>+ 2年纯原生残差 EB 站点辐射先验 + 盆地因果双侧物理门 (ZUUU/ZUCK/ZBAA)"]
    end

    subgraph L3["③ 融合层 (Cross-Paradigm Fusion)"]
        M1["集合家族池化: pi_f ~ w_st * g_st * exp(beta_f) -> (mu_E, S_E^2)"]
        M2["精度感知自适应融合权重: w_F = clip(w0 + w1*L + w_prec*log(S_E/S_det))"]
        M3["全方差定律三元合成: S_tot^2 = S_E^2 + c_gap * w_F*(1-w_F)*(F - mu_E)^2"]
        M1 --> M2 --> M3
    end

    subgraph L4["④ 分布与重校准层 (Distributional & 100x Calibration)"]
        P1["C/F 单位显式中心与尺度修正 (a_f, c_f)<br/>+ 46站因果 EB 残差波动率乘子 station_sd_mult + 物理尺度下限 sd_floor"]
        P2["Fernandez-Steel 偏斜重尾 Student-t (df, 条件偏度 gamma)"]
        P3["分轨 (C站/F站) 4参数严格单调 Gaussian-Copula 单位区间 CDF 重校准<br/>+ 宪章 224 零概率地板 (1e-3) 归一 -> 最终服务桶概率 P(T=k)"]
        P1 --> P2 --> P3
    end

    E2 --> M1
    D2 --> F1
    F1 --> M2
    F2 --> P1
    M3 --> P1
    P3 -->|"calibrated_native_cross_ensemble_p0_v40<br/>(缺证据直接 FAIL_CLOSED_NO_P0 停牌)"| DOWN["下游: 日内 P1 (p0_seb_bayes 先验根) & 交易兑现层 b"]
```

---

## 二、四层校准方法逐层数学与算法细则

### 第 ① 层：单模型校准层（Single-Model Calibration）

#### 1.1 全球原生集合单系统校准与家族矩对齐
* **活跃注册表（6 套原生全球集合）**：`ECMWF_IFS_ENS_OPEN_PF50`（`ECMWF`）、`ECMWF_AIFS_ENS_GLOBAL`（`ECMWF_AIFS`）、`NOAA_GEFS_05`（`NOAA_GEFS`）、`NOAA_AIGEFS_OPS_025`（`NOAA_AIGEFS`）、`DWD_ICON_GLOBAL_EPS`（`DWD_ICON_EPS`）、`ECCC_GEM_GLOBAL_ENS`（`ECCC_GEM`）。所有确定性、区域高分与 Open-Meteo 转发源均隔离在注册表之外。
* **60 天滚动单系统证书链**（[native_ensemble_oos.py](file:///Volumes/weather_data/weather/bayes_basket_target/native_ensemble_oos.py)）：
  * **中心去偏**：5 天半衰期指数加权矩估计（支持常数偏置与三分位水平依赖偏置 `level_terciles_v1`）；
  * **核宽度与气候混合**：15 天整数桶 LogLoss 拟合 `spread_factor ∈ [0.25, 5.0]`（`dress_v1` 核带宽规则）与气候样本混合系数 `reliability_weight`，结合宪章 273 按提前量段 SLP 预收窄（`<24h: 0.6`, `24–48h: 0.8`, `>=48h: 1.0`）；
  * **同采样网格准入与 OOS 门控**：绑定 3 天严格前向累积 OOS holdout 与 10 天稳定合格池门控；跟采侧 [follow_run.py](file:///Volumes/weather_data/weather/bayes_basket_target/follow_run.py#L635-L670) `_same_grid_weights_exist` 与编译侧 [native_ensemble_p0.py](file:///Volumes/weather_data/weather/bayes_basket_target/native_ensemble_p0.py#L341) `_off_grid_systems` 双向禁止跨 `3h / 6h` 时间采样网格借用校准件或融合权重。
* **家族矩提取与二次对齐**（[p0_ngr.py](file:///Volumes/weather_data/weather/bayes_basket_target/p0_ngr.py#L218-L263)、[p0_ngr.py](file:///Volumes/weather_data/weather/bayes_basket_target/p0_ngr.py#L564-L606)）：
  * 将同家族在座系统的校准桶向量等权平均，按桶内均匀分布提取家族一阶矩 $m_f$ 与二阶标准差 $s_f$（开区间边桶按中位桶宽截断）；
  * **成对提前量段去漂移 `ens_band_offset`**：在训练集同一 `(station, event_date)` 成对提取 `<12h`（`lt12`）与 `near (12–36h)` / `far (>36h)` 的家族均值差 $\Delta_{f,b} = m_{f,\text{lt12}}(s,d) - m_{f,b}(s,d)$（结算真值精确抵消），取 25 天半衰加权中位数并按有效样本量 $N_0 = 25$ 收缩：
    $$m_f' = m_f + \text{ens\_band\_offset}[f][\text{band}]$$
  * **全提前量段站点×家族技能乘子 `ens_skill_mult`（`v14` / `D3a_ENS_RMSE_P20` 0 增参升级，全提前量含 `lt12` 均参与拟合与服务）**：在扣除 `ens_band_offset` 后的全三段历史残差上，对各站逐日残差平方均值施加 25 天半衰加权求得站点 $\text{RMSE}_{\text{raw},s,f} = \sqrt{\max(\text{MSE}_{s,f}, 0.01)}$，以 $N_0 = 20.0$ 向全队家族 $\text{RMSE}_{\text{fleet},f}$ 收缩并设物理下限 `0.40°C`（`ENS_SKILL_FLOOR_C = 0.40`），得到平方反比技能锐化乘子：
    $$g_{\text{st},f} = \left(\frac{\text{RMSE}_{\text{fleet},f}}{\text{RMSE}_{\text{shrunk},s,f}}\right)^{2.0}$$
    与宪章 242 站点先验权重 $w_{\text{st},f}$ 相乘，并在 `far / near / lt12` 全三段一致生效，既消除 `12h` 切换边界跳变又二次惩罚大偏差离群集合。

#### 1.2 11 家纯原生确定性单模型去偏与长短双窗校准
* **纯原生确定性名单**：
  * **7 家全球原生**（全时段）：`AIFS`（单成员）、`IFS_HRES`、`GFS`（优选站点切 `GFS_SFLUX`）、`AIGFS`、`GDPS`、`ICON_GLOBAL`、`UKMO_GLOBAL`；
  * **4 家区域高分原生**（仅距结算 `<= 36.0h` 准入）：`HRRR`、`NBM`、`ICON_EU`、`MSM`。
* **L1 原生陆地格点地形海拔订正与 `GFS_SFLUX` 因果优选**：
  * 全部产品经 `listing_forecast_f_terrain_v1.json` 执行发布方最近陆地格点至气象站高程递减率订正；
  * 对每站因果比较 13km 通量网格 `GFS_SFLUX` 与 `0.25° GFS` 的收缩 MAE，当 `MAE(GFS_SFLUX) + 0.015°C < MAE(GFS)`（或专属配置指定）时自动切换至 `GFS_SFLUX`（线上准入 32 站）。
* **成对提前量段去漂移 `det_band_offset`**：同站同日成对计算 `<12h` 减 `near / far` 的确定性预报差（25d 半衰加权中位数，$N_0 = 20$ 收缩），先将各段预报拉平至 `<12h` 基准面。
* **全 49 站 `120d + 6.5d` 长短双窗因果去偏与防泄漏 LOO（`v11` 核心升级）**（[fit_p0_ngr.py](file:///Volumes/weather_data/weather/scripts/fit_p0_ngr.py#L980-L1103)）：
  * **跨提前量对齐序列构造**：合并过去 120 天已闭日 `D-1 12Z` 确定性 L1 残差（先行扣除 `bo_near`：`err_aligned = (y - F_L1) - bo_near`）与 `<12h` 残差，确保 120 天长序列无提前量冷偏混入；
  * **长窗地形/下垫面慢变偏置**：按站点专属半衰期（`hl ∈ [20, 60]d`，缺省 `40d`）求加权中位数 $b_{\text{long}}$，以 $k_l = n_{\text{eff},l} / (n_{\text{eff},l} + 8.0)$ 向全队基准 $b_{\text{fleet}}$ 收缩得 $b_{\text{long,shrunk}} = b_{\text{fleet}} + k_l(b_{\text{long}} - b_{\text{fleet}})$；
  * **短窗环流体制快变偏置**：在长窗残差 $e_d - b_{\text{long,shrunk}}$ 上施加 **6.5 天半衰期**指数权重求中位数，在 $n_{\text{eff},s} \ge 2.0$ 时以 $k_s = n_{\text{eff},s} / (n_{\text{eff},s} + 14.0)$ 强收缩提取近期天气体制偏移 $d_{\text{short}}$，服务总偏置 $b_{p,s} = b_{\text{long,shrunk}} + d_{\text{short}}$；
  * **训练批单向因果 LOO**：构建训练批特征时，严格通过向量化 `_wmed_loo_for_series` 剔除目标日自身，且训练批不使用双向短窗核，彻底阻断相邻训练日（$t+1 \to t$）平滑泄漏；
  * **站点收缩 MAE**：按 $N_0 = 5.0$ 向全队 MAE 收缩，并施加物理下限 `STATION_MAE_FLOOR_C = 0.26°C`。

---

### 第 ② 层：确定性模型特征与物理强迫层（Deterministic & Physics Features）

1. **账龄衰减与近端区域高分提权加权合成**（[p0_ngr.py](file:///Volumes/weather_data/weather/bayes_basket_target/p0_ngr.py#L465-L525)）：
   * 对当日可用确定性产品（少于 `MIN_DET = 3` 家则直接 `FAIL_CLOSED_NO_P0:p0_ngr_TOO_FEW_DETERMINISTIC`），单源去偏值 $x_p = x_{p,\text{L1}} + b_{\text{band},p} + b_{p,s}$，合成权重为：
     $$w_p = \left(\frac{1}{\max(\text{MAE}_{p,s},\, 0.26)}\right)^{2.0} \cdot \underbrace{\exp\!\left(-\frac{\min(\max(\text{age}_p - 3.0,\, 0),\, 30.0)}{36.0}\right)}_{\text{起报账龄新鲜度衰减}} \cdot \underbrace{\left(1 + 0.35\,\mathbb{I}_{p \in \text{REG},\, h \le 24}\frac{24 - h}{24}\right)}_{\text{近端原生区域高分提权}}$$
   * 归一化权重 $\tilde{w}_p = w_p / \sum_j w_j$ 后输出三项特征：
     $$F = \sum_p \tilde{w}_p x_p, \quad \text{SD}_w = \sqrt{\sum_p \tilde{w}_p (x_p - F)^2}, \quad Z = \log(\text{SD}_w + 0.2), \quad S_{\text{det}} = \max(\text{SD}_w,\, 0.05)$$
2. **提前量整小时阶梯协变量**：
   $$L = \frac{\lfloor h \rfloor - 36.0}{24.0}$$
   同小时内 $L$ 恒定，避免每轮微小时间推进引发无新气象证据的包络重铸风暴。
3. **日间辐射强迫、凌晨峰值阻尼与盆地因果双侧物理门**：
   * 读取站点过去 180 天滚动晴空指数（$K_t$）标准分 $r$；若确定性小时曲线预测当日最高温出现在当地凌晨 `< 06:00`（平流主导夜温倒挂日），有效辐射强迫自动折半 $r_{\text{eff}} = 0.5 r$；
   * **全队 2 年纯原生辐射残差先验**：在 2 年纯原生确定性残差上因果拟合各站辐射斜率相对全队均值的经验贝叶斯偏离量 $\delta_{r,s}$（`native_rad_prior_history_v1.json`，`KDEN` 未满 30 天继承 `KBKF`）；
   * **盆地逆温破雾专属双侧门**：严格在 `< ref_day` 历史数据上满足 `N >= 400`、`R² >= 0.08`、`F_asym >= 28`、`bw >= 1.10`、`bc ∈ [-0.35, -0.05]` 的强暖侧非对称盆地站（当前因果准入 `ZUUU`、`ZUCK`、`ZBAA`），采用双侧辐射项 $c_{0,\text{ded}} + b_w \max(r_{\text{eff}}, 0) + b_c \min(r_{\text{eff}}, 0)$ 及 120d 无收缩单站去偏（锚点 `ZUUU` 另附因果残差尺度乘子 `sd_mult`；非锚点 `ZUCK / ZBAA` 采用季节余弦核加权、`bc >= 0` 保底与 `preserve_band_offset=True`）。

---

### 第 ③ 层：融合层（Cross-Paradigm Fusion Layer）

1. **集合先验矩池化**：
   $$\pi_f = \frac{\mathbb{I}_{f \in \text{seated}} \max(w_{\text{st},f} g_{\text{st},f},\, 10^{-4}) \exp(\text{clip}(\beta_f, -8, 8))}{\sum_{j \in \text{seated}} \max(w_{\text{st},j} g_{\text{st},j},\, 10^{-4}) \exp(\text{clip}(\beta_j, -8, 8))}$$
   $$\mu_E = \sum_f \pi_f m_f', \quad S_E^2 = \sum_f \pi_f s_f^2 + \sum_f \pi_f (m_f' - \mu_E)^2$$
2. **精度感知自适应融合权重（`v11` 升级）**：
   $$w_F = \text{clip}\!\left(w_0 + w_1 L + w_{\text{prec}} \cdot \text{clip}\!\left(\log\frac{S_E}{S_{\text{det}}},\, -1.5,\, 1.5\right),\; 0.02,\; 0.98\right)$$
   以集合均值 $\mu_E$ 为正交基底，仅对确定性残差新息 $(F - \mu_E)$ 按提前量 $L$ 与当日两阵营相对精度比动态赋权。
3. **全方差定律跨阵营分歧合成（`v11` 升级）**：
   $$S_{\text{tot}}^2 = S_E^2 + c_{\text{gap}}\,\tilde{w}_F(1 - \tilde{w}_F)(F - \mu_E)^2, \quad \tilde{w}_F = \text{clip}(w_F,\, 0.1,\, 0.9),\; c_{\text{gap}} = \theta_{20}^2 \ge 0$$
   将集合内部偶然不确定性 $S_E^2$、确定性内部结构不确定性 $Z$ 与**集合—确定性两阵营均值分歧 $(F - \mu_E)^2$** 正交合入尺度，根治锋面过境日两阵营各自内部一致但方向背离时的方差低估。

---

### 第 ④ 层：分布与重校准层（Distributional & 100× Calibration Layer）

1. **中心、C/F 单位显式解耦、46 站波动率乘子与物理尺度下限**：
   * 非专属站条件位置参数（`v12` 补齐 `mu_cld_lat ∈ [-1.5, 0.0]` 中高纬盘前云量压温项，严格读 `calibration_station_forecast_physics_version` 真前向 `cloudcover_mean`）：
     $$\mu = \mu_E + a + a_F \mathbb{I}_F + w_F (F - \mu_E) + r_w \max(r_{\text{eff}}, 0) + r_c \min(r_{\text{eff}}, 0) + \alpha_{\text{rad}} \delta_{r,s} r_{\text{eff}} + \mu_{\text{cld,lat}} \cdot (\text{cld}-0.5)\frac{|\text{lat}|}{45^\circ} m_{\text{rad}}$$
     （专属盆地站辐射部分替换为专属双侧辐射项，云量项置 0）；
   * 对数基础尺度与最终条件尺度（$\mathbb{I}_F = 1$ 对应 12 个美国 ASOS `2°F` 站；`v12` 新增 `sd_rad ∈ [-0.35, 0.0]` 修复阴云低辐射日方差低估与晴天锐度）：
     $$\log \text{sd}_0 = \text{clip}\!\big(c_0 + c_F \mathbb{I}_F + c_1 L + c_2 \log S_{\text{tot}} + c_3 Z + c_4 \max(-L, 0) + \text{sd}_{\text{rad}} r_{\text{eff}} \mathbb{I}_{\neg\text{ded}},\; -3.0,\; 2.5\big)$$
     $$\text{sd} = m_{\text{st}} \sqrt{\text{sd}_0^2 + \text{sd}_{\text{floor}}^2}$$
     其中 $m_{\text{st}} \in [0.80, 1.30]$ 为非盆地 46 站按 45 天半衰、$N_0 = 25$ 经验贝叶斯收缩拟合的因果残差波动率乘子（`station_sd_mult`），$\text{sd}_{\text{floor}} = |\text{clip}(\theta_{24}, -0.55, 0.55)|$。
2. **Fernandez–Steel 偏斜重尾 Student-t 分布（`v11` 升级）**（[p0_ngr.py](file:///Volumes/weather_data/weather/bayes_basket_target/p0_ngr.py#L609-L645)）：
   * 自由度 $\nu = 2.5 + \exp(\text{clip}(\log\text{df},\, -3.0,\, 4.5))$；
   * 流依赖非对称偏度（非专属盆地站生效）：
     $$\log\gamma = \text{clip}\!\left(\log\gamma_0 + k_{\text{asym}} \tanh\!\left(\frac{F - \mu_E}{\max(S_E,\, 0.5)}\right),\; -0.45,\; 0.45\right), \quad \gamma = e^{\log\gamma}$$
   * 标准化桶边界 $z = (t - \mu)/\text{sd}$ 的精确分段解析累积分布函数：
     $$F_{\text{Skew-}t}(z;\, \nu, \gamma) = \begin{cases} \dfrac{2}{1 + \gamma^2}\, T_\nu(z \gamma), & z < 0 \\[8pt] 1 - \dfrac{2\gamma^2}{1 + \gamma^2}\big(1 - T_\nu(z / \gamma)\big), & z \ge 0 \end{cases}$$
   * 全 27 维参数向量 $\boldsymbol{\theta}$（`THETA_NAMES`：25 维 `v11` ＋ 2 维 `v12` `mu_cld_lat / sd_rad` 单调边界）均具备解析梯度 `logscore_and_grad`（带异构 L2 正则 `THETA_REG_VEC`：核心 18 维 `1e-4`，新增 9 维 `1.5e-3 ~ 2.0e-3`），经中心有限差分单测全维校验误差 `< 5e-4`。
3. **分轨 4 参数严格单调 Gaussian-Copula 单位区间 CDF 重校准器（`v11` 升级）**（[p0_ngr.py](file:///Volumes/weather_data/weather/bayes_basket_target/p0_ngr.py#L774-L826)、[fit_p0_ngr.py](file:///Volumes/weather_data/weather/scripts/fit_p0_ngr.py#L1290-L1385)）：
   * 针对离散温度梯子边缘尾部与众数置信度残余高阶形变，在 `C` 站与 `F` 站两条轨道上分别对原始边界 CDF $u \in (0, 1)$ 施加光滑保序映射（累积满 `>= 14` 个已闭评估日且 `>= 450` 条样本后因果激活，40d 半衰按桶 LogScore ＋ 精细分箱可靠性惩罚联合拟合）：
     $$G(u;\, \boldsymbol{\psi}) = \Phi\!\left(\psi_0 + e^{\psi_1}\zeta + \psi_2 \frac{\zeta}{\sqrt{1 + 0.25\,\zeta^2}} + \psi_3 \mathbb{I}_{\text{lt12}}\zeta\right), \quad \zeta = \Phi^{-1}(u)$$
   * 严格满足 $G(0)=0,\, G(1)=1$ 且导数处处为正（严格单调保序），校准后各桶原始概率 $p_k = \max\!\big(0,\, G(u_{\text{hi},k}) - G(u_{\text{lo},k})\big)$，最后统一施加宪章 224 零概率地板（`FLOOR = 1e-3`）并归一化：
     $$P(T = k) = \frac{\max(p_k,\, 10^{-3})}{\sum_j \max(p_j,\, 10^{-3})}$$

---

## 三、严格因果前推校准增益与线上生产拟件成绩单

### 1. 去有限样本噪声地板后的真实校准误差压缩倍数
在 `2026-10-01 .. 2026-12-08` 严格逐日因果前推（68 天全窗 `n = 9,242` / 52 天成熟窗 `n = 7,373`）上，按 Ferro & Fricker (2012) / Bröcker (2012) 无偏可靠性估计与 Cramér–von Mises 布朗桥有限样本理论噪声地板（$\mathbb{E}[\text{CvM} \mid H_0] = \frac{1}{6n}$）剥离不可约二项采样方差后：

| 校准维度 | 退役旧链回退向量 | 纯一层单系统集合池 | `p0_ngr_v10` | **`p0_ngr_v11`（现行）** | **真实校准误差下降倍数** |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **无偏众数置信偏差² (`Mode Bias²`)** | `0.0010708` | `0.0024794` | `0.0000620` | **`0.0000000`** (`bias=-0.0006`) | **`> 10,000×`（系统偏差归零）** |
| **无偏众数校准误差 (`Unbiased Mode ECE²`)** | `0.0008480` | `0.0017980` | `0.0000810` | **`0.0000250`** | **`71.9×`（对纯池）/ `33.9×`（对旧链）** |
| **无偏全梯子可靠性 (`Unbiased Brier Rel`)** | `0.0013190` | `0.0024480` | `0.0000510` | **`0.0000202`** | **`121.3×`（对纯池）/ `65.3×`（对旧链）** |
| **F 站原始梯子可靠性 (`F-Station Raw Rel`)** | `0.0026320` | `0.0031100` | `0.0009410` | **`0.0003220`**（低于二项地板 `0.00086`） | **`8.2×`（直抵有限样本统计噪声下限）** |
| **无偏整体分布 PIT CvM (`CvM - 1/6n`)** | `0.0003056` | `0.0005531` | `0.0002872` | **`0.0000000 .. 0.0000093`** | **`30× ~ >1,000×`（抵达 $1/6n$ 理论极限）** |
| **80% 中心区间覆盖误差 (`Cov80 Error`)** | `+0.0398` | `+0.0485` | `-0.0191` | **`+0.0029`** | **`13.7×`（覆盖率 `80.29%`）** |

### 2. 线上生产拟合件（`2026-12-09` 60 天窗实盘回执）
线上产物 [p0_ngr_fit.json](file:///Volumes/weather_data/weather/data/runtime/bayes_basket_target_nwp/p0_ngr_fit.json)（60 天窗口 `n_records = 8,128`，52 个前推评估日 `n = 7,169`，基准 `pure_single_system_ensemble_pool`）：
* **宪章 240 判决**：**`verdict = "PASS"`**（**46 / 52 天更优**，胜率 `88.5%`）
* **全局严格前推指标（95% 按日块 Bootstrap CI）**：
  * `LogScore Δ = -0.07065` `[-0.08470, -0.05596]`（`far (>36h): -0.10374` / `near (12–36h): -0.04507` / `lt12 (<12h): -0.06374`）
  * `CRPS Δ = -0.04318` `[-0.05171, -0.03473]`
  * `Brier Δ = -0.02362` `[-0.02909, -0.01796]`
* **关键物理参数拟合值**：自由度 `df = 10.533`，基准确定性融合权重 `w0 = 0.7022`（提前量斜率 `w1 = +0.0494`，精度自适应系数 `w_prec = +0.0341`），辐射强迫 `r_warm = +0.1399 / r_cold = +0.0890 / alpha_rad = +0.5001`，Copula 分轨校准均已激活（`C` 站与 `F` 站各 4 维参数），13km `GFS_SFLUX` 准入 `32` 站，盆地专属准入 `['ZBAA', 'ZUCK', 'ZUUU']`。

---

## 四、每日增量重拟与零 WAL 驻留工程架构

为彻底根治 ① 热库孤儿行短路 `MIN(event_date)` 导致冷库漏挂、② 单连接 `ATTACH` 冷库跨 250-IOPS 机械盘扫描钉死热库 WAL 触发 `install_wal_yield` 中断、③ 机械盘无缓存扫描耗时超 50 分钟三大工程隐患，[fit_p0_ngr.py](file:///Volumes/weather_data/weather/scripts/fit_p0_ngr.py#L99-L265) 采用**三阶段隔离只读架构**：

1. **阶段一（热库 SSD 秒级快照，`< 1s` 即关）**：仅以 `?mode=ro` + `PRAGMA query_only=ON` 打开热库 `bayes_basket_target_ssot.db`，读取站点名册、区间结算真值、每日 P0 有效提交行数（`GROUP BY event_date HAVING COUNT(*) >= 150`）及缓存未命中的热库包络首笔，**立即关闭热库连接**（全程持有热库 WAL 快照不足 1 秒）。
2. **阶段二（闭日真值校验增量缓存 + 按需独立冷库两阶段 `rowid` 扫描）**：
   * `data/runtime/bayes_basket_target_nwp/p0_ngr_records_cache_v1.json`（保留最近 120 天）缓存已闭站日的三段记录并存储对应结算真值 `y_c`；每轮与最新正式真值比对，若发生宪章 225 结算真值修订（`|cached_y_c - truth| >= 1e-4`）自动失效重采；
   * 日常每日 `03:36Z` 重拟时，昨日新闭日仍在热库 3 天保留窗内，**未缓存冷库日为 `0` 天（机械盘冷库 0 IOPS）**；仅当冷缓存重建或历史远日真值修订时，才以独立只读连接打开冷库按 `event_date` 先扫轻量表头定位每站三段最早 `rowid`、再按 `rowid` 顺序一次性提取 JSON 载荷。
3. **阶段三（区域/确定性 SSD 侧车库独立只读提取）**：独立只读打开 `~/weather_hot/regional_point_runs.sqlite`，结合 `p0_ngr_det_history_cache_v1.json` 增量补齐最新闭日确定性特征。

---

## 五、核心代码与运行产物索引

| 模块职责 | 路径与落点 |
| :--- | :--- |
| **P0 分布回归核心算子与零回退服务入口** | [bayes_basket_target/p0_ngr.py](file:///Users/xiong/weather_ssd/bayes_basket_target/p0_ngr.py)（`RULE_VERSION = "p0_ngr_v14"`, `THETA_NAMES` 29 维, `ENS_SKILL_POWER = 2.0`, `ENS_SKILL_SHRINK_N0 = 20.0`, `ENS_SKILL_FLOOR_C = 0.40`, `predict_batch`, `logscore_and_grad`, `apply_copula_cdf`, `serve`） |
| **原生集合 P0 编译器（`v40` 解耦旧链）** | [bayes_basket_target/native_ensemble_p0.py](file:///Users/xiong/weather_ssd/bayes_basket_target/native_ensemble_p0.py)（`POSTERIOR_VERSION = "calibrated_native_cross_ensemble_p0_v40"`, `compile_native_ensemble_p0`） |
| **全球集合单系统 60d 滚动校准与 OOS 门** | [bayes_basket_target/native_ensemble_oos.py](file:///Volumes/weather_data/weather/bayes_basket_target/native_ensemble_oos.py) |
| **每日只读前推拟合器（三阶段热冷隔离）** | [scripts/fit_p0_ngr.py](file:///Volumes/weather_data/weather/scripts/fit_p0_ngr.py) & 托管脚本 [scripts/fit_p0_ngr_sweep.sh](file:///Volumes/weather_data/weather/scripts/fit_p0_ngr_sweep.sh) |
| **服务算术生效时刻与现行版本记分作用域** | [bayes_basket_target/serving_arithmetic.py](file:///Volumes/weather_data/weather/bayes_basket_target/serving_arithmetic.py) & [bayes_basket_target/current_model_scope.py](file:///Volumes/weather_data/weather/bayes_basket_target/current_model_scope.py) |
| **线上在服拟合产物与增量缓存** | [data/runtime/bayes_basket_target_nwp/p0_ngr_fit.json](file:///Volumes/weather_data/weather/data/runtime/bayes_basket_target_nwp/p0_ngr_fit.json)、`p0_ngr_records_cache_v1.json`、`p0_ngr_det_history_cache_v1.json` |
| **P0 全链契约与解析梯度测试矩阵** | [tests/test_charter_281_p0_ngr.py](file:///Volumes/weather_data/weather/tests/test_charter_281_p0_ngr.py)、[tests/test_p0_member_distributions_recorded.py](file:///Volumes/weather_data/weather/tests/test_p0_member_distributions_recorded.py)、[tests/test_charter_224_p0_zero_floor.py](file:///Volumes/weather_data/weather/tests/test_charter_224_p0_zero_floor.py)、[tests/test_serving_arithmetic_version_start.py](file:///Volumes/weather_data/weather/tests/test_serving_arithmetic_version_start.py) |
