import json
import os
import plistlib
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from scripts import live_control_server
from scripts import seb_bsm_board as board


def test_receipt_lookup_checks_identity_on_both_sides_of_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(board, "EVIDENCE", tmp_path)
    rows = []
    expected = {}
    for i, offset in enumerate((-3, 0, 2)):
        key = f"p1_mos_{i:032x}"
        path = tmp_path / f"{i:064x}.json"
        path.write_text(json.dumps({"checkpoint_id": key}, separators=(",", ":")))
        os.utime(path, (1000 + offset, 1000 + offset))
        stamp = datetime.fromtimestamp(1000, timezone.utc).isoformat()
        rows.append(dict(checkpoint_id=key, decision_at_utc=stamp, created_at=stamp))
        expected[key] = path
    rows.append({**rows[0], "checkpoint_id": "p1_mos_dead"})
    for sequence in (rows, list(reversed(rows)), rows[:0], rows):
        assert board.receipt_candidates(sequence) == {
            r["checkpoint_id"]: expected[r["checkpoint_id"]]
            for r in sequence
            if r["checkpoint_id"] in expected
        }


def test_seb_bsm_board_event_driven_refresh_and_manual_refresh_wiring():
    root = Path(__file__).resolve().parents[1]
    html = (root / "scripts/seb_bsm_assets/board.html").read_text(encoding="utf-8")
    assert "自动刷新：有更新即刷" in html
    assert "/api/seb-bsm-check" in html
    assert "/api/seb-bsm-refresh" in html
    assert "pollForUpdates" in html
    assert "setInterval(()=>refresh(false),300000)" not in html

    plist = plistlib.loads((root / "launchd/com.weather.seb_bsm_board.plist").read_bytes())
    assert int(plist["StartInterval"]) == 300


def test_live_control_seb_bsm_check_and_refresh_forward_station(monkeypatch):
    captured = {}

    def fake_check(*, station=None):
        captured["check_station"] = station
        return {
            "ok": True,
            "station": station,
            "latest_checkpoint": "p1_mos_new",
            "board_checkpoint": "p1_mos_old",
            "board_updated": "2026-12-06T02:45:00.000Z",
            "needs_rebuild": True,
        }

    def fake_build(*, only_station=None, force=False, l2_join_timeout_seconds=25.0):
        captured["only_station"] = only_station
        captured["force"] = force
        captured["l2_join_timeout_seconds"] = l2_join_timeout_seconds
        return {"schema": board.SCHEMA, "updated": "2026-12-06T02:45:00.000Z", "stations": {"ZUUU": {"status": "ready"}}}

    monkeypatch.setattr(board, "check_updates", fake_check)
    monkeypatch.setattr(board, "build", fake_build)
    chk = live_control_server.check_seb_bsm_updates(station="ZUUU")
    assert chk["ok"] is True and chk["needs_rebuild"] is True
    res = live_control_server.refresh_seb_bsm_board(station="ZUUU", force=True)
    assert res["ok"] is True
    assert res["station"] == "ZUUU"
    assert res["updated"] == "2026-12-06T02:45:00.000Z"
    assert captured == {
        "check_station": "ZUUU",
        "only_station": "ZUUU",
        "force": True,
        "l2_join_timeout_seconds": 0.0,
    }


def test_seb_bsm_board_slim_climate_fold_preserves_monthly_context():
    root = Path(__file__).resolve().parents[1]
    html = (root / "scripts/seb_bsm_assets/board.html").read_text(encoding="utf-8")
    assert "clim-bar" in html
    assert "层级先验收缩 · 零单站特权" in html
    assert "10年日高P50" in html
    assert "10年晴空Kt" in html
    assert "10年土湿" in html
    assert "当月向岸保温" in html
    assert "当月海/湖风冷" in html


def test_t8_channel_indices_exact_disjoint_partition_of_27_phi():
    all_idx = [i for idxs in board.T8_CHANNEL_INDICES.values() for i in idxs]
    live_slots = sorted(set(range(29)) - set(board.seb_p1.V19_RETIRED_MEAN_SLOTS))
    assert len(all_idx) == len(set(all_idx)) == len(live_slots) == 21
    assert sorted(all_idx) == live_slots
    assert set(board.T8_CHANNEL_INDICES.keys()) == {
        "sw_rad_c",
        "le_wet_c",
        "entrain_break_c",
        "adv_press_c",
        "nowcast_trend_c",
        "traj_base_c",
    }


def test_seb_bsm_board_and_native_js_t8_native_architecture_and_zero_legacy_clutter():
    root = Path(__file__).resolve().parents[1]
    html = (root / "scripts/seb_bsm_assets/board.html").read_text(encoding="utf-8")
    native_js = (root / "scripts/dashboard_assets/app_08_seb_bsm_native.js").read_text(encoding="utf-8")
    cfg = json.loads((root / "config/trading/seb_bayes_p1_v1.json").read_text(encoding="utf-8"))

    from bayes_basket_target import seb_bayes_p1 as _seb_p1

    assert board.ENGINE_VERSION in _seb_p1.SUPPORTED_POSTERIOR_VERSIONS
    assert board.ENGINE_VERSION == cfg["posterior_version"]

    # Concise native layout without legacy 2,309-line bloat
    assert len(html.splitlines()) < 1350
    assert len(native_js.splitlines()) < 1450

    for src in (html, native_js):
        assert "t8-telemetry" in src
        assert "一句话盘中研判" in src
        assert "层级先验收缩 · 零单站特权" in src
        assert "📖 底层公式速查" in src
        assert "盘中三态温度研判" in src
        assert "t8-fork-svg" in src
        assert "综合物理中心" in src
        assert "若破云补涨" in src
        assert "若平流突破" in src
        assert "破云概率（0%–55% 上限）" in src
        assert "平流突破概率（0%–55% 上限）" in src
        assert "当前无低云破云或平流突破 · 单一剧本" in src
        assert "今日最高温 6 大物理拆解（盘前基准高点 + 6通道 = 综合物理中心）" in src
        assert "精准闭环（误差 <" in src
        assert "不散云" not in src
        assert "破云晴空预期" not in src
        assert "盘中双态温度研判" not in src
        assert "气压变化与风平流" not in src
        assert "机场趋势与雷暴预警" not in src
        assert "风场与高空平流" in src
        assert "对流冷池与雨后反弹" in src
        assert "全天升温与三态突破走廊" in src
        assert "盘中逐报状态机时间轴" in src
        assert "保底桶" in src
        assert "头号桶" in src
        assert "封顶概率" in src
        assert "实况留存度" in src
        assert "综合物理中心 μ_lock（维持现状核心峰值" in src
        assert "物理均温" not in src

        # Legacy G1-G11, R1-R16, and bloated 6-card prose layout completely removed
        for forbidden in (
            "G1–G11",
            "R1–R16",
            "G_META",
            "R_META",
            "gates-grid",
            "regimes-grid",
            "gate1_advective_ignition",
            "R1_COLD_POOL_LOCK",
            "card-factor",
            "记忆门 α / 冲击",
            "持久度变速箱",
        ):
            assert forbidden not in src, f"Legacy token {forbidden!r} must be removed"

    # Separation: board.html includes Stage-B S3 fusion + P1/P_exec; native JS stays strictly pure-physical P_seb
    assert "盘前预报 × 盘中实况 极简融合" in html
    assert "正式融合 P1" in html
    assert "保守交易概率" in html
    assert "盘前预报 × 盘中实况 极简融合" not in native_js
    assert "正式融合 P1" not in native_js
    assert "保守交易概率" not in native_js

    # Validate board.html inline JS syntax via Node
    node = shutil.which("node")
    if node is not None:
        check = subprocess.run(
            [
                node,
                "-e",
                "const fs=require('fs');const h=fs.readFileSync('scripts/seb_bsm_assets/board.html','utf8');"
                "const m=/<script>([\\s\\S]*)<\\/script>/.exec(h);if(!m)process.exit(1);new Function(m[1]);"
                "new Function(fs.readFileSync('scripts/dashboard_assets/app_08_seb_bsm_native.js','utf8'));"
                "console.log('SYNTAX_OK');",
            ],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert check.returncode == 0, check.stderr
        assert "SYNTAX_OK" in check.stdout


def test_seb_bsm_native_js_executes_t8_v11_dom_render_and_legacy_fallback_cleanly():
    node = shutil.which("node")
    if node is None:
        return
    root = Path(__file__).resolve().parents[1]
    js_path = root / "scripts/dashboard_assets/app_08_seb_bsm_native.js"
    script = f"""
const fs = require('fs');
class FakeEl {{
  constructor(tag) {{
    this.tag = tag;
    this.className = '';
    this.attrs = {{}};
    this.children = [];
    this.textContent = '';
    this.isConnected = true;
    this.shadowRoot = null;
  }}
  setAttribute(k, v) {{ this.attrs[k] = String(v); }}
  getAttribute(k) {{ return this.attrs[k] ?? null; }}
  appendChild(c) {{ this.children.push(c); return c; }}
  replaceChildren(...cs) {{ this.children = [...cs]; }}
  querySelector(sel) {{
    if (sel === '.seb-root') return this.children.find(c => c && c.className === 'seb-root') || null;
    return null;
  }}
  attachShadow() {{ this.shadowRoot = new FakeEl('shadow'); return this.shadowRoot; }}
  toText() {{
    const own = this.textContent || '';
    return own + this.children.map(c => typeof c === 'string' ? c : (c && c.toText ? c.toText() : '')).join(' ');
  }}
  toVisibleTextNoDetailsOrTooltips() {{
    if (this.tag === 'details' || this.tag === 'title' || this.tag === 'style') return '';
    const own = this.textContent || '';
    return own + this.children.map(c => typeof c === 'string' ? c : (c && c.toVisibleTextNoDetailsOrTooltips ? c.toVisibleTextNoDetailsOrTooltips() : '')).join(' ');
  }}
}}
global.window = global;
global.location = {{ protocol: 'https:', hostname: 'example.com' }};
global.document = {{
  createElement: t => new FakeEl(t),
  createTextNode: s => String(s),
}};
const snap = {{
  schema: 'seb_bsm_board_v2',
  updated: '2026-12-11T12:00:00Z',
  stations: {{
    ZUUU: {{
      status: 'ready', day: '2026-12-11', zone: 'Asia/Shanghai',
      engine_version: 'p0_seb_bayes_v23', posterior_version: 'p0_seb_bayes_v23',
      cutoff: '2026-12-11T05:34:00Z', issued: '2026-12-11T05:35:00Z',
      fresh_until: '2026-12-11T08:34:00Z', observation: '2026-12-11T05:30:00Z',
      mode: 'FULL_SAT_MOS', ev: 10.62, median: 10.55, low: 9.80, high: 11.75,
      seb_ev: 10.48, seb_median: 10.32, seb_low: 9.65, seb_high: 11.45,
      seb_timp_c: 10.52, upper_air_forcing_c: 0.08,
      archetype: 'G1_BASIN_VALLEY_FOG',
      stage_a_bsm: {{
        posterior_version: 'p0_seb_bayes_v23', evidence_mode: 'FULL_SAT',
        tau: 0.68, solar_phase: 'peak', p0_mu_c: 10.8, c_fut_max_c: 10.75, rmax_c: 10.0,
        t_obs_c: 10.0, t_dev_c: -0.40, t_imp_c: 10.52, delta_total_c: -0.28,
        mu_fut_c: 10.18, sigma_fut_c: 0.54, nu: 5.5, w_seb: 0.68, p_peak_locked: 0.753,
        rad_forcing_c: -0.22, wind_forcing_c: 0.04, upper_air_forcing_c: 0.08,
        snow_melt_pin: 0.0, yday_err_c: 0.25, rho_static: 0.72, rho_effective: 0.72, lam_lin: 0.017,
        t8_channels: {{
          sw_rad_c: -0.35, le_wet_c: -0.08, entrain_break_c: 0.14,
          adv_press_c: 0.06, nowcast_trend_c: -0.04, traj_base_c: -0.30,
        }},
        mixture: {{
          mu_lock_c: 10.18, mu_break_c: 10.77, dmu_break_c: 0.59,
          pi_break: 0.237, mu_adv_c: 11.12, dmu_adv_c: 0.94,
          pi_adv: 0.143, w_lock: 0.620, w_tail: 0.005, has_adv_branch: true,
          sigma_eff_c: 0.44, t_dev_01_c: -0.35, is_v11: true, is_three_state: true,
        }},
        metar_16cat: {{
          matched: true, is_subdegree: true, temp_01_c: 10.1, dew_01_c: 6.2,
          dp_syn_hpa_h: -0.52, dtd_dt: -0.8, gust_excess: 4.5, cloud_base_ft: 1800,
          cb_tcu: 'TCU', trend_sig: 0.25, z_brk: 0.92, sensor_maint: false, is_speci: true,
        }},
        s3_pooling: {{ w_seb: 0.68, lam_lin: 0.017, p_peak_locked: 0.753, n_params: 11, n_active_params: 10, schema: 'S3_COND_M1_PRESERVE_P0_11' }},
      }},
      seb_exec_meta: {{ regime: 'SURGE_SWING', alpha_seb: 0.65, disagree_penalty_k: 0.0, mode_bucket: '10°C', seb_mode_bucket: '10°C', req_edge: 0.08 }},
      flux: {{ delta_g0_c: -0.15, inversion_strength_c: 0.9, net_sensible_anom_cph: -0.18, da_advection_drive: 0.12 }},
      upper_air: {{ active: true, level: '850' }},
      l2_swr: {{ covered: true, scan_count: 12, filled_frames: 1, latest: {{ sw_wm2: 310, scan_utc: '2026-12-11T05:20:00Z', fresh: true, source: 'himawari_l1b', badge: '葵花 L1b 10m' }} }},
      climate: {{ koppen: 'Cwa', label_zh: '亚热带季风', hemisphere: 'N' }},
      month_context: {{ season: 'winter', tmax10_p50: 12.5, kt_p50: 0.44, soil_wetness_p50: 0.61 }},
      timeline: [
        {{
          h: 11.0, t: 8.0, td: 6.0, vis: 3500, wx: 'BR BKN012', qnh: 1022,
          timp: 10.35, mu_fut: 10.10, sig_fut: 0.62, p1_ev: 10.50,
          tau: 0.41, t_dev: -0.60, rho_eff: 0.52, w_seb: 0.48, p_lock: 0.25,
          pi_brk: 0.18, dmu_brk: 0.48, mu_brk: 10.58,
          ch_sw: -0.40, ch_le: -0.05, ch_ent: 0.09, ch_adv: 0.04, ch_now: 0.0, ch_traj: -0.33,
          t_dev01: -0.55, dp_syn: -0.35, gust: 2.0, trend: 0.0, speci: false, cig_ft: 1200, cb: '', maint: false, z_brk: 0.55,
          t01: 8.1, td01: 6.0, inv: 1.3, da: 0.08, t850: 5.5, blh: 720,
        }},
        {{
          h: 13.5, t: 10.0, td: 6.0, vis: 7000, wx: 'SCT018', qnh: 1020,
          timp: 10.52, mu_fut: 10.18, sig_fut: 0.54, p1_ev: 10.62,
          tau: 0.68, t_dev: -0.40, rho_eff: 0.72, w_seb: 0.68, p_lock: 0.753,
          pi_brk: 0.237, dmu_brk: 0.59, mu_brk: 10.77,
          pi_adv: 0.143, dmu_adv: 0.94, mu_adv: 11.12,
          ch_sw: -0.35, ch_le: -0.08, ch_ent: 0.14, ch_adv: 0.06, ch_now: -0.04, ch_traj: -0.30,
          t_dev01: -0.35, dp_syn: -0.52, gust: 4.5, trend: 0.25, speci: true, cig_ft: 1800, cb: 'TCU', maint: false, z_brk: 0.92,
          t01: 10.1, td01: 6.2, inv: 0.9, da: 0.12, t850: 6.0, blh: 980,
        }},
      ],
      buckets: ['9°C', '10°C', '11°C', '12°C'],
      probabilities: [0.0, 0.6427, 0.2834, 0.0620],
      p_seb: [0.0, 0.7530, 0.2144, 0.0266],
      p_exec: [0.0, 0.70, 0.25, 0.05],
      mos: [0.0, 0.6427, 0.2834, 0.0620],
    }}
  }}
}};
global.fetch = async () => ({{ ok: true, json: async () => snap }});
eval(fs.readFileSync({json.dumps(str(js_path))}, 'utf8'));
(async () => {{
  const host = new FakeEl('div');
  window.sdMountSebNative(host, 'ZUUU', '2026-12-11');
  await new Promise(r => setTimeout(r, 30));
  const txt = host.shadowRoot.toText();
  const visibleTxt = host.shadowRoot.toVisibleTextNoDetailsOrTooltips();
  for (const needle of [
    '一句话盘中研判',
    'A1 盆地河谷雾站 · 层级先验收缩 · 零单站特权',
    '葵花 L1b 10m', '(NOAA L1b)',
    '盘中三态温度研判',
    '已出最高温（保底）10.0°C', '综合物理中心（维持现状） 10.18°', '若破云补涨 10.77°', '+0.59°',
    '若平流突破 11.12°', '+0.94°', '维持态权重 62.00%', '破云态权重 23.70%', '平流态权重 14.30%',
    '八成落点区间', '9.65 ~ 11.45°C', '波动宽度', '±0.44°',
    '破云概率（0%–55% 上限）', '23.7%',
    '平流突破概率（0%–55% 上限）', '14.3%',
    '三态解读：',
    '纯物理分箱概率（早盘偏移A）', '头号桶', '保底桶封顶概率 75.3%', '× 已淘汰（低于已出最高温）',
    '对流冷池与雨后反弹',
    '今日最高温 6 大物理拆解（盘前基准高点 + 6通道 = 综合物理中心 · 含可选三态突破）', '精准闭环（误差 <0.001°C）',
    '10.1° / 6.2°', '较预期偏冷 0.35°', '实况留存度 72%',
    '全天升温与三态突破走廊', '盘中逐报状态机时间轴', '突发报',
    '物理中心 · 较上报文', '破云概率 · 目标', '平流概率 · 目标', '盘前基准 · 温度总增量（6 通道拆解）',
    '10.18°', '▲ +0.08°', '基准 10.75°',
    '气压降 0.52', '阵风 +4.5', '低云底 1800ft', '机场2h趋势 +0.25',
    '📖 底层公式速查',
  ]) {{
    if (!txt.includes(needle)) {{ console.error('MISSING:', needle); process.exit(1); }}
  }}
  for (const bad of ['G1–G11', 'R1–R16', '正式融合 P1', '保守交易概率', '盘前预报 × 盘中实况 极简融合', '物理均温', '不散云', '破云晴空预期', '盘中双态温度研判']) {{
    if (txt.includes(bad)) {{ console.error('FORBIDDEN_LEAK:', bad); process.exit(1); }}
  }}
  // Hero value MUST display exact continuous decimal mu_lock (10.18°C), NOT integer-clamped mode (10.00) or right-tail-skewed mean (10.52)
  let heroValEl = null;
  const findHeroVal = el => {{
    if (!el || typeof el === 'string') return;
    if (el.className === 'hero-val') heroValEl = el;
    for (const c of (el.children || [])) findHeroVal(c);
  }};
  findHeroVal(host.shadowRoot);
  if (!heroValEl || !heroValEl.toText().includes('10.18')) {{
    console.error('HERO_VAL_NOT_MU_LOCK', heroValEl && heroValEl.toText());
    process.exit(1);
  }}
  const greekMatches = visibleTxt.match(/[μπρτλσνΔφ]/g) || [];
  if (greekMatches.length) {{
    console.error('VISIBLE_GREEK_LEAK:', greekMatches);
    process.exit(1);
  }}
  const allDetails = [], allSvgs = [];
  let telBar = null, forkSvg = null;
  const checkSvgAttrs = (el, bad) => {{
    if (!el || typeof el === 'string') return;
    for (const [k, v] of Object.entries(el.attrs || {{}})) {{
      if (/NaN|Infinity|undefined/.test(String(v))) bad.push(`${{el.tag}}.${{k}}=${{v}}`);
    }}
    for (const c of (el.children || [])) checkSvgAttrs(c, bad);
  }};
  const collectNodes = el => {{
    if (!el || typeof el === 'string') return;
    if (el.tag === 'details') allDetails.push(el);
    if (el.tag === 'svg') {{
      allSvgs.push(el);
      if (el.attrs && String(el.attrs.class || '').includes('t8-fork-svg')) forkSvg = el;
    }}
    if (el.className === 't8-telemetry') telBar = el;
    for (const c of (el.children || [])) collectNodes(c);
  }};
  collectNodes(host.shadowRoot);
  // Expect exactly 4 crisp SVGs: Fork + HeroCurve + Waterfall + Dual-Track Corridor, and 2 collapsed <details>
  if (!telBar || !forkSvg || allSvgs.length !== 4) {{
    console.error('VIZ_COUNT_WRONG', Boolean(telBar), Boolean(forkSvg), allSvgs.length);
    process.exit(1);
  }}
  if (allDetails.length !== 2 || allDetails.some(d => d.attrs.open != null)) {{
    console.error('DETAILS_NOT_COLLAPSED', allDetails.length);
    process.exit(1);
  }}
  // Active three-state fork MUST render blue lock dot, amber break dot, and purple adv dot distinctly
  const forkCircles = [];
  const findCircles = el => {{
    if (!el || typeof el === 'string') return;
    if (el.tag === 'circle') forkCircles.push(el);
    for (const c of (el.children || [])) findCircles(c);
  }};
  findCircles(forkSvg);
  const blueDot = forkCircles.find(c => c.attrs.fill === 'var(--lock)');
  const amberDot = forkCircles.find(c => c.attrs.fill === 'var(--brk)');
  const advDot = forkCircles.find(c => c.attrs.fill === 'var(--adv)');
  if (!blueDot || !amberDot || !advDot || Number(amberDot.attrs.cx) < Number(blueDot.attrs.cx) + 15.9 || Number(advDot.attrs.cx) < Number(amberDot.attrs.cx) + 15.9) {{
    console.error('FORK_DOTS_BAD', blueDot && blueDot.attrs, amberDot && amberDot.attrs, advDot && advDot.attrs);
    process.exit(1);
  }}
  const badAttrs = [];
  allSvgs.forEach(s => checkSvgAttrs(s, badAttrs));
  if (badAttrs.length) {{ console.error('SVG_NAN', badAttrs); process.exit(1); }}

  // Small-gap active break case (dmu_break = 0.04): amber dot MUST still stay anti-overlapped (>= +16px right)
  snap.stations.ZUUU.stage_a_bsm.mixture = {{
    mu_lock_c: 10.18, mu_break_c: 10.22, dmu_break_c: 0.04,
    pi_break: 0.12, sigma_eff_c: 0.44, t_dev_01_c: -0.35, is_v11: true,
  }};
  const hostSmall = new FakeEl('div');
  window.sdMountSebNative(hostSmall, 'ZUUU', '2026-12-11');
  await new Promise(r => setTimeout(r, 30));
  let forkSmall = null;
  const findForkSmall = el => {{
    if (!el || typeof el === 'string') return;
    if (el.tag === 'svg' && el.attrs && String(el.attrs.class || '').includes('t8-fork-svg')) forkSmall = el;
    for (const c of (el.children || [])) findForkSmall(c);
  }};
  findForkSmall(hostSmall.shadowRoot);
  const smallCircles = [];
  const findSmallCircles = el => {{
    if (!el || typeof el === 'string') return;
    if (el.tag === 'circle') smallCircles.push(el);
    for (const c of (el.children || [])) findSmallCircles(c);
  }};
  findSmallCircles(forkSmall);
  const bSmall = smallCircles.find(c => c.attrs.fill === 'var(--lock)');
  const aSmall = smallCircles.find(c => c.attrs.fill === 'var(--brk)');
  if (!bSmall || !aSmall || Number(aSmall.attrs.cx) < Number(bSmall.attrs.cx) + 15.9) {{
    console.error('SMALL_GAP_ANTIOVERLAP_FAIL', bSmall && bSmall.attrs, aSmall && aSmall.attrs);
    process.exit(1);
  }}

  // Quiescent / clear-sky / night case (pi_break = 0, pi_adv = 0): explicit calm single-scenario banner
  snap.stations.ZUUU.stage_a_bsm.mixture = {{
    mu_lock_c: 10.18, mu_break_c: 10.18, dmu_break_c: 0.0, pi_break: 0.0,
    mu_adv_c: 10.18, dmu_adv_c: 0.0, pi_adv: 0.0, w_lock: 1.0,
    sigma_eff_c: 0.44, t_dev_01_c: -0.35, is_v11: true, is_three_state: true,
  }};
  const hostCalm = new FakeEl('div');
  window.sdMountSebNative(hostCalm, 'ZUUU', '2026-12-11');
  await new Promise(r => setTimeout(r, 30));
  const calmTxt = hostCalm.shadowRoot.toVisibleTextNoDetailsOrTooltips();
  if (!calmTxt.includes('当前无低云破云或平流突破 · 单一剧本') || !calmTxt.includes('综合物理中心 10.18°') || calmTxt.includes('维持现状')) {{
    console.error('MISSING_CALM_BANNER_OR_LABEL');
    process.exit(1);
  }}
  if ((calmTxt.match(/[μπρτλσνΔφ]/g) || []).length) {{
    console.error('CALM_VISIBLE_GREEK_LEAK');
    process.exit(1);
  }}

  // Graceful fallback on older cached snapshot without t8_channels / mixture / metar_16cat
  delete snap.stations.ZUUU.stage_a_bsm.t8_channels;
  delete snap.stations.ZUUU.stage_a_bsm.mixture;
  delete snap.stations.ZUUU.stage_a_bsm.metar_16cat;
  delete snap.stations.ZUUU.stage_a_bsm.s3_pooling;
  snap.stations.ZUUU.timeline = [{{
    h: 13.0, t: 10.0, td: 6.0, vis: 8000, wx: 'SCT020', qnh: 1020,
    timp: 10.5, mu_fut: 10.2, sig_fut: 0.5, p1_ev: 10.6,
    tau: 0.65, t_dev: -0.4, rho_eff: 0.70, w_seb: 0.65, p_lock: 0.55,
    f_rad: -0.2, f_wind: 0.05, f_ua: 0.05, inv: 0.8, blh: 900,
  }}];
  const host2 = new FakeEl('div');
  window.sdMountSebNative(host2, 'ZUUU', '2026-12-11');
  await new Promise(r => setTimeout(r, 30));
  const svgs2 = [], bad2 = [];
  const collect2 = el => {{
    if (!el || typeof el === 'string') return;
    if (el.tag === 'svg') svgs2.push(el);
    for (const c of (el.children || [])) collect2(c);
  }};
  collect2(host2.shadowRoot);
  svgs2.forEach(s => checkSvgAttrs(s, bad2));
  if (svgs2.length !== 4 || bad2.length) {{
    console.error('FALLBACK_SVG_FAIL', svgs2.length, bad2);
    process.exit(1);
  }}
  console.log('T8_NATIVE_RENDER_OK');
}})();
"""
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    assert "T8_NATIVE_RENDER_OK" in out.stdout


def test_stage_a_bsm_fusion_t8_channels_closure_and_as_of_local_hour(monkeypatch):
    from bayes_basket_target import seb_bayes_p1 as seb_p1
    from bayes_basket_target.mos_increment_likelihood import finite_geometry

    seen_as_of = []
    orig_build = seb_p1.build_live_seb_state

    def spy_build(*args, **kwargs):
        seen_as_of.append(kwargs.get("as_of_local_hour"))
        return orig_build(*args, **kwargs)

    monkeypatch.setattr(seb_p1, "build_live_seb_state", spy_build)
    v11_art = seb_p1.validate_artifact(
        json.loads((Path(__file__).resolve().parents[1] / "config/artifacts/p0_seb_bayes_v11.json").read_text(encoding="utf-8"))
    )
    monkeypatch.setattr(board, "_seb_v3_artifact", lambda: v11_art)

    buckets = ["10°C or below", "11°C", "12°C", "13°C or higher"]
    geom = finite_geometry(
        buckets,
        {
            "10°C or below": [None, 10.5],
            "11°C": [10.5, 11.5],
            "12°C": [11.5, 12.5],
            "13°C or higher": [12.5, None],
        },
    )
    env = {
        "posterior_version": "p0_seb_bayes_v11",
        "probabilities": {b: 0.25 for b in buckets},
        "lineage": {
            "mos_bayes_evidence_mode": "FULL_SAT",
            "mos_bayes_update_json": json.dumps({
                "forecast_tmax_c": 12.0,
                "math_receipt": {"masked_prior": [0.25, 0.25, 0.25, 0.25]},
            }),
        },
    }
    shape = {
        "shape_c_24": [-4.0 + 0.4 * min(h, 28 - h) for h in range(24)],
        "shape_spread_c_24": [0.5] * 24,
    }
    fc = [{"sw": 200.0, "cloud_pct": 30.0, "rh_pct": 60.0, "dew_c": 5.0} for _ in range(24)]
    raw_14 = "SPECI ZUUU 100600Z 20012G22KT 8000 FEW025CB 11/05 Q1020 TEMPO 9999 RMK T01130052 56015"
    rep_14 = {
        "valid_at": datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc),
        "source_available_at": datetime(2026, 12, 10, 6, 5, tzinfo=timezone.utc),
        "observation_id": "obs_14",
        "values": {
            "temp_c": 11.0,
            "dew_c": 5.0,
            "rh_pct": 65.0,
            "wind_mps": 6.0,
            "wind_direction_deg": 200.0,
            "visibility_m": 8000.0,
            "mos_low_cloud_proxy": 0.2,
            "mos_eff_cloud_proxy": 0.3,
        },
        "weather_tokens": [],
    }
    inputs = (
        env,
        12.0,
        shape,
        fc,
        [rep_14],
        {"obs_14": raw_14},
        {},
        {"hard_bound_c": 11.0, "excluded_buckets": ["10°C or below"]},
    )

    class DummyConn:
        def execute(self, *_a, **_k):
            class _Cur:
                def fetchone(self):
                    return None
                def fetchall(self):
                    return []
            return _Cur()

    monkeypatch.setattr(
        board,
        "resolve_upper_air_hourly_as_of",
        lambda *_a, **_k: (None, {"state": "UNAVAILABLE"}),
    )
    tl_rows = [{}]
    probs, _, stage_a_bsm = board._compute_stage_a_bsm_fusion(
        doc={"source": {"prefix": {"swr_evidence": {"14": {"value": 280.0}}, "seb_physical_state": {"yday_err_c": 0.4}}}},
        inputs=inputs,
        geom=geom,
        conn=DummyConn(),
        station="ZUUU",
        day="2026-12-10",
        zone="Asia/Shanghai",
        effective_cut="2026-12-10T06:44:00Z",
        live_extended=True,
        ua_doc=None,
        timeline=tl_rows,
    )
    assert len(probs) == 4 and abs(sum(probs) - 1.0) < 1e-6
    assert seen_as_of and abs(float(seen_as_of[0]) - 14.60) < 1e-3
    assert stage_a_bsm["posterior_version"] == "p0_seb_bayes_v11"
    assert "alpha_mem" not in stage_a_bsm and "alpha_mem" not in tl_rows[0]

    # Exact T8 channel closure: c_fut_max_c + sum(t8_channels) == mu_lock_c (< 1e-4)
    ch = stage_a_bsm["t8_channels"]
    mix = stage_a_bsm["mixture"]
    m16 = stage_a_bsm["metar_16cat"]
    s3 = stage_a_bsm["s3_pooling"]
    assert set(ch.keys()) == {"sw_rad_c", "le_wet_c", "entrain_break_c", "adv_press_c", "nowcast_trend_c", "traj_base_c"}
    closure_err = abs(sum(ch.values()) + stage_a_bsm["c_fut_max_c"] - mix["mu_lock_c"])
    assert closure_err < 1e-4, f"closure_err={closure_err}"
    assert mix["is_v11"] is True
    assert abs(mix["mu_break_c"] - (mix["mu_lock_c"] + mix["dmu_break_c"])) < 1e-4
    assert 0.0 <= mix["pi_break"] <= 0.55
    assert "pi_adv" in mix and "dmu_adv_c" in mix and "mu_adv_c" in mix and "w_lock" in mix
    assert abs((mix["w_lock"] + mix["pi_break"] + mix["pi_adv"]) - 1.0) < 1e-4
    assert mix["t_dev_01_c"] is not None

    assert m16["matched"] is True
    assert m16["is_subdegree"] is True and m16["temp_01_c"] == 11.3 and m16["dew_01_c"] == 5.2
    assert m16["cb_tcu"] == "CB" and m16["is_speci"] is True and m16["gust_excess"] > 0.0
    assert s3["n_params"] == 11 and s3["n_active_params"] == 11 and s3["schema"] == "S3_COND_M1_PRESERVE_P0_11"
    assert len(s3["prior_p0"]) == 4

    # Per-frame timeline T8 fields + new 16-cat chip fields + legacy fields intact
    fr = tl_rows[0]
    for k in (
        "timp", "mu_fut", "sig_fut", "p1_ev", "tau", "t_dev", "rho_eff", "w_seb", "p_lock",
        "f_rad", "f_wind", "f_ua",
        "pi_brk", "dmu_brk", "mu_brk", "pi_adv", "dmu_adv", "mu_adv",
        "ch_sw", "ch_le", "ch_ent", "ch_adv", "ch_now", "ch_traj",
        "t_dev01", "dp_syn", "gust", "trend",
        "speci", "cig_ft", "cb", "maint", "z_brk", "t01", "td01", "cfut",
    ):
        assert k in fr, f"missing timeline field {k}"
    assert fr["speci"] is True and fr["cb"] == "CB" and fr["t01"] == 11.3 and fr["td01"] == 5.2


def test_build_unlocked_invalidates_stale_cache_missing_t8_channels():
    src = (Path(__file__).resolve().parents[1] / "scripts/seb_bsm_board.py").read_text(encoding="utf-8")
    assert 'isinstance(prev["stage_a_bsm"].get("t8_channels"), dict)' in src
    assert 'isinstance(prev["stage_a_bsm"].get("mixture"), dict)' in src


def test_compute_t8_channels_additivity_conservation_with_v14_b0_rem():
    """c_fut_max_c + sum(6 channels) must strictly equal mu_lock_c when v12/v14 b0_rem != 0."""
    phi = [0.05 * ((i % 5) - 2) for i in range(29)]
    th = [0.1 * ((i % 3) - 1) for i in range(29)]
    cfut = -0.6928
    rho_eff = 0.5849
    t_dev_eff = -0.12
    yday_err_c = 0.4
    tau_24h = 0.4107
    rem = 1.0 - tau_24h
    b0 = 0.46813331  # EPWA:cool params[3]
    b0_rem = b0 * rem

    mu_lock = (
        cfut
        + rho_eff * t_dev_eff
        + b0_rem
        + sum(p * w for p, w in zip(phi, th))
        + th[8] * (yday_err_c * (1.0 - rho_eff))
    )
    ch = board._compute_t8_channels(
        phi=phi,
        th=th,
        rho_eff=rho_eff,
        t_dev_eff=t_dev_eff,
        yday_err_c=yday_err_c,
        b0_rem_c=b0_rem,
    )
    assert abs((cfut + sum(ch.values())) - mu_lock) < 1e-4


def test_yesterday_archive_rollover_retains_yesterday_and_prunes_older(tmp_path, monkeypatch):
    y_out = tmp_path / "seb_bsm_yesterday.json"
    monkeypatch.setattr(board, "YESTERDAY_OUT", y_out)
    monkeypatch.setattr(board, "_YESTERDAY_BACKFILL_TRIED", set())

    # Pre-seed an existing archive with one valid yesterday (EGLC) and one stale 2-day-old record (ZUUU)
    y_out.write_text(json.dumps({
        "schema": board.SCHEMA,
        "updated": "2026-12-17T23:55:00.000Z",
        "stations": {
            "EGLC": {"day": "2026-12-17", "zone": "Europe/London", "status": "ready", "seb_ev": 9.2},
            "ZUUU": {"day": "2026-12-16", "zone": "Asia/Shanghai", "status": "ready", "seb_ev": 11.1},
        },
    }), encoding="utf-8")

    # Simulate midnight rollover where ZSPD live cache still holds 2026-12-17 while clock is 2026-12-18
    now = datetime(2026, 12, 18, 4, 30, 0, tzinfo=timezone.utc)
    stamp = "2026-12-18T04:30:00.000Z"
    cached = {
        "ZSPD": {"day": "2026-12-17", "zone": "Asia/Shanghai", "status": "ready", "seb_ev": 14.5},
        "EGLC": {"day": "2026-12-18", "zone": "Europe/London", "status": "ready", "seb_ev": 8.0},
    }
    zones = {"ZSPD": "Asia/Shanghai", "EGLC": "Europe/London", "ZUUU": "Asia/Shanghai"}
    archetypes = {
        "stations": {
            "ZSPD": {"settlement_timezone": "Asia/Shanghai"},
            "EGLC": {"settlement_timezone": "Europe/London"},
            "ZUUU": {"settlement_timezone": "Asia/Shanghai"},
        }
    }

    res = board._update_yesterday_archive(
        cached=cached,
        zones=zones,
        archetypes=archetypes,
        heights={},
        conn=None,
        archive=None,
        now=now,
        stamp=stamp,
        allow_backfill=False,
    )
    assert set(res.keys()) == {"ZSPD", "EGLC"}
    assert res["ZSPD"]["day"] == "2026-12-17" and res["ZSPD"]["seb_ev"] == 14.5
    assert res["EGLC"]["day"] == "2026-12-17" and res["EGLC"]["seb_ev"] == 9.2
    assert "ZUUU" not in res

    saved = json.loads(y_out.read_text(encoding="utf-8"))
    assert saved["schema"] == board.SCHEMA
    assert set(saved["stations"].keys()) == {"ZSPD", "EGLC"}


def test_dashboard_yesterday_seb_native_wiring():
    root = Path(__file__).resolve().parents[1]
    sky_js = (root / "scripts/dashboard_assets/app_06_station_day_sky_mos.js").read_text(encoding="utf-8")
    native_js = (root / "scripts/dashboard_assets/app_08_seb_bsm_native.js").read_text(encoding="utf-8")
    boot_js = (root / "scripts/dashboard_assets/app_07_station_day_trade_and_boot.js").read_text(encoding="utf-8")
    pub_py = (root / "scripts/publish_vercel_dashboard.py").read_text(encoding="utf-8")

    assert 'day.role === "today" || day.role === "yesterday"' in sky_js
    assert 'data-seb-role="${sdEsc(day.role || "")}"' in sky_js
    assert "seb_bsm_yesterday.json" in native_js
    assert "昨日终版归档" in native_js
    assert "_pickSnapshotForDay" in native_js
    assert 'text.includes("SEB-BSM")' in boot_js
    assert '"seb_bsm_yesterday.json"' in pub_py


def test_stage_a_bsm_fusion_uses_canonical_infer_kwargs_v34_parity_and_closure(monkeypatch):
    """Regression test for OEJN 2026-12-21 board bug: seb_bsm_board must delegate to
    seb_bayes_p1.build_canonical_infer_kwargs (passing phi_29_v34, x_scale_v12_v34,
    intraday_obs_series, dt_airmass_24h_c, wspd_obs_ms) and close T8 waterfall < 1e-4 on v34.
    """
    from bayes_basket_target import seb_bayes_p1 as seb_p1
    from bayes_basket_target.mos_increment_likelihood import finite_geometry

    src = (Path(__file__).resolve().parents[1] / "scripts/seb_bsm_board.py").read_text(encoding="utf-8")
    assert "seb_p1.build_canonical_infer_kwargs(" in src

    v34_art = seb_p1.validate_artifact(
        json.loads(
            (Path(__file__).resolve().parents[1] / "config/artifacts/p0_seb_bayes_v34.json").read_text(encoding="utf-8")
        )
    )
    monkeypatch.setattr(board, "_seb_v3_artifact", lambda: v34_art)

    seen_canon_kwargs: list[dict] = []
    orig_build_kw = seb_p1.build_canonical_infer_kwargs

    def spy_build_kw(*args, **kwargs):
        out = orig_build_kw(*args, **kwargs)
        seen_canon_kwargs.append(out)
        return out

    monkeypatch.setattr(seb_p1, "build_canonical_infer_kwargs", spy_build_kw)
    monkeypatch.setattr(
        board,
        "resolve_upper_air_hourly_as_of",
        lambda *_a, **_k: (None, {"state": "UNAVAILABLE"}),
    )

    buckets = ["31°C or below", "32°C", "33°C", "34°C", "35°C or higher"]
    geom = finite_geometry(
        buckets,
        {
            "31°C or below": [None, 31.5],
            "32°C": [31.5, 32.5],
            "33°C": [32.5, 33.5],
            "34°C": [33.5, 34.5],
            "35°C or higher": [34.5, None],
        },
    )
    prior_p0 = [0.05, 0.15, 0.35, 0.30, 0.15]
    env = {
        "posterior_version": "p0_seb_bayes_v34",
        "probabilities": {b: p for b, p in zip(buckets, prior_p0)},
        "lineage": {
            "mos_bayes_evidence_mode": "FULL_SAT_MOS",
            "mos_bayes_update_json": json.dumps({
                "forecast_tmax_c": 33.4,
                "math_receipt": {"masked_prior": prior_p0},
            }),
        },
    }
    shape = {
        "shape_c_24": [-7.0 + 0.5 * min(h, 28 - h) for h in range(24)],
        "shape_spread_c_24": [0.6] * 24,
    }
    fc = [{"sw": 520.0, "cloud_pct": 10.0, "rh_pct": 45.0, "dew_c": 18.0} for _ in range(24)]
    rep_13 = {
        "valid_at": datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc),
        "source_available_at": datetime(2026, 12, 21, 10, 3, tzinfo=timezone.utc),
        "observation_id": "oejn_13",
        "raw_text": "METAR OEJN 211000Z VRB02KT CAVOK 34/18 Q1013",
        "values": {
            "temp_c": 34.0,
            "dew_c": 18.0,
            "rh_pct": 39.0,
            "wind_mps": 1.0,
            "wind_direction_deg": None,
            "visibility_m": 10000.0,
            "mos_low_cloud_proxy": 0.0,
            "mos_eff_cloud_proxy": 0.0,
        },
        "weather_tokens": [],
    }
    rep_14 = {
        "valid_at": datetime(2026, 12, 21, 11, 0, tzinfo=timezone.utc),
        "source_available_at": datetime(2026, 12, 21, 11, 3, tzinfo=timezone.utc),
        "observation_id": "oejn_14",
        "raw_text": "METAR OEJN 211100Z 28008KT CAVOK 33/19 Q1013",
        "values": {
            "temp_c": 33.0,
            "dew_c": 19.0,
            "rh_pct": 44.0,
            "wind_mps": 4.1,
            "wind_direction_deg": 280.0,
            "visibility_m": 10000.0,
            "mos_low_cloud_proxy": 0.0,
            "mos_eff_cloud_proxy": 0.0,
        },
        "weather_tokens": [],
    }
    inputs = (
        env,
        33.4,
        shape,
        fc,
        [rep_13, rep_14],
        {"oejn_13": rep_13["raw_text"], "oejn_14": rep_14["raw_text"]},
        {},
        {"hard_bound_c": 34.0, "excluded_buckets": ["31°C or below", "32°C", "33°C"]},
    )

    class DummyConn:
        def execute(self, *_a, **_k):
            class _Cur:
                def fetchone(self):
                    return None
                def fetchall(self):
                    return []
            return _Cur()

    tl_rows = [{}, {}]
    probs, eff_doc, stage_a_bsm = board._compute_stage_a_bsm_fusion(
        doc={"source": {"prefix": {"swr_evidence": {"13": {"value": 560.0}, "14": {"value": 500.0}}, "seb_physical_state": {"yday_err_c": -0.5}}}},
        inputs=inputs,
        geom=geom,
        conn=DummyConn(),
        station="OEJN",
        day="2026-12-21",
        zone="Asia/Riyadh",
        effective_cut="2026-12-21T11:05:00Z",
        live_extended=True,
        ua_doc=None,
        timeline=tl_rows,
    )
    assert len(seen_canon_kwargs) == 2
    last_kw = seen_canon_kwargs[-1]
    assert "intraday_obs_series" in last_kw and len(last_kw["intraday_obs_series"]) == 2
    assert last_kw.get("wspd_obs_ms") == 4.1

    direct_res = seb_p1.infer(**last_kw)
    assert abs(stage_a_bsm["mu_fut_c"] - round(float(direct_res["mu_fut_c"]), 5)) < 1e-9
    assert abs(stage_a_bsm["mixture"]["sigma_eff_c"] - round(float(direct_res["sigma_fut_eff_c"]), 5)) < 1e-9
    assert max(abs(a - b) for a, b in zip(probs, direct_res["probabilities_vec"])) < 1e-12
    assert stage_a_bsm["kalman_state"]["enabled"] is True
    assert stage_a_bsm["kalman_state"]["n_obs"] == 2
    assert eff_doc["mu_fut_c"] == direct_res["mu_fut_c"]

    ch = stage_a_bsm["t8_channels"]
    mix = stage_a_bsm["mixture"]
    closure_err = abs(stage_a_bsm["c_fut_max_c"] + sum(ch.values()) - mix["mu_lock_c"])
    assert closure_err < 1e-4, f"v34 waterfall closure_err={closure_err}"
    for ch_key, items in stage_a_bsm["t8_subitems"].items():
        sub_sum = sum(float(it["val"]) for it in items)
        assert abs(sub_sum - float(ch[ch_key])) < 2e-3, f"subitem mismatch on {ch_key}: {sub_sum} vs {ch[ch_key]}"


def test_p0_ngr_rule_guard_accepts_v10_through_v17_plus_and_fails_closed_on_invalid():
    from scripts import replay_seb_bsm as replay

    for ok_rule in ("p0_ngr_v10", "p0_ngr_v15", "p0_ngr_v16", "p0_ngr_v17", "p0_ngr_v17_4", "p0_ngr_v18", "p0_ngr_v25"):
        assert replay.is_supported_p0_ngr_rule(ok_rule) is True, ok_rule
    for bad_rule in (None, "", "p0_ngr_v9", "p0_ngr_v1", "legacy_p0", "p0_ngr_v17_bad", 17):
        assert replay.is_supported_p0_ngr_rule(bad_rule) is False, bad_rule


def test_active_seb_config_tracks_mos_prod_and_v36_2_softseason_waterfall_closes(monkeypatch):
    from bayes_basket_target import seb_bayes_p1 as seb_p1
    from bayes_basket_target.mos_increment_likelihood import finite_geometry

    root = Path(__file__).resolve().parents[1]
    mos_cfg = json.loads((root / "config/trading/mos_bayes_production_v1.json").read_text(encoding="utf-8"))
    art_path, ver, sha = board._active_seb_config()
    assert ver == mos_cfg["posterior_version"]
    assert art_path.resolve() == (root / mos_cfg["seb_artifact_path"]).resolve()
    assert sha == mos_cfg["seb_artifact_content_sha256"]

    v362_art = seb_p1.validate_artifact(json.loads(art_path.read_text(encoding="utf-8")))
    monkeypatch.setattr(board, "_seb_v3_artifact", lambda: v362_art)
    monkeypatch.setattr(board, "resolve_upper_air_hourly_as_of", lambda *_a, **_k: (None, {"state": "UNAVAILABLE"}))

    buckets = ["21°C or below", "22°C", "23°C", "24°C", "25°C or higher"]
    geom = finite_geometry(
        buckets,
        {
            "21°C or below": [None, 21.5],
            "22°C": [21.5, 22.5],
            "23°C": [22.5, 23.5],
            "24°C": [23.5, 24.5],
            "25°C or higher": [24.5, None],
        },
    )
    prior_p0 = [0.05, 0.15, 0.35, 0.30, 0.15]
    env = {
        "posterior_version": ver,
        "probabilities": {b: p for b, p in zip(buckets, prior_p0)},
        "lineage": {
            "mos_bayes_evidence_mode": "FULL_SAT_MOS",
            "mos_bayes_update_json": json.dumps({
                "forecast_tmax_c": 23.2,
                "math_receipt": {"masked_prior": prior_p0},
            }),
        },
    }
    shape = {
        "shape_c_24": [-8.0 + 0.6 * min(h, 28 - h) for h in range(24)],
        "shape_spread_c_24": [0.5] * 24,
    }
    fc = [{"sw": 500.0, "cloud_pct": 15.0, "rh_pct": 42.0, "dew_c": 8.0} for _ in range(24)]
    rep = {
        "valid_at": datetime(2026, 12, 24, 23, 45, tzinfo=timezone.utc),
        "source_available_at": datetime(2026, 12, 24, 23, 48, tzinfo=timezone.utc),
        "observation_id": "mmmx_1745",
        "raw_text": "METAR MMMX 242345Z 05008KT 8SM FEW030 18/06 A3025",
        "values": {
            "temp_c": 18.0,
            "dew_c": 6.0,
            "rh_pct": 45.0,
            "wind_mps": 4.1,
            "wind_direction_deg": 50.0,
            "visibility_m": 10000.0,
            "mos_low_cloud_proxy": 0.1,
            "mos_eff_cloud_proxy": 0.1,
        },
        "weather_tokens": [],
    }
    inputs = (
        env,
        23.2,
        shape,
        fc,
        [rep],
        {"mmmx_1745": rep["raw_text"]},
        {},
        {"hard_bound_c": 24.0, "excluded_buckets": ["21°C or below", "22°C", "23°C"]},
    )

    class DummyConn:
        def execute(self, *_a, **_k):
            class _Cur:
                def fetchone(self):
                    return None
                def fetchall(self):
                    return []
            return _Cur()

    _, _, stage_a_bsm = board._compute_stage_a_bsm_fusion(
        doc={"source": {"prefix": {"swr_evidence": {}, "seb_physical_state": {"yday_err_c": 0.0}}}},
        inputs=inputs,
        geom=geom,
        conn=DummyConn(),
        station="MMMX",
        day="2026-12-24",
        zone="America/Mexico_City",
        effective_cut="2026-12-24T23:50:00Z",
        live_extended=True,
        ua_doc=None,
        timeline=[{}],
    )
    ch = stage_a_bsm["t8_channels"]
    mix = stage_a_bsm["mixture"]
    closure_err = abs(stage_a_bsm["c_fut_max_c"] + sum(ch.values()) - mix["mu_lock_c"])
    assert closure_err < 1e-4, f"v36.2 soft-season waterfall closure_err={closure_err}"


def test_sync_and_check_updates_auto_heal_non_ready_status(tmp_path, monkeypatch):
    out_file = tmp_path / "seb_bsm_board.json"
    day_now = datetime.now(timezone.utc).astimezone(board.ZoneInfo("America/Mexico_City")).date().isoformat()
    out_file.write_text(json.dumps({
        "schema": board.SCHEMA,
        "updated": "2026-12-24T23:56:00.000Z",
        "stations": {
            "MMMX": {
                "day": day_now,
                "zone": "America/Mexico_City",
                "status": "p0_version",
                "checkpoint": "p1_mos_same",
                "digest": "same_digest",
                "obs_sig": "22|same|same",
            }
        },
    }), encoding="utf-8")
    monkeypatch.setattr(board, "OUT", out_file)

    class FakeConn:
        def close(self):
            pass
        def execute(self, sql, params=()):
            class _Cur:
                def __init__(self, row, rows):
                    self._row = row
                    self._rows = rows
                def fetchone(self):
                    return self._row
                def __iter__(self):
                    return iter(self._rows)
            if "FROM calibration_station_market_timezone_binding" in sql and "WHERE" in sql:
                return _Cur(("America/Mexico_City",), [])
            if "FROM calibration_station_market_timezone_binding" in sql:
                return _Cur(None, [("MMMX", "America/Mexico_City")])
            row = {
                "checkpoint_id": "p1_mos_same",
                "content_sha256": "same_digest",
                "decision_at_utc": "2026-12-24T23:55:00.000Z",
                "created_at": "2026-12-24T23:55:01.000Z",
                "settlement_timezone": "America/Mexico_City",
                "posterior_version": board.ENGINE_VERSION,
            }
            return _Cur(row, [])

    monkeypatch.setattr(board.model, "readonly", lambda _name: FakeConn())
    monkeypatch.setattr(board, "_archive_metar_sig", lambda *_a, **_k: "22|same|same")
    monkeypatch.setattr(board.model, "bounded_json", lambda p: json.loads(out_file.read_text(encoding="utf-8")) if p == out_file else {"stations": {"MMMX": {"settlement_timezone": "America/Mexico_City"}}})

    chk = board.check_updates(station="MMMX")
    assert chk["needs_rebuild"] is True

    rebuilt = []
    monkeypatch.setattr(board, "build", lambda **kw: rebuilt.append(kw) or {})
    changed = board.sync_updated_stations(l2_join_timeout_seconds=0.0)
    assert changed == ["MMMX"]
    assert len(rebuilt) == 1

