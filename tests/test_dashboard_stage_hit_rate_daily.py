"""Tests for P0 / P_seb / P1 daily truth hit-rate curve (backend + frontend)."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import calibration_dashboard as C  # noqa: E402


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE basket_station_day_settlement_label (
            station_id TEXT NOT NULL,
            event_date TEXT NOT NULL,
            truth_revision_no INTEGER NOT NULL,
            settled_bucket TEXT NOT NULL,
            PRIMARY KEY (station_id, event_date, truth_revision_no)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE basket_probability_envelope (
            envelope_id TEXT PRIMARY KEY,
            station_id TEXT NOT NULL,
            event_date TEXT NOT NULL,
            stage TEXT NOT NULL,
            state TEXT NOT NULL,
            checkpoint_id TEXT NOT NULL,
            decision_at_utc TEXT NOT NULL,
            probabilities_json TEXT NOT NULL,
            bucket_ordinals_json TEXT NOT NULL,
            lineage_json TEXT NOT NULL
        )
        """
    )
    return conn


def _insert_pair(
    conn: sqlite3.Connection,
    *,
    env_id: str,
    p0_ckpt: str,
    station: str,
    day: str,
    dec_utc: str,
    p0_probs: dict[str, float],
    pseb_probs: dict[str, float],
    p1_probs: dict[str, float],
    tau: float,
    seb_version: str = "",
    lineage_model_center_c: float | None = None,
) -> None:
    ords = {k: i for i, k in enumerate(sorted(p1_probs))}
    conn.execute(
        "INSERT OR IGNORE INTO basket_probability_envelope VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            f"p0-{p0_ckpt}",
            station,
            day,
            "P0",
            "COMMITTED",
            p0_ckpt,
            f"{day}T00:00:00Z",
            json.dumps(p0_probs),
            json.dumps(ords),
            "{}",
        ),
    )
    sb_payload: dict[str, object] = {
        "tau": tau,
        "canonical_pseb_bucket_probabilities": pseb_probs,
    }
    if seb_version:
        sb_payload["posterior_version"] = seb_version
    upd = {"seb_bayes_p1": sb_payload}
    lineage: dict[str, object] = {
        "p0_root_checkpoint_id": p0_ckpt,
        "mos_bayes_update_json": json.dumps(upd),
    }
    if lineage_model_center_c is not None:
        lineage["model_center_c"] = f"{lineage_model_center_c:.6g}"
    conn.execute(
        "INSERT INTO basket_probability_envelope VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            env_id,
            station,
            day,
            "P1",
            "COMMITTED",
            f"p1-{env_id}",
            dec_utc,
            json.dumps(p1_probs),
            json.dumps(ords),
            json.dumps(lineage),
        ),
    )


def test_solar_utc_for_tau_monotonic_across_latitudes() -> None:
    for lat, lon in ((30.576, 103.95), (60.327, 24.957), (-41.331, 174.806), (1.368, 103.982)):
        ts = [C._solar_utc_for_tau(lat, lon, "2026-12-20", t) for t in (0.40, 0.50, 0.60, 0.70)]
        assert ts == sorted(ts) and len(set(ts)) == 4


def test_collect_stage_hit_rate_daily_computes_fleet_clusters_stations_and_memo(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(C, "SECTION_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(C, "_now", lambda: datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))

    conn = _make_conn()
    # Two stations in different clusters: ZUUU (C2_BASIN) and RJTT (C1_COAST)
    # Day 1 (closed: 2026-12-19 <= 2026-12-21):
    #   ZUUU settled=12C: P0 misses (11C), P_seb hits (12C), P1 hits (12C)
    #   RJTT settled=14C: P0 hits (14C), P_seb misses (13C), P1 hits (14C)
    conn.executemany(
        "INSERT INTO basket_station_day_settlement_label VALUES (?,?,?,?)",
        [
            ("ZUUU", "2026-12-19", 1, "12°C"),
            ("RJTT", "2026-12-19", 1, "14°C"),
        ],
    )
    zuuu_cut_50 = C._solar_utc_for_tau(30.576, 103.95, "2026-12-19", 0.50)
    rjtt_cut_50 = C._solar_utc_for_tau(35.553, 139.781, "2026-12-19", 0.50)
    _insert_pair(
        conn,
        env_id="e-zuuu-1",
        p0_ckpt="ck-z1",
        station="ZUUU",
        day="2026-12-19",
        dec_utc=zuuu_cut_50,
        p0_probs={"11°C": 0.60, "12°C": 0.40},
        pseb_probs={"11°C": 0.30, "12°C": 0.70},
        p1_probs={"11°C": 0.35, "12°C": 0.65},
        tau=0.49,
        # Inherited P0 center deliberately differs from P1 mean (11.65°C) to guard against
        # regressing into reading lineage.model_center_c for P1 bias/MAE.
        lineage_model_center_c=10.2,
    )
    _insert_pair(
        conn,
        env_id="e-rjtt-1",
        p0_ckpt="ck-r1",
        station="RJTT",
        day="2026-12-19",
        dec_utc=rjtt_cut_50,
        p0_probs={"13°C": 0.30, "14°C": 0.70},
        pseb_probs={"13°C": 0.60, "14°C": 0.40},
        p1_probs={"13°C": 0.40, "14°C": 0.60},
        tau=0.50,
    )

    out = C.collect_stage_hit_rate_daily(conn, days=15)
    assert out["available"] is True
    assert out["default_slot"] == "tau_050"
    slot50 = next(s for s in out["slots"] if s["key"] == "tau_050")
    assert slot50["summary"]["station_days"] == 2
    assert slot50["summary"]["p0_hit"] == 0.5
    assert slot50["summary"]["pseb_hit"] == 0.5
    assert slot50["summary"]["p1_hit"] == 1.0
    assert abs(slot50["summary"]["p1_prob"] - 0.625) < 1e-4

    # Cluster breakdown & per-station records
    assert "C2_BASIN" in slot50["cluster_daily"]
    assert "C1_COAST" in slot50["cluster_daily"]
    assert slot50["cluster_daily"]["C2_BASIN"][0]["p0_hit"] == 0.0
    assert slot50["cluster_daily"]["C2_BASIN"][0]["p1_hit"] == 1.0
    assert set(slot50["station_daily"]) == {"ZUUU", "RJTT"}
    assert len(slot50["stations"]) == 2
    # Regression guard: P1 bias/MAE must reflect P1 bucket expectation (12.0 - 11.65 = +0.35),
    # NOT inherited P0 lineage.model_center_c (12.0 - 10.2 = +1.80).
    zuuu_st = next(r for r in slot50["stations"] if r["station"] == "ZUUU")
    assert abs(zuuu_st["p1_bias_c"] - 0.35) < 1e-3
    assert abs(zuuu_st["p1_mae_c"] - 0.35) < 1e-3

    # Closed-day memo persisted and reused
    memo_file = tmp_path / "cache" / C.RENDER_CLOSED_STAGE_HIT_RATE_DAYS
    assert memo_file.is_file()
    out_warm = C.collect_stage_hit_rate_daily(conn, days=15)
    assert out_warm == out

    # Truth revision invalidates memo for that day
    conn.execute(
        "INSERT INTO basket_station_day_settlement_label VALUES (?,?,?,?)",
        ("ZUUU", "2026-12-19", 2, "11°C"),
    )
    out_rev = C.collect_stage_hit_rate_daily(conn, days=15)
    slot50_rev = next(s for s in out_rev["slots"] if s["key"] == "tau_050")
    assert slot50_rev["summary"]["p0_hit"] == 1.0
    assert slot50_rev["summary"]["p1_hit"] == 0.5


def test_collect_stage_hit_rate_daily_selects_by_true_seb_tau_and_day_windows_3_7_15(
    tmp_path, monkeypatch
) -> None:
    """Verify exact seb_bayes_p1.tau <= target_tau selection and d3 / d7 / d15 (default d15) day windows."""
    monkeypatch.setattr(C, "SECTION_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(C, "_now", lambda: datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc))

    conn = _make_conn()
    # Insert 5 settled days for ZSQD so d3 keeps the latest 3 days while d7 / d15 keep all 5 days
    settled_days = [
        ("2026-12-15", "4°C"),
        ("2026-12-18", "5°C"),
        ("2026-12-20", "6°C"),
        ("2026-12-21", "7°C"),
        ("2026-12-23", "8°C"),
    ]
    conn.executemany(
        "INSERT INTO basket_station_day_settlement_label VALUES (?,?,?,?)",
        [("ZSQD", d, 1, b) for d, b in settled_days],
    )
    for idx_d, (d, b) in enumerate(settled_days[:-1]):
        _insert_pair(
            conn,
            env_id=f"e-zsqd-{idx_d}",
            p0_ckpt=f"ck-z{idx_d}",
            station="ZSQD",
            day=d,
            dec_utc=f"{d}T04:20:00Z",
            p0_probs={"3°C": 0.7, b: 0.3},
            pseb_probs={"3°C": 0.2, b: 0.8},
            p1_probs={"3°C": 0.2, b: 0.8},
            tau=0.48,
        )
    # On 2026-12-23 at ZSQD:
    # - Astronomical solar noon (~03:47Z) only reached SEB thermal tau = 0.36 (where P_seb/P1 still guessed 7°C)
    # - True thermal tau = 0.49 arrived at 04:35Z (where P_seb/P1 updated to 8°C!)
    # - Afternoon tau = 0.63 arrived at 05:35Z
    solar_noon_zsqd = C._solar_utc_for_tau(36.266, 120.374, "2026-12-23", 0.50)
    _insert_pair(
        conn,
        env_id="e-zsqd-early-solar-noon",
        p0_ckpt="ck-zc",
        station="ZSQD",
        day="2026-12-23",
        dec_utc=solar_noon_zsqd,
        p0_probs={"7°C": 0.6, "8°C": 0.4},
        pseb_probs={"7°C": 0.7, "8°C": 0.3},
        p1_probs={"7°C": 0.65, "8°C": 0.35},
        tau=0.36,
    )
    _insert_pair(
        conn,
        env_id="e-zsqd-true-thermal-050",
        p0_ckpt="ck-zc",
        station="ZSQD",
        day="2026-12-23",
        dec_utc="2026-12-23T04:35:00Z",
        p0_probs={"7°C": 0.6, "8°C": 0.4},
        pseb_probs={"7°C": 0.2, "8°C": 0.8},
        p1_probs={"7°C": 0.25, "8°C": 0.75},
        tau=0.49,
    )
    _insert_pair(
        conn,
        env_id="e-zsqd-afternoon-063",
        p0_ckpt="ck-zc",
        station="ZSQD",
        day="2026-12-23",
        dec_utc="2026-12-23T05:35:00Z",
        p0_probs={"7°C": 0.6, "8°C": 0.4},
        pseb_probs={"7°C": 0.1, "8°C": 0.9},
        p1_probs={"7°C": 0.1, "8°C": 0.9},
        tau=0.63,
    )

    out = C.collect_stage_hit_rate_daily(conn, days=15)
    assert out["available"] is True
    assert out["default_edition"] == "d15"
    assert out["window_order"] == ["d3", "d7", "d15"]
    assert set(out["editions"]) == {"d3", "d7", "d15"}

    # d3 keeps ZSQD's newest 3 settled days (12-20, 12-21, 12-23) and picks true thermal tau=0.49 on 12-23
    d3_ed = out["editions"]["d3"]
    assert d3_ed["station_days"] == 3
    s50_d3 = next(s for s in d3_ed["slots"] if s["key"] == "tau_050")
    assert s50_d3["dates"] == ["2026-12-20", "2026-12-21", "2026-12-23"]
    assert s50_d3["summary"]["station_days"] == 3
    assert s50_d3["summary"]["p0_hit"] == 0.0
    assert s50_d3["summary"]["pseb_hit"] == 1.0
    assert s50_d3["summary"]["p1_hit"] == 1.0

    # Default d15 (and d7) include all 5 settled days, with P1 bias / MAE populated on every window
    s50_def = next(s for s in out["slots"] if s["key"] == "tau_050")
    assert s50_def["summary"]["station_days"] == 5
    assert out["editions"]["d7"]["station_days"] == 5
    assert out["editions"]["d15"]["station_days"] == 5
    assert s50_d3["summary"]["p1_err_n"] == 3
    assert s50_d3["summary"]["p1_bias_c"] is not None
    assert s50_d3["summary"]["p1_mae_c"] is not None
    ot_stats = C._order_truth_offset_stats([
        {"event_date": "2026-12-18", "bucket": "7°C", "settled_bucket": "6°C"},
        {"event_date": "2026-12-23", "bucket": "7°C", "settled_bucket": "8°C"},
    ])
    assert ot_stats["order_truth_by_day"] == [
        ["2026-12-18", 1, 1.0, 1.0, 1.0, 1.0],
        ["2026-12-23", 1, -1.0, 1.0, -1.0, -1.0],
    ]


def test_frontend_stage_hit_rate_renders_and_parses(tmp_path) -> None:
    html = C.HTML_TEMPLATE
    assert "function stageHitRatePanel()" in html
    assert "D.stage_hit_rate_daily" in html
    assert "stage_hit_rate_daily:" in html or '"stage_hit_rate_daily"' in html
    assert "data-shr-slot" in html
    assert "data-shr-set-edition" in html
    assert "data-lc-shr-edition" in html
    assert "data-shr-scope" in html
    assert "data-shr-metric" in html
    assert "data-lc-shr-slot" in html
    assert "shrJumpToStation" in html
    assert "三线真值命中" in html
    assert "shrRecent3OfStation" in html
    assert "shrBaseStDaily" in html
    assert "shrDeltaBadge" in html
    assert "metricDeltaBadge" in html
    assert "orderOffsetWindowOf" in html
    assert "p1BiasMaeOf" in html
    assert ',"P1−P0"' not in html and '"P1−P0"' not in html.split("function liveReadiness", 1)[1].split("function lcApi", 1)[0]

    # Syntax-check concatenated dashboard script via node --check
    script = html.split("<script>", 2)[-1].rsplit("</script>", 1)[0]
    js_path = tmp_path / "app.js"
    js_path.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        ["node", "--check", str(js_path)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    # Smoke-execute stageHitRateRenderInner in node across fleet / cluster / station / prob modes
    sample_payload = {
        "available": True,
        "default_slot": "tau_050",
        "clusters": [{"key": "C2_BASIN", "label": "C2 封闭盆地", "stations": ["ZUUU"]}],
        "station_labels": {"ZUUU": "成都"},
        "version_marks": [{"stage": "P0", "at": "2026-12-19T00:00:00Z", "label": "v14"}],
        "slots": [
            {
                "key": "tau_050",
                "label": "正午 τ=0.50",
                "short": "τ=0.50",
                "tau": 0.50,
                "desc": "当地真太阳正午",
                "dates": ["2026-12-19", "2026-12-20"],
                "summary": {
                    "station_days": 96,
                    "event_days": 2,
                    "median_tau": 0.45,
                    "p0_hit": 0.45,
                    "pseb_hit": 0.57,
                    "p1_hit": 0.60,
                    "p0_prob": 0.34,
                    "pseb_prob": 0.45,
                    "p1_prob": 0.48,
                },
                "daily": [
                    {
                        "event_date": "2026-12-19", "n": 48,
                        "p0_hit": 0.44, "pseb_hit": 0.56, "p1_hit": 0.58,
                        "p0_prob": 0.33, "pseb_prob": 0.44, "p1_prob": 0.47,
                    },
                    {
                        "event_date": "2026-12-20", "n": 48,
                        "p0_hit": 0.46, "pseb_hit": 0.58, "p1_hit": 0.62,
                        "p0_prob": 0.35, "pseb_prob": 0.46, "p1_prob": 0.49,
                    },
                ],
                "cluster_daily": {
                    "C2_BASIN": [
                        {
                            "event_date": "2026-12-19", "n": 4,
                            "p0_hit": 0.25, "pseb_hit": 0.50, "p1_hit": 0.75,
                            "p0_prob": 0.30, "pseb_prob": 0.45, "p1_prob": 0.55,
                        },
                        {
                            "event_date": "2026-12-20", "n": 4,
                            "p0_hit": 0.50, "pseb_hit": 0.75, "p1_hit": 0.75,
                            "p0_prob": 0.38, "pseb_prob": 0.52, "p1_prob": 0.58,
                        },
                    ]
                },
                "stations": [
                    {
                        "station": "ZUUU", "label": "成都", "cluster": "C2_BASIN", "n": 2,
                        "p0_hits": 1, "pseb_hits": 2, "p1_hits": 2,
                        "p0_hit": 0.5, "pseb_hit": 1.0, "p1_hit": 1.0,
                        "p0_prob": 0.35, "pseb_prob": 0.55, "p1_prob": 0.60,
                    }
                ],
                "station_daily": {
                    "ZUUU": [
                        [0, 0, 1, 1, 0.30, 0.50, 0.55],
                        [1, 1, 1, 1, 0.40, 0.60, 0.65],
                    ]
                },
            }
        ],
    }
    a03 = (ROOT / "scripts" / "dashboard_assets" / "app_03_health_and_sections.js").read_text(encoding="utf-8")
    tc_start = a03.index("const TREND_COLORS =")
    tc_end = a03.index("// One tooltip for every chart")
    shr_start = a03.index("const SHR_COLORS =")
    shr_end = a03.index("(function bindStageHitRateControls")
    clean_runner = f"""
    const window = {{}};
    const document = {{ addEventListener(){{}}, createElement(){{return {{}};}} }};
    const localStorage = {{ getItem(){{return null;}}, setItem(){{}} }};
    const h = s => String(s == null ? "" : s).replace(/[&<>]/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;"}})[c]);
    const attr = s => h(s).replace(/"/g, "&quot;");
    const D = {{
      stage_hit_rate_daily: {json.dumps(sample_payload, ensure_ascii=False)},
      live_readiness: {{
        available: true,
        station_allowlist: ["ZUUU"],
        station_exclusions: ["ZUCK"],
        station_probation: ["EFHK"],
        station_probation_waivers: [],
        station_probation_holds: [],
        auto_barred: []
      }}
    }};
    {a03[tc_start:tc_end]}
    {a03[shr_start:shr_end]}
    const outAll = stageHitRateRenderInner(D.stage_hit_rate_daily);
    if (!outAll.includes("<svg") || !outAll.includes("P_seb") || !outAll.includes("ZUUU")) throw new Error("fleet render missing elements");
    if (outAll.includes("逐站三线命中率汇总")) throw new Error("duplicate station table should be merged into 站点闸门");
    SHR_STATE.scope = "C:C2_BASIN";
    const outCl = stageHitRateRenderInner(D.stage_hit_rate_daily);
    if (!outCl.includes("C2 封闭盆地")) throw new Error("cluster render missing label");
    SHR_STATE.scope = "S:ZUUU";
    const outSt = stageHitRateRenderInner(D.stage_hit_rate_daily);
    if (!outSt.includes("累计命中率") || !outSt.includes("ZUUU") || !outSt.includes("放行")) throw new Error("station render missing cumulative title or gate");
    SHR_STATE.metric = "prob";
    const outPr = stageHitRateRenderInner(D.stage_hit_rate_daily);
    if (!outPr.includes("真值桶赋予概率")) throw new Error("prob mode missing title");

    // Test d3 / d7 / d15 day windows (default d15)
    const edPayload = Object.assign({{}}, D.stage_hit_rate_daily, {{
      default_edition: "d15",
      window_order: ["d3", "d7", "d15"],
      editions: {{
        d3: {{
          key: "d3",
          label: "3天",
          window_days: 3,
          station_days: 96,
          event_days: 2,
          slots: D.stage_hit_rate_daily.slots,
          clusters: D.stage_hit_rate_daily.clusters,
          station_labels: D.stage_hit_rate_daily.station_labels
        }},
        d7: {{
          key: "d7",
          label: "7天",
          window_days: 7,
          station_days: 96,
          event_days: 2,
          slots: D.stage_hit_rate_daily.slots,
          clusters: D.stage_hit_rate_daily.clusters,
          station_labels: D.stage_hit_rate_daily.station_labels
        }},
        d15: {{
          key: "d15",
          label: "15天",
          window_days: 15,
          station_days: 96,
          event_days: 2,
          slots: D.stage_hit_rate_daily.slots,
          clusters: D.stage_hit_rate_daily.clusters,
          station_labels: D.stage_hit_rate_daily.station_labels
        }}
      }}
    }});
    SHR_STATE.scope = "ALL";
    SHR_STATE.metric = "hit";
    SHR_STATE.edition = null;
    const outDef = stageHitRateRenderInner(edPayload);
    if (!outDef.includes("近 3天") || !outDef.includes("近 7天") || !outDef.includes("近 15天") || !outDef.includes('data-shr-set-edition="d15" data-active="1"') || !outDef.includes("<svg")) {{
      throw new Error("default d15 render missing buttons, active state, or svg");
    }}
    SHR_STATE.edition = "d3";
    const outD3 = stageHitRateRenderInner(edPayload);
    if (!outD3.includes('data-shr-set-edition="d3" data-active="1"') || !outD3.includes("<svg")) {{
      throw new Error("d3 active state or svg missing");
    }}
    console.log("OK");
    """
    proc2 = subprocess.run(["node", "-e", clean_runner], text=True, capture_output=True, check=False)
    assert proc2.returncode == 0 and "OK" in proc2.stdout, proc2.stderr

    # Smoke-execute liveReadiness() across d3 / d7 / d15 to verify dynamic linkage + trend arrows on 均值偏差 & 方差与分歧
    lr_runner = f"""
    const fs = require("fs");
    const vm = require("vm");
    const script = fs.readFileSync({json.dumps(str(js_path))}, "utf8");
    const store = {{}};
    const elStub = () => ({{
      style:{{}}, dataset:{{}}, classList:{{add(){{}},remove(){{}},toggle(){{return false;}},contains(){{return false;}}}},
      setAttribute(){{}}, removeAttribute(){{}}, appendChild(){{}}, replaceWith(){{}},
      querySelector(){{return null;}}, querySelectorAll(){{return [];}},
      addEventListener(){{}}, removeEventListener(){{}}, getBoundingClientRect(){{return {{left:0,top:0,width:800,height:300}};}}
    }});
    const ctx = {{
      __PAYLOAD__: {{}},
      console, Math, Number, String, Boolean, Array, Object, Set, Map, Date, JSON, RegExp, Error, TypeError,
      parseFloat, parseInt, isFinite, isNaN, Infinity, NaN, encodeURIComponent, decodeURIComponent,
      setTimeout:()=>1, clearTimeout:()=>{{}}, setInterval:()=>1, clearInterval:()=>{{}}, requestAnimationFrame:()=>1,
      addEventListener:()=>{{}}, removeEventListener:()=>{{}},
      fetch:()=>Promise.reject(new Error("offline")),
      localStorage:{{getItem:k=>store[k]||null, setItem:(k,v)=>{{store[k]=String(v);}}}},
      location:{{search:"",hash:"",pathname:"/cal_dashboard.html",href:"http://127.0.0.1:8791/cal_dashboard.html"}},
      history:{{replaceState(){{}}}}, navigator:{{clipboard:{{writeText:()=>Promise.resolve()}}}},
      document:{{body:elStub(),documentElement:elStub(),getElementById:()=>elStub(),querySelector:()=>null,querySelectorAll:()=>[],createElement:()=>elStub(),addEventListener:()=>{{}},removeEventListener:()=>{{}}}}
    }};
    ctx.window = ctx; ctx.globalThis = ctx;
    const bootIdx = script.lastIndexOf("loadPayload()");
    const safeScript = (bootIdx > 0 ? script.slice(0, script.lastIndexOf("(", bootIdx)) : script)
      + "\\n;globalThis.__setD = v => {{ Object.assign(D, v); }}; globalThis.__live = () => liveReadiness();";
    vm.createContext(ctx); vm.runInContext(safeScript, ctx);
    const mkSlot = (dates, p1Bias, p1Mae, sp, sf, nDays, stDaily) => ({{
      key: "tau_050", label: "正午 τ≤0.50", short: "τ≤0.50", tau: 0.50, dates,
      summary: {{
        station_days: nDays, event_days: nDays, median_tau: 0.48,
        p0_hit: 0.40, pseb_hit: 0.60, p1_hit: 0.70,
        p0_prob: 0.35, pseb_prob: 0.50, p1_prob: 0.55,
        p1_err_n: nDays, p1_bias_c: p1Bias, p1_mae_c: p1Mae,
        spread_c: sp, sigma_fut_c: sf, sigma_fut_p0_ratio: 0.95
      }},
      daily: [], cluster_daily: {{}},
      stations: [{{
        station: "ZUUU", label: "成都", cluster: "C2_BASIN", n: nDays,
        p0_hits: 1, pseb_hits: 2, p1_hits: 2,
        p0_hit: 0.40, pseb_hit: 0.60, p1_hit: 0.70,
        p0_prob: 0.35, pseb_prob: 0.50, p1_prob: 0.55,
        p1_err_n: nDays, p1_bias_c: p1Bias, p1_mae_c: p1Mae,
        spread_c: sp, sigma_fut_c: sf, sigma_fut_p0_ratio: 0.95
      }}],
      station_daily: {{ ZUUU: stDaily }}
    }});
    const d3Dates = ["2026-12-21","2026-12-22","2026-12-23"];
    const d7Dates = ["2026-12-17","2026-12-18","2026-12-19","2026-12-20",...d3Dates];
    const d15Dates = ["2026-12-10","2026-12-11","2026-12-12","2026-12-13","2026-12-14","2026-12-15","2026-12-16",...d7Dates];
    const d15Tuples = d15Dates.map((_, i) => [i, i%2, 1, 1, i>=12 ? 0.60 : 0.25, 0.55, i>=12 ? 0.75 : 0.40]);
    ctx.__setD({{
      live_readiness: {{
        available: true,
        stations: [{{station:"ZUUU", station_label:"成都", archetype:"G1_BASIN_VALLEY_FOG", shape_spread_c:0.80, shape_spread_sc4:0.30, sigma_fut_c:0.90}}],
        station_allowlist: ["ZUUU"], station_exclusions: [], station_probation: [],
        station_probation_waivers: [], station_probation_holds: [], auto_barred: []
      }},
      obs_vs_fc_shift_lane: {{
        by_station: {{
          ZUUU: {{
            entries: 6, settled_entries: 6, wins: 4, cost_usdc: 12, pnl_usdc: 4,
            order_truth_n: 6, order_truth_diff_sum_c: 3.6, order_truth_sq_sum_c: 6.2, order_truth_min_c: -1, order_truth_max_c: 2,
            order_truth_by_day: [
              ["2026-12-12", 2, 2.4, 3.2, 1.0, 1.4],
              ["2026-12-18", 2, 1.0, 2.2, -0.5, 1.5],
              ["2026-12-22", 2, 0.2, 0.08, -0.1, 0.3]
            ]
          }}
        }}
      }},
      seb_edge_stop_lane: {{ by_station: {{}} }},
      stage_hit_rate_daily: {{
        available: true, default_slot: "tau_050", default_edition: "d15", window_order: ["d3","d7","d15"],
        editions: {{
          d3: {{ key:"d3", label:"3天", window_days:3, station_days:3, event_days:3, slots:[mkSlot(d3Dates, -0.10, 0.42, 0.92, 0.78, 3, d15Tuples.slice(-3))] }},
          d7: {{ key:"d7", label:"7天", window_days:7, station_days:7, event_days:7, slots:[mkSlot(d7Dates, +0.18, 0.65, 0.74, 0.95, 7, d15Tuples.slice(-7))] }},
          d15: {{ key:"d15", label:"15天", window_days:15, station_days:15, event_days:15, slots:[mkSlot(d15Dates, +0.28, 0.72, 0.68, 1.02, 15, d15Tuples)] }}
        }}
      }}
    }});
    // Unset localStorage must default to d15
    const hDef = ctx.__live();
    if (!hDef.includes("均值偏差（15天）") || !hDef.includes("方差与分歧（15天）") || !hDef.includes("+0.28°")) {{
      throw new Error("default window without localStorage should be d15");
    }}
    store["shr-window-days"] = "d3";
    const h3 = ctx.__live();
    if (!h3.includes("均值偏差（3天）") || !h3.includes("方差与分歧（3天）")) throw new Error("missing d3 group headers");
    if (!h3.includes("↓-0.38") || !h3.includes("↓-0.30") || !h3.includes("↑+0.24") || !h3.includes("↓-0.24")) {{
      throw new Error("missing expected d3 vs d15 trend arrows on P1 bias/MAE, spread, sigma_fut");
    }}
    if (!h3.includes("↓-0.5") || !h3.includes("↓-0.52")) {{
      throw new Error("missing expected d3 vs cumulative trend arrows on order offset & variance");
    }}
    store["shr-window-days"] = "d15";
    const h15 = ctx.__live();
    if (!h15.includes("均值偏差（15天）") || !h15.includes("方差与分歧（15天）") || !h15.includes("+0.28°")) {{
      throw new Error("d15 window switch did not update headers or P1 bias value");
    }}
    // Placeholder regression: when stage_hit_rate_daily is unavailable/recomputing,
    // keep 三线真值命中 & 三线分布 LS columns visible with aligned thead/tbody/tfoot column counts.
    ctx.__setD({{ stage_hit_rate_daily: {{ available: false }} }});
    const hPending = ctx.__live();
    if (!hPending.includes("三线真值命中（重算中…）") || !hPending.includes("三线分布 LS（重算中…）")) {{
      throw new Error("missing placeholder group headers when stage_hit_rate_daily is unavailable");
    }}
    for (const col of [">P0<", ">P_seb<", ">P1<", ">P0_LS<", ">P_seb_LS<", ">P1_LS<"]) {{
      if (!hPending.includes(col)) throw new Error("missing placeholder column " + col);
    }}
    const gateTbl = hPending.slice(hPending.indexOf('<table class="lc-gate-tbl'));
    const colHeadRow = gateTbl.match(/<thead><tr>.*?<\\/tr><tr>(.*?)<\\/tr><\\/thead>/s);
    const bodyRow = gateTbl.match(/<tbody><tr[^>]*>(.*?)<\\/tr><\\/tbody>/s);
    const footRow = gateTbl.match(/<tfoot><tr>(.*?)<\\/tr><\\/tfoot>/s);
    const thCount = (colHeadRow[1].match(/<th\\b/g) || []).length;
    const tdCount = (bodyRow[1].match(/<td\\b/g) || []).length;
    const tfCount = (footRow[1].match(/<td\\b/g) || []).length;
    if (thCount !== tdCount || thCount !== tfCount) {{
      throw new Error(`placeholder column mismatch: th=${{thCount}} td=${{tdCount}} tf=${{tfCount}}`);
    }}
    // Regression guard for benign Stage-B rescue pullback vs genuine Stage-B regression:
    // - ZHHH: P0_LS=2.88 -> P_seb_LS=0.77 -> P1_LS=1.24 (keeps 78% of P_seb gain over P0, not tail-high) => suppressed
    // - RJTT: P0_LS=0.90 -> P_seb_LS=0.80 -> P1_LS=1.35 (worse than both P0 and P_seb) => flagged as P1比P_seb劣化
    const mkP = ls => Math.exp(-ls);
    const benignTuples = [[0,0,1,1,mkP(2.88),mkP(0.77),mkP(1.24)],[1,0,1,1,mkP(2.88),mkP(0.77),mkP(1.24)],[2,0,1,1,mkP(2.88),mkP(0.77),mkP(1.24)]];
    const badTuples = [[0,1,1,0,mkP(0.90),mkP(0.80),mkP(1.35)],[1,1,1,0,mkP(0.90),mkP(0.80),mkP(1.35)],[2,1,1,0,mkP(0.90),mkP(0.80),mkP(1.35)]];
    const okTuples = [[0,1,1,1,mkP(0.85),mkP(0.80),mkP(0.80)],[1,1,1,1,mkP(0.85),mkP(0.80),mkP(0.80)],[2,1,1,1,mkP(0.85),mkP(0.80),mkP(0.80)]];
    ctx.__setD({{
      live_readiness: {{
        available: true,
        stations: [
          {{station:"ZHHH", station_label:"武汉", archetype:"G1_BASIN_VALLEY_FOG"}},
          {{station:"RJTT", station_label:"东京", archetype:"G2_MARINE_STRATUS_COAST"}},
          {{station:"ZUUU", station_label:"成都", archetype:"G1_BASIN_VALLEY_FOG"}}
        ],
        station_allowlist: ["ZHHH","RJTT","ZUUU"], station_exclusions: [], station_probation: [],
        station_probation_waivers: [], station_probation_holds: [], auto_barred: []
      }},
      stage_hit_rate_daily: {{
        available: true, default_slot: "tau_050", default_edition: "d3", window_order: ["d3"],
        editions: {{
          d3: {{
            key:"d3", label:"3天", window_days:3, station_days:9, event_days:3,
            slots:[{{
              key:"tau_050", label:"正午 τ≤0.50", short:"τ≤0.50", tau:0.50, dates:d3Dates,
              summary:{{station_days:9, event_days:3, median_tau:0.48, p0_hit:0.5, pseb_hit:0.8, p1_hit:0.7, p0_prob:0.4, pseb_prob:0.6, p1_prob:0.55}},
              daily:[], cluster_daily:{{}},
              stations:[
                {{station:"ZHHH", label:"武汉", cluster:"C2_BASIN", n:3, p1_err_n:3, p1_bias_c:0.05, p1_mae_c:0.40}},
                {{station:"RJTT", label:"东京", cluster:"C1_COAST", n:3, p1_err_n:3, p1_bias_c:0.05, p1_mae_c:0.40}},
                {{station:"ZUUU", label:"成都", cluster:"C2_BASIN", n:3, p1_err_n:3, p1_bias_c:0.05, p1_mae_c:0.40}}
              ],
              station_daily:{{ ZHHH: benignTuples, RJTT: badTuples, ZUUU: okTuples }}
            }}]
          }}
        }}
      }}
    }});
    store["shr-window-days"] = "d3";
    const hPullback = ctx.__live();
    const issueHtml = hPullback.split("lc-issue-list")[1].split("lc-legend")[0];
    if (issueHtml.includes("ZHHH")) {{
      throw new Error("benign Stage-B rescue pullback on ZHHH should not appear in Top-5 problem list");
    }}
    if (!issueHtml.includes("RJTT") || !hPullback.includes("P1比P_seb劣化 +0.55")) {{
      throw new Error("genuine Stage-B regression on RJTT must still be flagged");
    }}
    // Disabled Vercel publish must omit badge & health alerts
    ctx.__setD({{ vercel_publish_health: {{ available: true, health: "disabled", status: "disabled", reading: "已关闭" }} }});
    if (ctx.vercelPublishBadge && ctx.vercelPublishBadge() !== "") {{
      throw new Error("disabled vercel_publish_health should suppress top badge");
    }}
    console.log("LR_OK");
    """
    proc3 = subprocess.run(["node", "-e", lr_runner], text=True, capture_output=True, check=False)
    assert proc3.returncode == 0 and "LR_OK" in proc3.stdout, proc3.stderr


def test_vercel_publish_disabled_status_is_silent(monkeypatch, tmp_path) -> None:
    """When Vercel publish is explicitly disabled, backend health must report disabled with zero alerts."""
    status_file = tmp_path / "vercel_dashboard_publish_status.json"
    status_file.write_text(
        json.dumps({"status": "disabled", "note": "Vercel 线上看板发布已关闭"}, ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(C, "VERCEL_PUBLISH_STATUS_FILE", status_file)
    health = C._vercel_publish_health()
    assert health["status"] == "disabled"
    assert health["health"] == "disabled"
    assert health["reading"] == "已关闭"
    assert C._vercel_publish_health_alerts(health) == []
