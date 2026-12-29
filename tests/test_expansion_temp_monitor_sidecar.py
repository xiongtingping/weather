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

    payload = mon.build_monitor_payload(
        now_utc=datetime(2026, 12, 29, 1, 50, tzinfo=timezone.utc),
        archive_dir=tmp_path,
        cache_dir=tmp_path / "cache",
        giss_text=giss_txt,
        era5_2t_text=era5_txt,
    )
    assert payload["l2_archiver"]["slots_accumulated"] == 3
    dec_mkt = payload["track2_macro_giss_loti"]["markets"][0]
    assert dec_mkt["rows"][0]["bucket"] == "<1.60ºC"
    assert dec_mkt["rows"][0]["edge_vs_ask"] is not None

    html_str = mon.render_standalone_monitor_html(payload)
    assert "温度新市场双线只读监控面板" in html_str
    assert "&lt;1.60ºC" in html_str
