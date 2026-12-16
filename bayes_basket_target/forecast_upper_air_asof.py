"""Strict as-of resolver for pre-event / intraday upper-air (T850/T925/T700/BLH) forecasts.

``calibration_station_forecast_upper_air_hourly_version`` (written by
``scripts/capture_station_forecast_physics.py`` from the same Open-Meteo request
as precipitation and daily radiation) keeps every distinct 24-hour upper-air
series per station-day with the exact instant ``captured_at_utc`` it was
captured. Production reads ``forward`` versions only (``captured_at_utc <= cutoff_utc``);
``historical`` versions serve offline calibration only.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import sqlite3
from typing import Any

from .contracts import content_sha256

TABLE = "calibration_station_forecast_upper_air_hourly_version"
SOURCE_ID = "OPEN_METEO_MODEL_FORECAST"
FORWARD_MODE = "forward"
HISTORICAL_MODE = "historical"
SERIES_KEYS = ("t850_c", "t925_c", "t700_c", "blh_m")


def _instant(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _clean_24(arr: Any) -> list[float | None] | None:
    if not isinstance(arr, list) or len(arr) != 24:
        return None
    out: list[float | None] = []
    for v in arr:
        if v is None:
            out.append(None)
        elif isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
            return None
        else:
            out.append(round(float(v), 3))
    return out


def resolve_upper_air_hourly_as_of(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    local_date: str,
    cutoff_utc: Any,
    modes: tuple[str, ...] = (FORWARD_MODE,),
) -> tuple[dict[str, list[float | None]] | None, dict[str, Any]]:
    """Resolve the latest 24h upper-air forecast version captured at or before ``cutoff_utc``."""
    cutoff = _instant(cutoff_utc)
    base = {"schema": "upper_air_hourly_as_of_receipt_v1", "cutoff_utc": str(cutoff_utc)}
    if cutoff is None:
        return None, {**base, "state": "NO_CUTOFF"}
    try:
        rows = conn.execute(
            f"SELECT captured_at_utc, capture_mode, source_id, hourly_upper_air_json,"
            f" latitude, longitude, settlement_timezone, content_sha256"
            f" FROM {TABLE} WHERE station_id=? AND local_date=?",
            (str(station_id), str(local_date)),
        ).fetchall()
    except sqlite3.Error:
        return None, {**base, "state": "NO_VERSION_TABLE"}

    usable = []
    for row in rows:
        inst = _instant(row[0])
        if inst is None or str(row[1]) not in modes:
            continue
        usable.append((inst, row))
    if not usable:
        return None, {**base, "state": "NO_VERSIONS", "rows": len(rows)}

    known = [item for item in usable if item[0] <= cutoff]
    if not known:
        return None, {
            **base,
            "state": "NOT_KNOWN_AT_CUTOFF",
            "first_version_utc": min(item[0] for item in usable).isoformat(),
        }

    inst, chosen = max(known, key=lambda item: item[0])
    try:
        raw_series = json.loads(str(chosen[3]))
    except (ValueError, TypeError):
        return None, {**base, "state": "SERIES_JSON_INVALID"}
    if not isinstance(raw_series, dict):
        return None, {**base, "state": "SERIES_SHAPE_INVALID"}

    cleaned: dict[str, list[float | None]] = {}
    for k in SERIES_KEYS:
        arr = _clean_24(raw_series.get(k))
        if arr is None:
            return None, {**base, "state": f"SERIES_KEY_INVALID:{k}"}
        cleaned[k] = arr

    identity = {
        "schema": "station_forecast_upper_air_hourly_v1",
        "station_id": str(station_id),
        "local_date": str(local_date),
        "source_id": str(chosen[2]),
        "hourly_upper_air": cleaned,
        "latitude": float(chosen[4]),
        "longitude": float(chosen[5]),
        "settlement_timezone": str(chosen[6]),
    }
    if content_sha256(identity) != str(chosen[7]):
        return None, {**base, "state": "CONTENT_HASH_MISMATCH"}

    return cleaned, {
        **base,
        "state": "RESOLVED",
        "source_id": str(chosen[2]),
        "lineage_class": "aggregator_republisher",
        "version_captured_at_utc": inst.isoformat().replace("+00:00", "Z"),
        "capture_mode": str(chosen[1]),
        "content_sha256": str(chosen[7]),
        "version_age_hours": round((cutoff - inst).total_seconds() / 3600.0, 4),
    }


__all__ = [
    "FORWARD_MODE",
    "HISTORICAL_MODE",
    "SERIES_KEYS",
    "SOURCE_ID",
    "TABLE",
    "resolve_upper_air_hourly_as_of",
]
