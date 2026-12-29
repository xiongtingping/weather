const SD_PICK_STATE = {INSUFFICIENT_HISTORY:"训练历史不足", NO_LADDER:"还没有梯子", PICK_BEYOND_SHOULDER:"超出肩部"};
function sdDetPick(P){
  if(!P) return "";
  if(P.state !== "READY") return `<b class="muted" title="保 F 倾斜选桶（未验证）">选桶 ${sdEsc(SD_PICK_STATE[P.state] || P.state)}</b>`;
  const name = P.offset > 0 ? "F+1" : P.offset < 0 ? "F−1" : "F";
  const probs = Object.entries(P.probabilities || {}).map(([k, v]) => `${k} ${sdPc(v, 0)}`).join(" · ");
  const tip = `保 F 倾斜选桶（宪章 267 补记七）：N(F, σ ${sdTempDiff(P.sigma_c, 2)}) 上 F 桶概率不动，按成员结构与轮次改动在两侧之间搬质量，取最可能一档。`
    + `\n三档：${probs}\nP(暖) ${sdPc(P.p_warm, 0)}（只看 F 位置 ${sdPc(P.p_warm_position, 0)}）`
    + `\n未验证：生产代码按挂牌时刻严格重放 09-22..10-14 命中 33.5% 对 F 33.3%，无增益；只显示，不接任何车道。`;
  return `<b class="sd-det-pick${P.offset ? " moved" : ""}" title="${sdEsc(tip)}">选桶 ${name} · ${sdEsc(P.bucket)} <span class="sd-sub">未验证</span></b>`;
}
// The F systems' newest runs so far, their median on the clock each run arrived.
// Which products a card's F reads and the shift each gets (charter 281 v3):
// in the production chain P0's regression reads the pure native global roster
// (7 products) plus the 4 native high-resolution regional models inside <= 36 h,
// each with L1 terrain + L2 station-shrunk bias (falling back to fleet bias on
// legacy receipts); elsewhere charter 267's listing-time F systems, raw.
function sdDetBasis(day, chain){
  const ngr = ((day.stages || {})["P0"] || {}).ngr || {}, G = (typeof D !== "undefined" && D.p0_ngr) || {};
  const hasLiveNgrF = ngr.f_c != null && isFinite(Number(ngr.f_c));
  const ded = hasLiveNgrF ? null : ((((day.deterministic || {}).f) || {}).dedicated || null);
  if(hasLiveNgrF) {
    const regMax = G.regional_max_hours != null ? G.regional_max_hours : 36;
    const useReg = ngr.det_regional_active != null
      ? !!ngr.det_regional_active
      : (ngr.hours_to_settlement != null ? ngr.hours_to_settlement <= regMax : (ngr.L != null && ngr.L <= 0));
    const fallbackList = useReg
      ? (G.all_det_products || [...(G.det_products || []), ...(G.regional_products || [])])
      : (G.det_products || []);
    const list = (ngr.det_scope_products && ngr.det_scope_products.length)
      ? ngr.det_scope_products
      : (fallbackList.length ? fallbackList : Object.keys(ngr.deterministic || {}));
    const active = (ngr.det_active_products && ngr.det_active_products.length)
      ? ngr.det_active_products
      : Object.keys(ngr.deterministic || {}).filter(p => list.includes(p));
    const systems = ((day.deterministic || {}).systems || []).filter(r => list.includes(r.product));
    const n = active.length || systems.length;
    const hasStationOffsets = !!(ngr.det_offsets && Object.keys(ngr.det_offsets).length);
    const isV3Plus = /^p0_ngr_v([3-9]|\d{2,})$/.test(String(ngr.rule || ""));
    return {
      ngr: true,
      v3: isV3Plus,
      dedicated: false,
      regionalActive: useReg,
      member: r => list.includes(r.product),
      bias: hasStationOffsets ? ngr.det_offsets : (G.bias || {}),
      l1: ngr.det_l1_terrain || {},
      l2: ngr.det_l2_bias || {},
      hasStationOffsets,
      count: n,
      label: n ? `F（${n} 家逆 MAE² 加权）` : "F（逆 MAE² 加权）",
    };
  }
  return {ngr: false, v3: false, dedicated: !!ded, regionalActive: false, member: r => !!r.in_f, bias: {}, l1: {}, l2: {}, hasStationOffsets: false, count: 0, label: ded ? "确定性中位" : "F 中位"};
}
function sdDetDedicatedEvents(day){
  const ngr = ((day.stages || {})["P0"] || {}).ngr || {};
  if(ngr.f_c != null && isFinite(Number(ngr.f_c))) return null;
  const T = day.deterministic || {}, F = T.f || {}, ded = F.dedicated || null;
  if(!ded || !ded.weights || !Object.keys(ded.weights).length) return null;
  const sys = T.systems || [];
  const hasSflux = sys.some(r => r.product === "GFS_SFLUX" && (r.runs || []).length);
  const useSflux = hasSflux && String(ded.gfs_source || "").includes("SFLUX");
  const weights = ded.weights || {}, biases = ded.biases_l2 || {};
  const radShift = Number(ded.rad_shift_c || 0);
  const picked = [];
  sys.forEach(r => {
    if(!(r.runs || []).length) return;
    let wKey = r.system_id, labelKey = r.product;
    if(r.product === "GFS_SFLUX") {
      if(!useSflux) return;
      wKey = "NOAA_GFS_025_NATIVE_POINT";
      labelKey = "GFS_SFLUX";
    } else if(r.product === "GFS" && useSflux) {
      return;
    }
    const w = Number(weights[wKey]);
    if(!(w > 0)) return;
    picked.push({r, wKey, labelKey, w, b: Number(biases[wKey] || 0)});
  });
  if(!picked.length) return null;
  const events = picked.flatMap(({r, wKey, labelKey, w, b}) =>
    (r.runs || []).map(([at, v, init]) => ({at, v: Number(v), init, p: labelKey, wKey, w, b}))
  ).sort((a, b) => String(a.at).localeCompare(String(b.at)));
  const latest = {};
  const out = [];
  events.forEach(e => {
    const prevRaw = latest[e.wKey] ? latest[e.wKey].raw : null;
    latest[e.wKey] = {raw: e.v, adj: e.v + e.b, w: e.w};
    const items = Object.values(latest);
    if(items.length < 2) { out.push({...e, prevRaw, val: null, prevVal: null}); return; }
    const wSum = items.reduce((s, x) => s + x.w, 0);
    const val = wSum > 0 ? items.reduce((s, x) => s + x.w * x.adj, 0) / wSum + radShift : null;
    const prevVal = out.length ? [...out].reverse().find(x => x.val != null)?.val ?? null : null;
    out.push({...e, prevRaw, val, prevVal});
  });
  return {events: out, radShift};
}
function sdDetMedian(day, basis){
  const dedRes = typeof sdDetDedicatedEvents === "function" ? sdDetDedicatedEvents(day) : null;
  if(dedRes) {
    const out = [];
    dedRes.events.forEach(e => {
      if(e.val == null) return;
      const prev = out.length ? out[out.length - 1][1] : null;
      out.push([e.at, e.val, prev != null && Math.round(prev) !== Math.round(e.val)
        ? `${sdLocal(e.at, true)} ${SD_DET_LABEL[e.p] || e.p} 新一轮到货 ${sdTemp(e.v, 1, day)}${e.prevRaw == null ? "（首轮）" : `（上一轮 ${sdTempV(e.prevRaw, 1, day)}）`}\n专属预报 ${sdTemp(prev, 0, day)}→${sdTemp(e.val, 0, day)} 桶` : null]);
    });
    return out;
  }
  basis = basis || {ngr: false, member: r => !!r.in_f, bias: {}, label: "F 中位"};
  const rows = ((day.deterministic || {}).systems || []).filter(r => basis.member(r) && (r.runs || []).length);
  const events = rows.flatMap(r => r.runs.map(([at, v]) => [at, r.product, v + (basis.bias[r.product] || 0)])).sort((a, b) => String(a[0]).localeCompare(String(b[0])));
  const latest = {}, out = [];
  events.forEach(([at, p, v]) => {
    const was = latest[p];
    latest[p] = v;
    const xs = Object.values(latest).sort((a, b) => a - b);
    if(xs.length < 2) return;
    const m = xs.length % 2 ? xs[(xs.length - 1) / 2] : (xs[xs.length / 2 - 1] + xs[xs.length / 2]) / 2;
    const prev = out.length ? out[out.length - 1][1] : null;
    // Only an arrival that moved the median into another bucket gets a dot.
    out.push([at, m, prev != null && Math.round(prev) !== Math.round(m)
      ? `${sdLocal(at, true)} ${SD_DET_LABEL[p] || p} 新一轮到货 ${sdTemp(v, 1, day)}${was == null ? "（首轮）" : `（上一轮 ${sdTempV(was, 1, day)}）`}\n中位 ${sdTemp(prev, 0, day)}→${sdTemp(m, 0, day)} 桶` : null]);
  });
  return out;
}
// 市场和下单 as one block, set apart from what is above it (user 2026-11-06 「"市场和下单"属于一个板块内容，要和上方的
// "WRF 最高温预报"板块做区分」): a framed box in the order tool's colour, opened by its own heading.
function sdMarketBox(inner){
  return `<section class="sd-market-box" hidden><div class="sd-market-h">市场和下单 <small>市场盘口与实盘下单器</small></div>${inner}</section>`;
}
// 模型 run 与权重 sits right under the chain (user 2026-11-06 「模型 run 与权重移动到"模型概率"下方」), and the
// TAF/METAR card under it, out of 旁证 (「模型 run 与权重移动到TAF 和 METAR 报文上方」).
// The cards as the relationships they stand in (user 2026-10-26 「把卡片改为逻辑清晰的
// 关系」): the production chain the lanes read -- the deterministic forecasts
// feed P0's regression, P0 is P1's root -- with what each step adds on its
// arrow; then the read-only estimates beside it, each set against P1.
// Demoted P1 (P0+MOS, p0_mos_bayes_*): read-only observation sidecar after
// production P1 moved to p0_seb_bayes_v11.
function sdLegacyMosP1(day){
  const M = day.legacy_mos_p1;
  if(!M) return "";
  const st = M.stats || {};
  const bel = sdBeliefOf(day), mk = ((day.market || {}).stats || {}).mean_c;
  const meanP = st.mean_bucket ? (M.vector || {})[st.mean_bucket] : null;
  const nx = (M.excluded || []).length;
  const hh2 = M.evidence_hour != null ? `${String(M.evidence_hour).padStart(2, "0")}:00` : "";
  const ml = sdMosModeLabel(M);
  const chips = [
    ml ? `模式 ${ml}` : "",
    hh2 ? `证据 ${hh2}` : "",
    M.delta_total_c != null ? `ΔT ${sdTempSg(M.delta_total_c, 2, day)}` : "",
    M.sky_forcing_c != null ? `天空强迫 ${sdTempSg(M.sky_forcing_c, 2, day)}` : "",
    M.forecast_tmax_c != null ? `F ${sdTemp(M.forecast_tmax_c, 1, day)}` : "",
    M.running_high_c != null ? `已报最高 ${sdTemp(M.running_high_c, 1, day)}` : "",
    nx ? `硬下界排除 ${nx} 档` : "",
  ].filter(Boolean).map(t => `<span class="sd-d0-part">${sdEsc(t)}</span>`).join("");
  const satInline = sdMosSatInline(M);
  const prodP1Ver = (((day.stages || {})["P1"] || {}).version) || (typeof curP1Ver === "function" ? curP1Ver() : "P1");
  const tip = `旧 P1（P0＋MOS · ${M.version || "p0_mos_bayes_v10"}）：已降级为只读观测对照，不作生产概率；生产 P1 由 ${prodP1Ver} 服务。决策于 ${sdLocal(M.decided_at_utc, true)}。`;
  const modeC = typeof sdContinuousModeC === "function" ? sdContinuousModeC(M) : null;
  return sdModelCard({
    title: "旧 P1（P0＋MOS）",
    tag: "只读 · 观测",
    color: SD_COL.LEGACY_P1,
    fresh: sdAgeSpan(M.decided_at_utc, "sd-age sd-bare"),
    value: modeC != null ? sdTemperature(modeC) : (st.mode ? sdEsc(st.mode) : sdTemperature(st.mean_c)),
    valueTip: tip,
    mode: st.mode,
    modeP: st.mode_p,
    modePDec: 1,
    modeLabel: "众数",
    cmp: [
      [`比 ${bel ? bel.stage : "口径"}`, bel && st.mean_c != null ? st.mean_c - bel.mean : null, "旧 P1（P0＋MOS）分布均值减当前生产口径均值"],
      ["比市场", mk == null || st.mean_c == null ? null : st.mean_c - mk, "旧 P1（P0＋MOS）分布均值减市场均值"],
    ],
    sub: [`<span title="分布均值${st.mean_bucket ? `（均值桶 ${sdEsc(st.mean_bucket)}${meanP != null ? " " + sdPc(meanP, 0) : ""}）` : ""}">均值 <b>${sdTemperature(st.mean_c)}</b></span>`, satInline].filter(Boolean).join(" · "),
    body: chips ? `<div class="sd-d0-parts">${chips}</div>` : "",
    foot: `已降级为只读观测（${sdEsc(M.version || "p0_mos_bayes_v10")}），不作生产概率；生产 P1 由 ${sdEsc(prodP1Ver)} 服务`,
  });
}

// Charter 285 (2026-11-19): legacy p1_joint_likelihood_* is retired from
// production probability authority and shown in 旁证 as a read-only observation
// and canonical hard-bound sidecar.
function sdLegacyP1(day){
  const L = day.legacy_p1;
  if(!L) return "";
  const st = L.stats || {}, F = L.features || {};
  const bel = sdBeliefOf(day), mk = ((day.market || {}).stats || {}).mean_c;
  const meanP = st.mean_bucket ? (L.vector || {})[st.mean_bucket] : null;
  const nx = (L.excluded || []).length;
  const chips = [
    L.running_high_c != null ? `已报最高 ${sdTemp(L.running_high_c, 1, day)}` : "",
    L.rise_probability != null ? `再升 ${sdPc(L.rise_probability, 0)}` : "",
    F.cloud_cover_fraction != null ? `云量 ${sdPc(F.cloud_cover_fraction, 0)}` : "",
    F.precipitation_present != null ? `降水 ${F.precipitation_present ? "有" : "无"}` : "",
    F.wind_speed_mps != null ? `风 ${sdN(F.wind_speed_mps, 1)} m/s` : "",
    F.dewpoint_depression_c != null ? `露点差 ${sdTempDiff(F.dewpoint_depression_c, 1, day)}` : "",
    F.remaining_hours != null ? `剩余 ${sdN(F.remaining_hours, 1)} h` : "",
    nx ? `硬下界排除 ${nx} 档` : "",
  ].filter(Boolean).map(t => `<span class="sd-d0-part">${sdEsc(t)}</span>`).join("");
  const tx = L.tx_shift;
  const txNote = tx ? ` · TX 修订${tx.state === "SERVED" ? "" : "影子"} ${sdTempSg(tx.delta_c, 2, day)}` : "";
  const tip = `宪章 285 已退役旧 P1（${L.version || "—"}）：不再作为生产概率服务或回退，仅保留 canonical 观测身份、硬下界与报文旁证。决策于 ${sdLocal(L.decided_at_utc, true)}。`;
  const modeC = typeof sdContinuousModeC === "function" ? sdContinuousModeC(L) : null;
  return sdModelCard({
    title: "旧 P1（已退役）",
    tag: "只读 · 观测旁证",
    color: SD_COL.LEGACY_P1,
    fresh: sdAgeSpan(L.decided_at_utc, "sd-age sd-bare"),
    value: modeC != null ? sdTemperature(modeC) : (st.mode ? sdEsc(st.mode) : sdTemperature(st.mean_c)),
    valueTip: tip,
    mode: st.mode,
    modeP: st.mode_p,
    modePDec: 1,
    modeLabel: "众数",
    cmp: [
      [`比 ${bel ? bel.stage : "口径"}`, bel && st.mean_c != null ? st.mean_c - bel.mean : null, "退役旧 P1 分布均值减当前生产口径均值"],
      ["比市场", mk == null || st.mean_c == null ? null : st.mean_c - mk, "退役旧 P1 分布均值减市场均值"],
    ],
    sub: `<span title="分布均值${st.mean_bucket ? `（均值桶 ${sdEsc(st.mean_bucket)}${meanP != null ? " " + sdPc(meanP, 0) : ""}）` : ""}">均值 <b>${sdTemperature(st.mean_c, day)}</b></span> · 已报最高 ${sdTemp(L.running_high_c, 1, day)} · 再升 ${sdPc(L.rise_probability, 0)}${txNote}`,
    body: chips ? `<div class="sd-d0-parts">${chips}</div>` : "",
    foot: `宪章 285 已退役（${sdEsc(L.version || "—")}），不作生产概率；保留硬下界与观测旁证`,
  });
}

function sdEnsembleCard(day){
  const p0 = (day.stages || {})["P0"];
  if(!p0) return {html: "", meta: null};
  const G = p0.ngr || {}, served = G.state === "SERVED", CT = G.centre_terms || {};
  const p0NgrRoot = (typeof D !== "undefined" && D && D.p0_ngr) || {};
  const hasSrvW = Boolean(G.ens_weights && typeof G.ens_weights === "object" && Object.keys(G.ens_weights).length);
  const NW = hasSrvW
    ? G.ens_weights
    : (typeof ngrFamilyWeights === "function"
      ? ngrFamilyWeights(p0NgrRoot.theta, Object.keys(G.family_moments || {}), p0NgrRoot.families, G.family_priors)
      : {});
  const allModels = (p0.models || []).slice();
  const wn3Mom = (G.family_moments || {}).GOOGLE_WN3;
  if(wn3Mom && !allModels.some(m => m.family === "GOOGLE_WN3" || m.system_id === "GOOGLE_WN3_0P05_STAT_MEAN")){
    const wn3Det = ((day.deterministic || {}).systems || []).find(r => r.product === "WN3_0P05" || r.system_id === "GOOGLE_WN3_0P05_STAT_MEAN") || null;
    const wn3Mu = Array.isArray(wn3Mom) ? wn3Mom[0] : (wn3Mom.mu != null ? wn3Mom.mu : wn3Mom.mean_c);
    const wn3Sd = Array.isArray(wn3Mom) ? wn3Mom[1] : wn3Mom.sd;
    const wn3RawMean = (G.deterministic || {}).WN3_0P05;
    allModels.push({
      system_id: "GOOGLE_WN3_0P05_STAT_MEAN", family: "GOOGLE_WN3", seated: true, dropped: false,
      run_init_utc: (G.deterministic_runs || {}).WN3_0P05 || (wn3Det && wn3Det.run_init_utc) || null,
      run_cycle: "hourly", lead_bucket: p0.lead_bucket || "—",
      calibrated_centre_c: wn3Mu != null && isFinite(Number(wn3Mu)) ? Number(wn3Mu) : null,
      raw: {members: 64, mean_c: wn3RawMean != null && isFinite(Number(wn3RawMean)) ? Number(wn3RawMean) : null, sd_c: wn3Sd != null && isFinite(Number(wn3Sd)) ? Number(wn3Sd) : null},
      weight: NW.GOOGLE_WN3 || 0,
    });
  }
  const activeModels = allModels.filter(m => !m.dropped);
  if(!activeModels.length) return {html: "", meta: null};
  const famN = {};
  activeModels.forEach(m => { if(m.family in NW) famN[m.family] = (famN[m.family] || 0) + 1; });
  const shownW = m => served ? (m.family in NW && NW[m.family] != null ? NW[m.family] / (famN[m.family] || 1) : null) : m.weight;
  const ordered = activeModels.slice().sort((a, b) => (shownW(b) || 0) - (shownW(a) || 0));
  const MR = p0.model_runs || {};
  const fdRepMap = (G.full_day_replaced_systems && typeof G.full_day_replaced_systems === "object") ? G.full_day_replaced_systems : {};
  const ensMaeMap = G.ens_mae || {}, ensSkillMap = G.ens_skill_mult || {};
  const ensFinMap = G.ens_final_centres || {}, ensV17Net = G.ens_v17_net_c || {}, ensB3aMap = G.ens_b3a_c || {}, ensS3bDed = G.ens_v17_s3b_deduct_c || {};
  const runHH = t => t ? String(t).slice(11, 13) + "Z" : "—";
  const famLbl = m => {
    const f = m.family || "";
    if(f === "GOOGLE_WN3" || m.system_id === "GOOGLE_WN3_0P05_STAT_MEAN") return "WeatherNext 3 集合";
    return (typeof NGR_FAM_LABEL !== "undefined" && NGR_FAM_LABEL[f]) || m.system_id || f;
  };
  const chips = ordered.map(m => {
    const isWn3 = m.family === "GOOGLE_WN3" || m.system_id === "GOOGLE_WN3_0P05_STAT_MEAN";
    const w = shownW(m), fam = m.family || "", raw = m.raw || {};
    const steps = ((MR[m.system_id] || {}).runs || []).filter(r => r.change_c != null);
    const chg = steps.length ? Number(steps[0].change_c) : null;
    const fdRep = fdRepMap[m.system_id] || null;
    const rawMean = raw.mean_c != null && isFinite(Number(raw.mean_c)) ? Number(raw.mean_c) : null;
    const baseCalC = m.calibrated_centre_c != null && isFinite(Number(m.calibrated_centre_c)) ? Number(m.calibrated_centre_c) : null;
    const calC = (served && ensFinMap[fam] != null && isFinite(Number(ensFinMap[fam]))) ? Number(ensFinMap[fam]) : baseCalC;
    const wxShift = Number(ensV17Net[fam] || 0) + Number(ensB3aMap[fam] || 0);
    const pr = (G.family_priors || {})[fam], maeV = ensMaeMap[fam], skM = ensSkillMap[fam];
    const tipParts = [
      `${m.system_id}（${fam}）`,
      `起报 ${m.run_init_utc ? String(m.run_init_utc).slice(5, 16).replace("T", " ") + "Z" : "—"}${fdRep ? ` · 全天替：${String(fdRep.from_init_utc || "").slice(5, 13)}Z → ${String(fdRep.to_init_utc || "").slice(5, 13)}Z` : ""}`,
      calC != null ? `最终入池中心 ${sdTemp(calC, 2, day)}${rawMean != null ? `（原值 ${sdTempV(rawMean, 1, day)}，总校准 ${sdTempSg(calC - rawMean, 2, day)}）` : ""}` : "",
      Math.abs(wxShift) > 1e-4 ? `└ 含天气相似核净移 ${sdTempSg(ensV17Net[fam] || 0, 2, day)}${Math.abs(Number(ensS3bDed[fam] || 0)) > 1e-4 ? `（已扣S3b重叠 ${sdTempDiff(ensS3bDed[fam], 2, day)}）` : ""}${Math.abs(Number(ensB3aMap[fam] || 0)) > 1e-4 ? ` ＋ B3a ${sdTempSg(ensB3aMap[fam], 2, day)}` : ""}` : (isWn3 && G.v17_whitebox ? "└ 5km高分保护（免粗网格天气核平移）" : ""),
      w != null ? `本站生效权重 ${(100 * w).toFixed(1)}%${pr != null ? `（先验 ${(100 * Number(pr)).toFixed(1)}% × exp(β)）` : ""}` : "",
      maeV != null ? `家族 MAE ${sdTempDiff(Number(maeV), 2, day)}${skM != null ? ` · 技能乘子 ${sdN(Number(skM), 2)}×` : ""}` : "",
    ].filter(Boolean).join("\n");
    const repTag = fdRep ? ` <span class="sd-ens-rep" title="${sdEsc(`午夜后截断轮次已回退为全天轮次 ${fdRep.to_init_utc || ""}`)}">替</span>` : "";
    const chgCls = chg == null ? "flat" : chg > 0.04 ? "up" : chg < -0.04 ? "down" : "flat";
    const chgTxt = chg == null ? "—" : (chg > 0 ? "↑" : chg < 0 ? "↓" : "") + sdTempDiffV(chg, 1, day);
    const wTxt = w != null ? `${(100 * w).toFixed(w >= 0.095 ? 0 : 1)}%` : "—";
    const isTop = w != null && w >= 0.15;
    return `<div class="sd-det${isWn3 ? " det-chip-wn3" : ""}${isTop ? " sd-det-set" : ""}" title="${sdEsc(tipParts)}"><div class="sd-det-h"><span>${sdEsc(famLbl(m))}${repTag}</span><span>${runHH(m.run_init_utc)}</span></div><b>${calC == null ? "—" : sdTempV(calC, 1, day)}</b><div class="sd-det-f"><span class="${chgCls}">${chgTxt}</span><span class="sd-det-wt">${wTxt}</span></div></div>`;
  }).join("");

  // Build weighted ensemble center trend & recent run arrivals from p0.model_runs
  const runEvents = ordered.flatMap(m => {
    const w = shownW(m) || 0;
    return ((MR[m.system_id] || {}).runs || [])
      .filter(r => r && r.first_used_utc && r.centre_c != null && isFinite(Number(r.centre_c)))
      .map(r => ({at: r.first_used_utc, init: r.init_utc, v: Number(r.centre_c), chg: r.change_c != null ? Number(r.change_c) : null, sid: m.system_id, name: famLbl(m), w}));
  }).sort((a, b) => String(a.at).localeCompare(String(b.at)));
  const latestMap = {}, trendPts = [], recRows = [];
  let prevMu = null;
  runEvents.forEach(e => {
    latestMap[e.sid] = {v: e.v, w: e.w};
    const items = Object.values(latestMap);
    const wSum = items.reduce((s, x) => s + x.w, 0);
    const mu = wSum > 0 ? items.reduce((s, x) => s + x.w * x.v, 0) / wSum : null;
    const dMu = mu != null && prevMu != null ? mu - prevMu : null;
    if(mu != null){
      trendPts.push([e.at, mu, null]);
      prevMu = mu;
    }
    recRows.push(`<tr title="${sdEsc(`${e.name} ${String(e.init || "").slice(5, 13).replace("T", " ")}Z 校准中心 ${sdTemp(e.v, 2, day)}`)}"><td>${sdLocal(e.at, true)}</td><td>${sdTemp(e.v, 1, day)} ${e.chg == null ? '<span class="flat">首轮</span>' : sdMvT(e.chg, day)}</td><td>${mu == null ? "—" : `<b>${sdTemp(mu, 2, day)}</b> ${sdMvT(dMu, day)}`}</td></tr>` + sdWhyRow(3, `原因：${e.name} ${e.init ? String(e.init).slice(11, 13) + "Z " : ""}入座`));
  });
  const ensVal = served && CT.ensemble_c != null ? Number(CT.ensemble_c) : (p0.model_center_c != null ? Number(p0.model_center_c) : null);
  const fScale2 = sdIsF(day) ? 3.24 : 1;
  const varU = sdIsF(day) ? "°F²" : "°C²";
  const ensVarInfo = (() => {
    const fms = G.family_moments || {};
    let wSum = 0, vIn = 0, vBtw = 0, muRef = ensVal;
    const parts = [];
    ordered.forEach(m => {
      const w = shownW(m), fm = fms[m.family];
      if(!(w > 0) || !fm) return;
      const mu = Array.isArray(fm) ? Number(fm[0]) : Number(fm.mu ?? fm.mean_c);
      const sd = Array.isArray(fm) ? Number(fm[1]) : Number(fm.sd);
      if(isFinite(mu) && isFinite(sd)){ wSum += w; parts.push({w, mu, sd}); }
    });
    if(!(wSum > 0)) return null;
    if(muRef == null) muRef = parts.reduce((s, x) => s + x.w * x.mu, 0) / wSum;
    parts.forEach(x => { const wn = x.w / wSum; vIn += wn * x.sd * x.sd; vBtw += wn * (x.mu - muRef) * (x.mu - muRef); });
    const vTot = vIn + vBtw;
    return {vTot, vIn, vBtw, sd: Math.sqrt(Math.max(0, vTot))};
  })();
  if(ensVal != null && p0.decided_at_utc && trendPts.length) trendPts.push([p0.decided_at_utc, ensVal, null]);
  const chart = trendPts.length >= 2
    ? sdTimeTempChart([{pts: trendPts, stroke: "#2563eb", width: 2, marks: trendPts, label: "集合中心"}], null, null, {day: day.event_date, ...sdAxisOpts(day)})
    : "";
  const trend = chart ? `<div class="sd-d0-trend">${chart}</div>` : "";
  const body2 = recRows.length
    ? sdFoldRecent("upstream-ens-recent", "最近 10 次集合变化", sdRecentTable(`${day.event_date}:ENS`, ["校准中心", "集合均值"], recRows.reverse()))
    : "";
  const mk = ((day.market || {}).stats || {}).mean_c;
  const p0Ref = G.mu_c != null ? Number(G.mu_c) : (p0.model_center_c != null ? Number(p0.model_center_c) : null);
  const mv = trendPts.length >= 2 ? trendPts[trendPts.length - 1][1] - trendPts[trendPts.length - 2][1] : null;
  const ensSharePct = served && CT.f_weight != null ? Math.round(100 * (1 - Number(CT.f_weight))) : null;
  const ensShare = ensSharePct != null ? ` · <b>占比 ${ensSharePct}%</b>` : "";
  const ensVarTxt = ensVarInfo
    ? ` · <b>方差</b> ${(ensVarInfo.vTot * fScale2).toFixed(2)}${varU} (σ ${sdTempDiff(ensVarInfo.sd, 2, day)})`
    : "";
  const ensVarTip = ensVarInfo
    ? `\n总方差 ${(ensVarInfo.vTot * fScale2).toFixed(3)}${varU} ＝ 族内 ${(ensVarInfo.vIn * fScale2).toFixed(3)} ＋ 族间分歧 ${(ensVarInfo.vBtw * fScale2).toFixed(3)}`
    : "";
  const repN = Object.keys(fdRepMap).length;
  const repPill = repN ? ` <span class="sd-ngr-guard warn" title="午夜后截断轮次已回退为完整 24h 全天轮次">全天替 ${repN} 家</span>` : "";
  const fresh = p0.decided_at_utc ? sdAgeSpan(p0.decided_at_utc, "sd-age sd-bare") + sdTrendBadge(mv, "集合加权中心最近一次变化") : "";
  const tip = `${ordered.length} 套全球原生集合按本站实际生效权重（family_priors × exp(β) 归一化）加权得到的集合中心 μ_E，与左侧确定性 F 共同输入 P0 分布回归${ensVarTip}`;
  const html = sdChainCard({
    title: "全球集合预报",
    tag: `进 P0 · ${ordered.length} 套集合`,
    color: "#2563eb",
    fresh,
    value: ensVal == null ? "—" : `μ<sub>E</sub> ${sdTemp(ensVal, 2, day)}`,
    valueTip: tip,
    cmp: [
      ["比 P0", ensVal == null || p0Ref == null ? null : ensVal - p0Ref, "集合中心 μ_E 减 P0 回归中心"],
      ["比市场", ensVal == null || mk == null ? null : ensVal - mk, "集合中心 μ_E 减市场均值"],
    ],
    sub: `<span title="${sdEsc(tip)}"><b>均值</b> ${ensVal == null ? "—" : sdTemp(ensVal, 2, day)}${ensVarTxt}${ensShare}</span>${repPill}`,
    trend,
    body: `<div class="sd-det-grid sd-ens-grid">${chips}</div>`
      + (typeof sdEnsHistory30dBlock === "function" ? sdEnsHistory30dBlock() : ""),
    body2,
  });
  return {html, meta: {mean: ensVal, varDisp: ensVarInfo ? (ensVarInfo.vTot * fScale2).toFixed(2) + varU : null, sdC: ensVarInfo ? ensVarInfo.sd : null, sharePct: ensSharePct}};
}

function sdChain(day){
  const p0Stage = (day.stages || {})["P0"] || {};
  const ngrObj = p0Stage.ngr || {};
  const ngrRuleLabel = ngrObj.rule || (typeof curP0Rule === "function" ? curP0Rule() : "P0");
  const det = sdDeterministic(day, true);
  const ensRes = sdEnsembleCard(day);
  const ens = ensRes.html || "";
  const ensMeta = ensRes.meta || null;
  const p = sdProbabilityCards(day, true);
  const reports = sdTafMetar(day);
  const modelsHtml = sdModels(day);
  const modelsInner = modelsHtml
    ? `<details class="sd-fold-recent" style="margin-top:8px;padding-top:8px;border-top:1px solid var(--line)" data-sd-fold="upstream-models-detail"><summary>模型明细（确定性预报 & 全球集合预报 · 各轮起报与权重）</summary><div class="sd-models-inner" style="margin-top:6px">${modelsHtml}</div></details>`
    : "";
  const hasFormula = Boolean(det && ens && p.P0);
  const fw = ngrObj.centre_terms && ngrObj.centre_terms.f_weight != null ? Number(ngrObj.centre_terms.f_weight) : null;
  const fPct = fw != null && isFinite(fw) ? Math.round(100 * fw) : null;
  const ePct = fPct != null ? (100 - fPct) : null;
  const ratioTxt = fPct != null ? `${fPct}%:${ePct}%` : "融合";
  const fScale2 = sdIsF(day) ? 3.24 : 1, varU = sdIsF(day) ? "°F²" : "°C²";
  const detMuTxt = ngrObj.f_c != null && isFinite(Number(ngrObj.f_c)) ? sdTemp(Number(ngrObj.f_c), 2, day) : "—";
  const detVarTxt = ngrObj.sd_det_c != null && isFinite(Number(ngrObj.sd_det_c)) ? `${(Number(ngrObj.sd_det_c) * Number(ngrObj.sd_det_c) * fScale2).toFixed(2)}${varU}` : null;
  const ensMuTxt = ensMeta && ensMeta.mean != null ? sdTemp(ensMeta.mean, 2, day) : "—";
  const ensVarTxt = ensMeta && ensMeta.varDisp ? ensMeta.varDisp : null;
  const p0VarTxt = ngrObj.sd_c != null && isFinite(Number(ngrObj.sd_c)) ? `${(Number(ngrObj.sd_c) * Number(ngrObj.sd_c) * fScale2).toFixed(2)}${varU}` : null;
  const bridgeHtml = hasFormula
    ? `<div class="sd-p0-bridge">
        <span class="sd-p0-bridge-tag">▲ P0 合成来源 ＝</span>
        <span class="sd-p0-bridge-part is-det"><b>确定性预报</b>${fPct != null ? ` <em class="sd-p0-pct">${fPct}%</em>` : ""} · 均值 ${detMuTxt}${detVarTxt ? ` · 方差 ${detVarTxt}` : ""}</span>
        <span class="sd-p0-bridge-plus">＋</span>
        <span class="sd-p0-bridge-part is-ens"><b>全球集合预报</b>${ePct != null ? ` <em class="sd-p0-pct">${ePct}%</em>` : ""} · 均值 ${ensMuTxt}${ensVarTxt ? ` · 方差 ${ensVarTxt}` : ""}</span>
        ${p0VarTxt ? `<span class="sd-p0-bridge-res muted">→ P0 回归方差 ${p0VarTxt}</span>` : ""}
      </div>`
    : "";
  const opPlus = `<div class="sd-eq-op" title="${sdEsc(fPct != null ? `确定性占 ${fPct}% ＋ 全球集合占 ${ePct}%` : "确定性与全球集合融合")}" aria-hidden="true"><span>＋</span><small>${ratioTxt}</small></div>`;
  const rowHtml = hasFormula
    ? `<div class="sd-p0-group">
        <div class="sd-chain sd-upstream-row sd-p0-hero-row">${p.P0}</div>
        ${bridgeHtml}
        <div class="sd-chain sd-upstream-row sd-p0-sources">${det}${opPlus}${ens}</div>
      </div>`
    : `<div class="sd-chain sd-upstream-row${(det || ens) ? "" : " sd-chain-1"}">${p.P0 || ""}${det || ""}${ens || ""}</div>`;
  return `<section class="sd-box sd-box-prob"><div class="sd-box-h">模型预测 <small>P0 ＝ 确定性预报${fPct != null ? ` (${fPct}%)` : ""} ＋ 全球原始成员集合${ePct != null ? ` (${ePct}%)` : ""}（${sdEsc(ngrRuleLabel)}，供给下方盘中更新）</small></div>
    ${rowHtml}
    ${modelsInner}</section>
    ${reports ? `<div class="sd-four sd-reports">${reports}</div>` : ""}`;
}

// History's same calendar day beside the estimates (user 2026-11-06 「温度卡片"旁证"增加历史同日平均和最高、
// 最低温卡片」): each earlier year's daily high on this month-day -- the mean as the number, the warmest and
// coldest year, P1 and the market against the mean, every year as a dot.  ERA5 reanalysis through
// Open-Meteo's archive (a grid cell, not the airport's report), read by station_day_board; enters no layer.
function sdClimatology(day){
  const C = day.climatology;
  if(!C || !C.n) return "";
  const ys = C.years || [], bel = sdBeliefOf(day), mk = ((day.market || {}).stats || {}).mean_c;
  const seen = day.role === "yesterday" && day.running_high_c != null ? day.running_high_c : null;
  const span = ys.length ? `${ys[0].year}–${ys[ys.length - 1].year}` : "";
  // The curve is the newest five years' same-day maximum (user 2026-11-06 「曲线改为最近5年的最高温」「同日」):
  // one point a year, its value on it; P1 and the market as level lines, the all-years mean dashed.
  // Ten years, not five (user 2026-11-06 「最近 5 年改为最近10年的曲线」).
  const last5 = ys.slice(-10);
  const lines = [...(bel ? [[bel.mean, SD_COL.P1, bel.stage]] : []), ...(mk != null ? [[mk, SD_COL.MKT, "市场"]] : []),
    [C.mean_c, "var(--muted)", `${C.n} 年平均`]];
  const vals = [...last5.map(y => y.high_c), ...lines.map(m => m[0])];
  const lo = Math.floor(Math.min(...vals) - 1), hi = Math.ceil(Math.max(...vals) + 1);
  const W = 260, H = 96, L = 26, R = 20, T = 14, B = 16;
  const x = i => L + (W - L - R) * (last5.length > 1 ? i / (last5.length - 1) : 0.5);
  const y = v => T + (H - T - B) * (hi - v) / Math.max(hi - lo, 1);
  const path = last5.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.high_c).toFixed(1)}`).join(" ");
  const svg = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;margin:4px 0">
    ${lines.map(([v, c, n]) => `<line x1="${L}" x2="${W - R}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}" stroke="${c}" stroke-width="${n.endsWith("平均") ? 1 : 1.6}"${n.endsWith("平均") ? ' stroke-dasharray="3 2"' : ""}><title>${sdEsc(`${n} ${sdTemp(v, 1, day)}`)}</title></line>`).join("")}
    <text x="2" y="${(y(hi) + 4).toFixed(1)}" font-size="9" fill="var(--muted)">${sdTempV(hi, 0, day)}°</text><text x="2" y="${(y(lo) + 3).toFixed(1)}" font-size="9" fill="var(--muted)">${sdTempV(lo, 0, day)}°</text>
    <path d="${path}" fill="none" stroke="#8b6f47" stroke-width="2"/>
    ${last5.map((p, i) => `<circle cx="${x(i).toFixed(1)}" cy="${y(p.high_c).toFixed(1)}" r="3.4" fill="#8b6f47"><title>${p.year} 年 ${C.month_day} 日最高 ${sdTemp(p.high_c, 1, day)}</title></circle>
      <text x="${x(i).toFixed(1)}" y="${(y(p.high_c) - 6).toFixed(1)}" font-size="10" font-weight="700" fill="#8b6f47" text-anchor="middle">${sdTempV(p.high_c, 0, day)}</text>
      <text x="${x(i).toFixed(1)}" y="${H - 3}" font-size="9" fill="var(--muted)" text-anchor="middle">${last5.length > 6 ? `'${String(p.year).slice(2)}` : p.year}</text>`).join("")}
  </svg>`;
  // The warmest year as the number (user 2026-11-06 「历史同日显示最高」); the mean and the coldest under it.
  // All three stand out, the warmest most (user 2026-11-06 「三个温度都要突出显示，其中突出最高」):
  // 平均 and 最低 as large numbers of their own, a size under the headline.
  const big = (label, v, note) => `<div class="sd-clim-stat"><span>${label}</span><b>${sdTemp(v, 1, day)}</b>${note ? `<small>${note}</small>` : ""}</div>`;
  const body = `<div class="sd-clim-rest" title="${sdEsc(`${span} 共 ${C.n} 年 ${C.month_day} 的日最高温`)}">${big("日最高温 · 平均", C.mean_c, `${C.n} 年`)}${big("日最高温 · 最低的一年", C.min_c, `${C.min_year} 年`)}</div>`;
  const metar = C.source_id === "IEM_METAR_AIRPORT";
  return sdModelCard({title: "历史同日", tag: metar ? "只读 · 机场实测" : "只读 · ERA5", color: "#8b6f47", dg: 1,
    value: sdTemp(C.max_c, 1, day), valueTip: `${span} 共 ${C.n} 年里 ${C.month_day} 最热的一年：${C.max_year} 年`,
    cmp: [[`${bel ? bel.stage : "信念"} 比历史最高`, bel ? bel.mean - C.max_c : null, "当前服务信念均值减历史同日最高"],
      ["市场比历史最高", mk == null ? null : mk - C.max_c, "市场均值减历史同日最高"],
      ...(seen != null ? [["实测比历史最高", seen - C.max_c, "这一天的已报最高减历史同日最高"]] : [])],
    // Every number here is a daily maximum (user 2026-11-06 「历史同日里的最低，不是最低温，是最高温的最低」).
    sub: `日最高温 · 最高的一年 ${C.max_year} 年 · ${C.month_day} · ${span} 共 ${C.n} 年`,
    trend: svg, body,
    foot: `三个数都是日最高温（不是日最低温）；${metar ? "机场报文（IEM 存档，例行报＋特殊报）当地日最高，与结算同类数据；报文少于 18 个小时的日子不计" : "ERA5 再分析（Open-Meteo 档案）格点日最高，不是机场报文（这个站没有机场报文历史）"}；曲线＝最近 ${last5.length} 年的同日最高温，虚线＝${C.n} 年平均，绿＝${bel ? bel.stage : "信念"}，粉＝市场`});
}
// best_match beside the other read-only estimates (user 2026-10-27 「这里增加一张：best_match卡」):
// Open-Meteo's own model pick, pulled every hour (best_match_hourly) -- the latest run's day
// maximum, against P1 and the market; the run one day earlier (the MOS's base) and the change;
// the hourly curve of both runs with the reports.  Enters no layer.
function sdBestMatch(day){
  const rows = ((day.hourly_sky || {}).rows) || [];
  const peak = k => { const v = rows.map(r => (r.forecast || {})[k]); return v.length && v.every(x => x != null) ? Math.max(...v) : null; };
  const now = peak("temp_c"), d1 = peak("temp_c_d1");
  const title = "best_match", tag = "只读 · Open-Meteo", color = "#e36209";
  if(now == null) return rows.length ? sdModelCard({title, tag, color, empty: "best_match 还没有"}) : "";
  const bel = sdBeliefOf(day), mk = ((day.market || {}).stats || {}).mean_c;
  const t0 = sdDayStartMs(day.event_date), at = h => new Date(t0 + h * 3600e3).toISOString();
  const fetched = (day.hourly_sky || {}).fetched_at_utc;
  const tz = ((typeof SD !== "undefined" && SD.data) || {}).timezone;
  const loc = t => t ? new Intl.DateTimeFormat("en-GB", {timeZone: tz || undefined, hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).format(new Date(t)) : "—";
  const lines = [
    {pts: rows.filter(r => (r.forecast || {}).temp_c != null).map(r => [at(r.hour), r.forecast.temp_c]), stroke: color, width: 2, label: "最新一轮"},
    {pts: rows.filter(r => (r.forecast || {}).temp_c_d1 != null).map(r => [at(r.hour), r.forecast.temp_c_d1]), stroke: color, dash: true, label: "提前 1 天"},
    {pts: rows.filter(r => r.obs && r.obs.temp_c != null).map(r => [at(r.hour), r.obs.temp_c]), stroke: SD_COL.METAR, width: 1.5, label: "报文实况"}];
  const trend = `<div class="sd-d0-trend">${sdTimeTempChart(lines, null, null, {day: day.event_date, ...sdAxisOpts(day)})}</div>`;
  const rev = d1 == null ? null : now - d1;
  return sdModelCard({title, tag, color, fresh: fetched ? sdAgeSpan(fetched, "sd-age sd-bare") : "",
    value: sdTemp(now, 1, day), valueTip: "Open-Meteo best_match 最新一轮逐小时预报的当天最高（整点最大值）",
    cmp: [[`比 ${bel ? bel.stage : "信念"}`, bel ? now - bel.mean : null, "best_match 最新减当前服务信念均值"], ["比市场", mk == null ? null : now - mk, "best_match 最新减市场均值"]],
    sub: `提前 1 天 ${sdTemp(d1, 1, day)}${rev == null ? "" : ` · 变化 ${sdTempDiffV(rev, 1, day)}`} · ${loc(fetched)} 拉取`,
    trend,
    foot: "Open-Meteo 自动选模型（不注明来源模型）；每小时拉一次；只读参考，不进任何层（生产 p0_mos_bayes_v10 与气温对照已切至 P0 中心 + 纯原生滚动日型）"});
}

// The deterministic card's last ten arrivals (user 2026-11-02 「"确定性预报"卡片也加上
// 最近10次的变化（隐藏前5次）」), newest first: the arriving run's day maximum
// against that model's run before, the F median (the systems in F) after it
// against the median before, and which model's run it was, as the cause.
function sdDetRecent(day, rows, basis){
  const dedRes = sdDetDedicatedEvents(day);
  if(dedRes) {
    const out = dedRes.events.map(e => {
      const dm = e.val != null && e.prevVal != null ? e.val - e.prevVal : null;
      return `<tr title="${sdEsc(`${SD_DET_LABEL[e.p] || e.p} ${String(e.init || "").slice(5, 16).replace("T", " ")}Z 起报，${sdLocal(e.at, true)}（当地）到货；无收缩偏置 ${sdTempSg(e.b, 2, day)}，权重 ${(e.w * 100).toFixed(1)}%，辐射 ${sdTempSg(dedRes.radShift, 2, day)}`)}"><td>${sdLocal(e.at, true)}</td>`
        + `<td>${sdTemp(e.v, 1, day)} ${e.prevRaw == null ? '<span class="flat">首轮</span>' : sdMvT(e.v - e.prevRaw, day)}</td>`
        + `<td>${e.val == null ? "—" : `<b>${sdTemp(e.val, 2, day)}</b> ${sdMvT(dm, day)}`}</td></tr>`
        + sdWhyRow(3, `原因：${SD_DET_LABEL[e.p] || e.p} ${e.init ? String(e.init).slice(11, 13) + "Z " : ""}到货`);
    });
    return sdRecentTable(`${day.event_date}:DET`, ["最高温", "专属预报"], out.reverse());
  }
  basis = basis || {ngr: false, member: r => !!r.in_f, bias: {}, label: "F 中位"};
  const events = rows.flatMap(r => (r.runs || []).map(([at, v, init]) => ({at, v, init, p: r.product, inF: basis.member(r)})))
    .sort((a, b) => String(a.at).localeCompare(String(b.at)));
  const last = {}, inF = {};
  let median = null;
  const out = events.map(e => {
    const was = last[e.p];
    last[e.p] = e.v;
    if(e.inF) inF[e.p] = e.v + (basis.bias[e.p] || 0);
    const xs = Object.values(inF).sort((a, b) => a - b);
    const m = xs.length < 2 ? null : xs.length % 2 ? xs[(xs.length - 1) / 2] : (xs[xs.length / 2 - 1] + xs[xs.length / 2]) / 2;
    const dm = m != null && median != null ? m - median : null;
    median = m == null ? median : m;
    return `<tr title="${sdEsc(`${e.p} ${String(e.init || "").slice(5, 16).replace("T", " ")}Z 起报，${sdLocal(e.at, true)}（当地）到货${e.inF ? (basis.dedicated ? "；参与合成" : "；进 F") : (basis.dedicated ? "；不参与合成" : "；不进 F")}`)}"><td>${sdLocal(e.at, true)}</td>`
      + `<td>${sdTemp(e.v, 1, day)} ${was == null ? '<span class="flat">首轮</span>' : sdMvT(e.v - was, day)}</td>`
      + `<td>${m == null ? "—" : `<b>${sdTemp(m, 2, day)}</b> ${sdMvT(dm, day)}`}</td></tr>`
      + sdWhyRow(3, `原因：${SD_DET_LABEL[e.p] || e.p} ${e.init ? String(e.init).slice(11, 13) + "Z " : ""}到货`);
  });
  return sdRecentTable(`${day.event_date}:DET`, ["最高温", basis.dedicated ? "去偏中位" : (basis.ngr ? "F（去偏中位）" : "F 中位")], out.reverse());
}
function sdDeterministic(day, chain){
  const T = day.deterministic || {}, F = T.f;
  const basis = sdDetBasis(day, chain), ngr = ((day.stages || {})["P0"] || {}).ngr || {};
  const liveNgrF = ngr.f_c != null && isFinite(Number(ngr.f_c)) ? Number(ngr.f_c) : null;
  const ded = liveNgrF != null ? null : ((F && F.dedicated) || null);
  const sfluxRow = (T.systems || []).find(r => r.product === "GFS_SFLUX") || null;
  const useSflux = !!(sfluxRow && (ngr.det_gfs_source === "GFS_SFLUX" || (ded && String(ded.gfs_source || "").includes("SFLUX"))));
  // In the chain, only the products P0 reads, at the run and value its receipt read.
  const rows = basis.ngr
    ? (T.systems || []).filter(basis.member).map(r => {
        if(useSflux && r.product === "GFS") {
          const sfUsed = (ngr.deterministic_runs || {}).GFS_SFLUX, sfVal = (ngr.deterministic || {}).GFS_SFLUX;
          const baseRow = {...sfluxRow, product: "GFS", displayProduct: "GFS_SFLUX"};
          if(!sfUsed || sfVal == null || sfUsed === sfluxRow.run_init_utc) return baseRow;
          const R = (sfluxRow.runs || []).filter(x => x[2] && x[2] < sfUsed).sort((a, b) => String(a[2]).localeCompare(String(b[2])));
          return {...baseRow, run_init_utc: sfUsed, tmax_c: sfVal, prev_run_init_utc: R.length ? R[R.length - 1][2] : null, prev_tmax_c: R.length ? R[R.length - 1][1] : null};
        }
        const used = (ngr.deterministic_runs || {})[r.product], v = (ngr.deterministic || {})[r.product];
        if(!used || v == null || used === r.run_init_utc) return r;
        const R = (r.runs || []).filter(x => x[2] && x[2] < used).sort((a, b) => String(a[2]).localeCompare(String(b[2])));
        return {...r, run_init_utc: used, tmax_c: v, prev_run_init_utc: R.length ? R[R.length - 1][2] : null, prev_tmax_c: R.length ? R[R.length - 1][1] : null};
      })
    : (T.systems || []);
  if(!rows.length && !F) return "";
  const run = t => t ? String(t).slice(11, 13) + "Z" : "—";
  // In P0 NGR mode F is an inverse-MAE^2 precision-weighted mean (never a median).
  const ngrWeights = (basis.ngr && ngr.det_weights) || {};
  const ngrWMeta = (basis.ngr && ngr.det_weight_meta) || {};
  const hasNgrWeights = basis.ngr && Object.keys(ngrWeights).length > 0;
  const dedWeights = (ded && ded.weights) || {};
  const dedBiases = (ded && ded.biases_l2) || {};
  const displayRows = hasNgrWeights
    ? rows.slice().sort((a, b) => Number(ngrWeights[b.product] ?? -1) - Number(ngrWeights[a.product] ?? -1))
    : rows;
  const chips = displayRows.map(r => {
    const d = r.prev_tmax_c == null ? null : r.tmax_c - r.prev_tmax_c;
    const wKey = r.product === "GFS" ? "NOAA_GFS_025_NATIVE_POINT" : r.system_id;
    const nw = hasNgrWeights && ngrWeights[r.product] != null && isFinite(Number(ngrWeights[r.product])) ? Number(ngrWeights[r.product]) : null;
    const wm = ngrWMeta[r.product] || {};
    const wVal = ded ? dedWeights[wKey] : null;
    const tag = nw != null
      ? `<span class="sd-det-wt">${(100 * nw).toFixed(0)}%</span>`
      : (ded
        ? (wVal != null ? `<span class="sd-det-wt">${Math.round(wVal * 100)}%</span>` : `<span>进 P0</span>`)
        : `<span>${basis.ngr ? "进 P0" : r.in_f ? "进 F" : r.relay ? "转发" : "只采集"}</span>`);
    const b = ded && dedBiases[wKey] != null ? Number(dedBiases[wKey]) : basis.bias[r.product];
    const wmTip = nw != null
      ? `；权重 ${(100 * nw).toFixed(1)}%${wm.age_hours != null ? `（账龄 ${sdN(wm.age_hours, 1)}h ×${sdN(wm.age_mult, 2)}）` : ""}${wm.reg_mult != null && Number(wm.reg_mult) > 1.001 ? `（区域提权 ×${sdN(wm.reg_mult, 2)}）` : ""}${wm.lsm_w != null && Number(wm.lsm_w) < 0.999 ? `（lsm门控 ${sdN(100 * Number(wm.lsm_w), 0)}%）` : ""}`
      : "";
    const debiasNote = ded && dedBiases[wKey] != null
      ? `\n无收缩联合去辐射偏置 ${sdTempSg(b, 2, day)} → 去偏后 ${sdTemp(r.tmax_c + (b || 0), 2, day)}${wVal != null ? `；单站逆 MAE² 权重 ${(wVal * 100).toFixed(1)}%` : wmTip}`
      : basis.hasStationOffsets
      ? `\nL1 地形 ${sdTempSg(basis.l1[r.product] || 0, 2, day)} · L2 逐站偏置 ${sdTempSg(basis.l2[r.product] || 0, 2, day)}（合计 ${sdTempSg(b, 2, day)}）→ 去偏后 ${sdTemp(r.tmax_c + (b || 0), 2, day)}${wmTip}`
      : `\n全队偏差 ${sdTempSg(b, 2, day)} → 去偏后 ${sdTemp(r.tmax_c + (b || 0), 2, day)}${wmTip}`;
    const labelKey = r.displayProduct || r.product;
    const aiMeta = (typeof SD_DET_META !== "undefined" && SD_DET_META[labelKey]) || null;
    const tip = `${r.system_id}${aiMeta ? ` · ${aiMeta.desc}` : ""}\n起报 ${String(r.run_init_utc).slice(5, 16).replace("T", " ")}Z，到货 ${sdLocal(r.knowable_at_utc, true)}（当地）`
      + (r.prev_run_init_utc ? `\n上一轮 ${run(r.prev_run_init_utc)}：${sdTemp(r.prev_tmax_c, 2, day)}` : "")
      + (basis.ngr ? debiasNote
        : r.in_f ? "\n挂牌前 F 读这一家" : r.relay ? "\n经 Open-Meteo 转发，不进 F" : "\n采集了，不进 F");
    const chipAiCls = aiMeta ? ` ${aiMeta.chipCls}` : "";
    const isTopW = nw != null && nw >= 0.15;
    return `<div class="sd-det${chipAiCls}${basis.ngr ? (isTopW ? " sd-det-set" : "") : r.in_f ? "" : " sd-det-off"}" title="${sdEsc(tip)}"><div class="sd-det-h"><span>${sdEsc(SD_DET_LABEL[labelKey] || labelKey)}</span><span>${run(r.run_init_utc)}</span></div>`
      + `<b>${sdTempV(r.tmax_c, 1, day)}</b><div class="sd-det-f"><span class="${d == null ? "flat" : d > 0.05 ? "up" : d < -0.05 ? "down" : "flat"}">${d == null ? "首轮" : (d > 0 ? "↑" : d < 0 ? "↓" : "") + sdTempDiffV(d, 1, day)}</span>${tag}</div></div>`;
  }).join("");
  const title = "确定性预报";
  // Every run on the clock it arrived: each F system thin, and the median of
  // their newest runs so far bold (user 2026-10-18「确定性预报：增加曲线，也是加横纵坐标」).
  // The median only, not each model (user 2026-10-18「确定性预报不要各个模型的曲线」).
  const med = sdDetMedian(day, basis);
  const chart = sdTimeTempChart([{pts: med, stroke: SD_COL.DET, width: 2, marks: med, label: basis.label}], null, null, {day: day.event_date, ...sdAxisOpts(day)});
  const trend = chart ? `<div class="sd-d0-trend">${chart}</div>` : "";
  const others = basis.ngr
    ? (T.systems || []).filter(r => !basis.member(r) && !(useSflux && r.product === "GFS_SFLUX")).map(r => SD_DET_LABEL[r.product] || r.product)
    : [];
  const body = `<div class="sd-det-grid">${chips}</div>`
    + (typeof sdDetHistory30dBlock === "function" ? sdDetHistory30dBlock() : "");
  const rawBody2 = sdDetRecent(day, basis.ngr ? rows : rows, basis);
  const body2 = chain ? sdFoldRecent("upstream-det-recent", "最近 10 次确定性变化", rawBody2) : rawBody2;
  const newest = rows.map(r => r.knowable_at_utc).filter(Boolean).sort().pop();
  const fresh = newest ? sdAgeSpan(newest, "sd-age sd-bare") : "";
  const dedTag = liveNgrF != null ? "生产 P0 · 确定性 F" : (ded ? (ded.station ? `F v2 · ${ded.station}专属` : "F v2 · 单站专属") : "F v2 · 全队链");
  if(liveNgrF == null && (!F || F.f_c == null)) return (chain ? sdChainCard : sdModelCard)({title, tag: dedTag, color: SD_COL.DET, fresh, value: "F 暂无", trend, body, body2});
  const bel = sdBeliefOf(day), mk = ((day.market || {}).stats || {}).mean_c;
  const p0 = ((day.stages || {})["P0"] || {}).model_center_c;
  // Single source of truth (Plan A): when production p0_ngr serves F, headline & chips always reflect production ngr.f_c.
  if(liveNgrF != null) {
    const mv = med.length > 1 ? med[med.length - 1][1] - med[med.length - 2][1] : null;
    const globCnt = (((typeof D !== "undefined" && D.p0_ngr && D.p0_ngr.det_products) || []).length) || 8;
    const scopeNote = basis.v3
      ? `${rows.length} 家原生确定性（${globCnt} 家全球原生${basis.regionalActive ? "＋≤36h 区域高分" : ""}，经 L1 地形海拔订正与 L2 逐站收缩偏置）`
      : `${rows.length} 家确定性逐家去偏`;
    const wfShare = ngr.centre_terms && ngr.centre_terms.f_weight != null ? ` · <b>占比 ${sdN(100 * ngr.centre_terms.f_weight, 0)}%</b>` : "";
    const detVarU = sdIsF(day) ? "°F²" : "°C²", detVarScale = sdIsF(day) ? 3.24 : 1;
    const detVarTxt = ngr.sd_det_c != null && isFinite(Number(ngr.sd_det_c))
      ? ` · <b>方差</b> ${(Number(ngr.sd_det_c) * Number(ngr.sd_det_c) * detVarScale).toFixed(2)}${detVarU} (σ ${sdTempDiff(ngr.sd_det_c, 2, day)})`
      : "";
    const ngrTip = `${scopeNote}按逆 MAE² 精度加权得到的生产 F（实际进入 P0 分布回归）${others.length ? `\n未进本期：${others.join("、")}` : ""}`;
    if(chain) {
      return sdChainCard({title: "确定性预报", tag: "进 P0 · 单一预报", color: SD_COL.DET, trend, body2,
        fresh: fresh + sdTrendBadge(mv, `${basis.label}最近一次到货的变化`),
        value: `F ${sdTemp(liveNgrF, 2, day)}`, valueTip: ngrTip,
        cmp: [["比 P0", ngr.mu_c == null ? null : liveNgrF - ngr.mu_c, "生产 F 减 P0 回归中心"], ["比市场", mk == null ? null : liveNgrF - mk, "生产 F 减市场均值"]],
        sub: `<span title="${sdEsc(ngrTip)}"><b>均值</b> ${sdTemp(liveNgrF, 2, day)}${detVarTxt}${wfShare}</span>`,
        body});
    }
    return sdModelCard({title, tag: "进 P0 · 单一预报", color: SD_COL.DET, fresh, trend, body2,
      value: `F ${sdTemp(liveNgrF, 2, day)}`, valueTip: ngrTip,
      cmp: [[`比 ${bel ? bel.stage : "信念"}`, bel ? liveNgrF - bel.mean : null, "生产 F 减当前服务信念均值"], ["比市场", mk == null ? null : liveNgrF - mk, "生产 F 减市场均值"]],
      sub: `<span title="${sdEsc(ngrTip)}"><b>均值</b> ${sdTemp(liveNgrF, 2, day)}${detVarTxt}${wfShare}</span>`,
      body, foot: "各家最新一轮当日最高温（原值）；角标＝进 P0 逆 MAE² 权重"});
  }
  if(ded) {
    const mv = med.length > 1 ? med[med.length - 1][1] - med[med.length - 2][1] : null;
    const p0Ref = ngr.mu_c != null ? ngr.mu_c : p0;
    const dedRule = ded.rule || "station_dedicated_unpooled_7native_rad_v2";
    const dedTip = `${ded.station || ""} 单站去池化专属确定性最高温预报（F v2 · ${dedRule}，宪章 267 补记十二）：`
      + `${ded.n_systems || 7} 家纯原生全球确定性（含 UKMO${useSflux ? "、GFS 取 13km 通量格" : ""}），无收缩联合去辐射偏置订正（hl=${ded.hl ?? 25}d）＋ 逆 MAE^${ded.power ?? 2} 加权基值 ${sdTemp(ded.base_f_c, 2, day)}`
      + ` ＋ 2 年纯原生双侧因果辐射订正 ${sdTempSg(ded.rad_shift_c, 2, day)}（γ=${ded.gamma ?? "—"}，radZ ${sdSg(ded.rad_z, 2)}σ）＝ ${sdTemp(F.f_c, 2, day)}`
      + (ngr.f_c != null ? `\n进入 P0 回归的去偏确定性基值：${sdTemp(ngr.f_c, 2, day)}` : "")
      + (ded.chain_f_c != null ? `\n全队池化链对照：${sdTemp(ded.chain_f_c, 2, day)}` : "")
      + `\n算于 ${sdLocal(F.computed_at_utc, true)}`;
    const p0RadC = ngr.centre_terms && ngr.centre_terms.dedicated_rad_c != null ? ngr.centre_terms.dedicated_rad_c : null;
    const subParts = [
      `<span title="${sdEsc(dedTip)}">${ded.n_systems || 7} 家原生（含 UKMO${useSflux ? "＋GFS 通量格 13km" : ""}）</span>`,
      ded.base_f_c != null ? `<span title="单站无收缩去辐射偏置订正后的逆 MAE 加权基值">去偏基值 ${sdTemp(ded.base_f_c, 2, day)}</span>` : "",
      ded.rad_shift_c != null ? `<span title="2 年纯原生双侧因果辐射订正（γ=${ded.gamma ?? "—"}）">辐射 ${sdTempSg(ded.rad_shift_c, 2, day)}</span>` : "",
      ngr.f_c != null ? `<span title="进入 P0 分布回归的无辐射确定性输入；不加辐射是为了避免与 P0 中心单计的因果辐射项重复计入">P0 无辐射输入 ${sdTemp(ngr.f_c, 2, day)}${p0RadC != null ? `（P0 中心另计辐射 ${sdTempSg(p0RadC, 2, day)}）` : ""}</span>` : "",
    ].filter(Boolean).join(" · ");
    const dedTagClean = ded && ded.station ? `${ded.station} 专属` : "专属站";
    const dedSubClean = [
      `<b>均值</b> ${ded.n_systems || 7} 家加权`,
      ded.rad_shift_c != null ? `日照 ${sdTempSg(ded.rad_shift_c, 2, day)}` : "",
      ngr.sd_det_c != null ? `<b>方差(分歧)</b> ${sdTempDiff(ngr.sd_det_c, 2, day)}` : "",
    ].filter(Boolean).join(" · ");
    if(chain) {
      return sdChainCard({title: "确定性预报", tag: dedTagClean, color: SD_COL.DET, trend, body2,
        fresh: fresh + sdTrendBadge(mv, "确定性预报最近一次到货的变化"),
        value: sdTemp(F.f_c, 2, day), valueTip: dedTip,
        cmp: [["比 P0", p0Ref == null ? null : F.f_c - p0Ref, "确定性预报减 P0 最终中心"], ["比市场", mk == null ? null : F.f_c - mk, "确定性预报减市场均值"]],
        sub: `<span title="${sdEsc(dedTip + (others.length ? `\n未进本期：${others.join("、")}` : ""))}">${dedSubClean}</span>`,
        body});
    }
    return sdModelCard({title, tag: dedTag, color: SD_COL.DET, fresh, trend, body2,
      value: sdTemp(F.f_c, 2, day), valueTip: dedTip,
      cmp: [[`比 ${bel ? bel.stage : "信念"}`, bel ? F.f_c - bel.mean : null, "确定性最高温预报减当前服务信念均值"], ["比市场", mk == null ? null : F.f_c - mk, "确定性最高温预报减市场均值"]],
      sub: subParts,
      body, foot: "各家最新一轮当日最高温（原值）；角标＝单站历史精度权重"});
  }
  return (chain ? sdChainCard : sdModelCard)({title, tag: "历史挂牌 F", color: SD_COL.DET, fresh, trend, body2,
    value: `F ${sdTemp(F.f_c, 2, day)}`, valueTip: `挂牌前 F（宪章 267）：六家中位＋全队平移＋站修正＋按真值条件重校准；执行层数字，不进 P0/P0-M/P1。算于 ${sdLocal(F.computed_at_utc, true)}`,
    cmp: [[`比 ${bel ? bel.stage : "信念"}`, bel ? F.f_c - bel.mean : null, "F 减当前服务信念均值"], ["比市场", mk == null ? null : F.f_c - mk, "F 减市场均值"]],
    sub: [`<span title="进 F 的 ${sdEsc(F.n_systems ?? "—")} 家原始最高温的中位">中位 ${sdTemp(F.raw_median_c, 2, day)}</span>`,
          p0 != null ? `<span title="F 减 P0 模型加权温度中心">比 P0 ${sdTempSg(F.f_c - p0, 2, day)}</span>` : "", sdDetPick(F.pick)].filter(Boolean).join(" · "),
    body, foot: "各家最新一轮的当日最高温；箭头＝比上一轮"});
}

function sdStatsTable(day, S){
  const mk = (day.market || {}).stats;
  const entries = ["P0", "P1"].map(key => S.find(s => s.key === key) || {key, label:key + " 概率", missing:true});
  entries.push(...S.filter(s => s.key === "MKT"));
  const rows = entries.map(s => {
    if(s.missing) return `<tr><td><b style="color:${SD_COL[s.key]}">${sdEsc(s.label)}</b></td><td colspan="12" class="muted">尚未生成该阶段的概率</td></tr>`;
    const st = s.stats || {};
    const dm = mk && s.key !== "MKT" && st.mean_c != null ? st.mean_c - mk.mean_c : null;
    return `<tr><td><b style="color:${SD_COL[s.key]}">${sdEsc(s.label)}</b></td>
      <td class="mono">${sdLocal(s.at, true)}</td>
      <td class="mono sd-key" style="color:${SD_COL[s.key]}">${sdTemp(st.mean_c, 2, day)}</td>
      <td class="sd-key">${sdEsc(st.mean_bucket || "—")}</td>
      <td class="sd-key">${sdEsc(st.mode || "—")}</td>
      <td class="mono${s.key === "MKT" ? "" : " sd-prob-main"}" style="--c:${SD_COL[s.key]}">${sdPc(st.mode_p)}</td>
      <td class="mono">${sdN(st.var_c2 == null ? null : st.var_c2 * (sdIsF(day) ? 3.24 : 1), 3)}</td><td class="mono">${sdTempDiff(st.sd_c, 2, day)}</td>
      <td class="mono">${sdN(st.skew, 2)}</td>
      <td class="mono">${sdN(st.entropy_bits, 2)} / ${sdN(st.effective_rungs, 1)}</td>
      <td>${sdEsc((st.interval80 || [])[0] || "—")} ~ ${sdEsc((st.interval80 || [])[1] || "—")}</td>
      <td class="mono">${sdPc(st.mass_mode_pm1)}</td>
      <td class="mono ${dm == null ? "" : Math.abs(dm) >= 0.5 ? "down" : ""}">${s.key === "MKT" ? "—" : sdTempSg(dm, 2, day)}</td></tr>`;
  }).join("");
  const modes = S.filter(s => s.key !== "MKT").map(s => s.stats && s.stats.mode);
  const agree = mk ? modes.map((m, i) => `${S[i].label}${m === mk.mode ? "＝" : "≠"}市场`).join(" · ") : "市场盘口不可读";
  return `<div class="scroll"><table class="sd-tab"><thead><tr><th>概率阶段 / 市场</th><th title="这一行概率是什么时候算出来的；预测的对象是卡片标题的日期">产出时刻（当地）</th><th class="sd-key">分布均值</th><th class="sd-key" title="生产口径（mean_center_bucket_v1，宪章 75）：按桶概率加权的平均档位最近的桶">均值桶</th><th class="sd-key">众数桶</th><th class="sd-prob-main" title="最高温落在这一行众数桶的概率；完整分布见下方逐桶表。市场行是归一中价。">众数桶概率</th>
    <th title="Σp(t−均值)²，t 取桶中点（开口桶取向内半档）">方差 ${sdIsF(day) ? "°F²" : "°C²"}</th><th>标准差</th><th title="三阶矩/σ³；正＝暖尾长">偏度</th>
    <th title="熵（bit）/ 有效档数 2^熵：多少档在分概率">离散度 熵/有效档</th><th>80% 区间</th><th>众数±1 档</th><th>均值−市场</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <div class="muted sd-sub">众数桶对市场：${agree}</div>`;
}

// (sdDistSvg & sdBucketTable retired: replaced by P0·P_seb·P1·市场盘口 distribution chart and P1 hero table)

// The native deterministic products as P0's regression read them (charter 281
// v3: 7 native global + <=36h 4 native regional, with L1 terrain + L2
// station-shrunk bias).
function sdNgrDetTable(day, G){
  const det = G.deterministic || {}, runsOf = G.deterministic_runs || {};
  const effRaw = G.det_effective_raw || {};
  const hasStationOffsets = !!(G.det_offsets && Object.keys(G.det_offsets).length);
  const B = hasStationOffsets ? G.det_offsets : ((D.p0_ngr || {}).bias || {});
  const L1 = G.det_l1_terrain || {}, L2 = G.det_l2_bias || {};
  const V17C = G.det_v17_coarse || {}, V17B = G.det_v17_b3a || {}, HProt = G.det_highres_protected || {};
  const hasV17 = Boolean(G.v17_whitebox && G.v17_whitebox.applied);
  const MAEs = G.det_mae || {}, Ws = G.det_weights || {}, WM = G.det_weight_meta || {};
  const wPow = G.det_inv_mae_power != null ? Number(G.det_inv_mae_power) : 2;
  const names = (G.det_active_products && G.det_active_products.length)
    ? G.det_active_products.filter(p => p in det || (p === "GFS" && (effRaw.GFS != null || det.GFS_SFLUX != null)))
    : Object.keys(det);
  if(!names.length) return "";
  const activeSet = new Set(names);
  const excluded = Object.keys(det).filter(p => !activeSet.has(p) && !(p === "GFS_SFLUX" && activeSet.has("GFS")));
  const board = Object.fromEntries(((day.deterministic || {}).systems || []).map(r => [r.product, r]));
  const hasW = names.some(p => Ws[p] != null && isFinite(Number(Ws[p])));
  const maxW = Math.max(0.01, ...names.map(p => Number(Ws[p] || 0)));
  const ordered = names.slice().sort((a, b) => hasW
    ? (Number(Ws[b] ?? -1) - Number(Ws[a] ?? -1)) || ((det[b] ?? -99) - (det[a] ?? -99))
    : ((det[b] ?? -99) - (det[a] ?? -99)));
  const rows = ordered.map(p => {
    const wm = WM[p] || {};
    const useSfRow = wm.gfs_source === "GFS_SFLUX" && (effRaw[p] != null || det.GFS_SFLUX != null);
    const v = effRaw[p] != null ? effRaw[p] : (useSfRow && det.GFS_SFLUX != null ? det.GFS_SFLUX : det[p]);
    const b = B[p];
    const boardKey = (useSfRow && board.GFS_SFLUX) ? "GFS_SFLUX" : p;
    const R = ((board[boardKey] || board[p] || {}).runs || []).slice().sort((x, y) => String(x[2] || "").localeCompare(String(y[2] || "")));
    const init = (useSfRow && runsOf.GFS_SFLUX) ? runsOf.GFS_SFLUX : runsOf[p];
    const at = R.findIndex(x => x[2] === init);
    const prev = at > 0 ? R[at - 1] : null;
    const steps = R.map((x, i) => i ? [x[2], x[1] - R[i - 1][1]] : null).filter(Boolean).reverse().slice(0, 4);
    const inits = R.map((x) => Date.parse(x[2])).filter(isFinite);
    const gaps = inits.slice(1).map((t, i) => (t - inits[i]) / 3600e3).filter(g => g > 0);
    const lags = R.map(x => (Date.parse(x[0]) - Date.parse(x[2])) / 3600e3).filter(g => isFinite(g) && g >= 0).sort((x, y) => x - y);
    const cyc = gaps.length ? Math.min(...gaps) : null, lag = lags.length ? lags[Math.floor(lags.length / 2)] : null;
    const nextInit = cyc && inits.length ? new Date(inits[inits.length - 1] + cyc * 3600e3) : null;
    const due = nextInit && lag != null ? new Date(nextInit.getTime() + lag * 3600e3) : null;
    const late = due ? (Date.now() - due.getTime()) / 3600e3 : null;
    const one = (x, i) => `<span class="${Math.abs(x[1]) < 0.05 ? "flat" : x[1] > 0 ? "up" : "down"}">${i ? "" : "<b>"}${String(x[0]).slice(11, 13)}Z ${sdTempDiffV(x[1], 1, day)}${i ? "" : "</b>"}</span>`;
    const aiMeta = (typeof SD_DET_META !== "undefined" && SD_DET_META[p]) || null;
    const aiBadge = typeof sdDetBadge === "function" ? sdDetBadge(p, true) : "";
    const isWn3 = p === "WN3_0P05";
    const aiExtra = p === "AURO_IFS" ? " · 含 ifs_0p25 lsm 海岸连续门控" : (isWn3 ? " · 0.05° 5km 站点头逐小时（零海拔偏置）" : "");
    const baseCalOff = Number(L1[p] || 0) + Number(L2[p] || 0);
    const wxC = Number(V17C[p] || 0), b3aC = Number(V17B[p] || 0);
    const v17TipPart = hasV17
      ? (HProt[p]
        ? ` ＋ ≤5km高分保护 0.00${sdTempU(day)}${Math.abs(b3aC) > 1e-4 ? ` ＋ B3a真值残差 ${sdTempSg(b3aC, 2, day)}` : ""}`
        : ` ＋ v17.4天气相似核 ${sdTempSg(wxC, 2, day)}${Math.abs(b3aC) > 1e-4 ? ` ＋ v17.5 B3a(${((G.v17_whitebox || {}).b3a || {}).band || "段"}) ${sdTempSg(b3aC, 2, day)}` : ""}`)
      : "";
    const bTip = (hasStationOffsets ? `L1 地形 ${sdTempSg(L1[p] || 0, 2, day)} ＋ L2 日历逐站偏置 ${sdTempSg(L2[p] || 0, 2, day)}${v17TipPart}` : "全队偏差") + aiExtra;
    const sfluxRawNote = (useSfRow && det.GFS != null && det.GFS_SFLUX != null) ? `（13km GFS_SFLUX 原值；0.25° GFS 原值 ${sdTemp(det.GFS, 1, day)}）` : "";
    const cTip = `原值 ${v == null ? "—" : sdTemp(v, 1, day)}${sfluxRawNote}（${prev ? `上一轮 ${sdTempV(prev[1], 1, day)}` : "无上一轮"}） · 总订正 ${b == null ? "—" : sdTempDiffV(b, 2, day)}（${bTip}）`;
    const maeV = MAEs[p];
    const maeTipParts = [];
    if(wm.mae_source === "station") maeTipParts.push("站级收缩 MAE");
    else if(wm.mae_source === "fleet") maeTipParts.push("全队 MAE 兜底");
    if(wm.gfs_source === "GFS_SFLUX") maeTipParts.push("源: GFS_SFLUX");
    if(wm.mae_eff_c != null && maeV != null && Math.abs(Number(wm.mae_eff_c) - Number(maeV)) >= 0.005){
      maeTipParts.push(`有效 MAE ${sdTempDiff(Number(wm.mae_eff_c), 2, day)}`);
    }
    const wVal = Ws[p];
    const wPct = wVal != null && isFinite(Number(wVal)) ? 100 * Number(wVal) : null;
    const wTipParts = [];
    if(wm.excluded_reason === "lsm_gate") wTipParts.push("lsm≤0.50 已剔除");
    else if(wm.excluded_reason === "retired") wTipParts.push("站点已停用");
    else if(wm.source === "inv_mae"){
      wTipParts.push(`(1/MAE)^${sdN(wPow, 0)}`);
      if(wm.age_hours != null) wTipParts.push(`账龄 ${sdN(wm.age_hours, 1)}h ×${sdN(wm.age_mult, 2)}`);
      if(wm.reg_mult != null && Number(wm.reg_mult) > 1.001) wTipParts.push(`区域提权 ×${sdN(wm.reg_mult, 2)}`);
      if(wm.lsm_w != null && Number(wm.lsm_w) < 0.999) wTipParts.push(`lsm门控 ${sdN(100 * Number(wm.lsm_w), 0)}%`);
    }
    const wCell = wPct == null
      ? `<td class="mono muted">—</td>`
      : `<td title="${sdEsc(wTipParts.join(" · "))}"><div class="sd-wbar${isWn3 ? " sd-wbar-wn3" : ""}"><i style="width:${(100 * Number(wVal) / maxW).toFixed(1)}%"></i></div><span class="mono">${sdN(wPct, 1)}%</span></td>`;
    const maeCell = maeV == null || !isFinite(Number(maeV))
      ? `<td class="mono muted">—</td>`
      : `<td class="mono" title="${sdEsc(maeTipParts.join(" · "))}">${sdTempDiff(Number(maeV), 2, day)}${wm.mae_source === "fleet" ? `<div class="muted sd-sub">全队</div>` : ""}</td>`;
    let calSub;
    if(hasV17 && hasStationOffsets){
      const baseTone = baseCalOff > 0.005 ? "is-warm" : (baseCalOff < -0.005 ? "is-cool" : "is-flat");
      const calTip = `日历底盘（L1 地形 ${sdTempSg(L1[p] || 0, 2, day)} ＋ L2 日历逐站偏置 ${sdTempSg(L2[p] || 0, 2, day)}）`;
      const calTag = `<span class="sd-wx-tag ${baseTone}" title="${sdEsc(calTip)}">日历${sdTempDiffV(baseCalOff, 2, day)}</span>`;
      const wxTag = HProt[p]
        ? `<span class="sd-wx-tag is-prot" title="≤5km高分模型，100%豁免粗网格天气核平移">≤5km保护</span>`
        : `<span class="sd-wx-tag ${wxC > 0.005 ? "is-warm" : (wxC < -0.005 ? "is-cool" : "is-flat")}" title="v17.4 天气状态相似核平移">天气${sdTempDiffV(wxC, 2, day)}</span>`;
      const b3aTag = Math.abs(b3aC) > 1e-3
        ? ` <span class="sd-wx-tag ${b3aC > 0 ? "is-warm" : "is-cool"}" title="v17.5 B3a 远近端闭日真值残差补偿">B3a${sdTempDiffV(b3aC, 2, day)}</span>`
        : "";
      calSub = `原 ${v == null ? "—" : sdTempV(v, 1, day)} · ${calTag} ${wxTag}${b3aTag}`;
    } else {
      calSub = `原 ${v == null ? "—" : sdTempV(v, 1, day)}${b == null ? "" : ` <span class="${b > 0 ? "up" : b < 0 ? "down" : "flat"}">${sdTempDiffV(b, 2, day)}</span>`}`;
    }
    const dispProdKey = useSfRow ? "GFS_SFLUX" : p;
    const sfluxBadge = useSfRow ? ` <span class="pill" style="font-size:10px;padding:0 5px" title="因果 MAE 胜出，已自动切换至 13km GFS_SFLUX 通量格点">13km通量</span>` : "";
    return `<tr class="${aiMeta ? aiMeta.rowCls : ""}"${aiMeta ? ` title="${sdEsc(aiMeta.desc)}"` : ""}><td><b>${sdEsc(SD_DET_LABEL[dispProdKey] || SD_DET_LABEL[p] || p)}</b>${aiBadge}${sfluxBadge}<div class="muted sd-sub">${sdEsc(dispProdKey)}</div></td>
      <td class="mono"><div title="${sdEsc(`这一轮：起报当地 ${init ? sdLocal(init, true) : "—"}（${init ? `${String(init).slice(11, 13)}Z` : "—"}）`)}">${init ? sdLocal(init, true) : "—"}</div>${nextInit ? `<div class="muted sd-sub sd-next" title="${sdEsc(`下一轮（${nextInit.toISOString().slice(11, 13)}Z）：预计被 P0 用上的当地时间（按这家在本站的节奏推算）`)}">${sdLocal(due.toISOString(), true)}${late > 0 ? ` <span style="color:var(--amber)">晚 ${sdN(late, 1)} h</span>` : ""}</div>` : ""}</td>
      ${wCell}
      ${maeCell}
      <td class="mono" title="${sdEsc(cTip)}"><b>${v == null ? "—" : sdTemp(v + (b || 0), 2, day)}</b><div class="muted sd-sub">${calSub}</div></td>
      <td class="mono">${steps.length ? `<div>${one(steps[0], 0)}</div>${steps.length > 1 ? `<div class="sd-last5">${steps.slice(1).map((x, i) => one(x, i + 1)).join(" ")}</div>` : ""}` : "—"}</td></tr>`;
  }).join("");
  const ct = G.centre_terms || {};
  const T = (typeof D !== "undefined" && D.p0_ngr && D.p0_ngr.theta) || {};
  const ngrRoot = (typeof D !== "undefined" && D.p0_ngr) || {};
  const stId = (typeof SD !== "undefined" && SD.station) || "";
  const dedCfg = (G.station_dedicated && G.station_dedicated.bw != null)
    ? G.station_dedicated
    : (ct.dedicated_rad_c != null && stId && ngrRoot.station_dedicated ? ngrRoot.station_dedicated[stId] : null);
  const deltaR = G.station_rad_prior != null
    ? Number(G.station_rad_prior)
    : (stId && ngrRoot.station_rad_prior && ngrRoot.station_rad_prior[stId] != null ? Number(ngrRoot.station_rad_prior[stId]) : null);
  const priorSlope = (T.alpha_rad != null && deltaR != null && isFinite(T.alpha_rad) && isFinite(deltaR))
    ? Number(T.alpha_rad) * deltaR : null;
  const radDetail = dedCfg
    ? `（radZ ${sdSg(G.radiation_standardised, 2)}σ，盆地专属 c0 ${sdTempDiffV(dedCfg.c0, 3, day)} / bw ${sdTempDiffV(dedCfg.bw, 3, day)} / bc ${sdTempDiffV(dedCfg.bc, 3, day)} ${sdTempU(day)}/σ）`
    : (G.radiation_standardised != null || T.r_warm != null || T.r_cold != null)
      ? `（radZ ${sdSg(G.radiation_standardised, 2)}σ，全队 ${sdTempDiffV(T.r_warm, 3, day)}/${sdTempDiffV(T.r_cold, 3, day)}${priorSlope != null ? ` ＋ 先验 ${sdTempDiffV(priorSlope, 3, day)}` : ""} ${sdTempU(day)}/σ）`
      : "";
  const isV3Plus = /^p0_ngr_v([3-9]|\d{2,})$/.test(String(G.rule || ""));
  const exclNote = excluded.length
    ? ` · 另 ${excluded.length} 家（${sdEsc(excluded.map(p => SD_DET_LABEL[p] || p).join("、"))}）${G.det_regional_active === false ? "距结算 >36 h 暂未并入" : "未并入本站合成"}`
    : "";
  const wHeadTip = `当次合成 F 的归一化权重：(1/MAE)^${sdN(wPow, 0)} × 账龄衰减 × ≤24h 区域提权（AURO_IFS 另含 lsm 连续门控）；悬停单格看拆分`;
  const fHeroPill = G.f_c != null
    ? ` <span class="pill" style="background:rgba(245,158,11,.15);color:#d97706;border:1px solid rgba(245,158,11,.42);font-weight:800;font-size:12.5px;vertical-align:middle" title="确定性预报逆 MAE² 加权中心 F（本表最终输出）">确定性中心 F ${sdTemp(G.f_c, 2, day)}</span>`
    : "";
  const wxDetNote = (hasV17 && G.v17_whitebox)
    ? ` · <b>含天气核+B3a 净拉动 ${sdTempSg(G.v17_whitebox.det_wx_pull_c || 0, 2, day)}</b>`
    : "";
  const lrSummary = Math.abs(Number(ct.lapse_rad_c || 0)) >= 0.005
    ? ` · 地形日照 ${sdTempSg(ct.lapse_rad_c, 2, day)}`
    : "";
  const orthoSummary = Math.abs(Number(ct.v17_6_ortho_mu_c || 0)) >= 0.005
    ? ` · 正交专家 ${sdTempSg(ct.v17_6_ortho_mu_c, 2, day)}`
    : "";
  return `<div class="sd-t" style="margin-top:10px">确定性预报 · 进 P0 的 ${names.length} 家${isV3Plus ? "原生" : ""}${fHeroPill} <span class="muted" style="font-weight:400;font-size:11.5px">（宪章 281${G.rule ? ` · ${sdEsc(G.rule)}` : ""}）</span></div>
    <div class="scroll"><table class="sd-tab"><thead><tr><th>产品</th><th title="起报时次与当地时间；下一轮按这家在本站的节奏推算">run（起报，当地）<div class="muted sd-sub">下一轮</div></th><th title="${sdEsc(wHeadTip)}">权重</th><th title="站点收缩 MAE（缺站级时用全队 MAE 兜底）；悬停单格看有效 MAE 与 GFS_SFLUX 切换">MAE</th><th title="${hasStationOffsets ? "粗体＝最终进入 P0 合成的值（各行×权重严格等于表头 F）；小字＝原值＋L1/L2日历底盘＋v17.4天气相似核＋v17.5 B3a段补偿" : "粗体＝去偏后；小字＝原值＋全队偏差"}">校准中心</th><th title="原值对这家上一轮的变化，新的在上">每轮增量</th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="muted sd-sub">确定性中心 F（逆 MAE² 加权均值，与上表各行×权重严格相等）<b style="color:#d97706;font-size:13px">${sdTemp(G.f_c, 2, day)}</b>${wxDetNote} · 内部离散 SD<sub>w</sub> ${G.sd_det_c == null ? "—" : sdTempDiff(G.sd_det_c, 2, day)}（Z ${sdN(G.z, 2)}，进宽度与 w<sub>prec</sub>）· 对集合中心 μ<sub>E</sub> ${sdTemp(ct.ensemble_c, 2, day)} 取差 ${sdN(100 * (ct.f_weight || 0), 0)}% → 拉动 ${sdTempSg(ct.f_pull_c, 2, day)} · 辐射 ${sdTempSg(ct.radiation_c, 2, day)}${radDetail}${lrSummary}${orthoSummary} · 常数 ${sdTempSg(ct.constant_c, 2, day)} ＝ μ ${sdTemp(G.mu_c, 2, day)}，σ ${sdTempDiff(G.sd_c, 2, day)}${G.df != null ? `，df ${sdN(G.df, 1)}` : ""}${exclNote}${G.state === "SERVED" ? "" : `（分布回归未服务：${sdEsc(G.reason || "—")}）`}</div>`;
}

// ---------------------------------------------------------------------------
// Models: the P0 seat -- each system's run, arrival, weight and own shape.
function sdModels(day){
  const p0 = (day.stages || {})["P0"];
  if(!p0) return "";
  const models = p0.models || [];
  // What P0 serves weighs the families by the regression's own pi_f (charter 281),
  // renormalised over the seated ones; the old chain's weight only feeds the
  // fallback (user 2026-11-02 「最新的p0，确定性模型是否进入了p0」).
  const G = p0.ngr || {}, served = G.state === "SERVED";
  const p0NgrRoot = (typeof D !== "undefined" && D && D.p0_ngr) || {};
  const hasSrvW = Boolean(G.ens_weights && typeof G.ens_weights === "object" && Object.keys(G.ens_weights).length);
  const NW = hasSrvW
    ? G.ens_weights
    : ngrFamilyWeights(p0NgrRoot.theta, Object.keys(G.family_moments || {}), p0NgrRoot.families, G.family_priors);
  const allModels = models.slice();
  const wn3Mom = (G.family_moments || {}).GOOGLE_WN3;
  if(wn3Mom && !allModels.some(m => m.family === "GOOGLE_WN3" || m.system_id === "GOOGLE_WN3_0P05_STAT_MEAN")) {
    const wn3Det = ((day.deterministic || {}).systems || []).find(r => r.product === "WN3_0P05" || r.system_id === "GOOGLE_WN3_0P05_STAT_MEAN") || null;
    const wn3Mu = Array.isArray(wn3Mom) ? wn3Mom[0] : (wn3Mom.mu != null ? wn3Mom.mu : wn3Mom.mean_c);
    const wn3Sd = Array.isArray(wn3Mom) ? wn3Mom[1] : wn3Mom.sd;
    const wn3RawMean = (G.deterministic || {}).WN3_0P05;
    allModels.push({
      system_id: "GOOGLE_WN3_0P05_STAT_MEAN",
      family: "GOOGLE_WN3",
      seated: true,
      dropped: false,
      run_init_utc: (G.deterministic_runs || {}).WN3_0P05 || (wn3Det && wn3Det.run_init_utc) || null,
      run_cycle: "hourly",
      lead_bucket: p0.lead_bucket || "—",
      calibrated_centre_c: wn3Mu != null && isFinite(Number(wn3Mu)) ? Number(wn3Mu) : null,
      raw: {
        members: 64,
        mean_c: wn3RawMean != null && isFinite(Number(wn3RawMean)) ? Number(wn3RawMean) : null,
        sd_c: wn3Sd != null && isFinite(Number(wn3Sd)) ? Number(wn3Sd) : null,
      },
      weight: NW.GOOGLE_WN3 || 0,
    });
  }
  const famN = {};
  allModels.forEach(m => { if(m.family in NW) famN[m.family] = (famN[m.family] || 0) + 1; });
  const ngrW = m => m.family in NW && NW[m.family] != null ? NW[m.family] / famN[m.family] : null;
  const shownW = m => served ? ngrW(m) : m.weight;
  const wmax = Math.max(0.01, ...allModels.map(m => shownW(m) || 0));
  // Against the P0 just before (user 2026-10-05「run的更新变化、权重的变化、
  // 校准中心、均值等变化在表里标注」): a new run, and each number's move.
  const dv = (now, before, d, unit, scale) => {
    if(now == null || before == null) return "";
    const x = (now - before) * (scale || 1);
    if(Math.abs(x) < Math.pow(10, -d) / 2) return "";
    return ` <span class="${x > 0 ? "up" : "down"} sd-sub">${x > 0 ? "↑+" : "↓−"}${Math.abs(x).toFixed(d)}${unit}</span>`;
  };
  // Each run's change in the system's calibrated centre against its run before,
  // newest first, and when the next run should reach P0 (user 2026-11-02
  // 「增加每次模型run的增量变化。增加模型下一次run的当地时间」; p0.model_runs).
  const MR = p0.model_runs || {};
  // Why the weights moved against the P0 before (user 2026-11-02 「这里模型权重变化的原因是什么？」):
  // the station mixture's daily refit (charter 199/242) and the seat's own weights.
  const WC = p0.weight_cause || {};
  const weightWhy = !p0.previous_decided_at_utc ? "" : [
    WC.refit ? `本站集合权重每日重拟合（宪章 199/242 站点对数分混合）：新参数算于 ${sdLocal(WC.params_computed_at_utc, true)}（当地）${(WC.days_added || []).length ? `，每家多纳入 ${WC.days_added.join("/")} 个已结算日` : ""}` : "",
    WC.seat_changed ? "席位权重变了（换 run 或提前量档）" : "",
    WC.state !== WC.state_before ? `重加权状态 ${WC.state_before || "—"}→${WC.state || "—"}` : ""].filter(Boolean).join("；") || "权重没有可归因的变化";
  const runSteps = sid => {
    const R = (MR[sid] || {}).runs || [];
    const steps = R.filter(r => r.change_c != null);
    if(!steps.length) return "—";
    const one = (r, i) => `<span class="${Math.abs(r.change_c) < 0.05 ? "flat" : r.change_c > 0 ? "up" : "down"}" title="${sdEsc(`${String(r.init_utc).slice(5, 13).replace("T", " ")}Z 校准中心 ${sdTemp(r.centre_c, 2, day)}，比上一轮 ${sdTempSg(r.change_c, 2, day)}；P0 首次用于 ${sdLocal(r.first_used_utc, true)}（当地）`)}">${i ? "" : "<b>"}${String(r.init_utc).slice(11, 13)}Z ${sdTempDiffV(r.change_c, 2, day)}${i ? "" : "</b>"}</span>`;
    return `<div>${one(steps[0], 0)}</div>` + (steps.length > 1 ? `<div class="sd-last5">${steps.slice(1).map((r, i) => one(r, i + 1)).join(" ")}</div>` : "");
  };
  const nextRun = sid => {
    const N = MR[sid] || {};
    if(!N.next_init_utc) return "";
    const late = N.next_due_utc ? (Date.now() - Date.parse(N.next_due_utc)) / 3600e3 : null;
    const tip = (N.seatable_cycles || []).length
      ? `本站此刻能入座的轮次：${N.seatable_cycles.join(" / ")}（按季节相位与提前量的有效席位；没有席位的轮次即使发布了也不会进 P0）；起报后约 ${sdN(N.lag_hours, 1)} 小时被 P0 用上`
      : `按本站日内节奏推：每 ${sdN(N.cycle_hours, 0)} 小时一轮，起报后约 ${sdN(N.lag_hours, 1)} 小时被 P0 用上`;
    const tipAt = `下一轮（${String(N.next_init_utc).slice(11, 13)}Z）：预计被 P0 用上的当地时间。${tip}`;
    return `<div class="muted sd-sub sd-next" title="${sdEsc(tipAt)}">${N.next_due_utc ? sdLocal(N.next_due_utc, true) : sdLocal(N.next_init_utc, true)}${late != null && late > 0 ? ` <span style="color:var(--amber)">晚 ${sdN(late, 1)} h</span>` : ""}</div>`;
  };
  const ensMaeMap = G.ens_mae || {}, ensMaeSrcMap = G.ens_mae_source || {}, ensSkillMap = G.ens_skill_mult || {};
  const ensFinMap = G.ens_final_centres || {}, ensBoMap = G.ens_band_offsets_c || {};
  const ensV17Raw = G.ens_v17_raw_c || {}, ensV17Net = G.ens_v17_net_c || {}, ensS3bDed = G.ens_v17_s3b_deduct_c || {}, ensB3aMap = G.ens_b3a_c || {}, ensHProt = G.ens_highres_protected || {};
  const hasEnsV17 = Boolean(G.v17_whitebox && G.v17_whitebox.applied);
  const fdRepMap = (G.full_day_replaced_systems && typeof G.full_day_replaced_systems === "object") ? G.full_day_replaced_systems : {};
  const pmFiltSet = new Set(Array.isArray(G.post_midnight_filtered_systems) ? G.post_midnight_filtered_systems : []);
  const rows = allModels.slice().sort((a, b) => (shownW(b) || 0) - (shownW(a) || 0)).map(m => {
    const pv = m.prev, raw = m.raw;
    const isWn3 = m.family === "GOOGLE_WN3" || m.system_id === "GOOGLE_WN3_0P05_STAT_MEAN";
    const newRun = pv && pv.run_init_utc && m.run_init_utc && pv.run_init_utc !== m.run_init_utc;
    const fdRep = fdRepMap[m.system_id] || null;
    const fdRepPill = fdRep ? ` <span class="pill amber" title="${sdEsc(`午夜后截断轮次 ${fdRep.from_init_utc || fdRep.old_init_utc || "?"} 已回退为全天轮次 ${fdRep.to_init_utc || fdRep.full_day_init_utc || "?"}`)}">全天替</span>` : "";
    const pmFiltPill = pmFiltSet.has(m.system_id) ? ` <span class="pill red" title="违反全天集合契约（native_run_init_utc > 当地 00:00），已剔除出本期 P0">午夜截断剔除</span>` : "";
    const tag = (m.dropped ? ' <span class="pill red">本期掉座</span>'
      : !pv && p0.previous_decided_at_utc && !isWn3 ? ' <span class="pill">新入座</span>'
      : pv && !pv.seated && m.seated ? ' <span class="pill">重新入座</span>' : "") + fdRepPill + pmFiltPill;
    const wn3Pill = isWn3 ? ' <span class="pill det-ai-wn3">AI · 5km · 64成员</span>' : "";
    const fam = m.family || "";
    const maeV = ensMaeMap[fam];
    const maeSrc = ensMaeSrcMap[fam];
    const skillM = ensSkillMap[fam];
    let maeCell = `<td class="mono muted">—</td>`;
    if(maeV != null && isFinite(Number(maeV))){
      const tips = [
        maeSrc === "station" ? "站级收缩 MAE（25d 半衰）"
          : maeSrc === "fleet" ? "全队 MAE 兜底（25d 半衰）"
          : maeSrc === "wn3_det_station" ? "同源 WN3_0P05 站级收缩 MAE"
          : maeSrc === "wn3_det_fleet" ? "同源 WN3_0P05 全队 MAE"
          : "家族 MAE",
      ];
      if(skillM != null && isFinite(Number(skillM))) tips.push(`技能乘子 g_st=${sdN(Number(skillM), 2)}×`);
      if(m.rmse_c != null && isFinite(Number(m.rmse_c))) tips.push(`当档训练 RMSE ${sdTempDiff(Number(m.rmse_c), 2, day)}`);
      const sub = (maeSrc === "fleet" || maeSrc === "wn3_det_fleet") ? `<div class="muted sd-sub">全队</div>` : "";
      maeCell = `<td class="mono" title="${sdEsc(tips.join(" · "))}">${sdTempDiff(Number(maeV), 2, day)}${sub}</td>`;
    } else if(m.rmse_c != null && isFinite(Number(m.rmse_c))){
      const tips = ["当前激活单系统训练 RMSE（待次日重拟补充站级家族 MAE）"];
      if(skillM != null && isFinite(Number(skillM))) tips.push(`技能乘子 g_st=${sdN(Number(skillM), 2)}×`);
      maeCell = `<td class="mono" title="${sdEsc(tips.join(" · "))}">${sdTempDiff(Number(m.rmse_c), 2, day)}<div class="muted sd-sub">RMSE</div></td>`;
    }
    const rawMean = raw && raw.mean_c != null && isFinite(Number(raw.mean_c)) ? Number(raw.mean_c) : null;
    const baseCentre = m.calibrated_centre_c != null && isFinite(Number(m.calibrated_centre_c)) ? Number(m.calibrated_centre_c) : null;
    const dispCentre = (served && ensFinMap[fam] != null && isFinite(Number(ensFinMap[fam]))) ? Number(ensFinMap[fam]) : baseCentre;
    const calOff = (dispCentre != null && rawMean != null) ? dispCentre - rawMean : null;
    const wxNet = Number(ensV17Net[fam] || 0), wxRaw = Number(ensV17Raw[fam] || 0), s3bDed = Number(ensS3bDed[fam] || 0), b3aE = Number(ensB3aMap[fam] || 0), boE = Number(ensBoMap[fam] || 0);
    let calSub = "";
    if(hasEnsV17 && served && dispCentre != null){
      const base60d = rawMean != null ? (dispCentre - wxNet - b3aE - rawMean) : null;
      const base60dTone = (base60d || 0) > 0.005 ? "is-warm" : ((base60d || 0) < -0.005 ? "is-cool" : "is-flat");
      const base60dTip = `60d滚动日历底盘${Math.abs(boE) > 1e-4 ? `（含段/时次修正 ${sdTempSg(boE, 2, day)}）` : ""}`;
      const base60dBadge = rawMean != null
        ? `<span class="sd-wx-tag ${base60dTone}" title="${sdEsc(base60dTip)}">60d${sdTempDiffV(base60d || 0, 2, day)}</span> `
        : "";
      const wxBadge = ensHProt[fam]
        ? `<span class="sd-wx-tag is-prot" title="5km高分集合，免粗网格天气核平移">5km保护</span>`
        : `<span class="sd-wx-tag ${wxNet > 0.005 ? "is-warm" : (wxNet < -0.005 ? "is-cool" : "is-flat")}" title="${sdEsc(`v17.4天气核 ${sdTempSg(wxRaw, 2, day)}${Math.abs(s3bDed) > 1e-3 ? `（同向S3b重叠核销 ${sdTempSg(-s3bDed, 2, day)} → 净移 ${sdTempSg(wxNet, 2, day)}）` : ""}`)}">天气${sdTempDiffV(wxNet, 2, day)}</span>`;
      const b3aBadge = Math.abs(b3aE) > 1e-3 ? ` <span class="sd-wx-tag ${b3aE > 0 ? "is-warm" : "is-cool"}" title="v17.5 B3a 远近端闭日真值残差补偿">B3a${sdTempDiffV(b3aE, 2, day)}</span>` : "";
      calSub = `<div class="muted sd-sub">${rawMean != null ? `原 ${sdTempV(rawMean, 1, day)} · ${base60dBadge}` : ""}${wxBadge}${b3aBadge}</div>`;
    } else {
      calSub = rawMean != null
        ? `<div class="muted sd-sub">原 ${sdTempV(rawMean, 1, day)}${calOff == null ? "" : ` <span class="${calOff > 0 ? "up" : calOff < 0 ? "down" : "flat"}">${sdTempDiffV(calOff, 2, day)}</span>`}</div>`
        : (raw && raw.members != null ? `<div class="muted sd-sub">${raw.members} 成员</div>` : "");
    }
    const cTip = [
      rawMean != null ? `原值均值 ${sdTemp(rawMean, 1, day)}${raw && raw.members != null ? `（${raw.members} 成员）` : ""}` : (isWn3 ? "p0_ngr 第 7 集合家族校准中心（64 成员）" : "最终入池集合中心"),
      baseCentre != null ? `60d单系统校准中心 ${sdTemp(baseCentre, 2, day)}${Math.abs(boE) > 1e-4 ? ` · 段/时次修正 ${sdTempSg(boE, 2, day)}` : ""}` : "",
      hasEnsV17 ? (ensHProt[fam] ? "v17.4：5km高分保护 0.00" : `v17.4天气核：裸移 ${sdTempSg(wxRaw, 2, day)}${Math.abs(s3bDed) > 1e-3 ? ` − S3b同向重叠核销 ${sdTempDiff(s3bDed, 2, day)} ＝ 净移 ${sdTempSg(wxNet, 2, day)}` : ""}`) : "",
      hasEnsV17 && Math.abs(b3aE) > 1e-4 ? `v17.5 B3a段真值补偿：${sdTempSg(b3aE, 2, day)}` : "",
      dispCentre != null ? `最终入 μ_E 中心：${sdTemp(dispCentre, 2, day)}` : "",
    ].filter(Boolean).join(" · ");
    return `<tr class="${isWn3 ? "det-row-wn3" : ""}"${m.dropped ? ' style="opacity:.6"' : ""}><td><b>${sdEsc(isWn3 ? "WeatherNext 3 集合" : m.system_id)}</b>${wn3Pill}${tag}<div class="muted sd-sub">${sdEsc(fam)}</div></td>
      <td class="mono"><div title="${sdEsc(`这一轮（${m.run_cycle || "—"}）：起报的当地时间${newRun ? `；上期 ${sdLocal(pv.run_init_utc, true)}` : ""}`)}">${m.run_init_utc ? sdLocal(m.run_init_utc, true) : "—"}${newRun ? ' <span class="pill">新 run</span>' : ""}</div>${nextRun(m.system_id)}</td>
      <td class="mono">${sdEsc(m.lead_bucket || "—")}</td>
      <td title="${sdEsc(served ? (() => {
        const pr = (G.family_priors || {})[fam];
        return pr != null && isFinite(Number(pr))
          ? `本站实际生效集合权重（先验 ${sdN(100 * Number(pr), 1)}% × 全局 exp(β) 归一化，严格对齐 p0_ngr 集合中心 μ_E）`
          : "分布回归的家族权重（宪章 281，每日拟合），在入座家族里归一";
      })() : weightWhy)}"><div class="sd-wbar${isWn3 ? " sd-wbar-wn3" : ""}"><i style="width:${(100 * (shownW(m) || 0) / wmax).toFixed(1)}%"></i></div><span class="mono">${sdPc(shownW(m))}</span>${served ? "" : pv ? dv(m.weight, pv.weight, 1, "点", 100) : ""}${m.seated || m.dropped ? "" : ' <span class="pill red">未入座</span>'}</td>
      ${maeCell}
      <td class="mono" title="${sdEsc(cTip)}"><b>${sdTemp(dispCentre, 2, day)}</b>${pv ? dv(m.calibrated_centre_c, pv.calibrated_centre_c, 2, "", sdIsF(day) ? 9 / 5 : 1) : ""}${calSub}</td>
      <td class="mono">${runSteps(m.system_id)}</td></tr>`;
  }).join("");
  const W = p0.width || {}, Bg = p0.bridge || {}, CT = G.centre_terms || {};
  const seatedCnt = W.seated != null ? W.seated : allModels.filter(m => m.seated && !m.dropped).length;
  const h2sVal = W.hours_to_settlement != null ? W.hours_to_settlement : G.hours_to_settlement;
  const p0DistMean = p0.stats && p0.stats.mean_c != null && isFinite(Number(p0.stats.mean_c)) ? Number(p0.stats.mean_c) : null;
  const ensHeroVal = served && CT.ensemble_c != null ? CT.ensemble_c : p0.model_center_c;
  const ensHeroPill = ensHeroVal != null
    ? ` <span class="pill" style="background:rgba(59,130,246,.14);color:#2563eb;border:1px solid rgba(59,130,246,.38);font-weight:800;font-size:12.5px;vertical-align:middle" title="${served && CT.ensemble_c != null ? `${seatedCnt} 套集合按本站实际生效权重加权中心 μ_E` : "P0 模型加权中心"}">${served && CT.ensemble_c != null ? `集合中心 μ<sub>E</sub>` : "加权中心"} ${sdTemp(ensHeroVal, 2, day)}</span>`
    : "";
  const centreSummary = served && CT.ensemble_c != null
    ? `${seatedCnt} 套集合加权中心 μ<sub>E</sub> <b style="color:#2563eb;font-size:13px">${sdTemp(CT.ensemble_c, 2, day)}</b> → 叠确定性 F 与物理修正得回归中心 μ ${sdTemp(p0.model_center_c, 2, day)}${p0DistMean != null ? ` → 分桶分布均值 ${sdTemp(p0DistMean, 2, day)}` : ""}`
    : `P0 模型加权温度中心 <b style="color:#2563eb;font-size:13px">${sdTemp(p0.model_center_c, 2, day)}</b>（各模型校准中心的加权值）`;
  const widthSummary = W.lambda != null ? ` · 宽度 λ ${sdN(W.lambda, 2)}` : "";
  const changed = models.filter(m => m.dropped || !m.prev || (m.prev.run_init_utc !== m.run_init_utc)
    || Math.abs((m.weight || 0) - (m.prev.weight || 0)) >= 0.0005).length;
  const vsPrev = p0.previous_decided_at_utc
    ? `<div class="muted sd-sub">箭头＝与上一期 P0（${sdLocal(p0.previous_decided_at_utc, true)}）相比的变化：权重按百分点、中心按 ${sdTempU(day)}；「新 run」＝这家换了起报轮次。${changed ? `本期有 ${changed} 家换了 run 或权重。` : "本期 run 与权重都没变。"}${served ? "权重为本站先验 × 分布回归 exp(β) 的实际生效集合权重。" : changed ? `权重变化原因：${sdEsc(weightWhy)}。` : ""}</div>` : "";
  return `${sdNgrDetTable(day, G)}
    <div class="sd-t">全球集合预报${seatedCnt != null ? ` · 进 P0 的 ${seatedCnt} 套` : ""}${ensHeroPill} <span class="muted" style="font-weight:400;font-size:11.5px">（最新 P0 ${sdLocal(p0.decided_at_utc, true)} · ${sdEsc(p0.version || "")} · 提前量 ${sdEsc(p0.lead_bucket || "—")} · 相位 ${sdEsc(p0.season_bin || "—")}）</span></div>
    ${vsPrev}
    <div class="scroll"><table class="sd-tab"><thead><tr><th>系统</th><th title="起报时次与当地时间；下一轮按本站日内节奏推算（起报与被 P0 用上的当地时间）">run（起报，当地）<div class="muted sd-sub">下一轮</div></th><th>校准提前量</th><th title="分布回归在服务时：本站先验 family_priors × 回归 exp(β) 归一化后的实际生效集合权重（严格对齐 μ_E）；回退时是站点混合（宪章 199/242）的权重">权重</th><th title="站级收缩家族 MAE（25d 半衰，缺站级时用全队 MAE 兜底）；未重拟出家族 MAE 前回退显示单系统激活 RMSE 并显式标注">MAE</th><th title="粗体＝校准中心（加宽核前）；小字＝原始成员均值＋校准偏移">校准中心</th><th title="每一轮的校准中心减这家上一轮的，新的在上（粗体＝最新一轮）">每轮增量</th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="muted sd-sub">${centreSummary} · 模型包络 ${sdEsc((p0.model_envelope || []).join(" ~ "))}${widthSummary} · 入座 ${sdEsc(seatedCnt == null ? "—" : seatedCnt)} 家 · 距结算 ${sdN(h2sVal, 1)} h${
      Bg.lambda != null ? ` · 共识桥 λ ${sdN(Bg.lambda, 2)}、共识中心 ${sdTemp(Bg.consensus_center_c, 2, day)}、中心差 ${sdTempDiff(Bg.center_gap_c, 2, day)}` : ""}</div>`;
}

// ---------------------------------------------------------------------------
// Evidence: radiation shift, TAF, METAR, cloud and rain.
function sdEvidenceCard(title, color, main, details, wide, extra){
  return `<div class="sd-evidence-card${wide ? " sd-evidence-wide" : ""}" style="--c:${color}"><div class="sd-evidence-title">${title}</div><div class="sd-evidence-main">${main}</div><div class="muted sd-sub">${details}</div>${extra || ""}</div>`;
}
// Hourly rain on the precipitation-classification table (user 2026-10-16
// 「逐小时实况对预报和云雨 · 逐小时降水里的降雨用物理协变量里的降水分类评分
// 四维评价」): each paired hour is a hit (a), miss (b), false alarm (c) or
// correct negative (d) -- forecast wet at ≥0.1 mm in the hour, observed wet as
// the card reads it; the four counts only (user 「命中/漏报/空报/正确否定」).
// Hours with an observation only.
const SD_RAIN4 = {a:["降雨命中", "var(--pill-green-fg)", "pc-hit"], b:["降雨漏报", "var(--pill-amber-fg)", "pc-miss"],
  c:["降雨空报", "var(--pill-red-fg)", "pc-false"], d:["降雨正确否定", "var(--muted)", ""]};  // user 「改为降雨命中、降雨空报等」
function sdRain4(pairs){
  const n = {a:0, b:0, c:0, d:0};
  pairs.forEach(x => { x.cell = x.fc ? (x.ob ? "a" : "c") : (x.ob ? "b" : "d"); n[x.cell] += 1; });
  return {...n, n: pairs.length};
}
function sdRain4Line(s){
  const cells = ["a", "b", "c", "d"].map(k => `<span class="sd-r4 ${SD_RAIN4[k][2]}">${SD_RAIN4[k][0]} <b>${s[k]}</b></span>`).join("");
  return `<div class="sd-r4-line" title="${s.n} 个已有实况的小时；预报 ≥0.1 mm 算有雨">${cells}</div>`;
}

// Observed rain per local hour (user 2026-10-09「云雨 · 逐小时降水预报：增加实时的数据显示」),
// from the day's reports: the stamp h covers (h-1:00, h:00], like the
// forecast's hourly sums.  Wet = rain at the station in a report of that
// hour (VC "in the vicinity" is not the station) or an RE group; the amount
// is what a report wrote (ASOS Pnnnn, Taiwan RA AMT), never inferred.
function sdRainObs(day){
  const hours = {}; let lastAt = null, lastWet = null;
  for(const m of (day.metar || [])){
    const [hh, mm] = String(m.local || "").split(":").map(Number);
    if(!Number.isFinite(hh)) continue;
    // A report after 23:00 belongs to the day's last hour, not to 00:00.
    const stamp = mm > 0 ? Math.min(hh + 1, 23) : hh;
    const key = String(stamp).padStart(2, "0");
    const at = hours[key] || (hours[key] = {wet:false, desc:[], mm:null, reports:0});
    const station = (m.weathers || []).filter(w => !/^附近/.test(String(w)));
    const wet = (m.precip && station.length > 0) || (m.recent_precip || []).length > 0;
    at.reports += 1;
    if(wet){ at.wet = true; at.desc.push(`${m.local} ${station.concat(m.recent_precip || []).join(" ")}`); lastWet = `${m.local} ${station.join(" ") || (m.recent_precip || []).join(" ")}`; }
    if(m.precip_1h_mm != null && !/SPECI/.test(String(m.kind))) at.mm = Math.max(at.mm == null ? 0 : at.mm, m.precip_1h_mm);
    lastAt = m.local;
  }
  // MADIS five-minute (US ASOS): the hour's accumulation and its present
  // weather; where it has an hour, its amount is the one shown.
  const M = day.precip_5min && day.precip_5min.available ? day.precip_5min : null;
  if(M) Object.entries(M.hourly || {}).forEach(([key, cell]) => {
    const at = hours[key] || (hours[key] = {wet:false, desc:[], mm:null, reports:0});
    if(cell.mm != null) at.mm = cell.mm;
    if(cell.wet){ at.wet = true; at.desc.push(`5 分钟 ${cell.wx.join(" / ")}`); }
    at.reports = Math.max(at.reports, 1);
  });
  const list = Object.values(hours);
  const mms = list.filter(h => h.mm != null);
  return {hours, reported: list.length > 0, lastAt, lastWet, madis: M,
    wetHours: list.filter(h => h.wet).length, mm: mms.length ? mms.reduce((a, h) => a + h.mm, 0) : null};
}
function sdRainSvg(P, O, S){
  // The canonical series is {"HH": mm}; JS enumerates integer-like keys
  // 10..23 before 00..09, so Object.values would silently move the hours.
  const series = P.hourly_mm;
  if(!series || Array.isArray(series) || typeof series !== "object"
    || Object.keys(series).some(k => !/^(?:[01][0-9]|2[0-3])$/.test(k))
    || Object.values(series).some(v => typeof v !== "number" || !Number.isFinite(v) || v < 0)){
    return `<div class="muted sd-sub">逐小时降水图不可用：小时序列缺失或格式无效。</div>`;
  }
  const hours = Array.from({length:24}, (_, i) => ({hour:String(i).padStart(2,"0"), value:series[String(i).padStart(2,"0")]}));
  if(!Object.keys(series).length) return `<div class="muted sd-sub">逐小时降水图：无小时数据。</div>`;
  const obs = (O || {}).hours || {};
  // JAXA GSMaP_NOW (user 2026-10-15): the hour's satellite rain, its own row.
  const sat = (S && S.hours) || {};
  const W = 640, H = 196, left = 36, right = 12, top = 20, bottom = 110, step = (W-left-right)/24;
  const max = Math.max(0.5, ...hours.map(h => h.value == null ? 0 : h.value), ...Object.values(obs).map(o => o.mm || 0),
    ...Object.values(sat).map(v => (v && v.mm) || 0));
  const y = v => bottom - (bottom-top)*v/max;
  let g = `<text x="${left}" y="12" font-size="11" fill="var(--muted)">降水 mm</text>`;
  [0,max/2,max].forEach(v => {
    g += `<line x1="${left}" x2="${W-right}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)"/><text x="${left-5}" y="${y(v)+4}" text-anchor="end" font-size="10" fill="var(--muted)">${sdN(v,2)}</text>`;
  });
  hours.forEach((h,i) => {
    const x = left+i*step, missing = h.value == null, height = missing ? 3 : Math.max(1,bottom-y(h.value));
    const o = obs[h.hour], half = o && o.mm != null && o.mm > 0;
    g += `<rect data-hour="${h.hour}" x="${x+2}" y="${bottom-height}" width="${half ? (step-4)/2 : step-4}" height="${height}" fill="${missing ? "var(--muted)" : "var(--accent)"}" opacity="${missing ? .35 : .85}"><title>${h.hour}:00（当地）预报 ${missing ? "无数据" : sdN(h.value,2)+" mm"}</title></rect>`;
    if(half){
      const oh = Math.max(1, bottom - y(o.mm));
      g += `<rect x="${x+2+(step-4)/2}" y="${bottom-oh}" width="${(step-4)/2}" height="${oh}" fill="#1c7ed6" opacity=".9"><title>${h.hour}:00 实况报文雨量 ${sdN(o.mm,2)} mm</title></rect>`;
    }
    if(o){
      g += o.wet
        ? `<circle cx="${x+step/2}" cy="${bottom+34}" r="5" fill="#1c7ed6"><title>${h.hour}:00 实况降水：${sdEsc(o.desc.join("；"))}${o.mm != null ? `（报文雨量 ${sdN(o.mm,2)} mm）` : ""}</title></circle>`
        : `<circle cx="${x+step/2}" cy="${bottom+34}" r="2.5" fill="var(--muted)" opacity=".6"><title>${h.hour}:00 实况无降水（${o.reports} 份报文）</title></circle>`;
    }
    if(o && !missing){
      const cell = h.value >= 0.1 ? (o.wet ? "a" : "c") : (o.wet ? "b" : "d");
      g += `<rect x="${x+3}" y="${bottom+62}" width="${step-6}" height="9" rx="2" fill="${SD_RAIN4[cell][1]}" opacity="${cell === "d" ? .35 : .9}"><title>${h.hour}:00 ${SD_RAIN4[cell][0]}（预报 ${sdN(h.value,2)} mm · 实况${o.wet ? "有" : "无"}降水）</title></rect>`;
    }
    const sv = sat[h.hour];
    if(sv && sv.mm != null){
      const tip = `${h.hour}:00 卫星雨量（GSMaP_NOW）${sdN(sv.mm,2)} mm；周围约 30 km 平均 ${sdN(sv.mm_area,2)}；雨量站校正后 ${sdN(sv.mm_gc,2)}`;
      if(sv.mm >= 0.1) g += `<path d="M${x+step/2} ${y(sv.mm)-5} l5 5 l-5 5 l-5 -5 z" fill="#2f9e44"><title>${sdEsc(tip)}</title></path>`;
      g += sv.mm >= 0.1
        ? `<circle cx="${x+step/2}" cy="${bottom+52}" r="5" fill="#2f9e44"><title>${sdEsc(tip)}</title></circle>`
        : `<circle cx="${x+step/2}" cy="${bottom+52}" r="2.5" fill="var(--muted)" opacity=".6"><title>${sdEsc(tip)}</title></circle>`;
    }
    if(i%3===0 || i===23) g += `<line x1="${x+step/2}" x2="${x+step/2}" y1="${bottom}" y2="${bottom+4}" stroke="var(--muted)"/><text x="${x+step/2}" y="${bottom+18}" text-anchor="middle" font-size="11" fill="var(--muted)">${h.hour}:00</text>`;
  });
  g += `<text x="${left-5}" y="${bottom+38}" text-anchor="end" font-size="10" fill="var(--muted)">实况</text>`;
  if(Object.keys(sat).length) g += `<text x="${left-5}" y="${bottom+56}" text-anchor="end" font-size="10" fill="var(--muted)">卫星</text>`;
  g += `<text x="${left-5}" y="${bottom+70}" text-anchor="end" font-size="10" fill="var(--muted)">四格</text>`;
  // The key under the chart, as wrapping HTML (user 2026-10-17 「内容显示不全，细节太多」:
  // the one-line SVG caption ran off the chart's left edge).
  const key = (shape, color, label) => `<span><i class="sd-rk sd-rk-${shape}" style="background:${color}"></i>${label}</span>`;
  const keys = [key("bar", "var(--accent)", "预报"), key("bar", "#1c7ed6", "报文雨量"), key("dia", "#2f9e44", "卫星雨量"),
    key("dot", "#1c7ed6", "本站降水"), key("dot", "#2f9e44", "卫星 ≥0.1 mm")]
    .concat(["a", "b", "c", "d"].map(k => key("sq", SD_RAIN4[k][1], SD_RAIN4[k][0].replace("降雨", "")))).join("");
  return `<div class="scroll"><svg class="sd-rain-svg" role="img" aria-label="逐小时降水预报与实况，横轴为当地00至23时" viewBox="0 0 ${W} ${H}">${g}</svg></div><div class="sd-rain-key">${keys}</div>`;
}
function sdTafCloudDetails(witness){
  const evidence = witness.cloud_evidence || {};
  const note = "TAF 云量由升温时段云量编码换算、加权得到，当前未按高度分层计算。";
  if(evidence.state !== "matched") return `<div>${note}<br>云底分层：未匹配到 P0 引用的原始 TAF，暂不区分。</div>`;
  const layers = evidence.layers || [];
  const names = {FEW:"少云（1–2/8）",SCT:"散云（3–4/8）",BKN:"多云（5–7/8）",OVC:"阴天（8/8）",VV:"垂直能见度"};
  const bands = {below_2km:"低云底（<2 km）", "2_to_6km":"中云底（2–6 km）", at_or_above_6km:"高云底（≥6 km）", unknown:"云底未知", vertical_visibility:"天空遮蔽"};
  const rows = layers.map(l => `<div><b>${sdEsc(bands[l.base_band] || "云底未知")}</b> · ${sdEsc(l.code)} · ${sdEsc(names[l.cover] || l.cover)}${
    l.height_m_agl == null ? " · 高度未报" : ` · ${l.cover === "VV" ? "垂直能见度" : "云底距地面"} ${sdN(l.height_m_agl,0)} m（${sdN(l.height_ft_agl,0)} ft）`}${
    l.convective ? ` · ${sdEsc(l.convective)}（对流云可跨越多个高度层）` : ""}</div>`).join("");
  return `<div>${note}</div>${rows || '<div>本份报文未列可分高度的云层。</div>'}<div>以上为本份 TAF 所列云层，按云底高度分组；未报告的中、高云不代表 0%。</div>`;
}
// Each series' skew, by probability (user 2026-10-10 the card beside the
// radiation card; 2026-10-11 「不要按照均值桶和众数桶为一个桶统计，而是按照概率来
// 区分」): production's mean_mode_skew_reading_v1 as station_day_board.vector_stats
// carries it -- the probability-weighted mean position minus the modal rung, a
// lean only past the production threshold (charter 131 note, 0.20 sigma since
// 2026-10-16), read off the skew reading's payload.  The board only names it.
function sdShape(st){
  const s = st ? st.skew_sign : null;
  if(s == null) return {word: "—", color: "var(--muted)", gap: "", gate: ""};
  const gap = `均值离众数 ${sdSg(st.skew_gap_buckets, 2)} 档`, gate = `门槛 ±${sdN(st.skew_threshold_buckets, 2)}`;
  // A floor day (user 2026-10-16): the mode holds the running observed high,
  // so whatever mass is left sits above it -- 「下界·待涨」, not a lean.
  if(st.skew_floor) return {word: "下界·待涨", color: "#7048e8", gap, gate};
  if(s === 0) return {word: "对称", color: "var(--green)", gap, gate};
  return {word: s < 0 ? "左偏" : "右偏", color: s < 0 ? SD_COL.P0 : "var(--amber)", gap, gate};
}
function sdShapeRule(){
  const sig = typeof SD === "undefined" ? null : SD.skewSigma;
  const t = sig == null ? "生产门槛" : `${sig}σ`;
  return `按概率判：均值位置（按桶概率加权）减众数桶位置，超过当日 ${t} 才算偏——负＝左偏（冷尾长），正＝右偏（暖尾长），否则对称（生产 mean_mode_skew_reading_v1，宪章 55/75/131 同一读数）`;
}
// The fleet's tally (user 2026-10-10 「加一个总的统计：48站点每日的均值桶和众数桶的
// 位置的统计：对称、左偏、右偏分别有多少」): station_day_board.fleet_shape, carried on
// every panel read; counted per event date, big numbers on the day's word.
function sdFleetShape(F){
  const SD_SHAPE_KEYS = [["symmetric","对称","var(--green)"], ["left","左偏",SD_COL.P0], ["right","右偏","var(--amber)"], ["floor","下界·待涨","#7048e8"]];
  if(!F || F.error) return F && F.error ? `<div class="card muted sd-sub" style="margin:8px 0">全队偏态统计读取失败：${sdEsc(F.error)}</div>` : "";
  const days = (F.days || []).filter(d => d.station_days > 0);
  if(!days.length) return "";
  const series = [["P0","P0"], ["P1","P1"], ["MKT","市场"]];
  const blocks = days.map(d => {
    const C = d.counts || {}, H = C.HEAD || {};
    const tiles = SD_SHAPE_KEYS.map(([k, w, c]) => `<div class="sd-fs-tile" style="--c:${c}"><b>${H[k] || 0}</b><span>${w}</span></div>`).join("");
    const rows = series.filter(([k]) => C[k] && (C[k].symmetric + C[k].left + C[k].right + (C[k].floor || 0)) > 0).map(([k, label]) =>
      `<b style="color:${SD_COL[k]}">${label}</b>${SD_SHAPE_KEYS.map(([x, w]) => `<span>${w} ${C[k][x] || 0}</span>`).join("")}`).join("");
    const skewed = SD_SHAPE_KEYS.slice(1).map(([k, w, c]) => {
      const list = (d.rows || []).filter(r => {
        const v = (r.signs || {})[r.head_stage], fl = (r.floors || {})[r.head_stage];
        return k === "floor" ? !!fl : !fl && v != null && (k === "left" ? v < 0 : v > 0);
      });
      return list.length ? `<div><b style="color:${c}">${w}</b> ${list.map(r => `<button type="button" class="lc-st-link" onclick="sdJumpToStation('${sdEsc(r.station_id)}')">${sdEsc(r.name || r.station_id)}</button> <span class="muted">${sdEsc(r.station_id)}·${sdEsc(r.head_stage)} ${sdSg((r.gaps || {})[r.head_stage], 2)}档</span>`).join("、")}</div>` : "";
    }).join("");
    return `<div class="sd-fs-day"><div class="sd-fs-date">${sdEsc(d.event_date.slice(5))} <span class="muted sd-sub">${d.station_days} 站</span></div>
      <div class="sd-fs-tiles">${tiles}</div>
      <div class="sd-shape-rows">${rows}</div>
      ${skewed ? `<details class="sd-sub"><summary class="muted">偏的站</summary>${skewed}</details>` : ""}</div>`;
  }).join("");
  return `<div class="card" style="margin:8px 0"><div class="sd-t" title="每站当地今日与明日；大数字＝当日口径（宪章 260：P1＞P0）；${sdShapeRule()}；市场＝常驻每轮提交的盘口快照；${sdEsc(sdLocal(F.built_at_utc, true))} 读">全队 ${F.stations || "—"} 站 · 偏态（均值对众数）</div><div class="sd-fs-days">${blocks}</div></div>`;
}
// The lean's hit rate over time (user 2026-10-16 「向前统计真值“判对率”，并用图表看
// 趋势」): board_readings._skew_call_trend's daily counts, pooled here into the
// running total since trend_since (solid) and the last 7 event days (faint);
// model in the stage's colour, the market dashed.  Counts only -- no rule is
// computed on the board.
function sdSkewTrend(st, since){
  const T = st.trend || [];
  if(T.length < 2) return "";
  const W = 560, Hh = 170, L = 34, R = 8, Tp = 10, B = 22, lo = 0.4, hi = 1.0;
  const x = i => L + (W - L - R) * (T.length === 1 ? 0 : i / (T.length - 1));
  const y = v => Tp + (Hh - Tp - B) * (1 - (Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo));
  const series = src => {
    let cr = 0, cc = 0; const cum = [], roll = [];
    T.forEach((d, i) => {
      const s = d[src] || {}; cr += s.right || 0; cc += s.called || 0;
      cum.push(cc ? cr / cc : null);
      let r7 = 0, c7 = 0;
      for(let j = Math.max(0, i - 6); j <= i; j++){ const t = T[j][src] || {}; r7 += t.right || 0; c7 += t.called || 0; }
      roll.push(c7 >= 10 ? r7 / c7 : null);
    });
    return {cum, roll, n: cc, last: cum[cum.length - 1]};
  };
  const line = (vals, col, attrs) => {
    const pts = vals.map((v, i) => v == null ? null : `${x(i).toFixed(1)},${y(v).toFixed(1)}`).filter(Boolean);
    return pts.length > 1 ? `<polyline points="${pts.join(" ")}" fill="none" stroke="${col}" ${attrs}/>` : "";
  };
  const M = series("model"), K = series("market"), col = SD_COL[st.stage];
  let g = "";
  [0.5, 0.6, 0.7, 0.8, 0.9, 1.0].forEach(v => {
    g += `<line x1="${L}" x2="${W - R}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}" stroke="var(--border)" ${v === 0.5 ? 'stroke-dasharray="2 3"' : 'opacity=".5"'}/>`
      + `<text x="${L - 4}" y="${(y(v) + 3).toFixed(1)}" text-anchor="end" font-size="9" fill="var(--muted)">${Math.round(100 * v)}%</text>`;
  });
  const step = Math.max(1, Math.ceil(T.length / 8));
  // The last day is always labelled; a step label too close to it is dropped.
  T.forEach((d, i) => { if((i % step === 0 && T.length - 1 - i >= step / 2) || i === T.length - 1) g += `<text x="${x(i).toFixed(1)}" y="${Hh - 6}" text-anchor="middle" font-size="9" fill="var(--muted)">${sdEsc(String(d.event_date).slice(5))}</text>`; });
  g += line(M.roll, col, 'stroke-width="1" opacity=".45"') + line(K.roll, SD_COL.MKT, 'stroke-width="1" opacity=".45" stroke-dasharray="4 3"')
    + line(M.cum, col, 'stroke-width="2.2"') + line(K.cum, SD_COL.MKT, 'stroke-width="2" stroke-dasharray="5 3"');
  T.forEach((d, i) => {
    const m = d.model || {}, k = d.market || {};
    g += `<rect x="${(x(i) - 3).toFixed(1)}" y="${Tp}" width="6" height="${Hh - Tp - B}" fill="transparent"><title>${sdEsc(d.event_date)}：模型 判 ${m.called || 0}/${m.off || 0}、对 ${m.right || 0}${m.floor ? `、下界日 ${m.floor}` : ""}；市场 判 ${k.called || 0}/${k.off || 0}、对 ${k.right || 0}${k.floor ? `、下界日 ${k.floor}` : ""}${M.cum[i] == null ? "" : `；累计判对 模型 ${(100 * M.cum[i]).toFixed(1)}%`}${K.cum[i] == null ? "" : ` 市场 ${(100 * K.cum[i]).toFixed(1)}%`}</title></rect>`;
  });
  const pc = v => v == null ? "—" : (100 * v).toFixed(1) + "%";
  return `<div class="sd-sk-col"><div class="sd-fs-date" style="color:${col}">${sdEsc(st.stage)} <span class="muted sd-sub">累计判对 模型 <b style="color:${col}">${pc(M.last)}</b>（${M.n}） · 市场 <b style="color:${SD_COL.MKT}">${pc(K.last)}</b>（${K.n}）</span></div>
    <svg class="sd-svg" viewBox="0 0 ${W} ${Hh}" preserveAspectRatio="xMinYMin meet" role="img" aria-label="${sdEsc(st.stage)} 偏斜判对率趋势，自 ${sdEsc(since || "")} 起">${g}</svg></div>`;
}
// Settled history, by production's rules (user 2026-10-11 「前端显示增加众数和均值桶的
// 命中率：模型对市场统计显示和偏斜站日，真值落在哪一侧显示（按照生产现有口径）」):
// board_readings.skew_truth_side as station_day_board.skew_history carries it --
// read, never computed here.
function sdSkewHistory(H){
  // Filter out retired P0-M (charter 283) and keep only active stages (P0, P1).
  const stages = ((H && H.stages) || []).filter(st => {
    const s = String((st && st.stage) || "").toUpperCase();
    return s && s !== "P0-M" && s !== "P0M";
  });
  if(!H || !stages.length) return "";
  const pc = v => v == null ? "—" : (100 * v).toFixed(1) + "%";
  const pt = v => v == null ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(100 * v).toFixed(1);
  const p0 = v => v == null ? "—" : Math.round(100 * v) + "%";
  const skewWord = {left: "左偏", symmetric: "对称", right: "右偏", floor: "下界·待涨"};
  const srcWord = {model: "模型", market: "市场"};

  // Core summary: mode hit rate (ours vs market) + off-mode lean call hit rate, P0 & P1 only.
  const sumCards = stages.map(st => {
    const a = (st.hits || []).find(x => x.group === "all") || {}, m = a.mode || {}, ci = m.ci || [];
    const sure = ci.length === 2 && (ci[0] > 0 || ci[1] < 0);
    const call = src => ((st.calls || []).find(c => c.source === src) || {}).hit_rate;
    return `<div class="card" title="众数桶命中 模型 − 同一时刻市场 ${pt(m.diff)} 点，95% 区间 ${ci.length ? pt(ci[0]) + " ～ " + pt(ci[1]) : "—"}；判偏对＝真值离开众数时，判出的左/右偏说中一侧的比例（模型 / 市场）">
      <div class="muted">${sdEsc(st.stage)} 众数命中 <span class="sd-sub">（${st.station_days} 站日）</span></div>
      <div class="mono" style="font-size:24px;font-weight:700;line-height:1.3"><span style="color:${SD_COL[st.stage]}">${p0(m.model)}</span> <span class="muted" style="font-size:14px">对市场</span> <span style="color:${SD_COL.MKT}">${p0(m.market)}</span></div>
      <div class="muted sd-sub">差 <b class="${sure ? (m.diff < 0 ? "down" : "up") : "muted"}">${pt(m.diff)}</b> 点 · 判偏对 ${p0(call("model"))} / ${p0(call("market"))}</div></div>`;
  }).join("");

  // Target bucket hit rate by skew: left -> mode-1, symmetric -> mode, right -> mode+1.
  const AIM = [["left", 0, "左偏", "众数−1"], ["symmetric", 1, "对称", "众数"], ["right", 2, "右偏", "众数+1"]];
  const adjCards = AIM.map(([k, j, word, aim]) => {
    const side = (st, src) => (st.sides || []).find(r => r.source === src && r.skew === k && r.adjacent_hit);
    const lines = stages.map(st => {
      const m = side(st, "model"), q = side(st, "market");
      if(!m && !q) return "";
      const tip = (x, who) => x ? `${who} ${x.n} 站日：众数−1 ${pc(x.adjacent_hit[0])} / 众数 ${pc(x.adjacent_hit[1])} / 众数+1 ${pc(x.adjacent_hit[2])}` : `${who} 无`;
      return `<div class="mono" title="${sdEsc(tip(m, "模型") + "；" + tip(q, "市场"))}"><span class="muted">${sdEsc(st.stage)}</span> <b style="color:${SD_COL[st.stage]}">${m ? p0(m.adjacent_hit[j]) : "—"}</b> <span class="muted">对</span> <b style="color:${SD_COL.MKT}">${q ? p0(q.adjacent_hit[j]) : "—"}</b></div>`;
    }).join("");
    return lines ? `<div class="card" title="真值落在${aim}桶的比例：模型按模型自己的偏态、市场按市场自己的偏态分组，下界日不计；悬停各行看三桶全部"><div class="muted">${word} · 真值在${aim}</div><div style="font-size:18px;line-height:1.5">${lines}</div></div>` : "";
  }).join("");

  // Folded details: trend chart (P0/P1) + two compact tables (lean call stats + skew-grouped hit rate).
  const skewRows = stages.map(st => ["left", "symmetric", "right", "floor"].map((k, i) => {
    const cell = src => {
      const x = (st.sides || []).find(r => r.source === src && r.skew === k);
      return x ? `<td class="mono muted" title="占该来源站日 ${pc(x.share)}">${x.n}</td><td class="mono"><b>${pc(x.mode_hit)}</b></td><td class="mono"><b>${pc(x.mean_hit)}</b></td>`
        : `<td class="mono muted">—</td><td></td><td></td>`;
    };
    return `<tr><td>${i === 0 ? `<b style="color:${SD_COL[st.stage]}">${sdEsc(st.stage)}</b>` : ""}</td><td>${skewWord[k]}</td>${cell("model")}${cell("market")}</tr>`;
  }).join("")).join("");
  const callRows = stages.map(st => (st.calls || []).map((c, i) => {
    const ci = c.hit_ci || [];
    return `<tr><td>${i === 0 ? `<b style="color:${SD_COL[st.stage]}">${sdEsc(st.stage)}</b>` : ""}</td>
      <td><b style="color:${c.source === "model" ? SD_COL[st.stage] : SD_COL.MKT}">${srcWord[c.source] || sdEsc(c.source)}</b></td>
      <td class="mono" title="离开众数的站日 ${c.off_mode}，其中判出左偏或右偏 ${c.called}"><b>${pc(c.called_share)}</b> <span class="muted">${c.called}/${c.off_mode}</span></td>
      <td class="mono" title="判右偏且真值在众数上方、或判左偏且在下方；95% 区间 ${ci.length ? pc(ci[0]) + " ～ " + pc(ci[1]) : "—"}（按事件日重抽样）"><b>${pc(c.hit_rate)}</b></td>
      <td class="mono" title="三态读数与真值落在哪一侧的互信息（bit）">${c.mi_bits == null ? "—" : c.mi_bits.toFixed(3)}</td>
      <td class="mono muted" title="众数压在已测下界上的站日：单列、不计入前面三列">${c.floor_days == null ? "—" : `${c.floor_days} <span>（${pc(c.floor_share)}）</span>`}</td></tr>`;
  }).join("")).join("");
  const trendBlock = stages.some(st => (st.trend || []).length > 1)
    ? `<div class="muted sd-sub" title="粗线＝自 ${sdEsc(H.trend_since || "")} 起累计判对率，细线＝最近 7 个事件日（判出 ≥10 才画）；实线＝模型，虚线＝市场">判对率趋势（自 ${sdEsc(String(H.trend_since || "").slice(5))} 起）</div>
       <div class="sd-sk-grid">${stages.map(st => sdSkewTrend(st, H.trend_since)).join("")}</div>` : "";
  const open = SD.histOpen !== false;
  return `<details class="card" style="margin:8px 0"${open ? " open" : ""} ontoggle="SD.histOpen=this.open">
    <summary class="sd-t" title="${sdShapeRule()}；P0 取 P1 接手前末份，P1 取首份；市场＝同一时刻（60 分钟内）常驻提交的盘口；${sdEsc(sdLocal(H.computed_at_utc, true))} 算">历史 · 偏态与命中（P0 / P1） <span class="muted sd-sub">已结算 ${sdEsc(String(H.since || "").slice(5))}～${sdEsc(String(H.until || "").slice(5))} · ${H.event_days} 天${H.summary_complete === false ? " · 回填中" : ""}</span></summary>
    <div class="grid g${stages.length >= 2 ? 2 : 1}">${sumCards}</div>
    ${adjCards ? `<div class="grid g3" style="margin-top:8px">${adjCards}</div>` : ""}
    <details class="sd-sub" style="margin-top:8px"><summary class="muted">趋势与明细</summary>
      ${trendBlock}
      ${callRows ? `<div class="muted sd-sub" style="margin-top:8px">判左偏 / 右偏能力（仅离开众数站日；门槛 ${H.threshold_sigma == null ? "—" : H.threshold_sigma + "σ"}）</div>
      <div class="scroll"><table class="sd-tab sd-sk-hit"><thead><tr><th>阶段</th><th>来源</th><th>判出偏斜</th><th>判对率</th><th>信息量 bit</th><th>下界日</th></tr></thead><tbody>${callRows}</tbody></table></div>` : ""}
      <div class="muted sd-sub" style="margin-top:8px">按偏斜分组的众数 / 均值桶命中率（模型按模型偏斜、市场按市场偏斜）</div>
      <div class="scroll"><table class="sd-tab sd-sk-hit"><thead><tr><th rowspan="2">阶段</th><th rowspan="2">偏斜</th><th colspan="3" style="color:var(--text)">模型</th><th colspan="3" style="color:${SD_COL.MKT}">市场</th></tr>
        <tr><th>站日</th><th>众数桶</th><th>均值桶</th><th>站日</th><th>众数桶</th><th>均值桶</th></tr></thead><tbody>${skewRows}</tbody></table></div>
    </details>
  </details>`;
}
// Landed minus a price, with its event-day interval: k = "" (the market's
// reference), "ask" (the best ask, what a buy paid), "mid" (the raw two-sided
// mid of the same book); "3" for the mode ±1.
function sdAgreeEdge(x, k, three){
  const pt = v => v == null ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(100 * v).toFixed(1);
  const t = three ? "3" : "";
  if(!x) return `<span class="muted">—</span>`;
  const quoted = k === "ask" || k === "mid", name = {ask: "卖一", mid: "中价"}[k] || "市场参考价";
  const hit = quoted ? x["hit_" + k + t] : x["hit" + t], price = quoted ? x[k + t] : x["said_market" + t];
  if(hit == null || price == null) return `<span class="muted">—</span>`;
  const ci = (quoted ? x["over_" + k + t + "_ci"] : x["over_market" + t + "_ci"]) || [], d = hit - price;
  const sure = ci.length === 2 && (ci[0] > 0 || ci[1] < 0);
  return `<span class="mono${sure ? (d > 0 ? " up" : " down") : " muted"}" title="命中 ${(100 * hit).toFixed(1)}% − ${name} ${(100 * price).toFixed(1)}%${quoted ? `（有${name}的 ${x["n_" + k + t] || 0} 次）` : ""}，按事件日自助 95% 区间 ${ci.length ? pt(ci[0]) + " ～ " + pt(ci[1]) : "—"}">${pt(d)}${sure ? "" : " ·"}</span>`;
}
// Where our mode and the market's agree (user 2026-10-15 「首次：模型的众数桶和
// 市场的众数桶为同一桶的时候的真值的命中率有多少」「还有时间轴维度、首次、第二次、
// 最后一次」): board_readings.mode_agreement as station_day_board carries it --
// read, never computed here.
function sdModeAgreement(A){
  if(!A || typeof currentModelReading!=="function" || !currentModelReading(A) || !((A.first_paired||{}).n))
    return `<div class="card muted">当前版本待积累：尚无模型、同期盘口与闭日真值的配对样本。</div>`;
  if(!(A.picks || []).length) return "";
  const pc = v => v == null ? "—" : (100 * v).toFixed(1) + "%";
  const p0 = v => v == null ? "—" : Math.round(100 * v) + "%";
  // 「最后一次」 left (user 2026-10-21): only settlement says which episode was
  // the last, so it picked the right buckets by hindsight; every episode,
  // counted as it began, is what could have been traded.
  const word = {first: "首次同桶", second: "第二次同桶", every: "全部同桶段"};
  const col = {first: SD_COL.P0, second: SD_COL.P0, every: SD_COL.P1};
  const F = A.first_paired || {};
  const cards = A.picks.map(k => {
    const a = k.all || {}, ci = a.hit_ci || [];
    return `<div class="card" title="95% 区间 ${ci.length ? pc(ci[0]) + " ～ " + pc(ci[1]) : "—"}；${a.event_days || 0} 个事件日；站日占比 ${pc(k.share_of_days)}">
      <div class="muted">${word[k.pick] || sdEsc(k.pick)}</div>
      <div class="big" style="color:${col[k.pick]}">${pc(a.hit)}</div>
      <div class="muted sd-sub">${k.station_days} 站日 · 距结算中位 ${a.median_hours == null ? "—" : Number(a.median_hours).toFixed(0) + "h"}</div>
      <div class="muted sd-sub">中价 ${p0(a.mid)}，命中−中价 ${sdAgreeEdge(a, "mid")} · 卖一 ${p0(a.ask)}，命中−卖一 ${sdAgreeEdge(a, "ask")}</div>
      <div class="muted sd-sub" title="众数及左右各一桶（边缘桶时两桶）">±1 桶 ${pc(a.hit3)} · 中价合计 ${p0(a.mid3)}，${sdAgreeEdge(a, "mid", true)} · 卖一合计 ${p0(a.ask3)}，${sdAgreeEdge(a, "ask", true)}</div>
      ${k.pick === "every" ? `<div class="muted sd-sub">每个同桶段按开始时刻记一次，当时就能知道</div>` : ""}</div>`;
  }).join("");
  const groups = [];
  A.picks.forEach(k => (k.slices || []).forEach(x => {
    if(!groups.some(g => g[0] === x.group && g[1] === x.slice)) groups.push([x.group, x.slice]);
  }));
  const order = ["提前量", "阶段", "结算单位", "同桶次数"];
  groups.sort((a, b) => order.indexOf(a[0]) - order.indexOf(b[0]));
  const rows = groups.map(([g, sl], i) => `<tr><td>${i === 0 || groups[i - 1][0] !== g ? sdEsc(g) : ""}</td><td>${sdEsc(sl)}</td>${A.picks.map(k => {
    const x = (k.slices || []).find(r => r.group === g && r.slice === sl);
    return x ? `<td class="mono" title="我方说 ${p0(x.said_ours)} · 中价 ${p0(x.mid)} · 卖一 ${p0(x.ask)}">${pc(x.hit)}</td><td>${sdAgreeEdge(x, "mid")}</td><td class="mono">${pc(x.hit3)}</td><td>${sdAgreeEdge(x, "mid", true)}</td><td class="mono muted">${x.n}</td>`
      : `<td class="mono muted">—</td><td></td><td class="mono muted">—</td><td></td><td class="mono muted">—</td>`;
  }).join("")}</tr>`).join("");
  const dates = [...new Set(A.picks.flatMap(k => (k.daily || []).map(d => d.event_date)))].sort();
  // Every episode by stage and by hours to settlement, landed against the ask
  // it could have been bought at (user 2026-10-21 「按阶段/距结算分档，命中对卖一」).
  const E = A.picks.find(k => k.pick === "every");
  const sg = v => v == null ? "—" : (v >= 0 ? "+" : "−") + Math.abs(100 * v).toFixed(1) + " 点";
  const everyTable = E ? `<div class="scroll" style="margin-top:6px"><table class="sd-tab"><thead><tr><th>全部同桶段</th><th>按开始时</th><th>段数</th><th>命中</th><th>卖一</th><th title="真值命中率 − 买入时的平均卖一；负数＝按卖一买入是亏的">命中 − 卖一</th></tr></thead><tbody>${
    ["阶段", "提前量"].flatMap(g => (E.slices || []).filter(x => x.group === g).map((x, i) => `<tr><td>${i === 0 ? (g === "提前量" ? "距结算" : g) : ""}</td><td>${sdEsc(x.slice)}</td><td class="mono">${x.n_ask || 0}</td><td class="mono">${pc(x.hit_ask)}</td><td class="mono">${pc(x.ask)}</td><td class="mono"${x.hit_ask != null && x.ask != null && x.hit_ask - x.ask < 0 ? ' style="color:var(--pill-red-fg)"' : ""}>${x.hit_ask == null || x.ask == null ? "—" : sg(x.hit_ask - x.ask)}</td></tr>`)).join("")
  }</tbody></table></div>` : "";
  const trend = typeof trendChart === "function" ? trendChart({title: "同桶真值命中率（按事件日）", sub: "首次 / 第二次 / 全部同桶段",
    dates, fmt: v => Math.round(100 * v) + "%", width: 640,
    series: A.picks.map(k => {
      const m = Object.fromEntries((k.daily || []).map(d => [d.event_date, d.hit]));
      return {name: (word[k.pick] || k.pick).replace("同桶", ""), values: dates.map(d => m[d] ?? null)};
    })}) : "";
  // The summary (user 2026-10-17, after 「极简！」): each pick's hit rate beside
  // the price it was paid at, who moved onto the common bucket, one trend;
  // every former card line, table and ledger folded under 「明细」.
  const conv = (A.converge || []).filter(c => c.mover === "model" || c.mover === "market");
  const mini = (label, color, x, sub, tip) => `<div class="card" title="${sdEsc(tip || "")}"><div class="muted">${label}</div>
    <div class="big" style="color:${color}">${pc(x.hit)}</div>
    <div class="muted sd-sub">中价 ${p0(x.mid)} · 卖一 ${p0(x.ask)} · ${sub}</div></div>`;
  const sumCards = A.picks.map(k => mini(word[k.pick] || sdEsc(k.pick), col[k.pick], k.all || {},
      k.pick === "every" ? `${k.episodes || 0} 段 · ${k.station_days} 站日` : `${k.station_days} 站日`,
      k.pick === "every" ? "每个同桶段按开始时刻记一次（当时就能知道），不挑哪一段" : ""))
    .concat(conv.map(c => mini(c.mover === "model" ? "模型 → 市场" : "市场 → 模型", c.mover === "model" ? SD_COL.P1 : SD_COL.MKT,
      c.every || {}, `${(c.every || {}).n || 0} 次`, c.mover === "model" ? "市场众数不动，我方众数移到市场众数上" : "我方众数不动，市场众数移到我方众数上"))).join("");
  const open = SD.agreeOpen !== false;
  return `<details class="card" style="margin:8px 0"${open ? " open" : ""} ontoggle="SD.agreeOpen=this.open">
    <summary class="sd-t" title="我方众数与市场众数同桶时的真值命中率（${sdEsc(sdLocal(A.computed_at_utc || ""))}）">众数同桶命中率 <span class="muted sd-sub">${sdEsc(A.since || "")}..${sdEsc(A.through || "")} · ${A.event_days || 0} 日</span></summary>
    <div class="grid g3">${sumCards}</div>
    ${everyTable}
    <div class="muted sd-sub" title="每个站日首个有盘口时刻">首配对：我方 ${pc(F.ours_hit)} · 市场 ${pc(F.market_hit)}（${F.n || 0} 站日）</div>
    ${trend}
    <details class="sd-sub"><summary class="muted">明细</summary>
    <div class="grid g3">${cards}</div>
    <div class="scroll"><table class="sd-tab"><thead><tr><th>维度</th><th>切片（按同桶开始时）</th>${A.picks.map(k => `<th>${word[k.pick] || sdEsc(k.pick)}</th><th title="命中 − 中价">−中价</th><th>±1 桶</th><th title="±1 桶命中 − 三桶中价合计">−中价</th><th>站日</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>
    ${sdAgreeLedger(A)}
    ${sdModeConverge(A)}
    </details>
  </details>`;
}
// The per-trade ledger (user 2026-10-15 「你不要用平均数」「加」): one share of
// the agreed bucket at each episode's own mid / best ask, summed by entry price.
function sdAgreeLedger(A){
  const groups = [];
  (A.picks || []).filter(k => k.ledger).forEach(k =>
    groups.push([{first: "首次同桶", second: "第二次同桶", every: "全部同桶段"}[k.pick] || k.pick, k.ledger]));
  (A.converge || []).filter(c => (c.mover === "model" || c.mover === "market") && c.ledger_first).forEach(c =>
    groups.push([c.mover === "model" ? "首次 · 模型 → 市场" : "首次 · 市场 → 模型", c.ledger_first]));
  if(!groups.length) return "";
  const usd = v => v == null ? "—" : Number(v).toFixed(2);
  const pnl = v => v == null ? "—" : `<span class="mono ${v > 0 ? "up" : v < 0 ? "down" : "muted"}">${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(2)}</span>`;
  const band = b => `${b.lo.toFixed(2)}–${b.hi.toFixed(2)}`;
  const cells = (L, lo) => {
    const b = (L.bands || []).find(r => r.lo === lo);
    return b ? `<td class="mono">${b.trades}</td><td class="mono">${b.hits}</td><td class="mono">${usd(b.paid)}</td><td>${pnl(b.profit)}</td>`
      : `<td class="mono muted">—</td><td></td><td></td><td></td>`;
  };
  const tables = groups.map(([name, L]) => {
    const los = [...new Set(["mid", "ask"].flatMap(k => ((L[k] || {}).bands || []).map(b => b.lo)))].sort((a, b) => a - b);
    const spans = Object.fromEntries(["mid", "ask"].flatMap(k => ((L[k] || {}).bands || []).map(b => [b.lo, band(b)])));
    const total = k => { const T = L[k] || {}; return `<td class="mono"><b>${T.trades || 0}</b></td><td class="mono"><b>${T.hits || 0}</b></td><td class="mono"><b>${usd(T.paid)}</b></td><td><b>${pnl(T.profit)}</b></td>`; };
    return `<div class="sd-t" style="margin-top:6px">${sdEsc(name)}</div><div class="scroll"><table class="sd-tab"><thead>
      <tr><th rowspan="2">买入价</th><th colspan="4">按中价买</th><th colspan="4">按卖一买（吃单实付）</th></tr>
      <tr><th>笔</th><th>中</th><th>付出</th><th>盈亏</th><th>笔</th><th>中</th><th>付出</th><th>盈亏</th></tr></thead><tbody>
      ${los.map(lo => `<tr><td class="mono">${spans[lo]}</td>${cells(L.mid || {}, lo)}${cells(L.ask || {}, lo)}</tr>`).join("")}
      <tr><td><b>合计</b></td>${total("mid")}${total("ask")}</tr></tbody></table></div>`;
  }).join("");
  return `<details class="sd-sub" open><summary class="sd-t" title="每次同桶按当时自己的价格买 1 股、结算收回 1 或 0，按买入价分档逐笔加总，不取平均；只计当时盘口有该价的那几次">逐笔记账：每次买 1 股，按买入价分档（美元）</summary>${tables}</details>`;
}
// Who moved onto the common bucket (user 2026-10-15 「统计模型的众数桶向市场的众数桶
// 靠拢，和市场的众数桶向模型的众数桶靠拢的真值的命中率，也是时间轴维度」).
function sdModeConverge(A){
  const C = A.converge || [];
  if(!C.length) return "";
  const pc = v => v == null ? "—" : (100 * v).toFixed(1) + "%";
  const word = {model: "模型 → 市场", market: "市场 → 模型", both: "两边一起换", start: "开盘即同桶"};
  const tip = {model: "市场众数不动，我方众数移到市场众数上", market: "我方众数不动，市场众数移到我方众数上",
               both: "两边众数同时换到同一新桶", start: "站日第一个有盘口的时刻两边就同桶"};
  const col = {model: SD_COL.P1, market: SD_COL.MKT, both: "var(--muted)", start: "var(--muted)"};
  const edge = (x, three, k) => sdAgreeEdge(x, k || "mid", three);
  const cards = C.filter(c => c.mover === "model" || c.mover === "market").map(c => {
    const e = c.every || {}, f = c.first || {};
    return `<div class="card" title="${tip[c.mover]}">
      <div class="muted">${word[c.mover]}</div>
      <div class="big" style="color:${col[c.mover]}">${pc(e.hit)}</div>
      <div class="muted sd-sub">中价 ${pc(e.mid)} · 命中−中价 ${edge(e)} · 卖一 ${pc(e.ask)} · ${edge(e, false, "ask")} · ${e.n || 0} 次 / ${e.station_days || 0} 站日</div>
      <div class="muted sd-sub">±1 桶 ${pc(e.hit3)} · 中价合计 ${pc(e.mid3)} · ${edge(e, true)} · 卖一合计 ${pc(e.ask3)} · ${edge(e, true, "ask")}</div>
      <div class="muted sd-sub">首次同桶即此：${pc(f.hit)}（中价 ${pc(f.mid)} · ${edge(f)}；±1 桶 ${pc(f.hit3)} · ${edge(f, true)} · ${f.n || 0} 站日）</div></div>`;
  }).join("");
  const bands = [];
  // The backend lists the bands nearest first; keep that order.
  C.forEach(c => (c.slices || []).forEach(x => { if(x.group === "提前量" && !bands.includes(x.slice)) bands.push(x.slice); }));
  const table = scope => `<div class="scroll"><table class="sd-tab"><thead><tr><th>距结算（靠拢时）</th>${C.map(c =>
      `<th title="${tip[c.mover]}">${word[c.mover]}</th><th title="命中 − 中价">−中价</th><th>±1 桶</th><th title="±1 桶命中 − 三桶中价合计">−中价</th><th>次</th>`).join("")}</tr></thead><tbody>${bands.map(b =>
      `<tr><td>${sdEsc(b)}</td>${C.map(c => {
        const x = (c.slices || []).find(r => r.group === "提前量" && r.slice === b && r.scope === scope);
        return x ? `<td class="mono">${pc(x.hit)}</td><td>${edge(x)}</td><td class="mono">${pc(x.hit3)}</td><td>${edge(x, true)}</td><td class="mono muted">${x.n}</td>`
          : `<td class="mono muted">—</td><td></td><td></td><td></td><td></td>`;
      }).join("")}</tr>`).join("")}</tbody></table></div>`;
  const dates = [...new Set(C.flatMap(c => (c.daily || []).map(d => d.event_date)))].sort();
  const trend = typeof trendChart === "function" ? trendChart({title: "靠拢后真值命中率（按事件日）", sub: "模型 → 市场 / 市场 → 模型",
    dates, fmt: v => Math.round(100 * v) + "%", width: 640,
    series: C.filter(c => c.mover === "model" || c.mover === "market").map(c => {
      const m = Object.fromEntries((c.daily || []).map(d => [d.event_date, d.hit]));
      return {name: word[c.mover], values: dates.map(d => m[d] ?? null)};
    })}) : "";
  return `<div class="sd-t" style="margin-top:10px" title="每次同桶开始时，与上一个有盘口的时刻比：谁的众数移动了；−中价＝真值命中 − 同一盘口的买卖中价（±1 桶为三桶中价合计；卡片另列卖一＝吃单实付价），带 · 的区间跨零">谁向谁靠拢</div>
    <div class="grid g3">${cards}</div>
    <div class="muted sd-sub">每一次靠拢（一个站日可有多次）</div>${table("every")}
    <details class="sd-sub"><summary class="muted">只看各站日的首次同桶</summary>${table("first")}</details>
    ${trend}`;
}
// 市场趋势 in place of the skew card (user 2026-11-06 「这个卡片内容改为"市场趋势"，即市场往冷走还是往暖走，
// 市场众数桶、均值、中位数的变化、市场质量概率的变化趋势」): from the market's own snapshots (market.trend):
// the mean's move over the last 3 hours names the direction (±0.1°C), then the mode bucket and its
// probability, the mean and the median, first snapshot / 3 h ago / now, and the mean on a small curve.
const SD_MKT_TREND_HOURS = 3, SD_MKT_TREND_GATE = 0.1;
function sdMarketTrendCard(day){
  const tr = ((day.market || {}).trend || []).filter(p => p && p.vector && p.at_utc);
  const axis = day.axis || [];
  if(!tr.length || !axis.length) return sdEvidenceCard("市场趋势", SD_COL.MKT, "<b>无读数</b>", "暂无市场盘口快照");
  const centre = Object.fromEntries(axis.map(r => [r.bucket, r.centre_c]));
  const order = axis.map(r => r.bucket);
  const read = p => {
    const v = p.vector, tot = order.reduce((a, b) => a + (Number(v[b]) || 0), 0) || 1;
    let mean = 0, acc = 0, median = null, mode = null, modeP = -1;
    for(const b of order){
      const q = (Number(v[b]) || 0) / tot;
      mean += q * (centre[b] ?? 0);
      if(median == null && acc + q >= 0.5) median = b;
      acc += q;
      if(q > modeP){ modeP = q; mode = b; }
    }
    return {at: p.at_utc, mean, median, mode, modeP};
  };
  const pts = tr.map(read).sort((a, b) => String(a.at).localeCompare(String(b.at)));
  if(pts.length < 2){
    const now = pts[0];
    const main = `<b class="sd-evidence-primary" style="color:var(--muted)">当前盘口</b><b style="color:var(--text)">均值 ${sdTemp(now.mean, 2, day)}</b><b class="muted">众数 ${sdEsc(now.mode || "—")} (${sdPc(now.modeP, 0)})</b>`;
    const body = `<div class="muted sd-sub">中位数 ${sdEsc(now.median || "—")} · 仅 1 份实时快照（${sdLocal(now.at, true)}），待后续快照进入后显示走势</div>`;
    return sdEvidenceCard("市场趋势", SD_COL.MKT, main, body);
  }
  const now = pts[pts.length - 1], first = pts[0];
  const cut = Date.parse(now.at) - SD_MKT_TREND_HOURS * 3600e3;
  const ago = [...pts].reverse().find(p => Date.parse(p.at) <= cut) || first;
  const d3 = now.mean - ago.mean;
  const k = d3 >= SD_MKT_TREND_GATE ? "warm" : d3 <= -SD_MKT_TREND_GATE ? "cold" : "flat";
  const word = {warm: "往暖走", cold: "往冷走", flat: "持平"}[k];
  const col = {warm: "#cf222e", cold: "#0969da", flat: "var(--muted)"}[k];
  const rank = b => order.indexOf(b);
  const moveB = (a, b) => a == null || b == null ? "" : rank(b) > rank(a) ? ` <span class="sd-warm">↑</span>` : rank(b) < rank(a) ? ` <span class="sd-cold">↓</span>` : "";
  const dd = (x, digits, unit) => `<span class="${x > 0.0001 ? "sd-warm" : x < -0.0001 ? "sd-cold" : "muted"}">${sdSg(x, digits)}${unit}</span>`;
  const today = sdLocal(now.at, true).slice(0, 5), t = p => { const v = sdLocal(p.at, true); return v.slice(0, 5) === today ? v.slice(-5) : v; };
  const head = `<span></span><span class="muted">最早 ${t(first)}</span><span class="muted">${SD_MKT_TREND_HOURS} 小时前 ${t(ago)}</span><span class="muted">现在 ${t(now)}</span>`;
  const row = (label, f, delta) => `<b>${label}</b><span>${f(first)}</span><span>${f(ago)}</span><span>${f(now)} ${delta}</span>`;
  const rows = head
    + row("众数桶", p => sdEsc(p.mode || "—"), moveB(ago.mode, now.mode))
    + row("众数概率", p => sdPc(p.modeP, 0), dd(100 * (now.modeP - ago.modeP), 0, " 点"))
    + row("均值", p => sdTemp(p.mean, 2, day), dd(sdDeltaNum(now.mean - ago.mean, day), 2, sdTempU(day)))
    + row("中位数", p => sdEsc(p.median || "—"), moveB(ago.median, now.median));
  // The mean over every snapshot, the 3-hour window shaded.
  const W = 300, H = 60, t0 = Date.parse(first.at), t1 = Date.parse(now.at);
  const lo = Math.min(...pts.map(p => p.mean)) - 0.1, hi = Math.max(...pts.map(p => p.mean)) + 0.1;
  const X = ts => 4 + (W - 8) * (ts - t0) / Math.max(t1 - t0, 1), Y = v => 4 + (H - 8) * (hi - v) / Math.max(hi - lo, 0.01);
  const spark = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;margin-top:6px">
    <rect x="${X(Date.parse(ago.at)).toFixed(1)}" y="0" width="${(W - 4 - X(Date.parse(ago.at))).toFixed(1)}" height="${H}" fill="${col}" opacity=".08"/>
    <polyline fill="none" stroke="${SD_COL.MKT}" stroke-width="1.8" points="${pts.map(p => `${X(Date.parse(p.at)).toFixed(1)},${Y(p.mean).toFixed(1)}`).join(" ")}"/>
    <text x="4" y="10" font-size="9" fill="var(--muted)">${sdTempV(hi - 0.1, 1, day)}°</text><text x="4" y="${H - 2}" font-size="9" fill="var(--muted)">${sdTempV(lo + 0.1, 1, day)}°</text></svg>`;
  const main = `<b class="sd-evidence-primary" style="color:${col}">${word}</b><b style="color:var(--text)">均值近 ${SD_MKT_TREND_HOURS} 小时 ${sdTempSg(d3, 2, day)}</b><b class="muted">门槛 ±${sdTempDiff(SD_MKT_TREND_GATE, 2, day)}</b>`;
  return sdEvidenceCard(`<span title="市场的归一中价概率，每份盘口快照一行；均值按各档代表温度加权，中位数＝累计概率过半的档，众数概率＝最大一档的概率">市场趋势</span>`,
    col, main, `<div class="sd-shape-rows sd-mkt-rows">${rows}</div>`, false,
    `${spark}<div class="muted sd-sub">市场均值 · ${pts.length} 份快照（${sdLocal(first.at, true)} 起）· 底色＝近 ${SD_MKT_TREND_HOURS} 小时</div>`);
}
function sdMeanModeCard(day){
  const S = sdSeries(day);
  const head = S.find(s => s.key === day.head_stage);
  const H = sdShape(head && head.stats);
  const hs = (head && head.stats) || {};
  const main = head ? `<b class="sd-evidence-primary">${H.word}</b><b style="color:var(--text)">${sdEsc(day.head_stage)} · ${H.gap}</b><b class="muted">${H.gate}</b>` : `<b>无读数</b>`;
  const rows = S.map(s => {
    const st = s.stats || {}, X = sdShape(st);
    return `<b style="color:${SD_COL[s.key]}">${s.key === "MKT" ? "市场" : sdEsc(s.key)}</b><span>均 ${sdEsc(st.mean_bucket || "—")} · 众 ${sdEsc(st.mode || "—")}</span><span>${sdSg(st.skew_gap_buckets, 2)} 档 / ±${sdN(st.skew_threshold_buckets, 2)}</span><b style="color:${X.color}">${X.word}</b>`;
  }).join("");
  return sdEvidenceCard(`<span title="${sdShapeRule()}；大字＝当日口径 ${sdEsc(day.head_stage || "")}">偏态 · 均值对众数</span>`,
    H.color, main, rows ? `<div class="sd-shape-rows">${rows}</div>` : "还没有概率向量");
}
// The day's forecast radiation total, prominent, with how old it is (user
// 2026-10-13 「把两处的辐射总量…突出，并显示数据的陈旧度」; 「晴空指数与系数：默认
// 展开」).  Radiation card: the newest total (sdRadTotal), P0's own value
// beside it when they differ.  Hourly panel: the board's own fetch.
function sdSunStat(label, mj, at, tip, extra){
  return `<div class="sd-sunstat" title="${sdEsc(tip)}"><span>${label}</span><b>${sdN(mj, 2)}<small> MJ/m²</small></b>${at ? `<span class="sd-sunage">取于 ${sdAgeSpan(at, "sd-age")}</span>` : ""}${extra || ""}</div>`;
}
// Sunshine as comparison cards (user 2026-10-15「太复杂了，我看不懂，做成对比卡
// 片，突出重点数据」): one big number each -- how far the forecast moved,
// observed against forecast, the maximum that points to -- the pair it
// compares underneath, everything else on hover.  The sun this moment sits in
// its hour's row of the table.  Red pushes
// the temperature warm, blue cold.
// One shape for every card (user 2026-10-15「视觉设计不统一」): the title, its
// scope and unit in small type under it, the big number, then the two numbers
// it compares as two aligned rows.
// A mark before each title (user 2026-10-15「日照卡片增加太阳/辐射标志，云同理」):
// a sun for sunshine, a cloud for cloud, a thermometer for the maximum, a
// drop, a gust and rain for dew point, wind and rain.
const SD_ICON = {
  sun: '<circle cx="8" cy="8" r="3"/><path d="M8 1.5v1.8M8 12.7v1.8M1.5 8h1.8M12.7 8h1.8M3.4 3.4l1.3 1.3M11.3 11.3l1.3 1.3M3.4 12.6l1.3-1.3M11.3 4.7l1.3-1.3"/>',
  cloud: '<path d="M4.6 12.5h6.9a2.9 2.9 0 0 0 .3-5.8 4 4 0 0 0-7.6.9 2.5 2.5 0 0 0 .4 4.9z"/>',
  temp: '<path d="M6.5 9.6V3a1.5 1.5 0 0 1 3 0v6.6a2.8 2.8 0 1 1-3 0z"/><path d="M8 6.5v4.6"/>',
  dew: '<path d="M8 2.2c2.4 3 3.9 5.2 3.9 7.1a3.9 3.9 0 0 1-7.8 0c0-1.9 1.5-4.1 3.9-7.1z"/>',
  wind: '<path d="M1.8 6h8.4a2 2 0 1 0-2-2M1.8 9.5h11a2 2 0 1 1-2 2M1.8 13h5"/>',
  rain: '<path d="M4.6 9.5h6.9a2.9 2.9 0 0 0 .3-5.8 4 4 0 0 0-7.6.9 2.5 2.5 0 0 0 .4 4.9z"/><path d="M5.5 11.6l-.7 1.8M8.3 11.6l-.7 1.8M11.1 11.6l-.7 1.8"/>',
  aerosol: '<circle cx="4" cy="5" r="1.2"/><circle cx="9" cy="4" r="1"/><circle cx="12.5" cy="7" r="1.3"/><circle cx="6" cy="10" r="1"/><circle cx="10.5" cy="12" r="1.2"/><circle cx="3.5" cy="13" r="0.8"/>',
  soil: '<path d="M1.5 8.5h13"/><path d="M3 11h1.5M7 11h1.5M11 11h1.5M5 13.5h1.5M9.5 13.5h1.5"/><path d="M8 7V3.5M6.3 5 8 3.2 9.7 5"/>',
};
const sdIcon = k => `<svg class="sd-ico sd-ico-${k}" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${SD_ICON[k]}</svg>`;
const sdSunCard = (icon, label, tag, big, cls, rows, tip) =>
  `<div class="sd-pnl-c sd-sun-c" title="${sdEsc(tip)}"><span><em>${icon ? sdIcon(icon) : ""}${label}</em><small>${tag}</small></span><b class="${cls || ""}">${big}</b>${
    rows.map(([k, v]) => `<i><span>${k}</span><span>${v}</span></i>`).join("")}</div>`;
const sdPct = (a, b) => a != null && b ? 100 * (a - b) / b : null;
const sdWarmCls = v => v == null ? "" : v >= 0 ? "sd-warm" : "sd-cold";
// The newest 10-minute scan at the station (JAXA Himawari Level 2, user
// 2026-10-15 「加L2」): one scan, so it jumps as cloud passes; the hourly
// column stays the hour's mean.
// One hour's cloud seen from above (JAXA Himawari Cloud Property, user
// 2026-10-15 「接云」): cover share and the commonest ISCCP type in a ~25 km
// box from the scan at the hour's middle; top height and thickness on hover.
// The satellite's cover beside the latest forecast's total cloud (user
// 2026-10-17 「把右列改成「卫星 · 最新预报总云」」): total against total, unlike
// the report column's low cloud; the day-ahead total on hover.
function sdSatCloudCell(r){
  const C = r.sat_cloud, f = r.forecast || {};
  const fcTxt = f.cloud == null ? "" : `<span class="sd-sep">/</span><span class="muted">${sdN(f.cloud, 0)}%</span>`;
  const fcTip = f.cloud == null ? "" : `最新预报总云 ${sdN(f.cloud, 0)}%` + (f.cloud_d1 == null ? "" : `；提前 1 天的预报总云 ${sdN(f.cloud_d1, 0)}%`);
  if(!C) return `<td class="mono sd-sky-num" title="${sdEsc((r.past ? "卫星云约晚 50 分钟；夜间没有。" : "") + fcTip)}"><span class="muted">—</span>${fcTxt}</td>`;
  if(C.state !== "ok") return `<td class="mono sd-sky-num" title="${sdEsc("这次扫描站点周围没有有效反演。" + fcTip)}"><span class="muted">无反演</span>${fcTxt}</td>`;
  const tip = `扫描 ${sdLocal(C.scan_utc, true)}（当地）· 有效格点 ${C.cells}`
    + (C.top_km != null ? ` · 云顶 ${sdN(C.top_km, 1)} km` : "") + (C.optical_thickness != null ? ` · 光学厚度 ${sdN(C.optical_thickness, 1)}` : "")
    + (fcTip ? `；${fcTip}` : "");
  // Optical thickness beside the cover, thin cloud (τ < 3.6, ISCCP's thin
  // class) faded and tagged (user 2026-10-18「实况云和我观测感觉不太一样」→
  // 「晴空无云」: ZUUU read 88% 积云 at τ 1.5 while the sun reached the forecast).
  const tau = C.optical_thickness, thin = C.cover > 0 && tau != null && tau < SD_THIN_TAU;
  return `<td class="mono sd-sky-num" title="${sdEsc(tip + (thin ? `；光学厚度 < ${SD_THIN_TAU} 是薄云，几乎不挡太阳` : ""))}"><span class="${thin ? "sd-thin" : ""}"><b>${sdN(100 * C.cover, 0)}%</b>${C.cover > 0 && C.type_name ? ` <span class="muted">${sdEsc(C.type_name)}</span>` : ""}${C.cover > 0 && tau != null ? ` <span class="muted">τ${sdN(tau, 1)}</span>` : ""}</span>${thin ? ` <span class="sd-thin-tag">薄</span>` : ""}${fcTxt}</td>`;
}
const SD_THIN_TAU = 3.6;
// Satellite sunshine as a share of the forecast's, the hour's own (user
// 2026-10-18「日照列加卫星/预报日照比」); not when the sun is too low to say.
// A temperature shift in the cards' big type: two decimals under 0.1 °C so a
// small shift does not read as zero.
const sdDeltaT = (v, day) => {
  const x = typeof sdDeltaNum === "function" ? sdDeltaNum(v, day) : v;
  const u = typeof sdTempU === "function" ? sdTempU(day) : "°C";
  return `${sdSg(x, Math.abs(x) < 0.1 ? 2 : 1)}${u}`;
};
function sdSunRatio(obs, fc){
  if(obs == null || fc == null || fc < 20) return "";
  const r = 100 * obs / fc;
  return ` <small class="${r >= 90 ? "sd-warm" : r < 70 ? "sd-cold" : "muted"}" title="卫星日照 ÷ 同一小时预报日照">${sdN(r, 0)}%</small>`;
}
// The big number is the newest total (user 2026-10-17 「都取最新的」, after the
// card read 8.58 while the sun card beside it read 9.3): the newest of the
// capture P0 read, a later capture, and the board's own hourly fetch (the
// same Open-Meteo forecast summed by hour).  What P0 used, when it differs,
// sits beside it, since the shift above was computed from that.
function sdRadTotal(R, H){
  const at = R.capture_state === "matched" ? R.captured_at_utc : null;
  const first = R.first_seen_utc && R.first_seen_utc !== R.captured_at_utc ? `；这个值 ${sdLocal(R.first_seen_utc, true)} 起没变` : "";
  const used = `P0 用 ${sdN(R.radiation_sum_mj, 2)} MJ/m²（Open-Meteo 日总量，生产每小时采一次）`
    + (at ? `，采于 ${sdLocal(at, true)}（当地）${first}` : R.capture_state === "value_not_in_record" ? "，与采集记录对不上" : "，没有采集记录")
    + `；状态 ${R.state || "—"}`;
  const t = s => s ? Date.parse(s) : NaN;
  const newest = [
    {mj: R.latest_mj, at: R.latest_captured_at_utc, src: "生产新采集，下一次 P0 读它"},
    {mj: H && H.available ? H.forecast_sw_mj : null, at: H && H.fetched_at_utc, src: "看板现取，Open-Meteo 逐小时加总"},
  ].filter(c => c.mj != null && isFinite(t(c.at)) && !(t(c.at) <= t(at)))
    .reduce((a, c) => !a || t(c.at) > t(a.at) ? c : a, null);
  if(!newest || Math.abs(newest.mj - (R.radiation_sum_mj ?? NaN)) < 0.005)
    return sdSunStat("辐射总量（最新）", R.radiation_sum_mj, newest ? newest.at : at, used, "");
  const p0 = `<span class="sd-sunnew" title="${sdEsc(used)}">P0 用 ${sdN(R.radiation_sum_mj, 2)}</span>`;
  return sdSunStat("辐射总量（最新）", newest.mj, newest.at, `最新 ${sdN(newest.mj, 2)} MJ/m²（${newest.src}，取于 ${sdLocal(newest.at, true)} 当地）；${used}`, p0);
}
// WRF for the station's yesterday, today and tomorrow (user 2026-11-02 「保留昨日、今日、明日三天的，重新优化
// 设计“WRF 最高温预报”板块内容。并把整块内容移动到“站点看板”下的“逐小时实况对预报”下方」): one card per day --
// the day's number, each route beside it, the truth once in -- and the picked day's hourly curves under them;
// the forward errors in one line.  Read from each day's ``wrf`` (wrf_readings.stored); only where WRF runs.
// Each number is the top of the curve drawn for it: a nowcast route's newest version, or the three-day run's
// IFS+GDPS mean (user 2026-11-02 「曲线是上20.3,数据不一致」「为什么不是IFS+GDPS」).
