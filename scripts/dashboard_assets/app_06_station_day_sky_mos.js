const SD_WRF_COL = {fcst: "#39c5cf", gfs: "#0e9f6e", ig: "#e36209"};
const SD_WRF_ROLES = [["yesterday", "昨日"], ["today", "今日"], ["ahead", "明日"]];
function sdWrfRoutes(W){
  const ig = (W.nowcast_ig_updates || []).filter(r => r.sat_c != null).slice(-1)[0], g = W.nowcast, f = (W.runs || {}).fcst;
  return {ig: ig ? {v: ig.sat_c, at: ig.ready_utc, pts: ig.series || [], m: ig.members_sat_c, n: (W.nowcast_ig_updates || []).length} : null,
    gfs: g && g.sat_c != null ? {v: g.sat_c, at: g.ready_utc, pts: ((W.runs || {}).nowcast_sat || {}).series || [],
      n: [W.nowcast_first, ...(W.nowcast_updates || [])].filter(Boolean).length} : null,
    fcst: f && f.tmax_c != null ? {v: f.tmax_c, init: f.init_utc, pts: f.series || [], m: f.members, ms: f.member_series || {}} : null};
}
// One local day hour by hour: the nowcast routes' newest versions (the three-day run before the day's first
// nowcast, and for tomorrow), each bold curve's top labelled; the airport's reports, the truth, the shared hover.
// User 2026-12-06: 下方的 WRF 曲线移入上方「模型概率」WRF 卡片内展示（支持 compact 卡片尺寸）。
function sdWrfHourChart(d, word, loc, opts){
  const compact = Boolean(opts && opts.compact);
  const W = d.wrf, R = sdWrfRoutes(W), day = d.event_date;
  const init = t => `${String(t || "").slice(5, 10)} ${String(t || "").slice(11, 13)}Z`;
  const lines = d.role === "ahead" || (!R.ig && !R.gfs) ? (R.fcst ? [
      ...(R.fcst.ms.ifs ? [{pts: R.fcst.ms.ifs, c: SD_WRF_COL.fcst, w: 1.2, dash: "2 3", name: "IFS 成员"}] : []),
      ...(R.fcst.ms.gdps ? [{pts: R.fcst.ms.gdps, c: SD_WRF_COL.fcst, w: 1.2, dash: "6 3", name: "GDPS 成员"}] : []),
      {pts: R.fcst.pts, c: SD_WRF_COL.fcst, w: 2.4, name: R.fcst.m ? "1 日预报·IFS+GDPS 平均" : "1 日预报", peak: true}] : [])
    : [...(R.gfs && R.gfs.pts.length ? [{pts: R.gfs.pts, c: SD_WRF_COL.gfs, w: 2.2, name: `临近·GFS（${loc(R.gfs.at)}）`, peak: true}] : []),
       ...(R.ig && R.ig.pts.length ? [{pts: R.ig.pts, c: SD_WRF_COL.ig, w: 2.2, name: `临近·IFS+GDPS（${loc(R.ig.at)}）`, peak: true}] : [])];
  const obs = W.obs_series || [], truth = W.truth_c;
  const zone = W.timezone || (SD.data || {}).timezone, d0 = Date.parse(`${day}T00:00:00Z`);
  const hr = t => { const q = new Intl.DateTimeFormat("en-CA", {timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).formatToParts(new Date(t));
    const g = k => q.find(x => x.type === k).value; return (Date.parse(`${g("year")}-${g("month")}-${g("day")}T00:00:00Z`) - d0) / 36e5 + (+g("hour")) + g("minute") / 60; };
  const inDay = pts => pts.map(p => [hr(p[0]), p[1]]).filter(p => p[0] >= 0 && p[0] <= 24 && p[1] != null && isFinite(p[1]));
  const L2 = lines.map(l => ({...l, xy: inDay(l.pts)})).filter(l => l.xy.length), O = inDay(obs);
  const vs = L2.flatMap(l => l.xy.map(p => p[1])).concat(O.map(p => p[1]), truth == null ? [] : [truth]);
  if(!vs.length) return `<div class="muted sd-sub" style="padding:8px 0">${word}还没有逐小时曲线</div>`;
  const Wd = compact ? 440 : 760, Hh = compact ? 185 : 230, pl = compact ? 30 : 34, pr = 10, pt = 16, pb = 22;
  const lo = Math.floor(Math.min(...vs) - 0.5), hi = Math.ceil(Math.max(...vs) + 0.8);
  const X = x => pl + x * (Wd - pl - pr) / 24, Y = v => pt + (hi - v) * (Hh - pt - pb) / (hi - lo);
  let g = "";
  const half = (Hh - pt - pb) / (hi - lo) / 2 >= 12;
  const isF = sdIsF(d);
  const fz = compact ? 10.5 : 10;
  for(let v = lo; v <= hi; v += 0.5) g += `<line x1="${pl}" x2="${Wd - pr}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)"${v % 1 ? ` stroke-opacity=".55"` : ""}/>${half || !(v % 1) ? `<text x="${pl - 4}" y="${Y(v) + 3.5}" text-anchor="end" font-size="${fz}" fill="var(--muted)">${sdTempV(v, isF ? 0 : (v % 1 ? 1 : 0), d)}°</text>` : ""}`;
  for(let x = 0; x <= 24; x += (compact ? 6 : 3)) g += `<text x="${X(x)}" y="${Hh - 6}" text-anchor="middle" font-size="${fz}" fill="var(--muted)">${String(x).padStart(2, "0")}:00</text>`;
  const nowX = hr(Date.now());
  if(nowX > 0 && nowX < 24) g += `<line x1="${X(nowX)}" x2="${X(nowX)}" y1="${pt}" y2="${Hh - pb}" stroke="var(--muted)" stroke-dasharray="2 3"/><text x="${X(nowX) + 3}" y="${pt + 9}" font-size="${fz}" fill="var(--muted)">现在</text>`;
  if(truth != null) g += `<line x1="${pl}" x2="${Wd - pr}" y1="${Y(truth)}" y2="${Y(truth)}" stroke="var(--text)" stroke-dasharray="5 3"/><text x="${Wd - pr}" y="${Y(truth) - 4}" text-anchor="end" font-size="${fz}" fill="var(--text)">实测最高 ${sdTemp(truth, 0, d)}</text>`;
  L2.forEach(l => { g += `<polyline fill="none" stroke="${l.c}" stroke-width="${l.w}"${l.dash ? ` stroke-dasharray="${l.dash}"` : ""} points="${l.xy.map(p => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(" ")}"><title>${sdEsc(l.name)}</title></polyline>`; });
  const placed = [], hm = x => `${String(Math.floor(x)).padStart(2, "0")}:${String(Math.round((x - Math.floor(x)) * 60)).padStart(2, "0")}`;
  L2.filter(l => l.peak).map(l => ({l, p: l.xy.reduce((a, b) => b[1] > a[1] ? b : a)})).sort((a, b) => b.p[1] - a.p[1]).forEach(({l, p}) => {
    let ly = Math.max(pt + 9, Y(p[1]) - 7);
    placed.filter(o => Math.abs(o.x - X(p[0])) < 40).forEach(o => { if(Math.abs(o.ly - ly) < 12) ly = o.ly + 12; });
    placed.push({x: X(p[0]), ly});
    g += `<g><title>${sdEsc(`${l.name} · ${hm(p[0])} 最高 ${sdTemp(p[1], 1, d)}`)}</title><circle cx="${X(p[0])}" cy="${Y(p[1])}" r="3.2" fill="${l.c}"/><text x="${X(p[0])}" y="${ly}" text-anchor="middle" font-size="11" font-weight="700" fill="${l.c}" stroke="var(--card,#fff)" stroke-width="3" paint-order="stroke">${sdTempV(p[1], 1, d)}</text></g>`; });
  const segs = O.reduce((a, p, i) => { if(!i || p[0] - O[i - 1][0] > 2) a.push([]); a[a.length - 1].push(p); return a; }, []);
  segs.filter(sg => sg.length > 1).forEach(sg => { g += `<polyline fill="none" stroke="var(--text)" stroke-width="1.4" points="${sg.map(p => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(" ")}"/>`; });
  O.forEach(p => { g += `<circle cx="${X(p[0])}" cy="${Y(p[1])}" r="2.8" fill="var(--text)"><title>${sdEsc(`机场报文 ${hm(p[0])} · ${sdTemp(p[1], 0, d)}`)}</title></circle>`; });
  const key = L2.map(l => `<span><i style="width:14px;height:0;border-top:${Math.max(2, Math.round(l.w))}px ${l.dash ? "dashed" : "solid"} ${l.c};display:inline-block"></i>${sdEsc(l.name)}</span>`).join("")
    + (O.length ? `<span><i style="width:7px;height:7px;border-radius:50%;background:var(--text);display:inline-block"></i>机场报文（${truth == null ? "至今" : "全天"}最高 ${sdTemp(Math.max(...O.map(p => p[1])), 0, d)}）</span>` : "");
  const tt = {t0: 0, t1: 24, W: Wd, H: Hh, L: pl, R: pr, T: pt, B: pb, i: 1, u: "h", f: isF ? 1 : 0,
    s: L2.map(l => ({n: l.name, c: l.c, dg: 1, p: l.xy.map(q => [Math.round(q[0] * 1000) / 1000, Math.round(q[1] * 100) / 100])}))
      .concat(O.length ? [{n: "机场实测", c: "var(--text)", hold: 1.5, dg: 0, p: O.map(q => [Math.round(q[0] * 1000) / 1000, q[1]])}] : [])};
  const early = d.role !== "ahead" && !R.ig && !R.gfs && R.fcst;
  const what = d.role === "ahead" ? `${init(R.fcst && R.fcst.init)} 1 日预报（IFS+GDPS 平均与成员）`
    : early ? `临近预报未出，先看 ${init(R.fcst.init)} 1 日预报`
    : "两路临近预报（GFS / IFS+GDPS，卫星实测云）与机场报文";
  const igV = (W.nowcast_ig_updates || []).filter(r => r.ready_utc && r.sat_c != null);
  const gV = [W.nowcast_first, ...(W.nowcast_updates || [])].filter(r => r && r.ready_utc && r.sat_c != null).sort((a, b) => String(a.ready_utc).localeCompare(String(b.ready_utc)));
  const vLines = [...(igV.length ? [{pts: igV.map(r => [r.ready_utc, r.sat_c]), stroke: SD_WRF_COL.ig, width: 2, label: "IFS+GDPS 各版", marks: igV.map(r => [r.ready_utc, r.sat_c, `IFS+GDPS · 云图 ${r.last_scan_utc ? loc(`${day}T${r.last_scan_utc}:00Z`) : "—"} · ${loc(r.ready_utc)} 出数 · ${sdTemp(r.sat_c, 1, d)}`])}] : []),
    ...(gV.length ? [{pts: gV.map(r => [r.ready_utc, r.sat_c]), stroke: SD_WRF_COL.gfs, width: 2, label: "GFS 各版", marks: gV.map(r => [r.ready_utc, r.sat_c, `GFS · 云图 ${r.last_scan_utc ? loc(`${day}T${r.last_scan_utc}:00Z`) : "—"} · ${loc(r.ready_utc)} 出数 · ${sdTemp(r.sat_c, 1, d)}`])}] : []),
    ...(gV.some(r => r.metar_max_so_far_c != null) ? [{pts: gV.filter(r => r.metar_max_so_far_c != null).map(r => [r.ready_utc, r.metar_max_so_far_c]), stroke: "#6e7781", dash: true, label: "出数时已报最高"}] : [])];
  const versions = igV.length + gV.length > 2 ? `<details style="margin-top:4px"><summary class="muted sd-sub" style="cursor:pointer">${word}各版最高温（按出数时间，IFS+GDPS ${igV.length} 版 · GFS ${gV.length} 版）</summary>${sdTimeTempChart(vLines, null, null, {h: 150, ...sdAxisOpts(d)})}</details>` : "";
  return `<div class="muted sd-sub" style="margin-top:4px" title="${sdEsc(what)}">${word} ${sdEsc(day.slice(5))} 逐小时气温（当地时）</div>
    <svg viewBox="0 0 ${Wd} ${Hh}" style="width:100%;height:auto;display:block" role="img" aria-label="${word}逐小时气温" data-tt="${sdEsc(JSON.stringify(tt))}">${g}<line class="sd-tt-x" x1="0" x2="0" y1="${pt}" y2="${Hh - pb}" visibility="hidden"/></svg>
    <div class="sd-wrf-key">${key}</div>${versions}`;
}
// TAF and METAR as one card among the read-only evidence (user 2026-11-02 「把taf、metar作为一个卡片，放到”旁证“
// 板块里去」), the whole width of the row: the newest report and TAF up top, the two lists folded under it.
// User 2026-12-05: 去掉上方 METAR 报文信息（风与气压已移入逐小时天气实况与预报）；
// TAF（仅保留当天相关）移入下方「预测（盘前预报）」板块（sdTafDayCard）。
function sdTafMetar(_day){
  return "";
}
function sdTafDayCard(day){
  const caps = (day.taf || {}).captures || [], txs = caps.filter(c => c.tx_c != null);
  const last = txs[txs.length - 1], first = txs[0];
  const txSummary = last
    ? `<span class="sd-mc-mode" style="margin-left:auto">TAF TX <b>${sdTemp(last.tx_c, 0, day)}</b>（${sdEsc(sdLocal(last.issued_at_utc, true))} 签发）${first !== last ? ` · 首次 ${sdTemp(first.tx_c, 0, day)}` : ""}</span>`
    : `<span class="muted sd-sub" style="margin-left:auto">${caps.length ? "当日 TAF 暂未带 TX" : "当日暂无 TAF"}</span>`;
  const rawHtml = sdTafRaw(SD.data || {}, "", day);
  if(!rawHtml && !txs.length) return "";
  return `<div class="sd-evidence-card sd-det-card sd-mc sd-wide" style="--c:${SD_COL.TX};margin-top:8px"><div class="sd-mc-h"><span class="sd-mc-t">TAF 报文（${sdEsc(day.event_date || "")}）</span><span class="sd-mc-tag">机场终端预报</span>${txSummary}</div>
    ${rawHtml}</div>`;
}
function sdKtWeather(kt, precip){
  if(kt == null || !isFinite(kt)) return null;
  const v = Number(kt);
  const wetMm = precip && typeof precip.sum_mm === "number" && isFinite(precip.sum_mm) ? Number(precip.sum_mm) : null;
  const isSunny = v >= 0.50;
  if(isSunny){
    const detail = v >= 0.62
      ? "晴朗通透"
      : (wetMm != null && wetMm >= 1.0 ? `晴间多云 · 局地雨 ${sdN(wetMm, 1)}mm` : "晴间多云");
    return {word: "晴天", detail, icon: "sun", color: "var(--amber)"};
  }
  const hasRain = wetMm != null && wetMm >= 0.5;
  const detail = v >= 0.38
    ? (hasRain ? `多云偏阴 · 预报雨 ${sdN(wetMm, 1)}mm` : "多云偏阴 · 云层遮挡")
    : (hasRain ? `阴雨遮挡 · 预报 ${sdN(wetMm, 1)}mm` : "厚云/雾霾遮挡");
  return {word: "阴天", detail, icon: hasRain ? "rain" : "cloud", color: SD_COL.P0};
}
function sdRadSeries(R, H){
  if(!R) return {pts: [], ra: null};
  const ra = (R.extraterrestrial_mj != null && R.extraterrestrial_mj > 0)
    ? Number(R.extraterrestrial_mj)
    : (R.clearness_index > 0 && R.radiation_sum_mj > 0 ? Number(R.radiation_sum_mj) / Number(R.clearness_index) : null);
  const raw = Array.isArray(R.history) ? R.history : [];
  const pts = raw
    .filter(p => Array.isArray(p) && p[0] && p[1] != null && isFinite(p[1]) && isFinite(Date.parse(p[0])))
    .map(p => ({at: String(p[0]), mj: Number(p[1]), src: "capture"}));
  const hAt = H && H.available && H.forecast_sw_mj != null && isFinite(H.forecast_sw_mj) && H.fetched_at_utc && isFinite(Date.parse(H.fetched_at_utc))
    ? String(H.fetched_at_utc) : null;
  if(hAt && (!pts.length || (Date.parse(hAt) > Date.parse(pts[pts.length - 1].at) && Math.abs(Number(H.forecast_sw_mj) - pts[pts.length - 1].mj) >= 0.005))){
    pts.push({at: hAt, mj: Number(H.forecast_sw_mj), src: "live"});
  }
  const ktMean = R.clearness_mean != null && isFinite(R.clearness_mean) ? Number(R.clearness_mean) : null;
  const ktSd = R.clearness_sd != null && R.clearness_sd > 0 && isFinite(R.clearness_sd) ? Number(R.clearness_sd) : null;
  pts.forEach((p, i) => {
    p.delta = i > 0 ? p.mj - pts[i - 1].mj : null;
    p.kt = ra ? p.mj / ra : null;
    p.deltaKt = i > 0 && p.kt != null && pts[i - 1].kt != null ? p.kt - pts[i - 1].kt : null;
    p.radZ = p.kt != null && ktMean != null && ktSd ? (p.kt - ktMean) / ktSd : null;
    p.isP0 = Boolean(R.capture_state === "matched" && R.captured_at_utc === p.at);
    p.isLatest = i === pts.length - 1;
  });
  return {pts, ra, ktMean, ktSd};
}
function sdKtHero(day, R, P, H){
  if(!R || R.clearness_index == null || !isFinite(R.clearness_index)) return "";
  const {pts, ktMean} = sdRadSeries(R, H);
  const p0Kt = Number(R.clearness_index);
  const lastPt = pts.length ? pts[pts.length - 1] : null;
  const kt = lastPt && lastPt.kt != null && isFinite(lastPt.kt) ? lastPt.kt : p0Kt;
  const wx = sdKtWeather(kt, P);
  if(!wx) return "";
  const pct = Math.max(0, Math.min(100, kt * 100)).toFixed(1);
  const meanPct = ktMean != null ? Math.max(0, Math.min(100, ktMean * 100)).toFixed(1) : null;
  const diffP0 = Math.abs(kt - p0Kt) >= 0.001;
  const p0Badge = diffP0 ? `<span class="sd-rad-tag p0" title="当前 P0 编译时锁定的晴空指数为 ${sdN(p0Kt, 3)}；下一次 P0 编译将读最新值">P0用 ${sdN(p0Kt, 3)}</span>` : "";
  let ktChgHtml = "";
  const ktPts = pts.filter(p => p.kt != null);
  if(ktPts.length >= 2){
    const firstKt = ktPts[0].kt, latestKt = ktPts[ktPts.length - 1].kt;
    const totDk = latestKt - firstKt, stepDk = ktPts[ktPts.length - 1].deltaKt;
    const minKt = Math.min(...ktPts.map(p => p.kt)), maxKt = Math.max(...ktPts.map(p => p.kt));
    const kc = v => v == null ? "" : v > 0.0005 ? "up" : v < -0.0005 ? "down" : "";
    ktChgHtml = `<div class="sd-kt-chg">Kt 变化（${ktPts.length} 次）：首轮 ${sdN(firstKt, 3)} → 最新 <b>${sdN(latestKt, 3)}</b>`
      + ` · 累计 <b class="${kc(totDk)}">${sdSg(totDk, 3)}</b>`
      + (stepDk != null ? ` · 较上次 <b class="${kc(stepDk)}">${sdSg(stepDk, 3)}</b>` : "")
      + ` · 区间 ${sdN(minKt, 3)}～${sdN(maxKt, 3)}</div>`;
  }
  const dayWord = day.role === "ahead" ? "明日天气"
    : day.role === "today" ? "今日天气"
    : day.role === "yesterday" ? "昨日天气"
    : day.role === "ahead2" ? "后日天气" : "当日天气";
  let tmrHtml = "";
  if(day.role === "today" && typeof SD !== "undefined" && SD.data && Array.isArray(SD.data.days)){
    const tmr = SD.data.days.find(x => x.role === "ahead");
    const tmrR = tmr && tmr.stages && tmr.stages.P0 ? tmr.stages.P0.radiation : null;
    if(tmrR && tmrR.clearness_index != null){
      const tmrSer = sdRadSeries(tmrR, tmr.hourly_sky);
      const tmrLast = tmrSer.pts.length ? tmrSer.pts[tmrSer.pts.length - 1] : null;
      const tmrKt = tmrLast && tmrLast.kt != null ? tmrLast.kt : Number(tmrR.clearness_index);
      const tmrWx = sdKtWeather(tmrKt, tmr.precip);
      const tmrStep = tmrLast && tmrLast.deltaKt != null ? `（较上次 ${sdSg(tmrLast.deltaKt, 3)}）` : "";
      if(tmrWx){
        tmrHtml = `<div class="sd-kt-tmr" style="--tmr-c:${tmrWx.color}"><span>明日（${sdEsc(String(tmr.event_date || "").slice(5))}）天气：</span><span class="sd-kt-tmr-pill">${sdIcon(tmrWx.icon)}${tmrWx.word}</span><span class="muted">${sdEsc(tmrWx.detail)}</span><span>· 明日晴空指数 Kt <b>${sdN(tmrKt, 3)}</b>${sdEsc(tmrStep)}</span></div>`;
      }
    }
  }
  return `<div class="sd-kt-hero" style="--kt-c:${wx.color}">`
    + `<div class="sd-kt-left"><div class="sd-kt-head"><em>${sdIcon(wx.icon)}晴空指数 Kt</em>${p0Badge}<span class="sd-kt-rule">范围 0～1：越大越晴朗通透，越小越阴雨浓雾</span></div>`
    + `<div class="sd-kt-row"><b class="sd-kt-val" title="晴空指数 Kt＝地表预报短波辐射 ÷ 大气层顶天文理论辐射（${sdN(100 * kt, 1)}%）；Kt ≥ 0.50 判为晴天，Kt < 0.50 判为阴天">${sdN(kt, 3)}</b>`
    + `<div class="sd-kt-meter" title="当前晴空指数 ${sdN(kt, 3)}${ktMean != null ? `；橙色刻度＝本站 180d 历史均值 ${sdN(ktMean, 3)}` : ""}；中线 0.50 为晴/阴分界"><div class="sd-kt-track"><i class="sd-kt-fill" style="width:${pct}%"></i>${meanPct != null ? `<u class="sd-kt-mean" style="left:${meanPct}%" title="本站常年均值 ${sdN(ktMean, 3)}"></u>` : ""}<u class="sd-kt-mid" style="left:50%"></u></div><div class="sd-kt-scale"><span>0 阴雨浓雾</span><span>0.50</span><span>1 晴朗通透</span></div></div></div>${ktChgHtml}</div>`
    + `<div class="sd-kt-wx" title="${dayWord}按晴空指数 Kt ${sdN(kt, 3)}（分界 0.50）与逐小时降水预报联合标注"><span>${dayWord}</span><b>${sdIcon(wx.icon)}${wx.word}</b><i>${sdEsc(wx.detail)}</i></div>`
    + `${tmrHtml}</div>`;
}
function sdNgrRadFormula(G, T, radZ, stationId){
  G = G || {}; T = T || {};
  const ct = G.centre_terms || {};
  const ngrRoot = (typeof D !== "undefined" && D.p0_ngr) || {};
  const st = stationId || (typeof SD !== "undefined" && SD.station) || "";
  const ded = (G.station_dedicated && G.station_dedicated.bw != null)
    ? G.station_dedicated
    : (ct.dedicated_rad_c != null && st && ngrRoot.station_dedicated && ngrRoot.station_dedicated[st]
        ? ngrRoot.station_dedicated[st] : null);
  const radC = ct.radiation_c;
  const rWarm = T.r_warm, rCold = T.r_cold, alpha = T.alpha_rad;
  if(ded && ded.bw != null){
    const c0 = Number(ded.c0 ?? 0), bw = Number(ded.bw ?? 0), bc = Number(ded.bc ?? 0);
    const isWarm = radZ == null || radZ >= 0;
    const sideName = isWarm ? "bw" : "bc";
    const sideVal = isWarm ? bw : bc;
    const calcLine = radZ != null
      ? `<br>本次生效：c0 <b>${sdTempDiffV(c0, 3)}</b> ＋ ${sideName} <b>${sdTempDiffV(sideVal, 3)}</b> × radZ <b>${sdSg(radZ, 2)}σ</b>${radC != null ? ` ＝ <b>${sdTempSg(radC, 2)}</b>` : ""}`
      : "";
    const fleetNote = (rWarm != null || rCold != null)
      ? ` <span class="muted">（全队基线 r_warm ${sdTempDiffV(rWarm, 3)} / r_cold ${sdTempDiffV(rCold, 3)} 未用）</span>`
      : "";
    return `<div class="sd-rad-formula" title="盆地逆温专属双侧因果辐射公式（ZUUU/ZUCK/ZBAA）：radiation_c = c0 + bw·max(radZ,0) + bc·min(radZ,0)">`
      + `P0 辐射斜率（<b>盆地专属双侧</b>）：截距 c0 <b>${sdTempSg(c0, 3)}</b> · 暖斜率 bw <b>${sdTempDiffV(bw, 3)}</b> / 冷斜率 bc <b>${sdTempDiffV(bc, 3)}</b> ${sdTempU()}/σ`
      + `${calcLine}${fleetNote}</div>`;
  }
  if(radZ == null && rWarm == null && rCold == null) return "";
  const deltaR = G.station_rad_prior != null
    ? Number(G.station_rad_prior)
    : (st && ngrRoot.station_rad_prior && ngrRoot.station_rad_prior[st] != null
        ? Number(ngrRoot.station_rad_prior[st]) : null);
  const hasPrior = alpha != null && deltaR != null && isFinite(alpha) && isFinite(deltaR);
  const priorSlope = hasPrior ? Number(alpha) * deltaR : null;
  const isWarm = radZ == null || radZ >= 0;
  const sideName = isWarm ? "r_warm" : "r_cold";
  const sideVal = isWarm ? rWarm : rCold;
  if(hasPrior){
    const effSlope = (sideVal != null ? Number(sideVal) : 0) + priorSlope;
    const splitTip = (radZ != null && sideVal != null)
      ? `全队项 ${sdTempSg(Number(sideVal) * radZ, 3)} ＋ 站点先验项 ${sdTempSg(ct.rad_prior_c != null ? ct.rad_prior_c : priorSlope * radZ, 3)}`
      : "";
    const calcLine = (radZ != null && sideVal != null)
      ? `<br>本次生效：（${sideName} <b>${sdTempDiffV(sideVal, 3)}</b> ＋ 站点先验 <b>${sdTempDiffV(priorSlope, 3)}</b> ＝ 合成斜率 <b>${sdTempDiffV(effSlope, 3)}</b>）× radZ <b>${sdSg(radZ, 2)}σ</b>${radC != null ? ` ＝ <b title="${sdEsc(splitTip)}">${sdTempSg(radC, 2)}</b>` : ""}`
      : "";
    return `<div class="sd-rad-formula" title="普通站辐射公式：radiation_c = (r_side + α_rad × δ_r) × radZ；其中 α_rad·δ_r 为 2 年纯原生确定性残差 EB 站点辐射斜率偏离先验">`
      + `P0 辐射斜率（<b>普通站</b>，${sdTempU()}/σ）：全队 r_warm <b>${sdTempDiffV(rWarm, 3)}</b> / r_cold <b>${sdTempDiffV(rCold, 3)}</b> ＋ 站点先验 α <b>${sdN(alpha, 3)}</b> × δ<sub>r</sub> <b>${sdSg(deltaR, 3)}</b>（＝<b>${sdTempDiffV(priorSlope, 3)}</b>）`
      + `${calcLine}</div>`;
  }
  const calcLine = radZ != null
    ? ` · 本次生效 <b>${sideName}</b> × radZ <b>${sdSg(radZ, 2)}σ</b>${radC != null ? ` ＝ <b>${sdTempSg(radC, 2)}</b>` : ""}`
    : "";
  return `<div class="sd-rad-formula" title="辐射斜率：预报晴空标准分 radZ 每变化 1σ，P0 中心额外升降温多少 ${sdTempU()}">P0 辐射斜率（${sdTempU()}/σ）：r_warm <b>${sdTempDiffV(rWarm, 3)}</b> / r_cold <b>${sdTempDiffV(rCold, 3)}</b>${calcLine}</div>`;
}
const SD_RADZ_BINS = [
  {lo: -Infinity, hi: -1.2, range: "< −1.2σ", label: "极阴/雨雾", tone: "cold4", mLo: -2.0, mHi: -1.2},
  {lo: -1.2, hi: -0.8, range: "[−1.2, −0.8)σ", label: "浓阴", tone: "cold3", mLo: -1.2, mHi: -0.8},
  {lo: -0.8, hi: -0.4, range: "[−0.8, −0.4)σ", label: "中阴", tone: "cold2", mLo: -0.8, mHi: -0.4},
  {lo: -0.4, hi: 0.0,  range: "[−0.4, 0.0)σ",  label: "微阴", tone: "cold1", mLo: -0.4, mHi: 0.0},
  {lo: 0.0,  hi: 0.4,  range: "[0.0, +0.4)σ",  label: "略晴", tone: "warm1", mLo: 0.0,  mHi: 0.4},
  {lo: 0.4,  hi: 0.8,  range: "[+0.4, +0.8)σ", label: "中晴", tone: "warm2", mLo: 0.4,  mHi: 0.8},
  {lo: 0.8,  hi: 1.3,  range: "[+0.8, +1.3)σ", label: "大晴", tone: "warm3", mLo: 0.8,  mHi: 1.3},
  {lo: 1.3,  hi: Infinity, range: "≥ +1.3σ",   label: "万里破雾", tone: "warm4", mLo: 1.3, mHi: 2.2},
];
function sdRadZScale(radZ){
  const has = radZ != null && isFinite(radZ);
  const v = has ? Number(radZ) : null;
  let activeBin = null;
  const cells = SD_RADZ_BINS.map(b => {
    const active = has && v >= b.lo && v < b.hi;
    if(active) activeBin = b;
    let bar = "";
    if(active){
      const pos = Math.max(6, Math.min(94, ((v - b.mLo) / Math.max(0.1, b.mHi - b.mLo)) * 100));
      bar = `<span class="sd-radz-now">当前 ${sdSg(v, 2)}σ</span><div class="sd-radz-bar"><i style="left:${pos.toFixed(1)}%"></i></div>`;
    }
    return `<div class="sd-radz-bin sd-radz-${b.tone}${active ? " on" : ""}" title="${sdEsc(`${b.range}（${b.label}）${active ? ` · 当前 radZ ${sdSg(v, 2)}σ` : ""}`)}">`
      + `<span class="sd-radz-r">${b.range}</span><span class="sd-radz-l">${b.label}</span>${bar}</div>`;
  }).join("");
  const curText = activeBin
    ? `当前所在：<b>${activeBin.range}（${activeBin.label}）· ${sdSg(v, 2)}σ</b>`
    : `<span class="muted">暂无 radZ 读数</span>`;
  return `<div class="sd-radz-scale"><div class="sd-radz-hd"><b>radZ 相对常年分档（8 档）</b><span>${curText}</span></div><div class="sd-radz-grid">${cells}</div></div>`;
}
function sdInvFogInterpretation(F, kt, radZ, radC, stationId){
  F = F || {};
  const inv = F.inversion_850_2m_08h_c, invP65 = F.inv_p65_c;
  const rh = F.morning_rh_mean_pct, dep = F.morning_dewpoint_dep_c;
  const dayRh = F.daytime_rh_10_15h_pct, dayWind = F.daytime_wind_10_15h_kmh;
  const prcp = F.precipitation_sum != null ? Number(F.precipitation_sum) : 0;
  const st = String(stationId || (typeof SD !== "undefined" && SD.station) || "").toUpperCase();
  const strongInv = inv != null && invP65 != null && Number(inv) >= Number(invP65);
  const isSunny = (kt != null && Number(kt) >= 0.50) || (radZ != null && Number(radZ) >= 0.50);
  if(isSunny && inv != null && Number(inv) >= 1.0 && dep != null && Number(dep) <= 2.5 && prcp < 1.0){
    return {tag: "晴空辐射破雾", color: "var(--amber)", text: `晴空清晨辐射冷却 + 午后破雾强增温（08h 贴地逆温 ${sdTempSg(inv, 1)}、清晨露点差 ${sdTempDiff(dep, 2)} 易起晨雾，白天强直射迅速烤散晨雾、打穿浅逆温${radC != null ? `，P0 正向拉升 ${sdTempSg(radC, 2)}` : ""}）`};
  }
  if(isSunny && inv != null && Number(inv) >= 2.0){
    return {tag: "晴空清晨强逆温", color: "var(--amber)", text: `晴朗清晨强逆温（T850−T2m ${sdTempSg(inv, 1)}），白天光照充足、午后混合层抬升充分`};
  }
  if(radZ != null && Number(radZ) <= -0.80 && strongInv){
    if(st === "ZUUU"){
      return {tag: "深阴强逆温 · 防低估", color: "var(--amber)", text: `深阴（radZ ${sdSg(radZ, 2)}σ）+ 强 850hPa 逆温（${sdTempSg(inv, 1)} ≥ P65 ${sdTempSg(invP65, 1)}）：历史实测成都模式报出强逆温时往往过度悲观，警惕实测午后偏暖`};
    }
    return {tag: "极阴强逆温 · 防冷超跌", color: "#1d4ed8", text: `极阴/深阴（radZ ${sdSg(radZ, 2)}σ）+ 强 850hPa 逆温（${sdTempSg(inv, 1)} ≥ P65 ${sdTempSg(invP65, 1)}）：触及历史深阴冷偏区，警惕实测偏冷超跌风险`};
  }
  if(radZ != null && Number(radZ) <= -0.80 && dayRh != null && Number(dayRh) >= 82 && dayWind != null && Number(dayWind) <= 8.0){
    return {tag: "白天湿冷低风", color: "#1d4ed8", text: `白天 10–15h 持续湿冷低风（均湿 ${sdN(dayRh, 0)}%、均风 ${sdN(dayWind, 1)} km/h）：低空水汽与冷池不易扩散，防午后升温不及预期`};
  }
  if(kt != null && Number(kt) < 0.45 && radZ != null && Number(radZ) <= -0.30 && prcp < 0.5){
    return {tag: "标准云盖干阴", color: SD_COL.P0, text: `标准云盖干阴（${strongInv ? `逆温 ${sdTempSg(inv, 1)} ≥ P65` : "未触发强逆温"}，云层遮蔽直射光${radC != null ? `，P0 纠偏 ${sdTempSg(radC, 2)}` : ""}）`};
  }
  if(kt != null && Number(kt) < 0.50 && rh != null && Number(rh) >= 88 && dep != null && Number(dep) <= 1.5){
    return {tag: "微阴高湿轻雾", color: SD_COL.P0, text: `微阴高湿轻雾（清晨 RH ${sdN(rh, 1)}%、露点差 ${sdTempDiff(dep, 2)}），上午散雾节奏决定午后升温幅度`};
  }
  if(prcp >= 1.0 && kt != null && Number(kt) < 0.50){
    return {tag: "阴雨压温", color: SD_COL.P0, text: `预报降雨 ${sdN(prcp, 1)} mm 伴厚云遮挡，白天升温明显受抑`};
  }
  if(isSunny){
    return {tag: "晴朗通透", color: "var(--amber)", text: `日照充足（Kt ${sdN(kt, 3)}），低空混合条件良好，利于午后充分增温`};
  }
  return {tag: "多云偏阴", color: SD_COL.P0, text: `云层部分遮挡（Kt ${sdN(kt, 3)}），关注午后云量变化与风速混合`};
}
function sdInvFogPanel(day, R, G, liveKt, liveRadZ, stationId){
  const F = day && day.inversion_fog;
  if(!F) return "";
  const ct = (G && G.centre_terms) || {};
  const interp = sdInvFogInterpretation(F, liveKt, liveRadZ, ct.radiation_c, stationId);
  const inv = F.inversion_850_2m_08h_c, invP65 = F.inv_p65_c;
  const strongInv = inv != null && invP65 != null && Number(inv) >= Number(invP65);
  const invSub = invP65 != null
    ? `vs 2年 P65 ${sdTempSg(invP65, 1, day)}${strongInv ? " · 达到强逆温" : " · 弱于强逆温"}`
    : "正值＝上暖下冷逆温盖";
  const windSub = F.wind_med_kmh != null
    ? `历史日最大风中位 ${sdN(F.wind_med_kmh, 1)} km/h · 降水 ${sdN(F.precipitation_sum, 1)} mm`
    : `当日预报降水 ${sdN(F.precipitation_sum, 1)} mm`;
  const srcNote = F.source === "ssot_forward" ? "SSOT 盘前存档" : "实时只读预报";
  const isToday = day && day.role === "today";
  const roleLabel = isToday ? "今日状态解读"
    : day && day.role === "ahead" ? "明日状态解读"
    : day && day.role === "yesterday" ? "昨日状态解读"
    : day && day.role === "ahead2" ? "后日状态解读" : "状态解读";
  return `<div class="sd-invfog${isToday ? " is-today" : ""}" style="--if-c:${interp.color}">`
    + `<div class="sd-invfog-hd"><span class="sd-invfog-title">${roleLabel} · 盘前清晨雾湿与 850hPa 逆温（只读观察）<span class="sd-invfog-badge">${sdEsc(interp.tag)}</span></span>`
    + `<span class="muted" style="font-size:11px">${srcNote}${F.captured_at_utc ? ` · ${sdEsc(sdLocal(F.captured_at_utc, true))}` : ""}</span></div>`
    + `<div class="sd-invfog-note"><b>${roleLabel}：</b>${sdEsc(interp.text)}</div>`
    + `<div class="sd-invfog-grid">`
    + `<div class="sd-invfog-item"><span>清晨 06–10h RH / 露点差</span><b>${F.morning_rh_mean_pct != null ? `${sdN(F.morning_rh_mean_pct, 1)}%` : "—"} · ${F.morning_dewpoint_dep_c != null ? sdTempDiff(F.morning_dewpoint_dep_c, 2, day) : "—"}</b><i>露点差 ≤${sdTempDiff(1.5, 1, day)} 易起晨雾</i></div>`
    + `<div class="sd-invfog-item"><span>08h T2m / T850</span><b>${F.morning_temp_2m_08h_c != null ? sdTemp(F.morning_temp_2m_08h_c, 1, day) : "—"} / ${F.temp_850hpa_08h_c != null ? sdTemp(F.temp_850hpa_08h_c, 1, day) : "—"}</b><i>地面 2m 对比 850hPa 高空</i></div>`
    + `<div class="sd-invfog-item"><span>逆温 T850−T2m</span><b>${inv != null ? sdTempSg(inv, 1, day) : "—"}</b><i>${sdEsc(invSub)}</i></div>`
    + `<div class="sd-invfog-item"><span>白天 10–15h wind_speed_10m / RH</span><b>${F.daytime_wind_10_15h_kmh != null ? `${sdN(F.daytime_wind_10_15h_kmh, 1)} km/h` : "—"} · ${F.daytime_rh_10_15h_pct != null ? `${sdN(F.daytime_rh_10_15h_pct, 0)}%` : "—"}</b><i>监测白天持续湿冷低风</i></div>`
    + `<div class="sd-invfog-item"><span>日最大风 / 降水</span><b>${F.windspeed_10m_max != null ? `${sdN(F.windspeed_10m_max, 1)} km/h` : "—"} · ${F.precipitation_sum != null ? `${sdN(F.precipitation_sum, 1)} mm` : "—"}</b><i>${sdEsc(windSub)}</i></div>`
    + `</div>`
    + `</div>`;
}
function sdPremarketPriorsPanel(day){
  const P = day && day.premarket_priors;
  if(!P) return "";
  const isToday = day && day.role === "today";
  const roleLabel = isToday ? "今日"
    : day && day.role === "ahead" ? "明日"
    : day && day.role === "yesterday" ? "昨日"
    : day && day.role === "ahead2" ? "后日" : "当日";

  const warmReasons = [], coldReasons = [], narrowReasons = [], wideReasons = [];
  const cards = [];
  const CP = P.capture_progress || null;
  const cpUp = CP && CP.upper_air, cpLc = CP && CP.lowcloud, cpPh = CP && CP.physics;
  const totalSt = (CP && CP.total_stations) || 49;

  // 1) 低空层结稳定度 T925(14h) - T850(14h)
  const lapse = P.lapse_925_850_14h_c;
  let lapseTag = "无数据", lapseTone = "neutral", lapseDesc = "待高空存档";
  if(lapse != null){
    if(lapse >= 5.5){
      lapseTag = "偏暖"; lapseTone = "warm";
      lapseDesc = "对流混合顺畅，偏暖";
      warmReasons.push("层结偏强");
    } else if(lapse <= 2.5){
      lapseTag = "偏冷"; lapseTone = "cold";
      lapseDesc = "逆温盖压制，易偏冷";
      coldReasons.push("层结逆温");
    } else {
      lapseTag = "中性"; lapseTone = "neutral";
      lapseDesc = "垂直混合常规";
    }
  }
  const lapseSub = (P.t925_14h_c != null && P.t850_14h_c != null)
    ? `925hPa ${sdTemp(P.t925_14h_c, 1, day)} / 850hPa ${sdTemp(P.t850_14h_c, 1, day)}`
    : "925hPa 对比 850hPa（14h）";
  cards.push({
    title: "层结稳定度",
    tag: lapseTag, tone: lapseTone,
    val: lapse != null ? sdTempSg(lapse, 2, day) : "—",
    sub: lapseSub,
    desc: lapseDesc,
  });

  // 2) 午后峰值边界层高度 blh_pk (11-16h max)
  const blh = P.blh_pk_m;
  let blhTag = "无数据", blhTone = "neutral", blhDesc = "待边界层存档";
  if(blh != null){
    if(blh >= 1300){
      blhTag = "偏暖"; blhTone = "warm";
      blhDesc = "通风充分，利好冲高";
      warmReasons.push("边界层深厚");
    } else if(blh <= 500){
      blhTag = "偏冷"; blhTone = "cold";
      blhDesc = "浅薄闷盖，冷湿难散";
      coldReasons.push("边界层浅薄");
    } else {
      blhTag = "中性"; blhTone = "neutral";
      blhDesc = "高度适中，交换正常";
    }
  }
  const blhSub = P.blh_vent != null
    ? `11–16h 峰值 · 通风 ${sdSg(P.blh_vent, 2)}`
    : "11–16h 最高边界层";
  cards.push({
    title: "边界层高度",
    tag: blhTag, tone: blhTone,
    val: blh != null ? `${Math.round(blh)} m` : "—",
    sub: blhSub,
    desc: blhDesc,
  });

  // 3) 分层低云量 fc_low (09-15h mean)
  const fcl = P.fc_low_09_15h_pct;
  let fclTag = "无数据", fclTone = "neutral", fclDesc = "待低云存档";
  if(fcl != null){
    if(fcl >= 55){
      fclTag = "偏冷"; fclTone = "cold";
      fclDesc = "低云厚重遮阳，易偏冷";
      coldReasons.push("低云厚重");
    } else if(fcl >= 20){
      fclTag = "轻压"; fclTone = "neutral";
      fclDesc = "局部低云遮挡";
    } else {
      fclTag = "透光"; fclTone = "warm";
      fclDesc = "低云稀薄，利好升温";
      warmReasons.push("低云稀薄");
    }
  }
  const hasMidHigh = P.fc_mid_09_15h_pct != null || P.fc_high_09_15h_pct != null;
  const fclSub = hasMidHigh
    ? `中云 ${P.fc_mid_09_15h_pct != null ? `${sdN(P.fc_mid_09_15h_pct, 0)}%` : "—"} · 高云 ${P.fc_high_09_15h_pct != null ? `${sdN(P.fc_high_09_15h_pct, 0)}%` : "—"}`
    : (P.lowcloud_source === "hourly_sky_fallback" ? "逐小时低云均值（09–15h）" : "09–15h 低云均值");
  cards.push({
    title: "低云量",
    tag: fclTag, tone: fclTone,
    val: fcl != null ? `${sdN(fcl, 0)}%` : "—",
    sub: fclSub,
    desc: fclDesc,
  });

  // 4) 预报日较差（T2m 振幅）与峰值时点偏移
  const dtr = P.t2m_dtr_c, pkHr = P.peak_local_hour, pkOff = P.peak_off_noon_h;
  const isOffPeak = pkOff != null && pkOff > 0;
  let dtrTag = "常规", dtrTone = "neutral", dtrDesc = "正常午后峰值";
  if(isOffPeak){
    dtrTag = "拉宽"; dtrTone = "wide";
    dtrDesc = "非午后峰值，误差易放大";
    wideReasons.push("非午后峰值");
  } else if(dtr != null && dtr >= 11){
    dtrTag = "大振幅"; dtrTone = "warm";
    dtrDesc = "辐射主导，升温弹性高";
    warmReasons.push("大日较差");
  } else if(dtr != null && dtr <= 5){
    dtrTag = "小振幅"; dtrTone = "cold";
    dtrDesc = "日较差窄，升温受限";
  }
  const dtrVal = (dtr != null ? sdTempDiff(dtr, 1, day) : "—")
    + (pkHr != null ? ` · ${String(pkHr).padStart(2, "0")}:00` : "");
  const dtrSub = pkHr != null
    ? `${isOffPeak ? `偏离午后 ${sdN(pkOff, 1)}h` : "正常午后窗"} · 入 P0`
    : "全天 2m 温差 · 入 P0";
  cards.push({
    title: "日较差 / 峰值",
    tag: dtrTag, tone: dtrTone,
    val: dtrVal,
    sub: dtrSub,
    desc: dtrDesc,
  });

  // 5) 高空 850hPa 日内冷暖平流 T850(15h) - T850(06h)
  const adv = P.t850_adv_day_c;
  let advTag = "无数据", advTone = "neutral", advDesc = "待 850hPa 存档";
  if(adv != null){
    if(adv >= 1.5){
      advTag = "收窄"; advTone = "narrow";
      advDesc = "暖平流下沉，误差收敛";
      narrowReasons.push("暖平流");
    } else if(adv <= -1.5){
      advTag = "拉宽"; advTone = "wide";
      advDesc = "冷平流切入，误差放大";
      wideReasons.push("冷平流");
    } else {
      advTag = "常规"; advTone = "neutral";
      advDesc = "高空平流平稳";
    }
  }
  const advSub = (P.t850_06h_c != null && P.t850_15h_c != null)
    ? `06h ${sdTemp(P.t850_06h_c, 1, day)} → 15h ${sdTemp(P.t850_15h_c, 1, day)}`
    : "15h 对比 06h 变温";
  cards.push({
    title: "850hPa 平流",
    tag: advTag, tone: advTone,
    val: adv != null ? sdTempSg(adv, 2, day) : "—",
    sub: advSub,
    desc: advDesc,
  });

  // 6) 地面预报日最大风速
  const wind = P.windspeed_10m_max_kmh, wMed = P.wind_med_kmh;
  const wRatio = (wind != null && wMed != null && wMed > 0) ? (wind / wMed) : null;
  let windTag = "无数据", windTone = "neutral", windDesc = "待风速预报";
  if(wind != null){
    if(wind >= 22 || (wRatio != null && wRatio >= 1.35)){
      windTag = "收窄"; windTone = "narrow";
      windDesc = "强风混合充分，分布集中";
      narrowReasons.push("强风混合");
    } else if(wind <= 10 || (wRatio != null && wRatio <= 0.70)){
      windTag = "拉宽"; windTone = "wide";
      windDesc = "静风微风，易局地分化";
      wideReasons.push("静风分化");
    } else {
      windTag = "常规"; windTone = "neutral";
      windDesc = "风力适中";
    }
  }
  const windSub = wMed != null
    ? `中位 ${sdN(wMed, 1)} km/h${wRatio != null ? `（${sdN(wRatio, 2)}×）` : ""} · 入 P0`
    : "10m 预报最大风 · 入 P0";
  cards.push({
    title: "日最大风速",
    tag: windTag, tone: windTone,
    val: wind != null ? `${sdN(wind, 1)} km/h` : "—",
    sub: windSub,
    desc: windDesc,
  });

  // 存档状态默认折叠为一行
  let progHtml = "";
  if(CP){
    const streamDefs = [
      { label: "风速 / 峰值偏移", obj: cpPh, stCls: "ready", badge: "入 P0" },
      { label: "层结 / 边界层 / 平流", obj: cpUp, stCls: "closed", badge: "参考" },
      { label: "低云 / 日较差", obj: cpLc, stCls: "closed", badge: "参考" },
    ];
    const dPh = (cpPh && cpPh.days_collected) || 0;
    const dUp = (cpUp && cpUp.days_collected) || 0;
    const dLc = (cpLc && cpLc.days_collected) || 0;
    const progRows = streamDefs.map(sd => {
      const o = sd.obj || {};
      const days = o.days_collected || 0;
      const todaySt = o.today_stations || 0;
      const since = o.first_date ? `${o.first_date} 起` : "";
      return `<div class="sd-priors-prog-card st-${sd.stCls}">`
        + `<div class="sd-priors-prog-top"><span>${sdEsc(sd.label)}</span><em class="sd-priors-prog-st st-${sd.stCls}">${sdEsc(sd.badge)}</em></div>`
        + `<div class="sd-priors-prog-meta"><b>${days} 天</b><span>今日 ${todaySt}/${totalSt} 站${since ? ` · ${sdEsc(since)}` : ""}</span></div>`
        + `</div>`;
    }).join("");
    progHtml = `<details class="sd-priors-fold">`
      + `<summary>数据存档 · 物理 ${dPh} 天 · 高空 ${dUp} 天 · 低云 ${dLc} 天（今日 ${Math.min((cpPh && cpPh.today_stations) || 0, totalSt)}/${totalSt} 站）</summary>`
      + `<div class="sd-priors-prog-grid">${progRows}</div>`
      + `</details>`;
  }

  // 头部简短标签
  let overallTag = "中心中性", overallColor = "#64748b";
  if(warmReasons.length > 0 && coldReasons.length === 0){
    overallTag = "中心偏暖"; overallColor = "#d97706";
  } else if(coldReasons.length > 0 && warmReasons.length === 0){
    overallTag = "中心偏冷"; overallColor = "#2563eb";
  } else if(warmReasons.length > 0 && coldReasons.length > 0){
    overallTag = "中心多空"; overallColor = "#7c3aed";
  }

  let spreadPill = "";
  if(wideReasons.length > 0 && narrowReasons.length === 0){
    spreadPill = `<span class="sd-priors-badge is-wide">宽度拉宽</span>`;
  } else if(narrowReasons.length > 0 && wideReasons.length === 0){
    spreadPill = `<span class="sd-priors-badge is-narrow">宽度收窄</span>`;
  } else if(wideReasons.length > 0 && narrowReasons.length > 0){
    spreadPill = `<span class="sd-priors-badge is-neutral">宽度互抵</span>`;
  }

  const fmtShortTs = t => t ? String(sdLocal(t, true)).slice(-5) : "";
  const srcParts = [];
  if(P.upper_air_captured_at_utc) srcParts.push(`高空 ${fmtShortTs(P.upper_air_captured_at_utc)}`);
  if(P.lowcloud_source === "ssot_forward"){
    srcParts.push(`低云 ${P.lowcloud_captured_at_utc ? fmtShortTs(P.lowcloud_captured_at_utc) : "已存"}`);
  } else if(P.lowcloud_source === "hourly_sky_fallback"){
    srcParts.push("低云 逐小时");
  }
  const srcLine = srcParts.length ? srcParts.join(" · ") : "只读参考";

  const cardsHtml = cards.map(c =>
    `<div class="sd-priors-item tone-${c.tone}">`
    + `<div class="sd-priors-item-hd"><span>${sdEsc(c.title)}</span><em class="sd-priors-tag tone-${c.tone}">${sdEsc(c.tag)}</em></div>`
    + `<b>${sdEsc(c.val)}</b>`
    + `<div class="sd-priors-sub">${sdEsc(c.sub)}</div>`
    + `<i>${sdEsc(c.desc)}</i>`
    + `</div>`
  ).join("");

  return `<div class="sd-priors${isToday ? " is-today" : ""}" style="--pr-c:${overallColor}">`
    + `<div class="sd-priors-hd">`
    + `<span class="sd-priors-title">${roleLabel}盘前物理参考`
    + `<span class="sd-priors-badge">${sdEsc(overallTag)}</span>${spreadPill}</span>`
    + `<span class="muted" style="font-size:11px">${sdEsc(srcLine)}</span>`
    + `</div>`
    + `<div class="sd-priors-grid">${cardsHtml}</div>`
    + progHtml
    + `</div>`;
}
function sdNgrRadShiftAt(radZ, G, T, stationId){
  if(radZ == null || !isFinite(radZ)) return null;
  const r = Number(radZ);
  G = G || {}; T = T || {};
  const ct = G.centre_terms || {};
  const ngrRoot = (typeof D !== "undefined" && D.p0_ngr) || {};
  const st = stationId || (typeof SD !== "undefined" && SD.station) || "";
  const ded = (G.station_dedicated && G.station_dedicated.bw != null)
    ? G.station_dedicated
    : (ct.dedicated_rad_c != null && st && ngrRoot.station_dedicated && ngrRoot.station_dedicated[st]
        ? ngrRoot.station_dedicated[st] : null);
  if(ded && ded.bw != null){
    return Number(ded.c0 ?? 0) + Number(ded.bw ?? 0) * Math.max(r, 0) + Number(ded.bc ?? 0) * Math.min(r, 0);
  }
  const rWarm = T.r_warm, rCold = T.r_cold, alpha = T.alpha_rad;
  if(rWarm == null && rCold == null) return null;
  const baseSlope = r >= 0 ? Number(rWarm ?? 0) : Number(rCold ?? 0);
  const deltaR = G.station_rad_prior != null
    ? Number(G.station_rad_prior)
    : (st && ngrRoot.station_rad_prior && ngrRoot.station_rad_prior[st] != null
        ? Number(ngrRoot.station_rad_prior[st]) : 0);
  const priorSlope = (alpha != null && isFinite(alpha) && isFinite(deltaR)) ? Number(alpha) * deltaR : 0;
  return (baseSlope + priorSlope) * r;
}
function sdRadMiniChart(pts, opts){
  const valid = pts.filter(p => opts.get(p) != null && isFinite(opts.get(p)));
  if(!valid.length) return "";
  const first = valid[0], last = valid[valid.length - 1];
  const vFirst = Number(opts.get(first)), vLast = Number(opts.get(last));
  const tot = valid.length > 1 ? vLast - vFirst : null;
  const prevV = valid.length > 1 ? Number(opts.get(valid[valid.length - 2])) : null;
  const step = prevV != null ? vLast - prevV : null;
  const d = opts.digits ?? 2;
  const eps = opts.eps ?? 0.005;
  const fmt = v => opts.signed ? sdSg(v, d) : sdN(v, d);
  const cls = v => v == null ? "" : v > eps ? "up" : v < -eps ? "down" : "";
  const head = `<div class="sd-rad-chart-hd"><b>${opts.title}</b><span>${fmt(vFirst)} → <b>${fmt(vLast)}${opts.unit || ""}</b>`
    + (tot != null ? ` · 累计 <span class="${cls(tot)}">${sdSg(tot, d)}</span>` : "")
    + (step != null ? ` · 较上次 <span class="${cls(step)}">${sdSg(step, d)}</span>` : "")
    + `</span></div>`;
  if(valid.length < 2){
    return `<div class="sd-rad-chart-card">${head}<div class="muted sd-sub">仅 1 次采集，等待下一次更新成图</div></div>`;
  }
  const vals = valid.map(p => Number(opts.get(p)));
  let loV = Math.min(...vals), hiV = Math.max(...vals);
  const refs = (opts.refs || []).filter(r => r && r.v != null && isFinite(r.v));
  refs.forEach(r => {
    if(r.includeNear && Math.abs(r.v - (loV + hiV) / 2) <= Math.max(opts.minSpan || 0.2, 0.9 * (hiV - loV))){
      loV = Math.min(loV, r.v);
      hiV = Math.max(hiV, r.v);
    }
  });
  const span = Math.max(opts.minSpan || 0.2, hiV - loV);
  const lo = opts.floorZero ? Math.max(0, loV - 0.18 * span) : loV - 0.18 * span;
  const hi = hiV + 0.22 * span;
  const W = 440, Hh = 104, pl = 40, pr = 14, pt = 15, pb = 20;
  const t0 = Date.parse(first.at), t1 = Date.parse(last.at);
  const X = (ms, idx) => t1 > t0 ? pl + (ms - t0) / (t1 - t0) * (W - pl - pr) : pl + idx / Math.max(1, valid.length - 1) * (W - pl - pr);
  const Y = v => pt + (hi - v) / Math.max(1e-6, hi - lo) * (Hh - pt - pb);
  const col = typeof opts.color === "function" ? opts.color(vLast, tot) : (opts.color || SD_COL.P0);
  let g = "";
  [lo, (lo + hi) / 2, hi].forEach(v => {
    const y = Y(v).toFixed(1);
    g += `<line x1="${pl}" x2="${W - pr}" y1="${y}" y2="${y}" stroke="var(--line)" stroke-opacity=".75"/>`
      + `<text x="${pl - 4}" y="${(Number(y) + 3.5).toFixed(1)}" text-anchor="end" font-size="9.5" fill="var(--muted)">${opts.signed ? sdSg(v, d) : v.toFixed(d)}</text>`;
  });
  refs.forEach(r => {
    if(r.v >= lo && r.v <= hi){
      const ry = Y(r.v).toFixed(1);
      g += `<line x1="${pl}" x2="${W - pr}" y1="${ry}" y2="${ry}" stroke="${r.color || "var(--muted)"}" stroke-dasharray="${r.dash || "4 3"}" stroke-opacity=".8"/>`
        + `<text x="${r.align === "left" ? pl + 3 : W - pr - 2}" y="${(Number(ry) - 2.5).toFixed(1)}" text-anchor="${r.align === "left" ? "start" : "end"}" font-size="9" fill="${r.color || "var(--muted)"}">${sdEsc(r.label)}</text>`;
    }
  });
  const xy = valid.map((p, i) => [X(Date.parse(p.at), i), Y(Number(opts.get(p))), p, Number(opts.get(p))]);
  const polyPts = xy.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const areaPts = `${xy[0][0].toFixed(1)},${(Hh - pb).toFixed(1)} ${polyPts} ${xy[xy.length - 1][0].toFixed(1)},${(Hh - pb).toFixed(1)}`;
  g += `<polygon points="${areaPts}" fill="${col}" fill-opacity=".10"/>`;
  g += `<polyline fill="none" stroke="${col}" stroke-width="2" points="${polyPts}"/>`;
  const maxIdx = vals.reduce((bi, v, i) => v > vals[bi] ? i : bi, 0);
  const minIdx = vals.reduce((bi, v, i) => v < vals[bi] ? i : bi, 0);
  const labelSet = new Set([0, maxIdx, minIdx, valid.length - 1]);
  const placedX = [];
  xy.forEach(([x, y, p, v], i) => {
    const pv = i > 0 ? vals[i - 1] : null;
    const tip = `${sdLocal(p.at, true)}（当地）· ${opts.title} ${fmt(v)}${opts.unit || ""}`
      + (pv != null ? `（较上次 ${sdSg(v - pv, d)}）` : "（首轮）")
      + (p.isP0 ? " · P0 当前在用" : "") + (p.src === "live" ? " · 看板现取" : "");
    if(p.isP0){
      g += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" fill="none" stroke="var(--amber)" stroke-width="1.5" stroke-dasharray="2 1.5"/>`;
    }
    g += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${p.isLatest ? "3.3" : "2.4"}" fill="${p.isP0 ? "var(--amber)" : col}"><title>${sdEsc(tip)}</title></circle>`;
    if(labelSet.has(i) && (i === valid.length - 1 || placedX.every(px => Math.abs(px - x) >= 38))){
      placedX.push(x);
      const ly = Math.max(pt + 8, y - 5.5);
      const anchor = x < pl + 20 ? "start" : x > W - pr - 20 ? "end" : "middle";
      g += `<text x="${x.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="${anchor}" font-size="9.5" font-weight="${p.isLatest ? "700" : "600"}" fill="${p.isLatest ? "var(--text)" : "var(--muted)"}" stroke="var(--card,#fff)" stroke-width="2.5" paint-order="stroke">${fmt(v)}</text>`;
    }
  });
  const ticks = valid.length >= 3 ? [xy[0], xy[Math.floor(xy.length / 2)], xy[xy.length - 1]] : [xy[0], xy[xy.length - 1]];
  ticks.forEach(([x, , p], idx) => {
    const anchor = idx === 0 ? "start" : idx === ticks.length - 1 ? "end" : "middle";
    g += `<text x="${x.toFixed(1)}" y="${Hh - 5}" text-anchor="${anchor}" font-size="9.5" fill="var(--muted)">${sdEsc(sdLocal(p.at, true))}</text>`;
  });
  return `<div class="sd-rad-chart-card">${head}<svg class="sd-rad-svg" viewBox="0 0 ${W} ${Hh}" role="img" aria-label="${sdEsc(opts.title)}变化趋势">${g}</svg></div>`;
}
function sdRadTrend(R, H, G, T, stationId){
  const {pts, ra, ktMean} = sdRadSeries(R, H);
  if(!pts.length) return "";
  pts.forEach((p, i) => {
    p.p0Shift = sdNgrRadShiftAt(p.radZ, G, T, stationId);
    p.deltaShift = i > 0 && p.p0Shift != null && pts[i - 1].p0Shift != null ? p.p0Shift - pts[i - 1].p0Shift : null;
  });
  const dCls = v => v == null ? "" : v > 0.005 ? "up" : v < -0.005 ? "down" : "";
  const kCls = v => v == null ? "" : v > 0.0005 ? "up" : v < -0.0005 ? "down" : "";
  const charts = [
    sdRadMiniChart(pts, {
      title: "晴空指数 Kt 曲线", unit: "", digits: 3, eps: 0.0005, minSpan: 0.04, floorZero: true,
      get: p => p.kt,
      color: v => v >= 0.50 ? "var(--amber)" : SD_COL.P0,
      refs: [
        ktMean != null ? {v: ktMean, label: `常年均值 ${ktMean.toFixed(3)}`, color: "var(--muted)", align: "left", includeNear: true} : null,
        {v: 0.50, label: "晴阴 0.50", color: "var(--amber)", align: "right", dash: "3 3"},
      ],
    }),
    sdRadMiniChart(pts, {
      title: "辐射总量曲线", unit: " MJ/m²", digits: 2, eps: 0.005, minSpan: 0.4, floorZero: true,
      get: p => p.mj,
      color: (_v, tot) => tot != null && tot > 0.02 ? "var(--amber)" : SD_COL.P0,
      refs: [
        ra && ktMean != null ? {v: ktMean * ra, label: `常年 ${(ktMean * ra).toFixed(1)}`, color: "var(--muted)", align: "left", includeNear: true} : null,
      ],
    }),
    sdRadMiniChart(pts, {
      title: "radZ 曲线", unit: "σ", digits: 2, signed: true, eps: 0.005, minSpan: 0.3,
      get: p => p.radZ,
      color: v => v >= 0 ? "var(--amber)" : SD_COL.P0,
      refs: [{v: 0.0, label: "常年 0σ", color: "var(--muted)", align: "left", includeNear: true}],
    }),
    sdRadMiniChart(pts, {
      title: "P0 纠偏曲线", unit: sdTempU(), digits: 2, signed: true, eps: 0.005, minSpan: sdIsF() ? 0.27 : 0.15,
      get: p => sdDeltaNum(p.p0Shift),
      color: v => v >= 0 ? "var(--amber)" : SD_COL.P0,
      refs: [{v: 0.0, label: `0${sdTempU()}`, color: "var(--muted)", align: "left", includeNear: true}],
    }),
  ].filter(Boolean);
  const chartsHtml = charts.length ? `<div class="sd-rad-charts-grid">${charts.join("")}</div>` : "";
  const rows = pts.slice().reverse().map(p => {
    const tags = (p.isLatest ? `<span class="sd-rad-tag latest">${p.src === "live" ? "看板现取" : "最新"}</span>` : "")
      + (p.isP0 ? `<span class="sd-rad-tag p0">P0用</span>` : "");
    const ktTxt = p.kt != null ? `<b>${sdN(p.kt, 3)}</b> <span class="muted">${p.kt >= 0.50 ? "晴天" : "阴天"}</span>` : "—";
    const dkTxt = p.deltaKt == null ? `<span class="muted">${p.delta == null ? "首轮" : "—"}</span>`
      : Math.abs(p.deltaKt) < 0.0005 ? `<span class="muted">0.000</span>`
      : `<b class="${kCls(p.deltaKt)}">${sdSg(p.deltaKt, 3)}</b>`;
    const rzTxt = p.radZ != null ? `${sdSg(p.radZ, 2)}σ` : "—";
    const shTxt = p.p0Shift != null ? `<b>${sdTempSg(p.p0Shift, 2)}</b>` : "—";
    const dmjTxt = p.delta == null ? ""
      : Math.abs(p.delta) < 0.005 ? ` <span class="muted">(0.00)</span>`
      : ` <span class="${dCls(p.delta)}">(${sdSg(p.delta, 2)})</span>`;
    return `<tr><td class="mono">${sdEsc(sdLocal(p.at, true))}${tags}</td><td class="mono">${ktTxt}</td><td class="mono">${dkTxt}</td><td class="mono">${rzTxt}</td><td class="mono">${shTxt}</td><td class="mono">${sdN(p.mj, 2)} MJ/m²${dmjTxt}</td></tr>`;
  });
  const tableHtml = sdNewestFive(
    rows,
    `<thead><tr><th>采集时间（当地）</th><th>晴空指数 Kt</th><th>Kt 较上次</th><th>对应 radZ</th><th>P0 纠偏</th><th>辐射总量（ΔMJ）</th></tr></thead>`,
    "sd-tab sd-rad-hist",
    n => `更早的 ${n} 次预测记录`,
  );
  return `<div class="sd-rad-trend">${chartsHtml}${tableHtml}</div>`;
}
function sdEvidence(day){
  const p0 = (day.stages || {})["P0"] || {}, p1 = (day.stages || {})["P1"];
  const R = p0.radiation;
  const P = day.precip;
  const G = p0.ngr || {}, ct = G.centre_terms || {};
  const T = (typeof D !== "undefined" && D.p0_ngr && D.p0_ngr.theta) || {};
  const radSer = sdRadSeries(R, day.hourly_sky);
  const lastRadPt = radSer.pts.length ? radSer.pts[radSer.pts.length - 1] : null;
  const radZ = G.radiation_standardised != null ? G.radiation_standardised : (R ? R.standardised : null);
  const liveRadZ = lastRadPt && lastRadPt.radZ != null ? lastRadPt.radZ : radZ;
  const liveKt = lastRadPt && lastRadPt.kt != null ? lastRadPt.kt : (R ? R.clearness_index : null);
  const radC = ct.radiation_c;
  const radSlopeLine = sdNgrRadFormula(G, T, radZ);
  // The label is the day's sunshine against the station's usual (the
  // receipt's side), the colour and the number are the shift: the two
  // sides' coefficients differ (0.18 / 0.06) and the shift is centred on the
  // station's average push, so a day only a little sunnier than usual still
  // shifts cooler (user 2026-10-13 「都是负数，为什么都是偏暖？」).
  const radColor = R && R.shift_c > 0 ? "var(--amber)" : R && R.shift_c < 0 ? SD_COL.P0 : "var(--muted)";
  const rad = sdEvidenceCard("辐射偏移与辐射斜率", radColor,
    R ? `<b title="今天预报日照（晴空指数）对本站常年：radZ ${sdSg(radZ,2)}σ">${sdEsc(R.side === "WARM" ? "日照多于常年" : R.side === "COLD" ? "日照少于常年" : R.side === "NEUTRAL" ? "日照同常年" : R.side || "—")}</b><b class="sd-evidence-primary" title="辐射标准分 radZ：当天预报晴空指数相对本站过去 180 天历史的标准差倍数；>0 偏晴，<0 偏阴">radZ ${sdSg(radZ,2)}σ</b>${radC != null ? `<b title="现行 P0 分布回归辐射总纠偏（见下方公式明细）">P0 纠偏 ${sdTempSg(radC, 2, day)}</b>` : ""}` : `<b>无记录</b>`,
    R ? `${sdKtHero(day, R, P, day.hourly_sky)}${sdRadZScale(liveRadZ)}${sdInvFogPanel(day, R, G, liveKt, liveRadZ)}${sdRadTotal(R, day.hourly_sky)}${sdRadTrend(R, day.hourly_sky, G, T)}<details open><summary>晴空指数与辐射斜率明细（普通站 / 盆地专属站）</summary>晴空指数 ${sdN(R.clearness_index,3)}（本站 180d 历史 ${sdN(R.clearness_mean,3)} ± ${sdN(R.clearness_sd,3)}，radZ <b>${sdSg(radZ,2)}σ</b>）${radSlopeLine}</details>` : "P0 回执没有辐射偏移记录");
  const O = sdRainObs(day);
  const fiveMin = O.madis ? `<b class="${O.madis.latest.wet ? "down" : "up"}" title="NOAA MADIS 5 分钟；本小时累计＝上一份整点报文之后的降水">5 分钟 ${sdEsc(O.madis.latest.local)} ${O.madis.latest.wet ? sdEsc(O.madis.latest.wx) : "无降水"}${O.madis.latest.accum_mm != null ? ` · 本小时累计 ${sdN(O.madis.latest.accum_mm, 2)} mm` : ""}</b>`
    : day.precip_5min && day.precip_5min.reason === "reading" ? '<b class="muted">5 分钟数据读取中</b>' : "";
  const obsLine = (!O.reported ? "<b>实况 尚无报文</b>"
    : O.wetHours ? `<b class="down">实况 已降水 ${O.wetHours} 小时</b>${O.mm != null ? `<b>报文雨量 ${sdN(O.mm, 1)} mm</b>` : ""}<b>最近 ${sdEsc(O.lastWet)}</b>`
    : `<b class="up">实况 至今无降水</b><b>最近报 ${sdEsc(O.lastAt)}</b>`) + fiveMin
    + (day.precip_sat && day.precip_sat.sum_mm != null ? `<b title="JAXA GSMaP_NOW 卫星雨量（官方），每小时结束后约 1 分钟上架；读于 ${sdEsc(sdLocal(day.precip_sat.fetched_at_utc, true))}" style="color:#2f9e44">卫星 今日已降 ${sdN(day.precip_sat.sum_mm, 1)} mm</b>` : "");
  let rain = sdEvidenceCard("云雨 · 逐小时降水：预报与实况", SD_COL.P0, `<b>预报 无记录</b>${obsLine}`, "暂无逐小时降水预报");
  const rain4 = P && P.hourly_mm && typeof P.hourly_mm === "object" ? sdRain4(Object.entries(O.hours)
    .filter(([k]) => typeof P.hourly_mm[k] === "number").map(([k, o]) => ({fc: P.hourly_mm[k] >= 0.1, ob: o.wet}))) : null;
  if(P){
    const hourLabel = v => v == null ? "—" : String(v).padStart(2,"0")+":00";
    rain = sdEvidenceCard("云雨 · 逐小时降水：预报与实况", SD_COL.P0,
      `<b class="sd-evidence-primary">预报 当日 ${sdN(P.sum_mm,1)} mm</b><b>湿小时 ${sdEsc(P.wet_hours == null ? "—" : P.wet_hours)}</b><b>首个湿小时 ${sdEsc(hourLabel(P.first_wet_hour))}</b>${obsLine}${rain4 && rain4.n ? sdRain4Line(rain4) : ""}`,
      `${sdRainSvg(P, O, day.precip_sat)}<span class="muted sd-sub" title="${sdEsc(`预报：${P.source_id} · ${P.lineage}（参考，不进任何层）\n实况：METAR/SPECI 报的天气（附近 VC 不算本站）与近时降水 RE 组；雨量只有报文写了才有（美国 ASOS 备注 P 组，台湾 RA AMT）${O.madis ? "；美国站另有 NOAA MADIS 每 5 分钟的天气与累计雨量（优先采用）" : ""}`)}">预报取于 ${sdLocal(P.captured_at_utc,true)} · 来源 ⓘ</span>`);
  }
  // User 2026-12-04: 第一排独占 辐射偏移与辐射斜率；第二排左 云雨 · 逐小时降水、右 市场趋势
  // User 2026-12-05: 当日 TAF 放入「预测（盘前预报）」；.sd-sky-slot 支持最高优独立快刷就地更新
  // User 2026-12-06: 下方 WRF 曲线已移入上方「模型概率」WRF 卡片，不再在底部重复展示
  // User 2026-12-08: SEB-BSM 看板改用原生 Shadow DOM 直接渲染（无 iframe）
  // User 2026-12-09: P1 概率（P0＋SEB）置于「SEB-BSM 盘中物理状态机与时间轴」下方；
  // 「实况偏移线」与「SEB-BSM×P1 众数混合线」合并为独立「执行层」板块置于其下方。
  const activeP1Ver = (((day.stages || {})["P1"] || {}).version) || (typeof curP1Ver === "function" ? curP1Ver() : "P1");
  const sebNativeSub = day.role === "yesterday"
    ? `Stage-A × SEB-BSM 深度融合（${sdEsc(activeP1Ver)}）· 昨日已收口盘中状态机与逐报时间轴归档`
    : `Stage-A × SEB-BSM 深度融合（${sdEsc(activeP1Ver)}）· 实时日照/云雨/风向/高空推演今日最高温（卡片主显结论，内附全部术语白话说明）`;
  const sebNativeSection = (day.role === "today" || day.role === "yesterday")
    ? `<section class="sd-box sd-box-seb" style="margin-top:10px"><div class="sd-box-h">SEB-BSM 盘中物理状态机与时间轴 <small>${sebNativeSub}</small></div><div class="sd-seb-native-host" data-seb-day="${sdEsc(day.event_date)}" data-seb-role="${sdEsc(day.role || "")}"></div></section>`
    : "";
  const p1HeroHtml = (day.available && typeof sdP1HeroCard === "function") ? sdP1HeroCard(day) : "";
  const p1Section = p1HeroHtml
    ? `<section class="sd-box sd-box-p1" style="margin-top:10px">${p1HeroHtml}</section>`
    : "";
  const obsHtml = typeof sdObsShiftPanel === "function" ? sdObsShiftPanel(day) : "";
  const execObsS = ((typeof D !== "undefined" && D && D.obs_vs_fc_shift_lane && D.obs_vs_fc_shift_lane.settings) || ((day.obs_vs_fc_shift || {}).settings) || {});
  const execSebS = ((typeof D !== "undefined" && D && D.seb_edge_stop_lane && D.seb_edge_stop_lane.settings) || {});
  const execEnableB = execObsS.enable_sub_lane_b !== false;
  const execTauPosA = execObsS.min_tau_pos_a != null ? Number(execObsS.min_tau_pos_a) : 0.35;
  const execTauNegA = execObsS.min_tau_neg_a != null ? Number(execObsS.min_tau_neg_a) : execTauPosA;
  const execMaxTauA = execObsS.max_tau_a != null ? Number(execObsS.max_tau_a) : 0.50;
  const execTauATxt = execTauPosA === execTauNegA
    ? `τ∈[${execTauPosA},${execMaxTauA})`
    : `热[${execTauPosA},${execMaxTauA})/冷[${execTauNegA},${execMaxTauA})`;
  const execATags = [
    execObsS.enable_p0_variance_precision_ratio_a ? `0参方差精度比 ${execObsS.p0_variance_cap_at_bucket_width_a ? "I-1b" : "I-1a"}` : "",
    (execObsS.cold_upper_cushion_sigma_k_a != null && Number(execObsS.cold_upper_cushion_sigma_k_a) > 0) ? `冷上界≥${Number(execObsS.cold_upper_cushion_sigma_k_a)}σ` : "",
    execObsS.forbid_open_tail_bucket_a ? "禁开口桶" : "",
    execTauATxt,
    execObsS.taker_require_min_order_shares_a === false ? "吃单免5股" : "原生≥5股",
    "P_seb单桶",
  ].filter(Boolean).join(" · ");
  const execInv1BTxt = execSebS.mode_inversion_1b_veto_to_2b
    ? (execSebS.mode_inversion_1b_bayes_kelly_bypass ? "1B倒挂(π_Bayes不跌直通)/乘积占优" : "1B倒挂/乘积占优")
    : (execSebS.require_bayes_product_dominance_1b ? "1B乘积占优" : "1B");
  const exec2BTxt = execSebS.enable_2b_cover === false ? "" : (execSebS.enable_zero_magic_2b_v_bracket ? " + 2B V型括号 B5a" : " + 2B");
  const execSubHdr = execEnableB
    ? `早盘偏移A（${execATags}）→ 众数桶车道（纯P1 ${execInv1BTxt}${exec2BTxt} + 止损）→ 双桶兜底车道（纯P1双桶让行）`
    : `早盘偏移A（${execATags}）+ 众数桶车道（纯P1 · ${execInv1BTxt}${exec2BTxt} + 止损）`;
  const execSection = obsHtml
    ? `<section class="sd-box sd-box-exec" style="margin-top:10px"><div class="sd-box-h">执行层 <small>${execSubHdr}</small></div>${obsHtml}</section>`
    : "";
  const tropicalHtml = typeof sdTropicalRules === "function" ? sdTropicalRules(day) : "";
  const priorsHtml = typeof sdPremarketPriorsPanel === "function" ? sdPremarketPriorsPanel(day) : "";
  return `<section class="sd-box sd-box-forecast"><div class="sd-box-h">预测（盘前预报） <small>辐射偏移与斜率${priorsHtml ? " · 盘前物理先验" : ""} · 云雨逐小时降水 · 市场趋势 · 当日 TAF${tropicalHtml ? " · 热带规律" : ""}</small></div><div class="sd-evidence-top">${rad}</div>${priorsHtml}<div class="sd-evidence-row2">${rain}${sdMarketTrendCard(day)}</div>${sdTafDayCard(day)}${tropicalHtml}</section><div class="sd-sky-slot" data-sky-day="${sdEsc(day.event_date)}">${sdSky(day)}</div>${sebNativeSection}${p1Section}${execSection}`;
}
// Newest five rows shown, the rest folded (user 2026-10-09「只显示最近最新的5条，
// 其他默认折叠」): ``rows`` are already newest first.
function sdNewestFive(rows, head, cls, label){
  const first = rows.slice(0, 5), rest = rows.slice(5);
  const olderHtml = rest.length
    ? (typeof lazyDetails === "function"
      ? lazyDetails(`<span class="muted">${label(rest.length)}</span>`,
          () => `<div class="scroll"><table class="${cls}">${head}<tbody>${rest.join("")}</tbody></table></div>`,
          'class="sd-older"')
      : `<details class="sd-older"><summary class="muted">${label(rest.length)}</summary><div class="scroll"><table class="${cls}">${head}<tbody>${rest.join("")}</tbody></table></div></details>`)
    : "";
  return `<div class="scroll"><table class="${cls}">${head}<tbody>${first.join("")}</tbody></table></div>${olderHtml}`;
}
function sdSatelliteGap(sat, hour){
  const reason = sat.reason || "";
  const failed = Boolean(reason && reason !== "day_not_started");
  const overdue = hour == null ? (sat.late_hours || []).length > 0 : (sat.late_hours || []).includes(Number(hour));
  const word = failed ? "采集异常" : reason === "day_not_started" ? "尚未开始" : overdue ? "超期未取" : "等待到货";
  const detail = (failed ? `本机未取得日照；最近采集错误：${reason}`
    : reason === "day_not_started" ? "事件日尚未开始，还没有该日实测日照"
    : overdue ? "已超过预期到货时间，但本机仍未取得该小时日照；这不能证明上游尚未发布"
    : `等待该小时日照进入本机缓存；${sat.via || "按卫星产品的发布时差检查"}`)
    + (sat.newest_hour_utc ? `；本机最近缓存的小时起点 ${sdLocal(sat.newest_hour_utc, true)}（当地）` : "");
  return {word, detail, failed};
}
function sdSatelliteGapCell(sat, hour){
  const gap = sdSatelliteGap(sat, hour);
  return `<span class="${gap.failed ? "down" : "muted"}" title="${sdEsc(gap.detail)}">${gap.word}</span>`;
}
function sdNightSummary(reports, endMin){
  const clock = min => `${String(Math.floor(min / 60)).padStart(2, "0")}:${String(min % 60).padStart(2, "0")}`;
  const range = (values, digits, unit) => {
    const lo = sdN(Math.min(...values), digits), hi = sdN(Math.max(...values), digits);
    return lo === hi ? lo + unit : `${lo}–${hi}${unit}`;
  };
  let conclusion = "暂无符合时段与太阳高度角条件的实况。";
  let evidence = "";
  let impact = "暂无法判断夜间天气会怎样影响白天最高温。";
  if(reports.length){
    const n = reports.length, first = reports[0], last = reports[n - 1];
    const data = reports.map(({obs: o}) => {
      const wx = (o.weathers || []).filter(v => !/^附近|^VC/.test(v)).join(" ");
      const dep = Number.isFinite(o.temp_c) && Number.isFinite(o.dew_c) ? o.temp_c - o.dew_c : null;
      return {
        ...o, dep,
        fog: /雾|\b(?:FZ|MI|BC|PR)?FG\b|\bBR\b/.test(wx),
        haze: /霾|浮尘|烟|\b(?:HZ|FU|DU|SA)\b/.test(wx),
        wet: o.precip && (!o.weathers?.length || /雨|雪|冰雹|\b[+\-]?(?:(?:TS|FZ|SH)?(?:RA|DZ|SN|GR|GS|PL|SG|UP))+\b/.test(wx)),
        humid: Number.isFinite(dep) && dep >= 0 && dep <= 1.5 && o.rh_pct >= 88,
      };
    });
    const values = key => data.map(o => o[key]).filter(Number.isFinite);
    const temps = values("temp_c"), dew = values("dew_c"), rh = values("rh_pct");
    const cloud = values("cloud_cover_low"), vis = values("visibility_m");
    const count = check => data.filter(check).length;
    const fog = count(o => o.fog), haze = count(o => o.haze), wet = count(o => o.wet);
    const humid = count(o => o.humid), overcast = count(o => o.cloud_cover_low >= 0.75);
    const signal = [];
    const tu = typeof sdTempU === "function" ? sdTempU() : "°C";
    const tArr = arr => typeof sdTempNum === "function" ? arr.map(v => sdTempNum(v)) : arr;
    const tFmt = (v, d) => typeof sdTemp === "function" ? sdTemp(v, d) : `${sdN(v, d)}°C`;
    if(temps.length){
      const start = temps[0], end = temps[temps.length - 1];
      if(temps.length > 1 && Math.max(...temps) - Math.min(...temps) <= 1){
        const atEnd = temps.filter(t => Math.abs(t - end) < 0.05).length;
        signal.push(atEnd === temps.length ? `所报气温稳定在 ${tFmt(end, 1)}` : atEnd * 4 >= temps.length * 3
          ? `气温多在 ${tFmt(end, 1)}（${atEnd}/${temps.length} 条，范围 ${range(tArr(temps), 1, tu)}）`
          : `气温波动小（${range(tArr(temps), 1, tu)}）`);
      } else {
        const trend = Math.abs(end - start) >= 1 ? `，从 ${tFmt(start, 1)} ${end < start ? "降至" : "升至"} ${tFmt(end, 1)}` : "";
        signal.push(`气温 ${range(tArr(temps), 1, tu)}${trend}`);
      }
    }
    if(rh.length) signal.push(`相对湿度 ${range(rh, 0, "%")}`);
    if(dew.length) signal.push(`露点 ${range(tArr(dew), 1, tu)}`);
    if(humid) signal.push(`高湿近饱和 ${humid}/${n} 条`);
    if(fog || haze) signal.push([fog ? `雾或轻雾 ${fog}/${n} 条` : "", haze ? `霾或浮尘等 ${haze}/${n} 条` : ""].filter(Boolean).join("、"));
    if(vis.length){
      const end = vis[vis.length - 1], change = end - vis[0];
      signal.push(Math.abs(change) >= 500
        ? `能见度由 ${sdN(vis[0] / 1000, 1)} km ${change < 0 ? "降至" : "升至"} ${sdN(end / 1000, 1)} km`
        : `能见度 ${range(vis.map(v => v / 1000), 1, " km")}`);
    }
    if(cloud.length) signal.push(`报文低云 ${range(cloud.map(v => 100 * v), 0, "%")}${overcast ? `（${overcast}/${n} 条覆顶）` : ""}`);
    if(wet) signal.push(`降水 ${wet}/${n} 条`);
    const stable = temps.length >= 3 && Math.max(...temps) - Math.min(...temps) <= 1;
    evidence = `当地 ${clock(first.min)}${n > 1 ? `–${clock(last.min)}` : ""} · ${n} 条报文${signal.length ? ` · ${signal.join("，")}` : ""}`;

    const recent = data.slice(-2);
    const nearBoundary = n >= 2 && endMin - last.min <= 90 && last.min - first.min >= 60
      && last.min - reports[n - 2].min <= 120;
    const delta = temps.length >= 2 ? temps[temps.length - 1] - temps[0] : null;
    const clear = o => !o.fog && !o.haze && o.visibility_m >= 8000 && o.cloud_cover_low != null && o.cloud_cover_low <= 0.20;
    const persistentFog = recent.every(o => o.fog);
    const visWorsened = vis.length >= 2 && Number.isFinite(data[n - 1].visibility_m) && vis[0] - vis[vis.length - 1] >= 500;
    const mostlyClear = count(clear) * 2 > n;
    const wellSampled = n >= 3 && last.min - first.min >= 120;
    conclusion = "观测覆盖有限，暂难判断夜间变化是否持续。";
    if(wellSampled){
      if(stable && humid * 2 > n && fog * 2 > n){
        conclusion = `${delta < 0 ? "夜间小幅降温后趋稳" : "夜间气温起伏小"}，气温贴近露点，近饱和与多次报雾符合湿夜中冷却受限的表现。凝结释热可能减慢进一步降温。${nearBoundary && persistentFog && visWorsened ? "临近日出能见度仍在变差，雾有延续迹象。" : ""}`;
      } else if(stable && overcast * 2 > n){
        conclusion = "夜间温度起伏小，多份报文显示低云覆顶。云层可能削弱地面夜间辐射冷却，同时给日出后的升温留下遮蔽风险。";
      } else if(delta <= -1 && mostlyClear){
        conclusion = "夜间气温总体走低，少低云与较好的能见度支持地面辐射冷却的解释。白天将从较低的气温起步。";
      } else if(delta <= -1 && humid * 2 > n){
        conclusion = "降温使气温贴近露点，多份报文显示近饱和。若继续冷却，水汽更易凝结，清晨的能见度可能进一步下降。";
      } else if(delta >= 1){
        conclusion = "夜间净升温，清晨起点高于入夜观测。仅凭这些报文还不能区分暖空气输入、风的混合与云量变化各自的作用。";
      } else if(wet){
        conclusion = "夜间降水可能留下湿地表，日出后部分能量将用于蒸发，升温效率可能降低。";
      } else if(fog || haze || overcast){
        conclusion = recent.every(clear)
          ? "夜间曾有雾霾或低云遮蔽，末段转为少低云、能见度好，遮蔽已减轻。"
          : "夜间有雾霾或低云遮蔽，是否延续到日出后决定它会不会拖慢升温。";
      } else {
        conclusion = "夜间未形成持续的遮蔽或降水信号，气温变化不足以单独指向白天最高温偏高或偏低。";
      }
    }
    if(nearBoundary){
      const obscured = o => o.fog || o.haze;
      const cover = recent.every(o => o.cloud_cover_low >= 0.75);
      const foggy = recent.every(obscured);
      const damp = recent.every(o => o.humid);
      const warmingBase = Number.isFinite(last.obs.temp_c) ? `从 ${tFmt(last.obs.temp_c, 1)} 起步，` : "";
      impact = signal.length ? "末段没有足够证据确定最高温方向，日出后的日照和低云变化更关键。" : impact;
      if(foggy || cover || (recent.every(o => Number.isFinite(o.visibility_m) && o.visibility_m < 5000) && damp)){
        const shade = [foggy ? "雾霾" : "", cover ? "低云" : ""].filter(Boolean).join("和") || "低能见度与高湿";
        impact = `若${shade}延续到日出后，${warmingBase}可用于地面增温的日照会减少，升温启动可能推迟。若遮蔽持续到近午，最高温更容易受压；若早晨较快消散，白天仍有时间追温。`;
      } else if(wet){
        impact = `夜间有降水。若清晨仍有降水或地表保持湿润，蒸发耗热会拖慢升温，白天最高温可能受压；若雨停转晴，影响会减弱。`;
      } else if(recent.every(clear)){
        impact = `末段少低云且能见度好，若日出后延续，${warmingBase}地面能较快获得太阳加热。${delta <= -1 ? "清晨偏低的起点可以被日间升温部分抵消，最高温仍取决于白天日照能持续多久。" : "在云量不回升的情况下，更有利于白天冲高。"}`;
      } else if(damp){
        impact = "清晨空气接近饱和。若日出后形成或维持雾和低云，升温会推迟、白天最高温可能受压；若能见度改善且无低云，湿度本身不足以判断最高温方向。";
      } else if(fog || haze || overcast){
        impact = "夜间曾出现遮蔽，末段报文未显示连续维持。若日出后转晴，白天仍有升温空间；若雾或低云回增，最高温可能受压。";
      }
    }
  }
  return `<aside class="sd-night-summary" aria-label="夜间总结">
    <h4>夜间总结 <span>太阳高度角 &lt; 0° · 当地 00:00–08:00</span></h4>
    <p class="sd-night-conclusion">${sdEsc(conclusion)}</p>
    <p><b>对白天最高温的影响</b> ${sdEsc(impact)}</p>
    ${evidence ? `<p class="sd-night-evidence">${sdEsc(evidence)}</p>` : ""}</aside>`;
}
function sdMetarDateBar(baseDay, viewDate, opts){
  const b = String(baseDay || "").trim();
  const v = String(viewDate || b || "").trim();
  if(!b || !v) return "";
  const isHist = v !== b;
  const maxDay = (() => {
    const days = (typeof SD !== "undefined" && SD && SD.data && Array.isArray(SD.data.days)) ? SD.data.days : [];
    const ds = days.map(x => String((x && x.event_date) || "")).filter(Boolean).sort();
    const hi = ds.length ? ds[ds.length - 1] : b;
    return hi >= b ? hi : b;
  })();
  const disNext = v >= maxDay ? " disabled" : "";
  const disAll = opts && opts.loading ? " disabled" : "";
  const badge = isHist
    ? `<span class="pill sd-metar-badge" title="当前正在查看跨日期历史实况（非当前页默认日期）">历史 · ${sdEsc(v)}</span>`
    : `<span class="muted sd-metar-badge-day">${sdEsc(v)} · 全天 24h</span>`;
  return `<div class="sd-metar-nav">${badge}`
    + `<button type="button" class="sd-btn sd-metar-btn" onclick="sdSkyStepDay('${sdEsc(b)}',-1)" title="查看前一天"${disAll}>‹ 前一天</button>`
    + `<input type="date" class="sd-in sd-metar-date" value="${sdEsc(v)}" max="${sdEsc(maxDay)}" onchange="sdSkyPickDay('${sdEsc(b)}',this.value)" title="选择跨日期历史 METAR 实况"${disAll}>`
    + `<button type="button" class="sd-btn sd-metar-btn" onclick="sdSkyStepDay('${sdEsc(b)}',1)" title="查看后一天"${disNext}${disAll}>后一天 ›</button>`
    + (isHist ? `<button type="button" class="sd-btn sd-metar-btn sd-metar-back" onclick="sdSkyPickDay('${sdEsc(b)}','${sdEsc(b)}')" title="返回当前页日期 ${sdEsc(b)}">回到当日</button>` : "")
    + `</div>`;
}
function sdSkyTable(rows, _nFuture, head, _earlyRows, night, navHtml){
  const table = body => `<div class="scroll sd-sky-wrap"><table class="sd-tab sd-sky">${head}<tbody>${body.join("")}</tbody></table></div>`;
  const heading = navHtml
    ? `<div class="sd-metar-head"><h3 class="sd-t">METAR 实况</h3>${navHtml}</div>`
    : `<h3 class="sd-t">METAR 实况</h3>`;
  return `${heading}${rows.length ? table(rows) : ""}
    ${night ? sdNightSummary(night.reports, night.endMin) : ""}`;
}
const SD_REFUSAL_ZH = {
  // 实况偏移线 子车道 A / 通用
  sky_forcing_opposes: "辐射/云强迫反向",
  wind_forcing_opposes: "风场强迫反向",
  ask_outside: "卖一价超区间",
  seb_shift_lead_weak: "SEB偏移领先不足",
  seb_net_edge_low: "净边际Edge不足",
  above_leg_notional_cap: "单腿名义超上限",
  below_min_notional: "低于最小下单金额",
  below_min_size: "低于最小下单份数",
  spread_too_wide: "买卖价差过宽",
  cross_lane_seb_conflict_bucket: "与众数桶车道异桶冲突",
  cross_lane_seb_active_yield: "众数桶车道已持仓让行",
  thin_ask_depth: "卖一深度不足",
  thin_ask: "卖盘可买份数不足",
  no_ask: "盘口无卖一",
  zone_0_locked_for_hour: "本小时0桶已锁",
  obs_vs_p0_mismatch: "实况偏离方向不一致",
  cold_shift_tau_too_early: "偏冷信号过早(τ不足)",
  cold_upper_cushion_thin: "冷偏移距上界安全垫不足",
  cold_upper_cushion_inputs_missing: "冷偏移上界安全垫缺参数",
  target_is_open_tail_bucket: "目标桶为两端无界开口桶",
  max_orders_reached: "同桶订单数达上限",
  target_is_mkt_mode: "目标桶即市场众数",
  target_past_mkt_mode: "目标桶越过市场众数",
  persistence_unconfirmed: "持续性门控未确认",
  seb_posterior_below_price: "SEB后验低于卖一",
  prev_hour_evidence_missing: "上小时实况证据缺失",
  target_clamped_dead_bucket: "目标桶已被实况淘汰",
  account_equity_stale: "账户权益读数过期",
  // 双桶（子车道 B / TAKER_2B）
  pair_cost_above_cap: "双桶总成本超上限",
  pair_leg_ask_low: "双桶单腿卖一过低",
  pair_no_ask: "双桶缺卖盘",
  pair_lower_bound_unlocked: "午后下界尚未锁定",
  pair_thin_ask_1: "主桶卖盘深度不足",
  pair_thin_ask_2: "副桶卖盘深度不足",
  pair_thin_depth_for_min_q: "双桶最小量深度不足",
  pair_second_bucket_unavailable: "相邻副桶不可用",
  pair_aborted_first_leg_unfilled: "首腿未成中止双桶",
  seb_pair_edge_low: "双桶SEB净边际不足",
  pair_share_ev_low: "双桶单股EV不足",
  pair_primary_bucket_excluded: "主桶已被实况淘汰",
  pair_leg_above_notional_cap: "双桶单腿名义超上限",
  pair_above_notional_cap: "双桶总金额超上限",
  pair_below_min_notional: "双桶低于最小金额",
  pair_non_positive_min_payout: "双桶保底收益非正",
  pair_grid_illegal: "双桶价档不合法",
  // 执行 / 资金 / 挂单 / 止损
  insufficient_cash: "可用现金不足",
  daily_budget_exhausted: "车道日预算耗尽",
  attempt_cap_reached: "同桶尝试次数达上限",
  open_order: "已有未结挂单",
  maker_expired_or_cancelled: "挂单过期或撤销",
  maker_grid_illegal: "挂单价档不合法",
  maker_spread_narrow: "挂单价差过窄",
  maker_no_ask: "挂单盘口无卖一",
  maker_no_bid: "挂单盘口无买一",
  maker_bid_already_above_cap: "买一已超挂单上限",
  maker_bid_above_cap: "挂单价超上限",
  maker_bid_below_floor: "买一低于挂单下限",
  maker_would_cross_ask: "挂单将穿透卖一",
  unsent_retry_cooldown: "未发单重试冷却",
  stop_no_venue_shares: "止损无交易所持仓",
  stop_below_min_size: "止损份数不足下限",
  stop_position_read_failed: "止损读取持仓失败",
  stop_thin_bid_depth: "止损买盘深度不足",
  // 预评估 / 混合线门控
  evidence_hour_stale: "实况小时落后",
  ground_observation_report_stale: "地面报文过期",
  due_metar_report_in_transit: "正点METAR在途等待",
  envelope_behind_canonical_observation: "模型信封落后实况",
  morning_solar_tau_below_breakup: "早盘τ未达破晓门",
  outside_entry_hours: "非入场时段",
  outside_window: "非入场时段",
  already_filled_station_day: "本站日已成交",
  held: "本站日已持仓",
  v10_satellite_degraded_wait: "卫星数据退化等待",
  sat_mode_degraded_dropout: "卫星数据退化等待",
  adj_edge_below_req: "调整Edge低于门槛",
  edge_below_min: "Edge低于下限",
  dual_model_mode_mismatch: "双模众数不一致",
  mode_ask_outside: "众数卖一超区间",
  mode_spread_wide: "众数价差过宽",
  mode_p_exec_below_min: "众数P_exec低于下限",
  dual_model_confirm_failed: "双模确认未通过",
  hours_to_peak_too_early: "距峰值过早(未进峰前窗)",
  mode_hard_excluded: "众数桶已被实况淘汰",
  mode_inversion_1b_vetoed: "众数倒挂否决(转2B)",
  min5_1b_net_ev_fail: "5股取整净EV不足(1B)",
  min5_2b_net_ev_fail: "5股取整净EV不足(2B)",
  post_round_2b_min_leg_unprofitable: "双桶少股腿保底非正",
  post_round_2b_min_share_cost_high: "双桶保底单股成本超限",
  post_round_2b_cond_payout_unprofitable: "双桶条件赔付非正",
  post_round_2b_kelly_fail: "双桶凑整后凯利不足",
  mode_no_ask: "众数桶盘口无卖一",
  no_two_sided_book: "盘口缺双边报价",
  no_bucket_in_ask_spread_window: "无桶满足价差与卖一窗口",
  parallel_same_bucket_held: "同桶已持仓互斥",
  reentry_wait_next_evidence_hour: "复入等待下一实况小时",
  resting_maker_open_station_day: "本站日已有挂单",
  fok_retry_cooldown: "FOK重试冷却",
  fok_retry_wait: "FOK重试等待",
  unsent_retry_wait: "未发单重试等待",
  own_order_inflight: "已有在途订单",
  cross_lane_seb_held: "众数桶车道已持仓互斥",
  residual_station_day_held: "跨车道同站日互斥",
  book_unavailable: "盘口不可用",
  book_stale: "盘口数据过期",
  model_envelope_stale: "模型信封过期",
  sent: "已发单",
  skip: "跳过",
};
function sdRefusalZh(raw){
  const s = String(raw || "").trim();
  if(!s) return "跳过";
  const ci = s.indexOf(":");
  const head = ci >= 0 ? s.slice(0, ci).trim() : s;
  const tail = ci >= 0 ? s.slice(ci + 1).trim() : "";
  const headL = head.toLowerCase();
  if(headL === "send" || headL === "stop_send" || headL === "tp_send"){
    const px = headL === "stop_send" ? "止损" : (headL === "tp_send" ? "止盈" : "");
    const tl = tail.toLowerCase();
    if(tl.includes("fok") || tl.includes("fully filled")) return `${px}FOK吃单未满成`;
    if(tl.includes("region") || tl.includes("geoblock")) return `${px}地区限制(Geoblock)`;
    if(tl.includes("signature")) return `${px}代理签名无效`;
    if(tl.includes("not enough balance") || tl.includes("allowance")) return `${px}余额或授权不足`;
    if(tl.includes("insufficient_collateral")){
      const v = tail.split(":")[1];
      return `${px}CLOB保证金不足${v ? ` (${Number(v).toFixed(2)})` : ""}`;
    }
    if(tl.includes("collateral_evidence_unavailable")) return `${px}保证金读数不可用`;
    if(tl.includes("order_rejected")){
      const v = tail.split(":")[1];
      return `${px}交易所拒单${v ? ` (${v})` : ""}`;
    }
    if(tl.includes("unknown_post")) return `${px}发单回执未知`;
    if(tl.includes("resolved_cancelled")) return `${px}挂单已撤`;
    if(tl.includes("resolved_not_placed")) return `${px}未实际挂单`;
    return `${px}发单失败${tail ? ` (${tail})` : ""}`;
  }
  if(headL === "station_not_admitted"){
    const tl = tail.toLowerCase();
    if(tl.includes("barred")) return "站点人工禁入";
    if(tl.includes("probation")) return "站点观察期未放行";
    return "站点未放行";
  }
  if(headL === "shadow_control"){
    return tail === "zone_0" ? "0桶影子对照" : "影子对照";
  }
  if(headL === "open_order"){
    const tl = tail.toLowerCase();
    if(tl.includes("reconcile")) return "已有未结挂单(待对账)";
    if(tl.includes("submitted")) return "已有在途挂单";
    return "已有未结挂单";
  }
  const zh = SD_REFUSAL_ZH[head] || SD_REFUSAL_ZH[headL];
  if(zh) return tail ? `${zh} (${tail})` : zh;
  return s;
}
// 实况偏移线 P_seb 概率偏移门槛面板 (2026-12-09 v13 + p0_seb_bayes_v7 + B1):
// Reads calibrated B1 P_seb distribution, mode shift vs P0 base, and net edge built by
// station_day_board._obs_vs_fc_shift_view.
function sdObsShiftPanel(day){
  const O = (day || {}).obs_vs_fc_shift || {};
  const liveObsSettings = (typeof D !== "undefined" && D && D.obs_vs_fc_shift_lane && D.obs_vs_fc_shift_lane.settings) || {};
  const S = {...(O.settings || {}), ...liveObsSettings};
  const R = O.reading || {};
  const TBC = S.thresholds || {};
  const mNegBC = TBC.mod_neg != null ? Number(TBC.mod_neg) : -0.55;
  const mPosBC = TBC.mod_pos != null ? Number(TBC.mod_pos) : 0.85;
  const fmtT = v => `${Number(v) >= 0 ? "+" : "−"}${Math.abs(Number(v)).toFixed(2)}`;
  const fmtSigned = v => v == null || !isFinite(v) ? "—" : `${Number(v) >= 0 ? "+" : "−"}${Math.abs(Number(v)).toFixed(2)}`;
  const fmtPct = v => v == null || !isFinite(v) ? "—" : `${(Number(v) * 100).toFixed(1)}%`;
  const fmtSPct = v => v == null || !isFinite(v) ? "—" : `${Number(v) >= 0 ? "+" : "−"}${(Math.abs(Number(v)) * 100).toFixed(1)}%`;
  const fmtAsk = v => v == null || !isFinite(v) ? "—" : Number(v).toFixed(3);
  const fmtUsd = v => v == null || !isFinite(v) ? "—" : `$${Number(v).toFixed(Number(v) % 1 === 0 ? 0 : 1)}`;
  const fmtHrs = (arr, def) => {
    const hs = Array.isArray(arr) && arr.length ? arr.map(Number).sort((a, b) => a - b) : def;
    return hs.length > 1 && hs[hs.length - 1] - hs[0] === hs.length - 1
      ? `${String(hs[0]).padStart(2, "0")}–${String(hs[hs.length - 1]).padStart(2, "0")}h`
      : hs.map(h => `${String(h).padStart(2, "0")}h`).join("/");
  };
  const liveZonesA = new Set((S.live_zones_a || [-2, -1, 1, 2]).map(Number));
  const liveZonesB = new Set((S.live_zones_b || [0]).map(Number));
  const hasReading = Boolean(R.available);
  const hasPseb = Boolean(hasReading && R.seb_target_prob != null);
  const curZoneA = hasReading ? Number(R.zone_a ?? R.zone) : null;
  const curZoneBC = hasReading && R.zone_bc != null ? Number(R.zone_bc) : curZoneA;
  const curSBC = hasReading && R.signal_s_bc != null ? Number(R.signal_s_bc) : null;
  const zoneTone = z => z <= -2 ? "cold2" : z === -1 ? "cold1" : z === 0 ? "neutral" : z === 1 ? "warm1" : "warm2";
  const zTag = z => z > 0 ? `+${z}` : String(z);

  const minAskA = S.min_ask_a != null ? Number(S.min_ask_a) : 0.01;
  const maxAskA = S.max_ask_a != null ? Number(S.max_ask_a) : 0.76;
  const minLeadA = S.min_seb_shift_lead_a != null ? Number(S.min_seb_shift_lead_a) : 0.0;
  const minEdge10A = S.min_net_edge_10h_a != null ? Number(S.min_net_edge_10h_a) : 0.0;
  const minEdgeA = S.min_net_edge_a != null ? Number(S.min_net_edge_a) : 0.0;
  const maxSpreadA = S.max_spread_a != null ? Number(S.max_spread_a) : 0.10;
  const maxPairB = S.afternoon_max_pair_cost != null ? Number(S.afternoon_max_pair_cost) : 0.86;
  const enableB = S.enable_sub_lane_b !== false;
  const hasVarGateA = S.enable_p0_variance_precision_ratio_a === true;
  const isI1bA = S.p0_variance_cap_at_bucket_width_a === true;
  const forbidOpenTailA = S.forbid_open_tail_bucket_a === true;
  const coldCushSigKA = (S.cold_upper_cushion_sigma_k_a != null && Number(S.cold_upper_cushion_sigma_k_a) > 0) ? Number(S.cold_upper_cushion_sigma_k_a) : 0;
  const enableC = S.enable_sub_lane_c === true;
  const maxSC = S.postpeak_max_signal_s_c != null ? Number(S.postpeak_max_signal_s_c) : 0.35;
  const minCoolC = S.postpeak_min_cooling_c != null ? Number(S.postpeak_min_cooling_c) : 0.4;
  const maxTakerC = S.postpeak_max_taker_ask_c != null ? Number(S.postpeak_max_taker_ask_c) : 0.75;
  const maxMakerC = S.postpeak_max_maker_bid_c != null ? Number(S.postpeak_max_maker_bid_c) : 0.72;

  const useMuBase = String(S.baseline_a || R.baseline_a || "p0_mu_bucket").toLowerCase() === "p0_mu_bucket";
  const baseLabelShort = useMuBase ? "P0均温桶" : "P0众数";

  const initialMktInfo = (() => {
    if(R.initial_mkt_mode_bucket){
      return {bucket: String(R.initial_mkt_mode_bucket), at: R.initial_mkt_mode_at_utc || null};
    }
    const tr = (day.market && Array.isArray(day.market.trend)) ? day.market.trend : [];
    for(const item of tr){
      const m = item && item.stats && item.stats.mode;
      if(m) return {bucket: String(m), at: item.at_utc || null};
    }
    return {bucket: null, at: null};
  })();

  const zoneBucketList = (() => {
    if(!hasReading) return [];
    if(Array.isArray(R.zone_buckets) && R.zone_buckets.length) return R.zone_buckets;
    const baseBucket = R.p0_base_bucket || R.p0_mode_bucket;
    if(baseBucket && Array.isArray(day.axis) && day.axis.length){
      const ordered = day.axis.map(a => String(a.bucket || "")).filter(Boolean);
      const p0Idx = ordered.indexOf(String(baseBucket));
      const p0ModeIdx = R.p0_mode_bucket ? ordered.indexOf(String(R.p0_mode_bucket)) : -1;
      const mktIdx = R.mkt_mode_bucket ? ordered.indexOf(String(R.mkt_mode_bucket)) : -1;
      const initMktIdx = initialMktInfo.bucket ? ordered.indexOf(initialMktInfo.bucket) : -1;
      const minLiveIdx = R.min_live_bucket ? ordered.indexOf(String(R.min_live_bucket)) : 0;
      const bookBy = new Map(((day.market && day.market.book) || []).map(b => [String(b.bucket || ""), b]));
      const axisBy = new Map((day.axis || []).map(a => [String(a.bucket || ""), a]));
      const axisArr = Array.isArray(day.axis) ? day.axis : [];
      const lowerOpen = axisArr.length > 0 && axisArr[0] && axisArr[0].lo_c == null;
      const upperOpen = axisArr.length > 0 && axisArr[axisArr.length - 1] && axisArr[axisArr.length - 1].hi_c == null;
      if(p0Idx >= 0){
        return [-2, -1, 0, 1, 2].map(z => {
          const idx = p0Idx + z;
          let effIdx = idx, openTail = false;
          if(idx > ordered.length - 1 && upperOpen){ effIdx = ordered.length - 1; openTail = true; }
          else if(idx < 0 && lowerOpen){ effIdx = 0; openTail = true; }
          if(effIdx < 0 || effIdx >= ordered.length) return {z, bucket: null, ask: null, p_seb: null, p_seb_edge: null, dead: true, open_tail: false};
          const bk = ordered[effIdx];
          const row = bookBy.get(bk) || {};
          const ax = axisBy.get(bk) || {};
          const askV = row.best_ask != null ? Number(row.best_ask) : null;
          const pSebV = ax.seb != null ? Number(ax.seb) : null;
          return {
            z, bucket: bk,
            ask: askV,
            p_seb: pSebV,
            p_seb_edge: (pSebV != null && askV != null) ? (pSebV - askV) : null,
            dead: minLiveIdx >= 0 && effIdx < minLiveIdx,
            open_tail: openTail,
            is_p0_base: z === 0,
            is_p0_mode: p0ModeIdx >= 0 ? effIdx === p0ModeIdx : z === 0,
            is_seb_mode: R.seb_mode_bucket ? bk === String(R.seb_mode_bucket) : false,
            is_mkt_mode: mktIdx >= 0 && effIdx === mktIdx,
            is_initial_mkt_mode: initMktIdx >= 0 && effIdx === initMktIdx,
          };
        });
      }
    }
    return [];
  })();

  const byZ = new Map(zoneBucketList.map(x => [Number(x.z), x]));
  const orderedAll = Array.isArray(day.axis) ? day.axis.map(a => String(a.bucket || "")).filter(Boolean) : [];

  // --- Fused SEB-BSM × P1 众数混合线 (seb_edge_stop) state ---
  const HT = (typeof D !== "undefined" && D && D.seb_edge_stop_lane) || {};
  const HS = HT.settings || {}, HRT = HT.runtime || {};
  const hybStation = (typeof SD !== "undefined" && SD && (SD.station || (SD.data && (SD.data.station_id || SD.data.station)))) || "";
  const hybEvDate = (day || {}).event_date || "";
  const hybP1 = ((day || {}).stages || {}).P1 || null;
  const hybP1St = (hybP1 && hybP1.stats) || {};
  const hybSeb = (hybP1 && hybP1.seb) || {};
  const hybCx = ((day || {}).hourly_sky || {}).composite_tmax_shift || null;
  const hybCxTop = hybCx && Array.isArray(hybCx.buckets) && hybCx.buckets.length
    ? hybCx.buckets.slice().sort((a, b) => (b.p || 0) - (a.p || 0))[0] : null;
  const hybRecentAll = Array.isArray(HT.recent) ? HT.recent : [];
  const hybDayRecs = Array.isArray(O.seb_edge_stop_records) ? O.seb_edge_stop_records : [];
  const hybStationRecs = (() => {
    const byKey = new Map();
    const keyOf = r => `${String(r.evaluated_at_utc || "")}|${String(r.action || "BUY").toUpperCase()}|${String(r.bucket || "")}|${r.pair_leg_index ?? ""}`;
    if(hybStation){
      for(const r of hybRecentAll){
        if(!r || r.station_id !== hybStation) continue;
        if(hybEvDate && r.event_date !== hybEvDate) continue;
        byKey.set(keyOf(r), r);
      }
    }
    for(const r of hybDayRecs){
      if(!r) continue;
      if(hybEvDate && r.event_date && r.event_date !== hybEvDate) continue;
      const k = keyOf(r);
      const prev = byKey.get(k);
      // 实时站日接口优先补充最新订单，同时保留主看板已算好的结算盈亏字段
      byKey.set(k, prev ? {...r, realised_cost_usdc: prev.realised_cost_usdc ?? r.realised_cost_usdc, realised_pnl_usdc: prev.realised_pnl_usdc ?? r.realised_pnl_usdc, closed: prev.closed ?? r.closed, hit: prev.hit ?? r.hit, settled_bucket: prev.settled_bucket ?? r.settled_bucket} : r);
    }
    return [...byKey.values()].sort((a, b) => String(b.evaluated_at_utc || "").localeCompare(String(a.evaluated_at_utc || "")));
  })();
  const isHyb2BRec = r => Boolean(r) && (
    String(r.execution_mode || "").toUpperCase() === "TAKER_2B"
    || Boolean(r.pair_other_bucket)
    || String(r.bucket || "").includes("+")
  );
  const hybLatest = hybStationRecs.length ? hybStationRecs[0] : null;
  const hybLatest1B = hybStationRecs.find(r => !isHyb2BRec(r)) || null;
  const hybLatest2B = hybStationRecs.find(r => isHyb2BRec(r)) || null;
  const hybFilled2BRecs = hybStationRecs.filter(
    r => String(r.action || "BUY").toUpperCase() === "BUY" && isHyb2BRec(r) && Number(r.filled_shares || 0) > 0
  );
  const hybActLab = a => a === "SELL_STOP" ? "止损" : (a === "SELL_TP" ? "止盈" : "买入");
  const hybRegLab = r => r === "LOCK_CAP" ? "LOCK_CAP 锁顶" : r === "SURGE_SWING" ? "SURGE_SWING 催化" : r === "STEADY" ? "STEADY 稳态" : (r || "STEADY");

  const hybTargetBucket = (hybLatest1B && hybLatest1B.bucket) || hybP1St.mode || R.seb_mode_bucket || (hybCxTop && hybCxTop.bucket) || null;
  const hybPairBucket = (hybLatest2B && hybLatest2B.pair_other_bucket) || null;
  const hybLadder = ((day || {}).market || {}).ladder || [];
  const hybBookRows = ((day || {}).market || {}).book || [];
  const hybMRow = hybTargetBucket
    ? (hybLadder.find(x => x.bucket === hybTargetBucket) || hybBookRows.find(x => x.bucket === hybTargetBucket) || null)
    : null;
  const hybAskRaw = hybMRow ? (hybMRow.yes_ask ?? hybMRow.best_ask) : null;
  const hybBidRaw = hybMRow ? (hybMRow.yes_bid ?? hybMRow.best_bid) : null;
  const hybLiveAsk = hybLatest1B && hybLatest1B.price != null ? Number(hybLatest1B.price) : (hybAskRaw != null ? Number(hybAskRaw) : null);
  const hybLiveBid = hybBidRaw != null ? Number(hybBidRaw) : null;
  const hybLiveSpread = hybLiveAsk != null && hybLiveBid != null ? Math.max(0, hybLiveAsk - hybLiveBid) : null;
  const disK = Number(HS.disagree_penalty_k ?? 0.0);
  const bModeH = String(HS.brake_mode || "p1_entropy_brake").toLowerCase();
  const bEntH = Number(HS.brake_entropy_c ?? 0.055);
  const bLamH = Number(HS.brake_lcb_lambda ?? 0.75);
  const bC0H = Number(HS.brake_var_c0 ?? 0.06);
  const bC1H = Number(HS.brake_center_c1 ?? 0.02);
  const hybPExecDesc = bModeH === "p1_entropy_brake"
    ? `P_exec=max(0, P1−${bEntH}·H̃(P1)) [纯P1熵刹车]`
    : (bModeH === "lcb_var_brake"
      ? `P_exec=min(P1, ${(1 - bLamH).toFixed(2)}·P1+${bLamH.toFixed(2)}·P_seb)−(${bC0H.toFixed(2)}·P1(1−P1)+${bC1H.toFixed(2)}·d_c) [LCB_VAR06]`
      : `P_exec=max(0, P1−${disK.toFixed(2)}·|P1−P_seb|)`);
  const hybP1EntropyNorm = (() => {
    const probsObj = hybP1 && (hybP1.vector || hybP1.probabilities);
    if(!probsObj || typeof probsObj !== "object") return null;
    const vals = Object.values(probsObj).map(Number).filter(v => isFinite(v) && v > 0);
    if(vals.length <= 1) return 0;
    const tot = vals.reduce((a, b) => a + b, 0);
    if(!(tot > 0)) return 0;
    let ent = 0;
    for(const v of vals){
      const q = v / tot;
      if(q > 1e-12) ent -= q * Math.log(q);
    }
    return Math.max(0, Math.min(1, ent / Math.log(vals.length)));
  })();
  const sebModeProbVal = R.seb_target_prob ?? R.seb_mode_prob;
  const hybPExec = hybLatest1B && hybLatest1B.p_exec != null ? Number(hybLatest1B.p_exec)
    : (bModeH === "p1_entropy_brake" && hybP1St.mode_p != null
      ? Math.max(0, Number(hybP1St.mode_p) - bEntH * (hybP1EntropyNorm != null ? hybP1EntropyNorm : 0))
      : (hybP1St.mode_p != null && sebModeProbVal != null && hybP1St.mode === (R.seb_target_bucket || R.seb_mode_bucket)
        ? (bModeH === "lcb_var_brake"
          ? Math.max(0, Math.min(Number(hybP1St.mode_p), (1 - bLamH) * Number(hybP1St.mode_p) + bLamH * Number(sebModeProbVal)) - bC0H * Number(hybP1St.mode_p) * (1 - Number(hybP1St.mode_p)))
          : Math.max(0, Number(hybP1St.mode_p) - disK * Math.abs(Number(hybP1St.mode_p) - Number(sebModeProbVal))))
        : (hybP1St.mode_p != null ? Number(hybP1St.mode_p) : null)));
  const hybLiveEdge = hybLatest1B && (hybLatest1B.adj_edge != null || hybLatest1B.edge != null)
    ? Number(hybLatest1B.adj_edge != null ? hybLatest1B.adj_edge : hybLatest1B.edge)
    : (hybPExec != null && hybLiveAsk != null ? hybPExec - hybLiveAsk : null);
  const regTv = hybSeb.tau != null ? Number(hybSeb.tau) : (R.tau != null ? Number(R.tau) : null);
  const regCool = hybSeb.cooling_from_peak_c != null ? Number(hybSeb.cooling_from_peak_c)
    : (R.cooling_from_peak_c != null ? Number(R.cooling_from_peak_c) : null);
  const regRadF = hybSeb.rad_forcing_c != null ? Number(hybSeb.rad_forcing_c)
    : (R.sky_forcing_c != null ? Number(R.sky_forcing_c) : null);
  const regWindF = hybSeb.wind_forcing_c != null ? Number(hybSeb.wind_forcing_c)
    : (R.wind_forcing_c != null ? Number(R.wind_forcing_c) : null);
  const regUaF = hybSeb.upper_air_forcing_c != null ? Number(hybSeb.upper_air_forcing_c) : null;
  const regPLock = hybSeb.p_peak_locked != null ? Number(hybSeb.p_peak_locked) : null;
  const regIsInt = R.is_integer_metar === true;
  const regHasForcing = regRadF != null || regWindF != null || regUaF != null;
  // 仅供看板预览。实盘按候选桶分别判定方向，评估记录优先。
  const regNetF = regHasForcing ? (regRadF || 0) + (regWindF || 0) + (regUaF || 0) - Number(hybSeb.shallow_inv_forcing_c || 0) : null;
  const floor = R.min_live_bucket && hybTargetBucket === R.min_live_bucket;
  const above = R.min_live_bucket && orderedAll.includes(R.min_live_bucket)
    && orderedAll.indexOf(hybTargetBucket) > orderedAll.indexOf(R.min_live_bucket)
    && orderedAll.indexOf(hybTargetBucket) >= orderedAll.indexOf(R.p0_mu_bucket);
  const nightWarm = hybSeb.peak_regime === "NOCTURNAL_WARM_ADV" || hybSeb.post_pk_adv > 0.05;
  const coolMidMin = regIsInt ? 1.10 : 0.85;
  const coolMidTau = regIsInt ? 0.50 : 0.55;
  const lockConfirmed = regPLock != null ? regPLock >= 0.72
    : (regTv >= 0.72 && regCool >= 0.40) || (regTv >= coolMidTau && regCool >= coolMidMin);
  const anyLockHit = floor && !nightWarm && lockConfirmed;
  const warmHit = above && regNetF >= 0.15 && (regRadF >= 0.25 || regWindF >= 0.20 || regUaF >= 0.25 || regNetF >= 0.30);
  const coldHit = floor && !nightWarm && regNetF <= -0.15 && (regRadF <= -0.25 || regWindF <= -0.18 || regUaF <= -0.20 || regNetF <= -0.30);
  const anySurgeHit = warmHit || coldHit;

  const hybCurRegime = (() => {
    if(hybLatest && hybLatest.seb_regime) return String(hybLatest.seb_regime);
    if(hybSeb.regime) return String(hybSeb.regime);
    if(anyLockHit) return "LOCK_CAP";
    if(anySurgeHit) return "SURGE_SWING";
    return "STEADY";
  })();
  const usePureZeroMagic1B = HS.edge_steady == null && HS.edge_catalyst == null && HS.edge_surge == null;
  const hybGateLockLate = HS.edge_late_lock ?? 0.07;
  const hybGateLockEarly = HS.edge_catalyst ?? 0.085;
  const hybEvHourNum = R.evidence_hour != null ? Number(R.evidence_hour)
    : (hybP1 && hybP1.evidence_hour != null ? Number(hybP1.evidence_hour) : null);
  const lateLockMinTau = Number(HS.late_lock_min_tau ?? 0.75);
  const hybIsLateLock = regTv != null ? (regTv >= lateLockMinTau - 1e-9) : (hybEvHourNum != null && hybEvHourNum >= 15);
  const hybGateLock = lockConfirmed && hybIsLateLock ? hybGateLockLate : hybGateLockEarly;
  const hybGateSurge = HS.edge_surge ?? 0.115;
  const hybGateSteady = HS.edge_steady ?? 0.135;
  const steadyMinKellyF = Number(HS.steady_min_kelly_f ?? 0.28);
  const steadyWallK = Number(HS.steady_ask_depth_wall_k ?? 0.0);
  const prepeakK = Number(HS.prepeak_horizon_penalty_k ?? 0.0);
  const tauPreK = Number(HS.tau_prepeak_penalty_k ?? 0.0);
  const tauPreAnc = Number(HS.tau_prepeak_anchor ?? 0.30);
  const fkLowK = Number(HS.falling_knife_low_px_k ?? 0.35);
  const knifeK = Number(HS.knife_edge_penalty_k ?? 0.0);
  const uncensoredK = Number(HS.uncensored_sigma_penalty_k ?? 0.0);
  const spFree = Number(HS.spread_free_allowance ?? 0.04);
  const spK = Number(HS.spread_penalty_k ?? 0.35);
  const spPenLive = (hybLiveSpread != null && hybLiveSpread > spFree && spK > 0) ? spK * (hybLiveSpread - spFree) : 0;
  const steadyKellyFloor = (hybLiveAsk != null && hybLiveAsk > 0 && hybLiveAsk < 1 && steadyMinKellyF > 0)
    ? steadyMinKellyF * (1 - hybLiveAsk) : null;
  const contZeroMagicGate = steadyKellyFloor != null
    ? (steadyKellyFloor + spPenLive)
    : (steadyMinKellyF * 0.5 + spPenLive);
  const hybEdgeGate = usePureZeroMagic1B
    ? contZeroMagicGate
    : (hybCurRegime === "LOCK_CAP" ? hybGateLock
      : hybCurRegime === "SURGE_SWING" ? hybGateSurge
      : hybGateSteady);
  const h2pVal = hybSeb.hours_to_peak != null && isFinite(Number(hybSeb.hours_to_peak)) ? Number(hybSeb.hours_to_peak) : null;
  const prepeakAdd = (h2pVal != null && h2pVal > 3.0 && prepeakK > 0) ? prepeakK * (h2pVal - 3.0) : 0;
  const tauPreAdd = (regTv != null && regTv < tauPreAnc && tauPreK > 0 && !lockConfirmed) ? tauPreK * (tauPreAnc - regTv) : 0;
  const unifiedPreAdd = Math.max(prepeakAdd, tauPreAdd);
  const curBaseGate = hybCurRegime === "LOCK_CAP" ? hybGateLock : hybCurRegime === "SURGE_SWING" ? hybGateSurge : hybGateSteady;
  const steadyEffGate = (steadyKellyFloor != null && steadyKellyFloor > hybGateSteady)
    ? steadyKellyFloor : hybGateSteady;
  const steadyStakeRef = Math.max(15, 5 * Number(HS.stake_usdc ?? 3));
  const askDepthU = hybMRow && hybMRow.yes_ask_depth_usdc != null && isFinite(Number(hybMRow.yes_ask_depth_usdc))
    ? Number(hybMRow.yes_ask_depth_usdc) : null;
  const steadyWallAdd = (askDepthU != null && askDepthU > steadyStakeRef && steadyWallK > 0)
    ? steadyWallK * Math.log(askDepthU / steadyStakeRef) : 0;
  const fmtF2 = v => v == null ? "—" : `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(2)}°`;
  const _regPill = (k, v) => `<span class="sd-sg-pill"><span>${sdEsc(k)}</span><b class="mono">${sdEsc(v)}</b></span>`;
  const hybRegimeCard = usePureZeroMagic1B ? (() => {
    const curEdgePassZ = hybLiveEdge != null && hybLiveEdge >= hybEdgeGate - 1e-9;
    const curEdgeStZ = hybLiveEdge == null
      ? "待盘口"
      : (curEdgePassZ ? "✓ 连续凯利达标" : `差 ${fmtPct(hybEdgeGate - hybLiveEdge)}`);
    const curEdgeStClsZ = hybLiveEdge == null ? "" : (curEdgePassZ ? "up" : "down");
    const mktModeBkt = R.mkt_mode_bucket || null;
    const invTriggered = Boolean(HS.mode_inversion_1b_veto_to_2b && mktModeBkt && hybTargetBucket && mktModeBkt !== hybTargetBucket);
    const invBypassOn = HS.mode_inversion_1b_bayes_kelly_bypass === true;
    const invPiFloorTxt = fmtPct(Math.max(0, 1 - steadyMinKellyF));
    const zmRows = [
      {hit: curEdgePassZ, label: `唯一连续凯利方程：Edge ≥ ${fmtPct(steadyMinKellyF)}×(1−卖一) + ${fkLowK.toFixed(2)}×60m跌刀×(1−卖一) + 点差扣减`, val: steadyKellyFloor != null ? `门槛 ${fmtPct(hybEdgeGate)}` : "待卖一"},
      ...(HS.require_bayes_product_dominance_1b ? [{hit: Boolean(hybTargetBucket), label: "0参贝叶斯乘积占优门：P1(B*)·q_mid(B*) 居全活桶首位（未过自然降级 2B）", val: hybTargetBucket || "—"}] : []),
      ...(HS.mode_inversion_1b_veto_to_2b ? [{
        hit: !invTriggered && Boolean(hybTargetBucket),
        label: invBypassOn
          ? `0魔数盘口众数倒挂门：目标桶中价不落后于盘口头号活桶（倒挂→转2B；若 π_Bayes≥${invPiFloorTxt} 且 60m未跌则1B直通）`
          : "0魔数盘口众数倒挂门：目标桶中价不落后于盘口头号活桶（倒挂否决 1B 转 2B）",
        val: mktModeBkt ? (invTriggered ? (invBypassOn ? `盘口众数 ${mktModeBkt}（检 π_Bayes≥${invPiFloorTxt} 且未跌）` : `盘口众数 ${mktModeBkt}（检查倒挂）`) : `一致 (${mktModeBkt})`) : "待盘口",
      }] : []),
      ...(HS.min5_post_rounding_net_ev_filter ? [{hit: true, label: "5股凑整真净 EV 守恒门：凑满交易所 5 股并计入 0.999 回收摩擦后 EV_net > 0", val: "已启用"}] : []),
    ];
    return `<details class="sd-os-regsub">
      <summary class="sd-os-regsub-sum">
        <span class="sd-os-regcard-hl">
          <span class="muted">↳</span><b>零魔数连续凯利与结构护栏</b>
          <span class="sd-os-reg-chip">连续门 ≥${fmtPct(hybEdgeGate)}${spPenLive > 1e-6 ? ` (含点差 +${fmtPct(spPenLive)})` : ""}</span>
          <span class="sd-os-reg-st ${curEdgeStClsZ}">${sdEsc(curEdgeStZ)}</span>
          <span class="muted">纯P1熵刹车 · 零三态/厚墙魔数</span>
        </span>
        <span class="sd-os-regcard-hr"><span class="sd-os-regcard-btn"><span class="sd-lbl-open">展开护栏明细</span><span class="sd-lbl-close">收起护栏明细</span> <i class="sd-os-regcard-chev">▾</i></span></span>
      </summary>
      <div class="sd-os-reg-conds" style="padding:6px 10px">${zmRows.map(c => `<div class="sd-os-cond${c.hit ? " hit" : ""}">
        <span class="sd-os-cond-l"><i class="sd-os-cond-dot">${c.hit ? "●" : "○"}</i><span>${sdEsc(c.label)}</span></span>
        <span class="sd-os-cond-v mono">${sdEsc(c.val)}</span>
      </div>`).join("")}</div>
      <div class="sd-os-regsub-foot">
        ${_regPill("信念", hybPExecDesc)}
        ${_regPill("全凯利底线", `≥${fmtPct(steadyMinKellyF)}`)}
        ${_regPill("60m 跌刀", `k=${fkLowK.toFixed(2)}·(1−ask)`)}
        ${_regPill("点差", `超 ${fmtAsk(spFree)} ×${spK.toFixed(2)}`)}
      </div>
    </details>`;
  })() : (() => {
    const lockConds = [
      {hit: regPLock != null && anyLockHit, label: "保底桶且无夜间暖平流（锁峰概率 ≥72%，post_pk_adv ≤0.05）", val: fmtPct(regPLock)},
      {hit: regPLock == null && anyLockHit, label: `缺锁峰概率时看回落（τ≥0.72 且 ≥0.4°C，或 τ≥${coolMidTau} 且 ≥${coolMidMin}°C）`, val: fmtF2(regCool)},
      {hit: hybIsLateLock && anyLockHit, label: `确认锁顶后 τ≥${fmtPct(lateLockMinTau)}（常规 ${fmtPct(hybGateLockEarly)}，晚期 ${fmtPct(hybGateLockLate)}）`, val: ""},
    ];
    const surgeConds = [
      {hit: warmHit, label: "暖推高桶（高于下界且不低于 P0 基准，净 ≥0.15，辐射/风/高空/净任一 ≥0.25/0.20/0.25/0.30°C）", val: fmtF2(regNetF)},
      {hit: coldHit, label: "冷压保底桶（无夜间暖平流，净 ≤−0.15，辐射/风/高空/净任一 ≤−0.25/−0.18/−0.20/−0.30°C）", val: fmtF2(regNetF)},
      {hit: anySurgeHit && unifiedPreAdd > 1e-6, label: `峰前不确定性底线（max(h2p>3h k=${prepeakK.toFixed(3)}, τ<${tauPreAnc.toFixed(2)} k=${tauPreK.toFixed(2)})）`, val: h2pVal != null ? `距峰 ${h2pVal.toFixed(1)}h · +${fmtPct(unifiedPreAdd)}` : (unifiedPreAdd > 1e-6 ? `+${fmtPct(unifiedPreAdd)}` : "—")},
    ];
    const steadyConds = [
      {hit: hybCurRegime === "STEADY" && !anyLockHit, label: "未触发锁顶（LOCK_CAP 0 条命中）", val: anyLockHit ? "已锁顶" : "✓ 未锁顶"},
      {hit: hybCurRegime === "STEADY" && !anySurgeHit, label: "无同向催化（SURGE_SWING 0 条命中）", val: anySurgeHit ? "有催化" : "✓ 无催化"},
      {hit: steadyKellyFloor != null && steadyKellyFloor > curBaseGate + 1e-9,
        label: `全三态全凯利底线 ≥${fmtPct(steadyMinKellyF)}（adj_edge ≥ ${fmtPct(steadyMinKellyF)}×(1−卖一)）`,
        val: steadyKellyFloor != null ? (steadyKellyFloor > hybGateSteady + 1e-9 ? `抬至 ${fmtPct(steadyKellyFloor)}` : `${fmtPct(steadyKellyFloor)}`) : "待盘口"},
      {hit: hybCurRegime === "STEADY" && steadyWallAdd > 1e-6,
        label: `卖盘厚墙弹性（仅 STEADY：深度 > ${fmtUsd(steadyStakeRef)} 按 k=${steadyWallK.toFixed(2)} 抬门）`,
        val: askDepthU != null ? (steadyWallAdd > 1e-6 ? `${fmtUsd(askDepthU)} · +${fmtPct(steadyWallAdd)}` : `${fmtUsd(askDepthU)} · +0.0%`) : "—"},
      {hit: hybCurRegime === "STEADY" && unifiedPreAdd > 1e-6,
        label: `峰前不确定性底线（max(h2p>3h k=${prepeakK.toFixed(3)}, τ<${tauPreAnc.toFixed(2)} k=${tauPreK.toFixed(2)})）`,
        val: h2pVal != null ? `距峰 ${h2pVal.toFixed(1)}h · +${fmtPct(unifiedPreAdd)}` : "—"},
    ];
    const hybRegimeSpecs = [
      {code: "LOCK_CAP", cls: "reg-lock", name: "LOCK_CAP 锁顶", ruleHint: "保底桶且无夜间暖平流", gate: hybGateLock, conds: lockConds},
      {code: "SURGE_SWING", cls: "reg-surge", name: "SURGE_SWING 催化", ruleHint: "未锁顶且满足任一", gate: hybGateSurge, conds: surgeConds},
      {code: "STEADY", cls: "reg-steady", name: "STEADY 稳态", ruleHint: steadyEffGate > hybGateSteady + 1e-9 ? `基础 ${fmtPct(hybGateSteady)} · 全凯利抬至 ${fmtPct(steadyEffGate)}` : "默认兜底高门槛", gate: hybGateSteady, conds: steadyConds},
    ];
    const curSpec = hybRegimeSpecs.find(x => x.code === hybCurRegime) || hybRegimeSpecs[2];
    const curHits = curSpec.conds.filter(c => c.hit).map(c => c.label.split("（")[0]);
    const curHitSummary = curHits.length
      ? `触发：${curHits.join(" + ")}`
      : (hybLatest && hybLatest.seb_regime ? `实盘评估判定：${curSpec.name}` : "常规兜底判定");
    const curEdgePass = hybLiveEdge != null && hybLiveEdge >= curSpec.gate - 1e-9;
    const curEdgeSt = hybLiveEdge == null
      ? "待盘口"
      : (curEdgePass ? "✓ 达标" : `差 ${fmtPct(curSpec.gate - hybLiveEdge)}`);
    const curEdgeStCls = hybLiveEdge == null ? "" : (curEdgePass ? "up" : "down");
    const hybAddonFoot = `<div class="sd-os-regsub-foot">
      ${_regPill("信念", hybPExecDesc)}
      ${_regPill("点差", `超 ${fmtAsk(spFree)} ×${spK.toFixed(2)}`)}
      ${_regPill("刀锋 / 宽分布", `k=${knifeK.toFixed(3)} / k=${uncensoredK.toFixed(2)}`)}
      ${_regPill("峰前", `h2p:+${(prepeakK * 100).toFixed(1)}%/h · τ<${tauPreAnc.toFixed(2)}:${tauPreK.toFixed(2)}`)}
      ${_regPill("仅 STEADY 卖盘厚墙", `k=${steadyWallK.toFixed(2)}`)}
      ${_regPill("全凯利底线", `≥${fmtPct(steadyMinKellyF)}`)}
      ${_regPill("60m 跌刀", `k=${fkLowK.toFixed(2)}·(1−ask)`)}
    </div>`;
    return `<details class="sd-os-regsub">
      <summary class="sd-os-regsub-sum">
        <span class="sd-os-regcard-hl">
          <span class="muted">↳</span><b>三态 Edge 门槛</b>
          <span class="sd-os-reg-chip">${hybLatest?.seb_regime ? "最近评估" : "预览"}：${sdEsc(curSpec.name)} · 基础门 ≥${fmtPct(curSpec.gate)}</span>
          <span class="sd-os-reg-st ${curEdgeStCls}">${sdEsc(curEdgeSt)}</span>
          <span class="muted">${sdEsc(curHitSummary)}</span>
        </span>
        <span class="sd-os-regcard-hr"><span class="sd-os-regcard-btn"><span class="sd-lbl-open">展开 3 态条件</span><span class="sd-lbl-close">收起 3 态条件</span> <i class="sd-os-regcard-chev">▾</i></span></span>
      </summary>
      <div class="sd-os-regimes">${hybRegimeSpecs.map(rg => {
        const isCur = hybCurRegime === rg.code;
        const pass = hybLiveEdge != null && hybLiveEdge >= rg.gate - 1e-9;
        const stCls = hybLiveEdge == null ? "" : (pass ? "up" : "down");
        const stTxt = hybLiveEdge == null
          ? (isCur ? "待盘口" : "待机")
          : (pass ? "✓ 达标" : (isCur ? `差 ${fmtPct(rg.gate - hybLiveEdge)}` : "未达标"));
        const suppressedNote = (!isCur && rg.code === "SURGE_SWING" && anySurgeHit && hybCurRegime === "LOCK_CAP")
          ? "被锁顶覆盖"
          : "未激活";
        const condHtml = rg.conds.map(c => {
          const showHit = c.hit && (isCur || rg.code !== "STEADY");
          return `<div class="sd-os-cond${showHit ? " hit" : ""}">
            <span class="sd-os-cond-l"><i class="sd-os-cond-dot">${showHit ? "●" : "○"}</i><span>${sdEsc(c.label)}</span></span>
            <span class="sd-os-cond-v mono">${sdEsc(c.val)}</span>
          </div>`;
        }).join("");
        return `<div class="sd-os-reg ${rg.cls}${isCur ? " is-cur" : ""}">
          <div class="sd-os-reg-h"><span>${sdEsc(rg.name)}</span>${isCur ? `<i class="sd-os-reg-now">当前生效</i>` : `<i class="sd-os-reg-idle">${sdEsc(suppressedNote)}</i>`}</div>
          <div class="sd-os-reg-b mono"><span>门 ≥${fmtPct(rg.gate)} · ${sdEsc(rg.ruleHint)}</span><span class="sd-os-reg-st ${stCls}">${sdEsc(stTxt)}</span></div>
          <div class="sd-os-reg-conds">${condHtml}</div>
        </div>`;
      }).join("")}</div>${hybAddonFoot}
    </details>`;
  })();
  const hybEdgePass = hybLiveEdge != null && hybLiveEdge >= hybEdgeGate - 1e-9;
  const hybP1Mode = hybP1St.mode || null;
  const hybSebMode = R.seb_mode_bucket || (hybCxTop ? hybCxTop.bucket : null);
  const reqDualConfirm = Number(HS.min_model_confirm_edge ?? 0) > 0;
  const hybAligned = !reqDualConfirm || Boolean(hybP1Mode && hybSebMode && hybP1Mode === hybSebMode);
  const hybMinAsk = HS.min_ask ?? 0.01, baseMaxAsk = HS.max_ask ?? 0.76;
  const hybMaxAsk = String(hybTargetBucket).includes("°F") && HS.f_afternoon_start_hour != null
    && hybEvHourNum >= HS.f_afternoon_start_hour && HS.f_afternoon_max_ask > baseMaxAsk
    ? Number(HS.f_afternoon_max_ask) : baseMaxAsk;
  const hybAskOk = hybLiveAsk != null && hybLiveAsk >= hybMinAsk - 1e-9 && hybLiveAsk <= hybMaxAsk + 1e-9;
  const hybHrs = HS.entry_local_hours || [10, 11, 12, 13, 14, 15, 16, 17];
  let hybLiveReason = `等待窗口 (${fmtHrs(hybHrs, [10, 17])})`;
  if(!hybTargetBucket || hybPExec == null){
    hybLiveReason = "等待 P1/P_seb 分布";
  } else if(hybLiveAsk == null){
    hybLiveReason = "等待盘口卖一";
  } else if(hybLiveAsk < hybMinAsk - 1e-9){
    hybLiveReason = `卖一 ${fmtAsk(hybLiveAsk)} < ${hybMinAsk.toFixed(2)}`;
  } else if(hybLiveAsk > hybMaxAsk + 1e-9){
    hybLiveReason = `卖一 ${fmtAsk(hybLiveAsk)} > ${hybMaxAsk.toFixed(2)}`;
  } else if(hybLiveEdge != null && hybLiveEdge < hybEdgeGate - 1e-9){
    hybLiveReason = `Edge ${fmtSPct(hybLiveEdge)} < 门 ${fmtPct(hybEdgeGate)}`;
  } else if(!hybAligned && hybP1Mode && hybSebMode){
    hybLiveReason = `双模分歧 (${hybP1Mode}/${hybSebMode})`;
  } else {
    hybLiveReason = "已过门槛 · 待评估";
  }
  let hybVerdictTxt = hybLiveReason;
  let hybVerdictCls = (hybEdgePass && hybAskOk && hybAligned) ? "up" : "";
  if(hybLatest1B){
    if(Number(hybLatest1B.filled_shares) > 0){
      hybVerdictTxt = `${hybActLab(hybLatest1B.action)}成 ${Number(hybLatest1B.filled_shares).toFixed(1)}股`;
      hybVerdictCls = "up";
    } else if(hybLatest1B.sent){
      hybVerdictTxt = `已发单 · ${hybLatest1B.execution_mode || "TAKER_1B"}`;
      hybVerdictCls = "up";
    } else {
      hybVerdictTxt = hybLatest1B.refusal ? sdRefusalZh(hybLatest1B.refusal) : "跳过";
      hybVerdictCls = "";
    }
  } else if(hybFilled2BRecs.length > 0){
    hybVerdictTxt = "未触发 · 已降级由 2B 成交";
    hybVerdictCls = "";
  }
  const hybStatePill = HS.enabled === true
    ? `<span class="pill up" title="众数桶车道实盘开启">众数桶 实盘</span>`
    : HS.enabled === false ? `<span class="pill" title="众数桶车道已关闭">众数桶 已关</span>` : "";
  const hybPausePill = HRT.live_pause_present ? `<span class="pill amber">急停</span>` : "";
  const hybConsensusBadge = reqDualConfirm && (hybP1Mode || hybSebMode)
    ? (hybAligned
        ? `<span class="sd-os-badge sd-os-warm1" style="--os-c:var(--green,#1f883d);background:rgba(46,160,67,.12);border-color:rgba(46,160,67,.38)">双模同桶 <b class="mono">${sdEsc(hybP1Mode)}</b></span>`
        : `<span class="sd-os-badge sd-os-neutral">双模 P1 <b class="mono">${sdEsc(hybP1Mode || "—")}</b> / P_seb <b class="mono">${sdEsc(hybSebMode || "—")}</b></span>`)
    : "";
  const hybEdgeBarPct = hybLiveEdge == null ? 0 : Math.max(0, Math.min(100, (hybLiveEdge / 0.25) * 100));
  const hybGateBarPct = Math.max(4, Math.min(96, (hybEdgeGate / 0.25) * 100));
  const hybGateTagShort = usePureZeroMagic1B ? "连续凯利" : hybCurRegime;
  const hybMiniGauge = `<span class="sd-os-mgauge" title="${sdEsc(`P_exec ${fmtPct(hybPExec)} − 卖一 ${fmtAsk(hybLiveAsk)} = Edge ${fmtSPct(hybLiveEdge)}（当前${usePureZeroMagic1B ? "连续凯利" : hybRegLab(hybCurRegime)}门槛 ${fmtPct(hybEdgeGate)}）`)}"><span class="sd-os-mgauge-fill${hybEdgePass ? " pass" : ""}" style="display:block;width:${hybEdgeBarPct.toFixed(1)}%"></span><span class="sd-os-mgauge-gate" style="left:${hybGateBarPct.toFixed(1)}%"></span></span>`;
  const hybChipVerdict = hybVerdictTxt.startsWith("Edge ") ? "Edge 不足" : hybVerdictTxt;
  const chipM = `<span class="sd-os-fchip lane-m"><span class="sd-os-ftag">众数桶</span>P_exec(<b>${sdEsc(hybTargetBucket || "—")}</b>) <b>${fmtPct(hybPExec)}</b> · 卖一 <b>${fmtAsk(hybLiveAsk)}</b><span class="sd-os-fsep">|</span><span>Edge <b class="${hybEdgePass ? "up" : ""}">${fmtSPct(hybLiveEdge)}</b> / 门 ${fmtPct(hybEdgeGate)} (${sdEsc(hybGateTagShort)}) ${hybMiniGauge}</span><span class="sd-os-fsep">|</span><span class="sd-os-fsub">止损 <b>${HS.enable_stop_loss === false ? "关" : "开"}</b> · <b>${sdEsc(hybChipVerdict)}</b></span></span>`;

  const zones = [
    {z: -2, label: "深冷偏移", desc: `P_seb 众数 ≤ ${baseLabelShort} − 2 档`},
    {z: -1, label: "偏冷偏移", desc: `P_seb 众数 = ${baseLabelShort} − 1 档`},
    {z: 0,  label: "众数一致", desc: `P_seb 众数 = ${baseLabelShort}（0 桶对照）`},
    {z: 1,  label: "偏暖偏移", desc: `P_seb 众数 = ${baseLabelShort} + 1 档`},
    {z: 2,  label: "强暖偏移", desc: `P_seb 众数 ≥ ${baseLabelShort} + 2 档`},
  ];
  const colIdxOf = bkt => {
    if(!bkt) return -99;
    const s = String(bkt);
    for(let i = 0; i < zones.length; i++){
      const zb = byZ.get(zones[i].z);
      if(zb && zb.bucket === s) return i;
    }
    if(orderedAll.length && byZ.get(0) && byZ.get(0).bucket){
      const bi = orderedAll.indexOf(s);
      const p0i = orderedAll.indexOf(byZ.get(0).bucket);
      if(bi >= 0 && p0i >= 0) return bi < p0i - 2 ? 0 : (bi > p0i + 2 ? 4 : -99);
    }
    return -99;
  };

  // 5-zone probability scale (replaces legacy S5 temperature ruler)
  const hasTopTempCards = Boolean(hasReading && zoneBucketList.length);
  const scaleCells = zones.map(item => {
    const zb = byZ.get(item.z) || {};
    const active = curZoneA === item.z;
    const roleA = liveZonesA.has(item.z) ? "A 概率实盘" : (item.z === 0 && S.record_zone_zero_control !== false ? "A 0桶对照" : "A 停");
    const roleB = enableB ? (liveZonesB.has(item.z) ? " · B 双桶" : " · B 停") : "";
    const pVal = zb.p_seb != null ? Number(zb.p_seb) : null;
    const edgeVal = zb.p_seb_edge != null ? Number(zb.p_seb_edge) : null;
    let meter = "";
    if(pVal != null && !zb.dead){
      const pos = Math.max(4, Math.min(96, pVal * 100));
      meter = `<div class="sd-os-meter" title="${sdEsc(`该档 P_seb 概率 = ${fmtPct(pVal)}`)}"><i style="left:${pos.toFixed(1)}%"></i></div>`;
    }
    const probLine = zb.dead
      ? (hasTopTempCards ? "" : "已排除")
      : (pVal != null
        ? `P_seb ${fmtPct(pVal)}${edgeVal != null ? ` · 边际 ${fmtSPct(edgeVal)}` : ""}`
        : item.desc);
    return `<div class="sd-os-zone sd-os-${zoneTone(item.z)}${active ? " on" : ""}" title="${sdEsc(`${zTag(item.z)} ${item.label}：${item.desc}；${roleA}${roleB}`)}">
      <div class="sd-os-zh"><b class="mono">${zTag(item.z)}</b><span>${sdEsc(item.label)}</span>${active ? `<i class="sd-os-now">当前</i>` : ""}</div>
      ${probLine ? `<div class="sd-os-zr mono">${sdEsc(probLine)}</div>` : ""}
      <div class="sd-os-zm muted">${sdEsc(roleA + roleB)}</div>${meter}
    </div>`;
  }).join("");

  const waitReasonMap = {
    no_ladder: "等待市场梯子",
    no_p0: "等待 P0 分布",
    no_delta_v10: "等待当日 P_seb 物理证据",
    no_market: "等待实时盘口",
  };
  const sebModeB = R.seb_mode_bucket || R.target_a_bucket || "—";
  const sebTargetP = R.seb_target_prob != null ? Number(R.seb_target_prob) : null;
  const sebBaseP = R.seb_p0_base_prob != null ? Number(R.seb_p0_base_prob) : null;
  const sebLead = R.seb_shift_lead != null ? Number(R.seb_shift_lead) : null;
  const netEdgeA = R.target_a_net_edge != null ? Number(R.target_a_net_edge) : null;
  const reqEdgeA = R.target_a_req_edge != null ? Number(R.target_a_req_edge) : minEdgeA;
  const edgeTone = netEdgeA == null ? "neutral" : (netEdgeA >= reqEdgeA - 1e-9 ? "warm1" : "cold1");

  const statusBadge = hasReading
    ? (hasPseb
        ? `<span class="sd-os-badge sd-os-${zoneTone(curZoneA)}">P_seb 众数 <b class="mono">${sdEsc(sebModeB)}</b> (${fmtPct(sebTargetP)}) · <b>${zTag(curZoneA)} ${sdEsc(R.zone_label_a || R.zone_label || "")}</b></span>`
          + (curZoneA !== 0 && netEdgeA != null
              ? ` <span class="sd-os-badge sd-os-${edgeTone}">净边际 <b class="mono">${fmtSPct(netEdgeA)}</b> (门槛 ≥${fmtPct(reqEdgeA)})</span>`
              : (curZoneA === 0 ? ` <span class="sd-os-badge sd-os-neutral">0 桶对照 · 未偏离 ${sdEsc(baseLabelShort)}</span>` : ""))
        : `<span class="sd-os-badge sd-os-${zoneTone(curZoneA)}">${zTag(curZoneA)} ${sdEsc(R.zone_label_a || "")}</span>`)
    : `<span class="sd-os-badge sd-os-neutral muted">${sdEsc(waitReasonMap[R.reason] || "等待 P_seb 读数")}</span>`;
  const laneStatePill = enableB
    ? (S.enabled === true
      ? `<span class="pill up" title="早盘偏移A / 双桶兜底车道 实盘开启">早盘A/双桶兜底 实盘</span>`
      : S.enabled === false ? `<span class="pill" title="早盘偏移A / 双桶兜底车道 已关闭">早盘A/双桶兜底 已关</span>` : "")
    : (S.enabled === true
      ? `<span class="pill up" title="早盘偏移A 实盘开启（双桶兜底已关停）">早盘偏移A 实盘</span>`
      : S.enabled === false ? `<span class="pill" title="早盘偏移A 已关闭">早盘偏移A 已关</span>` : "");

  const targetBSet = new Set(Array.isArray(R.target_b_buckets) ? R.target_b_buckets.map(String) : []);
  const evH = R.evidence_hour != null ? Number(R.evidence_hour) : (hybP1 && hybP1.evidence_hour != null ? Number(hybP1.evidence_hour) : null);
  const baseHrsAList = (S.entry_local_hours_a || [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17]).map(Number).filter(Number.isFinite).sort((a, b) => a - b);
  const hrsB = new Set((S.entry_local_hours_b || [9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]).map(Number));
  const hrsC = new Set((S.entry_local_hours_c || []).map(Number));
  const hrsM = new Set(hybHrs.map(Number));
  const skyRows = (day.hourly_sky && Array.isArray(day.hourly_sky.rows)) ? day.hourly_sky.rows : [];
  const tauByH = new Map();
  for(const sr of skyRows){
    if(sr && sr.hour != null && sr.solar_tau != null && isFinite(Number(sr.solar_tau))){
      tauByH.set(Number(sr.hour), Number(sr.solar_tau));
    }
  }
  const tPeakEst = (evH != null && h2pVal != null) ? (evH + h2pVal) : null;
  const fmtHM = hf => {
    if(hf == null || !isFinite(hf)) return "—";
    const clamped = Math.max(0, Math.min(23.99, hf));
    const hh = Math.floor(clamped);
    const mm = Math.round((clamped - hh) * 60);
    return mm >= 60
      ? `${String(Math.min(23, hh + 1)).padStart(2, "0")}:00`
      : `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
  };
  const tauCrossHour = (targetTau, hMin, hMax) => {
    if(targetTau == null || !isFinite(Number(targetTau)) || !tauByH.size) return null;
    const tgt = Number(targetTau);
    const sortedH = [...tauByH.keys()].filter(h => h >= 0 && h <= 23).sort((a, b) => a - b);
    for(let i = 0; i < sortedH.length; i++){
      const h = sortedH[i], tv = tauByH.get(h);
      if(tv >= tgt - 1e-9){
        if(i > 0){
          const hp = sortedH[i - 1], tp = tauByH.get(hp);
          if(tp < tgt && tv > tp + 1e-9){
            const frac = (tgt - tp) / (tv - tp);
            return Math.max(hMin, Math.min(hMax, hp + frac * (h - hp)));
          }
        }
        return Math.max(hMin, Math.min(hMax, h));
      }
    }
    return null;
  };
  const firstAxisBucket = String((((day.axis || []).find(a => a && a.bucket) || {}).bucket || ""));
  const dayUnitA = (typeof sdIsF === "function" && sdIsF(day))
    ? "F"
    : ((day && String(day.unit || "").toUpperCase() === "F") || firstAxisBucket.includes("°F") ? "F" : "C");
  const unitOkA = !Array.isArray(S.allowed_units_a) || !S.allowed_units_a.length
    || S.allowed_units_a.some(u => String(u).trim().toUpperCase() === dayUnitA);
  const dynSchedA = (() => {
    const minTauPosA = S.min_tau_pos_a != null && isFinite(Number(S.min_tau_pos_a)) ? Number(S.min_tau_pos_a) : 0.35;
    const minTauNegA = S.min_tau_neg_a != null && isFinite(Number(S.min_tau_neg_a)) ? Number(S.min_tau_neg_a) : minTauPosA;
    const minTauOpen = Math.min(minTauPosA, minTauNegA);
    const maxTauA = S.max_tau_a != null && isFinite(Number(S.max_tau_a)) && Number(S.max_tau_a) > 0 ? Number(S.max_tau_a) : 0.50;
    const maxH2pPosA = (S.max_h2p_pos_a != null && isFinite(Number(S.max_h2p_pos_a)) && Number(S.max_h2p_pos_a) > 0) ? Number(S.max_h2p_pos_a) : null;
    const maxH2pNegA = (S.max_h2p_neg_a != null && isFinite(Number(S.max_h2p_neg_a)) && Number(S.max_h2p_neg_a) > 0) ? Number(S.max_h2p_neg_a) : null;
    const maxH2pOpen = (maxH2pPosA != null && maxH2pNegA != null) ? Math.max(maxH2pPosA, maxH2pNegA) : (maxH2pPosA ?? maxH2pNegA);
    const rmaxCA = hybSeb.rmax_c != null ? Number(hybSeb.rmax_c) : (R.hard_bound_c != null ? Number(R.hard_bound_c) : null);
    const p0MuCA = R.p0_mu_c != null ? Number(R.p0_mu_c) : null;
    const ovLocked = regCool != null && rmaxCA != null && p0MuCA != null
      && isFinite(regCool) && isFinite(rmaxCA) && isFinite(p0MuCA)
      && regCool >= 0.80 - 1e-9 && (p0MuCA - rmaxCA) <= 0.80 + 1e-9;
    const pctShort = v => `${Number((Number(v) * 100).toFixed(1))}%`;
    const meta = {minTauOpen, maxTauA, maxH2pOpen, ovLocked};
    if(!unitOkA){
      const allowedTxt = `°${S.allowed_units_a.map(u => String(u).trim().toUpperCase()).join("/°")}`;
      return {...meta, list: [], label: `°${dayUnitA} 站不启用`, tip: `早盘偏移A仅在 ${allowedTxt} 站启用，当前 °${dayUnitA} 站自动跳过`, hStart: null, shifted: false};
    }
    if(!baseHrsAList.length) return {...meta, list: [], label: "—", tip: "", hStart: null, shifted: false};
    const baseMin = baseHrsAList[0], baseMax = baseHrsAList[baseHrsAList.length - 1];
    const outerEnd = baseMax + 59 / 60;
    const outerTxt = fmtHrs(baseHrsAList, []);
    if(!tauByH.size){
      if(S.enable_morning_solar_tau_gate_a === false){
        return {...meta, list: baseHrsAList, label: outerTxt, tip: `安全外框 ${outerTxt}`, hStart: baseMin, shifted: false};
      }
      const fallbackList = regTv != null
        ? baseHrsAList.filter(h => evH != null && h === evH
            && (ovLocked || regTv >= minTauOpen - 1e-9)
            && regTv < maxTauA - 1e-9
            && (maxH2pOpen == null || ovLocked || h2pVal == null || h2pVal <= maxH2pOpen + 1e-9))
        : baseHrsAList.filter(h => h >= 10 && h <= 12);
      const h2pWaitTxt = maxH2pOpen != null ? ` & h2p≤${maxH2pOpen}h` : "";
      return {
        ...meta,
        list: fallbackList,
        label: `τ∈[${pctShort(minTauOpen)},${pctShort(maxTauA)})`,
        tip: `按 τ∈[${fmtPct(minTauOpen)},${fmtPct(maxTauA)})${h2pWaitTxt} 准入（安全外框 ${outerTxt}，等待当日逐时 τ 曲线反推当地时刻）`,
        hStart: fallbackList.length ? fallbackList[0] : null,
        shifted: false,
      };
    }
    const tTauStart = (S.enable_morning_solar_tau_gate_a === false || ovLocked)
      ? baseMin
      : tauCrossHour(minTauOpen, baseMin, outerEnd);
    const tTauEnd = tauCrossHour(maxTauA, baseMin, outerEnd);
    const endF = tTauEnd != null ? Math.min(outerEnd, tTauEnd) : outerEnd;
    if(tTauStart == null){
      return {
        ...meta,
        list: [],
        label: "今日无窗口",
        tip: `按 τ≥${fmtPct(minTauOpen)} 推算，今日日照进度未达早盘准入窗口`,
        hStart: null,
        shifted: true,
      };
    }
    const tH2pStart = (maxH2pOpen != null && !ovLocked && tPeakEst != null)
      ? Math.max(baseMin, tPeakEst - maxH2pOpen)
      : null;
    const startF = tH2pStart != null ? Math.max(tTauStart, tH2pStart) : tTauStart;
    if(startF >= endF - 1e-6 || startF > outerEnd + 1e-6){
      const h2pFail = maxH2pOpen != null ? ` & 距峰≤${maxH2pOpen}h` : "";
      return {
        ...meta,
        list: [],
        label: "今日无窗口",
        tip: `按 τ∈[${fmtPct(minTauOpen)},${fmtPct(maxTauA)})${h2pFail} 推算，今日无有效重叠早盘窗口`,
        hStart: null,
        shifted: true,
      };
    }
    const effList = baseHrsAList.filter(h => (h + 1) > startF + 1e-6 && h < endF - 1e-6);
    const lbl = ovLocked ? `锁峰豁免 · ${fmtHM(startF)}–${fmtHM(endF)}` : `${fmtHM(startF)}–${fmtHM(endF)}`;
    const asymTip = Math.abs(minTauPosA - minTauNegA) > 1e-6
      ? `（热τ≥${fmtPct(minTauPosA)} / 冷τ≥${fmtPct(minTauNegA)}）`
      : "";
    const h2pTip = tH2pStart != null
      ? ` 与 距峰≤${maxH2pOpen}h→${fmtHM(tH2pStart)}${tPeakEst != null ? `（预计峰 ${fmtHM(tPeakEst)}）` : ""} 取较晚起点`
      : "";
    const tip = ovLocked
      ? `夜锋锁峰豁免早盘 τ 下界，截止于 τ<${fmtPct(maxTauA)}→${fmtHM(endF)}（安全外框 ${outerTxt}）`
      : `今日实际可入场时段（由 τ∈[${fmtPct(minTauOpen)},${fmtPct(maxTauA)})${asymTip}→${fmtHM(tTauStart)}–${fmtHM(endF)}${h2pTip} 推算；安全外框 ${outerTxt}）`;
    return {...meta, list: effList, label: lbl, tip, hStart: effList.length ? effList[0] : null, shifted: startF > baseMin + 1e-6};
  })();
  const dynSchedM = (() => {
    const hList = hybHrs.map(Number).filter(Number.isFinite).sort((a, b) => a - b);
    if(!hList.length) return {list: [], label: "—", tip: ""};
    const hMin = hList[0], hMax = hList[hList.length - 1];
    const isNoctAdv = String(hybSeb.peak_regime || "").toUpperCase() === "NOCTURNAL_WARM_ADV"
      || (hybSeb.post_pk_adv != null && Number(hybSeb.post_pk_adv) > 0.15);
    const frontalExempt = !isNoctAdv && hybSeb.p_peak_locked != null && Number(hybSeb.p_peak_locked) >= 0.65 - 1e-9;
    if(frontalExempt){
      return {list: hList, label: `锁峰豁免 · ${fmtHrs(hList, [])}`, tip: `当前锋面锁峰豁免（p_peak_locked=${fmtPct(hybSeb.p_peak_locked)}），外框 ${fmtHrs(hList, [])} 全段可入场`};
    }
    const minT = (HS.min_entry_tau != null && isFinite(Number(HS.min_entry_tau)) && Number(HS.min_entry_tau) > 0) ? Number(HS.min_entry_tau) : null;
    const maxH2p = (HS.max_entry_hours_to_peak != null && isFinite(Number(HS.max_entry_hours_to_peak)) && Number(HS.max_entry_hours_to_peak) > 0) ? Number(HS.max_entry_hours_to_peak) : null;
    const tTau = minT != null ? tauCrossHour(minT, hMin, hMax) : null;
    const tH2p = (maxH2p != null && tPeakEst != null) ? Math.max(hMin, tPeakEst - maxH2p) : null;
    let startF = null;
    if(tTau != null && tH2p != null) startF = Math.max(tTau, tH2p);
    else if(tTau != null) startF = tTau;
    else if(tH2p != null) startF = tH2p;
    if(startF == null) return {list: hList, label: fmtHrs(hList, []), tip: `安全外框 ${fmtHrs(hList, [])}（等待当日 τ / 峰值曲线）`};
    if(startF > hMax + 1e-6) return {list: [], label: "今日无窗口", tip: maxH2p != null ? `按 τ≥${fmtPct(minT)} & 距峰≤${maxH2p}h 推算，今日未达准入窗口` : `按单一 τ≥${fmtPct(minT)} 推算，今日未达准入窗口`};
    const effList = hList.filter(h => h + 0.99 >= startF - 1e-6);
    const endLabel = `${String(hMax).padStart(2, "0")}:59`;
    const lbl = `${fmtHM(startF)}–${endLabel}`;
    const tip = maxH2p != null
      ? `今日实际可入场时段（由 τ≥${fmtPct(minT)}${tTau != null ? `→${fmtHM(tTau)}` : ""} 与 距峰≤${maxH2p}h${tH2p != null ? `→${fmtHM(tH2p)}` : ""}${tPeakEst != null ? `，预计峰 ${fmtHM(tPeakEst)}` : ""} 取较晚者推算；锋面锁峰可提前）`
      : `今日实际可入场时段（单一 τ≥${fmtPct(minT)}${tTau != null ? `→${fmtHM(tTau)}` : ""}，无时钟硬限；安全外框 ${fmtHrs(hList, [])}，锋面锁峰可提前）`;
    return {list: effList, label: lbl, tip};
  })();
  const dynSchedB = (() => {
    const hList = [...hrsB].map(Number).filter(Number.isFinite).sort((a, b) => a - b);
    if(!hList.length) return {list: [], label: "—", tip: ""};
    const hMin = hList[0], hMax = hList[hList.length - 1];
    const tMain = S.min_tau_b != null ? tauCrossHour(Number(S.min_tau_b), hMin, hMax) : null;
    const tNearTau = S.near_peak_tau_b != null ? tauCrossHour(Number(S.near_peak_tau_b), hMin, hMax) : null;
    const nearH2pB = (S.near_peak_h2p_b != null && isFinite(Number(S.near_peak_h2p_b)) && Number(S.near_peak_h2p_b) > 0) ? Number(S.near_peak_h2p_b) : null;
    const tNearH2p = (nearH2pB != null && tPeakEst != null) ? Math.max(hMin, tPeakEst - nearH2pB) : null;
    const tNear = (tNearTau != null && tNearH2p != null) ? Math.max(tNearTau, tNearH2p) : null;
    let startF = null;
    if(tMain != null && tNear != null) startF = Math.min(tMain, tNear);
    else if(tMain != null) startF = tMain;
    else if(tNear != null) startF = tNear;
    if(startF == null) return {list: hList, label: fmtHrs(hList, []), tip: ""};
    const effList = hList.filter(h => h + 0.99 >= startF - 1e-6);
    const lbl = `${fmtHM(startF)}–${String(hMax).padStart(2, "0")}:59`;
    const tip = `今日实际可入场时段（τ≥${fmtPct(S.min_tau_b)}${tMain != null ? `→${fmtHM(tMain)}` : ""}${tNear != null ? ` 或近峰→${fmtHM(tNear)}` : ""} 取较早者）`;
    return {list: effList, label: lbl, tip};
  })();
  const dynSched2B = (() => {
    const hList = hybHrs.map(Number).filter(Number.isFinite).sort((a, b) => a - b);
    if(!hList.length) return {list: [], label: "单桶未触发时", tip: ""};
    const hMin = hList[0], hMax = hList[hList.length - 1];
    const minT2B = (HS.min_tau_2b != null && isFinite(Number(HS.min_tau_2b)) && Number(HS.min_tau_2b) > 0) ? Number(HS.min_tau_2b) : null;
    const maxH2p2B = (HS.max_entry_hours_to_peak != null && isFinite(Number(HS.max_entry_hours_to_peak)) && Number(HS.max_entry_hours_to_peak) > 0) ? Number(HS.max_entry_hours_to_peak) : null;
    const t2b = minT2B != null ? tauCrossHour(minT2B, hMin, hMax) : null;
    const tH2p = (maxH2p2B != null && tPeakEst != null) ? Math.max(hMin, tPeakEst - maxH2p2B) : null;
    const startF = (t2b != null && tH2p != null) ? Math.max(t2b, tH2p) : (t2b ?? tH2p);
    if(startF == null) return {list: hList, label: "单桶未触发时", tip: ""};
    const effList = hList.filter(h => h + 0.99 >= startF - 1e-6);
    return {
      list: effList,
      label: `${fmtHM(startF)}–${String(hMax).padStart(2, "0")}:59`,
      tip: maxH2p2B != null
        ? `单桶未触发时评估；按今日 τ≥${fmtPct(minT2B)} 与距峰≤${maxH2p2B}h 取较晚者推算`
        : `单桶未触发时评估；按今日单一 τ≥${fmtPct(minT2B)}${t2b != null ? `→${fmtHM(t2b)}` : ""}（无时钟硬限）推算`,
    };
  })();
  const hrsA = new Set(dynSchedA.list);
  const effHrsB = new Set(dynSchedB.list);
  const effHrsM = new Set(dynSchedM.list);
  const effHrs2B = new Set(dynSched2B.list);
  const activeA = S.enable_sub_lane_a !== false && unitOkA && evH != null && hrsA.has(evH)
    && (regTv == null || ((dynSchedA.ovLocked || S.enable_morning_solar_tau_gate_a === false || regTv >= dynSchedA.minTauOpen - 1e-9) && regTv < dynSchedA.maxTauA - 1e-9))
    && (dynSchedA.maxH2pOpen == null || dynSchedA.ovLocked || h2pVal == null || h2pVal <= dynSchedA.maxH2pOpen + 1e-9);
  const activeB = S.enable_sub_lane_b !== false && evH != null && effHrsB.has(evH);
  const activeC = enableC && evH != null && hrsC.has(evH);
  const activeM = HS.enabled !== false && evH != null && effHrsM.has(evH);
  const active2B = HS.enabled !== false && HS.enable_2b_cover === true && evH != null && effHrs2B.has(evH);
  const hasAnyActive = activeA || activeB || activeC || activeM || active2B;
  const rowStateCls = isAct => isAct ? " active" : (hasAnyActive ? " dim" : "");
  const actBadge = isAct => isAct ? `<i class="sd-os-act">生效中</i>` : "";
  const laneStateBadge = (isAct, isBought) => {
    if(isAct && isBought) return `<i class="sd-os-act">生效中 · 已买入</i>`;
    if(isBought) return `<i class="sd-os-act">已买入</i>`;
    return isAct ? `<i class="sd-os-act">生效中</i>` : "";
  };

  // 与「下单快照与实盘执行明细」同源：仅统计本站日已真实成交买入的车道与桶
  const snaps = (Array.isArray(O.order_snapshots) ? O.order_snapshots : []).filter(sp => sp && Number(sp.filled_shares || 0) > 0);
  const obsLaneAllPre = (typeof D !== "undefined" && D && D.obs_vs_fc_shift_lane) || {};
  const obsRecentAllPre = Array.isArray(obsLaneAllPre.recent) ? obsLaneAllPre.recent : [];
  const boughtABuckets = new Set();
  const boughtBBuckets = new Set();
  const boughtMBuckets = new Set();
  const addBoughtObs = (r) => {
    if(!r || r.shadow_control) return;
    const isBought = Number(r.filled_shares || 0) > 0;
    if(!isBought) return;
    const sub = String(r.sub_lane || "A_morning_1b");
    const targetSet = sub === "B_afternoon_2b" ? boughtBBuckets : (sub === "A_morning_1b" ? boughtABuckets : null);
    if(!targetSet) return;
    if(r.bucket) targetSet.add(String(r.bucket));
    if(r.pair_other_bucket) targetSet.add(String(r.pair_other_bucket));
  };
  for(const sp of snaps) addBoughtObs(sp);
  if(hybStation){
    for(const r of obsRecentAllPre){
      if(!r || r.station_id !== hybStation) continue;
      if(hybEvDate && r.event_date !== hybEvDate) continue;
      addBoughtObs(r);
    }
  }
  const bought1BBuckets = new Set();
  const bought2BBuckets = new Set();
  for(const r of hybStationRecs){
    if(!r) continue;
    if(String(r.action || "BUY").toUpperCase() !== "BUY") continue;
    const isBought = Number(r.filled_shares || 0) > 0;
    if(!isBought) continue;
    const modeSet = isHyb2BRec(r) ? bought2BBuckets : bought1BBuckets;
    if(r.bucket){
      boughtMBuckets.add(String(r.bucket));
      modeSet.add(String(r.bucket));
    }
    if(r.pair_other_bucket){
      boughtMBuckets.add(String(r.pair_other_bucket));
      modeSet.add(String(r.pair_other_bucket));
    }
  }
  const boughtA = boughtABuckets.size > 0;
  const boughtB = boughtBBuckets.size > 0;
  const boughtM1B = bought1BBuckets.size > 0;
  const boughtM2B = bought2BBuckets.size > 0;
  const boughtM = boughtM1B;

  // 统一温度桶矩阵：基准 5 档 + 超出 ±2 档的活跃/目标温度桶全量展示
  const unifiedBucketGrid = hasReading && zoneBucketList.length ? (() => {
    const zoneMetaOf = z => {
      const hit = zones.find(x => x.z === z);
      if(hit) return hit;
      if(z < -2) return {z, label: "极冷偏移", desc: `P_seb 众数 = ${baseLabelShort} − ${Math.abs(z)} 档`};
      return {z, label: "极暖偏移", desc: `P_seb 众数 = ${baseLabelShort} + ${z} 档`};
    };
    const cardList = zoneBucketList
      .slice()
      .sort((a, b) => Number(a.z) - Number(b.z));
    const cards = cardList.map(zb => {
      const zNum = Number(zb.z);
      const item = zoneMetaOf(zNum);
      const isCurZone = Boolean(zb.is_seb_mode) || (!cardList.some(x => x.is_seb_mode) && curZoneA === zNum);
      const deadCls = zb.dead ? " dead" : "";
      const refTags = [];
      const stratTags = [];
      const isBaseCard = zb.is_p0_base != null ? Boolean(zb.is_p0_base) : (zNum === 0);
      const isATarget = Boolean(zb.is_seb_mode || (zb.bucket && R.target_a_bucket && String(zb.bucket) === String(R.target_a_bucket)));
      const isBTarget = Boolean(zb.bucket && targetBSet.has(String(zb.bucket)));
      const isHybTarget = Boolean(zb.bucket && hybTargetBucket && String(zb.bucket) === String(hybTargetBucket));
      const isABought = Boolean(zb.bucket && boughtABuckets.has(String(zb.bucket)));
      const isBBought = Boolean(zb.bucket && boughtBBuckets.has(String(zb.bucket)));
      const isMBought = Boolean(zb.bucket && boughtMBuckets.has(String(zb.bucket)));
      const showA = isABought;
      const showB = isBBought;
      const showM = isMBought;
      const hasLivePick = showA || showB || showM;

      if(zb.is_mkt_mode) refTags.push(`<i class="sd-os-tbadge">盘口众数</i>`);
      const isInitMkt = zb.is_initial_mkt_mode != null
        ? Boolean(zb.is_initial_mkt_mode)
        : Boolean(initialMktInfo.bucket && zb.bucket === initialMktInfo.bucket);
      if(isInitMkt){
        const initTip = initialMktInfo.at ? `最初市场盘口众数（${initialMktInfo.at}）` : "最初市场盘口众数";
        refTags.push(`<i class="sd-os-tbadge" title="${sdEsc(initTip)}">初始众数</i>`);
      }
      if(isBaseCard) refTags.push(`<i class="sd-os-tbadge">${sdEsc(baseLabelShort)}</i>`);
      if(useMuBase && zb.is_p0_mode && !isBaseCard) refTags.push(`<i class="sd-os-tbadge">P0众数</i>`);
      if(zb.open_tail) refTags.push(`<i class="sd-os-tbadge">开口桶</i>`);
      if(zb.dead) refTags.push(`<i class="sd-os-tbadge dead">已排除</i>`);

      if(showA) stratTags.push(`<i class="sd-os-tbadge seb is-live" title="早盘偏移A 目标：P_seb 概率众数（已买入）">早盘A</i>`);
      if(showB) stratTags.push(`<i class="sd-os-tbadge lane-b is-live" title="双桶兜底车道 目标：纯P1纠缠双桶（已买入）">双桶兜底</i>`);
      if(showM){
        const is2BCard = Boolean(zb.bucket && bought2BBuckets.has(String(zb.bucket)) && !bought1BBuckets.has(String(zb.bucket)));
        stratTags.push(`<i class="sd-os-tbadge hyb is-live" title="${is2BCard ? "众数桶车道 · 2B 降级双桶（已买入）" : `众数桶车道 · 1B 目标单桶${hybPExec != null ? `（P_exec ${fmtPct(hybPExec)}）` : ""}（已买入）`}">${is2BCard ? "众数桶·2B" : "众数桶"}</i>`);
      }

      const pVal = zb.p_seb != null ? Number(zb.p_seb) : null;
      const edgeVal = zb.p_seb_edge != null ? Number(zb.p_seb_edge) : null;
      const meter = (pVal != null && !zb.dead)
        ? `<div class="sd-os-meter" title="${sdEsc(`该档 P_seb 概率 = ${fmtPct(pVal)}`)}"><i style="left:${Math.max(4, Math.min(96, pVal * 100)).toFixed(1)}%"></i></div>`
        : "";
      const probRow = zb.dead
        ? `<div class="sd-os-tc-stat muted">已排除</div>`
        : (pVal != null
          ? `<div class="sd-os-tc-stat mono"><span>P_seb <b>${fmtPct(pVal)}</b></span>${edgeVal != null ? `<span>边际 <b>${fmtSPct(edgeVal)}</b></span>` : ""}</div>`
          : `<div class="sd-os-tc-stat muted">${sdEsc(item.label)}</div>`);
      const askStr = zb.bucket ? `卖一 <b class="mono">${fmtAsk(zb.ask)}</b>` : `<span class="muted">超出梯子</span>`;

      return `<div class="sd-os-tcard${hasLivePick ? " has-live" : ""}${isCurZone ? " is-zone-cur" : ""}${deadCls}">
        <div class="sd-os-tc-head">
          <b class="sd-os-tc-temp">${sdEsc(zb.bucket || "—")}</b>
          <span class="sd-os-tc-z mono${isCurZone ? " on" : ""}" title="${sdEsc(item.desc)}">${zTag(zNum)} ${sdEsc(item.label)}</span>
        </div>
        ${refTags.length ? `<div class="sd-os-tc-refs">${refTags.join("")}</div>` : ""}
        <div class="sd-os-tc-px muted">${askStr}</div>
        ${probRow}
        ${meter}
        ${stratTags.length ? `<div class="sd-os-tc-strat">${stratTags.join("")}</div>` : ""}
      </div>`;
    }).join("");
    const liveCnt = cardList.filter(zb => !zb.dead).length;
    const matChips = [
      R.seb_mode_bucket ? `<span class="sd-sg-chip">P_seb 众数 <b class="mono">${sdEsc(R.seb_mode_bucket)}</b></span>` : "",
      R.mkt_mode_bucket ? `<span class="sd-sg-chip">盘口众数 <b class="mono">${sdEsc(R.mkt_mode_bucket)}</b></span>` : "",
      `<span class="sd-sg-chip muted">活桶 ${liveCnt} / ${cardList.length}</span>`,
    ].filter(Boolean).join("");
    return `<section class="sd-os-logbox is-matrix">
      <div class="sd-os-logbox-h">
        <span class="sd-os-regcard-hl"><b>温度桶矩阵与盘口偏移</b>${matChips}</span>
        <span class="muted" style="font-size:11px">按档位由冷到暖排列</span>
      </div>
      <div class="sd-os-logbox-body"><div class="sd-os-tcards">${cards}</div></div>
    </section>`;
  })() : "";

  // 3 条车道执行决策行（替代原 3 排指针 + 3 张规则卡 + 3 条重复公式 + 底部 evalBar）
  const laneDecisionRows = (() => {
    const askA = R.target_a_ask;
    const spA = R.target_a_spread;
    const isZ0A = curZoneA === 0;
    const obsVsP0B = R.obs_vs_p0_b != null
      ? Number(R.obs_vs_p0_b)
      : (R.delta_v10_c != null && R.bucket_width_c ? Number(R.delta_v10_c) / Number(R.bucket_width_c) : null);
    const hasObsP0GateA = S.min_abs_obs_vs_p0_b_a !== null;
    const minObsP0A = S.min_abs_obs_vs_p0_b_a != null ? Number(S.min_abs_obs_vs_p0_b_a) : 0.0;
    const obsP0OkA = !hasObsP0GateA || obsVsP0B == null || isZ0A
      || !((curZoneA < 0 && obsVsP0B > -minObsP0A + 1e-9) || (curZoneA > 0 && obsVsP0B < minObsP0A - 1e-9));
    const askOkA = askA != null && askA >= minAskA - 1e-9 && askA <= maxAskA + 1e-9;
    const leadOkA = sebLead == null || sebLead >= minLeadA - 1e-9;
    const spreadOkA = spA == null || spA <= maxSpreadA + 1e-9;
    const edgeOkA = netEdgeA != null && netEdgeA >= reqEdgeA - 1e-9;
    const stA = !hasReading ? {cls: "", txt: waitReasonMap[R.reason] || "等待读数"}
      : isZ0A ? {cls: "", txt: "0 桶对照"}
      : !obsP0OkA ? {cls: "down", txt: `ΔT ${sdTempSg(R.delta_v10_c, 2, day)} 反号拦截`}
      : !leadOkA ? {cls: "", txt: `ΔP ${fmtSPct(sebLead)} 领先不足`}
      : askA == null ? {cls: "", txt: "无卖一"}
      : !askOkA ? {cls: "down", txt: `卖一 ${fmtAsk(askA)} 超限`}
      : !spreadOkA ? {cls: "down", txt: `点差 ${fmtAsk(spA)} 超限`}
      : edgeOkA ? {cls: "up", txt: `边际 ${fmtSPct(netEdgeA)} 达标`}
      : {cls: "", txt: `边际 ${fmtSPct(netEdgeA)} < ${fmtPct(reqEdgeA)}`};

    const bList = Array.isArray(R.target_b_buckets) ? R.target_b_buckets : [];
    const sumB = R.target_b_cost_sum;
    const sumOkB = sumB != null && sumB <= maxPairB + 1e-9;
    const stB = !hasReading ? {cls: "", txt: waitReasonMap[R.reason] || "等待读数"}
      : sumB == null ? {cls: "", txt: "缺卖一"}
      : sumOkB ? {cls: "up", txt: `合 ${fmtAsk(sumB)} 达标`}
      : {cls: "down", txt: `合 ${fmtAsk(sumB)} 超限`};

    const stMCls = hybVerdictCls || (hybLiveAsk != null && !hybAskOk ? "down" : "");
    const stMTxt = (hybLiveEdge != null && !hybVerdictTxt.startsWith("Edge "))
      ? `${fmtSPct(hybLiveEdge)}/${fmtPct(hybEdgeGate)} · ${hybVerdictTxt}`
      : hybVerdictTxt;

    const minTauPosATip = S.min_tau_pos_a != null ? Number(S.min_tau_pos_a) : 0.35;
    const minTauNegATip = S.min_tau_neg_a != null ? Number(S.min_tau_neg_a) : minTauPosATip;
    const maxTauATip = S.max_tau_a != null ? Number(S.max_tau_a) : 0.50;
    const maxH2pPosATip = S.max_h2p_pos_a != null ? Number(S.max_h2p_pos_a) : 5.4;
    const maxH2pNegATip = S.max_h2p_neg_a != null ? Number(S.max_h2p_neg_a) : 4.2;
    const s4TipB = (S.max_upper_tail_prob_b != null || S.forbid_cold_underdog_b)
      ? ` · S4上尾锁${S.max_upper_tail_prob_b != null ? `≤${(Number(S.max_upper_tail_prob_b) * 100).toFixed(0)}%` : ""}${S.forbid_cold_underdog_b ? "+禁冷倒挂" : ""}`
      : "";
    const tauATipSpan = minTauPosATip === minTauNegATip
      ? `τ∈[${minTauPosATip},${maxTauATip})`
      : `热τ∈[${minTauPosATip},${maxTauATip}) · 冷τ∈[${minTauNegATip},${maxTauATip})`;
    const noMin5TipA = S.taker_require_min_order_shares_a === false ? " · 吃单免5股" : "";
    const invTipM = HS.mode_inversion_1b_veto_to_2b
      ? (HS.mode_inversion_1b_bayes_kelly_bypass ? " · 0魔数众数倒挂门(π_Bayes≥1−f_K不跌直通)" : " · 0魔数众数倒挂门")
      : "";
    const unitsTipA = Array.isArray(S.allowed_units_a) ? S.allowed_units_a.map(u => String(u).trim().toUpperCase()).filter(Boolean) : [];
    const scopeTipA = (!unitsTipA.length || (unitsTipA.includes("C") && unitsTipA.includes("F"))) ? "全 49 站 (°C+°F)" : `仅 °${unitsTipA.join("/°")} 站`;
    const coldCushTipA = coldCushSigKA > 0 ? ` · 冷上界安全垫 hi−μ_fut≥${coldCushSigKA}·σ_fut` : "";
    const varTipFormulaA = isI1bA ? "min(1,min(σ²_P0+w²/12,w²)/σ²_fut)" : "min(1,σ²_P0/σ²_fut)";
    const openTipA = forbidOpenTailA ? " · 禁两端无界开口桶" : "";
    const tipA = `早盘偏移A（本站当地 ${dynSchedA.label} · ${tauATipSpan} · ${scopeTipA}）：P_seb 概率众数偏移${hasVarGateA ? ` · 0参方差精度比门(${varTipFormulaA})·λ_A=0` : ""}${coldCushTipA}${openTipA}${noMin5TipA} · ΔP≥+${(minLeadA * 100).toFixed(0)}% · 凯利≥${((S.min_kelly_f_a ?? 0.15) * 100).toFixed(0)}%·(1−ask) · 卖一 ${minAskA.toFixed(2)}–${maxAskA.toFixed(2)} · 平注 ${fmtUsd(S.stake_usdc_a ?? 1)}`;
    const tipB = `双桶兜底车道（当地 ${fmtHrs(S.entry_local_hours_b, [9, 20])} · τ≥${S.min_tau_b ?? 0.45} · 49 站 · ${S.use_pure_p1_b !== false ? "纯P1补位让行" : "双桶"}）：纠缠活桶双腿 · ask≥${fmtAsk(S.afternoon_min_leg_ask ?? 0.15)} · 合计 ≤ ${maxPairB.toFixed(2)}${s4TipB} · 合计 ≤ ${fmtUsd(S.afternoon_max_pair_notional_usdc ?? 5.5)}`;
    const tipM = `众数桶车道（单一 τ≥${HS.min_entry_tau ?? 0.30} · 49 站 · dedup=${HS.dedup_mode || "none"}）：${hybPExecDesc} · 卖一 ${hybMinAsk.toFixed(2)}–${hybMaxAsk.toFixed(2)} (平注 ${fmtUsd(HS.stake_usdc ?? 3)} · ≤${HS.max_entries_per_station_day ?? 2}轮) · 凯利≥${(steadyMinKellyF * 100).toFixed(0)}% · 跌刀k=${fkLowK}${invTipM}${HS.require_bayes_product_dominance_1b ? " · 0参乘积占优门" : ""} · 止损 ${HS.enable_stop_loss === false ? "关" : `开(${HS.stop_policy || "p1_bid_net"})`}`;

    const hybLiveQk = (() => {
      const pv = Number(hybPExec), cv = Number(hybLiveAsk);
      if(hybPExec == null || hybLiveAsk == null || !isFinite(pv) || !isFinite(cv) || cv <= 0 || cv >= 1) return null;
      return 0.25 * Math.max(0, (pv - cv) / (1 - cv));
    })();
    const liveEq = (() => {
      const eq = (typeof window !== "undefined" && window.__lcState && window.__lcState.capital_layer && window.__lcState.capital_layer.account)
        ? Number(window.__lcState.capital_layer.account.equity_usdc)
        : NaN;
      return (isFinite(eq) && eq > 0) ? eq : null;
    })();
    const hybQkStr = hybLiveQk != null
      ? ` · ¼K <b>${(100 * hybLiveQk).toFixed(1)}%</b>${liveEq != null ? `<span class="muted"> ($${(hybLiveQk * liveEq).toFixed(1)})</span>` : ""}`
      : "";

    const rows = [
      {
        cls: "lane-a", active: activeA, bought: boughtA, tip: tipA,
        name: "早盘偏移A", hrs: dynSchedA.label,
        target: boughtA
          ? `<b>${sdEsc([...boughtABuckets].join(" / "))}</b>${hasReading && R.target_a_bucket && boughtABuckets.has(String(R.target_a_bucket)) ? ` · 卖一 ${fmtAsk(askA)}` : ""}`
          : (hasReading && R.target_a_bucket
            ? `<b>${sdEsc(R.target_a_bucket)}</b> · P_seb ${fmtPct(sebTargetP)} · 卖一 ${fmtAsk(askA)}`
            : `<span class="muted">P_seb 概率偏移单桶</span>`),
        metric: hasReading
          ? `ΔP <b>${fmtSPct(sebLead)}</b>${hasVarGateA ? " · <b>0参方差精度比(I-1a)</b>" : ""}${netEdgeA != null ? ` · 净边际 <b>${fmtSPct(netEdgeA)}</b> / ≥${fmtPct(reqEdgeA)}` : ""}`
          : `${hasVarGateA ? "0参方差精度比(I-1a) · " : ""}凯利≥${((S.min_kelly_f_a ?? 0.15) * 100).toFixed(0)}% · 卖一 ${minAskA.toFixed(2)}–${maxAskA.toFixed(2)}`,
        stCls: (boughtA && !activeA) ? "up" : stA.cls,
        stTxt: (boughtA && !activeA) ? `已买入 ${[...boughtABuckets].join("/")}` : stA.txt,
      },
      ...((enableB || boughtB) ? [{
        cls: "lane-b", active: activeB, bought: boughtB, tip: tipB,
        name: enableB ? "双桶兜底车道" : "双桶兜底（已关停）", hrs: enableB ? dynSchedB.label : "历史已买",
        target: boughtB
          ? `<b>${sdEsc([...boughtBBuckets].join(" + "))}</b>`
          : (hasReading && bList.length
            ? `<b>${sdEsc(bList.join(" + "))}</b> · 合卖一 ${fmtAsk(sumB)}`
            : `<span class="muted">午后锁底相邻双桶</span>`),
        metric: hasReading
          ? `${R.target_b_p_sum != null ? `双桶 P_seb <b>${fmtPct(R.target_b_p_sum)}</b> · ` : ""}合计 ≤ <b>${maxPairB.toFixed(2)}</b> · 盘口众数 ${sdEsc(R.mkt_mode_bucket || "—")}`
          : `合计卖一 ≤ ${maxPairB.toFixed(2)} · 上限 ${fmtUsd(S.afternoon_max_pair_notional_usdc ?? 5.5)}`,
        stCls: (boughtB && !activeB) ? "up" : stB.cls,
        stTxt: (boughtB && !activeB) ? `已买入 ${[...boughtBBuckets].join("+")}` : stB.txt,
      }] : []),
      {
        cls: "lane-m", active: activeM, bought: boughtM1B, tip: tipM,
        name: "众数桶车道 · 1B", hrs: dynSchedM.label,
        target: hybTargetBucket
          ? `<b>${sdEsc(hybTargetBucket)}</b> · P_exec ${fmtPct(hybPExec)} · 卖一 ${fmtAsk(hybLiveAsk)}`
          : `<span class="muted">P_exec 众数单桶</span>`,
        metric: `Edge <b class="${hybEdgePass ? "up" : ""}">${fmtSPct(hybLiveEdge)}</b> / 门 ${fmtPct(hybEdgeGate)} (${sdEsc(hybGateTagShort)}) ${hybMiniGauge}${hybQkStr} · 止损 <b>${HS.enable_stop_loss === false ? "关" : "开"}</b>`,
        stCls: stMCls, stTxt: stMTxt,
        subHtml: hybRegimeCard,
      },
      ...(HS.enable_2b_cover === true ? [(() => {
        const rec2b = hybFilled2BRecs.length ? hybFilled2BRecs[0] : null;
        const tot2bShares = hybFilled2BRecs.reduce((acc, r) => acc + Number(r.filled_shares || 0), 0);
        const st2bCls = (rec2b || boughtM2B) ? "up" : (active2B ? "" : "muted");
        const st2bTxt = rec2b
          ? (rec2b.pair_cost_sum != null ? `已成 2B 合价 ${fmtAsk(rec2b.pair_cost_sum)}` : `已成 2B @ ${fmtAsk(rec2b.price)}`)
          : !active2B
            ? `等待窗口 (${dynSched2B.label})`
            : (hybEdgePass && hybAskOk && hybAligned)
              ? "1B 达标优先"
              : "待命 · 1B 未触发时评估";
        const pairLabel2B = bought2BBuckets.size >= 2
          ? [...bought2BBuckets].join("+")
          : (rec2b ? `${rec2b.bucket || "—"}${rec2b.pair_other_bucket ? `+${rec2b.pair_other_bucket}` : ""}` : "");
        const tgt2b = rec2b
          ? `<b>${sdEsc(pairLabel2B)}</b> · 成交 ${sdN(tot2bShares, 1)} 股`
          : (hybLatest2B && hybLatest2B.bucket)
            ? `<b>${sdEsc(hybLatest2B.bucket)}${hybPairBucket && !String(hybLatest2B.bucket).includes("+") ? `+${sdEsc(hybPairBucket)}` : ""}</b>${hybLatest2B.p_exec != null ? ` · P_exec ${fmtPct(hybLatest2B.p_exec)}` : ""}`
            : `<span class="muted">相邻互补双桶（1B 降级承接）</span>`;
        return {
          cls: "lane-2b", active: active2B, bought: Boolean(rec2b || boughtM2B), tip: dynSched2B.tip || "众数桶车道 · 2B 双桶（1B 未触发或弱把握被拒时原生降级评估）",
          name: "众数桶车道 · 2B", hrs: dynSched2B.label,
          target: tgt2b,
          metric: HS.enable_zero_magic_2b_v_bracket === true
            ? `纯 τ≥<b>${fmtPct(HS.min_tau_2b)}</b> · 0参V型均衡 <b>P_weak≥max(P_out, f_K·P_strong)</b> · 对偶覆盖 <b>≥${fmtPct(1 - (HS.steady_min_kelly_f ?? 0.28))}</b> · 贝叶斯并集 <b>π_pair≥1−f_K</b>`
            : `纯 τ≥<b>${fmtPct(HS.min_tau_2b)}</b> · 双腿 ≥<b>${fmtPct(HS.min_leg_p_exec_2b)}</b> / 合 ≥<b>${fmtPct(HS.min_pair_p_exec)}</b> · 合价 <b>${fmtAsk(HS.min_pair_cost_2b)}–${fmtAsk(HS.max_pair_cost_2b)}</b> · EV ≥<b>${fmtPct(HS.min_pair_share_ev_roi_2b)}</b>`,
          stCls: st2bCls, stTxt: st2bTxt,
        };
      })()] : []),
    ];
    const sortByBought = (a, b) => (Number(Boolean(b.bought)) - Number(Boolean(a.bought))) || (Number(Boolean(b.active)) - Number(Boolean(a.active)));
    const obsRows = rows.filter(r => r.cls === "lane-a" || r.cls === "lane-b").sort(sortByBought);
    const sebRows = rows.filter(r => r.cls === "lane-m" || r.cls === "lane-2b").sort(sortByBought);
    const boughtCnt = rows.filter(r => r.bought).length;
    const actCnt = rows.filter(r => r.active).length;
    const rowHlCls = r => r.bought ? " active" : (boughtCnt > 0 ? " dim" : rowStateCls(r.active));
    const badgeOf = r => r.bought
      ? laneStateBadge(r.active, true)
      : (boughtCnt > 0 ? "" : actBadge(r.active));
    const renderRow = r => {
      const inner = `<div class="sd-os-brow ${r.cls}${r.subHtml ? "" : rowHlCls(r)}" title="${sdEsc(r.tip)}">
      <div class="sd-os-bname"><b>${sdEsc(r.name)}</b>${badgeOf(r)}<span class="sd-os-bhrs mono">${sdEsc(r.hrs)}</span></div>
      <div class="sd-os-btgt mono">${r.target}</div>
      <div class="sd-os-bmet mono">${r.metric}</div>
      <div class="sd-os-bst ${r.stCls}">${sdEsc(r.stTxt)}</div>
    </div>`;
      return r.subHtml ? `<div class="sd-os-bgroup ${r.cls}${rowHlCls(r)}">${inner}${r.subHtml}</div>` : inner;
    };
    const renderGroup = (title, sub, list) => {
      if(!list.length) return "";
      const gBought = list.filter(x => x.bought).length;
      const gAct = list.filter(x => x.active).length;
      const chipTxt = boughtCnt > 0 ? `已买 ${gBought}/${list.length}` : `生效 ${gAct}/${list.length}`;
      const chipOk = boughtCnt > 0 ? gBought > 0 : gAct > 0;
      return `<div class="sd-os-bcat">
        <div class="sd-os-bcat-h"><span>${sdEsc(title)} <small>${sdEsc(sub)}</small></span><span class="sd-sg-chip${chipOk ? " ok" : " muted"}">${chipTxt}</span></div>
        ${list.map(renderRow).join("")}
      </div>`;
    };
    const headHtml = `<div class="sd-os-bhead"><span>车道与物理时段</span><span>目标桶与盘口</span><span>核心指标与门槛</span><span>当前裁决</span></div>`;
    const obsGroupTitle = enableB ? "偏移/辅助线" : "早盘偏移线";
    const obsGroupSub = enableB
      ? "早盘偏移A（P_seb单桶） · 双桶兜底车道（纯P1双桶让行）"
      : `${hasVarGateA ? "早盘偏移A（0参方差精度比 I-1a · P_seb单桶）" : "早盘偏移A（P_seb单桶）"}${boughtB ? " · 双桶兜底（历史已买）" : ""}`;
    const boardHtml = `<div class="sd-os-board">
      ${headHtml}
      ${renderGroup("众数桶车道（纯P1 · 核心）", `众数桶·1B（0魔数单桶）${HS.enable_2b_cover === true ? ` · 众数桶·2B（${HS.enable_zero_magic_2b_v_bracket ? "0魔数V型括号 B5a" : "降级双桶"}）` : ""}`, sebRows)}
      ${renderGroup(obsGroupTitle, obsGroupSub, obsRows)}
    </div>`;
    const topChipTxt = boughtCnt > 0 ? `已买入 ${boughtCnt} / ${rows.length}` : `生效中 ${actCnt} / ${rows.length}`;
    const topChipOk = boughtCnt > 0 || actCnt > 0;
    return {
      boardHtml,
      topChipTxt,
      topChipOk,
      boughtCnt,
      rightHint: boughtCnt > 0 ? "已买入车道置顶突出" : "按策略线归类 · 组内生效中置顶",
    };
  })();

  // 仅保留与执行明细表不重复的物理现场上下文（默认折叠）
  const fmtSnapLocal = (sp) => {
    const lt = sp && sp.local_time != null ? String(sp.local_time).trim() : "";
    if(/^\d{2}:\d{2}$/.test(lt)) return lt;
    if(lt.length >= 16 && (lt.includes("T") || lt.includes(" "))) return lt.slice(11, 16);
    return sp && sp.evidence_hour != null ? `${String(sp.evidence_hour).padStart(2, "0")}:00` : "—";
  };
  const orderSnapBlock = snaps.length ? (() => {
    const rowsHtml = snaps.map(sp => {
      const lName = sp.sub_lane === "C_postpeak_0_1b" ? "过峰C" : sp.sub_lane === "B_afternoon_2b" ? "双桶兜底车道" : "早盘偏移A";
      const tm = fmtSnapLocal(sp);
      const tgt = sp.bucket || "—";
      const chips = [];
      if(sp.implied_tmax_c != null || sp.p0_mu_c != null || sp.delta_v10_c != null){
        chips.push(`<span>T_imp <b class="mono">${sdN(sp.implied_tmax_c, 1)}</b> = P0 <b class="mono">${sdN(sp.p0_mu_c, 1)}</b> + ΔT <b class="mono">${fmtSigned(sp.delta_v10_c)}</b></span>`);
      }
      const bktBits = [];
      if(sp.mkt_mode_bucket) bktBits.push(`当时盘口众数 <b class="mono">${sdEsc(sp.mkt_mode_bucket)}</b>`);
      if(sp.p0_mode_bucket) bktBits.push(`P0众数 <b class="mono">${sdEsc(sp.p0_mode_bucket)}</b>`);
      if(sp.min_live_bucket) bktBits.push(`下界 <b class="mono">${sdEsc(sp.min_live_bucket)}</b>`);
      if(bktBits.length) chips.push(`<span>${bktBits.join(" · ")}</span>`);
      const bookBits = [];
      if(sp.yes_bid != null || sp.yes_ask != null) bookBits.push(`盘口 <b class="mono">${fmtAsk(sp.yes_bid)} / ${fmtAsk(sp.yes_ask)}</b>`);
      if(sp.pair_cost_sum != null) bookBits.push(`双桶合 <b class="mono">${fmtAsk(sp.pair_cost_sum)}</b>`);
      if(bookBits.length) chips.push(`<span>${bookBits.join(" · ")}</span>`);
      const physBits = [];
      if(sp.sky_forcing_c != null) physBits.push(`辐射 <b class="mono">${sdTempSg(sp.sky_forcing_c, 2, day)}</b>`);
      if(sp.cooling_from_peak_c != null) physBits.push(`回落 <b class="mono">${sdTempDiff(sp.cooling_from_peak_c, 1, day)}</b>`);
      if(sp.evidence_mode) physBits.push(sdEsc(sp.evidence_mode));
      if(physBits.length) chips.push(`<span class="muted">${physBits.join(" · ")}</span>`);
      if(!chips.length) return "";
      const tip = [
        sp.evaluated_at_utc ? `UTC: ${sp.evaluated_at_utc}` : "",
        sp.book_observed_at ? `盘口时间: ${sp.book_observed_at}` : "",
        sp.order_intent_id ? `Intent: ${sp.order_intent_id}` : "",
      ].filter(Boolean).join(" | ");
      return `<div class="sd-os-snap" title="${sdEsc(tip)}" style="padding:5px 8px">
        <div class="sd-os-snap-meta"><b style="color:var(--ink)">${lName}</b> <span class="mono muted">${sdEsc(tm)}</span> · <b class="mono">${sdEsc(tgt)}</b>${sp.pair_other_bucket ? `<span class="muted">+${sdEsc(sp.pair_other_bucket)}</span>` : ""}<span class="sd-os-fsep">|</span>${chips.join('<span class="sd-os-fsep">|</span>')}</div>
      </div>`;
    }).filter(Boolean).join("");
    if(!rowsHtml) return "";
    return `<details class="sd-os-snap-fold" style="margin-top:8px">
      <summary class="muted" style="cursor:pointer;font-size:11.5px;user-select:none">下单物理环境快照（${snaps.length} 笔 · 含 T_imp / 当时众数 / 盘口深度 / 辐射回落）</summary>
      <div class="sd-os-snaps" style="margin-top:6px">${rowsHtml}</div>
    </details>`;
  })() : "";

  const obsLaneAll = (typeof D !== "undefined" && D && D.obs_vs_fc_shift_lane) || {};
  const obsLaneSettings = obsLaneAll.settings || S || {};
  const obsRecentAll = Array.isArray(obsLaneAll.recent) ? obsLaneAll.recent : [];
  const obsStationRecs = (() => {
    const merged = [];
    const seen = new Set();
    const pushObs = (r) => {
      if(!r || !(Number(r.filled_shares || 0) > 0)) return;
      const ts = String(r.evaluated_at_utc || "");
      const key = `${ts}|${r.sub_lane || ""}|${r.bucket || ""}|${r.pair_leg_index ?? ""}`;
      if(seen.has(key)) return;
      seen.add(key);
      const sub = String(r.sub_lane || "A_morning_1b");
      const laneLabel = sub === "B_afternoon_2b" ? "双桶兜底车道" : (sub === "C_postpeak_0_1b" ? "过峰C" : "早盘偏移A");
      const execMode = sub === "B_afternoon_2b" ? "TAKER_2B" : "TAKER_1B";
      const zNum = r.zone != null ? Number(r.zone) : null;
      const regLab = zNum != null && isFinite(zNum)
        ? `z${zNum > 0 ? "+" : ""}${zNum}${r.zone_label ? ` ${r.zone_label}` : ""}`
        : (r.zone_label || "—");
      const prob = r.seb_target_prob != null ? Number(r.seb_target_prob) : null;
      const px = r.price != null ? Number(r.price) : (r.yes_ask != null ? Number(r.yes_ask) : null);
      const edge = (prob != null && isFinite(prob) && px != null && isFinite(px)) ? (prob - px) : null;
      const filled = Number(r.filled_shares || 0);
      const cost = r.realised_cost_usdc != null ? Number(r.realised_cost_usdc)
        : (r.cost_usdc != null ? Number(r.cost_usdc) : null);
      const cap = sub === "B_afternoon_2b"
        ? Number(obsLaneSettings.stake_usdc_b ?? S.stake_usdc_b ?? 2)
        : Number(obsLaneSettings.stake_usdc_a ?? S.stake_usdc_a ?? 1);
      merged.push({
        evaluated_at_utc: ts,
        local_time: r.local_time || null,
        settlement_timezone: r.settlement_timezone || null,
        lane_label: laneLabel,
        action: "BUY",
        execution_mode: execMode,
        regime_label: regLab,
        bucket: r.bucket || "—",
        pair_other_bucket: r.pair_other_bucket || null,
        prob,
        prob_kind: "P_seb",
        price: px,
        edge,
        filled_shares: filled,
        realised_cost_usdc: cost,
        refusal: r.refusal || null,
        sent: Boolean(r.sent),
        realised_pnl_usdc: r.realised_pnl_usdc ?? null,
        kelly_bankroll: Number(obsLaneSettings.kelly_bankroll_usdc ?? 100),
        kelly_cap: isFinite(cap) && cap > 0 ? cap : null,
      });
    };
    if(hybStation){
      for(const r of obsRecentAll){
        if(r.station_id !== hybStation) continue;
        if(hybEvDate && r.event_date !== hybEvDate) continue;
        if(r.shadow_control) continue;
        if(!(Number(r.filled_shares || 0) > 0)) continue;
        pushObs(r);
      }
    }
    for(const sp of snaps){
      pushObs(sp);
    }
    return merged;
  })();

  const allLaneRecs = (() => {
    const hybNorm = hybStationRecs.filter(r => r && Number(r.filled_shares || 0) > 0).map(r => {
      const filled = Number(r.filled_shares || 0);
      const cost = r.realised_cost_usdc != null ? Number(r.realised_cost_usdc)
        : (r.cost_usdc != null ? Number(r.cost_usdc) : null);
      const cap = Number(HS.stake_usdc ?? HS.kelly_max_leg_notional_usdc ?? 3);
      const modeUpper = String(r.execution_mode || "").toUpperCase();
      const sebLaneLabel = modeUpper.includes("2B")
        ? "众数桶车道 · 2B"
        : modeUpper.includes("1B")
          ? "众数桶车道 · 1B"
          : "众数桶车道";
      return {
        evaluated_at_utc: String(r.evaluated_at_utc || ""),
        local_time: r.local_time || null,
        settlement_timezone: r.settlement_timezone || null,
        lane_label: sebLaneLabel,
        action: r.action || "BUY",
        execution_mode: r.execution_mode || "—",
        regime_label: r.seb_regime || "—",
        bucket: r.bucket || "—",
        pair_other_bucket: r.pair_other_bucket || null,
        prob: r.p_exec != null ? Number(r.p_exec) : null,
        prob_kind: "P_exec",
        price: r.price != null ? Number(r.price) : null,
        edge: r.adj_edge != null ? Number(r.adj_edge) : (r.edge != null ? Number(r.edge) : null),
        filled_shares: filled,
        realised_cost_usdc: cost,
        refusal: r.refusal || null,
        sent: Boolean(r.sent),
        realised_pnl_usdc: r.realised_pnl_usdc ?? null,
        round2_reentry_reason: r.round2_reentry_reason || null,
        kelly_bankroll: Number(HS.kelly_bankroll_usdc ?? 100),
        kelly_cap: isFinite(cap) && cap > 0 ? cap : null,
      };
    });
    return [...hybNorm, ...obsStationRecs].sort((a, b) => String(b.evaluated_at_utc).localeCompare(String(a.evaluated_at_utc)));
  })();

  const hybRecBlock = allLaneRecs.length ? (() => {
    const boardTz = (day && day.timezone) || (typeof SD !== "undefined" && SD && SD.data && SD.data.timezone) || null;
    const fmtExecLocal = (r) => {
      const ts = r && r.evaluated_at_utc ? String(r.evaluated_at_utc) : "";
      const tz = (r && r.settlement_timezone) || boardTz || null;
      const utcTip = ts ? `UTC: ${ts}${tz ? ` · ${tz}` : ""}` : "";
      if(ts && tz){
        try{
          const dObj = new Date(ts);
          if(isFinite(dObj.getTime())){
            const locStr = new Intl.DateTimeFormat("zh-CN", {
              timeZone: tz,
              hour12: false,
              month: "2-digit",
              day: "2-digit",
              hour: "2-digit",
              minute: "2-digit",
            }).format(dObj).replace(/\//g, "-");
            return {text: locStr, tip: utcTip};
          }
        }catch(e){}
      }
      if(ts && typeof sdLocal === "function" && typeof SD !== "undefined" && SD && SD.data && SD.data.timezone){
        return {text: sdLocal(ts, true), tip: utcTip};
      }
      const lt = r && r.local_time != null ? String(r.local_time).trim() : "";
      if(lt) return {text: lt, tip: utcTip};
      return {text: ts ? `${ts.slice(5, 16)}Z` : "—", tip: utcTip};
    };
    const liveEq = (() => {
      const eq = (typeof window !== "undefined" && window.__lcState && window.__lcState.capital_layer && window.__lcState.capital_layer.account)
        ? Number(window.__lcState.capital_layer.account.equity_usdc)
        : NaN;
      return (isFinite(eq) && eq > 0) ? eq : null;
    })();
    return `<div class="sd-os-hyb-recs"><div class="scroll sd-seb-rec-wrap"><table class="sd-tab sd-seb-rec-tab"><thead><tr><th title="本站当地时间（与上方物理时段窗口同口径，悬停查看 UTC）">当地</th><th>车道</th><th>动作</th><th>模式</th><th>体制</th><th>目标桶</th><th title="众数桶车道为 P_exec，早盘偏移A 为 P_seb，双桶兜底车道为纯 P1">概率</th><th>限价 / Edge</th><th title="1/4 凯利参考比例 = 0.25 × max(0, (概率 − 限价) / (1 − 限价))；当前实盘已切诚实平注，单笔金额由旋钮直控">凯利参考</th><th title="实际成交显示：成交股数 · 实付 USDC @ 实际成交均价">裁决（实盘成交）</th><th>盈亏</th></tr></thead><tbody>${
      allLaneRecs.slice(0, 12).map(r => {
        const tmCell = fmtExecLocal(r);
        const filled = Number(r.filled_shares || 0);
        const st = (() => {
          if(filled > 0){
            const cost = r.realised_cost_usdc != null && isFinite(r.realised_cost_usdc) && r.realised_cost_usdc > 0
              ? Number(r.realised_cost_usdc)
              : (r.price != null && isFinite(r.price) ? filled * Number(r.price) : null);
            const avgPx = cost != null ? (cost / filled) : (r.price != null ? Number(r.price) : null);
            const detail = cost != null
              ? ` · $${cost.toFixed(2)}${avgPx != null ? ` @${avgPx.toFixed(3)}` : ""}`
              : "";
            const tip = `实盘成交 ${filled.toFixed(4)} 股${cost != null ? `，实付 $${cost.toFixed(2)}` : ""}${avgPx != null ? `，实际均价 ${avgPx.toFixed(4)}` : ""}${r.price != null ? `（下单限价 ${Number(r.price).toFixed(3)}）` : ""}`;
            return `<span class="pill green" title="${sdEsc(tip)}">成 ${filled.toFixed(1)}${detail}</span>`;
          }
          const rawRef = r.refusal || (r.sent ? "sent" : "skip");
          return `<span class="pill" title="${sdEsc(rawRef)}">${sdEsc(sdRefusalZh(rawRef))}</span>`;
        })();
        const pnl = r.realised_pnl_usdc == null ? "—" : `${Number(r.realised_pnl_usdc) >= 0 ? "+" : "−"}$${Math.abs(Number(r.realised_pnl_usdc)).toFixed(2)}`;
        const qkCell = (() => {
          if(r.action !== "BUY" || r.prob == null || r.price == null) return `<td class="mono muted">—</td>`;
          const pv = Number(r.prob), cv = Number(r.price);
          if(!isFinite(pv) || !isFinite(cv) || cv <= 0 || cv >= 1) return `<td class="mono muted">—</td>`;
          const full = (pv - cv) / (1 - cv);
          const qk = 0.25 * Math.max(0, full);
          const bk = isFinite(r.kelly_bankroll) && r.kelly_bankroll > 0 ? r.kelly_bankroll : 100;
          const rawUsd = qk * bk;
          const cappedUsd = r.kelly_cap != null ? Math.min(r.kelly_cap, rawUsd) : rawUsd;
          const usdStr = ` <span class="muted">($${cappedUsd.toFixed(1)})</span>`;
          const tip = `1/4 凯利 (${r.prob_kind}) = 0.25 × max(0, (${(100*pv).toFixed(1)}% − ${cv.toFixed(3)}) / (1 − ${cv.toFixed(3)})) = ${(100*qk).toFixed(2)}%（全凯利 ${(100*Math.max(0,full)).toFixed(1)}%） · 按基准本金 $${bk.toFixed(0)} 原始 $${rawUsd.toFixed(2)}${r.kelly_cap != null ? `，受当前旋钮封顶 $${r.kelly_cap.toFixed(1)} → $${cappedUsd.toFixed(2)}` : ""}${liveEq != null ? ` · 按当前账户权益 $${liveEq.toFixed(2)} 约 $${(qk*liveEq).toFixed(2)}` : ""}`;
          return `<td class="mono${qk > 0 ? " up" : " muted"}" title="${sdEsc(tip)}">${(100 * qk).toFixed(1)}%${usdStr}</td>`;
        })();
        const r2Tag = r.round2_reentry_reason === "stop"
          ? ` <span class="pill" title="首笔止损清仓后，下一实况小时独立复入第 2 轮">止损复入</span>`
          : r.round2_reentry_reason === "dead_bucket"
            ? ` <span class="pill" title="首笔物理死桶后，下一实况小时独立复入第 2 轮">死桶复入</span>`
            : r.round2_reentry_reason === "tp"
              ? ` <span class="pill" title="首笔止盈后，下一实况小时独立复入第 2 轮">止盈复入</span>`
              : "";
        return `<tr><td class="mono"${tmCell.tip ? ` title="${sdEsc(tmCell.tip)}"` : ""}>${sdEsc(tmCell.text)}</td><td style="white-space:nowrap">${sdEsc(r.lane_label)}</td><td>${sdEsc(hybActLab(r.action))}${r2Tag}</td><td class="mono">${sdEsc(r.execution_mode || "—")}</td><td class="mono">${sdEsc(r.regime_label || "—")}</td><td><b>${sdEsc(r.bucket || "—")}</b>${r.pair_other_bucket ? `+${sdEsc(r.pair_other_bucket)}` : ""}</td><td class="mono">${fmtPct(r.prob)}</td><td class="mono">${fmtAsk(r.price)} / ${fmtSPct(r.edge)}</td>${qkCell}<td>${st}</td><td class="mono">${pnl}</td></tr>`;
      }).join("")
    }</tbody></table></div></div>`;
  })() : "";

  const E = O.latest_eval;
  const obsEvalLine = E ? (() => {
    const laneName = E.sub_lane === "C_postpeak_0_1b" ? "过峰C" : E.sub_lane === "B_afternoon_2b" ? "双桶兜底车道" : "早盘偏移A";
    const status = E.shadow_control ? "0 桶对照"
      : E.filled_shares > 0 ? `已成交 ${sdN(E.filled_shares, 1)} 股`
      : (E.refusal ? `拦截：${sdRefusalZh(E.refusal)}` : "已评估");
    const tgt = E.bucket ? (E.pair_other_bucket ? `${E.bucket}+${E.pair_other_bucket}` : E.bucket) : "—";
    const px = E.pair_cost_sum != null ? `合计 ${fmtAsk(E.pair_cost_sum)}` : (E.yes_ask != null ? `卖一 ${fmtAsk(E.yes_ask)}` : "");
    const probPart = E.seb_target_prob != null
      ? `P_seb <b class="mono">${fmtPct(E.seb_target_prob)}</b>（${E.zone != null ? zTag(Number(E.zone)) : "—"} ${sdEsc(E.zone_label || "")}）`
      : `档位 ${E.zone != null ? zTag(Number(E.zone)) : "—"} ${sdEsc(E.zone_label || "")}`;
    return `<span>偏移/辅助线（${E.evidence_hour != null ? `${String(E.evidence_hour).padStart(2, "0")}:00 · ` : ""}${laneName}）：${probPart} · ${sdEsc(tgt)}${px ? ` · ${px}` : ""} · <b>${sdEsc(status)}</b></span>`;
  })() : "";
  const hybEvalLine = `<span>众数桶车道（${sdEsc(hybRegLab(hybCurRegime))} · 规则 ${sdEsc(HS.rule || "seb_bsm_p1_mode_hybrid_v3")}）：目标 <b class="mono">${sdEsc(hybTargetBucket || "—")}</b>${hybPExec != null ? ` · P_exec <b class="mono">${fmtPct(hybPExec)}</b>` : ""}${hybLiveAsk != null ? ` · 卖一 <b class="mono">${fmtAsk(hybLiveAsk)}</b>` : ""} · <b class="${hybVerdictCls}">${sdEsc(hybVerdictTxt)}</b></span>`;
  const evalBar = `<div class="sd-os-eval muted" style="display:flex;flex-wrap:wrap;gap:4px 14px">${obsEvalLine}${obsEvalLine ? '<span class="sd-os-fsep">|</span>' : ""}${hybEvalLine}</div>`;

  const strategyGuide = (() => {
    const chip = (text, cls = "") => `<span class="sd-sg-chip${cls ? " " + cls : ""}">${sdEsc(text)}</span>`;
    const pill = (k, v) => `<span class="sd-sg-pill"><span>${sdEsc(k)}</span><b class="mono">${sdEsc(v)}</b></span>`;
    const row = (k, html) => `<div class="sd-sg-row"><span class="sd-sg-row-k">${sdEsc(k)}</span><div class="sd-sg-row-v">${html}</div></div>`;
    const fmtH = v => (v != null && isFinite(Number(v))) ? `${Number(v)}h` : "—";
    const fmtK = (v, d = 2) => (v != null && isFinite(Number(v))) ? Number(v).toFixed(d) : "—";
    const laneCard = ({cls, title, scope, hours, hoursTip, pills, rows, foot}) => `<section class="sd-sg-card ${cls}">
      <div class="sd-sg-hd">
        <div class="sd-sg-hd-top">
          <span class="sd-sg-title">${sdEsc(title)}</span>
          <span class="sd-sg-hrs mono"${hoursTip ? ` title="${sdEsc(hoursTip)}"` : ""}>${sdEsc(hours)}</span>
        </div>
        <div class="sd-sg-hd-sub"><span class="sd-sg-scope">${sdEsc(scope)}</span></div>
      </div>
      <div class="sd-sg-pills">${pills.join("")}</div>
      ${rows.join("")}
      <div class="sd-sg-foot">${foot}</div>
    </section>`;

    const holdFoot = `<div class="sd-sg-foot-hd"><span class="sd-sg-badge hold">持有结算</span></div><div class="sd-sg-foot-txt">无独立止损/止盈 · 锁胜后自动 0.999 回收</div>`;
    const dedupChips = !enableB
      ? [chip("双线独立并行：早盘偏移A + 众数桶车道", "ok"), chip("众数桶零OBS拦截", "ok"), chip("双桶兜底已关停", "muted")]
      : (S.dedup_mode === "decouple_a_yield_b"
        ? [chip("顺序：早盘A → 众数桶 → 双桶兜底", "ok"), chip("众数桶零OBS拦截", "ok"), chip("双桶兜底遇活跃众数桶让行 · A死桶解锁")]
        : S.dedup_mode === "decouple_a_resonance_b"
          ? [chip("A ↔ 众数桶完全解耦", "ok"), chip("A 死桶自动解锁双桶兜底", "ok"), chip("双桶兜底 ↔ 众数桶同桶共振 / 异桶互斥")]
          : S.dedup_mode
            ? [chip(`跨线编排：${S.dedup_mode}`)]
            : [chip("顺序：早盘A → 众数桶 → 双桶兜底", "ok")]);

    // Card A: 100% driven by S (obs_vs_fc_shift settings)
    const unitsNormA = Array.isArray(S.allowed_units_a) ? S.allowed_units_a.map(u => String(u).trim().toUpperCase()).filter(Boolean) : [];
    const scopeA = (!unitsNormA.length || (unitsNormA.includes("C") && unitsNormA.includes("F")))
      ? "全站 (°C+°F) · P_seb 单桶"
      : `仅 °${unitsNormA.join("/°")} 站 · P_seb 单桶`;
    const zonesA = (Array.isArray(S.live_zones_a) && S.live_zones_a.length)
      ? S.live_zones_a.map(z => `${Number(z) > 0 ? "+" : ""}${Number(z)}`).join("/")
      : "—";
    const agreeItemsA = ["实况"];
    if(S.require_sky_agreement_a === true) agreeItemsA.push("辐射");
    if(S.require_wind_agreement_a === true) agreeItemsA.push("风向");
    const baseEdgeA = S.min_net_edge_a ?? S.min_seb_edge_a;
    const edgeFormulaA = S.min_kelly_f_a != null
      ? `凯利 ≥${fmtPct(S.min_kelly_f_a)}·(1−ask)`
      : ((S.tau_edge_k_a != null && S.tau_mature_a != null)
        ? `≥${fmtPct(baseEdgeA)}+${S.tau_edge_k_a}·max(0,${S.tau_mature_a}−τ)`
        : `≥${fmtPct(baseEdgeA)}`);
    const tauPillA = (S.min_tau_pos_a != null && S.min_tau_neg_a != null && Number(S.min_tau_pos_a) === Number(S.min_tau_neg_a))
      ? [pill("时相", `τ∈[${fmtPct(S.min_tau_pos_a)},${fmtPct(S.max_tau_a)})`)]
      : [
        pill("热(z>0)", `τ∈[${fmtPct(S.min_tau_pos_a)},${fmtPct(S.max_tau_a)})${S.max_h2p_pos_a ? ` · h2p≤${fmtH(S.max_h2p_pos_a)}` : ""}`),
        pill("冷(z<0)", `τ≥${fmtPct(S.min_tau_neg_a)}${S.max_h2p_neg_a ? ` · h2p≤${fmtH(S.max_h2p_neg_a)}` : ""}`),
      ];
    const cardA = laneCard({
      cls: "lane-a",
      title: "早盘偏移A",
      scope: scopeA,
      hours: dynSchedA.label,
      hoursTip: dynSchedA.tip,
      pills: [
        ...tauPillA,
        ...(hasVarGateA ? [pill("精度门", isI1bA ? "0参 min(1,min(σ²_P0+w²/12,w²)/σ²_fut) (I-1b)" : "0参 min(1,σ²_P0/σ²_fut) (I-1a)")] : []),
        ...(coldCushSigKA > 0 ? [pill("冷上界垫", `≥${coldCushSigKA}·σ_fut`)] : []),
        ...(forbidOpenTailA ? [pill("桶域", "双边有界桶(禁开口)")] : []),
        pill("卖一", `${fmtAsk(S.min_ask_a)}–${fmtAsk(S.max_ask_a)}`),
        pill("平注", `${fmtUsd(S.stake_usdc_a)}${S.taker_require_min_order_shares_a === false ? " · 免5股" : " · ≥5股可0.999回收"}`),
      ],
      rows: [
        row("信号", `<b>P_seb</b> 众数偏离 ${sdEsc(baseLabelShort)} <b class="mono">${sdEsc(zonesA)}</b> 档（领先 <b class="mono">≥${sdEsc(fmtPct(S.min_seb_shift_lead_a))}</b>${S.record_zone_zero_control ? "，0 档仅对照" : ""}）${forbidOpenTailA ? " · 仅双边有界中间桶" : ""}；${sdEsc(agreeItemsA.join("、"))}不得反向`),
        row("风控", `${hasVarGateA ? `0参方差精度比门 <b class="mono">${isI1bA ? "g = min(1, min(σ²_P0 + w²/12, w²) / σ²_fut)" : "g = min(1, σ²_P0 / σ²_fut)"}（λ_A=0 零盘口收缩，含0.999摩擦）</b> · ` : ""}${coldCushSigKA > 0 ? `冷偏移上界安全垫 <b class="mono">hi−μ_fut ≥ ${coldCushSigKA}·σ_fut</b> · ` : ""}点差 <b class="mono">≤${sdEsc(fmtAsk(S.max_spread_a))}</b> · 深度 <b class="mono">≥${sdEsc(fmtUsd(S.min_ask_depth_usdc_a))}</b> · 门槛 <b class="mono">${sdEsc(edgeFormulaA)}</b>`),
      ],
      foot: holdFoot,
    });

    // Card B: 100% driven by S (obs_vs_fc_shift settings)
    const isPureP1B = S.use_pure_p1_b !== false;
    const nearPeakChipB = S.near_peak_tau_b != null
      ? ` / 近峰≥${fmtPct(S.near_peak_tau_b)}·≤${fmtH(S.near_peak_h2p_b)}`
      : "";
    const bSelText = S.use_entangled_pair_b === true
      ? `${isPureP1B ? "纯 <b>P1</b> 纠缠活桶（零 P_seb 耦合）" : "双模纠缠活桶"}：${S.min_kelly_f_b != null ? `凯利 <b class="mono">≥${sdEsc(fmtPct(S.min_kelly_f_b))}</b>·(1−合价)` : `均衡比 <b class="mono">≥${sdEsc(fmtK(S.min_entangle_ratio_b, 2))}</b>`}`
      : S.use_entangled_pair_b === false
        ? "盘口众数为基准，偏移 0 且下界锁死"
        : "选桶器配置待更新";
    const s4Bits = [];
    if(S.max_upper_tail_prob_b != null) s4Bits.push(`上尾 ≤${fmtPct(S.max_upper_tail_prob_b)}`);
    if(S.forbid_cold_underdog_b === true) s4Bits.push("禁冷腿倒挂");
    const cardB = laneCard({
      cls: "lane-b",
      title: "双桶兜底车道",
      scope: isPureP1B ? "全站 · 纯P1双桶补位" : "全站 · 午后双桶",
      hours: dynSchedB.label,
      hoursTip: dynSchedB.tip,
      pills: [
        pill("时相", `τ≥${fmtPct(S.min_tau_b)}${nearPeakChipB}`),
        pill("合价", `≤${fmtAsk(S.afternoon_max_pair_cost)}`),
        ...(s4Bits.length ? [pill("防冲顶", s4Bits.join(" · "))] : []),
        pill(isPureP1B ? "纯P1 EV" : "双模 EV", `≥${fmtPct(S.min_seb_pair_edge_b)}`),
      ],
      rows: [
        row("选桶", `${S.dedup_mode === "decouple_a_yield_b" ? "遇活跃众数桶车道让行 · " : ""}${S.allow_b_after_dead_a ? "A 未入场或死桶解锁" : "A 未入场解锁"}；${bSelText}`),
        row("风控", `单腿卖一 <b class="mono">≥${sdEsc(fmtAsk(S.afternoon_min_leg_ask))}</b>${S.max_pair_spread_sum_b != null ? ` · 总点差 <b class="mono">≤${sdEsc(fmtAsk(S.max_pair_spread_sum_b))}</b>` : ""} · 深度 <b class="mono">≥${sdEsc(fmtUsd(S.afternoon_min_leg_depth_usdc))}</b> · 单腿 <b class="mono">≤${sdEsc(fmtUsd(S.afternoon_max_leg_notional_usdc))}</b> / 合计 <b class="mono">≤${sdEsc(fmtUsd(S.afternoon_max_pair_notional_usdc))}</b>`),
      ],
      foot: holdFoot,
    });

    // Card Mixed 1B: 100% driven by HS (seb_edge_stop settings)
    const comodeTxt = (HS.comode_max_gap != null && Number(HS.comode_max_gap) > 0)
      ? `第一或并列第一桶(≤${fmtPct(HS.comode_max_gap)})`
      : "严格第一众数桶";
    const hasH2pGate = HS.max_entry_hours_to_peak != null && Number(HS.max_entry_hours_to_peak) > 0;
    const entryGatePill = HS.enable_morning_solar_tau_gate === true
      ? pill("准入", "早盘日照进度门控")
      : (hasH2pGate
        ? pill("准入", `τ≥${fmtPct(HS.min_entry_tau)} · 距预计峰值 ≤${fmtH(HS.max_entry_hours_to_peak)}`)
        : pill("准入", `单一 τ≥${fmtPct(HS.min_entry_tau)} (无时钟限)`));
    const askCapM = `${fmtAsk(HS.min_ask)}–${fmtAsk(HS.max_ask)}${HS.f_afternoon_max_ask != null ? ` (°F≤${fmtAsk(HS.f_afternoon_max_ask)})` : ""}`;
    const stopPolicyTxt = HS.stop_policy === "p1_bid_net"
      ? "P1 < 实得卖价（0参现值止损）"
      : (HS.stop_policy === "p1_mid" ? "P1 ≤ 止损中价（纯P1）" : "双模 ≤ 止损中价");
    const stopFoot = HS.enable_stop_loss === true
      ? `<div class="sd-sg-foot-hd"><span class="sd-sg-badge stop">FAK 止损</span>${HS.enable_overpriced_tp === false ? `<span class="sd-sg-badge off">溢价止盈关</span>` : ""}<span class="sd-sg-foot-meta mono">${sdEsc(fmtHrs(HS.stop_local_hours, []))} · ≤${sdEsc(String(HS.max_entries_per_station_day ?? "—"))} 轮复入</span></div><div class="sd-sg-foot-txt">${HS.stop_require_newer_evidence_hour ? "证据更新后" : ""}买一低于入场且死桶或${stopPolicyTxt}（点差 ≤${sdEsc(fmtAsk(HS.max_stop_spread))} · 买一 ≥${sdEsc(fmtAsk(HS.stop_min_bid))} · 深 ≥${sdEsc(String(HS.stop_min_bid_depth_shares ?? "—"))} 股，自动撤 0.999；禁重买旧桶）</div>`
      : `<div class="sd-sg-foot-hd"><span class="sd-sg-badge off">${HS.enable_stop_loss === false ? "止损关闭" : "止损待更新"}</span>${HS.enable_overpriced_tp === false ? `<span class="sd-sg-badge off">溢价止盈关</span>` : ""}</div><div class="sd-sg-foot-txt">持有至结算 · 锁胜后自动 0.999 回收</div>`;
    const isPureP1Brake = bModeH === "p1_entropy_brake";
    const riskPartsM = [
      `点差 <b class="mono">≤${sdEsc(fmtAsk(HS.max_spread))}</b>（超 ${sdEsc(fmtAsk(spFree))} ×${sdEsc(fmtK(spK, 2))}）`,
      `连续方程 <b class="mono">${sdEsc(fmtPct(HS.steady_min_kelly_f ?? 0.28))}·(1−ask) + ${sdEsc(fmtK(HS.falling_knife_low_px_k ?? 0.35, 2))}·跌刀·(1−ask)</b>`,
    ];
    if(HS.require_bayes_product_dominance_1b === true){
      riskPartsM.push(`0参贝叶斯乘积占优门 <b class="mono">P1·q_mid 须居首（否→降级2B）</b>`);
    }
    if(HS.mode_inversion_1b_veto_to_2b === true){
      const invDesc = HS.mode_inversion_1b_bayes_kelly_bypass === true
        ? `（mid落后→转2B；π_Bayes≥1−f_K且60m未跌直通）`
        : `（mid落后盘口头号活桶→否决1B转2B）`;
      riskPartsM.push(`0参众数倒挂否决 <b class="mono">${invDesc}</b>`);
    }
    if(HS.min5_post_rounding_net_ev_filter === true){
      riskPartsM.push(`5股取整净EV护栏 <b class="mono">（含0.999回收摩擦）</b>`);
    }
    if(HS.steady_ask_depth_wall_k != null && Number(HS.steady_ask_depth_wall_k) > 0){
      riskPartsM.push(`卖盘厚墙 <b class="mono">k=${sdEsc(fmtK(HS.steady_ask_depth_wall_k, 2))}</b>`);
    }
    if(HS.prepeak_horizon_penalty_k != null && Number(HS.prepeak_horizon_penalty_k) > 0){
      riskPartsM.push(`峰前惩罚 <b class="mono">h2p:${sdEsc(fmtK(HS.prepeak_horizon_penalty_k, 3))}</b>`);
    }
    const cardMixed = laneCard({
      cls: "lane-m",
      title: "众数桶车道 · 1B",
      scope: "全站 · 纯P1单桶（核心）",
      hours: dynSchedM.label,
      hoursTip: dynSchedM.tip,
      pills: [
        entryGatePill,
        pill("卖一", askCapM),
        pill("凯利底线", `≥${fmtPct(HS.steady_min_kelly_f ?? 0.28)}`),
        pill("平注", fmtUsd(HS.stake_usdc ?? 3)),
      ],
      rows: [
        row("信念", `<span class="mono" title="${sdEsc(hybPExecDesc)}">${sdEsc(hybPExecDesc)}</span>；${isPureP1Brake ? "纯 <b>P1</b> 零 Stage-A 耦合，选" : "双模同桶选"} <b>${sdEsc(comodeTxt)}</b>`),
        row("风控", riskPartsM.join(" · ")),
      ],
      foot: stopFoot,
    });

    // Card 2B: 100% driven by HS (seb_edge_stop settings), rendered only when enable_2b_cover === true
    const card2B = HS.enable_2b_cover === true ? laneCard({
      cls: "lane-2b",
      title: "众数桶车道 · 2B",
      scope: "全站 · 降级双桶覆盖",
      hours: dynSched2B.label,
      hoursTip: dynSched2B.tip,
      pills: HS.enable_zero_magic_2b_v_bracket === true ? [
        pill("准入", `纯 τ≥${fmtPct(HS.min_tau_2b)}`),
        pill("对偶覆盖", `≥1−f_K (${fmtPct(1 - (HS.steady_min_kelly_f ?? 0.28))})`),
        pill("V型均衡", "P_weak≥max(P_out, f_K·P_strong)"),
        pill("单腿顶价", `≤${fmtAsk(HS.max_ask)}`),
        pill("双桶上限", `≤${fmtUsd(HS.max_pair_notional_usdc)} (注水等赔)`),
      ] : [
        pill("准入", `纯 τ≥${fmtPct(HS.min_tau_2b)}`),
        pill("单腿/合计", `≥${fmtPct(HS.min_leg_p_exec_2b)} / ≥${fmtPct(HS.min_pair_p_exec)}`),
        pill("合价", `${fmtAsk(HS.min_pair_cost_2b)}–${fmtAsk(HS.max_pair_cost_2b)}`),
        pill(isPureP1Brake ? "纯P1 EV" : "双模 EV", `≥${fmtPct(HS.min_pair_share_ev_roi_2b)}`),
      ],
      rows: [
        row("触发", "众数桶·1B 未触发或弱把握被凯利/门槛拒绝后，原生降级评估相邻双桶互补覆盖"),
        row("风控", HS.enable_zero_magic_2b_v_bracket === true
          ? `总点差 <b class="mono">≤${sdEsc(fmtAsk(HS.max_pair_spread_sum_2b))}</b> · 0参注水等赔配股 <b class="mono">C_tot/min(q)≤${sdEsc(fmtAsk((HS.max_pair_notional_usdc != null ? Number(HS.max_pair_notional_usdc) : 4.5) / 5))}</b> · 0参贝叶斯并集后验 <b class="mono">π_Bayes(B1∪B2)≥1−f_K</b> · 5股凑整条件赔付凯利守恒 <b class="mono">EV_net≥f_K·(W̄−C_tot)（含0.999摩擦）</b>`
          : `总点差 <b class="mono">≤${sdEsc(fmtAsk(HS.max_pair_spread_sum_2b))}</b> · ${isPureP1Brake ? "纯 P1" : "双模"}股数加权预期收益率 <b class="mono">≥${sdEsc(fmtPct(HS.min_pair_share_ev_roi_2b))}</b>${HS.min5_post_rounding_net_ev_filter === true ? ` · 5股取整净EV护栏 <b class="mono">（含0.999回收摩擦）</b>` : ""}`),
      ],
      foot: holdFoot,
    }) : "";

    const cardBHtml = enableB ? cardB : "";
    const nGuideCards = 2 + (HS.enable_2b_cover === true ? 1 : 0) + (enableB ? 1 : 0);
    const gridCls = nGuideCards >= 4 ? "sd-sg-grid" : "sd-sg-grid is-3";
    const sumPills = [
      `<span class="sd-sg-mini lane-a">早盘偏移A</span>`,
      `<span class="sd-sg-mini lane-m">众数桶·1B</span>`,
      ...(HS.enable_2b_cover === true ? [`<span class="sd-sg-mini lane-2b">众数桶·2B</span>`] : []),
      ...(enableB ? [`<span class="sd-sg-mini lane-b">双桶兜底</span>`] : []),
    ].join("");
    return `<details class="sd-os-regcard is-guide" open>
      <summary class="sd-os-regcard-sum">
        <span class="sd-os-regcard-hl"><b>车道策略与买卖条件</b>${sumPills}</span>
        <span class="sd-os-regcard-hr"><span class="sd-os-regcard-btn"><span class="sd-lbl-open">展开策略</span><span class="sd-lbl-close">收起策略</span> <i class="sd-os-regcard-chev">▾</i></span></span>
      </summary>
      <div class="sd-os-guide">
        <div class="sd-sg-bar">
          <span class="sd-sg-bar-lbl">共同条件</span>
          ${chip("站点当地时间")}
          ${chip("当小时新鲜证据")}
          ${chip("新鲜官方盘口")}
          ${dedupChips.join("")}
          <span class="muted" style="margin-left:auto;font-size:10.5px">— 表示配置待更新</span>
        </div>
        <div class="${gridCls}">${cardA}${cardMixed}${card2B}${cardBHtml}</div>
        <div class="sd-sg-bar">
          <span class="sd-sg-bar-lbl">锁胜回收</span>
          ${chip("只卖不买", "ok")}
          ${chip("官方盘口新鲜 · 0.001 刻度")}
          ${chip("0.999 GTC 卖单", "warn")}
          ${chip("己方卖一 ≤0.01 死腿跳过", "muted")}
        </div>
      </div></details>`;
  })();

  const execInnerBlock = (hybRecBlock || orderSnapBlock) ? `<div class="sd-os-exec-merge" style="margin-top:10px;padding-top:10px;border-top:1px solid var(--line,rgba(148,163,184,.28))">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px">
      <span class="sd-os-regcard-hl">
        <b style="font-size:12px">实盘执行明细</b>
        ${allLaneRecs.length ? `<span class="sd-sg-chip">成交 ${allLaneRecs.length} 条</span>` : ""}
        ${snaps.length ? `<span class="sd-sg-chip ok">快照 ${snaps.length} 笔</span>` : ""}
      </span>
      <span class="muted" style="font-size:11px">仅显示全车道实盘成交记录 · 已去重</span>
    </div>
    ${hybRecBlock}
    ${orderSnapBlock}
  </div>` : "";

  const laneAndExecPanel = `<section class="sd-os-logbox is-lanes">
    <div class="sd-os-logbox-h">
      <span class="sd-os-regcard-hl">
        <b>实时车道决策与执行明细</b>
        <span class="sd-sg-chip${laneDecisionRows.topChipOk ? " ok" : " muted"}">${laneDecisionRows.topChipTxt}</span>
        ${allLaneRecs.length ? `<span class="sd-sg-chip">成交 ${allLaneRecs.length} 条</span>` : ""}
      </span>
      <span class="muted" style="font-size:11px">${laneDecisionRows.rightHint}</span>
    </div>
    <div class="sd-os-logbox-body">${laneDecisionRows.boardHtml}${execInnerBlock}</div>
  </section>`;

  const execTitleStr = enableB
    ? "早盘偏移A · 众数桶车道 · 双桶兜底车道"
    : "早盘偏移A · 众数桶车道（1B + 2B）";
  return `<div class="sd-obs-shift">
    <div class="sd-os-top">
      <div class="sd-os-title"><b>${execTitleStr}</b>${laneStatePill}${hybStatePill}${hybPausePill}${hybConsensusBadge}</div>
    </div>
    ${strategyGuide}
    ${unifiedBucketGrid}
    ${laneAndExecPanel}
  </div>`;
}
// 逐小时云与辐射：实况对预报 (user 2026-10-07「实况观测的云和辐射对比预测的差
// 异在哪里，标注出来」).  Built by station_day_board._hourly_vs_forecast; this
// only draws it: each past hour's report beside the forecast hour, the
// differences tagged and the cells that differ tinted.
function sdSky(day){
  // User 2026-10-09「内容排版太复杂、有重复内容」: one summary line, one table
  // whose cells read 实况 · 预报 with the off-forecast cells tinted, the
  // differences written once (the table's last column), and a two-line note.
  const baseDay = String((day && day.event_date) || "");
  const hist = (typeof SD !== "undefined" && SD && SD.skyHist && baseDay) ? SD.skyHist[baseDay] : null;
  const isHistoryView = Boolean(hist && hist.date && hist.date !== baseDay);
  const viewDate = isHistoryView ? hist.date : baseDay;
  const navHtml = typeof sdMetarDateBar === "function" ? sdMetarDateBar(baseDay, viewDate, {loading: Boolean(isHistoryView && hist.loading)}) : "";
  if(isHistoryView && hist.loading){
    return `<details open class="sd-skybox"><summary><b>实况（真实观测）</b> <span class="sd-sub">正在读取 ${sdEsc(viewDate)} 历史数据…</span></summary>
      <div class="sd-metar-section"><div class="sd-metar-head"><h3 class="sd-t">METAR 实况</h3>${navHtml}</div>
      <div class="muted sd-metar-status">正在读取 ${sdEsc(viewDate)} 全部 24 小时 METAR 实况与预报…</div></div></details>`;
  }
  if(isHistoryView && hist.error){
    return `<details open class="sd-skybox"><summary><b>实况（真实观测）</b> <span class="sd-sub down">${sdEsc(viewDate)} 读取失败</span></summary>
      <div class="sd-metar-section"><div class="sd-metar-head"><h3 class="sd-t">METAR 实况</h3>${navHtml}</div>
      <div class="down sd-metar-status">${sdEsc(hist.error)} <button type="button" class="sd-btn sd-metar-btn" onclick="sdSkyPickDay('${sdEsc(baseDay)}','${sdEsc(viewDate)}')">重试</button></div></div></details>`;
  }
  const activeDay = (isHistoryView && hist.payload) ? {
    ...day,
    event_date: hist.payload.event_date || viewDate,
    role: hist.payload.role || "history",
    metar: hist.payload.metar || [],
    running_high_c: hist.payload.running_high_c,
    precip_sat: hist.payload.precip_sat || null,
    hourly_sky: hist.payload.hourly_sky || null,
  } : day;
  day = activeDay;
  const H = day.hourly_sky;
  if(!H){
    return isHistoryView
      ? `<details open class="sd-skybox"><summary><b>实况（真实观测）</b> <span class="sd-sub">${sdEsc(viewDate)} 暂无数据</span></summary>
        <div class="sd-metar-section"><div class="sd-metar-head"><h3 class="sd-t">METAR 实况</h3>${navHtml}</div>
        <div class="muted sd-metar-status">${sdEsc(viewDate)} 暂无 METAR 实况记录</div></div></details>`
      : "";
  }
  if(!H.available && ![...(H.rows || []), ...(H.subhourly_obs || [])].some(r => r.obs)){
    return isHistoryView
      ? `<details open class="sd-skybox"><summary><b>实况（真实观测）</b> <span class="sd-sub">${sdEsc(viewDate)} 无实况与预报</span></summary>
        <div class="sd-metar-section"><div class="sd-metar-head"><h3 class="sd-t">METAR 实况</h3>${navHtml}</div>
        <div class="muted sd-metar-status">${sdEsc(viewDate)} 暂无 METAR 实况与预报（${sdEsc(H.reason || "—")}）</div></div></details>`
      : `<div class="sd-ev muted">实况（真实观测）：预报读不到（${sdEsc(H.reason || "—")}）</div>`;
  }
  const sat = H.satellite || {};
  const isP0Temp = H.temp_ref_mode === "P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE";
  const p0Mu = H.temp_ref_p0_mu_c;
  const p0SysList = Array.isArray(H.temp_ref_native_systems) ? H.temp_ref_native_systems : [];
  const p0Sys = p0SysList.join("/");
  const fcVal = (f, key) => key === "temp_c" && f && f.temp_c_p0 != null ? f.temp_c_p0 : ((f || {})[key + "_d1"] ?? (f || {})[key]);
  const satCloud = sat.product === "jaxa_ptree_himawari" && !sat.upstream_suspended;
  const satLimbBias = Boolean(sat.limb_biased || (sat.fallback_from === "jaxa_ptree_himawari" && sat.product === "eumetsat_lsa_saf_iodc" && sat.vza_deg != null && Number(sat.vza_deg) >= 70));
  const pc0 = v => v == null ? "—" : Math.round(v) + "%";
  const w = v => v == null ? "—" : String(Math.round(v));
  const deg = v => v == null ? "—" : `${typeof sdTempV === "function" ? sdTempV(v, 1, day) : sdN(v, 1)}°`;
  // Colour is the direction it pushes the temperature (user 2026-10-10「实况的云
  // 比预报的多，不应该偏暖……统一为冷暖两个方向的颜色」): red warm, blue cold.
  // More cloud, weaker sun, haze and rain are cold; less cloud, stronger sun
  // and a warmer reading are warm -- not "more is red" whatever the quantity.
  const warmth = x => (x.kind === "cloud" ? x.dir !== "more" : x.kind === "sw" || x.kind === "temp" ? x.dir === "more" : false) ? "sd-warm" : "sd-cold";
  const tone = (r, kind) => { const d = (r.diffs || []).find(x => x.kind === kind); return d ? " " + warmth(d) : ""; };
  // The hours still to come on top, the farthest first (user 2026-10-15「显示
  // 未来小时，在上！」「倒数，最远的在最上」), then the observed hours newest
  // first: one timeline read downwards from the end of the day.
  const isFuture = r => !r.past && !r.obs;
  const hourly = (H.rows || []).map(r => ({...r, _sortMin: Number(r.hour) * 60}));
  const subAll = (H.subhourly_obs || []).map(r => ({...r, _sub: true, _sortMin: Number(r.hour) * 60 + Number(r.minute || 0)}));
  const timeline = hourly.concat(subAll);
  const daylit = r => Number.isFinite(r.sun_elev_deg) && r.sun_elev_deg >= 0;
  const sunriseMin = Math.min(...timeline.filter(daylit).map(r => r._sortMin));
  const endMin = Math.min(8 * 60, sunriseMin);
  const beforeSunrise = r => r._sortMin < sunriseMin && (r.sun_elev_deg < 0 || (r.sun_elev_deg == null && r._sortMin <= endMin));
  const obsMinute = r => {
    const local = r._sub ? r.local : r.obs_local;
    const t = /^(\d{2}):(\d{2})$/.exec(local || "");
    return t ? Number(t[1]) * 60 + Number(t[2]) : null;
  };
  const obsOrder = (a, b) => {
    const utcA = Date.parse(a.valid_at_utc), utcB = Date.parse(b.valid_at_utc);
    return (Number.isFinite(utcA) && Number.isFinite(utcB) ? utcA - utcB : 0)
      || (obsMinute(a) ?? a._sortMin) - (obsMinute(b) ?? b._sortMin);
  };
  const latestDayHigh = timeline.filter(r => r.obs && r.is_day_high).sort(obsOrder).at(-1);
  const p0TempVals = hourly
    .map(r => (r.forecast && r.forecast.temp_c_p0 != null && isFinite(Number(r.forecast.temp_c_p0))) ? Number(r.forecast.temp_c_p0) : null)
    .filter(v => v != null);
  const p0TempPeakC = p0TempVals.length ? Math.max(...p0TempVals) : null;
  const sortSky = (a, b) => Number(isFuture(b)) - Number(isFuture(a)) || b._sortMin - a._sortMin || obsOrder(b, a);
  const earlyOrdered = timeline.filter(beforeSunrise).sort(sortSky);
  // Show full 24 hours (pre-sunrise, daylight, post-sunset) plus all sub-hourly reports in the main METAR table.
  const ordered = timeline.slice().sort(sortSky);
  const allOrdered = ordered;
  const subVisible = allOrdered.filter(r => r._sub);
  const reports = new Map();
  for(const r of timeline.filter(r => r.obs).sort(obsOrder)){
    const min = obsMinute(r);
    if(min == null || min < 0 || min > endMin) continue;
    // Cached payloads can use the row's angle only when its report is at the displayed time.
    const sun = r.obs_sun_elev_deg ?? (min === r._sortMin ? r.sun_elev_deg : null);
    if(Number.isFinite(sun) && sun < 0) reports.set(r.valid_at_utc || min, {min, obs: r.obs});
  }
  const night = earlyOrdered.length || reports.size ? {reports: [...reports.values()], endMin} : null;
  // The newest 10-minute scan sits in the hour it falls in (user 2026-10-15「此刻
  // 日照移动到下方小时轴里对应的小时显示」): a scan at 13:20 is in the hour
  // ending 14:00, shown there until that hour's mean arrives -- a dot marks it
  // as one scan, its time on hover (user 2026-10-15「14:00里的13:40这个时间放
  // 这里很奇怪」).
  const L = sat.latest;
  const scanAt = L && L.sw_wm2 != null ? sdLocal(L.scan_utc, true) : null;   // "MM-DD HH:MM"
  const scanHour = scanAt && scanAt.slice(0, 5) === String(day.event_date || "").slice(5)
    ? Number(scanAt.slice(6, 8)) + (scanAt.slice(9, 11) === "00" ? 0 : 1) : null;
  // Said in the cell, not only on hover (user 2026-10-19「这里的343,无法看出是
  // 累计几次的」): one scan, at this time -- not a sum, not yet the hour's mean.
  // Which of the hour's six 10-minute scans it is (user「这里的343是第几次的？」):
  // the hour ending HH:00 holds the scans at (HH-1):10 .. HH:00.
  const scanMin = scanAt ? Number(scanAt.slice(9, 11)) : null;
  const scanNth = scanMin == null ? "?" : scanMin === 0 ? 6 : Math.floor(scanMin / 10);
  const scanSrcLabel = sat.product === "himawari_l1b_heliosat_v1"
    ? "NOAA AWS Himawari-9 L1b 10 分钟单次扫描（Heliosat-2 反演）"
    : sat.product === "dwd_sis_ea_v4"
      ? "DWD Open Data SIS 10 分钟单次扫描（EAv4）"
      : "JAXA Himawari 10 分钟单次扫描（L2）";
  const scanWaitMin = sat.product === "himawari_l1b_heliosat_v1" ? "65" : "75";
  const scanTip = scanHour == null ? "" : `${scanSrcLabel}，这一小时 6 次扫描里的第 ${scanNth} 次，扫描于 ${scanAt}（当地），读于 ${sdLocal(L.read_at_utc, true)}；这是一张快照的瞬时强度，不是累计，也还不是这一小时的平均——小时平均约在小时开始后 ${scanWaitMin} 分钟到，到了就替换它；第二行百分比是这张快照对这一小时预报平均的比`;
  const pair = (obs, fc, tip, cls) => `<td class="mono sd-sky-num${cls}" title="${sdEsc(tip || "")}"><b>${obs}</b><span class="sd-sep">/</span><span class="muted">${fc}</span></td>`;
  const cloudCell = (obs, fc, tip, cls, wxBody) => `<td class="mono sd-sky-num sd-sky-cloud${cls}" title="${sdEsc(tip || "")}"><div class="sd-cloud-main"><b>${obs}</b><span class="sd-sep">/</span><span class="muted">${fc}</span></div>${wxBody ? `<div class="sd-sky-wx">${wxBody}</div>` : ""}</td>`;
  const swPair = (obs, fc, subHtml, tip, cls) => `<td class="mono sd-sky-num sd-sky-sw${cls}" title="${sdEsc(tip || "")}"><div class="sd-sw-main"><b>${obs}</b><span class="sd-sep">/</span><span class="muted">${fc}</span></div>${subHtml ? `<div class="sd-sw-sub">${subHtml}</div>` : ""}</td>`;
  // User 2026-12-05: 把 METAR 里的风（含中文）、气压、逐报 Δ 与趋势组并入「逐小时天气实况与预报」表格
  const metarList = day.metar || [];
  const metarByUtc = new Map(), metarByLocal = new Map(), metarByHour = new Map(), metarPrevByRef = new Map();
  for(let i = 0; i < metarList.length; i++){
    const m = metarList[i];
    metarPrevByRef.set(m, i > 0 ? metarList[i - 1] : null);
    if(m.valid_at_utc) metarByUtc.set(m.valid_at_utc, m);
    if(m.local) metarByLocal.set(m.local, m);
    const hm = /^(\d{2}):(\d{2})$/.exec(m.local || "");
    if(hm){
      const hhKey = Number(hm[1]), mmVal = Number(hm[2]);
      const prev = metarByHour.get(hhKey);
      if(!prev || Math.abs(mmVal - 0) < Math.abs(prev._mm - 0)) metarByHour.set(hhKey, {m, _mm: mmVal});
    }
  }
  const metarForRow = r => {
    if(r.valid_at_utc && metarByUtc.has(r.valid_at_utc)) return metarByUtc.get(r.valid_at_utc);
    const loc = r._sub ? r.local : r.obs_local;
    if(loc && metarByLocal.has(loc)) return metarByLocal.get(loc);
    if(!r._sub && r.obs && metarByHour.has(Number(r.hour))) return metarByHour.get(Number(r.hour)).m;
    return null;
  };
  const tempDeltaOf = r => {
    const m = metarForRow(r), prev = m ? metarPrevByRef.get(m) : null;
    if(!(m && prev && m.temp_c != null && prev.temp_c != null)) return "";
    const tn = typeof sdTempNum === "function" ? sdTempNum(m.temp_c, day) : m.temp_c;
    const tp = typeof sdTempNum === "function" ? sdTempNum(prev.temp_c, day) : prev.temp_c;
    return sdDelta(tn, tp, 1, true);
  };
  const fmtCloudHeightFirst = s => String(s || "").replace(/(少云|疏云|多云|阴天|垂直能见度)\s*(\d+)\s*m/g, "$2m $1");
  const fmtCloudAlignedHtml = s => {
    const norm = fmtCloudHeightFirst(s);
    const parts = norm.split(/\s*[，,]\s*/).filter(Boolean);
    const renderOne = part => {
      const m = /^(\d+)m\s+(少云|疏云|多云|阴天|垂直能见度)(.*)$/.exec(part.trim());
      if(!m) return sdEsc(part);
      const h = Number(m[1]);
      const tier = h < 2000 ? "低" : h <= 6000 ? "中" : "高";
      const tierCls = h < 2000 ? "sd-cld-lo" : h <= 6000 ? "sd-cld-mid" : "sd-cld-hi";
      const tierTip = h < 2000 ? "低云（<2000m）" : h <= 6000 ? "中云（2000–6000m）" : "高云（>6000m）";
      return `<span class="sd-cld-item"><span class="sd-cld-tier ${tierCls}" title="${tierTip}">${tier}</span><span class="sd-cld-h">${sdEsc(m[1])}m</span><span class="sd-cld-k">${sdEsc(m[2] + (m[3] || ""))}</span></span>`;
    };
    return parts.map(renderOne).join('<span class="sd-sep">/</span>');
  };
  const trendUtcToLocal = (hhmm, baseIso) => {
    const m = /^(\d{2})(\d{2})$/.exec(String(hhmm || ""));
    if(!m) return "";
    const hh = Number(m[1]), mm = Number(m[2]);
    if(hh > 23 || mm > 59) return "";
    const baseMs = Date.parse(baseIso || "");
    if(!isFinite(baseMs)) return `${m[1]}:${m[2]}`;
    const bd = new Date(baseMs);
    let candMs = Date.UTC(bd.getUTCFullYear(), bd.getUTCMonth(), bd.getUTCDate(), hh, mm, 0);
    if(candMs < baseMs - 6 * 3600e3) candMs += 86400e3;
    else if(candMs > baseMs + 18 * 3600e3) candMs -= 86400e3;
    const loc = sdLocal(new Date(candMs).toISOString(), false);
    return loc && loc !== "—" ? loc : `${m[1]}:${m[2]}`;
  };
  const trendHtmlOf = r => {
    const m = metarForRow(r), tr = (m && m.groups && m.groups.trend) || null;
    const list = !tr ? [] : Array.isArray(tr) ? tr : [tr];
    if(!list.length) return "";
    const baseIso = (m && m.valid_at_utc) || r.valid_at_utc || "";
    return list.map(g => {
      const raw = g && g.raw ? String(g.raw).trim() : "";
      const txt = g && g.text ? String(g.text).trim() : "";
      const isNosig = /^NOSIG$/i.test(raw) || /^(?:未来\s*2\s*小时|两小时内)?无(?:明显)?变化$/.test(txt);
      if(isNosig) return "";
      const atM = /\bAT(\d{4})\b/i.exec(raw);
      const fmM = /\bFM(\d{4})\b/i.exec(raw);
      const tlM = /\bTL(\d{4})\b/i.exec(raw);
      const timeStr = atM ? trendUtcToLocal(atM[1], baseIso)
        : (fmM && tlM) ? `${trendUtcToLocal(fmM[1], baseIso)}–${trendUtcToLocal(tlM[1], baseIso)}`
        : fmM ? `${trendUtcToLocal(fmM[1], baseIso)}起`
        : tlM ? `${trendUtcToLocal(tlM[1], baseIso)}前` : "";
      let zh = fmtCloudHeightFirst(
        txt
          .replace(/\b(?:BECMG|TEMPO|NOSIG|AT\d{4}|FM\d{4}|TL\d{4})\b/gi, "")
          .replace(/\s+/g, " ")
          .trim()
      );
      let arrow = "↓";
      if(/^逐渐转为\s*/.test(zh)){
        arrow = "↓";
        zh = zh.replace(/^逐渐转为\s*/, "").trim();
      } else if(/^短时\s*/.test(zh) || /^TEMPO\b/i.test(raw)){
        arrow = "↓ 短时";
        zh = zh.replace(/^短时\s*/, "").trim();
      } else if(!zh && !/^BECMG\b/i.test(raw)){
        zh = raw;
      }
      const midText = `${arrow}${timeStr ? ` ${timeStr}` : ""}`;
      const bodyHtml = zh ? `<div class="sd-sky-trend-ln" title="${sdEsc(raw ? `${raw}（${midText} ${zh}）` : `${midText} ${zh}`)}"><span class="sd-sky-zh">${fmtCloudAlignedHtml(zh)}</span></div>` : "";
      const fullTip = raw ? `${raw}（${midText}${zh ? ` ${zh}` : ""}）` : `${midText}${zh ? ` ${zh}` : ""}`;
      return `<div class="sd-sky-trend-mid" title="${sdEsc(fullTip)}">${sdEsc(midText)}</div>${bodyHtml}`;
    }).join("");
  };
  const WX_CODE_ZH = {
    BR: "轻雾", HZ: "霾", FG: "雾", FZFG: "冻雾", BCFG: "散片雾", MIFG: "浅雾", PRFG: "部分雾",
    FU: "烟", DU: "浮尘", SA: "沙", BLDU: "扬尘", BLSA: "扬沙", VA: "火山灰",
    RA: "雨", DZ: "毛毛雨", SN: "雪", SHRA: "阵雨", TSRA: "雷雨", TS: "雷暴",
    FZRA: "冻雨", FZDZ: "冻毛毛雨", SHSN: "阵雪", RASN: "雨夹雪", SNRA: "雪夹雨",
    GR: "冰雹", GS: "霰", PL: "冰粒", SG: "米雪", IC: "冰晶", UP: "未知降水",
    SQ: "飑", VCSH: "附近阵雨", VCTS: "附近雷暴", VCFG: "附近雾", NSW: "无重要天气",
  };
  const ZH_TO_WX_CODE = {
    "轻雾": "BR", "霾": "HZ", "雾": "FG", "冻雾": "FZFG", "散片雾": "BCFG", "浅雾": "MIFG",
    "烟": "FU", "浮尘": "DU", "沙": "SA", "雨": "RA", "小雨": "-RA", "大雨": "+RA", "强雨": "+RA",
    "毛毛雨": "DZ", "小毛毛雨": "-DZ", "阵雨": "SHRA", "小阵雨": "-SHRA", "强阵雨": "+SHRA",
    "雷雨": "TSRA", "雷暴": "TS", "雪": "SN", "小雪": "-SN", "冻雨": "FZRA", "冻毛毛雨": "FZDZ",
    "冰雹": "GR", "附近阵雨": "VCSH", "附近雷暴": "VCTS", "天气转好": "NSW", "无重要天气": "NSW",
  };
  const fmtCodePair = (raw, zh, cls) => {
    const code = String(raw || "").trim();
    const note = fmtCloudHeightFirst(String(zh || "").trim());
    const spanCls = cls ? ` class="${cls}"` : "";
    const inner = fmtCloudAlignedHtml(note || code);
    if(code && note && code !== note){
      return `<span${spanCls} title="${sdEsc(`${code}：${note}`)}">${inner}</span>`;
    }
    return `<span${spanCls}>${inner}</span>`;
  };
  const fmtFallbackCloudHtml = c => {
    const s = String(c || "").trim();
    if(!s) return "";
    if(/^NSC$/i.test(s)) return fmtCodePair("NSC", "无重要云");
    if(/^CAVOK$/i.test(s)) return fmtCodePair("CAVOK", "晴好≥10km");
    if(/^(SKC|CLR)$/i.test(s)) return fmtCodePair(s.toUpperCase(), "晴空");
    if(/^NCD$/i.test(s)) return fmtCodePair("NCD", "无云");
    const m = /^(FEW|SCT|BKN|OVC|VV)(\d{3}|\/\/\/)(CB|TCU|\/\/\/)?$/i.exec(s);
    if(m){
      const zhMap = {FEW: "少云", SCT: "疏云", BKN: "多云", OVC: "阴天", VV: "垂直能见度"};
      const k = m[1].toUpperCase();
      const h = m[2] === "///" ? "" : `${Math.round(Number(m[2]) * 3.048) * 10} m `;
      const cv = m[3] && m[3].toUpperCase() === "CB" ? "·积雨云" : m[3] && m[3].toUpperCase() === "TCU" ? "·浓积云" : "";
      return fmtCodePair(s.toUpperCase(), `${h}${zhMap[k] || k}${cv}`);
    }
    return fmtCodePair(s, "");
  };
  const resolveWxItem = (rawIn, zhIn, precipFlag) => {
    const raw = String(rawIn || "").trim();
    const zhRaw = String(zhIn || "").trim();
    if(!raw && !zhRaw) return null;
    if(zhRaw && raw && raw !== zhRaw){
      const isPrecip = Boolean(precipFlag) || /雨|雪|雹|雷|霰/.test(zhRaw);
      const isObsc = /雾|霾|烟|尘|沙/.test(zhRaw);
      return {code: raw.toUpperCase(), label: zhRaw, isPrecip, isObsc, tip: `${raw}：${zhRaw}`};
    }
    const tok = raw || zhRaw;
    if(ZH_TO_WX_CODE[tok]){
      const code = ZH_TO_WX_CODE[tok];
      return {code, label: tok, isPrecip: /雨|雪|雹|雷|霰/.test(tok), isObsc: /雾|霾|烟|尘|沙/.test(tok), tip: `${code}：${tok}`};
    }
    const u = tok.toUpperCase();
    const isRe = u.startsWith("RE") && u.length > 3;
    const core = isRe ? u.slice(2) : u;
    const pref = core.startsWith("-") ? "小" : core.startsWith("+") ? "强" : core.startsWith("VC") ? "附近" : "";
    const body = core.startsWith("VC") ? core.slice(2) : (core.startsWith("-") || core.startsWith("+")) ? core.slice(1) : core;
    const baseZh = WX_CODE_ZH[core] || WX_CODE_ZH[body] || "";
    const label = baseZh ? `${isRe ? "近时" : ""}${WX_CODE_ZH[core] ? baseZh : pref + baseZh}` : tok;
    const isPrecip = Boolean(precipFlag) || (/RA|DZ|SN|SH|TS|GR|GS|PL|SG|UP/.test(u) && !u.startsWith("VC") && !isRe);
    const isObsc = /\b(FG|FZFG|BCFG|MIFG|PRFG|BR|HZ|FU|DU|SA|BLDU|BLSA|VA)\b/.test(u) || /雾|霾|烟|尘|沙/.test(label);
    return {code: u, label, isPrecip, isObsc, tip: baseZh && label !== tok ? `${tok}：${label}` : tok};
  };
  const wxItemsOf = (r, o) => {
    const m = metarForRow(r);
    const g = (m && m.groups) || null;
    const items = [];
    const seen = new Set();
    const pushItem = it => {
      if(!it || !it.label) return;
      const k = `${it.label}|${it.code}`;
      if(seen.has(it.label) || seen.has(k)) return;
      seen.add(it.label);
      seen.add(k);
      items.push(it);
    };
    if(g && Array.isArray(g.wx) && g.wx.length){
      for(const wg of g.wx){
        if(!wg) continue;
        pushItem(resolveWxItem(wg.raw, wg.text, wg.precip));
      }
    } else if(o && Array.isArray(o.weathers)){
      for(const wx of o.weathers){
        pushItem(resolveWxItem(wx, "", false));
      }
    }
    return items;
  };
  const wxHtmlOf = (r, o) => {
    const m = metarForRow(r);
    const g = (m && m.groups) || null;
    const parts = [];
    const seen = new Set();
    const pushUnique = (key, html) => {
      const k = String(key || "").toUpperCase();
      if(!html || (k && seen.has(k))) return;
      if(k) seen.add(k);
      parts.push(html);
    };
    if(g){
      if(g.vis && /^CAVOK$/i.test(String(g.vis.raw || ""))){
        pushUnique("CAVOK", fmtCodePair("CAVOK", "晴好≥10km"));
      }
      for(const cg of (g.cloud || [])){
        if(!cg) continue;
        pushUnique(cg.raw || cg.text, fmtCodePair(cg.raw, cg.text));
      }
    }
    if(!parts.length && o){
      for(const c of (o.clouds || [])){
        pushUnique(c, fmtFallbackCloudHtml(c));
      }
    }
    return parts.length ? `<div class="sd-sky-wx-ln">${parts.join('<span class="sd-sep">/</span>')}</div>` : "";
  };
  const windQnhCells = (r, o) => {
    const m = metarForRow(r), prev = m ? metarPrevByRef.get(m) : null;
    const g = (m && m.groups) || {}, pg = (prev && prev.groups) || {};
    const wg = g.wind, qg = g.qnh, pqg = pg.qnh;
    let windHtml = '<span class="muted">—</span>', windTip = "";
    if(wg && wg.text){
      const parts = String(wg.text).split("，");
      windHtml = parts.length > 1
        ? `<div>${sdEsc(parts[0])}</div><small class="muted">${sdEsc(parts.slice(1).join("，"))}</small>`
        : sdEsc(parts[0]);
      windTip = wg.raw ? `METAR 风组 ${wg.raw}（${wg.text}）` : wg.text;
    } else if(o && o.wind_mps != null && isFinite(o.wind_mps)){
      windHtml = `${sdN(o.wind_mps, 1)} m/s`;
    }
    let qnhHtml = '<span class="muted">—</span>', qnhTip = "";
    if(qg && qg.hpa != null && isFinite(qg.hpa)){
      const dq = (pqg && pqg.hpa != null && isFinite(pqg.hpa)) ? sdDelta(qg.hpa, pqg.hpa, 0, null) : "";
      qnhHtml = `<b>${sdN(qg.hpa, 0)}</b>${dq}`;
      qnhTip = qg.raw ? `METAR 气压 ${qg.raw}（${sdN(qg.hpa, 0)} hPa）` : `${sdN(qg.hpa, 0)} hPa`;
    }
    const vis = o && o.visibility_m != null && isFinite(o.visibility_m) ? Number(o.visibility_m) : null;
    const visHtml = vis == null ? '<span class="muted">—</span>'
      : vis >= 10000 ? '<span class="muted">≥10k</span>'
      : vis >= 1000 ? `${(vis / 1000).toFixed(vis % 1000 === 0 ? 0 : 1)}k`
      : `<b>${w(vis)}m</b>`;
    const visTip = vis != null ? `METAR 能见度 ${w(vis)} m` : "";
    return `<td class="mono sd-sky-wind" title="${sdEsc(windTip)}">${windHtml}</td><td class="mono sd-sky-num" title="${sdEsc(qnhTip)}">${qnhHtml}</td><td class="mono sd-sky-num" title="${sdEsc(visTip)}">${visHtml}</td>`;
  };
  const firstObsWetHour = allOrdered.reduce((mn, r) => (r.obs && r.obs.precip && Number(r.hour) >= 7) ? Math.min(mn, Number(r.hour)) : mn, Infinity);
  const obsStatusPills = (o, r, hasDiffKind, hazeDiffText) => {
    if(!o) return [];
    const out = [];
    const vis = o.visibility_m != null && isFinite(o.visibility_m) ? Number(o.visibility_m) : null;
    const obsc = o.optical_obscuration != null && isFinite(o.optical_obscuration) ? Number(o.optical_obscuration) : null;
    const diffSuffix = hazeDiffText ? `；${hazeDiffText}` : "";
    const wxList = wxItemsOf(r, o);
    let hasWxPrecip = false;
    let hasWxObsc = false;
    for(const it of wxList){
      if(it.isPrecip) hasWxPrecip = true;
      if(it.isObsc) hasWxObsc = true;
      const cls = (it.isPrecip || it.isObsc) ? " sd-cold" : "";
      const tip = `METAR 天气：${it.tip}${it.isObsc && vis != null ? `，能见度 ${w(vis)} m` : ""}${it.isObsc ? diffSuffix : ""}`;
      out.push({label: it.label, html: `<span class="pill${cls}" title="${sdEsc(tip)}">${sdEsc(it.label)}</span>`});
    }
    if(!hasWxObsc){
      if(vis != null && vis < 1000){
        out.push({label: "浓雾", html: `<span class="pill sd-cold" title="${sdEsc(`METAR 实况能见度 ${w(vis)} m${diffSuffix}`)}">浓雾</span>`});
      } else if(!hasDiffKind("haze")){
        if((obsc != null && obsc >= 0.25) || (vis != null && vis < 5000)){
          out.push({label: "霾雾", html: `<span class="pill sd-cold" title="实况轻雾/霾遮蔽（obsc_clear 实况源）：能见度 ${vis != null ? w(vis) + " m" : "—"}">霾雾</span>`});
        } else if(vis != null && vis < 8000){
          out.push({label: "轻霾", html: `<span class="pill sd-cold" title="实况能见度 ${w(vis)} m">轻霾</span>`});
        }
      }
    }
    if(o.precip){
      if(!hasWxPrecip){
        out.push({label: "降雨", html: `<span class="pill sd-cold" title="实况降水（bowen_wet 湿冷却实况源）">降雨</span>`});
      }
    } else if(Number(r.hour) > firstObsWetHour && (r.sun_elev_deg == null || r.sun_elev_deg > 5)){
      out.push({label: "湿冷", html: `<span class="pill sd-cold" title="前期实况降水已打湿地表，当前日照触发 Bowen 湿冷却（bowen_wet）">湿冷</span>`});
    }
    const dep = (o.temp_c != null && o.dew_c != null) ? Number(o.temp_c) - Number(o.dew_c) : null;
    if(!o.precip && dep != null && dep <= 1.5 && o.rh_pct != null && Number(o.rh_pct) >= 88){
      out.push({label: "高湿", html: `<span class="pill sd-cold" title="实况 RH ${pc0(o.rh_pct)}、露点差 ${sdTempDiff(dep, 1, day)}（高湿近饱和）">高湿</span>`});
    } else if(!o.precip && Number(r.hour) >= 10 && Number(r.hour) <= 15 && o.wind_mps != null && Number(o.wind_mps) <= 1.5 && o.rh_pct != null && Number(o.rh_pct) >= 82){
      out.push({label: "静湿", html: `<span class="pill sd-cold" title="实况白天低风 ${sdN(Number(o.wind_mps) * 3.6, 1)} km/h + 高湿 ${pc0(o.rh_pct)}">静湿</span>`});
    }
    if(!o.precip && !hasDiffKind("cloud") && o.cloud_cover_low != null){
      if(Number(o.cloud_cover_low) >= 0.75){
        out.push({label: "低云", html: `<span class="pill" title="实况 METAR 低云 ${pc0(100 * o.cloud_cover_low)}">低云</span>`});
      } else if(Number(o.cloud_cover_low) <= 0.20 && (vis == null || vis >= 8000)){
        out.push({label: "晴透", html: `<span class="pill sd-warm" title="实况低云 ≤20%，无雾霾降水">晴透</span>`});
      }
    }
    return out;
  };
  const renderTagList = items => {
    const seen = new Set();
    const out = [];
    for(const it of items){
      if(!it || !it.html) continue;
      const k = String(it.label || "").trim();
      if(k && seen.has(k)) continue;
      if(k) seen.add(k);
      out.push(it.html);
    }
    return out.join("");
  };
  const newestPastHour = hourly.reduce((mx, r) => (r.past ? Math.max(mx, Number(r.hour)) : mx), -1);
  const renderSkyRow = r => {
    const f = r.forecast || {}, o = r.obs;
    const isDayHigh = r === latestDayHigh;
    const dayHighTag = isDayHigh ? {label: "最高", html: `<span class="pill sd-warm" title="最近一条达到当日结算最高温的报文">最高</span>`} : null;
    const missingLbl = !o && r.past && day.role === "today" && Number(r.hour) === newestPastHour ? "待发报" : "无报";
    // Low layers only, base ≤ 3 km (user 2026-10-19「与 Open-Meteo 低云口径一致」);
    // a report that said nothing of the sky reads 无报; the just-started current hour reads 待发报.
    const cloudObs = o ? (o.cloud_cover_low == null ? (o.cloud_cover == null ? "无报" : pc0(100 * o.cloud_cover)) : pc0(100 * o.cloud_cover_low)) : r.past ? missingLbl : "—";
    const wet = o ? ((o.weathers || []).filter(w => /RA|DZ|SN|SH|TS|GR|PL|SG|UP/.test(w) && !/^VC/.test(w)).join(" ") || (o.precip ? "雨" : "无")) : null;
    if(r._sub){
      const subPills = [];
      if(dayHighTag) subPills.push(dayHighTag);
      subPills.push(...obsStatusPills(o, r, () => false));
      const minLabel = Number(r.minute) === 30 ? "半点" : "非整点";
      const subSwRef = r.forecast_sw_ref_wm2;
      const subSwRefLabel = r.forecast_sw_ref_hour != null ? String(r.forecast_sw_ref_hour).padStart(2, "0") + ":00" : "";
      let swCell;
      if(r.sat_sw_wm2 != null){
        const ratioHtml = sdSunRatio(r.sat_sw_wm2, subSwRef).trim();
        const subMeta = [r.sat_sw_kind === "l2_scan" ? "单次" : "", ratioHtml].filter(Boolean).join(" ");
        const scanStamp = r.sat_sw_scan_utc ? sdLocal(r.sat_sw_scan_utc, true) : r.local;
        const tip = `${scanSrcLabel}（瞬时辐射，扫描 ${scanStamp} 当地）`
          + (subSwRef != null ? `；对比 ${subSwRefLabel} 档（${String(r.hour).padStart(2, "0")}:00–${subSwRefLabel} 小时均值）预报 ${w(subSwRef)} W/m²` : "");
        swCell = swPair(w(r.sat_sw_wm2), w(subSwRef), subMeta, tip, "");
      } else if(r.sat_sw_pending){
        swCell = `<td class="mono sd-sky-num sd-sky-sw muted" title="${sdEsc(scanSrcLabel)}等待入缓存">等待到货${subSwRef != null ? `<span class="sd-sep">/</span>${w(subSwRef)}` : ""}</td>`;
      } else {
        swCell = `<td class="mono sd-sky-num sd-sky-sw muted" title="${["jaxa_ptree_himawari", "himawari_l1b_heliosat_v1", "dwd_sis_ea_v4"].includes(sat.product) ? "该非整点时刻尚无可用 10 分钟扫描" : "当前卫星源仅提供整点小时均值，无半点实测"}">—</td>`;
      }
      const satCloudCell = satCloud ? (r.sat_cloud ? sdSatCloudCell(r) : `<td class="mono sd-sky-num muted">—</td>`) : "";
      const subMet = metarForRow(r);
      const wxBody = [wxHtmlOf(r, o), trendHtmlOf(r)].filter(Boolean).join("");
      const subTauHtml = r.solar_tau == null ? "" : `<span class="sd-sep">/</span><span class="${Number(r.solar_tau) >= 0.12 ? "" : "muted"}">${Math.round(Number(r.solar_tau) * 100)}%</span>`;
      const subSunTip = r.solar_tau == null ? "" : `太阳高度角 ${r.sun_elev_deg == null ? "—" : sdN(r.sun_elev_deg, 1) + "°"} · 当日太阳加热进度 τ = ${sdN(r.solar_tau, 3)}（${Math.round(Number(r.solar_tau) * 100)}%，早盘破逆温门槛 ≥12%）`;
      return `<tr class="sd-subhr${isDayHigh ? " sd-peak-high" : ""}">
        <td class="mono sd-sky-time" title="${sdEsc((subMet && subMet.raw) || "")}"><b>${sdEsc(r.local)}</b></td>
        <td class="mono sd-sky-num${r.sun_elev_deg == null || r.sun_elev_deg <= 0 ? " muted" : ""}"${subSunTip ? ` title="${sdEsc(subSunTip)}"` : ""}>${r.sun_elev_deg == null ? "—" : sdN(r.sun_elev_deg, 0) + "°"}${subTauHtml}</td>
        ${swCell}
        ${cloudCell(cloudObs, "—", "非整点例行报仅展示实况低云与云层", "", wxBody)}
        ${satCloudCell}
        <td class="mono sd-sky-num" title="非整点例行报降水天气现象（不对齐逐小时预报）"><b>${sdEsc(wet)}</b><span class="sd-sep">/</span><span class="muted">—</span></td>
        ${pair(o && o.rh_pct != null ? pc0(o.rh_pct) : "无报", "—", "非整点例行报实况湿度", "")}
        ${pair(o && o.dew_c != null ? deg(o.dew_c) : "无报", "—", "非整点例行报实况露点", "")}
        ${pair((o && o.temp_c != null ? deg(o.temp_c) : "—") + tempDeltaOf(r), "—", "非整点例行报实况气温（计入结算；含相对上一报 Δ）", isDayHigh ? " sd-peak-temp" : "")}
        ${windQnhCells(r, o)}
        <td class="sd-sky-tags"><div class="sd-tags-box">${renderTagList(subPills) || '<span class="muted">例行</span>'}</div></td></tr>`;
    }
    // The numbers are in the cells already; the column names the direction
    // only, the full sentence on hover.
    const word = x => ({cloud: x.dir === "more" ? "多云" : "偏晴", sw: x.dir === "more" ? "日强" : "日弱",
      temp: x.dir === "more" ? "偏暖" : "偏冷", haze: "霾雾", rain: "降水"})[x.kind] || x.text;
    // Rain as the precipitation-classification cell of the hour (user 2026-10-16
    // 「逐小时实况对预报：在下方偏离表格里体现」), in place of the bare 降水 tag.
    const rainCell = o && f.precip_mm != null ? (f.precip_mm >= 0.1 ? (o.precip ? "a" : "c") : (o.precip ? "b" : "d")) : null;
    const rawDiffList = (r.diffs || []).filter(x => x.kind !== "rain");
    const hazeDiff = rawDiffList.find(x => x.kind === "haze");
    const wxItemsRow = o ? (o.weathers || []).map(x => String(x || "").trim()) : [];
    const wxStrRow = wxItemsRow.join(" ").toUpperCase();
    const visRow = o && o.visibility_m != null && isFinite(o.visibility_m) ? Number(o.visibility_m) : null;
    const hasSpecificObsc = Boolean(
      o && (
        wxItemsRow.some(x => /^(HZ|BR|霾|轻雾)$/i.test(x) || /\b(HZ|BR)\b/i.test(x))
        || /\bFG\b|FZFG/.test(wxStrRow)
        || (visRow != null && visRow < 1000)
      )
    );
    const diffList = hasSpecificObsc ? rawDiffList.filter(x => x.kind !== "haze") : rawDiffList;
    const diffKinds = new Set(diffList.map(x => x.kind));
    const diffTags = diffList.map(x => ({label: word(x), html: `<span class="pill ${warmth(x)}" title="${sdEsc(x.text)}">${sdEsc(word(x))}</span>`}));
    const statusTags = obsStatusPills(o, r, k => diffKinds.has(k), hazeDiff ? hazeDiff.text : "");
    const tags = renderTagList([dayHighTag, ...diffTags, ...statusTags]);
    // Rain as its own column (user 2026-10-17 「把雨也放进这个表」): the report's
    // precipitation and GSMaP's measured millimetres beside the forecast's,
    // the hour's hit / miss / false-alarm class (moved here from 偏离) after it.
    const gs = ((day.precip_sat || {}).hours || {})[String(r.hour).padStart(2, "0")];
    // Compact (user 2026-10-17 「重新排版优化各列的宽度」): GSMaP's millimetres
    // only when it measured rain (always on hover), the class only when it is
    // not a correct "no rain", in two characters.
    const gsWet = gs && gs.mm != null && gs.mm >= 0.05;
    const rainObs = o ? `<b>${sdEsc(wet)}</b>${gsWet ? `<span class="muted"> ${sdN(gs.mm, 1)}</span>` : ""}`
      : gsWet ? `<span class="muted">${sdN(gs.mm, 1)}</span>` : r.past ? `<span class="muted">${missingLbl}</span>` : "—";
    const rainTag = rainCell && rainCell !== "d" ? `<div class="sd-rain-sub"><span class="sd-r4 ${SD_RAIN4[rainCell][2]}" title="${sdEsc(`${SD_RAIN4[rainCell][0]}：预报 ${sdN(f.precip_mm, 1)} mm（≥0.1 mm 算有雨）· 报文${o.precip ? "报了" : "没报"}降水`)}">${SD_RAIN4[rainCell][0].replace("降雨", "")}</span></div>` : "";
    const rainTd = `<td class="mono sd-sky-num" title="${sdEsc(`报文天气现象（附近 VC 不算）${gs && gs.mm != null ? `；JAXA GSMaP 卫星雨量 ${sdN(gs.mm, 2)} mm（这一小时）` : ""}；预报雨量 ${f.precip_mm == null ? "—" : sdN(f.precip_mm, 1) + " mm"}`)}"><div>${rainObs}<span class="sd-sep">/</span><span class="muted">${f.precip_mm == null ? "—" : sdN(f.precip_mm, 1)}</span></div>${rainTag}</td>`;
    const swRef = f.sw_d1 != null ? f.sw_d1 : f.sw;
    const swTip = `${f.sw_d1 != null ? `D1 预报 ${w(f.sw_d1)} W/m²` : ""}${f.sw != null ? `${f.sw_d1 != null ? " · " : ""}最新轮预报 ${w(f.sw)} W/m²` : ""}`;
    const cloudRef = f.cloud_low != null ? f.cloud_low : f.cloud_d1;
    const cloudTip = `预报低云 ${pc0(f.cloud_low)} · 最新轮总云 ${pc0(f.cloud)}${f.cloud_d1 != null ? ` · D1 总云 ${pc0(f.cloud_d1)}` : ""}`;
    const rhRef = f.rh_pct_d1 != null ? f.rh_pct_d1 : f.rh_pct;
    const dewRef = f.dew_c_d1 != null ? f.dew_c_d1 : f.dew_c;
    const tempRef = f.temp_c_p0 != null ? f.temp_c_p0 : (f.temp_c_d1 != null ? f.temp_c_d1 : f.temp_c);
    const isP0Peak = !r._sub && p0TempPeakC != null && f.temp_c_p0 != null && Math.abs(Number(f.temp_c_p0) - p0TempPeakC) <= 1e-4;
    const tempTip = f.temp_c_p0 != null
      ? `${isP0Peak ? "【temp_c_p0 全天预报最高点】" : ""}temp_c_p0 ${deg(f.temp_c_p0)}（μ_P0 顶高 + 原生确定性滚动日型，非纯 P0 集合曲线）${f.temp_c_d1 != null ? ` · D1 ${deg(f.temp_c_d1)}` : ""}${f.temp_c != null ? ` · 最新轮 ${deg(f.temp_c)}` : ""}`
      : (f.temp_c_d1 != null && f.temp_c != null ? `D1 ${deg(f.temp_c_d1)} · 最新轮 ${deg(f.temp_c)}` : null);
    const tempFcHtml = isP0Peak
      ? `<b class="sd-p0-fc-peak">${deg(tempRef)}</b><span class="sd-p0-fc-peak-tag">预最高</span>`
      : deg(tempRef);
    const hrMet = metarForRow(r);
    const wxBody = [wxHtmlOf(r, o), trendHtmlOf(r)].filter(Boolean).join("");
    const hrTauHtml = r.solar_tau == null ? "" : `<span class="sd-sep">/</span><span class="${Number(r.solar_tau) >= 0.12 ? "" : "muted"}">${Math.round(Number(r.solar_tau) * 100)}%</span>`;
    const hrSunTip = r.solar_tau == null ? "" : `太阳高度角 ${r.sun_elev_deg == null ? "—" : sdN(r.sun_elev_deg, 1) + "°"} · 当日太阳加热进度 τ = ${sdN(r.solar_tau, 3)}（${Math.round(Number(r.solar_tau) * 100)}%，早盘破逆温门槛 ≥12%）`;
    return `<tr class="${r.past || o ? "" : "sd-future"}${isDayHigh ? " sd-peak-high" : ""}">
      <td class="mono sd-sky-time" title="${sdEsc((hrMet && hrMet.raw) || "")}"><b>${String(r.hour).padStart(2, "0")}:00</b></td>
      <td class="mono sd-sky-num${r.sun_elev_deg == null || r.sun_elev_deg <= 0 ? " muted" : ""}"${hrSunTip ? ` title="${sdEsc(hrSunTip)}"` : ""}>${r.sun_elev_deg == null ? "—" : sdN(r.sun_elev_deg, 0) + "°"}${hrTauHtml}</td>
      ${(() => {
        if(!sat.product || sat.upstream_suspended){
          const noSat = r.past || o ? `<span class="muted" title="${sdEsc(sat.upstream_suspended ? `${sat.label || "JAXA P-Tree"} 官方服务器暂停服务，无卫星实测日照` : "无卫星覆盖，不以报文低云推算日照")}">${sat.upstream_suspended ? "暂停服务" : "无卫星"}</span>` : "—";
          return swPair(noSat, w(swRef), "", swTip, tone(r, "sw"));
        }
        if(r.sat_sw_wm2 != null){
          const sixTag = r.sat_sw_wm2 > 0 && ["jaxa_ptree_himawari", "himawari_l1b_heliosat_v1"].includes(sat.product) ? "6次均" : "";
          const ratioHtml = sdSunRatio(r.sat_sw_wm2, swRef).trim();
          const subMeta = [sixTag, ratioHtml].filter(Boolean).join(" ");
          const meanTip = sixTag
            ? `${sat.product === "himawari_l1b_heliosat_v1" ? "NOAA AWS Himawari-9 L1b 小时产品：这一小时 6 次 10 分钟扫描的 Heliosat-2 平均" : "JAXA L3 小时产品：这一小时 6 次 10 分钟扫描的平均"}${swTip ? "；" + swTip : ""}`
            : swTip;
          return swPair(w(r.sat_sw_wm2), w(swRef), subMeta, meanTip, tone(r, "sw"));
        }
        if(scanHour === Number(r.hour)){
          const ratioHtml = sdSunRatio(L.sw_wm2, swRef).trim();
          const subMeta = [`${sdEsc(String(scanAt).slice(6))} ${scanNth}/6次`, ratioHtml].filter(Boolean).join(" ");
          return swPair(`${w(L.sw_wm2)}<i class="sd-live-dot" aria-label="单次扫描"></i>`, w(swRef), subMeta, scanTip, tone(r, "sw"));
        }
        return swPair(r.past || o ? sdSatelliteGapCell(sat, r.hour) : "—", w(swRef), "", swTip, tone(r, "sw"));
      })()}
      ${cloudCell(cloudObs, pc0(cloudRef), cloudTip, tone(r, "cloud"), wxBody)}
      ${satCloud ? sdSatCloudCell(r) : ""}
      ${rainTd}
      ${pair(o && o.rh_pct != null ? pc0(o.rh_pct) : r.past || o ? missingLbl : "—", pc0(rhRef), f.rh_pct_d1 != null && f.rh_pct != null ? `D1 ${pc0(f.rh_pct_d1)} · 最新轮 ${pc0(f.rh_pct)}` : null, "")}
      ${pair(o && o.dew_c != null ? deg(o.dew_c) : r.past || o ? missingLbl : "—", deg(dewRef), f.dew_c_d1 != null && f.dew_c != null ? `D1 ${deg(f.dew_c_d1)} · 最新轮 ${deg(f.dew_c)}` : null, "")}
      ${pair((o && o.temp_c != null ? deg(o.temp_c) : "—") + tempDeltaOf(r), tempFcHtml, tempTip, tone(r, "temp") + (isDayHigh ? " sd-peak-temp" : "") + (isP0Peak ? " sd-p0-fc-peak-cell" : ""))}
      ${windQnhCells(r, o)}
      <td class="sd-sky-tags"><div class="sd-tags-box">${tags || '<span class="muted">—</span>'}</div></td></tr>`;
  };
  const rows = ordered.map(renderSkyRow);
  const earlyRows = earlyOrdered.map(renderSkyRow);
  const observed = hourly.filter(r => r.obs && (daylit(r) || r.sun_elev_deg == null));
  const off = observed.filter(r => (r.diffs || []).some(x => x.kind === "cloud" || x.kind === "sw")).length;
  const latest = observed.reduce((a, r) => Math.max(a, Number(r.hour)), -1);
  const bySat = Boolean(sat.product && !sat.upstream_suspended);
  const swObs = bySat ? H.sat_sw_mj_so_far : null;
  const swFcNow = bySat ? H.sat_forecast_sw_mj_so_far : H.forecast_sw_mj_so_far;
  const swFcD1 = bySat ? H.sat_forecast_sw_d1_mj_so_far : H.forecast_sw_d1_mj_so_far;
  // Align observed-vs-forecast cards to D1 (the same day-ahead ruler as MOS)
  // so a late best_match model flip (e.g. ZUUU 2026-11-25) does not create
  // a false +61% sunshine spike; fall back to latest when D1 is absent.
  const swUseD1 = swFcD1 != null && swFcD1 > 0;
  const swFc = swUseD1 ? swFcD1 : swFcNow;
  const swTo = bySat ? sat.last_hour : latest;
  const swPct = swObs != null && swFc ? 100 * (swObs - swFc) / swFc : null;
  const swPctNow = swObs != null && swFcNow ? 100 * (swObs - swFcNow) / swFcNow : null;
  const sdPct0 = v => v == null || !isFinite(v) ? "—" : Math.abs(v) < 0.5 ? "0%" : sdSg(v, 0) + "%";
  const sdWarm0 = v => v == null || !isFinite(v) || Math.abs(v) < 0.5 ? "" : sdWarmCls(v);
  // Intraday sunshine & low-cloud band breakdown against D1 so cancelling
  // morning (+22%) and midday (-14%) swings stay visible instead of collapsing
  // into a flat 0% daily sum.
  const swObsOf = r => bySat ? r.sat_sw_wm2 : null;
  const swRefOf = r => { const f = r.forecast || {}; return f.sw_d1 != null ? f.sw_d1 : f.sw; };
  // Strictly positive solar elevation (sun_elev_deg > 0) for cloud & daytime band
  // statistics (user 2026-11-25 「云应该只统计太阳高度角为正的时段，且应该分段统计」).
  const posSunRows = (H.rows || []).filter(r => r.sun_elev_deg == null || Number(r.sun_elev_deg) > 0);
  const bandStat = (hLo, hHi) => {
    const hs = posSunRows.filter(r => {
      const h = Number(r.hour);
      const so = swObsOf(r), sf = swRefOf(r);
      return h >= hLo && h <= hHi && (r.past || r.obs) && so != null && sf != null && (so > 0 || sf > 0);
    });
    if(!hs.length) return null;
    const sumObs = hs.reduce((a, r) => a + swObsOf(r), 0);
    const sumFc = hs.reduce((a, r) => a + swRefOf(r), 0);
    if(sumFc < 20) return null;
    const pct = 100 * (sumObs - sumFc) / sumFc;
    const clds = hs.filter(r => r.obs && r.obs.cloud_cover_low != null && ((r.forecast || {}).cloud_low != null || (r.forecast || {}).cloud_d1 != null));
    const cldObs = clds.length ? clds.reduce((a, r) => a + 100 * r.obs.cloud_cover_low, 0) / clds.length : null;
    const cldRef = clds.length ? clds.reduce((a, r) => a + (r.forecast.cloud_low ?? r.forecast.cloud_d1), 0) / clds.length : null;
    const cldUseLow = clds.length ? clds.every(r => r.forecast.cloud_low != null) : true;
    const hrs = hs.map(r => Number(r.hour));
    return {h0: Math.min(...hrs), h1: Math.max(...hrs), n: hs.length, sumObs, sumFc, pct, cldObs, cldRef, cldUseLow};
  };
  const sunBands = [
    ["上午", bandStat(0, 11)],
    ["正午", bandStat(12, 14)],
    ["午后", bandStat(15, 23)],
  ].filter(([, s]) => s).map(([label, s]) => [`${label} ${String(s.h0).padStart(2, "0")}–${String(s.h1).padStart(2, "0")} 点`, s]);
  const middayBand = bandStat(12, 14);
  const recent3Band = (() => {
    const hs = posSunRows.filter(r => {
      const so = swObsOf(r), sf = swRefOf(r);
      return (r.past || r.obs) && so != null && sf != null && sf >= 20;
    }).sort((a, b) => Number(a.hour) - Number(b.hour)).slice(-3);
    if(!hs.length) return null;
    const sumObs = hs.reduce((a, r) => a + swObsOf(r), 0), sumFc = hs.reduce((a, r) => a + swRefOf(r), 0);
    if(sumFc < 20) return null;
    const hrs = hs.map(r => Number(r.hour));
    return {h0: hrs[0], h1: hrs[hrs.length - 1], pct: 100 * (sumObs - sumFc) / sumFc, sumObs, sumFc};
  })();
  const bandsBar = sunBands.length ? `<div class="sd-sky-bands">${sunBands.map(([name, s]) => {
    const cls = s.pct >= 6 ? " sd-warm" : s.pct <= -6 ? " sd-cold" : "";
    const tag = s.pct >= 6 ? "偏强" : s.pct <= -6 ? "偏弱" : "持平";
    const cldDiff = s.cldObs != null && s.cldRef != null ? s.cldObs - s.cldRef : null;
    const cldTxt = cldDiff != null ? ` · 低云 ${sdN(s.cldObs, 0)}% 对${s.cldUseLow ? "预报低云" : " D1 总云"} ${sdN(s.cldRef, 0)}%（${Math.abs(cldDiff) < 0.5 ? "0%" : sdSg(cldDiff, 0) + "%"}）` : "";
    const tip = `${name}（太阳高度角 > 0°，共 ${s.n} 小时）：实况合计 ${sdN(s.sumObs, 0)} 对 D1 ${sdN(s.sumFc, 0)} W/m²（${sdPct0(s.pct)}）${cldTxt}`;
    return `<span class="sd-sky-band${cls}" title="${sdEsc(tip)}"><span>${name}</span><b class="${sdWarm0(s.pct)}">日照 ${sdPct0(s.pct)} ${tag}</b><span class="muted">${cldTxt}</span></span>`;
  }).join("")}</div>` : "";
  const fcMax = (H.rows || []).reduce((m, r) => { const t = (r.forecast || {}).temp_c; return t != null && (m == null || t > m) ? t : m; }, null);
  const hh = v => String(v).padStart(2, "0");
  // Hour h is the mean of the hour ending at h:00 and a satellite hour lands
  // ~75 minutes after it begins, so 13:37 sums 00–13 点 (user 2026-10-15).
  const span = swTo == null ? "" : `00–${hh(swTo)} 点`;
  const fcPct = sdPct(H.forecast_sw_mj, H.forecast_sw_d1_mj);
  const fcAt = H.forecast_sw_changed_at_utc || H.fetched_at_utc;
  // Cloud, observed against forecast over the hours seen so far (user 2026-10-15
  // 「卡片增加云的实况对比预报」): the satellite's cover against the forecast's
  // total cloud where Himawari sees the station (it sees mid/high cloud too),
  // else the report's low cloud against the forecast's low cloud.  Mean over
  // the hours that have both, in tenths (成), the unit the table's threshold
  // uses; more cloud is cold (blue).
  // Low cloud at every station (user 2026-10-17 「云 · 实况对比预报：改为低云」;
  // 2026-11-25 「云应该只统计太阳高度角为正的时段，且应该分段统计」): average ONLY
  // strictly positive solar elevation hours (sun_elev_deg > 0) and break down
  // into 上午 / 正午 / 午后 so intraday cloud surges (e.g. midday +42%) are not
  // masked by morning/evening averaging or nocturnal high cloud.
  const cloudPairs = posSunRows.map(r => {
    const f = r.forecast || {};
    const fcCld = f.cloud_low != null ? f.cloud_low : f.cloud_d1;
    return r.obs && r.obs.cloud_cover_low != null && fcCld != null ? [100 * r.obs.cloud_cover_low, fcCld, r.hour, f.cloud_low, f.cloud_low == null && f.cloud_d1 != null] : null;
  }).filter(Boolean);
  const avg = k => cloudPairs.reduce((a, x) => a + x[k], 0) / cloudPairs.length;
  let cloudTone = "neutral";
  const cloudCard = !cloudPairs.length ? "" : (() => {
    const ob = avg(0), fc = avg(1), d = (ob - fc) / 10;
    const useD1 = cloudPairs.every(x => x[4]);
    const nowLowPairs = cloudPairs.filter(x => x[3] != null);
    const nowLow = nowLowPairs.length ? nowLowPairs.reduce((a, x) => a + x[3], 0) / nowLowPairs.length : null;
    const hrs = cloudPairs.map(x => Number(x[2]));
    const sunHrs = posSunRows.filter(r => hrs.includes(Number(r.hour)) && r.sat_sw_wm2 != null && ((r.forecast || {}).sw_d1 ?? (r.forecast || {}).sw) >= 20);
    const sunRatio = bySat && sunHrs.length ? 100 * sunHrs.reduce((a, r) => a + r.sat_sw_wm2, 0) / sunHrs.reduce((a, r) => a + (r.forecast.sw_d1 ?? r.forecast.sw), 0) : null;
    const overstated = sunRatio != null && sunRatio >= 90 && d > 0.05;
    // Open-Meteo D1 only archives total cloud (low+mid+high), never low cloud.
    // When obs_low < D1 total, check whether D1 was likely mid/high cloud or
    // whether satellite sunshine failed to beat D1 before tinting warm/red.
    const d1LikelyHigh = useD1 && nowLow != null && fc - nowLow >= 25 && ob <= nowLow + 15;
    const understatedHigh = useD1 && d < -0.05 && (d1LikelyHigh || (sunRatio != null && sunRatio < 95));
    const mutedTone = overstated || understatedHigh;
    cloudTone = mutedTone || Math.abs(ob - fc) < 10 ? "neutral" : ob > fc ? "cold" : "warm";
    const span = `日间 ${hh(Math.min(...hrs))}–${hh(Math.max(...hrs))} 点${useD1 ? " · 对 D1" : ""}`;
    const rows = [["实况", `${sdN(ob, 0)}%`], ["预报", `${sdN(fc, 0)}%`]];
    if(useD1 && !H.hourly_snapshot_overwritten && nowLow != null && Math.abs(nowLow - fc) >= 15) rows.push(["最新", `${sdN(nowLow, 0)}%`]);
    if(understatedHigh && d1LikelyHigh) rows.push(["口径提示", "D1 含中高云"]);
    if(sunRatio != null) rows.push([
      overstated ? `<span class="sd-warm">日照 ${sdN(sunRatio, 0)}%</span>` : "日照",
      overstated ? "报文云可能偏多" : understatedHigh ? `${sdN(sunRatio, 0)}% · 未见偏晴` : `${sdN(sunRatio, 0)}%`
    ]);
    return sdSunCard("cloud", "低云", span,
      `${Math.abs(10 * d) < 0.5 ? "0%" : sdSg(10 * d, 0) + "%"}`, mutedTone ? "muted" : Math.abs(d) < 0.05 ? "" : d > 0 ? "sd-cold" : "sd-warm",
      rows,
      `仅计太阳高度角 > 0° 的日间时段（共 ${cloudPairs.length} 小时，按上午 / 正午 / 午后分段统计；夜间与太阳高度角 ≤ 0° 时段不计入）：报文低云（云底 ≤ 3 km，约 10000 ft 的云层，取最多的一层）对${useD1 ? "提前 1 天（D1，与 MOS 同基准）预报总云（Open-Meteo Previous Runs 不保留 D1 低云，故 D1 为总云；实况低云 > D1 总云必为偏多云，但实况低云 < D1 总云可能是报文看不到的中高云）" : "预报低云"}，两者相差的百分点；正数＝比预报多云（偏冷），负数＝比预报晴（偏暖）${useD1 && nowLow != null ? `；最新轮预报低云均值 ${sdN(nowLow, 0)}%` : ""}`
        + (sunRatio == null ? "" : `；同几个小时卫星日照为 D1 预报的 ${sdN(sunRatio, 0)}%${overstated ? "，接近晴空：报文的云（常伴轻雾、薄云或碎云）多半没怎么挡住太阳，大字已淡化" : understatedHigh ? "，未高于预报：差值可能来自 D1 中高云，已淡化不判偏暖" : ""}`));
  })();
  // Dew point, wind and rain beside the sun and cloud (user 2026-10-15「右边还有
  // 很多位置，增加露点、风、雨等信息卡片」): dew point and wind at the newest
  // hour with both a report and a forecast (rain is in the table's 偏离 column,
  // one classification cell per hour).  Dew point and wind
  // carry no warm/cold colour -- their pull on the maximum is not one-way.
  const newest = key => (H.rows || []).filter(r => r.obs && r.obs[key] != null && fcVal(r.forecast, key) != null)
    .reduce((a, r) => !a || Number(r.hour) > Number(a.hour) ? r : a, null);
  const diffCard = (icon, label, key, unit, digits, why, extra) => {
    const r = newest(key);
    if(!r) return "";
    const isTempKey = key === "temp_c" || key === "dew_c";
    const convAbs = v => isTempKey && typeof sdTempNum === "function" ? sdTempNum(v, day) : v;
    const convDiff = v => isTempKey && typeof sdDeltaNum === "function" ? sdDeltaNum(v, day) : v;
    const u = isTempKey && typeof sdTempU === "function" ? sdTempU(day) : unit;
    const ob = convAbs(r.obs[key]), d1Val = r.forecast[key + "_d1"] != null ? convAbs(r.forecast[key + "_d1"]) : null, nowVal = r.forecast[key] != null ? convAbs(r.forecast[key]) : null;
    const useD1 = d1Val != null;
    const fc = useD1 ? d1Val : nowVal, d = ob - fc;
    const shiftTol = key === "rh_pct" ? 5 : convDiff(0.5);
    const rows = [["实况", sdN(ob, digits)], ["预报", sdN(fc, digits)]];
    if(useD1 && !H.hourly_snapshot_overwritten && nowVal != null && Math.abs(nowVal - d1Val) >= shiftTol) rows.push(["最新", sdN(nowVal, digits)]);
    // A difference that rounds to zero reads 0, not −0.
    return sdSunCard(icon, label, `${hh(r.hour)} 点${useD1 ? " · 对 D1" : ""} · ${u}`, `${Math.abs(d) < 0.5 * Math.pow(10, -digits) ? "0" : sdSg(d, digits)} ${u}`, "",
      rows.concat(extra || []), `${why}：${hh(r.hour)}:00 报文对同一小时的${useD1 ? "提前 1 天（D1，与 MOS 同基准）" : "最新"}预报（Open-Meteo 逐小时）${useD1 && nowVal != null ? `；最新一轮 ${sdN(nowVal, digits)} ${u}` : ""}`);
  };
  // Observed against forecast only (user 2026-10-21 「其他卡片不再拟合温度，比如
  // 低云、露点等，其他卡片只对比实况vs预报的数值」): the per-variable ΔT lines
  // are retired; how each pulls the maximum is the composite card's breakdown.
  // How the latest best_match run moved the day's maximum against the run a
  // day earlier (user 2026-10-23 「在这个卡片里体现best_match的温度变化（突出）」):
  // the composite card starts from the day-ahead maximum, the table shows the
  // latest run, so the two read 1 °C apart on a revised day.
  const fcPeak = k => {
    const v = (H.rows || []).map(r => (r.forecast || {})[k]);
    return v.length && v.every(x => x != null) ? Math.max(...v) : null;
  };
  const peakNow = H.forecast_tmax_c != null ? H.forecast_tmax_c : fcPeak("temp_c"), peakD1 = fcPeak("temp_c_d1");
  const peakRev = peakNow == null || peakD1 == null ? null : Math.round(10 * (peakNow - peakD1)) / 10;
  // Drawn like its neighbours (user 2026-10-23 「突出最新的20.7」「弱化当前实况vs预报」
  // 「和其他卡片保持一样的风格设计」): the latest maximum is the big number, the
  // day-ahead value, the change and the newest hour's report-vs-forecast are rows.
  const tempNow = newest("temp_c");
  const tempNowUseP0 = Boolean(isP0Temp && tempNow && tempNow.forecast.temp_c_p0 != null);
  const tempNowUseD1 = !tempNowUseP0 && !!(tempNow && tempNow.forecast.temp_c_d1 != null);
  const tempNowFc = tempNow ? fcVal(tempNow.forecast, "temp_c") : null;
  const tempU = sdTempU(day);
  const tempCard = isP0Temp && p0Mu != null
    ? sdSunCard("temp", "气温 · temp_c_p0", `P0 分布均值顶高 + 原生日型 · ${tempU}`, `${sdTempV(p0Mu, 2, day)} ${tempU}`, "",
        (tempNow ? [[`${hh(tempNow.hour)} 点实况 / temp_c_p0`, `${sdTempV(tempNow.obs.temp_c, 1, day)} / ${sdTempV(tempNowFc, 1, day)}`]] : [])
          .concat(peakNow == null ? [] : [["best_match 最新", sdTempV(peakNow, 1, day)]])
          .concat(peakD1 == null ? [] : [["best_match D1", sdTempV(peakD1, 1, day)]]),
        `temp_c_p0 ＝ P0 概率分布均值 (${sdTemp(p0Mu, 2, day)}，与上方 P0 概率卡分布均值同源) 顶高 + ${p0SysList.length ? `${p0SysList.length} 家` : ""}原生确定性滚动日型（${p0Sys || "原生确定性"}）合成的 24h 曲线，随新轮 P0 与完整日型报滚动更新，与生产 P_seb 日内基准同源（非纯 P0 集合曲线）；best_match 仅作只读参考`
          + (tempNow ? `。${hh(tempNow.hour)}:00 报文气温对同一小时的 ${tempNowUseP0 ? "temp_c_p0" : "预报"}` : ""))
    : peakNow == null ? diffCard("temp", "气温 · 实况对比预报", "temp_c", tempU, 1, "报文气温")
    : sdSunCard("temp", "气温", `best_match${H.forecast_frozen ? " · 冻结" : ""} · ${tempU}`, `${sdTempV(peakNow, 1, day)} ${tempU}`, "",
      (peakRev == null ? [] : [["预报", sdTempV(peakD1, 1, day)], ["变化", `<span class="${peakRev === 0 ? "" : sdWarmCls(peakRev) + "-t"}">${peakRev === 0 ? "0" : sdTempDiffV(peakRev, 1, day)}</span>`]])
        .concat(tempNow ? [["实况", `${sdTempV(tempNow.obs.temp_c, 1, day)} / ${sdTempV(tempNowFc, 1, day)}`]] : []),
      `Open-Meteo best_match 逐小时预报的当天最高（整点最大值）：${H.forecast_frozen ? "午间前事前终版" : "最新一轮"} ${sdTemp(peakNow, 1, day)}${H.forecast_tmax_changed_at_utc ? `（定格于 ${sdLocal(H.forecast_tmax_changed_at_utc, true)}）` : ""}${peakD1 == null ? "" : `，提前 1 天那一轮 ${sdTemp(peakD1, 1, day)}`}；当地 12:00 起按午间前最后一版冻结，防止午后事后回填；表格「预报」列与观测更新型 MOS 均对提前 1 天（D1）`
        + (tempNow ? `。${hh(tempNow.hour)}:00 报文气温对同一小时的${tempNowUseD1 ? " D1 " : "最新"}预报` : ""));
  // Dew point read against the air temperature (user 2026-10-21 「露点要和温度对比才
  // 有比较的意义吧」): the spread T − Td at the newest hour with both in the report
  // and the forecast; wider than forecast = drier air than expected.
  const spreadRow = (H.rows || []).filter(r => r.obs && r.obs.temp_c != null && r.obs.dew_c != null
      && (((r.forecast || {}).temp_c_d1 != null && r.forecast.dew_c_d1 != null)
          || ((r.forecast || {}).temp_c != null && r.forecast.dew_c != null)))
    .reduce((a, r) => !a || Number(r.hour) > Number(a.hour) ? r : a, null);
  const spreadUseD1 = !!(spreadRow && spreadRow.forecast.temp_c_d1 != null && spreadRow.forecast.dew_c_d1 != null);
  const spreadFcT = spreadRow ? (spreadUseD1 ? spreadRow.forecast.temp_c_d1 : spreadRow.forecast.temp_c) : null;
  const spreadFcD = spreadRow ? (spreadUseD1 ? spreadRow.forecast.dew_c_d1 : spreadRow.forecast.dew_c) : null;
  const spreadD = spreadRow ? (spreadRow.obs.temp_c - spreadRow.obs.dew_c) - (spreadFcT - spreadFcD) : null;
  const spreadNow = spreadUseD1 && spreadRow.forecast.temp_c != null && spreadRow.forecast.dew_c != null
    ? spreadRow.forecast.temp_c - spreadRow.forecast.dew_c : null;
  let dewCard = !spreadRow ? "" : sdSunCard("dew", "露点差", `${hh(spreadRow.hour)} 点${spreadUseD1 ? " · 对 D1" : ""} · ${tempU}`,
    `${Math.abs(sdDeltaNum(spreadD, day)) < 0.05 ? "0" : sdTempDiffV(spreadD, 1, day)} ${tempU}`, "",
    [["实况", `${sdN(sdDeltaNum(spreadRow.obs.temp_c - spreadRow.obs.dew_c, day), 1)}`],
     ["预报", `${sdN(sdDeltaNum(spreadFcT - spreadFcD, day), 1)}`]]
      .concat(!H.hourly_snapshot_overwritten && spreadNow != null && Math.abs(spreadNow - (spreadFcT - spreadFcD)) >= 0.5 ? [["最新", `${sdN(sdDeltaNum(spreadNow, day), 1)}`]] : []),
    `气温减露点：${hh(spreadRow.hour)}:00 报文对同一小时的${spreadUseD1 ? "提前 1 天（Open-Meteo D1 同源气温−露点）" : "最新"}预报（Open-Meteo 逐小时）${spreadNow != null ? `；最新一轮 ${sdTempDiff(spreadNow, 1, day)}` : ""}。差越大空气越干，比预报大＝比预报干，利于升温；比预报小＝比预报湿，接近饱和，易云雾`);
  const rhCard = diffCard("dew", "湿度", "rh_pct", "%", 0, "报文湿度（由气温与露点算）");
  let windCard = diffCard("wind", "风速", "wind_mps", "m/s", 1, "报文风速（10 分钟平均）");
  // Rain so far: hours whose report carries precipitation against hours the
  // forecast put at 0.1 mm or more, over the hours already reported.
  const rainSeen = (H.rows || []).filter(r => r.obs && (r.forecast || {}).precip_mm != null);
  const rainCard = !rainSeen.length ? "" : (() => {
    const ob = rainSeen.filter(r => r.obs.precip).length, fc = rainSeen.filter(r => r.forecast.precip_mm >= 0.1).length;
    return sdSunCard("rain", "降水", `${hh(Math.min(...rainSeen.map(r => Number(r.hour))))}–${hh(Math.max(...rainSeen.map(r => Number(r.hour))))} 点 · 小时`,
      `${ob - fc === 0 ? "0" : sdSg(ob - fc, 0)} 小时`, "", [["实况", String(ob)], ["预报", String(fc)]],
      "报文报了降水的小时数，对同几个小时预报雨量 ≥ 0.1 mm 的小时数（Open-Meteo 逐小时）");
  })();
  // With no reports to set against (a day not begun), the forecast alone
  // (user 2026-10-18「为什么没有云等预报的卡片？」): daytime 09–17 点 from the
  // latest hourly forecast, the day-ahead run beside it where it differs.
  const fcRows = (H.rows || []).filter(r => r.forecast), day917 = fcRows.filter(r => Number(r.hour) >= 9 && Number(r.hour) <= 17);
  const mean = (rows, k) => { const v = rows.map(r => r.forecast[k]).filter(x => x != null); return v.length ? v.reduce((a, x) => a + x, 0) / v.length : null; };
  const fcOnly = [];
  if(!cloudPairs.length && day917.length){
    const lowC = mean(day917, "cloud_low"), allC = mean(day917, "cloud"), allD1 = mean(day917, "cloud_d1");
    if(lowC != null) fcOnly.push(sdSunCard("cloud", "低云 · 预报", "09–17 点平均", `${sdN(lowC, 0)}%`, "",
      [["总云", allC == null ? "—" : `${sdN(allC, 0)}%`]].concat(allD1 == null || allC == null || Math.abs(allD1 - allC) < 1 ? [] : [["提前 1 天总云", `${sdN(allD1, 0)}%`]]),
      "最新逐小时预报（Open-Meteo）09–17 点的低云与总云平均；还没有报文可对照"));
  }
  const peak = fcRows.reduce((a, r) => r.forecast.temp_c != null && (!a || r.forecast.temp_c > a.forecast.temp_c) ? r : a, null);
  if(!(H.composite_tmax_shift && H.composite_tmax_shift.state === "ok") && peak){
    const d1 = fcRows.reduce((m, r) => r.forecast.temp_c_d1 != null && (m == null || r.forecast.temp_c_d1 > m) ? r.forecast.temp_c_d1 : m, null);
    fcOnly.push(sdSunCard("temp", "预报最高温", `逐小时 · ${hh(peak.hour)} 点`, sdTemp(peak.forecast.temp_c, 1, day), "",
      d1 == null ? [] : [["提前 1 天", sdTemp(d1, 1, day)], ["变化", sdTempSg(peak.forecast.temp_c - d1, 1, day)]],
      "最新逐小时预报里当天气温最高的整点；提前 1 天＝每小时取约 24 小时前那一轮"));
  }
  if(!dewCard && peak && peak.forecast.dew_c != null)
    dewCard = sdSunCard("dew", "露点 · 预报", `${hh(peak.hour)} 点（最高温时）`, sdTemp(peak.forecast.dew_c, 1, day), "",
      [["气温−露点", sdTempDiff(peak.forecast.temp_c - peak.forecast.dew_c, 1, day)]], "最新逐小时预报在当天最高温那个整点的露点");
  // Soil temperature (user 2026-10-24「增加土壤温度」): the forecast surface and
  // 6 cm at the day's warmest hour.  Where GOES sees the station (the Americas,
  // user 2026-10-24「先接地表皮温」) the newest clear hour's satellite skin
  // temperature is set against the forecast surface at that hour.
  const skin = H.skin || {};
  const skinRow = (H.rows || []).filter(r => r.sat_skin_c != null && r.forecast && r.forecast.soil0_c != null).pop();
  const skinRaw = skinRow ? skinRow.sat_skin_c - skinRow.forecast.soil0_c : null;
  // Judged against this station's usual offset at the same hour (user 2026-10-24
  // 「卡片按本站近 7 天同一整点的常态差扣掉后再判冷暖」): pavement and the
  // model's soil differ by several degrees every day, so the raw gap is no signal.
  const skinN = skin.normal || {};
  const skinD = skinRaw != null && skinN.offset_c != null && skinN.hour === skinRow.hour ? skinRaw - skinN.offset_c : null;
  const soilCard = skinRow
    ? sdSunCard("soil", "地表皮温 · 实况对比预报", `${hh(skinRow.hour)} 点 · 扣常态差 · ${tempU}`,
        skinD == null ? "—" : `${Math.abs(sdDeltaNum(skinD, day)) < 0.05 ? "0" : sdTempDiffV(skinD, 1, day)} ${tempU}`, "",
        [["卫星皮温", sdTemp(skinRow.sat_skin_c, 1, day)], ["预报地表", sdTemp(skinRow.forecast.soil0_c, 1, day)],
         ["今天差 · 常态差", `${sdTempDiffV(skinRaw, 1, day)} · ${skinN.offset_c == null ? (skinN.unread ? "读取中" : "样本不足") : sdTempDiffV(skinN.offset_c, 1, day)}`]],
        `${sdEsc(skin.label || "NOAA GOES LST")}：卫星测的地表皮温（2 km 像元、站点周围约 6 km 平均、只取高/中质量），每小时一张、扫描后约 15 分钟公开；有云的小时测不到，所以取最近一个晴的整点。今天差＝卫星皮温 − 同一整点的最新逐小时预报地表（0 cm）土温（Open-Meteo）；常态差＝本站前 ${skinN.days || 7} 天同一整点的今天差平均（晴的 ${skinN.pairs ?? 0} 天，至少 3 天才算）。大数字＝今天差 − 常态差：为正＝地面比平常晒得更热，利于升温；为负＝比平常凉；取于 ${sdLocal(skin.fetched_at_utc, true)}`)
    : !(peak && peak.forecast.soil0_c != null) ? "" : (() => {
    const s6 = peak.forecast.soil6_c;
    const dawn = fcRows.find(r => Number(r.hour) === 6);
    return sdSunCard("soil", "土壤温度", `${hh(peak.hour)} 点 · 地表`, sdTemp(peak.forecast.soil0_c, 1, day), "",
      [["6 cm", s6 == null ? "—" : sdTemp(s6, 1, day)]]
        .concat(dawn && dawn.forecast.soil6_c != null ? [["6 cm · 06 点", sdTemp(dawn.forecast.soil6_c, 1, day)]] : [])
        .concat(skin.covered ? [["卫星皮温", skin.reason === "day_not_started" ? "未到" : "有云或未到"]] : []),
      "最新逐小时预报（Open-Meteo）在当天最高温那个整点的地表（0 cm）与 6 cm 土壤温度；06 点＝清晨未升温时。机场报文不测土温，Open-Meteo 也不存前一天那轮的土温，所以只有最新预报" +
      (skin.covered ? "；卫星皮温（NOAA GOES LST）只在晴的整点测得到" : "；这个站没有免账号的卫星地表皮温（GOES 只看得到美洲）"));
  })();
  // Aerosol (user 2026-10-25「增加气溶胶的数据」): the satellite's measured optical
  // depth at the newest clear daylight hour against the CAMS forecast at that hour;
  // before one (or where no open satellite sees the station) the forecast alone.
  const AE = H.aerosol || {};
  const aeRow = (H.rows || []).filter(r => r.sat_aod != null && r.aod_fc != null).pop();
  const aeD = aeRow ? aeRow.sat_aod - aeRow.aod_fc : null;
  const aeTip = "气溶胶光学厚度（AOD，约 550 nm）：整层空气里霾、沙尘、烟的多少；约 0.1 很干净，0.3 左右有霾，0.5 以上重霾或沙尘。越大地面日照越弱，利于降温。";
  const aeDay = day917.filter(r => r.aod_fc != null);
  const aerosolCard = aeRow
    ? sdSunCard("aerosol", "气溶胶 · 实况对比预报", `${hh(aeRow.hour)} 点 · 光学厚度`,
        Math.abs(aeD) < 0.005 ? "0" : `${aeD > 0 ? "+" : "−"}${sdN(Math.abs(aeD), 2)}`, "",
        [["卫星实测", sdN(aeRow.sat_aod, 2)], ["预报（CAMS）", sdN(aeRow.aod_fc, 2)]]
          .concat(aeRow.dust_fc >= 1 ? [["沙尘预报", `${sdN(aeRow.dust_fc, 0)} µg/m³`]] : []),
        `${aeTip}\n卫星：${sdEsc(AE.label || "")}，只在白天、晴的整点测得到，取最近一个；预报：CAMS 全球（Open-Meteo 空气质量接口，每 3 小时取一次）。实测比预报大＝比预报浑，日照会比预报弱；取于 ${sdLocal(AE.fetched_at_utc, true)}`)
    : !aeDay.length ? "" : (() => {
      const m = aeDay.reduce((a, r) => a + r.aod_fc, 0) / aeDay.length;
      const top = aeDay.reduce((a, r) => r.aod_fc > a.aod_fc ? r : a, aeDay[0]);
      const dust = aeDay.filter(r => r.dust_fc != null);
      const dm = dust.length ? dust.reduce((a, r) => a + r.dust_fc, 0) / dust.length : null;
      return sdSunCard("aerosol", "气溶胶 · 预报", "09–17 点平均 · 光学厚度", sdN(m, 2), "",
        [["最大", `${sdN(top.aod_fc, 2)}（${hh(top.hour)} 点）`]].concat(dm != null && dm >= 1 ? [["沙尘", `${sdN(dm, 0)} µg/m³`]] : [])
          .concat([["卫星实测", AE.covered === false ? "无开放卫星" : AE.reason === "day_not_started" ? "未到" : "有云或未到"]]),
        `${aeTip}\n预报：CAMS 全球（Open-Meteo 空气质量接口，每 3 小时取一次）。卫星实测：亚洲与大洋洲用 JAXA 葵花逐小时产品，美洲用 GOES；欧洲、非洲、中东没有免账号的静止卫星气溶胶，只有预报。`);
    })();
  if(!windCard && day917.length){
    const w = mean(day917, "wind_mps"), wmax = Math.max(...day917.map(r => r.forecast.wind_mps).filter(x => x != null));
    if(w != null) windCard = sdSunCard("wind", "风 · 预报", "09–17 点平均 · m/s", `${sdN(w, 1)} m/s`, "",
      [["最大", `${sdN(wmax, 1)} m/s`]], "最新逐小时预报 09–17 点的 10 米风速");
  }
  if(!(H.rows || []).some(r => r.obs) && fcRows.length){
    const wet = fcRows.filter(r => (r.forecast.precip_mm || 0) >= 0.1);
    fcOnly.push(sdSunCard("rain", "雨 · 预报", "全天", `${sdN(fcRows.reduce((a, r) => a + (r.forecast.precip_mm || 0), 0), 1)} mm`, "",
      [["湿小时", String(wet.length)], ["首个湿小时", wet.length ? `${hh(wet[0].hour)}:00` : "—"]], "最新逐小时预报的当天雨量；湿小时＝预报雨量 ≥ 0.1 mm 的整点"));
  }
  // Composite ΔT (user 2026-10-21 「用分站的合成 ΔT 卡……分项显示气温差、湿度、
  // 日照等贡献，只上看板」, then 「别替换，增加」): one station's line over every
  // report so far, its parts summing to the total with the station's bias;
  // the five cards beside it stay as they are.
  const CX = H.composite_tmax_shift;
  const CX_NAMES = {
    tdev: "实况温差", rad: "辐射强迫", ua: "高空逆温/BLH",
    rh: "湿度", dew: "露点", wind: "风场/地形", sw: "日照",
    phys: "日照累计", phys_pers: "WRF持久辐射", sw_ratio_anom: "辐射偏差比",
    rain: "降水", rmax: "已观测最高温", lowcloud: "低云", sunahead: "前瞻日照",
    cloud_surplus_sw: "意外多云", mid_cloud_obs: "中高云",
    obsc_clear: "雾霾遮蔽", bowen_wet: "湿冷蒸发",
    slope_obs: "上午升温", slope_anom: "升温快慢", dew_dep: "干湿差",
    yday_err: "昨日误差", sat_sw_abs: "绝对日照", lowcloud_drop: "低云消散", sw_jump: "日照跃升",
    floor: "硬下界托底",
  };
  const cxIsSeb = Boolean(CX && CX.engine === "p0_seb_bayes");
  const cxIsP0 = Boolean(CX && (CX.temperature_reference_mode === "P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE" || CX.temperature_reference_mode === "P0_SEB_BAYES_V5"));
  const cxBaseLabel = cxIsP0 ? "P0 中心" : "日前预报";
  const cxBaseVal = () => CX ? (CX.forecast_tmax_ref_c ?? CX.forecast_tmax_d1_c) : null;
  // ΔT through the day on a time axis (user 2026-10-21 「做成带时间轴的趋势图」;
  // 2026-11-25 「右方横纵坐标曲线从太阳高度角为正开始」): start the X-axis and
  // plotted curve from the first hour with strictly positive solar elevation
  // (sun_elev_deg > 0) once daytime has begun; fall back to pre-sunrise hours
  // only before the first positive-sun hour arrives.
  const posSunFirstH = posSunRows.length ? Math.min(...posSunRows.map(r => Number(r.hour))) : null;
  const sdCompositeChart = (rawSeries, projection, past) => {
    if(!rawSeries || !rawSeries.length) return "";
    const posSeries = posSunFirstH == null ? rawSeries : rawSeries.filter(p => Number(p.hour) >= posSunFirstH);
    const series = posSeries.length ? posSeries : rawSeries;
    const minH = posSeries.length && posSunFirstH != null ? posSunFirstH : Math.min(9, ...series.map(p => Number(p.hour)));
    // The dashed line (user 2026-10-21 「按照目前的实况趋势」「你用最佳的」): the hours
    // after the newest reading if today's report-vs-forecast difference carries on
    // and fades back as it did historically (RESULTS_M11) -- a what-if, unverified.
    const proj = ((projection || {}).points || []).filter(p => p.total_c != null && isFinite(p.total_c) && Number(p.hour) >= minH);
    // Wide enough for a tick every hour (user 2026-10-21 「时间小时轴按照1h为单位」).
    // Taller since the parts left the card (user 2026-10-21 「把曲线图放大」).
    const W = 560, Hh = 198, x0 = 32, x1 = 550, y0 = 14, y1 = 166;
    const h0 = minH, h1 = Math.max(h0 + 1, proj.length || Math.max(17, ...series.map(p => Number(p.hour))) > 17 ? 23 : 17);
    // Headroom of 1 °C past the farthest point, so the 最高/最低 labels above/below it stay
    // inside the plot instead of being pressed onto the axis (user 2026-10-22 「显示有问题」).
    // The what-if as made at each earlier hour (user 2026-10-26 「曲线增加虚线和实线对比
    // （虚线是推导，实线是实际走势）」): dashed from its own hour, over the solid line
    // the later readings actually drew.
    const pastBy = Object.fromEntries(Object.entries(past || {})
      .filter(([h]) => Number(h) >= minH)
      .map(([h, pts]) => [+h, (pts || []).filter(p => p.total_c != null && isFinite(p.total_c) && Number(p.hour) >= minH)])
      .filter(([, pts]) => pts.length));
    const lim = Math.max(1.5, ...series.concat(proj, ...Object.values(pastBy)).map(p => Math.abs(p.total_c) + 1.0));
    const top = Math.ceil(lim * 2) / 2;
    const X = h => x0 + (h - h0) / (h1 - h0) * (x1 - x0);
    const Y = v => y0 + (top - Math.max(-top, Math.min(top, v))) / (2 * top) * (y1 - y0);
    const band = series.map(p => `${X(p.hour)},${Y(p.total_c + p.resid_sd_c)}`).join(" ") + " " +
      series.slice().reverse().map(p => `${X(p.hour)},${Y(p.total_c - p.resid_sd_c)}`).join(" ");
    // A missing hour (6 h did not pass M6) breaks the line.
    const segs = series.reduce((a, p, i) => { if(i && p.hour - series[i - 1].hour > 1) a.push([]); a[a.length - 1].push(p); return a; }, [[]]);
    const line = segs.map(sg => `<polyline points="${sg.map(p => `${X(p.hour)},${Y(p.total_c)}`).join(" ")}" fill="none" stroke="var(--muted)" stroke-width="1.4"/>`).join("");
    const ticksX = Array.from({length: h1 - h0 + 1}, (_, i) => h0 + i).map(h => `<line x1="${X(h)}" x2="${X(h)}" y1="${y1}" y2="${y1 + 3}" stroke="var(--muted)"/><text x="${X(h)}" y="${y1 + 13}" text-anchor="middle">${h}</text>`).join("");
    // A tick and a light grid line every 0.5 °C (user 2026-10-21 「纵坐标：0.5为一个
    // 单位」); labels thin to every 1 °C only when 0.5 would crowd them.
    const stepY = 0.5, pxPerStep = (y1 - y0) / (2 * top / stepY), labelEvery = pxPerStep >= 13 ? 1 : 2;
    const ticksY = Array.from({length: Math.round(2 * top / stepY) + 1}, (_, i) => top - i * stepY).map((v, i) =>
      `<line x1="${x0}" x2="${x1}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)" stroke-width=".6" opacity="${v === 0 ? 0 : .7}"/>`
      + (i % labelEvery === 0 ? `<text x="${x0 - 4}" y="${Y(v) + 4}" text-anchor="end">${Math.abs(v) < 1e-9 ? "0" : sdTempDiffV(v, 1, day)}</text>` : "")).join("");
    const parts = p => Object.entries(p.parts_c || {}).filter(([, v]) => Math.abs(v) >= 0.05).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
      .map(([k, v]) => `${CX_NAMES[k] || k} ${sdTempDiffV(v, 1, day)}`).join("、");
    // A click on a point opens that hour's detail under the chart (user 2026-10-21
    // 「点击可以查看明细」): the estimate as it stood then and its parts.
    const detail = p => {
      const fc = cxBaseVal();
      const rows = Object.entries(p.parts_c || {}).filter(([, v]) => Math.abs(v) >= 0.01).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
        .map(([k, v]) => `<span class="${sdWarmCls(v)}">${sdEsc(CX_NAMES[k] || k)} ${sdTempDiffV(v, 2, day)}</span>`).join("");
      const bias = p.total_c - Object.values(p.parts_c || {}).reduce((a, v) => a + v, 0);
      return `<b>${hh(p.hour)}:00</b> 推算 <b class="${sdWarmCls(p.total_c)}">${fc == null ? "—" : sdTemp(fc + p.total_c, 1, day)}</b>`
        + ` · ΔT ${sdTempSg(p.total_c, 2, day)} · 个日上下约 ±${sdTempDiff(p.resid_sd_c, 1, day)}`
        + `<div class="sd-cx-dparts">${rows}${Math.abs(bias) >= 0.01 ? `<span class="${sdWarmCls(bias)}">站点偏差 ${sdTempDiffV(bias, 2, day)}</span>` : ""}</div>`;
    };
    const dots = series.map((p, i) => `<g class="sd-cx-pt" data-cx-hour="${p.hour}" data-cx-detail="${sdEsc(detail(p))}"><circle cx="${X(p.hour)}" cy="${Y(p.total_c)}" r="9" fill="transparent"/><circle cx="${X(p.hour)}" cy="${Y(p.total_c)}" r="${i === series.length - 1 ? 4.6 : 3.4}" fill="${p.total_c >= 0 ? "var(--pill-red-fg)" : "var(--accent)"}"/><title>${sdEsc(`${hh(p.hour)}:00 时的推算：ΔT ${sdTempSg(p.total_c, 1, day)}（个日上下约 ±${sdTempDiff(p.resid_sd_c, 1, day)}）${parts(p) ? "；" + parts(p) : ""}；点击看明细`)}</title></g>`).join("");
    const last = series[series.length - 1];
    const fcTmax = cxBaseVal();
    const projTip = p => `${hh(p.hour)}:00 外推：ΔT ${sdTempSg(p.total_c, 1, day)}${fcTmax == null ? "" : `（→ ${sdTemp(fcTmax + p.total_c, 1, day)}）`}${parts(p) ? "；" + parts(p) : ""}。假设今天实况相对${cxIsP0 ? "P0＋原生滚动日型（气温）与 D1（其余因子）" : "日前预报"}的偏差延续并按历史速度回落（日照约 3 小时、气温湿度约 6 小时），未验证`;
    const dashed = proj.length ? `<polyline points="${[last].concat(proj).map(p => `${X(p.hour)},${Y(p.total_c)}`).join(" ")}" fill="none" stroke="var(--muted)" stroke-width="1.3" stroke-dasharray="4 3" opacity=".8"/>`
      + proj.map(p => `<g class="sd-cx-proj"><circle cx="${X(p.hour)}" cy="${Y(p.total_c)}" r="8" fill="transparent"/><circle cx="${X(p.hour)}" cy="${Y(p.total_c)}" r="2.2" fill="var(--card)" stroke="var(--muted)" stroke-width="1"/><title>${sdEsc(projTip(p))}</title></g>`).join("")
      // Its highest point carries the maximum it points to (user 2026-10-21
      // 「虚线上标注可能的最高温」).
      + (() => {
        const pk = proj.reduce((a, p) => p.total_c > a.total_c ? p : a, proj[0]);
        const x = X(pk.hour), y = Y(pk.total_c);
        // In the plot's right corner on the empty half (top when the peak sits below zero,
        // bottom when above): beside the line it crowded the newest point's and the
        // lowest's labels and ran off the right edge (user 2026-10-22 「显示有问题」).
        return `<circle cx="${x}" cy="${y}" r="5.5" fill="none" stroke="var(--muted)" stroke-width="1.2" stroke-dasharray="2 2"/>`
          // No hour on it (user 2026-10-26 「最高不是20:00吧」): the axis is when an
          // estimate was made, so the hour of the dashed line's top is not when the
          // day peaks -- only the value it points to is shown.
          + `<text class="sd-cx-projlab" x="${x1 - 2}" y="${pk.total_c < 0 ? y0 + 10 : y1 - 6}" text-anchor="end">往后推算最高温 ${fcTmax == null ? sdTempSg(pk.total_c, 1, day) : sdTemp(fcTmax + pk.total_c, 1, day)}（外推）</text>`;
      })() : "";
    // The day's highest and lowest ΔT so far, marked (user 2026-10-21 「图表上标记最高
    // 和最低的ΔT」): a ring and a label above the highest, below the lowest; the
    // newest point keeps its own label, so an extreme that is the newest is only ringed.
    const hiP = series.reduce((a, p) => p.total_c > a.total_c ? p : a, series[0]);
    const loP = series.reduce((a, p) => p.total_c < a.total_c ? p : a, series[0]);
    const mark = (p, word, up) => {
      const x = X(p.hour), y = Y(p.total_c);
      const anchor = x < x0 + 30 ? "start" : x > x1 - 30 ? "end" : "middle";
      return `<circle cx="${x}" cy="${y}" r="7" fill="none" stroke="${p.total_c >= 0 ? "var(--pill-red-fg)" : "var(--accent)"}" stroke-width="1.4"/>`
        + (p === last ? "" : `<text class="sd-cx-ext" x="${x}" y="${up ? Math.max(y - 11, y0 + 10) : Math.min(y + 20, y1 - 4)}" text-anchor="${anchor}">${word} ${sdTempDiffV(p.total_c, 1, day)}</text>`);
    };
    // 「推算最高/最低」: the highest and lowest estimate made so far, at the hour it was
    // made -- not the hour the temperature peaked.
    const extremes = series.length > 1 && hiP.total_c !== loP.total_c ? mark(hiP, "推算最高", true) + mark(loP, "推算最低", false) : "";
    // One past what-if shown at a time: the morning's by default, the clicked
    // point's hour after a click.  Each says where it ended up
    // against what was actually estimated at its last overlapping hour.
    const byHour = Object.fromEntries(series.map(p => [p.hour, p]));
    const anchors = Object.keys(pastBy).map(Number).sort((a, b) => a - b);
    // Default: the morning's what-if (at or before local noon, three hours behind the
    // newest reading at most) -- the one the afternoon's actual run says most about.
    const pick = anchors.filter(h => h <= Math.min(12, last.hour - 3)).pop() ?? anchors[0];
    const pastLines = anchors.map(h => {
      const start = byHour[h], pts = pastBy[h];
      if(!start) return "";
      const both = pts.filter(p => byHour[p.hour]);
      const end = both[both.length - 1];
      const gap = end ? end.total_c - byHour[end.hour].total_c : null;
      const pl = `<polyline points="${[start].concat(pts).map(p => `${X(p.hour)},${Y(p.total_c)}`).join(" ")}" fill="none" stroke="var(--accent)" stroke-width="1.6" stroke-dasharray="5 3"/>`;
      const ends = pts.map(p => `<circle cx="${X(p.hour)}" cy="${Y(p.total_c)}" r="2.2" fill="var(--card)" stroke="var(--accent)" stroke-width="1"><title>${sdEsc(`${hh(h)}:00 时外推的 ${hh(p.hour)}:00：ΔT ${sdTempSg(p.total_c, 1, day)}${byHour[p.hour] ? `；实际推算 ${sdTempSg(byHour[p.hour].total_c, 1, day)}` : ""}`)}</title></circle>`).join("");
      // Both dashed lines named (user 2026-10-28 「这里不是一条实线和一条虚线，是两条虚线」):
      // the grey one is the newest hour's what-if, the blue one the past hour's.
      const lab = `<text class="sd-cx-pastlab" x="${x0 + 4}" y="${y0 + 10}">实线＝实际推算${proj.length ? ` · 灰虚线＝${hh(last.hour)}:00 现在的外推` : ""} · <tspan fill="var(--accent)">蓝虚线＝${hh(h)}:00 时的外推</tspan>${gap == null ? "" : ` · 到 ${hh(end.hour)}:00 蓝虚线比实际 ${sdTempSg(gap, 1, day)}`}</text>`;
      return `<g class="sd-cx-past" data-cx-anchor="${h}"${h === pick ? "" : ` style="display:none"`}>${pl}${ends}${lab}</g>`;
    }).join("");
    return `<svg class="sd-cx-chart" viewBox="0 0 ${W} ${Hh}" role="img" aria-label="合成 ΔT 逐小时">
      <polygon points="${band}" fill="var(--muted)" opacity=".13"/>
      <line x1="${x0}" x2="${x1}" y1="${Y(0)}" y2="${Y(0)}" stroke="var(--muted)" stroke-dasharray="3 3" stroke-width=".8"/>
      <line x1="${x0}" x2="${x1}" y1="${y1}" y2="${y1}" stroke="var(--line)"/>
      <g class="sd-cx-ax">${ticksX}${ticksY}<text x="${x1}" y="${y1 + 28}" text-anchor="end">横轴＝做这次推算的钟点（时）</text></g>
      ${line}${dashed}${pastLines}${extremes}${dots}
      <text class="sd-cx-last" x="${Math.min(X(last.hour) + 5, x1 - 2)}" y="${Y(last.total_c) - 6}" text-anchor="${last.hour >= 16 ? "end" : "start"}">${sdTempDiffV(last.total_c, 1, day)}</text>
    </svg>`;
  };
  // Total, then parts (user 2026-10-21 「重新设计排版，突出"合成推算最高温"卡片，
  // 采取总分形式」): the composite spans the row -- its ΔT, where it lands, the
  // likeliest rungs, the day's trend and each part's pull as a bar -- and the
  // cards under it compare observed with forecast only.
  // 2026-12-09 (user「去掉前端显示」): 观测更新型 MOS (compositeCard) removed from frontend;
  // P_seb distribution and shift thresholds are displayed directly in sdObsShiftPanel below.
  // Each weather factor card still tints warm/cold from cxParts when available.
  const cxParts = CX && CX.state === "ok" ? (CX.parts_c || {}) : null;
  const toneOf = (keys, diff, warmIfUp, thr) => {
    if(cxParts && keys.length){
      const c = keys.reduce((a, k) => a + (cxParts[k] || 0), 0);
      return c > 0.05 ? "warm" : c < -0.05 ? "cold" : "neutral";
    }
    if(diff == null || !isFinite(diff) || Math.abs(diff) < thr) return "neutral";
    return (diff > 0) === warmIfUp ? "warm" : "cold";
  };
  const toned = (html, t) => html ? html.replace('class="sd-pnl-c sd-sun-c"', `class="sd-pnl-c sd-sun-c sd-tone-${t}"`) : html;
  const dOf = key => { const r = newest(key); return r ? r.obs[key] - fcVal(r.forecast, key) : null; };
  const rainD = rainSeen.length ? rainSeen.filter(r => r.obs.precip).length - rainSeen.filter(r => r.forecast.precip_mm >= 0.1).length : null;
  const cards = [
    toned(tempCard, toneOf(["tdev"], dOf("temp_c"), true, 0.5)),
    toned(sdSunCard("sun", "预报日照", `全天${H.forecast_frozen ? " · 已冻结" : ""} · MJ/m²`, sdPct0(fcPct), sdWarm0(fcPct),
      // Real forecast semantics (user 2026-11-25): never fabricate D1's timestamp
      // from fetched_at - 24h, and show when the forecast actually changed (or
      // froze at sunset) rather than the page poll clock.
      [["预报", sdN(H.forecast_sw_d1_mj, 1)],
       [H.forecast_frozen ? "冻结" : "最新", sdN(H.forecast_sw_mj, 1)]],
      `全天 00–24 点日照（Open-Meteo）：提前 1 天（D1）预报 ${sdN(H.forecast_sw_d1_mj, 2)} → ${H.forecast_frozen ? "午间前事前终版" : "当日更新"} ${sdN(H.forecast_sw_mj, 2)} MJ/m²（当地 12:00 前仅更新未来小时；当地 12:00 起按午间前最后一版事前预报冻结，防止午后/日落后 Open-Meteo 事后回填覆盖；该值定格于 ${sdLocal(fcAt, true)}，最近拉取于 ${sdLocal(H.fetched_at_utc, true)}）`), toneOf([], fcPct, true, 5)),
    toned(swObs == null
      ? sdSunCard("sun", "实况日照", "日照", bySat ? sdSatelliteGap(sat).word : (sat.upstream_suspended ? "暂停服务" : "无卫星"), "", [[bySat ? sdEsc(sat.reason || sat.via || "等待卫星日照") : (sat.upstream_suspended ? `${sdEsc(sat.label || "JAXA P-Tree")} 暂停服务` : "无卫星覆盖（不用报文低云推算）"), ""]], bySat ? sdSatelliteGap(sat).detail : (sat.upstream_suspended ? `${sat.label || "JAXA P-Tree"} 官方服务暂停维护，无卫星实测日照` : "无卫星覆盖，不以报文低云推算日照"))
      : sdSunCard("sun", "实况日照", `${span}${swUseD1 ? " · 对 D1" : ""} · MJ/m²`, sdPct0(swPct), satLimbBias ? "muted" : sdWarm0(swPct),
          // The maximum's move it stands for, sunshine alone (user 2026-11-06 「在这里卡片里把对温度的影响显式出来」).
          [["实况", sdN(swObs, 1)], ["预报", sdN(swFc, 1)],
           ...(satLimbBias ? [["警示", `<span class="muted">斜视 ${sdN(sat.vza_deg, 0)}°</span>`]] : []),
           ...(middayBand ? [["正午", `<b class="${satLimbBias ? "muted" : sdWarm0(middayBand.pct)}">${sdPct0(middayBand.pct)}</b>`]] : []),
           ...(recent3Band ? [["近3h", `<b class="${satLimbBias ? "muted" : sdWarm0(recent3Band.pct)}">${sdPct0(recent3Band.pct)}</b>`]] : []),
           ...(swUseD1 && !H.hourly_snapshot_overwritten && swFcNow != null && (Math.abs(swFcNow - swFc) >= 0.3 || (swPctNow != null && swPct != null && Math.abs(swPctNow - swPct) >= 8))
             ? [["最新", `${sdN(swFcNow, 1)}`]] : []),
           ...(!satLimbBias && swPct != null && (H.sun_pct_slope || {}).c_per_pct != null
             ? [["对高温", `<b class="${sdWarm0(swPct)}">≈${Math.abs(sdDeltaNum(swPct * H.sun_pct_slope.c_per_pct, day)) < 0.005 ? "0.00" : sdTempDiffV(swPct * H.sun_pct_slope.c_per_pct, 2, day)}${tempU}</b>`]] : [])],
          `卫星实测（${sat.label}），${sat.via || "约晚 1 小时"}；对${swUseD1 ? "提前 1 天（D1，与 MOS 同基准）" : "最新"}预报同一段小时（今天 00:00 至 ${hh(swTo)}:00）的加总${swUseD1 && swFcNow != null ? `（最新一轮同期 ${sdN(swFcNow, 2)} MJ/m²，对最新 ${sdPct0(swPctNow)}）` : ""}；卫星每小时数据约在该小时开始后 75 分钟公开${
            satLimbBias ? `\n因备选 IODC 处于边缘大斜视角（天顶角 ${sdN(sat.vza_deg, 1)}°）且与基于 JAXA 拟合的温度斜率口径不匹配，已淡化着色并隐藏单变量「对最高温」换算`
            : (H.sun_pct_slope || {}).c_per_pct != null ? `\n对最高温：偏离 ${sdPct0(swPct)} × ${H.sun_pct_slope.station_fit ? "本站" : "全队"}每 1% ${sdTempDiff(H.sun_pct_slope.c_per_pct, 3, day)}（历史 ${H.sun_pct_slope.n || "—"} 天只看日照一项的统计，全队 ${sdTempDiff(H.sun_pct_slope.fleet_c_per_pct, 3, day)}；少晒比多晒影响略大；同样的影响多半已体现在报文气温里，不要与 MOS 相加）` : ""}`),
      satLimbBias ? "neutral" : toneOf(["sw", "phys"], swPct, true, 10)),
    toned(cloudCard, cloudTone),
    ...fcOnly,
    toned(dewCard, toneOf(["dew", "rh"], spreadD, true, 1)),
    toned(soilCard, toneOf([], skinD, true, 2)),
    toned(aerosolCard, toneOf([], aeD, false, 0.1)),
    toned(rhCard, toneOf(["rh"], dOf("rh_pct"), false, 5)),
    toned(windCard, toneOf(["wind"], dOf("wind_mps"), true, 1)),
    toned(rainCard, toneOf(["rain"], rainD, false, 1)),
  ].join("");
  const headline = (!H.available ? "逐小时预报暂缺" : observed.length ? `<b>${off}</b>/${observed.length} 小时云或日照偏离预报` : "尚无实况可对照")
    + (subVisible.length ? ` · 含 ${subVisible.length} 条非整点例行报` : "");
  const tempTh = isP0Temp
    ? `<th class="sd-sky-num" title="${sdEsc(`报文气温 / temp_c_p0（P0 分布均值顶高 + ${p0SysList.length ? `${p0SysList.length} 家` : ""}原生确定性滚动日型${p0Sys ? "：" + p0Sys : ""}），随新轮 P0 与完整日型报滚动更新，与生产 P_seb 日内基准同源，非纯 P0 集合曲线（悬停看 D1 与最新轮）`)}">气温<small>实况 / temp_c_p0</small></th>`
    : `<th class="sd-sky-num">气温<small>实况 / D1</small></th>`;
  const p0CurveNote = isP0Temp
    ? `<div class="sd-sub" style="margin-top:4px"><span class="pill muted">temp_c_p0 非纯 P0</span> <span class="muted">列中 <b>temp_c_p0</b> ＝ <b>P0 分布均值${p0Mu != null ? ` (${sdTemp(p0Mu, 2, day)})` : ""}</b>（与 P0 概率卡同源，全天顶高）＋ <b>${p0SysList.length ? `${p0SysList.length} 家` : ""}原生确定性滚动日型</b>${p0Sys ? `（${sdEsc(p0Sys)}）` : ""}，随新轮 P0 与完整日型报滚动更新，与 P_seb 日内基准同源（非 51 集合曲线）</span></div>`
    : "";
  const metarSection = `<div class="sd-metar-section">${sdSkyTable(rows, ordered.filter(isFuture).length, `<thead><tr><th class="sd-sky-time">当地</th><th class="sd-sky-num" title="该时刻太阳离地平线的高度角（按站点经纬度计算）与当日太阳加热进度 τ（日出 0% 至午后升温截止 100%，早盘破逆温门槛 ≥12%）">太阳<small>高度角 / 进度τ</small></th><th class="sd-sky-num" title="${bySat ? `卫星实测（${sdEsc(sat.label)}，${sdEsc(sat.via || "经 Open-Meteo 转发，约晚 1 小时")}）/ 提前 1 天（D1）预报（悬停看最新轮）` : sat.upstream_suspended ? `${sdEsc(sat.label || "JAXA P-Tree")} 官方服务暂停维护，无卫星实测日照 / 提前 1 天（D1）预报` : "无卫星覆盖，不使用报文低云推算 / 提前 1 天（D1）预报"}">日照 W/m²<small>${bySat ? "卫星" : "无卫星"} / D1</small></th><th class="sd-sky-num" title="报文低云：云底 ≤ 3 km（约 10000 ft）的云层里最多的一层（FEW 19%、SCT 44%、BKN 75%、OVC 100%，垂直能见度 VV 算 100%，云底未报的不计）/ 预报低云（云底 ≤ 3 km，同量纲对照；缺失时回退 D1 总云，悬停看最新总云与 D1 总云）">云<small>低云 / 预报低</small></th>${satCloud ? `<th class="sd-sky-num" title="JAXA Himawari 云产品（P-Tree 官方）：该小时中点那次 10 分钟扫描，站点周围约 25 km 内判为有云的格点占比与最常见云型；卫星看得到中高云和薄云，报文只报低云；后面是最新预报的总云（低中高云合计），悬停看提前 1 天的预报总云">云<small>卫星 / 预报总云</small></th>` : ""}<th class="sd-sky-num" title="报文天气现象（RA 雨、DZ 毛毛雨、SH 阵性、TS 雷暴…，附近 VC 不算）与 JAXA GSMaP 卫星雨量（mm）/ 预报雨量（mm）；后面是这一小时的降雨命中/漏报/空报">雨 mm<small>实况 / 预报</small></th><th class="sd-sky-num" title="相对湿度（2 m）：报文湿度由报文气温与露点算出 / D1 预报湿度（悬停看最新轮）">湿度<small>实况 / D1</small></th><th class="sd-sky-num" title="报文露点 / D1 预报露点（悬停看最新轮）">露点<small>实况 / D1</small></th>${tempTh}<th class="sd-sky-wind" title="METAR 实况风向（中文）与风速；摆动/阵风折行显示">风<small>METAR</small></th><th class="sd-sky-num" title="METAR 实况海平面气压（hPa）及相对上一报 Δ">气压<small>hPa / Δ</small></th><th class="sd-sky-num" title="METAR 实况水平能见度（≥10k 为 10 km 及以上）">能见度<small>m / km</small></th><th class="sd-sky-tags" title="实况对预报的偏离方向与该小时 METAR 实况物理状态（雾霾遮蔽、降雨/地表湿冷、高湿近饱和、低云覆顶、实况晴透）">状态</th></tr></thead>`, [], null, navHtml)}</div>`;
  const histTag = isHistoryView ? ` <span class="pill sd-metar-badge">历史 · ${sdEsc(viewDate)}</span>` : "";
  return `<details open class="sd-skybox"><summary><b>${isP0Temp ? "实况（真实观测）：气温对 temp_c_p0 · 其余对 D1" : "实况（真实观测）：对 D1"}</b>${histTag} <span class="sd-sub">${headline}</span></summary>
    <div class="sd-sub"><span class="pill sd-warm">偏暖</span> <span class="muted">少云 · 日照强 · 气温高</span>　<span class="pill sd-cold">偏冷</span> <span class="muted">多云 · 日照弱 · 气温低 · 霾雾 · 降水</span></div>
    ${p0CurveNote}
    ${metarSection}</details>`;
}
// METAR and TAF as tables of their groups (user 2026-10-10「metar改为表格形式，
// 拆分报文及对应简要说明和趋势」「TAF 同理」): every group a few words over its
// raw code (report_explain.metar_groups / taf_groups), the full report on
// hover, and the change against the report before -- red warm, blue cold
// where the change has a temperature direction, grey where it has none.
const sdCode = raw => raw ? `<span class="sd-code">${sdEsc(raw)}</span>` : "";
function sdDelta(now, before, digits, warmWhenUp){
  if(now == null || before == null || !isFinite(now) || !isFinite(before)) return "";
  const d = now - before;
  if(Math.abs(d) < Math.pow(10, -digits) / 2) return "";
  const cls = warmWhenUp == null ? "flat" : (d > 0) === warmWhenUp ? "sd-warm" : "sd-cold";
  return `<i class="sd-d ${cls}">${d > 0 ? "↑" : "↓"}${Math.abs(d).toFixed(digits)}</i>`;
}
function sdGroupCell(groups, cls){
  const list = (Array.isArray(groups) ? groups : [groups]).filter(Boolean);
  if(!list.length) return `<td class="muted">—</td>`;
  return `<td${cls ? ` class="${cls}"` : ""}>${list.map(g => `<div class="${g.precip ? "sd-cold-t" : ""}">${sdEsc(g.text)}${sdCode(g.raw)}</div>`).join("")}</td>`;
}
function sdMetarTable(day){
  const list = (day.metar || []).slice().reverse();
  if(!list.length) return "";
  const G = m => m.groups || {};
  const wind = m => (G(m).wind || {}).mps, qnh = m => (G(m).qnh || {}).hpa;
  // The trend cards: the newest report against the one about three hours before.
  const head = list[0], t0 = Date.parse(head.valid_at_utc);
  const back = list.find(m => t0 - Date.parse(m.valid_at_utc) >= 3 * 3600e3 - 600e3) || list[list.length - 1];
  const hrs = Math.round((t0 - Date.parse(back.valid_at_utc)) / 3600e3);
  const card = (label, value, d) => `<div class="sd-pnl-c"><span>${label}</span><b>${value}</b><i>${d || "持平"}</i></div>`;
  const tDelta = (a, b, d, w) => sdDelta(sdTempNum(a, day), sdTempNum(b, day), d, w);
  const trend = back !== head ? `<div class="sd-pnl-g sd-trend-g">
    ${card(`气温 · ${hrs}h`, head.temp_c == null ? "—" : sdTemp(head.temp_c, 1, day), tDelta(head.temp_c, back.temp_c, 1, true))}
    ${card(`露点 · ${hrs}h`, head.dew_c == null ? "—" : sdTemp(head.dew_c, 0, day), tDelta(head.dew_c, back.dew_c, 0, null))}
    ${card(`云量 · ${hrs}h`, sdPc(head.cloud_cover, 0), sdDelta(head.cloud_cover == null ? null : 100 * head.cloud_cover, back.cloud_cover == null ? null : 100 * back.cloud_cover, 0, false))}
    ${card(`风 · ${hrs}h`, wind(head) == null ? "—" : sdN(wind(head), 0) + " m/s", sdDelta(wind(head), wind(back), 0, null))}
    ${card(`气压 · ${hrs}h`, qnh(head) == null ? "—" : sdN(qnh(head), 0) + " hPa", sdDelta(qnh(head), qnh(back), 0, null))}
  </div>` : "";
  const rows = list.map((m, i) => {
    const g = G(m), prev = list[i + 1] || null, tg = g.temp || {};
    // Charter 276: from the city's switch date a SPECI does not settle.
    const kind = (/SPECI|COR/.test(m.kind) ? ` <span class="pill red">${sdEsc(m.kind)}</span>` : "")
      + (m.settles === false ? ` <span class="pill muted" title="宪章 276：自 10-23 起按 AWC 例行 METAR 结算，以 SPECI 开头的报文不计入当天最高温">不计结算</span>` : "");
    return `<tr><td class="mono" title="${sdEsc(m.raw)}"><b>${sdEsc(m.local)}</b>${kind}</td>
      <td class="mono"><b>${m.temp_c == null ? "—" : sdTempV(m.temp_c, 1, day) + "°"}</b>${prev ? tDelta(m.temp_c, prev.temp_c, 1, true) : ""}${sdCode(tg.raw)}</td>
      <td class="mono">${m.dew_c == null ? "—" : sdTempV(m.dew_c, 0, day) + "°"}${prev ? tDelta(m.dew_c, prev.dew_c, 0, null) : ""}</td>
      ${sdGroupCell(g.cloud)}${sdGroupCell(g.wx)}${sdGroupCell(g.wind)}${sdGroupCell(g.vis)}
      <td class="mono">${qnh(m) == null ? "—" : sdN(qnh(m), 0)}${prev ? sdDelta(qnh(m), qnh(prev), 0, null) : ""}${sdCode((g.qnh || {}).raw)}</td>
      ${sdGroupCell(g.trend)}
      <td class="mono">${m.running_high_c == null ? "—" : sdTempV(m.running_high_c, 1, day) + "°"}</td></tr>`;
  });
  return trend + sdNewestFive(rows, `<thead><tr><th>当地</th><th>气温</th><th>露点</th><th>云</th><th>天气</th><th>风</th><th>能见度</th><th>气压 hPa</th><th>趋势组</th><th>已报最高</th></tr></thead>`, "sd-tab sd-rep", n => `更早的 ${n} 份`);
}
// ``lead`` (the TAF evidence card) opens the section, or stands alone when no
// TAF is on hand.
function sdTafRaw(d, lead, day){
  const allList = d.taf_raw || [];
  const targetDay = day && day.event_date ? String(day.event_date) : null;
  const tz = (d && d.timezone) || "UTC";
  const localYmd = u => {
    if(!u) return null;
    try{ return new Intl.DateTimeFormat("en-CA", {timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit"}).format(new Date(u)); }
    catch(_e){ return null; }
  };
  const list = targetDay ? allList.filter(t => {
    const g = (t && t.groups) || {};
    const fD = localYmd(g.valid_from_utc), tD = localYmd(g.valid_to_utc);
    if(fD && tD && fD <= targetDay && targetDay <= tD) return true;
    if(g.tx && localYmd(g.tx.at_utc) === targetDay) return true;
    if(localYmd(t.issued_at_utc) === targetDay) return true;
    return false;
  }) : allList;
  if(!list.length) return lead || "";
  const span = (a, b) => !a ? "—" : `${sdLocal(a, true)}–${b ? (String(sdLocal(b, true)).slice(0, 5) === String(sdLocal(a, true)).slice(0, 5) ? sdLocal(b) : sdLocal(b, true)) : "?"}`;
  const ext = (x, prev, warm) => x ? `<td class="mono"><b>${x.c}°</b>${prev ? sdDelta(x.c, prev.c, 0, warm) : ""}<span class="sd-code">${sdEsc(sdLocal(x.at_utc))}</span></td>` : `<td class="muted">—</td>`;
  // A base group that differs from the TAF before is outlined.
  const changed = (now, before) => before && JSON.stringify((Array.isArray(now) ? now : [now]).map(g => g && g.raw)) !== JSON.stringify((Array.isArray(before) ? before : [before]).map(g => g && g.raw)) ? "sd-chg" : "";
  const rowBlocks = list.map((t, i) => {
    const g = t.groups || {}, b = g.base || {}, older = (list[i + 1] || {}).groups || null, ob = older ? older.base : null;
    const ch = g.changes || [], n = 1 + ch.length;
    const first = `<tr class="sd-taf-first"><td class="mono" rowspan="${n}" title="${sdEsc(t.raw)}"><b>${sdEsc(sdLocal(t.issued_at_utc, true))}</b>${g.amend ? ` <span class="pill red">${sdEsc(g.amend)}</span>` : ""}</td>
      <td class="mono">${span(g.valid_from_utc, g.valid_to_utc)}</td><td>主体</td>
      ${sdGroupCell(b.wind, ob && changed(b.wind, ob.wind))}${sdGroupCell(b.vis, ob && changed(b.vis, ob.vis))}${sdGroupCell(b.cloud, ob && changed(b.cloud, ob.cloud))}${sdGroupCell(b.wx, ob && changed(b.wx, ob.wx))}
      ${ext(g.tx, older && older.tx, true).replace("<td", `<td rowspan="${n}"`)}${ext(g.tn, older && older.tn, true).replace("<td", `<td rowspan="${n}"`)}</tr>`;
    const more = ch.map(c => `<tr><td class="mono">${span(c.from_utc, c.to_utc)}</td><td title="${sdEsc(c.text)}">${sdEsc(c.word || c.kind)}${sdCode(c.kind)}</td>
      ${sdGroupCell(c.wind)}${sdGroupCell(c.vis)}${sdGroupCell(c.cloud)}${sdGroupCell(c.wx)}</tr>`).join("");
    return first + more;
  });
  const thead = `<thead><tr><th>签发</th><th>时段</th><th>类</th><th>风</th><th>能见度</th><th>云</th><th>天气</th><th>TX</th><th>TN</th></tr></thead>`;
  const latestHtml = `<div class="scroll"><table class="sd-tab sd-rep">${thead}<tbody>${rowBlocks[0]}</tbody></table></div>`;
  const olderHtml = rowBlocks.length > 1
    ? (typeof lazyDetails === "function"
      ? lazyDetails(`<span class="muted">展开其余 ${rowBlocks.length - 1} 份较早 TAF（共 ${list.length} 份）</span>`,
          () => `<div class="scroll"><table class="sd-tab sd-rep">${thead}<tbody>${rowBlocks.slice(1).join("")}</tbody></table></div>`,
          'style="margin-top:6px"')
      : `<details style="margin-top:6px"><summary class="muted">展开其余 ${rowBlocks.length - 1} 份较早 TAF（共 ${list.length} 份）</summary><div class="scroll"><table class="sd-tab sd-rep">${thead}<tbody>${rowBlocks.slice(1).join("")}</tbody></table></div></details>`)
    : "";
  return `${lead || ""}${latestHtml}${olderHtml}`;
}

// ---------------------------------------------------------------------------
// 篮子保本计算器 (user 2026-10-05: 选定某几个桶、输入其中一些桶的买入金额，自动算其余
// 选中桶最少要买多少，及每个桶命中时的盈亏、概率覆盖).  Pure arithmetic on the book
// the panel already holds; nothing is sent anywhere.
//   命中桶 k 的盈亏 = 份数_k × 1 − 总花费；没选中的桶命中 = −总花费。
//   填了金额的桶固定；空着的选中桶取最少份数，使它命中时盈亏 ≥ 地板 F：
//   份数_u = 总花费 + F，总花费 = 固定金额 + Σ 成本_u(份数_u)，迭代到不动点
//   （单价合计 < 1 才有解）。吃单按卖一逐档深度走，手续费 = 费率 × p × (1−p) 每份。
function sdCalcState(key){
  // goal (user 2026-10-06「不管保本，我有方向的敞口」): "direct" buys exactly
  // the amounts typed and reads the payoff, nothing is topped up; "breakeven"
  // tops every empty selected rung up to the floor.
  if(!SD.calc[key]) SD.calc[key] = {sel:{}, amt:{}, mode:"maker", fee:null, floor:0, goal:"breakeven"};
  const st = SD.calc[key];
  if(!st.goal) st.goal = "breakeven";
  // User 2026-10-09「明细表：手填价格、手填持仓与净投入、持仓卖出：不要了」:
  // prices come from the book only, holdings from the account only.
  if(st.mode !== "taker" && st.mode !== "maker"){ st.mode = "maker"; st.fee = null; }
  delete st.px; delete st.pxNo; delete st.saleCosts; delete st.sellCostUnknown; delete st.detailOpen;
  if(st.tab !== "sell") st.tab = "buy";
  return st;
}
function sdCostOf(levels, shares, rate){
  // USDC to buy ``shares`` walking ``levels`` [[price, size], ...]; null past the book.
  let left = shares, cost = 0;
  for(const [p, s] of levels){
    const take = Math.min(left, s);
    cost += take * (p + rate * p * (1 - p));
    left -= take;
    if(left <= 1e-9) return cost;
  }
  return null;
}
// Every share the book offers on this side.
function sdDepth(levels){ return levels.reduce((a, l) => a + l[1], 0); }
function sdSharesFor(levels, usdc, rate){
  let left = usdc, shares = 0;
  for(const [p, s] of levels){
    const unit = p + rate * p * (1 - p);
    const take = Math.min(s, left / unit);
    shares += take; left -= take * unit;
    if(left <= 1e-9) return shares;
  }
  return null;
}
function sdLevels(day, b, st){
  const book = ((day.market || {}).book || []).find(r => r.bucket === b) || {};
  if(st.mode === "maker"){
    // The venue's step, not the registry's: a cent mid-range, a tenth of a
    // cent below 0.04 / above 0.96 (bayes_basket_target.manual_basket_order).
    // A book with rungs off the cent grid is on tenths everywhere (manual_basket_order.book_tick).
    const fine = [...(book.ask_levels || []), ...(book.bid_levels || [])].some(l => Math.abs(l[0] * 100 - Math.round(l[0] * 100)) > 1e-6);
    const tickAt = v => fine || v < 0.04 || v > 0.96 ? 0.001 : 0.01;
    let p = book.best_bid != null ? book.best_bid + tickAt(book.best_bid) : book.best_ask != null ? book.best_ask - tickAt(book.best_ask) : null;
    if(p != null && book.best_ask != null && p >= book.best_ask - 1e-9) p = book.best_ask - tickAt(book.best_ask);
    return p != null && p > 0 && p < 1 ? [[Math.round(p * 1e4) / 1e4, 1e12]] : [];
  }
  return (book.ask_levels || []).filter(l => l[0] > 0 && l[0] < 1 && l[1] > 0);
}
// The NO side (user 2026-10-06「增加双边下单，增加no」): a NO buy is matched
// against YES bids, so NO asks are the YES bids mirrored (1 − p at that
// bid's size) and the NO bid is 1 − the YES ask.
function sdLevelsNo(day, b, st){
  const book = ((day.market || {}).book || []).find(r => r.bucket === b) || {};
  const asks = (book.bid_levels || []).filter(l => l[0] > 0 && l[0] < 1 && l[1] > 0)
    .map(([p, q]) => [Math.round((1 - p) * 1e6) / 1e6, q]).sort((x, y) => x[0] - y[0]);
  if(st.mode === "maker"){
    const tickAt = v => v < 0.04 || v > 0.96 ? 0.001 : 0.01;
    const bid = book.best_ask != null ? 1 - book.best_ask : null, ask = asks.length ? asks[0][0] : null;
    let p = bid != null ? bid + tickAt(bid) : ask != null ? ask - tickAt(ask) : null;
    if(p != null && ask != null && p >= ask - 1e-9) p = ask - tickAt(ask);
    return p != null && p > 0 && p < 1 ? [[Math.round(p * 1e4) / 1e4, 1e12]] : [];
  }
  return asks;
}
// Under a hundredth of a share is dust, not a holding (user 2026-10-10「22度的
// yes持仓为0,但还是显示」): shares go in hundredths, so the 0.001875 YES left at
// ZUUU 22°C can be neither sold nor shown -- it paid 0.002 U at most.
const SD_MIN_SHARE = 0.01;
function sdHeldNo(st, b){ const v = Number((st.heldNo || {})[b]); return isFinite(v) && v >= SD_MIN_SHARE ? v : 0; }
function sdHeld(st, b){ const v = Number((st.held || {})[b]); return isFinite(v) && v >= SD_MIN_SHARE ? v : 0; }
function sdHeldCost(st){ return Object.values(st.heldCost || {}).reduce((a, v) => a + (isFinite(Number(v)) ? Number(v) : 0), 0); }
// 已持有 (user 2026-10-05「如果临时增加桶呢」): shares already on the account
// pay out like new ones, and what they cost is part of the basket's spend.
//   命中桶 k 盈亏 = (已持有ₖ + 新买ₖ) − (已花 + 新花)
//   空着的选中桶补到 已持有ᵤ + 新买ᵤ ≥ 总花费 + F。
function sdSolve(day, st){
  const rate = st.mode === "taker" ? (st.fee == null ? (SD.data.taker_fee_rate || 0) : Number(st.fee) || 0) : (Number(st.fee) || 0);
  const F = Number(st.floor) || 0;
  const chosen = (day.axis || []).map(r => r.bucket).filter(b => st.sel[b]);
  const sunk = sdHeldCost(st);
  const res = {rate, F, legs:{}, noLegs:{}, warn:[], ok:true, sunk};
  let fixed = sunk;
  const auto = [];
  // NO legs buy exactly the amount typed (no break-even top-up on that side).
  (day.axis || []).forEach(r => {
    const b = r.bucket, raw = (st.amtNo || {})[b];
    const amt = raw === "" || raw == null ? null : Number(raw);
    if(!(amt != null && isFinite(amt) && amt > 0)) return;
    const lv = sdLevelsNo(day, b, st);
    if(!lv.length){ res.warn.push(`${b} NO 没有可用价格`); res.ok = false; return; }
    const sh = sdSharesFor(lv, amt, rate);
    if(sh == null){
      // The whole book, not a refusal (user 2026-10-18「有多少买多少，不要因为卖盘深度阻断下单」).
      const all = sdDepth(lv), c = sdCostOf(lv, all, rate);
      res.warn.push(`${b} NO：${amt} U 超过 NO 卖盘深度，按全部 ${all.toFixed(2)} 份（${c.toFixed(2)} U）买`);
      res.noLegs[b] = {shares:all, cost:c, fixed:true, levels:lv, capped:true};
      fixed += c;
      return;
    }
    res.noLegs[b] = {shares:sh, cost:amt, fixed:true, levels:lv};
    fixed += amt;
  });
  // A NO share pays 1 on every rung but its own.
  const noAll = (day.axis || []).reduce((a, r) => a + sdHeldNo(st, r.bucket) + (res.noLegs[r.bucket] ? res.noLegs[r.bucket].shares : 0), 0);
  const noPay = b => noAll - sdHeldNo(st, b) - (res.noLegs[b] ? res.noLegs[b].shares : 0);
  chosen.forEach(b => {
    const lv = sdLevels(day, b, st);
    const raw = st.amt[b];
    const amt = raw === "" || raw == null ? null : Number(raw);
    if(!lv.length){ res.warn.push(`${b} 没有可用价格`); res.ok = false; return; }
    if(amt != null && isFinite(amt) && amt > 0){
      const sh = sdSharesFor(lv, amt, rate);
      if(sh == null){
        const all = sdDepth(lv), c = sdCostOf(lv, all, rate);
        res.warn.push(`${b}：${amt} U 超过卖盘深度，按全部 ${all.toFixed(2)} 份（${c.toFixed(2)} U）买`);
        res.legs[b] = {shares:all, cost:c, fixed:true, levels:lv, capped:true};
        fixed += c;
        return;
      }
      res.legs[b] = {shares:sh, cost:amt, fixed:true, levels:lv};
      fixed += amt;
    } else if(st.goal === "breakeven") auto.push([b, lv]);
    else res.warn.push(`${b} 已勾选但没填金额，不买（方向敞口模式只按填写的金额买）`);
  });
  if(!res.ok){ res.legs = {}; res.noLegs = {}; return res; }
  // Every share an empty leg buys raises the spend it has to cover by its
  // own price, so the legs can close only while their prices (fee in) add up
  // to less than 1.  Say so up front, with the sum -- the fixed-point walk
  // below would otherwise run into the end of a book first and leave its
  // half-way legs on the rows (2026-10-06: 26/27/28°C at 0.24+0.74+0.13).
  const unit = lv => { const p = lv[0][0]; return p + rate * p * (1 - p); };
  const priceSum = auto.reduce((a, [, lv]) => a + unit(lv), 0);
  if(auto.length && priceSum >= 1 - 1e-9){
    res.ok = false; res.legs = {};
    res.warn.push(`无解：要算的 ${auto.map(([b]) => b).join("、")} 卖一（含费）合计 ${priceSum.toFixed(3)} ≥ 1——这几个桶每多买 1 份，总花费就多出不止 1 份能赔回的钱，一起保本不可能。去掉一个桶，或给其中一些填固定金额，或换「挂买一+1」压低价格`);
    return res;
  }
  const needOf = (T, b) => Math.max(0, T + F - sdHeld(st, b) - noPay(b));
  let T = fixed, conv = false;
  for(let it = 0; it < 200; it++){
    let next = fixed;
    for(const [b, lv] of auto){
      // Past the end of the book the leg takes the whole book and the rest
      // stays uncovered (user 2026-10-18「有多少买多少，不要因为卖盘深度阻断下单」).
      const need = Math.min(needOf(T, b), sdDepth(lv));
      const c = need > 0 ? sdCostOf(lv, need, rate) : 0;
      res.legs[b] = {shares:need, cost:c, fixed:false, levels:lv};
      next += c;
    }
    if(next > 1e7){ break; }
    if(Math.abs(next - T) < 1e-7){ T = next; conv = true; break; }
    T = next;
  }
  if(auto.length && !conv){
    res.ok = false;
    res.legs = {};
    res.warn.push("无解：按卖盘逐档深度走下去，价格越吃越贵，合计到达 1 之前算不出保本点；换「挂买一+1」或少选一个桶");
    return res;
  }
  // Shares go in hundredths: round the automatic legs up and re-price once.
  if(auto.length){
    let total = fixed;
    const up = v => v > 0 ? Math.ceil(v * 100 - 1e-6) / 100 : 0;
    const cap = lv => Math.floor(sdDepth(lv) * 100 + 1e-6) / 100;
    auto.forEach(([b, lv]) => { const s = Math.min(up(needOf(T, b)), cap(lv)); const c = s > 0 ? sdCostOf(lv, s, rate) : 0; res.legs[b] = {shares:s, cost:c, fixed:false, levels:lv}; total += c; });
    // Rounding the costs up can leave a hundredth short: one more pass.
    auto.forEach(([b, lv]) => { const leg = res.legs[b]; const want = Math.min(up(needOf(total, b)), cap(lv)); if(want > leg.shares + 1e-9){ leg.shares = want; const c = sdCostOf(lv, leg.shares, rate); total += c - leg.cost; leg.cost = c; } });
    auto.forEach(([b, lv]) => { const short = up(needOf(total, b)) - res.legs[b].shares;
      if(short > 1e-9){ res.legs[b].capped = true; res.warn.push(`${b}：需要 ${(res.legs[b].shares + short).toFixed(2)} 份，卖盘全部只有 ${sdDepth(lv).toFixed(2)} 份，按 ${res.legs[b].shares.toFixed(2)} 份买，差 ${short.toFixed(2)} 份没覆盖（命中这桶不到保本）`); } });
  }
  res.newTotal = Object.values(res.legs).reduce((a, l) => a + l.cost, 0)
    + Object.values(res.noLegs).reduce((a, l) => a + l.cost, 0);
  res.total = sunk + res.newTotal;
  res.noPay = noPay;
  res.payoff = b => sdHeld(st, b) + (res.legs[b] ? res.legs[b].shares : 0) + noPay(b) - res.total;
  Object.entries(res.noLegs).forEach(([b, l]) => {
    l.avg = l.shares > 0 ? l.cost / l.shares : null;
    const book = ((day.market || {}).book || []).find(r => r.bucket === b) || {};
    if(st.mode === "taker"){
      if(l.shares > 0 && l.cost < 1 - 1e-9) res.warn.push(`${b} NO：吃单金额 ${l.cost.toFixed(2)} U 低于交易所最小单 1 U`);
    } else if(book.min_order_size && l.shares < book.min_order_size){
      res.warn.push(`${b} NO：新买 ${l.shares.toFixed(2)} 份低于交易所最小单 ${book.min_order_size} 份`);
    }
  });
  Object.entries(res.legs).forEach(([b, l]) => {
    l.avg = l.shares > 0 ? l.cost / l.shares : null;
    const book = ((day.market || {}).book || []).find(r => r.bucket === b) || {};
    if(st.mode === "taker"){
      if(l.shares > 0 && l.cost < 1 - 1e-9) res.warn.push(`${b}：吃单金额 ${l.cost.toFixed(2)} U 低于交易所最小单 1 U`);
    } else if(l.shares > 0 && book.min_order_size && l.shares < book.min_order_size){
      res.warn.push(`${b}：新买 ${l.shares.toFixed(2)} 份低于交易所最小单 ${book.min_order_size} 份`);
    }
    // A directional book is meant to lose on some rungs; only the
    // break-even goal reads a losing hit as something to flag.
    // What a hit pays counts the other rungs' NO too (user 2026-10-18 「篮子保本
    // 计算逻辑有误」: the line named the YES shares alone against the spend).
    if(st.goal === "breakeven" && l.fixed && res.payoff(b) < F - 1e-9){
      const yes = sdHeld(st, b) + l.shares, no = noPay(b);
      res.warn.push(`${b}：命中赔付 ${(yes + no).toFixed(2)} 份（YES ${yes.toFixed(2)}${no > 0 ? ` + 其他桶 NO ${no.toFixed(2)}` : ""}）< 总花费 ${res.total.toFixed(2)} + 地板 ${F}，命中这桶${res.payoff(b) < 0 ? `亏 ${(-res.payoff(b)).toFixed(2)} U` : "不到地板"}`);
    }
  });
  return res;
}
// Polymarket-style ladder (user 2026-10-09「篮子计算器：改为pm市场盘口直观的」):
// one row per rung, warmest on top -- the market's chance (normalised mid)
// with its change since about a day ago, the model's own number beneath it,
// "Buy Yes" at the YES best ask and "Buy No" at 1 − the YES best bid, the
// account's holdings as a chip.  A click on Buy Yes / Buy No picks that leg
// and opens its amount field; everything is priced by sdSolve, unchanged.
const sdCents = v => v == null || !isFinite(v) ? "--" : `${(Math.round(v * 1000) / 10).toString()}¢`;
function sdDeadBuckets(day){
  const dead = new Set();
  if(!day) return dead;
  const stages = day.stages || {};
  [day.head_stage, "P1"].forEach(st => {
    const ex = st && stages[st] && stages[st].brief && stages[st].brief.excluded;
    if(Array.isArray(ex)) ex.forEach(b => dead.add(String(b)));
  });
  const hiObs = Number(day.running_high_c);
  if(day.running_high_c != null && isFinite(hiObs)){
    (day.axis || []).forEach(r => {
      if(r && r.hi_c != null && isFinite(Number(r.hi_c)) && hiObs >= Number(r.hi_c) - 1e-9){
        dead.add(String(r.bucket));
      }
    });
  }
  return dead;
}
function sdPmLadder(day, st, res, key){
  const m = day.market || {}, q = m.vector || {};
  const head = (day.stages || {})[day.head_stage] || {}, p = head.vector || {};
  const book = {}; (m.book || []).forEach(r => book[r.bucket] = r);
  const deadSet = sdDeadBuckets(day);
  // The chance's arrow: against the market reference about 24 h earlier,
  // else the day's first snapshot (the board keeps the day's trend only).
  const trend = m.trend || [], latestAt = Date.parse(m.observed_at_utc || "");
  let ref = null;
  if(trend.length && isFinite(latestAt)){
    const target = latestAt - 24 * 3600e3;
    ref = trend.filter(t => Date.parse(t.at_utc) <= target).pop() || trend[0];
    if(ref && Date.parse(ref.at_utc) >= latestAt - 60e3) ref = null;
  }
  const refAgo = ref ? Math.round((latestAt - Date.parse(ref.at_utc)) / 3600e3) : null;
  // A holding chip opens that leg in the ticket's Sell tab.
  const chip = (b, side, shares, avg) => shares > 0 ? `<button type="button" class="sd-pm-chip ${side === "YES" ? "yes" : "no"}" data-sd-sellpick="${sdEsc(key)}" data-b="${sdEsc(b)}" data-side="${side}" title="在右侧 Sell 页卖出这部分持仓">${side === "YES" ? "Yes" : "No"} ${sdN(shares, shares % 1 ? 2 : 0)}${avg != null ? " · " + sdCents(avg) : ""}</button>` : "";
  const allAxis = (day.axis || []).slice().reverse();
  const isCore = r => {
    const b = r.bucket;
    if(deadSet.has(b)) return false;
    if(st.sel[b] || (st.selNo || {})[b] || sdHeld(st, b) > 0 || sdHeldNo(st, b) > 0) return true;
    const rawY = st.amt[b], rawN = (st.amtNo || {})[b];
    if((rawY !== "" && rawY != null) || (rawN !== "" && rawN != null)) return true;
    return (q[b] != null && q[b] >= 0.01) || (p[b] != null && p[b] >= 0.01);
  };
  let coreAxis = allAxis.filter(isCore);
  if(!coreAxis.length) coreAxis = allAxis.filter(r => !deadSet.has(r.bucket));
  if(!coreAxis.length) coreAxis = allAxis;
  const shownAxis = st.showAllBuckets ? allAxis : coreAxis;
  const coreSet = new Set(coreAxis.map(r => r.bucket));
  const deadHidden = allAxis.filter(r => deadSet.has(r.bucket) && !coreSet.has(r.bucket)).length;
  const tailHidden = allAxis.length - coreAxis.length - deadHidden;
  const hiddenCount = allAxis.length - coreAxis.length;
  const rows = shownAxis.map(r => {
    const b = r.bucket, bk = book[b] || {};
    const yesAsk = bk.best_ask, noAsk = bk.best_bid != null ? 1 - bk.best_bid : null;
    const onY = !!st.sel[b], onN = !!(st.selNo || {})[b];
    const leg = res && res.ok ? res.legs[b] : null, noLeg = res && res.ok ? (res.noLegs || {})[b] : null;
    const chance = q[b], d = ref && chance != null && ref.vector[b] != null ? chance - ref.vector[b] : null;
    const arrow = d == null || Math.abs(d) < 0.005 ? "" : `<span class="${d > 0 ? "up" : "down"} sd-pm-chg" title="对 ${refAgo} 小时前的市场归一中价">${d > 0 ? "▲" : "▼"}${Math.round(Math.abs(d) * 100)}%</span>`;
    const isDead = deadSet.has(b);
    const profit = !isDead && res && res.ok ? res.payoff(b) : null;
    const legNote = (l, side) => {
      const tag = `<span class="sd-pm-tag ${side === "YES" ? "yes" : "no"}">${side === "YES" ? "Yes" : "No"}</span>`;
      if(l && l.shares > 0) return `<div title="含费均价；命中时每份赔 1">${tag} ${sdN(l.shares, 2)} 份 · ${sdCents(l.avg)}${!l.fixed ? `（需 ${sdN(l.cost, 2)} U）` : ""}</div>`;
      if(side === "YES" && onY && st.goal === "breakeven"){
        return l && !l.fixed && sdHeld(st, b) > 0
          ? `<div class="up">${tag} 已有持仓已满足保本</div>`
          : `<div class="muted">${tag} 空＝自动补到地板</div>`;
      }
      return "";
    };
    // 已投入 (user 2026-10-09「篮子计算器里增加各桶目前实际投入金额」): what
    // the shares held on this rung cost, per side -- the account's average
    // price (data API) times the shares, the same money the summary's 持仓已花 sums.
    // Under the holding chips, not a column of its own: a column pushed the
    // ticket off the ladder's right (user 2026-10-09「买卖按钮被挤到下方一排了」).
    const inv = side => {
      const sh = side === "YES" ? sdHeld(st, b) : sdHeldNo(st, b);
      if(!(sh > 0)) return null;
      const avg = (side === "YES" ? (st.heldAvg || {}) : (st.heldAvgNo || {}))[b];
      return avg != null ? `<b>${sdN(sh * avg, 2)}</b> U` : "均价未知";
    };
    const invY = inv("YES"), invN = inv("NO");
    const invested = invY && invN ? `Yes ${invY} · No ${invN}` : invY || invN;
    return `<tr class="sd-pm-row${onY ? " sd-pm-y" : ""}${onN ? " sd-pm-n" : ""}${isDead ? " sd-pm-dead" : ""}" data-b="${sdEsc(b)}">
      <td class="sd-pm-b"><b>${sdEsc(b)}</b><div>${chip(b, "YES", sdHeld(st, b), (st.heldAvg || {})[b])}${chip(b, "NO", sdHeldNo(st, b), (st.heldAvgNo || {})[b])}</div>${invested ? `<div class="sd-pm-inv mono" title="这一桶持仓的实际投入＝持有份数 × 账户均价（公开接口）">已投入 ${invested}</div>` : ""}</td>
      <td class="sd-pm-c"><span class="sd-pm-pct${chance != null && chance < 0.01 ? " faint" : ""}">${chance == null ? "—" : chance < 0.01 ? "&lt;1%" : Math.round(chance * 100) + "%"}</span>${arrow}<div class="muted sd-sub" title="当日口径 ${sdEsc(day.head_stage)} 的模型概率">模型 ${p[b] == null ? "—" : p[b] < 0.01 ? "&lt;1%" : Math.round(p[b] * 100) + "%"}</div></td>
      <td><button type="button" class="sd-pm-btn yes${onY ? " on" : ""}" data-sd-pick="${sdEsc(key)}" data-b="${sdEsc(b)}" data-side="YES"${yesAsk == null && !onY ? " disabled" : ""} title="YES 卖一；点选这一腿">Buy Yes ${sdCents(yesAsk)}</button></td>
      <td><button type="button" class="sd-pm-btn no${onN ? " on" : ""}" data-sd-pick="${sdEsc(key)}" data-b="${sdEsc(b)}" data-side="NO"${noAsk == null && !onN ? " disabled" : ""} title="NO 卖一＝1 − YES 买一；点选这一腿">Buy No ${sdCents(noAsk)}</button></td>
      <td class="sd-pm-amt sel"><input autocomplete="off" class="sd-in y" type="number" step="0.5" min="0" placeholder="Yes 金额 U" data-sd-amt="${sdEsc(key)}" data-b="${sdEsc(b)}" value="${sdEsc(st.amt[b] == null ? "" : st.amt[b])}"><input autocomplete="off" class="sd-in n" type="number" step="0.5" min="0" placeholder="No 金额 U" data-sd-amt-no="${sdEsc(key)}" data-b="${sdEsc(b)}" value="${sdEsc((st.amtNo || {})[b] == null ? "" : st.amtNo[b])}"></td>
      <td class="sd-pm-note sel mono">${legNote(leg, "YES")}${legNote(noLeg, "NO")}</td>
      <td class="sd-pm-pl mono ${profit == null ? "" : profit >= 0 ? "up" : "down"}">${isDead ? `<span class="muted" title="低于今日已报最高温硬下界，已归零，不计入收益">已归零</span>` : (profit == null ? "" : `<span class="muted">命中</span> <b>${sdSg(profit, 2)}</b> U`)}</td></tr>`;
  }).join("");
  // The amount and shares columns exist only while some leg is picked:
  // unpicked, the ladder is just rung | chance | Yes | No | payoff.  Yes and
  // No share them, stacked, so picking both sides does not widen the table.
  const anySel = shownAxis.some(r => st.sel[r.bucket] || (st.selNo || {})[r.bucket]);
  const hideBits = [];
  if(deadHidden) hideBits.push(`${deadHidden} 死桶`);
  if(tailHidden) hideBits.push(`${tailHidden} 远尾(<1%)`);
  const foldBar = hiddenCount > 0
    ? `<div class="sd-pm-fold muted sd-sub">${st.showAllBuckets
        ? `已展开全部 ${allAxis.length} 桶`
        : `仅看核心 ${coreAxis.length} 桶（已隐 ${hideBits.join(" · ")}）`} <button type="button" class="sd-btn sd-pm-fold-btn" data-sd-allbkts="${sdEsc(key)}">${st.showAllBuckets ? `收起仅看核心 ${coreAxis.length} 桶` : `展开全部 ${allAxis.length} 桶`}</button></div>`
    : "";
  // The ladder carries no caption (user 2026-10-10「去掉这些说明性文案」).
  return `<div class="scroll"><table class="sd-tab sd-calc sd-pm${anySel ? " has-sel" : ""}"><tbody>${rows}</tbody></table></div>${foldBar}`;
}
// PM-style trade ticket (user 2026-10-09「没有卖出」「和市场盘口一样这种」): Buy | Sell
// on the right of the ladder.  Buy edits the focused leg of the basket (the
// ladder's amount fields hold the same numbers) above the basket's payoff;
// Sell takes one held leg out as a limit FOK against the bids -- the control
// server re-reads the exchange's own position and the book, quotes the exact
// share count, and only then is the sale confirmed and sent.
function sdBidLevels(day, b, side){
  const book = ((day.market || {}).book || []).find(r => r.bucket === b) || {};
  // A NO sale is matched against YES asks: NO bids are those mirrored.
  const lv = side === "YES" ? (book.bid_levels || [])
    : (book.ask_levels || []).map(([p, q]) => [Math.round((1 - p) * 1e6) / 1e6, q]);
  return lv.filter(l => l[0] > 0 && l[0] < 1 && l[1] > 0).sort((x, y) => y[0] - x[0]);
}
function sdSellWalk(levels, shares, rate){
  let left = shares, gross = 0, fee = 0;
  for(const [p, q] of levels){
    const take = Math.min(left, q);
    gross += take * p; fee += take * rate * p * (1 - p); left -= take;
    if(left <= 1e-9) return {gross, fee, net: gross - fee, floor: p, avg: gross / shares};
  }
  return null;
}
function sdHeldLegs(day, st){
  const out = [];
  (day.axis || []).slice().reverse().forEach(r => {
    if(sdHeld(st, r.bucket) > 0) out.push([r.bucket, "YES", sdHeld(st, r.bucket)]);
    if(sdHeldNo(st, r.bucket) > 0) out.push([r.bucket, "NO", sdHeldNo(st, r.bucket)]);
  });
  return out;
}
function sdBuyFocus(day, st){
  const f = st.focus;
  if(f && (f.side === "YES" ? st.sel[f.b] : (st.selNo || {})[f.b])) return f;
  const r = (day.axis || []).slice().reverse().find(r => st.sel[r.bucket] || (st.selNo || {})[r.bucket]);
  return r ? {b: r.bucket, side: st.sel[r.bucket] ? "YES" : "NO"} : null;
}
function sdMinMakerAmount(day, b, side, st){
  const book = ((day.market || {}).book || []).find(r => r.bucket === b) || {};
  const minShares = Number(book.min_order_size);
  if(!isFinite(minShares) || minShares <= 0) return null;
  const lv = side === "YES" ? sdLevels(day, b, {...st, mode: "maker"}) : sdLevelsNo(day, b, {...st, mode: "maker"});
  if(!lv.length) return null;
  const p = lv[0][0];
  let usdc = Math.ceil(minShares * p * 100 - 1e-9) / 100;
  if(Math.floor((usdc / p) * 100 + 1e-6) / 100 < minShares) usdc = Math.round((usdc + 0.01) * 100) / 100;
  return {minShares, price: p, usdc};
}
function sdTicket(day, st, res, key, buyBody){
  const bk = b => ((day.market || {}).book || []).find(r => r.bucket === b) || {};
  const word = s => s === "YES" ? "Yes" : "No";
  const head = (b, s) => `<b>${sdEsc(b)}</b><span class="${s === "YES" ? "yes" : "no"}">${word(s)}</span>`;
  const sell = st.tab === "sell", K = sdEsc(key), none = `<div class="sd-tk-field" data-tk="none"></div>`;
  const modeTxt = sell ? (st.sellMode === "maker" ? "卖一−1 · 5s" : "吃单 FOK") : (st.mode === "taker" ? "吃单 FAK" : "买一＋1 · 5s");
  const topBar = h => `<div class="sd-tk-bar"><div class="sd-tk-h">${h}</div><div class="sd-tk-tabs"><button type="button" data-sd-ttab="${K}" data-v="buy" class="${sell ? "" : "on"}">Buy</button><button type="button" data-sd-ttab="${K}" data-v="sell" class="${sell ? "on" : ""}">Sell</button></div><span class="muted sd-tk-mode">${modeTxt}</span></div>`;
  if(!sell){
    const f = sdBuyFocus(day, st);
    if(!f) return {top: topBar(`<span class="muted">点左侧选桶</span>`), field: none, body: buyBody};
    const b = f.b, k = bk(b), yes = f.side === "YES", B = sdEsc(b);
    const yesAsk = k.best_ask, noAsk = k.best_bid != null ? 1 - k.best_bid : null;
    const leg = res && res.ok ? (yes ? res.legs[b] : (res.noLegs || {})[b]) : null;
    const amt = yes ? st.amt[b] : (st.amtNo || {})[b], held = yes ? sdHeld(st, b) : sdHeldNo(st, b);
    const top = `${topBar(head(b, f.side))}
      <div class="sd-tk-sides"><button type="button" class="sd-tk-side yes${yes ? " on" : ""}" data-sd-tside="${K}" data-b="${B}" data-side="YES"${yesAsk == null ? " disabled" : ""} title="YES 卖一">Yes ${sdCents(yesAsk)}</button><button type="button" class="sd-tk-side no${yes ? "" : " on"}" data-sd-tside="${K}" data-b="${B}" data-side="NO"${noAsk == null ? " disabled" : ""} title="NO 卖一＝1 − YES 买一">No ${sdCents(noAsk)}</button></div>`;
    // The payout stands out (user 2026-10-15「命中可得 102.19 U，突出这个数字」).
    const lab = `<span class="muted sd-sub">${leg && leg.shares > 0 ? `≈ ${sdN(leg.shares, 2)} 份 · 均价 ${sdCents(leg.avg)}` : "金额 USDC"}${held > 0 ? ` · 持 ${sdN(held, 2)}` : ""}</span>${
      leg && leg.shares > 0 ? `<span class="sd-win">命中可得 <b>${sdN(leg.shares, 2)}</b> U</span>` : ""}`;
    const field = `<div class="sd-tk-field" data-tk="buy|${B}|${f.side}"><div class="sd-tk-lab">${lab}</div><span class="sd-tk-num"><input autocomplete="off" class="sd-tk-in" type="number" step="0.5" min="0" placeholder="0" ${yes ? "data-sd-amt" : "data-sd-amt-no"}="${K}" data-b="${B}" value="${sdEsc(amt == null ? "" : amt)}"><span class="muted">U</span></span></div>`;
    const quick = `<div class="sd-tk-quick">${[1, 5, 10, 100].map(v => `<button type="button" data-sd-qadd="${K}" data-b="${B}" data-side="${f.side}" data-v="${v}">+${v}</button>`).join("")}</div>`;
    const minMk = st.mode === "maker" ? sdMinMakerAmount(day, b, f.side, st) : null;
    const minMkInline = minMk ? `<button type="button" class="sd-btn sd-btn-main sd-tk-minmk" data-sd-minmaker="${K}" data-b="${B}" data-side="${f.side}"${SD.ordering ? " disabled" : ""} title="一键按交易所最小份数挂单买入">⚡ 最小 ${sdN(minMk.minShares, 0)}份·${sdN(minMk.usdc, 2)}U</button>` : "";
    // 挂单: the leg's highest price (user 2026-11-06 「每腿填上限价」; 2026-12-10 「自动重挂，永远是买一+1，但是不能超过设定的最高价；空着按盘口买一开始计算，不锁死在开始挂价」).
    const capNow = (st.caps || {})[`${b}|${f.side}`], startAt = leg && leg.levels && leg.levels[0] ? leg.levels[0][0] : (minMk ? minMk.price : null);
    const cap = st.mode !== "maker" ? "" : `<div class="sd-tk-cap"><div class="sd-tk-cap-row"><label><b>最高价</b> <input autocomplete="off" class="sd-in" type="number" step="0.1" min="0.1" max="99.9" data-sd-cap="${K}" data-b="${B}" data-side="${f.side}" value="${sdEsc(capNow == null ? "" : capNow)}" placeholder="不限"> ¢</label>${minMkInline}</div>
      <span class="muted sd-sub" title="先挂在买一＋1；每 5 秒按盘口自动重挂（不吃卖一），不超过最高价；留空不设上限">买一＋1${startAt == null ? "" : `（现 ${sdCents(startAt)}）`} · 5s 跟盘不吃卖一 · 空=不限</span></div>`;
    return {top, field, body: quick + cap + buyBody};
  }
  if(!st.heldAt) return {top: topBar(`<span class="muted">先读持仓</span>`), field: none,
    body: `<div class="sd-ev"><button type="button" class="sd-btn" data-sd-hold="${K}"${SD.holding ? " disabled" : ""}>👛 读取账户持仓</button></div>`};
  const legs = sdHeldLegs(day, st);
  if(!legs.length) return {top: topBar(`<span class="muted">暂无持仓</span>`), field: none,
    body: `<div class="muted sd-ev">当日暂无可卖份额（${sdLocal(st.heldAt, true)}）。</div>`};
  const [b, side, held] = legs.find(([lb, ls]) => lb === st.sellB && ls === st.sellSide) || legs[0];
  st.sellB = b; st.sellSide = side;
  const k = bk(b), yes = side === "YES", B = sdEsc(b);
  const yesBid = k.best_bid, noBid = k.best_ask != null ? 1 - k.best_ask : null;
  const pick = legs.length > 1 ? `<select class="sd-tk-pick" data-sd-sellb="${K}" title="换一条持仓">${legs.map(([lb, ls, lh]) => `<option value="${sdEsc(lb)}|${ls}"${lb === b && ls === side ? " selected" : ""}>${sdEsc(lb)} ${word(ls)} · ${sdN(lh, 2)}份</option>`).join("")}</select>` : head(b, side);
  const top = `${topBar(pick)}
    <div class="sd-tk-sides"><button type="button" class="sd-tk-side yes${yes ? " on" : ""}" data-sd-sside="${K}" data-b="${B}" data-side="YES"${sdHeld(st, b) > 0 ? "" : " disabled"} title="YES 买一（持有 ${sdN(sdHeld(st, b), 2)} 份）">Yes ${sdCents(yesBid)}</button><button type="button" class="sd-tk-side no${yes ? "" : " on"}" data-sd-sside="${K}" data-b="${B}" data-side="NO"${sdHeldNo(st, b) > 0 ? "" : " disabled"} title="NO 买一＝1 − YES 卖一（持有 ${sdN(sdHeldNo(st, b), 2)} 份）">No ${sdCents(noBid)}</button></div>`;
  const avgCost = (yes ? (st.heldAvg || {}) : (st.heldAvgNo || {}))[b];
  const raw = st.sellShares, want = raw === "" || raw == null ? null : Math.floor(Number(raw) * 100 + 1e-6) / 100;
  const lab = `<b>Shares</b><span class="muted sd-sub">持有 ${sdN(held, 2)} 份${avgCost != null ? ` · 均价 ${sdCents(avgCost)}` : ""}</span>`;
  const field = `<div class="sd-tk-field" data-tk="sell|${B}|${side}"><div class="sd-tk-lab">${lab}</div><span class="sd-tk-num"><input autocomplete="off" class="sd-tk-in" type="number" step="1" min="0" placeholder="0" data-sd-sshares="${K}" value="${sdEsc(raw == null ? "" : raw)}"><span class="muted">份</span></span></div>`;
  const quick = `<div class="sd-tk-quick">${[[25, "25%"], [50, "50%"], [100, "Max"]].map(([v, t]) => `<button type="button" data-sd-spct="${K}" data-v="${v}">${t}</button>`).join("")}</div>`;
  // 吃单 or 挂单 for a sale too (user 2026-11-06 「买卖都加挂单」).
  const maker = st.sellMode === "maker";
  const smode = `<div class="sd-tk-quick sd-tk-smode">${[["taker", "吃单"], ["maker", "挂单"]].map(([v, t]) => `<button type="button" data-sd-smode="${K}" data-v="${v}" class="${(maker ? "maker" : "taker") === v ? "on" : ""}">${t}</button>`).join("")}</div>`;
  // Selling is always a take: the taker fee, the typed rate when the
  // calculator is on taker pricing.
  const rate = st.mode === "taker" && st.fee != null ? Number(st.fee) || 0 : (SD.data.taker_fee_rate || 0);
  const lv = sdBidLevels(day, b, side), minSize = k.min_order_size;
  let est = "", why = "", ok = false;
  if(maker){
    const ask = yes ? k.best_ask : (k.best_bid != null ? 1 - k.best_bid : null), bid = lv.length ? lv[0][0] : null;
    let at = ask == null ? null : Math.round((ask - 0.01) * 1000) / 1000;
    if(at != null && bid != null && at <= bid + 1e-9) at = Math.round((bid + 0.01) * 1000) / 1000;
    const floorTyped = st.sellFloor === "" || st.sellFloor == null ? null : Number(st.sellFloor) / 100;
    const floor = floorTyped != null && isFinite(floorTyped) ? floorTyped : null;
    const start = at == null ? floor : (floor == null ? at : Math.max(at, floor));
    const capField = `<div class="sd-tk-cap"><label><b>最低价</b> <input autocomplete="off" class="sd-in" type="number" step="0.1" min="0.1" max="99.9" data-sd-sfloor="${K}" value="${sdEsc(st.sellFloor == null ? "" : st.sellFloor)}" placeholder="不限"> ¢</label>
      <span class="muted sd-sub" title="先挂在卖一−1；每 5 秒按盘口自动重挂（不吃买一），不低于最低价；留空不设下限">卖一−1${at == null ? "" : `（现 ${sdCents(at)}）`} · 5s 跟盘不吃买一 · 空=不限</span></div>`;
    if(want != null && isFinite(want) && want > 0){
      if(want > held + 1e-9) why = `超过持有 ${sdN(held, 2)} 份`;
      else if(minSize && want < minSize) why = `低于交易所最小单 ${minSize} 份`;
      else if(start == null) why = "这一边没有卖盘可参照，先填最低价";
      if(start != null) est = `<div class="sd-tk-est"><span>开始挂价</span><b>${sdCents(start)}</b><span>最低价</span><b>${floor == null ? "不限" : sdCents(floor)}</b><span>按挂价收回约</span><b class="up">${sdN(want * start, 2)} U</b>${avgCost != null ? `<span>对持仓均价</span><b class="${want * start - want * avgCost >= 0 ? "up" : "down"}">${sdSg(want * start - want * avgCost, 2)} U</b>` : ""}</div>`;
      ok = !why && start != null;
    }
    const mbtn = `<button type="button" class="sd-tk-go ${yes ? "yes" : "no"}" data-sd-sell="${K}"${ok && !SD.ordering ? "" : " disabled"}>确认挂单卖出 ${word(side)}${want > 0 ? ` · ${sdN(want, 2)} 份` : ""}</button>`;
    return {top, field, body: smode + quick + capField + est + (why ? `<div class="down sd-sub">${sdEsc(why)}</div>` : "") + mbtn
      + `<div class="muted sd-sub" title="点一次即挂出（不再弹确认框）；post-only 不吃买盘，控制服务每 5 秒查成交并按盘口重挂剩余份数，不进系统账本">单击直挂 · post-only 5s 跟盘卖出 · 不入账本</div>`};
  }
  if(want != null && isFinite(want) && want > 0){
    const w = sdSellWalk(lv, want, rate);
    if(want > held + 1e-9) why = `超过持有 ${sdN(held, 2)} 份`;
    else if(!w) why = `买盘深度不足：买盘合计只有 ${sdN(lv.reduce((a, l) => a + l[1], 0), 2)} 份`;
    if(w) est = `<div class="sd-tk-est"><span>均价 / 最低价</span><b>${sdCents(w.avg)} / ${sdCents(w.floor)}</b><span>收回（未扣费）</span><b>${sdN(w.gross, 2)} U</b><span>手续费约</span><b>${sdN(w.fee, 2)} U</b><span>到手约</span><b class="up">${sdN(w.net, 2)} U</b>${avgCost != null ? `<span>对持仓均价</span><b class="${w.net - want * avgCost >= 0 ? "up" : "down"}">${sdSg(w.net - want * avgCost, 2)} U</b>` : ""}</div>`;
    ok = !why && !!w;
  } else if(!lv.length) why = "这一边没有买盘";
  const btn = `<button type="button" class="sd-tk-go ${yes ? "yes" : "no"}" data-sd-sell="${K}"${ok && !SD.ordering ? "" : " disabled"}>确认卖出 ${word(side)}${want > 0 ? ` · ${sdN(want, 2)} 份` : ""}</button>`;
  return {top, field, body: smode + quick + est + (why ? `<div class="down sd-sub">${sdEsc(why)}</div>` : "") + btn
    + `<div class="muted sd-sub" title="限价 FOK 全成或零成；控制服务先向交易所核对持仓、按最新盘口重新报价后直接卖出，不进系统账本，成交后自动重读持仓">单击直卖 · 核对持仓后限价 FOK 吃买盘 · 不入账本</div>`};
}
