"""Production-grade read-only live lookup adapter for Wave 2B Fast-4 Intraday NWP (`phi[4] >= 0`).

Reads `/Users/xiong/weather_hot/regional_point_runs.sqlite` strictly in read-only mode
(`?mode=ro`, `PRAGMA query_only=ON`, `timeout=0.05`) using a thread-local inode-checked
SQLite connection cache (< 1 ms per station).

Aggregates ONLY the 4 verified fast deterministic NWP systems:
  - DWD_ICON_GLOBAL_13KM_NATIVE_POINT   (global 49st, live p50 lag ~4.75h)
  - METEOFRANCE_ARPEGE_025_NATIVE_POINT (global 49st, live p50 lag ~4.50h)
  - NCEP_HRRR_POINT                     (US 12st,     live p50 lag ~2.60h)
  - DWD_ICON_EU_POINT                   (EU 9st,      live p50 lag ~5.91h)

Strictly causal:
  - Requires `max(knowable_at_utc, archive_query_at_utc) <= obs_utc` (and optionally
    `run_init_utc + LIVE_P50_LAG_SEC[sys_id] <= obs_utc` for exact offline LIVE_LAG parity).
  - Compares the latest causal intraday run (`run_init_utc > local_midnight_utc`) against
    the latest causal pre-day run (`run_init_utc <= local_midnight_utc`) over common
    remaining forecast hours (`valid_ts >= obs_ts - 1800s`).
  - Supports both:
      * mode="fut" (A4, recommended primary): delta = max(intra_rem) - max(pre_rem)
      * mode="rem" (A1, censored variant):    delta = max(rmax_c, max(intra_rem)) - max(rmax_c, max(pre_rem))
  - Bounded monotone feature:
      phi = tanh(clip(median_fast4(delta), -4.0, 4.0) / 2.0) * clip(rem_24, 0.0, 1.0)
  - Fail-closed: returns 0.0 on missing DB/table/rows, lock timeout, or invalid inputs.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

DEFAULT_REGIONAL_DB = Path("/Users/xiong/weather_hot/regional_point_runs.sqlite")

FAST4_SYSTEMS: tuple[str, ...] = (
    "DWD_ICON_GLOBAL_13KM_NATIVE_POINT",
    "METEOFRANCE_ARPEGE_025_NATIVE_POINT",
    "NCEP_HRRR_POINT",
    "DWD_ICON_EU_POINT",
)

# Live 2026-12-20..26 p50 publication/ingestion lags (seconds) for optional offline parity floor
LIVE_P50_LAG_SEC: dict[str, float] = {
    "DWD_ICON_GLOBAL_13KM_NATIVE_POINT": 4.75 * 3600.0,
    "METEOFRANCE_ARPEGE_025_NATIVE_POINT": 4.50 * 3600.0,
    "NCEP_HRRR_POINT": 2.60 * 3600.0,
    "DWD_ICON_EU_POINT": 5.91 * 3600.0,
}

_SQL_FAST4_STATION_DAY = """
SELECT ensemble_system_id, run_init_utc, knowable_at_utc, archive_query_at_utc, hourly_c_json
FROM calibration_regional_point_run
WHERE ensemble_system_id IN (
    'DWD_ICON_GLOBAL_13KM_NATIVE_POINT',
    'METEOFRANCE_ARPEGE_025_NATIVE_POINT',
    'NCEP_HRRR_POINT',
    'DWD_ICON_EU_POINT'
)
  AND station_id = ?
  AND target_local_date = ?
  AND run_init_utc >= ?
"""

_TLS = threading.local()
_TZ_CACHE: dict[str, ZoneInfo] = {}


def _parse_utc_ts(val: str | float | int | datetime | None) -> float:
    if val is None:
        return float("nan")
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else float("nan")
    if isinstance(val, datetime):
        dt = val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    s = str(val).strip()
    if not s:
        return float("nan")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return float("nan")


def _local_midnight_utc_ts(target_local_date: str, timezone_name: str) -> float:
    try:
        tz = _TZ_CACHE.get(timezone_name)
        if tz is None:
            tz = ZoneInfo(str(timezone_name))
            _TZ_CACHE[timezone_name] = tz
        y, m, d = map(int, str(target_local_date).split("-"))
        return datetime(y, m, d, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc).timestamp()
    except Exception:
        return float("nan")


def _get_ro_conn(db_path: Path, timeout_sec: float = 0.05) -> sqlite3.Connection | None:
    try:
        st = os.stat(db_path)
    except OSError:
        return None
    key = (str(db_path), int(st.st_dev), int(st.st_ino))
    cache: dict[tuple[str, int, int], sqlite3.Connection] = getattr(_TLS, "conns", None)
    if cache is None:
        cache = {}
        _TLS.conns = cache
    con = cache.get(key)
    if con is not None:
        return con
    # Evict stale inode entries for the same path
    for old_k in [k for k in cache if k[0] == str(db_path)]:
        try:
            cache.pop(old_k).close()
        except Exception:
            pass
    try:
        con = sqlite3.connect(
            f"file:{db_path}?mode=ro",
            uri=True,
            timeout=max(0.005, float(timeout_sec)),
            check_same_thread=True,
        )
        con.execute("PRAGMA query_only=ON")
        con.execute(f"PRAGMA busy_timeout={max(5, int(round(float(timeout_sec) * 1000.0)))}")
        cache[key] = con
        return con
    except sqlite3.Error:
        return None


def close_cached_connections() -> None:
    """Close thread-local cached RO connections (useful in tests / clean shutdown)."""
    cache = getattr(_TLS, "conns", None)
    if isinstance(cache, dict):
        for con in list(cache.values()):
            try:
                con.close()
            except Exception:
                pass
        cache.clear()


def _bound_phi(delta_c: float | None, rem_24: float) -> float:
    if delta_c is None or not math.isfinite(delta_c):
        return 0.0
    r = max(0.0, min(1.0, float(rem_24)))
    if r <= 0.0:
        return 0.0
    dc = max(-4.0, min(4.0, float(delta_c)))
    return float(math.tanh(dc / 2.0) * r)


def lookup_fast4_nwp_detail(
    *,
    station_id: str,
    target_local_date: str,
    obs_utc: str | float | int | datetime,
    rem_24: float,
    timezone_name: str,
    rmax_c: float | None = None,
    db_path: Path | str = DEFAULT_REGIONAL_DB,
    timeout_sec: float = 0.05,
    enforce_live_lag_floor: bool = False,
    rem_window_slack_sec: float = 1800.0,
) -> dict[str, Any]:
    """Read-only strictly causal Fast-4 intraday NWP feature lookup with full diagnostics."""
    t0 = time.perf_counter()
    out: dict[str, Any] = {
        "station_id": str(station_id).upper(),
        "target_local_date": str(target_local_date),
        "phi_a4_fut": 0.0,
        "phi_a1_rem": 0.0,
        "delta_fut_med_c": None,
        "delta_rem_med_c": None,
        "n_systems_active": 0,
        "per_system": {},
        "status": "FAIL_CLOSED_INIT",
        "elapsed_ms": 0.0,
    }

    obs_ts = _parse_utc_ts(obs_utc)
    mid_ts = _local_midnight_utc_ts(target_local_date, timezone_name)
    if not (math.isfinite(obs_ts) and math.isfinite(mid_ts) and math.isfinite(float(rem_24))):
        out["status"] = "FAIL_CLOSED_INVALID_INPUT"
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
        return out

    rem_clamped = max(0.0, min(1.0, float(rem_24)))
    if rem_clamped <= 0.0:
        out["status"] = "ZERO_REM"
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
        return out

    con = _get_ro_conn(Path(db_path), timeout_sec=timeout_sec)
    if con is None:
        out["status"] = "FAIL_CLOSED_DB_UNAVAILABLE"
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
        return out

    min_init_iso = datetime.fromtimestamp(mid_ts - 48.0 * 3600.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        rows = con.execute(_SQL_FAST4_STATION_DAY, (str(station_id).upper(), str(target_local_date), min_init_iso)).fetchall()
    except sqlite3.Error as exc:
        out["status"] = f"FAIL_CLOSED_SQLITE_ERR:{type(exc).__name__}"
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
        return out

    if not rows:
        out["status"] = "NO_RUNS"
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
        return out

    # Track latest causal pre-day (run_init <= mid_ts) and latest causal intraday (run_init > mid_ts) per system
    best_pre: dict[str, tuple[float, float, str]] = {}
    best_intra: dict[str, tuple[float, float, str]] = {}

    for sys_id, init_s, know_s, qry_s, hjson in rows:
        sid = str(sys_id)
        its = _parse_utc_ts(init_s)
        kts = _parse_utc_ts(know_s)
        qts = _parse_utc_ts(qry_s)
        if not (math.isfinite(its) and math.isfinite(kts)):
            continue
        avail_ts = max(kts, qts) if math.isfinite(qts) else kts
        if enforce_live_lag_floor:
            avail_ts = max(avail_ts, its + LIVE_P50_LAG_SEC.get(sid, 6.0 * 3600.0))
        if avail_ts > obs_ts:
            continue
        if its <= mid_ts:
            prev = best_pre.get(sid)
            if prev is None or its >= prev[0]:
                best_pre[sid] = (its, avail_ts, str(hjson))
        else:
            prev = best_intra.get(sid)
            if prev is None or its >= prev[0]:
                best_intra[sid] = (its, avail_ts, str(hjson))

    rmax_ok = rmax_c is not None and math.isfinite(float(rmax_c))
    rmax_v = float(rmax_c) if rmax_ok else float("nan")
    cutoff_ts = obs_ts - float(rem_window_slack_sec)

    fut_deltas: list[float] = []
    rem_deltas: list[float] = []
    per_sys: dict[str, dict[str, Any]] = {}

    for sid in FAST4_SYSTEMS:
        pre_e = best_pre.get(sid)
        int_e = best_intra.get(sid)
        if pre_e is None or int_e is None:
            continue
        try:
            pre_raw = json.loads(pre_e[2])
            int_raw = json.loads(int_e[2])
        except Exception:
            continue
        if not (isinstance(pre_raw, dict) and isinstance(int_raw, dict)):
            continue
        common_keys = set(pre_raw.keys()) & set(int_raw.keys())
        rem_pre_vals: list[float] = []
        rem_int_vals: list[float] = []
        for k in common_keys:
            pv, iv = pre_raw.get(k), int_raw.get(k)
            if pv is None or iv is None:
                continue
            ts_k = _parse_utc_ts(k)
            if math.isfinite(ts_k) and ts_k >= cutoff_ts:
                pf, inf = float(pv), float(iv)
                if math.isfinite(pf) and math.isfinite(inf):
                    rem_pre_vals.append(pf)
                    rem_int_vals.append(inf)
        if not rem_pre_vals:
            continue
        mx_pre = max(rem_pre_vals)
        mx_int = max(rem_int_vals)
        d_fut = mx_int - mx_pre
        fut_deltas.append(d_fut)
        d_rem: float | None = None
        if rmax_ok:
            d_rem = max(rmax_v, mx_int) - max(rmax_v, mx_pre)
            rem_deltas.append(d_rem)
        per_sys[sid] = {
            "pre_init_ts": pre_e[0],
            "intra_init_ts": int_e[0],
            "intra_avail_lag_h": round((int_e[1] - int_e[0]) / 3600.0, 2),
            "n_common_rem_hrs": len(rem_pre_vals),
            "delta_fut_c": round(d_fut, 4),
            "delta_rem_c": round(d_rem, 4) if d_rem is not None else None,
        }

    if not fut_deltas:
        out["status"] = "NO_INTRADAY_PAIR"
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
        return out

    d_fut_med = float(statistics.median(fut_deltas))
    d_rem_med = float(statistics.median(rem_deltas)) if rem_deltas else None
    out["delta_fut_med_c"] = round(d_fut_med, 4)
    out["delta_rem_med_c"] = round(d_rem_med, 4) if d_rem_med is not None else None
    out["phi_a4_fut"] = _bound_phi(d_fut_med, rem_clamped)
    out["phi_a1_rem"] = _bound_phi(d_rem_med, rem_clamped)
    out["n_systems_active"] = len(fut_deltas)
    out["per_system"] = per_sys
    out["status"] = "OK"
    out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
    return out


def lookup_fast4_nwp_feature(
    *,
    station_id: str,
    target_local_date: str,
    obs_utc: str | float | int | datetime,
    rem_24: float,
    timezone_name: str,
    rmax_c: float | None = None,
    mode: str = "fut",
    db_path: Path | str = DEFAULT_REGIONAL_DB,
    timeout_sec: float = 0.05,
    enforce_live_lag_floor: bool = False,
) -> float:
    """Hot-path scalar API returning bounded `phi_fast_nwp` in [-1, 1], fail-closed to 0.0."""
    det = lookup_fast4_nwp_detail(
        station_id=station_id,
        target_local_date=target_local_date,
        obs_utc=obs_utc,
        rem_24=rem_24,
        timezone_name=timezone_name,
        rmax_c=rmax_c,
        db_path=db_path,
        timeout_sec=timeout_sec,
        enforce_live_lag_floor=enforce_live_lag_floor,
    )
    if mode == "fut":
        return float(det["phi_a4_fut"])
    if mode == "rem":
        return float(det["phi_a1_rem"])
    raise ValueError(f"Unsupported mode={mode!r}; expected 'fut' or 'rem'")


DEFAULT_ARCHIVE_DB = Path("/Users/xiong/weather_hot/archive.db")


def compute_dt_1h_c_from_reports(
    reports: Any,
    obs_utc: str | float | int | datetime,
    *,
    t_now_c: float | None = None,
) -> float | None:
    """Pure causal 1h temperature rate `(T_now - T_prev) / age_h` for `age_h in [0.55, 1.75]` closest to 1.0h."""
    obs_ts = _parse_utc_ts(obs_utc)
    if not math.isfinite(obs_ts) or not reports:
        return None
    pts: list[tuple[float, float]] = []
    for rep in reports:
        if not isinstance(rep, dict):
            continue
        ts = _parse_utc_ts(rep.get("valid_at") or rep.get("valid_at_utc") or rep.get("observation_time_utc"))
        tv = rep.get("temp_c")
        if tv is None:
            tv = rep.get("reported_temperature_c")
        if tv is None:
            tv = rep.get("temperature_c")
        if tv is None:
            cat16 = rep.get("full_metar_16cat")
            if isinstance(cat16, dict) and cat16.get("temp_c") is not None:
                tv = cat16.get("temp_c")
        if tv is None:
            vals = rep.get("values")
            if isinstance(vals, dict) and vals.get("temp_c") is not None:
                tv = vals.get("temp_c")
        if tv is None or not math.isfinite(ts) or ts > obs_ts + 1.0:
            continue
        try:
            tf = float(tv)
        except (TypeError, ValueError):
            continue
        if math.isfinite(tf):
            pts.append((ts, tf))
    if not pts:
        return None
    pts.sort(key=lambda x: x[0])
    has_t_now = t_now_c is not None and math.isfinite(float(t_now_c))
    # Anchor `cur_ts` to the latest report timestamp `pts[-1][0]` whenever `pts[-1]` is the current
    # observation (so an `:51` ASOS report evaluated at `:25` next hour is never differenced against itself!).
    if len(pts) == 1 and has_t_now and abs(float(t_now_c) - pts[0][1]) > 1e-6 and (obs_ts - pts[0][0]) >= 0.55 * 3600.0:
        cur_ts = obs_ts
        cur_t = float(t_now_c)
    else:
        cur_ts = pts[-1][0]
        cur_t = float(t_now_c) if (has_t_now and abs(float(t_now_c) - pts[-1][1]) <= 0.55) else pts[-1][1]
    best_dt1: float | None = None
    best_err = 1e9
    for ts, tf in pts:
        age_h = (cur_ts - ts) / 3600.0
        if 0.55 <= age_h <= 1.75:
            err = abs(age_h - 1.0)
            if err < best_err:
                best_err = err
                best_dt1 = (cur_t - tf) / age_h
    return round(best_dt1, 4) if best_dt1 is not None else None


def query_dt_1h_c_from_archive_ro_safe(
    station_id: str,
    obs_utc: str | float | int | datetime,
    *,
    t_now_c: float | None = None,
    archive_db_path: Path | str = DEFAULT_ARCHIVE_DB,
    timeout_sec: float = 0.05,
) -> float | None:
    """Strictly read-only, fail-closed causal 1h temp slope `(T_now - T_prev) / age_h` from `archive.db`."""
    try:
        obs_ts = _parse_utc_ts(obs_utc)
        if not math.isfinite(obs_ts):
            return None
        con = _get_ro_conn(Path(archive_db_path), timeout_sec=timeout_sec)
        if con is None:
            return None
        lo_iso = datetime.fromtimestamp(obs_ts - 2.0 * 3600.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        hi_iso = datetime.fromtimestamp(obs_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            rows = con.execute(
                """
                SELECT valid_at, reported_temperature_c, raw_text
                FROM reported_trajectory_observations
                WHERE station_id = ?
                  AND source_lane = 'awc'
                  AND valid_at >= ?
                  AND valid_at <= ?
                  AND COALESCE(correction_suspected, 0) = 0
                  AND reported_temperature_c IS NOT NULL
                ORDER BY valid_at ASC
                """,
                (str(station_id).upper(), lo_iso, hi_iso),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = con.execute(
                """
                SELECT valid_at, reported_temperature_c, ''
                FROM reported_trajectory_observations
                WHERE station_id = ?
                  AND source_lane = 'awc'
                  AND valid_at >= ?
                  AND valid_at <= ?
                  AND reported_temperature_c IS NOT NULL
                ORDER BY valid_at ASC
                """,
                (str(station_id).upper(), lo_iso, hi_iso),
            ).fetchall()
        if not rows:
            return None
        by_slot: dict[str, tuple[float, bool]] = {}
        for va, tc, raw_txt in rows:
            va_s = str(va)
            has_rmk = " RMK " in str(raw_txt or "")
            prev = by_slot.get(va_s)
            if prev is None or (has_rmk and not prev[1]):
                by_slot[va_s] = (float(tc), has_rmk)
        reps = [{"valid_at": va_s, "reported_temperature_c": tc_v} for va_s, (tc_v, _) in sorted(by_slot.items())]
        return compute_dt_1h_c_from_reports(reps, obs_ts, t_now_c=t_now_c)
    except Exception:  # noqa: BLE001
        return None


def hydrate_v37_2_live_state_ro_safe(
    seb_state: dict[str, Any],
    *,
    station_id: str,
    target_local_date: str,
    obs_utc: str | float | int | datetime | None,
    timezone_name: str,
    rmax_c: float | None = None,
    reports: Any = None,
    fast4_mode: str = "fut",
    regional_db_path: Path | str = DEFAULT_REGIONAL_DB,
    archive_db_path: Path | str = DEFAULT_ARCHIVE_DB,
    enforce_live_lag_floor: bool = False,
) -> dict[str, Any]:
    """Fail-closed `<0.5ms` RO hydration of Wave 2A (`dt_1h_c`) & Wave 2B (`fast4_nwp_phi`) onto `seb_state`."""
    if not isinstance(seb_state, dict) or obs_utc is None:
        return seb_state
    if seb_state.get("dt_1h_c") is None:
        t_obs_v = seb_state.get("t_obs_c")
        dt1 = compute_dt_1h_c_from_reports(reports, obs_utc, t_now_c=t_obs_v) if reports else None
        if dt1 is None:
            dt1 = query_dt_1h_c_from_archive_ro_safe(
                station_id, obs_utc, t_now_c=t_obs_v, archive_db_path=archive_db_path,
            )
        if dt1 is not None and math.isfinite(float(dt1)):
            seb_state["dt_1h_c"] = float(dt1)
    if seb_state.get("fast4_nwp_phi") is None:
        tau24 = seb_state.get("tau_24h", seb_state.get("tau"))
        rem24 = (1.0 - max(0.0, min(1.0, float(tau24)))) if (tau24 is not None and math.isfinite(float(tau24))) else 0.0
        det = lookup_fast4_nwp_detail(
            station_id=station_id,
            target_local_date=target_local_date,
            obs_utc=obs_utc,
            rem_24=rem24,
            timezone_name=timezone_name,
            rmax_c=rmax_c,
            db_path=regional_db_path,
            enforce_live_lag_floor=enforce_live_lag_floor,
        )
        phi_val = det["phi_a4_fut"] if fast4_mode == "fut" else det["phi_a1_rem"]
        seb_state["fast4_nwp_phi"] = round(float(phi_val), 6)
        seb_state["fast4_nwp_delta_c"] = det["delta_fut_med_c"] if fast4_mode == "fut" else det["delta_rem_med_c"]
        seb_state["fast4_nwp_n_sys"] = int(det["n_systems_active"])
    return seb_state
