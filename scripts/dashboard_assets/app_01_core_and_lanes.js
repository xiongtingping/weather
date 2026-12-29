
// Which payload keys the section being rendered reads (user 2026-10-01:
// 把最下方的数据过期诊断放到各个板块): ``sec`` opens a set, every D.key read
// lands in it, and the section's own staleness line is built from it.
let SEC_READS = null;
const SEC_ATTRIBUTED = new Set();
const D = __PAYLOAD__;
Object.keys(D).forEach(key => {
  let held = D[key];
  Object.defineProperty(D, key, {enumerable: true, configurable: true,
    get(){ if(SEC_READS) SEC_READS.add(key); return held; },
    set(value){ held = value; }});
});
const h = (s) => String(s == null ? "" : s);
// Single source of truth for active production model versions (driven by backend D.model_version_scope;
// never hardcode p0_ngr_vNN / p0_seb_bayes_vNN in frontend JS).
function curP0Rule(){
  if(typeof D === "undefined" || !D) return "P0";
  return String(
    (D.p0_ngr && D.p0_ngr.rule)
    || (D.model_version_scope && D.model_version_scope.p0_ngr_rule)
    || "P0"
  );
}
function curP1Ver(){
  if(typeof D === "undefined" || !D) return "P1";
  return String(
    (D.model_version_scope && D.model_version_scope.p1_posterior_version)
    || (D.mos_bayes && D.mos_bayes.seb && D.mos_bayes.seb.posterior_version)
    || (D.mos_bayes && D.mos_bayes.posterior_version)
    || D.p0_mos_bayes_version
    || "P1"
  );
}
// Lazy-mount registry for closed <details> and hidden panes so initial paint
// never constructs tens of thousands of off-screen DOM nodes.
const __LAZY_HTML = Object.create(null);
let __LAZY_SEQ = 0;
function lazyDetails(summaryHtml, renderBodyFn, openTagAttrs){
  const id = String(++__LAZY_SEQ);
  __LAZY_HTML[id] = renderBodyFn;
  return `<details${openTagAttrs ? " " + openTagAttrs : ""} data-lazy-id="${id}"><summary>${summaryHtml}</summary></details>`;
}
function lazyPane(dayKey, renderBodyFn, active){
  if(active) return `<div data-daypane="${h(dayKey)}">${renderBodyFn()}</div>`;
  const id = String(++__LAZY_SEQ);
  __LAZY_HTML[id] = renderBodyFn;
  return `<div data-daypane="${h(dayKey)}" data-lazy-id="${id}" hidden></div>`;
}
function mountLazyNode(el){
  if(!el || !el.dataset || !el.dataset.lazyId) return false;
  const id = el.dataset.lazyId;
  const fn = __LAZY_HTML[id];
  delete __LAZY_HTML[id];
  delete el.dataset.lazyId;
  if(typeof fn !== "function") return false;
  const html = fn();
  if(html){
    if(el.tagName === "DETAILS"){
      const sum = el.querySelector(":scope > summary");
      if(sum) sum.insertAdjacentHTML("afterend", html);
      else el.insertAdjacentHTML("beforeend", html);
    } else {
      el.innerHTML = html;
    }
  }
  if(typeof foldProseIn === "function") foldProseIn(el);
  if(typeof openAllDetailsIn === "function") openAllDetailsIn(el);
  return true;
}
// How many formal model families this render read (its member rows, built
// from production's product registry), the way the headings say it: 「六大
// 模型」「六家」.  Never written into a heading by hand -- the page said 四 for
// two days after charters 204 and 212 seated AIFS ENS and AIGEFS.
const FAM_N = (D.members || []).length;
const famBig = () => FAM_N ? `${["零","一","二","三","四","五","六","七","八","九","十"][FAM_N] || FAM_N}大模型` : "各模型";
const famJia = () => FAM_N ? `${["零","一","两","三","四","五","六","七","八","九","十"][FAM_N] || FAM_N}家` : "各家";
const hours = (v) => v == null ? "—" :
  (v < 1 ? Math.round(v * 60) + " 分钟前" :
   v < 48 ? v.toFixed(1) + " 小时前" : (v / 24).toFixed(1) + " 天前");
// Shares are whole lots: the exchange's minimum is five and the grid steps
// by one.  But sizing divides a notional by a price, so the stored REAL
// keeps the division's float residue -- 0.15×7.000000000000001 and
// 0.47×4.999999999999999 were both on the board, reading as precision the
// number does not have.  Print the integer when the value is one, to
// within that residue; a size that is genuinely fractional still shows its
// fraction rather than being silently rounded to a lot it is not.
const shares = (v) => {
  const n = Number(v);
  if (!isFinite(n)) return h(v);
  return Math.abs(n - Math.round(n)) < 1e-6
    ? String(Math.round(n)) : String(Number(n.toFixed(4)));
};
const OVERALL = {amber:["有需要留意的地方","有环节慢了或在攒数据"],
  red:["有环节断了","查看下方红色告警"]};

// The maintenance lanes, one row each (user ruling, 2026-09-14: "sweep前端
// 显式健康度").  The lamp in the machine row said "9 红 · 1 黄" and put the
// rest in a tooltip; on the morning that needed it, the ledger had gone nine
// hours without completing while a download capture held the SSOT queue and
// seven restarts killed whatever ran -- none of which a count can say.  So
// each lane shows where it is on its own clock, what it is doing now, and
// its place in its domain's queue.  Since the same day's second ruling it
// draws only the three least healthy lanes; the writer, the queue and the
// restart count stay in the payload and in the machine row's lamp.
const SWEEP_LABEL = {
  settlement_truth:"结算真值",
  calibration_refit:"校准重拟", renew_native_certificates:"原生集合证书续期",
  pr12_awc_observation:"观测身份（P1 的根）",
  p1_likelihood_refit:"P1 似然重拟",
  settled_day_cycle_close:"已结算日收盘",
  correction_review_auto_clear:"订正复核自动清除",
  forward_packet_retention:"前瞻包保留", auto_station_exclusions:"自动禁入站",
  capture_jma_msm_forward:"JMA MSM 捕获",
  capture_noaa_conus_forward:"NOAA HRRR/NBM 捕获",
  capture_dwd_icon_eu_forward:"DWD ICON-EU 捕获",
  capture_cma_grapes_forward:"CMA GRAPES 捕获",
  station_onboarding:"新站接入", market_registry_retention:"挂牌目录保留",
  supply_watch:"断供守望",
};
const SWEEP_DOMAIN = {ssot:"写 SSOT", archive:"写归档库", none:"不写库", paper_ledger:"写纸面账本库"};
function sweepDur(sec){
  if(sec == null || !isFinite(sec)) return "—";
  if(sec < 90) return Math.round(sec) + " 秒";
  if(sec < 5400) return Math.round(sec / 60) + " 分钟";
  return (sec / 3600).toFixed(1) + " 小时";
}


function head(){
  const overall = OVERALL[D.overall_health];
  const alerts = D.alerts || [];
  const reds = alerts.filter(a => a.health === "red");
  const named = reds.concat(alerts.filter(a => a.health === "amber"));
  const chips = named.map(a =>
    `<span class="pill ${a.health}" style="font-size:13px">${h(a.label)}
      <span style="opacity:.78">｜${h(a.note)}</span></span>`).join("");
  // Every red row, one click to the clipboard (user 2026-10-21 「报红可以一键复制」):
  // One "label｜note" per line.
  const copyRed = reds.length
    ? `<button type="button" class="copy-red" data-copy="${attr(
        [`系统健康报红 ${reds.length} 处（页面 ${(D.render || {}).generated_at_utc || D.generated_at_utc || ""}）`]
          .concat(reds.map(a => `${a.label}｜${a.note || ""}`)).join("\n"))}"
        title="把全部 ${reds.length} 处报红复制到剪贴板">复制报红</button>` : "";
  let O;
  try { O = overviewLamps(); }
  catch (err) {
    O = {banner:"", machine:[lamp("red","总览出错",String(err))],
         upstream:[], selection:[]};
  }
  const card = (fn, label) => { try { return fn(); } catch (err) {
    return lamp("red", label, null, String(err)); } };
  const machine = O.machine.concat(healthLamps());
  const upstream = upstreamLamps().concat(O.upstream);
  const nameOf = c => (String(c).match(/data-name="([^"]*)"/) || [, ""])[1];
  const isChain = c => /^[①②③④⑤⑥⑦⑧⑨]|^真值物化/.test(nameOf(c));
  const isGlobal = c => / (采集|入围)$/.test(nameOf(c));
  const cats = [
    ["运行", machine.filter(c => !isChain(c))],
    ["数据链", machine.filter(isChain)],
    ["全球模型", upstream.filter(isGlobal).concat(
      [card(modelRunHealth, "模型 run 采集"), card(publishGlobal, "发布·全球集合")].filter(Boolean))],
    ["区域模型与观测", upstream.filter(c => !isGlobal(c)).concat(
      [card(publishRegional, "发布·区域模型"), card(publishTaf, "发布·TAF")].filter(Boolean))],
  ];
  const rows = cats.map(([cap, list]) => lampRowSafe(() => lampRow(cap, list), cap)).join("");
  const hasStale = Object.values(D.section_cache || {}).some(v => v && v.reused && v.stale);
  const isBadOverall = D.overall_health === "red" || D.overall_health === "amber";
  if(!isBadOverall && !chips && !rows && !O.banner && !hasStale){
    return "";
  }
  // User 2026-10-10「气温篮子全链看板：改为系统健康看板，并增加导航栏」;
  // 2026-12-02「系统健康看板：再调紧凑一点」: fold title, status & stamp into one header row.
  return `<div class="card health-card" tabindex="0" role="region" aria-label="系统健康看板">
  <span class="health-title">系统健康看板</span>
  ${overall ? `<b class="health-state" title="${attr(overall[1])}">${overall[0]}</b>` : ""}
  <div id="health-stale-top"></div>${chips ? `<div class="health-alerts">${chips}</div>` : ""}
  ${O.banner + (rows ? `<div class="hgrid">${rows}</div>` : "")}
  ${copyRed}${renderStamp()}${vercelPublishBadge()}</div>`;
}
// One delegated handler for the copy button: the clipboard API where the
// page is a secure context (127.0.0.1 is), a hidden textarea otherwise.
document.addEventListener("click", ev => {
  const btn = ev.target.closest && ev.target.closest(".copy-red");
  if(!btn) return;
  const text = btn.dataset.copy || "";
  const done = ok => { btn.textContent = ok ? "已复制" : "复制失败"; setTimeout(() => { btn.textContent = "复制报红"; }, 1500); };
  const fallback = () => {
    const ta = document.createElement("textarea");
    ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    let ok = false; try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    ta.remove(); done(ok);
  };
  if(navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(() => done(true), fallback);
  else fallback();
});

// When this page was built, and how old that makes it.
//
// The page is a FILE on a thirty-minute timer, not a live query, and it
// takes minutes to build -- so a reader who changes something and refreshes
// gets the previous build back.  On 2026-09-09 that read as a bug: P1's
// band table moved at 03:23Z, the page on screen was built at 03:07Z, and
// the build that would have shown it was twenty-four minutes into its own
// run.  Nothing on the page said so; the only timestamp was in the footer,
// in UTC, seven thousand lines down.
//
// So: local time, an age in minutes, and the build's own cost -- amber once
// the age passes a full cycle, because past that the reader is looking at
// something a render should already have replaced.
// The two vintages the file was written with: when its template was read,
// and when the build behind its data began.  A hot update moves only the
// first (``reinflate``).
const PAGE_STAMP = "__RENDER_STARTED__";
const PAYLOAD_STAMP = "__PAYLOAD_STARTED__";
function renderStamp(){
  const R = D.render || {};
  const stamp = R.generated_at_utc || D.generated_at_utc;
  if(!stamp) return "";
  const at = Date.parse(stamp);
  if(!isFinite(at)) return "";
  const ageMin = Math.max(0, Math.round((Date.now() - at) / 60000));
  const local = new Date(at).toLocaleString(undefined, {
    month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hour12: false,
  });
  // Thirty minutes is when the next render is DUE, not when this one is
  // late: launchd counts the interval from the previous START, and a build
  // that takes ten minutes pushes the next completion out to forty.  At a
  // flat 30 the banner said "the numbers may be behind" on every ordinary
  // afternoon, which is how a freshness light stops being read.  The bar
  // is the cycle plus what this build actually cost, floored at five
  // minutes so a fast build does not make the light hair-trigger.
  const cycleMin = 30;
  const buildMin = Math.max(5, Math.ceil((R.build_sec || 0) / 60));
  const staleAfter = cycleMin + buildMin;
  const stale = ageMin >= staleAfter;
  // A hot update redraws the page around the same data; say when, so a
  // section that changed shape is not read as a section whose numbers moved.
  const drawn = Number(PAGE_STAMP), built = Number(PAYLOAD_STAMP);
  const hot = isFinite(drawn) && isFinite(built) && drawn - built > 120
    ? " · 模板热更新于 " + new Date(drawn * 1000).toLocaleString() : "";
  return `<span class="health-stamp" title="${attr("本页渲染 " + local + hot)}">
    ${stale ? '<span class="dot amber"></span>' : ""}${ageMin} 分钟前更新</span>`;

}

function vercelPublishBadge(){
  const V = D.vercel_publish_health;
  if(!V || V.status === "disabled") return "";
  const hc = V.health || "amber";
  let label = V.reading || "—";
  if(V.finished_at_utc){
    const at = Date.parse(V.finished_at_utc);
    if(isFinite(at)){
      const ageMin = Math.max(0, Math.round((Date.now() - at) / 60000));
      const ageTxt = ageMin < 120 ? `${ageMin}m前` : `${(ageMin / 60).toFixed(1)}h前`;
      label = V.status === "failed" ? `失败 ${ageTxt}` : `发布 ${ageTxt}`;
    }
  } else {
    label = `发布 ${label}`;
  }
  const tipParts = [
    V.note || "",
    V.finished_at_utc ? `时间 ${new Date(V.finished_at_utc).toLocaleString(undefined, {month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false})}` : "",
    V.deploy_url ? `部署 ${V.deploy_url}` : "",
  ].filter(Boolean).join(" · ");
  const cls = `health-pub h-${hc}`;
  const inner = `<span class="dot ${hc}"></span><span>${h(label)}</span>`;
  return V.prod_url
    ? `<a class="${cls}" href="${attr(V.prod_url)}" target="_blank" rel="noopener" title="${attr(tipParts)}">${inner}</a>`
    : `<span class="${cls}" title="${attr(tipParts)}">${inner}</span>`;
}

// The top strip: one number per question the page spends a section
// answering.  Ordered the way a reader triages -- is the data coming in, is
// it being turned into positions, are the positions any good -- and
// coloured so a bad one is found without reading the others.
//
// Every number here is read from the same payload the sections below use.
// Restating a figure would let the strip and the section it summarises
// disagree, which is worse than not having the strip.
function overviewLamps(){
  const pct0=(v)=>v==null?"—":(v*100).toFixed(0)+"%";
  const band=(v,good,ok)=>v==null?"muted"
    :(v>=good?"green":v>=ok?"amber":"red");
  // Buckets, because the strip used to be one queue of fourteen tiles in
  // the order they were added and a reader triaged it by reading all
  // fourteen (user ruling, 2026-09-11: classify them, and put them in the
  // head with the lamps).  Three readings, asked in the order anyone asks
  // them: is the machine turning, did the data arrive, did we pick well.
  // The fourth, what it is worth, is the money board.
  const G={machine:[],upstream:[],selection:[]};
  const push=(group,cls,lab,val,sub2,title)=>G[group].push(
    lamp(cls, lab, val, [sub2, title].filter(Boolean).join(" · ")));

  // 0. The resident itself, first: everything below this strip is read out
  // of a database the resident fills, so a reader who does not know the
  // pipeline stalled will misread every number after it as current.  A
  // heartbeat and a pid say the process is alive; the production light says
  // whether it is producing.  Those are different questions, and on
  // 2026-08-26 they had different answers for eleven hours.
  const W=D.worker||{};
  const beat=W.heartbeat_age_hours;
  push("machine", beat==null?"muted":beat<0.25?"green":beat<1?"amber":"red",
    "常驻心跳", beat==null?"—":hours(beat),
    W.pid?`pid ${W.pid}`:"进程未发布 pid",
    "常驻进程最后一次写状态的时刻。它只说进程活着，不说流水线在出货——看右边那张");
  push("machine", W.production_health||"muted",
    "生产周期", W.production_cycle_seconds==null?"—"
      :W.production_cycle_seconds.toFixed(0)+" 秒",
    h(W.production_note||"—"),
    `常驻自己的生产回执：${h(W.production_state||"未发布")}。`+
    `绿=正常产出，黄=单条车道阻断，红=多车道断/被写锁挡住/超一小时没完成一轮。`+
    `逐候选的日常拒绝不计入——那是目标函数在正常挑站日`);
  // Truth materialisation and the gap check are NOT pushed here: each
  // already has a lamp of its own in the machine or upstream row, and two
  // tiles for one reading is how the head ends up disagreeing with itself
  // when only one of them is updated.  "模型在进来" stays, because it is
  // not the four model lamps summarised -- it carries the lane's own idle
  // time, which per-family ages absorb by construction.

  // 1. Are the four model families still arriving.
  const fresh=(D.members||[]).filter(m=>m.health==="green").length;
  const total=(D.members||[]).length;
  // Which family is furthest from its last run.  The count alone says how
  // many are fine; the reader's next question is always how stale the
  // stalest one is, and that is one number.
  const laggard=(D.members||[]).slice().sort((a,b)=>
    (b.run_age_hours==null?1e9:b.run_age_hours)
    -(a.run_age_hours==null?1e9:a.run_age_hours))[0];
  // How long since the lane last landed ANY family.  Each family's own age
  // is measured against its own cadence and absorbs an idle lane -- on
  // 2026-09-09 nothing was captured for any family between 15:23Z and
  // 02:09Z, ten hours and forty-six minutes, and ECMWF still read healthy
  // at 8.6h afterwards because its next run had since arrived.  The
  // shortest capture age across the four is the one number that says the
  // lane itself stopped asking, and it cannot be absorbed by anything.
  const capAges=(D.members||[]).map(m=>m.latest_capture_age_hours)
    .filter(v=>v!=null);
  const idle=capAges.length?Math.min(...capAges):null;
  push("upstream", fresh>=total?"green":fresh>=total-1?"amber":"red",
    "模型在进来", `${fresh}/${total}`,
    (laggard?`最旧一家 ${h(laggard.label)} · ${
      hours(laggard.run_age_hours)}的 run`:"没有成员族")
      +(idle==null?"":` · 车道 ${hours(idle)}前最后落一家`),
    `页头「上游」灯排里的模型灯：${famJia()}集合预报各一盏，看到货情况。`
    +"「车道…前最后落一家」是采集器上一次成功落任何一家的时间 —— "
    +"每家自己的年龄按各自节奏算，会把「整条车道停了」这件事吸收掉，这个数不会");

  // 1b. What the packets a decision actually reads are carrying.  The card
  // above counts each family against its OWN cadence, which absorbs a
  // shortfall: on 2026-09-10 it read 3/4 with ECCC 32.6h late, while the
  // 2026-09-12 packets -- the 37 a D+2 decision reads -- carried exactly two
  // families, and nothing on this page said so.  Counted off the serving
  // inbox, so it is what P0 gets rather than what any lane reports.
  const COV=(W.native_inbox_coverage||[]);
  const near=COV[0];
  const held=(W.native_inbox_held_families||[]);
  // Charter 162: which of NOAA's two doors the fleet's observations came
  // through, and how old the oldest one is.  Until 2026-09-20 the only
  // sign that the intake had stopped was a freshness count inside the
  // station-day table, one tab away -- and when aviationweather.gov's
  // certificate expired at 23:59:59Z the whole fleet went quiet with
  // nothing on this page saying so.
  const OB = D.observation_intake || {};
  if(OB.available){
    const door = Object.entries(OB.doors || {}).sort((a, b) => b[1] - a[1])
      .map(([k, v]) => `${k} ${v}`).join(" · ");
    const over = Object.entries(OB.recent_doors || {}).sort((a, b) => b[1] - a[1])
      .map(([k, v]) => `${k} ${v}`).join(" · ");
    // The door rides in the VALUE, not only the tooltip, whenever it is
    // not the normal one: a fallback that carries the fleet silently is the
    // thing this lamp was added for.
    const fell = Object.entries(OB.doors || {}).filter(([k]) => k !== "AWC");
    push("upstream", OB.health || "muted",
      "实况入库",
      (OB.oldest_minutes == null ? "—" : `最旧 ${Math.round(OB.oldest_minutes)} 分钟`)
        + (fell.length ? " · " + fell.map(([k, v]) => `${k} ${v} 站`).join(" · ") : ""),
      `${door}${over && Object.keys(OB.recent_doors || {}).length > 1
        ? ` · 近 ${OB.recent_hours}h：${over}` : ""}`,
      "每站最新一份实况的年龄，以及它走的是哪一道门。"
      + `绿＝全队都在 ${OB.fresh_minutes} 分钟内；`
      + `黄＝有站陈旧（>${OB.stale_minutes} 分钟）或有站在走备用门；红＝三分之一以上的站陈旧。`
      + "第 162 条：AWC 的四条通道全失败后才走 NOAA TGFTP，AWC 一恢复自动回去，"
      + "车道仍记 awc（车道是站在名册里的归属，不是传输）。"
      + (OB.median_landing_minutes == null ? ""
        : `　观测时刻到落库中位 ${OB.median_landing_minutes} 分钟，大头是发布方自己的延迟。`)
      + (OB.median_arrival_minutes == null ? ""
        : `　其中观测到报文到手中位 ${OB.median_arrival_minutes} 分钟（第 170 条量的就是这一段）。`));
    // Charter 170: the fast lane's own lamp.  The one above reads how old the
    // newest report is; this one reads whether the thing that fetches it is
    // running, and on whose schedule.  They fail separately -- a stopped fast
    // lane still leaves the slow lane serving, just a minute later.
    const FL = OB.fast_lane || {};
    if(FL.available){
      const tiers = (OB.stations || []).reduce((acc, s) => {
        if(s.fast_lane_tier) acc[s.fast_lane_tier] = (acc[s.fast_lane_tier] || 0) + 1;
        return acc;
      }, {});
      const tierText = Object.entries(tiers).map(([k, v]) => `${k} ${v} 站`).join(" · ");
      const lamp = FL.state !== "running" ? "red"
        : (!FL.schedule_available) ? "amber" : "green";
      push("upstream", lamp, "报文快车道",
        FL.state !== "running" ? (FL.state || "未启动")
          : `${FL.window === "us_hot" ? "US 窗口" : FL.window === "fleet_hot"
              ? "全队窗口" : "冷窗口"} ${FL.interval_sec == null ? "—" : FL.interval_sec + "s"}`,
        `${tierText || "档位未读到"}`
          + (FL.rounds == null ? "" : ` · 已跑 ${FL.rounds} 轮，入库 ${FL.new_observation_count || 0} 份`)
          + (FL.upstream_slower_than_interval
              ? ` · 上游比间隔还慢（单轮 ${FL.round_duration_sec}s），已退到半速` : "")
          + (FL.last_error ? ` · 最近报错 ${FL.last_error}` : ""),
        "第 170 条：METAR 抓取有自己的线程和自己的时钟，不再排主循环的班"
        + "（当初立这条时引的「主循环一圈 58.6 秒」是采集日志六十秒心跳的伪象，"
        + "已于 09-21 更正：轮询从来不是瓶颈，到手延迟的大头是上游发布）。"
        + "轮询节奏不是固定值，是从每个站自己的报文到达分钟学出来的："
        + (FL.schedule_available
            ? `${FL.scheduled_station_count} 站有稳定惯例，热窗口 ${FL.hot_minute_count} 分钟，`
              + `其中 US 名册的 ${FL.us_minute_count} 分钟（${(FL.us_minutes || []).map(m =>
                  ":" + String(m).padStart(2, "0")).join(" ")}）按最短间隔跑。`
            : "这一轮没学出可用的惯例，退回实测的三段兜底窗口。")
        + ((FL.unscheduled_stations || []).length
            ? `　${FL.unscheduled_stations.join("、")} 全小时都在发报，不进热窗口，由冷窗口和慢车道兜。`
            : "")
        + "　慢车道没动：它保留完整的结算回溯深度，以及随它一起跑的 MADIS 与 ASOS 抓取。");
    }
  }
  push("upstream", W.native_inbox_health||"muted",
    "包里有几家",
    near?`${near.family_count}/${near.expected_family_count}`:"—",
    COV.length
      ? COV.map(c=>`${h(c.event_date.slice(5))} ${c.family_count}/${
          c.expected_family_count}`+(c.absent.length
            ? `（缺 ${c.absent.map(h).join("、")}）` : "")
          +((c.certifying||[]).length
            ? `（${c.certifying.map(h).join("、")} 攒证书中）` : "")).join(" · ")
      : "服务清单读不到",
    "「服务清单」里每个事件日的包实际带了几家模型 —— 决策真正读到的那份。"
    +"上面那张按各家自己的节奏算到货，一份只有两家的包在那里看不出来。"
    +"最远那天（D+2）白天本来就会短（ECCC 的 12Z、ICON 的自有轮次都在傍晚才发），"
    +"所以只有 D+1 及更近的日子短了才点黄。"
    +(held.length
      ? "　上一轮采集有家没跟上：" + held.map(x=>
          `${h(x.label)}（${h(x.reason)}）`).join("；")
      : ""));

  return {banner:"", ...G};
}


// A run stamp is the one timestamp on this page read as an identity rather
// than as a moment: 06Z says which cycle of the day the model ran, and two
// families are comparable only cycle against cycle.
const runLabel = (s) => {
  const m = String(s == null ? "" : s).match(/^\d{4}-(\d{2})-(\d{2})T(\d{2})/);
  return m ? `${m[1]}-${m[2]} ${m[3]}Z` : "—";
};
// One glyph per question (user ruling, 2026-09-11).  Seven sections --
// four about the machine, three about what feeds it -- were tables and
// card grids, and every one of them was opened to answer a single binary:
// is it moving.  They are lamps now.  The reading that was the point of
// each table rides on the lamp, whatever else it knew rides in the
// tooltip, and the long explanations live in the commit that removed
// them.  Where the payload states a health -- the members, the chain
// links, the regional lanes, truth materialisation -- the lamp shows that
// field rather than a rule re-derived here: two places deciding what red
// means is how they end up disagreeing.  Two payloads state none (the
// store's capacity and the sweep lanes), and for those the lamp carries
// the same threshold the deleted section drew its warning line on.
const attr = (s) => String(s == null ? "" : s)
  .replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
// A health card (user 2026-10-05: 做成风格一致的小卡片…不要明细，只看是否
// 健康): the dot and the name, one size for every card; the reading and the
// note move into the hover.
const lamp = (health, name, reading, tip) => {
  const hover = [reading == null ? "" : String(reading).replace(/<[^>]*>/g, ""), tip || ""]
    .filter(Boolean).join(" · ");
  return `<div class="hcard h-${health || "amber"}" data-name="${attr(name)}"${
    hover ? ` title="${attr(hover)}"` : ""}><span class="dot ${
    health || "amber"}"></span><span class="hcard-n">${h(name)}</span></div>`;
};
const lampRow = (caption, lamps) => {
  const alerts = lamps.filter(card => /^<div class="hcard h-(red|amber)"/.test(card));
  return alerts.length
    ? `<div class="hcat" data-cat="${attr(caption)}" data-n="${alerts.length}"><div class="hcat-t">${caption}</div>
       <div class="hcards">${alerts.join("")}</div></div>` : "";
};
// The head is now the one element the page cannot afford to lose: the
// banner light, the production cycle and the render stamp are all in the
// same card as the lamps, and ``safe`` wraps the head as a whole.  So a
// lamp row that throws would take the banner down with it.  Each row
// catches its own instead, and says so as a lamp.
const lampRowSafe = (fn, caption) => {
  try { return fn(); }
  catch (err) {
    return lampRow(caption, [lamp("red", "灯板出错", String(err))]);
  }
};

function upstreamLamps(){
  const L = [];
  // 入围 beside 采集 (user, 2026-09-18: "前端只显示了采集，没有显示入围").
  // The capture lamp is the newest run landed for ANY day; the admission
  // lamp is the run each open day's P0 actually seats.  On 09-18 ICON's
  // capture lamp read fresh all afternoon while 09-19 kept serving the day
  // before's 12Z run.
  const admission = {};
  ((D.member_admission || {}).families || []).forEach(f => {
    admission[f.system_id] = f;
  });
  (D.members || []).forEach(m => {
    // Late by a whole cycle is late enough to say out loud; publication
    // times wander by hours below that.
    const late = m.overdue_hours != null && m.cycle_hours != null
      && m.overdue_hours > m.cycle_hours;
    L.push(lamp(m.health, `${m.label} 采集`,
      `${runLabel(m.latest_run_utc)} · ${hours(m.latest_capture_age_hours)}落库`,
      (m.stations == null ? "存档深度本轮未算（写库繁忙时让出）"
        : `${m.stations} 站 · 存档 ${m.training_days} 天 · 被选进融合 ${m.seats_won} 次`)
      + (late ? ` · 下一轮已晚 ${hours(m.overdue_hours).replace("前", "")}` : "")
      + (m.backfillable ? "" : " · 不留历史，当天没抓到就永久缺失")
      + " · 这是采集：最新一轮落库，不等于已进 P0"));
    const f = admission[m.system_id];
    const days = (f && f.days) || [];
    const focus = days.find(d => d.event_date === f.focus_event_date) || days[0];
    if(!focus){ return; }
    L.push(lamp(f.health, `${m.label} 入围`,
      `${h(focus.event_date.slice(5))} ${
        focus.served_run_utc ? runLabel(focus.served_run_utc) : "不在包里"} · ${
        focus.stations_seated}/${focus.stations} 站`,
      days.map(d => `${d.event_date.slice(5)}：${
          d.served_run_utc ? runLabel(d.served_run_utc) : "不在包里"}（${
          d.stations_seated}/${d.stations} 站）· 这一天采到 ${
          d.captured_run_utc ? runLabel(d.captured_run_utc) : "—"}${
          d.note ? " · " + d.note : ""}`).join("\n")
      + "\n入围 = 各站最新一期 P0 实际用上（权重>0）的那一轮。"
      + "只给 D+1 及更近的日子点灯：远一天用得比近一天旧、或这一天已采到却没用上 → 黄；"
      + "不到一半的站有这家 → 红"));
  });
  ((D.regional || {}).lanes || []).forEach(l => L.push(lamp(l.health, l.label,
    `${l.station_count || 0}/${l.roster_count || 0} 站 · ${
      hours(l.last_capture_age_hours)}`,
    `${l.region} · ${(l.row_count || 0).toLocaleString()} 行 · ${l.transport}`
    + (l.backfillable ? "" : " · 不留历史，错过永失"))));
  // The lane lamps say the corpus is arriving; this one says what the
  // corpus has won.  They are different questions and a green lane with an
  // empty scoreboard is a real state -- still accumulating, nothing wrong.
  const V = (D.regional || {}).verdicts || [];
  if(V.length){
    const passAll = V.filter(v => v.passes_all_three).length;
    const cut = V.filter(v => !v.in_roster).length;
    const waiting = V.filter(v => v.in_roster && !v.has_rows).length;
    const accruing = ((D.regional || {}).readiness || [])
      .filter(r => r.state === "ACCUMULATING_STRICT_OOS").length;
    L.push(lamp(passAll ? "green" : "amber", "区域赛道",
      `${passAll}/${V.length} 过三门`,
      `攒案例中的系统 ${accruing} 个 · 实测反向剔除 ${cut} 对`
      + ` · 在册等首行 ${waiting} 对`
      + " · 赢到的是扩展概率包络的证据席位，不是融合成员"));
  }
  const g = D.gaps || [];
  const high = g.filter(x => x.severity === "high").length;
  const med = g.filter(x => x.severity === "medium").length;
  const manual = g.filter(x => !x.self_heals).length;
  L.push(lamp(high ? "red" : (med ? "amber" : "green"), "缺口检查",
    g.length ? `${high} 要处理 · ${med} 留意 · ${g.length - high - med} 等样本`
      : "没有缺口",
    g.length
      ? g.slice(0, 8).map(x => x.what).join("；")
        + (manual ? ` · 其中 ${manual} 条不会自己好` : " · 都会自行恢复")
      : "每一项检查都通过了"));
  return L;
}

// 发布时间 (user, 2026-09-18: 四大模型、区域模型、TAF 的发布时间放在顶部看板).
// Per source: the newest run's issue time, when it reached us, the delay
// between the two, and when the next is due.  "到货" is the first landing --
// this system's own availability definition (a serving packet's
// available_at is the capture receipt, the regional knowable_at equals it);
// the provider published at or before it.  Ages and the next run's due
// time are read against the viewer's clock, not the build's, so a page
// half an hour old still says "已晚" when it is.
// 发布时间拆分 (user 2026-12-07: 把系统健康看板里的"发布时间"拆分，明确具体是什么红).
function _worstHealth(list){
  const rank = {green: 0, amber: 1, red: 2};
  let worst = null;
  list.forEach(hlt => { if(hlt in rank && (worst == null || rank[hlt] > rank[worst])) worst = hlt; });
  return worst;
}
function publishGlobal(){
  const ms = D.members || [];
  const worst = _worstHealth(ms.map(m => m.health));
  if(worst == null) return "";
  const bad = ms.filter(m => m.health === "red" || m.health === "amber");
  const sub = bad.length ? bad.slice(0, 3).map(m => m.label || m.system_id).join("·") + (bad.length > 3 ? ` 等${bad.length}家` : "") : null;
  const note = bad.length
    ? bad.map(m => `${m.label || m.system_id}(${m.health === "red" ? "红" : "黄"}${m.note ? ":" + m.note : ""})`).join("；")
    : "全球集合最新一轮均按常态到货";
  return lamp(worst, "发布·全球集合", sub, note);
}
function publishRegional(){
  const lanes = (D.regional || {}).lanes || [];
  const worst = _worstHealth(lanes.map(l => l.health));
  if(worst == null) return "";
  const bad = lanes.filter(l => l.health === "red" || l.health === "amber");
  const sub = bad.length ? bad.slice(0, 3).map(l => l.label || l.system_id).join("·") + (bad.length > 3 ? ` 等${bad.length}路` : "") : null;
  const note = bad.length
    ? bad.map(l => `${l.label || l.system_id}(${l.health === "red" ? "红" : "黄"}${l.note ? ":" + l.note : ""})`).join("；")
    : "区域模型最新一轮均按常态到货";
  return lamp(worst, "发布·区域模型", sub, note);
}
function publishTaf(){
  const tb = D.taf_board || {};
  const stations = tb.stations || [];
  const C = tb.counts;
  if(!stations.length || !C) return "";
  const worst = C.stale ? "red" : C.late ? "amber" : "green";
  const bad = stations.filter(s => s.freshness === "stale" || s.freshness === "late");
  const fmt = s => `${s.station_id}${s.age_hours != null ? " " + Number(s.age_hours).toFixed(1) + "h" : ""}`;
  const sub = bad.length ? bad.slice(0, 3).map(fmt).join("·") + (bad.length > 3 ? ` 等${bad.length}站` : "") : null;
  const note = bad.length
    ? `TAF 超期/偏晚：${bad.map(s => `${fmt(s)}(${s.freshness === "stale" ? "红" : "黄"})`).join("，")}`
    : `TAF 全部 ${stations.length} 站按常态更新`;
  return lamp(worst, "发布·TAF", sub, note);
}
function publishTimes(){
  return [publishGlobal(), publishRegional(), publishTaf()].filter(Boolean).join("");
}

// 模型 run 采集健康度 (user, 2026-10-01: 「前端突出模型run采集健康度的看不出
// 来」).  The capture lamps say a family's newest run landed; the admission
// lamps carried one day each, D+2 was green by rule, and on 2026-10-01 nine in
// ten P0s 48-60 h out lacked ECCC or ICON with every lamp green.  The
// per-family table left on 2026-10-05 (不显示明细); the lamp stays.
function modelRunHealth(){
  // The lamp only (user 2026-10-05: 不显示明细): the worst family-day state
  // over the open event days.
  const A = D.member_admission || {};
  const F = A.families || [];
  const days = A.open_event_dates || [];
  if(!F.length || !days.length) return "";
  const rank = {green: 0, amber: 1, red: 2};
  let worst = "green";
  F.forEach(f => (f.days || []).forEach(x => {
    if(days.includes(x.event_date) && rank[x.health] > rank[worst]) worst = x.health;
  }));
  return lamp(worst, "模型 run 采集", null,
    "每个开放事件日 P0 用的轮次与入座站数：不到九成的站有某家亮黄；D+1 及更近不到一半亮红，D+2 最多亮黄");
}

function healthLamps(){
  // The chain first, one lamp per link, in flow order: whichever one
  // stopped, everything under it stops next.
  const L = (D.chain || []).map(c => lamp(c.health, c.name, c.volume,
    `${c.plain} · ${c.note}`));
  const S = D.ssot_capacity || {};
  if(S.available){
    const GB = 1e9, days = S.days_to_ceiling;
    const tight = S.remaining_bytes < S.warn_remaining_bytes
      || (days != null && days <= S.warn_days_to_ceiling);
    // The WAL is disk the ceiling does not see (2026-09-23): a pinned read
    // snapshot took it from 64 MB to 14.9 GB in five hours and this lamp
    // stayed green.  Past the writer's bound any (re)open fails closed.
    const walHot = (S.violations || []).includes("target_wal_bytes_exceeded");
    const walWarm = (S.warnings || []).includes("target_wal_bytes_growing");
    const wal = S.wal_bytes == null ? "" : `WAL ${(S.wal_bytes / GB).toFixed(2)} GB`;
    L.push(lamp(tight || walHot ? "red" : walWarm ? "amber" : "green", "SSOT 容量",
      `剩 ${(S.remaining_bytes / GB).toFixed(1)} GB · ${
        days == null ? "速率待测" : days.toFixed(0) + " 天"}`
      + (walHot || walWarm ? ` · ${wal}` : ""),
      `上限 ${(S.max_database_bytes / GB).toFixed(1)} GB · 已用 ${
        (100 * S.database_bytes / S.max_database_bytes).toFixed(1)}%`
      + (wal ? ` · ${wal}` : "")
      + (S.largest_table ? ` · 增得最快的表是 ${S.largest_table}` : "")
      + " · 撞顶＝每个写者 fail-close，整条链路当场停"
      + (walHot ? " · WAL 超过写者上限＝写者重开当场 fail-close；截不掉＝有读者钉着快照"
         : walWarm ? " · WAL 超过截断线＝常驻每轮的 TRUNCATE 没落地，有读者钉着快照" : "")));
  } else {
    L.push(lamp("amber", "SSOT 容量", "读不出", S.reason || ""));
  }
  // The board's own rendering (user 2026-10-21 「系统健康增加渲染的健康审查」).
  const RH = D.render_health;
  if(RH) L.push(lamp(RH.health, "看板渲染", RH.reading,
    (RH.note || "整页计算按时、无区块沿用、研究线无超期、系统健康快刷按时")
    + (RH.compute_build_sec != null ? ` · 上一轮整页计算 ${Math.round(RH.compute_build_sec)} 秒` : "")));
  // Automated Vercel deployment status receipt (omitted when intentionally disabled).
  const VP = D.vercel_publish_health;
  if(VP && VP.status !== "disabled") L.push(lamp(VP.health, "线上发布", VP.reading,
    [VP.note || "", VP.deploy_url ? `部署 ${VP.deploy_url}` : "", VP.prod_url ? `线上 ${VP.prod_url}` : ""]
      .filter(Boolean).join(" · ")));
  const C = D.certificate_authority || {};
  if(C.available){
    L.push(lamp(C.health, "P0 证书有效期",
      `续期在服务 ${C.renewed_scope_count} 个 scope · 未续将到期 ${C.unrenewed_scope_count} 个`,
      (C.note ? C.note + " · " : "")
      + "宪章 206：证书不过期，到期前 10 天由日常校准扫描原样续期（同证据、新窗口、代次+1），只在该 scope 没有更新证书时才续"
      + " · 黄＝有 scope 在用续期证书（证据没刷新）；红＝证据已 30 天没刷新，或 3 天内到期且续期车道没跑"));
  } else {
    L.push(lamp("amber", "P0 证书有效期", "读不出", C.note || ""));
  }
  const H = D.hosted_sweeps || {};
  if(H.available){
    const bad = (H.lanes || []).filter(l => l.health !== "green");
    L.push(lamp(H.red_count ? "red" : (H.amber_count ? "amber" : "green"),
      "维护车道",
      (H.red_count || H.amber_count)
        ? `${H.red_count} 红 · ${H.amber_count} 黄` : "全部准点",
      bad.length
        // Starved and stuck are opposite fixes, so the tooltip says which:
        // stuck holds the exclusive write domain and blocks everyone behind
        // it, starved only needs a generation that lives long enough.
        ? bad.map(l => `${l.name} 落后 ${(l.overdue_intervals || 0).toFixed(1)}`
            + ` 个回合（${l.stuck ? "卡住，占着写域"
              : l.last_state === "write_blocked" ? "写锁被别人占着，5 分钟后重试"
              : l.last_state === "network_retry" ? "网络断了，5 分钟起倍增重试"
              : "没轮到"}）`).join("；")
        : "每条车道都在自己的间隔内跑过"));
  } else {
    L.push(lamp("amber", "维护车道", "读不出", H.reason || ""));
  }
  const T = D.truth || {};
  // Drawn when the coverage table is simply unread this run, too: the lamp
  // is the retry engines' verdict, not the table's.
  if((T.coverage || []).length || T.coverage_unavailable){
    // Its own health, the same field the head strip reads.  The banner
    // already decides what an outstanding count means; a second rule here
    // is how the strip and the lamp end up disagreeing about the same day.
    L.push(lamp(T.health || "amber",
      "真值物化", `落后 ${T.outstanding} · 挡住 ${T.refused}`,
      `上次清扫 ${hours(T.sweep_age_hours)} · 当天还在结算 ${T.still_open} 个`
      + " · 「落后」不为零才是真的落后；「挡住」是证据不全或互相矛盾，"
      + "错过的日子没有任何东西会重试"));
  }
  return L;
}


// The edge area's three sections, the summary (user 2026-10-17 「继续改：边际板块
// （模型对市场差距、宪章 EV 恒等式、真值落位）按同样版式极简化」, after
// 「优化前端，太多数据太多内容了，提炼主要内容，极简！」): big numbers, one chart
// each, and every former table folded under 「明细」.
const edgeBig=(label,value,cls,sub,tip)=>`<div class="card" title="${h(tip||"")}"><div class="muted">${label}</div>
  <div class="mono ${cls}" style="font-size:30px;font-weight:700;line-height:1.25">${value}</div><div class="muted mono">${sub}</div></div>`;
const edgeFold=body=>body?`<details style="margin-top:10px"><summary>明细</summary>${body}</details>`:"";
function truthLanding(){
  const T=D.truth_landing||{};
  const segs=(T.segments||[]).filter(s=>(s.station_days||0)>0);
  const head=`<h2 title="真值＝官方结算桶；市场＝事件日当地 0 点起 4 小时的归一中间价；模型＝该时刻前最新一版 P0 的服务概率；两边读同一批桶">真值落位</h2>`;
  // Empty while the backend rebuilds it after a code change (one week of
  // records a research run): say so rather than drop the section.
  if(!segs.length) return head+`<div class="card muted">后端重算中，下一轮研究渲染后出现</div>`;
  const S=segs[0], G=S.disagreement||{};
  const groups=(G.groups||[]).filter(g=>g.buckets>0);
  const p=v=>v==null?"—":Math.round(v*100)+"%";
  const judge=g=>{if(g.hit_rate==null||g.buckets<30||!g.market_nearer_interval) return "thin";
    const [lo,hi]=g.market_nearer_interval; return lo>0?"market":(hi<0?"model":"unclear");};
  const dis=groups.filter(g=>g.key!=="agree"&&judge(g)!=="thin");
  const n=w=>dis.filter(g=>judge(g)===w).length;
  const over=["model_much","model_bit"].map(k=>groups.find(g=>g.key===k)).filter(g=>g&&g.hit_rate!=null&&g.buckets>=30);
  const cents=over.length?100*over.reduce((a,g)=>a+(g.hit_rate-g.cost_mean)*g.buckets,0)/over.reduce((a,g)=>a+g.buckets,0):null;
  const cards=`<div class="grid g3">
    ${edgeBig("分歧时市场更准",`${n("market")} / ${dis.length}`,n("market")>n("model")?"down":(n("model")>n("market")?"up":"flat"),`模型更准 ${n("model")} · 分不出 ${n("unclear")}`,"按模型与市场的分歧分组，实际开出率离谁更近；95% 区间按事件日重抽，跨零记分不出")}
    ${edgeBig("按卖一买「模型高于市场」",cents==null?"—":`${cents>=0?"+":""}${cents.toFixed(1)}¢`,cents==null?"flat":(cents>=0?"up":"down"),"每股，未计手续费","实际开出率 − 卖一均价，按桶数加权")}
    ${edgeBig("样本",`${S.station_days}`,"",`站日 · ${S.event_days} 个事件日`,S.label)}</div>`;
  const chart=(()=>{if(!groups.length) return "";
    const W=600, L=150, R=70, RH=28, H=groups.length*RH+26;
    const top=Math.max(0.05,...groups.flatMap(g=>[g.claim_mean,g.price_mean,g.hit_rate].filter(v=>v!=null)))*1.08;
    const x=v=>L+(W-L-R)*(v||0)/top;
    const WHO={market:["var(--down)","市场"],model:["var(--up)","模型"],unclear:["var(--muted)","分不出"],thin:["var(--muted)","样本少"]};
    const rows=groups.map((g,i)=>{const y=6+i*RH+RH/2, [c,w]=WHO[judge(g)];
      const dot=(v,col,shape)=>v==null?"":(shape==="sq"?`<rect x="${(x(v)-5).toFixed(1)}" y="${y-5}" width="10" height="10" rx="1.5" fill="${col}"/>`
        :shape==="dm"?`<path d="M${x(v).toFixed(1)} ${y-7}l7 7l-7 7l-7 -7z" fill="${col}"/>`:`<circle cx="${x(v).toFixed(1)}" cy="${y}" r="5.5" fill="${col}"/>`);
      return `<g><title>${h(g.label)} · ${g.buckets} 桶 · 模型 ${p(g.claim_mean)} · 市场 ${p(g.price_mean)} · 开出 ${p(g.hit_rate)}</title>
        <text x="${L-10}" y="${y+4}" text-anchor="end" class="trend-ax">${h(g.label)}</text>
        <line x1="${L}" x2="${W-R}" y1="${y}" y2="${y}" stroke="var(--line)"/>
        ${dot(g.claim_mean,"var(--th-claim)","ci")}${dot(g.price_mean,"var(--th-price)","sq")}${dot(g.hit_rate,"var(--series-3)","dm")}
        <text x="${W-R+8}" y="${y+4}" class="trend-ax" fill="${c}">${w}</text></g>`;}).join("");
    const legend=`<text x="${L}" y="${H-4}" class="trend-ax"><tspan fill="var(--th-claim)">●</tspan> 模型说　<tspan fill="var(--th-price)">■</tspan> 市场　<tspan fill="var(--series-3)">◆</tspan> 实际开出</text>`;
    return `<div class="card" style="margin-top:8px"><div class="trend-t">分歧时谁对？</div>
      <svg viewBox="0 0 ${W} ${H}" width="100%" style="max-width:720px" role="img" aria-label="按分歧分组的模型、市场与实际开出率">${rows}${legend}</svg></div>`;})();
  return head+cards+chart+edgeFold(truthLandingDetail());
}

// Sits after the per-station summary because it is that table's follow-up
// question: the summary ranks stations by what they lost, this asks which
// of them lost for a reason.  Ranking by P&L alone cannot tell a broken
// station from an unlucky one on five settled chains; failing several
// dimensions that do not share a mechanism can.
function truthLandingDetail(){
  const T=D.truth_landing||{};
  const segs=(T.segments||[]).filter(s=>(s.station_days||0)>0);
  if(!segs.length) return "";
  const p=v=>v==null?"—":(v*100).toFixed(1)+"%";
  const iv=a=>a?`[${p(a[0])}, ${p(a[1])}]`:"";
  // 2026-10-03 audit (user 「改」): truth is the settled bucket, the market's
  // number is the normalised entry mid (the ask is shown as the cost of
  // buying, never as a probability), both rulers read one population, and
  // every verdict reads a 95% event-day interval instead of a 1-point rule.
  const MIN_N=30;
  const WHO={market:["amber","市场更准"],model:["green","模型更准"],
    unclear:["","分不出"],thin:["","样本少"]};
  const judge=g=>{
    if(g.hit_rate==null||g.buckets<MIN_N||!g.market_nearer_interval) return "thin";
    const [lo,hi]=g.market_nearer_interval;
    return lo>0?"market":(hi<0?"model":"unclear");
  };
  const segment=(S,open)=>{
    const G=S.disagreement||{};
    const groups=(G.groups||[]).filter(g=>g.buckets>0);
    const top=Math.max(0.01,...groups.flatMap(g=>[g.claim_mean,g.price_mean,g.hit_rate]
      .filter(v=>v!=null)));
    const bar=(label,v,color)=>`<div class="tl-bar"><span class="muted">${label}</span>
      <span class="tl-track"><span style="width:${(100*(v||0)/top).toFixed(1)}%;background:${color}"></span></span>
      <span class="mono">${p(v)}</span></div>`;
    const gapRows=groups.map(g=>{
      const [tone,word]=WHO[judge(g)];
      const cents=(g.hit_rate==null||g.cost_mean==null)?null:100*(g.hit_rate-g.cost_mean);
      return `<div class="tl-row${g.buckets<MIN_N?" muted":""}">
        <div><b>${h(g.label)}</b><div class="muted" style="font-size:11.5px">${
          g.buckets} 个桶 · 开出 ${g.hits} 个</div></div>
        <div>${bar("模型说",g.claim_mean,"var(--violet)")}${
          bar("市场（归一中间价）",g.price_mean,"var(--muted)")}${
          bar("实际开出",g.hit_rate,"var(--accent)")}<div class="muted" style="font-size:11.5px">实际开出 95% ${iv(g.hit_interval)}</div></div>
        <div class="tl-verdict"><span class="pill ${tone}">${word}</span>
          <div class="mono ${cents==null?"":(cents>=0?"up":"down")}" style="font-size:12px"
            title="实际开出率 − 中位卖一：照卖一买一股，平均每股赚/亏多少（未计手续费）">${
            cents==null?"":`按卖一买 ${cents>=0?"+":""}${cents.toFixed(1)}¢/股`}</div></div>
      </div>`;
    }).join("");
    const byKey=Object.fromEntries(groups.map(g=>[g.key,g]));
    const disagree=groups.filter(g=>g.key!=="agree"&&judge(g)!=="thin");
    const tally=w=>disagree.filter(g=>judge(g)===w).length;
    const verdict=!disagree.length?"两边有分歧的桶还太少，判不出谁更准。"
      :`两边意见不一致的 ${disagree.length} 组里，<b>${tally("market")} 组市场更准</b>、${
        tally("model")} 组模型更准、${tally("unclear")} 组分不出（区间跨零）。`;
    const buyOver=["model_much","model_bit"].map(k=>byKey[k]).filter(g=>g&&g.hit_rate!=null&&g.buckets>=MIN_N);
    const overCents=buyOver.length
      ? 100*buyOver.reduce((a,g)=>a+(g.hit_rate-g.cost_mean)*g.buckets,0)
        /buyOver.reduce((a,g)=>a+g.buckets,0) : null;
    const summary=overCents==null?""
      :`<b>按卖一买「模型高于市场」的桶：</b>实际开出率比买入价${overCents<0?"低":"高"} <b class="${
        overCents<0?"down":"up"}">${Math.abs(overCents).toFixed(1)}¢/股</b>（未计手续费）。`;
    const A=G.acceptance_baseline;
    const acceptLine=!A||!A.buckets||A.hit_rate==null?"":`<div class="card tl-verdict-card" style="margin-top:8px"><b>验收样本底数：</b>模型说 ≥${
      Math.round(100*A.claim_floor)}% 而市场归一中间价 &lt;${Math.round(100*A.market_ceiling)}% 的桶 <b>${A.buckets} 个，开出 ${A.hits} 个</b>（${p(A.hit_rate)}）；
      模型均说 ${p(A.claim_mean)}、市场 ${p(A.price_mean)}、卖一均价 ${p(A.cost_mean)}。</div>`;
    const bandKey=r=>r.band.join("|");
    const priceByBand=Object.fromEntries((S.by_price||[]).map(r=>[bandKey(r),r]));
    const claimByBand=Object.fromEntries((S.by_claim||[]).map(r=>[bandKey(r),r]));
    const bands=[...(S.by_price||[]),...(S.by_claim||[])].map(r=>r.band)
      .filter((b,i,all)=>all.findIndex(o=>o.join("|")===b.join("|"))===i)
      .sort((a,b)=>a[0]-b[0]);
    const bandLabel=b=>`${b[0].toFixed(2)}–${b[1]>=1?"1.00":b[1].toFixed(2)}`;
    const right=r=>r&&r.bucket_count>=MIN_N&&r.gap_interval?(r.gap_interval[0]<=0&&r.gap_interval[1]>=0):null;
    const bandWho=(mk,md)=>{
      const a=right(mk), b=right(md);
      if(a==null||b==null) return ["","样本少"];
      if(a&&b) return ["","都准"];
      if(a) return ["amber","市场准"];
      if(b) return ["green","模型准"];
      return ["red","都不准"];
    };
    const EDGE='style="border-left:1px solid var(--line)"';
    const ratio=r=>r&&r.value_mean>0&&r.hit_rate!=null?r.hit_rate/r.value_mean:null;
    const ratioCell=(r,edge)=>{
      const x=ratio(r);
      return `<td class="mono ${x==null?"":(x>=0.85&&x<=1.2?"up":"down")}"${edge?" "+EDGE:""}>${
        x==null?"—":x.toFixed(2)+"×"}</td>`;
    };
    const pair=(mk,md,f,cls="")=>`<td class="${cls}" ${EDGE}>${mk?f(mk):"—"}</td><td class="${cls}">${md?f(md):"—"}</td>`;
    const judged=[];
    const bandRows=bands.map(b=>{
      const mk=priceByBand[b.join("|")], md=claimByBand[b.join("|")];
      if(!mk&&!md) return "";
      const [tone,word]=bandWho(mk,md);
      judged.push([word,bandLabel(b)]);
      return `<tr${word==="样本少"?' class="muted"':""}><td class="mono">${bandLabel(b)}</td>
        ${pair(mk,md,r=>p(r.value_mean))}
        <td class="mono" ${EDGE}>${mk?p(mk.cost_mean):"—"}</td>
        ${pair(mk,md,r=>`<b title="95% ${iv(r.hit_interval)}">${p(r.hit_rate)}</b>`)}
        ${ratioCell(mk,true)}${ratioCell(md,false)}
        ${pair(mk,md,r=>`${r.bucket_count}<span class="muted">（${r.truth_count}）</span>`,"mono")}
        <td ${EDGE}><span class="pill ${tone}">${word}</span></td></tr>`;
    }).join("");
    const bandsWhere=w=>judged.filter(([word])=>word===w).map(([,label])=>label);
    const bandVerdict=["都准","市场准","模型准","都不准"].map(w=>{
      const hit=bandsWhere(w);
      return hit.length?`<b>${w} ${hit.length} 档</b>（${hit.join("、")}）`:`${w} 0 档`;
    }).join("；");
    const body=`<div class="card tl-verdict-card"><b>分歧时谁更准：</b>${verdict}${summary?`<div style="margin-top:6px">${summary}</div>`:""}</div>
    ${acceptLine}
    <div class="tl-rows">${gapRows}</div>
    <p class="sub" style="margin-top:6px">「谁更准」＝实际开出率离谁的数更近，95% 区间按事件日重抽，跨零记「分不出」；不足 ${MIN_N} 个桶不判。
      另有 ${G.unlikely_buckets||0} 个桶两边都低于 ${Math.round(100*(G.unlikely_below||0.05))}%，实际开出 ${G.unlikely_hits||0} 个，未计入分组。</p>
    <h3 style="margin-top:14px">两把尺子按档对比：市场（入场后 4h 归一中间价）× 模型（P0 建仓时刻声称）</h3>
    <div class="card tl-verdict-card"><b>各档自己说的数与实际开出是否相符（95% 区间含 0 为准）：</b>${bandVerdict}。</div>
    <div style="overflow-x:auto"><table><thead><tr>
      <th rowspan="2">档</th>
      <th colspan="2" ${EDGE}>说的概率</th><th rowspan="2" ${EDGE}>卖一均价</th><th colspan="2" ${EDGE}>实际开出</th>
      <th colspan="2" ${EDGE}>实现/声称</th>
      <th colspan="2" ${EDGE}>桶数（其中真值）</th>
      <th rowspan="2" ${EDGE}>这一档</th>
    </tr><tr>${`<th ${EDGE}>市场</th><th>模型</th>`.repeat(4)}</tr></thead>
    <tbody>${bandRows}</tbody></table></div>
    <p class="sub" style="margin-top:6px">同一批桶：市场列按归一中间价分档，模型列按 P0 声称分档，所以同一行左右是同一批站日里不同的桶；悬停实际开出看 95% 区间。卖一均价是按市场列这一档买入的成本，不是概率。</p>`;
    return `<details${open?" open":""} style="margin-top:12px"><summary><b>${h(S.label)}</b> · ${
      S.station_days} 个站日 · ${S.event_days} 个事件日</summary>${body}</details>`;
  };
  const vers=(T.versions||[]).filter(v=>(v.station_days||0)>0);
  const verTable=(()=>{
    if(!vers.length) return "";
    const cell=(g)=>!g||!g.buckets?"—":`${p(g.claim_mean)} / ${p(g.price_mean)} → <b>${p(g.hit_rate)}</b>`;
    const rows=vers.map(v=>{
      const gs=(v.disagreement||{}).groups||[];
      const byK=Object.fromEntries(gs.map(g=>[g.key,g]));
      const dis=gs.filter(g=>g.key!=="agree"&&judge(g)!=="thin");
      const mktN=dis.filter(g=>judge(g)==="market").length;
      const modN=dis.filter(g=>judge(g)==="model").length;
      const over=["model_much","model_bit"].map(k=>byK[k]).filter(g=>g&&g.hit_rate!=null&&g.buckets>0);
      const ovC=over.length?100*over.reduce((a,g)=>a+(g.hit_rate-g.cost_mean)*g.buckets,0)/over.reduce((a,g)=>a+g.buckets,0):null;
      const dStr=(v.first_event_date||"").slice(5)+" – "+(v.last_event_date||"").slice(5);
      return `<tr${v.current?' style="font-weight:600"':""}>
        <td class="mono">${h(v.short||v.version||"未标版本")}${v.current?" · 最新":""}</td>
        <td class="mono">${h(dStr)}</td>
        <td class="mono">${v.station_days} / ${v.event_days}</td>
        <td class="mono">${dis.length?`${mktN} / ${dis.length}`+(modN?`（模 ${modN}）`:""):"样本少"}</td>
        <td class="mono ${ovC==null?"":(ovC>=0?"up":"down")}">${ovC==null?"—":`${ovC>=0?"+":""}${ovC.toFixed(1)}¢`}</td>
        <td class="mono">${cell(byK.model_much)}</td>
        <td class="mono">${cell(byK.market_much)}</td></tr>`;
    }).join("");
    return `<h3 style="margin-top:12px">按 P0 服务版本分拆（宪章 255，最新在先）</h3>
      <div style="overflow-x:auto"><table><thead><tr>
        <th>P0 版本</th><th>事件日</th><th>站日 / 天</th><th>分歧市场更准</th><th>卖一买「模&gt;市」</th>
        <th>模型高 &gt;10 点（模/市→开）</th><th>市场高 &gt;10 点（模/市→开）</th>
      </tr></thead><tbody>${rows}</tbody></table></div>`;
  })();
  return `<p class="sub">${T.since} 起 · 已闭合站日 ${T.closed_station_days}
    · 已结算 ${T.settled_station_days}（未结算 ${T.unsettled_station_days}）
    · 整条梯子有报价 ${T.settled_station_days-T.unpriced_station_days-(T.truth_off_ladder_days||0)}（缺报价剔除 ${T.unpriced_station_days}）。
    真值＝官方结算桶；市场＝事件日当地 0 点起 4 小时的中位买一与卖一的中间价，按梯子归一；模型＝该时刻前最新一版 P0 的服务概率；两边读同一批桶。</p>
  ${verTable}
  ${segs.map((S,i)=>segment(S,i===0)).join("")}`;
}

// The lambda tables, one per stage scope.  Placed beside the edge
// thermometer because they are the same question asked at the other end:
// the thermometer measures how much of a claimed EDGE arrives, this
// measures how much of a claimed PROBABILITY arrives, and the objective
// sizes on the second.

// A forest: one row per group, a dot at the estimate and a bar across its
// interval, on a beta axis with its two meanings marked.  Shared by the
// per-stage reading, the lead cut, the station cut and the walk-forward.
const TH_BETA=[-0.5,1.5];

// Dated readings (config/ui/board_evidence_v1.json via payload.board_evidence).
// A site prints its reading through withEv; an id the registry lacks prints
// 依据未登记 rather than a number remembered by the template.
const EV = id => ((D.board_evidence||{}).entries||{})[id] || null;
const evMissing = id => D.board_evidence == null
  ? `<span class="muted">依据待整库渲染（这份 payload 早于 board_evidence 字段）</span>`
  : `<span class="muted">依据未登记：board_evidence_v1.json 缺 <span class="mono">${h(id)}</span></span>`;
const evStamp = e => `${h(e.measured_on||"?")} 实测${e.window?"，"+h(e.window):""}`;
const withEv = (id, fn) => { const e = EV(id); return e ? fn(e.values||{}, e) : evMissing(id); };
const evPct = (v, d=0) => v==null ? "—" : (100*v).toFixed(d) + "%";
const evSg = (v, d=1, unit="") => v==null ? "—" : (v>0?"+":(v<0?"−":"")) + Math.abs(v).toFixed(d) + unit;
const evSgPct = (v, d=1) => v==null ? "—" : evSg(100*v, d, "%");
const evCi = (ci, f) => Array.isArray(ci) && ci.length===2 ? `[${f(ci[0])}, ${f(ci[1])}]` : "";


// The P0 gap to the market in two readings, centre and shape (2026-09-22 P0
// downstream audit, finding 1 and its "只需要做" item b): a change to the
// distribution layers answers to the shape reading only.  Rides on the
// charter EV payload (same window, same labels), so a payload drawn before
// the field existed says so instead of reading as "no gap".
function evVersionTable(s){
  const V=s.versions||[], P=s.population||{}, R=s.market_incomplete_reasons||{};
  if(!V.length) return "";
  const n3=v=>v==null?"—":(+v).toFixed(3), sg=v=>v==null?"—":((v>=0?"+":"")+(+v).toFixed(4));
  const day=t=>t?String(t).slice(5,10):"—";
  const rows=V.map(v=>v.untagged
    ? `<tr class="muted"><td>未标版本</td><td colspan="6">${v.decisions} 个决策找不到服务版本</td></tr>`
    : `<tr${v.current?' style="font-weight:600"':""}><td>${h(v.short)}${v.current?" · 现行":""}</td><td class="mono">${day(v.first_at_utc)} – ${day(v.last_at_utc)}</td>
      <td class="mono">${v.station_days} / ${v.event_days}</td><td class="mono">${sg(v.ev)}${v.current&&v.ev_ci?` <span class="muted">[${sg(v.ev_ci[0])}, ${sg(v.ev_ci[1])}]</span>`:""}</td>
      <td class="mono">${n3(v.k)}</td><td class="mono">${n3(v.spread_cost)}</td><td class="mono">${v.days_ev_positive??"—"} / ${v.days??"—"}</td></tr>`).join("");
  const reasons=Object.entries(R).sort((a,b)=>b[1]-a[1]).map(([k,n])=>`${h(k)} ${n}`).join(" · ");
  return `<div style="overflow-x:auto;margin-top:8px"><table><thead><tr><th>服务版本</th><th>决策时段</th><th>站日 / 天</th><th>EV</th><th>k</th><th>点差</th><th>EV &gt; 0 天数</th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="muted" style="font-size:11.5px;margin-top:4px">剔除（共读 ${P.decisions_read??"—"} 个决策）：无真值 ${P.no_label??0} · 盘口不完整 ${P.market_incomplete??0}${reasons?`（${reasons}）`:""} · 真值不在梯子上 ${P.label_outside_contract??0} · 概率向量无效 ${P.weather_vector_invalid??0} · 决策晚于截止 ${P.decided_after_cutoff??0}</div>`;
}
function moneyDataBoard(){
  // One table, one column per strategy (user 2026-10-05: 分别按照各个策略统计
  // 曲线、对比 · 按股 · 整本账、风险).  The whole book is the first column;
  // every lane is the same arithmetic on its own legs (live_money.by_lane).
  const M = D.live_money || {};
  if(!M.available) return `<div class="card"><span class="dot amber"></span>
    ${h(M.reason || "实盘还读不出来")}。</div>`;
  const NAMES = {proper_bet:"Proper", tail_short:"远尾做空", tiebreak:"秤砣线",
    basket:"篮子", copy_follow:"跟单线", pair_maker:"配对挂单", fade_p0m:"反向A", fade_p0:"反向B", consensus_noon:"共识线",
    mos_v3_maker:"MOS 直连挂单", obs_vs_fc_shift:"偏移/辅助线", seb_edge_stop:"众数桶车道", tail_overpriced_no:"双模证伪NO线"};
  // 同心线 and P1 尾段 have no column (user 2026-10-05: 去掉同心线; 2026-10-09:
  // 去掉p1尾端线数据看板); their money stays in 合计, the whole book.  Columns in
  // this fixed order, never re-sorted.
  const ORDER = ["obs_vs_fc_shift","seb_edge_stop","tail_overpriced_no","proper_bet","tail_short","fade_p0m","fade_p0","consensus_noon","tiebreak","basket","copy_follow","pair_maker"];
  const BL = M.by_lane || {};
  const lanes = ORDER.filter(k => BL[k]);
  const RW = M.risk || {}, EW = M.economics || {};
  const cols = [{name:"合计", pnl: RW.available ? RW.realised_pnl_usdc : EW.pnl_usdc,
      stake: RW.available ? RW.total_staked_usdc : EW.stake_usdc, rows: M.settled_rows,
      days: RW.days, E: EW, R: RW, pending: M.pending_legs, whole: true}]
    .concat(lanes.map(k => ({name: NAMES[k] || k, pnl: BL[k].pnl_usdc, stake: BL[k].stake_usdc,
      rows: BL[k].settled_rows, days: BL[k].settled_days, E: BL[k].economics || {},
      R: BL[k].risk || {}, pending: BL[k].pending_legs})));
  const num = (v,d=2)=>v==null?"—":(+v).toFixed(d);
  const usd = (v,d=2)=>v==null?"—":((v>=0?"+":"")+(+v).toFixed(d));
  const spct = (v,d=1)=>v==null?"—":((v>=0?"+":"")+(100*v).toFixed(d)+"%");
  const pct = (v,d=0)=>v==null?"—":(100*v).toFixed(d)+"%";
  const cent = (v)=>v==null?"—":((v>=0?"+":"")+(100*v).toFixed(1)+"¢");
  const cls = v => v==null ? "muted" : (v>=0 ? "up" : "down");
  const spark = c => {
    const ser = (c.R.series || []).map(r => r.equity_usdc);
    if(ser.length < 2) return `<span class="muted">${c.days||0} 天</span>`;
    const W=120, H=30, lo=Math.min(...ser), hi=Math.max(...ser), sp=(hi-lo)||1;
    const d = ser.map((v,i)=>`${i?"L":"M"}${(W*i/(ser.length-1)).toFixed(1)},${(H-2-(H-4)*(v-lo)/sp).toFixed(1)}`).join("");
    const up = ser[ser.length-1] >= ser[0];
    return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img"><path d="${d}" fill="none"
      stroke="var(--${up?"up":"down"})" stroke-width="1.6"/></svg>`;
  };
  const shareOf = E => ((E.weightings||{}).share) || {};
  const tail = R => (R.tails||[]).filter(t => t.tail_days > 1).sort((a,b) => b.tail_days - a.tail_days)[0];
  const ROWS = [
    ["权益曲线", c => spark(c), c => ""],
    ["盈亏 U", c => `<b>${usd(c.pnl)}</b>`, c => cls(c.pnl)],
    ["投入回报", c => spct(c.stake>0 ? c.pnl/c.stake : null), c => cls(c.pnl)],
    ["投入 U", c => num(c.stake,1), c => ""],
    ["已结算 笔 · 天", c => `${c.rows||0} · ${c.days||0}`, c => ""],
    ["胜 / 负", c => c.E.available ? `${c.E.win_count||0} / ${c.E.loss_count||0}` : "—", c => ""],
    ["平均盈利 / 亏损", c => c.E.available ? `<span class="up">${usd(c.E.mean_win_usdc)}</span> / <span class="down">${usd(c.E.mean_loss_usdc)}</span>` : "—", c => ""],
    ["覆盖率 / 保本线", c => { const S = shareOf(c.E); return S.realised_coverage==null ? "—" : `${pct(S.realised_coverage)} / ${pct(S.breakeven_hit_rate)}`; },
      c => { const m = shareOf(c.E).margin_over_breakeven; return cls(m); }],
    ["每股期望 声称 / 实际", c => { const S = shareOf(c.E); return S.ev_per_share_claimed==null ? "—" : `${cent(S.ev_per_share_claimed)} / ${cent(S.ev_per_share_realised)}`; },
      c => cls(shareOf(c.E).ev_per_share_realised)],
    ["夏普", c => c.R.available ? `${num(c.R.sharpe)} <span class="muted">[${num((c.R.sharpe_ci||[])[0],1)}, ${num((c.R.sharpe_ci||[])[1],1)}]</span>` : "—", c => ""],
    ["最大回撤", c => c.R.available ? spct(c.R.max_drawdown) : "—", c => c.R.available && c.R.max_drawdown <= -0.15 ? "down" : ""],
    ["最差一天", c => c.R.available ? `${spct(c.R.worst_day,2)} <span class="muted">${h((c.R.worst_day_date||"").slice(5))}</span>` : "—", c => c.R.available ? "down" : ""],
    ["CVaR", c => { const t = c.R.available ? tail(c.R) : null; return t ? `${spct(t.cvar,2)} <span class="muted">${(100*t.level).toFixed(0)}%</span>` : "—"; }, c => ""],
    ["待结算腿", c => c.pending || 0, c => "muted"],
  ];
  const head = `<tr><th></th>${cols.map(c => `<th class="${c.whole ? "mb-whole" : ""}">${h(c.name)}</th>`).join("")}</tr>`;
  const body = ROWS.map(([label, val, tone]) => `<tr><td class="muted">${label}</td>${
    cols.map(c => `<td class="mono ${tone(c)}${c.whole ? " mb-whole" : ""}">${val(c)}</td>`).join("")}</tr>`).join("");
  return `<div class="scroll"><table class="mb-cmp" data-grouped="1"><thead>${head}</thead><tbody>${body}</tbody></table></div>
    <div class="muted" style="font-size:11.5px;margin-top:4px">本金 ${num(M.capital_usdc,0)} U（预算旋钮，${h(M.capital_source||"")}）；
    权益曲线、夏普、回撤、最差一天与 CVaR 至少 3 个结算日才算；覆盖率与每股期望按股加权；远尾做空是 NO 腿，没有「声称覆盖」。</div>`;
}


// The one table that lives above the tabs, with the health light and the
// strip (user ruling, 2026-08-21): one row per event day, and it answers
// "what happened yesterday" without choosing a group first.
//
// 盈亏日历 (user 2026-10-05: 每日统计、站明细、逐站逐日明细三块都改为一个
// 清晰的日历视图).  One cell per event day: the day's settled live P&L
// (D.daily, the live book's settlement rows -- the money board's grain),
// green up, red down, deeper the larger.  Daily / monthly, $ / %, a week
// column, and the 1D / 7D / 30D / 90D strip over the settled days.
let PNL_CAL = {month: null, mode: "daily", unit: "usd", scope: "live_real"};
try{
  const savedScope = localStorage.getItem("pcal-scope");
  if(savedScope && ["live_real", "expansion", "all_combined"].includes(savedScope)) PNL_CAL.scope = savedScope;
}catch(e){}
let _PNL_CAL_POLL = null;
let _PNL_CAL_BUSY = false;
function pnlCalendarSet(key, value){
  if(key === "shift"){
    const curM = PNL_CAL.month || new Date().toISOString().slice(0, 7);
    const [y, m] = curM.split("-").map(Number);
    const d = new Date(Date.UTC(y, m - 1 + value, 1));
    PNL_CAL.month = d.toISOString().slice(0, 7);
  } else if(key === "scope"){
    PNL_CAL.scope = value;
    PNL_CAL.month = null;
    try{ localStorage.setItem("pcal-scope", value); }catch(e){}
  } else {
    PNL_CAL[key] = value;
  }
  const box = document.getElementById("pnl-cal");
  if(box) box.innerHTML = pnlCalendarBody();
}
function pnlCalendarRefresh(force){
  if(_PNL_CAL_BUSY) return;
  const btn = document.getElementById("pcal-refresh-btn");
  const tsEl = document.getElementById("pcal-live-ts");
  _PNL_CAL_BUSY = true;
  if(btn){ btn.disabled = true; btn.textContent = "刷新中…"; }
  const url = "http://127.0.0.1:8788/api/pnl-calendar" + (force ? "?force=1" : "");
  fetch(url).then(r => r.ok ? r.json() : Promise.reject(r.status)).then(res => {
    if(res && res.obs_vs_fc_shift_lane){
      if(!res.obs_vs_fc_shift_lane.top_blockers && D.obs_vs_fc_shift_lane && D.obs_vs_fc_shift_lane.top_blockers){
        res.obs_vs_fc_shift_lane.top_blockers = D.obs_vs_fc_shift_lane.top_blockers;
      }
      D.obs_vs_fc_shift_lane = res.obs_vs_fc_shift_lane;
    }
    if(res && res.seb_edge_stop_lane){
      if(!res.seb_edge_stop_lane.top_blockers && D.seb_edge_stop_lane && D.seb_edge_stop_lane.top_blockers){
        res.seb_edge_stop_lane.top_blockers = D.seb_edge_stop_lane.top_blockers;
      }
      D.seb_edge_stop_lane = res.seb_edge_stop_lane;
    }
    if(res && res.expansion_temp_monitor && res.expansion_temp_monitor.available){
      D.expansion_temp_monitor = res.expansion_temp_monitor;
      if(typeof _refreshExpTminDom === "function") _refreshExpTminDom();
    }
    const cal = document.getElementById("pnl-cal");
    if(cal) cal.innerHTML = pnlCalendarBody();
    const sumBox = document.getElementById("pcal-stats-wrap");
    if(sumBox) sumBox.innerHTML = _laneStatsSummaryBox();
    const dayWrap = document.getElementById("pcal-daily-wrap");
    if(dayWrap) dayWrap.innerHTML = _pnlCalendarDailyTableHtml();
    const moneyWrap = document.getElementById("sec-money");
    if(moneyWrap && typeof moneyBoard === "function") moneyWrap.innerHTML = safe(moneyBoard, "策略数据看板");
    if(tsEl && res && res.refreshed_at_utc){
      const d = new Date(res.refreshed_at_utc);
      const hhmmss = isNaN(d.getTime()) ? res.refreshed_at_utc.slice(11, 19)
        : d.toLocaleTimeString([], {hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false});
      tsEl.textContent = "已更新 " + hhmmss;
    }
  }).catch(() => {
    // Public read-only site or offline control server: stay silent on auto-poll.
    if(force && tsEl) tsEl.textContent = "刷新失败";
  }).finally(() => {
    _PNL_CAL_BUSY = false;
    if(btn){ btn.disabled = false; btn.textContent = "↻ 刷新盈亏"; }
  });
}
function _pnlCalendarStartPoll(){
  if(_PNL_CAL_POLL || typeof window === "undefined" || typeof document === "undefined") return;
  _PNL_CAL_POLL = setInterval(() => {
    if(document.visibilityState === "visible") pnlCalendarRefresh(false);
  }, 60000);
}
function _combinedActiveLaneDays(){
  const map = {};
  const ensure = d => {
    if(!map[d]) map[d] = {
      event_date: d,
      a_entries: 0, b_entries: 0, c_entries: 0, seb_entries: 0,
      live_entries: 0, filled_legs: 0, live_settled_entries: 0, wins: 0, pending_entries: 0,
      staked_usdc: 0, live_cost_usdc: 0, live_pnl_usdc: null, live_roi: null,
      obs_pnl_usdc: null, seb_pnl_usdc: null,
      zone0_controls: 0, zone0_roi: null, stations_filled: 0,
      exp_tmin_entries: 0, exp_giss_entries: 0, exp_entries: 0,
      exp_shadow_entries: 0, exp_live_entries: 0,
      exp_settled_entries: 0, exp_wins: 0, exp_pending_entries: 0,
      exp_staked_usdc: 0, exp_cost_usdc: 0, exp_pnl_usdc: null,
      exp_live_cost_usdc: 0, exp_live_pnl_usdc: 0,
      exp_mtm_pnl_usdc: 0, exp_truths_finalized: 0,
    };
    return map[d];
  };
  ((D.obs_vs_fc_shift_lane || {}).by_day || []).forEach(r => {
    if(!r || !r.event_date) return;
    const x = ensure(r.event_date);
    x.a_entries += r.a_entries || 0;
    x.b_entries += r.b_entries || 0;
    x.c_entries += r.c_entries || 0;
    x.live_entries += r.live_entries || 0;
    x.filled_legs += r.filled_legs || 0;
    x.live_settled_entries += r.live_settled_entries || 0;
    x.wins += r.wins || 0;
    x.pending_entries += r.pending_entries || 0;
    x.staked_usdc += r.staked_usdc || 0;
    x.live_cost_usdc += r.live_cost_usdc || 0;
    x.stations_filled += r.stations_filled || 0;
    x.zone0_controls += r.zone0_controls || 0;
    if(r.zone0_roi != null) x.zone0_roi = r.zone0_roi;
    if(r.live_pnl_usdc != null){
      x.obs_pnl_usdc = (x.obs_pnl_usdc || 0) + r.live_pnl_usdc;
      x.live_pnl_usdc = (x.live_pnl_usdc || 0) + r.live_pnl_usdc;
    }
  });
  ((D.seb_edge_stop_lane || {}).by_day || []).forEach(r => {
    if(!r || !r.event_date) return;
    const x = ensure(r.event_date);
    const entries = r.buy_entries || 0;
    const settled = r.settled_entries || 0;
    x.seb_entries += entries;
    x.live_entries += entries;
    x.filled_legs += r.filled_legs || 0;
    x.live_settled_entries += settled;
    x.wins += r.wins || 0;
    x.pending_entries += Math.max(0, entries - settled);
    x.staked_usdc += r.staked_usdc || 0;
    x.live_cost_usdc += r.cost_usdc || 0;
    if(r.pnl_usdc != null && settled > 0){
      x.seb_pnl_usdc = (x.seb_pnl_usdc || 0) + r.pnl_usdc;
      x.live_pnl_usdc = (x.live_pnl_usdc || 0) + r.pnl_usdc;
    }
  });
  const expSb = (((D.expansion_temp_monitor || {}).e2e_ledger || {}).strategy_board) || {};
  (expSb.by_day || []).forEach(r => {
    if(!r || !r.event_date) return;
    const x = ensure(r.event_date);
    x.exp_tmin_entries += r.tmin_entries || 0;
    x.exp_giss_entries += r.giss_entries || 0;
    x.exp_entries += r.total_entries || 0;
    x.exp_shadow_entries += r.shadow_entries || 0;
    x.exp_live_entries += r.live_real_entries || 0;
    x.exp_settled_entries += r.settled_entries || 0;
    x.exp_wins += r.wins || 0;
    x.exp_pending_entries += r.pending_entries || 0;
    x.exp_staked_usdc += r.staked_usdc || 0;
    x.exp_cost_usdc += r.settled_cost_usdc || 0;
    x.exp_mtm_pnl_usdc += r.mtm_unrealized_pnl_usdc || 0;
    x.exp_truths_finalized += r.truths_finalized || 0;
    if(r.settled_pnl_usdc != null && (r.settled_entries || 0) > 0){
      x.exp_pnl_usdc = (x.exp_pnl_usdc || 0) + r.settled_pnl_usdc;
    }
    // Authorized live real-money expansion orders also join real-money ledger cleanly
    if((r.live_real_entries || 0) > 0){
      x.live_entries += r.live_real_entries || 0;
      x.live_settled_entries += r.live_real_settled_entries || 0;
      x.staked_usdc += r.live_real_cost_usdc || 0;
      x.live_cost_usdc += r.live_real_cost_usdc || 0;
      x.exp_live_cost_usdc += r.live_real_cost_usdc || 0;
      if(r.live_real_pnl_usdc != null && (r.live_real_settled_entries || 0) > 0){
        x.live_pnl_usdc = (x.live_pnl_usdc || 0) + r.live_real_pnl_usdc;
        x.exp_live_pnl_usdc += r.live_real_pnl_usdc;
      }
    }
  });
  return Object.values(map).map(x => {
    x.hit_rate = x.live_settled_entries > 0 ? (x.wins / x.live_settled_entries) : null;
    x.live_roi = (x.live_pnl_usdc != null && x.live_cost_usdc > 0) ? (x.live_pnl_usdc / x.live_cost_usdc) : null;
    x.exp_hit_rate = x.exp_settled_entries > 0 ? (x.exp_wins / x.exp_settled_entries) : null;
    x.exp_roi = (x.exp_pnl_usdc != null && x.exp_cost_usdc > 0) ? (x.exp_pnl_usdc / x.exp_cost_usdc) : null;
    const hasAnySettled = x.live_pnl_usdc != null || x.exp_pnl_usdc != null;
    const shadowOnlyCost = Math.max(0, x.exp_cost_usdc - x.exp_live_cost_usdc);
    const shadowOnlyPnl = (x.exp_pnl_usdc || 0) - x.exp_live_pnl_usdc;
    x.all_entries = x.live_entries + x.exp_shadow_entries;
    x.all_pending_entries = x.pending_entries + Math.max(0, x.exp_pending_entries);
    x.all_cost_usdc = x.live_cost_usdc + shadowOnlyCost;
    x.all_pnl_usdc = hasAnySettled ? ((x.live_pnl_usdc || 0) + shadowOnlyPnl) : null;
    return x;
  }).sort((a, b) => b.event_date.localeCompare(a.event_date));
}
function pnlCalendarBody(){
  const sc = PNL_CAL.scope || "live_real";
  const combined = _combinedActiveLaneDays();
  const getPnl = r => sc === "expansion" ? r.exp_pnl_usdc : (sc === "all_combined" ? r.all_pnl_usdc : r.live_pnl_usdc);
  const getCost = r => sc === "expansion" ? r.exp_cost_usdc : (sc === "all_combined" ? r.all_cost_usdc : r.live_cost_usdc);
  const hasAct = r => sc === "expansion"
    ? ((r.exp_entries || 0) > 0 || r.exp_pnl_usdc != null || (r.exp_truths_finalized || 0) > 0)
    : (sc === "all_combined"
      ? ((r.all_entries || 0) > 0 || r.all_pnl_usdc != null || (r.exp_entries || 0) > 0)
      : ((r.live_entries || 0) > 0 || r.live_pnl_usdc != null || (r.exp_entries || 0) > 0));

  const allDays = combined.filter(hasAct);
  const rows = allDays.filter(r => getPnl(r) != null);
  const byDay = {};
  rows.forEach(r => { byDay[r.event_date] = r; });
  const days = Object.keys(byDay).sort();

  const pctOf = (pnl, stake) => stake > 0 ? pnl / stake : null;
  const money = v => (v >= 0 ? "+" : "−") + "$" + Math.abs(v).toFixed(Math.abs(v) >= 100 ? 0 : 2);
  const pctTxt = v => v == null ? "—" : (v >= 0 ? "+" : "−") + Math.abs(100 * v).toFixed(1) + "%";
  const val = (pnl, stake) => PNL_CAL.unit === "usd" ? money(pnl) : pctTxt(pctOf(pnl, stake));
  const sum = list => list.reduce((a, r) => ({pnl: a.pnl + (getPnl(r) || 0), stake: a.stake + (getCost(r) || 0)}), {pnl: 0, stake: 0});
  const btn = (key, value, label, on, extraCls = "") =>
    `<button type="button" class="pcal-b${on ? " on" : ""}${extraCls ? " " + extraCls : ""}" onclick="pnlCalendarSet('${key}', ${typeof value === "number" ? value : `'${value}'`})">${label}</button>`;
  const scopeSeg = `<span class="pcal-seg" title="切换盈亏日历统计账本：实盘真金（默认，不含影子单） / 新赛道专项（最低温+NASA GISS） / 全域合账">${
    btn("scope", "live_real", "实盘真金", sc === "live_real")}${
    btn("scope", "expansion", "新赛道(最低温+GISS)", sc === "expansion", "is-exp")}${
    btn("scope", "all_combined", "全域合账", sc === "all_combined", "is-exp")}</span>`;

  // Pick anchor month even when `days` (settled days) is still empty (e.g. Day 1 of Expansion Track!)
  if(!PNL_CAL.month){
    if(days.length) PNL_CAL.month = days[days.length - 1].slice(0, 7);
    else if(allDays.length) PNL_CAL.month = allDays[0].event_date.slice(0, 7);
    else PNL_CAL.month = new Date().toISOString().slice(0, 7);
  }
  if(!days.length && sc !== "expansion"){
    const pending = allDays.reduce((a, r) => a + (r.pending_entries || 0), 0);
    return `<div class="pcal-box"><div class="pcal-head">${scopeSeg}</div><div class="muted" style="margin-top:8px">在役策略还没有已结算的实盘日${pending ? `（当前待结算 ${pending} 笔）` : ""}。</div></div>`;
  }

  let strip;
  if(sc === "expansion" && !days.length){
    // Day-1 / Pre-first-settlement live dashboard strip for Expansion Temperature Tracks
    const M = D.expansion_temp_monitor || {}, E2E = M.e2e_ledger || {}, ordS = E2E.orders_summary || {}, setS = E2E.settlements_summary || {}, A = M.l2_archiver || {};
    const totMtm = allDays.reduce((a, r) => a + (r.exp_mtm_pnl_usdc || 0), 0);
    strip = `<div class="pcal-card"><div class="pcal-k">新赛道在途 / 累计</div>
        <div class="pcal-v" style="color:#38bdf8">${ordS.total_intents ?? 0} 笔</div>
        <div class="pcal-s muted">投入 $${Number(ordS.total_cost_usdc || 0).toFixed(2)}</div></div>
      <div class="pcal-card"><div class="pcal-k">实时盯市浮盈</div>
        <div class="pcal-v ${totMtm >= 0 ? "up" : "down"}">${money(totMtm)}</div>
        <div class="pcal-s muted">按最新 CLOB Bid 计</div></div>
      <div class="pcal-card"><div class="pcal-k">已终审闭日真值</div>
        <div class="pcal-v up">${setS.finalized_count ?? 0} 场</div>
        <div class="pcal-s muted">次日首份常规报终审</div></div>
      <div class="pcal-card"><div class="pcal-k">7d 微仓准入进度</div>
        <div class="pcal-v" style="color:var(--amber)">${Number(A.accumulation_pct_7d ?? Math.min(100, (A.accumulation_pct_14d || 0) * 2)).toFixed(1)}%</div>
        <div class="pcal-s muted">${A.slots_accumulated ?? 0} / 2,016 槽</div></div>`;
  } else {
    strip = [1, 7, 30, 90].map(n => {
      const t = sum(days.slice(-n).map(d => byDay[d]));
      return `<div class="pcal-card"><div class="pcal-k">${n}D</div>
        <div class="pcal-v ${t.pnl >= 0 ? "up" : "down"}">${money(t.pnl)}</div>
        <div class="pcal-s ${t.pnl >= 0 ? "up" : "down"}">${pctTxt(pctOf(t.pnl, t.stake))}</div></div>`;
    }).join("");
  }

  const tone = (pnl, scale) => {
    const a = Math.min(1, Math.abs(pnl) / (scale || 1));
    const alpha = (0.18 + 0.62 * a).toFixed(2);
    return pnl >= 0 ? `background:rgba(46,160,67,${alpha})` : `background:rgba(218,54,51,${alpha})`;
  };
  const [y, m] = PNL_CAL.month.split("-").map(Number);
  const monthRows = days.filter(d => d.startsWith(PNL_CAL.month)).map(d => byDay[d]);
  const mt = sum(monthRows);
  const wins = monthRows.filter(r => (getPnl(r) || 0) > 0).length;
  const losses = monthRows.filter(r => (getPnl(r) || 0) < 0).length;
  const best = monthRows.length ? Math.max(...monthRows.map(r => getPnl(r) || 0)) : null;
  const worst = monthRows.length ? Math.min(...monthRows.map(r => getPnl(r) || 0)) : null;
  const head = `<div class="pcal-head">
    ${btn("shift", -1, "‹", false)}${btn("shift", 1, "›", false)}
    <span class="pcal-title">${PNL_CAL.mode === "daily" ? `${y} 年 ${m} 月` : `${y} 年`}</span>
    ${monthRows.length && PNL_CAL.mode === "daily" ? `<span class="pcal-total ${mt.pnl >= 0 ? "up" : "down"}">${val(mt.pnl, mt.stake)}</span>` : (sc === "expansion" ? `<span class="pill amber" style="font-size:11.5px">影子前向攒单期</span>` : "")}
    ${scopeSeg}
    <span class="pcal-seg">${btn("mode", "daily", "按日", PNL_CAL.mode === "daily")}${btn("mode", "monthly", "按月", PNL_CAL.mode === "monthly")}</span>
    <span class="pcal-seg">${btn("unit", "usd", "$", PNL_CAL.unit === "usd")}${btn("unit", "pct", "%", PNL_CAL.unit === "pct")}</span></div>`;
  let grid;
  if(PNL_CAL.mode === "monthly"){
    const months = Array.from({length: 12}, (_, i) => `${y}-${String(i + 1).padStart(2, "0")}`);
    const totals = months.map(mm => sum(days.filter(d => d.startsWith(mm)).map(d => byDay[d])));
    const scale = Math.max(1, ...totals.map(t => Math.abs(t.pnl)));
    grid = `<div class="pcal-grid pcal-months">${months.map((mm, i) => {
      const t = totals[i], has = days.some(d => d.startsWith(mm));
      const hasPendingExp = !has && allDays.some(r => r.event_date.startsWith(mm) && (r.exp_entries || 0) > 0);
      return `<div class="pcal-cell${has ? "" : (hasPendingExp ? " exp-open" : " empty")}" style="${has ? tone(t.pnl, scale) : ""}"
        ${(has || hasPendingExp) ? `onclick="pnlCalendarSet('month','${mm}');pnlCalendarSet('mode','daily')"` : ""}>
        <div class="pcal-d">${i + 1} 月</div>${has ? `<div class="pcal-p">${val(t.pnl, t.stake)}</div>` : (hasPendingExp ? `<span class="pcal-exp-tag">新赛道在途</span>` : "")}</div>`;
    }).join("")}</div>`;
  } else {
    const first = new Date(Date.UTC(y, m - 1, 1));
    const lead = first.getUTCDay();
    const n = new Date(Date.UTC(y, m, 0)).getUTCDate();
    const scale = Math.max(1, ...(monthRows.length ? monthRows.map(r => Math.abs(getPnl(r) || 0)) : [1]));
    const cells = [];
    for(let i = 0; i < lead; i++) cells.push(null);
    for(let d = 1; d <= n; d++) cells.push(`${PNL_CAL.month}-${String(d).padStart(2, "0")}`);
    while(cells.length % 7) cells.push(null);
    const weeks = [];
    for(let i = 0; i < cells.length; i += 7) weeks.push(cells.slice(i, i + 7));
    const rawByDay = {};
    allDays.forEach(x => { rawByDay[x.event_date] = x; });
    const dayCell = d => {
      if(!d) return `<div class="pcal-cell empty"></div>`;
      const r = byDay[d];
      const raw = rawByDay[d];
      const tipParts = [d];
      if(raw){
        if((raw.live_entries || 0) > 0 || raw.live_pnl_usdc != null){
          tipParts.push(`[实盘 T_max] 早盘A${raw.a_entries || 0}/双桶${raw.b_entries || 0} + 众数桶${raw.seb_entries || 0}笔 · 投$${(raw.staked_usdc || 0).toFixed(2)}${raw.live_pnl_usdc != null ? ` · 净利 ${money(raw.live_pnl_usdc)}` : ""}${raw.pending_entries ? ` · 待结${raw.pending_entries}` : ""}`);
        }
        if((raw.exp_entries || 0) > 0 || (raw.exp_truths_finalized || 0) > 0){
          tipParts.push(`[新赛道] 最低温${raw.exp_tmin_entries || 0}笔 / GISS ${raw.exp_giss_entries || 0}笔（投$${(raw.exp_staked_usdc || 0).toFixed(2)}）${raw.exp_pnl_usdc != null ? ` · 已结 ${money(raw.exp_pnl_usdc)}` : ""}${raw.exp_pending_entries ? ` · 待结${raw.exp_pending_entries}笔(浮盈 ${money(raw.exp_mtm_pnl_usdc || 0)})` : ""}${raw.exp_truths_finalized ? ` · 官方终审真值 ${raw.exp_truths_finalized} 场` : ""}`);
        }
      }
      let expSubTag = "";
      if(raw){
        if(sc === "live_real" && ((raw.exp_entries || 0) > 0)){
          expSubTag = raw.exp_pnl_usdc != null
            ? `<span class="pcal-exp-tag">新${money(raw.exp_pnl_usdc)}</span>`
            : `<span class="pcal-exp-tag">新${raw.exp_pending_entries || raw.exp_entries}待</span>`;
        } else if(sc === "expansion" && !r){
          if((raw.exp_pending_entries || 0) > 0){
            expSubTag = `<span class="pcal-exp-tag">${raw.exp_pending_entries}待 ${money(raw.exp_mtm_pnl_usdc || 0)}</span>`;
          } else if((raw.exp_truths_finalized || 0) > 0){
            expSubTag = `<span class="pcal-exp-tag" style="opacity:.78">真值${raw.exp_truths_finalized}场</span>`;
          }
        }
      }
      const extraCellCls = (!r && sc === "expansion" && raw && (raw.exp_pending_entries || 0) > 0)
        ? " exp-open"
        : ((!r && sc === "expansion" && raw && (raw.exp_truths_finalized || 0) > 0) ? " exp-truth" : (r ? "" : " idle"));
      return `<div class="pcal-cell${extraCellCls}" style="${r ? tone(getPnl(r) || 0, scale) : ""}" title="${attr(tipParts.join("\n"))}">
        <div class="pcal-d">${Number(d.slice(8))}</div>${
          r ? `<div class="pcal-p">${val(getPnl(r) || 0, getCost(r) || 0)}</div>`
            : (raw && sc !== "expansion" && (raw.live_entries || 0) > 0 ? `<div class="pcal-p muted">待结算</div>` : "")
        }${expSubTag}</div>`;
    };
    grid = `<div class="pcal-grid">${["日","一","二","三","四","五","六","周"].map(x => `<div class="pcal-wd">${x}</div>`).join("")}${
      weeks.map(w => {
        const t = sum(w.filter(d => d && byDay[d]).map(d => byDay[d]));
        const any = w.some(d => d && byDay[d]);
        return w.map(dayCell).join("") + `<div class="pcal-wk ${t.pnl >= 0 ? "up" : "down"}">${any ? val(t.pnl, t.stake) : ""}</div>`;
      }).join("")}</div>`;
  }
  const stats = PNL_CAL.mode === "daily" && monthRows.length ? `<div class="pcal-stats">
    胜率 <b>${(100 * wins / Math.max(1, wins + losses)).toFixed(0)}%</b> <span class="muted">(${wins} 盈 ${losses} 亏)</span>
    · 最好 <b class="up">${money(best)}</b> · 最差 <b class="down">${money(worst)}</b></div>`
    : (sc === "expansion" ? `<div class="pcal-stats muted" style="font-size:12px">当前视角：<b style="color:#38bdf8">新赛道专项账本</b>（含影子前向与实盘授权单；明日次日首份常规 METAR 落地后自动点亮首格绿/红已结日历）</div>` : "");
  return `<div class="pcal-wrap"><div class="pcal-box">${head}${stats}${grid}</div><div class="pcal-strip">${strip}</div></div>`;
}
function calcOddsHealth(px, wr, gateEdge){
  const p = px != null && isFinite(Number(px)) ? Number(px) : null;
  if(p == null || p <= 0 || p >= 1) return null;
  const odds = (1 - p) / p;
  const needWins = p / (1 - p);
  const bias = p <= 0.35 ? "强正偏" : p <= 0.55 ? "均衡" : p <= 0.70 ? "中负偏" : "强负偏";
  const w = wr != null && isFinite(Number(wr)) ? Number(wr) : null;
  const edge = w != null ? (w - p) : null;
  const fStar = edge != null ? edge / (1 - p) : null;
  let grade = "待结", cls = "";
  if(edge != null){
    if(edge <= 0){ grade = "透支"; cls = "red"; }
    else if((p > 0.70 && edge < 0.08) || fStar < 0.12){ grade = "薄垫"; cls = "amber"; }
    else { grade = "健康"; cls = "green"; }
  }
  const g = gateEdge != null && isFinite(Number(gateEdge)) ? Number(gateEdge) : null;
  const tips = [
    `买入均价 ${p.toFixed(3)} · 净赔率 ${odds.toFixed(2)}:1（${bias}）`,
    `输 1 笔需赢 ${needWins.toFixed(2)} 笔回本`,
  ];
  if(w != null){
    tips.push(`胜率 ${(w * 100).toFixed(1)}% · 边际 ${edge >= 0 ? "+" : ""}${(edge * 100).toFixed(1)}% · 全凯利 ${(fStar * 100).toFixed(1)}%`);
  }
  if(g != null){
    const thinGate = p > 0.70 && g < 0.08;
    tips.push(`配置入场门槛 ${(g * 100).toFixed(1)}%${thinGate ? "（⚠ 强负偏+薄门槛，须防尾部反杀）" : ""}`);
  }
  return {p, odds, needWins, bias, wr: w, edge, fStar, grade, cls, tip: tips.join("\n")};
}
function _laneStatsSummaryBox(){
  const OBS = D.obs_vs_fc_shift_lane || {};
  const SEB = D.seb_edge_stop_lane || {};
  const EXP_MON = D.expansion_temp_monitor || {};
  const EXP_E2E = EXP_MON.e2e_ledger || {};
  const EXP_SB = EXP_E2E.strategy_board || {};
  const EXP_BY_LANE = EXP_SB.by_lane || {};
  const EXP_MODE = EXP_E2E.mode || {};
  const expDials = EXP_MODE.lanes_dials || {};
  const expTminAgg = EXP_BY_LANE.daily_tmin_sbl || {};
  const expGissAgg = EXP_BY_LANE.macro_giss_loti || {};
  const expHasBoard = Boolean(EXP_E2E.available);
  if(!OBS.available && !SEB.available && !expHasBoard) return "";
  const subs = OBS.by_sub_lane || [];
  const byKey = Object.fromEntries(subs.map(s => [s.key, s]));
  const subA = byKey.A_live || {};
  const subB = byKey.B_live || {};
  const subC = byKey.C_live || {};
  const subZ0 = byKey.A_zone0_control || {};
  const HE = SEB.evaluations || {};
  const modes = SEB.by_mode || [];
  const byMode = Object.fromEntries(modes.map(m => [m.key, m]));
  const mT1 = byMode.TAKER_1B || {};
  const mT2 = byMode.TAKER_2B || {};
  const mMk = byMode.MAKER_1B || {};
  const enableC = (OBS.settings || {}).enable_sub_lane_c === true;

  const pct = v => v == null ? "—" : ((+v) * 100).toFixed(1) + "%";
  const sPct = v => v == null ? "—" : ((+v) >= 0 ? "+" : "−") + Math.abs((+v) * 100).toFixed(1) + "%";
  const sCent = v => v == null ? "—" : ((+v) >= 0 ? "+" : "−") + Math.abs((+v) * 100).toFixed(1) + "¢";
  const p3 = v => v == null ? "—" : (+v).toFixed(3);
  const sUsd = v => v == null ? "—" : ((+v) >= 0 ? "+" : "−") + "$" + Math.abs(+v).toFixed(2);
  const cls = v => v == null ? "muted" : (+v > 0 ? "up" : (+v < 0 ? "down" : "muted"));

  const pickPx = x => {
    if(!x) return null;
    if(x.settled_entry_avg_price != null) return +x.settled_entry_avg_price;
    if(x.entry_avg_price != null) return +x.entry_avg_price;
    return x.avg_price != null ? +x.avg_price : null;
  };
  const pickEvEdge = (x, wr, px) => {
    if(x && x.ev_edge != null) return +x.ev_edge;
    return (wr != null && px != null) ? (wr - px) : null;
  };
  const pickEvEntry = (x, settled, pnl) => {
    if(x && x.ev_per_entry_usdc != null) return +x.ev_per_entry_usdc;
    return (settled > 0 && pnl != null) ? (pnl / settled) : null;
  };
  const mkFromAgg = (name, tag, x, opts) => {
    const entries = x.entries ?? 0;
    const settled = x.settled_entries ?? 0;
    const pending = x.pending_entries ?? Math.max(0, entries - settled);
    const wins = x.wins ?? 0;
    const wr = settled > 0 ? (x.hit_rate != null ? +x.hit_rate : wins / settled) : null;
    const px = pickPx(x);
    const evEdge = settled > 0 ? pickEvEdge(x, wr, px) : null;
    const evEntry = pickEvEntry(x, settled, x.pnl_usdc);
    const evShare = x.ev_per_share != null ? +x.ev_per_share : null;
    const cost = Number(x.cost_usdc || 0);
    const staked = x.staked_usdc != null ? Number(x.staked_usdc) : cost;
    const shares = x.settled_basket_shares != null ? +x.settled_basket_shares
      : (evShare != null && Math.abs(evShare) > 1e-9 && x.pnl_usdc != null ? Math.abs(+x.pnl_usdc / evShare) : (px != null && px > 0 && cost > 0 ? cost / px : 0));
    const pnl = settled > 0 && x.pnl_usdc != null ? +x.pnl_usdc : null;
    const roi = settled > 0 && x.roi != null ? +x.roi : (cost > 0 && pnl != null ? pnl / cost : null);
    return {
      name, tag, entries, pending, settled, wins, wr, px,
      allPx: x.entry_avg_price != null ? +x.entry_avg_price : (x.avg_price != null ? +x.avg_price : null),
      legPx: x.avg_price != null ? +x.avg_price : null,
      filledLegs: x.filled_legs ?? 0,
      evEdge, evEntry, evShare, shares, cost, staked, pnl, roi,
      ...(opts || {}),
    };
  };
  const combineRows = (name, tag, rows, opts) => {
    const entries = rows.reduce((a, r) => a + r.entries, 0);
    const pending = rows.reduce((a, r) => a + r.pending, 0);
    const settled = rows.reduce((a, r) => a + r.settled, 0);
    const wins = rows.reduce((a, r) => a + r.wins, 0);
    const cost = rows.reduce((a, r) => a + r.cost, 0);
    const staked = rows.reduce((a, r) => a + (r.staked ?? r.cost), 0);
    const shares = rows.reduce((a, r) => a + (r.shares || 0), 0);
    const pnl = settled > 0 ? rows.reduce((a, r) => a + (r.pnl || 0), 0) : null;
    const wr = settled > 0 ? wins / settled : null;
    let pn = 0, pd = 0;
    rows.forEach(r => {
      const w = settled > 0 ? r.settled : r.entries;
      if(w > 0 && r.px != null){ pn += r.px * w; pd += w; }
    });
    const px = pd > 0 ? pn / pd : null;
    return {
      name, tag, entries, pending, settled, wins, wr, px,
      allPx: px, legPx: null, filledLegs: 0,
      evEdge: (wr != null && px != null) ? (wr - px) : null,
      evShare: (settled > 0 && shares > 0 && pnl != null) ? (pnl / shares) : null,
      evEntry: (settled > 0 && pnl != null) ? (pnl / settled) : null,
      shares, cost, staked, pnl,
      roi: (settled > 0 && cost > 0 && pnl != null) ? (pnl / cost) : null,
      ...(opts || {}),
    };
  };
  const sebTotalRow = (() => {
    const entries = HE.live_entries ?? 0;
    const settled = HE.live_settled_entries ?? 0;
    const pending = HE.live_pending_entries ?? Math.max(0, entries - settled);
    const wins = HE.live_wins ?? 0;
    const wr = settled > 0 ? (HE.live_hit_rate != null ? +HE.live_hit_rate : wins / settled) : null;
    const px = HE.live_settled_entry_avg_price != null ? +HE.live_settled_entry_avg_price
      : (HE.live_entry_avg_price != null ? +HE.live_entry_avg_price
        : (HE.live_avg_price != null ? +HE.live_avg_price : pickPx(mT1)));
    const evEdge = settled > 0
      ? (HE.live_ev_edge != null ? +HE.live_ev_edge : (wr != null && px != null ? wr - px : null))
      : null;
    const pnl = settled > 0 && HE.live_pnl_usdc != null ? +HE.live_pnl_usdc : null;
    const evEntry = HE.live_ev_per_entry_usdc != null ? +HE.live_ev_per_entry_usdc
      : (settled > 0 && pnl != null ? pnl / settled : null);
    const evShare = HE.live_ev_per_share != null ? +HE.live_ev_per_share : null;
    const cost = Number(HE.live_cost_usdc || 0);
    const staked = HE.live_staked_usdc != null ? Number(HE.live_staked_usdc) : cost;
    const shares = HE.live_settled_basket_shares != null ? +HE.live_settled_basket_shares
      : (evShare != null && Math.abs(evShare) > 1e-9 && pnl != null ? Math.abs(pnl / evShare) : (px != null && px > 0 && cost > 0 ? cost / px : 0));
    const roi = settled > 0 && HE.live_roi != null ? +HE.live_roi : (cost > 0 && pnl != null ? pnl / cost : null);
    return {
      name: "众数桶车道",
      tag: "全线",
      entries, pending, settled, wins, wr, px,
      allPx: HE.live_entry_avg_price != null ? +HE.live_entry_avg_price : (HE.live_avg_price != null ? +HE.live_avg_price : null),
      legPx: HE.live_avg_price != null ? +HE.live_avg_price : null,
      filledLegs: HE.live_filled_legs ?? 0,
      evEdge, evEntry, evShare, shares, cost, staked, pnl, roi,
      isLiveCore: true,
      gateEdge: ((SEB.settings || {}).edge_steady ?? null),
    };
  })();

  const OS = OBS.settings || {};
  const HS = SEB.settings || {};
  const enableB = OS.enable_sub_lane_b !== false;
  const hasVarGateA = OS.enable_p0_variance_precision_ratio_a === true;
  const varGateCodeA = OS.p0_variance_cap_at_bucket_width_a === true ? "I-1b" : "I-1a";
  const coldCushKA = (OS.cold_upper_cushion_sigma_k_a != null && Number(OS.cold_upper_cushion_sigma_k_a) > 0) ? Number(OS.cold_upper_cushion_sigma_k_a) : 0;
  const fmtTauShort = v => v == null || !isFinite(Number(v)) ? "—" : Number(v).toFixed(Number(v) * 100 % 1 === 0 ? 2 : 3).replace(/0$/, "");
  const tauPosA = OS.min_tau_pos_a ?? 0.35;
  const tauNegA = OS.min_tau_neg_a ?? tauPosA;
  const tauMaxA = OS.max_tau_a ?? 0.50;
  const tauSpanA = Number(tauPosA) === Number(tauNegA)
    ? `τ∈[${fmtTauShort(tauPosA)},${fmtTauShort(tauMaxA)})`
    : `热[${fmtTauShort(tauPosA)},${fmtTauShort(tauMaxA)})/冷[${fmtTauShort(tauNegA)},${fmtTauShort(tauMaxA)})`;
  const subATag = `${tauSpanA} ${hasVarGateA ? `0参方差比(${varGateCodeA})` : "P_seb单桶"}${coldCushKA > 0 ? `·冷垫≥${coldCushKA}σ` : ""}${OS.forbid_open_tail_bucket_a ? "·禁开口桶" : ""}${OS.taker_require_min_order_shares_a === false ? "·免5股" : "·≥5股"}`;
  const subBS4 = (OS.max_upper_tail_prob_b != null || OS.forbid_cold_underdog_b) ? "·上尾锁" : "";
  const subBTag = enableB
    ? `τ≥${fmtTauShort(OS.min_tau_b ?? 0.45)} ${OS.use_pure_p1_b ? "纯P1双桶" : "双桶"}${subBS4}`
    : "已关停·历史";
  const obsSubRows = [
    mkFromAgg("↳ 早盘偏移A", subATag, subA, {subRow: true, gateEdge: OS.min_net_edge_a ?? OS.min_seb_edge_a ?? 0.0}),
  ];
  if(enableB || (subB.entries ?? 0) > 0){
    obsSubRows.push(mkFromAgg("↳ 双桶兜底车道", subBTag, subB, {subRow: true, isPair: true, retired: !enableB, gateEdge: OS.min_seb_pair_edge_b ?? 0.04}));
  }
  if(enableC || (subC.entries ?? 0) > 0){
    obsSubRows.push(mkFromAgg("↳ 过峰C", enableC ? "过峰0桶" : "已退役·历史", subC, {subRow: true, retired: !enableC}));
  }
  const obsTotalTag = enableB ? "A+B合计" : ((subB.entries ?? 0) > 0 ? "早盘A(含历史B)" : "早盘A");
  const obsTotalRow = combineRows("偏移/辅助线", obsTotalTag, obsSubRows, {isLiveCore: true});

  const liveCoreRows = [];
  if(OBS.available || obsTotalRow.entries > 0) liveCoreRows.push(obsTotalRow);
  if(SEB.available) liveCoreRows.push(sebTotalRow);

  const displayRows = [];
  if(OBS.available || obsTotalRow.entries > 0){
    displayRows.push(obsTotalRow, ...obsSubRows);
  }
  if(SEB.available){
    const enableMaker = HS.enable_maker_wide === true;
    const tag1B = HS.mode_inversion_1b_veto_to_2b
      ? (HS.mode_inversion_1b_bayes_kelly_bypass ? "0魔数倒挂(π_Bayes直通)·乘积占优" : "0魔数倒挂门·乘积占优")
      : (HS.require_bayes_product_dominance_1b ? "0参乘积占优" : "");
    const tag2B = HS.enable_zero_magic_2b_v_bracket ? "0魔数V型括号(B5a)" : "";
    displayRows.push(sebTotalRow);
    if((mT1.entries ?? 0) > 0) displayRows.push(mkFromAgg("↳ 众数桶车道 · 1B 单桶", tag1B, mT1, {subRow: true}));
    if((mT2.entries ?? 0) > 0) displayRows.push(mkFromAgg("↳ 众数桶车道 · 2B 双桶", tag2B, mT2, {subRow: true, isPair: true}));
    if((mMk.entries ?? 0) > 0) displayRows.push(mkFromAgg("↳ MAKER_1B 宽差挂单", enableMaker ? "" : "已停用·历史", mMk, {subRow: true, retired: !enableMaker}));
  }

  const grandTotalRow = combineRows("在役实盘合计", "不含0桶对照", liveCoreRows, {isTotal: true});
  const totEntries = grandTotalRow.entries;
  displayRows.push(grandTotalRow);
  if((subZ0.entries ?? 0) > 0){
    displayRows.push(mkFromAgg("对照 · 早盘A 0桶影子", "影子对照", subZ0, {isShadow: true}));
  }

  let expRowsHtml = "";
  let expCombBands = null;
  if(expHasBoard){
    const d1Cfg = expDials.daily_tmin_sbl || {}, d2Cfg = expDials.macro_giss_loti || {};
    const tminLive = EXP_MODE.execution_mode === "production_live" && Boolean(d1Cfg.live_submit_authorized);
    const gissLive = EXP_MODE.execution_mode === "production_live" && Boolean(d2Cfg.live_submit_authorized);
    const rTmin = mkFromAgg(
      "新赛道 I · 24城每日最低温",
      `夜间SBL·6CH · ${tminLive ? "实盘已开" : "影子前向"}`,
      expTminAgg,
      {isLiveCore: true, isShadow: !tminLive, gateEdge: d1Cfg.min_net_edge ?? 0.03, mtmPnl: expTminAgg.mtm_unrealized_pnl_usdc ?? 0}
    );
    const rGiss = mkFromAgg(
      "新赛道 II · NASA GISS 月度距平/排名",
      `ERA5+6集合15d · ${gissLive ? "实盘已开" : "影子前向"}`,
      expGissAgg,
      {isLiveCore: true, isShadow: !gissLive, gateEdge: d2Cfg.min_net_edge ?? 0.03, mtmPnl: expGissAgg.mtm_unrealized_pnl_usdc ?? 0}
    );
    const rExpTot = combineRows(
      "新赛道双线合计",
      (tminLive || gissLive) ? "独立账本·含实盘" : "独立账本·影子前向($0真金)",
      [rTmin, rGiss],
      {isExpTotal: true, isShadow: !(tminLive || gissLive), mtmPnl: (rTmin.mtmPnl || 0) + (rGiss.mtmPnl || 0)}
    );
    const tminBands = Object.fromEntries((expTminAgg.by_price_band || []).map(b => [b.key, b]));
    const gissBands = Object.fromEntries((expGissAgg.by_price_band || []).map(b => [b.key, b]));
    expCombBands = {tminBands, gissBands, rTmin, rGiss, rExpTot};
  }
  if(!totEntries && !(subZ0.entries ?? 0) && !expHasBoard) return "";

  const fmtStake = r => {
    const stk = r.staked ?? r.cost ?? 0;
    const cst = r.cost ?? 0;
    if(!stk && !cst) return "—";
    const tip = Math.abs(stk - cst) > 0.01 ? `总投入 $${stk.toFixed(2)}（已结算成本 $${cst.toFixed(2)}）` : `已结算成本 $${cst.toFixed(2)}`;
    return `<span title="${attr(tip)}">$${stk.toFixed(2)}</span>`;
  };
  const renderStatRow = r => {
    const rowCls = r.isExpTotal ? "pcal-lane-exp-tot" : (r.isTotal ? "pcal-lane-total" : (r.subRow ? "pcal-lane-sub" : (r.retired ? "pcal-lane-muted" : "")));
    const tagPill = r.tag ? ` <span class="pill${r.isShadow ? " amber" : ""}">${h(r.tag)}</span>` : "";
    const pxParts = [];
    if(r.isPair) pxParts.push(`双桶组合均价（按每笔两腿成交价之和计；单腿均价 ${p3(r.legPx)}，共 ${r.filledLegs} 腿）`);
    else pxParts.push(`已结算按笔均价 ${p3(r.px)}`);
    if(r.allPx != null && r.px != null && Math.abs(r.allPx - r.px) > 0.0005){
      pxParts.push(`全部已成交均价 ${p3(r.allPx)}`);
    }
    const dispPx = r.px != null ? r.px : r.allPx;
    const evParts = [`每笔 EV = 总盈亏 ÷ 已结算笔数 = ${sUsd(r.evEntry)}/笔`];
    if(r.evEdge != null) evParts.push(`票面 EV(胜−价) = ${sPct(r.evEdge)}`);
    if(r.evShare != null) evParts.push(`按股实得 EV = ${sCent(r.evShare)}/股（已结股数 ${(r.shares||0).toFixed(1)}）`);
    const entryTxt = r.pending ? `${r.entries} <span class="muted">(${r.pending}待)</span>` : `${r.entries}`;
    const nameHtml = (r.isTotal || r.isExpTotal || r.isLiveCore) ? `<b>${h(r.name)}</b>` : h(r.name);
    const oh = r.settled ? calcOddsHealth(dispPx, r.wr, r.gateEdge) : (dispPx != null ? calcOddsHealth(dispPx, null, r.gateEdge) : null);
    const oddsCell = oh
      ? `<td class="mono" title="${attr(oh.tip)}" style="white-space:nowrap">${oh.odds.toFixed(2)}:1 ${oh.cls ? `<span class="pill ${oh.cls}" style="padding:0 5px;font-size:10px">${h(oh.grade)}</span>` : `<span class="muted">${h(oh.grade)}</span>`}</td>`
      : `<td class="mono muted">—</td>`;
    const pnlCellTxt = r.settled
      ? `<b>${sUsd(r.pnl)}</b> <span class="muted">(${sPct(r.roi)})</span>`
      : (r.pending
        ? (r.mtmPnl != null ? `<span class="${cls(r.mtmPnl)}" title="未结算持仓按最新 CLOB 买一价计算的实时盯市浮盈">待结 · 浮${sUsd(r.mtmPnl)}</span>` : `<span class="muted">待结</span>`)
        : "—");
    return `<tr class="${rowCls}">
      <td>${nameHtml}${tagPill}</td>
      <td class="mono">${entryTxt}</td>
      <td class="mono">${r.settled}(${r.wins})</td>
      <td class="mono"><b>${pct(r.wr)}</b></td>
      <td class="mono" title="${attr(pxParts.join(" · "))}">${p3(dispPx)}</td>
      ${oddsCell}
      <td class="mono ${cls(r.evEntry)}" title="${attr(evParts.join(" · "))}"><b>${sUsd(r.evEntry)}</b></td>
      <td class="mono">${fmtStake(r)}</td>
      <td class="mono ${r.settled ? cls(r.pnl) : "muted"}">${pnlCellTxt}</td>
    </tr>`;
  };
  if(expCombBands){
    const setCnt = ((EXP_E2E.settlements_summary || {}).finalized_count) ?? 0;
    const l2Slots = ((EXP_MON.l2_archiver || {}).slots_accumulated) ?? 0;
    expRowsHtml = `<tr class="pcal-lane-exp-grp"><td colspan="9"><span style="color:#38bdf8">◆</span> 新市场扩展赛道（独立账本 <code>expansion_temp_ssot.db</code> · 5m 多档 L2 已攒 ${l2Slots} 槽 · 官方终审真值 ${setCnt} 场 · 与上方在役实盘真金严格分账）</td></tr>`
      + renderStatRow(expCombBands.rTmin)
      + renderStatRow(expCombBands.rGiss)
      + renderStatRow(expCombBands.rExpTot);
  }
  const trHtml = displayRows.map(renderStatRow).join("") + expRowsHtml;

  // Price-band breakdown (<0.30 / 0.30-0.55 / >=0.55) across active live total, OBS, and SEB.
  const obsBands = Object.fromEntries((OBS.by_price_band || []).map(b => [b.key, b]));
  const sebBands = Object.fromEntries((SEB.by_price_band || []).map(b => [b.key, b]));
  const bandMeta = [
    ["low", "<0.30 低价高赔", "低 <0.30"],
    ["mid", "0.30–0.55 中价", "中 0.30–0.55"],
    ["high", "≥0.55 高价低赔", "高 ≥0.55"],
  ];
  const hasBands = (OBS.by_price_band && OBS.by_price_band.length) || (SEB.by_price_band && SEB.by_price_band.length);
  let bandFold = "";
  if(hasBands){
    const combineBand = (key, label) => combineRows(
      label, "", [mkFromAgg("", "", obsBands[key] || {}), mkFromAgg("", "", sebBands[key] || {})], {isTotal: true}
    );
    const combBandRows = bandMeta.map(([k, lbl, shortLbl]) => ({shortLbl, row: combineBand(k, lbl)}));
    const summaryChips = combBandRows.map(({shortLbl, row}) => {
      if(!row.settled) return `${h(shortLbl)} —`;
      return `${h(shortLbl)} <span class="${cls(row.pnl)}">${sUsd(row.pnl)} (${sUsd(row.evEntry)}/笔)</span>`;
    }).join(" · ");
    const buildBandBody = () => {
      const grpHead = title => `<tr class="pcal-band-grp"><td colspan="9">${h(title)}</td></tr>`;
      const enableMaker = (SEB.settings || {}).enable_maker_wide === true;
      const parts = [
        grpHead(enableB ? `在役实盘合计（早盘偏移A / 双桶兜底车道 + 众数桶车道）` : `在役实盘合计（早盘偏移A + 众数桶车道）`),
        ...combBandRows.map(({row}) => renderStatRow({...row, isTotal: false})),
      ];
      if(OBS.by_price_band && OBS.by_price_band.length){
        parts.push(grpHead(enableB ? `偏移/辅助线（早盘偏移A / 双桶兜底车道${enableC ? " / 过峰C" : ""}）` : `偏移/辅助线（早盘偏移A${(subB.entries ?? 0) > 0 ? " · 含历史B" : ""}${enableC ? " / 过峰C" : ""}）`));
        parts.push(...bandMeta.map(([k, lbl]) => renderStatRow(mkFromAgg(lbl, "", obsBands[k] || {}, {subRow: true}))));
      }
      if(SEB.by_price_band && SEB.by_price_band.length){
        parts.push(grpHead(`众数桶车道（1B / 2B${enableMaker ? " / MAKER_1B" : ""}）`));
        parts.push(...bandMeta.map(([k, lbl]) => renderStatRow(mkFromAgg(lbl, "", sebBands[k] || {}, {subRow: true}))));
      }
      if(expCombBands){
        parts.push(grpHead("新市场扩展赛道合计（24城每日最低温 + NASA GISS 月度宏观）"));
        parts.push(...bandMeta.map(([k, lbl]) => renderStatRow(
          combineRows(lbl, "", [mkFromAgg("", "", expCombBands.tminBands[k] || {}), mkFromAgg("", "", expCombBands.gissBands[k] || {})], {subRow: true})
        )));
      }
      return `<div class="scroll" style="margin-top:6px"><table class="os-tab pcal-lane-tab"><thead><tr>
        <th>买入价段（按笔合价）</th><th>笔(待)</th><th>结(盈)</th><th>胜率</th><th>均价</th><th>赔率健康</th><th>每笔 EV</th><th>累计投入</th><th>总盈亏 (ROI)</th>
      </tr></thead><tbody>${parts.join("")}</tbody></table></div>`;
    };
    const bandSum = `按买入价段拆解（低 / 中 / 高价） <span class="muted mono" style="font-weight:400">${summaryChips}</span>`;
    bandFold = typeof lazyDetails === "function"
      ? lazyDetails(bandSum, buildBandBody, 'class="os-fold pcal-band-fold"')
      : `<details class="os-fold pcal-band-fold"><summary>${bandSum}</summary>${buildBandBody()}</details>`;
  }

  return `<div class="os-box pcal-lane-box">
    <div class="os-box-t">各车道胜率 · 均价 · 每笔 EV · 总盈亏 <span class="muted" style="font-weight:400">胜率按已结笔 · 每笔 EV = 实盘总盈亏 ÷ 已结笔数（&gt;0 必赚，悬停看票面/按股 EV）</span></div>
    <div class="scroll"><table class="os-tab pcal-lane-tab"><thead><tr>
      <th>策略车道</th><th>笔(待)</th><th>结(盈)</th><th>胜率</th><th>均价</th><th title="净赔率=(1−p)/p（赢1赚÷输1亏）· 定级：负边际=透支(红)，强负偏(p>0.70)边际<8%或全凯利<12%=薄垫(琥珀)，其余正边际=健康(绿)；悬停看回本比与偏度">赔率健康</th><th title="实盘总盈亏 ÷ 已结算笔数（>0 即赚钱；悬停单元格可查看票面 EV 与按股 EV）">每笔 EV</th><th title="该车道累计实盘总投入（悬停看已结算成本）">累计投入</th><th>总盈亏 (ROI)</th>
    </tr></thead><tbody>${trHtml}</tbody></table></div>${bandFold}
  </div>`;
}
function _pnlCalendarDailyTableHtml(){
  const rows = _combinedActiveLaneDays();
  const usd = v => v==null ? "—" : (v>=0?"+":"−") + "$" + Math.abs(+v).toFixed(2);
  const pct = v => v==null ? "—" : (v>=0?"+":"−") + Math.abs(100*(+v)).toFixed(1) + "%";
  const pct0 = v => v==null ? "—" : (100*(+v)).toFixed(1) + "%";
  const obsCfgDaily = ((D.obs_vs_fc_shift_lane || {}).settings || {});
  const enableBDaily = obsCfgDaily.enable_sub_lane_b !== false;
  const enableC = obsCfgDaily.enable_sub_lane_c === true;
  const hasHistBDaily = rows.some(r => (r.b_entries || 0) > 0);
  const buildDailyTableBody = () => {
    const dayRows = rows.slice(0, 30).map(r => {
      const hrTxt = r.live_settled_entries ? `${pct0(r.hit_rate)} <span class="muted">(${r.wins||0}/${r.live_settled_entries})</span>` : "—";
      const abTxt = enableC
        ? `${r.a_entries||0}/${r.b_entries||0}/${r.c_entries||0}`
        : (enableBDaily
          ? `${r.a_entries||0}/${r.b_entries||0}`
          : ((r.b_entries || 0) > 0 ? `${r.a_entries||0} <span class="muted">(+${r.b_entries}B)</span>` : `${r.a_entries||0}`));
      const expCntTxt = (r.exp_entries || 0) > 0
        ? `<span style="color:#38bdf8;font-weight:650">${r.exp_tmin_entries || 0}/${r.exp_giss_entries || 0}</span>${r.exp_pending_entries ? ` <span class="muted">(${r.exp_pending_entries}待)</span>` : ""}`
        : ((r.exp_truths_finalized || 0) > 0 ? `<span class="muted" title="该事件日已自动终审官方最低温真值">真值${r.exp_truths_finalized}场</span>` : "—");
      const expPnlTxt = r.exp_pnl_usdc != null
        ? `<span class="${r.exp_pnl_usdc >= 0 ? "up" : "down"}">${usd(r.exp_pnl_usdc)}</span>`
        : ((r.exp_pending_entries || 0) > 0 ? `<span class="${(r.exp_mtm_pnl_usdc || 0) >= 0 ? "up" : "down"}">浮${usd(r.exp_mtm_pnl_usdc || 0)}</span>` : "—");
      return `<tr><td class="mono">${h(r.event_date)}</td>
        <td class="mono">${abTxt}</td>
        <td class="mono">${r.seb_entries||0}</td>
        <td class="mono">${hrTxt}</td>
        <td class="mono">$${(r.staked_usdc||0).toFixed(2)}</td>
        <td class="mono">$${(r.live_cost_usdc||0).toFixed(2)}</td>
        <td class="mono ${r.live_pnl_usdc==null?"muted":(r.live_pnl_usdc>=0?"up":"down")}">${usd(r.live_pnl_usdc)}</td>
        <td class="mono ${r.live_roi==null?"muted":(r.live_roi>=0?"up":"down")}">${pct(r.live_roi)}</td>
        <td class="mono">${expCntTxt}</td>
        <td class="mono">${expPnlTxt}</td>
        <td class="mono muted">${r.pending_entries||0}</td></tr>`;
    }).join("");
    const abColHdr = enableBDaily ? `早盘A/双桶兜底${enableC ? "/C" : ""}` : `早盘A${hasHistBDaily ? "(含历史B)" : ""}${enableC ? "/C" : ""}`;
    return `<div class="scroll" style="max-height:340px;margin-top:6px"><table class="os-tab"><thead><tr>
      <th>事件日</th><th>${abColHdr}</th><th>众数桶笔</th><th>实盘命中率</th><th>实盘总投入</th><th>已结投入</th><th>实盘净盈亏</th><th>实盘 ROI</th><th>新赛道(Tmin/GISS)</th><th>新赛道盈亏/浮盈</th><th>实盘待结</th>
    </tr></thead><tbody>${dayRows}</tbody></table></div>`;
  };
  const dailySummary = enableBDaily
    ? `每日盈亏统计明细 <span class="muted">在役实盘全线 + 新市场双赛道同日对照 · 近 ${Math.min(rows.length, 30)} 个事件日</span>`
    : `每日盈亏统计明细 <span class="muted">在役实盘全线 + 新市场双赛道同日对照 · 近 ${Math.min(rows.length, 30)} 个事件日</span>`;
  return rows.length
    ? (typeof lazyDetails === "function"
      ? lazyDetails(dailySummary, buildDailyTableBody, 'class="os-fold" style="margin-top:8px"')
      : `<details class="os-fold" style="margin-top:8px"><summary>${dailySummary}</summary>${buildDailyTableBody()}</details>`)
    : `<div class="card muted" style="margin-top:6px">在役策略尚无事件日评估或成交记录。</div>`;
}
function pnlCalendar(){
  setTimeout(_pnlCalendarStartPoll, 0);
  const dailyTable = _pnlCalendarDailyTableHtml();
  return `<div class="pcal-board-head"><h2>盈亏日历与策略看板</h2><span class="muted" style="display:inline-flex;align-items:center;gap:8px;flex-wrap:wrap"><span>事件日绿赚红亏 · 右侧近 1/7/30/90 结算日 · 每 60s 自动刷新</span><button type="button" id="pcal-refresh-btn" class="pcal-b" style="font-size:12px;padding:2px 8px" onclick="pnlCalendarRefresh(true)">↻ 刷新盈亏</button><span id="pcal-live-ts" class="mono" style="font-size:11px"></span></span></div>
  <style>
  .pcal-board-head{display:flex;align-items:baseline;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:6px}
  .pcal-board-head h2{margin:0}
  .pcal-board-head .muted{font-size:12px}
  .pcal-wrap{display:grid;grid-template-columns:minmax(0,640px) minmax(180px,1fr);gap:8px;align-items:start;margin:6px 0}
  @media (max-width:900px){.pcal-wrap{grid-template-columns:minmax(0,1fr)}}
  .pcal-strip{display:grid;grid-template-columns:repeat(2,1fr);gap:8px;margin:0}
  .pcal-card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px;text-align:center}
  .pcal-k{font-weight:600}.pcal-v{font-size:22px;font-weight:700}.pcal-s{font-size:13px}
  .pcal-box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;min-width:0;max-width:100%;overflow:hidden}
  .pcal-head{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
  .pcal-title{font-size:20px;font-weight:700;margin-left:6px}.pcal-total{font-size:18px;font-weight:600}
  .pcal-seg{display:inline-flex;gap:2px;margin-left:6px}
  .pcal-b{background:transparent;border:1px solid var(--line);border-radius:6px;padding:3px 10px;cursor:pointer;color:inherit}
  .pcal-b.on{background:rgba(46,160,67,.55);border-color:transparent}
  .pcal-stats{margin:8px 0 4px;overflow-wrap:anywhere}
  .pcal-grid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr)) minmax(0,1.15fr);gap:4px;margin-top:6px}
  .pcal-months{grid-template-columns:repeat(6,minmax(0,1fr))}
  .pcal-wd{text-align:center;color:var(--muted);font-size:12px;min-width:0}
  .pcal-cell{border-radius:7px;min-height:40px;padding:2px 3px;text-align:center;background:rgba(127,127,127,.08);min-width:0;overflow:hidden}
  .pcal-cell.empty{background:transparent}.pcal-cell.idle{opacity:.7}
  .pcal-d{font-size:14px}.pcal-p{font-size:12px;font-weight:600;font-family:ui-monospace,monospace}
  .pcal-wk{display:flex;align-items:center;justify-content:center;font-weight:600;font-size:12px;font-family:ui-monospace,monospace;min-width:0;overflow:hidden}
  @media (max-width:640px){
    .pcal-strip{grid-template-columns:repeat(2,minmax(0,1fr));gap:6px}
    .pcal-card{padding:8px 6px}
    .pcal-v{font-size:18px}.pcal-s{font-size:12px}
    .pcal-box{padding:8px 6px}
    .pcal-head{gap:5px}
    .pcal-title{font-size:16px;margin-left:2px}.pcal-total{font-size:15px}
    .pcal-seg{margin-left:0}.pcal-b{padding:2px 7px;font-size:12px}
    .pcal-stats{font-size:12px;line-height:1.45}
    .pcal-grid{gap:2px}
    .pcal-months{grid-template-columns:repeat(3,minmax(0,1fr));gap:4px}
    .pcal-wd{font-size:10.5px}
    .pcal-cell{min-height:36px;padding:2px 1px;border-radius:5px}
    .pcal-d{font-size:11.5px;line-height:1.2}
    .pcal-p{font-size:9.5px;letter-spacing:-.35px;line-height:1.2}
    .pcal-wk{font-size:9.5px;letter-spacing:-.35px}
  }
  </style>
  <div id="pnl-cal">${pnlCalendarBody()}</div><div id="pcal-stats-wrap">${_laneStatsSummaryBox()}</div><div id="pcal-daily-wrap">${dailyTable}</div>
  <div id="sec-money" class="pcal-strategy-dock">${safe(moneyBoard, "策略数据看板")}</div>`;
}

// Station geography, [latitude, coastal], and the climate bands the station
// table groups by.  Top level since 逐站汇总（跨日） merged into the go-live
// station table (user ruling, 2026-09-16).
const GEO={CYYZ:[43.679,0],EDDM:[48.348,0],EFHK:[60.327,1],EGLC:[51.505,0],
  EHAM:[52.315,1],EPWA:[52.163,0],FACT:[-33.965,1],KATL:[33.63,0],
  KAUS:[30.183,0],KBKF:[39.713,0],KDAL:[32.838,0],KDEN:[39.847,0],KHOU:[29.646,1],
  KLAX:[33.938,1],KLGA:[40.779,1],KMIA:[25.788,1],KORD:[41.96,0],
  KSEA:[47.445,1],KSFO:[37.62,1],LEMD:[40.466,0],LFPB:[48.967,0],
  LIMC:[45.631,0],LLBG:[32.011,1],LTAC:[40.128,0],LTFM:[41.262,1],
  MMMX:[19.436,0],MPMG:[8.967,1],NZWN:[-41.331,1],OEJN:[21.685,1],
  OPKC:[24.902,1],RCSS:[25.069,1],RJTT:[35.553,1],RKPK:[35.179,1],
  RKSI:[37.469,1],RPLL:[14.507,1],SAEZ:[-34.822,1],SBGR:[-23.432,0],
  UUWW:[55.592,0],VILK:[26.761,0],WMKK:[2.747,1],WSSS:[1.368,1],
  ZBAA:[40.082,0],ZGGG:[23.392,0],ZGSZ:[22.639,1],ZHHH:[30.783,0],
  ZSPD:[31.146,1],ZSQD:[36.362,1],ZUCK:[29.718,0],ZUUU:[30.576,0]};
// Band edges at the tropic (23.4), 35 and 55 degrees.  The tropic edge is
// deliberately the line itself, not a rounded 23.5: Sao Paulo (-23.432)
// and Guangzhou (23.392) both sit within 5 km of it, and 23.5 would put
// Sao Paulo -- a 750 m subtropical-highland station -- in the tropics
// band while the line itself does not.
const bandOf=lat=>lat>=55?"北半球·高纬":lat>=35?"北半球·温带"
  :lat>=23.4?"北半球·副热带":lat>=-23.4?"热带"
  :lat>=-35?"南半球·副热带":"南半球·温带";
const BAND_ORDER=["北半球·高纬","北半球·温带","北半球·副热带","热带",
  "南半球·副热带","南半球·温带"];
const fmtLat=lat=>Math.abs(lat).toFixed(1)+"°"+(lat>=0?"N":"S");


const pct1 = (v) => v == null ? "—" : (v * 100).toFixed(1) + "%";
const deg2 = (v) => v == null ? "—" : v.toFixed(2) + " °C";

function dispersion(){
  const S = D.skill || {}; const rows = S.rows || [];
  if(!rows.length) return "";
  const body = rows.map(r => `<tr>
    <td><b>${h(r.label)}</b></td>
    <td>${h(r.lead_label)}</td>
    <td class="mono">${r.runs.toLocaleString()}</td>
    <td class="mono">${r.members_per_run == null ? "—" :
      r.members_per_run.toFixed(0)}</td>
    <td class="mono">${deg2(r.member_sigma_c)}</td>
    <td class="mono">${r.paired.toLocaleString()}</td>
    <td class="mono">${r.spread_factor == null ? "—" :
      r.spread_factor.toFixed(2) + "×"}</td>
    <td class="mono">${deg2(r.served_width_c)}</td>
    <td class="mono">${deg2(r.corrected_rmse_c)}</td>
    <td class="mono ${r.width_ratio == null ? "" :
      (r.width_ratio >= 0.85 && r.width_ratio <= 1.15 ? "up" : "down")}">${
      r.width_ratio == null ? "—" : r.width_ratio.toFixed(2) + "×"}</td>
  </tr>`).join("");
  const bare = [...new Set(rows.filter(r => !r.paired).map(r => r.label))];
  return `<h2>${famBig()}的离散度：衡量模型间分歧，作为服务分布宽度的依据</h2>
  <p class="sub">离散度是一个集合预报里几十个成员之间的分歧，也是模型对自己唯一的
  不确定性表态：成员挤在一起就是"我很有把握"，散开就是"这天不好说"。
  统计窗口 ${h(S.summary.window_start)} 至 ${h(S.summary.window_end)}
  （${S.summary.window_days} 天）。</p>
  <div class="why"><b>怎么看：</b>「成员离散度」是模型原始的成员标准差；系统不直接
  用它，而是乘一个「服务放大」系数再拿去出概率——因为集合预报普遍过于自信，
  成员分歧一向小于实际会犯的错。<b>最右边的「宽度校准比」才是结论：</b>
  它是校正后的实际误差除以服务宽度，1.00× 表示放大得刚好，
  大于 1 表示放大之后仍然偏窄（还是过于自信），小于 1 表示放过了头。</div>
  <table style="margin-top:12px"><thead><tr>
    <th>模型</th><th>提前量</th><th>run 数</th><th>成员/run</th>
    <th>成员离散度 σ</th><th>可比 run</th><th>服务放大</th><th>服务宽度</th>
    <th>校正后 RMSE</th><th>宽度校准比</th>
  </tr></thead><tbody>${body}</tbody></table>
  <div class="muted" style="margin-top:6px">左边三列按全部 run 统计；
  「服务放大」之后的四列只能在有校正表可用的那部分 run 上测，
  所以另立「可比 run」一列说明它们的分母。${bare.length ?
    `<b>${bare.join("、")}</b> 在本窗口内一个可比 run 都没有：
     它现存的校正表是按旧的 d0/d1/d2 口径、且挂在聚合 cycle 上拟合的，
     和它今天每一次 native 采集所带的 run cycle 对不上，因此右侧四列为空。`
    : ""}</div>`;
}

// The per-model rows are folded under the cards (user 2026-10-10「六大模型的命中率：
// 检验偏差订正有没有让预报更准：下方各个模型的明细默认折叠」).
function hitRate(){
  const S = D.skill || {};
  const rows = S.rows || []; const totals = S.totals || [];
  if(!rows.length) return "";
  const cards = totals.map(t => {
    const gain = t.paired ?
      t.paired_calibrated_rates[1] - t.paired_raw_rates[1] : null;
    return `<div class="card">
      <div style="display:flex;align-items:center;gap:8px">
        <b>${h(t.label)}</b><span style="flex:1"></span>
        <span class="muted">${t.scored.toLocaleString()} 个已结算 run</span>
      </div>
      <div class="big" style="margin-top:6px">${pct1(t.raw_rates[1])}</div>
      <div class="muted">原始预测落在真值 ±1 桶内</div>
      <div style="margin-top:9px;font-size:13.5px">
        精准命中 ${pct1(t.raw_rates[0])} · ±2 桶 ${pct1(t.raw_rates[2])}</div>
      ${t.paired ? `<div class="why" style="margin-top:10px">
        同样 ${t.paired.toLocaleString()} 个 run 上，校正后 ±1 桶
        <b class="up">${pct1(t.paired_calibrated_rates[1])}</b>
        （校正前 ${pct1(t.paired_raw_rates[1])}，
        ${gain >= 0 ? "+" : ""}${(gain * 100).toFixed(1)} 个百分点）</div>`
      : `<div class="why" style="margin-top:10px">
        这个模型在本窗口内没有自己的校正表，无法给出校正后数字</div>`}
    </div>`;
  }).join("");
  // One table, compared metric by metric (user rulings, 2026-09-17: 放在一起
  // 对比，不要左右).  Each metric is a group of three: 原始 over every settled
  // run, then 校正前 and 校正后 on the same runs -- the ones that had a
  // calibration table fitted before the event day -- side by side.  A row
  // with no such run shows those cells empty.
  const EDGE = 'style="border-left:1px solid var(--line)"';
  const rate = (v, edge="", cls="") => `<td class="${cls}"${edge?" "+edge:""}>${v == null ? "—" : pct1(v)}</td>`;
  const after = (before, v) => `<td>${v == null ? '<span class="muted">—</span>'
    : `<b class="${before == null ? "" : (v > before ? "up" : (v < before ? "down" : ""))}">${pct1(v)}</b>`}</td>`;
  const metric = (r, k, rawCls="") => {
    const before = r.paired ? r.paired_raw_rates[k] : null;
    const cal = r.paired ? r.paired_calibrated_rates[k] : null;
    return rate(r.raw_rates[k], EDGE, rawCls)
      + `<td class="${before == null ? "muted" : ""}">${before == null ? "—" : pct1(before)}</td>`
      + after(before, cal);
  };
  const body = rows.map(r => `<tr>
    <td><b>${h(r.label)}</b></td>
    <td>${h(r.lead_label)}</td>
    <td class="mono" ${EDGE}>${r.scored.toLocaleString()}</td>
    <td class="mono ${r.paired ? "" : "muted"}"${r.paired ? "" :
      ` title="这一格的 ${r.uncorrected.toLocaleString()} 个 run 都没有事件日之前就已拟合好的校正表，不参与校正前后对比"`}>${
      (r.paired || 0).toLocaleString()}</td>
    ${metric(r, 0, r.raw_rates[0] >= 0.25 ? "up" : "")}
    ${metric(r, 1)}
    ${metric(r, 2)}
    <td class="mono" ${EDGE}>${deg2(r.mae_c)}</td>
    <td class="mono">${r.paired ? `<b>${deg2(r.paired_mae_c)}</b>` : '<span class="muted">—</span>'}</td>
    <td class="mono ${r.signed_bias_c == null ? "" :
      (Math.abs(r.signed_bias_c) <= 0.5 ? "up" : "down")}" ${EDGE}>${
      r.signed_bias_c == null ? "—" :
      (r.signed_bias_c >= 0 ? "+" : "") + r.signed_bias_c.toFixed(2)}</td>
  </tr>`).join("");
  const group = (label, span) => `<th colspan="${span}" class="muted" style="text-align:center;font-weight:normal;border-left:1px solid var(--line)">${label}</th>`;
  const trio = `<th ${EDGE} title="原始：全部已结算 run">原始</th>
    <th title="校正前：有事件日之前拟合好校正表的那批 run，校正之前">校正前</th>
    <th title="校正后：同一批 run，套上事件日之前拟合好的校正表之后">校正后</th>`;
  return `<h2>${famBig()}的命中率：检验偏差订正有没有让预报更准</h2>
  <p class="sub">把一个模型的成员均值当成它的答案，看它落在市场的哪个桶里，
  再和当天结算真值所在的桶比。桶按各站自己的市场刻度数——美国站 2°F 一档，
  其余 1°C 一档——所以"差一个桶"在各站是同一件事。</p>
  <div class="grid g4" style="margin-top:12px">${cards}</div>
  <details class="sd-older" style="margin-top:12px"><summary class="muted">各模型明细（${rows.length} 行，按提前量）</summary>
  <div class="why" style="margin-top:12px"><b>为什么原始命中率这么低：</b>
  全球集合预报没有见过某一个跑道旁的温度计。它给的是格点上的温度，
  站点的地形、下垫面、仪器位置带来的系统性偏差要靠每站的偏差订正表补回来，
  这正是下表「校正前 → 校正后」两列在量的东西。</div>
  <div class="why" style="margin-top:12px"><b>读表前两点必须说明：</b>一是用的校正表必须是<b>事件日之前</b>就已经
  拟合好的那一版，所以它没见过被打分的这一天；二是「校正前」「校正后」跑在<b>同一批 run</b>（可比 run）上，
  只有约三成 run 在当时已经有可用的校正表。「原始」是全部已结算 run，拿它去比校正后，
  比的是覆盖面而不是校正本身——比校正效果看紧挨着的校正前和校正后。</div>
  <table style="margin-top:12px"><thead><tr>
    <th rowspan="2">模型</th><th rowspan="2">提前量</th>
    ${group("run 数", 2)}${group("精准命中", 3)}${group("±1 桶内", 3)}${group("±2 桶内", 3)}
    ${group("平均绝对误差", 2)}
    <th rowspan="2" ${EDGE} title="预报减真值，全部已结算 run">平均偏差</th>
  </tr><tr>
    <th ${EDGE} title="全部已结算 run">已结算</th><th title="有事件日之前拟合好校正表的 run，校正前后都在这批上算">可比</th>
    ${trio}${trio}${trio}
    <th ${EDGE} title="全部已结算 run，校正前">原始</th><th title="可比 run，校正后">校正后</th>
  </tr></thead><tbody>${body}</tbody></table>
  <div class="muted" style="margin-top:6px">「平均偏差」是预报减真值：
  负数表示这个模型在这一提前量上系统性报冷。「校正后」绿色＝比紧挨着的校正前高、红色＝低。
  「可比」为 0 的格子没有事件日之前就已拟合好的校正表，不参与校正前后对比（悬停看 run 数）。</div>
  </details>`;
}


// Raw ensemble member hit-rate curve (user 2026-11-30 「统计zuuu站点原始集合成员
// 命中率曲线」「前端显示」): per station, how often a raw member lands on the
// settlement rung / within one rung, and the raw bias, by lead to local 15:00.
// One station is drawn at a time; the selector redraws in place.
const MHC_MIN_RUNS = 5;
function mhcBody(station){
  const M = D.member_hit_curve || {};
  const S = (M.stations || {})[station];
  if(!S) return `<p class="muted">这个站在窗口内还没有可打分的原始成员。</p>`;
  const bins = M.bins || [];
  const order = bins.map((_, i) => i).reverse();  // far -> near
  const names = [...(M.systems || []).map(s => [s.id, s.label]), ["POOLED", "六家合并"]]
    .filter(([id]) => (S.series || {})[id]);
  const cell = (id, i) => { const c = (S.series[id] || [])[i]; return c && c[0] >= MHC_MIN_RUNS ? c : null; };
  const series = (field, scale) => names.map(([id, label]) => ({
    name: label, color: id === "POOLED" ? "var(--text)" : undefined,
    values: order.map(i => { const c = cell(id, i); return c ? scale * c[field] : null; }),
  }));
  const dates = order.map(i => bins[i]);
  const common = {dates, width: 640, right: 120, xall: true, xfmt: d => String(d).replace("h", "")};
  const charts = [
    trendChart({...common, title: "成员精确命中率（%）", sub: "原始成员落在结算档的比例 · 横轴：起报距事件日当地 15:00 的小时数（远 → 近）",
      series: series(2, 100), fmt: v => Number(v).toFixed(1) + "%"}),
    trendChart({...common, title: "成员 ±1 档命中率（%）", sub: "原始成员落在结算档或相邻一档",
      series: series(3, 100), fmt: v => Number(v).toFixed(1) + "%"}),
    trendChart({...common, title: "原始偏差（°C，成员 − 真值）", sub: "负数＝原始成员系统性报冷",
      series: series(4, 1), ref: {y: 0, label: "0"}, fmt: v => (v > 0 ? "+" : "") + Number(v).toFixed(2)}),
  ].join("");
  const head = order.map(i => `<th class="mono">${h(bins[i])}</th>`).join("");
  const body = names.map(([id, label]) => `<tr><td><b>${h(label)}</b></td>${order.map(i => {
    const c = cell(id, i);
    if(!c) return `<td class="muted">—</td>`;
    return `<td class="mono" title="${attr(`${c[0]} 个 run · ${c[1].toLocaleString()} 个成员 · 偏差 ${c[4] > 0 ? "+" : ""}${c[4].toFixed(2)}°C`)}">${(100 * c[2]).toFixed(1)}<span class="muted"> / ${(100 * c[3]).toFixed(0)}</span></td>`;
  }).join("")}</tr>`).join("");
  return `<div class="muted" style="margin:6px 0 10px">${h(station === "ALL" ? "全站合并" : station)}
      · ${S.station_days.toLocaleString()} 个${station === "ALL" ? "站日" : "已结算日"} · 结算单位 ${h(S.unit === "F" ? "2°F 一档" : S.unit === "C" ? "1°C 一档" : "各站自己的档")}
      · 少于 ${MHC_MIN_RUNS} 个 run 的格子不画</div>
    <div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:12px">${charts}</div>
    <details class="sd-older" style="margin-top:12px"><summary class="muted">明细表：精确命中% / ±1 档%（悬停看 run 数、成员数与偏差）</summary>
    <table style="margin-top:8px"><thead><tr><th>模型</th>${head}</tr></thead><tbody>${body}</tbody></table></details>`;
}
function memberHitCurve(){
  const M = D.member_hit_curve || {};
  const stations = Object.keys(M.stations || {});
  if(!stations.length) return "";
  const def = stations.includes(M.default_station) ? M.default_station : stations[0];
  const ordered = [def, ...(stations.includes("ALL") && def !== "ALL" ? ["ALL"] : []),
    ...stations.filter(s => s !== def && s !== "ALL").sort()];
  const opts = ordered.map(s => `<option value="${attr(s)}"${s === def ? " selected" : ""}>${
    h(s === "ALL" ? "全站合并" : s)}（${(M.stations[s].station_days || 0).toLocaleString()}）</option>`).join("");
  const W = M.window || {};
  return `<h2>原始集合成员命中率曲线：每个成员离结算档有多远</h2>
  <p class="sub">把${famBig()}的每一个原始成员（未经单系统订正）都当成一次预报，看它落没落在当天结算真值所在的档、
  差不差一档，以及整体偏冷还是偏热；按起报时刻距事件日当地 15:00 的小时数分组，看命中率随提前量怎么变。
  档按各站自己的市场刻度数（美国站 2°F 一档，其余 1°C 一档）。窗口 ${h(W.start || "—")} 至 ${h(W.end || "—")}（${W.days || "—"} 天）。</p>
  <div style="display:flex;gap:8px;align-items:center;margin-top:10px">
    <label class="muted" for="mhc-station">站点</label>
    <select id="mhc-station" data-mhc-select="1">${opts}</select></div>
  <div data-mhc-body="1">${mhcBody(def)}</div>`;
}
(function mhcSelect(){
  const start = () => {
    if(window.__mhcSelect) return; window.__mhcSelect = true;
    document.addEventListener("change", ev => {
      const sel = ev.target && ev.target.closest ? ev.target.closest("[data-mhc-select]") : null;
      if(!sel) return;
      const box = document.querySelector("[data-mhc-body]");
      if(box) box.innerHTML = mhcBody(sel.value);
    });
  };
  if(document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();


function oosScores(){
  const S = D.scores || {}; const rows = S.rows || [];
  if(!rows.length) return "";
  const n3 = (v) => v == null ? "—" : v.toFixed(3);
  const body = rows.map(r => `<tr>
    <td>${h(r.lead_label)}</td>
    <td class="mono">${r.scopes}</td>
    <td class="${r.pass_rate == null ? "" :
      (r.pass_rate >= 0.75 ? "up" : "down")}">${pct1(r.pass_rate)}</td>
    <td class="mono">${n3(r.crps)}</td>
    <td class="mono muted">${n3(r.crps_base)}</td>
    <td class="mono ${r.crps_skill == null ? "" :
      (r.crps_skill > 0 ? "up" : "down")}">${pct1(r.crps_skill)}</td>
    <td class="mono">${n3(r.brier)}</td>
    <td class="mono muted">${n3(r.brier_base)}</td>
    <td class="mono ${r.brier_skill == null ? "" :
      (r.brier_skill > 0 ? "up" : "down")}">${pct1(r.brier_skill)}</td>
    <td class="mono">${n3(r.nll)}</td>
    <td class="mono muted">${n3(r.nll_base)}</td>
  </tr>`).join("");
  return `<h2>OOS 打分：用样本外真值给概率预报打分</h2>
  <p class="sub">这是门自己用的分数，全部在样本外的 holdout 上算。
  近 7 天共 ${S.scope_count.toLocaleString()} 个站×提前量×cycle 被评过，
  最近一次 ${hours(S.latest_age_hours)}。</p>
  <div class="why"><b>三个分数各管一件事：</b>CRPS 管整条分布离真值多远（越小越好，
  单位是度）；Brier 管每个桶的概率说得准不准；NLL 是门做取舍时真正比的那个数。
  <b>光看绝对值没有意义</b>——它随站点、季节、桶宽变。所以每个分数旁边都摆着
  同样日子上的气候基准，右边的「胜出」＝比气候好了百分之多少，
  这才是可以跨站比较的一个数。</div>
  <table style="margin-top:12px"><thead><tr>
    <th>提前量</th><th>评过的格子</th><th>通过率</th>
    <th>CRPS</th><th>气候</th><th>胜出</th>
    <th>Brier</th><th>气候</th><th>胜出</th>
    <th>NLL</th><th>气候</th>
  </tr></thead><tbody>${body}</tbody></table>
  <div class="muted" style="margin-top:6px">窗口口径
    ${h((rows[0] || {}).profile || "")}：5 个训练日 + 3 天共享 holdout。
    没通过的格子不是坏事，是门在挡——它们不会被拿去服务。</div>`;
}

function centerWidth(){
  // Charter 150: P0 only; P0-M and P1 carry no centre/width correction.
  // A kept value from older code is withheld until the backend recomputes it.
  const rows = (Array.isArray(D.center_width) ? D.center_width : []).filter(r => r.stage === "P0");
  if(!rows.length) return `<h2>中心/宽度</h2><p class="sub">读数等下一轮后台计算。</p>`;
  // The wait was two numbers in a muted line the reader had to subtract
  // (user ruling, 2026-09-12: 加显著的显式倒计时).  It is the card's most
  // actionable fact whenever a served scalar is stale -- P0 serves a width
  // fitted three days before the climate blend came out from under it, and
  // the day count is the only thing between that and a clean refit.
  // Charter 228: once the evidence is in, the lane refits every night and
  // the card says what the newest refit decided -- not 「可以重拟了」, which
  // read as a pending action on a lane that had already refit and kept its
  // pair.  The countdown only stands while the evidence is still short.
  const verdict = r => {
    const V = r.verdict || {};
    if(r.days_remaining !== 0 || !r.last_outcome) return "";
    const sg = (v, d=4) => v == null ? "—" : (v >= 0 ? "+" : "−") + Math.abs(v).toFixed(d);
    const ci = x => Array.isArray(x) && x.length === 2 ? ` [${sg(x[0])}, ${sg(x[1])}]` : "";
    const word = {REFUSED_FORWARD: "维持现役（候选没有两分数同时显著变好）",
      ACTIVATED: "换上候选（两分数同时显著变好）",
      UNCHANGED: "维持现役（候选就是现役）",
      ACCUMULATING: "攒证据中，按现役服务",
      NOT_WIRED: "未接线，按原样服务",
      INCUMBENT_VETOED: "现役被否决，改按恒等服务"}[r.last_outcome] || r.last_outcome;
    return `<div style="margin-top:12px;padding:9px 11px;border-radius:8px;background:var(--why-bg)">
      <div><b>每晚重拟 · 最近一次判决：</b>${h(word)}
        <span class="muted">（${h((r.fitted_at_utc||"").slice(0,16).replace("T"," "))}Z）</span></div>
      <div class="muted" style="font-size:12px;margin-top:4px">判据：桶 Brier 与 LogScore 都要显著下降（宪章 228，站日自助抽样）。
        候选 δ ${V.candidate_delta_c == null ? "—" : sg(V.candidate_delta_c, 2)}、λ ${V.candidate_width_lambda == null ? "—" : Number(V.candidate_width_lambda).toFixed(3)}
        对现役：LogScore ${sg(V.logscore_gain)}、Brier ${sg(V.brier_gain)}（正＝候选更好；前推 ${V.forward_days ?? "—"} 天 ${(V.forward_cells||0).toLocaleString()} 格）。
        ${V.veto_logscore == null ? "" : `否决检验（撤掉现役会差多少，正＝留着更好）：LogScore ${sg(V.veto_logscore)}${ci(V.veto_logscore_ci)}、Brier ${sg(V.veto_brier)}${ci(V.veto_brier_ci)}，${V.veto_days ?? "—"} 天。`}</div></div>`;
  };
  const countdown = r => {
    if(r.days_remaining == null || !r.min_qualifying_days) return "";
    const done = r.serving_days || 0, need = r.min_qualifying_days;
    const ready = r.days_remaining === 0;
    if(ready) return verdict(r);
    const pct = Math.max(2, Math.min(100, done / need * 100));
    return `<div style="margin-top:12px;padding:9px 11px;border-radius:8px;
      background:var(${ready ? "--pill-green-bg" : "--pill-amber-bg"})">
      <div style="display:flex;align-items:baseline;gap:9px;flex-wrap:wrap">
        <span style="font-size:21px;font-weight:800;color:var(${
          ready ? "--green" : "--amber"})">${ready
          ? "可以重拟了" : "还需 " + r.days_remaining + " 天"}</span>
        <span class="muted" style="font-size:12px">${ready
          ? "证据已够，下一轮拟合就会试"
          : "才够重拟一次" + (r.earliest_refit_date
            ? " · 最早 " + h(r.earliest_refit_date) : "")}</span>
      </div>
      <div style="height:7px;border-radius:4px;background:var(--bar-bg);
        margin-top:7px;overflow:hidden"><div style="height:100%;width:${
        pct.toFixed(1)}%;background:var(${
        ready ? "--green" : "--amber"})"></div></div>
      <div class="muted" style="font-size:11.5px;margin-top:5px">
        ${done}/${need} 天${ready ? "" :
        "。日期按每天攒一天算，是<b>最早</b>——格子不够的日子不算（证据时钟跨版本不清零，宪章 202）。"}</div></div>`;
  };
  const cards = rows.map(r => `<div class="card">
    <div style="display:flex;align-items:center;gap:8px">
      <span class="dot ${r.health}"></span><b>${h(r.stage)}</b>
      <span style="flex:1"></span>
      <span class="pill ${r.health}">${h(r.state)}</span>
    </div>
    <div class="muted" style="margin-top:6px">${h(r.meaning)}</div>
    <div style="display:flex;gap:22px;margin-top:12px">
      <div><div class="muted">中心 δ</div>
        <div class="big ${r.delta_c == null ? "" :
          (Math.abs(r.delta_c) < 1e-9 ? "flat" :
           (r.delta_c > 0 ? "up" : "down"))}">${
          r.delta_c == null ? "—" :
          (r.delta_c > 0 ? "+" : "") + r.delta_c.toFixed(2)}</div>
        <div class="muted">°C，整条分布平移</div></div>
      <div><div class="muted">宽度 λ</div>
        <div class="big ${r.width_lambda == null ? "" :
          (Math.abs(r.width_lambda - 1) < 1e-9 ? "flat" :
           (r.width_lambda < 1 ? "up" : "down"))}">${
          r.width_lambda == null ? "—" : r.width_lambda.toFixed(3)}</div>
        <div class="muted">×，小于 1 是收窄</div></div>
    </div>
    ${r.served_identity ? `<div class="muted" style="margin-top:8px;
      font-size:11.5px"><span class="pill amber">恒等 · 无拟合行</span>
      这两个数不是缺数据，是这一层<b>此刻真正在服务的值</b>：没有生效行时
      运行时原样放行分布（δ=0、λ=1），分布一点没被动过。</div>` : ""}
    ${countdown(r)}
    <div class="muted" style="margin-top:10px">
      证据 ${r.serving_days} 天${r.min_qualifying_days
        ? " / 需 " + r.min_qualifying_days + " 天" : ""}${r.serving_cells ?
        " · " + r.serving_cells.toLocaleString() + " 个格子" : ""} ·
      上次拟合 ${hours(r.fit_age_hours)}</div>
    ${r.ast_days_held == null ? "" : `<div class="muted"
      style="margin-top:8px;border-top:1px solid rgba(128,128,128,.25);
             padding-top:8px">
      <b>证据时钟</b>：边界取<b>服务版本</b>
      <span class="mono">${h(r.served_version || "—")}</span>
      ${r.watchdog_discrepancy
        ? `<span class="pill amber" title="服务函数的 AST 在该版本开始服务之后变过：
若那次改动确实动了分布，请升 posterior_version；若只是记账/回放门，无需处理">
           看门狗：算术变了但版本没升</span>`
        : `<span class="pill green">看门狗：版本与算术同步</span>`}
      <br>代码指纹 <span class="mono">${h(r.ast_fingerprint || "")}</span>
      已保持 ${r.ast_days_held.toFixed(2)} 天
      ${r.ast_generations ? "· 累计 " + r.ast_generations + " 代" : ""}
      ${r.ast_longest_quiet_days == null ? "" :
        "· 历史最长安静窗 " + r.ast_longest_quiet_days.toFixed(1) + " 天"}
      <br>2026-08-27 起指纹只报警不清零：它认代码不认分布，
      只补记账的提交曾与真改算术一样清空八天证据。</div>`}
  </div>`).join("");
  return `<h2>融合分布层 · 中心/宽度两标量：平移分布中心、缩放分布宽度</h2>
  <p class="sub">最后一层修正只有两个数：把整条分布左右平移多少（中心 δ），
  再横向拉宽或收窄多少倍（宽度 λ）。δ=0、λ=1 就是原样不动。</p>
  <div class="why"><b>为什么必须按阶段分开拟合：</b>P0 面对的是一堆模型融出来的
  分布，P1 面对的是当天实测已经把它收窄之后的分布——同一对数字不可能对两者都成立。
  一个阶段还没接线或还在攒证据，是按原样服务，不是出错。
  <b>每晚重拟一次，候选要桶 Brier 与 LogScore 同时显著下降才换上去</b>（宪章 228，站日自助抽样）；
  同一晚还做否决检验：撤掉现役若两分数都显著更好，现役退役、按原样服务。
  证据按证据锚累积，服务版本升级不清零（宪章 202）；卡片底部的「证据时钟」只作看门狗读数。</div>
  <div class="grid g3" style="margin-top:12px">${cards}</div>`;
}

// The live flag belongs where the reader's eye already is (user ruling,
// 2026-08-29): it is the one control on this page that changes what the
// system may do, and it was fifteen sections down inside a table of
// station gates.  The banner carries the switch, and since 2026-08-31 the
// readiness section sits directly beneath it in the same head area, so the
// control and its gates are read together.
// What arming does *right now*, not in general.  The three downstream gates
// disagree with each other often enough that "this starts live trading" is
// sometimes false and sometimes a serious understatement.  With no dialog on
// the way up, the hover text is where that sentence lives.
function lcArmEffect(L){
  const C = L.contracts || {};
  const compiled = L.execution_mode === "production_live";
  if(compiled && C.live_submit_authorized === true){
    // No second step any more.  Until 2026-09-02 arming left
    // data/live_paused.flag in place and this string had to tell the
    // operator to go delete a file -- a switch labelled ARMED over a
    // gateway that refused every order.  The switch now lifts the flag on
    // the way up and places it on the way down, so both branches of this
    // sentence became the same sentence.
    return "举旗即刻开始用真实资金下单 —— 开关同时撤掉网关暂停旗";
  }
  return compiled
    ? "举旗：代码已 live，但合同未授权发单，现在铸不出 live 行"
    : "举旗：代码仍编译为 no-live，它不下单，但 go-live 迁移以它为前提";
}

// The LIVE flag sits in the head bar beside the dials (user 2026-10-06
// 「气温篮子全链看板里的live开关移动到上方head区」), not in the page banner.
function liveSwitch(){
  // Drawn always (2026-10-15, user 「顶部交易开关不见了」): it hid whenever the
  // live_readiness section had no kept value -- after a code change, before
  // the backend recomputed it -- and the one control that stops orders went
  // with it.  Its first state is the intent file the page reads directly;
  // the control service repaints it from its own answer once connected.
  const L = D.live_readiness || {};
  const on = !!(L.available ? L.live_enabled : (D.live_intent || {}).live_enabled);
  return `<span class="pill lc-livesw ${on?"red":""}" id="lc-head"
    style="display:inline-flex;gap:6px;align-items:center">
    <b>LIVE</b>
    <button type="button" id="lc-live-btn" class="lc-sw" role="switch"
      aria-checked="${on}" aria-label="上线意向旗" disabled onclick="lcLive()"
      title="${h(on ? "点击落旗，即刻停止发单" : lcArmEffect(L))}"></button>
    <span id="lc-live" class="mono">${on?"ARMED":"OFF"}</span>
    <span class="muted" id="lc-head-note" style="font-size:11.5px"
      title="控制服务未连接时开关不可用">控制服务未连接</span>
  </span>`;
}


// The money board groups the live account readings in one container.
// the 钱 lamp row in the head, two sections under it, and two cards inside
// 站点实盘上线闸门 -- where the live P&L was read under a paragraph about the
// arming flag.  They are one container now, in two categories: the paper
// book every rule is measured on, and the live account that actually
// spends.  Each category shows one block at a time and remembers which
// across reloads; each block keeps its own guard, so one that throws does
// not blank the other four.  The paper category's three blocks became one
// board the same evening (paperBoard), because they printed the same
// readings; a category with one block draws no tab strip.
//
// One category since 2026-09-16 (user ruling: 纸面账本的数据同样改为实盘数据，
// 把「实盘订单 · 数量 / ROI / PnL」融合在一起，上面是数据看板，下方是站明细;
// 账本从今天起只当规则对比器).  The paper category left with the ruling; its
// four blocks now read the live book and sit on top of the live order card,
// whose own PnL and ROI tiles went because the board above already prints
// them once.
// 2026-12-01 (user「只统计实况偏移线车道的」「其他车道的数据不显示，其他车道的策略也不显示」):
// Show ONLY obs_vs_fc_shift (实况偏移线) on the live strategy board.
const MONEY_BOARD = [
  {id:"live", label:"全域多赛道 · 策略数据看板", tone:"#ff7b72",
   note:"在役 T_max 实盘策略 + 新市场扩展赛道（赛道I 24城每日最低温 · 赛道II NASA GISS 全球月度距平与最热排名）",
   panes:[
     ["obsvsfcshift", "T_max 在役实盘策略（早盘偏移A → 众数桶车道 → 双桶兜底车道）",
      () => safe(() => obsVsFcShiftLane(), "在役执行策略"),
      "sec-obs-vs-fc-shift"],
     ["exp_daily_tmin", "新赛道 I · 24城每日最低温（夜间 SBL 熵刹凯利策略）",
      () => safe(() => expansionTminStrategyPane(), "新赛道I · 24城最低温"),
      "sec-exp-tmin-strategy"],
     ["exp_macro_giss", "新赛道 II · NASA GISS 全球月度距平/最热排名（宏观积分策略）",
      () => safe(() => expansionGissStrategyPane(), "新赛道II · NASA GISS"),
      "sec-exp-giss-strategy"]]},
];

function _expJumpTo(elId){
  if(typeof window.__mountDeferredGroups === "function") window.__mountDeferredGroups();
  const el = document.getElementById(elId);
  if(!el) return;
  for(let d = el.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) d.open = true;
  const bar = document.getElementById("topnav");
  window.scrollTo({top: Math.max(0, el.getBoundingClientRect().top + window.scrollY - ((bar ? bar.offsetHeight : 0) + 12)), behavior: "smooth"});
}

function expansionTminStrategyPane(){
  const M = D.expansion_temp_monitor || {}, E2E = M.e2e_ledger || {};
  if(!M.available || !E2E.available) return `<div class="muted">新赛道 I（24 城每日最低温）策略数据尚未就绪。</div>`;
  const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]);
  const usd = v => v == null ? "—" : "$" + (+v).toFixed(2);
  const sUsd = v => v == null ? "—" : ((+v) >= 0 ? "+" : "−") + "$" + Math.abs(+v).toFixed(2);
  const pct = v => v == null ? "—" : ((+v) * 100).toFixed(1) + "%";
  const p3 = v => v == null ? "—" : (+v).toFixed(3);
  const cls = v => v == null ? "muted" : (+v > 0 ? "up" : (+v < 0 ? "down" : "muted"));

  const modeObj = E2E.mode || {};
  const cfg = ((modeObj.lanes_dials || {}).daily_tmin_sbl) || {};
  const isLive = modeObj.execution_mode === "production_live" && Boolean(cfg.live_submit_authorized);
  const agg = (((E2E.strategy_board || {}).by_lane || {}).daily_tmin_sbl) || {};
  const art = E2E.model_artifact || {};
  const envS = E2E.envelopes_summary || {};
  const setS = E2E.settlements_summary || {};
  const A = M.l2_archiver || {};
  const scopes = envS.all_tmin_scopes || [];
  const orders = ((E2E.orders_summary || {}).recent_intents || []).filter(o => o.market_family === "DAILY_TMIN");

  const blockerRows = (agg.top_blockers || []).slice(0, 8).map(b =>
    `<tr><td><b>${esc(b.reason_zh)}</b> <span class="muted mono" style="font-size:10.5px">${esc(b.reason_code)}</span></td><td class="mono">${b.count}</td></tr>`
  ).join("");

  const candRows = scopes.filter(s => s.stage === "P1_TMIN").slice(0, 8).map(s => {
    const ne = s.net_edge, re = s.req_edge;
    const pass = ne != null && re != null && ne >= re;
    return `<tr>
      <td class="mono"><b>${esc(s.city_zh)}</b> <span class="muted">${esc(s.station_id)}</span></td>
      <td class="mono">${esc(s.event_date)}</td>
      <td class="mono">${s.tau_info == null ? "—" : Number(s.tau_info).toFixed(2)}</td>
      <td class="mono">${s.r_ceiling_c == null ? "—" : Number(s.r_ceiling_c).toFixed(1) + "ºC"}</td>
      <td class="mono"><b>${esc(s.mode_bucket)}</b></td>
      <td class="mono"><b>${pct(s.p_model)}</b> → ${pct(s.p_exec)}</td>
      <td class="mono">${p3(s.bid)} / ${p3(s.ask)}</td>
      <td class="mono ${pass ? "up" : "muted"}">${ne == null ? "—" : ((ne >= 0 ? "+" : "") + (ne * 100).toFixed(1) + "%")} / ${pct(re)}</td>
      <td style="font-size:11.5px">${esc(s.reason_zh || s.reason_code)}</td>
    </tr>`;
  }).join("");

  const ordRows = orders.map(o => {
    const mtm = o.settled_win != null
      ? `<span class="${cls(o.settled_pnl_usdc)}"><b>${o.settled_win ? "命中" : "未中"} ${sUsd(o.settled_pnl_usdc)}</b> (${esc(o.settled_winning_bucket)})</span>`
      : (o.unrealized_pnl_usdc != null ? `<span class="${cls(o.unrealized_pnl_usdc)}">浮盈 ${sUsd(o.unrealized_pnl_usdc)}</span> <span class="muted">(Bid ${p3(o.live_bid)})</span>` : `<span class="muted">待次日首报</span>`);
    return `<tr>
      <td class="mono">${esc(String(o.created_at_utc || "").slice(5, 16).replace("T", " "))}Z</td>
      <td class="mono"><b>${esc(o.city_zh)}</b> ${esc(o.scope_id)} · ${esc(o.event_key)}</td>
      <td class="mono"><b>${esc(o.bucket)}</b></td>
      <td><span class="pill ${o.intent_state === "SHADOW_FILLED" ? "amber" : "green"}">${esc(o.intent_state)}</span></td>
      <td class="mono">${p3(o.fill_price)} × ${Number(o.fill_shares || 0).toFixed(2)} (${usd(o.fill_cost_usdc)})</td>
      <td class="mono">${mtm}</td>
    </tr>`;
  }).join("");

  return `<div class="os-head is-exp">
    <div class="os-head-top">
      <div class="os-head-title">
        <span class="os-head-kicker" style="color:#38bdf8">新赛道 I · 策略看板</span>
        <h3 class="os-head-h">24 城每日最低温 · 夜间 SBL 熵刹凯利策略（<code>daily_tmin_sbl_v1</code>）</h3>
        ${isLive ? `<span class="pill green">实盘运行中</span>` : `<span class="pill amber">影子前向实测 ($0 真金消耗)</span>`}
        <span class="pill green">6CH SBL 物理违例 ${art.sign_violations ?? 0}</span>
      </div>
      <div class="os-head-r" style="display:flex;gap:8px;align-items:center">
        <span class="muted">最新 L2 槽 <span class="mono">${esc(A.last_slot_utc || "—")}</span></span>
        <button type="button" class="pcal-b" style="font-size:11.5px;padding:2px 8px;border-color:#38bdf8;color:#38bdf8" onclick="_expJumpTo('exp-tmin-insp')">↗ 单城分桶工作台</button>
      </div>
    </div>
    <div class="os-head-tags">
      <span class="os-tag">生存乘积 P(T_min≥x)=P(R_min≥x)·P(T_rem≥x)</span>
      <span class="os-tag">熵刹车 P_exec=max(0, P1_tmin − ${cfg.shannon_entropy_brake_c_h ?? 0.025}·H̃)</span>
      <span class="os-tag">入场门 τ≥${cfg.min_entry_tau_info ?? 0.25} · 禁盘前 P0 盲买 · MADIS/ASOS 亚时软下穿保护</span>
      <span class="os-tag">门槛 ≥ ${((cfg.min_net_edge ?? 0.03) * 100).toFixed(0)}% + ${cfg.spread_penalty_frac ?? 0.50}×Spread · Ask ${cfg.min_ask ?? 0.05}–${cfg.max_ask ?? 0.85}</span>
      <span class="os-tag">1/4 凯利定仓 ≤ ${usd(cfg.stake_usdc ?? 3)} / 日顶 ${usd(cfg.max_daily_cost_usdc ?? 24)} · 整美分 TAKER_FOK</span>
    </div>
  </div>
  <div class="os-kpis">
    <div class="os-kpi"><div class="os-kpi-l">本槽评估 / 在架城日</div><div class="os-kpi-v">${agg.evaluated_this_slot ?? scopes.length} 场</div><div class="os-kpi-s">日内活跃 P1 <b>${envS.daily_tmin_p1_active ?? 0}</b> · 盘前 P0 ${envS.daily_tmin_p0_future ?? 0}</div></div>
    <div class="os-kpi"><div class="os-kpi-l">成单（待结 / 已结）</div><div class="os-kpi-v" style="color:#38bdf8">${agg.entries ?? 0} 笔 <span style="font-size:13px" class="muted">(${agg.pending_entries ?? 0}待 / ${agg.settled_entries ?? 0}结)</span></div><div class="os-kpi-s">成交均价 ${p3(agg.avg_price)} · 胜率 ${pct(agg.hit_rate)}</div></div>
    <div class="os-kpi"><div class="os-kpi-l">累计投入 / 实时浮盈</div><div class="os-kpi-v ${cls(agg.mtm_unrealized_pnl_usdc)}">${usd(agg.staked_usdc ?? 0)} <span style="font-size:14px">(${sUsd(agg.mtm_unrealized_pnl_usdc ?? 0)})</span></div><div class="os-kpi-s">未结持仓按最新 CLOB Bid 盯市</div></div>
    <div class="os-kpi"><div class="os-kpi-l">已结净盈亏 / 每笔 EV</div><div class="os-kpi-v ${cls(agg.pnl_usdc)}">${agg.settled_entries ? sUsd(agg.pnl_usdc) : "待首单结算"}</div><div class="os-kpi-s">ROI ${pct(agg.roi)} · 每笔 EV ${sUsd(agg.ev_per_entry_usdc)}</div></div>
    <div class="os-kpi"><div class="os-kpi-l">官方次日首报已终审</div><div class="os-kpi-v up">${setS.finalized_count ?? 0} 场</div><div class="os-kpi-s">历史对账 89/89 (100%) · 滚动60d ${art.n_closed_station_days ?? 0} 站日</div></div>
    <div class="os-kpi"><div class="os-kpi-l">多档 L2 实盘准入积累</div><div class="os-kpi-v" style="color:var(--amber)">${A.slots_accumulated ?? 0} 槽</div><div class="os-kpi-s">01-05 微仓评审 (${Number(A.accumulation_pct_7d ?? 0).toFixed(1)}%) · 01-12 正式</div></div>
  </div>
  <div class="os-grid2">
    <div class="card" style="margin:0"><b>本轮执行阻断/放行分布（54 场）</b>
      <div class="scroll" style="margin-top:6px"><table class="os-tab"><thead><tr><th>裁决原因</th><th>场数</th></tr></thead><tbody>${blockerRows || `<tr><td colspan="2" class="muted">—</td></tr>`}</tbody></table></div>
    </div>
    <div class="card" style="margin:0"><b>本线订单明细（${orders.length} 笔 · 含实时盯市浮盈）</b>
      <div class="scroll" style="margin-top:6px"><table class="os-tab"><thead><tr><th>时间</th><th>站日</th><th>桶</th><th>状态</th><th>均价×份数</th><th>盯市/结算</th></tr></thead><tbody>${ordRows || `<tr><td colspan="6" class="muted">暂无订单</td></tr>`}</tbody></table></div>
    </div>
  </div>
  <details class="os-fold" style="margin-top:8px" open><summary>日内活跃 <code>P1_TMIN</code> 焦点场次实时盯盘（前 8 场）</summary>
    <div class="scroll" style="margin-top:6px"><table class="os-tab"><thead><tr><th>城市</th><th>事件日</th><th>进度 τ</th><th>已锁上限 R_min</th><th>众数桶</th><th>P_model → P_exec</th><th>Bid / Ask</th><th>净 Edge / 门槛</th><th>裁决</th></tr></thead><tbody>${candRows || `<tr><td colspan="9" class="muted">暂无活跃 P1 场次</td></tr>`}</tbody></table></div>
  </details>`;
}

function expansionGissStrategyPane(){
  const M = D.expansion_temp_monitor || {}, E2E = M.e2e_ledger || {}, T2 = M.track2_macro_giss_loti || {};
  if(!M.available) return `<div class="muted">新赛道 II（NASA GISS 全球月度距平）策略数据尚未就绪。</div>`;
  const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]);
  const usd = v => v == null ? "—" : "$" + (+v).toFixed(2);
  const sUsd = v => v == null ? "—" : ((+v) >= 0 ? "+" : "−") + "$" + Math.abs(+v).toFixed(2);
  const pct = v => v == null ? "—" : ((+v) * 100).toFixed(1) + "%";
  const p3 = v => v == null ? "—" : (+v).toFixed(3);
  const cls = v => v == null ? "muted" : (+v > 0 ? "up" : (+v < 0 ? "down" : "muted"));

  const modeObj = E2E.mode || {};
  const cfg = ((modeObj.lanes_dials || {}).macro_giss_loti) || {};
  const isLive = modeObj.execution_mode === "production_live" && Boolean(cfg.live_submit_authorized);
  const agg = (((E2E.strategy_board || {}).by_lane || {}).macro_giss_loti) || {};
  const NWP = T2.nwp_15d_trajectory || {};
  const mkts = T2.markets || [];
  const orders = ((E2E.orders_summary || {}).recent_intents || []).filter(o => o.market_family === "MACRO_GISS_LOTI");

  // Flatten top actionable / mode rows across the 5 active GISS contracts
  let totAskDepth = 0;
  const mktSummaryRows = mkts.map(m => {
    const rows = m.rows || [];
    const mDepth = rows.reduce((a, r) => a + Number(r.ask_usdc || 0), 0);
    totAskDepth += mDepth;
    const modeR = rows.reduce((best, r) => (!best || Number(r.model_prob || 0) > Number(best.model_prob || 0)) ? r : best, null);
    const bestEdgeR = rows.filter(r => r.edge_vs_ask != null).reduce((best, r) => (!best || r.edge_vs_ask > best.edge_vs_ask) ? r : best, null);
    const dec = m.decision || {};
    const focusR = bestEdgeR && bestEdgeR.edge_vs_ask > 0.01 ? bestEdgeR : modeR;
    return `<tr>
      <td><b>${esc(m.title_zh || m.title)}</b><div class="muted" style="font-size:10.5px">${esc(m.coverage || "")}</div></td>
      <td class="mono">${m.mu_c != null ? ("+" + Number(m.mu_c).toFixed(3) + "º ± " + Number(m.sd_c || 0).toFixed(3) + "º") : "全年 12 月积分"}</td>
      <td class="mono"><b>${esc(focusR ? focusR.bucket : "—")}</b></td>
      <td class="mono"><b>${focusR ? (Number(focusR.model_prob) * 100).toFixed(2) + "%" : "—"}</b></td>
      <td class="mono">${focusR ? `${p3(focusR.bid)} / ${p3(focusR.ask)}` : "—"}</td>
      <td class="mono">$${mDepth.toFixed(0)}</td>
      <td class="mono ${focusR && focusR.edge_vs_ask >= 0.02 ? "up" : "muted"}">${focusR && focusR.edge_vs_ask != null ? ((focusR.edge_vs_ask >= 0 ? "+" : "") + (focusR.edge_vs_ask * 100).toFixed(2) + "%") : "—"}</td>
      <td style="font-size:11.5px">${esc(dec.reason_zh || dec.reason_code || "监控中")}</td>
    </tr>`;
  }).join("");

  const ordRows = orders.map(o => `<tr>
    <td class="mono">${esc(String(o.created_at_utc || "").slice(5, 16).replace("T", " "))}Z</td>
    <td class="mono">${esc(o.event_key)}</td>
    <td class="mono"><b>${esc(o.bucket)}</b></td>
    <td><span class="pill ${o.intent_state === "SHADOW_FILLED" ? "amber" : "green"}">${esc(o.intent_state)}</span></td>
    <td class="mono">${p3(o.fill_price)} × ${Number(o.fill_shares || 0).toFixed(2)} (${usd(o.fill_cost_usdc)})</td>
    <td class="mono">${o.settled_win != null ? sUsd(o.settled_pnl_usdc) : (o.unrealized_pnl_usdc != null ? `浮盈 ${sUsd(o.unrealized_pnl_usdc)}` : "待月度发榜")}</td>
  </tr>`).join("");

  return `<div class="os-head is-exp">
    <div class="os-head-top">
      <div class="os-head-title">
        <span class="os-head-kicker" style="color:#38bdf8">新赛道 II · 策略看板</span>
        <h3 class="os-head-h">NASA GISS 全球陆海温度指数（LOTI）宏观积分策略（<code>macro_giss_loti_v1</code>）</h3>
        ${isLive ? `<span class="pill green">实盘运行中</span>` : `<span class="pill amber">影子前向实测 ($0 真金消耗)</span>`}
        <span class="pill green">26 年 311 月 OOS 闭月 MAE ${T2.oos_311mo_post_close_mae_c ?? 0.0377}ºC</span>
      </div>
      <div class="os-head-r" style="display:flex;gap:8px;align-items:center">
        <span class="muted">ERA5 实测至 <span class="mono">${esc(T2.era5_last_obs_date || "—")}</span></span>
        <button type="button" class="pcal-b" style="font-size:11.5px;padding:2px 8px;border-color:#38bdf8;color:#38bdf8" onclick="_expJumpTo('exp-giss-traj')">↗ 全球距平轨迹与盘口</button>
      </div>
    </div>
    <div class="os-head-tags">
      <span class="os-tag">三阶物理核：ERA5 2t_global (1951–1980 基线) + 6大集合 15d 余弦面积加权增量 + 18m 因果 EWMA ERSSTv5 海温基差</span>
      <span class="os-tag">熵刹车 P_exec=max(0, P1_giss − ${cfg.shannon_entropy_brake_c_h ?? 0.020}·H̃)</span>
      <span class="os-tag">门槛 ≥ ${((cfg.min_net_edge ?? 0.03) * 100).toFixed(0)}% + ${cfg.spread_penalty_frac ?? 0.50}×Spread · 卖盘深度 ≥ ${usd(cfg.min_ask_depth_usdc ?? 10)}</span>
      <span class="os-tag">1/5 凯利定仓 ≤ ${usd(cfg.stake_usdc ?? 5)} / 月顶 ${usd(cfg.max_monthly_cost_usdc ?? 25)} · 整美分 TAKER_FOK</span>
    </div>
  </div>
  <div class="os-kpis">
    <div class="os-kpi"><div class="os-kpi-l">在架宏观合约 / 卖一总深度</div><div class="os-kpi-v">${mkts.length} 场 <span style="font-size:14px" class="muted">($${totAskDepth.toFixed(0)})</span></div><div class="os-kpi-s">涵盖月度升温距平、月度最热排名、全年 J-D 排名</div></div>
    <div class="os-kpi"><div class="os-kpi-l">ERA5 实测 + 集合前瞻覆盖</div><div class="os-kpi-v up">${esc((T2.era5_last_obs_date || "").slice(5) || "—")}</div><div class="os-kpi-s">+${(NWP.ensemble_systems || []).length} 套全球集合前瞻 ${NWP.forecast_days_count ?? 0} 天（至 ${esc((NWP.last_forecast_date || "").slice(5) || "—")}）</div></div>
    <div class="os-kpi"><div class="os-kpi-l">成单（待结 / 已结）</div><div class="os-kpi-v" style="color:#38bdf8">${agg.entries ?? 0} 笔 <span style="font-size:13px" class="muted">(${agg.pending_entries ?? 0}待 / ${agg.settled_entries ?? 0}结)</span></div><div class="os-kpi-s">投入 ${usd(agg.staked_usdc ?? 0)} · 浮盈 ${sUsd(agg.mtm_unrealized_pnl_usdc ?? 0)}</div></div>
    <div class="os-kpi"><div class="os-kpi-l">最近高确定性窗口</div><div class="os-kpi-v" style="color:var(--amber)">01-04 ~ 05</div><div class="os-kpi-s">12 月 31/31 天 ERA5 全部出齐锁定期（距 NASA 发榜仅 ~10d）</div></div>
  </div>
  <div class="card" style="margin-top:10px"><b>5 大活跃 NASA GISS 宏观合约核心定价与执行裁决汇总</b>
    <div class="scroll" style="margin-top:6px"><table class="os-tab"><thead><tr><th>合约</th><th>后验均值 ± σ</th><th>主力/最优档</th><th>模型后验</th><th>CLOB Bid / Ask</th><th>卖盘总深</th><th>对卖一 Edge</th><th>执行裁决</th></tr></thead><tbody>${mktSummaryRows}</tbody></table></div>
  </div>
  ${orders.length ? `<div class="card" style="margin-top:8px"><b>本线订单账本（${orders.length} 笔）</b><div class="scroll" style="margin-top:6px"><table class="os-tab"><thead><tr><th>时间</th><th>合约</th><th>档位</th><th>状态</th><th>均价×份数</th><th>盯市/结算</th></tr></thead><tbody>${ordRows}</tbody></table></div></div>` : ""}`;
}


function basketShadowLane(){
  const B = D.basket_shadow || {};
  if(!B.available) return `<div class="muted">篮子影子读数还没有：${h(B.error||"后端读数任务这一轮没写出")}。</div>`;
  const pct = v => v==null ? "—" : (v>=0?"+":"")+(100*v).toFixed(1)+"%";
  const p0 = v => v==null ? "—" : (100*v).toFixed(0)+"%";
  const usd = v => v==null ? "—" : (v>=0?"+":"")+(+v).toFixed(2);
  const ci = c => c ? `[${pct(c[0])}, ${pct(c[1])}]` : "—";
  const sc = B.score || {};
  const tile = (name, x, note) => `<div class="card"><div class="muted">${name}</div>
    <div class="mono" style="font-size:1.3em"><span class="${x&&x.roi!=null?(x.roi>=0?"up":"down"):""}">${x&&x.n?pct(x.roi):"—"}</span>
    <span class="muted" style="font-size:.7em">${x&&x.n?ci(x.roi_ci95):""}</span></div>
    <div class="muted">${x&&x.n?`${x.n} 站日 · ${x.days} 天 · 命中 ${p0(x.hit_rate)} · 投入 ${(+x.cost).toFixed(1)} U · 盈亏 ${usd(x.pnl)} U`:"还没有已结算站日"}</div>
    <div class="muted" style="font-size:11.5px">${note}</div></div>`;
  const W = sc.window || {};
  const tiles = `<div class="grid g3" style="margin-top:8px">
    ${tile("开仓单 · 挂价全成", sc.open, "篮子第一张有腿的 P0 计划：腿、股数、挂价照抄，假设挂单按挂价全部成交——这是上界，挂单不保证成交")}
    ${tile("开仓单 · 按卖一", sc.open_at_ask, "同一批腿和股数改按同一计划里的全包卖一（吃单）计价；只数每条腿都有卖一的站日")}
    ${tile("选桶窗口 · 每腿 1 股吃单", W, `第一张有可入窗口的计划：窗口内每桶 1 股按全包卖一买入，不看定量。模型说窗口命中 ${p0(W.mean_claim)}，市场中价合计 ${p0(W.mean_mid)}，实际 ${p0(W.hit_rate)}`)}
  </div>`;
  const today = new Date().toISOString().slice(0,10);
  const rows = B.rows || [];
  const legText = legs => (legs||[]).map(t=>`${h(t.bucket)} ${(+t.shares).toFixed(1)}@${(+t.price).toFixed(2)}`).join(" · ");
  const gateCell = r => {
    const L = r.latest || {};
    if(L.activated) return `<td data-sort="0"><span class="pill green">会下单</span></td>`;
    const g = L.gate;
    return `<td data-sort="${g?1:2}" title="${h(Object.entries(r.gates||{}).map(([k,n])=>`${BASKET_GATE_WORDS[k]||k} ${n}`).join("，"))}（本站日全部 P0 计划的拦截次数）">${g?`<span class="pill amber">HOLD · ${h(BASKET_GATE_WORDS[g]||g)}</span>`:`<span class="muted">HOLD</span>`}</td>`;
  };
  const upcoming = rows.filter(r=>String(r.event_date)>=today).map(r=>{
    const L = r.latest || {}, w = L.window;
    const legs = w ? w.buckets.map(b=>{ const x=(w.legs||{})[b]; return `${h(b)} <span class="muted">${x?`模型 ${p0(x[0])} / 卖一 ${(+x[1]).toFixed(2)}`:""}</span>`; }).join("<br>") : `<span class="muted">没有可入窗口</span>`;
    return `<tr><td class="mono">${h(r.event_date)}</td><td class="mono">${h(r.station_id)}</td>
      <td style="white-space:nowrap">${legs}</td>
      <td class="mono">${w&&w.all_in_price!=null?(+w.all_in_price).toFixed(2):"—"}</td>
      <td class="mono">${w?p0(w.win_probability):"—"}</td>
      <td class="mono">${w?p0(w.market_mid):"—"}</td>
      ${gateCell(r)}
      <td class="mono" style="white-space:nowrap">${L.activated?legText(L.legs):"—"}</td>
      <td class="mono" data-sort="${r.plans||0}">${r.plans||0} <span class="muted">/ ${r.windowed_plans||0} / ${r.activated_plans||0}</span></td>
      <td class="mono muted">${h(String(L.at||"").slice(5,16).replace("T"," "))}</td></tr>`;
  }).join("");
  const settled = rows.filter(r=>r.settled_bucket && (r.open || r.first_window)).map(r=>{
    const o = r.open, w = r.first_window, sb = r.settled_bucket;
    const pay = o ? o.legs.filter(t=>t.bucket===sb).reduce((a,t)=>a+t.shares,0) : null;
    const pnl = o ? pay - o.cost_usdc : null;
    const whit = w ? (w.buckets||[]).includes(sb) : null;
    return `<tr><td class="mono">${h(r.event_date)}</td><td class="mono">${h(r.station_id)}</td>
      <td>${w?h((w.buckets||[]).join(" · ")):"—"}</td>
      <td class="mono">${w&&w.all_in_price!=null?(+w.all_in_price).toFixed(2):"—"}</td>
      <td class="mono">${w?p0(w.win_probability):"—"}</td>
      <td class="mono">${h(sb)}</td>
      <td data-sort="${whit==null?"":(whit?1:0)}">${whit==null?"—":(whit?"✔":"✘")}</td>
      <td class="mono" style="white-space:nowrap">${o?legText(o.legs):"—"}</td>
      <td class="mono" data-sort="${o?o.cost_usdc:""}">${o?(+o.cost_usdc).toFixed(2):"—"}</td>
      <td class="mono ${pnl==null?"":(pnl>=0?"up":"down")}" data-sort="${pnl==null?"":pnl}">${pnl==null?"—":usd(pnl)}</td></tr>`;
  }).join("");
  return `<div class="card"><b>篮子策略（梯子）· 影子</b>
    <span class="pill ${B.lane_enabled?"green":"muted"}">篮子开关：${B.lane_enabled?"开":"关"}</span>
    <span class="pill amber">影子，不下单</span>
    <div class="muted" style="margin-top:4px">篮子只在 P0 建仓（宪章 229）。这里逐站日读生产每轮已编译的 P0 预选计划：选出的窗口（相邻几档）、每档模型概率与全包卖一、窗口整体卖一合计、
    是否会下单（会下单＝计划有正股数的腿，列出 股数@挂价）以及没下单时最后拦下它的闸门。评估只数已结算站日。
    读数 ${h(B.computed_at_utc||"—")}（${B.caught_up?"已读到最新计划":`补读中 ${B.cursor}/${B.cursor_top}`}），保留 ${h(B.days_kept)} 个事件日。</div></div>
  ${tiles}
  <div class="card" style="margin-top:8px"><b>当前梯子</b> <span class="muted">（今天及以后的事件日，最新一张 P0 计划）</span>
    <div class="scroll" style="max-height:420px;margin-top:6px"><table style="white-space:nowrap"><thead><tr>
      <th>事件日</th><th>站</th><th>窗口各档（模型 / 卖一）</th><th title="窗口内各档全包卖一之和">卖一合计</th><th title="模型给窗口的命中概率">模型命中</th><th title="窗口各档市场中价之和">市场中价</th><th>状态</th><th title="会下单时的腿：股数@挂价">下单腿</th><th title="P0 计划数 / 有可入窗口 / 会下单">计划</th><th>最新计划</th>
    </tr></thead><tbody>${upcoming||`<tr><td colspan="10" class="muted">没有今天及以后的 P0 计划</td></tr>`}</tbody></table></div></div>
  <div class="card" style="margin-top:8px"><b>已结算</b> <span class="muted">（第一张有窗口的计划与第一张开仓单，对结算桶）</span>
    <div class="scroll" style="max-height:420px;margin-top:6px"><table style="white-space:nowrap"><thead><tr>
      <th>事件日</th><th>站</th><th>首个窗口</th><th>卖一合计</th><th>模型命中</th><th>结算桶</th><th>窗口命中</th><th>开仓腿</th><th>开仓成本</th><th title="挂价全成假设下的结算盈亏(U)">开仓盈亏</th>
    </tr></thead><tbody>${settled||`<tr><td colspan="10" class="muted">还没有已结算的站日</td></tr>`}</tbody></table></div></div>`;
}

// The live order block reads the live-readiness payload, which is absent when the
// collector could not build it.  Absent is said, not drawn as empty tiles.
// H1's own fills and NO settlement result.  A filled FOK is a past trade,
// not an order currently resting at the exchange.
function tailShortLane(){
  const T=D.tail_short_lane||{};
  if(!T.available) return `<div class="muted">H1 读数这一轮没有生成。</div>`;
  const S=T.settings||{}, E=T.evaluations||{}, R=T.trades||{};
  const usd=v=>v==null?"—":"$"+(+v).toFixed(2);
  const pct=v=>v==null?"—":((+v)*100).toFixed(1)+"%";
  const tile=(name,value,note)=>`<div class="card"><div class="muted">${name}</div><div class="mono" style="font-size:1.35em">${value}</div><div class="muted">${note}</div></div>`;
  const settings=`<div class="card"><b>远尾做空 H1</b> <span class="pill ${S.enabled?"green":"red"}">${S.enabled?"运行中":"已关闭"}</span>
    <span class="muted">纯市场规则；P0 首决策、距结算 &gt; ${h(S.min_hours_to_settlement)}h、市场价 ≤ ${pct(S.max_market_price)}、离市场众数 ≥ ${h(S.min_rungs_from_mode)} 档、YES 买一 ≥ ${pct(S.min_yes_bid)}。每笔最多 ${usd(S.stake_usdc)}（顶部「远尾每笔」旋钮可调），每站日至多 ${h(S.max_legs_per_station_day)} 桶，每天最多 ${usd(S.max_daily_cost_usdc)}；实际股数可因深度缩小。</span>
    <div class="muted">FOK 吃单成交后没有当前挂单；下方列出历史成交。0.999 回收卖单在实盘订单页单独显示。</div></div>`;
  const totals=`<div class="grid g3" style="margin-top:8px">
    ${tile("评估 / 发单 / 成交",`${E.available?E.total:"—"} / ${R.available?R.sent:"—"} / ${R.available?R.filled:"—"}`,`最近评估 ${h(E.last_at_utc||"—")}`)}
    ${tile("NO 股数 / 实付",`${R.available?(+R.filled_shares).toFixed(2):"—"} / ${R.available?usd(R.spent_usdc):"—"}`,`未结算投入 ${R.available?usd(R.in_flight_usdc):"—"}`)}
    ${tile("已实现盈亏",`${R.available?usd(R.realised_pnl_usdc):"—"}`,`含部分回收的已卖股；完整结束 ${R.available?R.closed:"—"} 笔，盈亏 ${R.available?usd(R.pnl_usdc):"—"} · 官方结算 ${R.available?R.official_settled:"—"} 笔`)}
    ${tile("胜率 / 净赔率",`${R.closed?pct(R.win_rate):"—"} / ${R.closed?(+R.net_odds).toFixed(2)+"x":"—"}`,`盈利 ${R.available?R.wins:"—"} / 已结束 ${R.available?R.closed:"—"} 笔 · 净赔率按已结束仓位实付均价计算`)}
    ${tile("已结束 ROI / 待核对",`${R.closed?pct(R.roi):"—"} / ${R.available?R.unresolved:"—"}`,`已结束投入 ${R.closed?usd(R.stake_usdc):"—"}；仍持有成本 ${R.available?usd(R.in_flight_usdc):"—"}`)}
    ${tile("回收卖出",`${R.recycled_shares==null?"—":(+R.recycled_shares).toFixed(2)} 股已卖 / ${usd(R.recycle_proceeds_usdc)}`,`回收股已实现盈亏 ${R.available?usd(R.recycle_realised_pnl_usdc):"—"}；历史 0.99 与新 0.998 均计入 · 待核对 ${R.recycle_reconcile_required==null?"—":R.recycle_reconcile_required}；当前挂单见实盘订单页`)}
  </div>`;
  const exchangeRows=(R.rows||[]).filter(t=>t.sent||t.exchange_order_id||(+t.filled_size)>0);
  const rows=exchangeRows.map(t=>`<tr><td>${h(t.station_id)}</td><td class="mono">${h(t.event_date)}</td>
    <td>${h(t.bucket)}</td><td class="mono">${t.yes_bid==null?"—":pct(t.yes_bid)}</td>
    <td class="mono">${t.limit_price==null?"—":(+t.limit_price).toFixed(3)}</td>
    <td class="mono">${t.paid_price==null?"—":(+t.paid_price).toFixed(3)}</td>
    <td class="mono">${t.net_odds==null?"—":(+t.net_odds).toFixed(2)+"x"}</td>
    <td class="mono">${(+t.filled_size).toFixed(2)}</td><td class="mono">${usd(t.filled_notional_usdc)}</td>
    <td class="mono">${t.sold_size==null?"—":(+t.sold_size).toFixed(2)} / ${usd(t.sale_proceeds_usdc)}</td>
    <td>${h(t.state||t.reconciliation_state||"—")}</td>
    <td>${h(t.book_source||"—")} · ${t.book_age_seconds==null?"—":Math.round(+t.book_age_seconds)+"s"}</td>
    <td>${t.settled_bucket?h(t.settled_bucket):(t.close_reason==="sale"?"已卖出":"未结算")}</td>
    <td class="mono">${t.pnl_usdc==null?"—":usd(t.pnl_usdc)}</td></tr>`).join("");
  const orders=`<details style="margin-top:8px;min-width:0;max-width:100%"><summary>H1 送达交易所的历史订单（${exchangeRows.length} 笔；未送达 ${(R.rows||[]).length-exchangeRows.length} 笔）</summary>
    ${rows?`<div class="scroll" style="min-width:0;max-width:100%;max-height:520px"><table><thead><tr><th>站</th><th>事件日</th><th>桶</th><th>YES 买一</th><th>NO 限价</th><th>实付价</th><th>净赔率</th><th>成交股</th><th>实付</th><th>回收股 / 收益</th><th>状态</th><th>盘口 / 年龄</th><th>结算桶</th><th>盈亏</th></tr></thead><tbody>${rows}</tbody></table></div>`:"<div class='muted'>暂无发单。</div>"}</details>`;
  return settings+totals+orders;
}

// 「反向线」(charter 277): the two fade lanes' switches and stakes, every
// station-day each judged (the signal fired or why not), the legs sent, and
// how they settled.  Read only, like every lane page.
function fadeLanes(){
  const F=D.fade_lanes||{};
  if(!F.available) return `<div class="muted">反向线读数这一轮没有生成。</div>`;
  const usd=v=>v==null?"—":"$"+(+v).toFixed(2);
  const pct=v=>v==null?"—":((+v)*100).toFixed(1)+"%";
  const p3=v=>v==null?"—":(+v).toFixed(3);
  const tile=(name,value,note)=>`<div class="card"><div class="muted">${name}</div><div class="mono" style="font-size:1.35em">${value}</div><div class="muted">${note}</div></div>`;
  const META={
    fade_p0:{name:"反向线 B",rule:"P0、距结算 >36h、模型众数≠市场众数、|模型均值−市场均值| > 门槛桶 → 对模型众数吃单买 NO（@1−买一）",
      measured:"登记读数：504 个首决策，+3.1¢/份 [+0.6,+5.3]，成本 0.84；门槛 0.76 是三分位切点（0.5/1.0/1.3 → +1.1/+0.8/−0.3）"}};
  const one=(lane)=>{
    const T=(F.lanes||{})[lane]||{}, S=T.settings||{}, E=T.evaluations||{}, R=T.trades||{}, M=META[lane];
    const head=`<div class="card"><b>${M.name}</b> <span class="pill ${S.enabled?"green":"red"}">${S.enabled?"运行中":"已关闭"}</span>
      <span class="muted">${M.rule}；每笔最多 ${usd(S.stake_usdc)}（顶部旋钮可调），每站日 1 腿，持有到结算；距结算 &gt; ${h(S.min_hours_to_settlement)}h${S.min_mean_gap_rungs!=null?`，均值差门槛 ${h(S.min_mean_gap_rungs)} 桶`:""}；每天最多 ${usd(S.max_daily_cost_usdc)}。</span>
      <div class="muted">${M.measured}。开启 ${h(S.enabled_at_utc||"—")}。</div></div>`;
    const totals=`<div class="grid g3" style="margin-top:8px">
      ${tile("站日 评估 / 触发 / 发单 / 成交",`${E.available?E.station_days:"—"} / ${E.available?E.fired_station_days:"—"} / ${R.available?R.sent:"—"} / ${R.available?R.filled:"—"}`,`最近评估 ${h(E.last_at_utc||"—")}`)}
      ${tile("实付 / 未结算",`${R.available?usd(R.spent_usdc):"—"} / ${R.available?usd(R.in_flight_usdc):"—"}`,`成交股 ${R.available?(+R.filled_shares).toFixed(2):"—"} · 待核对 ${R.available?R.unresolved:"—"}`)}
      ${tile("已结束盈亏 / ROI",`${R.available?usd(R.pnl_usdc):"—"} / ${R.closed?pct(R.roi):"—"}`,`已结束 ${R.available?R.closed:"—"} 笔 · 投入 ${R.available?usd(R.stake_usdc):"—"}`)}
      ${tile("胜率 / 实付均价",`${R.closed?pct(R.win_rate):"—"} / ${R.closed?p3(R.avg_paid_price):"—"}`,`盈利 ${R.available?R.wins:"—"} 笔`)}
    </div>`;
    const refusals=(E.refusals||[]).map(r=>`<tr><td>${h(r.reason)}</td><td class="mono">${h(r.count)}</td></tr>`).join("");
    const days=(R.by_day||[]).map(d=>`<tr><td class="mono">${h(d.event_date)}</td><td class="mono">${h(d.legs)}</td><td class="mono">${h(d.wins)}</td><td class="mono">${usd(d.stake_usdc)}</td><td class="mono ${(+d.pnl_usdc)>=0?"up":"down"}">${usd(d.pnl_usdc)}</td></tr>`).join("");
    const funnel=`<div class="grid g2" style="margin-top:8px">
      <div class="card"><b>结果分布（每站日每原因记一次）</b>${refusals?`<table><thead><tr><th>原因</th><th>次</th></tr></thead><tbody>${refusals}</tbody></table>`:"<div class='muted'>还没有评估。</div>"}</div>
      <div class="card"><b>按事件日（已结束）</b>${days?`<table><thead><tr><th>事件日</th><th>腿</th><th>赢</th><th>投入</th><th>盈亏</th></tr></thead><tbody>${days}</tbody></table>`:"<div class='muted'>还没有已结束的腿。</div>"}</div>
    </div>`;
    const legs=(R.rows||[]).map(t=>`<tr><td class="mono">${h((t.created_at||"").slice(5,16))}</td><td>${h(t.station_id)}</td><td class="mono">${h(t.event_date)}</td><td>${h(t.bucket)} ${h(t.side)}</td>
      <td class="mono">${h(t.model_mode_bucket)} / ${h(t.market_mode_bucket)}</td><td class="mono">${t.mean_gap_rungs==null?"—":(+t.mean_gap_rungs).toFixed(2)}</td><td class="mono">${p3(t.model_p)} / ${p3(t.market_q)}</td>
      <td class="mono">${p3(t.limit_price)} → ${p3(t.paid_price)}</td><td class="mono">${(+t.filled_size).toFixed(2)} / ${usd(t.filled_notional_usdc)}</td>
      <td>${h(t.state||t.reconciliation_state||"—")}</td><td>${t.settled_bucket?h(t.settled_bucket):"未结算"}</td><td class="mono ${t.pnl_usdc==null?"muted":((+t.pnl_usdc)>=0?"up":"down")}">${t.pnl_usdc==null?"—":usd(t.pnl_usdc)}</td></tr>`).join("");
    const legsTable=`<details style="margin-top:8px;min-width:0;max-width:100%" open><summary>本线订单（${(R.rows||[]).length} 笔）</summary>
      ${legs?`<div class="scroll" style="min-width:0;max-width:100%;max-height:520px"><table><thead><tr><th>时间</th><th>站</th><th>事件日</th><th>桶 / 边</th><th>模型众数 / 市场众数</th><th>均值差(桶)</th><th>模型 p / 市场 q</th><th>限价 → 实付</th><th>成交股 / 实付</th><th>状态</th><th>结算桶</th><th>盈亏</th></tr></thead><tbody>${legs}</tbody></table></div>`:"<div class='muted'>还没有发单。</div>"}</details>`;
    const recent=(E.recent||[]).map(r=>`<tr><td class="mono">${h((r.evaluated_at_utc||"").slice(5,16))}</td><td>${h(r.station_id)}</td><td class="mono">${h(r.event_date)}</td><td class="mono">${r.hours_to_settlement==null?"—":Math.round(+r.hours_to_settlement)+"h"}</td><td class="mono">${h(r.model_mode_bucket)} / ${h(r.market_mode_bucket)}</td><td class="mono">${r.mean_gap_rungs==null?"—":(+r.mean_gap_rungs).toFixed(2)}</td><td>${h(r.bucket)} ${h(r.side)}</td><td class="mono">${p3(r.price)}</td><td>${r.refusal?h(r.refusal):"<span class='pill green'>发单</span>"}</td></tr>`).join("");
    const recentTable=`<details style="margin-top:8px;min-width:0;max-width:100%"><summary>最近评估（${(E.recent||[]).length} 行）</summary>
      ${recent?`<div class="scroll" style="min-width:0;max-width:100%;max-height:520px"><table><thead><tr><th>时间</th><th>站</th><th>事件日</th><th>距结算</th><th>模型众数 / 市场众数</th><th>均值差</th><th>腿</th><th>价</th><th>结果</th></tr></thead><tbody>${recent}</tbody></table></div>`:"<div class='muted'>—</div>"}</details>`;
    return head+totals+funnel+legsTable+recentTable;
  };
  return one("fade_p0");
}

// 「配对挂单线」(charter 269): its settings, every plan it formed, each side's
// fills, the matched pairs and their cost, and how each plan settled.  Read
// only, like every lane page.
function pairMakerLane(){
  const T=D.pair_maker_lane||{};
  if(!T.available) return `<div class="muted">配对挂单线读数这一轮没有生成。</div>`;
  const S=T.settings||{}, P=T.plans||{};
  const usd=v=>v==null?"—":"$"+(+v).toFixed(2);
  const pct=v=>v==null?"—":((+v)*100).toFixed(1)+"%";
  const p3=v=>v==null?"—":(+v).toFixed(3);
  const n2=v=>v==null?"—":(+v).toFixed(2);
  const tile=(name,value,note)=>`<div class="card"><div class="muted">${name}</div><div class="mono" style="font-size:1.35em">${value}</div><div class="muted">${note}</div></div>`;
  const ms=S.formation_mid_sum||[];
  const head=`<div class="card"><b>配对挂单线</b> <span class="pill ${S.enabled?"green":"red"}">${S.enabled?"运行中":"已关闭"}</span>
    <span class="muted">盘口成形（中价合计 ${h(ms[0]??"—")}–${h(ms[1]??"—")}、众数桶双边）即在市场众数桶先挂 ${h(S.lead_side||"YES")} 买一+1 积累，另一侧按 ≤${h(S.pair_cost_cap)}−领先侧均价补配对；每档 ${h(S.rung_shares)} 股、${h(S.rung_minutes)} 分钟重挂，报价窗 ${h(S.quote_window_hours)}h、距结算 &gt; ${h(S.min_hours_to_settlement)}h；未配平成本 ≤ ${usd(S.max_unmatched_usdc)}、比例 &lt; ${pct(S.max_unmatched_ratio)}；每站日 ≤ ${usd(S.max_station_day_usdc)}、全线 ≤ 现金 ${pct(S.max_cash_fraction)}；站 ${h((S.stations||[]).join("/")||"全部")}；merge ${h(S.merge||"—")}（≥${h(S.min_merge_shares)} 对）。顶部开关可停。</span>
    <div class="muted">开启 ${h(S.enabled_at_utc||"—")} · 首个计划 ${h(P.first_formed_utc||"—")} · 最近一轮 ${h(P.last_pass_utc||"—")}</div></div>`;
  if(!P.available) return head+`<div class="muted" style="margin-top:8px">还没有配对计划表。</div>`;
  const totals=`<div class="grid g3" style="margin-top:8px">
    ${tile("计划 / 在挂 / 有成交 / 配成",`${P.total} / ${P.active} / ${P.filled} / ${P.paired}`,`配成率（有成交的计划里）${pct(P.pair_rate)}`)}
    ${tile("已配对 / 平均配对成本",`${n2(P.matched_shares)} 对 / ${p3(P.avg_pair_cost)}`,`锁定利润 ${usd(P.locked_usdc)} · merge ${P.merges} 次（已合并 ${n2(P.merged_shares)} 股）`)}
    ${tile("成交股 YES / NO",`${n2(P.yes_shares)} / ${n2(P.no_shares)}`,`未配平 ${n2(P.unmatched_shares)} 股 · 成本 ${usd(P.unmatched_cost_usdc)}`)}
    ${tile("实付 / 未结算",`${usd(P.spent_usdc)} / ${usd(P.open_cost_usdc)}`,`已结束 ${P.closed} 个计划`)}
    ${tile("已结束盈亏 / ROI",`${usd(P.pnl_usdc)} / ${P.closed?pct(P.roi):"—"}`,`投入 ${usd(P.stake_usdc)} · 回款 ${usd(P.payout_usdc)} · 盈利 ${P.wins} 个`)}
  </div>`;
  const days=(P.by_day||[]).map(d=>`<tr><td class="mono">${h(d.event_date)}</td><td class="mono">${h(d.plans)}</td><td class="mono">${h(d.filled_plans)}</td><td class="mono">${h(d.paired_plans)}</td><td class="mono">${n2(d.matched_shares)}</td><td class="mono">${usd(d.cost_usdc)}</td><td class="mono ${d.closed?((+d.pnl_usdc)>=0?"up":"down"):"muted"}">${d.closed?usd(d.pnl_usdc):"—"}</td></tr>`).join("");
  const dayTable=`<div class="card" style="margin-top:8px"><b>按事件日</b>${days?`<div class="scroll" style="min-width:0;max-width:100%;max-height:360px"><table><thead><tr><th>事件日</th><th>计划</th><th>有成交</th><th>配成</th><th>配对股</th><th>实付</th><th>已结束盈亏</th></tr></thead><tbody>${days}</tbody></table></div>`:"<div class='muted'>—</div>"}</div>`;
  const side=(sh,cost,resting)=>`${n2(sh)} @ ${sh>0?p3(cost/sh):"—"}${resting?" <span class='pill amber'>挂</span>":""}`;
  const rows=(P.rows||[]).map(p=>`<tr><td class="mono">${h((p.formed_at_utc||"").slice(5,16))}</td><td>${h(p.station_id)}</td><td class="mono">${h(p.event_date)}</td><td>${h(p.bucket)}</td>
    <td><span class="pill ${p.plan_state==="active"?"green":""}">${p.plan_state==="active"?"在挂":"结束"}</span></td><td class="mono">${p3(p.mid_sum)}</td>
    <td class="mono">${side(p.yes_shares,p.yes_cost_usdc,p.yes_resting)}</td><td class="mono">${side(p.no_shares,p.no_cost_usdc,p.no_resting)}</td>
    <td class="mono">${n2(p.matched_shares)}</td><td class="mono">${p3(p.pair_cost)}</td>
    <td class="mono">${p.unmatched_shares>0?`${n2(p.unmatched_shares)} ${h(p.unmatched_side||"")}`:"—"}</td><td class="mono">${usd(p.cost_usdc)}</td>
    <td>${p.settled_bucket?h(p.settled_bucket):"未结算"}</td><td class="mono ${p.pnl_usdc==null?"muted":((+p.pnl_usdc)>=0?"up":"down")}">${p.pnl_usdc==null?"—":usd(p.pnl_usdc)}</td></tr>`).join("");
  const table=`<details style="margin-top:8px;min-width:0;max-width:100%" open><summary>配对计划（${(P.rows||[]).length} 个）</summary>
    ${rows?`<div class="scroll" style="min-width:0;max-width:100%;max-height:520px"><table><thead><tr><th>成形</th><th>站</th><th>事件日</th><th>众数桶</th><th>状态</th><th>中价合计</th><th>YES 股 @ 均价</th><th>NO 股 @ 均价</th><th>配对股</th><th>配对成本</th><th>未配平</th><th>实付</th><th>结算桶</th><th>盈亏</th></tr></thead><tbody>${rows}</tbody></table></div>`:"<div class='muted'>还没有计划。</div>"}</details>`;
  return head+totals+dayTable+table;
}

function mosV3MakerLane(){
  const T=D.mos_v3_maker_lane||{};
  if(!T.available) return `<div class="muted">MOS 直连挂单线影子评估读数这一轮尚未生成，等待下一轮后端读数刷新。</div>`;
  const S=T.settings||{}, RT=T.runtime||{}, E=T.evaluations||{};
  const usd=v=>v==null?"—":"$"+(+v).toFixed(2);
  const sUsd=v=>v==null?"—":((+v)>=0?"+":"-")+"$"+Math.abs(+v).toFixed(2);
  const pct=v=>v==null?"—":((+v)*100).toFixed(1)+"%";
  const sPct=v=>v==null?"—":((+v)>=0?"+":"")+((+v)*100).toFixed(1)+"%";
  const p3=v=>v==null?"—":(+v).toFixed(3);
  const n2=v=>v==null?"—":(+v).toFixed(2);
  const tile=(name,value,note)=>`<div class="card"><div class="muted">${name}</div><div class="mono" style="font-size:1.35em">${value}</div><div class="muted">${note}</div></div>`;

  const statusPill=S.enabled
    ?(S.shadow_only?`<span class="pill amber">影子评估中（禁发实盘）</span>`:`<span class="pill green">实盘运行中</span>`)
    :`<span class="pill red">已关闭</span>`;
  const pausePill=RT.live_pause_present?` <span class="pill amber">全局急停 live_paused.flag 生效</span>`:"";
  const hrWin=Array.isArray(S.local_hour_window)?S.local_hour_window.join("–"):"9–20";
  const fmtRcpt=(label,rc)=>rc?`${label}:${h(rc.state||"—")}(新记${rc.recorded??"—"}/跳${rc.skipped_existing??"—"}/发${rc.sent??"—"}/窗${rc.scopes_in_window??"—"}/信封${rc.envelopes_valid??"—"}/盘口${rc.books_fresh??"—"})`:`${label}:—`;
  const activeMosVer=(T.by_version&&T.by_version[0]&&T.by_version[0].posterior_version)||S.posterior_version||(typeof curP1Ver==="function"?curP1Ver():((typeof D!=="undefined"&&((D.model_version_scope&&D.model_version_scope.p1_posterior_version)||D.p0_mos_bayes_version))||"P1"));
  const head=`<div class="card"><b>mos_v3_maker（MOS 直连挂单线）</b> ${statusPill}${pausePill}
    <span class="muted">直连 <code>${h(activeMosVer)}</code>（不走旧兑现层 b）；实盘口径 ${h((S.sides||[]).join("/")||"—")} ≥ ${pct(S.min_edge)}，影子口径 ${h((S.shadow_sides||[]).join("/")||"—")} ≥ ${pct(S.shadow_min_edge)}；当地 ${h(hrWin)}h；单腿 ${usd(S.stake_min_usdc)}–${usd(S.stake_max_usdc)}（名义上限 ${usd(S.max_leg_notional_usdc)}），GTD ${h(S.rung_horizon_seconds)}s，午后锁顶吃单 ${S.cool_lock_taker_enabled?"开":"关"}；单站日 ≤ ${usd(S.max_station_day_usdc)} / ${h(S.max_legs_per_station_day)} 腿，全线日 ≤ ${usd(S.max_daily_cost_usdc)}。</span>
    <div class="muted">${fmtRcpt("周期头",RT.head_receipt)} · ${fmtRcpt("周期尾",RT.tail_receipt)} · 心跳 ${h(RT.daemon_heartbeat_at||"—")}${RT.daemon_stopped_at?` · 停止 ${h(RT.daemon_stopped_at)}`:""}</div></div>`;

  if(!E.available || !E.total){
    return head+`<div class="card muted" style="margin-top:8px">暂无 <code>mos_v3_maker_lane_evaluation</code> 评估记录（表尚未写入或当前 0 行）。</div>`;
  }

  const slices=T.by_slice||[];
  const byKey=Object.fromEntries(slices.map(s=>[s.slice,s]));
  const liveAll=byKey.shadow_live_all||{};
  const obs58=byKey.shadow_yes_5_8c||{};
  const noSlice=byKey.shadow_no_side||{};
  const vers=T.by_version||[];
  const topVer=vers[0]||null;

  const totals=`<div class="grid g3" style="margin-top:8px">
    ${tile("影子记录 / 站日 / 后验信封",`${E.shadow_rows} / ${E.station_days} / ${E.envelopes}`,`总评估 ${E.total} 行（${E.stations} 站）· 实盘发单 ${E.live_sent_rows} · 最近 ${h(E.last_at_utc||"—")}`)}
    ${tile("实盘口径（YES ≥8¢ + 锁顶）",`${liveAll.unique_legs??0} 腿 / ${liveAll.rows??0} 行`,`已结算 ${liveAll.settled_legs??0} 腿 · 命中 ${liveAll.settled_legs?pct(liveAll.hit_rate):"—"} · 挂价 ROI ${liveAll.maker_roi!=null?sPct(liveAll.maker_roi):"—"} · 卖一 ROI ${liveAll.taker_roi!=null?sPct(liveAll.taker_roi):"—"}`)}
    ${tile("观察切片（YES 5–8¢ / NO 侧）",`${obs58.unique_legs??0} / ${noSlice.unique_legs??0} 腿`,`YES 5–8¢ 挂价 ROI ${obs58.maker_roi!=null?sPct(obs58.maker_roi):"—"} · NO 侧挂价 ROI ${noSlice.maker_roi!=null?sPct(noSlice.maker_roi):"—"}`)}
    ${tile("平均优势 edge / 价差",`${pct(E.avg_edge)} / ${p3(E.avg_spread)}`,`中位 edge ${pct(E.median_edge)} · 盘口平均年龄 ${E.avg_book_age_s==null?"—":Math.round(+E.avg_book_age_s)+"s"}`)}
    ${tile("盘口顶档深度（买一 / 卖一）",`${n2(E.avg_bid_depth)} / ${n2(E.avg_ask_depth)}`,`单位：股；按评估行统计`)}
    ${tile("版本分段（最新在先）",`${topVer?h(topVer.posterior_version):"—"} (${topVer?topVer.total_rows:0} 行)`,`共 ${vers.length} 个版本；最新去重实盘口径 ${topVer?topVer.unique_legs:0} 腿`)}
  </div>`;

  const sliceRows=slices.map(s=>`<tr><td>${h(s.label)}</td><td class="mono">${h(s.rows)} / ${h(s.unique_legs)}</td>
    <td class="mono">${h(s.settled_legs)} (${h(s.wins)})</td><td class="mono">${s.settled_legs?pct(s.hit_rate):"—"}</td>
    <td class="mono">${pct(s.avg_edge)}</td><td class="mono">${p3(s.avg_spread)}</td>
    <td class="mono ${s.maker_pnl_usdc>0?"up":(s.maker_pnl_usdc<0?"down":"muted")}">${s.settled_legs?`${sUsd(s.maker_pnl_usdc)} (${sPct(s.maker_roi)})`:"—"}</td>
    <td class="mono ${s.taker_pnl_usdc>0?"up":(s.taker_pnl_usdc<0?"down":"muted")}">${s.taker_legs?`${sUsd(s.taker_pnl_usdc)} (${sPct(s.taker_roi)})`:"—"}</td></tr>`).join("");
  const sliceCard=`<div class="card"><b>按口径切片（首笔去重；挂价全成=上界，卖一吃单=下界参考）</b>
    ${sliceRows?`<div class="scroll" style="min-width:0;max-width:100%"><table><thead><tr><th>口径</th><th>行 / 腿</th><th>结算(赢)</th><th>命中率</th><th>均 edge</th><th>均价差</th><th>挂价盈亏 (ROI)</th><th>卖一盈亏 (ROI)</th></tr></thead><tbody>${sliceRows}</tbody></table></div>`:"<div class='muted'>—</div>"}</div>`;

  const evRows=(T.by_evidence_mode||[]).map(m=>`<tr><td>${h(m.evidence_mode)}</td><td class="mono">${h(m.shadow_rows)}</td><td class="mono">${h(m.unique_legs)}</td>
    <td class="mono">${h(m.settled_legs)}</td><td class="mono">${m.settled_legs?pct(m.hit_rate):"—"}</td>
    <td class="mono ${m.maker_pnl_usdc>0?"up":(m.maker_pnl_usdc<0?"down":"muted")}">${m.settled_legs?`${sUsd(m.maker_pnl_usdc)} (${sPct(m.maker_roi)})`:"—"}</td></tr>`).join("");
  const verRows=vers.map(v=>`<tr><td class="mono">${h(v.posterior_version)}</td><td class="mono">${h(v.total_rows)} / ${h(v.unique_legs)}</td>
    <td class="mono">${h(v.settled_legs)}</td><td class="mono">${v.settled_legs?pct(v.hit_rate):"—"}</td>
    <td class="mono ${v.maker_pnl_usdc>0?"up":(v.maker_pnl_usdc<0?"down":"muted")}">${v.settled_legs?`${sUsd(v.maker_pnl_usdc)} (${sPct(v.maker_roi)})`:"—"}</td>
    <td class="mono">${h((v.last_at_utc||"").slice(5,16))}</td></tr>`).join("");
  const evAndVerCard=`<div class="card"><b>按证据模式切片（实盘口径）</b>
    ${evRows?`<div class="scroll" style="min-width:0;max-width:100%"><table><thead><tr><th>证据模式</th><th>影子行</th><th>去重腿</th><th>结算</th><th>命中</th><th>挂价盈亏 (ROI)</th></tr></thead><tbody>${evRows}</tbody></table></div>`:"<div class='muted'>—</div>"}
    <div style="margin-top:10px"><b>按版本分段</b></div>
    ${verRows?`<div class="scroll" style="min-width:0;max-width:100%"><table><thead><tr><th>后验版本</th><th>行 / 腿</th><th>结算</th><th>命中</th><th>挂价盈亏 (ROI)</th><th>最新时间</th></tr></thead><tbody>${verRows}</tbody></table></div>`:"<div class='muted'>—</div>"}</div>`;

  const dayRows=(T.by_day||[]).map(d=>`<tr><td class="mono">${h(d.event_date)}</td><td class="mono">${h(d.shadow_rows)}</td>
    <td class="mono">${h(d.live_eligible_legs)}</td><td class="mono">${h(d.yes_5_8c_legs)}</td><td class="mono">${h(d.no_legs)}</td>
    <td class="mono">${h(d.settled_legs)} (${h(d.wins)})</td>
    <td class="mono ${d.maker_pnl_usdc>0?"up":(d.maker_pnl_usdc<0?"down":"muted")}">${d.settled_legs?`${sUsd(d.maker_pnl_usdc)} (${sPct(d.maker_roi)})`:"—"}</td>
    <td class="mono ${d.taker_pnl_usdc>0?"up":(d.taker_pnl_usdc<0?"down":"muted")}">${d.settled_legs&&d.taker_roi!=null?`${sUsd(d.taker_pnl_usdc)} (${sPct(d.taker_roi)})`:"—"}</td></tr>`).join("");
  const dayCard=`<div class="card"><b>按事件日汇总（近 30 天，实盘口径去重腿）</b>
    ${dayRows?`<div class="scroll" style="min-width:0;max-width:100%;max-height:360px"><table><thead><tr><th>事件日</th><th>影子行</th><th>实盘腿</th><th>5–8¢</th><th>NO腿</th><th>结算(赢)</th><th>挂价盈亏 (ROI)</th><th>卖一盈亏 (ROI)</th></tr></thead><tbody>${dayRows}</tbody></table></div>`:"<div class='muted'>—</div>"}</div>`;

  const refRows=(E.refusals||[]).map(r=>`<tr><td class="mono">${h(r.reason)}</td><td class="mono">${h(r.count)}</td></tr>`).join("");
  const refCard=`<div class="card"><b>标签 / 拦截原因分布</b>
    ${refRows?`<div class="scroll" style="min-width:0;max-width:100%;max-height:360px"><table><thead><tr><th>标签 / 原因</th><th>行</th></tr></thead><tbody>${refRows}</tbody></table></div>`:"<div class='muted'>—</div>"}</div>`;

  const badge=r=>{
    const txt=r.refusal||(r.sent?"sent":"—");
    if(r.refusal==="shadow_only") return `<span class="pill green">${h(txt)}</span>`;
    if(r.refusal==="shadow_only:below_min_edge"||r.refusal==="shadow_only:side_disabled") return `<span class="pill amber">${h(txt)}</span>`;
    return `<span class="pill">${h(txt)}</span>`;
  };
  const recRows=(T.recent||[]).map(r=>`<tr><td class="mono">${h((r.evaluated_at_utc||"").slice(5,19))}</td><td>${h(r.station_id)}</td>
    <td class="mono">${h(r.event_date)}</td><td class="mono">${r.local_hour==null?"—":String(r.local_hour).padStart(2,"0")+"h"}</td>
    <td>${h(r.bucket)}</td><td>${h(r.side)} · ${h(r.execution_mode==="TAKER_FOK"?"吃单":"挂单")}</td>
    <td class="mono">${h(r.evidence_mode||"—")}</td>
    <td class="mono">${p3(r.model_p)} / ${p3(r.market_q)}</td>
    <td class="mono">${p3(r.bid)} / ${p3(r.ask)} (${n2(r.bid_depth_shares)}/${n2(r.ask_depth_shares)})</td>
    <td class="mono">${p3(r.price)}</td><td class="mono">${pct(r.edge)}</td>
    <td class="mono">${n2(r.shares)} / ${usd(r.cost_usdc)}</td>
    <td>${h(r.book_source||"—")} · ${r.book_age_seconds==null?"—":Math.round(+r.book_age_seconds)+"s"}</td>
    <td>${badge(r)}</td>
    <td>${r.settled_bucket?`${h(r.settled_bucket)} ${r.hit?"<span class='pill green'>中</span>":"<span class='pill red'>未</span>"}`:"未结算"}</td>
    <td class="mono ${r.maker_pnl_usdc==null?"muted":((+r.maker_pnl_usdc)>=0?"up":"down")}">${r.maker_pnl_usdc==null?"—":sUsd(r.maker_pnl_usdc)} / ${r.taker_pnl_usdc==null?"—":sUsd(r.taker_pnl_usdc)}</td></tr>`).join("");
  const recTable=`<details style="margin-top:8px;min-width:0;max-width:100%" open><summary>最近影子评估明细（${(T.recent||[]).length} 行，最新在上）</summary>
    ${recRows?`<div class="scroll" style="min-width:0;max-width:100%;max-height:520px"><table><thead><tr><th>时间(UTC)</th><th>站</th><th>事件日</th><th>当地时</th><th>桶</th><th>边 / 模式</th><th>证据</th><th>模型p / 市场q</th><th>买一 / 卖一 (深度)</th><th>挂价</th><th>edge</th><th>股 / 成本</th><th>盘口源 / 年龄</th><th>标签</th><th>结算桶</th><th>挂价 / 卖一盈亏</th></tr></thead><tbody>${recRows}</tbody></table></div>`:"<div class='muted'>暂无明细。</div>"}</details>`;

  return head+totals+`<div class="grid g2" style="margin-top:8px">${sliceCard}${evAndVerCard}</div>`
    +`<div class="grid g2" style="margin-top:8px">${dayCard}${refCard}</div>`+recTable;
}

function obsVsFcShiftLane(){
  const T=D.obs_vs_fc_shift_lane||{};
  const HT=D.seb_edge_stop_lane||{};
  if(!T.available && !HT.available) return `<div class="muted">在役执行策略读数尚未生成，等待刷新。</div>`;
  const S=T.settings||{}, RT=T.runtime||{}, E=T.evaluations||{};
  const HS=HT.settings||{}, HRT=HT.runtime||{}, HE=HT.evaluations||{}, HX=HT.exits||{};
  const usd=v=>v==null?"—":"$"+(+v).toFixed(2);
  const sUsd=v=>v==null?"—":((+v)>=0?"+":"-")+"$"+Math.abs(+v).toFixed(2);
  const pct=v=>v==null?"—":((+v)*100).toFixed(1)+"%";
  const sPct=v=>v==null?"—":((+v)>=0?"+":"")+((+v)*100).toFixed(1)+"%";
  const p3=v=>v==null?"—":(+v).toFixed(3);
  const s2=v=>v==null?"—":((+v)>=0?"+":"")+(+v).toFixed(2);
  const pnlCls=v=>v>0?"up":(v<0?"down":"muted");

  const enableB = S.enable_sub_lane_b !== false;
  const hasVarGateA = S.enable_p0_variance_precision_ratio_a === true;
  const coldCushSHA = (S.cold_upper_cushion_sigma_k_a != null && Number(S.cold_upper_cushion_sigma_k_a) > 0) ? Number(S.cold_upper_cushion_sigma_k_a) : 0;
  const statusPill = enableB
    ? (S.enabled ? `<span class="pill green">早盘A/双桶兜底 运行中</span>` : `<span class="pill red">早盘A/双桶兜底 已关闭</span>`)
    : (S.enabled ? `<span class="pill green">早盘偏移A 运行中</span><span class="pill">双桶兜底 已关停</span>` : `<span class="pill red">早盘偏移A 已关闭</span>`);
  const hybStatusPill=HT.available?(HS.enabled?`<span class="pill green">众数桶 运行中</span>`:`<span class="pill red">众数桶 已关闭</span>`):"";
  const pausePill=(RT.live_pause_present||HRT.live_pause_present)?`<span class="pill amber">急停生效</span>`:"";
  const fmtRcpt=(label,rc)=>rc?`${label} ${rc.state||"—"}（评${rc.evaluated??0}/对照${rc.shadow_controls??0}/发${rc.submitted??0}/成${rc.filled??0}）`:`${label} —`;
  const fmtHybRcpt=(label,rc)=>rc?`${label} ${rc.state||"—"}（评${rc.evaluated??0}/发${rc.submitted??0}/成${rc.filled??0}）`:`${label} —`;
  const minLeadA = S.min_seb_shift_lead_a != null ? Number(S.min_seb_shift_lead_a) : 0.0;
  const minKellyA = S.min_kelly_f_a != null ? Number(S.min_kelly_f_a) : 0.15;
  const minEdgeA = S.min_net_edge_a != null ? Number(S.min_net_edge_a) : 0.0;
  const maxAskA = S.max_ask_a != null ? Number(S.max_ask_a) : 0.76;
  const enableC = S.enable_sub_lane_c === true;
  const hrsSpan = (arr, def) => {
    const hs = Array.isArray(arr) && arr.length ? arr.map(Number).sort((a, b) => a - b) : def;
    return hs.length > 1 && hs[hs.length - 1] - hs[0] === hs.length - 1
      ? `${hs[0]}–${hs[hs.length - 1]}h` : hs.map(x => `${x}h`).join("/");
  };
  const minTauPosA = S.min_tau_pos_a != null ? Number(S.min_tau_pos_a) : 0.35;
  const minTauNegA = S.min_tau_neg_a != null ? Number(S.min_tau_neg_a) : 0.35;
  const maxTauA = S.max_tau_a != null ? Number(S.max_tau_a) : 0.50;
  const minTauB = S.min_tau_b != null ? Number(S.min_tau_b) : 0.45;
  const minKellyB = S.min_kelly_f_b != null ? Number(S.min_kelly_f_b) : 0.25;
  const usePureP1B = S.use_pure_p1_b !== false;
  const upperTailMaxB = S.max_upper_tail_prob_b != null ? Number(S.max_upper_tail_prob_b) : null;
  const forbidColdB = S.forbid_cold_underdog_b === true;
  const dedupLabel = !enableB
    ? "同轮双线独立并行：早盘偏移A + 众数桶车道（零跨线拦截 · 双桶兜底已关停）"
    : (S.dedup_mode === "decouple_a_yield_b"
      ? "同轮顺序 早盘偏移A → 众数桶车道 → 双桶兜底车道（A 与众数桶解耦 · 众数桶零OBS拦截 · 双桶兜底遇活跃众数桶让行 · A死桶解锁）"
      : (S.dedup_mode === "decouple_a_resonance_b"
        ? "早盘A与众数桶解耦 · 双桶兜底活仓同桶共振"
        : (S.dedup_mode || "活仓同桶共振/异桶互斥")));
  const s4LabelB = (upperTailMaxB != null || forbidColdB)
    ? `，上尾锁${upperTailMaxB != null ? `≤${(upperTailMaxB * 100).toFixed(0)}%` : ""}${forbidColdB ? "+禁冷腿倒挂" : ""}`
    : "";
  const disKH = HS.disagree_penalty_k != null ? Number(HS.disagree_penalty_k) : 0.0;
  const bModeH = String(HS.brake_mode || "p1_entropy_brake").toLowerCase();
  const bEntH = HS.brake_entropy_c != null ? Number(HS.brake_entropy_c) : 0.025;
  const bLamH = HS.brake_lcb_lambda != null ? Number(HS.brake_lcb_lambda) : 0.75;
  const bC0H = HS.brake_var_c0 != null ? Number(HS.brake_var_c0) : 0.06;
  const bC1H = HS.brake_center_c1 != null ? Number(HS.brake_center_c1) : 0.02;
  const brakeTagH = bModeH === "p1_entropy_brake"
    ? `P1_ENT(cH=${bEntH})`
    : (bModeH === "lcb_var_brake" ? `LCB_VAR06(λ=${bLamH}/c0=${bC0H}/c1=${bC1H})` : `P_exec(k=${disKH})`);
  const brakeFormulaH = bModeH === "p1_entropy_brake"
    ? `纯P1熵刹车: P_exec=max(0, P1−${bEntH}·H̃(P1))`
    : (bModeH === "lcb_var_brake"
      ? `Brake_LCB_VAR06: P_exec=max(0, min(P1, ${(1 - bLamH).toFixed(2)}P1+${bLamH.toFixed(2)}P_seb_cal)−(${bC0H}P1(1−P1)+${bC1H}d_c))`
      : `P_exec=max(0, P1−${disKH}·|P1−P_seb|)`);
  const minTauH = HS.min_entry_tau != null ? Number(HS.min_entry_tau) : 0.30;
  const maxH2pH = HS.max_entry_hours_to_peak != null ? Number(HS.max_entry_hours_to_peak) : 0.0;
  const fkKH = HS.falling_knife_low_px_k != null ? Number(HS.falling_knife_low_px_k) : 0.35;
  const kellyFloorH = HS.steady_min_kelly_f != null ? Number(HS.steady_min_kelly_f) : 0.28;
  const sizingLabel = (S.kelly_sizing_enabled === false && HS.kelly_sizing_enabled === false) ? "诚实平注（单笔旋钮直控）" : "单笔金额由旋钮封顶";
  const ruleEngVer=(typeof curP1Ver==="function"?curP1Ver():((typeof D!=="undefined"&&((D.model_version_scope&&D.model_version_scope.p1_posterior_version)||D.p0_mos_bayes_version))||"P1"));
  const ruleEngDesc = /^p0_seb_bayes_v(3[2-9]|[4-9]\d)/.test(String(ruleEngVer))
    ? `${ruleEngVer} (Stage-A 物理核 → Stage-B 纯NumPy PCHIP 串行更新)`
    : `${ruleEngVer} (Stage-A × SEB-BSM 融合)`;
  const h2pDescH = maxH2pH > 0 ? ` & h2p≤${maxH2pH}h` : "（无时钟硬限）";
  const bayesDomTipH = HS.require_bayes_product_dominance_1b ? " + 1B 0参贝叶斯乘积占优门" : "";
  const invTipH = HS.mode_inversion_1b_veto_to_2b
    ? (HS.mode_inversion_1b_bayes_kelly_bypass
      ? ` + 1B 0魔数盘口众数倒挂否决(转2B；π_Bayes≥${((1 - kellyFloorH) * 100).toFixed(0)}%且60m未跌直通)`
      : " + 1B 0魔数盘口众数倒挂否决(转2B)")
    : "";
  const tauSpanAH = minTauPosA === minTauNegA
    ? `τ∈[${minTauPosA}, ${maxTauA})`
    : `热τ∈[${minTauPosA},${maxTauA}) · 冷τ∈[${minTauNegA},${maxTauA})`;
  const isI1bSHA = S.p0_variance_cap_at_bucket_width_a === true;
  const noMin5TipA = S.taker_require_min_order_shares_a === false ? "，吃单免5股" : "，原生≥5股(可0.999提前回收)";
  const noOpenTipA = S.forbid_open_tail_bucket_a === true ? "，禁两端无界开口桶" : "";
  const coldCushTipA = coldCushSHA > 0 ? `，冷偏移上界安全垫 hi−μ_fut≥${coldCushSHA}·σ_fut` : "";
  const v2bMaxPairH = HS.max_pair_notional_usdc != null ? Number(HS.max_pair_notional_usdc) : 4.5;
  const v2bTipH = HS.enable_zero_magic_2b_v_bracket ? ` · 2B 0魔数V型均衡括号 B5a (P_weak≥max(P_out,f_K·P_strong), π_pair≥1−f_K, 注水等赔≤${usd(v2bMaxPairH)})` : "";
  const min5TipH = HS.min5_post_rounding_net_ev_filter ? " · 5股凑整条件赔付凯利守恒门(含0.999摩擦)" : "";
  const varTipA = hasVarGateA
    ? (isI1bSHA
        ? "，0参桶宽封顶连续方差精度比门 I-1b (g=min(1,min(σ²_P0+w²/12,w²)/σ²_fut), λ_A=0 零盘口收缩)"
        : "，0参 P0/日内方差精度比门 I-1a (g=min(1,σ²_P0/σ²_fut), λ_A=0 零盘口收缩)")
    : "";
  const ruleLineB = enableB
    ? `\n3) 双桶兜底车道（49 站，τ≥${minTauB}，${usePureP1B?"纯 P1 辅助补位，零 P_seb 耦合":"P_seb 纠缠双桶"}${S.allow_b_after_dead_a?"，A死桶解锁":""}）：遇活跃众数桶车道自动让行；相邻纠缠双腿（ask≥${p3(S.afternoon_min_leg_ask??0.15)}、总点差≤${p3(S.max_pair_spread_sum_b??0.24)}${s4LabelB}），合价 ≤ ${p3(S.afternoon_max_pair_cost??0.86)}，1-DOF 凯利 ≥ ${(minKellyB*100).toFixed(0)}%·(1−合价) + ${usePureP1B?"纯P1":"双模"}股数加权 EV ≥ +${((S.min_seb_pair_edge_b??0.04)*100).toFixed(0)}%（单腿 ≤ ${usd(S.afternoon_max_leg_notional_usdc ?? 4.5)} / 合计 ≤ ${usd(S.afternoon_max_pair_notional_usdc ?? 5.5)}）`
    : `\n3) 双桶兜底车道：已关停（历史订单保留于账本，新单由众数桶·2B 0魔数V型括号统一承接）`;
  const unitsAH = Array.isArray(S.allowed_units_a) ? S.allowed_units_a.map(u => String(u).trim().toUpperCase()).filter(Boolean) : ["C"];
  const scopeAH = (!unitsAH.length || (unitsAH.includes("C") && unitsAH.includes("F"))) ? "全 49 站 (°C+°F)" : (unitsAH.length === 1 && unitsAH[0] === "C" ? "37 °C 站" : `°${unitsAH.join("/°")} 站`);
  const ruleTip=`引擎 ${ruleEngDesc} · ${dedupLabel} · ${sizingLabel}：\n1) 早盘偏移A（${scopeAH}早盘 ${tauSpanAH}，P_seb 驱动，最先入场）：P_seb 众数偏离 P0均温桶（ΔP≥+${(minLeadA*100).toFixed(0)}%${varTipA}${coldCushTipA}${noOpenTipA}${noMin5TipA}），1-DOF 凯利 ≥ ${(minKellyA*100).toFixed(0)}%·(1−ask)${minEdgeA>0?` / 底线≥${(minEdgeA*100).toFixed(0)}%`:""}，卖一 ${p3(S.min_ask_a??0.01)}–${maxAskA.toFixed(2)}，点差 ≤ ${p3(S.max_spread_a??0.10)}，平注 ${usd(S.stake_usdc_a ?? 1)}；0 桶影子对照\n2) 众数桶车道（49 站，${brakeFormulaH}，零 Stage-A 耦合，dedup=${HS.dedup_mode||"none"} 零OBS拦截）：单一 τ≥${minTauH}${h2pDescH}，唯一连续方程 req=${(kellyFloorH*100).toFixed(0)}%·(1−ask) + ${fkKH}·跌刀·(1−ask)${bayesDomTipH}${invTipH}，众数桶·1B${HS.enable_2b_cover?` + 众数桶·2B(τ≥${HS.min_tau_2b??0.45}${v2bTipH})`:""}${min5TipH}（卖一 ${p3(HS.min_ask??0.01)}–${p3(HS.max_ask??0.76)}，点差≤${p3(HS.max_spread??0.10)}，平注 ${usd(HS.stake_usdc??3)}，≤${HS.max_entries_per_station_day??2}轮/站日），FAK 止损 ${HS.enable_stop_loss===false?"关":`开(${HS.stop_policy||"p1_bid_net"})`} · 止盈 ${HS.enable_overpriced_tp?"开":"关"}；止损/死桶下小时解锁第 2 轮${ruleLineB}`;
  const rtTip=`[${enableB ? "早盘A/双桶兜底" : "早盘偏移A"}] ${fmtRcpt("周期头",RT.head_receipt)} · ${fmtRcpt("周期尾",RT.tail_receipt)}\n[众数桶车道] ${fmtHybRcpt("周期头",HRT.head_receipt)} · ${fmtHybRcpt("周期尾",HRT.tail_receipt)}\n心跳 ${RT.daemon_heartbeat_at||HRT.daemon_heartbeat_at||"—"}`;
  const hbRaw=RT.daemon_heartbeat_at||HRT.daemon_heartbeat_at;
  const hbShort=hbRaw?String(hbRaw).slice(5,16).replace("T"," "):"—";
  const headTitleH = enableB
    ? "在役执行策略（早盘偏移A → 众数桶车道 → 双桶兜底车道）"
    : "在役执行策略（早盘偏移A · 0参方差精度比 + 众数桶车道 · 0魔数 1B/2B+止损）";
  const head=`<div class="os-head is-obs">
    <div class="os-head-top">
      <div class="os-head-title">
        <span class="os-head-kicker">策略板块</span>
        <h3 class="os-head-h">${headTitleH}</h3>
        ${statusPill}${hybStatusPill}${pausePill}
      </div>
      <div class="os-head-r muted" title="${attr(rtTip)}">心跳 <span class="mono">${h(hbShort)}</span> · 规则 ⓘ</div>
    </div>
    <div class="os-head-tags">
      <span class="os-tag" title="${attr(ruleTip)}">早盘偏移A · P_seb · ${tauSpanAH}${hasVarGateA ? ` · 0参方差精度比(${isI1bSHA ? "I-1b" : "I-1a"})·λ=0` : ""}${coldCushSHA > 0 ? ` · 冷上界≥${coldCushSHA}σ` : ""}${S.forbid_open_tail_bucket_a === true ? " · 禁开口桶" : ""}${S.taker_require_min_order_shares_a === false ? " · 免5股" : " · ≥5股可回收"} · 凯利≥${(minKellyA*100).toFixed(0)}% · 平注 ${usd(S.stake_usdc_a ?? 1)}</span>
      <span class="os-tag" title="${attr(ruleTip)}">众数桶 · ${brakeTagH} · τ≥${minTauH} · 凯利≥${(kellyFloorH*100).toFixed(0)}%${HS.require_bayes_product_dominance_1b?" · 1B乘积占优":""}${HS.mode_inversion_1b_veto_to_2b?(HS.mode_inversion_1b_bayes_kelly_bypass?" · 1B零魔数倒挂(π_Bayes不跌直通)":" · 1B零魔数倒挂门"):""}${HS.enable_zero_magic_2b_v_bracket?" · 2B零魔数V型括号(B5a·注水等赔)":""}${HS.min5_post_rounding_net_ev_filter?" · 5股净EV门":""} · 止损${HS.enable_stop_loss===false?"关":`开(${HS.stop_policy||"p1_bid_net"})`}</span>
      ${enableB ? `<span class="os-tag" title="${attr(ruleTip)}">双桶兜底 · ${usePureP1B?"纯P1让行":"双桶"} · τ≥${minTauB} · 合价≤${p3(S.afternoon_max_pair_cost)}${upperTailMaxB!=null?` · 上尾≤${(upperTailMaxB*100).toFixed(0)}%`:""}${forbidColdB?"·禁冷倒挂":""}</span>` : ""}
      ${enableC ? `<span class="os-tag" title="${attr(ruleTip)}">C ${hrsSpan(S.entry_local_hours_c,[14,15,16,17])}</span>` : ""}
    </div>
  </div>`;

  const hasObsEval = Boolean(E.available && E.total);
  const hasHybEval = Boolean(HE.available && HE.total);
  if(!hasObsEval && !hasHybEval){
    return head+`<div class="muted" style="margin-top:8px">暂无评估记录（等待 τ × h2p 物理准入窗口）。</div>`;
  }

  const subs=T.by_sub_lane||[];
  const byKey=Object.fromEntries(subs.map(s=>[s.key,s]));
  const subA=byKey.A_live||{}, subZ0=byKey.A_zone0_control||{}, subB=byKey.B_live||{}, subC=byKey.C_live||{};
  const hybModes=HT.by_mode||[];
  const hybByMode=Object.fromEntries(hybModes.map(m=>[m.key,m]));
  const mT1=hybByMode.TAKER_1B||{};

  const combEntries = (E.live_entries ?? 0) + (HE.live_entries ?? 0);
  const combSettled = (E.live_settled_entries ?? 0) + (HE.live_settled_entries ?? 0);
  const combWins = (E.live_wins ?? 0) + (HE.live_wins ?? 0);
  const combPending = (E.live_pending_entries ?? 0) + (HE.live_pending_entries ?? 0);
  const combPnl = (E.live_pnl_usdc != null || HE.live_pnl_usdc != null)
    ? Number(E.live_pnl_usdc || 0) + Number(HE.live_pnl_usdc || 0) : null;
  const lanePx = x => x ? (x.settled_entry_avg_price ?? x.entry_avg_price ?? x.avg_price ?? null) : null;
  const laneEv = x => {
    if(!x || !(x.settled_entries || x.settled_legs)) return null;
    if(x.ev_edge != null) return +x.ev_edge;
    const px = lanePx(x);
    return (x.hit_rate != null && px != null) ? (+x.hit_rate - +px) : null;
  };
  const laneEvUsd = x => {
    if(!x || !x.settled_entries) return null;
    if(x.ev_per_entry_usdc != null) return +x.ev_per_entry_usdc;
    return x.pnl_usdc != null ? (+x.pnl_usdc / x.settled_entries) : null;
  };
  const evTip = (x, label) => {
    const px = lanePx(x), ev = laneEv(x), evu = laneEvUsd(x);
    const parts = [];
    if(label) parts.push(label);
    if(x && x.hit_rate != null && px != null) parts.push(`票面 EV = 胜率(${pct(x.hit_rate)}) − 均价(${p3(px)}) = ${sPct(ev)}`);
    if(x && x.ev_per_share != null) parts.push(`按股实得 EV = ${sPct(x.ev_per_share)}/股`);
    if(evu != null) parts.push(`每笔实得 EV = ${sUsd(evu)}/笔`);
    if(x && x.entry_avg_price != null && x.avg_price != null && Math.abs(x.entry_avg_price - x.avg_price) > 0.0005){
      parts.push(`双桶组合均价 ${p3(x.entry_avg_price)}（单腿均价 ${p3(x.avg_price)}）`);
    }
    return parts.join(" · ");
  };
  const hybPx = HE.live_settled_entry_avg_price ?? HE.live_entry_avg_price ?? HE.live_avg_price ?? mT1.avg_price ?? null;
  const hybWr = HE.live_settled_entries ? ((HE.live_wins ?? 0) / HE.live_settled_entries) : null;
  const hybEv = HE.live_settled_entries
    ? (HE.live_ev_edge != null ? +HE.live_ev_edge : (hybWr != null && hybPx != null ? hybWr - (+hybPx) : null))
    : null;
  const hybEvUsd = HE.live_ev_per_entry_usdc != null ? +HE.live_ev_per_entry_usdc
    : (HE.live_settled_entries && HE.live_pnl_usdc != null ? (+HE.live_pnl_usdc / HE.live_settled_entries) : null);
  const obsPx = E.live_settled_entry_avg_price ?? E.live_entry_avg_price ?? E.live_avg_price ?? null;
  const combWr = combSettled > 0 ? combWins / combSettled : null;
  let combPxNum = 0, combPxDen = 0;
  if((E.live_settled_entries ?? 0) > 0 && obsPx != null){ combPxNum += (+obsPx) * E.live_settled_entries; combPxDen += E.live_settled_entries; }
  if((HE.live_settled_entries ?? 0) > 0 && hybPx != null){ combPxNum += (+hybPx) * HE.live_settled_entries; combPxDen += HE.live_settled_entries; }
  const combPx = combPxDen > 0 ? combPxNum / combPxDen : null;
  const combEv = (combWr != null && combPx != null) ? (combWr - combPx) : null;

  const kpi=(label,val,cls,sub)=>`<div class="os-kpi"><div class="os-kpi-l">${label}</div><div class="os-kpi-v mono ${cls||""}">${val}</div><div class="os-kpi-s">${sub}</div></div>`;
  const hybKpiVal = HE.live_settled_entries ? pct(hybWr) : (HE.live_entries ? `${HE.live_entries} 笔待结` : "—");
  const hybKpiSub = `${HE.live_entries??0} 笔 · 均价 ${p3(hybPx)} · EV <span class="${pnlCls(hybEv)}">${sPct(hybEv)}</span> · <span class="${pnlCls(HE.live_pnl_usdc)}">${HE.live_settled_entries?sUsd(HE.live_pnl_usdc):(HE.live_staked_usdc!=null?`在途 ${usd(HE.live_staked_usdc)}`:"—")}</span>`;
  const totals=`<div class="os-kpis">
    ${kpi(enableB ? "策略总盈亏（A+众数桶+兜底）" : "策略总盈亏（早盘A+众数桶）",sUsd(combPnl),pnlCls(combPnl),`${combEntries} 笔（胜 ${pct(combWr)} · 均价 ${p3(combPx)} · EV <span class="${pnlCls(combEv)}">${sPct(combEv)}</span>${combPending?` · 待${combPending}`:""}）`)}
    ${kpi(hasVarGateA ? `早盘偏移A · 0参方差精度比` : `早盘偏移A · P_seb单桶`,subA.settled_entries?pct(subA.hit_rate):"—","",`${subA.entries??0} 笔 · 均价 ${p3(lanePx(subA))} · EV <span class="${pnlCls(laneEv(subA))}">${sPct(laneEv(subA))}</span> · <span class="${pnlCls(subA.pnl_usdc)}">${sUsd(subA.pnl_usdc)}</span>`)}
    ${kpi(HS.enable_zero_magic_2b_v_bracket ? `众数桶车道 · 0魔数 1B/2B` : `众数桶车道 · 纯P1 1B/2B`,hybKpiVal,"",hybKpiSub)}
    ${(enableB || (subB.entries ?? 0) > 0) ? kpi(enableB ? `双桶兜底车道 · 纯P1双桶` : `双桶兜底 · 已关停(历史)`,subB.settled_entries?pct(subB.hit_rate):"—","muted",`${subB.entries??0} 笔 · 均价 ${p3(lanePx(subB))} · EV <span class="${pnlCls(laneEv(subB))}">${sPct(laneEv(subB))}</span> · <span class="${pnlCls(subB.pnl_usdc)}">${sUsd(subB.pnl_usdc)}</span>`) : ""}
    ${enableC ? kpi(`过峰C · ${hrsSpan(S.entry_local_hours_c,[14,15,16,17])}`,subC.settled_entries?pct(subC.hit_rate):"—","",`${subC.entries??0} 笔 · 均价 ${p3(lanePx(subC))} · EV <span class="${pnlCls(laneEv(subC))}">${sPct(laneEv(subC))}</span> · <span class="${pnlCls(subC.pnl_usdc)}">${sUsd(subC.pnl_usdc)}</span>`) : ""}
    ${kpi("早盘A 0桶对照",subZ0.settled_legs?pct(subZ0.hit_rate):"—","",`${subZ0.entries??0} 站日 · 均价 ${p3(lanePx(subZ0))} · EV <span class="${pnlCls(laneEv(subZ0))}">${sPct(laneEv(subZ0))}</span>`)}
  </div>`;

  const zRows=(T.by_zone||[]).map(z=>{const zpx=lanePx(z), zev=laneEv(z); return `<tr><td>${h(z.label)}${z.is_shadow?` <span class="pill amber">对照</span>`:""}</td>
    <td class="mono">${h(z.entries)}</td><td class="mono">${h(z.settled_legs)}(${h(z.wins)})</td>
    <td class="mono">${z.settled_legs?pct(z.hit_rate):"—"}</td><td class="mono" title="${attr(evTip(z, z.label))}">${p3(zpx)}</td>
    <td class="mono ${pnlCls(zev)}" title="${attr(evTip(z, z.label))}">${sPct(zev)}</td>
    <td class="mono ${pnlCls(z.pnl_usdc)}">${z.settled_legs?`${sUsd(z.pnl_usdc)} (${sPct(z.roi)})`:"—"}</td></tr>`;}).join("");
  const zoneCard=`<div class="os-box" style="margin-top:8px"><div class="os-box-t">五档信号归因</div>
    <div class="scroll"><table class="os-tab"><thead><tr><th>档位</th><th>笔</th><th>结(中)</th><th>胜率</th><th>均价</th><th>EV</th><th>盈亏 (ROI)</th></tr></thead><tbody>${zRows}</tbody></table></div></div>`;

  const dayRows=(T.by_day||[]).map(d=>`<tr><td class="mono">${h(d.event_date)}</td>
    <td class="mono">${enableC ? `${h(d.a_entries??0)}/${h(d.b_entries??0)}/${h(d.c_entries??0)}` : `${h(d.a_entries??0)}/${h(d.b_entries??0)}`}</td><td class="mono">${h(d.zone0_controls)}</td>
    <td class="mono">${h(d.live_settled_entries)}</td><td class="mono">${usd(d.live_cost_usdc)}</td>
    <td class="mono ${pnlCls(d.live_pnl_usdc)}">${d.live_settled_entries?`${sUsd(d.live_pnl_usdc)} (${sPct(d.live_roi)})`:"—"}</td>
    <td class="mono ${pnlCls(d.zone0_roi)}">${d.zone0_roi!=null?sPct(d.zone0_roi):"—"}</td></tr>`).join("");
  const dayCard=`<div class="os-box"><div class="os-box-t">近 30 天按日汇总</div>
    <div class="scroll" style="max-height:300px"><table class="os-tab"><thead><tr><th>日期</th><th>${enableC ? "A/B/C" : "A/B"}</th><th>对照</th><th>结算</th><th>成本</th><th>盈亏 (ROI)</th><th>对照ROI</th></tr></thead><tbody>${dayRows}</tbody></table></div></div>`;

  const buildDayAndRef = () => `<div style="margin-top:8px">${dayCard}</div>`;
  const dayAndRefSummary=`近 30 天按日汇总 <span class="muted">近 ${(T.by_day||[]).length} 日</span>`;
  const dayAndRef=typeof lazyDetails==="function"
    ? lazyDetails(dayAndRefSummary, buildDayAndRef, 'class="os-fold"')
    : `<details class="os-fold"><summary>${dayAndRefSummary}</summary>${buildDayAndRef()}</details>`;

  const verList = T.by_version || [];
  const verHistCount = Math.max(0, verList.length - 3);
  const verRows = verList.map((v, idx) => {
    const span=v.first_date&&v.last_date?(v.first_date===v.last_date?v.first_date.slice(5):`${v.first_date.slice(5)}–${v.last_date.slice(5)}`):"—";
    const vpx=lanePx(v), vevu=laneEvUsd(v);
    const histAttr = idx >= 3 ? ` data-ver-hist="1" hidden` : "";
    return `<tr${histAttr}><td class="mono">${h(v.version)}</td><td class="mono muted">${h(span)}</td>
      <td class="mono">${h(v.entries)}</td><td class="mono">${h(v.settled_entries)}(${h(v.wins)})</td>
      <td class="mono">${v.settled_entries?pct(v.hit_rate):"—"}</td><td class="mono" title="${attr(evTip(v, v.version))}">${p3(vpx)}</td>
      <td class="mono ${pnlCls(vevu)}" title="${attr(evTip(v, v.version))}"><b>${sUsd(vevu)}</b></td>
      <td class="mono">${usd(v.cost_usdc)}</td>
      <td class="mono ${pnlCls(v.pnl_usdc)}">${v.settled_entries?`${sUsd(v.pnl_usdc)} (${sPct(v.roi)})`:"—"}</td></tr>`;
  }).join("");
  const verToggleBtn = verHistCount > 0
    ? `<button type="button" class="os-blk-btn" data-hist-count="${verHistCount}" aria-expanded="false" onclick="toggleOsVerHist(this)">显示历史版本 (+${verHistCount})</button>`
    : "";
  const verCard=verRows?`<div class="os-box" data-ver-box="1" style="margin-top:8px"><div class="os-blk-head" style="margin-bottom:5px"><div class="os-box-t" style="margin-bottom:0">按版本统计盈亏${verHistCount>0?` <span class="muted" style="font-weight:400;font-size:11.5px">默认近 3 版</span>`:""}</div>${verToggleBtn}</div>
    <div class="scroll"><table class="os-tab"><thead><tr><th>规则版本</th><th>日期段</th><th>笔</th><th>结(中)</th><th>胜率</th><th>均价</th><th title="实盘总盈亏 ÷ 已结算笔数（悬停看票面/按股 EV）">每笔 EV</th><th>成本</th><th>盈亏 (ROI)</th></tr></thead><tbody>${verRows}</tbody></table></div></div>`:"";

  const blockersSection = renderLaneTopBlockers(T.top_blockers, HT.top_blockers);
  const dirSection = renderObsShiftDirCurves(T.direction_curves);
  const hybSection = HT.available
    ? `<div style="margin-top:12px;padding-top:10px;border-top:1px dashed var(--line,rgba(148,163,184,0.22))">${sebEdgeStopLane({embedded:true})}</div>`
    : "";
  return head+totals+blockersSection+dirSection+zoneCard+verCard+dayAndRef+hybSection;
}

const _osRoot = typeof window !== "undefined" ? window : globalThis;
_osRoot.toggleOsVerHist = function(btn){
  if(!btn || typeof btn.closest !== "function") return;
  const box = btn.closest("[data-ver-box]");
  if(!box) return;
  const rows = box.querySelectorAll('tr[data-ver-hist="1"]');
  const show = btn.getAttribute("aria-expanded") !== "true";
  rows.forEach(tr => { tr.hidden = !show; });
  btn.setAttribute("aria-expanded", show ? "true" : "false");
  btn.classList.toggle("on", show);
  const n = btn.getAttribute("data-hist-count") || rows.length;
  btn.textContent = show ? "收起历史版本" : `显示历史版本 (+${n})`;
};

_osRoot._osBlockerWin = "h12";
_osRoot.setOsBlockerWin = function(){
  _osRoot._osBlockerWin = "h12";
  const host = typeof document !== "undefined" ? document.getElementById("os-lane-blockers-host") : null;
  if(host){
    const T = (typeof D !== "undefined" && D && D.obs_vs_fc_shift_lane) || {};
    const HT = (typeof D !== "undefined" && D && D.seb_edge_stop_lane) || {};
    const html = renderLaneTopBlockers(T.top_blockers, HT.top_blockers);
    if(html) host.outerHTML = html;
  }
};

function renderLaneTopBlockers(obsBlk, sebBlk){
  const ob = obsBlk || {}, sb = sebBlk || {};
  const bySub = ob.by_sub_lane || {};
  const obsCfgB = ((typeof D !== "undefined" && D && D.obs_vs_fc_shift_lane && D.obs_vs_fc_shift_lane.settings) || {});
  const enableBBlk = obsCfgB.enable_sub_lane_b !== false;
  const cards = [
    {key:"A", title: obsCfgB.enable_p0_variance_precision_ratio_a === true ? "早盘偏移A（0参方差精度比 · P_seb单桶）" : "早盘偏移A（P_seb 单桶）", cls:"", data:bySub.A_morning_1b || null, empty:"近 12 小时无阻断（不含0桶对照）"},
    {key:"SEB", title:"众数桶车道（纯P1 1B/2B）", cls:"is-hyb", data:sb.buy || null, empty:"近 12 小时无 BUY 下单阻断"},
    ...(enableBBlk ? [{key:"B", title:"双桶兜底车道（纯P1 双桶）", cls:"is-b", data:bySub.B_afternoon_2b || null, empty:"近 12 小时无阻断"}] : []),
  ].filter(c => c.data != null);
  if(!cards.length) return "";

  const win = "h12";
  const total12 = cards.reduce((acc, c) => acc + Number((((c.data || {}).windows || {})[win] || {}).total || 0), 0);
  const winBadge = `<span class="os-blk-btn on" aria-label="阻断统计时间窗">近 12 小时 <span class="mono">${total12}</span></span>`;

  const renderCard = c => {
    const wData = ((c.data || {}).windows || {})[win] || {total:0, station_days:0, items:[]};
    const items = Array.isArray(wData.items) ? wData.items.slice(0, 5) : [];
    const body = items.length ? `<div class="os-blk-list">${items.map((it, idx) => {
      const pctNum = Math.max(0, Math.min(100, Number(it.share || 0) * 100));
      const tip = `${it.label} (${it.code})\n次数：${it.count}（占本车道 ${pctNum.toFixed(1)}%）· 涉及 ${it.station_days ?? 0} 站日\n最近原值：${it.sample || it.code}`;
      return `<div class="os-blk-item" title="${attr(tip)}">
        <div class="os-blk-row">
          <span class="os-blk-left"><span class="os-blk-rk${idx===0?" top1":""}">${idx+1}</span><span class="os-blk-lbl">${h(it.label || it.code)}</span></span>
          <span class="os-blk-val mono"><b>${h(it.count)}</b> · ${pctNum.toFixed(0)}% · ${h(it.station_days ?? 0)}日</span>
        </div>
        <div class="os-blk-track"><div class="os-blk-fill" style="width:${Math.max(2, pctNum).toFixed(1)}%"></div></div>
      </div>`;
    }).join("")}</div>` : `<div class="muted" style="font-size:11.5px;padding:6px 0">${h(c.empty)}</div>`;
    const meta = wData.total ? `${wData.total} 次 · ${wData.station_days ?? 0} 站日` : "0 次";
    return `<div class="os-blk-card ${c.cls}">
      <div class="os-blk-ch"><span class="os-blk-cn">${h(c.title)}</span><span class="os-blk-cm mono">${h(meta)}</span></div>
      ${body}
    </div>`;
  };

  const fmtSkipped = (prefix, list) => {
    const arr = Array.isArray(list) ? list.slice(0, 5) : [];
    if(!arr.length) return "";
    const tip = arr.map(x => `${x.label} (${x.code}) ×${x.count}`).join(" · ");
    const short = arr.slice(0, 3).map(x => `${h(x.label)} <b class="mono">×${h(x.count)}</b>`).join(" · ");
    return `<span title="${attr(tip)}">${h(prefix)}：${short}${arr.length > 3 ? ` <span class="muted">等${arr.length}项</span>` : ""}</span>`;
  };
  const skipParts = [
    fmtSkipped("偏移/辅助线本轮前置跳过", ob.latest_skipped),
    fmtSkipped("众数桶车道本轮前置跳过", sb.latest_skipped),
  ].filter(Boolean);
  const foot = skipParts.length ? `<div class="os-blk-foot">${skipParts.join("")}</div>` : "";

  return `<div id="os-lane-blockers-host" class="os-box os-blk-wrap">
    <div class="os-blk-head">
      <div class="os-blk-title">各车道阻断下单 Top 5 <span class="muted" style="font-weight:400;font-size:11.5px">按原因归并 · 含次数 / 占比 / 涉及站日（悬停看原值样例）</span></div>
      <div class="os-blk-tabs" role="group" aria-label="阻断统计时间窗">${winBadge}</div>
    </div>
    <div class="os-blk-grid3">${cards.map(renderCard).join("")}</div>
    ${foot}
  </div>`;
}

_osRoot._osDirMode = _osRoot._osDirMode || "vs_p0";
_osRoot.setOsDirMode = function(mode){
  _osRoot._osDirMode = mode === "vs_mkt" ? "vs_mkt" : "vs_p0";
  const host = typeof document !== "undefined" ? document.getElementById("os-dir-curves-host") : null;
  if(host){
    const T = (typeof D !== "undefined" && D && D.obs_vs_fc_shift_lane) || {};
    const html = renderObsShiftDirCurves(T.direction_curves);
    if(html) host.outerHTML = html;
  }
};

function renderObsShiftDirCurves(DC){
  if(!DC) return "";
  const mode = _osRoot._osDirMode === "vs_mkt" ? "vs_mkt" : "vs_p0";
  const byDate = Array.isArray(DC.by_date) ? DC.by_date : [];
  const byHour = Array.isArray(DC.by_hour) ? DC.by_hour : [];
  if(!byDate.length && !byHour.length) return "";
  const sum = (DC.summary && DC.summary[mode]) || {};
  const obsCfgDir = ((typeof D !== "undefined" && D && D.obs_vs_fc_shift_lane && D.obs_vs_fc_shift_lane.settings) || {});
  const enableBDir = obsCfgDir.enable_sub_lane_b !== false;
  const enableC = obsCfgDir.enable_sub_lane_c === true;
  const seriesDefs = [
    {code:"A", name:"早盘偏移A (P_seb单桶)", color:"#38bdf8", target_p0:0.70, target_mkt:0.60},
    ...(enableBDir ? [{code:"B", name:"双桶兜底车道 (纯P1双桶)", color:"#34d399", target_p0:0.85, target_mkt:0.75}] : []),
    ...(enableC ? [{code:"C", name:"过峰C (0桶)", color:"#f59e0b", target_p0:0.90, target_mkt:0.80}] : []),
  ];

  const buildSvg = (rows, xLabelFn, emptyMsg, minN = 1) => {
    const validRows = rows.filter(row => seriesDefs.some(s => {
      const c = row[mode] && row[mode][s.code];
      return c && c.rate != null && (c.n || 0) >= minN;
    }));
    if(!validRows.length) return `<div class="muted" style="padding:12px 0">${emptyMsg}</div>`;
    const W = 520, H = 186, pL = 38, pR = 44, pT = 14, pB = 26;
    const innerW = W - pL - pR, innerH = H - pT - pB;
    const n = validRows.length;
    const xAt = i => n <= 1 ? (pL + innerW / 2) : (pL + (i / (n - 1)) * innerW);
    const yAt = r => pT + innerH * (1 - Math.max(0, Math.min(1, r)));

    const grid = [0, 0.25, 0.5, 0.75, 1.0].map(v => {
      const y = yAt(v).toFixed(1);
      const dash = v === 0.5 ? `stroke-dasharray="4 3" stroke="rgba(148,163,184,0.45)"` : `stroke="rgba(148,163,184,0.14)"`;
      return `<line x1="${pL}" y1="${y}" x2="${W - pR}" y2="${y}" ${dash} stroke-width="1"/>`
        + `<text x="${pL - 6}" y="${(+y + 3).toFixed(1)}" text-anchor="end" fill="#94a3b8" font-size="10">${Math.round(v * 100)}%</text>`;
    }).join("");

    const targetLines = seriesDefs.map(s => {
      const tv = mode === "vs_mkt" ? s.target_mkt : s.target_p0;
      const y = yAt(tv).toFixed(1);
      return `<line x1="${pL}" y1="${y}" x2="${W - pR}" y2="${y}" stroke="${s.color}" stroke-opacity="0.55" stroke-dasharray="3 3" stroke-width="1"/>`
        + `<text x="${W - pR + 4}" y="${(+y + 3).toFixed(1)}" text-anchor="start" fill="${s.color}" fill-opacity="0.85" font-size="9.5">${s.code} ${Math.round(tv * 100)}%</text>`;
    }).join("");

    const maxTicks = 7;
    const step = Math.max(1, Math.ceil(n / maxTicks));
    const xTicks = validRows.map((row, i) => {
      if(i !== 0 && i !== n - 1 && i % step !== 0) return "";
      const x = xAt(i).toFixed(1);
      return `<text x="${x}" y="${H - 6}" text-anchor="middle" fill="#94a3b8" font-size="10">${h(xLabelFn(row))}</text>`;
    }).join("");

    const linesAndDots = seriesDefs.map(s => {
      const pts = [];
      const dots = [];
      validRows.forEach((row, i) => {
        const cell = row[mode] && row[mode][s.code];
        if(!cell || cell.rate == null || (cell.n || 0) < minN) return;
        const x = xAt(i), y = yAt(cell.rate);
        pts.push(`${x.toFixed(1)},${y.toFixed(1)}`);
        const tip = `${xLabelFn(row)} · ${s.name}: ${(cell.rate * 100).toFixed(1)}% (${cell.hit}/${cell.n})`;
        dots.push(`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.2" fill="${s.color}" stroke="#0f172a" stroke-width="1"><title>${h(tip)}</title></circle>`);
      });
      const poly = pts.length >= 2
        ? `<polyline fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="${pts.join(" ")}"/>`
        : "";
      return poly + dots.join("");
    }).join("");

    return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">${grid}${targetLines}${xTicks}${linesAndDots}</svg>`;
  };

  const legend = seriesDefs.map(s => {
    const c = sum[s.code] || {};
    const stat = c.n ? `${(c.rate * 100).toFixed(1)}% (${c.hit}/${c.n})` : "—";
    return `<span style="display:inline-flex;align-items:center;gap:5px;margin-right:12px;font-size:11px">`
      + `<span style="width:9px;height:9px;border-radius:50%;background:${s.color};display:inline-block"></span>`
      + `<span>${s.name} <b class="mono">${stat}</b></span></span>`;
  }).join("");

  const btnStyle = active => active
    ? `background:rgba(56,189,248,0.18);border:1px solid #38bdf8;color:#e0f2fe;border-radius:4px;padding:2px 8px;font-size:11px;cursor:pointer`
    : `background:transparent;border:1px solid rgba(148,163,184,0.3);color:#94a3b8;border-radius:4px;padding:2px 8px;font-size:11px;cursor:pointer`;

  const headerBar = `<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:6px">`
    + `<div>${legend}</div>`
    + `<div style="display:flex;gap:6px">`
    + `<button type="button" style="${btnStyle(mode==="vs_p0")}" onclick="setOsDirMode('vs_p0')">相对预报 P0_mu</button>`
    + `<button type="button" style="${btnStyle(mode==="vs_mkt")}" onclick="setOsDirMode('vs_mkt')">相对市场 MKT_mu</button>`
    + `</div></div>`;

  const dateSvg = buildSvg(byDate, r => String(r.date || "").slice(5), "暂无按日结算样本（需单日 ≥ 5 站）", 5);
  const hourSvg = buildSvg(byHour, r => `${String(r.hour).padStart(2, "0")}h`, "暂无按小时结算样本", 3);

  return `<div id="os-dir-curves-host" style="margin-top:8px">${headerBar}`
    + `<div class="os-grid2">`
    + `<div class="os-box"><div class="os-box-t">实况偏离方向命中率 · 日期时间轴 <span class="muted">(${mode==="vs_p0"?"vs P0_mu":"vs MKT_mu"} · n≥5)</span></div>${dateSvg}</div>`
    + `<div class="os-box"><div class="os-box-t">实况偏离方向命中率 · 小时时间轴 <span class="muted">(当地小时 · n≥3)</span></div>${hourSvg}</div>`
    + `</div></div>`;
}

function sebEdgeStopLane(opts){
  const embedded = Boolean(opts && opts.embedded);
  const T=D.seb_edge_stop_lane||{};
  if(!T.available) return embedded ? "" : `<div class="muted">众数桶车道读数尚未生成，等待刷新。</div>`;
  const S=T.settings||{}, RT=T.runtime||{}, E=T.evaluations||{}, X=T.exits||{};
  const usd=v=>v==null?"—":"$"+(+v).toFixed(2);
  const sUsd=v=>v==null?"—":((+v)>=0?"+":"-")+"$"+Math.abs(+v).toFixed(2);
  const pct=v=>v==null?"—":((+v)*100).toFixed(1)+"%";
  const sPct=v=>v==null?"—":((+v)>=0?"+":"")+((+v)*100).toFixed(1)+"%";
  const p3=v=>v==null?"—":(+v).toFixed(3);
  const pnlCls=v=>v>0?"up":(v<0?"down":"muted");

  const statusPill=S.enabled?`<span class="pill green">实盘运行中</span>`:`<span class="pill red">已关闭</span>`;
  const pausePill=RT.live_pause_present?`<span class="pill amber">急停生效</span>`:"";
  const fmtRcpt=(label,rc)=>rc?`${label} ${rc.state||"—"}（评${rc.evaluated??0}/发${rc.submitted??0}/成${rc.filled??0}）`:`${label} —`;
  const disK = S.disagree_penalty_k != null ? Number(S.disagree_penalty_k) : 0.0;
  const bModeS = String(S.brake_mode || "p1_entropy_brake").toLowerCase();
  const bEntS = S.brake_entropy_c != null ? Number(S.brake_entropy_c) : 0.055;
  const bLamS = S.brake_lcb_lambda != null ? Number(S.brake_lcb_lambda) : 0.75;
  const bC0S = S.brake_var_c0 != null ? Number(S.brake_var_c0) : 0.06;
  const bC1S = S.brake_center_c1 != null ? Number(S.brake_center_c1) : 0.02;
  const brakeFormulaS = bModeS === "p1_entropy_brake"
    ? `纯P1熵刹车: P_exec=max(0, P1−${bEntS}·H̃(P1))`
    : (bModeS === "lcb_var_brake"
      ? `Brake_LCB_VAR06: P_exec=max(0, min(P1, ${(1 - bLamS).toFixed(2)}P1+${bLamS.toFixed(2)}P_seb_cal)−(${bC0S}P1(1−P1)+${bC1S}d_c))`
      : `P_exec=max(0, P1−${disK}·|P1−P_seb|)`);
  const brakeBadgeS = bModeS === "p1_entropy_brake"
    ? `P1_ENT(cH=${bEntS})`
    : (bModeS === "lcb_var_brake"
      ? `LCB_VAR06(λ=${bLamS}/c0=${bC0S}/c1=${bC1S})`
      : `P_exec=P1−${disK}|Δ|`);
  const minTauE = S.min_entry_tau != null ? Number(S.min_entry_tau) : 0.30;
  const maxH2pE = S.max_entry_hours_to_peak != null ? Number(S.max_entry_hours_to_peak) : 0.0;
  const fkK = S.falling_knife_low_px_k != null ? Number(S.falling_knife_low_px_k) : 0.35;
  const kellyF = S.steady_min_kelly_f != null ? Number(S.steady_min_kelly_f) : 0.28;
  const spFreeS = S.spread_free_allowance != null ? Number(S.spread_free_allowance) : 0.04;
  const spKS = S.spread_penalty_k != null ? Number(S.spread_penalty_k) : 0.35;
  const h2pTagS = maxH2pE > 0 ? ` · h2p≤${maxH2pE}h` : " · 无时钟限";
  const stopTagS = S.enable_stop_loss === false ? "关" : `开(${S.stop_policy || "p1_bid_net"})`;
  const bayesDomLineS = S.require_bayes_product_dominance_1b ? " + 1B 0参贝叶斯乘积占优门" : "";
  const invLineS = S.mode_inversion_1b_veto_to_2b
    ? (S.mode_inversion_1b_bayes_kelly_bypass
      ? ` + 1B 0魔数盘口众数倒挂否决(转2B；π_Bayes≥${((1 - kellyF) * 100).toFixed(0)}%且60m未跌直通)`
      : " + 1B 0魔数盘口众数倒挂否决(转2B)")
    : "";
  const v2bLineS = S.enable_zero_magic_2b_v_bracket ? "\n2B 零魔数V型括号(B5a)：P_exec1+P_exec2 ≥ 1−f_K，min(P1,P2) ≥ max(P_out, f_K·max(P1,P2))，π_Bayes(B1∪B2) ≥ 1−f_K" : "";
  const min5LineS = S.min5_post_rounding_net_ev_filter ? " · 5股凑整条件赔付凯利守恒门(含0.999摩擦)" : "";
  const ruleTip=`众数桶车道（纯P1 0魔数单/双桶+止损 · ${S.rule||"seb_bsm_p1_mode_hybrid_v3"}） · ${brakeFormulaS} · 每站日最多 ${S.max_entries_per_station_day??2} 轮 · 日上限 ${usd(S.max_daily_cost_usdc)}\n准入：单一 τ≥${minTauE}${maxH2pE>0?` & h2p≤${maxH2pE}h`:""}（仅实测锁峰豁免） · 止损窗口：当地 ${(S.stop_local_hours||[7,22]).slice(0,1)}–${(S.stop_local_hours||[7,22]).slice(-1)}h\n执行：众数桶·1B${S.enable_2b_cover?` + 众数桶·2B (τ≥${S.min_tau_2b??0.45})`:""}（卖一 ${p3(S.min_ask)}–${p3(S.max_ask)}，点差≤${p3(S.max_spread??0.10)}，超 ${p3(spFreeS)} 扣 ${spKS}×，${S.kelly_sizing_enabled===false?"诚实平注":"上限"} ${usd(S.stake_usdc??3)}）\n1B 唯一连续方程：req = ${(kellyF*100).toFixed(0)}%·(1−ask) + ${fkK}·跌刀·(1−ask)${bayesDomLineS}${invLineS}${min5LineS}${v2bLineS}\n跨线编排：dedup=${S.dedup_mode||"none"}（零 OBS 拦截） · 止损 SELL_STOP(${stopTagS}) · 止盈 SELL_TP(${S.enable_overpriced_tp?"开":"关"})`;
  const rtTip=`${fmtRcpt("周期头",RT.head_receipt)}\n${fmtRcpt("周期尾",RT.tail_receipt)}\n心跳 ${RT.daemon_heartbeat_at||"—"}`;
  const hbShort=RT.daemon_heartbeat_at?String(RT.daemon_heartbeat_at).slice(5,16).replace("T"," "):"—";
  const l2p = (typeof D !== "undefined" && D && D.l2_eval_panel) || null;
  const l2a = (l2p && l2p.archiver) || {};
  const l2bt = (l2p && l2p.backtest) || {}, l2bc = l2bt.current || {}, l2bp = l2bt.previous || {};
  const l2j4 = l2bc.j4_act45_oos45 || {}, l2j4p = l2bp.j4_act45_oos45 || {};
  const l2BtTip = (l2bt.available && l2j4.pnl != null)
    ? `\n回测(在役站 OOS45): 联合 ${l2j4.pnl >= 0 ? "+" : "-"}$${Math.abs(l2j4.pnl).toFixed(2)} (${l2j4.roi}%)${l2j4p.pnl != null ? ` vs 上版 ${l2j4p.pnl >= 0 ? "+" : "-"}$${Math.abs(l2j4p.pnl).toFixed(2)}` : ""}`
    : "";
  const l2Tag = (l2p && l2p.available)
    ? `<span class="os-tag" style="color:${l2p.in_sync ? "#22c55e" : "#f59e0b"};border-color:${l2p.in_sync ? "rgba(34,197,94,.45)" : "rgba(245,158,11,.55)"}" title="${attr(`L2 评估面板: ${l2p.posterior_version || "—"} (${l2p.artifact_sha256_short || "—"})\n线上版本: ${l2p.live_posterior_version || "—"} (${l2p.live_sha256_short || "—"})\n${l2p.n_frames ?? "—"} 帧 / ${l2p.n_mp_books ?? "—"} 盘口 · fallback ${l2p.n_frames_fallback ?? "—"}\n构建于: ${l2p.built_at_utc || "—"}${l2BtTip}${l2a.available ? `\n实时归档: ${l2a.rows} 行 / ${l2a.slots} 槽 · 最新 ${l2a.last_slot_utc}` : ""}`)}">L2面板 ${l2p.in_sync ? "已同步" : "待重刷"}·${h(l2p.posterior_version || "—")}</span>`
    : "";
  const head=`<div class="os-head is-hyb">
    <div class="os-head-top">
      <div class="os-head-title">
        <span class="os-head-kicker">${embedded?"核心主线":"策略板块"}</span>
        <h3 class="os-head-h">${embedded?"核心主线 · 众数桶车道（纯P1 · 0魔数 1B/2B+止损）":"众数桶车道（纯P1 · 0魔数 1B/2B+止损）"}</h3>
        ${statusPill}${pausePill}
      </div>
      <div class="os-head-r muted" title="${attr(rtTip)}">众数桶周期 <span class="mono">${h(hbShort)}</span> · 规则 ⓘ</div>
    </div>
    <div class="os-head-tags">
      <span class="os-tag" title="${attr(ruleTip)}">${brakeBadgeS} · 平注 ${usd(S.stake_usdc??3)}</span>
      <span class="os-tag" title="${attr(ruleTip)}">τ≥${minTauE}${h2pTagS} · 凯利≥${(kellyF*100).toFixed(0)}% · 跌刀k=${fkK}</span>
      <span class="os-tag" title="${attr(ruleTip)}">1B${S.mode_inversion_1b_veto_to_2b?(S.mode_inversion_1b_bayes_kelly_bypass?"零魔数倒挂(π_Bayes不跌直通)":"零魔数倒挂门"):""}${S.require_bayes_product_dominance_1b?"·乘积占优":""}${S.enable_2b_cover ? (S.enable_zero_magic_2b_v_bracket ? " + 2B零魔数V型括号(B5a)" : " + 2B") : ""}${S.min5_post_rounding_net_ev_filter ? " · 5股净EV门" : ""}</span>
      <span class="os-tag" title="${attr(ruleTip)}">dedup=${S.dedup_mode||"none"} · 止损${stopTagS} / 止盈${S.enable_overpriced_tp?"开":"关"}</span>
      ${l2Tag}
    </div>
  </div>`;

  if(!E.available || !E.total){
    return head+`<div class="muted" style="margin-top:8px">暂无评估记录（等待 τ × h2p 物理准入窗口）。</div>`;
  }

  const modes=T.by_mode||[];
  const byMode=Object.fromEntries(modes.map(m=>[m.key,m]));
  const mT1=byMode.TAKER_1B||{}, mT2=byMode.TAKER_2B||{}, mMk=byMode.MAKER_1B||{};
  const sPx=x=>x?(x.settled_entry_avg_price??x.entry_avg_price??x.avg_price??null):null;
  const sEv=x=>{
    if(!x||!x.settled_entries) return null;
    if(x.ev_edge!=null) return +x.ev_edge;
    const px=sPx(x);
    return (x.hit_rate!=null&&px!=null)?(+x.hit_rate-+px):null;
  };
  const sEvUsd=x=>{
    if(!x||!x.settled_entries) return null;
    if(x.ev_per_entry_usdc!=null) return +x.ev_per_entry_usdc;
    return x.pnl_usdc!=null?(+x.pnl_usdc/x.settled_entries):null;
  };
  const sEvTip=(x,lbl)=>{
    const px=sPx(x), ev=sEv(x), evu=sEvUsd(x);
    const parts=[];
    if(lbl) parts.push(lbl);
    if(x&&x.hit_rate!=null&&px!=null) parts.push(`票面 EV = 胜率(${pct(x.hit_rate)}) − 均价(${p3(px)}) = ${sPct(ev)}`);
    if(x&&x.ev_per_share!=null) parts.push(`按股实得 EV = ${sPct(x.ev_per_share)}/股`);
    if(evu!=null) parts.push(`每笔实得 EV = ${sUsd(evu)}/笔`);
    return parts.join(" · ");
  };
  const ePx=E.live_settled_entry_avg_price??E.live_entry_avg_price??E.live_avg_price??null;
  const eWr=E.live_settled_entries?((E.live_wins??0)/E.live_settled_entries):null;
  const eEv=E.live_settled_entries?(E.live_ev_edge!=null?+E.live_ev_edge:(eWr!=null&&ePx!=null?eWr-+ePx:null)):null;
  const kpi=(label,val,cls,sub)=>`<div class="os-kpi"><div class="os-kpi-l">${label}</div><div class="os-kpi-v mono ${cls||""}">${val}</div><div class="os-kpi-s">${sub}</div></div>`;
  const totals=`<div class="os-kpis">
    ${kpi("实盘已实现盈亏",E.live_settled_entries?sUsd(E.live_pnl_usdc):"待结算",E.live_settled_entries?pnlCls(E.live_pnl_usdc):"muted",`${E.live_settled_entries?`胜 ${pct(eWr)} · 均价 ${p3(ePx)} · EV <span class="${pnlCls(eEv)}">${sPct(eEv)}</span>`:`${E.live_entries??0} 笔（投入 ${usd(E.live_staked_usdc)}）`}`)}
    ${kpi("TAKER_1B 单桶",mT1.settled_entries?pct(mT1.hit_rate):"—","",`${mT1.entries??0} 笔 · 均价 ${p3(sPx(mT1))} · EV <span class="${pnlCls(sEv(mT1))}">${sPct(sEv(mT1))}</span> · <span class="${pnlCls(mT1.pnl_usdc)}">${sUsd(mT1.pnl_usdc)}</span>`)}
    ${kpi("TAKER_2B 双桶",mT2.settled_entries?pct(mT2.hit_rate):"—","",`${mT2.entries??0} 笔（${mT2.filled_legs??0} 腿）${sPx(mT2)!=null?`· 均价 ${p3(sPx(mT2))} `:""}· <span class="${pnlCls(mT2.pnl_usdc)}">${sUsd(mT2.pnl_usdc)}</span>`)}
    ${S.enable_maker_wide ? kpi("MAKER_1B 挂单",mMk.settled_entries?pct(mMk.hit_rate):"—","",`${mMk.entries??0} 笔 · 均价 ${p3(sPx(mMk))} · EV <span class="${pnlCls(sEv(mMk))}">${sPct(sEv(mMk))}</span> · <span class="${pnlCls(mMk.pnl_usdc)}">${sUsd(mMk.pnl_usdc)}</span>`) : ""}
    ${kpi("止损 / 止盈",`${X.stop_filled??0} / ${X.tp_filled??0}`,"",`止损回收 ${usd(X.stop_proceeds_usdc)} · 止盈回收 ${usd(X.tp_proceeds_usdc)}`)}
  </div>`;

  const regRows=(T.by_regime||[]).map(g=>{const gpx=sPx(g), gev=sEv(g); return `<tr><td>${h(g.label)}</td><td class="mono">${h(g.entries)}</td>
    <td class="mono">${h(g.settled_entries)}(${h(g.wins)})</td><td class="mono">${g.settled_entries?pct(g.hit_rate):"—"}</td>
    <td class="mono" title="${attr(sEvTip(g, g.label))}">${p3(gpx)}</td>
    <td class="mono ${pnlCls(gev)}" title="${attr(sEvTip(g, g.label))}">${sPct(gev)}</td>
    <td class="mono ${pnlCls(g.pnl_usdc)}">${g.settled_entries?`${sUsd(g.pnl_usdc)} (${sPct(g.roi)})`:"—"}</td></tr>`;}).join("");
  const regCard=`<div class="os-box" style="margin-top:8px"><div class="os-box-t">物理相态事后归因 <span class="muted" style="font-weight:400;font-size:11.5px">现行执行为唯一连续凯利方程，零三态门槛</span></div>
    <div class="scroll"><table class="os-tab"><thead><tr><th>体制</th><th>笔</th><th>结(盈)</th><th>胜率</th><th>均价</th><th>EV</th><th>盈亏 (ROI)</th></tr></thead><tbody>${regRows}</tbody></table></div></div>`;

  const dayRows=(T.by_day||[]).map(d=>`<tr><td class="mono">${h(d.event_date)}</td>
    <td class="mono">${h(d.buy_entries??0)}</td><td class="mono">${h(d.stop_filled??0)}/${h(d.tp_filled??0)}</td>
    <td class="mono">${h(d.settled_entries??0)}(${h(d.wins??0)})</td><td class="mono">${usd(d.staked_usdc)}</td>
    <td class="mono ${pnlCls(d.pnl_usdc)}">${d.settled_entries?`${sUsd(d.pnl_usdc)} (${sPct(d.roi)})`:"—"}</td></tr>`).join("");
  const dayCard=`<div class="os-box"><div class="os-box-t">近 30 天按日汇总</div>
    <div class="scroll" style="max-height:300px"><table class="os-tab"><thead><tr><th>日期</th><th>买笔</th><th>损/盈</th><th>结(盈)</th><th>投入</th><th>盈亏 (ROI)</th></tr></thead><tbody>${dayRows}</tbody></table></div></div>`;

  const buildSebDayAndRef = () => `<div style="margin-top:8px">${dayCard}</div>`;
  const sebDayRefSummary=`近 30 天按日汇总 <span class="muted">近 ${(T.by_day||[]).length} 日</span>`;
  const dayAndRef=typeof lazyDetails==="function"
    ? lazyDetails(sebDayRefSummary, buildSebDayAndRef, 'class="os-fold"')
    : `<details class="os-fold"><summary>${sebDayRefSummary}</summary>${buildSebDayAndRef()}</details>`;

  const verList = T.by_version || [];
  const verHistCount = Math.max(0, verList.length - 3);
  const verRows = verList.map((v, idx) => {
    const span=v.first_date&&v.last_date?(v.first_date===v.last_date?v.first_date.slice(5):`${v.first_date.slice(5)}–${v.last_date.slice(5)}`):"—";
    const vpx=sPx(v), vevu=sEvUsd(v);
    const histAttr = idx >= 3 ? ` data-ver-hist="1" hidden` : "";
    return `<tr${histAttr}><td class="mono">${h(v.version)}</td><td class="mono muted">${h(span)}</td>
      <td class="mono">${h(v.entries)}</td><td class="mono">${h(v.settled_entries)}(${h(v.wins)})</td>
      <td class="mono">${v.settled_entries?pct(v.hit_rate):"—"}</td><td class="mono" title="${attr(sEvTip(v, v.version))}">${p3(vpx)}</td>
      <td class="mono ${pnlCls(vevu)}" title="${attr(sEvTip(v, v.version))}"><b>${sUsd(vevu)}</b></td>
      <td class="mono">${usd(v.cost_usdc)}</td>
      <td class="mono ${pnlCls(v.pnl_usdc)}">${v.settled_entries?`${sUsd(v.pnl_usdc)} (${sPct(v.roi)})`:"—"}</td></tr>`;
  }).join("");
  const verToggleBtn = verHistCount > 0
    ? `<button type="button" class="os-blk-btn" data-hist-count="${verHistCount}" aria-expanded="false" onclick="toggleOsVerHist(this)">显示历史版本 (+${verHistCount})</button>`
    : "";
  const verCard=verRows?`<div class="os-box" data-ver-box="1" style="margin-top:8px"><div class="os-blk-head" style="margin-bottom:5px"><div class="os-box-t" style="margin-bottom:0">按版本统计盈亏${verHistCount>0?` <span class="muted" style="font-weight:400;font-size:11.5px">默认近 3 版</span>`:""}</div>${verToggleBtn}</div>
    <div class="scroll"><table class="os-tab"><thead><tr><th>规则版本</th><th>日期段</th><th>笔</th><th>结(盈)</th><th>胜率</th><th>均价</th><th title="实盘总盈亏 ÷ 已结算笔数（悬停看票面/按股 EV）">每笔 EV</th><th>成本</th><th>盈亏 (ROI)</th></tr></thead><tbody>${verRows}</tbody></table></div></div>`:"";

  const hitSection = renderSebHitCurves(T.hit_curves);
  return head+totals+hitSection+regCard+verCard+dayAndRef;
}

_osRoot._sebHitMode = _osRoot._sebHitMode || "eval";
_osRoot.setSebHitMode = function(mode){
  _osRoot._sebHitMode = mode === "live" ? "live" : "eval";
  const host = typeof document !== "undefined" ? document.getElementById("seb-hit-curves-host") : null;
  if(host){
    const T = (typeof D !== "undefined" && D && D.seb_edge_stop_lane) || {};
    const html = renderSebHitCurves(T.hit_curves);
    if(html) host.outerHTML = html;
  }
};

function renderSebHitCurves(HC){
  if(!HC) return "";
  const mode = _osRoot._sebHitMode === "live" ? "live" : "eval";
  const byDate = Array.isArray(HC.by_date) ? HC.by_date : [];
  const byHour = Array.isArray(HC.by_hour) ? HC.by_hour : [];
  if(!byDate.length && !byHour.length) return "";
  const sum = (HC.summary && HC.summary[mode]) || {};
  const seriesDefs = [
    {code:"ALL", name:"全量合计", color:"#e2e8f0"},
    {code:"LOCK_CAP", name:"LOCK_CAP 过峰锁底", color:"#34d399"},
    {code:"STEADY", name:"STEADY 平稳", color:"#38bdf8"},
    {code:"SURGE_SWING", name:"SURGE_SWING 急变", color:"#f59e0b"},
  ];

  const buildSvg = (rows, xLabelFn, emptyMsg, minN = 1) => {
    const validRows = rows.filter(row => seriesDefs.some(s => {
      const c = row[mode] && row[mode][s.code];
      return c && c.rate != null && (c.n || 0) >= minN;
    }));
    if(!validRows.length) return `<div class="muted" style="padding:12px 0">${emptyMsg}</div>`;
    const W = 520, H = 186, pL = 38, pR = 16, pT = 14, pB = 26;
    const innerW = W - pL - pR, innerH = H - pT - pB;
    const n = validRows.length;
    const xAt = i => n <= 1 ? (pL + innerW / 2) : (pL + (i / (n - 1)) * innerW);
    const yAt = r => pT + innerH * (1 - Math.max(0, Math.min(1, r)));

    const grid = [0, 0.25, 0.5, 0.75, 1.0].map(v => {
      const y = yAt(v).toFixed(1);
      const dash = v === 0.5 ? `stroke-dasharray="4 3" stroke="rgba(148,163,184,0.45)"` : `stroke="rgba(148,163,184,0.14)"`;
      return `<line x1="${pL}" y1="${y}" x2="${W - pR}" y2="${y}" ${dash} stroke-width="1"/>`
        + `<text x="${pL - 6}" y="${(+y + 3).toFixed(1)}" text-anchor="end" fill="#94a3b8" font-size="10">${Math.round(v * 100)}%</text>`;
    }).join("");

    const maxTicks = 7;
    const step = Math.max(1, Math.ceil(n / maxTicks));
    const xTicks = validRows.map((row, i) => {
      if(i !== 0 && i !== n - 1 && i % step !== 0) return "";
      const x = xAt(i).toFixed(1);
      return `<text x="${x}" y="${H - 6}" text-anchor="middle" fill="#94a3b8" font-size="10">${h(xLabelFn(row))}</text>`;
    }).join("");

    const linesAndDots = seriesDefs.map(s => {
      const pts = [];
      const dots = [];
      validRows.forEach((row, i) => {
        const cell = row[mode] && row[mode][s.code];
        if(!cell || cell.rate == null || (cell.n || 0) < minN) return;
        const x = xAt(i), y = yAt(cell.rate);
        pts.push(`${x.toFixed(1)},${y.toFixed(1)}`);
        const tip = `${xLabelFn(row)} · ${s.name}: ${(cell.rate * 100).toFixed(1)}% (${cell.hit}/${cell.n})`;
        dots.push(`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${s.code==="ALL"?3.4:3.0}" fill="${s.color}" stroke="#0f172a" stroke-width="1"><title>${h(tip)}</title></circle>`);
      });
      const poly = pts.length >= 2
        ? `<polyline fill="none" stroke="${s.color}" stroke-width="${s.code==="ALL"?2.2:1.8}" ${s.code==="ALL"?`stroke-dasharray="5 3"`:""} stroke-linejoin="round" stroke-linecap="round" points="${pts.join(" ")}"/>`
        : "";
      return poly + dots.join("");
    }).join("");

    return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">${grid}${xTicks}${linesAndDots}</svg>`;
  };

  const legend = seriesDefs.map(s => {
    const c = sum[s.code] || {};
    const stat = c.n ? `${(c.rate * 100).toFixed(1)}% (${c.hit}/${c.n})` : "—";
    return `<span style="display:inline-flex;align-items:center;gap:5px;margin-right:12px;font-size:11px">`
      + `<span style="width:9px;height:9px;border-radius:50%;background:${s.color};display:inline-block"></span>`
      + `<span>${s.name} <b class="mono">${stat}</b></span></span>`;
  }).join("");

  const btnStyle = active => active
    ? `background:rgba(56,189,248,0.18);border:1px solid #38bdf8;color:#e0f2fe;border-radius:4px;padding:2px 8px;font-size:11px;cursor:pointer`
    : `background:transparent;border:1px solid rgba(148,163,184,0.3);color:#94a3b8;border-radius:4px;padding:2px 8px;font-size:11px;cursor:pointer`;

  const headerBar = `<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:6px">`
    + `<div>${legend}</div>`
    + `<div style="display:flex;gap:6px">`
    + `<button type="button" style="${btnStyle(mode==="eval")}" onclick="setSebHitMode('eval')">全量评估众数命中</button>`
    + `<button type="button" style="${btnStyle(mode==="live")}" onclick="setSebHitMode('live')">实盘胜率</button>`
    + `</div></div>`;

  const minDateN = mode === "eval" ? 5 : 1;
  const minHourN = mode === "eval" ? 3 : 1;
  const dateSvg = buildSvg(byDate, r => String(r.date || "").slice(5), "暂无按日结算样本", minDateN);
  const hourSvg = buildSvg(byHour, r => `${String(r.hour).padStart(2, "0")}h`, "暂无按小时结算样本", minHourN);

  return `<div id="seb-hit-curves-host" style="margin-top:8px">${headerBar}`
    + `<div class="os-grid2">`
    + `<div class="os-box"><div class="os-box-t">SEB 命中率 · 日期时间轴 <span class="muted">(${mode==="eval"?"全量众数 · n≥5":"实盘胜率"})</span></div>${dateSvg}</div>`
    + `<div class="os-box"><div class="os-box-t">SEB 命中率 · 小时时间轴 <span class="muted">(当地小时${mode==="eval"?" · n≥3":""})</span></div>${hourSvg}</div>`
    + `</div></div>`;
}

// 「跟单线」(charters 256/257): the eight-wallet cluster's taker fills as the
// lane read them, admitted or refused by name; its plans, sends and legs;
// and how the legs settled.  Read only, like every lane page.
