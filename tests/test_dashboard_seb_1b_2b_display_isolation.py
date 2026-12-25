"""Regression test: 众数桶车道 · 1B row must NEVER be cross-contaminated by TAKER_2B pair fills."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest


SKY_JS = Path("scripts/dashboard_assets/app_06_station_day_sky_mos.js")


def _run_sd_sky_html(day_obj: dict, d_global: dict, sd_global: dict) -> str:
    node = shutil.which("node")
    if node is None:  # pragma: no cover
        pytest.skip("node is required")

    src = SKY_JS.read_text(encoding="utf-8")
    harness = (
        f"const D = {json.dumps(d_global, ensure_ascii=False)};\n"
        f"const SD = {json.dumps(sd_global, ensure_ascii=False)};\n"
        """
const sdEsc = s => String(s == null ? '' : s);
const sdN = (v, d) => v == null ? '—' : Number(v).toFixed(d);
const sdSg = (v, d) => (Number(v) >= 0 ? '+' : '−') + Math.abs(Number(v)).toFixed(d);
const sdLocal = s => s || '';
const sdIcon = () => '';
const sdPct = () => null;
const sdWarmCls = () => '';
const sdDeltaT = v => String(v);
const sdTempU = () => '°C';
const sdTempSg = v => String(v);
const sdSunCard = () => '';
const sdMosSide = () => '';
const SD_RAIN4 = {a:['','',''],b:['','',''],c:['','',''],d:['','','']};
"""
        + src
        + f"\nconst day = {json.dumps(day_obj, ensure_ascii=False)};\n"
        + "console.log(sdObsShiftPanel(day));\n"
    )
    out = subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return out.stdout


def _ksfo_base_day(seb_records: list[dict]) -> tuple[dict, dict, dict]:
    axis = [
        {"bucket": "50°F to 51°F", "ordinal": 2, "lo_c": 9.72, "hi_c": 10.83, "centre_c": 10.28},
        {"bucket": "52°F to 53°F", "ordinal": 3, "lo_c": 10.83, "hi_c": 11.94, "centre_c": 11.39},
        {"bucket": "54°F to 55°F", "ordinal": 4, "lo_c": 11.94, "hi_c": 13.06, "centre_c": 12.50},
        {"bucket": "56°F to 57°F", "ordinal": 5, "lo_c": 13.06, "hi_c": 14.17, "centre_c": 13.61},
        {"bucket": "58°F to 59°F", "ordinal": 6, "lo_c": 14.17, "hi_c": 15.28, "centre_c": 14.72},
    ]
    day = {
        "event_date": "2026-12-24",
        "settlement_timezone": "America/Los_Angeles",
        "axis": axis,
        "running_high_c": 9.4,
        "stages": {
            "P0": {"stats": {"mean_c": 13.63, "mode": "56°F to 57°F"}},
            "P1": {
                "probability_method": "P0_SEB_BAYES",
                "evidence_hour": 13,
                "stats": {"mean_c": 12.13, "mode": "54°F to 55°F", "mode_p": 0.4754},
                "probabilities": {
                    "50°F to 51°F": 0.04,
                    "52°F to 53°F": 0.3329,
                    "54°F to 55°F": 0.4754,
                    "56°F to 57°F": 0.1244,
                    "58°F to 59°F": 0.0273,
                },
                "seb": {"tau": 0.6525, "regime": "STEADY", "sigma_fut_c": 0.611},
            },
        },
        "market": {
            "stats": {"mean_c": 13.3, "mode": "56°F to 57°F"},
            "book": [
                {"bucket": "52°F to 53°F", "best_bid": 0.051, "best_ask": 0.085},
                {"bucket": "54°F to 55°F", "best_bid": 0.330, "best_ask": 0.384},
                {"bucket": "56°F to 57°F", "best_bid": 0.410, "best_ask": 0.460},
            ],
        },
        "hourly_sky": {"available": True, "rows": []},
        "obs_vs_fc_shift": {
            "settings": {
                "enabled": True,
                "enable_sub_lane_a": True,
                "enable_sub_lane_b": True,
                "dedup_mode": "decouple_a_yield_b",
            },
            "reading": {
                "available": True,
                "evidence_hour": 13,
                "tau": 0.6525,
                "seb_mode_bucket": "54°F to 55°F",
                "seb_mode_prob": 0.5265,
                "mkt_mode_bucket": "56°F to 57°F",
                "p0_mu_bucket": "56°F to 57°F",
                "min_live_bucket": "50°F to 51°F",
                "zone": -1,
                "zone_label": "中度偏冷",
            },
            "seb_edge_stop_records": seb_records,
            "order_snapshots": [],
        },
    }
    d_global = {
        "seb_edge_stop_lane": {
            "settings": {
                "enabled": True,
                "enable_2b_cover": True,
                "brake_mode": "p1_entropy_brake",
                "brake_entropy_c": 0.062,
                "steady_min_kelly_f": 0.28,
                "min_ask": 0.18,
                "max_ask": 0.76,
                "min_tau_2b": 0.45,
                "min_leg_p_exec_2b": 0.18,
                "min_pair_p_exec": 0.72,
                "min_pair_cost_2b": 0.35,
                "max_pair_cost_2b": 0.85,
                "min_pair_share_ev_roi_2b": 0.06,
                "entry_local_hours": [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20],
            },
            "runtime": {},
            "recent": [],
        },
        "obs_vs_fc_shift_lane": {"recent": []},
    }
    sd_global = {"station": "KSFO"}
    return day, d_global, sd_global


def test_ksfo_taker_2b_fill_does_not_pollute_p1_1b_row() -> None:
    rec_2b_leg2 = {
        "station_id": "KSFO",
        "event_date": "2026-12-24",
        "evaluated_at_utc": "2026-12-24T21:09:15.004Z",
        "action": "BUY",
        "execution_mode": "TAKER_2B",
        "seb_regime": "STEADY",
        "bucket": "54°F to 55°F",
        "pair_other_bucket": "52°F to 53°F",
        "pair_leg_index": 2,
        "pair_cost_sum": 0.473,
        "price": 0.388,
        "filled_shares": 10.051814,
        "sent": 1,
        "p_exec": 0.44207,
        "adj_edge": 0.257436,
    }
    rec_2b_leg1 = {
        "station_id": "KSFO",
        "event_date": "2026-12-24",
        "evaluated_at_utc": "2026-12-24T21:08:29.960Z",
        "action": "BUY",
        "execution_mode": "TAKER_2B",
        "seb_regime": "STEADY",
        "bucket": "52°F to 53°F",
        "pair_other_bucket": "54°F to 55°F",
        "pair_leg_index": 1,
        "pair_cost_sum": 0.469,
        "price": 0.085,
        "filled_shares": 14.0,
        "sent": 1,
        "p_exec": 0.299566,
        "adj_edge": 0.269836,
    }
    day, d_global, sd_global = _ksfo_base_day([rec_2b_leg2, rec_2b_leg1])
    html = _run_sd_sky_html(day, d_global, sd_global)

    # Extract lane-m (1B) row and lane-2b (2B) row HTML blocks
    idx_1b = html.index('class="sd-os-brow lane-m"')
    idx_1b_end = html.index("</div>\n    </div>", idx_1b) if "</div>\n    </div>" in html[idx_1b:] else idx_1b + 600
    row_1b = html[idx_1b:idx_1b_end]

    idx_2b = html.index('class="sd-os-brow lane-2b')
    row_2b = html[idx_2b : idx_2b + 700]

    # 1B row must display ONLY single bucket '54°F to 55°F' — NEVER '+52°F to 53°F' and NEVER '已买入'
    assert "众数桶车道 · 1B" in row_1b
    assert "<b>54°F to 55°F</b>" in row_1b
    assert "54°F to 55°F+52°F to 53°F" not in row_1b
    assert "已买入" not in row_1b
    assert "已降级由 2B 成交" in row_1b

    # 2B row must show bought status, pair buckets, combined 24.1 shares, and pair sum 0.473
    assert "众数桶车道 · 2B" in row_2b
    assert "已买入" in row_2b
    assert "54°F to 55°F+52°F to 53°F" in row_2b
    assert "24.1 股" in row_2b
    assert "已成 2B 合价 0.473" in row_2b

    # Group badge must show 1/2 bought (only 2B bought, NOT 2/2!)
    assert "已买 1/2" in html
    assert "已买 2/2" not in html
    # Execution detail table must show full lane label 众数桶车道 · 2B
    assert ">众数桶车道 · 2B</td>" in html


def test_taker_1b_fill_stays_on_1b_row_without_marking_2b_bought() -> None:
    rec_1b = {
        "station_id": "KSFO",
        "event_date": "2026-12-24",
        "evaluated_at_utc": "2026-12-24T21:08:29.960Z",
        "action": "BUY",
        "execution_mode": "TAKER_1B",
        "seb_regime": "STEADY",
        "bucket": "54°F to 55°F",
        "price": 0.384,
        "filled_shares": 7.8,
        "sent": 1,
        "p_exec": 0.62,
        "adj_edge": 0.236,
    }
    day, d_global, sd_global = _ksfo_base_day([rec_1b])
    html = _run_sd_sky_html(day, d_global, sd_global)

    idx_1b = html.index('class="sd-os-brow lane-m"')
    idx_1b_end = html.index("</div>\n    </div>", idx_1b) + 18
    row_1b = html[idx_1b:idx_1b_end]
    idx_2b = html.index('class="sd-os-brow lane-2b')
    idx_2b_end = html.index("</div>\n    </div>", idx_2b) + 18
    row_2b = html[idx_2b:idx_2b_end]

    assert "<b>54°F to 55°F</b>" in row_1b
    assert "已买入" in row_1b
    assert "买入成 7.8股" in row_1b
    assert "已买入" not in row_2b
    assert "已买 1/2" in html
    assert ">众数桶车道 · 1B</td>" in html


def test_execution_detail_table_hides_unfilled_and_refused_rows() -> None:
    rec_filled_leg2 = {
        "station_id": "KSFO",
        "event_date": "2026-12-24",
        "evaluated_at_utc": "2026-12-24T21:09:15.004Z",
        "action": "BUY",
        "execution_mode": "TAKER_2B",
        "seb_regime": "STEADY",
        "bucket": "54°F to 55°F",
        "pair_other_bucket": "52°F to 53°F",
        "pair_leg_index": 2,
        "pair_cost_sum": 0.473,
        "price": 0.388,
        "filled_shares": 10.051814,
        "sent": 1,
        "p_exec": 0.44207,
        "adj_edge": 0.257436,
    }
    rec_filled_leg1 = {
        "station_id": "KSFO",
        "event_date": "2026-12-24",
        "evaluated_at_utc": "2026-12-24T21:08:29.960Z",
        "action": "BUY",
        "execution_mode": "TAKER_2B",
        "seb_regime": "STEADY",
        "bucket": "52°F to 53°F",
        "pair_other_bucket": "54°F to 55°F",
        "pair_leg_index": 1,
        "pair_cost_sum": 0.469,
        "price": 0.085,
        "filled_shares": 14.0,
        "sent": 1,
        "p_exec": 0.299566,
        "adj_edge": 0.269836,
    }
    rec_unfilled_fok = {
        "station_id": "KSFO",
        "event_date": "2026-12-24",
        "evaluated_at_utc": "2026-12-24T21:08:29.960Z",
        "action": "BUY",
        "execution_mode": "TAKER_2B",
        "seb_regime": "STEADY",
        "bucket": "54°F to 55°F",
        "pair_other_bucket": "52°F to 53°F",
        "pair_leg_index": 2,
        "price": 0.384,
        "filled_shares": 0.0,
        "sent": 1,
        "refusal": "send:order couldn't be fully filled. FOK orders are fully filled or killed.",
    }
    rec_refused_depth = {
        "station_id": "KSFO",
        "event_date": "2026-12-24",
        "evaluated_at_utc": "2026-12-24T21:02:30.955Z",
        "action": "BUY",
        "execution_mode": "TAKER_2B",
        "seb_regime": "STEADY",
        "bucket": "52°F to 53°F+54°F to 55°F",
        "filled_shares": 0.0,
        "sent": 0,
        "refusal": "pair_thin_depth_for_min_q:0<5",
    }
    day, d_global, sd_global = _ksfo_base_day(
        [rec_filled_leg2, rec_filled_leg1, rec_unfilled_fok, rec_refused_depth]
    )
    html = _run_sd_sky_html(day, d_global, sd_global)

    rec_tbl_start = html.index('class="sd-tab sd-seb-rec-tab"')
    rec_tbl = html[rec_tbl_start : html.index("</table>", rec_tbl_start)]

    assert "成交 2 条" in html
    assert "仅显示全车道实盘成交记录 · 已去重" in html
    assert "FOK吃单未满成" not in rec_tbl
    assert "pair_thin_depth_for_min_q" not in rec_tbl
    assert "0.384" not in rec_tbl
    assert rec_tbl.count("<tr>") == 3  # 1 header row + 2 filled rows
    assert "成 10.1" in rec_tbl
    assert "成 14.0" in rec_tbl
