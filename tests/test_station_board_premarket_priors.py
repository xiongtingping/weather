"""Tests for read-only pre-market physical prior signals panel on the station-day board."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bayes_basket_target.station_day_board import _premarket_capture_progress, _premarket_priors_brief

ROOT = Path(__file__).resolve().parents[1]
JS_ASSET = ROOT / "scripts" / "dashboard_assets" / "app_06_station_day_sky_mos.js"


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE calibration_station_forecast_upper_air_hourly_version (
            station_id TEXT,
            local_date TEXT,
            captured_at_utc TEXT,
            capture_mode TEXT,
            hourly_upper_air_json TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE calibration_station_forecast_lowcloud_hourly_version (
            station_id TEXT,
            local_date TEXT,
            captured_at_utc TEXT,
            capture_mode TEXT,
            fc_low_09_15h_pct REAL,
            fc_mid_09_15h_pct REAL,
            fc_high_09_15h_pct REAL,
            t2m_dtr_c REAL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE calibration_station_forecast_physics (
            station_id TEXT,
            local_date TEXT,
            capture_mode TEXT,
            captured_at_utc TEXT,
            windspeed_10m_max REAL
        )
        """
    )
    return conn


def _sample_hourly_sky(*, peak_hour: int = 14, low_cloud: float = 18.0) -> dict:
    rows = []
    for hr in range(24):
        temp = 10.0 + (12.0 - abs(hr - peak_hour) * 0.9)
        rows.append(
            {
                "hour": hr,
                "forecast": {
                    "temp_c": round(temp, 1),
                    "cloud_low": low_cloud if 9 <= hr <= 15 else 5.0,
                    "wind_mps": 4.0 if hr != 14 else 6.5,
                },
            }
        )
    return {"rows": rows}


def test_premarket_priors_brief_ssot_full() -> None:
    conn = _make_conn()
    upper = {
        "t925_c": [6.0] * 14 + [11.2] + [10.0] * 9,
        "t850_c": [2.0] * 6 + [2.5] * 8 + [5.0] + [4.6] + [4.0] * 8,
        "blh_m": [200.0] * 11 + [900.0, 1200.0, 1520.0, 1480.0, 1300.0, 1000.0] + [300.0] * 7,
    }
    conn.execute(
        "INSERT INTO calibration_station_forecast_upper_air_hourly_version VALUES (?,?,?,?,?)",
        ("ZUUU", "2026-12-16", "2026-12-16T02:00:00Z", "forward", json.dumps(upper)),
    )
    conn.execute(
        "INSERT INTO calibration_station_forecast_lowcloud_hourly_version VALUES (?,?,?,?,?,?,?,?)",
        ("ZUUU", "2026-12-16", "2026-12-16T02:05:00Z", "forward", 14.3, 22.0, 65.5, 11.8),
    )

    out = _premarket_priors_brief(
        conn,
        "zuuu",
        "2026-12-16",
        inv_fog={"windspeed_10m_max": 24.4, "wind_med_kmh": 12.2},
        hourly_sky=_sample_hourly_sky(peak_hour=14),
    )
    assert out is not None
    assert out["lapse_925_850_14h_c"] == 6.2
    assert out["t925_14h_c"] == 11.2
    assert out["t850_14h_c"] == 5.0
    assert out["blh_pk_m"] == 1520.0
    assert out["blh_vent"] == 0.76
    assert out["fc_low_09_15h_pct"] == 14.3
    assert out["fc_mid_09_15h_pct"] == 22.0
    assert out["fc_high_09_15h_pct"] == 65.5
    assert out["lowcloud_source"] == "ssot_forward"
    assert out["t2m_dtr_c"] == 11.8
    assert out["peak_local_hour"] == 14
    assert out["peak_off_noon_h"] == 0.0
    assert out["t850_adv_day_c"] == 2.1
    assert out["windspeed_10m_max_kmh"] == 24.4
    assert out["wind_med_kmh"] == 12.2


def test_premarket_priors_brief_hourly_sky_fallback_and_off_noon_peak() -> None:
    conn = sqlite3.connect(":memory:")  # No tables at all
    out = _premarket_priors_brief(
        conn,
        "EGLL",
        "2026-12-16",
        inv_fog=None,
        hourly_sky=_sample_hourly_sky(peak_hour=10, low_cloud=72.0),
    )
    assert out is not None
    assert out["lapse_925_850_14h_c"] is None
    assert out["blh_pk_m"] is None
    assert out["fc_low_09_15h_pct"] == 72.0
    assert out["lowcloud_source"] == "hourly_sky_fallback"
    assert out["peak_local_hour"] == 10
    assert out["peak_off_noon_h"] == 3.5
    assert out["t2m_dtr_c"] is not None and out["t2m_dtr_c"] > 0
    assert out["windspeed_10m_max_kmh"] == 23.4


def test_premarket_priors_brief_returns_none_when_empty() -> None:
    conn = sqlite3.connect(":memory:")
    assert _premarket_priors_brief(conn, "ZUUU", "2026-01-01", inv_fog=None, hourly_sky=None) is None


def test_premarket_capture_progress_counts_and_excludes_future_dates() -> None:
    conn = _make_conn()
    today = datetime.now(timezone.utc).date()
    # Insert 35 historical+today days for upper_air (pilot_ready) + 2 future days that must be excluded
    for offset in range(35):
        d = (today - timedelta(days=offset)).isoformat()
        conn.execute(
            "INSERT INTO calibration_station_forecast_upper_air_hourly_version VALUES (?,?,?,?,?)",
            ("ZUUU", d, f"{d}T01:00:00Z", "forward", "{}"),
        )
    for future_off in (1, 2):
        d = (today + timedelta(days=future_off)).isoformat()
        conn.execute(
            "INSERT INTO calibration_station_forecast_upper_air_hourly_version VALUES (?,?,?,?,?)",
            ("ZUUU", d, f"{today.isoformat()}T01:00:00Z", "forward", "{}"),
        )
    # Insert 2 stations today for lowcloud (collecting, 1 day)
    for st in ("ZUUU", "MMMX"):
        conn.execute(
            "INSERT INTO calibration_station_forecast_lowcloud_hourly_version VALUES (?,?,?,?,?,?,?,?)",
            (st, today.isoformat(), f"{today.isoformat()}T02:00:00Z", "forward", 10.0, 20.0, 30.0, 9.0),
        )
    # Insert 65 days for physics (ready)
    for offset in range(65):
        d = (today - timedelta(days=offset)).isoformat()
        conn.execute(
            "INSERT INTO calibration_station_forecast_physics VALUES (?,?,?,?,?)",
            ("ZUUU", d, "forward", f"{d}T01:00:00Z", 15.0),
        )

    prog = _premarket_capture_progress(conn)
    assert prog is not None
    assert prog["upper_air"]["days_collected"] == 35
    assert prog["upper_air"]["status"] == "pilot_ready"
    assert prog["upper_air"]["days_to_pilot"] == 0
    assert prog["upper_air"]["days_to_full"] == 25
    assert prog["upper_air"]["eta_full_date"] == (today + timedelta(days=25)).isoformat()

    assert prog["lowcloud"]["days_collected"] == 1
    assert prog["lowcloud"]["today_stations"] == 2
    assert prog["lowcloud"]["status"] == "collecting"
    assert prog["lowcloud"]["days_to_pilot"] == 29
    assert prog["lowcloud"]["days_to_full"] == 59

    assert prog["physics"]["days_collected"] == 65
    assert prog["physics"]["status"] == "ready"
    assert prog["physics"]["pct_full"] == 100.0
    assert prog["physics"]["eta_full_date"] is None


def test_js_premarket_priors_panel_renders_clean_chinese() -> None:
    # Verify syntax of the modified JS asset first
    chk = subprocess.run(["node", "--check", str(JS_ASSET)], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, f"JS syntax error: {chk.stderr}"

    # Extract sdPremarketPriorsPanel and evaluate in Node with minimal stubs
    js_src = JS_ASSET.read_text(encoding="utf-8")
    start = js_src.index("function sdPremarketPriorsPanel(day){")
    end = js_src.index("\nfunction sdNgrRadShiftAt(", start)
    fn_src = js_src[start:end]

    runner = f"""
const sdEsc = s => String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
const sdN = (v, d=1) => v == null ? "—" : Number(v).toFixed(d);
const sdSg = (v, d=1) => v == null ? "—" : (Number(v) >= 0 ? "+" : "") + Number(v).toFixed(d);
const sdLocal = s => String(s).slice(11, 16);
const sdTemp = (v, d=1) => v == null ? "—" : Number(v).toFixed(d) + "°C";
const sdTempSg = (v, d=1) => v == null ? "—" : (Number(v) >= 0 ? "+" : "") + Number(v).toFixed(d) + "°C";
const sdTempDiff = (v, d=1) => v == null ? "—" : Number(v).toFixed(d) + "°C";
{fn_src}

const emptyHtml = sdPremarketPriorsPanel({{ role: "today" }});
if (emptyHtml !== "") throw new Error("expected empty string when premarket_priors missing");

const basePriors = {{
  lapse_925_850_14h_c: 6.2,
  t925_14h_c: 11.2,
  t850_14h_c: 5.0,
  blh_pk_m: 1520,
  blh_vent: 0.76,
  fc_low_09_15h_pct: 12.0,
  fc_mid_09_15h_pct: 18.0,
  fc_high_09_15h_pct: 40.0,
  t2m_dtr_c: 12.4,
  peak_local_hour: 14,
  peak_off_noon_h: 0.0,
  t850_06h_c: 2.5,
  t850_15h_c: 4.6,
  t850_adv_day_c: 2.1,
  windspeed_10m_max_kmh: 25.0,
  wind_med_kmh: 12.0,
  upper_air_captured_at_utc: "2026-12-16T02:00:00Z",
  lowcloud_captured_at_utc: "2026-12-16T02:05:00Z",
  lowcloud_source: "ssot_forward",
}};

// Verify GFS 74-day verified closure badges & 3 status cards
const htmlClosed = sdPremarketPriorsPanel({{
  role: "today",
  premarket_priors: {{
    ...basePriors,
    capture_progress: {{
      pilot_target_days: 30, full_target_days: 60, total_stations: 49,
      upper_air: {{ days_collected: 12, first_date: "2026-12-05", today_stations: 49, status: "collecting" }},
      lowcloud: {{ days_collected: 1, first_date: "2026-12-16", today_stations: 33, status: "collecting" }},
      physics: {{ days_collected: 125, first_date: "2026-08-14", today_stations: 49, status: "ready" }},
    }},
  }},
}});
const cardCount = (htmlClosed.match(/class="sd-priors-item /g) || []).length;
const progCount = (htmlClosed.match(/class="sd-priors-prog-card /g) || []).length;
if (cardCount !== 6 || progCount !== 3) throw new Error(`expected 6+3 cards, got ${{cardCount}}+${{progCount}}`);
for (const expected of [
  "今日盘前物理参考",
  "层结稳定度",
  "边界层高度",
  "低云量",
  "日较差 / 峰值",
  "850hPa 平流",
  "日最大风速",
  "数据存档 · 物理 125 天 · 高空 12 天 · 低云 1 天",
  "今日 33/49 站",
]) {{
  if (!htmlClosed.includes(expected)) throw new Error("missing expected label: " + expected);
}}
for (const banned of ["GFS 74 天", "GFS 74天", "C2_WIND_SD", "仅作盘前只读参考", "今日先验综合解读"]) {{
  if (htmlClosed.includes(banned)) throw new Error("unexpected noisy label: " + banned);
}}
for (const g of ["μ", "σ", "Δ", "φ"]) {{
  if (htmlClosed.includes(g)) throw new Error("unexpected Greek symbol in rendered panel: " + g);
}}
console.log("OK:" + cardCount + "+" + progCount);
"""
    res = subprocess.run(["node", "-e", runner], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node render test failed: {res.stderr}"
    assert "OK:6+3" in res.stdout
