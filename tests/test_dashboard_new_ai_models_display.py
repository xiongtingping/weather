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
    assert ".sd-wbar.sd-wbar-wn3" in html
    assert ".ngr-ai-inline" in html
    assert 'GOOGLE_WN3: "WeatherNext 3 集合"' in html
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
      ens_band_offset: { ECMWF: { near: 0.01, far: 0.02 } },
      inv_mae_power: 2.0, sflux_stations: ["ZUUU","KDEN"], fleet: {},
      theta_dim: 29,
      theta: {
        beta_ECMWF: 0.3, beta_ECMWF_AIFS: 0.2, beta_NOAA_GEFS: 0.0,
        beta_NOAA_AIGEFS: -0.1, beta_DWD_ICON_EPS: 0.1, beta_ECCC_GEM: -0.2,
        w0: 0.35, w1: -0.05, w_prec: 0.12,
      },
      families: ["ECMWF","ECMWF_AIFS","NOAA_GEFS","NOAA_AIGEFS","DWD_ICON_EPS","ECCC_GEM"],
      walk_forward: { verdict: "PASS", logscore: { delta: -0.072 } },
    },
    single_system_width: {
      available: true,
      summary: [
        { label: "ECMWF IFS", system_id: "ECMWF_IFS_ENS_OPEN_PF50", lead: "h12_24", stations: 49, member_spread_c: 0.82, factor_median: 1.15, factor_p10: 0.9, factor_p90: 1.4, residual_sigma_c: 0.95, rmse_c: 0.98, over_confident_share: 0.62 }
      ],
      rows: [],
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
  window: {},
  document: { body: null, addEventListener: () => {} },
  h: s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]),
  attr: s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]),
  sdEsc: s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]),
  sdN: (v, d=2) => v == null ? "—" : Number(v).toFixed(d),
  sdSg: (v, d=2) => v == null ? "—" : (Number(v)>=0?"+":"") + Number(v).toFixed(d),
  sdPc: (v, d=1) => v == null ? "—" : (Number(v) * 100).toFixed(d) + "%",
  pctS: (v) => v == null ? "—" : (Number(v) * 100).toFixed(0) + "%",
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
  Date, Math, Number, String, Object, Array, Set, Map, JSON, RegExp, Error, isFinite, isNaN, parseFloat, parseInt, console
};
vm.runInNewContext(src4 + "\n" + src3 + "\n" + src5, sandbox);

// Case A (6-family pre-refit): AURO_IFS live, WN3_0P05 collecting & pending refit
const htmlA = sandbox.ngrDeterministicSection();
const wt6Html = sandbox.ngrWeightsSection();
const ssw6Html = sandbox.singleSystemWidth();

// Case B (7-family live): Both AURO_IFS and WN3_0P05 live + GOOGLE_WN3 promoted to 7th Ensemble Family
sandbox.D.p0_ngr.det_products.push("WN3_0P05");
sandbox.D.p0_ngr.all_det_products.push("WN3_0P05");
sandbox.D.p0_ngr.fleet_mae.WN3_0P05 = 0.76;
sandbox.D.p0_ngr.bias.WN3_0P05 = 0.21;
sandbox.D.p0_ngr.station_bias_counts.WN3_0P05 = 49;
sandbox.D.p0_ngr.families.push("GOOGLE_WN3");
sandbox.D.p0_ngr.theta_dim = 30;
sandbox.D.p0_ngr.theta.beta_GOOGLE_WN3 = 2.282;
sandbox.D.p0_ngr.ens_band_offset.GOOGLE_WN3 = { near: -0.02, far: 0.03 };
sandbox.D.single_system_width.summary.push({
  label: "GOOGLE_WN3", system_id: "GOOGLE_WN3_0P05_STAT_MEAN", lead: "h12_24", stations: 49,
  member_spread_c: 0.74, factor_median: 1.02, factor_p10: 0.85, factor_p90: 1.25, residual_sigma_c: 0.78, rmse_c: 0.81, over_confident_share: 0.51
});
const htmlB = sandbox.ngrDeterministicSection();
const wt7Html = sandbox.ngrWeightsSection();
const ssw7Html = sandbox.singleSystemWidth();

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
    det_l2_bias: { AURO_IFS: 0.3, WN3_0P05: -0.1, AIFS: 0.1 },
    det_mae: { AURO_IFS: 1.11, WN3_0P05: 0.76, AIFS: 1.03 },
    det_weights: { AURO_IFS: 0.21, WN3_0P05: 0.49, AIFS: 0.30 },
    det_weight_mode: "inv_mae",
    det_inv_mae_power: 2,
    det_weight_meta: {
      AURO_IFS: { source: "inv_mae", mae_c: 1.11, mae_source: "station", mae_eff_c: 1.35, lsm_w: 0.68, age_hours: 6.0, age_mult: 0.92, reg_mult: 1.0 },
      WN3_0P05: { source: "inv_mae", mae_c: 0.76, mae_source: "station", mae_eff_c: 0.76, lsm_w: 1.0, age_hours: 2.0, age_mult: 1.0, reg_mult: 1.0 },
      AIFS: { source: "inv_mae", mae_c: 1.03, mae_source: "fleet", mae_eff_c: 1.03, lsm_w: 1.0, age_hours: 4.0, age_mult: 0.97, reg_mult: 1.0 }
    }
  }
);

// Station-day P0 ensemble models table with GOOGLE_WN3 in family_moments
const sdModelsHtml = sandbox.sdModels({
  event_date: "2026-12-22", unit: "C",
  deterministic: { systems: [{ product: "WN3_0P05", system_id: "GOOGLE_WN3_0P05_STAT_MEAN", run_init_utc: "2026-12-22T00:00:00Z" }] },
  stages: {
    P0: {
      decided_at_utc: "2026-12-22T07:00:00Z", version: "p0_ngr_v14", lead_bucket: "h00_12", season_bin: "TROUGH",
      model_center_c: 15.1, model_envelope: ["14°C", "16°C"], width: { lambda: 1.0, seated: 7, hours_to_settlement: 10 },
      models: [
        { system_id: "ECMWF_IFS_ENS_OPEN_PF50", family: "ECMWF", seated: true, run_init_utc: "2026-12-22T00:00:00Z", lead_bucket: "h00_12", calibrated_centre_c: 14.9, raw: { members: 50, mode: "15°C", mode_p: 0.4 }, stats: { mode: "15°C", mode_p: 0.42 }, weight: 0.2 }
      ],
      ngr: {
        rule: "p0_ngr_v14", state: "SERVED", f_c: 15.0, mu_c: 15.1, sd_c: 0.8, z: 0.1,
        family_moments: { ECMWF: [14.9, 0.9], GOOGLE_WN3: [15.2, 0.72] },
        deterministic: { WN3_0P05: 15.2 }, deterministic_runs: { WN3_0P05: "2026-12-22T00:00:00Z" }, det_active_products: ["WN3_0P05"],
      }
    }
  }
});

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

console.log(JSON.stringify({ htmlA, htmlB, wt6Html, wt7Html, ssw6Html, ssw7Html, regHtml, sdTableHtml, sdModelsHtml, sdCardHtml }));
"""
    done = subprocess.run(
        ["node", "-e", node_script, str(DASHBOARD_ASSETS_DIR)],
        capture_output=True, text=True, timeout=30,
    )
    assert done.returncode == 0, done.stderr
    res = json.loads(done.stdout)

    # Case A (6-family pre-refit): AURO_IFS live, WN3_0P05 gracefully pending refit while collecting
    html_a = res["htmlA"]
    assert "Aurora 0.25° AI" in html_a and "WeatherNext 3 (5km)" in html_a
    assert "在服 P0" in html_a and "采集中 · 待首轮重拟" in html_a
    assert "MAE 1.11°C" in html_a and "47 站" in html_a
    assert "det-ai-auro" in html_a and "det-ai-wn3" in html_a
    assert "仅 RJTT/RKPK/RCSS" in html_a

    # Hero Weights Card (6-family pre-refit): clean 6 families, no NaN, inline AI strip on right card
    wt6 = res["wt6Html"]
    assert "6 套原生集合家族权重" in wt6
    assert "NaN" not in wt6
    assert "β 2.282" not in wt6
    assert "Phase 2 首轮" in wt6
    assert "ngr-ai-inline" in wt6 and "Aurora 0.25° AI · 在服 MAE 1.11°C" in wt6

    # Single-System Width Calibration: clarifies single-member det vs GOOGLE_WN3 64-member spread
    assert "Aurora 0.25° AI" in res["ssw6Html"] and "64 成员 5km" in res["ssw6Html"]

    # Case B (7-family live): GOOGLE_WN3 auto-lights up across weights card, det leaderboard, spread & station-day
    html_b = res["htmlB"]
    assert "MAE 0.76°C" in html_b and "49 站" in html_b and "第 7 集合家族" in html_b
    assert "待首轮重拟" not in html_b and "待接入" not in html_b

    wt7 = res["wt7Html"]
    assert "7 套原生集合家族权重" in wt7
    assert "WeatherNext 3 集合" in wt7 and "AI · 5km · 64成员" in wt7
    assert "sd-wbar-wn3" in wt7 and "β 2.282" in wt7 and "第 7 集合家族在服" in wt7
    assert "Phase 2 首轮" not in wt7

    ssw7 = res["ssw7Html"]
    assert "WeatherNext 3 集合" in ssw7 and "det-row-wn3" in ssw7 and "AI · 5km · 64成员" in ssw7

    # Station-day ensemble table auto-renders GOOGLE_WN3 from real [mu, sd] array shape in family_moments
    sdm = res["sdModelsHtml"]
    assert "WeatherNext 3 集合" in sdm and "AI · 5km · 64成员" in sdm
    assert "sd-wbar-wn3" in sdm and "64 成员" in sdm and "det-row-wn3" in sdm
    assert "15.20°C" in sdm and "原 15.2" in sdm

    # Collector board & station-day deterministic views
    assert "det-ai-auro" in res["regHtml"] and "det-ai-wn3" in res["regHtml"]
    assert "det-row-auro" in res["sdTableHtml"] and "det-row-wn3" in res["sdTableHtml"]
    assert "Aurora 0.25° AI" in res["sdTableHtml"] and "WeatherNext 3 (5km)" in res["sdTableHtml"]
    assert "<th>MAE</th>" in res["sdTableHtml"] or "MAE</th>" in res["sdTableHtml"]
    assert "权重</th>" in res["sdTableHtml"] and "校准中心</th>" in res["sdTableHtml"]
    assert "sd-wbar" in res["sdTableHtml"] and "sd-wbar-wn3" in res["sdTableHtml"]
    assert "0.76°C" in res["sdTableHtml"] and "49.0%" in res["sdTableHtml"]
    assert "21.0%" in res["sdTableHtml"] and "lsm门控 68%" in res["sdTableHtml"]
    assert "全队" in res["sdTableHtml"]
    assert "sd-det-ai-auro" in res["sdCardHtml"] and "sd-det-ai-wn3" in res["sdCardHtml"]
    assert "9 家全球原生" in res["sdCardHtml"]
