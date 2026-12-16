#!/usr/bin/env python3
"""Capture the models' own radiation and wind forecasts per station-day.

The temperature lane extracts one variable from the model archives, and the
day's radiation is the physics those models get right while mis-translating
it to the surface.  Measured 2026-08-14 over 5,230 station-days: the
*forecast* daily shortwave radiation correlates +0.189 with the standardised
temperature residual, against +0.191 for the reanalysis actual -- the
forecast loses essentially nothing, because the error is in the coupling to
screen temperature, not in the radiation itself.  Shifting the served
distribution by 0.15 sigma per standardised unit gains 2.07% CRPS and 12.7%
NLL, twice what the forecaster's TAF fields reach and over every station-day
rather than the 17 stations that publish a TX.

The same request carries ``hourly=precipitation`` since 2026-09-23, kept in
its own append-only version table (see ``PRECIP_HOURLY_TABLE`` below).

Two modes, one table.  ``historical`` reads the archived past forecasts that
the OOS holdout needs to fit and score against; ``forward`` reads the live
forecast for the days being traded.  Both are the same quantity -- what the
models said before the day happened -- so they share a table and a
normalisation.

Provenance is the same narrow class as the same-day climatology: these are
aggregator-served model output at the station's coordinates, so they are
**reference covariates only** -- never a truth, never a settlement value,
never a P0 probability authority, and never a substitute for an official
observation.  They condition a shift; they do not assert a temperature.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target.contracts import content_sha256  # noqa: E402
from bayes_basket_target.station_registry import (  # noqa: E402
    station_coordinates,
)

HISTORICAL_BASE_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
FORWARD_BASE_URL = "https://api.open-meteo.com/v1/forecast"
DAILY_FIELDS = (
    "shortwave_radiation_sum,windspeed_10m_max,"
    "cloudcover_mean,precipitation_sum"
)
USER_AGENT = "weather-forecast-physics/1.0"
SOURCE_ID = "OPEN_METEO_MODEL_FORECAST"
TABLE = "calibration_station_forecast_physics"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
REQUEST_SPACING_SECONDS = 0.8
# The resident kills a forward run at 300 s (weather_basket_yes_daemon
# ``_refresh_forecast_physics``).  Measured 2026-10-08 03:31Z: a loaded host
# took ~15 s a station, the kill came after 19 of 48 and took the receipt with
# it, and because the round always started at CYYZ the 29 stations from LFPB
# on kept their 10-07 09:31Z forecast.  So a forward round starts with the
# station whose last forward capture is oldest and stops starting fetches at
# this deadline; the ones it did not reach go first next round.  Fetching all
# 48 takes ~110 s; the worst case after the deadline is one fetch at curl's
# 90 s cap plus the 60 s wait for the write lock, so 150 + 90 + 60 = 300.
FORWARD_DEADLINE_SECONDS = 150.0

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    station_id TEXT NOT NULL,
    local_date TEXT NOT NULL,
    source_id TEXT NOT NULL,
    shortwave_radiation_sum REAL,
    windspeed_10m_max REAL,
    cloudcover_mean REAL,
    precipitation_sum REAL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    settlement_timezone TEXT NOT NULL,
    capture_mode TEXT NOT NULL,
    captured_at_utc TEXT NOT NULL,
    reference_only INTEGER NOT NULL CHECK (reference_only = 1),
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (station_id, local_date, source_id)
)
"""
INDEX = (
    f"CREATE INDEX IF NOT EXISTS {TABLE}_station_idx "
    f"ON {TABLE}(station_id, local_date)"
)

# The table above keeps one row per station-day and every forward capture
# replaces it, so a day's row is rewritten until the evening of the day
# itself.  Measured 2026-09-21: 1,616 of the 1,745 past forward rows were last
# written between 18:00 and 24:00 local on their own event day.  A holdout
# that reads it scores a same-day radiation against a P0 that was served a
# forecast one to two days ahead -- and the forecast that was served is gone.
#
# The version table keeps every distinct content with the moment it was first
# captured, append-only, so a sample can resolve "the latest version captured
# at or before my cutoff".  A version holds from its captured_at until the
# next version of the same key.  ``capture_mode='historical'`` versions come
# from the stitched short-lead historical-forecast API and are captured after
# the day; they are never an as-of forecast.  The table above is unchanged and
# still what serving reads.
VERSION_TABLE = f"{TABLE}_version"
COLUMNS = (
    "station_id,local_date,source_id,shortwave_radiation_sum,"
    "windspeed_10m_max,cloudcover_mean,precipitation_sum,"
    "latitude,longitude,settlement_timezone,capture_mode,"
    "captured_at_utc,reference_only,content_sha256"
)
VERSION_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {VERSION_TABLE} (
    station_id TEXT NOT NULL,
    local_date TEXT NOT NULL,
    source_id TEXT NOT NULL,
    shortwave_radiation_sum REAL,
    windspeed_10m_max REAL,
    cloudcover_mean REAL,
    precipitation_sum REAL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    settlement_timezone TEXT NOT NULL,
    capture_mode TEXT NOT NULL,
    captured_at_utc TEXT NOT NULL,
    reference_only INTEGER NOT NULL CHECK (reference_only = 1),
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (station_id, local_date, source_id, captured_at_utc)
)
"""
VERSION_TRIGGERS = tuple(
    f"CREATE TRIGGER IF NOT EXISTS {VERSION_TABLE}_no_{verb.lower()} "
    f"BEFORE {verb} ON {VERSION_TABLE} BEGIN "
    f"SELECT RAISE(ABORT, '{VERSION_TABLE}_append_only'); END"
    for verb in ("UPDATE", "DELETE")
)
# Copy the current row into the versions unless the latest version of its
# key already carries the same content (a capture that changed nothing is not
# a new version; A -> B -> A is three).
VERSION_COPY = f"""
INSERT OR IGNORE INTO {VERSION_TABLE} ({COLUMNS})
SELECT {COLUMNS} FROM {TABLE} m
WHERE {{where}} AND NOT EXISTS (
    SELECT 1 FROM {VERSION_TABLE} v
    WHERE v.station_id=m.station_id AND v.local_date=m.local_date
      AND v.source_id=m.source_id AND v.content_sha256=m.content_sha256
      AND v.captured_at_utc=(
          SELECT MAX(w.captured_at_utc) FROM {VERSION_TABLE} w
          WHERE w.station_id=m.station_id AND w.local_date=m.local_date
            AND w.source_id=m.source_id
      )
)
"""


# Hourly precipitation, same request (user, 2026-09-23: 「采集降水」, 「有信息
# 就上，哪怕改进一点」).  The daily sum above says whether a day is wet; the
# hour says whether the rain falls before the afternoon maximum or after it,
# and only the former can move a daily high (measured 2026-09-23 on the
# reports: rain before 15:00 local −0.23°C on both the model's and the
# market's centre, rain only after the maximum −0.06°C).  One append-only
# version table, keyed by capture instant, so a decision can resolve the
# version it could have read; ``capture_mode='historical'`` rows come from
# the stitched short-lead archive and are never an as-of value.  The
# aggregates are derived in the capturer from the hourly series and carry
# the series that made them, so a reader never re-derives them differently.
HOURLY_FIELDS = "precipitation"
HOURLY_REQUEST_FIELDS = (
    "precipitation,temperature_2m,relative_humidity_2m,"
    "dew_point_2m,temperature_850hPa,temperature_925hPa,"
    "temperature_700hPa,boundary_layer_height,wind_speed_10m,"
    "cloud_cover_low,cloud_cover_mid,cloud_cover_high"
)
PRECIP_HOURLY_TABLE = "calibration_station_forecast_precip_hourly_version"
UPPER_AIR_HOURLY_TABLE = "calibration_station_forecast_upper_air_hourly_version"
UPPER_AIR_HOURLY_COLUMNS = (
    "station_id,local_date,source_id,captured_at_utc,capture_mode,"
    "hourly_upper_air_json,latitude,longitude,settlement_timezone,"
    "reference_only,content_sha256"
)
UPPER_AIR_HOURLY_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {UPPER_AIR_HOURLY_TABLE} (
    station_id TEXT NOT NULL,
    local_date TEXT NOT NULL,
    source_id TEXT NOT NULL,
    captured_at_utc TEXT NOT NULL,
    capture_mode TEXT NOT NULL CHECK (capture_mode IN ('forward','historical')),
    hourly_upper_air_json TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    settlement_timezone TEXT NOT NULL,
    reference_only INTEGER NOT NULL CHECK (reference_only = 1),
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (station_id, local_date, source_id, captured_at_utc)
)
"""
UPPER_AIR_HOURLY_INDEX = (
    f"CREATE INDEX IF NOT EXISTS {UPPER_AIR_HOURLY_TABLE}_day_idx "
    f"ON {UPPER_AIR_HOURLY_TABLE}(station_id, local_date, captured_at_utc)"
)
UPPER_AIR_HOURLY_TRIGGERS = tuple(
    f"CREATE TRIGGER IF NOT EXISTS {UPPER_AIR_HOURLY_TABLE}_no_{verb.lower()} "
    f"BEFORE {verb} ON {UPPER_AIR_HOURLY_TABLE} BEGIN "
    f"SELECT RAISE(ABORT, '{UPPER_AIR_HOURLY_TABLE}_append_only'); END"
    for verb in ("UPDATE", "DELETE")
)
LOWCLOUD_HOURLY_TABLE = "calibration_station_forecast_lowcloud_hourly_version"
LOWCLOUD_HOURLY_COLUMNS = (
    "station_id,local_date,source_id,captured_at_utc,capture_mode,"
    "hourly_lowcloud_json,fc_low_09_15h_pct,fc_mid_09_15h_pct,"
    "fc_high_09_15h_pct,t2m_dtr_c,latitude,longitude,settlement_timezone,"
    "reference_only,content_sha256"
)
LOWCLOUD_HOURLY_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {LOWCLOUD_HOURLY_TABLE} (
    station_id TEXT NOT NULL,
    local_date TEXT NOT NULL,
    source_id TEXT NOT NULL,
    captured_at_utc TEXT NOT NULL,
    capture_mode TEXT NOT NULL CHECK (capture_mode IN ('forward','historical')),
    hourly_lowcloud_json TEXT NOT NULL,
    fc_low_09_15h_pct REAL,
    fc_mid_09_15h_pct REAL,
    fc_high_09_15h_pct REAL,
    t2m_dtr_c REAL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    settlement_timezone TEXT NOT NULL,
    reference_only INTEGER NOT NULL CHECK (reference_only = 1),
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (station_id, local_date, source_id, captured_at_utc)
)
"""
LOWCLOUD_HOURLY_INDEX = (
    f"CREATE INDEX IF NOT EXISTS {LOWCLOUD_HOURLY_TABLE}_day_idx "
    f"ON {LOWCLOUD_HOURLY_TABLE}(station_id, local_date, captured_at_utc)"
)
LOWCLOUD_HOURLY_TRIGGERS = tuple(
    f"CREATE TRIGGER IF NOT EXISTS {LOWCLOUD_HOURLY_TABLE}_no_{verb.lower()} "
    f"BEFORE {verb} ON {LOWCLOUD_HOURLY_TABLE} BEGIN "
    f"SELECT RAISE(ABORT, '{LOWCLOUD_HOURLY_TABLE}_append_only'); END"
    for verb in ("UPDATE", "DELETE")
)
INVERSION_FOG_TABLE = "calibration_station_forecast_inversion_fog_version"
INVERSION_FOG_COLUMNS = (
    "station_id,local_date,source_id,captured_at_utc,capture_mode,"
    "morning_rh_mean_pct,morning_dewpoint_dep_c,morning_temp_2m_08h_c,"
    "temp_850hpa_08h_c,inversion_850_2m_08h_c,windspeed_10m_max,precipitation_sum,"
    "daytime_rh_10_15h_pct,daytime_wind_10_15h_kmh,"
    "latitude,longitude,settlement_timezone,reference_only,content_sha256"
)
INVERSION_FOG_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {INVERSION_FOG_TABLE} (
    station_id TEXT NOT NULL,
    local_date TEXT NOT NULL,
    source_id TEXT NOT NULL,
    captured_at_utc TEXT NOT NULL,
    capture_mode TEXT NOT NULL CHECK (capture_mode IN ('forward','historical')),
    morning_rh_mean_pct REAL,
    morning_dewpoint_dep_c REAL,
    morning_temp_2m_08h_c REAL,
    temp_850hpa_08h_c REAL,
    inversion_850_2m_08h_c REAL,
    windspeed_10m_max REAL,
    precipitation_sum REAL,
    daytime_rh_10_15h_pct REAL,
    daytime_wind_10_15h_kmh REAL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    settlement_timezone TEXT NOT NULL,
    reference_only INTEGER NOT NULL CHECK (reference_only = 1),
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (station_id, local_date, source_id, captured_at_utc)
)
"""
INVERSION_FOG_INDEX = (
    f"CREATE INDEX IF NOT EXISTS {INVERSION_FOG_TABLE}_day_idx "
    f"ON {INVERSION_FOG_TABLE}(station_id, local_date, captured_at_utc)"
)
INVERSION_FOG_TRIGGERS = tuple(
    f"CREATE TRIGGER IF NOT EXISTS {INVERSION_FOG_TABLE}_no_{verb.lower()} "
    f"BEFORE {verb} ON {INVERSION_FOG_TABLE} BEGIN "
    f"SELECT RAISE(ABORT, '{INVERSION_FOG_TABLE}_append_only'); END"
    for verb in ("UPDATE", "DELETE")
)
# Open-Meteo's hourly precipitation is the total of the preceding hour, so the
# value stamped 15:00 covers 14:00–15:00: hours 0..15 are "before the peak".
PRECIP_PEAK_HOUR = 15
PRECIP_WET_HOUR_MM = 0.1
PRECIP_HOURLY_COLUMNS = (
    "station_id,local_date,source_id,captured_at_utc,capture_mode,"
    "hourly_precip_mm_json,precip_sum_mm,precip_before_peak_mm,"
    "precip_after_peak_mm,first_wet_hour,wet_hours,peak_hour,"
    "latitude,longitude,settlement_timezone,reference_only,content_sha256"
)
PRECIP_HOURLY_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {PRECIP_HOURLY_TABLE} (
    station_id TEXT NOT NULL,
    local_date TEXT NOT NULL,
    source_id TEXT NOT NULL,
    captured_at_utc TEXT NOT NULL,
    capture_mode TEXT NOT NULL CHECK (capture_mode IN ('forward','historical')),
    hourly_precip_mm_json TEXT NOT NULL,
    precip_sum_mm REAL NOT NULL CHECK (precip_sum_mm >= 0),
    precip_before_peak_mm REAL NOT NULL CHECK (precip_before_peak_mm >= 0),
    precip_after_peak_mm REAL NOT NULL CHECK (precip_after_peak_mm >= 0),
    first_wet_hour INTEGER,
    wet_hours INTEGER NOT NULL CHECK (wet_hours >= 0),
    peak_hour INTEGER NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    settlement_timezone TEXT NOT NULL,
    reference_only INTEGER NOT NULL CHECK (reference_only = 1),
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (station_id, local_date, source_id, captured_at_utc)
)
"""
PRECIP_HOURLY_INDEX = (
    f"CREATE INDEX IF NOT EXISTS {PRECIP_HOURLY_TABLE}_day_idx "
    f"ON {PRECIP_HOURLY_TABLE}(station_id, local_date, captured_at_utc)"
)
PRECIP_HOURLY_TRIGGERS = tuple(
    f"CREATE TRIGGER IF NOT EXISTS {PRECIP_HOURLY_TABLE}_no_{verb.lower()} "
    f"BEFORE {verb} ON {PRECIP_HOURLY_TABLE} BEGIN "
    f"SELECT RAISE(ABORT, '{PRECIP_HOURLY_TABLE}_append_only'); END"
    for verb in ("UPDATE", "DELETE")
)


def hourly_precipitation_days(payload: dict) -> dict[str, dict[str, float]]:
    """The hourly series grouped by local date: ``{date: {"HH": mm}}``.

    A missing value voids the whole day rather than reading as zero; a local
    hour that occurs twice (the autumn clock change) adds up.
    """

    hourly = payload.get("hourly") or {}
    stamps = hourly.get("time") or []
    values = hourly.get(HOURLY_FIELDS) or []
    days: dict[str, dict[str, float]] = {}
    voided: set[str] = set()
    for stamp, value in zip(stamps, values):
        text = str(stamp)
        if len(text) < 13:
            continue
        day, hour = text[:10], text[11:13]
        if value is None:
            voided.add(day)
            continue
        days.setdefault(day, {})
        days[day][hour] = days[day].get(hour, 0.0) + float(value)
    return {day: hours for day, hours in days.items() if day not in voided and len(hours) >= 23}


def hourly_precipitation_aggregates(hours: dict[str, float]) -> dict:
    """What the served term will read, derived once, here."""

    ordered = sorted((int(hour), float(mm)) for hour, mm in hours.items())
    before = sum(mm for hour, mm in ordered if hour <= PRECIP_PEAK_HOUR)
    after = sum(mm for hour, mm in ordered if hour > PRECIP_PEAK_HOUR)
    wet = [hour for hour, mm in ordered if mm >= PRECIP_WET_HOUR_MM]
    return {
        "precip_sum_mm": round(before + after, 3),
        "precip_before_peak_mm": round(before, 3),
        "precip_after_peak_mm": round(after, 3),
        "first_wet_hour": wet[0] if wet else None,
        "wet_hours": len(wet),
        "peak_hour": PRECIP_PEAK_HOUR,
    }


def record_hourly_precipitation(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    payload: dict,
    scope: dict,
    settlement_timezone: str,
    mode: str,
    captured_at: str,
) -> dict:
    """Append one version per station-day whose hourly series changed."""

    days = hourly_precipitation_days(payload)
    versions = 0
    for local_date, hours in sorted(days.items()):
        series = {f"{int(hour):02d}": round(mm, 3) for hour, mm in sorted(hours.items())}
        identity = {
            "schema": "station_forecast_precip_hourly_v1",
            "station_id": station_id,
            "local_date": local_date,
            "source_id": SOURCE_ID,
            "hourly_precip_mm": series,
            "latitude": float(scope["latitude"]),
            "longitude": float(scope["longitude"]),
            "settlement_timezone": settlement_timezone,
        }
        digest = content_sha256(identity)
        latest = conn.execute(
            f"SELECT content_sha256 FROM {PRECIP_HOURLY_TABLE}"
            " WHERE station_id=? AND local_date=? AND source_id=?"
            " ORDER BY captured_at_utc DESC LIMIT 1",
            (station_id, local_date, SOURCE_ID),
        ).fetchone()
        if latest is not None and latest[0] == digest:
            continue
        aggregates = hourly_precipitation_aggregates(series)
        conn.execute(
            f"INSERT OR IGNORE INTO {PRECIP_HOURLY_TABLE} ({PRECIP_HOURLY_COLUMNS})"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (
                station_id, local_date, SOURCE_ID, captured_at, mode,
                json.dumps(series, sort_keys=True),
                aggregates["precip_sum_mm"], aggregates["precip_before_peak_mm"],
                aggregates["precip_after_peak_mm"], aggregates["first_wet_hour"],
                aggregates["wet_hours"], aggregates["peak_hour"],
                float(scope["latitude"]), float(scope["longitude"]),
                settlement_timezone, digest,
            ),
        )
        versions += 1
    return {"hourly_days": len(days), "hourly_versions": versions}


def hourly_inversion_fog_days(payload: dict) -> dict[str, dict[str, float | None]]:
    """Aggregate pre-event morning fog/humidity (06..10h local) and 850hPa
    inversion strength (T_850 - T_2m at 08h local) from the same Open-Meteo payload."""

    hourly = payload.get("hourly") or {}
    stamps = hourly.get("time") or []
    t2m = hourly.get("temperature_2m") or []
    rh2m = hourly.get("relative_humidity_2m") or []
    td2m = hourly.get("dew_point_2m") or []
    t850 = hourly.get("temperature_850hPa") or []
    w10h = hourly.get("wind_speed_10m") or []
    if not stamps or not (rh2m or t850):
        return {}

    daily = payload.get("daily") or {}
    d_times = daily.get("time") or []
    d_wind = daily.get("windspeed_10m_max") or []
    d_prcp = daily.get("precipitation_sum") or []
    daily_meta: dict[str, tuple[float | None, float | None]] = {}
    for idx, dt_s in enumerate(d_times):
        w_val = float(d_wind[idx]) if idx < len(d_wind) and d_wind[idx] is not None else None
        p_val = float(d_prcp[idx]) if idx < len(d_prcp) and d_prcp[idx] is not None else None
        daily_meta[str(dt_s)] = (w_val, p_val)

    by_day: dict[str, dict[str, list[float]]] = {}
    at_08: dict[str, dict[str, float]] = {}
    n_stamps = len(stamps)
    for i in range(n_stamps):
        text = str(stamps[i])
        if len(text) < 13:
            continue
        day_s, hr_s = text[:10], text[11:13]
        try:
            hr = int(hr_s)
        except ValueError:
            continue
        if hr < 6 or hr > 15:
            continue
        bucket = by_day.setdefault(day_s, {"rh": [], "dep": [], "t2": [], "t850": [], "drh": [], "dw": []})
        v_t2 = float(t2m[i]) if i < len(t2m) and t2m[i] is not None else None
        v_rh = float(rh2m[i]) if i < len(rh2m) and rh2m[i] is not None else None
        v_td = float(td2m[i]) if i < len(td2m) and td2m[i] is not None else None
        v_850 = float(t850[i]) if i < len(t850) and t850[i] is not None else None
        v_w10 = float(w10h[i]) if i < len(w10h) and w10h[i] is not None else None
        if 6 <= hr <= 10:
            if v_rh is not None:
                bucket["rh"].append(v_rh)
            if v_t2 is not None and v_td is not None:
                bucket["dep"].append(v_t2 - v_td)
            if v_t2 is not None:
                bucket["t2"].append(v_t2)
            if v_850 is not None:
                bucket["t850"].append(v_850)
            if hr == 8:
                d08 = at_08.setdefault(day_s, {})
                if v_t2 is not None:
                    d08["t2"] = v_t2
                if v_850 is not None:
                    d08["t850"] = v_850
        if 10 <= hr <= 15:
            if v_rh is not None:
                bucket["drh"].append(v_rh)
            if v_w10 is not None:
                bucket["dw"].append(v_w10)

    out: dict[str, dict[str, float | None]] = {}
    for day_s, b in sorted(by_day.items()):
        rh_mean = round(sum(b["rh"]) / len(b["rh"]), 2) if b["rh"] else None
        dep_mean = round(sum(b["dep"]) / len(b["dep"]), 3) if b["dep"] else None
        drh_mean = round(sum(b["drh"]) / len(b["drh"]), 2) if b["drh"] else None
        dw_mean = round(sum(b["dw"]) / len(b["dw"]), 2) if b["dw"] else None
        d08 = at_08.get(day_s) or {}
        t2_08 = d08.get("t2")
        if t2_08 is None and b["t2"]:
            t2_08 = sum(b["t2"]) / len(b["t2"])
        t850_08 = d08.get("t850")
        if t850_08 is None and b["t850"]:
            t850_08 = sum(b["t850"]) / len(b["t850"])
        inv = round(t850_08 - t2_08, 3) if (t850_08 is not None and t2_08 is not None) else None
        if rh_mean is None and dep_mean is None and inv is None:
            continue
        w_max, p_sum = daily_meta.get(day_s, (None, None))
        out[day_s] = {
            "morning_rh_mean_pct": rh_mean,
            "morning_dewpoint_dep_c": dep_mean,
            "morning_temp_2m_08h_c": round(t2_08, 3) if t2_08 is not None else None,
            "temp_850hpa_08h_c": round(t850_08, 3) if t850_08 is not None else None,
            "inversion_850_2m_08h_c": inv,
            "windspeed_10m_max": round(w_max, 2) if w_max is not None else None,
            "precipitation_sum": round(p_sum, 3) if p_sum is not None else None,
            "daytime_rh_10_15h_pct": drh_mean,
            "daytime_wind_10_15h_kmh": dw_mean,
        }
    return out


def record_inversion_fog(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    payload: dict,
    scope: dict,
    settlement_timezone: str,
    mode: str,
    captured_at: str,
) -> dict:
    """Append one version per station-day whose morning fog/850hPa inversion metrics changed."""

    days = hourly_inversion_fog_days(payload)
    versions = 0
    for local_date, metrics in sorted(days.items()):
        identity = {
            "schema": "station_forecast_inversion_fog_v1",
            "station_id": station_id,
            "local_date": local_date,
            "source_id": SOURCE_ID,
            **metrics,
            "latitude": float(scope["latitude"]),
            "longitude": float(scope["longitude"]),
            "settlement_timezone": settlement_timezone,
        }
        digest = content_sha256(identity)
        latest = conn.execute(
            f"SELECT content_sha256 FROM {INVERSION_FOG_TABLE}"
            " WHERE station_id=? AND local_date=? AND source_id=?"
            " ORDER BY captured_at_utc DESC LIMIT 1",
            (station_id, local_date, SOURCE_ID),
        ).fetchone()
        if latest is not None and latest[0] == digest:
            continue
        conn.execute(
            f"INSERT OR IGNORE INTO {INVERSION_FOG_TABLE} ({INVERSION_FOG_COLUMNS})"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (
                station_id, local_date, SOURCE_ID, captured_at, mode,
                metrics["morning_rh_mean_pct"], metrics["morning_dewpoint_dep_c"],
                metrics["morning_temp_2m_08h_c"], metrics["temp_850hpa_08h_c"],
                metrics["inversion_850_2m_08h_c"], metrics["windspeed_10m_max"],
                metrics["precipitation_sum"],
                metrics["daytime_rh_10_15h_pct"], metrics["daytime_wind_10_15h_kmh"],
                float(scope["latitude"]), float(scope["longitude"]),
                settlement_timezone, digest,
            ),
        )
        versions += 1
    return {"inversion_fog_days": len(days), "inversion_fog_versions": versions}


def hourly_upper_air_days(payload: dict) -> dict[str, dict[str, list[float | None]]]:
    """Extract 24-hour local-day series for (t850_c, t925_c, t700_c, blh_m)."""
    hourly = payload.get("hourly") or {}
    stamps = hourly.get("time") or []
    t850 = hourly.get("temperature_850hPa") or []
    t925 = hourly.get("temperature_925hPa") or []
    t700 = hourly.get("temperature_700hPa") or []
    blh = hourly.get("boundary_layer_height") or []
    if not stamps or (not t850 and not t700):
        return {}

    raw_by_day: dict[str, dict[int, tuple[float | None, float | None, float | None, float | None]]] = {}
    for i, stamp in enumerate(stamps):
        text = str(stamp)
        if len(text) < 13:
            continue
        day_s, hr_s = text[:10], text[11:13]
        try:
            hr = int(hr_s)
        except ValueError:
            continue
        if not (0 <= hr <= 23):
            continue
        v850 = round(float(t850[i]), 3) if i < len(t850) and t850[i] is not None else None
        v925 = round(float(t925[i]), 3) if i < len(t925) and t925[i] is not None else None
        v700 = round(float(t700[i]), 3) if i < len(t700) and t700[i] is not None else None
        vblh = round(float(blh[i]), 3) if i < len(blh) and blh[i] is not None else None
        raw_by_day.setdefault(day_s, {})[hr] = (v850, v925, v700, vblh)

    out: dict[str, dict[str, list[float | None]]] = {}
    for day_s, hmap in sorted(raw_by_day.items()):
        if len(hmap) < 23:
            continue
        arr850, arr925, arr700, arrblh = [], [], [], []
        for h in range(24):
            tup = hmap.get(h)
            if tup is None:
                tup = hmap.get(max(0, h - 1)) or hmap.get(min(23, h + 1)) or (None, None, None, None)
            arr850.append(tup[0])
            arr925.append(tup[1])
            arr700.append(tup[2])
            arrblh.append(tup[3])
        if all(v is None for v in arr850) and all(v is None for v in arr700):
            continue
        out[day_s] = {
            "t850_c": arr850,
            "t925_c": arr925,
            "t700_c": arr700,
            "blh_m": arrblh,
        }
    return out


def record_upper_air_hourly(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    payload: dict,
    scope: dict,
    settlement_timezone: str,
    mode: str,
    captured_at: str,
) -> dict:
    """Append one version per station-day whose 24h upper-air forecast changed."""
    days = hourly_upper_air_days(payload)
    versions = 0
    for local_date, series in sorted(days.items()):
        identity = {
            "schema": "station_forecast_upper_air_hourly_v1",
            "station_id": station_id,
            "local_date": local_date,
            "source_id": SOURCE_ID,
            "hourly_upper_air": series,
            "latitude": float(scope["latitude"]),
            "longitude": float(scope["longitude"]),
            "settlement_timezone": settlement_timezone,
        }
        digest = content_sha256(identity)
        latest = conn.execute(
            f"SELECT content_sha256 FROM {UPPER_AIR_HOURLY_TABLE}"
            " WHERE station_id=? AND local_date=? AND source_id=?"
            " ORDER BY captured_at_utc DESC LIMIT 1",
            (station_id, local_date, SOURCE_ID),
        ).fetchone()
        if latest is not None and latest[0] == digest:
            continue
        conn.execute(
            f"INSERT OR IGNORE INTO {UPPER_AIR_HOURLY_TABLE} ({UPPER_AIR_HOURLY_COLUMNS})"
            " VALUES (?,?,?,?,?,?,?,?,?,1,?)",
            (
                station_id,
                local_date,
                SOURCE_ID,
                captured_at,
                mode,
                json.dumps(series, sort_keys=True, separators=(",", ":")),
                float(scope["latitude"]),
                float(scope["longitude"]),
                settlement_timezone,
                digest,
            ),
        )
        versions += 1
    return {"upper_air_days": len(days), "upper_air_versions": versions}


def hourly_lowcloud_days(payload: dict) -> dict[str, dict]:
    """Extract 24h layered cloud covers (low/mid/high %) + daytime 09-15h means & 24h T2m DTR."""
    hourly = payload.get("hourly") or {}
    stamps = hourly.get("time") or []
    clow = hourly.get("cloud_cover_low") or []
    cmid = hourly.get("cloud_cover_mid") or []
    chigh = hourly.get("cloud_cover_high") or []
    t2m = hourly.get("temperature_2m") or []
    if not stamps or not clow:
        return {}

    raw_by_day: dict[str, dict[int, tuple[float | None, float | None, float | None, float | None]]] = {}
    for i, stamp in enumerate(stamps):
        text = str(stamp)
        if len(text) < 13:
            continue
        day_s, hr_s = text[:10], text[11:13]
        try:
            hr = int(hr_s)
        except ValueError:
            continue
        if not (0 <= hr <= 23):
            continue
        vl = round(float(clow[i]), 3) if i < len(clow) and clow[i] is not None else None
        vm = round(float(cmid[i]), 3) if i < len(cmid) and cmid[i] is not None else None
        vh = round(float(chigh[i]), 3) if i < len(chigh) and chigh[i] is not None else None
        vt = round(float(t2m[i]), 3) if i < len(t2m) and t2m[i] is not None else None
        raw_by_day.setdefault(day_s, {})[hr] = (vl, vm, vh, vt)

    out: dict[str, dict] = {}
    for day_s, hmap in sorted(raw_by_day.items()):
        if len(hmap) < 23:
            continue
        arr_l, arr_m, arr_h = [], [], []
        t_vals: list[float] = []
        for h in range(24):
            tup = hmap.get(h)
            if tup is None:
                tup = hmap.get(max(0, h - 1)) or hmap.get(min(23, h + 1)) or (None, None, None, None)
            arr_l.append(tup[0])
            arr_m.append(tup[1])
            arr_h.append(tup[2])
            if tup[3] is not None:
                t_vals.append(tup[3])
        if all(v is None for v in arr_l):
            continue
        day_l = [v for v in arr_l[9:16] if v is not None]
        day_m = [v for v in arr_m[9:16] if v is not None]
        day_h = [v for v in arr_h[9:16] if v is not None]
        out[day_s] = {
            "series": {
                "cloud_low_pct": arr_l,
                "cloud_mid_pct": arr_m,
                "cloud_high_pct": arr_h,
            },
            "fc_low_09_15h_pct": round(sum(day_l) / len(day_l), 3) if len(day_l) >= 4 else None,
            "fc_mid_09_15h_pct": round(sum(day_m) / len(day_m), 3) if len(day_m) >= 4 else None,
            "fc_high_09_15h_pct": round(sum(day_h) / len(day_h), 3) if len(day_h) >= 4 else None,
            "t2m_dtr_c": round(max(t_vals) - min(t_vals), 3) if len(t_vals) >= 18 else None,
        }
    return out


def record_lowcloud_hourly(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    payload: dict,
    scope: dict,
    settlement_timezone: str,
    mode: str,
    captured_at: str,
) -> dict:
    """Append one version per station-day whose 24h layered cloud / DTR forecast changed."""
    days = hourly_lowcloud_days(payload)
    versions = 0
    for local_date, item in sorted(days.items()):
        identity = {
            "schema": "station_forecast_lowcloud_hourly_v1",
            "station_id": station_id,
            "local_date": local_date,
            "source_id": SOURCE_ID,
            "hourly_lowcloud": item["series"],
            "fc_low_09_15h_pct": item["fc_low_09_15h_pct"],
            "fc_mid_09_15h_pct": item["fc_mid_09_15h_pct"],
            "fc_high_09_15h_pct": item["fc_high_09_15h_pct"],
            "t2m_dtr_c": item["t2m_dtr_c"],
            "latitude": float(scope["latitude"]),
            "longitude": float(scope["longitude"]),
            "settlement_timezone": settlement_timezone,
        }
        digest = content_sha256(identity)
        latest = conn.execute(
            f"SELECT content_sha256 FROM {LOWCLOUD_HOURLY_TABLE}"
            " WHERE station_id=? AND local_date=? AND source_id=?"
            " ORDER BY captured_at_utc DESC LIMIT 1",
            (station_id, local_date, SOURCE_ID),
        ).fetchone()
        if latest is not None and latest[0] == digest:
            continue
        conn.execute(
            f"INSERT OR IGNORE INTO {LOWCLOUD_HOURLY_TABLE} ({LOWCLOUD_HOURLY_COLUMNS})"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (
                station_id,
                local_date,
                SOURCE_ID,
                captured_at,
                mode,
                json.dumps(item["series"], sort_keys=True, separators=(",", ":")),
                item["fc_low_09_15h_pct"],
                item["fc_mid_09_15h_pct"],
                item["fc_high_09_15h_pct"],
                item["t2m_dtr_c"],
                float(scope["latitude"]),
                float(scope["longitude"]),
                settlement_timezone,
                digest,
            ),
        )
        versions += 1
    return {"lowcloud_days": len(days), "lowcloud_versions": versions}


def ensure_schema(conn: sqlite3.Connection) -> int:
    """Both tables, and every current row recorded as a version.

    The seed is idempotent: a row whose content is already the latest
    version is skipped.  Returns the number of versions it added.
    """

    conn.execute(SCHEMA)
    conn.execute(INDEX)
    conn.execute(VERSION_SCHEMA)
    for trigger in VERSION_TRIGGERS:
        conn.execute(trigger)
    conn.execute(PRECIP_HOURLY_SCHEMA)
    conn.execute(PRECIP_HOURLY_INDEX)
    for trigger in PRECIP_HOURLY_TRIGGERS:
        conn.execute(trigger)
    conn.execute(INVERSION_FOG_SCHEMA)
    existing_inv_cols = {
        str(r[1]) for r in conn.execute(f"PRAGMA table_info({INVERSION_FOG_TABLE})")
    }
    for col_name in ("daytime_rh_10_15h_pct", "daytime_wind_10_15h_kmh"):
        if col_name not in existing_inv_cols:
            conn.execute(f"ALTER TABLE {INVERSION_FOG_TABLE} ADD COLUMN {col_name} REAL")
    conn.execute(INVERSION_FOG_INDEX)
    for trigger in INVERSION_FOG_TRIGGERS:
        conn.execute(trigger)
    conn.execute(UPPER_AIR_HOURLY_SCHEMA)
    conn.execute(UPPER_AIR_HOURLY_INDEX)
    for trigger in UPPER_AIR_HOURLY_TRIGGERS:
        conn.execute(trigger)
    conn.execute(LOWCLOUD_HOURLY_SCHEMA)
    conn.execute(LOWCLOUD_HOURLY_INDEX)
    for trigger in LOWCLOUD_HOURLY_TRIGGERS:
        conn.execute(trigger)
    added = conn.execute(VERSION_COPY.format(where="1=1")).rowcount
    conn.commit()
    return int(added or 0)


def stalest_first(conn: sqlite3.Connection, stations: list[str]) -> list[str]:
    """Never-captured stations, then the oldest last forward capture first.

    Ties keep the given order (the sort is stable), so an all-fresh fleet
    runs in canonical order.
    """

    last = dict(conn.execute(
        f"SELECT station_id, MAX(captured_at_utc) FROM {TABLE}"
        " WHERE capture_mode='forward' GROUP BY station_id"
    ).fetchall())
    return sorted(stations, key=lambda station: str(last.get(station) or ""))


def write_fetched(
    conn: sqlite3.Connection,
    fetched: list[tuple[str, str, dict]],
    *,
    mode: str,
) -> list[dict]:
    """All fetched stations in one IMMEDIATE transaction, a savepoint each.

    A station whose rows fail is rolled back alone; a failure to take the
    write lock at all fails every station of the round, each saying so.
    """

    receipts: list[dict] = []
    try:
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.Error as exc:
        reason = f"{type(exc).__name__}:{str(exc)[:160]}"
        return [{"station_id": station_id, "state": "FAILED", "reason": reason}
                for station_id, _tz, _fetched in fetched]
    for station_id, settlement_timezone, payload in fetched:
        conn.execute("SAVEPOINT station_capture")
        try:
            receipt = write_station(
                conn,
                station_id=station_id,
                fetched=payload,
                settlement_timezone=settlement_timezone,
                mode=mode,
            )
            conn.execute("RELEASE station_capture")
            receipts.append({**receipt, "state": "CAPTURED"})
        except Exception as exc:  # noqa: BLE001 -- per-station isolation
            conn.execute("ROLLBACK TO station_capture")
            conn.execute("RELEASE station_capture")
            receipts.append({
                "station_id": station_id,
                "state": "FAILED",
                "reason": f"{type(exc).__name__}:{str(exc)[:160]}",
            })
    conn.commit()
    return receipts


def _fetch_json(url: str, *, timeout_seconds: int) -> dict:
    """One bounded HTTPS read through the platform trust store."""

    with tempfile.TemporaryDirectory(prefix="fcst-physics-") as root:
        temporary = Path(root)
        if shutil.disk_usage(temporary).free < MAX_RESPONSE_BYTES + 256 * 1024 * 1024:
            raise OSError("forecast_physics_min_free_space_guard")
        body_path = temporary / "body"
        completed = subprocess.run(
            [
                "/usr/bin/curl",
                "--silent", "--show-error", "--location",
                "--max-redirs", "2",
                "--proto", "=https", "--proto-redir", "=https",
                "--tlsv1.2",
                "--connect-timeout", str(timeout_seconds),
                "--max-time", str(timeout_seconds * 2),
                "--max-filesize", str(MAX_RESPONSE_BYTES),
                "--user-agent", USER_AGENT,
                "--header", "Accept: application/json",
                "--output", str(body_path),
                "--write-out", "%{http_code}",
                url,
            ],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout_seconds * 2 + 5,
        )
        if completed.returncode != 0:
            message = completed.stderr.decode("utf-8", "replace").strip()[:200]
            raise OSError(f"curl_exit_{completed.returncode}:{message}")
        status = int(completed.stdout.decode("ascii").strip() or "0")
        if status != 200:
            raise OSError(f"forecast_physics_http_status_{status}")
        return json.loads(body_path.read_text(encoding="utf-8"))


def capture_station(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    start_date: str,
    end_date: str,
    settlement_timezone: str,
    mode: str,
    timeout_seconds: int,
    hourly_only: bool = False,
) -> dict:
    """One station's capture.  ``hourly_only`` leaves the daily table alone:
    a historical backfill of the hourly lane must not overwrite the daily
    rows the forward captures wrote for the same dates."""

    fetched = fetch_station(
        station_id=station_id,
        start_date=start_date,
        end_date=end_date,
        settlement_timezone=settlement_timezone,
        mode=mode,
        timeout_seconds=timeout_seconds,
    )
    return write_station(
        conn,
        station_id=station_id,
        fetched=fetched,
        settlement_timezone=settlement_timezone,
        mode=mode,
        hourly_only=hourly_only,
    )


def fetch_station(
    *,
    station_id: str,
    start_date: str,
    end_date: str,
    settlement_timezone: str,
    mode: str,
    timeout_seconds: int,
) -> dict:
    """The network half of a capture; touches no database."""

    scope = station_coordinates(station_id)
    query = {
        "latitude": scope["latitude"],
        "longitude": scope["longitude"],
        "daily": DAILY_FIELDS,
        "hourly": HOURLY_REQUEST_FIELDS,
        "timezone": settlement_timezone,
    }
    if mode == "historical":
        query["start_date"] = start_date
        query["end_date"] = end_date
        base = HISTORICAL_BASE_URL
    else:
        query["forecast_days"] = 7
        base = FORWARD_BASE_URL
    payload = _fetch_json(
        f"{base}?{urlencode(query)}", timeout_seconds=timeout_seconds
    )
    captured_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return {"scope": scope, "payload": payload, "captured_at": captured_at}


# Freeze same-day forward daily radiation overwrites from local noon onward
# once the day already has a pre-noon forward capture (user 2026-11-25):
# Open-Meteo frequently rewrites elapsed daylight hours retroactively in
# afternoon/evening runs (21.5% of station-days jump >=25% on event_date).
SAME_DAY_FREEZE_LOCAL_HOUR = 12


def _same_day_frozen(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    local_date: str,
    settlement_timezone: str,
    captured_at: str,
    mode: str,
) -> bool:
    if mode != "forward":
        return False
    from datetime import datetime as _dt  # noqa: PLC0415
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    try:
        cap_local = _dt.fromisoformat(str(captured_at).replace("Z", "+00:00")).astimezone(ZoneInfo(settlement_timezone))
    except Exception:  # noqa: BLE001
        return False
    today_local = cap_local.date().isoformat()
    if str(local_date) > today_local:
        return False
    if str(local_date) == today_local and cap_local.hour < SAME_DAY_FREEZE_LOCAL_HOUR:
        return False
    existing = conn.execute(
        f"SELECT 1 FROM {TABLE} WHERE station_id=? AND local_date=? AND source_id=? AND capture_mode='forward' LIMIT 1",
        (station_id, str(local_date), SOURCE_ID),
    ).fetchone()
    return existing is not None


def write_station(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    fetched: dict,
    settlement_timezone: str,
    mode: str,
    hourly_only: bool = False,
) -> dict:
    """The database half: the station's rows, versions and hourly versions."""

    scope = fetched["scope"]
    payload = fetched["payload"]
    captured_at = fetched["captured_at"]
    daily = payload.get("daily") or {}
    days = daily.get("time") or []
    written = 0
    versions = 0
    frozen_skipped = 0
    for index, local_date in enumerate(days if not hourly_only else []):
        if _same_day_frozen(
            conn,
            station_id=station_id,
            local_date=str(local_date),
            settlement_timezone=settlement_timezone,
            captured_at=captured_at,
            mode=mode,
        ):
            frozen_skipped += 1
            continue
        values = {
            field: (
                float(daily[field][index])
                if daily.get(field) and daily[field][index] is not None
                else None
            )
            for field in (
                "shortwave_radiation_sum",
                "windspeed_10m_max",
                "cloudcover_mean",
                "precipitation_sum",
            )
        }
        if values["shortwave_radiation_sum"] is None:
            continue
        identity = {
            "schema": "station_forecast_physics_v1",
            "station_id": station_id,
            "local_date": str(local_date),
            "source_id": SOURCE_ID,
            **values,
            "latitude": float(scope["latitude"]),
            "longitude": float(scope["longitude"]),
            "settlement_timezone": settlement_timezone,
        }
        conn.execute(
            f"INSERT OR REPLACE INTO {TABLE}"
            "(station_id,local_date,source_id,shortwave_radiation_sum,"
            "windspeed_10m_max,cloudcover_mean,precipitation_sum,"
            "latitude,longitude,settlement_timezone,capture_mode,"
            "captured_at_utc,reference_only,content_sha256) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (
                station_id,
                str(local_date),
                SOURCE_ID,
                values["shortwave_radiation_sum"],
                values["windspeed_10m_max"],
                values["cloudcover_mean"],
                values["precipitation_sum"],
                float(scope["latitude"]),
                float(scope["longitude"]),
                settlement_timezone,
                mode,
                captured_at,
                content_sha256(identity),
            ),
        )
        versions += conn.execute(
            VERSION_COPY.format(
                where="m.station_id=? AND m.local_date=? AND m.source_id=?"
            ),
            (station_id, str(local_date), SOURCE_ID),
        ).rowcount
        written += 1
    hourly = record_hourly_precipitation(
        conn,
        station_id=station_id,
        payload=payload,
        scope=scope,
        settlement_timezone=settlement_timezone,
        mode=mode,
        captured_at=captured_at,
    )
    inv_fog = record_inversion_fog(
        conn,
        station_id=station_id,
        payload=payload,
        scope=scope,
        settlement_timezone=settlement_timezone,
        mode=mode,
        captured_at=captured_at,
    )
    upper_air = record_upper_air_hourly(
        conn,
        station_id=station_id,
        payload=payload,
        scope=scope,
        settlement_timezone=settlement_timezone,
        mode=mode,
        captured_at=captured_at,
    )
    lowcloud = record_lowcloud_hourly(
        conn,
        station_id=station_id,
        payload=payload,
        scope=scope,
        settlement_timezone=settlement_timezone,
        mode=mode,
        captured_at=captured_at,
    )
    return {
        "station_id": station_id,
        "rows": written,
        "days": len(days),
        "versions": versions,
        "frozen_skipped": frozen_skipped,
        **hourly,
        **inv_fog,
        **upper_air,
        **lowcloud,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        type=Path,
        default=ROOT / "data" / "bayes_basket_target_ssot.db",
    )
    parser.add_argument(
        "--mode", choices=("historical", "forward"), default="forward"
    )
    parser.add_argument("--start-date", default=None)
    parser.add_argument("--end-date", default=None)
    parser.add_argument("--timeout-seconds", type=int, default=45)
    parser.add_argument(
        "--deadline-seconds", type=float, default=None,
        help="stop starting stations after this many seconds "
             f"(forward default {FORWARD_DEADLINE_SECONDS:g}; 0 = none)",
    )
    parser.add_argument("--station", action="append", default=None)
    parser.add_argument(
        "--hourly-only", action="store_true",
        help="write only the hourly precipitation versions (historical backfill)",
    )
    args = parser.parse_args(argv)

    from bayes_basket_target.production_worker import CANONICAL_TARGET_STATIONS

    # Runs beside the production cycle now that the forecast lane no longer
    # takes the writer turn: each station is its own short transaction, so a
    # commit only ever waits out one of production's -- bounded here rather
    # than failing the capture at SQLite's default.
    conn = sqlite3.connect(args.db, timeout=60.0)
    conn.execute("PRAGMA busy_timeout=60000")
    seeded_versions = ensure_schema(conn)
    timezones = {
        str(station_id): str(timezone_name)
        for station_id, timezone_name in conn.execute(
            "SELECT station_id,settlement_timezone "
            "FROM calibration_station_market_timezone_binding"
        )
    }
    today = date.today()
    start_date = args.start_date or (today - timedelta(days=120)).isoformat()
    end_date = args.end_date or (today - timedelta(days=1)).isoformat()
    stations = args.station or list(CANONICAL_TARGET_STATIONS)
    if args.mode == "forward":
        stations = stalest_first(conn, stations)
    deadline_seconds = (
        args.deadline_seconds if args.deadline_seconds is not None
        else FORWARD_DEADLINE_SECONDS if args.mode == "forward" else 0.0
    )
    started = time.monotonic()
    receipts = []
    deferred: list[str] = []
    # A forward round fetches every station it reaches first and writes them
    # in one short IMMEDIATE transaction: one wait for the write lock instead
    # of one per station.  2026-10-08: a station's writes take ~0.05 s, yet
    # the per-station commits cost ~12 s each behind the production writer.
    # A historical backfill runs for hours by hand, so it keeps committing
    # each station as it goes.
    fetched: list[tuple[str, str, dict]] = []
    for index, station_id in enumerate(stations):
        if deadline_seconds > 0 and time.monotonic() - started >= deadline_seconds:
            deferred = list(stations[index:])
            break
        settlement_timezone = timezones.get(station_id)
        if not settlement_timezone:
            receipts.append({
                "station_id": station_id,
                "state": "SKIPPED_NO_TIMEZONE_BINDING",
            })
            continue
        try:
            if args.mode == "forward":
                fetched.append((station_id, settlement_timezone, fetch_station(
                    station_id=station_id,
                    start_date=start_date,
                    end_date=end_date,
                    settlement_timezone=settlement_timezone,
                    mode=args.mode,
                    timeout_seconds=args.timeout_seconds,
                )))
            else:
                receipt = capture_station(
                    conn,
                    station_id=station_id,
                    start_date=start_date,
                    end_date=end_date,
                    settlement_timezone=settlement_timezone,
                    mode=args.mode,
                    timeout_seconds=args.timeout_seconds,
                    hourly_only=bool(args.hourly_only),
                )
                conn.commit()
                receipts.append({**receipt, "state": "CAPTURED"})
        except Exception as exc:  # noqa: BLE001 -- per-station isolation
            conn.rollback()
            receipts.append({
                "station_id": station_id,
                "state": "FAILED",
                "reason": f"{type(exc).__name__}:{str(exc)[:160]}",
            })
        if index + 1 < len(stations):
            time.sleep(REQUEST_SPACING_SECONDS)
    if fetched:
        receipts.extend(write_fetched(conn, fetched, mode=args.mode))
    total = conn.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0]
    version_total = conn.execute(
        f"SELECT COUNT(*) FROM {VERSION_TABLE}"
    ).fetchone()[0]
    hourly_total = conn.execute(
        f"SELECT COUNT(*) FROM {PRECIP_HOURLY_TABLE}"
    ).fetchone()[0]
    conn.close()
    print(json.dumps({
        "schema": "station_forecast_physics_capture_v1",
        "mode": args.mode,
        "hourly_only": bool(args.hourly_only),
        "window": {"start_date": start_date, "end_date": end_date},
        "station_count": len(stations),
        "captured": sum(1 for r in receipts if r.get("state") == "CAPTURED"),
        "failed": [r for r in receipts if r.get("state") != "CAPTURED"],
        "deferred_past_deadline": deferred,
        "table_rows": total,
        "version_rows": version_total,
        "versions_added": seeded_versions + sum(
            int(r.get("versions") or 0) for r in receipts
        ),
        "precip_hourly_rows": hourly_total,
        "precip_hourly_versions_added": sum(
            int(r.get("hourly_versions") or 0) for r in receipts
        ),
        "source_id": SOURCE_ID,
        "reference_only": True,
        "writes_truth_table": False,
        "calls_order_gateway": False,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
