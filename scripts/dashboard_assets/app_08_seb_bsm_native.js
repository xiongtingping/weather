// Native Shadow-DOM renderer for SEB-BSM (plain-Chinese three-state edition, zero iframe).
(function(){
const SEB_NATIVE_CSS = `:host{display:block;max-width:100%}
:host{
  color-scheme:light;
  --bg:transparent;--surf:#ffffff;--surf2:#f1f5f9;--bd:#e2e8f0;--fg:#0f172a;--muted:#64748b;
  --lock:#1d4ed8;--lock-bg:#dbeafe;--brk:#d97706;--brk-bg:#fef3c7;--adv:#9333ea;--adv-bg:#f3e8ff;
  --teal:#0f766e;--teal-bg:#ccfbf1;--ok:#15803d;--ok-bg:#dcfce7;
  --bad:#b91c1c;--bad-bg:#fee2e2;--speci:#7c3aed;--speci-bg:#ede9fe;--mkt:#db2777;--off:#94a3b8;
  font:13px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;
}
:host([data-theme="dark"]){color-scheme:dark;--surf:#121923;--surf2:#182230;--bd:#243144;--fg:#e6edf5;--muted:#94a3b8;--lock:#60a5fa;--lock-bg:#1e3a8a66;--brk:#fbbf24;--brk-bg:#78350f66;--adv:#c084fc;--adv-bg:#581c8766;--teal:#2dd4bf;--teal-bg:#134e4a66;--ok:#4ade80;--ok-bg:#14532d66;--bad:#f87171;--bad-bg:#7f1d1d66;--speci:#c4b5fd;--speci-bg:#4c1d9566;--mkt:#f472b6;--off:#64748b}
@media (prefers-color-scheme:dark){:host(:not([data-theme])){color-scheme:dark;--surf:#121923;--surf2:#182230;--bd:#243144;--fg:#e6edf5;--muted:#94a3b8;--lock:#60a5fa;--lock-bg:#1e3a8a66;--brk:#fbbf24;--brk-bg:#78350f66;--adv:#c084fc;--adv-bg:#581c8766;--teal:#2dd4bf;--teal-bg:#134e4a66;--ok:#4ade80;--ok-bg:#14532d66;--bad:#f87171;--bad-bg:#7f1d1d66;--speci:#c4b5fd;--speci-bg:#4c1d9566;--mkt:#f472b6;--off:#64748b}}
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
.pill.adv{border-color:color-mix(in srgb,var(--adv) 45%,var(--bd));background:var(--adv-bg);color:var(--adv)}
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
.t8-summary-banner.tone-adv{border-left-color:var(--adv);background:linear-gradient(90deg,color-mix(in srgb,var(--adv-bg) 60%,var(--surf)),var(--surf))}
.t8-summary-banner.tone-bad{border-left-color:var(--bad);background:linear-gradient(90deg,color-mix(in srgb,var(--bad-bg) 50%,var(--surf)),var(--surf))}
.t8-summary-banner.tone-ok{border-left-color:var(--ok);background:linear-gradient(90deg,color-mix(in srgb,var(--ok-bg) 52%,var(--surf)),var(--surf))}
.t8-summary-tag{font-size:11px;font-weight:800;padding:1.5px 8px;border-radius:999px;background:var(--lock);color:#fff;white-space:nowrap}
.t8-summary-banner.tone-brk .t8-summary-tag{background:var(--brk)}
.t8-summary-banner.tone-adv .t8-summary-tag{background:var(--adv)}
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
.hero-kv-row{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:11.5px;color:var(--muted);padding-bottom:8px;border-bottom:1px dashed var(--bd);margin-bottom:8px}.seb-mv-strip{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin:4px 0 8px}.seb-mv-card{padding:8px 11px;border-radius:9px;border:1.5px solid color-mix(in srgb,var(--mv-c,var(--teal)) 48%,var(--bd));background:linear-gradient(135deg,color-mix(in srgb,var(--mv-c,var(--teal)) 13%,var(--surf)),var(--surf2));display:flex;flex-direction:column;gap:2px;min-width:0}.seb-mv-hd{display:flex;align-items:center;justify-content:space-between;gap:6px;font-size:11px;font-weight:700;color:var(--muted)}.seb-mv-val{font-size:1.45rem;font-weight:850;line-height:1.15;letter-spacing:-0.02em;color:var(--mv-c,var(--teal));font-variant-numeric:tabular-nums}.seb-mv-val small{font-size:.82rem;font-weight:700;opacity:.85;margin-left:2px}.seb-mv-sub{font-size:10.5px;color:var(--muted)}
.peak-banner{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px 10px;margin:4px 0 8px;padding:7px 11px;border-radius:8px;background:linear-gradient(90deg,color-mix(in srgb,var(--brk) 15%,transparent),color-mix(in srgb,var(--lock) 8%,transparent));border:1px solid color-mix(in srgb,var(--brk) 52%,var(--bd));box-shadow:0 0 12px color-mix(in srgb,var(--brk) 12%,transparent)}.peak-banner .pk-time{font-size:15px;font-weight:850;color:var(--brk);font-variant-numeric:tabular-nums}.peak-banner .pk-meta{font-size:11px;color:var(--fg);display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.hero-kv-row b{color:var(--fg);font-weight:700}
.fork-wrap{padding:6px 8px;border-radius:8px;background:var(--surf2);border:1px solid var(--bd);margin-bottom:8px}
.fork-legend{display:flex;flex-wrap:wrap;align-items:center;gap:5px 10px;margin-top:6px;padding-top:6px;border-top:1px dashed var(--bd);font-size:11px;line-height:1.35}.fork-lg-item{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}.fork-lg-dot{width:8px;height:8px;border-radius:50%;flex:none}.fork-lg-bar{width:2px;height:10px;border-radius:1px;flex:none}.fork-lg-dash{width:0;height:10px;border-left:1.5px dashed var(--muted);flex:none}.fork-lg-wt{padding:1px 5px;border-radius:999px;font-size:10px;font-weight:700;font-variant-numeric:tabular-nums}.fork-lg-wt.lock{background:color-mix(in srgb,var(--lock) 12%,transparent);color:var(--lock)}.fork-lg-wt.brk{background:color-mix(in srgb,var(--brk) 14%,transparent);color:var(--brk)}.fork-lg-wt.adv{background:color-mix(in srgb,var(--adv) 14%,transparent);color:var(--adv)}
.fork-calm{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:4px;padding:3px 8px;border-radius:6px;background:color-mix(in srgb,var(--lock-bg) 45%,var(--surf));font-size:11px;color:var(--lock);font-weight:600}
.cut-box{margin-top:6px;padding:6px 8px;border-radius:7px;background:var(--surf);border:1px solid color-mix(in srgb,var(--teal) 36%,var(--bd));display:flex;flex-direction:column;gap:4px}
.cut-hd{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:4px 8px;font-size:11px}
.cut-bar{height:7px;border-radius:999px;overflow:hidden;display:flex;background:var(--surf2);border:1px solid var(--bd)}
.cut-stay{height:100%;background:color-mix(in srgb,var(--lock) 68%,var(--surf2))}.cut-cross{height:100%;background:var(--teal)}
.cut-ft{display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:10.5px;color:var(--muted)}
.cut-ft b{color:var(--fg)}
.tension-box{display:flex;flex-direction:column;gap:5px;margin-top:auto}
.tension-subrow{display:flex;flex-direction:column;gap:3px}
.tension-hd{display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:11.5px}
.tension-track{position:relative;height:8px;border-radius:999px;background:color-mix(in srgb,var(--lock) 14%,var(--surf2));border:1px solid var(--bd);overflow:hidden}
.tension-fill{height:100%;border-radius:999px;background:linear-gradient(90deg,var(--lock),var(--brk))}
.tension-fill.active{background:linear-gradient(90deg,#f59e0b,#d97706)}
.tension-fill.adv{background:linear-gradient(90deg,var(--lock),var(--adv))}
.tension-fill.adv.active{background:linear-gradient(90deg,#a855f7,#7e22ce)}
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
.hero-curve-wrap{margin-top:10px;padding-top:9px;border-top:1px dashed var(--bd)}
.hero-curve-hd{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:4px 8px;margin-bottom:5px;font-size:11.5px;font-weight:700}
.hero-curve-leg{display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:10.5px;font-weight:500;color:var(--muted)}
.hero-curve-box{padding:4px 6px;border-radius:8px;background:var(--surf2);border:1px solid var(--bd)}
.wf-ev-table{width:100%;border-collapse:collapse;margin-top:8px;font-size:11.5px}
.wf-ev-table th,.wf-ev-table td{padding:6px 8px;border-top:1px solid var(--bd);text-align:left;vertical-align:middle}
.wf-ev-table th{color:var(--muted);font-weight:600;border-top:0;padding-top:2px;white-space:nowrap}
.wf-ev-table td.wf-ch{font-weight:650;white-space:nowrap;width:1%}
.wf-ev-table td.num{text-align:right;font-weight:700;white-space:nowrap;width:72px;padding-right:12px}
.wf-ev-table th.wf-sub-col,.wf-ev-table td.wf-sub-col{width:46%}
.wf-ev-table th.wf-raw-col,.wf-ev-table td.wf-raw-col{width:auto;border-left:1px solid color-mix(in srgb,var(--bd) 65%,transparent);padding-left:12px}
.wf-sub-row{display:flex;flex-wrap:wrap;align-items:center;gap:4px}
.wf-ev-raw{display:flex;flex-wrap:wrap;align-items:center;gap:4px}
.ev-chips{display:inline-flex;flex-direction:column;align-items:flex-start;gap:3px}
.ev-chip{display:inline-flex;align-items:center;padding:1px 6px;border-radius:4px;font-size:10.5px;background:var(--surf2);color:var(--muted);border:1px solid transparent}
.ev-chip.hot-warm{background:var(--bad-bg);color:var(--bad);border-color:color-mix(in srgb,var(--bad) 35%,transparent);font-weight:650}
.ev-chip.hot-cool{background:var(--ok-bg);color:var(--ok);border-color:color-mix(in srgb,var(--ok) 35%,transparent);font-weight:650}
.ev-chip.hot-warn{background:var(--brk-bg);color:var(--brk);border-color:color-mix(in srgb,var(--brk) 40%,transparent);font-weight:650}
.ev-chip.hot-speci{background:var(--speci-bg);color:var(--speci);border-color:color-mix(in srgb,var(--speci) 40%,transparent);font-weight:650}
.ev-chip.dormant{background:transparent;color:var(--muted);border:1px dashed var(--bd);opacity:0.86}
.viz-svg{width:100%;height:auto;display:block;overflow:visible}
.viz-leg{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:11px;color:var(--muted)}
.leg-i{display:inline-flex;align-items:center;gap:4px}
.leg-sw{display:inline-block;width:11px;height:3px;border-radius:2px}
.leg-sw.box{height:8px}.leg-sw.dash{border-top:2px dashed currentColor;height:0;background:transparent!important}
.scroll{overflow-x:auto;border:1px solid var(--bd);border-radius:8px;max-width:100%;-webkit-overflow-scrolling:touch}
table.tl{border-collapse:collapse;width:100%;font-size:11.5px}
table.tl th,table.tl td{padding:5px 8px;border-bottom:1px solid var(--bd);text-align:right;white-space:nowrap}
table.tl th.c-fit,table.tl td.c-fit{width:1%}
table.tl th.c-grow,table.tl td.c-grow{width:auto;min-width:260px;white-space:normal;padding-left:18px;padding-right:16px;border-left:1px solid color-mix(in srgb,var(--bd) 65%,transparent)}
table.tl th{background:var(--surf2);position:sticky;top:0;z-index:1;color:var(--muted);font-weight:650}
table.tl th.l,table.tl td.l{text-align:left}
table.tl th.tl-mu-col{color:var(--fg);font-weight:750;border-left:1px solid var(--bd);border-right:1px solid var(--bd)}
table.tl td.tl-mu-col{border-left:1px solid color-mix(in srgb,var(--bd) 70%,transparent);border-right:1px solid color-mix(in srgb,var(--bd) 70%,transparent)}
table.tl .ev-chip{background:transparent;color:var(--muted);border-color:var(--bd);font-weight:500}
.tl-mu-wrap{display:inline-flex;align-items:center;gap:6px}
.tl-mu-val{display:inline-block;min-width:56px;text-align:center;padding:2px 7px;border-radius:5px;font-size:12.5px;font-weight:850;color:var(--teal);background:color-mix(in srgb,var(--teal-bg) 75%,transparent);border:1px solid color-mix(in srgb,var(--teal) 42%,transparent);letter-spacing:-0.01em}
.tl-mu-chg{display:inline-flex;align-items:center;gap:2px;font-size:11px;font-weight:750;line-height:1.25}
.tl-mu-chg.warm{color:var(--bad)}
.tl-mu-chg.cool{color:var(--ok)}
.tl-mu-chg.flat{color:var(--muted);font-weight:600}
table.tl tr:last-child td{border-bottom:0}
table.tl tr.is-speci{background:color-mix(in srgb,var(--speci-bg) 25%,transparent)}
.mini-pi{display:inline-flex;align-items:center;gap:4px}
.mini-pi-tr{display:inline-block;width:28px;height:5px;border-radius:999px;background:var(--surf2);border:1px solid var(--bd);overflow:hidden;vertical-align:middle}
.mini-pi-fl{display:block;height:100%;background:var(--brk);opacity:.78}
.mini-pi-fl.adv{background:var(--adv);opacity:.78}
.tl-hd-dot{display:inline-block;width:6px;height:6px;border-radius:50%;flex:0 0 6px;opacity:.8}
.tl-hd-dot.brk{background:var(--brk)}.tl-hd-dot.adv{background:var(--adv)}
.tl-brk-stack{display:inline-flex;flex-direction:column;gap:2px;line-height:1.25}
.tl-brk-hd{display:inline-flex;flex-direction:column;gap:1px;line-height:1.25}
.tl-brk-hd-row{display:inline-flex;align-items:center;gap:4px}
.attr-mini{display:inline-flex;align-items:center;flex-wrap:wrap;justify-content:flex-start;gap:4px 7px;white-space:nowrap}
.attr-base{display:inline-flex;align-items:center;flex-shrink:0;font-size:11px;font-weight:600;color:var(--muted);padding-right:2px}
.attr-tot{display:inline-block;flex-shrink:0;min-width:54px;text-align:center;padding:2px 7px;border-radius:5px;font-size:12px;font-weight:800;font-variant-numeric:tabular-nums;letter-spacing:.01em;background:color-mix(in srgb,var(--off) 16%,transparent);color:var(--fg);border:1px solid color-mix(in srgb,var(--off) 38%,var(--bd))}
.attr-tot.pos{background:color-mix(in srgb,var(--bad-bg) 82%,transparent);color:var(--bad);border-color:color-mix(in srgb,var(--bad) 52%,var(--bd));box-shadow:0 0 0 1px color-mix(in srgb,var(--bad) 14%,transparent)}
.attr-tot.neg{background:color-mix(in srgb,var(--ok-bg) 82%,transparent);color:var(--ok);border-color:color-mix(in srgb,var(--ok) 48%,var(--bd));box-shadow:0 0 0 1px color-mix(in srgb,var(--ok) 14%,transparent)}
.attr-eq{flex-shrink:0;color:var(--muted);font-size:11px;font-weight:700;margin:0 1px}
.attr-tag{flex-shrink:0;padding:0.5px 5px;border-radius:4px;font-size:10.5px;font-weight:600;opacity:.88;white-space:nowrap}
.attr-tag.pos{background:var(--bad-bg);color:var(--bad)}.attr-tag.neg{background:var(--ok-bg);color:var(--ok)}
.attr-tag.plain{padding:0;border-radius:0;background:transparent;color:var(--muted);border:0;font-weight:500;opacity:1}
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
const REASONS={no_committed_p1:'当天尚无已提交签发',receipt_not_located:'未定位回执',terrain_metadata_after_cut:'地形资料晚于截止',p0_version:'P0 版本待适配'};
const CH_ORDER=[
  {key:'traj_base_c',tl:'ch_traj',name:'热力初值与轨迹',short:'初值走势'},
  {key:'sw_rad_c',tl:'ch_sw',name:'辐射与云光学',short:'日照云光'},
  {key:'le_wet_c',tl:'ch_le',name:'潜热/降水/融雪',short:'湿雨融雪'},
  {key:'entrain_break_c',tl:'ch_ent',name:'破雾与垂直混合',short:'破雾混合'},
  {key:'adv_press_c',tl:'ch_adv',name:'风场与高空平流',short:'风场平流'},
  {key:'nowcast_trend_c',tl:'ch_now',name:'对流冷池与雨后反弹',short:'冷池反弹'}
];

function el(tag,attrs,children){
  const n=document.createElement(tag);
  if(attrs)for(const[k,v]of Object.entries(attrs)){
    if(k==='class')n.className=v;
    else if(k==='style'){if(v!=null && v!==false)n.setAttribute('style',String(v));}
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
function distMomentsC(bkts,probs){
  if(!Array.isArray(bkts)||!Array.isArray(probs)||!bkts.length||bkts.length!==probs.length)return null;
  const g=bucketGeom(bkts),items=[];let wSum=0,mSum=0,vSum=0;
  for(let i=0;i<bkts.length;i++){const p=Math.max(0,Number(probs[i])||0),c=g[i]?.c;if(c!=null&&Number.isFinite(c)&&p>0){wSum+=p;mSum+=p*c;items.push({c,p});}}
  if(wSum<=1e-12)return null;const mean=mSum/wSum;
  for(const it of items)vSum+=it.p*(it.c-mean)*(it.c-mean);
  const variance=Math.max(0,vSum/wSum);return {mean,variance,sd:Math.sqrt(variance)};
}
const varBand=v=>v<0.03?{lbl:'完全锁死',cls:'ok'}:(v<0.18?{lbl:'高度收敛',cls:'ok'}:(v<0.45?{lbl:'双桶拉锯',cls:'lock'}:(v<1.35?{lbl:'常规宽度',cls:'brk'}:{lbl:'宽分布',cls:'bad'})));

function draw(main, snapshot, station, evDate, state, rerender, onManualRefresh, isArchive){
  const prevScroll=main.querySelector('.tl-scroll');
  const savedTop=(prevScroll && state.lastStation===station)?prevScroll.scrollTop:0;
  state.lastStation=station;
  main.replaceChildren();
  const r=snapshot?.stations?.[station];
  if(!r || (evDate && r.day && r.day!==evDate)){
    if(isArchive){
      main.appendChild(el('p',{class:'muted'},`昨日（${evDate||'该日'}）尚未留存盘中状态机归档（后续跨日将自动保留；下方 P1 卡片仍完整保留昨日 P_seb 物理核心指标与分桶分布）。`));
      return;
    }
    main.appendChild(el('p',{class:'muted'},!r ? '该站暂无展示数据' : '正在等待所选站日快照'));
    return;
  }
  const fmt=t=>t?new Intl.DateTimeFormat('zh-CN',{timeZone:r.zone||'UTC',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(t)):'—';
  const stale=!isArchive && (Date.now()-Date.parse(snapshot.updated)>25*60000);

  const tbRight = isArchive
    ? [el('span',{class:'pill ok'},'昨日终版归档')]
    : [
        el('button',{type:'button',disabled:state.refreshing,onclick:()=>onManualRefresh()},state.refreshing?'刷新中…':'手动刷新'),
        el('a',{href:`${state.boardUrl}?station=${encodeURIComponent(station)}`,target:'_blank',rel:'noopener'},'独立全屏打开 ↗')
      ];
  main.appendChild(el('div',{class:'toolbar'},[
    el('div',null,[el('strong',null,`${station} · ${r.day||''}`),' ',el('span',{class:'muted'},isArchive ? `归档于 ${fmt(r.cutoff || r.issued || snapshot.updated)}` : `更新 ${fmt(snapshot.updated)}`)]),
    el('div',{style:'display:flex;align-items:center;gap:7px;flex-wrap:wrap'},tbRight)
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
  const engVer=r.engine_version||(typeof curP1Ver==='function'?curP1Ver():'P1');
  const bkts=Array.isArray(r.buckets)?r.buckets:[];
  const isF=(r.unit==='F')||bkts.some(b=>/°F/.test(String(b)));
  const tU=isF?'°F':'°C', tU2=isF?'°F²':'°C²';
  const toDispT=c=>(typeof c==='number'&&Number.isFinite(c))?(isF?c*9/5+32:c):null;
  const toDispD=dc=>(typeof dc==='number'&&Number.isFinite(dc))?(isF?dc*9/5:dc):null;
  const fmtT=(c,d=2)=>{const x=toDispT(c);return x==null?'—':`${x.toFixed(d)}${tU}`;};
  const fmtTV=(c,d=2)=>{const x=toDispT(c);return x==null?'—':`${x.toFixed(d)}°`;};
  const fmtTN=(c,d=2)=>{const x=toDispT(c);return x==null?'—':x.toFixed(d);};
  const fmtDT=(dc,d=2)=>{const x=toDispD(dc);return x==null?'—':`${fmtS(x,d)}${tU}`;};
  const fmtDTV=(dc,d=2)=>{const x=toDispD(dc);return x==null?'—':`${fmtS(x,d)}°`;};
  const fmtAbsD=(dc,d=2)=>{const x=toDispD(dc);return x==null?'—':`${Math.abs(x).toFixed(d)}${tU}`;};
  const fmtAbsDV=(dc,d=2)=>{const x=toDispD(dc);return x==null?'—':`${Math.abs(x).toFixed(d)}°`;};
  const fmtVar=(v,d=3)=>(typeof v==='number'&&Number.isFinite(v))?(v*(isF?3.24:1)).toFixed(d):'—';
  const hasSeb=Array.isArray(r.p_seb)&&r.p_seb.length===bkts.length;
  const sebVec=hasSeb?r.p_seb:(Array.isArray(r.probabilities)?r.probabilities:[]);
  const execMeta=r.seb_exec_meta||{};

  const p0Mu=typeof sab.p0_mu_c==='number'&&isFinite(sab.p0_mu_c)?sab.p0_mu_c:null;
  const cfutVal=typeof sab.c_fut_max_c==='number'&&isFinite(sab.c_fut_max_c)?sab.c_fut_max_c:null;
  const rmaxVal=typeof sab.rmax_c==='number'&&isFinite(sab.rmax_c)?sab.rmax_c:(lastF&&typeof lastF.t==='number'?lastF.t:null);
  const muLock=typeof mix.mu_lock_c==='number'?mix.mu_lock_c:(typeof sab.mixture_mu_lock_c==='number'?sab.mixture_mu_lock_c:(typeof sab.mu_fut_c==='number'?sab.mu_fut_c:null));
  const dmuBreak=Math.max(0,Number(mix.dmu_break_c??sab.mixture_dmu_break_c??0)||0);
  const muBreak=typeof mix.mu_break_c==='number'?mix.mu_break_c:(typeof sab.mixture_mu_break_c==='number'?sab.mixture_mu_break_c:(muLock!=null?muLock+dmuBreak:null));
  const piBreak=Math.max(0,Math.min(0.55,Number(mix.pi_break??sab.mixture_pi_break??0)||0));
  const dmuAdv=Math.max(0,Number(mix.dmu_adv_c??sab.mixture_dmu_adv_c??0)||0);
  const muAdv=typeof mix.mu_adv_c==='number'?mix.mu_adv_c:(typeof sab.mixture_mu_adv_c==='number'?sab.mixture_mu_adv_c:(muLock!=null?muLock+dmuAdv:null));
  const piAdv=Math.max(0,Math.min(0.55,Number(mix.pi_adv??sab.mixture_pi_adv??0)||0));
  const wLock=typeof mix.w_lock==='number'&&isFinite(mix.w_lock)?Math.max(0,Math.min(1,mix.w_lock)):Math.max(0,1-piBreak-piAdv);
  const wTail=Math.max(0,Number(mix.w_tail??sab.a2floor_w_tail??0)||0);
  const hasBreakFork=(dmuBreak>0.005 || piBreak>0.005);
  const hasAdvFork=(dmuAdv>0.005 || piAdv>0.005);
  const hasAnyFork=hasBreakFork || hasAdvFork;
  const isThreeStateVer=(mix.is_three_state===true) || /^p0_seb_bayes_v(2[1-9]|[3-9]\d)/.test(String(engVer)) || (sab.mixture_pi_adv!=null);
  const isDualAdvVer=/^p0_seb_bayes_v(2[4-9]|[3-9]\d)/.test(String(engVer));
  const isV32SerialVer=/^p0_seb_bayes_v(3[2-9]|[4-9]\d)/.test(String(engVer));
  const execBrakeMode=String(execMeta.brake_mode||'legacy_disagree_k').toLowerCase();
  const advBranchEnabled=mix.has_adv_branch===true ? true : (mix.has_adv_branch===false ? false : (isDualAdvVer || (isThreeStateVer && typeof r.mode==='string' && r.mode.startsWith('FULL_SAT'))));
  const sigEff=typeof mix.sigma_eff_c==='number'?mix.sigma_eff_c:(typeof sab.sigma_fut_c==='number'?sab.sigma_fut_c:null);
  const wSeb=typeof s3.w_seb==='number'?s3.w_seb:(typeof sab.w_seb==='number'?sab.w_seb:null);
  const lamLin=typeof s3.lam_lin==='number'?s3.lam_lin:(typeof sab.lam_lin==='number'?sab.lam_lin:null);
  const pLock=typeof s3.p_peak_locked==='number'?s3.p_peak_locked:(typeof sab.p_peak_locked==='number'?sab.p_peak_locked:null);
  const nParams=typeof s3.n_params==='number'?s3.n_params:11;
  const nActiveParams=typeof s3.n_active_params==='number'?s3.n_active_params:(/^p0_seb_bayes_v(2[3-9]|[3-9]\d)/.test(String(engVer))?10:nParams);
  const timpVal=typeof r.seb_timp_c==='number'?r.seb_timp_c:(typeof sab.t_imp_c==='number'?sab.t_imp_c:null);
  const sebEv=typeof r.seb_ev==='number'?r.seb_ev:(typeof r.ev==='number'?r.ev:timpVal);
  const sebLow=typeof r.seb_low==='number'?r.seb_low:(r.low??0);
  const sebHigh=typeof r.seb_high==='number'?r.seb_high:(r.high??0);
  const sebMom=distMomentsC(bkts,sebVec), sebMean=sebMom?sebMom.mean:(sebEv!=null?sebEv:null), sebVar=sebMom?sebMom.variance:null, sebSd=sebMom?sebMom.sd:null, sebVb=sebVar!=null?varBand(sebVar):null;
  const sebMeanTip=sebMean!=null?`纯物理分箱分布均值 Σ(p·t) = ${fmtT(sebMean,3)}（与站日概率表“分布均值”同口径${muLock!=null?`，综合物理中心 μ_lock=${fmtT(muLock,2)}`:''}）`:'';
  const sebVarTip=sebVar!=null?`纯物理分箱分布方差 σ² = Σp(t−均值)²（标准差 σ = ${fmtAbsD(sebSd,2)}，均值 ${fmtT(sebMean,2)}）；${isF?'2°F 桶宽':'1°C 桶宽'}五档标尺：${isF?'<0.10 完全锁死 · 0.10–0.58 高度收敛 · 0.58–1.46 双桶拉锯 · 1.46–4.37 常规宽度 · ≥4.37 宽分布':'<0.03 完全锁死 · 0.03–0.18 高度收敛 · 0.18–0.45 双桶拉锯 · 0.45–1.35 常规宽度 · ≥1.35 宽分布'}`:'';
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
        typeof mc.tmax10_p50==='number'?el('span',null,['10年日高P50',el('b',null,fmtT(mc.tmax10_p50,1))]):null,
        typeof mc.kt_p50==='number'?el('span',null,['10年晴空Kt',el('b',null,mc.kt_p50.toFixed(2))]):null,
        typeof mc.soil_wetness_p50==='number'?el('span',null,['10年土湿',el('b',null,`${Math.round(mc.soil_wetness_p50*100)}%`)]):null,
        typeof mc.blh_p50_m==='number'?el('span',null,['午间混合高',el('b',null,`${Math.round(mc.blh_p50_m)}m`)]):null,
        typeof mc.onshore_dt_cph==='number'?el('span',null,[mc.onshore_dt_cph>=0.05?'当月向岸保温':'当月海/湖风冷',el('b',null,`${fmtDT(mc.onshore_dt_cph,2)}/h`)]):null
      ])
    ])
  ]);
  const glossFold=el('details',Object.assign({class:'t8-fold',ontoggle:e=>{state.showGloss=Boolean(e.currentTarget?.open)}},state.showGloss?{open:''}:{}),[
    el('summary',null,'📖 底层公式速查 ▾'),
    el('div',{class:'t8-fold-panel'},[
      el('div',{class:'t8-gloss-grid'},[
        el('div',null,[
          el('h4',null,isV32SerialVer?'1. 三态物理混合 + D3 细网格自校准 (P_seb_cal)':'1. 三态物理混合与左删失积分 (P_seb)'),
          el('p',null,isV32SerialVer
            ?'T_max = max(R_max, T_fut)，三态 Student-t 混合（w_lock / π_break / π_adv + A2FLOOR）先在扩展细网格导出累计分布纯数组 F_u，再经 D3 3 参温控（含 0-DOF 窄分布护栏）独立自校准并按 R_max 单次左删失得权威 P_seb_cal 与 SSOT 闭式预期最高温。'
            :'T_max = max(R_max, T_fut)，T_fut ~ w_lock·t_ν(μ_lock, σ_eff) + π_break·t_ν(μ_break, σ_eff) + π_adv·t_ν(μ_adv, σ_eff)（w_lock = 1−π_break−π_adv，叠加 A2FLOOR 轻重尾垫），经已出最高温 R_max 单次左删失积分得纯物理概率 P_seb 与闭式预期最高温。')
        ]),
        el('div',null,[
          el('h4',null,'2. SEB 6 大正交通道与单调约束'),
          el('p',null,(()=>{
            const fl=(sab.t8_active_flags&&typeof sab.t8_active_flags==='object')?sab.t8_active_flags:{};
            const slotTxt=(typeof fl.active_mean_slots==='number'&&typeof fl.total_mean_slots==='number'&&fl.total_mean_slots>0)
              ?`${fl.total_mean_slots} 维固定槽位中 ${fl.active_mean_slots} 维活跃单调锁定（${fl.retired_mean_slots??(fl.total_mean_slots-fl.active_mean_slots)} 维原地冻结退役）`
              :'固定物理槽位按当前制品动态激活并单调锁定';
            return `μ_lock = c_fut_max + ρ_eff·t_dev_eff + b0·(1−τ) + θ_8·e_yday·(1−ρ_eff) + Σθ_j·φ_j；${slotTxt}，无重叠划分进 6 大通道，严格算术闭环。`;
          })())
        ]),
        el('div',null,[
          el('h4',null,isV32SerialVer?'3. Stage-B 串行 PCHIP 解耦与下游 LCB 刹车':'3. 纯物理视角隔离'),
          el('p',null,isV32SerialVer
            ?`Stage-B 采用纯 NumPy Fritsch–Carlson PCHIP 保单调刚性平移 + Condition-First 外置总温控串行对数更新（${nActiveParams} 活跃标量，零 CDF 回调，盘中 P0 换根零旧锚残留）生成 P1；下游执行层采用 ${execBrakeMode==='p1_entropy_brake'?`纯 P1 归一化香农熵刹车（cH=${execMeta.brake_entropy_c??0.055}，零 Stage-A 耦合）`:(execBrakeMode==='lcb_var_brake'?`Brake_LCB_VAR06（λ=${execMeta.brake_lcb_lambda??0.75}, c0=${execMeta.brake_var_c0??0.06}, c1=${execMeta.brake_center_c1??0.02}）`:`legacy_disagree_k（k=${execMeta.disagree_penalty_k??0.25}）`)} 计算 P_exec。`
            :'本面板聚焦不掺盘前先验融合的纯实况物理状态机与权威概率 P_seb；与盘前 P0 经 Stage-B（10 活跃标量）融合后的正式服务概率 P1 请见下方融合卡片。')
        ])
      ])
    ])
  ]);

  main.appendChild(el('div',{class:'t8-telemetry'},[
    el('div',{class:'t8-tel-left'},[
      el('span',{class:'pill lock',title:isV32SerialVer
        ?`引擎版本 ${engVer} · Stage-A 物理核 + D3 细网格自校准 → Stage-B 纯 NumPy PCHIP 串行解耦（${nActiveParams} 活跃全局标量）→ ${execBrakeMode==='p1_entropy_brake'?`P1_ENT(cH=${execMeta.brake_entropy_c??0.055})`:(execBrakeMode==='lcb_var_brake'?'Brake_LCB_VAR06':'legacy_disagree_k')}`
        :`引擎版本 ${engVer} · Stage-A 三态物理混合（维持/破云/平流突破）+ Stage-B S3 纯信息论融合（${nActiveParams} 活跃全局标量）`},
        isV32SerialVer
          ?`SEB-BSM 串行解耦引擎（D3自校准 · PCHIP串行 · ${execBrakeMode==='p1_entropy_brake'?'纯P1熵刹车':(execBrakeMode==='lcb_var_brake'?'LCB刹车':'k刹车')}）`
          :`SEB-BSM 盘中物理引擎（${isThreeStateVer?'三态混合':'双态混合'} · ${nActiveParams}标量极简融合）`),
      el('span',{class:'pill '+(obsExp?'brk':'ok'),title:`地面 AWC 16 类全字段报文，最新观测 ${fmt(r.observation||r.cutoff)}`},[el('span',{class:'dot'}),`地面报文 ${fmt(r.observation||r.cutoff)}${m16.is_speci?' · 突发报':''}`]),
      el('span',{class:'pill '+satCls,title:MODE_ZH[r.mode]||r.mode},[el('span',{class:'dot'}),satPillTxt]),
      el('span',{class:'pill '+uaCls,title:'850/700hPa 高空廓线与边界层混合高度 BLH'},[el('span',{class:'dot'}),uaTxt])
    ]),
    el('div',{class:'t8-tel-right'},[climFold, glossFold])
  ]));

  // 0b. PROMINENT 1-LINE PLAIN-CHINESE VERDICT BANNER ("一句话盘中研判")
  const topDriver=[...CH_ORDER].map(c=>({name:c.name,v:chVals[c.key]})).sort((a,b)=>Math.abs(b.v)-Math.abs(a.v))[0];
  const dirTxt=dT>=0.20?`较盘前偏暖 ${fmtDT(dT,2)}`:(dT<=-0.20?`较盘前偏冷 ${fmtDT(dT,2)}`:'与盘前预报基本持平');
  const drvTxt=(topDriver && Math.abs(topDriver.v)>=0.06)?`主因「${topDriver.name}」${topDriver.v>0?'推温':'压温'} ${fmtDT(topDriver.v,2)}`:'各物理通道基本平衡';
  const brkTxt=(hasBreakFork && hasAdvFork)
    ?`同时存在 ${(piBreak*100).toFixed(1)}% 破云冲高（+${fmtAbsD(dmuBreak,2)} 至 ${muBreak!=null?fmtT(muBreak,2):'—'}）与 ${(piAdv*100).toFixed(1)}% 平流突破（+${fmtAbsD(dmuAdv,2)} 至 ${muAdv!=null?fmtT(muAdv,2):'—'}），谨防低估高温桶`
    :(hasBreakFork
      ?`存在 ${(piBreak*100).toFixed(1)}% 破云冲高风险（破云可多涨 +${fmtAbsD(dmuBreak,2)} 至 ${muBreak!=null?fmtT(muBreak,2):'—'}），谨防低估高温桶`
      :(hasAdvFork
        ?`存在 ${(piAdv*100).toFixed(1)}% 暖平流突破冷垫风险（突破可多涨 +${fmtAbsD(dmuAdv,2)} 至 ${muAdv!=null?fmtT(muAdv,2):'—'}），谨防低估高温桶`
        :'当前无低云锁顶或平流突破分叉，走单一剧本'));
  const lockNote=pLock!=null?(pLock>=0.72?`封顶概率 ${(pLock*100).toFixed(0)}%，大概率已见顶、慎追高`:`封顶概率 ${(pLock*100).toFixed(0)}%，头号桶指向 ${modeBkt||'—'}`):`头号桶指向 ${modeBkt||'—'}`;
  const bannerTone=(hasAdvFork&&piAdv>=0.08&&piAdv>=piBreak)?'tone-adv':(hasBreakFork&&piBreak>=0.08?'tone-brk':(dT>=0.25?'tone-bad':(dT<=-0.25||(pLock!=null&&pLock>=0.75)?'tone-ok':'')));
  main.appendChild(el('div',{class:`t8-summary-banner ${bannerTone}`},[
    el('span',{class:'t8-summary-tag'},'一句话盘中研判'),
    el('span',null,[el('strong',null,dirTxt),'；',drvTxt,'；',brkTxt,'；',lockNote,'。'])
  ]));

  // 1. SECTION 1 — HERO SPLIT (Plain-Chinese Three-State Fork + Pure-Physical Buckets)
  const bGeom=bucketGeom(bkts);
  const allBktRows=bkts.map((b,i)=>{
    const p=Math.max(0,Number(sebVec[i])||0);
    const dead=p<0.0005 && rmaxVal!=null && bGeom[i]?.c!=null && (bGeom[i].c+0.5*(bGeom[i].w||1))<=rmaxVal+0.05;
    return {b,i,p,dead};
  });
  const firstLiveIdx=allBktRows.findIndex(x=>!x.dead && x.p>=0.0005);
  const settleCut=(()=>{
    if(!bkts.length||!sebVec.length||firstLiveIdx<0)return null;
    const edgeOf=i=>{const g=bGeom[i];return (!g||g.c==null||!isFinite(g.c)||i>=bkts.length-1)?null:(g.c+0.5*(g.w||1));};
    const crossProbOf=i=>{let pUp=0,pTot=0;for(let j=0;j<allBktRows.length;j++){const pj=allBktRows[j].p;pTot+=pj;if(j>i)pUp+=pj;}return pTot>1e-9?Math.max(0,Math.min(1,pUp/pTot)):null;};
    const b0Edge=edgeOf(firstLiveIdx), b0Cross=b0Edge!=null?crossProbOf(firstLiveIdx):null, b0Stay=b0Cross!=null?1-b0Cross:null;
    let pickIdx=firstLiveIdx, isFloor=true;
    if((b0Edge==null||(b0Stay!=null&&b0Stay<0.05))&&muLock!=null){
      let bestI=-1,bestD=Infinity;
      for(let i=firstLiveIdx;i<bkts.length-1;i++){const e=edgeOf(i);if(e==null)continue;const d=Math.abs(muLock-e);if(d<bestD){bestD=d;bestI=i;}}
      if(bestI>=0){pickIdx=bestI;isFloor=(bestI===firstLiveIdx);}
    }
    const edgeC=edgeOf(pickIdx), pCross=edgeC!=null?crossProbOf(pickIdx):null;
    if(edgeC==null||pCross==null)return null;
    const pStay=1-pCross, diffC=muLock!=null?(muLock-edgeC):null, zSig=(diffC!=null&&sigEff!=null&&sigEff>1e-4)?(diffC/sigEff):null;
    const lowerBkt=bkts[pickIdx], upperBkt=bkts[pickIdx+1];
    const falseCrossWarn=(diffC!=null&&diffC>=0&&pCross<0.55);
    const nearEdgeWarn=(zSig!=null&&Math.abs(zSig)<0.5&&!falseCrossWarn);
    const tag=falseCrossWarn?'⚠ 中心越界但保底左尾仍重':(nearEdgeWarn?'⚖ 贴界拉锯（未满半倍波动）':(pCross>=0.65?'✓ 跨界占优':(pStay>=0.65?'🔒 留守下侧占优':'↔ 界限博弈')));
    const cls=falseCrossWarn?'brk':(nearEdgeWarn?'lock':(pCross>=0.65?'bad':(pStay>=0.65?'ok':'lock')));
    return {pickIdx,isFloor,edgeC,pCross,pStay,diffC,zSig,lowerBkt,upperBkt,tag,cls};
  })();
  const lockRoleName=(hasBreakFork && !hasAdvFork)?'锁云态':'维持态';
  const buildForkSvg=()=>{
    const pts=[rmaxVal,p0Mu,muLock,settleCut?settleCut.edgeC:null,hasBreakFork?muBreak:null,hasAdvFork?muAdv:null].filter(v=>typeof v==='number'&&isFinite(v));
    if(!pts.length)return null;
    const rawMin=Math.min(...pts),rawMax=Math.max(...pts),pad=Math.max(1.2,(rawMax-rawMin)*0.34),lo=rawMin-pad,hi=rawMax+pad;
    const bothFork=hasBreakFork && hasAdvFork && muBreak!=null && muAdv!=null;
    const W=520,H=bothFork?112:98,padL=28,padR=28,axisY=bothFork?60:50,plotW=W-padL-padR;
    const xOf=v=>padL+plotW*Math.max(0,Math.min(1,(v-lo)/Math.max(0.5,hi-lo))),clampX=(x,m)=>Math.max(padL+m,Math.min(W-padR-m,x)),nodes=[];
    nodes.push(svgEl('line',{x1:padL,x2:W-padR,y1:axisY,y2:axisY,stroke:'var(--bd)','stroke-width':3,'stroke-linecap':'round'}));
    const xR=rmaxVal!=null?xOf(rmaxVal):null,xP0=p0Mu!=null?xOf(p0Mu):null,xCut=settleCut?xOf(settleCut.edgeC):null;
    if(xR!=null){if(xR>padL+2)nodes.push(svgEl('rect',{x:padL,y:axisY-6,width:nf(xR-padL),height:12,rx:3,fill:'var(--bad)','fill-opacity':0.14}));nodes.push(svgEl('line',{x1:nf(xR),x2:nf(xR),y1:axisY-13,y2:axisY+13,stroke:'var(--bad)','stroke-width':2}));}
    if(xP0!=null)nodes.push(svgEl('line',{x1:nf(xP0),x2:nf(xP0),y1:axisY-10,y2:axisY+10,stroke:'var(--muted)','stroke-width':1.3,'stroke-dasharray':'3 2'}));
    if(xCut!=null){
      const cutTip=`${settleCut.isFloor?'保底':'邻近'}结算界限 ${fmtT(settleCut.edgeC,1)}（${settleCut.lowerBkt} / ${settleCut.upperBkt} 分界）：跨界 ≥${settleCut.upperBkt} 概率 ${(settleCut.pCross*100).toFixed(1)}%`;
      nodes.push(svgEl('line',{x1:nf(xCut),x2:nf(xCut),y1:axisY-15,y2:axisY+15,stroke:'var(--teal)','stroke-width':1.8,'stroke-dasharray':'2.5 2'},[svgEl('title',null,cutTip)]));
      nodes.push(svgEl('polygon',{points:`${nf(xCut)},${axisY-18} ${nf(xCut-3.5)},${axisY-13} ${nf(xCut+3.5)},${axisY-13}`,fill:'var(--teal)'},[svgEl('title',null,cutTip)]));
    }
    const botY1=axisY+27,botY2=axisY+43;
    if(xR!=null&&xP0!=null){
      if(Math.abs(xR-xP0)>=102){nodes.push(svgEl('text',{x:nf(clampX(xR,42)),y:botY1,'text-anchor':'middle','font-size':10,'font-weight':700,fill:'var(--bad)'},`已出最高 ${fmtTV(rmaxVal,1)}`),svgEl('text',{x:nf(clampX(xP0,36)),y:botY1,'text-anchor':'middle','font-size':10,fill:'var(--muted)'},`盘前 ${fmtTV(p0Mu,2)}`));}
      else{const rL=xR<=xP0,xLt=rL?xR:xP0,xRt=rL?xP0:xR;if(xLt>=padL+84&&xRt<=W-padR-84){nodes.push(svgEl('text',{x:nf(xR+(rL?-6:6)),y:botY1,'text-anchor':rL?'end':'start','font-size':10,'font-weight':700,fill:'var(--bad)'},`已出最高 ${fmtTV(rmaxVal,1)}`),svgEl('text',{x:nf(xP0+(rL?6:-6)),y:botY1,'text-anchor':rL?'start':'end','font-size':10,fill:'var(--muted)'},`盘前 ${fmtTV(p0Mu,2)}`));}else{nodes.push(svgEl('text',{x:nf(clampX(xR,42)),y:botY1,'text-anchor':'middle','font-size':10,'font-weight':700,fill:'var(--bad)'},`已出最高 ${fmtTV(rmaxVal,1)}`),svgEl('line',{x1:nf(xP0),x2:nf(xP0),y1:axisY+11,y2:botY2-10,stroke:'var(--muted)','stroke-width':0.9,'stroke-dasharray':'2 2','stroke-opacity':0.6}),svgEl('text',{x:nf(clampX(xP0,36)),y:botY2,'text-anchor':'middle','font-size':10,fill:'var(--muted)'},`盘前 ${fmtTV(p0Mu,2)}`));}}
    }else if(xR!=null){nodes.push(svgEl('text',{x:nf(clampX(xR,42)),y:botY1,'text-anchor':'middle','font-size':10,'font-weight':700,fill:'var(--bad)'},`已出最高 ${fmtTV(rmaxVal,1)}`));}
    else if(xP0!=null){nodes.push(svgEl('text',{x:nf(clampX(xP0,36)),y:botY1,'text-anchor':'middle','font-size':10,fill:'var(--muted)'},`盘前 ${fmtTV(p0Mu,2)}`));}

    const xL=muLock!=null?xOf(muLock):null;
    const lockWtPct=wLock*100, brkWtPct=piBreak*100, advWtPct=piAdv*100;
    const forks=[];
    if(hasBreakFork&&muBreak!=null)forks.push({kind:'brk',name:'破云态',mu:muBreak,dmu:dmuBreak,wt:brkWtPct,col:'var(--brk)',xReal:xOf(muBreak)});
    if(hasAdvFork&&muAdv!=null)forks.push({kind:'adv',name:'平流突破态',mu:muAdv,dmu:dmuAdv,wt:advWtPct,col:'var(--adv)',xReal:xOf(muAdv)});
    forks.sort((a,b)=>a.mu-b.mu);
    let prevX=xL;
    forks.forEach((f,i)=>{
      const minX=prevX!=null?(prevX+18):padL;
      const maxX=W-padR-(forks.length-1-i)*18;
      f.xVis=Math.max(minX,Math.min(maxX,f.xReal));
      prevX=f.xVis;
    });

    if(xL!=null&&forks.length){
      forks.forEach((f,i)=>{
        const yOff=forks.length===2?(i===0?-2.5:2.5):0;
        nodes.push(svgEl('line',{x1:nf(xL),x2:nf(f.xVis),y1:nf(axisY+yOff),y2:nf(axisY+yOff),stroke:f.col,'stroke-width':forks.length===2?3.2:4.5,'stroke-dasharray':'5 3'}));
        if(forks.length===1 && f.xVis-xL>=34){
          nodes.push(svgEl('text',{x:nf((xL+f.xVis)/2),y:axisY-11,'text-anchor':'middle','font-size':9.5,'font-weight':800,fill:f.col},`+${fmtAbsDV(f.dmu,2)}`));
        }
      });
    }
    if(xL!=null&&forks.length===1){
      const f=forks[0], midX=(xL+f.xVis)/2, topY=18;
      const lxA=Math.max(padL+128,Math.min(xL-4,midX-8)), fxA=Math.min(W-padR-138,Math.max(f.xVis+4,midX+8));
      nodes.push(svgEl('line',{x1:nf(xL),x2:nf(Math.min(xL,lxA)),y1:axisY-8,y2:topY+4,stroke:'var(--lock)','stroke-width':1,'stroke-opacity':0.45}),svgEl('line',{x1:nf(f.xVis),x2:nf(Math.max(f.xVis,fxA)),y1:axisY-8,y2:topY+4,stroke:f.col,'stroke-width':1,'stroke-opacity':0.45}));
      nodes.push(svgEl('text',{x:nf(lxA),y:topY,'text-anchor':'end','font-size':10.5,'font-weight':800,fill:'var(--lock)'},`${lockRoleName} ${fmtTV(muLock,2)} (${lockWtPct.toFixed(1)}%)`),svgEl('text',{x:nf(fxA),y:topY,'text-anchor':'start','font-size':10.5,'font-weight':800,fill:f.col},`${f.name} ${fmtTV(f.mu,2)} (${f.wt.toFixed(1)}%)`));
    }else if(xL!=null&&forks.length===2){
      const [f1,f2]=forks;
      const topY1=15, topY2=32;
      const lxA=Math.max(padL+126,Math.min(xL-6,W*0.44));
      const f1A=Math.max(lxA+16,Math.min(W-padR-148,f1.xVis));
      const f2A=Math.max(lxA+16,Math.min(W-padR-148,f2.xVis+4));
      nodes.push(svgEl('line',{x1:nf(xL),x2:nf(Math.min(xL,lxA)),y1:axisY-8,y2:topY2+3,stroke:'var(--lock)','stroke-width':1,'stroke-opacity':0.45}));
      nodes.push(svgEl('line',{x1:nf(f1.xVis),x2:nf(f1A),y1:axisY-8,y2:topY1+4,stroke:f1.col,'stroke-width':1,'stroke-opacity':0.45}));
      nodes.push(svgEl('line',{x1:nf(f2.xVis),x2:nf(f2A),y1:axisY-8,y2:topY2+4,stroke:f2.col,'stroke-width':1,'stroke-opacity':0.45}));
      nodes.push(svgEl('text',{x:nf(lxA),y:topY2,'text-anchor':'end','font-size':10,'font-weight':800,fill:'var(--lock)'},`${lockRoleName} ${fmtTV(muLock,2)} (${lockWtPct.toFixed(1)}%)`));
      nodes.push(svgEl('text',{x:nf(f1A),y:topY1,'text-anchor':'start','font-size':10,'font-weight':800,fill:f1.col},`${f1.name} ${fmtTV(f1.mu,2)} (${f1.wt.toFixed(1)}%)`));
      nodes.push(svgEl('text',{x:nf(f2A),y:topY2,'text-anchor':'start','font-size':10,'font-weight':800,fill:f2.col},`${f2.name} ${fmtTV(f2.mu,2)} (${f2.wt.toFixed(1)}%)`));
    }else if(xL!=null){const anc=xL>W-padR-85?'end':(xL<padL+85?'start':'middle');nodes.push(svgEl('text',{x:nf(xL),y:20,'text-anchor':anc,'font-size':10.5,'font-weight':800,fill:'var(--lock)'},`综合物理中心 ${fmtTV(muLock,2)} (100%)`));}
    if(xL!=null)nodes.push(svgEl('circle',{cx:nf(xL),cy:axisY,r:6.5,fill:'var(--lock)',stroke:'var(--surf)','stroke-width':2},[svgEl('title',null,`${hasAnyFork?`${lockRoleName}（维持现状）`:'综合物理中心'} (μ_lock) ${fmtT(muLock,2)}，权重 ${lockWtPct.toFixed(2)}%`)]));
    forks.forEach(f=>{
      const tip=f.kind==='brk'?`破云态（若破云补涨 μ_break）${fmtT(f.mu,2)}（+${fmtAbsD(f.dmu,2)}），权重 ${f.wt.toFixed(2)}%`:`平流突破态（若暖平流突破冷垫 μ_adv）${fmtT(f.mu,2)}（+${fmtAbsD(f.dmu,2)}），权重 ${f.wt.toFixed(2)}%`;
      nodes.push(svgEl('circle',{cx:nf(f.xVis),cy:axisY,r:6.5,fill:f.col,stroke:'var(--surf)','stroke-width':2},[svgEl('title',null,tip)]));
    });
    return svgEl('svg',{class:'viz-svg t8-fork-svg',viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':'三态温度分叉轴'},nodes);
  };
  const buildForkLegend=()=>{
    const lockWtPct=wLock*100,brkWtPct=piBreak*100,advWtPct=piAdv*100,items=[];
    if(muLock!=null)items.push(el('span',{class:'fork-lg-item',title:`${lockRoleName}（维持现状）权重 ${lockWtPct.toFixed(2)}%`},[el('span',{class:'fork-lg-dot',style:'background:var(--lock)'}),el('span',{style:'color:var(--lock);font-weight:700'},hasAnyFork?`综合物理中心（维持现状） ${fmtT(muLock,2)}`:`综合物理中心 ${fmtT(muLock,2)}`),el('span',{class:'fork-lg-wt lock'},`${lockRoleName}权重 ${lockWtPct.toFixed(2)}%`)]));
    if(hasBreakFork&&muBreak!=null)items.push(el('span',{class:'fork-lg-item',title:`破云态（若破云补涨）权重 ${brkWtPct.toFixed(2)}%`},[el('span',{class:'fork-lg-dot',style:'background:var(--brk)'}),el('span',{style:'color:var(--brk);font-weight:700'},`若破云补涨 ${fmtT(muBreak,2)} (+${fmtAbsDV(dmuBreak,2)})`),el('span',{class:'fork-lg-wt brk'},`破云态权重 ${brkWtPct.toFixed(2)}%`)]));
    if(hasAdvFork&&muAdv!=null)items.push(el('span',{class:'fork-lg-item',title:`平流突破态（若暖平流突破冷垫）权重 ${advWtPct.toFixed(2)}%`},[el('span',{class:'fork-lg-dot',style:'background:var(--adv)'}),el('span',{style:'color:var(--adv);font-weight:700'},`若平流突破 ${fmtT(muAdv,2)} (+${fmtAbsDV(dmuAdv,2)})`),el('span',{class:'fork-lg-wt adv'},`平流态权重 ${advWtPct.toFixed(2)}%`)]));
    if(rmaxVal!=null)items.push(el('span',{class:'fork-lg-item'},[el('span',{class:'fork-lg-bar',style:'background:var(--bad)'}),el('span',{style:'color:var(--bad);font-weight:600'},`已出最高 ${fmtT(rmaxVal,1)}`)]));
    if(settleCut)items.push(el('span',{class:'fork-lg-item',title:`${settleCut.isFloor?'保底桶上沿':'中心邻近'}连续结算界限（${settleCut.lowerBkt} / ${settleCut.upperBkt} 分界）`},[el('span',{class:'fork-lg-dash',style:'border-left-color:var(--teal);border-left-width:2px'}),el('span',{style:'color:var(--teal);font-weight:700'},`结算界 ${fmtT(settleCut.edgeC,1)}`)]));
    if(p0Mu!=null)items.push(el('span',{class:'fork-lg-item'},[el('span',{class:'fork-lg-dash'}),el('span',{style:'color:var(--muted)'},`盘前 P0 ${fmtT(p0Mu,2)}`)]));
    return items.length?el('div',{class:'fork-legend'},items):null;
  };
  const buildSettleCutBox=()=>{
    if(!settleCut)return null;
    const stayPct=(settleCut.pStay*100).toFixed(1), crossPct=(settleCut.pCross*100).toFixed(1);
    const marginTxt=settleCut.diffC!=null?`中心距界 ${fmtDT(settleCut.diffC,2)}${settleCut.zSig!=null?` (${settleCut.zSig>=0?'+':''}${settleCut.zSig.toFixed(2)}倍波动)`:''}`:'';
    const cutTip=`${settleCut.isFloor?'保底桶':'邻近桶'}结算界限 ${fmtT(settleCut.edgeC,1)}：${settleCut.isFloor?'因左删失保底桶吞并整个左尾，即使 μ_lock 刚过 0.5 界限，实盘仍常有 40%–56% 停在保底桶；通常需领先界限 ≥0.5σ 且跨界概率占优才稳过。':'盘中爬坡期观察距离 μ_lock 最近的结算界限及真正站稳上侧的累积概率。'}`;
    return el('div',{class:'cut-box',title:cutTip},[
      el('div',{class:'cut-hd'},[
        el('span',null,[el('strong',{style:'color:var(--teal)'},`${settleCut.isFloor?'保底结算界限':'邻近结算界限'} ${fmtT(settleCut.edgeC,1)}`),marginTxt?` · ${marginTxt}`:'']),
        el('span',{class:'pill '+settleCut.cls,style:'padding:0.5px 6px;font-size:10px'},settleCut.tag)
      ]),
      el('div',{class:'cut-bar'},[
        el('div',{class:'cut-stay',style:`width:${stayPct}%`}),
        el('div',{class:'cut-cross',style:`width:${crossPct}%`})
      ]),
      el('div',{class:'cut-ft'},[
        el('span',null,[settleCut.isFloor?`留守 ${settleCut.lowerBkt} `:`≤${settleCut.lowerBkt} `,el('b',null,`${stayPct}%`)]),
        el('span',null,[`跨界 ≥${settleCut.upperBkt} `,el('b',{style:'color:var(--teal)'},`${crossPct}%`)])
      ])
    ]);
  };

  const piPct=piBreak*100;
  const piBarPct=Math.max(0,Math.min(100,(piBreak/0.55)*100));
  const piActive=piBreak>0.05;
  const advPct=piAdv*100;
  const advBarPct=Math.max(0,Math.min(100,(piAdv/0.55)*100));
  const advActive=piAdv>0.05;
  const totBreakPct=(piBreak+piAdv)*100;
  const tensionNote=(hasBreakFork && hasAdvFork)
    ?`破云概率 ${piPct.toFixed(1)}%（+${fmtAbsD(dmuBreak,2)} 至 ${muBreak!=null?fmtT(muBreak,2):'—'}）＋ 平流突破 ${advPct.toFixed(1)}%（+${fmtAbsD(dmuAdv,2)} 至 ${muAdv!=null?fmtT(muAdv,2):'—'}），合计上尾突破权重 ${totBreakPct.toFixed(1)}%（引擎总上限 65%），模型主动保留高温桶质量、拒绝过早锁死。`
    :(hasBreakFork
      ?`破云概率 ${piPct.toFixed(1)}%，若云散放晴可补涨 +${fmtAbsD(dmuBreak,2)} 至 ${muBreak!=null?fmtT(muBreak,2):'—'}，模型主动保留高温桶概率、拒绝过早锁死。`
      :(hasAdvFork
        ?`平流突破概率 ${advPct.toFixed(1)}%，若暖平流或锋面突破冷垫可补涨 +${fmtAbsD(dmuAdv,2)} 至 ${muAdv!=null?fmtT(muAdv,2):'—'}，模型主动保留高温桶上尾质量。`
        :`当前无低云锁顶或平流突破分叉，温度走势按单一剧本收敛于综合物理中心 ${muLock!=null?fmtT(muLock,2):'—'}。`));

  const regKey=execMeta.regime?String(execMeta.regime):null;
  const regCls=regKey==='LOCK_CAP'?'ok':(regKey==='SURGE_SWING'?'bad':'');
  const heroTempC=(muLock!=null?muLock:(timpVal!=null?timpVal:(sebEv!=null?sebEv:heroModeC)));

  const pkH=typeof sab.peak_hour_local==='number'&&isFinite(sab.peak_hour_local)?sab.peak_hour_local:null,h2p=typeof sab.hours_to_peak==='number'&&isFinite(sab.hours_to_peak)?sab.hours_to_peak:null;
  const fmtHM=h=>{const m=Math.round(((h%24)+24)%24*60);return `${String(Math.floor(m/60)%24).padStart(2,'0')}:${String(m%60).padStart(2,'0')}`;};
  const pkRegZh={NORMAL_SOLAR:'午后日照峰',NOCTURNAL_WARM_ADV:'⚡夜间暖锋延后',EARLY_COLD_FRONT:'❄凌晨冷锋早峰'}[sab.peak_regime]||'午后日照峰';
  const pkRegCls=sab.peak_regime==='NOCTURNAL_WARM_ADV'?'bad':(sab.peak_regime==='EARLY_COLD_FRONT'?'lock':'brk');
  const pkStatus=h2p==null?'':(Math.abs(h2p)<=0.5?'🎯 临近见顶窗口':(h2p>0?`距见顶还有 ${h2p.toFixed(1)}h`:`已过预计峰 ${Math.abs(h2p).toFixed(1)}h`));
  const pkBanner=pkH!=null?el('div',{class:'peak-banner',title:`24h 抛物线与白昼主峰推算最高温时刻（当地 ${fmtHM(pkH)}${sab.peak_hour_day_local!=null?`，白昼主峰 ${String(sab.peak_hour_day_local).padStart(2,'0')}:00`:''}${sab.post_pk_adv>0.15?`，后续暖平流 +${fmtAbsD(Number(sab.post_pk_adv),1)}`:''}）`},[el('div',{class:'pk-meta'},[el('span',{style:'color:var(--muted);font-weight:600'},'推算最高温时刻'),el('span',{class:'pk-time'},fmtHM(pkH)),el('span',{class:'pill '+pkRegCls},pkRegZh)]),pkStatus?el('span',{class:'pill '+(h2p!=null&&h2p<-0.5?'ok':'brk')},pkStatus):null]):null;

  const leftHero=el('div',{class:'panel'},[
    el('div',{class:'panel-hd'},[
      el('h2',{title:'Stage-A 三态物理混合状态机（维持态 μ_lock / 破云态 μ_break / 平流突破态 μ_adv）'},'盘中三态温度研判'),
      el('div',{style:'display:flex;gap:5px;flex-wrap:wrap'},[
        regKey?el('span',{class:'pill '+regCls,title:`执行三态 ${regKey}`},EXEC_REG_ZH[regKey]||regKey):null,
        typeof sab.tau==='number'?el('span',{class:'pill lock',title:`太阳累积升温进度 τ=${(sab.tau*100).toFixed(1)}%`},`白天进度 ${Math.round(sab.tau*100)}% · ${PH_ZH[sab.solar_phase]||''}`):null
      ])
    ]),
    el('div',{class:'hero-top'},[
      el('div',{class:'hero-main-temp'},[
        el('div',{class:'hero-val',title:`综合物理中心 μ_lock（维持现状核心峰值${timpVal!=null?`；含保底与三态突破期望均值 ${fmtT(timpVal,2)}`:''}）`},[fmtTN(heroTempC,2),el('small',null,tU)]),
        modeBkt?el('span',{class:'pill teal',title:'纯物理概率第一名的主力温度桶 (MODE)'},`头号桶 ${modeBkt}`):null,
        el('span',{class:'pill '+(dT>=0.15?'bad':(dT<=-0.15?'ok':'')),title:'综合物理中心相对盘前 P0 的修正'},`较盘前 ${fmtDT(dT,2)}`)
      ]),
      rmaxVal!=null?el('span',{class:'pill bad',title:'今日已报实况最高温硬下界 R_max'},`已出最高温（保底）${fmtT(rmaxVal,1)}`):null
    ]),
    pkBanner,
    (sebMean!=null||sebVar!=null)?el('div',{class:'seb-mv-strip'},[
      el('div',{class:'seb-mv-card',style:'--mv-c:var(--teal)',title:sebMeanTip},[
        el('div',{class:'seb-mv-hd'},[el('span',null,'分布均值'),el('span',{class:'pill teal',style:'padding:0 6px;font-size:10px'},modeBkt?`众数 ${modeBkt}`:'纯物理均值')]),
        el('div',{class:'seb-mv-val'},sebMean!=null?[fmtTN(sebMean,2),el('small',null,tU)]:'—'),
        el('div',{class:'seb-mv-sub'},`按纯物理分箱加权期望${typeof r.seb_median==='number'?` · 中位 ${fmtT(r.seb_median,2)}`:''}`)
      ]),
      el('div',{class:'seb-mv-card',style:`--mv-c:var(--${sebVb?sebVb.cls:'muted'})`,title:sebVarTip},[
        el('div',{class:'seb-mv-hd'},[el('span',null,'分布方差'),sebVb?el('span',{class:`pill ${sebVb.cls}`,style:'padding:0 6px;font-size:10px'},sebVb.lbl):null]),
        el('div',{class:'seb-mv-val'},sebVar!=null?[fmtVar(sebVar,3),el('small',null,tU2)]:'—'),
        el('div',{class:'seb-mv-sub'},sebSd!=null?`标准差 ${fmtAbsD(sebSd,2)} · ${isF?'2°F':'1°C'}桶宽五档标尺`:'暂无分箱方差')
      ])
    ]):null,
    el('div',{class:'hero-kv-row'},[
      el('span',{title:'80% 把握落点区间 (P10–P90)'},['八成落点区间 ',el('b',null,`${fmtTN(sebLow,2)} ~ ${fmtT(sebHigh,2)}`)]),
      sigEff!=null?el('span',{title:`校准后有效波动尺度 σ_eff（σ_eff²=${fmtVar(sigEff*sigEff,3)}${tU2}，厚尾自由度 ν=${(sab.nu??6).toFixed(1)}${wTail>0?`，A2FLOOR 重尾垫 ${(wTail*100).toFixed(2)}%`:''}）`},['波动宽度 ',el('b',null,`±${fmtAbsDV(sigEff,2)}`)]):null
    ]),
    el('div',{class:'fork-wrap'},[
      buildForkSvg(),
      buildForkLegend(),
      buildSettleCutBox(),
      !hasAnyFork?el('div',{class:'fork-calm',title:`当前未触发破云或平流突破分叉（π_break ≤ 0.5% 且 π_adv ≤ 0.5%）`},[
        el('span',null,'当前无低云破云或平流突破 · 单一剧本'),
        el('span',{class:'muted'},'橙点表破云 · 紫点表暖平流突破')
      ]):null
    ]),
    el('div',{class:'tension-box'},[
      el('div',{class:'tension-subrow'},[
        el('div',{class:'tension-hd'},[
          el('strong',{style:piActive?'color:var(--brk)':undefined,title:'π_break：低云撕裂转晴的突破概率（单支上限 55%）'},'破云概率（0%–55% 上限）'),
          el('strong',{style:piActive?'color:var(--brk)':'color:var(--lock)'},`${piPct.toFixed(1)}%${hasBreakFork?` · 破云可多涨 +${fmtAbsD(dmuBreak,2)}`:''}`)
        ]),
        el('div',{class:'tension-track'},[el('div',{class:'tension-fill'+(piActive?' active':''),style:`width:${piBarPct.toFixed(1)}%`})])
      ]),
      el('div',{class:'tension-subrow'},[
        el('div',{class:'tension-hd'},[
          el('strong',{style:advActive?'color:var(--adv)':undefined,title:'π_adv：暖平流或锋面突破冷垫的概率（单支上限 55%，与破云合计上限 65%）'},'平流突破概率（0%–55% 上限）'),
          el('strong',{style:advActive?'color:var(--adv)':(advBranchEnabled?'color:var(--lock)':'color:var(--muted)')},hasAdvFork?`${advPct.toFixed(1)}% · 突破可多涨 +${fmtAbsD(dmuAdv,2)}`:(advBranchEnabled?`${advPct.toFixed(1)}% · 未触发`:'0.0% · 仅卫星模式启用'))
        ]),
        el('div',{class:'tension-track'},[el('div',{class:'tension-fill adv'+(advActive?' active':''),style:`width:${advBarPct.toFixed(1)}%`})])
      ]),
      el('div',{class:'tension-ticks'},[el('span',null,'0% 无突破'),el('span',null,'15% 留意'),el('span',null,'35% 高风险'),el('span',null,(hasBreakFork&&hasAdvFork)?`合计 ${totBreakPct.toFixed(1)}% / 65%总上限`:'55% 单支上限')]),
      el('div',{class:'tension-note'},[el('strong',null,'三态解读：'),tensionNote])
    ])
  ]);

  const lastLiveIdx=[...allBktRows].reverse().findIndex(x=>x.p>=0.002);
  const endIdx=lastLiveIdx>=0?(allBktRows.length-1-lastLiveIdx):(allBktRows.length-1);
  const startIdx=Math.max(0,(firstLiveIdx>=0?firstLiveIdx:0)-1);
  const shownBkts=allBktRows.slice(startIdx,endIdx+1);
  const maxBktP=Math.max(...shownBkts.map(x=>x.p),0.15);

  const buildHeroTempCurve=()=>{
    const pts=tl.filter(x=>x&&typeof x.h==='number'&&isFinite(x.h));
    const dayKey=evDate || r.day || '';
    const mktInfo=(()=>{
      const sdObj=typeof SD!=='undefined'?SD:(typeof window!=='undefined'?window.SD:null);
      const sdData=sdObj&&sdObj.data&&sdObj.data.available&&(sdObj.data.station_id===station)?sdObj.data:null;
      if(!sdData||!dayKey)return {pts:[], curMean:null, curMode:null, curModeP:null};
      const sdDay=(sdData.days||[]).find(x=>x&&x.event_date===dayKey);
      const mk=(sdDay&&sdDay.market)||null;
      const curStats=(mk&&mk.stats)||null;
      const curMean=(curStats&&curStats.mean_c!=null&&isFinite(curStats.mean_c))?Number(curStats.mean_c):null;
      const curMode=(curStats&&curStats.mode)||null;
      const curModeP=(curStats&&curStats.mode_p!=null&&isFinite(curStats.mode_p))?Number(curStats.mode_p):null;
      const tr=((mk&&mk.trend)||[]).filter(p=>p&&p.at_utc&&(p.vector||(p.stats&&p.stats.mean_c!=null)));
      const axis=(sdDay&&sdDay.axis)||[];
      const centre=Object.fromEntries(axis.map(a=>[a.bucket,a.centre_c]));
      const order=axis.map(a=>a.bucket);
      const tz=sdData.timezone||r.zone||r.timezone||'UTC';
      const fmtLocal=iso=>{
        try{
          const parts=new Intl.DateTimeFormat('en-CA',{timeZone:tz,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).formatToParts(new Date(iso));
          const get=k=>(parts.find(p=>p.type===k)||{}).value||'';
          const hh=Number(get('hour'))%24, mm=Number(get('minute'))||0;
          return {ymd:`${get('year')}-${get('month')}-${get('day')}`, h:hh+mm/60};
        }catch(_e){return null;}
      };
      const out=[];
      for(const p of tr){
        const loc=fmtLocal(p.at_utc);
        if(!loc||loc.ymd!==dayKey)continue;
        let mean=(p.stats&&p.stats.mean_c!=null&&isFinite(p.stats.mean_c))?Number(p.stats.mean_c):null;
        let mode=(p.stats&&p.stats.mode)||null, modeP=(p.stats&&p.stats.mode_p!=null)?Number(p.stats.mode_p):null;
        if(mean==null&&p.vector&&order.length){
          const tot=order.reduce((a,b)=>a+(Number(p.vector[b])||0),0);
          if(tot>0){
            let m=0, bp=-1, bm=null;
            for(const b of order){
              const q=(Number(p.vector[b])||0)/tot;
              m+=q*(centre[b]??0);
              if(q>bp){bp=q;bm=b;}
            }
            mean=m; if(!mode){mode=bm;modeP=bp;}
          }
        }
        if(mean!=null&&isFinite(mean))out.push({h:loc.h, mean, mode, modeP});
      }
      out.sort((a,b)=>a.h-b.h);
      let ptsOut=out;
      if(out.length>48){
        const keep=[out[0]];
        const stride=(out.length-1)/46;
        for(let i=1;i<47;i++)keep.push(out[Math.round(i*stride)]);
        keep.push(out[out.length-1]);
        ptsOut=keep;
      }
      if(!ptsOut.length&&curMean!=null){
        const loc=mk&&mk.observed_at_utc?fmtLocal(mk.observed_at_utc):null;
        const hNow=loc&&loc.ymd===dayKey?loc.h:(pts.length?pts[pts.length-1].h:12);
        ptsOut=[{h:hNow, mean:curMean, mode:curMode, modeP:curModeP}];
      }
      return {pts:ptsOut, curMean:ptsOut.length?ptsOut[ptsOut.length-1].mean:curMean, curMode, curModeP};
    })();
    const mlPts=pts
      .map(p=>({
        h:p.h,
        t:typeof p.t==='number'&&isFinite(p.t)?p.t:null,
        ml:typeof p.mu_fut==='number'&&isFinite(p.mu_fut)?p.mu_fut:null,
        speci:Boolean(p.speci)
      }))
      .filter(p=>p.ml!=null);
    if(!mlPts.length){
      return el('div',{class:'hero-curve-wrap'},[
        el('div',{class:'hero-curve-hd'},[el('span',null,'盘中温度变化曲线')]),
        el('div',{class:'muted',style:'padding:6px 2px'},'尚无盘中逐报综合物理中心轨迹')
      ]);
    }
    const tVals=mlPts.map(p=>p.ml);
    const tMinR=Math.min(...tVals), tMaxR=Math.max(...tVals);
    let tMin=Math.floor(tMinR*2)/2;
    let tMax=Math.ceil(tMaxR*2)/2;
    if(tMinR-tMin<0.08)tMin-=0.5;
    if(tMax-tMaxR<0.08)tMax+=0.5;
    if(tMax-tMin<1.0){tMin-=0.5;tMax+=0.5;}
    const yTicks=[];
    for(let v=tMin;v<=tMax+1e-6;v=Math.round((v+0.5)*10)/10)yTicks.push(v);
    const yLabStep=yTicks.length>9?2:1;

    const W=420, H=152, padL=38, padR=14, padT=14, padB=20, plotW=W-padL-padR, plotH=H-padT-padB;
    const allH=mlPts.map(x=>x.h);
    const hMin=Math.min(...allH), hMax=Math.max(...allH);
    const xOf=h=>allH.length<=1||hMax<=hMin?(padL+plotW*0.5):(padL+plotW*(h-hMin)/Math.max(0.5,hMax-hMin));
    const yOf=v=>padT+plotH*(1-(v-tMin)/(tMax-tMin));

    const nodes=[];
    yTicks.forEach((v,idx)=>{
      const yy=yOf(v);
      const isBase=idx===0;
      nodes.push(svgEl('line',{x1:padL,x2:W-padR,y1:nf(yy),y2:nf(yy),stroke:'var(--bd)','stroke-width':isBase?1:0.7,'stroke-dasharray':isBase?null:'2 3'}));
      if(idx%yLabStep===0||idx===yTicks.length-1){
        nodes.push(svgEl('text',{x:padL-5,y:nf(yy+3),'text-anchor':'end','font-size':9.5,fill:'var(--muted)'},fmtTV(v,1)));
      }
    });
    const tickSrc=mlPts.map(x=>x.h);
    const step=Math.max(1,Math.floor((tickSrc.length-1)/5));
    const xTicks=[];
    for(let i=0;i<tickSrc.length;i+=step)xTicks.push(tickSrc[i]);
    if(xTicks[xTicks.length-1]!==tickSrc[tickSrc.length-1])xTicks.push(tickSrc[tickSrc.length-1]);
    xTicks.forEach(h=>nodes.push(svgEl('text',{x:nf(xOf(h)),y:nf(H-5),'text-anchor':'middle','font-size':9.5,fill:'var(--muted)'},fmtH(h))));

    if(mlPts.length>=2){
      nodes.push(svgEl('polyline',{fill:'none',stroke:'var(--teal)','stroke-width':2.2,points:mlPts.map(p=>`${nf(xOf(p.h))},${nf(yOf(p.ml))}`).join(' ')}));
    }
    mlPts.forEach((p,idx)=>{
      const xx=xOf(p.h);
      const isLast=idx===mlPts.length-1;
      const tip=`${fmtH(p.h)}${p.speci?' [突发报]':''} · 综合物理中心 ${fmtT(p.ml,2)}${p.t!=null?` · 实况 ${fmtT(p.t,1)}`:''}`;
      nodes.push(svgEl('circle',{cx:nf(xx),cy:nf(yOf(p.ml)),r:isLast?3.6:2.2,fill:'var(--teal)'},svgEl('title',null,tip)));
    });
    const lp=mlPts[mlPts.length-1];
    const mlLabelY=Math.max(padT+9,yOf(lp.ml)-6);
    nodes.push(svgEl('text',{x:nf(W-padR-2),y:nf(mlLabelY),'text-anchor':'end','font-size':9.5,'font-weight':750,fill:'var(--teal)'},`中心 ${fmtTV(lp.ml,2)}`));

    const legItems=[
      el('span',{class:'leg-i'},[el('i',{class:'leg-sw',style:'background:var(--teal)'}),isF?'综合物理中心（°F）':'综合物理中心（0.5°/格）'])
    ];

    return el('div',{class:'hero-curve-wrap'},[
      el('div',{class:'hero-curve-hd'},[
        el('span',{title:`盘中各报综合物理中心 μ_lock 变化曲线（${tU}）`},'盘中温度变化曲线'),
        el('div',{class:'hero-curve-leg'},legItems)
      ]),
      el('div',{class:'hero-curve-box'},[
        svgEl('svg',{class:'viz-svg',viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':'盘中综合物理中心变化曲线图'},nodes)
      ])
    ]);
  };

  const rightHero=el('div',{class:'panel'},[
    el('div',{class:'panel-hd'},[
      el('h2',{title:isV32SerialVer?'Stage-A 经 D3 细网格自校准后的权威物理分箱概率 P_seb_cal（不掺盘前预报，供早盘偏移A与 Stage-B 融合；众数桶车道与双桶兜底车道仅消费纯 P1）':'单一权威纯物理分箱概率 P_seb（不掺盘前预报，早盘偏移A 参考）'},isV32SerialVer?'P_seb_cal 物理分箱概率（D3 自校准）':'纯物理分箱概率（早盘偏移A）'),
      el('div',{style:'display:flex;gap:5px;flex-wrap:wrap'},[
        sebMean!=null?el('span',{class:'pill teal',title:sebMeanTip},`均值 ${fmtT(sebMean,2)}`):null,
        sebVar!=null?el('span',{class:`pill ${sebVb.cls}`,title:sebVarTip},`方差 ${fmtVar(sebVar,3)}${tU2} · ${sebVb.lbl}`):null,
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
    })),
    buildHeroTempCurve()
  ]);
  main.appendChild(el('div',{class:'t8-hero-grid'},[leftHero, rightHero]));

  // 2. SECTION 2 — 6-CHANNEL WATERFALL BRIDGE + PLAIN-CHINESE LIVE EVIDENCE
  const buildWaterfallSvg=()=>{
    const baseT=cfutVal!=null?cfutVal:((muLock!=null)?(muLock-chSum):0);
    const isPostPeakBase=(p0Mu!=null && cfutVal!=null && cfutVal<p0Mu-0.01);
    let cur=baseT;
    const rowsW=[{label:isPostPeakBase?'余段盘前高点':'盘前基准高点',kind:'base',s:baseT,e:baseT,v:baseT,tip:isPostPeakBase?`当前时刻起剩余时段盘前曲线最高点 ${fmtT(baseT,2)}（全天 P0 分布均值顶高 ${fmtT(p0Mu,2)}，已过盘前峰值）`:`全天 P0 分布均值顶高 ${fmtT(baseT,2)}`}];
    CH_ORDER.forEach(c=>{
      const v=chVals[c.key];
      const next=cur+v;
      rowsW.push({label:c.name,kind:'step',s:cur,e:next,v});
      cur=next;
    });
    const lockT=muLock!=null?muLock:cur;
    rowsW.push({label:hasAnyFork?'综合物理中心（维持现状）':'综合物理中心',kind:'lock',s:lockT,e:lockT,v:lockT});
    if(hasBreakFork && muBreak!=null){
      rowsW.push({label:`若破云补涨 (${(piBreak*100).toFixed(0)}%)`,kind:'brk',s:lockT,e:muBreak,v:dmuBreak});
    }
    if(hasAdvFork && muAdv!=null){
      rowsW.push({label:`若平流突破 (${(piAdv*100).toFixed(0)}%)`,kind:'adv',s:lockT,e:muAdv,v:dmuAdv});
    }
    const allX=[];
    rowsW.forEach(rw=>{allX.push(rw.s,rw.e);});
    const xMinRaw=Math.min(...allX), xMaxRaw=Math.max(...allX);
    const span=Math.max(1.2,xMaxRaw-xMinRaw);
    const xMin=xMinRaw-span*0.18, xMax=xMaxRaw+span*0.20;
    const W=920, rowH=23, padT=8, padB=22, lblW=142, padR=116, plotW=W-lblW-padR;
    const H=padT+rowsW.length*rowH+padB;
    const xOf=v=>lblW+plotW*((v-xMin)/Math.max(0.5,xMax-xMin));

    const nodes=[];
    for(let k=0;k<=4;k++){
      const tv=xMin+(xMax-xMin)*(k/4), xx=xOf(tv);
      nodes.push(svgEl('line',{x1:nf(xx),x2:nf(xx),y1:padT,y2:nf(H-padB),stroke:'var(--bd)','stroke-width':0.7,'stroke-dasharray':'2 3'}));
      nodes.push(svgEl('text',{x:nf(xx),y:nf(H-7),'text-anchor':'middle','font-size':10,fill:'var(--muted)'},fmtTV(tv,1)));
    }
    rowsW.forEach((rw,idx)=>{
      const ry=padT+idx*rowH, cy=ry+rowH*0.5;
      if(rw.kind==='lock')nodes.push(svgEl('rect',{x:4,y:nf(ry),width:W-8,height:rowH,rx:4,fill:'var(--lock)','fill-opacity':0.08}));
      else if(rw.kind==='brk')nodes.push(svgEl('rect',{x:4,y:nf(ry),width:W-8,height:rowH,rx:4,fill:'var(--brk)','fill-opacity':0.08}));
      else if(rw.kind==='adv')nodes.push(svgEl('rect',{x:4,y:nf(ry),width:W-8,height:rowH,rx:4,fill:'var(--adv)','fill-opacity':0.08}));
      else if(idx%2===1)nodes.push(svgEl('rect',{x:4,y:nf(ry),width:W-8,height:rowH,rx:4,fill:'var(--fg)','fill-opacity':0.024}));

      nodes.push(svgEl('text',{x:lblW-10,y:nf(cy+3.5),'text-anchor':'end','font-size':11,'font-weight':(rw.kind==='base'||rw.kind==='lock'||rw.kind==='brk'||rw.kind==='adv')?700:500,fill:rw.kind==='adv'?'var(--adv)':(rw.kind==='brk'?'var(--brk)':(rw.kind==='lock'?'var(--lock)':'var(--fg)'))},rw.tip?[rw.label,svgEl('title',null,rw.tip)]:rw.label));
      const x1=xOf(rw.s), x2=xOf(rw.e);
      if(rw.kind==='base'||rw.kind==='lock'){
        const col=rw.kind==='lock'?'var(--lock)':'var(--muted)';
        const baseNote=(rw.kind==='base'&&isPostPeakBase&&p0Mu!=null)?`（全天 ${fmtTV(p0Mu,2)}）`:'';
        nodes.push(svgEl('line',{x1:nf(x1),x2:nf(x1),y1:nf(ry+3),y2:nf(ry+rowH-3),stroke:col,'stroke-width':2.5}));
        nodes.push(svgEl('circle',{cx:nf(x1),cy:nf(cy),r:4,fill:col}));
        nodes.push(svgEl('text',{x:nf(x1+8),y:nf(cy+3.5),'text-anchor':'start','font-size':10.5,'font-weight':800,fill:col},rw.tip?[fmtT(rw.v,2)+baseNote,svgEl('title',null,rw.tip)]:fmtT(rw.v,2)+baseNote));
      } else if(rw.kind==='brk'||rw.kind==='adv'){
        const col=rw.kind==='adv'?'var(--adv)':'var(--brk)';
        const bx=Math.min(x1,x2), bw=Math.max(4,Math.abs(x2-x1));
        nodes.push(svgEl('rect',{x:nf(bx),y:nf(ry+5),width:nf(bw),height:rowH-10,rx:3,fill:col,'fill-opacity':0.22,stroke:col,'stroke-width':1.5,'stroke-dasharray':'4 2'}));
        nodes.push(svgEl('text',{x:nf(bx+bw+7),y:nf(cy+3.5),'text-anchor':'start','font-size':10.5,'font-weight':800,fill:col},`+${fmtAbsDV(rw.v,2)} → ${fmtT(rw.e,2)}`));
      } else {
        const isPos=rw.v>0.004, isNeg=rw.v<-0.004;
        const col=isPos?'var(--bad)':(isNeg?'var(--ok)':'var(--off)');
        if(isPos||isNeg){
          const bx=Math.min(x1,x2), bw=Math.max(3,Math.abs(x2-x1));
          nodes.push(svgEl('rect',{x:nf(bx),y:nf(ry+5),width:nf(bw),height:rowH-10,rx:3,fill:col,'fill-opacity':0.85}));
          nodes.push(svgEl('text',{x:nf(isPos?(bx+bw+6):(bx-6)),y:nf(cy+3.5),'text-anchor':isPos?'start':'end','font-size':10,'font-weight':700,fill:col},fmtDTV(rw.v,2)));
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
  const t8Ev=(sab.t8_evidence && typeof sab.t8_evidence==='object')?sab.t8_evidence:null;
  const renderT8EvChip=ev=>{
    if(!ev || typeof ev!=='object')return null;
    const uk=String(ev.unit_kind||'text'), dec=typeof ev.decimals==='number'?ev.decimals:2, lbl=String(ev.label||'');
    const txt=(uk==='abs_delta_c'&&typeof ev.val==='number')?((lbl==='温露差')?`${lbl} ${fmtAbsD(ev.val,dec)}`:`${lbl} ${fmtAbsDV(ev.val,dec)}`)
      :(uk==='delta_c'&&typeof ev.val==='number')?`${lbl} ${fmtDTV(ev.val,dec)}`
      :(uk==='delta_c_per_h'&&typeof ev.val==='number')?`${lbl} ${fmtDTV(ev.val,dec)}/h`
      :(uk==='temp_dew_c'&&typeof ev.val==='number')?`${lbl} ${fmtTV(ev.val,dec)} / ${typeof ev.val2==='number'?fmtTV(ev.val2,dec):'—'}`
      :(uk==='b0_rem'&&typeof ev.val==='number')?`${lbl} ${fmtDTV(ev.val,dec)} × 24h余窗 ${Math.round(Number(ev.val2)||0)}%`
      :(uk==='kf_bhat'&&typeof ev.val==='number')?`${lbl} ${fmtDTV(ev.val,dec)}${typeof ev.val3==='number'?` × ${(ev.val3*100).toFixed(1)}%`:''} (24h余窗 ${Math.round(Number(ev.val2)||0)}%)`
      :(uk==='cap_lock'&&typeof ev.val==='number')?`封盖低云 ${Math.round(Number(ev.val2)||0)}ft · 逆温 ${fmtDTV(ev.val,dec)}`
      :(ev.text!=null&&String(ev.text)?(lbl?`${lbl} ${ev.text}`:String(ev.text)):lbl);
    const toneCls=ev.active?({warm:'hot-warm',cool:'hot-cool',warn:'hot-warn',speci:'hot-speci'}[ev.tone]||''):(ev.tone==='dormant'?'dormant':'');
    return chip(txt,toneCls,String(ev.gate_note||''));
  };
  // Archive fallback only when old snapshots predate `t8_evidence` (never highlights zero-contribution rows).
  const legacyFallbackEv=chKey=>{
    if(chKey==='traj_base_c'){
      const t01Txt=m16.temp_01_c!=null?`${fmtTV(Number(m16.temp_01_c),m16.is_subdegree?1:0)} / ${m16.dew_01_c!=null?fmtTV(Number(m16.dew_01_c),m16.is_subdegree?1:0):'—'}`:(lastF?`${fmtTV(lastF.t??0,0)} / ${fmtTV(lastF.td??0,0)}`:'—');
      const tdev01=typeof mix.t_dev_01_c==='number'?mix.t_dev_01_c:(typeof sab.t_dev_c==='number'?sab.t_dev_c:null);
      return [chip(`${m16.is_subdegree?'高精':'实况'}温露 ${t01Txt}`,'','最新实况气温与露点'),tdev01!=null?chip(`较预期${tdev01>=0?'偏暖':'偏冷'} ${fmtAbsDV(tdev01,2)}`,'','实况相对盘前曲线温差'):null,typeof sab.rho_effective==='number'?chip(`实况留存度 ${(sab.rho_effective*100).toFixed(0)}%`,'','当前温差保留到收盘最高温的比例'):null].filter(Boolean);
    }
    if(chKey==='sw_rad_c'){
      const cbase=m16.cloud_base_ft!=null?Number(m16.cloud_base_ft):null;
      return [l2Lat&&l2Fresh?chip(`${l2Badge} ${Math.round(l2Lat.sw_wm2)}W/m²`,'','卫星实测落地阳光功率'):chip(MODE_ZH[r.mode]||'仅地面报',''),cbase!=null?chip(cbase>=20000?'晴空无低云':`低云底 ${Math.round(cbase)}ft`,'','最低有效云底高度'):null].filter(Boolean);
    }
    return [];
  };

  const t8Subs=(sab.t8_subitems && typeof sab.t8_subitems==='object')?sab.t8_subitems:null;
  const subFlat=t8Subs?CH_ORDER.flatMap(c=>Array.isArray(t8Subs[c.key])?t8Subs[c.key]:[]):[];
  const warmTot=typeof sab.t8_warm_total_c==='number'&&isFinite(sab.t8_warm_total_c)
    ?sab.t8_warm_total_c
    :(t8Subs?subFlat.reduce((s,x)=>s+((Number(x?.val)||0)>0?Number(x.val):0),0):CH_ORDER.reduce((s,c)=>s+(chVals[c.key]>0?chVals[c.key]:0),0));
  const coolTot=typeof sab.t8_cool_total_c==='number'&&isFinite(sab.t8_cool_total_c)
    ?sab.t8_cool_total_c
    :(t8Subs?subFlat.reduce((s,x)=>s+((Number(x?.val)||0)<0?Number(x.val):0),0):CH_ORDER.reduce((s,c)=>s+(chVals[c.key]<0?chVals[c.key]:0),0));
  const buildSubNodes=(chKey,chVal)=>{
    const rawArr=(t8Subs&&Array.isArray(t8Subs[chKey]))?t8Subs[chKey].filter(x=>x&&Math.abs(Number(x.val)||0)>=0.0005):[];
    if(!rawArr.length)return [el('span',{class:'muted',style:'font-size:10.5px'},'0.00°（当前无激活子项）')];
    const major=rawArr.filter(x=>Math.abs(Number(x.val))>=0.005), minor=rawArr.filter(x=>Math.abs(Number(x.val))<0.005);
    const mkTag=(x,d)=>{const sv=Number(x.val)||0; return el('span',{class:`attr-tag ${sv>0?'pos':'neg'}`,title:`${x.label}: ${fmtDT(sv,4)}`},`${x.label} ${fmtDTV(sv,d)}`);};
    if(!major.length){
      if(Math.abs(chVal)>=0.005)return minor.map(x=>mkTag(x,3));
      const mTip=minor.map(x=>`${x.label} ${fmtDT(Number(x.val)||0,4)}`).join(' · ');
      return [el('span',{class:'muted',style:'font-size:10.5px',title:mTip},`0.00°（微项合计 ${fmtDTV(chVal,3)}）`)];
    }
    const nodes=major.map(x=>mkTag(x,2));
    if(minor.length){
      const majSum=major.reduce((s,x)=>s+(Number(x.val)||0),0), minSum=minor.reduce((s,x)=>s+(Number(x.val)||0),0);
      if(Math.abs(minSum)>=0.002 || Math.abs(Math.round(majSum*100)-Math.round(chVal*100))>=1){
        if(minor.length<=2)minor.forEach(x=>nodes.push(mkTag(x,3)));
        else nodes.push(el('span',{class:`attr-tag ${minSum>0?'pos':'neg'}`,title:`${minor.length} 项微贡献合计 ${fmtDT(minSum,4)}：${minor.map(x=>`${x.label}: ${fmtDT(Number(x.val)||0,4)}`).join(' | ')}`},`其余微项 ${fmtDTV(minSum,3)}`));
      }
    }
    return nodes;
  };
  const wfEvTbl=el('table',{class:'wf-ev-table'},[
    el('thead',null,el('tr',null,[
      el('th',null,'物理通道'),
      el('th',{style:'text-align:right;padding-right:12px'},'温度贡献'),
      t8Subs?el('th',{class:'wf-sub-col',title:'彩色胶囊为各子项精确温度贡献，合计严格等于左侧通道贡献'},'子项拆解（合计 = 通道贡献）'):null,
      el('th',{class:t8Subs?'wf-raw-col':null,title:'由后端物理账本按当前激活子项动态派生的原始实况读数（彩色=正在做功，灰色=仅参考/门控休眠）'},'原始实况读数（彩色=激活驱动 · 灰=参考/休眠）')
    ])),
    el('tbody',null,CH_ORDER.map(c=>{
      const v=chVals[c.key], vCol=v>=0.05?'color:var(--bad)':(v<=-0.05?'color:var(--ok)':'color:var(--muted)');
      const subCell=t8Subs?el('td',{class:'wf-sub-col'},[el('div',{class:'wf-sub-row'},buildSubNodes(c.key,v))]):null;
      const rawChips=(t8Ev&&Array.isArray(t8Ev[c.key]))?t8Ev[c.key].map(renderT8EvChip).filter(Boolean):legacyFallbackEv(c.key);
      return el('tr',null,[el('td',{class:'wf-ch'},c.name),el('td',{class:'num',style:vCol},fmtDT(v,2)),subCell,el('td',{class:t8Subs?'wf-raw-col':null},rawChips.length?el('div',{class:'wf-ev-raw'},rawChips):el('span',{class:'muted'},'—'))]);
    }))
  ]);

  main.appendChild(el('div',{class:'panel'},[
    el('div',{class:'panel-hd'},[
      el('h2',{title:'盘前基准高点 c_fut_max + Σ6通道 = 综合物理中心 μ_lock；触发破云或平流突破时叠可选右尾补涨 Δμ_break / Δμ_adv'},hasAnyFork?'今日最高温 6 大物理拆解（盘前基准高点 + 6通道 = 综合物理中心 · 含可选三态突破）':'今日最高温 6 大物理拆解（盘前基准高点 + 6通道 = 综合物理中心）'),
      el('div',{style:'display:flex;gap:5px;flex-wrap:wrap'},[
        sebMean!=null?el('span',{class:'pill teal',title:sebMeanTip},`均值 ${fmtT(sebMean,2)}`):null,
        sebVar!=null?el('span',{class:`pill ${sebVb.cls}`,title:sebVarTip},`方差 ${fmtVar(sebVar,3)}${tU2} · ${sebVb.lbl}`):null,
        el('span',{class:'pill bad',title:`全部正向推温原子子项合计 ${fmtDT(warmTot,4)}（不因同通道内正负抵消被隐藏）；推温 + 压温 = 净贡献 ${fmtDT(chSum,4)}`},`推温 ${fmtDTV(warmTot,2)}`),
        el('span',{class:'pill ok',title:`全部负向压温原子子项合计 ${fmtDT(coolTot,4)}（不因同通道内正负抵消被隐藏）；推温 + 压温 = 净贡献 ${fmtDT(chSum,4)}`},`压温 ${fmtDTV(coolTot,2)}`),
        el('span',{class:'pill lock'},hasT8Ch?(closureErr!=null&&closureErr<0.001?`精准闭环（误差 <${isF?'0.002°F':'0.001°C'}）`:`净贡献 ${fmtDTV(chSum,2)}`):'旧快照估算')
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
    const W=920, H=330, padL=44, padR=40, upTop=18, upBot=218, loTop=240, loBot=304, plotW=W-padL-padR;
    const hMin=Math.min(...pts.map(x=>x.h)), hMax=Math.max(...pts.map(x=>x.h));
    const xOf=h=>pts.length<=1?(padL+plotW*0.5):(padL+plotW*(h-hMin)/Math.max(0.5,hMax-hMin));

    let rmaxRun=-1e9;
    const enriched=pts.map(p=>{
      const tv=typeof p.t==='number'&&isFinite(p.t)?p.t:null;
      if(tv!=null&&tv>rmaxRun)rmaxRun=tv;
      const ml=typeof p.mu_fut==='number'&&isFinite(p.mu_fut)?p.mu_fut:null;
      const mb=typeof p.mu_brk==='number'&&isFinite(p.mu_brk)?p.mu_brk:(ml!=null?ml+(Number(p.dmu_brk)||0):null);
      const ma=typeof p.mu_adv==='number'&&isFinite(p.mu_adv)?p.mu_adv:(ml!=null?ml+(Number(p.dmu_adv)||0):null);
      return {...p, rmaxRun:rmaxRun>-1e8?rmaxRun:null, ml, mb, ma, pi:Math.max(0,Math.min(0.55,Number(p.pi_brk)||0)), pa:Math.max(0,Math.min(0.55,Number(p.pi_adv)||0))};
    });
    const tVals=[]; if(p0Mu!=null)tVals.push(p0Mu);
    enriched.forEach(p=>{[p.t,p.ml,p.mb,p.ma,p.rmaxRun].forEach(v=>{if(typeof v==='number'&&isFinite(v))tVals.push(v);});});
    const tMinR=tVals.length?Math.min(...tVals):0, tMaxR=tVals.length?Math.max(...tVals):10, fromDispT=d=>isF?(d-32)*5/9:d;
    const dMinR=toDispT(tMinR), dMaxR=toDispT(tMaxR), dPad=Math.max(0.5,(dMaxR-dMinR)*0.10);
    let dMin=Math.floor((dMinR-dPad)*2)/2, dMax=Math.ceil((dMaxR+dPad)*2)/2;
    if(dMax-dMin<2.0){dMin-=0.5;dMax+=0.5;}
    const tMin=fromDispT(dMin), tMax=fromDispT(dMax), yUp=v=>upTop+(upBot-upTop)*(1-(v-tMin)/(tMax-tMin)), yLo=v=>loTop+(loBot-loTop)*(1-Math.max(0,Math.min(1,v)));
    const nodes=[], gFin=bGeom.find(g=>g&&g.finite&&g.c!=null&&g.w>0);
    const bwD=gFin?Math.max(0.5,Math.round(toDispD(gFin.w)*2)/2):(isF?2.0:1.0), edge0=gFin?Math.round(toDispT(gFin.c-0.5*gFin.w)*2)/2:0.5;
    const isEdge=d=>Math.abs((((d-edge0)%bwD)+bwD)%bwD)<1e-6, pxBkt=(upBot-upTop)*bwD/Math.max(0.5,dMax-dMin), eStride=Math.max(1,Math.ceil(13/Math.max(1,pxBkt)));
    for(let bLo=edge0+Math.floor((dMin-edge0)/bwD)*bwD;bLo<dMax-1e-6;bLo=Math.round((bLo+bwD)*2)/2){
      const bHi=Math.round((bLo+bwD)*2)/2, cLo=Math.max(dMin,bLo), cHi=Math.min(dMax,bHi), yT=yUp(fromDispT(cHi)), yB=yUp(fromDispT(cLo)), bIdx=Math.round((bLo-edge0)/bwD);
      if(((bIdx%2)+2)%2===1)nodes.push(svgEl('rect',{x:padL,y:nf(yT),width:plotW,height:nf(Math.max(0,yB-yT)),fill:'var(--teal)','fill-opacity':0.045}));
      if((yB-yT)>=10.5 && (cHi-cLo)>=bwD*0.65 && (eStride===1||((bIdx%eStride)+eStride)%eStride===0)){
        const iLo=Math.round(bLo+0.5), iHi=Math.round(bHi-0.5), bLbl=iLo===iHi?`${iLo}°`:`${iLo}-${iHi}°`;
        nodes.push(svgEl('text',{x:W-padR+5,y:nf(0.5*(yT+yB)+3),'text-anchor':'start','font-size':9,fill:'var(--muted)'},[bLbl,svgEl('title',null,`结算桶 ${bLbl}${tU}（${bLo.toFixed(1)}°–${(bHi-0.1).toFixed(1)}°）`)]));
      }
    }
    const tickStep=((dMax-dMin)*2>80)?1.0:0.5; let edgeCnt=0;
    for(let d=dMin;d<=dMax+1e-6;d=Math.round((d+0.5)*2)/2){
      const ed=isEdge(d); if(!ed && tickStep>0.5 && Math.abs((d*2)%2)>1e-6)continue;
      const yy=yUp(fromDispT(d));
      nodes.push(svgEl('line',{x1:padL,x2:W-padR,y1:nf(yy),y2:nf(yy),stroke:ed?'var(--teal)':'var(--bd)','stroke-width':ed?1.05:0.55,'stroke-opacity':ed?0.48:0.6,'stroke-dasharray':ed?'4 2.5':'1.5 3'}));
      if(ed){
        nodes.push(svgEl('line',{x1:padL-3,x2:padL,y1:nf(yy),y2:nf(yy),stroke:'var(--teal)','stroke-width':1.4}));
        if(edgeCnt%eStride===0)nodes.push(svgEl('text',{x:padL-6,y:nf(yy+3.2),'text-anchor':'end','font-size':9.5,'font-weight':650,fill:'var(--teal)'},`${d.toFixed(1)}°`));
        edgeCnt++;
      }else if(pxBkt>=28){nodes.push(svgEl('text',{x:padL-6,y:nf(yy+3),'text-anchor':'end','font-size':8.5,fill:'var(--muted)'},`${d.toFixed(1)}°`));}
    }
    [0,0.5,1].forEach((v,k)=>{const yy=yLo(v); nodes.push(svgEl('line',{x1:padL,x2:W-padR,y1:nf(yy),y2:nf(yy),stroke:'var(--bd)','stroke-width':k===0?1:0.7,'stroke-dasharray':k===0?null:'2 3'}),svgEl('text',{x:padL-6,y:nf(yy+3.5),'text-anchor':'end','font-size':9.5,fill:'var(--muted)'},`${Math.round(v*100)}%`));});
    const step=Math.max(1,Math.floor((enriched.length-1)/7)), xTicks=[];
    for(let i=0;i<enriched.length;i+=step)xTicks.push(enriched[i].h);
    if(xTicks[xTicks.length-1]!==enriched[enriched.length-1].h)xTicks.push(enriched[enriched.length-1].h);
    xTicks.forEach(h=>nodes.push(svgEl('text',{x:nf(xOf(h)),y:nf(H-6),'text-anchor':'middle','font-size':10,fill:'var(--muted)'},fmtH(h))));
    enriched.filter(p=>p.speci).forEach(p=>{const xx=xOf(p.h); nodes.push(svgEl('line',{x1:nf(xx),x2:nf(xx),y1:upTop-2,y2:loBot,stroke:'var(--speci)','stroke-width':1.1,'stroke-dasharray':'3 2','stroke-opacity':0.75}),svgEl('text',{x:nf(xx),y:11,'text-anchor':'middle','font-size':9,'font-weight':750,fill:'var(--speci)'},'突发报'));});
    if(p0Mu!=null){const y0=yUp(p0Mu); nodes.push(svgEl('line',{x1:padL,x2:W-padR,y1:nf(y0),y2:nf(y0),stroke:'var(--muted)','stroke-width':1,'stroke-dasharray':'5 3','stroke-opacity':0.75}),svgEl('text',{x:W-padR-2,y:nf(Math.max(upTop+10,y0-3)),'text-anchor':'end','font-size':9.5,fill:'var(--muted)'},`盘前预报 ${fmtTV(p0Mu,1)}`));}
    for(let i=0;i<enriched.length-1;i++){
      const a=enriched[i], b=enriched[i+1];
      if(a.ml!=null&&a.mb!=null&&b.ml!=null&&b.mb!=null&&(a.mb-a.ml>0.005||b.mb-b.ml>0.005))nodes.push(svgEl('polygon',{points:`${nf(xOf(a.h))},${nf(yUp(a.mb))} ${nf(xOf(b.h))},${nf(yUp(b.mb))} ${nf(xOf(b.h))},${nf(yUp(b.ml))} ${nf(xOf(a.h))},${nf(yUp(a.ml))}`,fill:'var(--brk)','fill-opacity':nf(Math.min(0.55,0.08+0.48*Math.min(1,0.5*(a.pi+b.pi)/0.35)),2)}));
      if(a.ml!=null&&a.ma!=null&&b.ml!=null&&b.ma!=null&&(a.ma-a.ml>0.005||b.ma-b.ml>0.005))nodes.push(svgEl('polygon',{points:`${nf(xOf(a.h))},${nf(yUp(a.ma))} ${nf(xOf(b.h))},${nf(yUp(b.ma))} ${nf(xOf(b.h))},${nf(yUp(b.ml))} ${nf(xOf(a.h))},${nf(yUp(a.ml))}`,fill:'var(--adv)','fill-opacity':nf(Math.min(0.45,0.07+0.38*Math.min(1,0.5*(a.pa+b.pa)/0.35)),2)}));
    }
    if(enriched.length===1 && enriched[0].ml!=null){
      const p=enriched[0], xx=xOf(p.h);
      if(p.mb!=null && p.mb>p.ml+0.005)nodes.push(svgEl('line',{x1:nf(xx),x2:nf(xx),y1:nf(yUp(p.mb)),y2:nf(yUp(p.ml)),stroke:'var(--brk)','stroke-width':8,'stroke-opacity':0.35,'stroke-linecap':'round'}));
      if(p.ma!=null && p.ma>p.ml+0.005)nodes.push(svgEl('line',{x1:nf(xx+5),x2:nf(xx+5),y1:nf(yUp(p.ma)),y2:nf(yUp(p.ml)),stroke:'var(--adv)','stroke-width':6,'stroke-opacity':0.35,'stroke-linecap':'round'}));
    }
    const rPts=enriched.filter(p=>p.rmaxRun!=null);
    if(rPts.length>=2){const stepD=[]; rPts.forEach((p,i)=>{const xx=xOf(p.h), yy=yUp(p.rmaxRun); stepD.push(i===0?`M${nf(xx)},${nf(yy)}`:`H${nf(xx)} V${nf(yy)}`);}); nodes.push(svgEl('path',{d:stepD.join(' '),fill:'none',stroke:'var(--bad)','stroke-width':1.4,'stroke-opacity':0.75,'stroke-dasharray':'3 2'}));}

    const mlPts=enriched.filter(p=>p.ml!=null);
    if(mlPts.length>=2)nodes.push(svgEl('polyline',{fill:'none',stroke:'var(--teal)','stroke-width':2.3,points:mlPts.map(p=>`${nf(xOf(p.h))},${nf(yUp(p.ml))}`).join(' ')}));
    const mbPts=enriched.filter(p=>p.mb!=null&&p.ml!=null&&p.mb>p.ml+0.005);
    if(mbPts.length>=2)nodes.push(svgEl('polyline',{fill:'none',stroke:'var(--brk)','stroke-width':1.9,'stroke-dasharray':'5 3',points:mbPts.map(p=>`${nf(xOf(p.h))},${nf(yUp(p.mb))}`).join(' ')}));
    const maPts=enriched.filter(p=>p.ma!=null&&p.ml!=null&&p.ma>p.ml+0.005);
    if(maPts.length>=2)nodes.push(svgEl('polyline',{fill:'none',stroke:'var(--adv)','stroke-width':1.8,'stroke-dasharray':'3 2',points:maPts.map(p=>`${nf(xOf(p.h))},${nf(yUp(p.ma))}`).join(' ')}));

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
      nodes.push(svgEl('text',{x:nf(W-padR-2),y:nf(Math.max(upTop+10,yUp(lp.ml)-5)),'text-anchor':'end','font-size':10,'font-weight':750,fill:'var(--teal)'},`综合中心 ${fmtTV(lp.ml,2)}`));
    }

    const bw=Math.max(5,Math.min(18,plotW/Math.max(enriched.length,4)*0.45));
    enriched.forEach(p=>{
      const xx=xOf(p.h), yy=yLo(p.pi), bh=Math.max(0,loBot-yy);
      if(bh>0.5)nodes.push(svgEl('rect',{x:nf(xx-bw/2),y:nf(yy),width:nf(bw),height:nf(bh),rx:2,fill:'var(--brk)','fill-opacity':0.75}));
      if(p.pa>0.005){
        const yyA=yLo(Math.min(1,p.pi+p.pa)), bhA=Math.max(0,yy-yyA);
        if(bhA>0.5)nodes.push(svgEl('rect',{x:nf(xx-bw/2),y:nf(yyA),width:nf(bw),height:nf(bhA),rx:2,fill:'var(--adv)','fill-opacity':0.75}));
      }
    });
    const rhoPts=enriched.filter(p=>typeof p.rho_eff==='number'&&isFinite(p.rho_eff));
    if(rhoPts.length>=2)nodes.push(svgEl('polyline',{fill:'none',stroke:'var(--lock)','stroke-width':2,points:rhoPts.map(p=>`${nf(xOf(p.h))},${nf(yLo(p.rho_eff))}`).join(' ')}));
    if(rhoPts.length){
      const lr=rhoPts[rhoPts.length-1];
      nodes.push(svgEl('circle',{cx:nf(xOf(lr.h)),cy:nf(yLo(lr.rho_eff)),r:3,fill:'var(--lock)'}));
      nodes.push(svgEl('text',{x:nf(W-padR-2),y:nf(loTop+10),'text-anchor':'end','font-size':9.5,'font-weight':700,fill:'var(--lock)'},`留存度 ${Math.round(lr.rho_eff*100)}% · 破云 ${(piBreak*100).toFixed(1)}% · 平流 ${(piAdv*100).toFixed(1)}%`));
    }
    return svgEl('svg',{class:'viz-svg',viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':'全天升温与三态突破走廊'},nodes);
  };

  const corrSvg=buildCorridorSvg();
  if(corrSvg){
    main.appendChild(el('div',{class:'panel'},[
      el('div',{class:'panel-hd'},[
        el('h2',null,'全天升温与三态突破走廊'),
        el('div',{class:'viz-leg'},[
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw dash',style:'color:var(--teal)'}),'结算界限(0.5°格)']),
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw',style:'background:var(--lock)'}),'实况气温 / 实况留存度']),
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw dash',style:'color:var(--bad)'}),'已出最高温（保底）']),
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw',style:'background:var(--teal)'}),'综合物理中心']),
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw dash',style:'color:var(--brk)'}),'破云补涨带']),
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw dash',style:'color:var(--adv)'}),'平流突破带']),
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw box',style:'background:var(--brk)'}),'破云率柱']),
          el('span',{class:'leg-i'},[el('span',{class:'leg-sw box',style:'background:var(--adv)'}),'平流率柱'])
        ])
      ]),
      corrSvg
    ]));
  }

  // 4. SECTION 4 — PLAIN-CHINESE TIMELINE TABLE (8 Pure-Physical Columns)
  const orderedRows=state.sortNewestFirst?[...rows].reverse():rows;
  const maxObsT=tl.length?Math.max(...tl.map(x=>typeof x.t==='number'?x.t:-999)):null;
  const tlTbl=el('table',{class:'tl'},[
    el('thead',null,el('tr',null,[
      el('th',{class:'l c-fit'},'时刻'),
      el('th',{class:'l c-fit'},'实况温/露 · 较预期'),
      el('th',{class:'l c-fit'},'报文异动信号'),
      el('th',{class:'l c-fit tl-mu-col',title:'综合物理中心（维持现状核心峰值 μ_lock = 盘前基准 + 总增量）及较上一报的冷暖变化（▲升温偏暖 / ▼降温偏冷）'},'物理中心 · 较上报文'),
      el('th',{class:'l c-fit',title:'上行（橙）：低云破云补涨概率（0%–55%）及破云目标温度；下行（紫）：暖平流突破概率（0%–55%）及平流目标温度'},el('span',{class:'tl-brk-hd'},[
        el('span',{class:'tl-brk-hd-row'},[el('span',{class:'tl-hd-dot brk'}),'破云概率 · 目标']),
        el('span',{class:'tl-brk-hd-row'},[el('span',{class:'tl-hd-dot adv'}),'平流概率 · 目标'])
      ])),
      el('th',{class:'l c-grow',title:'盘前基准高点 c_fut_max（当前时刻及之后的盘前预报曲线最高点）+ 温度总增量 ΔT = 物理中心；右侧为 6 个正交通道全部非零分项（|Δ|≥0.005°），分项之和严格等于总增量（差 ±0.01° 仅来自两位小数舍入）'},'盘前基准 · 温度总增量（6 通道拆解）'),
      el('th',{class:'c-fit'},'留存度 · 白天进度'),
      el('th',{class:'c-fit'},'封顶概率 · 物理预期')
    ])),
    el('tbody',null,orderedRows.map(row=>{
      const tlIdx=tl.indexOf(row);
      const prevRow=tlIdx>0?tl[tlIdx-1]:null;
      const isPk=maxObsT!=null&&typeof row.t==='number'&&row.t>=maxObsT-1e-6;
      const isHalf=Math.abs((row.h-Math.floor(row.h))-0.5)<0.12;
      const tDisp=row.t01!=null?fmtTV(row.t01,1):fmtTV(row.t??0,0);
      const tdDisp=row.td01!=null?fmtTV(row.td01,1):fmtTV(row.td??0,0);
      const devV=row.t_dev01!=null?row.t_dev01:row.t_dev;

      const sigs=[];
      if(typeof row.dp_syn==='number'&&Math.abs(row.dp_syn)>=0.35){
        sigs.push(chip(`${row.dp_syn<0?'气压降':'气压升'} ${Math.abs(row.dp_syn).toFixed(2)}`,row.dp_syn<0?'hot-warm':'hot-cool','扣潮汐变压 dP_syn (hPa/h)'));
      }
      if(typeof row.gust==='number'&&row.gust>=2.5)sigs.push(chip(`阵风 +${row.gust.toFixed(1)}`,'hot-warn','阵风超额 (m/s)'));
      if(typeof row.cig_ft==='number'&&row.cig_ft<=2500)sigs.push(chip(`低云底 ${Math.round(row.cig_ft)}ft`,'hot-warn','云底高度'));
      if(typeof row.vis_m==='number'&&row.vis_m<5000)sigs.push(chip(`低能见度 ${(row.vis_m/1000).toFixed(1)}k`,'hot-cool','实况水平能见度 < 5 km（雾/霾遮蔽）'));
      else if(typeof row.vis_m==='number'){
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
      const paR=Math.max(0,Math.min(0.55,Number(row.pi_adv)||0));
      const dmuAdvR=Math.max(0,Number(row.dmu_adv)||0);
      const maR=typeof row.mu_adv==='number'?row.mu_adv:((typeof row.mu_fut==='number'?row.mu_fut:0)+dmuAdvR);
      const muDiff=(typeof row.mu_fut==='number'&&prevRow&&typeof prevRow.mu_fut==='number')?(row.mu_fut-prevRow.mu_fut):null;
      const muChgNode=(()=>{
        if(muDiff==null)return el('span',{class:'muted',style:'font-size:10px'},'首报');
        if(muDiff>=0.015)return el('span',{class:'tl-mu-chg warm',title:`较上一报 ${fmtH(prevRow.h)} (${fmtT(prevRow.mu_fut,2)}) 升温偏暖 ${fmtDT(muDiff,2)}`},`▲ ${fmtDTV(muDiff,2)}`);
        if(muDiff<=-0.015)return el('span',{class:'tl-mu-chg cool',title:`较上一报 ${fmtH(prevRow.h)} (${fmtT(prevRow.mu_fut,2)}) 降温偏冷 ${fmtDT(muDiff,2)}`},`▼ ${fmtDTV(muDiff,2)}`);
        return el('span',{class:'tl-mu-chg flat',title:`较上一报 ${fmtH(prevRow.h)} (${fmtT(prevRow.mu_fut,2)}) 基本持平`},'→ 0.00°');
      })();

      const chList=typeof row.ch_sw==='number'
        ?CH_ORDER.map(c=>({short:c.short,v:Number(row[c.tl])||0}))
        :(typeof row.f_rad==='number'?[{short:'日照',v:row.f_rad},{short:'风场',v:row.f_wind||0},{short:'高空',v:row.f_ua||0}]:[]);
      const nonzeroChs=chList.filter(x=>Math.abs(x.v)>=0.005).sort((a,b)=>Math.abs(b.v)-Math.abs(a.v));
      const fEnt=typeof row.f_ent==='number'?row.f_ent:null;
      const fPrs=typeof row.f_prs==='number'?row.f_prs:null;
      const extraTip=[fEnt!=null?`混合/能见度 ${fmtDTV(fEnt,2)}`:'',fPrs!=null?`气压 ${fmtDTV(fPrs,2)}`:''].filter(Boolean).join(' · ');
      const totDelta=typeof row.ch_sw==='number'
        ?chList.reduce((acc,x)=>acc+x.v,0)
        :(typeof row.mu_fut==='number'&&typeof row.cfut==='number'?(row.mu_fut-row.cfut):null);
      const rowCfut=(typeof row.cfut==='number'&&isFinite(row.cfut))
        ?row.cfut
        :((typeof row.mu_fut==='number'&&totDelta!=null)?(row.mu_fut-totDelta):cfutVal);
      const baseTip=rowCfut!=null?`盘前基准高点 ${fmtT(rowCfut,2)} + 总增量 ${totDelta!=null?fmtDT(totDelta,2):'—'} = 物理中心 ${typeof row.mu_fut==='number'?fmtT(row.mu_fut,2):'—'}`:'';
      const chTip=[baseTip,chList.map(x=>`${x.short} ${fmtDTV(x.v,2)}`).join(' · '),extraTip].filter(Boolean).join(' | ');
      const attrNodes=nonzeroChs.map(x=>el('span',{class:'attr-tag plain'},`${x.short} ${fmtDTV(x.v,2)}`));

      return el('tr',{class:row.speci?'is-speci':''},[
        el('td',{class:'l c-fit',style:'font-weight:700'},[
          fmtH(row.h),
          row.speci?el('span',{class:'pill speci',style:'margin-left:4px;padding:0 5px;font-size:9.5px',title:'SPECI 特殊天气报'},'突发报'):(isHalf?el('span',{class:'muted',style:'margin-left:3px;font-size:10px'},'半点'):null)
        ]),
        el('td',{class:'l c-fit'},[
          isPk?el('strong',{style:'color:var(--bad);background:var(--bad-bg);padding:1px 4px;border-radius:4px'},tDisp):el('strong',null,tDisp),
          el('span',{class:'muted'},` / ${tdDisp}`),
          devV!=null?el('span',{class:'muted',style:'margin-left:4px'},`(${fmtDTV(devV,1)})`):null
        ]),
        el('td',{class:'l c-fit'},sigs.length?el('div',{class:'ev-chips'},sigs):el('span',{class:'muted'},'—')),
        el('td',{class:'l c-fit tl-mu-col'},typeof row.mu_fut==='number'?el('span',{class:'tl-mu-wrap'},[
          el('strong',{class:'tl-mu-val',title:`综合物理中心 μ_lock = ${fmtT(row.mu_fut,2)}`},fmtTV(row.mu_fut,2)),
          muChgNode
        ]):el('span',{class:'muted'},'—')),
        el('td',{class:'l c-fit'},typeof row.mu_fut==='number'?el('div',{class:'tl-brk-stack'},[
          el('span',{class:'mini-pi',title:`破云概率 ${(piR*100).toFixed(1)}%${(dmuR>0.005||piR>0.005)?`，破云目标 ${fmtT(mbR,2)}（+${fmtAbsD(dmuR,2)}）`:'（无破云分叉）'}`},[
            el('span',{class:'tl-hd-dot brk'}),
            el('span',{class:'mini-pi-tr'},[el('span',{class:'mini-pi-fl',style:`width:${Math.min(100,(piR/0.55)*100).toFixed(0)}%`})]),
            el('span',{class:'muted',style:`min-width:26px;${piR>0.05?'color:var(--fg);font-weight:650':''}`},`${(piR*100).toFixed(0)}%`),
            (dmuR>0.005||piR>0.005)?el('span',{class:'muted',style:piR>0.05?'color:var(--fg);font-weight:600':undefined},`→ ${fmtTV(mbR,1)}`):null
          ]),
          el('span',{class:'mini-pi',title:`平流突破概率 ${(paR*100).toFixed(1)}%${(dmuAdvR>0.005||paR>0.005)?`，平流目标 ${fmtT(maR,2)}（+${fmtAbsD(dmuAdvR,2)}）`:'（无平流分叉）'}`},[
            el('span',{class:'tl-hd-dot adv'}),
            el('span',{class:'mini-pi-tr'},[el('span',{class:'mini-pi-fl adv',style:`width:${Math.min(100,(paR/0.55)*100).toFixed(0)}%`})]),
            el('span',{class:'muted',style:`min-width:26px;${paR>0.05?'color:var(--fg);font-weight:650':''}`},`${(paR*100).toFixed(0)}%`),
            (dmuAdvR>0.005||paR>0.005)?el('span',{class:'muted',style:paR>0.05?'color:var(--fg);font-weight:600':undefined},`→ ${fmtTV(maR,1)}`):null
          ])
        ]):el('span',{class:'muted'},'—')),
        el('td',{class:'l c-grow',title:chTip||'无总增量数据'},totDelta!=null?el('span',{class:'attr-mini'},[
          rowCfut!=null?el('span',{class:'attr-base',title:`盘前基准高点 c_fut_max = ${fmtT(rowCfut,2)}（${fmtH(row.h)} 及之后盘前曲线最高点）`},`基准 ${fmtTV(rowCfut,2)}`):null,
          el('span',{class:`attr-tot ${totDelta>=0.04?'pos':(totDelta<=-0.04?'neg':'')}`},fmtDTV(totDelta,2)),
          ...(attrNodes.length?[el('span',{class:'attr-eq'},'='),...attrNodes]:[el('span',{class:'muted',style:'font-size:10.5px'},'均衡')])
        ]):el('span',{class:'muted'},'—')),
        el('td',{class:'c-fit',title:(typeof row.g_m4==='number'&&row.g_m4>0.05)?`M4 晴空收敛动态阻尼生效：ρ_0 ${typeof row.rho_0==='number'?(row.rho_0*100).toFixed(0):'—'}% → ρ_eff ${(row.rho_eff*100).toFixed(0)}%（g_m4=${(row.g_m4*100).toFixed(0)}%，κ=${typeof row.m4_kap==='number'?row.m4_kap.toFixed(2):'0.45'}）`:undefined},typeof row.rho_eff==='number'?`${(row.rho_eff*100).toFixed(0)}%${(typeof row.g_m4==='number'&&row.g_m4>0.05)?'↓':''} · ${Math.round((row.tau||0)*100)}%`:'—'),
        el('td',{class:'c-fit'},`${typeof row.p_lock==='number'?Math.round(row.p_lock*100)+'%':'—'} · ${typeof row.timp==='number'?fmtTV(row.timp,2):'—'}`)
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

  // Sync latest SEB-BSM hero temperature into top nav bar button so it matches the live panel
  if(typeof document!=='undefined' && typeof document.querySelectorAll==='function' && typeof heroTempC==='number' && isFinite(heroTempC)){
    const curNavDay=(typeof SD!=='undefined' && SD && SD.dayTab) ? SD.dayTab : '';
    const thisDay=evDate || r.day || '';
    if(!curNavDay || !thisDay || curNavDay===thisDay){
      document.querySelectorAll('button[data-sd-part=".sd-box-h|SEB-BSM 盘中物理状态机"]').forEach(b=>{
        b.textContent=`pseb（${fmtT(heroTempC,2)}）`;
        b.title=`pseb · ${thisDay||'当日'} 综合物理中心 ${fmtT(heroTempC,2)}${timpVal!=null?` · 物理预期 ${fmtT(timpVal,2)}`:''}`;
      });
    }
  }

  // Sync Stage-B pooling info into sibling P1 slot ONLY if server did not already render it
  if(sab && typeof document!=='undefined' && typeof document.querySelector==='function'){
    const dayKey=evDate || r.day || '';
    const slot=dayKey ? document.querySelector(`.sd-p1-stageb-prot[data-p1-day="${dayKey}"]`) : null;
    if(slot && slot.getAttribute('data-has-server')!=='1'){
      const bits=[];
      if(wSeb!=null)bits.push(`<span title="${isV32SerialVer?'Stage-B 串行 PCHIP 对数更新权重 w_seb':'S3 纯信息论融合权重 w_seb'}">实况权重 <b>${Math.round(wSeb*100)}%</b></span>`);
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
  yesterdaySnapshot: null,
  yesterdayFetchedAt: 0,
  yesterdayInflight: null,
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
    yesterdayUrl: isLocal ? "http://127.0.0.1:8791/seb_bsm_yesterday.json" : "./seb_bsm_yesterday.json",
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
async function _fetchYesterdaySnapshot(force){
  if(!force && _state.yesterdaySnapshot && (Date.now() - _state.yesterdayFetchedAt) < 60000) return _state.yesterdaySnapshot;
  if(_state.yesterdayInflight) return _state.yesterdayInflight;
  const { yesterdayUrl } = _urls();
  _state.yesterdayInflight = fetch(`${yesterdayUrl}?t=${Date.now()}`, { cache: "no-store" })
    .then(r => { if(!r.ok) return null; return r.json(); })
    .then(doc => {
      if(doc && doc.schema === "seb_bsm_board_v2"){ _state.yesterdaySnapshot = doc; _state.yesterdayFetchedAt = Date.now(); }
      return _state.yesterdaySnapshot;
    })
    .catch(() => _state.yesterdaySnapshot)
    .finally(() => { _state.yesterdayInflight = null; });
  return _state.yesterdayInflight;
}
function _pickSnapshotForDay(station, evDate, isYesterday){
  const liveRec = _state.snapshot && _state.snapshot.stations && _state.snapshot.stations[station];
  if(liveRec && (!evDate || liveRec.day === evDate)){
    return { snap: _state.snapshot, isArchive: false };
  }
  const yRec = _state.yesterdaySnapshot && _state.yesterdaySnapshot.stations && _state.yesterdaySnapshot.stations[station];
  if(yRec && (!evDate || yRec.day === evDate)){
    return { snap: _state.yesterdaySnapshot, isArchive: true };
  }
  return { snap: isYesterday ? (_state.yesterdaySnapshot || _state.snapshot) : _state.snapshot, isArchive: Boolean(isYesterday) };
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

let _themeObserverStarted = false;
function _readHostTheme(){
  const rootEl = (typeof document !== "undefined") ? document.documentElement : null;
  const t = rootEl && rootEl.dataset ? rootEl.dataset.theme : "";
  if(t === "dark" || t === "light") return t;
  try { return (typeof window !== "undefined" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light"; } catch(_e) { return "light"; }
}
function _syncSebTheme(hostEl){
  const t = _readHostTheme();
  if(hostEl && hostEl.setAttribute) hostEl.setAttribute("data-theme", t);
  if(!_themeObserverStarted && typeof MutationObserver === "function" && typeof document !== "undefined" && document.documentElement){
    _themeObserverStarted = true;
    new MutationObserver(() => {
      const nt = _readHostTheme();
      if(typeof document.querySelectorAll === "function") document.querySelectorAll(".sd-seb-native-host").forEach(h => h.setAttribute("data-theme", nt));
    }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }
}

window.sdMountSebNative = function(hostEl, station, evDate){
  if(!hostEl || !station || !/^[A-Z]{4}$/.test(station)) return;
  _syncSebTheme(hostEl);
  _state.boardUrl = _urls().boardUrl;
  const isYesterday = Boolean(hostEl.dataset && hostEl.dataset.sebRole === "yesterday");
  let root = hostEl.shadowRoot;
  if(!root){
    root = hostEl.attachShadow({ mode: "open" });
    const style = document.createElement("style");
    style.textContent = SEB_NATIVE_CSS;
    const main = document.createElement("div");
    main.className = "seb-root";
    main.textContent = isYesterday ? "正在读取昨日 SEB-BSM 归档快照…" : "正在读取 SEB-BSM 快照…";
    root.appendChild(style); root.appendChild(main);
  }
  const main = root.querySelector(".seb-root");
  if(!main) return;
  const rerender = () => {
    if(!hostEl.isConnected) return;
    const picked = _pickSnapshotForDay(station, evDate, isYesterday);
    if(!picked.snap){
      if(isYesterday){
        main.textContent = `昨日（${evDate || "该日"}）尚未留存盘中状态机归档（后续跨日将自动保留；下方 P1 卡片仍完整保留昨日 P_seb 物理核心指标与分桶分布）。`;
      } else {
        main.textContent = "SEB-BSM 快照暂不可读，等待刷新。";
      }
      return;
    }
    draw(main, picked.snap, station, evDate, _state, rerender, () => _manualRefresh(station, rerender), picked.isArchive);
  };
  if(isYesterday ? (_state.yesterdaySnapshot || _state.snapshot) : _state.snapshot) rerender();
  const tasks = isYesterday ? [_fetchYesterdaySnapshot(false), _fetchSnapshot(false)] : [_fetchSnapshot(false)];
  Promise.allSettled(tasks).then(() => {
    rerender();
    if(typeof window.__boardRestoreAnchor === "function") requestAnimationFrame(() => window.__boardRestoreAnchor());
  });
};
})();
