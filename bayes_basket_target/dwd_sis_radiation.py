"""Measured surface shortwave for Europe/Middle East/Africa (14 stations) and
eastern South America (2 stations: SAEZ, SBGR) from DWD Open Data.

Official native upstream on ``https://opendata.dwd.de/weather/satellite/radiation/sis/``
(no account, no API key, no quota, direct connection):

- **EAv4** (``SISin{YYYYMMDDHHMM}EAv4.nc.bz2``, 0.025 deg ~2.5 km, every 10 min,
  ``lat [-38, +65]``, ``lon [-20, +60]``, ~7.7 MB compressed):
  Official upstream of Open-Meteo ``dwd_sis_europe_africa_v4``.
  Preceding-hour mean ``[HH:00Z, (HH+1):00Z]`` equals the arithmetic mean of the
  6 instantaneous frames ``[HH:00, HH:10, HH:20, HH:30, HH:40, HH:50]``
  (verified 2026-12-06 across all 14 stations: MAE 0.91 W/m2 vs Open-Meteo).
  Each frame is downloaded once, decoded for all 14 stations simultaneously, and
  retained in the runtime frame cache (also powering 10-min sub-hourly board
  readings with zero extra bandwidth).

- **FDv3** (``SISin{YYYYMMDDHHMM}FDv3.nc``, 0.05 deg ~5 km, every 15 min,
  ``lat [-65, +65]``, ``lon [-65, +65]``, 26 MB uncompressed NetCDF3 Classic):
  Covers eastern South America (``SAEZ``, ``SBGR``). Read via HTTP Range
  requests (~24 KiB header + 2 bytes per station pixel), avoiding full-file
  downloads. Preceding-hour mean ``[HH:00Z, (HH+1):00Z]`` equals the arithmetic
  mean of the 4 frames ``[HH:00, HH:15, HH:30, HH:45]``.

Commits immutable ``official_native`` hourly facts to ``PhysicalSourceStore`` on
dedicated background threads (never blocks callers, never writes SSOT).
"""

from __future__ import annotations

import bz2
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import itertools
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import struct
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import numpy as np

from .resource_bounds import assert_process_memory_budget
from .station_registry import station_coordinates

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "https://opendata.dwd.de/weather/satellite/radiation/sis"

NATIVE_EA_PRODUCT = "dwd_sis_ea_v4"
NATIVE_EA_SOURCE_ID = "DWD_OPENDATA_SIS_EA_V4"
NATIVE_EA_DECODER_VERSION = "dwd_sis_ea_v4_10min_mean_v1"
EA_LABEL = "DWD SIS 欧洲/非洲（原生 10min）"
EA_VIA = "DWD Open Data 官方原生，整点后约 15–25 分钟"

NATIVE_FD_PRODUCT = "dwd_sis_fd_v3"
NATIVE_FD_SOURCE_ID = "DWD_OPENDATA_SIS_FD_V3"
NATIVE_FD_DECODER_VERSION = "dwd_sis_fd_v3_15min_mean_v1"
FD_LABEL = "DWD SIS 全圆盘（原生 15min）"
FD_VIA = "DWD Open Data 官方原生，整点后约 10–20 分钟"

EA_STATIONS: tuple[str, ...] = (
    "EDDM", "EFHK", "EGLC", "EHAM", "EPWA", "FACT", "LEMD",
    "LFPB", "LIMC", "LLBG", "LTAC", "LTFM", "OEJN", "UUWW",
)
FD_STATIONS: tuple[str, ...] = ("SAEZ", "SBGR")

PRODUCT_SPECS: dict[str, dict[str, Any]] = {
    NATIVE_EA_PRODUCT: {
        "source_id": NATIVE_EA_SOURCE_ID,
        "decoder_version": NATIVE_EA_DECODER_VERSION,
        "stations": EA_STATIONS,
        "step_minutes": 10,
        "frame_minutes": (0, 10, 20, 30, 40, 50),
        "min_valid_frames": 4,
        "publish_after_frame": timedelta(minutes=19),
        "publish_after_hour_start": timedelta(minutes=69),
        "grid_id": "DWD_OPENDATA_SIS_EA_V4_0P025DEG",
        "spatial_operator": "nearest_0p025deg_grid_cell",
        "sampling_definition": "hourly_mean_of_10min_instantaneous_sis_00_to_50",
    },
    NATIVE_FD_PRODUCT: {
        "source_id": NATIVE_FD_SOURCE_ID,
        "decoder_version": NATIVE_FD_DECODER_VERSION,
        "stations": FD_STATIONS,
        "step_minutes": 15,
        "frame_minutes": (0, 15, 30, 45),
        "min_valid_frames": 3,
        "publish_after_frame": timedelta(minutes=19),
        "publish_after_hour_start": timedelta(minutes=64),
        "grid_id": "DWD_OPENDATA_SIS_FD_V3_0P05DEG",
        "spatial_operator": "nearest_0p05deg_grid_cell",
        "sampling_definition": "hourly_mean_of_15min_instantaneous_sis_00_to_45",
    },
}

CACHE_PATH = ROOT / "data" / "runtime" / "dwd_sis_radiation_v1.json"
CACHE_SCHEMA = "dwd_sis_radiation_v1"
KEEP_HOURS = 96
MAX_EA_BZ2_BYTES = 32 * 1024 * 1024
MAX_EA_NC_BYTES = 128 * 1024 * 1024
FD_HEADER_RANGE_BYTES = 32 * 1024
MIN_FREE_BYTES = 2 * 1024 ** 3
MAX_RSS_BYTES = 1024 ** 3
RESIDENT_MAX_RSS_BYTES = 4 * 1024 ** 3
CONNECT_TIMEOUT_SECONDS = 10.0
REQUEST_TIMEOUT_SECONDS = 45.0
MAX_DOWNLOAD_WALL_SECONDS = 120.0
PROXY_STICKY_SECONDS = 1800.0
EA_FRAME_CONCURRENCY = 3
MISS_RETRY_SECONDS = 25.0
LATEST_CHECK_SECONDS = 45.0
LISTING_TTL_SECONDS = 45.0
TERRAIN_PATH = ROOT / "data" / "runtime" / "listing_forecast_f_terrain_v1.json"
_STATION_ELEV_CACHE: dict[str, float] | None = None
_PREFER_PROXY_UNTIL: float = 0.0

_EA_FILE_RE = re.compile(r'SISin(\d{12})EAv4\.nc\.bz2')
_FD_FILE_RE = re.compile(r'SISin(\d{12})FDv3\.nc(?=")')

_LOCK = threading.Lock()
_LOCAL = threading.local()
_STATE: dict[str, Any] | None = None
_STATE_MTIME_NS: int | None = None
_PENDING_HOURS: set[tuple[str, str]] = set()
_PENDING_SCANS: set[tuple[str, str]] = set()
_MISSES: dict[tuple[str, str], float] = {}
_SEQ = itertools.count()
_QUEUE_EA: "queue.PriorityQueue[tuple[int, float, int, str, Any]]" = queue.PriorityQueue()
_QUEUE_FD: "queue.PriorityQueue[tuple[int, float, int, str, Any]]" = queue.PriorityQueue()
_WORKER_EA: threading.Thread | None = None
_WORKER_FD: threading.Thread | None = None
_LISTING_CACHE: dict[str, tuple[float, list[str]]] = {}
_STATUS: dict[str, Any] = {}
_LATEST_CHECKED: dict[str, float] = {}


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _hour_key(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:00Z")


def _scan_key(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%MZ")


def _stamp_from_dt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%d%H%M")


def _dt_from_stamp(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)


def _solar_elevation_deg(lat: float, lon: float, when_utc: datetime) -> float:
    """Fast solar elevation angle in degrees (sufficient for day/night screening)."""
    doy = when_utc.timetuple().tm_yday
    hour_utc = when_utc.hour + when_utc.minute / 60.0 + when_utc.second / 3600.0
    gamma = 2.0 * math.pi / 365.0 * (doy - 1 + (hour_utc - 12.0) / 24.0)
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma)
        + 0.000907 * math.sin(2 * gamma)
        - 0.002697 * math.cos(3 * gamma)
        + 0.00148 * math.sin(3 * gamma)
    )
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma)
        - 0.040849 * math.sin(2 * gamma)
    )
    tst = (hour_utc * 60.0 + eqtime + 4.0 * lon) % 1440.0
    ha = math.radians(tst / 4.0 - 180.0)
    lat_r = math.radians(lat)
    sin_el = max(-1.0, min(1.0, math.sin(lat_r) * math.sin(decl) + math.cos(lat_r) * math.cos(decl) * math.cos(ha)))
    return math.degrees(math.asin(sin_el))


def _station_elevation_m(station_id: str) -> float:
    """Cached station elevation (m MSL) from runtime terrain registry; 0.0 if absent."""
    global _STATION_ELEV_CACHE
    if _STATION_ELEV_CACHE is None:
        elevs: dict[str, float] = {}
        try:
            if TERRAIN_PATH.is_file():
                doc = json.loads(TERRAIN_PATH.read_text(encoding="utf-8"))
                for sys_map in (doc.get("systems") or {}).values():
                    if not isinstance(sys_map, dict):
                        continue
                    for st_id, rec in sys_map.items():
                        if isinstance(rec, dict) and rec.get("station_elevation_m") is not None:
                            elevs[str(st_id).upper()] = max(0.0, float(rec["station_elevation_m"]))
        except (OSError, ValueError, TypeError):
            elevs = {}
        _STATION_ELEV_CACHE = elevs
    return float(_STATION_ELEV_CACHE.get(str(station_id).upper(), 0.0))


def _clear_sky_ghi_ineichen_at(lat: float, lon: float, when_utc: datetime, elevation_m: float = 0.0) -> float:
    el_deg = _solar_elevation_deg(lat, lon, when_utc)
    if el_deg <= 0.0:
        return 0.0
    cos_sza = math.sin(math.radians(el_deg))
    if cos_sza <= 0.02:
        return 0.0
    doy = when_utc.timetuple().tm_yday
    hour_utc = when_utc.hour + when_utc.minute / 60.0 + when_utc.second / 3600.0
    gamma = 2.0 * math.pi / 365.0 * (doy - 1 + (hour_utc - 12.0) / 24.0)
    e0 = (
        1.000110 + 0.034221 * math.cos(gamma) + 0.001280 * math.sin(gamma)
        + 0.000719 * math.cos(2 * gamma) + 0.000077 * math.sin(2 * gamma)
    )
    sza_deg = 90.0 - el_deg
    am = 1.0 / (cos_sza + 0.50572 * max(0.1, 96.07995 - sza_deg) ** -1.6364)
    h_m = max(0.0, float(elevation_m))
    if h_m == 0.0:
        ghi = 0.868 * (1361.0 * e0) * cos_sza * math.exp(-0.0387 * am * 3.2) * math.exp(0.01 * am ** 1.8)
    else:
        fh1 = math.exp(-h_m / 8000.0)
        fh2 = math.exp(-h_m / 1250.0)
        cg1 = 5.09e-5 * h_m + 0.868
        cg2 = 3.92e-5 * h_m + 0.0387
        ghi = (
            cg1 * (1361.0 * e0) * cos_sza
            * math.exp(-cg2 * am * (fh1 + fh2 * 2.2))
            * math.exp(0.01 * am ** 1.8)
        )
    return max(0.0, ghi)


def _is_hour_pure_night(stations: tuple[str, ...], hour_start_utc: datetime, frame_minutes: tuple[int, ...]) -> bool:
    """True only when every station is strictly below horizon across all frames of the hour."""
    for sid in stations:
        c = station_coordinates(sid)
        lat, lon = float(c["latitude"]), float(c["longitude"])
        for m in frame_minutes:
            if _solar_elevation_deg(lat, lon, hour_start_utc + timedelta(minutes=m)) > -0.5:
                return False
    return True


def _client(route: str):
    import certifi  # noqa: PLC0415
    import httpx  # noqa: PLC0415

    key = "dwd_sis_client_" + route
    client = getattr(_LOCAL, key, None)
    if client is None:
        client = httpx.Client(
            verify=certifi.where(),
            trust_env=(route == "proxy"),
            timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
            headers={"User-Agent": "weather-dwd-sis-native/1"},
            follow_redirects=False,
        )
        setattr(_LOCAL, key, client)
    return client


def _http_get(url: str, headers: dict[str, str] | None = None, *, max_bytes: int = MAX_EA_BZ2_BYTES) -> tuple[bytes, dict[str, str]]:
    """Direct-first GET to opendata.dwd.de with sticky proxy failover and byte cap."""
    global _PREFER_PROXY_UNTIL
    last_exc: Exception | None = None
    prefer_proxy = time.monotonic() < _PREFER_PROXY_UNTIL
    routes = ("proxy", "direct") if prefer_proxy else ("direct", "proxy", "direct")
    direct_failed = False
    for attempt, route in enumerate(routes):
        try:
            with _client(route).stream("GET", url, headers=headers or {}) as resp:
                if resp.status_code == 404:
                    raise FileNotFoundError(f"dwd_sis_not_found:{url}")
                if resp.status_code not in (200, 206):
                    raise IOError(f"dwd_sis_http_{resp.status_code}")
                cl = resp.headers.get("content-length")
                if cl is not None and int(cl) > max_bytes:
                    raise IOError(f"dwd_sis_byte_cap:{cl}")
                buf = bytearray()
                wall_started = time.monotonic()
                for chunk in resp.iter_bytes(65536):
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise IOError("dwd_sis_stream_byte_cap")
                    if time.monotonic() - wall_started > MAX_DOWNLOAD_WALL_SECONDS:
                        raise IOError("dwd_sis_stream_wall_timeout")
                if route == "proxy" and direct_failed:
                    _PREFER_PROXY_UNTIL = time.monotonic() + PROXY_STICKY_SECONDS
                elif route == "direct" and not prefer_proxy:
                    _PREFER_PROXY_UNTIL = 0.0
                return bytes(buf), {k.lower(): v for k, v in resp.headers.items()}
        except FileNotFoundError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if route == "direct":
                direct_failed = True
            client = getattr(_LOCAL, "dwd_sis_client_" + route, None)
            if client is not None:
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass
                setattr(_LOCAL, "dwd_sis_client_" + route, None)
        time.sleep(0.5 * (attempt + 1))
    raise IOError(f"dwd_sis_fetch_failed:{last_exc!r}"[:200])


def _ea_frame_url(stamp: str) -> str:
    return f"{BASE_URL}/SISin{stamp}EAv4.nc.bz2"


def _fd_frame_url(stamp: str) -> str:
    return f"{BASE_URL}/SISin{stamp}FDv3.nc"


def decode_ea_v4_nc_bytes(
    nc_bytes: bytes,
    stations: tuple[str, ...] = EA_STATIONS,
    *,
    scan_utc: datetime | None = None,
) -> tuple[dict[str, float | None], dict[str, dict[str, Any]]]:
    """Decode an uncompressed DWD SIS EAv4 NetCDF3 file for the requested stations."""
    from scipy.io import netcdf_file  # noqa: PLC0415

    if len(nc_bytes) > MAX_EA_NC_BYTES:
        raise ValueError("dwd_sis_ea_nc_byte_cap")
    f = netcdf_file(io.BytesIO(nc_bytes), "r", mmap=False)
    try:
        lat = np.asarray(f.variables["lat"].data, dtype=float)
        lon = np.asarray(f.variables["lon"].data, dtype=float)
        sis_var = f.variables["SIS"]
        vattrs = dict(sis_var._attributes)
        scale = float(vattrs.get("scale_factor", 1.0))
        offset = float(vattrs.get("add_offset", 0.0))
        fill = vattrs.get("_FillValue", -1)
        data = np.asarray(sis_var.data)
        arr2d = data[0] if data.ndim == 3 else data
        nlat, nlon = arr2d.shape
        values: dict[str, float | None] = {}
        grid_meta: dict[str, dict[str, Any]] = {}
        for sid in stations:
            c = station_coordinates(sid)
            slat, slon = float(c["latitude"]), float(c["longitude"])
            if not (float(lat.min()) <= slat <= float(lat.max()) and float(lon.min()) <= slon <= float(lon.max())):
                values[sid] = None
                continue
            i = int(np.argmin(np.abs(lat - slat)))
            j = int(np.argmin(np.abs(lon - slon)))
            raw_val = arr2d[i, j]
            if (fill is not None and raw_val == fill) or float(raw_val) < 0.0:
                i0, i1 = max(0, i - 1), min(nlat, i + 2)
                j0, j1 = max(0, j - 1), min(nlon, j + 2)
                patch = arr2d[i0:i1, j0:j1]
                valid_px = patch[(patch != fill) & (patch >= 0)] if fill is not None else patch[patch >= 0]
                if valid_px.size > 0:
                    v = float(np.mean(valid_px)) * scale + offset
                    val = None if (not math.isfinite(v) or v < 0.0 or v > 2000.0) else round(v, 2)
                else:
                    val = None
            else:
                v = float(raw_val) * scale + offset
                val = None if (not math.isfinite(v) or v < 0.0 or v > 2000.0) else round(v, 2)
            values[sid] = val
            grid_meta[sid] = {
                "latitude": slat,
                "longitude": slon,
                "grid_row": i,
                "grid_column": j,
                "grid_lat": round(float(lat[i]), 4),
                "grid_lon": round(float(lon[j]), 4),
            }
        if scan_utc is not None:
            try:
                from .sat_kt_ring_extractor import extract_kt_ring_regular_latlon  # noqa: PLC0415
                from .sat_kt_ring_store import record_kt_ring_batch_safe  # noqa: PLC0415

                fills = () if fill is None else (float(fill),)
                ring_rows: list[dict[str, Any]] = []
                for sid, gm in grid_meta.items():
                    ext = extract_kt_ring_regular_latlon(
                        arr2d,
                        lat,
                        lon,
                        station_lat=float(gm["latitude"]),
                        station_lon=float(gm["longitude"]),
                        dt_utc=scan_utc,
                        scale=scale,
                        offset=offset,
                        fill_values=fills,
                        elev_m=_station_elevation_m(sid),
                        half_box=1,
                    )
                    if ext["n_valid_cells"] > 0 or ext["kt_0"] is not None:
                        ring_rows.append({
                            "station_id": sid,
                            "scan_utc": scan_utc,
                            "source_id": NATIVE_EA_SOURCE_ID,
                            "kt_0": ext["kt_0"],
                            "valid_mask_u16": ext["valid_mask_u16"],
                            "packed_bytes": ext["packed_bytes"],
                        })
                if ring_rows:
                    record_kt_ring_batch_safe(ring_rows)
            except Exception:  # noqa: BLE001 -- passive kt_ring MUST NEVER affect live SWR decode
                pass
        return values, grid_meta
    finally:
        f.close()


def _parse_nc3_header(buf: bytes) -> tuple[list[tuple[str, int]], dict[str, dict[str, Any]]]:
    """Parse a NetCDF3 Classic (CDF\\x01) header to locate variable offsets and shapes."""
    if len(buf) < 16 or buf[:4] != b"CDF\x01":
        raise ValueError("dwd_sis_invalid_nc3_magic")
    pos = 8  # skip magic (4) + numrecs (4)

    def read_str() -> str:
        nonlocal pos
        (n,) = struct.unpack(">I", buf[pos:pos + 4])
        pos += 4
        s = buf[pos:pos + n].decode("utf-8")
        pos += (n + 3) & ~3
        return s

    def skip_attrs() -> None:
        nonlocal pos
        (tag,) = struct.unpack(">I", buf[pos:pos + 4])
        pos += 4
        if tag == 0:
            pos += 4
            return
        if tag != 12:
            raise ValueError(f"dwd_sis_unexpected_attr_tag:{tag}")
        (nelems,) = struct.unpack(">I", buf[pos:pos + 4])
        pos += 4
        for _ in range(nelems):
            read_str()
            nc_type, nvals = struct.unpack(">II", buf[pos:pos + 8])
            pos += 8
            sz = {1: 1, 2: 1, 3: 2, 4: 4, 5: 4, 6: 8}[nc_type] * nvals
            pos += (sz + 3) & ~3

    (tag,) = struct.unpack(">I", buf[pos:pos + 4])
    pos += 4
    dims: list[tuple[str, int]] = []
    if tag == 10:
        (n,) = struct.unpack(">I", buf[pos:pos + 4])
        pos += 4
        for _ in range(n):
            name = read_str()
            (length,) = struct.unpack(">I", buf[pos:pos + 4])
            pos += 4
            dims.append((name, length))
    else:
        pos += 4
    skip_attrs()
    (tag,) = struct.unpack(">I", buf[pos:pos + 4])
    pos += 4
    vars_info: dict[str, dict[str, Any]] = {}
    if tag == 11:
        (n,) = struct.unpack(">I", buf[pos:pos + 4])
        pos += 4
        for _ in range(n):
            vname = read_str()
            (ndims,) = struct.unpack(">I", buf[pos:pos + 4])
            pos += 4
            dimids = struct.unpack(f">{ndims}I", buf[pos:pos + 4 * ndims])
            pos += 4 * ndims
            skip_attrs()
            nc_type, vsize, begin = struct.unpack(">III", buf[pos:pos + 12])
            pos += 12
            vars_info[vname] = {
                "dims": [dims[d] for d in dimids],
                "type": nc_type,
                "vsize": vsize,
                "begin": begin,
            }
    return dims, vars_info


def _rss_limit_bytes() -> int:
    return RESIDENT_MAX_RSS_BYTES if os.environ.get("PM_TARGET_PRODUCTION_WRITER") == "1" else MAX_RSS_BYTES


def fetch_ea_frame(
    stamp: str,
    *,
    stations: tuple[str, ...] = EA_STATIONS,
    fetcher: Callable[..., tuple[bytes, dict[str, str]]] = _http_get,
) -> dict[str, Any]:
    """Download and decode one 10-minute EAv4 frame for all EA stations."""
    assert_process_memory_budget(projected_bytes=96 * 1024 ** 2, limit=_rss_limit_bytes())
    url = _ea_frame_url(stamp)
    started = _utc_iso(datetime.now(timezone.utc))
    raw_bz2, headers = fetcher(url, max_bytes=MAX_EA_BZ2_BYTES)
    completed = _utc_iso(datetime.now(timezone.utc))
    raw_sha = hashlib.sha256(raw_bz2).hexdigest()
    chunks = []
    total = 0
    with bz2.BZ2File(io.BytesIO(raw_bz2), "rb") as bf:
        while True:
            part = bf.read(8 * 1024 * 1024)
            if not part:
                break
            total += len(part)
            if total > MAX_EA_NC_BYTES:
                raise IOError("dwd_sis_ea_decompressed_cap")
            chunks.append(part)
    nc_bytes = b"".join(chunks)
    values, grid_meta = decode_ea_v4_nc_bytes(nc_bytes, stations=stations, scan_utc=_dt_from_stamp(stamp))
    return {
        "stamp": stamp,
        "scan_utc": _scan_key(_dt_from_stamp(stamp)),
        "url": url,
        "raw_bytes": len(raw_bz2),
        "raw_sha256": raw_sha,
        "last_modified": headers.get("last-modified"),
        "request_started_at_utc": started,
        "response_completed_at_utc": completed,
        "values": values,
        "grid_meta": grid_meta,
    }


def fetch_fd_frame(
    stamp: str,
    *,
    stations: tuple[str, ...] = FD_STATIONS,
    fetcher: Callable[..., tuple[bytes, dict[str, str]]] = _http_get,
) -> dict[str, Any]:
    """Range-read one 15-minute FDv3 NetCDF3 frame for FD stations (~25 KiB total)."""
    assert_process_memory_budget(projected_bytes=16 * 1024 ** 2, limit=_rss_limit_bytes())
    url = _fd_frame_url(stamp)
    started = _utc_iso(datetime.now(timezone.utc))
    hdr, headers = fetcher(url, headers={"Range": f"bytes=0-{FD_HEADER_RANGE_BYTES - 1}"}, max_bytes=FD_HEADER_RANGE_BYTES)
    _, vars_info = _parse_nc3_header(hdr)
    lat_info = vars_info["lat"]
    lon_info = vars_info["lon"]
    sis_info = vars_info["SIS"]
    if sis_info["type"] != 3:
        raise ValueError(f"dwd_sis_fd_unexpected_type:{sis_info['type']}")
    nlat = lat_info["dims"][0][1]
    nlon = lon_info["dims"][0][1]
    lat_end = lat_info["begin"] + 4 * nlat
    lon_end = lon_info["begin"] + 4 * nlon
    if max(lat_end, lon_end) > len(hdr):
        hdr, headers = fetcher(url, headers={"Range": f"bytes=0-{max(lat_end, lon_end) - 1}"}, max_bytes=256 * 1024)
    lat = np.frombuffer(hdr, dtype=">f4", count=nlat, offset=lat_info["begin"]).astype(float)
    lon = np.frombuffer(hdr, dtype=">f4", count=nlon, offset=lon_info["begin"]).astype(float)
    sis_begin = int(sis_info["begin"])

    values: dict[str, float | None] = {}
    grid_meta: dict[str, dict[str, Any]] = {}
    h = hashlib.sha256(hdr[:min(len(hdr), 4096)])
    total_bytes = len(hdr)
    for sid in stations:
        c = station_coordinates(sid)
        slat, slon = float(c["latitude"]), float(c["longitude"])
        if not (float(lat.min()) <= slat <= float(lat.max()) and float(lon.min()) <= slon <= float(lon.max())):
            values[sid] = None
            continue
        i = int(np.argmin(np.abs(lat - slat)))
        j = int(np.argmin(np.abs(lon - slon)))
        byte_off = sis_begin + (i * nlon + j) * 2
        px, _ = fetcher(url, headers={"Range": f"bytes={byte_off}-{byte_off + 1}"}, max_bytes=64)
        if len(px) != 2:
            raise IOError("dwd_sis_fd_short_pixel_read")
        total_bytes += len(px)
        h.update(px)
        (raw_val,) = struct.unpack(">h", px)
        if raw_val < 0 or raw_val > 2000:
            values[sid] = None
        else:
            values[sid] = round(float(raw_val), 2)
        grid_meta[sid] = {
            "latitude": slat,
            "longitude": slon,
            "grid_row": i,
            "grid_column": j,
            "grid_lat": round(float(lat[i]), 4),
            "grid_lon": round(float(lon[j]), 4),
        }
    try:
        from .sat_kt_ring_extractor import extract_kt_ring_regular_latlon  # noqa: PLC0415
        from .sat_kt_ring_store import record_kt_ring_batch_safe  # noqa: PLC0415

        scan_dt = _dt_from_stamp(stamp)
        fd_ring_rows: list[dict[str, Any]] = []
        pad_r = 18
        pad_c = 22
        for sid, gm in grid_meta.items():
            if _solar_elevation_deg(float(gm["latitude"]), float(gm["longitude"]), scan_dt) <= 5.0:
                continue
            ri, ci = int(gm["grid_row"]), int(gm["grid_column"])
            r0, r1 = max(0, ri - pad_r), min(nlat, ri + pad_r + 1)
            c0, c1 = max(0, ci - pad_c), min(nlon, ci + pad_c + 1)
            band_start = sis_begin + (r0 * nlon) * 2
            band_len = (r1 - r0) * nlon * 2
            if band_len <= 512 * 1024:
                band_bytes, _ = fetcher(
                    url,
                    headers={"Range": f"bytes={band_start}-{band_start + band_len - 1}"},
                    max_bytes=512 * 1024,
                )
                if len(band_bytes) == band_len:
                    band_2d = np.frombuffer(band_bytes, dtype=">i2").reshape(r1 - r0, nlon)[:, c0:c1]
                    ext = extract_kt_ring_regular_latlon(
                        band_2d,
                        lat[r0:r1],
                        lon[c0:c1],
                        station_lat=float(gm["latitude"]),
                        station_lon=float(gm["longitude"]),
                        dt_utc=scan_dt,
                        scale=1.0,
                        offset=0.0,
                        fill_values=(-1,),
                        elev_m=_station_elevation_m(sid),
                        half_box=1,
                    )
                    if ext["n_valid_cells"] > 0 or ext["kt_0"] is not None:
                        fd_ring_rows.append({
                            "station_id": sid,
                            "scan_utc": scan_dt,
                            "source_id": NATIVE_FD_SOURCE_ID,
                            "kt_0": ext["kt_0"],
                            "valid_mask_u16": ext["valid_mask_u16"],
                            "packed_bytes": ext["packed_bytes"],
                        })
        if fd_ring_rows:
            record_kt_ring_batch_safe(fd_ring_rows)
    except Exception:  # noqa: BLE001 -- passive kt_ring MUST NEVER affect live FDv3 SWR
        pass
    completed = _utc_iso(datetime.now(timezone.utc))
    return {
        "stamp": stamp,
        "scan_utc": _scan_key(_dt_from_stamp(stamp)),
        "url": url,
        "raw_bytes": total_bytes,
        "raw_sha256": h.hexdigest(),
        "last_modified": headers.get("last-modified"),
        "request_started_at_utc": started,
        "response_completed_at_utc": completed,
        "values": values,
        "grid_meta": grid_meta,
    }


def _empty_state() -> dict[str, Any]:
    return {
        "schema": CACHE_SCHEMA,
        "hours": {NATIVE_EA_PRODUCT: {}, NATIVE_FD_PRODUCT: {}},
        "frames": {NATIVE_EA_PRODUCT: {}, NATIVE_FD_PRODUCT: {}},
        "committed": {NATIVE_EA_PRODUCT: [], NATIVE_FD_PRODUCT: []},
    }


def _load_state() -> dict[str, Any]:
    global _STATE, _STATE_MTIME_NS
    try:
        st = CACHE_PATH.stat()
        mtime_ns = st.st_mtime_ns
    except OSError:
        mtime_ns = None
    if _STATE is not None and mtime_ns == _STATE_MTIME_NS:
        return _STATE
    base = _empty_state()
    if mtime_ns is not None:
        try:
            doc = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and doc.get("schema") == CACHE_SCHEMA:
                for prod in (NATIVE_EA_PRODUCT, NATIVE_FD_PRODUCT):
                    base["hours"][prod] = dict((doc.get("hours") or {}).get(prod) or {})
                    base["frames"][prod] = dict((doc.get("frames") or {}).get(prod) or {})
                    base["committed"][prod] = list((doc.get("committed") or {}).get(prod) or [])
        except (OSError, ValueError):
            pass
    _STATE = base
    _STATE_MTIME_NS = mtime_ns
    return _STATE


def _persist_state(state: dict[str, Any]) -> None:
    global _STATE_MTIME_NS
    cutoff = datetime.now(timezone.utc) - timedelta(hours=KEEP_HOURS)
    cutoff_h = _hour_key(cutoff)
    cutoff_s = _scan_key(cutoff)
    for prod in (NATIVE_EA_PRODUCT, NATIVE_FD_PRODUCT):
        hrs = state["hours"].setdefault(prod, {})
        for k in list(hrs):
            if k < cutoff_h:
                hrs.pop(k, None)
        frm = state["frames"].setdefault(prod, {})
        for k in list(frm):
            if k < cutoff_s:
                frm.pop(k, None)
        state["committed"][prod] = sorted(k for k in set(state["committed"].get(prod) or []) if k >= cutoff_h)
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(CACHE_PATH.parent).free < MIN_FREE_BYTES:
        return
    fd, tmp = tempfile.mkstemp(dir=CACHE_PATH.parent, prefix=CACHE_PATH.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "schema": CACHE_SCHEMA,
                    "written_at_utc": _utc_iso(datetime.now(timezone.utc)),
                    "hours": state["hours"],
                    "frames": state["frames"],
                    "committed": state["committed"],
                },
                handle,
                sort_keys=True,
                separators=(",", ":"),
            )
        os.replace(tmp, CACHE_PATH)
        _STATE_MTIME_NS = CACHE_PATH.stat().st_mtime_ns
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def capture_physical_hour(
    product: str,
    hour_start_utc: datetime,
    *,
    store: Any = None,
    fetcher: Callable[..., tuple[bytes, dict[str, str]]] = _http_get,
    cached_frames: dict[str, dict[str, float | None]] | None = None,
) -> dict[str, Any] | None:
    """Capture one completed UTC hour for ``product`` (EAv4 or FDv3) and commit
    an immutable ``official_native`` multi-station fact to PhysicalSourceStore.
    """
    spec = PRODUCT_SPECS[product]
    stations: tuple[str, ...] = spec["stations"]
    frame_minutes: tuple[int, ...] = spec["frame_minutes"]
    min_valid = int(spec["min_valid_frames"])
    start = hour_start_utc.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    end = start + timedelta(hours=1)
    now_dt = datetime.now(timezone.utc)
    if end > now_dt:
        return None

    frame_fetcher = fetch_ea_frame if product == NATIVE_EA_PRODUCT else fetch_fd_frame
    per_station_pts: dict[str, list[tuple[int, float]]] = {sid: [] for sid in stations}
    frame_records: list[dict[str, Any]] = []
    stations_meta: dict[str, dict[str, Any]] = {}
    missing_stamps: list[str] = []
    failed_stamps: list[str] = []
    req_started: str | None = None
    resp_completed: str | None = None
    newly_decoded_frames: dict[str, dict[str, float | None]] = {}

    if _is_hour_pure_night(stations, start, frame_minutes):
        now_u = _utc_iso(now_dt)
        req_started = now_u
        resp_completed = now_u
        decoded_values: dict[str, dict[str, float]] = {}
        for sid in stations:
            c = station_coordinates(sid)
            stations_meta[sid] = {
                "latitude": float(c["latitude"]),
                "longitude": float(c["longitude"]),
                "grid_id": spec["grid_id"],
                "spatial_operator": "solar_below_horizon_zero_swr",
            }
            decoded_values[sid] = {"swr": 0.0}
        sampling_def = "solar_below_horizon_zero_swr"
    else:
        uncached_slots: list[tuple[int, str, str]] = []
        for m in frame_minutes:
            fdt = start + timedelta(minutes=m)
            stamp = _stamp_from_dt(fdt)
            skey = _scan_key(fdt)
            if cached_frames is not None and skey in cached_frames and isinstance(cached_frames[skey], dict):
                vals = cached_frames[skey]
                frame_records.append({"stamp": stamp, "scan_utc": skey, "from_cache": True})
                for sid in stations:
                    v = vals.get(sid)
                    if v is not None:
                        per_station_pts[sid].append((m, float(v)))
            else:
                uncached_slots.append((m, stamp, skey))

        def _fetch_one(slot: tuple[int, str, str]) -> tuple[int, str, str, dict[str, Any] | None, str | None]:
            m_val, stp, sk = slot
            try:
                return m_val, stp, sk, frame_fetcher(stp, stations=stations, fetcher=fetcher), None
            except FileNotFoundError:
                return m_val, stp, sk, None, "not_found"
            except Exception as exc:  # noqa: BLE001
                return m_val, stp, sk, None, f"{type(exc).__name__}:{str(exc)[:80]}"

        if product == NATIVE_EA_PRODUCT and fetcher is _http_get and len(uncached_slots) > 1:
            workers = min(EA_FRAME_CONCURRENCY, len(uncached_slots))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="dwd-ea-frame") as pool:
                fetched_results = list(pool.map(_fetch_one, uncached_slots))
        else:
            fetched_results = [_fetch_one(slot) for slot in uncached_slots]

        for m, stamp, skey, fres, err in fetched_results:
            if err == "not_found":
                missing_stamps.append(stamp)
                continue
            if err is not None or fres is None:
                failed_stamps.append(f"{stamp}:{err}")
                continue
            if req_started is None or fres["request_started_at_utc"] < req_started:
                req_started = fres["request_started_at_utc"]
            if resp_completed is None or fres["response_completed_at_utc"] > resp_completed:
                resp_completed = fres["response_completed_at_utc"]
            newly_decoded_frames[skey] = dict(fres["values"])
            frame_records.append({
                "stamp": stamp,
                "scan_utc": skey,
                "url": fres["url"],
                "raw_bytes": fres["raw_bytes"],
                "raw_sha256": fres["raw_sha256"],
                "last_modified": fres["last_modified"],
            })
            for sid, gm in (fres.get("grid_meta") or {}).items():
                stations_meta[sid] = {
                    **gm,
                    "grid_id": spec["grid_id"],
                    "spatial_operator": spec["spatial_operator"],
                }
            for sid in stations:
                v = fres["values"].get(sid)
                if v is not None:
                    per_station_pts[sid].append((m, float(v)))

        # Wait until all frames of the hour are published if the last frame isn't overdue yet
        last_frame_dt = start + timedelta(minutes=frame_minutes[-1])
        is_overdue = now_dt >= (last_frame_dt + spec["publish_after_frame"] + timedelta(minutes=25))
        if missing_stamps and not is_overdue:
            return {
                "status": "waiting_frames",
                "missing_stamps": missing_stamps,
                "failed_stamps": failed_stamps,
                "newly_decoded_frames": newly_decoded_frames,
            }

        decoded_values = {}
        used_solar_scaled = False
        for sid in stations:
            pts = per_station_pts[sid]
            if len(pts) >= min_valid:
                decoded_values[sid] = {"swr": round(sum(v for _, v in pts) / len(pts), 2)}
            else:
                c = station_coordinates(sid)
                slat, slon = float(c["latitude"]), float(c["longitude"])
                if all(_solar_elevation_deg(slat, slon, start + timedelta(minutes=m)) <= -0.5 for m in frame_minutes):
                    decoded_values[sid] = {"swr": 0.0}
                elif is_overdue and missing_stamps and not failed_stamps and pts:
                    elev_m = _station_elevation_m(sid)
                    swr_sum = sum(v for _, v in pts)
                    g_obs_sum = sum(
                        _clear_sky_ghi_ineichen_at(slat, slon, start + timedelta(minutes=m), elevation_m=elev_m)
                        for m, _ in pts
                    )
                    g_all_mean = (
                        sum(
                            _clear_sky_ghi_ineichen_at(slat, slon, start + timedelta(minutes=m), elevation_m=elev_m)
                            for m in frame_minutes
                        )
                        / len(frame_minutes)
                    )
                    if g_obs_sum >= 5.0 and g_all_mean > 0.0:
                        kt_eff = min(1.35, max(0.0, swr_sum / g_obs_sum))
                        scaled = round(min(1500.0, max(0.0, g_all_mean * kt_eff)), 2)
                    else:
                        scaled = round(swr_sum / len(pts), 2)
                    decoded_values[sid] = {"swr": scaled}
                    used_solar_scaled = True
        if not decoded_values:
            if newly_decoded_frames or failed_stamps:
                return {
                    "status": "partial_error",
                    "missing_stamps": missing_stamps,
                    "failed_stamps": failed_stamps,
                    "newly_decoded_frames": newly_decoded_frames,
                }
            return None
        for sid in decoded_values:
            if sid not in stations_meta:
                c = station_coordinates(sid)
                stations_meta[sid] = {
                    "latitude": float(c["latitude"]),
                    "longitude": float(c["longitude"]),
                    "grid_id": spec["grid_id"],
                    "spatial_operator": spec["spatial_operator"],
                }
        now_u = _utc_iso(datetime.now(timezone.utc))
        req_started = req_started or now_u
        resp_completed = resp_completed or now_u
        sampling_def = (
            f"hourly_solar_scaled_partial_{spec['sampling_definition']}"
            if used_solar_scaled
            else spec["sampling_definition"]
        )

    raw_doc = {
        "schema": f"{product}_hour_evidence_v1",
        "product": product,
        "valid_start_utc": _utc_iso(start),
        "valid_end_utc": _utc_iso(end),
        "sampling_definition": sampling_def,
        "frames": frame_records,
        "missing_stamps": missing_stamps,
        "failed_stamps": failed_stamps,
        "decoded_values": decoded_values,
    }
    raw_bytes = json.dumps(raw_doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")

    from .physical_source_receipts import PhysicalSourceStore  # noqa: PLC0415

    target_store = store if store is not None else PhysicalSourceStore()
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=f"{product}-", suffix=".json", dir=CACHE_PATH.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw_bytes)
        record = target_store.commit(
            tmp_path,
            source_id=spec["source_id"],
            remote_object_id=f"{BASE_URL}/hourly/{product}/{start:%Y%m%dT%H00Z}",
            request_started_at_utc=req_started,
            response_completed_at_utc=resp_completed,
            decoded_at_utc=_utc_iso(datetime.now(timezone.utc)),
            quantity={
                "time_kind": "interval_mean",
                "valid_start_utc": _utc_iso(start),
                "valid_end_utc": _utc_iso(end),
                "sampling_definition": sampling_def,
                "variables": {
                    "swr": {"unit": "W m-2", "statistic": "surface_downwelling_shortwave_interval_mean"}
                },
            },
            stations={sid: stations_meta[sid] for sid in decoded_values},
            decoded_values=decoded_values,
            decoder_version=spec["decoder_version"],
            source_role="physical_observation_reference",
            lineage_class="official_native",
        )
        return {
            "status": "committed",
            "record": record,
            "hour_key": _hour_key(start),
            "decoded_values": {sid: v["swr"] for sid, v in decoded_values.items()},
            "newly_decoded_frames": newly_decoded_frames,
        }
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _list_directory_stamps(product: str) -> list[str]:
    now = time.monotonic()
    with _LOCK:
        hit = _LISTING_CACHE.get(product)
        if hit and now - hit[0] < LISTING_TTL_SECONDS:
            return hit[1]
    body, _ = _http_get(BASE_URL + "/", max_bytes=8 * 1024 * 1024)
    text = body.decode("utf-8", "ignore")
    ea = sorted(set(_EA_FILE_RE.findall(text)))
    fd = sorted(set(_FD_FILE_RE.findall(text)))
    with _LOCK:
        _LISTING_CACHE[NATIVE_EA_PRODUCT] = (now, ea)
        _LISTING_CACHE[NATIVE_FD_PRODUCT] = (now, fd)
    return ea if product == NATIVE_EA_PRODUCT else fd


def _worker_loop(product: str, work_queue: "queue.PriorityQueue[tuple[int, float, int, str, Any]]") -> None:
    while True:
        _tier, _prio, _seq, kind, payload = work_queue.get()
        try:
            if kind == "HOUR":
                hour_start: datetime = payload
                hkey = _hour_key(hour_start)
                with _LOCK:
                    state = _load_state()
                    cached_frames = dict(state["frames"].get(product) or {})
                try:
                    res = capture_physical_hour(product, hour_start, cached_frames=cached_frames)
                except Exception as exc:  # noqa: BLE001
                    res = None
                    with _LOCK:
                        _STATUS[product] = {
                            "last_error": f"{type(exc).__name__}:{str(exc)[:120]}",
                            "last_error_at_utc": _utc_iso(datetime.now(timezone.utc)),
                        }
                with _LOCK:
                    _PENDING_HOURS.discard((product, hkey))
                    state = _load_state()
                    if isinstance(res, dict) and res.get("newly_decoded_frames"):
                        state["frames"].setdefault(product, {}).update(res["newly_decoded_frames"])
                    if isinstance(res, dict) and res.get("status") == "committed":
                        state["hours"].setdefault(product, {})[hkey] = dict(res["decoded_values"])
                        if hkey not in state["committed"].setdefault(product, []):
                            state["committed"][product].append(hkey)
                        _STATUS[product] = {
                            "last_read_at_utc": _utc_iso(datetime.now(timezone.utc)),
                            "last_hour_utc": hkey,
                            "last_error": None,
                        }
                        _persist_state(state)
                    else:
                        if isinstance(res, dict) and res.get("newly_decoded_frames"):
                            _persist_state(state)
                        if isinstance(res, dict) and res.get("status") == "partial_error":
                            _STATUS[product] = {
                                "last_error": f"partial_error:{','.join(res.get('failed_stamps') or [])[:120]}",
                                "last_error_at_utc": _utc_iso(datetime.now(timezone.utc)),
                            }
                        _MISSES[(product, hkey)] = time.monotonic()
            elif kind == "SCAN":
                scan_dt: datetime = payload
                skey = _scan_key(scan_dt)
                stamp = _stamp_from_dt(scan_dt)
                frame_fetcher = fetch_ea_frame if product == NATIVE_EA_PRODUCT else fetch_fd_frame
                try:
                    fres = frame_fetcher(stamp)
                    vals = dict(fres["values"])
                except Exception:  # noqa: BLE001
                    vals = None
                with _LOCK:
                    _PENDING_SCANS.discard((product, skey))
                    if vals is not None:
                        state = _load_state()
                        state["frames"].setdefault(product, {})[skey] = vals
                        _persist_state(state)
                    else:
                        _MISSES[(product, skey)] = time.monotonic()
            elif kind == "LATEST":
                try:
                    stamps = _list_directory_stamps(product)
                    if stamps:
                        newest = stamps[-1]
                        skey = _scan_key(_dt_from_stamp(newest))
                        with _LOCK:
                            already = skey in (_load_state()["frames"].get(product) or {})
                        if not already:
                            frame_fetcher = fetch_ea_frame if product == NATIVE_EA_PRODUCT else fetch_fd_frame
                            fres = frame_fetcher(newest)
                            with _LOCK:
                                state = _load_state()
                                state["frames"].setdefault(product, {})[skey] = dict(fres["values"])
                                _persist_state(state)
                except Exception:  # noqa: BLE001
                    pass
        finally:
            work_queue.task_done()


def _ensure_worker(product: str) -> "queue.PriorityQueue[tuple[int, float, int, str, Any]]":
    global _WORKER_EA, _WORKER_FD
    if os.environ.get("PM_BOARD_SAT_CACHE_ONLY") == "1":
        return _QUEUE_EA if product == NATIVE_EA_PRODUCT else _QUEUE_FD
    if product == NATIVE_EA_PRODUCT:
        if _WORKER_EA is None or not _WORKER_EA.is_alive():
            _WORKER_EA = threading.Thread(
                target=_worker_loop, args=(NATIVE_EA_PRODUCT, _QUEUE_EA), name="dwd-sis-ea-v4", daemon=True
            )
            _WORKER_EA.start()
        return _QUEUE_EA
    if _WORKER_FD is None or not _WORKER_FD.is_alive():
        _WORKER_FD = threading.Thread(
            target=_worker_loop, args=(NATIVE_FD_PRODUCT, _QUEUE_FD), name="dwd-sis-fd-v3", daemon=True
        )
        _WORKER_FD.start()
    return _QUEUE_FD


def prefetch_physical_hours(product: str, hour_starts_utc: list[datetime]) -> dict[str, dict[str, float]]:
    """Non-blocking background prefetch of completed UTC hours for ``product``."""
    spec = PRODUCT_SPECS[product]
    now_mono = time.monotonic()
    now_dt = datetime.now(timezone.utc)
    out: dict[str, dict[str, float]] = {}
    with _LOCK:
        q = _ensure_worker(product)
        state = _load_state()
        hours_map = state["hours"].get(product) or {}
        committed = set(state["committed"].get(product) or [])
        for hr in sorted(hour_starts_utc, reverse=True):
            start = hr.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
            min_ready = start + (
                timedelta(hours=1)
                if _is_hour_pure_night(spec["stations"], start, spec["frame_minutes"])
                else spec["publish_after_hour_start"]
            )
            if min_ready > now_dt:
                continue
            hkey = _hour_key(start)
            if hkey in committed and hkey in hours_map:
                out[hkey] = dict(hours_map[hkey])
                continue
            if (product, hkey) in _PENDING_HOURS or now_mono - _MISSES.get((product, hkey), -1e9) < MISS_RETRY_SECONDS:
                continue
            _PENDING_HOURS.add((product, hkey))
            q.put((0, -start.timestamp(), next(_SEQ), "HOUR", start))
    return out


def prefetch_intra_hour_scans(product: str, now_utc: datetime | None = None) -> list[str]:
    """Pre-fetch already-published sub-hourly frames (:00..:40 for EAv4; :00..:30 for FDv3)
    of the current UTC hour during daylight so top-of-hour commits only need the final frame."""
    spec = PRODUCT_SPECS[product]
    stations: tuple[str, ...] = spec["stations"]
    frame_minutes: tuple[int, ...] = spec["frame_minutes"]
    now_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    hour_start = now_dt.replace(minute=0, second=0, microsecond=0)
    if _is_hour_pure_night(stations, hour_start, frame_minutes):
        return []
    now_mono = time.monotonic()
    queued: list[str] = []
    with _LOCK:
        q = _ensure_worker(product)
        state = _load_state()
        frames = state["frames"].get(product) or {}
        for m in frame_minutes[:-1]:
            fdt = hour_start + timedelta(minutes=m)
            if fdt + spec["publish_after_frame"] > now_dt:
                continue
            skey = _scan_key(fdt)
            cached = frames.get(skey)
            if isinstance(cached, dict) and all(st in cached for st in stations):
                continue
            if (product, skey) in _PENDING_SCANS or now_mono - _MISSES.get((product, skey), -1e9) < MISS_RETRY_SECONDS:
                continue
            _PENDING_SCANS.add((product, skey))
            q.put((1, -fdt.timestamp(), next(_SEQ), "SCAN", fdt))
            queued.append(skey)
    return queued


def measured(product: str, station: str, hour_starts_utc: list[datetime]) -> dict[str, float | None]:
    """Board helper: return cached hourly readings for ``station`` and enqueue missing hours."""
    st = str(station).strip().upper()
    got = prefetch_physical_hours(product, hour_starts_utc)
    return {hkey: vals.get(st) for hkey, vals in got.items() if st in vals}


def subhourly_scans(product: str, station: str, scan_dts_utc: list[datetime]) -> dict[str, float | None]:
    """Return cached 10-min (EAv4) or 15-min (FDv3) scans for ``station`` and enqueue missing ones."""
    spec = PRODUCT_SPECS[product]
    step = int(spec["step_minutes"])
    st = str(station).strip().upper()
    now_mono = time.monotonic()
    now_dt = datetime.now(timezone.utc)
    out: dict[str, float | None] = {}
    with _LOCK:
        q = _ensure_worker(product)
        state = _load_state()
        frames = state["frames"].get(product) or {}
        for dt in scan_dts_utc:
            u = dt.astimezone(timezone.utc).replace(second=0, microsecond=0)
            snapped = u.replace(minute=u.minute - (u.minute % step))
            if snapped + spec["publish_after_frame"] > now_dt:
                continue
            skey = _scan_key(snapped)
            if skey in frames and st in frames[skey]:
                out[skey] = frames[skey][st]
                continue
            if (product, skey) in _PENDING_SCANS or now_mono - _MISSES.get((product, skey), -1e9) < MISS_RETRY_SECONDS:
                continue
            _PENDING_SCANS.add((product, skey))
            q.put((1, -snapped.timestamp(), next(_SEQ), "SCAN", snapped))
    return out


def latest_scan(product: str, station: str) -> dict[str, Any] | None:
    """Return the most recent cached sub-hourly scan for ``station`` and refresh periodically."""
    st = str(station).strip().upper()
    now_mono = time.monotonic()
    with _LOCK:
        q = _ensure_worker(product)
        if now_mono - _LATEST_CHECKED.get(product, -1e9) >= LATEST_CHECK_SECONDS:
            _LATEST_CHECKED[product] = now_mono
            q.put((2, 0.0, next(_SEQ), "LATEST", None))
        frames = _load_state()["frames"].get(product) or {}
        for skey in sorted(frames, reverse=True):
            val = (frames[skey] or {}).get(st)
            if val is not None:
                return {"scan_utc": skey, "sw_wm2": float(val)}
    return None


def status(product: str) -> dict[str, Any]:
    with _LOCK:
        return dict(_STATUS.get(product) or {})


def product_for_station(station: str) -> str | None:
    st = str(station).strip().upper()
    if st in EA_STATIONS:
        return NATIVE_EA_PRODUCT
    if st in FD_STATIONS:
        return NATIVE_FD_PRODUCT
    return None
