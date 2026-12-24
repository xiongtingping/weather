"""Canonical AWC station-day bound computation with Charter 276 & same-slot rules."""

from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

from .dirty_metar_guard import (
    ENABLE_MIDNIGHT_SPECI_SOFT_BOUND_DEFAULT,
    ENABLE_NOCTURNAL_UNFORCED_SOFT_BOUND_DEFAULT,
    evaluate_station_day_dirty_metar_guard,
)
from .metar_precision import (
    REMARK_RESOLUTION_C,
    WHOLE_DEGREE_RESOLUTION_C,
    official_temperature_c,
)
from .settlement_basis import report_settles
from .settlement_time import settlement_day_window
from .source_policy import source_policy_reason

_BODY_TEMP_TOKEN_RE = re.compile(r"^(?P<temp>M?\d{2}|//)/(?P<dew>M?\d{2}|//)$")
_BODY_STOP_TOKENS = frozenset({"RMK", "TREND", "BECMG", "TEMPO", "NOSIG", "PROB30", "PROB40"})
_CLEARING_DECISIONS = frozenset({"CLEAR_REFERENCE_ONLY", "CLEAR_WITH_REPLACEMENT"})
_STATION_ATLAS_PATH = Path(__file__).resolve().parents[1] / "config" / "stations" / "station_climate_terrain_atlas_v1.json"


@lru_cache(maxsize=1)
def _load_station_atlas_coords() -> dict[str, tuple[float, float]]:
    try:
        doc = json.loads(_STATION_ATLAS_PATH.read_text(encoding="utf-8"))
        stations = doc.get("stations") or {}
    except (OSError, ValueError, TypeError):
        return {}
    out: dict[str, tuple[float, float]] = {}
    for code, entry in stations.items():
        if not isinstance(entry, dict):
            continue
        try:
            lat = float(entry["latitude"])
            lon = float(entry["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(lat) and math.isfinite(lon):
            out[str(code).strip().upper()] = (lat, lon)
    return out


def station_atlas_coords(station_id: str) -> tuple[float | None, float | None]:
    """Return objective ``(latitude, longitude)`` from the static station atlas, or ``(None, None)``."""
    return _load_station_atlas_coords().get(str(station_id or "").strip().upper(), (None, None))


def _parse_utc(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp_timezone_missing")
    return parsed.astimezone(timezone.utc)


def _stamp_ms(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
        is not None
    )


def _body_whole_degree_c(raw_text: str, *, fallback_precise_c: float) -> int:
    """Extract the whole-degree Celsius body group (TT/DD), else round fallback."""

    text = " ".join(str(raw_text or "").replace("\r", " ").replace("\n", " ").split()).rstrip("=")
    if text:
        tokens = text.split()
        stop_idx = next(
            (idx for idx, tok in enumerate(tokens) if tok in _BODY_STOP_TOKENS),
            len(tokens),
        )
        for token in tokens[:stop_idx]:
            match = _BODY_TEMP_TOKEN_RE.match(token)
            if match is not None:
                temp_tok = match.group("temp")
                if temp_tok != "//":
                    if temp_tok.startswith("M") and temp_tok[1:].isdigit():
                        return -int(temp_tok[1:])
                    if temp_tok.isdigit():
                        return int(temp_tok)
                break
    return int(round(fallback_precise_c))


def _latest_reviews_by_trigger(
    conn: sqlite3.Connection,
    *,
    source_lane: str,
    station_id: str,
    event_date: str,
) -> dict[str, str]:
    if not _has_table(conn, "reported_trajectory_station_halt_reviews"):
        return {}
    rows = conn.execute(
        """SELECT triggering_observation_id, decision
             FROM reported_trajectory_station_halt_reviews
            WHERE source_lane=? AND station_id=? AND event_date=?
            ORDER BY reviewed_at ASC, review_id ASC""",
        (source_lane, station_id, event_date),
    ).fetchall()
    return {str(trig): str(decision or "").strip().upper() for trig, decision in rows}


def _collect_surviving_awc_observations(
    conn: sqlite3.Connection,
    *,
    station: str,
    day: str,
    start_utc: str,
    end_utc: str,
    latest_reviews: dict[str, str],
    as_of_utc: str | None = None,
) -> list[dict[str, Any]]:
    if not _has_table(conn, "reported_trajectory_observations"):
        return []
    obs_cols = {
        str(row[1])
        for row in conn.execute("PRAGMA table_info(reported_trajectory_observations)").fetchall()
    }
    if "valid_at" not in obs_cols or "canonical_committed_at" not in obs_cols:
        return []
    raw_expr = "raw_text" if "raw_text" in obs_cols else "'' AS raw_text"
    corr_expr = (
        "correction_suspected"
        if "correction_suspected" in obs_cols
        else "0 AS correction_suspected"
    )
    where_as_of = " AND julianday(canonical_committed_at)<=julianday(?)" if as_of_utc is not None else ""
    params: list[Any] = [station, start_utc, end_utc]
    if as_of_utc is not None:
        params.append(str(as_of_utc))
    rows = conn.execute(
        f"""SELECT observation_id, report_type, valid_at, canonical_committed_at,
                   reported_temperature_c, {raw_expr}, {corr_expr}
              FROM reported_trajectory_observations
             WHERE source_lane='awc' AND station_id=?
               AND julianday(valid_at)>=julianday(?)
               AND julianday(valid_at)<julianday(?){where_as_of}
             ORDER BY valid_at ASC, canonical_committed_at ASC, observation_id ASC""",
        tuple(params),
    ).fetchall()

    admitted: list[dict[str, Any]] = []
    for obs_id, rt_raw, valid_raw, committed_raw, temp_raw, raw_text_raw, corr_raw in rows:
        if temp_raw is None:
            continue
        report_type = str(rt_raw or "").strip().upper()
        if not report_type:
            continue
        try:
            valid_dt = _parse_utc(valid_raw)
        except ValueError:
            continue
        if not report_settles(station, day, report_type):
            continue
        if source_policy_reason(
            source_lane="awc",
            report_type=report_type,
            valid_at=valid_dt,
            expected_lane="awc",
        ):
            continue
        obs_id_str = str(obs_id or "").strip()
        if not obs_id_str:
            continue
        corr_int = int(corr_raw or 0)
        if corr_int == 1:
            if latest_reviews.get(obs_id_str) not in _CLEARING_DECISIONS:
                continue
        precise_c = float(temp_raw)
        raw_text = str(raw_text_raw or "")
        whole_c = _body_whole_degree_c(raw_text, fallback_precise_c=precise_c)
        if raw_text.strip():
            _, resolution_c = official_temperature_c(raw_text, whole_degree_c=whole_c)
            if abs(precise_c - round(precise_c)) > 1e-6:
                resolution_c = REMARK_RESOLUTION_C
        else:
            resolution_c = (
                REMARK_RESOLUTION_C
                if abs(precise_c - round(precise_c)) > 1e-6
                else WHOLE_DEGREE_RESOLUTION_C
            )
        admitted.append(
            {
                "observation_id": obs_id_str,
                "report_type": report_type,
                "valid_at": _stamp_ms(valid_dt),
                "committed_at": str(committed_raw or ""),
                "precise_c": precise_c,
                "whole_c": whole_c,
                "resolution_c": resolution_c,
                "correction_suspected": corr_int,
                "raw_text": raw_text,
            }
        )
    return admitted


def _serialize_guard_summary(guard: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": str(guard["schema"]),
        "pending_spike_obs_ids": list(guard["pending_spike_obs_ids"]),
        "quarantined_spike_obs_ids": list(guard["quarantined_spike_obs_ids"]),
        "confirmed_surge_obs_ids": list(guard["confirmed_surge_obs_ids"]),
        "spike_events": list(guard["spike_events"]),
        "contested_slots": list(guard["contested_slots"]),
        "soft_bound_active": bool(guard["soft_bound_active"]),
        "soft_bound_reason": guard["soft_bound_reason"],
        "primary_bound_c": guard["primary_bound_c"],
        "soft_floor_alt_c": guard["soft_floor_alt_c"],
        "soft_floor_eps": float(guard["soft_floor_eps"]),
        "suspend_lock_cap": bool(guard["suspend_lock_cap"]),
        "enable_midnight_speci_soft_bound": bool(guard["enable_midnight_speci_soft_bound"]),
    }


def evaluate_awc_station_day_guard(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    settlement_timezone: str,
    as_of_utc: str | None = None,
    enable_nocturnal_unforced_soft_bound: bool = ENABLE_NOCTURNAL_UNFORCED_SOFT_BOUND_DEFAULT,
    enable_midnight_speci_soft_bound: bool = ENABLE_MIDNIGHT_SPECI_SOFT_BOUND_DEFAULT,
) -> dict[str, Any] | None:
    """Strictly read-only evaluation of the Hybrid A+B dirty METAR/SPECI guard."""
    station = str(station_id or "").strip().upper()
    day = str(event_date or "").strip()
    zone_name = str(settlement_timezone or "").strip()
    if not station or not day or not zone_name:
        return None
    window = settlement_day_window(day, zone_name)
    start_utc = str(window["target_day_start_utc"])
    end_utc = str(window["target_day_end_utc"])
    latest_reviews = _latest_reviews_by_trigger(
        conn, source_lane="awc", station_id=station, event_date=day
    )
    admitted = _collect_surviving_awc_observations(
        conn,
        station=station,
        day=day,
        start_utc=start_utc,
        end_utc=end_utc,
        latest_reviews=latest_reviews,
        as_of_utc=as_of_utc,
    )
    if not admitted:
        return None
    lat, lon = station_atlas_coords(station)
    guard = evaluate_station_day_dirty_metar_guard(
        admitted,
        settlement_timezone=zone_name,
        latitude=lat,
        longitude=lon,
        enable_nocturnal_unforced_soft_bound=enable_nocturnal_unforced_soft_bound,
        enable_midnight_speci_soft_bound=enable_midnight_speci_soft_bound,
    )
    return _serialize_guard_summary(guard)


def recompute_awc_station_day_bound(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    settlement_timezone: str,
    now_utc: str | None = None,
    commit_tables: bool = True,
    as_of_utc: str | None = None,
    enable_nocturnal_unforced_soft_bound: bool = ENABLE_NOCTURNAL_UNFORCED_SOFT_BOUND_DEFAULT,
    enable_midnight_speci_soft_bound: bool = ENABLE_MIDNIGHT_SPECI_SOFT_BOUND_DEFAULT,
) -> dict[str, Any] | None:
    """Recompute the canonical AWC station-day bound from surviving slot winners.

    Respects active halts, quarantine reviews, Charter 276 (`report_settles`),
    source-policy legality, clearing reviews on `correction_suspected` rows,
    publication-order same-slot superseding, Hybrid A+B dirty METAR/SPECI
    spike quarantine & soft-bound uncertainty detection, and RMK tenths precision.
    """

    station = str(station_id or "").strip().upper()
    day = str(event_date or "").strip()
    zone_name = str(settlement_timezone or "").strip()
    window = settlement_day_window(day, zone_name)
    start_utc = str(window["target_day_start_utc"])
    end_utc = str(window["target_day_end_utc"])

    if _has_table(conn, "reported_trajectory_station_halts"):
        active_halt = conn.execute(
            """SELECT 1 FROM reported_trajectory_station_halts
                WHERE source_lane='awc' AND station_id=? AND event_date=? AND state='active'
                LIMIT 1""",
            (station, day),
        ).fetchone()
        if active_halt is not None:
            return None

    latest_reviews = _latest_reviews_by_trigger(
        conn, source_lane="awc", station_id=station, event_date=day
    )
    if any(decision == "QUARANTINE_STATION_DAY" for decision in latest_reviews.values()):
        return None

    admitted = _collect_surviving_awc_observations(
        conn,
        station=station,
        day=day,
        start_utc=start_utc,
        end_utc=end_utc,
        latest_reviews=latest_reviews,
        as_of_utc=as_of_utc,
    )
    if not admitted:
        return None

    lat, lon = station_atlas_coords(station)
    guard = evaluate_station_day_dirty_metar_guard(
        admitted,
        settlement_timezone=zone_name,
        latitude=lat,
        longitude=lon,
        enable_nocturnal_unforced_soft_bound=enable_nocturnal_unforced_soft_bound,
        enable_midnight_speci_soft_bound=enable_midnight_speci_soft_bound,
    )
    best_entry = guard["best_entry"]
    if best_entry is None:
        return None
    guard_summary = _serialize_guard_summary(guard)

    whole_c = int(best_entry["whole_c"])
    best_obs_id = str(best_entry["observation_id"])
    best_valid_at = str(best_entry["valid_ms"])

    if not _has_table(conn, "reported_trajectory_station_day_bounds"):
        return {
            "station_id": station,
            "event_date": day,
            "changed": False,
            "stored_max_c": None,
            "rebuilt_max_c": whole_c,
            "stored_observation_id": None,
            "max_observation_id": best_obs_id,
            "max_valid_at": best_valid_at,
            "precise_c": float(best_entry["precise_c"]),
            "bound_generation": 0,
            "quarantined_spike_obs_ids": guard_summary["quarantined_spike_obs_ids"],
            "pending_spike_obs_ids": guard_summary["pending_spike_obs_ids"],
            "soft_bound_active": guard_summary["soft_bound_active"],
            "soft_bound_reason": guard_summary["soft_bound_reason"],
            "soft_floor_alt_c": guard_summary["soft_floor_alt_c"],
            "soft_floor_eps": guard_summary["soft_floor_eps"],
            "suspend_lock_cap": guard_summary["suspend_lock_cap"],
            "dirty_metar_guard": guard_summary,
        }

    existing = conn.execute(
        """SELECT reported_max_c, max_observation_id, max_valid_at, bound_generation
             FROM reported_trajectory_station_day_bounds
            WHERE source_lane='awc' AND station_id=? AND event_date=?""",
        (station, day),
    ).fetchone()

    stored_max_c = None if existing is None or existing[0] is None else int(existing[0])
    stored_obs_id = None if existing is None else str(existing[1] or "")
    stored_valid_at = None if existing is None else str(existing[2] or "")
    existing_gen = 0 if existing is None or existing[3] is None else int(existing[3])

    changed = (
        existing is None
        or stored_max_c != whole_c
        or stored_obs_id != best_obs_id
        or stored_valid_at != best_valid_at
    )
    generation = (existing_gen + 1) if (existing is not None and changed) else (
        1 if existing is None else existing_gen
    )

    if commit_tables and changed:
        stamp = str(now_utc or _stamp_ms(datetime.now(timezone.utc)))
        conn.execute(
            """INSERT INTO reported_trajectory_station_day_bounds(
                 source_lane, station_id, event_date, settlement_timezone,
                 reported_max_c, max_observation_id, max_valid_at,
                 bound_generation, updated_at
               ) VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(source_lane, station_id, event_date) DO UPDATE SET
                 settlement_timezone=excluded.settlement_timezone,
                 reported_max_c=excluded.reported_max_c,
                 max_observation_id=excluded.max_observation_id,
                 max_valid_at=excluded.max_valid_at,
                 bound_generation=excluded.bound_generation,
                 updated_at=excluded.updated_at""",
            (
                "awc",
                station,
                day,
                zone_name,
                whole_c,
                best_obs_id,
                best_valid_at,
                generation,
                stamp,
            ),
        )
        if _has_table(conn, "reported_trajectory_canonical_station_day_bounds"):
            conn.execute(
                """UPDATE reported_trajectory_canonical_station_day_bounds
                      SET observed_max_c=?, max_observation_id=?, max_valid_at=?, updated_at=?
                    WHERE station_id=? AND event_date=? AND selected_source_lane='awc'""",
                (float(whole_c), best_obs_id, best_valid_at, stamp, station, day),
            )

    return {
        "station_id": station,
        "event_date": day,
        "changed": changed,
        "stored_max_c": stored_max_c,
        "rebuilt_max_c": whole_c,
        "stored_observation_id": stored_obs_id,
        "max_observation_id": best_obs_id,
        "max_valid_at": best_valid_at,
        "precise_c": float(best_entry["precise_c"]),
        "bound_generation": generation,
        "quarantined_spike_obs_ids": guard_summary["quarantined_spike_obs_ids"],
        "pending_spike_obs_ids": guard_summary["pending_spike_obs_ids"],
        "soft_bound_active": guard_summary["soft_bound_active"],
        "soft_bound_reason": guard_summary["soft_bound_reason"],
        "soft_floor_alt_c": guard_summary["soft_floor_alt_c"],
        "soft_floor_eps": guard_summary["soft_floor_eps"],
        "suspend_lock_cap": guard_summary["suspend_lock_cap"],
        "dirty_metar_guard": guard_summary,
    }


__all__ = ["evaluate_awc_station_day_guard", "recompute_awc_station_day_bound", "station_atlas_coords"]
