"""Tests for Phase 1 strict-as-of layered cloud cover (fc_low) & T2m DTR capture and resolver."""
from __future__ import annotations

import sqlite3
import pytest

from bayes_basket_target import forecast_lowcloud_asof as asof
from scripts import capture_station_forecast_physics as cap


def _sample_payload(low_val: float = 80.0, mid_val: float = 40.0, high_val: float = 20.0, t_base: float = 10.0) -> dict:
    times = [f"2026-12-17T{h:02d}:00" for h in range(24)]
    t2m = [round(t_base + 5.0 * (1.0 - abs(h - 14) / 14.0), 2) for h in range(24)]
    return {
        "daily": {
            "time": ["2026-12-17"],
            "shortwave_radiation_sum": [8.5],
            "windspeed_10m_max": [14.0],
            "cloudcover_mean": [75.0],
            "precipitation_sum": [0.0],
        },
        "hourly": {
            "time": times,
            "precipitation": [0.0] * 24,
            "temperature_2m": t2m,
            "relative_humidity_2m": [85.0] * 24,
            "dew_point_2m": [8.0] * 24,
            "temperature_850hPa": [4.0] * 24,
            "temperature_925hPa": [7.0] * 24,
            "temperature_700hPa": [-4.0] * 24,
            "boundary_layer_height": [650.0] * 24,
            "wind_speed_10m": [10.0] * 24,
            "cloud_cover_low": [low_val] * 24,
            "cloud_cover_mid": [mid_val] * 24,
            "cloud_cover_high": [high_val] * 24,
        },
    }


def test_hourly_request_fields_include_layered_cloud_cover():
    fields = set(cap.HOURLY_REQUEST_FIELDS.split(","))
    assert {"cloud_cover_low", "cloud_cover_mid", "cloud_cover_high", "boundary_layer_height", "temperature_2m"}.issubset(fields)


def test_lowcloud_capture_dedup_append_only_and_strict_asof_resolution():
    conn = sqlite3.connect(":memory:")
    cap.ensure_schema(conn)
    scope = {"latitude": 30.57, "longitude": 103.95}

    # Capture v1 at 06:00Z
    r1 = cap.record_lowcloud_hourly(
        conn, station_id="ZUUU", payload=_sample_payload(low_val=82.0, t_base=8.0),
        scope=scope, settlement_timezone="Asia/Shanghai", mode="forward",
        captured_at="2026-12-16T06:00:00Z",
    )
    assert r1 == {"lowcloud_days": 1, "lowcloud_versions": 1}

    # Identical payload at 09:00Z -> content_sha256 dedup skips duplicate insert
    r2 = cap.record_lowcloud_hourly(
        conn, station_id="ZUUU", payload=_sample_payload(low_val=82.0, t_base=8.0),
        scope=scope, settlement_timezone="Asia/Shanghai", mode="forward",
        captured_at="2026-12-16T09:00:00Z",
    )
    assert r2 == {"lowcloud_days": 1, "lowcloud_versions": 0}

    # Updated forecast at 12:00Z -> appends v2
    r3 = cap.record_lowcloud_hourly(
        conn, station_id="ZUUU", payload=_sample_payload(low_val=35.0, t_base=9.0),
        scope=scope, settlement_timezone="Asia/Shanghai", mode="forward",
        captured_at="2026-12-16T12:00:00Z",
    )
    assert r3 == {"lowcloud_days": 1, "lowcloud_versions": 1}

    # Strict-as-of resolution BEFORE first capture -> NOT_KNOWN_AT_CUTOFF
    val0, rec0 = asof.resolve_lowcloud_hourly_as_of(
        conn, station_id="ZUUU", local_date="2026-12-17", cutoff_utc="2026-12-16T05:00:00Z",
    )
    assert val0 is None and rec0["state"] == "NOT_KNOWN_AT_CUTOFF"

    # Strict-as-of resolution at 10:00Z -> returns v1 (82.0%), never leaks v2 (35.0%)
    val1, rec1 = asof.resolve_lowcloud_hourly_as_of(
        conn, station_id="ZUUU", local_date="2026-12-17", cutoff_utc="2026-12-16T10:00:00Z",
    )
    assert val1 is not None and rec1["state"] == "RESOLVED"
    assert val1["fc_low_09_15h_pct"] == 82.0
    assert val1["t2m_dtr_c"] == 5.0
    assert rec1["version_captured_at_utc"] == "2026-12-16T06:00:00Z"

    # Strict-as-of resolution at 13:00Z -> returns v2 (35.0%)
    val2, rec2 = asof.resolve_lowcloud_hourly_as_of(
        conn, station_id="ZUUU", local_date="2026-12-17", cutoff_utc="2026-12-16T13:00:00Z",
    )
    assert val2 is not None and rec2["state"] == "RESOLVED"
    assert val2["fc_low_09_15h_pct"] == 35.0
    assert rec2["version_captured_at_utc"] == "2026-12-16T12:00:00Z"

    # Append-only triggers block UPDATE and DELETE
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        conn.execute(f"UPDATE {cap.LOWCLOUD_HOURLY_TABLE} SET fc_low_09_15h_pct=0.0")
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        conn.execute(f"DELETE FROM {cap.LOWCLOUD_HOURLY_TABLE}")

    # Historical mode row ignored by default forward-only resolver
    cap.record_lowcloud_hourly(
        conn, station_id="EGLL", payload=_sample_payload(low_val=90.0),
        scope=scope, settlement_timezone="Europe/London", mode="historical",
        captured_at="2026-12-16T01:00:00Z",
    )
    val_h, rec_h = asof.resolve_lowcloud_hourly_as_of(
        conn, station_id="EGLL", local_date="2026-12-17", cutoff_utc="2026-12-16T13:00:00Z",
    )
    assert val_h is None and rec_h["state"] == "NO_VERSIONS"
