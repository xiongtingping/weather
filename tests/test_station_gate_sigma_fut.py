"""Regression tests for v36 config parity and 站点闸门 Stage-A sigma_fut display."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def test_seb_bayes_p1_config_matches_live_mos_bayes_production_v36() -> None:
    seb_cfg = json.loads((ROOT / "config/trading/seb_bayes_p1_v1.json").read_text(encoding="utf-8"))
    mos_cfg = json.loads((ROOT / "config/trading/mos_bayes_production_v1.json").read_text(encoding="utf-8"))
    assert seb_cfg["posterior_version"] == mos_cfg["posterior_version"]
    assert seb_cfg["artifact_path"] == mos_cfg["seb_artifact_path"]
    assert seb_cfg["artifact_content_sha256"] == mos_cfg["seb_artifact_content_sha256"]


def test_station_gate_renders_sigma_fut_and_flags_unlocked_entropy_inversion() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")

    payload = {
        "live_readiness": {
            "available": True,
            "execution_mode": "production_live",
            "submission_paused": False,
            "contracts": {"live_submit_authorized": True},
            "station_allowlist": ["ZGGG", "ZGSZ", "KORD"],
            "station_probation": [],
            "station_exclusions": [],
            "station_probation_waivers": [],
            "station_probation_holds": [],
            "stations": [
                {
                    "station": "ZGGG",
                    "station_label": "广州",
                    "archetype": "G3_TROPICAL_CONVECTIVE",
                    "shape_spread_c": 1.03,
                    "shape_spread_sc4": 0.415,
                    "shape_spread_mult": 1.53,
                    "sigma_fut_c": 2.863,
                    "sigma_eff_c": 2.471,
                    "sigma_p0_c": 1.678,
                    "sigma_fut_p0_ratio": 1.706,
                    "seb_tau": 0.076,
                    "p_peak_locked": 0.091,
                },
                {
                    "station": "ZGSZ",
                    "station_label": "深圳",
                    "archetype": "G3_TROPICAL_CONVECTIVE",
                    "shape_spread_c": 1.06,
                    "shape_spread_sc4": 0.291,
                    "shape_spread_mult": 1.36,
                    "sigma_fut_c": 1.062,
                    "sigma_eff_c": 0.951,
                    "sigma_p0_c": 1.197,
                    "sigma_fut_p0_ratio": 0.887,
                    "seb_tau": 0.080,
                    "p_peak_locked": 0.005,
                },
                {
                    "station": "KORD",
                    "station_label": "芝加哥",
                    "archetype": "G4_NA_CONTINENTAL_HIRES",
                    "shape_spread_c": 0.60,
                    "shape_spread_sc4": 0.687,
                    "shape_spread_mult": 1.51,
                    "sigma_fut_c": 3.680,
                    "sigma_eff_c": 3.192,
                    "sigma_p0_c": 0.672,
                    "sigma_fut_p0_ratio": 5.476,
                    "seb_tau": 1.0,
                    "p_peak_locked": 0.994,
                },
            ],
        },
        "obs_vs_fc_shift_lane": {"by_station": {}},
        "seb_edge_stop_lane": {"by_station": {}},
        "tail_calibration_by_station": {},
        "calibration_trend": {},
        "stage_hit_rate_daily": {
            "default_slot": "tau_050",
            "slots": [
                {
                    "key": "tau_050",
                    "label": "正午 τ=0.50",
                    "summary": {"station_days": 10},
                    "stations": [],
                    "station_daily": {},
                    "daily": [],
                }
            ],
        },
    }

    node_script = r"""
const fs = require('fs');
global.window = global;
global.document = { querySelector: () => null, querySelectorAll: () => [], addEventListener: () => {}, getElementById: () => null };
global.localStorage = { getItem: () => null, setItem: () => {} };
const dir = process.env.ASSETS_DIR + '/';
let bundle = 'const D = JSON.parse(process.env.TEST_D_JSON);\n';
for (const f of ['app_01_core_and_lanes.js', 'app_02_lanes_and_money.js', 'app_03_health_and_sections.js']) {
  bundle += fs.readFileSync(dir + f, 'utf8').replace('const D = __PAYLOAD__;', '') + '\n';
}
bundle += `
const html = liveReadiness();
if (!html.includes('>σ_fut</th>')) { console.error('MISSING_HEADER'); process.exit(1); }
if (!html.includes('增熵宽')) { console.error('MISSING_CHIP'); process.exit(1); }
const tbl = html.match(/<table class="lc-gate-tbl[\\s\\S]*?<\\/table>/)[0];
const theadRows = tbl.match(/<thead>([\\s\\S]*?)<\\/thead>/)[1].match(/<tr[\\s\\S]*?<\\/tr>/g);
const colCount = (theadRows[1].match(/<th\\b/g) || []).length;
const groupSum = (theadRows[0].match(/colspan="(\\d+)"/g) || []).reduce((s, m) => s + Number(m.match(/\\d+/)[0]), 0);
const tbodyRows = tbl.match(/<tbody>([\\s\\S]*?)<\\/tbody>/)[1].match(/<tr[\\s\\S]*?<\\/tr>/g);
const footCount = (tbl.match(/<tfoot>([\\s\\S]*?)<\\/tfoot>/)[1].match(/<td\\b/g) || []).length;
if (colCount !== groupSum || colCount !== footCount) {
  console.error('COL_MISMATCH', { colCount, groupSum, footCount });
  process.exit(1);
}
for (const tr of tbodyRows) {
  if ((tr.match(/<td\\b/g) || []).length !== colCount) {
    console.error('ROW_COL_MISMATCH');
    process.exit(1);
  }
}
const zggg = tbodyRows.find(tr => tr.includes("sdJumpToStation('ZGGG')"));
const zgsz = tbodyRows.find(tr => tr.includes("sdJumpToStation('ZGSZ')"));
const kord = tbodyRows.find(tr => tr.includes("sdJumpToStation('KORD')"));
if (!zggg.includes('2.86°') || !zggg.includes('1.71×P0') || !zggg.includes('lc-bad')) {
  console.error('BAD_ZGGG', zggg);
  process.exit(1);
}
if (!zgsz.includes('1.06°') || !zgsz.includes('0.89×P0') || zgsz.includes('lc-bad')) {
  console.error('BAD_ZGSZ', zgsz);
  process.exit(1);
}
if (!kord.includes('3.68°') || !kord.includes('锁99%') || kord.includes('lc-bad')) {
  console.error('BAD_KORD_LOCKED', kord);
  process.exit(1);
}
console.log('OK');
`;
eval(bundle);
"""
    env = {
        **os.environ,
        "TEST_D_JSON": json.dumps(payload),
        "ASSETS_DIR": str(ROOT / "scripts/dashboard_assets"),
    }
    proc = subprocess.run([node, "-e", node_script], env=env, capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
