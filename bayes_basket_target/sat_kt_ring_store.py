"""Minimal Passive Sidecar Store for Satellite `kt_ring[8, 2]` Telemetry.

Writes compact 34-byte ring records exclusively to `/Users/xiong/weather_hot/sat_kt_ring_live_v1.sqlite`
(`WITHOUT ROWID`, WAL, `busy_timeout=5000`).
NEVER touches `bayes_basket_target_ssot.db`, NEVER holds SSOT writer locks, and degrades fail-soft
on any exception so live scalar SWR pipelines are 100% unaffected.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import sqlite3
import threading
from typing import Any, Mapping, Sequence

from .sat_kt_ring_extractor import PACK_BYTES

DEFAULT_KT_RING_DB_PATH = Path("/Users/xiong/weather_hot/sat_kt_ring_live_v1.sqlite")
ENV_DB_PATH_KEY = "PM_SAT_KT_RING_DB_PATH"
MIN_FREE_DISK_BYTES = 1 * 1024 ** 3
BUSY_TIMEOUT_MS = 5000

_DDL = """
CREATE TABLE IF NOT EXISTS sat_kt_ring_frames (
    station_id TEXT NOT NULL,
    scan_utc TEXT NOT NULL,
    source_id TEXT NOT NULL,
    kt_0 REAL,
    valid_mask_u16 INTEGER NOT NULL,
    kt_ring_blob BLOB NOT NULL,
    created_at_utc TEXT NOT NULL,
    PRIMARY KEY (station_id, scan_utc, source_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_kt_ring_scan_utc ON sat_kt_ring_frames(scan_utc);
"""

_WRITE_LOCK = threading.Lock()
_INITIALIZED_PATHS: set[Path] = set()


def resolve_kt_ring_db_path(db_path: Path | str | None = None) -> Path | None:
    if db_path is not None:
        return Path(db_path)
    env_p = os.environ.get(ENV_DB_PATH_KEY, "").strip()
    if env_p:
        return Path(env_p)
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    return DEFAULT_KT_RING_DB_PATH


def _scan_utc_iso(dt_or_str: datetime | str) -> str:
    if isinstance(dt_or_str, datetime):
        return dt_or_str.astimezone(timezone.utc).replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%MZ")
    return str(dt_or_str).strip()


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def record_kt_ring_batch(
    rows: Sequence[Mapping[str, Any]],
    *,
    db_path: Path | str | None = None,
) -> int:
    """Persist a batch of compact 34-byte `kt_ring` records to the standalone WAL sidecar DB.

    Each row mapping expects: `station_id`, `scan_utc`, `source_id`, `kt_0`, `valid_mask_u16`, `packed_bytes`.
    Returns number of rows upserted.
    """
    if not rows:
        return 0
    target = resolve_kt_ring_db_path(db_path)
    if target is None:
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(target.parent).free < MIN_FREE_DISK_BYTES:
        return 0

    now_u = _now_utc_iso()
    payload: list[tuple[str, str, str, float | None, int, bytes, str]] = []
    for r in rows:
        blob = bytes(r["packed_bytes"])
        if len(blob) != PACK_BYTES:
            continue
        vm = int(r["valid_mask_u16"])
        kt0_raw = r.get("kt_0")
        kt0 = None if kt0_raw is None else float(kt0_raw)
        if vm == 0 and kt0 is None:
            continue
        payload.append((
            str(r["station_id"]).strip().upper(),
            _scan_utc_iso(r["scan_utc"]),
            str(r["source_id"]).strip(),
            kt0,
            vm,
            blob,
            now_u,
        ))
    if not payload:
        return 0

    with _WRITE_LOCK:
        con = sqlite3.connect(str(target), timeout=BUSY_TIMEOUT_MS / 1000.0)
        try:
            con.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            if target not in _INITIALIZED_PATHS:
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("PRAGMA synchronous=NORMAL")
                con.executescript(_DDL)
                _INITIALIZED_PATHS.add(target)
            with con:
                con.executemany(
                    "INSERT OR REPLACE INTO sat_kt_ring_frames "
                    "(station_id, scan_utc, source_id, kt_0, valid_mask_u16, kt_ring_blob, created_at_utc) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    payload,
                )
            return len(payload)
        finally:
            con.close()


def record_kt_ring_batch_safe(
    rows: Sequence[Mapping[str, Any]],
    *,
    db_path: Path | str | None = None,
) -> int:
    """Fail-soft wrapper: swallows all exceptions so passive telemetry NEVER impacts live SWR collection."""
    try:
        return record_kt_ring_batch(rows, db_path=db_path)
    except Exception:  # noqa: BLE001 -- passive sidecar MUST NEVER disrupt live SWR decoders
        return 0




# =============================================================================
# Stage-A v37.1 Strictly Read-Only Fail-Closed Live Sidecar Lookups (< 0.5 ms)
# =============================================================================
import math as _math
from datetime import timedelta as _timedelta
from urllib.parse import quote as _url_quote
import numpy as _np

from . import awc_meteorology as _awc_met
from .sat_kt_ring_extractor import (
    project_upwind_kt_gradient as _project_upwind_kt_gradient,
    unpack_kt_ring_bytes as _unpack_kt_ring_bytes,
)

DEFAULT_ARCHIVE_DB_PATH = Path("/Users/xiong/weather_hot/archive.db")
ENV_ARCHIVE_DB_PATH_KEY = "PM_ARCHIVE_DB_PATH"
DEFAULT_MIN_LAG_SEC: float = 900.0
DEFAULT_MAX_AGE_SEC: float = 5400.0
RO_TIMEOUT_SEC: float = 0.05
LO_6H_WINDOW_SEC: float = 6.0 * 3600.0

_RO_TLS = threading.local()


def _sqlite_ro_uri(path: Path) -> str:
    return f"file:{_url_quote(str(path.resolve()), safe='/')}?mode=ro"


def _get_cached_ro_conn(target: Path) -> sqlite3.Connection:
    resolved = target.resolve()
    ino = resolved.stat().st_ino
    cache: dict[str, tuple[int, sqlite3.Connection]] | None = getattr(_RO_TLS, "conns", None)
    if cache is None:
        cache = {}
        _RO_TLS.conns = cache
    key = str(resolved)
    hit = cache.get(key)
    if hit is not None:
        old_ino, old_con = hit
        if old_ino == ino:
            return old_con
        try:
            old_con.close()
        except Exception:
            pass
        cache.pop(key, None)
    con = sqlite3.connect(_sqlite_ro_uri(resolved), uri=True, timeout=RO_TIMEOUT_SEC)
    con.execute("PRAGMA query_only=ON")
    con.execute(f"PRAGMA busy_timeout={int(round(RO_TIMEOUT_SEC * 1000.0))}")
    cache[key] = (ino, con)
    return con


def close_cached_ro_connections() -> None:
    cache: dict[str, tuple[int, sqlite3.Connection]] | None = getattr(_RO_TLS, "conns", None)
    if not cache:
        return
    for _k, (_ino, con) in list(cache.items()):
        try:
            con.close()
        except Exception:
            pass
    cache.clear()


def _coerce_utc_datetime(ts_or_dt: datetime | str | float | int) -> datetime:
    if isinstance(ts_or_dt, datetime):
        dt = ts_or_dt
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    if isinstance(ts_or_dt, (int, float)):
        val = float(ts_or_dt)
        if not _math.isfinite(val):
            raise ValueError("non_finite_obs_utc")
        return datetime.fromtimestamp(val, tz=timezone.utc)
    txt = str(ts_or_dt).strip()
    if not txt:
        raise ValueError("empty_obs_utc")
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    dt = datetime.fromisoformat(txt)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def resolve_archive_db_path(db_path: Path | str | None = None) -> Path | None:
    if db_path is not None:
        return Path(db_path)
    env_p = os.environ.get(ENV_ARCHIVE_DB_PATH_KEY, "").strip()
    if env_p:
        return Path(env_p)
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    return DEFAULT_ARCHIVE_DB_PATH


def query_latest_kt_ring_before_safe(
    station_id: str,
    obs_utc: datetime | str | float | int,
    *,
    min_lag_sec: float = DEFAULT_MIN_LAG_SEC,
    max_age_sec: float = DEFAULT_MAX_AGE_SEC,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """Strictly read-only, fail-closed causal lookup of latest `kt_ring[8, 2]` frame (`15m <= age <= 90m`)."""
    try:
        st_u = str(station_id).strip().upper()
        if not st_u:
            return None
        min_lag = float(min_lag_sec)
        max_age = float(max_age_sec)
        if not (_math.isfinite(min_lag) and _math.isfinite(max_age) and 0.0 <= min_lag <= max_age):
            return None
        target = resolve_kt_ring_db_path(db_path)
        if target is None or not target.is_file():
            return None
        obs_dt = _coerce_utc_datetime(obs_utc)
        obs_ts = obs_dt.timestamp()
        hi_dt = (obs_dt - _timedelta(seconds=min_lag)).replace(second=0, microsecond=0)
        lo_raw = obs_dt - _timedelta(seconds=max_age)
        lo_dt = lo_raw.replace(second=0, microsecond=0)
        if lo_raw.second > 0 or lo_raw.microsecond > 0:
            lo_dt = lo_dt + _timedelta(minutes=1)
        if lo_dt > hi_dt:
            return None
        lo_iso = lo_dt.strftime("%Y-%m-%dT%H:%MZ")
        hi_iso = hi_dt.strftime("%Y-%m-%dT%H:%MZ")
        con = _get_cached_ro_conn(target)
        try:
            row = con.execute(
                """
                SELECT scan_utc, source_id, kt_0, valid_mask_u16, kt_ring_blob
                FROM sat_kt_ring_frames
                WHERE station_id = ?
                  AND scan_utc >= ?
                  AND scan_utc <= ?
                  AND kt_0 IS NOT NULL
                  AND valid_mask_u16 > 0
                ORDER BY scan_utc DESC, valid_mask_u16 DESC
                LIMIT 1
                """,
                (st_u, lo_iso, hi_iso),
            ).fetchone()
        except sqlite3.Error:
            close_cached_ro_connections()
            return None
        if row is None:
            return None
        scan_utc_s, source_id, kt_0_raw, vmask_raw, blob_raw = row
        scan_dt = _coerce_utc_datetime(str(scan_utc_s))
        age_sec = obs_ts - scan_dt.timestamp()
        if not (min_lag <= age_sec <= max_age):
            return None
        blob = bytes(blob_raw)
        if len(blob) != PACK_BYTES:
            return None
        kt_0 = None if kt_0_raw is None else float(kt_0_raw)
        if kt_0 is None or not _math.isfinite(kt_0):
            return None
        vmask_u16 = int(vmask_raw)
        if vmask_u16 <= 0:
            return None
        kt_ring, valid_mask = _unpack_kt_ring_bytes(blob)
        return {
            "station_id": st_u,
            "scan_utc": str(scan_utc_s),
            "source_id": str(source_id),
            "kt_0": kt_0,
            "valid_mask_u16": vmask_u16,
            "kt_ring": kt_ring,
            "valid_mask": valid_mask,
            "kt_ring_blob": blob,
            "age_sec": round(float(age_sec), 2),
        }
    except Exception:  # noqa: BLE001
        return None


def compute_upwind_kt_40km_gsol(
    *,
    kt_0: float | None,
    kt_ring: _np.ndarray | Sequence[Sequence[float]] | None = None,
    valid_mask: _np.ndarray | None = None,
    kt_ring_blob: bytes | None = None,
    wind_dir_deg: float | None,
    wind_spd_ms: float | None,
    rem_24: float | None,
    solar_elev_deg: float | None,
    min_wind_ms: float = 1.0,
) -> float:
    """Pure function for Stage-A v37.1 Wave 1A (`phi[26]`, Channel `sw_rad_c`):
        `delta_kt_40km(METAR_10m_wind) * clip(rem_24, 0, 1) * max(0, sin(solar_elev_deg))`
    Strictly `0.0` on missing/stale ring, calm/missing wind, night, post-peak, or error.
    """
    try:
        if kt_0 is None or wind_dir_deg is None or wind_spd_ms is None or rem_24 is None or solar_elev_deg is None:
            return 0.0
        kt0_f, wdir_f, wspd_f, rem_f, sol_f = float(kt_0), float(wind_dir_deg), float(wind_spd_ms), float(rem_24), float(solar_elev_deg)
        if not all(_math.isfinite(v) for v in (kt0_f, wdir_f, wspd_f, rem_f, sol_f)):
            return 0.0
        rem = max(0.0, min(1.0, rem_f))
        if rem <= 0.0 or sol_f <= 0.0 or wspd_f < float(min_wind_ms):
            return 0.0
        sin_el = max(0.0, _math.sin(_math.radians(sol_f)))
        if sin_el <= 0.0:
            return 0.0
        ring_arr = kt_ring
        vmask_arr = valid_mask
        if ring_arr is None:
            if kt_ring_blob is None or len(kt_ring_blob) != PACK_BYTES:
                return 0.0
            ring_arr, vmask_arr = _unpack_kt_ring_bytes(bytes(kt_ring_blob))
        proj = _project_upwind_kt_gradient(
            kt_0=kt0_f, kt_ring=ring_arr, wind_dir_deg=wdir_f, wind_spd_ms=wspd_f,
            valid_mask=vmask_arr, min_wind_ms=float(min_wind_ms),
        )
        d40 = float(proj["delta_kt_40km"])
        if not _math.isfinite(d40):
            return 0.0
        return float(d40 * rem * sin_el)
    except Exception:  # noqa: BLE001
        return 0.0


def resolve_live_upwind_kt_40km_gsol_safe(
    *,
    station_id: str,
    obs_utc: datetime | str | float | int,
    wind_dir_deg: float | None,
    wind_spd_ms: float | None,
    rem_24: float | None,
    solar_elev_deg: float | None,
    min_lag_sec: float = DEFAULT_MIN_LAG_SEC,
    max_age_sec: float = DEFAULT_MAX_AGE_SEC,
    db_path: Path | str | None = None,
) -> float:
    rec = query_latest_kt_ring_before_safe(
        station_id, obs_utc, min_lag_sec=min_lag_sec, max_age_sec=max_age_sec, db_path=db_path,
    )
    if rec is None:
        return 0.0
    return compute_upwind_kt_40km_gsol(
        kt_0=rec["kt_0"], kt_ring=rec["kt_ring"], valid_mask=rec["valid_mask"],
        wind_dir_deg=wind_dir_deg, wind_spd_ms=wind_spd_ms, rem_24=rem_24, solar_elev_deg=solar_elev_deg,
    )


def _decode_metar_eff_low_cloud_fast(raw_text: str) -> float | None:
    if not raw_text:
        return None
    dec = _awc_met.decode_full_metar_16cat(str(raw_text))
    v = dec.get("eff_low_cloud")
    if v is None:
        return None
    fv = float(v)
    return fv if _math.isfinite(fv) else None


def query_lo_6h_from_archive_ro_safe(
    station_id: str,
    obs_utc: datetime | str | float | int,
    *,
    window_sec: float = LO_6H_WINDOW_SEC,
    archive_db_path: Path | str | None = None,
) -> float | None:
    """Strictly read-only, fail-closed causal mean `eff_low_cloud` over `[obs_utc - 6h, obs_utc]`."""
    try:
        st_u = str(station_id).strip().upper()
        if not st_u:
            return None
        target = resolve_archive_db_path(archive_db_path)
        if target is None or not target.is_file():
            return None
        obs_dt = _coerce_utc_datetime(obs_utc)
        obs_ts = obs_dt.timestamp()
        lo_dt = obs_dt - _timedelta(seconds=float(window_sec))
        lo_iso = (lo_dt - _timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        hi_iso = (obs_dt + _timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        con = _get_cached_ro_conn(target)
        try:
            rows = con.execute(
                """
                SELECT valid_at, raw_text
                FROM reported_trajectory_observations
                WHERE station_id = ?
                  AND source_lane = 'awc'
                  AND valid_at >= ?
                  AND valid_at <= ?
                ORDER BY valid_at ASC
                """,
                (st_u, lo_iso, hi_iso),
            ).fetchall()
        except sqlite3.Error:
            close_cached_ro_connections()
            return None
        vals: list[float] = []
        lo_ts = obs_ts - float(window_sec)
        for va, raw in rows:
            if not raw:
                continue
            try:
                ts = _coerce_utc_datetime(str(va)).timestamp()
            except Exception:
                continue
            if lo_ts <= ts <= obs_ts:
                lv = _decode_metar_eff_low_cloud_fast(str(raw))
                if lv is not None:
                    vals.append(lv)
        if not vals:
            return None
        return round(float(sum(vals) / len(vals)), 5)
    except Exception:  # noqa: BLE001
        return None


def hydrate_v37_1_live_state_ro_safe(
    seb_state: dict[str, Any],
    *,
    station_id: str,
    obs_utc: datetime | str | float | int | None,
    kt_ring_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Fail-closed `<0.5ms` RO hydration of `lo_6h` (Wave 1B) & `upwind_kt_40km_gsol` (Wave 1A) onto `seb_state`."""
    if not isinstance(seb_state, dict) or obs_utc is None:
        return seb_state
    if seb_state.get("lo_6h") is None:
        lo6 = query_lo_6h_from_archive_ro_safe(station_id, obs_utc, archive_db_path=archive_db_path)
        if lo6 is not None:
            seb_state["lo_6h"] = lo6
    if seb_state.get("upwind_kt_40km_gsol") is None:
        tau24 = seb_state.get("tau_24h", seb_state.get("tau"))
        rem24 = (1.0 - max(0.0, min(1.0, float(tau24)))) if (tau24 is not None and _math.isfinite(float(tau24))) else None
        upw = resolve_live_upwind_kt_40km_gsol_safe(
            station_id=station_id,
            obs_utc=obs_utc,
            wind_dir_deg=seb_state.get("wdir_obs_deg"),
            wind_spd_ms=seb_state.get("wspd_obs_ms"),
            rem_24=rem24,
            solar_elev_deg=seb_state.get("solar_elev_deg"),
            db_path=kt_ring_db_path,
        )
        seb_state["upwind_kt_40km_gsol"] = round(float(upw), 6)
    return seb_state


__all__ = [
    "DEFAULT_KT_RING_DB_PATH",
    "ENV_DB_PATH_KEY",
    "DEFAULT_ARCHIVE_DB_PATH",
    "ENV_ARCHIVE_DB_PATH_KEY",
    "resolve_kt_ring_db_path",
    "resolve_archive_db_path",
    "record_kt_ring_batch",
    "record_kt_ring_batch_safe",
    "close_cached_ro_connections",
    "query_latest_kt_ring_before_safe",
    "compute_upwind_kt_40km_gsol",
    "resolve_live_upwind_kt_40km_gsol_safe",
    "query_lo_6h_from_archive_ro_safe",
    "hydrate_v37_1_live_state_ro_safe",
]
