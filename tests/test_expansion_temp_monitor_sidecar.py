"""Unit tests for the read-only dual-track expansion temperature monitor sidecar."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import zlib

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import archive_expansion_temp_l2_frames as exp_arch  # noqa: E402
import update_expansion_temp_monitor_sidecar as mon  # noqa: E402


def test_build_and_render_monitor_sidecar_offline(tmp_path: Path) -> None:
    # Synthetic GISS table 1951..2026
    lines = ["Year   Jan  Feb  Mar  Apr  May  Jun  Jul  Aug  Sep  Oct  Nov  Dec    J-D"]
    for y in range(1951, 2026):
        val = 5 if y <= 1980 else min(135, 30 + (y - 1980) * 2)
        cols = " ".join(f"{val:4d}" for _ in range(12))
        lines.append(f"{y:4d}  {cols}   {val:4d}")
    lines.append("2026   108  123  130  116  113  117  125  144  139  154  174 ****   ****")
    giss_txt = "\n".join(lines)

    # Synthetic ERA5 daily 2t 1951..2026-12-26
    e_lines = ["date,2t,clim_91-20,ano_91-20,status"]
    cur = date(1951, 1, 1)
    while cur <= date(2026, 12, 26):
        base = 13.0 if 1951 <= cur.year <= 1980 else (14.42 if cur.year == 2026 else 13.6)
        e_lines.append(f"{cur.isoformat()},{base:.3f},13.200,{base-13.2:.3f},FINAL")
        cur += timedelta(days=1)
    era5_txt = "\n".join(e_lines)

    # Seed one L2 frame in tmp_path
    db_p = tmp_path / "expansion_temp_l2_frames_2026_12.sqlite"
    conn = sqlite3.connect(str(db_p))
    conn.executescript(exp_arch.SCHEMA_DDL)
    bkt_z = zlib.compress(json.dumps([
        {"b": "<1.60ºC", "i": 0, "tok": "t1", "t": 0.01, "a": [[0.95, 40.0]], "d": [[0.86, 20.0]], "ts": "1"},
    ]).encode("utf-8"))
    conn.execute(
        "INSERT INTO official_expansion_l2_frames VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("MACRO_GISS_LOTI", "GISS_LOTI_ANOMALY", "december-2026-temperature-increase-c",
         "2026-12-29T01:45Z", "december-2026-temperature-increase-c", "2026-12-28", 20, 45,
         "America/New_York", "C_0.01", "2026-12-29T01:45:10Z", "a" * 64, 1, 1, 1, bkt_z),
    )
    conn.commit()
    conn.close()
    (tmp_path / "expansion_temp_latest_status.json").write_text(
        json.dumps({"slots": 3, "rows": 178, "last_slot_utc": "2026-12-29T01:45Z", "size_mb": 0.19}),
        encoding="utf-8",
    )

    # Seed one E2E SSOT DB in tmp_path to verify enriched cockpit fields (bucket ladder, SBL contrib, MTM)
    from bayes_basket_target.expansion_temp_pipeline import open_expansion_ssot

    ssot_p = tmp_path / "expansion_temp_ssot.db"
    s_conn = open_expansion_ssot(ssot_p)
    tmin_bkt_z = zlib.compress(json.dumps([
        {"b": "8°C", "i": 0, "tok": "tm8", "t": 0.01, "a": [[0.25, 30.0]], "d": [[0.22, 20.0]], "ts": "1"},
        {"b": "9°C", "i": 1, "tok": "tm9", "t": 0.01, "a": [[0.42, 40.0]], "d": [[0.40, 35.0]], "ts": "1"},
        {"b": "10°C", "i": 2, "tok": "tm10", "t": 0.01, "a": [[0.10, 10.0]], "d": [[0.01, 10.0]], "ts": "1"},
    ]).encode("utf-8"))
    conn2 = sqlite3.connect(str(db_p))
    conn2.execute(
        "INSERT INTO official_expansion_l2_frames VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DAILY_TMIN", "LFPB", "2026-12-29", "2026-12-29T01:45Z",
         "lowest-temperature-in-paris-on-december-29-2026", "2026-12-29", 2, 45,
         "Europe/Paris", "C", "2026-12-29T01:45:10Z", "b" * 64, 3, 3, 3, tmin_bkt_z),
    )
    conn2.commit()
    conn2.close()

    with s_conn:
        s_conn.execute(
            "INSERT INTO expansion_market_registry VALUES (?,?,?,?,?,?,?,?)",
            ("DAILY_TMIN", "LFPB", "2026-12-29", "lowest-temperature-in-paris-on-december-29-2026",
             "Europe/Paris", "C", "[]", "2026-12-29T01:45:10Z"),
        )
        s_conn.execute(
            "INSERT INTO expansion_latest_envelopes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("DAILY_TMIN", "LFPB", "2026-12-29", "env_1", "P1_TMIN", "2026-12-29T01:46:00Z",
             2.75, 0.28, 8.85, 0.95, 9.0, 9.0, 600.0,
             json.dumps({"8°C": 0.28, "9°C": 0.72, "10°C": 0.0}),
             json.dumps({"n_det_systems": 7, "n_ens_systems": 6, "lo_c": [7.5, 8.5, 9.5], "hi_c": [8.5, 9.5, 10.5], "sbl_x6": [1.2, 0.1, 0.0, 0.0, 0.0, 0.0]}),
             "sha_art"),
        )
        s_conn.execute(
            "INSERT INTO expansion_order_intents VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("exp_int_1", "idem_1234567890abcdef", "dec_1", "daily_tmin_sbl_v1",
             "DAILY_TMIN", "LFPB", "2026-12-29", "lowest-temperature-in-paris-on-december-29-2026",
             "9°C", "tm9", 0.36, 7.5, 2.7, "shadow_forward_no_live", "SHADOW_FILLED",
             0.36, 7.5, 2.7, json.dumps({"order_type": "FOK", "post_only": False, "idempotency_key": "idem_1234567890abcdef"}),
             "{}", "2026-12-29T01:46:05Z", None, None, None, None),
        )
    s_conn.close()

    payload = mon.build_monitor_payload(
        now_utc=datetime(2026, 12, 29, 1, 50, tzinfo=timezone.utc),
        archive_dir=tmp_path,
        cache_dir=tmp_path / "cache",
        expansion_ssot_db=ssot_p,
        giss_text=giss_txt,
        era5_2t_text=era5_txt,
    )
    assert payload["l2_archiver"]["slots_accumulated"] == 3
    assert len(payload["go_live_readiness"]["gates"]) == 5
    dec_mkt = payload["track2_macro_giss_loti"]["markets"][0]
    assert dec_mkt["rows"][0]["bucket"] == "<1.60ºC"
    assert dec_mkt["rows"][0]["edge_vs_ask"] is not None
    assert len(payload["track2_macro_giss_loti"]["trajectory_chart"]["era5_recent_45d"]) == 45

    all_sc = payload["e2e_ledger"]["envelopes_summary"]["all_tmin_scopes"]
    assert len(all_sc) == 1
    assert all_sc[0]["city_zh"] == "巴黎"
    assert len(all_sc[0]["buckets"]) == 3
    assert all_sc[0]["buckets"][2]["is_dead_ceiling"] is True  # 10°C > R_min 9°C ceiling!
    assert len(all_sc[0]["sbl_contrib_c"]) == 6

    ord0 = payload["e2e_ledger"]["orders_summary"]["recent_intents"][0]
    assert ord0["live_bid"] == 0.40
    assert ord0["unrealized_pnl_usdc"] == round(7.5 * 0.40 - 2.7, 2)  # +$0.30 live MTM!

    sb = payload["e2e_ledger"]["strategy_board"]
    assert sb["by_lane"]["daily_tmin_sbl"]["entries"] == 1
    assert sb["by_lane"]["daily_tmin_sbl"]["pending_entries"] == 1
    assert sb["by_lane"]["daily_tmin_sbl"]["mtm_unrealized_pnl_usdc"] == 0.30
    assert sb["by_lane"]["daily_tmin_sbl"]["by_price_band"][1]["entries"] == 1  # mid [0.30, 0.55)
    assert sb["by_day"][0]["event_date"] == "2026-12-29"
    assert sb["by_day"][0]["tmin_entries"] == 1
    assert sb["by_day"][0]["mtm_unrealized_pnl_usdc"] == 0.30

    html_str = mon.render_standalone_monitor_html(payload)
    assert "温度新市场双线只读监控面板" in html_str
    assert "&lt;1.60ºC" in html_str
