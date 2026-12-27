from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_station_gate_multidim_bar_recommendations_and_live_repaint() -> None:
    """Verify 5-dimension station gate bar recommendations:
    - Multi-defect open station -> '建议禁·4维' (is-bar) + '只看建议封禁 (1)'
    - Profitable high-entropy open station -> never flagged '建议禁'
    - Well-calibrated P1_LS open station with unlucky fills -> '观察·2维' (is-watch), not '建议禁'
    - Barred station still failing -> '维持禁', barred station with d7/d3 P1_LS & MAE recovered -> '回暖待验'
    - Live lcPaintGates transitions '建议禁' <-> '维持禁' dynamically on bar switch click.
    """
    mk_p = lambda ls: float(__import__("math").exp(-ls))
    d15_dates = [f"2026-12-{i:02d}" for i in range(12, 26)]
    d7_dates = d15_dates[-7:]
    d3_dates = d15_dates[-3:]

    def _rows(p0_ls: float, ps_ls: float, p1_ls: float, n: int, hit: int = 1) -> list[list[float]]:
        return [[i, hit, hit, hit, mk_p(p0_ls), mk_p(ps_ls), mk_p(p1_ls)] for i in range(n)]

    st_meta = [
        {"station": "LTAC", "station_label": "安卡拉", "archetype": "G5_EURASIA_MIDLAT_INLAND"},
        {"station": "NZWN", "station_label": "惠灵顿", "archetype": "G2_MARINE_STRATUS_COAST"},
        {"station": "KLGA", "station_label": "纽约", "archetype": "G4_NORTH_AMERICA_CONTINENTAL"},
        {"station": "ZGGG", "station_label": "广州", "archetype": "G3_TROPICAL_CONVECTIVE"},
        {"station": "RCSS", "station_label": "台北", "archetype": "G3_TROPICAL_CONVECTIVE"},
        {"station": "EHAM", "station_label": "阿姆斯特丹", "archetype": "G2_MARINE_STRATUS_COAST"},
        {"station": "EGLC", "station_label": "伦敦", "archetype": "G2_MARINE_STRATUS_COAST"},
    ]

    def _ed_slot(n_days: int, dates: list[str], rcss_ls: float, rcss_mae: float) -> dict:
        return {
            "key": "tau_050",
            "label": "正午 τ≤0.50",
            "short": "τ≤0.50",
            "tau": 0.50,
            "dates": dates,
            "summary": {"station_days": n_days * 7, "p0_hit": 0.55, "pseb_hit": 0.62, "p1_hit": 0.64},
            "stations": [
                {"station": "LTAC", "n": n_days, "p0_hit": 0.35, "pseb_hit": 0.35, "p1_hit": 0.40, "p1_bias_c": 0.34, "p1_mae_c": 0.78},
                {"station": "NZWN", "n": n_days, "p0_hit": 0.35, "pseb_hit": 0.40, "p1_hit": 0.42, "p1_bias_c": 0.35, "p1_mae_c": 0.80},
                {"station": "KLGA", "n": n_days, "p0_hit": 0.60, "pseb_hit": 0.70, "p1_hit": 0.79, "p1_bias_c": -0.03, "p1_mae_c": 0.39},
                {"station": "ZGGG", "n": n_days, "p0_hit": 0.15, "pseb_hit": 0.33, "p1_hit": 0.33, "p1_bias_c": -0.45, "p1_mae_c": 0.85},
                {"station": "RCSS", "n": n_days, "p0_hit": 0.50, "pseb_hit": 0.55, "p1_hit": 0.57, "p1_bias_c": 0.12, "p1_mae_c": rcss_mae},
                {"station": "EHAM", "n": n_days, "p0_hit": 0.70, "pseb_hit": 0.75, "p1_hit": 0.78, "p1_bias_c": 0.02, "p1_mae_c": 0.42},
                {"station": "EGLC", "n": n_days, "p0_hit": 0.72, "pseb_hit": 0.76, "p1_hit": 0.80, "p1_bias_c": -0.01, "p1_mae_c": 0.40},
            ],
            "station_daily": {
                "LTAC": _rows(1.42, 1.25, 1.32, n_days, 0),
                "NZWN": _rows(1.55, 1.40, 1.42, n_days, 0),
                "KLGA": _rows(1.02, 0.70, 0.57, n_days, 1),
                "ZGGG": _rows(2.10, 1.22, 1.38, n_days, 0),
                "RCSS": _rows(1.10, 0.85, rcss_ls, n_days, 1),
                "EHAM": _rows(0.92, 0.84, 0.82, n_days, 1),
                "EGLC": _rows(0.88, 0.80, 0.79, n_days, 1),
            },
            "daily": [],
        }

    payload = {
        "live_readiness": {
            "available": True,
            "execution_mode": "production_live",
            "contracts": {"live_submit_authorized": True},
            "submission_paused": False,
            "stations": st_meta,
            "station_allowlist": ["LTAC", "NZWN", "KLGA", "EHAM", "EGLC"],
            "station_exclusions": ["ZGGG", "RCSS"],
            "station_probation": [],
            "station_probation_waivers": [],
            "station_probation_holds": [],
            "auto_barred": [],
        },
        "obs_vs_fc_shift_lane": {"by_station": {}},
        "seb_edge_stop_lane": {
            "by_station": {
                "LTAC": {"entries": 5, "settled_entries": 5, "wins": 0, "cost_usdc": 13.2, "pnl_usdc": -13.0, "order_truth_n": 6, "order_truth_diff_sum_c": -5.4, "order_truth_sq_sum_c": 6.0, "order_truth_min_c": -1.0, "order_truth_max_c": -0.5},
                "NZWN": {"entries": 10, "settled_entries": 10, "wins": 7, "cost_usdc": 35.0, "pnl_usdc": 32.0, "order_truth_n": 10, "order_truth_diff_sum_c": 0.0, "order_truth_sq_sum_c": 4.0, "order_truth_min_c": -1.0, "order_truth_max_c": 1.0},
                "KLGA": {"entries": 6, "settled_entries": 6, "wins": 0, "cost_usdc": 16.0, "pnl_usdc": -11.3, "order_truth_n": 6, "order_truth_diff_sum_c": -1.1, "order_truth_sq_sum_c": 11.2, "order_truth_min_c": -2.0, "order_truth_max_c": 1.0},
                "ZGGG": {"entries": 8, "settled_entries": 8, "wins": 2, "cost_usdc": 24.0, "pnl_usdc": -12.5, "order_truth_n": 8, "order_truth_diff_sum_c": -8.0, "order_truth_sq_sum_c": 29.0, "order_truth_min_c": -3.0, "order_truth_max_c": 2.0},
                "RCSS": {"entries": 6, "settled_entries": 6, "wins": 0, "cost_usdc": 15.8, "pnl_usdc": -14.7, "order_truth_n": 6, "order_truth_diff_sum_c": -3.0, "order_truth_sq_sum_c": 6.0, "order_truth_min_c": -1.0, "order_truth_max_c": 0.0},
            }
        },
        "stage_hit_rate_daily": {
            "available": True,
            "default_slot": "tau_050",
            "default_edition": "d15",
            "window_order": ["d3", "d7", "d15"],
            "editions": {
                "d15": {"key": "d15", "label": "15天", "window_days": 15, "slots": [_ed_slot(14, d15_dates, 1.02, 0.54)]},
                "d7": {"key": "d7", "label": "7天", "window_days": 7, "slots": [_ed_slot(7, d7_dates, 0.81, 0.39)]},
                "d3": {"key": "d3", "label": "3天", "window_days": 3, "slots": [_ed_slot(3, d3_dates, 0.79, 0.36)]},
            },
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
if (!html.includes('只看建议封禁 (1)')) { console.error('BAD_COUNT', html.slice(0, 2000)); process.exit(1); }
const tbl = html.match(/<table class="lc-gate-tbl[\\s\\S]*?<\\/table>/)[0];
const rows = tbl.match(/<tbody>([\\s\\S]*?)<\\/tbody>/)[1].match(/<tr[\\s\\S]*?<\\/tr>/g);
const findRow = s => rows.find(r => r.includes("sdJumpToStation('" + s + "')"));

const rLtac = findRow('LTAC');
const rNzwn = findRow('NZWN');
const rKlga = findRow('KLGA');
const rZggg = findRow('ZGGG');
const rRcss = findRow('RCSS');

if (!rLtac.includes('is-bar') || !rLtac.includes('建议禁·4维') || !rLtac.includes('lc-bar-rec')) {
  console.error('LTAC_NOT_BAR_REC', rLtac); process.exit(1);
}
if (rNzwn.includes('is-bar') || rNzwn.includes('建议禁')) {
  console.error('NZWN_PROFITABLE_FALSE_POS', rNzwn); process.exit(1);
}
if (!rKlga.includes('is-watch') || !rKlga.includes('观察·2维') || rKlga.includes('建议禁')) {
  console.error('KLGA_MODEL_OK_FALSE_BAR', rKlga); process.exit(1);
}
if (!rZggg.includes('is-keep') || !rZggg.includes('维持禁')) {
  console.error('ZGGG_NOT_KEEP_BAR', rZggg); process.exit(1);
}
if (!rRcss.includes('is-warm') || !rRcss.includes('回暖待验')) {
  console.error('RCSS_NOT_WARM_REC', rRcss); process.exit(1);
}

// Verify dynamic lcBarRecDisplaySpec transition via window.__lcBarRecBySt when LTAC gets barred
const recObj = window.__lcBarRecBySt && window.__lcBarRecBySt['LTAC'];
const afterBar = lcBarRecDisplaySpec(recObj, true);
if (!afterBar || afterBar.cls !== 'is-keep' || !afterBar.text.startsWith('维持禁')) {
  console.error('DYNAMIC_BAR_TRANSITION_FAIL', afterBar); process.exit(1);
}
console.log('ALL_OK');
`;
eval(bundle);
"""
    env = {
        **os.environ,
        "TEST_D_JSON": json.dumps(payload, ensure_ascii=False),
        "ASSETS_DIR": str(ROOT / "scripts/dashboard_assets"),
    }
    proc = subprocess.run(["node", "-e", node_script], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "ALL_OK" in proc.stdout
