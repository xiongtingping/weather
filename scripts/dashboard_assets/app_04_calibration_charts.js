function pcRates(s){
  const said = (s.a || 0) + (s.c || 0), rained = (s.a || 0) + (s.b || 0);
  return {said: said ? s.a / said : null, caught: rained ? s.a / rained : null, said_n: said, rained_n: rained};
}
function precipLeadChart(def, Q){
  const leads = PC_LEAD_ORDER.map(k => [(Q.leads || []).find(l => l.key === k), (def.leads || {})[k]]).filter(([l, s]) => l && s && s.n);
  if(!leads.length) return "";
  const W = 380, H = 132, L = 30, B = 22, T = 10, bw = 22, gw = (W - L - 8) / leads.length;
  const y = v => T + (H - T - B) * (1 - v);
  let g = [0, 0.5, 1].map(v => `<line x1="${L}" x2="${W - 4}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)"/><text x="${L - 4}" y="${y(v) + 3}" text-anchor="end" font-size="9" fill="var(--muted)">${Math.round(100 * v)}%</text>`).join("");
  leads.forEach(([l, s], i) => {
    const r = pcRates(s), cx = L + gw * i + gw / 2;
    [["said", "var(--th-claim)", -1], ["caught", "var(--series-3)", 1]].forEach(([k, col, side]) => {
      const v = r[k]; if(v == null) return;
      const x = cx + (side < 0 ? -bw - 1 : 1);
      g += `<rect x="${x}" y="${y(v)}" width="${bw}" height="${(y(0) - y(v)).toFixed(1)}" rx="2" fill="${col}"><title>${h(l.label)} · ${k === "said" ? `模型说下的 ${r.said_n} 天里真下了` : `真下了的 ${r.rained_n} 天里模型说过`} ${Math.round(100 * v)}%</title></rect>`
        + `<text x="${x + bw / 2}" y="${y(v) - 3}" text-anchor="middle" font-size="9.5" fill="var(--text)">${Math.round(100 * v)}</text>`;
    });
    g += `<text x="${cx}" y="${H - 6}" text-anchor="middle" font-size="10" fill="var(--muted)">${h(l.label)}</text>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" style="max-width:${W}px" role="img" aria-label="各提前量的两个比例">${g}</svg>
    <div class="pc-key"><span><i style="background:var(--th-claim)"></i>模型说下 → 真下了</span><span><i style="background:var(--series-3)"></i>真下了 → 模型说过</span></div>`;
}
function precipDefCard(def, Q){
  const leads = (Q.leads || []).map(l => ({...l, s: (def.leads || {})[l.key]})).filter(l => l.s);
  const short = def.key === "mm" ? `美国 ASOS ${def.stations_eligible} 站 · 报文雨量 ≥${h(Q.threshold_mm)} mm` : `全部 ${def.stations_eligible} 站 · 报文有没有降水`;
  const head = `<div class="kpi-l" title="${attr(def.label + "：" + def.note)}">${def.key === "mm" ? "①" : "②"} ${short}</div>`;
  if(!leads.length) return `<div class="card">${head}<div class="muted">还没有可配对的站日。</div></div>`;
  const today = leads.find(l => l.key === "same_day") || leads[0], s = today.s, r = pcRates(s);
  const pct = v => v == null ? "—" : Math.round(100 * v) + "%";
  const big = `<div class="pc-big">
      <div><div class="muted">模型说会下（≥${h(Q.threshold_mm)} mm）</div><div class="pc-bv" style="color:var(--th-claim)">${pct(r.said)}</div><div class="muted">的日子真下了 · ${r.said_n} 天</div></div>
      <div><div class="muted">真下了雨</div><div class="pc-bv" style="color:var(--series-3)">${pct(r.caught)}</div><div class="muted">的日子模型说过 · ${r.rained_n} 天</div></div>
    </div><div class="muted sd-sub">${h(today.label)} · ${s.n} 个站日 · 命中 ${s.a} · 空报 ${s.c} · 漏报 ${s.b} · 正确否定 ${s.d}</div>`;
  let best = leads[0];
  leads.forEach(l => { if((l.s.n || 0) > (best.s.n || 0)) best = l; });
  const nav = `<nav class="daytabs">${leads.map(l => `<button type="button" data-day="${attr(l.key)}"
    data-active="${l.key === best.key ? "1" : ""}" title="${attr(l.note)}">${h(l.label)}
    <span class="muted">${l.s.n} 站日</span></button>`).join("")}</nav>`;
  const panes = leads.map(l => `<div data-daypane="${attr(l.key)}"${l.key === best.key ? "" : " hidden"}>${
    precipPane(l, def, Q)}</div>`).join("");
  return `<div class="card">${head}${big}${precipLeadChart(def, Q)}
    <details style="margin-top:6px"><summary class="muted">明细：六项评分、逐站、逐日核对</summary>
    <div data-daytabs="precip-${attr(def.key)}" data-remember="1">${nav}${panes}</div></details></div>`;
}
function precipScores(){
  const Q = D.precip_classification || {};
  const title = `<h2>降水分类评分：模型说的雨，站上到底下没下</h2>`;
  if(!Q.available) return title + `<div class="card muted">这一轮没有生成（${h(Q.reason || "缺物理表版本或报文归档")}）。</div>`;
  const sub = `<p class="sub" title="${attr(`预报＝辐射降温项读的同一张物理表里 Open-Meteo 的逐日降水量（聚合转发，只作参考协变量，${Q.stations_with_forecast} 站）；观测＝站点当地日内的官方 METAR/SPECI；每个提前量是版本表上的一个 as-of 切点${Q.open_days ? "；还没过完的当地日 " + Q.open_days + " 个不配对" : ""}。`)}">模型（Open-Meteo 当日雨量）对官方报文 · 只读数，不进 P0/P0-M/P1</p>`;
  return title + sub + `<div class="grid pc-defs">${(Q.definitions || []).map(def => precipDefCard(def, Q)).join("")}</div>`;
}
const BOX_KIND = {
  audit:  {tone:"#d2a8ff", word:"读数"},
  live:   {tone:"#79c0ff", word:"在用"},
  stage:  {tone:"#f0883e", word:"后段"},
  shadow: {tone:"#8b949e", word:"影子"},
};
// ---------------------------------------------------------------------------
// 单站日面板 (user 2026-10-05: ZUUU 单站每日的概率分布——模型 run 与权重、温度竖排
// 的分布、均值桶/众数桶对市场、P0→P0-M→P1 三阶段变化、温度桶概率趋势，只显示今日
// 与次日；含 TAF、METAR、辐射偏移、云雨；均值、方差、离散度；篮子保本计算器；本区
// 自动刷新与一键刷新).  Not part of the page render: the panel fetches the control
// server's read-only GET /api/station-day (bayes_basket_target.station_day_board),
// so it moves every minute while the rest of the page waits for its render.
const SD = {station:"ZUUU", data:null, err:null, timer:null, busy:false, polling:false,
  every:30, fetchedAt:null, checkedAt:null, calc:{}, pendingRender:false, skyHist:{}, skyHistSeq:0};
try{ const raw = localStorage.getItem("sd-every"); const v = Number(raw); if(raw != null && raw !== "" && [0, 15, 30, 60].includes(v)) SD.every = v; }catch(e){}
try{ const s = localStorage.getItem("sd-station"); if(s && /^[A-Z]{4}$/.test(s)) SD.station = s; }catch(e){}
// The calculator's inputs, the trend choices: kept for this tab, so a reload
// (the board's hot update) puts them back (user 2026-10-05「不要整页刷新渲染，丢失视角和输入」).
try{ const kept = JSON.parse(sessionStorage.getItem("sd-state") || "null");
  if(kept && kept.station === SD.station){ SD.dayTab = kept.dayTab || null; SD.calc = kept.calc || {};
    // A read's note describes that read: after a reload it is history and
    // read as current (a 01:48Z timeout kept reappearing at 03:53Z).  The
    // figures it filled stay.
    Object.values(SD.calc).forEach(c => { if(c) delete c.holdNote; }); } }catch(e){}
try{ const h = JSON.parse(sessionStorage.getItem("sd-cmp-hidden") || "null"); if(h && typeof h === "object") SD.cmpHidden = h; }catch(e){}
function sdSave(){
  try{ sessionStorage.setItem("sd-state", JSON.stringify({station:SD.station, dayTab:SD.dayTab, calc:SD.calc})); }catch(e){}
}
const SD_COL = {"P0":"#58a6ff", "P0-M":"#d29922", "P1":"#3fb950", "LEGACY_P1":"#6e7781", "MKT":"#f778ba", "DET":"#a0522d", "MB":"#0b7285", "MOS":"#c2255c", "METAR":"#6e7781", "TX":"#9775fa", "WRF":"#0e9f6e", "BM":"#e36209"};
const sdEsc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]);
const sdPc = (v, d) => v == null || !isFinite(v) ? "—" : (100 * v).toFixed(d == null ? 1 : d) + "%";
const sdN = (v, d) => v == null || !isFinite(v) ? "—" : Number(v).toFixed(d == null ? 2 : d);
const sdSg = (v, d) => v == null || !isFinite(v) ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(d == null ? 2 : d);
function sdLocal(t, withDay){
  if(!t || !SD.data) return "—";
  try{
    return new Intl.DateTimeFormat("zh-CN", {timeZone: SD.data.timezone, hour12:false,
      ...(withDay ? {month:"2-digit", day:"2-digit"} : {}), hour:"2-digit", minute:"2-digit"})
      .format(new Date(t)).replace(/\//g, "-");
  }catch(e){ return String(t).slice(5, 16); }
}
function sdAgo(t){
  const s = (Date.now() - new Date(t).getTime()) / 1000;
  if(!isFinite(s)) return "—";
  return s < 90 ? Math.round(s) + " 秒前" : s < 5400 ? Math.round(s / 60) + " 分钟前" : (s / 3600).toFixed(1) + " 小时前";
}

// Staleness on the probability cards (user 2026-10-09「改为距现在的时间陈旧度，
// 比如38m、1h等」): "38m", "1h", "2h 05m"; the absolute time stays in the
// tooltip.  The cards redraw only on new probabilities, so a 30-second
// ticker keeps every such span moving between redraws.
function sdSpan(seconds){
  const m = Math.floor(Math.abs(seconds) / 60);
  if(m < 1) return "<1m";
  if(m < 60) return m + "m";
  const h = Math.floor(m / 60), r = m % 60;
  return r ? `${h}h ${String(r).padStart(2, "0")}m` : `${h}h`;
}
function sdAgeText(el){
  const t = new Date(el.dataset.at).getTime();
  if(!isFinite(t)) return "—";
  const s = (Date.now() - t) / 1000;
  if(el.classList.contains("sd-left")) return s < 0 ? "还剩 " + sdSpan(s) : "已过期 " + sdSpan(s);
  if(el.classList.contains("sd-bare")) return sdSpan(s);  // the card's corner: the span alone
  return sdSpan(s) + " 前";
}
function sdAgeSpan(at, cls){
  if(!at) return "—";
  const el = {dataset:{at}, classList:{contains: c => cls.split(" ").includes(c)}};
  return `<span class="${cls}" data-at="${sdEsc(at)}" title="${sdEsc(sdLocal(at, true))}">${sdAgeText(el)}</span>`;
}
function sdTickAges(){
  document.querySelectorAll("#sd-body .sd-age, #sd-body .sd-left").forEach(el => { el.textContent = sdAgeText(el); });
}

// The fleet's skew -- today's tally and the settled history -- on its own
// board (user 2026-10-18「把全队 48 站 · 偏态（均值对众数）移出站点看板区，单独一个
// 板块」).  Its data rides the station board's read, so sdRender fills it.
function fleetShapePanel(){
  return `<h2>全队偏态：均值对众数</h2><div id="fs-body"><div class="muted">读取中…</div></div>`;
}
function modeAgreementPanel(){
  return `<h2>众数同桶命中率</h2><div id="ma-body"><div class="muted">读取中…</div></div>`;
}
function stationDayPanel(){
  setTimeout(sdBoot, 0);
  if(!SD.ageTimer) SD.ageTimer = setInterval(() => { if(!document.hidden) sdTickAges(); }, 30000);
  const opts = [[15,"15 秒"],[30,"30 秒"],[60,"1 分钟"],[0,"关"]]
    .map(([v, l]) => `<option value="${v}"${v === SD.every ? " selected" : ""}>${l}</option>`).join("");
  return `<h2>站点看板：${sdEsc(SD.station)} 昨日 / 今日 / D+1 / D+2 的概率分布</h2>
  <div class="sd-ctl">
    <label>站点 <input id="sd-station" value="${sdEsc(SD.station)}" maxlength="4" size="5"></label>
    <label title="按这个间隔只问一次「有没有新的已提交概率或新报文」（每天一次索引查找）；有新的 P0/P0-M/P1、METAR/SPECI 或 TAF 才重读并重画，盘口随之一起刷新">自动刷新：有更新才刷新，检查间隔 <select id="sd-every">${opts}</select></label>
    <span id="sd-status" class="muted">读取中…</span>
    <button type="button" id="sd-refresh" class="sd-btn sd-refresh-main">⟳ 立即刷新</button>
  </div>
  <div id="sd-body"></div>`;
}

// Every station, one row per region (user 2026-10-10「单站日增加：Manila」「增加所有站，
// 按照区域分区，比如欧洲、美国、亚洲等」): the list is the payload's ``fleet``
// (the settlement-source contract's cities), kept from the last read so a
// switch does not blank it; any other station still by its code.
try{ const f = JSON.parse(localStorage.getItem("sd-fleet") || "null"); if(Array.isArray(f)) SD.fleet = f; }catch(e){}
// The selected station on the nav bar (user 2026-10-18「当选择了对应站点的时候，
// 导航栏里的站点看板同步显示所选的站点名字」): its city name from the fleet, the
// code where the fleet has not been read yet.
function sdStationName(){
  const r = (SD.fleet || []).find(x => x.station_id === SD.station);
  return r && r.name ? r.name : SD.station;
}
function sdCurrentDayObj(){
  const d = SD.data;
  const days = (d && d.available && d.station_id === SD.station && Array.isArray(d.days)) ? d.days : [];
  return days.find(x => x.event_date === SD.dayTab)
    || days.find(x => x.role === "today")
    || days[0]
    || null;
}
function sdCurrentP0Summary(){
  const day = sdCurrentDayObj();
  const p0 = day && day.stages ? day.stages.P0 : null;
  const st = (p0 && p0.stats) || {};
  let tempC = st.mean_c != null ? Number(st.mean_c)
    : (p0 && p0.model_center_c != null ? Number(p0.model_center_c)
      : (day && day.hourly_sky && day.hourly_sky.temp_ref_p0_mu_c != null ? Number(day.hourly_sky.temp_ref_p0_mu_c) : null));
  let eventDate = (day && day.event_date) || "";
  if((tempC == null || !isFinite(tempC)) && SD.skyFast && SD.skyFast.station_id === SD.station){
    const mu = SD.skyFast.hourly_sky && SD.skyFast.hourly_sky.temp_ref_p0_mu_c;
    if(mu != null && isFinite(Number(mu))){
      tempC = Number(mu);
      eventDate = SD.skyFast.event_date || eventDate;
    }
  }
  if(tempC == null || !isFinite(tempC)) return null;
  const modeC = p0 && typeof sdContinuousModeC === "function" ? sdContinuousModeC(p0) : null;
  const tipParts = [`${eventDate || "当日"} P0 均值 ${sdTemp(tempC, 2, day)}`];
  if(modeC != null && isFinite(modeC)) tipParts.push(`连续众数 ${sdTemp(modeC, 2, day)}`);
  if(st.mode) tipParts.push(`众数桶 ${st.mode}${st.mode_p != null ? " " + sdPc(st.mode_p, 1) : ""}`);
  return {tempC, text: sdTemp(tempC, 2, day), tip: tipParts.join(" · ")};
}
function sdCurrentSebSummary(){
  const day = sdCurrentDayObj();
  const eventDate = (day && day.event_date) || "";
  const p1 = day && day.stages ? day.stages.P1 : null;
  const seb = (p1 && p1.seb) || {};
  let tempC = seb.mixture_mu_lock_c != null ? Number(seb.mixture_mu_lock_c)
    : (seb.mu_fut_c != null ? Number(seb.mu_fut_c)
      : (seb.raw_expected_tmax_c != null ? Number(seb.raw_expected_tmax_c) : null));
  if(tempC == null || !isFinite(tempC)) return null;
  const tipParts = [`${eventDate || "当日"} SEB-BSM 综合物理中心 ${sdTemp(tempC, 2, day)}`];
  if(seb.raw_expected_tmax_c != null && isFinite(Number(seb.raw_expected_tmax_c))){
    tipParts.push(`物理预期 ${sdTemp(Number(seb.raw_expected_tmax_c), 2, day)}`);
  }
  return {tempC, text: sdTemp(tempC, 2, day), tip: tipParts.join(" · ")};
}
function sdCurrentP1Summary(){
  const day = sdCurrentDayObj();
  const eventDate = (day && day.event_date) || "";
  const p1 = day && day.stages ? day.stages.P1 : null;
  const st = (p1 && p1.stats) || {};
  let tempC = st.mean_c != null ? Number(st.mean_c)
    : (p1 && p1.model_center_c != null ? Number(p1.model_center_c) : null);
  if(tempC == null || !isFinite(tempC)) return null;
  const tipParts = [`${eventDate || "当日"} P1 均值 ${sdTemp(tempC, 2, day)}`];
  if(st.mode) tipParts.push(`众数桶 ${st.mode}${st.mode_p != null ? " " + sdPc(st.mode_p, 1) : ""}`);
  return {tempC, text: sdTemp(tempC, 2, day), tip: tipParts.join(" · ")};
}
function sdCurrentMarketSummary(){
  const day = sdCurrentDayObj();
  const eventDate = (day && day.event_date) || "";
  const mk = day && day.market ? day.market : null;
  const st = (mk && mk.stats) || {};
  const mode = st.mode || (day && day.obs_vs_fc_shift && day.obs_vs_fc_shift.reading && day.obs_vs_fc_shift.reading.mkt_mode_bucket) || null;
  if(!mode) return null;
  const tipParts = [`${eventDate || "当日"} 市场众数桶 ${mode}${st.mode_p != null ? " " + sdPc(st.mode_p, 1) : ""}`];
  if(st.mean_c != null && isFinite(Number(st.mean_c))) tipParts.push(`市场均值 ${sdTemp(Number(st.mean_c), 2, day)}`);
  return {mode: String(mode), text: String(mode), tip: tipParts.join(" · ")};
}
function sdCurrentExecLanesSummary(){
  const day = sdCurrentDayObj();
  if(!day) return null;
  const O = day.obs_vs_fc_shift || {};
  const liveObsS = (typeof D !== "undefined" && D && D.obs_vs_fc_shift_lane && D.obs_vs_fc_shift_lane.settings) || {};
  const S = {...(O.settings || {}), ...liveObsS};
  const R = O.reading || {};
  const p1 = day.stages ? day.stages.P1 : null;
  const seb = (p1 && p1.seb) || {};
  const HS = (typeof D !== "undefined" && D && D.seb_edge_stop_lane && D.seb_edge_stop_lane.settings) || {};
  const evH = R.evidence_hour != null ? Number(R.evidence_hour)
    : (p1 && p1.evidence_hour != null ? Number(p1.evidence_hour) : null);
  if(evH == null || !isFinite(evH)) return null;
  const baseA = new Set((S.entry_local_hours_a || [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17]).map(Number).filter(Number.isFinite));
  const hrsB = new Set((S.entry_local_hours_b || [9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]).map(Number).filter(Number.isFinite));
  const hrsM = new Set((HS.entry_local_hours || [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]).map(Number).filter(Number.isFinite));
  const skyRows = (day.hourly_sky && Array.isArray(day.hourly_sky.rows)) ? day.hourly_sky.rows : [];
  const tauByH = new Map();
  for(const sr of skyRows){
    if(sr && sr.hour != null && sr.solar_tau != null && isFinite(Number(sr.solar_tau))){
      tauByH.set(Number(sr.hour), Number(sr.solar_tau));
    }
  }
  const curTau = seb.tau != null && isFinite(Number(seb.tau)) ? Number(seb.tau)
    : (R.tau != null && isFinite(Number(R.tau)) ? Number(R.tau)
      : (tauByH.has(evH) ? tauByH.get(evH) : null));
  const curH2p = seb.hours_to_peak != null && isFinite(Number(seb.hours_to_peak)) ? Number(seb.hours_to_peak) : null;
  const coolC = seb.cooling_from_peak_c != null ? Number(seb.cooling_from_peak_c) : (R.cooling_from_peak_c != null ? Number(R.cooling_from_peak_c) : null);
  const rmaxC = seb.rmax_c != null ? Number(seb.rmax_c) : (R.hard_bound_c != null ? Number(R.hard_bound_c) : null);
  const p0MuC = R.p0_mu_c != null ? Number(R.p0_mu_c) : null;
  const ovLockedA = coolC != null && rmaxC != null && p0MuC != null
    && isFinite(coolC) && isFinite(rmaxC) && isFinite(p0MuC)
    && coolC >= 0.80 - 1e-9 && (p0MuC - rmaxC) <= 0.80 + 1e-9;
  const minTauPosA = S.min_tau_pos_a != null && isFinite(Number(S.min_tau_pos_a)) ? Number(S.min_tau_pos_a) : 0.35;
  const minTauNegA = S.min_tau_neg_a != null && isFinite(Number(S.min_tau_neg_a)) ? Number(S.min_tau_neg_a) : minTauPosA;
  const minTauOpenA = Math.min(minTauPosA, minTauNegA);
  const maxTauA = S.max_tau_a != null && isFinite(Number(S.max_tau_a)) && Number(S.max_tau_a) > 0 ? Number(S.max_tau_a) : 0.50;
  const maxH2pPosA = (S.max_h2p_pos_a != null && isFinite(Number(S.max_h2p_pos_a)) && Number(S.max_h2p_pos_a) > 0) ? Number(S.max_h2p_pos_a) : null;
  const maxH2pNegA = (S.max_h2p_neg_a != null && isFinite(Number(S.max_h2p_neg_a)) && Number(S.max_h2p_neg_a) > 0) ? Number(S.max_h2p_neg_a) : null;
  const maxH2pOpenA = (maxH2pPosA != null && maxH2pNegA != null) ? Math.max(maxH2pPosA, maxH2pNegA) : (maxH2pPosA ?? maxH2pNegA);
  const tauOkA = curTau != null
    ? ((ovLockedA || S.enable_morning_solar_tau_gate_a === false || curTau >= minTauOpenA - 1e-9) && curTau < maxTauA - 1e-9)
    : (S.enable_morning_solar_tau_gate_a === false || (evH >= 10 && evH <= 12));
  const h2pOkA = maxH2pOpenA == null || ovLockedA || curH2p == null || curH2p <= maxH2pOpenA + 1e-9;
  const firstBucket = String(((day.axis || []).find(a => a && a.bucket) || {}).bucket || "");
  const dayUnitA = (typeof sdIsF === "function" && sdIsF(day))
    ? "F"
    : ((day && String(day.unit || "").toUpperCase() === "F") || firstBucket.includes("°F") ? "F" : "C");
  const unitOkA = !Array.isArray(S.allowed_units_a) || !S.allowed_units_a.length
    || S.allowed_units_a.some(u => String(u).trim().toUpperCase() === dayUnitA);
  const actA = S.enabled !== false && S.enable_sub_lane_a !== false && unitOkA && baseA.has(evH) && tauOkA && h2pOkA;

  const minTauB = S.min_tau_b != null && isFinite(Number(S.min_tau_b)) ? Number(S.min_tau_b) : 0.45;
  const nearOkB = S.near_peak_tau_b != null && S.near_peak_h2p_b != null && curTau != null && curH2p != null
    && curTau >= Number(S.near_peak_tau_b) - 1e-9 && curH2p <= Number(S.near_peak_h2p_b) + 1e-9;
  const tauOkB = curTau != null ? (curTau >= minTauB - 1e-9 || nearOkB) : (evH >= 14 && evH <= 16);
  const actB = S.enabled !== false && S.enable_sub_lane_b !== false && hrsB.has(evH) && tauOkB;

  const isNoctAdv = String(seb.peak_regime || "").toUpperCase() === "NOCTURNAL_WARM_ADV"
    || (seb.post_pk_adv != null && Number(seb.post_pk_adv) > 0.15);
  const frontalExemptM = !isNoctAdv && seb.p_peak_locked != null && Number(seb.p_peak_locked) >= 0.65 - 1e-9;
  const minTauM = HS.min_entry_tau != null && isFinite(Number(HS.min_entry_tau)) ? Number(HS.min_entry_tau) : 0.30;
  const maxH2pM = (HS.max_entry_hours_to_peak != null && isFinite(Number(HS.max_entry_hours_to_peak)) && Number(HS.max_entry_hours_to_peak) > 0)
    ? Number(HS.max_entry_hours_to_peak) : null;
  const tauOkM = frontalExemptM || curTau == null || curTau >= minTauM - 1e-9;
  const h2pOkM = frontalExemptM || maxH2pM == null || curH2p == null || curH2p <= maxH2pM + 1e-9;
  const actM = HS.enabled !== false && hrsM.has(evH) && tauOkM && h2pOkM;
  const shortNames = [], fullNames = [];
  if(actA){ shortNames.push("早盘A"); fullNames.push("早盘偏移A"); }
  if(actM){ shortNames.push("众数桶"); fullNames.push("众数桶车道"); }
  if(actB){ shortNames.push("双桶兜底"); fullNames.push("双桶兜底车道"); }
  const hh = `${String(evH).padStart(2, "0")}:00`;
  if(!shortNames.length){
    return {text: "待窗", tip: `${day.event_date || "当日"} ${hh} · 当前无生效中车道`};
  }
  return {
    text: shortNames.join("·"),
    tip: `${day.event_date || "当日"} ${hh} · 生效中：${fullNames.join("、")}`,
  };
}
function sdNavStation(){
  const name = sdStationName();
  document.querySelectorAll('[data-goto="sec-station-day"]').forEach(b => {
    b.textContent = `站点看板 · ${name}`;
    b.title = `站点看板：${name}（${SD.station}）`;
  });
  const p0 = sdCurrentP0Summary();
  document.querySelectorAll('button[data-sd-part=".sd-box-h|模型预测"]').forEach(b => {
    b.textContent = p0 ? `p0（${p0.text}）` : "p0";
    b.title = p0 ? `p0 · ${p0.tip}` : "p0";
  });
  const curDay = sdCurrentDayObj();
  const isYesterday = Boolean(curDay && curDay.role === "yesterday");
  const isFutureDay = Boolean(curDay && curDay.role && curDay.role !== "today" && curDay.role !== "yesterday");
  const seb = sdCurrentSebSummary();
  document.querySelectorAll('button[data-sd-part=".sd-box-h|SEB-BSM 盘中物理状态机"]').forEach(b => {
    b.textContent = seb ? `pseb（${seb.text}）` : "pseb";
    b.title = seb
      ? `pseb · ${seb.tip}${isYesterday ? "（昨日终版归档）" : ""}`
      : (isFutureDay ? `pseb · ${curDay.event_date || "当日"} 无实时状态机（点击跳转至 P1 区块）` : "pseb");
  });
  const p1 = sdCurrentP1Summary();
  document.querySelectorAll('button[data-sd-part=".sd-p1-hero-title|P1 概率"]').forEach(b => {
    b.textContent = p1 ? `p1（${p1.text}）` : "p1";
    b.title = p1 ? `p1 · ${p1.tip}` : "p1";
  });
  const execLanes = sdCurrentExecLanesSummary();
  document.querySelectorAll('button[data-sd-part=".sd-box-h|执行层"]').forEach(b => {
    b.textContent = execLanes ? `执行层（${execLanes.text}）` : "执行层";
    b.title = execLanes ? `执行层 · ${execLanes.tip}` : "执行层";
  });
  const mkt = sdCurrentMarketSummary();
  document.querySelectorAll('button[data-sd-part=".sd-market-h|市场和下单"]').forEach(b => {
    b.textContent = mkt ? `市场和下单（${mkt.text}）` : "市场和下单";
    b.title = mkt ? `市场和下单 · ${mkt.tip}` : "市场和下单";
  });
}
const SD_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
  "october", "november", "december"];
function sdMarketUrl(st, now){
  const r = (SD.fleet || []).find(x => x.station_id === st);
  if(!r || !r.city_slug) return null;
  let day = st === SD.station && SD.dayTab ? SD.dayTab : null;
  if(!day){
    const local = new Date((now || Date.now()) + Number(r.utc_offset_h || 0) * 3600e3);
    day = local.toISOString().slice(0, 10);
  }
  const [y, m, d] = day.split("-").map(Number);
  return `https://polymarket.com/event/highest-temperature-in-${r.city_slug}-on-${SD_MONTHS[m - 1]}-${d}-${y}`;
}
// Canonical station coordinates [lat, lon, timezone] fallback for real-time solar
// elevation rendering before /api/station-day refreshes localStorage sd-fleet.
const SD_COORDS = {
  CYYZ: [43.679, -79.629, "America/Toronto"],
  EDDM: [48.348, 11.813, "Europe/Berlin"],
  EFHK: [60.327, 24.957, "Europe/Helsinki"],
  EGLC: [51.505, 0.055, "Europe/London"],
  EHAM: [52.315, 4.79, "Europe/Amsterdam"],
  EPWA: [52.163, 20.961, "Europe/Warsaw"],
  FACT: [-33.965, 18.602, "Africa/Johannesburg"],
  KATL: [33.63, -84.442, "America/New_York"],
  KAUS: [30.183, -97.681, "America/Chicago"],
  KBKF: [39.713, -104.758, "America/Denver"],
  KDAL: [32.838, -96.836, "America/Chicago"],
  KDEN: [39.847, -104.656, "America/Denver"],
  KHOU: [29.646, -95.282, "America/Chicago"],
  KLAX: [33.938, -118.387, "America/Los_Angeles"],
  KLGA: [40.779, -73.88, "America/New_York"],
  KMIA: [25.788, -80.317, "America/New_York"],
  KORD: [41.96, -87.932, "America/Chicago"],
  KSEA: [47.445, -122.314, "America/Los_Angeles"],
  KSFO: [37.62, -122.366, "America/Los_Angeles"],
  LEMD: [40.466, -3.555, "Europe/Madrid"],
  LFPB: [48.967, 2.428, "Europe/Paris"],
  LIMC: [45.631, 8.728, "Europe/Rome"],
  LLBG: [32.011, 34.887, "Asia/Jerusalem"],
  LTAC: [40.128, 32.995, "Europe/Istanbul"],
  LTFM: [41.262, 28.74, "Europe/Istanbul"],
  MMMX: [19.436, -99.072, "America/Mexico_City"],
  MPMG: [8.967, -79.555, "America/Panama"],
  NZWN: [-41.331, 174.806, "Pacific/Auckland"],
  OEJN: [21.685, 39.166, "Asia/Riyadh"],
  OPKC: [24.902, 67.139, "Asia/Karachi"],
  RCSS: [25.069, 121.552, "Asia/Taipei"],
  RJTT: [35.553, 139.781, "Asia/Tokyo"],
  RKPK: [35.179, 128.938, "Asia/Seoul"],
  RKSI: [37.469, 126.451, "Asia/Seoul"],
  RPLL: [14.507, 121.004, "Asia/Manila"],
  SAEZ: [-34.822, -58.536, "America/Argentina/Buenos_Aires"],
  SBGR: [-23.432, -46.469, "America/Sao_Paulo"],
  UUWW: [55.592, 37.261, "Europe/Moscow"],
  VILK: [26.761, 80.889, "Asia/Kolkata"],
  WMKK: [2.747, 101.714, "Asia/Kuala_Lumpur"],
  WSSS: [1.368, 103.982, "Asia/Singapore"],
  ZBAA: [40.082, 116.603, "Asia/Shanghai"],
  ZGGG: [23.392, 113.307, "Asia/Shanghai"],
  ZGSZ: [22.639, 113.803, "Asia/Shanghai"],
  ZHHH: [30.783, 114.205, "Asia/Shanghai"],
  ZSPD: [31.146, 121.8, "Asia/Shanghai"],
  ZSQD: [36.362, 120.087, "Asia/Shanghai"],
  ZUCK: [29.718, 106.639, "Asia/Shanghai"],
  ZUUU: [30.576, 103.95, "Asia/Shanghai"],
};
const SD_SOLAR_STAGES = [
  {key: "pre_dawn", label: "日出前", short: "日出前", icon: "☾", col: "var(--sun-pre)"},
  {key: "rising", label: "升温上升", short: "升温", icon: "↗", col: "var(--sun-rise)"},
  {key: "peak", label: "正午峰值", short: "正午", icon: "☀", col: "var(--sun-peak)"},
  {key: "falling", label: "午后下降", short: "午后", icon: "↘", col: "var(--sun-fall)"},
  {key: "post_sunset", label: "日落后", short: "日落后", icon: "☽", col: "var(--sun-post)"},
];
const SD_SOLAR_STAGE_MAP = Object.fromEntries(SD_SOLAR_STAGES.map(s => [s.key, s]));
SD.pickMode = "solar";
SD.solarFold = false;
SD.stationQuery = "";
try{ const pm = localStorage.getItem("sd-pick-mode"); if(pm === "solar" || pm === "region") SD.pickMode = pm; }catch(e){}
try{ SD.solarFold = localStorage.getItem("sd-solar-fold") === "1"; }catch(e){}

function sdStationGeo(r){
  const fb = SD_COORDS[r.station_id];
  const lat = Number.isFinite(Number(r.lat)) ? Number(r.lat) : (fb ? fb[0] : (GEO[r.station_id] ? GEO[r.station_id][0] : null));
  const lon = Number.isFinite(Number(r.lon)) ? Number(r.lon) : (fb ? fb[1] : null);
  const tz = r.timezone || (fb ? fb[2] : null);
  return (lat != null && lon != null) ? {lat, lon, tz} : null;
}
function sdLocalClock(now, tz, utcOffsetH){
  if(tz){
    try{
      return new Intl.DateTimeFormat("zh-CN", {timeZone: tz, hour12: false, hour: "2-digit", minute: "2-digit"}).format(now);
    }catch(e){}
  }
  if(utcOffsetH != null && isFinite(Number(utcOffsetH))){
    const d = new Date(now.getTime() + Number(utcOffsetH) * 3600e3);
    return `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`;
  }
  return "—";
}
// NOAA Fourier-series solar elevation matching station_day_board._solar_cosz.
function sdSolarState(lat, lon, now){
  const dt = now || new Date();
  const startUtc = Date.UTC(dt.getUTCFullYear(), 0, 1);
  const yday = Math.floor((dt.getTime() - startUtc) / 86400000) + 1;
  const hour = dt.getUTCHours() + dt.getUTCMinutes() / 60 + dt.getUTCSeconds() / 3600;
  const gamma = (2 * Math.PI / 365) * (yday - 1 + (hour - 12) / 24);
  const decl = 0.006918 - 0.399912 * Math.cos(gamma) + 0.070257 * Math.sin(gamma)
    - 0.006758 * Math.cos(2 * gamma) + 0.000907 * Math.sin(2 * gamma)
    - 0.002697 * Math.cos(3 * gamma) + 0.00148 * Math.sin(3 * gamma);
  const eot = 229.18 * (0.000075 + 0.001868 * Math.cos(gamma) - 0.032077 * Math.sin(gamma)
    - 0.014615 * Math.cos(2 * gamma) - 0.040849 * Math.sin(2 * gamma));
  const solarMin = (((hour * 60 + eot + 4 * lon) % 1440) + 1440) % 1440;
  const ha = (solarMin / 4 - 180) * Math.PI / 180;
  const phi = lat * Math.PI / 180;
  const sinE = Math.sin(phi) * Math.sin(decl) + Math.cos(phi) * Math.cos(decl) * Math.cos(ha);
  const elevDeg = Math.asin(Math.max(-1, Math.min(1, sinE))) * 180 / Math.PI;
  const sinNoon = Math.sin(phi) * Math.sin(decl) + Math.cos(phi) * Math.cos(decl);
  const noonElevDeg = Math.asin(Math.max(-1, Math.min(1, sinNoon))) * 180 / Math.PI;
  const cosHa0 = -Math.tan(phi) * Math.tan(decl);
  let tau = null, trackX = solarMin / 1440;
  if(cosHa0 <= -1){
    tau = solarMin / 1440;
    trackX = 0.14 + 0.72 * tau;
  } else if(cosHa0 >= 1){
    trackX = solarMin < 720 ? 0.14 * (solarMin / 720) : 0.86 + 0.14 * ((solarMin - 720) / 720);
  } else {
    const ha0Deg = Math.acos(cosHa0) * 180 / Math.PI;
    const sunriseMin = 720 - 4 * ha0Deg;
    const sunsetMin = 720 + 4 * ha0Deg;
    if(elevDeg >= 0 && sunsetMin > sunriseMin){
      tau = Math.max(0, Math.min(1, (solarMin - sunriseMin) / (sunsetMin - sunriseMin)));
      trackX = 0.14 + 0.72 * tau;
    } else if(solarMin < 720){
      const frac = sunriseMin > 0 ? Math.max(0, Math.min(1, solarMin / sunriseMin)) : 0;
      trackX = 0.14 * frac;
    } else {
      const rem = 1440 - sunsetMin;
      const frac = rem > 0 ? Math.max(0, Math.min(1, (solarMin - sunsetMin) / rem)) : 1;
      trackX = 0.86 + 0.14 * frac;
    }
  }
  let stage;
  if(elevDeg < 0){
    stage = solarMin < 720 ? "pre_dawn" : "post_sunset";
  } else if(tau != null && tau >= 0.38 && tau <= 0.62){
    stage = "peak";
  } else {
    stage = solarMin < 720 ? "rising" : "falling";
  }
  return {elevDeg, noonElevDeg, solarMin, tau, trackX, stage};
}
function sdFmtDeg(v, digits){
  if(v == null || !isFinite(v)) return "—";
  const d = digits == null ? 0 : digits;
  const abs = Math.abs(v).toFixed(d);
  if(Number(abs) === 0) return "0°";
  return (v > 0 ? "+" : "−") + abs + "°";
}
function sdSolarFleet(now){
  const dt = now || new Date();
  const fleet = SD.fleet || [];
  return fleet.map(r => {
    const geo = sdStationGeo(r);
    const solar = geo ? sdSolarState(geo.lat, geo.lon, dt) : null;
    const localTime = sdLocalClock(dt, geo && geo.tz, r.utc_offset_h);
    return {...r, geo, solar, localTime};
  });
}
function sdSolarTitle(item){
  const s = item.solar;
  const stMeta = s ? SD_SOLAR_STAGE_MAP[s.stage] : null;
  const parts = [`${item.name}（${item.station_id}）`];
  if(stMeta && s){
    parts.push(stMeta.label);
    parts.push(`当前太阳高度角 ${sdFmtDeg(s.elevDeg, 1)}`);
    parts.push(`今日正午最高 ${sdFmtDeg(s.noonElevDeg, 1)}`);
  }
  if(item.localTime && item.localTime !== "—") parts.push(`当地 ${item.localTime}`);
  if(sdTropical(item.station_id)) parts.push("热带站（回归线以内）");
  parts.push("单击切换 · 双击打开市场盘口");
  return parts.join(" · ");
}
function sdSolarHudText(item){
  if(!item) return "";
  const s = item.solar;
  const stMeta = s ? SD_SOLAR_STAGE_MAP[s.stage] : null;
  if(!s || !stMeta) return `${item.name}（${item.station_id}）`;
  const tauTxt = s.tau != null ? ` · 日程 ${Math.round(s.tau * 100)}%` : "";
  return `${item.name} ${item.station_id} · ${stMeta.icon}${stMeta.label} · 当前 ${sdFmtDeg(s.elevDeg, 1)} · 正午最高 ${sdFmtDeg(s.noonElevDeg, 1)}${tauTxt} · 当地 ${item.localTime}`;
}
function sdSolarTrackSvg(items){
  const W = 1120, H = 98, padL = 14, padR = 32, plotW = W - padL - padR;
  const yTop = 20, yHoriz = 72, yBot = 92;
  const xOf = tx => padL + Math.max(0, Math.min(1, tx)) * plotW;
  const yOf = deg => {
    const c = Math.max(-75, Math.min(86, deg));
    return c >= 0 ? yHoriz - (c / 86) * (yHoriz - yTop) : yHoriz + (-c / 75) * (yBot - yHoriz);
  };
  const xRise = xOf(0.14), xPeakL = xOf(0.14 + 0.72 * 0.38), xNoon = xOf(0.50);
  const xPeakR = xOf(0.14 + 0.72 * 0.62), xSet = xOf(0.86);
  const counts = {pre_dawn: 0, rising: 0, peak: 0, falling: 0, post_sunset: 0};
  const pts = [];
  items.forEach(item => {
    if(!item.solar) return;
    counts[item.solar.stage] = (counts[item.solar.stage] || 0) + 1;
    pts.push({
      item,
      x: xOf(item.solar.trackX),
      y: yOf(item.solar.elevDeg),
      isSel: item.station_id === SD.station,
    });
  });
  // Reference solar elevation curve (schematic 48° noon arch above horizon, night dip below).
  const refPts = [];
  for(let i = 0; i <= 80; i++){
    const tx = i / 80;
    let deg;
    if(tx < 0.14){
      deg = -34 * Math.cos((tx / 0.14) * (Math.PI / 2));
    } else if(tx <= 0.86){
      deg = 48 * Math.sin(((tx - 0.14) / 0.72) * Math.PI);
    } else {
      deg = -34 * Math.sin(((tx - 0.86) / 0.14) * (Math.PI / 2));
    }
    refPts.push(`${i === 0 ? "M" : "L"}${xOf(tx).toFixed(1)},${yOf(deg).toFixed(1)}`);
  }
  const zones = [
    {key: "pre_dawn", x0: padL, x1: xRise, fill: "var(--sun-zone-pre)", label: "☾ 日出前"},
    {key: "rising", x0: xRise, x1: xPeakL, fill: "var(--sun-zone-rise)", label: "↗ 升温上升"},
    {key: "peak", x0: xPeakL, x1: xPeakR, fill: "var(--sun-zone-peak)", label: "☀ 正午峰值"},
    {key: "falling", x0: xPeakR, x1: xSet, fill: "var(--sun-zone-fall)", label: "↘ 午后下降"},
    {key: "post_sunset", x0: xSet, x1: padL + plotW, fill: "var(--sun-zone-post)", label: "☽ 日落后"},
  ];
  let svg = "";
  // Soft tinted stage bands + top captions with live station counts.
  zones.forEach(z => {
    const zw = Math.max(0, z.x1 - z.x0);
    svg += `<rect x="${z.x0.toFixed(1)}" y="0" width="${zw.toFixed(1)}" height="${H}" fill="${z.fill}"/>`;
    const cx = (z.x0 + z.x1) / 2;
    const cnt = counts[z.key] || 0;
    svg += `<text x="${cx.toFixed(1)}" y="12" text-anchor="middle" class="sd-sun-zlab">${sdEsc(z.label)}${cnt ? ` (${cnt})` : ""}</text>`;
  });
  // Elevation reference lines (0°, 20°, 45°).
  [[45, "45°", "sd-sun-grid"], [20, "20°", "sd-sun-grid"], [0, "0°", "sd-sun-horiz"]].forEach(([deg, txt, cls]) => {
    const yy = yOf(deg).toFixed(1);
    svg += `<line x1="${padL}" x2="${padL + plotW}" y1="${yy}" y2="${yy}" class="${cls}"/>`;
    svg += `<text x="${padL + plotW + 4}" y="${(Number(yy) + 3).toFixed(1)}" class="sd-sun-ax">${txt}</text>`;
  });
  // Sunrise / Solar noon / Sunset vertical guides.
  const placed = [];
  [[xRise, "日出"], [xNoon, "正午"], [xSet, "日落"]].forEach(([xx, txt]) => {
    svg += `<line x1="${xx.toFixed(1)}" x2="${xx.toFixed(1)}" y1="16" y2="${H}" class="sd-sun-vguide"/>`;
    svg += `<text x="${xx.toFixed(1)}" y="${H - 4}" text-anchor="middle" class="sd-sun-mark">${txt}</text>`;
    placed.push({x0: xx - 16, x1: xx + 16, y0: H - 15, y1: H});
  });
  // Schematic solar trajectory curve.
  svg += `<path d="${refPts.join(" ")}" fill="none" class="sd-sun-arc"/>`;
  // Greedy collision-free inline labels: selected station first, then daytime stations.
  const labelFor = p => {
    const degTxt = sdFmtDeg(p.item.solar.elevDeg, 0);
    return p.isSel ? `${p.item.name} ${degTxt}` : p.item.name;
  };
  const tryPlace = (p, force) => {
    const txt = labelFor(p);
    const bw = txt.length * 8.8 + (p.isSel ? 14 : 8);
    const bh = 14;
    const candidates = [
      {lx: p.x, ly: p.y - 8, anchor: "middle"},
      {lx: p.x + 8, ly: p.y + 3.5, anchor: "start"},
      {lx: p.x - 8, ly: p.y + 3.5, anchor: "end"},
      {lx: p.x, ly: p.y + 15, anchor: "middle"},
    ];
    for(const c of candidates){
      const x0 = c.anchor === "middle" ? c.lx - bw / 2 : (c.anchor === "start" ? c.lx : c.lx - bw);
      const x1 = x0 + bw, y0 = c.ly - bh + 2, y1 = c.ly + 2;
      if(x0 < padL + 2 || x1 > padL + plotW - 2 || y0 < 16 || y1 > H - 2) continue;
      const hitBox = placed.some(b => !(x1 + 3 < b.x0 || x0 - 3 > b.x1 || y1 + 2 < b.y0 || y0 - 2 > b.y1));
      const hitDot = !force && pts.some(q => q !== p && q.x >= x0 - 5 && q.x <= x1 + 5 && q.y >= y0 - 5 && q.y <= y1 + 5);
      if((!hitBox && !hitDot) || force){
        placed.push({x0, x1, y0, y1});
        return {...c, txt, x0, y0, bw, bh};
      }
    }
    return null;
  };
  // Label selected station always, plus well-spaced daytime stations (keep night arcs clean).
  const labelOrder = [
    ...pts.filter(p => p.isSel),
    ...pts.filter(p => !p.isSel && p.item.solar.elevDeg >= 0).sort((a, b) => b.item.solar.elevDeg - a.item.solar.elevDeg),
  ];
  const labelBoxes = new Map();
  labelOrder.forEach(p => {
    const box = tryPlace(p, p.isSel);
    if(box) labelBoxes.set(p.item.station_id, box);
  });
  // Draw non-selected dots first, then selected dot on top.
  const drawOrder = [...pts.filter(p => !p.isSel), ...pts.filter(p => p.isSel)];
  drawOrder.forEach(p => {
    const st = p.item.station_id;
    const stMeta = SD_SOLAR_STAGE_MAP[p.item.solar.stage];
    const col = stMeta ? stMeta.col : "var(--accent)";
    const tip = sdSolarTitle(p.item);
    const lb = labelBoxes.get(st);
    svg += `<g class="sd-sun-pt${p.isSel ? " on" : ""}" data-sd-st="${sdEsc(st)}" data-sun-x="${p.x.toFixed(1)}" data-sun-y="${p.y.toFixed(1)}" data-sun-hud="${sdEsc(sdSolarHudText(p.item))}">`;
    svg += `<title>${sdEsc(tip)}</title>`;
    if(p.isSel){
      svg += `<line x1="${p.x.toFixed(1)}" x2="${p.x.toFixed(1)}" y1="${yHoriz}" y2="${p.y.toFixed(1)}" class="sd-sun-stem"/>`;
      svg += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="8.5" class="sd-sun-halo"/>`;
    }
    svg += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="8" fill="transparent"/>`;
    svg += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${p.isSel ? "4.6" : "3.5"}" fill="${p.isSel ? "var(--accent)" : col}" class="sd-sun-dot"/>`;
    if(lb){
      if(p.isSel){
        svg += `<rect x="${(lb.x0 - 2).toFixed(1)}" y="${(lb.y0 - 1).toFixed(1)}" width="${(lb.bw + 4).toFixed(1)}" height="${(lb.bh + 1).toFixed(1)}" rx="4" class="sd-sun-pill"/>`;
      }
      svg += `<text x="${lb.lx.toFixed(1)}" y="${lb.ly.toFixed(1)}" text-anchor="${lb.anchor}" class="sd-sun-lbl${p.isSel ? " on" : ""}">${sdEsc(lb.txt)}</text>`;
    }
    svg += `</g>`;
  });
  // Dynamic hover crosshair & ring (updated via JS on pointerover without full redraw).
  svg += `<g id="sd-sun-hover" style="display:none;pointer-events:none">
    <line id="sd-sun-hx" x1="0" x2="0" y1="15" y2="${H}" class="sd-sun-hover-line"/>
    <circle id="sd-sun-hr" cx="0" cy="0" r="7.5" class="sd-sun-hover-ring"/>
  </g>`;
  return `<svg class="sd-sun-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="全球站点实时太阳高度角轨迹位置">${svg}</svg>`;
}
function sdStationButton(item, showCode){
  const s = item.solar;
  const stage = s ? s.stage : "";
  const code = showCode ? `<span class="sd-st-code">${sdEsc(item.station_id)}</span>` : "";
  const deg = s ? `<span class="sd-st-deg">${sdFmtDeg(s.elevDeg, 0)}</span>` : "";
  const trop = sdTropical(item.station_id) ? `<span class="sd-st-trop">热带</span>` : "";
  const reportOnly = D.mos_bayes?.live?.metar_only_stations?.includes(item.station_id);
  const reportIcon = reportOnly ? '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" role="img" aria-label="仅用报文"><path d="M5 3h10l4 4v14H5zM14 3v5h5M8 12h8m-8 4h6"/></svg>' : "";
  return `<button type="button" class="sd-st-btn${item.station_id === SD.station ? " on" : ""}${stage ? " st-" + stage : ""}" data-sd-st="${sdEsc(item.station_id)}" data-sun-hud="${sdEsc(sdSolarHudText(item))}" title="${sdEsc(sdSolarTitle(item))}${reportOnly ? " · 仅用报文" : ""}">${sdEsc(item.name)}${reportIcon}${code}${deg}${trop}</button>`;
}
function sdMatchStation(item, q){
  if(!q) return true;
  const tokens = String(q).trim().toLowerCase().split(/\s+/).filter(Boolean);
  if(!tokens.length) return true;
  const slug = item.city_slug ? String(item.city_slug).toLowerCase() : "";
  const geo = sdStationGeo(item);
  const hay = [
    item.station_id,
    item.name,
    slug,
    slug.replace(/-/g, " "),
    item.region,
    geo && geo.tz ? String(geo.tz).replace(/[_/]/g, " ") : "",
  ].filter(Boolean).join(" ").toLowerCase();
  return tokens.every(t => hay.includes(t));
}
function sdRenderStationChips(items, query){
  const q = String(query || "").trim();
  const filtered = q ? items.filter(item => sdMatchStation(item, q)) : items;
  if(!filtered.length){
    const hint = /^[A-Za-z]{4}$/.test(q) ? "（按回车直接切换该 4 位代码）" : "";
    return `<span class="sd-st-empty muted">无匹配站点${hint}</span>`;
  }
  const showCode = !!q;
  if(SD.pickMode === "region"){
    const regions = [];
    filtered.forEach(item => { let g = regions.find(x => x[0] === item.region); if(!g) regions.push(g = [item.region, []]); g[1].push(item); });
    return regions.map(([name, list]) => `<span class="sd-st-reg">${sdEsc(name)}</span><div class="sd-st-row">${list.map(it => sdStationButton(it, showCode)).join("")}</div>`).join("");
  }
  const groups = SD_SOLAR_STAGES.map(st => ({
    stage: st,
    list: filtered.filter(x => x.solar && x.solar.stage === st.key).sort((a, b) => a.solar.trackX - b.solar.trackX),
  })).filter(g => g.list.length);
  const unknown = filtered.filter(x => !x.solar);
  if(unknown.length) groups.push({stage: {key: "unknown", short: "其他", icon: "·", col: "var(--muted)"}, list: unknown});
  return groups.map(g => `<span class="sd-st-reg sd-st-stage st-${g.stage.key}">${g.stage.icon}${sdEsc(g.stage.short)}</span><div class="sd-st-row">${g.list.map(it => sdStationButton(it, showCode)).join("")}</div>`).join("");
}
function sdStationPicker(){
  const fleet = SD.fleet || [];
  if(!fleet.length) return "";
  const now = new Date();
  const items = sdSolarFleet(now);
  const selItem = items.find(x => x.station_id === SD.station) || items[0];
  const defaultHud = selItem ? sdSolarHudText(selItem) : "";
  const hhmm = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
  const modeBtns = `<span class="sd-sun-ctl">
    <span class="sd-sun-hud" id="sd-sun-hud" data-default="${sdEsc(defaultHud)}">${sdEsc(defaultHud)}</span>
    <span class="sd-st-search-wrap"><input type="search" id="sd-st-search" class="sd-st-search" value="${sdEsc(SD.stationQuery || "")}" placeholder="搜索站点/代码 (如 WSSS)" autocomplete="off" spellcheck="false" aria-label="搜索站点或 ICAO 代码"></span>
    <span class="sd-sun-meta">实时 ${hhmm}</span>
    <button type="button" class="sd-sun-tog${SD.pickMode === "solar" ? " on" : ""}" data-sd-pick-mode="solar" title="按太阳实时轨迹阶段排列城市">太阳轨迹</button>
    <button type="button" class="sd-sun-tog${SD.pickMode === "region" ? " on" : ""}" data-sd-pick-mode="region" title="按地理大区排列城市">地区</button>
    <button type="button" class="sd-sun-tog" data-sd-solar-fold="1" title="${SD.solarFold ? "展开太阳轨迹高度角图" : "收起太阳轨迹高度角图"}">${SD.solarFold ? "展开轨迹" : "收起轨迹"}</button>
  </span>`;
  const arcBlock = SD.solarFold ? "" : `<div class="sd-sun-wrap">${sdSolarTrackSvg(items)}</div>`;
  const chipsHtml = sdRenderStationChips(items, SD.stationQuery);
  return `<div class="sd-sun-bar">${modeBtns}${arcBlock}<div class="sd-st-chips">${chipsHtml}</div></div>`;
}
function sdUpdateStationChips(){
  const pick = document.getElementById("sd-st-pick");
  const chips = pick && pick.querySelector(".sd-st-chips");
  if(!chips) return;
  chips.innerHTML = sdRenderStationChips(sdSolarFleet(new Date()), SD.stationQuery);
}
function sdRefreshStationPicker(){
  const pick = document.getElementById("sd-st-pick");
  if(!pick) return;
  const active = document.activeElement;
  if(SD.solarHovering || (active && active.id === "sd-st-search")){ SD.solarPendingRefresh = true; return; }
  SD.solarPendingRefresh = false;
  pick.innerHTML = sdStationPicker();
}
function sdSetSolarHover(st){
  const pick = document.getElementById("sd-st-pick");
  if(!pick) return;
  pick.querySelectorAll(".sd-st-btn.is-hov, .sd-sun-pt.is-hov").forEach(el => el.classList.remove("is-hov"));
  const hud = pick.querySelector("#sd-sun-hud");
  const hg = pick.querySelector("#sd-sun-hover");
  if(!st){
    if(hud) hud.textContent = hud.dataset.default || "";
    if(hg) hg.style.display = "none";
    return;
  }
  const btn = pick.querySelector(`.sd-st-btn[data-sd-st="${CSS.escape(st)}"]`);
  const pt = pick.querySelector(`.sd-sun-pt[data-sd-st="${CSS.escape(st)}"]`);
  if(btn) btn.classList.add("is-hov");
  if(pt) pt.classList.add("is-hov");
  const txt = (pt && pt.dataset.sunHud) || (btn && btn.dataset.sunHud) || "";
  if(hud && txt) hud.textContent = txt;
  if(hg && pt && pt.dataset.sunX && pt.dataset.sunY){
    const hx = pick.querySelector("#sd-sun-hx");
    const hr = pick.querySelector("#sd-sun-hr");
    if(hx){ hx.setAttribute("x1", pt.dataset.sunX); hx.setAttribute("x2", pt.dataset.sunX); }
    if(hr){ hr.setAttribute("cx", pt.dataset.sunX); hr.setAttribute("cy", pt.dataset.sunY); }
    hg.style.display = "";
  } else if(hg){
    hg.style.display = "none";
  }
}
// Tropical stations tagged in the picker (user 2026-10-18「站点看板标注热带站」),
// by the station table's own band: inside the tropic line, GEO latitude.
function sdTropical(st){ const g = GEO[st]; return !!g && bandOf(g[0]) === "热带"; }
function sdSwitchStation(v){
  if(SD.ordering || v === SD.station) return false;
  // The order results and holdings are the old station's (user 2026-10-18
  // 「切换站点后会有遗留购买记录」): dropped; a holdings read still running for
  // it is abandoned, and once the new station's data (a fresh book) is in,
  // the shown day's holdings are read (「切换站点后同步刷新盘口和持仓」).
  SD.station = v; SD.dayTab = null; SD.calc = {}; SD.data = null; SD.orders = {}; SD.building = false; SD.err = null; SD.skyToken = null; SD.skyFast = null; SD.skyHist = {}; SD.skyHistSeq = (SD.skyHistSeq || 0) + 1;
  if(SD.retryTimer){ clearTimeout(SD.retryTimer); SD.retryTimer = null; }
  SD.holding = false; SD.holdSeq = (SD.holdSeq || 0) + 1; SD.syncAfterSwitch = true;
  try{ localStorage.setItem("sd-station", v); }catch(err){}
  const input = document.getElementById("sd-station");
  if(input) input.value = v;
  SD.solarHovering = false;
  SD.stationQuery = "";
  const searchEl = document.getElementById("sd-st-search");
  if(searchEl){ searchEl.value = ""; searchEl.blur(); }
  sdRefreshStationPicker();
  const h2 = input && input.closest(".sec") && input.closest(".sec").querySelector("h2");
  if(h2) h2.textContent = `站点看板：${v} 昨日 / 今日 / D+1 / D+2 的概率分布`;
  sdRender();
  if(typeof window !== "undefined" && typeof window._psebSyncFromStationBoard === "function"){
    window._psebSyncFromStationBoard(v);
  }
  sdFetchSkyFast(false);
  sdFetch(false);
  return true;
}
function sdJumpToStation(v){
  const st = String(v || "").trim().toUpperCase();
  if(!/^[A-Z]{4}$/.test(st)) return false;
  const sec = document.getElementById("sec-station-day");
  const grp = sec && sec.closest(".group");
  if(grp && grp.hidden && grp.dataset.group){
    const tabBtn = document.querySelector(`nav.tabs button[data-tab="${grp.dataset.group}"]`);
    if(tabBtn) tabBtn.click();
  }
  if(st !== SD.station) sdSwitchStation(st);
  if(sec){
    const nav = document.querySelector(".nav");
    const offset = (nav ? nav.getBoundingClientRect().height : 0) + 10;
    const y = sec.getBoundingClientRect().top + window.scrollY - offset;
    window.scrollTo({top: Math.max(0, y), behavior: "smooth"});
  }
  return true;
}
function sdBoot(){
  const btn = document.getElementById("sd-refresh");
  if(!btn || btn.dataset.wired) return;
  btn.dataset.wired = "1";
  btn.addEventListener("click", () => { sdFetchSkyFast(true); sdFetch(true); });
  document.getElementById("sd-every").addEventListener("change", e => {
    SD.every = Number(e.target.value) || 0;
    try{ localStorage.setItem("sd-every", String(SD.every)); }catch(err){}
    sdSchedule();
  });
  document.getElementById("sd-station").addEventListener("change", e => {
    const v = String(e.target.value || "").trim().toUpperCase();
    if(!/^[A-Z]{4}$/.test(v) || !sdSwitchStation(v)) e.target.value = SD.station;
  });
  const pick = document.getElementById("sd-st-pick");
  if(pick){
    pick.addEventListener("click", e => {
      const mBtn = e.target.closest("[data-sd-pick-mode]");
      if(mBtn){
        const mode = mBtn.dataset.sdPickMode;
        if(mode === "solar" || mode === "region"){
          SD.pickMode = mode;
          try{ localStorage.setItem("sd-pick-mode", mode); }catch(err){}
          SD.solarHovering = false;
          sdRefreshStationPicker();
        }
        return;
      }
      const fBtn = e.target.closest("[data-sd-solar-fold]");
      if(fBtn){
        SD.solarFold = !SD.solarFold;
        try{ localStorage.setItem("sd-solar-fold", SD.solarFold ? "1" : "0"); }catch(err){}
        SD.solarHovering = false;
        sdRefreshStationPicker();
        return;
      }
      const b = e.target.closest("[data-sd-st]");
      if(b) sdSwitchStation(b.dataset.sdSt);
    });
    // A double click opens the station's market on Polymarket (user 2026-10-18
    // 「站点看板增加双击点击站点调整到对应的市场盘口」): the day showing for the
    // station on the board, else its local today.
    pick.addEventListener("dblclick", e => {
      const b = e.target.closest("[data-sd-st]");
      const url = b && sdMarketUrl(b.dataset.sdSt);
      if(url) window.open(url, "_blank", "noopener");
    });
    pick.addEventListener("pointerenter", () => { SD.solarHovering = true; });
    pick.addEventListener("pointerleave", () => {
      SD.solarHovering = false;
      sdSetSolarHover(null);
      if(SD.solarPendingRefresh) sdRefreshStationPicker();
    });
    pick.addEventListener("pointerover", e => {
      const b = e.target.closest("[data-sd-st]");
      sdSetSolarHover(b ? b.dataset.sdSt : null);
    });
    pick.addEventListener("focusin", e => {
      const b = e.target.closest("[data-sd-st]");
      if(b) sdSetSolarHover(b.dataset.sdSt);
    });
    pick.addEventListener("input", e => {
      if(e.target && e.target.id === "sd-st-search"){
        SD.stationQuery = e.target.value || "";
        sdUpdateStationChips();
      }
    });
    pick.addEventListener("keydown", e => {
      if(!e.target || e.target.id !== "sd-st-search") return;
      if(e.key === "Escape"){
        SD.stationQuery = "";
        e.target.value = "";
        sdUpdateStationChips();
        e.target.blur();
        return;
      }
      if(e.key === "Enter"){
        e.preventDefault();
        const q = String(e.target.value || "").trim();
        if(!q) return;
        const up = q.toUpperCase();
        const fleet = SD.fleet || [];
        const exact = fleet.find(x => x.station_id === up);
        const target = exact
          || fleet.find(x => sdMatchStation(x, q))
          || (/^[A-Z]{4}$/.test(up) ? {station_id: up} : null);
        if(target){
          if(target.station_id === SD.station){
            SD.stationQuery = "";
            e.target.value = "";
            sdUpdateStationChips();
            e.target.blur();
          } else {
            sdSwitchStation(target.station_id);
          }
        }
      }
    });
    pick.addEventListener("focusout", e => {
      sdSetSolarHover(null);
      if(e.target && e.target.id === "sd-st-search" && SD.solarPendingRefresh){
        setTimeout(() => {
          if(!SD.solarHovering && (!document.activeElement || document.activeElement.id !== "sd-st-search")){
            sdRefreshStationPicker();
          }
        }, 0);
      }
    });
  }
  const body = document.getElementById("sd-body");
  // Inputs live in the panel's own state, so a refresh redraws around them;
  // while a field has focus the redraw waits for it to blur.
  body.addEventListener("input", sdOnInput);
  body.addEventListener("change", sdOnInput);
  body.addEventListener("focusout", () => { if(SD.pendingRender) setTimeout(sdRender, 0); });
  body.addEventListener("click", sdOnClick);
  document.addEventListener("visibilitychange", () => { if(!document.hidden){ sdRefreshStationPicker(); sdFetchSkyFast(false); if(SD.every) sdPoll(); } });
  sdFetchSkyFast(false);
  sdFetch(false);
  sdSchedule();
  if(!SD.skyTimer) SD.skyTimer = setInterval(() => { if(!document.hidden) sdFetchSkyFast(false); }, 15000);
  if(!SD.solarTimer) SD.solarTimer = setInterval(() => { if(!document.hidden) sdRefreshStationPicker(); }, 60000);
}
// Monotonic freshness helpers so a stale /api/station-day snapshot can never
// overwrite newer METAR rows already delivered by /api/station-day-sky.
function sdMetarFreshness(dayObj){
  const list = Array.isArray(dayObj && dayObj.metar) ? dayObj.metar : [];
  let lastValid = "";
  for(const m of list){
    const v = String((m && (m.valid_at_utc || m.valid_at)) || "");
    if(v > lastValid) lastValid = v;
  }
  return {count: list.length, lastValid};
}
function sdCompareMetarFreshness(a, b){
  const fa = sdMetarFreshness(a), fb = sdMetarFreshness(b);
  if(fa.lastValid !== fb.lastValid) return fa.lastValid > fb.lastValid ? 1 : -1;
  if(fa.count !== fb.count) return fa.count > fb.count ? 1 : -1;
  return 0;
}
function sdMergeSkyFastIntoDay(tdy, sky, dataBuiltAt){
  if(!tdy || !sky || !sky.available) return false;
  if(tdy.event_date && sky.event_date && tdy.event_date !== sky.event_date) return false;
  const cmp = sdCompareMetarFreshness(sky, tdy);
  if(cmp < 0) return false;
  if(cmp === 0 && dataBuiltAt && sky.built_at_utc && String(sky.built_at_utc) < String(dataBuiltAt)){
    return false;
  }
  const prevSky = tdy.hourly_sky || {};
  const nextSky = Object.assign({}, sky.hourly_sky || {});
  if(nextSky.composite_tmax_shift == null && prevSky.composite_tmax_shift != null){
    nextSky.composite_tmax_shift = prevSky.composite_tmax_shift;
  }
  if(nextSky.temp_ref_mode !== "P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE"
      && prevSky.temp_ref_mode === "P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE"
      && Array.isArray(prevSky.rows) && Array.isArray(nextSky.rows)){
    const prevP0ByHour = new Map();
    for(const pr of prevSky.rows){
      const p0v = pr && pr.forecast ? pr.forecast.temp_c_p0 : null;
      if(p0v != null) prevP0ByHour.set(Number(pr.hour), p0v);
    }
    if(prevP0ByHour.size){
      nextSky.temp_ref_mode = prevSky.temp_ref_mode;
      nextSky.temp_ref_p0_mu_c = prevSky.temp_ref_p0_mu_c;
      nextSky.temp_ref_p0_checkpoint_id = prevSky.temp_ref_p0_checkpoint_id;
      nextSky.temp_ref_p0_decided_at_utc = prevSky.temp_ref_p0_decided_at_utc;
      nextSky.temp_ref_native_systems = prevSky.temp_ref_native_systems;
      nextSky.temp_ref_unavailable_reason = prevSky.temp_ref_unavailable_reason;
      nextSky.rows = nextSky.rows.map(nr => {
        const p0v = prevP0ByHour.get(Number(nr && nr.hour));
        if(p0v == null || !nr || !nr.forecast || nr.forecast.temp_c_p0 != null) return nr;
        return Object.assign({}, nr, {forecast: Object.assign({}, nr.forecast, {temp_c_p0: p0v})});
      });
    }
  }
  if(prevSky.forecast_sw_source === "pre_noon_ssot" && nextSky.forecast_sw_source !== "pre_noon_ssot"){
    nextSky.forecast_sw_mj = prevSky.forecast_sw_mj;
    nextSky.forecast_sw_changed_at_utc = prevSky.forecast_sw_changed_at_utc;
    nextSky.forecast_sw_source = prevSky.forecast_sw_source;
    nextSky.forecast_tmax_c = prevSky.forecast_tmax_c;
    nextSky.forecast_tmax_changed_at_utc = prevSky.forecast_tmax_changed_at_utc;
    nextSky.forecast_frozen = prevSky.forecast_frozen;
    nextSky.hourly_snapshot_overwritten = prevSky.hourly_snapshot_overwritten;
  }
  tdy.metar = sky.metar;
  tdy.hourly_sky = nextSky;
  tdy.running_high_c = sky.running_high_c;
  if(sky.precip_sat) tdy.precip_sat = sky.precip_sat;
  return true;
}
function sdMergeSkyFastIntoData(data, sky){
  if(!data || !data.available || !sky || !sky.available) return false;
  if(data.station_id !== sky.station_id) return false;
  const tdy = (data.days || []).find(x => x.event_date === sky.event_date || x.role === "today");
  return sdMergeSkyFastIntoDay(tdy, sky, data.built_at_utc);
}
// User 2026-12-05: 最高优先级独立拉取、刷新与就地渲染「逐小时天气实况与预报」（/api/station-day-sky）
function sdFetchSkyFast(force){
  if(SD.skyBusy) return;
  const reqStation = SD.station;
  if(!/^[A-Z]{4}$/.test(reqStation || "")) return;
  SD.skyBusy = true;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 12000);
  fetch(`http://127.0.0.1:8788/api/station-day-sky?station=${encodeURIComponent(reqStation)}${force ? "&force=1" : ""}`, {
    signal: controller.signal, cache: "no-store", priority: "high"
  })
    .then(r => r.ok ? r.json() : null)
    .then(j => {
      if(!j || !j.available || j.station_id !== SD.station) return;
      const changed = j.sky_token !== SD.skyToken;
      if(!SD.skyFast || SD.skyFast.station_id !== j.station_id || sdCompareMetarFreshness(j, SD.skyFast) >= 0){
        SD.skyFast = j;
      }
      const tdy = (SD.data && SD.data.station_id === reqStation && SD.data.available)
        ? (SD.data.days || []).find(x => x.event_date === j.event_date || x.role === "today")
        : null;
      const dataBehind = Boolean(tdy && sdCompareMetarFreshness(j, tdy) > 0);
      if(!changed && !dataBehind && SD.data && SD.data.station_id === reqStation) return;
      SD.skyToken = j.sky_token;
      sdApplySkyFast(j);
      sdNavStation();
    })
    .catch(() => {})
    .finally(() => { clearTimeout(timer); SD.skyBusy = false; });
}
function sdPatchSkySlot(slot, nextHtml){
  if(!slot || typeof nextHtml !== "string") return false;
  if(slot.__sdSkyHtml === nextHtml) return false;
  const openMap = {};
  slot.querySelectorAll("details[data-sd-fold]").forEach(el => {
    openMap[el.dataset.sdFold || ""] = Boolean(el.open);
  });
  const wraps = [...slot.querySelectorAll(".sd-sky-wrap")];
  const scrollLefts = wraps.map(el => el.scrollLeft);
  const oldBox = slot.querySelector(":scope > details.sd-skybox");
  if(oldBox){
    const tmp = document.createElement("div");
    tmp.innerHTML = nextHtml;
    const newBox = tmp.querySelector(":scope > details.sd-skybox");
    if(newBox){
      const oldMetar = oldBox.querySelector(":scope > .sd-metar-section");
      const newMetar = newBox.querySelector(":scope > .sd-metar-section");
      const keepMetar = Boolean(oldMetar && newMetar && oldMetar.innerHTML === newMetar.innerHTML);
      if(keepMetar) newMetar.replaceWith(oldMetar);
      oldBox.open = newBox.open;
      oldBox.replaceChildren(...newBox.childNodes);
      slot.__sdSkyHtml = nextHtml;
      slot.querySelectorAll("details[data-sd-fold]").forEach(el => {
        const k = el.dataset.sdFold || "";
        if(Object.prototype.hasOwnProperty.call(openMap, k)) el.open = openMap[k];
      });
      [...slot.querySelectorAll(".sd-sky-wrap")].forEach((el, i) => {
        if(i < scrollLefts.length && scrollLefts[i]) el.scrollLeft = scrollLefts[i];
      });
      return true;
    }
  }
  slot.innerHTML = nextHtml;
  slot.__sdSkyHtml = nextHtml;
  slot.querySelectorAll("details[data-sd-fold]").forEach(el => {
    const k = el.dataset.sdFold || "";
    if(Object.prototype.hasOwnProperty.call(openMap, k)) el.open = openMap[k];
  });
  [...slot.querySelectorAll(".sd-sky-wrap")].forEach((el, i) => {
    if(i < scrollLefts.length && scrollLefts[i]) el.scrollLeft = scrollLefts[i];
  });
  return true;
}
function sdSkyShiftDate(ymd, deltaDays){
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(ymd || ""));
  if(!m) return "";
  const dt = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + Number(deltaDays || 0)));
  const y = dt.getUTCFullYear();
  const mo = String(dt.getUTCMonth() + 1).padStart(2, "0");
  const da = String(dt.getUTCDate()).padStart(2, "0");
  return `${y}-${mo}-${da}`;
}
function sdRepaintSkySlot(baseDay){
  const body = document.getElementById("sd-body");
  if(!body || !SD.data || !SD.data.available) return;
  const day = (SD.data.days || []).find(x => x.event_date === baseDay);
  if(!day) return;
  const slot = body.querySelector(`.sd-sky-slot[data-sky-day="${CSS.escape(baseDay)}"]`);
  if(slot && typeof sdSky === "function") sdPatchSkySlot(slot, sdSky(day));
}
function sdSkyPickDay(baseDay, targetDate){
  const b = String(baseDay || "").trim();
  const t = String(targetDate || "").trim();
  if(!b || !/^\d{4}-\d{2}-\d{2}$/.test(t)) return;
  if(!SD.skyHist) SD.skyHist = {};
  if(t === b){
    delete SD.skyHist[b];
    SD.skyHistSeq = (SD.skyHistSeq || 0) + 1;
    sdRepaintSkySlot(b);
    return;
  }
  const reqStation = SD.station;
  if(!/^[A-Z]{4}$/.test(reqStation || "")) return;
  const seq = (SD.skyHistSeq || 0) + 1;
  SD.skyHistSeq = seq;
  SD.skyHist[b] = {date: t, loading: true, error: "", payload: null};
  sdRepaintSkySlot(b);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 20000);
  fetch(`http://127.0.0.1:8788/api/station-day-sky?station=${encodeURIComponent(reqStation)}&event_date=${encodeURIComponent(t)}`, {
    signal: controller.signal, cache: "no-store", priority: "high"
  })
    .then(r => r.json().then(j => ({ok: r.ok, j})))
    .then(({ok, j}) => {
      if(SD.station !== reqStation || SD.skyHistSeq !== seq) return;
      if(!ok || !j || j.error){
        SD.skyHist[b] = {date: t, loading: false, error: (j && j.error) || "读取历史实况失败", payload: null};
      } else {
        SD.skyHist[b] = {date: t, loading: false, error: "", payload: j};
      }
      sdRepaintSkySlot(b);
    })
    .catch(err => {
      if(SD.station !== reqStation || SD.skyHistSeq !== seq) return;
      const msg = err && err.name === "AbortError" ? "读取超时（20s）" : (err && err.message) || "控制服务未连接";
      SD.skyHist[b] = {date: t, loading: false, error: msg, payload: null};
      sdRepaintSkySlot(b);
    })
    .finally(() => { clearTimeout(timer); });
}
function sdSkyStepDay(baseDay, deltaDays){
  const b = String(baseDay || "").trim();
  if(!b) return;
  const cur = (SD.skyHist && SD.skyHist[b] && SD.skyHist[b].date) || b;
  const next = sdSkyShiftDate(cur, deltaDays);
  if(next) sdSkyPickDay(b, next);
}
function sdApplySkyFast(j){
  const body = document.getElementById("sd-body");
  if(!body) return;
  const d = SD.data;
  if(d && d.station_id === j.station_id && d.available){
    const tdy = (d.days || []).find(x => x.event_date === j.event_date || x.role === "today");
    if(tdy){
      if(!sdMergeSkyFastIntoDay(tdy, j, d.built_at_utc)) return;
      const hist = SD.skyHist && SD.skyHist[tdy.event_date];
      if(hist && hist.date && hist.date !== tdy.event_date) return;
      const slot = body.querySelector(`.sd-sky-slot[data-sky-day="${CSS.escape(tdy.event_date)}"]`);
      if(slot && typeof sdSky === "function"){
        sdPatchSkySlot(slot, sdSky(tdy));
      }
    }
  }
}
function sdSchedule(){
  if(SD.timer) clearInterval(SD.timer);
  SD.timer = SD.every ? setInterval(() => { if(!document.hidden) sdPoll(); }, SD.every * 1000) : null;
}
// The poll asks only for the probability token; a new committed envelope on
// either day is what triggers a rebuild (user 2026-10-05「概率有更新才刷新」).
function sdRequest(query){
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 28000);
  return fetch(`http://127.0.0.1:8788/api/station-day?${query}`, {signal:controller.signal, cache:"no-store"})
    .then(r => r.json().then(j => {
      if(!r.ok || !j || j.error) throw new Error((j && j.error) || ("HTTP " + r.status));
      return j;
    }))
    .finally(() => clearTimeout(timer));
}
function sdReadError(e){
  if(e && e.name === "AbortError") return "读取超时，将自动重试";
  return /Failed to fetch|NetworkError|Load failed/.test(String(e))
    ? "控制服务未连接（127.0.0.1:8788）" : String(e.message || e);
}
function sdPoll(){
  if(SD.busy || SD.polling) return;
  // A background build may finish without changing the probability token.
  // Re-read its result instead of leaving stale_busy on screen indefinitely.
  if(!SD.data || SD.data.cache === "stale_busy"){ sdFetch(false); return; }
  const station = SD.station;
  const data = SD.data;
  SD.polling = true;
  sdRequest(`station=${encodeURIComponent(station)}&token_only=1`)
    .then(j => {
      if(station !== SD.station || SD.data !== data) return;
      if(!j.token) throw new Error("未收到有效的更新标记");
      if(j.token !== SD.data.token){ SD.checkedAt = null; sdFetch(false); }
      else { SD.checkedAt = Date.now(); SD.err = null; sdStatus(); }
    })
    .catch(e => { if(station === SD.station && SD.data === data){ SD.err = sdReadError(e); sdStatus(); } })
    .finally(() => { SD.polling = false; });
}
function sdStatus(){
  const el = document.getElementById("sd-status");
  if(!el) return;
  if(SD.building){ el.innerHTML = `<span class="muted">正在首次加载 ${sdEsc(SD.station)} 数据，后台计算中，稍后自动显示…</span>`; return; }
  if(SD.err){ el.innerHTML = `<span class="down">读取失败：${sdEsc(SD.err)}</span>${SD.data ? "（下面是上一次的数据）" : ""}`; return; }
  if(!SD.data){ el.textContent = "读取中…"; return; }
  el.innerHTML = `数据构建于 ${sdLocal(SD.data.built_at_utc, true)}（当地，${sdAgo(SD.data.built_at_utc)}） · 读库 ${sdN(SD.data.build_sec, 2)} 秒 · ${
    SD.data.cache === "stale_busy" ? "后台重算中，显示上次数据" : SD.data.cache === "hit" ? "共享缓存" : "现读"}${SD.checkedAt ? ` · 上次检查 ${sdAgo(new Date(SD.checkedAt).toISOString())}：无更新` : ""}${SD.busy ? " · 刷新中…" : ""}`;
}
function sdFetch(force){
  if(SD.busy) return;
  if(SD.retryTimer){ clearTimeout(SD.retryTimer); SD.retryTimer = null; }
  const reqStation = SD.station;
  SD.busy = true; sdStatus();
  const btn = document.getElementById("sd-refresh");
  if(btn) btn.disabled = true;
  const prevData = SD.data;
  let needRender = false;
  sdRequest(`station=${encodeURIComponent(reqStation)}${force ? "&force=1" : ""}`)
    .then(j => {
      // A read for a station switched away from while it ran is dropped and re-read.
      if(j.station_id && j.station_id !== SD.station){ SD.reread = true; return; }
      if(j.building){
        SD.building = true; SD.err = null;
        if(!SD.data) needRender = true;
        SD.retryTimer = setTimeout(() => { SD.retryTimer = null; if(SD.station === reqStation && !SD.busy) sdFetch(false); }, 2500);
        return;
      }
      SD.building = false;
      if(j.cache === "stale_busy"){
        SD.retryTimer = setTimeout(() => { SD.retryTimer = null; if(SD.station === reqStation && !SD.busy) sdFetch(false); }, 4000);
      }
      const sameStaleSnapshot = Boolean(
        j.cache === "stale_busy" && prevData && prevData.station_id === j.station_id
        && prevData.token && j.token && prevData.token === j.token
        && prevData.built_at_utc === j.built_at_utc
      );
      const prevToday = (SD.data && SD.data.station_id === j.station_id && SD.data.available)
        ? (SD.data.days || []).find(x => x.role === "today")
        : null;
      SD.data = j; SD.err = null; SD.fetchedAt = Date.now(); SD.checkedAt = null;
      if(!sameStaleSnapshot) needRender = true;
      // Preserve newer METAR/sky observations from skyFast or previous render so stale
      // /api/station-day cache responses never revert a received report back to 「待发报」.
      sdMergeSkyFastIntoData(SD.data, SD.skyFast);
      if(prevToday && SD.data && SD.data.available){
        const curToday = (SD.data.days || []).find(x => x.event_date === prevToday.event_date || x.role === "today");
        if(curToday && sdCompareMetarFreshness(prevToday, curToday) > 0){
          curToday.metar = prevToday.metar;
          curToday.running_high_c = prevToday.running_high_c;
          if(prevToday.hourly_sky) curToday.hourly_sky = prevToday.hourly_sky;
          if(prevToday.precip_sat) curToday.precip_sat = prevToday.precip_sat;
        }
      }
      if(Array.isArray(j.fleet) && j.fleet.length && JSON.stringify(j.fleet) !== JSON.stringify(SD.fleet)){
        SD.fleet = j.fleet;
        try{ localStorage.setItem("sd-fleet", JSON.stringify(j.fleet)); }catch(e){}
        sdRefreshStationPicker();
      } })
    .catch(e => {
      const msg = sdReadError(e);
      if(SD.station === reqStation && /station-day 正在重算|读取超时/.test(msg) && !SD.data){
        SD.building = true; SD.err = null;
        SD.retryTimer = setTimeout(() => { SD.retryTimer = null; if(SD.station === reqStation && !SD.busy) sdFetch(false); }, 2500);
      } else {
        SD.building = false; SD.err = msg;
      }
      if(!SD.data) needRender = true;
    })
    .finally(() => { SD.busy = false; if(btn) btn.disabled = false;
      if(needRender) sdRender(); else sdStatus();
      if(SD.reread){ SD.reread = false; sdFetch(false); return; }
      if(SD.syncAfterSwitch && SD.data && SD.data.station_id === SD.station){
        SD.syncAfterSwitch = false;
        const shown = (SD.data.days || []).find(x => x.event_date === SD.dayTab);
        if(shown && (shown.available || ((shown.axis || []).length && (shown.market || {}).available))) sdLoadHoldings(shown.event_date);
      } });
}
function sdRender(){
  sdNavStation();
  const body = document.getElementById("sd-body");
  if(!body) return;
  const active = document.activeElement;
  if(active && body.contains(active) && /INPUT|SELECT/.test(active.tagName) && active.type !== "checkbox"){
    SD.pendingRender = true; sdStatus(); return;
  }
  SD.pendingRender = false;
  sdStatus();
  const d = SD.data;
  // User 2026-12-05: 最高优先渲染 #sd-body（含逐小时天气实况与预报），次要模型总览延后到下一帧
  const deferSecondary = () => {
    const maBody = document.getElementById("ma-body");
    if(maBody && d) maBody.innerHTML = sdModeAgreement(d.mode_agreement) || `<div class="muted">还没有读数</div>`;
    if(typeof sdRenderModelCurves === "function") sdRenderModelCurves();
  };
  if(!d){
    if(SD.skyFast && SD.skyFast.station_id === SD.station){ sdApplySkyFast(SD.skyFast); return; }
    body.innerHTML = ""; return;
  }
  if(!d.available){ body.innerHTML = `<div class="card muted">${sdEsc(d.station_id)}：${sdEsc(d.reason || "无数据")}</div>`; return; }
  // Today stays after its peak (user 2026-10-16 four days side by side); the
  // peak reading becomes a mark on its tab and a line on its card.
  const tdy = (d.days || []).find(x => x.role === "today");
  const pk = tdy && tdy.peak && tdy.peak.past ? {event_date: tdy.event_date, ...tdy.peak} : null;
  const pkMeta = (pk && pk.peak) || {};
  const pkIsH2p = pkMeta.source === "hours_to_peak_true" || pkMeta.source === "hours_to_peak";
  const pkDesc = pkIsH2p
    ? `原生 24h 曲线峰值在当地 ${sdEsc(pkMeta.peak_local || "—")}（h2p ${pkMeta.hours_to_peak != null ? Number(pkMeta.hours_to_peak).toFixed(2) + "h" : "—"}）`
    : `模型温度曲线最高点在当地 ${sdEsc(pkMeta.peak_local || "—")}（${sdTemp(pkMeta.curve_peak_c, 2, tdy)}，逐 3 小时曲线）`;
  const pastNote = pk ? `<div class="card muted sd-sub" style="margin:8px 0">今日 ${sdEsc(pk.event_date)} 已过峰：${pkDesc}，已报最高 <b>${
    sdTemp(pk.running_high_c, 2, tdy)}</b>，最新 METAR ${
    sdEsc(pk.latest_local || "—")} ${sdTemp(pk.latest_temp_c, 2, tdy)} 已回落。</div>` : "";
  // A redraw on new data keeps the reader where they were: the first panel
  // element on screen stays at the same height. Skip DOM geometry reads on
  // initial mount or station switch to avoid forced synchronous layout.
  const sameStationRedraw = body.dataset.sdStation === (d.station_id || "") && body.childElementCount > 0;
  const anchor = sameStationRedraw
    ? [...body.querySelectorAll(".sd-day, .sd-t, table, svg")].find(el => el.getBoundingClientRect().bottom > 0)
    : null;
  const anchorPath = anchor ? sdPathOf(anchor, body) : null;
  const anchorTop = anchor ? anchor.getBoundingClientRect().top : 0;
  // The two days as tabs (user 2026-10-06「tab形式，两个日期放在一起。tab切换」):
  // every card is drawn and the others hidden, so a switch keeps each day's
  // calculator as it was.
  const days = d.days || [];
  if(!days.some(x => x.event_date === SD.dayTab)) SD.dayTab = (days.find(x => x.role === "today") || days[0] || {}).event_date || null;
  const tabs = `<div class="sd-tabs" role="tablist">${days.map(x => `<button type="button" role="tab" class="sd-daytab${
      x.event_date === SD.dayTab ? " on" : ""}" data-sd-tab="${sdEsc(x.event_date)}" data-sd-role="${sdEsc(x.role)}" aria-selected="${x.event_date === SD.dayTab}">${
      SD_ROLE_WORD[x.role] || x.role} ${sdEsc(x.event_date.slice(5))}${
      x.available && x.head_stage ? ` <span class="muted">${sdEsc(x.head_stage)}</span>` : ""}${
      pk && x.role === "today" ? ` <span class="muted" title="${sdEsc(pastNote.replace(/<[^>]+>/g, ""))}">已过峰</span>` : ""}</button>`).join("")}</div>`;
  SD.skewSigma = (d.skew_history || {}).threshold_sigma ?? null;
  if(!SD.foldOpen){
    try{ SD.foldOpen = JSON.parse(sessionStorage.getItem("sd-fold-state") || "{}"); }
    catch(_e){ SD.foldOpen = {}; }
  }
  const sdFoldKey = (el) => {
    const dayEl = el.closest(".sd-day[data-day]");
    const stId = body.dataset.sdStation || (SD.data && SD.data.station_id) || SD.station || "";
    return `${stId}|${dayEl ? dayEl.dataset.day : ""}|${el.dataset.sdFold || ""}`;
  };
  const sdSaveFolds = () => {
    try{ sessionStorage.setItem("sd-fold-state", JSON.stringify(SD.foldOpen || {})); }catch(_e){}
  };
  if(!body.dataset.sdFoldBound){
    body.dataset.sdFoldBound = "1";
    body.addEventListener("toggle", (ev) => {
      const det = ev.target;
      if(det && det.tagName === "DETAILS" && det.dataset.sdFold){
        SD.foldOpen[sdFoldKey(det)] = Boolean(det.open);
        sdSaveFolds();
      }
    }, true);
  }
  if(body.dataset.sdStation){
    body.querySelectorAll("details[data-sd-fold]").forEach(el => {
      SD.foldOpen[sdFoldKey(el)] = Boolean(el.open);
    });
    sdSaveFolds();
  }
  const station = d.station_id || "";
  const preservedSkySlots = new Map();
  if(body.dataset.sdStation === station){
    body.querySelectorAll(".sd-sky-slot[data-sky-day]").forEach(el => {
      const dayKey = el.dataset.skyDay;
      if(dayKey) preservedSkySlots.set(dayKey, el);
    });
  }
  const buildDayInner = (x) => {
    let html = sdDay(x);
    if(pk && x.role === "today") html = html.replace("</h3>", "</h3>" + pastNote);
    return html;
  };
  const hydrateDayCard = (cardEl) => {
    if(!cardEl) return;
    if(preservedSkySlots.size){
      cardEl.querySelectorAll(".sd-sky-slot[data-sky-day]").forEach(newSlot => {
        const dayKey = newSlot.dataset.skyDay;
        const oldSlot = dayKey ? preservedSkySlots.get(dayKey) : null;
        if(!oldSlot) return;
        const nextHtml = newSlot.innerHTML;
        if(oldSlot.__sdSkyHtml === nextHtml || oldSlot.innerHTML === nextHtml){
          oldSlot.__sdSkyHtml = nextHtml;
          newSlot.replaceWith(oldSlot);
        } else {
          newSlot.__sdSkyHtml = nextHtml;
        }
      });
    } else {
      cardEl.querySelectorAll(".sd-sky-slot[data-sky-day]").forEach(s => { s.__sdSkyHtml = s.innerHTML; });
    }
    if(typeof window.sdMountSebNative === "function" && station === SD.station){
      const sebHost = cardEl.querySelector(".sd-seb-native-host");
      if(sebHost) window.sdMountSebNative(sebHost, station, sebHost.dataset.sebDay || (tdy && tdy.event_date) || "");
    }
    cardEl.querySelectorAll("details[data-sd-fold]").forEach(el => {
      const k = sdFoldKey(el);
      if(Object.prototype.hasOwnProperty.call(SD.foldOpen, k)){
        el.open = Boolean(SD.foldOpen[k]);
      } else {
        el.open = true;
      }
      if(el.open && el.dataset.lazyId && typeof mountLazyNode === "function") mountLazyNode(el);
    });
    if(typeof openAllDetailsIn === "function") openAllDetailsIn(cardEl);
  };
  // Only render the active day tab synchronously; other days mount on first
  // tab click and then remain in the DOM so calculator inputs survive switches.
  SD._dayBuilders = Object.create(null);
  days.forEach(x => {
    SD._dayBuilders[x.event_date] = () => {
      const tmp = document.createElement("div");
      tmp.innerHTML = buildDayInner(x);
      return tmp.firstElementChild;
    };
  });
  SD._hydrateDayCard = hydrateDayCard;
  body.innerHTML = tabs + days.map(x => (
    x.event_date === SD.dayTab
      ? buildDayInner(x)
      : `<div class="sd-day card" data-day="${sdEsc(x.event_date)}" data-sd-lazy="1" hidden></div>`
  )).join("");
  body.dataset.sdStation = station;
  const activeCard = body.querySelector(`.sd-day[data-day="${SD.dayTab}"]`);
  hydrateDayCard(activeCard);
  requestAnimationFrame(() => {
    sdCmpScrollRestore();
    if(anchorPath){
      const again = sdFromPath(anchorPath, body);
      if(again) window.scrollBy(0, again.getBoundingClientRect().top - anchorTop);
    }
    if(typeof window.__boardRestoreAnchor === "function") window.__boardRestoreAnchor();
    setTimeout(deferSecondary, 0);
  });
}
function sdEnsureDayMounted(dateKey){
  if(!dateKey || !SD._dayBuilders || !SD._dayBuilders[dateKey]) return;
  const body = document.getElementById("sd-body");
  if(!body) return;
  const placeholder = body.querySelector(`.sd-day[data-day="${dateKey}"][data-sd-lazy="1"]`);
  if(!placeholder) return;
  const fresh = SD._dayBuilders[dateKey]();
  delete SD._dayBuilders[dateKey];
  if(!fresh) return;
  fresh.hidden = placeholder.hidden;
  placeholder.replaceWith(fresh);
  if(typeof SD._hydrateDayCard === "function") SD._hydrateDayCard(fresh);
}
// 曲线汇总 opens on its day (the right end) and keeps where the reader
// scrolled it -- counted from the right, so new hours do not shift it --
// across the redraw every refresh does and across day tabs.
function sdCmpScrollRestore(){
  SD.cmpFromRight = SD.cmpFromRight || {};
  document.querySelectorAll("#sd-body .sd-cmp-scroll").forEach(el => {
    if(!el.clientWidth) return;
    // Unscrolled yet: open with "now" near the right edge (a day ahead is all
    // future to the right of it); else where the reader left it.
    const saved = SD.cmpFromRight[el.dataset.day], svg = el.querySelector("svg[data-xnow]");
    el.scrollLeft = saved == null && svg ? Math.max(0, Number(svg.dataset.xnow) - el.clientWidth + 160)
      : Math.max(0, el.scrollWidth - el.clientWidth - (saved || 0));
  });
}
if(typeof document !== "undefined") document.addEventListener("scroll", e => {
  const el = e.target;
  if(!el || !el.classList || !el.classList.contains("sd-cmp-scroll") || !el.clientWidth) return;
  SD.cmpFromRight = SD.cmpFromRight || {};
  SD.cmpFromRight[el.dataset.day] = el.scrollWidth - el.clientWidth - el.scrollLeft;
}, true);
function sdPathOf(el, root){
  const path = [];
  for(let n = el; n && n !== root; n = n.parentElement) path.unshift([...n.parentElement.children].indexOf(n));
  return path;
}
function sdFromPath(path, root){
  let n = root;
  for(const i of path){ n = n && n.children[i]; }
  return n || null;
}

// ---------------------------------------------------------------------------
// One day.
function sdSeries(day){
  const out = [];
  ["P0", "P1"].forEach(s => {
    const e = (day.stages || {})[s];
    if(!e) return;
    const label = s === "P1" && e.probability_method === "P0_MOS_BAYES" ? "P1 (P0＋MOS)" : s + " 概率";
    out.push({key:s, label, vector:e.vector, stats:e.stats, at:e.decided_at_utc, version:e.version});
  });
  const m = day.market || {};
  if(m.available && m.stats) out.push({key:"MKT", label:"市场", vector:m.vector, stats:m.stats, at:m.observed_at_utc});
  return out;
}
// Tropical rules (user 2026-10-18「把热带站的规律在热带站显示评判出来」「热带站增加
// 一个过去15天的最高温曲线」): station_day_board._tropical_rules -- the day
// read against docs/research/tropical_tmax_regimes_20261018, never a
// probability (the market had these readings by 10:00).  The verdict and its
// historical rates lead; the readings sit under it; the fifteen-day maxima are
// drawn with the base and its ±1 lines.
function sdTropicalCurve(T){
  const H = (T.history || []).filter(h => h.tmax_c != null);
  if(H.length < 2) return "";
  const pts = H.map(h => ({d: h.date, v: h.tmax_c}));
  if(T.running_high_c != null) pts.push({d: "当日", v: T.running_high_c, live: true});
  const vals = pts.map(p => p.v).concat(T.base_c == null ? [] : [T.base_c - 1, T.base_c + 1]);
  const lo = Math.min(...vals) - 0.5, hi = Math.max(...vals) + 0.5;
  const W = 300, Hh = 96, L = 26, R = 6, Tp = 6, B = 16;
  const x = i => L + (W - L - R) * i / (pts.length - 1), y = v => Tp + (Hh - Tp - B) * (hi - v) / (hi - lo);
  let g = "";
  if(T.base_c != null){
    g += `<rect x="${L}" y="${y(T.base_c + 0.5).toFixed(1)}" width="${W - L - R}" height="${(y(T.base_c - 0.5) - y(T.base_c + 0.5)).toFixed(1)}" fill="var(--muted)" opacity=".12"/>`;
    [[T.base_c + 1, "var(--amber)"], [T.base_c - 1, SD_COL.P0]].forEach(([v, c]) =>
      g += `<line x1="${L}" x2="${W - R}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}" stroke="${c}" stroke-dasharray="3 3" opacity=".7"/>`);
  }
  const span = Math.max(1e-6, hi - lo);
  const rawStep = span / 4.5;
  const step = [1, 2, 3, 5, 10].find(s => s >= rawStep) || Math.ceil(rawStep);
  const firstTick = Math.ceil(lo / step) * step;
  for(let v = firstTick; v <= hi + 1e-6; v += step){
    g += `<text x="${L - 4}" y="${(y(v) + 3).toFixed(1)}" font-size="9" text-anchor="end" fill="var(--muted)">${Math.round(sdTempNum(v))}</text>`;
  }
  const done = pts.filter(p => !p.live);
  g += `<polyline points="${done.map((p, i) => `${x(i).toFixed(1)},${y(p.v).toFixed(1)}`).join(" ")}" fill="none" stroke="var(--text)" stroke-width="1.4"/>`;
  pts.forEach((p, i) => {
    const c = T.base_c == null ? "var(--text)" : p.v <= T.base_c - 1 ? SD_COL.P0 : p.v >= T.base_c + 1 ? "var(--amber)" : "var(--text)";
    g += `<circle cx="${x(i).toFixed(1)}" cy="${y(p.v).toFixed(1)}" r="${p.live ? 4 : 3}" fill="${p.live ? "none" : c}" stroke="${c}" stroke-width="1.5"><title>${sdEsc(p.live ? `当日已报最高 ${sdTemp(p.v, 1)}（盘中，未结算）` : `${p.d} 最高 ${sdTemp(p.v, 1)}`)}</title></circle>`;
  });
  [0, pts.length - 1].forEach(i => g += `<text x="${x(i).toFixed(1)}" y="${Hh - 3}" font-size="9" text-anchor="${i ? "end" : "start"}" fill="var(--muted)">${sdEsc(pts[i].live ? "当日" : String(pts[i].d).slice(5))}</text>`);
  return `<svg class="sd-svg" viewBox="0 0 ${W} ${Hh}" preserveAspectRatio="xMinYMin meet" role="img" aria-label="过去 15 天最高温">${g}</svg>`;
}
function sdTropicalRules(day){
  const T = day.tropical;
  if(!T) return "";
  const col = T.verdict === "偏降温" ? SD_COL.P0 : T.verdict === "偏突破" ? "var(--amber)" : "var(--muted)";
  const R = T.rates || {};
  const pr = k => R[k] ? `降 ${R[k][0]}% · 破 ${R[k][1]}%` : "";
  const row = (lab, val, k, tip) => `<div class="sd-tr-row" title="${sdEsc(tip || "")}"><span class="muted">${lab}</span><b class="mono">${val}</b><span class="muted mono">${pr(k)}</span></div>`;
  const ma = T.morning_anom_c, pa = T.prev_anom_c;
  const mk = ma == null ? null : ma <= -1 ? "morning_cold" : ma >= 1 ? "morning_warm" : "morning_usual";
  const pk = pa == null ? null : pa <= -1 ? "prev_low" : pa >= 1 ? "prev_high" : "prev_usual";
  const rows = [
    row("基准（前 10 天中位）", T.base_c == null ? "—" : sdTemp(T.base_c, 0, day), "base", `降温日＝最高温 ≤ ${sdTemp(T.cool_at_or_below_c, 0, day)}，突破日＝≥ ${sdTemp(T.warm_at_or_above_c, 0, day)}`),
    row("昨天", T.prev_c == null ? "未结算" : `${sdTemp(T.prev_c, 0, day)}（${sdTempDiffV(pa, 0, day)}）`, pk),
    row("早上 8–9 点", ma == null ? (T.morning_due ? "10 点前到" : "—") : sdTempSg(ma, 1, day), mk, "对前 10 天同时段的中位"),
    // Daytime rain only (user 2026-10-18「只统计白天开始的降雨，夜里的残雨不算"10 点前下雨"」).
    // A payload from before the change (no day_from_local) still counts the night: old words.
    row(T.day_from_local ? `${sdEsc(T.day_from_local)}–10 点下雨` : "10 点前下雨", T.rain_before_10 ? "是" : "否", T.rain_before_10 ? "rain_lt10" : null,
      T.night_wet_local ? `夜里 ${T.night_wet_local} 起的降水不计（${T.day_from_local} 前的残雨）` : ""),
    row(T.day_from_local ? "今天白天首次降水/雷暴" : "今天首次降水/雷暴", T.first_wet_local || "暂无", null,
      T.day_from_local ? `实况报文，自 ${T.day_from_local} 起算；13 点前开始：降温 55–75%；16 点后：突破 40–43%` : "13 点前开始：降温 54–75%；16 点后或无：突破 41–46%"),
    ...(T.night_wet_local ? [row("夜雨（不计）", T.night_wet_local, null, "日出前的降水不进入判定")] : []),
    `<div class="sd-tr-row"><span class="muted">本月常年</span><b class="mono"></b><span class="muted mono">降 ${T.month[0]}% · 破 ${T.month[1]}%</span></div>`,
  ].join("");
  // Only WSSS/WMKK were tested against the market (the study's 五); the
  // stations added later say so (user 2026-10-18 扩站).
  const tip = T.market_checked === false
    ? `2022–2026 本站 IEM 报文得出的规律（四条判据成立才显示）；未检验市场是否已计入，这里只解释当天、不是概率（${T.research}）`
    : `2022–2026 两站逐年前推得出的规律；市场在当地 10 点已计入这些信号（10-18 检验无增量），这里只解释当天、不是概率（${T.research}）`;
  return `<div class="sd-evidence-card sd-tropical" style="--c:${col};margin-top:8px" title="${sdEsc(tip)}">
    <div class="sd-mc-h"><span class="sd-mc-t">热带规律 · ${sdEsc(T.station_id)}</span></div>
    <div class="sd-tr-grid"><div><div class="sd-tr-verdict" style="color:${col}">${sdEsc(T.verdict)}</div>
      <div class="mono sd-tr-pct"><span style="color:${SD_COL.P0}">降温 ${T.cool_pct}%</span> · <span style="color:var(--amber)">突破 ${T.warm_pct}%</span></div>
      <div class="muted sd-sub">依据：${sdEsc(T.basis)}</div>${rows}</div>
    <div><div class="muted sd-sub">过去 15 天最高温（虚线＝突破线 / 降温线，灰带＝基准，空心＝当日已报最高）</div>${sdTropicalCurve(T)}</div></div></div>`;
}
// Four local days (user 2026-10-16「同时展示过去一天、今天、d+1、d+2的日期」).
const SD_ROLE_WORD = {yesterday:"昨日", today:"今日", ahead:"D+1", ahead2:"D+2"};
function sdDay(day){
  const roleWord = SD_ROLE_WORD[day.role] || day.role;
  // No envelope: only the probability parts are missing; the reports, TAF,
  // rain and read-only models still draw (user 2026-10-18「不要影响其他内容显示，
  // 比如taf、metar、实况等」).  An older payload carries none of them.
  if(!day.available) return `<div class="sd-day card" data-day="${sdEsc(day.event_date)}"><h3>${roleWord} ${sdEsc(day.event_date)}
      <span class="muted sd-sub">${day.running_high_c != null ? `已报最高 <b>${sdTemp(day.running_high_c, 0, day)}</b> · ` : ""}这一天还没有任何已提交的概率信封，下面是实况、TAF、云雨与只读模型。</span></h3>
    ${sdTropicalRules(day)}
    ${"metar" in day ? `<div class="sd-four${sdWrf(day) ? " sd-five" : ""}">${sdLegacyMosP1(day)}${sdLegacyP1(day)}${sdDeterministic(day)}${sdMemberBayes(day)}${sdMos(day)}${sdWrf(day)}${sdTafMetar(day)}</div>${sdEvidence(day)}` : ""}
    ${(day.axis || []).length && (day.market || {}).available ? sdMarketBox(sdCalc(day)) : ""}
  </div>`;
  const head = (day.stages || {})[day.head_stage] || {};
  const isSebHead = day.head_stage === "P1" && (head.probability_method === "P0_SEB_BAYES" || String(head.version || "").startsWith("p0_seb_bayes_"));
  const isMosHead = day.head_stage === "P1" && (head.probability_method === "P0_MOS_BAYES" || isSebHead);
  const headLabel = isSebHead ? "P1（P0＋SEB）" : isMosHead ? "P1（P0＋MOS）" : day.head_stage;
  return `<div class="sd-day card" data-day="${sdEsc(day.event_date)}">
    <h3>${roleWord} ${sdEsc(day.event_date)} <span class="pill">当日口径 ${sdEsc(headLabel)}</span>
      <span class="sd-decided">最新决策 <b>${sdLocal(head.decided_at_utc, true)}</b> ${sdAgeSpan(head.decided_at_utc, "sd-age")}</span>
      <span class="muted sd-sub">${[
      day.running_high_c != null ? `已报最高 <b>${sdTemp(day.running_high_c, 0, day)}</b>` : "",
      head.fresh_until_utc ? `信封有效至 ${sdLocal(head.fresh_until_utc, true)}${isMosHead ? "（零宽限）" : ""}` : ""].filter(Boolean).join(" · ")}</span></h3>
    ${sdChain(day)}
    <!-- 各阶段统计表与它的说明不再显示 (user 2026-11-06 「这块内容不显示」) -->
    ${sdEvidence(day)}
    ${sdMarketBox(sdCalc(day))}
  </div>`;
}

// The chain cards' trend badge, top right (user 2026-11-06 「生产链 温度卡右上角增加一个趋势徽章（变冷、变暖、持平）」):
// the latest update's move, the same ±0.05°C line the per-system arrows use.
function sdTrendBadge(d, tip){
  if(d == null || !isFinite(d)) return "";
  const k = d >= 0.05 ? "warm" : d <= -0.05 ? "cold" : "flat";
  return `<span class="sd-trend-badge sd-trend-${k}" title="${sdEsc(`${tip}：${sdTempSg(d, 2)}`)}">${{warm: "↑ 变暖", cold: "↓ 变冷", flat: "→ 持平"}[k]}</span>`;
}
const SD_MOS_SAT_NAME = {
  jaxa_himawari_l3_swr: "JAXA Himawari（原生）",
  lsa_saf_iodc_mdssftd: "EUMETSAT IODC（原生）",
  himawari_l1b_heliosat_v1: "Himawari-9 L1b 反演（NOAA）",
  eumetsat_lsa_saf_iodc: "EUMETSAT IODC（Open-Meteo）",
  dwd_sis_ea_v4: "DWD SIS 欧非（原生）",
  dwd_sis_fd_v3: "DWD SIS 全盘（原生）",
  dwd_sis_europe_africa_v4: "DWD SIS（Open-Meteo）",
  eumetsat_lsa_saf_msg: "EUMETSAT MSG（Open-Meteo）",
  noaa_goes_abi_dsrf: "NOAA GOES（原生）",
  noaa_goes_abi_l2_dsrf: "NOAA GOES（原生）",
};
function sdMosSatName(code){
  return SD_MOS_SAT_NAME[code] || code || "—";
}
const SD_MOS_OBS_NAME = {
  asos_1min: "IEM 1分钟 ASOS",
  madis_hfmetar: "MADIS 5分钟 ASOS",
  awc: "AWC METAR",
  awc_metar: "AWC METAR",
};
function sdMosObsName(e){
  const lane = String((e && e.obs_source_lane) || "").trim().toLowerCase();
  const rtype = String((e && e.obs_report_type) || "").trim().toUpperCase();
  if(lane === "awc" || lane === "awc_metar"){
    return rtype === "SPECI" ? "AWC SPECI" : "AWC METAR";
  }
  if(SD_MOS_OBS_NAME[lane]) return SD_MOS_OBS_NAME[lane];
  if(lane) return lane.toUpperCase();
  if(rtype) return rtype;
  return "METAR";
}
const SD_SEB_PHASE_LABEL = {
  pre_dawn: "日出前",
  growth: "升温期",
  peak: "峰值窗",
  decay: "回落期",
};
function sdIsSebP1(e){
  return !!(e && (e.probability_method === "P0_SEB_BAYES" || String(e.version || "").startsWith("p0_seb_bayes_") || e.seb));
}
function sdIsProdP1(e){
  return !!(e && (e.probability_method === "P0_SEB_BAYES" || e.probability_method === "P0_MOS_BAYES" || String(e.version || "").startsWith("p0_seb_bayes_") || String(e.version || "").startsWith("p0_mos_bayes_")));
}
function sdSebPhaseLabel(code){
  return SD_SEB_PHASE_LABEL[String(code || "").toLowerCase()] || (code ? String(code) : "—");
}
function sdMosModeLabel(e){
  if(!sdIsProdP1(e)) return "";
  const ev = e.evidence_mode;
  const sm = e.satellite_source_mode;
  if(sm === "PRE_DAWN_NO_SATELLITE") return `${sdMosObsName(e)}（夜间）`;
  if(ev === "METAR_ONLY_NO_SAT" || sm === "NO_SATELLITE_METAR_ONLY") return `${sdMosObsName(e)}（无卫星降级）`;
  if(ev === "FULL_SAT_MOS" || sm === "PRIMARY_NATIVE" || sm === "PRIMARY_REPUBLISHER" || sm === "FALLBACK_NATIVE" || sm === "FALLBACK_REPUBLISHER"){
    const hasSel = e.satellite_selected_product && e.satellite_selected_product !== "NONE";
    if(hasSel){
      const sel = sdMosSatName(e.satellite_selected_product);
      return (sm === "FALLBACK_NATIVE" || sm === "FALLBACK_REPUBLISHER") ? `备选 ${sel}` : sel;
    }
    return "FULL_SAT_MOS";
  }
  return "";
}
function sdMosSatCorner(e){
  if(!sdIsProdP1(e)) return "";
  const ev = e.evidence_mode;
  const mode = e.satellite_source_mode;
  const sky = e.sky_forcing_c != null ? ` · 天空强迫 ${sdTempSg(e.sky_forcing_c, 2)}` : "";
  const obs = sdMosObsName(e);
  let badge = "";
  if(mode === "PRE_DAWN_NO_SATELLITE"){
    badge = `<div class="sd-sat-predawn-badge" title="当地 06:00 前无需卫星日照，仅用地面报文（${sdEsc(obs)} · ${sdEsc(ev || "METAR_ONLY_NO_SAT")}）">当前使用：${sdEsc(obs)}（06:00 前无需卫星）</div>`;
  }else if(ev === "METAR_ONLY_NO_SAT" || mode === "NO_SATELLITE_METAR_ONLY"){
    const why = e.satellite_fallback_reason && e.satellite_fallback_reason !== "NONE" ? `（${e.satellite_fallback_reason}）` : "";
    const tip = `当前处于无卫星独立基模（METAR_ONLY_NO_SAT）${why}：仅依据地面报文 ${obs} 更新，未接入卫星辐射；卫星恢复后自动切回 FULL_SAT_MOS。`;
    badge = `<div class="sd-sat-nosat-badge" title="${sdEsc(tip)}">⚠ 当前使用：${sdEsc(obs)}（无卫星降级）</div>`;
  }else if(mode === "FALLBACK_NATIVE" || mode === "FALLBACK_REPUBLISHER"){
    const pri = sdMosSatName(e.satellite_primary_product);
    const sel = sdMosSatName(e.satellite_selected_product);
    const why = e.satellite_fallback_reason && e.satellite_fallback_reason !== "NONE" ? e.satellite_fallback_reason : "主源暂不可用";
    const cls = mode === "FALLBACK_NATIVE" ? "official_native" : "aggregator_republisher";
    const tip = `当前模式 FULL_SAT_MOS（显式日照备选 ${cls}）${sky}：主卫星源 ${pri} 暂不可用（${why}），改用备选源 ${sel} 供数；主源恢复后自动优先回切主源。`;
    badge = `<div class="sd-sat-fallback-badge" title="${sdEsc(tip)}">当前使用：备选 ${sdEsc(sel)}</div>`
      + `<div class="sd-sat-nosat-badge" title="主卫星源 ${sdEsc(pri)} 暂不可用（${sdEsc(why)}）；恢复后自动优先回切主源。">主源 ${sdEsc(pri)} 不可用</div>`;
  }else if(mode === "PRIMARY_NATIVE"){
    const sel = sdMosSatName(e.satellite_selected_product);
    badge = `<div class="sd-sat-native-badge" title="当前模式 FULL_SAT_MOS · 官方原生卫星日照源（official_native）${sdEsc(sky)}">当前使用：${sdEsc(sel)}</div>`;
  }else if(mode === "PRIMARY_REPUBLISHER"){
    const sel = sdMosSatName(e.satellite_selected_product);
    badge = `<div class="sd-sat-native-badge" title="当前模式 FULL_SAT_MOS · 卫星日照源 ${sdEsc(sel)}${sdEsc(sky)}">当前使用：${sdEsc(sel)}</div>`;
  }else if(ev === "FULL_SAT_MOS"){
    const hasSel = e.satellite_selected_product && e.satellite_selected_product !== "NONE";
    const label = hasSel ? sdMosSatName(e.satellite_selected_product) : "FULL_SAT_MOS";
    badge = `<div class="sd-sat-native-badge" title="当前模式 FULL_SAT_MOS${sdEsc(sky)}">当前使用：${sdEsc(label)}</div>`;
  }
  const seb = e.seb;
  const isV11 = !!(seb && (/^p0_seb_bayes_v(1[1-9]|[2-9]\d)/.test(String(e.version || "")) || seb.is_v11 === true || seb.mixture_pi_break != null));
  const phaseBadge = seb && seb.solar_phase
    ? `<div class="sd-seb-phase-badge" title="SEB 状态机太阳阶段与日内进度 τ（0% 日出 → 100% 日落）">${sdEsc(sdSebPhaseLabel(seb.solar_phase))}${seb.tau != null ? (isV11 ? ` · 白天进度 ${Math.round(seb.tau * 100)}%` : ` · τ ${Math.round(seb.tau * 100)}%`) : ""}${seb.w_seb != null ? (isV11 ? ` · 实况权重 ${Math.round(seb.w_seb * 100)}%` : ` · w_seb ${Math.round(seb.w_seb * 100)}%`) : ""}</div>`
    : "";
  return badge || phaseBadge ? `<div class="sd-p1-badges">${badge}${phaseBadge}</div>` : "";
}
function sdMosSatInline(e){
  if(!sdIsProdP1(e)) return "";
  const mode = e.satellite_source_mode;
  const ev = e.evidence_mode;
  const obs = sdMosObsName(e);
  const parts = [];
  if(mode === "FALLBACK_NATIVE" || mode === "FALLBACK_REPUBLISHER"){
    parts.push(`当前使用 <b>备选 ${sdEsc(sdMosSatName(e.satellite_selected_product))}</b>（主源 ${sdEsc(sdMosSatName(e.satellite_primary_product))} 不可用）`);
  }else if(mode === "PRIMARY_NATIVE" || mode === "PRIMARY_REPUBLISHER"){
    parts.push(`当前使用 <b>${sdEsc(sdMosSatName(e.satellite_selected_product))}</b>`);
  }else if(mode === "PRE_DAWN_NO_SATELLITE"){
    parts.push(`当前使用 <b>${sdEsc(obs)}</b>（06:00 前无需卫星）`);
  }else if(ev === "METAR_ONLY_NO_SAT" || mode === "NO_SATELLITE_METAR_ONLY"){
    parts.push(`当前使用 <b>${sdEsc(obs)}</b>（无卫星降级）`);
  }else if(ev === "FULL_SAT_MOS"){
    const hasSel = e.satellite_selected_product && e.satellite_selected_product !== "NONE";
    const label = hasSel ? sdMosSatName(e.satellite_selected_product) : "FULL_SAT_MOS";
    parts.push(`当前使用 <b>${sdEsc(label)}</b>`);
  }
  if(e.sky_forcing_c != null){
    parts.push(`天空强迫 <b class="${sdWarmCls(e.sky_forcing_c)}">${sdTempSg(e.sky_forcing_c, 2)}</b>`);
  }
  return parts.join(" · ");
}
function sdStageVersionTag(stage, e){
  if(stage === "P0"){
    const ngrRule = e && e.ngr && e.ngr.state === "SERVED" && e.ngr.rule ? String(e.ngr.rule) : "";
    const verMatch = e && e.version ? String(e.version).match(/(v\d+[a-z0-9_]*)$/i) : null;
    const p0Ver = verMatch ? `p0_${verMatch[1]}` : (e && e.version ? String(e.version) : "");
    if(ngrRule && p0Ver) return `${ngrRule} · ${p0Ver}`;
    if(ngrRule) return ngrRule;
    if(p0Ver) return `天气模型 · ${p0Ver}`;
    const activeRule = (typeof D !== "undefined" && D.p0_ngr && D.p0_ngr.rule) ? String(D.p0_ngr.rule) : "";
    return activeRule ? `天气模型 · ${activeRule}` : "天气模型";
  }
  if(stage === "P1"){
    if(e && e.version) return String(e.version);
    const activeMos = (typeof curP1Ver === "function") ? curP1Ver() : ((typeof D !== "undefined" && ((D.model_version_scope && D.model_version_scope.p1_posterior_version) || D.p0_mos_bayes_version)) || "P1");
    return activeMos;
  }
  return "";
}
function sdBucketCenterAndWidthC(ordered){
  const parsed = ordered.map(b => {
    const s = String(b || "").trim();
    let m = /^(-?\d+(?:\.\d+)?)°C$/.exec(s);
    if(m) return {c: Number(m[1]), w: 1.0, finite: true};
    m = /^(-?\d+(?:\.\d+)?)\s*-\s*(-?\d+(?:\.\d+)?)°F$/.exec(s);
    if(m){
      const lo = Number(m[1]), hi = Number(m[2]);
      return {c: (0.5 * (lo + hi) - 32) * 5 / 9, w: (hi - lo + 1) * 5 / 9, finite: true};
    }
    m = /^(?:<=|≤)?\s*(-?\d+(?:\.\d+)?)°C(?:\s+or\s+below)?$/i.exec(s);
    if(m) return {c: Number(m[1]), w: 1.0, finite: false, tail: "lo"};
    m = /^(?:>=|≥)?\s*(-?\d+(?:\.\d+)?)°C(?:\s+or\s+higher)?$/i.exec(s);
    if(m) return {c: Number(m[1]), w: 1.0, finite: false, tail: "hi"};
    m = /^(?:<=|≤)?\s*(-?\d+(?:\.\d+)?)°F(?:\s+or\s+below)?$/i.exec(s);
    if(m) return {c: (Number(m[1]) - 0.5 - 32) * 5 / 9, w: 10 / 9, finite: false, tail: "lo"};
    m = /^(?:>=|≥)?\s*(-?\d+(?:\.\d+)?)°F(?:\s+or\s+higher)?$/i.exec(s);
    if(m) return {c: (Number(m[1]) + 0.5 - 32) * 5 / 9, w: 10 / 9, finite: false, tail: "hi"};
    return null;
  });
  const finW = parsed.find(x => x && x.finite && x.w > 0)?.w || 1.0;
  return parsed.map((x, i) => {
    if(x && x.finite) return x;
    if(x && x.tail === "lo" && parsed[i + 1] && parsed[i + 1].finite) return {c: parsed[i + 1].c - finW, w: finW, finite: false};
    if(x && x.tail === "hi" && parsed[i - 1] && parsed[i - 1].finite) return {c: parsed[i - 1].c + finW, w: finW, finite: false};
    return x || {c: null, w: finW, finite: false};
  });
}
function sdContinuousModeC(e){
  const st = (e || {}).stats || {}, vec = (e || {}).vector || {};
  const entries = Object.entries(vec).filter(([, p]) => p != null && isFinite(p));
  if(!entries.length || !st.mode) return st.median_c ?? st.mean_c ?? null;
  const geom = sdBucketCenterAndWidthC(entries.map(([b]) => b));
  const items = entries.map(([b, p], i) => ({b, p: Number(p), c: geom[i]?.c, w: geom[i]?.w || 1.0}))
    .filter(x => x.c != null && isFinite(x.c))
    .sort((a, b) => a.c - b.c);
  const k = items.findIndex(x => x.b === st.mode);
  if(k < 0) return st.median_c ?? st.mean_c ?? null;
  const cur = items[k], c0 = cur.c, w = cur.w || 1.0, p0 = cur.p;
  const pL = k > 0 ? items[k - 1].p : 0;
  const pR = k + 1 < items.length ? items[k + 1].p : 0;
  if(pL > 1e-6 && pR > 1e-6 && p0 >= pL && p0 >= pR){
    const denom = Math.log(pL) - 2 * Math.log(p0) + Math.log(pR);
    if(denom < -1e-9){
      const delta = Math.max(-0.49, Math.min(0.49, 0.5 * (Math.log(pL) - Math.log(pR)) / denom));
      return c0 + w * delta;
    }
  }
  if(st.median_c != null && isFinite(st.median_c) && st.median_c >= c0 - 0.49 * w && st.median_c <= c0 + 0.49 * w){
    return Number(st.median_c);
  }
  if(pL <= 1e-6 && pR > 1e-6 && p0 + pR > 0){
    return c0 + w * Math.min(0.49, 0.5 * pR / (p0 + pR));
  }
  if(pR <= 1e-6 && pL > 1e-6 && p0 + pL > 0){
    return c0 - w * Math.min(0.49, 0.5 * pL / (p0 + pL));
  }
  return c0;
}
function sdSideTempStrip(day){
  const items = [];
  const add = (label, val, color, tip) => {
    if(val == null || val === "" || val === "—") return;
    items.push(`<div class="sd-p1-side-chip" style="--sc:${color || "var(--muted)"}"${tip ? ` title="${sdEsc(tip)}"` : ""}><span class="sd-p1-side-k">${sdEsc(label)}</span><b class="sd-p1-side-v">${val}</b></div>`);
  };
  const detF = (day.deterministic || {}).f;
  const detNgr = ((day.stages || {})["P0"] || {}).ngr || {};
  const detVal = detNgr.f_c != null ? detNgr.f_c : (detF && detF.f_c != null ? detF.f_c : null);
  if(detVal != null){
    const detTip = detNgr.f_c != null
      ? `生产 P0 确定性综合值 F（${(detNgr.det_active_products || []).length || ""} 家原生确定性逆 MAE² 加权，实际入 P0 回归）`
      : `确定性预报（历史挂牌参考 F）${detF && detF.computed_at_utc ? ` · 算于 ${sdLocal(detF.computed_at_utc, true)}` : ""}`;
    add("确定性预报", sdTemp(detVal, 2, day), SD_COL.DET, detTip);
  }
  const tafCaps = (day.taf || {}).captures || [];
  const tafTxs = tafCaps.filter(c => c.tx_c != null);
  const tafLast = tafTxs[tafTxs.length - 1];
  if(tafLast){
    const tafFirst = tafTxs[0];
    const tafTip = `TAF 报文最高温 TX（${sdLocal(tafLast.issued_at_utc, true)} 签发）${tafFirst !== tafLast ? ` · 首次 ${sdTemp(tafFirst.tx_c, 0, day)}` : ""}`;
    add("TAF TX", sdTemp(tafLast.tx_c, 0, day), SD_COL.TX, tafTip);
  }
  const lm = day.legacy_mos_p1;
  if(lm){
    const st = lm.stats || {};
    const mc = typeof sdContinuousModeC === "function" ? sdContinuousModeC(lm) : null;
    add("旧 P1 (MOS)", mc != null ? sdTemperature(mc) : (st.mean_c != null ? sdTemperature(st.mean_c) : null), SD_COL.LEGACY_P1);
  }
  const lp = day.legacy_p1;
  if(lp){
    const st = lp.stats || {};
    const mc = typeof sdContinuousModeC === "function" ? sdContinuousModeC(lp) : null;
    add("旧 P1 (退役)", mc != null ? sdTemperature(mc) : (st.mean_c != null ? sdTemperature(st.mean_c) : null), SD_COL.LEGACY_P1);
  }
  const mb = day.member_bayes;
  if(mb && mb.state === "ok" && (mb.posterior || {}).mean_c != null){
    add("成员轨迹贝叶斯", sdTemperature(mb.posterior.mean_c), SD_COL.MB);
  }
  const mx = (day.hourly_sky || {}).composite_tmax_shift;
  if(mx && mx.state === "ok"){
    const base = mx.forecast_tmax_ref_c ?? mx.forecast_tmax_d1_c;
    if(base != null && mx.total_c != null){
      add(mx.engine === "p0_seb_bayes" ? "MOS (SEB)" : "观测更新 MOS", sdTemp(base + mx.total_c, 1, day), SD_COL.MOS);
    }
  }
  const W = day.wrf;
  if(W && W.state === "ok"){
    const RT = sdWrfRoutes(W);
    const newest = [RT.ig, RT.gfs].filter(Boolean).sort((a, b) => String(a.at).localeCompare(String(b.at))).pop();
    const pick = day.role === "ahead" ? RT.fcst : newest || RT.fcst;
    if(pick && pick.v != null) add("WRF 最高温", sdTemp(pick.v, 1, day), SD_COL.WRF);
  }
  const rows = ((day.hourly_sky || {}).rows) || [];
  const bmVals = rows.map(r => (r.forecast || {}).temp_c);
  if(bmVals.length && bmVals.every(x => x != null)){
    add("best_match", sdTemp(Math.max(...bmVals), 1, day), "#e36209");
  }
  const C = day.climatology;
  if(C && C.n && C.mean_c != null){
    add("历史同日", sdTemp(C.mean_c, 1, day), "var(--muted)");
  }
  if(!items.length) return "";
  return `<div class="sd-p1-side-strip">${items.join("")}</div>`;
}
function sdP1WaitReasonText(day){
  if(day && (day.role === "ahead" || day.role === "ahead2")) return "尚未进入事件日（当前由 P0 服务）";
  const w = (SD.data || {}).mos_runtime_wait;
  if(day && day.role === "today" && w){
    if(w.error){
      const raw = String(w.error);
      let zh = "生产 P1 暂未就绪";
      if(raw.includes("MOS_SOURCE_D1_DAILY_ATTEMPT_ALREADY_USED")) zh = "D1 逐小时参考今日拉取次数已用尽";
      else if(raw.includes("MOS_SOURCE_OPEN_METEO_DAY_EXHAUSTED")) zh = "Open-Meteo 今日配额已耗尽";
      else if(raw.includes("MOS_SOURCE_CACHE_BUSY")) zh = "D1/卫星缓存锁忙，等待重试";
      else if(raw.includes("mos_runtime_p0_missing")) zh = "缺少 P0 根信封";
      else if(raw.includes("MOS_NATIVE_SHAPE_UNAVAILABLE")) zh = "缺少纯原生多模型日型";
      else if(raw.includes("MOS_SOURCE_NO_COMPLETE_PREFIX")) zh = "当日报文/卫星前缀尚不完整";
      const suffix = w.pending ? " · 已重新排队" : "";
      return `未生成 P1：${zh}（<code>${sdEsc(raw)}</code>${suffix}；当前由 P0 服务）`;
    }
    if(w.pending) return "P0＋SEB 贝叶斯已入队计算中（当前由 P0 服务）";
    if(w.ready) return "P0＋SEB 贝叶斯已就绪，等待写入 SSOT（当前由 P0 服务）";
  }
  if(day && day.role === "today" && !(day.metar || []).length) return "等待当天首份 METAR 报文（当前由 P0 服务）";
  return "等待 P0＋SEB 贝叶斯信封（当前由 P0 服务）";
}
function _sdTriMktCol(){
  return (typeof SD_COL !== "undefined" && SD_COL && SD_COL.MKT) ? SD_COL.MKT : "#f778ba";
}
function _sdTriBuildMktBook(day){
  const book = {};
  (((day && day.market && day.market.book) || [])).forEach(bk => {
    if(bk && bk.bucket) book[bk.bucket] = bk;
  });
  return book;
}
function _sdTriPickMktVec(trendPts, curVec, atUtc, isLatest){
  const hasCur = curVec && Object.keys(curVec).length > 0;
  if(isLatest && hasCur) return curVec;
  if(trendPts.length && atUtc){
    const target = String(atUtc);
    let chosen = null;
    for(let i = 0; i < trendPts.length; i++){
      if(String(trendPts[i].at_utc || "") <= target) chosen = trendPts[i].vector;
      else break;
    }
    if(chosen && Object.keys(chosen).length) return chosen;
  }
  return null;
}
function _sdTriBucketTip(b, p0, ps, p1, pm, hasMktVal, mkRow, isLatest){
  const lines = [
    `${b}`,
    `P0 盘前先验: ${(p0 * 100).toFixed(1)}%`,
    `P_seb 盘中物理: ${(ps * 100).toFixed(1)}%`,
    `P1 正式融合: ${(p1 * 100).toFixed(1)}%`,
    `融合较盘前: ${((p1 - p0) * 100 >= 0 ? "+" : "−") + Math.abs((p1 - p0) * 100).toFixed(1)}%`,
  ];
  if(hasMktVal){
    const edgeMkt = (p1 - pm) * 100;
    lines.push(`市场盘口: ${(pm * 100).toFixed(1)}%（P1 − 市场 ${edgeMkt >= 0 ? "+" : "−"}${Math.abs(edgeMkt).toFixed(1)}%）`);
  }
  if(isLatest && mkRow){
    const rawAsk = mkRow.best_ask ?? mkRow.yes_ask;
    const rawBid = mkRow.best_bid ?? mkRow.yes_bid;
    const ask = rawAsk != null && rawAsk !== "" && isFinite(Number(rawAsk)) ? Number(rawAsk) : null;
    const bid = rawBid != null && rawBid !== "" && isFinite(Number(rawBid)) ? Number(rawBid) : null;
    const qParts = [];
    if(bid != null) qParts.push(`买一 ${bid.toFixed(3)}`);
    if(ask != null) qParts.push(`卖一 ${ask.toFixed(3)}`);
    if(qParts.length) lines.push(`实时报价: ${qParts.join(" · ")}`);
  }
  return lines.join("\n");
}
function _sdTriPickBuckets(frames, day){
  const all = new Set();
  frames.forEach(f => {
    [f.p0, f.seb, f.p1, f.mkt].forEach(v => { if(v) Object.keys(v).forEach(k => all.add(k)); });
  });
  const ordered = Array.from(all).sort((a, b) => sdBucketTempOrder(a) - sdBucketTempOrder(b));
  if(!ordered.length) return [];
  let lo = ordered.length - 1, hi = 0;
  ordered.forEach((b, idx) => {
    const mx = frames.reduce((m, f) => Math.max(
      m,
      Number((f.p0 || {})[b]) || 0,
      Number((f.seb || {})[b]) || 0,
      Number((f.p1 || {})[b]) || 0,
      Number((f.mkt || {})[b]) || 0
    ), 0);
    if(mx >= 0.008){ if(idx < lo) lo = idx; if(idx > hi) hi = idx; }
  });
  if(lo > hi){ lo = 0; hi = ordered.length - 1; }
  lo = Math.max(0, lo - 1);
  hi = Math.min(ordered.length - 1, hi + 1);
  while(hi - lo + 1 < Math.min(5, ordered.length)){
    if(lo > 0) lo--;
    if(hi - lo + 1 < Math.min(5, ordered.length) && hi < ordered.length - 1) hi++;
  }
  return ordered.slice(lo, hi + 1);
}
function _sdTriBuildFrames(day, e){
  const sm = (e && e.stage_move) || {};
  const latestP0 = {}, latestSeb = {}, latestP1 = {};
  (sm.buckets || []).forEach(b => {
    if(!b || !b.bucket) return;
    if(b.pre != null) latestP0[b.bucket] = Number(b.pre) || 0;
    if(b.seb != null) latestSeb[b.bucket] = Number(b.seb) || 0;
    if(b.post != null) latestP1[b.bucket] = Number(b.post) || 0;
  });
  const p0Cur = ((day.stages || {}).P0 || {}).vector || latestP0;
  const mktObj = (day && day.market) || {};
  const mktCur = (mktObj.vector && Object.keys(mktObj.vector).length) ? mktObj.vector : null;
  const mktTrend = (Array.isArray(mktObj.trend) ? mktObj.trend : [])
    .filter(pt => pt && pt.at_utc && pt.vector && Object.keys(pt.vector).length)
    .slice()
    .sort((a, b) => String(a.at_utc).localeCompare(String(b.at_utc)));
  const rawP1 = (day.timeline || []).filter(t => t && t.stage === "P1" && t.vector && Object.keys(t.vector).length);
  const frames = [];
  const vecDiff = (a, b) => {
    if(!a || !b) return 1;
    const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
    let mx = 0;
    keys.forEach(k => { mx = Math.max(mx, Math.abs((Number(a[k]) || 0) - (Number(b[k]) || 0))); });
    return mx;
  };
  const sameRootOverlap = (a, b) => {
    const ks = Object.keys(a || {});
    if(!ks.length || !b || !Object.keys(b).length) return false;
    return ks.every(k => b[k] == null || Math.abs((Number(a[k]) || 0) - (Number(b[k]) || 0)) < 0.005);
  };
  rawP1.forEach((t, idx) => {
    const isLast = idx === rawP1.length - 1;
    const p1v = t.vector || {};
    const sebv = t.seb_vector || (isLast && Object.keys(latestSeb).length ? latestSeb : null);
    const p0v = t.p0_vector || (isLast && Object.keys(latestP0).length
      ? (sameRootOverlap(latestP0, p0Cur) ? {...p0Cur, ...latestP0} : latestP0)
      : p0Cur);
    if(!sebv || !Object.keys(sebv).length) return;
    const causes = Array.isArray(t.cause) ? t.cause : [];
    const prev = frames.length ? frames[frames.length - 1] : null;
    if(prev && !isLast && causes.length === 1 && /定时巡检复算/.test(String(causes[0]))
      && vecDiff(prev.p1, p1v) < 0.002 && vecDiff(prev.seb, sebv) < 0.002 && vecDiff(prev.p0, p0v) < 0.002){
      return;
    }
    const pm = t.p1_meta || {};
    frames.push({
      at_utc: t.at_utc,
      evidence_mode: t.evidence_mode || "",
      p0: p0v,
      seb: sebv,
      p1: p1v,
      mkt: null,
      w_seb: pm.w_seb != null ? Number(pm.w_seb) : null,
      mu_fut_c: pm.mu_fut_c != null ? Number(pm.mu_fut_c) : null,
      p_lock: pm.p_lock != null ? Number(pm.p_lock) : null,
      rmax_c: pm.rmax_c != null ? Number(pm.rmax_c) : null,
      cause: causes,
      mode: (t.stats || {}).mode || null,
      mode_p: (t.stats || {}).mode_p != null ? Number(t.stats.mode_p) : null,
      mean_c: (t.stats || {}).mean_c != null ? Number(t.stats.mean_c) : null,
    });
  });
  // Ensure latest committed head frame is always present and exact, preserving full
  // vectors rather than letting stage_move.buckets (top-5) zero out tail buckets.
  if(Object.keys(latestP1).length && Object.keys(latestSeb).length){
    const seb = (e && e.seb) || {};
    const last = frames.length ? frames[frames.length - 1] : null;
    const sameHead = !!(last && String(last.at_utc || "").slice(0, 19) === String(e.decided_at_utc || "").slice(0, 19));
    const p0Full = Object.keys(latestP0).length
      ? (sameHead && last.p0 && Object.keys(last.p0).length
          ? {...last.p0, ...latestP0}
          : (sameRootOverlap(latestP0, p0Cur) ? {...p0Cur, ...latestP0} : latestP0))
      : p0Cur;
    const sebFull = sameHead && last.seb && Object.keys(last.seb).length
      ? {...last.seb, ...latestSeb}
      : latestSeb;
    const p1Full = (e && e.vector && Object.keys(e.vector).length)
      ? {...e.vector, ...latestP1}
      : (sameHead && last.p1 && Object.keys(last.p1).length ? {...last.p1, ...latestP1} : latestP1);
    const headFrame = {
      at_utc: e.decided_at_utc,
      evidence_mode: e.evidence_mode || "",
      p0: p0Full,
      seb: sebFull,
      p1: p1Full,
      mkt: null,
      w_seb: seb.w_seb != null ? Number(seb.w_seb) : null,
      mu_fut_c: seb.mixture_mu_lock_c != null ? Number(seb.mixture_mu_lock_c) : (seb.mu_fut_c != null ? Number(seb.mu_fut_c) : null),
      p_lock: seb.p_peak_locked != null ? Number(seb.p_peak_locked) : null,
      rmax_c: e.running_high_c != null ? Number(e.running_high_c) : null,
      cause: frames.length ? frames[frames.length - 1].cause : ["最新已提交决策"],
      mode: (e.stats || {}).mode || null,
      mode_p: (e.stats || {}).mode_p != null ? Number(e.stats.mode_p) : null,
      mean_c: (e.stats || {}).mean_c != null ? Number(e.stats.mean_c) : null,
      excluded: Array.isArray(e.excluded) ? e.excluded : [],
      b0_bucket: seb.b0_bucket || null,
    };
    if(sameHead){
      frames[frames.length - 1] = {...last, ...headFrame, cause: last.cause && last.cause.length ? last.cause : headFrame.cause};
    } else if(!last || vecDiff(last.p1, headFrame.p1) >= 0.0005 || vecDiff(last.seb, headFrame.seb) >= 0.0005){
      frames.push(headFrame);
    } else {
      frames[frames.length - 1] = {...last, excluded: headFrame.excluded, b0_bucket: headFrame.b0_bucket};
    }
  }
  frames.forEach((f, idx) => {
    f.mkt = _sdTriPickMktVec(mktTrend, mktCur, f.at_utc, idx === frames.length - 1);
  });
  return frames;
}
function _sdTriComputeLayout(buckets, frames){
  const hasMkt = frames.some(f => f.mkt && Object.keys(f.mkt).length > 0);
  let maxP = 0.25;
  frames.forEach(f => {
    buckets.forEach(b => {
      maxP = Math.max(
        maxP,
        Number((f.p0 || {})[b]) || 0,
        Number((f.seb || {})[b]) || 0,
        Number((f.p1 || {})[b]) || 0,
        Number((f.mkt || {})[b]) || 0
      );
    });
  });
  const yMax = Math.min(1.0, Math.max(0.3, Math.ceil((maxP * 1.2) * 10) / 10));
  const W = 760, H = 196, padL = 36, padR = 16, padT = 22, padB = 42;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const n = Math.max(1, buckets.length);
  const slotW = plotW / n;
  const barW = Math.max(10, Math.min(36, slotW * 0.44));
  const xCenter = i => padL + slotW * (i + 0.5);
  const yOf = p => padT + plotH * (1 - Math.max(0, Math.min(yMax, Number(p) || 0)) / yMax);
  // Fritsch-Carlson monotone cubic Hermite path (no overshoot / negative dips).
  const monoPath = (pts, yMin, yMaxPx) => {
    if(!pts || pts.length < 2) return "";
    const clampY = y => Math.max(yMin, Math.min(yMaxPx, y));
    if(pts.length === 2){
      return `M ${pts[0][0].toFixed(1)} ${clampY(pts[0][1]).toFixed(1)} L ${pts[1][0].toFixed(1)} ${clampY(pts[1][1]).toFixed(1)}`;
    }
    const len = pts.length;
    const dx = [], s = [];
    for(let i = 0; i < len - 1; i++){
      const dxi = Math.max(1e-6, pts[i + 1][0] - pts[i][0]);
      dx.push(dxi);
      s.push((pts[i + 1][1] - pts[i][1]) / dxi);
    }
    const m = new Array(len).fill(0);
    m[0] = s[0];
    m[len - 1] = s[len - 2];
    for(let i = 1; i < len - 1; i++){
      m[i] = s[i - 1] * s[i] <= 0 ? 0 : 0.5 * (s[i - 1] + s[i]);
    }
    for(let i = 0; i < len - 1; i++){
      if(Math.abs(s[i]) < 1e-9){ m[i] = 0; m[i + 1] = 0; continue; }
      const a = m[i] / s[i], b = m[i + 1] / s[i], h = Math.hypot(a, b);
      if(h > 3){ const t = 3 / h; m[i] = t * a * s[i]; m[i + 1] = t * b * s[i]; }
    }
    let d = `M ${pts[0][0].toFixed(1)} ${clampY(pts[0][1]).toFixed(1)}`;
    for(let i = 0; i < len - 1; i++){
      const x0 = pts[i][0], y0 = pts[i][1], x1 = pts[i + 1][0], y1 = pts[i + 1][1], h3 = dx[i] / 3;
      d += ` C ${(x0 + h3).toFixed(1)} ${clampY(y0 + m[i] * h3).toFixed(1)}, ${(x1 - h3).toFixed(1)} ${clampY(y1 - m[i + 1] * h3).toFixed(1)}, ${x1.toFixed(1)} ${clampY(y1).toFixed(1)}`;
    }
    return d;
  };
  return {W, H, padL, padR, padT, padB, plotW, plotH, slotW, barW, yMax, hasMkt, xCenter, yOf, monoPath};
}
function _sdTriRenderSvgInner(buckets, frame, lay, keyId, mktBook, isLatest){
  const {W, H, padL, padR, padT, plotH, slotW, barW, yMax, hasMkt, xCenter, yOf, monoPath} = lay;
  const mktCol = _sdTriMktCol();
  const baseY = padT + plotH;
  const gradId = `sdTriP1Grad_${keyId}`;
  const exSet = new Set(frame.excluded || []);
  const liveBkts = buckets.filter(b => !exSet.has(b) && ((Number((frame.p1 || {})[b]) || 0) >= 0.0005 || (Number((frame.seb || {})[b]) || 0) >= 0.0005));
  const b0 = frame.b0_bucket || (liveBkts.length ? liveBkts[0] : null);
  const modeBkt = frame.mode || buckets.reduce((best, b) => ((Number((frame.p1 || {})[b]) || 0) > (Number((frame.p1 || {})[best]) || 0) ? b : best), buckets[0]);
  const frameHasMkt = !!(frame.mkt && Object.keys(frame.mkt).length > 0);
  const mktModeBkt = frameHasMkt
    ? buckets.reduce((best, b) => ((Number((frame.mkt || {})[b]) || 0) > (Number((frame.mkt || {})[best]) || 0) ? b : best), buckets[0])
    : null;
  const parts = [];
  parts.push(`<defs><linearGradient id="${sdEsc(gradId)}" x1="0" y1="0" x2="0" y2="1">`
    + `<stop offset="0%" stop-color="var(--c)" stop-opacity="0.25"/>`
    + `<stop offset="100%" stop-color="var(--c)" stop-opacity="0.02"/>`
    + `</linearGradient></defs>`);
  // Horizontal grid lines (3 ticks above baseline)
  for(let k = 0; k <= 3; k++){
    const pv = yMax * (k / 3), yy = yOf(pv);
    parts.push(`<line x1="${padL}" x2="${W - padR}" y1="${yy.toFixed(1)}" y2="${yy.toFixed(1)}" stroke="var(--line)" stroke-width="${k === 0 ? 1 : 0.7}"${k === 0 ? "" : ` stroke-dasharray="3 3"`}/>`);
    parts.push(`<text x="${padL - 5}" y="${(yy + 3.2).toFixed(1)}" text-anchor="end" font-size="9" fill="var(--muted)">${Math.round(pv * 100)}%</text>`);
  }
  const pts0 = [], ptsS = [], pts1 = [], ptsM = [];
  // Subtle P1 bar backing per bucket
  buckets.forEach((b, i) => {
    const p0 = Number((frame.p0 || {})[b]) || 0;
    const ps = Number((frame.seb || {})[b]) || 0;
    const p1 = Number((frame.p1 || {})[b]) || 0;
    const pm = frameHasMkt ? (Number((frame.mkt || {})[b]) || 0) : 0;
    const cx = xCenter(i);
    const y0 = yOf(p0), yS = yOf(ps), y1 = yOf(p1), yM = frameHasMkt ? yOf(pm) : baseY;
    const h1 = Math.max(0, baseY - y1);
    const isMode = b === modeBkt && p1 >= 0.005;
    parts.push(`<rect class="sd-tri-bar${isMode ? " is-mode" : ""}" data-s="p1" data-i="${i}" x="${(cx - barW / 2).toFixed(1)}" y="${y1.toFixed(1)}" width="${barW.toFixed(1)}" height="${h1.toFixed(1)}" rx="3" fill="var(--c)" fill-opacity="${isMode ? "0.22" : "0.09"}"/>`);
    pts0.push([cx, y0]);
    ptsS.push([cx, yS]);
    pts1.push([cx, y1]);
    if(hasMkt) ptsM.push([cx, yM]);
  });
  // Area fill + smooth monotone curves (back to front: P0 -> P_seb -> Market -> P1 hero)
  const d0 = monoPath(pts0, padT, baseY);
  const dS = monoPath(ptsS, padT, baseY);
  const d1 = monoPath(pts1, padT, baseY);
  const dM = hasMkt ? monoPath(ptsM, padT, baseY) : "";
  const area1D = d1
    ? `${d1} L ${pts1[pts1.length - 1][0].toFixed(1)} ${baseY.toFixed(1)} L ${pts1[0][0].toFixed(1)} ${baseY.toFixed(1)} Z`
    : "";
  if(area1D){
    parts.push(`<path class="sd-tri-area" d="${area1D}" fill="url(#${sdEsc(gradId)})" style="pointer-events:none"/>`);
  }
  if(buckets.length >= 2){
    parts.push(`<path class="sd-tri-line" data-s="p0" fill="none" stroke="#64748b" stroke-width="1.5" stroke-dasharray="4 3" stroke-opacity="0.78" stroke-linecap="round" d="${d0}" style="pointer-events:none"/>`);
    parts.push(`<path class="sd-tri-line" data-s="seb" fill="none" stroke="#2563eb" stroke-width="1.75" stroke-opacity="0.86" stroke-linecap="round" d="${dS}" style="pointer-events:none"/>`);
    if(hasMkt){
      parts.push(`<path class="sd-tri-line" data-s="mkt" fill="none" stroke="${mktCol}" stroke-width="1.7" stroke-dasharray="3 2.5" stroke-opacity="${frameHasMkt ? "0.92" : "0"}" stroke-linecap="round" d="${dM}" style="pointer-events:none"/>`);
    }
    parts.push(`<path class="sd-tri-line" data-s="p1" fill="none" stroke="var(--c)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" d="${d1}" style="pointer-events:none"/>`);
  }
  // Dots, bucket labels, exact P1 percentages, role badges, and hover hit zones
  const bFont = buckets.length > 10 ? 8.8 : 10;
  const pFont = buckets.length > 10 ? 8.4 : 9.3;
  buckets.forEach((b, i) => {
    const cx = xCenter(i);
    const p0 = Number((frame.p0 || {})[b]) || 0;
    const ps = Number((frame.seb || {})[b]) || 0;
    const p1 = Number((frame.p1 || {})[b]) || 0;
    const pm = frameHasMkt ? (Number((frame.mkt || {})[b]) || 0) : 0;
    const y0 = yOf(p0), yS = yOf(ps), y1 = yOf(p1), yM = frameHasMkt ? yOf(pm) : baseY;
    const isDead = exSet.has(b) || (p1 < 0.0005 && ps < 0.0005 && b0 != null && sdBucketTempOrder(b) < sdBucketTempOrder(b0));
    const isMode = b === modeBkt && p1 >= 0.005;
    parts.push(`<circle class="sd-tri-dot" data-s="p0" data-i="${i}" cx="${cx.toFixed(1)}" cy="${y0.toFixed(1)}" r="2.1" fill="#64748b" fill-opacity="0.82" style="pointer-events:none"/>`);
    parts.push(`<circle class="sd-tri-dot" data-s="seb" data-i="${i}" cx="${cx.toFixed(1)}" cy="${yS.toFixed(1)}" r="2.3" fill="#2563eb" fill-opacity="0.9" stroke="var(--card,#fff)" stroke-width="0.9" style="pointer-events:none"/>`);
    if(hasMkt){
      parts.push(`<circle class="sd-tri-dot" data-s="mkt" data-i="${i}" cx="${cx.toFixed(1)}" cy="${yM.toFixed(1)}" r="${b === mktModeBkt ? "3.0" : "2.1"}" fill="${mktCol}" fill-opacity="${frameHasMkt ? "0.95" : "0"}" stroke="var(--card,#fff)" stroke-width="1" style="pointer-events:none"/>`);
    }
    parts.push(`<circle class="sd-tri-dot" data-s="p1" data-i="${i}" cx="${cx.toFixed(1)}" cy="${y1.toFixed(1)}" r="${isMode ? "4.1" : "2.7"}" fill="var(--c)" stroke="var(--card,#fff)" stroke-width="${isMode ? "1.6" : "1.1"}" style="pointer-events:none"/>`);
    if(isMode && p1 >= 0.01){
      parts.push(`<text class="sd-tri-lbl" data-i="${i}" x="${cx.toFixed(1)}" y="${Math.max(padT - 5, y1 - 7).toFixed(1)}" text-anchor="middle" font-size="9.5" font-weight="800" fill="var(--c)">${(p1 * 100).toFixed(1)}%</text>`);
    }
    const shortB = String(b).replace(/\s+or\s+below/i, "↓").replace(/\s+or\s+higher/i, "↑");
    const pTxt = p1 >= 0.0005 ? `${(p1 * 100).toFixed(1)}%` : "0%";
    parts.push(`<text class="sd-tri-bkt" data-i="${i}" x="${cx.toFixed(1)}" y="${(baseY + 13).toFixed(1)}" text-anchor="middle" font-size="${bFont}" font-weight="${isMode ? 800 : 600}" fill="${isDead ? "#b91c1c" : (isMode ? "var(--c)" : "var(--text)")}"${isDead ? ` text-decoration="line-through" opacity="0.65"` : ""}>${sdEsc(shortB)}</text>`);
    parts.push(`<text class="sd-tri-pval" data-i="${i}" x="${cx.toFixed(1)}" y="${(baseY + 25).toFixed(1)}" text-anchor="middle" font-size="${pFont}" font-weight="${isMode ? 700 : 500}" fill="${isDead ? "var(--muted)" : (isMode ? "var(--c)" : "var(--muted)")}"${isDead ? ` opacity="0.6"` : ""}>${pTxt}</text>`);
    if(b === b0 && !isDead){
      parts.push(`<text class="sd-tri-tag" data-i="${i}" x="${cx.toFixed(1)}" y="${(baseY + 36).toFixed(1)}" text-anchor="middle" font-size="8.2" font-weight="700" fill="#1d4ed8">保底</text>`);
    } else if(isMode){
      parts.push(`<text class="sd-tri-tag" data-i="${i}" x="${cx.toFixed(1)}" y="${(baseY + 36).toFixed(1)}" text-anchor="middle" font-size="8.2" font-weight="700" fill="var(--c)">众数</text>`);
    } else if(isDead){
      parts.push(`<text class="sd-tri-tag" data-i="${i}" x="${cx.toFixed(1)}" y="${(baseY + 36).toFixed(1)}" text-anchor="middle" font-size="8.0" font-weight="600" fill="#b91c1c" opacity="0.78">已排除</text>`);
    }
    const tip = _sdTriBucketTip(b, p0, ps, p1, pm, frameHasMkt, (mktBook || {})[b] || null, isLatest);
    parts.push(`<rect class="sd-tri-hit" x="${(cx - slotW / 2).toFixed(1)}" y="${padT}" width="${slotW.toFixed(1)}" height="${plotH + 40}" onmouseenter="sdTriHover('${sdEsc(keyId)}',${i})" onmouseleave="sdTriHover('${sdEsc(keyId)}',-1)"><title>${sdEsc(tip)}</title></rect>`);
  });
  return parts.join("");
}
function _sdTriFootMetaHtml(frame, isLatest, day){
  const modeTag = frame.evidence_mode === "METAR_ONLY_NO_SAT"
    ? `<span class="sd-mode-nosat-tag">无卫星</span>`
    : (frame.evidence_mode === "FULL_SAT_MOS" || frame.evidence_mode === "FULL_SAT")
    ? `<span class="sd-mode-sat-tag">卫星</span>`
    : "";
  const mktObj = (day && day.market) || {};
  const mktInfo = isLatest && mktObj.observed_at_utc
    ? `<span>盘口 <b>${sdEsc(sdLocal(mktObj.observed_at_utc, true))}</b>${mktObj.mid_sum != null ? ` · 中价和 ${sdN(mktObj.mid_sum, 3)}` : ""}${mktObj.reference_state && mktObj.reference_state !== "complete" ? ` · <span class="down">不完整</span>` : ""}</span>`
    : "";
  const bits = [
    `<span>${isLatest ? `<span class="sd-tri-live-dot"></span>` : ""}<b>${sdEsc(sdLocal(frame.at_utc, true))}</b>${modeTag}</span>`,
    frame.w_seb != null ? `<span>实况权重 <b>${Math.round(frame.w_seb * 100)}%</b></span>` : "",
    frame.mu_fut_c != null ? `<span>物理中心 <b>${sdTemp(frame.mu_fut_c, 2, day)}</b></span>` : "",
    mktInfo,
    frame.cause && frame.cause.length ? `<span>${sdEsc(frame.cause.slice(0, 2).join(" · "))}</span>` : "",
  ].filter(Boolean);
  return bits.join(" · ");
}
function _sdTriApplyFrame(keyId, newIdx, fromUser){
  const store = (typeof window !== "undefined" && window.__SD_TRI_STORE) || {};
  const st = store[keyId];
  if(!st || !st.frames.length) return;
  const n = st.frames.length;
  const idx = Math.max(0, Math.min(n - 1, Number(newIdx) || 0));
  st.idx = idx;
  if(fromUser) st.followLatest = (idx === n - 1);
  if(typeof document === "undefined") return;
  const box = document.querySelector(`.sd-tri-box[data-tri-key="${keyId}"]`);
  if(!box) return;
  const frame = st.frames[idx];
  const isLatest = idx === n - 1;
  const {buckets, lay, day, mktBook} = st;
  const svg = box.querySelector("svg.sd-tri-svg");
  if(svg){
    const baseY = lay.padT + lay.plotH;
    const pts0 = [], ptsS = [], pts1 = [], ptsM = [];
    const exSet = new Set(frame.excluded || []);
    const liveBkts = buckets.filter(b => !exSet.has(b) && ((Number((frame.p1 || {})[b]) || 0) >= 0.0005 || (Number((frame.seb || {})[b]) || 0) >= 0.0005));
    const b0 = frame.b0_bucket || (liveBkts.length ? liveBkts[0] : null);
    const modeBkt = frame.mode || buckets.reduce((best, b) => ((Number((frame.p1 || {})[b]) || 0) > (Number((frame.p1 || {})[best]) || 0) ? b : best), buckets[0]);
    const frameHasMkt = !!(lay.hasMkt && frame.mkt && Object.keys(frame.mkt).length > 0);
    const mktModeBkt = frameHasMkt
      ? buckets.reduce((best, b) => ((Number((frame.mkt || {})[b]) || 0) > (Number((frame.mkt || {})[best]) || 0) ? b : best), buckets[0])
      : null;
    buckets.forEach((b, i) => {
      const p0 = Number((frame.p0 || {})[b]) || 0;
      const ps = Number((frame.seb || {})[b]) || 0;
      const p1 = Number((frame.p1 || {})[b]) || 0;
      const pm = frameHasMkt ? (Number((frame.mkt || {})[b]) || 0) : 0;
      const cx = lay.xCenter(i);
      const y0 = lay.yOf(p0), yS = lay.yOf(ps), y1 = lay.yOf(p1), yM = frameHasMkt ? lay.yOf(pm) : baseY;
      const isDead = exSet.has(b) || (p1 < 0.0005 && ps < 0.0005 && b0 != null && sdBucketTempOrder(b) < sdBucketTempOrder(b0));
      const isMode = b === modeBkt && p1 >= 0.005;
      const r1 = svg.querySelector(`.sd-tri-bar[data-s="p1"][data-i="${i}"]`);
      if(r1){
        r1.setAttribute("y", y1.toFixed(1));
        r1.setAttribute("height", Math.max(0, baseY - y1).toFixed(1));
        r1.setAttribute("fill-opacity", isMode ? "0.22" : "0.09");
      }
      const d0 = svg.querySelector(`.sd-tri-dot[data-s="p0"][data-i="${i}"]`);
      if(d0) d0.setAttribute("cy", y0.toFixed(1));
      const dS = svg.querySelector(`.sd-tri-dot[data-s="seb"][data-i="${i}"]`);
      if(dS) dS.setAttribute("cy", yS.toFixed(1));
      const d1 = svg.querySelector(`.sd-tri-dot[data-s="p1"][data-i="${i}"]`);
      if(d1){
        d1.setAttribute("cy", y1.toFixed(1));
        d1.setAttribute("r", isMode ? "4.1" : "2.7");
        d1.setAttribute("stroke-width", isMode ? "1.6" : "1.1");
      }
      const dM = svg.querySelector(`.sd-tri-dot[data-s="mkt"][data-i="${i}"]`);
      if(dM){
        dM.setAttribute("cy", yM.toFixed(1));
        dM.setAttribute("r", b === mktModeBkt ? "3.0" : "2.1");
        dM.setAttribute("fill-opacity", frameHasMkt ? "0.95" : "0");
      }
      const pvEl = svg.querySelector(`.sd-tri-pval[data-i="${i}"]`);
      if(pvEl){
        pvEl.textContent = p1 >= 0.0005 ? `${(p1 * 100).toFixed(1)}%` : "0%";
        pvEl.setAttribute("font-weight", isMode ? "700" : "500");
        pvEl.setAttribute("fill", isDead ? "var(--muted)" : (isMode ? "var(--c)" : "var(--muted)"));
        if(isDead) pvEl.setAttribute("opacity", "0.6"); else pvEl.removeAttribute("opacity");
      }
      const bkEl = svg.querySelector(`.sd-tri-bkt[data-i="${i}"]`);
      if(bkEl){
        bkEl.setAttribute("font-weight", isMode ? "800" : "600");
        bkEl.setAttribute("fill", isDead ? "#b91c1c" : (isMode ? "var(--c)" : "var(--text)"));
        if(isDead){ bkEl.setAttribute("text-decoration", "line-through"); bkEl.setAttribute("opacity", "0.65"); }
        else { bkEl.removeAttribute("text-decoration"); bkEl.removeAttribute("opacity"); }
      }
      pts0.push([cx, y0]);
      ptsS.push([cx, yS]);
      pts1.push([cx, y1]);
      if(lay.hasMkt) ptsM.push([cx, yM]);
      const hit = svg.querySelectorAll(".sd-tri-hit")[i];
      if(hit){
        const titleEl = hit.querySelector("title");
        if(titleEl) titleEl.textContent = _sdTriBucketTip(b, p0, ps, p1, pm, frameHasMkt, (mktBook || {})[b] || null, isLatest);
      }
    });
    const pathD0 = lay.monoPath(pts0, lay.padT, baseY);
    const pathDS = lay.monoPath(ptsS, lay.padT, baseY);
    const pathD1 = lay.monoPath(pts1, lay.padT, baseY);
    const pathDM = lay.hasMkt ? lay.monoPath(ptsM, lay.padT, baseY) : "";
    const area1 = svg.querySelector(".sd-tri-area");
    if(area1 && pathD1){
      area1.setAttribute("d", `${pathD1} L ${pts1[pts1.length - 1][0].toFixed(1)} ${baseY.toFixed(1)} L ${pts1[0][0].toFixed(1)} ${baseY.toFixed(1)} Z`);
    }
    const l0 = svg.querySelector('.sd-tri-line[data-s="p0"]');
    const lS = svg.querySelector('.sd-tri-line[data-s="seb"]');
    const l1 = svg.querySelector('.sd-tri-line[data-s="p1"]');
    const lM = svg.querySelector('.sd-tri-line[data-s="mkt"]');
    if(l0 && pathD0) l0.setAttribute("d", pathD0);
    if(lS && pathDS) lS.setAttribute("d", pathDS);
    if(l1 && pathD1) l1.setAttribute("d", pathD1);
    if(lM && pathDM){ lM.setAttribute("d", pathDM); lM.setAttribute("stroke-opacity", frameHasMkt ? "0.92" : "0"); }
    // Refresh role tags (保底 / 众数 / 已排除)
    svg.querySelectorAll(".sd-tri-tag").forEach(el => el.remove());
    const ns = "http://www.w3.org/2000/svg";
    buckets.forEach((b, i) => {
      const p1 = Number((frame.p1 || {})[b]) || 0;
      const ps = Number((frame.seb || {})[b]) || 0;
      const isDead = exSet.has(b) || (p1 < 0.0005 && ps < 0.0005 && b0 != null && sdBucketTempOrder(b) < sdBucketTempOrder(b0));
      const isMode = b === modeBkt && p1 >= 0.005;
      let txt = "", fill = "", fw = "700", op = null;
      if(b === b0 && !isDead){ txt = "保底"; fill = "#1d4ed8"; }
      else if(isMode){ txt = "众数"; fill = "var(--c)"; }
      else if(isDead){ txt = "已排除"; fill = "#b91c1c"; fw = "600"; op = "0.78"; }
      if(!txt) return;
      const tg = document.createElementNS(ns, "text");
      tg.setAttribute("class", "sd-tri-tag");
      tg.setAttribute("data-i", String(i));
      tg.setAttribute("x", lay.xCenter(i).toFixed(1));
      tg.setAttribute("y", (baseY + 36).toFixed(1));
      tg.setAttribute("text-anchor", "middle");
      tg.setAttribute("font-size", isDead ? "8.0" : "8.2");
      tg.setAttribute("font-weight", fw);
      tg.setAttribute("fill", fill);
      if(op) tg.setAttribute("opacity", op);
      tg.textContent = txt;
      svg.appendChild(tg);
    });
    // Update single mode peak label
    svg.querySelectorAll(".sd-tri-lbl").forEach(el => el.remove());
    const mIdx = buckets.indexOf(modeBkt);
    if(mIdx >= 0){
      const p1m = Number((frame.p1 || {})[modeBkt]) || 0;
      if(p1m >= 0.01){
        const tx = document.createElementNS(ns, "text");
        tx.setAttribute("class", "sd-tri-lbl");
        tx.setAttribute("x", lay.xCenter(mIdx).toFixed(1));
        tx.setAttribute("y", Math.max(lay.padT - 5, lay.yOf(p1m) - 7).toFixed(1));
        tx.setAttribute("text-anchor", "middle");
        tx.setAttribute("font-size", "9.5");
        tx.setAttribute("font-weight", "800");
        tx.setAttribute("fill", "var(--c)");
        tx.textContent = `${(p1m * 100).toFixed(1)}%`;
        svg.appendChild(tx);
      }
    }
  }
  const slider = box.querySelector(".sd-tri-slider");
  if(slider) slider.value = String(idx);
  const idxEl = box.querySelector(".sd-tri-idx");
  if(idxEl) idxEl.textContent = `${idx + 1}/${n}`;
  const latestBtn = box.querySelector(".sd-tri-latest");
  if(latestBtn) latestBtn.classList.toggle("active", isLatest);
  const metaEl = box.querySelector(".sd-tri-meta");
  if(metaEl) metaEl.innerHTML = _sdTriFootMetaHtml(frame, isLatest, day);
}
if(typeof window !== "undefined"){
  window.__SD_TRI_STORE = window.__SD_TRI_STORE || {};
  window.sdTriSeek = function(keyId, val){
    window.sdTriStop(keyId);
    _sdTriApplyFrame(keyId, Number(val), true);
  };
  window.sdTriStep = function(keyId, delta){
    window.sdTriStop(keyId);
    const st = (window.__SD_TRI_STORE || {})[keyId];
    if(!st) return;
    _sdTriApplyFrame(keyId, st.idx + delta, true);
  };
  window.sdTriLatest = function(keyId){
    window.sdTriStop(keyId);
    const st = (window.__SD_TRI_STORE || {})[keyId];
    if(!st) return;
    _sdTriApplyFrame(keyId, st.frames.length - 1, true);
  };
  window.sdTriStop = function(keyId){
    const st = (window.__SD_TRI_STORE || {})[keyId];
    if(st && st.timer){ clearInterval(st.timer); st.timer = null; }
    if(typeof document !== "undefined"){
      const btn = document.querySelector(`.sd-tri-box[data-tri-key="${keyId}"] .sd-tri-play`);
      if(btn){ btn.textContent = "▶ 播放演变"; btn.classList.remove("active"); }
    }
  };
  window.sdTriPlay = function(keyId){
    const st = (window.__SD_TRI_STORE || {})[keyId];
    if(!st || st.frames.length < 2) return;
    if(st.timer){ window.sdTriStop(keyId); return; }
    if(st.idx >= st.frames.length - 1) _sdTriApplyFrame(keyId, 0, false);
    const btn = typeof document !== "undefined" ? document.querySelector(`.sd-tri-box[data-tri-key="${keyId}"] .sd-tri-play`) : null;
    if(btn){ btn.textContent = "⏸ 暂停"; btn.classList.add("active"); }
    st.timer = setInterval(() => {
      const cur = (window.__SD_TRI_STORE || {})[keyId];
      if(!cur || typeof document === "undefined" || !document.querySelector(`.sd-tri-box[data-tri-key="${keyId}"]`)){
        if(cur && cur.timer){ clearInterval(cur.timer); cur.timer = null; }
        return;
      }
      if(cur.idx + 1 >= cur.frames.length){
        _sdTriApplyFrame(keyId, cur.frames.length - 1, true);
        window.sdTriStop(keyId);
        return;
      }
      _sdTriApplyFrame(keyId, cur.idx + 1, false);
    }, 520);
  };
  window.sdTriHover = function(keyId, bIdx){
    const st = (window.__SD_TRI_STORE || {})[keyId];
    if(!st || typeof document === "undefined") return;
    const el = document.querySelector(`.sd-tri-box[data-tri-key="${keyId}"] .sd-tri-hover`);
    if(!el) return;
    if(bIdx < 0 || bIdx >= st.buckets.length){
      el.textContent = "悬停温度桶看 P0 / P_seb / P1 / 市场盘口 精确对比";
      return;
    }
    const b = st.buckets[bIdx], f = st.frames[st.idx] || st.frames[st.frames.length - 1];
    const isLatest = st.idx === st.frames.length - 1;
    const p0 = (Number((f.p0 || {})[b]) || 0) * 100;
    const ps = (Number((f.seb || {})[b]) || 0) * 100;
    const p1 = (Number((f.p1 || {})[b]) || 0) * 100;
    const hasMktVal = !!(f.mkt && Object.keys(f.mkt).length > 0);
    const mktCol = _sdTriMktCol();
    let mktPart = "";
    if(hasMktVal){
      const pm = (Number((f.mkt || {})[b]) || 0) * 100;
      const d1m = p1 - pm;
      const mkRow = isLatest ? ((st.mktBook || {})[b] || null) : null;
      const rawAsk = mkRow ? (mkRow.best_ask ?? mkRow.yes_ask) : null;
      const ask = rawAsk != null && rawAsk !== "" && isFinite(Number(rawAsk)) ? Number(rawAsk) : null;
      mktPart = ` · 市场 <b style="color:${mktCol}">${pm.toFixed(1)}%</b>（P1−市场 ${d1m >= 0 ? "+" : "−"}${Math.abs(d1m).toFixed(1)}%${ask != null ? ` · 卖一 ${ask.toFixed(3)}` : ""}）`;
    } else {
      const d10 = p1 - p0;
      mktPart = `（较P0 ${d10 >= 0 ? "+" : "−"}${Math.abs(d10).toFixed(1)}%）`;
    }
    el.innerHTML = `<b>${sdEsc(b)}</b>：P0 ${p0.toFixed(1)}% · P_seb <span style="color:#2563eb">${ps.toFixed(1)}%</span> · P1 <b style="color:var(--c)">${p1.toFixed(1)}%</b>${mktPart}`;
  };
  window.sdRefreshTriMarket = function(day){
    if(!day || typeof document === "undefined") return;
    const stPrefix = (typeof SD !== "undefined" && SD && SD.data && SD.data.station_id) ? String(SD.data.station_id) + "_" : "";
    const keyId = String(stPrefix + (day.event_date || "day") + "_p1_tri").replace(/[^a-zA-Z0-9_-]/g, "_");
    const box = document.querySelector(`.sd-tri-box[data-tri-key="${keyId}"]`);
    const st = (window.__SD_TRI_STORE || {})[keyId];
    if(!box || !st || !st.frames.length) return;
    const vec = (day.market && day.market.vector && Object.keys(day.market.vector).length) ? day.market.vector : null;
    const newBook = _sdTriBuildMktBook(day);
    st.day = day;
    st.mktBook = newBook;
    if(vec) st.frames[st.frames.length - 1].mkt = vec;
    const vecMax = vec ? Object.values(vec).reduce((m, v) => Math.max(m, Number(v) || 0), 0) : 0;
    const hasNewBkt = vec ? Object.keys(vec).some(b => (Number(vec[b]) || 0) >= 0.008 && !st.buckets.includes(b)) : false;
    if((!st.lay.hasMkt && vec) || vecMax > st.lay.yMax || hasNewBkt){
      const e = (day.stages || {}).P1;
      if(e){
        const html = sdP1TriDistChart(day, e);
        if(html){
          const tmp = document.createElement("div");
          tmp.innerHTML = html;
          if(tmp.firstElementChild) box.replaceWith(tmp.firstElementChild);
        }
      }
      return;
    }
    if(st.followLatest !== false){
      _sdTriApplyFrame(keyId, st.frames.length - 1, false);
    }
  };
}
function sdP1TriDistChart(day, e){
  if(!day || !e) return "";
  const frames = _sdTriBuildFrames(day, e);
  if(!frames.length) return "";
  const buckets = _sdTriPickBuckets(frames, day);
  if(!buckets.length) return "";
  const lay = _sdTriComputeLayout(buckets, frames);
  const mktBook = _sdTriBuildMktBook(day);
  const stPrefix = (typeof SD !== "undefined" && SD && SD.data && SD.data.station_id) ? String(SD.data.station_id) + "_" : "";
  const keyId = String(stPrefix + (day.event_date || "day") + "_p1_tri").replace(/[^a-zA-Z0-9_-]/g, "_");
  let activeIdx = frames.length - 1;
  if(typeof window !== "undefined"){
    window.__SD_TRI_STORE = window.__SD_TRI_STORE || {};
    const prev = window.__SD_TRI_STORE[keyId];
    if(prev && prev.timer){ clearInterval(prev.timer); prev.timer = null; }
    const follow = prev ? (prev.followLatest !== false) : true;
    activeIdx = follow ? (frames.length - 1) : Math.max(0, Math.min(frames.length - 1, prev.idx || 0));
    window.__SD_TRI_STORE[keyId] = {frames, buckets, lay, day, mktBook, idx: activeIdx, followLatest: follow, timer: null};
  }
  const frame = frames[activeIdx];
  const n = frames.length;
  const isLatest = activeIdx === n - 1;
  const ctrlHtml = n >= 2
    ? `<div class="sd-tri-ctrl">`
      + `<button type="button" class="sd-tri-btn sd-tri-play" onclick="sdTriPlay('${sdEsc(keyId)}')" title="按盘中时间顺序动态播放 P0 / P_seb / P1 / 市场盘口 概率分布演变">▶ 播放演变</button>`
      + `<button type="button" class="sd-tri-btn" onclick="sdTriStep('${sdEsc(keyId)}',-1)" title="上一笔变化">‹</button>`
      + `<input type="range" class="sd-tri-slider" min="0" max="${n - 1}" value="${activeIdx}" oninput="sdTriSeek('${sdEsc(keyId)}',this.value)" aria-label="盘中时点滑块">`
      + `<button type="button" class="sd-tri-btn" onclick="sdTriStep('${sdEsc(keyId)}',1)" title="下一笔变化">›</button>`
      + `<span class="sd-tri-idx">${activeIdx + 1}/${n}</span>`
      + `<button type="button" class="sd-tri-btn sd-tri-latest${isLatest ? " active" : ""}" onclick="sdTriLatest('${sdEsc(keyId)}')" title="跳回并跟随最新实时分布">最新</button>`
      + `</div>`
    : `<div class="sd-tri-ctrl"><span class="sd-tri-idx"><span class="sd-tri-live-dot"></span>实时</span></div>`;
  const svgInner = _sdTriRenderSvgInner(buckets, frame, lay, keyId, mktBook, isLatest);
  const mktLeg = `<span class="sd-tri-leg-i"><i class="sd-tri-sw mkt" style="border-top-color:${_sdTriMktCol()}"></i>市场盘口${lay.hasMkt ? "" : "（暂无）"}</span>`;
  return `<div class="sd-tri-box" data-tri-key="${sdEsc(keyId)}">`
    + `<div class="sd-tri-hd">`
    + `<div class="sd-tri-title"><span>P0 · P_seb · P1 · 市场盘口 分桶概率分布对比</span>`
    + `<span class="sd-tri-leg">`
    + `<span class="sd-tri-leg-i"><i class="sd-tri-sw p0"></i>P0 盘前先验</span>`
    + `<span class="sd-tri-leg-i"><i class="sd-tri-sw seb"></i>P_seb 盘中物理</span>`
    + `<span class="sd-tri-leg-i"><i class="sd-tri-sw p1"></i>P1 正式融合</span>`
    + mktLeg
    + `</span></div>`
    + ctrlHtml
    + `</div>`
    + `<div class="sd-tri-svg-wrap"><svg class="sd-tri-svg" viewBox="0 0 ${lay.W} ${lay.H}" role="img" aria-label="P0、P_seb、P1 与市场盘口分桶概率对比图">${svgInner}</svg></div>`
    + `<div class="sd-tri-foot">`
    + `<div class="sd-tri-meta">${_sdTriFootMetaHtml(frame, isLatest, day)}</div>`
    + `<div class="sd-tri-hover">悬停温度桶看 P0 / P_seb / P1 / 市场盘口 精确对比</div>`
    + `</div>`
    + `</div>`;
}
function sdP1HeroCard(day){
  const stage = "P1";
  const e = (day.stages || {})[stage], st = (e || {}).stats || {};
  const mk = ((day.market || {}).stats || {}).mean_c;
  const isSeb = sdIsSebP1(e);
  const isMos = sdIsProdP1(e);
  const title = isSeb || !e ? "P1 概率（P0＋SEB）" : "P1 概率（P0＋MOS）";
  const tag = sdStageVersionTag(stage, e);
  if(!e){
    const sideStrip = sdSideTempStrip(day);
    return `<div class="sd-p1-hero sd-p1-hero-empty" style="--c:${SD_COL.P1}">`
      + `<div class="sd-p1-hero-hd"><div class="sd-p1-hero-title"><span class="sd-mc-t">${title}</span><span class="sd-mc-tag">${sdEsc(tag)}</span></div></div>`
      + `<div class="muted sd-sub">${sdP1WaitReasonText(day)}</div>${sideStrip}</div>`;
  }
  const at = String(e.decided_at_utc || "").slice(0, 19);
  const prior = (day.timeline || []).filter(t => t.stage === stage && String(t.at_utc).slice(0, 19) < at);
  const pv = prior.length ? prior[prior.length - 1] : null;
  const dPrev = pv && st.mean_c != null && (pv.stats || {}).mean_c != null ? st.mean_c - pv.stats.mean_c : null;
  const dMkt = mk == null || st.mean_c == null ? null : st.mean_c - mk;
  const preMean = (e.stage_move || {}).pre ? e.stage_move.pre.mean_c : null;
  const dRoot = preMean == null || st.mean_c == null ? null : st.mean_c - preMean;
  const meanP = st.mean_bucket ? (e.vector || {})[st.mean_bucket] : null;
  const corner = isMos ? sdMosSatCorner(e) : "";
  const cmpBadge = (lab, d, tip) => d == null || !isFinite(d) ? "" : `<span class="sd-mc-cmp ${d > 0.05 ? "up" : d < -0.05 ? "down" : "flat"}" title="${sdEsc(tip)}">${lab} <b>${sdTempSg(d, 2, day)}</b></span>`;
  const cmps = [
    cmpBadge("比上次", dPrev, "本次分布均值减同阶段上一次决策的分布均值"),
    cmpBadge("比市场", dMkt, "分布均值减市场均值"),
    cmpBadge(`比 ${e.root_stage || "P0"} 根`, dRoot, "本次 P1 分布均值减所绑定 P0 根均值"),
  ].filter(Boolean).join("");
  const hh2 = e.evidence_hour != null ? `${String(e.evidence_hour).padStart(2, "0")}:00` : "";
  const seb = (e && e.seb) || {};
  const isV11 = !!(isSeb && (/^p0_seb_bayes_v(1[1-9]|[2-9]\d)/.test(String(e.version || "")) || seb.is_v11 === true || seb.mixture_pi_break != null));
  const isThreeState = !!(isSeb && (/^p0_seb_bayes_v(2[1-9]|[3-9]\d)/.test(String(e.version || "")) || seb.mixture_pi_adv != null));
  const isV23Plus = !!(isSeb && /^p0_seb_bayes_v(2[3-9]|[3-9]\d)/.test(String(e.version || "")));
  const wSeb = seb.w_seb != null && isFinite(seb.w_seb) ? Math.max(0, Math.min(1, Number(seb.w_seb))) : null;
  const tauV = seb.tau != null && isFinite(seb.tau) ? Number(seb.tau) : null;
  const exList = Array.isArray(e.excluded) ? e.excluded : [];
  const exSet = new Set(exList);
  const allVecKeys = Object.keys(e.vector || {});
  const totalBkts = allVecKeys.length || ((e.stage_move || {}).buckets || []).length;
  const liveBkts = totalBkts > 0 ? Math.max(0, totalBkts - exList.length) : null;
  const liveKeysSorted = allVecKeys.filter(k => !exSet.has(k)).sort((a, b) => sdBucketTempOrder(a) - sdBucketTempOrder(b));
  const b0Bucket = seb.b0_bucket || (liveKeysSorted.length ? liveKeysSorted[0] : null);
  const piBreak = seb.mixture_pi_break != null && isFinite(seb.mixture_pi_break) ? Math.max(0, Math.min(1, Number(seb.mixture_pi_break))) : null;
  const dmuBreak = seb.mixture_dmu_break_c != null && isFinite(seb.mixture_dmu_break_c) ? Number(seb.mixture_dmu_break_c) : null;
  const muLock = seb.mixture_mu_lock_c != null && isFinite(seb.mixture_mu_lock_c)
    ? Number(seb.mixture_mu_lock_c)
    : (seb.mu_fut_c != null && isFinite(seb.mu_fut_c) ? Number(seb.mu_fut_c) : null);
  const muBreak = seb.mixture_mu_break_c != null && isFinite(seb.mixture_mu_break_c)
    ? Number(seb.mixture_mu_break_c)
    : (muLock != null && dmuBreak != null ? muLock + dmuBreak : null);
  const piAdv = seb.mixture_pi_adv != null && isFinite(seb.mixture_pi_adv) ? Math.max(0, Math.min(1, Number(seb.mixture_pi_adv))) : null;
  const dmuAdv = seb.mixture_dmu_adv_c != null && isFinite(seb.mixture_dmu_adv_c) ? Number(seb.mixture_dmu_adv_c) : null;
  const muAdv = seb.mixture_mu_adv_c != null && isFinite(seb.mixture_mu_adv_c)
    ? Number(seb.mixture_mu_adv_c)
    : (muLock != null && dmuAdv != null ? muLock + dmuAdv : null);
  const meta = [
    `<span title="${sdEsc(`分布均值（最终概率向量按桶代表温度加权）${st.mean_bucket ? `；均值桶 ${st.mean_bucket}${meanP != null ? " " + sdPc(meanP, 0) : ""}` : ""}`)}">均值 <b>${sdTemperature(st.mean_c, day)}</b></span>`,
    st.median_c != null ? `<span title="累计概率达到 50% 的中位数温度">中位 <b>${sdTemp(st.median_c, 2, day)}</b></span>` : "",
    preMean != null ? `<span>根均值（${sdEsc(e.root_stage || "P0")}） <b>${sdTemp(preMean, 2, day)}</b></span>` : "",
    hh2 ? `<span>证据 <b>${hh2}</b>${e.evidence_phase ? `（${sdEsc(e.evidence_phase)}）` : ""}</span>` : "",
    e.running_high_c != null ? `<span>已报最高 <b>${sdTemp(e.running_high_c, 1, day)}</b></span>` : "",
  ].filter(Boolean).join(" · ");
  const kDisCold = seb.k_dis_cold_term != null && isFinite(seb.k_dis_cold_term) ? Number(seb.k_dis_cold_term) : null;
  const lamLin = seb.lam_lin != null && isFinite(seb.lam_lin) ? Number(seb.lam_lin) : null;
  const stageBProtParts = [
    !isV11 && kDisCold != null && kDisCold > 0.005
      ? `<span class="sd-mc-cmp" style="background:rgba(180,83,9,.12);color:#b45309;border-color:rgba(180,83,9,.28)" title="${sdEsc(`旧版 v9 单侧冷否决保护：盘中纯物理预测比盘前 P0 偏冷时温和拉宽分布约 +${Math.round((Math.exp(kDisCold) - 1) * 100)}%`)}">冷否决保护 <b>+${kDisCold.toFixed(2)}</b></span>`
      : "",
    lamLin != null
      ? `<span class="sd-mc-cmp" style="background:color-mix(in srgb,#0f766e 10%,transparent);color:#0f766e;border-color:color-mix(in srgb,#0f766e 32%,transparent)" title="Stage-B S3 几何-线性抗极值尾部保底混合比例（λ_lin）：防止尾部温度桶概率被极端相乘压死归零（仅入 P1 融合概率）">防极端归零保底 <b>${(lamLin * 100).toFixed(1)}%</b></span>`
      : "",
  ].filter(Boolean).join(" ");
  const hasServerProt = isV11 ? (lamLin != null) : (kDisCold != null || lamLin != null);
  const stageBProtSlot = isSeb
    ? `<span class="sd-p1-stageb-prot" data-p1-day="${sdEsc(day.event_date || "")}" data-has-server="${hasServerProt ? "1" : "0"}">${stageBProtParts}</span>`
    : "";
  const poolActiveN = isV23Plus ? 10 : 11;
  const wbCard = (typeof D !== "undefined" && D && D.seb_bayes_whitebox) || {};
  const isV32Card = wbCard.stage_b_pooling_mode === "S3_SERIAL_PCHIP_D3_V32" || /^p0_seb_bayes_v(3[2-9]|[4-9]\d)/.test(String(e.version || ""));
  const d3OnCard = isV32Card && wbCard.enable_d3 === true;
  const poolModeLbl = wbCard.stage_b_pooling_mode || (isV32Card ? "S3_SERIAL_PCHIP_D3_V32" : "S3_COND_M1_PRESERVE_P0_11");
  const archPill = isV11
    ? `<span class="sd-mc-cmp" style="background:color-mix(in srgb,var(--c) 11%,transparent);color:var(--c);border-color:color-mix(in srgb,var(--c) 32%,transparent);font-weight:700" title="${sdEsc(isV32Card ? `SEB-BSM 串行正交解耦架构（${poolModeLbl}）：Stage-A 三态物理混合${d3OnCard ? "＋D3 细网格自校准输出 P_seb_cal" : ""} → Stage-B 纯 NumPy PCHIP 刚性平移＋Condition-First 外置总温控串行更新（${poolActiveN} 活跃全局标量，零 CDF 回调，零气象补丁，零单站特权）` : (isThreeState ? `SEB-BSM 三态融合架构：Stage-A 三态物理混合（维持态 μ_lock / 破云态 μ_break / 平流突破态 μ_adv ＋ A2FLOOR 轻重尾垫）＋ Stage-B ${poolModeLbl}（${poolActiveN} 活跃全局标量纯信息论池化，先条件化存活集 {b ≥ b_obs}，零气象特征补丁，零单站特权）` : `T8 锁定架构：二元混合（维持态 μ_lock / 破云态 μ_break）＋ ${poolModeLbl}（${poolActiveN} 全局标量纯信息论池化，先条件化存活集 {b ≥ b_obs}，零气象特征补丁，零单站特权）`))}">${isV32Card ? `SEB-BSM 串行解耦（${d3OnCard ? "D3温校 · " : ""}PCHIP · ${poolActiveN} 标量）` : (isThreeState ? `SEB-BSM 三态融合（${poolActiveN} 标量 · 零气象补丁）` : `SEB-BSM 极简融合（${poolActiveN} 标量 · 零气象补丁）`)}</span>`
    : "";
  const supportText = `有效温度桶（已排除已超低温桶）${liveBkts != null ? ` · 有效 <b>${liveBkts}</b> 桶` : ""}${exList.length ? ` / 已排除 <b>${exList.length}</b> 桶` : " / 暂无排除"}${b0Bucket ? ` · 保底桶 <b>${sdEsc(b0Bucket)}</b>` : ""}${e.running_high_c != null ? ` · 已出最高 <b>${sdTemp(e.running_high_c, 1, day)}</b>` : ""}`;
  const supportBadge = `<span class="sd-mc-cmp" style="background:color-mix(in srgb,var(--text) 5%,transparent);color:var(--text);border-color:color-mix(in srgb,var(--line) 90%,transparent)" title="${sdEsc(exList.length ? `Condition-First 先条件化存活集 {b ≥ b_obs}（R_max ${e.running_high_c != null ? sdTemp(e.running_high_c, 1, day) : "—"}）：已排除温度桶 ${exList.join("、")}` : "Condition-First 先条件化存活集 {b ≥ b_obs}：尚无桶被已报最高温截断")}">${supportText}</span>`;
  const zeroPatchBadge = isV11
    ? `<span class="sd-mc-cmp" style="background:transparent;color:var(--muted);border-color:color-mix(in srgb,var(--line) 85%,transparent)" title="${sdEsc(isV32Card ? "Stage-B 纯 NumPy 串行解耦严禁回调 Stage-A CDF、严禁掺入气象补丁或单站特权" : "Stage-B S3 纯信息论融合仅依赖白天进度与先验宽度/分歧度，严禁二次掺入气象特征补丁或单站特权")}">${isV32Card ? "零CDF回调 · 零单站特权" : "零单站特权"}</span>`
    : "";
  const hasBkAlert = isV11 && piBreak != null && piBreak > 0.01;
  const hasAdvAlert = isV11 && piAdv != null && piAdv > 0.01;
  const breakAlertParts = [];
  if(hasBkAlert){
    breakAlertParts.push(`<span class="sd-mc-cmp" style="background:rgba(217,119,6,.14);color:#b45309;border-color:rgba(217,119,6,.42);font-weight:600" title="${sdEsc(`三态物理混合·破云态激活（π_break = ${(piBreak * 100).toFixed(1)}%，Δμ_break = ${dmuBreak != null ? sdTempSg(dmuBreak, 2, day) : "—"}）：P1 主动保留上尾破云补涨质量（维持态 μ_lock ${muLock != null ? sdTemp(muLock, 2, day) : "—"} → 破云态 μ_break ${muBreak != null ? sdTemp(muBreak, 2, day) : "—"}），防止过早锁死保底桶 b0`)}">破云冲高风险 <b>${(piBreak * 100).toFixed(1)}%</b>${muLock != null && muBreak != null ? `（${sdTemp(muLock, 2, day)} → ${sdTemp(muBreak, 2, day)}）` : ""}</span>`);
  }
  if(hasAdvAlert){
    breakAlertParts.push(`<span class="sd-mc-cmp" style="background:rgba(147,51,234,.14);color:#7e22ce;border-color:rgba(147,51,234,.42);font-weight:600" title="${sdEsc(`三态物理混合·平流突破态激活（π_adv = ${(piAdv * 100).toFixed(1)}%，Δμ_adv = ${dmuAdv != null ? sdTempSg(dmuAdv, 2, day) : "—"}）：暖平流或锋面突破冷垫风险（维持态 μ_lock ${muLock != null ? sdTemp(muLock, 2, day) : "—"} → 平流突破态 μ_adv ${muAdv != null ? sdTemp(muAdv, 2, day) : "—"}），主动保留高温桶上尾概率`)}">平流突破风险 <b>${(piAdv * 100).toFixed(1)}%</b>${muLock != null && muAdv != null ? `（${sdTemp(muLock, 2, day)} → ${sdTemp(muAdv, 2, day)}）` : ""}</span>`);
  }
  const breakAlertPill = breakAlertParts.length
    ? breakAlertParts.join("")
    : (isV11 && muLock != null)
      ? `<span class="sd-mc-cmp" style="background:transparent;color:var(--muted);border-color:color-mix(in srgb,var(--line) 80%,transparent)" title="${sdEsc(`当前处于单态收敛（π_break = ${piBreak != null ? (piBreak * 100).toFixed(1) : "0.0"}%，π_adv = ${piAdv != null ? (piAdv * 100).toFixed(1) : "0.0"}%，μ_lock = ${sdTemp(muLock, 2, day)}）`)}">当前无破云/平流突破 · 单一剧本</span>`
      : "";
  const p0Pct = wSeb != null ? Math.round((1 - wSeb) * 100) : null;
  const sebPct = wSeb != null ? Math.round(wSeb * 100) : null;
  const weightBarRow = wSeb != null
    ? `<div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px;font-size:11.5px;color:var(--muted)">`
      + `<span style="white-space:nowrap" title="盘前先验 P0 在有效温度桶集合 {b ≥ b_obs} 上的融合权重 (1 − w_seb)">盘前预报权重 <b style="color:var(--text)">${p0Pct}%</b></span>`
      + `<div style="flex:1;min-width:110px;height:8px;border-radius:999px;overflow:hidden;display:flex;background:color-mix(in srgb,var(--line) 55%,transparent)" title="${sdEsc(`Stage-B S3 融合权重：P0_alive ${p0Pct}% × P_seb_alive ${sebPct}%${lamLin != null ? ` · 防归零保底 λ_lin ${(lamLin * 100).toFixed(1)}%` : ""}`)}">`
      + `<span style="width:${p0Pct}%;background:#64748b"></span>`
      + `<span style="width:${sebPct}%;background:var(--c)"></span>`
      + `</div>`
      + `<span style="white-space:nowrap" title="盘中物理 P_seb 在有效温度桶集合 {b ≥ b_obs} 上的融合权重 w_seb">盘中实况权重 <b style="color:var(--c)">${sebPct}%</b></span>`
      + stageBProtSlot
      + `</div>`
    : (stageBProtSlot ? `<div style="display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:11.5px">${stageBProtSlot}</div>` : "");
  const fusionHeader = isSeb
    ? `<div class="sd-p1-t8-header" style="padding:8px 11px;border-radius:8px;background:color-mix(in srgb,var(--bg,#f8fafc) 72%,var(--card,#fff));border:1px solid color-mix(in srgb,var(--line) 80%,transparent);margin-bottom:10px;display:flex;flex-direction:column;gap:7px">`
      + `<div style="display:flex;flex-wrap:wrap;align-items:center;gap:6px">${supportBadge}${breakAlertPill}${zeroPatchBadge}</div>`
      + weightBarRow
      + `</div>`
    : "";
  const modeC = sdContinuousModeC(e);
  const headlineVal = modeC != null ? sdTemperature(modeC) : (st.mode ? sdEsc(st.mode) : sdTemperature(st.mean_c));
  const centerTip = `连续众数（Mode，严格落在众数桶 ${st.mode || "—"} 内，保留 2 位小数）${st.mode ? ` · 众数桶 ${st.mode}${st.mode_p != null ? ` (${sdPc(st.mode_p, 1)})` : ""}` : ""}；分布均值 ${sdTemperature(st.mean_c, day)}${st.median_c != null ? `；中位数 ${sdTemp(st.median_c, 2, day)}` : ""}；版本 ${e.version || (typeof curP1Ver === "function" ? curP1Ver() : "P1")}（零宽限）；决策于 ${sdLocal(e.decided_at_utc, true)}`;
  const trendHtml = sdStageTrend(day, stage);
  const moveHtml = sdStageMove(e, stage, day);
  const triDistHtml = isSeb ? sdP1TriDistChart(day, e) : "";
  const recentHtml = sdRecentRuns(day, stage);
  const recentFold = sdFoldRecent("p1-hero-recent", "最近 10 次 P1 变化", recentHtml);
  return `<div class="sd-p1-hero" style="--c:${SD_COL.P1}">`
    + `<div class="sd-p1-hero-hd">`
    + `<div class="sd-p1-hero-title"><span class="sd-mc-t">${title}</span><span class="sd-mc-tag">${sdEsc(tag)}</span>${archPill}${sdAgeSpan(e.decided_at_utc, "sd-age sd-bare")}${sdTrendBadge(dPrev, "本次分布均值比同阶段上一次决策")}</div>`
    + `<div class="sd-p1-hero-badges">${corner}</div>`
    + `</div>`
    + fusionHeader
    + `<div class="sd-p1-hero-grid">`
    + `<div class="sd-p1-col sd-p1-col-main">`
    + `<div class="sd-p1-numrow" title="${sdEsc(centerTip)}"><b class="sd-p1-val">${headlineVal}</b>${st.mode ? `<span class="sd-p1-mode">众数 <b>${sdEsc(st.mode)}</b>${st.mode_p != null ? ` <i>${sdPc(st.mode_p, 1)}</i>` : ""}</span>` : ""}</div>`
    + (cmps ? `<div class="sd-mc-cmps">${cmps}</div>` : "")
    + `<div class="sd-p1-meta">${meta}</div>`
    + (trendHtml ? `<div class="sd-p1-trend">${trendHtml}</div>` : "")
    + sdSideTempStrip(day)
    + `</div>`
    + `<div class="sd-p1-col sd-p1-col-phys">${moveHtml || `<div class="muted sd-sub">暂无阶段挪动详情</div>`}</div>`
    + `</div>`
    + triDistHtml
    + (recentFold ? `<div class="sd-p1-runs-fold">${recentFold}</div>` : "")
    + `</div>`;
}
function sdProbabilityCards(day, split){
  const mk = ((day.market || {}).stats || {}).mean_c;
  // Against the previous served decision of the same stage.
  const previousOf = (stage, e) => {
    if(!e) return null;
    const at = String(e.decided_at_utc || "").slice(0, 19);
    const prior = (day.timeline || []).filter(t => t.stage === stage && String(t.at_utc).slice(0, 19) < at);
    return prior.length ? prior[prior.length - 1] : null;
  };
  // The stages in the estimate cards' one layout (user 2026-10-18「统一风格」
  // 「重新优化6个卡片的排版」): name, the stage's centre big with its mode bucket,
  // the move since its last decision and the gap to the market, one line of the
  // distribution, the day's trend, then the last five decisions.
  const cards = ["P0", "P1"].map(stage => {
    const e = (day.stages || {})[stage], st = (e || {}).stats || {};
    const isSeb = stage === "P1" && sdIsSebP1(e);
    const isMos = stage === "P1" && sdIsProdP1(e);
    const title = stage === "P1" ? (isSeb || !e ? "P1 概率（P0＋SEB）" : "P1 概率（P0＋MOS）") : `${stage} 概率`;
    const tag = sdStageVersionTag(stage, e);
    const cardCls = stage === "P1" ? "sd-mc-hero" : "sd-mc-support";
    if(!e) return sdModelCard({title, tag, color: SD_COL[stage], cls: cardCls,
      empty: stage === "P1" ? "等待 P0＋SEB 贝叶斯信封（当前由 P0 服务）" : "等待该阶段的概率信封"});
    const pv = previousOf(stage, e);
    const meanP = st.mean_bucket ? (e.vector || {})[st.mean_bucket] : null;
    // User 2026-10-25 「22.34°C 和 22.38°C 对不上」: every number on the three cards
    // is the served vector's distribution mean -- the big one, "since last", the
    // root and the move box -- so a root reads the same on its own card and on
    // the card built on it.  P0's pool centre (before the width layers) is a
    // different quantity and lives in the tooltip only.
    const centerLabel = `分布均值（最终概率向量按桶代表温度加权）${stage === "P0" && e.model_center_c != null ? `；模型中心 ${sdTemp(e.model_center_c, 2, day)}（服务分布回归时即回归中心 μ），与分布均值不同` : isSeb ? `；版本 ${e.version}（地表能量收支＋贝叶斯状态机，零宽限）` : isMos ? `；版本 ${e.version}（FROZEN_BASE_ONLY，零宽限）` : ""}`;
    const rootLabel = `根均值（${sdEsc(e.root_stage || "P0")}）`;
    const mosHour = isMos && e.evidence_hour != null ? `证据 ${String(e.evidence_hour).padStart(2, "0")}:00（${sdEsc(e.evidence_phase || "—")}）` : "";
    const mosSatSub = isMos ? sdMosSatInline(e) : "";
    const corner = isMos ? sdMosSatCorner(e) : "";
    // User 2026-12-06 (「改为众数（Mode）」「小数点后不要隐藏」): show continuous mode
    // temperature (2 decimals, strictly inside the mode bucket) as the headline, paired
    // with the mode bucket and 1-decimal probability, keeping mean & median in sub-line.
    const modeC = sdContinuousModeC(e);
    const headlineVal = modeC != null ? sdTemperature(modeC, day) : (st.mode ? sdEsc(st.mode) : sdTemperature(st.mean_c, day));
    const modeHeadlineTip = `连续众数（Mode，严格落在众数桶 ${st.mode || "—"} 内，保留 2 位小数）${st.mode && st.mode_p != null ? ` · ${sdPc(st.mode_p, 1)}` : ""}；${centerLabel}${st.median_c != null ? `；中位数 ${sdTemp(st.median_c, 2, day)}` : ""}；决策于 ${sdLocal(e.decided_at_utc, true)}`;
    return (split ? sdChainCard : sdModelCard)({title, tag, color: SD_COL[stage], cls: cardCls, corner,
      fresh: sdAgeSpan(e.decided_at_utc, "sd-age sd-bare")
        + (split ? sdTrendBadge(pv && st.mean_c != null && (pv.stats || {}).mean_c != null ? st.mean_c - pv.stats.mean_c : null, "本次分布均值比同阶段上一次决策") : ""),
      value: headlineVal, valueTip: modeHeadlineTip,
      mode: st.mode, modeP: st.mode_p, modePDec: 1,
      modeLabel: "众数",
      cmp: [["比上次", pv && st.mean_c != null && (pv.stats || {}).mean_c != null ? st.mean_c - pv.stats.mean_c : null, "本次分布均值减同阶段上一次决策的分布均值"],
            ["比市场", mk == null || st.mean_c == null ? null : st.mean_c - mk, "分布均值减市场均值"]],
      sub: stage === "P0"
        ? (() => {
            const g = e.ngr || {};
            const fScale2 = sdIsF(day) ? 3.24 : 1, varU = sdIsF(day) ? "°F²" : "°C²";
            const parts = [
              `<span title="${sdEsc(`${centerLabel}${st.mean_bucket ? `；均值桶 ${st.mean_bucket}${meanP != null ? " " + sdPc(meanP, 0) : ""}` : ""}${st.median_c != null ? `；中位数 ${sdTemp(st.median_c, 2, day)}` : ""}`)}">分布均值 <b>${sdTemperature(st.mean_c, day)}</b><span class="muted">（＝交付中心）</span></span>`,
              g.mu_c != null && isFinite(Number(g.mu_c)) ? `<span title="P0 连续分布回归中心 μ（经切桶与 0.1% 保底地板后得到分布均值）">回归中心 <b>${sdTemp(Number(g.mu_c), 2, day)}</b></span>` : "",
              g.sd_c != null && isFinite(Number(g.sd_c)) ? `<span title="P0 回归方差 σ² 与宽度 σ">方差 <b>${(Number(g.sd_c) * Number(g.sd_c) * fScale2).toFixed(2)}${varU}</b> (σ ${sdTempDiff(Number(g.sd_c), 2, day)})</span>` : "",
            ].filter(Boolean);
            return parts.join(" · ");
          })()
        : [`<span title="${sdEsc(`${centerLabel}${st.mean_bucket ? `；均值桶 ${st.mean_bucket}${meanP != null ? " " + sdPc(meanP, 0) : ""}` : ""}`)}">均值 <b>${sdTemperature(st.mean_c, day)}</b></span>`,
           st.median_c != null ? `<span title="累计概率达到 50% 的中位数温度">中位 <b>${sdTemp(st.median_c, 2, day)}</b></span>` : "",
           `<span title="本阶段实际引用的前序信封（服务向量）的分布均值，更新前的输入">${rootLabel} <b>${sdTemp((e.stage_move || {}).pre ? e.stage_move.pre.mean_c : null, 2, day)}</b></span>`,
           mosHour ? `<span title="宪章 285：按实际到货截断时刻选用的最新完整证据小时与 phase">${mosHour}</span>` : "",
           mosSatSub ? `<span title="本次 P0＋MOS 信封实际采用的卫星日照来源与血统">${mosSatSub}</span>` : ""].filter(Boolean).join(" · "),
      trend: stage === "P0" ? "" : sdStageTrend(day, stage),
      body: stage === "P0"
        ? `<div class="sd-p0-core-grid">${sdNgrBlock(e.ngr, st.mean_c, {omitWxDrawer: true})}${sdP0StageAHandoff(day, e)}</div>`
          + (typeof sdV17AnalogDrawer === "function" ? sdV17AnalogDrawer(e.ngr) : "")
          + (typeof sdP0History30dBlock === "function" ? sdP0History30dBlock() : "")
        : sdStageMove(e, stage, day),
      body2: stage === "P0" ? sdP0EvoPanel(day) : sdRecentRuns(day, stage)});
  });
  if(split) return {P0: cards[0], P1: cards[1]};
  return cards.join("");
}
// Charter 281 (user 2026-10-25 「按 N2 形态重建 P0」): the P0 card's box is the
// regression's move against the older layers' vector (the fallback) -- before
// -> after, its inputs in one line, the daily fit's walk-forward verdict below
// (D.p0_ngr).  When it is not served, one grey line says why.
function sdP0History30dBlock(){
  const H = (typeof SD !== "undefined" && SD && SD.data) ? SD.data.p0_history_30d : null;
  if(!H || !Array.isArray(H.days) || !H.days.length) return "";
  const scored = Number(H.scored || 0);
  const hits = Number(H.hits || 0);
  const misses = Number(H.misses || 0);
  const pct = scored > 0 && H.hit_rate != null ? `${(Number(H.hit_rate) * 100).toFixed(1)}%` : "—";
  const mae = H.mae_c != null ? ` · MAE ${sdTempDiff(H.mae_c, 2)}` : "";
  const bias = H.bias_c != null ? ` · 偏差 ${sdTempSg(H.bias_c, 2)}` : "";
  const cells = H.days.map(r => {
    const cls = r.hit === true ? "hit" : r.hit === false ? "miss" : "none";
    const dd = String(r.date || "").slice(8, 10) || "—";
    const status = r.hit === true ? "命中" : r.hit === false ? "Miss" : "无数据";
    const p0Txt = r.p0_bucket
      ? `${r.p0_bucket}${r.p0_mean_c != null ? `（均值 ${sdTemp(r.p0_mean_c, 2)}` + (r.p0_mode_p != null ? `，众数 ${sdPc(r.p0_mode_p, 0)}` : "") + "）" : ""}`
      : "—";
    const trTxt = r.truth_c != null
      ? `${sdTemp(r.truth_c, 1)}${r.truth_bucket ? `（${r.truth_bucket}）` : ""}`
      : "未结算";
    const errTxt = (r.truth_c != null && r.p0_mean_c != null) ? ` · 真值−P0 ${sdTempSg(r.truth_c - r.p0_mean_c, 2)}` : "";
    const srcTxt = r.source === "envelope" ? "最新 P0" : r.source === "first_forecast" ? "首次 P0" : "";
    const tip = `${r.date} · ${status}\nP0 预测：${p0Txt}${srcTxt ? ` [${srcTxt}]` : ""}\n正式真值：${trTxt}${errTxt}`;
    return `<span class="sd-p0h-cell ${cls}" title="${sdEsc(tip)}">${sdEsc(dd)}</span>`;
  }).join("");
  const rangeStr = `${H.days[0].date.slice(5)} ~ ${H.days[H.days.length - 1].date.slice(5)}`;
  return `<div class="sd-p0h-box">
    <div class="sd-p0h-head">
      <span class="sd-p0h-title">近 30 天命中 <b>${hits}/${scored}</b>（${pct}）<span class="muted">${mae}${bias}</span></span>
      <span class="sd-p0h-legend muted" title="${sdEsc(`命中 ${hits} · 未中 ${misses}`)}">${sdEsc(rangeStr)}</span>
    </div>
    <div class="sd-p0h-grid">${cells}</div>
  </div>`;
}
function sdDetHistory30dBlock(){
  const H = (typeof SD !== "undefined" && SD && SD.data) ? SD.data.det_history_30d : null;
  if(!H || !Array.isArray(H.days) || !H.days.length) return "";
  const scored = Number(H.scored || 0);
  const hits = Number(H.hits || 0);
  const misses = Number(H.misses || 0);
  const pct = scored > 0 && H.hit_rate != null ? `${(Number(H.hit_rate) * 100).toFixed(1)}%` : "—";
  const mae = H.mae_c != null ? ` · MAE ${sdTempDiff(H.mae_c, 2)}` : "";
  const bias = H.bias_c != null ? ` · 偏差 ${sdTempSg(H.bias_c, 2)}` : "";
  const cells = H.days.map(r => {
    const cls = r.hit === true ? "hit" : r.hit === false ? "miss" : "none";
    const dd = String(r.date || "").slice(8, 10) || "—";
    const status = r.hit === true ? "命中" : r.hit === false ? "Miss" : "无数据";
    const detTxt = r.det_bucket
      ? `${r.det_bucket}${r.det_c != null ? `（${sdTemp(r.det_c, 2)}）` : ""}`
      : (r.det_c != null ? sdTemp(r.det_c, 2) : "—");
    const trTxt = r.truth_c != null
      ? `${sdTemp(r.truth_c, 1)}${r.truth_bucket ? `（${r.truth_bucket}）` : ""}`
      : "未结算";
    const errTxt = (r.truth_c != null && r.det_c != null) ? ` · 真值−确定性 ${sdTempSg(r.truth_c - r.det_c, 2)}` : "";
    const srcTxt = r.source === "envelope" ? "最新 F" : r.source === "first_forecast" ? "挂牌 F" : "";
    const tip = `${r.date} · ${status}\n确定性预报：${detTxt}${srcTxt ? ` [${srcTxt}]` : ""}\n正式真值：${trTxt}${errTxt}`;
    return `<span class="sd-p0h-cell ${cls}" title="${sdEsc(tip)}">${sdEsc(dd)}</span>`;
  }).join("");
  const rangeStr = `${H.days[0].date.slice(5)} ~ ${H.days[H.days.length - 1].date.slice(5)}`;
  return `<div class="sd-p0h-box">
    <div class="sd-p0h-head">
      <span class="sd-p0h-title">近 30 天命中 <b>${hits}/${scored}</b>（${pct}）<span class="muted">${mae}${bias}</span></span>
      <span class="sd-p0h-legend muted" title="${sdEsc(`命中 ${hits} · 未中 ${misses}`)}">${sdEsc(rangeStr)}</span>
    </div>
    <div class="sd-p0h-grid">${cells}</div>
  </div>`;
}
function sdEnsHistory30dBlock(){
  const H = (typeof SD !== "undefined" && SD && SD.data) ? SD.data.ens_history_30d : null;
  if(!H || !Array.isArray(H.days) || !H.days.length) return "";
  const scored = Number(H.scored || 0);
  const hits = Number(H.hits || 0);
  const misses = Number(H.misses || 0);
  const pct = scored > 0 && H.hit_rate != null ? `${(Number(H.hit_rate) * 100).toFixed(1)}%` : "—";
  const mae = H.mae_c != null ? ` · MAE ${sdTempDiff(H.mae_c, 2)}` : "";
  const bias = H.bias_c != null ? ` · 偏差 ${sdTempSg(H.bias_c, 2)}` : "";
  const cells = H.days.map(r => {
    const cls = r.hit === true ? "hit" : r.hit === false ? "miss" : "none";
    const dd = String(r.date || "").slice(8, 10) || "—";
    const status = r.hit === true ? "命中" : r.hit === false ? "Miss" : "无数据";
    const ensTxt = r.ens_bucket
      ? `${r.ens_bucket}${r.ens_c != null ? `（${sdTemp(r.ens_c, 2)}）` : ""}`
      : (r.ens_c != null ? sdTemp(r.ens_c, 2) : "—");
    const trTxt = r.truth_c != null
      ? `${sdTemp(r.truth_c, 1)}${r.truth_bucket ? `（${r.truth_bucket}）` : ""}`
      : "未结算";
    const errTxt = (r.truth_c != null && r.ens_c != null) ? ` · 真值−集合 ${sdTempSg(r.truth_c - r.ens_c, 2)}` : "";
    const srcTxt = r.source === "envelope" ? "最新 μ_E" : "";
    const tip = `${r.date} · ${status}\n全球集合 μ_E：${ensTxt}${srcTxt ? ` [${srcTxt}]` : ""}\n正式真值：${trTxt}${errTxt}`;
    return `<span class="sd-p0h-cell ${cls}" title="${sdEsc(tip)}">${sdEsc(dd)}</span>`;
  }).join("");
  const rangeStr = `${H.days[0].date.slice(5)} ~ ${H.days[H.days.length - 1].date.slice(5)}`;
  return `<div class="sd-p0h-box">
    <div class="sd-p0h-head">
      <span class="sd-p0h-title">近 30 天命中 <b>${hits}/${scored}</b>（${pct}）<span class="muted">${mae}${bias}</span></span>
      <span class="sd-p0h-legend muted" title="${sdEsc(`命中 ${hits} · 未中 ${misses}`)}">${sdEsc(rangeStr)}</span>
    </div>
    <div class="sd-p0h-grid">${cells}</div>
  </div>`;
}
const SD_P0_SHAPE_NAME = {
  WN3_0P05: "WN3", IFS_HRES: "IFS", ICON_GLOBAL: "ICON全球", ICON_EU: "ICON-EU",
  ICON_D2: "ICON-D2", UKMO_GLOBAL: "UKMO", GFS_HOURLY: "GFS", GDPS: "GDPS",
  HRRR: "HRRR", ARPEGE_EU: "ARPEGE", AROME_FR: "AROME", JMA_MSM: "MSM",
};
function sdP0StageAHandoff(day, p0Stage){
  const hs = (day && day.hourly_sky) || {};
  const rows = Array.isArray(hs.rows) ? hs.rows : [];
  const p0St = (p0Stage && p0Stage.stats) || {};
  const g = (p0Stage && p0Stage.ngr) || {};
  const p1Seb = (((day && day.stages) || {}).P1 || {}).seb || {};
  const isNative = hs.temp_ref_mode === "P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE";
  const curvePts = rows
    .filter(r => r && r.hour != null && r.forecast && r.forecast.temp_c_p0 != null && isFinite(Number(r.forecast.temp_c_p0)))
    .map(r => ({
      h: Number(r.hour),
      v: Number(r.forecast.temp_c_p0),
      obs: r.obs && r.obs.temp_c != null && isFinite(Number(r.obs.temp_c)) ? Number(r.obs.temp_c) : null,
      past: !!r.past,
    }))
    .sort((a, b) => a.h - b.h);
  const anchorC = (isNative && hs.temp_ref_p0_mu_c != null && isFinite(Number(hs.temp_ref_p0_mu_c)))
    ? Number(hs.temp_ref_p0_mu_c)
    : (p0St.mean_c != null && isFinite(Number(p0St.mean_c)) ? Number(p0St.mean_c) : (g.mu_c != null && isFinite(Number(g.mu_c)) ? Number(g.mu_c) : null));
  const fScale2 = sdIsF(day) ? 3.24 : 1, varU = sdIsF(day) ? "°F²" : "°C²";
  const sdC = g.sd_c != null && isFinite(Number(g.sd_c)) ? Number(g.sd_c) : (p0St.sd_c != null && isFinite(Number(p0St.sd_c)) ? Number(p0St.sd_c) : null);
  const varDisp = sdC != null ? `${(sdC * sdC * fScale2).toFixed(2)}${varU}` : "—";
  const natSys = Array.isArray(hs.temp_ref_native_systems) ? hs.temp_ref_native_systems.filter(Boolean) : [];
  const sysLabels = natSys.map(s => SD_P0_SHAPE_NAME[s] || s);

  let peakPt = null, lowPt = null, lastObsPt = null, remMaxC = null;
  if(curvePts.length){
    peakPt = curvePts.reduce((a, b) => (b.v > a.v ? b : a), curvePts[0]);
    lowPt = curvePts.reduce((a, b) => (b.v < a.v ? b : a), curvePts[0]);
    const obsList = curvePts.filter(p => p.obs != null);
    if(obsList.length){
      lastObsPt = obsList[obsList.length - 1];
      const fut = curvePts.filter(p => p.h >= lastObsPt.h);
      if(fut.length) remMaxC = Math.max(...fut.map(p => p.v));
    }
  }
  const peakH = p1Seb.peak_hour_day_local != null && isFinite(Number(p1Seb.peak_hour_day_local))
    ? Number(p1Seb.peak_hour_day_local)
    : (peakPt ? peakPt.h : null);
  const peakHStr = peakH != null ? `${String(Math.round(peakH)).padStart(2, "0")}:00` : "—";

  let svgHtml = "";
  if(curvePts.length >= 2){
    const W = 430, H = 136, L = 34, R = 14, T = 18, B = 22;
    const allVals = curvePts.map(p => p.v).concat(curvePts.filter(p => p.obs != null).map(p => p.obs));
    if(anchorC != null) allVals.push(anchorC);
    const rawMin = Math.min(...allVals), rawMax = Math.max(...allVals);
    const pad = Math.max(0.45, (rawMax - rawMin) * 0.14);
    const lo = rawMin - pad, hi = rawMax + pad;
    const X = h => L + (W - L - R) * (h / 23);
    const Y = v => T + (H - T - B) * (hi - v) / Math.max(hi - lo, 0.2);

    const ticks = [lo + (hi - lo) * 0.12, (lo + hi) / 2, hi - (hi - lo) * 0.12];
    const grid = ticks.map(v => {
      const y = Y(v).toFixed(1);
      return `<line x1="${L}" x2="${W - R}" y1="${y}" y2="${y}" stroke="var(--line)" stroke-dasharray="2 3" opacity=".7"/>`
        + `<text x="${L - 4}" y="${(Number(y) + 3).toFixed(1)}" text-anchor="end" font-size="9.5" fill="var(--muted)">${sdTempV(v, 1, day)}°</text>`;
    }).join("");
    const xTicks = [0, 4, 8, 12, 16, 20, 23].map(h => {
      const x = X(h).toFixed(1);
      return `<line x1="${x}" x2="${x}" y1="${H - B}" y2="${H - B + 3}" stroke="var(--muted)" opacity=".55"/>`
        + `<text x="${x}" y="${H - 6}" text-anchor="middle" font-size="9.5" fill="var(--muted)">${String(h).padStart(2, "0")}</text>`;
    }).join("");

    const fullPath = curvePts.map((p, i) => `${i ? "L" : "M"}${X(p.h).toFixed(1)},${Y(p.v).toFixed(1)}`).join(" ");
    const futPts = lastObsPt ? curvePts.filter(p => p.h >= lastObsPt.h) : curvePts;
    const areaPath = futPts.length >= 2
      ? `M${X(futPts[0].h).toFixed(1)},${(H - B).toFixed(1)} `
        + futPts.map(p => `L${X(p.h).toFixed(1)},${Y(p.v).toFixed(1)}`).join(" ")
        + ` L${X(futPts[futPts.length - 1].h).toFixed(1)},${(H - B).toFixed(1)} Z`
      : "";

    const obsPts = curvePts.filter(p => p.obs != null);
    const obsPath = obsPts.length >= 2
      ? `<path d="${obsPts.map((p, i) => `${i ? "L" : "M"}${X(p.h).toFixed(1)},${Y(p.obs).toFixed(1)}`).join(" ")}" fill="none" stroke="#0d9488" stroke-width="1.6" stroke-dasharray="3 2" opacity=".9"/>`
      : "";
    const obsDots = obsPts.map(p => `<circle cx="${X(p.h).toFixed(1)}" cy="${Y(p.obs).toFixed(1)}" r="2" fill="#0d9488"/>`).join("");

    const curLine = lastObsPt
      ? `<line x1="${X(lastObsPt.h).toFixed(1)}" x2="${X(lastObsPt.h).toFixed(1)}" y1="${T}" y2="${H - B}" stroke="#0d9488" stroke-width="1" stroke-dasharray="2 2" opacity=".75"/>`
      : "";

    const pkX = peakPt ? X(peakPt.h) : X(14);
    const pkY = peakPt ? Y(peakPt.v) : T;
    const pkAnchor = pkX > W * 0.72 ? "end" : pkX < W * 0.25 ? "start" : "middle";
    const pkLabelX = pkAnchor === "end" ? pkX - 6 : pkAnchor === "start" ? pkX + 6 : pkX;
    const pkLine = peakPt
      ? `<line x1="${L}" x2="${W - R}" y1="${pkY.toFixed(1)}" y2="${pkY.toFixed(1)}" stroke="var(--accent,#0969da)" stroke-width="1" stroke-dasharray="4 3" opacity=".55"/>`
        + `<circle cx="${pkX.toFixed(1)}" cy="${pkY.toFixed(1)}" r="3.8" fill="var(--accent,#0969da)" stroke="var(--card)" stroke-width="1.5"/>`
        + `<text x="${pkLabelX.toFixed(1)}" y="${Math.max(11, pkY - 6).toFixed(1)}" text-anchor="${pkAnchor}" font-size="10" font-weight="700" fill="var(--accent,#0969da)">锚点峰 ${sdTemp(peakPt.v, 2, day)} (${String(peakPt.h).padStart(2, "0")}:00)</text>`
      : "";

    const stepW = (W - L - R) / 23;
    const hits = curvePts.map(p => {
      const tip = [
        `${String(p.h).padStart(2, "0")}:00 当地`,
        `交付曲线 ${sdTemp(p.v, 2, day)}${peakPt ? `（距峰 ${sdTempSg(p.v - peakPt.v, 2, day)}）` : ""}`,
        p.obs != null ? `实况 ${sdTemp(p.obs, 1, day)}（实况−曲线 ${sdTempSg(p.obs - p.v, 2, day)}）` : "尚未到该小时",
      ].join("\n");
      return `<rect x="${(X(p.h) - stepW / 2).toFixed(1)}" y="${T}" width="${stepW.toFixed(1)}" height="${H - T - B}" fill="transparent"><title>${sdEsc(tip)}</title></rect>`;
    }).join("");

    svgHtml = `<div class="sd-p0-sa-chart">
      <svg viewBox="0 0 ${W} ${H}" class="sd-p0-sa-svg" role="img" aria-label="P0 交付给 Stage-A 的 24 小时盘前温度曲线">
        ${grid}${xTicks}
        ${areaPath ? `<path d="${areaPath}" fill="var(--accent,#0969da)" opacity=".10"/>` : ""}
        <path d="${fullPath}" fill="none" stroke="var(--accent,#0969da)" stroke-width="2.1" stroke-linejoin="round" stroke-linecap="round"/>
        ${curLine}${obsPath}${obsDots}${pkLine}${hits}
      </svg>
      <div class="sd-p0-sa-leg">
        <span><i style="background:var(--accent,#0969da)"></i>P0 锚定 24h 曲线（进 Stage-A）</span>
        ${obsPts.length ? `<span><i style="background:#0d9488"></i>当日实况对照（已至 ${String(lastObsPt.h).padStart(2, "0")}:00）</span>` : ""}
        ${sysLabels.length ? `<span class="muted" style="margin-left:auto">日型：${sdEsc(sysLabels.join("·"))}</span>` : ""}
      </div>
    </div>`;
  } else {
    const missMsg = hs.temp_ref_unavailable_reason
      ? `纯原生 24h 日型暂不可用（${sdEsc(hs.temp_ref_unavailable_reason)}）`
      : `等待纯原生 24h 盘前温度曲线（${sdEsc(hs.temp_ref_mode || "未就绪")}）`;
    svgHtml = `<div class="sd-p0-sa-empty muted">${missMsg}</div>`;
  }

  const badgeTxt = isNative
    ? `纯原生 ${natSys.length || "—"} 家日型`
    : (curvePts.length ? "P0 曲线" : "待日型曲线");
  const remPart = (remMaxC != null && peakPt && lastObsPt && lastObsPt.h > peakPt.h)
    ? ` · 余段 ${sdTemp(remMaxC, 2, day)}`
    : (lowPt && peakPt ? ` · 谷 ${sdTempV(lowPt.v, 1, day)}°` : "");
  const tipAll = `P0 向下层 Stage-A（P_seb 物理核）交付三项无掩码盘前锚点：\n1) 全天温度中心 p0_mu_c = ${anchorC != null ? sdTemp(anchorC, 2, day) : "—"}\n2) 24h 原生锚定曲线 c_nat_24h（峰值钉死在 p0_mu_c，用于计算实况温差留存与余段盘前高点）\n3) 盘前先验宽度 σ = ${sdC != null ? sdTempDiff(sdC, 2, day) : "—"}（方差 ${varDisp}）与完整 P0 概率向量`;

  return `<div class="sd-cons sd-p0-stagea" title="${sdEsc(tipAll)}">
    <div class="sd-p0-sa-hd">
      <b>输出 → Stage-A（物理核基准）</b>
      <span class="sd-ngr-guard ${isNative ? "ok" : "warn"}">${sdEsc(badgeTxt)}</span>
    </div>
    <div class="sd-p0-sa-kpis">
      <div class="sd-p0-sa-kpi is-anchor" title="交付给 Stage-A 的全天盘前锚点中心 p0_mu_c（与 P0 分布均值同源）">
        <span>交付温度中心</span>
        <b>${anchorC != null ? sdTemp(anchorC, 2, day) : "—"}</b>
        <small>曲线峰值锚点</small>
      </div>
      <div class="sd-p0-sa-kpi" title="交付给 Stage-A 的盘前先验方差 σ² 与宽度 σ">
        <span>先验宽度 / 方差</span>
        <b>${sdC != null ? sdTempDiff(sdC, 2, day) : "—"}</b>
        <small>方差 ${varDisp}</small>
      </div>
      <div class="sd-p0-sa-kpi" title="盘前 24h 曲线预计最高温时刻；若当前已过峰则标出余段盘前基准高点">
        <span>预计达峰</span>
        <b>${peakHStr}</b>
        <small>${peakPt ? `峰 ${sdTempV(peakPt.v, 1, day)}°${remPart}` : "待曲线"}</small>
      </div>
    </div>
    ${svgHtml}
  </div>`;
}
const SD_NGR_REASON = {NO_FIT: "等待首次拟合", NO_SEATED_FAMILY: "没有入座的集合家族", TOO_FEW_DETERMINISTIC: "确定性预报不足 3 家",
                       NO_HOURS_TO_SETTLEMENT: "距结算未知", GATE_NOT_PASSED: "每日前推未过 240 门", MODE_SHADOW: "影子模式", ERROR: "出错"};
function sdNgrBlock(g, distMeanC, opts){
  if(!g) return `<div class="sd-cons-sh">分布回归 · 本次编译早于上线，等下一次编译</div>`;
  const det = g.deterministic || {};
  const names = (g.det_active_products && g.det_active_products.length) ? g.det_active_products : Object.keys(det);
  const T = (typeof D !== "undefined" && D.p0_ngr && D.p0_ngr.theta) || {};
  const ngrRoot = (typeof D !== "undefined" && D.p0_ngr) || {};
  const stId = (typeof SD !== "undefined" && SD.station) || "";
  const dedCfg = (g.station_dedicated && g.station_dedicated.bw != null)
    ? g.station_dedicated
    : (g.centre_terms && g.centre_terms.dedicated_rad_c != null && stId && ngrRoot.station_dedicated ? ngrRoot.station_dedicated[stId] : null);
  const deltaR = g.station_rad_prior != null
    ? Number(g.station_rad_prior)
    : (stId && ngrRoot.station_rad_prior && ngrRoot.station_rad_prior[stId] != null ? Number(ngrRoot.station_rad_prior[stId]) : null);
  const priorSlope = (T.alpha_rad != null && deltaR != null && isFinite(T.alpha_rad) && isFinite(deltaR))
    ? Number(T.alpha_rad) * deltaR : null;
  const radSlopeText = dedCfg
    ? ` · 盆地专属 c0 ${sdTempDiffV(dedCfg.c0, 3)} / bw ${sdTempDiffV(dedCfg.bw, 3)} / bc ${sdTempDiffV(dedCfg.bc, 3)} ${sdTempU()}/σ`
    : (T.r_warm != null || T.r_cold != null)
      ? ` · 辐射斜率 r_warm ${sdTempDiffV(T.r_warm, 3)} / r_cold ${sdTempDiffV(T.r_cold, 3)}${priorSlope != null ? ` ＋ 先验 ${sdTempDiffV(priorSlope, 3)}` : ""} ${sdTempU()}/σ`
      : "";
  const isV16Card = Boolean(g.full_day_ensemble_guard || g.half_bucket_llshift_soft_cap_c != null || /^p0_ngr_v(1[6-9]|[2-9]\d)$/.test(String(g.rule || "")));
  const softCapCard = g.half_bucket_llshift_soft_cap_c != null ? Number(g.half_bucket_llshift_soft_cap_c) : null;
  const pmFiltered = Array.isArray(g.post_midnight_filtered_systems) ? g.post_midnight_filtered_systems.filter(Boolean) : [];
  const fdReplaced = (g.full_day_replaced_systems && typeof g.full_day_replaced_systems === "object") ? g.full_day_replaced_systems : {};
  const fdRepKeys = Object.keys(fdReplaced);
  const copActive = g.copula_calibrated;
  const v16SummaryTip = isV16Card
    ? [
        "仅用午夜前起报（覆盖全天）",
        softCapCard != null ? `单次纠偏 ≤${softCapCard.toFixed(2)}°C` : "",
        copActive === true ? "概率校准开" : (copActive === false ? "专属站独立校准" : ""),
        "全天升温曲线对齐",
        g.wn3_family_seated ? "WeatherNext 已参与" : "",
      ].filter(Boolean).join(" · ")
    : "";
  const v16GuardHtml = (() => {
    const pills = [];
    if(fdRepKeys.length){
      const fullTip = fdRepKeys.map(k => {
        const info = fdReplaced[k] || {};
        return `${k}: ${info.from_init_utc || info.old_init_utc || "?"} → ${info.to_init_utc || info.full_day_init_utc || "?"}`;
      }).join("\n");
      pills.push(`<span class="sd-ngr-guard warn" title="${sdEsc(`全天轮次替换：\n${fullTip}`)}">回退全天 ${fdRepKeys.length} 家</span>`);
    }
    if(pmFiltered.length){
      pills.push(`<span class="sd-ngr-guard warn" title="${sdEsc(`午夜截断剔除：${pmFiltered.join("、")}`)}">剔除 ${pmFiltered.length} 家</span>`);
    }
    return pills.join("");
  })();
  const wb17 = (g.v17_whitebox && typeof g.v17_whitebox === "object") ? g.v17_whitebox : null;
  const v17HeroPill = (() => {
    if(!wb17) return "";
    if(!wb17.applied){
      return `<span class="sd-wx-pill is-warn" title="${sdEsc(`天气相似核未激活（${wb17.reason || "missing_ledger"}），已无损回退至 v16 日历滚动窗口`)}">天气核未激活 · 回退日历窗</span>`;
    }
    const dMu = Number(wb17.mu_p0_wx_pull_c || 0);
    const dF = Number(wb17.det_wx_pull_c || 0);
    const dE = Number(wb17.ens_wx_pull_c || 0);
    const t4 = Array.isArray(wb17.target4_vec) ? wb17.target4_vec : [];
    const dtrC = t4.length >= 2 && isFinite(Number(t4[1])) ? Number(t4[1]) : null;
    const wxTag = dtrC == null ? "" : (dtrC <= 2.2 ? "阴雨/锁云小温差" : (dtrC >= 8.5 ? "晴干大温差" : "常态温差"));
    const b3a = wb17.b3a || {};
    const b3aNote = b3a.applied ? ` + ${b3a.band}段B3a` : "";
    const noMetarNote = wb17.metar_hit === false ? ` · 仅4D预报核` : "";
    const tone = dMu > 0.03 ? "is-warm" : (dMu < -0.03 ? "is-cool" : "is-flat");
    const actVerb = dMu > 0.03 ? "托举" : (dMu < -0.03 ? "压温" : "微调");
    const pillTip = [
      `天气相似核（${wb17.variant || "v17.5"}）：按今日天气状态检索历史同款天气纠偏`,
      `对确定性中心 F 净拉动：${sdTempSg(dF, 2)}（v17.4 粗网格 ${sdTempSg(wb17.det_v17_4_pull_c || 0, 2)} ＋ B3a ${sdTempSg(wb17.det_b3a_pull_c || 0, 2)}）`,
      `对全球集合中心 μ_E 净拉动：${sdTempSg(dE, 2)}（v17.4 去S3b重叠后 ${sdTempSg(wb17.ens_v17_4_pull_c || 0, 2)} ＋ B3a ${sdTempSg(wb17.ens_b3a_pull_c || 0, 2)}）`,
      `对 P0 回归中心 μ 总净贡献：${sdTempSg(dMu, 2)}`,
      dtrC != null ? `今日预测昼夜温差 DTR：${sdTempDiff(dtrC, 1)}（${wxTag}）` : "",
      `2yr ECMWF 气团双重差分锚：${sdTempSg(wb17.anc_did_c || 0, 2)}${wb17.metar_hit ? "" : "（缺实时METAR，置 0）"}`,
      "点击下方「天气相似核寻源账本」查看历史同款天气日 vs 近期日历日打擂明细",
    ].filter(Boolean).join("\n");
    return `<span class="sd-wx-pill ${tone}" title="${sdEsc(pillTip)}">天气核${b3aNote}${actVerb} <b>${sdTempSg(dMu, 2)}</b> <span class="sd-wx-pill-sub">(F ${sdTempSg(dF, 2)} / μ<sub>E</sub> ${sdTempSg(dE, 2)}${wxTag ? ` · ${wxTag}` : ""}${noMetarNote})</span></span>`;
  })();
  const tip = `宪章 281${g.rule ? `（${g.rule}）` : ""}：${v16SummaryTip ? `${v16SummaryTip}。\n` : ""}`
    + `最终中心 ${sdTemp(g.mu_c, 2)} · 波动宽度 ${sdTempDiff(g.sd_c, 2)}${g.df != null ? ` · df ${sdN(g.df, 1)}` : ""} · 日照 ${sdSg(g.radiation_standardised, 2)}σ${radSlopeText}\n`
    + Object.entries(g.family_moments || {}).map(([f, v]) => `${f} ${sdTempV(v[0], 2)}±${sdTempDiff(v[1], 2)}`).join("\n")
    + (names.length ? "\n" + names.map(k => `${k} ${sdTemp(det[k], 1)}`).join(" · ") : "");
  const wf = sdNgrFoot();
  if(g.state !== "SERVED") {
    return `<div class="sd-cons-sh" title="${sdEsc(tip)}">盘前概率暂未生成 · ${sdEsc(SD_NGR_REASON[g.reason] || g.reason || "—")}${wf ? " · " + wf : ""}</div>`;
  }
  const ct = g.centre_terms;
  const isDed = !!(g.station_dedicated || (ct && ct.dedicated_rad_c != null));
  const radTip = dedCfg
    ? `专属站日照修正＝c0 ${sdTempDiffV(dedCfg.c0, 3)} ＋ ${g.radiation_standardised != null && g.radiation_standardised < 0 ? `bc ${sdTempDiffV(dedCfg.bc, 3)}` : `bw ${sdTempDiffV(dedCfg.bw, 3)}`} × 日照 ${sdSg(g.radiation_standardised, 2)}σ`
    : `普通站日照修正＝(全队 r_warm ${sdTempDiffV(T.r_warm, 3)} / r_cold ${sdTempDiffV(T.r_cold, 3)}${priorSlope != null ? ` ＋ 站点先验 ${sdTempDiffV(priorSlope, 3)}` : ""}) × 日照 ${sdSg(g.radiation_standardised, 2)}σ`;
  const detSummary = isDed ? `单一预报基值 ${sdTemp(g.f_c, 1)}` : `F ${sdTemp(g.f_c, 1)}`;
  let bodyHtml;
  if(ct){
    const cldV = Number(ct.cloud_lat_c || 0);
    const pkV = Number(ct.peak_off_noon_c || 0);
    const lrV = Number(ct.lapse_rad_c || 0);
    const orthoV = Number(ct.v17_6_ortho_mu_c || 0);
    const physSum = isDed ? (lrV + orthoV) : (cldV + pkV + lrV + orthoV);
    const radOnly = Number(ct.radiation_c || 0) - cldV - pkV;
    const step = (lbl, val, tipTxt, cls) => `<div class="sd-ngr-step${cls ? " " + cls : ""}"${tipTxt ? ` title="${sdEsc(tipTxt)}"` : ""}><span>${lbl}</span><b>${val}</b></div>`;
    const op = (sym, eqCls) => `<span class="sd-ngr-op${eqCls ? " is-eq" : ""}" aria-hidden="true">${sym}</span>`;
    const physTip = isDed
      ? `地形递减率×日照 ${sdTempDiffV(lrV, 3)}${Math.abs(orthoV) >= 1e-4 ? ` · v17.6正交(暖冲+高分) ${sdTempDiffV(orthoV, 3)}` : ""}`
      : `云量×纬度 ${sdTempDiffV(cldV, 3)} · 时段偏移 ${sdTempDiffV(pkV, 3)} · 地形递减率×日照 ${sdTempDiffV(lrV, 3)}${Math.abs(orthoV) >= 1e-4 ? ` · v17.6正交(暖冲+高分) ${sdTempDiffV(orthoV, 3)}` : ""}`;
    const fwNum = ct.f_weight != null && isFinite(Number(ct.f_weight)) ? Number(ct.f_weight) : null;
    const fPct = fwNum != null ? Math.round(100 * fwNum) : null;
    const ePct = fPct != null ? (100 - fPct) : null;
    const p0VarU = sdIsF() ? "°F²" : "°C²", p0VarScale = sdIsF() ? 3.24 : 1;
    const p0VarVal = g.sd_c != null && isFinite(Number(g.sd_c)) ? (Number(g.sd_c) * Number(g.sd_c) * p0VarScale).toFixed(2) : null;
    const varTip = [
      p0VarVal != null ? `P0 回归方差 ${p0VarVal}${p0VarU}（标准差 σ ${sdTempDiff(g.sd_c, 2)}${g.df != null ? `，df ${sdN(g.df, 1)}` : ""}）` : "",
      g.sd_det_c != null ? `确定性各家分歧 σ ${sdTempDiff(g.sd_det_c, 2)}` : "",
      g.radiation_standardised != null ? `日照 ${sdSg(g.radiation_standardised, 2)}σ` : "",
      g.icon_eps_cycle ? `ICON ${g.icon_eps_cycle}` : "",
    ].filter(Boolean).join(" · ");
    const hasTwoStep = g.f_c != null && isFinite(Number(g.f_c)) && ct.ensemble_c != null && isFinite(Number(ct.ensemble_c)) && fwNum != null;
    const blendC = hasTwoStep ? (Number(ct.ensemble_c) + Number(ct.f_pull_c || 0)) : null;
    const eqHtml = hasTwoStep
      ? `<div class="sd-ngr-wf sd-ngr-eq-row">`
          + step(`确定性 ×${fPct}%`, sdTemp(Number(g.f_c), 2), `${detSummary}（${names.length} 家按误差反比加权），入 P0 权重 ${sdN(100 * fwNum, 1)}%（相对集合拉动 ${sdTempSg(ct.f_pull_c, 2)}）`, "is-det")
          + op("＋")
          + step(`全球集合 ×${ePct}%`, sdTemp(Number(ct.ensemble_c), 2), `全球原生集合加权中心 μ_E，入 P0 权重 ${sdN(100 * (1 - fwNum), 1)}%`, "is-ens")
          + op("＝", true)
          + step("融合基值", sdTemp(blendC, 2), `${sdTemp(Number(g.f_c), 2)} × ${sdN(100 * fwNum, 1)}% ＋ ${sdTemp(Number(ct.ensemble_c), 2)} × ${sdN(100 * (1 - fwNum), 1)}% ＝ ${sdTemp(blendC, 2)}`, "is-mid")
        + `</div>`
        + `<div class="sd-ngr-wf sd-ngr-eq-row">`
          + step("融合基值", sdTemp(blendC, 2), "上一步确定性与全球集合按权重融合得到的盘前温度基值", "is-mid")
          + op("＋")
          + step("日照修正", sdTempSg(isDed ? ct.radiation_c : radOnly, 2), radTip)
          + (Math.abs(physSum) >= 0.005 ? op("＋") + step("其他修正", sdTempSg(physSum, 2), physTip) : "")
          + op("＋")
          + step("常数偏置", sdTempSg(ct.constant_c, 2), "全局/F站常数校准偏移")
          + op("＝", true)
          + step("回归中心", sdTemp(g.mu_c, 2), "连续回归中心 μ（上式严格相加等于此值；经偏斜与分桶离散化后得到上方分布均值）", "is-sum")
        + `</div>`
      : `<div class="sd-ngr-wf">`
          + step("集合底盘", sdTemp(ct.ensemble_c, 2), `起点：全球集合加权中心 μ_E（入 P0 占 ${ePct ?? "—"}%）`)
          + step("确定性拉动", sdTempSg(ct.f_pull_c, 2), `${detSummary}（${names.length} 家按误差反比加权）相对集合底盘之差 × ${fPct ?? "—"}%`)
          + step("日照修正", sdTempSg(isDed ? ct.radiation_c : radOnly, 2), radTip)
          + (Math.abs(physSum) >= 0.005 ? step("其他修正", sdTempSg(physSum, 2), physTip) : "")
          + step("常数偏置", sdTempSg(ct.constant_c, 2), "全局/F站常数校准偏移")
          + step("回归中心", sdTemp(g.mu_c, 2), "连续回归中心 μ（严格相加等于此值）", "is-sum")
        + `</div>`;
    const hasDistBridge = distMeanC != null && isFinite(Number(distMeanC)) && g.mu_c != null && isFinite(Number(g.mu_c));
    const discDelta = hasDistBridge ? (Number(distMeanC) - Number(g.mu_c)) : null;
    const distBridgeTip = hasDistBridge
      ? `将连续回归中心 μ（${sdTemp(Number(g.mu_c), 3)}）切入当日各结算温度桶，并按宪章 224 为冷门空桶保留 0.1%（1e-3）防零地板后的期望偏移 ${sdTempSg(discDelta, 3)} → 最终分桶分布均值 ${sdTemp(Number(distMeanC), 3)}（与右侧交付 Stage-A 的锚点中心严格一致）`
      : "";
    const distBridgeHtml = hasDistBridge
      ? `<div class="sd-ngr-wf sd-ngr-eq-row sd-ngr-disc-row" title="${sdEsc(distBridgeTip)}">`
          + step("回归中心", sdTemp(Number(g.mu_c), 2), "切桶前的连续回归中心 μ", "is-mid")
          + op("＋")
          + step("切桶与0.1%地板", sdTempSg(discDelta, 2), distBridgeTip)
          + op("＝", true)
          + step("分布均值 → 交付", sdTemp(Number(distMeanC), 2), "最终分桶期望 E[T_max | P0]，严格等于右侧交付给 Stage-A 的温度中心", "is-sum")
        + `</div>`
      : "";
    bodyHtml = `<div class="sd-ngr-sec sd-ngr-sec-head"><div><b>均值</b>${fPct != null ? ` · <span class="muted">如何算出回归中心 <b>${sdTemp(g.mu_c, 2)}</b>${hasDistBridge ? ` → 交付均值 <b>${sdTemp(Number(distMeanC), 2)}</b>` : ""}</span>` : ""}</div>${v17HeroPill}</div>`
      + eqHtml
      + distBridgeHtml
      + `<div class="sd-ngr-sec sd-ngr-var" title="${sdEsc(varTip)}"><b>方差</b> ${p0VarVal != null ? `<b>${p0VarVal}${p0VarU}</b> · ` : ""}宽度 <b>${sdTempDiff(g.sd_c, 2)}</b>${v16GuardHtml}</div>`;
  } else {
    bodyHtml = `<div class="sd-cons-p"><b>均值</b> ${sdTemp(g.mu_c, 2)}（${detSummary}） · <b>方差</b> 宽度 ${sdTempDiff(g.sd_c, 2)}${v16GuardHtml} ${v17HeroPill}</div>`;
  }
  const bNum = s => { const m = String(s || "").match(/-?\d+(?:\.\d+)?/); return m ? Number(m[0]) : Infinity; };
  const bList = ((g.move && g.move.buckets) || g.buckets || [])
    .filter(b => b.post != null && b.post >= 0.005)
    .slice()
    .sort((a, b) => bNum(a.bucket) - bNum(b.bucket));
  const bMax = bList.reduce((m, b) => Math.max(m, b.post || 0), 0);
  const bChips = bList.map(b =>
    `<span class="sd-ngr-bchip${b.post >= bMax - 1e-9 ? " is-top" : ""}">${sdEsc(b.bucket)} <b>${sdPc(b.post, 1)}</b></span>`
  ).join("");
  const bTable = bChips ? `<div class="sd-ngr-sec" style="margin-top:5px"><b>分布</b></div><div class="sd-ngr-buckets" title="最终盘前概率分布">${bChips}</div>` : "";
  const wxDrawer = (opts && opts.omitWxDrawer) ? "" : sdV17AnalogDrawer(g);
  return `<div class="sd-cons" title="${sdEsc(tip)}">${bodyHtml}${bTable}${wxDrawer}</div>`;
}
function sdSwitchWxDuel(btn, key){
  const root = btn && btn.closest ? btn.closest(".sd-wx-drawer") : null;
  if(!root) return;
  root.querySelectorAll(".sd-wx-tab").forEach(el => el.classList.toggle("on", el.getAttribute("data-m") === key));
  root.querySelectorAll(".sd-wx-pane").forEach(el => { el.style.display = el.getAttribute("data-m") === key ? "" : "none"; });
}
function sdV17AnalogDrawer(g){
  const wb = g && g.v17_whitebox;
  if(!wb || typeof wb !== "object") return "";
  if(!wb.applied){
    return `<div class="sd-wx-fallback"><b>天气相似核（${sdEsc(wb.variant || "v17.5")}）未激活</b>：${sdEsc(wb.reason || "缺少账本")} → 本帧 100% 无损使用 v16 日历滚动窗口。</div>`;
  }
  const mLbl = m => {
    const detMap = typeof SD_DET_LABEL !== "undefined" ? SD_DET_LABEL : {};
    const famMap = typeof NGR_FAM_LABEL !== "undefined" ? NGR_FAM_LABEL : {};
    if(m === "GFS_SFLUX") return "GFS 通量格 (13km)";
    return detMap[m] || famMap[m] || m;
  };
  const t4 = Array.isArray(wb.target4_vec) ? wb.target4_vec : [];
  const sc4 = Array.isArray(wb.scale_target4) ? wb.scale_target4 : [2.5, 1.5, 2.0, 0.4];
  const fl4 = Array.isArray(wb.phys_floors_target4) ? wb.phys_floors_target4 : [2.5, 1.5, 2.0, 0.4];
  const dtrVal = t4[1] != null && isFinite(Number(t4[1])) ? Number(t4[1]) : null;
  const dtrRegime = dtrVal == null ? "—" : (dtrVal <= 2.2 ? "阴雨/锁云态" : (dtrVal >= 8.5 ? "晴干大温差态" : "过渡常态"));
  const advVal = t4[2] != null && isFinite(Number(t4[2])) ? Number(t4[2]) : null;
  const dtrSrcTxt = wb.dtr_source === "regional_point_runs_ro" ? "区域侧车小时曲线实取" : (wb.dtr_source === "caller" ? "实时传入" : "站点历史中位兜底");

  const t1 = wb.tier1_detail || null;
  let t1Html = "";
  if(t1){
    const wspd = (t1.u_wind_mps != null && t1.v_wind_mps != null) ? Math.hypot(Number(t1.u_wind_mps), Number(t1.v_wind_mps)) : null;
    const wdir = (wspd != null && wspd > 0.15) ? Math.round((Math.atan2(-Number(t1.u_wind_mps), -Number(t1.v_wind_mps)) * 180 / Math.PI + 360) % 360) : null;
    const windStr = wspd == null ? "—" : (wspd <= 0.15 ? "静风" : `${wdir}° ${wspd.toFixed(1)}m/s`);
    const obsTime = t1.valid_at_utc ? `${String(t1.valid_at_utc).slice(5, 16).replace("T", " ")}Z` : "最新实况";
    t1Html = `<div class="sd-wx-t1">`
      + `<div class="sd-wx-t1-h"><b>① 2年跨季气团双重差分锚（ECMWF Tier-1 6D DiD）</b><span class="muted">实况报 ${sdEsc(obsTime)}（≤决策−60s）· 历史池 ${t1.n_pool_days ?? "—"} 天 / 有效 ${sdN(t1.neff_did, 1)} 场</span></div>`
      + `<div class="sd-wx-t1-row">`
        + `<span class="sd-wx-kv">露点 <b>${sdTemp(t1.td_c, 1)}</b>（干湿差 DD <b>${sdTempDiff(t1.dd_safe_c, 1)}</b>）</span>`
        + `<span class="sd-wx-kv">气压 <b>${t1.slp_hpa != null ? `${Number(t1.slp_hpa).toFixed(0)} hPa` : "—"}</b></span>`
        + `<span class="sd-wx-kv">风矢量 <b>${sdEsc(windStr)}</b></span>`
        + `<span class="sd-wx-eq">同气团2yr偏差 <b>${sdTempSg(t1.b_2yr_cur_c, 2)}</b> − 近40d平均气团偏差 <b>${sdTempSg(t1.b_2yr_bg40_c, 2)}</b> ＝ 裸差 <b>${sdTempSg(t1.est_did_raw_c, 2)}</b> → 收缩后气团锚 <b class="${Number(wb.anc_did_c) > 0.01 ? "up" : Number(wb.anc_did_c) < -0.01 ? "down" : ""}">${sdTempSg(wb.anc_did_c, 2)}</b></span>`
      + `</div>`
    + `</div>`;
  } else if(wb.metar_hit){
    t1Html = `<div class="sd-wx-t1"><b>① 2年跨季气团双重差分锚（ECMWF Tier-1 6D DiD）</b>：实况 METAR 已命中（≤决策−60s）→ 收缩后气团锚 <b class="${Number(wb.anc_did_c) > 0.01 ? "up" : Number(wb.anc_did_c) < -0.01 ? "down" : ""}">${sdTempSg(wb.anc_did_c, 2)}</b> <span class="muted">（新编译轮次自动展示露点/气压/风矢量与 2yr−40d 差分细项）</span></div>`;
  } else {
    t1Html = `<div class="sd-wx-t1 is-amber"><b>① 2年跨季气团锚（Tier-1 6D）</b>：当帧未取到 ≤决策−60s 完整 4 要素 METAR，气团锚安全置 <b>0.00${sdTempU()}</b>（仅运行下方 120d 4D 纯预报天气核）。</div>`;
  }

  const duels = wb.model_duels || {};
  const order = (Array.isArray(wb.duel_order) && wb.duel_order.length ? wb.duel_order : Object.keys(duels)).filter(k => duels[k]);
  let duelHtml = "";
  if(order.length){
    const tabs = order.map((mk, idx) => {
      const fn = (duels[mk] || {}).funnel || {};
      const sh = Number(fn.shift_c || 0);
      const cls = sh > 0.01 ? "up" : (sh < -0.01 ? "down" : "muted");
      return `<button type="button" class="sd-wx-tab${idx === 0 ? " on" : ""}" data-m="${sdEsc(mk)}" onclick="sdSwitchWxDuel(this,'${sdEsc(mk)}')">${sdEsc(mLbl(mk))} <b class="${cls}">${sdTempSg(sh, 2)}</b></button>`;
    }).join("");

    const renderRows = (arr, isAnalog) => {
      if(!Array.isArray(arr) || !arr.length) return `<tr><td colspan="4" class="muted">暂无满门槛历史闭日样本</td></tr>`;
      return arr.map(r => {
        const x = Array.isArray(r.x4) ? r.x4 : [];
        const w = Number(r.w_analog || 0);
        const wPct = Math.max(2, Math.min(100, Math.round(w * 100)));
        const res = Number(r.resid_vs_bcal_c || 0);
        const resCls = res > 0.05 ? "up" : (res < -0.05 ? "down" : "flat");
        return `<tr>`
          + `<td class="mono">${sdEsc(String(r.date || "").slice(5))}</td>`
          + `<td class="mono">${x[0] != null ? sdTemp(x[0], 1) : "—"} <span class="muted">/ 差${x[1] != null ? sdTempDiff(x[1], 1) : "—"}</span></td>`
          + `<td class="mono ${resCls}" title="${sdEsc(`当日原始误差(真值−预报) ${sdTempSg(r.err_c, 2)}，相对日历底盘残差 ${sdTempSg(res, 2)}`)}"><b>${sdTempSg(res, 2)}</b></td>`
          + `<td><div class="sd-wx-wcell"><div class="sd-wx-wbar${isAnalog ? " is-hi" : ""}"><i style="width:${wPct}%"></i></div><span class="mono">${w.toFixed(2)}</span></div></td>`
        + `</tr>`;
      }).join("");
    };

    const panes = order.map((mk, idx) => {
      const d = duels[mk] || {};
      const fn = d.funnel || {};
      const sh = Number(fn.shift_c || 0);
      const shCls = sh > 0.01 ? "up" : (sh < -0.01 ? "down" : "");
      return `<div class="sd-wx-pane" data-m="${sdEsc(mk)}" style="${idx === 0 ? "" : "display:none"}">`
        + `<div class="sd-wx-funnel">`
          + `<span>日历底盘 b<sub>cal</sub> <b>${sdTempSg(fn.b_cal_c || 0, 2)}</b></span>`
          + `<span class="muted">｜</span>`
          + `<span>2yr气团迁移 <b>${sdTempSg(fn.dxfer_c || 0, 2)}</b></span>`
          + `<span>＋ 裸天气残差 <b>${sdTempSg(fn.raw_est_c || 0, 2)}</b> × 过程/信噪收缩 <b>${Math.round(100 * Number(fn.shrink_mult || 0))}%</b> <span class="muted">(${fn.n_days ?? 0}天折算 ${sdN(fn.neff, 1)} 场独立天气)</span></span>`
          + `<span>＝ 本模型天气核平移 <b class="${shCls}">${sdTempSg(sh, 2)}</b></span>`
        + `</div>`
        + `<div class="sd-wx-duel-grid">`
          + `<div class="sd-wx-duel-col">`
            + `<div class="sd-wx-col-h"><span>最近 5 个已闭日历日（传统日历窗视角）</span><span class="muted">不相似日自动降权</span></div>`
            + `<table class="sd-wx-tbl"><thead><tr><th>日期</th><th>高温 / 昼夜差</th><th>相对底盘偏差</th><th>天气相似度</th></tr></thead><tbody>${renderRows(d.recent_calendar_5d, false)}</tbody></table>`
          + `</div>`
          + `<div class="sd-wx-duel-col is-analog">`
            + `<div class="sd-wx-col-h"><span>历史 Top-5 同款天气日（天气相似核跨月检索）</span><span class="muted">主导纠偏方向</span></div>`
            + `<table class="sd-wx-tbl"><thead><tr><th>日期</th><th>高温 / 昼夜差</th><th>相对底盘偏差</th><th>天气相似度</th></tr></thead><tbody>${renderRows(d.top_analog_5d, true)}</tbody></table>`
          + `</div>`
        + `</div>`
      + `</div>`;
    }).join("");

    duelHtml = `<div class="sd-wx-duel-wrap">`
      + `<div class="sd-wx-duel-bar"><b>② 历史同款天气 vs 近期日历日打擂台（120d TARGET_4D 池）</b><div class="sd-wx-tabs">${tabs}</div></div>`
      + panes
    + `</div>`;
  }

  const b3a = wb.b3a || {};
  const b3aTxt = b3a.applied
    ? `<b>已激活（${sdEsc(b3a.band)} 段，距结算 ≥12h）</b>：确定性 ${b3a.n_det_shifted || 0} 家 + 集合 ${b3a.n_ens_shifted || 0} 家按 45d 半衰严格闭日真值残差（eod_utc ≤ 决策时刻）完成 EB-SNR 补偿（均值 <b>${sdTempSg(b3a.mean_b3a_shift_c || 0, 2)}</b> → ΔF <b>${sdTempSg(wb.det_b3a_pull_c || 0, 2)}</b> / Δμ<sub>E</sub> <b>${sdTempSg(wb.ens_b3a_pull_c || 0, 2)}</b>）。`
    : `<b>本段按规豁免（${sdEsc(b3a.band || "lt12")} 段）</b>：&lt;12h 短临盘完全交由 6.5d 短窗与日内实况接管，B3a 严格置 0 不重叠干预。`;

  const dMu = Number(wb.mu_p0_wx_pull_c || 0);
  const sumTone = dMu > 0.03 ? "up" : (dMu < -0.03 ? "down" : "");
  return `<details class="sd-wx-drawer">`
    + `<summary class="sd-wx-sum">`
      + `<span class="sd-wx-sum-title">天气相似核寻源账本（${sdEsc(wb.variant || "v17.5")}）</span>`
      + `<span class="sd-wx-sum-meta">今日4D指纹: 高温 <b>${t4[0] != null ? sdTemp(t4[0], 1) : "—"}</b> · 昼夜差 <b>${dtrVal != null ? sdTempDiff(dtrVal, 1) : "—"}</b> (${dtrRegime}) · 分歧 <b>${t4[3] != null ? sdTempDiff(t4[3], 2) : "—"}</b> ｜ 2yr气团锚 <b>${sdTempSg(wb.anc_did_c || 0, 2)}</b> ｜ 净拉动 F <b>${sdTempSg(wb.det_wx_pull_c || 0, 2)}</b> · μ<sub>E</sub> <b>${sdTempSg(wb.ens_wx_pull_c || 0, 2)}</b> → P0 <b class="${sumTone}">${sdTempSg(dMu, 2)}</b></span>`
    + `</summary>`
    + `<div class="sd-wx-body">`
      + `<div class="sd-wx-fprint">`
        + `<div class="sd-wx-fp-c"><span>预测最高温 fc_tmax</span><b>${t4[0] != null ? sdTemp(t4[0], 2) : "—"}</b><i>自适应尺子 ±${sdTempDiff(sc4[0], 2)} (地板 ${sdTempDiff(fl4[0], 1)})</i></div>`
        + `<div class="sd-wx-fp-c"><span>预测昼夜温差 DTR<sub>fc</sub></span><b>${dtrVal != null ? sdTempDiff(dtrVal, 2) : "—"} · ${dtrRegime}</b><i>尺子 ±${sdTempDiff(sc4[1], 2)} · ${sdEsc(dtrSrcTxt)}</i></div>`
        + `<div class="sd-wx-fp-c"><span>隔日预测变温 dT<sub>adv</sub></span><b>${advVal != null ? sdTempSg(advVal, 2) : "—"}</b><i>尺子 ±${sdTempDiff(sc4[2], 2)}${advVal === 0 ? ` · 账本截至 ${sdEsc(wb.ledger_ref_day || "已闭日")} 缺前日置0` : ""}</i></div>`
        + `<div class="sd-wx-fp-c"><span>多模式分歧 σ<sub>ens</sub></span><b>${t4[3] != null ? sdTempDiff(t4[3], 2) : "—"}</b><i>尺子 ±${sdTempDiff(sc4[3], 2)} · 粗网格受调 ${wb.n_models_shifted || 0}/15 家</i></div>`
      + `</div>`
      + t1Html
      + duelHtml
      + `<div class="sd-wx-foot">`
        + `<div><b>③ 远近端真值锚定补偿（v17.5 B3a）</b>：${b3aTxt}</div>`
        + `<div class="muted" style="margin-top:3px"><b>≤5km 高分微物理保护铁律</b>：<code>WN3_0P05</code>、<code>GOOGLE_WN3</code> 及 ≤36h 区域高分（<code>HRRR / NBM / ICON_EU / MSM</code>）100% 豁免 v17.4 粗网格天气核平移，绝不拿粗网格历史残差涂抹高分局地微物理。</div>`
      + `</div>`
    + `</div>`
  + `</details>`;
}
// User 2026-10-25 「…应该体现…挪动效果」: P1 shows its own update -- the root it
// multiplied against what it serves (station_day_board._stage_move).  P0-M
// is retired (charter 283); a P1 of the history before it rooted on P0-M.
function sdStageMove(e, stage, day){
  const S = e.stage_move;
  if(!S) return "";
  const root = S.root_stage || "P0";
  const isSeb = stage === "P1" && sdIsSebP1(e);
  const isMos = stage === "P1" && sdIsProdP1(e);
  const nx = (e.excluded || []).length;
  if(isSeb){
    const seb = e.seb || {};
    const isV11 = /^p0_seb_bayes_v(1[1-9]|[2-9]\d)/.test(String(e.version || "")) || seb.is_v11 === true || seb.mixture_pi_break != null;
    const isThreeState = /^p0_seb_bayes_v(2[1-9]|[3-9]\d)/.test(String(e.version || "")) || seb.mixture_pi_adv != null;
    const isV23Plus = /^p0_seb_bayes_v(2[3-9]|[3-9]\d)/.test(String(e.version || ""));
    const isV32Serial = /^p0_seb_bayes_v(3[2-9]|[4-9]\d)/.test(String(e.version || ""));
    const v32Wb = (typeof D !== "undefined" && D && D.seb_bayes_whitebox) || {};
    const v32D3On = isV32Serial && (v32Wb.enable_d3 === true || (v32Wb.v32_architecture && v32Wb.v32_architecture.enable_d3 === true));
    const hh2 = e.evidence_hour == null ? "—" : `${String(e.evidence_hour).padStart(2, "0")}:00`;
    const lockP = seb.p_peak_locked;
    const lockHi = lockP != null && lockP >= 0.35;
    const muLock = seb.mixture_mu_lock_c != null && isFinite(seb.mixture_mu_lock_c)
      ? Number(seb.mixture_mu_lock_c)
      : (seb.mu_fut_c != null && isFinite(seb.mu_fut_c) ? Number(seb.mu_fut_c) : null);
    const dmuBreak = seb.mixture_dmu_break_c != null && isFinite(seb.mixture_dmu_break_c) ? Number(seb.mixture_dmu_break_c) : null;
    const muBreak = seb.mixture_mu_break_c != null && isFinite(seb.mixture_mu_break_c)
      ? Number(seb.mixture_mu_break_c)
      : (muLock != null && dmuBreak != null ? muLock + dmuBreak : null);
    const piBreak = seb.mixture_pi_break != null && isFinite(seb.mixture_pi_break) ? Number(seb.mixture_pi_break) : null;
    const dmuAdv = seb.mixture_dmu_adv_c != null && isFinite(seb.mixture_dmu_adv_c) ? Number(seb.mixture_dmu_adv_c) : null;
    const muAdv = seb.mixture_mu_adv_c != null && isFinite(seb.mixture_mu_adv_c)
      ? Number(seb.mixture_mu_adv_c)
      : (muLock != null && dmuAdv != null ? muLock + dmuAdv : null);
    const piAdv = seb.mixture_pi_adv != null && isFinite(seb.mixture_pi_adv) ? Number(seb.mixture_pi_adv) : null;
    const hasBkKpi = piBreak != null && piBreak > 0.01 && muBreak != null;
    const hasAdvKpi = piAdv != null && piAdv > 0.01 && muAdv != null;
    const forkLabel = hasBkKpi && hasAdvKpi ? "维持 → 破云 / 平流" : (hasBkKpi ? "综合中心 → 若破云" : (hasAdvKpi ? "综合中心 → 若平流" : "综合物理中心"));
    const forkVal = muLock == null ? "—" : (
      hasBkKpi && hasAdvKpi ? `${sdTempV(muLock, 1, day)} → ${sdTempV(muBreak, 1, day)} / ${sdTemp(muAdv, 1, day)}`
      : hasBkKpi ? `${sdTempV(muLock, 2, day)} → ${sdTemp(muBreak, 2, day)}`
      : hasAdvKpi ? `${sdTempV(muLock, 2, day)} → ${sdTemp(muAdv, 2, day)}`
      : sdTemp(muLock, 2, day)
    );
    const sigEff = seb.sigma_fut_eff_c != null && isFinite(seb.sigma_fut_eff_c)
      ? Number(seb.sigma_fut_eff_c)
      : (seb.sigma_fut_c != null && isFinite(seb.sigma_fut_c) ? Number(seb.sigma_fut_c) : null);
    const tImp = seb.raw_expected_tmax_c != null && isFinite(seb.raw_expected_tmax_c) ? Number(seb.raw_expected_tmax_c) : null;
    const pkH = seb.peak_hour_local != null && isFinite(seb.peak_hour_local) ? Number(seb.peak_hour_local) : null;
    const h2p = seb.hours_to_peak != null && isFinite(seb.hours_to_peak) ? Number(seb.hours_to_peak) : null;
    const pkHM = pkH == null ? null : (() => { const m = Math.round(((pkH % 24) + 24) % 24 * 60); return `${String(Math.floor(m / 60) % 24).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`; })();
    const pkTag = seb.peak_regime === "NOCTURNAL_WARM_ADV" ? "⚡夜暖锋" : (seb.peak_regime === "EARLY_COLD_FRONT" ? "❄凌晨峰" : (h2p != null ? (Math.abs(h2p) <= 0.5 ? "见顶窗" : (h2p > 0 ? `余${h2p.toFixed(1)}h` : `已过${Math.abs(h2p).toFixed(1)}h`)) : ""));
    const evModeTag = e.evidence_mode === "FULL_SAT_MOS" || e.evidence_mode === "FULL_SAT" ? "卫星+报文" : (e.evidence_mode ? "纯报文" : "");
    const forkTipParts = [`维持态 μ_lock ${muLock != null ? sdTemp(muLock, 2, day) : "—"}`];
    if(hasBkKpi) forkTipParts.push(`破云态 μ_break ${sdTemp(muBreak, 2, day)}（π_break ${(piBreak * 100).toFixed(1)}%）`);
    if(hasAdvKpi) forkTipParts.push(`平流突破态 μ_adv ${sdTemp(muAdv, 2, day)}（π_adv ${(piAdv * 100).toFixed(1)}%）`);
    forkTipParts.push(`σ_eff ${sigEff != null ? sdTempDiff(sigEff, 2, day) : "—"}`);
    const kpi = isV11
      ? `<div class="sd-seb-kpi">`
        + `<div class="sd-seb-k" title="${sdEsc(isThreeState ? "三态删失 Student-t 物理闭式期望最高温（T_imp）" : "删失 Student-t 物理闭式期望最高温（T_imp）")}"><span>物理预期最高温</span><b>${tImp == null ? (muLock == null ? "—" : sdTemp(muLock, 2, day)) : sdTemp(tImp, 2, day)}</b></div>`
        + (pkHM != null ? `<div class="sd-seb-k hot" style="border-color:rgba(245,158,11,.6);background:rgba(245,158,11,.10)" title="${sdEsc(`24h 抛物线与白昼主峰推算最高温时刻（当地 ${pkHM}${seb.peak_regime === "NOCTURNAL_WARM_ADV" ? " · 夜间暖锋延后" : (seb.peak_regime === "EARLY_COLD_FRONT" ? " · 凌晨冷锋早峰" : " · 午后日照峰")}${h2p != null ? (h2p > 0 ? ` · 距见顶还有 ${h2p.toFixed(1)}h` : ` · 已过预计峰 ${Math.abs(h2p).toFixed(1)}h`) : ""}）`)}"><span style="color:var(--amber)">推算见顶时刻</span><b style="color:var(--amber)">${pkHM}${pkTag ? ` · ${pkTag}` : ""}</b></div>` : "")
        + `<div class="sd-seb-k" title="${sdEsc(`${isThreeState ? "三态物理混合" : "物理状态机"}：${forkTipParts.join(" · ")}`)}"><span>${forkLabel}</span><b>${forkVal}</b></div>`
        + `<div class="sd-seb-k${lockHi ? " hot" : ""}" title="${sdEsc(`保底桶${seb.b0_bucket ? ` ${seb.b0_bucket}` : " b0"} 的物理封顶概率（p_peak_locked）`)}"><span>封顶概率</span><b>${lockP == null ? "—" : sdPc(lockP, 1)}</b></div>`
        + `<div class="sd-seb-k" title="${sdEsc(`白天升温太阳进度 τ（0% 日出 → 100% 过峰）与当前观测证据模式（${e.evidence_mode || "—"}）`)}"><span>白天进度 · 证据</span><b>${seb.tau == null ? sdEsc(sdSebPhaseLabel(seb.solar_phase)) : `${Math.round(seb.tau * 100)}%`}${evModeTag ? ` · ${evModeTag}` : ""}</b></div>`
        + `</div>`
      : `<div class="sd-seb-kpi">`
        + `<div class="sd-seb-k"><span>SEB 权重</span><b>${seb.w_seb == null ? "—" : sdPc(seb.w_seb, 0)}</b></div>`
        + `<div class="sd-seb-k"><span>太阳阶段</span><b>${sdEsc(sdSebPhaseLabel(seb.solar_phase))}${seb.tau == null ? "" : ` · ${Math.round(seb.tau * 100)}%`}</b></div>`
        + `<div class="sd-seb-k${lockHi ? " hot" : ""}"><span>锁顶概率</span><b>${lockP == null ? "—" : sdPc(lockP, 1)}</b></div>`
        + `<div class="sd-seb-k"><span>未来分布</span><b>${seb.mu_fut_c == null ? "—" : `${sdTempV(seb.mu_fut_c, 2, day)}±${sdTempDiff(seb.sigma_fut_c, 2, day)}`}</b></div>`
        + `</div>`;
    const radF = seb.rad_forcing_c != null ? `辐射 ${sdTempDiffV(seb.rad_forcing_c, 2, day)}` : "";
    const windF = seb.wind_forcing_c != null ? `风场 ${sdTempDiffV(seb.wind_forcing_c, 2, day)}` : "";
    const uaF = seb.upper_air_forcing_c != null ? `高空 ${sdTempDiffV(seb.upper_air_forcing_c, 2, day)}` : "";
    const entF = seb.entrain_forcing_c != null ? `混合/能见度 ${sdTempDiffV(seb.entrain_forcing_c, 2, day)}` : "";
    const prsF = seb.pressure_forcing_c != null ? `气压 ${sdTempDiffV(seb.pressure_forcing_c, 2, day)}` : "";
    const forcingSub = [radF, windF, uaF, entF, prsF].filter(Boolean).join(" · ");
    const satInfo = sdMosSatInline(e);
    const mathDetail = `<span class="sd-ngr-terms">`
      + `<span title="P0 基准最高温 F">基准 ${sdTempV(e.forecast_tmax_c, 2, day)}</span>`
      + `<b title="左删失校准后 P_seb 离散分布期望相对 P0 基准的偏移 ΔT = E[P_seb] − F"> · 删失期望偏移 ${sdTempDiffV(e.delta_total_c, 2, day)}</b>`
      + (tImp != null ? `<b title="左删失校准后 P_seb 离散分布期望最高温 E[P_seb] = F + ΔT">＝ 物理预期 ${sdTemp(tImp, 2, day)}</b>` : "")
      + (muLock != null ? `<span title="${isV11 ? "未删失维持态物理先验中心 μ_lock（与上方经 R_max 左删失截断的物理预期 E[P_seb] 分层解耦）" : "未删失未来核中心 μ_fut"}"> · ${isV11 ? "未删失维持核 μ_lock" : "未删失未来核"} ${sdTemp(muLock, 2, day)}</span>` : "")
      + (forcingSub ? `<span title="辐射、风场/地形、高空 T850/BLH、边界层混合（能见度/云底抬升/降湿）与扣潮汐气压变化强迫分解">（${forcingSub}）</span>` : "")
      + `</span>`
      + `<span class="muted"> · 证据 ${hh2} · 实况最高 ${sdTemp(e.running_high_c, 1, day)}${sigEff != null && isV11 ? ` · <span title="残差不确定度 σ_eff">波动宽度 ${sdTempDiff(sigEff, 2, day)}</span>` : ""}${seb.nu != null ? ` · <span title="Student-t 自由度 ν">厚尾度 ${sdN(seb.nu, 1)}</span>` : ""}${seb.rho_effective != null ? ` · <span title="${sdEsc(seb.m4_convergence_gate != null && seb.m4_convergence_gate > 0.05 ? `实况偏差传导率 ρ_eff（M4 晴空收敛动态阻尼生效：门控 g_m4=${(seb.m4_convergence_gate * 100).toFixed(0)}%，κ=${sdN(seb.m4_rho_damp_kappa ?? 0.45, 2)}）` : "实况偏差传导率 ρ(τ)")}">实况留存度 ${Math.round(seb.rho_effective * 100)}%${seb.m4_convergence_gate != null && seb.m4_convergence_gate > 0.05 ? " (M4↓)" : ""}</span>` : ""}${satInfo ? ` · ${satInfo}` : ""}${nx ? ` · 已排除 ${nx} 桶` : ""}</span>`;
    const math = kpi + `<details class="sd-fold-recent sd-seb-detail" data-sd-fold="p1-seb-math"><summary>${isV11 ? "物理分解与卫星血统" : "物理分解与卫星血统"}</summary><div class="sd-cons-p">${mathDetail}</div></details>`;
    const verTag = String(e.version || (typeof curP1Ver === "function" ? curP1Ver() : "v32")).replace(/^p0_seb_bayes_/, "");
    const tip = isV32Serial
      ? `P1（${e.version || (typeof curP1Ver === "function" ? curP1Ver() : "P1")} · 形态 3 串行解耦）＝Stage-A 三态物理核（μ_lock / μ_break / μ_adv ＋ A2FLOOR）${v32D3On ? "＋D3 3参细网格自校准输出 P_seb_cal（G=169, c_nar=0.85）" : ""} → Stage-B 纯 NumPy PCHIP 保单调刚性平移＋Condition-First 外置总温控串行贝叶斯更新（10 活跃全局标量，零 CDF 回调，盘中 P0 异步换根零旧锚残留，含 λ_lin 防黑天鹅保底）；左边是 P0 先验，中间是${v32D3On ? "D3 校准后 P_seb_cal" : "纯物理 P_seb"}，右边是串行融合 P1 与下游交易信念 P_exec。`
      : isV11
      ? `P1（${e.version || (typeof curP1Ver === "function" ? curP1Ver() : "P1")}）＝${isThreeState ? "三态物理状态机（维持态 μ_lock / 破云态 μ_break / 平流突破态 μ_adv ＋ A2FLOOR 轻重尾垫" : "物理状态机（维持态 μ_lock / 破云态 μ_break"}，16 类全字段 METAR 21 维活跃单调通道＋连续观测时钟＋M4 动态阻尼）× S3 纯信息论融合（${isV23Plus ? 10 : 11} 活跃全局标量，先条件化存活集 {b ≥ b_obs}，零气象特征补丁，零单站特权，含 λ_lin 抗极值尾部保底）；左边是所绑定的 P0 盘前先验，中间是纯物理 P_seb，右边是 P1 融合服务向量（零宽限，不回退旧 P1）。`
      : `P1（${e.version || (typeof curP1Ver === "function" ? curP1Ver() : "P1")}）＝P0 先验与地表能量收支状态机（SEB）按权重 w_seb 融合，叠加太阳阶段/辐射/风场/高空强迫、锁顶概率与 canonical 已报最高硬下界截断；左边是所绑定的 P0 根，右边是 P0＋SEB 服务向量（零宽限，不回退旧 P1）。`;
    const marketBook = {};
    (((day && day.market && day.market.book) || [])).forEach(bk => { if(bk && bk.bucket) marketBook[bk.bucket] = bk; });
    const marketVec = (day && day.market && day.market.vector) || {};
    const moveTitle = isV32Serial ? (v32D3On ? `SEB 串行贝叶斯挪（${verTag}·D3）` : `SEB 串行贝叶斯挪（${verTag}）`) : "SEB 贝叶斯挪";
    return sdMoveBox(moveTitle, S.delta_c, S, ["p0", "p1"], math, tip, "", true, {
      excluded: e.excluded || [],
      b0Bucket: seb.b0_bucket || null,
      lockP: lockP,
      isV11: isV11,
      isV32Serial: isV32Serial,
      v32D3On: v32D3On,
      marketBook: marketBook,
      marketVec: marketVec,
    });
  }
  if(isMos){
    const hh2 = e.evidence_hour == null ? "—" : `${String(e.evidence_hour).padStart(2, "0")}:00`;
    const satInfo = sdMosSatInline(e);
    const why = `MOS ${hh2}（${sdEsc(e.evidence_phase || "—")}）· ΔT ${sdTempSg(e.delta_total_c, 2, day)} · F ${sdTemp(e.forecast_tmax_c, 1, day)} · 实况最高 ${sdTemp(e.running_high_c, 1, day)}`
      + (satInfo ? ` · ${satInfo}` : "")
      + (nx ? ` · 含实况下界排除 ${nx} 档` : "");
    const tip = `P1（${e.version || "p0_mos_bayes_v10"}，宪章 285）＝P0 先验 × MOS 条件似然（FROZEN_BASE_ONLY），再施 canonical 已报最高硬下界；左边是所绑定的 P0 根，右边是 P0＋MOS 贝叶斯服务向量（零宽限，不回退旧 P1）。`;
    return sdMoveBox("MOS 贝叶斯挪", S.delta_c, S, [`根（${root}）`, "P1 (MOS)"], why, tip, "");
  }
  const title = "实况挪";
  const why = `实况最高 ${sdTemp(e.running_high_c, 1, day)}`;
  // Charter 282: a TX revision inside its window -- served, or the shadow's move.
  const tx = stage === "P1" ? e.tx_shift : null;
  const txLine = !tx ? "" : tx.state === "SERVED"
    ? ` · 含 TX 修订挪 ${sdTempSg(tx.delta_c, 2, day)}（TX ${sdTempV(tx.previous_tx_c, 0, day)}→${sdTemp(tx.tx_c, 0, day)}）`
    : ` · TX 修订影子 ${sdTempSg(tx.delta_c, 2, day)} 未用`;
  const exLine = (nx ? ` · 含实况下界排除 ${nx} 档` : "") + txLine;
  const tip = `P1＝根（${root}）× 实况似然，再施观测下界；左边是根，右边是本阶段服务的向量，差就是实况更新的挪动。`;
  // Charter 241: P1 multiplies P0-M's proportional vector, so the root shown is that one --
  // the floor-bucket mass is P0-M's own move and is not counted again here.
  const rootLab = S.root_proportional ? `根（${root} 按比例）` : `根（${root}）`;
  const tipP = S.root_proportional ? tip + "\n根取 P0-M 施下界后按比例归一的向量（P1 实际乘的就是它）；P0-M 卡上把排除质量堆到下界桶的部分只是 P0-M 自己的挪动，P1 不再重复。" : tip;
  return sdMoveBox(title, S.delta_c, S, [rootLab, stage], why + exLine, tipP, "");
}
function sdBucketTempOrder(label){
  const s = String(label == null ? "" : label);
  const m = s.match(/-?\d+(?:\.\d+)?/);
  if(!m) return Number.POSITIVE_INFINITY;
  const v = Number(m[0]);
  if(/or\s*below|≤|<=|以下/i.test(s)) return v - 0.5;
  if(/or\s*higher|≥|>=|以上/i.test(s)) return v + 0.5;
  return v;
}
function sdMoveBox(title, delta, S, labels, math, tip, wf, bucketFirst, opts){
  const pre = S.pre || {}, post = S.post || {};
  const opt = opts || {};
  const exSet = new Set(Array.isArray(opt.excluded) ? opt.excluded : []);
  const b0Bucket = opt.b0Bucket || null;
  const lockP = opt.lockP != null && isFinite(opt.lockP) ? Number(opt.lockP) : null;
  const ordKey = lab => {
    const s = String(lab == null ? "" : lab);
    const m = s.match(/-?\d+(?:\.\d+)?/);
    if(!m) return Number.POSITIVE_INFINITY;
    const v = Number(m[0]);
    if(/or\s*below|≤|<=|以下/i.test(s)) return v - 0.5;
    if(/or\s*higher|≥|>=|以上/i.test(s)) return v + 0.5;
    return v;
  };
  const buckets = [...(S.buckets || [])].sort((a, b) => ordKey(a.bucket) - ordKey(b.bucket));
  const hasSeb = buckets.some(b => b.seb != null);
  const liveHybCfg = (typeof D !== "undefined" && D && D.seb_edge_stop_lane && D.seb_edge_stop_lane.settings) || {};
  const disK = liveHybCfg.disagree_penalty_k != null && isFinite(Number(liveHybCfg.disagree_penalty_k))
    ? Number(liveHybCfg.disagree_penalty_k)
    : (S.disagree_penalty_k != null && isFinite(S.disagree_penalty_k) ? Number(S.disagree_penalty_k) : 0.25);
  const bMode = String(liveHybCfg.brake_mode || "p1_entropy_brake").toLowerCase();
  const bEnt = liveHybCfg.brake_entropy_c != null && isFinite(Number(liveHybCfg.brake_entropy_c)) ? Number(liveHybCfg.brake_entropy_c) : 0.025;
  const bLam = liveHybCfg.brake_lcb_lambda != null && isFinite(Number(liveHybCfg.brake_lcb_lambda)) ? Number(liveHybCfg.brake_lcb_lambda) : 0.75;
  const bC0 = liveHybCfg.brake_var_c0 != null && isFinite(Number(liveHybCfg.brake_var_c0)) ? Number(liveHybCfg.brake_var_c0) : 0.06;
  const bC1 = liveHybCfg.brake_center_c1 != null && isFinite(Number(liveHybCfg.brake_center_c1)) ? Number(liveHybCfg.brake_center_c1) : 0.02;
  const p1EntropyNorm = (() => {
    const liveVals = buckets.filter(x => !exSet.has(x.bucket) && x.post != null && isFinite(Number(x.post)) && Number(x.post) > 0).map(x => Number(x.post));
    if(liveVals.length <= 1) return 0;
    const tot = liveVals.reduce((a, c) => a + c, 0);
    if(!(tot > 0)) return 0;
    let ent = 0;
    for(const v of liveVals){
      const q = v / tot;
      if(q > 1e-12) ent -= q * Math.log(q);
    }
    return Math.max(0, Math.min(1, ent / Math.log(liveVals.length)));
  })();
  const execFormulaTip = bMode === "p1_entropy_brake"
    ? `交易信念 P_exec（纯 P1 归一化香农熵刹车）：max(0, P1 − ${bEnt}·H̃(P1))`
    : (bMode === "lcb_var_brake"
      ? `交易信念 P_exec（Brake_LCB_VAR06）：max(0, min(P1, ${(1 - bLam).toFixed(2)}·P1 + ${bLam.toFixed(2)}·P_seb) − (${bC0.toFixed(2)}·P1(1−P1) + ${bC1.toFixed(2)}·d_center))`
      : `交易信念 P_exec = max(0, P1 − ${disK}·|P1 − P_seb|)`);
  const calcExec = b => {
    if(b.p_exec != null && isFinite(b.p_exec)) return Number(b.p_exec);
    if(b.post == null) return null;
    const v1 = Number(b.post);
    if(bMode === "p1_entropy_brake"){
      return exSet.has(b.bucket) || v1 <= 0 ? 0 : Math.max(0, v1 - bEnt * p1EntropyNorm);
    }
    if(b.seb == null) return null;
    const vs = Number(b.seb);
    if(bMode === "lcb_var_brake"){
      const blend = (1 - bLam) * v1 + bLam * vs;
      return Math.max(0, Math.min(v1, blend) - bC0 * v1 * (1 - v1));
    }
    return Math.max(0, v1 - disK * Math.abs(v1 - vs));
  };
  const rows = buckets.map(b => {
    const d = b.post == null || b.pre == null ? null : b.post - b.pre;
    const isDead = exSet.has(b.bucket) || (exSet.size > 0 && Number(b.post || 0) <= 0.0001 && Number(b.pre || 0) > 0.001 && ordKey(b.bucket) < ordKey(b0Bucket || ""));
    const isMode = !isDead && post.mode && b.bucket === post.mode;
    const isB0 = !isDead && b0Bucket && b.bucket === b0Bucket;
    const pct = Math.round(Math.max(0, Math.min(1, Number(b.post) || 0)) * 100);
    const sebPct = Math.round(Math.max(0, Math.min(1, Number(b.seb) || 0)) * 100);
    const pExecVal = hasSeb ? calcExec(b) : null;
    const execPct = pExecVal != null ? Math.round(Math.max(0, Math.min(1, pExecVal)) * 100) : 0;
    const sebCell = hasSeb ? `<td class="sd-cmv-seb" style="--ps:${sebPct}%">${b.seb == null ? "—" : sdPc(b.seb, 1)}</td>` : "";
    const execCell = hasSeb ? `<td class="sd-cmv-post" style="--p:${execPct}%;font-weight:600" title="${sdEsc(execFormulaTip)}">${pExecVal == null ? "—" : sdPc(pExecVal, 1)}</td>` : "";
    const deadTag = isDead ? ` <span style="font-size:9.5px;padding:0 4px;border-radius:3px;background:color-mix(in srgb,var(--muted) 16%,transparent);color:var(--muted);text-decoration:none;display:inline-block" title="已被实况已报最高温 R_max 排除的低温桶">已排除</span>` : "";
    const b0Tag = isB0 ? ` <span style="font-size:9.5px;padding:0 4px;border-radius:3px;background:rgba(15,118,110,.12);color:#0f766e;font-weight:700" title="${sdEsc(`最低有效温度桶 b0（封顶承接保底桶${lockP != null ? ` · 物理封顶概率 ${sdPc(lockP, 1)}` : ""}）`)}">保底桶</span>` : "";
    const modeTag = isMode ? ` <span style="font-size:9.5px;padding:0 4px;border-radius:3px;background:var(--c);color:#fff;font-weight:700" title="当前概率第一名的主力温度桶（MODE）">头号桶</span>` : "";
    const trStyle = isDead ? ` style="opacity:.48"` : "";
    const bktStyle = isDead ? ` style="text-decoration:line-through"` : "";
    const dCls = d > 0.0005 ? "sd-up" : d < -0.0005 ? "sd-dn" : "";
    const dStr = d == null ? "—" : (d >= 0 ? "+" : "−") + (Math.abs(d) * 100).toFixed(1);
    let lastCell;
    if(opt.marketBook){
      const mkRow = opt.marketBook[b.bucket] || null;
      const rawAsk = mkRow ? (mkRow.best_ask ?? mkRow.yes_ask) : null;
      const rawBid = mkRow ? (mkRow.best_bid ?? mkRow.yes_bid) : null;
      const ask = rawAsk != null && rawAsk !== "" && isFinite(Number(rawAsk)) ? Number(rawAsk) : null;
      const bid = rawBid != null && rawBid !== "" && isFinite(Number(rawBid)) ? Number(rawBid) : null;
      const rawVec = opt.marketVec && opt.marketVec[b.bucket] != null && isFinite(Number(opt.marketVec[b.bucket])) ? Number(opt.marketVec[b.bucket]) : null;
      const mid = (bid != null && ask != null) ? 0.5 * (bid + ask)
        : (ask != null ? 0.5 * ask : (bid != null ? 0.5 * (bid + 1.0) : rawVec));
      const edge = (pExecVal != null && mid != null) ? (pExecVal - mid) : null;
      const midCls = edge != null && edge >= 0.05 ? "sd-up" : "";
      const tipParts = [mid != null ? `市场中位价 ${sdPc(mid, 1)} (${mid.toFixed(3)})` : "暂无市场报价"];
      if(bid != null) tipParts.push(`买一 ${bid.toFixed(3)}`);
      if(ask != null) tipParts.push(`卖一 ${ask.toFixed(3)}`);
      if(edge != null) tipParts.push(`P_exec − 市场 ${edge >= 0 ? "+" : "−"}${(Math.abs(edge) * 100).toFixed(1)}%`);
      if(d != null) tipParts.push(`Δ(P1 − P0) ${dStr}%`);
      lastCell = `<td class="sd-cmv-d ${midCls}" data-sd-ask-bkt="${sdEsc(b.bucket)}" data-sd-pexec="${pExecVal != null ? pExecVal.toFixed(6) : ""}" data-sd-delta="${d != null ? d.toFixed(6) : ""}" title="${sdEsc(tipParts.join(" · "))}">${mid == null ? "—" : sdPc(mid, 1)}</td>`;
    } else {
      lastCell = `<td class="sd-cmv-d ${dCls}" title="相对盘前 P0 的百分点变化 Δ(P1 − P0)">${dStr}</td>`;
    }
    return `<tr${isMode ? ` class="sd-cmv-mode"` : ""}${trStyle}><td class="sd-cmv-bkt"${bktStyle}>${sdEsc(b.bucket)}${modeTag}${b0Tag}${deadTag}</td><td class="sd-cmv-pre">${sdPc(b.pre, 1)}</td>${sebCell}<td class="sd-cmv-post" style="--p:${pct}%">${sdPc(b.post, 1)}</td>${execCell}${lastCell}</tr>`;
  }).join("");
  const sebTh = hasSeb ? `<th class="sd-cmv-th-seb" title="${sdEsc(opt.v32D3On ? "Stage-A D3 3参细网格自校准物理概率 P_seb_cal（三态混合删失 Student-t + A2FLOOR + D3 温校）" : "纯盘中实况物理概率 P_seb（三态混合删失 Student-t ＋ A2FLOOR 重尾垫）")}">${opt.v32D3On ? "P_seb_cal" : "盘中物理"}</th>` : "";
  const execTh = hasSeb ? `<th class="sd-cmv-th-post" title="${sdEsc(execFormulaTip)}">${bMode === "lcb_var_brake" ? "交易信念(LCB)" : "交易信念"}</th>` : "";
  const lastTh = opt.marketBook
    ? `<th title="市场官方盘口中位价 (买一+卖一)/2；悬停单元格看买一、卖一、P_exec 边际与 Δ(P1−P0)">市场盘口</th>`
    : `<th title="P1 相对 P0 的百分点挪动 Δ(P1 − P0)">变化</th>`;
  const table = rows ? `<div class="scroll sd-cmv-wrap"><table class="sd-cmv-t"><thead><tr><th>温度桶</th><th title="盘前先验分布 P0">${labels[0]}</th>${sebTh}<th class="sd-cmv-th-post">${labels[1]}</th>${execTh}${lastTh}</tr></thead><tbody>${rows}</tbody></table></div>` : "";
  if(bucketFirst){
    const compactShift = `<span class="sd-cmv-inline">${sdEsc(labels[0])} ${sdTemp(pre.mean_c, 2)} → <b>${sdTemp(post.mean_c, 2)}</b></span>`;
    const head = `<div class="sd-cons-r sd-cons-r-compact" title="${sdEsc(tip)}"><span>${title} <b class="sd-cons-v">${sdTempSg(delta, 2)}</b></span>${compactShift}</div>`;
    return `<div class="sd-cons sd-cons-bucket-first">${head}${table}<div class="sd-seb-foot">${math}</div>${wf ? `<div class="sd-cons-wf">${wf}</div>` : ""}</div>`;
  }
  const head = `<div class="sd-cons-r" title="${sdEsc(tip)}"><span>${title}</span><span class="sd-cons-v">${sdTempSg(delta, 2)}</span></div>`;
  const side = (lab, x) => `<div class="sd-cmv-s"><span>${lab}</span><b>${sdTemp(x.mean_c, 2)}</b><i>众数 ${sdEsc(x.mode || "—")} ${x.mode_p == null ? "" : sdPc(x.mode_p, 0)}</i></div>`;
  const move = `<div class="sd-cmv">${side(labels[0], pre)}<span class="sd-cmv-a">→</span>${side(labels[1], post)}</div>`;
  const mathLine = `<div class="sd-cons-p" title="${sdEsc(tip)}">${math}</div>`;
  return `<div class="sd-cons">${head}${move}${mathLine}${table}${wf ? `<div class="sd-cons-wf">${wf}</div>` : ""}</div>`;
}
function sdNgrFoot(){
  // The daily fit's walk-forward against the older layers, as a verdict in words.
  const fit = D.p0_ngr || {};
  if(!fit.available) return "前推：等待每日拟合";
  const fw = fit.walk_forward || {};
  if(!fw.n) return "前推：样本不足";
  const ls = fw.logscore || {}, ci = ls.ci || [];
  const tip = `${String(fit.score_from_decision_utc || "").slice(0, 10)} 以后的决策逐日前推（参数只用之前的日子拟），对纯集合基准池：${fw.n_days} 个事件日 ${fw.n} 个决策；LogScore ${sdSg(ls.delta, 3)} [${sdSg(ci[0], 3)}, ${sdSg(ci[1], 3)}]（负＝回归更准）；CRPS ${sdSg((fw.crps || {}).delta, 4)}；Brier ${sdSg((fw.brier || {}).delta, 4)}；判决 ${fw.verdict}（宪章 240，零回退）`;
  const days = `${fw.n_days} 天里 ${fw.days_better} 天更准`;
  const word = fw.verdict === "PASS" ? `<span class="sd-cons-ok">比纯集合基准池更准 ✓</span>（${days}）`
    : fw.verdict === "REFUSED" ? `<span class="sd-cons-no">未过 240 门（零回退停牌）</span>（${days}）`
    : `数据还不够下结论（${fw.n_days}/20 天，目前 ${days}）`;
  return `<span title="${sdEsc(tip)}">${word}</span>`;
}
function sdProbExplain(){
  const curP1VerStr = (typeof curP1Ver === "function") ? curP1Ver() : ((typeof D !== "undefined" && ((D.model_version_scope && D.model_version_scope.p1_posterior_version) || D.p0_mos_bayes_version)) || "P1");
  const isV32 = /^p0_seb_bayes_v(3[2-9]|[4-9]\d)/.test(String(curP1VerStr));
  const hsCfg = (typeof D !== "undefined" && D && D.seb_edge_stop_lane && D.seb_edge_stop_lane.settings) || {};
  const hsBrakeMode = String(hsCfg.brake_mode || "p1_entropy_brake").toLowerCase();
  const isEnt = hsBrakeMode === "p1_entropy_brake";
  const isLcb = hsBrakeMode === "lcb_var_brake";
  const brakeDesc = isEnt
    ? `纯 P1 归一化香农熵刹车（c_H=${hsCfg.brake_entropy_c ?? 0.025}）`
    : (isLcb
      ? `Brake_LCB_VAR06 尺度不变刹车（λ=${hsCfg.brake_lcb_lambda ?? 0.75}, c0=${hsCfg.brake_var_c0 ?? 0.06}, c1=${hsCfg.brake_center_c1 ?? 0.02}）`
      : `legacy_disagree_k（k=${hsCfg.disagree_penalty_k ?? 0.25}）`);
  const chainDesc = isV32
    ? `Stage-A 三态物理状态机（μ_lock / μ_break / μ_adv ＋ A2FLOOR）＋ D3 3参细网格自校准（G=169, c_nar=0.85）输出权威 P_seb_cal → Stage-B 纯 NumPy Fritsch–Carlson PCHIP 保单调刚性平移 ＋ Condition-First 外置总温控串行贝叶斯更新（10 活跃全局标量，零 CDF 回调，盘中 P0 异步换根零旧锚残留）→ 下游 ${brakeDesc}`
    : `Stage-A 三态物理状态机 μ_lock / μ_break / μ_adv ＋ A2FLOOR 轻重尾垫 ＋ 16 类全字段 METAR 21 维活跃单调正交通道＋连续观测时钟＋M4 动态阻尼 × Stage-B S3 纯信息论融合 10 活跃全局标量，先条件化存活集 {b ≥ b_obs}，零气象特征补丁，零单站特权，零宽限`;
  return `<details class="muted sd-sub"><summary>中心、均值、众数与概率向量的区别</summary>P0 模型中心＝入座模型的校准中心按模型权重加权（分布回归服务时为回归中心 μ）。根均值＝本阶段实际引用的 P0 信封分布均值。现行生产 P1 为 P0＋SEB 贝叶斯更新（<code>${sdEsc(curP1VerStr)}</code>：${chainDesc}；历史兼容各代 <code>p0_seb_bayes_v*</code> / <code>p0_mos_bayes_v10</code>），旧 P1 退为只读观测旁证。分布均值＝最终向量的 Σ(桶概率×桶代表温度)；均值桶＝按桶概率加权的平均档位最近的桶（生产 mean_center_bucket_v1）；众数桶＝概率最大的桶。</details>`;
}
// The estimates side by side on one clock (user 2026-10-18「放在一起对比」): the
// three stages, F's median, the member-trajectory Bayes and D0, the market's
// mean and the reported high, over the event day.
function sdDayStartMs(date){
  const guess = Date.parse(date + "T00:00:00Z");
  try{
    const local = new Date(new Date(guess).toLocaleString("en-US", {timeZone: SD.data.timezone}));
    return guess - (local.getTime() - new Date(new Date(guess).toLocaleString("en-US", {timeZone: "UTC"})).getTime());
  }catch(e){ return guess; }
}
// The curves boiled down to one trend (user 2026-10-18「各曲线增加一个走势的
// 趋势背景，把7个曲线提炼为一个趋势背景」): every 15 minutes each curve's
// standing value (a decision holds until the next), their median and the
// middle half (25–75%) across them, smoothed over ±1 h; only where at least
// three curves stand.
function sdTrendOf(series){
  const S = series.map(x => x.pts.map(p => [Date.parse(p[0]), p[1]]).filter(p => isFinite(p[0]) && p[1] != null).sort((a, b) => a[0] - b[0])).filter(p => p.length);
  if(S.length < 3) return null;
  const q = (v, f) => { const i = (v.length - 1) * f, a = Math.floor(i); return v[a] + (v[Math.min(a + 1, v.length - 1)] - v[a]) * (i - a); };
  const start = Math.ceil(Math.min(...S.map(p => p[0][0])) / 900e3) * 900e3, end = Math.max(...S.map(p => p[p.length - 1][0]));
  const raw = [], idx = S.map(() => -1);
  for(let t = start; t <= end; t += 900e3){
    const v = [];
    S.forEach((p, k) => { while(idx[k] + 1 < p.length && p[idx[k] + 1][0] <= t) idx[k]++; if(idx[k] >= 0) v.push(p[idx[k]][1]); });
    if(v.length >= 3){ v.sort((a, b) => a - b); raw.push([t, q(v, .5), q(v, .25), q(v, .75)]); }
  }
  if(raw.length < 2) return null;
  const sm = raw.map(([t], i) => {
    const w = raw.filter(r => Math.abs(r[0] - t) <= 3600e3), m = k => w.reduce((a, r) => a + r[k], 0) / w.length;
    return [new Date(t).toISOString(), m(1), m(2), m(3)];
  });
  return {mid: sm.map(r => [r[0], r[1]]), band: sm.map(r => [r[0], r[2], r[3]])};
}
// TX as it stood: each TAF's maximum holds until the next TAF; a TAF without
// a TX ends it there, and the newest TX runs on to now.  ``marks`` gives one
// hoverable dot per TAF that carried a TX.
function sdTxSteps(day, marks){
  const caps = ((day.taf || {}).captures || []).filter(c => c.available_at_utc)
    .sort((a, b) => String(a.available_at_utc).localeCompare(String(b.available_at_utc)));
  const has = c => c.tx_available && c.tx_c != null;
  if(marks) return caps.filter(has).map(c => [c.available_at_utc, c.tx_c, `TAF ${sdLocal(c.issued_at_utc, true)} 发布 · TX ${sdTemp(c.tx_c, 0, day)}`]);
  const pts = [];
  let held = null;
  caps.forEach(c => {
    if(held != null) pts.push([c.available_at_utc, held]);
    held = has(c) ? c.tx_c : null;
    if(held != null) pts.push([c.available_at_utc, held]);
  });
  if(held != null) pts.push([new Date().toISOString(), held]);
  return pts;
}
// sdCompareChart removed per user ruling (2026-12-02: 去掉「曲线汇总：各估计放在一起（分布均值 / 中心，°C）」).
// The stage's distribution mean through the day, on the clock (user
// 2026-10-18「P1 概率也是」「P0 概率和P0-M 概率也是」「统一风格」).
function sdP0EvoPanel(day){
  const trendHtml = sdStageTrend(day, "P0", {w: 980, h: 185});
  const recentHtml = sdRecentRuns(day, "P0");
  if(!trendHtml && !recentHtml) return "";
  const pts = (day.timeline || []).filter(t => t.stage === "P0" && (t.stats || {}).mean_c != null);
  const vals = pts.map(t => Number(t.stats.mean_c)).filter(isFinite);
  const last = pts.length ? pts[pts.length - 1] : null;
  const lo = vals.length ? Math.min(...vals) : null;
  const hi = vals.length ? Math.max(...vals) : null;
  const metaParts = [
    pts.length ? `共 ${pts.length} 轮` : "",
    last ? `最新 ${sdLocal(last.at_utc, true)} <b>${sdTemp(last.stats.mean_c, 2, day)}</b>` : "",
    lo != null && hi != null ? `区间 ${sdTempV(lo, 2, day)} ~ ${sdTemp(hi, 2, day)}` : "",
  ].filter(Boolean).join(" · ");
  const gridCls = trendHtml && recentHtml ? "sd-p0-evo-grid" : "sd-p0-evo-grid is-single";
  return `<div class="sd-p0-evo-box">`
    + `<div class="sd-p0-evo-hd"><b>P0 变化曲线与最近 10 次变化</b>${metaParts ? `<span class="muted">${metaParts}</span>` : ""}</div>`
    + `<div class="${gridCls}">`
      + (trendHtml ? `<div class="sd-p0-evo-chart">${trendHtml}</div>` : "")
      + (recentHtml ? `<div class="sd-p0-evo-table">${recentHtml}</div>` : "")
    + `</div>`
  + `</div>`;
}
function sdStageTrend(day, stage, opts){
  const T = (day.timeline || []).filter(t => t.stage === stage && (t.stats || {}).mean_c != null);
  const chart = sdTimeTempChart([sdStageLine(day, stage)], null, null, {...(opts || {}), day: day.event_date, ...sdAxisOpts(day)});
  return chart ? `<div class="sd-d0-trend">${chart}</div>` : "";
}
// A stage's means, and a dot where a decision changed a bucket -- the mode
// or the mean bucket -- with what caused it (user 2026-10-18 「只要涉及温度桶
// 的关键变化，不是所有变化」).
function sdStageLine(day, stage){
  const T = (day.timeline || []).filter(t => t.stage === stage && (t.stats || {}).mean_c != null);
  const marks = [];
  T.forEach((t, i) => {
    const p = i ? T[i - 1].stats : null, q = t.stats;
    if(!p || (p.mode === q.mode && p.mean_bucket === q.mean_bucket)) return;
    const moved = [p.mode !== q.mode ? `众数 ${p.mode}→${q.mode}` : "", p.mean_bucket !== q.mean_bucket ? `均值桶 ${p.mean_bucket}→${q.mean_bucket}` : ""].filter(Boolean);
    marks.push([t.at_utc, q.mean_c, `${sdLocal(t.at_utc, true)} ${stage} ${moved.join("，")}\n均值 ${sdTemp(q.mean_c, 2, day)}（${sdTempDiffV(q.mean_c - p.mean_c, 2, day)}）\n原因：${(t.cause || []).join("、") || "—"}`,
      {mode: [p.mode, q.mode], mean: [p.mean_bucket, q.mean_bucket]}]);
  });
  return {pts: T.map(t => [t.at_utc, t.stats.mean_c]), stroke: SD_COL[stage], width: 2, marks, label: `${stage} 均值`};
}
// The bucket changes for the comparison chart, numbered: what one decision
// moment changed across the stages (a model run moves P0, P0-M and P1 at
// once) is one event, coloured by the earliest stage it moved.
function sdCurveEvents(day, from){
  const by = new Map();
  ["P0", "P1"].forEach(k => sdStageLine(day, k).marks.forEach(m => {
    if(from != null && Date.parse(m[0]) < from) return;
    const t = (day.timeline || []).find(x => x.stage === k && x.at_utc === m[0]) || {};
    const at = String(m[0]).slice(0, 16), e = by.get(at) || {at: m[0], color: SD_COL[k], stages: new Map(), causes: new Set()};
    // Within one moment a stage's moves net out: first "from", last "to".
    const s0 = e.stages.get(k);
    e.stages.set(k, s0 ? {mode: [s0.mode[0], m[3].mode[1]], mean: [s0.mean[0], m[3].mean[1]]} : m[3]);
    (t.cause || []).forEach(c => e.causes.add(c));
    by.set(at, e);
  }));
  return [...by.values()].map(e => {
    const moves = [...e.stages.entries()].map(([k, v]) => [v.mode[0] !== v.mode[1] ? `众数 ${v.mode[0]}→${v.mode[1]}` : "",
      v.mean[0] !== v.mean[1] ? `均值桶 ${v.mean[0]}→${v.mean[1]}` : ""].filter(Boolean).join("，")).map((x, i) => x && `${[...e.stages.keys()][i]} ${x}`).filter(Boolean);
    return moves.length ? [e.at, `${moves.join("；")}${e.causes.size ? "（" + [...e.causes].join("、") + "）" : ""}`, e.color] : null;
  }).filter(Boolean).sort((a, b) => String(a[0]).localeCompare(String(b[0]))).map((e, i) => [...e, i + 1]);
}
// The stage's last ten committed versions inside its card (user 2026-10-16
// 「三阶段卡片内部增加最近5次概率的变化」, 2026-11-02 「改为最近10次的变化（隐藏前5次）」),
// newest first: the mode bucket and its probability against the version before,
// and what moved it (user 2026-11-02 「增加变化的原因列，去掉均值列」); the whole
// vector in the row's tooltip.
function sdMv(x, unit){
  return x == null ? "" : Math.abs(x) < 0.005 ? `<span class="flat">＝</span>` :
    `<span class="${x > 0 ? "up" : "down"}">${x > 0 ? "↑" : "↓"}${Math.abs(x).toFixed(2)}${unit}</span>`;
}
// The cards' recent-change tables: the newest ten, the older five folded under
// a toggle whose state survives the board's redraws.  A row may carry its cause
// as a second, full-width line (sdWhyRow) -- a column of its own is unreadable
// in a narrow card.
const SD_RECENT_OPEN = new Set();
function sdFoldRecent(foldKey, label, html){
  if(!html) return "";
  if(typeof lazyDetails === "function"){
    return lazyDetails(sdEsc(label), () => html, `class="sd-fold-recent" data-sd-fold="${sdEsc(foldKey)}"`);
  }
  return `<details class="sd-fold-recent" data-sd-fold="${sdEsc(foldKey)}" open><summary>${sdEsc(label)}</summary>${html}</details>`;
}
function sdRecentTable(key, heads, rows, extraCls){
  if(!rows.length) return "";
  rows = rows.slice(0, 10);
  const open = SD_RECENT_OPEN.has(key), more = rows.slice(5);
  const k = sdEsc(JSON.stringify(key));
  const cls = `sd-recent${extraCls ? " " + extraCls : ""}${open ? " open" : ""}`;
  return `<div class="scroll sd-recent-wrap"><table class="${cls}"><thead><tr><th>最近 ${rows.length} 次</th>${heads.map(x => typeof x === "string" ? `<th>${x}</th>` : `<th${x.cls ? ` class="${x.cls}"` : ""}>${x.label}</th>`).join("")}</tr></thead>`
    + `<tbody>${rows.slice(0, 5).join("")}</tbody>`
    + (more.length ? `<tbody class="sd-recent-more">${more.join("")}</tbody><tfoot><tr><td colspan="${heads.length + 1}"><a class="sd-recent-tg" onclick="sdRecentToggle(this, ${k})">${open ? "收起" : `展开更早 ${more.length} 次`}</a></td></tr></tfoot>` : "")
    + `</table></div>`;
}
function sdWhyRow(cols, text){ return `<tr class="sd-why"><td colspan="${cols}">${sdEsc(text || "—")}</td></tr>`; }
function sdRecentToggle(a, key){
  const t = a.closest("table"), open = t.classList.toggle("open");
  if(open) SD_RECENT_OPEN.add(key); else SD_RECENT_OPEN.delete(key);
  a.textContent = open ? "收起" : `展开更早 ${t.querySelectorAll("tbody.sd-recent-more tr:not(.sd-why)").length} 次`;
}
function sdFormatCauseCell(causes){
  const list = Array.isArray(causes) ? causes.filter(Boolean).map(String) : [];
  if(!list.length) return `<span class="muted">—</span>`;
  const head = list[0], rest = list.slice(1);
  let tagCls = "obs";
  if(/定时巡检复算|同一批 run 重算/.test(head)) tagCls = "quiet";
  else if(/P0 根|前序阶段|入座|退出|确定性|提前量|辐射分/.test(head)) tagCls = "p0";
  else if(/卫星|丢星|天空强迫|模式/.test(head)) tagCls = "sat";
  const headHtml = `<span class="sd-rc-tag ${tagCls}">${sdEsc(head)}</span>`;
  const restHtml = rest.length ? `<span class="sd-rc-detail">${rest.map(x => sdEsc(x)).join(" · ")}</span>` : "";
  return headHtml + restHtml;
}
function sdRecentRuns(day, stage){
  const T = (day.timeline || []).filter(t => t.stage === stage);
  const isP1 = stage === "P1";
  const rows = T.slice(-10).reverse().map(t => {
    const i = T.indexOf(t), pv = i > 0 ? T[i - 1] : null, s = t.stats || {}, pvs = (pv && pv.stats) || {};
    const dp = pv && s.mode && (pv.vector || {})[s.mode] != null ? 100 * (s.mode_p - pv.vector[s.mode]) : null;
    const dMean = s.mean_c != null && pvs.mean_c != null ? (s.mean_c - pvs.mean_c) : null;
    const tip = Object.entries(t.vector || {}).filter(([, v]) => v >= 0.005).map(([k, v]) => `${k} ${sdPc(v, 1)}`).join("\n");
    const modeTag = isP1 && t.evidence_mode === "METAR_ONLY_NO_SAT"
      ? ` <span class="sd-mode-nosat-tag" title="该笔决策处于无卫星独立基模（METAR_ONLY_NO_SAT）">无卫星</span>`
      : isP1 && t.evidence_mode === "FULL_SAT_MOS"
      ? ` <span class="sd-mode-sat-tag" title="该笔决策处于卫星＋报文模式（FULL_SAT_MOS）">卫星</span>`
      : "";
    const causes = Array.isArray(t.cause) ? t.cause : [];
    const isQuiet = causes.length === 1 && /定时巡检复算|同一批 run 重算/.test(String(causes[0])) && (dp == null || Math.abs(dp) < 0.05);
    const pm = t.p1_meta || {};
    const meanTxt = s.mean_c != null
      ? `均值 ${sdTemp(s.mean_c, 2, day)}${dMean != null && Math.abs(dMean) >= 0.01 ? ` <span class="muted">(${sdTempSg(dMean, 2, day)})</span>` : ""}`
      : "—";
    const metaSubBits = [];
    if(isP1 && pm.mu_fut_c != null && isFinite(pm.mu_fut_c)) metaSubBits.push(`中心 ${sdTemp(pm.mu_fut_c, 2, day)}`);
    if(isP1 && pm.w_seb != null && isFinite(pm.w_seb)) metaSubBits.push(`权${Math.round(pm.w_seb * 100)}%`);
    if(isP1 && pm.p_lock != null && isFinite(pm.p_lock)) metaSubBits.push(`封顶${Math.round(pm.p_lock * 100)}%`);
    const statCell = `<td class="sd-rc-stat">${meanTxt}${metaSubBits.length ? `<span class="sd-rc-sub">· ${metaSubBits.join(" · ")}</span>` : ""}</td>`;
    return `<tr${isQuiet ? ` class="sd-rc-quiet"` : ""} title="${sdEsc(sdLocal(t.at_utc, true) + " 概率向量\n" + tip)}">`
      + `<td class="sd-rc-time">${sdLocal(t.at_utc, true)}${modeTag}</td>`
      + `<td class="sd-rc-mode">${sdEsc(s.mode || "—")} <b>${sdPc(s.mode_p, 1)}</b> ${sdMv(dp, "点")}</td>`
      + statCell
      + `<td class="sd-rc-why">${sdFormatCauseCell(causes)}</td>`
      + `</tr>`;
  });
  const heads = [
    "众数 · 概率",
    isP1 ? "分布均值 · 物理状态" : "分布均值",
    {label: "触发原因与具体变动", cls: "sd-rc-why-h"},
  ];
  return sdRecentTable(`${day.event_date}:${stage}`, heads, rows, "sd-recent-wide");
}

function sdTemperature(value, day){ return value == null ? "—（未记录）" : sdTemp(value, 2, day); }

// Every connected deterministic model's newest run for the day, beside the P0
// card (user 2026-10-13 「增加目前已接入的"确定性预报模型"的数据」): the stored
// point runs (station_day_board._deterministic) and charter 267's listing-time
// F built from six of them.  Big number per model, the move from its run
// before, and whether F reads it; the rest in tooltips.
const SD_DET_LABEL = {AIFS:"AIFS 单成员", IFS_HRES:"IFS HRES", GFS:"GFS", AIGFS:"AIGFS", GDPS:"GDPS",
  ICON_GLOBAL:"ICON 全球", ARPEGE:"ARPEGE", UKMO_GLOBAL:"UKMO", GFS_SFLUX:"GFS 通量格", GFS_HOURLY:"GFS 逐小时",
  AURO_IFS:"Aurora 0.25° AI", WN3_0P05:"WeatherNext 3 (5km)",
  IFS9KM:"IFS 9km", UKMO10:"UKMO 10km", CMA:"CMA GRAPES", HRRR:"HRRR", NBM:"NBM", ICON_EU:"ICON-EU", MSM:"JMA MSM"};
// Explicit visual metadata for newly onboarded native AI deterministic models
// (read-only UI presentation from existing p0_ngr / collector payloads).
const SD_DET_META = {
  AURO_IFS: {
    systemId: "NOAA_MLWP_AURO_IFS_025",
    label: "Aurora 0.25° AI",
    short: "Aurora AI",
    badge: "AI · 0.25° · lsm门控",
    shortBadge: "AI · 0.25°",
    badgeCls: "det-ai-auro",
    rowCls: "det-row-auro",
    chipCls: "sd-det-ai-auro",
    scope: "全球原生 AI（lsm 连续门控）",
    desc: "Microsoft Aurora 0.25°（NOAA MLWP S3 · 6h步 · 经 ifs_0p25 lsm 海岸连续阀门加权）",
  },
  WN3_0P05: {
    systemId: "GOOGLE_WN3_0P05_STAT_MEAN",
    label: "WeatherNext 3 (5km)",
    short: "WN3 5km",
    badge: "AI · 5km 站点头",
    shortBadge: "AI · 5km",
    badgeCls: "det-ai-wn3",
    rowCls: "det-row-wn3",
    chipCls: "sd-det-ai-wn3",
    scope: "全球原生 AI（0.05° 逐小时）",
    desc: "Google WeatherNext 3 0.05°/5km 站点头逐小时 AI（GCS Zarr v3 · 24 轮/日 · 64成员 p90-p10 宽度 · 零海拔偏置）",
  },
};
const SD_DET_NEW_AI_ORDER = ["WN3_0P05", "AURO_IFS"];
const SD_DET_META_BY_SID = Object.fromEntries(Object.values(SD_DET_META).map(m => [m.systemId, m]));
function sdDetBadge(p, compact){
  const m = SD_DET_META[p];
  if(!m) return "";
  const txt = compact ? m.shortBadge : m.badge;
  return ` <span class="pill ${m.badgeCls}" title="${(typeof sdEsc === "function" ? sdEsc : h)(m.desc)}">${txt}</span>`;
}
// The estimate cards' trend: time across, temperature up (user 2026-10-18
// 「两个曲线加时间」「横坐标：时间，纵坐标：温度」).  lines: [{pts: [[at, °C]],
// stroke, dash, width}]; band: [[at, lower, upper]] shaded under the lines.
// The chart options a day brings: its unit and its bucket ladder (user
// 2026-10-19「纵坐标的温度，把关键节点的温度标粗，比如23.5，突破23.5是24,低于
// 23.5是23」).  ``day`` is a day of the board or its date.
function sdAxisOpts(day){
  const board = typeof SD === "undefined" ? {} : (SD.data || {});
  const d = typeof day === "string" ? (board.days || []).find(x => x.event_date === day) : day;
  return {unit: sdUnit(d), axis: (d && d.axis) || null};
}
// °F where the day's ladder (or any day's on the board) is in °F.
function sdUnit(day){
  const board = typeof SD === "undefined" ? {} : (SD.data || {});
  if(day && day.unit === "F") return "F";
  if(board && board.unit === "F") return "F";
  const axes = [day && day.axis].concat((board.days || []).map(d => d.axis));
  return axes.some(a => (a || []).some(r => /°F/.test(r.bucket))) ? "F" : "C";
}
function sdIsF(day){
  if(day === true) return true;
  if(day === false) return false;
  if(typeof day === "string") return day === "F";
  if(day && (day.unit === "F" || (Array.isArray(day.buckets) && day.buckets.some(b => /°F/.test(String(b)))))) return true;
  return sdUnit(day) === "F";
}
function sdTempU(day){ return sdIsF(day) ? "°F" : "°C"; }
function sdTempNum(v, day){
  if(v == null || !isFinite(Number(v))) return null;
  const n = Number(v);
  return sdIsF(day) ? n * 9 / 5 + 32 : n;
}
function sdDeltaNum(v, day){
  if(v == null || !isFinite(Number(v))) return null;
  const n = Number(v);
  return sdIsF(day) ? n * 9 / 5 : n;
}
function sdTemp(v, d, day){
  const x = sdTempNum(v, day);
  return x == null ? "—" : `${x.toFixed(d == null ? 2 : d)}${sdTempU(day)}`;
}
function sdTempV(v, d, day){
  const x = sdTempNum(v, day);
  return x == null ? "—" : x.toFixed(d == null ? 2 : d);
}
function sdTempSg(v, d, day){
  const x = sdDeltaNum(v, day);
  return x == null ? "—" : `${sdSg(x, d == null ? 2 : d)}${sdTempU(day)}`;
}
function sdTempDiff(v, d, day){
  const x = sdDeltaNum(v, day);
  return x == null ? "—" : `${x.toFixed(d == null ? 2 : d)}${sdTempU(day)}`;
}
function sdTempDiffV(v, d, day){
  const x = sdDeltaNum(v, day);
  return x == null ? "—" : sdSg(x, d == null ? 2 : d);
}
function sdTempVar(v, d, day){
  if(v == null || !isFinite(Number(v))) return "—";
  const f = sdIsF(day);
  const x = Number(v) * (f ? 3.24 : 1);
  return `${x.toFixed(d == null ? 3 : d)}${f ? "°F²" : "°C²"}`;
}
function sdMvT(dx, day, unit){
  const x = sdDeltaNum(dx, day);
  return sdMv(x, unit != null ? unit : "");
}
// Local hour, minute and date of an instant in the station's zone.
function sdLocalParts(){
  let f;
  try{ f = new Intl.DateTimeFormat("en-US", {timeZone: (SD.data || {}).timezone, hourCycle: "h23",
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit"}); }catch(e){ return null; }
  return t => { const o = {}; f.formatToParts(new Date(t)).forEach(x => o[x.type] = x.value);
    return {hour: Number(o.hour) % 24, minute: Number(o.minute), month: o.month, dd: o.day, day: Number(o.day)}; };
}
function sdTimeTempChart(lines, band, color, opts){
  // A day's chart spans that local day (user 2026-10-18「当天下午每个整点都要有：
  // 12:00-20:00」): what stood before midnight enters at the left edge.  A day
  // with nothing inside it yet (D+1, D+2) keeps its own span.
  const ms = t => new Date(t).getTime();
  const ds = (opts || {}).day ? sdDayStartMs(opts.day) : null, de = ds == null ? null : ds + 24 * 3600e3;
  const inDay = ds != null && lines.some(l => l.pts.some(p => p[1] != null && ms(p[0]) >= ds && ms(p[0]) <= de));
  // Scroll mode (曲线汇总, user 2026-10-18「20:00后的也增加，连续24小时。可左右
  // 滑动看到过去的曲线走势」): every hour at a fixed width, from the first
  // reading (at most ``back`` days before) to the day's end; the caller puts it
  // in a horizontal scroller that opens on the day.
  // A day not begun (D+1, user 2026-10-18「明日视角的横坐标时间为什么停留在18:00？」)
  // scrolls too: its readings all lie before it, and the axis still runs on
  // to the end of that day.
  const sc = ds != null && (opts || {}).scroll ? opts.scroll : null;
  const first = Math.min(...lines.flatMap(l => l.pts).filter(p => p[1] != null && isFinite(ms(p[0]))).map(p => ms(p[0])));
  const ws = !(inDay || sc) ? null : sc ? Math.max(ds - (sc.back || 3) * 24 * 3600e3, Math.floor(first / 3600e3) * 3600e3) : ds, we = de;
  if(inDay || sc){
    const clip = pts => {
      const v = pts.filter(p => p[1] != null && isFinite(ms(p[0]))).sort((a, b) => ms(a[0]) - ms(b[0]));
      const before = v.filter(p => ms(p[0]) < ws).pop();
      return (before ? [[new Date(ws).toISOString(), ...before.slice(1)]] : []).concat(v.filter(p => ms(p[0]) >= ws && ms(p[0]) <= we));
    };
    lines = lines.map(l => ({...l, pts: clip(l.pts), marks: (l.marks || []).filter(m => ms(m[0]) >= ws && ms(m[0]) <= we)}));
    if(band) band = clip(band);
  }
  const all = lines.flatMap(l => l.pts).concat((band || []).flatMap(b => [[b[0], b[1]], [b[0], b[2]]]))
    .filter(p => p[1] != null && isFinite(p[1]) && isFinite(new Date(p[0]).getTime()));
  if(all.length < 2) return "";
  const evs = (opts || {}).events || [];
  const L = 34, R = 8, Hh = (opts || {}).h || 120, T = evs.length ? 18 : 6, B = 18;
  const W = sc ? Math.round(L + R + (we - ws) / 3600e3 * (sc.pph || 38)) : (opts || {}).w || 480;
  const ts = all.map(p => new Date(p[0]).getTime()), t0 = inDay || sc ? ws : Math.min(...ts), t1 = inDay || sc ? we : Math.max(...ts);
  // A gridline every 0.5 °C, or every 1 °F where the market's ladder is in
  // °F (user 2026-10-18「曲线纵坐标0.5度一个刻度。华氏1f为一个刻度」); values
  // stay in °C, the °F lines sit at their °C equivalents.
  const F = (opts || {}).unit === "F", toF = c => c * 9 / 5 + 32, toC = f => (f - 32) * 5 / 9;
  let lo = Math.min(...all.map(p => p[1])), hi = Math.max(...all.map(p => p[1]));
  const grid = [];
  if(F){ for(let f = Math.floor(toF(lo)), top = Math.max(Math.ceil(toF(hi)), Math.floor(toF(lo)) + 1); f <= top; f++) grid.push([toC(f), `${f}°F`]); }
  else { for(let c = Math.floor(lo * 2) / 2, top = Math.max(Math.ceil(hi * 2) / 2, Math.floor(lo * 2) / 2 + 0.5); c <= top + 1e-9; c += 0.5) grid.push([c, `${c.toFixed(1)}°`]); }
  lo = grid[0][0]; hi = grid[grid.length - 1][0];
  // The x scale as knots [x, t]: even across the span, or -- a day chart --
  // the afternoon widened (user 2026-10-18「放大当天」→「下午段拉宽」): 00–12 h
  // a quarter, 12–20 h two-thirds, 20–24 h the rest.
  const pw = W - L - R;
  // 12–24 h, not 12–20 h (user 2026-10-18「6卡片的时间也不要固定为20:00」).
  const knots = inDay && !sc ? [[L, ds], [L + 0.22 * pw, ds + 12 * 3600e3], [W - R, de]]
    : [[L, t0], [W - R, t1 > t0 ? t1 : t0 + 1]];
  const X = t => {
    const v = new Date(t).getTime();
    if(!(t1 > t0)) return L + pw / 2;
    let i = 0; while(i < knots.length - 2 && v > knots[i + 1][1]) i++;
    const [xa, ta] = knots[i], [xb, tb] = knots[i + 1];
    return xa + (xb - xa) * (v - ta) / (tb - ta);
  };
  const Y = v => T + (Hh - T - B) * (1 - (v - lo) / (hi - lo));
  const withDay = t1 - t0 > 20 * 3600e3;
  let g = "";
  // Every gridline drawn; labels thinned to every 2nd / 5th when they would touch.
  const gap = (Hh - T - B) / Math.max(1, grid.length - 1), every = gap >= 10 ? 1 : gap * 2 >= 10 ? 2 : 5;
  grid.forEach(([v, label], i) => {
    g += `<line x1="${L}" x2="${W - R}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}" stroke="var(--line)"/>`;
    if(i % every === 0 && !((opts || {}).axis || []).some(r => [r.lo_c, r.hi_c].some(e => e != null && Math.abs(e - v) < 1e-6)))
      g += `<text x="${L - 4}" y="${(Y(v) + 3).toFixed(1)}" font-size="9" text-anchor="end" fill="var(--muted)">${label}</text>`;
  });
  // The market's bucket edges in bold, each bucket's name at the right edge
  // between them: crossing 23.5 is 24°C, below it 23°C.  °F ladders sit at
  // their °C equivalents, labelled in °F.
  const ladder = ((opts || {}).axis || []).filter(r => r.bucket);
  const edges = [...new Set(ladder.flatMap(r => [r.lo_c, r.hi_c]).filter(v => v != null && isFinite(v)).map(v => Math.round(v * 1e4) / 1e4))]
    .filter(v => v > lo - 1e-9 && v < hi + 1e-9);
  const edgeLabel = v => F ? `${sdN(toF(v), 1)}°F` : `${sdN(v, 1)}°`;
  edges.forEach(v => {
    g += `<line x1="${L}" x2="${W - R}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}" stroke="var(--text)" stroke-width="1.1" opacity=".38"/>`
      + `<text x="${L - 4}" y="${(Y(v) + 3).toFixed(1)}" font-size="9" font-weight="800" text-anchor="end" fill="var(--text)">${edgeLabel(v)}</text>`;
  });
  const names = ladder.map(r => {
    const a = r.lo_c == null ? lo : Math.max(lo, r.lo_c), b = r.hi_c == null ? hi : Math.min(hi, r.hi_c);
    return b - a > 1e-9 ? [(a + b) / 2, String(r.bucket).replace(/ or (below|higher)/, m => m.includes("below") ? "↓" : "↑")] : null;
  }).filter(Boolean);
  const nameAt = x => names.filter(([v]) => Y(v) > T + 4 && Y(v) < Hh - B - 2).map(([v, n]) =>
    `<text x="${x}" y="${(Y(v) + 3).toFixed(1)}" font-size="8.5" font-weight="700" text-anchor="end" fill="var(--muted)" opacity=".75">${sdEsc(n)}</text>`).join("");
  g += nameAt((W - R - 3).toFixed(1));
  // Scrolled away from the left edge, the scale is repeated at each midnight.
  const yAgain = x => grid.map(([v, label], i) => i % every || edges.some(e => Math.abs(e - v) < 1e-6) ? "" : `<text x="${(x + 3).toFixed(1)}" y="${(Y(v) - 2).toFixed(1)}" font-size="8.5" fill="var(--muted)" opacity=".8">${label}</text>`).join("")
    + edges.map(v => `<text x="${(x + 3).toFixed(1)}" y="${(Y(v) - 2).toFixed(1)}" font-size="8.5" font-weight="800" fill="var(--text)" opacity=".85">${edgeLabel(v)}</text>`).join("");
  // Ticks on whole local hours (user 2026-10-18「曲线横坐标按照整点来」), every
  // 1/2/3/4/6/12/24 h -- the smallest step that leaves each label room; a
  // tick at local midnight reads the date.  Quarter-hour candidates so
  // half-hour zones (Kolkata) land on their own whole hours too.
  const parts = sdLocalParts(), tick = [];
  const perHour = inDay && !sc ? 0.78 * pw / 12 : pw / ((t1 - t0) / 3600e3);
  if(parts && sc){
    // Every hour, a faint rule each; midnight reads the date over a firmer rule.
    for(let t = Math.ceil(ws / 900e3) * 900e3; t <= we; t += 900e3){
      const p = parts(t);
      if(p.minute !== 0) continue;
      const x = X(t);
      g += `<line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="${T}" y2="${Hh - B}" stroke="var(--line)" opacity="${p.hour === 0 ? 1 : .45}"${p.hour === 0 ? ' stroke-width="1.5"' : ""}/>`;
      if(p.hour === 0 && x > L + 30 && t < we - 3600e3) g += yAgain(x) + nameAt((x - 4).toFixed(1));
      if(t < we) tick.push([t, p, false]);       // the closing midnight's label would sit on 23:00
    }
  }
  else if(parts && inDay){
    // The day: every 6 h, and each whole hour from 12:00 on (hour-only labels
    // where "HH:00" would not fit).
    for(let t = ds; t <= de - 1; t += 3600e3){
      const p = parts(t);
      if(p.minute !== 0) continue;
      const pm = p.hour >= 12;
      if(pm || p.hour % 6 === 0) tick.push([t, p, pm && perHour < 28]);
    }
  }
  else if(parts && t1 > t0){
    const room = Math.max(2, Math.floor((W - L - R) / 40));
    const step = [1, 2, 3, 4, 6, 12, 24, 48].find(h => (t1 - t0) / 3600e3 / h <= room) || 48;
    for(let t = Math.ceil(t0 / 900e3) * 900e3; t <= t1; t += 900e3){
      const p = parts(t);
      if(p.minute === 0 && (p.hour % Math.min(step, 24)) === 0 && (step < 48 || p.day % 2 === 0)) tick.push([t, p]);
    }
  }
  if(inDay && !sc) g += `<rect x="${X(ds + 12 * 3600e3).toFixed(1)}" y="${T}" width="${(X(de) - X(ds + 12 * 3600e3)).toFixed(1)}" height="${Hh - T - B}" fill="var(--text)" opacity=".035"/>`;
  tick.forEach(([t, p, short]) => {
    const x = X(t);
    g += (inDay && !sc && p.hour >= 12 ? `<line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="${T}" y2="${Hh - B}" stroke="var(--line)" opacity=".7"/>` : "")
      + `<line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="${Hh - B}" y2="${Hh - B + 3}" stroke="var(--muted)"/>`
      + `<text x="${x.toFixed(1)}" y="${Hh - 4}" font-size="${short ? 8.5 : 9}" text-anchor="${x < L + 14 ? "start" : x > W - R - 14 ? "end" : "middle"}" fill="var(--muted)"${p.hour === 0 && (!inDay || sc) ? ' font-weight="700"' : ""}>${p.hour === 0 && (!inDay || sc) ? `${p.month}-${p.dd}` : short ? String(p.hour) : `${String(p.hour).padStart(2, "0")}:00`}</text>`;
  });
  if(band && band.length > 1)
    g += `<polygon points="${band.map(b => `${X(b[0]).toFixed(1)},${Y(b[2]).toFixed(1)}`).concat(band.slice().reverse().map(b => `${X(b[0]).toFixed(1)},${Y(b[1]).toFixed(1)}`)).join(" ")}" fill="${color}" opacity="${(opts || {}).bandOpacity || .15}"/>`;
  // Why a curve moved (user 2026-10-18「曲线上增加曲线变化原因，比如模型run更新等」):
  // events are vertical rules with a label, marks are hoverable dots.
  // Events: a numbered tag in the lane above the plot and a faint rule down
  // through it; the caller lists what each number was.
  evs.forEach(([at, label, c, n]) => {
    const t = new Date(at).getTime();
    if(!(t >= t0 && t <= t1)) return;
    const x = X(at).toFixed(1);
    g += `<line x1="${x}" x2="${x}" y1="${T}" y2="${Hh - B}" stroke="${c || "var(--muted)"}" stroke-dasharray="2 3" opacity=".55"/>`
      + `<g style="cursor:help"><circle cx="${x}" cy="8" r="6.5" fill="${c || "var(--muted)"}"/>`
      + `<text x="${x}" y="11" font-size="8.5" font-weight="700" text-anchor="middle" fill="#fff">${n}</text></g>`;
  });
  lines.forEach(l => {
    const pts = l.pts.filter(p => p[1] != null && isFinite(p[1]));
    if(pts.length > 1) g += `<polyline points="${pts.map(p => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(" ")}" fill="none" stroke="${l.stroke}" stroke-width="${l.width || 1.5}"${l.dash ? ' stroke-dasharray="3 3"' : ""}${l.opacity != null ? ` opacity="${l.opacity}" stroke-linecap="round" stroke-linejoin="round"` : ""}/>`;
    (l.marks || []).filter(m => m[1] != null && isFinite(m[1]) && m[2]).forEach(([at, v, text]) =>
      g += `<circle cx="${X(at).toFixed(1)}" cy="${Y(v).toFixed(1)}" r="3" fill="var(--card)" stroke="${l.stroke}" stroke-width="1.5" style="cursor:help"/>`);
  });
  // What the hover reads (user 2026-10-18「鼠标放上去的时候可以看到该时间节点各个
  // 曲线的明细对比」): each labelled line's points, the plot's frame.
  const hover = {t0, t1, W, H: Hh, L, R, T, B, d: withDay ? 1 : 0, k: knots, f: F ? 1 : 0,
    e: evs.map(([at, label, c, n]) => [new Date(at).getTime(), label, c, n]), s: lines.filter(l => l.label).map(l => ({n: l.label, c: l.stroke,
    p: l.pts.filter(p => p[1] != null && isFinite(p[1])).map(p => [new Date(p[0]).getTime(), Math.round(p[1] * 100) / 100])
      .sort((a, b) => a[0] - b[0]),
    m: (l.marks || []).filter(m => m[2] && m[1] != null && new Date(m[0]).getTime() >= t0 && new Date(m[0]).getTime() <= t1)
      .map(m => [new Date(m[0]).getTime(), String(m[2])])}))};
  // Where "now" falls, for the scroller to open on.
  const now = Date.now(), xNow = sc && now > t0 && now < t1 ? X(now) : null;
  if(xNow != null) g += `<line x1="${xNow.toFixed(1)}" x2="${xNow.toFixed(1)}" y1="${T}" y2="${Hh - B}" stroke="var(--accent)" stroke-dasharray="4 3" opacity=".6"/><text x="${(xNow + 3).toFixed(1)}" y="${T + 9}" font-size="9" fill="var(--accent)">此刻</text>`;
  return `<svg class="sd-svg sd-tt${sc ? " sd-tt-scroll" : ""}" viewBox="0 0 ${W} ${Hh}"${sc ? ` width="${W}" height="${Hh}"` : ""}${xNow != null ? ` data-xnow="${xNow.toFixed(0)}"` : ""} preserveAspectRatio="xMinYMin meet" role="img" aria-label="时间—温度走势" data-tt="${sdEsc(JSON.stringify(hover))}">${g}<line class="sd-tt-x" x1="0" x2="0" y1="${T}" y2="${Hh - B}" visibility="hidden"/></svg>`;
}
// One hover for every time—temperature chart: a vertical rule at the pointer
// and each line's value there (the last point at or before that moment --
// every series is a sequence of decisions, each standing until the next).
function sdTTHover(e){
  const svg = e.target && e.target.closest ? e.target.closest("svg[data-tt]") : null;
  let tip = document.getElementById("sd-tt-tip");
  if(!svg){ if(tip) tip.hidden = true; document.querySelectorAll(".sd-tt-x").forEach(l => l.setAttribute("visibility", "hidden")); return; }
  let D; try{ D = JSON.parse(svg.dataset.tt); }catch(err){ return; }
  const box = svg.getBoundingClientRect(), x = (e.clientX - box.left) * D.W / box.width;
  if(x < D.L || x > D.W - D.R){ if(tip) tip.hidden = true; return; }
  // Back from x to time along the chart's own knots.
  const K = D.k || [[D.L, D.t0], [D.W - D.R, D.t1]];
  let i = 0; while(i < K.length - 2 && x > K[i + 1][0]) i++;
  const t = K[i][1] + (K[i + 1][1] - K[i][1]) * (x - K[i][0]) / (K[i + 1][0] - K[i][0]);
  const xOf = ts => { let j = 0; while(j < K.length - 2 && ts > K[j + 1][1]) j++; return K[j][0] + (K[j + 1][0] - K[j][0]) * (ts - K[j][1]) / (K[j + 1][1] - K[j][1]); };
  const rows = D.s.map(s => { let v = null;
    if(D.i && s.hold){ for(const [ts, y] of s.p){ if(ts <= t) v = t - ts <= s.hold ? y : null; else break; } }
    else if(D.i){ const P = s.p; for(let j = 0; j < P.length; j++){ if(P[j][0] >= t){ v = P[j][0] === t ? P[j][1] : j ? P[j - 1][1] + (P[j][1] - P[j - 1][1]) * (t - P[j - 1][0]) / (P[j][0] - P[j - 1][0]) : null; break; } } }
    else for(const [ts, y] of s.p){ if(ts <= t) v = y; else break; }
    return [s, v]; }).filter(([, v]) => v != null);
  const rule = svg.querySelector(".sd-tt-x");
  document.querySelectorAll(".sd-tt-x").forEach(l => { if(l !== rule) l.setAttribute("visibility", "hidden"); });
  if(rule){ rule.setAttribute("x1", x); rule.setAttribute("x2", x); rule.setAttribute("visibility", "visible"); }
  if(!tip){ tip = document.createElement("div"); tip.id = "sd-tt-tip"; tip.className = "sd-tt-tip"; document.body.appendChild(tip); }
  const at = D.u === "h" ? `${String(Math.floor(t)).padStart(2, "0")}:${String(Math.floor((t % 1) * 60)).padStart(2, "0")}（当地）` : sdLocal(new Date(t).toISOString(), true);
  tip.innerHTML = `<div class="sd-tt-at">${sdEsc(at)}</div>` + (rows.length ? rows.sort((a, b) => b[1] - a[1]).map(([s, v]) =>
    `<div><i style="background:${s.c}"></i>${sdEsc(s.n)}<b>${D.f ? `${(v * 9 / 5 + 32).toFixed(s.dg != null ? s.dg : 1)}°F` : `${v.toFixed(s.dg != null ? s.dg : 2)}°C`}</b></div>`).join("") : `<div class="muted">此刻之前还没有读数</div>`);
  // On a numbered bucket change (within 6 px of its rule): what changed and why.
  const near = (D.e || []).filter(([ts]) => Math.abs(xOf(ts) - x) <= 6);
  if(near.length) tip.innerHTML += near.map(([, label, c, n]) => `<p class="sd-tt-ev"><b style="background:${c}">${n}</b>${sdEsc(label)}</p>`).join("");
  // On a dot (a bucket change, a run that moved F's median) where no numbered
  // moment already says it: the dot's own note, in this one box -- the dots
  // carry no native tooltip of their own (user 2026-10-18「悬浮双文字说明有
  // 折叠，去掉前面这层」).
  else {
    const dots = D.s.flatMap(s => (s.m || []).filter(([ts]) => Math.abs(xOf(ts) - x) <= 6).map(([, text]) => [s, text]));
    if(dots.length) tip.innerHTML += dots.map(([s, text]) => `<p class="sd-tt-ev"><i style="background:${s.c}"></i>${sdEsc(text).replace(/\n/g, "<br>")}</p>`).join("");
  }
  tip.hidden = false;
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = Math.min(window.innerWidth - w - 8, e.clientX + 14) + "px";
  tip.style.top = Math.max(8, Math.min(window.innerHeight - h - 8, e.clientY - h / 2)) + "px";
}
// The MOS chart's points open their hour's detail under the chart; a second
// click on the same point closes it.
if(typeof window !== "undefined" && !window.__sdCxClick){
  window.__sdCxClick = true;
  document.addEventListener("click", e => {
    const g = e.target.closest && e.target.closest(".sd-cx-pt");
    if(!g) return;
    const plot = g.closest(".sd-cx-plot"), box = plot && plot.querySelector(".sd-cx-detail");
    if(!box) return;
    const was = g.classList.contains("on");
    plot.querySelectorAll(".sd-cx-pt.on").forEach(x => x.classList.remove("on"));
    if(was){ box.classList.add("muted"); box.textContent = "点曲线上的点，看那一小时的明细"; return; }
    g.classList.add("on"); box.classList.remove("muted"); box.innerHTML = g.getAttribute("data-cx-detail");
    // The clicked hour's own what-if, if one was made from it.
    const own = plot.querySelector(`.sd-cx-past[data-cx-anchor="${g.getAttribute("data-cx-hour")}"]`);
    if(own) plot.querySelectorAll(".sd-cx-past").forEach(x => { x.style.display = x === own ? "" : "none"; });
  });
}
if(typeof window !== "undefined" && !window.__sdTTHover){ window.__sdTTHover = true; document.addEventListener("mousemove", sdTTHover, {passive: true}); }
// The member-trajectory Bayes estimate (user 2026-10-16 「在站点看板里：前端增加贝叶斯
// 更新的温度预估显示」): member_bayes_readings, every ten minutes beside D0 --
// read, never computed here.  Each native member weighted by how well its step
// series matched the last six hours of reports; display only, unverified.
const SD_MB_STATE = {not_computed: "还没算", no_trajectories: "还没有成员轨迹（10-16 起采集）", no_ladder: "还没有梯子", error: "计算出错"};
// One layout for the three estimate cards in a row -- 确定性预报, 成员轨迹贝叶斯,
// D0 (user 2026-10-17 「卡片内部的风格和设计排版保持一致，突出重点内容」): a title
// row (name, tag, freshness), the card's estimate of the day's maximum as the
// big number with its mode bucket, the same two comparisons on every card
// (against the served belief and the market), then the card's own detail, its
// trend and one muted footnote.
function sdBeliefOf(day){
  const S = day.stages || {};
  const stage = [day.head_stage, "P1", "P0"].find(k => k && ((S[k] || {}).stats || {}).mean_c != null);
  return stage ? {stage, mean: S[stage].stats.mean_c} : null;
}
function sdModelCard(o){
  const cmp = (o.cmp || []).filter(c => c && c[1] != null && isFinite(c[1])).map(([label, d, tip]) =>
    `<span class="sd-mc-cmp ${d > 0.05 ? "up" : d < -0.05 ? "down" : "flat"}" title="${sdEsc(tip || "")}">${label} <b>${sdTempSg(d, o.dg != null ? o.dg : 2)}</b></span>`).join("");
  const head = `<div class="sd-mc-h"><span class="sd-mc-t">${o.title}</span>${o.tag ? `<span class="sd-mc-tag">${o.tag}</span>` : ""}${o.fresh || ""}</div>${o.corner || ""}`;
  const extraCls = o.cls ? ` ${o.cls}` : "";
  if(o.empty != null) return `<div class="sd-evidence-card sd-det-card sd-mc${extraCls}" style="--c:${o.color || "var(--muted)"}">${head}<div class="muted sd-sub" title="${sdEsc(o.emptyTip || "")}">${sdEsc(o.empty)}</div>${o.trend || ""}</div>`;
  return `<div class="sd-evidence-card sd-det-card sd-mc${extraCls}" style="--c:${o.color}">${head}`
    + `<div class="sd-mc-main" title="${sdEsc(o.valueTip || "")}"><b class="sd-mc-v">${o.value}</b>${o.mode ? `<span class="sd-mc-mode">${o.modeLabel || "众数"} <b>${sdEsc(o.mode)}</b>${o.modeP != null ? ` ${sdPc(o.modeP, o.modePDec != null ? o.modePDec : 1)}` : ""}</span>` : ""}</div>`
    + `<div class="sd-mc-cmps">${cmp}</div>`
    + `<div class="sd-mc-sub">${o.sub || ""}</div>`
    + (o.trend ? `<div class="sd-mc-trend">${o.trend}</div>` : "")
    + (o.body || "") + (o.body2 || "")
    + (o.foot ? `<div class="muted sd-sub sd-mc-foot" title="${sdEsc(o.foot)}">${o.foot}</div>` : "") + `</div>`;
}
// The production chain's cards (sdChain): the same parts, every slot present
// even when empty, so the chain's subgrid lines them up across the cards.
function sdChainCard(o){
  if(o.empty != null) return sdModelCard(o);
  const extraCls = o.cls ? ` ${o.cls}` : "";
  const cmp = (o.cmp || []).filter(c => c && c[1] != null && isFinite(c[1])).map(([label, d, tip]) =>
    `<span class="sd-mc-cmp ${d > 0.05 ? "up" : d < -0.05 ? "down" : "flat"}" title="${sdEsc(tip || "")}">${label} <b>${sdTempSg(d, o.dg != null ? o.dg : 2)}</b></span>`).join("");
  return `<div class="sd-evidence-card sd-det-card sd-mc sd-mc-slots${extraCls}" style="--c:${o.color}">`
    + `<div class="sd-slot"><div class="sd-mc-h"><span class="sd-mc-t">${o.title}</span>${o.tag ? `<span class="sd-mc-tag">${o.tag}</span>` : ""}${o.fresh || ""}</div>${o.corner || ""}</div>`
    + `<div class="sd-mc-main sd-slot" title="${sdEsc(o.valueTip || "")}"><b class="sd-mc-v">${o.value}</b>${o.mode ? `<span class="sd-mc-mode">${o.modeLabel || "众数"} <b>${sdEsc(o.mode)}</b>${o.modeP != null ? ` ${sdPc(o.modeP, o.modePDec != null ? o.modePDec : 1)}` : ""}</span>` : ""}</div>`
    + `<div class="sd-mc-cmps sd-slot">${cmp}</div>`
    + `<div class="sd-mc-sub sd-slot">${o.sub || ""}</div>`
    + `<div class="sd-slot">${o.trend || ""}</div>`
    + `<div class="sd-slot">${o.body || ""}</div>`
    + `<div class="sd-slot">${o.body2 || ""}</div>`
    + `<div class="muted sd-sub sd-mc-foot sd-slot">${o.foot || ""}</div></div>`;
}
const SD_MB_SYS = {ECMWF_IFS_ENS_OPEN_PF50: "IFS", ECMWF_AIFS_ENS_GLOBAL: "AIFS", DWD_ICON_GLOBAL_EPS: "ICON",
                   NOAA_GEFS_05: "GEFS", ECCC_GEM_GLOBAL_ENS: "GEM", NOAA_AIGEFS_OPS_025: "AIGEFS",
                   GOOGLE_WN3: "WN3", GOOGLE_WN3_0P05_STAT_MEAN: "WN3"};
function sdMemberBayes(day){
  const M = day.member_bayes;
  if(!M) return "";
  const title = "成员轨迹贝叶斯";
  if(M.state !== "ok") return sdModelCard({title, tag: "只读 · 未验证", empty: SD_MB_STATE[M.state] || M.state, emptyTip: M.reason});
  const P = M.posterior || {}, Q = M.prior || {}, B = M.belief || {}, X = M.belief_x_members || {};
  const tip = `每个原生集合成员按最近 6 小时报文与自身逐步轨迹的吻合度加权（τ ${sdTempDiff(M.tau_c, 1, day)}，已扣 P0 系统偏差），`
    + `成员当天最高＝max(已测最高, 之后各步最高)；按 P0 系统权重合成。先验＝成员等权。`
    + `\n${M.belief_stage || "—"}×成员＝当前服务信念乘以「加权/等权」似然比。`
    + `\n比对报文 ${M.reports_in_window ?? 0} 条（最近 ${sdLocal(M.latest_report_utc, true) || "—"}）；算于 ${sdLocal(M.as_of_utc, true)}。`
    + `\n只显示，不进任何层；预登记 docs/research/member_trajectory_bayes_update_20261016，满 30 个事件日后严格前推检验。`;
  const shift = P.mean_c != null && Q.mean_c != null ? P.mean_c - Q.mean_c : null;
  const chips = (M.systems || []).map(s => `<div class="sd-det" title="${sdEsc(`${s.system}\n起报 ${String(s.run_init_utc).slice(5, 16).replace("T", " ")}Z；成员 ${s.members}，有效成员 ${s.ess}\n偏差 ${sdTempSg(s.bias_c, 2, day)}${s.bias_from_p0 ? "（P0 同一轮）" : "（P0 用的不是这一轮，未扣）"}\n比对报文 ${s.reports_compared}${s.best_rmse_c == null ? "" : `，最吻合成员误差 ${sdTempDiff(s.best_rmse_c, 2, day)}`}\n池权重 ${sdPc(s.pool_weight, 0)}${s.value_kind === "t2m_period_max" ? "\n时段最高（mx2t）" : ""}`)}">`
    + `<div class="sd-det-h"><span>${sdEsc(SD_MB_SYS[s.system] || s.system)}</span><span>${String(s.run_init_utc).slice(11, 13)}Z</span></div>`
    + `<b>${sdTempV(s.post_mean_c, 1, day)}</b><div class="sd-det-f"><span class="${s.post_mean_c - s.prior_mean_c > 0.05 ? "up" : s.post_mean_c - s.prior_mean_c < -0.05 ? "down" : "flat"}">${sdTempDiffV(s.post_mean_c - s.prior_mean_c, 1, day)}</span><span>有效 ${sdN(s.ess, 0)}/${s.members}</span></div></div>`).join("");
  const H = M.history || [];
  let trend = "";
  if(H.length > 1){
    // On the clock, not by run count (user 2026-10-18「横坐标：时间，纵坐标：温度」).
    // Emphasize the active weighted-mean curve over the faint dashed prior
    // (user 2026-12-06「成员轨迹贝叶斯：突出当前使用的模型曲线」).
    const postPts = H.map(h => [h.as_of_utc, h.post_mean_c]);
    const lastPost = [...H].reverse().find(h => h.post_mean_c != null);
    const postMark = lastPost ? [[lastPost.as_of_utc, lastPost.post_mean_c, `当前加权均值 ${sdTemp(lastPost.post_mean_c, 2, day)}`]] : [];
    const legend = `<div style="display:flex;align-items:center;gap:12px;font-size:11px;color:var(--muted);margin:2px 0 3px">`
      + `<span style="display:inline-flex;align-items:center;gap:5px;color:var(--text);font-weight:700"><i style="width:16px;height:3px;border-radius:2px;background:${SD_COL.MB};box-shadow:0 0 0 2px color-mix(in srgb,${SD_COL.MB} 22%,transparent);display:inline-block"></i>当前使用 · 加权均值</span>`
      + `<span style="display:inline-flex;align-items:center;gap:5px;opacity:.7"><i style="width:14px;height:0;border-top:1.5px dashed var(--muted);display:inline-block"></i>先验（等权）</span></div>`;
    trend = `<div class="sd-d0-trend">${legend}${sdTimeTempChart([
      {pts: H.map(h => [h.as_of_utc, h.prior_mean_c]), stroke: "var(--muted)", width: 1.2, opacity: 0.45, dash: true, label: "先验（等权）"},
      {pts: postPts, stroke: SD_COL.MB, width: 6, opacity: 0.18},
      {pts: postPts, stroke: SD_COL.MB, width: 2.8, opacity: 1, marks: postMark, label: "当前 · 加权均值"}], null, null, {day: day.event_date, ...sdAxisOpts(day)})}</div>`;
  }
  const bel = B.mean_c != null ? {stage: M.belief_stage || "信念", mean: B.mean_c} : sdBeliefOf(day);
  const mk = ((day.market || {}).stats || {}).mean_c;
  return sdModelCard({title, tag: "只读 · 未验证", color: SD_COL.MB, fresh: sdAgeSpan(M.as_of_utc, "sd-age sd-bare"),
    value: sdTemp(P.mean_c, 2, day), valueTip: tip, mode: P.mode, modeP: P.mode_p,
    cmp: [[`比 ${bel ? bel.stage : "信念"}`, bel ? P.mean_c - bel.mean : null, "加权均值减当前服务信念均值"], ["比市场", mk == null ? null : P.mean_c - mk, "加权均值减市场均值"]],
    sub: [shift == null ? "" : `<span title="加权均值减成员等权均值">比先验 ${sdTempSg(shift, 2, day)}</span>`,
          X.mode ? `<span title="当前服务信念 × 成员似然比">${sdEsc(M.belief_stage || "")}×成员 ${sdEsc(X.mode)} ${sdPc(X.mode_p, 0)}</span>` : ""].filter(Boolean).join(" · "),
    body: `<div class="sd-det-grid">${chips}</div>`, trend,
    foot: `比对报文 ${M.reports_in_window ?? 0} 条 · 算于 ${sdLocal(M.as_of_utc, true)}`});
}
// Every estimate's truth hit rate as curves placed together (user 2026-12-02:
// 「曲线汇总里的真值命中率用曲线表示，放在一起」; removed 收敛时间线 & 各估计均值对比).
const SD_HIT_HOURS = ["10", "12", "13", "14", "16"];
const SD_HIT_NAMES = {"P0": "P0 概率", "P1": "P1 概率", market: "市场", F: "确定性预报 F",
  member_bayes: "成员轨迹贝叶斯", MOS: "观测更新型 MOS", WRF: "WRF", best_match: "best_match"};
const SD_HIT_COL = {"P0": SD_COL.P0, "P1": SD_COL.P1, market: SD_COL.MKT, F: SD_COL.DET,
  member_bayes: SD_COL.MB, MOS: SD_COL.MOS, WRF: SD_COL.WRF, best_match: SD_COL.BM};
function sdCurvesModelSection(){
  return `<div id="sd-model-curves-slot" class="muted">正在等待当前站点数据加载…</div>`;
}
function sdRenderModelCurves(){
  const slot = document.getElementById("sd-model-curves-slot");
  if(!slot) return;
  const st = (SD.data && SD.data.station_id) ? SD.data.station_id : (SD.station || "");
  slot.innerHTML = `<section class="sd-box sd-box-curves"><div class="sd-box-h">曲线汇总 · ${sdEsc(st)} <small>真值命中率曲线 · 首次预报 vs 实测</small></div>${sdHitStrip()}${sdFirstChart()}</section>`;
}
function sdHitScopeSwitch(scope){
  SD.hitScope = scope === "fleet" ? "fleet" : "station";
  document.querySelectorAll("#sd-body .sd-hit-wrap, #sd-model-curves-slot .sd-hit-wrap").forEach(el => {
    const html = sdHitStrip();
    if(html) el.outerHTML = html;
  });
}
function sdHitStrip(){
  const H = (SD.data || {}).estimate_hit;
  if(!H || !H.fleet) return "";
  const scope = SD.hitScope === "fleet" ? "fleet" : "station";
  const src = scope === "fleet" ? (H.fleet || {}) : (H.station || {});
  const hours = [...new Set([...SD_HIT_HOURS, ...Object.keys(src).filter(k => /^\d+$/.test(k))])].sort((a, b) => Number(a) - Number(b));
  const methods = (H.methods || []).filter(m => m !== "D0" && hours.some(h => ((src[h] || {})[m] || {}).n > 0));
  const pc = x => x && x.n ? Math.round(100 * x.hits / x.n) + "%" : "—";
  const rate = x => x && x.n ? x.hits / x.n : null;
  const w = 1000, ht = 230, pl = 38, pr = 18, pt = 12, pb = 26;
  const X = i => hours.length > 1 ? pl + i * (w - pl - pr) / (hours.length - 1) : (pl + w - pr) / 2;
  const Y = p => pt + (1 - p) * (ht - pt - pb);
  const grid = [0, .25, .5, .75, 1].map(p =>
    `<line x1="${pl}" x2="${w - pr}" y1="${Y(p)}" y2="${Y(p)}" stroke="var(--line)"${p === 0.5 ? ' stroke-dasharray="3 3"' : ""}/>`
    + `<text x="${pl - 6}" y="${Y(p) + 4}" text-anchor="end" font-size="10" fill="var(--muted)">${Math.round(100 * p)}%</text>`).join("")
    + hours.map((h, i) =>
      `<line x1="${X(i)}" x2="${X(i)}" y1="${pt}" y2="${ht - pb}" stroke="var(--line)" opacity=".45"/>`
      + `<text x="${X(i)}" y="${ht - 7}" text-anchor="middle" font-size="11" fill="var(--muted)">${String(h).padStart(2, "0")}:00</text>`).join("");
  const kOf = m => m.replace(/[^A-Za-z0-9]/g, "_");
  const css = methods.map(m => { const k = kOf(m); return `.sd-hit-chart.hth-${k} .ht-${k}{display:none}.sd-hit-chart.hth-${k} [data-ht="${k}"]{opacity:.38;text-decoration:line-through}`; }).join("");
  const series = methods.map(m => {
    const c = SD_HIT_COL[m] || "var(--muted)", k = kOf(m);
    const pts = hours.map((h, i) => ({h, i, x: (src[h] || {})[m], r: rate((src[h] || {})[m])})).filter(p => p.r != null);
    const poly = pts.length > 1 ? `<polyline fill="none" stroke="${c}" stroke-width="2.1" stroke-linejoin="round" stroke-linecap="round" points="${pts.map(p => `${X(p.i).toFixed(1)},${Y(p.r).toFixed(1)}`).join(" ")}"/>` : "";
    const dots = pts.map(p => `<circle cx="${X(p.i).toFixed(1)}" cy="${Y(p.r).toFixed(1)}" r="3.6" fill="${c}" stroke="var(--card,#fff)" stroke-width="1.2"><title>${sdEsc(`${SD_HIT_NAMES[m] || m} · 当地 ${p.h}:00：${Math.round(100 * p.r)}%（${p.x.hits}/${p.x.n}）`)}</title></circle>`).join("");
    return `<g class="ht-${k}">${poly}${dots}</g>`;
  }).join("");
  const chips = methods.map(m => {
    const k = kOf(m), c = SD_HIT_COL[m] || "var(--muted)";
    const last = [...hours].reverse().map(h => (src[h] || {})[m]).find(x => x && x.n > 0);
    const nMax = Math.max(0, ...hours.map(h => ((src[h] || {})[m] || {}).n || 0));
    const tip = `${SD_HIT_NAMES[m] || m}（${scope === "fleet" ? "全部站" : SD.station}，最多 ${nMax} 站日）\n`
      + hours.map(h => { const x = (src[h] || {})[m]; return `${h}:00 ${x && x.n ? `${Math.round(100 * x.hits / x.n)}% (${x.hits}/${x.n})` : "—"}`; }).join(" · ")
      + "\n点击显示 / 隐藏";
    return `<span class="sd-hit-key" data-ht="${k}" onclick="this.closest('.sd-hit-chart').classList.toggle('hth-${k}')" title="${sdEsc(tip)}"><i style="background:${c}"></i>${sdEsc(SD_HIT_NAMES[m] || m)} <b class="mono">${pc(last)}</b></span>`;
  }).join("");
  const T = H.taf || {}, TO = scope === "fleet" ? (T.fleet || {}) : ((T.stations || {})[SD.station] || {});
  const tf = TO.first || {}, tu = TO.update || {};
  const tafBadge = (tf.n || tu.n)
    ? `<span class="sd-hit-taf" title="${sdEsc(`TAF TX（${scope === "fleet" ? "全部站" : SD.station}）：首次 ${tf.hits || 0}/${tf.n || 0}，13点前更新 ${tu.hits || 0}/${tu.n || 0}`)}"><i style="background:${SD_COL.TX}"></i>TAF TX 首次 <b class="mono">${pc(tf)}</b> · 更新 <b class="mono">${pc(tu)}</b></span>`
    : "";
  const scopeBtns = `<span class="sd-hit-sw"><button type="button" class="${scope === "station" ? "on" : ""}" onclick="sdHitScopeSwitch('station')">本站 ${sdEsc(SD.station)}</button><button type="button" class="${scope === "fleet" ? "on" : ""}" onclick="sdHitScopeSwitch('fleet')">全部站</button></span>`;
  const emptyMsg = !methods.length ? `<div class="muted sd-sub" style="padding:12px 0">暂无已结算站日的命中率数据。</div>` : "";
  return `<div class="card sd-hit-wrap sd-hit-chart" style="margin:4px 0 10px"><style>${css}</style>
    <div class="sd-hit-h"><span>真值命中率 · ${scope === "fleet" ? "全部站" : sdEsc(SD.station)} <small>事件日当地各整点指向档＝实测档 · ${H.days || 0} 个事件日（${sdEsc(H.since || "")} 起）· 点击图例开关</small></span>${scopeBtns}</div>
    ${emptyMsg || `<svg viewBox="0 0 ${w} ${ht}" style="width:100%;height:auto">${grid}${series}</svg>`}
    <div class="sd-hit-keys">${chips}${tafBadge}</div></div>`;
}
// Each estimate's first forecast of the day against the truth, the last 30 days (user
// 2026-10-22 「增加首次预报和真值的曲线对比（近30天）」): first_forecast_readings keeps,
// per station-day, the first number every method gave (however early) as °C; the truth
// as squares, one line per method, the legend toggles a line and carries its error.
const SD_FF_ON = new Set(["P0", "P1", "market", "WRF", "best_match"]);
function sdFirstChart(){
  const F = (SD.data || {}).first_forecast;
  if(!F || !F.days) return "";
  const days = Object.keys(F.days).sort();
  if(days.length < 2) return "";
  const methods = (F.methods || []).filter(m => days.some(d => ((F.days[d].methods || {})[m])));
  const vals = days.flatMap(d => [F.days[d].truth_c, ...methods.map(m => ((F.days[d].methods || {})[m] || [])[1])]).filter(v => v != null && isFinite(v));
  if(!vals.length) return "";
  const isF = sdIsF();
  const w = 1000, ht = 260, pl = isF ? 42 : 34, pr = 10, pt = 10, pb = 24;
  const lo = Math.floor(Math.min(...vals) - 0.5), hi = Math.ceil(Math.max(...vals) + 0.5);
  const X = i => pl + i * (w - pl - pr) / (days.length - 1), Y = v => pt + (hi - v) * (ht - pt - pb) / (hi - lo);
  let grid;
  if(isF){
    const loF = Math.floor(lo * 9 / 5 + 32), hiF = Math.ceil(hi * 9 / 5 + 32);
    const stepF = Math.max(1, Math.ceil((hiF - loF) / 8));
    grid = Array.from({length: Math.floor((hiF - loF) / stepF) + 1}, (_, k) => loF + k * stepF)
      .map(f => { const vc = (f - 32) * 5 / 9; return `<line x1="${pl}" x2="${w - pr}" y1="${Y(vc)}" y2="${Y(vc)}" stroke="var(--line)"/><text x="${pl - 4}" y="${Y(vc) + 4}" text-anchor="end" font-size="10" fill="var(--muted)">${f}°F</text>`; }).join("");
  } else {
    const step = Math.max(1, Math.ceil((hi - lo) / 8));
    grid = Array.from({length: Math.floor((hi - lo) / step) + 1}, (_, k) => lo + k * step)
      .map(v => `<line x1="${pl}" x2="${w - pr}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)"/><text x="${pl - 4}" y="${Y(v) + 4}" text-anchor="end" font-size="10" fill="var(--muted)">${v}°C</text>`).join("");
  }
  const today = new Date().toISOString().slice(0, 10);
  const xl = days.map((d, i) => i % 3 && i !== days.length - 1 ? "" : `<text x="${X(i)}" y="${ht - 6}" text-anchor="middle" font-size="10" fill="var(--muted)">${d.slice(5)}</text>`).join("");
  const futureX = days.findIndex(d => F.days[d].truth_c == null && d >= today);
  const shade = futureX > 0 ? `<rect x="${X(futureX) - (w - pl - pr) / (days.length - 1) / 2}" y="${pt}" width="${w - pr - X(futureX) + (w - pl - pr) / (days.length - 1) / 2}" height="${ht - pt - pb}" fill="var(--soft)" opacity=".35"/>` : "";
  const line = m => {
    const pts = days.map((d, i) => [i, ((F.days[d].methods || {})[m] || [])[1], ((F.days[d].methods || {})[m] || [])[0], d]).filter(p => p[1] != null);
    const c = SD_HIT_COL[m] || "var(--muted)";
    return `<g class="ff-${m.replace(/[^A-Za-z0-9]/g, "_")}"><polyline fill="none" stroke="${c}" stroke-width="1.8" points="${pts.map(p => `${X(p[0])},${Y(p[1])}`).join(" ")}"/>`
      + pts.map(p => `<circle cx="${X(p[0])}" cy="${Y(p[1])}" r="2.6" fill="${c}"><title>${sdEsc(SD_HIT_NAMES[m] || m)} ${p[3]}：${sdTemp(p[1], 1)}（首次 ${sdEsc(String(p[2] || "").slice(5, 16).replace("T", " "))}Z）${F.days[p[3]].truth_c == null ? "" : ` · 实测 ${sdTemp(F.days[p[3]].truth_c, 0)} · 差 ${sdTempSg(p[1] - F.days[p[3]].truth_c, 1)}`}</title></circle>`).join("") + `</g>`;
  };
  const truth = days.map((d, i) => F.days[d].truth_c == null ? "" : `<rect x="${X(i) - 4}" y="${Y(F.days[d].truth_c) - 4}" width="8" height="8" fill="var(--text)"><title>实测 ${d} ${sdTemp(F.days[d].truth_c, 0)}</title></rect>`).join("");
  const sc = F.scores || {}, fl = F.fleet || {};
  const hideCls = methods.filter(m => !SD_FF_ON.has(m)).map(m => `ffh-${m.replace(/[^A-Za-z0-9]/g, "_")}`).join(" ");
  const css = methods.map(m => { const k = m.replace(/[^A-Za-z0-9]/g, "_"); return `.sd-ff.ffh-${k} .ff-${k}{display:none}.sd-ff.ffh-${k} [data-ff="${k}"]{opacity:.4}`; }).join("");
  const chips = methods.map(m => { const k = m.replace(/[^A-Za-z0-9]/g, "_"), x = sc[m] || {}, f = fl[m] || {};
    return `<span data-ff="${k}" onclick="this.closest('.sd-ff').classList.toggle('ffh-${k}')" style="cursor:pointer;white-space:nowrap;display:inline-flex;align-items:center;gap:5px" title="${sdEsc(`${SD_HIT_NAMES[m] || m}：首次预报减实测\n本站 ${x.n || 0} 天：平均误差 ${x.n ? sdTempDiff(x.mae_c, 2) : "—"} · 偏差 ${x.n ? sdTempSg(x.bias_c, 2) : "—"} · 同档 ${x.n ? Math.round(100 * x.hit) + "%" : "—"}\n全部站 ${f.n || 0} 站日：平均误差 ${f.n ? sdN(f.mae_c, 2) : "—"}°C · 偏差 ${f.n ? sdSg(f.bias_c, 2) : "—"}\n点击显示/隐藏`)}"><i style="width:14px;height:3px;border-radius:2px;display:inline-block;background:${SD_HIT_COL[m] || "var(--muted)"}"></i>${sdEsc(SD_HIT_NAMES[m] || m)} <b class="mono">${x.n ? sdTempDiff(x.mae_c, 2) : "—"}</b></span>`; }).join("");
  return `<div class="card sd-ff ${hideCls}" style="margin:4px 0 12px"><style>${css}</style>
    <div class="sd-hit-h">首次预报 vs 实测 <small>近 ${F.window_days || 30} 天 · 每个方法对这一天给出的第一个数 · 方块＝实测 · 灰底＝未结算 · 图例数字＝本站平均误差，点击开关</small></div>
    <svg viewBox="0 0 ${w} ${ht}" style="width:100%;height:auto">${shade}${grid}${xl}${methods.map(line).join("")}${truth}</svg>
    <div style="display:flex;flex-wrap:wrap;gap:4px 16px;font-size:12px;color:var(--muted);margin-top:4px">${chips}<span style="white-space:nowrap;display:inline-flex;align-items:center;gap:5px"><i style="width:8px;height:8px;display:inline-block;background:var(--text)"></i>实测</span></div></div>`;
}
// WRF beside the other estimates (user 2026-10-22 「在上方看板增加一个卡片」), ZUUU only:
// the same-day nowcast with measured satellite cloud leads (else the previous
// night's forecast), against the served belief and the market; its hourly T2 and
// the model-estimated-cloud arm on the clock.  Read from wrf_readings.stored;
// computed by the WRF project, never here.  Enters no layer.
function sdWrf(day){
  const W = day.wrf;
  if(!W || W.state === "no_run") return "";  // only days WRF ran for get the card
  const title = "WRF 最高温", tag = (W.runs || {}).nowcast_sat || (W.nowcast_ig_updates || []).length ? "只读 · 前向测试" : "只读 · 1 日预报";
  if(W.state !== "ok") return sdModelCard({title, tag, empty: "WRF 读数还没有"});
  const R = W.runs || {}, NC = W.nowcast || null, sat = R.nowcast_sat, ctl = R.nowcast_ctl, prev = R.fcst;
  // The headline is the WRF board's own number for this day (user 2026-11-06 「温度卡片里的wrf温度和下方wrf专区的对不上」):
  // the newest nowcast of either route (IFS+GDPS or GFS), the 1-day run before the first one and for tomorrow.
  const RT = sdWrfRoutes(W), newest = [RT.ig, RT.gfs].filter(Boolean).sort((a, b) => String(a.at).localeCompare(String(b.at))).pop();
  const pick = day.role === "ahead" ? RT.fcst : newest || RT.fcst;
  const lead = pick ? pick.v : null;
  if(lead == null) return sdModelCard({title, tag, empty: "这一天还没跑"});
  const loc = t => t ? new Intl.DateTimeFormat("en-GB", {timeZone: W.timezone, hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).format(new Date(t)) : "—";
  const satAt = NC ? loc(`${day.event_date}T${String(NC.last_sat_hour_utc).padStart(2, "0")}:00:00Z`) : null;
  const bel = sdBeliefOf(day), mk = ((day.market || {}).stats || {}).mean_c;
  const dayWord = (SD_WRF_ROLES.find(([role]) => role === day.role) || [null, "当日"])[1];
  const issues = [W.nowcast_first, ...(W.nowcast_updates || [])].filter(r => r && r.ready_utc && r.sat_c != null)
    .sort((a, b) => String(a.ready_utc).localeCompare(String(b.ready_utc)));
  // User 2026-12-06: 下方 WRF 逐小时曲线（含 0.5° 网格、峰值标注、机场实测折线与各版最高温）移入上方模型概率 WRF 卡片
  const trend = `<div class="sd-d0-trend">${sdWrfHourChart(day, dayWord, loc, {compact: true})}</div>`;
  const cell = (name, v, tip) => `<div class="sd-det" title="${sdEsc(tip)}"><div class="sd-det-h"><span>${name}</span></div><b>${sdTempV(v, 1, day)}</b></div>`;
  const body = `<div class="sd-det-grid">${[
    RT.ig ? cell("临近·IFS+GDPS", RT.ig.v, `IFS+GDPS 一路临近预报最新一版（${loc(RT.ig.at)} 出数，共 ${RT.ig.n} 版）${RT.ig.m ? `；IFS ${sdTempV(RT.ig.m.ifs, 1, day)} · GDPS ${sdTempV(RT.ig.m.gdps, 1, day)}` : ""}`) : "",
    sat ? cell("卫星实测云", NC ? NC.sat_obs_c : sat.tmax_c, `WRF 算最高温时用卫星实际拍到的云（截至 ${satAt || "—"}，之后沿用）`) : "",
    ctl ? cell("模型自估云", NC ? NC.ctl_obs_c : ctl.tmax_c, "同一个 WRF、同一份数据，云由模型自己估；对比卫星云有没有用") : "",
    prev ? cell("1 日预报", prev.tmax_c, `WRF 1 日预报，${String(prev.init_utc || "").slice(5, 13).replace("T", " ")}Z 起报，IFS 与 GDPS 两个成员的平均；每天 08:40Z 用 00Z 跑一次${prev.change_c == null ? "" : `；比上一轮 ${sdTempSg(prev.change_c, 1, day)}`}${(W.fcst_history || []).length > 1 ? `\n各轮：${W.fcst_history.slice(-4).map(x => `${String(x[0]).slice(11, 13)}Z ${sdTempV(x[1], 1, day)}`).join(" → ")}` : ""}`) : "",
    W.gfs ? cell("GFS 原始", W.gfs.tmax_c, "WRF 的输入：美国 GFS 自己的 2 m 气温，3 小时一个点") : ""].join("")}</div>`;
  const IGS = W.nowcast_ig_scores || {}, NS = W.nowcast_scores || {};
  const sc = (x, word) => `${word} ${x && x.n ? `${sdTempDiff(x.mae_c, 1, day)}（${x.n} 天）` : "积累中"}`;
  const tip = `用卫星实测云的 WRF：GFS 前一天 18Z 驱动、9 km，当地约 11 点起跑；卫星云量与云厚（葵花）放进辐射，最新一张之后沿用；已与当时机场报文最高取大。`
    + `\n只读，不进任何层；前向测试满 15 个闭日后判定。`;
  const wrfAt = pick && pick.at ? pick.at : issues.length ? issues[issues.length - 1].ready_utc : NC ? NC.ready_utc : null;
  return sdModelCard({title, tag, color: SD_COL.WRF, dg: 1, fresh: wrfAt ? sdAgeSpan(wrfAt, "sd-age sd-bare") : "",
    value: sdTemp(lead, 1, day), valueTip: tip,
    cmp: [[`比 ${bel ? bel.stage : "信念"}`, bel ? lead - bel.mean : null, "WRF 减当前服务信念均值"], ["比市场", mk == null ? null : lead - mk, "WRF 减市场均值"]],
    sub: pick && pick === RT.ig ? `临近预报·IFS+GDPS · 当地 ${loc(RT.ig.at)} 出数${W.truth_c == null ? "" : ` · 实测 ${sdTemp(W.truth_c, 0, day)}`}`
      : pick && pick === RT.gfs ? `临近预报·GFS · 用卫星实测云（${satAt || "—"}）· 当地 ${loc(RT.gfs.at)} 出数${W.truth_c == null ? "" : ` · 实测 ${sdTemp(W.truth_c, 0, day)}`}`
      : `1 日预报 · ${String(prev.init_utc || "").slice(5, 10)} ${String(prev.init_utc || "").slice(11, 13)}Z 起报${prev.change_c == null ? "" : ` · 比上一轮 ${sdTempSg(prev.change_c, 1, day)}`}${W.truth_c == null ? "" : ` · 实测 ${sdTemp(W.truth_c, 0, day)}`}`,
    body, trend,
    foot: `前向误差：${[sc(W.fcst_score, "1日"), sc(IGS.sat_obs_c, "临近IG"), sc(IGS.gfs_sat_obs_c, "临近GFS"), sc(NS.sat_obs_c, "GFS冻结")].join(" · ")}`});
}
// 观测更新型 MOS beside the other three estimates (user 2026-10-21 「把"观测更新型
// MOS"上到这个看板，一排4个卡片。对比」): the station board's composite ΔT
// (hourly_sky.composite_tmax_shift) on the same card layout -- the day-ahead
// maximum plus ΔT as the estimate, its likeliest rung, the same two
// comparisons, its hour-by-hour estimate on the clock and the parts.  Read
// only; computed by station_day_board, never here.
const SD_MOS_NAMES = {tdev: "实况温差", rad: "辐射强迫", ua: "高空逆温", rh: "湿度", dew: "露点", wind: "风场", sw: "日照", phys: "日照累计", rain: "降水", rmax: "已观测最高温", lowcloud: "低云", sunahead: "前瞻日照"};
function sdMosPoints(day){
  const X = (day.hourly_sky || {}).composite_tmax_shift;
  const base = X && (X.forecast_tmax_ref_c ?? X.forecast_tmax_d1_c);
  if(!X || X.state !== "ok" || base == null) return [];
  const t0 = sdDayStartMs(day.event_date);
  return (X.series || []).map(p => [new Date(t0 + p.hour * 3600e3).toISOString(), base + p.total_c, p.resid_sd_c]);
}
function sdMos(day){
  const X = (day.hourly_sky || {}).composite_tmax_shift;
  if(!X) return "";
  const sunGap = sdSatelliteGap((day.hourly_sky || {}).satellite || {});
  const isSeb = X.engine === "p0_seb_bayes";
  const isP0 = isSeb || X.temperature_reference_mode === "P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE";
  const base = X.forecast_tmax_ref_c ?? X.forecast_tmax_d1_c;
  const title = isSeb ? "观测更新型 MOS (SEB)" : "观测更新型 MOS";
  const curSebVer = X.version || (typeof curP1Ver === "function" ? curP1Ver() : "P1");
  const tag = isSeb ? `生产同源 · ${curSebVer}` : isP0 ? "看板与生产同基准 · P0 基准" : "看板参考 · 含动态项";
  if(X.state !== "ok" || base == null)
    return sdModelCard({title, tag, empty: X.state === "waiting_satellite" ? `日照${sunGap.word}` : X.state === "unfitted" ? "还没有拟合" : "还没有报文"});
  // The day's highest ΔT so far leads, as on the station board's MOS card (user
  // 2026-10-21 「这里为什么不加+0.8°C」「推算最高温 21.2°C，应该改为21.2°C吧」); the
  // rung chip stays the current reading's, labelled so.
  // The latest estimate (user 2026-10-22 「大字改成最新的推算」): each hour's ΔT is
  // the day's maximum as estimated then; the newest supersedes the day's highest.
  const S = (X.series || []).filter(p => p.total_c != null && isFinite(p.total_c));
  const hi = S.length ? S.reduce((a, p) => p.total_c > a.total_c ? p : a, S[0]) : {hour: X.hour, total_c: X.total_c};
  const est = base + X.total_c;
  const hh2 = h => String(h).padStart(2, "0");
  const top = (X.buckets || []).slice().sort((a, b) => b.p - a.p)[0];
  const bel = sdBeliefOf(day), mk = ((day.market || {}).stats || {}).mean_c;
  const P = sdMosPoints(day);
  const trend = P.length > 1 ? `<div class="sd-d0-trend">${sdTimeTempChart(
    [{pts: P.map(x => [x[0], x[1]]), stroke: SD_COL.MOS, width: 2, label: "MOS 推算"}],
    P.map(x => [x[0], x[1] - x[2], x[1] + x[2]]), SD_COL.MOS, {day: day.event_date, ...sdAxisOpts(day)})}</div>` : "";
  const parts = Object.entries(X.parts_c || {}).filter(([, v]) => Math.abs(v) >= 0.05).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
    .map(([k, v]) => `<span class="sd-d0-part ${v > 0 ? "up" : "down"}" title="${sdEsc(`对 ΔT 的贡献 ${sdTempSg(v, 2, day)}`)}">${sdEsc(SD_MOS_NAMES[k] || k)} ${sdTempDiffV(v, 2, day)}</span>`).join("");
  const fwd = ((((X.forward || {}).versions || {})[X.version] || {}).by_hour || {})[String(X.hour)];
  const baseLabel = isP0 ? "P0 中心" : "日前预报";
  const tip = isSeb
    ? `${baseLabel} ${sdTemp(base, 2, day)} ＋ 最新 ${hh2(X.hour)}:00 的 SEB 物理总偏移 ${sdTempSg(X.total_c, 2, day)}（今天推算最高曾是 ${hh2(hi.hour)}:00 的 ${sdTempSg(hi.total_c, 2, day)}）。与现行生产 ${curSebVer} 完全同源，采用删失 Student-t（σ ${sdTempDiff(X.resid_sd_c, 2, day)}，ν ${sdN(X.t_df, 1)}），上方众数为纯物理 P_seb 众数桶。`
    : isP0
    ? `${baseLabel} ${sdTemp(base, 1, day)} ＋ 最新 ${hh2(X.hour)}:00 的 ΔT ${sdTempSg(X.total_c, 2, day)}（今天推算最高曾是 ${hh2(hi.hour)}:00 的 ${sdTempSg(hi.total_c, 2, day)}）。气温与已观测最高温对 P0 中心＋9 家纯原生滚动日型（${(X.native_shape_systems || []).join("/") || "原生确定性"}），其余因子（露点、湿度、风、降水、日照）对 D1；`
      + `按站分层收缩拟合，0–23 点每小时一套系数；各档概率用 t 分布（自由度 ${X.t_df || "—"}）。\n`
      + `与生产 p0_mos_bayes_v10 同基准（FROZEN_BASE_ONLY，不含 night/M18 动态项）。`
    : `日前预报最高温 ${sdTemp(base, 1, day)} ＋ 最新 ${hh2(X.hour)}:00 的 ΔT ${sdTempSg(X.total_c, 2, day)}（今天推算最高曾是 ${hh2(hi.hour)}:00 的 ${sdTempSg(hi.total_c, 2, day)}）。ΔT＝${String(X.hour).padStart(2, "0")}:00 前报文与卫星对日前预报的偏差（气温、露点、湿度、风、降水、日照，12 点起含已观测最高温）乘本站系数，再加站点偏差；`
      + `按站分层收缩拟合，0–23 点每小时一套系数；各档概率用 t 分布（自由度 ${X.t_df || "—"}）。`
      + `\n宪章 285 起生产 P1 已采用冻结基线版（FROZEN_BASE_ONLY）做 P0＋MOS 贝叶斯更新；本卡片保留看板实时动态版（含 night/M18），只读供对比参考。`;
  // The estimate stands as of the latest absorbed report (including sub-hourly
  // reports in the current hour), falling back to the hour boundary.
  const mosAt = X.as_of_utc || new Date(sdDayStartMs(day.event_date) + X.hour * 3600e3).toISOString();
  return sdModelCard({title, tag, color: SD_COL.MOS, fresh: sdAgeSpan(mosAt, "sd-age sd-bare"),
    value: sdTemp(est, 2, day), valueTip: tip, mode: top ? top.bucket : null, modeP: top ? top.p : null,
    modeLabel: "众数",
    cmp: [[`比 ${bel ? bel.stage : "信念"}`, bel ? est - bel.mean : null, "MOS 推算减当前服务信念均值"], ["比市场", mk == null ? null : est - mk, "MOS 推算减市场均值"]],
    sub: `${baseLabel} ${sdTemp(base, 1, day)} ${sdTempDiffV(X.total_c, 1, day)}（最新 ${hh2(X.hour)}:00）${hi.hour === X.hour ? "" : ` · 今天推算最高 ${hh2(hi.hour)}:00 → ${sdTemp(base + hi.total_c, 1, day)}`} · σ ${sdTempDiff(X.resid_sd_c, 2, day)} · ${X.station_fit ? "本站系数" : "全队系数"}`,
    body: (X.evidence_mode !== "METAR_ONLY_NO_SAT" && sunGap.failed ? `<div class="down" title="${sdEsc(sunGap.detail)}">日照采集异常 · MOS 数据到 ${hh2(X.hour)}:00</div>` : "")
      + (parts ? `<div class="sd-d0-parts">${parts}</div>` : ""), trend,
    foot: isSeb ? `与生产 ${curSebVer} 同源 · 纯物理 SEB 状态机逐小时推算（P_seb 众数）`
      : fwd && fwd.n ? `前向误差（${fwd.days} 天）：MOS ${sdTempDiff(fwd.mae_composite_c, 2, day)} · 日前 ${sdTempDiff(fwd.mae_raw_c, 2, day)}`
      : isP0 ? "看板与生产同基准 · P0 中心 + 纯原生滚动日型（FROZEN_BASE_ONLY）"
      : `历史样本外误差：9 点 ${sdTempDiff(1.12, 2, day)} · 13 点 ${sdTempDiff(0.63, 2, day)} · 17 点 ${sdTempDiff(0.18, 2, day)}`});
}
// Charter 267 补记七 (user 2026-10-16 「照样上线：生产F文件写pick、看板确定性预报显示选桶，
// 标注未验证、不接车道」): F's bucket, the one below or the one above, from the
// members' structure and run change tilting the two sides of N(F, sigma) with
// F's bucket held.  The production replay found no gain, so the chip says
// 「未验证」 and no lane reads it.
