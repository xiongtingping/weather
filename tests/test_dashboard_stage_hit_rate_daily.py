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
    lineage = {
        "p0_root_checkpoint_id": p0_ckpt,
        "mos_bayes_update_json": json.dumps(upd),
    }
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


def test_collect_stage_hit_rate_daily_selects_by_true_seb_tau_and_charter255_edition(
    tmp_path, monkeypatch
) -> None:
    """Verify Fix 1 (Charter 255 current-gen vs all-history isolation) & Fix 2 (exact seb_bayes_p1.tau <= target_tau)."""
    monkeypatch.setattr(C, "SECTION_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(C, "_now", lambda: datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(
        C, "_resolve_active_seb_generation", lambda: ("p0_seb_bayes_v36_1_sbv2_nextgen", "v36_1_sbv2")
    )

    conn = _make_conn()
    conn.executemany(
        "INSERT INTO basket_station_day_settlement_label VALUES (?,?,?,?)",
        [
            ("ZSQD", "2026-12-18", 1, "5°C"),   # old v27 (4th oldest -> excluded by recent3!)
            ("ZSQD", "2026-12-20", 1, "6°C"),   # v31 (3rd most recent -> included in recent3)
            ("ZSQD", "2026-12-21", 1, "7°C"),   # v34 (2nd most recent -> included in recent3)
            ("ZSQD", "2026-12-23", 1, "8°C"),   # v36.1_sbv2 (1st most recent -> included in recent3 & current)
        ],
    )
    # On 2026-12-23 at ZSQD:
    # - Astronomical solar noon (~03:47Z) only reached SEB thermal tau = 0.36 (where P_seb/P1 still guessed 7°C)
    # - True thermal tau = 0.49 arrived at 04:35Z (where P_seb/P1 updated to 8°C!)
    # - Afternoon tau = 0.63 arrived at 05:35Z
    solar_noon_zsqd = C._solar_utc_for_tau(36.266, 120.374, "2026-12-23", 0.50)
    _insert_pair(
        conn,
        env_id="e-zsqd-old-v27",
        p0_ckpt="ck-z0",
        station="ZSQD",
        day="2026-12-18",
        dec_utc="2026-12-18T04:20:00Z",
        p0_probs={"4°C": 0.2, "5°C": 0.8},
        pseb_probs={"4°C": 0.8, "5°C": 0.2},
        p1_probs={"4°C": 0.8, "5°C": 0.2},
        tau=0.47,
        seb_version="p0_seb_bayes_v27",
    )
    _insert_pair(
        conn,
        env_id="e-zsqd-v31",
        p0_ckpt="ck-zl",
        station="ZSQD",
        day="2026-12-20",
        dec_utc="2026-12-20T04:20:00Z",
        p0_probs={"5°C": 0.2, "6°C": 0.8},
        pseb_probs={"5°C": 0.3, "6°C": 0.7},
        p1_probs={"5°C": 0.25, "6°C": 0.75},
        tau=0.48,
        seb_version="p0_seb_bayes_v31",
    )
    _insert_pair(
        conn,
        env_id="e-zsqd-v34",
        p0_ckpt="ck-z34",
        station="ZSQD",
        day="2026-12-21",
        dec_utc="2026-12-21T04:25:00Z",
        p0_probs={"6°C": 0.6, "7°C": 0.4},
        pseb_probs={"6°C": 0.2, "7°C": 0.8},
        p1_probs={"6°C": 0.2, "7°C": 0.8},
        tau=0.48,
        seb_version="p0_seb_bayes_v34",
    )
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
        seb_version="p0_seb_bayes_v36_1_sbv2_nextgen",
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
        seb_version="p0_seb_bayes_v36_1_sbv2_nextgen",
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
        seb_version="p0_seb_bayes_v36_1_sbv2_nextgen",
    )

    out = C.collect_stage_hit_rate_daily(conn, days=15)
    assert out["available"] is True
    assert out["default_edition"] == "recent3"
    assert out["recent_versions"] == [
        "p0_seb_bayes_v31",
        "p0_seb_bayes_v34",
        "p0_seb_bayes_v36_1_sbv2_nextgen",
    ]
    assert out["active_seb_version"] == "p0_seb_bayes_v36_1_sbv2_nextgen"

    # Default top-level slots & editions['recent3'] contain the 3 most recent settled versions (v31, v34, v36.1),
    # automatically dropping the 4th-oldest version (v27 on 2026-12-18)!
    rec3_ed = out["editions"]["recent3"]
    assert rec3_ed["station_days"] == 3
    s50_top = next(s for s in out["slots"] if s["key"] == "tau_050")
    assert s50_top["summary"]["station_days"] == 3
    assert s50_top["summary"]["pseb_hit"] == 1.0
    assert s50_top["summary"]["p1_hit"] == 1.0

    # editions['current'] ONLY contains 2026-12-23 (1 station-day),
    # AND picked the true thermal tau=0.49 frame (P_seb & P1 HIT 8°C!) instead of solar-noon tau=0.36!
    cur_ed = out["editions"]["current"]
    assert cur_ed["station_days"] == 1
    assert cur_ed["legacy_versions_count"] == 0
    s50_cur = next(s for s in cur_ed["slots"] if s["key"] == "tau_050")
    assert s50_cur["summary"]["station_days"] == 1
    assert s50_cur["summary"]["median_tau"] == 0.49
    assert s50_cur["summary"]["p0_hit"] == 0.0
    assert s50_cur["summary"]["pseb_hit"] == 1.0
    assert s50_cur["summary"]["p1_hit"] == 1.0

    # tau_040 in current picked the tau=0.36 frame (since 0.49 > 0.40)
    s40_cur = next(s for s in cur_ed["slots"] if s["key"] == "tau_040")
    assert s40_cur["summary"]["median_tau"] == 0.36
    assert s40_cur["summary"]["p1_hit"] == 0.0

    # editions['all'] includes all 4 versions (v27, v31, v34, v36.1) with legacy count = 3
    all_ed = out["editions"]["all"]
    assert all_ed["station_days"] == 4
    assert all_ed["legacy_versions_count"] == 3
    assert set(all_ed["versions_seen"]) == {
        "p0_seb_bayes_v27",
        "p0_seb_bayes_v31",
        "p0_seb_bayes_v34",
        "p0_seb_bayes_v36_1_sbv2_nextgen",
    }


def test_frontend_stage_hit_rate_renders_and_parses(tmp_path) -> None:
    html = C.HTML_TEMPLATE
    assert "function stageHitRatePanel()" in html
    assert "D.stage_hit_rate_daily" in html
    assert "stage_hit_rate_daily:" in html or '"stage_hit_rate_daily"' in html
    assert "data-shr-slot" in html
    assert "data-shr-edition" in html
    assert "data-lc-shr-edition" in html
    assert "data-shr-scope" in html
    assert "data-shr-metric" in html
    assert "data-lc-shr-slot" in html
    assert "shrJumpToStation" in html
    assert "三线真值命中" in html
    assert "shrRecent3OfStation" in html
    assert "shrDeltaBadge" in html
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

    // Test editions: default recent3 populated + Day-0 empty current-gen banner + switching to all-history legacy notice
    const edPayload = Object.assign({{}}, D.stage_hit_rate_daily, {{
      default_edition: "recent3",
      active_seb_version: "p0_seb_bayes_v36_1_sbv2_nextgen",
      editions: {{
        recent3: {{
          key: "recent3",
          label: "最近3版（v32_1 / v34 / v35）",
          seb_version: "",
          versions_seen: ["p0_seb_bayes_v32_1", "p0_seb_bayes_v34", "p0_seb_bayes_v35"],
          legacy_versions_count: 3,
          station_days: 96,
          event_days: 2,
          slots: D.stage_hit_rate_daily.slots,
          clusters: D.stage_hit_rate_daily.clusters,
          station_labels: D.stage_hit_rate_daily.station_labels
        }},
        current: {{
          key: "current",
          label: "仅现行版（v36_1_sbv2）",
          seb_version: "p0_seb_bayes_v36_1_sbv2_nextgen",
          versions_seen: [],
          legacy_versions_count: 0,
          station_days: 0,
          event_days: 0,
          slots: [{{key: "tau_050", label: "正午 τ=0.50", short: "τ=0.50", tau: 0.50, desc: "SEB 热力升温进度 τ≤0.50", dates: [], summary: {{station_days: 0, event_days: 0}}, daily: [], cluster_daily: {{}}, stations: [], station_daily: {{}}}}],
          clusters: [],
          station_labels: {{}}
        }},
        all: {{
          key: "all",
          label: "全部历史（含旧版 2 版）",
          seb_version: "",
          versions_seen: ["p0_seb_bayes_v31", "p0_seb_bayes_v34"],
          legacy_versions_count: 2,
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
    const outRec3 = stageHitRateRenderInner(edPayload);
    if (!outRec3.includes("最近3版") || !outRec3.includes("<svg")) {{
      throw new Error("default recent3 render missing svg");
    }}
    SHR_STATE.edition = "current";
    const outCur0 = stageHitRateRenderInner(edPayload);
    if (!outCur0.includes("宪章 255 代际隔离") || !outCur0.includes("data-shr-set-edition")) {{
      throw new Error("empty current edition banner missing");
    }}
    SHR_STATE.edition = "all";
    const outAllEd = stageHitRateRenderInner(edPayload);
    if (!outAllEd.includes("宪章 255 历史回溯提示") || !outAllEd.includes("<svg")) {{
      throw new Error("all-history legacy notice or svg missing");
    }}
    console.log("OK");
    """
    proc2 = subprocess.run(["node", "-e", clean_runner], text=True, capture_output=True, check=False)
    assert proc2.returncode == 0 and "OK" in proc2.stdout, proc2.stderr
