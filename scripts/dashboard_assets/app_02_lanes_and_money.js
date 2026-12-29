function copyFollowLane(){
  const T=D.copy_follow_lane||{};
  if(!T.available) return `<div class="muted">跟单线读数这一轮没有生成。</div>`;
  const S=T.settings||{}, SR=T.sources||{}, E=T.evaluations||{}, R=T.trades||{};
  const usd=v=>v==null?"—":"$"+(+v).toFixed(2);
  const pct=v=>v==null?"—":((+v)*100).toFixed(1)+"%";
  const p3=v=>v==null?"—":(+v).toFixed(3);
  const tile=(name,value,note)=>`<div class="card"><div class="muted">${name}</div><div class="mono" style="font-size:1.35em">${value}</div><div class="muted">${note}</div></div>`;
  const lead=Array.isArray(S.lead_hours)?`${h(S.lead_hours[0])}–${h(S.lead_hours[1])}h`:"—";
  const settings=`<div class="card"><b>跟单线</b> <span class="pill ${S.enabled?"green":"red"}">${S.enabled?"运行中":"已关闭"}</span>
    <span class="muted">规则 <span class="mono">${h(S.rule||"—")}</span>；跟 ${h(T.source_wallets)} 个钱包的吃单首笔（同桶 ${S.episode_gap_seconds==null?"—":Math.round(S.episode_gap_seconds/60)} 分钟内只跟第一笔，不跟卖出）；距事件日当地正午 ${lead}，站别 ${h((S.station_units||[]).join("/")||"—")}，${S.rule==="cluster_taker_first_yes_flat_stake_v4"?`只跟 YES，不看我方概率与方向（宪章 268）；上限 = 对方价 + ${pct(S.max_slippage)}。`:`我方 ${h((S.model_stages||[]).join("/")||"—")} 概率须高于对方价 + ${pct(S.model_margin)}；上限 = min(对方价 + ${pct(S.max_slippage)}, 我方 p − ${pct(S.model_margin)})。`}每腿 ${usd(S.stake_usdc)}（顶部「跟单每笔」旋钮${S.rule==="cluster_taker_first_yes_flat_stake_v4"?"，不足 5 股补到 5 股":""}），${S.max_daily_cost_usdc==null?"每天不设上限（10-09 裁决）":"每天最多 "+usd(S.max_daily_cost_usdc)}，每轮最多 ${h(S.max_sends_per_pass)} 笔。</span>
    <div class="muted">开启 ${h(S.enabled_at_utc||"—")} · 跟单起点 ${(T.follow_from||[]).length?h(T.follow_from[0].follow_from_utc):"未盖戳"} · 赢腿由 0.998 回收线卖出。</div></div>`;
  const totals=`<div class="grid g3" style="margin-top:8px">
    ${tile("对方吃单 看到 / 通过",`${SR.available?SR.total:"—"} / ${SR.available?SR.admitted:"—"}`,`${SR.available?SR.wallets:"—"} 个钱包 · 最近 ${h(SR.last_at_utc||"—")}`)}
    ${tile("计划 / 发单 / 成交",`${E.available?E.total:"—"} / ${R.available?R.sent:"—"} / ${R.available?R.filled:"—"}`,`吃单 ${R.available?R.taken:"—"} · 挂单 ${R.available?R.rested:"—"} · YES ${R.available?R.yes_legs:"—"} / NO ${R.available?R.no_legs:"—"}`)}
    ${tile("实付 / 未结算",`${R.available?usd(R.spent_usdc):"—"} / ${R.available?usd(R.in_flight_usdc):"—"}`,`成交股 ${R.available?(+R.filled_shares).toFixed(2):"—"}`)}
    ${tile("已结束盈亏 / ROI",`${R.available?usd(R.pnl_usdc):"—"} / ${R.closed?pct(R.roi):"—"}`,`已结束 ${R.available?R.closed:"—"} 笔 · 投入 ${R.available?usd(R.stake_usdc):"—"}`)}
    ${tile("胜率 / 实付均价",`${R.closed?pct(R.win_rate):"—"} / ${R.closed?p3(R.avg_paid_price):"—"}`,`盈利 ${R.available?R.wins:"—"} 笔`)}
  </div>`;
  const refusals=(SR.refusals||[]).map(r=>`<tr><td>${h(r.reason)}</td><td class="mono">${h(r.count)}</td></tr>`).join("");
  const wallets=(SR.by_wallet||[]).map(w=>`<tr><td class="mono">${h(w.source_user.slice(0,10))}</td><td class="mono">${h(w.seen)}</td><td class="mono">${h(w.admitted)}</td><td class="mono">${h(w.last_at_utc||"—")}</td></tr>`).join("");
  const funnel=`<div class="grid g2" style="margin-top:8px">
    <div class="card"><b>拒因（对方吃单）</b>${refusals?`<table><thead><tr><th>原因</th><th>笔</th></tr></thead><tbody>${refusals}</tbody></table>`:"<div class='muted'>还没有读到成交。</div>"}</div>
    <div class="card"><b>按钱包</b>${wallets?`<table><thead><tr><th>钱包</th><th>看到</th><th>通过</th><th>最近</th></tr></thead><tbody>${wallets}</tbody></table>`:"<div class='muted'>—</div>"}</div>
  </div>`;
  const days=(R.by_day||[]).map(d=>`<tr><td class="mono">${h(d.event_date)}</td><td class="mono">${h(d.legs)}</td><td class="mono">${h(d.wins)}</td><td class="mono">${usd(d.stake_usdc)}</td><td class="mono ${(+d.pnl_usdc)>=0?"up":"down"}">${usd(d.pnl_usdc)}</td></tr>`).join("");
  const byDay=days?`<div class="card" style="margin-top:8px"><b>按事件日（已结束）</b><table><thead><tr><th>事件日</th><th>腿</th><th>赢</th><th>投入</th><th>盈亏</th></tr></thead><tbody>${days}</tbody></table></div>`:"";
  const legs=(R.rows||[]).map(t=>`<tr><td class="mono">${h((t.created_at||"").slice(5,16))}</td><td>${h(t.station_id)}</td><td class="mono">${h(t.event_date)}</td><td>${h(t.bucket)} ${h(t.side)}</td>
    <td class="mono">${p3(t.source_price)}</td><td class="mono">${p3(t.our_p)} <span class="muted">${h(t.model_stage||"")}</span></td><td class="mono">${p3(t.price_cap)}</td>
    <td>${h(t.order_kind||"—")} @ ${p3(t.limit_price)}</td><td class="mono">${(+t.filled_size).toFixed(2)} / ${usd(t.filled_notional_usdc)}</td>
    <td>${h(t.state||t.reconciliation_state||"—")}</td><td>${t.settled_bucket?h(t.settled_bucket):"未结算"}</td><td class="mono ${t.pnl_usdc==null?"muted":((+t.pnl_usdc)>=0?"up":"down")}">${t.pnl_usdc==null?"—":usd(t.pnl_usdc)}</td></tr>`).join("");
  const legsTable=`<details style="margin-top:8px;min-width:0;max-width:100%" open><summary>本线订单（${(R.rows||[]).length} 笔）</summary>
    ${legs?`<div class="scroll" style="min-width:0;max-width:100%;max-height:520px"><table><thead><tr><th>时间</th><th>站</th><th>事件日</th><th>桶 / 边</th><th>对方价</th><th>我方 p</th><th>上限</th><th>单</th><th>成交股 / 实付</th><th>状态</th><th>结算桶</th><th>盈亏</th></tr></thead><tbody>${legs}</tbody></table></div>`:"<div class='muted'>还没有发单。</div>"}</details>`;
  const recent=(SR.recent||[]).map(r=>`<tr><td class="mono">${h((r.source_at_utc||"").slice(5,16))}</td><td class="mono">${h(r.source_user)}</td><td>${h(r.station_id||"—")}</td><td class="mono">${h(r.event_date||"—")}</td><td>${h(r.bucket||"—")} ${h(r.side||"")}</td><td class="mono">${p3(r.price)}</td><td class="mono">${r.size==null?"—":(+r.size).toFixed(1)}</td><td class="mono">${p3(r.our_p)}</td><td>${r.refusal?h(r.refusal):"<span class='pill green'>通过</span>"}</td></tr>`).join("");
  const recentTable=`<details style="margin-top:8px;min-width:0;max-width:100%"><summary>对方最近吃单（${(SR.recent||[]).length} 笔）</summary>
    ${recent?`<div class="scroll" style="min-width:0;max-width:100%;max-height:520px"><table><thead><tr><th>时间</th><th>钱包</th><th>站</th><th>事件日</th><th>桶 / 边</th><th>对方价</th><th>股</th><th>我方 p</th><th>结果</th></tr></thead><tbody>${recent}</tbody></table></div>`:"<div class='muted'>—</div>"}</details>`;
  return settings+totals+funnel+byDay+legsTable+recentTable;
}

// 「Proper 下注线」(charter 231): p is the weather model, q the market's
// normalised mid, and s = log(p/q) on every bucket is each leg's direction
// and size -- YES where s > 0, NO where s < 0.  Its own page, like every
// lane's (user ruling 2026-09-26 「前端没有proper线相关内容」).
// 「每个桶与买入的桶（二元 LogLoss）」(user 2026-10-09 「前端合适位置增加“校准
// 每个桶的发生概率”统计，用指标binary logloss」「增加“评价实际买入的桶”，用买入
// 样本binary logloss」): one ruler on two samples -- every bucket of the
// ladder (data/board_readings/bucket_calibration.json) and the buckets the
// lanes bought (traded_calibration's filled population, the next section's).
// A reliability diagram (user 2026-10-10 「把logloss的可靠性图画出来显式」): x is
// what a bin said on average, y how often it landed, the diagonal is "said
// 30%, landed 30%".  Series slots are the page's --th-claim (ours) /
// --th-price (market) / --series-3 (paid), validated on both surfaces (light
// aqua 2.82:1, so each series also has its own marker shape and the legend
// names it; the tables under the charts hold every value).  Each point
// carries its bin's 95% interval and a hover title with the count; its size
// grows with the count, and the joining line stays faint, so a bin of two
// legs does not read like a bin of two hundred.
const REL_SHAPES = {circle:(x,y,c,r=4.5)=>`<circle cx="${x}" cy="${y}" r="${r}" fill="${c}" stroke="var(--card)" stroke-width="2"/>`,
  square:(x,y,c,r=4.5)=>`<rect x="${x-r}" y="${y-r}" width="${2*r}" height="${2*r}" rx="1.5" fill="${c}" stroke="var(--card)" stroke-width="2"/>`,
  diamond:(x,y,c,r=4.5)=>`<path d="M${x} ${y-r*1.2}L${x+r*1.2} ${y}L${x} ${y+r*1.2}L${x-r*1.2} ${y}Z" fill="${c}" stroke="var(--card)" stroke-width="2"/>`};
const REL_SERIES = {ours:{name:"我方 p",color:"var(--th-claim)",shape:"circle",said:"said_ours"},
  market:{name:"市场 q",color:"var(--th-price)",shape:"square",said:"said_market"},
  paid:{name:"实付价",color:"var(--series-3)",shape:"diamond",said:"paid"},
  b:{name:"兑现层 b",color:"var(--th-claim)",shape:"circle",said:"said"}};
function reliabilityChart(cfg){
  // cfg: {title, sub, unit, sets: {ours: {bins, summary}, market: {...}, paid?: {...}}}
  const W=300, H=286, L=40, R=14, T=10, B=36, pw=W-L-R, ph=H-T-B;
  const x=v=>L+v*pw, y=v=>T+(1-v)*ph;
  const pc=v=>v==null?"—":(v*100).toFixed(v<0.1?1:0)+"%";
  const keys=Object.keys(REL_SERIES).filter(k=>cfg.sets[k]&&(cfg.sets[k].bins||[]).length);
  const legend=keys.map(k=>{const S=REL_SERIES[k], sm=cfg.sets[k].summary||{};
    return `<span class="rel-key"><svg width="14" height="14" aria-hidden="true">${REL_SHAPES[S.shape](7,7,S.color)}</svg>${S.name}
      ${sm.logloss==null&&sm.rel==null?"":`<span class="mono muted">LL ${sm.logloss==null?"—":(+sm.logloss).toFixed(4)} · REL ${sm.rel==null?"—":(+sm.rel).toFixed(4)} · ECE ${sm.ece==null?"—":(+sm.ece).toFixed(3)}</span>`}</span>`;}).join("");
  const diagKey=`<span class="rel-key"><svg width="16" height="10" aria-hidden="true"><line x1="1" y1="9" x2="15" y2="1" stroke="var(--muted)" stroke-width="1"/></svg><span class="muted">说＝中</span></span>`;
  const head=`<div class="trend-t">${h(cfg.title)}</div>${cfg.sub?`<div class="muted trend-s">${h(cfg.sub)}</div>`:""}<div class="rel-legend">${legend}${diagKey}</div>`;
  if(!keys.length) return `<div class="card trend">${head}<div class="muted" style="padding:18px 0">还没有可画的数据。</div></div>`;
  const ticks=[0,0.25,0.5,0.75,1];
  const grid=ticks.map(t=>`<line x1="${L}" x2="${W-R}" y1="${y(t)}" y2="${y(t)}" stroke="var(--line)" stroke-width="1"/>
    <text x="${L-6}" y="${y(t)+3.5}" text-anchor="end" class="trend-ax">${t*100}%</text>
    <text x="${x(t)}" y="${H-B+14}" text-anchor="middle" class="trend-ax">${t*100}%</text>`).join("");
  const diag=`<line x1="${x(0)}" y1="${y(0)}" x2="${x(1)}" y2="${y(1)}" stroke="var(--muted)" stroke-width="1"/>`;
  const countOf=b=>+(b[cfg.unit==="桶"?"buckets":"legs"]||0);
  const nmax=Math.max(1,...keys.flatMap(k=>(cfg.sets[k].bins||[]).map(countOf)));
  const axes=`<text x="${L+pw/2}" y="${H-4}" text-anchor="middle" class="trend-ax">档内平均说的概率</text>
    <text x="10" y="${T+ph/2}" text-anchor="middle" class="trend-ax" transform="rotate(-90 10 ${T+ph/2})">实际发生率</text>`;
  const marks=keys.map(k=>{const S=REL_SERIES[k];
    const pts=(cfg.sets[k].bins||[]).filter(b=>b[S.said]!=null&&b.landed!=null).map(b=>({b,px:x(+b[S.said]),py:y(+b.landed)})).sort((a,c)=>a.px-c.px);
    const line=pts.length>1?`<path d="${pts.map((q,i)=>(i?"L":"M")+q.px.toFixed(1)+" "+q.py.toFixed(1)).join(" ")}" fill="none" stroke="${S.color}" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round" opacity=".45"/>`:"";
    const whisk=pts.map(q=>Array.isArray(q.b.landed_ci)?`<line x1="${q.px}" x2="${q.px}" y1="${y(q.b.landed_ci[0])}" y2="${y(q.b.landed_ci[1])}" stroke="${S.color}" stroke-width="1" opacity=".55"/>`:"").join("");
    const dots=pts.map(q=>{const n=countOf(q.b), r=3+4*Math.sqrt(n/nmax);
      const tip=`${S.name} · 档 ${pc(q.b.bin[0])}–${pc(q.b.bin[1])} · ${n} ${cfg.unit||"腿"} · 说 ${pc(+q.b[S.said])} · 中 ${pc(+q.b.landed)}${Array.isArray(q.b.landed_ci)?` [${pc(q.b.landed_ci[0])}–${pc(q.b.landed_ci[1])}]`:""}`;
      return `<g>${REL_SHAPES[S.shape](+q.px.toFixed(1),+q.py.toFixed(1),S.color,+r.toFixed(1))}<circle cx="${q.px.toFixed(1)}" cy="${q.py.toFixed(1)}" r="${Math.max(11,r+4).toFixed(1)}" fill="transparent"><title>${h(tip)}</title></circle></g>`;}).join("");
    return line+whisk+dots;}).join("");
  return `<div class="card trend">${head}<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="${h(cfg.title)}：可靠性图">${grid}${diag}${axes}${marks}</svg></div>`;
}

// The lanes' names on the two charter-259 sections, in a fixed order; a lane
// the board has no name for prints its key and sorts last.
const TC_LANE_NAMES={proper_bet:"Proper",tail_short:"远尾做空",tiebreak:"秤砣线",basket:"篮子",copy_follow:"跟单线",pair_maker:"配对挂单",
  fade_p0m:"反向A",fade_p0:"反向B",consensus_noon:"共识线",p1_consensus:"同心线",p1_tail:"P1 尾段",mos_v3_maker:"MOS 直连挂单",obs_vs_fc_shift:"偏移/辅助线",seb_edge_stop:"众数桶车道",tail_overpriced_no:"双模证伪NO线"};
const TC_LANE_ORDER=["obs_vs_fc_shift","seb_edge_stop","tail_overpriced_no","proper_bet","tail_short","fade_p0m","fade_p0","consensus_noon","tiebreak","basket","copy_follow","pair_maker","p1_consensus","p1_tail"];
const tcLaneSort=(a,b)=>{const i=TC_LANE_ORDER.indexOf(a),j=TC_LANE_ORDER.indexOf(b);
  return (i<0?99:i)-(j<0?99:j)||String(a).localeCompare(String(b));};
function currentModelReading(value){
  const expected=D.model_version_scope, actual=(value||{}).model_version_scope;
  return !!expected && !!actual && actual.p0_ngr_rule===expected.p0_ngr_rule
    && actual.p1_posterior_version===expected.p1_posterior_version;
}
function currentMarginal(){
  const raw=D.bucket_calibration||{}, B=currentModelReading(raw)?raw:{};
  const S=(B.distribution||{}).all, A=B.all;
  const head=`<h2>边际层 · 当前版本</h2>`;
  if(!B.available||!S||!A) return head+`<div class="card muted">当前版本样本积累中。</div>`;
  const n=v=>v==null?"—":((+v)>=0?"+":"")+(+v).toFixed(4);
  return head+`<div class="grid g2"><div class="card"><div class="muted">分布 LogScore（模型−市场）</div>
    <div class="mono" style="font-size:26px">${n(S.logscore_diff)}</div><div class="muted">${S.samples} 时点 · ${S.event_days} 日</div></div>
    <div class="card"><div class="muted">逐桶 LogLoss（模型−市场）</div><div class="mono" style="font-size:26px">${n(A.logloss_diff)}</div>
    <div class="muted">${A.buckets} 桶 · 负＝模型更准</div></div></div>`;
}
function currentRealisationLayer(){
  const T=D.realisation_layer||{}, head=`<h2>兑现层 · 当前版本</h2>`;
  if(!T.available||!currentModelReading(T)) return head+`<div class="card muted">当前版本样本积累中。</div>`;
  const stages=T.stages||{}, words={ACCUMULATING:"待积累",WAITING_CURRENT_VERSION:"待拟合",
    ADMITTED:"已过门",REFUSED:"未过门"};
  return head+`<div class="grid g2">${["P0","P1"].map(stage=>{const s=stages[stage]||{}, g=s.gate||{}, p=s.population||{};
    const value=words[s.state]||"待拟合";
    return `<div class="card"><div class="muted">${stage} 兑现层</div><div style="font-size:22px">${h(value)}</div>
      <div class="muted">${s.available?`训练 ${p.station_days??"—"} 站日 · 前推 ${g.scored_days??"—"} 日`:"样本积累中"}</div></div>`;}).join("")}</div>`;
}
// 「交易概率校准（第二层）」(charter 259): layer A judges the whole served
// distribution (charters 211/240: LogScore, CRPS, Brier, PIT); this layer
// judges only the bucket a lane actually bought -- binary log loss and
// reliability of our served p beside the market's mid on the same legs.
// Read from data/board_readings/traded_calibration.json; nothing here trades.
function calibrationTradedDetail(){
  const raw=D.traded_calibration||{}, T=currentModelReading(raw)?raw:{available:false,error:"当前版本待积累"};
  if(!T.available) return `<div class="muted">交易概率校准读数这一轮没有生成${T.error?"："+h(T.error):""}。</div>`;
  const P=T.populations||{}; const F=P.filled||{}, I=P.intended||{}; const C=T.counts||{};
  const n4=v=>v==null?"—":(+v).toFixed(4);
  const n3=v=>v==null?"—":(+v).toFixed(3);
  const pct=(v,d=1)=>v==null?"—":((+v)*100).toFixed(d)+"%";
  const sgn=(v,d=4)=>v==null?"—":((+v)>=0?"+":"")+(+v).toFixed(d);
  const ci=(v,a)=>Array.isArray(a)?`${sgn(v)} [${sgn(a[0])}, ${sgn(a[1])}]${(a[0]>0||a[1]<0)?"*":""}`:sgn(v);
  const row=r=>`<tr><td>${h(r.group)}</td><td>${h(r.slice)}</td><td class="mono">${r.legs}</td><td class="mono">${r.event_days}</td>
     <td class="mono">${n4(r.logloss_ours)}</td><td class="mono">${n4(r.logloss_market)}</td><td class="mono">${n4(r.logloss_paid)}</td>
     <td class="mono ${r.logloss_diff==null?"":((+r.logloss_diff)<0?"up":"down")}">${ci(r.logloss_diff,r.logloss_diff_ci)}</td>
     <td class="mono">${n4(r.brier_ours)} / ${n4(r.brier_market)}</td>
     <td class="mono">${pct(r.said_ours)} / ${pct(r.said_market)} / ${pct(r.paid)} → ${pct(r.landed)}</td>
     <td class="mono">${pct(r.ours_closer_share,0)}</td><td class="mono">${r.return==null?"—":sgn(r.return*100,1)+"%"}</td></tr>`;
  const head=`<thead><tr><th>组</th><th>切片</th><th>腿</th><th>日</th><th>LL 我方</th><th>LL 市场</th><th>LL 实付</th><th>Δ 我方−市场 [95%]</th><th>Brier 我/市</th><th>说 我/市/付 → 中</th><th>我更近</th><th>回报</th></tr></thead>`;
  const slices=(pop,label,open)=>{const rows=(pop.slices||[]).map(row).join("");
    return `<details ${open?"open":""} style="margin-top:8px"><summary>${label}：按条件切片（每片 ≥ ${h(T.min_legs)} 腿，车道行不设下限；共 ${pop.legs??0} 腿）</summary>${rows?`<div class="scroll" style="max-height:560px"><table>${head}<tbody>${pop.all?row({group:"全部",slice:"—",...pop.all}):""}${rows}</tbody></table></div>`:"<div class='muted'>样本不足。</div>"}</details>`;};
  const rel=pop=>{const mk=rows=>rows.map(b=>`<tr><td class="mono">${n3(b.bin[0])}–${n3(b.bin[1])}</td><td class="mono">${b.legs}</td><td class="mono">${pct(b.said_ours)}</td><td class="mono">${pct(b.said_market)}</td><td class="mono">${pct(b.paid)}</td><td class="mono">${pct(b.landed)}</td></tr>`).join("");
    const tbl=(rows,title)=>`<div class="card"><b>${title}</b>${rows?`<table><thead><tr><th>档</th><th>腿</th><th>我方说</th><th>市场说</th><th>实付</th><th>中</th></tr></thead><tbody>${rows}</tbody></table>`:"<div class='muted'>—</div>"}</div>`;
    // Per lane (user 2026-10-09 「可靠性图（已成交腿），按照车道区分」): the
    // same two diagrams on each lane's own legs, in a fixed order; a lane the
    // board has no name for prints its key.
    const block=(title,r)=>`<div style="margin-top:10px"><b>${h(title)}</b> <span class="muted">${r.legs} 腿 / ${r.event_days??"—"} 日；说 我 ${pct(r.said_ours)} · 市 ${pct(r.said_market)} · 付 ${pct(r.paid)} → 中 ${pct(r.landed)}</span>
      <div class="grid g2">${tbl(mk(r.reliability_ours||[]),"按我方 p 的十分档")}${tbl(mk(r.reliability_market||[]),"按市场 q 的十分档")}</div></div>`;
    const lanes=[...(pop.reliability_by_lane||[])].sort((a,b)=>tcLaneSort(a.lane,b.lane));
    const A=pop.all||{};
    const whole=block("全部车道",{legs:pop.legs??0,event_days:A.event_days,said_ours:A.said_ours,said_market:A.said_market,paid:A.paid,landed:A.landed,
      reliability_ours:pop.reliability_ours,reliability_market:pop.reliability_market});
    const byLane=lanes.length?lanes.map(r=>block(TC_LANE_NAMES[r.lane]||r.lane,r)).join(""):`<div class="muted" style="margin-top:8px">按车道的读数要等后端读数任务下一轮重算。</div>`;
    return `<details style="margin-top:8px"><summary>可靠性图（已成交腿）：全部车道与按车道分开，按我方 p 分档 / 按市场 q 分档，各档说多少、中多少</summary>${whole}${byLane}</details>`;};
  const recent=(T.recent||[]).map(l=>`<tr><td class="mono">${h((l.created_at||"").slice(5,16))}</td><td>${h(l.lane)}</td><td>${h(l.station_id)}</td><td class="mono">${h(l.event_date)}</td><td>${h(l.bucket)} ${h(l.side)}</td><td>${h(l.stage||"—")}</td><td class="mono">${n3(l.p)}</td><td class="mono">${n3(l.q)}</td><td class="mono">${n3(l.paid)}</td><td>${l.filled?"成交 "+(+l.shares).toFixed(2):"未成交"}</td><td class="${l.win?"up":"down"}">${l.win?"中":"未中"}</td></tr>`).join("");
  const recentTbl=`<details style="margin-top:8px"><summary>最近 ${(T.recent||[]).length} 条已结算腿（含未成交的意图）</summary><div class="scroll" style="max-height:520px"><table><thead><tr><th>时间</th><th>车道</th><th>站</th><th>事件日</th><th>桶 / 边</th><th>阶段</th><th>我方 p</th><th>市场 q</th><th>实付</th><th>状态</th><th>结果</th></tr></thead><tbody>${recent}</tbody></table></div></details>`;
  const foot=`<div class="muted" style="margin-top:6px">读数由后端读数任务每小时写出（data/board_readings/traded_calibration.json，算于 ${h(T.computed_at_utc||"—")}，${T.build_sec==null?"—":T.build_sec+" 秒"}）。</div>`;
  return slices(F,"已成交",false)+slices(I,"全部意图（含未成交）",false)+rel(F)+recentTbl+foot;
}

function calibrationLadderDetail(){
  const b=D.bucket_calibration||{}, t=D.traded_calibration||{};
  const B=currentModelReading(b)?b:{available:false,error:"当前版本待积累"}, T=currentModelReading(t)?t:{available:false};
  const n4=v=>v==null?"—":(+v).toFixed(4);
  const n3=v=>v==null?"—":(+v).toFixed(3);
  const pct=(v,d=1)=>v==null?"—":((+v)*100).toFixed(d)+"%";
  const sgn=(v,d=4)=>v==null?"—":((+v)>=0?"+":"")+(+v).toFixed(d);
  const ci=(v,a)=>Array.isArray(a)?`${sgn(v)} [${sgn(a[0])}, ${sgn(a[1])}]${(a[0]>0||a[1]<0)?"*":""}`:sgn(v);
  const tone=v=>v==null?"":((+v)<0?"up":"down");
  const A=B.all, F=((T.populations||{}).filled||{}).all;
  const row=(name,sample,r,paid)=>`<tr><td><b>${name}</b></td><td class="mono">${sample}</td><td class="mono">${n4(r.logloss_ours)}</td><td class="mono">${n4(r.logloss_market)}</td><td class="mono">${paid}</td>
     <td class="mono ${tone(r.logloss_diff)}">${ci(r.logloss_diff,r.logloss_diff_ci)}</td><td class="mono">${n4(r.brier_ours)} / ${n4(r.brier_market)}</td>
     <td class="mono">${pct(r.said_ours)} / ${pct(r.said_market)} → ${pct(r.landed)}</td></tr>`;
  const both=`<div class="scroll" style="margin-top:8px"><table><thead><tr><th>统计</th><th>样本</th><th>LL 我方</th><th>LL 市场</th><th>LL 实付</th><th>Δ 我方−市场 [95%]</th><th>Brier 我/市</th><th>说 我/市 → 中</th></tr></thead><tbody>
    ${B.available&&A?row("校准每个桶的发生概率",`${A.buckets} 桶 · ${A.samples} 时点 · ${A.event_days} 日`,A,"—"):`<tr><td><b>校准每个桶的发生概率</b></td><td colspan="7" class="muted">读数这一轮没有生成${B.error?"："+h(B.error):""}</td></tr>`}
    ${F?row("评价实际买入的桶",`${F.legs} 腿 · ${F.event_days} 日`,F,n4(F.logloss_paid)):`<tr><td><b>评价实际买入的桶</b></td><td colspan="7" class="muted">买入样本不足或第二层读数没有生成</td></tr>`}
    </tbody></table></div>`;
  // By lane (user 2026-10-09 「校准每个桶的发生概率和实际买入的桶：按照车道区分」):
  // the whole ladder at the instants each lane bought, beside the bucket it bought.
  const FP=(T.populations||{}).filled||{}, LB=FP.ladder_by_lane||{};
  const ladderOf=Object.fromEntries((LB.lanes||[]).map(r=>[r.lane,r]));
  const boughtOf=Object.fromEntries((FP.slices||[]).filter(r=>r.group==="车道").map(r=>[r.slice,r]));
  const laneKeys=[...new Set([...Object.keys(ladderOf),...Object.keys(boughtOf)])].sort(tcLaneSort);
  const lrow=(name,l,b)=>`<tr><td><b>${h(name)}</b></td>
     <td class="mono">${l&&l.buckets?`${l.buckets} 桶 · ${l.samples} 时点 · ${l.event_days} 日`:"—"}</td>
     <td class="mono">${n4(l&&l.logloss_ours)}</td><td class="mono">${n4(l&&l.logloss_market)}</td>
     <td class="mono ${tone(l&&l.logloss_diff)}">${l?ci(l.logloss_diff,l.logloss_diff_ci):"—"}</td>
     <td class="mono">${b&&b.legs?`${b.legs} 腿 · ${b.event_days} 日`:"—"}</td>
     <td class="mono">${n4(b&&b.logloss_ours)}</td><td class="mono">${n4(b&&b.logloss_market)}</td><td class="mono">${n4(b&&b.logloss_paid)}</td>
     <td class="mono ${tone(b&&b.logloss_diff)}">${b?ci(b.logloss_diff,b.logloss_diff_ci):"—"}</td>
     <td class="mono">${b?`${pct(b.said_ours)} / ${pct(b.said_market)} / ${pct(b.paid)} → ${pct(b.landed)}`:"—"}</td></tr>`;
  const LC=LB.counts||{};
  const lanesTbl=laneKeys.length?`<details open style="margin-top:8px"><summary>按车道：该车道买入时点的整条梯子（每个桶） · 该车道实际买入的桶</summary>
    <div class="scroll"><table><thead>
      <tr><th rowspan="2">车道</th><th colspan="4">校准每个桶的发生概率（该车道买入时点的整条梯子）</th><th colspan="6">评价实际买入的桶（买入样本）</th></tr>
      <tr><th>样本</th><th>LL 我方</th><th>LL 市场</th><th>Δ [95%]</th><th>样本</th><th>LL 我方</th><th>LL 市场</th><th>LL 实付</th><th>Δ [95%]</th><th>说 我/市/付 → 中</th></tr></thead>
    <tbody>${lrow("全部车道",LB.all,FP.all)}${laneKeys.map(k=>lrow(TC_LANE_NAMES[k]||k,ladderOf[k],boughtOf[k])).join("")}</tbody></table></div>
    <div class="muted">左半：每个车道买入那一刻它读到的服务向量，在整条梯子的每个桶上对同刻市场参考向量打分；同一站日同一份向量与盘口只算一次（全部车道一行也只算一次）。右半：同一批买入腿上被买的那个桶（第二层口径）。
    买入腿 ${LC.legs??"—"} 条，买入时点没有 ${Math.round((+B.book_window_sec||1800)/60)} 分钟内完整盘口的 ${LC.no_market_reference??"—"} 条，梯子对不上 ${LC.ladder_mismatch??"—"} 条。车道行不设腿数下限，样本薄的车道请看样本数。</div></details>`:"";
  // The paired diagnosis (user 2026-10-09 「下一步继续切」): where the gap is
  // born and where it widens -- the P0 layers, the funnel from every bucket
  // to the filled ones, the whole distribution, and each bought leg paired.
  const NL=v=>v==null?"—":(+v).toFixed(4);
  const dcell=(v,c)=>`<td class="mono ${tone(v)}">${v==null?"—":ci(v,c)}</td>`;
  const FN=T.funnel||{};
  const frow=(name,dir,r,unit)=>r?`<tr><td>${name}</td><td>${dir}</td><td class="mono">${r.buckets} ${unit} · ${r.event_days} 日</td><td class="mono">${NL(r.logloss_ours)}</td><td class="mono">${NL(r.logloss_market)}</td>${dcell(r.logloss_diff,r.logloss_diff_ci)}<td class="mono">${pct(r.said_ours)} / ${pct(r.said_market)} → ${pct(r.landed)}</td></tr>`:"";
  const bdir=d=>(B.slices||[]).find(r=>r.group==="分歧方向"&&r.slice===d);
  const fget=(pop,d)=>(FN.rows||[]).find(r=>r.population===pop&&r.direction===d);
  const funnel=`<details open style="margin-top:8px"><summary>漏斗：全部候选桶 → 策略信号桶 → 实际成交桶，劣势从哪一步扩大（同一把市场参考向量）</summary><div class="scroll"><table>
    <thead><tr><th>样本</th><th>分歧方向</th><th>样本数</th><th>LL 我方</th><th>LL 市场</th><th>Δ 我方−市场 [95%]</th><th>说 我/市 → 中</th></tr></thead><tbody>
    ${[["<b>全部候选桶</b>",d=>d==="全部"?A:bdir(d),"桶"],["<b>策略信号桶</b>（全部意图）",d=>fget("信号桶（全部意图）",d),"腿"],
       ["其中没到交易所（被拒／没发出）",d=>fget("其中没到交易所",d),"腿"],["其中挂上未成交",d=>fget("其中挂上未成交",d),"腿"],
       ["<b>实际成交桶</b>",d=>fget("其中成交",d),"腿"]].map(([label,get,unit])=>
      ["全部","p > q","p ≤ q"].map(d=>[d,get(d)]).filter(([_d,r])=>r).map(([d,r],i)=>frow(i===0?label:"",d,r,unit)).join("")).join("")}
    </tbody></table></div><div class="muted">信号桶＝各车道发出的每条买单（Proper 每 15 分钟重挂各算一条），按方向记（NO 腿取 NO 一侧的 p、q、结果）；没到交易所＝从未收到交易所任何回执（被拒、暂停旗、现金不足），没有成交机会，不进成交对照；市场 q 与「全部候选桶」同一把：下单时刻 30 分钟内整条梯子的市场参考向量。
    意图 ${FN.counts?.legs??"—"} 条，下单时刻没有完整盘口的 ${FN.counts?.no_market_reference??"—"} 条。全部候选桶的样本单位是桶，各桶多为远尾、LogLoss 天然低，跨行比 Δ 不比绝对值。</div></details>`;
  const PL=B.p0_layers||{}, PA=PL.all, C0=B.counts||{};
  const LNM={pool:"融合池（分布层之前）",input:"分布层输入（共识桥＋辐射之后）",served:"服务 P0",market:"市场"};
  const lrow3=r=>["pool","input","served","market"].map(k=>`<tr><td><b>${LNM[k]}</b></td><td class="mono">${NL(r[`logloss_${k}`])}</td>${k==="market"?"<td>—</td>":dcell(r[`logloss_${k}_vs_market`],r[`logloss_${k}_vs_market_ci`])}
      <td class="mono">${NL(r[`logscore_${k}`])}</td>${k==="market"?"<td>—</td>":dcell(r[`logscore_${k}_vs_market`],r[`logscore_${k}_vs_market_ci`])}
      <td class="mono">${NL(r[`crps_${k}`])}</td>${k==="market"?"<td>—</td>":dcell(r[`crps_${k}_vs_market`],r[`crps_${k}_vs_market_ci`])}</tr>`).join("")
    +[["bridge_radiation","这一步：共识桥＋辐射（输入−池）"],["distribution_layer","这一步：中心/宽度、远端尾、压顶（服务−输入）"]].map(([k,label])=>`<tr><td class="muted">${label}</td><td></td>${dcell(r[`logloss_step_${k}`],r[`logloss_step_${k}_ci`])}<td></td>${dcell(r[`logscore_step_${k}`],r[`logscore_step_${k}_ci`])}<td></td>${dcell(r[`crps_step_${k}`],r[`crps_step_${k}_ci`])}</tr>`).join("");
  const lslice=r=>`<tr><td>${h(r.group)}</td><td>${h(r.slice)}</td><td class="mono">${r.buckets}</td><td class="mono">${NL(r.logloss_pool)}</td><td class="mono">${NL(r.logloss_input)}</td><td class="mono">${NL(r.logloss_served)}</td><td class="mono">${NL(r.logloss_market)}</td>
      ${dcell(r.logloss_pool_vs_market,r.logloss_pool_vs_market_ci)}${dcell(r.logloss_step_bridge_radiation,r.logloss_step_bridge_radiation_ci)}${dcell(r.logloss_step_distribution_layer,r.logloss_step_distribution_layer_ci)}</tr>`;
  const layers=PA?`<details open style="margin-top:8px"><summary>原始 → 校准：同一时点 P0 信封的三层各自对市场（${PA.buckets} 桶 · ${PA.samples} 时点 · ${PA.event_days} 日）</summary>
    <div class="scroll"><table><thead><tr><th>层</th><th>二元 LL/桶</th><th>Δ 对市场 [95%]</th><th>LogScore/时点</th><th>Δ 对市场</th><th>CRPS °C/时点</th><th>Δ 对市场</th></tr></thead><tbody>${lrow3(PA)}</tbody></table></div>
    <div class="scroll" style="margin-top:6px"><table><thead><tr><th>组</th><th>切片</th><th>桶</th><th>LL 池</th><th>LL 输入</th><th>LL 服务</th><th>LL 市场</th><th>池−市场</th><th>桥＋辐射这一步</th><th>分布层这一步</th></tr></thead><tbody>${(PL.slices||[]).map(lslice).join("")}</tbody></table></div>
    <div class="muted">融合池＝六家向量按服务权重线性合成（各家已过单系统订正；未订正的原始成员分布信封不存）；三层都过宪章 224 下限后打分。信封自 2026-09-22 起才留各家向量，此前的时点不进这张表（${C0.p0_layers_missing??"—"} 个时点）。Δ 负＝这一层／这一步更准。</div></details>`:"";
  const DS=B.distribution||{};
  const drow=r=>`<tr><td>${h(r.group)}</td><td>${h(r.slice)}</td><td class="mono">${r.samples} · ${r.event_days} 日</td><td class="mono">${NL(r.logscore_ours)}</td><td class="mono">${NL(r.logscore_market)}</td>${dcell(r.logscore_diff,r.logscore_diff_ci)}<td class="mono">${NL(r.crps_ours)}</td><td class="mono">${NL(r.crps_market)}</td>${dcell(r.crps_diff,r.crps_diff_ci)}</tr>`;
  const dist=DS.all?`<details style="margin-top:8px"><summary>完整分布：同一批时点的 LogScore 与 CRPS（桶级劣势是否也在整体分布里）</summary><div class="scroll"><table>
    <thead><tr><th>组</th><th>切片</th><th>时点</th><th>LogScore 我方</th><th>LogScore 市场</th><th>Δ [95%]</th><th>CRPS °C 我方</th><th>CRPS °C 市场</th><th>Δ [95%]</th></tr></thead>
    <tbody>${drow({group:"全部",slice:"—",...DS.all})}${(DS.slices||[]).map(drow).join("")}</tbody></table></div><div class="muted">CRPS＝梯子上的 RPS × 该站桶宽（从桶边界现算，宪章 53）。</div></details>`:"";
  const PG=T.paired_legs||{}, PS=PG.summary||{};
  const prow=l=>`<tr><td class="mono">${h((l.created_at||"").slice(5,16))}</td><td class="mono">${h((l.filled_at||"").slice(11,16))}</td><td>${h(TC_LANE_NAMES[l.lane]||l.lane)}</td><td>${h(l.station_id)}</td><td class="mono">${h(l.event_date)}</td><td>${h(l.bucket)} ${h(l.side)}</td><td>${h(l.stage||"—")}${l.stage_at_fill&&l.stage_at_fill!==l.stage?"→"+h(l.stage_at_fill):""}</td>
     <td class="mono">${n3(l.p)}</td><td class="mono">${n3(l.p_ladder)}</td><td class="mono">${n3(l.p_at_fill)}</td><td class="mono">${n3(l.q_mid)}</td><td class="mono">${n3(l.q_ref)}</td><td class="mono">${n3(l.paid)}</td><td>${h(l.settled_bucket)}</td><td class="${l.win?"up":"down"}">${l.win?"中":"未中"}</td>
     <td class="mono">${n3(l.ll_p)}</td><td class="mono">${n3(l.ll_q_mid)}</td><td class="mono">${n3(l.ll_paid)}</td></tr>`;
  const pairing=PS.legs?`<details style="margin-top:8px"><summary>逐笔配对：${PS.legs} 条成交腿的成交前模型概率、市场中价、结算结果，二元 LogLoss 的计算对象与口径核对</summary>
    <div class="grid g3" style="margin-top:6px">
      <div class="card"><div class="muted">我方 p：第二层所用 = 同刻梯子所读</div><div class="mono" style="font-size:1.25em">${PS.p_same_vector} / ${PS.legs}</div><div class="muted">最大差 ${PS.p_max_abs_gap==null?"—":(+PS.p_max_abs_gap).toExponential(1)}；结果与结算桶一致 ${PS.outcome_consistent} / ${PS.legs}</div></div>
      <div class="card"><div class="muted">市场 q：双边中价 vs 整条梯子参考向量</div><div class="mono" style="font-size:1.25em">平均差 ${PS.q_mean_abs_gap==null?"—":(+PS.q_mean_abs_gap).toFixed(4)}</div><div class="muted">${PS.q_ref_available} 腿可比；LL 中价 ${NL(PS.ll_q_mid_on_ref_legs)} / 参考 ${NL(PS.ll_q_ref_on_ref_legs)}</div></div>
      <div class="card"><div class="muted">下单 → 首次成交</div><div class="mono" style="font-size:1.25em">中位 ${PS.minutes_to_fill_median==null?"—":(+PS.minutes_to_fill_median).toFixed(1)} 分钟</div><div class="muted">阶段变了 ${PS.stage_changed_by_fill} 腿；p 动 >0.01 的 ${PS.p_moved_by_fill_over_0_01} 腿（平均 ${PS.p_mean_abs_move_by_fill==null?"—":(+PS.p_mean_abs_move_by_fill).toFixed(3)}）；LL 下单时 ${NL(PS.ll_p_at_intent_on_fill_legs)} / 成交时 ${NL(PS.ll_p_at_fill_on_fill_legs)}</div></div>
    </div>
    <div class="scroll" style="max-height:560px;margin-top:6px"><table><thead><tr><th>下单</th><th>成交</th><th>车道</th><th>站</th><th>事件日</th><th>桶 / 边</th><th>阶段</th><th>p 第二层</th><th>p 梯子</th><th>p 成交时</th><th>q 中价</th><th>q 参考</th><th>实付</th><th>结算桶</th><th>结果</th><th>LL 我</th><th>LL 市</th><th>LL 付</th></tr></thead>
    <tbody>${(PG.legs||[]).map(prow).join("")}</tbody></table></div><div class="muted">p、q、实付与结果都按腿的方向记（NO 腿取 NO 一侧）；结算桶是正式真值（宪章 225）。</div></details>`:"";
  // The reliability diagrams, drawn (user 2026-10-10 「把logloss的可靠性图画出来显式」).
  const relSet=(o,keys)=>Object.fromEntries(keys.map(k=>[k,{bins:(o||{})[`reliability_${k}`]||[],summary:((o||{}).reliability_summary||{})[k]||{}}]));
  const IP=(T.populations||{}).intended||{};
  const relCharts=`<details open style="margin-top:8px"><summary>可靠性图（二元 LogLoss 这一层）：预测 30% 的桶是否约有 30% 发生——全部候选桶 · 策略信号桶 · 实际成交桶</summary>
    <div class="grid g3">${reliabilityChart({title:"全部候选桶",sub:A?`${A.buckets} 桶 · ${A.samples} 时点 · ${A.event_days} 日`:"",unit:"桶",sets:relSet(B,["ours","market"])})}
      ${reliabilityChart({title:"策略信号桶（全部意图）",sub:`${IP.legs??0} 腿`,unit:"腿",sets:relSet(IP,["ours","market","paid"])})}
      ${reliabilityChart({title:"实际成交桶",sub:`${FP.legs??0} 腿`,unit:"腿",sets:relSet(FP,["ours","market","paid"])})}</div>
    <div class="muted">每点＝一个概率档（0–5%、5–10%，之后每 10%）：横轴是档内平均说的概率，纵轴是实际发生率，竖线是发生率的 95% 区间（Wilson），点越大档内个数越多，对角线上＝说多少中多少；悬停看档、个数与区间。
    REL＝Σ n·(说−中)²/N，ECE＝Σ n·|说−中|/N，越小越校准；LL＝该样本上的二元 LogLoss。信号桶与成交桶按腿的方向记；实付价那条按实付价分档。各档数值见下方表格。</div></details>`;
  const laneRel=(rows,unit,keys,label)=>{const sorted=[...(rows||[])].sort((a,b)=>tcLaneSort(a.lane,b.lane));
    return sorted.length?`<details style="margin-top:8px"><summary>${label}</summary><div class="grid g3">${sorted.map(r=>reliabilityChart({
      title:TC_LANE_NAMES[r.lane]||r.lane,sub:unit==="桶"?`${r.buckets??0} 桶 · ${r.samples??0} 时点 · ${r.event_days??0} 日`:`${r.legs??0} 腿 · ${r.event_days??0} 日`,
      unit,sets:relSet(r,keys)})).join("")}</div></details>`:"";};
  const relLanes=laneRel(FP.reliability_by_lane,"腿",["ours","market","paid"],"可靠性图按车道：实际买入的桶（已成交腿）")
    +laneRel((FP.ladder_by_lane||{}).lanes,"桶",["ours","market"],"可靠性图按车道：该车道买入时点的整条梯子（每个桶）");
  // Filled against rested-unfilled on one signal set (user 2026-10-10 四项验证).
  const FS=T.fill_selection||{}, FI=FS.in_sample||{}, FF=FS.forward||{};
  const est=(name,v,c,note)=>`<tr><td><b>${name}</b></td><td class="mono ${tone(v)}">${v==null?"—":ci(v,c)}</td><td class="muted">${note}</td></tr>`;
  const estTbl=r=>`<table><thead><tr><th>估计（成交 − 挂上未成交，d＝我方−市场二元 LogLoss）</th><th>值 [95%]</th><th>口径</th></tr></thead><tbody>
    ${est("原始差",r.raw_gap,r.raw_gap_ci,`成交 ${r.filled??0} 腿（d 均值 ${NL(r.mean_d_filled)}）对挂上未成交 ${r.unfilled??0} 腿（${NL(r.mean_d_unfilled)}），不控制组成`)}
    ${est("分层差（主指标）",(r.stratified||{}).estimate,(r.stratified||{}).ci,`层＝车道×提前量×市场价×分歧方向，两组都有的层才计，权重 n_f·n_u/(n_f+n_u)；${(r.stratified||{}).strata??0} 层，覆盖成交 ${(r.stratified||{}).filled_covered??0}、未成交 ${(r.stratified||{}).unfilled_covered??0} 腿`)}
    ${est("配对差",(r.matched||{}).gap,(r.matched||{}).gap_ci,`同车道同站日同桶同方向、两组都有：${(r.matched||{}).groups??0} 组（成交 ${(r.matched||{}).filled??0} / 未成交 ${(r.matched||{}).unfilled??0} 腿）；组内结果相同，差拆成我方 ${NL((r.matched||{}).gap_ll_p)}、市场 ${NL((r.matched||{}).gap_ll_q)}`)}
    ${est("回归：成交系数",(r.regression||{}).coefficient,(r.regression||{}).ci,`d ~ 成交 + 车道 + 提前量档 + 市场价档 + 方向 + |p−q|，最小二乘（${(r.regression||{}).columns??0} 列）`)}
    </tbody></table>`;
  const O2=FI.order_to_fill||{};
  const orow=(name,o)=>o?`<tr><td>${name}</td><td class="mono">${o.legs} · ${o.event_days} 日</td><td class="mono">${(+o.minutes_median).toFixed(1)} 分</td>
     <td class="mono">${n3(o.q_order)} → ${n3(o.q_end)}</td><td class="mono">${sgn(o.move,3)}</td><td class="mono">${pct(o.share_down,0)} / ${pct(o.share_up,0)}</td>
     <td class="mono">${n3(o.p_order)} → ${n3(o.p_end)}</td><td class="mono">${n3(o.paid)}</td><td class="mono">${pct(o.landed)}</td>
     <td class="mono">${NL(o.ll_q_order)} → ${NL(o.ll_q_end)}</td><td class="mono">${NL(o.ll_paid)}</td><td class="mono ${tone(o.d_order)}">${sgn(o.d_order)}</td><td class="mono ${tone(o.d_end)}">${sgn(o.d_end)}</td></tr>`:"";
  const otf=`<table style="margin-top:6px"><thead><tr><th>腿</th><th>样本</th><th>中位间隔</th><th>市场 q 下单 → 成交/撤单</th><th>Δq</th><th>q 降 / 升 &gt;${(+O2.flat||0.01).toFixed(2)}</th><th>我方 p 下单 → 末</th><th>实付</th><th>中</th><th>LL 市场 下单 → 末</th><th>LL 实付</th><th>d 下单</th><th>d 末</th></tr></thead><tbody>
    ${orow(`立即成交（≤ ${O2.instant_minutes??1} 分钟，吃单）`,O2.filled_instant)}${orow("挂单等待后成交",O2.filled_waited)}${orow("挂上未成交（到撤单/过期）",O2.unfilled)}
    ${(O2.waited_by_move||[]).map(r=>orow("　└ 等待后成交："+h(r.move_class),r)).join("")}</tbody></table>
    <div class="muted">「末」＝成交腿的首次成交时刻、未成交腿的最后一条回执（撤单/过期）。已提交盘口只在生产读这个站日时才有，等了半小时以上的挂单常常成交前 30 分钟内没有盘口：取到成交前的 ${O2.books?.before??"—"} 条、改用成交后 30 分钟内第一份的 ${O2.books?.after??"—"} 条、两边都没有的 ${O2.books?.none??"—"} 条不进表。</div>`;
  const J=FF.judgement||{};
  const jtxt=J.verdict?`<b>${h(J.verdict)}</b>（${h(J.judged_at||"")} 判，分层差 ${J.estimate==null?"—":ci(J.estimate,J.ci)}，成交 ${J.filled??"—"} 腿 / ${J.filled_event_days??"—"} 日）`
    :(J.state==="deferred"?`首次检查 ${h(J.first_check_at||"")} 样本不足，顺延到 ${h(FS.read_fallback)} 判一次`:`累计中，${h(FS.read_on)} 后第一次读数且成交 ≥ ${FS.min_filled} 腿、≥ ${FS.min_days} 个事件日时判一次`);
  const fwd=`<div class="card" style="margin-top:8px"><b>前瞻样本外（事先登记，<span class="mono">${h(FS.protocol||"")}</span>）</b>
    <div class="muted">事件日 ≥ ${h(FS.forward_from)}；分组、主指标（分层差）与排除规则已在样本到来前提交，只判一次，之后只报告不改判。</div>
    <div style="margin-top:4px">判读：${jtxt}</div>
    <div class="muted">累计：成交 ${FF.filled??0} 腿 / ${FF.filled_event_days??0} 日，挂上未成交 ${FF.unfilled??0} 腿${(FF.stratified||{}).estimate!=null?`；当前分层差 ${ci(FF.stratified.estimate,FF.stratified.ci)}（判读前只作报告）`:""}。</div></div>`;
  const fillSel=FI.filled!=null?`<details open style="margin-top:8px"><summary>成交与未成交：同一信号集合、控制组成之后，成交与否还说不说明我方对市场更差（样本内：事件日 &lt; ${h(FS.forward_from)}）</summary>
    <div class="scroll">${estTbl(FI)}</div><div class="muted">只比到过交易所的腿；d 按腿方向记，市场 q 是下单时刻整条梯子的参考向量；区间按事件日整块自助。</div>
    <div style="margin-top:8px"><b>下单 → 成交期间的变化</b></div><div class="scroll">${otf}</div>${fwd}</details>`:"";
  if(!B.available||!A) return both+relCharts+funnel+fillSel+lanesTbl+relLanes+pairing;
  const C=B.counts||{};
  const srow=r=>`<tr><td>${h(r.group)}</td><td>${h(r.slice)}</td><td class="mono">${r.buckets}</td><td class="mono">${r.samples}</td><td class="mono">${r.event_days}</td>
     <td class="mono">${n4(r.logloss_ours)}</td><td class="mono">${n4(r.logloss_market)}</td><td class="mono ${tone(r.logloss_diff)}">${ci(r.logloss_diff,r.logloss_diff_ci)}</td>
     <td class="mono">${n4(r.brier_ours)} / ${n4(r.brier_market)}</td><td class="mono">${pct(r.said_ours)} / ${pct(r.said_market)} → ${pct(r.landed)}</td></tr>`;
  const slices=`<details open style="margin-top:8px"><summary>校准每个桶的发生概率：按条件切片（桶位置按市场众数的档距；我方对市场＝该桶 p−q）</summary><div class="scroll" style="max-height:620px"><table>
    <thead><tr><th>组</th><th>切片</th><th>桶</th><th>时点</th><th>日</th><th>LL 我方</th><th>LL 市场</th><th>Δ 我方−市场 [95%]</th><th>Brier 我/市</th><th>说 我/市 → 中</th></tr></thead>
    <tbody>${srow({group:"全部",slice:"—",...A})}${(B.slices||[]).map(srow).join("")}</tbody></table></div></details>`;
  const mk=rows=>rows.map(b=>`<tr><td class="mono">${n3(b.bin[0])}–${n3(b.bin[1])}</td><td class="mono">${b.buckets}</td><td class="mono">${pct(b.said_ours,2)}</td><td class="mono">${pct(b.said_market,2)}</td><td class="mono">${pct(b.landed,2)}</td></tr>`).join("");
  const tbl=(rows,title)=>`<div class="card"><b>${title}</b>${rows?`<table><thead><tr><th>档</th><th>桶</th><th>我方说</th><th>市场说</th><th>中</th></tr></thead><tbody>${rows}</tbody></table>`:"<div class='muted'>—</div>"}</div>`;
  const rel=`<details style="margin-top:8px"><summary>校准每个桶的发生概率：可靠性图（全部桶），按我方 p 分档 / 按市场 q 分档，各档说多少、中多少</summary><div class="grid g2">${tbl(mk(B.reliability_ours||[]),"按我方 p 分档")}${tbl(mk(B.reliability_market||[]),"按市场 q 分档")}</div></details>`;
  const foot=`<div class="muted" style="margin-top:6px">自 ${h(B.since)}：已结算站日 ${C.station_days??"—"}，取到时点 ${C.samples??"—"}，档内前 ${h(B.tries_per_band)} 个决策时点都没有 ${Math.round((+B.book_window_sec||0)/60)} 分钟内完整盘口的档 ${C.band_unpaired??"—"}，梯子对不上 ${C.ladder_mismatch??"—"}。
    读数由后端读数任务写出（data/board_readings/bucket_calibration.json，算于 ${h(B.computed_at_utc||"—")}，${B.build_sec==null?"—":(+B.build_sec).toFixed(0)+" 秒"}）。</div>`;
  return both+relCharts+funnel+fillSel+layers+dist+lanesTbl+relLanes+pairing+slices+rel+foot;
}

// 「每个桶与买入的桶（二元 LogLoss）」, the summary (user 2026-10-17 「优化前端，
// 太多数据太多内容了，提炼主要内容，极简！」): two numbers -- every bucket of the
// ladder and the buckets bought, each ours minus the market's binary log loss
// -- where disagreeing with the market goes wrong, the two reliability
// diagrams, the lanes, and the forward read's state.  Every table the two
// charter-259 sections carried before sits folded under 「明细」.
function bucketCalibration(){
  const b=D.bucket_calibration||{}, t=D.traded_calibration||{};
  const B=currentModelReading(b)?b:{available:false,error:"当前版本待积累"}, T=currentModelReading(t)?t:{available:false};
  const A=B.available?B.all:null, FP=(T.populations||{}).filled||{}, F=FP.all||null;
  const pct=(v,d=0)=>v==null?"—":((+v)*100).toFixed(d)+"%";
  const sgn=(v,d=3)=>v==null?"—":((+v)>=0?"+":"")+(+v).toFixed(d);
  const sig=a=>Array.isArray(a)&&(a[0]>0||a[1]<0);
  const tone=r=>!r||!sig(r.logloss_diff_ci)?"flat":((+r.logloss_diff)>0?"down":"up");
  const verdict=r=>!r?"—":!sig(r.logloss_diff_ci)?"打平":((+r.logloss_diff)>0?"市场更准":"我方更准");
  const ciTip=r=>r&&Array.isArray(r.logloss_diff_ci)?`二元 LogLoss 我方−市场 ${sgn(r.logloss_diff,4)} [${sgn(r.logloss_diff_ci[0],4)}, ${sgn(r.logloss_diff_ci[1],4)}]，按事件日自助 95%；负＝我方更准`:"";
  const big=(label,r,sample,line)=>`<div class="card" title="${h(ciTip(r))}"><div class="muted">${label}</div>
    <div class="mono ${tone(r)}" style="font-size:30px;font-weight:700;line-height:1.25">${r?sgn(r.logloss_diff):"—"}</div>
    <div><b class="${tone(r)}">${verdict(r)}</b> <span class="muted">${sample}</span></div>${line?`<div class="muted mono" style="margin-top:2px">${line}</div>`:""}</div>`;
  const RS=B.reliability_summary||{};
  const ece=k=>(RS[k]||{}).ece==null?"—":(+RS[k].ece).toFixed(3);
  const cards=`<div class="grid g2">
    ${big("每个桶",A,A?`${A.buckets} 桶 · ${A.event_days} 日`:"读数未生成",A?`校准 ECE 我 ${ece("ours")} · 市 ${ece("market")}`:"")}
    ${big("买入的桶",F,F?`${F.legs} 腿 · ${F.event_days} 日`:"成交腿不足",F?`说 我 ${pct(F.said_ours)} · 市 ${pct(F.said_market)} → 中 ${pct(F.landed)} · 回报 ${F.return==null?"—":sgn(F.return*100,1)+"%"}`:"")}</div>`;
  // Where the gap is: bucket position against the market's mode, and Δ by how
  // far our p sits from the market's q.
  const sl=g=>(B.slices||[]).filter(r=>r.group===g);
  const pos=sl("桶位置");
  const posCards=pos.length?`<div class="grid g4" style="margin-top:8px">${pos.map(r=>`<div class="card" title="${h(ciTip(r))}"><div class="muted">${h(r.slice)}</div>
    <div class="mono" style="font-size:22px;font-weight:700">中 ${pct(r.landed)}</div><div class="muted mono">我 ${pct(r.said_ours)} · 市 ${pct(r.said_market)}</div></div>`).join("")}</div>`:"";
  const gap=sl("我方对市场");
  const bars=(()=>{if(!gap.length) return "";
    const W=420, L=104, R=56, RH=22, H=gap.length*RH+8, mid=L+(W-L-R)/2, half=(W-L-R)/2;
    const m=Math.max(1e-9,...gap.map(r=>Math.abs(+r.logloss_diff||0)));
    const rows=gap.map((r,i)=>{const v=+r.logloss_diff||0, w=half*Math.abs(v)/m, y=4+i*RH;
      const c=!sig(r.logloss_diff_ci)?"var(--muted)":(v>0?"var(--down)":"var(--up)");
      return `<g><title>${h(r.slice)} · ${r.buckets} 桶 · ${h(ciTip(r))}</title>
        <text x="${L-8}" y="${y+14}" text-anchor="end" class="trend-ax">${h(String(r.slice).replace("p−q ","").replace(/(\d)–/,"$1 ~ "))}</text>
        <rect x="${(v>0?mid:mid-w).toFixed(1)}" y="${y+4}" width="${Math.max(1,w).toFixed(1)}" height="${RH-8}" rx="2" fill="${c}"/>
        <text x="${W-R+6}" y="${y+14}" class="trend-ax">${sgn(v)}</text></g>`;}).join("");
    return `<div class="card"><div class="trend-t">分歧 ΔLogLoss</div><div class="muted trend-s">p−q 分档（右＝市场更准）</div>
      <svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="按 p−q 分档的 LogLoss 差"><line x1="${mid}" x2="${mid}" y1="0" y2="${H}" stroke="var(--line)"/>${rows}</svg></div>`;})();
  const relSet=(o,keys)=>Object.fromEntries(keys.map(k=>[k,{bins:(o||{})[`reliability_${k}`]||[],summary:((o||{}).reliability_summary||{})[k]||{}}]));
  const rel=`<div class="grid g2" style="margin-top:8px">${reliabilityChart({title:"可靠性 · 每个桶",unit:"桶",sets:relSet(B,["ours","market"])})}
    ${reliabilityChart({title:"可靠性 · 买入的桶",unit:"腿",sets:relSet(FP,["ours","market"])})}</div>`;
  const lanes=(FP.slices||[]).filter(r=>r.group==="车道").sort((a,b)=>tcLaneSort(a.slice,b.slice));
  const laneTbl=lanes.length?`<div class="card"><div class="trend-t">按车道 · 买入的桶</div><table><thead><tr><th>车道</th><th>腿</th><th>Δ</th><th>回报</th></tr></thead><tbody>
    ${lanes.map(r=>`<tr title="${h(ciTip(r))}"><td>${h(TC_LANE_NAMES[r.slice]||r.slice)}</td><td class="mono">${r.legs}</td>
      <td class="mono ${tone(r)}">${sgn(r.logloss_diff)}${sig(r.logloss_diff_ci)?"*":""}</td><td class="mono">${r.return==null?"—":sgn(r.return*100,1)+"%"}</td></tr>`).join("")}</tbody></table></div>`:"";
  const head=`<h2 title="宪章 259：只评价，不改下单。二元 LogLoss 低者好；Δ＝我方−市场，正＝市场更准">二元校准 · 每个桶 / 买入的桶</h2>`;
  const foot=`<div class="muted" style="margin-top:4px;font-size:11.5px">算于 ${h(String(B.computed_at_utc||"—").slice(0,16).replace("T"," "))}Z</div>`;
  return head+cards+posCards+`<div class="grid g2" style="margin-top:8px">${bars}${laneTbl}</div>`+rel+foot
    +`<details style="margin-top:8px"><summary>明细</summary>${calibrationLadderDetail()}${T.available?calibrationTradedDetail():""}</details>`;
}


// 「兑现层（影子）」, the summary (user 2026-10-17 「继续改：兑现层」, after
// 「优化前端，太多数据太多内容了，提炼主要内容，极简！」): three verdicts -- the
// calibration gate, b against the market as it stands, and the go-live call
// -- each check as a lamp, the walk-forward reliability drawn, and the
// settled shadow legs.  Every former table sits folded under 「明细」.
function realisationLayer(){
  const T=D.realisation_layer||{};
  if(!T.available) return `<div class="muted">兑现层读数这一轮没有生成。</div>`;
  const F=T.fit||{}, G=F.gate||{}, L=G.logscore||{}, V=T.go_live||{}, R=F.realised||{};
  const pct=(v,d=0)=>v==null?"—":((+v)*100).toFixed(d)+"%";
  const sgn=(v,d=3)=>v==null?"—":((+v)>=0?"+":"")+(+v).toFixed(d);
  const ivl=a=>Array.isArray(a)&&a.length>=3?`${sgn(a[0],4)} [${sgn(a[1],4)}, ${sgn(a[2],4)}]`:"";
  const sig=a=>Array.isArray(a)&&a.length>=3&&(a[1]>0||a[2]<0);
  const big=(label,value,cls,sub,tip)=>`<div class="card" title="${h(tip||"")}"><div class="muted">${label}</div>
    <div class="${cls}" style="font-size:30px;font-weight:700;line-height:1.25">${value}</div><div class="muted mono">${sub}</div></div>`;
  const gateWord={ADMITTED:["up","通过"],REFUSED:["down","未过"],ACCUMULATING:["flat","样本不足"]}[G.state]||["flat",F.available?h(G.state||"—"):"无拟合"];
  const slope=(G.calibration_line||{}).slope;
  const vm=L.layer_minus_market;
  const vmWord=!Array.isArray(vm)?["flat","—"]:(!sig(vm)?["flat","打平"]:(vm[0]<0?["up","b 更准"]:["down","市场更准"]));
  const tradeWord={ready:["up","可以上线"],blocked:["down","不上线"],waiting:["flat","等结算"]}[V.trade]||["flat","—"];
  const cards=`<div class="grid g3">
    ${big("校准门",gateWord[1],gateWord[0],`出区间 ${G.cells_outside??"—"}/${G.cells_allowed??"—"} 格 · 斜率 ${Array.isArray(slope)?(+slope[0]).toFixed(2):"—"}`,"前推可靠性：完全校准时出区间的格数在允许数以内，斜率含 1、截距含 0")}
    ${big("b 对市场（LogScore）",`<span class="mono" style="font-size:inherit">${Array.isArray(vm)?sgn(vm[0]):"—"}</span> <span style="font-size:16px">${vmWord[1]}</span>`,vmWord[0],`前推 ${G.scored_days??"—"} 天 · ${G.scored_decisions??"—"} 决策`,`兑现层−市场 ${ivl(vm)} nat/决策；负＝b 更准`)}
    ${big("Proper 改读 b",tradeWord[1],tradeWord[0],`b 作信念：${V.belief_ready?"合格":"未合格"}`,"上线需要信念两项全过，且改下单四项全过")}</div>`;
  const lamp={pass:["up","✓"],fail:["down","✕"],wait:["flat","…"]};
  const short={gate:"校准门",vs_market:"比市场准",model_increment:"模型增量",event_days:"结算事件日",
    filled_realised:"成交兑现",belief_on_legs:"b 说≈中",replay_vs_current:"回放不差于现行"};
  const val={event_days:v=>`${v.days}/${v.need}`};
  const chips=(V.checks||[]).length?`<div class="card" style="margin-top:8px;display:flex;flex-wrap:wrap;gap:6px 18px">${V.checks.map(c=>{const [cls,mark]=lamp[c.state]||["flat","?"];
    return `<span title="${h(c.label)}"><b class="${cls}">${mark}</b> ${short[c.key]||h(c.label)}${val[c.key]&&c.value?` <span class="mono muted">${val[c.key](c.value)}</span>`:""}</span>`;}).join("")}</div>`:"";
  const bins=(F.cells||[]).filter(c=>c.group==="all").map(c=>({bin:c.bin,buckets:c.buckets,said:c.said,landed:c.landed,
    landed_ci:Array.isArray(c.gap)&&c.gap.length>=3?[c.said+c.gap[1],c.said+c.gap[2]]:null}));
  const rel=bins.length?reliabilityChart({title:"前推可靠性 · b",sub:`${h(G.first_scored_day||"")} – ${h(G.last_scored_day||"")}`,unit:"桶",sets:{b:{bins,summary:{}}}}):"";
  const LANE={proper_bet:"Proper",tail_short:"远尾做空"};
  const leg=(r,which)=>`<tr title="兑现 ${ivl(r.realised)}（份额计，已扣费）"><td>${h(LANE[r.lane]||r.lane)} ${h(r.side)}</td><td class="muted">${which}</td><td class="mono">${r.legs} · ${r.event_days} 日</td>
    <td class="mono">${pct(r.belief_side)} → ${pct(r.landed_side)}</td><td class="mono ${sig(r.realised)?(r.realised[0]>0?"up":"down"):"flat"}">${r.realised?sgn(r.realised[0]*100,1)+"¢":"—"}</td></tr>`;
  const legRows=[...(R.decided||[]).map(r=>leg(r,"首判")),...(R.filled||[]).map(r=>leg(r,"成交"))].join("");
  const legs=`<div class="card"><div class="trend-t">影子腿对结算</div>${legRows?`<table><thead><tr><th>车道</th><th></th><th>腿</th><th>b 说 → 中</th><th>兑现/份</th></tr></thead><tbody>${legRows}</tbody></table>`:`<div class="muted">尚无已结算的影子腿</div>`}</div>`;
  const head=`<h2 title="宪章 254：b＝P(Y | p, q)，看到天气模型 p 又看到市场 q 之后各桶的兑现概率；每晚按已结算 P0（>36h）重拟、逐日前推过校准门；只记录，不改下单">兑现层（影子）</h2>`;
  const foot=`<div class="muted" style="margin-top:6px">拟合于 ${h(String(F.fitted_at_utc||"—").slice(0,16).replace("T"," "))}Z · 只记录，不改下单</div>`;
  return head+cards+chips+`<div class="grid g2" style="margin-top:8px">${rel}${legs}</div>`+foot
    +`<details style="margin-top:10px"><summary>明细</summary>${realisationLayerDetail()}</details>`;
}

// 「兑现层（影子）」(charter 254): b = P(Y | p, q), the belief an edge is
// priced on -- the market sharpened, its modal bucket and the two beside it
// lifted, and the weather model's width and shape where the two centres
// agree.  Read only: the nightly fit's file and the shadow rows the lanes
// wrote; nothing on this page trades.
function realisationLayerDetail(){
  const T=D.realisation_layer||{};
  if(!T.available) return "";
  const F=T.fit||{}, S=T.shadow||{};
  const pct=(v,d=1)=>v==null?"—":((+v)*100).toFixed(d)+"%";
  const pt=(v,d=1)=>v==null?"—":((+v)>=0?"+":"")+((+v)*100).toFixed(d);
  const num=(v,d=3)=>v==null?"—":(+v).toFixed(d);
  const ci=(a,scale=100,d=1)=>Array.isArray(a)?`${pt(a[0]/100*scale,d)} [${pt(a[1]/100*scale,d)}, ${pt(a[2]/100*scale,d)}]${(a[1]>0||a[2]<0)?"*":""}`:"—";
  const nat=a=>Array.isArray(a)?`${(+a[0]).toFixed(4)} [${(+a[1]).toFixed(4)}, ${(+a[2]).toFixed(4)}]${(a[1]>0||a[2]<0)?"*":""}`:"—";
  const tile=(name,value,note)=>`<div class="card"><div class="muted">${name}</div><div class="mono" style="font-size:1.35em">${value}</div><div class="muted">${note}</div></div>`;
  const verdict=goLive();
  if(!F.available) return verdict+`<div class="card muted">尚无拟合文件（data/realisation_layer/active.json）。后端读数任务每小时检查一次，满 20 小时或代码变更即重拟。</div>`+shadowBlock();
  const G=F.gate||{}, L=G.logscore||{}, line=G.calibration_line||{}, top=G.top_bucket||{}, pop=F.population||{};
  const state=G.state||"—";
  const pill=state==="ADMITTED"?"green":(state==="REFUSED"?"red":"amber");
  const stateText={ADMITTED:"校准门通过",REFUSED:"校准门未过",ACCUMULATING:"样本不足"}[state]||state;
  const theta=F.theta||{};
  const names={market_power:"市场拉尖",modal_bucket:"众数桶",beside_mode:"众数隔壁",width_agree:"宽度·中心一致",shape_agree:"形状·中心一致",width_disagree:"宽度·中心不一致",shape_disagree:"形状·中心不一致"};
  const params=Object.keys(names).map(k=>`${names[k]} <span class="mono">${theta[k]==null?"—":(+theta[k]).toFixed(3)}</span>`).join(" · ");
  const head=`<div class="card"><span class="pill ${pill}">${h(stateText)}</span>
    <span class="muted">拟合于 ${h(F.fitted_at_utc||"—")}（${F.age_hours==null?"—":F.age_hours+" 小时前"}），窗口 ${h(pop.floor_day||"—")} 之后至 ${h(pop.latest_day||"—")}，
    ${pop.decisions==null?"—":pop.decisions} 个决策 / ${pop.station_days==null?"—":pop.station_days} 个站日；前推计分 ${G.scored_days==null?"—":G.scored_days} 天（${h(G.first_scored_day||"—")} 至 ${h(G.last_scored_day||"—")}）。</span>
    <div class="muted" style="margin-top:4px">参数：${params}</div></div>`;
  const slope=line.slope||[], icpt=line.intercept||[];
  const tiles=`<div class="grid g3" style="margin-top:8px">
    ${tile("出区间的格 / 允许", `${G.cells_outside==null?"—":G.cells_outside} / ${G.cells_allowed==null?"—":G.cells_allowed}`, `共判 ${G.cells_judged==null?"—":G.cells_judged} 格（十个概率档 × 全部/众数桶/隔壁/≥2档，桶数≥200）；完全校准时出区间的格数在允许数以内`)}
    ${tile("校准线斜率", slope.length?`${num(slope[0])} [${num(slope[1])}, ${num(slope[2])}]`:"—", `截距 ${icpt.length?`${num(icpt[0])} [${num(icpt[1])}, ${num(icpt[2])}]`:"—"}；斜率含 1、截距含 0 才算校准`)}
    ${tile("清晰度：平均最高桶", `${pct(top.layer)} / ${pct(top.market)}`, "兑现层 / 市场原样；校准之内越高越好")}
    ${tile("LogScore：兑现层 − 市场", nat(L.layer_minus_market), "负＝比市场原样准（nat/决策）")}
    ${tile("模型的信息增量", nat(L.layer_minus_market_only_pool), "兑现层 − 不含模型的同形状池；负＝天气模型在市场之外还带信息")}
    ${tile("LogScore 绝对值", `${nat(L.layer)}`, `市场原样 ${nat(L.market)}`)}
  </div>`;
  const cells=(F.cells||[]).map(c=>`<tr${c.outside?' style="color:#ff7b72"':""}><td>${h({all:"全部",modal:"众数桶",beside:"隔壁",far:"≥2档"}[c.group]||c.group)}</td>
    <td class="mono">${num(c.bin[0])}–${num(c.bin[1])}</td><td class="mono">${c.buckets}</td>
    <td class="mono">${pct(c.said,1)}</td><td class="mono">${pct(c.landed,1)}</td>
    <td class="mono">${ci(c.gap)}</td><td>${c.judged?(c.outside?"出区间":"在区间内"):"桶数不足，不判"}</td></tr>`).join("");
  const reliability=`<details open style="margin-top:8px"><summary>前推可靠性：说多少、中多少（全部桶十个概率档，另列出其它位置组里出区间的格）</summary>
    <table><thead><tr><th>位置</th><th>b 档</th><th>桶数</th><th>说</th><th>中</th><th>中−说（点）[95%]</th><th>判</th></tr></thead><tbody>${cells||"<tr><td colspan=7 class='muted'>无</td></tr>"}</tbody></table></details>`;
  const R=F.realised||{};
  const realisedRows=(which,label)=>(R[which]||[]).map(r=>`<tr><td>${label}</td><td>${h(r.lane)}</td><td>${h(r.side)}</td>
    <td class="mono">${r.legs}</td><td class="mono">${r.event_days}</td><td class="mono">${pct(r.belief_side)}</td>
    <td class="mono">${pct(r.landed_side)}</td><td class="mono">${num(r.price)}</td><td class="mono">${pt(r.claimed,2)}</td>
    <td class="mono">${ci(r.realised,100,2)}</td><td class="mono">${r.sure_legs}</td><td class="mono">${ci(r.sure_realised,100,2)}</td></tr>`).join("");
  const settledRows=realisedRows("decided","每腿首判")+realisedRows("filled","已成交");
  const realised=`<details open style="margin-top:8px"><summary>影子腿对结算：b 说的、实际中的、edge 声称与兑现（¢/份，已扣费；区间按事件日自助）</summary>
    ${settledRows?`<table><thead><tr><th>口径</th><th>车道</th><th>方向</th><th>腿</th><th>事件日</th><th>b（本方向）</th><th>实际</th><th>均价</th><th>声称 edge</th><th>兑现 [95%]</th><th>有把握的腿</th><th>有把握兑现</th></tr></thead><tbody>${settledRows}</tbody></table>`
      :`<div class="muted">尚无已结算的影子腿（${R.available===false?"影子表还没建":"等第一批站日结算"}）。</div>`}</details>`;
  return verdict+head+tiles+reliability+realised+shadowBlock();
  // 上线判定 (user 2026-10-05 「兑现层：给我一个可以上线的明确看板或总结」):
  // the backend's criteria, each with its reading and a lamp; two verdicts --
  // b as the betting belief, and the Proper lane posting on b instead of p.
  function goLive(){
    const V=T.go_live||{};
    if(!(V.checks||[]).length) return "";
    const lampOf={pass:["green","过"],fail:["red","不过"],wait:["amber","等待"]};
    const ivl=(a,scale,d,unit)=>Array.isArray(a)?`${(+a[0]*scale).toFixed(d)} [${(+a[1]*scale).toFixed(d)}, ${(+a[2]*scale).toFixed(d)}]${unit}`:"—";
    const show={
      gate:v=>v?`${h(v.state||"—")} · 出区间 ${v.outside??"—"}/${v.allowed??"—"} 格 · 斜率 ${Array.isArray(v.slope)?(+v.slope[0]).toFixed(3):"—"}`:"尚无拟合",
      vs_market:v=>ivl(v,1,4," nat"),
      model_increment:v=>ivl(v,1,4," nat"),
      event_days:v=>`${v.days} / ${v.need} 天`,
      filled_realised:v=>ivl(v,100,2,"¢"),
      belief_on_legs:v=>ivl(v,100,1," 点"),
      replay_vs_current:v=>`现行 ${v.current_days} 站日 每腿 +${v.current_margin_pts} 点 [${v.current_ci}] ｜ 改读 b ${v.b_days} 站日 +${v.b_margin_pts} 点 [${v.b_ci}] ｜ 多放进来的 ${v.added_days} 站日 +${v.added_margin_pts} 点 [${v.added_ci}]`,
    };
    const want={gate:"ADMITTED",vs_market:"上界 < 0",model_increment:"仅参考，不作门",event_days:`≥ ${V.min_event_days} 天`,
      filled_realised:"下界 > 0",belief_on_legs:"区间含 0",replay_vs_current:"每腿不差于现行，且多放的那批下界 > 0"};
    const group={belief:"信念",info:"参考",trade:"改下单"};
    const rows=V.checks.map(c=>{const [tone,word]=lampOf[c.state]||["muted",c.state];
      return `<tr><td class="muted">${group[c.group]||c.group}</td><td>${h(c.label)}</td><td class="muted">${h(want[c.key]||"")}</td>
        <td class="mono">${c.value==null?"—":(show[c.key]?show[c.key](c.value):h(JSON.stringify(c.value)))}</td>
        <td><span class="dot ${tone}"></span>${word}</td></tr>`;}).join("");
    const tradeWord={ready:["green","可以上线"],blocked:["red","不上线"],waiting:["amber","等结算"]}[V.trade]||["muted","—"];
    return `<div class="card" style="margin-top:8px"><b>上线判定</b>
      <div style="margin:6px 0">
        <span class="pill ${V.belief_ready?"green":"amber"}">b 作下注信念：${V.belief_ready?"合格":"未合格"}</span>
        <span class="pill ${tradeWord[0]}">Proper 改读 b 下单：${tradeWord[1]}</span>
      </div>
      <table data-grouped="1"><thead><tr><th>类</th><th>判据</th><th>门槛</th><th>当前</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }
  function shadowBlock(){
    if(!S.available) return `<div class="card muted" style="margin-top:8px">影子表 realisation_layer_shadow 还没有行：两条线下一次判腿时写入。</div>`;
    const counts=(S.counts||[]).map(c=>`<tr><td>${h(c.lane)}</td><td>${h(c.kind)}</td><td>${h(c.state)}</td><td class="mono">${c.rows}</td><td class="mono">${h(c.last_at_utc||"—")}</td></tr>`).join("");
    // One row per leg (user 2026-10-06「合并同一站点」): a rung re-posted ten
    // times was ten rows.  Grouped on lane, station, day, bucket and
    // side (the plan and its rungs together); the newest judgement leads, the spread of price / q / edge and
    // the order outcomes are summed up, every judgement is one click down.
    const groups=new Map();
    (S.recent||[]).forEach(r=>{
      const k=[r.lane,r.station_id,r.event_date,r.bucket,r.side].join("|");
      if(!groups.has(k)) groups.set(k,[]);
      groups.get(k).push(r);
    });
    const span=(xs,f)=>{const v=xs.map(f).filter(x=>x!=null&&isFinite(+x)).map(Number); if(!v.length) return null; return [Math.min(...v),Math.max(...v)];};
    const rng=(a,fmt)=>!a?"—":(Math.abs(a[1]-a[0])<1e-9?fmt(a[0]):`${fmt(a[0])}–${fmt(a[1])}`);
    const rows=[...groups.values()].map(list=>{
      list.sort((a,b)=>String(b.judged_at_utc).localeCompare(String(a.judged_at_utc)));
      const r=list[0], n=list.length;
      const settled=r.settled_bucket?(r.settled_bucket===r.bucket?`<b>${h(r.settled_bucket)}</b>`:h(r.settled_bucket)):"未结算";
      const edgeColor=r.edge==null?"":(+r.edge>0?' style="color:#3fb950"':' style="color:#8b949e"');
      // A plan row has no order of its own: only the rungs' outcomes are counted.
      const orders={}; list.forEach(x=>{if(!x.order_state) return; orders[x.order_state]=(orders[x.order_state]||0)+1;});
      if(!Object.keys(orders).length) orders["—"]=1;
      const filled=list.reduce((a,x)=>a+(+x.filled_size>0?+x.filled_size:0),0);
      const first=String(list[n-1].judged_at_utc||"").slice(11,16), last=String(r.judged_at_utc||"").slice(5,16);
      const when=n>1?`<details><summary class="mono">${h(last)} <span class="muted">· ${n} 次（${h(first)} 起）</span></summary>${
        list.map(x=>`<div class="mono sd-sub">${h(String(x.judged_at_utc||"").slice(11,16))} ${h(x.kind)} 价 ${num(x.price)} q ${pct(x.q)} edge ${pt(x.edge,1)} ${h(x.order_state||"")}</div>`).join("")}</details>`
        :`<span class="mono">${h(last)}</span>`;
      const kinds=[...new Set(list.map(x=>x.kind))].reverse().join("+");
      return `<tr><td>${when}</td><td>${h(r.lane==="proper_bet"?"Proper":(r.lane==="tail_short"?"远尾":r.lane))}·${h(kinds)}</td>
        <td>${h(r.station_id)}</td><td class="mono">${h(r.event_date)}</td><td>${h(r.bucket)}</td><td>${h(r.side)}</td>
        <td class="mono">${rng(span(list,x=>x.price),num)}</td><td class="mono">${pct(r.p)}</td><td class="mono">${rng(span(list,x=>x.q),pct)}</td>
        <td class="mono">${pct(r.b)} [${pct(r.b_low)}, ${pct(r.b_high)}]</td>
        <td class="mono"${edgeColor}>${pt(r.edge,1)}${n>1?`<div class="muted sd-sub">${rng(span(list,x=>x.edge),v=>pt(v,1))}</div>`:""}</td><td class="mono">${pt(r.edge_sure,1)}</td>
        <td>${h(r.outcome||"—")}</td><td>${Object.entries(orders).map(([o,c])=>h(o)+(c>1?"×"+c:"")).join(" · ")}${filled>0?" · 累计成交 "+filled.toFixed(2)+" 份":""}</td>
        <td>${settled}</td><td class="muted">${h(r.state)}</td></tr>`;}).join("");
    return `<details open style="margin-top:8px"><summary>两条线判过的腿，按兑现层读（最近 60 条，同一条腿多次判定合成一行；价 / q / edge 写成区间，点「判于」展开每一次；edge 单位：点/份，已扣手续费；正＝b 说这条腿有利）</summary>
      <div class="scroll" style="max-height:520px"><table><thead><tr><th>判于</th><th>车道</th><th>站</th><th>事件日</th><th>桶</th><th>方向</th><th>价</th><th>模型 p</th><th>市场 q</th><th>兑现层 b [10%, 90%]</th><th>edge</th><th>有把握 edge</th><th>车道的决定</th><th>订单</th><th>结算桶</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table></div></details>
      <details style="margin-top:8px"><summary>影子行计数</summary><table><thead><tr><th>车道</th><th>种类</th><th>状态</th><th>行数</th><th>最近</th></tr></thead><tbody>${counts}</tbody></table></details>`;
  }
}

function properBetLane(){
  const T=D.proper_bet_lane||{};
  if(!T.available) return `<div class="muted">Proper 下注线读数这一轮没有生成（这一节随整库渲染出数）。</div>`;
  const S=T.settings||{}, E=T.evaluations||{}, R=T.trades||{};
  const usd=v=>v==null?"—":((v<0?"−":"")+"$"+Math.abs(+v).toFixed(2));
  const pc=v=>v==null?"—":(Math.round(+v*1000)/10)+"%";
  const n2=v=>v==null?"—":(+v).toFixed(2);
  const n3=v=>v==null?"—":(+v).toFixed(3);
  const sg=v=>v==null?"—":((+v>=0?"+":"−")+Math.abs(+v).toFixed(2));
  const secs=v=>v==null?"—":(Math.round(+v)+"s");
  const cnt=v=>v==null?"—":v;
  const tile=(label,val,sub)=>`<div class="card"><div class="muted">${label}</div>
    <div class="mono" style="font-size:1.35em">${val}</div>${sub?`<div class="muted">${sub}</div>`:""}</div>`;
  const settings=`<div class="card"><div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
      <b>Proper 下注线</b> <span class="muted">（LogScore 仓位 s = log(p/q)，YES/NO 双边）</span>
      <span class="pill ${S.enabled?"green":"red"}">${S.enabled?"运行中":"已关闭"}</span>
      <span class="pill">开仓阶段 ${h((S.opening_stages||[]).join("·")||"—")}</span>
      <span class="pill">距结算 &gt; ${n2(S.min_hours_to_settlement)}h</span>
      <span class="pill">首决策新鲜窗 ${secs(S.first_decision_fresh_seconds)}</span>
      <span class="pill">下单盘口 ≤ ${secs(S.send_book_fresh_seconds)}</span>
      <span>每笔 <b class="mono">${usd(S.stake_usdc)}</b>（顶部「Proper每笔」旋钮可调）</span>
      <span class="muted">规则 <b class="mono">${h(S.rule||"—")}</b></span>
    </div>
    <div class="muted" style="margin-top:6px">规则：在站日的首个开仓阶段决策上、距本站结算时钟还有 ${n2(S.min_hours_to_settlement)} 小时以上时，
    p＝这个决策读到的天气模型服务向量，q＝一本新鲜盘口的归一中价，整条梯子上 s<sub>k</sub>＝log(p<sub>k</sub>/q<sub>k</sub>)，D＝KL(q‖p)。
    s＞0 的桶买 YES、s＜0 的桶买 NO；每条腿在自己那一侧盘口的买一加一跳挂 post-only（YES 挂价须低于 p<sub>k</sub>，NO 挂价须低于 1−p<sub>k</sub>，不守就这一轮不挂），
    有效期取交易所最短，没成交就在新盘口上重挂，直到这条腿成交、站日离开 P0 或出了窗口。份数 x<sub>k</sub>＝λ·|s<sub>k</sub>|，
    λ 把整仓挂满每笔预算 ${usd(S.stake_usdc)}（宪章 252），但不低于交易所最小单量（|s| 最小的腿恰为最小单量）；可用现金不够时预算压到现金，连最小单都撑不起时按 |s| 从大到小取撑得起的最长前缀。持有到结算。</div></div>`;
  const rules=E.by_rule||[];
  const byRule=rules.map((r,i)=>`<span class="pill ${i===rules.length-1?"green":"amber"}" title="${h(r.first_at_utc||"")} → ${h(r.last_at_utc||"")}">${h(String(r.rule_version||"").replace("proper_bet_lane_",""))}：评估 ${r.evaluated} · 出计划 ${r.planned}</span>`).join(" ");
  const ps=E.plan_states||{};
  const evalTiles=E.available?`<div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap"><span class="muted">按规则版本：</span>${byRule}</div>
    <div class="grid g3" style="margin-top:8px">
    ${tile("判过的首决策",E.total,`${E.event_days} 个事件日 · 最近 ${h((E.last_at_utc||"").slice(0,16).replace("T"," "))}Z`)}
    ${tile("出计划 / 计划腿 / 计划成本",`${E.planned} / ${E.planned_legs} / ${usd(E.planned_cost_usdc)}`,`计划中 ${cnt(ps.active||0)} · 已完成 ${cnt(ps.done||0)} · 已关闭 ${cnt(ps.closed||0)}`)}
    ${tile("订单 / 成交（YES·NO）/ 已结算",`${cnt(R.orders)} / ${cnt(R.filled)} / ${cnt(R.settled)}`,`YES ${cnt(R.filled_yes)} · NO ${cnt(R.filled_no)} · 在飞 ${usd(R.in_flight_usdc)}`)}
  </div>`:`<div class="muted" style="margin-top:8px">评估表尚未建立（常驻重启后第一轮才写）。</div>`;
  const excluded=R.stats_excluded||[];
  const excludedNote=excluded.length?`<div class="muted" style="margin-top:4px">以上统计不含 ${excluded.map(x=>`${h(x.station_id)} ${h(x.event_date)} ${h(x.bucket)} ${h(x.side)}`).join("、")}（熊先生裁决不计入统计，逐笔表里照常列出并标注）。</div>`:"";
  const money=R.available&&R.settled?`<div class="grid g3" style="margin-top:8px">
    ${tile("投入 → 赔付",`${usd(R.stake_usdc)} → ${usd(R.payout_usdc)}`,`已结算 ${cnt(R.settled)} 笔`)}
    ${tile("盈亏 / ROI",`${usd(R.pnl_usdc)} / ${pc(R.roi)}`,`命中 ${cnt(R.hits)} / ${R.settled}`)}
    ${tile("命中率",pc(R.hit_rate),"按订单计：YES 单桶落中算中，NO 单桶没落中算中")}
  </div>`:"";
  // One row per order (station day × bucket × side), its reposted rungs
  // summed by the backend; orders that never filled and have nothing
  // working are not trades and are not sent.
  const shown=R.rows||[];
  const STATE_ZH={filled:"已成交", partially_filled:"部分成交", submitted:"挂单中"};
  const stateTxt=t=>{
    const word=STATE_ZH[t.state]||h(t.state||"");
    return t.state!=="filled"&&t.state!=="partially_filled"&&+t.filled_size>0?`部分成交 · ${word}`:word;
  };
  const rows=shown.map(t=>`<tr>
    <td>${h(t.station_id)}</td><td class="mono">${h(t.event_date)}</td><td>${h(t.bucket)}</td>
    <td><span class="pill ${t.side==="NO"?"amber":"green"}">${h(t.side)}</span></td>
    <td class="mono">${t.avg_fill_price==null?`<span class="muted">挂 ${n3(t.last_limit_price)}</span>`:n3(t.avg_fill_price)}</td>
    <td class="mono">${t.requested_size==null?"—":(+t.requested_size).toFixed(2)}</td>
    <td class="mono">${(+t.filled_size).toFixed(2)}</td><td class="mono">${usd(t.filled_notional_usdc)}</td>
    <td>${stateTxt(t)}</td><td>${t.settled_bucket?h(t.settled_bucket):"<span class='muted'>未结算</span>"}</td>
    <td>${t.hit==null?"—":(t.hit?"<span class='pill green'>中</span>":"<span class='pill red'>未中</span>")}</td>
    <td class="mono">${t.pnl_usdc==null?"—":usd(t.pnl_usdc)}${t.stats_excluded?` <span class="pill amber">不计入统计</span>`:""}</td></tr>`).join("");
  const tradeTable=`<details style="margin-top:8px"><summary>逐笔订单（全部 ${shown.length} 笔${excluded.length?`，其中 ${excluded.length} 笔不计入统计`:""}，同站日同桶同方向合并为一笔，新的在上）</summary>
    ${rows?`<table><thead><tr><th>站</th><th>事件日</th><th>桶</th><th>方向</th><th>成交均价</th><th>目标股</th><th>成交股</th><th>成交额</th><th>状态</th><th>结算桶</th><th>命中</th><th>盈亏</th></tr></thead><tbody>${rows}</tbody></table>`:`<div class="muted">还没有一笔。</div>`}</details>`;
  return settings+evalTiles+money+excludedNote+tradeTable;
}

// 「秤砣线」(charter 146): the lane's switch and stake, the first decisions it
// scored, and its trades -- on their own page, never mixed into the basket
// book's numbers (user ruling 2026-09-18: 单独的统计).
function mbSwitchTab(key){
  try { localStorage.setItem("mb_active_pane", key); } catch(_){}
  const root = document.getElementById("mb-board");
  if(!root) return;
  root.querySelectorAll("[data-mb-tab]").forEach(btn => {
    const on = btn.getAttribute("data-mb-tab") === key;
    btn.classList.toggle("on", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  root.querySelectorAll("[data-mb-pane]").forEach(el => {
    el.hidden = el.getAttribute("data-mb-pane") !== key;
  });
}
function moneyBoard(){
  const allPanes = MONEY_BOARD.flatMap(c => c.panes);
  if(!allPanes.length) return "";
  let active = allPanes[0][0];
  try {
    const saved = localStorage.getItem("mb_active_pane");
    if(saved && allPanes.some(p => p[0] === saved)) active = saved;
  } catch(_){}
  const metaFor = key => {
    if(key === "obsvsfcshift"){
      const T = D.obs_vs_fc_shift_lane || {}, S = T.settings || {}, E = T.evaluations || {};
      const HT = D.seb_edge_stop_lane || {}, HS = HT.settings || {}, HE = HT.evaluations || {};
      const hasPnl = E.live_pnl_usdc != null || HE.live_pnl_usdc != null;
      return {
        dotCls: (S.enabled || HS.enabled) ? "on" : "",
        entries: (E.live_entries ?? 0) + (HE.live_entries ?? 0),
        pnl: hasPnl ? Number(E.live_pnl_usdc || 0) + Number(HE.live_pnl_usdc || 0) : null,
        mtm: null,
        waitTxt: "待触发",
      };
    }
    if(key === "exp_daily_tmin" || key === "exp_macro_giss"){
      const M = D.expansion_temp_monitor || {}, E2E = M.e2e_ledger || {};
      const laneKey = key === "exp_daily_tmin" ? "daily_tmin_sbl" : "macro_giss_loti";
      const agg = (((E2E.strategy_board || {}).by_lane || {})[laneKey]) || {};
      const modeObj = E2E.mode || {};
      const dCfg = ((modeObj.lanes_dials || {})[laneKey]) || {};
      const isLive = modeObj.execution_mode === "production_live" && Boolean(dCfg.live_submit_authorized);
      return {
        dotCls: isLive ? "on" : (E2E.available ? "shadow" : ""),
        entries: agg.entries ?? 0,
        pnl: (agg.settled_entries ?? 0) > 0 ? agg.pnl_usdc : null,
        mtm: (agg.pending_entries ?? 0) > 0 ? agg.mtm_unrealized_pnl_usdc : null,
        waitTxt: E2E.available ? "影子守望" : "待初始化",
      };
    }
    return {dotCls: "", entries: 0, pnl: null, mtm: null, waitTxt: "待触发"};
  };
  const sUsd = v => v == null ? "" : ((+v)>=0 ? "+" : "-") + "$" + Math.abs(+v).toFixed(2);
  const tabBtns = allPanes.map(([key, label]) => {
    const m = metaFor(key);
    const shortName = key === "obsvsfcshift"
      ? "T_max 在役实盘（早盘偏移A → 众数桶 → 双桶兜底）"
      : (key === "exp_daily_tmin"
        ? "新赛道 I · 24城每日最低温（夜间 SBL）"
        : (key === "exp_macro_giss" ? "新赛道 II · NASA GISS 全球月度距平" : label));
    const dispVal = m.pnl != null ? m.pnl : m.mtm;
    const pnlCls = dispVal > 0 ? "up" : (dispVal < 0 ? "down" : "muted");
    const valPrefix = m.pnl == null && m.mtm != null ? "浮" : "";
    const badge = m.entries
      ? `<span class="mb-tab-meta mono">${m.entries}笔${dispVal != null ? ` · <span class="${pnlCls}">${valPrefix}${sUsd(dispVal)}</span>` : ""}</span>`
      : `<span class="mb-tab-meta muted">${h(m.waitTxt)}</span>`;
    return `<button type="button" role="tab" class="mb-tab${key===active?" on":""}" data-mb-tab="${h(key)}" aria-selected="${key===active?"true":"false"}" onclick="mbSwitchTab('${h(key)}')">
      <i class="mb-dot${m.dotCls ? " " + m.dotCls : ""}"></i><span>${h(shortName)}</span>${badge}
    </button>`;
  }).join("");
  const paneHtml = allPanes.map(([key, label, fn, id]) =>
    `<div class="mb-pane" id="${h(id)}" data-mb-pane="${h(key)}"${key===active?"":" hidden"}>${safe(fn, label)}</div>`
  ).join("");
  return `<div class="card mb-board" id="mb-board">
    <div class="mb-bar">
      <div class="mb-bar-title">策略数据看板</div>
      <div class="mb-tabs" role="tablist" aria-label="策略车道切换">${tabBtns}</div>
    </div>
    ${paneHtml}
  </div>`;
}


// The three-state comparison is a portfolio reading, not a control: it
// says in money what the bars cost or saved, on the same book the strip at
// the top of the page counts.  It moved out of the live control section
// and onto the main board (user ruling, 2026-08-31) -- it answers "how is
// the account doing", not "may this book go live".  The prose that
// justifies the split folds: it is read once, and it was pushing the four
// numbers it explains below the fold.
// The three live knobs (user ruling, 2026-09-11: top right of the nav, not
// in the page).  They are a CONTROL, not a reading -- the one thing on this
// page that changes what production does next -- and a control belongs
// where it is always reachable rather than five thousand pixels down inside
// the section that explains it.  Same ids as before, because the control
// server's own script paints into them and enables the buttons; only the
// layout moved.
// The knobs, their names, and how each one reads back out of the control
// server's answer.  One table, because the stepper that draws a knob, the
// paint that fills it and the click that moves it all have to agree on
// which field is which -- the cap's "unset means the default" rule used to
// be written out twice.
const LC_KNOBS = {
  // Charter 141 (2026-09-17): four capital dials.  Kelly is the share of full
  // Kelly a basket stakes; the other three are shares of the real account,
  // shown as percentages.  ``decimals`` is how finely a step may land.
  kelly:  {id:"lc-kelly", name:"凯利", path:"/api/kelly-fraction",
    field:"kelly_fraction", spec:s=>s.kelly, decimals:2,
    read:s=>s.kelly.kelly_fraction,
    fmt:v=>Number(v).toFixed(2)},
  exposure: {id:"lc-exposure", name:"总敞口", path:"/api/exposure",
    field:"portfolio_risk_fraction", spec:s=>s.exposure, decimals:2, pct:true,
    read:s=>s.exposure.portfolio_risk_fraction,
    fmt:v=>`${Math.round(Number(v)*100)}%`},
  sizing: {id:"lc-sizing", name:"定注", path:"/api/station-sizing",
    field:"station_day_sizing_fraction", spec:s=>s.station_sizing, decimals:3, pct:true,
    read:s=>s.station_sizing.station_day_sizing_fraction,
    fmt:v=>`${Math.round(Number(v)*1000)/10}%`},
  ceiling: {id:"lc-ceiling", name:"上限", path:"/api/station-ceiling",
    field:"station_day_ceiling_fraction", spec:s=>s.station_ceiling, decimals:3, pct:true,
    read:s=>s.station_ceiling.station_day_ceiling_fraction,
    fmt:v=>`${Math.round(Number(v)*1000)/10}%`},
  // Whole multiples of 5 (operator ruling, 2026-09-16; the server refuses
  // anything else).  A value still off the grid -- 114.29 from before the
  // ruling -- is shown as it is, and its first step lands on the grid.
  budget: {id:"lc-budget", name:"预算", path:"/api/budget", unit:" USDC",
    field:"target_remaining_budget_usdc", spec:s=>s.budget, grid:5,
    read:s=>s.budget.target_remaining_budget_usdc,
    fmt:v=>{const r=Math.round(Number(v)*100)/100;
      return Number.isInteger(r) ? String(r) : r.toFixed(2);}},
  // Active lane per-trade stake & daily budget ceiling knobs.
  obs_vs_fc_shift_a: lcStakeKnob("obs_vs_fc_shift_a", "lc-obs-vs-fc-shift-a", "早盘偏移A单笔"),
  obs_vs_fc_shift_b: lcStakeKnob("obs_vs_fc_shift_b", "lc-obs-vs-fc-shift-b", "双桶兜底单笔"),
  obs_vs_fc_shift_daily: lcDailyCostKnob("obs_vs_fc_shift", "lc-obs-vs-fc-shift-daily", "A/B日上限"),
  seb_edge_stop: lcStakeKnob("seb_edge_stop", "lc-seb-edge-stop", "众数桶单笔"),
  seb_edge_stop_daily: lcDailyCostKnob("seb_edge_stop", "lc-seb-edge-stop-daily", "众数桶日上限"),
  tail_overpriced_no: lcStakeKnob("tail_overpriced_no", "lc-tail-overpriced-no", "证伪NO单笔"),
  tail_overpriced_no_daily: lcDailyCostKnob("tail_overpriced_no", "lc-tail-overpriced-no-daily", "证伪NO日上限"),
};
function lcStakeKnob(lane, id, name){
  return {id, name, path:"/api/lane-stake", body:{lane}, unit:" USDC",
    field:"stake_usdc", spec:s=>(s.lane_stakes||{})[lane]||{bounds:[1,100],step:1}, grid:1,
    read:s=>((s.lane_stakes||{})[lane]||{}).stake_usdc,
    fmt:v=>{const r=Math.round(Number(v)*100)/100;
      return Number.isInteger(r) ? String(r) : r.toFixed(2);}};
}
function lcDailyCostKnob(lane, id, name){
  return {id, name, path:"/api/lane-daily-cost", body:{lane}, unit:" USDC",
    field:"max_daily_cost_usdc", spec:s=>(s.lane_daily_costs||{})[lane]||{bounds:[10,10000],step:10}, grid:10,
    read:s=>((s.lane_daily_costs||{})[lane]||{}).max_daily_cost_usdc,
    fmt:v=>{const r=Math.round(Number(v)*100)/100;
      return Number.isInteger(r) ? String(r) : r.toFixed(2);}};
}
// Where one click takes a knob.  On a grid, a step goes to the grid line
// that far away in its direction, so 114.29 +5 is 115 and −5 is 110, and
// +50 is 160 rather than an off-grid 164.29.
function lcNext(K, cur, delta){
  if(!K.grid){
    const scale = Math.pow(10, K.decimals == null ? 2 : K.decimals);
    return Math.round((cur + delta) * scale) / scale;
  }
  const g = K.grid, units = delta / g;
  const base = delta > 0 ? Math.floor(cur / g + 1e-9) : Math.ceil(cur / g - 1e-9);
  return Math.round((base + units) * g * 100) / 100;
}
function liveControlStrip(){
  // Drawn always, like liveSwitch (2026-10-15): the strip carries the LIVE
  // flag and every lane switch, and the control service paints their states
  // once connected; a dial with no kept value shows "—" until then.
  const L = D.live_readiness || {};
  const b=(knob,delta,text,coarse)=>`<button type="button" disabled
    class="lc-w${coarse?" coarse":""}" data-knob="${knob}" data-delta="${delta}"
    aria-label="${LC_KNOBS[knob].name} ${delta>0?"+":"−"}${Math.abs(delta)}"
    onclick="lcAdjust('${knob}',${delta})">${text}</button>`;
  const knob=(key,title,buttons,label)=>`<span class="navctl-k" data-knob="${key}"
    title="${title}"><span class="navctl-l">${label||LC_KNOBS[key].name}</span>
    <span class="stp">${buttons}</span></span>`;
  const stakes = L.lane_stakes || {};
  const dailyCosts = L.lane_daily_costs || {};
  const stakeKnob=(key,title)=>knob(key, title,
    `${b(key,-5,"−5",true)}${b(key,-1,"−")}<b id="${LC_KNOBS[key].id}">${
      stakes[key]==null?"—":LC_KNOBS[key].fmt(stakes[key])}</b>${
      b(key,1,"+")}${b(key,5,"+5",true)}`, "每笔").replace('class="navctl-l"', 'class="navctl-l lc-l-min"');
  const obsStakeKnob=(key,title,label)=>knob(key, title,
    `${b(key,-1,"−")}<b id="${LC_KNOBS[key].id}" style="cursor:pointer" title="点击直接输入单笔金额" onclick="lcPromptValue('${key}')">${
      stakes[key]==null?"—":LC_KNOBS[key].fmt(stakes[key])}</b>${
      b(key,1,"+")}`, label||"单笔").replace('class="navctl-l"', label ? 'class="navctl-l"' : 'class="navctl-l lc-l-min"');
  const dailyCostKnob=(lane,key,title)=>knob(key, title,
    `${b(key,-10,"−")}<b id="${LC_KNOBS[key].id}" style="cursor:pointer" title="点击直接输入日预算上限（10 USDC 步进）" onclick="lcPromptValue('${key}')">${
      dailyCosts[lane]==null?"—":LC_KNOBS[key].fmt(dailyCosts[lane])}</b>${
      b(key,10,"+")}`, "日限");
  // One group per strategy, its name first and then its own switch and
  // dials (user ruling 2026-10-04 「重新布局，分别按照策略+按钮的形式」).
  const group=(title,lane,body)=>`<span class="navctl-g" role="group" aria-label="${title}">
    <span class="navctl-gh">${title}${lane?`<small class="lc-lane-st" data-lc-lane-stages="${lane}"></small>`:""}</span><span class="navctl-gb">${body}</span></span>`;
  // 2026-12-01 (user「前端顶部增加开关和单笔金额调整」「实况偏移线最多2u每单」):
  return `<div class="navctl" id="lc-strip" data-lc="down" role="group"
    aria-label="实盘旋钮">
    <span class="navctl-s" id="lc-status"
      title="控制服务未连接——launchd 常驻 com.weather.live_control；重启请走：bash scripts/restart_resident.sh &quot;理由&quot; --who <会话名>"
      ><i></i><span id="lc-status-t">控制服务未连接</span></span>
    ${liveSwitch()}
    ${group("偏移/辅助线 · 众数桶车道", "", laneSwitch("obs_vs_fc_shift") + obsStakeKnob("obs_vs_fc_shift_a", "早盘偏移A（P_seb 单桶）平注金额上限（下限锁死 1 USDC；点击数字可直接输入）", "早盘A") + obsStakeKnob("obs_vs_fc_shift_b", "双桶兜底车道（纯P1双桶补位）单笔金额上限（下限锁死 2 USDC，硬封顶 ≥ 4.5/5.5 USDC 且随单笔放大；点击数字可直接输入）", "双桶兜底") + dailyCostKnob("obs_vs_fc_shift", "obs_vs_fc_shift_daily", "偏移/辅助线（早盘A+双桶兜底）日预算上限（每次 ±10 USDC；点击数字可直接输入最高值）") + `<span class="navctl-l lc-l-min" style="margin-left:4px;padding-left:6px;border-left:1px solid var(--line,rgba(148,163,184,.3));font-weight:600">众数桶</span>` + laneSwitch("seb_edge_stop") + obsStakeKnob("seb_edge_stop", "众数桶车道（纯P1单/双桶+止损）平注单笔金额（下限锁死 3 USDC，卖一上限随策略配置同步；点击数字可直接输入）") + dailyCostKnob("seb_edge_stop", "seb_edge_stop_daily", "众数桶车道日预算上限（每次 ±10 USDC；点击数字可直接输入最高值）"))}
    ${group("双模证伪 NO", "", laneSwitch("tail_overpriced_no") + obsStakeKnob("tail_overpriced_no", "双模证伪 NO 线单腿上限预算（1/4 凯利 bankroll=100U，下限 2.5U，单腿硬顶由此按钮控制，默认 6U；点击数字可直接输入）") + dailyCostKnob("tail_overpriced_no", "tail_overpriced_no_daily", "双模证伪 NO 线日预算上限（每次 ±10 USDC；点击数字可直接输入最高值）"))}
    ${group("0.999 回收", "", laneSwitch("certain_win_recycle"))}
  </div>`;
}
// Charter 229 (user rulings 2026-09-26 「篮子策略单独在前端加开关」「秤砣线也
// 是单独加开关」「停同心线」): one switch per lane that opens positions, beside
// that lane's own dials, written through POST /api/lane.  What each reaches
// -- the stages it opens on -- is painted from the control server's answer
// (``opening_stages``, read where each rule lives), never written here.
const LC_LANES = {
  obs_vs_fc_shift: {name:"偏移/辅助线（早盘A / 双桶兜底）",
    on:"实盘举旗时，同轮顺序 早盘偏移A → 众数桶车道 → 双桶兜底车道：早盘偏移A（37 °C 站 P_seb 单桶偏移）最先入场；双桶兜底车道（49 站纯 P1 纠缠双桶）遇活跃众数桶车道自动让行",
    off:"整条车道跳过：不评估、不发新单；已买到的腿照常持有到结算"},
  seb_edge_stop: {name:"众数桶车道（纯P1单/双桶+止损）",
    on:"实盘举旗时，纯 P1 归一化香农熵刹车 P_exec = max(0, P1 − cH·H̃(P1))，1B 0参贝叶斯乘积占优门（未过自然降级2B），dedup_mode=none 零 OBS 拦截，执行众数桶·1B / 2B 与 p1_bid_net 现值止损",
    off:"整条车道跳过：不评估、不发新单"},
  tail_overpriced_no: {name:"双模证伪 NO 线",
    on:"实盘举旗时（方案W2 · 5单金丝雀硬锁），排在 YES 车道后且站日绝对互补让行：对 max(P1,P_seb,π_Bayes)≤f_K（凯利≥28%自然控价）、非盘口热门、非开口尾桶且满足热力学棘轮（冷侧τ≥0.25；暖侧τ≥0.50或物理锁顶/回落≥1σ）的虚高桶 FOK 买入 NO（4.0U平注/4.50U硬顶，NO≤0.85），锁胜后 0.999 回收",
    off:"整条车道跳过：不评估、不发新单"},
  certain_win_recycle: {name:"0.999 回收",
    on:"对持有的 YES/NO 腿，在交易所允许 0.999 刻度时挂回收卖单；低于 0.999 的旧单（0.99、0.998）先确认撤销及成交（宪章 264）",
    off:"停止新增回收卖单；已在交易所的卖单仍须按订单页核对"},
};
function _lcLaneLiveOnText(key){
  if(key === "obs_vs_fc_shift"){
    const S = ((typeof D !== "undefined" && D && D.obs_vs_fc_shift_lane && D.obs_vs_fc_shift_lane.settings) || {});
    if(Object.keys(S).length){
      const s4 = (S.max_upper_tail_prob_b != null || S.forbid_cold_underdog_b)
        ? `（上尾≤${S.max_upper_tail_prob_b != null ? (Number(S.max_upper_tail_prob_b) * 100).toFixed(0) + "%" : "—"}${S.forbid_cold_underdog_b ? "+禁冷腿倒挂" : ""}）`
        : "";
      const bProbTxt = S.use_pure_p1_b ? "纯P1" : "P_seb";
      const kATxt = S.min_kelly_f_a != null ? `凯利≥${(Number(S.min_kelly_f_a) * 100).toFixed(0)}%` : `边际≥${((S.min_net_edge_a ?? 0.09) * 100).toFixed(0)}%+`;
      const kBTxt = S.min_kelly_f_b != null ? `凯利≥${(Number(S.min_kelly_f_b) * 100).toFixed(0)}%+` : "";
      const dedupTxt = S.dedup_mode === "decouple_a_yield_b" ? "早盘A→众数桶→双桶兜底让行" : (S.dedup_mode || "—");
      const tauPosL = S.min_tau_pos_a ?? 0.35;
      const tauNegL = S.min_tau_neg_a ?? tauPosL;
      const tauMaxL = S.max_tau_a ?? 0.50;
      const tauSpanL = Number(tauPosL) === Number(tauNegL)
        ? `τ∈[${tauPosL},${tauMaxL})`
        : `热τ∈[${tauPosL},${tauMaxL})/冷τ∈[${tauNegL},${tauMaxL})`;
      const varTxtA = S.enable_p0_variance_precision_ratio_a ? (S.p0_variance_cap_at_bucket_width_a ? "、0参桶宽封顶方差比I-1b" : "、0参方差精度比I-1a") : "";
      const cushTxtA = (S.cold_upper_cushion_sigma_k_a != null && Number(S.cold_upper_cushion_sigma_k_a) > 0) ? `、冷上界≥${Number(S.cold_upper_cushion_sigma_k_a)}σ` : "";
      const openTxtA = S.forbid_open_tail_bucket_a ? "、禁开口桶" : "";
      const min5TxtA = S.taker_require_min_order_shares_a === false ? "、吃单免5股" : "、原生≥5股可回收";
      const subBTxt = S.enable_sub_lane_b === false
        ? "；双桶兜底车道已关停"
        : `；双桶兜底车道（49站 ${bProbTxt}）τ≥${S.min_tau_b ?? 0.45} 双桶≤${S.afternoon_max_pair_cost ?? 0.86}、${kBTxt}EV≥+${((S.min_seb_pair_edge_b ?? 0.04) * 100).toFixed(0)}%${s4}`;
      const unitsAL = Array.isArray(S.allowed_units_a) ? S.allowed_units_a.map(u => String(u).trim().toUpperCase()) : ["C"];
      const scopeAL = (!unitsAL.length || (unitsAL.includes("C") && unitsAL.includes("F"))) ? "全49站" : (unitsAL.length === 1 && unitsAL[0] === "C" ? "37°C站" : `°${unitsAL.join("/°")}站`);
      return `实盘举旗时，诚实平注：早盘偏移A（${scopeAL} P_seb）${tauSpanL}${varTxtA}${cushTxtA}${openTxtA}${min5TxtA}、${kATxt}、卖一 ${S.min_ask_a ?? 0.01}–${S.max_ask_a ?? 0.76}${subBTxt}；编排：${dedupTxt}`;
    }
  }
  if(key === "seb_edge_stop"){
    const HS = ((typeof D !== "undefined" && D && D.seb_edge_stop_lane && D.seb_edge_stop_lane.settings) || {});
    if(Object.keys(HS).length){
      const disK = HS.disagree_penalty_k != null ? Number(HS.disagree_penalty_k) : 0.0;
      const bMode = String(HS.brake_mode || "p1_entropy_brake").toLowerCase();
      const bTxt = bMode === "p1_entropy_brake"
        ? `纯P1熵刹车 P_exec=max(0, P1−${HS.brake_entropy_c ?? 0.055}·H̃(P1))`
        : (bMode === "lcb_var_brake"
          ? `Brake_LCB_VAR06（λ=${HS.brake_lcb_lambda ?? 0.75}, c0=${HS.brake_var_c0 ?? 0.06}, c1=${HS.brake_center_c1 ?? 0.02}）`
          : `P_exec=max(0, P1−${disK}·|P1−P_seb|)`);
      const h2pTxt = (HS.max_entry_hours_to_peak != null && Number(HS.max_entry_hours_to_peak) > 0)
        ? ` & h2p≤${HS.max_entry_hours_to_peak}h`
        : "（无时钟硬限）";
      const stopTxt = HS.enable_stop_loss === false ? "关" : `开(${HS.stop_policy || "p1_bid_net"})`;
      const bayesDomTxt = HS.require_bayes_product_dominance_1b ? " + 1B乘积占优门" : "";
      const invTxt = HS.mode_inversion_1b_veto_to_2b
        ? (HS.mode_inversion_1b_bayes_kelly_bypass ? " + 1B倒挂否决(π_Bayes≥1−f_K不跌直通)" : " + 1B倒挂否决")
        : "";
      const v2bTxt = HS.enable_zero_magic_2b_v_bracket ? "(B5a零魔数V型括号)" : "";
      return `实盘举旗时，诚实平注，${bTxt}（dedup=${HS.dedup_mode || "none"} 零OBS拦截），τ≥${HS.min_entry_tau ?? 0.30}${h2pTxt} 执行众数桶·1B${HS.enable_2b_cover ? `+2B${v2bTxt}` : ""}，唯一连续方程 凯利≥${((HS.steady_min_kelly_f ?? 0.28) * 100).toFixed(0)}% + 跌刀k=${HS.falling_knife_low_px_k ?? 0.35}·(1−ask)${bayesDomTxt}${invTxt}；止损${stopTxt}（≤${HS.max_entries_per_station_day ?? 2}轮）`;
    }
  }
  if(key === "tail_overpriced_no"){
    const NS = ((typeof D !== "undefined" && D && D.tail_overpriced_no_lane && D.tail_overpriced_no_lane.settings) || {});
    if(Object.keys(NS).length){
      const fk = Number(NS.steady_min_kelly_f ?? 0.28);
      const km = Number(NS.max_yes_prob_kelly_mult ?? 1.0);
      const pCap = +(fk * km).toFixed(2);
      const wg = String(NS.warm_side_guard || "cold_or_tau50");
      const wgTxt = wg === "cold_or_locked" ? "暖侧须物理锁顶/回落≥1σ" : (wg === "cold_or_tau50" ? "暖侧τ≥0.50或物理锁顶" : "全侧开放");
      const capTxt = Number(NS.max_live_filled_orders_cap || 0) > 0 ? ` · ${NS.max_live_filled_orders_cap}单硬锁` : "";
      return `实盘举旗时（${NS.rule || "W2"}${capTxt}），YES后站日互补让行：max(P1,P_seb,π_Bayes)≤${pCap}、凯利≥${(fk * 100).toFixed(0)}%、冷侧τ≥${NS.min_entry_tau ?? 0.25}/${wgTxt}，${NS.stake_usdc ?? 4.0}U平注/${NS.max_leg_notional_usdc ?? 4.5}U顶（NO≤${NS.max_no_ask ?? 0.85}），锁胜0.999回收`;
    }
  }
  return (LC_LANES[key] && LC_LANES[key].on) || "";
}
// Drawn disabled from the page snapshot, like every control here: only the
// server's answer enables a switch, and ``lcPaintLanes`` repaints it from
// that answer, never from the click.
function laneSwitch(key){
  const L = D.live_readiness || {}, spec = LC_LANES[key];
  const on = !!((L.strategy_lanes||{})[key]);
  // The lane's name and stages are its group's heading (liveControlStrip).
  return `<span class="navctl-k navctl-lane" data-lc-lane-box="${key}"
    title="${h(spec.name)}车道开关（开：${h(_lcLaneLiveOnText(key))}；关：${h(spec.off)}）· 每次改动写 data/live_control_audit.jsonl"
    ><span class="navctl-l lc-l-min">开关</span><button type="button"
      class="lc-sw lc-lane" role="switch" data-lc-lane="${key}"
      aria-checked="${on}" aria-label="${spec.name}车道开关" disabled
      onclick="lcLane(this)"></button></span>`;
}

function liveReadiness(){
  const L = D.live_readiness || {};
  if(!L.available) return "";
  const allow = new Set(L.station_allowlist||[]);
  const barred = new Set(L.station_exclusions||[]);
  const waived = new Set(L.station_probation_waivers||[]);
  const heldSet = new Set(L.station_probation_holds||[]);
  // Probation of either kind gets the hourglass: a station kept out because
  // its settlement count has not got there yet reads the same to a trader as
  // one the operator is holding, and the row's switches say which it is.
  const waiting = new Set(L.station_probation||[]);
  const autoBar = new Set(L.auto_barred||[]);
  // Three states, not two: on the allowlist, merely unselected, or barred.
  // An unselected station can still be added; a barred one is refused by
  // the control server, so it must not read as simply "not chosen".
  //
  // And each of the three is now a switch rather than a reading.  The bar
  // was editable only by hand in JSON until 2026-09-02 -- which is why it
  // moved four times in one day through a text editor and why one of those
  // days is recorded in the file as a same-day round trip -- while probation
  // had no control at all: an operator who wanted a station recorded but not
  // traded had the bar as the only tool, and the bar is a verdict.
  const EDGE = 'style="border-left:1px solid var(--line)"';
  // The station's lanes, each its own money (user ruling 2026-10-05), and
  // where the station sits on the globe; the fleet completeness card stays.
  // Lanes in the order they matter now: the two that trade, then the
  // closed ones whose history is still on the book; any other lane the book
  // names is appended under its own id.
  const lpct = v => v==null ? "—" : (v>=0?"+":"")+(100*v).toFixed(1)+"%";
  const lsign = v => v==null ? "" : (v>=0?"up":"down");
  // Per-station live stats: obs_vs_fc_shift_lane.by_station + seb_edge_stop_lane.by_station,
  // plus P0/P_seb/P1 same-frame LS (from stage_hit_rate_daily) and P1 centre bias/MAE (from model_accuracy_trend).
  const OBS = D.obs_vs_fc_shift_lane || {};
  const OBS_ST = OBS.by_station || {};
  const OBS_E = OBS.evaluations || {};
  const HYB = D.seb_edge_stop_lane || {};
  const HYB_ST = HYB.by_station || {};
  const HYB_E = HYB.evaluations || {};
  const TREND = D.model_accuracy_trend || {};
  const TLS = TREND.landing_stations || {};
  const CLV_STAGES = Object.fromEntries(((D.center_landing_version || {}).stages || []).map(s => [s.stage, s.stations || {}]));
  const p0CalTbl = (TLS.P0 && Array.isArray(TLS.P0.rows) && TLS.P0.rows.length) ? TLS.P0 : (CLV_STAGES.P0 || {});
  const p1CalTbl = (TLS.P1 && Array.isArray(TLS.P1.rows) && TLS.P1.rows.length) ? TLS.P1 : (CLV_STAGES.P1 || {});
  const p1CalBySt = Object.fromEntries((p1CalTbl.rows || []).map(r => [r.station, r]));
  const calWindowLabel = (TLS.P0 && Array.isArray(TLS.P0.rows) && TLS.P0.rows.length && TREND.days)
    ? `近 ${TREND.days} 天` : "本版";
  // Stage hit-rate + strictly paired same-frame LogScore (P0 / P_seb / P1 at SEB thermal tau<=target_tau, windowed over d3 / d7 / d15).
  const SHR = D.stage_hit_rate_daily || {};
  const shrEditions = (SHR && typeof SHR.editions === "object" && SHR.editions) ? SHR.editions : null;
  const shrWinOrder = Array.isArray(SHR.window_order) && SHR.window_order.length ? SHR.window_order : ["d3", "d7", "d15"];
  let shrSavedEdition = null;
  try{ shrSavedEdition = localStorage.getItem("shr-window-days"); }catch(e){}
  const shrDefaultEdKey = (SHR.default_edition && shrEditions && shrEditions[SHR.default_edition])
    ? SHR.default_edition : (shrEditions && shrEditions.d15 ? "d15" : shrWinOrder[shrWinOrder.length - 1]);
  const shrEditionKey = shrEditions
    ? ((shrSavedEdition && shrEditions[shrSavedEdition]) ? shrSavedEdition : shrDefaultEdKey)
    : "d15";
  const shrActiveEd = (shrEditions && shrEditions[shrEditionKey]) ? shrEditions[shrEditionKey] : null;
  const shrWinShort = shrActiveEd && shrActiveEd.label ? shrActiveEd.label : "";
  const shrSlots = Array.isArray(shrActiveEd ? shrActiveEd.slots : SHR.slots) ? (shrActiveEd ? shrActiveEd.slots : SHR.slots) : [];
  let shrSavedSlot = null;
  try{ shrSavedSlot = localStorage.getItem("shr-slot"); }catch(e){}
  const shrSlot = shrSlots.find(s => s.key === shrSavedSlot)
    || shrSlots.find(s => s.key === (SHR.default_slot || "tau_050"))
    || shrSlots[0] || null;
  const shrBySt = Object.fromEntries(((shrSlot && shrSlot.stations) || []).map(r => [r.station, r]));
  const shrStDaily = (shrSlot && shrSlot.station_daily) || {};
  const shrFleetDaily = Array.isArray(shrSlot && shrSlot.daily) ? shrSlot.daily : [];
  const shrBaseEd = shrEditions ? (shrEditions.d15 || shrEditions[shrWinOrder[shrWinOrder.length - 1]] || null) : null;
  const shrBaseSlot = (shrBaseEd && shrSlot) ? ((shrBaseEd.slots || []).find(s => s.key === shrSlot.key) || null) : null;
  const shrBaseBySt = Object.fromEntries(((shrBaseSlot && shrBaseSlot.stations) || []).map(r => [r.station, r]));
  const shrBaseStDaily = (shrBaseSlot && shrBaseSlot.station_daily) || shrStDaily;
  const shrBaseSummary = (shrBaseSlot && shrBaseSlot.summary) || null;
  const shrD3Slot = (shrEditions && shrEditions.d3 && shrSlot)
    ? ((shrEditions.d3.slots || []).find(s => s.key === shrSlot.key) || null) : null;
  const shrD3BySt = Object.fromEntries(((shrD3Slot && shrD3Slot.stations) || []).map(r => [r.station, r]));
  const shrActiveWinDays = Number((shrActiveEd && shrActiveEd.window_days) || (shrEditionKey === "d7" ? 7 : (shrEditionKey === "d15" ? 15 : 3)));
  const shrAllDates = (shrBaseSlot && Array.isArray(shrBaseSlot.dates) && shrBaseSlot.dates.length)
    ? shrBaseSlot.dates : ((shrSlot && Array.isArray(shrSlot.dates)) ? shrSlot.dates : []);
  const shrMaxSettledDate = shrAllDates.length ? shrAllDates[shrAllDates.length - 1] : null;
  const shrShiftIsoDate = (iso, deltaDays) => {
    if(!iso) return null;
    const ms = Date.parse(iso + "T00:00:00Z");
    if(!Number.isFinite(ms)) return null;
    return new Date(ms + deltaDays * 86400000).toISOString().slice(0, 10);
  };
  const shrOrderMinDate = shrMaxSettledDate ? shrShiftIsoDate(shrMaxSettledDate, -(shrActiveWinDays - 1)) : null;
  const shrOrderD3MinDate = shrMaxSettledDate ? shrShiftIsoDate(shrMaxSettledDate, -2) : null;
  const shrSlotLabel = shrSlot ? shrSlot.label : "正午 τ=0.50";
  const shrShortLabel = shrSlot ? (shrSlot.short || shrSlot.label) : "τ=0.50";
  const shrFloor = 1e-3; // charter 224 probability floor
  const _calcLsFromStDaily = stDailyMap => {
    const bySt = {};
    let fN = 0, f0 = 0, fs = 0, f1 = 0;
    Object.entries(stDailyMap || {}).forEach(([sid, rows]) => {
      if(!Array.isArray(rows) || !rows.length) return;
      let n = 0, s0 = 0, ss = 0, s1 = 0;
      rows.forEach(t => {
        const p0 = Number(t[4]), ps = Number(t[5]), p1 = Number(t[6]);
        if(!Number.isFinite(p0) || !Number.isFinite(ps) || !Number.isFinite(p1)) return;
        s0 += -Math.log(Math.max(p0, shrFloor));
        ss += -Math.log(Math.max(ps, shrFloor));
        s1 += -Math.log(Math.max(p1, shrFloor));
        n += 1;
      });
      if(!n) return;
      bySt[sid] = {n, p0_ls: s0/n, pseb_ls: ss/n, p1_ls: s1/n};
      fN += n; f0 += s0; fs += ss; f1 += s1;
    });
    return {bySt, fleet: fN > 0 ? {n: fN, p0_ls: f0/fN, pseb_ls: fs/fN, p1_ls: f1/fN} : null};
  };
  const _curLsPack = _calcLsFromStDaily(shrStDaily);
  const _baseLsPack = shrBaseStDaily === shrStDaily ? _curLsPack : _calcLsFromStDaily(shrBaseStDaily);
  const _d3LsPack = (shrD3Slot && shrD3Slot.station_daily) ? _calcLsFromStDaily(shrD3Slot.station_daily) : _curLsPack;
  const shrLsBySt = _curLsPack.bySt;
  const shrLsFleet = _curLsPack.fleet;
  const _p1LsVals = Object.values(shrLsBySt).filter(x => x.n >= 3).map(x => x.p1_ls).sort((a, b) => a - b);
  const p1LsMedian = _p1LsVals.length ? _p1LsVals[Math.floor(_p1LsVals.length / 2)] : null;
  const _p1MaeVals = Object.values(shrBySt)
    .filter(r => r && r.p1_mae_c != null && Number(r.n || 0) >= 3 && Number.isFinite(Number(r.p1_mae_c)))
    .map(r => Number(r.p1_mae_c))
    .sort((a, b) => a - b);
  const p1MaeMedian = _p1MaeVals.length ? _p1MaeVals[Math.floor(_p1MaeVals.length / 2)] : null;
  // Anomaly thresholds (calibrated against 15d ~12-day baseline; scaled by sample-size SE on shorter 3d/7d windows
  // so small-n sampling noise doesn't flood the board while genuine multi-day or severe single-day outliers still pop).
  const ANOM = {
    hitDrop: 0.15,     // downstream mode hit rate drops > 15pp vs upstream (n >= 8; avoids 1-day flip noise)
    hitMinN: 8,
    hitR3Drop: 0.25,   // recent 3d hit rate drops >= 25pp vs window avg
    lsRegress: 0.05,   // 15d baseline: downstream NLL worsens > +0.05 nats vs upstream (scaled up on smaller n)
    lsTailGap: 0.35,   // 15d baseline: P1 NLL exceeds fleet median by > +0.35 nats (scaled up on smaller n)
    biasAbsC: 0.30,    // 15d baseline: |truth - P1 mean| >= 0.30°C (scaled by sqrt(12/n), capped 0.65°C)
    maeC: 0.80,        // floor for P1 MAE anomaly (adapts to same-tau fleet median + 0.30 * sqrt(12/n), capped 1.05°C)
    ordMeanC: 1.00,    // |mean(order - truth)| >= 1.00°C (>= 5 legs)
    ordVarC2: 1.80,    // var(order - truth) >= 1.80°C² (>= 5 legs; fleet avg ~1.22)
    ordMinN: 5,        // require >= 5 settled legs before flagging order-offset metrics
    spreadWarnC: 0.90, // amber cue: elevated multi-model spread
    spreadC: 1.50,     // red cue: extreme multi-model spread (informational, not counted as model bug)
    sigFutMinC: 1.35,  // minimum absolute sigma_fut_c (°C) before flagging entropy/width inversion
    sigFutRatioWarn: 1.10, // amber cue: unlocked Stage-A sigma_fut exceeds conditional P0 SD by >= 10%
    sigFutRatioBad: 1.35,  // red flag: unlocked Stage-A sigma_fut >= 1.35°C & >= 1.35x P0 SD (entropy inversion)
  };
  const anomLsRegress = n => Math.min(0.25, Math.max(ANOM.lsRegress, ANOM.lsRegress * Math.pow(12 / Math.max(Number(n) || 1, 1), 1.15)));
  const anomLsTailGap = n => Math.min(0.60, Math.max(ANOM.lsTailGap, ANOM.lsTailGap * Math.sqrt(12 / Math.max(Number(n) || 1, 1))));
  const anomBiasAbsC = n => Math.min(0.65, Math.max(ANOM.biasAbsC, ANOM.biasAbsC * Math.sqrt(12 / Math.max(Number(n) || 1, 1))));
  const anomMaeC = n => Math.min(1.05, Math.max(ANOM.maeC, (p1MaeMedian != null ? p1MaeMedian : 0.55) + 0.30 * Math.sqrt(12 / Math.max(Number(n) || 1, 1))));
  const isP1RegressBad = (lsRow, regTh, tailTh) => {
    const d1 = lsRow.p1_ls - lsRow.pseb_ls;
    if(!(d1 > regTh)) return false;
    // Benign star-station shrinkage: P1 still beats fleet median and isn't worse than P0.
    if(p1LsMedian != null && lsRow.p1_ls <= p1LsMedian && lsRow.p1_ls <= lsRow.p0_ls) return false;
    // Benign Stage-B rescue pullback (e.g. bad P0 rescued by P_seb, P1 blends):
    // suppress when P1 still beats P0 by >= regTh, keeps >= 50% of P_seb's gain over P0, and isn't tail-high.
    const gainPseb = lsRow.p0_ls - lsRow.pseb_ls;
    const gainP1 = lsRow.p0_ls - lsRow.p1_ls;
    const tailOk = p1LsMedian == null || tailTh == null || (lsRow.p1_ls - p1LsMedian <= tailTh);
    if(gainPseb > 0 && gainP1 >= regTh && gainP1 >= 0.5 * gainPseb && tailOk) return false;
    return true;
  };
  const _winRefN = shrEditionKey === "d3" ? 3 : (shrEditionKey === "d7" ? 7 : 12);
  const _winLsReg = anomLsRegress(_winRefN);
  const _winLsTail = anomLsTailGap(_winRefN);
  const _winBiasTh = anomBiasAbsC(_winRefN);
  const _winMaeTh = anomMaeC(_winRefN);
  let anomOnlyOn = false;
  let barRecOnlyOn = false;
  try{
    anomOnlyOn = localStorage.getItem("lc-anom-only") === "1";
    barRecOnlyOn = localStorage.getItem("lc-barrec-only") === "1";
  }catch(e){}
  const shrPct1 = v => v == null || !Number.isFinite(Number(v)) ? "—" : (100 * Number(v)).toFixed(1) + "%";
  // Recent-3-day hit-rate delta: vs current window overall on d7/d15 (>=4 days), or vs 15d baseline when viewing d3.
  const shrRecent3OfStation = (stId, stageIdx, overallHit) => {
    const tuples = shrStDaily[stId];
    if(Array.isArray(tuples) && tuples.length >= 4 && overallHit != null){
      const last3 = tuples.slice(-3);
      const hits3 = last3.reduce((s, t) => s + Number(t[stageIdx] || 0), 0);
      const rate3 = hits3 / last3.length;
      return {rate3, hits3, n3: last3.length, delta: rate3 - Number(overallHit), baseLabel: shrWinShort ? `近${shrWinShort}` : "累计"};
    }
    const baseTuples = shrBaseStDaily[stId];
    if(Array.isArray(baseTuples) && baseTuples.length >= 4){
      const last3 = baseTuples.slice(-3);
      const hits3 = last3.reduce((s, t) => s + Number(t[stageIdx] || 0), 0);
      const rate3 = hits3 / last3.length;
      const baseRate = baseTuples.reduce((s, t) => s + Number(t[stageIdx] || 0), 0) / baseTuples.length;
      return {rate3, hits3, n3: last3.length, delta: rate3 - baseRate, baseLabel: `近15天(${baseTuples.length}日)`};
    }
    return null;
  };
  const shrRecent3OfFleet = (stageKey, overallHit) => {
    if(overallHit == null) return null;
    if(shrEditionKey === "d3"){
      if(shrBaseSummary && shrBaseSummary[stageKey + "_hit"] != null){
        const n3 = Number((shrSlot && shrSlot.summary && shrSlot.summary.station_days) || 0);
        const nBase = Number(shrBaseSummary.station_days || 0);
        if(n3 > 0 && nBase > n3){
          const rate3 = Number(overallHit);
          return {rate3, hits3: Math.round(rate3 * n3), n3, delta: rate3 - Number(shrBaseSummary[stageKey + "_hit"]), baseLabel: "近15天"};
        }
      }
      return null;
    }
    if(shrD3Slot && shrD3Slot.summary && shrD3Slot.summary[stageKey + "_hit"] != null){
      const n3 = Number(shrD3Slot.summary.station_days || 0);
      const rate3 = Number(shrD3Slot.summary[stageKey + "_hit"]);
      if(n3 > 0){
        return {rate3, hits3: Math.round(rate3 * n3), n3, delta: rate3 - Number(overallHit), baseLabel: shrWinShort ? `近${shrWinShort}` : "累计"};
      }
    }
    if(shrFleetDaily.length < 4) return null;
    const last3 = shrFleetDaily.slice(-3);
    let n3 = 0, h3 = 0;
    last3.forEach(r => {
      const n = Number(r.n || 0);
      if(n > 0 && r[stageKey + "_hit"] != null){ n3 += n; h3 += Number(r[stageKey + "_hit"]) * n; }
    });
    if(!n3) return null;
    const rate3 = h3 / n3;
    return {rate3, hits3: Math.round(h3), n3, delta: rate3 - Number(overallHit), baseLabel: "累计"};
  };
  const shrDeltaBadge = r3 => {
    if(!r3 || !Number.isFinite(r3.delta)) return "";
    const pts = 100 * r3.delta;
    if(Math.abs(pts) < 1) return "";
    if(pts <= -100 * ANOM.hitR3Drop) return ` <span class="lc-bad-txt" style="font-size:10px">↓${Math.round(pts)}</span>`;
    return ` <span class="muted" style="font-size:10px">${pts > 0 ? "↑+" : "↓"}${Math.round(pts)}</span>`;
  };
  // Compact continuous-metric trend arrow (for LS, P1 bias/MAE, order offset/variance, spread, sigma_fut).
  const metricDeltaBadge = (delta, opts = {}) => {
    if(delta == null || !Number.isFinite(Number(delta))) return "";
    const d = Number(delta);
    const minAbs = opts.minAbs != null ? opts.minAbs : 0.04;
    if(Math.abs(d) < minAbs) return "";
    const digits = opts.digits != null ? opts.digits : 2;
    const isBad = typeof opts.badIf === "function" ? Boolean(opts.badIf(d)) : false;
    const txt = d > 0 ? `↑+${d.toFixed(digits)}` : `↓${d.toFixed(digits)}`;
    return ` <span class="${isBad ? "lc-bad-txt" : "muted"}" style="font-size:10px">${txt}</span>`;
  };
  const shrCompareRecent3Metric = (stId, fieldKey, isFleet = false) => {
    const r3Row = isFleet ? (shrD3Slot && shrD3Slot.summary) : shrD3BySt[stId];
    const curRow = isFleet ? (shrSlot && shrSlot.summary) : shrBySt[stId];
    const baseRow = isFleet ? shrBaseSummary : shrBaseBySt[stId];
    if(!r3Row || r3Row[fieldKey] == null) return null;
    const v3 = Number(r3Row[fieldKey]);
    const n3 = Number(isFleet ? (r3Row.station_days || 0) : (r3Row.n || 0));
    const refRow = shrEditionKey === "d3" ? baseRow : curRow;
    const refN = refRow ? Number(isFleet ? (refRow.station_days || 0) : (refRow.n || 0)) : 0;
    if(!refRow || refRow[fieldKey] == null || refN <= n3) return null;
    const vRef = Number(refRow[fieldKey]);
    if(!Number.isFinite(v3) || !Number.isFinite(vRef)) return null;
    return {
      v3, vRef, delta: v3 - vRef,
      baseLabel: shrEditionKey === "d3" ? `近15天(${refN}${isFleet ? "站日" : "日"})` : (shrWinShort ? `近${shrWinShort}` : "当前窗"),
    };
  };
  const shrHitCell = (row, stId, stageKey, stageTitle, clickable, r3Override) => {
    if(!row || row[stageKey + "_hit"] == null) return ['class="mono muted" data-sort=""', "—"];
    const v = Number(row[stageKey + "_hit"]);
    const hits = row[stageKey + "_hits"];
    const n = Number(row.n || 0);
    const prob = row[stageKey + "_prob"];
    const stageIdx = stageKey === "p0" ? 1 : (stageKey === "pseb" ? 2 : 3);
    const r3 = r3Override !== undefined ? r3Override : (stId ? shrRecent3OfStation(stId, stageIdx, v) : null);
    const prevKey = stageKey === "pseb" ? "p0" : (stageKey === "p1" ? "pseb" : null);
    const prevV = (prevKey && row[prevKey + "_hit"] != null) ? Number(row[prevKey + "_hit"]) : null;
    const dropVsPrev = (prevV != null && n >= ANOM.hitMinN && v < prevV - ANOM.hitDrop) ? (v - prevV) : null;
    const r3Tip = r3
      ? ` · 近3天 ${shrPct1(r3.rate3)}（${r3.hits3}/${r3.n3}，较${r3.baseLabel || "累计"} ${r3.delta >= 0 ? "+" : ""}${(100 * r3.delta).toFixed(1)} 点）`
      : "";
    const probTxt = prob != null ? ` · 真值均概 ${shrPct1(prob)}` : "";
    const regTxt = dropVsPrev != null ? ` · ⚠ 较${prevKey === "p0" ? "P0" : "P_seb"}跌 ${(100 * Math.abs(dropVsPrev)).toFixed(1)} 点` : "";
    const sub = (hits != null && n) ? `${hits}/${n}` : (n ? `${n}日` : "");
    const tip = `${stageTitle}（${shrSlotLabel}）：${shrPct1(v)}${sub ? `（${sub}）` : ""}${regTxt}${r3Tip}${probTxt}${clickable ? " · 点击跳看下方该站单站曲线" : ""}`;
    const body = clickable
      ? `<button type="button" class="shr-st-pick${dropVsPrev != null ? " lc-bad-txt" : ""}" onclick="shrJumpToStation('${h(stId)}')" title="${h(tip)}">${dropVsPrev != null ? `<b>${shrPct1(v)}</b>` : shrPct1(v)}</button>`
      : `${dropVsPrev != null ? `<b>${shrPct1(v)}</b>` : shrPct1(v)}`;
    const cellCls = dropVsPrev != null ? " lc-bad" : "";
    return [`class="mono${cellCls}" data-sort="${v.toFixed(4)}" title="${h(tip)}"`,
      `${body}${shrDeltaBadge(r3)}${sub ? `<br><span class="muted" style="font-size:10px">${sub}</span>` : ""}`];
  };
  const shrLsCell = (lsRow, stageKey, stageTitle, isFleet = false, stId = "") => {
    if(!lsRow || lsRow[stageKey + "_ls"] == null) return ['class="mono muted" data-sort=""', "—"];
    const v = Number(lsRow[stageKey + "_ls"]);
    const n = Number(lsRow.n || 0);
    const prevKey = stageKey === "pseb" ? "p0" : (stageKey === "p1" ? "pseb" : null);
    const prevV = (prevKey && lsRow[prevKey + "_ls"] != null) ? Number(lsRow[prevKey + "_ls"]) : null;
    const regTh = anomLsRegress(n);
    const tailTh = anomLsTailGap(n);
    const reg = (!isFleet && prevV != null && n >= 3 && (
      stageKey === "p1" ? isP1RegressBad(lsRow, regTh, tailTh) : (v - prevV > regTh)
    )) ? (v - prevV) : null;
    const tailGap = (!isFleet && stageKey === "p1" && n >= 3 && p1LsMedian != null && v - p1LsMedian > tailTh) ? (v - p1LsMedian) : null;
    const isBad = reg != null || tailGap != null;
    const d3Row = isFleet ? _d3LsPack.fleet : _d3LsPack.bySt[stId];
    const refLsRow = shrEditionKey === "d3" ? (isFleet ? _baseLsPack.fleet : _baseLsPack.bySt[stId]) : lsRow;
    const lsDeltaObj = (d3Row && refLsRow && d3Row[stageKey + "_ls"] != null && refLsRow[stageKey + "_ls"] != null && Number(refLsRow.n || 0) > Number(d3Row.n || 0))
      ? {delta: Number(d3Row[stageKey + "_ls"]) - Number(refLsRow[stageKey + "_ls"]), v3: Number(d3Row[stageKey + "_ls"]), baseLabel: shrEditionKey === "d3" ? "近15天" : `近${shrWinShort || "窗"}`}
      : null;
    const notes = [];
    if(reg != null) notes.push(`⚠ 较${prevKey === "p0" ? "P0" : "P_seb"}劣化 +${reg.toFixed(3)}`);
    if(tailGap != null) notes.push(`⚠ 高于全队中位(${p1LsMedian.toFixed(3)}) +${tailGap.toFixed(3)}`);
    if(lsDeltaObj) notes.push(`近3天 ${lsDeltaObj.v3.toFixed(3)}（较${lsDeltaObj.baseLabel} ${lsDeltaObj.delta >= 0 ? "+" : ""}${lsDeltaObj.delta.toFixed(3)}）`);
    const tip = `${stageTitle} LogScore（同帧 ${shrSlotLabel} · ${n}站日 · 越小越准）：${v.toFixed(3)}${notes.length ? " · " + notes.join(" · ") : ""}`;
    const arrow = lsDeltaObj ? metricDeltaBadge(lsDeltaObj.delta, {minAbs: 0.04, digits: 2, badIf: d => d >= 0.15}) : "";
    const sub = reg != null ? `<span class="lc-bad-txt" style="font-size:10px">+${reg.toFixed(2)}</span>`
      : (tailGap != null ? `<span class="lc-bad-txt" style="font-size:10px">尾高</span>` : "");
    return [`class="mono${isBad ? " lc-bad" : ""}" data-sort="${v.toFixed(4)}" title="${h(tip)}"`,
      `${v.toFixed(3)}${arrow}${sub ? `<br>${sub}` : ""}`];
  };
  const obsOf = sid => OBS_ST[sid] || {
    entries:0, a_entries:0, b_entries:0, pending_entries:0, settled_entries:0,
    filled_legs:0, pending_legs:0, settled_legs:0, wins:0, hit_rate:null,
    staked_usdc:0, cost_usdc:0, pnl_usdc:0, roi:null,
    a_cost_usdc:0, a_pnl_usdc:0, a_roi:null, a_settled_entries:0, a_pending_entries:0,
    b_cost_usdc:0, b_pnl_usdc:0, b_roi:null, b_settled_entries:0, b_pending_entries:0,
    zone0_controls:0, zone0_roi:null,
  };
  const hybOf = sid => HYB_ST[sid] || {
    entries:0, settled_entries:0, pending_entries:0,
    filled_legs:0, settled_legs:0, pending_legs:0, wins:0, hit_rate:null,
    staked_usdc:0, cost_usdc:0, pnl_usdc:0, roi:null,
  };
  const pnlCell = (pnl, cost, settled, pending, extraTip = "", bold = false) => {
    if(!(settled || pending)) return ['class="mono muted" data-sort=""', "—"];
    if(!settled) return [`class="mono muted" data-sort="" title="${extraTip ? extraTip + " · " : ""}待结算 ${pending} 笔"`, `${pending}待`];
    const roi = cost > 0 ? pnl / cost : null;
    const tip = `${extraTip ? extraTip + " · " : ""}已结算投入 $${cost.toFixed(2)} · 盈亏 ${(pnl>=0?"+":"")}${pnl.toFixed(2)} U · 已结 ${settled} 笔${pending?` · 待结 ${pending} 笔`:""}`;
    const main = `${(pnl>=0?"+":"")+pnl.toFixed(2)}`;
    const sub = `${lpct(roi)}${pending?`·${pending}待`:""}`;
    return [`class="mono ${lsign(pnl)}" data-sort="${pnl}" title="${tip}"`,
      `<div class="lc-cell2"><span>${bold ? `<b>${main}</b>` : main}</span><span class="lc-cell2-sub">${sub}</span></div>`];
  };
  const totHitCell = (x, y) => {
    const settled = Number(x.settled_entries || 0) + Number(y.settled_entries || 0);
    const pending = Number(x.pending_entries || 0) + Number(y.pending_entries || 0);
    const wins = Number(x.wins || 0) + Number(y.wins || 0);
    if(!(settled || pending)) return ['class="mono muted" data-sort="-1"', "—"];
    if(!settled) return [`class="mono muted" data-sort="-1" title="待结算 ${pending} 笔"`, `${pending}待`];
    const hr = wins / settled;
    const tip = `总命中 ${wins}/${settled} (${(100*hr).toFixed(1)}%) · 早盘A/双桶兜底 ${x.wins}/${x.settled_entries} · 众数桶 ${y.wins}/${y.settled_entries}${pending ? ` · 待结 ${pending} 笔` : ""}`;
    return [`class="mono ${hr>=0.5?"up":"down"}" data-sort="${hr.toFixed(4)}" title="${tip}"`,
      `<div class="lc-cell2"><span>${(100*hr).toFixed(1)}%</span><span class="lc-cell2-sub">${wins}/${settled}</span></div>`];
  };
  const fmtDegShort = v => {
    const num = Number(v);
    if(Math.abs(num) < 0.05) return "0°";
    const s = Math.abs(num - Math.round(num)) < 0.05 ? String(Math.round(num)) : num.toFixed(1);
    return `${num > 0 ? "+" : ""}${s}°`;
  };
  // Merge per-day settled order offsets across obs_vs_fc_shift + seb_edge_stop for 3d/7d/15d windowing + trend arrows.
  const _sumOrderDayTuples = (dayArr, minDate) => {
    let n = 0, ds = 0, sq = 0, lo = null, hi = null;
    (dayArr || []).forEach(t => {
      const evd = String(t[0] || "");
      if(minDate && evd < minDate) return;
      const cnt = Number(t[1] || 0);
      if(cnt <= 0) return;
      n += cnt;
      ds += Number(t[2] || 0);
      sq += Number(t[3] || 0);
      const tLo = t[4] != null ? Number(t[4]) : null;
      const tHi = t[5] != null ? Number(t[5]) : null;
      if(tLo != null) lo = lo == null ? tLo : Math.min(lo, tLo);
      if(tHi != null) hi = hi == null ? tHi : Math.max(hi, tHi);
    });
    const mean = n > 0 ? ds / n : null;
    const variance = n > 0 ? Math.max(0, sq / n - mean * mean) : null;
    return {n, ds, sq, lo, hi, mean, variance};
  };
  const _buildOrderOffsetWindow = (dayTuples, fallbackCur) => {
    if(!dayTuples || !shrOrderMinDate){
      return {cur: fallbackCur, deltaMean: null, deltaVar: null, trendTip: ""};
    }
    const cur = _sumOrderDayTuples(dayTuples, shrOrderMinDate);
    const d3 = _sumOrderDayTuples(dayTuples, shrOrderD3MinDate);
    const allBase = _sumOrderDayTuples(dayTuples, null);
    const ref = shrEditionKey === "d3" ? allBase : cur;
    const refLbl = shrEditionKey === "d3" ? `累计(${allBase.n}腿)` : `近${shrWinShort}(${cur.n}腿)`;
    let deltaMean = null, deltaVar = null, trendTip = "";
    if(d3.n > 0 && ref.n > d3.n && d3.mean != null && ref.mean != null){
      deltaMean = d3.mean - ref.mean;
      deltaVar = (d3.n >= 2 && ref.n >= 3 && d3.variance != null && ref.variance != null) ? (d3.variance - ref.variance) : null;
      const varPart = (d3.n >= 2 && d3.variance != null) ? `/σ²=${d3.variance.toFixed(2)}` : "";
      trendTip = ` · 近3天(${d3.n}腿) 均${d3.mean >= 0 ? "+" : ""}${d3.mean.toFixed(2)}°${varPart}（较${refLbl} ${deltaMean >= 0 ? "+" : ""}${deltaMean.toFixed(2)}°）`;
    }
    return {cur, deltaMean, deltaVar, trendTip};
  };
  const orderOffsetWindowOf = sid => {
    const x = obsOf(sid), y = hybOf(sid);
    const xN = Number(x.order_truth_n||0), yN = Number(y.order_truth_n||0);
    const hasDaily = (xN === 0 || Array.isArray(x.order_truth_by_day))
      && (yN === 0 || Array.isArray(y.order_truth_by_day))
      && (Array.isArray(x.order_truth_by_day) || Array.isArray(y.order_truth_by_day));
    const n = xN + yN;
    const ds = Number(x.order_truth_diff_sum_c||0) + Number(y.order_truth_diff_sum_c||0);
    const sq = Number(x.order_truth_sq_sum_c||0) + Number(y.order_truth_sq_sum_c||0);
    const mins = [x.order_truth_min_c, y.order_truth_min_c].filter(v => v != null).map(Number);
    const maxs = [x.order_truth_max_c, y.order_truth_max_c].filter(v => v != null).map(Number);
    const mean = n > 0 ? ds / n : null;
    const variance = n > 0 ? Math.max(0, sq / n - mean * mean) : null;
    const fb = {n, ds, sq, lo: mins.length ? Math.min(...mins) : null, hi: maxs.length ? Math.max(...maxs) : null, mean, variance};
    if(!hasDaily) return {cur: fb, deltaMean: null, deltaVar: null, trendTip: ""};
    return _buildOrderOffsetWindow([...(x.order_truth_by_day || []), ...(y.order_truth_by_day || [])], fb);
  };
  const orderTruthRangeCell = (minC, maxC, diffSum, n, label = "该站", isFleet = false, deltaMean = null, trendTip = "") => {
    if(!n || minC == null || maxC == null) return ['class="mono muted" data-sort=""', "—"];
    const lo = Number(minC), hi = Number(maxC);
    const mean = Number(diffSum || 0) / n;
    const isBad = !isFleet && n >= ANOM.ordMinN && Math.abs(mean) >= ANOM.ordMeanC;
    const same = Math.abs(hi - lo) < 0.05;
    const rangeTxt = same ? fmtDegShort(lo) : `${fmtDegShort(lo)}~${fmtDegShort(hi)}`;
    const meanTxt = `${mean >= 0 ? "+" : ""}${mean.toFixed(2)}°`;
    const arrow = metricDeltaBadge(deltaMean, {
      minAbs: 0.08, digits: 1,
      badIf: d => Math.abs(mean) >= ANOM.ordMeanC && Math.abs(mean + d) > Math.abs(mean),
    });
    const winTxt = shrWinShort ? `（近${shrWinShort}）` : "";
    const tip = `${label}${winTxt}已结算 ${n} 腿：订单桶 − 真值桶偏移范围 ${rangeTxt} · 均值 ${meanTxt}（正＝买高/偏暖，负＝买低/偏冷）${trendTip}${isBad ? ` · ⚠ ≥${ANOM.ordMinN}腿且平均偏移 ≥ ${ANOM.ordMeanC.toFixed(2)}°C` : ""}`;
    return [`class="mono${isBad ? " lc-bad" : ""}" data-sort="${(isBad ? 100 : 0) + Math.abs(mean)}" title="${h(tip)}"`,
      `<div class="lc-cell2"><span>${rangeTxt}${arrow}</span><span class="lc-cell2-sub${isBad ? " lc-bad-txt" : ""}">${n}腿·均${meanTxt}</span></div>`];
  };
  const orderTruthVarCell = (diffSum, sqSum, n, label = "该站", isFleet = false, deltaVar = null, trendTip = "") => {
    if(!n) return ['class="mono muted" data-sort=""', "—"];
    const mean = Number(diffSum) / n;
    const variance = Math.max(0, Number(sqSum) / n - mean * mean);
    const sd = Math.sqrt(variance);
    const isBad = !isFleet && n >= ANOM.ordMinN && variance >= ANOM.ordVarC2;
    const arrow = metricDeltaBadge(deltaVar, {minAbs: 0.10, digits: 2, badIf: d => d >= 0.60});
    const winTxt = shrWinShort ? `（近${shrWinShort}）` : "";
    const tip = `${label}${winTxt}已结算 ${n} 腿：偏移方差 σ²=${variance.toFixed(2)}°C² · 标准差 σ=${sd.toFixed(2)}°C · 均值 ${mean>=0?"+":""}${mean.toFixed(2)}°C${trendTip}${isBad ? ` · ⚠ ≥${ANOM.ordMinN}腿且方差 ≥ ${ANOM.ordVarC2.toFixed(2)}°C²（离散过大）` : ""}`;
    return [`class="mono${isBad ? " lc-bad" : ""}" data-sort="${variance.toFixed(4)}" title="${h(tip)}"`,
      `<div class="lc-cell2"><span>${variance.toFixed(2)}${arrow}</span><span class="lc-cell2-sub${isBad ? " lc-bad-txt" : ""}">σ ${sd.toFixed(2)}°</span></div>`];
  };
  const p1BiasMaeOf = (sid, isFleet = false) => {
    const shrObj = isFleet ? (shrSlot && shrSlot.summary) : shrBySt[sid];
    if(shrObj && (shrObj.p1_bias_c != null || shrObj.p1_mae_c != null)){
      return {
        bias_c: shrObj.p1_bias_c,
        mae_c: shrObj.p1_mae_c,
        station_days: shrObj.p1_err_n || (isFleet ? shrObj.station_days : shrObj.n),
        winLabel: shrWinShort ? `近 ${shrWinShort} · ${shrShortLabel}` : calWindowLabel,
        biasCmp: shrCompareRecent3Metric(sid, "p1_bias_c", isFleet),
        maeCmp: shrCompareRecent3Metric(sid, "p1_mae_c", isFleet),
      };
    }
    const fb = isFleet ? (p1CalTbl.fleet || null) : p1CalBySt[sid];
    return fb ? {...fb, winLabel: calWindowLabel, biasCmp: null, maeCmp: null} : null;
  };
  const p1BiasMaeCell = (p1, isFleet = false) => {
    if(!p1 || (p1.bias_c == null && p1.mae_c == null)) return ['class="mono muted" data-sort=""', "—"];
    const b = p1.bias_c != null ? Number(p1.bias_c) : null;
    const m = p1.mae_c != null ? Number(p1.mae_c) : null;
    const nDays = Number(p1.station_days || 0);
    const minDiagDays = shrEditionKey === "d3" ? 3 : 5;
    const biasTh = anomBiasAbsC(nDays || _winRefN);
    const maeTh = anomMaeC(nDays || _winRefN);
    const badB = !isFleet && nDays >= minDiagDays && b != null && Math.abs(b) >= biasTh;
    const badM = !isFleet && nDays >= minDiagDays && m != null && m >= maeTh;
    const isBad = badB || badM;
    const bTxt = b != null ? `${b >= 0 ? "+" : ""}${b.toFixed(2)}°` : "—";
    const mTxt = m != null ? `MAE ${m.toFixed(2)}°` : "";
    const bArrow = p1.biasCmp ? metricDeltaBadge(p1.biasCmp.delta, {
      minAbs: 0.04, digits: 2,
      badIf: d => Math.abs(p1.biasCmp.v3) >= anomBiasAbsC(3) && (Math.abs(p1.biasCmp.v3) - Math.abs(p1.biasCmp.vRef)) >= 0.15,
    }) : "";
    const mArrow = p1.maeCmp ? metricDeltaBadge(p1.maeCmp.delta, {
      minAbs: 0.04, digits: 2, badIf: d => d >= 0.20,
    }) : "";
    const cmpTip = p1.maeCmp
      ? ` · 近3天偏 ${p1.biasCmp ? (p1.biasCmp.v3 >= 0 ? "+" : "") + p1.biasCmp.v3.toFixed(2) + "°/" : ""}MAE ${p1.maeCmp.v3.toFixed(2)}°（较${p1.maeCmp.baseLabel} MAE ${p1.maeCmp.delta >= 0 ? "+" : ""}${p1.maeCmp.delta.toFixed(2)}°）`
      : "";
    const tip = `P1 均值偏差 = 真值 − P1 均值（正＝模型偏冷，负＝模型偏暖）：${bTxt}${m != null ? ` · MAE ${m.toFixed(2)}°C` : ""} · ${p1.winLabel || calWindowLabel} ${p1.station_days ?? "—"} 站日${cmpTip}${badB ? " · ⚠ 系统性偏差显著" : ""}${badM ? " · ⚠ MAE 偏大" : ""}`;
    const sortVal = b != null ? Math.abs(b) : (m != null ? m : 0);
    return [`class="mono${isBad ? " lc-bad" : ""}" data-sort="${sortVal.toFixed(4)}" title="${h(tip)}"`,
      `<div class="lc-cell2"><span class="${badB ? "lc-bad-txt" : ""}">${bTxt}${bArrow}</span>${mTxt ? `<span class="lc-cell2-sub${badM ? " lc-bad-txt" : ""}">${mTxt}${mArrow}</span>` : ""}</div>`];
  };
  const ARCH_CLUSTER_META = {
    G1_BASIN_VALLEY_FOG:     {code:"A1", zh:"盆地河谷雾站"},
    G2_MARINE_STRATUS_COAST: {code:"A2", zh:"海洋层云海岸"},
    G3_TROPICAL_CONVECTIVE:  {code:"A3", zh:"热带对流站"},
    G4_NA_CONTINENTAL_HIRES: {code:"A4", zh:"北美大陆站"},
    G5_EURASIA_MIDLAT_INLAND:{code:"A5", zh:"欧亚中纬内陆"},
    G6_ARID_MONSOON_SUBTROP: {code:"A6", zh:"干旱/季风站"},
    G7_HIGHLAND_SH_SUBTROP:  {code:"A7", zh:"高原/南半球亚热带"},
  };
  const ARCH_CLUSTER_FALLBACK = {
    ZUUU:"G1_BASIN_VALLEY_FOG", ZUCK:"G1_BASIN_VALLEY_FOG", ZHHH:"G1_BASIN_VALLEY_FOG", LIMC:"G1_BASIN_VALLEY_FOG",
    KSFO:"G2_MARINE_STRATUS_COAST", KLAX:"G2_MARINE_STRATUS_COAST", KSEA:"G2_MARINE_STRATUS_COAST", EGLC:"G2_MARINE_STRATUS_COAST",
    EHAM:"G2_MARINE_STRATUS_COAST", RKPK:"G2_MARINE_STRATUS_COAST", RKSI:"G2_MARINE_STRATUS_COAST", RJTT:"G2_MARINE_STRATUS_COAST",
    ZSQD:"G2_MARINE_STRATUS_COAST", ZSPD:"G2_MARINE_STRATUS_COAST", NZWN:"G2_MARINE_STRATUS_COAST", FACT:"G2_MARINE_STRATUS_COAST",
    WSSS:"G3_TROPICAL_CONVECTIVE", WMKK:"G3_TROPICAL_CONVECTIVE", RPLL:"G3_TROPICAL_CONVECTIVE", MPMG:"G3_TROPICAL_CONVECTIVE",
    KMIA:"G3_TROPICAL_CONVECTIVE", KHOU:"G3_TROPICAL_CONVECTIVE", RCSS:"G3_TROPICAL_CONVECTIVE", ZGGG:"G3_TROPICAL_CONVECTIVE", ZGSZ:"G3_TROPICAL_CONVECTIVE",
    KDEN:"G4_NA_CONTINENTAL_HIRES", KBKF:"G4_NA_CONTINENTAL_HIRES", KDAL:"G4_NA_CONTINENTAL_HIRES", KAUS:"G4_NA_CONTINENTAL_HIRES",
    KORD:"G4_NA_CONTINENTAL_HIRES", KATL:"G4_NA_CONTINENTAL_HIRES", KLGA:"G4_NA_CONTINENTAL_HIRES", CYYZ:"G4_NA_CONTINENTAL_HIRES",
    EDDM:"G5_EURASIA_MIDLAT_INLAND", EFHK:"G5_EURASIA_MIDLAT_INLAND", EPWA:"G5_EURASIA_MIDLAT_INLAND", LFPB:"G5_EURASIA_MIDLAT_INLAND",
    LEMD:"G5_EURASIA_MIDLAT_INLAND", LTAC:"G5_EURASIA_MIDLAT_INLAND", LTFM:"G5_EURASIA_MIDLAT_INLAND", UUWW:"G5_EURASIA_MIDLAT_INLAND", ZBAA:"G5_EURASIA_MIDLAT_INLAND",
    OEJN:"G6_ARID_MONSOON_SUBTROP", LLBG:"G6_ARID_MONSOON_SUBTROP", OPKC:"G6_ARID_MONSOON_SUBTROP", VILK:"G6_ARID_MONSOON_SUBTROP",
    MMMX:"G7_HIGHLAND_SH_SUBTROP", SAEZ:"G7_HIGHLAND_SH_SUBTROP", SBGR:"G7_HIGHLAND_SH_SUBTROP",
  };
  const archKeyOf = r => String((r && r.archetype) || ARCH_CLUSTER_FALLBACK[r && r.station] || "");
  const archClusterCell = r => {
    const raw = archKeyOf(r);
    const meta = ARCH_CLUSTER_META[raw];
    if(!meta) return ['class="muted" data-sort-text=""', "—"];
    const lbl = `${meta.code} ${meta.zh}`;
    return [`style="white-space:nowrap" data-sort-text="${h(meta.code)}_${h(r.station)}" title="${h(lbl)}（${h(raw)}）"`,
      `<span class="mono" style="font-weight:600">${h(meta.code)}</span> <span class="muted">${h(meta.zh)}</span>`];
  };
  // Station roster: prefer backend-supplied L.stations; fall back to the union
  // of control-plane station lists (and GEO) so a cached empty array never
  // blanks out the 49-station gate table.
  const stationRows = (Array.isArray(L.stations) && L.stations.length)
    ? L.stations
    : [...new Set([
        ...(L.station_allowlist || []),
        ...(L.station_probation || []),
        ...(L.station_exclusions || []),
        ...(L.station_probation_waivers || []),
        ...(L.station_probation_holds || []),
        ...Object.keys(GEO || {}),
      ])].sort().map(sid => ({
        station: sid,
        station_label: "",
        archetype: ARCH_CLUSTER_FALLBACK[sid] || "",
        climate_jump_c: null,
        shape_gap_buckets: null,
      }));
  // Group subtotals by climate band and coast: obs_vs_fc_shift + seb_edge_stop.
  const groups = new Map();
  stationRows.forEach(r=>{
    const g = GEO[r.station]; if(!g) return;
    const k = bandOf(g[0])+"·"+(g[1]?"沿海":"内陆");
    const a = groups.get(k) || {n:0, entries:0, settled:0, pending:0, wins:0, cost:0, pnl:0, a_cost:0, a_pnl:0, a_set:0, a_pend:0, b_cost:0, b_pnl:0, b_set:0, b_pend:0, h_entries:0, h_set:0, h_pend:0, h_wins:0, h_cost:0, h_pnl:0};
    const x = obsOf(r.station);
    const y = hybOf(r.station);
    a.n++;
    a.entries += x.entries; a.settled += x.settled_entries; a.pending += x.pending_entries;
    a.wins += x.wins; a.cost += x.cost_usdc; a.pnl += x.pnl_usdc;
    a.a_cost += x.a_cost_usdc; a.a_pnl += x.a_pnl_usdc; a.a_set += x.a_settled_entries; a.a_pend += x.a_pending_entries;
    a.b_cost += x.b_cost_usdc; a.b_pnl += x.b_pnl_usdc; a.b_set += x.b_settled_entries; a.b_pend += x.b_pending_entries;
    a.h_entries += y.entries; a.h_set += y.settled_entries; a.h_pend += y.pending_entries;
    a.h_wins += y.wins; a.h_cost += y.cost_usdc; a.h_pnl += y.pnl_usdc;
    groups.set(k, a);
  });
  const tdOf = ([attrs, content]) => `<td ${attrs}>${content}</td>`;
  const groupRows = BAND_ORDER.flatMap(bd=>["沿海","内陆"].map(cl=>{
    const a = groups.get(bd+"·"+cl); if(!a) return "";
    return `<tr><td>${h(bd)}</td><td>${cl}</td><td>${a.n}</td>
      <td class="mono">${a.entries||"—"}</td>
      <td class="mono">${a.settled?`${(100*a.wins/a.settled).toFixed(1)}% (${a.wins}/${a.settled})`:"—"}</td>
      ${tdOf(pnlCell(a.a_pnl, a.a_cost, a.a_set, a.a_pend))}
      ${tdOf(pnlCell(a.b_pnl, a.b_cost, a.b_set, a.b_pend))}
      ${tdOf(pnlCell(a.pnl, a.cost, a.settled, a.pending))}
      <td class="mono">${a.h_entries||"—"}</td>
      ${tdOf(pnlCell(a.h_pnl, a.h_cost, a.h_set, a.h_pend))}</tr>`;
  })).join("");
  const subHeadStyle = 'font-size:13.5px;font-weight:700;color:var(--text);padding:7px 12px;border-radius:8px;border:1px solid color-mix(in srgb,var(--accent) 32%,var(--line));border-left:4px solid var(--accent);background:color-mix(in srgb,var(--accent) 8%,transparent);letter-spacing:0.2px;cursor:pointer';
  const groupBlock = groupRows ? `<details class="note" style="margin-top:14px">
    <summary style="${subHeadStyle}">🌡️ 按气候带 × 海陆分组小计 <span class="muted" style="font-weight:500;font-size:11.5px;margin-left:6px">早盘偏移A / 双桶兜底车道 ＋ 众数桶车道 · 点击表头排序</span></summary>
    <div class="scroll"><table><thead><tr>
      <th>气候带</th><th>海陆</th><th>站数</th><th>A/B订单</th><th>A/B命中</th><th>早盘A</th><th>双桶兜底</th><th>A+B合计</th><th>众数桶单</th><th>众数桶盈亏</th>
      </tr></thead><tbody>${groupRows}</tbody></table></div>
    <div class="muted" style="margin-top:6px">统计偏移/辅助线（obs_vs_fc_shift：早盘偏移A + 双桶兜底车道）与众数桶车道（seb_edge_stop），每格：已结算盈亏(U) 与 ROI；点击表头可排序。</div>
    </details>` : "";
  // Group subtotals by geographic region (北美/东亚/欧洲等): obs_vs_fc_shift + seb_edge_stop.
  const REGION_DEF = [
    ["北美（美/加）", new Set(["KATL","KAUS","KBKF","KDAL","KDEN","KHOU","KLAX","KLGA","KMIA","KORD","KSEA","KSFO","CYYZ"])],
    ["东亚（中/日/韩/台）", new Set(["ZBAA","ZGGG","ZGSZ","ZHHH","ZSPD","ZSQD","ZUCK","ZUUU","RCSS","RJTT","RKSI","RKPK"])],
    ["欧洲（含俄/土）", new Set(["EDDM","EFHK","EGLC","EHAM","EPWA","LEMD","LFPB","LIMC","LTFM","LTAC","UUWW"])],
    ["东南亚", new Set(["RPLL","WMKK","WSSS"])],
    ["南亚", new Set(["OPKC","VILK"])],
    ["中东", new Set(["LLBG","OEJN"])],
    ["拉美（含墨/巴）", new Set(["MMMX","MPMG","SAEZ","SBGR"])],
    ["非洲·大洋洲", new Set(["FACT","NZWN"])],
  ];
  const regionOf = st => {
    for(const [name, set] of REGION_DEF) if(set.has(st)) return name;
    return "其他";
  };
  const regMap = new Map();
  stationRows.forEach(r => {
    const rk = regionOf(r.station);
    const a = regMap.get(rk) || {n:0, obs_e:0, obs_s:0, obs_p:0, obs_w:0, obs_c:0, obs_pnl:0, a_c:0, a_pnl:0, a_s:0, a_p:0, b_c:0, b_pnl:0, b_s:0, b_p:0, h_e:0, h_s:0, h_p:0, h_w:0, h_c:0, h_pnl:0};
    const x = obsOf(r.station), y = hybOf(r.station);
    a.n++;
    a.obs_e += Number(x.entries||0); a.obs_s += Number(x.settled_entries||0); a.obs_p += Number(x.pending_entries||0);
    a.obs_w += Number(x.wins||0); a.obs_c += Number(x.cost_usdc||0); a.obs_pnl += Number(x.pnl_usdc||0);
    a.a_c += Number(x.a_cost_usdc||0); a.a_pnl += Number(x.a_pnl_usdc||0); a.a_s += Number(x.a_settled_entries||0); a.a_p += Number(x.a_pending_entries||0);
    a.b_c += Number(x.b_cost_usdc||0); a.b_pnl += Number(x.b_pnl_usdc||0); a.b_s += Number(x.b_settled_entries||0); a.b_p += Number(x.b_pending_entries||0);
    a.h_e += Number(y.entries||0); a.h_s += Number(y.settled_entries||0); a.h_p += Number(y.pending_entries||0);
    a.h_w += Number(y.wins||0); a.h_c += Number(y.cost_usdc||0); a.h_pnl += Number(y.pnl_usdc||0);
    regMap.set(rk, a);
  });
  const regOrder = [...REGION_DEF.map(([name]) => name), ...(regMap.has("其他") ? ["其他"] : [])];
  const regRows = regOrder.map(rk => {
    const a = regMap.get(rk); if(!a) return "";
    const totE = a.obs_e + a.h_e, totS = a.obs_s + a.h_s, totP = a.obs_p + a.h_p;
    const totW = a.obs_w + a.h_w, totC = a.obs_c + a.h_c, totPnl = a.obs_pnl + a.h_pnl;
    const hr = totS > 0 ? totW / totS : null;
    return `<tr><td data-sort-text="${h(rk)}">${h(rk)}</td><td class="mono" data-sort="${a.n}">${a.n}</td>
      <td class="mono" data-sort="${totE}">${totE ? `${totE} (${totS}${totP ? `/${totP}待` : ""})` : "—"}</td>
      <td class="mono" data-sort="${hr != null ? hr.toFixed(4) : ""}">${totS ? `${(100*hr).toFixed(1)}% (${totW}/${totS})` : "—"}</td>
      ${tdOf(pnlCell(a.a_pnl, a.a_c, a.a_s, a.a_p))}
      ${tdOf(pnlCell(a.b_pnl, a.b_c, a.b_s, a.b_p))}
      ${tdOf(pnlCell(a.obs_pnl, a.obs_c, a.obs_s, a.obs_p))}
      ${tdOf(pnlCell(a.h_pnl, a.h_c, a.h_s, a.h_p))}
      ${tdOf(pnlCell(totPnl, totC, totS, totP, `${rk}总计`, true))}
      <td class="mono" data-sort="${totC.toFixed(2)}">${totC > 0 ? "$"+totC.toFixed(2) : "—"}</td></tr>`;
  }).join("");
  const regionBlock = regRows ? `<details class="note" style="margin-top:12px">
    <summary style="${subHeadStyle}">🌍 按地理大区分组小计：北美、东亚、欧洲等 <span class="muted" style="font-weight:500;font-size:11.5px;margin-left:6px">早盘偏移A / 双桶兜底车道 ＋ 众数桶车道 · 点击表头排序</span></summary>
    <div class="scroll"><table><thead><tr>
      <th>区域</th><th>站数</th><th>入场(结/待)</th><th>总命中率</th><th>早盘A</th><th>双桶兜底</th><th>A+B合计</th><th>众数桶</th><th>总盈亏</th><th>总投入</th>
      </tr></thead><tbody>${regRows}</tbody></table></div>
    <div class="muted" style="margin-top:6px">按地理大区汇总偏移/辅助线（obs_vs_fc_shift：早盘A+双桶兜底）与众数桶车道（seb_edge_stop）已结算盈亏(U) 与 ROI；点击表头可排序。</div>
    </details>` : "";
  // Group subtotals by SEB Stage-A terrain-climate archetype cluster (A1–A7): obs_vs_fc_shift + seb_edge_stop.
  const archMap = new Map();
  stationRows.forEach(r => {
    const raw = archKeyOf(r);
    const ak = ARCH_CLUSTER_META[raw] ? raw : "__OTHER__";
    const a = archMap.get(ak) || {n:0, stations:[], obs_e:0, obs_s:0, obs_p:0, obs_w:0, obs_c:0, obs_pnl:0, a_c:0, a_pnl:0, a_s:0, a_p:0, b_c:0, b_pnl:0, b_s:0, b_p:0, h_e:0, h_s:0, h_p:0, h_w:0, h_c:0, h_pnl:0};
    const x = obsOf(r.station), y = hybOf(r.station);
    a.n++;
    a.stations.push(r.station);
    a.obs_e += Number(x.entries||0); a.obs_s += Number(x.settled_entries||0); a.obs_p += Number(x.pending_entries||0);
    a.obs_w += Number(x.wins||0); a.obs_c += Number(x.cost_usdc||0); a.obs_pnl += Number(x.pnl_usdc||0);
    a.a_c += Number(x.a_cost_usdc||0); a.a_pnl += Number(x.a_pnl_usdc||0); a.a_s += Number(x.a_settled_entries||0); a.a_p += Number(x.a_pending_entries||0);
    a.b_c += Number(x.b_cost_usdc||0); a.b_pnl += Number(x.b_pnl_usdc||0); a.b_s += Number(x.b_settled_entries||0); a.b_p += Number(x.b_pending_entries||0);
    a.h_e += Number(y.entries||0); a.h_s += Number(y.settled_entries||0); a.h_p += Number(y.pending_entries||0);
    a.h_w += Number(y.wins||0); a.h_c += Number(y.cost_usdc||0); a.h_pnl += Number(y.pnl_usdc||0);
    archMap.set(ak, a);
  });
  const archOrder = [...Object.keys(ARCH_CLUSTER_META), ...(archMap.has("__OTHER__") ? ["__OTHER__"] : [])];
  const archRows = archOrder.map(ak => {
    const a = archMap.get(ak); if(!a) return "";
    const meta = ARCH_CLUSTER_META[ak];
    const lbl = meta ? `${meta.code} ${meta.zh}` : "未分类";
    const sortKey = meta ? meta.code : "ZZ";
    const tip = `${lbl}${meta ? `（${ak}）` : ""} · 含 ${a.n} 站：${a.stations.join("、")}`;
    const totE = a.obs_e + a.h_e, totS = a.obs_s + a.h_s, totP = a.obs_p + a.h_p;
    const totW = a.obs_w + a.h_w, totC = a.obs_c + a.h_c, totPnl = a.obs_pnl + a.h_pnl;
    const hr = totS > 0 ? totW / totS : null;
    const nameHtml = meta
      ? `<span class="mono" style="font-weight:600">${h(meta.code)}</span> ${h(meta.zh)}`
      : `<span class="muted">未分类</span>`;
    return `<tr><td style="white-space:nowrap" data-sort-text="${h(sortKey)}" title="${h(tip)}">${nameHtml}</td><td class="mono" data-sort="${a.n}">${a.n}</td>
      <td class="mono" data-sort="${totE}">${totE ? `${totE} (${totS}${totP ? `/${totP}待` : ""})` : "—"}</td>
      <td class="mono" data-sort="${hr != null ? hr.toFixed(4) : ""}">${totS ? `${(100*hr).toFixed(1)}% (${totW}/${totS})` : "—"}</td>
      ${tdOf(pnlCell(a.a_pnl, a.a_c, a.a_s, a.a_p))}
      ${tdOf(pnlCell(a.b_pnl, a.b_c, a.b_s, a.b_p))}
      ${tdOf(pnlCell(a.obs_pnl, a.obs_c, a.obs_s, a.obs_p))}
      ${tdOf(pnlCell(a.h_pnl, a.h_c, a.h_s, a.h_p))}
      ${tdOf(pnlCell(totPnl, totC, totS, totP, `${lbl}总计`, true))}
      <td class="mono" data-sort="${totC.toFixed(2)}">${totC > 0 ? "$"+totC.toFixed(2) : "—"}</td></tr>`;
  }).join("");
  const archClusterBlock = archRows ? `<details class="note" style="margin-top:12px">
    <summary style="${subHeadStyle}">🏔️ 按地形气候簇分组小计（A1–A7 原型） <span class="muted" style="font-weight:500;font-size:11.5px;margin-left:6px">早盘偏移A / 双桶兜底车道 ＋ 众数桶车道 · 点击表头排序</span></summary>
    <div class="scroll"><table><thead><tr>
      <th>地形气候簇</th><th>站数</th><th>入场(结/待)</th><th>总命中率</th><th>早盘A</th><th>双桶兜底</th><th>A+B合计</th><th>众数桶</th><th>总盈亏</th><th>总投入</th>
      </tr></thead><tbody>${archRows}</tbody></table></div>
    <div class="muted" style="margin-top:6px">按 SEB Stage-A 地形气候原型（A1–A7）汇总偏移/辅助线（obs_vs_fc_shift）与众数桶车道（seb_edge_stop）已结算盈亏(U) 与 ROI；悬停簇名查看包含站点，点击表头可排序。</div>
    </details>` : "";
  const MISS = ['class="mono muted"', "—"];
  const shrPendingCell = ['class="mono muted" data-sort="" title="三线同帧命中率与分布 LogScore 正在后台重算（缓存刷新中），完成后自动显示"', "…"];
  const shrPendingFootCell = ['class="mono muted" title="三线同帧数据正在后台重算，完成后自动显示"', '<span style="font-size:10px">重算中…</span>'];

  // Multi-dimensional station bar recommendation engine (5 dimensions + d15/d7/d3 trend awareness; zero hot-path DB I/O).
  const shrD7Slot = (shrEditions && shrEditions.d7 && shrSlot)
    ? ((shrEditions.d7.slots || []).find(s => s.key === shrSlot.key) || null) : null;
  const shrD7BySt = Object.fromEntries(((shrD7Slot && shrD7Slot.stations) || []).map(r => [r.station, r]));
  const _d7LsPack = (shrD7Slot && shrD7Slot.station_daily) ? _calcLsFromStDaily(shrD7Slot.station_daily) : null;
  const _ls15Map = _baseLsPack.bySt || {};
  const _ls7Map = (_d7LsPack && _d7LsPack.bySt) || {};
  const _ls3Map = (_d3LsPack && _d3LsPack.bySt) || {};
  const _p1BaseVals = Object.values(_ls15Map).filter(x => x && x.n >= 3).map(x => x.p1_ls).sort((a, b) => a - b);
  const p1BaseMed = _p1BaseVals.length ? _p1BaseVals[Math.floor(_p1BaseVals.length / 2)] : p1LsMedian;
  const _maeBaseVals = Object.values(shrBaseBySt)
    .filter(r => r && r.p1_mae_c != null && Number(r.n || 0) >= 3 && Number.isFinite(Number(r.p1_mae_c)))
    .map(r => Number(r.p1_mae_c))
    .sort((a, b) => a - b);
  const maeBaseMed = _maeBaseVals.length ? _maeBaseVals[Math.floor(_maeBaseVals.length / 2)] : p1MaeMedian;

  const barRecBySt = {};
  stationRows.forEach(r => {
    const sid = r.station;
    const lbl = r.station_label || sid;
    const x = obsOf(sid), y = hybOf(sid);
    const setN = Number(x.settled_entries || 0) + Number(y.settled_entries || 0);
    const wins = Number(x.wins || 0) + Number(y.wins || 0);
    const cost = Number(x.cost_usdc || 0) + Number(y.cost_usdc || 0);
    const pnl = Number(x.pnl_usdc || 0) + Number(y.pnl_usdc || 0);
    const roi = cost > 0 ? pnl / cost : null;
    const hr = setN > 0 ? wins / setN : null;

    const otN = Number(x.order_truth_n || 0) + Number(y.order_truth_n || 0);
    const otDs = Number(x.order_truth_diff_sum_c || 0) + Number(y.order_truth_diff_sum_c || 0);
    const otSq = Number(x.order_truth_sq_sum_c || 0) + Number(y.order_truth_sq_sum_c || 0);
    const otMean = otN > 0 ? otDs / otN : null;
    const otVar = (otN > 0 && otMean != null) ? Math.max(0, otSq / otN - otMean * otMean) : null;

    const r15 = shrBaseBySt[sid] || shrBySt[sid] || {};
    const r7 = shrD7BySt[sid] || {};
    const r3 = shrD3BySt[sid] || {};
    const ls15 = _ls15Map[sid] || shrLsBySt[sid] || null;
    const ls7 = _ls7Map[sid] || null;
    const ls3 = _ls3Map[sid] || null;

    const dims = [];
    const dimKeys = new Set();
    let pts = 0;

    // ① 实盘绩效维度（已结合并盈亏 / ROI / 命中率）
    if(setN >= 4 && pnl < 0 && roi != null){
      if((roi <= -0.45 && pnl <= -6.0) || pnl <= -12.0 || (setN >= 5 && (hr != null && hr <= 0.20) && roi <= -0.35 && pnl <= -6.0)){
        pts += 2.2; dimKeys.add("money");
        dims.push(`①实盘深亏(${wins}/${setN}·ROI ${(100 * roi).toFixed(0)}%·$${pnl.toFixed(1)})`);
      }else if(roi <= -0.25 && pnl <= -4.5 && (hr == null || hr <= 0.35)){
        pts += 1.2; dimKeys.add("money");
        dims.push(`①实盘负收益(${wins}/${setN}·ROI ${(100 * roi).toFixed(0)}%)`);
      }
    }else if(setN === 3 && wins === 0 && pnl <= -4.5){
      pts += 1.4; dimKeys.add("money");
      dims.push(`①实盘连败(0/3·$${pnl.toFixed(1)})`);
    }

    // ② 概率分布校准维度（15d P1_LS 尾高 / P0 底子极差 / 盘中反向修歪 / 近 7d→3d 持续恶化）
    const calParts = [];
    if(ls15 && ls15.n >= 5 && p1BaseMed != null){
      const gap1 = ls15.p1_ls - p1BaseMed;
      const degSeb = ls15.pseb_ls - ls15.p0_ls;
      const degP1 = ls15.p1_ls - ls15.pseb_ls;
      if(gap1 >= 0.24 || ls15.p0_ls >= 1.50){
        pts += gap1 >= 0.32 ? 1.8 : 1.2;
        dimKeys.add("calib");
        calParts.push(gap1 >= 0.24 ? `15d P1_LS ${ls15.p1_ls.toFixed(2)}` : `15d P0_LS ${ls15.p0_ls.toFixed(2)}`);
      }
      if(degSeb > 0.06 || (degP1 > 0.06 && ls15.p1_ls > p1BaseMed + 0.12)){
        pts += 0.9; dimKeys.add("calib");
        calParts.push(`盘中劣化+${Math.max(degSeb, degP1).toFixed(2)}`);
      }
    }
    if(p1BaseMed != null && ls7 && ls3 && ls7.p1_ls >= p1BaseMed + 0.30 && ls3.p1_ls >= p1BaseMed + 0.40){
      pts += 1.1; dimKeys.add("calib");
      calParts.push(`近7/3d恶化(${ls7.p1_ls.toFixed(2)}→${ls3.p1_ls.toFixed(2)})`);
    }else if(p1BaseMed != null && ls3 && ls3.n >= 3 && ls3.p1_ls >= p1BaseMed + 0.55){
      pts += 0.7; dimKeys.add("calib");
      calParts.push(`近3d脉冲(${ls3.p1_ls.toFixed(2)})`);
    }
    if(calParts.length) dims.push(`②校准:${calParts.join("/")}`);

    // ③ 真值众数命中塌陷维度（排除 P1_LS 达标的双桶均衡良性站，防误伤宽桶站）
    const n15 = Number(r15.n || 0);
    const p1Hit = r15.p1_hit != null ? Number(r15.p1_hit) : null;
    const p0Hit = r15.p0_hit != null ? Number(r15.p0_hit) : null;
    const lsUnhealthy = !ls15 || p1BaseMed == null || (ls15.p1_ls > p1BaseMed + 0.08);
    if(n15 >= 7 && p1Hit != null && lsUnhealthy){
      if(p1Hit <= 0.44){
        pts += 1.3; dimKeys.add("hit");
        dims.push(`③15d命中低(${(100 * p1Hit).toFixed(0)}%)`);
      }else if(p0Hit != null && p1Hit < p0Hit - 0.15){
        pts += 1.0; dimKeys.add("hit");
        dims.push(`③P1较P0跌${(100 * (p0Hit - p1Hit)).toFixed(0)}点`);
      }
    }else if(r7.p1_hit != null && r3.p1_hit != null && Number(r7.p1_hit) <= 0.30 && Number(r3.p1_hit) === 0
      && (!ls3 || p1BaseMed == null || ls3.p1_ls > p1BaseMed + 0.15)){
      pts += 1.1; dimKeys.add("hit");
      dims.push("③近7/3d连续脱靶");
    }

    // ④ 均值偏差与下单偏移维度（P1偏 / MAE / 单偏°）
    const b15 = r15.p1_bias_c != null ? Number(r15.p1_bias_c) : null;
    const m15 = r15.p1_mae_c != null ? Number(r15.p1_mae_c) : null;
    const b7 = r7.p1_bias_c != null ? Number(r7.p1_bias_c) : null;
    const maeCut = Math.max(0.70, (maeBaseMed != null ? maeBaseMed : 0.55) + 0.20);
    const meanParts = [];
    if(n15 >= 7 && b15 != null && Math.abs(b15) >= 0.28){
      pts += 1.1; dimKeys.add("mean");
      meanParts.push(`P1偏${b15 >= 0 ? "+" : ""}${b15.toFixed(2)}°`);
    }else if(b7 != null && Number(r7.n || 0) >= 5 && Math.abs(b7) >= 0.45){
      pts += 0.9; dimKeys.add("mean");
      meanParts.push(`近7d偏${b7 >= 0 ? "+" : ""}${b7.toFixed(2)}°`);
    }
    if(n15 >= 7 && m15 != null && m15 >= maeCut){
      pts += 1.0; dimKeys.add("mean");
      meanParts.push(`MAE ${m15.toFixed(2)}°`);
    }
    if(otN >= 5 && otMean != null && Math.abs(otMean) >= 0.80){
      pts += 1.0; dimKeys.add("mean");
      meanParts.push(`单偏${otMean >= 0 ? "+" : ""}${otMean.toFixed(2)}°`);
    }
    if(meanParts.length) dims.push(`④均值:${meanParts.join("/")}`);

    // ⑤ 方差与尾部尺度畸变维度（偏方差 σ² / 盘中反常增熵 / 窄尾过自信）
    const varParts = [];
    if(otN >= 5 && otVar != null && otVar >= 1.65){
      pts += 1.2; dimKeys.add("var");
      varParts.push(`偏方差${otVar.toFixed(2)}`);
    }
    const sf15 = (r15.sigma_fut_c != null && Number.isFinite(Number(r15.sigma_fut_c)))
      ? Number(r15.sigma_fut_c)
      : ((r.sigma_fut_c != null && Number.isFinite(Number(r.sigma_fut_c))) ? Number(r.sigma_fut_c) : null);
    const sfr15 = (r15.sigma_fut_p0_ratio != null && Number.isFinite(Number(r15.sigma_fut_p0_ratio)))
      ? Number(r15.sigma_fut_p0_ratio)
      : ((r.sigma_fut_p0_ratio != null && Number.isFinite(Number(r.sigma_fut_p0_ratio))) ? Number(r.sigma_fut_p0_ratio) : null);
    const pLkLive = (r15.sigma_fut_c == null && r.p_peak_locked != null && Number.isFinite(Number(r.p_peak_locked))) ? Number(r.p_peak_locked) : 0;
    if(pLkLive < 0.85 && sf15 != null && sfr15 != null && sf15 >= 1.35 && sfr15 >= 1.35){
      pts += 1.0; dimKeys.add("var");
      varParts.push(`增熵${sf15.toFixed(2)}°`);
    }else if(ls15 && p1BaseMed != null && ls15.p1_ls >= p1BaseMed + 0.24 && b15 != null && Math.abs(b15) < 0.28 && sf15 != null && sf15 <= 0.68){
      pts += 0.9; dimKeys.add("var");
      varParts.push(`窄尾(σ_fut ${sf15.toFixed(2)}°)`);
    }
    if(varParts.length) dims.push(`⑤方差:${varParts.join("/")}`);

    // 净盈利实盘保护：稳定正收益站（如高波动但定价优势显著的站点）不误标建议封禁
    const netProfitable = setN >= 5 && pnl >= 3.0 && roi != null && roi >= 0.12;
    const hasModelCore = dimKeys.has("calib") || dimKeys.has("hit")
      || (dimKeys.has("mean") && ((b15 != null && Math.abs(b15) >= 0.28) || (b7 != null && Math.abs(b7) >= 0.45) || (m15 != null && m15 >= maeCut)));
    let rawTier = "ok";
    if(!netProfitable){
      if(hasModelCore && ((dimKeys.size >= 3 && pts >= 3.6) || (dimKeys.has("money") && dimKeys.size >= 2 && pts >= 3.4))){
        rawTier = "bar";
      }else if(dimKeys.size >= 2 && pts >= 2.2){
        rawTier = "watch";
      }
    }
    const recWarm = Boolean(
      p1BaseMed != null && ls7 && ls3 && ls7.n >= 5 && ls3.n >= 2
      && ls7.p1_ls <= p1BaseMed + 0.02 && ls3.p1_ls <= p1BaseMed + 0.05
      && r7.p1_mae_c != null && Number(r7.p1_mae_c) <= 0.52
    );
    barRecBySt[sid] = {
      sid, lbl, rawTier, recWarm, hasModelCore,
      dimCount: dimKeys.size, pts: Math.round(pts * 10) / 10, dims,
      d7Ls: ls7 ? ls7.p1_ls : null, d3Ls: ls3 ? ls3.p1_ls : null,
      d7Mae: r7.p1_mae_c != null ? Number(r7.p1_mae_c) : null,
    };
  });
  if(typeof window !== "undefined") window.__lcBarRecBySt = barRecBySt;
  const COLUMN_GROUPS = [
    ["站点与开关", [
      {th:['title="点击城市/站点代码可直接跳转到下方站点看板；悬停查看气候带、海陆、跳变/日与形状gap"', "站"], td:r=>{
        const ordered = obsOf(r.station).entries > 0 || hybOf(r.station).entries > 0;
        const g = GEO[r.station];
        const geoPart = g ? `${bandOf(g[0]).replace("半球·","")}·${g[1]?"沿海":"内陆"}` : "";
        const attrPart = [
          geoPart,
          r.climate_jump_c != null ? `跳变 ${r.climate_jump_c.toFixed(2)}°C/日` : "",
          r.shape_gap_buckets != null ? `形状gap ${r.shape_gap_buckets.toFixed(2)}` : "",
        ].filter(Boolean).join(" · ");
        const stTip = `${r.station_label||r.station}（${r.station}）${attrPart ? " · " + attrPart : ""} · 点击跳转站点看板`;
        return [`class="mono" style="white-space:nowrap" data-sort-text="${h(r.station)}"`,
          `<button type="button" class="lc-st-link lc-st-cell${ordered?" ordered":""}" onclick="sdJumpToStation('${h(r.station)}')" title="${h(stTip)}"><span><span data-lc-state="${h(r.station)}">${allow.has(r.station)?"✔ ":(barred.has(r.station)?"⛔ ":(waiting.has(r.station)?"⏳ ":""))}</span>${h(r.station)}</span>${r.station_label?`<small>${h(r.station_label)}</small>`:""}</button>`];
      }},
      {th:['title="SEB Stage-A 地形气候原型分类（A1–A7，来自 station_archetypes_and_regimes_v1）"', "地形气候簇"],
        td:r=>archClusterCell(r)},
      {th:['title="人工闸门图标开关（三者互斥，点击即写盘并记审计）：⛔ 禁入 · ✅ 豁免 · ⏳ 待观察；右侧徽章为五维（实盘ROI/概率校准LS/众数命中/均值单偏/偏方差尺度＋近7/3日趋势）综合封禁评估建议，点击表头按风险优先级排序"', "闸门"],
        td:r=>{
          const isBar = barred.has(r.station);
          const rec = barRecBySt[r.station];
          const sortVal = lcBarRecSortScore(rec, isBar);
          return [`style="white-space:nowrap" data-sort="${sortVal.toFixed(2)}"`,
            lcGateButtons(r.station, isBar, waived.has(r.station), heldSet.has(r.station), autoBar.has(r.station))
            + lcRenderBarRecChip(r.station, rec, isBar)];
        }},
    ]],
    ["实盘盈亏（上：U · 下：ROI）", [
      {th:['title="该站全部在役车道（早盘偏移A / 双桶兜底车道 ＋ 众数桶车道）合并命中率（上：命中率 · 下：胜/已结）"', "命中率"],
        td:r=>totHitCell(obsOf(r.station), hybOf(r.station))},
      {th:[`title="早盘偏移A（37°C站 ${(() => { const os = (D && D.obs_vs_fc_shift_lane && D.obs_vs_fc_shift_lane.settings) || {}; const tp = os.min_tau_pos_a ?? 0.35, tn = os.min_tau_neg_a ?? tp, tm = os.max_tau_a ?? 0.50; return Number(tp) === Number(tn) ? `τ∈[${tp},${tm})` : `热τ∈[${tp},${tm})/冷τ∈[${tn},${tm})`; })()} P_seb 单桶）已结算盈亏与 ROI"`, "早盘A"],
        td:r=>{ const x=obsOf(r.station); return pnlCell(x.a_pnl_usdc, x.a_cost_usdc, x.a_settled_entries, x.a_pending_entries, `早盘偏移A ${x.a_entries} 笔`); }},
      {th:['title="双桶兜底车道（49站 τ≥0.45 纯P1纠缠双桶 ≤0.86，遇活跃众数桶车道让行）已结算盈亏与 ROI"', "双桶兜底"],
        td:r=>{ const x=obsOf(r.station); return pnlCell(x.b_pnl_usdc, x.b_cost_usdc, x.b_settled_entries, x.b_pending_entries, `双桶兜底车道 ${x.b_entries} 笔`); }},
      {th:['title="偏移/辅助线（早盘A＋双桶兜底）合计盈亏与 ROI（悬停看 A/B 笔数、命中与 0 桶对照）"', "A+B合"],
        td:r=>{
          const x=obsOf(r.station);
          const extra = `偏移/辅助线 ${x.wins}/${x.settled_entries} · 早盘A ${x.a_entries}/双桶兜底 ${x.b_entries}${x.zone0_controls ? ` · 0桶对照 ${x.zone0_controls}${x.zone0_roi!=null?" ("+lpct(x.zone0_roi)+")":""}` : ""}`;
          return pnlCell(x.pnl_usdc, x.cost_usdc, x.settled_entries, x.pending_entries, extra);
        }},
      {th:['title="众数桶车道（seb_edge_stop：纯P1单/双桶+止损）已结算盈亏与 ROI（悬停看笔数与命中）"', "众数桶"],
        td:r=>{
          const y=hybOf(r.station);
          return pnlCell(y.pnl_usdc, y.cost_usdc, y.settled_entries, y.pending_entries, `众数桶车道 ${y.wins}/${y.settled_entries} · ${y.entries} 笔`);
        }},
      {th:['title="该站总盈亏与总 ROI（早盘偏移A / 双桶兜底车道 ＋ 众数桶车道合并）"', "总盈亏"],
        td:r=>{
          const x=obsOf(r.station), y=hybOf(r.station);
          const pnl = Number(x.pnl_usdc||0) + Number(y.pnl_usdc||0);
          const cost = Number(x.cost_usdc||0) + Number(y.cost_usdc||0);
          const settled = Number(x.settled_entries||0) + Number(y.settled_entries||0);
          const pending = Number(x.pending_entries||0) + Number(y.pending_entries||0);
          const extra = `总计（A/B ${(x.pnl_usdc>=0?"+":"")}${Number(x.pnl_usdc||0).toFixed(2)} + 众数桶 ${(y.pnl_usdc>=0?"+":"")}${Number(y.pnl_usdc||0).toFixed(2)}）`;
          return pnlCell(pnl, cost, settled, pending, extra, true);
        }},
    ]],
    [shrSlot
      ? `三线真值命中（${shrShortLabel}${shrWinShort ? " · " + h(shrWinShort) : ""}）<span class="lc-grp-pill">命中</span>`
      : `三线真值命中（重算中…）<span class="lc-grp-pill">命中</span>`, [
      {th:[shrSlot
        ? `title="【命中率】P0 盘前众数桶命中率（同帧 SEB 热力进度 ${shrSlotLabel}${shrWinShort ? " · 近" + shrWinShort : ""}）；下排 命中/站日，右标为近3天变化（骤降≥25点标红）"`
        : 'title="【命中率】P0 盘前众数桶命中率（后台重算中，完成后自动显示）"', "P0"],
        td:r=>shrSlot ? shrHitCell(shrBySt[r.station], r.station, "p0", "P0 命中率", false) : shrPendingCell},
      {th:[shrSlot
        ? 'title="【命中率】P_seb 物理层众数桶命中率；≥8日且较 P0 跌 >15 点标红"'
        : 'title="【命中率】P_seb 物理层众数桶命中率（后台重算中，完成后自动显示）"', "P_seb"],
        td:r=>shrSlot ? shrHitCell(shrBySt[r.station], r.station, "pseb", "P_seb 命中率", false) : shrPendingCell},
      {th:[shrSlot
        ? 'title="【命中率】P1 融合众数桶命中率；≥8日且较 P_seb 跌 >15 点标红；点击跳看单站曲线"'
        : 'title="【命中率】P1 融合众数桶命中率（后台重算中，完成后自动显示）"', "P1"],
        td:r=>shrSlot ? shrHitCell(shrBySt[r.station], r.station, "p1", "P1 命中率", true) : shrPendingCell},
    ]],
    [shrSlot
      ? `三线分布 LS（${shrShortLabel}${shrWinShort ? " · " + h(shrWinShort) : ""}）<span class="lc-grp-pill var">概率校准</span>`
      : `三线分布 LS（重算中…）<span class="lc-grp-pill var">概率校准</span>`, [
      {th:[shrSlot
        ? `title="【概率校准】P0 盘前整条概率分布 LogScore（NLL = -ln P0(真值)，同帧 ${shrSlotLabel}，越小越准；右标为近3天趋势变化）"`
        : 'title="【概率校准】P0 分布 LogScore（后台重算中，完成后自动显示）"', "P0_LS"],
        td:r=>shrSlot ? shrLsCell(shrLsBySt[r.station], "p0", "P0", false, r.station) : shrPendingCell},
      {th:[shrSlot
        ? `title="【概率校准】P_seb 物理层 LogScore（同帧严格可比）；当前窗较 P0 劣化 > +${_winLsReg.toFixed(2)} 标红（按样本量缩放）"`
        : 'title="【概率校准】P_seb 分布 LogScore（后台重算中，完成后自动显示）"', "P_seb_LS"],
        td:r=>shrSlot ? shrLsCell(shrLsBySt[r.station], "pseb", "P_seb", false, r.station) : shrPendingCell},
      {th:[shrSlot
        ? `title="【概率校准】P1 融合层 LogScore（同帧严格可比）；当前窗较 P_seb 显著劣化 > +${_winLsReg.toFixed(2)}（已排除 P1 仍大幅优于 P0 的善意回拉）或高出全队中位 > +${_winLsTail.toFixed(2)} 标红（按样本量缩放）"`
        : 'title="【概率校准】P1 分布 LogScore（后台重算中，完成后自动显示）"', "P1_LS"],
        td:r=>shrSlot ? shrLsCell(shrLsBySt[r.station], "p1", "P1", false, r.station) : shrPendingCell},
    ]],
    [`均值偏差（${shrWinShort ? h(shrWinShort) : calWindowLabel}）<span class="lc-grp-pill mean">均值</span>`, [
      {th:[`title="【均值类】上排：P1 偏差 = 真值 − P1 分布均值（正＝偏冷，负＝偏暖；当前窗 |偏|≥${_winBiasTh.toFixed(2)}° 标红，按样本量标准误缩放）＋近3天趋势箭头；下排：P1 MAE（当前窗 ≥${_winMaeTh.toFixed(2)}° 标红，随同帧 τ 中位与样本量自适应）＋近3天趋势箭头"`, "P1偏/MAE"],
        td:r=>p1BiasMaeCell(p1BiasMaeOf(r.station, false))},
      {th:['title="【均值类】当前窗口内已结算订单桶中点 − 真值桶中点（正＝买高/偏暖，负＝买低/偏冷）＋近3天趋势箭头；下排为腿数与均值（≥5腿且|均值|≥1.00°标红）"', "单偏°"],
        td:r=>{
          const ow = orderOffsetWindowOf(r.station);
          return orderTruthRangeCell(ow.cur.lo, ow.cur.hi, ow.cur.ds, ow.cur.n, `${r.station_label||r.station}`, false, ow.deltaMean, ow.trendTip);
        }},
    ]],
    [`方差与分歧（${shrWinShort ? h(shrWinShort) : "实时"}）<span class="lc-grp-pill var">方差/分歧</span>`, [
      {th:['title="【方差类】当前窗口内已结算订单偏移方差 σ²（°C²，越小越稳）＋近3天趋势箭头；下排为标准差 σ（≥5腿且 σ²≥1.80 标红）"', "偏方差"],
        td:r=>{
          const ow = orderOffsetWindowOf(r.station);
          return orderTruthVarCell(ow.cur.ds, ow.cur.sq, ow.cur.n, `${r.station_label||r.station}`, false, ow.deltaVar, ow.trendTip);
        }},
      {th:['title="【分歧/方差类】当前窗口内多模温度分歧度均值（°C，≥0.90°黄、≥1.50°红）＋近3天趋势箭头；下排为 Stage-A sc4 动态不确定度乘数 ×（悬停可看今日实时 shape_spread_c）"', "分歧°"],
        td:r=>{
          const shrRow = shrBySt[r.station];
          const winSp = (shrRow && shrRow.spread_c != null) ? Number(shrRow.spread_c) : null;
          const liveSp = r.shape_spread_c != null ? Number(r.shape_spread_c) : null;
          const sp = winSp != null ? winSp : liveSp;
          const sc4 = r.shape_spread_sc4 != null ? Number(r.shape_spread_sc4) : null;
          if(sp == null) return ['class="mono muted" data-sort="-999"', sc4 != null ? `—<br><span style="font-size:10px">w=${sc4.toFixed(2)}</span>` : "—"];
          const mult = sc4 != null ? Math.exp(sc4 * Math.max(0, sp)) : (r.shape_spread_mult != null ? Number(r.shape_spread_mult) : null);
          const spCmp = winSp != null ? shrCompareRecent3Metric(r.station, "spread_c", false) : null;
          const arrow = spCmp ? metricDeltaBadge(spCmp.delta, {
            minAbs: 0.04, digits: 2,
            badIf: d => d >= 0.30 && spCmp.v3 >= ANOM.spreadWarnC,
          }) : "";
          const isBad = sp >= ANOM.spreadC;
          const isWarn = !isBad && sp >= ANOM.spreadWarnC;
          const sub = mult != null ? `×${mult.toFixed(2)}` : (sc4 != null ? `w=${sc4.toFixed(2)}` : "");
          const cmpTip = spCmp ? ` · 近3天 ${spCmp.v3.toFixed(2)}°（较${spCmp.baseLabel} ${spCmp.delta >= 0 ? "+" : ""}${spCmp.delta.toFixed(2)}°）` : "";
          const liveTip = (winSp != null && liveSp != null) ? ` · 今日实时 shape_spread=${liveSp.toFixed(2)}°C` : "";
          const tip = `${r.station_label||r.station} · ${winSp != null ? `近${shrWinShort || "窗"}多模分歧均值` : "实时 shape_spread_c"} ${sp.toFixed(3)}°C${cmpTip}${liveTip}${sc4!=null?` · sc4=${sc4.toFixed(3)}`:""}${mult!=null?` · 动态尺度 ×${mult.toFixed(3)}`:""}`;
          return [`class="mono${isBad ? " lc-bad" : ""}" data-sort="${sp.toFixed(4)}" title="${h(tip)}"`,
            `<span class="${isWarn ? "down" : ""}">${sp.toFixed(2)}°</span>${arrow}${sub?`<br><span class="muted" style="font-size:10px">${sub}</span>`:""}`];
        }},
      {th:['title="【方差/宽度类】同帧定格 τ 下 Stage-A 条件尺度参数 σ_fut 窗口均值（°C，越小越收敛锐利）＋近3天趋势箭头；下排为相对同帧条件盘前 P0 标准差倍数 ×P0（悬停查看今日实时 σ_fut 与锁顶率）"', "σ_fut"],
        td:r=>{
          const shrRow = shrBySt[r.station];
          const winSf = (shrRow && shrRow.sigma_fut_c != null) ? Number(shrRow.sigma_fut_c) : null;
          const liveSf = r.sigma_fut_c != null && Number.isFinite(Number(r.sigma_fut_c)) ? Number(r.sigma_fut_c) : null;
          const sf = winSf != null ? winSf : liveSf;
          if(sf == null || !Number.isFinite(sf)) return ['class="mono muted" data-sort="-999"', "—"];
          const winRat = (shrRow && shrRow.sigma_fut_p0_ratio != null) ? Number(shrRow.sigma_fut_p0_ratio) : null;
          const sp0 = r.sigma_p0_c != null && Number.isFinite(Number(r.sigma_p0_c)) ? Number(r.sigma_p0_c) : null;
          const liveRat = r.sigma_fut_p0_ratio != null && Number.isFinite(Number(r.sigma_fut_p0_ratio))
            ? Number(r.sigma_fut_p0_ratio)
            : (liveSf != null && sp0 != null && sp0 > 1e-6 ? liveSf / sp0 : null);
          const ratio = winSf != null ? winRat : liveRat;
          const pLock = r.p_peak_locked != null && Number.isFinite(Number(r.p_peak_locked)) ? Number(r.p_peak_locked) : null;
          const locked = winSf == null && pLock != null && pLock >= 0.85;
          const sfCmp = winSf != null ? shrCompareRecent3Metric(r.station, "sigma_fut_c", false) : null;
          const arrow = sfCmp ? metricDeltaBadge(sfCmp.delta, {minAbs: 0.04, digits: 2, badIf: d => d >= 0.25}) : "";
          const isBad = !locked && sf >= ANOM.sigFutMinC && (ratio != null ? ratio >= ANOM.sigFutRatioBad : sf >= 2.20);
          const isWarn = !isBad && !locked && sf >= 1.10 && ratio != null && ratio >= ANOM.sigFutRatioWarn;
          const isTight = !locked && sf <= 0.75 && (ratio == null || ratio <= 0.90);
          const sub = locked
            ? `锁${Math.round(100 * pLock)}%`
            : (ratio != null ? `${ratio.toFixed(2)}×P0` : "");
          const cmpTip = sfCmp ? `近3天 ${sfCmp.v3.toFixed(2)}°（较${sfCmp.baseLabel} ${sfCmp.delta >= 0 ? "+" : ""}${sfCmp.delta.toFixed(2)}°）` : "";
          const liveTip = (winSf != null && liveSf != null)
            ? `今日实时 σ_fut=${liveSf.toFixed(2)}°C${pLock != null ? `（封顶率 ${(100 * pLock).toFixed(0)}%）` : ""}`
            : "";
          const tip = [
            `${r.station_label||r.station} · ${winSf != null ? `近${shrWinShort || "窗"}(${shrShortLabel}) σ_fut均值` : "实时 σ_fut"}=${sf.toFixed(3)}°C`,
            ratio != null ? `${ratio.toFixed(2)}×P0` : "",
            cmpTip,
            liveTip,
            isBad ? "⚠ 信息反常增熵（未锁顶盘中物理显著宽于盘前 P0）" : "",
          ].filter(Boolean).join(" · ");
          const valCls = isWarn ? "down" : (isTight ? "up" : "");
          return [`class="mono${isBad ? " lc-bad" : ""}" data-sort="${sf.toFixed(4)}" title="${h(tip)}"`,
            `<span${valCls ? ` class="${valCls}"` : ""}>${sf.toFixed(2)}°</span>${arrow}${sub?`<br><span class="muted" style="font-size:10px">${sub}</span>`:""}`];
        }},
    ]],
  ];
  // Problem scanner: aggregate per-station issues, rank severity, and surface Top 5 with concrete diagnosis & next checks.
  const anomStations = new Set();
  const stDiagList = [];
  stationRows.forEach(r => {
    const sid = r.station;
    const lbl = r.station_label || "";
    const probs = [];
    const checks = new Set();
    let score = 0;
    let modelIssue = false;
    let orderIssue = false;
    let hasBias = false;
    let lsTailFlag = false;
    const ls = shrLsBySt[sid];
    if(ls && ls.n >= 3){
      const dS = ls.pseb_ls - ls.p0_ls;
      const d1 = ls.p1_ls - ls.pseb_ls;
      const regTh = anomLsRegress(ls.n);
      const tailTh = anomLsTailGap(ls.n);
      if(dS > regTh){
        modelIssue = true; score += 3 + dS * 10;
        probs.push(`P_seb比P0劣化 +${dS.toFixed(2)}`);
        checks.add("查Stage-A物理算子/门控");
      }
      if(isP1RegressBad(ls, regTh, tailTh)){
        modelIssue = true; score += 3 + d1 * 10;
        probs.push(`P1比P_seb劣化 +${d1.toFixed(2)}`);
        checks.add("查Stage-B融合权重");
      }
      if(p1LsMedian != null && ls.p1_ls - p1LsMedian > tailTh){
        modelIssue = true; lsTailFlag = true; score += 2 + (ls.p1_ls - p1LsMedian) * 5;
        probs.push(`P1_LS尾高 ${ls.p1_ls.toFixed(2)}`);
      }
    }
    const shrR = shrBySt[sid];
    if(shrR && Number(shrR.n || 0) >= ANOM.hitMinN){
      if(shrR.pseb_hit != null && shrR.p0_hit != null && Number(shrR.pseb_hit) < Number(shrR.p0_hit) - ANOM.hitDrop){
        const dp = 100 * (Number(shrR.p0_hit) - Number(shrR.pseb_hit));
        modelIssue = true; score += 1.2 + dp / 20;
        probs.push(`P_seb命中跌${dp.toFixed(0)}点`);
        checks.add("查Stage-A物理算子/门控");
      }
      if(shrR.p1_hit != null && shrR.pseb_hit != null && Number(shrR.p1_hit) < Number(shrR.pseb_hit) - ANOM.hitDrop){
        const dp = 100 * (Number(shrR.pseb_hit) - Number(shrR.p1_hit));
        modelIssue = true; score += 1.2 + dp / 20;
        probs.push(`P1命中跌${dp.toFixed(0)}点`);
        checks.add("查Stage-B融合权重");
      }
    }
    const p1c = p1BiasMaeOf(sid, false);
    const minDiagDays = shrEditionKey === "d3" ? 3 : 5;
    const p1cDays = Number((p1c && p1c.station_days) || 0);
    const biasTh = anomBiasAbsC(p1cDays || _winRefN);
    const maeTh = anomMaeC(p1cDays || _winRefN);
    if(p1c && p1c.bias_c != null && p1cDays >= minDiagDays && Math.abs(Number(p1c.bias_c)) >= biasTh){
      const bv = Number(p1c.bias_c);
      modelIssue = true; hasBias = true; score += 2 + Math.abs(bv) * 3;
      probs.push(`系统${bv >= 0 ? "偏冷" : "偏暖"} ${bv >= 0 ? "+" : ""}${bv.toFixed(2)}°`);
      checks.add("查局地冷暖偏置/先验锚点");
    }
    if(p1c && p1c.mae_c != null && p1cDays >= minDiagDays && Number(p1c.mae_c) >= maeTh){
      const mv = Number(p1c.mae_c);
      modelIssue = true; score += 1 + mv;
      probs.push(`MAE偏大 ${mv.toFixed(2)}°`);
      checks.add("查P0先验精度与天气型");
    }
    if(lsTailFlag && !hasBias) checks.add("中心无明显偏，查尾部/方差校准");
    else if(lsTailFlag) checks.add("查先验与尾部校准");
    const owDiag = orderOffsetWindowOf(sid);
    if(owDiag.cur.n >= ANOM.ordMinN){
      const om = owDiag.cur.mean;
      const ov = owDiag.cur.variance;
      if(om != null && Math.abs(om) >= ANOM.ordMeanC){
        orderIssue = true; score += 1.5 + Math.abs(om);
        probs.push(`实盘${om >= 0 ? "买高" : "买低"} ${om >= 0 ? "+" : ""}${om.toFixed(1)}°`);
      }
      if(ov != null && ov >= ANOM.ordVarC2){
        orderIssue = true; score += 1.5 + (ov - ANOM.ordVarC2) * 1.5;
        probs.push(`下单飘 σ²=${ov.toFixed(2)}`);
      }
    }
    const winSfDiag = (shrR && shrR.sigma_fut_c != null && Number.isFinite(Number(shrR.sigma_fut_c))) ? Number(shrR.sigma_fut_c) : null;
    const liveSfDiag = (r.sigma_fut_c != null && Number.isFinite(Number(r.sigma_fut_c))) ? Number(r.sigma_fut_c) : null;
    const sfv = winSfDiag != null ? winSfDiag : liveSfDiag;
    if(sfv != null){
      const pLk = (winSfDiag == null && r.p_peak_locked != null && Number.isFinite(Number(r.p_peak_locked))) ? Number(r.p_peak_locked) : 0;
      const rat = winSfDiag != null
        ? ((shrR && shrR.sigma_fut_p0_ratio != null && Number.isFinite(Number(shrR.sigma_fut_p0_ratio))) ? Number(shrR.sigma_fut_p0_ratio) : null)
        : ((r.sigma_fut_p0_ratio != null && Number.isFinite(Number(r.sigma_fut_p0_ratio))) ? Number(r.sigma_fut_p0_ratio) : null);
      if(pLk < 0.85 && sfv >= ANOM.sigFutMinC && (rat != null ? rat >= ANOM.sigFutRatioBad : sfv >= 2.20)){
        modelIssue = true; score += 2.5 + (rat != null ? rat : sfv);
        probs.push(`盘中增熵宽 ${sfv.toFixed(2)}°${rat != null ? `(${rat.toFixed(2)}×P0)` : ""}`);
        checks.add("查Stage-A尺度放宽因子/sc4");
      }
    }
    if(orderIssue){
      checks.add(modelIssue ? "复核入场时机与偏置传导" : "模型本身正常，优先查盘口/时机/止损");
    }
    if(probs.length){
      anomStations.add(sid);
      stDiagList.push({sid, lbl, score, probs, checks: [...checks].slice(0, 2)});
    }
  });
  stDiagList.sort((a, b) => b.score - a.score);
  const top5Issues = stDiagList.slice(0, 5);
  const top5RowsHtml = top5Issues.map((it, idx) => `<div class="lc-issue-row">
    <span class="lc-issue-rank">#${idx + 1}</span>
    <button type="button" class="lc-issue-st lc-issue-row-st" onclick="sdJumpToStation('${h(it.sid)}')" title="点击跳转 ${h(it.sid)} 站点看板">${h(it.sid)}${it.lbl ? ` ${h(it.lbl)}` : ""}</button>
    <span class="lc-issue-probs">${it.probs.map(p => h(p)).join(" · ")}</span>
    <span class="lc-issue-hint">→ 排查：${it.checks.map(c => h(c)).join("；")}</span>
  </div>`).join("");

  // Aggregate unbarred "建议封禁" & "观察预警" + barred "维持禁 / 回暖待验" summary strip.
  const openBarRecs = Object.values(barRecBySt)
    .filter(x => !barred.has(x.sid) && x.rawTier === "bar")
    .sort((a, b) => b.pts - a.pts);
  const barRecStations = new Set(openBarRecs.map(x => x.sid));
  const barRecSummaryInner = lcBuildBarRecStripInner(barRecBySt, barred);
  const barRecSummaryHtml = `<div class="lc-rec-strip" id="lc-rec-strip-box"${barRecSummaryInner ? "" : " hidden"}>${barRecSummaryInner}</div>`;

  const issueBar = `<div class="lc-issue-bar${(anomStations.size || openBarRecs.length) ? " has-bad" : ""}">
    <div class="lc-issue-hd">
      <b style="font-size:12px">${anomStations.size ? "问题速览 · Top 5" : "状态"}</b>
      ${anomStations.size
        ? `<span class="muted" style="font-size:11px">共 ${anomStations.size} 站命中异常（按严重度排序，仅列前 ${top5Issues.length}）</span>`
        : `<span class="lc-issue-chip ok">当前无超阈值红标站</span>`}
      <span style="margin-left:auto;display:inline-flex;gap:6px;flex-wrap:wrap">
        <button type="button" id="lc-barrec-filter-btn" class="lc-anom-btn lc-barrec-btn${barRecOnlyOn && openBarRecs.length ? " on" : ""}"${openBarRecs.length ? "" : " hidden"} onclick="lcToggleBarRecOnly(this)" title="表格仅显示当前尚未封禁但触发多维共振「建议封禁」的站点">只看建议封禁 (${openBarRecs.length})</button>
        ${anomStations.size
          ? `<button type="button" class="lc-anom-btn${anomOnlyOn ? " on" : ""}" onclick="lcToggleAnomOnly(this)" title="表格仅显示命中任意红标异常（不含瞬时天气分歧）的站点">只看异常站 (${anomStations.size})</button>`
          : ""}
      </span>
    </div>
    ${barRecSummaryHtml}
    ${top5RowsHtml ? `<div class="lc-issue-list">${top5RowsHtml}</div>` : ""}
  </div>`;
  const legendBlock = `<details class="lc-legend">
    <summary>指标分类说明与标红规则（命中率 / 概率校准 / 均值 / 方差与分歧）</summary>
    <div class="lc-legend-grid">
      <div class="lc-legend-box hit">
        <b>🎯 命中率类（同帧 ${h(shrShortLabel)}，看猜得准不准）</b>
        <ul>
          <li><b>P0 / P_seb / P1</b>：盘前 / 物理核 / 融合层的众数桶命中率；下排为 命中/站日，右标为近 3 天变化。</li>
          <li>标红：下游比上游跌 <code>&gt;15 点</code>（≥8日，避开单日翻转噪声），或近 3 天骤降 <code>≥25 点</code>。</li>
        </ul>
      </div>
      <div class="lc-legend-box var">
        <b>📐 概率校准（LS）与方差/分歧（σ² · 分歧° · σ_fut，随 3/7/15天 联动＋近3天箭头）</b>
        <ul>
          <li><b>P0_LS / P_seb_LS / P1_LS（概率校准，单位 nats）</b>：同帧负对数似然 <code>-ln P(真值)</code>，越小越准——<b>不是纯方差</b>，而是中心＋方差＋尾部的总账；默认近 15 天（右标附带近 3 天变化箭头），随右上角统计窗口与 τ 下拉框联动。标红按样本量标准误自适应（当前窗：下游劣化 <code>&gt;+${_winLsReg.toFixed(2)}</code> 且排除 P1 仍保留 ≥50% 物理核改善的善意回拉，或 P1_LS 高出全队中位 <code>&gt;+${_winLsTail.toFixed(2)}</code>；15 天基线为 <code>+0.05 / +0.35</code>）。</li>
          <li><b>偏方差（纯方差，单位 °C²）</b>：窗口内已结算订单偏移方差 σ²（下排标准差 σ，右标近 3 天变化）；≥5 腿且 <code>σ²≥1.80</code> 标红（全队均值约 1.22）。</li>
          <li><b>分歧°（输入端分歧，单位 °C）</b>：窗口内多模温度分歧度均值（下排 ×m 为动态放宽倍数，右标近 3 天变化，悬停看今日实时 <code>shape_spread_c</code>）；≥0.90° 黄、<code>≥1.50°</code> 红。</li>
          <li><b>σ_fut（条件尺度，单位 °C）</b>：同帧定格 τ 下 Stage-A 盘中物理条件尺度窗口均值（越小越锐利；下排 <code>×P0</code> 为相对同帧盘前标准差倍数，右标近 3 天变化）；<code>≥1.35° &amp; ≥1.35×P0</code> 标红（信息反常增熵）。</li>
        </ul>
      </div>
      <div class="lc-legend-box mean">
        <b>⚖️ 均值类（${h(shrWinShort ? "近" + shrWinShort : calWindowLabel)}，看中心有没有单边偏＋近3天箭头）</b>
        <ul>
          <li><b>P1偏/MAE</b>：上排 <code>真值 − P1分布均值</code>（<b>正＝模型偏冷，负＝偏暖</b>）＋近 3 天趋势箭头；下排平均绝对误差 MAE＋近 3 天趋势箭头。标红按样本量与同帧 τ 中位自适应（当前窗：<code>|偏|≥${_winBiasTh.toFixed(2)}°</code> 或 <code>MAE≥${_winMaeTh.toFixed(2)}°</code>；15 天基线 <code>0.30° / 0.80°</code>）。</li>
          <li><b>单偏°</b>：窗口内 <code>订单桶 − 真值桶</code>（<b>符号与 P1偏 相反！正＝买高，负＝买低</b>）＋近 3 天趋势箭头；下排为腿数与均值。≥5 腿且 <code>|均值|≥1.00°</code> 标红。</li>
          <li><b>诊断口诀</b>：P1_LS 差但 P1偏 小 → 尾部/方差失准；P1偏 大且单偏反号 → 系统性冷暖偏；仅偏方差大 → 执行/时机问题。</li>
          <li><b>闸门封禁建议徽章</b>：综合 ①实盘盈亏 ②15d校准LS与近7/3d恶化 ③众数命中 ④均值与单偏 ⑤偏方差与尺度 五维交叉裁定——<b>建议禁</b>＝未禁且 ≥3 维异常或实盘深亏＋模型失准共振（净盈利站免封）；<b>观察</b>＝模型尚可仅执行侧波动；<b>维持禁 / 回暖待验</b>＝已禁站病灶仍在 / 近 7 日 P1_LS 与 MAE 已回落达标。</li>
        </ul>
      </div>
    </div>
  </details>`;
  const cell = (tag, [attrs, content], edge) => {
    let a = String(attrs||"");
    if(edge) a = a.includes('style="') ? a.replace('style="', 'style="border-left:1px solid var(--line);') : `${a} ${EDGE}`;
    return `<${tag}${a?" "+a:""}>${content}</${tag}>`;
  };
  const UNTITLED_GROUPS = new Set(["站点与开关"]);
  const groupHead = COLUMN_GROUPS.map(([name, cols], gi) =>
    `<th colspan="${cols.length}" class="muted lc-grp-tag" style="text-align:center;font-weight:normal${gi?";border-left:1px solid var(--line)":""}">${UNTITLED_GROUPS.has(name)?"":name}</th>`).join("");
  const columnHead = COLUMN_GROUPS.flatMap(([_, cols], gi) =>
    cols.map((c, ci) => cell("th", c.th, gi>0 && ci===0))).join("");
  const rows = stationRows.map(r=>{
    const cls = [
      barred.has(r.station) ? "muted" : "",
      anomStations.has(r.station) ? "lc-anom" : "",
      barRecStations.has(r.station) ? "lc-bar-rec" : "",
    ].filter(Boolean).join(" ");
    return `<tr${cls ? ` class="${cls}"` : ""}>${
      COLUMN_GROUPS.flatMap(([_, cols], gi) =>
        cols.map((c, ci) => cell("td", c.td(r), gi>0 && ci===0))).join("")}</tr>`;
  }).join("");
  // Fleet totals for the 站点闸门 footer & top summary bar (obs_vs_fc_shift + seb_edge_stop).
  const tot = {
    obs_entries:0, obs_set:0, obs_pend:0, obs_wins:0, obs_cost:0, obs_pnl:0,
    a_set:0, a_pend:0, a_cost:0, a_pnl:0, b_set:0, b_pend:0, b_cost:0, b_pnl:0,
    hyb_entries:0, hyb_set:0, hyb_pend:0, hyb_wins:0, hyb_cost:0, hyb_pnl:0,
    ot_n:0, ot_min:null, ot_max:null, ot_diff_sum:0, ot_sq_sum:0,
    sp_n:0, sp_sum:0, sp_mult_n:0, sp_mult_sum:0,
    sf_n:0, sf_sum:0, sf_rat_n:0, sf_rat_sum:0,
  };
  stationRows.forEach(r => {
    if(r.shape_spread_c != null && Number.isFinite(Number(r.shape_spread_c))){ tot.sp_n += 1; tot.sp_sum += Number(r.shape_spread_c); }
    if(r.shape_spread_mult != null && Number.isFinite(Number(r.shape_spread_mult))){ tot.sp_mult_n += 1; tot.sp_mult_sum += Number(r.shape_spread_mult); }
    if(r.sigma_fut_c != null && Number.isFinite(Number(r.sigma_fut_c))){
      tot.sf_n += 1;
      tot.sf_sum += Number(r.sigma_fut_c);
      const pLk = r.p_peak_locked != null && Number.isFinite(Number(r.p_peak_locked)) ? Number(r.p_peak_locked) : 0;
      if(pLk < 0.85 && r.sigma_fut_p0_ratio != null && Number.isFinite(Number(r.sigma_fut_p0_ratio))){
        tot.sf_rat_n += 1;
        tot.sf_rat_sum += Number(r.sigma_fut_p0_ratio);
      }
    }
    const x = obsOf(r.station), y = hybOf(r.station);
    tot.obs_entries += Number(x.entries||0); tot.obs_set += Number(x.settled_entries||0); tot.obs_pend += Number(x.pending_entries||0);
    tot.obs_wins += Number(x.wins||0); tot.obs_cost += Number(x.cost_usdc||0); tot.obs_pnl += Number(x.pnl_usdc||0);
    tot.a_set += Number(x.a_settled_entries||0); tot.a_pend += Number(x.a_pending_entries||0); tot.a_cost += Number(x.a_cost_usdc||0); tot.a_pnl += Number(x.a_pnl_usdc||0);
    tot.b_set += Number(x.b_settled_entries||0); tot.b_pend += Number(x.b_pending_entries||0); tot.b_cost += Number(x.b_cost_usdc||0); tot.b_pnl += Number(x.b_pnl_usdc||0);
    tot.hyb_entries += Number(y.entries||0); tot.hyb_set += Number(y.settled_entries||0); tot.hyb_pend += Number(y.pending_entries||0);
    tot.hyb_wins += Number(y.wins||0); tot.hyb_cost += Number(y.cost_usdc||0); tot.hyb_pnl += Number(y.pnl_usdc||0);
    tot.ot_n += Number(x.order_truth_n||0) + Number(y.order_truth_n||0);
    tot.ot_diff_sum += Number(x.order_truth_diff_sum_c||0) + Number(y.order_truth_diff_sum_c||0);
    tot.ot_sq_sum += Number(x.order_truth_sq_sum_c||0) + Number(y.order_truth_sq_sum_c||0);
    [x.order_truth_min_c, y.order_truth_min_c].forEach(v => { if(v != null) tot.ot_min = tot.ot_min == null ? Number(v) : Math.min(tot.ot_min, Number(v)); });
    [x.order_truth_max_c, y.order_truth_max_c].forEach(v => { if(v != null) tot.ot_max = tot.ot_max == null ? Number(v) : Math.max(tot.ot_max, Number(v)); });
  });
  const allEntries = tot.obs_entries + tot.hyb_entries;
  const allSettled = tot.obs_set + tot.hyb_set;
  const allPending = tot.obs_pend + tot.hyb_pend;
  const allWins = tot.obs_wins + tot.hyb_wins;
  const allHitRate = allSettled > 0 ? allWins / allSettled : null;
  const allCost = tot.obs_cost + tot.hyb_cost;
  const allPnl = tot.obs_pnl + tot.hyb_pnl;
  const allRoi = allCost > 0 ? allPnl / allCost : null;
  const fleetOrderDaily = [];
  stationRows.forEach(r => {
    const x = obsOf(r.station), y = hybOf(r.station);
    if(Array.isArray(x.order_truth_by_day)) fleetOrderDaily.push(...x.order_truth_by_day);
    if(Array.isArray(y.order_truth_by_day)) fleetOrderDaily.push(...y.order_truth_by_day);
  });
  const fleetOrderFb = {
    n: tot.ot_n, ds: tot.ot_diff_sum, sq: tot.ot_sq_sum, lo: tot.ot_min, hi: tot.ot_max,
    mean: tot.ot_n > 0 ? tot.ot_diff_sum / tot.ot_n : null,
    variance: tot.ot_n > 0 ? Math.max(0, tot.ot_sq_sum / tot.ot_n - (tot.ot_diff_sum / tot.ot_n) ** 2) : null,
  };
  const fleetOw = _buildOrderOffsetWindow(fleetOrderDaily.length ? fleetOrderDaily : null, fleetOrderFb);
  const fleetSm = (shrSlot && shrSlot.summary) || {};
  const fleetSpCmp = fleetSm.spread_c != null ? shrCompareRecent3Metric("", "spread_c", true) : null;
  const fleetSfCmp = fleetSm.sigma_fut_c != null ? shrCompareRecent3Metric("", "sigma_fut_c", true) : null;
  const fleetSpVal = fleetSm.spread_c != null ? Number(fleetSm.spread_c) : (tot.sp_n > 0 ? tot.sp_sum / tot.sp_n : null);
  const fleetSfVal = fleetSm.sigma_fut_c != null ? Number(fleetSm.sigma_fut_c) : (tot.sf_n > 0 ? tot.sf_sum / tot.sf_n : null);
  const fleetSfRat = fleetSm.sigma_fut_p0_ratio != null ? Number(fleetSm.sigma_fut_p0_ratio) : (tot.sf_rat_n > 0 ? tot.sf_rat_sum / tot.sf_rat_n : null);
  const archCount = new Set(stationRows.map(archKeyOf).filter(k => ARCH_CLUSTER_META[k])).size;
  const footCells = [
    ['class="mono"', `合计 (${stationRows.length}站)`],
    ['class="muted"', archCount ? `${archCount}簇` : "—"],
    ['class="muted"', "—"],
    totHitCell({settled_entries:tot.obs_set, pending_entries:tot.obs_pend, wins:tot.obs_wins}, {settled_entries:tot.hyb_set, pending_entries:tot.hyb_pend, wins:tot.hyb_wins}),
    pnlCell(tot.a_pnl, tot.a_cost, tot.a_set, tot.a_pend, "全队早盘偏移A"),
    pnlCell(tot.b_pnl, tot.b_cost, tot.b_set, tot.b_pend, "全队双桶兜底车道"),
    pnlCell(tot.obs_pnl, tot.obs_cost, tot.obs_set, tot.obs_pend, "全队偏移/辅助线合计"),
    pnlCell(tot.hyb_pnl, tot.hyb_cost, tot.hyb_set, tot.hyb_pend, "全队众数桶车道合计"),
    pnlCell(allPnl, allCost, allSettled, allPending, "站点闸门总计（A/B＋众数桶车道）", true),
    ...(shrSlot ? (() => {
      const sm = shrSlot.summary || {};
      const fRow = {
        n: sm.station_days,
        p0_hit: sm.p0_hit, pseb_hit: sm.pseb_hit, p1_hit: sm.p1_hit,
        p0_prob: sm.p0_prob, pseb_prob: sm.pseb_prob, p1_prob: sm.p1_prob,
      };
      return [
        shrHitCell(fRow, "", "p0", "全队 P0 命中率", false, shrRecent3OfFleet("p0", sm.p0_hit)),
        shrHitCell(fRow, "", "pseb", "全队 P_seb 命中率", false, shrRecent3OfFleet("pseb", sm.pseb_hit)),
        shrHitCell(fRow, "", "p1", "全队 P1 命中率", false, shrRecent3OfFleet("p1", sm.p1_hit)),
        shrLsCell(shrLsFleet, "p0", "全队 P0", true),
        shrLsCell(shrLsFleet, "pseb", "全队 P_seb", true),
        shrLsCell(shrLsFleet, "p1", "全队 P1", true),
      ];
    })() : [shrPendingFootCell, shrPendingCell, shrPendingCell, shrPendingFootCell, shrPendingCell, shrPendingCell]),
    p1BiasMaeCell(p1BiasMaeOf("", true), true),
    orderTruthRangeCell(fleetOw.cur.lo, fleetOw.cur.hi, fleetOw.cur.ds, fleetOw.cur.n, "全队", true, fleetOw.deltaMean, fleetOw.trendTip),
    orderTruthVarCell(fleetOw.cur.ds, fleetOw.cur.sq, fleetOw.cur.n, "全队", true, fleetOw.deltaVar, fleetOw.trendTip),
    fleetSpVal != null
      ? [`class="mono" title="全队${shrWinShort ? `近${shrWinShort}` : ""}多模温度分歧均值${fleetSpCmp ? ` · 近3天 ${fleetSpCmp.v3.toFixed(2)}°（较${fleetSpCmp.baseLabel} ${fleetSpCmp.delta >= 0 ? "+" : ""}${fleetSpCmp.delta.toFixed(2)}°）` : ""}"`,
         `${fleetSpVal.toFixed(2)}°${fleetSpCmp ? metricDeltaBadge(fleetSpCmp.delta, {minAbs: 0.04, digits: 2}) : ""}<br><span class="muted" style="font-size:10px">${tot.sp_mult_n>0?`×${(tot.sp_mult_sum/tot.sp_mult_n).toFixed(2)}`:`${fleetSm.station_days||tot.sp_n}站日`}</span>`]
      : ['class="mono muted"', "—"],
    fleetSfVal != null
      ? [`class="mono" title="全队${shrWinShort ? `近${shrWinShort}(${shrShortLabel})` : ""} Stage-A σ_fut 均值${fleetSfCmp ? ` · 近3天 ${fleetSfCmp.v3.toFixed(2)}°（较${fleetSfCmp.baseLabel} ${fleetSfCmp.delta >= 0 ? "+" : ""}${fleetSfCmp.delta.toFixed(2)}°）` : ""}"`,
         `${fleetSfVal.toFixed(2)}°${fleetSfCmp ? metricDeltaBadge(fleetSfCmp.delta, {minAbs: 0.04, digits: 2}) : ""}<br><span class="muted" style="font-size:10px">${fleetSfRat!=null?`${fleetSfRat.toFixed(2)}×P0`:`${fleetSm.station_days||tot.sf_n}站日`}</span>`]
      : ['class="mono muted"', "—"],
  ];
  const groupEdges = new Set();
  { let _colOff = 0; COLUMN_GROUPS.forEach(([_, cols], gi) => { if(gi > 0) groupEdges.add(_colOff); _colOff += cols.length; }); }
  const footRow = `<tr>${footCells.map((c, idx) => cell("td", c, groupEdges.has(idx))).join("")}</tr>`;
  const CT = L.contracts || {};
  const authorised = CT.live_submit_authorized === true;
  const shrEditionSelect = shrEditions
    ? `<label class="muted" style="margin-left:auto;font-size:12px;display:inline-flex;align-items:center;gap:5px" title="切换三线真值命中、三线分布 LS、均值偏差、方差与分歧的统计窗口（3天 / 7天 / 15天，默认 3天）">统计窗口
        <select class="shr-sel" data-lc-shr-edition style="padding:2px 6px;font-size:12px">${shrWinOrder.filter(k => shrEditions[k]).map(k => {
          const ed = shrEditions[k];
          return `<option value="${h(k)}"${k === shrEditionKey ? " selected" : ""}>近 ${h(ed.label || k)}</option>`;
        }).join("")}</select></label>` : "";
  const shrSlotSelect = shrSlots.length > 1
    ? `<label class="muted" style="margin-left:${shrEditionSelect ? "6px" : "auto"};font-size:12px;display:inline-flex;align-items:center;gap:5px">三线命中定格
        <select class="shr-sel" data-lc-shr-slot style="padding:2px 6px;font-size:12px" title="切换本表三线真值命中率、三线分布 LS、P1偏/MAE、分歧° 与 σ_fut 列，以及下方每日曲线图的 SEB 热力升温进度 τ≤目标值 定格时刻">${shrSlots.map(s =>
          `<option value="${h(s.key)}"${shrSlot && s.key === shrSlot.key ? " selected" : ""}>${h(s.label)}</option>`
        ).join("")}</select></label>` : "";
  return `<h2>站点闸门与各站实盘明细（早盘偏移A / 双桶兜底车道 ＋ 众数桶车道）</h2>
  <p class="sub">统计 <b>早盘偏移A / 双桶兜底车道（obs_vs_fc_shift）</b> 与 <b>众数桶车道（seb_edge_stop）</b> 实盘盈亏，${shrSlot ? `同帧 <b>${h(shrSlotLabel)} 三线真值命中与分布 LS（P0 / P_seb / P1 · ${shrActiveEd ? h(shrActiveEd.label) : "现行代际"}）</b>，` : `同帧 <b>三线真值命中与分布 LS（后台重算中…）</b>，`}以及 <b>均值偏差（P1偏/MAE · 单偏°）</b> 与 <b>方差/分歧（偏方差 · 分歧° · σ_fut）</b>。执行模式 <span class="mono">${h(L.execution_mode||"—")}</span>，合同 <span class="mono">live_submit_authorized=${authorised?"true":"false"}</span>；暂停旗当前 ${L.submission_paused ? `<b style="color:var(--red)">在位（未发单）</b>` : "不在位（可发单）"}。</p>
  <div class="card" style="margin-top:12px">
    <div class="muted" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">站点闸门（${stationRows.length} 站）
      <button type="button" class="lc-bulk" data-bulk="waive_all" disabled
        onclick="lcBulk(this)"
        title="点击＝全部站一起开：放出所有禁入站、撤掉所有待观察、给全部站写豁免。一次写盘、一条审计。">✅ 一键全部开（豁免）</button>
      <button type="button" class="lc-bulk" data-bulk="bar_all" disabled
        onclick="lcBulk(this)"
        title="点击＝全部站一起禁入：每个站写一条操作者禁入裁定，同时撤掉所有豁免与待观察。一次写盘、一条审计。">⛔ 一键全部禁入</button>${shrEditionSelect}${shrSlotSelect}</div>
    ${archClusterBlock}
    ${regionBlock}
    ${groupBlock}
    ${issueBar}
    ${legendBlock}
    <div class="scroll" style="max-height:520px;margin-top:6px">
    <table class="lc-gate-tbl${anomOnlyOn && anomStations.size ? " anom-only" : ""}${barRecOnlyOn && openBarRecs.length ? " barrec-only" : ""}" style="white-space:nowrap"><thead><tr>${groupHead}</tr><tr>${columnHead}</tr></thead><tbody>${rows}</tbody><tfoot>${footRow}</tfoot></table></div>
  </div>`;
}

window.lcToggleAnomOnly = function(btn){
  const card = btn && btn.closest(".card");
  const tbl = card && card.querySelector(".lc-gate-tbl");
  if(!tbl) return;
  const on = tbl.classList.toggle("anom-only");
  btn.classList.toggle("on", on);
  if(on){
    tbl.classList.remove("barrec-only");
    const other = card.querySelector(".lc-barrec-btn");
    if(other) other.classList.remove("on");
    try{ localStorage.setItem("lc-barrec-only", "0"); }catch(e){}
  }
  try{ localStorage.setItem("lc-anom-only", on ? "1" : "0"); }catch(e){}
};

window.lcToggleBarRecOnly = function(btn){
  const card = btn && btn.closest(".card");
  const tbl = card && card.querySelector(".lc-gate-tbl");
  if(!tbl) return;
  const on = tbl.classList.toggle("barrec-only");
  btn.classList.toggle("on", on);
  if(on){
    tbl.classList.remove("anom-only");
    const other = card.querySelector(".lc-anom-btn:not(.lc-barrec-btn)");
    if(other) other.classList.remove("on");
    try{ localStorage.setItem("lc-anom-only", "0"); }catch(e){}
  }
  try{ localStorage.setItem("lc-barrec-only", on ? "1" : "0"); }catch(e){}
};

// Every request is numbered and every write is counted while it is out, so
// an answer that is not the newest -- or that lands while a click is still
// in flight -- can tell, and does not paint over a state that has moved.
let lcSeq = 0, lcBusy = 0, lcSynced = 0, lcRetry = null;
function lcApi(path, body){
  lcSeq += 1;
  if(body) lcBusy += 1;
  return fetch("http://127.0.0.1:8788"+path, body?{
    method:"POST", headers:{"Content-Type":"application/json"},
    body:JSON.stringify(body)}:{}).catch(()=>{
      // A refused connection surfaced as "TypeError: Failed to fetch", which
      // names neither the server nor how to bring it back.
      const err = new Error("控制服务未连接（127.0.0.1:8788）——"
        + "launchctl kickstart -k gui/$(id -u)/com.weather.live_control");
      // Marked, so a caller can tell "nobody is listening" (every control
      // goes back to disabled) from "the server refused this one".
      err.lcDown = true;
      throw err;
    }).finally(()=>{ if(body) lcBusy -= 1; }).then(r=>r.json()).then(j=>{
      // A refused or half-applied request answers with {error}.  Returning
      // it as if it were state let lcRender die on a TypeError whose alert
      // named a missing property instead of the server's reason -- which
      // matters most for the one case that can now half-apply: intent
      // armed, gateway pause flag not lifted.
      if(j && j.error) throw new Error(j.error);
      return j;
    });
}
function lcRender(s){
  if(!s) return;
  const live=document.getElementById("lc-live");
  lcPaintKnobs(s);
  lcPaintStatus(s);
  if(live) live.textContent = s.live.enabled?"ARMED":"OFF";
  // The switch is repainted from the server's answer, never from the click:
  // an optimistic flip would show ARMED over a refused arm, which is the one
  // lie this control must never tell.
  const sw=document.getElementById("lc-live-btn");
  if(sw){
    sw.setAttribute("aria-checked", String(!!s.live.enabled));
    // The hover text carries what a dialog used to say, so it has to follow
    // the flag: left alone it would keep offering to arm a lane that is
    // already armed.
    sw.title = s.live.enabled
      ? "点击落旗：立刻落下网关暂停旗并停止发单"
      : lcArmEffect(D.live_readiness || {});
  }
  // The banner switch carries the same state; paint it red only when the
  // flag is actually up, so a glance at the top of the page answers "may
  // this book go live".
  const head=document.getElementById("lc-head");
  if(head) head.className = "pill lc-livesw" + (s.live.enabled?" red":"");
  const headNote=document.getElementById("lc-head-note");
  if(headNote){
    const L = D.live_readiness || {};
    const C = L.contracts || {};
    const compiled = L.execution_mode === "production_live";
    const authorized = C.live_submit_authorized === true;
    // The pause flag is read from the control server's answer, not from
    // L: the page snapshot was taken at render time and the switch moves
    // the flag on this very click, so L would keep reporting the state the
    // click just left.  Since the switch owns the flag, an armed-and-paused
    // reading no longer means "now go delete a file" -- it means the two
    // disagree, which only a hand `touch` or a failed lift can cause, and
    // the note says so instead of describing a step that no longer exists.
    const paused = s.live.submission_paused === true;
    headNote.textContent = headNote.title = head.title = !s.live.enabled ? "控制服务已连接"
      : compiled && authorized && !paused
        ? "实盘中 · 网关正在下单"
        : compiled && authorized
          ? "已举旗但暂停旗仍在位 —— 有人手动放了它，网关不发单"
          : compiled
            ? "旗已举起 · 代码 live，合同未授权发单"
            : "旗已举起 · 代码仍编译为 no-live";
  }
  if(sw) sw.disabled = false;
  // The station gate repaints from the server's answer like the rest: an
  // optimistic flip would show a bar the server refused, which is the one
  // lie a control that stops orders must never tell.
  lcPaintGates(s);
  lcPaintLanes(s);
  window.__lcState = s;
  lcSynced = Date.now();
}
// The three steppers, from the server's answer.  A button whose step would
// leave the server's own bounds is drawn disabled rather than left to be
// refused by an alert, and every button's hover names the exact move --
// "预算 114.29 → 64.29" -- because a bare minus that takes fifty dollars off
// is not something a reader should have to learn by clicking it.
function lcPaintKnobs(s){
  const prev = window.__lcState;
  // Charter 141: the station-day's two numbers off the latest real account
  // read, shown beside the dials rather than as one (they are code, not
  // an operator setting).
  const cap = (s && s.capital_layer) || {};
  const capEl = document.getElementById("lc-capital-v");
  if(capEl){
    const eq = cap.account && Number(cap.account.equity_usdc);
    capEl.textContent = (eq && isFinite(eq))
      ? `$${(eq*cap.sizing_fraction).toFixed(1)}/${(eq*cap.ceiling_fraction).toFixed(1)}`
      : "—";
    const capBox = document.getElementById("lc-capital");
    if(capBox && eq && isFinite(eq)){
      capBox.title = `每站日 定注 $${(eq*cap.sizing_fraction).toFixed(2)} / 上限 $${(eq*cap.ceiling_fraction).toFixed(2)}`
        + `（真实余额 $${eq.toFixed(2)}，读于 ${cap.account.observed_at_utc||"—"}；宪章 141）`;
    }
  }
  Object.entries(LC_KNOBS).forEach(([key, K])=>{
    const cur = K.read(s);
    const spec = K.spec(s) || {};
    const [lo, hi] = spec.bounds || [-Infinity, Infinity];
    const unit = K.unit || "";
    const el = document.getElementById(K.id);
    if(el){
      el.textContent = K.fmt(cur);
      // A value the answer moved blinks once, so a click that landed is
      // seen landing -- and one that did not is seen not to.
      if(prev && K.read(prev) !== cur){
        el.classList.remove("lc-flash");
        void el.offsetWidth;
        el.classList.add("lc-flash");
      }
    }
    const box = document.querySelector(`.navctl-k[data-knob="${key}"]`);
    if(box){
      if(!box.dataset.base) box.dataset.base = box.title;
      const unset = false;
      box.title = `${box.dataset.base} · 当前 ${K.fmt(cur)}${unit}${
        unset ? "（未设置，按默认值）" : ""}${isFinite(lo)
        ? ` · 范围 ${K.fmt(lo)}–${K.fmt(hi)}` : ""} · 每次改动写 data/live_control_audit.jsonl`;
      box.removeAttribute("aria-busy");
    }
    document.querySelectorAll(`.lc-w[data-knob="${key}"]`).forEach(btn=>{
      const delta = Number(btn.dataset.delta);
      const next = lcNext(K, cur, delta);
      const out = next < lo - 1e-9 || next > hi + 1e-9;
      btn.disabled = out;
      btn.title = out
        ? `${K.name} ${delta < 0 ? "再减会低于下限" : "再加会超过上限"} ${
            K.fmt(delta < 0 ? lo : hi)}${unit}`
        : `${K.name} ${K.fmt(cur)} → ${K.fmt(next)}${unit}`;
    });
  });
}
// One word in front of the knobs for what a click on them reaches.  It is
// read from the same answer as the LIVE switch, so the bar that stays on
// screen says what the switch at the page head says: the same click moves
// paper on one day and money on the next.
function lcPaintStatus(s){
  const strip = document.getElementById("lc-strip");
  const status = document.getElementById("lc-status");
  const text = document.getElementById("lc-status-t");
  const mode = !s ? "down"
    : s.live.submitting ? "live" : s.live.enabled ? "armed" : "idle";
  const WORD = {down:"控制服务未连接", live:"实盘发单中",
    armed:"已举旗 · 未发单", idle:"未举旗"};
  const NOTE = {
    live:"网关正在用真实资金下单，旋钮改的是下一轮真钱的注码",
    armed:"旗已举起但网关没有发单，原因见页首 LIVE 开关旁",
    idle:"没有举旗，旋钮改的是生产下一轮的注码，不发单",
  };
  if(strip) strip.dataset.lc = mode;
  if(text) text.textContent = WORD[mode];
  if(status) status.title = mode === "down"
    ? "控制服务未连接——launchd 常驻 com.weather.live_control；拉起：launchctl kickstart -k gui/$(id -u)/com.weather.live_control"
    : `控制服务已连接（127.0.0.1:8788）· ${NOTE[mode]} · LIVE 开关在页首`;
}
// Nobody is listening.  Every control goes back to the disabled state it
// was drawn in -- one that looks clickable while the server is down would
// let an operator believe a click did something -- and the page keeps
// asking, so launchd bringing the server back needs no reload.
function lcDown(){
  window.__lcState = null;
  lcPaintStatus(null);
  document.querySelectorAll(".lc-w, #lc-live-btn, .lc-gate, .lc-bulk, .lc-lane")
    .forEach(b=>{ b.disabled = true; });
  document.querySelectorAll(".navctl-k[aria-busy]")
    .forEach(k=>k.removeAttribute("aria-busy"));
  const headNote = document.getElementById("lc-head-note");
  if(headNote) headNote.textContent = "控制服务未连接";
  if(!lcRetry) lcRetry = setTimeout(()=>{ lcRetry = null; lcInit(); }, 10000);
}
function lcAdjust(knob, delta){
  const s = window.__lcState, K = LC_KNOBS[knob];
  if(!s || !K) return;
  const next = lcNext(K, K.read(s), delta);
  lcSubmitKnob(knob, next);
}
function lcPromptValue(knob){
  const s = window.__lcState, K = LC_KNOBS[knob];
  if(!s || !K) return;
  const cur = K.read(s);
  const spec = K.spec(s) || {};
  const [lo, hi] = spec.bounds || [1, 10000];
  const step = spec.step || K.grid || 1;
  const raw = window.prompt(
    `设置 ${K.name}（范围 ${K.fmt(lo)}–${K.fmt(hi)}${K.unit||""}，步进 ${step}）:`,
    cur == null ? "" : K.fmt(cur)
  );
  if(raw === null) return;
  const val = Number(String(raw).trim());
  if(!isFinite(val)){ alert("请输入有效数字"); return; }
  if(val < lo - 1e-9 || val > hi + 1e-9){
    alert(`数值超出范围：${K.fmt(lo)}–${K.fmt(hi)}${K.unit||""}`);
    return;
  }
  lcSubmitKnob(knob, Math.round(val * 100) / 100);
}
function lcSubmitKnob(knob, next){
  const K = LC_KNOBS[knob];
  if(!K) return;
  // Held down for the round trip, like the LIVE switch.  A second click
  // before the answer computed its step from the state the first had not
  // yet replaced, so it sent the same value again: two clicks, one step,
  // and nothing on screen said so.
  const box = document.querySelector(`.navctl-k[data-knob="${knob}"]`);
  if(box) box.setAttribute("aria-busy", "true");
  document.querySelectorAll(`.lc-w[data-knob="${knob}"]`)
    .forEach(b=>{ b.disabled = true; });
  lcApi(K.path, {...(K.body||{}), value: next}).then(lcRender).catch(e=>{
    if(e && e.lcDown) lcDown();
    else if(window.__lcState) lcPaintKnobs(window.__lcState);
    alert("失败: "+e);
  });
}
function lcLive(){
  const s = window.__lcState; if(!s) return;
  const next = !s.live.enabled;
  // One click, both directions, no dialog -- operator ruling 2026-09-01,
  // reaffirmed after I shipped a confirmation on the arming half.  What the
  // switch is about to do is written beside it in the banner: the state
  // word, the note naming which downstream gates are open, and the readiness
  // section directly beneath.  A modal would repeat what the reader is
  // already looking at, and it would sit in the way of the one action that
  // must never be slowed -- the same click, a moment later, is the stop.
  const btn = document.getElementById("lc-live-btn");
  // Held down for the round trip: the switch is one control over one piece
  // of state, and a second click while the first is in flight sends the
  // opposite instruction against a state that has already moved.
  if(btn) btn.disabled = true;
  // The server still refuses an arm that presents no token; the switch is
  // the confirmation now, so the switch carries it.
  lcApi("/api/live", next
      ? {enabled:true, confirm:"LIVE", by:"dashboard"}
      : {enabled:false, by:"dashboard"})
    .then(lcRender)
    .catch(e=>{
      if(e && e.lcDown) lcDown(); else if(btn) btn.disabled=false;
      alert("失败: "+e);
    });
}
// Charter 229: one lane's switch.  One click, both directions, no dialog --
// the LIVE switch's contract -- and held down for the round trip, so a
// second click cannot send the opposite instruction against a state that
// has already moved.
function lcLane(btn){
  const s = window.__lcState; if(!s || !btn) return;
  const key = btn.dataset.lcLane;
  const cur = (((s.strategy_lanes||{}).lanes)||{})[key];
  if(!cur) return;
  btn.disabled = true;
  lcApi("/api/lane", {lane:key, enabled:cur.enabled!==true, by:"dashboard"})
    .then(lcRender)
    .catch(e=>{
      if(e && e.lcDown) lcDown(); else lcPaintLanes(window.__lcState);
      alert("失败: "+e);
    });
}
function lcPaintLanes(s){
  const lanes = ((s && s.strategy_lanes) || {}).lanes || {};
  document.querySelectorAll(".lc-lane").forEach(btn=>{
    const key = btn.dataset.lcLane, spec = LC_LANES[key], cur = lanes[key];
    // An answer that does not name the lane enables nothing: a switch the
    // server cannot vouch for must not look clickable.
    if(!spec || !cur){ btn.disabled = true; return; }
    const on = cur.enabled === true;
    btn.setAttribute("aria-checked", String(on));
    const stages = (cur.opening_stages || []).join("·");
    const tag = document.querySelector(`[data-lc-lane-stages="${key}"]`);
    if(tag) tag.textContent = stages ? " " + stages : "";
    btn.title = (on ? `运行中 · 点击关闭：${spec.off}` : `已关闭 · 点击打开：${spec.on}`)
      + (stages ? `（开仓阶段 ${stages}）` : "");
    btn.disabled = false;
  });
}
// The station gate: three switches per row, one click each.
//
// They are drawn disabled and only the control server's answer enables them
// -- same contract as every other control on this page.  A gate that looks
// clickable while nothing is listening would let an operator believe a
// station was barred because the pill turned red.
const LC_GATES = {
  bar:   {path:"/api/station-bar",     key:"barred", label:"⛔", name:"禁入"},
  waive: {path:"/api/station-waiver",  key:"waived", label:"✅", name:"豁免"},
  hold:  {path:"/api/station-hold",    key:"held",   label:"⏳", name:"待观察"},
};
function lcGateTip(kind, on, isAuto){
  if(kind==="bar") return on
    ? (isAuto?"自动层禁的。点击＝人工放出，并记一条操作者裁定，让 sweep 不再碰它"
            :"点击＝人工放出（记 released_stations，自动层从此不碰）")
    : "点击＝人工禁入：不再给这个站下单，账本照常记账";
  if(kind==="waive") return on
    ? "点击＝撤销豁免，回到按结算笔数判"
    : "点击＝豁免：结算笔数不够也上线";
  return on ? "点击＝解除按住，回到按结算笔数判"
            : "点击＝按住：够格也先不下单，不占禁入席位";
}
function lcBarRecDisplaySpec(rec, isBarred){
  if(!rec) return null;
  const detail = rec.dims && rec.dims.length ? rec.dims.join(" ｜ ") : "各项指标均在健康范围内";
  if(!isBarred){
    if(rec.rawTier === "bar"){
      return {
        cls: "is-bar",
        text: `建议禁·${rec.dimCount}维`,
        tip: `【建议封禁】${rec.sid} ${rec.lbl}（命中 ${rec.dimCount} 维风险 · 综合 ${rec.pts.toFixed(1)} 分）：${detail}。点击左侧 ⛔ 即可封禁。`,
      };
    }
    if(rec.rawTier === "watch"){
      return {
        cls: "is-watch",
        text: `观察·${rec.dimCount}维`,
        tip: `【建议观察】${rec.sid} ${rec.lbl}（命中 ${rec.dimCount} 维 · ${rec.pts.toFixed(1)} 分）：${detail}。${rec.hasModelCore ? "轻度跨维异常，建议密切观察。" : "15d 概率校准模型本身正常，仅实盘小样本或执行侧波动，暂缓盲封。"}`,
      };
    }
    return null;
  }
  if(rec.recWarm){
    const recNote = `近7/3日 P1_LS=${rec.d7Ls != null ? rec.d7Ls.toFixed(2) : "—"}/${rec.d3Ls != null ? rec.d3Ls.toFixed(2) : "—"}、MAE=${rec.d7Mae != null ? rec.d7Mae.toFixed(2) + "°" : "—"} 已回落至全队中位以内`;
    return {
      cls: "is-warm",
      text: "回暖待验",
      tip: `【已封禁 · 近期模型回暖】${rec.sid} ${rec.lbl}：${recNote}${rec.dims && rec.dims.length ? `（历史遗留：${detail}）` : ""}，建议再观察数日稳定后评估解封。`,
    };
  }
  const nDim = Math.max(rec.dimCount || 0, 1);
  return {
    cls: "is-keep",
    text: rec.dimCount >= 2 ? `维持禁·${nDim}维` : "维持禁",
    tip: `【已封禁 · 建议维持】${rec.sid} ${rec.lbl}（${rec.dimCount} 维未达标 · ${rec.pts.toFixed(1)} 分）：${detail}。`,
  };
}
function lcBarRecSortScore(rec, isBarred){
  if(!rec) return isBarred ? 100 : 0;
  if(!isBarred && rec.rawTier === "bar") return 400 + rec.pts;
  if(!isBarred && rec.rawTier === "watch") return 300 + rec.pts;
  if(isBarred && !rec.recWarm) return 200 + rec.pts;
  if(isBarred && rec.recWarm) return 100 + rec.pts;
  return rec.pts;
}
function lcAttrEsc(s){
  return h(s).replace(/"/g, "&quot;");
}
function lcBuildBarRecStripInner(recMap, barredSet){
  const vals = Object.values(recMap || {});
  const openBar = vals.filter(x => !barredSet.has(x.sid) && x.rawTier === "bar").sort((a, b) => b.pts - a.pts);
  const openWatch = vals.filter(x => !barredSet.has(x.sid) && x.rawTier === "watch").sort((a, b) => b.pts - a.pts);
  const barredWarm = vals.filter(x => barredSet.has(x.sid) && x.recWarm).sort((a, b) => a.pts - b.pts);
  if(!openBar.length && !openWatch.length && !barredWarm.length) return "";
  return `<div class="lc-rec-line">
    <span class="lc-rec-hd">🛑 五维封禁评估</span>
    ${openBar.length
      ? `<span class="muted" style="font-size:11px">未封禁·建议封禁 <b>${openBar.length}</b> 站：</span>`
        + openBar.map(it => `<button type="button" class="lc-rec-pill is-bar" onclick="sdJumpToStation('${lcAttrEsc(it.sid)}')" title="${lcAttrEsc(`${it.sid} ${it.lbl}（${it.dimCount}维 ${it.pts.toFixed(1)}分）：${it.dims.join(" ｜ ")} · 点击跳转站点看板`)}"><b>${h(it.sid)}</b> ${h(it.lbl)} <small>${it.dimCount}维·${it.pts.toFixed(1)}分</small></button>`).join("")
      : `<span class="lc-issue-chip ok" style="font-size:11px">当前开放站无多维共振建议封禁目标</span>`}
    ${openWatch.length
      ? `<span class="muted" style="font-size:11px;margin-left:4px">观察预警 ${openWatch.length} 站：</span>`
        + openWatch.map(it => `<button type="button" class="lc-rec-pill is-watch" onclick="sdJumpToStation('${lcAttrEsc(it.sid)}')" title="${lcAttrEsc(`${it.sid} ${it.lbl}（${it.dimCount}维 ${it.pts.toFixed(1)}分，${it.hasModelCore ? "轻度异常建议观察" : "模型校准正常，仅实盘/执行侧波动，暂缓盲封"}）：${it.dims.join(" ｜ ")}`)}">${h(it.sid)} ${h(it.lbl)}</button>`).join("")
      : ""}
    ${barredWarm.length
      ? `<span class="muted" style="font-size:11px;margin-left:4px">已禁·近7日回暖 ${barredWarm.length} 站：</span>`
        + barredWarm.map(it => `<button type="button" class="lc-rec-pill is-warm" onclick="sdJumpToStation('${lcAttrEsc(it.sid)}')" title="${lcAttrEsc(`${it.sid} ${it.lbl}：近7/3日 P1_LS=${it.d7Ls != null ? it.d7Ls.toFixed(2) : "—"}/${it.d3Ls != null ? it.d3Ls.toFixed(2) : "—"}、近7日 MAE=${it.d7Mae != null ? it.d7Mae.toFixed(2) + "°" : "—"} 已回落至全队中位以内，可继续观察评估解封`)}">${h(it.sid)} ${h(it.lbl)}</button>`).join("")
      : ""}
  </div>`;
}
function lcRenderBarRecChip(station, rec, isBarred){
  const spec = lcBarRecDisplaySpec(rec, isBarred);
  if(!spec){
    return `<span class="lc-rec-slot" data-lc-rec="${lcAttrEsc(station)}"></span>`;
  }
  return `<span class="lc-rec-slot" data-lc-rec="${lcAttrEsc(station)}"><span class="lc-rec-chip ${spec.cls}" title="${lcAttrEsc(spec.tip)}">${h(spec.text)}</span></span>`;
}
function lcGateButtons(station, isBarred, isWaived, isHeld, isAuto){
  const state = {bar:isBarred, waive:isWaived, hold:isHeld};
  return Object.keys(LC_GATES).map(kind=>{
    const on = !!state[kind];
    return `<button type="button" class="lc-gate" data-station="${station}"
      data-gate="${kind}" data-owner="${kind==="bar"&&isAuto?"auto":"operator"}"
      role="switch" aria-checked="${on}" aria-label="${LC_GATES[kind].name}" disabled
      title="${lcGateTip(kind,on,isAuto)}"
      onclick="lcGate(this)">${LC_GATES[kind].label}</button>`;
  }).join("");
}
function lcGate(btn){
  const kind = btn.dataset.gate, station = btn.dataset.station;
  const spec = LC_GATES[kind]; if(!spec) return;
  const on = btn.getAttribute("aria-checked")==="true";
  // Every switch is held down for the round trip, not only the one clicked:
  // the server clears the other two on the station it moves, so more than
  // one of them may be about to change and none may show a state that has
  // not come back yet.
  document.querySelectorAll(".lc-gate, .lc-bulk").forEach(b=>{b.disabled=true;});
  const body = {station: station, by: "dashboard"};
  body[spec.key] = !on;
  lcApi(spec.path, body).then(lcRender).catch(e=>{
    // Repaint from the last state the server confirmed, then say why.  A
    // refusal here is usually the server enforcing the exclusivity the row
    // shows (no waiver or hold on a barred station), and leaving the row
    // disabled would look like the page had broken instead.
    if(e && e.lcDown) lcDown(); else lcPaintGates(window.__lcState);
    alert("失败: "+e);
  });
}
// The two bulk switches (user, 2026-09-16): every station open on a waiver,
// or every station barred, in one write and one audit line.  Same contract
// as the per-row switches -- drawn disabled, enabled only by the server's
// answer, every switch on the table held down for the round trip, and the
// table repainted from what comes back rather than from the click.  No
// dialog, as with the LIVE switch: the hover names exactly what it does.
function lcBulk(btn){
  const action = btn.dataset.bulk;
  if(action!=="waive_all" && action!=="bar_all") return;
  document.querySelectorAll(".lc-gate, .lc-bulk").forEach(b=>{b.disabled=true;});
  lcApi("/api/station-bulk", {action: action, by: "dashboard"})
    .then(lcRender).catch(e=>{
      if(e && e.lcDown) lcDown(); else lcPaintGates(window.__lcState);
      alert("失败: "+e);
    });
}
function lcPaintGates(s){
  const live = s && s.live; if(!live) return;
  document.querySelectorAll(".lc-bulk").forEach(b=>{ b.disabled = false; });
  const barred = new Set(live.station_exclusions||[]);
  const waived = new Set(live.station_probation_waivers||[]);
  const held   = new Set(live.station_probation_holds||[]);
  const allow  = new Set(live.station_allowlist||[]);
  const auto   = new Set((live.station_bar_sources||{}).auto||[]);
  document.querySelectorAll(".lc-gate").forEach(b=>{
    const station = b.dataset.station, kind = b.dataset.gate;
    const on = kind==="bar" ? barred.has(station)
             : kind==="waive" ? waived.has(station) : held.has(station);
    const isAuto = kind==="bar" && auto.has(station);
    b.setAttribute("aria-checked", String(on));
    b.dataset.owner = isAuto ? "auto" : "operator";
    b.title = lcGateTip(kind, on, isAuto);
    // The server refuses a waiver or a hold on a barred station rather than
    // accepting one that would be inert, so those two must not look
    // available while the bar is up.
    b.disabled = kind!=="bar" && barred.has(station);
  });
  const waiting = new Set(live.station_probation||[]);
  document.querySelectorAll("[data-lc-state]").forEach(el=>{
    const station = el.dataset.lcState;
    el.textContent = barred.has(station) ? "⛔ "
      : allow.has(station) ? "✔ " : (waiting.has(station) ? "⏳ " : "");
    const row = el.closest("tr");
    if(row) row.classList.toggle("muted", barred.has(station));
  });
  document.querySelectorAll("[data-lc-rec]").forEach(slot=>{
    const station = slot.dataset.lcRec;
    const rec = (typeof window !== "undefined" && window.__lcBarRecBySt) ? window.__lcBarRecBySt[station] : null;
    if(!rec) return;
    const isBar = barred.has(station);
    const spec = lcBarRecDisplaySpec(rec, isBar);
    slot.innerHTML = spec
      ? `<span class="lc-rec-chip ${spec.cls}" title="${lcAttrEsc(spec.tip)}">${h(spec.text)}</span>`
      : "";
    const td = slot.closest("td");
    if(td) td.setAttribute("data-sort", lcBarRecSortScore(rec, isBar).toFixed(2));
    const row = slot.closest("tr");
    if(row) row.classList.toggle("lc-bar-rec", !isBar && rec.rawTier === "bar");
  });
  const recMap = (typeof window !== "undefined" && window.__lcBarRecBySt) ? window.__lcBarRecBySt : null;
  if(recMap){
    const stripBox = document.getElementById("lc-rec-strip-box");
    if(stripBox){
      const inner = lcBuildBarRecStripInner(recMap, barred);
      stripBox.innerHTML = inner;
      stripBox.hidden = !inner;
    }
    const fBtn = document.getElementById("lc-barrec-filter-btn");
    if(fBtn){
      const nOpenBar = Object.values(recMap).filter(x => !barred.has(x.sid) && x.rawTier === "bar").length;
      fBtn.textContent = `只看建议封禁 (${nOpenBar})`;
      fBtn.hidden = nOpenBar === 0;
      if(nOpenBar === 0 && fBtn.classList.contains("on")){
        fBtn.classList.remove("on");
        const tbl = fBtn.closest(".card") && fBtn.closest(".card").querySelector(".lc-gate-tbl");
        if(tbl) tbl.classList.remove("barrec-only");
      }
    }
  }
}
function lcInit(){
  if(!document.getElementById("lc-status")) return;
  // Keep asking until the server answers.  One attempt at load meant a page
  // opened while the server was down stayed disabled until a manual reload,
  // even after launchd had it back -- and the switch that cannot be clicked
  // is also the one that stops orders.  Only a failed connection retries: a
  // render error is thrown past this handler rather than hidden behind a
  // silent retry loop.
  lcApi("/api/state").then(lcRender, lcDown);
}
// Read again when the tab comes back into view, at most once a minute --
// not on a timer.  Every answer walks the SSOT for the station scope (about
// half a second), and a board left open all day would ask thousands of
// times for numbers that move a few times a day.  What it catches is the
// case a timer was wanted for: a knob or the flag moved from another tab
// or by hand while this one sat in the background.
document.addEventListener("visibilitychange", ()=>{
  if(document.visibilityState !== "visible") return;
  if(!document.getElementById("lc-status") || lcRetry) return;
  if(Date.now() - lcSynced < 60000) return;
  const request = lcApi("/api/state");
  const at = lcSeq;
  request.then(s=>{ if(lcSeq === at && !lcBusy) lcRender(s); },
    e=>{ if(lcSeq === at && e && e.lcDown) lcDown(); });
});

// Click a header to sort by that column.  Numbers, percentages, prices and
// odds all read as numbers; anything else falls back to text, and an em dash
// always sinks so empty cells never crowd the top of either direction.
function makeSortable(table){
  // Some tables carry meaning in their row order and cannot be sorted at
  // all: the live order book groups legs under a basket header row, so any
  // column sort interleaves headers with legs from other baskets and the
  // grouping silently becomes a lie.  Those tables opt out here rather
  // than growing a group-aware comparator, and they opt out before the
  // headers are made to look clickable -- a pointer cursor on a header
  // that does nothing is its own small deception.
  if(table.dataset.grouped==="1"||table.dataset.sortBound==="1") return;
  table.dataset.sortBound="1";
  // Direct children only.  A stage cell now carries its own per-leg table,
  // so a descendant selector reaches into it: the outer table's header
  // collected the inner table's `th`, and sorting collected the inner
  // table's rows and re-appended them into the outer `tbody`.  The page
  // showed bucket names under the station column and rung counts under the
  // stage columns -- the inner table's rows, wearing the outer table's
  // header.
  //
  // A header can span rows -- a group title over its columns -- so a
  // header's column is read off the grid its rows lay out, not off its
  // place in a flat list of every th: that list counted a group title as a
  // column and sorted each header on a neighbour's cells.  Only a header
  // that ends on the last header row and covers one column sorts.
  const headRows=[...table.querySelectorAll(":scope > thead > tr")];
  const taken=headRows.map(()=>[]);
  const heads=[];
  headRows.forEach((tr,ri)=>{
    let col=0;
    [...tr.children].forEach(th=>{
      while(taken[ri][col]) col++;
      const cs=Math.max(1,th.colSpan||1), rs=Math.max(1,th.rowSpan||1);
      for(let dr=0;dr<rs&&ri+dr<headRows.length;dr++)
        for(let dc=0;dc<cs;dc++) taken[ri+dr][col+dc]=true;
      if(cs===1&&ri+rs>=headRows.length) heads.push({th,index:col});
      col+=cs;
    });
  });
  heads.forEach(({th,index})=>{
    th.style.cursor="pointer";
    // Appended, not assigned: assigning wiped every header's own hover
    // text, so no column on a sortable table could say what it counts.
    th.title=th.title ? th.title+"（点击排序）" : "点击排序";
    th.addEventListener("click",()=>{
      const body=table.querySelector(":scope > tbody");
      if(!body) return;
      const rows=[...body.querySelectorAll(":scope > tr")];
      const asc=th.dataset.sortDir!=="asc";
      heads.forEach(({th:o})=>{o.dataset.sortDir="";o.dataset.sorted="";});
      th.dataset.sortDir=asc?"asc":"desc";
      th.dataset.sorted="1";
      const value=(row)=>{
        const cell=row.cells[index];
        if(!cell) return {n:null,s:""};
        // A cell that shows two numbers says which one it sorts on.  "8/9
        // 89%" read as its first number sorted the hit columns by hit count,
        // so 1/1 sat under 8/9; the cell carries the rate instead, and an
        // empty value sinks like a dash.
        // A cell whose shown text leads with a marker names its own text
        // key (the gate table's station cell reads "✔ KLGA").
        if(cell.dataset.sortText!==undefined) return {n:null,s:cell.dataset.sortText};
        // A cell of switches sorts on which switch is on, read live: the
        // gate buttons repaint in place after a click.
        const sw=[...cell.querySelectorAll('[role="switch"]')];
        if(sw.length){
          const on=sw.findIndex(b=>b.getAttribute("aria-checked")==="true");
          return {n:on<0?sw.length:on,s:""};
        }
        if(cell.dataset.sort!==undefined){
          const n=cell.dataset.sort===""?NaN:parseFloat(cell.dataset.sort);
          return Number.isFinite(n)?{n:n,s:""}:{n:null,s:""};
        }
        // Sort on what the cell shows, not on what it hides.  ``textContent``
        // is recursive, so a folded-away per-leg table contributes its share
        // counts and rung prices to the sort key -- and the first number in
        // the cell is then whichever one the DOM happens to reach first.
        const shown=cell.cloneNode(true);
        shown.querySelectorAll("details,table").forEach(n=>n.remove());
        const text=shown.textContent.trim();
        if(!text||text==="—") return {n:null,s:""};
        const m=text.replace(/[,\s]/g,"").match(/-?\d+(\.\d+)?/);
        return {n:m?parseFloat(m[0]):null,s:text};
      };
      rows.sort((a,b)=>{
        const x=value(a),y=value(b);
        if(x.n===null&&y.n===null) return x.s.localeCompare(y.s)*(asc?1:-1);
        if(x.n===null) return 1;   // blanks sink either way
        if(y.n===null) return -1;
        return (x.n-y.n)*(asc?1:-1);
      });
      rows.forEach(r=>body.appendChild(r));
    });
  });
}
// Delegated lazy initializer: avoids scanning every table on initial paint
// while making any table (including lazily mounted ones) sortable on first click.
function initDelegatedTableSort(){
  if(typeof document==="undefined"||document.__tableSortDelegated) return;
  document.__tableSortDelegated=true;
  document.addEventListener("click",(ev)=>{
    const th=ev.target&&ev.target.closest?ev.target.closest("th"):null;
    if(!th) return;
    const thead=th.closest("thead");
    const table=thead&&thead.parentElement;
    if(!table||table.tagName!=="TABLE"||table.dataset.grouped==="1"||table.dataset.sortBound==="1") return;
    makeSortable(table);
  },true);
}

// P0-M is the one stage with no output at all, and the page used to say
// nothing about why.  It is not broken: the training lane runs every cycle
// for every station and refuses to fit on evidence it does not have.  Show
// the distance, per station, so the wait is a number instead of a mystery.

// One section throwing used to blank the whole page: the assembly is a
// single expression, so a ReferenceError anywhere in it means nothing is
// ever assigned to #app and the reader gets a white screen with no clue.
// A section that cannot render says so, in place, and the other twelve
// still render.
