"""Measured surface shortwave for South Asia (OPKC, VILK) and Asia-Pacific
fallback stations from EUMETSAT LSA SAF Meteosat-9 IODC (45.5E).

Official native upstream on ``https://datalsasaf.lsasvcs.ipma.pt/PRODUCTS/MSG-IODC/MDSSFTD/NETCDF/``:
- Product: ``MDSSFTD`` (Total and Diffuse Downward Surface Shortwave Flux,
  ``DSSF_TOT``, 0.05 deg ~5 km, ``lat [-80, +80]``, ``lon [-40, +120]``,
  every 15 min, ~5.9 MB NetCDF4/HDF5).
- Preceding-hour mean ``[HH:00Z, (HH+1):00Z]`` equals the arithmetic mean of
  the 4 frames ``[HH:00, HH:15, HH:30, HH:45]`` (verified 2026-12-06 against
  Open-Meteo ``eumetsat_lsa_saf_iodc``: OPKC diff -0.2 W/m2, VILK diff -1.3 W/m2,
  WMKK diff +0.2 W/m2).
- Credentials are read exclusively from ``~/.netrc`` for
  ``datalsasaf.lsasvcs.ipma.pt`` (never stored in the repository or logged).
- Commits immutable ``official_native`` multi-station hourly facts to
  ``PhysicalSourceStore`` on a dedicated background thread (never blocks callers,
  never writes SSOT).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import itertools
import json
import math
import netrc
import os
from pathlib import Path
import queue
import shutil
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import h5py
import numpy as np

from .resource_bounds import assert_process_memory_budget
from .station_registry import station_coordinates

ROOT = Path(__file__).resolve().parents[1]
HOST = "datalsasaf.lsasvcs.ipma.pt"
BASE_URL = f"https://{HOST}/PRODUCTS/MSG-IODC/MDSSFTD/NETCDF"

NATIVE_PRODUCT = "lsa_saf_iodc_mdssftd"
NATIVE_SOURCE_ID = "EUMETSAT_LSA_SAF_IODC_MDSSFTD"
NATIVE_DECODER_VERSION = "lsa_saf_iodc_mdssftd_15min_mean_v1"
LABEL = "EUMETSAT IODC（LSA SAF 官方原生 15min）"
VIA = "EUMETSAT LSA SAF 官方原生，整点后约 20–35 分钟"

PRIMARY_STATIONS: tuple[str, ...] = ("OPKC", "VILK", "OEJN", "LLBG")
APAC_FALLBACK_STATIONS: tuple[str, ...] = (
    "WMKK", "WSSS", "ZGGG", "ZGSZ", "ZHHH", "ZUCK", "ZUUU",
)
EMEA_FALLBACK_STATIONS: tuple[str, ...] = ("LTAC", "LTFM", "UUWW")
ALL_STATIONS: tuple[str, ...] = PRIMARY_STATIONS + APAC_FALLBACK_STATIONS + EMEA_FALLBACK_STATIONS

FRAME_MINUTES: tuple[int, ...] = (0, 15, 30, 45)
MIN_VALID_FRAMES = 3
PUBLISH_AFTER_FRAME = timedelta(minutes=18)
PUBLISH_AFTER_HOUR_START = timedelta(minutes=63)
OVERDUE_AFTER_LAST_FRAME = timedelta(minutes=50)
FRAME_FETCH_CONCURRENCY = 4

CACHE_PATH = ROOT / "data" / "runtime" / "lsa_saf_iodc_radiation_v1.json"
CACHE_SCHEMA = "lsa_saf_iodc_radiation_v1"
KEEP_HOURS = 96
MAX_NC_BYTES = 32 * 1024 * 1024
MIN_FREE_BYTES = 2 * 1024 ** 3
MAX_RSS_BYTES = 1024 ** 3
RESIDENT_MAX_RSS_BYTES = 4 * 1024 ** 3
CONNECT_TIMEOUT_SECONDS = 10.0
REQUEST_TIMEOUT_SECONDS = 45.0
MAX_ATTEMPT_WALL_SECONDS = 60.0
PROXY_STICKY_SECONDS = 1800.0
MISS_RETRY_SECONDS = 25.0
TERRAIN_PATH = ROOT / "data" / "runtime" / "listing_forecast_f_terrain_v1.json"
_STATION_ELEV_CACHE: dict[str, float] | None = None

_LOCK = threading.Lock()
_LOCAL = threading.local()
_STATE: dict[str, Any] | None = None
_STATE_MTIME_NS: int | None = None
_PENDING_HOURS: set[str] = set()
_PENDING_SCANS: set[str] = set()
_MISSES: dict[str, float] = {}
_PREFER_PROXY_UNTIL: float = 0.0
_SEQ = itertools.count()
_QUEUE: "queue.PriorityQueue[tuple[int, float, int, str, datetime]]" = queue.PriorityQueue()
_WORKER: threading.Thread | None = None
_STATUS: dict[str, Any] = {}


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _hour_key(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:00Z")


def _scan_key(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%MZ")


def _frame_url(dt_utc: datetime) -> str:
    u = dt_utc.astimezone(timezone.utc)
    return f"{BASE_URL}/{u:%Y/%m/%d}/NETCDF4_LSASAF_MSG-IODC_MDSSFTD_IODC-Disk_{u:%Y%m%d%H%M}.nc"


def _netrc_auth() -> tuple[str, str]:
    try:
        auth = netrc.netrc().authenticators(HOST)
    except OSError as exc:
        raise RuntimeError(f"lsa_saf_iodc_netrc_unreadable:{exc}") from exc
    if not auth or not auth[0] or not auth[2]:
        raise RuntimeError(f"lsa_saf_iodc_netrc_missing:{HOST}")
    return str(auth[0]), str(auth[2])


def has_credentials() -> bool:
    try:
        _netrc_auth()
        return True
    except RuntimeError:
        return False


def _solar_elevation_deg(lat: float, lon: float, when_utc: datetime) -> float:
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


def _is_hour_pure_night(stations: tuple[str, ...], hour_start_utc: datetime) -> bool:
    for sid in stations:
        c = station_coordinates(sid)
        lat, lon = float(c["latitude"]), float(c["longitude"])
        for m in FRAME_MINUTES:
            if _solar_elevation_deg(lat, lon, hour_start_utc + timedelta(minutes=m)) > -0.5:
                return False
    return True


def _client(route: str, auth: tuple[str, str]):
    import certifi  # noqa: PLC0415
    import httpx  # noqa: PLC0415

    key = f"iodc_client_{route}_{auth[0]}"
    client = getattr(_LOCAL, key, None)
    if client is None:
        client = httpx.Client(
            auth=auth,
            verify=certifi.where(),
            trust_env=(route == "proxy"),
            timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
            headers={"User-Agent": "weather-lsa-saf-iodc-native/1"},
            follow_redirects=False,
        )
        setattr(_LOCAL, key, client)
    return client


def _http_get(url: str, *, max_bytes: int = MAX_NC_BYTES) -> tuple[bytes, dict[str, str]]:
    global _PREFER_PROXY_UNTIL
    auth = _netrc_auth()
    last_exc: Exception | None = None
    prefer_proxy = time.monotonic() < _PREFER_PROXY_UNTIL
    routes = ("proxy", "direct") if prefer_proxy else ("direct", "proxy")
    direct_failed = False
    for attempt, route in enumerate(routes):
        deadline = time.monotonic() + MAX_ATTEMPT_WALL_SECONDS
        try:
            with _client(route, auth).stream("GET", url) as resp:
                if resp.status_code == 404:
                    raise FileNotFoundError(f"lsa_saf_iodc_not_found:{url}")
                if resp.status_code == 401:
                    raise PermissionError("lsa_saf_iodc_unauthorized")
                if resp.status_code != 200:
                    raise IOError(f"lsa_saf_iodc_http_{resp.status_code}")
                cl = resp.headers.get("content-length")
                if cl is not None and int(cl) > max_bytes:
                    raise IOError(f"lsa_saf_iodc_byte_cap:{cl}")
                buf = bytearray()
                for chunk in resp.iter_bytes(65536):
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"lsa_saf_iodc_stream_wall_timeout:{route}")
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise IOError("lsa_saf_iodc_stream_byte_cap")
                if route == "proxy" and direct_failed:
                    _PREFER_PROXY_UNTIL = time.monotonic() + PROXY_STICKY_SECONDS
                elif route == "direct" and not prefer_proxy:
                    _PREFER_PROXY_UNTIL = 0.0
                return bytes(buf), {k.lower(): v for k, v in resp.headers.items()}
        except (FileNotFoundError, PermissionError):
            raise
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if route == "direct":
                direct_failed = True
            key = f"iodc_client_{route}_{auth[0]}"
            client = getattr(_LOCAL, key, None)
            if client is not None:
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass
                setattr(_LOCAL, key, None)
        time.sleep(0.5 * (attempt + 1))
    raise IOError(f"lsa_saf_iodc_fetch_failed:{last_exc!r}"[:200])


def decode_mdssftd_nc4_bytes(
    nc_bytes: bytes,
    stations: tuple[str, ...] = ALL_STATIONS,
    *,
    scan_utc: datetime | None = None,
) -> tuple[dict[str, float | None], dict[str, dict[str, Any]]]:
    """Decode one NetCDF4/HDF5 MDSSFTD IODC frame for all requested stations."""
    if len(nc_bytes) > MAX_NC_BYTES:
        raise ValueError("lsa_saf_iodc_nc_byte_cap")
    with h5py.File(io.BytesIO(nc_bytes), "r") as f:
        lat = np.asarray(f["lat"][:], dtype=float)
        lon = np.asarray(f["lon"][:], dtype=float)
        ds = f["DSSF_TOT"]
        scale = float(ds.attrs.get("scale_factor", 0.1))
        offset = float(ds.attrs.get("add_offset", 0.0))
        fill = int(ds.attrs.get("_FillValue", -1))
        arr = np.asarray(ds[:])
        if arr.ndim == 3:
            arr2d = arr[0]
        else:
            arr2d = arr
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
            raw_val = int(arr2d[i, j])
            op = "nearest_0p05deg_grid_cell"
            if raw_val == fill or raw_val < 0:
                # Coastal pixels (e.g. WSSS) can be masked; fall back to valid 3x3 neighborhood mean.
                i0, i1 = max(0, i - 1), min(nlat, i + 2)
                j0, j1 = max(0, j - 1), min(nlon, j + 2)
                patch = arr2d[i0:i1, j0:j1]
                valid_px = patch[(patch != fill) & (patch >= 0)]
                if valid_px.size > 0:
                    v = float(np.mean(valid_px)) * scale + offset
                    op = "3x3_valid_neighborhood_mean"
                else:
                    v = float("nan")
            else:
                v = float(raw_val) * scale + offset
            values[sid] = None if (not math.isfinite(v) or v < 0.0 or v > 2000.0) else round(v, 2)
            grid_meta[sid] = {
                "latitude": slat,
                "longitude": slon,
                "grid_row": i,
                "grid_column": j,
                "grid_lat": round(float(lat[i]), 4),
                "grid_lon": round(float(lon[j]), 4),
                "spatial_operator": op,
            }
        if scan_utc is not None:
            try:
                from .sat_kt_ring_extractor import extract_kt_ring_regular_latlon  # noqa: PLC0415
                from .sat_kt_ring_store import record_kt_ring_batch_safe  # noqa: PLC0415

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
                        fill_values=(float(fill),),
                        elev_m=_station_elevation_m(sid),
                        half_box=1,
                    )
                    if ext["n_valid_cells"] > 0 or ext["kt_0"] is not None:
                        ring_rows.append({
                            "station_id": sid,
                            "scan_utc": scan_utc,
                            "source_id": NATIVE_SOURCE_ID,
                            "kt_0": ext["kt_0"],
                            "valid_mask_u16": ext["valid_mask_u16"],
                            "packed_bytes": ext["packed_bytes"],
                        })
                if ring_rows:
                    record_kt_ring_batch_safe(ring_rows)
            except Exception:  # noqa: BLE001 -- passive kt_ring MUST NEVER affect live IODC SWR
                pass
        return values, grid_meta


def _rss_limit_bytes() -> int:
    return RESIDENT_MAX_RSS_BYTES if os.environ.get("PM_TARGET_PRODUCTION_WRITER") == "1" else MAX_RSS_BYTES


def fetch_frame(
    dt_utc: datetime,
    *,
    stations: tuple[str, ...] = ALL_STATIONS,
    fetcher: Callable[..., tuple[bytes, dict[str, str]]] = _http_get,
) -> dict[str, Any]:
    assert_process_memory_budget(projected_bytes=64 * 1024 ** 2, limit=_rss_limit_bytes())
    url = _frame_url(dt_utc)
    started = _utc_iso(datetime.now(timezone.utc))
    raw_nc, headers = fetcher(url, max_bytes=MAX_NC_BYTES)
    completed = _utc_iso(datetime.now(timezone.utc))
    values, grid_meta = decode_mdssftd_nc4_bytes(raw_nc, stations=stations, scan_utc=dt_utc)
    return {
        "scan_utc": _scan_key(dt_utc),
        "url": url,
        "raw_bytes": len(raw_nc),
        "raw_sha256": hashlib.sha256(raw_nc).hexdigest(),
        "last_modified": headers.get("last-modified"),
        "request_started_at_utc": started,
        "response_completed_at_utc": completed,
        "values": values,
        "grid_meta": grid_meta,
    }


def _empty_state() -> dict[str, Any]:
    return {"schema": CACHE_SCHEMA, "hours": {}, "frames": {}, "committed": []}


def _load_state() -> dict[str, Any]:
    global _STATE, _STATE_MTIME_NS
    try:
        mtime_ns = CACHE_PATH.stat().st_mtime_ns
    except OSError:
        mtime_ns = None
    if _STATE is not None and mtime_ns == _STATE_MTIME_NS:
        return _STATE
    base = _empty_state()
    if mtime_ns is not None:
        try:
            doc = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and doc.get("schema") == CACHE_SCHEMA:
                base["hours"] = dict(doc.get("hours") or {})
                base["frames"] = dict(doc.get("frames") or {})
                base["committed"] = list(doc.get("committed") or [])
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
    for k in list(state["hours"]):
        if k < cutoff_h:
            state["hours"].pop(k, None)
    for k in list(state["frames"]):
        if k < cutoff_s:
            state["frames"].pop(k, None)
    state["committed"] = sorted(k for k in set(state["committed"]) if k >= cutoff_h)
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
    hour_start_utc: datetime,
    *,
    stations: tuple[str, ...] = ALL_STATIONS,
    store: Any = None,
    fetcher: Callable[..., tuple[bytes, dict[str, str]]] = _http_get,
    cached_frames: dict[str, dict[str, float | None]] | None = None,
) -> dict[str, Any] | None:
    """Capture one completed UTC hour of LSA SAF IODC MDSSFTD (4x15-min frames)
    and commit an immutable ``official_native`` multi-station fact."""
    start = hour_start_utc.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    end = start + timedelta(hours=1)
    now_dt = datetime.now(timezone.utc)
    if end > now_dt:
        return None

    per_station_pts: dict[str, list[tuple[int, float]]] = {sid: [] for sid in stations}
    frame_records: list[dict[str, Any]] = []
    stations_meta: dict[str, dict[str, Any]] = {}
    missing_scans: list[str] = []
    errored_scans: list[str] = []
    last_slot_err: Exception | None = None
    req_started: str | None = None
    resp_completed: str | None = None
    newly_decoded_frames: dict[str, dict[str, float | None]] = {}

    if _is_hour_pure_night(stations, start):
        now_u = _utc_iso(now_dt)
        req_started = now_u
        resp_completed = now_u
        decoded_values: dict[str, dict[str, float]] = {}
        for sid in stations:
            c = station_coordinates(sid)
            stations_meta[sid] = {
                "latitude": float(c["latitude"]),
                "longitude": float(c["longitude"]),
                "grid_id": "EUMETSAT_LSA_SAF_IODC_MDSSFTD_0P05DEG",
                "spatial_operator": "solar_below_horizon_zero_swr",
            }
            decoded_values[sid] = {"swr": 0.0}
        sampling_def = "solar_below_horizon_zero_swr"
    else:
        uncached_slots: list[tuple[int, datetime, str]] = []
        for m in FRAME_MINUTES:
            fdt = start + timedelta(minutes=m)
            skey = _scan_key(fdt)
            if cached_frames is not None and skey in cached_frames and isinstance(cached_frames[skey], dict):
                vals = cached_frames[skey]
                frame_records.append({"scan_utc": skey, "from_cache": True})
                for sid in stations:
                    v = vals.get(sid)
                    if v is not None:
                        per_station_pts[sid].append((m, float(v)))
                continue
            uncached_slots.append((m, fdt, skey))

        def _fetch_one(slot: tuple[int, datetime, str]):
            m, fdt, skey = slot
            try:
                return m, skey, fetch_frame(fdt, stations=stations, fetcher=fetcher), False, None
            except FileNotFoundError:
                return m, skey, None, True, None
            except PermissionError:
                raise
            except Exception as exc:  # noqa: BLE001
                return m, skey, None, False, exc

        if fetcher is _http_get and len(uncached_slots) > 1:
            workers = min(FRAME_FETCH_CONCURRENCY, len(uncached_slots))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="iodc-frame") as pool:
                fetched_results = list(pool.map(_fetch_one, uncached_slots))
        else:
            fetched_results = [_fetch_one(slot) for slot in uncached_slots]

        for m, skey, fres, is_missing, slot_err in fetched_results:
            if is_missing:
                missing_scans.append(skey)
                continue
            if slot_err is not None or fres is None:
                errored_scans.append(skey)
                if slot_err is not None:
                    last_slot_err = slot_err
                continue
            if req_started is None or fres["request_started_at_utc"] < req_started:
                req_started = fres["request_started_at_utc"]
            if resp_completed is None or fres["response_completed_at_utc"] > resp_completed:
                resp_completed = fres["response_completed_at_utc"]
            newly_decoded_frames[skey] = dict(fres["values"])
            frame_records.append({
                "scan_utc": skey,
                "url": fres["url"],
                "raw_bytes": fres["raw_bytes"],
                "raw_sha256": fres["raw_sha256"],
                "last_modified": fres["last_modified"],
            })
            for sid, gm in (fres.get("grid_meta") or {}).items():
                stations_meta[sid] = {
                    **gm,
                    "grid_id": "EUMETSAT_LSA_SAF_IODC_MDSSFTD_0P05DEG",
                }
            for sid in stations:
                v = fres["values"].get(sid)
                if v is not None:
                    per_station_pts[sid].append((m, float(v)))

        if errored_scans and not frame_records and not newly_decoded_frames and last_slot_err is not None:
            raise last_slot_err

        last_frame_dt = start + timedelta(minutes=FRAME_MINUTES[-1])
        is_overdue = now_dt >= (last_frame_dt + OVERDUE_AFTER_LAST_FRAME)
        if (missing_scans or errored_scans) and not is_overdue:
            return {
                "status": "waiting_frames",
                "missing_scans": sorted(set(missing_scans + errored_scans)),
                "newly_decoded_frames": newly_decoded_frames,
            }

        decoded_values = {}
        used_solar_scaled = False
        for sid in stations:
            pts = per_station_pts[sid]
            if len(pts) >= MIN_VALID_FRAMES:
                decoded_values[sid] = {"swr": round(sum(v for _, v in pts) / len(pts), 2)}
            else:
                c = station_coordinates(sid)
                slat, slon = float(c["latitude"]), float(c["longitude"])
                if all(_solar_elevation_deg(slat, slon, start + timedelta(minutes=m)) <= -0.5 for m in FRAME_MINUTES):
                    decoded_values[sid] = {"swr": 0.0}
                elif is_overdue and missing_scans and not errored_scans and pts:
                    elev_m = _station_elevation_m(sid)
                    swr_sum = sum(v for _, v in pts)
                    g_obs_sum = sum(
                        _clear_sky_ghi_ineichen_at(slat, slon, start + timedelta(minutes=m), elevation_m=elev_m)
                        for m, _ in pts
                    )
                    g_all_mean = (
                        sum(
                            _clear_sky_ghi_ineichen_at(slat, slon, start + timedelta(minutes=m), elevation_m=elev_m)
                            for m in FRAME_MINUTES
                        )
                        / len(FRAME_MINUTES)
                    )
                    if g_obs_sum >= 5.0 and g_all_mean > 0.0:
                        kt_eff = min(1.35, max(0.0, swr_sum / g_obs_sum))
                        scaled = round(min(1500.0, max(0.0, g_all_mean * kt_eff)), 2)
                    else:
                        scaled = round(swr_sum / len(pts), 2)
                    decoded_values[sid] = {"swr": scaled}
                    used_solar_scaled = True
        if not decoded_values:
            if newly_decoded_frames:
                return {
                    "status": "waiting_frames",
                    "missing_scans": sorted(set(missing_scans + errored_scans)),
                    "newly_decoded_frames": newly_decoded_frames,
                }
            return None
        for sid in decoded_values:
            if sid not in stations_meta:
                c = station_coordinates(sid)
                stations_meta[sid] = {
                    "latitude": float(c["latitude"]),
                    "longitude": float(c["longitude"]),
                    "grid_id": "EUMETSAT_LSA_SAF_IODC_MDSSFTD_0P05DEG",
                    "spatial_operator": "nearest_0p05deg_grid_cell",
                }
        now_u = _utc_iso(datetime.now(timezone.utc))
        req_started = req_started or now_u
        resp_completed = resp_completed or now_u
        sampling_def = (
            "hourly_solar_scaled_partial_15min_mdssftd_00_to_45"
            if used_solar_scaled
            else "hourly_mean_of_15min_mdssftd_00_to_45"
        )

    raw_doc = {
        "schema": "lsa_saf_iodc_mdssftd_hour_evidence_v1",
        "product": NATIVE_PRODUCT,
        "valid_start_utc": _utc_iso(start),
        "valid_end_utc": _utc_iso(end),
        "sampling_definition": sampling_def,
        "frames": frame_records,
        "missing_scans": missing_scans,
        "decoded_values": decoded_values,
    }
    raw_bytes = json.dumps(raw_doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")

    from .physical_source_receipts import PhysicalSourceStore  # noqa: PLC0415

    target_store = store if store is not None else PhysicalSourceStore()
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix="lsa-saf-iodc-", suffix=".json", dir=CACHE_PATH.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw_bytes)
        record = target_store.commit(
            tmp_path,
            source_id=NATIVE_SOURCE_ID,
            remote_object_id=f"{BASE_URL}/hourly/{start:%Y%m%dT%H00Z}",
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
            decoder_version=NATIVE_DECODER_VERSION,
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


def _worker_loop() -> None:
    while True:
        _tier, _prio, _seq, kind, target_dt = _QUEUE.get()
        try:
            if kind == "SCAN":
                skey = _scan_key(target_dt)
                try:
                    with _LOCK:
                        cached = (_load_state()["frames"] or {}).get(skey)
                        if isinstance(cached, dict) and all(st in cached for st in ALL_STATIONS):
                            continue
                    fres = fetch_frame(target_dt)
                    vals: dict[str, float | None] | None = dict(fres["values"])
                except Exception:  # noqa: BLE001
                    vals = None
                with _LOCK:
                    _PENDING_SCANS.discard(skey)
                    if vals is not None:
                        state = _load_state()
                        state["frames"][skey] = vals
                        _MISSES.pop(skey, None)
                        _persist_state(state)
                    else:
                        _MISSES[skey] = time.monotonic()
                continue

            hour_start = target_dt
            hkey = _hour_key(hour_start)
            with _LOCK:
                cached_frames = dict(_load_state()["frames"])
            try:
                res = capture_physical_hour(hour_start, cached_frames=cached_frames)
            except Exception as exc:  # noqa: BLE001
                res = None
                with _LOCK:
                    _STATUS["last_error"] = f"{type(exc).__name__}:{str(exc)[:120]}"
                    _STATUS["last_error_at_utc"] = _utc_iso(datetime.now(timezone.utc))
            with _LOCK:
                _PENDING_HOURS.discard(hkey)
                state = _load_state()
                if isinstance(res, dict) and res.get("newly_decoded_frames"):
                    state["frames"].update(res["newly_decoded_frames"])
                if isinstance(res, dict) and res.get("status") == "committed":
                    state["hours"][hkey] = dict(res["decoded_values"])
                    if hkey not in state["committed"]:
                        state["committed"].append(hkey)
                    _MISSES.pop(hkey, None)
                    _STATUS.update({
                        "last_read_at_utc": _utc_iso(datetime.now(timezone.utc)),
                        "last_hour_utc": hkey,
                        "last_error": None,
                    })
                    _persist_state(state)
                else:
                    if isinstance(res, dict) and res.get("newly_decoded_frames"):
                        _persist_state(state)
                    _MISSES[hkey] = time.monotonic()
        finally:
            if kind == "SCAN":
                with _LOCK:
                    _PENDING_SCANS.discard(_scan_key(target_dt))
            _QUEUE.task_done()


def _ensure_worker() -> None:
    global _WORKER
    if _WORKER is None or not _WORKER.is_alive():
        _WORKER = threading.Thread(target=_worker_loop, name="lsa-saf-iodc-mdssftd", daemon=True)
        _WORKER.start()


def prefetch_physical_hours(hour_starts_utc: list[datetime]) -> dict[str, dict[str, float]]:
    """Non-blocking background prefetch of completed UTC hours for IODC stations."""
    if not has_credentials():
        return {}
    now_mono = time.monotonic()
    now_dt = datetime.now(timezone.utc)
    out: dict[str, dict[str, float]] = {}
    with _LOCK:
        _ensure_worker()
        state = _load_state()
        hours_map = state["hours"]
        committed = set(state["committed"])
        for hr in sorted(hour_starts_utc, reverse=True):
            start = hr.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
            min_ready = start + (
                timedelta(hours=1) if _is_hour_pure_night(ALL_STATIONS, start) else PUBLISH_AFTER_HOUR_START
            )
            if min_ready > now_dt:
                continue
            hkey = _hour_key(start)
            if hkey in committed and hkey in hours_map:
                out[hkey] = dict(hours_map[hkey])
                continue
            if hkey in _PENDING_HOURS or now_mono - _MISSES.get(hkey, -1e9) < MISS_RETRY_SECONDS:
                continue
            _PENDING_HOURS.add(hkey)
            _QUEUE.put((0, -start.timestamp(), next(_SEQ), "HOUR", start))
    return out


def prefetch_intra_hour_scans(now_utc: datetime | None = None) -> list[str]:
    """Pre-fetch already-published 15-min IODC frames (:00, :15, :30) of the current UTC
    hour during daylight so top-of-hour commits only need the single 5.9 MB :45 frame."""
    if not has_credentials():
        return []
    now_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    hour_start = now_dt.replace(minute=0, second=0, microsecond=0)
    if _is_hour_pure_night(ALL_STATIONS, hour_start):
        return []
    now_mono = time.monotonic()
    queued: list[str] = []
    with _LOCK:
        _ensure_worker()
        state = _load_state()
        frames = state["frames"]
        for m in FRAME_MINUTES[:-1]:
            fdt = hour_start + timedelta(minutes=m)
            if fdt + PUBLISH_AFTER_FRAME > now_dt:
                continue
            skey = _scan_key(fdt)
            cached = frames.get(skey)
            if isinstance(cached, dict) and all(st in cached for st in ALL_STATIONS):
                continue
            if skey in _PENDING_SCANS or now_mono - _MISSES.get(skey, -1e9) < MISS_RETRY_SECONDS:
                continue
            _PENDING_SCANS.add(skey)
            _QUEUE.put((1, -fdt.timestamp(), next(_SEQ), "SCAN", fdt))
            queued.append(skey)
    return queued


def measured(station: str, hour_starts_utc: list[datetime]) -> dict[str, float | None]:
    st = str(station).strip().upper()
    got = prefetch_physical_hours(hour_starts_utc)
    return {hkey: vals.get(st) for hkey, vals in got.items() if st in vals}


def latest_scan(station: str) -> dict[str, Any] | None:
    st = str(station).strip().upper()
    with _LOCK:
        frames = _load_state()["frames"]
        for skey in sorted(frames, reverse=True):
            val = (frames[skey] or {}).get(st)
            if val is not None:
                return {"scan_utc": skey, "sw_wm2": float(val)}
    return None


def status() -> dict[str, Any]:
    with _LOCK:
        return dict(_STATUS)
