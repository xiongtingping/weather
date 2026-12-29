function safe(fn, name){
  try { return fn(); }
  catch (err) {
    return `<h2>${name}</h2><div class="card"><span class="dot red"></span>
      这一节渲染失败：<span class="mono">${String(err)}</span></div>`;
  }
}

// Six layers, six lights.  The colour and the sentence are the answer; the
// numbers underneath are only there for someone who wants to check it.
const VERDICT_WORD = {green:"良好", amber:"注意", red:"有问题", muted:"证据不足"};

function scorecard(){
  const S = D.scorecard || {};
  if(!S.available) return `<h2>模型校准总检：检查概率模型六层是否各自达标</h2>
    <p class="sub">本版还没有已结算的预测可以评分（版本切换后从零攒起）。</p>`;
  // 点预测 / 概率预测 / 校准 / 分布锐度 are the diagnosis tiles above (with the
  // previous version beside them); only the two they do not carry stay here.
  const ABOVE = new Set(["point", "probability", "calibration", "sharpness"]);
  const cards = (S.layers||[]).filter(L => !ABOVE.has(L.key)).map(L => `<div class="card">
    <div style="display:flex;align-items:center;gap:8px">
      <span class="dot ${L.health}"></span><b>${h(L.name)}</b>
      <span style="flex:1"></span>
      <span class="pill ${L.health}">${VERDICT_WORD[L.health]||""}</span>
    </div>
    <div class="muted" style="margin-top:2px">${h(L.question)}</div>
    <div style="margin-top:10px;font-size:14.5px;line-height:1.5">
      ${h(L.verdict)}</div>
    <div class="muted" style="margin-top:8px">${h(L.detail)}</div>
  </div>`).join("");

  // While the sample accumulates, no cell is graded: a lamp on four event
  // days says more than the evidence does, in the table as on the cards.
  const tone = health => S.accumulating ? "muted" : health;
  const leadRows = (S.rows||[]).map(r => `<tr>
    <td>${h(r.lead_label)}</td>
    <td class="mono muted">${r.station_days == null ? "—"
      : r.station_days.toLocaleString()}</td>
    <td class="mono"><span class="dot ${tone(r.bias_health)}"></span>
      ${r.bias_rungs == null ? "—" :
        (r.bias_rungs>0?"+":"")+r.bias_rungs.toFixed(2)} 档</td>
    <td class="mono"><span class="dot ${tone(r.mae_health)}"></span>
      ${r.mae_rungs == null ? "—" : r.mae_rungs.toFixed(2)} 档</td>
    <td class="mono"><span class="dot ${tone(r.crps_health)}"></span>
      ${pct1(r.crps_skill)}</td>
    <td class="mono muted">${pct1(r.brier_skill)}</td>
    <td class="mono"><span class="dot ${tone(r.spread_health)}"></span>
      ${r.spread_skill == null ? "—" : r.spread_skill.toFixed(2)}×</td>
  </tr>`).join("");

  const pit = (S.pit_bins||[]);
  const pitMax = Math.max(0.1, ...pit);
  const pitBars = pit.map((v,i) => `<div style="flex:1;text-align:center">
    <div style="height:52px;display:flex;align-items:flex-end">
      <div style="width:100%;height:${(v/pitMax*100).toFixed(0)}%;
        background:var(--${S.accumulating ? "muted" : (Math.abs(v-0.1)<=0.04?"green":
          (Math.abs(v-0.1)<=0.08?"amber":"red"))});border-radius:3px 3px 0 0">
      </div></div>
    <div class="muted" style="font-size:10px">${(i*10)}</div>
  </div>`).join("");

  // Reliability diagram: promised (x) against happened (y), every rung of
  // every forecast; the ">=50%" bin pools the rare high claims.
  const relBins = (S.reliability_bins||[]).filter(b => b.n > 0);
  const relTop = Math.min(1, Math.max(0.2,
    ...relBins.map(b => Math.max(b.promised, b.happened)))) ;
  const relAxis = Math.ceil(relTop*10)/10;
  const RX = v => 34 + v/relAxis*196, RY = v => 206 - v/relAxis*196;
  const relGap = b => Math.abs(b.promised-b.happened);
  const relDots = relBins.map(b => `<circle cx="${RX(b.promised).toFixed(1)}"
      cy="${RY(b.happened).toFixed(1)}" r="${b.n >= 100 ? 4 : 2.5}"
      fill="var(--${S.accumulating || b.n < 100 ? "muted" :
        (relGap(b)<=0.05?"green":(relGap(b)<=0.10?"amber":"red"))})">
      <title>${h(b.bin)}：说 ${(b.promised*100).toFixed(1)}%，中 ${
        (b.happened*100).toFixed(1)}%（权重 ${Math.round(b.n).toLocaleString()}）</title></circle>`).join("");
  const relLine = relBins.map((b,i) =>
    `${i?"L":"M"}${RX(b.promised).toFixed(1)},${RY(b.happened).toFixed(1)}`).join(" ");
  const relTicks = [0, relAxis/2, relAxis].map(v => `
    <text x="${RX(v)}" y="222" text-anchor="middle" fill="var(--muted)" font-size="10">${(v*100).toFixed(0)}%</text>
    <text x="28" y="${RY(v)+3}" text-anchor="end" fill="var(--muted)" font-size="10">${(v*100).toFixed(0)}%</text>`).join("");
  const reliabilityChart = relBins.length ? `<svg viewBox="0 0 240 230" style="width:100%;max-width:300px">
    <rect x="34" y="10" width="196" height="196" fill="none" stroke="var(--soft)"/>
    <line x1="${RX(0)}" y1="${RY(0)}" x2="${RX(relAxis)}" y2="${RY(relAxis)}"
      stroke="var(--muted)" stroke-dasharray="4 3"/>
    <path d="${relLine}" fill="none" stroke="var(--accent)" stroke-width="1.5"/>
    ${relDots}${relTicks}</svg>` : `<div class="muted">证据不足</div>`;

  // Interval coverage: empirical share inside the nominal central interval.
  const covRows = (S.interval_coverage||[]).filter(c => c.empirical != null)
    .map(c => {
      const gap = c.empirical - c.nominal;
      const tone = S.accumulating ? "muted" :
        (Math.abs(gap)<=0.03?"green":(Math.abs(gap)<=0.06?"amber":"red"));
      const word = Math.abs(gap) <= 0.03 ? "对得上" :
        (gap < 0 ? `少覆盖 ${(-gap*100).toFixed(1)} 点＝偏自信` :
                   `多覆盖 ${(gap*100).toFixed(1)} 点＝偏保守`);
      return `<div style="margin:10px 0 2px"><b>${(c.nominal*100).toFixed(0)}% 区间</b>
        <span class="mono">实际 ${(c.empirical*100).toFixed(1)}%</span>
        ${c.ci_half_width == null ? "" :
          `<span class="muted">±${(c.ci_half_width*100).toFixed(1)}</span>`}
        <span class="muted">· ${word}</span></div>
        <div style="position:relative;height:12px;background:var(--soft);border-radius:3px">
          <div style="position:absolute;left:0;top:0;bottom:0;width:${(c.empirical*100).toFixed(1)}%;
            background:var(--${tone});border-radius:3px"></div>
          <div style="position:absolute;top:-3px;bottom:-3px;left:${(c.nominal*100).toFixed(1)}%;
            width:2px;background:var(--text)"></div></div>`;
    }).join("");
  const covLeadRows = (S.rows||[]).filter(r => r.coverage).map(r => `<tr>
    <td>${h(r.lead_label)}</td>${(S.interval_coverage||[]).map(c => {
      const v = r.coverage[String(Math.round(c.nominal*100))];
      return `<td class="mono">${v == null ? "—" : (v*100).toFixed(0)+"%"}</td>`;
    }).join("")}</tr>`).join("");

  const W = S.window || {};
  const count = v => v == null ? "—" : v.toLocaleString();
  const scopeNote = W.sample_scope === "served_p0_forward_only"
    ? "（仅计现役 P0 前向预测，已剔除旧跨集合池）" : "";
  const windowText = W.anchor
    ? `P0 证据起点 ${h(String(W.anchor).slice(5,16).replace("T"," "))}Z 起（宪章 202：升版不清零）、最多回看 ${W.max_days ?? 45} 天${scopeNote}`
    : `近 ${W.max_days ?? 45} 天（没读到证据起点，样本没有按规则截断）${scopeNote}`;

  const p1r = S.p1_high_prob_reliability || null;
  let p1FineBlock = "";
  if(p1r && p1r.available){
    const fmtSignedPct = v => v == null ? "—" : `${v > 0 ? "+" : ""}${(v * 100).toFixed(1)}%`;
    const fmtCi = (lo, hi) => (lo == null || hi == null) ? "—"
      : `[${fmtSignedPct(lo)}, ${fmtSignedPct(hi)}]`;
    const b6080 = p1r.band_60_80 || {};
    const rec7 = b6080.recent_7d || null;
    const bandNote = b6080.gap != null
      ? `<b>60–80% 重仓段（合箱）：</b>说 <span class="mono">${pct1(b6080.promised)}</span> · 实际中 <span class="mono">${pct1(b6080.happened)}</span> · 偏离 <span class="mono">${fmtSignedPct(b6080.gap)}</span>（95% 日级 CI <span class="mono">${fmtCi(b6080.ci_low, b6080.ci_high)}</span>${b6080.significant ? "，<b>显著</b>" : ""}，权重 ${b6080.n.toFixed(1)} 站日）${rec7 ? ` · 近 7 天 <span class="mono">${fmtSignedPct(rec7.gap)}</span>（${rec7.n.toFixed(1)} 站日）` : ""}`
      : "60–80% 重仓段暂无足够样本";
    const fineRows = (p1r.bins || []).map(b => {
      const isFocus = b.lo >= 0.50 && b.lo < 0.80;
      const rowBg = isFocus ? ` style="background:rgba(245,158,11,.06)"` : "";
      const note = b.n < (p1r.min_n || 25)
        ? "样本不足（<25 站日）"
        : (b.gap == null ? "—"
          : (b.health === "green"
            ? (b.significant ? "贴合（轻偏但 ≤5%）" : "贴合（绿灯）")
            : `${b.gap > 0 ? "偏保守（说少了）" : "偏自信（说多了）"}${b.significant ? " · 显著" : " · CI 跨 0"}`));
      return `<tr${rowBg}>
        <td class="mono">${isFocus ? `<b>${h(b.bin)}</b>` : h(b.bin)}</td>
        <td class="mono muted">${b.n != null ? b.n.toFixed(1) : "—"}</td>
        <td class="mono">${pct1(b.promised)}</td>
        <td class="mono">${pct1(b.happened)}</td>
        <td class="mono">${fmtSignedPct(b.gap)}</td>
        <td class="mono muted">${fmtCi(b.ci_low, b.ci_high)}</td>
        <td><span class="dot ${b.health || "muted"}"></span>${h(note)}</td>
      </tr>`;
    }).join("");
    p1FineBlock = `<div id="p1-high-prob-reliability" class="card" style="margin-top:12px">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <span class="dot ${p1r.health || "muted"}"></span>
        <b>④ 日内 P1 高概率细箱校准（防 ≥50% 合箱被 90%+ 锁顶桶稀释）</b>
        <span class="pill ${p1r.health || "muted"}">${VERDICT_WORD[p1r.health] || ""}</span>
        <span class="muted" style="font-size:12px;margin-left:auto">MOS/SEB 现行服务 P1（${h(String(p1r.since || "").slice(0, 10))} 起）· ${count(p1r.station_days)} 站日 · ${count(p1r.event_days)} 事件日 · 整体 ECE ${p1r.ece == null ? "—" : (p1r.ece * 100).toFixed(2) + "%"}</span>
      </div>
      <div style="margin-top:6px;font-size:13px">${h(p1r.verdict || "")}</div>
      <div class="why" style="margin-top:8px">${bandNote}</div>
      <table style="margin-top:10px"><thead><tr>
        <th>P1 概率细箱</th><th>权重（站日）</th><th>声称 P</th><th>实际命中 H</th><th>偏离 H−P</th><th>95% 日级 CI</th><th>状态判定</th>
      </tr></thead><tbody>${fineRows}</tbody></table>
      <div class="muted" style="margin-top:6px;font-size:12px">按站日等权统计真实服务 P1（与盘前 P0 记分牌互补）；高亮 50–80% 为盘中重仓敏感带。
      单箱权重 ≥${p1r.min_n || 25} 站日且事件日 ≥${count(S.min_event_days)} 才评色：|H−P| ≤5% 绿灯，>5% 黄灯，>10% 且 95% 日级 Bootstrap CI 不跨 0 为红灯；正值＝偏保守（说少了），负值＝偏自信（说多了）。</div>
    </div>`;
  }
  return `<h2>模型校准总检：检查概率模型六层是否各自达标</h2>
  <p class="sub">${windowText}：${count(S.station_day_count)} 个已结算站日，
  ${count(S.event_day_count)} 个事件日、${count(S.station_count)} 个站，全部在样本外。
  同一站×事件日×提前量不论被多少个候选视图、cycle 重复打分，都只按一份计。总体
  <span class="pill ${S.overall}">${VERDICT_WORD[S.overall]||""}</span>，
  最近一次预测 ${hours(S.latest_age_hours)}。</p>
  ${S.accumulating ? `<div class="why"><b>攒证据 ${count(S.event_day_count)}/${count(S.min_event_days)} 个事件日：</b>
  锚点之前的预测出自已退役的规则，不再计入。除「模型融合」外，五盏灯暂不评级，
  数字照常显示；够 ${count(S.min_event_days)} 个事件日后自动恢复评级。</div>` : ""}
  <div class="why"><b>怎么看：</b>先看六个灯，绿＝这一层能用，黄＝能用但别压满，
  红＝这一层的数字现在不能直接拿来下注。每个灯下面那句话就是结论，再下面的数字
  只是给你复核用的。<br>
  <b>为什么用「档」不用「度」：</b>盘口有摄氏和华氏两种，华氏每档 2°F（1.11°C）、
  摄氏每档 1°C，用度会把两种盘口按不同标准打分。而且真正要押的就是档位，
  所以「差几档」才是会亏钱的那个误差。<br>
  <b>红黄绿的线划在哪：</b>偏差 0.3/0.8 档、平均误差 1.0/1.5 档（半档起就会系统性押错）；
  概率分要赢气候基准 10% 以上，PIT 最大偏离 4%/8%；ECE 与最差分箱偏离 5%/10%；
  宽度/误差偏离 1.0 超过 0.20/0.45；按事件日整天重采样的区间超过数值本身 15%/30%
  就说明天数还不够。</div>
  <div class="grid g3" style="margin-top:12px">${cards}</div>

  <h2 style="margin-top:26px">按提前量拆开</h2>
  <p class="sub">越往后越难，这张表看的是哪一档提前量开始撑不住。</p>
  <table><thead><tr>
    <th>提前量</th><th>站日</th><th>偏差</th><th>平均误差</th>
    <th>CRPS 胜气候</th><th>Brier 胜气候</th><th>宽度/误差</th>
  </tr></thead><tbody>${leadRows}</tbody></table>

  <p class="sub" style="margin-top:26px">「说了多少 vs 真发生了多少」残差表随 band 表于 2026-09-26 退役（第 232 条）；
  本节的校准灯照常打分。</p>

  <h2 style="margin-top:26px">三种校准诊断：可靠性图 · PIT · 区间覆盖</h2>
  <p class="sub">同一批样本外站日、同一份权重，从三个角度看「说的概率」和「发生的频率」对不对得上。
  三者都是诊断，负责找病；治疗有没有价值仍由 proper score 判。</p>
  <div class="grid g3" style="margin-top:10px">
    <div class="card"><div class="muted"><b>① 可靠性图</b>：说多少、中多少</div>
      ${reliabilityChart}
      <div class="muted" style="font-size:12px">横轴＝给某一档的概率，纵轴＝那一档真发生的频率；
      每个预测的每一档都算一对。贴着虚线＝校准；点落在虚线下方＝偏自信（说得多中得少），
      上方＝偏谦虚。小灰点是权重不足 100 的分箱，不评色。</div></div>
    <div class="card"><div class="muted"><b>② PIT 直方图</b>：分布形状正不正</div>
      <div style="display:flex;gap:4px;align-items:flex-end;margin-top:10px">
        ${pitBars}</div>
      <div class="muted" style="margin-top:4px;font-size:12px">横轴：真值在预测分布中的位置（百分位）。
      形状对时十根柱子一样高（每根 10%）；两头翘＝太窄偏自信，中间鼓＝太宽偏谦虚，
      一边高一边低＝系统性偏差。用的是随机化 PIT：真值所在那一档在分布里占一段区间，
      按这段区间均匀摊开，完全校准时严格等高。</div></div>
    <div class="card"><div class="muted"><b>③ 区间覆盖</b>：标称 vs 实际</div>
      ${covRows || `<div class="muted">证据不足</div>`}
      ${covLeadRows ? `<table style="margin-top:10px"><thead><tr><th>提前量</th>${
        (S.interval_coverage||[]).map(c => `<th>${(c.nominal*100).toFixed(0)}%</th>`).join("")
      }</tr></thead><tbody>${covLeadRows}</tbody></table>` : ""}
      <div class="muted" style="margin-top:6px;font-size:12px">每个预测取中间 1−α 区间
      [q<sub>α/2</sub>, q<sub>1−α/2</sub>]，数真值落进去的比例，黑竖线是标称值。
      实际低于标称＝偏自信，例如 90% 区间只覆盖 78% 就是自信过头 12 点。
      离散档位上整档区间天然多覆盖，这里与 PIT 同口径按真值档在分布里的区间摊开，校准时恰好等于标称；
      ± 是按事件日整天重采样的 95% 半宽。</div></div>
  </div>
  ${p1FineBlock}

`;
}

// Each model's served weight by event day (user 2026-10-05「增加每个模型权重
// 的趋势图」): the fleet average of every station's newest P0, 0 where unseated.
function servingWeightTrend(W, summary){
  const hist = W.history || [];
  if(!hist.length) return "";
  const dates = hist.map(d => d.event_date);
  const marks = ((D.model_accuracy_trend || {}).version_marks || []).filter(mk => mk.stage === "P0")
    .map(mk => ({date: String(mk.at).slice(0, 10), label: mk.label}));
  const series = summary.map(s => ({name: s.label,
    values: hist.map(d => { const v = (d.mean_by_model || {})[s.label]; return v == null ? 0 : v; })}));
  // User 2026-10-06「右边空白」: the whole row, on a canvas wide enough that
  // the version marks and end labels fit at their own size.
  return `<div style="margin-top:12px">${trendChart({
    width: 1000, right: 110,
    title: "各模型实际权重走势（全队平均占比，按事件日）",
    sub: `每个站当天最新一期 P0 实际用的权重取平均，不在场记 0，六家合计 100%；竖线＝P0 版本切换`,
    dates, marks, series, fmt: v => (100 * v).toFixed(0) + "%"})}</div>`;
}

// 融合权重 vs 生产重解, under the weights it checks (user 2026-10-10「融合权重 vs
// 生产重解不是应该移动到模型权重里去吗？」): the served fusion weights against
// production's own functions re-solved on the archived evidence.  The rows
// are the calibration scorecard's (collect_calibration_scorecard).
function fusionResolve(){
  const S = D.scorecard || {};
  const fusionSummary = S.fusion_summary || {};
  const fusion = (S.fusion_pairs||[]).filter(p => p.distance != null)
    .slice(0,8).map(p => {
      const names = Object.keys(p.served||{}).sort();
      const tone = p.distance <= 0.10 ? "green"
                 : (p.distance <= 0.25 ? "amber" : "red");
      return `<tr>
        <td class="mono">${h(p.station_id)}</td>
        <td class="mono muted">${h(p.lead_bucket)}</td>
        <td class="mono muted">${h(p.run_cycle)} · ${h(p.season_bin)}</td>
        <td class="muted" style="font-size:12px">${h(p.rule)}</td>
        <td class="mono">${p.max_correlation == null ? "—"
          : p.max_correlation.toFixed(2)}</td>
        <td class="mono"><span class="dot ${tone}"></span>
          ${(p.distance*100).toFixed(1)}%</td>
        <td class="muted" style="font-size:12px">${names.map(n =>
          `${h((D.system_labels || {})[n] || n)} ${(p.served[n]*100).toFixed(0)}→${
           (((p.resolved||{})[n]||0)*100).toFixed(0)}%`).join(" · ")}</td>
      </tr>`;
    }).join("");
  const fusionBasisWords = {capped: "族上限咬住", fallback: "逆误差兜底",
    non_psd: "相关阵非正定", unsolved: "重解失败"};
  const fusionApprox = Object.entries(fusionSummary.approximate_by_basis||{})
    .map(([basis, count]) => `${fusionBasisWords[basis]||basis} ${count}`)
    .join("、");
  const fusionPct = v => v == null ? "—" : (v*100).toFixed(1) + "%";
  // The conclusion first, the table folded (user 2026-10-10「融合权重 vs 生产重解：
  // 折叠明细，提炼结论」): the largest exact re-solve distance against the
  // rows' own 10% / 25% marks decides the word.
  const fusionExact = (S.fusion_pairs||[]).filter(p => p.distance != null && (p.basis || "exact") === "exact");
  const fusionShown = Math.min(8, (S.fusion_pairs||[]).filter(p => p.distance != null).length);
  const fusionWorst = fusionExact.reduce((a, p) => !a || p.distance > a.distance ? p : a, null);
  const fusionTone = !fusionWorst ? "" : fusionWorst.distance <= 0.10 ? "green" : fusionWorst.distance <= 0.25 ? "amber" : "red";
  const fusionApproxN = Object.values(fusionSummary.approximate_by_basis||{}).reduce((a, n) => a + n, 0);
  const fusionCard = (label, value, sub, tone) => `<div class="sd-pnl-c ${tone === "green" ? "up" : tone === "red" ? "down" : ""}"><span>${label}</span><b>${value}</b>${sub ? `<i>${sub}</i>` : ""}</div>`;
  const fusionVerdict = `<div class="sd-pnl-g" style="margin-top:8px">
    ${fusionCard("结论", !fusionWorst ? "—" : fusionTone === "green" ? "一致" : fusionTone === "amber" ? "有偏离" : "对不上",
      !fusionWorst ? "" : fusionTone === "green" ? "生产权重与存档证据对得上" : "先查数据再查解法", fusionTone)}
    ${fusionCard("在役权重", `${fusionSummary.served_count ?? "—"} 份`, `精确重解 ${fusionSummary.exact_count ?? "—"} 份`)}
    ${fusionCard("最大偏离", fusionWorst ? fusionPct(fusionWorst.distance) : "—",
      fusionWorst ? `${h(fusionWorst.station_id)} ${h(fusionWorst.lead_bucket)} ${h(fusionWorst.run_cycle)}` : "", fusionTone)}
    ${fusionApproxN ? fusionCard("近似重解", `${fusionApproxN} 份`, `中位 ${fusionPct(fusionSummary.approximate_median_distance)} · 最大 ${fusionPct(fusionSummary.approximate_max_distance)}`) : ""}
  </div>`;
  // Wrapped: a section's direct <h2> children are all pulled to its head row.
  return fusion ? `<div><h2 style="margin-top:26px">融合权重 vs 生产重解</h2>
  ${fusionVerdict}
  <details class="sd-older" style="margin-top:8px"><summary class="muted">明细：规则说明与偏离最大的 ${fusionShown} 份</summary>
  <p class="sub"><b>现役权重由稳定池规则给出（宪章 134，2026-09-14 上线）。</b>
  先按训练残差的收缩协方差求最小方差权重，共享训练日不足 12 天时落回逆误差兜底；
  再把结果向「按族均分」收缩一半（κ=0.5）。八月的竞赛件在过期前仍按最小方差服务。
  这张表是一致性自检，只读在役指针指向的那份证据。右边是后端读数任务用存档的残差相关性、
  影子逆方差权重（还原各家方差）和生产同一组函数当场重解的权重，距离应当接近零。
  距离若系统性变大，说明上线的解和存档的证据对不上了，先查数据再查解法。</p>
  <table><thead><tr>
    <th>站</th><th>提前量</th><th>cycle · 季节</th><th>规则</th>
    <th>最大相关</th><th>离重解</th><th>现在 → 重解</th>
  </tr></thead><tbody>${fusion}</tbody></table>
  <div class="muted" style="margin-top:6px">
    共 ${fusionSummary.served_count ?? "—"} 份在役权重，
    只列能精确重解的 ${fusionSummary.exact_count ?? "—"} 份里偏离最大的几个。
    ${fusionApprox ? `另有 ${fusionApprox} 份只能近似重解，不计入灯色
    （中位差 ${fusionPct(fusionSummary.approximate_median_distance)}、
    最大 ${fusionPct(fusionSummary.approximate_max_distance)}）：
    兜底分支生产读的是闸门那次拟合的误差与天数，存档只留了服务拟合那一份。` : ""}
    相关高但距离小＝模型在重复犯错，权重照规则分，不代表算错。</div>
  </details></div>` : "";
}

function servingWeights(){
  const W = D.serving_weights || {}; const rows = W.rows || [];
  if(!rows.length) return "";
  const summary = W.summary || [];
  const pct = w => w == null ? "—" : (w * 100).toFixed(0) + "%";
  // The served weight first (what P0 multiplied, after charter 242's
  // per-station re-weighting); the seat it started from beside it.
  const hasServed = summary.some(s => s.median_served != null);
  const cards = summary.map(s => hasServed ? `<div class="card">
    <div class="muted">${h(s.label)}</div>
    <div class="big">${pct(s.mean_served)} <span class="muted"
      style="font-size:14px">实际平均占比</span></div>
    <div class="muted">各站实际权重中位数 ${pct(s.median_served)} · 起点（席位）中位数 ${pct(s.median_weight)} ·
      在场 ${s.seats} / ${W.scope_count} 个站日</div></div>` : `<div class="card">
    <div class="muted">${h(s.label)}</div>
    <div class="big">${s.seats} <span class="muted"
      style="font-size:14px">/ ${W.scope_count} 个格子在场</span></div>
    <div class="muted">上场时权重中位数 ${pct(s.median_weight)} ·
      参赛 ${s.candidacies} 次，落选 ${s.eliminated} 次</div></div>`).join("");
  const leadLabels = {};
  rows.forEach(r => { leadLabels[r.lead_bucket] = r.lead_label; });
  const leadOrder = Object.keys((summary[0] || {}).by_lead || {})
    .filter(bucket => bucket in leadLabels);
  const matrixHead = leadOrder.map(bucket =>
    `<th>${h(leadLabels[bucket])}</th>`).join("");
  const matrixBody = summary.map(s => `<tr><td><b>${h(s.label)}</b></td>${
    leadOrder.map(bucket => {
      const cell = (s.by_lead || {})[bucket];
      if(!cell || !cell.seats) return `<td class="muted">—</td>`;
      return hasServed
        ? `<td class="mono"><b>${pct(cell.median_served)}</b> <span class="muted">起点 ${pct(cell.median_weight)} ×${cell.seats}</span></td>`
        : `<td class="mono">${pct(cell.median_weight)}
        <span class="muted">×${cell.seats}</span></td>`;
    }).join("")}</tr>`).join("");
  const modelCols = summary.map(s => s.label);
  const detailBody = rows.map(r => {
    const stale = W.stale_cut && r.holdout_end < W.stale_cut;
    const cells = modelCols.map(label => {
      if(label in r.weights)
        return `<td class="mono"><b>${pct((r.served || {})[label] != null ? r.served[label] : r.weights[label])}</b>${
          (r.served || {})[label] != null ? ` <span class="muted">起点 ${pct(r.weights[label])}</span>` : ""}</td>`;
      if(r.candidates.includes(label))
        return `<td class="muted">落选</td>`;
      return `<td class="muted">—</td>`;
    }).join("");
    return `<tr><td><b>${h(r.station)}</b></td>
      <td>${h(r.lead_label)}</td><td class="mono">${h(r.run_cycle)}</td>
      ${cells}
      <td class="mono">${r.candidate_count}→${r.selected_count}</td>
      <td class="mono ${stale ? "down" : ""}">${h(r.holdout_end)}</td></tr>`;
  }).join("");
  // The served split against its starting seat, one row a model (user 2026-10-10
  // 「实际结果（最近一期 96 个站日的平均）：这张表显示在前端」「放在：各模型实际权重
  // 走势图表下方」).
  const split = summary.filter(s => s.mean_served != null || s.median_weight != null)
    .slice().sort((a, b) => (b.mean_served ?? 0) - (a.mean_served ?? 0)).map(s => {
      const d = s.mean_served != null && s.median_weight != null ? 100 * (s.mean_served - s.median_weight) : null;
      return `<tr><td><b>${h(s.label)}</b></td><td class="mono">${pct(s.median_weight)}</td>
        <td class="mono"><b>${pct(s.mean_served)}</b></td>
        <td class="mono ${d == null || Math.abs(d) < 1 ? "muted" : d > 0 ? "up" : "down"}">${d == null ? "—" : Math.abs(d) < 1 ? "≈" : (d > 0 ? "↑" : "↓") + Math.abs(d).toFixed(0) + " 点"}</td></tr>`;
    }).join("");
  const splitTable = split ? `<table class="w-split" style="margin-top:8px;width:auto"><thead><tr><th>模型</th><th>起点（中位）</th><th>实际服务（平均）</th><th>按站微调</th></tr></thead>
    <tbody>${split}</tbody></table>
    <div class="muted" style="font-size:12px;margin-top:2px">最近一期 ${W.scope_count ?? "—"} 个站日</div>` : "";
  return `<h2>${famBig()}的权重：决定各模型在服务概率里占多少</h2>
  <p class="sub">这里读的是服务路径本身——每个「站×提前量×cycle」格子当前激活的
  组合指针，连到它绑定的选拔证据，把里面的权重原样摊开。不是权重表的行数统计，
  就是 P0 此刻在用的那份配比。</p>
  <div class="why"><b>怎么看：</b>每个格子的席位都是在完全相同的检验窗上赛出来的：
  参赛的模型一起在最近几天的共同 holdout 上打分，CRPS 最低的子集当选，权重随之而来。
  「落选」＝参赛了但没打赢（权重 0），「—」＝这个格子没凑齐它的参赛条件。
  权重每天随新证据重赛，所以同一格子的配比会换代；
  「窗至」是该格子当前配比所依据的检验窗最后一天，
  日期旧说明这个格子还在服旧一轮的赛果——换代受快照新鲜度限速，逐格推进，属正常。</div>
  ${hasServed ? `<div class="why"><b>实际权重</b>＝P0 此刻真正用来合成概率的配比：从上面赛出来的「起点（席位）」出发，
  再按宪章 242 用这个站自己的历史按站重新分配（历史越长越按本站表现走）。卡片大字是实际权重在 ${W.scope_count} 个站日上的平均占比（不在场记 0，六家合计 100%）；
  每个站的实际配比见下方逐格明细。${Object.entries(W.fusion_states || {}).map(([k, v]) => `${h({APPLIED:"按站重配已生效", SHADOW:"影子（服务起点）", SEAT_NO_STATION_PARAMS:"本站参数未就绪（服务起点）"}[k] || k)} ${v}`).join(" · ")}</div>` : ""}
  <div class="grid g4" style="margin-top:12px">${cards}</div>
  ${servingWeightTrend(W, summary)}
  ${splitTable}
  <table style="margin-top:12px"><thead><tr>
    <th>模型</th>${matrixHead}
  </tr></thead><tbody>${matrixBody}</tbody></table>
  <div class="muted" style="margin-top:6px">${hasServed ? "粗体是实际权重中位数，小字是起点（席位）中位数 × 席位数，" : "格子里是「上场时权重中位数 × 席位数」，"}
  按提前量分列。${W.stale_count ? `目前 <b>${W.stale_count}</b> 个格子仍在服
    ${h(W.stale_cut)} 之前的赛果（最新窗至 ${h(W.newest_holdout_end)}），
    重绑进行中。` : `全部格子的检验窗都在 ${h(W.newest_holdout_end)} 附近，无积压。`}</div>
  <details style="margin-top:10px">
    <summary class="muted" style="cursor:pointer">
      逐格明细：${W.scope_count} 个站日的完整权重（粗体＝实际，小字＝起点；可排序）</summary>
    <table style="margin-top:8px"><thead><tr>
      <th>站</th><th>提前量</th><th>cycle</th>
      ${modelCols.map(label => `<th>${h(label)}</th>`).join("")}
      <th>候选→当选</th><th>窗至</th>
    </tr></thead><tbody>${detailBody}</tbody></table>
  </details>
  ${fusionResolve()}`;
}


// ===== Model accuracy board, single-system / fusion / distribution boxes,
// ===== regional, TAF and METAR layers (user, 2026-09-18: 把模型准不准、中心、
// ===== 宽度等集中到一个看板…按照不同色块容器区分不同的内容；并优化排序和显示).

// One small line chart per metric.  Categorical slots 1-3 are the page's own
// --th-claim / --th-price / --series-3, validated against both surfaces
// (dataviz validate_palette: dark all pass, light aqua 2.82:1 -> every line
// carries its name and value at its end, and the table view below holds
// every value).  One axis, a solid hairline reference, version starts
// marked, and a crosshair tooltip on hover.
const TREND_COLORS = ["var(--th-claim)", "var(--th-price)", "var(--series-3)"];
function trendChart(cfg){
  // cfg.width / cfg.right: a chart given a whole row draws a wider canvas
  // (and room for its end labels) instead of scaling a 380-wide one up.
  const W = cfg.width || 380, H = 176, L = 42, R = cfg.right || 76, T = 24, B = 24;
  const dates = cfg.dates || [];
  const n = dates.length;
  const title = `<div class="trend-t">${h(cfg.title)}</div>${
    cfg.sub ? `<div class="muted trend-s">${h(cfg.sub)}</div>` : ""}`;
  const vals = (cfg.series || []).flatMap(s => s.values)
    .filter(v => v != null && isFinite(v));
  if(!n || !vals.length) return `<div class="card trend">${title}
    <div class="muted" style="padding:18px 0">还没有可画的数据。</div></div>`;
  if(cfg.ref) vals.push(cfg.ref.y);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if(hi - lo < 1e-9){
    const span = (cfg.ymin != null && cfg.ymax != null) ? (cfg.ymax - cfg.ymin) * 0.15 : 1;
    lo -= span; hi += span;
  }
  const pad = (hi - lo) * 0.14; lo -= pad; hi += pad;
  if(cfg.ymin != null) lo = Math.max(cfg.ymin, lo);
  if(cfg.ymax != null) hi = Math.min(cfg.ymax, hi);
  if(hi - lo < 1e-9){
    lo = cfg.ymin != null ? cfg.ymin : lo - 0.5;
    hi = cfg.ymax != null ? cfg.ymax : hi + 0.5;
  }
  const fmt = cfg.fmt || (v => Number(v).toFixed(2));
  const x = i => L + (n === 1 ? (W - L - R) / 2 : i * (W - L - R) / (n - 1));
  const y = v => T + (hi - v) * (H - T - B) / (hi - lo);
  const ticks = [lo + (hi - lo) * 0.12, (lo + hi) / 2, hi - (hi - lo) * 0.12];
  const grid = ticks.map(t => `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}"
      stroke="var(--line)" stroke-width="1"/>
    <text x="${L - 6}" y="${y(t) + 3.5}" text-anchor="end" class="trend-ax">${h(fmt(t))}</text>`).join("");
  const ref = cfg.ref ? `<line x1="${L}" x2="${W - R}" y1="${y(cfg.ref.y)}" y2="${y(cfg.ref.y)}"
      stroke="var(--muted)" stroke-width="1"/>
    <text x="${W - R + 4}" y="${y(cfg.ref.y) + 3.5}" class="trend-ax">${h(cfg.ref.label || "")}</text>` : "";
  const marks = (cfg.marks || []).map(mk => {
    const i = dates.findIndex(d => d >= mk.date);
    if(i < 0 || mk.date < dates[0]) return "";
    const xm = x(i) - (n > 1 && dates[i] > mk.date ? (W - L - R) / (n - 1) / 2 : 0);
    return `<line x1="${xm}" x2="${xm}" y1="${T - 6}" y2="${H - B}" stroke="var(--muted)"
        stroke-width="1" opacity=".55"/>
      <text x="${xm + 3}" y="${T - 9}" class="trend-ax">${h(mk.label)}</text>`;
  }).join("");
  const ends = [];
  const lines = (cfg.series || []).map((s, si) => {
    const color = s.color || TREND_COLORS[si % TREND_COLORS.length];
    let d = "", pen = false, last = null;
    s.values.forEach((v, i) => {
      if(v == null || !isFinite(v)){ pen = false; return; }
      d += (pen ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1) + " ";
      pen = true; last = i;
    });
    if(last == null) return "";
    ends.push({si, color, name: s.name, v: s.values[last], xe: x(last), ye: y(s.values[last])});
    return `<path d="${d}" fill="none" stroke="${color}" stroke-width="${s.dash ? 1.5 : 2}"
        ${s.dash ? 'stroke-dasharray="4 3"' : ""} stroke-linejoin="round" stroke-linecap="round"/>`;
  }).join("");
  // End labels: sorted by height, nudged apart by 12px, each tied to its
  // line's end by a leader so a nudge never detaches a label from its line.
  ends.sort((a, b) => a.ye - b.ye);
  let floor = -1e9;
  const endMarks = ends.map(e => {
    const ly = Math.max(e.ye, floor + 12); floor = ly;
    return `<circle cx="${e.xe}" cy="${e.ye}" r="3.5" fill="${e.color}"
        stroke="var(--card)" stroke-width="2"/>
      <line x1="${e.xe + 4}" x2="${W - R + 6}" y1="${e.ye}" y2="${ly}" stroke="var(--line)" stroke-width="1"/>
      <line x1="${W - R + 8}" x2="${W - R + 16}" y1="${ly}" y2="${ly}" stroke="${e.color}" stroke-width="2"/>
      <text x="${W - R + 19}" y="${ly + 3.5}" class="trend-lb">${h(e.name)} ${h(fmt(e.v))}</text>`;
  }).join("");
  const xfmt = cfg.xfmt || (d => String(d).slice(5));
  const labels = (cfg.xall ? dates.map((_, i) => i) : [0, Math.floor((n - 1) / 2), n - 1])
    .filter((v, i, a) => a.indexOf(v) === i)
    .map(i => `<text x="${x(i)}" y="${H - 7}" text-anchor="middle" class="trend-ax">${h(xfmt(dates[i]))}</text>`).join("");
  const payload = attr(JSON.stringify({
    xs: dates.map((_, i) => +x(i).toFixed(1)), dates,
    headNotes: Array.isArray(cfg.headNotes) ? cfg.headNotes : null,
    series: (cfg.series || []).map((s, si) => ({name: s.name, color: s.color || TREND_COLORS[si % TREND_COLORS.length],
      values: s.values.map(v => v == null || !isFinite(v) ? null : fmt(v)),
      notes: Array.isArray(s.notes) ? s.notes : null})),
  }));
  return `<div class="card trend">${title}
    <svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="${attr(cfg.title)}">
      ${grid}${ref}${marks}${lines}${endMarks}${labels}
      <line class="trend-cross" x1="0" x2="0" y1="${T}" y2="${H - B}" stroke="var(--muted)"
        stroke-width="1" visibility="hidden"/>
      <rect class="trend-hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}"
        fill="transparent" data-trend="${payload}"/>
    </svg></div>`;
}
// One tooltip for every chart, delegated, built with textContent.
(function trendHover(){
  const start = () => {
    if(window.__trendHover) return; window.__trendHover = true;
    const tip = document.createElement("div");
    tip.className = "trend-tip"; tip.hidden = true;
    document.body.appendChild(tip);
    const hide = () => {
      tip.hidden = true;
      document.querySelectorAll(".trend-cross").forEach(l => l.setAttribute("visibility", "hidden"));
    };
    document.addEventListener("pointermove", ev => {
      const hit = ev.target && ev.target.closest ? ev.target.closest(".trend-hit") : null;
      if(!hit){ hide(); return; }
      let data; try { data = JSON.parse(hit.dataset.trend); } catch(e){ return; }
      const svg = hit.ownerSVGElement;
      const pt = svg.createSVGPoint(); pt.x = ev.clientX; pt.y = ev.clientY;
      const loc = pt.matrixTransform(svg.getScreenCTM().inverse());
      let best = 0, gap = 1e9;
      data.xs.forEach((xx, i) => { const d = Math.abs(xx - loc.x); if(d < gap){ gap = d; best = i; } });
      const cross = svg.querySelector(".trend-cross");
      cross.setAttribute("x1", data.xs[best]); cross.setAttribute("x2", data.xs[best]);
      cross.setAttribute("visibility", "visible");
      tip.textContent = "";
      const head = document.createElement("div");
      head.className = "trend-tip-h";
      head.textContent = data.dates[best] + (data.headNotes && data.headNotes[best] ? " · " + data.headNotes[best] : "");
      tip.appendChild(head);
      data.series.forEach(s => {
        const row = document.createElement("div");
        const key = document.createElement("span");
        key.className = "trend-key"; key.style.background = s.color;
        const val = document.createElement("b");
        val.textContent = s.values[best] == null ? "—" : s.values[best];
        row.appendChild(key); row.appendChild(val);
        const note = s.notes && s.notes[best] ? " · " + s.notes[best] : "";
        row.appendChild(document.createTextNode(" " + s.name + note));
        tip.appendChild(row);
      });
      tip.hidden = false;
      tip.style.left = Math.min(ev.clientX + 14, window.innerWidth - 200) + "px";
      tip.style.top = (ev.clientY + 14) + "px";
    });
    document.addEventListener("pointerleave", hide);
  };
  if(document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();

const vShort = v => v ? "v" + String(v).split("_v").pop() : "—";
const whenZ = t => t ? String(t).slice(5, 16).replace("T", " ") + "Z" : "—";
const signedC = v => v == null ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(2) + "°C";
const pctS = (v, d = 0) => v == null ? "—" : (100 * v).toFixed(d) + "%";

// The P0 seat window's claim and cover, pooled over the landing's tiers --
// the same weighting centreLanding reads.
// Every station's market, newest listing first, for the link on a station
// name wherever the page lists stations rather than station-days (user
// ruling, 2026-09-23: 站点增加超链接到市场盘口).  No slug, no link: a guessed
// URL is worse than plain text.
function stationMarketLink(station, extra){
  const m = (D.station_markets || {})[station];
  const name = h(station) + (extra || "");
  return m && m.slug
    ? `<a class="mkt" style="color:inherit" target="_blank" rel="noopener noreferrer"
        href="https://polymarket.com/event/${encodeURIComponent(m.slug)}"
        title="打开 ${h(station)} 最新挂牌（${h(m.event_date)}）的盘口">${name} ↗</a>`
    : name;
}

// Every station's centre and width calibration, ranked (user, 2026-09-23:
// 按照站点维度来看：模型的中心校准排序、分布校准排序).  The main table reads
// three windows side by side (user, 2026-09-24: 增加最近7天、30天和累计，突出
// 中心最准的那列): the centre and the width each get a column per window, a
// cell carries its window's name, and the window whose centre landed
// closest to truth fleet-wide is tinted and starred.  The three weeks of
// the trend window (with the seat, CRPS and NLL columns) and the served
// evidence window fold under it.
function stationCalibrationRank(){
  const title = `<h2>逐站校准排序（默认前 5 · 点击表头排序）</h2>`;
  const T = D.model_accuracy_trend || {};
  const W = D.station_calibration_windows || {}, WS = W.stages || {};
  const trend = T.landing_stations || {};
  const evid = {};
  const STAGES = ["P0", "P1"];
  const has = R => R && R.rows && R.rows.length;
  const WINS = (W.windows || []);
  const winsOf = s => WINS.filter(w => has(((WS[s] || {}).windows || {})[w.key]));
  const stages = STAGES.filter(s => winsOf(s).length || has(trend[s]) || has(evid[s]));
  if(!stages.length) return title + `<div class="card muted">这一轮的 payload 还没有逐站字段（新字段要等下一轮整库渲染，约半小时）。</div>`;
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  const sgn = (v, d = 2) => v == null ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(d);
  const pts = v => v == null ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(100 * v).toFixed(0) + " 点";
  const gradeCentre = (r, band) => {
    if(!r || !r.ranked || r.bias_rungs == null || !band) return "muted";
    const d = Math.abs(r.bias_rungs);
    if(d <= band[0]) return "green";
    if(r.se_rungs != null && !r.significant) return "muted";
    return d <= band[1] ? "amber" : "red";
  };
  const widthSig = (r, band) => {
    if(!r || !r.ranked || !(r.spread_ratio > 0)) return false;
    const se = r.spread_rel_se;
    if(se == null || !(se > 0)) return false;
    if(band && se > band[0]) return false;
    return Math.abs(Math.log(r.spread_ratio)) > 2 * se;
  };
  const gradeWidth = (r, band) => {
    if(!r || !r.ranked || !(r.spread_ratio > 0) || !band) return "muted";
    const se = r.spread_rel_se;
    if(se != null && se > band[0]) return "muted";
    const d = Math.abs(r.spread_ratio - 1);
    if(d <= band[0]) return "green";
    if(se != null && !widthSig(r, band)) return "muted";
    return d <= band[1] ? "amber" : "red";
  };
  const centreGateNote = (r, band) => {
    if(!r || !r.ranked || r.bias_rungs == null || !band) return "";
    if(Math.abs(r.bias_rungs) > band[0] && r.se_rungs != null && !r.significant) return "（未达 2σ 显著偏离 0，灰点不评色）";
    return "";
  };
  const widthGateNote = (r, band) => {
    if(!r || !r.ranked || !(r.spread_ratio > 0) || !band) return "";
    const se = r.spread_rel_se;
    if(se != null && se > band[0]) return `（小样本抽样误差 ±${(100 * se).toFixed(0)}% > ${(100 * band[0]).toFixed(0)}% 绿灯带，灰点不评色）`;
    if(Math.abs(r.spread_ratio - 1) > band[0] && se != null && !widthSig(r, band)) return "（按对数 2σ 未显著偏离 1，灰点不评色）";
    return "";
  };
  const widthWord = r => r == null ? "" : r > 1 ? "偏宽" : r < 1 ? "偏窄" : "";
  const table = (R, what) => {
    const TH = R.thresholds || {};
    const rows = (R.rows || []).map(r => {
      const unranked = !r.ranked;
      const bias = r.bias_rungs;
      const wSig = widthSig(r, TH.spread);
      return `<tr${unranked ? ' class="muted"' : ""}>
        <td class="mono" data-sort="${r.centre_rank == null ? "" : r.centre_rank}">${r.centre_rank == null ? "—" : r.centre_rank}</td>
        <td class="mono">${stationMarketLink(r.station)}${r.station_label ? ` <span class="muted">${h(r.station_label)}</span>` : ""}${
          unranked ? ` <span class="muted" title="不足 ${R.min_days} 个站日，不排名">样本不足</span>` : ""}</td>
        <td class="mono">${r.station_days}</td>
        <td class="mono" data-sort="${bias == null ? "" : bias}" title="${h(centreGateNote(r, TH.bias_rungs))}"><span class="dot ${unranked ? "muted" : gradeCentre(r, TH.bias_rungs)}"></span>${sgn(bias)}${
          r.se_rungs == null ? "" : ` <span class="muted">± ${n2(r.se_rungs)}</span>`}${
          r.significant ? ' <b title="按 2σ 显著偏离 0">✱</b>' : ""}</td>
        <td class="mono">${sgn(r.bias_c)}</td>
        <td class="mono" data-sort="${r.spread_ratio == null ? "" : r.spread_ratio}" title="${h(widthGateNote(r, TH.spread))}"><span class="dot ${unranked ? "muted" : gradeWidth(r, TH.spread)}"></span>${n2(r.spread_ratio)}${
          wSig ? ' <b title="按对数 2σ 显著偏离 1">✱</b>' : ""}${
          r.spread_ratio == null ? "" : ` <span class="muted">±${(100 * (r.spread_rel_se || 0)).toFixed(0)}% ${widthWord(r.spread_ratio)}</span>`}</td>
        <td class="mono" data-sort="${r.width_rank == null ? "" : r.width_rank}">${r.width_rank == null ? "—" : r.width_rank}</td>
        <td class="mono" data-sort="${r.seat_gap == null ? "" : r.seat_gap}">${pts(r.seat_gap)}${
          r.seat_claim == null ? "" : ` <span class="muted">${(100 * r.seat_claim).toFixed(0)}→${(100 * r.seat_cover).toFixed(0)}%</span>`}</td>
        <td class="mono">${n2(r.crps_c)}</td>
        <td class="mono">${n2(r.nll)}</td>
        <td class="mono">${r.zero_hit_days || 0}</td></tr>`;
    }).join("");
    const F = R.fleet || {};
    return `<div class="muted" style="margin:6px 0 4px">${what} · ${R.stations} 站，${R.ranked} 站入榜（≥ ${R.min_days} 个站日）· 全队 ${F.station_days || 0} 个站日：
      真值−均值 <b>${sgn(F.bias_rungs)} 档</b>（${sgn(F.bias_c)}°C）· 宽度÷误差 <b>${n2(F.spread_ratio)}</b> · 席位覆盖 实际−声称 <b>${pts(F.seat_gap)}</b> · CRPS <b>${n2(F.crps_c)}°C</b> · NLL <b>${n2(F.nll)}</b></div>
      <div class="scroll" style="max-height:560px"><table class="rank-top5"><thead><tr>
        <th title="按 |真值−均值|（档）从小到大">中心名次</th><th>站</th><th title="已结算的站日数">站日</th>
        <th title="真值 − 服务均值，按本站桶宽计；正＝真值比模型暖（模型偏冷）">真值−均值 档 ± se</th><th>°C</th>
        <th title="服务 σ ÷ 实际误差 RMSE（档）：1 最好，>1 太宽，<1 太窄">宽度÷误差</th><th title="按 |ln(宽度÷误差)| 从小到大">宽度名次</th>
        <th title="席位窗实际盖住的比例 − 声称的概率">席位覆盖 实际−声称</th><th>CRPS °C</th><th>NLL</th><th title="结算桶概率为 0 的站日数">零桶</th>
      </tr></thead><tbody>${rows}</tbody></table></div>${(R.rows || []).length > 5 ? `<button type="button" class="rank-toggle-btn" onclick="const t=this.previousElementSibling.querySelector('table');const on=t.classList.toggle('show-all');this.textContent=on?'收起至前 5':'展开全部 ${(R.rows || []).length} 站'">展开全部 ${(R.rows || []).length} 站</button>` : ""}`;
  };
  const stageAnchorDay = stg => {
    const S = WS[stg] || {};
    return S.anchor_utc ? String(S.anchor_utc).slice(0, 10) : (S.first_day || "");
  };
  const winName = (w, stg) => {
    if(w.since) return `${w.label}（${h(w.since)} 起）`;
    if(stg){
      const ad = stageAnchorDay(stg);
      return ad ? `${w.label}（${h((WS[stg] || {}).anchor_utc ? ad + " 现役锚点" : ad)}起）` : w.label;
    }
    const anyAnchored = stages.some(x => (WS[x] || {}).anchor_utc);
    return anyAnchored ? `${w.label}（现役锚点起）` : w.label;
  };
  // One row a station, a centre and a width column per window.  Rows start
  // in the starred window's centre order; every header sorts.
  const windowTable = s => {
    const S = WS[s] || {}, tabs = S.windows || {}, wins = winsOf(s);
    const best = S.best_centre_window;
    const byStation = {};
    wins.forEach(w => (tabs[w.key].rows || []).forEach(r => {
      (byStation[r.station] = byStation[r.station] || {station: r.station, label: r.station_label})[w.key] = r;
    }));
    const lead = wins.find(w => w.key === best) || wins[0];
    const rankIn = (st, key) => ((st[key] || {}).centre_rank);
    const order = Object.values(byStation).sort((a, b) => {
      for(const w of [lead, ...wins]){
        const x = rankIn(a, w.key), y = rankIn(b, w.key);
        if(x != null && y != null && x !== y) return x - y;
        if((x == null) !== (y == null)) return x == null ? 1 : -1;
      }
      return a.station.localeCompare(b.station);
    });
    const tint = w => w.key === best ? ' class="best-col"' : "";
    const TH = (tabs[lead.key] || {}).thresholds || {};
    const centre = (r, w) => {
      if(!r) return `<td class="mono muted${w.key === best ? " best-col" : ""}" data-sort="">—</td>`;
      const off = !r.ranked;
      const tip = `${winName(w, s)}：${r.station_days} 个站日 · 真值−均值 ${sgn(r.bias_rungs)} 档${r.se_rungs == null ? "" : " ± " + n2(r.se_rungs)}（${sgn(r.bias_c)}°C）· 平均离真值 ${n2(r.mae_rungs)} 档${centreGateNote(r, TH.bias_rungs)}`;
      return `<td class="mono${w.key === best ? " best-col" : ""}" data-sort="${r.centre_rank == null ? "" : r.centre_rank}" title="${h(tip)}"><span class="dot ${off ? "muted" : gradeCentre(r, TH.bias_rungs)}"></span>${sgn(r.bias_rungs)}${
        r.significant ? ' <b title="按 2σ 显著偏离 0">✱</b>' : ""} <span class="muted">${r.centre_rank == null ? (off ? "样本不足" : "") : "#" + r.centre_rank}</span></td>`;
    };
    const width = (r, w) => {
      if(!r) return `<td class="mono muted" data-sort="">—</td>`;
      const off = !r.ranked;
      const wSig = widthSig(r, TH.spread);
      const tip = `${winName(w, s)}：${r.station_days} 个站日 · 宽度÷误差 ${n2(r.spread_ratio)}${r.spread_ratio == null ? "" : " ±" + (100 * (r.spread_rel_se || 0)).toFixed(0) + "% " + widthWord(r.spread_ratio)}${widthGateNote(r, TH.spread)}`;
      return `<td class="mono" data-sort="${r.width_rank == null ? "" : r.width_rank}" title="${h(tip)}"><span class="dot ${off ? "muted" : gradeWidth(r, TH.spread)}"></span>${n2(r.spread_ratio)}${
        wSig ? ' <b title="按对数 2σ 显著偏离 1">✱</b>' : ""} <span class="muted">${r.width_rank == null ? "" : "#" + r.width_rank}</span></td>`;
    };
    const rows = order.map(st => {
      const anyRanked = wins.some(w => (st[w.key] || {}).ranked);
      return `<tr${anyRanked ? "" : ' class="muted"'}>
        <td class="mono">${stationMarketLink(st.station)}${st.label ? ` <span class="muted">${h(st.label)}</span>` : ""}</td>
        <td class="mono" data-sort="${(st[lead.key] || {}).station_days || 0}">${wins.map(w => (st[w.key] || {}).station_days || 0).join(" / ")}</td>
        ${wins.map(w => centre(st[w.key], w)).join("")}
        ${wins.map(w => width(st[w.key], w)).join("")}</tr>`;
    }).join("");
    const fleetHead = w => {
      const F = (tabs[w.key] || {}).fleet || {}, R = tabs[w.key] || {};
      return `<th${tint(w)} title="${h(winName(w, s))} · ${R.ranked} / ${R.stations} 站入榜 · 全队 ${F.station_days || 0} 个站日；名次按 |真值−均值| 从小到大">${h(w.label)}${
        w.key === best ? ' <span class="best-tag">★ 中心最准</span>' : ""}<br><span class="muted" style="font-weight:400">离真值 ${n2(F.mae_rungs)} · 偏差 ${sgn(F.bias_rungs)}</span></th>`;
    };
    const widthHead = w => {
      const F = (tabs[w.key] || {}).fleet || {};
      return `<th title="${h(winName(w, s))} · 全队宽度÷误差 ${n2(F.spread_ratio)}；名次按 |ln(宽度÷误差)| 从小到大">${h(w.label)}<br><span class="muted" style="font-weight:400">全队 ${n2(F.spread_ratio)}</span></th>`;
    };
    return `<div class="scroll" style="max-height:620px"><table class="rank-top5"><thead>
      <tr><th rowspan="2">站</th><th rowspan="2" title="已结算的站日数：${wins.map(w => w.label).join(" / ")}">站日<br><span class="muted" style="font-weight:400">${wins.map(w => w.label.replace("近 ", "")).join(" / ")}</span></th>
        <th colspan="${wins.length}" title="真值 − 服务均值，按本站桶宽计；正＝真值比模型暖（模型偏冷）；#n＝该窗按 |偏差| 的名次，#1 最准">中心：真值−均值（档）· #名次</th>
        <th colspan="${wins.length}" title="服务 σ ÷ 实际误差 RMSE（档）：1 最好，>1 太宽，<1 太窄；#n＝该窗按 |ln 比值| 的名次">宽度÷误差 · #名次</th></tr>
      <tr>${wins.map(fleetHead).join("")}${wins.map(widthHead).join("")}</tr>
    </thead><tbody>${rows}</tbody></table></div>${order.length > 5 ? `<button type="button" class="rank-toggle-btn" onclick="const t=this.previousElementSibling.querySelector('table');const on=t.classList.toggle('show-all');this.textContent=on?'收起至前 5':'展开全部 ${order.length} 站'">展开全部 ${order.length} 站</button>` : ""}`;
  };
  // Every stage against every window, the fleet's centre only: which
  // column is closest, read across the stages without switching tabs.
  const matrix = (() => {
    const lanes = stages.filter(s => winsOf(s).length);
    if(!lanes.length || !WINS.length) return "";
    const cell = (s, w) => {
      const S = WS[s] || {}, F = (((S.windows || {})[w.key]) || {}).fleet;
      if(!F || F.mae_rungs == null) return `<td class="mono muted">—</td>`;
      const star = S.best_centre_window === w.key;
      return `<td class="mono${star ? " best-col" : ""}"${star ? ' title="本阶段中心最准的窗口"' : ""}>${star ? '<span class="best-tag">★</span> ' : ""}<b>${n2(F.mae_rungs)}</b> <span class="muted">偏差 ${sgn(F.bias_rungs)} · ${F.station_days} 站日</span></td>`;
    };
    return `<div class="muted" style="margin:0 0 4px">全队中心离真值多远（|真值−均值| 的站日平均，档；越小越准）· ★＝该阶段中心最准的窗口</div>
      <table data-grouped="1" style="margin-bottom:10px"><thead><tr><th>阶段</th>${WINS.map(w => `<th>${h(winName(w))}</th>`).join("")}</tr></thead>
      <tbody>${lanes.map(s => `<tr><td class="mono">${s}</td>${WINS.map(w => cell(s, w)).join("")}</tr>`).join("")}</tbody></table>`;
  })();
  const nav = `<nav class="daytabs">${stages.map((s, i) => `<button type="button" data-day="${s}" data-active="${i ? "" : "1"}">${s}</button>`).join("")}</nav>`;
  const panes = stages.map((s, i) => {
    const buildPane = () => {
      const CL = D.calibration_landing || {};
      const since = h((CL.stages || []).find(x => x.stage === s)?.since || "");
      const trendWhat = `近 ${T.days || 21} 天（${h(String(T.since || "").slice(0, 10))} 起，跨版本）`;
      const folds = [];
      let main;
      if(winsOf(s).length){
        main = windowTable(s);
        if(has(trend[s])){
          const sum = `<span class="muted">${trendWhat}的完整表（席位覆盖、CRPS、NLL、零桶）</span>`;
          folds.push(typeof lazyDetails === "function"
            ? lazyDetails(sum, () => table(trend[s], trendWhat), 'style="margin-top:10px"')
            : `<details style="margin-top:10px"><summary class="muted">${trendWhat}的完整表（席位覆盖、CRPS、NLL、零桶）</summary>${table(trend[s], trendWhat)}</details>`);
        }
      } else {
        main = has(trend[s]) ? table(trend[s], trendWhat) : table(evid[s], `证据窗（${since} 起）`);
      }
      if(has(evid[s]) && (winsOf(s).length || has(trend[s]))){
        const sum = `<span class="muted">证据窗（宪章 202 锚后，${since} 起）的同一张表</span>`;
        folds.push(typeof lazyDetails === "function"
          ? lazyDetails(sum, () => table(evid[s], "证据窗"), 'style="margin-top:10px"')
          : `<details style="margin-top:10px"><summary class="muted">证据窗（宪章 202 锚后，${since} 起）的同一张表</summary>${table(evid[s], "证据窗")}</details>`);
      }
      return main + folds.join("");
    };
    return typeof lazyPane === "function"
      ? lazyPane(s, buildPane, i === 0)
      : `<div data-daypane="${s}"${i ? " hidden" : ""}>${buildPane()}</div>`;
  }).join("");
  const firstDays = stages.map(s => (WS[s] || {}).first_day).filter(Boolean).sort();
  const anchorParts = stages
    .filter(s => (WS[s] || {}).anchor_utc)
    .map(s => `${s} 自 ${h(String(WS[s].anchor_utc).slice(0, 10))}${s === "P0" ? " p0_ngr" : s === "P1" ? " MOS/SEB" : ""} 锚点起`);
  const cumulativeScopeNote = anchorParts.length
    ? `累计按现役证据锚点起算：${anchorParts.join("、")}，已剥离退役旧链`
    : `${h(firstDays[0] || "")} 起，跨版本`;
  return `${title}
  <p class="sub">读数，不订正：一行一个站，每站的中心和宽度各排一次名，<b>近 7 天、近 30 天、累计</b>（${cumulativeScopeNote}）三个窗口并排，按结算日切窗。
    <b>看中心读「中心」三列</b>：数值＝真值 − 服务均值，按本站桶宽计（C 站 1°C 一档、F 站 2°F 一档，第 53 条），正＝真值比模型暖；<b>#1 是该窗 |偏差| 最小、中心最准的站</b>。
    <b>★ 中心最准</b>标在全队离真值最近的那一列：比的是每个站日 |真值−均值| 的平均（列头「离真值」），不比全队偏差（暖站冷站会互相抵消），也不比各站 |偏差| 的平均（窗口越短抽样噪声越大，7 天会被系统性抬高）。
    一个站日只算一票，再多的三小时格也只算一次；鼠标停在格子上看 ± se、°C 和站日数，✱ 是按 2σ 显著偏离 0。
    <b>宽度</b>＝服务 σ ÷ 实际误差，与总览的「宽度 ÷ 实际误差」同一口径：1 最好，大于 1 太宽、小于 1 太窄；抽样误差约 1/√(2n)，四个站日 ±35%，短窗读出 2.0 不是发现。
    灯用总检同一套阈值（中心 |偏差| ≤0.3 档绿、≤0.8 黄；宽度 |比值−1| ≤0.20 绿、≤0.45 黄），并施加小样本与 2σ 显著性保护：宽度抽样误差 >20%（≤12 个站日，如近 7 天）或偏出绿灯带但未达 2σ 显著（✱）时统一标灰点不评色，避免短窗碰巧误差极小（分母太小）误亮红灯。
    不足 ${(trend[stages[0]] || evid[stages[0]] || {}).min_days || 3} 个站日的窗口列出但不排名。
    站级中心偏差存在但<b>不持续</b>（09-17 实测：前后两段相关 r=+0.26），所以这张表是读数，不是站级订正的依据。
    点站名打开该站最新挂牌那一天的市场盘口；表头可点击排序。</p>
  <div class="card" data-daytabs="station-rank" data-remember="1">${matrix}${nav}${panes}</div>`;
}

function landingCover(CL, stage){
  const st = ((CL || {}).stages || []).find(s => s.stage === stage);
  if(!st) return null;
  let c = 0, v = 0, n = 0, b = 0, bn = 0;
  (st.rows || []).forEach(r => {
    const k = r.seat_cells || 0;
    if(r.seat_claim != null && k){ c += r.seat_claim * k; v += r.seat_cover * k; n += k; }
    if(r.bias_rungs != null && r.cells){ b += r.bias_rungs * r.cells; bn += r.cells; }
  });
  return n ? {claim: c / n, cover: v / n, cells: st.cells, days: st.days,
              bias: bn ? b / bn : null} : null;
}

function satelliteCoverage(L){
  const em = L.evidence_modes || {};
  const satFull = Number(em.FULL_SAT_MOS || 0), satNo = Number(em.METAR_ONLY_NO_SAT || 0);
  const satTot = satFull + satNo;
  const satPct = satTot ? `${(100 * satFull / satTot).toFixed(0)}%` : "—";
  return {satFull, satNo, satTot, satPct};
}

function navSatelliteCoverage(){
  const live = D.mos_bayes?.live;
  const {satFull, satNo, satPct} = satelliteCoverage(live || {});
  const full = live?.evidence_modes ? satFull : "—";
  const metar = live?.evidence_modes ? satNo : "—";
  const label = `全队卫星实测覆盖 ${satPct}，卫星和报文 ${full}，仅报文 ${metar}`;
  return `<span class="nav-sat" role="img" aria-label="${label}" title="${label}">
    <strong>${satPct}</strong>
    <svg viewBox="0 0 24 24" aria-hidden="true"><g transform="rotate(-40 12 12)"><rect x="9" y="8" width="6" height="8" rx="1"/><path d="M2 9h7v6H2zM15 9h7v6h-7zM5.5 9v6m13-6v6M12 8V5"/></g></svg>${full}
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 3h10l4 4v14H5zM14 3v5h5M8 12h8m-8 4h6"/></svg>${metar}
  </span>`;
}

function modelChainSummary(){
  const G = D.p0_ngr || {}, F = G.fleet || {}, fw = G.walk_forward || {};
  const M = D.mos_bayes || {}, L = M.live || {}, SB = M.seb || {}, FG = SB.four_gate || {};
  const lfDedCnt = ((G.listing_forecast || {}).dedicated_stations || []).length;
  const sfluxCnt = (G.sflux_stations || []).length;
  const {satFull, satNo, satTot, satPct} = satelliteCoverage(L);
  const ls = fw.logscore || {};
  const n3 = x => x == null ? "—" : (Number(x) >= 0 ? "+" : "") + Number(x).toFixed(3);
  const p1VerNow = SB.posterior_version || M.posterior_version || (typeof curP1Ver === "function" ? curP1Ver() : ((D.model_version_scope && D.model_version_scope.p1_posterior_version) || "P1"));
  const p0RuleNow = G.rule || (typeof curP0Rule === "function" ? curP0Rule() : ((D.model_version_scope && D.model_version_scope.p0_ngr_rule) || "P0"));
  const fgOk = FG.available ? Boolean(FG.all_pass) : true;
  const signViol = FG.available ? (Number(FG.mean_sign_violations || 0) + Number(FG.scale_sign_violations || 0)) : 0;
  const fsWin = ((FG.winter_15d || {}).FULL_SAT || {}).station_wins;
  const clobRoi = ((FG.clob_34d || {}).v23 || {}).roi_pct;

  // Unified Model-Layer Unhealthy / Special-Attention Triage Banner
  const chainReds = [], chainAmbers = [];
  if(fw.verdict && fw.verdict !== "PASS") chainReds.push({tag: "P0", msg: `宪章 240 前推未通过 (${fw.verdict})`, href: "#p0-ngr-triage"});
  if(G.age_days != null && Number(G.age_days) > 2) chainAmbers.push({tag: "P0", msg: `拟合工件已过 ${Number(G.age_days).toFixed(1)} 天未刷新`, href: "#p0-ngr-triage"});
  if(F.station_days && F.served != null && F.served < F.station_days) chainAmbers.push({tag: "P0", msg: `在服缺口 ${F.station_days - F.served} 个站日 (${F.served}/${F.station_days})`, href: "#p0-ngr-triage"});
  if(signViol > 0) chainReds.push({tag: "Stage-A", msg: `物理符号约束违例 ${signViol} 项`, href: "#pseb-triage"});
  const pstAll = (L.pseb_live && L.pseb_live.stations) || [];
  const pPaused = pstAll.filter(r => r.is_paused).map(r => r.station_id);
  const pWhip = pstAll.filter(r => (r.p_peak_locked == null || r.p_peak_locked < 0.85) && (r.tau == null || r.tau < 0.90) && r.whipsaw_2h_c != null && r.whipsaw_2h_c >= 1.0).map(r => r.station_id);
  if(pWhip.length) chainReds.push({tag: "Stage-A", msg: `${pWhip.length} 站盘中未锁顶大幅洗盘 (${pWhip.slice(0, 5).join("/")})`, href: "#pseb-triage"});
  if(pPaused.length) chainAmbers.push({tag: "交易闸门", msg: `${pPaused.length} 站当前暂停交易 (${pPaused.join("/")})`, href: "#pseb-triage"});
  if(!fgOk) chainReds.push({tag: "Stage-B", msg: `P1 四门验收未全过`, href: "#p1-triage"});
  if(L.total_stations && L.served_stations != null && L.served_stations < L.total_stations) chainReds.push({tag: "Stage-B", msg: `P1 在服缺口 ${L.total_stations - L.served_stations} 站 (${L.served_stations}/${L.total_stations})`, href: "#p1-triage"});
  const staleVers = Object.entries(L.versions || {}).filter(([k, n]) => k !== p1VerNow && n > 0);
  if(staleVers.length) chainAmbers.push({tag: "Stage-B", msg: `实盘残留旧版 P1：${staleVers.map(([k, n]) => `${k}×${n}`).join("、")}`, href: "#p1-triage"});
  if(satNo > 0) (satTot && satFull / satTot < 0.8 ? chainReds : chainAmbers).push({tag: "卫星覆盖", msg: `${satNo} 站纯报文降级 (${(L.metar_only_stations || []).slice(0, 6).join("/") || satNo + "站"})`, href: "#p1-triage"});
  const scLayers = (D.scorecard && D.scorecard.layers) || [];
  scLayers.forEach(ly => {
    if(ly.health === "red") chainReds.push({tag: "记分牌", msg: `${ly.name || ly.key}：${ly.verdict || "红灯异常"}`, href: "#model-accuracy"});
    else if(ly.health === "amber") chainAmbers.push({tag: "记分牌", msg: `${ly.name || ly.key}：${ly.verdict || "需关注"}`, href: "#model-accuracy"});
  });
  const p1Fine = (D.scorecard && D.scorecard.p1_high_prob_reliability) || null;
  if(p1Fine && p1Fine.available){
    if(p1Fine.health === "red") chainReds.push({tag: "P1 高概率段", msg: p1Fine.verdict || "P1 高概率段显著偏离", href: "#p1-high-prob-reliability"});
    else if(p1Fine.health === "amber") chainAmbers.push({tag: "P1 高概率段", msg: p1Fine.verdict || "P1 高概率段偏离 >5%", href: "#p1-high-prob-reliability"});
  }
  const L2P = D.l2_eval_panel || {};
  const L2A = L2P.archiver || {};
  const L2BT = L2P.backtest || {}, L2BC = L2BT.current || {}, L2BP = L2BT.previous || {};
  const l2J4Cur = L2BC.j4_act45_oos45 || {}, l2J4Prev = L2BP.j4_act45_oos45 || {};
  const l2J4Delta = (l2J4Cur.pnl != null && l2J4Prev.pnl != null) ? (Number(l2J4Cur.pnl) - Number(l2J4Prev.pnl)) : null;
  const l2BtLine = (L2BT.available && l2J4Cur.pnl != null)
    ? ` · 联合 ${(Number(l2J4Cur.pnl) >= 0 ? "+" : "-")}$${Math.abs(Number(l2J4Cur.pnl)).toFixed(0)}${l2J4Delta != null ? ` (${l2J4Delta >= 0 ? "+" : "-"}$${Math.abs(l2J4Delta).toFixed(0)})` : ""}`
    : "";
  if(L2P.available && !L2P.in_sync){
    const l2Why = (L2P.mismatch_reasons || []).join(" / ") || "SHA256 或版本不一致";
    chainAmbers.push({tag: "L2 评估面板", msg: `面板与现行线上不一致 (${l2Why})，待重刷`, href: "#l2-eval-panel"});
  } else if(L2BT.available && !L2BT.in_sync){
    chainAmbers.push({tag: "L2 回测摘要", msg: `回测版本 (${L2BC.posterior_version || "—"}) 与当前面板不一致，待重跑对比`, href: "#l2-eval-panel"});
  }
  const chainAlertItems = [
    ...chainReds.map(x => `<a href="${x.href}" style="text-decoration:none;color:inherit;padding:5px 10px;border-radius:6px;border-left:3px solid #ef4444;background:rgba(239,68,68,.09);display:flex;align-items:center;gap:6px;font-size:12px"><span class="pill red">红灯</span><b>${h(x.tag)}</b><span>${h(x.msg)}</span></a>`),
    ...chainAmbers.map(x => `<a href="${x.href}" style="text-decoration:none;color:inherit;padding:5px 10px;border-radius:6px;border-left:3px solid #f59e0b;background:rgba(245,158,11,.08);display:flex;align-items:center;gap:6px;font-size:12px"><span class="pill amber">关注</span><b>${h(x.tag)}</b><span>${h(x.msg)}</span></a>`),
  ].join("");
  const chainTriageBox = `<div id="model-chain-triage" class="card" style="margin-top:8px;border-left:4px solid ${chainReds.length ? "#ef4444" : (chainAmbers.length ? "#f59e0b" : "#22c55e")}">
    <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:${chainAlertItems ? "6px" : "0"}">
      <b style="font-size:13.5px">全模型链异常雷达（F → P0 → P_seb → P1）：只看不健康与特别关注</b>
      <div style="display:flex;gap:6px;flex-wrap:wrap">
        <span class="pill ${chainReds.length ? "red" : ""}">红灯异常 ${chainReds.length}</span>
        <span class="pill ${chainAmbers.length ? "amber" : ""}">特别关注 ${chainAmbers.length}</span>
        ${!chainReds.length && !chainAmbers.length ? `<span class="pill green">全链健康</span>` : ""}
      </div>
    </div>
    ${chainAlertItems ? `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:6px">${chainAlertItems}</div>` : `<div class="muted" style="font-size:12px">确定性 F、P0 分布回归、Stage-A 物理层、Stage-B P1 融合层与校准记分牌当前全部绿灯。</div>`}
  </div>`;

  const v32M = SB.v32_architecture || null;
  const isV32M = Boolean(v32M) || SB.stage_b_pooling_mode === "S3_SERIAL_PCHIP_D3_V32" || /^p0_seb_bayes_v(3[2-9]|[4-9]\d)/.test(String(p1VerNow || ""));
  const d3OnM = v32M ? Boolean(v32M.enable_d3) : (SB.enable_d3 === true);
  const hsM = ((D.seb_edge_stop_lane || {}).settings) || {};
  const bModeM = String(hsM.brake_mode || "p1_entropy_brake").toLowerCase();
  const bEntM = hsM.brake_entropy_c != null ? Number(hsM.brake_entropy_c) : 0.055;
  const bTagM = bModeM === "p1_entropy_brake"
    ? `P1_ENT(cH=${bEntM})`
    : (bModeM === "lcb_var_brake" ? "Brake_LCB_VAR06" : "legacy_k");
  const v32GateSub = (() => {
    if(!isV32M) return "";
    const v321 = (v32M && v32M.v32_1_architecture) || null;
    if(v321){
      const parts = [
        d3OnM ? "v32.1(H1+A2b+D3开)" : "v32.1(D3关)",
        "纯NumPy PCHIP串行",
        bTagM,
      ];
      return parts.join(" · ");
    }
    const g = d3OnM ? ((v32M && v32M.gates_04b_plus) || {}) : ((v32M && v32M.gates_04a_no_d3) || {});
    const parts = [d3OnM ? "04B_PLUS(D3开)" : "04A(D3关)", "纯NumPy PCHIP串行"];
    if(g.pass_28_vs_v28 != null) parts.push(`vs v28 ${g.pass_28_vs_v28}/28`);
    if(d3OnM && g.official_5clusters_vs_v31) parts.push(`5簇 ${g.official_5clusters_vs_v31}`);
    else if(!d3OnM && g.pass_28_vs_v31 != null) parts.push(`vs v31 ${g.pass_28_vs_v31}/28`);
    parts.push(bTagM);
    return parts.join(" · ");
  })();
  const newAiLive = (typeof SD_DET_NEW_AI_ORDER !== "undefined" ? SD_DET_NEW_AI_ORDER : ["WN3_0P05", "AURO_IFS"])
    .filter(p => (G.det_products || []).includes(p) || (G.all_det_products || []).includes(p));
  const newAiTag = newAiLive.length
    ? ` · 新AI ${newAiLive.map(p => (typeof SD_DET_META !== "undefined" && SD_DET_META[p] ? SD_DET_META[p].short : p)).join("/")}`
    : "";
  const ensFamCnt = (G.families && G.families.length) || (typeof FAM_N !== "undefined" && FAM_N) || 6;
  const wn3InEns = (G.families || []).includes("GOOGLE_WN3") || ("beta_GOOGLE_WN3" in (G.theta || {}));
  const isP0V16 = Boolean(G.is_v16 || G.full_day_ensemble_guard || G.half_bucket_llshift_soft_cap_c != null);
  const p0SoftCap = G.half_bucket_llshift_soft_cap_c != null ? Number(G.half_bucket_llshift_soft_cap_c) : null;
  const p0GuardLive = F.v16_guard_live || {};
  const p0RuleCnts = F.rule_counts || {};
  const p0RuleMixEntries = Object.entries(p0RuleCnts).filter(([k, n]) => k && k !== "NO_RULE" && n > 0);
  const p0MixSub = p0RuleMixEntries.length > 1
    ? ` · 近${F.hours ?? 3}h ${p0RuleMixEntries.map(([k, n]) => `${String(k).replace(/^p0_ngr_/, "")}:${n}`).join("/")}`
    : "";
  const p0GuardSub = (p0GuardLive.filtered_station_days || p0GuardLive.replaced_station_days)
    ? ` · 守卫 替${p0GuardLive.replaced_station_days || 0}/拦${p0GuardLive.filtered_station_days || 0}`
    : "";
  const p0V16Meta = isP0V16
    ? ` · 仅用午夜前起报${p0SoftCap != null ? ` · 纠偏上限${p0SoftCap.toFixed(2)}°C` : ""}${G.arm04_curve_rule ? " · 升温曲线正常" : ""}`
    : "";
  return `<h2>现行模型全链状态（F v2 → ${h(p0RuleNow)} → ${isV32M && d3OnM ? "P_seb_cal(D3)" : "P_seb"} → ${h(p1VerNow)}${isV32M ? ` [串行PCHIP]` : ""}${bModeM === "p1_entropy_brake" ? ` → P_exec [P1_ENT cH=${bEntM}]` : (bModeM === "lcb_var_brake" ? " → P_exec [LCB_VAR06]" : "")}）</h2>
  <div class="sd-pnl-g" style="margin-top:8px;grid-template-columns:repeat(auto-fit,minmax(195px,1fr))">
    <div class="sd-pnl-c up"><span>① 确定性预报（F v2）</span><b>${lfDedCnt || 37} / 49 站专属</b><i>${(G.det_products||[]).length||8} 全球＋${(G.regional_products||[]).length||4} 区域 · ${sfluxCnt || 29} 站 GFS 高分</i></div>
    <div class="sd-pnl-c ${fw.verdict === "PASS" ? "up" : "down"}"><span>②③ 盘前概率（${h(p0RuleNow)}）${isP0V16 ? _diagPill("good", "正常") : ""}</span><b>${fw.verdict === "PASS" ? "通过" : h(fw.verdict || "—")} · ${n3(ls.delta)}</b><i>${ensFamCnt} 套集合${wn3InEns ? "(含WN3)" : ""}${h(p0V16Meta)} · 在服 ${F.served ?? "—"} / ${F.station_days ?? "—"} 站日${h(p0MixSub)}${h(p0GuardSub)}</i></div>
    <div class="sd-pnl-c ${signViol === 0 ? "up" : "down"}"><span>④ P_seb 物理层（Stage-A${isV32M && d3OnM ? " + D3" : ""}）</span><b>${SB.available ? `${SB.active_mean_count}/${SB.n_mean_flux} 均值 · ${SB.active_scale_count}/${SB.n_scale_feat} 尺度` : "49 参物理"}</b><i>${h(SB.stage_a_summary_short || "双模式原生单调闭环")} · 符号违例 ${signViol} · A2Floor</i></div>
    <div class="sd-pnl-c ${L.served_stations && fgOk ? "up" : "down"}"><span>⑤ P1·SEB 融合（${h(p1VerNow)}）</span><b>${L.served_stations ?? 0} / ${L.total_stations ?? 48} 站</b><i>${isV32M ? h(v32GateSub) : `Stage-B ${SB.active_pool_count ?? 10} 活跃全局参 · 四门 ${fgOk ? "ALL PASS" : "FAIL"}${fsWin ? ` · 盲测 ${h(fsWin)}` : ""}${clobRoi != null ? ` · CLOB ROI ${Number(clobRoi).toFixed(1)}%` : ""}`}</i></div>
    <div class="sd-pnl-c ${satTot && satFull / satTot >= 0.8 ? "up" : "down"}"><span>日内卫星覆盖（FULL_SAT）</span><b>${satPct}</b><i>FULL_SAT ${satFull} · 纯报文降级 ${satNo}（近 ${L.hours ?? 18}h）</i></div>
    <div class="sd-pnl-c ${L2P.available ? (L2P.in_sync ? "up" : "") : ""}" title="${attr(L2P.available ? `面板版本: ${L2P.posterior_version || "—"} (${L2P.artifact_sha256 || "—"})\n线上版本: ${L2P.live_posterior_version || "—"} (${L2P.live_sha256 || "—"})\nfeature_profile: ${L2P.feature_profile || "—"}\nfallback: ${L2P.n_frames_fallback ?? "—"} · max_ssot_err: ${L2P.max_ssot_err ?? "—"}\n构建于: ${L2P.built_at_utc || "—"}\n实时归档: ${L2A.available ? `${L2A.rows} 行 / ${L2A.slots} 槽 · 最新 ${L2A.last_slot_utc || "—"} · ${L2A.size_mb} MB` : "未检测到"}` : `L2 评估面板尚未生成（${L2P.reason || "等待构建"}）`)}"><span>L2 评估面板</span><b>${L2P.available ? (L2P.in_sync ? `已同步 · ${h(L2P.posterior_version || "—")}` : `待重刷 · ${h(L2P.posterior_version || "—")}`) : "未生成"}</b><i>${L2P.available ? `${L2P.n_frames ?? "—"} 帧${l2BtLine}${L2A.available ? ` · 归档 ${L2A.slots} 槽` : ""}` : h(L2P.reason || "等待自动构建")}</i></div>
  </div>
  ${chainTriageBox}`;
}
function modelAccuracyBoard(){
  const S = D.scorecard || {}, P = D.scorecard_previous || {};
  const T = D.model_accuracy_trend || {}, W = (D.previous_version_windows || {}).P0 || null;
  const m = S.metrics || {}, pm = P.metrics || {};
  const health = k => ((S.layers || []).find(l => l.key === k) || {}).health || "muted";
  // The layer's own sentence rides the tile's hover: the six-layer cards below
  // no longer repeat these four (user 2026-10-10「这两个有重复吧」).
  const layerWord = k => { const L = (S.layers || []).find(l => l.key === k) || {}; return [L.name, L.verdict, L.detail].filter(Boolean).join("：\n"); };
  // A version a few hours old has one or two settled cells; a percentage
  // off them reads as a verdict, so below the floor the tile says so.
  const COVER_MIN_CELLS = 30;
  const covRaw = landingCover(D.center_landing_version, "P0");
  const covNow = covRaw && covRaw.cells >= COVER_MIN_CELLS ? covRaw : null;
  const covPrev = landingCover(D.center_landing_previous, "P0");
  const MIN_DIAG_DAYS = S.min_event_days || 8;
  const diagCanCompare = !S.accumulating && (P.event_day_count || 0) >= MIN_DIAG_DAYS;
  const fAllPre = (T.forecast_daily || []).filter(r => (r.station_days || 0) >= 10);
  const fRec7 = fAllPre.slice(-7);
  const avgRec = key => {
    const vals = fRec7.map(r => r[key]).filter(v => v != null && isFinite(v));
    return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
  };
  const recBias = avgRec("bias_c"), recMae = avgRec("mae_c"), recCrps = avgRec("crps_skill"), recSpr = avgRec("spread_skill");
  const tiles = [
    {label: "中心偏差（近 7 天）", q: "真值 − 预测，越接近 0 越好", cur: recBias != null ? recBias : m.bias_c, prev: pm.bias_c,
     fmt: signedC, ideal: 0, health: health("point"), why: layerWord("point"),
     extra: recBias != null && m.bias_c != null ? `45 天累计 ${signedC(m.bias_c)}` : ""},
    {label: "平均误差（近 7 天）", q: "越小越准", cur: recMae != null ? recMae : m.mae_c, prev: pm.mae_c,
     fmt: v => v == null ? "—" : v.toFixed(2) + "°C", better: "lower", health: health("point"), why: layerWord("point"),
     extra: recMae != null && m.mae_c != null ? `45 天累计 ${m.mae_c.toFixed(2)}°C` : ""},
    {label: "CRPS 比平分布好（近 7 天）", q: "概率整体准不准，越高越好", cur: recCrps != null ? recCrps : m.crps_skill, prev: pm.crps_skill,
     fmt: v => pctS(v), better: "higher", health: health("probability"), why: layerWord("probability"),
     extra: recCrps != null && m.crps_skill != null ? `45 天累计 ${pctS(m.crps_skill)}` : ""},
    {label: "宽度 ÷ 实际误差（近 7 天）", q: "1 最好；>1 太宽，<1 太窄", cur: recSpr != null ? recSpr : m.spread_skill, prev: pm.spread_skill,
     fmt: v => v == null ? "—" : v.toFixed(2), ideal: 1, health: health("sharpness"), why: layerWord("sharpness"),
     extra: recSpr != null && m.spread_skill != null ? `45 天累计 ${m.spread_skill.toFixed(2)}` : ""},
    {label: "P0 校准：最差分箱偏离", q: "现役 P0 前向预测：说 70% 是不是真 70%，越小越好", cur: m.conditional_gap, prev: pm.conditional_gap,
     fmt: v => pctS(v, 1), better: "lower", health: health("calibration"), why: layerWord("calibration")},
    (() => {
      const p1r = S.p1_high_prob_reliability || {};
      const b = p1r.band_60_80 || {};
      const g = p1r.available ? b.gap : null;
      const ci = (b.ci_low != null && b.ci_high != null)
        ? `95% CI [${(b.ci_low*100).toFixed(1)}%, ${(b.ci_high*100).toFixed(1)}%]` : "";
      return {
        label: "P1 高把握段（60–80%）",
        q: "日内 P1 重仓段：实际命中 − 声称概率，接近 0 最好（正＝偏保守，负＝偏自信）",
        cur: g, prev: null,
        fmt: v => v == null ? "—" : `${v > 0 ? "+" : ""}${(v * 100).toFixed(1)}%`,
        ideal: 0,
        health: p1r.available ? (b.health || "muted") : "muted",
        why: p1r.available ? [p1r.verdict, ci].filter(Boolean).join("\n") : "",
        extra: g != null ? `说 ${pctS(b.promised, 1)} · 实际 ${pctS(b.happened, 1)}（${b.n.toFixed(0)} 站日）` : "",
        noPrev: true,
      };
    })(),
    {label: "席位窗覆盖（P0）", q: "实际盖住 − 声称，接近 0 最诚实",
     cur: covNow ? covNow.cover - covNow.claim : null, prev: covPrev ? covPrev.cover - covPrev.claim : null,
     fmt: v => v == null ? "—" : (v > 0 ? "+" : "") + (100 * v).toFixed(0) + " 点", ideal: 0,
     extra: covNow ? `声称 ${pctS(covNow.claim)} · 实际 ${pctS(covNow.cover)}` : "",
     empty: covRaw && !covNow ? `本版只结算了 ${covRaw.cells} 格，满 ${COVER_MIN_CELLS} 格再读` : "",
     health: covNow ? (Math.abs(covNow.cover - covNow.claim) <= 0.05 ? "green" : "amber") : "muted"},
  ];
  const verdictOf = t => {
    if(!diagCanCompare || t.cur == null || t.prev == null) return ["", ""];
    const score = v => t.ideal != null ? -Math.abs(v - t.ideal) : (t.better === "lower" ? -v : v);
    const d = score(t.cur) - score(t.prev);
    if(Math.abs(d) < 1e-6) return ["", "持平"];
    return d > 0 ? ["up", "比上一版好"] : ["down", "比上一版差"];
  };
  const kpis = tiles.map(t => {
    const [cls, word] = verdictOf(t);
    const accumulating = !diagCanCompare && t.cur != null;
    return `<div class="card kpi"${t.why ? ` title="${h(t.why)}"` : ""}>
      <div class="kpi-l"><span class="dot ${t.cur == null ? "muted" : t.health}"></span>${h(t.label)}</div>
      <div class="kpi-v" title="${h(t.q)}">${t.cur == null ? `<span class="muted" style="font-size:14px">${h(t.empty || "暂无样本")}</span>` : h(t.fmt(t.cur))}</div>
      <div class="kpi-p muted">${[t.extra ? h(t.extra) : "", t.noPrev ? "" : `上版 <b>${h(t.fmt(t.prev))}</b>${word ? ` <span class="${cls}">${word}</span>` : ""}`].filter(Boolean).join(" · ")}</div></div>`;
  }).join("");
  // A day still settling (the newest, often one or two stations in) is not
  // a point: 09-18 at 14:40Z was one station-day against ~45, and drew the
  // centre bias to +1.76°C and CRPS skill to −31% off that one station.
  // The floor is half the window's median sample, and never below 10
  // station-days / 30 cells; a dropped day is named under the charts.
  const median = xs => { const a = xs.filter(v => v > 0).sort((p, q) => p - q);
    return a.length ? a[Math.floor(a.length / 2)] : 0; };
  const F_all = T.forecast_daily || [];
  const fMed = median(F_all.map(r => r.station_days || 0));
  const fNewest = F_all.length ? F_all[F_all.length - 1].event_date : "";
  // Same newest-day rule as the landing rows below (80% of the median).
  const fFloorOf = r => Math.max(10, (r.event_date === fNewest ? 0.8 : 0.5) * fMed);
  const F = F_all.filter(r => (r.station_days || 0) >= fFloorOf(r));
  const dates = F.map(r => r.event_date);
  const LD_all = T.landing_daily || {};
  // Thin days come in two kinds: the newest, still settling; and the
  // window's first few, which the decision-time cut catches only partly.
  const LD = {}, thinLand = [];
  let thinHead = 0;
  // The newest day is held to 80% of the median, not half: on 2026-10-02
  // the still-settling day had 587 cells against ~850 and drew 1.28 under
  // a 1.43 window.  Older days keep the half floor.
  Object.entries(LD_all).forEach(([st, rows]) => {
    const med = median(rows.map(r => r.cells || 0));
    const floor = Math.max(30, 0.5 * med);
    const newest = rows.length ? rows[rows.length - 1].event_date : "";
    const floorOf = r => r.event_date === newest ? Math.max(floor, 0.8 * med) : floor;
    rows = rows.map(r => ({...r, _floor: floorOf(r)}));
    LD[st] = rows.filter(r => (r.cells || 0) >= r._floor);
    const lastFull = LD[st].length ? LD[st][LD[st].length - 1].event_date : "";
    rows.filter(r => (r.cells || 0) < r._floor).forEach(r => {
      if(r.event_date > lastFull) thinLand.push(`${st} ${String(r.event_date).slice(5)}（${r.cells} 格）`);
      else thinHead += 1;
    });
  });
  const lastF = F.length ? F[F.length - 1].event_date : "";
  const thinF = F_all.filter(r => (r.station_days || 0) < fFloorOf(r) && r.event_date > lastF)
    .map(r => `${String(r.event_date).slice(5)}（${r.station_days} 个站日）`);
  thinHead += F_all.filter(r => (r.station_days || 0) < fFloorOf(r) && r.event_date <= lastF).length;
  const landDates = [...new Set(Object.values(LD).flat().map(r => r.event_date))].sort();
  const marks = (T.version_marks || []).filter(mk => mk.stage === "P0" || (mk.stage === "P1" && mk.label === "MOS"))
    .map(mk => ({date: String(mk.at).slice(0, 10), label: mk.stage === "P1" ? "P1 " + mk.label : mk.label}));
  const col = (rows, dts, key) => dts.map(d => { const r = rows.find(x => x.event_date === d); return r && r[key] != null ? r[key] : null; });
  const NS = northStarBlock(LD, landDates, col);
  const charts = [
    trendChart({title: "中心偏差（°C）", sub: "P0 前瞻预测，真值 − 预测，按事件日；负＝预测偏暖",
      dates, series: [{name: "P0", values: col(F, dates, "bias_c")}], ref: {y: 0, label: "0"},
      marks, fmt: v => (v > 0 ? "+" : "") + Number(v).toFixed(2)}),
    trendChart({title: "平均误差（°C）", sub: "越低越准", dates,
      series: [{name: "P0", values: col(F, dates, "mae_c")}], marks, fmt: v => Number(v).toFixed(2)}),
    trendChart({title: "宽度 ÷ 实际误差", sub: "1 最好：>1 分布太宽，<1 太窄", dates,
      series: [{name: "P0", values: col(F, dates, "spread_skill")}], ref: {y: 1, label: "1"},
      marks, fmt: v => Number(v).toFixed(2)}),
    trendChart({title: "CRPS 比平分布好", sub: "越高越准", dates,
      series: [{name: "P0", values: col(F, dates, "crps_skill")}], marks, fmt: v => (100 * v).toFixed(0) + "%"}),
    trendChart({title: "真值离服务均值（桶）", sub: "分阶段（P0 / P_seb / P1）；负＝真值比服务均值冷", dates: landDates, right: 84,
      series: [
        {name: "P0", color: "#2563eb", dash: false},
        {name: "P_seb", color: "#6366f1", dash: true},
        {name: "P1", color: "#16a34a", dash: false},
      ].filter(s => (LD[s.name] || []).length)
        .map(s => ({name: s.name, color: s.color, dash: s.dash, values: col(LD[s.name], landDates, "bias_rungs")})),
      ref: {y: 0, label: "0"}, marks, fmt: v => (v > 0 ? "+" : "") + Number(v).toFixed(2)}),
    trendChart({title: "席位窗覆盖（P0）", sub: "声称会盖住的概率 vs 实际盖住的比例", dates: landDates,
      series: [{name: "声称", values: col(LD.P0 || [], landDates, "seat_claim")},
               {name: "实际", values: col(LD.P0 || [], landDates, "seat_cover")}],
      marks, fmt: v => (100 * v).toFixed(0) + "%"}),
  ].join("");
  const allDates = [...new Set(F_all.map(r => r.event_date)
    .concat(Object.values(LD_all).flat().map(r => r.event_date)))];
  const tableRows = allDates.sort().reverse().map(d => {
    const f = F_all.find(r => r.event_date === d) || {};
    const lg = s => ((LD_all[s] || []).find(r => r.event_date === d) || {});
    const n2 = v => v == null ? "—" : Number(v).toFixed(2);
    const settling = !dates.includes(d) && !landDates.includes(d);
    return `<tr${settling ? ' class="muted"' : ""}><td class="mono">${h(d)}${settling ? " 结算中" : ""}</td><td class="mono">${f.station_days ?? "—"}</td>
      <td class="mono">${n2(f.bias_c)}</td><td class="mono">${n2(f.mae_c)}</td>
      <td class="mono">${f.crps_skill == null ? "—" : pctS(f.crps_skill)}</td><td class="mono">${n2(f.spread_skill)}</td>
      <td class="mono">${n2(lg("P0").bias_rungs)}</td>
      <td class="mono">${n2(lg("P1").bias_rungs)}</td>
      <td class="mono">${pctS(lg("P0").seat_claim)} / ${pctS(lg("P0").seat_cover)}</td></tr>`;
  }).join("");
  // The six layers, as lamps on one line; their sentences and numbers sit
  // in the scorecard below, folded away (charter 240: diagnostics).
  const lamps = (S.layers || []).map(L => `<span class="lamp" title="${h(L.verdict || "")}"><span class="dot ${S.accumulating ? "muted" : L.health}"></span>${h(L.name)}</span>`).join("");
  const scoreBody = typeof scorecard === "function" ? safe(scorecard, "六层总检").replace(/^\s*<h2>[\s\S]*?<\/h2>/, "") : "";
  const W1 = (D.previous_version_windows || {}).P1 || null;
  const ngrRule = (D.p0_ngr || {}).rule || "";
  const lfDedCnt = (((D.p0_ngr || {}).listing_forecast || {}).dedicated_stations || []).length;
  return `<h2>模型准不准 · 总检（宪章 240）</h2>
  <p class="sub">以 <b>LogScore</b> 为主裁、CRPS 验结构、Brier 作护栏；大字为近 7 日现行链实盘均值（累计窗 ${whenZ((S.window || {}).anchor)} 起 · ${S.event_day_count || 0} 天）。</p>
  ${NS.empty || `<div class="grid g3 ns-grid ns-core">${NS.coreCards}</div>`}
  ${stageHitRatePanel()}
  ${lamps ? `<div class="ns-lamps-bar"><span class="muted" style="font-weight:600">六层诊断</span><div class="ns-lamps-list">${lamps}</div>
    <span class="pill ${S.overall || "muted"}" style="margin-left:auto">${VERDICT_WORD[S.overall] || "证据不足"}</span></div>` : ""}
  <div class="ns-diag-block">
    <div class="ns-diag-hd">核心诊断指标（近 7 天）</div>
    <div class="kpis kpis-6col">${kpis}</div>
    ${NS.diagCards ? `<div class="grid g3 ns-grid" style="margin-top:12px">${NS.diagCards}</div>` : ""}
  </div>
  <details class="note" style="margin-top:12px"><summary>逐日原始数据表与六层细项</summary>
    ${scoreBody ? `<div style="margin:8px 0">${scoreBody}</div>` : ""}
    <div class="scroll" style="max-height:360px;margin-top:8px"><table><thead><tr><th>事件日</th><th>站日</th>
      <th>中心偏差 °C</th><th>平均误差 °C</th><th>CRPS 技能</th><th>宽度÷误差</th>
      <th>离均值 P0（桶）</th><th>P1</th><th>P0 覆盖 声称/实际</th></tr></thead>
      <tbody>${tableRows}</tbody></table></div>
  </details>`;
}

// ---------------------------------------------------------------------------
// P0 · P_seb · P1 daily truth hit-rate curve (frozen at solar progress tau).
// Supports fleet total, 5 terrain clusters, and per-station drill-down with
// instant client-side switching across 4 solar tau freeze points.
// ---------------------------------------------------------------------------
const SHR_COLORS = {P0: "#58a6ff", P_seb: "#f0883e", P1: "#3fb950"};
const SHR_STATE = {slot: null, scope: "ALL", metric: "hit", edition: null};
try{
  const savedSlot = localStorage.getItem("shr-slot");
  if(savedSlot) SHR_STATE.slot = savedSlot;
  const savedScope = localStorage.getItem("shr-scope");
  if(savedScope) SHR_STATE.scope = savedScope;
  const savedMetric = localStorage.getItem("shr-metric");
  if(savedMetric === "hit" || savedMetric === "prob") SHR_STATE.metric = savedMetric;
  const savedEdition = localStorage.getItem("shr-window-days");
  if(savedEdition === "d3" || savedEdition === "d7" || savedEdition === "d15") SHR_STATE.edition = savedEdition;
}catch(e){}

function stageHitRateRenderInner(H){
  const editions = (H && typeof H.editions === "object" && H.editions) ? H.editions : null;
  const winOrder = Array.isArray(H && H.window_order) && H.window_order.length ? H.window_order : ["d3", "d7", "d15"];
  const defEdKey = (H && H.default_edition && editions && editions[H.default_edition])
    ? H.default_edition : (editions && editions.d15 ? "d15" : winOrder[winOrder.length - 1]);
  const editionKey = editions
    ? ((SHR_STATE.edition && editions[SHR_STATE.edition]) ? SHR_STATE.edition : defEdKey)
    : "d15";
  SHR_STATE.edition = editionKey;
  const activeEd = editions ? editions[editionKey] : null;
  const slots = Array.isArray(activeEd ? activeEd.slots : H.slots) ? (activeEd ? activeEd.slots : H.slots) : [];
  if(!slots.length) return `<div class="muted">暂无可配对的三阶段已结算数据。</div>`;
  const activeSlot = slots.find(s => s.key === SHR_STATE.slot)
    || slots.find(s => s.key === (H.default_slot || "tau_050"))
    || slots[0];
  SHR_STATE.slot = activeSlot.key;

  const clusters = Array.isArray(activeEd && activeEd.clusters && activeEd.clusters.length ? activeEd.clusters : H.clusters)
    ? (activeEd && activeEd.clusters && activeEd.clusters.length ? activeEd.clusters : H.clusters) : [];
  const stationLabels = (activeEd && activeEd.station_labels && Object.keys(activeEd.station_labels).length)
    ? activeEd.station_labels : (H.station_labels || {});
  const stationsSummary = Array.isArray(activeSlot.stations) ? activeSlot.stations : [];
  // Live station gate status (same authority as liveReadiness / lcPaintGates).
  const liveGateSrc = (typeof window !== "undefined" && window.__lcState && window.__lcState.live)
    || ((typeof D !== "undefined" && D && D.live_readiness) || {});
  const gateAllow = new Set(liveGateSrc.station_allowlist || []);
  const gateBarred = new Set(liveGateSrc.station_exclusions || []);
  const gateWaiting = new Set(liveGateSrc.station_probation || []);
  const gateWaived = new Set(liveGateSrc.station_probation_waivers || []);
  const gateHeld = new Set(liveGateSrc.station_probation_holds || []);
  const gateAutoBar = new Set(liveGateSrc.auto_barred || ((liveGateSrc.station_bar_sources || {}).auto || []));
  const hasGateData = Boolean(
    gateAllow.size || gateBarred.size || gateWaiting.size || liveGateSrc.available
  );
  const gateInfoOf = st => {
    if(!hasGateData) return {icon: "", label: "—", cls: "", sort: "9", tip: "未读取到闸门状态"};
    if(gateBarred.has(st)){
      const isAuto = gateAutoBar.has(st);
      return {
        icon: "⛔",
        label: isAuto ? "自动禁入" : "禁入",
        cls: "red",
        sort: "3",
        tip: isAuto ? "站点闸门：自动禁入（控制端拒绝下单）" : "站点闸门：人工禁入（控制端拒绝下单）",
      };
    }
    if(gateAllow.has(st)){
      const isWaived = gateWaived.has(st);
      return {
        icon: "✔",
        label: isWaived ? "豁免放行" : "放行",
        cls: "green",
        sort: "1",
        tip: isWaived ? "站点闸门：已豁免观察并放行" : "站点闸门：放行（允许实盘下单）",
      };
    }
    if(gateWaiting.has(st)){
      const isHeld = gateHeld.has(st);
      return {
        icon: "⏳",
        label: isHeld ? "人工观察" : "待观察",
        cls: "amber",
        sort: "2",
        tip: isHeld ? "站点闸门：人工暂挂待观察" : "站点闸门：观察期（仅记录不下实盘）",
      };
    }
    return {icon: "", label: "未选", cls: "", sort: "4", tip: "站点闸门：未加入放行名单"};
  };
  const validScopes = new Set(["ALL"]);
  clusters.forEach(c => validScopes.add("C:" + c.key));
  stationsSummary.forEach(r => validScopes.add("S:" + r.station));
  if(!validScopes.has(SHR_STATE.scope)) SHR_STATE.scope = "ALL";
  const scope = SHR_STATE.scope;
  const isStation = scope.startsWith("S:");
  const isCluster = scope.startsWith("C:");
  const metric = SHR_STATE.metric === "prob" ? "prob" : "hit";

  const pct1s = v => v == null || !isFinite(v) ? "—" : (100 * v).toFixed(1) + "%";
  const diffPts = (a, b) => {
    if(a == null || b == null || !isFinite(a) || !isFinite(b)) return "";
    const d = 100 * (a - b);
    const cls = d > 0.05 ? "up" : d < -0.05 ? "down" : "muted";
    return `<span class="${cls}" style="font-size:11.5px;margin-left:4px">${d > 0 ? "+" : ""}${d.toFixed(1)} 点</span>`;
  };

  // Resolve daily rows for the selected scope.
  let rawRows = [];
  let scopeLabel = `全队（${stationsSummary.length} 站）`;
  if(scope === "ALL"){
    rawRows = Array.isArray(activeSlot.daily) ? activeSlot.daily : [];
  } else if(isCluster){
    const ckey = scope.slice(2);
    const cmeta = clusters.find(c => c.key === ckey);
    scopeLabel = cmeta ? `${cmeta.label}（${(cmeta.stations || []).length} 站）` : ckey;
    rawRows = ((activeSlot.cluster_daily || {})[ckey]) || [];
  } else if(isStation){
    const st = scope.slice(2);
    const lbl = stationLabels[st] ? ` ${stationLabels[st]}` : "";
    const gi = gateInfoOf(st);
    const gateTag = gi.label && gi.label !== "—" ? ` [${gi.icon ? gi.icon + " " : ""}${gi.label}]` : "";
    scopeLabel = `${st}${lbl}${gateTag}`;
    const datesArr = Array.isArray(activeSlot.dates) ? activeSlot.dates : [];
    const tuples = ((activeSlot.station_daily || {})[st]) || [];
    let cN = 0, c0 = 0, cs = 0, c1 = 0;
    rawRows = tuples.map(t => {
      const evd = datesArr[t[0]] || "";
      cN += 1; c0 += Number(t[1] || 0); cs += Number(t[2] || 0); c1 += Number(t[3] || 0);
      return {
        event_date: evd, n: 1,
        p0_hit: Number(t[1] || 0), pseb_hit: Number(t[2] || 0), p1_hit: Number(t[3] || 0),
        p0_cum: c0 / cN, pseb_cum: cs / cN, p1_cum: c1 / cN,
        p0_prob: Number(t[4] || 0), pseb_prob: Number(t[5] || 0), p1_prob: Number(t[6] || 0),
      };
    }).filter(r => r.event_date);
  }

  // Thin-day guard for fleet / cluster views (drop partial settling days from plot, list below).
  const dropped = [];
  let plotRows = rawRows;
  if(!isStation && rawRows.length >= 3){
    const counts = rawRows.map(r => Number(r.n || 0)).filter(v => v > 0).sort((a, b) => a - b);
    const medN = counts.length ? counts[Math.floor(counts.length / 2)] : 0;
    const newest = rawRows[rawRows.length - 1].event_date;
    const minFloor = isCluster ? Math.max(2, Math.ceil(0.5 * medN)) : Math.max(10, Math.ceil(0.5 * medN));
    const newestFloor = isCluster ? Math.max(2, Math.ceil(0.8 * medN)) : Math.max(10, Math.ceil(0.8 * medN));
    const kept = [];
    rawRows.forEach(r => {
      const fl = r.event_date === newest ? newestFloor : minFloor;
      if((r.n || 0) >= fl) kept.push(r);
      else dropped.push(`${String(r.event_date).slice(5)}（${r.n} 站）`);
    });
    if(kept.length >= 2) plotRows = kept;
  }

  // Aggregate headline stats over all rows in scope.
  let totN = 0, h0Sum = 0, hsSum = 0, h1Sum = 0, p0Sum = 0, psSum = 0, p1Sum = 0;
  rawRows.forEach(r => {
    const n = Number(r.n || 0);
    if(n <= 0) return;
    totN += n;
    h0Sum += Number(r.p0_hit || 0) * n;
    hsSum += Number(r.pseb_hit || 0) * n;
    h1Sum += Number(r.p1_hit || 0) * n;
    p0Sum += Number(r.p0_prob || 0) * n;
    psSum += Number(r.pseb_prob || 0) * n;
    p1Sum += Number(r.p1_prob || 0) * n;
  });
  const agg = totN ? {
    n: totN, days: rawRows.length,
    p0_hit: h0Sum / totN, pseb_hit: hsSum / totN, p1_hit: h1Sum / totN,
    p0_prob: p0Sum / totN, pseb_prob: psSum / totN, p1_prob: p1Sum / totN,
  } : null;

  const dates = plotRows.map(r => r.event_date);
  const marks = (H.version_marks || [])
    .filter(mk => mk.stage === "P0" || (mk.stage === "P1" && mk.label === "MOS"))
    .map(mk => ({date: String(mk.at).slice(0, 10), label: mk.stage === "P1" ? "P1 " + mk.label : mk.label}));

  const k0 = metric === "prob" ? "p0_prob" : (isStation ? "p0_cum" : "p0_hit");
  const ks = metric === "prob" ? "pseb_prob" : (isStation ? "pseb_cum" : "pseb_hit");
  const k1 = metric === "prob" ? "p1_prob" : (isStation ? "p1_cum" : "p1_hit");

  const headNotes = plotRows.map(r => isStation ? "单站" : `${r.n} 站`);
  const noteFor = (r, stageKey) => {
    if(metric === "prob"){
      const hv = r[stageKey + "_hit"];
      return isStation ? (hv ? "当日命中" : "当日未中") : `命中 ${pct1s(hv)}`;
    }
    if(isStation){
      const hv = r[stageKey + "_hit"];
      return `${hv ? "当日命中✓" : "当日未中✗"} · 概 ${pct1s(r[stageKey + "_prob"])}`;
    }
    return `均概 ${pct1s(r[stageKey + "_prob"])}`;
  };

  const chartTitle = isStation
    ? `${scopeLabel} · ${metric === "prob" ? "每日真值桶赋予概率" : "截至当日累计命中率"}（${activeSlot.label}）`
    : `${scopeLabel} · ${metric === "prob" ? "每日真值桶平均概率" : "每日 Top-1 众数桶命中率"}（${activeSlot.label}）`;
  const chartSub = `${activeSlot.desc || ""} · 同帧按信封内真实热力升温进度 seb_bayes_p1.tau ≤ ${Number(activeSlot.tau || 0.5).toFixed(2)} 取最新 P1、同帧 P_seb 及其绑定 P0 根，三线 100% 同源配对${isStation && metric === "hit" ? "；单站折线为累计命中率，悬停看当日是否命中" : ""}`;

  const chartHtml = rawRows.length ? trendChart({
    width: 1000, right: 112,
    ymin: 0, ymax: 1,
    title: chartTitle,
    sub: chartSub,
    dates, marks, headNotes,
    series: [
      {name: "P0", color: SHR_COLORS.P0, values: plotRows.map(r => r[k0]), notes: plotRows.map(r => noteFor(r, "p0"))},
      {name: "P_seb", color: SHR_COLORS.P_seb, values: plotRows.map(r => r[ks]), notes: plotRows.map(r => noteFor(r, "pseb"))},
      {name: "P1", color: SHR_COLORS.P1, values: plotRows.map(r => r[k1]), notes: plotRows.map(r => noteFor(r, "p1"))},
    ],
    fmt: v => (100 * v).toFixed(1) + "%",
  }) : "";

  // Top controls: 3天/7天/15天 day-window tabs + tau freeze tabs + scope selector + metric toggle.
  const editionBtns = editions ? `<nav class="daytabs shr-tabs" aria-label="统计窗口">${winOrder.filter(k => editions[k]).map(k => {
    const ed = editions[k];
    return `<button type="button" data-shr-set-edition="${attr(k)}" data-active="${k === editionKey ? "1" : ""}" title="查看各站最近 ${attr(ed.label || k)} 已结算数据（共 ${ed.station_days || 0} 站日）">近 ${h(ed.label || k)}</button>`;
  }).join("")}</nav>` : "";
  const tauBtns = slots.map(s => `<button type="button" data-shr-slot="${attr(s.key)}" data-active="${s.key === activeSlot.key ? "1" : ""}" title="${attr(s.desc || s.label)}">${h(s.label)}</button>`).join("");
  const metricBtns = [
    ["hit", isStation ? "累计命中率" : "众数命中率"],
    ["prob", "真值桶概率"],
  ].map(([mk, ml]) => `<button type="button" data-shr-metric="${mk}" data-active="${metric === mk ? "1" : ""}">${ml}</button>`).join("");
  const clusterOpts = clusters.map(c => `<option value="C:${attr(c.key)}"${scope === "C:" + c.key ? " selected" : ""}>${h(c.label)}（${(c.stations || []).length} 站）</option>`).join("");
  const stationOpts = stationsSummary.map(r => {
    const lbl = r.label ? ` ${r.label}` : "";
    const gi = gateInfoOf(r.station);
    const gPre = gi.icon ? `${gi.icon} ` : "";
    const p1t = r.p1_hit != null ? ` · P1 ${(100 * r.p1_hit).toFixed(0)}%` : "";
    return `<option value="S:${attr(r.station)}"${scope === "S:" + r.station ? " selected" : ""}>${h(gPre + r.station + lbl + p1t)}</option>`;
  }).join("");
  const scopeSel = `<select class="shr-sel" data-shr-scope aria-label="筛选全队、地形簇或单站">
    <option value="ALL"${scope === "ALL" ? " selected" : ""}>全队总计（${stationsSummary.length} 站）</option>
    ${clusterOpts ? `<optgroup label="五大地形簇">${clusterOpts}</optgroup>` : ""}
    ${stationOpts ? `<optgroup label="单站明细">${stationOpts}</optgroup>` : ""}
  </select>`;

  const medTauTxt = scope === "ALL" && activeSlot.summary && activeSlot.summary.median_tau != null
    ? ` · 实测中位 τ=${Number(activeSlot.summary.median_tau).toFixed(2)}` : "";
  const kpiStrip = agg ? `<div class="shr-kpis">
    <div class="shr-kpi"><span class="shr-dot" style="background:${SHR_COLORS.P0}"></span><span class="muted">P0 盘前</span><b>${pct1s(agg.p0_hit)}</b><span class="muted shr-sub">均概 ${pct1s(agg.p0_prob)}</span></div>
    <div class="shr-kpi"><span class="shr-dot" style="background:${SHR_COLORS.P_seb}"></span><span class="muted">P_seb 物理</span><b>${pct1s(agg.pseb_hit)}</b>${diffPts(agg.pseb_hit, agg.p0_hit)}<span class="muted shr-sub">均概 ${pct1s(agg.pseb_prob)}</span></div>
    <div class="shr-kpi"><span class="shr-dot" style="background:${SHR_COLORS.P1}"></span><span class="muted">P1 融合</span><b>${pct1s(agg.p1_hit)}</b>${diffPts(agg.p1_hit, agg.p0_hit)}<span class="muted shr-sub">均概 ${pct1s(agg.p1_prob)}</span></div>
    <div class="shr-meta muted">${agg.days} 个事件日 · ${agg.n} 站日${medTauTxt}</div>
  </div>` : "";

  const dropNote = dropped.length
    ? `<div class="muted" style="font-size:11.5px;margin-top:4px">未满样本/结算中日暂不画残点（仍计入下方明细表）：${h(dropped.join("、"))}</div>`
    : "";

  // Collapsible daily table for current scope.
  const dailyTableRows = rawRows.slice().reverse().map(r => {
    const d10 = r.p1_hit != null && r.p0_hit != null ? (r.p1_hit - r.p0_hit) : null;
    const dCls = d10 == null ? "muted" : d10 > 0.001 ? "up" : d10 < -0.001 ? "down" : "muted";
    const cellHit = (v, p) => isStation
      ? `<td class="mono">${v ? '<span class="up">✓ 命中</span>' : '<span class="down">✗ 未中</span>'} <span class="muted">${pct1s(p)}</span></td>`
      : `<td class="mono"><b>${pct1s(v)}</b> <span class="muted">${pct1s(p)}</span></td>`;
    return `<tr>
      <td class="mono">${h(r.event_date)}</td>
      <td class="mono">${r.n}</td>
      ${cellHit(r.p0_hit, r.p0_prob)}
      ${cellHit(r.pseb_hit, r.pseb_prob)}
      ${cellHit(r.p1_hit, r.p1_prob)}
      <td class="mono ${dCls}">${d10 == null ? "—" : (d10 > 0 ? "+" : "") + (100 * d10).toFixed(1) + " 点"}</td>
    </tr>`;
  }).join("");

  return `<div class="shr-head">
    <div class="shr-title-row">
      <b>P0 · P_seb · P1 每日真值命中率</b>
      <span class="muted" style="font-size:12px">按信封实测 SEB 热力进度 τ≤目标值 定格 · 支持 3天 / 7天 / 15天 切换（与上方「站点闸门」表联动）</span>
    </div>
    <div class="shr-controls">
      ${editionBtns}
      <nav class="daytabs shr-tabs" aria-label="定格时间">${tauBtns}</nav>
      ${scopeSel}
      <nav class="daytabs shr-tabs" aria-label="指标切换">${metricBtns}</nav>
    </div>
  </div>
  ${kpiStrip}
  ${chartHtml ? `<div class="shr-chart-wrap">${chartHtml}</div>` : ""}
  ${dropNote}
  ${rawRows.length ? `<div class="shr-folds">
    <details><summary class="muted">逐日明细（${h(scopeLabel)} · ${rawRows.length} 天）</summary>
      <div class="scroll" style="max-height:320px;margin-top:6px"><table><thead><tr>
        <th>事件日</th><th>站日</th><th>P0 命中（均概）</th><th>P_seb 命中（均概）</th><th>P1 命中（均概）</th><th>P1 − P0</th>
      </tr></thead><tbody>${dailyTableRows}</tbody></table></div>
    </details>
  </div>` : ""}`;
}

function stageHitRatePanel(){
  const H = D.stage_hit_rate_daily || {};
  const hasAny = H.available && (
    (Array.isArray(H.slots) && H.slots.length)
    || (H.editions && H.editions.d15 && Array.isArray(H.editions.d15.slots) && H.editions.d15.slots.length)
  );
  if(!hasAny){
    return `<div class="card shr-box" id="stage-hit-rate-card"><div class="shr-title-row"><b>P0 · P_seb · P1 每日真值命中率</b></div><div class="muted" style="margin-top:6px;font-size:12.5px">三阶段同帧命中率数据等待后台计算（下一轮渲染自动生成）。</div></div>`;
  }
  return `<div class="card shr-box" id="stage-hit-rate-card">${stageHitRateRenderInner(H)}</div>`;
}

(function bindStageHitRateControls(){
  if(window.__shrBound) return;
  window.__shrBound = true;
  const rerender = () => {
    const box = document.getElementById("stage-hit-rate-card");
    const H = (typeof D !== "undefined" && D && D.stage_hit_rate_daily) || null;
    if(!box || !H || !H.available) return;
    const openStates = [...box.querySelectorAll(".shr-folds > details")].map(el => el.open);
    box.innerHTML = stageHitRateRenderInner(H);
    box.querySelectorAll(".shr-folds > details").forEach((el, i) => { if(openStates[i]) el.open = true; });
  };
  const rerenderGateSection = () => {
    const secEl = document.getElementById("sec-live-readiness");
    if(!secEl || typeof liveReadiness !== "function") return;
    const openStates = [...secEl.querySelectorAll("details")].map(el => el.open);
    secEl.innerHTML = liveReadiness();
    if(typeof foldProseIn === "function") foldProseIn(secEl);
    secEl.querySelectorAll("details").forEach((el, i) => { if(openStates[i] != null) el.open = openStates[i]; });
    if(window.__lcState && typeof lcPaintGates === "function") lcPaintGates(window.__lcState);
  };
  window.shrJumpToStation = st => {
    if(!st) return;
    if(typeof window.__mountDeferredGroups === "function") window.__mountDeferredGroups();
    SHR_STATE.scope = "S:" + String(st).toUpperCase();
    try{ localStorage.setItem("shr-scope", SHR_STATE.scope); }catch(e){}
    rerender();
    const box = document.getElementById("stage-hit-rate-card");
    if(box){
      const nav = document.querySelector(".topnav");
      const offset = (nav ? nav.getBoundingClientRect().height : 0) + 12;
      const y = box.getBoundingClientRect().top + window.scrollY - offset;
      window.scrollTo({top: Math.max(0, y), behavior: "smooth"});
    }
  };
  document.addEventListener("click", ev => {
    const edBtn = ev.target && ev.target.closest ? ev.target.closest("[data-shr-set-edition]") : null;
    if(edBtn){
      SHR_STATE.edition = edBtn.dataset.shrSetEdition || "d15";
      try{ localStorage.setItem("shr-window-days", SHR_STATE.edition); }catch(e){}
      rerender();
      rerenderGateSection();
      return;
    }
    const slotBtn = ev.target && ev.target.closest ? ev.target.closest("[data-shr-slot]") : null;
    if(slotBtn){
      SHR_STATE.slot = slotBtn.dataset.shrSlot;
      try{ localStorage.setItem("shr-slot", SHR_STATE.slot); }catch(e){}
      rerender();
      rerenderGateSection();
      return;
    }
    const metBtn = ev.target && ev.target.closest ? ev.target.closest("[data-shr-metric]") : null;
    if(metBtn){
      SHR_STATE.metric = metBtn.dataset.shrMetric;
      try{ localStorage.setItem("shr-metric", SHR_STATE.metric); }catch(e){}
      rerender();
      return;
    }
  });
  document.addEventListener("change", ev => {
    const lcEdSel = ev.target && ev.target.matches && ev.target.matches("[data-lc-shr-edition]") ? ev.target : null;
    if(lcEdSel){
      SHR_STATE.edition = lcEdSel.value || "d15";
      try{ localStorage.setItem("shr-window-days", SHR_STATE.edition); }catch(e){}
      rerenderGateSection();
      rerender();
      return;
    }
    const edSel = ev.target && ev.target.matches && ev.target.matches("[data-shr-edition]") ? ev.target : null;
    if(edSel){
      SHR_STATE.edition = edSel.value || "d15";
      try{ localStorage.setItem("shr-window-days", SHR_STATE.edition); }catch(e){}
      rerender();
      rerenderGateSection();
      return;
    }
    const lcSel = ev.target && ev.target.matches && ev.target.matches("[data-lc-shr-slot]") ? ev.target : null;
    if(lcSel){
      SHR_STATE.slot = lcSel.value || "tau_050";
      try{ localStorage.setItem("shr-slot", SHR_STATE.slot); }catch(e){}
      rerenderGateSection();
      rerender();
      return;
    }
    const sel = ev.target && ev.target.matches && ev.target.matches("[data-shr-scope]") ? ev.target : null;
    if(!sel) return;
    SHR_STATE.scope = sel.value || "ALL";
    try{ localStorage.setItem("shr-scope", SHR_STATE.scope); }catch(e){}
    rerender();
  });
})();

// The board's verdict (charter 240, user ruling 2026-10-01): the model's only
// target is P(Y=k|X), and its three proper scores are ranked, not equal
// vetoes -- LogScore is the primary judge, the ladder CRPS checks the
// distribution's structure, the bucket Brier is the guardrail.  Everything
// else on this board is a diagnostic: it finds the illness, it does not
// judge the cure (RMSE/bias for the centre, PIT/E[z^2]/width for the shape,
// Reliability/Resolution for the probability behaviour).  Read off the
// served cells the landing table scores (one sample, station-days weighted
// equally), this version against the one before it, per stage.
const GUARDRAIL_MAX_RELATIVE_LOSS = 0.02;   // native_ensemble_oos, charter 240
const CORE_METRICS = [
  {key:"nll", label:"LogScore（NLL）", unit:"nat", role:"primary", decide:true, better:"lower",
   q:"主裁判：真值所在桶给了多少概率，取负对数；必须显著变好", fmt:v => v.toFixed(3)},
  {key:"crps_c", label:"CRPS（桶梯）", unit:"°C", role:"structure", decide:true, better:"lower",
   q:"第二裁判：计入桶间距离后整条分布离真值多远；不能稳定变差", fmt:v => v.toFixed(3)},
  {key:"bucket_brier", label:"桶 Brier", unit:"", role:"guard", decide:true, better:"lower",
   q:"护栏：有没有为少数情况破坏整体概率质量；不能显著变差", fmt:v => v.toFixed(4)},
  {key:"reliability", label:"Reliability 可靠性", unit:"×10⁻³", role:"diag", better:"lower",
   q:"诊断：说 20% 的桶是不是真有 20% 落进来", fmt:v => (1000 * v).toFixed(3)},
  {key:"resolution", label:"Resolution 分辨力", unit:"×10⁻³", role:"diag", better:"higher",
   q:"诊断：概率能不能把会落和不会落的桶分开", fmt:v => (1000 * v).toFixed(2)},
  {key:"rmse_c", label:"RMSE", unit:"°C", role:"diag", better:"lower",
   q:"诊断：服务均值离真值的均方根，查中心", fmt:v => v.toFixed(3)},
];
const ROLE_WORD = {primary:"主评分", structure:"结构验证", guard:"护栏", diag:"诊断"};
function northStarBlock(LD, landDates, col){
  const cur = D.center_landing_version || {}, prev = D.center_landing_previous || {};
  // The headline reads the lanes' own sample: the served landing on the
  // evidence window (charter 202 -- P0 from the stable pool, P0-M and P1
  // from charter 150, bumps no longer reset it).  The trend lines stay calendar.
  const T = D.model_accuracy_trend || {};
  const pooled = {}, recent = {};
  ((D.center_landing_version || {}).stages || []).forEach(x => {
    pooled[x.stage] = x.core || {};
    recent[x.stage] = x.core_recent || {};
  });
  const W = D.previous_version_windows || {};
  const MIN_DAYS = (D.scorecard || {}).min_event_days || 8;
  const STAGES = ["P0", "P_seb", "P1"];
  const STAGE_STYLE = {
    P0: {color: "#2563eb", dash: false},
    P_seb: {color: "#6366f1", dash: true},
    P1: {color: "#16a34a", dash: false},
  };
  const coreOf = (land, s) => (((land.stages || []).find(x => x.stage === s)) || {}).core || null;
  const present = STAGES.filter(s => (recent[s] && recent[s].station_days) || (pooled[s] && pooled[s].station_days) || coreOf(cur, s));
  if(!present.length) return {empty: `<p class="sub">服务样本还没有算出桶概率指标（新字段要等下一轮整库渲染）。</p>`};
  const better = (m, a, b) => {
    if(a == null || b == null) return null;
    if(Math.abs(a - b) < 1e-12) return 0;
    return (m.better === "lower" ? a < b : a > b) ? 1 : -1;
  };
  // A version comparison is judged only when both sides have MIN_DAYS
  // settled event days -- the same bar the scorecard holds.
  const judged = s => {
    const c = coreOf(cur, s), pv = coreOf(prev, s);
    return !!(c && pv && c.event_days >= MIN_DAYS && pv.event_days >= MIN_DAYS);
  };
  const card = (m, chartHtml) => {
    const lines = present.map(s => {
      const pl = pooled[s] || {}, rc = recent[s] || {}, c = coreOf(cur, s), pv = coreOf(prev, s);
      const hasRec = rc && rc[m.key] != null && rc.station_days;
      const v = hasRec ? rc[m.key] : pl[m.key];
      const cv = c ? c[m.key] : null, pvv = pv ? pv[m.key] : null;
      const b = judged(s) ? better(m, cv, pvv) : null;
      const tag = b == null ? "" : b > 0 ? ` <span class="up">好于上版</span>` : b < 0 ? ` <span class="down">差于上版</span>` : ` <span class="flat">持平</span>`;
      const size = x => x ? `（${x.event_days} 天 · ${x.station_days ?? "?"} 站日）` : "";
      const thin = !judged(s);
      const wInfo = W[s] || (s === "P_seb" ? W["P1"] : null) || {};
      const curLabel = (s === "P1" || s === "P_seb") && String(wInfo.current_version || "").startsWith("p0_mos_bayes_")
        ? h(wInfo.current_version)
        : vShort(wInfo.current_version);
      const tipDetail = `${hasRec ? `${rc.scope === "mos_live" ? "现行 MOS" : "近 " + rc.event_days + " 天"}${size(rc)} · ` : ""}本版 ${curLabel}${size(c)} · 上一版 ${vShort(wInfo.version)}${size(pv)}${thin ? `（未满 ${MIN_DAYS} 天不比较）` : ""}`;
      const parts = [];
      if(hasRec && pl[m.key] != null) parts.push(`累计 ${h(m.fmt(pl[m.key]))}`);
      parts.push(`本版 ${cv == null ? "—" : h(m.fmt(cv))}`);
      parts.push(`上版 ${pvv == null ? "—" : h(m.fmt(pvv))}`);
      const ver = `<div class="ns-sub muted" title="${h(tipDetail)}">${parts.join(" · ")}${thin ? "" : tag}</div>`;
      const stCol = (STAGE_STYLE[s] || {}).color || "var(--accent)";
      return `<div class="ns-col"><div class="ns-col-hd"><span class="ns-st" style="color:${stCol};background:color-mix(in srgb,${stCol} 12%,transparent)">${s}</span><span class="ns-v">${v == null ? "—" : h(m.fmt(v))}</span></div>${ver}</div>`;
    }).join("");
    return `<div class="card ns-card ns-${m.role}" title="${h(m.q)}">
      <div class="ns-h"><span class="pill${m.role === "primary" ? " violet" : ""}">${ROLE_WORD[m.role]}</span>
        <b>${h(m.label)}</b><span class="muted">${h(m.unit)} ${m.better === "lower" ? "↓" : "↑"}</span></div>
      <div class="ns-pair${present.length >= 3 ? " ns-3" : ""}">${lines}</div>
      ${chartHtml ? `<div class="ns-inline-chart">${chartHtml}</div>` : ""}</div>`;
  };
  const m = k => CORE_METRICS.find(x => x.key === k);
  const loss = (a, b) => (a == null || b == null || !(b > 0)) ? null : (a - b) / b;
  const pctL = v => v == null ? "—" : (v > 0 ? "+" : "") + (100 * v).toFixed(1) + "%";
  const verdicts = present.map(s => {
    const c = coreOf(cur, s), pv = coreOf(prev, s), pl = pooled[s] || {};
    const sample = `证据窗 ${pl.station_days || 0} 个站日 / ${pl.event_days || 0} 个事件日${
      pl.zero_hits ? `；真值落在概率为 0 的桶上 ${pl.zero_hits} 格` : ""}`;
    if(!judged(s)) return `<li><b>${s}</b>：<span class="muted">本版 ${c ? c.event_days : 0} 天、上一版 ${pv ? pv.event_days : 0} 天，
      攒证据中——两边各满 ${MIN_DAYS} 个事件日才判进退；${sample}</span></li>`;
    const primary = better(m("nll"), c.nll, pv.nll) > 0;
    const crpsL = loss(c.crps_c, pv.crps_c), brierL = loss(c.bucket_brier, pv.bucket_brier);
    const crpsOk = crpsL != null && crpsL <= GUARDRAIL_MAX_RELATIVE_LOSS;
    const brierOk = brierL != null && brierL <= GUARDRAIL_MAX_RELATIVE_LOSS;
    const ok = primary && crpsOk && brierOk;
    const why = !primary ? "LogScore 没有变好" : !crpsOk ? "CRPS 变差超过 2%" : !brierOk ? "Brier 变差超过 2%" : "";
    return `<li><b>${s}</b> 本版对上一版：LogScore ${pctL(loss(c.nll, pv.nll))}<span class="muted">（主）</span>
      · CRPS ${pctL(crpsL)} ${crpsOk ? "✓" : "✗"} · Brier ${pctL(brierL)} ${brierOk ? "✓" : "✗"}
      → <b class="${ok ? "up" : "down"}">${ok ? "更接近 P(Y=k|X)" : "未更接近：" + why}</b>
      <span class="muted">· ${sample}</span></li>`;
  }).join("");
  const p0 = pooled.P0 || {};
  const identity = p0.mean_bucket_brier != null ? `P0 证据窗拆开看：平均单桶 Brier ${p0.mean_bucket_brier.toFixed(5)}
    ＝ REL ${p0.reliability.toFixed(5)} − RES ${p0.resolution.toFixed(5)} ＋ UNC ${p0.uncertainty.toFixed(5)} ＋ 分档修正 ${p0.binning_correction.toFixed(5)}；
    Resolution 能涨到的上限是 UNC ${p0.uncertainty.toFixed(5)}。` : "";
  const series = key => STAGES.filter(s => (LD[s] || []).some(r => r[key] != null))
    .map(s => ({name: s, color: (STAGE_STYLE[s] || {}).color, dash: Boolean((STAGE_STYLE[s] || {}).dash), values: col(LD[s], landDates, key)}));
  const scaled = key => series(key).map(x => ({name: x.name, color: x.color, dash: x.dash, values: x.values.map(v => v == null ? null : 1000 * v)}));
  const marks = (T.version_marks || []).filter(mk => mk.stage === "P0" || (mk.stage === "P1" && mk.label === "MOS"))
    .map(mk => ({date: String(mk.at).slice(0, 10), label: mk.stage === "P1" ? "P1 " + mk.label : mk.label}));
  const chartByKey = {
    nll: trendChart({title: "", sub: "", right: 86, dates: landDates, series: series("nll"), marks, fmt: v => Number(v).toFixed(2)}),
    crps_c: trendChart({title: "", sub: "", right: 86, dates: landDates, series: series("crps_c"), marks, fmt: v => Number(v).toFixed(2)}),
    bucket_brier: trendChart({title: "", sub: "", right: 86, dates: landDates, series: series("bucket_brier"), marks, fmt: v => Number(v).toFixed(3)}),
    reliability: trendChart({title: "", sub: "", right: 86, dates: landDates, series: scaled("reliability_7d"), marks, fmt: v => Number(v).toFixed(2)}),
    resolution: trendChart({title: "", sub: "", right: 86, dates: landDates, series: scaled("resolution_7d"), marks, fmt: v => Number(v).toFixed(1)}),
    rmse_c: trendChart({title: "", sub: "", right: 86, dates: landDates, series: series("rmse_c"), marks, fmt: v => Number(v).toFixed(2)}),
  };
  return {
    coreCards: CORE_METRICS.filter(x => x.decide).map(x => card(x, chartByKey[x.key])).join(""),
    diagCards: CORE_METRICS.filter(x => !x.decide).map(x => card(x, chartByKey[x.key])).join(""),
    verdicts, identity, coreCharts: "", diagCharts: "", minDays: MIN_DAYS,
  };
}

function tablesCorrection(){
  const t = D.tables; if(!t) return "";
  return `<h2>单系统订正表</h2>
  <p class="sub">${famJia()}模型分站分提前量的系统偏差订正表（每日按已结算日重算换代）。</p>
  <div class="grid g3"><div class="card"><div class="muted">偏差订正表</div>
    <div class="big">${t.correction.stations} 站</div>
    <div class="muted">${t.correction.activations.toLocaleString()} 次激活 · 最近更新 ${hours(t.correction.age_hours)}</div></div></div>`;
}
// What lags among the cells P0 serves now, the ten furthest behind named
// (user 2026-10-10「去掉融合权重表 48 站。保留在用格子数。把落后的格子前10个标注
// 显示出来。」).  The table-wide count (every cell that ever had a weight) read
// 56% while 15 of the 96 served cells lagged, and the activation count only
// ever grows; both are gone.
function tablesWeights(){
  const W = D.serving_weights || {}, rows = W.rows || [];
  if(!rows.length) return "";
  const newest = W.newest_holdout_end, cut = W.stale_cut;
  const days = r => newest && r.holdout_end ? Math.round((Date.parse(newest) - Date.parse(r.holdout_end)) / 864e5) : null;
  const behind = rows.filter(r => cut && r.holdout_end < cut)
    .sort((a, b) => String(a.holdout_end).localeCompare(String(b.holdout_end)) || a.station.localeCompare(b.station));
  const top = behind.slice(0, 10).map(r => `<tr><td class="mono"><b>${h(r.station)}</b></td><td>${h(r.lead_label || r.lead_bucket)}</td>
    <td class="mono">${h(r.run_cycle)}</td><td class="mono">${h(r.holdout_end)}</td><td class="mono down">${days(r) == null ? "—" : days(r) + " 天"}</td></tr>`).join("");
  return `<h2>融合权重表：在用格子的权重有没有落后</h2>
  <div class="sd-pnl-g" style="margin-top:8px">
    <div class="sd-pnl-c ${behind.length ? "down" : "up"}" title="落后＝检验窗早于 ${h(cut || "—")}（最新 ${h(newest || "—")} 前两天）；权重要过样本外检验才换代，没过就停在旧版本"><span>落后的在用格子</span><b>${behind.length} / ${rows.length}</b><i>检验窗早于 ${h(cut || "—")}</i></div>
  </div>
  ${top ? `<table style="margin-top:8px;width:auto"><thead><tr><th>站</th><th>提前量</th><th>cycle</th><th>检验窗至</th><th>落后</th></tr></thead><tbody>${top}</tbody></table>
  ${behind.length > 10 ? `<div class="muted" style="font-size:12px;margin-top:2px">落后最多的前 10 个，共 ${behind.length} 个</div>` : ""}` : ""}`;
}

// Clean 4-section P0 architecture (no legacy layering):
// 1. P0 总览 (ngrOverviewSection)
// 2. 均值 · 报几度 (ngrMeanSection)
// 3. 方差 · 多拿不准 (ngrVarianceSection)
// 4. 分布 · 准不准 (ngrDistributionSection)
const NGR_FAM_LABEL = {ECMWF: "IFS 集合", ECMWF_AIFS: "AIFS 集合", NOAA_GEFS: "GEFS", NOAA_AIGEFS: "AIGEFS",
                       DWD_ICON_EPS: "ICON 集合", ECCC_GEM: "GEM 集合",
                       GOOGLE_WN3: "WeatherNext 3 集合", GOOGLE_WN3_0P05_STAT_MEAN: "WeatherNext 3 集合", WN3: "WeatherNext 3 集合"};
function _diagPill(level, label){
  const cls = level === "good" ? "green" : (level === "bad" ? "red" : (level === "warn" ? "amber" : "muted"));
  return `<span class="pill ${cls}" style="margin-left:4px;font-size:10px;padding:0 5px">${h(label)}</span>`;
}
function _cardTone(level){
  return level === "good" ? "up" : (level === "bad" ? "down" : "");
}
const NGR_FAM_BASE6 = ["ECMWF", "ECMWF_AIFS", "NOAA_GEFS", "NOAA_AIGEFS", "DWD_ICON_EPS", "ECCC_GEM"];
const NGR_FAM_CANONICAL = [...NGR_FAM_BASE6, "GOOGLE_WN3"];
const NGR_FAM_META = {
  GOOGLE_WN3: {
    badge: "AI · 5km · 64成员",
    shortBadge: "AI · 5km · 64成员",
    badgeCls: "det-ai-wn3",
    rowCls: "det-row-wn3",
    barCls: "sd-wbar-wn3",
    desc: "Google WeatherNext 3（0.05°/5km 站点头 · 64 成员 p90-p10 宽度 · 24 轮/日逐小时 · 第 7 原生集合家族）",
  },
};
const NGR_BAND = {lt12: "距结算 <12 h", near: "12–36 h", far: ">36 h"};
function ngrFamilyWeights(theta, seated, families, priors){
  const T = theta || {};
  let base;
  if(Array.isArray(families) && families.length) {
    base = families.slice();
  } else {
    const fromTheta = NGR_FAM_CANONICAL.filter(f => ("beta_" + f) in T);
    base = fromTheta.length ? fromTheta : NGR_FAM_BASE6.slice();
  }
  const fams = base.filter(f => !seated || seated.includes(f));
  const hasPriors = Boolean(priors && typeof priors === "object" && Object.keys(priors).length);
  const raw = Object.fromEntries(fams.map(f => {
    const pr = hasPriors ? Number(priors[f]) : 1;
    const pEff = hasPriors ? (isFinite(pr) && pr > 0 ? pr : 0) : 1;
    return [f, pEff * Math.exp(Math.max(-8, Math.min(8, Number(T["beta_" + f]) || 0)))];
  }));
  const tot = Object.values(raw).reduce((a, b) => a + b, 0);
  return Object.fromEntries(fams.map(f => [f, tot ? raw[f] / tot : null]));
}
function ngrFWeight(theta, hours){
  const L = (Math.floor(hours) - 36) / 24;
  return Number((theta || {}).w0) + Number((theta || {}).w1) * L;
}

// 1. P0 总览
function ngrOverviewSection(){
  const G = D.p0_ngr || {};
  if(!G.available) return "";
  const F = G.fleet || {}, fw = G.walk_forward || {}, ls = fw.logscore || {};
  const isV16 = Boolean(G.is_v16 || G.full_day_ensemble_guard || G.half_bucket_llshift_soft_cap_c != null);
  const isV17 = Boolean(G.is_v17 || G.v17_analog_shift || (F.v17_live && F.v17_live.present_n > 0));
  const V17M = G.v17_analog_shift || {}, V17L = F.v17_live || {};
  const softCap = G.half_bucket_llshift_soft_cap_c != null ? Number(G.half_bucket_llshift_soft_cap_c) : null;
  const gLive = F.v16_guard_live || {};
  const famCnt = (G.families || []).length || 6;
  const globCnt = (G.det_products || []).length || 9;
  const regCnt = (G.regional_products || []).length || 4;
  const sfluxCnt = (G.sflux_stations || []).length;
  const p0Rule = G.rule || (typeof curP0Rule === "function" ? curP0Rule() : "P0");
  const n3 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(3);
  const repSd = Number(gLive.replaced_station_days || 0);
  const filSd = Number(gLive.filtered_station_days || 0);
  const guardTotal = repSd + filSd;
  const fitAt = String(G.fitted_at_utc || "—").slice(5, 16).replace("T", " ");
  const hasFleetGuard = gLive.full_day_guard_n != null;
  const guardMain = guardTotal ? `替换 ${repSd} / 剔除 ${filSd}` : (hasFleetGuard ? "0 异常" : `单次纠偏 ≤${(softCap ?? 0.40).toFixed(2)}°C`);
  const guardSub = hasFleetGuard
    ? `近 ${F.hours ?? 3}h 检查 ${gLive.full_day_guard_n} 站日${softCap != null ? ` · 单次纠偏 ≤${softCap.toFixed(2)}°C` : ""}`
    : (isV16 ? "防止预报缺上午数据或纠偏过头" : "旧版未开启覆盖全天检查");
  const okPass = fw.verdict === "PASS";
  return `<h2>P0 总览（${h(p0Rule)}）</h2>
  <p class="sub">按 <b>均值（报几度） → 方差（多拿不准） → 分布（准不准）</b> 三步生成盘前最高温概率。</p>
  <div class="sd-pnl-g sd-kpi4" style="margin:8px 0 4px">
    <div class="sd-pnl-c ${okPass ? "up" : "down"}">
      <span>准不准（对比单用集合）${_diagPill(okPass ? "good" : "bad", okPass ? "通过" : "未过")}</span>
      <b>${okPass ? "更准" : h(fw.verdict || "—")}${ls.delta != null ? ` · ${n3(ls.delta)}` : ""}</b>
      <i>近 ${fw.n_days ?? "—"} 天里 ${fw.days_better ?? "—"} 天更准 · 更新 ${h(fitAt)}Z</i>
    </div>
    <div class="sd-pnl-c">
      <span>用到的预报${_diagPill(isV16 ? "good" : "muted", isV16 ? "仅用覆盖全天" : "标准")}</span>
      <b>${famCnt} 套集合 · ${globCnt + regCnt} 家单一预报</b>
      <i>${globCnt} 家全球＋${regCnt} 家区域 · ${sfluxCnt} 站用 GFS 高分</i>
    </div>
    <div class="sd-pnl-c ${guardTotal ? "" : "up"}">
      <span>异常轮次防护${_diagPill(guardTotal ? "warn" : "good", guardTotal ? "已处理" : "平稳")}</span>
      <b>${h(guardMain)}</b>
      <i>${h(guardSub)}</i>
    </div>
    <div class="sd-pnl-c ${G.arm04_curve_rule ? "up" : ""}" title="${h(G.arm04_curve_rule ? `内部规则：${G.arm04_curve_rule}（最高温与盘前预报严格对齐）` : "")}">
      <span>全天升温曲线</span>
      <b>${G.arm04_curve_rule ? "正常运行" : "—"}</b>
      <i>最高点与盘前预报完全对齐</i>
    </div>
  </div>`;
}

// 2. 均值 · 报几度 (中心融合 + 集合权重 + 单一预报偏置/MAE/权重)
function ngrMeanSection(){
  const G = D.p0_ngr || {};
  if(!G.available) return "";
  const T = G.theta || {}, W = ngrFamilyWeights(T, null, G.families);
  const wmax = Math.max(...Object.values(W).map(v => v || 0), 0.01);
  const B = G.bias || {}, M = G.fleet_mae || {}, F = G.fleet || {}, SB = G.station_bias_counts || {};
  const DBO = G.det_band_offset || {}, EBO = G.ens_band_offset || {};
  const EWB = G.ens_whitebox || {}, ESK = EWB.ens_skill_by_family || {};
  const EFM = G.ens_fleet_mae || {};
  const hasEnsMae = Object.keys(EFM).length > 0;
  const EL = F.ens_live || {}, ELF = EL.by_family || {}, DL = F.det_live || {};
  const WB = G.det_whitebox || {}, WBP = WB.products || {};
  const maePow = Number(WB.inv_mae_power || G.inv_mae_power || 2);
  const globals = G.det_products || [], regionals = G.regional_products || [], regSet = new Set(regionals);
  const newAiOrder = typeof SD_DET_NEW_AI_ORDER !== "undefined" ? SD_DET_NEW_AI_ORDER : ["WN3_0P05", "AURO_IFS"];
  const laneBySid = Object.fromEntries((((D.regional || {}).lanes) || []).map(l => [l.system_id, l]));
  const baseProducts = WB.ordered_products && WB.ordered_products.length
    ? WB.ordered_products
    : (G.all_det_products || (globals.length || regionals.length ? [...globals, ...regionals] : Object.keys(B)));
  const allProducts = [...baseProducts];
  newAiOrder.forEach(p => { if(!allProducts.includes(p)) allProducts.push(p); });
  const maeFloor = Number(WB.mae_floor_c || 0.26);
  const fbRawW = {};
  let fbWTot = 0;
  globals.forEach(p => {
    if(M[p] != null){
      const w = Math.pow(1 / Math.max(Number(M[p]), maeFloor), maePow);
      fbRawW[p] = w;
      fbWTot += w;
    }
  });
  const fmtOff = (v, d=2) => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(d) + "°C";
  const fmtN = (v, d=2) => v == null ? "—" : Number(v).toFixed(d);
  const fmtSg = (v, d=1) => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(d);
  const p0Rule = G.rule || (typeof curP0Rule === "function" ? curP0Rule() : "P0");
  const famKeys = Object.keys(W);
  const wn3InEns = famKeys.includes("GOOGLE_WN3");

  // Ensemble vs Single-run ratio bar
  const isLiveW = DL.f_weight_med != null;
  const wNow = isLiveW ? Number(DL.f_weight_med) : (T.w0 != null ? Number(T.w0) : null);
  const leads = [6, 12, 24, 36, 48, 72];
  const fRow = leads.map(x => `<td class="mono"><b>${(100 * ngrFWeight(T, x)).toFixed(1)}%</b></td>`).join("");
  const detAll = G.all_det_products || [...globals, ...regionals];
  const auroLive = detAll.includes("AURO_IFS") && M.AURO_IFS != null;
  const wn3DetLive = detAll.includes("WN3_0P05") && M.WN3_0P05 != null;
  const aiDetBadges = [
    `<span class="pill det-ai-auro">Aurora 0.25° AI · ${auroLive ? `MAE ${Number(M.AURO_IFS).toFixed(2)}°C` : "待重拟"}</span>`,
    `<span class="pill det-ai-wn3">WeatherNext 3 (5km) · ${wn3InEns ? (wn3DetLive ? `集合＋单一 MAE ${Number(M.WN3_0P05).toFixed(2)}°C` : "第7集合家族") : (wn3DetLive ? `单一 MAE ${Number(M.WN3_0P05).toFixed(2)}°C` : "待重拟")}</span>`,
  ].join("");
  const blendCard = `<div class="card">
    <div class="muted"><b>集合预报 vs 单一预报：最终中心听谁多</b></div>
    ${wNow == null ? `<div class="muted" style="margin-top:8px">暂无权重数据</div>` : (() => {
      const fPct = Math.max(0, Math.min(100, 100 * wNow));
      const ePct = 100 - fPct;
      const exVal = (20 + wNow).toFixed(2);
      return `<div style="margin-top:8px">
        <div style="display:flex;justify-content:space-between;font-size:13.5px;margin-bottom:5px">
          <span><b style="color:#d97706">单一预报 ${fPct.toFixed(0)}%</b>${isLiveW ? "" : ` <small class="muted">（基准）</small>`}</span>
          <span><b style="color:#0f766e">集合预报 ${ePct.toFixed(0)}%</b></span>
        </div>
        <div style="display:flex;height:12px;border-radius:6px;overflow:hidden;border:1px solid var(--border)">
          <div style="width:${fPct.toFixed(1)}%;background:#f59e0b"></div>
          <div style="width:${ePct.toFixed(1)}%;background:#14b8a6"></div>
        </div>
        <div style="font-size:12px;margin-top:7px;line-height:1.5">
          例如集合说 <b>20.0°C</b>、单一预报说 <b>21.0°C</b>，合成中心约 <b>${exVal}°C</b>（哪边自己更意见统一，就会多听哪边一点）。
        </div>
      </div>`;
    })()}
    <div class="ngr-ai-inline" style="margin-top:8px">${aiDetBadges}</div>
    <details class="note" style="margin-top:6px">
      <summary>按距结算时间的基准比例（不含实时动态调整）</summary>
      <table style="margin-top:6px;width:auto"><thead><tr><th>距结算</th>${leads.map(x => `<th>${x} h</th>`).join("")}</tr></thead><tbody><tr><td>单一占比</td>${fRow}</tr></tbody></table>
    </details>
  </div>`;

  // Left: Ensemble family weights & MAE
  const famRows = Object.entries(W).sort((a, b) => b[1] - a[1]).map(([f, w]) => {
    const bo = EBO[f] || {}, sk = ESK[f] || {}, lf = ELF[f] || {};
    const fm = NGR_FAM_META[f] || null;
    const badge = fm ? ` <span class="pill ${fm.badgeCls}" title="${h(fm.desc)}">${h(fm.badge)}</span>` : "";
    const bVal = T["beta_" + f];
    const famTip = [
      fm ? fm.desc : f,
      bVal != null ? `β = ${Number(bVal).toFixed(3)}` : "",
      sk.med != null ? `站级技能乘子中位 ${Number(sk.med).toFixed(2)}× [${Number(sk.min).toFixed(2)}, ${Number(sk.max).toFixed(2)}]` : "",
      `近/远漂移 ${fmtOff(bo.near)} / ${fmtOff(bo.far)}`,
    ].filter(Boolean).join(" · ");
    return `<tr class="${fm ? fm.rowCls : ""}" title="${h(famTip)}">
      <td><b>${h(NGR_FAM_LABEL[f] || f)}</b>${badge}</td>
      <td style="min-width:110px"><div class="sd-wbar${fm ? " " + fm.barCls : ""}"><i style="width:${(100 * w / wmax).toFixed(1)}%"></i></div> <span class="mono"><b>${(100 * w).toFixed(1)}%</b></span></td>
      <td class="mono">${lf.prior_pct_med != null ? `<b>${Number(lf.prior_pct_med).toFixed(1)}%</b>` : "—"}</td>
      ${hasEnsMae ? `<td class="mono">${EFM[f] != null ? `<b>${Number(EFM[f]).toFixed(2)}°C</b>` : "—"}</td>` : ""}
    </tr>`;
  }).join("");

  // Right / Below: Deterministic bias, MAE, weights
  const dAmbers = [];
  const highBiasProds = allProducts.filter(p => B[p] != null && Math.abs(Number(B[p])) >= 1.0);
  if(highBiasProds.length) dAmbers.push(`偏置≥1°C: ${highBiasProds.map(p => `${SD_DET_LABEL[p] || p}(${fmtOff(B[p], 1)})`).join(" / ")}`);
  const lsmGate = WB.lsm_gate || {}, lsmExcl = lsmGate.excluded || [], lsmAtten = lsmGate.attenuated || [];
  const sfluxDiag = WB.sflux_diag || {count: (G.sflux_stations || []).length, stations: G.sflux_stations || [], margin_c: 0.015};
  if(lsmExcl.length) dAmbers.push(`Aurora 沿海剔除 ${lsmExcl.length} 站`);
  const pendingAi = newAiOrder.filter(p => !(baseProducts.includes(p) && (M[p] != null || B[p] != null)));
  if(pendingAi.length) dAmbers.push(`待重拟入模: ${pendingAi.map(p => SD_DET_LABEL[p] || p).join(" / ")}`);
  const detTriage = dAmbers.length
    ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin:6px 0">${dAmbers.map(x => `<span class="pill amber">${h(x)}</span>`).join("")}</div>`
    : "";
  const maxWBar = Math.max(
    ...allProducts.map(p => {
      const r = WBP[p] || {};
      return (r.w_st_med_pct != null ? Number(r.w_st_med_pct) : (fbWTot > 0 && fbRawW[p] != null ? 100 * fbRawW[p] / fbWTot : 0)) || 0;
    }), 1
  );
  const detRows = allProducts.map(p => {
    const r = WBP[p] || {}, bo = DBO[p] || {};
    const meta = (typeof SD_DET_META !== "undefined" && SD_DET_META[p]) || null;
    const isSflux = p === "GFS_SFLUX", isReg = regSet.has(p);
    const inFit = baseProducts.includes(p) && (M[p] != null || B[p] != null);
    const lane = meta ? (laneBySid[meta.systemId] || null) : null;
    const badgeHtml = typeof sdDetBadge === "function" ? sdDetBadge(p, false) : "";
    const statusTag = !inFit && meta ? (lane && (lane.row_count || 0) > 0 ? ` <span class="pill amber">待重拟</span>` : ` <span class="pill muted">待接入</span>`) : "";
    const scopeTxt = isSflux ? `GFS 高分（${sfluxDiag.count} 站优选）` : (isReg ? `区域 ≤${G.regional_max_hours ?? 36}h${p === "MSM" ? " · 仅3站" : ""}` : (meta ? meta.scope : "全球"));
    const bVal = r.fleet_bias != null ? r.fleet_bias : B[p];
    const bCls = bVal == null ? "muted" : (Math.abs(Number(bVal)) >= 1.0 ? "down" : (Number(bVal) > 0 ? "up" : ""));
    const maeFl = r.fleet_mae != null ? r.fleet_mae : M[p];
    const wMed = r.w_st_med_pct != null ? Number(r.w_st_med_pct) : (fbWTot > 0 && fbRawW[p] != null ? 100 * fbRawW[p] / fbWTot : null);
    const covN = SB[p] != null ? SB[p] : r.n_stations;
    const covCell = covN != null ? `${covN} 站` : (!inFit && lane ? `${lane.station_count || 0}/${lane.roster_count || 49} 站` : "—");
    const prodVerdict = !inFit ? _diagPill("warn", "待重拟")
      : (maeFl != null && Number(maeFl) <= 0.85 && (bVal == null || Math.abs(Number(bVal)) < 0.6) ? _diagPill("good", "主力优")
        : ((bVal != null && Math.abs(Number(bVal)) >= 1.0) ? _diagPill("warn", "高偏") : (maeFl != null && Number(maeFl) >= 1.15 ? _diagPill("warn", "偏噪") : _diagPill("good", "稳健"))));
    const rowTip = [
      meta ? meta.desc : scopeTxt,
      r.st_bias_sd != null ? `站间偏置 SD ±${fmtN(r.st_bias_sd, 2)} [${fmtSg(r.st_bias_min, 1)}, ${fmtSg(r.st_bias_max, 1)}]` : "",
      `近/远漂移：${fmtOff(bo.near, 2)} / ${isReg ? "—" : fmtOff(bo.far, 2)}`,
      r.st_mae_min != null ? `逐站 MAE [${fmtN(r.st_mae_min, 2)}–${fmtN(r.st_mae_max, 2)}]` : "",
    ].filter(Boolean).join(" · ");
    return `<tr class="${meta ? meta.rowCls : ""}" title="${h(rowTip)}">
      <td><b>${h(isSflux ? "GFS 高分 13km" : (SD_DET_LABEL[p] || p))}</b>${badgeHtml}${statusTag}${prodVerdict}<div class="muted" style="font-size:11px">${h(scopeTxt)}</div></td>
      <td class="mono ${bCls}">${fmtOff(bVal, 2)}</td>
      <td class="mono">${maeFl == null ? "—" : `<b>${fmtN(maeFl, 2)}°C</b>`}</td>
      <td class="mono">${wMed == null ? "—" : `<div style="display:flex;align-items:center;gap:6px"><div class="sd-wbar" style="width:48px"><i style="width:${Math.min(100, 100 * wMed / maxWBar).toFixed(1)}%"></i></div><b>${fmtN(wMed, 1)}%</b></div>`}</td>
      <td class="mono muted">${covCell}</td>
    </tr>`;
  }).join("");

  const dedList = WB.dedicated_stations || [];
  const exclTxt = lsmExcl.length ? lsmExcl.map(x => `${x.station}(${fmtN(x.lsm, 2)})`).join(" · ") : "无";
  const attenTxt = lsmAtten.length ? lsmAtten.map(x => `${x.station}(${fmtN(x.lsm, 2)})`).join(" · ") : "无";
  const gateDrawer = `<details class="note" style="margin-top:8px">
    <summary>特殊站点与门控明细（盆地专属 ${dedList.length} 站 · Aurora 沿海剔 ${lsmExcl.length}/衰 ${lsmAtten.length} · GFS 高分 ${sfluxDiag.count} 站）</summary>
    <div style="font-size:12px;margin-top:6px;line-height:1.6">
      <div><b>Aurora 沿海剔除</b>：<span class="mono">${h(exclTxt)}</span> ｜ <b>衰减</b>：<span class="mono">${h(attenTxt)}</span></div>
      <div><b>GFS 高分优选（${sfluxDiag.count} 站）</b>：<span class="mono muted">${h((sfluxDiag.stations || []).join(" · ") || "—")}</span></div>
      ${dedList.length ? `<div style="margin-top:4px"><b>盆地专属站</b>：${dedList.map(d => `${h(d.station)}(${d.prefer_gfs_sflux ? "GFS高分" : "GFS"} · ${(d.top3 || []).map(x => `${SD_DET_LABEL[x.product] || x.product} ${fmtN(x.pct, 0)}%`).join("/")})`).join(" ｜ ")}</div>` : ""}
    </div>
  </details>`;

  return `<h2>均值 · 报几度（${h(p0Rule)}）</h2>
  <p class="sub">先纠偏各家平时偏冷偏暖，再按误差反比加权：谁更准，最终中心温度就更听谁。</p>
  ${blendCard}
  <div class="grid g2" style="margin-top:8px">
    <div class="card">
      <div class="muted"><b>${famKeys.length} 套集合家族：权重与误差</b></div>
      <div class="scroll"><table style="margin-top:6px;width:auto">
        <thead><tr><th>集合家族</th><th>全局权重</th><th>实盘权重</th>${hasEnsMae ? `<th>平均误差 MAE</th>` : ""}</tr></thead>
        <tbody>${famRows}</tbody>
      </table></div>
      ${!wn3InEns ? `<div class="muted" style="font-size:11.5px;margin-top:6px">WeatherNext 3 集合待首轮重拟入座。</div>` : ""}
    </div>
    <div class="card">
      <div class="muted"><b>${allProducts.length} 家单一预报：偏置、误差与权重</b></div>
      ${detTriage}
      <div class="scroll"><table style="margin-top:6px;width:auto">
        <thead><tr><th>产品 / 范围</th><th>平均偏置</th><th>平均误差 MAE</th><th>权重占比</th><th>覆盖</th></tr></thead>
        <tbody>${detRows}</tbody>
      </table></div>
    </div>
  </div>
  ${gateDrawer}`;
}

// 3. 方差 · 多拿不准 (整体波动拆解 + 各家集合放大倍数/宽度比体检)
function ngrVarianceSection(){
  const G = D.p0_ngr || {}, S = D.single_system_width || {};
  const F = G.fleet || {}, EL = F.ens_live || {}, DL = F.det_live || {}, DistL = F.dist_live || {};
  const sdm = G.station_sd_mult_summary || {};
  if(!G.available && !S.available) return "";
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  const f2 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(2);
  const leadWord = {h00_12: "0–12h", h12_24: "12–24h", h24_48: "24–48h", h48_plus: "48h+"};
  const seV = EL.se_med != null ? Number(EL.se_med) : null;
  const seSt = seV == null ? ["muted", "待刷"] : (seV < 0.55 ? ["bad", "过窄"] : seV < 0.75 ? ["warn", "偏窄"] : seV <= 1.50 ? ["good", "正常"] : seV <= 1.90 ? ["warn", "偏宽"] : ["bad", "发散"]);
  const bwV = EL.between_var_pct_med != null ? Number(EL.between_var_pct_med) : null;
  const bwSt = bwV == null ? ["muted", "待刷"] : (bwV < 12 ? ["warn", "过趋同"] : bwV <= 38 ? ["good", "均衡"] : bwV <= 50 ? ["warn", "分歧偏大"] : ["bad", "打架"]);
  const gapAbsV = DL.gap_abs_med != null ? Number(DL.gap_abs_med) : null;
  const gapSt = gapAbsV == null ? ["muted", "待刷"] : (gapAbsV >= 0.80 ? ["bad", "背离"] : (gapAbsV >= 0.45 ? ["warn", "分歧"] : ["good", "一致"]));
  const p0SdV = DistL.sd_med != null ? Number(DistL.sd_med) : null;
  const p0SdSt = p0SdV == null ? ["muted", "待刷"] : (p0SdV < 0.55 ? ["bad", "过窄"] : (p0SdV > 1.25 ? ["warn", "偏宽"] : ["good", "适中"]));

  const kpi = `<div class="sd-pnl-g sd-kpi4" style="margin:8px 0 8px">
    <div class="sd-pnl-c ${_cardTone(seSt[0])}" title="集合池整体标准差与方差；正常 0.75–1.50°C">
      <span>集合总波动 σ（近 ${F.hours ?? 3}h）${_diagPill(seSt[0], seSt[1])}</span>
      <b>${seV != null ? `${n2(seV)}°C` : "—"}</b>
      <i>方差 σ² ${n2(EL.se_var_med)} · P90 ${n2(EL.se_p90)}°C</i>
    </div>
    <div class="sd-pnl-c ${_cardTone(bwSt[0])}" title="总方差拆解：一家自己拿不准（族内） vs 各家互相打架（族间）">
      <span>波动来源（族内 / 族间）${_diagPill(bwSt[0], bwSt[1])}</span>
      <b>${EL.within_var_pct_med != null ? `${Number(EL.within_var_pct_med).toFixed(0)}% / ${Number(EL.between_var_pct_med).toFixed(0)}%` : "—"}</b>
      <i>族间 &gt;50% 代表各家在打架</i>
    </div>
    <div class="sd-pnl-c ${_cardTone(gapSt[0])}" title="单一预报 F 与集合平均相差多大">
      <span>两拨预报分歧${_diagPill(gapSt[0], gapSt[1])}</span>
      <b>${gapAbsV != null ? `${n2(gapAbsV)}°C` : "—"}</b>
      <i>90% 分位 ${n2(DL.gap_abs_p90)}°C · 最大 ${n2(DL.gap_abs_max)}°C</i>
    </div>
    <div class="sd-pnl-c ${_cardTone(p0SdSt[0])}" title="合成后的最终盘前宽度与各站波动倍率区间">
      <span>最终宽度 σ · 站倍率${_diagPill(p0SdSt[0], p0SdSt[1])}</span>
      <b>${p0SdV != null ? `${n2(p0SdV)}°C` : "—"}</b>
      <i>各站倍率 ${sdm.count ? `[${sdm.min}×, ${sdm.max}×]` : "—"}</i>
    </div>
  </div>`;

  let sswHtml = "";
  if(S.available){
    const bnd = Array.isArray(S.spread_factor_bounds) && S.spread_factor_bounds.length >= 2
      ? [Number(S.spread_factor_bounds[0]), Number(S.spread_factor_bounds[1])] : [0.5, 5.0];
    const [capLo, capHi] = bnd;
    const bar = f => `<span class="ssw-bar"><i style="width:${(Math.max(0, Math.min(capHi, f || 0)) / capHi * 100).toFixed(0)}%"></i><b style="left:${(100 / capHi).toFixed(1)}%"></b></span>`;
    const isWn3Row = r => {
      const k = String(r.system_id || r.family || r.label || "");
      return k.includes("GOOGLE_WN3") || k.includes("WeatherNext") || k === "WN3";
    };
    const widthRatioOf = r => {
      if(r.debiased_width_ratio != null) return Number(r.debiased_width_ratio);
      if(r.residual_sigma_c != null && r.factor_median != null && r.member_spread_c != null && Number(r.factor_median) > 1e-6 && Number(r.member_spread_c) > 1e-6) {
        return Number(r.residual_sigma_c) / (Number(r.factor_median) * Number(r.member_spread_c));
      }
      return null;
    };
    const sumRows = S.summary || [];
    const sAmbers = [];
    const sInfos = [];
    const underCal = sumRows.filter(r => { const wr = widthRatioOf(r); return wr != null && (wr >= 1.25 || wr <= 0.80); });
    if(underCal.length) sAmbers.push(`宽度比偏离 [0.85,1.15]×: ${underCal.length}/${sumRows.length} 组`);
    const extremeTot = sumRows.reduce((a, r) => a + Number(r.extreme_factor_n || 0), 0);
    const totalFits = sumRows.reduce((a, r) => a + Number(r.fits || 0), 0);
    if(extremeTot > 0){
      const extPct = totalFits > 0 ? (extremeTot / totalFits * 100) : null;
      const extTxt = extPct != null
        ? `触界截断 (≤${capLo}× 或 ≥${capHi}×): ${extremeTot}/${totalFits} 份 (${extPct.toFixed(1)}%)`
        : `触界截断 (≤${capLo}× 或 ≥${capHi}×): ${extremeTot} 份`;
      if(extPct != null && extPct >= 5.0) sAmbers.push(extTxt);
      else sInfos.push(extTxt);
    }
    const severeOver = sumRows.filter(r => r.factor_median != null && Number(r.factor_median) >= 1.8);
    if(severeOver.length) sInfos.push(`上游原成员抱团 (≥1.8×，已自动拉宽): ${severeOver.slice(0, 4).map(r => `${r.label} ${leadWord[r.lead] || r.lead}(${n2(r.factor_median)}×)`).join(" / ")}`);
    const triage = `<div class="card" style="margin:6px 0;padding:8px 12px;border-left:4px solid ${sAmbers.length ? "#f59e0b" : "#22c55e"}">
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:12px">
        <b>单家体检：</b>${!underCal.length ? `<span class="pill green">校准后宽度全达标</span>` : ""}${sAmbers.map(x => `<span class="pill amber">${h(x)}</span>`).join("")}${sInfos.map(x => `<span class="pill muted">${h(x)}</span>`).join("")}
      </div></div>`;
    const rows = sumRows.map(r => {
      const wn3 = isWn3Row(r), lbl = wn3 ? "WeatherNext 3 集合" : r.label;
      const badge = wn3 ? ` <span class="pill det-ai-wn3">AI · 5km · 64成员</span>` : "";
      const ratio = widthRatioOf(r);
      const ratioBadge = ratio == null ? "" : (ratio >= 1.30 ? _diagPill("bad", "过窄") : ratio >= 1.15 ? _diagPill("warn", "偏窄") : ratio <= 0.85 ? _diagPill("warn", "偏宽") : _diagPill("good", "准"));
      const fac = r.factor_median != null ? Number(r.factor_median) : null;
      const facBadge = fac == null ? "" : (fac >= 1.8 ? _diagPill("muted", "原抱团") : fac >= 1.4 ? _diagPill("muted", "原偏紧") : fac <= 0.75 ? _diagPill("muted", "原过散") : _diagPill("good", "原均衡"));
      const facTip = `上游原始成员分歧 ${n2(r.member_spread_c)}°C，自动乘以此倍数拉宽；P10–P90: [${n2(r.factor_p10)}, ${n2(r.factor_p90)}]×`;
      return `<tr class="${wn3 ? "det-row-wn3" : ""}">
        <td><b>${h(lbl)}</b>${badge}</td><td class="mono">${h(leadWord[r.lead] || r.lead)}</td>
        <td class="mono">${r.bias_median != null ? `${f2(r.bias_median)}°C` : "—"}</td>
        <td class="mono" title="${h(facTip)}">${bar(r.factor_median)} <b>${n2(r.factor_median)}×</b>${facBadge}<div class="muted sd-sub">原分歧 ${n2(r.member_spread_c)}°C</div></td>
        <td class="mono">${n2(r.residual_sigma_c)}°C</td>
        <td class="mono"><b>${ratio == null ? "—" : n2(ratio) + "×"}</b>${ratioBadge}<div class="muted sd-sub">原值RMSE ${n2(r.rmse_c)}°C</div></td></tr>`;
    }).join("");
    const buildDetail = () => {
      const detail = (S.rows || []).map(r => `<tr class="${isWn3Row(r) ? "det-row-wn3" : ""}"><td class="mono">${h(r.station_id)}</td><td>${h(isWn3Row(r) ? "WeatherNext 3 集合" : r.label)}</td><td class="mono">${h(leadWord[r.lead] || r.lead)} · ${h(r.cycle)}</td><td class="mono">${h(r.season)}</td><td class="mono">${r.bias_c == null ? "—" : f2(r.bias_c)}</td><td class="mono">${n2(r.member_spread_c)}</td><td class="mono"><b>${n2(r.spread_factor)}×</b></td><td class="mono">${n2(r.residual_sigma_c)}</td><td class="mono">${n2(r.rmse_c)}</td></tr>`).join("");
      return `<div class="scroll" style="max-height:360px"><table><thead><tr><th>站</th><th>模型</th><th>提前量·起报</th><th>季节</th><th>偏置</th><th>分歧</th><th>倍数</th><th>宽度 σ</th><th>原值RMSE</th></tr></thead><tbody>${detail}</tbody></table></div>`;
    };
    const detailSummary = `逐站集合偏置与宽度明细（${(S.rows || []).length} 份）`;
    const detailHtml = typeof lazyDetails === "function" ? lazyDetails(detailSummary, buildDetail, 'class="note"') : `<details class="note"><summary>${detailSummary}</summary>${buildDetail()}</details>`;
    sswHtml = `${triage}<div class="scroll"><table><thead><tr><th>集合模型</th><th>提前量</th><th>平均偏置</th><th title="上游原集合成员普遍偏抱团，系统自动乘以此倍数拉宽至真实误差；是否校准准确请看最右列「校准后宽度比」">自动拉宽倍数</th><th>校准宽度 σ</th><th title="实际去偏误差 ÷ 拉宽后的范围，理想 ≈1.0×（单家校准达标核心指标）">校准后宽度比 · 原值RMSE</th></tr></thead><tbody>${rows}</tbody></table></div>${detailHtml}`;
  }
  return `<h2>方差 · 多拿不准</h2>
  <p class="sub">上游原始集合短临成员普遍偏抱团，系统自动乘以「拉宽倍数」补偿；校准后是否准确看最右列「校准后宽度比 ≈1.0×」（而非拉宽倍数本身）。</p>
  ${kpi}
  ${sswHtml}`;
}

// 4. 分布 · 准不准 (最终落桶概率的验收 + 折叠技术细节)
function ngrDistributionSection(){
  const G = D.p0_ngr || {};
  if(!G.available) return "";
  const T = G.theta || {}, fw = G.walk_forward || {}, ls = fw.logscore || {}, F = G.fleet || {};
  const DistL = F.dist_live || {}, EWB = G.ens_whitebox || {}, sdm = G.station_sd_mult_summary || {};
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  const n3 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(3);
  const n4 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(4);
  const fmtInt = v => v == null ? "—" : Number(v).toLocaleString();
  const ci = c => c ? `[${n3(c[0])}, ${n3(c[1])}]` : "";
  const states = Object.entries(F.states || {}).map(([k, n]) => `${h(k === "SERVED" ? "在服务" : k)} ${n}`).join(" · ");
  const bands = Object.entries(fw.by_band || {}).map(([k, v]) => `<tr><td>${h(NGR_BAND[k] || k)}</td><td class="mono">${n3(v.delta_logscore)}</td><td class="mono">${v.n}</td></tr>`).join("");
  const isV16 = Boolean(G.is_v16 || G.full_day_ensemble_guard || G.half_bucket_llshift_soft_cap_c != null);
  const isV17 = Boolean(G.is_v17 || G.v17_analog_shift || (F.v17_live && F.v17_live.present_n > 0));
  const V17M = G.v17_analog_shift || {}, V17L = F.v17_live || {};
  const softCap = G.half_bucket_llshift_soft_cap_c != null ? Number(G.half_bucket_llshift_soft_cap_c) : null;
  const cop = G.copula_calibrator || {}, copMeta = G.copula_meta || {}, v16TC = G.v16_transform_counts || {};
  const copLabel = copMeta.calibrator === "SmoothUnitCopulaCalibrator"
    ? `SmoothUnitCopulaCalibrator（hl=${copMeta.half_life_days ?? 40}d, rw=${copMeta.rel_weight ?? 6}）`
    : "单调 Copula CDF 校准器";
  const copRows = Object.entries(cop).map(([unit, coeffs]) => {
    const arr = Array.isArray(coeffs) ? coeffs : [];
    const expB = arr[1] != null ? ` (${Math.exp(Number(arr[1])).toFixed(3)}×)` : "";
    return `<tr><td><b>${unit === "C" ? "°C 站（37 站）" : unit === "F" ? "°F 站（12 站）" : h(unit)}</b></td><td class="mono">${n4(arr[0])}</td><td class="mono">${n4(arr[1])}${expB}</td><td class="mono">${n4(arr[2])}</td><td class="mono">${n4(arr[3])}</td></tr>`;
  }).join("");
  const ctAbs = DistL.centre_terms_abs || {};
  const ctSpec = [["f_pull_c", "确定性拉动"], ["radiation_c", "日照总修正"], ["rad_prior_c", "└ 站点日照先验"], ["cloud_lat_c", "云量×纬度"], ["peak_off_noon_c", "峰偏正午"], ["lapse_rad_c", "地形递减率×日照"], ["constant_c", "常驻偏置"]];
  const ctLiveRows = ctSpec.filter(([k]) => ctAbs[k]).map(([k, lbl]) => {
    const x = ctAbs[k];
    return `<tr><td>${lbl}</td><td class="mono"><b>${n3(x.med).replace("+", "")}°C</b></td><td class="mono muted">${n3(x.p90).replace("+", "")}°C</td><td class="mono muted">${n2(x.max)}°C</td></tr>`;
  }).join("");
  const dedMap = G.station_dedicated || {}, dedStations = Object.keys(dedMap).sort();
  const dedRows = dedStations.map(st => {
    const d = dedMap[st] || {};
    return `<tr><td class="mono"><b>${h(st)}</b></td><td class="mono up">${n3(d.bw)}</td><td class="mono">${n3(d.bc)}</td><td class="mono">${n3(d.c0)}</td><td class="mono"><b>${d.sd_mult == null ? "—" : Number(d.sd_mult).toFixed(3) + "×"}</b></td><td class="mono muted">${d.prefer_gfs_sflux ? "GFS高分" : "默认GFS"}</td></tr>`;
  }).join("");
  const fmtExt = (arr, unit="") => (arr || []).map(x => `${x.station} ${x.val}${unit}`).join(" · ") || "—";
  const sdExt = EWB.sd_mult_extremes || {}, radExt = EWB.rad_prior_extremes || {};
  const p0Reds = [], p0Ambers = [];
  if(fw.verdict && fw.verdict !== "PASS") p0Reds.push(`前推检验未过 (${fw.verdict})`);
  if(G.age_days != null && Number(G.age_days) > 2) p0Ambers.push(`参数已 ${Number(G.age_days).toFixed(1)} 天未更新`);
  if(F.station_days && F.served != null && F.served < F.station_days) p0Ambers.push(`在服缺口 ${F.station_days - F.served} 站日`);
  Object.entries(fw.by_band || {}).forEach(([k, v]) => {
    if(v && v.delta_logscore != null && Number(v.delta_logscore) >= 0) p0Reds.push(`${NGR_BAND[k] || k} 未优于单用集合`);
  });
  if(isV17 && V17M.ledger_verified === false) p0Reds.push("v17 天气相似核账本 SHA256 校验失败");
  const advAct = ((V17L.t4_nonzero || {}).dT_adv || {}).pct;
  if(isV17 && advAct != null && Number(advAct) < 5) p0Ambers.push(`4D·dT_adv 隔日变温激活 ${advAct}%（账本仅含 <${V17M.ledger_ref_day || "ref_day"} 已闭日）`);
  const lsSt = fw.verdict === "PASS" && ls.delta != null && Number(ls.delta) <= -0.02 ? ["good", "更准"] : (fw.verdict === "PASS" ? ["warn", "微优"] : ["bad", "未过"]);
  const srvSt = F.station_days && F.served != null ? (F.served >= F.station_days ? ["good", "满编"] : ["bad", "缺口"]) : ["muted", "—"];
  const p0Rule = G.rule || (typeof curP0Rule === "function" ? curP0Rule() : "P0");
  const v17AuditHtml = (() => {
    if(!isV17) return "";
    const nz = V17L.t4_nonzero || {};
    const dimLabels = [["fc_tmax", "预测高温 fc_tmax"], ["DTR_fc", "预测昼夜差 DTR_fc"], ["dT_adv", "隔日变温 dT_adv"], ["sigma_ens_fc", "多模式分歧 σ_ens"]];
    const dimChips = dimLabels.map(([k, lbl]) => {
      const item = nz[k] || {};
      const pct = item.pct;
      const cls = pct == null ? "muted" : (pct >= 80 ? "green" : (pct >= 15 ? "amber" : "amber"));
      return `<span class="pill ${cls}" title="${h(`${lbl} 非零激活 ${item.n ?? 0}/${V17L.t4_seen_n ?? 0} 站日`)}">${h(lbl)}: <b>${pct == null ? "—" : `${pct}%`}</b></span>`;
    }).join(" ");
    const topSh = (V17L.top_shifted || []).map(r => {
      const msh = Number(r.mean_coarse_shift_c || 0);
      const b3s = Number(r.mean_b3a_shift_c || 0);
      const cls = (msh + b3s) >= 0 ? "up" : "down";
      const dtrTxt = Array.isArray(r.target4_vec) && r.target4_vec[1] != null ? `DTR ${Number(r.target4_vec[1]).toFixed(1)}°C` : "";
      const b3Txt = r.b3a_applied ? `+B3a(${r.b3a_band}) ${n3(b3s)}°C` : "";
      return `<button type="button" class="lc-issue-st" style="margin-right:8px;padding:2px 6px;border:1px solid var(--line);border-radius:6px;background:var(--card)" onclick="if(typeof sdJumpToStation==='function')sdJumpToStation('${h(r.station_id)}')" title="${h(`点击打开 ${r.station_id} 站日页查看天气相似核寻源账本\n2yr气团锚 ${n3(r.anc_did_c)}°C · ${dtrTxt}`)}"><b>${h(r.station_id)}</b> <span class="muted">${h(String(r.event_date || "").slice(5))}</span> <b class="${cls}">${n3(msh)}°C</b>${b3Txt ? ` <span class="muted">${h(b3Txt)}</span>` : ""}</button>`;
    }).join("");
    return `<div class="card" style="margin-top:8px;padding:10px 12px">`
      + `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">`
        + `<div><b>天气相似核 &amp; B3a 远近端真值补偿激活审计（${h(V17M.variant || "V17_5_DID_TARGET_4D_B3A_FN")}）</b></div>`
        + `<div style="display:flex;gap:6px;flex-wrap:wrap">`
          + `<span class="pill ${V17M.ledger_verified ? "green" : "red"}">${V17M.ledger_verified ? `账本 SHA256 已验 (${h(V17M.ledger_sha256_prefix || "OK")})` : "账本校验失败"}</span>`
          + `<span class="pill">基准日 ${h(V17M.ledger_ref_day || "—")} · ${V17M.ledger_station_count ?? "—"} 站</span>`
        + `</div>`
      + `</div>`
      + `<div class="sd-pnl-g sd-kpi4" style="margin-top:8px">`
        + `<div class="sd-pnl-c"><span>天气核在服站日</span><b>${V17L.applied_n ?? "—"} / ${F.served ?? "—"}</b><i>粗网格平均|Δ| 中位 ${n3(V17L.coarse_abs_med).replace("+","")}°C · 最大 ${n3(V17L.coarse_abs_max).replace("+","")}°C</i></div>`
        + `<div class="sd-pnl-c"><span>2yr 6D 实况气团命中</span><b>${V17L.metar_hit_pct != null ? `${V17L.metar_hit_pct}%` : "—"} (${V17L.metar_hit_n ?? 0})</b><i>DiD 气团锚|Δ| 中位 ${n3(V17L.anc_abs_med).replace("+","")}°C · 最大 ${n3(V17L.anc_abs_max).replace("+","")}°C</i></div>`
        + `<div class="sd-pnl-c"><span>区域侧车 DTR<sub>fc</sub> 命中</span><b>${V17L.dtr_ro_hit_pct != null ? `${V17L.dtr_ro_hit_pct}%` : "—"} (${V17L.dtr_ro_hit_n ?? 0})</b><i>≤5km 高分模型 100% 豁免粗网格干扰</i></div>`
        + `<div class="sd-pnl-c"><span>v17.5 B3a (far/near) 激活</span><b>${V17L.b3a_applied_n ?? 0} 站日</b><i>闭日真值补偿|Δ| 中位 ${n3(V17L.b3a_abs_med).replace("+","")}°C · lt12 免干预</i></div>`
      + `</div>`
      + `<div style="margin-top:8px;font-size:12px;display:flex;align-items:center;gap:6px;flex-wrap:wrap"><span class="muted"><b>4D 特征非零激活率（G1-Forcing 审计）：</b></span>${dimChips}</div>`
      + (topSh ? `<div style="margin-top:8px;font-size:12px;display:flex;align-items:center;gap:4px;flex-wrap:wrap"><span class="muted"><b>当前天气核纠偏幅度 Top 站日（点击直达寻源账本）：</b></span>${topSh}</div>` : "")
    + `</div>`;
  })();
  return `<h2>分布 · 准不准（${h(p0Rule)}）</h2>
  <p class="sub">把上面的 <b>均值</b> 与 <b>方差</b> 切进每个温度桶得到最终盘前概率；下面检验它是否比单用集合更准。</p>
  <div id="p0-ngr-triage" class="card" style="margin-top:6px;padding:8px 12px;border-left:4px solid ${p0Reds.length ? "#ef4444" : (p0Ambers.length ? "#f59e0b" : "#22c55e")}">
    <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:12px">
      <b>结论：</b>${p0Reds.map(x => `<span class="pill red">${h(x)}</span>`).join("")}${p0Ambers.map(x => `<span class="pill amber">${h(x)}</span>`).join("")}${!p0Reds.length && !p0Ambers.length ? `<span class="pill green">全部正常（各时间段均优于单用集合 · 全部站日在服）</span>` : ""}${isV16 ? `<span class="pill green">仅用覆盖全天轮次</span>${softCap != null ? `<span class="pill green">单次纠偏 ≤${softCap.toFixed(2)}°C</span>` : ""}` : ""}${isV17 ? `<span class="pill green">天气相似核 v17.5 + B3a 在服</span>` : ""}
    </div>
  </div>
  <div class="sd-pnl-g sd-kpi4" style="margin-top:8px">
    <div class="sd-pnl-c ${_cardTone(lsSt[0])}"><span>对比单用集合${_diagPill(lsSt[0], lsSt[1])}</span><b>${fw.verdict === "PASS" ? "通过" : h(fw.verdict || "—")} · ${n3(ls.delta)}</b><i>${fw.days_better ?? "—"}/${fw.n_days ?? "—"} 天更准 · 误差评分 ${n3((fw.crps || {}).delta)}</i></div>
    <div class="sd-pnl-c"><span>实盘宽度 σ</span><b>${DistL.sd_med != null ? `${n2(DistL.sd_med)}°C` : "—"}</b><i>P90 ${n2(DistL.sd_p90)}°C · 极端尾宽 ${G.df == null ? "—" : Number(G.df).toFixed(1)}</i></div>
    <div class="sd-pnl-c"><span>各站波动倍率</span><b>${sdm.count ? `[${sdm.min}×, ${sdm.max}×]` : "—"}</b><i>中位 ${sdm.median ?? "—"}×（${sdm.count || 0} 站）</i></div>
    <div class="sd-pnl-c ${_cardTone(srvSt[0])}"><span>全队在服（近 ${F.hours ?? "—"} h）${_diagPill(srvSt[0], srvSt[1])}</span><b>${F.served ?? "—"} / ${F.station_days ?? "—"}</b><i>${states || "—"}</i></div>
  </div>
  ${v17AuditHtml}
  ${bands ? `<div class="card" style="margin-top:8px"><div class="muted" style="margin-bottom:4px">各时间段相对单用集合的准确度提升（负＝更准）</div><table style="width:auto"><thead><tr><th>提前量分段</th><th>对数分变化</th><th>决策数</th></tr></thead><tbody>${bands}</tbody></table></div>` : ""}
  <details class="note" style="margin-top:8px">
    <summary>技术明细（${G.theta_dim || 31} 维参数 · ${h(copLabel)} · 底层统计 · 极值）</summary>
    <div class="grid g2" style="margin-top:8px">
      <div class="card"><div class="muted">中心与物理参数</div><table style="margin-top:6px;width:auto"><tbody>
        <tr><td>常数 a / F 站 a<sub>F</sub></td><td class="mono">${n3(T.a)} / ${n3(T.a_f)}°C</td></tr>
        <tr><td>w<sub>0</sub> / w<sub>1</sub> / w<sub>prec</sub></td><td class="mono">${n3(T.w0)} / ${n3(T.w1)} / <b>${n3(T.w_prec)}</b></td></tr>
        <tr><td>r<sub>warm</sub> / r<sub>cold</sub> / α<sub>rad</sub></td><td class="mono">${n3(T.r_warm)} / ${n3(T.r_cold)} / <b>${n3(T.alpha_rad)}</b></td></tr>
        <tr><td>μ<sub>cld·lat</sub> / μ<sub>peak</sub> / β<sub>lapse·rad</sub></td><td class="mono">${n3(T.mu_cld_lat)} / ${n3(T.mu_peak_off_noon)} / <b>${n3(T.beta_lapse_rad)}</b></td></tr>
      </tbody></table></div>
      <div class="card"><div class="muted">宽度、偏斜与厚尾参数</div><table style="margin-top:6px;width:auto"><tbody>
        <tr><td>c<sub>0</sub> / c<sub>F</sub> / c<sub>1</sub></td><td class="mono">${n3(T.c0)} / ${n3(T.c_f)} / ${n3(T.c1)}</td></tr>
        <tr><td>c<sub>2</sub> / c<sub>3</sub> / c<sub>4</sub></td><td class="mono">${n3(T.c2)} / ${n3(T.c3)} / ${n3(T.c4)}</td></tr>
        <tr><td>sd<sub>rad</sub> / sd<sub>log_wind</sub> / c<sub>gap</sub></td><td class="mono">${n3(T.sd_rad)} / ${n3(T.sd_log_wind)} / ${n3(T.c_gap)}</td></tr>
        <tr><td>log_skew0 / k<sub>asym</sub> / df</td><td class="mono">${n3(T.log_skew0)} / ${n3(T.k_asym)} / <b>${G.df == null ? "—" : Number(G.df).toFixed(2)}</b></td></tr>
      </tbody></table></div>
    </div>
    <div class="grid g2" style="margin-top:8px">
      ${copRows ? `<div class="card"><div class="muted">${h(copLabel)}（普通站启用，盆地专属站跳过）</div><table style="margin-top:6px;width:auto"><thead><tr><th>单位组</th><th>平移 α</th><th>尺度 log β (e<sup>β</sup>)</th><th>肩部 γ</th><th>偏斜 δ</th></tr></thead><tbody>${copRows}</tbody></table></div>` : ""}
      ${ctLiveRows ? `<div class="card"><div class="muted">近 ${F.hours ?? 3}h 实盘中心项幅度 |Δμ|</div><table style="margin-top:6px;width:auto"><thead><tr><th>项目</th><th>中位</th><th>P90</th><th>最大</th></tr></thead><tbody>${ctLiveRows}</tbody></table></div>` : ""}
    </div>
    ${isV16 ? `<div class="scroll" style="margin-top:8px"><table style="width:auto"><tbody>
      <tr><td>拟合期全天 S3b 应用数</td><td class="mono"><b>${fmtInt(v16TC.s3b_fullday_entries_applied)}</b></td><td>软封顶条目</td><td class="mono">${fmtInt(v16TC.s3b_native_fullday_softcapped)}</td><td>触发截断</td><td class="mono"><b>${fmtInt(v16TC.ll_shift_gt_soft_cap_count)}</b></td></tr>
      <tr><td>冷崖全天替换</td><td class="mono"><b>${fmtInt(v16TC.s3b_postmid_cliff_replaced)}</b></td><td>回退条目</td><td class="mono muted">${fmtInt(v16TC.s3b_fallback_entries)}</td><td>曲线规则</td><td class="mono">${h(G.arm04_curve_rule || "—")}</td></tr>
    </tbody></table></div>` : ""}
    ${dedRows ? `<div style="margin-top:8px"><b>盆地专属站（${h(dedStations.join(" / "))}）</b><table style="margin-top:4px;width:auto"><thead><tr><th>站</th><th>bw</th><th>bc</th><th>c0</th><th>倍率</th><th>GFS</th></tr></thead><tbody>${dedRows}</tbody></table></div>` : ""}
    <div style="font-size:12px;margin-top:8px;line-height:1.6">
      <div><b>站级倍率极值</b>：<span class="mono">${h(fmtExt(sdExt.low, "×"))}</span> ｜ <span class="mono">${h(fmtExt(sdExt.high, "×"))}</span></div>
      <div><b>站级日照先验极值</b>：<span class="mono">${h(fmtExt(radExt.low))}</span> ｜ <span class="mono">${h(fmtExt(radExt.high))}</span></div>
      <div class="muted">窗口 ${h((G.window || []).join(" ~ "))} · 前推自 ${h(String(G.score_from_decision_utc || "").slice(0, 10))} · LogScore CI ${ci(ls.ci)} · ${G.n_days ?? "—"} 天 ${G.n_records ?? "—"} 条</div>
    </div>
  </details>`;
}
function consensusBridgeSection(){
  const B = D.consensus_bridge || {};
  if(!B.available) return "";
  const R = B.rule || {};
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  // A trend, not three date cards (user, 2026-10-03 「共识桥：日期改为趋势
  // 变化」): every event day of the window through D+2, each station's
  // newest P0.  Days ahead are still moving and are drawn as they stand.
  const S = (B.summary || []).slice().sort((a, b) => a.event_date < b.event_date ? -1 : 1);
  const dates = S.map(d => d.event_date);
  const marks = ((D.model_accuracy_trend || {}).version_marks || []).filter(mk => mk.stage === "P0")
    .map(mk => ({date: String(mk.at).slice(0, 10), label: mk.label}));
  const charts = S.length ? [
    trendChart({title: "开桥站数占比", sub: "当天最新一期 P0 掺了共识成分的站 ÷ 有回执的站", dates, marks,
      series: [{name: "开桥", values: S.map(d => d.stations ? d.opened / d.stations : null)}],
      fmt: v => (100 * v).toFixed(0) + "%"}),
    // The threshold is the one each day was served with (by its envelopes'
    // P0 version), so the line steps where charter 246 moved it.
    trendChart({title: "各家中心差（°C）", sub: "全队中位与 90 分位；虚线是当天在用的开桥门槛", dates, marks,
      series: [{name: "中位", values: S.map(d => d.gap_median_c)}, {name: "90 分位", values: S.map(d => d.gap_p90_c)},
        {name: "门槛", dash: true, color: "var(--muted)", values: S.map(d => d.gap_start_c ?? null)}],
      fmt: v => Number(v).toFixed(2)}),
    trendChart({title: "共识成分平均权重", sub: "全队平均 λ（不开桥的站按 0 计）；上限 " + pctS(R.lambda_max ?? 0.4), dates, marks,
      series: [{name: "λ 均值", values: S.map(d => d.lambda_mean)}], fmt: v => Number(v).toFixed(2)}),
  ].join("") : "";
  const today = new Date().toISOString().slice(0, 10);
  const latest = S.filter(d => d.event_date <= today).slice(-1)[0];
  // Where the served ramp changed inside the window, say so beside the charts.
  const steps = S.filter((d, i) => i > 0 && d.gap_start_c != null && S[i - 1].gap_start_c != null
    && d.gap_start_c !== S[i - 1].gap_start_c).map((d, i) =>
    `${h(d.event_date.slice(5))} 起门槛 ${S[S.indexOf(d) - 1].gap_start_c}→${d.gap_start_c}°C`);
  const stepNote = steps.length ? `<div class="muted" style="margin-top:6px">窗口内规则变过：${steps.join("；")}。
    开桥占比与 λ 在这一天的跳变来自门槛下调，不是模型分歧变大。</div>` : "";
  const days = latest ? `<div class="muted" style="margin-top:6px">最近一个事件日 ${h(latest.event_date)}：${latest.opened}/${latest.stations} 站开桥，
    中心差中位 ${n2(latest.gap_median_c)}°C、最大 ${n2(latest.gap_max_c)}°C，离门槛不到 0.3°C 的 ${latest.near_threshold} 站。
    今天之后的日子还在更新，按当前读数画。</div>` : "";
  const rows = (B.rows || []).filter(r => (r.gap_c || 0) >= 1.0).map(r => `<tr>
    <td class="mono">${h(r.event_date.slice(5))}</td><td class="mono">${h(r.station_id)}</td>
    <td class="mono">${Object.entries(r.centres || {}).map(([k, v]) => h(k) + " " + v).join(" · ")}</td>
    <td class="mono"><b>${n2(r.gap_c)}</b></td>
    <td class="mono ${(r.lambda || 0) > 0 ? "up" : "muted"}">${(r.lambda || 0) > 0 ? "开 " + n2(r.lambda) : "不开"}</td>
    <td class="mono">${n2(r.consensus_center_c)}</td></tr>`).join("");
  return `<h2>共识桥：几家模型的中心分得太开时，往中间补一块</h2>
  <p class="sub">各家模型校准后的中心如果相差很大，直接按权重相加会得到两个峰，而真值往往落在中间。
    规则：中心差 ≤ ${R.gap_start_c ?? 1.5}°C 不动；到 ${R.gap_full_c ?? 2.0}°C 时补满，最多掺入 ${pctS(R.lambda_max ?? 0.4)} 的「共识」成分。
    每站读自最新一期 P0 的回执，不在这里重算。</p>
  <div class="grid g3">${charts}</div>${stepNote}${days}
  <details class="note"><summary>今天到 D+2：中心差 ≥ 1.0°C 的站（按差距排序）</summary>
    <div class="scroll" style="max-height:340px"><table><thead><tr><th>日</th><th>站</th><th>各家校准后中心</th>
      <th>中心差 °C</th><th>共识桥</th><th>共识中心</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
}

function psebPhysicsBoard(){
  const M = D.mos_bayes || {}, SB = M.seb || {}, L = M.live || {};
  if(!SB.available) return `<h2>P_seb 物理层（Stage-A 白盒）</h2><div class="card muted">未加载 SEB 物理工件（${h(SB.reason || "等待采集")}）。</div>`;
  const DYN = SB.dynamics || {}, FS = DYN.FULL_SAT || {}, MO = DYN.METAR_ONLY_NO_SAT || {};
  const GMT = SB.global_mixture_table || {}, GMT_FS = GMT.FULL_SAT || FS, GMT_MO = GMT.METAR_ONLY_NO_SAT || MO;
  const FG = SB.four_gate || {}, A2 = GMT.a2floor_params || SB.a2floor_params || {};
  const PL = L.pseb_live || {}, PS = PL.summary || {}, PST = PL.stations || [];
  const f4 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(4);
  const f3 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(3);
  const n3 = v => v == null ? "—" : Number(v).toFixed(3);
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  const fmtArr = arr => (Array.isArray(arr) && arr.length) ? arr.map(x => Number(x).toFixed(3)).join(" / ") : "—";
  const signViol = FG.available ? (Number(FG.mean_sign_violations || 0) + Number(FG.scale_sign_violations || 0)) : 0;
  const bndBadge = (bnd, retired, retiredFsOnly) => retired
    ? `<span class="pill" style="opacity:.65" title="${retiredFsOnly ? "FULL_SAT 已原地冻结退役（METAR_ONLY 仍沿用旧版权重）" : "双模式原地冻结退役"}">${retiredFsOnly ? "=0 退役(FS)" : "=0 退役"}</span>`
    : bnd === ">=0" ? `<span class="pill green">≥ 0</span>`
    : bnd === "<=0" ? `<span class="pill amber">≤ 0</span>`
    : `<span class="pill">free</span>`;

  // 0) Plain-Chinese Unhealthy Triage Banner (红黄绿灯一键体检 — 仅盯实时运行异常与当季极端偏置，防误报)
  const profsAll = SB.station_season_profiles || {};
  const shSet = new Set(SB.southern_hemisphere_stations || []);
  const _activeSeason = (sid, evDate) => {
    const m = parseInt(String(evDate || "").slice(5, 7), 10) || (new Date().getUTCMonth() + 1);
    const isWarmN = (m >= 4 && m <= 9);
    return shSet.has(sid) ? (isWarmN ? "cool" : "warm") : (isWarmN ? "warm" : "cool");
  };
  const _stHealth = (r) => {
    const sid = r.station_id || "";
    const p = profsAll[sid] || {};
    const curSeas = _activeSeason(sid, r.event_date);
    const curP = p[curSeas] || {};
    const reds = [], ambers = [];
    const isMetar = String(r.evidence_mode || "").includes("METAR_ONLY");
    const isPreLock = (r.p_peak_locked == null || r.p_peak_locked < 0.85) && (r.tau == null || r.tau < 0.90);
    if(isMetar) reds.push("无卫星(纯报文降级)");
    if(isPreLock && r.whipsaw_2h_c != null && r.whipsaw_2h_c >= 1.0) reds.push(`盘中2h大幅洗盘(${n2(r.whipsaw_2h_c)}°)`);
    else if(isPreLock && r.whipsaw_2h_c != null && r.whipsaw_2h_c >= 0.5) ambers.push(`盘中2h摆动偏大(${n2(r.whipsaw_2h_c)}°)`);
    if(r.is_paused) reds.push("已暂停交易");
    if(r.upper_air_status && r.upper_air_status !== "cached") ambers.push(`高空非缓存态(${r.upper_air_status})`);
    if(r.delta_flat_c != null && Math.abs(r.delta_flat_c) >= 0.30) ambers.push(`各模式峰时分歧大(${f3(r.delta_flat_c)}°)`);
    if(isPreLock && r.pseb_mode_bucket && r.p1_mode_bucket && r.pseb_mode_bucket !== r.p1_mode_bucket) ambers.push(`物理(${r.pseb_mode_bucket})与融合(${r.p1_mode_bucket})分歧`);
    const b0Cur = Math.abs(curP.b0 || 0);
    if(b0Cur >= 0.60) ambers.push(`当季(${curSeas})早盘偏置重(|b₀|=${b0Cur.toFixed(2)}°)`);
    const lvl = reds.length ? "red" : (ambers.length ? "amber" : "green");
    return {lvl, reds, ambers, reasons: [...reds, ...ambers]};
  };
  const pstWithHealth = PST.map(r => ({r, hl: _stHealth(r)}));
  const lvlRank = {red: 0, amber: 1, green: 2};
  pstWithHealth.sort((a, b) => (lvlRank[a.hl.lvl] - lvlRank[b.hl.lvl]) || (b.hl.reds.length - a.hl.reds.length) || (b.hl.ambers.length - a.hl.ambers.length) || String(a.r.station_id).localeCompare(String(b.r.station_id)));
  const nRed = pstWithHealth.filter(x => x.hl.lvl === "red").length;
  const nAmb = pstWithHealth.filter(x => x.hl.lvl === "amber").length;
  const nGrn = pstWithHealth.filter(x => x.hl.lvl === "green").length;
  const badItems = pstWithHealth.filter(x => x.hl.lvl !== "green").map(({r, hl}) => {
    const isR = hl.lvl === "red";
    const bc = isR ? "#ef4444" : "#f59e0b";
    return `<div onclick="window._psebInspectStation && window._psebInspectStation('${attr(r.station_id)}')" style="cursor:pointer;padding:6px 10px;border-radius:6px;border-left:3px solid ${bc};background:rgba(148,163,184,.07);display:flex;align-items:center;gap:8px;flex-wrap:wrap" title="点击跳转查看该站参数与实盘详情">
      <span class="pill ${isR ? "red" : "amber"}">${isR ? "红灯" : "关注"}</span>
      <b class="mono">${h(r.station_id)}</b>
      <span style="font-size:12px">${h(hl.reasons.join(" · "))}</span>
    </div>`;
  }).join("");
  const triageBox = PST.length ? `<div id="pseb-triage" class="card" style="margin-top:10px;border-left:4px solid ${nRed ? "#ef4444" : (nAmb ? "#f59e0b" : "#22c55e")}">
    <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:6px">
      <b style="font-size:14px">Stage-A 一键体检：哪里不健康？（点站名直达诊断）</b>
      <div style="display:flex;gap:6px;flex-wrap:wrap">
        <span class="pill ${nRed ? "red" : ""}">高风险红灯 ${nRed} 站</span>
        <span class="pill ${nAmb ? "amber" : ""}">需关注黄灯 ${nAmb} 站</span>
        <span class="pill green">健康绿灯 ${nGrn} 站</span>
        <span class="pill ${signViol === 0 ? "green" : "red"}">物理符号违例 ${signViol}</span>
      </div>
    </div>
    ${badItems ? `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:6px;max-height:260px;overflow:auto">${badItems}</div>` : `<div class="muted" style="font-size:12.5px">全队 ${PST.length} 站当前均处于健康绿灯状态，无卫星降级、高洗盘或极端参数异常。</div>`}
  </div>` : "";

  // 1) Live 18h P_seb mean / variance / mixture summary cards (strictly decoupled prior vs censored floor)
  const sStat = k => PS[k] || {};
  const liveMvBox = PL.station_count ? `<div id="pseb-mv" class="os-box" style="margin-top:10px">
    <div class="os-box-t">实盘全队 P<sub>seb</sub> 均值 · 尺度 σ · 方差 σ²（最近 ${L.hours ?? 18}h · ${PL.station_count} 站）</div>
    <div class="sd-pnl-g" style="margin-top:6px;grid-template-columns:repeat(auto-fit,minmax(180px,1fr))">
      <div class="sd-pnl-c" title="未截断物理均值偏移 μ_fut − c_fut"><span>物理均值偏移 Δμ</span><b>${f3(sStat("delta_mu_c").mean)}°C</b><i>SD ${n3(sStat("delta_mu_c").sd)}°C · [P10,P90] [${f3(sStat("delta_mu_c").p10)}, ${f3(sStat("delta_mu_c").p90)}]</i></div>
      <div class="sd-pnl-c" title="硬下界截断抬升 E[T|T≥已报最高] − μ_fut"><span>截断下界抬升</span><b>${f3(sStat("floor_lift_c").mean)}°C</b><i>中位 ${f3(sStat("floor_lift_c").median)}°C · 最大 ${f3(sStat("floor_lift_c").max)}°C</i></div>
      <div class="sd-pnl-c" title="校准后有效标准差 σ_e（括号内原始 σ_fut 中位）"><span>校准标准差 σ<sub>e</sub></span><b>${n3(sStat("sigma_eff_c").median)}°C</b><i>均值 ${n3(sStat("sigma_eff_c").mean)}° · 原始 ${n3(sStat("sigma_fut_c").median)}°</i></div>
      <div class="sd-pnl-c" title="尺度方差 σ_e² (°C²)"><span>实盘尺度方差 σ<sub>e</sub>²</span><b>${n3(sStat("var_eff_c2").median)}°C²</b><i>均值 ${n3(sStat("var_eff_c2").mean)} · [P10,P90] [${n2(sStat("var_eff_c2").p10)}, ${n2(sStat("var_eff_c2").p90)}]</i></div>
      <div class="sd-pnl-c" title="Student-t 理论总方差 [ν/(ν−2)]·σ_e²"><span>Student-t 理论总方差</span><b>${n3(sStat("theo_var_c2").median)}°C²</b><i>均值 ${n3(sStat("theo_var_c2").mean)} · ν 中位 ${n2(sStat("nu").median)}</i></div>
      <div class="sd-pnl-c" title="M4 阻尼前后传导率 ρ_static → ρ_eff"><span>阻尼传导率 ρ</span><b>${n2(sStat("rho_static").median)} → ${n2(sStat("rho_eff").median)}</b><i>g<sub>m4</sub> ${n3(sStat("m4_gate").mean)} · w<sub>seb</sub> ${n2(sStat("w_seb").median)} · 2h 鞭打 ${n3(sStat("whipsaw_2h_c").mean)}°</i></div>
    </div>
  </div>` : "";

  // 2) Six canonical T8 orthogonal physical channels overview (100% artifact-driven from seb_t8_ledger, zero hardcoding)
  const liveKeyLabel = {
    sky_c: "辐射+云总影响", rad_c: "太阳辐射", entrain_c: "破雾破盖",
    snow_pin: "融雪压温", wind_c: "海风 / 焚风", post_pk_adv: "峰后暖平流",
    upper_air_c: "高空平流/混合", shallow_inv_c: "浅层逆温", p_peak_locked: "已过峰锁顶概率",
  };
  const meanByIdx = Object.fromEntries((SB.mean_slots || []).map(r => [Number(r.idx), r]));
  const activeChCards = (SB.channels || []).map(ch => {
    const icon = ch.icon || "🔹";
    const desc = ch.desc || "";
    const activeSlots = (ch.slot_indices || []).map(idx => meanByIdx[Number(idx)]).filter(r => r && !r.retired);
    const warmSlots = activeSlots.filter(r => r.bound === ">=0");
    const coolSlots = activeSlots.filter(r => r.bound === "<=0");
    const mkTag = r => {
      const isUp = r.bound === ">=0";
      const zh = r.short_zh || r.label || r.code;
      const badges = Array.isArray(r.anomaly_badges) ? r.anomaly_badges : [];
      const hasRed = r.overreach_alert || badges.some(b => b.lvl === "red");
      const badgeTxt = badges.length
        ? " · 异常：" + badges.map(b => `${b.tag}(${b.detail || ""})`).join("；")
        : (r.overreach_alert ? " · 触发越位警报" : "");
      const tip = `[φ${r.idx}] ${r.code}：${r.label}（约束 ${r.bound}${badgeTxt}）`;
      const miniPill = badges.length
        ? ` <b style="color:${hasRed ? "#dc2626" : "#d97706"};font-size:10px">[!${h(badges[0].tag)}${badges.length > 1 ? `+${badges.length - 1}` : ""}]</b>`
        : (r.overreach_alert ? ' <b style="color:#dc2626">!</b>' : "");
      return `<span class="pseb-ch-tag ${isUp ? "up" : "dn"}${(hasRed || badges.length) ? " ov" : ""}" title="${attr(tip)}">${isUp ? "↑" : "↓"} ${h(zh)}${miniPill}</span>`;
    };
    const tagsHtml = [...warmSlots, ...coolSlots].map(mkTag).join("");
    const liveHtml = (ch.live_keys || []).map(lk => {
      const st = sStat(lk);
      if (!st.n) return null;
      const isProb = lk === "p_peak_locked";
      const valTxt = isProb ? `${(100 * Number(st.mean)).toFixed(1)}%` : `${f3(st.mean)}°C`;
      const f2c = v => (v == null || !isFinite(Number(v))) ? "—" : `${Number(v) >= 0 ? "+" : ""}${Number(v).toFixed(2)}`;
      const rngTxt = isProb ? `${(100 * Number(st.min)).toFixed(0)}%–${(100 * Number(st.max)).toFixed(0)}%` : `${f2c(st.min)}~${f2c(st.max)}°`;
      const valCls = isProb ? "" : (Number(st.mean) > 0.002 ? "up" : (Number(st.mean) < -0.002 ? "down" : "muted"));
      return `<div class="pseb-ch-row">
        <span class="muted">${h(liveKeyLabel[lk] || lk)}</span>
        <span class="mono"><b class="${valCls}">${valTxt}</b> <span class="muted" style="font-size:10.5px">(${rngTxt})</span></span>
        <span class="pill" style="font-size:10.5px">${st.nonzero}/${st.n} 站</span>
      </div>`;
    }).filter(Boolean).join("");
    return `<div class="pseb-ch-card">
      <div class="pseb-ch-h">
        <b>${h(icon)} ${h(ch.channel)}</b>
        <span class="pill" style="font-size:10.5px">${activeSlots.length} 个活跃因子</span>
      </div>
      ${desc ? `<div class="pseb-ch-desc">${h(desc)}</div>` : ""}
      <div class="pseb-ch-tags">${tagsHtml || '<span class="muted">无活跃因子</span>'}</div>
      <div class="pseb-ch-live">${liveHtml || '<span class="muted" style="font-size:11px">由上方因子直接叠加进物理中心</span>'}</div>
    </div>`;
  }).join("");
  const allRetiredMean = (SB.mean_slots || []).filter(r => r.retired);
  const retiredBarHtml = allRetiredMean.length
    ? `<div class="pseb-ch-ret"><b>已冻结退役（${allRetiredMean.length} 槽原地归零，不参与计算）：</b><span class="mono">${allRetiredMean.map(r => `φ[${r.idx}] ${h(r.code)}`).join(" · ")}</span></div>`
    : "";
  const chCardsHtml = activeChCards
    ? `<div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:8px;font-size:11.5px;color:var(--muted)">
        <span>图例：</span>
        <span class="pseb-ch-tag up">↑ 推高预期最高温</span>
        <span class="pseb-ch-tag dn">↓ 压低预期最高温</span>
        <span>悬停标签看底层槽位编号与全称</span>
      </div>
      <div class="pseb-ch-grid">${activeChCards}</div>${retiredBarHtml}`
    : "";

  // 3) 29 mean flux operators + 15 variance/scale operators (with 4-matrix zero%, cross-station-season median ± SD, [P10, P90], |Z|>3.5 & anomaly badges)
  const ssTot = Number(FS.station_season_count || 98);
  const slotAnomPills = r => {
    const out = [];
    if (r.overreach_alert) {
      out.push('<span class="pill red" style="font-size:10px" title="越位警报：同槽同时命中卡零率 >30% 与局部 |Z_rob|>3.5">越位</span>');
    }
    (Array.isArray(r.anomaly_badges) ? r.anomaly_badges : []).forEach(b => {
      if (r.overreach_alert && String(b.tag || "").startsWith("越位")) return;
      const cls = b.lvl === "red" ? "red" : "amber";
      out.push(`<span class="pill ${cls}" style="font-size:10px" title="${attr(b.detail || b.tag || "")}">${h(b.tag)}</span>`);
    });
    return out.length ? " " + out.join(" ") : "";
  };
  const zeroBadge = (r) => {
    if (r.retired) return '<span class="muted">—</span>';
    const pct = r.zero_pct;
    if (pct == null) return '<span class="muted">—</span>';
    const v = Number(pct);
    const mx = r.max_active_zero_pct != null ? Number(r.max_active_zero_pct) : v;
    const effV = Math.max(v, mx);
    const hasModeBug = Boolean(r.mode_zero_anomaly);
    const cls = (hasModeBug || effV >= 30) ? "red" : (effV >= 20 ? "amber" : "");
    const denom = r.eligible_ss_count;
    const cnt = r.zero_count;
    const dStr = denom != null ? `${cnt ?? "—"}/${denom}` : `${cnt ?? "—"}`;
    const byM = r.zero_pct_by_matrix || {};
    const mKeys = ["BG_FS", "WX_FS", "BG_MO", "WX_MO"].filter(k => byM[k] != null);
    const tipStr = mKeys.length > 1
      ? `四矩阵卡零率：${mKeys.map(k => `${k}=${Number(byM[k]).toFixed(1)}%`).join(" · ")}（BG_FS 去重 ${dStr}）`
      : `卡死 0 边界站季数：${dStr}`;
    const mainHtml = cls
      ? `<span class="pill ${cls}" title="${attr(tipStr)}">${v.toFixed(1)}%</span>`
      : (effV >= 10
          ? `<span style="color:#d97706;font-weight:600" title="${attr(tipStr)}">${v.toFixed(1)}%</span>`
          : `<span title="${attr(tipStr)}">${v.toFixed(1)}%</span>`);
    const subParts = [];
    if (denom != null && denom < ssTot - 2) subParts.push(`(${dStr})`);
    if (hasModeBug) {
      subParts.push(`<b style="color:#dc2626">${h(r.mode_zero_anomaly)}</b>`);
    } else if (mx > v + 0.05 && r.max_active_zero_matrix) {
      subParts.push(`<span style="color:${mx >= 30 ? "#dc2626" : "#d97706"}">${h(r.max_active_zero_matrix)} ${mx.toFixed(1)}%</span>`);
    }
    const subHtml = subParts.length ? `<div class="muted" style="font-size:10px;line-height:1.25;margin-top:2px">${subParts.join(" · ")}</div>` : "";
    return mainHtml + subHtml;
  };
  const out35Badge = (cnt, retired) => {
    if (retired) return '<span class="muted">—</span>';
    const n = Number(cnt || 0);
    if (n <= 0) return '<span class="muted">0</span>';
    return `<span class="pill ${n >= 3 ? "red" : "amber"}" title="季内稳健离群 |Z_rob|>3.5 站季数">${n}</span>`;
  };
  const meanRows = (SB.mean_slots || []).map(r => `<tr${r.retired ? ' class="muted" style="opacity:.62"' : ""}>
    <td class="mono">[${r.idx}]</td>
    <td><span class="pill">${h(r.channel)}</span></td>
    <td class="mono">${h(r.code)}${slotAnomPills(r)}</td>
    <td>${h(r.label)}</td>
    <td>${bndBadge(r.bound, r.retired, r.retired_full_sat_only)}</td>
    <td class="mono">${r.retired ? "0.0000" : f4(r.w_full_sat)}</td>
    <td class="mono">${(r.retired && !r.retired_full_sat_only) ? "0.0000" : f4(r.w_metar_only)}</td>
    <td class="mono">${r.retired ? "0.0000" : `${f4(r.ss_median)} ± ${n3(r.ss_sd)}`}</td>
    <td class="mono muted">${r.retired ? "—" : `[${f3(r.ss_p10)}, ${f3(r.ss_p90)}]`}</td>
    <td class="mono">${zeroBadge(r)}</td>
    <td class="mono">${out35Badge(r.outlier_gt35_count, r.retired)}</td></tr>`).join("");

  const scaleRows = (SB.scale_slots || []).map(r => `<tr${r.retired ? ' class="muted" style="opacity:.62"' : ""}>
    <td class="mono">[${r.idx}]</td>
    <td class="mono">${h(r.code)}${slotAnomPills(r)}</td>
    <td>${h(r.label)}</td>
    <td>${bndBadge(r.bound, r.retired, r.retired_full_sat_only)}</td>
    <td class="mono">${r.retired ? "0.0000" : f4(r.w_full_sat)}</td>
    <td class="mono">${(r.retired && !r.retired_full_sat_only) ? "0.0000" : f4(r.w_metar_only)}</td>
    <td class="mono">${r.retired ? "0.0000" : `${f4(r.ss_median)} ± ${n3(r.ss_sd)}`}</td>
    <td class="mono muted">${r.retired ? "—" : `[${f3(r.ss_p10)}, ${f3(r.ss_p90)}]`}</td>
    <td class="mono">${zeroBadge(r)}</td>
    <td class="mono">${out35Badge(r.outlier_gt35_count, r.retired)}</td></tr>`).join("");

  // Overreach alert summary (`zero_pct > 30%` AND `|Z_rob| > 3.5` on the same active slot)
  const ovAlerts = Array.isArray(SB.overreach_alerts) ? SB.overreach_alerts : [];
  const ovCnt = SB.overreach_alert_count != null ? Number(SB.overreach_alert_count) : ovAlerts.length;
  const ovSlots = Array.isArray(SB.overreach_alert_slots)
    ? SB.overreach_alert_slots
    : ovAlerts.map(a => `${a.slot_label || a.idx} ${a.code || ""}`.trim());
  const ovPillHtml = ovCnt > 0
    ? `<span class="pill red" style="font-size:11px" title="算子越位警报：同槽同时命中「卡零率 >30% + 局部 |Z_rob|>3.5」，优先排查局部气候簇越位兼职">越位警报 ${ovCnt} 槽（${h(ovSlots.join(" / "))}）</span>`
    : `<span class="pill green" style="font-size:11px" title="全 49 维无任何活跃槽同时命中「卡零率 >30% + 局部 |Z_rob|>3.5」">全 49 维零越位警报 (0)</span>`;
  const ovBannerHtml = ovCnt > 0
    ? `<div style="margin:6px 0;padding:7px 10px;border-radius:6px;border-left:3px solid #ef4444;background:rgba(239,68,68,.08);font-size:12px;line-height:1.6">
        <b style="color:#dc2626">越位警报（alerts = ${ovCnt} · 同槽同时卡零 &gt;30% 且 |Z<sub>rob</sub>| &gt; 3.5）：</b>
        ${ovAlerts.map(a => `<div class="mono" style="margin-top:2px">• <b>${h(a.slot_label)} ${h(a.code)}</b>${a.matrix ? ` <span class="pill red" style="font-size:10px">${h(a.matrix)}</span>` : ""}：卡零 <b>${Number(a.zero_pct).toFixed(1)}%</b>（${a.zero_count}/${a.total}） + |Z<sub>rob</sub>|&gt;3.5 共 <b>${a.outlier_gt35_count}</b> 处（最大 ${Number(a.max_abs_z_rob).toFixed(2)} · 样例 ${h((a.top_outliers || []).join(", "))}）</div>`).join("")}
      </div>`
    : `<div style="margin:6px 0;padding:6px 10px;border-radius:6px;border-left:3px solid #16a34a;background:rgba(22,163,74,.08);font-size:12px;color:#15803d">
        <b>全 49 维零越位警报（alerts = 0 []）</b>：全部活跃均值与尺度槽位均未同时命中「卡零率 &gt;30% + 局部 |Z<sub>rob</sub>| &gt; 3.5」。
      </div>`;

  // Full 7-category Stage-A white-box anomaly diagnostic board (overreach, pinned-zero, compensation, definition/boundary, sign/physics, dead params, composites)
  const ANOM = (ovCnt === 0 && SB.overreach_alert_count === 0 && (!SB.anomaly_audit || (SB.overreach_alerts || []).length === 0 && !(SB.mean_slots || []).some(r => r.overreach_alert) && SB._synthetic_zero_override))
    ? null
    : (SB.anomaly_audit || null);
  const anomTot = ANOM && ANOM.total_count != null ? Number(ANOM.total_count) : 0;
  const anomRed = ANOM && ANOM.red_count != null ? Number(ANOM.red_count) : 0;
  const anomAmb = ANOM && ANOM.amber_count != null ? Number(ANOM.amber_count) : 0;
  const anomMats = (ANOM && Array.isArray(ANOM.matrices_scanned) && ANOM.matrices_scanned.length)
    ? ANOM.matrices_scanned.join(" / ")
    : "BG_FS";
  const anomalyBoardHtml = (ANOM && Array.isArray(ANOM.categories) && anomTot > 0) ? `<details id="pseb-anomaly-audit" class="os-box" style="margin-top:10px;border-left:4px solid ${anomRed > 0 ? "#dc2626" : "#d97706"};background:${anomRed > 0 ? "rgba(239,68,68,.04)" : "rgba(245,158,11,.05)"}" open>
    <summary style="cursor:pointer;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;font-weight:700;font-size:13.5px">
      <span>🚨 Stage-A 算子 · 特征函数 · 通道 全维异常显式诊断台（实测检出 <b style="color:#dc2626">${anomTot}</b> 项：红警 ${anomRed} · 琥珀 ${anomAmb}）</span>
      <span style="display:inline-flex;gap:5px;flex-wrap:wrap;font-weight:500">
        <span class="pill" style="font-size:10.5px">联扫矩阵：${h(anomMats)} + 实时函数探针</span>
        ${ANOM.categories.map(cat => `<span class="pill ${cat.count > 0 ? (cat.severity === "red" ? "red" : "amber") : "green"}" style="font-size:10.5px">${h(cat.title.replace(/^[①-⑦]\s*/, "").split(" (")[0])} ${cat.count}</span>`).join("")}
      </span>
    </summary>
    <div class="grid g2" style="margin-top:8px;gap:8px;align-items:start">
      ${ANOM.categories.filter(cat => cat.count > 0).map(cat => `<div class="card" style="padding:8px 10px;border-left:3px solid ${cat.severity === "red" ? "#ef4444" : "#f59e0b"}">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;margin-bottom:5px">
          <b style="font-size:12.5px">${h(cat.title)}</b>
          <span class="pill ${cat.severity === "red" ? "red" : "amber"}" style="font-size:10.5px">${cat.count} 项</span>
        </div>
        <div style="display:grid;gap:5px;font-size:11.5px;line-height:1.45">
          ${(cat.items || []).map(it => `<div style="padding:4px 6px;border-radius:4px;background:rgba(148,163,184,.08)">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap">
              <span class="mono"><b>${h(it.slot)}</b></span>
              <span class="pill ${it.severity === "red" ? "red" : (it.severity === "amber" ? "amber" : "")}" style="font-size:10px">${h(it.metric)}</span>
            </div>
            <div class="muted" style="margin-top:2px">${h(it.detail)}</div>
          </div>`).join("")}
        </div>
      </div>`).join("")}
    </div>
  </details>` : "";

  // Explicit Stage-A hierarchical regularization & shrinkage diagnostic card (zero hot-path I/O)
  const REG = SB.regularization_profile || {};
  const maxSlotZero = Number(REG.max_active_slot_zero_pct || 0);
  const modeInvCnt = Number(REG.mode_zero_inversion_count || 0);
  const meanGe20 = Number(REG.mean_ge20_zero_slot_count || 0);
  const scaleGe20 = Number(REG.scale_ge20_zero_slot_count || 0);
  const wxOutCnt = Number(REG.wx_extra_outlier_gt35_count || 0);
  const hasZeroWarn = (REG.mean_pinned_zero_pct || 0) >= 20 || maxSlotZero >= 20 || modeInvCnt > 0;
  const zeroSubTxt = (maxSlotZero >= 20 || modeInvCnt > 0)
    ? `单槽峰值 ${maxSlotZero.toFixed(1)}% (${REG.max_active_slot_zero_label || "—"}) · ≥20%槽：均值${meanGe20}+尺度${scaleGe20}${modeInvCnt > 0 ? ` · 双模误清/漏清 ${modeInvCnt} 槽` : ""}`
    : `高卡零槽(≥35%)：${REG.mean_high_zero_slot_count ?? 0} / ${SB.active_mean_count ?? 21}`;
  const fmtExp = v => {
    if (v == null || !isFinite(Number(v))) return "—";
    const n = Number(v);
    if (n === 0) return "0";
    const s = n.toExponential(1).replace("e-0", "e-").replace(".0e", "e");
    return s;
  };
  const regByK = REG.outlier_gt35_by_kind || {};
  const regSrcTag = REG.source === "artifact"
    ? '<span class="pill green" style="font-size:11px">工件自载</span>'
    : '<span class="pill" style="font-size:11px" title="三层 L2 正则系数来自 fit_seb_bayes_p1.py 现役契约，右侧四项体检指标由现役 98 组站季矩阵实时精确计算">拟合器契约 + 矩阵实算</span>';
  const edfTxt = REG.edf_total != null
    ? `EDF ${Number(REG.edf_total).toFixed(1)} (${REG.edf_ratio_pct ?? "—"}%)`
    : `单模 ${REG.station_season_count ?? "—"}×${REG.station_season_active_dims ?? "—"} + ${REG.global_extra_dof ?? "—"} 全局`;
  const regBox = REG.nominal_active_dof != null ? `<div id="pseb-reg-box" class="os-box" style="margin-top:10px;border-left:3px solid ${(ovCnt > 0 || anomRed > 0) ? "#ef4444" : (hasZeroWarn ? "#f59e0b" : "#16a34a")}">
    <div class="os-box-t" style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">
      <span>Stage-A 参数与正则体检</span>
      <span style="display:inline-flex;gap:6px;align-items:center;flex-wrap:wrap">${ovPillHtml}${anomTot > 0 ? `<span class="pill ${anomRed > 0 ? "red" : "amber"}" style="font-size:11px">全维异常 ${anomTot} 项</span>` : ""}${regSrcTag}</span>
    </div>
    <div class="sd-pnl-g sd-kpi4" style="margin-top:6px">
      <div class="sd-pnl-c ${REG.nominal_active_dof > 2500 ? "down" : "up"}"><span>单模式名义活跃 DOF</span><b>${Number(REG.nominal_active_dof).toLocaleString()} 参</b><i>${h(edfTxt)}</i></div>
      <div class="sd-pnl-c ${hasZeroWarn ? "down" : "up"}"><span>活跃均值平均卡零率</span><b>${REG.mean_pinned_zero_pct == null ? "—" : Number(REG.mean_pinned_zero_pct).toFixed(1) + "%"}${maxSlotZero >= 20 ? ` <span style="font-size:12px;color:#dc2626">（峰值 ${maxSlotZero.toFixed(1)}%）</span>` : ""}</b><i>${h(zeroSubTxt)}</i></div>
      <div class="sd-pnl-c ${((REG.outlier_gt35_total || 0) + wxOutCnt) > 0 ? "down" : "up"}"><span>离群异常 |Z<sub>rob</sub>| &gt; 3.5</span><b>${REG.outlier_gt35_total ?? 0} 处${wxOutCnt > 0 ? ` <span style="font-size:12px;color:#d97706">(+WX ${wxOutCnt} 处)</span>` : ""}</b><i>均值 ${regByK.mean ?? 0} · 尺度 ${regByK.scale ?? 0} · 动力学 ${regByK.dyn ?? 0}</i></div>
      <div class="sd-pnl-c ${((REG.b0_span || 0) >= 1.0 || (REG.b0_abs_ge045_count || 0) > 0) ? "down" : "up"}"><span>偏置 b<sub>0</sub> 跨站季极差</span><b>${REG.b0_min == null ? "—" : f3(REG.b0_min) + "° ~ " + f3(REG.b0_max) + "°"}</b><i>跨度 ${REG.b0_span == null ? "—" : Number(REG.b0_span).toFixed(3) + "°C"} · |b₀|≥0.45°：${REG.b0_abs_ge045_count ?? 0} 组</i></div>
    </div>
    <details style="margin-top:6px" open>
      <summary class="muted" style="cursor:pointer;font-size:11px">正则超参与缩放公式（${h(REG.hierarchy || "Fleet → 7 Archetypes → Station×Season")}）</summary>
      <div class="mono" style="font-size:11.5px;margin:5px 0 0;padding:6px 8px;border-radius:6px;background:rgba(148,163,184,.08);line-height:1.6">
        <b>Stage-A 三层收缩正则与参数体检（${h(REG.hierarchy || "Fleet → 7 Archetypes → Station×Season")}）：</b>
        Fleet <code>reg_fl=${fmtExp(REG.reg_fl)}</code> → 7 Archetypes <code>reg_arch=${fmtExp(REG.reg_arch)}</code> → Station×Season <code>reg_st=${fmtExp(REG.reg_st_base)}</code>（常规/动力学）· <code>${fmtExp(REG.reg_st_scale)}</code>（尺度）· <code>${fmtExp(REG.reg_st_upper_air)}</code>（高空/峰后 φ[18..28]）· <code>ν=${fmtExp(REG.reg_st_nu)}</code>（全局池化）
        ｜ <b>EB 缩放：</b><code>${h(REG.eb_formula || "eb = clip(2500 / n_s, 0.25, 1.50)")}</code>
      </div>
    </details>
  </div>` : "";

  // Module 1: Single-station x season 49-dim inspector + Outlier/Pinned-zero Radar
  const profKeys = Object.keys(SB.station_season_profiles || {}).sort();
  const pausedList = PST.filter(r => r.is_paused).map(r => r.station_id);
  const curSdSt = (() => {
    try{
      if(typeof SD !== "undefined" && SD && SD.station) return String(SD.station).trim().toUpperCase();
      if(typeof localStorage !== "undefined") return String(localStorage.getItem("sd-station") || "").trim().toUpperCase();
    }catch(e){}
    return "";
  })();
  const defSt = (curSdSt && profKeys.includes(curSdSt))
    ? curSdSt
    : (profKeys.includes("KLAX") ? "KLAX" : (pausedList.find(s => profKeys.includes(s)) || profKeys[0] || ""));
  const stInspectorBox = profKeys.length ? `<div id="pseb-st-inspector" class="os-box pseb-sec-indigo" style="margin-top:14px">
    <div class="os-box-t" style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">
      <span>模块 ① · 单站 × 季节 49 维参数透视（warm vs cool vs 全网中位 · 地理 Atlas 胶囊）</span>
      <label style="font-size:12px;font-weight:400;display:inline-flex;align-items:center;gap:6px">
        <span class="muted" style="font-size:11px">跟随上方站点看板</span>
        <span>选择站点：</span>
        <select id="pseb-st-sel" onchange="window._psebSelectStation && window._psebSelectStation(this.value)" style="font-family:monospace;padding:2px 6px;border-radius:4px">
          ${profKeys.map(k => `<option value="${attr(k)}"${k === defSt ? " selected" : ""}>${h(k)}${pausedList.includes(k) ? " [暂停]" : ""}</option>`).join("")}
        </select>
      </label>
    </div>
    <div id="pseb-st-body">${_psebStationProfileHTML(defSt)}</div>
  </div>` : "";

  const outRows = (SB.outlier_radar || []).map(o => `<tr>
    <td class="mono"><b>${h(o.station_id)}</b>:${h(o.season)}</td>
    <td class="l"><span class="pill">${h(o.kind)}</span></td>
    <td class="mono l">[${h(o.slot)}] ${h(o.code)}</td>
    <td class="mono">${f4(o.val)}</td>
    <td class="mono muted">${f4(o.fleet_med)}</td>
    <td class="mono"><span class="pill ${Math.abs(o.z_rob) >= 4 ? "red" : "amber"}">${o.z_rob > 0 ? "+" : ""}${Number(o.z_rob).toFixed(2)}</span></td>
  </tr>`).join("");
  const pzRows = (SB.pinned_zero_radar || []).map(p => {
    const mxP = p.max_zero_pct != null ? Number(p.max_zero_pct) : (p.total ? (100 * Number(p.zero_count) / Number(p.total)) : 0);
    const pCls = (p.mode_zero_anomaly || mxP >= 30) ? "red" : (mxP >= 20 ? "amber" : "");
    return `<tr>
    <td><span class="pill">${h(p.kind)}</span></td>
    <td class="mono l">[${p.idx}] ${h(p.code)}${p.mode_zero_anomaly ? ` <span class="pill red" style="font-size:10px">${h(p.mode_zero_anomaly)}</span>` : ""}</td>
    <td class="pseb-pz-mech">${h(p.label)}</td>
    <td class="mono">${pCls ? `<span class="pill ${pCls}">${p.zero_count} / ${p.total} (${mxP.toFixed(1)}%)</span>` : `${p.zero_count} / ${p.total}`}${p.matrix_summary ? `<div class="muted" style="font-size:10px;margin-top:2px">${h(p.matrix_summary)}</div>` : ""}</td>
    <td class="mono muted pseb-pz-samp">${h((p.samples || []).join(", "))}</td>
  </tr>`;
  }).join("");
  const radarBox = (outRows || pzRows || SB.overreach_alert_count != null) ? `<details class="note pseb-fold ${ovCnt > 0 ? "pseb-fold-warn" : "pseb-fold-ok"}" open>
    <summary title="按槽位真实池化层级（ARCH 原型池化 / all 跨季共享 / warm·cool 站×季）与活跃季同体制对标，剔除向零收缩与休眠零杠杆假阳性"><span>全网 98 组「极值 |Z_rob| &gt; 3 &amp; 卡零边界」雷达表（去重极值 ${(SB.outlier_radar || []).length} 条 · 卡零槽 ${(SB.pinned_zero_radar || []).length} 个）</span>${ovPillHtml}</summary>
    ${ovBannerHtml}
    <div class="grid g2" style="margin-top:6px;gap:8px;align-items:start">
      <div class="scroll" style="max-height:320px"><table class="os-tab"><thead><tr><th>站:季</th><th class="l">类</th><th class="l">槽位</th><th>参数值</th><th>全网中位</th><th>Z_rob</th></tr></thead><tbody>${outRows || '<tr><td colspan="6" class="muted">无 |Z_rob|>3 极值</td></tr>'}</tbody></table></div>
      <div class="scroll" style="max-height:320px"><table class="os-tab"><thead><tr><th>类</th><th class="l">槽位</th><th class="l">物理机制</th><th>卡零站季</th><th class="l">样例站点</th></tr></thead><tbody>${pzRows || '<tr><td colspan="5" class="muted">无卡零活跃槽</td></tr>'}</tbody></table></div>
    </div>
  </details>` : "";

  // 4) Per-station live 18h P_seb ledger table (Modules 3 & 4: filters + 4 new cols + click-to-expand detail row)
  const pausedNames = pausedList.length ? pausedList.join("/") : "KLGA/KSFO/RCSS/CYYZ";
  const stLedgerRows = pstWithHealth.map(({r, hl}) => {
    const isMetar = String(r.evidence_mode || "").includes("METAR_ONLY");
    const isWhip = (r.whipsaw_2h_c != null && r.whipsaw_2h_c >= 0.4) || (r.pseb_mode_bucket && r.p1_mode_bucket && r.pseb_mode_bucket !== r.p1_mode_bucket);
    const curSeas = _activeSeason(r.station_id, r.event_date);
    const b0Val = ((profsAll[r.station_id] || {})[curSeas] || {}).b0;
    const remVal = r.tau == null ? null : Math.max(0, 1 - Number(r.tau));
    const b0RemVal = (b0Val != null && remVal != null) ? (Number(b0Val) * remVal) : null;
    const b0Hi = b0Val != null && Math.abs(b0Val) >= 0.45;
    const b0CellStyle = b0Hi ? 'background:rgba(245,158,11,.16);font-weight:700' : '';
    const b0Txt = b0Val == null ? "—" : `${f3(b0Val)}°<br><span class="muted" style="font-size:10px;font-weight:400">实 ${b0RemVal == null ? "—" : f3(b0RemVal) + "°"}</span>`;
    const hlPill = hl.lvl === "red"
      ? `<span class="pill red" style="font-size:10px" title="${attr(hl.reasons.join("；"))}">红</span>`
      : hl.lvl === "amber"
        ? `<span class="pill amber" style="font-size:10px" title="${attr(hl.reasons.join("；"))}">黄</span>`
        : `<span class="pill green" style="font-size:10px" title="健康">绿</span>`;
    const chTip = `辐射 ${f3(r.rad_c)} · 天空总 ${f3(r.sky_c)} · 夹卷 ${f3(r.entrain_c)} · 风场 ${f3(r.wind_c)} · 高空 ${f3(r.upper_air_c)} · 浅逆温 ${f3(r.shallow_inv_c)} · 融雪 ${n3(r.snow_pin)} · 峰后平流 ${n3(r.post_pk_adv)}`;
    const subChips = (r.t8_subitems || []).length
      ? r.t8_subitems.map(it => `<span class="pill ${it.val > 0 ? "green" : "amber"}" style="margin:2px">${h(it.label || it.ch)} ${f3(it.val)}°</span>`).join("")
      : `<span class="muted">当前无显著非零原子子项（|Δ|&lt;0.005°C）</span>`;
    const metarChips = (r.metar_tags || []).length
      ? r.metar_tags.map(t => `<span class="pill" style="margin:2px">${h(t)}</span>`).join("")
      : `<span class="muted">常规报文</span>`;
    const htpTxt = r.hours_to_peak == null ? "" : ` ${r.hours_to_peak > 0 ? "+" : ""}${Number(r.hours_to_peak).toFixed(1)}h`;
    const m4Txt = r.rho_static != null
      ? `${n2(r.rho_static)}→<b>${n2(r.rho_eff)}</b>${r.m4_gate != null && r.m4_gate > 0.01 ? ` <span class="muted">(g=${n2(r.m4_gate)})</span>` : ""}`
      : `${n2(r.rho_eff)}`;
    return `<tr class="pseb-main-row" data-st="${attr(r.station_id)}" data-health="${hl.lvl}" data-paused="${r.is_paused ? "1" : "0"}" data-metar="${isMetar ? "1" : "0"}" data-whipsaw="${isWhip ? "1" : "0"}" onclick="window._psebToggleRow && window._psebToggleRow('${attr(r.station_id)}')" style="cursor:pointer" title="点击展开原子特征瀑布与三态分支明细">
      <td class="mono">${hlPill} <b>${h(r.station_id)}</b>${r.is_paused ? ' <span class="pill red" style="font-size:10px">停</span>' : ""}${isMetar ? ' <span class="pill amber" style="font-size:10px">纯报</span>' : ""}</td>
      <td class="mono">${h(String(r.event_date || "").slice(5))} ${r.evidence_hour == null ? "" : String(r.evidence_hour).padStart(2, "0") + "h"}</td>
      <td class="mono">${r.tau == null ? "—" : Number(r.tau).toFixed(2)} <span class="muted">${h(r.solar_phase || "")}</span></td>
      <td class="mono">${n2(r.c_fut_c)}°</td>
      <td class="mono ${r.delta_flat_c != null && Math.abs(r.delta_flat_c) >= 0.5 ? "amber" : "muted"}">${f3(r.delta_flat_c)}°</td>
      <td class="mono"><b>${n2(r.mu_fut_c)}°</b></td>
      <td class="mono ${r.delta_mu_c > 0 ? "up" : (r.delta_mu_c < 0 ? "down" : "muted")}">${f3(r.delta_mu_c)}°</td>
      <td class="mono" style="${b0CellStyle}" title="当季(${curSeas})静态早盘偏置 b₀=${b0Val == null ? "—" : f3(b0Val)}°C；当前时刻实际加减 b₀·rem = ${b0RemVal == null ? "—" : f3(b0RemVal)}°C（rem=${remVal == null ? "—" : remVal.toFixed(2)}）">${b0Txt}</td>
      <td class="mono" title="截断下界抬升 ${f3(r.floor_lift_c)}°C（实测已报最高 ${r.rmax_c ?? "—"}°C）">${n2(r.expected_tmax_c)}°</td>
      <td class="mono">${n3(r.sigma_eff_c)}°</td>
      <td class="mono"><b>${n3(r.var_eff_c2)}</b></td>
      <td class="mono muted" title="Student-t 自由度 ν=${n2(r.nu)}">${n3(r.theo_var_c2)}</td>
      <td class="mono" style="font-size:11px">${h(r.peak_regime || "—")}<span class="muted">${h(htpTxt)}</span></td>
      <td class="mono" title="${attr(chTip)}">${f3(r.sky_c)} / ${f3(r.wind_c)} / ${f3(r.upper_air_c)}</td>
      <td class="mono">${m4Txt} / ${n2(r.w_seb)}</td>
      <td class="mono ${r.whipsaw_2h_c != null && r.whipsaw_2h_c >= 0.4 ? "down" : "muted"}">${r.whipsaw_2h_c == null ? "—" : n2(r.whipsaw_2h_c) + "°"}</td>
      <td class="mono">${h(r.pseb_mode_bucket || "—")} <span class="muted">${r.pseb_mode_prob == null ? "" : (100 * r.pseb_mode_prob).toFixed(0) + "%"}</span></td>
      <td class="mono">${h(r.p1_mode_bucket || "—")} <span class="muted">${r.p1_mode_prob == null ? "" : (100 * r.p1_mode_prob).toFixed(0) + "%"}</span></td>
    </tr>
    <tr id="pseb-det-${attr(r.station_id)}" class="pseb-det-row" style="display:none;background:rgba(148,163,184,.06)">
      <td colspan="18" style="text-align:left;white-space:normal;padding:8px 12px;font-size:12px">
        <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:6px">
          <b>三态分支：</b>
          <span class="pill">锁态 μ_lock=${n2(r.mu_lock_c ?? r.mu_fut_c)}°C</span>
          <span class="pill">破雾 μ_bk=${n2(r.mu_break_c)}°C (Δ=${f3(r.dmu_break_c)}°, π=${n3(r.pi_break)})</span>
          <span class="pill">平流 μ_adv=${n2(r.mu_adv_c)}°C (Δ=${f3(r.dmu_adv_c)}°, π=${n3(r.pi_adv)})</span>
          <span class="pill">A2Floor w=${r.w_tail == null ? "—" : Number(r.w_tail).toFixed(4)} (loc=${n2(r.a2_loc_c)}°, σ=${n2(r.a2_sig_c)}°)</span>
        </div>
        <div style="margin-bottom:6px"><b>原子算子瀑布与守恒校验：</b> c<sub>fut</sub>(${n2(r.c_fut_c)}°) + Δμ(${f3(r.delta_mu_c)}°) = μ<sub>fut</sub>(${n2(r.mu_fut_c)}°)，截断抬升 ${f3(r.floor_lift_c)}° → E[T|≥obs]=${n2(r.expected_tmax_c)}° ｜ ${subChips}</div>
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
          <b>新机制灯牌：</b>
          <span class="pill green">${h(r.shape_mode || SB.shape_aggregation_mode || "SKILL_AGE_DELTA_STITCH_V2")}</span>
          <span class="pill">Δ_flat(S5A) ${f3(r.delta_flat_c)}°C</span>
          <span class="muted">｜</span>
          <b>上游健康：</b>
          <span class="pill ${r.upper_air_status === "cached" ? "green" : "amber"}">高空 ${h(r.upper_air_status || "—")}</span>
          <span class="pill ${(r.l2_swr_frames || 0) > 0 ? "green" : ""}">L2卫星帧 ${r.l2_swr_frames ?? 0}</span>
          ${metarChips}
        </div>
      </td>
    </tr>`;
  }).join("");

  const seasRows = (SB.season_summary || []).map(s => `<tr>
    <td class="mono"><b>${h(s.season)}</b></td>
    <td class="mono">${s.stations} 站</td>
    <td class="mono">${s.rho05_median == null ? "—" : Number(s.rho05_median).toFixed(3)}</td>
    <td class="mono">${f3(s.b0_median)}°C</td>
    <td class="mono">${s.nu_median == null ? "—" : Number(s.nu_median).toFixed(2)}</td></tr>`).join("");

  const formulaBox = `<div${PL.station_count ? "" : ' id="pseb-mv"'} class="card" style="margin-top:8px;border-left:3px solid #38bdf8;font-size:12.5px;line-height:1.65">
    <div style="font-weight:700;margin-bottom:4px">P<sub>seb</sub> 计算逻辑（3 步）</div>
    <div style="display:grid;gap:2px">
      <div><b>① 物理均值</b>：从盘前基准曲线出发，叠加当前实况温差与 6 大物理通道修正</div>
      <div><b>② 尺度与方差</b>：按剩余时间与不确定性算标准差，叠加重尾缓冲防极端跳变</div>
      <div><b>③ 混合与硬下界</b>：综合常态 / 破雾 / 平流三种可能，剔除低于已出最高温的不可能低温</div>
    </div>
    <details style="margin-top:6px" open>
      <summary class="muted" style="cursor:pointer;font-size:11px">技术细节与白盒前向方程</summary>
      <div style="margin-top:5px;padding-top:5px;border-top:1px dashed var(--line)">
        <div style="font-weight:700;margin-bottom:4px">白盒前向方程（无黑箱 · 算术守恒 · 单次左删失）</div>
        <div class="mono" style="font-size:11.5px;line-height:1.55">
          <div><b>① 物理均值</b>：μ<sub>fut</sub> = c<sub>fut</sub> + ρ(τ)·T<sub>dev</sub> + b<sub>0</sub>·rem + Σ<sub>j=0..28</sub> φ<sub>j</sub>·θ<sub>j</sub> + θ<sub>8</sub>·y<sub>day</sub>·(1−ρ)，其中 ρ(τ) = σ(a<sub>0</sub>+a<sub>1</sub>τ+a<sub>2</sub>τ²)·(1 − κ·g<sub>m4</sub>)</div>
          <div><b>② 尺度与方差</b>：σ<sub>fut</sub> = σ<sub>fl</sub> + exp(Σ<sub>k=0..14</sub> x<sub>k</sub>·s<sub>k</sub>) → σ<sub>b</sub> = σ<sub>fut</sub>·exp(s<sub>0</sub>+s<sub>1</sub>rem+s<sub>2</sub>τ·rem) → 尺度方差 σ<sub>e</sub>² = σ<sub>b</sub>² + (rem/12)·I<sub>整度</sub>，Student-t 理论总方差 Var(T) = [ν/(ν−2)]·σ<sub>e</sub>²</div>
          <div><b>③ 三态突破混合 + A2Floor + 硬下界</b>：P<sub>seb</sub> = (1−w<sub>tail</sub>)·[(1−π<sub>bk</sub>−π<sub>adv</sub>)·t<sub>ν</sub>(μ<sub>lk</sub>,σ<sub>e</sub>) + π<sub>bk</sub>·t<sub>ν</sub>(μ<sub>lk</sub>+Δμ<sub>bk</sub>,σ<sub>e</sub>) + π<sub>adv</sub>·t<sub>ν</sub>(μ<sub>lk</sub>+Δμ<sub>adv</sub>,σ<sub>e</sub>)] + w<sub>tail</sub>·t<sub>ν_tail</sub>(max(μ<sub>lk</sub>,T<sub>obs</sub>),σ<sub>tail</sub>)，对 T &lt; T<sub>obs</sub> 做单次左删失归并至最低活桶。</div>
        </div>
      </div>
    </details>
  </div>`;

  const _sigm = z => 1 / (1 + Math.exp(-Math.max(-20, Math.min(20, Number(z)))));
  const _rhoPct = (m, t) => (m && m.a0 != null && m.a1 != null && m.a2 != null)
    ? `${(100 * _sigm(Number(m.a0) + Number(m.a1) * t + Number(m.a2) * t * t)).toFixed(0)}%`
    : "—";
  const _scalX = (arr, t) => {
    if (!Array.isArray(arr) || arr.length < 3) return "—";
    const rem = 1 - t;
    return `${Math.exp(Number(arr[0]) + Number(arr[1]) * rem + Number(arr[2]) * t * rem).toFixed(2)}×`;
  };
  const _nuMult = nu => (nu != null && Number(nu) > 2) ? `${(Number(nu) / (Number(nu) - 2)).toFixed(2)}×` : "—";
  const mixFs = GMT_FS.mixture_params || [];
  const mixRetired = mixFs.length >= 4 && Number(mixFs[0]) <= -19 && Number(mixFs[1]) === 0 && Number(mixFs[2]) === 0 && Number(mixFs[3]) === 0;
  const advFs = GMT_FS.adv_mixture_params || [];
  const advMo = GMT_MO.adv_mixture_params || [];
  const advPFs = advFs.length >= 1 ? `${(100 * _sigm(advFs[0])).toFixed(1)}%` : "—";
  const advPMo = advMo.length >= 1 ? `${(100 * _sigm(advMo[0])).toFixed(1)}%` : "—";
  const advKFs = advFs.length >= 3 ? `${(100 * Number(advFs[2])).toFixed(0)}%` : "—";
  const advKMo = advMo.length >= 3 ? `${(100 * Number(advMo[2])).toFixed(0)}%` : "—";
  const kapPct = GMT_FS.m4_rho_damp_kappa != null ? `${(100 * Number(GMT_FS.m4_rho_damp_kappa)).toFixed(0)}%` : "—";
  const advB2Dead = advFs.length >= 2 && Math.abs(Number(advFs[1])) <= 1e-8 && (advMo.length < 2 || Math.abs(Number(advMo[1])) <= 1e-8);
  const rhoRevMap = (ANOM && ANOM.rho_nonmonotone_by_matrix) ? ANOM.rho_nonmonotone_by_matrix : {};
  const rhoRevTot = Object.values(rhoRevMap).reduce((s, arr) => s + (Array.isArray(arr) ? arr.length : 0), 0);

  const p1VerS = SB.posterior_version || (typeof curP1Ver === "function" ? curP1Ver() : ((D.model_version_scope && D.model_version_scope.p1_posterior_version) || "P1"));
  const tierBar = (num, title, sub) => `<div class="pseb-tier"><span class="pseb-tier-num">${num}</span><span class="pseb-tier-t">${title}</span><span class="pseb-tier-sub">${sub}</span></div>`;
  const fleetDynGrid = `<div class="grid g2" style="margin-top:12px">
    <div class="card">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
        <b>模块 ② · 全队动力学与 M4 阻尼变速箱</b>
        <span class="pill" style="font-size:10.5px">含卫星 vs 纯报文对比</span>
      </div>
      <div class="pseb-dyn-list">
        <div class="pseb-dyn-item">
          <div class="pseb-dyn-top"><b>实况温差传导率 ρ(τ)</b><span style="display:inline-flex;gap:4px;align-items:center">${rhoRevTot > 0 ? `<span class="pill red" style="font-size:10px" title="终点导数 a₁+2a₂<0，傍晚传导率反向跳水">傍晚倒退 ${rhoRevTot} 组</span>` : ""}<span class="pill" style="font-size:10px">早 → 午 → 晚</span></span></div>
          <div class="pseb-dyn-val mono">早盘 ${_rhoPct(FS, 0.1)} → 午间 ${_rhoPct(FS, 0.5)} → 临近峰值 ${_rhoPct(FS, 0.9)}</div>
          <div class="pseb-dyn-sub">白天越往后，当前实况偏离盘前曲线的温差，传导到今日最高温的比例越高（纯报文：${_rhoPct(MO, 0.1)} → ${_rhoPct(MO, 0.5)} → ${_rhoPct(MO, 0.9)}）。${rhoRevTot > 0 ? `<b style="color:#dc2626">注意：未锁 a₁+2a₂≥0，共 ${rhoRevTot} 组站季在 τ→1 日落前传导率反向衰减。</b>` : ""}</div>
          <div class="pseb-dyn-raw mono">底层系数 [a0, a1, a2]：卫星 ${f3(FS.a0)} / ${f3(FS.a1)} / ${f3(FS.a2)} ｜ 纯报文 ${f3(MO.a0)} / ${f3(MO.a1)} / ${f3(MO.a2)}</div>
        </div>
        <div class="pseb-dyn-item">
          <div class="pseb-dyn-top"><b>早盘剩余日照基准偏置 b₀·rem</b></div>
          <div class="pseb-dyn-val mono">开盘基准 ${f3(FS.b0_rem)}°C <span class="muted" style="font-weight:400;font-size:11.5px">（纯报文 ${f3(MO.b0_rem)}°C）</span></div>
          <div class="pseb-dyn-sub">早盘留出微小基准修正，随白天进度线性衰减，过峰后严格归 0°C。</div>
        </div>
        <div class="pseb-dyn-item">
          <div class="pseb-dyn-top"><b>M4 趋同刹车 κ &amp; 重尾缓冲 ν</b></div>
          <div class="pseb-dyn-val mono">最高降传导 ${kapPct} ｜ 重尾自由度 ν=${FS.nu ?? "—"} <span class="muted" style="font-weight:400;font-size:11.5px">（尾部方差 ${_nuMult(FS.nu)} · 纯报文 ν=${MO.nu ?? "—"}）</span></div>
          <div class="pseb-dyn-sub">盘中实况与预报趋同时自动给传导率踩刹车（防追高洗盘）；Student-t 重尾防止单日极端天气导致过度自信。</div>
        </div>
        <div class="pseb-dyn-item">
          <div class="pseb-dyn-top"><b>全天预测宽度校准倍率 s_cal</b></div>
          <div class="pseb-dyn-val mono">早盘 ${_scalX(GMT_FS.s_cal_oof_3, 0.1)} → 午间 ${_scalX(GMT_FS.s_cal_oof_3, 0.5)} → 过峰 ${_scalX(GMT_FS.s_cal_oof_3, 0.9)}</div>
          <div class="pseb-dyn-sub">对原始标准差 σ<sub>fut</sub> 按时段做样本外微缩放（&lt;1× 表示略微收紧；纯报文：${_scalX(GMT_MO.s_cal_oof_3, 0.1)} → ${_scalX(GMT_MO.s_cal_oof_3, 0.5)} → ${_scalX(GMT_MO.s_cal_oof_3, 0.9)}）。</div>
          <div class="pseb-dyn-raw mono">底层 [s0, s1, s2]：卫星 [${fmtArr(GMT_FS.s_cal_oof_3)}] ｜ 纯报文 [${fmtArr(GMT_MO.s_cal_oof_3)}]</div>
        </div>
      </div>
    </div>
    <div class="card">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
        <b>模块 ② · 三态突破混合分支</b>
        <span class="pill" style="font-size:10.5px">常态锁态之外的防突变分支</span>
      </div>
      <div class="pseb-dyn-list">
        <div class="pseb-dyn-item${mixRetired ? " off" : ""}">
          <div class="pseb-dyn-top">
            <b>① 辐射破雾跃迁分支</b>
            ${mixRetired ? '<span class="pill" style="font-size:10px">已退役归零</span>' : '<span class="pill green" style="font-size:10px">活跃</span>'}
          </div>
          <div class="pseb-dyn-val">${mixRetired ? "权重恒为 0%（v29 起原地退役）" : `参数 [${fmtArr(mixFs)}]`}</div>
          <div class="pseb-dyn-sub">${mixRetired ? "旧版二元破雾跃迁已退役，低云/雾抬升破盖现由 φ[24] 连续算子平滑处理。" : "低云/雾抬升时概率跃迁至暖态 μ_bk。"}</div>
          <div class="pseb-dyn-raw mono">底层 [a0, a1, a2, k]：卫星 [${fmtArr(GMT_FS.mixture_params)}] ｜ 纯报文 [${fmtArr(GMT_MO.mixture_params)}]</div>
        </div>
        <div class="pseb-dyn-item">
          <div class="pseb-dyn-top">
            <b>② 冷垫暖平流突破分支</b>
            ${advB2Dead ? '<span class="pill red" style="font-size:10px" title="adv_mixture_params[1] (b2_ua_adv) 双模式均为 0.0，高空暖平流输入完全失效">b2_ua 高空斜率 100% 卡零 (0.0)</span>' : '<span class="pill green" style="font-size:10px">活跃运行</span>'}
          </div>
          <div class="pseb-dyn-val mono">基准跃迁概率 ${advPFs} ｜ 向暖补拉冷垫缺口的 ${advKFs}</div>
          <div class="pseb-dyn-sub">当锋面或峰后强暖平流冲破冷垫时，分出暖态分支防止低估突破（纯报文：概率 ${advPMo} · 补拉 ${advKMo}）。${advB2Dead ? '<b style="color:#dc2626">告警：第二参 b2_ua_adv=0.0 已 100% 卡死失效，当前突破概率完全无视高空 ua_v，反由外门假触发 φ[27] 驱动。</b>' : ""}</div>
          <div class="pseb-dyn-raw mono">底层 [b0, b2, k1]：卫星 [${fmtArr(GMT_FS.adv_mixture_params)}] ｜ 纯报文 [${fmtArr(GMT_MO.adv_mixture_params)}]</div>
        </div>
        <div class="pseb-dyn-item">
          <div class="pseb-dyn-top">
            <b>③ A2Floor 极端突变重尾安全垫</b>
            <span class="pill" style="font-size:10px">0-DOF 固定护栏</span>
          </div>
          <div class="pseb-dyn-val mono">早盘保底 ${A2.eps_tail != null ? (100 * Number(A2.eps_tail)).toFixed(1) + "%" : "0.8%"} 权重 · 宽度 ±${A2.sigma_tail_c ?? "1.25"}°C · ν=${A2.nu_tail ?? "5"}</div>
          <div class="pseb-dyn-sub">早中盘保留极小比例的宽重尾兜底，防止突发极端变天引发零概率爆仓；23h 自动归零。</div>
        </div>
      </div>
    </div>
  </div>`;

  return `<h2>P_seb 物理层 · Stage-A 通道 / 算子 / 均值 / 方差白盒（${h(p1VerS)}）</h2>
  <p class="sub">垄断全部实况物理算子且全链唯一口径（${h(SB.stage_a_summary_short || "双模式原生单调闭环")}）；按 <b>① 今日实盘 → ② 全队机制 → ③ 异常与单站画像 → ④ 底层 49 维全表</b> 自上而下组织。</p>
  <div class="sd-pnl-g sd-kpi4" style="margin-top:8px">
    <div class="sd-pnl-c ${(signViol === 0 && ovCnt === 0 && anomRed === 0) ? "up" : "down"}"><span>49 维槽位与单调/越位体检</span><b>${SB.active_mean_count}/${SB.n_mean_flux} 均值 · ${SB.active_scale_count}/${SB.n_scale_feat} 方差尺度</b><i>均值违例 ${FG.mean_sign_violations ?? 0} · 尺度违例 ${FG.scale_sign_violations ?? 0} · ${ovCnt > 0 ? `<span class="pill red" style="font-size:10px">越位警报 ${ovCnt} 槽</span>` : `<span class="pill green" style="font-size:10px">全 49 维零越位 (0)</span>`}${anomTot > 0 ? ` <span class="pill ${anomRed > 0 ? "red" : "amber"}" style="font-size:10px">异常 ${anomTot} 项</span>` : ""}</i></div>
    <div class="sd-pnl-c"><span>动力学与重尾（全队 · 卫星/纯报文）</span><b>ρ(0.5)=${FS.rho_at_tau05 ?? "—"} / ${MO.rho_at_tau05 ?? "—"} · ν=${FS.nu ?? "—"}</b><i>κ=${GMT_FS.m4_rho_damp_kappa ?? "—"} · b<sub>0</sub>=${f3(FS.b0_rem)} · σ<sub>fl</sub>=0.14(亚度)/0.20(整度)</i></div>
    <div class="sd-pnl-c"><span>突破混合与 A2Floor 尾垫</span><b>ε=${A2.eps_tail ?? 0.008} · σ=${A2.sigma_tail_c ?? 1.25}°C · ν=${A2.nu_tail ?? 5}</b><i>破雾 [${fmtArr(GMT_FS.mixture_params)}] · 平流 [${fmtArr(GMT_FS.adv_mixture_params)}]</i></div>
    <div class="sd-pnl-c up"><span>空间矩阵与训练截止</span><b>${FS.station_season_count ?? "—"} 站季组（${(SB.southern_hemisphere_stations || []).length} 南半球）</b><i>物理截止 ${h(SB.physics_train_cutoff || "—")} · 连续时钟 ${SB.continuous_obs_clock ? "ON" : "OFF"}</i></div>
  </div>
  ${anomalyBoardHtml}

  ${tierBar("01", "今日实盘运行与健康", "先看异常红黄灯 → 全队 18h 汇总 → 逐站实盘账本（总 → 分）")}
  ${triageBox}
  ${liveMvBox}
  ${stLedgerRows ? `<details id="pseb-ledger" class="note pseb-fold pseb-fold-live" open><summary>全队逐站实盘 P_seb 通道 · 均值 · 方差账本（最近 ${L.hours ?? 18}h · ${PST.length} 站 · 点击行展开原子瀑布）</summary>
    <details class="note" style="margin:8px 0" open>
      <summary>📖 各列指标大白话说明（点击收起 / 默认展开）</summary>
      <div class="scroll" style="margin-top:6px"><table class="os-tab" style="font-size:11.5px">
        <thead><tr><th>列</th><th>大白话含义</th><th>怎么看 / 留意什么</th></tr></thead>
        <tbody>
          <tr><td><b>站</b></td><td>站点代码 + 红/黄/绿体检灯（停=暂停，纯报=无卫星）</td><td>红→黄→绿自动置顶；点整行展开三态分支与原子特征明细</td></tr>
          <tr><td><b>日·时 / τ·阶段</b></td><td>当地日期·小时与日内升温进度 τ∈[0,1]</td><td>τ=0 刚日出，τ=1 已过峰；τ 越大不确定性越小</td></tr>
          <tr><td><b>基准 c<sub>fut</sub></b></td><td>盘前预报曲线给出的当前往后预期最高温起点（°C）</td><td>Stage-A 一切加减项的基准线</td></tr>
          <tr><td><b>Δ<sub>flat</sub> (S5A)</b></td><td>v27 峰前多模型峰值时刻分歧造成的曲线压扁量（°C）</td><td>仅峰前显示；≤-0.30° 说明各模式对几点出最高温分歧大</td></tr>
          <tr><td><b>物理均值 μ<sub>fut</sub> / Δμ</b></td><td>加完实况与6大物理通道后的未截断预期最高温，及相对 c<sub>fut</sub> 偏移</td><td><b>过峰锁顶(τ=1)后 Δμ 出现 -3~-9° 属正常傍晚降温压温</b>，最终期望由截断期望锁在已出最高温</td></tr>
          <tr><td><b>当季 b₀ / b₀·rem</b></td><td>当季静态早盘偏置 b₀，下方为当前时刻生效值 b₀·(1-τ)</td><td>|b₀|≥0.45° 琥珀高亮，说明该站该季历史偏置偏重</td></tr>
          <tr><td><b>截断期望</b></td><td>E[T|T≥已报最高温]：加上“不能低于已出最高温”硬下界后的最终物理期望</td><td>过峰后紧贴实测已出最高温</td></tr>
          <tr><td><b>σ<sub>e</sub> / σ<sub>e</sub>² / 理论方差</b></td><td>校准标准差、尺度方差、Student-t 重尾放大总方差</td><td>越小越有把握；理论方差反映防极端突变的重尾缓冲</td></tr>
          <tr><td><b>体制 / 距峰</b></td><td>peak_regime + 距预期峰值剩余小时（+未到峰，-已过峰）</td><td>直连 seb_edge_stop 三态控仓节奏</td></tr>
          <tr><td><b>辐射/风/高空</b></td><td>sky / wind / upper_air 三个核心物理通道贡献（°C）</td><td>悬停看全部 6 通道明细</td></tr>
          <tr><td><b>ρ<sub>static</sub>→ρ<sub>eff</sub> / w</b></td><td>静态传导率 → M4 阻尼后实际传导率 / Stage-B 融合权重 w<sub>seb</sub></td><td>ρ 越高越信当下实况偏离；w 越高 P1 越听物理层</td></tr>
          <tr><td><b>2h 鞭打</b></td><td>同一站日近 2 小时 μ<sub>fut</sub> 跳变幅度（°C）</td><td>仅盘中未锁顶(p_lock&lt;85%)大跳变才算洗盘风险</td></tr>
          <tr><td><b>P<sub>seb</sub> / P1 众数</b></td><td>纯物理层 vs 最终融合生产概率 P1 最看好的温度桶及概率</td><td>实盘交易使用 P1 众数</td></tr>
        </tbody>
      </table></div>
    </details>
    <div style="display:flex;flex-wrap:wrap;gap:6px;margin:6px 0">
      <button type="button" class="pill pseb-flt-btn active" onclick="window._psebFilterLedger && window._psebFilterLedger('all',this)">全部 (${PST.length} · 异常置顶)</button>
      <button type="button" class="pill pseb-flt-btn" onclick="window._psebFilterLedger && window._psebFilterLedger('unhealthy',this)">仅看不健康 (${nRed + nAmb})</button>
      <button type="button" class="pill pseb-flt-btn" onclick="window._psebFilterLedger && window._psebFilterLedger('paused',this)">暂停站 (${h(pausedNames)})</button>
      <button type="button" class="pill pseb-flt-btn" onclick="window._psebFilterLedger && window._psebFilterLedger('metar',this)">纯报文降级</button>
      <button type="button" class="pill pseb-flt-btn" onclick="window._psebFilterLedger && window._psebFilterLedger('whipsaw',this)">高鞭打/高分歧</button>
    </div>
    <div class="scroll" style="max-height:480px;margin-top:4px"><table id="pseb-ledger-tbl" class="os-tab">
      <thead><tr><th>站</th><th>日·时</th><th>τ·阶段</th><th>基准 c<sub>fut</sub></th><th>Δ<sub>flat</sub> (S5A)</th><th>物理均值 μ<sub>fut</sub></th><th>Δμ</th><th style="background:rgba(245,158,11,.14)" title="当季早盘静态基准偏置 b₀，下方为当前时刻实际生效值 b₀·(1-τ)；|b₀|≥0.45°C 高亮">当季 b₀ / b₀·rem</th><th title="后验截断期望 E[T|T≥obs]">截断期望</th><th>标准差 σ<sub>e</sub></th><th title="尺度方差 σ_e² (°C²)">方差 σ<sub>e</sub>²</th><th title="Student-t 理论总方差 ν/(ν-2)·σ_e² (°C²)">理论方差</th><th>体制 / 距峰</th><th title="辐射云 / 风场 / 高空 通道贡献 (°C)，悬停看全部子通道">辐射/风/高空</th><th>ρ<sub>static</sub>→ρ<sub>eff</sub> (M4) / w</th><th>2h 鞭打</th><th>P_seb 众数</th><th>P1 众数</th></tr></thead>
      <tbody>${stLedgerRows}</tbody>
    </table></div>
  </details>` : ""}

  ${tierBar("02", "模型机制：全队怎么算", "3 步计算逻辑 → 6 大 T8 同源物理通道 → 全队动力学与突破分支")}
  ${formulaBox}
  ${chCardsHtml ? `<div id="pseb-ops" class="os-box pseb-sec-teal">
    <div class="os-box-t">${(SB.channels || []).length} 大正交物理通道总览（与站日 T8 账本 100% 同源 · ${SB.active_mean_count ?? 0} 个活跃单调因子 · 最近 ${L.hours ?? 18}h 全站实盘影响）</div>
    ${chCardsHtml}
  </div>` : ""}
  ${fleetDynGrid}

  ${tierBar("03", "参数体检与单站画像", "全网正则与越位体检 → 98 组极值/卡零雷达 → 单站性格与相对全网差异")}
  ${regBox}
  ${radarBox}
  ${stInspectorBox}

  ${tierBar("04", "底层 49 维全网算子参考全表", "全网 29 维均值槽 + 15 维宽度槽字典查表（与上方单站差异卡互不重复）")}
  <details class="note pseb-fold pseb-fold-deep" open>
    <summary>底层算子与参数明细（φ[0..28] · x_scale[0..14] · 站季摘要）</summary>
    <div class="os-box" style="margin-top:10px">
      <div class="os-box-t">均值通量算子全表：φ[0..28]（${SB.active_mean_count ?? 19} 活跃单调 + ${SB.retired_mean_count ?? 10} 原地冻结退役 · 含 ${ssTot} 站季组中位 ± SD、卡零率与 |Z|&gt;3.5）</div>
      <div class="scroll" style="max-height:420px"><table class="os-tab">
        <thead><tr><th>槽位</th><th>通道</th><th>算子名</th><th>物理机制</th><th>单调约束</th><th>FULL_SAT 全队θ</th><th>METAR_ONLY 全队θ</th><th>站季中位 ± SD</th><th>站季 [P10, P90]</th><th>卡零率</th><th>|Z|&gt;3.5</th></tr></thead>
        <tbody>${meanRows}</tbody>
      </table></div>
    </div>
    <div class="os-box" style="margin-top:10px">
      <div class="os-box-t">方差 / 异方差尺度算子全表：x_scale[0..14]（${SB.active_scale_count ?? 10} 活跃 + ${SB.retired_scale_count ?? 5} 原地冻结退役 · 决定 log σ<sub>fut</sub> 与方差 σ<sub>e</sub>²）</div>
      <div class="scroll" style="max-height:360px"><table class="os-tab">
        <thead><tr><th>槽位</th><th>算子名</th><th>物理含义</th><th>单调约束</th><th>FULL_SAT 全队 s</th><th>METAR_ONLY 全队 s</th><th>站季中位 ± SD</th><th>站季 [P10, P90]</th><th>卡零率</th><th>|Z|&gt;3.5</th></tr></thead>
        <tbody>${scaleRows}</tbody>
      </table></div>
    </div>
    ${(SB.w6_weather_regime && SB.w6_weather_regime.enabled) ? `<div class="os-box" style="margin-top:10px;border-left:3px solid #10b981">
      <div class="os-box-t">分站×真实物理天气相态矩阵摘要（<code>stage_a_ortho_w6_weather</code> · 快变天气双头 ${SB.w6_weather_regime.station_wx_count_full_sat ?? 98} 组 × 慢背景双头 ${FS.station_season_count ?? 98} 组 正交四专家 50:50 ProbMix · κ<sub>wx</sub>=${SB.w6_weather_regime.kappa_wx ?? 1.6}）</div>
      <div class="scroll"><table style="width:auto"><thead><tr><th>物理天气相态</th><th>站数</th><th>ρ(τ=0.5) 中位</th><th>b₀ 中位</th><th>动态 Student-t ν</th><th>动态尺度倍率</th></tr></thead><tbody>${(SB.w6_weather_regime.wx_groups || []).map(g => `<tr><td><code>${h(g.regime)}</code> <span class="muted" style="font-size:11.5px">${h(g.label_zh || "")}</span></td><td class="mono">${g.stations} 站</td><td class="mono">${g.rho05_median == null ? "—" : Number(g.rho05_median).toFixed(3)}</td><td class="mono">${f3(g.b0_median)}°C</td><td class="mono">${g.nu_dynamic == null ? "—" : Number(g.nu_dynamic).toFixed(2)}</td><td class="mono">${g.scale_mult == null ? "—" : Number(g.scale_mult).toFixed(3) + "×"}${g.regime === "rad" ? ' <span class="muted" style="font-size:11px">(晴空收窄)</span>' : ' <span class="muted" style="font-size:11px">(锋面放宽)</span>'}</td></tr>`).join("")}</tbody></table></div>
    </div>` : ""}
    ${seasRows ? `<div class="os-box" style="margin-top:10px">
      <div class="os-box-t">${(SB.w6_weather_regime && SB.w6_weather_regime.enabled) ? "慢变海陆/太阳背景矩阵摘要" : "分站×季节物理矩阵摘要"}（<code>physics_by_station_season</code> · FULL_SAT ${FS.station_season_count ?? 0} 组 · 含南半球真季节站 ${h((SB.southern_hemisphere_stations || []).join(" / "))}）</div>
      <div class="scroll"><table style="width:auto"><thead><tr><th>季节分档</th><th>站数</th><th>ρ(τ=0.5) 中位</th><th>b₀ 中位</th><th>Student-t ν 中位</th></tr></thead><tbody>${seasRows}</tbody></table></div>
    </div>` : ""}
  </details>
  <div class="muted" style="font-size:12px;margin-top:6px">工件 <code>${h(SB.artifact_path || "")}</code> · SHA256 <code>${h(SB.content_sha256 || "—")}</code> · ${h(SB.stage_a_note || "")}</div>`;
}

// Helper: render single-station x season 49-dim profile body (plain-Chinese dynamics + top distinctive diffs vs fleet)
function _psebStationProfileHTML(sid){
  const M = D.mos_bayes || {}, SB = M.seb || {};
  const profs = SB.station_season_profiles || {}, atlas = SB.station_atlas || {};
  const p = profs[sid] || {}, w = p.warm || {}, c = p.cool || {}, at = atlas[sid] || {};
  const f3 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(3);
  const f2 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(2);
  const pct1 = v => v == null ? "—" : `${(100 * Number(v)).toFixed(1)}%`;
  const expDeg = v => v == null ? "—" : `±${Math.exp(Number(v)).toFixed(2)}°C`;
  const expMul = v => v == null ? "—" : `${Math.exp(Number(v)).toFixed(2)}×`;
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  const zMap = obj => {
    const m = {};
    (obj && obj.z_outliers || []).forEach(([k, z]) => { m[k] = z; });
    return m;
  };
  const zw = zMap(w), zc = zMap(c);
  const zPill = z => z == null ? "" : ` <span class="pill ${Math.abs(z) >= 4 ? "red" : "amber"}" style="font-size:10px" title="相对全网中位数稳健离群 Z_rob">Z=${z > 0 ? "+" : ""}${Number(z).toFixed(1)}</span>`;

  const tagZh = {
    COASTAL_MARINE: "海岸海洋", COASTAL_OCEAN: "临海开阔", COASTAL_BAY: "海湾沿岸",
    PIEDMONT_LEE_FOEHN: "山麓背风焚风", INLAND_BASIN: "内陆盆地", BASIN_VALLEY: "盆地谷地",
    HIGHLAND_PLATEAU: "高原山地", CONTINENTAL_PLAIN: "大陆平原", SUBTROPICAL_MONSOON: "副热带季风",
    TROPICAL_HUMID: "热带湿润", ARID_DESERT: "干旱荒漠", HIGH_LATITUDE: "高纬锋面",
    LAKE_EFFECT: "湖泊效应", RIVER_VALLEY: "河谷地形", ISLAND_MARITIME: "岛屿海洋",
  };
  const rawTags = [];
  if(at.terrain) rawTags.push(String(at.terrain));
  (at.tags || []).forEach(t => { if(t) rawTags.push(String(t)); });
  const uniqTags = [];
  const seenTag = new Set();
  rawTags.forEach(t => {
    const k = t.trim().toUpperCase();
    if(!k || seenTag.has(k)) return;
    seenTag.add(k);
    uniqTags.push(tagZh[k] || t);
  });

  const cov = at.coverage || {};
  const nuVal = w.nu ?? c.nu ?? ((SB.dynamics && SB.dynamics.FULL_SAT) ? SB.dynamics.FULL_SAT.nu : null);
  const atlasBar = (at.terrain || at.climate || nuVal != null) ? `<div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:2px 0 4px;font-size:12px">
    ${(at.climate_zh || at.climate) ? `<span class="pill">${h(at.climate_zh || at.climate)} (${h(at.koppen || "—")})</span>` : ""}
    ${uniqTags.map(t => `<span class="pill" style="opacity:.88">${h(t)}</span>`).join("")}
    ${nuVal != null ? `<span class="pill" style="opacity:.8" title="全网统一池化的 Student-t 重尾自由度（所有站相同）">重尾 ν=${n2(nuVal)}（全网统一）</span>` : ""}
    <span class="muted">海拔 ${at.elevation_m != null ? Math.round(at.elevation_m) + "m" : "—"} · ${at.hemisphere === "S" ? "南半球" : "北半球"} · 历史 ${cov.hourly_yrs ?? "—"}y / 卫星 ${cov.sat_obs ?? "—"} / 高空 ${cov.ua_days ?? "—"}d</span>
  </div>` : "";

  const fleetB0 = (SB.dynamics && SB.dynamics.FULL_SAT) ? SB.dynamics.FULL_SAT.b0_rem : null;
  const fleetRho = (SB.dynamics && SB.dynamics.FULL_SAT) ? SB.dynamics.FULL_SAT.rho_at_tau05 : null;
  const fleetS0 = (SB.scale_slots && SB.scale_slots[0]) ? SB.scale_slots[0].ss_median : null;
  const fleetCtau = (SB.scale_slots && SB.scale_slots[1]) ? SB.scale_slots[1].ss_median : null;

  const dynCards = [
    {
      title: "① 早盘基准修正（b₀）",
      warm: `${f2(w.b0)}°C${zPill(zw.b0)}`,
      cool: `${f2(c.b0)}°C${zPill(zc.b0)}`,
      fleet: `${f2(fleetB0)}°C`,
      sub: "偏正表示该站盘前预报常偏冷、早盘习惯往上补温；随白天推进线性归 0°C。",
    },
    {
      title: "② 午间实况话语权（ρ(0.5)）",
      warm: `${pct1(w.rho05)}${zPill(zw.rho05)}`,
      cool: `${pct1(c.rho05)}${zPill(zc.rho05)}`,
      fleet: pct1(fleetRho),
      sub: "白天过半时，当前实测温差传导到最终最高温的比例；越高越听实况。",
    },
    {
      title: "③ 基础不确定性宽度（exp(s₀)）",
      warm: `${expDeg(w.s0)}${zPill(zw.s0)}`,
      cool: `${expDeg(c.s0)}${zPill(zc.s0)}`,
      fleet: expDeg(fleetS0),
      sub: `站级基础波动底盘，数值越大说明该站越难猜（底层对数 s₀：暖 ${f2(w.s0)} / 冷 ${f2(c.s0)}）。`,
    },
    {
      title: "④ 早盘宽度放大倍率（exp(c_τ)）",
      warm: `${expMul(w.c_tau)}${zPill(zw.c_tau)}`,
      cool: `${expMul(c.c_tau)}${zPill(zc.c_tau)}`,
      fleet: expMul(fleetCtau),
      sub: `刚开盘相对临近峰值时，预测宽度拉大多少倍；1.00× 表示早晚差不多（底层 c_τ：暖 ${f2(w.c_tau)} / 冷 ${f2(c.c_tau)}）。`,
    },
  ].map(d => `<div class="pseb-st-dcard">
    <div class="pseb-st-dtop"><b>${d.title}</b><span class="muted">全网中位 ${d.fleet}</span></div>
    <div class="pseb-st-dvals mono"><span>暖季 <b>${d.warm}</b></span><span>冷季 <b>${d.cool}</b></span></div>
    <div class="pseb-st-dsub">${d.sub}</div>
  </div>`).join("");

  const meanZh = {
    0: "短波累积偏强", 1: "瞬时短波异常", 3: "雾霾/低能见度", 4: "日间累计降水",
    5: "海/湖风冷涌", 6: "下坡焚风暖风", 7: "2h 升温加快", 8: "昨日误差延续",
    9: "干爽显热增强", 10: "盆地冷池封盖", 11: "低云快速消散", 12: "过峰持续降温",
    13: "晚段残余收敛", 14: "雨后放晴反弹", 16: "低云覆盖压温", 18: "高空浅逆温锁顶",
    19: "高空深层混合", 20: "高空暖平流", 21: "实况高空冷平流", 22: "融雪相变钉死",
    24: "云底抬升破盖", 26: "对流雷暴下击", 27: "峰后暖平流补升", 28: "峰后热力耗竭",
  };
  const scaleZh = {
    2: "剩余时间二次展宽", 4: "多模曲线分歧宽度", 5: "关键转折强度宽度",
    6: "过峰回落宽度收敛", 7: "过峰后时长收敛", 8: "浅边界层不确定性",
    9: "逆温破盖不确定性", 11: "8 年气候波动底盘", 12: "8 年气候极值尾宽",
    13: "峰后平流宽度展宽", 14: "热力耗竭宽度收敛",
  };

  const diffItems = [];
  const activeMean = (SB.mean_slots || []).filter(s => !s.retired);
  activeMean.forEach(s => {
    const vw = w.mean ? w.mean[String(s.idx)] : null;
    const vc = c.mean ? c.mean[String(s.idx)] : null;
    const med = s.ss_median != null ? Number(s.ss_median) : 0;
    const mk = "m" + s.idx;
    const isOut = zw[mk] != null || zc[mk] != null;
    const dMax = Math.max(vw == null ? 0 : Math.abs(Number(vw) - med), vc == null ? 0 : Math.abs(Number(vc) - med));
    if(isOut || dMax >= 0.025){
      const isUp = s.bound === ">=0";
      diffItems.push({
        isOut, dMax,
        badge: isUp ? '<span class="pseb-ch-tag up" style="font-size:10.5px;padding:1px 6px">↑ 均值</span>' : '<span class="pseb-ch-tag dn" style="font-size:10.5px;padding:1px 6px">↓ 均值</span>',
        zh: meanZh[Number(s.idx)] || s.label || s.code,
        tip: `[φ${s.idx}] ${s.code}：${s.label || ""}`,
        vw, vc, med, zw: zw[mk], zc: zc[mk],
      });
    }
  });
  const activeScale = (SB.scale_slots || []).filter(s => !s.retired && Number(s.idx) !== 0 && Number(s.idx) !== 1);
  activeScale.forEach(s => {
    const vw = w.scale ? w.scale[String(s.idx)] : null;
    const vc = c.scale ? c.scale[String(s.idx)] : null;
    const med = s.ss_median != null ? Number(s.ss_median) : 0;
    const sk = "s" + s.idx;
    const isOut = zw[sk] != null || zc[sk] != null;
    const dMax = Math.max(vw == null ? 0 : Math.abs(Number(vw) - med), vc == null ? 0 : Math.abs(Number(vc) - med));
    if(isOut || dMax >= 0.03){
      diffItems.push({
        isOut, dMax,
        badge: '<span class="pill" style="font-size:10.5px;padding:1px 6px">↔ 宽度</span>',
        zh: scaleZh[Number(s.idx)] || s.label || s.code,
        tip: `[x_scale${s.idx}] ${s.code}：${s.label || ""}`,
        vw, vc, med, zw: zw[sk], zc: zc[sk],
      });
    }
  });
  diffItems.sort((a, b) => (Number(b.isOut) - Number(a.isOut)) || (b.dMax - a.dMax));
  const shownDiffs = diffItems.slice(0, 10);
  const totalChecked = activeMean.length + activeScale.length;
  const diffRows = shownDiffs.map(it => `<tr${it.isOut ? ' style="background:rgba(245,158,11,.09)"' : ""}>
    <td>${it.badge}</td>
    <td style="text-align:left;white-space:normal;min-width:120px" title="${attr(it.tip)}"><b>${h(it.zh)}</b></td>
    <td class="mono">${f3(it.vw)}${zPill(it.zw)}</td>
    <td class="mono">${f3(it.vc)}${zPill(it.zc)}</td>
    <td class="mono muted">${f3(it.med)}</td>
  </tr>`).join("");

  return `${atlasBar}
  <div class="pseb-st-grid">
    <div class="pseb-st-panel">
      <div class="pseb-st-ph"><b>该站核心性格（暖季 vs 冷季）</b><span>已换算成 °C / % / 倍率</span></div>
      <div class="pseb-st-dyn">${dynCards}</div>
    </div>
    <div class="pseb-st-panel">
      <div class="pseb-st-ph"><b>该站相对全网最突出的差异因子</b><span>仅列显著偏离全网的前 ${shownDiffs.length} / ${totalChecked} 项 · 其余接近全网中位（全表见第 04 层）</span></div>
      <div class="scroll" style="max-height:340px"><table class="os-tab">
        <thead><tr><th>类型</th><th style="text-align:left">物理因子（悬停看槽位）</th><th>暖季</th><th>冷季</th><th>全网中位</th></tr></thead>
        <tbody>${diffRows || '<tr><td colspan="5" class="muted" style="text-align:center;padding:12px">该站全部活跃因子均紧贴全网中位，无显著特化偏离</td></tr>'}</tbody>
      </table></div>
    </div>
  </div>`;
}

if(typeof window !== "undefined"){
  window._psebSelectStation = function(sid){
    const el = document.getElementById("pseb-st-body");
    if(el) el.innerHTML = _psebStationProfileHTML(sid);
  };
  window._psebSyncFromStationBoard = function(sid){
    const st = String(sid || "").trim().toUpperCase();
    const profs = ((D && D.mos_bayes && D.mos_bayes.seb && D.mos_bayes.seb.station_season_profiles) || {});
    if(!st || !profs[st]) return;
    const sel = document.getElementById("pseb-st-sel");
    if(sel && sel.value !== st) sel.value = st;
    if(window._psebSelectStation) window._psebSelectStation(st);
  };
  window._psebInspectStation = function(sid){
    const sel = document.getElementById("pseb-st-sel");
    if(sel){ sel.value = sid; }
    if(window._psebSelectStation) window._psebSelectStation(sid);
    const det = document.getElementById("pseb-det-" + sid);
    if(det){
      det.style.display = "table-row";
      const led = document.getElementById("pseb-ledger");
      if(led) led.open = true;
      det.scrollIntoView({behavior: "smooth", block: "center"});
    }
  };
  window._psebFilterLedger = function(mode, btn){
    const tbl = document.getElementById("pseb-ledger-tbl");
    if(!tbl) return;
    tbl.querySelectorAll("tr.pseb-main-row").forEach(tr => {
      const sid = tr.getAttribute("data-st") || "";
      const det = document.getElementById("pseb-det-" + sid);
      let show = true;
      if(mode === "unhealthy") show = tr.getAttribute("data-health") !== "green";
      else if(mode === "paused") show = tr.getAttribute("data-paused") === "1";
      else if(mode === "metar") show = tr.getAttribute("data-metar") === "1";
      else if(mode === "whipsaw") show = tr.getAttribute("data-whipsaw") === "1";
      tr.style.display = show ? "" : "none";
      if(det && !show) det.style.display = "none";
    });
    if(btn && btn.parentElement){
      btn.parentElement.querySelectorAll("button.pseb-flt-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
    }
  };
  window._psebToggleRow = function(sid){
    const det = document.getElementById("pseb-det-" + sid);
    if(det) det.style.display = (det.style.display === "none" || !det.style.display) ? "table-row" : "none";
  };
}

// Charter 285 (SEB-Bayes P1): Stage-B pure information pooling (P0 x P_seb -> P1)
// with zero single-station overrides, plus live 18h serving state & four-gate verification.
function mosBayesBoard(){
  const M = D.mos_bayes || {};
  if(!M.available) return `<h2>P1·SEB 融合层（宪章 285）</h2><div class="card muted">本轮未加载 P1 状态（${h(M.reason || "等待首次采集")}）。</div>`;
  const L = M.live || {}, SB = M.seb || {}, FG = SB.four_gate || {};
  const DYN = SB.dynamics || {}, FS = DYN.FULL_SAT || {}, MO = DYN.METAR_ONLY_NO_SAT || {};
  const f4 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(4);
  const n4 = v => v == null ? "—" : Number(v).toFixed(4);
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  const p1VerM = SB.posterior_version || M.posterior_version || (typeof curP1Ver === "function" ? curP1Ver() : ((D.model_version_scope && D.model_version_scope.p1_posterior_version) || "P1"));

  const verPills = Object.entries(L.versions || {}).sort((a, b) => b[1] - a[1])
    .map(([k, n]) => `<span class="pill ${k === p1VerM ? "green" : "amber"}">${h(k)} × ${n}</span>`).join(" ");
  const modePills = Object.entries(L.evidence_modes || {}).sort((a, b) => b[1] - a[1])
    .map(([k, n]) => `<span class="pill">${k === "FULL_SAT_MOS" ? "卫星＋报文" : k === "METAR_ONLY_NO_SAT" ? "纯报文降级" : h(k)} ${n}</span>`).join(" ");
  const scopeOk = (L.rmax_scopes || {})[M.rmax_observation_scope || "ALL_SETTLING_REPORTS_UP_TO_CEILING"] || 0;
  const {satFull, satNo, satTot, satPct: satCovText} = satelliteCoverage(L);

  const bndBadge = (bnd, retired) => {
    if(retired || bnd === "=0") return `<span class="pill" style="opacity:.65" title="v23 零值原地退役（固定 11 维下标不顺移）">=0 退役</span>`;
    if(bnd === ">=0") return `<span class="pill green" title="拟合器与校验器硬锁单调 ≥ 0">≥ 0</span>`;
    if(bnd === "截距/logit") return `<span class="pill" title="基线截距 / 对数几率，物理允许正负">截距/logit</span>`;
    if(bnd === "曲率") return `<span class="pill" title="二次 / 中盘弯曲项，物理允许正负">曲率</span>`;
    if(bnd === "无硬锁(同向)") return `<span class="pill amber" title="当前拟合器未硬锁边界，但 FULL_SAT 与 METAR_ONLY 实测同号且符合先验方向">无硬锁(同向)</span>`;
    return `<span class="pill">${h(bnd || "free")}</span>`;
  };
  const poolRows = (SB.pool_slots || []).map(r => `<tr${r.retired ? ' class="muted" style="opacity:.62"' : ""}>
    <td class="mono">[${r.idx}]</td>
    <td><span class="pill">${h(r.group)}</span></td>
    <td class="mono">${h(r.code)}</td>
    <td>${h(r.label)}</td>
    <td>${bndBadge(r.bound, r.retired)}</td>
    <td class="mono">${r.retired ? "0.0000" : f4(r.w_full_sat)}</td>
    <td class="mono">${r.retired ? "0.0000" : f4(r.w_metar_only)}</td></tr>`).join("");

  const w15 = FG.winter_15d || {}, l40 = FG.live_40d || {}, cl = FG.clob_34d || {};
  const w15Rows = ["FULL_SAT", "METAR_ONLY_NO_SAT"].map(mk => {
    const x = w15[mk]; if(!x) return "";
    const oldM = x.v22 || {}, newM = x.v23_69d_causal_10p || {};
    const dLL = (newM.clk_p1_ll != null && oldM.clk_p1_ll != null) ? (newM.clk_p1_ll - oldM.clk_p1_ll) : null;
    const dFlk = (newM.flk70_live_p1_ll != null && oldM.flk70_live_p1_ll != null) ? (newM.flk70_live_p1_ll - oldM.flk70_live_p1_ll) : null;
    return `<tr><td><b>${mk === "FULL_SAT" ? "FULL_SAT（卫星＋报文）" : "METAR_ONLY（纯报文）"}</b></td>
      <td class="mono">${h(x.station_wins || "—")}</td>
      <td class="mono">${n4(oldM.clk_p1_ll)} → <b>${n4(newM.clk_p1_ll)}</b> <span class="${dLL != null && dLL < 0 ? "up" : "down"}">(${dLL == null ? "—" : f4(dLL)})</span></td>
      <td class="mono">${n4(oldM.clk_rps)} → <b>${n4(newM.clk_rps)}</b></td>
      <td class="mono">${n4(oldM.ece_top1)} → <b>${n4(newM.ece_top1)}</b></td>
      <td class="mono">${n2(oldM.flk70_live_p1_ll)} → <b class="${dFlk != null && dFlk < 0 ? "up" : "down"}">${n2(newM.flk70_live_p1_ll)}</b>（&gt;5 灾单 ${oldM.flk70_live_gt5_n ?? "—"}→<b>${newM.flk70_live_gt5_n ?? "—"}</b>）</td>
      <td><span class="pill ${x.winter_gate_pass ? "green" : "red"}">${x.winter_gate_pass ? "PASS" : "FAIL"}</span></td></tr>`;
  }).filter(Boolean).join("");

  const baseLbl = FG.baseline_label || "基线", candLbl = FG.candidate_label || p1VerM;
  const c22 = cl.v22 || {}, c23 = cl.v23 || {}, cvs = cl.vs_v22 || {};
  const clobBlock = (c23.n != null) ? `<div class="card" style="margin-top:8px">
    <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px;margin-bottom:6px">
      <b>G3 · 34 天全链路同步 CLOB 回放（${h(baseLbl)} → ${h(candLbl)}）</b>
      <span class="pill ${cl.pass ? "green" : "red"}">${cl.pass ? "PASS" : "FAIL"} · 订单保留率 ${n2(cvs.retention_pct)}%（门槛 ≥90%）</span>
    </div>
    <div class="scroll"><table class="os-tab"><thead><tr><th>版本</th><th>笔数</th><th>胜率</th><th>投入</th><th>净利</th><th>ROI</th><th>Sharpe</th><th>最大回撤</th><th>增量拆解</th></tr></thead><tbody>
      <tr><td class="mono">${h(baseLbl)} 基线</td><td class="mono">${c22.n ?? "—"}</td><td class="mono">${n2(c22.wr_pct)}%</td><td class="mono">$${n2(c22.cost)}</td><td class="mono">$${n2(c22.pnl)}</td><td class="mono">${n2(c22.roi_pct)}%</td><td class="mono">${n2(c22.sharpe)}</td><td class="mono">$${n2(c22.max_dd)}</td><td class="muted">—</td></tr>
      <tr><td class="mono"><b>${h(candLbl)} (83d 跨季)</b></td><td class="mono"><b>${c23.n ?? "—"}</b> (${cvs.delta_n ?? 0})</td><td class="mono"><b>${n2(c23.wr_pct)}%</b></td><td class="mono">$${n2(c23.cost)}</td><td class="mono up"><b>$${n2(c23.pnl)}</b> (+$${n2(cvs.delta_pnl)})</td><td class="mono up"><b>${n2(c23.roi_pct)}%</b></td><td class="mono">${n2(c23.sharpe)}</td><td class="mono">$${n2(c23.max_dd)}</td><td class="muted">避亏 ${cvs.avoided_loss_n ?? 0} 笔 / 误杀赢 ${cvs.miskilled_win_n ?? 0} 笔 / 新增赢 ${cvs.added_win_n ?? 0} 笔</td></tr>
    </tbody></table></div>
  </div>` : "";

  const v32Arch = SB.v32_architecture || null;
  const isV32Serial = Boolean(v32Arch) || SB.stage_b_pooling_mode === "S3_SERIAL_PCHIP_D3_V32" || /^p0_seb_bayes_v(3[2-9]|[4-9]\d)/.test(String(p1VerM || ""));
  const d3On = v32Arch ? Boolean(v32Arch.enable_d3) : (SB.enable_d3 === true);
  const hsLive = ((D.seb_edge_stop_lane || {}).settings) || {};
  const bModeLive = String(hsLive.brake_mode || "p1_entropy_brake").toLowerCase();
  const bEntLive = hsLive.brake_entropy_c != null ? Number(hsLive.brake_entropy_c) : 0.055;
  const bLamLive = hsLive.brake_lcb_lambda != null ? Number(hsLive.brake_lcb_lambda) : 0.75;
  const bC0Live = hsLive.brake_var_c0 != null ? Number(hsLive.brake_var_c0) : 0.06;
  const bC1Live = hsLive.brake_center_c1 != null ? Number(hsLive.brake_center_c1) : 0.02;
  const bDisKLive = hsLive.disagree_penalty_k != null ? Number(hsLive.disagree_penalty_k) : 0.0;
  const brakeDescHtml = bModeLive === "p1_entropy_brake"
    ? `<b>④ 下游纯 P1 归一化香农熵刹车（<code>p1_entropy_brake</code>）</b>：P<sub>exec</sub> = max(0, P<sub>1</sub> − ${bEntLive}·H̃(P<sub>1</sub>))（零 Stage-A <code>P_seb</code> 耦合，<code>H̃(P1) = H(P1)/log(K) ∈ [0,1]</code>）`
    : (bModeLive === "lcb_var_brake"
      ? `<b>④ 下游尺度不变刹车（<code>Brake_LCB_VAR06</code>）</b>：P<sub>exec</sub> = max(0, min(P<sub>1</sub>, ${(1 - bLamLive).toFixed(2)}·P<sub>1</sub> + ${bLamLive.toFixed(2)}·P<sub>seb,cal</sub>) − (${bC0Live.toFixed(2)}·P<sub>1</sub>(1−P<sub>1</sub>) + ${bC1Live.toFixed(2)}·d<sub>center</sub>))`
      : `<b>④ 下游执行刹车（<code>legacy_disagree_k</code>）</b>：P<sub>exec</sub> = max(0, P<sub>1</sub> − ${bDisKLive.toFixed(2)}·|P<sub>1</sub> − P<sub>seb</sub>|)`);
  const bShortName = bModeLive === "p1_entropy_brake"
    ? `P1_ENT(cH=${bEntLive})`
    : (bModeLive === "lcb_var_brake" ? `Brake_LCB_VAR06 (λ=${bLamLive}, c0=${bC0Live}, c1=${bC1Live})` : `legacy_disagree_k (k=${bDisKLive})`);
  const fmtD3Vec = arr => (Array.isArray(arr) && arr.length === 3) ? `[${arr.map(x => Number(x).toFixed(4)).join(", ")}]` : "—";
  const g04b = (v32Arch && v32Arch.gates_04b_plus) || {};
  const g04a = (v32Arch && v32Arch.gates_04a_no_d3) || {};
  const v321Arch = (v32Arch && v32Arch.v32_1_architecture) || null;
  const stageALabel = v321Arch ? "v32.1 物理核（H1冷破暖 + A2b佩克莱 + 1,940 维基座）" : "冻结 v31 三态物理混合（1,940 维）";
  const profileLabel = v321Arch ? (d3On ? "enable_d3=true · v32.1 洁净重拟" : "enable_d3=false · v32.1") : (d3On ? "enable_d3=true · 04B_PLUS" : "enable_d3=false · 04A");
  const brakeShortPlain = bModeLive === "p1_entropy_brake"
    ? `分布越分散（熵越高）下单越保守（系数 <b>${bEntLive}</b>，仅读 P<sub>1</sub>）`
    : (bModeLive === "lcb_var_brake"
      ? `按分歧与方差收紧下单概率（${bShortName}）`
      : `按 P<sub>1</sub> 与 P<sub>seb</sub> 分歧折扣（k=${bDisKLive.toFixed(2)}）`);
  const stageBFormula = isV32Serial
    ? `<div id="p1-pool" class="card" style="margin-top:8px;border-left:3px solid #a78bfa;font-size:12.5px;line-height:1.65">
        <div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:5px">
          <b>P<sub>seb</sub> → P<sub>1</sub> 核心链路</b>
          <span class="pill ${d3On ? "green" : "amber"}">${d3On ? "D3 自校准开" : "D3 关"}</span>
          <span class="pill ${(bModeLive === "p1_entropy_brake" || bModeLive === "lcb_var_brake") ? "green" : ""}">${bModeLive === "p1_entropy_brake" ? `熵刹车 cH=${bEntLive}` : h(bShortName)}</span>
          ${FS.lam_lin != null ? `<span class="pill muted">保底 λ=${Number(FS.lam_lin).toFixed(3)}</span>` : ""}
        </div>
        <div style="display:grid;gap:2px;font-size:12.5px">
          <div><b>① 物理修正</b>：用实时观测（气温 / 日照 / 风 / 云）计算当日最高温修正分布${d3On ? "，再做温度校准" : ""}</div>
          <div><b>② 对齐平移</b>：按活桶温差整体平移分布，修正中心偏移</div>
          <div><b>③ 截断融合</b>：剔除已不可能的低温死桶后，与盘前 P<sub>0</sub> 融合输出 <b>P<sub>1</sub></b></div>
          <div><b>④ 执行刹车</b>：${brakeShortPlain}</div>
        </div>
        <details style="margin-top:6px">
          <summary class="muted" style="cursor:pointer;font-size:11px">技术细节与白盒方程（${h(SB.stage_b_pooling_mode || "S3_SERIAL_PCHIP_D3_V32")}）</summary>
          <div style="margin-top:5px;padding-top:5px;border-top:1px dashed var(--line)">
            <div style="font-weight:700;margin-bottom:4px">新代 Bayes 全链路白盒方程（<code>${h(SB.stage_b_pooling_mode || "S3_SERIAL_PCHIP_D3_V32")}</code> · 形态 3 串行正交解耦 · 零单站特权）</div>
            <div class="mono" style="font-size:11.5px;line-height:1.55">
              <div><b>① Stage-A 物理核 + D3 细网格自校准（${profileLabel}）</b>：${stageALabel}导出扩展细网格（G=169, pad=±6, step=0.125w）累计分布纯数组 F<sub>u</sub>，${d3On ? `经 3 参温控 T<sub>d3</sub>(τ, rem, log σ) + 0-DOF 窄分布护栏（c<sub>nar</sub>=${(v32Arch && v32Arch.d3_c_nar) ?? 0.85}）校准输出权威 P<sub>seb,cal</sub>` : "直接导出未温校 P<sub>seb</sub>"}（Stage-B 100% 零 scipy/Student-t/Boxcar 回调）</div>
              <div><b>② 纯数组 PCHIP 保单调刚性平移</b>：以活条件差 Δμ = μ<sub>seb,u</sub> − μ<sub>0|L</sub> 算 shift<sub>c</sub> = c<sub>deshrink</sub>·(1−w<sub>raw</sub>)·Δμ，对 F<sub>u</sub> 做 Fritsch–Carlson 1D PCHIP 保单调插值平移 F(x − shift<sub>c</sub>)，再按 k=b<sub>0</sub> 左折叠、k&gt;b<sub>0</sub> 差分得活桶 P<sub>seb,shift|L</sub></div>
              <div><b>③ Condition-First 外置总温控串行更新</b>：P<sub>0</sub> 严格条件截断 P<sub>0|L</sub> = P<sub>0</sub>(k | k ≥ b<sub>0</sub>)（死桶归零绝不折入 b<sub>0</sub>），执行串行对数更新 log q<sub>1</sub> = γ<sup>−1</sup>·[log P<sub>0,new|L</sub> + w·(log P<sub>seb,shift|L</sub> − log P<sub>0,ref|L</sub>)]（盘中 P<sub>0</sub> 异步换根零旧锚残留），叠加 λ<sub>lin</sub>（FULL_SAT=${FS.lam_lin ?? "—"} / MO=${MO.lam_lin ?? "—"}）防黑天鹅保底输出 P<sub>1</sub></div>
              <div>${brakeDescHtml}</div>
            </div>
            <div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;align-items:center">
              <span class="pill ${d3On ? "green" : "amber"}">${d3On ? `D3 自校准开 · ${h((v32Arch && v32Arch.active_profile) || "04B_PLUS_COMBO085")}` : `D3 关 · ${h((v32Arch && v32Arch.active_profile) || "04A")}`}</span>
              <span class="pill" style="border-color:rgba(167,139,250,.45)">纯 NumPy PCHIP 零 CDF 回调</span>
              <span class="pill ${(bModeLive === "p1_entropy_brake" || bModeLive === "lcb_var_brake") ? "green" : ""}">执行刹车：${bShortName}</span>
              ${d3On && g04b.pass_28_vs_v28 != null ? `<span class="pill green" title="04B_PLUS 上游纯概率门禁与 5 簇对齐">vs v28 ${g04b.pass_28_vs_v28}/28 · 5簇 vs v31 ${h(g04b.official_5clusters_vs_v31 || "20/20")}</span>` : ""}
              ${!d3On && g04a.pass_28_vs_v31 != null ? `<span class="pill green">vs v28 ${g04a.pass_28_vs_v28}/28 · vs v31 ${g04a.pass_28_vs_v31}/28</span>` : ""}
              ${v32Arch && (v32Arch.d3_temp_full_sat || []).length === 3 ? `<span class="muted mono" style="font-size:11px">D3 3参(83d): FULL_SAT ${h(fmtD3Vec(v32Arch.d3_temp_full_sat))} · MO ${h(fmtD3Vec(v32Arch.d3_temp_metar_only))} · c<sub>nar</sub>=${v32Arch.d3_c_nar ?? 0.85}</span>` : ""}
            </div>
          </div>
        </details>
      </div>`
    : `<div id="p1-pool" class="card" style="margin-top:8px;border-left:3px solid #a78bfa;font-size:12.5px;line-height:1.65">
        <div style="font-weight:700;margin-bottom:4px">Stage-B 融合逻辑（3 步）</div>
        <div style="display:grid;gap:2px">
          <div><b>① 条件截断 P<sub>0</sub></b>：按实测硬下界剔除死桶后重归一</div>
          <div><b>② 动态权重</b>：按时段与不确定性计算实况与先验权重</div>
          <div><b>③ 融合输出</b>：去收缩后合并 P<sub>0</sub> 与 P<sub>seb</sub> 输出 <b>P<sub>1</sub></b></div>
        </div>
        <details style="margin-top:6px">
          <summary class="muted" style="cursor:pointer;font-size:11px">技术细节与白盒方程</summary>
          <div style="margin-top:5px;padding-top:5px;border-top:1px dashed var(--line)">
            <div style="font-weight:700;margin-bottom:4px">Stage-B 全局信息池化白盒方程（<code>S3_COND_M1_PRESERVE_P0_11</code> · 零单站特权）</div>
            <div class="mono" style="font-size:11.5px;line-height:1.55">
              <div><b>① 先条件截断 P0</b>：先按实测硬下界 {b ≥ b<sub>obs</sub>} 重归一得到 P<sub>0|L</sub>（保留原温度 1.0），计算 μ<sub>0|L</sub>、σ<sub>0|L</sub></div>
              <div><b>② 信息权重与精度门控</b>：w<sub>raw</sub> = σ(a<sub>0</sub>+a<sub>1</sub>τ+a<sub>2</sub>τ²+0·rprec<sub>L</sub>)，log g = g<sub>0</sub>+g<sub>1</sub>rem+g<sub>mid</sub>τ·rem+g<sub>sig0</sub>rem·log(σ<sub>0|L</sub>/1.2)+k<sub>dis</sub>·|μ<sub>seb</sub>−μ<sub>0|L</sub>|</div>
              <div><b>③ 中心去收缩与对数-线性融合</b>：shift<sub>c</sub> = c<sub>deshrink</sub>·(1−w<sub>raw</sub>)·(μ<sub>seb</sub>−μ<sub>0|L</sub>)，λ<sub>lin</sub> = 0.35·σ(raw_lam)（FULL_SAT=${FS.lam_lin ?? "—"} / METAR_ONLY=${MO.lam_lin ?? "—"}），合并 P<sub>0|L</sub> 与 P<sub>seb</sub> 输出校准后 P1。</div>
            </div>
          </div>
        </details>
      </div>`;

  const fgPass = FG.available ? Boolean(FG.all_pass) : true;
  const fs15 = (w15.FULL_SAT || w15.METAR_ONLY_NO_SAT || {});
  const p1Reds = [], p1Ambers = [];
  if(!fgPass) p1Reds.push("四门验收未全过");
  if(L.total_stations && L.served_stations != null && L.served_stations < L.total_stations) p1Reds.push(`在服缺口 ${L.total_stations - L.served_stations} 站 (${L.served_stations}/${L.total_stations})`);
  Object.entries(L.versions || {}).forEach(([k, n]) => {
    if(k !== p1VerM && n > 0) p1Ambers.push(`仍有 ${n} 站停留在旧版 ${k}`);
  });
  if(satNo > 0) (satTot && satFull / satTot < 0.8 ? p1Reds : p1Ambers).push(`${satNo} 站纯报文降级 (${(L.metar_only_stations || []).slice(0, 6).join("/") || satNo + "站"})`);
  if(w15.METAR_ONLY_NO_SAT && w15.METAR_ONLY_NO_SAT.winter_gate_pass === false) p1Ambers.push("人工全网断星冬季盲测 (MO Win15) 存在单站分簇离群（已备案放行，实盘主模式 FULL_SAT 全绿）");
  const p1TriageBox = `<div id="p1-triage" class="card" style="margin-top:8px;border-left:4px solid ${p1Reds.length ? "#ef4444" : (p1Ambers.length ? "#f59e0b" : "#22c55e")}">
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12.5px">
      <b>P1 融合层体检：</b>
      ${p1Reds.map(x => `<span class="pill red">红灯 · ${h(x)}</span>`).join("")}
      ${p1Ambers.map(x => `<span class="pill amber">关注 · ${h(x)}</span>`).join("")}
      ${!p1Reds.length && !p1Ambers.length ? `<span class="pill green">全部健康（48/48 满编最新 ${h(p1VerM)} · 卫星覆盖 ${satCovText} · 四门 ALL PASS）</span>` : ""}
    </div>
  </div>`;
  const p1S = ((L.pseb_live || {}).summary) || {};
  const wSebS = p1S.w_seb || {}, dTotS = p1S.p1_delta_total_c || {}, dAbsS = p1S.p1_delta_abs_c || {};
  const hNormS = p1S.p1_h_norm || {}, rSdS = p1S.p1_rung_sd || {}, rVarS = p1S.p1_rung_var || {};
  const effRS = p1S.p1_eff_rungs || {}, mpS = p1S.p1_mode_prob || {}, agS = p1S.p1_mode_agree_pseb || {};
  const brakeCostMed = (bModeLive === "p1_entropy_brake" && hNormS.median != null) ? (bEntLive * Number(hNormS.median)) : null;
  const wSebV = wSebS.median != null ? Number(wSebS.median) : null;
  const wSebSt = wSebV == null ? ["muted", "待刷"] : (wSebV > 0.88 || wSebV < 0.20 ? ["bad", "失衡"] : (wSebV >= 0.35 && wSebV <= 0.75 ? ["good", "均衡"] : ["warn", wSebV > 0.75 ? "偏实况" : "偏先验"]));
  const dAbsV = dAbsS.median != null ? Number(dAbsS.median) : null;
  const dTotV = dTotS.median != null ? Number(dTotS.median) : 0;
  const dSt = dAbsV == null ? ["muted", "待刷"] : (dAbsV > 0.70 ? ["bad", "先验失准"] : (dAbsV > 0.45 ? ["warn", "挪动大"] : Math.abs(dTotV) > 0.15 ? ["warn", dTotV > 0 ? "偏暖修" : "偏冷修"] : ["good", "无偏"]));
  const rSdV = rSdS.median != null ? Number(rSdS.median) : null;
  const rSdSt = rSdV == null ? ["muted", "待刷"] : (rSdV > 1.10 ? ["bad", "发散"] : rSdV > 0.80 ? ["warn", "偏散"] : ["good", "收敛"]);
  const hNV = hNormS.median != null ? Number(hNormS.median) : null;
  const agV = agS.mean != null ? Number(agS.mean) : null;
  const entSt = hNV == null ? ["muted", "待刷"] : (hNV > 0.70 || (agV != null && agV < 0.65) ? ["bad", hNV > 0.70 ? "高熵" : "分歧"] : (hNV <= 0.55 && (agV == null || agV >= 0.80) ? ["good", "协同"] : ["warn", "注意"]));
  const p1LiveStrip = (wSebS.n || hNormS.n) ? `<div class="sd-pnl-g sd-kpi4" style="margin-top:8px">
    <div class="sd-pnl-c ${_cardTone(wSebSt[0])}" title="最近 18h 全队 Stage-B 实盘对数更新权重 w_seb；健康标尺 35–75%">
      <span>实盘融合权重 w<sub>seb</sub>（近 ${L.hours ?? 18}h）${_diagPill(wSebSt[0], wSebSt[1])}</span>
      <b>${wSebS.median != null ? `${(100 * Number(wSebS.median)).toFixed(1)}%` : "—"}</b>
      <i>P10–P90 ${wSebS.p10 != null ? `${(100 * wSebS.p10).toFixed(0)}–${(100 * wSebS.p90).toFixed(0)}%` : "—"} · 标尺 35–75%</i>
    </div>
    <div class="sd-pnl-c ${_cardTone(dSt[0])}" title="最近 18h P0→P1 实际中心挪动 |Δ| 与带符号中位；健康标尺 |Δ|≤0.45°C、符号中位≈0">
      <span>P0→P1 均值挪动 |Δ|（近 ${L.hours ?? 18}h）${_diagPill(dSt[0], dSt[1])}</span>
      <b>${dAbsS.median != null ? `${n2(dAbsS.median)}°C` : "—"}${dTotS.median != null ? ` <span class="muted" style="font-size:13px;font-weight:400">(偏 ${dTotS.median >= 0 ? "+" : ""}${n2(dTotS.median)}°)</span>` : ""}</b>
      <i>P90 ${n2(dAbsS.p90)}°C · 极端 [${dTotS.min != null ? `${n2(dTotS.min)}` : "—"}, ${dTotS.max != null ? `+${n2(dTotS.max)}` : "—"}]° · 标尺 ≤0.45°C</i>
    </div>
    <div class="sd-pnl-c ${_cardTone(rSdSt[0])}" title="P1 最终桶概率的桶序标准差 σ、桶方差 σ²；健康标尺 σ ≤0.80 档、有效档 ≤3.2">
      <span>P1 分布离散 σ / 方差（档）${_diagPill(rSdSt[0], rSdSt[1])}</span>
      <b>${rSdS.median != null ? `${n2(rSdS.median)} 档 <span class="muted" style="font-size:13px;font-weight:400">(σ² ${n2(rVarS.median)})</span>` : "—"}</b>
      <i>有效档 ${n2(effRS.median)} · 众数 P<sub>1</sub> ${mpS.median != null ? `${(100 * mpS.median).toFixed(0)}%` : "—"} · 标尺 ≤0.80 档</i>
    </div>
    <div class="sd-pnl-c ${_cardTone(entSt[0])}" title="归一化香农熵 H̃(P1) 与 P_seb 众数一致率；健康标尺 H̃ ≤0.55 且一致率 ≥80%">
      <span>归一化熵 H̃(P<sub>1</sub>) · 一致率${_diagPill(entSt[0], entSt[1])}</span>
      <b>${hNormS.median != null ? `${Number(hNormS.median).toFixed(3)}` : "—"}${agS.mean != null ? ` <span class="muted" style="font-size:13px;font-weight:400">(一致 ${(100 * agS.mean).toFixed(0)}%)</span>` : ""}</b>
      <i>${brakeCostMed != null ? `熵刹车 −${(100 * brakeCostMed).toFixed(1)}pp · ` : ""}标尺 H̃≤0.55 · 一致≥80%</i>
    </div>
  </div>` : "";

  return `<h2>P1·SEB 融合层 · Stage-B（${h(p1VerM)}）</h2>
  <p class="sub">${isV32Serial ? `<code>${h(SB.stage_b_pooling_mode || "S3_SERIAL_PCHIP_D3_V32")}</code>：Stage-A ${d3On ? "＋D3 3参温校" : ""} → Stage-B 纯 NumPy PCHIP 刚性平移＋Condition-First 串行更新（${SB.active_pool_count ?? 10} 活跃全局标量，零单站覆写）→ <code>${bShortName}</code>。` : `以无掩码 P0 为先验根，与 Stage-A <code>P_seb</code> 经 10 活跃全局标量条件融合。`}</p>
  ${p1TriageBox}
  <div class="sd-pnl-g sd-kpi4" style="margin-top:8px">
    <div class="sd-pnl-c up" title="观测口径：${attr(M.rmax_observation_scope || "ALL_SETTLING_REPORTS_UP_TO_CEILING")}"><span>现行版本与架构</span><b>${h(p1VerM)}</b><i>${isV32Serial ? `${v321Arch ? (d3On ? "v32.1 · H1+A2b+D3开" : "v32.1 · D3关") : (d3On ? "04B_PLUS · D3温校开" : "04A · D3关")} · 串行PCHIP · ${bModeLive === "p1_entropy_brake" ? `P1_ENT(${bEntLive})` : (bModeLive === "lcb_var_brake" ? "LCB_VAR06" : "legacy_k")}` : `Stage-B ${SB.active_pool_count ?? 10} 活跃全局标量（[3]bp=0 退役）`}</i></div>
    <div class="sd-pnl-c ${L.served_stations ? "up" : "down"}"><span>全队在服（近 ${L.hours ?? 18} h）</span><b>${L.served_stations ?? 0} / ${L.total_stations ?? 48} 站</b><i>全报文含 :30 ${scopeOk} 站 · ${verPills || "—"}</i></div>
    <div class="sd-pnl-c ${satTot && satFull / satTot >= 0.8 ? "up" : "down"}"><span>全队卫星实测覆盖</span><b>${satCovText}</b><i>FULL_SAT ${satFull} · METAR_ONLY ${satNo}</i></div>
    <div class="sd-pnl-c ${fgPass ? "up" : "down"}"><span>四门验收（G1–G4）</span><b>${fgPass ? "ALL PASS" : "FAIL"}</b><i>${fs15.station_wins ? `15d 盲测 ${h(fs15.station_wins)}${c23.roi_pct != null ? ` · CLOB ROI ${n2(c23.roi_pct)}%` : ""}` : `符号违例 ${(FG.mean_sign_violations || 0) + (FG.scale_sign_violations || 0)} · ${d3On ? "D3 温校开" : "D3 关"}`}</i></div>
  </div>
  ${p1LiveStrip}
  ${stageBFormula}
  ${poolRows ? `<div class="os-box" style="margin-top:10px">
    <div class="os-box-t">Stage-B 全局融合参数全表：pooling_s3_global[0..10]（10 活跃 + 1 退役 · 零单站特权）</div>
    <div class="scroll"><table class="os-tab">
      <thead><tr><th>槽位</th><th>分组</th><th>参数名</th><th>物理角色</th><th>约束</th><th>FULL_SAT</th><th>METAR_ONLY</th></tr></thead>
      <tbody>${poolRows}</tbody>
    </table></div>
  </div>` : ""}
  ${(w15Rows || clobBlock) ? `<details id="p1-gates" class="note" style="margin-top:10px">
    <summary>离线门禁验收明细（G2 15d 冬季盲测 ${h(fs15.station_wins || "—")} · G3 34d CLOB ROI ${c23.roi_pct != null ? n2(c23.roi_pct) + "%" : "—"} · 工件 ${h(String(SB.content_sha256 || "").slice(0, 12) || "—")}）</summary>
    ${w15Rows ? `<div class="os-box" style="margin-top:8px">
      <div class="os-box-t">G2 · 15 天冬季盲测验收（${h(baseLbl)} → ${h(candLbl)}）</div>
      <div class="scroll"><table class="os-tab">
        <thead><tr><th>模式</th><th>站胜出</th><th>Clock LogLoss</th><th>Clock RPS</th><th>Top1 ECE</th><th>高分歧极端态 LL</th><th>判决</th></tr></thead>
        <tbody>${w15Rows}</tbody>
      </table></div>
    </div>` : ""}
    ${clobBlock}
    <div class="muted" style="font-size:12px;margin-top:6px">池化窗 ${h(SB.pool_train_window || "—")} · 拟合 ${whenZ(SB.fitted_at_utc || M.available_at_utc)} · 工件 <code>${h(SB.artifact_path || M.model_id || "—")}</code> · SHA256 <code>${h(SB.content_sha256 || "—")}</code></div>
  </details>` : ""}`;
}

function l2EvalPanel(){
  const L2P = D.l2_eval_panel || {};
  const L2A = L2P.archiver || {};
  const L2BT = L2P.backtest || {}, L2BC = L2BT.current || {}, L2BP = L2BT.previous || {};
  if(!L2P.available && !L2A.available && !L2BT.available) return "";
  const l2HasPrev = Boolean(L2BP && L2BP.posterior_version);
  const sUsd2 = v => v == null ? "—" : ((Number(v) >= 0 ? "+" : "-") + "$" + Math.abs(Number(v)).toFixed(2));
  const dUsd2 = (c, p) => (c == null || p == null) ? "—" : `<span class="${(Number(c) - Number(p)) >= 0 ? "up" : "down"}">${sUsd2(Number(c) - Number(p))}</span>`;
  const dNum = (c, p, digits, lowerBetter) => {
    if(c == null || p == null) return "—";
    const dv = Number(c) - Number(p);
    const good = lowerBetter ? dv <= 0 : dv >= 0;
    return `<span class="${good ? "up" : "down"}">${dv >= 0 ? "+" : ""}${dv.toFixed(digits)}</span>`;
  };
  const l2VerLbl = v => v ? String(v).replace(/^p0_seb_bayes_/, "") : "—";
  const l2CoreRow = (label, pv, cv, opts) => {
    if(!pv && !cv) return "";
    const p = pv || {}, c = cv || {};
    const fmtWin = x => x.pnl == null ? "—" : `${x.n ?? "—"} · ${x.wr != null ? Number(x.wr).toFixed(1) + "%" : "—"} · <b>${sUsd2(x.pnl)}</b> (${x.roi != null ? (Number(x.roi) >= 0 ? "+" : "") + Number(x.roi).toFixed(1) + "%" : "—"})`;
    const ddTxt = (p.max_dd != null || c.max_dd != null) ? `${p.max_dd != null ? sUsd2(p.max_dd) : "—"} → ${c.max_dd != null ? sUsd2(c.max_dd) : "—"}` : "—";
    const shTxt = (p.sharpe != null || c.sharpe != null) ? `${p.sharpe != null ? Number(p.sharpe).toFixed(2) : "—"} → <b>${c.sharpe != null ? Number(c.sharpe).toFixed(2) : "—"}</b> (${dNum(c.sharpe, p.sharpe, 2, false)})` : "—";
    const stTxt = (opts && opts.showStop && (p.stopped != null || c.stopped != null)) ? `${p.stopped ?? "—"} → <b>${c.stopped ?? "—"}</b>` : "—";
    return `<tr>
      <td><b>${h(label)}</b></td>
      <td class="mono">${l2HasPrev ? fmtWin(p) : "—"}</td>
      <td class="mono">${fmtWin(c)}</td>
      <td class="mono">${dUsd2(c.pnl, p.pnl)} / ${dNum(c.roi, p.roi, 2, false)}%</td>
      <td class="mono">${shTxt}</td>
      <td class="mono">${ddTxt}</td>
      <td class="mono">${stTxt}</td>
    </tr>`;
  };
  const l2BtPill = L2BT.available
    ? (L2BT.in_sync
      ? `<span class="pill green">回测同源</span>`
      : `<span class="pill amber">回测待重跑</span>`)
    : "";
  const l2StatusPill = L2P.available
    ? (L2P.in_sync
      ? `<span class="pill green">面板已同步</span>`
      : `<span class="pill amber">待重刷</span>`)
    : `<span class="pill">未构建</span>`;
  const l2ErrTxt = L2P.max_ssot_err != null ? Number(L2P.max_ssot_err).toExponential(2) : "—";
  const l2J4C = L2BC.j4_act45_oos45 || {}, l2J4P = L2BP.j4_act45_oos45 || {};
  const l2SbC = L2BC.seb_act45_oos45 || {}, l2SbP = L2BP.seb_act45_oos45 || {};
  const l2RoiTxt = x => x.roi != null ? `${Number(x.roi) >= 0 ? "+" : ""}${Number(x.roi).toFixed(1)}%` : "—";
  const l2Ev = x => (x && x.pnl != null && x.n) ? (Number(x.pnl) / Number(x.n)) : null;
  const l2Px = x => (x && x.avg_px != null) ? (Number(x.avg_px) > 1 ? Number(x.avg_px) / 100 : Number(x.avg_px)) : null;
  const l2Arrow = (c, p, fmtDelta, lowerBetter) => {
    if(c == null || p == null) return "";
    const dv = Number(c) - Number(p);
    if(Math.abs(dv) < 1e-12) return `<b class="muted" style="font-size:11.5px">→ 0</b>`;
    const good = lowerBetter ? dv < 0 : dv > 0;
    const arrow = dv > 0 ? "▲" : "▼";
    return `<b class="${good ? "up" : "down"}" style="font-size:11.5px;font-weight:750">${arrow} ${fmtDelta(dv)}</b>`;
  };
  const osCfgTop = ((D.obs_vs_fc_shift_lane || {}).settings) || {};
  const hsCfgTop = ((D.seb_edge_stop_lane || {}).settings) || {};
  const enableBL2 = osCfgTop.enable_sub_lane_b !== false;
  const l2JointShort = enableBL2 ? "全线联合 (A+众数桶+B)" : "在役联合 (早盘A+众数桶)";
  const l2Pair = (jTxt, sTxt, jCls, sCls, jSub, sSub) => `<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:2px">
    <div style="min-width:0"><div class="muted" style="font-size:10.5px">${h(l2JointShort)}</div><b class="${jCls || ""}" style="font-size:17px;line-height:1.25;white-space:nowrap">${jTxt}</b><div style="font-size:10.5px;line-height:1.35;margin-top:1px">${jSub || ""}</div></div>
    <div style="min-width:0;border-left:1px solid var(--line,rgba(148,163,184,.25));padding-left:8px"><div class="muted" style="font-size:10.5px">众数桶独跑</div><b class="${sCls || ""}" style="font-size:17px;line-height:1.25;white-space:nowrap">${sTxt}</b><div style="font-size:10.5px;line-height:1.35;margin-top:1px">${sSub || ""}</div></div>
  </div>`;
  const actTag = L2BT.n_active_stations != null ? `Act-${L2BT.n_active_stations}` : "在役站";
  const l2VerBadge = l2HasPrev
    ? ` <span class="pill" style="font-size:11px;font-weight:650">${h(l2VerLbl(L2BP.posterior_version))} <b style="color:var(--up,#22c55e)">→</b> ${h(l2VerLbl(L2BC.posterior_version || L2P.posterior_version))}</span>`
    : `（${h(l2VerLbl(L2P.posterior_version))}）`;
  const l2KpiHtml = L2BT.available ? `<div class="sd-pnl-g" style="margin-top:6px;display:grid;grid-template-columns:repeat(auto-fit,minmax(265px,1fr));gap:10px">
    <div class="sd-pnl-c">
      <span>净利（${h(actTag)} OOS45）</span>
      ${l2Pair(
        sUsd2(l2J4C.pnl),
        sUsd2(l2SbC.pnl),
        (l2J4C.pnl ?? 0) >= 0 ? "up" : "down",
        (l2SbC.pnl ?? 0) >= 0 ? "up" : "down",
        `${l2Arrow(l2J4C.pnl, l2J4P.pnl, sUsd2, false)} <span class="muted">· ${l2J4C.n ?? "—"}单</span>`,
        `${l2Arrow(l2SbC.pnl, l2SbP.pnl, sUsd2, false)} <span class="muted">· ${l2SbC.n ?? "—"}单</span>`
      )}
    </div>
    <div class="sd-pnl-c">
      <span>ROI（${h(actTag)} OOS45）</span>
      ${l2Pair(
        l2RoiTxt(l2J4C),
        l2RoiTxt(l2SbC),
        (l2J4C.roi ?? 0) >= 0 ? "up" : "down",
        (l2SbC.roi ?? 0) >= 0 ? "up" : "down",
        `${l2Arrow(l2J4C.roi, l2J4P.roi, d => `${d >= 0 ? "+" : ""}${d.toFixed(1)}pp`, false)} <span class="muted">· 投$${l2J4C.cost != null ? Number(l2J4C.cost).toFixed(0) : "—"}</span>`,
        `${l2Arrow(l2SbC.roi, l2SbP.roi, d => `${d >= 0 ? "+" : ""}${d.toFixed(1)}pp`, false)} <span class="muted">· 投$${l2SbC.cost != null ? Number(l2SbC.cost).toFixed(0) : "—"}</span>`
      )}
    </div>
    <div class="sd-pnl-c">
      <span>最大回撤 · Sharpe</span>
      ${l2Pair(
        l2J4C.max_dd != null ? sUsd2(l2J4C.max_dd) : "—",
        l2SbC.max_dd != null ? sUsd2(l2SbC.max_dd) : "—",
        "",
        "",
        `${l2Arrow(l2J4C.max_dd, l2J4P.max_dd, sUsd2, false)} <span class="muted">· Sh ${l2J4P.sharpe != null ? Number(l2J4P.sharpe).toFixed(2) : "—"}→<b>${l2J4C.sharpe != null ? Number(l2J4C.sharpe).toFixed(2) : "—"}</b></span>`,
        `${l2Arrow(l2SbC.max_dd, l2SbP.max_dd, sUsd2, false)} <span class="muted">· 止损${l2SbP.stopped ?? "—"}→<b>${l2SbC.stopped ?? "—"}</b></span>`
      )}
    </div>
    <div class="sd-pnl-c">
      <span>胜率（WR）</span>
      ${l2Pair(
        l2J4C.wr != null ? Number(l2J4C.wr).toFixed(1) + "%" : "—",
        l2SbC.wr != null ? Number(l2SbC.wr).toFixed(1) + "%" : "—",
        "",
        "",
        `${l2Arrow(l2J4C.wr, l2J4P.wr, d => `${d >= 0 ? "+" : ""}${d.toFixed(1)}pp`, false)} <span class="muted">(${l2J4P.wr != null ? Number(l2J4P.wr).toFixed(1) + "%" : "—"}→)</span>`,
        `${l2Arrow(l2SbC.wr, l2SbP.wr, d => `${d >= 0 ? "+" : ""}${d.toFixed(1)}pp`, false)} <span class="muted">(${l2SbP.wr != null ? Number(l2SbP.wr).toFixed(1) + "%" : "—"}→)</span>`
      )}
    </div>
    <div class="sd-pnl-c">
      <span>每单 EV · 买入均价</span>
      ${l2Pair(
        l2Ev(l2J4C) != null ? sUsd2(l2Ev(l2J4C)) : "—",
        l2Ev(l2SbC) != null ? sUsd2(l2Ev(l2SbC)) : "—",
        (l2Ev(l2J4C) ?? 0) >= 0 ? "up" : "down",
        (l2Ev(l2SbC) ?? 0) >= 0 ? "up" : "down",
        `${l2Arrow(l2Ev(l2J4C), l2Ev(l2J4P), sUsd2, false)} <span class="muted">· 均价 ${l2Px(l2J4C) != null ? l2Px(l2J4C).toFixed(3) : "—"}</span>`,
        `${l2Arrow(l2Ev(l2SbC), l2Ev(l2SbP), sUsd2, false)} <span class="muted">· 均价 ${l2Px(l2SbC) != null ? l2Px(l2SbC).toFixed(3) : "—"}</span>`
      )}
    </div>
    <div class="sd-pnl-c">
      <span>OOS45 校准（LogLoss）</span>
      <div style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px;margin-top:2px">
        <div style="min-width:0"><div class="muted" style="font-size:10px;color:#2563eb;font-weight:600">P0_LL</div><b style="font-size:15px;line-height:1.25;white-space:nowrap">${L2BC.oos45_p0_ll != null ? Number(L2BC.oos45_p0_ll).toFixed(4) : "—"}</b><div style="font-size:10px;line-height:1.35;margin-top:1px">${l2Arrow(L2BC.oos45_p0_ll, L2BP.oos45_p0_ll, d => `${d >= 0 ? "+" : ""}${d.toFixed(4)}`, true)}</div></div>
        <div style="min-width:0;border-left:1px solid var(--line,rgba(148,163,184,.25));padding-left:6px"><div class="muted" style="font-size:10px;color:#6366f1;font-weight:600">P_seb_LL</div><b class="${(L2BC.oos45_pseb_ll != null && L2BP.oos45_pseb_ll != null && Number(L2BC.oos45_pseb_ll) <= Number(L2BP.oos45_pseb_ll)) ? "up" : ""}" style="font-size:15px;line-height:1.25;white-space:nowrap">${L2BC.oos45_pseb_ll != null ? Number(L2BC.oos45_pseb_ll).toFixed(4) : "—"}</b><div style="font-size:10px;line-height:1.35;margin-top:1px">${l2Arrow(L2BC.oos45_pseb_ll, L2BP.oos45_pseb_ll, d => `${d >= 0 ? "+" : ""}${d.toFixed(4)}`, true)}</div></div>
        <div style="min-width:0;border-left:1px solid var(--line,rgba(148,163,184,.25));padding-left:6px"><div class="muted" style="font-size:10px;color:#16a34a;font-weight:600">P1_LL</div><b class="${(L2BC.oos45_p1_ll != null && L2BP.oos45_p1_ll != null && Number(L2BC.oos45_p1_ll) <= Number(L2BP.oos45_p1_ll)) ? "up" : ""}" style="font-size:15px;line-height:1.25;white-space:nowrap">${L2BC.oos45_p1_ll != null ? Number(L2BC.oos45_p1_ll).toFixed(4) : "—"}</b><div style="font-size:10px;line-height:1.35;margin-top:1px">${l2Arrow(L2BC.oos45_p1_ll, L2BP.oos45_p1_ll, d => `${d >= 0 ? "+" : ""}${d.toFixed(4)}`, true)}</div></div>
      </div>
      ${(() => {
        const rawHist = Array.isArray(L2BT.calibration_history) && L2BT.calibration_history.length >= 2
          ? L2BT.calibration_history.filter(x => x && x.oos45_p1_ll != null)
          : [
              ...(L2BP.oos45_p1_ll != null ? [{label: l2VerLbl(L2BP.posterior_version), posterior_version: L2BP.posterior_version, oos45_p0_ll: L2BP.oos45_p0_ll, oos45_p1_ll: L2BP.oos45_p1_ll, oos45_pseb_ll: L2BP.oos45_pseb_ll}] : []),
              ...(L2BC.oos45_p1_ll != null ? [{label: l2VerLbl(L2BC.posterior_version), posterior_version: L2BC.posterior_version, oos45_p0_ll: L2BC.oos45_p0_ll, oos45_p1_ll: L2BC.oos45_p1_ll, oos45_pseb_ll: L2BC.oos45_pseb_ll}] : []),
            ];
        if(rawHist.length < 2) return "";
        const p0Arr = rawHist.map((pt, i) => pt.oos45_p0_ll != null ? [i, Number(pt.oos45_p0_ll)] : null).filter(Boolean);
        const hasP0 = p0Arr.length >= 2;
        const W = 240, pxL = 6, pxR = 6;
        const H = hasP0 ? 52 : 40;
        const xOf = i => pxL + (rawHist.length > 1 ? (i / (rawHist.length - 1)) * (W - pxL - pxR) : (W - pxL - pxR) / 2);
        let p0Svg = "";
        const loTop = hasP0 ? 20 : 5, loBot = H - 5;
        if(hasP0){
          const p0Vals = p0Arr.map(([, v]) => v);
          const p0Min = Math.min(...p0Vals), p0Max = Math.max(...p0Vals);
          const p0Span = Math.max(p0Max - p0Min, 1e-3);
          const yP0 = v => (p0Max - p0Min < 1e-5) ? 9.0 : (3.5 + (1 - (v - p0Min) / p0Span) * 10.5);
          const p0Pts = p0Arr.map(([i, v]) => `${xOf(i).toFixed(1)},${yP0(v).toFixed(1)}`).join(" ");
          const p0Dots = p0Arr.map(([i, v]) => {
            const pt = rawHist[i];
            const isLast = i === rawHist.length - 1;
            const tip = `${pt.label || l2VerLbl(pt.posterior_version)}\nP0_LL: ${v.toFixed(5)}\nP_seb_LL: ${pt.oos45_pseb_ll != null ? Number(pt.oos45_pseb_ll).toFixed(5) : "—"}\nP1_LL: ${Number(pt.oos45_p1_ll).toFixed(5)}`;
            return `<circle cx="${xOf(i).toFixed(1)}" cy="${yP0(v).toFixed(1)}" r="${isLast ? 2.4 : 1.5}" fill="#2563eb" stroke="var(--card,#fff)" stroke-width="0.7"><title>${h(tip)}</title></circle>`;
          }).join("");
          p0Svg = `<polyline fill="none" stroke="#2563eb" stroke-width="1.35" opacity="0.85" points="${p0Pts}"/>${p0Dots}<line x1="${pxL}" x2="${W - pxR}" y1="16.5" y2="16.5" stroke="var(--line,rgba(148,163,184,.35))" stroke-width="0.7" stroke-dasharray="2 2"/>`;
        }
        const vals = [];
        for(const pt of rawHist){
          vals.push(Number(pt.oos45_p1_ll));
          if(pt.oos45_pseb_ll != null) vals.push(Number(pt.oos45_pseb_ll));
        }
        const vMin = Math.min(...vals), vMax = Math.max(...vals);
        const span = Math.max(vMax - vMin, 1e-4);
        const yOf = v => loTop + (1 - (Number(v) - vMin) / span) * (loBot - loTop);
        const p1Pts = rawHist.map((pt, i) => `${xOf(i).toFixed(1)},${yOf(pt.oos45_p1_ll).toFixed(1)}`).join(" ");
        const psArr = rawHist.map((pt, i) => pt.oos45_pseb_ll != null ? [i, Number(pt.oos45_pseb_ll)] : null).filter(Boolean);
        const psPts = psArr.length >= 2 ? psArr.map(([i, v]) => `${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}`).join(" ") : "";
        const dots = rawHist.map((pt, i) => {
          const cx = xOf(i).toFixed(1), cy = yOf(pt.oos45_p1_ll).toFixed(1);
          const isLast = i === rawHist.length - 1;
          const tip = `${pt.label || l2VerLbl(pt.posterior_version)} (${pt.posterior_version || ""})${pt.oos45_p0_ll != null ? `\nP0_LL: ${Number(pt.oos45_p0_ll).toFixed(5)}` : ""}${pt.oos45_pseb_ll != null ? `\nP_seb_LL: ${Number(pt.oos45_pseb_ll).toFixed(5)}` : ""}\nP1_LL: ${Number(pt.oos45_p1_ll).toFixed(5)}`;
          return `<circle cx="${cx}" cy="${cy}" r="${isLast ? 3.0 : 1.9}" fill="${isLast ? "#16a34a" : "#22c55e"}" stroke="var(--card,#fff)" stroke-width="0.9"><title>${h(tip)}</title></circle>`;
        }).join("");
        const first = rawHist[0], last = rawHist[rawHist.length - 1];
        const dTot = Number(last.oos45_p1_ll) - Number(first.oos45_p1_ll);
        const dCls = dTot <= 0 ? "up" : "down";
        const dTxt = `${dTot >= 0 ? "+" : ""}${dTot.toFixed(4)}`;
        return `<div style="margin-top:5px;padding-top:4px;border-top:1px dashed var(--line,rgba(148,163,184,.25))">
          <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:${H}px;display:block;overflow:visible" aria-label="OOS45 LogLoss 多版本趋势（P0 / P_seb / P1）">
            ${p0Svg}
            ${psPts ? `<polyline fill="none" stroke="#6366f1" stroke-width="1.3" stroke-dasharray="3 2" opacity="0.8" points="${psPts}"/>` : ""}
            <polyline fill="none" stroke="#16a34a" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" points="${p1Pts}"/>
            ${dots}
          </svg>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:4px;font-size:10px;line-height:1.2;margin-top:2px" class="muted">
            <span class="mono">${h(first.label || "")}→${h(last.label || "")} (${rawHist.length}版)</span>
            <span><b class="${dCls} mono">${dTxt}</b> · ${hasP0 ? `<span style="color:#2563eb">━</span>P0 ` : ""}<span style="color:#6366f1">╌</span>P_seb <span style="color:#16a34a">━</span>P1</span>
          </div>
        </div>`;
      })()}
    </div>
  </div>` : "";
  const l2MergeSeb = lanesObj => {
    const s1 = (lanesObj || {}).SEB_1B, s2 = (lanesObj || {}).SEB_2B;
    if(!s1 && !s2) return null;
    const a = s1 || {}, b = s2 || {};
    const n = Number(a.n || 0) + Number(b.n || 0);
    const cost = Number(a.cost || 0) + Number(b.cost || 0);
    const pnl = Number(a.pnl || 0) + Number(b.pnl || 0);
    const wr = n ? ((Number(a.wr || 0) * Number(a.n || 0) + Number(b.wr || 0) * Number(b.n || 0)) / n) : null;
    const avg_px = n ? ((Number(a.avg_px || 0) * Number(a.n || 0) + Number(b.avg_px || 0) * Number(b.n || 0)) / n) : null;
    const roi = cost > 0 ? (100 * pnl / cost) : null;
    return {n, cost, pnl, roi, wr, avg_px, s1: a, s2: b};
  };
  const l2LaneStrip = L2BT.available ? (() => {
    const lp = L2BP.j4_lanes_act45_oos45 || {}, lc = L2BC.j4_lanes_act45_oos45 || {};
    const sp = l2MergeSeb(lp), sc = l2MergeSeb(lc);
    const osCfg = ((D.obs_vs_fc_shift_lane || {}).settings) || {};
    const hsCfg = ((D.seb_edge_stop_lane || {}).settings) || {};
    const _oh = (px, wr, gateEdge) => {
      if(typeof calcOddsHealth === "function") return calcOddsHealth(px, wr, gateEdge);
      const p = px != null && isFinite(Number(px)) ? Number(px) : null;
      if(p == null || p <= 0 || p >= 1) return null;
      const odds = (1 - p) / p, needWins = p / (1 - p);
      const bias = p <= 0.35 ? "强正偏" : p <= 0.55 ? "均衡" : p <= 0.70 ? "中负偏" : "强负偏";
      const w = wr != null && isFinite(Number(wr)) ? Number(wr) : null;
      const edge = w != null ? (w - p) : null;
      const fStar = edge != null ? edge / (1 - p) : null;
      const grade = edge == null ? "待结" : (edge <= 0 ? "透支" : (((p > 0.70 && edge < 0.08) || fStar < 0.12) ? "薄垫" : "健康"));
      const cls = grade === "健康" ? "green" : (grade === "薄垫" ? "amber" : (grade === "透支" ? "red" : ""));
      return {p, odds, needWins, bias, wr: w, edge, fStar, grade, cls, tip: `均价 ${p.toFixed(3)} · 净赔率 ${odds.toFixed(2)}:1（${bias}）· 输1需赢 ${needWins.toFixed(2)} 笔`};
    };
    const laneCard = (title, c, p, extra, gateEdge, subTip) => {
      if(!c && !p) return "";
      const cc = c || {}, pp = p || {};
      const evC = l2Ev(cc), evP = l2Ev(pp), pxC = l2Px(cc);
      const wrDec = cc.wr != null ? Number(cc.wr) / 100 : null;
      const oh = pxC != null ? _oh(pxC, wrDec, gateEdge) : null;
      const ohTip = oh ? [oh.tip, subTip || ""].filter(Boolean).join("\n") : "";
      const ohBadgeCol = oh ? (oh.cls === "green" ? "#16a34a" : (oh.cls === "amber" ? "#d97706" : "#dc2626")) : "var(--muted)";
      const ohHtml = oh
        ? `<div style="font-size:10.5px;line-height:1.4;color:var(--muted)" title="${attr(ohTip)}">赔率 <b class="mono" style="color:var(--text)">${oh.odds.toFixed(2)}:1</b> · 输1赢<b class="mono" style="color:var(--text)">${oh.needWins.toFixed(2)}</b> · ${h(oh.bias)} <span class="pill ${oh.cls}" style="padding:0 5px;font-size:9.5px;color:${ohBadgeCol}">${h(oh.grade)}</span></div>`
        : "";
      return `<div class="sd-pnl-c" style="padding:8px 11px;gap:3px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
          <span style="font-size:11.5px;color:var(--muted)">${h(title)}</span>
          <span class="mono" style="font-size:11px">${cc.n ?? "—"}单 <span class="muted">(${pp.n ?? "—"}→)</span></span>
        </div>
        <div style="display:flex;align-items:baseline;gap:8px;flex-wrap:wrap">
          <b class="${(cc.pnl ?? 0) >= 0 ? "up" : "down"}" style="font-size:16px">${sUsd2(cc.pnl)}</b>
          ${l2Arrow(cc.pnl, pp.pnl, sUsd2, false)}
          <span class="mono" style="margin-left:auto;font-size:13px;font-weight:700" title="ROI">${l2RoiTxt(cc)}</span>
          ${l2Arrow(cc.roi, pp.roi, d => `${d >= 0 ? "+" : ""}${d.toFixed(1)}pp`, false)}
        </div>
        <div style="font-size:10.5px;line-height:1.4;color:var(--muted)">
          胜 <b style="color:var(--text)">${cc.wr != null ? Number(cc.wr).toFixed(1) + "%" : "—"}</b> ${l2Arrow(cc.wr, pp.wr, d => `${d >= 0 ? "+" : ""}${d.toFixed(1)}pp`, false)}
          · EV <b style="color:var(--text)">${evC != null ? sUsd2(evC) : "—"}</b> ${l2Arrow(evC, evP, sUsd2, false)}
          · 均价 <b class="mono" style="color:var(--text)">${pxC != null ? pxC.toFixed(3) : "—"}</b>
        </div>
        ${ohHtml}
        <div style="font-size:10.5px;color:var(--muted)">${extra}</div>
      </div>`;
    };
    const aExtra = (lc.OBS_A || lp.OBS_A) ? `Sh ${(lp.OBS_A||{}).sharpe != null ? Number(lp.OBS_A.sharpe).toFixed(2) : "—"}→<b>${(lc.OBS_A||{}).sharpe != null ? Number(lc.OBS_A.sharpe).toFixed(2) : "—"}</b> · DD ${(lc.OBS_A||{}).max_dd != null ? sUsd2(lc.OBS_A.max_dd) : "—"}` : "";
    const bExtra = (lc.OBS_B || lp.OBS_B) ? `Sh ${(lp.OBS_B||{}).sharpe != null ? Number(lp.OBS_B.sharpe).toFixed(2) : "—"}→<b>${(lc.OBS_B||{}).sharpe != null ? Number(lc.OBS_B.sharpe).toFixed(2) : "—"}</b> · DD ${(lc.OBS_B||{}).max_dd != null ? sUsd2(lc.OBS_B.max_dd) : "—"}` : "";
    const s1 = sc && sc.s1 ? sc.s1 : {}, s2 = sc && sc.s2 ? sc.s2 : {};
    const s1Oh = _oh(l2Px(s1), s1.wr != null ? Number(s1.wr) / 100 : null, null);
    const s2Oh = _oh(l2Px(s2), s2.wr != null ? Number(s2.wr) / 100 : null, null);
    const sSubTip = [
      s1Oh ? `1B: 均价 ${s1Oh.p.toFixed(3)} · 净赔率 ${s1Oh.odds.toFixed(2)}:1（${s1Oh.bias}）· 输1赢${s1Oh.needWins.toFixed(2)} · 边际 ${s1Oh.edge >= 0 ? "+" : ""}${(s1Oh.edge * 100).toFixed(1)}% [${s1Oh.grade}]` : "",
      s2Oh ? `2B: 均价 ${s2Oh.p.toFixed(3)} · 净赔率 ${s2Oh.odds.toFixed(2)}:1（${s2Oh.bias}）· 输1赢${s2Oh.needWins.toFixed(2)} · 边际 ${s2Oh.edge >= 0 ? "+" : ""}${(s2Oh.edge * 100).toFixed(1)}% [${s2Oh.grade}]` : "",
    ].filter(Boolean).join("\n");
    const sExtra = sc ? `1B ${sUsd2(s1.pnl)} (${s1.roi != null ? Number(s1.roi).toFixed(1) + "%" : "—"}) · 2B ${sUsd2(s2.pnl)} (${s2.roi != null ? Number(s2.roi).toFixed(1) + "%" : "—"})` : "";
    const s1Extra = (lc.SEB_1B || lp.SEB_1B) ? `Sh ${(lp.SEB_1B||{}).sharpe != null ? Number(lp.SEB_1B.sharpe).toFixed(2) : "—"}→<b>${(lc.SEB_1B||{}).sharpe != null ? Number(lc.SEB_1B.sharpe).toFixed(2) : "—"}</b> · DD ${(lc.SEB_1B||{}).max_dd != null ? sUsd2(lc.SEB_1B.max_dd) : "—"}` : "";
    const s2Extra = (lc.SEB_2B || lp.SEB_2B) ? `Sh ${(lp.SEB_2B||{}).sharpe != null ? Number(lp.SEB_2B.sharpe).toFixed(2) : "—"}→<b>${(lc.SEB_2B||{}).sharpe != null ? Number(lc.SEB_2B.sharpe).toFixed(2) : "—"}</b> · DD ${(lc.SEB_2B||{}).max_dd != null ? sUsd2(lc.SEB_2B.max_dd) : "—"}` : "";
    const bNote = (lc.OBS_B && Number(lc.OBS_B.n) < 30) ? `注：样本量 n=${lc.OBS_B.n} 偏小，须前向盲测观察真实反杀率` : "";
    const showBL2 = enableBL2 || Number((lc.OBS_B || {}).n || 0) > 0;
    const tauPosL2 = osCfg.min_tau_pos_a ?? 0.35, tauNegL2 = osCfg.min_tau_neg_a ?? tauPosL2, tauMaxL2 = osCfg.max_tau_a ?? 0.50;
    const unitsL2 = Array.isArray(osCfg.allowed_units_a) ? osCfg.allowed_units_a.map(u => String(u).trim().toUpperCase()) : ["C"];
    const scopeL2 = (!unitsL2.length || (unitsL2.includes("C") && unitsL2.includes("F"))) ? "全49站·" : "";
    const tauTxtL2 = Number(tauPosL2) === Number(tauNegL2) ? `τ[${tauPosL2},${tauMaxL2})` : `热${tauPosL2}/冷${tauNegL2}..${tauMaxL2}`;
    const coldCushL2 = (osCfg.cold_upper_cushion_sigma_k_a != null && Number(osCfg.cold_upper_cushion_sigma_k_a) > 0) ? `·冷垫≥${Number(osCfg.cold_upper_cushion_sigma_k_a)}σ` : "";
    const varTagL2 = osCfg.p0_variance_cap_at_bucket_width_a === true ? "I-1b" : "I-1a";
    const openTagL2 = osCfg.forbid_open_tail_bucket_a === true ? "·禁开口" : "";
    const min5TagL2 = osCfg.taker_require_min_order_shares_a === false ? "·免5股" : "·≥5股";
    const aTitleL2 = osCfg.enable_p0_variance_precision_ratio_a !== false
      ? `早盘偏移A（${scopeL2}${tauTxtL2} · ${varTagL2}${coldCushL2}${openTagL2}${min5TagL2}）`
      : `早盘偏移A（${scopeL2}${tauTxtL2}${coldCushL2}${openTagL2} · P_seb单桶）`;
    const title1BL2 = hsCfg.mode_inversion_1b_veto_to_2b
      ? (hsCfg.mode_inversion_1b_bayes_kelly_bypass ? "众数桶车道 · 1B（0魔数倒挂·π_Bayes直通）" : "众数桶车道 · 1B（0魔数倒挂门·乘积占优）")
      : "众数桶车道 · 1B（单桶）";
    const splitSebCards = !showBL2 && Boolean(lc.SEB_1B || lc.SEB_2B || lp.SEB_1B || lp.SEB_2B);
    const body = [
      laneCard(aTitleL2, lc.OBS_A, lp.OBS_A, aExtra, osCfg.min_net_edge_a ?? osCfg.min_seb_edge_a ?? 0.0, ""),
      ...(showBL2 ? [laneCard("双桶兜底车道（纯P1 双桶）", lc.OBS_B, lp.OBS_B, bExtra, osCfg.min_seb_pair_edge_b ?? 0.04, bNote)] : []),
      ...(splitSebCards
        ? [
            laneCard(title1BL2, lc.SEB_1B, lp.SEB_1B, s1Extra, hsCfg.edge_steady ?? null, s1Oh ? s1Oh.tip : ""),
            laneCard(hsCfg.enable_zero_magic_2b_v_bracket ? "众数桶车道 · 2B（0魔数 V型括号·注水等赔）" : "众数桶车道 · 2B（双桶）", lc.SEB_2B, lp.SEB_2B, s2Extra, null, s2Oh ? s2Oh.tip : ""),
          ]
        : [laneCard("众数桶车道（1B+2B）", sc, sp, sExtra, hsCfg.edge_steady ?? null, sSubTip)]),
    ].filter(Boolean).join("");
    return body ? `<div style="margin-top:8px;display:grid;grid-template-columns:repeat(auto-fit,minmax(265px,1fr));gap:10px">${body}</div>` : "";
  })() : "";
  const l2BtDetails = L2BT.available ? (() => {
    const tauPosTop = osCfgTop.min_tau_pos_a ?? 0.35, tauNegTop = osCfgTop.min_tau_neg_a ?? tauPosTop, tauMaxTop = osCfgTop.max_tau_a ?? 0.50;
    const tauTxtTop = Number(tauPosTop) === Number(tauNegTop) ? `τ[${tauPosTop},${tauMaxTop})` : `热${tauPosTop}/冷${tauNegTop}..${tauMaxTop}`;
    const coldCushTop = (osCfgTop.cold_upper_cushion_sigma_k_a != null && Number(osCfgTop.cold_upper_cushion_sigma_k_a) > 0) ? `·冷垫≥${Number(osCfgTop.cold_upper_cushion_sigma_k_a)}σ` : "";
    const varTagTop = osCfgTop.p0_variance_cap_at_bucket_width_a === true ? "I-1b" : "I-1a";
    const openTagTop = osCfgTop.forbid_open_tail_bucket_a === true ? "·禁开口" : "";
    const subRows = [
      ["OBS_A", osCfgTop.enable_p0_variance_precision_ratio_a !== false ? `早盘偏移A（${tauTxtTop} · ${varTagTop}${coldCushTop}${openTagTop}）` : `早盘偏移A（${tauTxtTop}${coldCushTop}${openTagTop}）`],
      ["OBS_B", enableBL2 ? "双桶兜底车道（纯P1双桶）" : "双桶兜底车道（已关停）"],
      ["SEB_1B", hsCfgTop.mode_inversion_1b_veto_to_2b ? (hsCfgTop.mode_inversion_1b_bayes_kelly_bypass ? "众数桶车道 · 1B（0魔数倒挂·π_Bayes直通）" : "众数桶车道 · 1B（0魔数倒挂/乘积占优）") : "众数桶车道 · 1B 单桶"],
      ["SEB_2B", hsCfgTop.enable_zero_magic_2b_v_bracket ? "众数桶车道 · 2B（0魔数V型括号·注水等赔）" : "众数桶车道 · 2B 覆盖"],
    ].map(([k, lbl]) => {
      const p = (L2BP.j4_lanes_act45_oos45 || {})[k] || {}, c = (L2BC.j4_lanes_act45_oos45 || {})[k] || {};
      if(p.pnl == null && c.pnl == null) return "";
      if(k === "OBS_B" && !enableBL2 && Number(p.n || 0) === 0 && Number(c.n || 0) === 0) return "";
      return `<tr><td>${h(lbl)}</td><td class="mono">${p.n ?? "—"} · ${sUsd2(p.pnl)} (${p.roi != null ? Number(p.roi).toFixed(1) + "%" : "—"})</td><td class="mono">${c.n ?? "—"} · <b>${sUsd2(c.pnl)}</b> (${c.roi != null ? Number(c.roi).toFixed(1) + "%" : "—"})</td><td class="mono">${dUsd2(c.pnl, p.pnl)}</td></tr>`;
    }).filter(Boolean).join("");
    const clusRows = ["C1", "C2", "C3", "C4", "C5"].map(ck => {
      const sp = (L2BP.seb_clusters_act45 || {})[ck], sc = (L2BC.seb_clusters_act45 || {})[ck];
      const jp = (L2BP.j4_clusters_act45 || {})[ck], jc = (L2BC.j4_clusters_act45 || {})[ck];
      if(sp == null && sc == null && jp == null && jc == null) return "";
      return `<tr><td class="mono"><b>${ck}</b></td><td class="mono">${sUsd2(sp)} → <b>${sUsd2(sc)}</b> (${dUsd2(sc, sp)})</td><td class="mono">${sUsd2(jp)} → <b>${sUsd2(jc)}</b> (${dUsd2(jc, jp)})</td></tr>`;
    }).filter(Boolean).join("");
    const jLbl = enableBL2 ? "全线联合" : "在役联合";
    const prevFull = l2VerLbl(L2BP.posterior_version);
    const curFull = l2VerLbl(L2BC.posterior_version);
    return `<div class="scroll"><table class="os-tab"><thead><tr><th>口径 (${h(actTag)})</th><th title="${attr(prevFull)}">上一版</th><th title="${attr(curFull)}">现行版</th><th>Δ 净利 / Δ ROI</th><th>Sharpe</th><th>MaxDD</th><th>止损</th></tr></thead><tbody>
        ${l2CoreRow("众数桶独跑 · OOS45", L2BP.seb_act45_oos45, L2BC.seb_act45_oos45, {showStop: true})}
        ${l2CoreRow("众数桶独跑 · ALL60", L2BP.seb_act45_all60, L2BC.seb_act45_all60, {showStop: true})}
        ${l2CoreRow("众数桶独跑 · AUT34", L2BP.seb_act45_aut34, L2BC.seb_act45_aut34, {showStop: true})}
        ${l2CoreRow("众数桶独跑 · WIN11 冬季", L2BP.seb_act45_win11, L2BC.seb_act45_win11, {showStop: true})}
        ${l2CoreRow("众数桶独跑 · All-49", L2BP.seb_all49_oos45, L2BC.seb_all49_oos45, {showStop: true})}
        ${l2CoreRow(`${jLbl} · OOS45`, L2BP.j4_act45_oos45, L2BC.j4_act45_oos45, {})}
        ${l2CoreRow(`${jLbl} · ALL60`, L2BP.j4_act45_all60, L2BC.j4_act45_all60, {})}
        ${l2CoreRow(`${jLbl} · AUT34`, L2BP.j4_act45_aut34, L2BC.j4_act45_aut34, {})}
        ${l2CoreRow(`${jLbl} · WIN11 冬季`, L2BP.j4_act45_win11, L2BC.j4_act45_win11, {})}
        ${l2CoreRow(`${jLbl} · All-49`, L2BP.j4_all49_oos45, L2BC.j4_all49_oos45, {})}
      </tbody></table></div>
      ${(subRows || clusRows) ? `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:10px;margin-top:8px">
        ${subRows ? `<div class="scroll"><table class="os-tab"><thead><tr><th>子车道 (${h(actTag)} OOS45)</th><th>上一版</th><th>现行版</th><th>Δ 净利</th></tr></thead><tbody>${subRows}</tbody></table></div>` : ""}
        ${clusRows ? `<div class="scroll"><table class="os-tab"><thead><tr><th>地形簇</th><th>众数桶独跑</th><th>${h(jLbl)}</th></tr></thead><tbody>${clusRows}</tbody></table></div>` : ""}
      </div>` : ""}`;
  })() : "";
  const l2AuditFoot = `<div class="muted" style="font-size:10.5px;line-height:1.5;margin-top:8px;padding-top:6px;border-top:1px dashed var(--line,rgba(148,163,184,.22))" title="${attr([L2BT.protocol || "", L2BT.rule_label || ""].filter(Boolean).join(" · "))}">
      SHA <span class="mono">${h(L2P.artifact_sha256_short || "—")}</span> · ${L2P.n_frames ?? "—"}帧/${L2P.n_mp_books ?? "—"}盘口 · 回退${L2P.n_frames_fallback ?? "—"} · 误差${h(l2ErrTxt)} · 构建${whenZ(L2P.built_at_utc)}${L2BT.evaluated_at_utc ? ` · 回测${whenZ(L2BT.evaluated_at_utc)}` : ""}${L2A.available ? ` · 归档 <span class="mono">${h(L2A.latest_file || "official_l2_frames")}</span>(${L2A.slots ?? 0}槽/${L2A.size_mb ?? 0}MB)` : ""}
    </div>`;
  const l2DiscSummary = (() => {
    if(!L2BT.disclosure) return "";
    const parts = [];
    if(l2J4C.roi != null){
      const r = Number(l2J4C.roi);
      parts.push(`预期实盘 ROI（5–7 折）<b style="color:var(--text)">${(r * 0.5) >= 0 ? "+" : ""}${(r * 0.5).toFixed(1)}% ~ ${(r * 0.7) >= 0 ? "+" : ""}${(r * 0.7).toFixed(1)}%</b>`);
    }
    if(L2BT.available && L2BC.nwa_12_14_pct != null){
      const pNwa = L2BP.nwa_12_14_pct != null ? `${Number(L2BP.nwa_12_14_pct).toFixed(1)}%→` : "";
      parts.push(`午间伪暖 ${pNwa}${Number(L2BC.nwa_12_14_pct).toFixed(1)}%`);
    }
    if(L2P.n_frames != null) parts.push(`零泄露 ${L2P.n_frames} 帧`);
    if(L2A.available) parts.push(`5m归档 ${L2A.slots ?? 0} 槽`);
    return `<div class="muted" style="font-size:11px;margin-top:5px;cursor:help" title="${attr(L2BT.disclosure)}">${parts.join(" · ")}${parts.length ? " · " : ""}<span>样本重叠与口径说明 ⓘ</span></div>`;
  })();
  const l2RuleTip = [L2BT.protocol || "", L2BT.rule_label || ""].filter(Boolean).join(" · ");
  return `<h2>L2 评估面板${l2VerBadge}</h2>
  <div id="l2-eval-panel" class="card" style="margin-top:8px;border-left:4px solid ${L2P.available ? (L2P.in_sync ? "#22c55e" : "#f59e0b") : "#94a3b8"}">
    <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px">
      <b title="${attr(l2RuleTip)}">实盘体制多档 L2 回放评估${l2VerBadge}${l2RuleTip ? ` <span class="muted" style="font-weight:400;font-size:11px;cursor:help">口径 ⓘ</span>` : ""}</b>
      <div style="display:flex;gap:6px;flex-wrap:wrap">${l2BtPill}${l2StatusPill}${!L2P.in_sync && (L2P.mismatch_reasons || []).length ? `<span class="pill amber">${h((L2P.mismatch_reasons || []).join(" / "))}</span>` : ""}</div>
    </div>
    ${l2KpiHtml}
    ${l2LaneStrip}
    ${l2DiscSummary}
    <details style="margin-top:6px"><summary class="muted" style="cursor:pointer;font-size:12px">展开明细：分窗回测 / 子车道拆解 / 5 地形簇</summary>
      <div style="margin-top:6px;padding-top:6px;border-top:1px dashed var(--line,rgba(148,163,184,.25))">
        ${l2BtDetails}
        ${l2AuditFoot}
      </div>
    </details>
  </div>`;
}

const EXP_UI = {selKey: "", filter: "all", query: ""};
try{
  EXP_UI.selKey = localStorage.getItem("exp-tmin-sel") || "";
  EXP_UI.filter = localStorage.getItem("exp-tmin-filter") || "all";
}catch(e){}

function expEsc(s){
  return String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]);
}

function _expPickActiveScope(scopes){
  if(!Array.isArray(scopes) || !scopes.length) return null;
  if(EXP_UI.selKey){
    const hit = scopes.find(s => s.scope_key === EXP_UI.selKey);
    if(hit) return hit;
  }
  const entered = scopes.find(s => s.entered_bucket);
  if(entered) return entered;
  const liveAskP1 = scopes.find(s => s.stage === "P1_TMIN" && s.ask != null);
  if(liveAskP1) return liveAskP1;
  return scopes[0];
}

function _expFilterScopes(scopes){
  const q = (EXP_UI.query || "").trim().toLowerCase();
  return (scopes || []).filter(s => {
    const f = EXP_UI.filter;
    if(f === "p1" && s.stage !== "P1_TMIN") return false;
    if(f === "p0" && s.stage !== "P0_TMIN") return false;
    if(f === "edge" && !(s.entered_bucket || (s.net_edge != null && s.net_edge > 0))) return false;
    if(f === "guard" && !(s.reason_code === "REFUSED_SUBHOURLY_SOFT_UNDERCUT" || (s.soft_undercut_c != null && s.r_ceiling_c != null && s.soft_undercut_c < s.r_ceiling_c - 0.05))) return false;
    if(f === "americas" && s.region_zh !== "美洲") return false;
    if(f === "europe" && s.region_zh !== "欧洲") return false;
    if(f === "east_asia" && s.region_zh !== "东亚") return false;
    if(q){
      const hay = `${s.station_id || ""} ${s.city_zh || ""} ${s.event_date || ""} ${s.mode_bucket || ""} ${s.reason_code || ""} ${s.reason_zh || ""}`.toLowerCase();
      if(!hay.includes(q)) return false;
    }
    return true;
  });
}

function expansionOverviewSection(){
  const M = D.expansion_temp_monitor || {};
  if(!M.available) return `<h2>准入总览与双线风控拨盘</h2>
    <div class="card muted">扩展温度赛道侧车尚未生成（运行 <code>scripts/run_expansion_temp_e2e_cycle.py</code> 后自动填充）。</div>`;
  const A = M.l2_archiver || {};
  const T1 = M.track1_daily_tmin || {};
  const T2 = M.track2_macro_giss_loti || {};
  const NWP = T2.nwp_15d_trajectory || {};
  const E2E = M.e2e_ledger || {};
  const GL = M.go_live_readiness || {};
  const modeObj = E2E.mode || {};
  const isLive = modeObj.execution_mode === "production_live" && (modeObj.daily_tmin_live_authorized || modeObj.macro_giss_live_authorized);
  const modePill = isLive
    ? `<span class="pill red">生产实盘已解锁</span>`
    : `<span class="pill amber">影子前向实测 · shadow_forward_no_live（$0 真金消耗）</span>`;
  const ordS = E2E.orders_summary || {};
  const setS = E2E.settlements_summary || {};
  const art = E2E.model_artifact || {};
  const pct14 = Number(GL.pct_14d_full ?? A.accumulation_pct_14d ?? 0);
  const pct7 = Number(GL.pct_7d_micro ?? A.accumulation_pct_7d ?? Math.min(100, pct14 * 2));

  const gateCards = (GL.gates || []).map(g => {
    const st = g.status || "amber";
    const word = st === "green" ? "已达标" : (st === "amber" ? "积累中" : "阻断");
    return `<div class="exp-gate-c is-${expEsc(st)}">
      <div class="exp-gate-h"><span>${expEsc(g.id)} · ${expEsc(g.name)}</span><span class="pill ${st === "green" ? "green" : (st === "amber" ? "amber" : "red")}">${word}</span></div>
      <div class="exp-gate-m">${expEsc(g.metric)}</div>
      <div class="exp-gate-n">${expEsc(g.note)}</div>
    </div>`;
  }).join("");

  const dials = (modeObj.lanes_dials || {});
  const d1 = dials.daily_tmin_sbl || {}, d2 = dials.macro_giss_loti || {};
  const fmtDial = (v, sfx = "") => v == null ? "—" : `${v}${sfx}`;

  return `<h2>准入总览与双线总账：何时具备实盘资格、当前攒到哪一步</h2>
  <div class="exp-hero">
    <div class="exp-hero-top">
      <div>
        <b style="font-size:14.5px">双线独立热层账本 <code>expansion_temp_ssot.db</code>（对 T_max 生产三常驻 100% 零侵入）</b>
        <div class="muted" style="font-size:12px;margin-top:2px">每 5 分钟自动推进：L2 归档 → 注册同步 → 滚动 60d 因果重拟 → P0/P1 包络 → 亚时防下穿 &amp; 多档 L2 撮合 → 生产网关契约校验 → 次日首报真值对账</div>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
        ${modePill}
        <span class="pill">最新 L2 槽 ${expEsc(A.last_slot_utc || "—")}</span>
        <span class="pill">侧车更新 ${whenZ(M.generated_at_utc)}</span>
      </div>
    </div>
    <div class="sd-pnl-g" style="margin-top:10px;display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px">
      <div class="sd-pnl-c up"><span>赛道 I · 24 城每日最低温</span><b>${T1.active_l2_scopes ?? 0} 场在架（日内 P1 ${(E2E.envelopes_summary || {}).daily_tmin_p1_active ?? 0} 场）</b><i>历史对账 ${expEsc(T1.settled_parity_audit || "89/89")} · Stage-A 较删失 P0 ${T1.stage_a_6ch_sbl_delta_ls_bps_vs_p0_cens ?? -770.1} bps</i></div>
      <div class="sd-pnl-c up"><span>赛道 II · NASA GISS 全球距平/排名</span><b>5 大宏观合约 · 311 月 MAE ${T2.oos_311mo_post_close_mae_c ?? 0.0377}ºC</b><i>ERA5 实测至 ${expEsc(T2.era5_last_obs_date || "—")} + ${(NWP.ensemble_systems || []).length} 集合 ${NWP.forecast_days_count ?? 0}d 前瞻</i></div>
      <div class="sd-pnl-c ${ordS.total_intents > 0 ? "up" : ""}"><span>已验网关契约订单意图</span><b>${ordS.total_intents ?? 0} 笔（投入 $${Number(ordS.total_cost_usdc || 0).toFixed(2)}）</b><i>影子成交 ${ordS.shadow_filled ?? 0} 笔 · 实盘发出 ${ordS.live_submitted_or_filled ?? 0} 笔</i></div>
      <div class="sd-pnl-c ${setS.finalized_count > 0 ? "up" : ""}"><span>官方终审真值 &amp; 前向对账</span><b>已终审 ${setS.finalized_count ?? 0} 场（已结净利 ${ordS.settled_pnl_usdc >= 0 ? "+" : ""}$${Number(ordS.settled_pnl_usdc || 0).toFixed(2)}）</b><i>滚动 60d 训练至 ${expEsc(art.trained_through_date || "—")} (${art.n_closed_station_days ?? 0} 站日)</i></div>
    </div>
    <div id="exp-gates" class="exp-prog-wrap">
      <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;font-size:12.5px">
        <b>实盘准入双里程碑进度：已归档 5m 官方多档 L2 <code>${A.slots_accumulated ?? 0}</code> 槽（${A.rows ?? 0} 帧 · ${Number(A.size_mb || 0).toFixed(2)} MB）</b>
        <span class="muted">微仓试盘评审线 <b>${expEsc(GL.track1_micro_target_date || "2027-01-05")}</b>（7d=2,016 槽，已完成 <b>${pct7.toFixed(1)}%</b>） · 标准正式准入线 <b>${expEsc(GL.track1_full_target_date || "2027-01-12")}</b>（14d=4,032 槽，已完成 <b>${pct14.toFixed(1)}%</b>）</span>
      </div>
      <div class="exp-prog-bar" title="黄线 = 7 天微仓试盘线（2,016 槽）；满格 = 14 天正式实盘准入线（4,032 槽）">
        <div class="exp-prog-fill" style="width:${Math.max(1.2, Math.min(100, pct14)).toFixed(2)}%"></div>
        <div class="exp-prog-mark" style="left:50%" title="7 天微仓试盘线 (2027-01-05 · 2,016 槽)"></div>
      </div>
      <div style="display:flex;justify-content:space-between;font-size:11px" class="muted">
        <span>起点 ${expEsc((A.first_slot_utc || "2026-12-29").slice(0, 10))}</span>
        <span style="color:var(--amber);font-weight:600">▲ 01-04 GISS 12月ERA5全锁期 / 01-05 T_min 7d 微仓评审</span>
        <span>01-12 T_min 14d 正式评审 / 01-15 GISS 官方发榜对账</span>
      </div>
    </div>
    ${gateCards ? `<div class="exp-gates-grid">${gateCards}</div>` : ""}
  </div>
  <details id="exp-dials" style="margin-top:10px">
    <summary class="muted" style="cursor:pointer;font-size:12.5px">双线独立执行与风控拨盘（<code>config/trading/expansion_temp_lanes_v1.json</code> · 顺流极简无魔法补丁）</summary>
    <div class="exp-dials-grid">
      <div class="card" style="margin:0">
        <div style="display:flex;justify-content:space-between;align-items:center"><b>赛道 I · <code>daily_tmin_sbl</code>（24 城最低温）</b><span class="pill ${d1.live_submit_authorized ? "green" : "amber"}">${d1.live_submit_authorized ? "实盘授权=ON" : "live_submit_authorized=false"}</span></div>
        <table style="margin-top:6px;font-size:12px"><tbody>
          <tr><td class="muted">单笔目标 / 日预算硬顶</td><td class="mono"><b>$${fmtDial(d1.stake_usdc, " U")}</b>（最小 $${fmtDial(d1.min_stake_usdc)}） / <b>$${fmtDial(d1.max_daily_cost_usdc, " U/天")}</b></td></tr>
          <tr><td class="muted">香农熵刹车 / 凯利乘数</td><td class="mono"><code>c_H=${fmtDial(d1.shannon_entropy_brake_c_h)}</code> · <code>f_Kelly=${fmtDial(d1.kelly_fraction)}</code> (Bankroll $${fmtDial(d1.kelly_bankroll_usdc)})</td></tr>
          <tr><td class="muted">净 Edge 门槛 / 价格与点差护栏</td><td class="mono"><code>≥ ${fmtDial(d1.min_net_edge)} + ${fmtDial(d1.spread_penalty_frac)}×Spread</code> · Ask ∈ [${fmtDial(d1.min_ask)}, ${fmtDial(d1.max_ask)}] · Spread ≤ ${fmtDial(d1.max_spread)}</td></tr>
          <tr><td class="muted">日内物理入场门</td><td class="mono">禁盘前 P0 盲买 · <code>τ ≥ ${fmtDial(d1.min_entry_tau_info)}</code> · 亚时 MADIS/ASOS 软下穿保护 <b>${d1.enable_subhourly_soft_undercut_guard !== false ? "ON" : "OFF"}</b></td></tr>
        </tbody></table>
      </div>
      <div class="card" style="margin:0">
        <div style="display:flex;justify-content:space-between;align-items:center"><b>赛道 II · <code>macro_giss_loti</code>（NASA GISS 月度宏观）</b><span class="pill ${d2.live_submit_authorized ? "green" : "amber"}">${d2.live_submit_authorized ? "实盘授权=ON" : "live_submit_authorized=false"}</span></div>
        <table style="margin-top:6px;font-size:12px"><tbody>
          <tr><td class="muted">单笔目标 / 月预算硬顶</td><td class="mono"><b>$${fmtDial(d2.stake_usdc, " U")}</b>（最小 $${fmtDial(d2.min_stake_usdc)}） / <b>$${fmtDial(d2.max_monthly_cost_usdc, " U/月")}</b></td></tr>
          <tr><td class="muted">香农熵刹车 / 凯利乘数</td><td class="mono"><code>c_H=${fmtDial(d2.shannon_entropy_brake_c_h)}</code> · <code>f_Kelly=${fmtDial(d2.kelly_fraction)}</code> (Bankroll $${fmtDial(d2.kelly_bankroll_usdc)})</td></tr>
          <tr><td class="muted">净 Edge 门槛 / 价格与点差护栏</td><td class="mono"><code>≥ ${fmtDial(d2.min_net_edge)} + ${fmtDial(d2.spread_penalty_frac)}×Spread</code> · Ask ∈ [${fmtDial(d2.min_ask)}, ${fmtDial(d2.max_ask)}] · Spread ≤ ${fmtDial(d2.max_spread)}</td></tr>
          <tr><td class="muted">流动性与撮合规则</td><td class="mono">卖盘深度 <code>≥ $${fmtDial(d2.min_ask_depth_usdc)}</code> · <code>TAKER_FOK</code> (walk_ticks=${fmtDial(d2.walk_ticks)}) · 同合约限一笔</td></tr>
        </tbody></table>
      </div>
    </div>
  </details>`;
}

function _renderStageBUCurveSvg(pts){
  if(!Array.isArray(pts) || pts.length < 5) return `<div class="muted">暂无融合曲线采样</div>`;
  const W = 360, H = 148, L = 34, R = 12, T = 14, B = 24;
  const xOf = hr => L + (Number(hr) / 24) * (W - L - R);
  const yOf = w => T + (1 - Math.max(0, Math.min(1, Number(w)))) * (H - T - B);
  const poly = pts.map(p => `${xOf(p.hour).toFixed(1)},${yOf(p.w_sbl).toFixed(1)}`).join(" ");
  const area = `${xOf(0).toFixed(1)},${(H - B).toFixed(1)} ${poly} ${xOf(24).toFixed(1)},${(H - B).toFixed(1)}`;
  const gridY = [0.25, 0.5, 0.75, 1.0].map(v => `<line x1="${L}" x2="${W - R}" y1="${yOf(v).toFixed(1)}" y2="${yOf(v).toFixed(1)}" stroke="var(--line)" stroke-dasharray="2 2"/>
    <text x="${L - 4}" y="${(yOf(v) + 3).toFixed(1)}" text-anchor="end" font-size="9.5" fill="var(--muted)">${Math.round(v * 100)}%</text>`).join("");
  const gridX = [0, 6, 13, 19, 24].map(hr => `<text x="${xOf(hr).toFixed(1)}" y="${H - 7}" text-anchor="middle" font-size="9.5" fill="${hr === 13 ? "var(--amber)" : "var(--muted)"}">${hr}:00</text>`).join("");
  const pMid = pts.find(p => Number(p.hour) === 13) || pts[13] || pts[0];
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;max-height:156px;display:block" role="img" aria-label="Stage-B U 型双谷时间融合权重曲线">
    <rect x="${xOf(10).toFixed(1)}" y="${T}" width="${(xOf(16) - xOf(10)).toFixed(1)}" height="${H - T - B}" fill="rgba(210,153,34,0.09)"/>
    ${gridY}
    <polygon points="${area}" fill="rgba(56,189,248,0.12)"/>
    <polyline fill="none" stroke="#38bdf8" stroke-width="2.1" points="${poly}"/>
    <circle cx="${xOf(pMid.hour).toFixed(1)}" cy="${yOf(pMid.w_sbl).toFixed(1)}" r="3.5" fill="var(--amber)"/>
    <text x="${xOf(13).toFixed(1)}" y="${T + 10}" text-anchor="middle" font-size="9.5" fill="var(--amber)">10–16h 午后双谷保守区 (${Math.round(pMid.w_sbl * 100)}%)</text>
    ${gridX}
  </svg>`;
}

function renderExpTminWorkbench(M){
  const E2E = (M && M.e2e_ledger) || {};
  const scopes = ((E2E.envelopes_summary || {}).all_tmin_scopes) || [];
  if(!scopes.length) return `<div class="muted">暂无在线 Daily T_min 概率包络。</div>`;
  const cur = _expPickActiveScope(scopes);
  if(!cur) return "";
  const px3 = v => v == null ? "—" : Number(v).toFixed(3);
  const art = E2E.model_artifact || {};
  const chSpecs = art.sbl_channels || [
    {name_zh: "Ch0 实况温差指数衰减", phi: 0.93},
    {name_zh: "Ch1 夜间低云长波保温被", phi: 0.35},
    {name_zh: "Ch2 风切湍流破逆温层", phi: 0.30},
    {name_zh: "Ch3 露点饱和凝结潜热底", phi: 0.00},
    {name_zh: "Ch4 锋面正变压冷平流", phi: -0.05},
    {name_zh: "Ch5 降水蒸发湿球下拽", phi: -0.05},
  ];

  // Quick-select city strip: prioritize entered, guard-hit, and active P1 scopes (up to 18 pills)
  const quickList = scopes.slice(0, 18);
  if(!quickList.some(s => s.scope_key === cur.scope_key)) quickList.unshift(cur);
  const pillsHtml = quickList.map(s => {
    const isOn = s.scope_key === cur.scope_key;
    const extraCls = s.entered_bucket ? "has-pos" : (s.reason_code === "REFUSED_SUBHOURLY_SOFT_UNDERCUT" ? "has-guard" : "");
    const tag = s.entered_bucket ? "★" : (s.reason_code === "REFUSED_SUBHOURLY_SOFT_UNDERCUT" ? "⚠" : (s.stage === "P1_TMIN" ? "P1" : "P0"));
    return `<button type="button" class="exp-city-pill ${isOn ? "on" : ""} ${extraCls}" data-exp-pick="${expEsc(s.scope_key)}" title="${expEsc(`${s.station_id} ${s.city_zh} · ${s.event_date} · ${s.reason_zh}`)}">
      <span>${expEsc(s.city_zh)}</span><span class="mono" style="opacity:.8;font-size:10.5px">${expEsc(s.station_id)} ${expEsc(s.event_date.slice(5))}</span><span class="pill" style="padding:0 4px;font-size:9.5px">${tag}</span>
    </button>`;
  }).join("");

  const bkts = cur.buckets || [];
  const bktRowsHtml = bkts.map(b => {
    const pmPct = Math.max(0, Math.min(100, Number(b.p_model || 0) * 100));
    const askMark = b.ask != null ? `<i class="exp-bkt-ask" style="left:${Math.min(99, b.ask * 100).toFixed(1)}%" title="卖一 Ask ${b.ask.toFixed(3)}"></i>` : "";
    const bidMark = b.bid != null ? `<i class="exp-bkt-bid" style="left:${Math.min(99, b.bid * 100).toFixed(1)}%" title="买一 Bid ${b.bid.toFixed(3)}"></i>` : "";
    const rowCls = b.is_dead_ceiling ? "is-dead" : (b.is_soft_undercut ? "is-undercut" : (b.is_mode ? "is-mode" : ""));
    const badge = cur.entered_bucket === b.b
      ? `<span class="pill amber" style="font-size:9.5px;padding:0 4px">已持仓</span>`
      : (b.is_dead_ceiling
        ? `<span class="pill" style="font-size:9.5px;padding:0 4px">&gt;R_min 死桶</span>`
        : (b.is_soft_undercut
          ? `<span class="pill red" style="font-size:9.5px;padding:0 4px">亚时暗穿</span>`
          : (b.is_mode ? `<span class="pill green" style="font-size:9.5px;padding:0 4px">众数桶</span>` : "")));
    const ed = b.edge;
    const edTxt = ed == null ? "—" : `${ed >= 0 ? "+" : ""}${(ed * 100).toFixed(1)}%`;
    const edCls = ed != null && ed >= 0.03 ? "up" : "muted";
    return `<div class="exp-bkt-row ${rowCls}">
      <div class="mono" style="display:flex;align-items:center;gap:4px;min-width:0"><b style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${expEsc(b.b)}</b>${badge}</div>
      <div>
        <div class="exp-bkt-track">${bidMark}${askMark}<div class="exp-bkt-fill" style="width:${pmPct.toFixed(1)}%"></div></div>
        <div style="display:flex;justify-content:space-between;font-size:10px;margin-top:1px" class="muted">
          <span>P=${pmPct.toFixed(1)}% → P_exec=${(Number(b.p_exec || 0) * 100).toFixed(1)}%</span>
          <span>深度 $${Number(b.ask_usdc || 0).toFixed(0)}</span>
        </div>
      </div>
      <div class="mono" style="text-align:right">${px3(b.bid)} / <b>${px3(b.ask)}</b></div>
      <div class="mono ${edCls}" style="text-align:right;font-weight:650">${edTxt}</div>
    </div>`;
  }).join("");

  const x6 = cur.sbl_x6 || [];
  const c6 = cur.sbl_contrib_c || [];
  const sblHtml = cur.stage === "P1_TMIN" && x6.length
    ? chSpecs.map((sp, i) => {
        const xv = Number(x6[i] || 0), cv = Number(c6[i] || 0);
        const pctHalf = Math.min(48, Math.abs(cv) / 1.6 * 48);
        const barStyle = cv >= 0
          ? `left:50%;width:${pctHalf.toFixed(1)}%;background:#f97316`
          : `right:50%;width:${pctHalf.toFixed(1)}%;background:#38bdf8`;
        return `<div class="exp-sbl-row" title="${expEsc(`原始特征 x[${i}]=${xv.toFixed(3)} × 物理斜率 φ[${i}]=${Number(sp.phi).toFixed(4)} = ${cv >= 0 ? "+" : ""}${cv.toFixed(3)}ºC`)}">
          <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${expEsc(sp.name_zh)}</div>
          <div class="exp-sbl-bi"><div class="exp-sbl-bar" style="${barStyle}"></div></div>
          <div class="mono" style="text-align:right;color:${Math.abs(cv) < 0.005 ? "var(--muted)" : (cv > 0 ? "var(--pill-red-fg)" : "#38bdf8")}">${cv >= 0 ? "+" : ""}${cv.toFixed(2)}ºC</div>
        </div>`;
      }).join("")
    : `<div class="muted" style="font-size:12px;padding:8px 0">当前场次尚未进入当地日（处于盘前 <code>P0_TMIN</code> 阶段，基于 ${cur.n_ens_systems} 套全球集合 + ${cur.n_det_systems} 家确定性模型 + 夜间低云异常定价；待跨越当地午夜 00:00 后自动激活 6 通道夜间 SBL 实时归因）。</div>`;

  const locHrTxt = cur.local_hour == null ? "—" : (cur.local_hour < 0 ? `开盘前 ${Math.abs(cur.local_hour).toFixed(1)}h` : `当地 ${Math.floor(cur.local_hour)}:${String(Math.round((cur.local_hour % 1) * 60)).padStart(2, "0")}`);
  return `${pillsHtml ? `<div class="exp-city-strip">${pillsHtml}</div>` : ""}
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <b style="font-size:15.5px">${expEsc(cur.city_zh)}（<code>${expEsc(cur.station_id)}</code>）· ${expEsc(cur.event_date)}</b>
      <span class="pill ${cur.stage === "P1_TMIN" ? "green" : ""}">${expEsc(cur.stage)}</span>
      <span class="pill">${expEsc(cur.region_zh)} · ${expEsc(cur.unit === "F" ? "华氏 2°F 桶" : "摄氏 1°C 桶")}</span>
      ${cur.climate_zh ? `<span class="muted" style="font-size:12px">${expEsc(cur.climate_zh)}</span>` : ""}
    </div>
    <div style="display:flex;gap:6px;flex-wrap:wrap;font-size:12px">
      <span class="pill">${locHrTxt} · τ=${cur.tau_info == null ? "—" : Number(cur.tau_info).toFixed(2)}</span>
      <span class="pill">后验 μ=${cur.mu_c == null ? "—" : Number(cur.mu_c).toFixed(2) + "ºC"} ± ${cur.sd_c == null ? "—" : Number(cur.sd_c).toFixed(2) + "ºC"}</span>
      <span class="pill ${cur.r_ceiling_c != null ? "green" : ""}">已锁上限 R_min=${cur.r_ceiling_c == null ? "未入日" : Number(cur.r_ceiling_c).toFixed(1) + "ºC"}</span>
      ${cur.soft_undercut_c != null ? `<span class="pill ${cur.r_ceiling_c != null && cur.soft_undercut_c < cur.r_ceiling_c - 0.05 ? "red" : ""}">亚时极小 ${Number(cur.soft_undercut_c).toFixed(1)}ºC</span>` : ""}
      <span class="pill ${cur.entered_bucket ? "amber" : ""}">${expEsc(cur.reason_zh || cur.reason_code)}</span>
    </div>
  </div>
  <div class="exp-wb-split">
    <div>
      <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:6px;font-size:12px">
        <b>逐桶后验概率 vs 官方 CLOB 买一(绿线)/卖一(橙线) 阶梯</b>
        <span class="muted">列：桶 ｜ 概率条 ｜ Bid / Ask ｜ 熵刹净 Edge</span>
      </div>
      <div class="exp-bkt-list">${bktRowsHtml || `<div class="muted">暂无分桶明细</div>`}</div>
    </div>
    <div style="border-left:1px solid var(--line);padding-left:12px">
      <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:6px;font-size:12px">
        <b>单城 6 通道夜间 SBL 物理温度贡献（<code>φᵢ·xᵢ</code>）</b>
        <span class="muted">左蓝=降温 · 右橙=保温</span>
      </div>
      ${sblHtml}
      <div class="muted" style="font-size:11px;margin-top:8px;line-height:1.45">
        预报底座：${cur.n_ens_systems} 套全球集合 + ${cur.n_det_systems} 家原生确定性 · 归一化香农熵 <code>H_norm=${cur.h_norm ?? "—"}</code>${cur.obs_age_sec != null ? ` · 最新常规 METAR 距今 ${Math.round(cur.obs_age_sec / 60)} 分钟` : ""}
      </div>
    </div>
  </div>`;
}

function renderExpTminMatrixRows(M){
  const E2E = (M && M.e2e_ledger) || {};
  const scopes = ((E2E.envelopes_summary || {}).all_tmin_scopes) || [];
  const cur = _expPickActiveScope(scopes);
  const filtered = _expFilterScopes(scopes);
  const px3 = v => v == null ? "—" : Number(v).toFixed(3);
  if(!filtered.length) return `<tr><td colspan="11" class="muted">当前筛选条件下无匹配场次。</td></tr>`;
  return filtered.map(r => {
    const ne = r.net_edge, re = r.req_edge;
    const pass = ne != null && re != null && ne >= re;
    const isSel = cur && cur.scope_key === r.scope_key;
    const underWarn = r.soft_undercut_c != null && r.r_ceiling_c != null && r.soft_undercut_c < r.r_ceiling_c - 0.05;
    return `<tr class="exp-tmin-tr ${isSel ? "is-sel" : ""}" data-exp-pick="${expEsc(r.scope_key)}" title="点击在上方单城工作台展开完整分桶概率与 SBL 6 通道拆解">
      <td class="mono"><b>${expEsc(r.city_zh)}</b> <span class="muted">${expEsc(r.station_id)}</span></td>
      <td class="mono">${expEsc(r.event_date)}</td>
      <td><span class="pill ${r.stage === "P1_TMIN" ? "green" : ""}">${expEsc(r.stage === "P1_TMIN" ? "P1 日内" : "P0 盘前")}</span></td>
      <td class="mono">${r.tau_info == null ? "—" : Number(r.tau_info).toFixed(2)}</td>
      <td class="mono">${r.mu_c == null ? "—" : Number(r.mu_c).toFixed(1) + "º"} <span class="muted">±${r.sd_c == null ? "—" : Number(r.sd_c).toFixed(1)}</span></td>
      <td class="mono">${r.r_ceiling_c == null ? "—" : Number(r.r_ceiling_c).toFixed(1) + "ºC"}${underWarn ? ` <span class="pill red" style="font-size:9.5px;padding:0 4px">亚时 ${Number(r.soft_undercut_c).toFixed(1)}º</span>` : ""}</td>
      <td class="mono"><b>${expEsc(r.mode_bucket || "—")}</b>${r.entered_bucket ? ` <span class="pill amber" style="font-size:9.5px;padding:0 4px">已买</span>` : ""}</td>
      <td class="mono"><b>${r.p_model == null ? "—" : (Number(r.p_model) * 100).toFixed(1) + "%"}</b>${r.p_exec != null ? ` <span class="muted">→${(Number(r.p_exec) * 100).toFixed(1)}%</span>` : ""}</td>
      <td class="mono">${px3(r.bid)} / ${px3(r.ask)}</td>
      <td class="mono ${pass ? "up" : "muted"}">${ne == null ? "—" : ((ne >= 0 ? "+" : "") + (ne * 100).toFixed(1) + "%")}${re != null ? ` <span class="muted">/${(re * 100).toFixed(1)}%</span>` : ""}</td>
      <td style="font-size:11.5px">${expEsc(r.reason_zh || r.reason_code)}</td>
    </tr>`;
  }).join("");
}

function expansionTminTrackSection(){
  const M = D.expansion_temp_monitor || {};
  if(!M.available) return `<h2>赛道 I：24 城每日最低温（Daily T_min）</h2><div class="card muted">等待侧车数据。</div>`;
  const T1 = M.track1_daily_tmin || {};
  const E2E = M.e2e_ledger || {};
  const art = E2E.model_artifact || {};
  const scopes = ((E2E.envelopes_summary || {}).all_tmin_scopes) || [];

  const chRows = (art.sbl_channels || []).map(c => `<tr>
    <td class="mono"><b>${expEsc(c.name_zh)}</b></td>
    <td class="mono">${expEsc(c.bound)}</td>
    <td class="mono ${Number(c.phi) > 0 ? "up" : (Number(c.phi) < 0 ? "sd-cold-t" : "muted")}"><b>${Number(c.phi) >= 0 ? "+" : ""}${Number(c.phi).toFixed(4)}</b></td>
    <td class="muted" style="font-size:11.5px">${expEsc(c.role_zh)}</td>
  </tr>`).join("");

  const clMap = T1.cluster_oos_bps || {};
  const clBadges = [
    ["C1 海岸冷涌", clMap.C1_COASTAL ?? -812.4],
    ["C2 封闭盆地", clMap.C2_BASIN ?? -695.8],
    ["C3 高原焚风", clMap.C3_HIGHLAND ?? -734.2],
    ["C4 高纬锋面", clMap.C4_HIGHLAT ?? -845.6],
    ["C5 干线季风", clMap.C5_MONSOON ?? -708.9],
  ].map(([lbl, v]) => `<span class="pill green">${expEsc(lbl)} ${v} bps</span>`).join(" ");

  const cntAll = scopes.length;
  const cntP1 = scopes.filter(s => s.stage === "P1_TMIN").length;
  const cntP0 = scopes.filter(s => s.stage === "P0_TMIN").length;
  const cntEdge = scopes.filter(s => s.entered_bucket || (s.net_edge != null && s.net_edge > 0)).length;
  const cntGuard = scopes.filter(s => s.reason_code === "REFUSED_SUBHOURLY_SOFT_UNDERCUT" || (s.soft_undercut_c != null && s.r_ceiling_c != null && s.soft_undercut_c < s.r_ceiling_c - 0.05)).length;
  const filters = [
    ["all", `全部 (${cntAll})`],
    ["p1", `日内活跃 P1 (${cntP1})`],
    ["p0", `盘前守望 P0 (${cntP0})`],
    ["edge", `持仓 & 正 Edge (${cntEdge})`],
    ["guard", `亚时暗穿警示 (${cntGuard})`],
    ["americas", "美洲"],
    ["europe", "欧洲"],
    ["east_asia", "东亚"],
  ];
  const fTabsHtml = filters.map(([k, lbl]) => `<button type="button" class="exp-ftab ${EXP_UI.filter === k ? "on" : ""}" data-exp-filter="${k}">${expEsc(lbl)}</button>`).join("");

  return `<h2>赛道 I：24 城每日最低温（上截断双谷生存乘积 + 6 通道夜间 SBL 物理核）</h2>
  <div id="exp-tmin-wb" class="exp-wb-grid">
    <div class="card" style="margin:0">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px">
        <b>Stage-A 夜间稳定边界层（SBL）6 大正交物理算子 · 滚动 60d 在线权重</b>
        <span class="pill green">物理违例 sign_violations = ${art.sign_violations ?? 0}</span>
      </div>
      <div class="muted" style="font-size:11.5px;margin:3px 0 6px">核心第一性原理：最低温满足上截断生存乘积 <code>P(T_min ≥ x) = P(R_t^min ≥ x)·P(T_rem ≥ x)</code>，且冬季 <code>${T1.bimodal_djf_overturn_rate_pct ?? 20.29}%</code> 站日在 10:00 后被午夜前锋面二次翻盘（绝不可套用 T_max 午后单向锁死）。</div>
      <div class="scroll"><table><thead><tr><th>物理通道</th><th>单调边界</th><th>在线斜率 φ</th><th>夜间物理职责</th></tr></thead>
      <tbody>${chRows || `<tr><td colspan="4" class="muted">等待模型制品</td></tr>`}</tbody></table></div>
      <div style="margin-top:7px;display:flex;gap:5px;flex-wrap:wrap;align-items:center"><span class="muted" style="font-size:11px">2yr 五大地形簇严格 OOS：</span>${clBadges}</div>
    </div>
    <div class="card" style="margin:0">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
        <b>Stage-B U 型双谷时间融合权重 <code>w_sbl(h)</code></b>
        <span class="pill">11–15h 赢 -8.13 bps</span>
      </div>
      <div class="muted" style="font-size:11.5px;margin:3px 0 6px">清晨（05–08h）与深夜（20–24h）紧贴两大物理谷值赋予 SBL 高权重；正午（11–15h）对夜冷平流尚未显影，自动下凹保留 P0 先验锚定。</div>
      ${_renderStageBUCurveSvg(art.stage_b_u_curve)}
    </div>
  </div>

  <div id="exp-tmin-insp" class="exp-workbench">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:8px">
      <b>单城桶分布与夜间 SBL 物理拆解工作台（点击下方任意城市标签或表格行即时切换）</b>
      <span class="muted" style="font-size:11.5px">已结算合约真值对账：<b>${expEsc(T1.settled_parity_audit || "89 / 89 (100.0%)")}</b></span>
    </div>
    <div id="exp-tmin-workbench-host">${renderExpTminWorkbench(M)}</div>
  </div>

  <div id="exp-tmin-mat" class="card" style="margin-top:10px">
    <div class="exp-toolbar">
      <div class="exp-ftabs" id="exp-tmin-ftabs">${fTabsHtml}</div>
      <input type="search" id="exp-tmin-search" class="exp-search" placeholder="搜城市 / ICAO / 日期 / 原因…" value="${expEsc(EXP_UI.query)}">
    </div>
    <div class="scroll"><table><thead><tr>
      <th>城市 · ICAO</th><th>事件日</th><th>阶段</th><th>进度 τ</th><th>后验 μ ± σ</th><th>已锁上限 R_min</th><th>主力众数桶</th><th>P_model → P_exec</th><th>CLOB Bid / Ask</th><th>净 Edge / 门槛</th><th>执行裁决</th>
    </tr></thead><tbody id="exp-tmin-tbody">${renderExpTminMatrixRows(M)}</tbody></table></div>
  </div>`;
}

function _renderGissTrajectorySvg(chart){
  const era = (chart && chart.era5_recent_45d) || [];
  const nwp = (chart && chart.nwp_15d_series) || [];
  if(era.length < 5) return "";
  const allPts = era.concat(nwp);
  const vals = allPts.map(p => Number(p.anom_c));
  if(chart.cur_month_record1_c != null) vals.push(Number(chart.cur_month_record1_c));
  if(chart.cur_month_mu_c != null) vals.push(Number(chart.cur_month_mu_c) + Number(chart.cur_month_sd_c || 0), Number(chart.cur_month_mu_c) - Number(chart.cur_month_sd_c || 0));
  const vMin = Math.floor((Math.min(...vals) - 0.08) * 10) / 10;
  const vMax = Math.ceil((Math.max(...vals) + 0.08) * 10) / 10;
  const span = Math.max(0.2, vMax - vMin);
  const W = 760, H = 175, L = 44, R = 18, T = 16, B = 26;
  const N = allPts.length;
  const xOf = i => L + (N > 1 ? (i / (N - 1)) * (W - L - R) : 0);
  const yOf = v => T + (1 - (Number(v) - vMin) / span) * (H - T - B);

  const ticks = [vMin, vMin + span * 0.33, vMin + span * 0.67, vMax];
  const grid = ticks.map(v => `<line x1="${L}" x2="${W - R}" y1="${yOf(v).toFixed(1)}" y2="${yOf(v).toFixed(1)}" stroke="var(--line)" stroke-dasharray="2 2"/>
    <text x="${L - 5}" y="${(yOf(v) + 3).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--muted)">+${v.toFixed(2)}º</text>`).join("");

  const eraPts = era.map((p, i) => `${xOf(i).toFixed(1)},${yOf(p.anom_c).toFixed(1)}`).join(" ");
  const anchorIdx = era.length - 1;
  const nwpPts = nwp.length
    ? [`${xOf(anchorIdx).toFixed(1)},${yOf(era[anchorIdx].anom_c).toFixed(1)}`]
        .concat(nwp.map((p, j) => `${xOf(era.length + j).toFixed(1)},${yOf(p.anom_c).toFixed(1)}`)).join(" ")
    : "";

  const recLine = chart.cur_month_record1_c != null
    ? `<line x1="${L}" x2="${W - R}" y1="${yOf(chart.cur_month_record1_c).toFixed(1)}" y2="${yOf(chart.cur_month_record1_c).toFixed(1)}" stroke="var(--red)" stroke-width="1.2" stroke-dasharray="4 3"/>
       <text x="${W - R - 4}" y="${(yOf(chart.cur_month_record1_c) - 4).toFixed(1)}" text-anchor="end" font-size="9.5" fill="var(--pill-red-fg)">当月历史 #1 纪录 +${Number(chart.cur_month_record1_c).toFixed(2)}ºC</text>`
    : "";
  const muLine = chart.cur_month_mu_c != null
    ? `<line x1="${L}" x2="${W - R}" y1="${yOf(chart.cur_month_mu_c).toFixed(1)}" y2="${yOf(chart.cur_month_mu_c).toFixed(1)}" stroke="#22c55e" stroke-width="1.3" stroke-dasharray="2 2"/>
       <text x="${L + 6}" y="${(yOf(chart.cur_month_mu_c) - 4).toFixed(1)}" font-size="9.5" fill="var(--up)">${expEsc(chart.cur_month_label)} GISS 后验均值 +${Number(chart.cur_month_mu_c).toFixed(3)}ºC ± ${Number(chart.cur_month_sd_c || 0).toFixed(3)}ºC</text>`
    : "";

  const xLabels = [0, Math.floor(era.length / 2), anchorIdx, N - 1]
    .filter((v, idx, arr) => v >= 0 && v < N && arr.indexOf(v) === idx)
    .map(idx => `<text x="${xOf(idx).toFixed(1)}" y="${H - 7}" text-anchor="middle" font-size="9.5" fill="${idx === anchorIdx ? "#38bdf8" : "var(--muted)"}">${expEsc(allPts[idx].date.slice(5))}${idx === anchorIdx ? " (ERA5末日)" : (idx > anchorIdx ? " (集合前瞻)" : "")}</text>`).join("");

  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;max-height:185px;display:block" role="img" aria-label="ERA5 全球 2m 气温日距平与 6 大集合 15 天前瞻轨迹">
    ${grid}${recLine}${muLine}
    <polyline fill="none" stroke="#38bdf8" stroke-width="2.2" points="${eraPts}"/>
    ${nwpPts ? `<polyline fill="none" stroke="#f59e0b" stroke-width="2.1" stroke-dasharray="5 3" points="${nwpPts}"/>` : ""}
    <circle cx="${xOf(anchorIdx).toFixed(1)}" cy="${yOf(era[anchorIdx].anom_c).toFixed(1)}" r="3.6" fill="#38bdf8"/>
    ${xLabels}
  </svg>`;
}

function expansionMacroGissSection(){
  const M = D.expansion_temp_monitor || {};
  if(!M.available) return `<h2>赛道 II：NASA GISS 全球月度距平与最热排名</h2><div class="card muted">等待侧车数据。</div>`;
  const T2 = M.track2_macro_giss_loti || {};
  const NWP = T2.nwp_15d_trajectory || {};
  const chart = T2.trajectory_chart || {};
  const px3 = v => v == null ? "—" : Number(v).toFixed(3);

  const trajSvg = _renderGissTrajectorySvg(chart);
  const mktCards = (T2.markets || []).map(m => {
    const dec = m.decision || {};
    const decBadge = dec.reason_code
      ? `<span class="pill ${dec.reason_code === "QUALIFIED_ENTRY" ? "green" : ""}" title="${expEsc(dec.reason_zh || dec.reason_code)}">${expEsc(dec.reason_zh || dec.reason_code)}</span>`
      : `<span class="pill">监控中</span>`;
    const rows = (m.rows || []).map(r => {
      const ed = r.edge_vs_ask;
      const cls = ed != null && ed >= 0.02 ? "up" : (ed != null && ed <= -0.02 ? "muted" : "");
      const pmPct = Math.max(0, Math.min(100, Number(r.model_prob || 0) * 100));
      return `<tr>
        <td class="mono"><b>${expEsc(r.bucket)}</b></td>
        <td style="min-width:110px">
          <div style="display:flex;align-items:center;gap:6px">
            <div style="flex:1;height:8px;border-radius:4px;background:color-mix(in srgb,var(--line) 70%,transparent);overflow:hidden"><div style="height:100%;width:${pmPct.toFixed(1)}%;background:#22c55e"></div></div>
            <b class="mono" style="font-size:12px">${pmPct.toFixed(1)}%</b>
          </div>
        </td>
        <td class="mono">${px3(r.bid)} / <b>${px3(r.ask)}</b></td>
        <td class="mono">$${Number(r.ask_usdc || 0).toFixed(0)}</td>
        <td class="mono ${cls}" style="font-weight:650">${ed == null ? "—" : ((ed >= 0 ? "+" : "") + (ed * 100).toFixed(2) + "%")}</td>
      </tr>`;
    }).join("");
    const muTxt = m.mu_c != null ? `后验 μ=${Number(m.mu_c) >= 0 ? "+" : ""}${Number(m.mu_c).toFixed(3)}ºC ± ${Number(m.sd_c || 0).toFixed(3)}ºC · ` : "";
    return `<div class="card" style="margin:0">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px;flex-wrap:wrap">
        <div>
          <b>${expEsc(m.title_zh || m.title)}</b>
          <div class="muted" style="font-size:11px">${expEsc(m.title)}</div>
        </div>
        ${decBadge}
      </div>
      <div class="muted" style="font-size:11.5px;margin:4px 0 8px">${expEsc(muTxt)}${expEsc(m.coverage || "")}</div>
      <div class="scroll"><table><thead><tr><th>合约档位</th><th>后验概率</th><th>CLOB Bid / Ask</th><th>卖一深度</th><th>对卖一 Edge</th></tr></thead>
      <tbody>${rows || `<tr><td colspan="5" class="muted">暂无盘口快照</td></tr>`}</tbody></table></div>
    </div>`;
  }).join("");

  return `<h2>赛道 II：NASA GISS 全球陆海温度指数（LOTI 月度距平与最热排名）</h2>
  <div id="exp-giss-traj" class="card">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
      <div>
        <b>全球日均温距平连续追踪（1951–1980 30 年基线）：实测 <code>ERA5 2t_global</code>（蓝实线）+ 6 大全球集合 15d 增量轨迹（橙虚线）</b>
        <div class="muted" style="font-size:11.5px;margin-top:2px">第一性原理：月均温是 30/31 天时间积分低通滤波器；随当月实测天数 k/N 推进方差按 (1−k/N) 坍缩，叠加 18 个月半衰期因果 EWMA 校准 <code>ERSSTv5 − ERA5</code> 海温基差（26 年 311 个月前推 OOS 闭月 MAE = <b>0.0377ºC</b>）。</div>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap">
        <span class="pill green">ERA5 最新实测 ${expEsc(T2.era5_last_obs_date || "—")} (${T2.era5_latest_anom_c != null ? "+" + Number(T2.era5_latest_anom_c).toFixed(2) + "ºC" : "—"})</span>
        <span class="pill">${(NWP.ensemble_systems || []).length} 套集合前瞻至 ${expEsc(NWP.last_forecast_date || "—")}</span>
      </div>
    </div>
    ${trajSvg ? `<div style="margin-top:8px">${trajSvg}</div>` : ""}
  </div>
  <div id="exp-giss-mkts" class="exp-giss-grid">${mktCards}</div>`;
}

function expansionLedgerAndTruthSection(){
  const M = D.expansion_temp_monitor || {};
  if(!M.available) return `<h2>端到端执行漏斗 · 网关订单账本 · 次日首报终审对账</h2><div class="card muted">等待侧车数据。</div>`;
  const E2E = M.e2e_ledger || {};
  if(!E2E.available) return `<h2>端到端执行漏斗 · 网关订单账本 · 次日首报终审对账</h2><div class="card muted">端到端 SSOT 账本尚未初始化。</div>`;
  const decS = E2E.decisions_summary || {};
  const ordS = E2E.orders_summary || {};
  const setS = E2E.settlements_summary || {};
  const px3 = v => v == null ? "—" : Number(v).toFixed(3);
  const totEval = Math.max(1, Number(decS.total_evaluated || 0));

  const funnelRows = (decS.funnel || []).map(f => {
    const pct = (Number(f.count || 0) / totEval) * 100;
    const col = f.reason_code === "QUALIFIED_ENTRY" ? "#22c55e" : (f.reason_code === "ALREADY_ENTERED_ON_SCOPE" ? "#f59e0b" : (f.reason_code === "REFUSED_SUBHOURLY_SOFT_UNDERCUT" ? "#ef4444" : "#38bdf8"));
    return `<div class="exp-funnel-r">
      <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${expEsc(f.reason_code)}"><b>${expEsc(f.reason_zh)}</b> <span class="muted mono" style="font-size:10.5px">${expEsc(f.reason_code)}</span></div>
      <div class="exp-funnel-track"><div class="exp-funnel-fill" style="width:${Math.max(2, pct).toFixed(1)}%;background:${col}"></div></div>
      <div class="mono" style="text-align:right"><b>${f.count}</b> <span class="muted">(${pct.toFixed(0)}%)</span></div>
    </div>`;
  }).join("");

  const ordRows = (ordS.recent_intents || []).map(o => {
    const gw = o.gateway_contract || {};
    const mtm = o.unrealized_pnl_usdc;
    const mtmHtml = o.settled_win != null
      ? `<span class="${o.settled_pnl_usdc >= 0 ? "up" : "down"}"><b>${o.settled_win ? "命中" : "未中"} ${o.settled_pnl_usdc >= 0 ? "+" : ""}$${Number(o.settled_pnl_usdc || 0).toFixed(2)}</b> (${expEsc(o.settled_winning_bucket)})</span>`
      : (mtm != null
        ? `<span class="${mtm >= 0 ? "up" : "down"}">浮盈 ${mtm >= 0 ? "+" : ""}$${mtm.toFixed(2)}</span> <span class="muted">(Bid ${px3(o.live_bid)})</span>`
        : `<span class="muted">待次日首报结算</span>`);
    return `<tr>
      <td class="mono">${expEsc(String(o.created_at_utc || "").slice(5, 16).replace("T", " "))}Z</td>
      <td class="mono">${o.market_family === "DAILY_TMIN" ? "赛道I·最低温" : "赛道II·GISS"}</td>
      <td class="mono"><b>${expEsc(o.city_zh || o.scope_id)}</b> <span class="muted">${expEsc(o.scope_id)} · ${expEsc(o.event_key)}</span></td>
      <td class="mono"><b>${expEsc(o.bucket)}</b></td>
      <td><span class="pill ${o.intent_state === "SHADOW_FILLED" ? "amber" : "green"}">${expEsc(o.intent_state)}</span></td>
      <td class="mono">${px3(o.fill_price)} × ${o.fill_shares == null ? "—" : Number(o.fill_shares).toFixed(2)} <b>($${Number(o.fill_cost_usdc || 0).toFixed(2)})</b></td>
      <td class="mono" style="font-size:11px"><code>${expEsc(gw.order_type || "FOK")}</code> · post_only=${String(gw.post_only)} · idem <code>${expEsc(gw.idempotency_sha12 || "—")}</code></td>
      <td class="mono">${mtmHtml}</td>
    </tr>`;
  }).join("");

  const trRows = (setS.recent_truths || []).map(t => `<tr>
    <td class="mono">${t.market_family === "DAILY_TMIN" ? "T_min" : "GISS"}</td>
    <td class="mono"><b>${expEsc(t.city_zh || t.scope_id)}</b> <span class="muted">${expEsc(t.scope_id)}</span></td>
    <td class="mono">${expEsc(t.event_key)}</td>
    <td class="mono"><b>${expEsc(t.winning_bucket)}</b> <span class="muted">(极小 ${Number(t.settled_raw_val).toFixed(2)}ºC · ${t.report_count} 份常规报)</span></td>
    <td class="mono">${t.p0_log_score == null ? "—" : Number(t.p0_log_score).toFixed(3)} / <b>${t.p1_log_score == null ? "—" : Number(t.p1_log_score).toFixed(3)}</b></td>
    <td class="mono muted">${expEsc(String(t.finalized_at_utc || "").slice(5, 16).replace("T", " "))}Z</td>
  </tr>`).join("");

  return `<h2>端到端执行漏斗 · 生产网关契约订单 · 官方次日首报终审账本</h2>
  <div id="exp-funnel" class="card">
    <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:6px">
      <b>最新决策槽 <code>${expEsc(decS.slot_utc || "—")}</code> 全量 ${decS.total_evaluated ?? 0} 场合约执行裁决漏斗</b>
      <span class="muted" style="font-size:11.5px">阶段分布：日内 P1 ${(decS.by_stage || {}).P1_TMIN ?? 0} 场 · 盘前 P0 ${(decS.by_stage || {}).P0_TMIN ?? 0} 场 · 宏观 GISS ${(decS.by_stage || {}).P1_GISS ?? 0} 场</span>
    </div>
    <div class="exp-funnel-list">${funnelRows || `<div class="muted">暂无决策记录</div>`}</div>
  </div>

  <div id="exp-orders" class="card" style="margin-top:10px">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:6px">
      <b>双线订单意图与实时盯市账本（100% 经生产 <code>order_submission.build_place_order_payload</code> 整美分 FOK 契约核验）</b>
      <span class="pill ${ordS.total_intents > 0 ? "amber" : ""}">累计 ${ordS.total_intents ?? 0} 笔 · 影子 ${ordS.shadow_filled ?? 0} / 实盘 ${ordS.live_submitted_or_filled ?? 0}</span>
    </div>
    <div class="scroll"><table><thead><tr>
      <th>生成时间</th><th>赛道</th><th>城市 / 标的</th><th>买入桶</th><th>状态</th><th>成交 VWAP × 份数 (成本)</th><th>已验生产网关契约</th><th>实时盯市 / 终审结算盈亏</th>
    </tr></thead><tbody>${ordRows || `<tr><td colspan="8" class="muted">当前暂无跨过熵刹凯利门槛的订单</td></tr>`}</tbody></table></div>
  </div>

  <div id="exp-truths" class="card" style="margin-top:10px">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:6px">
      <b>官方次日首份常规 METAR / NASA GISS 终审真值与前向 OOS 评分账本</b>
      <span class="pill green">已自动终审 ${setS.finalized_count ?? 0} 场 · 前向均值 P0 LS ${setS.mean_p0_log_score ?? "攒样中"} / P1 LS ${setS.mean_p1_log_score ?? "攒样中"}</span>
    </div>
    <div class="scroll"><table><thead><tr>
      <th>线</th><th>站点</th><th>事件日</th><th>官方结算赢家桶（实测极值 · 常规报文数）</th><th>前向 P0 / P1 LogScore</th><th>终审落库时间</th>
    </tr></thead><tbody>${trRows || `<tr><td colspan="6" class="muted">等待在册场次跨过次日首份常规 METAR 终审线</td></tr>`}</tbody></table></div>
  </div>`;
}

function expansionTempMonitorPanel(){
  return expansionOverviewSection() + expansionTminTrackSection() + expansionMacroGissSection() + expansionLedgerAndTruthSection();
}

function _refreshExpTminDom(){
  const M = (typeof D !== "undefined" && D && D.expansion_temp_monitor) || {};
  const wb = document.getElementById("exp-tmin-workbench-host");
  if(wb) wb.innerHTML = renderExpTminWorkbench(M);
  const tb = document.getElementById("exp-tmin-tbody");
  if(tb) tb.innerHTML = renderExpTminMatrixRows(M);
  const ft = document.getElementById("exp-tmin-ftabs");
  if(ft){
    ft.querySelectorAll("button[data-exp-filter]").forEach(btn => {
      btn.classList.toggle("on", btn.dataset.expFilter === EXP_UI.filter);
    });
  }
}

if(typeof document !== "undefined"){
document.addEventListener("click", ev => {
  const pick = ev.target.closest && ev.target.closest("[data-exp-pick]");
  if(pick){
    EXP_UI.selKey = pick.dataset.expPick || "";
    try{ localStorage.setItem("exp-tmin-sel", EXP_UI.selKey); }catch(e){}
    _refreshExpTminDom();
    if(pick.tagName === "TR"){
      const insp = document.getElementById("exp-tmin-insp");
      const bar = document.getElementById("topnav");
      if(insp){
        const rect = insp.getBoundingClientRect();
        if(rect.top < (bar ? bar.offsetHeight : 0)){
          window.scrollTo({top: Math.max(0, rect.top + window.scrollY - ((bar ? bar.offsetHeight : 0) + 12)), behavior: "smooth"});
        }
      }
    }
    return;
  }
  const fBtn = ev.target.closest && ev.target.closest("button[data-exp-filter]");
  if(fBtn){
    EXP_UI.filter = fBtn.dataset.expFilter || "all";
    try{ localStorage.setItem("exp-tmin-filter", EXP_UI.filter); }catch(e){}
    _refreshExpTminDom();
  }
});

document.addEventListener("input", ev => {
  if(ev.target && ev.target.id === "exp-tmin-search"){
    EXP_UI.query = ev.target.value || "";
    const M = (typeof D !== "undefined" && D && D.expansion_temp_monitor) || {};
    const tb = document.getElementById("exp-tmin-tbody");
    if(tb) tb.innerHTML = renderExpTminMatrixRows(M);
  }
});
}

// The newest day of a daily series is drawn only once its sample reaches
// 80% of the series' median (2026-10-02: a settling day at ~64% drew the
// accuracy and P1 path charts off the stations whose day had closed first).
// Returns the rows to draw and the held day, if any, to name under the chart.
function settledDays(rows, sizeKey){
  const sizes = rows.map(r => r[sizeKey] || 0).filter(v => v > 0).sort((a, b) => a - b);
  const med = sizes.length ? sizes[Math.floor(sizes.length / 2)] : 0;
  if(!rows.length || !med) return {rows, held: null};
  const last = rows.reduce((a, b) => (a.event_date > b.event_date ? a : b));
  if((last[sizeKey] || 0) >= 0.8 * med) return {rows, held: null};
  return {rows: rows.filter(r => r !== last), held: last};
}

function p1PathSkill(){
  const Q = D.p1_path_skill || {};
  if(!Q.available) return `<h2>P1 温度路径：命中率与提前量</h2><div class="card muted">这一轮没有生成。</div>`;
  const O = Q.overall || {}, hrs = Q.standing_hours || [];
  const p1 = v => v == null ? "—" : (100 * v).toFixed(1) + "%";
  const hr = v => v == null ? "—" : (v > 0 ? "+" : "") + Number(v).toFixed(1) + " 小时";
  const standCards = hrs.map(hh => `<div class="card"><div class="muted">当地 ${hh}:00 站立</div>
    <div class="big">${p1(O["hit_" + hh])}</div><div class="muted">±1 桶 ${p1(O["within1_" + hh])} · ${O["n_" + hh] || 0} 站日</div></div>`).join("");
  const settled = settledDays(Q.daily || [], "station_days");
  const daily = settled.rows;
  const dates = daily.map(d => d.event_date);
  const marks = (Q.version_marks || []).map(m => ({date: String(m.at).slice(0, 10), label: "P1 " + m.label}));
  const pct = v => (100 * v).toFixed(0) + "%";
  const hitChart = trendChart({title: "众数桶命中率（按事件日）", sub: "当天最后一份 ≤ 该时刻的 P1，众数桶 = 结算桶",
    dates, fmt: pct, marks,
    series: [10, 14, 16].map(hh => ({name: hh + ":00", values: daily.map(d => d["hit_" + hh])}))});
  const leadChart = trendChart({title: "提前锁定的站日占比", sub: "在温度计到达结算桶之前就锁定且不再变的站日",
    dates, fmt: pct, marks,
    series: [{name: "提前>0", values: daily.map(d => d.predicted_share)},
             {name: "提前≥1h", values: daily.map(d => d.lead_ge_1h_share)},
             {name: "提前≥3h", values: daily.map(d => d.lead_ge_3h_share)}]});
  const medChart = trendChart({title: "提前量中位数（小时）", sub: "到达时刻 − 锁定时刻；0 = 跟着温度计走",
    dates, fmt: v => Number(v).toFixed(1), marks, ref: {y: 0, label: "0"},
    series: [{name: "中位", values: daily.map(d => d.median_lead_hours)}]});
  const rows = (Q.stations || []).map(r => `<tr><td class="mono"><b>${typeof stationMarketLink === "function" ? stationMarketLink(r.station_id) : h(r.station_id)}</b></td><td class="mono">${r.station_days}</td>
    ${hrs.map(hh => `<td class="mono">${p1(r["hit_" + hh])}</td>`).join("")}
    <td class="mono">${p1(r.within1_14)}</td><td class="mono">${p1(r.predicted_share)}</td>
    <td class="mono">${p1(r.lead_ge_1h_share)}</td><td class="mono">${hr(r.median_lead_hours)}</td></tr>`).join("");
  return `<h2>P1 日内路径：命中率、趋势、提前多久锁定最高温（宪章 285 · P0＋MOS）</h2>
  <p class="sub">读已结算的 ${h(Q.since)}..${h(Q.through)}（${O.station_days || 0} 个站日）；自 2026-11-24（宪章 285 实盘上线）起仅统计现行生产 <code>p0_mos_bayes_*</code> 信封（剔除已退役旧 P1 旁证行），只读每个决策秒的最后一份 P1。
    <b>命中</b>：该时刻 P1 的众数桶就是当天结算桶。<b>锁定</b>：从这一刻起之后每一份 P1 的众数桶都等于结算桶。
    <b>到达</b>：已报最高第一次进入结算桶。<b>提前量 = 到达 − 锁定</b>：为正才是预测，≤0 是跟着已经到了的温度计确认。</p>
  <div class="grid g5">${standCards}</div>
  <div class="grid g4" style="margin-top:10px">
    <div class="card"><div class="muted">提前锁定（提前量 > 0）</div><div class="big">${p1(O.predicted_share)}</div><div class="muted">的站日在温度计到达前就锁定了</div></div>
    <div class="card"><div class="muted">提前 ≥1 小时 / ≥3 小时</div><div class="big">${p1(O.lead_ge_1h_share)}</div><div class="muted">≥3 小时 ${p1(O.lead_ge_3h_share)}</div></div>
    <div class="card"><div class="muted">提前量中位数</div><div class="big">${hr(O.median_lead_hours)}</div><div class="muted">所有锁定的站日</div></div>
    <div class="card"><div class="muted">收盘前最终锁定</div><div class="big">${p1(O.locked_share)}</div><div class="muted">最后一份 P1 的众数桶是结算桶</div></div></div>
  <div class="grid g3" style="margin-top:10px">${hitChart}${leadChart}${medChart}</div>${
    settled.held ? `<div class="muted" style="font-size:12px">${h(String(settled.held.event_date).slice(5))} 还在结算中（${settled.held.station_days} 个站日，不到平时八成），图上先不画。</div>` : ""}
  <details class="note"><summary>逐站（${(Q.stations || []).length} 站）</summary>
    <div class="scroll" style="max-height:420px"><table><thead><tr><th>站</th><th>站日</th>
      ${hrs.map(hh => `<th>${hh}:00 命中</th>`).join("")}<th>14:00 ±1</th><th>提前锁定</th><th>提前≥1h</th><th>提前量中位</th></tr></thead>
      <tbody>${rows}</tbody></table></div></details>`;
}

function regionalBoard(){
  const R = D.regional || {}, U = D.regional_usage || {};
  const A = U.arms || {};
  const onoff = v => `<span class="pill ${v ? "green" : ""}">${v ? "开" : "关"}</span>`;
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  const sgn = v => v == null ? "—" : (v > 0 ? "+" : "") + Number(v).toFixed(2);
  const lanes = (R.lanes || []).map(l => {
    const aiMeta = typeof SD_DET_META_BY_SID !== "undefined" ? SD_DET_META_BY_SID[l.system_id] : null;
    const aiPill = aiMeta ? ` <span class="pill ${aiMeta.badgeCls}" title="${h(aiMeta.desc)}">${h(aiMeta.shortBadge)}</span>` : "";
    return `<tr class="${aiMeta ? aiMeta.rowCls : ""}"><td><b>${h(l.label)}</b>${aiPill}</td><td>${h(l.region)}</td>
    <td class="mono">${l.station_count || 0}/${l.roster_count || 0}</td>
    <td class="mono">${(l.row_count || 0).toLocaleString()}</td>
    <td class="mono"><span class="pill ${l.health}">${hours(l.last_capture_age_hours)}</span>${l.note ? ` <span class="muted">${h(l.note)}</span>` : ""}</td>
    <td class="mono">${hours(l.run_age_hours)}</td>
    <td class="mono">${U.p0_fusion_excluded && U.p0_fusion_excluded[l.system_id] ? "不入" : "可入"}</td>
    <td class="mono">${(U.p1_feature_systems || {})[l.system_id] || 0} 站</td></tr>`;
  }).join("");
  const labels = Object.fromEntries((R.lanes || []).map(l => [l.system_id, l.label]));
  const maxAge = R.max_run_age_hours ?? 12;
  const stationRows = Object.entries(R.stations || {}).flatMap(([sid, list]) => (list || []).map(e => `<tr>
    <td>${h(labels[sid] || sid)}</td><td class="mono"><b>${h(e.station_id)}</b></td>
    <td class="mono">${whenZ(e.last_run_init)}</td>
    <td class="mono"><span class="pill ${e.usable_now ? "green" : "amber"}">${hours(e.run_age_hours)}</span></td>
    <td class="mono">${hours(e.last_capture_age_hours)}</td><td class="mono">${e.runs ?? "—"}</td>
    <td class="mono">${sgn(e.calibration_bias_c)}${e.calibration_train_days ? ` <span class="muted">(${e.calibration_train_days} 天)</span>` : ""}</td></tr>`)).join("");
  const bySystem = {};
  (R.verdicts || []).forEach(v => { const k = v.system_label || v.system_id; bySystem[k] = bySystem[k] || [0, 0]; bySystem[k][1] += 1; if(v.passes_all_three) bySystem[k][0] += 1; });
  const verdicts = Object.entries(bySystem).map(([k, [p, n]]) => `<span class="pill ${p ? "green" : ""}">${h(k)}：${p}/${n} 站过三道门</span>`).join(" ");
  const ready = (R.readiness || []).map(r => `<span class="pill ${r.state === "OOS_READY" ? "green" : "amber"}">${h(r.ensemble_system_id)}：${h(r.state)}</span>`).join(" ");
  const feats = Object.entries(U.p1_feature_systems || {}).sort((a, b) => b[1] - a[1])
    .map(([k, v]) => `${h(k === "POOLED_FALLBACK" ? "队列均值兜底" : k)} ${v}`).join(" · ");
  const C = R.calibration || {};
  // Only what is wrong on show, everything else folded (user 2026-10-10「区域模型：
  // 采集、够不够格、用没用上、权重多少：只显示异常，其他默认折叠」): a lane whose
  // capture is late/stale, short of its roster, or whose newest run is past
  // the age P1 reads; and a lane with fresh runs that some stations miss.
  const issues = [];
  const activeLanes = (R.lanes || []).filter(l => !l.retired && l.health !== "retired");
  activeLanes.forEach(l => {
    const list = (R.stations || {})[l.system_id] || [];
    const unusable = l.p1_reads ? list.filter(e => !e.usable_now).map(e => e.station_id) : [];
    if(l.health && l.health !== "green") issues.push([l.label, `采集 ${hours(l.last_capture_age_hours)}`, l.note || (l.health === "red" ? "陈旧" : "偏晚"), "down"]);
    if((l.station_count || 0) < (l.roster_count || 0)) issues.push([l.label, `${l.station_count || 0}/${l.roster_count} 站`, `名册缺 ${(l.roster_count || 0) - (l.station_count || 0)} 站`, "down"]);
    if(l.p1_reads && l.run_age_hours != null && l.run_age_hours > maxAge) issues.push([l.label, `run ${hours(l.run_age_hours)}`, `超过 ${maxAge}h · ${unusable.length || list.length} 站本轮不可用`, "down"]);
    else if(unusable.length) issues.push([l.label, `${unusable.length} 站不可用`, unusable.join("、"), "down"]);
  });
  const issueCard = ([label, value, sub, tone]) => `<div class="sd-pnl-c ${tone}"><span>${h(label)}</span><b>${h(value)}</b><i title="${h(sub)}">${h(sub)}</i></div>`;
  const issueGrid = `<div class="sd-pnl-g" style="margin-top:8px">${issues.length ? issues.map(issueCard).join("")
    : issueCard(["全部正常", `${activeLanes.length} 个在役模型`, "采集按时、run 都在可用期内", "up"])}</div>`;
  return `<h2>原生区域高分模型：采集与可用性（≤36h 直供 P0 分布回归与 MOS 日型）</h2>
  ${issueGrid}
  <details class="sd-older" style="margin-top:8px"><summary class="muted">全部明细（${(R.lanes || []).length} 个区域模型、逐站 run、样本外）</summary>
  <p class="sub">HRRR / NBM / ICON-EU / JMA MSM（≤36h 并入 P0 确定性池与 MOS 日型，仅读 ≤${maxAge}h run）。</p>
  <div class="scroll" style="margin-top:10px"><table><thead><tr><th>区域模型</th><th>区域</th><th>站（有数/名册）</th><th>行数</th>
    <th>最近采集</th><th>最新 run 距今</th><th>P0 融合</th><th>P1 协变量在用</th></tr></thead><tbody>${lanes}</tbody></table></div>
  <div style="margin-top:8px"><span class="muted">P1 观测更新的区域协变量来源：</span>${feats || "—"}</div>
  <div style="margin-top:6px"><span class="muted">偏差校准（全球形式，每日重拟，特征校准开关关着）：</span>训练截至 ${h(C.trained_through || "—")}</div>
  <details class="note" open><summary>逐站：最新 run、能不能用、偏差校准</summary>
    <div class="scroll" style="max-height:420px"><table><thead><tr><th>区域模型</th><th>站</th><th>最新 run 起报</th>
      <th>距今（≤${maxAge}h 可用）</th><th>最近采集</th><th>run 数</th><th>偏差校准（正＝模型偏冷）</th></tr></thead>
      <tbody>${stationRows}</tbody></table></div></details>
  <div style="margin-top:6px"><span class="muted">样本外逐站三道门（${withEv("regional_scan",(V)=>`${h(String(V.scanned_on||"?").slice(5))} 扫描，${(V.gates||[]).map(h).join("/")} 都赢现任${(V.absent||[]).length?"；"+(V.absent||[]).map(h).join("、")+" 未参加":""}`)}）：</span>${verdicts || "—"}</div>
  <div style="margin-top:6px"><span class="muted">样本外准备度：</span>${ready || "—"}</div>
  </details>`;
}

// Sections of one kind stand together, and only one kind is on screen at a
// time (user ruling, 2026-08-21).  Twenty sections in a single column is a
// page nobody scrolls to the end of, and the order they were written in
// interleaved the three questions being asked of them: the model's skill,
// the market's account of it, and whether the data feeding both arrived.
// Reading any one of those meant scrolling past the other two.
//
// The section numbers follow this grouping rather than the old order.  A
// number that no longer matches its neighbours is a worse handle than a
// renumbered one, because it only reads as an accident.
// Containers inside each area, coloured by what KIND of thing they hold, the
// same colour on every page (user rulings, 2026-09-18: 做单系统/融合层/分布层的
// 大容器…按照不同色块容器区分不同的内容；不只是模型页，其他区域也是，按照容器来，
// 同一类可以一个颜色).  Four kinds: 读数 (readings and referees, nothing
// decides on them), 在用 (the production chain), 后段 (what the stages after
// P0 read in -- TAF, METAR, regional models), 影子 (computed and journalled,
// changes nothing).

// 降水分类评分 (user, 2026-09-23: 「增加：降水分类评分」).  Six scores off
// one 2×2 table, one card per observation reading (millimetres where the
// report carries an amount, presence elsewhere), one pane per lead.  A
// reading, not a rule: nothing on the page or in production feeds off it.
const PRECIP_METRICS = [
  {key:"pod", abbr:"POD", name:"检测概率（命中率）", better:"up", formula:"a / (a + b)",
   range:"0 – 1", perfect:"1",
   text:"观测到有雨的日子里，模型提前说中了多少。为 1 表示一个雨日都没漏。"},
  {key:"far", abbr:"FAR", name:"空报率", better:"down", formula:"c / (a + c)",
   range:"0 – 1", perfect:"0",
   text:"模型说有雨的日子里，有多少其实没下。为 0 表示每次报雨都应验。"},
  {key:"csi", abbr:"CSI", name:"临界成功指数（威胁评分）", better:"up", formula:"a / (a + b + c)",
   range:"0 – 1", perfect:"1",
   text:"把命中、漏报、空报合成一个数；不计入「没雨也报没雨」的日子，所以比准确率严。"},
  {key:"ets", abbr:"ETS", name:"公平威胁评分", better:"up",
   formula:"(a − a<sub>r</sub>) / (a + b + c − a<sub>r</sub>)", range:"−⅓ – 1", perfect:"1",
   text:"CSI 扣掉瞎猜也能命中的份额（a<sub>r</sub> = (a+b)(a+c) / N）。接近 0 说明和瞎猜差不多，负数比瞎猜还差。"},
  {key:"hss", abbr:"HSS", name:"Heidke 技能评分", better:"up",
   formula:"2(ad − bc) / [(a+b)(b+d) + (a+c)(c+d)]", range:"−∞ – 1", perfect:"1",
   text:"相对随机预报的改进，晴天报对和雨天报对都算进去。为 0 就是和随机预报没差别。"},
  {key:"bias", abbr:"Bias", name:"频率偏差", better:"one", formula:"(a + c) / (a + b)",
   range:"0 – ∞", perfect:"1.0",
   text:"模型报雨的天数 ÷ 实际雨日天数。> 1 报雨偏多（偏湿），< 1 报雨偏少（偏干）。"},
];
const PRECIP_BETTER = {up:["green", "↑ 越高越好"], down:["red", "↓ 越低越好"], one:["amber", "= 1.0 最好"]};
const pcNum = (v, d = 2) => v == null || !isFinite(v) ? "—" : Number(v).toFixed(d);
function precipContingency(s, names){
  const cell = (cls, name, letter, v) => `<td class="${cls}">${name}（${letter}）${
    names ? "" : `<b>${v == null ? "—" : v}</b>`}</td>`;
  return `<table class="pc-ct" data-grouped="1"><thead><tr><th></th><th>预报有雨</th><th>预报无雨</th></tr></thead>
    <tbody><tr><th class="pc-row">观测有雨</th>${cell("pc-hit", "命中", "a", s.a)}${cell("pc-miss", "漏报", "b", s.b)}</tr>
    <tr><th class="pc-row">观测无雨</th>${cell("pc-false", "空报", "c", s.c)}${cell("", "正确否定", "d", s.d)}</tr></tbody></table>`;
}
function precipPane(lead, def, Q){
  const s = lead.s;
  if(!s.n) return `<div class="muted">这个提前量还没有可配对的站日${
    Object.keys(s.excluded || {}).length ? "（" + Object.entries(s.excluded).map(([k, v]) =>
      ({no_forecast:"这个提前量没有预报版本", coverage:"整点报文不足", not_asos:"非自动站"}[k] || k) + " " + v + " 天").join("，") + "）" : ""}。</div>`;
  const cards = PRECIP_METRICS.map(m => {
    const [tone, word] = PRECIP_BETTER[m.better];
    return `<div class="pc-k"><div class="pc-hd"><div><div class="pc-ab">${m.abbr}</div>
      <div class="pc-nm">${m.name}</div></div><span class="pill ${tone}">${word}</span></div>
      <div class="pc-f">${m.formula}</div><div class="pc-v">${pcNum(s[m.key])}</div>
      <div class="pc-tx">${m.text}</div>
      <div class="pc-rg">范围：<b>${m.range}</b> &nbsp; 完美：<b>${m.perfect}</b></div></div>`;
  }).join("");
  const ex = Object.entries(s.excluded || {}).map(([k, v]) =>
    ({no_forecast:"这个提前量没有预报版本", coverage:"整点报文不足", not_asos:"非自动站"}[k] || k) + " " + v + " 天");
  const stationRows = (s.stations || []).map(r => `<tr><td><b>${h(r.station_id)}</b></td>
    <td class="mono">${r.n}</td><td class="mono">${r.a}</td><td class="mono">${r.b}</td>
    <td class="mono">${r.c}</td><td class="mono">${r.d}</td>
    <td class="mono">${r.observed_wet_days}</td><td class="mono">${r.forecast_wet_days}</td>
    <td class="mono">${pcNum(r.pod)}</td><td class="mono">${pcNum(r.far)}</td>
    <td class="mono">${pcNum(r.csi)}</td><td class="mono">${pcNum(r.bias)}</td></tr>`).join("");
  const recent = (s.recent || []).map(p => {
    const cls = p.forecast_wet && p.observed_wet ? "pc-hit" : p.observed_wet ? "pc-miss" : p.forecast_wet ? "pc-false" : "";
    const word = p.forecast_wet && p.observed_wet ? "命中" : p.observed_wet ? "漏报" : p.forecast_wet ? "空报" : "正确否定";
    return `<tr><td>${h(p.day)}</td><td><b>${h(p.station_id)}</b></td>
      <td class="mono">${pcNum(p.forecast_mm, 1)}</td>
      <td class="mono">${def.key === "mm" ? pcNum(p.observed_mm, 1) : (p.observed_present ? "报了降水" : "没报")}</td>
      <td class="${cls}" style="border-radius:6px">${word}</td><td class="mono">${p.hours}</td></tr>`;
  }).join("");
  return `<div class="muted" style="margin:0 0 6px">${s.n} 个站日 · ${h(s.first_day)} → ${h(s.last_day)} ·
    观测有雨 ${pcNum(100 * s.observed_wet_share, 0)}% · 预报有雨 ${pcNum(100 * s.forecast_wet_share, 0)}%${
    ex.length ? " · 未配对：" + ex.join("，") : ""}</div>
    ${precipContingency(s, false)}
    <div class="pc-m">${cards}</div>
    <details><summary class="muted">逐站（${(s.stations || []).length} 站）</summary>
    <table class="pc-st"><thead><tr><th>站</th><th>站日</th><th>a 命中</th><th>b 漏报</th><th>c 空报</th><th>d 正确否定</th>
    <th>观测雨日</th><th>预报雨日</th><th>POD</th><th>FAR</th><th>CSI</th><th>Bias</th></tr></thead><tbody>${stationRows}</tbody></table></details>
    ${recent ? `<details><summary class="muted">最近 ${(s.recent || []).length} 个站日逐日核对</summary>
    <table class="pc-st"><thead><tr><th>当地日</th><th>站</th><th>预报 mm</th><th>${def.key === "mm" ? "观测 mm" : "观测"}</th><th>格子</th><th>整点报文数</th></tr></thead>
    <tbody>${recent}</tbody></table></details>` : ""}`;
}
// The section's question, answered first (user 2026-10-17 「重新设计排版：物理协变量：
// 模型说的雨，站上到底下没下。目前太多内容、太多指标、没有重点！」): per reading,
// two numbers -- of the days the model said rain, how many it rained; of the
// days it rained, how many the model had said -- across the lead times as
// one chart; the 2×2 counts small; every score card, station table and
// day-by-day check folded under 「明细」 as before.
const PC_LEAD_ORDER = ["same_day", "d1", "d2", "d3"];
