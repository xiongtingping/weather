"""Tests for per-lane top-5 order blocker aggregation and dashboard rendering."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bayes_basket_target import obs_vs_fc_shift_lane as OBS_L  # noqa: E402
from bayes_basket_target import seb_edge_stop_lane as SEB_L  # noqa: E402
import calibration_dashboard as C  # noqa: E402


def test_normalize_lane_blocker_code_groups_params_and_send_subtypes() -> None:
    assert C._normalize_lane_blocker_code("pair_cost_above_cap:1.020>0.860") == "pair_cost_above_cap"
    assert C._normalize_lane_blocker_code("pair_leg_ask_low:0.005<0.030") == "pair_leg_ask_low"
    assert C._normalize_lane_blocker_code("ask_outside:0.650") == "ask_outside"
    assert (
        C._normalize_lane_blocker_code(
            "send:order couldn't be fully filled. FOK orders are fully filled or killed."
        )
        == "send:fok_unfilled"
    )
    assert (
        C._normalize_lane_blocker_code(
            "send:Trading restricted in your region, please refer to available regions"
        )
        == "send:geoblock"
    )
    assert C._normalize_lane_blocker_code("send:UNKNOWN_POST") == "send:unknown_post"
    assert C._normalize_lane_blocker_code("station_not_admitted:live_station_barred") == "station_not_admitted:barred"
    assert C._normalize_lane_blocker_code("station_not_admitted:live_station_probation") == "station_not_admitted:probation"


def test_collect_top_blockers_windows_exclusions_and_js_render(tmp_path, monkeypatch) -> None:
    # Fix "now" to 2026-12-16 18:00:00Z (= 2026-12-16 13:00:00 EST in America/New_York)
    fixed_now = datetime(2026, 12, 16, 18, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(C, "_now", lambda: fixed_now)

    # Seed status receipt with skipped counters
    status_path = tmp_path / "status.json"
    status_path.write_text(
        json.dumps(
            {
                "heartbeat_at": "2026-12-16T18:00:00Z",
                "production": {
                    "obs_vs_fc_shift_lane": {
                        "state": "ok",
                        "skipped": {
                            "outside_window": 20,
                            "evidence_hour_stale": 7,
                            "due_metar_report_in_transit": 4,
                        },
                    },
                    "seb_edge_stop_lane": {
                        "state": "ok",
                        "skipped": {
                            "outside_entry_hours": 15,
                            "adj_edge_below_req": 9,
                            "ground_observation_report_stale": 3,
                        },
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(C, "STATUS_JSON", status_path)
    monkeypatch.setattr(C.live_book, "settled_buckets", lambda c, keys: {})

    conn = sqlite3.connect(tmp_path / "blk.db")
    OBS_L.ensure_lane_schema(conn)
    SEB_L.ensure_lane_schema(conn)

    # Sub-lane A rows:
    # - 1 shadow_control (MUST be excluded)
    # - 1 filled live order (MUST be excluded)
    # - 6 distinct normalized refusal codes across today_et, d7, and >7d (to verify Top-5 truncation!)
    obs_rows = [
        # shadow control -> excluded
        ("a_z0", "A_morning_1b", "ZUUU", "2026-12-16", "2026-12-16T10:00:00Z", 1, "shadow_control:zone_0", 0, 0.0),
        # filled -> excluded even if refusal string were non-empty
        ("a_fill", "A_morning_1b", "ZUUU", "2026-12-16", "2026-12-16T11:00:00Z", 0, None, 1, 5.0),
        # 3x ask_outside (2 today_et, 1 3d ago) across 2 station-days
        ("a_r1", "A_morning_1b", "ZUUU", "2026-12-16", "2026-12-16T14:00:00Z", 0, "ask_outside:0.610", 0, 0.0),
        ("a_r2", "A_morning_1b", "ZUUU", "2026-12-16", "2026-12-16T15:00:00Z", 0, "ask_outside:0.640", 0, 0.0),
        ("a_r3", "A_morning_1b", "ZSPD", "2026-12-13", "2026-12-13T10:00:00Z", 0, "ask_outside:0.590", 0, 0.0),
        # 2x sky_forcing_opposes (today_et)
        ("a_r4", "A_morning_1b", "RJTT", "2026-12-16", "2026-12-16T12:00:00Z", 0, "sky_forcing_opposes:+0.12_vs_z-1", 0, 0.0),
        ("a_r5", "A_morning_1b", "RKSI", "2026-12-16", "2026-12-16T13:00:00Z", 0, "sky_forcing_opposes:+0.08_vs_z-1", 0, 0.0),
        # 4 more causes (within d7) so total distinct codes = 6 -> top 5 truncated
        ("a_r6", "A_morning_1b", "ZGGG", "2026-12-15", "2026-12-15T10:00:00Z", 0, "seb_shift_lead_weak:0.03<0.05", 0, 0.0),
        ("a_r7", "A_morning_1b", "ZGGG", "2026-12-15", "2026-12-15T11:00:00Z", 0, "seb_shift_lead_weak:0.02<0.05", 0, 0.0),
        ("a_r8", "A_morning_1b", "ZBAA", "2026-12-14", "2026-12-14T10:00:00Z", 0, "spread_too_wide:0.14>0.10", 0, 0.0),
        ("a_r9", "A_morning_1b", "ZHHH", "2026-12-14", "2026-12-14T10:00:00Z", 0, "thin_ask_depth:1.10<2.00", 0, 0.0),
        ("a_r10", "A_morning_1b", "ZUCK", "2026-12-14", "2026-12-14T10:00:00Z", 0, "wind_forcing_opposes:-0.10_vs_z+1", 0, 0.0),
        # 1 old refusal (>7 days ago -> only in "all", NOT in "d7" or "today_et")
        ("a_old", "A_morning_1b", "EGLC", "2026-12-01", "2026-12-01T10:00:00Z", 0, "target_is_mkt_mode:10°C", 0, 0.0),
        # Sub-lane B rows
        ("b_r1", "B_afternoon_2b", "KATL", "2026-12-16", "2026-12-16T16:00:00Z", 0, "pair_cost_above_cap:1.020>0.860", 0, 0.0),
        ("b_r2", "B_afternoon_2b", "KDEN", "2026-12-16", "2026-12-16T16:30:00Z", 0, "pair_cost_above_cap:0.950>0.860", 0, 0.0),
        ("b_r3", "B_afternoon_2b", "KORD", "2026-12-15", "2026-12-15T18:00:00Z", 0, "pair_leg_ask_low:0.010<0.030", 0, 0.0),
    ]
    for eid, sub, st, ev_d, at, sh, ref, sent, fsh in obs_rows:
        conn.execute(
            f"INSERT INTO {OBS_L.EVALUATION_TABLE}("
            " evaluation_id, lane, sub_lane, station_id, event_date, bucket, side,"
            " evaluated_at_utc, local_hour, evidence_hour, rule_version,"
            " shadow_control, refusal, sent, filled_shares) VALUES("
            " ?,'obs_vs_fc_shift',?,?,?,'10°C','YES',?,11,11,'obs_vs_fc_shift_ab_v14',?,?,?,?)",
            (eid, sub, st, ev_d, at, sh, ref, sent, fsh),
        )

    # SEB hybrid rows: BUY refusals + SELL_STOP refusal (SELL_STOP must NOT enter buy top_blockers)
    seb_rows = [
        ("s_b1", "BUY", "KSEA", "2026-12-16", "2026-12-16T15:00:00Z", "send:order couldn't be fully filled. FOK orders are fully filled or killed.", 0, 0.0),
        ("s_b2", "BUY", "KLAX", "2026-12-16", "2026-12-16T16:00:00Z", "send:order couldn't be fully filled. FOK orders are fully filled or killed.", 0, 0.0),
        ("s_b3", "BUY", "KORD", "2026-12-15", "2026-12-15T17:00:00Z", "thin_ask_depth:1.20<1.50", 0, 0.0),
        ("s_b4", "BUY", "KJFK", "2026-12-07", "2026-12-07T15:00:00Z", "maker_expired_or_cancelled", 1, 0.0),
        # SELL_STOP refusal -> must NOT be counted in BUY order blockers
        ("s_st1", "SELL_STOP", "KSEA", "2026-12-16", "2026-12-16T17:00:00Z", "stop_send:order couldn't be fully filled. FOK orders are fully filled or killed.", 0, 0.0),
    ]
    for eid, act, st, ev_d, at, ref, sent, fsh in seb_rows:
        conn.execute(
            f"INSERT INTO {SEB_L.EVALUATION_TABLE}("
            " evaluation_id, lane, action, execution_mode, seb_regime,"
            " station_id, event_date, local_hour, evidence_hour, bucket, side,"
            " evaluated_at_utc, rule_version, refusal, sent, filled_shares) VALUES("
            " ?,'seb_edge_stop',?,'TAKER_1B','STEADY',?,?,14,14,'10°C','YES',?,'seb_bsm_p1_mode_hybrid_v3',?,?,?)",
            (eid, act, st, ev_d, at, ref, sent, fsh),
        )

    obs = C.collect_obs_vs_fc_shift_lane(conn)
    seb = C.collect_seb_edge_stop_lane(conn)

    # Verify Sub-lane A top blockers
    blk_a = obs["top_blockers"]["by_sub_lane"]["A_morning_1b"]
    assert blk_a["today_et_date"] == "2026-12-16"
    a_d7 = blk_a["windows"]["d7"]
    assert a_d7["total"] == 10
    assert len(a_d7["items"]) == 5  # truncated to Top 5 out of 6 codes
    assert a_d7["items"][0]["code"] == "ask_outside"
    assert a_d7["items"][0]["count"] == 3
    assert a_d7["items"][0]["station_days"] == 2
    assert a_d7["items"][0]["share"] == pytest.approx(0.3)
    assert a_d7["items"][0]["sample"] == "ask_outside:0.640"  # latest sample (evaluated_at DESC)
    assert a_d7["items"][0]["label"] == "卖一价超区间"
    assert all(it["code"] != "shadow_control" for it in blk_a["windows"]["all"]["items"])
    # Old refusal appears in all total (11) but not in d7 (10); h24 has 4 today rows; h12 has 4 rows
    assert blk_a["windows"]["all"]["total"] == 11
    assert blk_a["windows"]["today_et"]["total"] == 4
    assert blk_a["windows"]["h24"]["total"] == 4
    assert blk_a["windows"]["h12"]["total"] == 4

    # Verify Sub-lane B top blockers
    blk_b = obs["top_blockers"]["by_sub_lane"]["B_afternoon_2b"]
    assert blk_b["windows"]["d7"]["total"] == 3
    assert blk_b["windows"]["d7"]["items"][0]["code"] == "pair_cost_above_cap"
    assert blk_b["windows"]["d7"]["items"][0]["count"] == 2
    assert blk_b["windows"]["d7"]["items"][0]["station_days"] == 2

    # Verify SEB hybrid BUY blockers (SELL_STOP excluded)
    blk_seb = seb["top_blockers"]["buy"]
    assert blk_seb["windows"]["d7"]["total"] == 3
    assert blk_seb["windows"]["d7"]["items"][0]["code"] == "send:fok_unfilled"
    assert blk_seb["windows"]["d7"]["items"][0]["label"] == "FOK吃单未满成"
    assert blk_seb["windows"]["d7"]["items"][0]["count"] == 2
    assert blk_seb["windows"]["all"]["total"] == 4  # includes >7d maker_expired_or_cancelled, excludes SELL_STOP

    # Verify latest_skipped filters routine outside_window / outside_entry_hours
    obs_skips = obs["top_blockers"]["latest_skipped"]
    assert obs_skips[0]["code"] == "evidence_hour_stale" and obs_skips[0]["count"] == 7
    assert all(x["code"] != "outside_window" for x in obs_skips)
    seb_skips = seb["top_blockers"]["latest_skipped"]
    assert seb_skips[0]["code"] == "adj_edge_below_req" and seb_skips[0]["count"] == 9
    assert all(x["code"] != "outside_entry_hours" for x in seb_skips)

    # Verify Node.js rendering of obsVsFcShiftLane + window switch
    node = shutil.which("node")
    if node:
        src_01 = (C.DASHBOARD_ASSETS_DIR / "app_01_core_and_lanes.js").read_text(encoding="utf-8")
        s_obs = src_01.index("function obsVsFcShiftLane(){")
        e_obs = src_01.index("\n// 「跟单线」", s_obs)
        script = (
            "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
            "const attr = h;\n"
            f"const D = {json.dumps({'obs_vs_fc_shift_lane': obs, 'seb_edge_stop_lane': seb}, ensure_ascii=False)};\n"
            + src_01[s_obs:e_obs]
            + "\nconst html = obsVsFcShiftLane();\n"
            "for (const needle of ['各车道阻断下单 Top 5', '早盘偏移A（0参方差精度比 · P_seb单桶）', '众数桶车道（纯P1 1B/2B）', '卖一价超区间', 'FOK吃单未满成', '近 12 小时', '实况小时落后', '调整Edge低于门槛', '双桶兜底 已关停']) {\n"
            "  if (!html.includes(needle)) { console.error('MISSING', needle); process.exit(2); }\n"
            "}\n"
            "if (html.includes('双桶兜底车道（纯P1 双桶）')) { console.error('CLOSED_B_SHOULD_HIDE'); process.exit(4); }\n"
            "D.obs_vs_fc_shift_lane.settings.enable_sub_lane_b = true;\n"
            "const htmlWithB = obsVsFcShiftLane();\n"
            "if (!htmlWithB.includes('双桶兜底车道（纯P1 双桶）') || !htmlWithB.includes('双桶总成本超上限')) { console.error('MISSING_B_WHEN_ENABLED'); process.exit(5); }\n"
            "for (const forbidden of ['近 24 小时', '今日 ET', '近 7 天', 'setOsBlockerWin(\\'all\\')', 'setOsBlockerWin(\\'d7\\')', '挂单过期或撤销']) {\n"
            "  if (html.includes(forbidden)) { console.error('FORBIDDEN', forbidden); process.exit(3); }\n"
            "}\n"
            "console.log('OK');\n"
        )
        proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stdout + proc.stderr


def test_by_version_pnl_shows_top3_and_hides_older_versions() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required")

    src_01 = (C.DASHBOARD_ASSETS_DIR / "app_01_core_and_lanes.js").read_text(encoding="utf-8")
    s_obs = src_01.index("function obsVsFcShiftLane(){")
    e_obs = src_01.index("\n// 「跟单线」", s_obs)

    versions = [
        {"version": f"v{i}", "first_date": "2026-12-10", "last_date": "2026-12-16",
         "entries": 5, "settled_entries": 5, "wins": 3, "hit_rate": 0.6,
         "avg_price": 0.4, "cost_usdc": 10.0, "pnl_usdc": 2.0, "roi": 0.2}
        for i in range(5, 0, -1)
    ]
    payload = {
        "obs_vs_fc_shift_lane": {
            "available": True,
            "settings": {"enabled": True},
            "runtime": {},
            "evaluations": {"available": True, "total": 10},
            "by_sub_lane": [],
            "by_zone": [],
            "by_day": [],
            "by_version": versions,
        },
        "seb_edge_stop_lane": {
            "available": True,
            "settings": {"enabled": True},
            "runtime": {},
            "evaluations": {"available": True, "total": 10},
            "by_mode": [],
            "by_regime": [],
            "by_day": [],
            "by_version": versions,
            "exits": {},
        },
    }
    script = (
        "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
        "const attr = h;\n"
        f"const D = {json.dumps(payload, ensure_ascii=False)};\n"
        + src_01[s_obs:e_obs]
        + "\nconst html = obsVsFcShiftLane();\n"
        "const histRows = html.match(/<tr data-ver-hist=\"1\" hidden>/g) || [];\n"
        "if (histRows.length !== 4) { console.error('Expected 4 hidden rows (2 per table), got', histRows.length); process.exit(2); }\n"
        "const btns = html.match(/显示历史版本 \\(\\+2\\)/g) || [];\n"
        "if (btns.length !== 2) { console.error('Expected 2 toggle buttons, got', btns.length); process.exit(3); }\n"
        "if (!html.includes('默认近 3 版')) { console.error('Missing 默认近 3 版 hint'); process.exit(4); }\n"
        "console.log('OK');\n"
    )
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
