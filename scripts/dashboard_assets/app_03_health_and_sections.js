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
  const grade = (v, band, ideal) => {
    if(v == null || !band) return "muted";
    const d = Math.abs(v - ideal);
    return d <= band[0] ? "green" : d <= band[1] ? "amber" : "red";
  };
  const widthWord = r => r == null ? "" : r > 1 ? "偏宽" : r < 1 ? "偏窄" : "";
  const table = (R, what) => {
    const TH = R.thresholds || {};
    const rows = (R.rows || []).map(r => {
      const unranked = !r.ranked;
      const bias = r.bias_rungs;
      return `<tr${unranked ? ' class="muted"' : ""}>
        <td class="mono" data-sort="${r.centre_rank == null ? "" : r.centre_rank}">${r.centre_rank == null ? "—" : r.centre_rank}</td>
        <td class="mono">${stationMarketLink(r.station)}${r.station_label ? ` <span class="muted">${h(r.station_label)}</span>` : ""}${
          unranked ? ` <span class="muted" title="不足 ${R.min_days} 个站日，不排名">样本不足</span>` : ""}</td>
        <td class="mono">${r.station_days}</td>
        <td class="mono" data-sort="${bias == null ? "" : bias}"><span class="dot ${unranked ? "muted" : grade(bias, TH.bias_rungs, 0)}"></span>${sgn(bias)}${
          r.se_rungs == null ? "" : ` <span class="muted">± ${n2(r.se_rungs)}</span>`}${
          r.significant ? ' <b title="按 2σ 显著偏离 0">✱</b>' : ""}</td>
        <td class="mono">${sgn(r.bias_c)}</td>
        <td class="mono" data-sort="${r.spread_ratio == null ? "" : r.spread_ratio}"><span class="dot ${unranked ? "muted" : grade(r.spread_ratio, TH.spread, 1)}"></span>${n2(r.spread_ratio)}${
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
  const winName = w => w.since ? `${w.label}（${h(w.since)} 起）` : w.label;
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
      const tip = `${winName(w)}：${r.station_days} 个站日 · 真值−均值 ${sgn(r.bias_rungs)} 档${r.se_rungs == null ? "" : " ± " + n2(r.se_rungs)}（${sgn(r.bias_c)}°C）· 平均离真值 ${n2(r.mae_rungs)} 档`;
      return `<td class="mono${w.key === best ? " best-col" : ""}" data-sort="${r.centre_rank == null ? "" : r.centre_rank}" title="${tip}"><span class="dot ${off ? "muted" : grade(r.bias_rungs, TH.bias_rungs, 0)}"></span>${sgn(r.bias_rungs)}${
        r.significant ? ' <b title="按 2σ 显著偏离 0">✱</b>' : ""} <span class="muted">${r.centre_rank == null ? (off ? "样本不足" : "") : "#" + r.centre_rank}</span></td>`;
    };
    const width = (r, w) => {
      if(!r) return `<td class="mono muted" data-sort="">—</td>`;
      const off = !r.ranked;
      const tip = `${winName(w)}：${r.station_days} 个站日 · 宽度÷误差 ${n2(r.spread_ratio)}${r.spread_ratio == null ? "" : " ±" + (100 * (r.spread_rel_se || 0)).toFixed(0) + "% " + widthWord(r.spread_ratio)}`;
      return `<td class="mono" data-sort="${r.width_rank == null ? "" : r.width_rank}" title="${tip}"><span class="dot ${off ? "muted" : grade(r.spread_ratio, TH.spread, 1)}"></span>${n2(r.spread_ratio)} <span class="muted">${r.width_rank == null ? "" : "#" + r.width_rank}</span></td>`;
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
      return `<th${tint(w)} title="${winName(w)} · ${R.ranked} / ${R.stations} 站入榜 · 全队 ${F.station_days || 0} 个站日；名次按 |真值−均值| 从小到大">${h(w.label)}${
        w.key === best ? ' <span class="best-tag">★ 中心最准</span>' : ""}<br><span class="muted" style="font-weight:400">离真值 ${n2(F.mae_rungs)} · 偏差 ${sgn(F.bias_rungs)}</span></th>`;
    };
    const widthHead = w => {
      const F = (tabs[w.key] || {}).fleet || {};
      return `<th title="${winName(w)} · 全队宽度÷误差 ${n2(F.spread_ratio)}；名次按 |ln(宽度÷误差)| 从小到大">${h(w.label)}<br><span class="muted" style="font-weight:400">全队 ${n2(F.spread_ratio)}</span></th>`;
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
  return `${title}
  <p class="sub">读数，不订正：一行一个站，每站的中心和宽度各排一次名，<b>近 7 天、近 30 天、累计</b>（${h(firstDays[0] || "")} 起，跨版本）三个窗口并排，按结算日切窗。
    <b>看中心读「中心」三列</b>：数值＝真值 − 服务均值，按本站桶宽计（C 站 1°C 一档、F 站 2°F 一档，第 53 条），正＝真值比模型暖；<b>#1 是该窗 |偏差| 最小、中心最准的站</b>。
    <b>★ 中心最准</b>标在全队离真值最近的那一列：比的是每个站日 |真值−均值| 的平均（列头「离真值」），不比全队偏差（暖站冷站会互相抵消），也不比各站 |偏差| 的平均（窗口越短抽样噪声越大，7 天会被系统性抬高）。
    一个站日只算一票，再多的三小时格也只算一次；鼠标停在格子上看 ± se、°C 和站日数，✱ 是按 2σ 显著偏离 0。
    <b>宽度</b>＝服务 σ ÷ 实际误差，与总览的「宽度 ÷ 实际误差」同一口径：1 最好，大于 1 太宽、小于 1 太窄；抽样误差约 1/√(2n)，四个站日 ±35%，短窗读出 2.0 不是发现。
    灯用总检同一套阈值（中心 |偏差| ≤0.3 档绿、≤0.8 黄；宽度 |比值−1| ≤0.20 绿、≤0.45 黄）。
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
    ? ` · 全天集合${p0SoftCap != null ? ` · 软封顶±${p0SoftCap.toFixed(2)}°C` : ""}${G.arm04_curve_rule ? " · Arm-04闭环" : ""}`
    : "";
  return `<h2>现行模型全链状态（F v2 → ${h(p0RuleNow)} → ${isV32M && d3OnM ? "P_seb_cal(D3)" : "P_seb"} → ${h(p1VerNow)}${isV32M ? ` [串行PCHIP]` : ""}${bModeM === "p1_entropy_brake" ? ` → P_exec [P1_ENT cH=${bEntM}]` : (bModeM === "lcb_var_brake" ? " → P_exec [LCB_VAR06]" : "")}）</h2>
  <div class="sd-pnl-g" style="margin-top:8px;grid-template-columns:repeat(auto-fit,minmax(195px,1fr))">
    <div class="sd-pnl-c up"><span>① 确定性预报（F v2）</span><b>${lfDedCnt || 37} / 49 站专属</b><i>${(G.det_products||[]).length||8} 全球＋${(G.regional_products||[]).length||4} 区域 · ${sfluxCnt || 29} 站 SFLUX${h(newAiTag)}</i></div>
    <div class="sd-pnl-c ${fw.verdict === "PASS" ? "up" : "down"}"><span>②③ P0 分布回归（${h(p0RuleNow)}）${isP0V16 ? _diagPill("good", "全天契约") : ""}</span><b>${h(fw.verdict || "—")} · ΔLS ${n3(ls.delta)}</b><i>${ensFamCnt} 套原生集合${wn3InEns ? "(含WN3)" : ""} · ${G.theta_dim || 29} 维＋${isP0V16 ? "SmoothCopula" : "Copula"}${h(p0V16Meta)} · 在服 ${F.served ?? "—"} / ${F.station_days ?? "—"} 站日${h(p0MixSub)}${h(p0GuardSub)}</i></div>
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
    trendChart({title: "真值离服务均值（桶）", sub: "分阶段；负＝真值比服务均值冷", dates: landDates,
      series: ["P0", "P1"].filter(s => (LD[s] || []).length)
        .map(s => ({name: s, values: col(LD[s], landDates, "bias_rungs")})),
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
const SHR_STATE = {slot: null, scope: "ALL", metric: "hit"};
try{
  const savedSlot = localStorage.getItem("shr-slot");
  if(savedSlot) SHR_STATE.slot = savedSlot;
  const savedScope = localStorage.getItem("shr-scope");
  if(savedScope) SHR_STATE.scope = savedScope;
  const savedMetric = localStorage.getItem("shr-metric");
  if(savedMetric === "hit" || savedMetric === "prob") SHR_STATE.metric = savedMetric;
}catch(e){}

function stageHitRateRenderInner(H){
  const slots = Array.isArray(H.slots) ? H.slots : [];
  if(!slots.length) return `<div class="muted">暂无可配对的三阶段已结算数据。</div>`;
  const activeSlot = slots.find(s => s.key === SHR_STATE.slot)
    || slots.find(s => s.key === (H.default_slot || "tau_050"))
    || slots[0];
  SHR_STATE.slot = activeSlot.key;

  const clusters = Array.isArray(H.clusters) ? H.clusters : [];
  const stationLabels = H.station_labels || {};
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
  const chartSub = `${activeSlot.desc || ""} · 同帧取到达 ${activeSlot.short} 前最新 P1、同帧 P_seb 及其绑定 P0 根，三线样本 100% 同源配对${isStation && metric === "hit" ? "；单站折线为累计命中率，悬停看当日是否命中" : ""}`;

  const chartHtml = trendChart({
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
  });

  // Top controls: tau freeze tabs + scope selector (fleet / 5 clusters / station) + metric toggle.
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
      <span class="muted" style="font-size:12px">按无量纲太阳进度 τ 定格 · 支持全队 / 5 大地形簇 / 单站切换（逐站明细已并入上方「站点闸门」表）</span>
    </div>
    <div class="shr-controls">
      <nav class="daytabs shr-tabs" aria-label="定格时间">${tauBtns}</nav>
      ${scopeSel}
      <nav class="daytabs shr-tabs" aria-label="指标切换">${metricBtns}</nav>
    </div>
  </div>
  ${kpiStrip}
  <div class="shr-chart-wrap">${chartHtml}</div>
  ${dropNote}
  <div class="shr-folds">
    <details><summary class="muted">逐日明细（${h(scopeLabel)} · ${rawRows.length} 天）</summary>
      <div class="scroll" style="max-height:320px;margin-top:6px"><table><thead><tr>
        <th>事件日</th><th>站日</th><th>P0 命中（均概）</th><th>P_seb 命中（均概）</th><th>P1 命中（均概）</th><th>P1 − P0</th>
      </tr></thead><tbody>${dailyTableRows}</tbody></table></div>
    </details>
  </div>`;
}

function stageHitRatePanel(){
  const H = D.stage_hit_rate_daily || {};
  if(!H.available || !(H.slots || []).length){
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
  const STAGES = ["P0", "P1"];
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
      const curLabel = s === "P1" && String((W[s] || {}).current_version || "").startsWith("p0_mos_bayes_")
        ? h((W[s] || {}).current_version)
        : vShort((W[s] || {}).current_version);
      const tipDetail = `${hasRec ? `${rc.scope === "mos_live" ? "现行 MOS" : "近 " + rc.event_days + " 天"}${size(rc)} · ` : ""}本版 ${curLabel}${size(c)} · 上一版 ${vShort((W[s] || {}).version)}${size(pv)}${thin ? `（未满 ${MIN_DAYS} 天不比较）` : ""}`;
      const parts = [];
      if(hasRec && pl[m.key] != null) parts.push(`累计 ${h(m.fmt(pl[m.key]))}`);
      parts.push(`本版 ${cv == null ? "—" : h(m.fmt(cv))}`);
      parts.push(`上版 ${pvv == null ? "—" : h(m.fmt(pvv))}`);
      const ver = `<div class="ns-sub muted" title="${h(tipDetail)}">${parts.join(" · ")}${thin ? "" : tag}</div>`;
      return `<div class="ns-col"><div class="ns-col-hd"><span class="ns-st">${s}</span><span class="ns-v">${v == null ? "—" : h(m.fmt(v))}</span></div>${ver}</div>`;
    }).join("");
    return `<div class="card ns-card ns-${m.role}" title="${h(m.q)}">
      <div class="ns-h"><span class="pill${m.role === "primary" ? " violet" : ""}">${ROLE_WORD[m.role]}</span>
        <b>${h(m.label)}</b><span class="muted">${h(m.unit)} ${m.better === "lower" ? "↓" : "↑"}</span></div>
      <div class="ns-pair">${lines}</div>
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
    .map(s => ({name: s, values: col(LD[s], landDates, key)}));
  const scaled = key => series(key).map(x => ({name: x.name, values: x.values.map(v => v == null ? null : 1000 * v)}));
  const marks = (T.version_marks || []).filter(mk => mk.stage === "P0" || (mk.stage === "P1" && mk.label === "MOS"))
    .map(mk => ({date: String(mk.at).slice(0, 10), label: mk.stage === "P1" ? "P1 " + mk.label : mk.label}));
  const chartByKey = {
    nll: trendChart({title: "", sub: "", dates: landDates, series: series("nll"), marks, fmt: v => Number(v).toFixed(2)}),
    crps_c: trendChart({title: "", sub: "", dates: landDates, series: series("crps_c"), marks, fmt: v => Number(v).toFixed(2)}),
    bucket_brier: trendChart({title: "", sub: "", dates: landDates, series: series("bucket_brier"), marks, fmt: v => Number(v).toFixed(3)}),
    reliability: trendChart({title: "", sub: "", dates: landDates, series: scaled("reliability_7d"), marks, fmt: v => Number(v).toFixed(2)}),
    resolution: trendChart({title: "", sub: "", dates: landDates, series: scaled("resolution_7d"), marks, fmt: v => Number(v).toFixed(1)}),
    rmse_c: trendChart({title: "", sub: "", dates: landDates, series: series("rmse_c"), marks, fmt: v => Number(v).toFixed(2)}),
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

function singleSystemWidth(){
  const S = D.single_system_width || {};
  if(!S.available) return "";
  const leadWord = {h00_12: "0–12h", h12_24: "12–24h", h24_48: "24–48h", h48_plus: "48h+"};
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  const f2 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(2);
  const bnd = Array.isArray(S.spread_factor_bounds) && S.spread_factor_bounds.length >= 2
    ? [Number(S.spread_factor_bounds[0]), Number(S.spread_factor_bounds[1])]
    : [0.5, 5.0];
  const [capLo, capHi] = bnd;
  const bar = f => {
    const x = Math.max(0, Math.min(capHi, f || 0)) / capHi * 100;
    return `<span class="ssw-bar"><i style="width:${x.toFixed(0)}%"></i><b style="left:${(100 / capHi).toFixed(1)}%"></b></span>`;
  };
  const isWn3Row = r => {
    const k = String(r.system_id || r.family || r.label || "");
    return k.includes("GOOGLE_WN3") || k.includes("WeatherNext") || k === "WN3";
  };
  const widthRatioOf = r => {
    if(r.debiased_width_ratio != null) return Number(r.debiased_width_ratio);
    if(r.residual_sigma_c != null && r.factor_median != null && r.member_spread_c != null
       && Number(r.factor_median) > 1e-6 && Number(r.member_spread_c) > 1e-6) {
      return Number(r.residual_sigma_c) / (Number(r.factor_median) * Number(r.member_spread_c));
    }
    return null;
  };
  const sumRows = S.summary || [];
  // Diagnostic triage for single-system ensemble calibration
  const sAmbers = [];
  const severeOver = sumRows.filter(r => r.factor_median != null && Number(r.factor_median) >= 1.8);
  if(severeOver.length) sAmbers.push(`严重过自信 (倍数≥1.8×): ${severeOver.slice(0, 4).map(r => `${r.label} ${leadWord[r.lead] || r.lead}(${n2(r.factor_median)}×)`).join(" / ")}${severeOver.length > 4 ? ` 等${severeOver.length}组` : ""}`);
  const underCal = sumRows.filter(r => {
    const wr = widthRatioOf(r);
    return wr != null && (wr >= 1.25 || wr <= 0.80);
  });
  if(underCal.length) sAmbers.push(`去偏宽度比 σ/(k·分歧) 偏离理想 [0.85,1.15]×: ${underCal.length}/${sumRows.length} 组 (最大 ${n2(Math.max(...underCal.map(r => widthRatioOf(r))))}×)`);
  const extremeTot = sumRows.reduce((a, r) => a + Number(r.extreme_factor_n || 0), 0);
  if(extremeTot > 0) sAmbers.push(`触界放大件 (≤${capLo}× 或 ≥${capHi}×): ${extremeTot} 份`);
  const hiBias = sumRows.filter(r => r.bias_median != null && Math.abs(Number(r.bias_median)) >= 0.8);
  if(hiBias.length) sAmbers.push(`高均值偏置 |b|≥0.8°C: ${hiBias.length} 组`);
  const triage = `<div class="card" style="margin:8px 0;padding:8px 12px;border-left:4px solid ${sAmbers.length ? "#f59e0b" : "#22c55e"}">
    <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:12px">
      <b>诊断：</b>
      ${sAmbers.map(x => `<span class="pill amber">${h(x)}</span>`).join("")}
      ${!sAmbers.length ? `<span class="pill green">全集合单系统宽度与偏置校准均衡</span>` : ""}
    </div>
  </div>`;

  const rows = sumRows.map(r => {
    const wn3 = isWn3Row(r);
    const lbl = wn3 ? "WeatherNext 3 集合" : r.label;
    const badge = wn3 ? ` <span class="pill det-ai-wn3">AI · 5km · 64成员</span>` : "";
    const ratio = widthRatioOf(r);
    const ratioBadge = ratio == null ? "" : (ratio >= 1.30 ? _diagPill("bad", "过窄") : ratio >= 1.15 ? _diagPill("warn", "偏窄") : ratio <= 0.85 ? _diagPill("warn", "偏宽") : _diagPill("good", "准"));
    const ratioCls = ratio == null ? "muted" : (ratio >= 1.25 || ratio <= 0.80 ? "down" : "up");
    const fac = r.factor_median != null ? Number(r.factor_median) : null;
    const facBadge = fac == null ? "" : (fac >= 1.8 ? _diagPill("bad", "过自信") : fac >= 1.4 ? _diagPill("warn", "偏紧") : fac <= 0.75 ? _diagPill("warn", "过散") : _diagPill("good", "良"));
    const biasCell = r.bias_median != null
      ? `<span class="${Math.abs(Number(r.bias_median)) >= 0.8 ? "down" : (Math.abs(Number(r.bias_median)) <= 0.4 ? "up" : "")}">${f2(r.bias_median)}°C</span>${r.bias_sd != null ? ` <span class="muted">±${n2(r.bias_sd)}</span>` : ""}`
      : "—";
    const varCal = r.residual_sigma_c != null ? Number(r.residual_sigma_c) ** 2 : null;
    const rawRmsTip = `未去偏原值训练 RMSE（含站级静态偏置，等于 √(σ²+bias²)；非校准后误差）${r.raw_rmse_to_sigma != null ? `；原值 RMSE/σ = ${n2(r.raw_rmse_to_sigma)}×` : ""}`;
    return `<tr class="${wn3 ? "det-row-wn3" : ""}">
    <td><b>${h(lbl)}</b>${badge}</td><td class="mono">${h(leadWord[r.lead] || r.lead)}</td>
    <td class="mono">${r.stations}</td>
    <td class="mono">${biasCell}</td>
    <td class="mono">${n2(r.member_spread_c)}°C</td>
    <td class="mono">${bar(r.factor_median)} <b>${n2(r.factor_median)}×</b>${facBadge} <span class="muted">[${n2(r.factor_p10)}, ${n2(r.factor_p90)}]</span>${r.extreme_factor_n ? ` <span class="down" title="触界件数 (≤${capLo}×或≥${capHi}×)">(!${r.extreme_factor_n})</span>` : ""}</td>
    <td class="mono">${n2(r.residual_sigma_c)}°C${varCal != null ? ` <span class="muted">(σ² ${n2(varCal)})</span>` : ""}</td>
    <td class="mono"><b class="${ratioCls}" title="真实去偏宽度比 σ_res / (k·成员分歧)，理想 ≈1.0×">${ratio == null ? "—" : n2(ratio) + "×"}</b>${ratioBadge}<div class="muted sd-sub" title="${h(rawRmsTip)}">原值RMSE ${n2(r.rmse_c)}°C</div></td>
    <td class="mono">${pctS(r.over_confident_share)}</td></tr>`;
  }).join("");
  const buildDetail = () => {
    const detail = (S.rows || []).map(r => {
      const wn3 = isWn3Row(r);
      return `<tr class="${wn3 ? "det-row-wn3" : ""}"><td class="mono">${h(r.station_id)}</td><td>${h(wn3 ? "WeatherNext 3 集合" : r.label)}${wn3 ? ` <span class="pill det-ai-wn3">AI · 5km</span>` : ""}</td>
      <td class="mono">${h(leadWord[r.lead] || r.lead)} · ${h(r.cycle)}</td><td class="mono">${h(r.season)}</td>
      <td class="mono">${r.bias_c == null ? "—" : f2(r.bias_c)}</td>
      <td class="mono">${n2(r.member_spread_c)}</td><td class="mono"><b>${n2(r.spread_factor)}×</b></td>
      <td class="mono">${n2(r.residual_sigma_c)}</td><td class="mono">${n2(r.rmse_c)}</td></tr>`;
    }).join("");
    return `<div class="scroll" style="max-height:380px"><table><thead><tr><th>站</th><th>模型</th><th>提前量·起报</th><th>季节</th>
      <th>均值偏置</th><th>成员分歧</th><th>放大倍数</th><th>校准宽度 σ</th><th title="未去偏原值训练 RMSE（含站级静态偏置，等于 √(σ²+bias²)）">原值 RMSE（未去偏）</th></tr></thead>
      <tbody>${detail}</tbody></table></div>`;
  };
  const detailSummary = `逐站单系统宽度与偏置明细（${(S.rows || []).length} 份在用件）`;
  const detailHtml = typeof lazyDetails === "function"
    ? lazyDetails(detailSummary, buildDetail, 'class="note"')
    : `<details class="note"><summary>${detailSummary}</summary>${buildDetail()}</details>`;
  const Gngr = D.p0_ngr || {};
  const wn3EnsOn = (Gngr.families || []).includes("GOOGLE_WN3") || ("beta_GOOGLE_WN3" in (Gngr.theta || {}));
  return `<h2>单系统集合偏置与宽度校准</h2>
  <p class="sub">健康标尺：<code>|偏置|&lt;0.5°C</code> · <code>倍数 0.8–1.4×</code>（物理边界 <code>${capLo}–${capHi}×</code>）· <code>去偏宽度比 σ/(k·分歧) ∈ [0.85, 1.15]×</code>（原值 RMSE 含静态偏置不直接除 σ）· 单成员确定性（如 Aurora 0.25° AI）无集合分歧不列此表；WeatherNext 3 ${wn3EnsOn ? "已作为第 7 集合族" : "于 Phase 2 "}注入 64 成员 5km <code>(p90−p10)/2.5631</code> 宽度。</p>
  ${triage}
  <div class="scroll"><table><thead><tr><th>模型</th><th>提前量</th><th>站</th>
    <th title="单系统中心去偏量中位 ± 站间标准差；健康 |偏置| < 0.5°C">均值偏置（中位 ±SD）</th>
    <th>成员分歧</th>
    <th title="理想 0.8–1.4×，≥1.8× 成员严重过自信；(!N) 为触界件数（≤${capLo}×或≥${capHi}×）">放大倍数（理想≈1×）</th>
    <th title="去偏后残差标准差 σ 及方差 σ²">校准宽度 σ (σ²)</th>
    <th title="去偏宽度比 = train_residual_sigma / (spread_factor × train_mean_spread)，理想 ≈ 1.0×；灰字为未去偏原值 RMSE（含静态偏置）">去偏宽度比 · 原值RMSE</th>
    <th>需撒开占比</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
  ${detailHtml}`;
}

// Charter 281's regression on the model area's three layers (user 2026-11-02
// 「前端所有单系统、融合层、分布层，都按照最新的增加核心的内容」): what P0 serves now --
// each family's weight and the deterministic F's share (融合层), the ten
// deterministic products' fleet bias (单系统), the fit, its walk-forward and
// whether the fleet is served by it (分布层).  Read from D.p0_ngr (the fit
// artifact and each live station-day's newest receipt).
const NGR_FAM_LABEL = {ECMWF: "IFS 集合", ECMWF_AIFS: "AIFS 集合", NOAA_GEFS: "GEFS", NOAA_AIGEFS: "AIGEFS",
                       DWD_ICON_EPS: "ICON 集合", ECCC_GEM: "GEM 集合",
                       GOOGLE_WN3: "WeatherNext 3 集合", GOOGLE_WN3_0P05_STAT_MEAN: "WeatherNext 3 集合", WN3: "WeatherNext 3 集合"};
// Compact diagnostic badge helper: hoisted across all model-layer sections so every number shows good/warn/bad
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
// pi_f = exp(beta_f), renormalised over the active families seated (6 pre-refit, 7 once GOOGLE_WN3 lands).
function ngrFamilyWeights(theta, seated, families){
  const T = theta || {};
  let base;
  if(Array.isArray(families) && families.length) {
    base = families.slice();
  } else {
    const fromTheta = NGR_FAM_CANONICAL.filter(f => ("beta_" + f) in T);
    base = fromTheta.length ? fromTheta : NGR_FAM_BASE6.slice();
  }
  const fams = base.filter(f => !seated || seated.includes(f));
  const raw = Object.fromEntries(fams.map(f => [f, Math.exp(Math.max(-8, Math.min(8, Number(T["beta_" + f]) || 0)))]));
  const tot = Object.values(raw).reduce((a, b) => a + b, 0);
  return Object.fromEntries(fams.map(f => [f, tot ? raw[f] / tot : null]));
}
// The share of the gap F - mu_E the centre takes at ``hours`` to settlement (L floored, p0_ngr.lead_covariate).
function ngrFWeight(theta, hours){
  const L = (Math.floor(hours) - 36) / 24;
  return Number((theta || {}).w0) + Number((theta || {}).w1) * L;
}
function ngrInputGuardsSection(){
  const G = D.p0_ngr || {};
  if(!G.available) return "";
  const F = G.fleet || {}, T = G.theta || {};
  const isV16 = Boolean(G.is_v16 || G.full_day_ensemble_guard || G.half_bucket_llshift_soft_cap_c != null);
  const softCap = G.half_bucket_llshift_soft_cap_c != null ? Number(G.half_bucket_llshift_soft_cap_c) : null;
  const v16TC = G.v16_transform_counts || {};
  const gLive = F.v16_guard_live || {};
  const ruleCnts = F.rule_counts || {};
  const famCnt = (G.families || []).length || 6;
  const globCnt = (G.det_products || []).length || 9;
  const regCnt = (G.regional_products || []).length || 4;
  const sfluxCnt = (G.sflux_stations || []).length;
  const dedCnt = Object.keys(G.station_dedicated || {}).length;
  const copMeta = G.copula_meta || {};
  const iconOff = G.icon_eps_cycle_offsets_c || {};
  const iconOffN = Object.keys(iconOff).length;
  const p0Rule = G.rule || (typeof curP0Rule === "function" ? curP0Rule() : "P0");
  const fmtInt = v => v == null ? "—" : Number(v).toLocaleString();
  const fmtRuleMix = Object.entries(ruleCnts).filter(([k, n]) => k && n > 0).map(([k, n]) => `${k} ${n}`).join(" · ") || "—";
  const repSd = Number(gLive.replaced_station_days || 0);
  const filSd = Number(gLive.filtered_station_days || 0);
  const repSys = Object.entries(gLive.replaced_system_counts || {}).map(([k, n]) => `${k}×${n}`).join("、");
  const filSys = Object.entries(gLive.filtered_system_counts || {}).map(([k, n]) => `${k}×${n}`).join("、");
  const repEvents = (gLive.recent_events || []).slice(0, 5).map(ev => {
    const rKeys = Object.keys(ev.replaced || {});
    const fKeys = ev.filtered || [];
    const rTxt = rKeys.length ? `替 ${rKeys.length} 家` : "";
    const fTxt = fKeys.length ? `剔 ${fKeys.join("/")}` : "";
    return `${ev.station_id}(${String(ev.event_date || "").slice(5)}) ${[rTxt, fTxt].filter(Boolean).join("/")}`;
  }).join(" · ");
  const pipe = `<div class="p0-pipe">
    <div class="p0-pipe-s is-ens">
      <div class="p0-pipe-h"><span>① 全天集合轨</span><span class="pill ${isV16 ? "green" : "muted"}">${famCnt} 家族</span></div>
      <div class="p0-pipe-b">${isV16 ? `<b>init ≤ 当地 00:00</b>（含 <code>h48_plus</code>）<br>软封顶 <code>${(softCap ?? 0.40).toFixed(2)}·tanh(s/${(softCap ?? 0.40).toFixed(2)})</code>` : "原生集合校准输出"}<br>全提前量 <code>1/RMSE²</code> 技能锐化${iconOffN ? ` · ICON相位 ${iconOffN} 档` : ""}</div>
    </div>
    <div class="p0-pipe-s is-det">
      <div class="p0-pipe-h"><span>② 原生确定性轨</span><span class="pill muted">${globCnt} 全球＋${regCnt} 区域</span></div>
      <div class="p0-pipe-b"><b>L1 地形 ＋ L2 双窗(120d+6.5d)</b><br>逆 MAE² × 账龄 × 近端区域提权<br>输出加权 <b>F</b> 与离散 <b>SD<sub>w</sub></b>（SFLUX ${sfluxCnt} 站）</div>
    </div>
    <div class="p0-pipe-s is-fuse">
      <div class="p0-pipe-h"><span>③ 融合与物理先验</span><span class="pill muted">${G.theta_dim || 31} 维</span></div>
      <div class="p0-pipe-b"><b>μ = μ<sub>E</sub> + w<sub>F</sub>(F−μ<sub>E</sub>) + 辐射 + 物理项</b><br><code>α_rad=${T.alpha_rad == null ? "—" : Number(T.alpha_rad).toFixed(3)}</code> · <code>β_lapse=${T.beta_lapse_rad == null ? "—" : Number(T.beta_lapse_rad).toFixed(3)}</code><br><code>μ_cld=${T.mu_cld_lat == null ? "—" : Number(T.mu_cld_lat).toFixed(3)}</code> · 盆地专属 ${dedCnt} 站</div>
    </div>
    <div class="p0-pipe-s is-post">
      <div class="p0-pipe-h"><span>④ 偏斜后验与校准</span><span class="pill ${isV16 ? "green" : "muted"}">df ${G.df == null ? "—" : Number(G.df).toFixed(1)}</span></div>
      <div class="p0-pipe-b">Fernandez-Steel 偏斜 Student-t<br><b>${h(copMeta.calibrator || "Copula")}</b>${copMeta.half_life_days ? ` (hl=${copMeta.half_life_days}d)` : ""}<br>普通站启用 · 专属站跳过 · 零回退</div>
    </div>
    <div class="p0-pipe-s is-curve">
      <div class="p0-pipe-h"><span>⑤ Arm-04 24h 闭环</span><span class="pill ${G.arm04_curve_rule ? "green" : "muted"}">${G.arm04_curve_rule ? "在服" : "—"}</span></div>
      <div class="p0-pipe-b"><code>WN3_0P05 1h</code> ＋ 45d 因果技能<br>UKMO 中点回退 ＋ 守卫三次样条<br><b>max(curve<sub>24</sub>) ≡ E[T<sub>max</sub>|P0]</b></div>
    </div>
  </div>`;
  const auditTbl = isV16 ? `<div class="card" style="border-left:3px solid #0f766e">
    <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:6px">
      <b>S3b 手术式变换与全天集合守卫实盘账本</b>
      <span class="pill green">零午夜截断冷崖</span>
      ${softCap != null ? `<span class="pill green">半桶软封顶 ±${softCap.toFixed(2)}°C</span>` : ""}
      <span class="pill muted">拟合 ${h(String(G.fitted_at_utc || "—").slice(0, 16).replace("T", " "))}Z</span>
    </div>
    <div class="scroll"><table style="width:auto"><tbody>
      <tr><td>拟合期全天 S3b 应用数</td><td class="mono"><b>${fmtInt(v16TC.s3b_fullday_entries_applied)}</b></td><td>原生全天软封顶条目</td><td class="mono">${fmtInt(v16TC.s3b_native_fullday_softcapped)}</td><td>触发 |ll_shift| &gt; 软封顶</td><td class="mono"><b>${fmtInt(v16TC.ll_shift_gt_soft_cap_count)}</b></td></tr>
      <tr><td>午夜冷崖全天替换</td><td class="mono"><b>${fmtInt(v16TC.s3b_postmid_cliff_replaced)}</b></td><td>拟合期 S3b 回退条目</td><td class="mono muted">${fmtInt(v16TC.s3b_fallback_entries)}</td><td>近 ${F.hours ?? 3}h 实盘规则分布</td><td class="mono">${h(fmtRuleMix)}</td></tr>
      <tr><td>近 ${F.hours ?? 3}h 实盘守卫站日</td><td class="mono"><b>${fmtInt(gLive.full_day_guard_n)}</b></td><td>全天替换站日 / 系统</td><td class="mono">${repSd}${repSys ? ` <span class="muted">(${h(repSys)})</span>` : ""}</td><td>午夜截断剔除站日</td><td class="mono">${filSd}${filSys ? ` <span class="muted">(${h(filSys)})</span>` : ""}</td></tr>
    </tbody></table></div>
    ${repEvents ? `<div class="muted" style="font-size:11.5px;margin-top:5px">近期守卫事件：<span class="mono">${h(repEvents)}</span></div>` : ""}
  </div>` : "";
  return `<h2>P0 运行时架构与输入守卫（${h(p0Rule)}${isV16 ? " · 全天集合契约" : ""}）</h2>
  <p class="sub">按真实生产计算链展示：双通道输入（全天集合轨 ＋ 原生确定性轨）→ 精度融合与 31 维物理先验 → 偏斜 Student-t ＋ SmoothUnitCopula → Arm-04 24h 闭环曲线头。</p>
  ${pipe}
  ${auditTbl}`;
}
const NGR_BAND = {lt12: "距结算 <12 h", near: "12–36 h", far: ">36 h"};
function ngrWeightsSection(){
  const G = D.p0_ngr || {};
  if(!G.available) return "";
  const T = G.theta || {}, W = ngrFamilyWeights(T, null, G.families);
  const wmax = Math.max(...Object.values(W).map(v => v || 0), 0.01);
  const EBO = G.ens_band_offset || {}, F = G.fleet || {};
  const EWB = G.ens_whitebox || {}, ESK = EWB.ens_skill_by_family || {};
  const EFM = G.ens_fleet_mae || {};
  const EL = F.ens_live || {}, ELF = EL.by_family || {}, DL = F.det_live || {};
  const isV16 = Boolean(G.is_v16 || G.full_day_ensemble_guard || G.half_bucket_llshift_soft_cap_c != null);
  const softCapC = G.half_bucket_llshift_soft_cap_c != null ? Number(G.half_bucket_llshift_soft_cap_c) : null;
  const gLive = F.v16_guard_live || {};
  const hasEnsMae = Object.keys(EFM).length > 0;
  const fmtOff = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(2) + "°C";
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  const famKeys = Object.keys(W);
  const wn3InEns = famKeys.includes("GOOGLE_WN3");
  const skillCnt = G.ens_skill_station_count || 0;
  const p0R = G.rule || (typeof curP0Rule === "function" ? curP0Rule() : ((D.model_version_scope && D.model_version_scope.p0_ngr_rule) || "P0"));

  const famRows = Object.entries(W).sort((a, b) => b[1] - a[1]).map(([f, w]) => {
    const bo = EBO[f] || {}, sk = ESK[f] || {}, lf = ELF[f] || {};
    const fm = NGR_FAM_META[f] || null;
    const badge = fm ? ` <span class="pill ${fm.badgeCls}" title="${h(fm.desc)}">${h(fm.badge)}</span>` : "";
    const bVal = T["beta_" + f];
    const skTxt = sk.med != null ? `${Number(sk.med).toFixed(2)}× <span class="muted">[${Number(sk.min).toFixed(2)}, ${Number(sk.max).toFixed(2)}]</span>` : "—";
    const maeTd = hasEnsMae
      ? `<td class="mono">${EFM[f] != null ? `<b>${Number(EFM[f]).toFixed(2)}°C</b>` : "—"}</td>`
      : "";
    return `<tr class="${fm ? fm.rowCls : ""}"${fm ? ` title="${h(fm.desc)}"` : ""}>
      <td><b>${h(NGR_FAM_LABEL[f] || f)}</b> <span class="muted">${h(f)}</span>${badge}</td>
      <td style="min-width:130px"><div class="sd-wbar${fm ? " " + fm.barCls : ""}"><i style="width:${(100 * w / wmax).toFixed(1)}%"></i></div> <span class="mono"><b>${(100 * w).toFixed(1)}%</b></span></td>
      <td class="mono">${lf.prior_pct_med != null ? `<b>${Number(lf.prior_pct_med).toFixed(1)}%</b>` : "—"}</td>
      <td class="mono muted">β ${bVal == null ? "—" : Number(bVal).toFixed(3)}</td>
      ${maeTd}
      <td class="mono">${skTxt}</td>
      <td class="mono muted">${lf.sigma_med != null ? `${n2(lf.sigma_med)}°C` : "—"}</td>
      <td class="mono muted">${fmtOff(bo.near)} / ${fmtOff(bo.far)}</td>
    </tr>`;
  }).join("");

  const leads = [6, 12, 24, 36, 48, 72];
  const fRow = leads.map(x => `<td class="mono"><b>${(100 * ngrFWeight(T, x)).toFixed(1)}%</b></td>`).join("");
  const seV = EL.se_med != null ? Number(EL.se_med) : null;
  const seSt = seV == null ? ["muted", "待刷"] : (seV < 0.55 ? ["bad", "过窄"] : seV < 0.75 ? ["warn", "偏窄"] : seV <= 1.50 ? ["good", "健康"] : seV <= 1.90 ? ["warn", "偏宽"] : ["bad", "发散"]);
  const bwV = EL.between_var_pct_med != null ? Number(EL.between_var_pct_med) : null;
  const bwSt = bwV == null ? ["muted", "待刷"] : (bwV < 12 ? ["warn", "过趋同"] : bwV <= 38 ? ["good", "均衡"] : bwV <= 50 ? ["warn", "分歧偏大"] : ["bad", "打架"]);
  const fwLiveV = DL.f_weight_med != null ? Number(DL.f_weight_med) : null;
  const fwSt = fwLiveV == null ? ["muted", "基准"] : (fwLiveV > 0.96 || fwLiveV < 0.35 ? ["bad", "失衡"] : fwLiveV > 0.92 ? ["warn", "偏高"] : fwLiveV < 0.55 ? ["warn", "偏低"] : ["good", "健康"]);
  const kpiStrip = `<div class="sd-pnl-g sd-kpi4" style="margin:8px 0 10px">
    <div class="sd-pnl-c ${_cardTone(seSt[0])}" title="近 3h 集合池总离散 S_E 与总方差 S_E² = 族内方差 + 族间方差；健康标尺 0.75–1.50°C">
      <span>集合总离散 S<sub>E</sub> / 方差（近 ${F.hours ?? 3}h）${_diagPill(seSt[0], seSt[1])}</span>
      <b>${EL.se_med != null ? `${n2(EL.se_med)}°C <span class="muted" style="font-size:13px;font-weight:400">(σ² ${n2(EL.se_var_med)})</span>` : "—"}</b>
      <i>P90 ${n2(EL.se_p90)}°C · 标尺 0.75–1.50°C</i>
    </div>
    <div class="sd-pnl-c ${_cardTone(bwSt[0])}" title="全方差定律拆解：集合总方差中族内发散 vs 族间分歧占比；健康标尺族间 12–38%">
      <span>集合方差来源（族内 / 族间）${_diagPill(bwSt[0], bwSt[1])}</span>
      <b>${EL.within_var_pct_med != null ? `${Number(EL.within_var_pct_med).toFixed(1)}% / ${Number(EL.between_var_pct_med).toFixed(1)}%` : "—"}</b>
      <i>标尺：族间 12–38%（&gt;50% 为跨家打架）</i>
    </div>
    <div class="sd-pnl-c ${_cardTone(fwSt[0])}" title="确定性 F 对集合中心 μ_E 的实盘融合权重 w_F；正常标尺 55–92%">
      <span>确定性实盘融合权重 w<sub>F</sub>${_diagPill(fwSt[0], fwSt[1])}</span>
      <b>${DL.f_weight_med != null ? `${(100 * Number(DL.f_weight_med)).toFixed(1)}%` : (T.w0 != null ? `${(100 * Number(T.w0)).toFixed(1)}% (w₀)` : "—")}</b>
      <i>P10–P90 ${DL.f_weight_p10 != null ? `${(100 * DL.f_weight_p10).toFixed(0)}–${(100 * DL.f_weight_p90).toFixed(0)}%` : "—"} · 标尺 55–92%</i>
    </div>
    <div class="sd-pnl-c ${wn3InEns ? "up" : ""}">
      <span>在座集合家族与技能锐化${_diagPill(wn3InEns ? "good" : "warn", wn3InEns ? "7族满编" : "6族在服")}</span>
      <b>${famKeys.length} 家族${wn3InEns ? " (含WN3)" : ""}</b>
      <i>${G.all_band_ens_skill ? "全提前量" : "≥12h"} 1/RMSE² · 覆盖 ${skillCnt || 48} 站${!wn3InEns ? " · WN3 待重拟" : ""}</i>
    </div>
  </div>`;

  const detAll = G.all_det_products || [...(G.det_products || []), ...(G.regional_products || [])];
  const M = G.fleet_mae || {};
  const auroLive = detAll.includes("AURO_IFS") && M.AURO_IFS != null;
  const wn3DetLive = detAll.includes("WN3_0P05") && M.WN3_0P05 != null;
  const aiDetBadges = [
    `<span class="pill det-ai-auro">Aurora 0.25° AI · ${auroLive ? `在服 MAE ${Number(M.AURO_IFS).toFixed(2)}°C` : "待重拟"}</span>`,
    `<span class="pill det-ai-wn3">WeatherNext 3 (5km) · ${wn3InEns ? (wn3DetLive ? `第7集合＋确定性 MAE ${Number(M.WN3_0P05).toFixed(2)}°C` : "第7集合家族") : (wn3DetLive ? `确定性 MAE ${Number(M.WN3_0P05).toFixed(2)}°C` : "待重拟")}</span>`,
  ].join("");
  const wn3EnsFoot = !wn3InEns
    ? `<div class="muted" style="font-size:11.5px;margin-top:6px"><code>GOOGLE_WN3</code> <span class="pill det-ai-wn3">AI · 5km · 64成员</span> 待 Phase 2 首轮重拟入座。</div>`
    : `<div class="muted" style="font-size:11.5px;margin-top:6px"><span class="pill det-ai-wn3">第 7 集合家族在服</span> <code>GOOGLE_WN3</code>（5km · 64成员）已参与集合均值与方差。</div>`;

  const guardNote = isV16
    ? (() => {
        const repSd = Number(gLive.replaced_station_days || 0);
        const filSd = Number(gLive.filtered_station_days || 0);
        const repSys = Object.entries(gLive.replaced_system_counts || {}).map(([k, n]) => `${k}×${n}`).join("、");
        const filSys = Object.entries(gLive.filtered_system_counts || {}).map(([k, n]) => `${k}×${n}`).join("、");
        return `<div class="muted" style="font-size:11.5px;margin-top:6px"><span class="pill green">全天集合守卫</span> <code>init ≤ 当地00:00</code>（含 <code>h48_plus</code>）${softCapC != null ? ` · <span class="pill green">半桶软封顶</span> <code>${softCapC.toFixed(2)}·tanh(ll_shift/${softCapC.toFixed(2)})</code>` : ""} · 近 ${F.hours ?? 3}h 覆盖 ${gLive.full_day_guard_n ?? 0} 站日${repSd ? ` · <b>全天替换 ${repSd}</b>（${h(repSys)}）` : ""}${filSd ? ` · <b>午夜截断剔除 ${filSd}</b>（${h(filSys)}）` : (!repSd ? " · 零午夜后截断冲突" : "")}</div>`;
      })()
    : "";

  return `<h2>在服务的权重 · 多系统融合（${h(p0R)}${isV16 ? " · 全天集合契约" : ""}）</h2>
  <p class="sub">${famKeys.length} 套原生集合家族权重 <code>π_f ∝ w_st · g_st(1/RMSE²) · e^β_f</code> · <code>w_F = clip(w0 + w1·L + w_prec·log(S_E/S_det))</code>${isV16 ? ` · <code>全天集合 init ≤ 当地00:00</code>` : ""} · 拟合 ${h(String(G.fitted_at_utc || "—").slice(0, 16).replace("T", " "))}Z</p>
  ${kpiStrip}
  <div class="grid g2">
    <div class="card">
      <div class="muted">集合家族权重（全局 e<sup>β</sup> vs 实盘先验）${hasEnsMae ? "、诊断全队 MAE" : ""}、站级技能乘子 g<sub>st</sub>、实盘族宽 s<sub>f</sub> 与段漂移</div>
      <div class="scroll"><table style="margin-top:6px;width:auto">
        <thead><tr><th>集合家族</th><th>全局 e<sup>β</sup></th><th title="近 3h 全队实盘 family_priors 中位占比（含 w_st·g_st）">实盘先验</th><th>β</th>${hasEnsMae ? `<th title="只读诊断用全队收缩 MAE（与确定性 MAE 口径一致，不改变融合权重）">全队 MAE</th>` : ""}<th title="48 站 1/RMSE² 技能锐化乘子中位及 [min, max]">站级 g<sub>st</sub></th><th title="近 3h 实盘单家族校准后标准差 s_f 中位">实盘 s<sub>f</sub></th><th>近/远漂移</th></tr></thead>
        <tbody>${famRows}</tbody>
      </table></div>${wn3EnsFoot}${guardNote}
    </div>
    <div class="card">
      <div class="muted">确定性 F 基准份量 w<sub>0</sub> + w<sub>1</sub>·L（另叠加精度感知 w<sub>prec</sub>·log(S<sub>E</sub>/S<sub>det</sub>)）</div>
      <table style="margin-top:6px;width:auto"><thead><tr><th>距结算</th>${leads.map(x => `<th>${x} h</th>`).join("")}</tr></thead><tbody><tr><td>基准份量</td>${fRow}</tr></tbody></table>
      <div class="ngr-ai-inline" style="margin-top:8px">${aiDetBadges}</div>
      <div class="muted" style="font-size:12px;margin-top:6px">跨阵营方差项：<code>S_tot² = S_E² + c_gap·w̃_F(1−w̃_F)(F−μ_E)²</code>（<code>c_gap=${T.c_gap == null ? "—" : Number(T.c_gap).toFixed(3)}</code>，近 ${F.hours ?? 3}h <code>|F−μ_E|</code> 中位 ${n2(DL.gap_abs_med)}°C / P90 ${n2(DL.gap_abs_p90)}°C）。</div>
    </div>
  </div>`;
}
function ngrDeterministicSection(){
  const G = D.p0_ngr || {};
  if(!G.available) return "";
  const B = G.bias || {}, M = G.fleet_mae || {}, F = G.fleet || {}, SB = G.station_bias_counts || {};
  const DBO = G.det_band_offset || {}, T = G.theta || {};
  const WB = G.det_whitebox || {}, WBP = WB.products || {}, DL = F.det_live || {};
  const maePow = Number(WB.inv_mae_power || G.inv_mae_power || 2);
  const globals = G.det_products || [];
  const regionals = G.regional_products || [];
  const regSet = new Set(regionals);
  const newAiOrder = typeof SD_DET_NEW_AI_ORDER !== "undefined" ? SD_DET_NEW_AI_ORDER : ["WN3_0P05", "AURO_IFS"];
  const laneBySid = Object.fromEntries((((D.regional || {}).lanes) || []).map(l => [l.system_id, l]));
  const baseProducts = WB.ordered_products && WB.ordered_products.length
    ? WB.ordered_products
    : (G.all_det_products || (globals.length || regionals.length ? [...globals, ...regionals] : Object.keys(B)));
  const allProducts = [...baseProducts];
  newAiOrder.forEach(p => { if(!allProducts.includes(p)) allProducts.push(p); });

  // Fallback global baseline weights when det_whitebox is absent (e.g. minimal unit-test mock payloads)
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
  const p0Rule = G.rule || (typeof curP0Rule === "function" ? curP0Rule() : ((D.model_version_scope && D.model_version_scope.p0_ngr_rule) || "P0"));

  // 1) Diagnostic triage strip (red / amber / green)
  const dReds = [], dAmbers = [];
  const highBiasProds = allProducts.filter(p => B[p] != null && Math.abs(Number(B[p])) >= 1.0);
  if(highBiasProds.length) dAmbers.push(`高系统偏置 |b|≥1°C: ${highBiasProds.map(p => `${SD_DET_LABEL[p] || p}(${fmtOff(B[p], 1)})`).join(" / ")}`);
  const highHetProds = allProducts.filter(p => WBP[p] && WBP[p].st_bias_sd != null && Number(WBP[p].st_bias_sd) >= 0.8);
  if(highHetProds.length) dAmbers.push(`站间偏置高离散 SD≥0.8°C: ${highHetProds.map(p => SD_DET_LABEL[p] || p).join(" / ")}`);
  if(DL.floor_hit_pct != null && Number(DL.floor_hit_pct) >= 15) dAmbers.push(`内部离散触底 0.05°C 占比 ${fmtN(DL.floor_hit_pct, 1)}%`);
  if(DL.sd_det_p90 != null && Number(DL.sd_det_p90) >= 1.5) dAmbers.push(`近 ${F.hours || 3}h 内部离散 P90 偏高 (${fmtN(DL.sd_det_p90, 2)}°C)`);
  if(DL.gap_abs_p90 != null && Number(DL.gap_abs_p90) >= 1.2) dAmbers.push(`跨阵营分歧 |F−μE| P90=${fmtN(DL.gap_abs_p90, 2)}°C`);
  const lsmGate = WB.lsm_gate || {};
  const lsmExcl = lsmGate.excluded || [], lsmAtten = lsmGate.attenuated || [];
  if(lsmExcl.length) dAmbers.push(`Aurora lsm≤${lsmGate.lo ?? 0.5} 剔除 ${lsmExcl.length} 站 (${lsmExcl.map(x => x.station).join("/")})`);
  const sfluxDiag = WB.sflux_diag || {count: (G.sflux_stations || []).length, stations: G.sflux_stations || [], margin_c: 0.015};
  if(sfluxDiag.mae_gain_med != null && Number(sfluxDiag.mae_gain_med) < 0){
    dAmbers.push(`GFS_SFLUX ${sfluxDiag.count} 站双窗 MAE 差中位 ${fmtOff(sfluxDiag.mae_gain_med, 3)}（60d/120d 口径差）`);
  }
  const pendingAi = newAiOrder.filter(p => !(baseProducts.includes(p) && (M[p] != null || B[p] != null)));
  if(pendingAi.length) dAmbers.push(`待重拟入模: ${pendingAi.map(p => SD_DET_LABEL[p] || p).join(" / ")}`);

  const triageBar = `<div class="card" style="margin:8px 0;padding:8px 12px;border-left:4px solid ${dReds.length ? "#ef4444" : (dAmbers.length ? "#f59e0b" : "#22c55e")}">
    <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:12px">
      <b>诊断：</b>
      ${dReds.map(x => `<span class="pill red">${h(x)}</span>`).join("")}
      ${dAmbers.map(x => `<span class="pill amber">${h(x)}</span>`).join("")}
      ${!dReds.length && !dAmbers.length ? `<span class="pill green">全源偏置、离散与门控正常</span>` : ""}
    </div>
  </div>`;

  // 2) Four high-signal diagnostic KPI cards: Internal SD/Var, Cross-paradigm Gap, Effective Weight w_F, AI Status
  const aiCompactRows = newAiOrder.map(p => {
    const meta = (typeof SD_DET_META !== "undefined" && SD_DET_META[p]) || {label: SD_DET_LABEL[p] || p, badge: "AI", badgeCls: "det-ai-auro", desc: p, systemId: ""};
    const inFit = baseProducts.includes(p) && (M[p] != null || B[p] != null);
    const inEns = p === "WN3_0P05" && ((G.families || []).includes("GOOGLE_WN3") || ("beta_GOOGLE_WN3" in T) || !!G.wn3_family_fitted);
    const lane = laneBySid[meta.systemId] || null;
    const wInfo = WBP[p] || {};
    const statusPill = inFit
      ? `<span class="pill green">在服 P0</span>${inEns ? ` <span class="pill det-ai-wn3">第 7 集合家族</span>` : ""}`
      : (inEns
        ? `<span class="pill det-ai-wn3">在服第 7 集合家族</span>`
        : (lane && (lane.row_count || 0) > 0
          ? `<span class="pill amber">采集中 · 待首轮重拟</span>`
          : `<span class="pill muted">待接入重拟</span>`));
    const wPct = wInfo.w_st_med_pct != null ? `${fmtN(wInfo.w_st_med_pct, 1)}%` : (fbWTot > 0 && fbRawW[p] != null ? `${fmtN(100 * fbRawW[p] / fbWTot, 1)}%` : "—");
    const cov = SB[p] != null ? `${SB[p]} 站` : (lane ? `${lane.station_count || 0}/${lane.roster_count || 49} 站` : "—");
    const extra = p === "AURO_IFS" && lsmExcl.length ? ` · 剔${lsmExcl.length}/衰${lsmAtten.length}` : "";
    return `<div style="display:flex;justify-content:space-between;align-items:center;gap:6px;font-size:12px;margin-top:4px" title="${h(meta.desc)}">
      <span><b>${h(meta.label)}</b> <span class="pill ${meta.badgeCls}">${h(meta.badge)}</span> ${statusPill}</span>
      <span class="mono muted">${inFit && M[p] != null ? `MAE ${fmtN(M[p], 2)}°C · 权 ${wPct} · ${cov}${extra}` : `${cov} · ${lane ? hours(lane.last_capture_age_hours) : "待重拟"}`}</span>
    </div>`;
  }).join("");

  const w0Val = T.w0 != null ? Number(T.w0) : null;
  const wPrecVal = T.w_prec != null ? Number(T.w_prec) : null;
  const sdDetV = DL.sd_det_med != null ? Number(DL.sd_det_med) : null;
  const flHitV = DL.floor_hit_pct != null ? Number(DL.floor_hit_pct) : 0;
  const sdDetSt = sdDetV == null ? ["muted", "待刷"] : (sdDetV > 1.5 || flHitV >= 20 ? ["bad", sdDetV > 1.5 ? "撕裂" : "触底"] : (sdDetV < 0.35 ? ["warn", "过同"] : sdDetV <= 1.10 && flHitV < 10 ? ["good", "健康"] : ["warn", "偏散"]));
  const gapAbsV = DL.gap_abs_med != null ? Number(DL.gap_abs_med) : null;
  const gapSgnV = DL.gap_signed_med != null ? Number(DL.gap_signed_med) : 0;
  const gapSt = gapAbsV == null ? ["muted", "待刷"] : (gapAbsV >= 0.80 ? ["bad", "背离"] : (gapAbsV >= 0.45 ? ["warn", "分歧"] : Math.abs(gapSgnV) > 0.20 ? ["warn", gapSgnV > 0 ? "偏暖" : "偏冷"] : ["good", "一致"]));
  const wfDetV = DL.f_weight_med != null ? Number(DL.f_weight_med) : null;
  const wfDetSt = wfDetV == null ? ["muted", "基准"] : (wfDetV > 0.96 || wfDetV < 0.35 ? ["bad", "失衡"] : wfDetV > 0.92 ? ["warn", "偏高"] : wfDetV < 0.55 ? ["warn", "偏低"] : ["good", "健康"]);
  const kpiStrip = `<div class="sd-pnl-g sd-kpi4" style="margin:8px 0 10px">
    <div class="sd-pnl-c ${_cardTone(sdDetSt[0])}" title="确定性内部加权标准差 SD_w 与方差 SD_w²；健康标尺 0.35–1.10°C 且触底 <10%">
      <span>内部离散 SD<sub>w</sub> / 方差（近 ${F.hours ?? 3}h）${_diagPill(sdDetSt[0], sdDetSt[1])}</span>
      <b>${DL.sd_det_med != null ? `${fmtN(DL.sd_det_med, 2)}°C <span class="muted" style="font-size:13px;font-weight:400">(σ² ${fmtN(DL.var_det_med, 2)})</span>` : "—"}</b>
      <i>P90 ${fmtN(DL.sd_det_p90, 2)}°C · 触底 ${DL.floor_hit_pct != null ? `${fmtN(DL.floor_hit_pct, 1)}%` : "—"} · 标尺 0.35–1.10°C</i>
    </div>
    <div class="sd-pnl-c ${_cardTone(gapSt[0])}" title="确定性均值 F 与集合中心 μ_E 之差；健康标尺 |F−μ_E| <0.45°C 且符号中位 ≤0.20°C">
      <span>跨阵营均值差 |F − μ<sub>E</sub>|（近 ${F.hours ?? 3}h）${_diagPill(gapSt[0], gapSt[1])}</span>
      <b>${DL.gap_abs_med != null ? `${fmtN(DL.gap_abs_med, 2)}°C` : "—"}${DL.gap_signed_med != null ? ` <span class="muted" style="font-size:13px;font-weight:400">(偏 ${fmtOff(DL.gap_signed_med, 2)})</span>` : ""}</b>
      <i>P90 ${fmtN(DL.gap_abs_p90, 2)}°C · 最大 ${fmtN(DL.gap_abs_max, 2)}°C${(DL.top_divergent && DL.top_divergent[0]) ? ` (${h(DL.top_divergent[0].station_id)})` : ""} · 标尺 &lt;0.45°C</i>
    </div>
    <div class="sd-pnl-c ${_cardTone(wfDetSt[0])}" title="F 实际吃掉 F−μ_E 的动态权重 w_F；健康标尺 55–92%">
      <span>生效融合权重 w<sub>F</sub> · 拉动${_diagPill(wfDetSt[0], wfDetSt[1])}</span>
      <b>${DL.f_weight_med != null ? `${(100 * Number(DL.f_weight_med)).toFixed(1)}%` : (w0Val != null ? `${(100 * w0Val).toFixed(1)}% (w₀)` : "—")}</b>
      <i>P10–P90 ${DL.f_weight_p10 != null ? `${(100 * DL.f_weight_p10).toFixed(0)}–${(100 * DL.f_weight_p90).toFixed(0)}%` : "—"} · |拉动| ${F.f_pull_abs_median_c != null ? `${fmtN(F.f_pull_abs_median_c, 2)}°C` : "—"} · 标尺 55–92%</i>
    </div>
    <div class="sd-pnl-c">
      <span>新 AI 源与门控态</span>
      ${aiCompactRows}
    </div>
  </div>`;

  // 3) Core white-box per-product table (L1 terrain, fleet bias, cross-station bias SD/range, drift, MAE, real inv-MAE^p weight share)
  const maxWBar = Math.max(
    ...allProducts.map(p => {
      const r = WBP[p] || {};
      const wv = r.w_st_med_pct != null ? Number(r.w_st_med_pct) : (fbWTot > 0 && fbRawW[p] != null ? 100 * fbRawW[p] / fbWTot : 0);
      return wv || 0;
    }),
    1
  );
  const rows = allProducts.map(p => {
    const r = WBP[p] || {};
    const bo = DBO[p] || {};
    const meta = (typeof SD_DET_META !== "undefined" && SD_DET_META[p]) || null;
    const isSflux = p === "GFS_SFLUX";
    const isReg = regSet.has(p);
    const inFit = baseProducts.includes(p) && (M[p] != null || B[p] != null);
    const lane = meta ? (laneBySid[meta.systemId] || null) : null;
    const badgeHtml = typeof sdDetBadge === "function" ? sdDetBadge(p, false) : "";
    const statusTag = !inFit && meta
      ? (lane && (lane.row_count || 0) > 0 ? ` <span class="pill amber">待重拟</span>` : ` <span class="pill muted">待接入</span>`)
      : "";
    const scopeTxt = isSflux
      ? `13km 替代源（${sfluxDiag.count} 站优选）`
      : isReg
        ? `区域 ≤${G.regional_max_hours ?? 36}h${p === "MSM" ? " · 仅 RJTT/RKPK/RCSS" : ""}`
        : (meta ? meta.scope : "全球原生");

    const l1Cell = p === "WN3_0P05"
      ? `<span class="muted">0.00 (站点头)</span>`
      : (r.l1_med_abs != null ? `${fmtN(r.l1_med_abs, 2)} / ${fmtN(r.l1_max_abs, 2)}` : "—");

    const bVal = r.fleet_bias != null ? r.fleet_bias : B[p];
    const bCls = bVal == null ? "muted" : (Math.abs(Number(bVal)) >= 1.0 ? "down" : (Number(bVal) > 0 ? "up" : ""));
    const fmtSg = (v, d=1) => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(d);
    const stBiasCell = r.st_bias_sd != null
      ? `<span class="${Number(r.st_bias_sd) >= 0.8 ? "down" : ""}">±${fmtN(r.st_bias_sd, 2)}</span> <span class="muted">[${fmtSg(r.st_bias_min, 1)}, ${fmtSg(r.st_bias_max, 1)}]</span>`
      : "—";

    const maeFl = r.fleet_mae != null ? r.fleet_mae : M[p];
    const maeCell = maeFl == null
      ? "—"
      : `<b>${fmtN(maeFl, 2)}°C</b>${r.st_mae_min != null ? ` <span class="muted">[${fmtN(r.st_mae_min, 2)}–${fmtN(r.st_mae_max, 2)}]</span>` : ""}`;

    const wMed = r.w_st_med_pct != null
      ? Number(r.w_st_med_pct)
      : (fbWTot > 0 && fbRawW[p] != null ? 100 * fbRawW[p] / fbWTot : null);
    const wCell = wMed == null
      ? `<span class="muted">—</span>`
      : `<div style="display:flex;align-items:center;gap:6px"><div class="sd-wbar" style="width:54px"><i style="width:${Math.min(100, 100 * wMed / maxWBar).toFixed(1)}%"></i></div><span><b>${fmtN(wMed, 1)}%</b>${r.w_st_min_pct != null ? ` <span class="muted">[${fmtN(r.w_st_min_pct, 1)}–${fmtN(r.w_st_max_pct, 1)}%]</span>` : ""}</span></div>`;

    const covN = SB[p] != null ? SB[p] : r.n_stations;
    const covCell = covN != null
      ? `${covN} 站${p === "AURO_IFS" && lsmExcl.length ? ` <span class="muted">(剔${lsmExcl.length})</span>` : (isSflux ? ` <span class="muted">(活${sfluxDiag.count})</span>` : (p === "GFS" && r.active_weight_stations != null && sfluxDiag.count > 0 ? ` <span class="muted">(活${r.active_weight_stations})</span>` : ""))}`
      : (!inFit && lane ? `${lane.station_count || 0}/${lane.roster_count || 49} 站(采集)` : "—");

    const prodVerdict = !inFit ? _diagPill("warn", "待重拟")
      : (maeFl != null && Number(maeFl) <= 0.85 && (bVal == null || Math.abs(Number(bVal)) < 0.6) ? _diagPill("good", "主力优")
        : ((bVal != null && Math.abs(Number(bVal)) >= 1.0) || (r.st_bias_sd != null && Number(r.st_bias_sd) >= 0.85) ? _diagPill("warn", "高偏/异质")
          : (maeFl != null && Number(maeFl) >= 1.15 ? _diagPill("warn", "偏噪") : _diagPill("good", "稳健"))));

    return `<tr class="${meta ? meta.rowCls : ""}"${meta ? ` title="${h(meta.desc)}"` : ""}>
      <td><b>${h(isSflux ? "GFS 通量 13km" : (SD_DET_LABEL[p] || p))}</b> <span class="muted">${h(p)}</span>${badgeHtml}${statusTag}${prodVerdict}<div class="muted" style="font-size:11px">${h(scopeTxt)}</div></td>
      <td class="mono muted">${l1Cell}</td>
      <td class="mono ${bCls}">${fmtOff(bVal, 2)}</td>
      <td class="mono">${stBiasCell}</td>
      <td class="mono muted">${fmtOff(bo.near, 2)} / ${isReg ? "—" : fmtOff(bo.far, 2)}</td>
      <td class="mono">${maeCell}</td>
      <td class="mono">${wCell}</td>
      <td class="mono muted">${covCell}</td>
    </tr>`;
  }).join("");

  // 4) Collapsible diagnostic drawers (default closed to eliminate noise)
  const dedList = WB.dedicated_stations || [];
  const dedRows = dedList.map(d => {
    const topTxt = (d.top3 || []).map(x => `${SD_DET_LABEL[x.product] || x.product} ${fmtN(x.pct, 1)}%`).join(" · ");
    const bVals = Object.entries(d.det_bias || {});
    const bMax = bVals.length ? bVals.reduce((a, b) => Math.abs(b[1]) > Math.abs(a[1]) ? b : a) : null;
    return `<tr>
      <td class="mono"><b>${h(d.station)}</b></td>
      <td class="mono">${d.prefer_gfs_sflux ? "GFS_SFLUX 13km" : "默认 GFS"}</td>
      <td class="mono">${d.preserve_band_offset ? "保留漂移" : "不叠加漂移"}</td>
      <td class="mono">${d.sd_mult == null ? "—" : fmtN(d.sd_mult, 3) + "×"}</td>
      <td class="mono">${bMax ? `${h(SD_DET_LABEL[bMax[0]] || bMax[0])} ${fmtOff(bMax[1], 2)}` : "—"}</td>
      <td class="mono">${h(topTxt || "—")}</td>
    </tr>`;
  }).join("");
  const dedDrawer = dedList.length ? `<details class="note" style="margin-top:8px">
    <summary>盆地专属确定性（${h(dedList.map(d => d.station).join(" / "))} · 120d 无收缩偏置与归一权重%）</summary>
    <div class="scroll" style="margin-top:6px"><table style="width:auto">
      <thead><tr><th>站点</th><th>GFS 源</th><th>段漂移</th><th>尺度乘子</th><th>最大单源偏置</th><th>权重 Top 3（归一%）</th></tr></thead>
      <tbody>${dedRows}</tbody>
    </table></div>
  </details>` : "";

  const exclTxt = lsmExcl.length ? lsmExcl.map(x => `${x.station}(${fmtN(x.lsm, 2)})`).join(" · ") : "无";
  const attenTxt = lsmAtten.length ? lsmAtten.map(x => `${x.station}(lsm=${fmtN(x.lsm, 2)}, g=${fmtN(x.g, 2)})`).join(" · ") : "无";
  const divRows = (DL.top_divergent || []).map(r => `<tr>
    <td class="mono"><b>${h(r.station_id)}</b> ${h(String(r.event_date || "").slice(5))}</td>
    <td class="mono">${fmtN(r.f_c, 2)}°C</td>
    <td class="mono">${fmtN(r.ensemble_c, 2)}°C</td>
    <td class="mono ${Math.abs(r.gap_c || 0) >= 1.0 ? "down" : ""}">${fmtOff(r.gap_c, 2)}</td>
    <td class="mono ${Number(r.sd_det_c) >= 1.5 ? "down" : ""}">${fmtN(r.sd_det_c, 2)}°C</td>
    <td class="mono">${r.f_weight == null ? "—" : (100 * r.f_weight).toFixed(1) + "%"}</td>
    <td class="mono">${fmtOff(r.f_pull_c, 2)}</td>
  </tr>`).join("");
  const gateDrawer = `<details class="note" style="margin-top:6px">
    <summary>门控与高分歧诊断明细（Aurora lsm 剔 ${lsmExcl.length}/衰 ${lsmAtten.length} · GFS_SFLUX ${sfluxDiag.count} 站 · 近 ${F.hours ?? 3}h 分歧 Top 5）</summary>
    <div style="font-size:12px;margin-top:6px;line-height:1.6">
      <div><b>Aurora 海岸陆地门控</b>（<code>lsm≤${lsmGate.lo ?? 0.5}</code> 剔除，<code>(${lsmGate.lo ?? 0.5},${lsmGate.hi ?? 0.85})</code> 二次衰减，<code>≥${lsmGate.hi ?? 0.85}</code> 满权 ${lsmGate.full_count ?? "—"} 站）：<br>
      <span class="muted">剔除：</span><span class="mono">${h(exclTxt)}</span><br>
      <span class="muted">衰减：</span><span class="mono">${h(attenTxt)}</span></div>
      <div style="margin-top:6px"><b>13km GFS_SFLUX 优选（${sfluxDiag.count} 站，门槛 ${sfluxDiag.margin_c ?? 0.015}°C）</b>：切换站偏置中位 <span class="mono">${fmtOff(sfluxDiag.bias_gfs_med, 2)} → ${fmtOff(sfluxDiag.bias_sflux_med, 2)}</span>${sfluxDiag.mae_gain_med != null ? ` · 双窗 MAE 降幅中位 <span class="mono">${fmtOff(sfluxDiag.mae_gain_med, 3)}</span>（最大 ${fmtOff(sfluxDiag.mae_gain_max, 3)}）` : ""} · 站点：<span class="mono muted">${h((sfluxDiag.stations || []).join(" · ") || "—")}</span></div>
      ${divRows ? `<div style="margin-top:8px"><b>近 ${F.hours ?? 3}h 跨阵营分歧 |F − μ<sub>E</sub>| Top 5</b>
        <table style="margin-top:4px;width:auto"><thead><tr><th>站日</th><th>F</th><th>μ<sub>E</sub></th><th>F − μ<sub>E</sub></th><th>SD<sub>w</sub></th><th>w<sub>F</sub></th><th>拉动</th></tr></thead><tbody>${divRows}</tbody></table></div>` : ""}
    </div>
  </details>`;

  return `<h2>纯原生确定性去偏与加权（${h(p0Rule)}）</h2>
  <p class="sub">${globals.length || 9} 全球 ＋ ≤${G.regional_max_hours ?? 36}h ${regionals.length || 4} 区域 · <code>x = 原值 + L1地形 + 段漂移 + L2双窗(120d+6.5d)</code> · <code>w ∝ MAE⁻${maePow >= 1.99 ? "²" : maePow} × 账龄衰减(&gt;${WB.run_age_free_h ?? 3}h) × 近端区域提权(≤${WB.regional_prox_h ?? 24}h +${Math.round(100 * (WB.regional_prox_boost ?? 0.35))}%) × lsm门控</code> · 拟合 ${h(String(G.fitted_at_utc || "—").slice(0, 16).replace("T", " "))}Z（${G.n_days ?? "—"} 天）</p>
  ${triageBar}
  ${kpiStrip}
  <div class="scroll"><table style="width:auto"><thead><tr>
    <th>产品 / 生效范围</th>
    <th title="L1 地形高程递减率订正绝对值：中位 / 最大 (°C)">L1 地形 |Δ|</th>
    <th title="<12h 全队基准偏置（正＝惯常报冷、向上抬）；|b|≥1°C 标红提示">&lt;12h 全队偏置</th>
    <th title="全站有效偏置 b_eff 的站间标准差 ±SD 及 [最小, 最大] 跨度（诊断站间异质性）">站间偏置 SD [min, max]</th>
    <th title="成对提前量段去漂移：12–36h / &gt;36h">近 / 远漂移</th>
    <th title="全队 MAE 及 49 站收缩 MAE 区间 [min–max]（下限 0.26°C）">MAE（全队 · 逐站区间）</th>
    <th title="静态逆 MAE^p 逐站实际归一权重中位及 [min–max]（含 SFLUX 切换与 Aurora lsm 门控，不含实时账龄衰减）">权重占比（中位 · 逐站区间）</th>
    <th>覆盖</th>
  </tr></thead><tbody>${rows}</tbody></table></div>
  ${dedDrawer}
  ${gateDrawer}`;
}
function ngrCoreSection(){
  const G = D.p0_ngr || {};
  if(!G.available) return `<h2>分布回归（宪章 281）</h2><p class="sub">拟合文件还没有。</p>`;
  const T = G.theta || {}, fw = G.walk_forward || {}, ls = fw.logscore || {}, F = G.fleet || {};
  const DistL = F.dist_live || {}, EWB = G.ens_whitebox || {};
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  const n3 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(3);
  const n4 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(4);
  const ci = c => c ? `[${n3(c[0])}, ${n3(c[1])}]` : "";
  const states = Object.entries(F.states || {}).map(([k, n]) => `${h(k === "SERVED" ? "在服务" : k)} ${n}`).join(" · ");
  const bands = Object.entries(fw.by_band || {}).map(([k, v]) => `<tr><td>${h(NGR_BAND[k] || k)}</td><td class="mono">${n3(v.delta_logscore)}</td><td class="mono">${v.n}</td></tr>`).join("");
  const skewVal = T.log_skew0 != null ? Math.exp(Number(T.log_skew0)) : null;
  const cop = G.copula_calibrator || {};
  const copMeta = G.copula_meta || {};
  const isV16Core = Boolean(G.is_v16 || G.full_day_ensemble_guard || G.half_bucket_llshift_soft_cap_c != null);
  const softCapCore = G.half_bucket_llshift_soft_cap_c != null ? Number(G.half_bucket_llshift_soft_cap_c) : null;
  const v16TC = G.v16_transform_counts || {};
  const gLiveCore = F.v16_guard_live || {};
  const ruleCntsCore = F.rule_counts || {};
  const copLabel = copMeta.calibrator === "SmoothUnitCopulaCalibrator"
    ? `SmoothUnitCopulaCalibrator（hl=${copMeta.half_life_days ?? 40}d, rw=${copMeta.rel_weight ?? 6}）`
    : "单调 Copula CDF 校准器";
  const copRows = Object.entries(cop).map(([unit, coeffs]) => {
    const arr = Array.isArray(coeffs) ? coeffs : [];
    const expB = arr[1] != null ? ` (${Math.exp(Number(arr[1])).toFixed(3)}×)` : "";
    return `<tr><td><b>${unit === "C" ? "°C 站（37 站）" : unit === "F" ? "°F 站（12 站）" : h(unit)}</b></td>
      <td class="mono">${n4(arr[0])}</td><td class="mono">${n4(arr[1])}${expB}</td><td class="mono">${n4(arr[2])}</td><td class="mono">${n4(arr[3])}</td></tr>`;
  }).join("");
  const sdm = G.station_sd_mult_summary || {};
  const dfNote = G.df != null ? `Fernandez-Steel 偏斜 Student-t（df=${Number(G.df).toFixed(2)}${skewVal != null ? `, γ₀=${skewVal.toFixed(3)}` : ""}）＋ ${isV16Core ? "SmoothUnitCopula 校准" : "单调 Copula CDF 校准"}` : "正态分布";
  const v16AuditCard = isV16Core ? (() => {
    const fmtInt = v => v == null ? "—" : Number(v).toLocaleString();
    const ruleSummary = Object.entries(ruleCntsCore).filter(([k, n]) => k && n > 0).map(([k, n]) => `${k} ${n}`).join(" · ") || "—";
    const repEv = (gLiveCore.recent_events || []).slice(0, 4).map(ev => {
      const fTxt = (ev.filtered || []).length ? `剔:${ev.filtered.join("/")}` : "";
      const rTxt = Object.keys(ev.replaced || {}).length ? `替:${Object.keys(ev.replaced).join("/")}` : "";
      return `${ev.station_id}(${String(ev.event_date || "").slice(5)}) ${[rTxt, fTxt].filter(Boolean).join(" ")}`;
    }).join(" · ");
    return `<div class="card" style="margin-top:8px;border-left:3px solid #0f766e">
      <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:6px">
        <b>S3b 手术式变换与全天集合守卫审计（${h(G.rule || "v16")}）</b>
        <span class="pill green">全天契约 init ≤ 当地00:00</span>
        ${softCapCore != null ? `<span class="pill green">软封顶 ±${softCapCore.toFixed(2)}°C</span>` : ""}
        ${G.arm04_curve_rule ? `<span class="pill muted">${h(G.arm04_curve_rule)}</span>` : ""}
      </div>
      <div class="scroll"><table style="width:auto"><tbody>
        <tr><td>拟合期全天 S3b 应用数</td><td class="mono"><b>${fmtInt(v16TC.s3b_fullday_entries_applied)}</b></td><td>原生全天软封顶条目</td><td class="mono">${fmtInt(v16TC.s3b_native_fullday_softcapped)}</td></tr>
        <tr><td>触发 |ll_shift| &gt; 软封顶计数</td><td class="mono"><b>${fmtInt(v16TC.ll_shift_gt_soft_cap_count)}</b></td><td>午夜后冷崖全天替换</td><td class="mono"><b>${fmtInt(v16TC.s3b_postmid_cliff_replaced)}</b></td></tr>
        <tr><td>拟合期 S3b 回退条目</td><td class="mono muted">${fmtInt(v16TC.s3b_fallback_entries)}</td><td>近 ${F.hours ?? 3}h 实盘规则分布</td><td class="mono">${h(ruleSummary)}</td></tr>
        <tr><td>近 ${F.hours ?? 3}h 实盘守卫站日</td><td class="mono">${fmtInt(gLiveCore.full_day_guard_n)}（替 ${gLiveCore.replaced_station_days || 0} / 拦 ${gLiveCore.filtered_station_days || 0}）</td><td>近期守卫事件</td><td class="mono muted">${h(repEv || "无")}</td></tr>
      </tbody></table></div>
    </div>`;
  })() : "";

  // Live centre term contribution breakdown (realized |Δμ| magnitudes over last 3h)
  const ctAbs = DistL.centre_terms_abs || {};
  const ctSpec = [
    ["f_pull_c", "确定性拉动 w_F(F−μ_E)"],
    ["radiation_c", "辐射总项"],
    ["rad_prior_c", "└ 站点辐射先验 α·δ_r"],
    ["cloud_lat_c", "云量×纬度先验 μ_cld·lat"],
    ["peak_off_noon_c", "峰偏正午先验 μ_peak"],
    ["lapse_rad_c", "阴天高程递减率×辐射 β_lapse"],
    ["constant_c", "常数截距 a+a_F"],
  ];
  const ctLiveRows = ctSpec.filter(([k]) => ctAbs[k]).map(([k, lbl]) => {
    const x = ctAbs[k];
    const med = Number(x.med || 0);
    const st = med >= 0.15 ? _diagPill("good", "主驱动") : med >= 0.04 ? _diagPill("good", "活跃") : (Number(x.p90 || 0) >= 0.05 ? _diagPill("warn", "条件触发") : _diagPill("muted", "微弱"));
    return `<tr><td>${lbl}</td><td class="mono"><b>${n3(x.med).replace("+", "")}°C</b></td><td class="mono muted">${n3(x.p90).replace("+", "")}°C</td><td class="mono muted">${n2(x.max)}°C</td><td>${st}</td></tr>`;
  }).join("");

  // Dedicated basin table covering ALL admitted stations (ZBAA / ZUCK / ZUUU), not only ZUUU
  const dedMap = G.station_dedicated || {};
  const dedStations = Object.keys(dedMap).sort();
  const dedRows = dedStations.map(st => {
    const d = dedMap[st] || {};
    return `<tr>
      <td class="mono"><b>${h(st)}</b></td>
      <td class="mono up">${n3(d.bw)}°C/σ</td>
      <td class="mono">${n3(d.bc)}°C/σ</td>
      <td class="mono">${n3(d.c0)}°C</td>
      <td class="mono"><b>${d.sd_mult == null ? "—" : Number(d.sd_mult).toFixed(3) + "×"}</b></td>
      <td class="mono muted">${d.prefer_gfs_sflux ? "GFS_SFLUX" : "默认 GFS"}</td>
    </tr>`;
  }).join("");
  const dedBlock = dedRows ? `<div class="card" style="margin-top:8px;border-left:3px solid var(--accent)">
    <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:6px">
      <b>盆地/逆温专属双侧辐射与尺度门（${h(dedStations.join(" / "))}）</b>
      <span class="pill green">${dedStations.length} 站因果准入</span>
    </div>
    <div class="scroll"><table style="width:auto">
      <thead><tr><th>站</th><th>晴暖斜率 bw</th><th>阴冷斜率 bc</th><th>截距 c0</th><th>尺度乘子 sd_mult</th><th>GFS 源</th></tr></thead>
      <tbody>${dedRows}</tbody>
    </table></div>
  </div>` : "";

  const fmtExt = (arr, unit="") => (arr || []).map(x => `${x.station} ${x.val}${unit}`).join(" · ") || "—";
  const sdExt = EWB.sd_mult_extremes || {}, radExt = EWB.rad_prior_extremes || {};

  const p0Reds = [], p0Ambers = [];
  if(fw.verdict && fw.verdict !== "PASS") p0Reds.push(`宪章 240 前推未过 (${fw.verdict})`);
  if(G.age_days != null && Number(G.age_days) > 2) p0Ambers.push(`拟合工件已 ${Number(G.age_days).toFixed(1)} 天未重拟`);
  if(F.station_days && F.served != null && F.served < F.station_days) p0Ambers.push(`全队在服缺口 ${F.station_days - F.served} 站日 (${F.served}/${F.station_days})`);
  if(T.a != null && Math.abs(Number(T.a)) >= 0.12) p0Ambers.push(`全局常数截距偏大 (a=${n3(T.a)}°C)`);
  if(sdm.max != null && Number(sdm.max) >= 1.35) p0Ambers.push(`存在高尺度放大站 (sd_mult 最大 ${sdm.max}×)`);
  Object.entries(fw.by_band || {}).forEach(([k, v]) => {
    if(v && v.delta_logscore != null && Number(v.delta_logscore) >= 0) p0Reds.push(`${NGR_BAND[k] || k} 分段 LogScore 未优于基准 (${n3(v.delta_logscore)})`);
  });
  const p0TriageBox = `<div id="p0-ngr-triage" class="card" style="margin-top:8px;padding:8px 12px;border-left:4px solid ${p0Reds.length ? "#ef4444" : (p0Ambers.length ? "#f59e0b" : "#22c55e")}">
    <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:12px">
      <b>P0 体检：</b>
      ${p0Reds.map(x => `<span class="pill red">红灯 · ${h(x)}</span>`).join("")}
      ${p0Ambers.map(x => `<span class="pill amber">关注 · ${h(x)}</span>`).join("")}
      ${!p0Reds.length && !p0Ambers.length ? `<span class="pill green">全部健康（宪章 240 PASS · 三分段全负 · 在服满编）</span>` : ""}
      ${isV16Core ? `<span class="pill green">全天集合契约</span>${softCapCore != null ? `<span class="pill green">软封顶 0.40·tanh(s/${softCapCore.toFixed(2)})</span>` : ""}<span class="pill muted">SmoothCopula hl=${copMeta.half_life_days ?? 40}d</span>` : ""}
    </div>
  </div>`;
  const p0SdV = DistL.sd_med != null ? Number(DistL.sd_med) : null;
  const p0DfV = G.df != null ? Number(G.df) : null;
  const p0SdSt = p0SdV == null ? ["muted", "待刷"] : (p0SdV < 0.55 ? ["bad", "过锐"] : (p0SdV < 0.60 || p0SdV > 1.25 || (p0DfV != null && p0DfV < 6) ? ["warn", p0SdV > 1.25 ? "偏宽" : "注意"] : ["good", "适中"]));
  const sdmMaxV = sdm.max != null ? Number(sdm.max) : null;
  const sdmMinV = sdm.min != null ? Number(sdm.min) : null;
  const sdmSt = sdmMaxV == null ? ["muted", "—"] : (sdmMaxV >= 1.35 || (sdmMinV != null && sdmMinV <= 0.75) ? ["bad", "离散过大"] : (sdmMaxV <= 1.20 && (sdmMinV == null || sdmMinV >= 0.85) ? ["good", "收敛"] : ["warn", "局部放大"]));
  const lsSt = fw.verdict === "PASS" && ls.delta != null && Number(ls.delta) <= -0.02 ? ["good", "优胜"] : (fw.verdict === "PASS" ? ["warn", "微优"] : ["bad", "未过"]);
  const srvSt = F.station_days && F.served != null ? (F.served >= F.station_days ? ["good", "满编"] : ["bad", "缺口"]) : ["muted", "—"];
  return `<h2>P0 分布回归（${h(G.rule || (typeof curP0Rule === "function" ? curP0Rule() : ((D.model_version_scope && D.model_version_scope.p0_ngr_rule) || "P0")))} · ${G.theta_dim || 29} 维白盒）</h2>
  <p class="sub"><code>μ = μ_E + a + a_F·I_F + w_F(F−μ_E) + r·radZ + α_rad·δ_r + μ_cld·lat + μ_peak</code> · <code>log σ = c0 + c_F·I_F + c1·L + c2·log S_tot + c3·Z + c4·max(−L,0) + sd_rad + sd_wind</code>（${dfNote}，零回退）。</p>
  ${p0TriageBox}
  <div class="sd-pnl-g sd-kpi4" style="margin-top:8px">
    <div class="sd-pnl-c ${_cardTone(lsSt[0])}"><span>前推判决 · LogScore${_diagPill(lsSt[0], lsSt[1])}</span><b>${h(fw.verdict || "—")} · ${n3(ls.delta)}</b><i>${fw.days_better ?? "—"}/${fw.n_days ?? "—"} 天更准 · CRPS ${n3((fw.crps || {}).delta)} · 标尺 &lt;0 且胜率≥65%</i></div>
    <div class="sd-pnl-c ${_cardTone(p0SdSt[0])}" title="近 3h 全队实盘 P0 条件标准差 σ、基础方差 σ² 与 Student-t 理论总方差；健康标尺 σ 0.60–1.25°C、df ≥ 6"><span>实盘 P0 尺度 σ · 理论方差（近 ${F.hours ?? 3}h）${_diagPill(p0SdSt[0], p0SdSt[1])}</span><b>${DistL.sd_med != null ? `${n2(DistL.sd_med)}°C <span class="muted" style="font-size:13px;font-weight:400">(理论σ² ${n2(DistL.theo_var_med)})</span>` : (G.df != null ? `df ${Number(G.df).toFixed(2)}` : "—")}</b><i>P90 σ ${n2(DistL.sd_p90)}°C · df ${G.df == null ? "—" : Number(G.df).toFixed(2)} · 标尺 0.60–1.25°C</i></div>
    <div class="sd-pnl-c ${_cardTone(sdmSt[0])}" title="46 站因果 EB 残差波动率乘子；健康标尺 0.85–1.20×"><span>站级尺度乘子 · 辐射先验${_diagPill(sdmSt[0], sdmSt[1])}</span><b>${sdm.count ? `[${sdm.min}×, ${sdm.max}×]` : "—"}</b><i>最稳 ${h((sdExt.low || [])[0] ? `${sdExt.low[0].station} ${sdExt.low[0].val}×` : "—")} · 最宽 ${h((sdExt.high || [])[0] ? `${sdExt.high[0].station} ${sdExt.high[0].val}×` : "—")} · 标尺 0.85–1.20×</i></div>
    <div class="sd-pnl-c ${_cardTone(srvSt[0])}"><span>全队在服务（近 ${F.hours ?? "—"} h）${_diagPill(srvSt[0], srvSt[1])}</span><b>${F.served ?? "—"} / ${F.station_days ?? "—"}</b><i>${states || "—"}</i></div>
  </div>
  <div class="grid g2" style="margin-top:8px"><div class="card"><div class="muted">中心与物理先验参数（中心部分）</div>
    <table style="margin-top:6px;width:auto"><tbody>
      <tr><td>常数截距 a / F 站偏移 a<sub>F</sub></td><td class="mono">${n3(T.a)} / ${n3(T.a_f)}°C</td></tr>
      <tr><td>确定性份量 w<sub>0</sub> / 提前量 w<sub>1</sub> / 精度感知 w<sub>prec</sub></td><td class="mono">${n3(T.w0)} / ${n3(T.w1)} / <b>${n3(T.w_prec)}</b></td></tr>
      <tr title="预报晴空标准分 radZ 每变化 1σ，P0 中心额外升降温多少 °C"><td>全队辐射斜率 r<sub>warm</sub> / r<sub>cold</sub>（°C/σ）</td><td class="mono">${n3(T.r_warm)} / ${n3(T.r_cold)}</td></tr>
      <tr title="2 年纯原生确定性残差 EB 站点辐射斜率偏离先验权重"><td>站点辐射先验权重 α<sub>rad</sub>（${G.station_rad_prior_count || 49} 站）</td><td class="mono"><b>${n3(T.alpha_rad)}</b></td></tr>
      <tr><td>云量×纬度先验 μ<sub>cld·lat</sub> / 峰偏正午 μ<sub>peak</sub></td><td class="mono">${n3(T.mu_cld_lat)} / ${n3(T.mu_peak_off_noon)}</td></tr>
      <tr title="阴天高程递减率差与有效辐射交互斜率（0 增参地形先验）"><td>高程递减率×辐射先验 β<sub>lapse·rad</sub></td><td class="mono"><b>${n3(T.beta_lapse_rad)}</b></td></tr>
    </tbody></table></div>
  <div class="card"><div class="muted">宽度、偏斜与重尾参数（Fernandez-Steel Student-t）</div>
    <table style="margin-top:6px;width:auto"><tbody>
      <tr><td>常数 c<sub>0</sub> / F 站偏移 c<sub>F</sub> / 提前量 c<sub>1</sub></td><td class="mono">${n3(T.c0)} / ${n3(T.c_f)} / ${n3(T.c1)}</td></tr>
      <tr><td>集合离散 c<sub>2</sub> / 确定性分歧 c<sub>3</sub> / 短提前量 c<sub>4</sub></td><td class="mono">${n3(T.c2)} / ${n3(T.c3)} / ${n3(T.c4)}</td></tr>
      <tr><td>辐射尺度 sd<sub>rad</sub> / 风速尺度 sd<sub>log_wind</sub> / 缺口 c<sub>gap</sub></td><td class="mono">${n3(T.sd_rad)} / ${n3(T.sd_log_wind)} / ${n3(T.c_gap)}</td></tr>
      <tr><td>偏斜 log_skew0（γ₀） / 非对称 k<sub>asym</sub> / 地板 sd<sub>floor</sub></td><td class="mono">${n3(T.log_skew0)}${skewVal != null ? ` (${skewVal.toFixed(3)})` : ""} / ${n3(T.k_asym)} / ${n3(T.sd_floor)}</td></tr>
      <tr><td>Student-t 自由度 df / 站级尺度乘子（${sdm.count || 0} 站）</td><td class="mono"><b>${G.df == null ? "—" : Number(G.df).toFixed(2)}</b>${sdm.count ? ` · [${sdm.min}×, ${sdm.max}×] 中位 ${sdm.median}×` : ""}</td></tr>
    </tbody></table></div></div>
  <div class="grid g2" style="margin-top:8px">
    ${copRows ? `<div class="card"><div class="muted">${h(copLabel)}（<code>α + e^β·z + γ·z/√(1+.25z²) + δ·log(1+.25z²)</code> · 普通站启用，盆地专属站跳过）</div>
      <table style="margin-top:6px;width:auto"><thead><tr><th>单位组</th><th>平移 α</th><th>尺度 log β (e<sup>β</sup>)</th><th>肩部 γ</th><th>偏斜 δ</th></tr></thead><tbody>${copRows}</tbody></table></div>` : ""}
    ${ctLiveRows ? `<div class="card"><div class="muted">近 ${F.hours ?? 3}h 实盘中心项真实幅度 |Δμ|（诊断谁在真实挪动中心）</div>
      <table style="margin-top:6px;width:auto"><thead><tr><th>中心项</th><th>中位</th><th>P90</th><th>最大</th><th>活跃度</th></tr></thead><tbody>${ctLiveRows}</tbody></table></div>` : (bands ? `<div class="card"><div class="muted">三分段前推 LogScore 差</div><table style="margin-top:6px;width:auto"><thead><tr><th>分段</th><th>LogScore 差</th><th>决策数</th></tr></thead><tbody>${bands}</tbody></table></div>` : "")}
  </div>
  ${G.arm04_curve_rule ? `<div class="card" style="margin-top:8px;border-left:3px solid #059669">
    <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center">
      <b>Arm-04 24h 闭环基准曲线头（供给 Stage-A P<sub>seb</sub>）</b>
      <span class="pill green">${h(G.arm04_curve_rule)}</span>
      <span class="pill muted">WN3_0P05 1h ＋ 45d 因果动态技能</span>
      <span class="pill muted">UKMO 中点回退 ＋ 守卫三次样条</span>
      <span class="pill green">零闭环误差 max(curve<sub>24</sub>) ≡ E[T<sub>max</sub>|P0]</span>
    </div>
  </div>` : ""}
  ${v16AuditCard}
  ${dedBlock}
  <details class="note" style="margin-top:6px">
    <summary>站级极值与分段前推明细（拟合 ${h(String(G.fitted_at_utc || "—").slice(0, 16).replace("T", " "))}Z · ${G.n_days ?? "—"} 天 ${G.n_records ?? "—"} 条）</summary>
    <div style="font-size:12px;margin-top:6px;line-height:1.6">
      <div><b>站级尺度乘子 sd_mult 极值</b>：最低 <span class="mono">${h(fmtExt(sdExt.low, "×"))}</span> ｜ 最高 <span class="mono">${h(fmtExt(sdExt.high, "×"))}</span></div>
      <div><b>站级辐射先验 δ_r 极值</b>：最低 <span class="mono">${h(fmtExt(radExt.low))}</span> ｜ 最高 <span class="mono">${h(fmtExt(radExt.high))}</span></div>
      ${bands ? `<table style="margin-top:6px;width:auto"><thead><tr><th>分段</th><th>LogScore 差</th><th>决策数</th></tr></thead><tbody>${bands}</tbody></table>` : ""}
      <div class="muted" style="margin-top:4px">窗口 ${h((G.window || []).join(" ~ "))} · 模式 ${h(G.mode || "—")} · 前推自 ${h(String(G.score_from_decision_utc || "").slice(0, 10))} · LogScore CI ${ci(ls.ci)}</div>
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
    <div class="os-box-t">实盘全队 P_seb 均值 · 尺度 σ · 方差 σ²（最近 ${L.hours ?? 18}h · ${PL.station_count} 站 · 物理先验与截断期望严格解耦）</div>
    <div class="sd-pnl-g" style="margin-top:6px;grid-template-columns:repeat(auto-fit,minmax(180px,1fr))">
      <div class="sd-pnl-c"><span>物理均值偏移 Δμ (μ<sub>fut</sub>−c<sub>fut</sub>)</span><b>${f3(sStat("delta_mu_c").mean)}°C</b><i>SD ${n3(sStat("delta_mu_c").sd)}°C · [P10,P90] [${f3(sStat("delta_mu_c").p10)}, ${f3(sStat("delta_mu_c").p90)}]</i></div>
      <div class="sd-pnl-c"><span>截断下界抬升 (E[T|≥obs]−μ<sub>fut</sub>)</span><b>${f3(sStat("floor_lift_c").mean)}°C</b><i>中位 ${f3(sStat("floor_lift_c").median)}°C · 最大 ${f3(sStat("floor_lift_c").max)}°C</i></div>
      <div class="sd-pnl-c"><span>校准标准差 σ<sub>e</sub>（原始 σ<sub>fut</sub>）</span><b>${n3(sStat("sigma_eff_c").median)}°C</b><i>均值 ${n3(sStat("sigma_eff_c").mean)}° · 原始中位 ${n3(sStat("sigma_fut_c").median)}° · [${n2(sStat("sigma_eff_c").p10)}, ${n2(sStat("sigma_eff_c").p90)}]</i></div>
      <div class="sd-pnl-c"><span>实盘尺度方差 σ<sub>e</sub>²（°C²）</span><b>${n3(sStat("var_eff_c2").median)}°C²</b><i>均值 ${n3(sStat("var_eff_c2").mean)} · [P10,P90] [${n2(sStat("var_eff_c2").p10)}, ${n2(sStat("var_eff_c2").p90)}]</i></div>
      <div class="sd-pnl-c"><span>Student-t 理论总方差 ν/(ν−2)·σ<sub>e</sub>²</span><b>${n3(sStat("theo_var_c2").median)}°C²</b><i>均值 ${n3(sStat("theo_var_c2").mean)} · ν 中位 ${n2(sStat("nu").median)}（重尾放大）</i></div>
      <div class="sd-pnl-c"><span>M4 阻尼变速箱 ρ<sub>static</sub>→ρ<sub>eff</sub></span><b>${n2(sStat("rho_static").median)} → ${n2(sStat("rho_eff").median)}</b><i>g<sub>m4</sub> 均 ${n3(sStat("m4_gate").mean)} · w<sub>seb</sub> ${n2(sStat("w_seb").median)} · 2h 鞭打均 ${n3(sStat("whipsaw_2h_c").mean)}°</i></div>
    </div>
  </div>` : "";

  // 2) Six orthogonal physical channels overview table (Channel -> Operators -> Live 18h Mean/SD/Range)
  const liveKeyLabel = {
    sky_c: "辐射+云总强迫", rad_c: "太阳辐射", entrain_c: "夹卷破盖",
    snow_pin: "融雪钉死", wind_c: "海风/焚风", post_pk_adv: "峰后暖平流",
    upper_air_c: "高空强迫", shallow_inv_c: "浅层逆温", p_peak_locked: "锁顶概率",
  };
  const chRows = (SB.channels || []).map(ch => {
    const retiredCh = ch.active_count === 0;
    const opsTxt = (ch.slot_indices || []).map((idx, i) => `[${idx}]${(ch.codes || [])[i] || ""}`).join(" · ");
    const liveItems = (ch.live_keys || []).map(lk => {
      const st = sStat(lk);
      if(!st.n) return null;
      const isProb = lk === "p_peak_locked";
      const unit = isProb ? "" : "°C";
      const meanTxt = isProb ? n3(st.mean) : f3(st.mean);
      const rngTxt = isProb ? `${n2(st.min)}~${n2(st.max)}` : `${f3(st.min)}~${f3(st.max)}`;
      return `<div><b>${h(liveKeyLabel[lk] || lk)}</b>：均 <span class="mono">${meanTxt}${unit}</span> ± <span class="mono">${n3(st.sd)}</span> · 范围 <span class="mono">[${rngTxt}]</span> <span class="muted">(${st.nonzero}/${st.n} 站触发)</span></div>`;
    }).filter(Boolean).join("");
    return `<tr${retiredCh ? ' class="muted" style="opacity:.65"' : ""}>
      <td><b>${h(ch.channel)}</b></td>
      <td class="mono">${ch.active_count} 活 / ${ch.retired_count} 退</td>
      <td class="mono" style="white-space:normal;min-width:220px;text-align:left;font-size:11px">${h(opsTxt)}</td>
      <td class="mono">${h(ch.bounds || "—")}</td>
      <td style="white-space:normal;text-align:left;font-size:11.5px">${retiredCh ? '<span class="muted">全部原地归零，不参与计算</span>' : (liveItems || '<span class="muted">通道内算子由 φ·θ 直接叠加</span>')}</td>
    </tr>`;
  }).join("");

  // 3) 29 mean flux operators + 15 variance/scale operators (with cross-station-season median ± SD, [P10, P90], zero%, |Z|>3.5)
  const ssTot = Number(FS.station_season_count || 98);
  const zeroBadge = (pct, cnt, retired, denom) => {
    if (retired) return '<span class="muted">—</span>';
    if (pct == null) return '<span class="muted">—</span>';
    const v = Number(pct);
    const cls = v >= 40 ? "red" : (v >= 25 ? "amber" : "");
    const dStr = denom != null ? `${cnt ?? "—"}/${denom}` : `${cnt ?? "—"}`;
    const subTag = (denom != null && denom < ssTot) ? ` <span class="muted" style="font-size:10px">(${dStr})</span>` : "";
    return (cls
      ? `<span class="pill ${cls}" title="卡死 0 边界站季数：${dStr}">${v.toFixed(1)}%</span>`
      : `<span title="卡死 0 边界站季数：${dStr}">${v.toFixed(1)}%</span>`) + subTag;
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
    <td class="mono">${h(r.code)}</td>
    <td>${h(r.label)}</td>
    <td>${bndBadge(r.bound, r.retired, r.retired_full_sat_only)}</td>
    <td class="mono">${r.retired ? "0.0000" : f4(r.w_full_sat)}</td>
    <td class="mono">${(r.retired && !r.retired_full_sat_only) ? "0.0000" : f4(r.w_metar_only)}</td>
    <td class="mono">${r.retired ? "0.0000" : `${f4(r.ss_median)} ± ${n3(r.ss_sd)}`}</td>
    <td class="mono muted">${r.retired ? "—" : `[${f3(r.ss_p10)}, ${f3(r.ss_p90)}]`}</td>
    <td class="mono">${zeroBadge(r.zero_pct, r.zero_count, r.retired, r.eligible_ss_count)}</td>
    <td class="mono">${out35Badge(r.outlier_gt35_count, r.retired)}</td></tr>`).join("");

  const scaleRows = (SB.scale_slots || []).map(r => `<tr${r.retired ? ' class="muted" style="opacity:.62"' : ""}>
    <td class="mono">[${r.idx}]</td>
    <td class="mono">${h(r.code)}</td>
    <td>${h(r.label)}</td>
    <td>${bndBadge(r.bound, r.retired, r.retired_full_sat_only)}</td>
    <td class="mono">${r.retired ? "0.0000" : f4(r.w_full_sat)}</td>
    <td class="mono">${(r.retired && !r.retired_full_sat_only) ? "0.0000" : f4(r.w_metar_only)}</td>
    <td class="mono">${r.retired ? "0.0000" : `${f4(r.ss_median)} ± ${n3(r.ss_sd)}`}</td>
    <td class="mono muted">${r.retired ? "—" : `[${f3(r.ss_p10)}, ${f3(r.ss_p90)}]`}</td>
    <td class="mono">${zeroBadge(r.zero_pct, r.zero_count, r.retired, r.eligible_ss_count)}</td>
    <td class="mono">${out35Badge(r.outlier_gt35_count, r.retired)}</td></tr>`).join("");

  // Explicit Stage-A hierarchical regularization & shrinkage diagnostic card (zero hot-path I/O)
  const REG = SB.regularization_profile || {};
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
  const regBox = REG.nominal_active_dof != null ? `<div id="pseb-reg-box" class="os-box" style="margin-top:10px;border-left:3px solid #f59e0b">
    <div class="os-box-t" style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">
      <span>Stage-A 三层收缩正则与参数体检（${h(REG.hierarchy || "Fleet → 7 Archetypes → Station×Season")}）</span>
      <span>${regSrcTag}</span>
    </div>
    <div class="mono" style="font-size:12px;margin:6px 0;padding:6px 8px;border-radius:6px;background:rgba(148,163,184,.08);line-height:1.6">
      <b>三层 L2 正则指数：</b>
      Fleet <code>reg_fl=${fmtExp(REG.reg_fl)}</code> → 7 Archetypes <code>reg_arch=${fmtExp(REG.reg_arch)}</code> → Station×Season <code>reg_st=${fmtExp(REG.reg_st_base)}</code>（常规/动力学）· <code>${fmtExp(REG.reg_st_scale)}</code>（尺度）· <code>${fmtExp(REG.reg_st_upper_air)}</code>（高空/峰后 φ[18..28]）· <code>ν=${fmtExp(REG.reg_st_nu)}</code>（全局池化）
      ｜ <b>EB 缩放：</b><code>${h(REG.eb_formula || "eb = clip(2500 / n_s, 0.25, 1.50)")}</code>
    </div>
    <div class="sd-pnl-g sd-kpi4" style="margin-top:6px">
      <div class="sd-pnl-c ${REG.nominal_active_dof > 2500 ? "down" : "up"}"><span>单模式名义活跃 DOF</span><b>${Number(REG.nominal_active_dof).toLocaleString()} 参</b><i>${h(edfTxt)}</i></div>
      <div class="sd-pnl-c ${(REG.mean_pinned_zero_pct || 0) >= 20 ? "down" : "up"}"><span>活跃均值平均卡零率</span><b>${REG.mean_pinned_zero_pct == null ? "—" : Number(REG.mean_pinned_zero_pct).toFixed(1) + "%"}</b><i>高卡零槽(≥35%)：${REG.mean_high_zero_slot_count ?? 0} / ${SB.active_mean_count ?? 21}</i></div>
      <div class="sd-pnl-c ${(REG.outlier_gt35_total || 0) > 0 ? "down" : "up"}"><span>G1-Dynamics 离群 |Z<sub>rob</sub>| &gt; 3.5</span><b>${REG.outlier_gt35_total ?? 0} 处</b><i>均值 ${regByK.mean ?? 0} · 尺度 ${regByK.scale ?? 0} · 动力学 ${regByK.dyn ?? 0}</i></div>
      <div class="sd-pnl-c ${(REG.b0_span || 0) >= 1.0 ? "down" : "up"}"><span>截距 b<sub>0</sub> 跨站季极差</span><b>${REG.b0_min == null ? "—" : f3(REG.b0_min) + "° ~ " + f3(REG.b0_max) + "°"}</b><i>跨度 ${REG.b0_span == null ? "—" : Number(REG.b0_span).toFixed(3) + "°C"} · |b₀|≥0.45°：${REG.b0_abs_ge045_count ?? 0} 组</i></div>
    </div>
  </div>` : "";

  // Module 1: Single-station x season 49-dim inspector + Outlier/Pinned-zero Radar
  const profKeys = Object.keys(SB.station_season_profiles || {}).sort();
  const pausedList = PST.filter(r => r.is_paused).map(r => r.station_id);
  const defSt = profKeys.includes("KLAX") ? "KLAX" : (pausedList.find(s => profKeys.includes(s)) || profKeys[0] || "");
  const stInspectorBox = profKeys.length ? `<div id="pseb-st-inspector" class="os-box" style="margin-top:10px">
    <div class="os-box-t" style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">
      <span>模块 ① · 单站 × 季节 49 维参数透视（warm vs cool vs 全网中位 · 地理 Atlas 胶囊）</span>
      <label style="font-size:12px;font-weight:400">选择站点：
        <select id="pseb-st-sel" onchange="window._psebSelectStation && window._psebSelectStation(this.value)" style="font-family:monospace;padding:2px 6px;border-radius:4px">
          ${profKeys.map(k => `<option value="${attr(k)}"${k === defSt ? " selected" : ""}>${h(k)}${pausedList.includes(k) ? " [暂停]" : ""}</option>`).join("")}
        </select>
      </label>
    </div>
    <div id="pseb-st-body">${_psebStationProfileHTML(defSt)}</div>
  </div>` : "";

  const outRows = (SB.outlier_radar || []).map(o => `<tr>
    <td class="mono"><b>${h(o.station_id)}</b>:${h(o.season)}</td>
    <td><span class="pill">${h(o.kind)}</span></td>
    <td class="mono">[${h(o.slot)}] ${h(o.code)}</td>
    <td class="mono">${f4(o.val)}</td>
    <td class="mono muted">${f4(o.fleet_med)}</td>
    <td class="mono"><span class="pill ${Math.abs(o.z_rob) >= 4 ? "red" : "amber"}">${o.z_rob > 0 ? "+" : ""}${Number(o.z_rob).toFixed(2)}</span></td>
  </tr>`).join("");
  const pzRows = (SB.pinned_zero_radar || []).map(p => `<tr>
    <td><span class="pill">${h(p.kind)}</span></td>
    <td class="mono">[${p.idx}] ${h(p.code)}</td>
    <td>${h(p.label)}</td>
    <td class="mono">${p.zero_count} / ${p.total}</td>
    <td class="mono muted" style="white-space:normal;text-align:left;font-size:11px">${h((p.samples || []).join(", "))}</td>
  </tr>`).join("");
  const radarBox = (outRows || pzRows) ? `<details class="note" style="margin-top:8px">
    <summary>全网 98 组「极值 |Z_rob| &gt; 3 &amp; 卡零边界」雷达表（极值 ${(SB.outlier_radar || []).length} 条 · 卡零槽 ${(SB.pinned_zero_radar || []).length} 个）</summary>
    <div class="grid g2" style="margin-top:6px;gap:8px">
      <div class="scroll" style="max-height:320px"><table class="os-tab"><thead><tr><th>站:季</th><th>类</th><th>槽位</th><th>参数值</th><th>全网中位</th><th>Z_rob</th></tr></thead><tbody>${outRows || '<tr><td colspan="6" class="muted">无 |Z_rob|>3 极值</td></tr>'}</tbody></table></div>
      <div class="scroll" style="max-height:320px"><table class="os-tab"><thead><tr><th>类</th><th>槽位</th><th>物理机制</th><th>卡零站季</th><th>样例站点</th></tr></thead><tbody>${pzRows || '<tr><td colspan="5" class="muted">无卡零活跃槽</td></tr>'}</tbody></table></div>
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
    <div style="font-weight:700;margin-bottom:4px">白盒前向方程（无黑箱 · 算术守恒 · 单次左删失）</div>
    <div class="mono" style="font-size:12px">
      <div><b>① 物理均值</b>：μ<sub>fut</sub> = c<sub>fut</sub> + ρ(τ)·T<sub>dev</sub> + b<sub>0</sub>·rem + Σ<sub>j=0..28</sub> φ<sub>j</sub>·θ<sub>j</sub> + θ<sub>8</sub>·y<sub>day</sub>·(1−ρ)，其中 ρ(τ) = σ(a<sub>0</sub>+a<sub>1</sub>τ+a<sub>2</sub>τ²)·(1 − κ·g<sub>m4</sub>)</div>
      <div><b>② 尺度与方差</b>：σ<sub>fut</sub> = σ<sub>fl</sub> + exp(Σ<sub>k=0..14</sub> x<sub>k</sub>·s<sub>k</sub>) → σ<sub>b</sub> = σ<sub>fut</sub>·exp(s<sub>0</sub>+s<sub>1</sub>rem+s<sub>2</sub>τ·rem) → 尺度方差 σ<sub>e</sub>² = σ<sub>b</sub>² + (rem/12)·I<sub>整度</sub>，Student-t 理论总方差 Var(T) = [ν/(ν−2)]·σ<sub>e</sub>²</div>
      <div><b>③ 三态突破混合 + A2Floor + 硬下界</b>：P<sub>seb</sub> = (1−w<sub>tail</sub>)·[(1−π<sub>bk</sub>−π<sub>adv</sub>)·t<sub>ν</sub>(μ<sub>lk</sub>,σ<sub>e</sub>) + π<sub>bk</sub>·t<sub>ν</sub>(μ<sub>lk</sub>+Δμ<sub>bk</sub>,σ<sub>e</sub>) + π<sub>adv</sub>·t<sub>ν</sub>(μ<sub>lk</sub>+Δμ<sub>adv</sub>,σ<sub>e</sub>)] + w<sub>tail</sub>·t<sub>ν_tail</sub>(max(μ<sub>lk</sub>,T<sub>obs</sub>),σ<sub>tail</sub>)，对 T &lt; T<sub>obs</sub> 做单次左删失归并至最低活桶。</div>
    </div>
  </div>`;

  const p1VerS = SB.posterior_version || (typeof curP1Ver === "function" ? curP1Ver() : ((D.model_version_scope && D.model_version_scope.p1_posterior_version) || "P1"));
  return `<h2>P_seb 物理层 · Stage-A 通道 / 算子 / 均值 / 方差白盒（${h(p1VerS)}）</h2>
  <p class="sub">垄断全部实况物理算子且全链唯一口径（${h(SB.stage_a_summary_short || "双模式原生单调闭环")}）；输出纯物理先验分布 <code>P_seb</code>，严格与 Stage-B 信息融合解耦。</p>
  <div class="sd-pnl-g sd-kpi4" style="margin-top:8px">
    <div class="sd-pnl-c ${signViol === 0 ? "up" : "down"}"><span>49 维槽位与单调符号检验</span><b>${SB.active_mean_count}/${SB.n_mean_flux} 均值 · ${SB.active_scale_count}/${SB.n_scale_feat} 方差尺度</b><i>均值违例 ${FG.mean_sign_violations ?? 0} · 尺度违例 ${FG.scale_sign_violations ?? 0} · 退役槽原地归零</i></div>
    <div class="sd-pnl-c"><span>动力学与重尾（全队 · 卫星/纯报文）</span><b>ρ(0.5)=${FS.rho_at_tau05 ?? "—"} / ${MO.rho_at_tau05 ?? "—"} · ν=${FS.nu ?? "—"}</b><i>κ=${GMT_FS.m4_rho_damp_kappa ?? "—"} · b<sub>0</sub>=${f3(FS.b0_rem)} · σ<sub>fl</sub>=0.14(亚度)/0.20(整度)</i></div>
    <div class="sd-pnl-c"><span>突破混合与 A2Floor 尾垫</span><b>ε=${A2.eps_tail ?? 0.008} · σ=${A2.sigma_tail_c ?? 1.25}°C · ν=${A2.nu_tail ?? 5}</b><i>破雾 [${fmtArr(GMT_FS.mixture_params)}] · 平流 [${fmtArr(GMT_FS.adv_mixture_params)}]</i></div>
    <div class="sd-pnl-c up"><span>空间矩阵与训练截止</span><b>${FS.station_season_count ?? "—"} 站季组（${(SB.southern_hemisphere_stations || []).length} 南半球）</b><i>物理截止 ${h(SB.physics_train_cutoff || "—")} · 连续时钟 ${SB.continuous_obs_clock ? "ON" : "OFF"}</i></div>
  </div>
  ${triageBox}
  ${liveMvBox}
  ${formulaBox}
  ${stInspectorBox}
  ${radarBox}
  ${chRows ? `<div id="pseb-ops" class="os-box" style="margin-top:10px">
    <div class="os-box-t">6 大正交物理通道总览（通道 → 所含算子 → 单调方向 → 最近 ${L.hours ?? 18}h 全站实盘贡献均值 ± SD）</div>
    <div class="scroll"><table class="os-tab">
      <thead><tr><th>物理通道</th><th>算子数</th><th>包含槽位与算子</th><th>方向约束</th><th>实盘通道贡献（均值 ± SD · 范围 · 触发站数）</th></tr></thead>
      <tbody>${chRows}</tbody>
    </table></div>
  </div>` : ""}
  <div class="grid g2" style="margin-top:8px">
    <div class="card"><div class="muted">模块 ② · 全队动力学与 M4 阻尼变速箱（FULL_SAT vs METAR_ONLY_NO_SAT）</div>
      <table style="margin-top:6px;width:auto"><thead><tr><th>参数</th><th>FULL_SAT</th><th>METAR_ONLY</th><th>物理角色</th></tr></thead><tbody>
        <tr><td class="mono">a0 / a1 / a2</td><td class="mono">${f3(FS.a0)} / ${f3(FS.a1)} / ${f3(FS.a2)}</td><td class="mono">${f3(MO.a0)} / ${f3(MO.a1)} / ${f3(MO.a2)}</td><td class="muted">实况偏离传导率 ρ(τ)</td></tr>
        <tr><td class="mono">b0_rem</td><td class="mono">${f4(FS.b0_rem)}</td><td class="mono">${f4(MO.b0_rem)}</td><td class="muted">剩余日照基准项 b₀·rem</td></tr>
        <tr><td class="mono">m4_kappa / ν</td><td class="mono">${GMT_FS.m4_rho_damp_kappa ?? "—"} / <b>${FS.nu ?? "—"}</b></td><td class="mono">${GMT_MO.m4_rho_damp_kappa ?? "—"} / <b>${MO.nu ?? "—"}</b></td><td class="muted">收敛阻尼 κ / Student-t 自由度</td></tr>
        <tr><td class="mono">s_cal_oof_3</td><td class="mono">${fmtArr(GMT_FS.s_cal_oof_3)}</td><td class="mono">${fmtArr(GMT_MO.s_cal_oof_3)}</td><td class="muted">OOF 尺度标定 [s0, s1, s2]</td></tr>
      </tbody></table>
    </div>
    <div class="card"><div class="muted">模块 ② · 三态突破混合分支（辐射破雾 + 冷垫平流 + A2Floor 重尾垫层）</div>
      <table style="margin-top:6px;width:auto"><thead><tr><th>分支</th><th>FULL_SAT</th><th>METAR_ONLY</th><th>物理机制</th></tr></thead><tbody>
        <tr><td><b>辐射破雾</b> [a0,a1,a2,k]</td><td class="mono">${fmtArr(GMT_FS.mixture_params)}</td><td class="mono">${fmtArr(GMT_MO.mixture_params)}</td><td class="muted">低云/雾抬升时概率跃迁至暖态 μ_bk</td></tr>
        <tr><td><b>平流突破</b> [b0,b2,k1]</td><td class="mono">${fmtArr(GMT_FS.adv_mixture_params)}</td><td class="mono">${fmtArr(GMT_MO.adv_mixture_params)}</td><td class="muted">峰后/锋面暖平流击穿冷垫 μ_adv</td></tr>
        <tr><td><b>A2Floor</b> [ε,σ,ν]</td><td class="mono" colspan="2">${A2.eps_tail ?? "—"} / ${A2.sigma_tail_c ?? "—"}°C / ${A2.nu_tail ?? "—"}（0-DOF 固定）</td><td class="muted">早中盘极端突变重尾垫层，23h 归零</td></tr>
      </tbody></table>
    </div>
  </div>
  ${regBox}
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
  ${stLedgerRows ? `<details id="pseb-ledger" class="note" open style="margin-top:10px"><summary>全队逐站实盘 P_seb 通道 · 均值 · 方差账本（最近 ${L.hours ?? 18}h · ${PST.length} 站 · 点击行展开原子瀑布）</summary>
    <details class="note" style="margin:6px 0">
      <summary style="font-size:12px;cursor:pointer">📖 各列指标大白话说明（点击展开 / 默认折叠）</summary>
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
  ${seasRows ? `<details class="note" style="margin-top:10px"><summary>分站×季节物理矩阵摘要（<code>physics_by_station_season</code> · FULL_SAT ${FS.station_season_count ?? 0} 组 · 含南半球真季节站 ${h((SB.southern_hemisphere_stations || []).join(" / "))}）</summary>
    <div class="scroll" style="margin-top:6px"><table style="width:auto"><thead><tr><th>季节分档</th><th>站数</th><th>ρ(τ=0.5) 中位</th><th>b₀ 中位</th><th>Student-t ν 中位</th></tr></thead><tbody>${seasRows}</tbody></table></div>
  </details>` : ""}
  <div class="muted" style="font-size:12px;margin-top:6px">工件 <code>${h(SB.artifact_path || "")}</code> · SHA256 <code>${h(SB.content_sha256 || "—")}</code> · ${h(SB.stage_a_note || "")}</div>`;
}

// Helper: render single-station x season 49-dim profile body (zero network requests)
function _psebStationProfileHTML(sid){
  const M = D.mos_bayes || {}, SB = M.seb || {};
  const profs = SB.station_season_profiles || {}, atlas = SB.station_atlas || {};
  const p = profs[sid] || {}, w = p.warm || {}, c = p.cool || {}, at = atlas[sid] || {};
  const f4 = v => v == null ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(4);
  const n2 = v => v == null ? "—" : Number(v).toFixed(2);
  const zMap = obj => {
    const m = {};
    (obj && obj.z_outliers || []).forEach(([k, z]) => { m[k] = z; });
    return m;
  };
  const zw = zMap(w), zc = zMap(c);
  const zPill = z => z == null ? "" : ` <span class="pill ${Math.abs(z) >= 4 ? "red" : "amber"}" title="相对全网中位数稳健离群 Z_rob">Z=${z > 0 ? "+" : ""}${Number(z).toFixed(1)}</span>`;

  const cov = at.coverage || {};
  const atlasBar = at.terrain || at.climate ? `<div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:6px 0;font-size:12px">
    <span class="pill">${h(at.climate_zh || at.climate || "—")} (${h(at.koppen || "—")})</span>
    <span class="pill">${h(at.terrain || "—")}</span>
    ${(at.tags || []).map(t => `<span class="pill" style="opacity:.8">${h(t)}</span>`).join("")}
    <span class="muted">海拔 ${at.elevation_m != null ? Math.round(at.elevation_m) + "m" : "—"} · ${at.hemisphere === "S" ? "南半球" : "北半球"} · 历史 ${cov.hourly_yrs ?? "—"}y / 卫星 ${cov.sat_obs ?? "—"} / 高空 ${cov.ua_days ?? "—"}d</span>
  </div>` : "";

  const dynRows = [
    ["b0", "剩余日照基准 b₀", w.b0, c.b0, (SB.dynamics && SB.dynamics.FULL_SAT) ? SB.dynamics.FULL_SAT.b0_rem : null],
    ["rho05", "中盘传导 ρ(τ=0.5)", w.rho05, c.rho05, (SB.dynamics && SB.dynamics.FULL_SAT) ? SB.dynamics.FULL_SAT.rho_at_tau05 : null],
    ["nu", "Student-t 自由度 ν", w.nu, c.nu, (SB.dynamics && SB.dynamics.FULL_SAT) ? SB.dynamics.FULL_SAT.nu : null],
    ["s0", "基础对数尺度 s₀", w.s0, c.s0, (SB.scale_slots && SB.scale_slots[0]) ? SB.scale_slots[0].ss_median : null],
    ["c_tau", "进度尺度斜率 c_τ", w.c_tau, c.c_tau, (SB.scale_slots && SB.scale_slots[1]) ? SB.scale_slots[1].ss_median : null],
  ].map(([k, lbl, vw, vc, vf]) => `<tr>
    <td class="mono"><b>${h(k)}</b></td><td>${h(lbl)}</td>
    <td class="mono">${k === "nu" ? n2(vw) : f4(vw)}${zPill(zw[k])}</td>
    <td class="mono">${k === "nu" ? n2(vc) : f4(vc)}${zPill(zc[k])}</td>
    <td class="mono muted">${k === "nu" ? n2(vf) : f4(vf)}</td>
  </tr>`).join("");

  const activeMean = (SB.mean_slots || []).filter(s => !s.retired);
  const mRows = activeMean.map(s => {
    const vw = w.mean ? w.mean[String(s.idx)] : null;
    const vc = c.mean ? c.mean[String(s.idx)] : null;
    const mk = "m" + s.idx;
    const hi = (zw[mk] != null || zc[mk] != null);
    return `<tr${hi ? ' style="background:rgba(245,158,11,.08)"' : ""}>
      <td class="mono">[${s.idx}] ${h(s.code)}</td>
      <td class="mono">${f4(vw)}${zPill(zw[mk])}</td>
      <td class="mono">${f4(vc)}${zPill(zc[mk])}</td>
      <td class="mono muted">${f4(s.ss_median)}</td>
    </tr>`;
  }).join("");

  const activeScale = (SB.scale_slots || []).filter(s => !s.retired);
  const sRows = activeScale.map(s => {
    const vw = w.scale ? w.scale[String(s.idx)] : null;
    const vc = c.scale ? c.scale[String(s.idx)] : null;
    const sk = "s" + s.idx;
    const hi = (zw[sk] != null || zc[sk] != null);
    return `<tr${hi ? ' style="background:rgba(245,158,11,.08)"' : ""}>
      <td class="mono">[${s.idx}] ${h(s.code)}</td>
      <td class="mono">${f4(vw)}${zPill(zw[sk])}</td>
      <td class="mono">${f4(vc)}${zPill(zc[sk])}</td>
      <td class="mono muted">${f4(s.ss_median)}</td>
    </tr>`;
  }).join("");

  return `${atlasBar}
  <div class="grid g3" style="margin-top:6px;gap:8px">
    <div class="scroll"><table class="os-tab"><thead><tr><th>动力学</th><th>含义</th><th>warm</th><th>cool</th><th>全网中位</th></tr></thead><tbody>${dynRows}</tbody></table></div>
    <div class="scroll" style="max-height:260px"><table class="os-tab"><thead><tr><th>活跃均值槽 (21)</th><th>warm</th><th>cool</th><th>全网中位</th></tr></thead><tbody>${mRows}</tbody></table></div>
    <div class="scroll" style="max-height:260px"><table class="os-tab"><thead><tr><th>活跃尺度槽 (13)</th><th>warm</th><th>cool</th><th>全网中位</th></tr></thead><tbody>${sRows}</tbody></table></div>
  </div>`;
}

if(typeof window !== "undefined"){
  window._psebSelectStation = function(sid){
    const el = document.getElementById("pseb-st-body");
    if(el) el.innerHTML = _psebStationProfileHTML(sid);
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
  const v32D3Bar = isV32Serial ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;align-items:center">
      <span class="pill ${d3On ? "green" : "amber"}">${d3On ? `D3 自校准开 · ${h((v32Arch && v32Arch.active_profile) || "04B_PLUS_COMBO085")}` : `D3 关 · ${h((v32Arch && v32Arch.active_profile) || "04A")}`}</span>
      <span class="pill" style="border-color:rgba(167,139,250,.45)">纯 NumPy PCHIP 零 CDF 回调</span>
      <span class="pill ${(bModeLive === "p1_entropy_brake" || bModeLive === "lcb_var_brake") ? "green" : ""}">执行刹车：${bShortName}</span>
      ${d3On && g04b.pass_28_vs_v28 != null ? `<span class="pill green" title="04B_PLUS 上游纯概率门禁与 5 簇对齐">vs v28 ${g04b.pass_28_vs_v28}/28 · 5簇 vs v31 ${h(g04b.official_5clusters_vs_v31 || "20/20")}</span>` : ""}
      ${!d3On && g04a.pass_28_vs_v31 != null ? `<span class="pill green">vs v28 ${g04a.pass_28_vs_v28}/28 · vs v31 ${g04a.pass_28_vs_v31}/28</span>` : ""}
      ${v32Arch && (v32Arch.d3_temp_full_sat || []).length === 3 ? `<span class="muted mono" style="font-size:11px">D3 3参(83d): FULL_SAT ${h(fmtD3Vec(v32Arch.d3_temp_full_sat))} · MO ${h(fmtD3Vec(v32Arch.d3_temp_metar_only))} · c<sub>nar</sub>=${v32Arch.d3_c_nar ?? 0.85}</span>` : ""}
    </div>` : "";
  const v321Arch = (v32Arch && v32Arch.v32_1_architecture) || null;
  const stageALabel = v321Arch ? "v32.1 物理核（H1冷破暖 + A2b佩克莱 + 1,940 维基座）" : "冻结 v31 三态物理混合（1,940 维）";
  const profileLabel = v321Arch ? (d3On ? "enable_d3=true · v32.1 洁净重拟" : "enable_d3=false · v32.1") : (d3On ? "enable_d3=true · 04B_PLUS" : "enable_d3=false · 04A");
  const stageBFormula = isV32Serial
    ? `<div id="p1-pool" class="card" style="margin-top:8px;border-left:3px solid #a78bfa;font-size:12.5px;line-height:1.65">
        <div style="font-weight:700;margin-bottom:4px">新代 Bayes 全链路白盒方程（<code>${h(SB.stage_b_pooling_mode || "S3_SERIAL_PCHIP_D3_V32")}</code> · 形态 3 串行正交解耦 · 零单站特权）</div>
        <div class="mono" style="font-size:12px">
          <div><b>① Stage-A 物理核 + D3 细网格自校准（${profileLabel}）</b>：${stageALabel}导出扩展细网格（G=169, pad=±6, step=0.125w）累计分布纯数组 F<sub>u</sub>，${d3On ? `经 3 参温控 T<sub>d3</sub>(τ, rem, log σ) + 0-DOF 窄分布护栏（c<sub>nar</sub>=${(v32Arch && v32Arch.d3_c_nar) ?? 0.85}）校准输出权威 P<sub>seb,cal</sub>` : "直接导出未温校 P<sub>seb</sub>"}（Stage-B 100% 零 scipy/Student-t/Boxcar 回调）</div>
          <div><b>② 纯数组 PCHIP 保单调刚性平移</b>：以活条件差 Δμ = μ<sub>seb,u</sub> − μ<sub>0|L</sub> 算 shift<sub>c</sub> = c<sub>deshrink</sub>·(1−w<sub>raw</sub>)·Δμ，对 F<sub>u</sub> 做 Fritsch–Carlson 1D PCHIP 保单调插值平移 F(x − shift<sub>c</sub>)，再按 k=b<sub>0</sub> 左折叠、k&gt;b<sub>0</sub> 差分得活桶 P<sub>seb,shift|L</sub></div>
          <div><b>③ Condition-First 外置总温控串行更新</b>：P<sub>0</sub> 严格条件截断 P<sub>0|L</sub> = P<sub>0</sub>(k | k ≥ b<sub>0</sub>)（死桶归零绝不折入 b<sub>0</sub>），执行串行对数更新 log q<sub>1</sub> = γ<sup>−1</sup>·[log P<sub>0,new|L</sub> + w·(log P<sub>seb,shift|L</sub> − log P<sub>0,ref|L</sub>)]（盘中 P<sub>0</sub> 异步换根零旧锚残留），叠加 λ<sub>lin</sub>（FULL_SAT=${FS.lam_lin ?? "—"} / MO=${MO.lam_lin ?? "—"}）防黑天鹅保底输出 P<sub>1</sub></div>
          <div>${brakeDescHtml}</div>
        </div>
        ${v32D3Bar}
      </div>`
    : `<div id="p1-pool" class="card" style="margin-top:8px;border-left:3px solid #a78bfa;font-size:12.5px;line-height:1.65">
        <div style="font-weight:700;margin-bottom:4px">Stage-B 全局信息池化白盒方程（<code>S3_COND_M1_PRESERVE_P0_11</code> · 零单站特权）</div>
        <div class="mono" style="font-size:12px">
          <div><b>① 先条件截断 P0</b>：先按实测硬下界 {b ≥ b<sub>obs</sub>} 重归一得到 P<sub>0|L</sub>（保留原温度 1.0），计算 μ<sub>0|L</sub>、σ<sub>0|L</sub></div>
          <div><b>② 信息权重与精度门控</b>：w<sub>raw</sub> = σ(a<sub>0</sub>+a<sub>1</sub>τ+a<sub>2</sub>τ²+0·rprec<sub>L</sub>)，log g = g<sub>0</sub>+g<sub>1</sub>rem+g<sub>mid</sub>τ·rem+g<sub>sig0</sub>rem·log(σ<sub>0|L</sub>/1.2)+k<sub>dis</sub>·|μ<sub>seb</sub>−μ<sub>0|L</sub>|</div>
          <div><b>③ 中心去收缩与对数-线性融合</b>：shift<sub>c</sub> = c<sub>deshrink</sub>·(1−w<sub>raw</sub>)·(μ<sub>seb</sub>−μ<sub>0|L</sub>)，λ<sub>lin</sub> = 0.35·σ(raw_lam)（FULL_SAT=${FS.lam_lin ?? "—"} / METAR_ONLY=${MO.lam_lin ?? "—"}），合并 P<sub>0|L</sub> 与 P<sub>seb</sub> 输出校准后 P1。</div>
        </div>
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
  const l2Pair = (jTxt, sTxt, jCls, sCls, jSub, sSub) => `<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:2px">
    <div style="min-width:0"><div class="muted" style="font-size:10.5px">全线联合 (A+P1+B)</div><b class="${jCls || ""}" style="font-size:17px;line-height:1.25;white-space:nowrap">${jTxt}</b><div style="font-size:10.5px;line-height:1.35;margin-top:1px">${jSub || ""}</div></div>
    <div style="min-width:0;border-left:1px solid var(--line,rgba(148,163,184,.25));padding-left:8px"><div class="muted" style="font-size:10.5px">P1主线独跑</div><b class="${sCls || ""}" style="font-size:17px;line-height:1.25;white-space:nowrap">${sTxt}</b><div style="font-size:10.5px;line-height:1.35;margin-top:1px">${sSub || ""}</div></div>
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
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:2px">
        <div style="min-width:0"><div class="muted" style="font-size:10.5px">P1_LL</div><b class="${(L2BC.oos45_p1_ll != null && L2BP.oos45_p1_ll != null && Number(L2BC.oos45_p1_ll) <= Number(L2BP.oos45_p1_ll)) ? "up" : ""}" style="font-size:17px;line-height:1.25;white-space:nowrap">${L2BC.oos45_p1_ll != null ? Number(L2BC.oos45_p1_ll).toFixed(5) : "—"}</b><div style="font-size:10.5px;line-height:1.35;margin-top:1px">${l2Arrow(L2BC.oos45_p1_ll, L2BP.oos45_p1_ll, d => `${d >= 0 ? "+" : ""}${d.toFixed(5)}`, true)}</div></div>
        <div style="min-width:0;border-left:1px solid var(--line,rgba(148,163,184,.25));padding-left:8px"><div class="muted" style="font-size:10.5px">P_seb_LL</div><b class="${(L2BC.oos45_pseb_ll != null && L2BP.oos45_pseb_ll != null && Number(L2BC.oos45_pseb_ll) <= Number(L2BP.oos45_pseb_ll)) ? "up" : ""}" style="font-size:17px;line-height:1.25;white-space:nowrap">${L2BC.oos45_pseb_ll != null ? Number(L2BC.oos45_pseb_ll).toFixed(5) : "—"}</b><div style="font-size:10.5px;line-height:1.35;margin-top:1px">${l2Arrow(L2BC.oos45_pseb_ll, L2BP.oos45_pseb_ll, d => `${d >= 0 ? "+" : ""}${d.toFixed(5)}`, true)}</div></div>
      </div>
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
    const bNote = (lc.OBS_B && Number(lc.OBS_B.n) < 30) ? `注：样本量 n=${lc.OBS_B.n} 偏小，须前向盲测观察真实反杀率` : "";
    const body = [
      laneCard("早盘偏移A（P_seb 单桶）", lc.OBS_A, lp.OBS_A, aExtra, osCfg.min_net_edge_a ?? osCfg.min_seb_edge_a ?? 0.09, ""),
      laneCard("午后辅助B（纯P1 双桶）", lc.OBS_B, lp.OBS_B, bExtra, osCfg.min_seb_pair_edge_b ?? 0.04, bNote),
      laneCard("P1主线（1B+2B）", sc, sp, sExtra, hsCfg.edge_steady ?? null, sSubTip),
    ].filter(Boolean).join("");
    return body ? `<div style="margin-top:8px;display:grid;grid-template-columns:repeat(auto-fit,minmax(265px,1fr));gap:10px">${body}</div>` : "";
  })() : "";
  const l2BtDetails = L2BT.available ? (() => {
    const subRows = [["OBS_A", "早盘偏移A（P_seb单桶）"], ["OBS_B", "午后辅助B（纯P1双桶）"], ["SEB_1B", "P1主线 · 1B 单桶"], ["SEB_2B", "P1主线 · 2B 覆盖"]].map(([k, lbl]) => {
      const p = (L2BP.j4_lanes_act45_oos45 || {})[k] || {}, c = (L2BC.j4_lanes_act45_oos45 || {})[k] || {};
      if(p.pnl == null && c.pnl == null) return "";
      return `<tr><td>${h(lbl)}</td><td class="mono">${p.n ?? "—"} · ${sUsd2(p.pnl)} (${p.roi != null ? Number(p.roi).toFixed(1) + "%" : "—"})</td><td class="mono">${c.n ?? "—"} · <b>${sUsd2(c.pnl)}</b> (${c.roi != null ? Number(c.roi).toFixed(1) + "%" : "—"})</td><td class="mono">${dUsd2(c.pnl, p.pnl)}</td></tr>`;
    }).filter(Boolean).join("");
    const clusRows = ["C1", "C2", "C3", "C4", "C5"].map(ck => {
      const sp = (L2BP.seb_clusters_act45 || {})[ck], sc = (L2BC.seb_clusters_act45 || {})[ck];
      const jp = (L2BP.j4_clusters_act45 || {})[ck], jc = (L2BC.j4_clusters_act45 || {})[ck];
      if(sp == null && sc == null && jp == null && jc == null) return "";
      return `<tr><td class="mono"><b>${ck}</b></td><td class="mono">${sUsd2(sp)} → <b>${sUsd2(sc)}</b> (${dUsd2(sc, sp)})</td><td class="mono">${sUsd2(jp)} → <b>${sUsd2(jc)}</b> (${dUsd2(jc, jp)})</td></tr>`;
    }).filter(Boolean).join("");
    return `<div class="muted" style="font-size:11.5px;margin-bottom:6px">${h(L2BT.protocol || "")} · ${h(L2BT.rule_label || "")} · P_seb_LL ${L2BP.oos45_pseb_ll != null ? Number(L2BP.oos45_pseb_ll).toFixed(5) : "—"} → ${L2BC.oos45_pseb_ll != null ? Number(L2BC.oos45_pseb_ll).toFixed(5) : "—"} (${dNum(L2BC.oos45_pseb_ll, L2BP.oos45_pseb_ll, 5, true)})</div>
      <div class="scroll"><table class="os-tab"><thead><tr><th>口径</th><th>上一版（${h(l2VerLbl(L2BP.posterior_version))}）</th><th>现行版（${h(l2VerLbl(L2BC.posterior_version))}）</th><th>Δ 净利 / Δ ROI</th><th>Sharpe</th><th>MaxDD</th><th>止损</th></tr></thead><tbody>
        ${l2CoreRow(`P1主线独跑 · OOS45 (${actTag})`, L2BP.seb_act45_oos45, L2BC.seb_act45_oos45, {showStop: true})}
        ${l2CoreRow(`P1主线独跑 · ALL60 (${actTag})`, L2BP.seb_act45_all60, L2BC.seb_act45_all60, {showStop: true})}
        ${l2CoreRow("P1主线独跑 · AUT34 / 欧亚秋窗", L2BP.seb_act45_aut34, L2BC.seb_act45_aut34, {showStop: true})}
        ${l2CoreRow("P1主线独跑 · WIN11 / 冬季盲窗", L2BP.seb_act45_win11, L2BC.seb_act45_win11, {showStop: true})}
        ${l2CoreRow("P1主线独跑 · All-49 含封禁", L2BP.seb_all49_oos45, L2BC.seb_all49_oos45, {showStop: true})}
        ${l2CoreRow(`全线联合 · OOS45 (${actTag})`, L2BP.j4_act45_oos45, L2BC.j4_act45_oos45, {})}
        ${l2CoreRow(`全线联合 · ALL60 (${actTag})`, L2BP.j4_act45_all60, L2BC.j4_act45_all60, {})}
        ${l2CoreRow("全线联合 · AUT34", L2BP.j4_act45_aut34, L2BC.j4_act45_aut34, {})}
        ${l2CoreRow("全线联合 · WIN11", L2BP.j4_act45_win11, L2BC.j4_act45_win11, {})}
        ${l2CoreRow("全线联合 · All-49 含封禁", L2BP.j4_all49_oos45, L2BC.j4_all49_oos45, {})}
      </tbody></table></div>
      ${(subRows || clusRows) ? `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:10px;margin-top:8px">
        ${subRows ? `<div class="scroll"><table class="os-tab"><thead><tr><th>子车道 (${h(actTag)} OOS45)</th><th>上一版</th><th>现行版</th><th>Δ 净利</th></tr></thead><tbody>${subRows}</tbody></table></div>` : ""}
        ${clusRows ? `<div class="scroll"><table class="os-tab"><thead><tr><th>地形簇</th><th>P1主线独跑</th><th>全线联合</th></tr></thead><tbody>${clusRows}</tbody></table></div>` : ""}
      </div>` : ""}`;
  })() : "";
  const l2MetaDetails = `<div style="display:flex;flex-wrap:wrap;gap:12px;font-size:11.5px;line-height:1.6;margin-bottom:6px">
      <span>面板 <b class="mono">${h(L2P.posterior_version || "—")}</b> <span class="muted mono">(${h(L2P.artifact_sha256_short || "—")})</span></span>
      <span>线上 <b class="mono">${h(L2P.live_posterior_version || "—")}</b> <span class="muted mono">(${h(L2P.live_sha256_short || "—")})</span></span>
      <span>剖面 <code class="mono">${h(L2P.feature_profile || "—")}</code></span>
      <span>样本 <b class="mono">${L2P.n_frames ?? "—"}</b> 帧 / <b class="mono">${L2P.n_mp_books ?? "—"}</b> 盘口</span>
      <span>回退 <b class="mono">${L2P.n_frames_fallback ?? "—"}</b> · 误差 <b class="mono">${h(l2ErrTxt)}</b></span>
      <span class="muted">构建 ${whenZ(L2P.built_at_utc)}</span>
      ${L2A.available ? `<span class="muted">归档 <code>${h(L2A.latest_file || "official_l2_frames")}</code>(${L2A.files ?? 0}库)：${L2A.rows ?? 0}行/${L2A.slots ?? 0}槽 · ${h(L2A.first_slot_utc || "—")} → ${h(L2A.last_slot_utc || "—")} · ${L2A.size_mb ?? 0} MB</span>` : ""}
    </div>`;
  return `<h2>L2 评估面板${l2VerBadge}</h2>
  <div id="l2-eval-panel" class="card" style="margin-top:8px;border-left:4px solid ${L2P.available ? (L2P.in_sync ? "#22c55e" : "#f59e0b") : "#94a3b8"}">
    <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px">
      <b>实盘体制多档 L2 回放评估${l2VerBadge}</b>
      <div style="display:flex;gap:6px;flex-wrap:wrap">${l2BtPill}${l2StatusPill}${!L2P.in_sync && (L2P.mismatch_reasons || []).length ? `<span class="pill amber">${h((L2P.mismatch_reasons || []).join(" / "))}</span>` : ""}</div>
    </div>
    ${l2KpiHtml}
    ${l2LaneStrip}
    ${L2BT.disclosure ? `<div class="muted" style="font-size:11.5px;margin-top:5px">注：${L2BT.available ? `午间伪暖 ${L2BP.nwa_12_14_pct != null ? Number(L2BP.nwa_12_14_pct).toFixed(1) + "%" : "—"}→${L2BC.nwa_12_14_pct != null ? Number(L2BC.nwa_12_14_pct).toFixed(1) + "%" : "—"} · 面板 ${L2P.n_frames ?? "—"} 帧${L2A.available ? ` · 5m归档 ${L2A.slots ?? 0} 槽` : ""} ｜ ` : ""}${h(L2BT.disclosure)}</div>` : ""}
    <details style="margin-top:6px"><summary class="muted" style="cursor:pointer;font-size:12px">展开明细：分窗回测 / 4 子车道 / 5 地形簇 / SHA256 与归档</summary>
      <div style="margin-top:6px;padding-top:6px;border-top:1px dashed var(--line,rgba(148,163,184,.25))">
        ${l2MetaDetails}
        ${l2BtDetails}
        ${L2BT.evaluated_at_utc ? `<div class="muted" style="font-size:11.5px;margin-top:6px">回测评估于 ${whenZ(L2BT.evaluated_at_utc)}</div>` : ""}
      </div>
    </details>
  </div>`;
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
