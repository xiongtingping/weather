"""Verify explicit frontend display of AURO_IFS (Aurora 0.25° AI) and WN3_0P05 (WeatherNext 3 5km)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.dashboard_source import DASHBOARD_ASSETS_DIR, read_dashboard_html_template

ROOT = Path(__file__).resolve().parents[1]


def test_assets_define_explicit_labels_badges_and_styles_for_new_ai_models() -> None:
    html = read_dashboard_html_template(ROOT)
    assert 'AURO_IFS:"Aurora 0.25° AI"' in html
    assert 'WN3_0P05:"WeatherNext 3 (5km)"' in html
    assert "NOAA_MLWP_AURO_IFS_025" in html
    assert "GOOGLE_WN3_0P05_STAT_MEAN" in html
    assert ".pill.det-ai-auro" in html
    assert ".pill.det-ai-wn3" in html
    assert ".sd-det.sd-det-ai-auro" in html
    assert ".sd-det.sd-det-ai-wn3" in html
    # No stale hardcoded "11 家纯原生确定性" copy left in pipeline metadata.
    assert "11 家纯原生确定性" not in html


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
def test_new_ai_models_render_gracefully_pre_refit_and_auto_light_up_live() -> None:
    node_script = r"""
const fs = require("fs");
const vm = require("vm");
const base = process.argv[1];
const src3 = fs.readFileSync(base + "/app_03_health_and_sections.js", "utf8");
const src4 = fs.readFileSync(base + "/app_04_calibration_charts.js", "utf8");
const src5 = fs.readFileSync(base + "/app_05_station_day_core.js", "utf8");

const sandbox = {
  D: {
    model_version_scope: { p0_ngr_rule: "p0_ngr_v14" },
    p0_ngr: {
      available: true, rule: "p0_ngr_v14", n_days: 60, fitted_at_utc: "2026-12-22T07:52:58Z",
      det_products: ["AIFS","IFS_HRES","GFS","AIGFS","GDPS","ICON_GLOBAL","UKMO_GLOBAL","AURO_IFS"],
      regional_products: ["HRRR","NBM","ICON_EU","MSM"],
      all_det_products: ["AIFS","IFS_HRES","GFS","AIGFS","GDPS","ICON_GLOBAL","UKMO_GLOBAL","AURO_IFS","HRRR","NBM","ICON_EU","MSM"],
      bias: { AIFS: 0.2, AURO_IFS: 1.38, MSM: -0.1 },
      fleet_mae: { AIFS: 1.05, AURO_IFS: 1.1125, MSM: 1.0349 },
      station_bias_counts: { AIFS: 49, AURO_IFS: 47, MSM: 3 },
      det_band_offset: { AURO_IFS: { near: 0.05, far: 0.12 } },
      inv_mae_power: 2.0, sflux_stations: ["ZUUU","KDEN"], fleet: {},
      theta: { w_prec: 0.12 }, families: ["IFS"],
      walk_forward: { verdict: "PASS", logscore: { delta: -0.072 } },
    },
    regional: {
      lanes: [
        { system_id: "NOAA_MLWP_AURO_IFS_025", label: "Aurora IFS 0.25° AI（P0）", region: "全球", station_count: 49, roster_count: 49, row_count: 43999, health: "green", last_capture_age_hours: 1.2, run_age_hours: 9.5 },
        { system_id: "GOOGLE_WN3_0P05_STAT_MEAN", label: "WeatherNext 3 0.05° 站点头（P0）", region: "全球", station_count: 49, roster_count: 49, row_count: 1200, health: "green", last_capture_age_hours: 0.4, run_age_hours: 6.5 }
      ],
      stations: {}, verdicts: [], readiness: [], calibration: {}
    },
    regional_usage: { p0_fusion_excluded: {}, p1_feature_systems: {} }
  },
  SD: { station: "KDEN", data: { unit: "C", timezone: "America/Denver", days: [] } },
  SD_COL: { P0: "#58a6ff", DET: "#f59e0b" },
  document: { body: null, addEventListener: () => {} },
  h: s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]),
  attr: s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]),
  sdEsc: s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]),
  sdN: (v, d=2) => v == null ? "—" : Number(v).toFixed(d),
  sdSg: (v, d=2) => v == null ? "—" : (Number(v)>=0?"+":"") + Number(v).toFixed(d),
  sdLocal: (t) => String(t || "").slice(11, 16),
  sdAgeSpan: () => "",
  sdTrendBadge: () => "",
  sdFoldRecent: (_id, _t, body) => body || "",
  sdChainCard: (o) => (o.sub || "") + (o.body || ""),
  sdModelCard: (o) => (o.sub || "") + (o.body || ""),
  hours: (v) => v == null ? "—" : `${Number(v).toFixed(1)}h前`,
  whenZ: (v) => String(v || "—"),
  withEv: () => "",
  curP0Rule: () => "p0_ngr_v14",
  famJia: () => "6 家",
  ngrFamilyWeights: () => ({}),
  ngrFWeight: () => 0.3,
  Date, Math, Number, String, Object, Array, Set, Map, JSON, RegExp, Error, isFinite, isNaN, parseFloat, parseInt, console
};
vm.runInNewContext(src4 + "\n" + src3 + "\n" + src5, sandbox);

// Case A: AURO_IFS live, WN3_0P05 collecting & pending refit
const htmlA = sandbox.ngrDeterministicSection();

// Case B: Both AURO_IFS and WN3_0P05 live in p0_ngr_fit.json
sandbox.D.p0_ngr.det_products.push("WN3_0P05");
sandbox.D.p0_ngr.all_det_products.push("WN3_0P05");
sandbox.D.p0_ngr.fleet_mae.WN3_0P05 = 0.85;
sandbox.D.p0_ngr.bias.WN3_0P05 = -0.37;
sandbox.D.p0_ngr.station_bias_counts.WN3_0P05 = 49;
const htmlB = sandbox.ngrDeterministicSection();

// Collector board
const regHtml = sandbox.regionalBoard();

// Station-day P0 deterministic table
const sdTableHtml = sandbox.sdNgrDetTable(
  { event_date: "2026-12-22", unit: "C", deterministic: { systems: [] } },
  { rule: "p0_ngr_v14", state: "SERVED", f_c: 15.0, mu_c: 15.1, sd_c: 0.9, z: 0.2,
    deterministic: { AURO_IFS: 14.5, WN3_0P05: 15.2, AIFS: 14.8 },
    deterministic_runs: { AURO_IFS: "2026-12-21T12:00:00Z", WN3_0P05: "2026-12-21T18:00:00Z", AIFS: "2026-12-21T12:00:00Z" },
    det_active_products: ["AURO_IFS", "WN3_0P05", "AIFS"],
    det_offsets: { AURO_IFS: 0.4, WN3_0P05: -0.1, AIFS: 0.2 },
    det_l1_terrain: { AURO_IFS: 0.1, WN3_0P05: 0.0, AIFS: 0.1 },
    det_l2_bias: { AURO_IFS: 0.3, WN3_0P05: -0.1, AIFS: 0.1 }
  }
);

// Station-day forecast chip card
const sdCardHtml = sandbox.sdDeterministic(
  {
    event_date: "2026-12-22", unit: "C",
    stages: { P0: { model_center_c: 15.0, ngr: {
      rule: "p0_ngr_v14", f_c: 15.0, mu_c: 15.1,
      det_active_products: ["AURO_IFS", "WN3_0P05", "AIFS"],
      det_scope_products: ["AURO_IFS", "WN3_0P05", "AIFS"],
      deterministic: { AURO_IFS: 14.5, WN3_0P05: 15.2, AIFS: 14.8 },
      deterministic_runs: { AURO_IFS: "2026-12-21T12:00:00Z", WN3_0P05: "2026-12-21T18:00:00Z", AIFS: "2026-12-21T12:00:00Z" },
      det_offsets: { AURO_IFS: 0.4, WN3_0P05: -0.1, AIFS: 0.2 },
      det_l1_terrain: { AURO_IFS: 0.1, WN3_0P05: 0.0, AIFS: 0.1 },
      det_l2_bias: { AURO_IFS: 0.3, WN3_0P05: -0.1, AIFS: 0.1 }
    }}},
    deterministic: {
      f: { f_c: 15.0, raw_median_c: 14.8, n_systems: 3, computed_at_utc: "2026-12-21T20:00:00Z" },
      systems: [
        { product: "AURO_IFS", system_id: "NOAA_MLWP_AURO_IFS_025", in_f: true, tmax_c: 14.5, run_init_utc: "2026-12-21T12:00:00Z", knowable_at_utc: "2026-12-21T22:00:00Z", runs: [] },
        { product: "WN3_0P05", system_id: "GOOGLE_WN3_0P05_STAT_MEAN", in_f: true, tmax_c: 15.2, run_init_utc: "2026-12-21T18:00:00Z", knowable_at_utc: "2026-12-22T01:00:00Z", runs: [] },
        { product: "AIFS", system_id: "ECMWF_AIFS_SINGLE_POINT", in_f: true, tmax_c: 14.8, run_init_utc: "2026-12-21T12:00:00Z", knowable_at_utc: "2026-12-21T18:00:00Z", runs: [] },
      ]
    }
  },
  true
);

console.log(JSON.stringify({ htmlA, htmlB, regHtml, sdTableHtml, sdCardHtml }));
"""
    done = subprocess.run(
        ["node", "-e", node_script, str(DASHBOARD_ASSETS_DIR)],
        capture_output=True, text=True, timeout=30,
    )
    assert done.returncode == 0, done.stderr
    res = json.loads(done.stdout)

    # Case A: AURO_IFS live, WN3_0P05 gracefully pending refit while collecting
    html_a = res["htmlA"]
    assert "Aurora 0.25° AI" in html_a and "WeatherNext 3 (5km)" in html_a
    assert "在服 P0" in html_a and "采集中 · 待首轮重拟" in html_a
    assert "MAE 1.11°C" in html_a and "47 站" in html_a
    assert "det-ai-auro" in html_a and "det-ai-wn3" in html_a
    assert "仅 RJTT/RKPK/RCSS" in html_a

    # Case B: Both live — WN3_0P05 auto-lights up with live MAE and zero pending tag
    html_b = res["htmlB"]
    assert "MAE 0.85°C" in html_b and "49 站" in html_b
    assert "待首轮重拟" not in html_b and "待接入" not in html_b

    # Collector board highlights both AI lanes
    assert "det-ai-auro" in res["regHtml"] and "det-ai-wn3" in res["regHtml"]

    # Station-day P0 breakdown table + forecast chip cards highlight both AI models
    assert "det-row-auro" in res["sdTableHtml"] and "det-row-wn3" in res["sdTableHtml"]
    assert "Aurora 0.25° AI" in res["sdTableHtml"] and "WeatherNext 3 (5km)" in res["sdTableHtml"]
    assert "sd-det-ai-auro" in res["sdCardHtml"] and "sd-det-ai-wn3" in res["sdCardHtml"]
    assert "9 家全球原生" in res["sdCardHtml"]
