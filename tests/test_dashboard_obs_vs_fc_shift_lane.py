"""Dashboard collector, cache registration, and JS renderer tests for ``obs_vs_fc_shift_lane``."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bayes_basket_target import obs_vs_fc_shift_lane as L  # noqa: E402
from tests.dashboard_source import read_dashboard_source  # noqa: E402
import calibration_dashboard as C  # noqa: E402


def test_obs_vs_fc_shift_registered_in_cache_and_js() -> None:
    assert "obs_vs_fc_shift_lane" in C.RENDER_EVERY_RUN_SECTIONS
    assert C.LANE_STATE_TABLES["obs_vs_fc_shift_lane"] == {"obs_vs_fc_shift_lane_evaluation": None}
    src = read_dashboard_source()
    assert 'obs_vs_fc_shift:"偏移/辅助线"' in src
    assert 'seb_edge_stop:"众数桶车道"' in src
    assert "function obsVsFcShiftLane()" in src
    # Top strip switch + stake dials
    strip = src[src.index("function liveControlStrip(){"):]
    strip = strip[: strip.index("\n}\n")]
    assert 'laneSwitch("obs_vs_fc_shift")' in strip
    assert 'obsStakeKnob("obs_vs_fc_shift_a"' in strip
    assert 'laneSwitch("seb_edge_stop")' in strip
    # MONEY_BOARD shows ONLY obs_vs_fc_shift (zero other lanes!)
    mb = src[src.index("const MONEY_BOARD = ["):]
    mb = mb[: mb.index("];") + 2]
    assert "obsVsFcShiftLane()" in mb
    for other in ("properBetLane", "tailShortLane", "fadeLanes", "pairMakerLane", "copyFollowLane", "basketShadowLane", "mosV3MakerLane", "moneyDataBoard"):
        assert other not in mb
    # Restored top-level calendar + daily table + money board + station gate (strictly obs_vs_fc_shift)
    assert 'const TOP = [[pnlCalendar, "盈亏日历与策略看板"]];' in src
    assert 'id="sec-money"' in src and 'safe(moneyBoard, "策略数据看板")' in src
    assert 'sec(liveReadiness, "站点闸门", "sec-live-readiness")' in src
    assert "每日盈亏统计明细" in src


def test_collect_obs_vs_fc_shift_lane_sublanes_and_zone0_control(tmp_path, monkeypatch) -> None:
    conn = sqlite3.connect(tmp_path / "dash.db")
    L.ensure_lane_schema(conn)
    # 1) Sub-lane A live win on ZUUU (-1 zone, 20°C)
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}("
        " evaluation_id, lane, sub_lane, baseline_kind, station_id, event_date,"
        " bucket, side, evaluated_at_utc, local_hour, evidence_hour, rule_version,"
        " p0_mode_bucket, mkt_mode_bucket, delta_v10_c, sky_forcing_c, signal_s,"
        " zone, zone_label, shadow_control, yes_ask, price, shares, cost_usdc,"
        " sent, filled_shares) VALUES("
        " 'e_a1','obs_vs_fc_shift','A_morning_1b','p0_mode','ZUUU','2026-12-01',"
        " '20°C','YES','2026-12-01T03:06:00Z',11,11,'obs_vs_fc_shift_ab_v1',"
        " '21°C','21°C',-1.2,-0.7,-1.0,-1,'中度不如',0,0.40,0.40,5.0,2.0,1,5.0)"
    )
    # 2) Sub-lane A Zone 0 shadow control loss on EDDM (0 zone, 10°C)
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}("
        " evaluation_id, lane, sub_lane, baseline_kind, station_id, event_date,"
        " bucket, side, evaluated_at_utc, local_hour, evidence_hour, rule_version,"
        " p0_mode_bucket, mkt_mode_bucket, delta_v10_c, sky_forcing_c, signal_s,"
        " zone, zone_label, shadow_control, yes_ask, price, refusal, sent, filled_shares) VALUES("
        " 'e_z0','obs_vs_fc_shift','A_morning_1b','p0_mode','EDDM','2026-12-01',"
        " '10°C','YES','2026-12-01T09:06:00Z',10,10,'obs_vs_fc_shift_ab_v1',"
        " '10°C','10°C',0.05,0.0,0.05,0,'一般',1,0.55,0.55,'shadow_control:zone_0',0,0.0)"
    )
    # 3) Sub-lane B dual-bucket pair on KATL ({68-69°F, 70-71°F}, 68-69°F wins)
    for idx, (eid, b, other, ask) in enumerate([
        ("e_b1", "68-69°F", "70-71°F", 0.50),
        ("e_b2", "70-71°F", "68-69°F", 0.30),
    ], start=1):
        conn.execute(
            f"INSERT INTO {L.EVALUATION_TABLE}("
            " evaluation_id, lane, sub_lane, pair_group_id, pair_leg_index, pair_other_bucket,"
            " pair_cost_sum, baseline_kind, station_id, event_date, bucket, side,"
            " evaluated_at_utc, local_hour, evidence_hour, rule_version,"
            " p0_mode_bucket, mkt_mode_bucket, delta_v10_c, sky_forcing_c, signal_s,"
            " zone, zone_label, shadow_control, yes_ask, price, shares, cost_usdc,"
            " sent, filled_shares) VALUES("
            " ?,'obs_vs_fc_shift','B_afternoon_2b','pair_1',?,?,0.80,'mkt_mode','KATL','2026-12-01',"
            " ?,'YES','2026-12-01T19:06:00Z',14,14,'obs_vs_fc_shift_ab_v1',"
            " '68-69°F','68-69°F',0.1,0.0,0.1,0,'一般',0,?,?,5.0,?,1,5.0)",
            (eid, idx, other, b, ask, ask, round(ask * 5.0, 2)),
        )

    # 4) Sub-lane C post-peak Zone 0 win on LFPG (15°C @ 0.68, 5 shares = $3.40 -> +$1.60)
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}("
        " evaluation_id, lane, sub_lane, baseline_kind, station_id, event_date,"
        " bucket, side, evaluated_at_utc, local_hour, evidence_hour, rule_version,"
        " p0_mode_bucket, mkt_mode_bucket, min_live_bucket, cooling_from_peak_c,"
        " delta_v10_c, sky_forcing_c, signal_s,"
        " zone, zone_label, shadow_control, yes_ask, price, shares, cost_usdc,"
        " sent, filled_shares) VALUES("
        " 'e_c1','obs_vs_fc_shift','C_postpeak_0_1b','postpeak_mkt_mode','LFPG','2026-12-01',"
        " '15°C','YES','2026-12-01T14:12:00Z',15,15,'obs_vs_fc_shift_abc_v4',"
        " '15°C','15°C','15°C',0.6,0.0,0.0,0.05,0,'符合预期',0,0.68,0.68,5.0,3.40,1,5.0)"
    )

    monkeypatch.setattr(C.live_book, "settled_buckets", lambda c, keys: {
        ("ZUUU", "2026-12-01"): ("20°C", "2026-12-02T00:00:00Z"),
        ("EDDM", "2026-12-01"): ("11°C", "2026-12-02T00:00:00Z"),
        ("KATL", "2026-12-01"): ("68-69°F", "2026-12-02T00:00:00Z"),
        ("LFPG", "2026-12-01"): ("15°C", "2026-12-02T00:00:00Z"),
    })
    out = C.collect_obs_vs_fc_shift_lane(conn)
    assert out["available"] is True
    by_sub = {s["key"]: s for s in out["by_sub_lane"]}
    assert by_sub["A_live"]["entries"] == 1 and by_sub["A_live"]["pnl_usdc"] == pytest.approx(3.0)
    assert by_sub["A_zone0_control"]["entries"] == 1 and by_sub["A_zone0_control"]["pnl_usdc"] == pytest.approx(-1.0)
    assert by_sub["B_live"]["entries"] == 1 and by_sub["B_live"]["filled_legs"] == 2
    assert by_sub["B_live"]["hit_rate"] == pytest.approx(1.0)
    # Pair cost = 2.50 + 1.50 = 4.00, payout = 5.00 -> net +1.00 (+25% ROI)!
    assert by_sub["B_live"]["pnl_usdc"] == pytest.approx(1.0)
    assert by_sub["B_live"]["roi"] == pytest.approx(0.25)
    assert by_sub["C_live"]["entries"] == 1 and by_sub["C_live"]["pnl_usdc"] == pytest.approx(1.6)
    # Per-station & per-day stats strictly scoped to obs_vs_fc_shift
    assert out["by_station"]["ZUUU"]["a_entries"] == 1 and out["by_station"]["ZUUU"]["hit_rate"] == pytest.approx(1.0)
    assert out["by_station"]["KATL"]["b_entries"] == 1 and out["by_station"]["KATL"]["hit_rate"] == pytest.approx(1.0)
    assert out["by_station"]["LFPG"]["c_entries"] == 1 and out["by_station"]["LFPG"]["hit_rate"] == pytest.approx(1.0)
    assert out["by_station"]["EDDM"]["zone0_controls"] == 1 and out["by_station"]["EDDM"]["entries"] == 0
    assert out["by_day"][0]["live_entries"] == 3 and out["by_day"][0]["c_entries"] == 1 and out["by_day"][0]["wins"] == 3 and out["by_day"][0]["hit_rate"] == pytest.approx(1.0)

    # Verify JS renderer executes cleanly in Node.js if available.
    node = shutil.which("node")
    if node:
        src = read_dashboard_source()
        start = src.index("function obsVsFcShiftLane(){")
        end = src.index("\n// 「跟单线」", start)
        fn_src = src[start:end]
        script = (
            "const h = s => String(s ?? '').replace(/[&<>\"']/g, '');\n"
            "const attr = h;\n"
            f"const D = {json.dumps({'obs_vs_fc_shift_lane': out}, ensure_ascii=False)};\n"
            + fn_src
            + "\nconst html = obsVsFcShiftLane();\n"
            "if (!html.includes('早盘偏移A') || !html.includes('符合预期')) process.exit(2);\n"
            "console.log('OK', html.length);\n"
        )
        proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr
