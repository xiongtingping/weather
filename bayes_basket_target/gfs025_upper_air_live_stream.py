#!/usr/bin/env python3
"""Lightweight incremental NOAA GFS 0.25° 4-field upper-air streamer and strict-as-of
read-only profile resolver for `p0_seb_bayes_v31` (`v31_gfs_lowcloud_s1b_k1`).

Architecture (strictly compliant with Single-Writer Scheduling Law & Zero-GRIB-Residue):
  1. Zero raw GRIB2 files ever written to disk (100% in-memory HTTP 206 Range slicing +
     memory-bounded `idx49` ecCodes point extraction, ~5.4 ms/msg).
  2. Proven rock-solid `urllib3.PoolManager` + `certifi.where()` (zero `httpx` HTTP/2 stalls).
  3. 4 core pressure-level fields ONLY:
       - `t925_c` : `:TMP:925 mb:`   (K -> °C, round 3)
       - `t850_c` : `:TMP:850 mb:`   (K -> °C, round 3)
       - `t700_c` : `:TMP:700 mb:`   (K -> °C, round 3)
       - `blh_m`  : `:HPBL:surface:` (m AGL, round 2)
  4. Homologous 49-station nearest-land grid-cell extraction (`idx49`) bit-exact with
     `/Volumes/weather_data/weather_cold/gfs025_upper_air_2yr.db` (`max_abs_diff == 0.0`).
  5. Independent hot WAL SQLite sidecar (`/Users/xiong/weather_hot/gfs025_upper_air_live.db`,
     overridable via `PM_GFS025_LIVE_DB`): ZERO SSOT writer-slot contention, atomic per-run
     commit, 90-day rolling retention pruning, health summary view, idempotent re-entry.
  6. GCS NOAA NODD primary + AWS S3 NOAA NODD automatic per-message/per-step failover.
  7. Strict-as-of causal contract:
       `published_at_utc = max(run_utc + 4h, ingested_at_utc)`  (live)
       `published_at_utc = run_utc + 4h`                        (historical replay/parity)
     Read-only resolver strictly enforces `published_at_utc <= cutoff_utc`.
  8. Complete `L0–L3` graceful degradation state machine:
       - `L0_NATIVE_OK`          : fresh strict-as-of native GFS run (`age <= 18h`)
       - `L1_NATIVE_PRIOR_RUN`   : prior complete strict-as-of GFS run (`age > 18h`, yellow/red alert)
       - `L2_FALLBACK_LEGACY_UA` : optional legacy forward upper-air fallback (rejects dead `700.0m`)
       - `L3_NEUTRAL_DEGRADED`   : `blh_pk_m = 700.0`, `xsc[8] = 0.0`, `xsc[10] = 0.0`, `g_deep = 0.5`
"""
from __future__ import annotations

import ctypes
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import math
import os
from pathlib import Path
import resource
import sqlite3
import sys
import threading
import time
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

import certifi
import urllib3

from .dwd_icon_eps_archive import _eccodes
from .native_deterministic_point_archive import (
    GFS_BASE_URL,
    RegularLatLonReader,
)
from .noaa_conus_archive import (
    GridPointReader,
    _bind_nearest,
    nearest_land_points,
)
from .station_registry import station_coordinates

GCS_GFS_BASE_URL = "https://storage.googleapis.com/global-forecast-system"
AWS_GFS_BASE_URL = GFS_BASE_URL  # https://noaa-gfs-bdp-pds.s3.amazonaws.com
SSOT_RO_DB = Path("/Users/xiong/weather_hot/bayes_basket_target_ssot.db")
DEFAULT_LIVE_DB = Path("/Users/xiong/weather_hot/gfs025_upper_air_live.db")
DEFAULT_COLD_2YR_DB = Path("/Volumes/weather_data/weather_cold/gfs025_upper_air_2yr.db")

PROVENANCE = "NOAA_GFS_025_NATIVE"
PROVIDER_GCS = "GCS_NOAA_NODD"
PROVIDER_AWS = "AWS_NOAA_NODD"

CORE_FIELD_PATTERNS: dict[str, str] = {
    "t925": ":TMP:925 mb:",
    "t850": ":TMP:850 mb:",
    "t700": ":TMP:700 mb:",
    "blh": ":HPBL:surface:",
}
CORE_FIELDS: tuple[str, ...] = ("t925", "t850", "t700", "blh")
DEFAULT_LIVE_STEPS: tuple[int, ...] = (0, 6, 12, 18, 24, 30, 36, 42, 48)
CORE_TRAINING_STEPS: tuple[int, ...] = (24, 30, 36, 42, 48)

MAX_INDEX_BYTES = 2 * 1024 * 1024
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
KNOWABLE_LAG_HOURS = 4
RETENTION_DAYS = 90
STALE_PRIOR_RUN_HOURS = 18.0
ALERT_DEGRADED_RUNS = 2

# Degradation states
STATE_L0_NATIVE_OK = "L0_NATIVE_OK"
STATE_L1_NATIVE_PRIOR_RUN = "L1_NATIVE_PRIOR_RUN"
STATE_L2_FALLBACK_LEGACY_UA = "L2_FALLBACK_LEGACY_UA"
STATE_L3_NEUTRAL_DEGRADED = "L3_NEUTRAL_DEGRADED"

NEUTRAL_BLH_M = 700.0
NEUTRAL_G_DEEP = 0.5


def default_live_db_path() -> Path:
    env_val = str(os.environ.get("PM_GFS025_LIVE_DB", "")).strip()
    return Path(env_val) if env_val else DEFAULT_LIVE_DB


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(ts: str | datetime) -> datetime:
    if isinstance(ts, datetime):
        return ts.astimezone(timezone.utc) if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(timezone.utc)


def rss_mb() -> float:
    ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return float(ru) / (1024.0 * 1024.0) if sys.platform == "darwin" else float(ru) / 1024.0


def gfs_step_urls(run_utc: datetime, lead_h: int) -> tuple[tuple[str, str], tuple[str, str]]:
    """Return ((provider_id, url), ...) in priority order: GCS primary -> AWS failover."""
    st = run_utc.astimezone(timezone.utc)
    rel = f"gfs.{st:%Y%m%d}/{st:%H}/atmos/gfs.t{st:%H}z.pgrb2.0p25.f{int(lead_h):03d}"
    return (
        (PROVIDER_GCS, f"{GCS_GFS_BASE_URL}/{rel}"),
        (PROVIDER_AWS, f"{AWS_GFS_BASE_URL}/{rel}"),
    )


def parse_gfs_idx_core_spans(idx_text: str) -> dict[str, tuple[int, int | None]]:
    """Parse NOAA GFS .idx inventory into exact byte (offset, length|None) for the 4 core fields.

    If a target record is the last record in the GRIB2 file, length is None (open-ended Range bytes=off-).
    """
    entries: list[tuple[int, str]] = []
    for raw in idx_text.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        parts = ln.split(":")
        if len(parts) < 6:
            continue
        try:
            off = int(parts[1])
        except ValueError:
            continue
        entries.append((off, ln))

    out: dict[str, tuple[int, int | None]] = {}
    for i, (off, ln) in enumerate(entries):
        nxt = entries[i + 1][0] if i + 1 < len(entries) else None
        length = (nxt - off) if nxt is not None else None
        for fk, pat in CORE_FIELD_PATTERNS.items():
            if fk not in out and pat in ln:
                out[fk] = (off, length)
    return out


def format_byte_range(off: int, length: int | None) -> str:
    if length is None:
        return f"bytes={int(off)}-"
    if length <= 0:
        raise ValueError(f"invalid_byte_length:{length}")
    return f"bytes={int(off)}-{int(off) + int(length) - 1}"


def build_http_pool(maxsize: int = 16, connect_timeout: float = 10.0, read_timeout: float = 25.0) -> urllib3.PoolManager:
    return urllib3.PoolManager(
        num_pools=4,
        maxsize=maxsize,
        retries=False,
        cert_reqs="CERT_REQUIRED",
        ca_certs=certifi.where(),
        timeout=urllib3.Timeout(connect=connect_timeout, read=read_timeout),
    )


HttpGetFn = Callable[[str, dict[str, str] | None], tuple[int, bytes]]


def make_urllib3_getter(pool: urllib3.PoolManager) -> HttpGetFn:
    def _get(url: str, headers: dict[str, str] | None = None) -> tuple[int, bytes]:
        resp = pool.request("GET", url, headers=headers or {}, retries=False)
        return int(resp.status), bytes(resp.data)

    return _get


def fetch_bytes_with_failover(
    getter: HttpGetFn,
    provider_urls: Sequence[tuple[str, str]],
    *,
    headers: dict[str, str] | None = None,
    cap_bytes: int = MAX_MESSAGE_BYTES,
    attempts: int = 2,
    backoff_s: float = 0.4,
) -> tuple[bytes | None, str, str, list[str]]:
    """Fetch bytes trying providers in priority order (GCS -> AWS).

    Returns (body_or_none, used_provider, used_url, failover_events).
    """
    failover_events: list[str] = []
    last_err = ""
    for attempt in range(attempts):
        if attempt > 0 and backoff_s > 0:
            time.sleep(backoff_s * attempt)
        for idx, (prov, url) in enumerate(provider_urls):
            try:
                status, data = getter(url, headers)
                if status in (200, 206):
                    if len(data) > cap_bytes:
                        raise OSError(f"response_over_cap:{len(data)}>{cap_bytes}")
                    return data, prov, url, failover_events
                last_err = f"http_{status}"
                if idx == 0 and len(provider_urls) > 1:
                    failover_events.append(f"{prov}:{last_err}->failover")
            except Exception as exc:  # noqa: BLE001
                last_err = f"{type(exc).__name__}:{str(exc)[:60]}"
                if idx == 0 and len(provider_urls) > 1:
                    failover_events.append(f"{prov}:{last_err}->failover")
    if last_err in ("http_403", "http_404"):
        return None, provider_urls[0][0], provider_urls[0][1], failover_events
    raise OSError(f"fetch_failed:{provider_urls[0][1]}:{last_err}")


def load_canonical_49_stations(ssot_db: Path = SSOT_RO_DB) -> list[str]:
    if ssot_db.is_file():
        con = sqlite3.connect(f"file:{ssot_db}?mode=ro", uri=True)
        try:
            con.execute("PRAGMA query_only=ON")
            sts = sorted(
                str(r[0])
                for r in con.execute(
                    "SELECT DISTINCT station_id FROM calibration_station_market_timezone_binding"
                ).fetchall()
                if str(r[0]).strip()
            )
        finally:
            con.close()
        if len(sts) == 49:
            return sts
    from . import seb_bayes_p1 as seb_p1  # lazy import to keep ingest RSS lean

    meta = seb_p1._load_station_meta()
    sts = sorted(str(s) for s in meta.keys() if str(s).strip())
    if len(sts) != 49:
        raise RuntimeError(f"Expected 49 canonical stations, got {len(sts)}")
    return sts


def init_sidecar_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=30.0)
    con.execute("PRAGMA journal_mode=WAL;")
    con.execute("PRAGMA synchronous=NORMAL;")
    con.execute("PRAGMA cache_size=-8000;")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS station_grid_cells (
            station_id TEXT PRIMARY KEY,
            req_lat REAL NOT NULL,
            req_lon REAL NOT NULL,
            grid_lat REAL NOT NULL,
            grid_lon REAL NOT NULL,
            distance_km REAL NOT NULL,
            moved INTEGER NOT NULL,
            sampling_rule TEXT NOT NULL,
            ref_run_utc TEXT NOT NULL
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS gfs025_upper_air_live (
            station_id TEXT NOT NULL,
            run_utc TEXT NOT NULL,
            valid_utc TEXT NOT NULL,
            lead_h INTEGER NOT NULL,
            published_at_utc TEXT NOT NULL,
            source_provider TEXT NOT NULL,
            t925_c REAL NOT NULL,
            t850_c REAL NOT NULL,
            t700_c REAL NOT NULL,
            blh_m REAL NOT NULL,
            provenance TEXT NOT NULL,
            ingested_at_utc TEXT NOT NULL,
            PRIMARY KEY (station_id, run_utc, lead_h)
        )
        """
    )
    con.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_gfs_live_st_valid_pub
        ON gfs025_upper_air_live(station_id, valid_utc, published_at_utc)
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS capture_run_log (
            run_utc TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            steps_requested TEXT NOT NULL,
            steps_ok INTEGER NOT NULL DEFAULT 0,
            rows_written INTEGER NOT NULL DEFAULT 0,
            total_bytes INTEGER NOT NULL DEFAULT 0,
            elapsed_sec REAL NOT NULL DEFAULT 0.0,
            peak_rss_mb REAL NOT NULL DEFAULT 0.0,
            gcs_msgs INTEGER NOT NULL DEFAULT 0,
            aws_msgs INTEGER NOT NULL DEFAULT 0,
            failover_count INTEGER NOT NULL DEFAULT 0,
            detail TEXT NOT NULL DEFAULT '',
            at_utc TEXT NOT NULL
        )
        """
    )
    con.execute(
        """
        CREATE VIEW IF NOT EXISTS gfs025_health_summary AS
        SELECT
            (SELECT MAX(run_utc) FROM capture_run_log WHERE status='OK') AS latest_ok_run_utc,
            (SELECT COUNT(*) FROM capture_run_log WHERE status='OK') AS ok_runs_total,
            (SELECT COUNT(*) FROM capture_run_log WHERE status!='OK') AS failed_runs_total,
            (SELECT COUNT(DISTINCT station_id) FROM gfs025_upper_air_live) AS distinct_stations,
            (SELECT COUNT(*) FROM gfs025_upper_air_live) AS total_rows,
            (SELECT SUM(gcs_msgs) FROM capture_run_log) AS gcs_msgs_total,
            (SELECT SUM(aws_msgs) FROM capture_run_log) AS aws_msgs_total,
            (SELECT SUM(failover_count) FROM capture_run_log) AS failover_events_total
        """
    )
    con.commit()
    return con


def resolve_or_load_station_grid_cells(
    con: sqlite3.Connection,
    getter: HttpGetFn,
    ref_run_utc: datetime,
    *,
    seed_from_cold_db: Path | None = None,
) -> tuple[list[str], list[tuple[float, float]]]:
    """Load cached 49 nearest-land GFS 0.25° cells, or derive once from GFS LAND:surface GRIB2."""
    existing = {
        str(r[0]): (float(r[1]), float(r[2]))
        for r in con.execute("SELECT station_id, grid_lat, grid_lon FROM station_grid_cells").fetchall()
    }
    if len(existing) == 49:
        sts = sorted(existing.keys())
        return sts, [existing[s] for s in sts]

    if seed_from_cold_db is not None and seed_from_cold_db.is_file():
        ccon = sqlite3.connect(f"file:{seed_from_cold_db}?mode=ro", uri=True)
        try:
            ccon.execute("PRAGMA query_only=ON")
            rows = ccon.execute(
                "SELECT station_id, req_lat, req_lon, grid_lat, grid_lon, distance_km, moved, sampling_rule, ref_run_init_utc "
                "FROM station_grid_cells"
            ).fetchall()
        finally:
            ccon.close()
        if len(rows) == 49:
            con.executemany(
                "INSERT OR REPLACE INTO station_grid_cells "
                "(station_id, req_lat, req_lon, grid_lat, grid_lon, distance_km, moved, sampling_rule, ref_run_utc) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                rows,
            )
            con.commit()
            rows_s = sorted(rows, key=lambda r: str(r[0]))
            return [str(r[0]) for r in rows_s], [(float(r[3]), float(r[4])) for r in rows_s]

    stations = load_canonical_49_stations()
    p_urls_f0 = gfs_step_urls(ref_run_utc, 0)
    idx_urls = tuple((p, u + ".idx") for p, u in p_urls_f0)
    idx_raw, _, _, _ = fetch_bytes_with_failover(getter, idx_urls, cap_bytes=MAX_INDEX_BYTES)
    if idx_raw is None:
        raise RuntimeError(f"cannot_fetch_reference_land_idx:{idx_urls[0][1]}")
    entries = []
    for raw in idx_raw.decode("utf-8", "replace").splitlines():
        parts = raw.strip().split(":")
        if len(parts) >= 6 and parts[1].isdigit():
            entries.append((int(parts[1]), raw.strip()))
    land_span = None
    for i, (off, ln) in enumerate(entries):
        if ":LAND:surface:" in ln:
            nxt = entries[i + 1][0] if i + 1 < len(entries) else None
            land_span = (off, (nxt - off) if nxt is not None else None)
            break
    if land_span is None:
        raise RuntimeError("land_surface_not_in_f000_idx")
    rng = format_byte_range(land_span[0], land_span[1])
    land_msg, _, _, _ = fetch_bytes_with_failover(
        getter, p_urls_f0, headers={"Range": rng}, cap_bytes=MAX_MESSAGE_BYTES
    )
    if land_msg is None:
        raise RuntimeError("failed_download_land_surface_msg")

    req_list = [
        (float(station_coordinates(st)["latitude"]), float(station_coordinates(st)["longitude"]))
        for st in stations
    ]
    placed_list = nearest_land_points(land_msg, req_list)
    del land_msg

    ref_iso = utc_iso(ref_run_utc)
    grid_pts: list[tuple[float, float]] = []
    for st, (rlat, rlon), cell in zip(stations, req_list, placed_list):
        if cell is None:
            glat, glon, dist_km, moved, rule = rlat, rlon, 0.0, 0, "fallback_raw_coord"
        else:
            glat = float(cell["latitude"])
            glon = float(cell["longitude"])
            dist_km = float(cell.get("distance_km") or 0.0)
            moved = 1 if cell.get("moved") else 0
            rule = str(cell.get("rule") or "nearest_land_cell_v1")
        con.execute(
            "INSERT OR REPLACE INTO station_grid_cells "
            "(station_id, req_lat, req_lon, grid_lat, grid_lon, distance_km, moved, sampling_rule, ref_run_utc) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (st, rlat, rlon, glat, glon, dist_km, moved, rule, ref_iso),
        )
        grid_pts.append((glat, glon))
    con.commit()
    return stations, grid_pts


def nearest_point_raw_value(
    message: bytes, *, latitude: float, longitude: float
) -> tuple[float, float]:
    """Unit-agnostic ecCodes nearest-grid-point reader (works for TMP [K] and HPBL [m] alike)."""
    library = _eccodes()
    _bind_nearest(library)
    buf = ctypes.create_string_buffer(message, len(message))
    handle = library.codes_handle_new_from_message(None, buf, ctypes.c_size_t(len(message)))
    if not handle:
        raise OSError("grib_nearest_message_unreadable")
    try:
        err = ctypes.c_int()
        nearest = library.codes_grib_nearest_new(handle, ctypes.byref(err))
        if not nearest or err.value != 0:
            raise OSError("grib_nearest_unavailable")
        try:
            lats = (ctypes.c_double * 4)()
            lons = (ctypes.c_double * 4)()
            values = (ctypes.c_double * 4)()
            distances = (ctypes.c_double * 4)()
            indexes = (ctypes.c_int * 4)()
            length = ctypes.c_size_t(4)
            lon = float(longitude) % 360.0
            if library.codes_grib_nearest_find(
                nearest, handle, ctypes.c_double(float(latitude)),
                ctypes.c_double(lon), 0,
                lats, lons, values, distances, indexes,
                ctypes.byref(length),
            ) != 0:
                raise OSError("grib_nearest_find_failed")
            best = min(range(int(length.value)), key=lambda i: distances[i])
            val = float(values[best])
            dist = float(distances[best])
        finally:
            library.codes_grib_nearest_delete(nearest)
        if not math.isfinite(val):
            raise ValueError(f"grib_nearest_non_finite_value:{val}")
    finally:
        library.codes_handle_delete(handle)
    return val, dist


class Idx49Decoder:
    """Memory-bounded in-memory ecCodes 49-station extractor (zero disk I/O, bit-exact with RegularLatLonReader)."""

    def __init__(self, stations: Sequence[str], grid_pts: Sequence[tuple[float, float]]) -> None:
        self.stations = tuple(str(s) for s in stations)
        self.grid_pts = tuple((float(la), float(lo)) for la, lo in grid_pts)
        self._lib = _eccodes()
        self._decode_lock = threading.Lock()
        self._idx49: tuple[int, ...] | None = None
        self._expected_npts: int = 0

    def _ensure_idx49_locked(self, sample_msg: bytes) -> tuple[tuple[int, ...], int]:
        if self._idx49 is not None:
            return self._idx49, self._expected_npts
        reader = RegularLatLonReader(list(self.grid_pts), slow=nearest_point_raw_value)
        vals = reader.kelvin(sample_msg)
        if any(v is None for v in vals):
            raise RuntimeError("idx49_derivation_none_value")
        idx49 = tuple(int(x) for x in next(iter(reader._indexes.values())))
        buf = ctypes.create_string_buffer(sample_msg, len(sample_msg))
        h = self._lib.codes_handle_new_from_message(None, buf, ctypes.c_size_t(len(sample_msg)))
        if not h:
            raise OSError("grib_handle_unreadable")
        try:
            arr = GridPointReader._array(self._lib, h, b"values")
            npts = int(len(arr))
            for k, idx_i in enumerate(idx49):
                if float(arr[idx_i]) != float(vals[k]):
                    raise RuntimeError(f"idx49_parity_mismatch:{k}")
        finally:
            self._lib.codes_handle_delete(h)
        self._idx49 = idx49
        self._expected_npts = npts
        return idx49, npts

    def decode_49(self, msg: bytes) -> list[float]:
        """Memory-bounded in-memory GRIB2 49-point extraction (~5.4ms/msg).

        Serializes only the 5.4ms 8.3MB ctypes array allocation across worker threads while keeping
        all HTTP Range downloads 100% concurrent.
        """
        with self._decode_lock:
            idx49, expected_npts = self._ensure_idx49_locked(msg)
            buf = ctypes.create_string_buffer(msg, len(msg))
            h = self._lib.codes_handle_new_from_message(None, buf, ctypes.c_size_t(len(msg)))
            if not h:
                raise OSError("grib_handle_unreadable")
            try:
                if GridPointReader._long(self._lib, h, b"bitmapPresent") == 0:
                    arr = GridPointReader._array(self._lib, h, b"values")
                    if len(arr) == expected_npts:
                        out = [float(arr[i]) for i in idx49]
                        if all(math.isfinite(x) for x in out):
                            return out
            finally:
                self._lib.codes_handle_delete(h)
            out_fb: list[float] = []
            for lat, lon in self.grid_pts:
                v, _ = nearest_point_raw_value(msg, latitude=lat, longitude=lon)
                if not math.isfinite(float(v)):
                    raise ValueError(f"grib_missing_value_at_{lat}_{lon}")
                out_fb.append(float(v))
            return out_fb


@dataclass
class IngestRunReceipt:
    run_utc: str
    status: str
    steps_requested: list[int]
    steps_ok: int
    rows_written: int
    total_bytes: int
    idx_bytes: int
    grib_bytes: int
    elapsed_sec: float
    rss_before_mb: float
    rss_after_mb: float
    gcs_msgs: int
    aws_msgs: int
    failover_events: list[str]
    published_at_utc: str
    ingested_at_utc: str
    skipped_idempotent: bool = False
    detail: str = ""


def ingest_gfs_run_incremental(
    db_path: Path | None,
    run_utc: datetime,
    *,
    steps: Sequence[int] = DEFAULT_LIVE_STEPS,
    getter: HttpGetFn | None = None,
    workers: int = 8,
    now_utc: datetime | None = None,
    historical_asof_mode: bool = False,
    seed_cells_from_cold_db: Path | None = DEFAULT_COLD_2YR_DB,
    prune_retention_days: int | None = RETENTION_DAYS,
    force_reingest: bool = False,
) -> IngestRunReceipt:
    """Incrementally fetch 4 core GFS 0.25° fields for one run_utc via HTTP Range (0 GRIB files on disk)
    and commit all (49 * len(steps)) rows atomically into the independent WAL sidecar DB.
    """
    t0 = time.monotonic()
    rss_start = rss_mb()
    target_db = default_live_db_path() if db_path is None else Path(db_path)
    run_dt = run_utc.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    run_iso = utc_iso(run_dt)
    steps_list = [int(s) for s in steps]
    steps_csv = ",".join(str(s) for s in steps_list)

    own_pool = None
    if getter is None:
        own_pool = build_http_pool(maxsize=max(12, workers + 4))
        getter = make_urllib3_getter(own_pool)

    con = init_sidecar_db(target_db)
    try:
        if not force_reingest:
            existing_counts = dict(
                con.execute(
                    "SELECT lead_h, COUNT(*) FROM gfs025_upper_air_live WHERE run_utc=? GROUP BY lead_h",
                    (run_iso,),
                ).fetchall()
            )
            if all(existing_counts.get(s, 0) == 49 for s in steps_list):
                prev_pub = con.execute(
                    "SELECT MAX(published_at_utc), MAX(ingested_at_utc) FROM gfs025_upper_air_live WHERE run_utc=?",
                    (run_iso,),
                ).fetchone()
                return IngestRunReceipt(
                    run_utc=run_iso,
                    status="OK_IDEMPOTENT_SKIP",
                    steps_requested=steps_list,
                    steps_ok=len(steps_list),
                    rows_written=0,
                    total_bytes=0,
                    idx_bytes=0,
                    grib_bytes=0,
                    elapsed_sec=round(time.monotonic() - t0, 3),
                    rss_before_mb=round(rss_start, 2),
                    rss_after_mb=round(rss_mb(), 2),
                    gcs_msgs=0,
                    aws_msgs=0,
                    failover_events=[],
                    published_at_utc=str(prev_pub[0] or ""),
                    ingested_at_utc=str(prev_pub[1] or ""),
                    skipped_idempotent=True,
                    detail="already_complete_49xsteps",
                )

        stations, grid_pts = resolve_or_load_station_grid_cells(
            con, getter, run_dt, seed_from_cold_db=seed_cells_from_cold_db
        )
        decoder = Idx49Decoder(stations, grid_pts)

        idx_bytes_total = 0
        grib_bytes_total = 0
        gcs_msgs = 0
        aws_msgs = 0
        failover_events: list[str] = []
        step_spans: dict[int, tuple[dict[str, tuple[int, int | None]], tuple[tuple[str, str], ...]]] = {}

        def _fetch_idx(lead_h: int):
            p_urls = gfs_step_urls(run_dt, lead_h)
            idx_urls = tuple((p, u + ".idx") for p, u in p_urls)
            raw, used_prov, _used_url, evs = fetch_bytes_with_failover(
                getter, idx_urls, cap_bytes=MAX_INDEX_BYTES
            )
            if raw is None:
                return lead_h, None, p_urls, used_prov, 0, evs
            spans = parse_gfs_idx_core_spans(raw.decode("utf-8", "replace"))
            ordered = p_urls if used_prov == p_urls[0][0] else (p_urls[1], p_urls[0])
            return lead_h, spans, ordered, used_prov, len(raw), evs

        with ThreadPoolExecutor(max_workers=min(workers, max(1, len(steps_list)))) as ex:
            for lead_h, spans, ordered, used_prov, n_b, evs in ex.map(_fetch_idx, steps_list):
                idx_bytes_total += n_b
                failover_events.extend(evs)
                if spans is not None and all(k in spans for k in CORE_FIELDS):
                    step_spans[lead_h] = (spans, ordered)

        if len(step_spans) != len(steps_list):
            missing_steps = [s for s in steps_list if s not in step_spans]
            ing_iso = utc_iso(now_utc or utc_now())
            con.execute(
                """INSERT OR REPLACE INTO capture_run_log
                   (run_utc, status, steps_requested, steps_ok, rows_written, total_bytes, elapsed_sec,
                    peak_rss_mb, gcs_msgs, aws_msgs, failover_count, detail, at_utc)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_iso, "INCOMPLETE_IDX", steps_csv, len(step_spans), 0, idx_bytes_total,
                    round(time.monotonic() - t0, 3), round(rss_mb(), 2), 0, 0,
                    len(failover_events), f"missing_idx_steps={missing_steps}", ing_iso,
                ),
            )
            con.commit()
            return IngestRunReceipt(
                run_utc=run_iso,
                status="INCOMPLETE_IDX",
                steps_requested=steps_list,
                steps_ok=len(step_spans),
                rows_written=0,
                total_bytes=idx_bytes_total,
                idx_bytes=idx_bytes_total,
                grib_bytes=0,
                elapsed_sec=round(time.monotonic() - t0, 3),
                rss_before_mb=round(rss_start, 2),
                rss_after_mb=round(rss_mb(), 2),
                gcs_msgs=0,
                aws_msgs=0,
                failover_events=failover_events,
                published_at_utc="",
                ingested_at_utc=ing_iso,
                detail=f"missing_idx_steps={missing_steps}",
            )

        jobs = [
            (lead_h, fk, step_spans[lead_h][1], step_spans[lead_h][0][fk][0], step_spans[lead_h][0][fk][1])
            for lead_h in steps_list
            for fk in CORE_FIELDS
        ]

        def _fetch_and_decode(job):
            lead_h, fk, ordered, off, length = job
            rng = format_byte_range(off, length)
            body, used_prov, _used_url, evs = fetch_bytes_with_failover(
                getter, ordered, headers={"Range": rng}, cap_bytes=MAX_MESSAGE_BYTES
            )
            if body is None:
                return lead_h, fk, None, used_prov, 0, evs, "missing_msg"
            n_b = len(body)
            vals = decoder.decode_49(body)
            del body
            if fk in ("t925", "t850", "t700"):
                conv = [round(v - 273.15, 3) for v in vals]
            else:
                conv = [round(v, 2) for v in vals]
            return lead_h, fk, conv, used_prov, n_b, evs, "ok"

        decoded: dict[int, dict[str, list[float]]] = {s: {} for s in steps_list}
        step_provider: dict[int, str] = {}
        errors: list[str] = []

        with ThreadPoolExecutor(max_workers=min(workers, max(1, len(jobs)))) as ex:
            for lead_h, fk, conv, used_prov, n_b, evs, st_msg in ex.map(_fetch_and_decode, jobs):
                grib_bytes_total += n_b
                failover_events.extend(evs)
                if used_prov == PROVIDER_GCS:
                    gcs_msgs += 1
                elif used_prov == PROVIDER_AWS:
                    aws_msgs += 1
                if conv is None or st_msg != "ok":
                    errors.append(f"f{lead_h:03d}:{fk}:{st_msg}")
                else:
                    decoded[lead_h][fk] = conv
                    if step_provider.get(lead_h) != PROVIDER_AWS:
                        step_provider[lead_h] = used_prov

        ing_dt = (now_utc or utc_now()).astimezone(timezone.utc)
        ing_iso = utc_iso(ing_dt)
        nominal_pub_dt = run_dt + timedelta(hours=KNOWABLE_LAG_HOURS)
        pub_dt = nominal_pub_dt if historical_asof_mode else max(nominal_pub_dt, ing_dt)
        pub_iso = utc_iso(pub_dt)
        assert pub_dt > run_dt, "strict_as_of_violation: published_at_utc <= run_utc"

        total_bytes = idx_bytes_total + grib_bytes_total

        if errors or any(len(decoded[s]) != 4 for s in steps_list):
            con.execute(
                """INSERT OR REPLACE INTO capture_run_log
                   (run_utc, status, steps_requested, steps_ok, rows_written, total_bytes, elapsed_sec,
                    peak_rss_mb, gcs_msgs, aws_msgs, failover_count, detail, at_utc)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_iso, "INCOMPLETE_GRIB", steps_csv,
                    sum(1 for s in steps_list if len(decoded[s]) == 4), 0, total_bytes,
                    round(time.monotonic() - t0, 3), round(rss_mb(), 2),
                    gcs_msgs, aws_msgs, len(failover_events), ";".join(errors[:6]), ing_iso,
                ),
            )
            con.commit()
            return IngestRunReceipt(
                run_utc=run_iso,
                status="INCOMPLETE_GRIB",
                steps_requested=steps_list,
                steps_ok=sum(1 for s in steps_list if len(decoded[s]) == 4),
                rows_written=0,
                total_bytes=total_bytes,
                idx_bytes=idx_bytes_total,
                grib_bytes=grib_bytes_total,
                elapsed_sec=round(time.monotonic() - t0, 3),
                rss_before_mb=round(rss_start, 2),
                rss_after_mb=round(rss_mb(), 2),
                gcs_msgs=gcs_msgs,
                aws_msgs=aws_msgs,
                failover_events=failover_events,
                published_at_utc=pub_iso,
                ingested_at_utc=ing_iso,
                detail=";".join(errors[:6]),
            )

        rows_to_write: list[tuple] = []
        for lead_h in steps_list:
            valid_iso = utc_iso(run_dt + timedelta(hours=lead_h))
            prov_src = step_provider.get(lead_h, PROVIDER_GCS)
            t925s = decoded[lead_h]["t925"]
            t850s = decoded[lead_h]["t850"]
            t700s = decoded[lead_h]["t700"]
            blhs = decoded[lead_h]["blh"]
            for i, st_id in enumerate(stations):
                t925, t850, t700, blh = t925s[i], t850s[i], t700s[i], blhs[i]
                if not (
                    math.isfinite(t925) and math.isfinite(t850) and math.isfinite(t700)
                    and math.isfinite(blh) and blh >= 0.0
                ):
                    raise ValueError(f"invalid_decoded_value:{st_id}:f{lead_h:03d}")
                rows_to_write.append((
                    st_id, run_iso, valid_iso, int(lead_h), pub_iso, prov_src,
                    t925, t850, t700, blh, PROVENANCE, ing_iso,
                ))

        with con:
            con.executemany(
                """INSERT OR REPLACE INTO gfs025_upper_air_live
                   (station_id, run_utc, valid_utc, lead_h, published_at_utc, source_provider,
                    t925_c, t850_c, t700_c, blh_m, provenance, ingested_at_utc)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                rows_to_write,
            )
            con.execute(
                """INSERT OR REPLACE INTO capture_run_log
                   (run_utc, status, steps_requested, steps_ok, rows_written, total_bytes, elapsed_sec,
                    peak_rss_mb, gcs_msgs, aws_msgs, failover_count, detail, at_utc)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_iso, "OK", steps_csv, len(steps_list), len(rows_to_write), total_bytes,
                    round(time.monotonic() - t0, 3), round(rss_mb(), 2),
                    gcs_msgs, aws_msgs, len(failover_events), "atomic_commit_ok", ing_iso,
                ),
            )
            if prune_retention_days is not None and prune_retention_days > 0:
                cutoff_keep = utc_iso(run_dt - timedelta(days=int(prune_retention_days)))
                con.execute("DELETE FROM gfs025_upper_air_live WHERE run_utc < ?", (cutoff_keep,))

        return IngestRunReceipt(
            run_utc=run_iso,
            status="OK",
            steps_requested=steps_list,
            steps_ok=len(steps_list),
            rows_written=len(rows_to_write),
            total_bytes=total_bytes,
            idx_bytes=idx_bytes_total,
            grib_bytes=grib_bytes_total,
            elapsed_sec=round(time.monotonic() - t0, 3),
            rss_before_mb=round(rss_start, 2),
            rss_after_mb=round(rss_mb(), 2),
            gcs_msgs=gcs_msgs,
            aws_msgs=aws_msgs,
            failover_events=failover_events,
            published_at_utc=pub_iso,
            ingested_at_utc=ing_iso,
            detail="atomic_commit_ok",
        )
    finally:
        con.close()
        if own_pool is not None:
            own_pool.clear()


# =============================================================================
# Production Read-Only Strict-As-Of Upper-Air Profile Resolver + L0-L3 State Machine
# =============================================================================
def _sigmoid(x: float) -> float:
    xc = max(-20.0, min(20.0, float(x)))
    if xc >= 0.0:
        return 1.0 / (1.0 + math.exp(-xc))
    z = math.exp(xc)
    return z / (1.0 + z)


def compute_safe_agl_dtdz(t925_c: float, t850_c: float, t700_c: float, elev_m: float) -> float:
    """Exact homologous safe_AGL potential-temperature lapse rate dθ/dz [K/km] (zero underground 925 hPa)."""
    th925 = (float(t925_c) + 273.15) * ((1000.0 / 925.0) ** 0.2857)
    th850 = (float(t850_c) + 273.15) * ((1000.0 / 850.0) ** 0.2857)
    th700 = (float(t700_c) + 273.15) * ((1000.0 / 700.0) ** 0.2857)
    w925 = max(0.0, min(1.0, (650.0 - float(elev_m)) / 250.0))
    g_low = (th850 - th925) / 0.70
    g_mid = (th700 - th850) / 1.55
    return float(w925 * g_low + (1.0 - w925) * g_mid)


def compute_g_deep(
    blh_pk_m: float | None,
    dtdz_k_per_km: float | None,
    *,
    blh_mid_m: float = 950.0,
    blh_scale_m: float = 250.0,
    dtdz_mid: float = 4.5,
    dtdz_scale: float = 1.5,
) -> float:
    """Exact continuous deep-mixing gate g_deep(BLH_pk, dθ/dz) ∈ [0, 1] (0.5 neutral fallback)."""
    if blh_pk_m is None or dtdz_k_per_km is None:
        return NEUTRAL_G_DEEP
    if not (math.isfinite(float(blh_pk_m)) and math.isfinite(float(dtdz_k_per_km))):
        return NEUTRAL_G_DEEP
    g_blh = _sigmoid((float(blh_pk_m) - blh_mid_m) / max(blh_scale_m, 1.0))
    g_un = _sigmoid((dtdz_mid - float(dtdz_k_per_km)) / max(dtdz_scale, 0.1))
    return float(g_blh * g_un)


def compute_safe_neutral_xsc8_xsc10(blh_pk_m: float, low_obs: float = 0.0, rem: float = 1.0) -> tuple[float, float]:
    """Verify Arm 3A neutral-safe scale behavior: at blh_pk_m=700m, BOTH xsc[8]==0.0 and xsc[10]==0.0."""
    x8 = max(0.0, min(1.2, (700.0 - float(blh_pk_m)) / 550.0)) * max(0.0, min(1.0, float(rem)))
    x10 = max(0.0, min(1.0, (float(blh_pk_m) - 900.0) / 600.0)) * (1.0 - float(low_obs) ** 2) * max(0.0, min(1.0, float(rem)))
    return float(x8), float(x10)


@dataclass(frozen=True)
class UpperAirAsOfProfile:
    station_id: str
    local_date: str
    decision_utc: str
    cutoff_utc: str
    state: str
    blh_pk_m: float
    dtdz_k_per_km: float | None
    g_deep: float
    t925_c: float | None
    t850_c: float | None
    t700_c: float | None
    run_utc: str | None
    published_at_utc: str | None
    source_provider: str | None
    n_day_steps: int
    run_age_hours: float | None
    alert_level: str  # "OK" | "WARN_YELLOW" | "ALERT_ORANGE" | "ALERT_RED"
    detail: str


def query_asof_upper_air_profile(
    db_path: Path | None = None,
    *,
    station_id: str,
    local_date: str,
    decision_utc: str | datetime,
    settlement_timezone: str | None = None,
    elev_m: float | None = None,
    allowed_lead_hours: Sequence[int] | None = None,
    pre_event_local_cutoff_hour: int | None = 6,
    legacy_fallback: Mapping[str, float | None] | None = None,
) -> UpperAirAsOfProfile:
    """Strictly read-only as-of upper-air resolver implementing the full L0–L3 graceful degradation state machine.

    Causal invariant: NEVER reads any row with `published_at_utc > cutoff_utc`, where
      `cutoff_utc = min(decision_utc, local_date 06:00 local)`  (if `pre_event_local_cutoff_hour` is set)
      `cutoff_utc = decision_utc`                               (if `pre_event_local_cutoff_hour` is None)
    """
    target_db = default_live_db_path() if db_path is None else Path(db_path)
    st = str(station_id).upper()
    dec_dt = parse_utc(decision_utc)

    if settlement_timezone is None:
        from . import seb_bayes_p1 as seb_p1  # lazy import

        meta = seb_p1._load_station_meta()
        settlement_timezone = str((meta.get(st) or {}).get("settlement_timezone") or "UTC")
    tz = ZoneInfo(settlement_timezone)

    if elev_m is None:
        from . import seb_bayes_p1 as seb_p1  # lazy import

        elev_map = seb_p1._load_station_elevations()
        elev_m = float(elev_map.get(st, 50.0))

    d_loc = datetime.strptime(str(local_date), "%Y-%m-%d")
    day_start_loc = datetime(d_loc.year, d_loc.month, d_loc.day, 0, 0, tzinfo=tz)
    day_end_loc = day_start_loc + timedelta(hours=24)
    if pre_event_local_cutoff_hour is not None:
        local_cut = datetime(
            d_loc.year, d_loc.month, d_loc.day, int(pre_event_local_cutoff_hour), 0, tzinfo=tz
        ).astimezone(timezone.utc)
        cutoff_dt = min(dec_dt, local_cut)
    else:
        cutoff_dt = dec_dt
    cutoff_iso = utc_iso(cutoff_dt)

    best_by_vutc: dict[str, tuple[str, str, str, float, float, float, float, float]] = {}
    if target_db.is_file():
        try:
            con = sqlite3.connect(f"file:{target_db}?mode=ro", uri=True, timeout=5.0)
            try:
                con.execute("PRAGMA query_only=ON")
                v_min_iso = utc_iso(day_start_loc.astimezone(timezone.utc))
                v_max_iso = utc_iso(day_end_loc.astimezone(timezone.utc))
                sql = (
                    "SELECT run_utc, valid_utc, lead_h, published_at_utc, source_provider, "
                    "t925_c, t850_c, t700_c, blh_m "
                    "FROM gfs025_upper_air_live "
                    "WHERE station_id=? AND valid_utc >= ? AND valid_utc < ? AND published_at_utc <= ?"
                )
                params: list[Any] = [st, v_min_iso, v_max_iso, cutoff_iso]
                if allowed_lead_hours is not None:
                    phs = ",".join("?" for _ in allowed_lead_hours)
                    sql += f" AND lead_h IN ({phs})"
                    params.extend(int(h) for h in allowed_lead_hours)
                for run_u, valid_u, _lh_f, pub_u, prov, t925, t850, t700, blh in con.execute(sql, params).fetchall():
                    if parse_utc(pub_u) > cutoff_dt:
                        continue
                    if any(v is None or not math.isfinite(float(v)) for v in (t925, t850, t700, blh)):
                        continue
                    dt_v_loc = parse_utc(valid_u).astimezone(tz)
                    if dt_v_loc.strftime("%Y-%m-%d") != str(local_date):
                        continue
                    lh = dt_v_loc.hour + dt_v_loc.minute / 60.0
                    prev = best_by_vutc.get(str(valid_u))
                    if prev is None or str(run_u) > prev[0]:
                        best_by_vutc[str(valid_u)] = (
                            str(run_u), str(pub_u), str(prov), lh,
                            float(t925), float(t850), float(t700), max(0.0, float(blh)),
                        )
            finally:
                con.close()
        except sqlite3.Error:
            best_by_vutc.clear()

    if best_by_vutc:
        rows = sorted(best_by_vutc.values(), key=lambda r: r[3])
        day_rows = [r for r in rows if 9.0 <= r[3] <= 18.5] or rows
        pk = max(day_rows, key=lambda r: r[7])
        run_u, pub_u, prov, _lh, t925, t850, t700, blh_pk = pk
        dtdz = compute_safe_agl_dtdz(t925, t850, t700, elev_m)
        g_deep = compute_g_deep(blh_pk, dtdz)
        age_h = round((cutoff_dt - parse_utc(run_u)).total_seconds() / 3600.0, 2)
        if age_h <= STALE_PRIOR_RUN_HOURS:
            state = STATE_L0_NATIVE_OK
            alert = "OK"
            detail = "native_gfs025_fresh"
        else:
            state = STATE_L1_NATIVE_PRIOR_RUN
            alert = "WARN_YELLOW" if age_h <= 30.0 else "ALERT_RED"
            detail = f"native_gfs025_prior_run_age_{age_h}h"
        return UpperAirAsOfProfile(
            station_id=st,
            local_date=str(local_date),
            decision_utc=utc_iso(dec_dt),
            cutoff_utc=cutoff_iso,
            state=state,
            blh_pk_m=round(blh_pk, 2),
            dtdz_k_per_km=round(dtdz, 4),
            g_deep=round(g_deep, 6),
            t925_c=round(t925, 3),
            t850_c=round(t850, 3),
            t700_c=round(t700, 3),
            run_utc=run_u,
            published_at_utc=pub_u,
            source_provider=prov,
            n_day_steps=len(day_rows),
            run_age_hours=age_h,
            alert_level=alert,
            detail=detail,
        )

    if legacy_fallback is not None:
        lb = legacy_fallback.get("blh_pk_m")
        lt925 = legacy_fallback.get("t925_c")
        lt850 = legacy_fallback.get("t850_c")
        lt700 = legacy_fallback.get("t700_c")
        if (
            lb is not None and math.isfinite(float(lb)) and abs(float(lb) - 700.0) > 1e-3 and float(lb) > 0.0
            and lt925 is not None and lt850 is not None and lt700 is not None
            and all(math.isfinite(float(x)) for x in (lt925, lt850, lt700))
        ):
            dtdz_l = compute_safe_agl_dtdz(float(lt925), float(lt850), float(lt700), elev_m)
            g_deep_l = compute_g_deep(float(lb), dtdz_l)
            return UpperAirAsOfProfile(
                station_id=st,
                local_date=str(local_date),
                decision_utc=utc_iso(dec_dt),
                cutoff_utc=cutoff_iso,
                state=STATE_L2_FALLBACK_LEGACY_UA,
                blh_pk_m=round(float(lb), 2),
                dtdz_k_per_km=round(dtdz_l, 4),
                g_deep=round(g_deep_l, 6),
                t925_c=round(float(lt925), 3),
                t850_c=round(float(lt850), 3),
                t700_c=round(float(lt700), 3),
                run_utc=None,
                published_at_utc=None,
                source_provider="LEGACY_FORWARD_UPPER_AIR",
                n_day_steps=0,
                run_age_hours=None,
                alert_level="ALERT_ORANGE",
                detail="fallback_legacy_non_dead_blh",
            )

    return UpperAirAsOfProfile(
        station_id=st,
        local_date=str(local_date),
        decision_utc=utc_iso(dec_dt),
        cutoff_utc=cutoff_iso,
        state=STATE_L3_NEUTRAL_DEGRADED,
        blh_pk_m=NEUTRAL_BLH_M,
        dtdz_k_per_km=None,
        g_deep=NEUTRAL_G_DEEP,
        t925_c=None,
        t850_c=None,
        t700_c=None,
        run_utc=None,
        published_at_utc=None,
        source_provider=None,
        n_day_steps=0,
        run_age_hours=None,
        alert_level="ALERT_RED",
        detail="no_causal_gfs_or_valid_legacy_neutral_safe_fallback",
    )


def find_latest_available_cycle(
    getter: HttpGetFn,
    *,
    probe_step: int = 48,
    now_utc: datetime | None = None,
    cycles: tuple[int, ...] = (0, 6, 12, 18),
    lookback_cycles: int = 12,
) -> tuple[datetime, str]:
    """Find the most recent NOAA GFS 0.25° cycle whose `probe_step` .idx is live on GCS or AWS."""
    ref = (now_utc or utc_now()).astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    cand = ref
    checked = 0
    while checked < lookback_cycles:
        if cand.hour in cycles:
            p_urls = gfs_step_urls(cand, probe_step)
            idx_urls = tuple((p, u + ".idx") for p, u in p_urls)
            try:
                raw, used_prov, _, _ = fetch_bytes_with_failover(
                    getter, idx_urls, cap_bytes=MAX_INDEX_BYTES, attempts=1, backoff_s=0.0
                )
                if raw is not None and len(parse_gfs_idx_core_spans(raw.decode("utf-8", "replace"))) == 4:
                    return cand, used_prov
            except Exception:
                pass
            checked += 1
        cand -= timedelta(hours=1)
    raise RuntimeError("no_live_gfs_cycle_available_in_lookback")


def refresh_latest_gfs025_sidecar(
    db_path: Path | None = None,
    *,
    cycles_back: int = 2,
    steps: Sequence[int] = DEFAULT_LIVE_STEPS,
    workers: int = 8,
    historical_asof_mode: bool = False,
    getter: HttpGetFn | None = None,
) -> dict[str, Any]:
    """Non-SSOT periodic refresher suitable for background daemon executor or standalone CLI.

    Idempotently fetches any missing cycle among the latest `cycles_back` available 6-hourly GFS
    cycles (00Z/06Z/12Z/18Z) directly into the independent WAL sidecar. Never writes SSOT, never
    leaves GRIB files on disk, and returns a compact status dict.
    """
    t0 = time.monotonic()
    target_db = default_live_db_path() if db_path is None else Path(db_path)
    own_pool = None
    if getter is None:
        own_pool = build_http_pool(maxsize=max(12, workers + 4))
        getter = make_urllib3_getter(own_pool)
    try:
        latest_run, probe_prov = find_latest_available_cycle(
            getter, probe_step=max(int(s) for s in steps), cycles=(0, 6, 12, 18), lookback_cycles=16
        )
        run_list = [latest_run - timedelta(hours=6 * k) for k in range(max(1, int(cycles_back)))]
        run_list.reverse()  # oldest -> newest for clean monotonic commit order
        receipts = []
        for r_dt in run_list:
            rec = ingest_gfs_run_incremental(
                target_db,
                r_dt,
                steps=steps,
                getter=getter,
                workers=workers,
                historical_asof_mode=historical_asof_mode,
            )
            receipts.append(asdict(rec))
        return {
            "state": "ok",
            "db_path": str(target_db),
            "latest_cycle_utc": utc_iso(latest_run),
            "probe_provider": probe_prov,
            "cycles_checked": len(receipts),
            "total_rows_written": sum(int(r["rows_written"]) for r in receipts),
            "total_bytes": sum(int(r["total_bytes"]) for r in receipts),
            "elapsed_sec": round(time.monotonic() - t0, 3),
            "receipts": receipts,
        }
    except Exception as exc:  # noqa: BLE001 -- never crash background executor
        return {
            "state": "failed",
            "db_path": str(target_db),
            "reason": f"{type(exc).__name__}:{exc}"[:200],
            "elapsed_sec": round(time.monotonic() - t0, 3),
        }
    finally:
        if own_pool is not None:
            own_pool.clear()
