function sdFocusTicket(key, b, side){
  // The ticket's field when it is on screen, else the ladder row's own.
  const card = document.querySelector(`.sd-day[data-day="${key}"]`);
  if(!card) return;
  const tk = card.querySelector(".sd-summary .sd-tk-in"), r = tk && tk.getBoundingClientRect();
  if(tk && r.top >= 0 && r.bottom <= window.innerHeight){ tk.focus({preventScroll: true}); return; }
  const row = card.querySelector(`.sd-pm input[data-b="${b}"][${side === "YES" ? "data-sd-amt" : "data-sd-amt-no"}]`);
  if(row) row.focus();
}
// 总体盈亏 (user 2026-10-10「总盈利和亏损计算有误，应该把yes和no侧的持仓都要计算
// 进去」「没有统计总体盈亏的看板：增加」): the whole basket, both sides, held and
// new, on a board of its own above the ladder -- the Sell tab and an unfocused
// ticket used to hide it.  A rung is covered when anything pays on it: its own
// YES, or a NO held on any other rung.  The old 未覆盖命中 was −spend always,
// which no rung reaches once a NO is held (10-10 ZUUU: NO on 22/23/24°C pays
// on every rung, the worst is 23°C at −76.91, not −136.65).
function sdPnlBoard(day, st, res, p, q){
  if(!res || !res.ok) return "";
  const deadSet = typeof sdDeadBuckets === "function" ? sdDeadBuckets(day) : new Set();
  const liveAxis = (day.axis || []).filter(r => !deadSet.has(r.bucket));
  const payAxis = liveAxis.length ? liveAxis : (day.axis || []);
  const pay = payAxis.map(r => [r.bucket, res.payoff(r.bucket)]);
  const covered = pay.filter(([, v]) => v > -res.total + 1e-9), bare = pay.filter(([, v]) => v <= -res.total + 1e-9);
  const lo = covered.length ? Math.min(...covered.map(([, v]) => v)) : null;
  const hi = covered.length ? Math.max(...covered.map(([, v]) => v)) : null;
  const at = v => covered.filter(([, x]) => Math.abs(x - v) < 0.005).map(([b]) => sdEsc(b)).join("、");
  const ev = vec => pay.reduce((a, [b, v]) => a + (vec[b] || 0) * v, 0);
  const lossP = pay.reduce((a, [b, v]) => a + (v < -1e-9 ? (p[b] || 0) : 0), 0);
  // What each side has cost: held at the account's average price, new at the
  // calculator's walk of the book (the 净投入 card's tooltip).
  const heldSide = (sh, avg) => (day.axis || []).reduce((a, r) => { const s = sh(r.bucket), v = avg[r.bucket];
    return a + (s > 0 && v != null && isFinite(v) ? s * v : 0); }, 0);
  const newSide = legs => Object.values(legs || {}).reduce((a, l) => a + l.cost, 0);
  const yesIn = heldSide(b => sdHeld(st, b), st.heldAvg || {}) + newSide(res.legs);
  const noIn = heldSide(b => sdHeldNo(st, b), st.heldAvgNo || {}) + newSide(res.noLegs);
  // Small cards, a label, one figure, at most one short line (user 2026-10-10
  // 「小卡片式，不要密集文字」).
  const tone = v => v == null ? "" : v >= 0 ? "up" : "down";
  const card = (label, value, cls, sub, title) => `<div class="sd-pnl-c ${cls}"${title ? ` title="${sdEsc(title)}"` : ""}><span>${label}</span><b>${value}</b>${sub ? `<i>${sub}</i>` : ""}</div>`;
  return `<div class="sd-pnl-t">总体盈亏</div><div class="sd-pnl-g">
    ${card("净投入", `${sdN(res.total, 2)} U`, "", `${sdN(res.sunk, 2)} + ${sdN(res.newTotal, 2)}`, `持仓已花 ${sdN(res.sunk, 2)} + 新花 ${sdN(res.newTotal, 2)}；YES ${sdN(yesIn, 2)} · NO ${sdN(noIn, 2)}`)}
    ${card("最低（地板）", lo == null ? "—" : `${sdSg(lo, 2)} U`, tone(lo), lo == null ? "" : at(lo))}
    ${card("最高", hi == null ? "—" : `${sdSg(hi, 2)} U`, tone(hi), hi == null ? "" : at(hi))}
    ${card("未覆盖命中", bare.length ? `${sdSg(-res.total, 2)} U` : "无", bare.length ? "down" : "", bare.length ? `${bare.length} 个桶` : "", bare.length ? bare.map(([b]) => b).join("、") : "每个桶都有 YES 或 NO 赔付")}
    ${card("期望 · 模型", `${sdSg(ev(p), 2)} U`, tone(ev(p)))}
    ${card("期望 · 市场", `${sdSg(ev(q), 2)} U`, tone(ev(q)))}
    ${card("亏钱概率", sdPc(lossP), "")}
  </div>`;
}
function sdCalc(day){
  const key = day.event_date, st = sdCalcState(key);
  st.selNo = st.selNo || {};
  st.held = st.held || {}; st.heldCost = st.heldCost || {};
  st.heldNo = st.heldNo || {}; st.amtNo = st.amtNo || {};
  const head = (day.stages || {})[day.head_stage] || {};
  const p = head.vector || {}, q = (day.market || {}).vector || {};
  const book = {};
  ((day.market || {}).book || []).forEach(r => book[r.bucket] = r);
  const anyHeld = (day.axis || []).some(r => sdHeld(st, r.bucket) > 0 || sdHeldNo(st, r.bucket) > 0
    || Number(st.amtNo[r.bucket]) > 0) || sdHeldCost(st) !== 0;
  const res = Object.keys(st.sel).some(b => st.sel[b]) || anyHeld ? sdSolve(day, st) : null;
  let summary = `<div class="muted sd-sub">${st.goal === "breakeven"
    ? "点左侧 Buy Yes 选桶填金额，空选桶自动补到地板。"
    : "点左侧 Buy Yes / No 选腿填金额，按盘口深度算盈亏。"}</div>`;
  if(res){
    if(!res.ok) summary = `<div class="down sd-sub">${res.warn.map(sdEsc).join("；")}</div>`;
    else {
      const buying = Object.keys(res.legs).filter(b => res.legs[b].shares > 0)
        .concat(Object.keys(res.noLegs || {}).filter(b => res.noLegs[b].shares > 0).map(b => b + " NO"));
      const small = buying.filter(x => { const no = x.endsWith(" NO"), b = no ? x.slice(0, -3) : x;
        const m = (book[b] || {}).min_order_size, l = no ? res.noLegs[b] : res.legs[b];
        return st.mode === "taker" ? l.cost < 1 - 1e-9 : (m && l.shares < m); });
      summary = `${res.warn.length ? `<div class="down sd-sub">${res.warn.map(sdEsc).join("；")}${st.goal === "direct" && res.warn.some(w => w.includes("方向敞口模式")) ? ` <button type="button" class="sd-btn" data-sd-breakeven="${sdEsc(key)}">切保本补算</button>` : ""}</div>` : ""}
      ${small.length ? `<div class="down sd-sub">低于最小单：${small.map(sdEsc).join("、")}</div>` : ""}
      ${buying.length ? `<div class="sd-ctl sd-order-bar"><button type="button" class="sd-btn sd-order" data-sd-order="${sdEsc(key)}"${SD.ordering || small.length ? " disabled" : ""}>✅ 确认下单（${buying.length} 腿 · ${sdN(res.newTotal, 2)} U）</button>
        <span class="muted sd-sub sd-tk-foot" title="点一次即经本机网关逐腿买入（不再弹确认框）；${st.mode === "taker" ? "吃单＝限价 FAK（走到的最深一档为上限，余量作废）" : "挂单＝买一＋1 post-only，每 5 秒按盘口重挂剩余份数（不超过最高价）"}；一腿失败即停发；不记入系统账本">单击直发 · ${st.mode === "taker" ? "FAK 吃卖一" : "post-only 5s"} · 失败即停 · 不入账本</span></div>` : `<div class="muted sd-sub">现有持仓已满足地板，无需新买。</div>`}`;
    }
  }
  const feeVal = st.fee == null ? (st.mode === "taker" ? SD.data.taker_fee_rate : 0) : st.fee;
  const orderOut = sdOrderResult(key), tk = sdTicket(day, st, res, key, summary);
  const holdNote = st.holdNote ? `<span class="muted sd-sub">${sdEsc(st.holdNote)}</span>` : "";
  return `<div class="sd-t sd-sec-order">实盘下单器 <span class="muted sd-sub">${st.goal === "breakeven" ? "保本" : "方向敞口"} · ${sdEsc(key)}${day.head_stage ? ` · 模型 ${sdEsc(day.head_stage)}` : ""} · 市场=归一中价</span></div>
    <div class="sd-ctl">
      <label>方式 <select data-sd-mode="${sdEsc(key)}" data-calc="1">
        <option value="maker"${st.mode === "maker" ? " selected" : ""}>挂单 · 买一＋1 (5s)</option>
        <option value="taker"${st.mode === "taker" ? " selected" : ""}>吃单 · 卖一深度</option></select></label>
      <label>费率 <input autocomplete="off" class="sd-in" type="number" step="0.01" min="0" data-sd-fee="${sdEsc(key)}" value="${sdEsc(feeVal)}"></label>
      <label>目标 <select data-sd-goal="${sdEsc(key)}">
        <option value="breakeven"${st.goal === "breakeven" ? " selected" : ""}>保本（空桶自动补地板）</option>
        <option value="direct"${st.goal === "direct" ? " selected" : ""}>方向敞口（按填写买）</option></select></label>
      ${st.goal === "breakeven" ? `<label>地板 F <input autocomplete="off" class="sd-in" type="number" step="0.5" data-sd-floor="${sdEsc(key)}" value="${sdEsc(st.floor)}"> U</label>` : ""}
      <button type="button" class="sd-btn sd-btn-main" data-sd-sync="${sdEsc(key)}"${SD.bookBusy || SD.holding ? " disabled" : ""} title="立即重读交易所盘口并读取当日 YES/NO 持仓；保留当前输入">🔄 刷新盘口与持仓</button>
      <span class="muted sd-sub sd-bookage">${sdBookAge(day, st)}</span>
      <button type="button" class="sd-btn" data-sd-clear="${sdEsc(key)}">清空</button>
      <span class="sd-holdnote">${holdNote}</span>
    </div>
    <div class="sd-pnl">${sdPnlBoard(day, st, res, p, q)}</div>
    <div class="sd-calc-wrap">
      <div class="sd-calc-left">
        <div class="sd-pm-card">${sdPmLadder(day, st, res, key)}</div>
        <div class="sd-order-out">${orderOut}</div>
        <div class="sd-makers" data-sd-maker="${sdEsc(key)}">${sdMakerList(key)}</div>
      </div>
      <div class="sd-summary"><div class="sd-tk-top">${tk.top}</div>${tk.field}<div class="sd-tk-body">${tk.body}</div></div>
    </div>`;
}
// 跟盘挂单 (user 2026-11-06 「挂单改为best+1,1分钟更新一次」; 2026-12-10 改为 5s): the working maker orders of this
// station-day, walked every 5 seconds by the control service; each can be stopped here.
function sdMakerList(key){
  const M = (SD.makers || {})[key];
  if(!M || !(M.orders || []).length) return "";
  const word = {working: "跟盘中", reconcile: "待核对", done: "已完成", cancelled: "已撤单"};
  const rows = M.orders.map(o => `<tr><td>${o.action === "SELL" ? "卖" : "买"} ${sdEsc(o.bucket)} <b>${sdEsc(o.side)}</b></td>
    <td class="${o.status === "working" ? "up" : o.status === "reconcile" ? "down" : "muted"}">${word[o.status] || sdEsc(o.status)}</td>
    <td class="mono">${o.child ? sdCents(o.child.price) : "—"}</td><td class="mono">${o.bound == null ? "不限" : sdCents(o.bound)}</td>
    <td class="mono">${sdN(o.filled || 0, 2)} / ${sdN(o.target_shares, 2)}</td>
    <td class="sd-raw">${sdEsc(o.note || "")} · ${sdLocal(o.updated_at, true)}</td>
    <td>${o.status === "working" || o.status === "reconcile" ? `<button type="button" class="sd-btn" data-sd-mcancel="${sdEsc(o.id)}" data-key="${sdEsc(key)}">撤单</button>` : ""}</td></tr>`).join("");
  return `<div class="sd-t">跟盘挂单 <span class="muted sd-sub">每 ${Math.round(M.requote_seconds || 5)}s 重挂 · ${sdLocal(M.at, true)}</span></div>
    <div class="scroll"><table class="sd-tab"><thead><tr><th>腿</th><th>状态</th><th>现挂价</th><th>限价上限/下限</th><th>已成 / 目标</th><th>说明</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`;
}
function sdApplyLiveMarket(key, live){
  if(!live || !live.available) return;
  const day = ((SD.data || {}).days || []).find(d => d.event_date === key);
  if(!day) return;
  const prev = day.market || {};
  const prevSig = JSON.stringify([prev.observed_at_utc, (prev.book || []).map(b => [b.bucket, b.best_bid, b.best_ask])]);
  const nextSig = JSON.stringify([live.observed_at_utc, (live.book || []).map(b => [b.bucket, b.best_bid, b.best_ask])]);
  if(prevSig === nextSig) return;
  if(prev.observed_at_utc && live.observed_at_utc && String(live.observed_at_utc) < String(prev.observed_at_utc)) return;
  const trend = Array.isArray(prev.trend) ? prev.trend.slice() : [];
  if(live.reference_state === "complete" && live.stats && live.observed_at_utc
     && (!trend.length || String(trend[trend.length - 1].at_utc) < String(live.observed_at_utc))){
    trend.push({at_utc: live.observed_at_utc, vector: live.vector, stats: live.stats});
  }
  day.market = {...prev, ...live, trend};
  sdRefreshCalc(key, null);
  if(typeof window !== "undefined" && typeof window.sdRefreshTriMarket === "function"){
    window.sdRefreshTriMarket(day);
  }
  const card = document.querySelector(`.sd-day[data-day="${key}"]`);
  if(card){
    const bookByBkt = {};
    ((day.market || {}).book || []).forEach(bk => { if(bk && bk.bucket) bookByBkt[bk.bucket] = bk; });
    const mktVec = (day.market && day.market.vector) || {};
    card.querySelectorAll(".sd-cmv-t td[data-sd-ask-bkt]").forEach(td => {
      const bkt = td.getAttribute("data-sd-ask-bkt") || "";
      const mkRow = bookByBkt[bkt] || null;
      const rawAsk = mkRow ? (mkRow.best_ask ?? mkRow.yes_ask) : null;
      const rawBid = mkRow ? (mkRow.best_bid ?? mkRow.yes_bid) : null;
      const ask = rawAsk != null && rawAsk !== "" && isFinite(Number(rawAsk)) ? Number(rawAsk) : null;
      const bid = rawBid != null && rawBid !== "" && isFinite(Number(rawBid)) ? Number(rawBid) : null;
      const rawVec = mktVec[bkt] != null && isFinite(Number(mktVec[bkt])) ? Number(mktVec[bkt]) : null;
      const mid = (bid != null && ask != null) ? 0.5 * (bid + ask)
        : (ask != null ? 0.5 * ask : (bid != null ? 0.5 * (bid + 1.0) : rawVec));
      const pExecStr = td.getAttribute("data-sd-pexec");
      const deltaStr = td.getAttribute("data-sd-delta");
      const pExecVal = pExecStr !== "" && pExecStr != null && isFinite(Number(pExecStr)) ? Number(pExecStr) : null;
      const d = deltaStr !== "" && deltaStr != null && isFinite(Number(deltaStr)) ? Number(deltaStr) : null;
      const edge = (pExecVal != null && mid != null) ? (pExecVal - mid) : null;
      td.classList.toggle("sd-up", edge != null && edge >= 0.05);
      const tipParts = [mid != null ? `市场中位价 ${(mid * 100).toFixed(1)}% (${mid.toFixed(3)})` : "暂无市场报价"];
      if(bid != null) tipParts.push(`买一 ${bid.toFixed(3)}`);
      if(ask != null) tipParts.push(`卖一 ${ask.toFixed(3)}`);
      if(edge != null) tipParts.push(`P_exec − 市场 ${edge >= 0 ? "+" : "−"}${(Math.abs(edge) * 100).toFixed(1)}%`);
      if(d != null) tipParts.push(`Δ(P1 − P0) ${(d >= 0 ? "+" : "−") + (Math.abs(d) * 100).toFixed(1)}%`);
      td.setAttribute("title", tipParts.join(" · "));
      td.textContent = mid == null ? "—" : `${(mid * 100).toFixed(1)}%`;
    });
  }
}
function sdLoadMakers(key){
  fetch(`http://127.0.0.1:8788/api/manual-maker-orders?station=${encodeURIComponent(SD.station)}&event_date=${encodeURIComponent(key)}`)
    .then(r => r.ok ? r.json() : null)
    .then(j => {
      if(!j || j.station !== SD.station) return;
      const prevFilled = (((SD.makers || {})[key] || {}).orders || []).reduce((a, o) => a + (Number(o.filled) || 0), 0);
      const nextFilled = (j.orders || []).reduce((a, o) => a + (Number(o.filled) || 0), 0);
      SD.makers = SD.makers || {};
      SD.makers[key] = {...j, at: new Date().toISOString()};
      document.querySelectorAll(`[data-sd-maker="${key}"]`).forEach(el => { el.innerHTML = sdMakerList(key); });
      if(j.live_market) sdApplyLiveMarket(key, j.live_market);
      if(nextFilled > prevFilled + 1e-6) sdLoadHoldings(key);
    }).catch(() => {});
}
function sdCancelMaker(key, id){
  if(!confirm("撤掉这条跟盘挂单？已成交的份额不受影响。")) return;
  fetch("http://127.0.0.1:8788/api/manual-maker-cancel", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id})})
    .then(r => r.json().then(j => { if(!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status)); return j; }))
    .then(j => { if(j.status !== "cancelled") alert(j.note || "撤单未确认"); })
    .catch(e => alert("撤单失败：" + (e.message || e)))
    .finally(() => sdLoadMakers(key));
}
// Keep the visible station-day's live WS book (and any visible maker list) fresh every 3 s.
const sdPollMakers = () => {
  if(document.hidden) return;
  SD.autoHoldTried = SD.autoHoldTried || {};
  document.querySelectorAll("[data-sd-maker]").forEach(el => {
    const card = el.closest(".sd-day");
    const cardVisible = !(card && card.hidden) && !!(card && card.offsetParent);
    const makerVisible = cardVisible && !!el.offsetParent;
    if(card && card.hidden && !el.innerHTML) return;
    const key = el.dataset.sdMaker;
    if(cardVisible || el.offsetParent || el.innerHTML) sdLoadMakers(key);
    if(makerVisible && key && SD.station){
      const st = sdCalcState(key), hkey = `${SD.station}|${key}`;
      if(!st.heldAt && !SD.autoHoldTried[hkey] && !SD.holding){
        SD.autoHoldTried[hkey] = true;
        sdLoadHoldings(key);
      }
    }
  });
};
setInterval(sdPollMakers, 3000);
setTimeout(sdPollMakers, 1500);
// 刷新盘口 (user 2026-10-09「篮子计算器增加刷新盘口功能」): the panel redraws on
// new probabilities, not on every move of the book; this re-reads the live
// book on demand and reprices the calculator in place.
function sdBookAge(day, st){
  const at = (day.market || {}).observed_at_utc;
  if(SD.bookBusy) return "盘口刷新中…";
  if(st.bookNote) return `<span class="down">${sdEsc(st.bookNote)}</span>`;
  return at ? `盘口 ${sdLocal(at, true)}（${sdAgo(at)}）` : "盘口不可读";
}
function sdRefreshBook(key){
  if(SD.bookBusy) return;
  SD.bookBusy = true;
  const st = sdCalcState(key);
  delete st.bookNote;
  sdRefreshCalc(key, null);
  fetch(`http://127.0.0.1:8788/api/station-day?station=${encodeURIComponent(SD.station)}&force=1`)
    .then(r => r.json().then(j => { if(!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status)); return j; }))
    .then(j => { if(j && j.station_id !== SD.station) return; if(j && j.available) SD.data = j; else throw new Error((j && j.reason) || "盘口不可读"); })
    .catch(e => { st.bookNote = "刷新失败：" + (/Failed to fetch|NetworkError|Load failed/.test(String(e)) ? "控制服务未连接（127.0.0.1:8788）" : String(e.message || e)); })
    .finally(() => { SD.bookBusy = false; sdRefreshCalc(key, null); });
}
// 读取账户持仓: shares from the gateway's point lookup (the exchange's own
// balance), cost from the data API's average price.
function sdLoadHoldings(key){
  if(SD.holding) return;
  SD.holding = true;
  const seq = SD.holdSeq = (SD.holdSeq || 0) + 1;
  const st = sdCalcState(key);
  st.holdNote = "读取中…（YES 与 NO 两边，约 30 秒）";
  sdRefreshCalc(key, null);
  fetch(`http://127.0.0.1:8788/api/station-day-holdings?station=${encodeURIComponent(SD.station)}&event_date=${encodeURIComponent(key)}`)
    .then(r => r.json().then(j => { if(!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status)); return j; }))
    .then(j => {
      if(seq !== SD.holdSeq) return;      // a station switched away from
      if(j.unknown){
        // Neither the exchange nor the data API answered: the holdings are
        // unknown, not empty, and what the fields held stays.
        st.holdNote = `读取失败：交易所与公开接口都没有答复（${(j.rows || [])[0] ? (j.rows[0].gateway_error || "") : ""}${j.data_api_error ? " / " + j.data_api_error : ""}），持仓未知，已有输入保持不变；网络恢复后再点一次`;
        return;
      }
      st.held = {}; st.heldNo = {}; st.heldCost = {}; st.heldAvg = {}; st.heldAvgNo = {};
      st.heldAt = j.observed_at_utc || new Date().toISOString();
      const flags = [];
      (j.rows || []).forEach(r => {
        let cost = 0, costKnown = true;
        if(r.shares >= SD_MIN_SHARE){ st.held[r.bucket] = String(r.shares); if(r.cost_usdc != null){ cost += r.cost_usdc; st.heldAvg[r.bucket] = r.cost_usdc / r.shares; } else costKnown = false; }
        if(r.no_shares >= SD_MIN_SHARE){ st.heldNo[r.bucket] = String(r.no_shares); if(r.no_cost_usdc != null){ cost += r.no_cost_usdc; st.heldAvgNo[r.bucket] = r.no_cost_usdc / r.no_shares; } else costKnown = false; }
        if(cost > 0) st.heldCost[r.bucket] = String(Math.round(cost * 1e4) / 1e4);
        if(!costKnown) flags.push(`${r.bucket} 无均价，盈亏未计这部分成本`);
        if(r.no_gateway_error && r.no_shares_source !== "data_api") flags.push(`${r.bucket} NO 份数读取失败（${r.no_gateway_error}）`);
        if(r.gateway_error && r.shares_source !== "data_api") flags.push(`${r.bucket} 份数读取失败（${r.gateway_error}）`);
        if(r.disagrees){
          flags.push(r.shares_source === "data_api"
            ? `${r.bucket} CLOB 余额缓存滞后，按公开接口 ${r.data_api_size} 份显示`
            : `${r.bucket} 交易所 ${r.shares} 份 ≠ 公开接口 ${r.data_api_size} 份`);
        }
        if(r.no_disagrees){
          flags.push(r.no_shares_source === "data_api"
            ? `${r.bucket} NO CLOB 余额缓存滞后，按公开接口 ${r.no_data_api_size} 份显示`
            : `${r.bucket} NO 交易所 ${r.no_shares} 份 ≠ 公开接口 ${r.no_data_api_size} 份`);
        }
      });
      const n = Object.keys(st.held).length + Object.keys(st.heldNo).length;
      const viaApi = (j.rows || []).some(r => r.shares_source === "data_api");
      st.holdNote = `账户持仓 ${sdLocal(j.observed_at_utc, true)}${viaApi ? "（交易所查询超时，份数取自公开接口，可能滞后几分钟）" : ""}：${n ? Object.entries(st.held).map(([b, s]) => `${b} YES ${s} 份`).concat(Object.entries(st.heldNo).map(([b, s]) => `${b} NO ${s} 份`)).join("、") : "这一天没有持仓"}${j.data_api_error ? `（均价读取失败：${j.data_api_error}）` : ""}${flags.length ? "；" + flags.join("；") : ""}`;
    })
    .catch(e => { if(seq === SD.holdSeq) st.holdNote = "读取失败：" + (/Failed to fetch|NetworkError|Load failed/.test(String(e)) ? "控制服务未连接（127.0.0.1:8788）" : String(e.message || e)); })
    .finally(() => { if(seq !== SD.holdSeq) return; SD.holding = false; sdSave(); sdRefreshCalc(key, null); });
}
function sdOnInput(e){
  const t = e.target, ds = t.dataset;
  const key = ds.sdAmt || ds.sdFee || ds.sdFloor || ds.sdGoal || ds.sdAmtNo || ds.sdSshares || ds.sdSellb || ds.sdCap || ds.sdSfloor || (ds.calc ? ds.sdMode : null);
  if(!key) return;
  const st = sdCalcState(key);
  // An amount typed on a rung makes that leg the ticket's (user 2026-10-18
  // 「我新增19度，为什么右边还是显示20度的？」).
  if(ds.sdAmt){ st.amt[ds.b] = t.value; if(t.value !== ""){ st.sel[ds.b] = true; st.focus = {b: ds.b, side: "YES"}; st.tab = "buy"; } }
  else if(ds.sdAmtNo){ st.amtNo = st.amtNo || {}; st.amtNo[ds.b] = t.value; if(t.value !== ""){ st.selNo = st.selNo || {}; st.selNo[ds.b] = true; st.focus = {b: ds.b, side: "NO"}; st.tab = "buy"; } }
  else if(ds.sdFee) st.fee = t.value === "" ? null : Number(t.value);
  else if(ds.sdSshares) st.sellShares = t.value;
  else if(ds.sdCap){ st.caps = st.caps || {}; st.caps[`${ds.b}|${ds.side}`] = t.value; }
  else if(ds.sdSfloor) st.sellFloor = t.value;
  else if(ds.sdSellb){ const i = t.value.lastIndexOf("|"); st.sellB = t.value.slice(0, i); st.sellSide = t.value.slice(i + 1); delete st.sellShares; }
  else if(ds.sdFloor) st.floor = Number(t.value) || 0;
  else if(ds.calc){ st.mode = t.value; st.fee = null; }
  else if(ds.sdGoal){ st.goal = t.value; sdSave(); sdRender(); return; }
  sdSave();
  // Every change recomputes in place: the fields, the focus and the page
  // position stay where the reader left them.
  sdRefreshCalc(key, t);
}
function sdRefreshCalc(key, input){
  const day = ((SD.data || {}).days || []).find(d => d.event_date === key);
  const card = document.querySelector(`.sd-day[data-day="${key}"]`);
  if(!day || !card || !card.querySelector(".sd-calc")){ sdRender(); return; }
  const holder = document.createElement("div");
  holder.innerHTML = sdCalc(day);
  const oldRows = card.querySelectorAll(".sd-calc tbody tr"), newRows = holder.querySelectorAll(".sd-calc tbody tr");
  const sameRows = oldRows.length === newRows.length && [...oldRows].every((tr, i) => tr.dataset.b === newRows[i].dataset.b);
  if(!sameRows){
    const oldPmCard = card.querySelector(".sd-pm-card"), newPmCard = holder.querySelector(".sd-pm-card");
    if(oldPmCard && newPmCard) oldPmCard.innerHTML = newPmCard.innerHTML;
  } else {
    oldRows.forEach((tr, i) => {
      const nr = newRows[i];
      if(!nr) return;
      tr.className = nr.className;
      [...tr.querySelectorAll("input")].forEach((el, j) => {
        const ne = nr.querySelectorAll("input")[j];
        if(!ne) return;
        if(el.type === "checkbox") el.checked = ne.checked;
        else{
          el.placeholder = ne.placeholder;
          // The field being typed in keeps what the reader typed.
          if(el !== input && el !== document.activeElement) el.value = ne.value;
        }
      });
      // Every cell without a field is output: copy it whole, its class (the
      // up/down colour) and tooltip included.
      [...tr.cells].forEach((cell, c) => {
        const nc = nr.cells[c];
        if(!nc || cell.querySelector("input")) return;
        cell.innerHTML = nc.innerHTML; cell.className = nc.className; cell.title = nc.title;
      });
    });
    const pm = card.querySelector(".sd-pm"), npm = holder.querySelector(".sd-pm");
    if(pm && npm) pm.className = npm.className;
    const oldFold = card.querySelector(".sd-pm-fold"), newFold = holder.querySelector(".sd-pm-fold");
    if(oldFold && newFold) oldFold.innerHTML = newFold.innerHTML;
  }
  const fee = card.querySelector(`input[data-sd-fee="${key}"]`), nfee = holder.querySelector(`input[data-sd-fee="${key}"]`);
  if(fee && nfee && fee !== document.activeElement) fee.value = nfee.value;
  const oldAge = card.querySelector(".sd-bookage"), newAge = holder.querySelector(".sd-bookage");
  if(oldAge && newAge) oldAge.innerHTML = newAge.innerHTML;
  const oldSync = card.querySelector("[data-sd-sync]"), newSync = holder.querySelector("[data-sd-sync]");
  if(oldSync && newSync) oldSync.disabled = newSync.disabled;
  const oldNote = card.querySelector(".sd-holdnote"), newNote = holder.querySelector(".sd-holdnote");
  if(oldNote && newNote) oldNote.innerHTML = newNote.innerHTML;
  const oldHold = card.querySelector("[data-sd-hold]"), newHold = holder.querySelector("[data-sd-hold]");
  if(oldHold && newHold) oldHold.disabled = newHold.disabled;
  const oldPnl = card.querySelector(".sd-pnl"), newPnl = holder.querySelector(".sd-pnl");
  if(oldPnl && newPnl) oldPnl.innerHTML = newPnl.innerHTML;
  const oldOut = card.querySelector(".sd-order-out"), newOut = holder.querySelector(".sd-order-out");
  if(oldOut && newOut) oldOut.innerHTML = newOut.innerHTML;
  const oldSum = card.querySelector(".sd-summary"), newSum = holder.querySelector(".sd-summary");
  if(oldSum && newSum){
    ["sd-tk-top", "sd-tk-body"].forEach(c => {
      const o = oldSum.querySelector("." + c), n = newSum.querySelector("." + c);
      if(!o || !n) return;
      // The price field being typed in (最高价 / 最低价) stays the same element.
      const live = document.activeElement && o.contains(document.activeElement) ? document.activeElement.closest(".sd-tk-cap") : null;
      const kind = el => { const i = el && el.querySelector("input"); return i ? (i.dataset.sdCap != null ? `cap|${i.dataset.b}|${i.dataset.side}` : "floor") : ""; };
      const cand = live && live.parentElement === o ? n.querySelector(":scope > .sd-tk-cap") : null;
      const fresh = cand && kind(cand) === kind(live) ? cand : null;
      if(!fresh){ o.innerHTML = n.innerHTML; return; }
      // Moving a focused field out of the page blurs it: everything around it is replaced instead.
      [...o.childNodes].forEach(node => { if(node !== live) node.remove(); });
      const kids = [...n.childNodes], at = kids.indexOf(fresh);
      live.before(...kids.slice(0, at)); live.after(...kids.slice(at + 1));
      const oh = live.querySelector(".sd-sub"), nh = fresh.querySelector(".sd-sub");
      if(oh && nh) oh.innerHTML = nh.innerHTML;
      const oi = live.querySelector("input"), ni = fresh.querySelector("input");
      if(oi && ni) oi.placeholder = ni.placeholder;
    });
    const of = oldSum.querySelector(".sd-tk-field"), nf = newSum.querySelector(".sd-tk-field");
    if(of && nf){
      if(of.dataset.tk !== nf.dataset.tk) of.replaceWith(nf);
      else {
        const ol = of.querySelector(".sd-tk-lab"), nl = nf.querySelector(".sd-tk-lab");
        if(ol && nl) ol.innerHTML = nl.innerHTML;
        const oi = of.querySelector("input"), ni = nf.querySelector("input");
        if(oi && ni && oi !== input && oi !== document.activeElement) oi.value = ni.value;
      }
    }
  }
}
// ---------------------------------------------------------------------------
// 一键下单 (user 2026-10-05「选择篮子后，点击确认一键下单，按输入的金额买入」).
// The legs are the calculator's own; the control server re-checks them on the
// newest book and sends them through the one local gateway.
function sdOrderLegs(day, st){
  const res = sdSolve(day, st);
  if(!res.ok) return {res, legs: []};
  const both = Object.entries(res.legs).map(([b, l]) => [b, l, "YES"])
    .concat(Object.entries(res.noLegs || {}).map(([b, l]) => [b, l, "NO"]));
  const legs = both.filter(([, leg]) => leg.shares > 0).map(([bucket, leg, side]) => {
    let left = leg.shares, cap = leg.levels[0][0];
    for(const [p, q] of leg.levels){ cap = p; left -= q; if(left <= 1e-9) break; }
    // A take is a market order at the venue: its USDC must be whole cents
    // (manual_basket_order.fok_shares), so the dialog shows the size sent.
    let n = Math.floor(leg.shares * 100 + 1e-6);
    let cost = leg.cost;
    if(st.mode === "taker"){
      const p = Math.round(cap * 1000); while(n > 0 && (p * n) % 1000) n -= 1;
      // Under the venue's 1 U take floor: topped up (manual_basket_order.min_take_shares).
      if(n > 0 && p * n < 100000){ n = Math.ceil(100000 / p - 1e-9); while((p * n) % 1000) n += 1; cost = p * n / 100000; }
    }
    const typed = (st.caps || {})[`${bucket}|${side}`], top = typed === "" || typed == null || !isFinite(Number(typed)) ? null : Number(typed) / 100;
    return {bucket, side, shares: n / 100, limit_price: st.mode === "taker" ? cap : leg.levels[0][0], cost,
      max_price: st.mode === "maker" ? top : null};
  });
  return {res, legs};
}
function sdOrderResult(key){
  const r = (SD.orders || {})[key];
  if(!r) return "";
  if(r.busy) return `<div class="sd-ev">${r.action === "SELL" ? "卖出处理中" : "下单中"}…（${sdEsc(r.batch_id)}）${location.protocol === "file:" ? "<b>本地文件打开的看板：请在 Mac 弹出的系统确认框里点「下单」</b>（2 分钟内；用 http://127.0.0.1:8791/cal_dashboard.html 打开则不弹）" : ""}</div>`;
  if(r.error) return `<div class="sd-ev down">${r.action === "SELL" ? "卖出" : "下单"}未发出：${sdEsc(r.error)}</div>`;
  const selling = r.action === "SELL";
  const word = {FILL:"成交", POST_ACK:"已挂单", EXPIRED:"未成交（已作废）", SUBMIT_REFUSED:"网关拒绝", UNKNOWN_POST:"结果未知（对账未定，勿重下）", NEVER_REACHED_EXCHANGE:"未到达交易所（已对账，可重下）", NOT_SENT:"未发送"};
  const rows = (r.results || []).map(x => `<tr><td>${sdEsc(x.bucket)} <b>${sdEsc(x.side || "YES")}</b></td><td class="${x.event_type === "FILL" || x.event_type === "POST_ACK" ? "up" : "down"}">${sdEsc(word[x.event_type] || x.event_type)}</td>
    <td class="mono">${sdEsc(x.order_type || "")}</td><td class="mono">${x.price == null ? "—" : sdN(x.price, 3)}</td><td class="mono">${x.size == null ? "—" : sdN(x.size, 2)}</td>
    <td class="mono">${x.shares_matched ? sdN(x.shares_matched, 2) : "—"}</td><td class="mono">${(selling ? x.usdc_received : x.usdc_paid) == null ? "—" : sdN(selling ? x.usdc_received : x.usdc_paid, 2)}</td>
    <td class="sd-raw" title="${sdEsc(x.exchange_order_id || "")}">${sdEsc(x.reason || x.gateway_error || "")}${x.exchange_order_id ? " · " + sdEsc(x.exchange_order_id.slice(0, 10)) + "…" : ""}</td></tr>`).join("");
  const shortBatch = String(r.batch_id || "").slice(0, 8);
  return `<div class="sd-t">${selling ? "卖出" : "下单"}结果 ${r.ok ? `<span class="pill">${selling ? "已成交" : "全部发出"}</span>` : '<span class="pill red">有腿未完成</span>'} <span class="muted sd-sub" title="批次 ${sdEsc(r.batch_id)}">批次 ${sdEsc(shortBatch)} · ${sdLocal(r.book_observed_at, true)} · ${sdN(r.notional_usdc, 2)} U${selling && r.position_after != null ? ` · 余仓 ${sdN(r.position_after, 2)} 份` : ""}</span></div>
    ${r.reconcile_required ? `<div class="down sd-sub">结果未知，已对账仍未确定：下一次卖出会先对账，确定前不会重发</div>` : ""}
    <div class="scroll"><table class="sd-tab"><thead><tr><th>桶</th><th>结果</th><th>类型</th><th>限价</th><th>份数</th><th>已成</th><th>${selling ? "收回 U" : "付出 U"}</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}
// One click (user 2026-11-06 「下单器能否改为确认后只点击一次？」): the order button is the confirmation --
// it already names the legs and the total -- so the browser's second dialog is skipped for buys and sells.
// The server still re-checks the book, the position and the batch cap; a request in flight disables the button.
const SD_ONE_CLICK = true;
function sdApplyMinMaker(key, focusB, focusSide){
  const day = ((SD.data || {}).days || []).find(d => d.event_date === key);
  if(!day) return false;
  const st = sdCalcState(key);
  st.mode = "maker";
  st.fee = null;
  st.tab = "buy";
  st.selNo = st.selNo || {};
  st.amtNo = st.amtNo || {};
  const targets = [];
  Object.keys(st.sel).forEach(b => { if(st.sel[b]) targets.push([b, "YES"]); });
  Object.keys(st.selNo).forEach(b => { if(st.selNo[b]) targets.push([b, "NO"]); });
  if(focusB && focusSide && !targets.some(([b, s]) => b === focusB && s === focusSide)){
    if(focusSide === "YES") st.sel[focusB] = true; else st.selNo[focusB] = true;
    targets.push([focusB, focusSide]);
  }
  if(!targets.length) return false;
  let ok = false;
  targets.forEach(([b, side]) => {
    const info = sdMinMakerAmount(day, b, side, st);
    if(!info) return;
    const box = side === "YES" ? st.amt : st.amtNo;
    const cur = Number(box[b]) || 0;
    if(cur < info.usdc - 1e-9 || (b === focusB && side === focusSide && cur <= 0)){
      box[b] = String(info.usdc);
    }
    ok = true;
  });
  if(focusB && focusSide) st.focus = {b: focusB, side: focusSide};
  sdSave();
  return ok;
}
function sdPlaceOrder(key, opts){
  if(SD.ordering || SD.busy) return;
  // The panel redraws on new probabilities, not on every tick of the book:
  // re-read it now, so the legs and the dialog are priced on the live book.
  SD.ordering = true;
  sdRefreshCalc(key, null);
  Promise.all([
    fetch(`http://127.0.0.1:8788/api/station-day?station=${encodeURIComponent(SD.station)}&force=1`)
      .then(r => r.json()).then(j => { if(j && j.available && j.station_id === SD.station) SD.data = j; })
      .catch(() => {}),
    fetch(`http://127.0.0.1:8788/api/manual-maker-orders?station=${encodeURIComponent(SD.station)}&event_date=${encodeURIComponent(key)}`)
      .then(r => r.ok ? r.json() : null).catch(() => null),
  ])
    .then(([, mj]) => { if(mj && mj.station === SD.station && mj.live_market) sdApplyLiveMarket(key, mj.live_market); })
    .catch(() => {})
    .finally(() => {
      SD.ordering = false;
      if(opts && opts.minMaker) sdApplyMinMaker(key, opts.b, opts.side);
      sdRefreshCalc(key, null);
      sdPlaceOrderNow(key);
    });
}
// After a fill (user 2026-10-16「成交后刷新一次盘口」): the panel otherwise shows
// the book it was priced on until new probabilities arrive, i.e. the rungs the
// order just took.  One forced re-read, then the calculator redraws on it.
function sdRefreshBookOnce(key){
  fetch(`http://127.0.0.1:8788/api/station-day?station=${encodeURIComponent(SD.station)}&force=1`)
    .then(r => r.json()).then(j => { if(j && j.available && j.station_id === SD.station) SD.data = j; })
    .catch(() => {})
    .finally(() => sdRefreshCalc(key, null));
}
function sdPlaceOrderNow(key){
  if(SD.ordering) return;
  const day = ((SD.data || {}).days || []).find(d => d.event_date === key);
  const st = sdCalcState(key);
  if(!day) return;
  const {res, legs} = sdOrderLegs(day, st);
  if(!res.ok || !legs.length){ alert("计算器没有可下的篮子：" + ((res.warn || []).join("；") || "已有持仓已满足地板，不需要新买")); return; }
  const modeWord = {taker:"吃单：吃卖一，限价 FAK，上限价内有多少成多少、余量作废", maker:"挂单：买一＋1，post-only；控制服务每 5 秒按盘口重挂剩余份数（不超过各腿最高价），直到成交或撤单"}[st.mode];
  const lines = legs.map(l => `  ${l.bucket} ${l.side}：${l.shares} 份 × ${st.mode === "maker" ? `先挂 ${l.limit_price}，最高 ${l.max_price == null ? "不限" : l.max_price}` : `限价 ${l.limit_price}`}（约 ${l.cost.toFixed(2)} U）`).join("\n");
  const ok = SD_ONE_CLICK || confirm(`确认用实盘钱包买入 ${SD.station} ${key}（${[...new Set(legs.map(l => l.side))].join(" + ")}）？\n盘口 ${sdLocal((day.market || {}).observed_at_utc, true)}（${sdAgo((day.market || {}).observed_at_utc)}）\n\n${lines}\n\n新花合计约 ${res.newTotal.toFixed(2)} U${res.sunk > 0 ? `（已花 ${res.sunk.toFixed(2)} U，全篮 ${res.total.toFixed(2)} U）` : ""}\n方式：${modeWord}\n\n经本机网关逐腿发送；一腿失败即停发后面的腿。`);
  if(!ok) return;
  const batch = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + "-" + Math.random().toString(16).slice(2, 10));
  SD.orders = SD.orders || {};
  SD.orders[key] = {busy: true, batch_id: batch};
  SD.ordering = true;
  sdRefreshCalc(key, null);
  fetch("http://127.0.0.1:8788/api/manual-basket-order", {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({confirm: "BUY", station: SD.station, event_date: key, batch_id: batch, mode: st.mode,
      legs: legs.map(l => ({bucket: l.bucket, side: l.side, shares: l.shares, limit_price: l.limit_price,
        ...(l.max_price != null ? {max_price: l.max_price} : {})}))})})
    .then(r => r.json().then(j => { if(!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status)); return j; }))
    .then(j => { SD.orders[key] = j; })
    .catch(e => { SD.orders[key] = {error: /Failed to fetch|NetworkError|Load failed/.test(String(e))
      ? "控制服务未连接（127.0.0.1:8788）" : String(e.message || e), batch_id: batch}; })
    // A fill re-reads the account too (user 2026-10-18「篮子计算器成交后没有自动刷新」):
    // the sell path did, the buy path only re-read the book, so 已投入 and the
    // holdings kept the pre-trade position and the same basket was offered again.
    .finally(() => { SD.ordering = false; sdRefreshCalc(key, null);
      if(st.mode === "maker") sdLoadMakers(key);
      if(((SD.orders[key] || {}).results || []).some(x => x.event_type === "FILL")){ sdLoadHoldings(key); sdRefreshBookOnce(key); } });
}
// 卖出 (user 2026-10-09「没有卖出」): the server quotes the exact share count on
// the exchange's own position and its newest book; the dialog shows that
// quote, and the sale is sent with the position it was quoted on (a changed
// position refuses it there).
function sdPlaceSell(key){
  if(SD.ordering) return;
  const st = sdCalcState(key), b = st.sellB, side = st.sellSide;
  const shares = Math.floor(Number(st.sellShares) * 100 + 1e-6) / 100;
  if(!b || !(shares > 0)) return;
  const post = (path, body) => fetch(`http://127.0.0.1:8788/api/${path}`, {method: "POST",
    headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
    .then(r => r.json().then(j => { if(!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status)); return j; }));
  const why = e => /Failed to fetch|NetworkError|Load failed/.test(String(e)) ? "控制服务未连接（127.0.0.1:8788）" : String(e.message || e);
  SD.orders = SD.orders || {};
  if(st.sellMode === "maker"){
    const day = ((SD.data || {}).days || []).find(d => d.event_date === key) || {};
    const k = ((day.market || {}).book || []).find(r => r.bucket === b) || {};
    const ask = side === "YES" ? k.best_ask : (k.best_bid != null ? 1 - k.best_bid : null);
    const typed = st.sellFloor === "" || st.sellFloor == null ? null : Number(st.sellFloor) / 100;
    const floor = typed != null && isFinite(typed) ? typed : null;
    if(floor != null && !(floor > 0 && floor < 1)){ alert("最低价必须在 0 与 100 ¢ 之间"); return; }
    if(floor == null && ask == null){ alert("这一边没有卖盘可参照，先填最低价"); return; }
    if(!SD_ONE_CLICK && !confirm(`确认用实盘钱包挂单卖出 ${SD.station} ${key} ${b} ${side}？\n\n${shares} 份，先挂卖一−1，最低 ${floor == null ? "不限" : floor}\n控制服务每 5 秒查成交、按盘口重挂剩余份数，直到卖完或你撤单。`)) return;
    const batch = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + "-" + Math.random().toString(16).slice(2, 10));
    SD.ordering = true;
    SD.orders[key] = {busy: true, action: "SELL", batch_id: batch};
    sdRefreshCalc(key, null);
    post("manual-basket-sell", {confirm: "SELL", mode: "maker", station: SD.station, event_date: key, batch_id: batch,
      bucket: b, side, shares, ...(floor != null ? {min_price: floor} : {})})
      .then(j => { SD.orders[key] = j; })
      .catch(e => { SD.orders[key] = {error: why(e), action: "SELL", batch_id: batch}; })
      .finally(() => { SD.ordering = false; sdSave(); sdRefreshCalc(key, null); sdLoadMakers(key); });
    return;
  }
  SD.ordering = true;
  SD.orders[key] = {busy: true, action: "SELL", batch_id: "向交易所核对持仓与盘口"};
  sdRefreshCalc(key, null);
  let filled = false;
  post("manual-basket-sell-quote", {station: SD.station, event_date: key, bucket: b, side, shares})
    .then(q => {
      delete SD.orders[key];
      SD.ordering = false;
      sdRefreshCalc(key, null);
      const rate = st.mode === "taker" && st.fee != null ? Number(st.fee) || 0 : (SD.data.taker_fee_rate || 0);
      const avg = q.estimated_proceeds / q.shares, fee = q.shares * rate * avg * (1 - avg);
      const ok = SD_ONE_CLICK || confirm(`确认用实盘钱包卖出 ${SD.station} ${key} ${b} ${side}？\n\n交易所持仓 ${q.held_shares} 份，卖出 ${q.shares} 份\n最低成交价 ${q.limit_price}（走到的最深一档买价），均价约 ${avg.toFixed(3)}\n预计收回 ${q.estimated_proceeds.toFixed(2)} U，手续费约 ${fee.toFixed(2)} U\n盘口 ${sdLocal(q.book_observed_at, true)}\n\n方式：吃买盘，限价 FOK，全成或零成；经本机网关发送。`);
      if(!ok) return;
      const batch = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + "-" + Math.random().toString(16).slice(2, 10));
      SD.ordering = true;
      SD.orders[key] = {busy: true, action: "SELL", batch_id: batch};
      sdRefreshCalc(key, null);
      return post("manual-basket-sell", {confirm: "SELL", station: SD.station, event_date: key, batch_id: batch,
        bucket: b, side, expected_held_shares: q.held_shares, shares: q.shares, limit_price: q.limit_price})
        .then(j => {
          SD.orders[key] = j;
          filled = (j.results || []).some(x => x.event_type === "FILL");
          if(filled) delete st.sellShares;
        })
        .catch(e => { SD.orders[key] = {error: why(e), action: "SELL", batch_id: batch}; });
    })
    .catch(e => { SD.orders[key] = {error: why(e), action: "SELL", batch_id: "—"}; })
    .finally(() => { SD.ordering = false; sdSave(); sdRefreshCalc(key, null); if(filled){ sdLoadHoldings(key); sdRefreshBookOnce(key); } });
}
function sdOnClick(e){
  const t = e.target.closest("button");
  if(!t) return;
  const ds = t.dataset;
  if(ds.sdTab){
    SD.dayTab = ds.sdTab; sdSave();
    if(typeof sdEnsureDayMounted === "function") sdEnsureDayMounted(ds.sdTab);
    document.querySelectorAll("#sd-body .sd-day").forEach(c => { c.hidden = c.dataset.day !== ds.sdTab; });
    sdCmpScrollRestore();
    document.querySelectorAll("#sd-body .sd-daytab[data-sd-tab]").forEach(b => {
      const on = b.dataset.sdTab === ds.sdTab; b.classList.toggle("on", on); b.setAttribute("aria-selected", on); });
    if(typeof sdNavStation === "function") sdNavStation();
  } else if(ds.sdPick){
    // A click on a button does not move focus out of a field in every
    // browser (WebKit keeps it), and a focused field keeps what it shows.
    if(document.activeElement && document.activeElement.blur) document.activeElement.blur();
    const key = ds.sdPick, st = sdCalcState(key), b = ds.b;
    st.selNo = st.selNo || {}; st.amtNo = st.amtNo || {};
    let on;
    if(ds.side === "YES"){ on = st.sel[b] = !st.sel[b]; if(!on) delete st.amt[b]; }
    else { on = st.selNo[b] = !st.selNo[b]; if(!on) delete st.amtNo[b]; }
    // The ticket follows the leg just picked, on its Buy tab.
    if(on){ st.focus = {b, side: ds.side}; st.tab = "buy"; }
    else if(st.focus && st.focus.b === b && st.focus.side === ds.side) st.focus = null;
    sdSave(); sdRefreshCalc(key, null);
    if(on) sdFocusTicket(key, b, ds.side);
  } else if(ds.sdTtab){
    const st = sdCalcState(ds.sdTtab);
    st.tab = ds.v === "sell" ? "sell" : "buy"; sdSave(); sdRefreshCalc(ds.sdTtab, null);
  } else if(ds.sdTside){
    // PM's Yes / No switch on the Buy tab: the bucket's other side goes
    // with it unless that side already carries an amount.
    if(document.activeElement && document.activeElement.blur) document.activeElement.blur();
    const key = ds.sdTside, st = sdCalcState(key), b = ds.b;
    st.selNo = st.selNo || {}; st.amtNo = st.amtNo || {};
    if(ds.side === "NO" && !(Number(st.amt[b]) > 0)){ delete st.sel[b]; delete st.amt[b]; }
    if(ds.side === "YES" && !(Number(st.amtNo[b]) > 0)){ delete st.selNo[b]; delete st.amtNo[b]; }
    if(ds.side === "YES") st.sel[b] = true; else st.selNo[b] = true;
    st.focus = {b, side: ds.side}; sdSave(); sdRefreshCalc(key, null); sdFocusTicket(key, b, ds.side);
  } else if(ds.sdQadd){
    if(document.activeElement && document.activeElement.blur) document.activeElement.blur();
    const key = ds.sdQadd, st = sdCalcState(key), b = ds.b, yes = ds.side === "YES";
    st.selNo = st.selNo || {}; st.amtNo = st.amtNo || {};
    const box = yes ? st.amt : st.amtNo;
    box[b] = String(Math.round(((Number(box[b]) || 0) + Number(ds.v)) * 100) / 100);
    if(yes) st.sel[b] = true; else st.selNo[b] = true;
    st.focus = {b, side: ds.side}; sdSave(); sdRefreshCalc(key, null);
  } else if(ds.sdSellpick || ds.sdSside){
    const key = ds.sdSellpick || ds.sdSside, st = sdCalcState(key);
    st.tab = "sell"; st.sellB = ds.b; st.sellSide = ds.side; delete st.sellShares;
    sdSave(); sdRefreshCalc(key, null);
  } else if(ds.sdSpct){
    if(document.activeElement && document.activeElement.blur) document.activeElement.blur();
    const key = ds.sdSpct, st = sdCalcState(key);
    const held = st.sellSide === "NO" ? sdHeldNo(st, st.sellB) : sdHeld(st, st.sellB);
    st.sellShares = String(Math.floor(held * Number(ds.v) + 1e-7) / 100);
    sdSave(); sdRefreshCalc(key, null);
  } else if(ds.sdSmode){
    const st = sdCalcState(ds.sdSmode);
    st.sellMode = ds.v === "maker" ? "maker" : "taker"; sdSave(); sdRefreshCalc(ds.sdSmode, null);
  } else if(ds.sdMcancel){
    sdCancelMaker(ds.key, ds.sdMcancel);
  } else if(ds.sdSell){
    sdPlaceSell(ds.sdSell);
  } else if(ds.sdSync){
    // One button for both (user 2026-10-15「刷新盘口和读取账户持仓改为一个并突出」).
    sdRefreshBook(ds.sdSync); sdLoadHoldings(ds.sdSync);
  } else if(ds.sdHold){
    sdLoadHoldings(ds.sdHold);
  } else if(ds.sdMinmaker){
    if(document.activeElement && document.activeElement.blur) document.activeElement.blur();
    if(sdApplyMinMaker(ds.sdMinmaker, ds.b, ds.side)){
      sdRefreshCalc(ds.sdMinmaker, null);
      sdPlaceOrder(ds.sdMinmaker, {minMaker: true, b: ds.b, side: ds.side});
    }
  } else if(ds.sdOrder){
    sdPlaceOrder(ds.sdOrder);
  } else if(ds.sdBreakeven){
    const st = sdCalcState(ds.sdBreakeven);
    st.goal = "breakeven"; sdSave(); sdRender();
  } else if(ds.sdAllbkts){
    const st = sdCalcState(ds.sdAllbkts);
    st.showAllBuckets = !st.showAllBuckets; sdSave(); sdRefreshCalc(ds.sdAllbkts, null);
  } else if(ds.sdClear){
    if(document.activeElement && document.activeElement.blur) document.activeElement.blur();
    SD.calc[ds.sdClear] = null; sdSave(); sdRefreshCalc(ds.sdClear, null);
  }
}

const _CUR_P0_RULE = (typeof curP0Rule === "function") ? curP0Rule() : "P0";
const _CUR_P1_VER = (typeof curP1Ver === "function") ? curP1Ver() : "P1";
const _DET_TOTAL_NOW = (() => {
  const G = (typeof D !== "undefined" && D && D.p0_ngr) || {};
  return (G.all_det_products || []).length || ((G.det_products || []).length + (G.regional_products || []).length) || 12;
})();
const _ENS_FAM_TOTAL_NOW = (() => {
  const G = (typeof D !== "undefined" && D && D.p0_ngr) || {};
  return (G.families && G.families.length) || (typeof FAM_N !== "undefined" && FAM_N) || 6;
})();
const _NGR_THETA_DIM_NOW = (() => {
  const G = (typeof D !== "undefined" && D && D.p0_ngr) || {};
  return G.theta_dim || 29;
})();
const _P0_V16_META_NOW = (() => {
  const G = (typeof D !== "undefined" && D && D.p0_ngr) || {};
  const isV16 = Boolean(G.is_v16 || G.full_day_ensemble_guard || G.half_bucket_llshift_soft_cap_c != null);
  const cap = G.half_bucket_llshift_soft_cap_c != null ? Number(G.half_bucket_llshift_soft_cap_c).toFixed(2) : "0.40";
  const copMeta = G.copula_meta || {};
  const copTxt = isV16
    ? `SmoothUnitCopulaCalibrator(hl=${copMeta.half_life_days ?? 40}d, rw=${copMeta.rel_weight ?? 6})`
    : "单调 Copula CDF 校准";
  return {isV16, cap, copTxt, arm04: G.arm04_curve_rule || ""};
})();
const _EXP_IS_LIVE_NOW = (() => {
  const em = (((typeof D !== "undefined" && D && D.expansion_temp_monitor) || {}).e2e_ledger || {}).mode || {};
  return em.execution_mode === "production_live" && Boolean(em.daily_tmin_live_authorized || em.macro_giss_live_authorized);
})();
const _EXP_KIND_NOW = _EXP_IS_LIVE_NOW ? "live" : "shadow";
const GROUPS = [
  // First-class top-level domain for Expansion Temperature Markets (`Daily T_min` + `NASA GISS LOTI`),
  // sitting directly below the live T_max station workbench and separated cleanly from T_max model calibration.
  {id:"expansion", label:"新赛道 · 温度扩展市场（Daily T_min + NASA GISS）", short:"新赛道", tone:"#38bdf8",
   note:"双线端到端隔离闭环：准入五门与风控总账 → ① 赛道I 24城每日最低温（夜间 SBL 四层核 + 单城分桶交互台）→ ② 赛道II NASA GISS 全球月度距平与最热排名 → ③ 决策漏斗、网关订单与次日首报终审对账",
   sections:[
     {box:"① 准入总览与双线总账（五门进度 · 风控拨盘）", nav:"准入与总账", kind:_EXP_KIND_NOW,
      note:"7d 微仓试盘 (01-05) 与 14d 正式实盘 (01-12) 双里程碑进度 · 五道上线硬门槛 · 双线独立凯利风控拨盘",
      subnav:[["exp-gates","五门进度"],["exp-dials","风控拨盘"]],
      sections:[[expansionOverviewSection,"新赛道准入与总账"]]},
     {box:"② 赛道 I：24 城每日最低温（Daily T_min · 夜间 SBL 四层核）", nav:"赛道I·最低温", kind:_EXP_KIND_NOW,
      note:"上截断生存乘积 P(T_min≥x)=P(R_min≥x)P(T_rem≥x) · 6 通道夜间 SBL 白盒算子 · U 型双谷融合 · 单城桶分布交互检视器与 54 场筛选矩阵",
      subnav:[["exp-tmin-wb","SBL 白盒核"],["exp-tmin-insp","单城工作台"],["exp-tmin-mat","全城包络表"]],
      sections:[[expansionTminTrackSection,"赛道I · 24城每日最低温"]]},
     {box:"③ 赛道 II：NASA GISS 全球月度距平与最热排名（Macro LOTI）", nav:"赛道II·GISS", kind:_EXP_KIND_NOW,
      note:"ERA5 2t_global 1951–1980 基线实测 + 6 大集合 15d 全球增量轨迹 + 因果 EWMA 海温漂移校准 · 5 大活跃合约盘口与后验 Edge",
      subnav:[["exp-giss-traj","全球距平轨迹"],["exp-giss-mkts","五大合约盘口"]],
      sections:[[expansionMacroGissSection,"赛道II · NASA GISS 全球距平"]]},
     {box:"④ 端到端执行漏斗 · 网关订单账本 · 次日首报终审对账", nav:"订单与对账", kind:"audit",
      note:"59 场合约裁决漏斗 · 已验生产 build_place_order_payload 整美分 FOK 订单与实时盯市浮盈 · 次日首份常规 METAR 自动真值终审",
      subnav:[["exp-funnel","决策漏斗"],["exp-orders","网关订单"],["exp-truths","终审真值"]],
      sections:[[expansionLedgerAndTruthSection,"新赛道订单与终审对账"]]}]},
  // One area per layer, in the order of the chain (user rulings,
  // 2026-09-16), and inside the model area one container per layer of the
  // probability chain (2026-09-18 -> 2026-12-17: explicit white-box P_seb Stage-A + P1 Stage-B).
  {id:"model", label:"模型", short:"模型", tone:"#d2a8ff",
   note:`全链统一结构：总览 → ① P0 盘前概率（${_CUR_P0_RULE}：P0 总览 / 均值 / 方差 / 分布）→ ② P_seb 物理层 → ③ P1·SEB 融合层 → ④ L2 评估面板`,
   sections:[
     {box:"总览：现行全链与模型准不准", nav:"总览", kind:"audit",
      note:"现行全链状态 · 宪章 240 评估（LogScore / CRPS / Brier）· 逐站校准排序",
      sections:[[modelChainSummary,"现行全链状态"],[modelAccuracyBoard,"模型准不准 · 总检"],
        [stationCalibrationRank,"逐站校准排序"]]},
     {box:`① P0 盘前概率（${_CUR_P0_RULE}）`, nav:"P0", kind:"live",
      note:`顺着概率论三步：均值（报几度）→ 方差（多拿不准）→ 分布（落桶准不准）。`,
      subnav:[
        ["sec-model-1-0","P0 总览"],
        ["sec-model-1-1","均值"],
        ["sec-model-1-2","方差"],
        ["sec-model-1-3","分布"],
      ],
      sections:[
        [ngrOverviewSection,"P0 总览"],
        [ngrMeanSection,"均值"],
        [ngrVarianceSection,"方差"],
        [ngrDistributionSection,"分布"],
      ]},
     {box:`② P_seb 物理层（Stage-A 白盒 · ${_CUR_P1_VER}）`, nav:"P_seb", kind:"live",
      note:`纯物理地表能量收支状态空间（双模式原生单调闭环）：49 维参数（29 均值算子 ＋ 15 方差尺度算子 ＋ 4 动力学 ＋ ν）＋ 6 大正交通道 ＋ 三态混合与 A2Floor，0 符号违例`,
      subnav:[["pseb-mv","均值与方差"],["pseb-ledger","逐站账本"],["pseb-ops","通道与算子"]],
      sections:[[psebPhysicsBoard,"P_seb 物理层"]]},
     {box:`③ P1·SEB 融合层（Stage-B · ${_CUR_P1_VER}）`, nav:"P1·SEB", kind:"live",
      note:`现行唯一日内生产概率 ${_CUR_P1_VER}：P0 先验 × P_seb 物理后验经 S3_COND_M1_PRESERVE_P0_11（10 活跃全局标量，零单站特权）条件融合 ＋ 双模四门验收`,
      subnav:[["p1-pool","融合参数"],["p1-gates","四门验收"]],
      sections:[[mosBayesBoard,"P1·SEB 融合层"]]},
     {box:"④ L2 评估面板（实盘体制多档回测）", nav:"L2 评估", kind:"audit",
      note:"官方 WS 多档 L2 回放评估面板：SHA256 同步态 · Act-45 OOS45 核心 KPI · 子车道拆解 · 5 地形簇与实时 5m 归档",
      sections:[[l2EvalPanel,"L2 评估面板"]]}]},
  // User 2026-12-05: 前端模型隐藏不渲染「边际层」与「兑现层」板块内容。
];
// Every section an area holds, through its containers.
const groupSections = g => g.sections.flatMap(item =>
  Array.isArray(item) ? [item] : (item.box ? item.sections.filter(Array.isArray) : []));
const tabs = `<nav class="tabs" id="tabs" aria-label="区域">${
  GROUPS.map(g => `<button type="button" data-tab="${g.id}"
    style="--tone:${g.tone}" title="${g.label}（${
    groupSections(g).length} 个区块）· ${
    g.note}">${g.short}</button>`).join("")
}<button type="button" class="all" data-tab="all"
  title="所有区域叠在一页">全部</button></nav>`;

// Every section gets its own element and id so the jump bar has somewhere
// to land.  The chip says the name the section is filed under here -- the
// name its lane strip, its star and its error guard all key on -- and its
// hover carries the section's own <h2> in full.  Until 2026-09-16 the chip
// was the heading cut at its first colon, which ran the model area to two
// lines ("四大模型的" three times over) and named only the first of the two
// headings under 订正准度与政权偏移.
// The homepage board is one section, not two (user ruling, 2026-08-31):
// the tile strip and the three-state comparison of what the bars cost read
// the same account, and splitting them behind another heading and another
// jump chip made a reader navigate between halves of one question.  Each
// part still renders under its own guard.
//
// The portfolio ratios left this board on 2026-09-09 (user ruling) for the
// head status bar: "is the machine turning" and "what is the book worth"
// are the two things read on arrival, and the ratios sat five thousand
// pixels below the bar that answers the first.
// Three chips are starred (user ruling, 2026-09-11).  The bar gives every
// section the same chip, which is right when the sections are peers and
// wrong here: these three are how the objective is read -- what a claimed
// probability is worth, what a claimed edge is worth, and how much of a
// claim the sizing may believe -- and in a row of twenty equal chips they
// were found by reading every label.  Keyed on the registry's name rather
// than the heading, so a heading may be reworded without silently losing
// its star.
// Which layer each section belongs to, what it does there, and -- the
// part that was nowhere on this page until 2026-09-13 -- whether the thing
// it describes is running or only being watched (user ruling: "把前端各个
// 板块前面增加分别是哪一层，分别有什么作用…并凸显是否上线还是影子").
//
// Four states, and the distinction between the last two is not cosmetic:
//   live   the rule is in production and refuses / cuts / lifts for real
//   shadow the lane computes its state and journals it, and changes nothing
//   off    wired, switchable, currently not in the path
//   audit  not a rule at all -- a measurement of what already happened
//
// Keyed on the registry name rather than the heading, like STARRED above,
// so a heading may be reworded without silently losing its lane.  A name
// with no entry renders no strip, which is the honest default: a lane
// nobody has classified must not be given a green light by omission.
const LANES = {
  // --- model: where the probability itself comes from ---
  "模型准不准 · 总检": {layer:"概率层 · 读数", status:"audit",
    role:"LogScore 主评分 → CRPS 结构 → Brier 护栏（宪章 240）；中心、宽度、校准、六层总检折叠为诊断"},
  "单系统订正表": {layer:"概率层 · 单系统", status:"live",
    role:"每家模型在每站每提前量偏多少度 → 服务时先把成员整体挪回来"},
  "单系统宽度校准": {layer:"概率层 · 单系统", status:"live",
    role:"成员分歧 × 放大倍数 = 真实误差 → 每家模型各自撒开或收拢"},
  "融合权重表": {layer:"概率层 · 融合", status:"fallback",
    role:"各家各占多少；过样本外检验才换代"},
  "共识桥": {layer:"概率层 · 分布", status:"fallback",
    role:(()=>{const R=((D.consensus_bridge||{}).rule)||{}; return `中心差 >${R.gap_start_c??"—"}°C 时往中间补一块共识成分，${R.gap_full_c??"—"}°C 补满 ${R.lambda_max??"—"}（读自回执）`;})()},

  "P1 温度路径命中率": {layer:"P1 · 读数", status:"audit",
    role:"2026-11-19 起仅统计现行 P0＋MOS 贝叶斯（剔除旧 P1 旁证）：各时刻众数桶命中结算桶的比例、趋势与锁定提前量"},
  "P_seb 物理层": {layer:"Stage-A · 纯物理状态空间（白盒）", status:"live",
    role:`独立于 P0 池化的纯物理概率 P_seb：29 维均值通量算子（6 大正交通道 · 21 活跃/8 退役 · 0 符号违例）＋ 15 维异方差尺度 ＋ 辐射/平流三态突破混合 ＋ A2Floor 0-DOF 重尾垫层 ＋ 单次左删失硬下界`},
  "P1·SEB 融合层": {layer:"Stage-B · 现行唯一 P1（宪章 285）", status:"live",
    role:`现行唯一日内生产概率 ${_CUR_P1_VER}：以无掩码 P0 为先验根，与 Stage-A 冻结 P_seb 经 S3_COND_M1_PRESERVE_P0_11（10 活跃全局标量 · [3]bp=0 退役 · [8]k_dis≥0 单调 · 零单站特权）纯信息融合；83 天跨季因果面板重拟，四门全过`},
  "L2 评估面板": {layer:"评估 · 多档 L2 回测", status:"audit",
    role:"官方 WS 多档 L2 实盘体制回放评估面板：SHA256 同步态校验、Act-45 OOS45 净利/ROI/回撤/Sharpe、子车道拆解、5 地形簇与实时 5m 归档"},
  "P0＋MOS 贝叶斯": {layer:"Stage-B · 现行唯一 P1（宪章 285）", status:"live",
    role:`现行唯一日内生产概率 ${_CUR_P1_VER}：Stage-A 纯物理 P_seb × Stage-B 全局池化（10 活跃标量，零单站特权）`},
  "区域模型": {layer:"单系统＋日内 · 区域高分", status:"live",
    role:`4 家原生区域高分（HRRR / NBM / ICON-EU / JMA MSM）于 ≤36h（≤24h 邻近提权）直供 P0 分布回归（${_CUR_P0_RULE}，含原生格点 L1 地形）及 P0＋MOS 技能加权滚动日型（Nat_Roll v2）`},
  "模型权重": {layer:"概率层 · 站点先验", status:"live",
    role:`宪章 242 站点收缩先验 w_st（为 ${_CUR_P0_RULE} 提供按站家族先验基准；旧回退链已解耦退役，缺证据直接 fail-closed 停牌）`},
  "模型离散度": {layer:"概率层 · 读数", status:"audit",
    role:"成员之间分歧多大 → 服务宽度的原料"},
  "模型命中率": {layer:"概率层 · 读数", status:"audit",
    role:"订正到底有没有让点预报更准"},
  "成员命中率曲线": {layer:"概率层 · 读数", status:"audit",
    role:"逐站看原始集合成员落在结算档 / ±1 档的比例与原始偏差，按起报距当地 15:00 的提前量画曲线；只读，不进任何决策"},
  "OOS 打分": {layer:"概率层 · 读数", status:"audit",
    role:"样本外 CRPS / Brier / NLL 够不够格"},
  // Charter 281: P0 clean 4-section architecture (Overview -> Mean -> Variance -> Distribution).
  "P0 总览": {layer:"P0 · 总览", status:"live",
    role:"一眼看清准不准、用了哪些预报、有没有缺数据异常、全天升温曲线是否正常"},
  "均值": {layer:"P0 · 报几度", status:"live",
    role:"集合预报与单一预报各自偏多少、准不准、各占几成合成最终中心温度"},
  "方差": {layer:"P0 · 多拿不准", status:"live",
    role:"总波动拆解（族内 vs 族间 vs 两拨分歧）与各家集合放大倍数/宽度比体检"},
  "分布": {layer:"P0 · 准不准", status:"live",
    role:"把均值与方差切进温度桶后的最终表现（对比单用集合）与默认折叠的技术明细"},
  "逐站校准排序": {layer:"概率层 · 读数", status:"audit",
    role:"每站的中心偏差（真值−均值，档）与宽度÷误差各排一次名，站名点开最新挂牌的盘口"},
  // --- edge: what our probability is worth against the market ---
  "真值落位": {layer:"边际层 · 验收", status:"audit",
    role:"真值在市场价 × 模型概率上的落位"},
  "兑现层（当前版本）": {layer:"兑现层", status:"audit",
    role:"P0 / P1 拟合与验收状态"},
  "WRF 最高温预报": {layer:"WRF", status:"audit",
    role:"外置盘 WRF 各配置的当地日最高温对正式真值；只显示，不进任何层"},
  "校准：每个桶 · 买入的桶": {layer:"兑现层 · 二元校准", status:"audit",
    role:"二元 LogLoss（我方−市场），仅评价"},
  // --- live: the lanes that send, and the book they send into ---
  "秤砣线 · 宪章 146": {layer:"实盘 · 车道", status:"live",
    role:"阶段首个决策，模型众数桶被市场定在价带内 → 买一上方一档挂 post-only，一站日一笔"},
  "Proper 下注线 · 宪章 231": {layer:"实盘 · 车道", status:"live",
    role:"P0 首决策、距结算 >36h：s = log(p/q) 定方向与份数（YES/NO 双边），各腿买一加一档 post-only 最短有效期，未成交重挂到成交"},
  "远尾做空 H1 · 宪章 234": {layer:"实盘 · 车道", status:"live",
    role:"纯市场价与市场众数距离筛选远尾，在 P0 首决策 FOK 买 NO"},
  "反向线 B · 宪章 277": {layer:"实盘 · 车道", status:"live",
    role:"P0 >36h 分歧大时对模型众数买 NO；模型只定方向（A 随 P0-M 删除，宪章 283）"}, 
  "融合权重候选": {layer:"概率层 · 融合", status:"live",
    role:"宪章 199：09-24 起服务融合权重；前向记账比融合与席位权重，并列切换后的研究候选"},
  // --- the book's own account ---
  "策略看板": {layer:"实盘 · 读数", status:"audit",
    role:"实盘赚没赚：总账、对比、风险、曲线"},
  "站点闸门": {layer:"执行层 · 运维", status:"audit",
    role:"开关能不能翻、翻了之后哪几道门还拦着"},
  "每日统计": {layer:"实盘 · 读数", status:"audit",
    role:"实盘每天下了几站、成交多少、结算赚没赚"},
  "逐站逐日明细": {layer:"实盘 · 读数", status:"audit",
    role:"每个站日实盘挂了哪些桶、买到了哪些"},
  // --- expansion: dual-track expansion temperature markets (`Daily T_min` + `NASA GISS LOTI`) ---
  "新赛道准入与总账": {layer:"新赛道 · 准入五门与风控总账", status:_EXP_KIND_NOW,
    role:"隔离库 expansion_temp_ssot.db 端到端闭环：7d/14d 多档 L2 积累进度、五道实盘准入硬门槛与双线独立凯利风控拨盘"},
  "赛道I · 24城每日最低温": {layer:"新赛道 I · 夜间 SBL 四层核 (daily_tmin_sbl)", status:_EXP_KIND_NOW,
    role:"滚动 60d 因果重拟 P0-Tmin → 6 通道夜间 SBL 生存乘积 Stage-A → U 型双谷权重 Stage-B → 亚时 MADIS/ASOS 防下穿与多档 L2 扫盘"},
  "赛道II · NASA GISS 全球距平": {layer:"新赛道 II · 全球温度积分核 (macro_giss_loti)", status:_EXP_KIND_NOW,
    role:"ERA5 2t_global 1951–1980 基线实测 + 6 大全球集合 15d 余弦纬度加权轨迹 + 因果 EWMA ERSSTv5 海温基差校准"},
  "新赛道订单与终审对账": {layer:"新赛道 · 网关契约订单与次日首报终审", status:"audit",
    role:"59 场裁决漏斗、已过生产 build_place_order_payload 整美分 FOK 校验的订单盯市账本，以及次日首份常规 METAR 自动真值对账"},
};
// The old chain is the fallback: say how many live station-days fall back to it now.
(()=>{
  const F = (D.p0_ngr || {}).fleet || {};
  if(!F.station_days) return;
  const n = F.station_days - (F.served || 0);
  Object.values(LANES).filter(L => L.status === "fallback")
    .forEach(L => { L.note = `分布回归（宪章 281）未服务的站日才走这条链；最近 ${F.hours} 小时 ${n} / ${F.station_days} 个站日在用`; });
})();
// Shown strategy lanes read their own switch from the live control payload.
(()=>{
  const sw=(D.live_readiness||{}).strategy_lanes||{};
  [["秤砣线 · 宪章 146","tiebreak"],["Proper 下注线 · 宪章 231","proper_bet"],
   ["远尾做空 H1 · 宪章 234","tail_short"],["反向线 B · 宪章 277","fade_p0"]]
    .forEach(([name,key])=>{
      if(LANES[name] && key in sw) LANES[name].status = sw[key] ? "live" : "off";
    });
})();
const LANE_WORD = {live:"已上线", shadow:"影子", off:"已关闭", audit:"读数", fallback:"回退链"};
const LANE_TONE = {live:"green", shadow:"amber", off:"red", audit:"", fallback:""};
const LANE_NOTE = {
  live:"生产正在按它执行",
  shadow:"只记账，不改任何决策",
  off:"已接线但当前不在路径上",
  audit:"不是规则，是对已发生的事的测量",
  fallback:"分布回归（宪章 281）未服务的站日才走这条链",
};
const laneStrip = (name) => {
  const L = LANES[name];
  if(!L) return "";
  return `<div class="lane" data-lane="${L.status}" title="${h(L.layer)}：${h(L.role)}（${h(LANE_WORD[L.status] || L.status)}，${h(L.note || LANE_NOTE[L.status] || "")}）">
    <span class="lane-l">${h(L.layer)}</span>
    <span class="lane-r">${h(L.role)}</span>
    <span class="lane-s"><span class="pill ${LANE_TONE[L.status] || ""}">${
      h(LANE_WORD[L.status] || L.status)}</span><span class="muted">${
      h(L.note || LANE_NOTE[L.status] || "")}</span></span></div>`;
};
const STARRED = new Set([]);
// Sections folded by default, the heading (and its staleness note) the toggle
// (user 2026-10-10「六大模型的离散度：默认折叠」「逐站校准排序：默认折叠」
// 「单系统宽度校准：默认折叠」).
const FOLDED = new Set();
const foldSection = (body, stale) => {
  const m = /^\s*(<h2[\s\S]*?<\/h2>)/.exec(body);
  if(!m) return body;
  let rest = body.slice(m[0].length);
  if(stale && rest.startsWith(stale)) rest = rest.slice(stale.length);
  return `<details class="sec-fold" open><summary>${m[1]}${stale || ""}</summary>${rest}</details>`;
};
// The strip rides INSIDE the section, above its <h2>, and only when the
// section rendered something: an empty section is guarded out of the page
// on purpose, and a lane strip would put it back as a chip pointing at
// nothing.  The jump bar still reads the heading, which sits below.
const SECTION_CACHE_NAMES={truth_landing:"真值落点",
    scorecard:"校准计分卡",skill:"模型技巧",member_hit_curve:"成员命中率曲线",
    center_landing_previous:"真值离均值多远（上一版）",
    model_accuracy_trend:"模型准不准走势",stage_hit_rate_daily:"三阶段每日命中率",station_calibration_windows:"逐站校准排序（7/30 天与累计）",p1_path_skill:"P1 温度路径",
    ssot_capacity:"SSOT 容量",
    center_landing_version:"真值离均值多远（本版）",scorecard_previous:"校准计分卡（上一版）",
    run_cadence:"模型出报节奏",member_depth:"成员深度",member_admission:"成员准入",members:"成员",
    certificate_authority:"证书授权",
    chain_volume:"链路量",chain:"链路",truth_coverage:"真值覆盖",truth_materialization:"真值物化",
    single_system_width:"单系统宽度",consensus_bridge:"共识桥",precip_classification:"降水分类",regional_usage:"区域模型使用",
    mos_bayes_live:"P0＋MOS 贝叶斯实时态",
    p1_joint_likelihood:"旧 P1 联合似然（已退役）",correction_and_weights:"订正与权重表",gaps:"缺口",oos_scores:"OOS 评分",serving_weights:"服务权重",
    center_width:"宽度层",live_days:"每日统计",
    live_readiness:"上线闸门",live_money:"资金",observation_intake:"观测入库",hosted_sweeps:"托管 sweep"};
// The caches this section read, and the caches that fed those, that were
// reused from an earlier build: named in the section, oldest first, amber when
// past their lifetime.  The footer keeps only what no section claimed.
function sectionStaleness(reads){
  const c = D.section_cache || {};
  const hits = new Set();
  Object.entries(c).forEach(([name, v]) => {
    const keys = (v && v.payload_keys) || [name];
    if(keys.some(k => reads.has(k)) || reads.has(name)) hits.add(name);
  });
  const queue = [...hits];
  while(queue.length){ const n = queue.pop();
    ((c[n] || {}).fed_by || []).forEach(up => { if(!hits.has(up)){ hits.add(up); queue.push(up); } }); }
  hits.forEach(n => SEC_ATTRIBUTED.add(n));
  const reused = [...hits].filter(n => c[n] && c[n].reused)
    .sort((a, b) => (Number(c[b].age_sec) || 0) - (Number(c[a].age_sec) || 0));
  if(!reused.length) return "";
  const NAME = SECTION_CACHE_NAMES;
  const age = n => { const m = Math.round((Number(c[n].age_sec) || 0) / 60);
    return m >= 120 ? `${(m / 60).toFixed(m >= 1440 ? 0 : 1)} 小时前` : `${m} 分钟前`; };
  const stale = reused.filter(n => c[n].stale);
  const items = reused.map(n => `<span class="${c[n].stale ? "down" : "muted"}">${h(NAME[n] || n)} ${age(n)}${c[n].stale ? "（超期）" : ""}</span>`).join("、");
  return `<div class="stale-note${stale.length ? " is-stale" : ""}" title="分页渲染：区块只在生产空隙里读库，按各自节奏重算；这里列的是本节用到、沿用了之前算好的数据">${
    stale.length ? `<b>⚠ 本节数据未按时刷新</b>` : `<span class="muted">本节沿用缓存</span>`}：${items}</div>`;
}
const sec = (fn, name, id) => {
  const reads = new Set();
  const outer = SEC_READS;
  SEC_READS = reads;
  let body;
  try { body = safe(fn, name); } finally { SEC_READS = outer; }
  if(outer) reads.forEach(k => outer.add(k));
  const stale = body && body.trim() ? sectionStaleness(reads) : "";
  if(stale) body = body.replace(/(<\/h2>)/, `$1${stale}`) + (/<\/h2>/.test(body) ? "" : stale);
  if(FOLDED.has(name) && body && body.trim()) body = foldSection(body, stale);
  const lane = body && body.trim() ? LANES[name] : null;
  return `<section class="sec" id="${id}" data-name="${name}"${
    lane ? ` data-lane="${lane.status}"` : ""}${
    STARRED.has(name) ? ` data-star="1"` : ""}>${
    lane ? laneStrip(name) : ""}${body}</section>`;
};

// A sub-heading inside an area: not a section, so it carries no jump chip
// and no guard -- it names the kind of thing the sections under it are.
const subHtml = (item) => `<div class="subgroup" data-lane="${
  item.status || ""}"><div class="subgroup-t">${h(item.sub)}${
  item.status ? ` <span class="pill ${LANE_TONE[item.status] || ""}">${
  h(LANE_WORD[item.status] || item.status)}</span>` : ""}</div>${
  item.note ? `<div class="subgroup-n muted">${h(item.note)}</div>` : ""}</div>`;
// A container: its kind's colour on the border and title, a word for the
// kind, the note, then its sections under their usual guards.
const boxHtml = (g, item, i) => {
  const kind = BOX_KIND[item.kind] || BOX_KIND.audit;
  const subnav = Array.isArray(item.subnav) && item.subnav.length
    ? ` data-subnav="${h(item.subnav.map(([tid, lbl]) => `${tid}|${lbl}`).join(";"))}"` : "";
  return `<div class="box" id="box-${g.id}-${i}" style="--box:${kind.tone}" data-kind="${item.kind || ""}" data-nav="${h(item.nav || "")}" data-title="${h(item.box)}"${subnav}>
    <div class="box-t">${h(item.box)} <span class="box-k">${kind.word}</span></div>
    ${item.note ? `<div class="box-n muted">${h(item.note)}</div>` : ""}
    ${item.sections.map((sub, j) => sec(sub[0], sub[1], `sec-${g.id}-${i}-${j}`)).join("")}</div>`;
};
const buildGroupHtml = () => GROUPS.map(g => `<section class="group" data-group="${g.id}"
  style="--tone:${g.tone}">
  <div class="grouptitle">${g.label}<span class="muted">${g.note}</span></div>
  ${g.intro ? safe(g.intro, `${g.label}逻辑图`) : ""}
  ${g.sections.map((item, i) => Array.isArray(item)
    ? sec(item[0], item[1], `sec-${g.id}-${i}`)
    : item.box ? boxHtml(g, item, i) : subHtml(item)).join("")}</section>`).join("");

// The bar is the first thing on the page (user ruling, 2026-09-09).  It was
// already sticky, but sitting under the banner and the live-readiness
// section meant it only became a navigation after the reader had scrolled
// past the two longest blocks on the page -- which is the scroll it exists
// to save.  First element, stuck at zero, visible from the first pixel.
// Live readiness is no longer one of the sections below the bar: it is
// rendered in the head area, directly under the banner that carries the
// LIVE switch (user ruling, 2026-08-31).  The switch and the gates that
// decide whether flipping it does anything are one question, and they were
// split by the tab bar and the overview strip.  It keeps its own .sec
// wrapper, so it still gets a jump chip -- the first one.
// The day-level account, in the order a reader walks it: the strip, the
// per-day table, the per-station-day detail, and then the three tables
// that answer questions the detail raises -- how each station does across
// days, which books were abnormal, and why a station did not seat (user
// ruling, 2026-08-29).  These three used to sit in the market group, two
// scrolls away from the rows they explain.
// The homepage is a dashboard: the health strip, the portfolio tiles and
// their charts, and the day table they summarise (user ruling,
// 2026-08-30).  The four per-station-day tables that used to sit here are
// a different kind of reading -- you go to them with a question, you do
// not scan them -- so they move into their own area together, keeping the
// order the reader asked for: detail first, then the three tables that
// answer what the detail raises.
// 2026-09-16 (user rulings): 逐站汇总（跨日） merged into the go-live
// station table, 没建仓是因为什么 moved inside 逐站逐日明细, and the
// ledger ↔ production guard left the page with the paper readings.
const TOP = [[pnlCalendar, "盈亏日历与策略看板"]];
// The area above the tabs is the fifth kind of reading and wears a title
// and a colour like the four below it; the jump bar paints its chips in the
// same colour.
const TOP_AREA = {label:"实盘", tone:"#7ee787",
  note:"盈亏日历、策略数据看板、站点闸门与站点看板"};

// Which sections on this page were reused from the previous build, and how
// old each one is.  A cached section that quietly stops refreshing is the
// failure this whole mechanism can cause, so its age is printed rather than
// left for someone to infer from a number that stopped moving.
function topStaleCacheNote(){
  const c=D.section_cache||{};
  const NAME=SECTION_CACHE_NAMES;
  // User 2026-12-01「底部仅仅显示前三超期（最旧）」+「底部超期移动到顶部：系统健康看板板块」:
  // show only the 3 oldest stale caches inside the top 系统健康 card.
  const stale=Object.entries(c)
    .filter(([,v])=>v&&v.reused&&v.stale)
    .sort(([,a],[,b])=>(Number(b.age_sec)||0)-(Number(a.age_sec)||0));
  if(!stale.length) return "";
  const fmt = ([k,v]) => {
    const m = Math.round((Number(v.age_sec)||0)/60);
    return `${NAME[k]||k} ${m >= 120 ? (m/60).toFixed(m >= 1440 ? 0 : 1) + " 小时前" : m + " 分钟前"}`;
  };
  const top3 = stale.slice(0, 3).map(fmt).join("、");
  const full = stale.map(fmt).join("、");
  const extra = stale.length > 3 ? ` 等共 ${stale.length} 项` : "";
  return `<div class="stale-note is-stale" style="margin-top:6px" title="${h("全部超期缓存：" + full)}"><b>⚠ 最旧超期（前${Math.min(3, stale.length)}）</b>：${h(top3)}${extra}</div>`;
}

document.getElementById("app").innerHTML =
  `<div class="topnav" id="topnav">
    <div class="navtop">
      <button type="button" class="nav-home" id="nav-toggle-stations" aria-controls="sd-st-pick" aria-expanded="false" title="悬停或点按展开站点列表">显示站点</button>
      <div id="sec-health" data-name="系统健康">${safe(head, "页头")}</div>
      ${navSatelliteCoverage()}
      <a class="nav-home" id="nav-seb" href="http://127.0.0.1:8791/seb_bsm.html" target="_blank" rel="noopener"
        title="独立全屏打开当前站点的 SEB-BSM v2.2.1 状态机与时间轴看板">SEB-BSM ↗</a>
      ${tabs.replace('<nav class="tabs"', '<nav class="tabs" hidden')}
      <span id="nav-theme"></span></div>
    <div id="sd-st-pick" style="display:none" class="sd-st-pick sd-st-head">${sdStationPicker()}</div>
    <nav class="jump" id="jump" aria-label="区块"></nav></div>` +
  `<section class="toparea" style="--tone:${TOP_AREA.tone}">` +
  // The lane switches sit with the P&L calendar (user 2026-10-18「把head区的开关
  // 移动到“盈亏日历”区」); the sticky head keeps 首页 and the station board.
  `<div class="lc-panel">${safe(liveControlStrip, "实盘控制")}</div>` +
  TOP.map(([fn, name], i) => sec(fn, name, `sec-top-${i}`)).join("") +
  `</section>` +
  `<section class="toparea" style="--tone:${TOP_AREA.tone}">
    <div class="grouptitle">${TOP_AREA.label}<span class="muted">${TOP_AREA.note}</span></div>` +
  // 策略数据看板已并入顶部「盈亏日历与策略看板」板块；此处保留站点闸门与站点看板。
  sec(liveReadiness, "站点闸门", "sec-live-readiness") +
  sec(stationDayPanel, "站点看板", "sec-station-day") +  // 单站日 until 2026-10-10 (user「单站日改为站点看板」)
  `</section>` +
  `<div id="groups-lazy-host"></div>` +
  `<footer>数据生成于 ${h(D.generated_at_utc)} · 只读页面，不写任何数据 ·
    <a href="#" id="footer-top">返回顶部</a></footer>`;
(() => {
  const slot = document.getElementById("health-stale-top");
  if(slot) slot.outerHTML = topStaleCacheNote();
  const sebLink = document.getElementById("nav-seb");
  if(sebLink) sebLink.addEventListener("click", () => {
    const st = (typeof SD !== "undefined" && SD && SD.station) ? SD.station : "ZUUU";
    const isLocal = location.protocol === "file:" || ["127.0.0.1","localhost"].includes(location.hostname);
    sebLink.href = `${isLocal ? "http://127.0.0.1:8791/seb_bsm.html" : "./seb_bsm.html"}?station=${encodeURIComponent(st)}&v=16`;
  });
  const stToggle = document.getElementById("nav-toggle-stations");
  const stPick = document.getElementById("sd-st-pick");
  if(stToggle && stPick){
    let closeTimer;
    const setOpen = open => {
      clearTimeout(closeTimer);
      stPick.style.display = open ? "" : "none";
      stToggle.textContent = open ? "隐藏站点" : "显示站点";
      stToggle.setAttribute("aria-expanded", String(open));
    };
    const inside = node => node instanceof Node && (stToggle.contains(node) || stPick.contains(node));
    for(const el of [stToggle, stPick]){
      el.addEventListener("pointerenter", e => {
        if(e.pointerType === "mouse") setOpen(true);
      });
      el.addEventListener("pointerleave", e => {
        if(e.pointerType === "mouse" && !inside(e.relatedTarget)){
          // Leave time to cross the gap between the button and the list.
          closeTimer = setTimeout(() => setOpen(false), 180);
        }
      });
      el.addEventListener("focusout", e => {
        if(e.relatedTarget && !inside(e.relatedTarget) && !el.matches(":hover")) setOpen(false);
      });
      el.addEventListener("keydown", e => {
        if(e.key === "Escape"){
          stToggle.focus();
          setOpen(false);
        }
      });
    }
    stToggle.addEventListener("click", () => setOpen(stToggle.getAttribute("aria-expanded") !== "true"));
    document.addEventListener("pointerdown", e => {
      if(!inside(e.target) && stToggle.getAttribute("aria-expanded") === "true") setOpen(false);
    });
  }
})();

// Prose folds away by default (user ruling, 2026-08-18).  Done BEFORE
// paintJump/spy so we never invalidate a forced synchronous layout during boot.
function foldProseIn(root){
  (root || document).querySelectorAll(".why,.sub").forEach(node=>{
    if(node.parentNode && node.parentNode.classList && node.parentNode.classList.contains("note")) return;
    if(node.querySelector("table,.card")) return;
    const prev=node.previousElementSibling;
    if(prev&&prev.classList.contains("note")){prev.appendChild(node);return;}
    const box=document.createElement("details");
    box.className="note";
    box.open=true;
    box.innerHTML="<summary>说明</summary>";
    node.parentNode.insertBefore(box,node);
    box.appendChild(node);
  });
}
function openAllDetailsIn(root){
  (root || document).querySelectorAll("details").forEach(det => {
    if(det.dataset.defaultOpened === "1") return;
    if(det.dataset.sdFold) return;
    det.dataset.defaultOpened = "1";
    det.open = true;
    if(det.dataset.lazyId && typeof mountLazyNode === "function") mountLazyNode(det);
  });
}
foldProseIn(document);
openAllDetailsIn(document);

// Which group is showing survives a reload, because the page is reloaded
// far more often than the question being asked of it changes.  "全部" is
// the old single-column page, one click away, for anyone reading it top to
// bottom or searching it with the browser's own find.
(function(){
  const nav = document.getElementById("tabs");
  if(!nav) return;
  // User 2026-10-06「head区的分类去掉」: the area tabs are not shown; every
  // area is on the page and the left index is the way around it.
  let current = "all";
  const known = new Set(GROUPS.map(g=>g.id).concat(["all"]));
  if(!known.has(current)) current = GROUPS[0].id;
  const jump = document.getElementById("jump");
  const bar = document.getElementById("topnav");
  const esc = (t) => String(t).replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;").replace(/</g, "&lt;");
  let home = document.getElementById("nav-home");
  const HOME_BTN_HTML = `<button type="button" class="nav-home jump-home" id="nav-home"
    title="回到页首并刷新整个看板"><svg viewBox="0 0 16 16"
    fill="none" stroke="currentColor" stroke-width="1.8"
    stroke-linejoin="round" aria-hidden="true"><path
    d="M2.5 7.2 8 2.6l5.5 4.6V13a.9.9 0 0 1-.9.9H9.8V10H6.2v3.9H3.4a.9.9 0 0 1-.9-.9z"/></svg><span>首页</span></button>`;
  const chip = (node) => {
    if(node.classList.contains("box")) return boxChip(node);
    if(!node.firstElementChild) return "";
    const head2 = node.querySelector("h2");
    const full = head2
      ? head2.textContent.trim().replace(/\s+/g, " ")
      : (node.dataset.name || "");
    if(!full) return "";
    const short2 = (node.dataset.name || "").split(/[（(]/)[0].trim()
      || full.split(/[：（(·]/)[0].trim() || full;
    // The lane dot rides the chip too (user ruling, 2026-09-13): the bar is
    // where a reader picks a section, so "is this one live or shadow" has
    // to be answerable before the click, not after it.
    const lane = node.dataset.lane;
    const laneWord = {live:"已上线", shadow:"影子", off:"已关闭", fallback:"回退链"}[lane];
    // The station board's chip carries the station showing (sdNavStation
    // keeps it in step when the reader switches).
    const label = node.id === "sec-station-day" && typeof sdStationName === "function"
      ? `${short2} · ${sdStationName()}` : short2;
    const button = `<button type="button" data-goto="${node.id}" title="${
      esc(full + (laneWord ? " · " + laneWord : ""))}"${
      lane ? ` data-lane="${esc(lane)}"` : ""}${
      node.dataset.star ? ` class="star"` : ""}>${esc(label)}</button>`;
    // 一键刷新 at the station board's right (user 2026-10-15「导航栏“站点看板”右边
    // 增加一个“一键刷新”」): the panel's own forced re-read, from anywhere.
    return node.id === "sec-station-day"
      ? `<span class="jump-row">${button}<button type="button" class="jump-act" data-sd-refresh="1" title="重新读取当前站点的看板数据（不等自动检查）">一键刷新</button></span>${SD_PARTS_HTML}`
      : button;
  };
  // The station board's parts, listed under its entry (user 2026-10-15「把导航
  // 栏的"站点看板"下展开」).  The panel is drawn after the page by its own
  // fetch and redrawn per station, so each entry finds its heading by text
  // when clicked -- the first one, i.e. today's while today is on the board.
  // 今日/明日 are the panel's day tabs: the entry switches the tab and lands on
  // it; the rest are searched in the day showing.
  // The day tabs are found by their role, not their label: tomorrow's tab
  // reads "D+1 10-18", so the text "明日" never matched and the entry did
  // nothing (user 2026-10-17 「点击导航栏的“明日”，无法切换至“明日”视角」).
  // 曲线汇总 lands on the comparison chart (user 2026-10-18「曲线汇总加到导航栏」).
  // In page order (user 2026-11-02 「导航栏也要改下顺序」): TAF and METAR sit in 旁证 at the top.
  const SD_PARTS = [["p0", ".sd-box-h", "模型预测", "hot"], ["盘前信号", ".sd-box-h", "预测（盘前预报）", "hot"],
    ["METAR 实况", ".sd-t", "METAR 实况", "hot"],
    ["pseb", ".sd-box-h", "SEB-BSM 盘中物理状态机", "hot"],
    ["p1", ".sd-p1-hero-title", "P1 概率", "hot"],
    ["执行层", ".sd-box-h", "执行层", "hot"]];
  // "hot" entries stand out (user 2026-10-15「逐小时云与辐射：实况对预报：改为
  // 逐小时实况对预报，导航栏也突出！」).
  const SD_PARTS_HTML = `<span class="jump-sub">${SD_PARTS.map(([label, sel, text, hot]) =>
    `<button type="button" data-sd-part="${esc(sel)}|${esc(text)}"${hot ? ' class="jump-hot"' : ""}>${esc(label)}</button>`).join("")}</span>`;
  // A container's chip: its short name, the whole title on hover, live when
  // the container is, starred when a section inside is.
  const boxChip = (node) => {
    const full = node.dataset.title || "";
    const name = node.dataset.nav || full.split(/[：（(]/)[0].replace(/^[①-⑨]\S*\s*/, "").trim();
    if(!name || !node.querySelector(".sec")) return "";
    const mainBtn = `<button type="button" data-goto="${node.id}" title="${esc(full)}"${
      node.dataset.kind === "live" ? ` data-lane="live"` : ""}${
      node.querySelector(".sec[data-star]") ? ` class="star"` : ""}>${esc(name)}</button>`;
    const rawSub = node.dataset.subnav || "";
    if(!rawSub) return mainBtn;
    const subBtns = rawSub.split(";").map(pair => {
      const [tid, lbl] = pair.split("|");
      return (tid && lbl) ? `<button type="button" data-goto="${esc(tid)}">${esc(lbl)}</button>` : "";
    }).filter(Boolean).join("");
    return subBtns ? `${mainBtn}<span class="jump-sub">${subBtns}</span>` : mainBtn;
  };
  // One run of chips per area, behind the area's caption, wrapping as a unit.
  const run = (label, tone, nodes) => {
    const chips = nodes.map(chip).filter(Boolean);
    if(!chips.length) return "";
    const symbol = label === TOP_AREA.label
      ? '<path d="M2 11h4l2-6 4 11 2-7 2 2h4"/>'
      : (label === "新赛道"
        ? '<path d="M11 3v10.5a3.5 3.5 0 1 1-3 0V3a1.5 1.5 0 0 1 3 0zM15 6h4M15 10h3"/>'
        : '<path d="m3 7 8-4 8 4-8 4zM3 11l8 4 8-4M3 15l8 4 8-4"/>');
    return `<span class="jump-area" style="--tone:${esc(tone || "var(--accent)")}">
      <span class="jump-g"><svg class="jump-symbol" viewBox="0 0 22 22" aria-hidden="true">${symbol}</svg>${esc(label)}</span>
      <span class="jump-run">${chips.join("")}</span></span>`;
  };
  let spyItems = [];
  const paintJump = () => {
    if(!jump) return;
    // "实盘", not "账本": every section above the tabs reads the live book
    // since 2026-09-16, and "账本" read as the paper ledger.
    const runs = [run(TOP_AREA.label, TOP_AREA.tone,
        [...document.querySelectorAll(".toparea > .sec")])]
      .concat([...document.querySelectorAll(".group:not([hidden])")].map(g => {
        const G = GROUPS.find(x => x.id === g.dataset.group) || {};
        // By container where an area has them (user 2026-10-10「菜单栏的顺序和分类
        // 优化一下，按照大类分，细类不单独体现」); a bare section keeps its own chip.
        return run(G.short || G.label || "", G.tone || "",
          [...g.children].filter(n => n.classList.contains("box") || n.classList.contains("sec")));
      }));
    jump.innerHTML = HOME_BTN_HTML + runs.filter(Boolean).join("");
    home = document.getElementById("nav-home");
    spyItems = [...jump.querySelectorAll("button[data-goto]")].map(b => {
      const node = document.getElementById(b.dataset.goto);
      return node ? {b, node, group: node.closest(".group")} : null;
    }).filter(Boolean);
    if(!spyQueued){ spyQueued = true; requestAnimationFrame(spy); }
    if(typeof sdNavStation === "function") sdNavStation();
  };
  // Which section is under the bar: the last one whose top has scrolled up
  // past it.  An area's title counts as a boundary -- once it is under the
  // bar the reader has left the section above it, even before the area's
  // first section arrives, which is exactly where a tab click lands.  Above
  // the first section the reader is at the page head, and the home button
  // is the one lit.
  let spyQueued = false;
  let spyCurrent = null;
  function spy(){
    spyQueued = false;
    if(!jump) return;
    // At the top of the page, avoid querying getBoundingClientRect() on
    // off-screen content-visibility:auto sections (which forces full layout).
    if(window.scrollY < 10){
      if(spyCurrent){ spyCurrent.removeAttribute("aria-current"); spyCurrent = null; }
      if(home) home.dataset.here = "1";
      return;
    }
    const line = (bar ? bar.getBoundingClientRect().bottom : 0) + 24;
    let here = null, area = null, passed = false;
    for(let i = 0; i < spyItems.length; i++){
      const {b, node, group} = spyItems[i];
      if(!node.offsetParent) continue;
      if(group && group !== area){
        area = group;
        if(group.getBoundingClientRect().top <= line){ here = null; passed = true; }
      }
      if(node.getBoundingClientRect().top <= line){ here = b; passed = true; }
    }
    if(spyCurrent && spyCurrent !== here) spyCurrent.removeAttribute("aria-current");
    if(here && spyCurrent !== here) here.setAttribute("aria-current", "true");
    spyCurrent = here;
    if(home) home.dataset.here = passed ? "" : "1";
  }
  window.addEventListener("scroll", () => {
    if(spyQueued) return;
    spyQueued = true;
    requestAnimationFrame(spy);
  }, {passive: true});
  // Land the heading below the sticky bar instead of underneath it.
  const goTo = (node) => {
    if(!node) return;
    const offset = (bar ? bar.offsetHeight : 0) + 10;
    const y = node.getBoundingClientRect().top + window.scrollY - offset;
    window.scrollTo(0, Math.max(0, y));
  };
  const paint = () => {
    document.querySelectorAll(".group").forEach(sec => {
      sec.hidden = current !== "all" && sec.dataset.group !== current;
    });
    nav.querySelectorAll("button").forEach(b => {
      b.dataset.active = b.dataset.tab === current ? "1" : "";
    });
    paintJump();
  };
  const onJumpClick = (ev) => {
    if(ev.target.closest("#nav-home")){
      try{ sessionStorage.removeItem("board-hot-scroll"); }catch(e){}
      if(window.history && "scrollRestoration" in window.history){
        window.history.scrollRestoration = "manual";
      }
      if(window.location.hash && window.history && typeof window.history.replaceState === "function"){
        window.history.replaceState(null, "", window.location.pathname + window.location.search);
      }
      window.scrollTo(0, 0);
      window.location.reload();
      return;
    }
    const again = ev.target.closest("button[data-sd-refresh]");
    if(again){
      if(typeof sdFetch !== "function" || again.disabled) return;
      sdFetch(true);
      again.disabled = true; again.textContent = "刷新中…";
      const wait = setInterval(() => {
        if(SD.busy) return;
        clearInterval(wait); again.disabled = false; again.textContent = SD.err ? "刷新失败" : "一键刷新";
      }, 300);
      return;
    }
    const part = ev.target.closest("button[data-sd-part]");
    if(part){
      const [sel, text] = part.dataset.sdPart.split("|");
      if(sel === "tab"){
        const tab = [...document.querySelectorAll("#sd-body .sd-daytab[data-sd-tab]")].find(b => b.dataset.sdRole === text);
        if(tab) tab.click();
        goTo(document.querySelector("#sd-body .sd-tabs"));
        return;
      }
      let node = [...document.querySelectorAll(`#sec-station-day ${sel}`)]
        .find(e => e.textContent.includes(text) && !e.closest("[hidden]"));
      // Non-today tabs (yesterday/ahead) do not mount the live SEB-BSM shadow panel;
      // fall back to the visible day's SEB physics breakdown / tri-dist / P1 card.
      if(!node && text.includes("SEB-BSM")){
        const visDay = document.querySelector("#sec-station-day .sd-day:not([hidden])");
        if(visDay){
          node = visDay.querySelector(".sd-p1-col-phys")
            || visDay.querySelector(".sd-seb-kpi")
            || visDay.querySelector(".sd-tri-box")
            || visDay.querySelector(".sd-p1-hero-title")
            || visDay.querySelector(".sd-box-p1");
          const sebDet = node && (node.matches("details.sd-seb-detail") ? node : node.querySelector("details.sd-seb-detail"));
          if(sebDet) sebDet.open = true;
        }
      }
      if(!node) node = document.querySelector("#sd-body .sd-tabs") || document.getElementById("sec-station-day");
      for(let d = node && node.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) d.open = true;
      goTo(node);
      return;
    }
    const button = ev.target.closest("button[data-goto]");
    if(!button) return;
    if(typeof window.__mountDeferredGroups === "function") window.__mountDeferredGroups();
    const target = document.getElementById(button.dataset.goto);
    for(let d = target && target.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) d.open = true;
    goTo(target);
  };
  if(jump) jump.addEventListener("click", onJumpClick);
  // The edge map's nodes land on their sections.
  document.addEventListener("click", (ev) => {
    const node = ev.target.closest("[data-goto-name]");
    if(!node) return;
    if(typeof window.__mountDeferredGroups === "function") window.__mountDeferredGroups();
    const name = node.dataset.gotoName;
    const found = [...document.querySelectorAll(".group:not([hidden]) .sec")]
      .find(s => s.dataset.name === name);
    goTo(found);
  });
  nav.addEventListener("click", (ev) => {
    const button = ev.target.closest("button[data-tab]");
    if(!button) return;
    if(typeof window.__mountDeferredGroups === "function") window.__mountDeferredGroups();
    current = button.dataset.tab;
    try{ localStorage.setItem("board-tab", current); }catch(e){}
    paint();
    // Switching groups from the top of the page used to change something
    // two thousand pixels below the fold and look like it did nothing.
    if(current !== "all") goTo(document.querySelector(
      `.group[data-group="${current}"]`));
  });
  paint();
  window.__paintNavJump = paint;
})();

function bindDayTabs(root){
  (root || document).querySelectorAll("[data-daytabs]").forEach(card => {
    if(card.dataset.daytabsBound === "1") return;
    card.dataset.daytabsBound = "1";
    const nav = card.querySelector(".daytabs");
    if(!nav) return;
    const key = "pane-" + card.dataset.daytabs;
    const show = (day) => {
      nav.querySelectorAll("button[data-day]").forEach(b => {
        b.dataset.active = b.dataset.day === day ? "1" : "";
      });
      card.querySelectorAll("[data-daypane]").forEach(pane => {
        const showIt = day === "all" || pane.dataset.daypane === day;
        if(showIt && pane.dataset.lazyId && typeof mountLazyNode === "function") mountLazyNode(pane);
        pane.hidden = !showIt;
      });
      card.dataset.dayall = day === "all" ? "1" : "";
    };
    nav.addEventListener("click", (ev) => {
      const button = ev.target.closest("button[data-day]");
      if(!button) return;
      show(button.dataset.day);
      if(card.dataset.remember){
        try{ localStorage.setItem(key, button.dataset.day); }catch(e){}
      }
    });
    if(card.dataset.remember){
      try{
        const saved = localStorage.getItem(key);
        if(saved && nav.querySelector(`button[data-day="${CSS.escape(saved)}"]`)) show(saved);
      }catch(e){}
    }
  });
}
bindDayTabs(document);

// Mount below-the-fold model calibration groups right after first paint so
// initial render and default landing on #sec-station-day stay snappy.
(function(){
  let mounted = false;
  const mount = () => {
    if(mounted) return;
    mounted = true;
    const host = document.getElementById("groups-lazy-host");
    if(!host) return;
    const html = buildGroupHtml();
    const wrap = document.createElement("div");
    wrap.innerHTML = html;
    foldProseIn(wrap);
    openAllDetailsIn(wrap);
    bindDayTabs(wrap);
    host.replaceWith(...wrap.childNodes);
    if(window.__lcState && typeof lcPaintGates === "function") lcPaintGates(window.__lcState);
    if(typeof window.__paintNavJump === "function") window.__paintNavJump();
  };
  window.__mountDeferredGroups = mount;
  if(typeof requestIdleCallback === "function"){
    requestAnimationFrame(() => requestIdleCallback(mount, {timeout: 800}));
  } else if(typeof requestAnimationFrame === "function"){
    requestAnimationFrame(() => setTimeout(mount, 250));
  } else {
    mount();
  }
})();

// A link to something behind an unchosen tab opens that tab first, so the
// browser's own jump lands on it instead of on a hidden element.
document.addEventListener("click", (ev) => {
  const link = ev.target.closest('a[href^="#"]');
  if(!link) return;
  const target = document.getElementById(link.getAttribute("href").slice(1));
  const pane = target && target.closest("[data-daypane]");
  if(!pane || !pane.hidden) return;
  const card = pane.closest("[data-daytabs]");
  const button = card && card.querySelector(
    `.daytabs button[data-day="${CSS.escape(pane.dataset.daypane)}"]`);
  if(button) button.click();
});

// Back to the top from the end of the page.  The floating "↑ 顶部" button
// left on 2026-09-16: 首页 in the sticky bar does the same from anywhere,
// and a second way to one place was one more thing on screen.
(function(){
  const link = document.getElementById("footer-top");
  if(link) link.addEventListener("click", (ev) => {
    ev.preventDefault();
    window.scrollTo(0, 0);
  });
})();

if(typeof initDelegatedTableSort === "function") initDelegatedTableSort();
else document.querySelectorAll("table").forEach(makeSortable);
document.addEventListener("toggle", (ev) => {
  const det = ev.target;
  if(det && det.tagName === "DETAILS" && det.open && det.dataset && det.dataset.lazyId && typeof mountLazyNode === "function"){
    mountLazyNode(det);
  }
}, true);
lcInit();

// The button lives in the static body rather than in a rendered section, so
// it still works on a page where every section failed to draw -- which is
// exactly when a reader is most likely to be squinting at it.
(function(){
  const button = document.getElementById("theme");
  // Into the bar once the bar exists; a page whose render failed has no
  // slot, and the button stays in its corner.
  const slot = document.getElementById("nav-theme");
  if(slot) slot.replaceWith(button);
  const paint = () => {
    const dark = document.documentElement.dataset.theme !== "light";
    const docked = button.parentElement !== document.body;
    button.textContent = dark ? (docked ? "☀" : "☀ 亮色")
                              : (docked ? "☾" : "☾ 暗色");
    button.title = dark ? "切换到亮色" : "切换到暗色";
    button.setAttribute("aria-label", button.title);
  };
  button.addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme !== "light";
    document.documentElement.dataset.theme = dark ? "light" : "dark";
    try{ localStorage.setItem("board-theme", dark ? "light" : "dark"); }
    catch(e){}
    paint();
  });
  paint();
})();

// Hot update (user ruling, 2026-09-16: 前端改为热更新).  Every save of the
// template redraws the page file in a second (``reinflate``) and writes its
// version beside it as a script, because a page opened from file:// may not
// fetch but may still load a script.  The open page polls the tiny version
// script every ten seconds.
// - User 2026-10-05「不要整页刷新渲染，丢失视角和输入」
// - User 2026-12-07「页面刷新不要全白刷新，只刷新相关数据」
// - User 2026-12-24「优化自动刷新，不弹窗」
// Never pop up a floating reload button and never force a white full-page
// reload while the tab is visible: refresh live data & payload fields in
// place, and silently swap the full template only while the tab stays hidden
// and idle (with scroll anchor + 单站日 inputs restored).
(function(){
  const KEY = "board-hot-scroll";
  const RELOAD_KEY = "board-hot-reloaded";
  // Where the reader was, by the section on screen and how far into it --
  // not a bare pixel offset, which the 单站日 panel (drawn a moment after
  // load, from the control server) would push off by its own height.
  const anchorNow = () => {
    const nav = document.getElementById("topnav");
    const navH = nav ? nav.getBoundingClientRect().bottom : 0;
    const secs = [...document.querySelectorAll(".sec")].filter(e => e.offsetParent);
    const sec = secs.find(e => e.getBoundingClientRect().bottom > navH + 4);
    return {path: location.pathname, y: window.scrollY,
      id: sec ? sec.id : null, off: sec ? sec.getBoundingClientRect().top : 0};
  };
  try{
    const saved = JSON.parse(sessionStorage.getItem(KEY) || "null");
    if(saved && saved.path === location.pathname){
      sessionStorage.removeItem(KEY);
      let until = Date.now() + 8000;
      const put = () => {
        if(Date.now() > until) return;
        const el = saved.id && document.getElementById(saved.id);
        if(el) window.scrollBy(0, el.getBoundingClientRect().top - saved.off);
        else window.scrollTo(0, saved.y);
      };
      // Late layout (the panel's first draw) calls this again; a reader who
      // scrolls in the meantime takes over.
      window.__boardRestoreAnchor = put;
      ["wheel", "touchstart", "keydown", "mousedown"].forEach(ev =>
        window.addEventListener(ev, () => { until = 0; }, {once: true, passive: true}));
      window.addEventListener("load", put);
      setTimeout(put, 0); setTimeout(put, 1500); setTimeout(put, 4000);
    }
  }catch(e){}
  const local = location.protocol === "file:"
    || location.hostname === "127.0.0.1" || location.hostname === "localhost";
  const isHttp = location.protocol === "http:" || location.protocol === "https:";
  // The station board site names its own version script (user 2026-11-06 「加上自动重载」).
  const siteVersion = window.__BOARD_VERSION_URL__;
  if(!siteVersion && (!local || !/\.html?$/.test(location.pathname))) return;
  const pageName = location.pathname.split("/").pop();
  const file = siteVersion || pageName.replace(/\.html?$/, "_version.js");
  const payloadFile = (!siteVersion && local && isHttp && /\.html?$/i.test(pageName))
    ? pageName.replace(/\.html?$/i, "_payload.json") : null;
  let asking = false, waiting = false, payloadFetching = false, bgTimer = null;
  let lastSeenVer = Number(PAGE_STAMP) || 0;
  let lastPayloadStamp = (typeof PAYLOAD_STAMP !== "undefined" && Number(PAYLOAD_STAMP)) || 0;
  const busyNow = () => (typeof lcBusy !== "undefined" && lcBusy > 0)
    || (typeof SD !== "undefined" && SD && SD.busy);
  const canAutoReload = (ver) => {
    try{
      const prev = JSON.parse(sessionStorage.getItem(RELOAD_KEY) || "null");
      if(prev && Math.abs(Number(prev.ver) - ver) < 0.0005) return false;
      if(prev && Date.now() - Number(prev.at || 0) < 30000) return false;
      return true;
    }catch(e){
      // Avoid a reload loop if sessionStorage is unavailable.
      return false;
    }
  };
  const reloadSilent = () => {
    if(!waiting || !document.hidden || busyNow()) return;
    if(!canAutoReload(lastSeenVer)) return;
    try{
      sessionStorage.setItem(KEY, JSON.stringify(anchorNow()));
      sessionStorage.setItem(RELOAD_KEY, JSON.stringify({ver: lastSeenVer, at: Date.now()}));
    }catch(e){ return; }
    if(typeof sdSave === "function") sdSave();
    location.reload();
  };
  const scheduleBackgroundReload = () => {
    if(!waiting || !document.hidden){
      if(bgTimer){ clearTimeout(bgTimer); bgTimer = null; }
      return;
    }
    if(bgTimer) return;
    bgTimer = setTimeout(() => {
      bgTimer = null;
      reloadSilent();
    }, 2000);
  };
  document.addEventListener("visibilitychange", scheduleBackgroundReload);
  const refreshLiveApis = () => {
    if(typeof sdFetch === "function") sdFetch(false);
    if(typeof sdFetchSkyFast === "function") sdFetchSkyFast(false);
    if(typeof pnlCalendarRefresh === "function") pnlCalendarRefresh(false);
    if(typeof lcApi === "function" && typeof lcRender === "function"
      && typeof lcSeq !== "undefined" && typeof lcBusy !== "undefined"
      && !lcBusy && !lcRetry && document.getElementById("lc-status")){
      const at = lcSeq;
      lcApi("/api/state").then(s => { if(lcSeq === at && !lcBusy) lcRender(s); },
        e => { if(lcSeq === at && e && e.lcDown && typeof lcDown === "function") lcDown(); });
    }
  };
  const applyPayloadUpdate = (next, buildStarted) => {
    if(!next || typeof next !== "object") return;
    if(!(buildStarted > lastPayloadStamp + 0.0005)) return;
    lastPayloadStamp = buildStarted;
    Object.keys(next).forEach(k => { D[k] = next[k]; });
    const hEl = document.getElementById("sec-health");
    if(hEl && typeof head === "function" && typeof safe === "function"){
      hEl.innerHTML = safe(head, "页头");
      const slot = document.getElementById("health-stale-top");
      if(slot && typeof topStaleCacheNote === "function") slot.outerHTML = topStaleCacheNote();
    }
    const lrEl = document.getElementById("sec-live-readiness");
    if(lrEl && typeof liveReadiness === "function" && typeof sec === "function"){
      const openStates = [...lrEl.querySelectorAll("details")].map(el => el.open);
      const tmp = document.createElement("div");
      tmp.innerHTML = sec(liveReadiness, "站点闸门", "sec-live-readiness");
      const nextSec = tmp.firstElementChild;
      if(nextSec){
        lrEl.className = nextSec.className;
        if(nextSec.dataset.lane) lrEl.dataset.lane = nextSec.dataset.lane;
        else delete lrEl.dataset.lane;
        lrEl.innerHTML = nextSec.innerHTML;
        if(typeof foldProseIn === "function") foldProseIn(lrEl);
        if(typeof openAllDetailsIn === "function") openAllDetailsIn(lrEl);
        lrEl.querySelectorAll("details").forEach((el, i) => { if(openStates[i] != null) el.open = openStates[i]; });
        if(window.__lcState && typeof lcPaintGates === "function") lcPaintGates(window.__lcState);
      }
    }
    const expGroupEl = document.querySelector('.group[data-group="expansion"]');
    if(expGroupEl && typeof buildGroupHtml === "function"){
      const openMap = new Map([...expGroupEl.querySelectorAll("details[id]")].map(d => [d.id, d.open]));
      const tmpExp = document.createElement("div");
      tmpExp.innerHTML = buildGroupHtml();
      const nextExp = tmpExp.querySelector('.group[data-group="expansion"]');
      if(nextExp){
        if(typeof foldProseIn === "function") foldProseIn(nextExp);
        if(typeof openAllDetailsIn === "function") openAllDetailsIn(nextExp);
        nextExp.querySelectorAll("details[id]").forEach(d => {
          if(openMap.has(d.id)) d.open = openMap.get(d.id);
        });
        expGroupEl.innerHTML = nextExp.innerHTML;
      }
    }
    const ft = document.querySelector("footer");
    if(ft && ft.firstChild && ft.firstChild.nodeType === 3 && D.generated_at_utc){
      ft.firstChild.nodeValue = `数据生成于 ${h(D.generated_at_utc)} · 只读页面，不写任何数据 · `;
    }
  };
  const syncPayloadInPlace = () => {
    if(!payloadFile){
      refreshLiveApis();
      return;
    }
    if(payloadFetching) return;
    payloadFetching = true;
    fetch(payloadFile + "?t=" + Date.now(), {cache: "no-store"})
      .then(r => r.ok ? r.json() : null)
      .then(blob => {
        if(blob && blob.payload){
          const stamp = Math.max(Number(blob.build_started_at) || 0, Number(blob.sidecar_stamp) || 0);
          applyPayloadUpdate(blob.payload, stamp);
        }
      })
      .catch(() => {})
      .finally(() => {
        payloadFetching = false;
        refreshLiveApis();
      });
  };
  const ask = () => {
    if(asking) return;
    asking = true;
    const probe = document.createElement("script");
    const done = () => { asking = false; probe.remove(); };
    probe.onerror = done;
    probe.onload = () => {
      done();
      const seen = Number(window.__BOARD_VERSION__);
      if(!(seen > lastSeenVer + 0.0005)){
        if(waiting && document.hidden) scheduleBackgroundReload();
        return;
      }
      lastSeenVer = seen;
      waiting = true;
      syncPayloadInPlace();
      scheduleBackgroundReload();
    };
    probe.src = file + "?t=" + Date.now();
    document.head.appendChild(probe);
  };
  setInterval(ask, 10000);
})();
