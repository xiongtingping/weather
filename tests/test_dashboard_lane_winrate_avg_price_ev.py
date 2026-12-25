"""Tests for per-lane win rate, average entry price, and EV statistics on the dashboard."""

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

from bayes_basket_target import obs_vs_fc_shift_lane as OBS_L  # noqa: E402
from bayes_basket_target import seb_edge_stop_lane as SEB_L  # noqa: E402
import calibration_dashboard as C  # noqa: E402


def _seed_obs_and_seb(conn: sqlite3.Connection) -> None:
    OBS_L.ensure_lane_schema(conn)
    SEB_L.ensure_lane_schema(conn)

    # Sub-lane A: 1 win @ 0.40 (5 shares, cost $2.00 -> pnl +$3.00) and 1 loss @ 0.20 (10 shares, cost $2.00 -> pnl -$2.00)
    conn.execute(
        f"INSERT INTO {OBS_L.EVALUATION_TABLE}("
        " evaluation_id, lane, sub_lane, baseline_kind, station_id, event_date,"
        " bucket, side, evaluated_at_utc, local_hour, evidence_hour, rule_version,"
        " p0_mode_bucket, mkt_mode_bucket, delta_v10_c, sky_forcing_c, signal_s,"
        " zone, zone_label, shadow_control, yes_ask, price, shares, cost_usdc,"
        " sent, filled_shares) VALUES"
        " ('a1','obs_vs_fc_shift','A_morning_1b','p0_mode','ZUUU','2026-12-08',"
        "  '20°C','YES','2026-12-08T03:00:00Z',11,11,'obs_vs_fc_shift_ab_v13',"
        "  '21°C','21°C',-1.0,-0.5,-1.0,-1,'-1 中度不如',0,0.40,0.40,5.0,2.0,1,5.0),"
        " ('a2','obs_vs_fc_shift','A_morning_1b','p0_mode','ZSPD','2026-12-08',"
        "  '11°C','YES','2026-12-08T03:10:00Z',11,11,'obs_vs_fc_shift_ab_v13',"
        "  '12°C','12°C',-1.0,-0.5,-1.0,-1,'-1 中度不如',0,0.20,0.20,10.0,2.0,1,10.0)"
    )

    # Sub-lane B: 1 dual-bucket pair entry (0.50 + 0.30 = 0.80 combined price, 5 shares each -> cost $4.00, hit -> pnl +$1.00)
    for idx, (eid, b, other, ask) in enumerate([
        ("b1", "68-69°F", "70-71°F", 0.50),
        ("b2", "70-71°F", "68-69°F", 0.30),
    ], start=1):
        conn.execute(
            f"INSERT INTO {OBS_L.EVALUATION_TABLE}("
            " evaluation_id, lane, sub_lane, pair_group_id, pair_leg_index, pair_other_bucket,"
            " pair_cost_sum, baseline_kind, station_id, event_date, bucket, side,"
            " evaluated_at_utc, local_hour, evidence_hour, rule_version,"
            " p0_mode_bucket, mkt_mode_bucket, delta_v10_c, sky_forcing_c, signal_s,"
            " zone, zone_label, shadow_control, yes_ask, price, shares, cost_usdc,"
            " sent, filled_shares) VALUES("
            " ?,'obs_vs_fc_shift','B_afternoon_2b','pair_1',?,?,0.80,'mkt_mode','KATL','2026-12-08',"
            " ?,'YES','2026-12-08T19:00:00Z',14,14,'obs_vs_fc_shift_ab_v13',"
            " '68-69°F','68-69°F',0.1,0.0,0.1,0,'0 符合预期',0,?,?,5.0,?,1,5.0)",
            (eid, idx, other, b, ask, ask, round(ask * 5.0, 2)),
        )

    # Zone 0 shadow control loss @ 0.55
    conn.execute(
        f"INSERT INTO {OBS_L.EVALUATION_TABLE}("
        " evaluation_id, lane, sub_lane, baseline_kind, station_id, event_date,"
        " bucket, side, evaluated_at_utc, local_hour, evidence_hour, rule_version,"
        " p0_mode_bucket, mkt_mode_bucket, delta_v10_c, sky_forcing_c, signal_s,"
        " zone, zone_label, shadow_control, yes_ask, price, refusal, sent, filled_shares) VALUES("
        " 'z0','obs_vs_fc_shift','A_morning_1b','p0_mode','EDDM','2026-12-08',"
        " '10°C','YES','2026-12-08T09:00:00Z',10,10,'obs_vs_fc_shift_ab_v13',"
        " '10°C','10°C',0.0,0.0,0.0,0,'0 符合预期',1,0.55,0.55,'shadow_control:zone_0',0,0.0)"
    )

    # SEB hybrid lane:
    # - TAKER_1B settled win @ 0.25 (8 shares, cost $2.00 -> pnl +$6.00)
    # - TAKER_1B pending buy @ 0.50 (4 shares, unsettled date -> must NOT shift settled_entry_avg_price)
    # - MAKER_1B settled loss @ 0.50 (4 shares, cost $2.00 -> pnl -$2.00)
    conn.execute(
        f"INSERT INTO {SEB_L.EVALUATION_TABLE}("
        " evaluation_id, lane, action, execution_mode, seb_regime,"
        " station_id, event_date, local_hour, evidence_hour, bucket, side,"
        " evaluated_at_utc, rule_version, p_exec, yes_ask, price, shares, cost_usdc,"
        " sent, filled_shares) VALUES"
        " ('s1','seb_edge_stop','BUY','TAKER_1B','LOCK_CAP',"
        "  'ZUUU','2026-12-08',12,12,'20°C','YES',"
        "  '2026-12-08T04:00:00Z','seb_bsm_p1_mode_hybrid_v2',0.50,0.25,0.25,8.0,2.0,1,8.0),"
        " ('s2','seb_edge_stop','BUY','TAKER_1B','STEADY',"
        "  'ZUUU','2026-12-10',12,12,'21°C','YES',"
        "  '2026-12-10T04:00:00Z','seb_bsm_p1_mode_hybrid_v2',0.65,0.50,0.50,4.0,2.0,1,4.0),"
        " ('s3','seb_edge_stop','BUY','MAKER_1B','STEADY',"
        "  'ZSPD','2026-12-08',13,13,'11°C','YES',"
        "  '2026-12-08T05:00:00Z','seb_bsm_p1_mode_hybrid_v2',0.60,0.50,0.50,4.0,2.0,1,4.0)"
    )


def test_collectors_compute_winrate_entry_avg_price_and_ev(tmp_path, monkeypatch) -> None:
    conn = sqlite3.connect(tmp_path / "dash_ev.db")
    _seed_obs_and_seb(conn)
    monkeypatch.setattr(C.live_book, "settled_buckets", lambda c, keys: {
        ("ZUUU", "2026-12-08"): ("20°C", "2026-12-09T00:00:00Z"),
        ("ZSPD", "2026-12-08"): ("12°C", "2026-12-09T00:00:00Z"),
        ("KATL", "2026-12-08"): ("68-69°F", "2026-12-09T00:00:00Z"),
        ("EDDM", "2026-12-08"): ("11°C", "2026-12-09T00:00:00Z"),
    })

    obs = C.collect_obs_vs_fc_shift_lane(conn)
    seb = C.collect_seb_edge_stop_lane(conn)
    by_sub = {s["key"]: s for s in obs["by_sub_lane"]}

    # Sub-lane A: wr = 0.50, avg_price = 0.30, ev_edge = +0.20, ev_per_entry = +$0.50
    sub_a = by_sub["A_live"]
    assert sub_a["hit_rate"] == pytest.approx(0.5)
    assert sub_a["entry_avg_price"] == pytest.approx(0.3)
    assert sub_a["settled_entry_avg_price"] == pytest.approx(0.3)
    assert sub_a["ev_edge"] == pytest.approx(0.2)
    assert sub_a["ev_per_entry_usdc"] == pytest.approx(0.5)
    assert sub_a["ev_per_share"] == pytest.approx(1.0 / 15.0, abs=1e-4)

    # Sub-lane B: pair entry price = 0.50 + 0.30 = 0.80 (single leg avg = 0.40), wr = 1.0, ev_edge = +0.20
    sub_b = by_sub["B_live"]
    assert sub_b["avg_price"] == pytest.approx(0.4)
    assert sub_b["entry_avg_price"] == pytest.approx(0.8)
    assert sub_b["settled_entry_avg_price"] == pytest.approx(0.8)
    assert sub_b["settled_basket_shares"] == pytest.approx(5.0)
    assert sub_b["hit_rate"] == pytest.approx(1.0)
    assert sub_b["ev_edge"] == pytest.approx(0.2)
    assert sub_b["ev_per_entry_usdc"] == pytest.approx(1.0)
    assert sub_b["ev_per_share"] == pytest.approx(0.2)

    # OBS price bands: a2 (0.20) -> low, a1 (0.40) -> mid, pair_1 (0.50+0.30=0.80) -> high (NOT split!)
    obs_bands = {b["key"]: b for b in obs["by_price_band"]}
    assert obs_bands["low"]["entries"] == 1 and obs_bands["low"]["pnl_usdc"] == pytest.approx(-2.0)
    assert obs_bands["mid"]["entries"] == 1 and obs_bands["mid"]["pnl_usdc"] == pytest.approx(3.0)
    assert obs_bands["high"]["entries"] == 1 and obs_bands["high"]["entry_avg_price"] == pytest.approx(0.8)
    assert obs_bands["high"]["pnl_usdc"] == pytest.approx(1.0)
    assert obs_bands["high"]["ev_per_share"] == pytest.approx(0.2)

    # Zone 0 shadow control: 0/1 @ 0.55 -> ev_edge = -0.55, ev_per_entry = -1.0
    sub_z0 = by_sub["A_zone0_control"]
    assert sub_z0["ev_edge"] == pytest.approx(-0.55)
    assert sub_z0["ev_per_entry_usdc"] == pytest.approx(-1.0)

    # SEB hybrid: 3 buys (2 settled: s1 win @ 0.25, s3 loss @ 0.50; 1 pending @ 0.50)
    he = seb["evaluations"]
    assert he["live_entries"] == 3
    assert he["live_settled_entries"] == 2
    assert he["live_hit_rate"] == pytest.approx(0.5)
    assert he["live_entry_avg_price"] == pytest.approx((0.25 + 0.50 + 0.50) / 3, abs=1e-4)
    assert he["live_settled_entry_avg_price"] == pytest.approx(0.375)
    assert he["live_settled_basket_shares"] == pytest.approx(12.0)
    assert he["live_ev_edge"] == pytest.approx(0.125)
    assert he["live_ev_per_entry_usdc"] == pytest.approx(2.0)
    assert he["live_ev_per_share"] == pytest.approx(4.0 / 12.0, abs=1e-4)

    seb_bands = {b["key"]: b for b in seb["by_price_band"]}
    assert seb_bands["low"]["settled_entries"] == 1 and seb_bands["low"]["pnl_usdc"] == pytest.approx(6.0)
    assert seb_bands["mid"]["entries"] == 2 and seb_bands["mid"]["settled_entries"] == 1 and seb_bands["mid"]["pnl_usdc"] == pytest.approx(-2.0)
    assert seb_bands["high"]["entries"] == 0

    by_mode = {m["key"]: m for m in seb["by_mode"]}
    # TAKER_1B: 1 settled win @ 0.25, 1 pending @ 0.50 -> settled avg must be 0.25, ev_edge = +0.75
    t1 = by_mode["TAKER_1B"]
    assert t1["avg_price"] == pytest.approx(0.375)
    assert t1["settled_entry_avg_price"] == pytest.approx(0.25)
    assert t1["ev_edge"] == pytest.approx(0.75)
    assert t1["ev_per_entry_usdc"] == pytest.approx(6.0)

    # Verify Node.js rendering of pnlCalendar + obsVsFcShiftLane + sebEdgeStopLane
    node = shutil.which("node")
    if node:
        src_01 = (C.DASHBOARD_ASSETS_DIR / "app_01_core_and_lanes.js").read_text(encoding="utf-8")
        s_pcal = src_01.index("let PNL_CAL = ")
        e_pcal = src_01.index("\n// Station geography", s_pcal)
        s_obs = src_01.index("function obsVsFcShiftLane(){")
        e_obs = src_01.index("\n// 「跟单线」", s_obs)
        script = (
            "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
            "const attr = h;\n"
            "const safe = fn => fn();\n"
            "const moneyBoard = () => obsVsFcShiftLane();\n"
            f"const D = {json.dumps({'obs_vs_fc_shift_lane': obs, 'seb_edge_stop_lane': seb}, ensure_ascii=False)};\n"
            + src_01[s_pcal:e_pcal] + "\n"
            + src_01[s_obs:e_obs] + "\n"
            "const html = pnlCalendar();\n"
            "for (const needle of ['各车道胜率 · 均价 · 每笔 EV · 总盈亏', '偏移/辅助线', '众数桶车道', '早盘偏移A', '双桶兜底车道', '在役实盘合计', '累计投入', '总盈亏 (ROI)', '按买入价段拆解', '&lt;0.30 低价高赔', '0.30–0.55 中价', '≥0.55 高价低赔', '0.800', '0.375', '每笔 EV']) {\n"
            "  if (!html.includes(needle)) { console.error('MISSING', needle); process.exit(2); }\n"
            "}\n"
            "console.log('OK');\n"
        )
        proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stdout + proc.stderr
