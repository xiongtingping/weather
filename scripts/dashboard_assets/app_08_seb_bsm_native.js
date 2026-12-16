// Native Shadow-DOM renderer for T8 SEB-BSM (plain-Chinese edition, zero iframe; user ruling 2026-12-08).
(function(){
const SEB_NATIVE_CSS = `:host{display:block;max-width:100%}
:host{
  color-scheme:light dark;
  --bg:transparent;--surf:#ffffff;--surf2:#f1f5f9;--bd:#e2e8f0;--fg:#0f172a;--muted:#64748b;
  --lock:#1d4ed8;--lock-bg:#dbeafe;--brk:#d97706;--brk-bg:#fef3c7;
  --teal:#0f766e;--teal-bg:#ccfbf1;--ok:#15803d;--ok-bg:#dcfce7;
  --bad:#b91c1c;--bad-bg:#fee2e2;--speci:#7c3aed;--speci-bg:#ede9fe;--off:#94a3b8;
  font:13px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;
}
@media (prefers-color-scheme:dark){
  :host{
    --surf:#121923;--surf2:#182230;--bd:#243144;--fg:#e6edf5;--muted:#94a3b8;
    --lock:#60a5fa;--lock-bg:#1e3a8a66;--brk:#fbbf24;--brk-bg:#78350f66;
    --teal:#2dd4bf;--teal-bg:#134e4a66;--ok:#4ade80;--ok-bg:#14532d66;
    --bad:#f87171;--bad-bg:#7f1d1d66;--speci:#c4b5fd;--speci-bg:#4c1d9566;--off:#64748b;
  }
}
*{box-sizing:border-box}
.seb-root{padding:4px 2px 12px;background:transparent;color:var(--fg);font-variant-numeric:tabular-nums;max-width:100%;overflow-wrap:anywhere}
button{font:inherit;padding:3px 9px;border:1px solid var(--bd);border-radius:6px;background:var(--surf);color:var(--fg);cursor:pointer}
button.active{border-color:var(--lock);background:var(--lock-bg);color:var(--lock);font-weight:700}
a{color:var(--lock);text-decoration:none}
.muted{color:var(--muted);font-size:11.5px}
.toolbar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 10px;margin-bottom:8px}
.pill{display:inline-flex;align-items:center;gap:4px;padding:1.5px 7px;border-radius:999px;font-size:11px;font-weight:600;border:1px solid var(--bd);background:var(--surf2);color:var(--fg);white-space:nowrap}
.pill.lock{border-color:color-mix(in srgb,var(--lock) 40%,var(--bd));background:var(--lock-bg);color:var(--lock)}
.pill.brk{border-color:color-mix(in srgb,var(--brk) 45%,var(--bd));background:var(--brk-bg);color:var(--brk)}
.pill.ok{border-color:color-mix(in srgb,var(--ok) 45%,var(--bd));background:var(--ok-bg);color:var(--ok)}
.pill.bad{border-color:color-mix(in srgb,var(--bad) 45%,var(--bd));background:var(--bad-bg);color:var(--bad)}
.pill.teal{border-color:color-mix(in srgb,var(--teal) 45%,var(--bd));background:var(--teal-bg);color:var(--teal)}
.pill.speci{border-color:color-mix(in srgb,var(--speci) 45%,var(--bd));background:var(--speci-bg);color:var(--speci)}
.dot{width:7px;height:7px;border-radius:50%;background:var(--off);flex:0 0 7px}
.pill.ok .dot{background:var(--ok)}.pill.brk .dot{background:var(--brk)}.pill.bad .dot{background:var(--bad)}
.t8-telemetry{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 10px;background:var(--surf);border:1px solid var(--bd);border-radius:10px;padding:7px 11px;margin-bottom:8px}
.t8-tel-left,.t8-tel-right{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.t8-summary-banner{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;padding:9px 13px;border-radius:10px;margin-bottom:10px;border:1px solid var(--bd);border-left:4px solid var(--lock);background:linear-gradient(90deg,color-mix(in srgb,var(--lock-bg) 52%,var(--surf)),var(--surf));font-size:12.5px;line-height:1.45}
.t8-summary-banner.tone-brk{border-left-color:var(--brk);background:linear-gradient(90deg,color-mix(in srgb,var(--brk-bg) 60%,var(--surf)),var(--surf))}
.t8-summary-banner.tone-bad{border-left-color:var(--bad);background:linear-gradient(90deg,color-mix(in srgb,var(--bad-bg) 50%,var(--surf)),var(--surf))}
.t8-summary-banner.tone-ok{border-left-color:var(--ok);background:linear-gradient(90deg,color-mix(in srgb,var(--ok-bg) 52%,var(--surf)),var(--surf))}
.t8-summary-tag{font-size:11px;font-weight:800;padding:1.5px 8px;border-radius:999px;background:var(--lock);color:#fff;white-space:nowrap}
.t8-summary-banner.tone-brk .t8-summary-tag{background:var(--brk)}
.t8-summary-banner.tone-bad .t8-summary-tag{background:var(--bad)}
.t8-summary-banner.tone-ok .t8-summary-tag{background:var(--ok)}
.t8-fold{display:inline-block}
.t8-fold>summary{list-style:none;cursor:pointer;display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;border:1px dashed var(--bd);background:var(--surf2);color:var(--muted);user-select:none}
.t8-fold>summary::-webkit-details-marker{display:none}
.t8-fold[open]>summary{border-style:solid;border-color:var(--lock);color:var(--lock)}
.t8-fold-panel{margin-top:7px;padding:9px 11px;border-radius:8px;border:1px solid var(--bd);background:var(--surf2);font-size:11.5px;line-height:1.5;max-width:100%}
.t8-clim-kv{display:flex;flex-wrap:wrap;gap:6px 14px}
.t8-clim-kv span b{color:var(--fg);margin-left:3px}
.t8-gloss-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:8px 12px}
.t8-gloss-grid h4{margin:0 0 3px;font-size:11.5px;color:var(--fg)}
.t8-gloss-grid p{margin:2px 0;color:var(--muted);font-size:11px}
.panel{background:var(--surf);border:1px solid var(--bd);border-radius:11px;padding:12px 14px;margin-bottom:10px;min-width:0}
.panel-hd{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 10px;margin-bottom:9px}
.panel-hd h2{margin:0;font-size:.94rem;font-weight:750;letter-spacing:-0.01em}
.t8-hero-grid{display:grid;grid-template-columns:minmax(0,1.28fr) minmax(280px,0.92fr);gap:10px;margin-bottom:10px}
.t8-hero-grid>.panel{margin-bottom:0;display:flex;flex-direction:column}
.hero-top{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:8px 14px;margin-bottom:8px}
.hero-main-temp{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.hero-val{font-size:2.25rem;font-weight:850;line-height:1;letter-spacing:-0.03em;color:var(--teal)}
.hero-val small{font-size:1rem;font-weight:700;opacity:.85}
.hero-kv-row{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:11.5px;color:var(--muted);padding-bottom:8px;border-bottom:1px dashed var(--bd);margin-bottom:8px}
.peak-banner{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px 10px;margin:4px 0 8px;padding:7px 11px;border-radius:8px;background:linear-gradient(90deg,rgba(245,158,11,.17),rgba(56,189,248,.09));border:1px solid rgba(245,158,11,.55);box-shadow:0 0 12px rgba(245,158,11,.12)}.peak-banner .pk-time{font-size:15px;font-weight:850;color:#fbbf24;font-variant-numeric:tabular-nums}.peak-banner .pk-meta{font-size:11px;color:var(--fg);display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.hero-kv-row b{color:var(--fg);font-weight:700}
.fork-wrap{padding:6px 8px;border-radius:8px;background:var(--surf2);border:1px solid var(--bd);margin-bottom:8px}
.fork-legend{display:flex;flex-wrap:wrap;align-items:center;gap:5px 10px;margin-top:6px;padding-top:6px;border-top:1px dashed var(--bd);font-size:11px;line-height:1.35}.fork-lg-item{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}.fork-lg-dot{width:8px;height:8px;border-radius:50%;flex:none}.fork-lg-bar{width:2px;height:10px;border-radius:1px;flex:none}.fork-lg-dash{width:0;height:10px;border-left:1.5px dashed var(--muted);flex:none}.fork-lg-wt{padding:1px 5px;border-radius:999px;font-size:10px;font-weight:700;font-variant-numeric:tabular-nums}.fork-lg-wt.lock{background:color-mix(in srgb,var(--lock) 12%,transparent);color:var(--lock)}.fork-lg-wt.brk{background:color-mix(in srgb,var(--brk) 14%,transparent);color:var(--brk)}
.fork-calm{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:4px;padding:3px 8px;border-radius:6px;background:color-mix(in srgb,var(--lock-bg) 45%,var(--surf));font-size:11px;color:var(--lock);font-weight:600}
.tension-box{display:flex;flex-direction:column;gap:4px;margin-top:auto}
.tension-hd{display:flex;justify-content:space-between;align-items:center;font-size:11.5px}
.tension-track{position:relative;height:9px;border-radius:999px;background:color-mix(in srgb,var(--lock) 15%,var(--surf2));border:1px solid var(--bd);overflow:hidden}
.tension-fill{height:100%;border-radius:999px;background:linear-gradient(90deg,var(--lock),var(--brk))}
.tension-fill.active{background:linear-gradient(90deg,#f59e0b,#d97706)}
.tension-ticks{display:flex;justify-content:space-between;font-size:10px;color:var(--muted)}
.tension-note{font-size:11.5px;color:var(--muted);line-height:1.4;padding-top:2px}
.tension-note strong{color:var(--fg)}
.bkt-list{display:flex;flex-direction:column;gap:5px;flex:1}
.bkt-row{display:grid;grid-template-columns:96px 1fr 52px;align-items:center;gap:8px;padding:3px 6px;border-radius:6px;font-size:12px}
.bkt-row.is-mode{background:color-mix(in srgb,var(--teal) 10%,transparent)}
.bkt-row.is-dead{opacity:.42;text-decoration:line-through;color:var(--muted)}
.bkt-lbl{display:inline-flex;align-items:center;gap:4px;font-weight:600;white-space:nowrap}
.bkt-track{height:8px;border-radius:999px;background:var(--surf2);overflow:hidden}
.bkt-fill{height:100%;border-radius:999px;background:color-mix(in srgb,var(--teal) 52%,transparent)}
.bkt-row.is-mode .bkt-fill{background:var(--teal)}
.bkt-pct{text-align:right;font-weight:700;color:var(--muted)}
.bkt-row.is-mode .bkt-pct{color:var(--teal)}
.wf-ev-table{width:100%;border-collapse:collapse;margin-top:8px;font-size:11.5px}
.wf-ev-table th,.wf-ev-table td{padding:5px 7px;border-top:1px solid var(--bd);text-align:left;vertical-align:middle}
.wf-ev-table th{color:var(--muted);font-weight:600;border-top:0;padding-top:2px}
.wf-ev-table td.num{text-align:right;font-weight:700;white-space:nowrap;width:74px}
.ev-chips{display:flex;flex-wrap:wrap;gap:4px}
.ev-chip{display:inline-flex;align-items:center;padding:1px 6px;border-radius:4px;font-size:10.5px;background:var(--surf2);color:var(--muted);border:1px solid transparent}
.ev-chip.hot-warm{background:var(--bad-bg);color:var(--bad);border-color:color-mix(in srgb,var(--bad) 35%,transparent);font-weight:650}
.ev-chip.hot-cool{background:var(--ok-bg);color:var(--ok);border-color:color-mix(in srgb,var(--ok) 35%,transparent);font-weight:650}
.ev-chip.hot-warn{background:var(--brk-bg);color:var(--brk);border-color:color-mix(in srgb,var(--brk) 40%,transparent);font-weight:650}
.ev-chip.hot-speci{background:var(--speci-bg);color:var(--speci);border-color:color-mix(in srgb,var(--speci) 40%,transparent);font-weight:650}
.viz-svg{width:100%;height:auto;display:block;overflow:visible}
.viz-leg{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:11px;color:var(--muted)}
.leg-i{display:inline-flex;align-items:center;gap:4px}
.leg-sw{display:inline-block;width:11px;height:3px;border-radius:2px}
.leg-sw.box{height:8px}.leg-sw.dash{border-top:2px dashed currentColor;height:0;background:transparent!important}
.scroll{overflow-x:auto;border:1px solid var(--bd);border-radius:8px;max-width:100%;-webkit-overflow-scrolling:touch}
table.tl{border-collapse:collapse;width:100%;font-size:11.5px}
table.tl th,table.tl td{padding:5px 7px;border-bottom:1px solid var(--bd);text-align:right;white-space:nowrap}
table.tl th{background:var(--surf2);position:sticky;top:0;z-index:1;color:var(--muted);font-weight:650}
table.tl th.l,table.tl td.l{text-align:left}
table.tl tr:last-child td{border-bottom:0}
table.tl tr.is-speci{background:color-mix(in srgb,var(--speci-bg) 35%,transparent)}
.mini-pi{display:inline-flex;align-items:center;gap:4px;margin-left:5px}
.mini-pi-tr{display:inline-block;width:32px;height:5px;border-radius:999px;background:var(--surf2);border:1px solid var(--bd);overflow:hidden;vertical-align:middle}
.mini-pi-fl{display:block;height:100%;background:var(--brk)}
.attr-mini{display:inline-flex;align-items:center;gap:5px}
.attr-tag{padding:0.5px 5px;border-radius:4px;font-size:10.5px;font-weight:650}
.attr-tag.pos{background:var(--bad-bg);color:var(--bad)}.attr-tag.neg{background:var(--ok-bg);color:var(--ok)}
@media (max-width:860px){.t8-hero-grid{grid-template-columns:minmax(0,1fr)}}
@media (max-width:600px){.hero-val{font-size:1.95rem}.bkt-row{grid-template-columns:80px 1fr 46px}}`;

const MODE_ZH={FULL_SAT:'卫星日照+地面报文齐全',FULL_SAT_MOS:'卫星日照+地面报文齐全',METAR_ONLY_NO_SAT:'仅地面报文（夜间/无卫星）'};
const PH_ZH={growth:'上午爬坡',peak:'午后冲顶窗',decay:'过峰回落'};
const EXEC_REG_ZH={LOCK_CAP:'锁温封顶',SURGE_SWING:'剧变冲顶',STEADY:'平稳运行'};
const ARCH_META={
  G1_BASIN_VALLEY_FOG:{code:'A1',zh:'盆地河谷雾站'},G2_MARINE_STRATUS_COAST:{code:'A2',zh:'海洋层云海岸'},
  G3_TROPICAL_CONVECTIVE:{code:'A3',zh:'热带对流站'},G4_NA_CONTINENTAL_HIRES:{code:'A4',zh:'北美大陆站'},
  G5_EURASIA_MIDLAT_INLAND:{code:'A5',zh:'欧亚中纬内陆'},G6_ARID_MONSOON_SUBTROP:{code:'A6',zh:'干旱/季风站'},
  G7_HIGHLAND_SH_SUBTROP:{code:'A7',zh:'高原/南半球亚热带'}
};
const REASONS={no_committed_p1:'当天尚无已提交签发',receipt_not_located:'未定位回执',terrain_metadata_after_cut:'地形资料晚于截止'};
const CH_ORDER=[
  {key:'traj_base_c',tl:'ch_traj',name:'热力初值与轨迹',short:'初值走势'},
  {key:'sw_rad_c',tl:'ch_sw',name:'辐射与云光学',short:'日照云光'},
  {key:'le_wet_c',tl:'ch_le',name:'潜热/降水/融雪',short:'湿雨融雪'},
  {key:'entrain_break_c',tl:'ch_ent',name:'破雾与垂直混合',short:'破雾混合'},
  {key:'adv_press_c',tl:'ch_adv',name:'气压变化与风平流',short:'气压风场'},
  {key:'nowcast_trend_c',tl:'ch_now',name:'机场趋势与雷暴预警',short:'临近预警'}
];

function el(tag,attrs,children){
  const n=document.createElement(tag);
  if(attrs)for(const[k,v]of Object.entries(attrs)){
    if(k==='class')n.className=v;
    else if(k==='style')n.setAttribute('style',v);
    else if(k.startsWith('on'))n[k]=v;
    else if(v!=null && v!==false)n.setAttribute(k,String(v));
  }
  if(children!=null){
    const arr=Array.isArray(children)?children:[children];
    for(const c of arr){if(c!=null)n.appendChild(typeof c==='string'?document.createTextNode(c):c);}
  }
  return n;
}
function svgEl(tag,attrs,children){
  const n=typeof document.createElementNS==='function'?document.createElementNS('http://www.w3.org/2000/svg',tag):document.createElement(tag);
  if(attrs)for(const[k,v]of Object.entries(attrs)){if(v!=null && v!==false)n.setAttribute(k,String(v));}
  if(children!=null){
    const arr=Array.isArray(children)?children:[children];
    for(const c of arr){if(c!=null)n.appendChild(typeof c==='string'?document.createTextNode(c):c);}
  }
  return n;
}
const nf=(v,d=1)=>(typeof v==='number'&&Number.isFinite(v))?v.toFixed(d):'0';
const fmtS=(v,d=2)=>(typeof v==='number'&&Number.isFinite(v))?(v>=0?'+':'')+v.toFixed(d):'—';
const fmtH=h=>(typeof h==='number'&&isFinite(h))?(String(Math.floor(h)).padStart(2,'0')+':'+String(Math.round((h-Math.floor(h))*60)%60).padStart(2,'0')):'—';

function bucketGeom(ordered){
  const parsed=ordered.map(b=>{
    const s=String(b||'').trim();
    let m=/^(-?\d+(?:\.\d+)?)°C$/.exec(s); if(m)return{c:Number(m[1]),w:1,finite:true};
    m=/^(-?\d+(?:\.\d+)?)\s*-\s*(-?\d+(?:\.\d+)?)°F$/.exec(s);
    if(m){const lo=Number(m[1]),hi=Number(m[2]);return{c:(0.5*(lo+hi)-32)*5/9,w:(hi-lo+1)*5/9,finite:true}}
    m=/^(?:<=|≤)?\s*(-?\d+(?:\.\d+)?)°C(?:\s+or\s+below)?$/i.exec(s); if(m)return{c:Number(m[1]),w:1,finite:false,tail:'lo'};
    m=/^(?:>=|≥)?\s*(-?\d+(?:\.\d+)?)°C(?:\s+or\s+higher)?$/i.exec(s); if(m)return{c:Number(m[1]),w:1,finite:false,tail:'hi'};
    m=/^(?:<=|≤)?\s*(-?\d+(?:\.\d+)?)°F(?:\s+or\s+below)?$/i.exec(s); if(m)return{c:(Number(m[1])-0.5-32)*5/9,w:10/9,finite:false,tail:'lo'};
    m=/^(?:>=|≥)?\s*(-?\d+(?:\.\d+)?)°F(?:\s+or\s+higher)?$/i.exec(s); if(m)return{c:(Number(m[1])+0.5-32)*5/9,w:10/9,finite:false,tail:'hi'};
    return null;
  });
  const fw=parsed.find(x=>x&&x.finite&&x.w>0)?.w||1;
  return parsed.map((x,i)=>{
    if(x&&x.finite)return x;
    if(x&&x.tail==='lo'&&parsed[i+1]?.finite)return{c:parsed[i+1].c-fw,w:fw,finite:false};
    if(x&&x.tail==='hi'&&parsed[i-1]?.finite)return{c:parsed[i-1].c+fw,w:fw,finite:false};
    return x||{c:null,w:fw,finite:false};
  });
}
function distModeC(bkts,probs,fallback){
  if(!Array.isArray(bkts)||!Array.isArray(probs)||!bkts.length||bkts.length!==probs.length)return fallback;
  const g=bucketGeom(bkts);
  const items=bkts.map((b,i)=>({p:Number(probs[i])||0,c:g[i]?.c,w:g[i]?.w||1})).filter(x=>x.c!=null&&isFinite(x.c)).sort((a,b)=>a.c-b.c);
  if(!items.length)return fallback;
  let k=0; for(let i=1;i<items.length;i++){if(items[i].p>items[k].p)k=i;}
  const cur=items[k], p0=cur.p, pL=k>0?items[k-1].p:0, pR=k+1<items.length?items[k+1].p:0;
  if(pL>1e-6&&pR>1e-6&&p0>=pL&&p0>=pR){
    const d=Math.log(pL)-2*Math.log(p0)+Math.log(pR);
    if(d<-1e-9)return cur.c+cur.w*Math.max(-0.49,Math.min(0.49,0.5*(Math.log(pL)-Math.log(pR))/d));
  }
  return cur.c;
}

function draw(main, snapshot, station, evDate, state, rerender, onManualRefresh){
  const prevScroll=main.querySelector('.tl-scroll');
  const savedTop=(prevScroll && state.lastStation===station)?prevScroll.scrollTop:0;
  state.lastStation=station;
  main.replaceChildren();
  const r=snapshot?.stations[station];
  if(!r){main.appendChild(el('p',null,'该站暂无展示数据'));return}
  const fmt=t=>t?new Intl.DateTimeFormat('zh-CN',{timeZone:r.zone||'UTC',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(t)):'—';
  if(evDate && r.day && r.day!==evDate){main.appendChild(el('p',{class:'muted'},'正在等待所选站日快照'));return;}
  const stale=Date.now()-Date.parse(snapshot.updated)>25*60000;

  main.appendChild(el('div',{class:'toolbar'},[
    el('div',null,[el('strong',null,`${station} · ${r.day||''}`),' ',el('span',{class:'muted'},`更新 ${fmt(snapshot.updated)}`)]),
    el('div',{style:'display:flex;align-items:center;gap:7px;flex-wrap:wrap'},[
      el('button',{type:'button',disabled:state.refreshing,onclick:()=>onManualRefresh()},state.refreshing?'刷新中…':'手动刷新'),
      el('a',{href:`${state.boardUrl}?station=${encodeURIComponent(station)}`,target:'_blank',rel:'noopener'},'独立全屏打开 ↗')
    ])
  ]));
  if(stale)main.appendChild(el('p',{class:'pill brk',style:'margin-bottom:8px'},'快照更新延迟，当前展示最近缓存'));
  if(r.status!=='ready'){main.appendChild(el('p',null,'等待数据 · '+(REASONS[r.status]||r.status)));return;}

  const sab=r.stage_a_bsm||{};
  const mix=sab.mixture||{};
  const m16=sab.metar_16cat||{};
  const s3=sab.s3_pooling||{};
  const tl=Array.isArray(r.timeline)?r.timeline:[];
  const lastF=tl.length?tl[tl.length-1]:null;
  const ua=r.upper_air||{};
  const l2=r.l2_swr||{};
  const flux=r.flux||{};
  const l2Lat=l2.latest;
  const l2Fresh=Boolean(l2Lat && l2Lat.fresh!==false);
  const l2IsL1b=Boolean(l2Lat && l2Lat.source==='himawari_l1b');
  const l2Badge=l2Lat?(l2Fresh?(l2Lat.badge||(l2IsL1b?'葵花 L1b 10m':'葵花 L2 10m')):'葵花 10m 离线'):null;
  const engVer=r.engine_version||'p0_seb_bayes_v18';
  const bkts=Array.isArray(r.buckets)?r.buckets:[];
  const hasSeb=Array.isArray(r.p_seb)&&r.p_seb.length===bkts.length;
  const sebVec=hasSeb?r.p_seb:(Array.isArray(r.probabilities)?r.probabilities:[]);
  const execMeta=r.seb_exec_meta||{};

  const p0Mu=typeof sab.p0_mu_c==='number'&&isFinite(sab.p0_mu_c)?sab.p0_mu_c:null;
  const cfutVal=typeof sab.c_fut_max_c==='number'&&isFinite(sab.c_fut_max_c)?sab.c_fut_max_c:null;
  const rmaxVal=typeof sab.rmax_c==='number'&&isFinite(sab.rmax_c)?sab.rmax_c:(lastF&&typeof lastF.t==='number'?lastF.t:null);
  const muLock=typeof mix.mu_lock_c==='number'?mix.mu_lock_c:(typeof sab.mixture_mu_lock_c==='number'?sab.mixture_mu_lock_c:(typeof sab.mu_fut_c==='number'?sab.mu_fut_c:null));
  const dmuBreak=Math.max(0,Number(mix.dmu_break_c??sab.mixture_dmu_break_c??0)||0);
  const muBreak=typeof mix.mu_break_c==='number'?mix.mu_break_c:(muLock!=null?muLock+dmuBreak:null);
  const piBreak=Math.max(0,Math.min(0.55,Number(mix.pi_break??sab.mixture_pi_break??0)||0));
  const hasBreakFork=(dmuBreak>0.005 || piBreak>0.005);
  const sigEff=typeof mix.sigma_eff_c==='number'?mix.sigma_eff_c:(typeof sab.sigma_fut_c==='number'?sab.sigma_fut_c:null);
  const wSeb=typeof s3.w_seb==='number'?s3.w_seb:(typeof sab.w_seb==='number'?sab.w_seb:null);
  const lamLin=typeof s3.lam_lin==='number'?s3.lam_lin:(typeof sab.lam_lin==='number'?sab.lam_lin:null);
  const pLock=typeof s3.p_peak_locked==='number'?s3.p_peak_locked:(typeof sab.p_peak_locked==='number'?sab.p_peak_locked:null);
  const nParams=typeof s3.n_params==='number'?s3.n_params:11;
  const timpVal=typeof r.seb_timp_c==='number'?r.seb_timp_c:(typeof sab.t_imp_c==='number'?sab.t_imp_c:null);
  const sebEv=typeof r.seb_ev==='number'?r.seb_ev:(typeof r.ev==='number'?r.ev:timpVal);
  const sebLow=typeof r.seb_low==='number'?r.seb_low:(r.low??0);
  const sebHigh=typeof r.seb_high==='number'?r.seb_high:(r.high??0);
  const heroModeC=distModeC(bkts,sebVec,sebEv??timpVal??0);
  const dT=(muLock!=null&&p0Mu!=null)?(muLock-p0Mu):(typeof sab.delta_total_c==='number'?sab.delta_total_c:((timpVal!=null&&p0Mu!=null)?(timpVal-p0Mu):0));

  let modeBkt=execMeta.seb_mode_bucket||null;
  if(!modeBkt && bkts.length){
    let bp=-1; bkts.forEach((b,i)=>{const v=Number(sebVec[i])||0; if(v>bp){bp=v;modeBkt=b;}});
  }
  const hasT8Ch=Boolean(sab.t8_channels && typeof sab.t8_channels==='object');
  const chVals=(()=>{
    if(hasT8Ch){
      const o={}; CH_ORDER.forEach(c=>{o[c.key]=Number(sab.t8_channels[c.key])||0;}); return o;
    }
    const carry=(typeof sab.rho_effective==='number'&&typeof sab.t_dev_c==='number')?(sab.rho_effective*sab.t_dev_c):0;
    const rf=Number(sab.rad_forcing_c)||0, wf=Number(sab.wind_forcing_c)||0, uf=Number(sab.upper_air_forcing_c)||0;
    const rem=(muLock!=null&&cfutVal!=null)?(muLock-cfutVal-rf-wf-uf-carry):0;
    return {traj_base_c:carry+rem,sw_rad_c:rf,le_wet_c:0,entrain_break_c:uf,adv_press_c:wf,nowcast_trend_c:0};
  })();
  const chSum=CH_ORDER.reduce((s,c)=>s+chVals[c.key],0);
  const closureErr=(cfutVal!=null&&muLock!=null)?Math.abs(cfutVal+chSum-muLock):null;

  // 0. SLIM TOP TELEMETRY STRIP
  const obsExp=r.fresh_until?(Date.now()>Date.parse(r.fresh_until)&&!r.live_obs_extended):false;
  const isFullSat=typeof r.mode==='string'&&r.mode.startsWith('FULL_SAT');
  const satPillTxt=l2Lat&&l2Fresh
    ?`${l2Badge} ${Math.round(l2Lat.sw_wm2)}W/m²${l2IsL1b?' (NOAA L1b)':''}`
    :(isFullSat?'卫星日照在线':'夜间/仅地面报');
  const satCls=(isFullSat||(l2Lat&&l2Fresh))?'ok':'brk';
  const uaCls=ua.active?'ok':'brk';
  const uaTxt=ua.active?`高空 ${ua.level||'850'}hPa${lastF&&lastF.blh!=null?` · 混合高 ${Math.round(lastF.blh)}m`:''}`:'高空离线';

  const clim=r.climate||{}, mc=r.month_context||{};
  const rawArch=String(r.archetype||sab.climate_group||'');
  const archInf=ARCH_META[rawArch];
  const archLbl=archInf?`${archInf.code} ${archInf.zh}`:(rawArch||'全网收缩');

  const climFold=el('details',Object.assign({class:'t8-fold clim-bar',ontoggle:e=>{state.showClim=Boolean(e.currentTarget?.open)}},state.showClim?{open:''}:{}),[
    el('summary',{title:'当月 10 年气候基线（层级经验贝叶斯收缩，零单站特权）'},`${archLbl} · 层级先验收缩 · 零单站特权 ▾`),
    el('div',{class:'t8-fold-panel'},[
      el('div',{class:'t8-clim-kv'},[
        clim.koppen?el('span',null,['柯本只读',el('b',null,`${clim.koppen} ${clim.label_zh||''}`)]):null,
        typeof mc.tmax10_p50==='number'?el('span',null,['10年日高P50',el('b',null,`${mc.tmax10_p50.toFixed(1)}°C`)]):null,
        typeof mc.kt_p50==='number'?el('span',null,['10年晴空Kt',el('b',null,mc.kt_p50.toFixed(2))]):null,
        typeof mc.soil_wetness_p50==='number'?el('span',null,['10年土湿',el('b',null,`${Math.round(mc.soil_wetness_p50*100)}%`)]):null,
        typeof mc.blh_p50_m==='number'?el('span',null,['午间混合高',el('b',null,`${Math.round(mc.blh_p50_m)}m`)]):null,
        typeof mc.onshore_dt_cph==='number'?el('span',null,[mc.onshore_dt_cph>=0.05?'当月向岸保温':'当月海/湖风冷',el('b',null,`${fmtS(mc.onshore_dt_cph,2)}°C/h`)]):null
      ])
    ])
  ]);
  const glossFold=el('details',Object.assign({class:'t8-fold',ontoggle:e=>{state.showGloss=Boolean(e.currentTarget?.open)}},state.showGloss?{open:''}:{}),[
    el('summary',null,'📖 底层公式速查 ▾'),
    el('div',{class:'t8-fold-panel'},[
      el('div',{class:'t8-gloss-grid'},[
        el('div',null,[
          el('h4',null,'1. A2 二元闭合混合核 (A2_TWO_STATE_MIXTURE)'),
          el('p',null,'T_fut ~ (1−π_break)·t_ν(μ_lock, σ_eff) + π_break·t_ν(μ_break, σ_eff)，经已出最高温 R_max 左删失得到纯物理权威 P_seb（零 0.14 偏置）。')
        ]),
        el('div',null,[
          el('h4',null,'2. SEB 6 大正交通道闭环'),
          el('p',null,'μ_lock = c_fut_max + 6 大无重叠物理通道（27 维 φ 完全划分），叠加破云补涨 Δμ_break 得 μ_break。')
        ]),
        el('div',null,[
          el('h4',null,'3. 纯物理视角隔离'),
          el('p',null,'本面板聚焦不掺盘前预报的纯实况物理状态机与权威概率；融合后的正式服务概率请见上方融合卡片。')
        ])
      ])
    ])
  ]);

  main.appendChild(el('div',{class:'t8-telemetry'},[
    el('div',{class:'t8-tel-left'},[
      el('span',{class:'pill lock',title:`引擎版本 ${engVer} · A2_TWO_STATE_MIXTURE + S3_COND_M1_PRESERVE_P0_11 (${nParams}全局标量)`},`T8 盘中物理引擎（双态混合 · ${nParams}标量极简融合）`),
      el('span',{class:'pill '+(obsExp?'brk':'ok'),title:`地面 AWC 16 类全字段报文，最新观测 ${fmt(r.observation||r.cutoff)}`},[el('span',{class:'dot'}),`地面报文 ${fmt(r.observation||r.cutoff)}${m16.is_speci?' · 突发报':''}`]),
      el('span',{class:'pill '+satCls,title:MODE_ZH[r.mode]||r.mode},[el('span',{class:'dot'}),satPillTxt]),
      el('span',{class:'pill '+uaCls,title:'850/700hPa 高空廓线与边界层混合高度 BLH'},[el('span',{class:'dot'}),uaTxt])
    ]),
    el('div',{class:'t8-tel-right'},[climFold, glossFold])
  ]));

  // 0b. PROMINENT 1-LINE PLAIN-CHINESE VERDICT BANNER ("一句话盘中研判")
  const topDriver=[...CH_ORDER].map(c=>({name:c.name,v:chVals[c.key]})).sort((a,b)=>Math.abs(b.v)-Math.abs(a.v))[0];
  const dirTxt=dT>=0.20?`较盘前偏暖 ${fmtS(dT,2)}°C`:(dT<=-0.20?`较盘前偏冷 ${fmtS(dT,2)}°C`:'与盘前预报基本持平');
  const drvTxt=(topDriver && Math.abs(topDriver.v)>=0.06)?`主因「${topDriver.name}」${topDriver.v>0?'推温':'压温'} ${fmtS(topDriver.v,2)}°C`:'各物理通道基本平衡';
  const brkTxt=hasBreakFork
    ?`存在 ${(piBreak*100).toFixed(1)}% 破云冲高风险（破云可多涨 +${dmuBreak.toFixed(2)}°C 至 ${muBreak!=null?muBreak.toFixed(2)+'°C':'—'}），谨防低估高温桶`
    :'当前无低云锁顶，走单一剧本';
  const lockNote=pLock!=null?(pLock>=0.72?`封顶概率 ${(pLock*100).toFixed(0)}%，大概率已见顶、慎追高`:`封顶概率 ${(pLock*100).toFixed(0)}%，头号桶指向 ${modeBkt||'—'}`):`头号桶指向 ${modeBkt||'—'}`;
  const bannerTone=hasBreakFork&&piBreak>=0.08?'tone-brk':(dT>=0.25?'tone-bad':(dT<=-0.25||(pLock!=null&&pLock>=0.75)?'tone-ok':''));
  main.appendChild(el('div',{class:`t8-summary-banner ${bannerTone}`},[
    el('span',{class:'t8-summary-tag'},'一句话盘中研判'),
    el('span',null,[el('strong',null,dirTxt),'；',drvTxt,'；',brkTxt,'；',lockNote,'。'])
  ]));

  // 1. SECTION 1 — T8 HERO SPLIT (Plain-Chinese Two-State Fork + Pure-Physical Buckets)
  const buildForkSvg=()=>{
    const pts=[rmaxVal,p0Mu,muLock,hasBreakFork?muBreak:null].filter(v=>typeof v==='number'&&isFinite(v));
    if(!pts.length)return null;
    const rawMin=Math.min(...pts),rawMax=Math.max(...pts),pad=Math.max(1.2,(rawMax-rawMin)*0.34),lo=rawMin-pad,hi=rawMax+pad;
    const W=520,H=98,padL=28,padR=28,axisY=50,plotW=W-padL-padR;
    const xOf=v=>padL+plotW*Math.max(0,Math.min(1,(v-lo)/Math.max(0.5,hi-lo))),clampX=(x,m)=>Math.max(padL+m,Math.min(W-padR-m,x)),nodes=[];
    nodes.push(svgEl('line',{x1:padL,x2:W-padR,y1:axisY,y2:axisY,stroke:'var(--bd)','stroke-width':3,'stroke-linecap':'round'}));
    const xR=rmaxVal!=null?xOf(rmaxVal):null,xP0=p0Mu!=null?xOf(p0Mu):null;
    if(xR!=null){if(xR>padL+2)nodes.push(svgEl('rect',{x:padL,y:axisY-6,width:nf(xR-padL),height:12,rx:3,fill:'var(--bad)','fill-opacity':0.14}));nodes.push(svgEl('line',{x1:nf(xR),x2:nf(xR),y1:axisY-13,y2:axisY+13,stroke:'var(--bad)','stroke-width':2}));}
    if(xP0!=null)nodes.push(svgEl('line',{x1:nf(xP0),x2:nf(xP0),y1:axisY-10,y2:axisY+10,stroke:'var(--muted)','stroke-width':1.3,'stroke-dasharray':'3 2'}));
    const botY1=axisY+27,botY2=axisY+43;
    if(xR!=null&&xP0!=null){
      if(Math.abs(xR-xP0)>=102){nodes.push(svgEl('text',{x:nf(clampX(xR,42)),y:botY1,'text-anchor':'middle','font-size':10,'font-weight':700,fill:'var(--bad)'},`已出最高 ${rmaxVal.toFixed(1)}°`),svgEl('text',{x:nf(clampX(xP0,36)),y:botY1,'text-anchor':'middle','font-size':10,fill:'var(--muted)'},`盘前 ${p0Mu.toFixed(2)}°`));}
      else{const rL=xR<=xP0,xLt=rL?xR:xP0,xRt=rL?xP0:xR;if(xLt>=padL+84&&xRt<=W-padR-84){nodes.push(svgEl('text',{x:nf(xR+(rL?-6:6)),y:botY1,'text-anchor':rL?'end':'start','font-size':10,'font-weight':700,fill:'var(--bad)'},`已出最高 ${rmaxVal.toFixed(1)}°`),svgEl('text',{x:nf(xP0+(rL?6:-6)),y:botY1,'text-anchor':rL?'start':'end','font-size':10,fill:'var(--muted)'},`盘前 ${p0Mu.toFixed(2)}°`));}else{nodes.push(svgEl('text',{x:nf(clampX(xR,42)),y:botY1,'text-anchor':'middle','font-size':10,'font-weight':700,fill:'var(--bad)'},`已出最高 ${rmaxVal.toFixed(1)}°`),svgEl('line',{x1:nf(xP0),x2:nf(xP0),y1:axisY+11,y2:botY2-10,stroke:'var(--muted)','stroke-width':0.9,'stroke-dasharray':'2 2','stroke-opacity':0.6}),svgEl('text',{x:nf(clampX(xP0,36)),y:botY2,'text-anchor':'middle','font-size':10,fill:'var(--muted)'},`盘前 ${p0Mu.toFixed(2)}°`));}}
    }else if(xR!=null){nodes.push(svgEl('text',{x:nf(clampX(xR,42)),y:botY1,'text-anchor':'middle','font-size':10,'font-weight':700,fill:'var(--bad)'},`已出最高 ${rmaxVal.toFixed(1)}°`));}
    else if(xP0!=null){nodes.push(svgEl('text',{x:nf(clampX(xP0,36)),y:botY1,'text-anchor':'middle','font-size':10,fill:'var(--muted)'},`盘前 ${p0Mu.toFixed(2)}°`));}
    const xL=muLock!=null?xOf(muLock):null,xBReal=(hasBreakFork&&muBreak!=null)?xOf(muBreak):null,xBVis=(xBReal!=null&&xL!=null)?Math.min(W-padR,Math.max(xBReal,xL+18)):xBReal;
    if(xL!=null&&xBVis!=null){nodes.push(svgEl('line',{x1:nf(xL),x2:nf(xBVis),y1:axisY,y2:axisY,stroke:'var(--brk)','stroke-width':4.5,'stroke-dasharray':'5 3'}));if(xBVis-xL>=34)nodes.push(svgEl('text',{x:nf((xL+xBVis)/2),y:axisY-11,'text-anchor':'middle','font-size':9.5,'font-weight':800,fill:'var(--brk)'},`+${dmuBreak.toFixed(2)}°`));}
    const lockWtPct=(1-piBreak)*100,brkWtPct=piBreak*100;
    if(xL!=null&&xBVis!=null&&muBreak!=null){
      const midX=(xL+xBVis)/2,topY=18,lxA=Math.max(padL+128,Math.min(xL-4,midX-8)),bxA=Math.min(W-padR-128,Math.max(xBVis+4,midX+8));
      nodes.push(svgEl('line',{x1:nf(xL),x2:nf(Math.min(xL,lxA)),y1:axisY-8,y2:topY+4,stroke:'var(--lock)','stroke-width':1,'stroke-opacity':0.45}),svgEl('line',{x1:nf(xBVis),x2:nf(Math.max(xBVis,bxA)),y1:axisY-8,y2:topY+4,stroke:'var(--brk)','stroke-width':1,'stroke-opacity':0.45}));
      nodes.push(svgEl('text',{x:nf(lxA),y:topY,'text-anchor':'end','font-size':10.5,'font-weight':800,fill:'var(--lock)'},`锁云态 ${muLock.toFixed(2)}° (${lockWtPct.toFixed(1)}%)`),svgEl('text',{x:nf(bxA),y:topY,'text-anchor':'start','font-size':10.5,'font-weight':800,fill:'var(--brk)'},`破云态 ${muBreak.toFixed(2)}° (${brkWtPct.toFixed(1)}%)`));
    }else if(xL!=null){const anc=xL>W-padR-85?'end':(xL<padL+85?'start':'middle');nodes.push(svgEl('text',{x:nf(xL),y:20,'text-anchor':anc,'font-size':10.5,'font-weight':800,fill:'var(--lock)'},`综合物理中心 ${muLock.toFixed(2)}° (100%)`));}
    if(xL!=null)nodes.push(svgEl('circle',{cx:nf(xL),cy:axisY,r:6.5,fill:'var(--lock)',stroke:'var(--surf)','stroke-width':2},[svgEl('title',null,`${hasBreakFork?'锁云态（维持现状）':'综合物理中心'} (μ_lock) ${muLock.toFixed(2)}°C，权重 ${lockWtPct.toFixed(2)}%`)]));
    if(xBVis!=null&&muBreak!=null)nodes.push(svgEl('circle',{cx:nf(xBVis),cy:axisY,r:6.5,fill:'var(--brk)',stroke:'var(--surf)','stroke-width':2},[svgEl('title',null,`破云态（若破云补涨 μ_break）${muBreak.toFixed(2)}°C（+${dmuBreak.toFixed(2)}°C），权重 ${brkWtPct.toFixed(2)}%`)]));
    return svgEl('svg',{class:'viz-svg t8-fork-svg',viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':'锁云态与破云态温度轴'},nodes);
  };
  const buildForkLegend=()=>{
    const lockWtPct=(1-piBreak)*100,brkWtPct=piBreak*100,items=[];
    if(muLock!=null)items.push(el('span',{class:'fork-lg-item',title:`锁云态（维持现状）权重 ${lockWtPct.toFixed(2)}%`},[el('span',{class:'fork-lg-dot',style:'background:var(--lock)'}),el('span',{style:'color:var(--lock);font-weight:700'},hasBreakFork?`综合物理中心（维持现状） ${muLock.toFixed(2)}°C`:`综合物理中心 ${muLock.toFixed(2)}°C`),el('span',{class:'fork-lg-wt lock'},`锁云态权重 ${lockWtPct.toFixed(2)}%`)]));
    if(hasBreakFork&&muBreak!=null)items.push(el('span',{class:'fork-lg-item',title:`破云态（若破云补涨）权重 ${brkWtPct.toFixed(2)}%`},[el('span',{class:'fork-lg-dot',style:'background:var(--brk)'}),el('span',{style:'color:var(--brk);font-weight:700'},`若破云补涨 ${muBreak.toFixed(2)}°C (+${dmuBreak.toFixed(2)}°)`),el('span',{class:'fork-lg-wt brk'},`破云态权重 ${brkWtPct.toFixed(2)}%`)]));
    if(rmaxVal!=null)items.push(el('span',{class:'fork-lg-item'},[el('span',{class:'fork-lg-bar',style:'background:var(--bad)'}),el('span',{style:'color:var(--bad);font-weight:600'},`已出最高 ${rmaxVal.toFixed(1)}°C`)]));
    if(p0Mu!=null)items.push(el('span',{class:'fork-lg-item'},[el('span',{class:'fork-lg-dash'}),el('span',{style:'color:var(--muted)'},`盘前 P0 ${p0Mu.toFixed(2)}°C`)]));
    return items.length?el('div',{class:'fork-legend'},items):null;
  };

  const piPct=piBreak*100;
  const piBarPct=Math.max(0,Math.min(100,(piBreak/0.55)*100));
  const piActive=piBreak>0.05;
  const tensionNote=hasBreakFork
    ?`破云概率 ${piPct.toFixed(1)}%，若云散放晴可补涨 +${dmuBreak.toFixed(2)}°C 至 ${muBreak!=null?muBreak.toFixed(2)+'°C':'—'}，模型主动保留高温桶概率、拒绝过早锁死。`
    :`当前无低云锁顶，破云分叉不激活，温度走势按单一剧本收敛于综合物理中心 ${muLock!=null?muLock.toFixed(2)+'°C':'—'}。`;

  const regKey=execMeta.regime?String(execMeta.regime):null;
  const regCls=regKey==='LOCK_CAP'?'ok':(regKey==='SURGE_SWING'?'bad':'');
  const heroTempC=(muLock!=null?muLock:(timpVal!=null?timpVal:(sebEv!=null?sebEv:heroModeC)));

  const pkH=typeof sab.peak_hour_local==='number'&&isFinite(sab.peak_hour_local)?sab.peak_hour_local:null,h2p=typeof sab.hours_to_peak==='number'&&isFinite(sab.hours_to_peak)?sab.hours_to_peak:null;
  const fmtHM=h=>{const m=Math.round(((h%24)+24)%24*60);return `${String(Math.floor(m/60)%24).padStart(2,'0')}:${String(m%60).padStart(2,'0')}`;};
  const pkRegZh={NORMAL_SOLAR:'午后日照峰',NOCTURNAL_WARM_ADV:'⚡夜间暖锋延后',EARLY_COLD_FRONT:'❄凌晨冷锋早峰'}[sab.peak_regime]||'午后日照峰';
  const pkRegCls=sab.peak_regime==='NOCTURNAL_WARM_ADV'?'bad':(sab.peak_regime==='EARLY_COLD_FRONT'?'lock':'brk');
  const pkStatus=h2p==null?'':(Math.abs(h2p)<=0.5?'🎯 临近见顶窗口':(h2p>0?`距见顶还有 ${h2p.toFixed(1)}h`:`已过预计峰 ${Math.abs(h2p).toFixed(1)}h`));
  const pkBanner=pkH!=null?el('div',{class:'peak-banner',title:`v12 24h 抛物线推算最高温时刻（当地 ${fmtHM(pkH)}${sab.peak_hour_day_local!=null?`，白昼主峰 ${String(sab.peak_hour_day_local).padStart(2,'0')}:00`:''}${sab.post_pk_adv>0.15?`，后续暖平流 +${Number(sab.post_pk_adv).toFixed(1)}°C`:''}）`},[el('div',{class:'pk-meta'},[el('span',{style:'color:var(--muted);font-weight:600'},'推算最高温时刻'),el('span',{class:'pk-time'},fmtHM(pkH)),el('span',{class:'pill '+pkRegCls},pkRegZh)]),pkStatus?el('span',{class:'pill '+(h2p!=null&&h2p<-0.5?'ok':'brk')},pkStatus):null]):null;

  const leftHero=el('div',{class:'panel'},[
    el('div',{class:'panel-hd'},[
      el('h2',{title:'A2_TWO_STATE_MIXTURE 二元闭合混合状态机'},'盘中双态温度研判'),
      el('div',{style:'display:flex;gap:5px;flex-wrap:wrap'},[
        regKey?el('span',{class:'pill '+regCls,title:`执行三态 ${regKey}`},EXEC_REG_ZH[regKey]||regKey):null,
        typeof sab.tau==='number'?el('span',{class:'pill lock',title:`太阳累积升温进度 τ=${(sab.tau*100).toFixed(1)}%`},`白天进度 ${Math.round(sab.tau*100)}% · ${PH_ZH[sab.solar_phase]||''}`):null
      ])
    ]),
    el('div',{class:'hero-top'},[
      el('div',{class:'hero-main-temp'},[
        el('div',{class:'hero-val',title:`综合物理中心 μ_lock（维持现状核心峰值${timpVal!=null?`；含保底与破云期望均值 ${timpVal.toFixed(2)}°C`:''}）`},[heroTempC.toFixed(2),el('small',null,'°C')]),
        modeBkt?el('span',{class:'pill teal',title:'纯物理概率第一名的主力温度桶 (MODE)'},`头号桶 ${modeBkt}`):null,
        el('span',{class:'pill '+(dT>=0.15?'bad':(dT<=-0.15?'ok':'')),title:'综合物理中心相对盘前 P0 的修正'},`较盘前 ${fmtS(dT,2)}°C`)
      ]),
      rmaxVal!=null?el('span',{class:'pill bad',title:'今日已报实况最高温硬下界 R_max'},`已出最高温（保底）${rmaxVal.toFixed(1)}°C`):null
    ]),
    pkBanner,
    el('div',{class:'hero-kv-row'},[
      el('span',{title:'80% 把握落点区间 (P10–P90)'},['八成落点区间 ',el('b',null,`${sebLow.toFixed(2)} ~ ${sebHigh.toFixed(2)}°C`)]),
      sigEff!=null?el('span',{title:`校准后有效波动尺度 σ_eff（厚尾自由度 ν=${(sab.nu??6).toFixed(1)}）`},['波动宽度 ',el('b',null,`±${sigEff.toFixed(2)}°`)]):null
    ]),
    el('div',{class:'fork-wrap'},[
      buildForkSvg(),
      buildForkLegend(),
      !hasBreakFork?el('div',{class:'fork-calm',title:'低云未锁顶或夜间无云散冲高分叉（π_break ≤ 0.5% 且 Δμ_break ≤ 0.005°C）'},[
        el('span',null,'当前无低云锁顶 · 单一剧本（无需破云）'),
        el('span',{class:'muted'},'橙点仅在低云可能破散时出现')
      ]):null
    ]),
    el('div',{class:'tension-box'},[
      el('div',{class:'tension-hd'},[
        el('strong',{style:piActive?'color:var(--brk)':undefined,title:'π_break：低云撕裂转晴的概率（上限 55%）'},'破云概率（0%–55% 上限）'),
        el('strong',{style:piActive?'color:var(--brk)':'color:var(--lock)'},`${piPct.toFixed(1)}%${hasBreakFork?` · 破云可多涨 +${dmuBreak.toFixed(2)}°C`:''}`)
      ]),
      el('div',{class:'tension-track'},[el('div',{class:'tension-fill'+(piActive?' active':''),style:`width:${piBarPct.toFixed(1)}%`})]),
      el('div',{class:'tension-ticks'},[el('span',null,'0% 无破云'),el('span',null,'15% 留意'),el('span',null,'35% 高风险'),el('span',null,'55% 上限')]),
      el('div',{class:'tension-note'},[el('strong',null,'双态解读：'),tensionNote])
    ])
  ]);

  const bGeom=bucketGeom(bkts);
  const allBktRows=bkts.map((b,i)=>{
    const p=Math.max(0,Number(sebVec[i])||0);
    const dead=p<0.0005 && rmaxVal!=null && bGeom[i]?.c!=null && (bGeom[i].c+0.5*(bGeom[i].w||1))<=rmaxVal+0.05;
    return {b,i,p,dead};
  });
  const firstLiveIdx=allBktRows.findIndex(x=>!x.dead && x.p>=0.0005);
  const lastLiveIdx=[...allBktRows].reverse().findIndex(x=>x.p>=0.002);
  const endIdx=lastLiveIdx>=0?(allBktRows.length-1-lastLiveIdx):(allBktRows.length-1);
  const startIdx=Math.max(0,(firstLiveIdx>=0?firstLiveIdx:0)-1);
  const shownBkts=allBktRows.slice(startIdx,endIdx+1);
  const maxBktP=Math.max(...shownBkts.map(x=>x.p),0.15);

  const rightHero=el('div',{class:'panel'},[
    el('div',{class:'panel-hd'},[
      el('h2',{title:'单一权威纯物理分箱概率 P_seb（不掺盘前预报，车道 A 参考）'},'纯物理分箱概率（车道 A）'),
      el('div',{style:'display:flex;gap:5px;flex-wrap:wrap'},[
        pLock!=null?el('span',{class:'pill '+(pLock>=0.70?'ok':(pLock>=0.40?'brk':'lock')),title:'p_peak_locked：最高温停在当前保底桶不再破顶的概率'},`保底桶封顶概率 ${(pLock*100).toFixed(1)}%`):null
      ])
    ]),
    el('div',{class:'bkt-list'},shownBkts.map(row=>{
      const isMode=modeBkt===row.b;
      const isB0=row.i===firstLiveIdx;
      return el('div',{class:`bkt-row${isMode?' is-mode':''}${row.dead?' is-dead':''}`},[
        el('span',{class:'bkt-lbl'},[
          row.b,
          isMode?el('span',{class:'pill teal',style:'padding:0 5px;font-size:9.5px',title:'主力众数桶 MODE'},'头号桶'):null,
          (!isMode && isB0)?el('span',{class:'pill lock',style:'padding:0 4px;font-size:9.5px',title:'最低存活保底桶 b0'},'保底桶'):null
        ]),
        row.dead
          ?el('span',{class:'muted',style:'font-size:10.5px'},'× 已淘汰（低于已出最高温）')
          :el('div',{class:'bkt-track'},[el('div',{class:'bkt-fill',style:`width:${Math.max(2,(row.p/maxBktP)*100).toFixed(1)}%`})]),
        el('span',{class:'bkt-pct'},row.dead?'0.0%':`${(row.p*100).toFixed(1)}%`)
      ]);
    }))
  ]);
  main.appendChild(el('div',{class:'t8-hero-grid'},[leftHero, rightHero]));

  // 2. SECTION 2 — 6-CHANNEL WATERFALL BRIDGE + PLAIN-CHINESE LIVE EVIDENCE
  const buildWaterfallSvg=()=>{
    const baseT=cfutVal!=null?cfutVal:((muLock!=null)?(muLock-chSum):0);
    let cur=baseT;
    const rowsW=[{label:'盘前基准高点',kind:'base',s:baseT,e:baseT,v:baseT}];
    CH_ORDER.forEach(c=>{
      const v=chVals[c.key];
      const next=cur+v;
      rowsW.push({label:c.name,kind:'step',s:cur,e:next,v});
      cur=next;
    });
    const lockT=muLock!=null?muLock:cur;
    rowsW.push({label:hasBreakFork?'综合物理中心（维持现状）':'综合物理中心',kind:'lock',s:lockT,e:lockT,v:lockT});
    if(hasBreakFork && muBreak!=null){
      rowsW.push({label:`若破云补涨 (${(piBreak*100).toFixed(0)}%)`,kind:'brk',s:lockT,e:muBreak,v:dmuBreak});
    }
    const allX=[];
    rowsW.forEach(rw=>{allX.push(rw.s,rw.e);});
    const xMinRaw=Math.min(...allX), xMaxRaw=Math.max(...allX);
    const span=Math.max(1.2,xMaxRaw-xMinRaw);
    const xMin=xMinRaw-span*0.18, xMax=xMaxRaw+span*0.20;
    const W=920, rowH=23, padT=8, padB=22, lblW=142, padR=88, plotW=W-lblW-padR;
    const H=padT+rowsW.length*rowH+padB;
    const xOf=v=>lblW+plotW*((v-xMin)/Math.max(0.5,xMax-xMin));

    const nodes=[];
    for(let k=0;k<=4;k++){
      const tv=xMin+(xMax-xMin)*(k/4), xx=xOf(tv);
      nodes.push(svgEl('line',{x1:nf(xx),x2:nf(xx),y1:padT,y2:nf(H-padB),stroke:'var(--bd)','stroke-width':0.7,'stroke-dasharray':'2 3'}));
      nodes.push(svgEl('text',{x:nf(xx),y:nf(H-7),'text-anchor':'middle','font-size':10,fill:'var(--muted)'},`${tv.toFixed(1)}°`));
    }
    rowsW.forEach((rw,idx)=>{
      const ry=padT+idx*rowH, cy=ry+rowH*0.5;
      if(rw.kind==='lock')nodes.push(svgEl('rect',{x:4,y:nf(ry),width:W-8,height:rowH,rx:4,fill:'var(--lock)','fill-opacity':0.08}));
      else if(rw.kind==='brk')nodes.push(svgEl('rect',{x:4,y:nf(ry),width:W-8,height:rowH,rx:4,fill:'var(--brk)','fill-opacity':0.08}));
      else if(idx%2===1)nodes.push(svgEl('rect',{x:4,y:nf(ry),width:W-8,height:rowH,rx:4,fill:'var(--fg)','fill-opacity':0.024}));

      nodes.push(svgEl('text',{x:lblW-10,y:nf(cy+3.5),'text-anchor':'end','font-size':11,'font-weight':(rw.kind==='base'||rw.kind==='lock'||rw.kind==='brk')?700:500,fill:rw.kind==='brk'?'var(--brk)':(rw.kind==='lock'?'var(--lock)':'var(--fg)')},rw.label));
      const x1=xOf(rw.s), x2=xOf(rw.e);
      if(rw.kind==='base'||rw.kind==='lock'){
        const col=rw.kind==='lock'?'var(--lock)':'var(--muted)';
        nodes.push(svgEl('line',{x1:nf(x1),x2:nf(x1),y1:nf(ry+3),y2:nf(ry+rowH-3),stroke:col,'stroke-width':2.5}));
        nodes.push(svgEl('circle',{cx:nf(x1),cy:nf(cy),r:4,fill:col}));
        nodes.push(svgEl('text',{x:nf(x1+8),y:nf(cy+3.5),'text-anchor':'start','font-size':10.5,'font-weight':800,fill:col},`${rw.v.toFixed(2)}°C`));
      } else if(rw.kind==='brk'){
        const bx=Math.min(x1,x2), bw=Math.max(4,Math.abs(x2-x1));
        nodes.push(svgEl('rect',{x:nf(bx),y:nf(ry+5),width:nf(bw),height:rowH-10,rx:3,fill:'var(--brk)','fill-opacity':0.22,stroke:'var(--brk)','stroke-width':1.5,'stroke-dasharray':'4 2'}));
        nodes.push(svgEl('text',{x:nf(bx+bw+7),y:nf(cy+3.5),'text-anchor':'start','font-size':10.5,'font-weight':800,fill:'var(--brk)'},`+${rw.v.toFixed(2)}° → ${rw.e.toFixed(2)}°C`));
      } else {
        const isPos=rw.v>0.004, isNeg=rw.v<-0.004;
        const col=isPos?'var(--bad)':(isNeg?'var(--ok)':'var(--off)');
        if(isPos||isNeg){
          const bx=Math.min(x1,x2), bw=Math.max(3,Math.abs(x2-x1));
          nodes.push(svgEl('rect',{x:nf(bx),y:nf(ry+5),width:nf(bw),height:rowH-10,rx:3,fill:col,'fill-opacity':0.85}));
          nodes.push(svgEl('text',{x:nf(isPos?(bx+bw+6):(bx-6)),y:nf(cy+3.5),'text-anchor':isPos?'start':'end','font-size':10,'font-weight':700,fill:col},`${fmtS(rw.v,2)}°`));
        } else {
          nodes.push(svgEl('circle',{cx:nf(x1),cy:nf(cy),r:2.5,fill:'var(--off)'}));
          nodes.push(svgEl('text',{x:nf(x1+6),y:nf(cy+3.5),'text-anchor':'start','font-size':9.5,fill:'var(--muted)'},'0.00°'));
        }
        if(idx<rowsW.length-2){
          nodes.push(svgEl('line',{x1:nf(x2),x2:nf(x2),y1:nf(ry+rowH-4),y2:nf(ry+rowH+5),stroke:'var(--bd)','stroke-width':1,'stroke-dasharray':'2 2'}));
        }
      }
    });
    return svgEl('svg',{class:'viz-svg',viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':'今日最高温 6 大物理拆解瀑布图'},nodes);
  };

  const chip=(txt,hotCls,tip)=>el('span',{class:'ev-chip'+(hotCls?' '+hotCls:''),title:tip},txt);
  const t01Txt=m16.temp_01_c!=null?`${Number(m16.temp_01_c).toFixed(m16.is_subdegree?1:0)}° / ${m16.dew_01_c!=null?Number(m16.dew_01_c).toFixed(m16.is_subdegree?1:0)+'°':'—'}`:(lastF?`${(lastF.t??0).toFixed(0)}° / ${(lastF.td??0).toFixed(0)}°`:'—');
  const tdev01=typeof mix.t_dev_01_c==='number'?mix.t_dev_01_c:(typeof sab.t_dev_c==='number'?sab.t_dev_c:null);
  const dpSyn=typeof m16.dp_syn_hpa_h==='number'?m16.dp_syn_hpa_h:0;
  const gustEx=typeof m16.gust_excess==='number'?m16.gust_excess:0;
  const zBrk=typeof m16.z_brk==='number'?m16.z_brk:0;
  const trSig=typeof m16.trend_sig==='number'?m16.trend_sig:0;
  const cbase=m16.cloud_base_ft!=null?Number(m16.cloud_base_ft):null;
  const dt850=(()=>{
    const b8=tl.find(x=>x.h>=8&&x.t850!=null)||tl.find(x=>x.t850!=null);
    return (lastF&&lastF.t850!=null&&b8)?(lastF.t850-b8.t850):null;
  })();

  const evByKey={
    traj_base_c:[
      chip(`${m16.is_subdegree?'0.1°C 高精':'实况'}温露 ${t01Txt}`,m16.is_subdegree?'hot-cool':'','最新实况气温与露点'),
      tdev01!=null?chip(`较预期${tdev01>=0?'偏暖':'偏冷'} ${Math.abs(tdev01).toFixed(2)}°`,Math.abs(tdev01)>=0.8?(tdev01>0?'hot-warm':'hot-cool'):'','t_dev 实况相对盘前曲线温差'):null,
      typeof sab.rho_effective==='number'?chip(`实况留存度 ${(sab.rho_effective*100).toFixed(0)}%${(typeof sab.m4_convergence_gate==='number'&&sab.m4_convergence_gate>0.05)?' M4↓':''}`,'',(typeof sab.m4_convergence_gate==='number'&&sab.m4_convergence_gate>0.05)?`ρ_eff(τ) 经 M4 晴空收敛动态阻尼下调：静态 ρ_0 ${(typeof sab.rho_static==='number'?(sab.rho_static*100).toFixed(0):'—')}% → ${(sab.rho_effective*100).toFixed(0)}%（g_m4=${(sab.m4_convergence_gate*100).toFixed(0)}%，κ=${typeof sab.m4_rho_damp_kappa==='number'?sab.m4_rho_damp_kappa.toFixed(2):'0.45'}）`:'ρ(τ) 当前温差保留到收盘最高温的比例'):null,
      typeof sab.yday_err_c==='number'&&Math.abs(sab.yday_err_c)>=0.2?chip(`昨日误差 ${fmtS(sab.yday_err_c,2)}°`,'','昨日实况与预报误差'):null
    ],
    sw_rad_c:[
      l2Lat&&l2Fresh?chip(`${l2Badge} ${Math.round(l2Lat.sw_wm2)}W/m²`,l2Lat.sw_wm2>=450?'hot-warm':'','卫星实测落地阳光功率'):chip(MODE_ZH[r.mode]||'仅地面报',''),
      cbase!=null?chip(cbase>=20000?'晴空无低云':`低云底 ${Math.round(cbase)}ft`,cbase<=2000?'hot-warn':'','最低有效云底高度'):chip('云底未知',''),
      chip(`日照截止 ${fmtH(typeof r.cutoff_hour==='number'?r.cutoff_hour:16.75)}`,'','午后停止日照净增温的时刻')
    ],
    le_wet_c:[
      (lastF&&typeof lastF.t==='number'&&typeof lastF.td==='number')?chip(`温露差 ${(lastF.t-lastF.td).toFixed(1)}°C`,(lastF.t-lastF.td)<=2.0?'hot-cool':'','温露差越小空气越潮湿'):null,
      (typeof sab.snow_melt_pin==='number'&&sab.snow_melt_pin>=0.02)?chip(`0°C 融雪吸热 ${sab.snow_melt_pin.toFixed(2)}`,'hot-cool','冰雪融化吸热钉死 0°C'):chip('无融雪相变','')
    ],
    entrain_break_c:[
      chip(`破雾信号 ${fmtS(zBrk,2)}`,zBrk>=0.45?'hot-warn':(zBrk<=-0.45?'hot-cool':''),'z_brk 综合露点/云底/能见度/阵风破雾指数'),
      gustEx>0.05?chip(`阵风 +${gustEx.toFixed(1)}m/s`,gustEx>=3.5?'hot-warn':'','阵风超额增强垂直混合'):chip('无阵风',''),
      typeof flux.inversion_strength_c==='number'?chip(`头顶逆温 ${fmtS(flux.inversion_strength_c,1)}°`,flux.inversion_strength_c>=1.5?'hot-cool':'','低空逆温暖盖压制强度'):null,
      lastF&&lastF.blh!=null?chip(`混合高度 ${Math.round(lastF.blh)}m`,'','边界层垂直混合高度 BLH'):null
    ],
    adv_press_c:[
      chip(`气压变化 ${fmtS(dpSyn,2)} hPa/h`,dpSyn<=-0.4?'hot-warm':(dpSyn>=0.4?'hot-cool':''),'扣太阳潮汐后天气尺度变压 dP_syn/dt'),
      typeof flux.da_advection_drive==='number'?chip(`地面风输送 ${fmtS(flux.da_advection_drive,2)}°/h`,Math.abs(flux.da_advection_drive)>=0.25?(flux.da_advection_drive>0?'hot-warm':'hot-cool'):''):null,
      dt850!=null?chip(`高空温变 ${fmtS(dt850,1)}°`,Math.abs(dt850)>=0.4?(dt850>0?'hot-warm':'hot-cool'):'','850hPa 相对早间冷暖变化'):null
    ],
    nowcast_trend_c:[
      m16.cb_tcu?chip(m16.cb_tcu==='CB'?'雷暴积雨云':'浓积云对流',m16.cb_tcu==='CB'?'hot-warm':'hot-warn','报文 CB/TCU 对流云提示'):chip('无对流雷暴',''),
      Math.abs(trSig)>=0.05?chip(`机场2h趋势 ${fmtS(trSig,2)}`,trSig>0?'hot-warm':'hot-cool','TREND 未来两小时临近预报'):chip('机场2h趋势平稳',''),
      m16.is_speci?chip('突发报','hot-speci','最新报文为 SPECI 特殊天气报'):null,
      m16.sensor_maint?chip('⚠ 传感器维护告警','hot-warm','报文含 $ 或 /// 缺测'):chip('传感器正常','')
    ]
  };

  const warmTot=CH_ORDER.reduce((s,c)=>s+(chVals[c.key]>0?chVals[c.key]:0),0);
  const coolTot=CH_ORDER.reduce((s,c)=>s+(chVals[c.key]<0?chVals[c.key]:0),0);
  const wfEvTbl=el('table',{class:'wf-ev-table'},[
    el('thead',null,el('tr',null,[el('th',null,'物理通道'),el('th',{style:'text-align:right'},'温度贡献'),el('th',null,'触发的实况证据')])),
    el('tbody',null,CH_ORDER.map(c=>{
      const v=chVals[c.key];
      const vCol=v>=0.05?'color:var(--bad)':(v<=-0.05?'color:var(--ok)':'color:var(--muted)');
      return el('tr',null,[
        el('td',{style:'font-weight:650;white-space:nowrap'},c.name),
        el('td',{class:'num',style:vCol},`${fmtS(v,2)}°C`),
        el('td',null,el('div',{class:'ev-chips'},(evByKey[c.key]||[]).filter(Boolean)))
      ]);
    }))
  ]);

  main.appendChild(el('div',{class:'panel'},[
    el('div',{class:'panel-hd'},[
      el('h2',{title:'盘前基准高点 c_fut_max + Σ6通道 = 综合物理中心 μ_lock；仅在白天低云锁顶时叠可选右尾若破云补涨 Δμ_break'},hasBreakFork?'今日最高温 6 大物理拆解（盘前基准高点 + 6通道 = 综合物理中心 · 含可选若破云补涨）':'今日最高温 6 大物理拆解（盘前基准高点 + 6通道 = 综合物理中心）'),
      el('div',{style:'display:flex;gap:5px;flex-wrap:wrap'},[
        el('span',{class:'pill bad'},`推温 ${fmtS(warmTot,2)}°`),
        el('span',{class:'pill ok'},`压温 ${fmtS(coolTot,2)}°`),
        el('span',{class:'pill lock'},hasT8Ch?(closureErr!=null&&closureErr<0.001?'精准闭环（误差 <0.001°C）':`净贡献 ${fmtS(chSum,2)}°`):'旧快照估算')
      ])
    ]),
    buildWaterfallSvg(),
    wfEvTbl
  ]));

  // 3. SECTION 3 — INTEGRATED DIURNAL CORRIDOR & BREAKOUT TENSION (Dual-Track SVG)
  const rows=state.showAllHours?tl:tl.filter(x=>x.h>=8.0);
  const buildCorridorSvg=()=>{
    const pts=(rows.length?rows:tl).filter(x=>x&&typeof x.h==='number'&&isFinite(x.h));
    if(!pts.length)return null;
    const W=920, H=304, padL=44, padR=24, upTop=18, upBot=192, loTop=214, loBot=278, plotW=W-padL-padR;
    const hMin=Math.min(...pts.map(x=>x.h)), hMax=Math.max(...pts.map(x=>x.h));
    const xOf=h=>pts.length<=1?(padL+plotW*0.5):(padL+plotW*(h-hMin)/Math.max(0.5,hMax-hMin));

    let rmaxRun=-1e9;
    const enriched=pts.map(p=>{
      const tv=typeof p.t==='number'&&isFinite(p.t)?p.t:null;
      if(tv!=null&&tv>rmaxRun)rmaxRun=tv;
      const ml=typeof p.mu_fut==='number'&&isFinite(p.mu_fut)?p.mu_fut:null;
      const mb=typeof p.mu_brk==='number'&&isFinite(p.mu_brk)?p.mu_brk:(ml!=null?ml+(Number(p.dmu_brk)||0):null);
      const pi=Math.max(0,Math.min(0.55,Number(p.pi_brk)||0));
      return {...p, rmaxRun:rmaxRun>-1e8?rmaxRun:null, ml, mb, pi};
    });

    const tVals=[];
    if(p0Mu!=null)tVals.push(p0Mu);
    enriched.forEach(p=>{
      if(typeof p.t==='number'&&isFinite(p.t))tVals.push(p.t);
      if(p.ml!=null)tVals.push(p.ml);
      if(p.mb!=null)tVals.push(p.mb);
      if(p.rmaxRun!=null)tVals.push(p.rmaxRun);
    });
    const tMinR=tVals.length?Math.min(...tVals):0, tMaxR=tVals.length?Math.max(...tVals):10;
    const tSp=Math.max(2.0,tMaxR-tMinR);
    const tMin=tMinR-tSp*0.14, tMax=tMaxR+tSp*0.16;
    const yUp=v=>upTop+(upBot-upTop)*(1-(v-tMin)/(tMax-tMin));
    const yLo=v=>loTop+(loBot-loTop)*(1-Math.max(0,Math.min(1,v)));

    const nodes=[];
    for(let k=0;k<=4;k++){
      const v=tMin+(tMax-tMin)*(k/4), yy=yUp(v);
      nodes.push(svgEl('line',{x1:padL,x2:W-padR,y1:nf(yy),y2:nf(yy),stroke:'var(--bd)','stroke-width':k===0?1:0.7,'stroke-dasharray':k===0?null:'2 3'}));
      nodes.push(svgEl('text',{x:padL-6,y:nf(yy+3.5),'text-anchor':'end','font-size':10,fill:'var(--muted)'},`${v.toFixed(1)}°`));
    }
    [0,0.5,1].forEach((v,k)=>{
      const yy=yLo(v);
      nodes.push(svgEl('line',{x1:padL,x2:W-padR,y1:nf(yy),y2:nf(yy),stroke:'var(--bd)','stroke-width':k===0?1:0.7,'stroke-dasharray':k===0?null:'2 3'}));
      nodes.push(svgEl('text',{x:padL-6,y:nf(yy+3.5),'text-anchor':'end','font-size':9.5,fill:'var(--muted)'},`${Math.round(v*100)}%`));
    });
    const step=Math.max(1,Math.floor((enriched.length-1)/7));
    const xTicks=[];
    for(let i=0;i<enriched.length;i+=step)xTicks.push(enriched[i].h);
    if(xTicks[xTicks.length-1]!==enriched[enriched.length-1].h)xTicks.push(enriched[enriched.length-1].h);
    xTicks.forEach(h=>nodes.push(svgEl('text',{x:nf(xOf(h)),y:nf(H-6),'text-anchor':'middle','font-size':10,fill:'var(--muted)'},fmtH(h))));

    enriched.filter(p=>p.speci).forEach(p=>{
      const xx=xOf(p.h);
      nodes.push(svgEl('line',{x1:nf(xx),x2:nf(xx),y1:upTop-2,y2:loBot,stroke:'var(--speci)','stroke-width':1.1,'stroke-dasharray':'3 2','stroke-opacity':0.75}));
      nodes.push(svgEl('text',{x:nf(xx),y:11,'text-anchor':'middle','font-size':9,'font-weight':750,fill:'var(--speci)'},'突发报'));
    });

    if(p0Mu!=null){
      const y0=yUp(p0Mu);
      nodes.push(svgEl('line',{x1:padL,x2:W-padR,y1:nf(y0),y2:nf(y0),stroke:'var(--muted)','stroke-width':1,'stroke-dasharray':'5 3','stroke-opacity':0.75}));
      nodes.push(svgEl('text',{x:W-padR-2,y:nf(Math.max(upTop+10,y0-3)),'text-anchor':'end','font-size':9.5,fill:'var(--muted)'},`盘前预报 ${p0Mu.toFixed(1)}°`));
    }

    for(let i=0;i<enriched.length-1;i++){
      const a=enriched[i], b=enriched[i+1];
      if(a.ml!=null&&a.mb!=null&&b.ml!=null&&b.mb!=null&&(a.mb-a.ml>0.005||b.mb-b.ml>0.005)){
        const op=Math.min(0.62,0.08+0.55*Math.min(1,0.5*(a.pi+b.pi)/0.35));
        const ptsStr=`${nf(xOf(a.h))},${nf(yUp(a.mb))} ${nf(xOf(b.h))},${nf(yUp(b.mb))} ${nf(xOf(b.h))},${nf(yUp(b.ml))} ${nf(xOf(a.h))},${nf(yUp(a.ml))}`;
        nodes.push(svgEl('polygon',{points:ptsStr,fill:'var(--brk)','fill-opacity':nf(op,2)}));
      }
    }
    if(enriched.length===1 && enriched[0].ml!=null && enriched[0].mb!=null && enriched[0].mb>enriched[0].ml+0.005){
      const p=enriched[0], xx=xOf(p.h);
      nodes.push(svgEl('line',{x1:nf(xx),x2:nf(xx),y1:nf(yUp(p.mb)),y2:nf(yUp(p.ml)),stroke:'var(--brk)','stroke-width':8,'stroke-opacity':0.35,'stroke-linecap':'round'}));
    }

    const rPts=enriched.filter(p=>p.rmaxRun!=null);
    if(rPts.length>=2){
      const stepD=[];
      rPts.forEach((p,i)=>{
        const xx=xOf(p.h), yy=yUp(p.rmaxRun);
        if(i===0)stepD.push(`M${nf(xx)},${nf(yy)}`);
        else stepD.push(`H${nf(xx)} V${nf(yy)}`);
      });
      nodes.push(svgEl('path',{d:stepD.join(' '),fill:'none',stroke:'var(--bad)','stroke-width':1.4,'stroke-opacity':0.75,'stroke-dasharray':'3 2'}));
    }

    const mlPts=enriched.filter(p=>p.ml!=null);
    if(mlPts.length>=2)nodes.push(svgEl('polyline',{fill:'none',stroke:'var(--teal)','stroke-width':2.3,points:mlPts.map(p=>`${nf(xOf(p.h))},${nf(yUp(p.ml))}`).join(' ')}));
    const mbPts=enriched.filter(p=>p.mb!=null&&p.ml!=null&&p.mb>p.ml+0.005);
    if(mbPts.length>=2)nodes.push(svgEl('polyline',{fill:'none',stroke:'var(--brk)','stroke-width':1.9,'stroke-dasharray':'5 3',points:mbPts.map(p=>`${nf(xOf(p.h))},${nf(yUp(p.mb))}`).join(' ')}));

    const tPts=enriched.filter(p=>typeof p.t==='number'&&isFinite(p.t));
    const pkT=tPts.length?Math.max(...tPts.map(p=>p.t)):null;
    if(tPts.length>=2)nodes.push(svgEl('polyline',{fill:'none',stroke:'var(--lock)','stroke-width':2,points:tPts.map(p=>`${nf(xOf(p.h))},${nf(yUp(p.t))}`).join(' ')}));
    tPts.forEach(p=>{
      const isPk=pkT!=null&&p.t>=pkT-1e-6;
      nodes.push(svgEl('circle',{cx:nf(xOf(p.h)),cy:nf(yUp(p.t)),r:isPk?4:2.5,fill:isPk?'var(--bad)':'var(--lock)'}));
    });
    if(mlPts.length){
      const lp=mlPts[mlPts.length-1];
      nodes.push(svgEl('circle',{cx:nf(xOf(lp.h)),cy:nf(yUp(lp.ml)),r:3.5,fill:'var(--teal)'}));
      nodes.push(svgEl('text',{x:nf(W-padR-2),y:nf(Math.max(upTop+10,yUp(lp.ml)-5)),'text-anchor':'end','font-size':10,'font-weight':750,fill:'var(--teal)'},`综合中心 ${lp.ml.toFixed(2)}°`));
    }

    const bw=Math.max(5,Math.min(18,plotW/Math.max(enriched.length,4)*0.45));
    enriched.forEach(p=>{
      const xx=xOf(p.h), yy=yLo(p.pi), bh=Math.max(0,loBot-yy);
      if(bh>0.5)nodes.push(svgEl('rect',{x:nf(xx-bw/2),y:nf(yy),width:nf(bw),height:nf(bh),rx:2,fill:'var(--brk)','fill-opacity':0.75}));
    });
    const rhoPts=enriched.filter(p=>typeof p.rho_eff==='number'&&isFinite(p.rho_eff));
    if(rhoPts.length>=2)nodes.push(svgEl('polyline',{fill:'none',stroke:'var(--lock)','stroke-width':2,points:rhoPts.map(p=>`${nf(xOf(p.h))},${nf(yLo(p.rho_eff))}`).join(' ')}));
    if(rhoPts.length){
      const lr=rhoPts[rhoPts.length-1];
      nodes.push(svgEl('circle',{cx:nf(xOf(lr.h)),cy:nf(yLo(lr.rho_eff)),r:3,fill:'var(--lock)'}));
      nodes.push(svgEl('text',{x:nf(W-padR-2),y:nf(loTop+10),'text-anchor':'end','font-size':9.5,'font-weight':700,fill:'var(--lock)'},`留存度 ${Math.round(lr.rho_eff*100)}% · 破云 ${(piBreak*100).toFixed(1)}%`));
    }
    return svgEl('svg',{class:'viz-svg',viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':'全天升温与破云冲高走廊'},nodes);
  };

  const corrSvg=buildCorridorSvg();
  if(corrSvg){
    main.appendChild(el('div',{class:'panel'},[
      el('div',{class:'panel-hd'},[
        el('h2',null,'全天升温与破云冲高走廊'),
        el('div',{class:'viz-leg'},[
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw',style:'background:var(--lock)'}),'实况气温 / 实况留存度']),
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw dash',style:'color:var(--bad)'}),'已出最高温（保底）']),
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw',style:'background:var(--teal)'}),'综合物理中心']),
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw dash',style:'color:var(--brk)'}),'若破云补涨 / 破云冲高带']),
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw box',style:'background:var(--brk)'}),'破云概率柱'])
        ])
      ]),
      corrSvg
    ]));
  }

  // 4. SECTION 4 — PLAIN-CHINESE TIMELINE TABLE (7 Pure-Physical Columns)
  const orderedRows=state.sortNewestFirst?[...rows].reverse():rows;
  const maxObsT=tl.length?Math.max(...tl.map(x=>typeof x.t==='number'?x.t:-999)):null;
  const tlTbl=el('table',{class:'tl'},[
    el('thead',null,el('tr',null,[
      el('th',{class:'l'},'时刻 / 报型'),
      el('th',{class:'l'},'实况温/露 · 较预期'),
      el('th',{class:'l'},'报文异动信号'),
      el('th',null,'综合物理中心 → 若破云补涨（破云率）'),
      el('th',{title:'本报相对预报基准的总物理温度增量 ΔT（6 通道合计，含日照/云、潜热、混合/能见度、风/气压、临近趋势与轨迹传导）'},'总增量 ΔT'),
      el('th',null,'主导推温 / 压温因素'),
      el('th',null,'留存度 · 白天进度'),
      el('th',null,'封顶概率 · 物理预期')
    ])),
    el('tbody',null,orderedRows.map(row=>{
      const isPk=maxObsT!=null&&typeof row.t==='number'&&row.t>=maxObsT-1e-6;
      const isHalf=Math.abs((row.h-Math.floor(row.h))-0.5)<0.12;
      const tDisp=row.t01!=null?`${row.t01.toFixed(1)}°`:`${(row.t??0).toFixed(0)}°`;
      const tdDisp=row.td01!=null?`${row.td01.toFixed(1)}°`:`${(row.td??0).toFixed(0)}°`;
      const devV=row.t_dev01!=null?row.t_dev01:row.t_dev;

      const sigs=[];
      if(typeof row.dp_syn==='number'&&Math.abs(row.dp_syn)>=0.35){
        sigs.push(chip(`${row.dp_syn<0?'气压降':'气压升'} ${Math.abs(row.dp_syn).toFixed(2)}`,row.dp_syn<0?'hot-warm':'hot-cool','扣潮汐变压 dP_syn (hPa/h)'));
      }
      if(typeof row.gust==='number'&&row.gust>=2.5)sigs.push(chip(`阵风 +${row.gust.toFixed(1)}`,'hot-warn','阵风超额 (m/s)'));
      if(typeof row.cig_ft==='number'&&row.cig_ft<=2500)sigs.push(chip(`低云底 ${Math.round(row.cig_ft)}ft`,'hot-warn','云底高度'));
      if(typeof row.vis_m==='number'&&row.vis_m<5000)sigs.push(chip(`低能见度 ${(row.vis_m/1000).toFixed(1)}k`,'hot-cool','实况水平能见度 < 5 km（雾/霾遮蔽）'));
      else if(typeof row.vis_m==='number'){
        const prevRow=tl[tl.indexOf(row)-1];
        if(prevRow&&typeof prevRow.vis_m==='number'&&prevRow.vis_m<=8000&&row.vis_m>=prevRow.vis_m+1500){
          sigs.push(chip(`能见度升 ${(prevRow.vis_m/1000).toFixed(0)}k→${(row.vis_m/1000).toFixed(0)}k`,'hot-warm','实况能见度较上报文明显抬升（雾霾消散/通透）'));
        }
      }
      if(row.cb)sigs.push(chip(row.cb==='CB'?'雷暴CB':'浓积云TCU',row.cb==='CB'?'hot-warm':'hot-warn','对流云提示'));
      if(typeof row.trend==='number'&&Math.abs(row.trend)>=0.10)sigs.push(chip(`机场2h趋势 ${fmtS(row.trend,2)}`,row.trend>0?'hot-warm':'hot-cool','TREND 信号'));
      if(typeof row.z_brk==='number'&&Math.abs(row.z_brk)>=0.45)sigs.push(chip(`破雾信号 ${fmtS(row.z_brk,1)}`,row.z_brk>0?'hot-warn':'hot-cool','z_brk 破雾指数'));
      if(row.maint)sigs.push(chip('维护告警','hot-warm','传感器维护符号 $///'));

      const piR=Math.max(0,Math.min(0.55,Number(row.pi_brk)||0));
      const dmuR=Math.max(0,Number(row.dmu_brk)||0);
      const mbR=typeof row.mu_brk==='number'?row.mu_brk:((typeof row.mu_fut==='number'?row.mu_fut:0)+dmuR);

      const chList=typeof row.ch_sw==='number'
        ?CH_ORDER.map(c=>({short:c.short,v:Number(row[c.tl])||0}))
        :(typeof row.f_rad==='number'?[{short:'日照',v:row.f_rad},{short:'风场',v:row.f_wind||0},{short:'高空',v:row.f_ua||0}]:[]);
      const topWarm=chList.filter(x=>x.v>=0.04).sort((a,b)=>b.v-a.v)[0];
      const topCool=chList.filter(x=>x.v<=-0.04).sort((a,b)=>a.v-b.v)[0];
      const fEnt=typeof row.f_ent==='number'?row.f_ent:null;
      const fPrs=typeof row.f_prs==='number'?row.f_prs:null;
      const extraTip=[fEnt!=null?`混合/能见度 ${fmtS(fEnt,2)}°`:'',fPrs!=null?`气压 ${fmtS(fPrs,2)}°`:''].filter(Boolean).join(' · ');
      const chTip=[chList.map(x=>`${x.short} ${fmtS(x.v,2)}°`).join(' · '),extraTip].filter(Boolean).join(' | ');
      const totDelta=typeof row.ch_sw==='number'
        ?chList.reduce((acc,x)=>acc+x.v,0)
        :(typeof row.mu_fut==='number'&&typeof row.cfut==='number'?(row.mu_fut-row.cfut):null);
      const attrNodes=[];
      if(topWarm)attrNodes.push(el('span',{class:'attr-tag pos'},`${topWarm.short} ${fmtS(topWarm.v,2)}°`));
      if(topCool)attrNodes.push(el('span',{class:'attr-tag neg'},`${topCool.short} ${fmtS(topCool.v,2)}°`));

      return el('tr',{class:row.speci?'is-speci':''},[
        el('td',{class:'l',style:'font-weight:700'},[
          fmtH(row.h),
          row.speci?el('span',{class:'pill speci',style:'margin-left:4px;padding:0 5px;font-size:9.5px',title:'SPECI 特殊天气报'},'突发报'):(isHalf?el('span',{class:'muted',style:'margin-left:3px;font-size:10px'},'半点'):null)
        ]),
        el('td',{class:'l'},[
          isPk?el('strong',{style:'color:var(--bad);background:var(--bad-bg);padding:1px 4px;border-radius:4px'},tDisp):el('strong',null,tDisp),
          el('span',{class:'muted'},` / ${tdDisp}`),
          devV!=null?el('span',{class:'muted',style:'margin-left:4px'},`(${fmtS(devV,1)}°)`):null
        ]),
        el('td',{class:'l'},sigs.length?el('div',{class:'ev-chips'},sigs):el('span',{class:'muted'},'—')),
        el('td',null,typeof row.mu_fut==='number'?[
          el('strong',{style:'color:var(--teal)'},`${row.mu_fut.toFixed(1)}°`),
          (dmuR>0.005||piR>0.005)?el('span',{style:'color:var(--brk);font-weight:650'},` → ${mbR.toFixed(1)}°`):null,
          el('span',{class:'mini-pi',title:`破云概率 ${(piR*100).toFixed(1)}%`},[
            el('span',{class:'mini-pi-tr'},[el('span',{class:'mini-pi-fl',style:`width:${Math.min(100,(piR/0.55)*100).toFixed(0)}%`})]),
            el('span',{class:'muted',style:piR>0.05?'color:var(--brk);font-weight:700':undefined},`${(piR*100).toFixed(0)}%`)
          ])
        ]:el('span',{class:'muted'},'—')),
        el('td',{title:chTip||'无总增量数据'},totDelta!=null?el('span',{class:`attr-tag ${totDelta>=0.04?'pos':(totDelta<=-0.04?'neg':'')}`,style:'font-weight:700'},`${fmtS(totDelta,2)}°`):el('span',{class:'muted'},'—')),
        el('td',{title:chTip||'无通道拆分'},attrNodes.length?el('span',{class:'attr-mini'},attrNodes):el('span',{class:'muted'},'均衡')),
        el('td',{title:(typeof row.g_m4==='number'&&row.g_m4>0.05)?`M4 晴空收敛动态阻尼生效：ρ_0 ${typeof row.rho_0==='number'?(row.rho_0*100).toFixed(0):'—'}% → ρ_eff ${(row.rho_eff*100).toFixed(0)}%（g_m4=${(row.g_m4*100).toFixed(0)}%，κ=${typeof row.m4_kap==='number'?row.m4_kap.toFixed(2):'0.45'}）`:undefined},typeof row.rho_eff==='number'?`${(row.rho_eff*100).toFixed(0)}%${(typeof row.g_m4==='number'&&row.g_m4>0.05)?'↓':''} · ${Math.round((row.tau||0)*100)}%`:'—'),
        el('td',null,`${typeof row.p_lock==='number'?Math.round(row.p_lock*100)+'%':'—'} · ${typeof row.timp==='number'?row.timp.toFixed(2)+'°':'—'}`)
      ]);
    }))
  ]);
  const tlWrap=el('div',{class:'scroll tl-scroll'},tlTbl);
  main.appendChild(el('div',{class:'panel'},[
    el('div',{class:'panel-hd'},[
      el('h2',null,'盘中逐报状态机时间轴'),
      el('div',{style:'display:flex;gap:6px;flex-wrap:wrap'},[
        el('button',{class:state.sortNewestFirst?'active':'',onclick:()=>{state.sortNewestFirst=!state.sortNewestFirst;rerender()}},state.sortNewestFirst?'最新在上':'时间正序'),
        el('button',{class:state.showAllHours?'active':'',onclick:()=>{state.showAllHours=!state.showAllHours;rerender()}},state.showAllHours?`全天 (${tl.length}报)`:`仅08:00后 (${rows.length}/${tl.length}报)`)
      ])
    ]),
    tlWrap
  ]));
  if(savedTop>0)tlWrap.scrollTop=savedTop;

  // Sync Stage-B pooling info into sibling P1 slot ONLY if server did not already render it
  if(sab && typeof document!=='undefined' && typeof document.querySelector==='function'){
    const dayKey=evDate || r.day || '';
    const slot=dayKey ? document.querySelector(`.sd-p1-stageb-prot[data-p1-day="${dayKey}"]`) : null;
    if(slot && slot.getAttribute('data-has-server')!=='1'){
      const bits=[];
      if(wSeb!=null)bits.push(`<span title="S3 纯信息论融合权重 w_seb">实况权重 <b>${Math.round(wSeb*100)}%</b></span>`);
      if(lamLin!=null)bits.push(`<span title="防黑天鹅极端归零线性保底 λ_lin">防归零保底 <b>${(lamLin*100).toFixed(1)}%</b></span>`);
      if(bits.length)slot.innerHTML=` · ${bits.join(' · ')}`;
    }
  }
}

const CONTROL_REFRESH_URL = "http://127.0.0.1:8788/api/seb-bsm-refresh";
const _state = {
  snapshot: null,
  fetchedAt: 0,
  inflight: null,
  lastStation: null,
  showAllHours: false,
  sortNewestFirst: true,
  showClim: false,
  showGloss: false,
  refreshing: false,
  boardUrl: "./seb_bsm.html"
};

function _urls(){
  const isLocal = location.protocol === "file:" || ["127.0.0.1","localhost"].includes(location.hostname);
  return {
    jsonUrl: isLocal ? "http://127.0.0.1:8791/seb_bsm_board.json" : "./seb_bsm_board.json",
    boardUrl: isLocal ? "http://127.0.0.1:8791/seb_bsm.html" : "./seb_bsm.html"
  };
}
async function _fetchSnapshot(force){
  if(!force && _state.snapshot && (Date.now() - _state.fetchedAt) < 12000) return _state.snapshot;
  if(_state.inflight) return _state.inflight;
  const { jsonUrl } = _urls();
  _state.inflight = fetch(`${jsonUrl}?t=${Date.now()}`, { cache: "no-store" })
    .then(r => { if(!r.ok) throw new Error("http_" + r.status); return r.json(); })
    .then(doc => {
      if(doc && doc.schema === "seb_bsm_board_v2"){ _state.snapshot = doc; _state.fetchedAt = Date.now(); }
      return _state.snapshot;
    })
    .finally(() => { _state.inflight = null; });
  return _state.inflight;
}
async function _manualRefresh(station, rerender){
  if(_state.refreshing) return;
  _state.refreshing = true; rerender();
  try {
    let rebuilt = null;
    try {
      const resp = await fetch(CONTROL_REFRESH_URL, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ station, force: true }), cache: "no-store" });
      if(resp.ok){
        const res = await resp.json();
        if(res && res.ok && res.snapshot && res.snapshot.schema === "seb_bsm_board_v2") rebuilt = res.snapshot;
      }
    } catch(_e) {}
    if(rebuilt){ _state.snapshot = rebuilt; _state.fetchedAt = Date.now(); }
    else { await _fetchSnapshot(true); }
  } catch(_e) {}
  finally { _state.refreshing = false; rerender(); }
}

window.sdMountSebNative = function(hostEl, station, evDate){
  if(!hostEl || !station || !/^[A-Z]{4}$/.test(station)) return;
  _state.boardUrl = _urls().boardUrl;
  let root = hostEl.shadowRoot;
  if(!root){
    root = hostEl.attachShadow({ mode: "open" });
    const style = document.createElement("style");
    style.textContent = SEB_NATIVE_CSS;
    const main = document.createElement("div");
    main.className = "seb-root";
    main.textContent = "正在读取 SEB-BSM 快照…";
    root.appendChild(style); root.appendChild(main);
  }
  const main = root.querySelector(".seb-root");
  if(!main) return;
  const rerender = () => {
    if(!hostEl.isConnected) return;
    if(!_state.snapshot){ main.textContent = "SEB-BSM 快照暂不可读，等待刷新。"; return; }
    draw(main, _state.snapshot, station, evDate, _state, rerender, () => _manualRefresh(station, rerender));
  };
  if(_state.snapshot) rerender();
  _fetchSnapshot(false).then(() => {
    rerender();
    if(typeof window.__boardRestoreAnchor === "function") requestAnimationFrame(() => window.__boardRestoreAnchor());
  }).catch(() => {
    if(!_state.snapshot && hostEl.isConnected) main.textContent = "SEB-BSM 快照暂不可读，等待刷新。";
  });
};
})();
