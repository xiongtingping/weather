"""Measured surface shortwave for the Americas stations, from NOAA GOES-R.

User 2026-10-09「全部都用卫星实测日照」.  The board's hourly sunshine column
takes a geostationary measurement for every station; west of 60W no
republisher carries one (Open-Meteo's satellite archive has no GOES product,
and its default there is forecast-filled), so this reads the official one:
NOAA's ABI L2 Downward Shortwave Radiation (``ABI-L2-DSRF``, 2 km, every 10
minutes) from the public open-data buckets, no account.

Board only -- nothing here feeds a probability or an order.  Each file is
hundreds of MB; only the HDF5 chunk around the station is range-read.  A
local hour's figure is the scan nearest the middle of that hour (the forecast
column is the mean of the hour ending at the stamp), a 5x5-pixel (~10 km)
mean.  Reads run on one background thread and land in a cache keyed by
(station, UTC instant), so the board's request never waits on the network:
an hour not read yet is simply absent.

The same reader takes NOAA's ABI L2 Land Surface (skin) Temperature
(``ABI-L2-LST2KMF``, 2 km, hourly at HH:00, ~15 minutes after the scan) for
the station board's soil card (user 2026-10-24「先接地表皮温」): clear-sky
only, a 3x3-pixel (~6 km) mean of high/medium-quality pixels, in °C.  And
the Aerosol Optical Depth (``ABI-L2-AODF``, 550 nm, 2 km, every 10 minutes,
daytime and clear only) for the aerosol card (user 2026-10-25「增加气溶胶的
数据」): a 5x5-pixel (~10 km) mean of high/medium-quality pixels.
"""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import io
import json
import math
import os
from pathlib import Path
import queue
import re
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

BUCKET_EAST = "noaa-goes19"
BUCKET_WEST = "noaa-goes18"
PRODUCT = "ABI-L2-DSRF"
NATIVE_PRODUCT = "noaa_goes_abi_l2_dsrf"
NATIVE_SOURCE_ID = "NOAA_GOES_ABI_L2_DSRF"
NATIVE_DECODER_VERSION = "noaa_goes_abi_l2_dsrf_6scan_mean_v1"
FRAME_MINUTES: tuple[int, ...] = (0, 10, 20, 30, 40, 50)
MIN_VALID_SCANS = 4
PUBLISH_AFTER_HOUR_START = timedelta(minutes=66)
PHYSICAL_CACHE_PATH = Path(__file__).resolve().parents[1] / "data" / "runtime" / "goes_dsrf_physical_v1.json"
PHYSICAL_KEEP_HOURS = 96
LABEL = "NOAA GOES-19/18 DSR"
LST_PRODUCT = "ABI-L2-LST2KMF"
LST_LABEL = "NOAA GOES-19/18 LST"
LST_HALF_BOX = 1
#: DQF 0 high, 1 medium quality; 2 low (cloud edges read cold) and 3 none are dropped.
LST_MAX_DQF = 1
AOD_PRODUCT = "ABI-L2-AODF"
AOD_LABEL = "NOAA GOES-19/18 AOD"
AOD_MAX_DQF = 1
BLOCK = 16 * 1024
MAX_FETCH_BYTES = 24 * 1024 * 1024
MAX_SHARED_RANGE_BLOCKS = 1024  # 1024 * 16 KiB = 16 MiB bounded LRU shared across GOES stations
MAX_SCAN_LIST_CACHE = 128
SCAN_LIST_COMPLETE_TTL_SECONDS = 300.0
SCAN_LIST_PARTIAL_TTL_SECONDS = 15.0
HALF_BOX = 2
CONNECT_TIMEOUT_SECONDS = 8.0
REQUEST_TIMEOUT_SECONDS = 30.0
PROXY_STICKY_SECONDS = 1800.0
MISS_RETRY_SECONDS = 90.0
MAX_CACHE = 20000
TERRAIN_PATH = Path(__file__).resolve().parents[1] / "data" / "runtime" / "listing_forecast_f_terrain_v1.json"
_STATION_ELEV_CACHE: dict[str, float] | None = None
_PREFER_PROXY_UNTIL: float = 0.0
_BUCKET_SUB_LON_DEG: dict[str, float] = {BUCKET_EAST: -75.2, BUCKET_WEST: -137.2}

_CACHE: dict[tuple[str, str, str], tuple[float, float | None]] = {}
_PENDING: set[tuple[str, str, str]] = set()
_QUEUE: "queue.Queue[tuple[str, str, float, float, datetime]]" = queue.Queue()
_LOCK = threading.Lock()
_WORKER: threading.Thread | None = None
_LOCAL = threading.local()
_SHARED_CACHE_LOCK = threading.Lock()
_SHARED_RANGE_BLOCKS: "OrderedDict[tuple[str, int], bytes]" = OrderedDict()
_SCAN_LIST_CACHE: "OrderedDict[tuple[str, str, str], tuple[float, list[tuple[datetime, str, int]]]]" = OrderedDict()


def clear_shared_caches() -> None:
    """Clear bounded shared S3 range-block and scan-list caches (for testing/maintenance)."""
    with _SHARED_CACHE_LOCK:
        _SHARED_RANGE_BLOCKS.clear()
        _SCAN_LIST_CACHE.clear()


def _fetch_shared_blocks(
    url: str,
    size: int,
    first: int,
    last: int,
    *,
    fetched_counter: list[int] | None = None,
) -> dict[int, bytes]:
    """Fetch any uncached 16 KiB blocks in [first, last] via HTTP Range outside HDF5 locks."""
    hit: dict[int, bytes] = {}
    missing: list[int] = []
    with _SHARED_CACHE_LOCK:
        for i in range(first, last + 1):
            key = (url, i)
            val = _SHARED_RANGE_BLOCKS.get(key)
            if val is not None:
                _SHARED_RANGE_BLOCKS.move_to_end(key)
                hit[i] = val
            else:
                missing.append(i)
    if missing:
        # Group missing blocks into contiguous runs so cached middle blocks are not re-fetched.
        runs: list[tuple[int, int]] = []
        run_start = run_end = missing[0]
        for idx in missing[1:]:
            if idx == run_end + 1:
                run_end = idx
            else:
                runs.append((run_start, run_end))
                run_start = run_end = idx
        runs.append((run_start, run_end))
        for r_start, r_end in runs:
            start = r_start * BLOCK
            end = min(size, (r_end + 1) * BLOCK) - 1
            body = _get(url, {"Range": f"bytes={start}-{end}"}).content
            if len(body) != end - start + 1:
                raise IOError("goes_range_short_read")
            if fetched_counter is not None:
                fetched_counter[0] += len(body)
                if fetched_counter[0] > MAX_FETCH_BYTES:
                    raise IOError("goes_range_cap_exceeded")
            new_blocks: dict[int, bytes] = {}
            for i in range(r_start, r_end + 1):
                chunk = body[(i - r_start) * BLOCK:(i - r_start + 1) * BLOCK]
                new_blocks[i] = chunk
                hit[i] = chunk
            with _SHARED_CACHE_LOCK:
                for i, chunk in new_blocks.items():
                    key = (url, i)
                    _SHARED_RANGE_BLOCKS[key] = chunk
                    _SHARED_RANGE_BLOCKS.move_to_end(key)
                while len(_SHARED_RANGE_BLOCKS) > MAX_SHARED_RANGE_BLOCKS:
                    _SHARED_RANGE_BLOCKS.popitem(last=False)
    return hit


def bucket_for(lon: float) -> str:
    """GOES-West (137°W) for the Pacific coast and West Pacific/NZ (>150°E); GOES-East for everything else."""

    return BUCKET_WEST if (lon < -110.0 or lon > 150.0) else BUCKET_EAST


def _sibling_bucket(bucket: str) -> str:
    return BUCKET_WEST if bucket == BUCKET_EAST else BUCKET_EAST


def _goes_bucket_covers(bucket: str, lat: float, lon: float) -> bool:
    """True when (lat, lon) lies well inside ``bucket``'s ABI L2 DSRF retrieval disk (VZA <= ~78.5 deg)."""
    lon0 = _BUCKET_SUB_LON_DEG.get(bucket)
    if lon0 is None:
        return False
    cos_psi = math.cos(math.radians(lat)) * math.cos(math.radians(lon - lon0))
    return cos_psi >= 0.25


def _station_elevation_m(station_id: str | None) -> float:
    """Cached station elevation (m MSL) from runtime terrain registry; 0.0 if absent."""
    global _STATION_ELEV_CACHE
    if not station_id:
        return 0.0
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


def _client(route: str):
    import certifi  # noqa: PLC0415
    import httpx  # noqa: PLC0415

    key = "client_" + route
    client = getattr(_LOCAL, key, None)
    if client is None:
        # Direct to the public bucket first (TLS ~0.5 s); the proxy route
        # when the far end resets a direct connection.
        client = httpx.Client(
            verify=certifi.where(),
            trust_env=route == "proxy",
            timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
            headers={"User-Agent": "weather-board"},
        )
        setattr(_LOCAL, key, client)
    return client


def _get(url: str, headers: dict[str, str] | None = None):
    global _PREFER_PROXY_UNTIL
    last: Exception | None = None
    prefer_proxy = time.monotonic() < _PREFER_PROXY_UNTIL
    routes = ("proxy", "proxy", "direct") if prefer_proxy else ("direct", "proxy", "direct", "proxy")
    direct_failed = False
    for attempt, route in enumerate(routes):
        try:
            response = _client(route).get(url, headers=headers or {})
            if response.status_code in (200, 206):
                if route == "proxy" and direct_failed:
                    _PREFER_PROXY_UNTIL = time.monotonic() + PROXY_STICKY_SECONDS
                elif route == "direct" and not prefer_proxy:
                    _PREFER_PROXY_UNTIL = 0.0
                return response
            last = IOError(f"http_status_{response.status_code}")
            if route == "direct":
                direct_failed = True
        except Exception as exc:  # noqa: BLE001 -- retried on the other route
            last = exc
            if route == "direct":
                direct_failed = True
            client = getattr(_LOCAL, "client_" + route, None)
            if client is not None:
                client.close()
                setattr(_LOCAL, "client_" + route, None)
        time.sleep(0.5 * (attempt + 1))
    raise IOError(f"goes_fetch_failed:{last!r}"[:200])


class _RangeFile(io.RawIOBase):
    """A read-only file over HTTP Range requests, block-cached (bounded shared LRU), byte-capped."""

    def __init__(self, url: str, size: int, *, use_shared_cache: bool = True) -> None:
        self.url, self.size, self.pos, self.fetched = url, size, 0, 0
        self.use_shared_cache = use_shared_cache
        self.blocks: dict[int, bytes] = {}

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = offset if whence == 0 else self.pos + offset if whence == 1 else self.size + offset
        return self.pos

    def readinto(self, buffer) -> int:
        n = min(len(buffer), self.size - self.pos)
        if n <= 0:
            return 0
        first, last = self.pos // BLOCK, (self.pos + n - 1) // BLOCK
        if self.use_shared_cache:
            counter = [self.fetched]
            blocks = _fetch_shared_blocks(self.url, self.size, first, last, fetched_counter=counter)
            self.fetched = counter[0]
            data = b"".join(blocks[i] for i in range(first, last + 1))
        else:
            missing = [i for i in range(first, last + 1) if i not in self.blocks]
            if missing:
                start, end = missing[0] * BLOCK, min(self.size, (missing[-1] + 1) * BLOCK) - 1
                body = _get(self.url, {"Range": f"bytes={start}-{end}"}).content
                if len(body) != end - start + 1:
                    raise IOError("goes_range_short_read")
                self.fetched += len(body)
                if self.fetched > MAX_FETCH_BYTES:
                    raise IOError("goes_range_cap_exceeded")
                for i in range(missing[0], missing[-1] + 1):
                    self.blocks[i] = body[(i - missing[0]) * BLOCK:(i - missing[0] + 1) * BLOCK]
            data = b"".join(self.blocks[i] for i in range(first, last + 1))
        offset = self.pos - first * BLOCK
        buffer[:n] = data[offset:offset + n]
        self.pos += n
        return n


def _list_hour_scans(bucket: str, hour_start_utc: datetime, product: str = PRODUCT) -> list[tuple[datetime, str, int]]:
    """All ``product`` scans in the UTC hour of ``hour_start_utc``, sorted by scan start (TTL-cached)."""

    u = hour_start_utc.astimezone(timezone.utc)
    prefix = f"{product}/{u:%Y}/{u.timetuple().tm_yday:03d}/{u:%H}/"
    cache_key = (bucket, product, prefix)
    now_mono = time.monotonic()
    with _SHARED_CACHE_LOCK:
        cached = _SCAN_LIST_CACHE.get(cache_key)
        if cached is not None:
            exp_mono, cached_scans = cached
            if now_mono < exp_mono:
                _SCAN_LIST_CACHE.move_to_end(cache_key)
                return list(cached_scans)
            _SCAN_LIST_CACHE.pop(cache_key, None)

    body = _get(f"https://{bucket}.s3.amazonaws.com/?list-type=2&prefix={prefix}&max-keys=20").text
    scans: list[tuple[datetime, str, int]] = []
    for key, size in zip(re.findall(r"<Key>([^<]+)</Key>", body), re.findall(r"<Size>(\d+)</Size>", body)):
        found = re.search(r"_s(\d{4})(\d{3})(\d{2})(\d{2})(\d{2})", key)
        if not found:
            continue
        y, doy, hh, mm, ss = (int(x) for x in found.groups())
        start = datetime(y, 1, 1, tzinfo=timezone.utc) + timedelta(days=doy - 1, hours=hh, minutes=mm, seconds=ss)
        scans.append((start, key, int(size)))
    scans.sort(key=lambda x: x[0])
    overdue = datetime.now(timezone.utc) >= (
        u.replace(minute=0, second=0, microsecond=0) + PUBLISH_AFTER_HOUR_START + timedelta(minutes=15)
    )
    ttl = (
        SCAN_LIST_COMPLETE_TTL_SECONDS
        if (product == PRODUCT and (len(scans) >= len(FRAME_MINUTES) or overdue))
        else SCAN_LIST_PARTIAL_TTL_SECONDS
    )
    with _SHARED_CACHE_LOCK:
        _SCAN_LIST_CACHE[cache_key] = (time.monotonic() + ttl, list(scans))
        _SCAN_LIST_CACHE.move_to_end(cache_key)
        while len(_SCAN_LIST_CACHE) > MAX_SCAN_LIST_CACHE:
            _SCAN_LIST_CACHE.popitem(last=False)
    return scans


def _scan_near(bucket: str, instant: datetime, product: str = PRODUCT) -> tuple[str, int] | None:
    """The ``product`` object whose scan starts nearest ``instant`` (same UTC hour)."""

    best: tuple[float, str, int] | None = None
    for start, key, size in _list_hour_scans(bucket, instant, product):
        gap = abs((start - instant).total_seconds())
        if best is None or gap < best[0]:
            best = (gap, key, size)
    return None if best is None else (best[1], best[2])


def _fixed_grid(lat: float, lon: float, proj) -> tuple[float, float] | None:
    """GOES-R PUG lat/lon -> fixed-grid scan angles (rad); None if not visible."""

    req = float(proj.attrs["semi_major_axis"][0])
    rpol = float(proj.attrs["semi_minor_axis"][0])
    height = float(proj.attrs["perspective_point_height"][0]) + req
    lon0 = math.radians(float(proj.attrs["longitude_of_projection_origin"][0]))
    phi, lam = math.radians(lat), math.radians(lon)
    phic = math.atan(rpol ** 2 / req ** 2 * math.tan(phi))
    rc = rpol / math.sqrt(1 - (1 - rpol ** 2 / req ** 2) * math.cos(phic) ** 2)
    sx = height - rc * math.cos(phic) * math.cos(lam - lon0)
    sy = -rc * math.cos(phic) * math.sin(lam - lon0)
    sz = rc * math.sin(phic)
    if height * (height - sx) < sy ** 2 + req ** 2 / rpol ** 2 * sz ** 2:
        return None
    return math.asin(-sy / math.sqrt(sx * sx + sy * sy + sz * sz)), math.atan(sz / sx)


def _read_box(product: str, var: str, half: int, max_dqf: int | None,
              lat: float, lon: float, instant: datetime) -> float | None:
    """The mean of ``var`` over a (2*half+1)^2 pixel box around the station at
    the scan nearest ``instant``; None when no scan or no valid pixel."""

    import h5py  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    bucket = bucket_for(lon)
    scan = _scan_near(bucket, instant, product)
    if scan is None:
        return None
    key, size = scan
    with h5py.File(_RangeFile(f"https://{bucket}.s3.amazonaws.com/{key}", size), "r") as handle:
        grid = _fixed_grid(lat, lon, handle["goes_imager_projection"])
        if grid is None:
            return None
        xs, ys, ds = handle["x"], handle["y"], handle[var]
        col = round((grid[0] - float(xs.attrs["add_offset"][0])) / float(xs.attrs["scale_factor"][0]))
        line = round((grid[1] - float(ys.attrs["add_offset"][0])) / float(ys.attrs["scale_factor"][0]))
        n_y, n_x = ds.shape
        if not (half <= col < n_x - half and half <= line < n_y - half):
            return None
        box = (slice(line - half, line + half + 1), slice(col - half, col + half + 1))
        raw = ds[box].astype(float)
        fill = np.asarray(ds.attrs.get("_FillValue")).ravel()
        if fill.size:
            raw[raw == fill[0]] = np.nan
        if max_dqf is not None:
            raw[handle["DQF"][box] > max_dqf] = np.nan
        values = raw * float(np.asarray(ds.attrs["scale_factor"]).ravel()[0]) + float(np.asarray(ds.attrs.get("add_offset", [0.0])).ravel()[0])
        good = values[np.isfinite(values)]
        return None if not good.size else float(good.mean())


def read_dsr(lat: float, lon: float, instant: datetime) -> float | None:
    """Surface downward shortwave (W/m2) around the station at the scan
    nearest ``instant``; None when no scan or no valid pixel."""

    value = _read_box(PRODUCT, "DSR", HALF_BOX, None, lat, lon, instant)
    return None if value is None else round(value, 1)


def read_lst(lat: float, lon: float, instant: datetime) -> float | None:
    """Land surface skin temperature (°C) around the station at the hourly
    scan nearest ``instant``; None when cloudy, no scan or no good pixel."""

    value = _read_box(LST_PRODUCT, "LST", LST_HALF_BOX, LST_MAX_DQF, lat, lon, instant)
    return None if value is None else round(value - 273.15, 1)


def read_aod(lat: float, lon: float, instant: datetime) -> float | None:
    """Aerosol optical depth (550 nm) around the station at the scan nearest
    ``instant``; None at night, under cloud, or with no good pixel."""

    value = _read_box(AOD_PRODUCT, "AOD", HALF_BOX, AOD_MAX_DQF, lat, lon, instant)
    return None if value is None else round(max(value, 0.0), 3)


def read_dsr_hour_mean(lat: float, lon: float, hour_start_utc: datetime) -> float | None:
    """Mean surface downward shortwave (W/m2) across all 10-min scans in ``hour_start_utc``."""

    res = _read_dsr_hour_with_meta(lat, lon, hour_start_utc)
    return None if res is None else float(res["swr_wm2"])


_READERS = {"dsr": read_dsr, "dsr_hour": read_dsr_hour_mean, "lst": read_lst, "aod": read_aod}


def _work() -> None:
    while True:
        kind, station, lat, lon, instant = _QUEUE.get()
        key = (kind, station, instant.isoformat())
        try:
            value = _READERS[kind](lat, lon, instant)
        except Exception:  # noqa: BLE001 -- asked again after MISS_RETRY_SECONDS
            value = None
        with _LOCK:
            if len(_CACHE) > MAX_CACHE:
                _CACHE.clear()
            _CACHE[key] = (time.monotonic(), value)
            _PENDING.discard(key)


def measured(station: str, lat: float, lon: float, instants: list[datetime],
             kind: str = "dsr") -> dict[str, float]:
    """instant (ISO, UTC) -> W/m2 (``kind="lst"``: skin °C; ``"aod"``: optical depth) for the instants already read; the others
    are queued for the background reader (an empty answer is re-asked after
    a while, so a scan published late still arrives)."""

    global _WORKER
    out: dict[str, float] = {}
    now = time.monotonic()
    cache_only = os.environ.get("PM_BOARD_SAT_CACHE_ONLY") == "1"
    with _LOCK:
        if not cache_only and (_WORKER is None or not _WORKER.is_alive()):
            _WORKER = threading.Thread(target=_work, name="goes-dsr-reader", daemon=True)
            _WORKER.start()
        for instant in instants:
            key = (kind, station, instant.isoformat())
            hit = _CACHE.get(key)
            if hit is not None and hit[1] is not None:
                out[key[2]] = hit[1]
                continue
            if cache_only or key in _PENDING or (hit is not None and now - hit[0] < MISS_RETRY_SECONDS):
                continue
            _PENDING.add(key)
            _QUEUE.put((kind, station, lat, lon, instant))
    return out


_PHYS_LOCK = threading.Lock()
_PHYS_QUEUE: "queue.Queue[tuple[str, float, float, datetime]]" = queue.Queue()
_PHYS_PENDING: set[tuple[str, str]] = set()
_PHYS_MISSES: dict[tuple[str, str], float] = {}
_PHYS_DONE: dict[str, dict[str, float]] | None = None
_PHYS_WORKER: threading.Thread | None = None
_PHYS_WORKERS: list[threading.Thread] = []
PHYSICAL_WORKER_COUNT = 4
SCAN_FETCH_WORKERS = 3


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _solar_elevation_deg_simple(lat: float, lon: float, at_utc: datetime) -> float:
    doy = at_utc.timetuple().tm_yday
    hour = at_utc.hour + at_utc.minute / 60.0 + at_utc.second / 3600.0
    gamma = 2.0 * math.pi / 365.0 * (doy - 1 + (hour - 12.0) / 24.0)
    decl = (
        0.006918 - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma) + 0.000907 * math.sin(2 * gamma)
    )
    eqtime = 229.18 * (
        0.000075 + 0.001868 * math.cos(gamma) - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma) - 0.040849 * math.sin(2 * gamma)
    )
    tst = (hour * 60.0 + eqtime + 4.0 * lon) % 1440.0
    ha = math.radians(tst / 4.0 - 180.0)
    lat_r = math.radians(lat)
    sin_el = math.sin(lat_r) * math.sin(decl) + math.cos(lat_r) * math.cos(decl) * math.cos(ha)
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_el))))


def _clear_sky_ghi_simple(
    lat: float,
    lon: float,
    at_utc: datetime,
    linke_turbidity: float = 3.0,
    elevation_m: float = 0.0,
) -> float:
    """Ineichen-Perez clear-sky GHI (W/m2) with optional altitude correction for partial-scan geometry scaling."""
    el_deg = _solar_elevation_deg_simple(lat, lon, at_utc)
    if el_deg <= 0.0:
        return 0.0
    cos_sza = math.sin(math.radians(el_deg))
    if cos_sza <= 0.02:
        return 0.0
    doy = at_utc.timetuple().tm_yday
    hour = at_utc.hour + at_utc.minute / 60.0 + at_utc.second / 3600.0
    gamma = 2.0 * math.pi / 365.0 * (doy - 1 + (hour - 12.0) / 24.0)
    e0 = (
        1.000110 + 0.034221 * math.cos(gamma) + 0.001280 * math.sin(gamma)
        + 0.000719 * math.cos(2 * gamma) + 0.000077 * math.sin(2 * gamma)
    )
    sza_deg = 90.0 - el_deg
    am = 1.0 / (cos_sza + 0.50572 * max(0.1, 96.07995 - sza_deg) ** -1.6364)
    h_m = max(0.0, float(elevation_m))
    if h_m == 0.0:
        ghi = 0.868 * (1361.0 * e0) * cos_sza * math.exp(-0.0387 * am * linke_turbidity) * math.exp(0.01 * am ** 1.8)
    else:
        fh1 = math.exp(-h_m / 8000.0)
        fh2 = math.exp(-h_m / 1250.0)
        cg1 = 5.09e-5 * h_m + 0.868
        cg2 = 3.92e-5 * h_m + 0.0387
        ghi = (
            cg1
            * (1361.0 * e0)
            * cos_sza
            * math.exp(-cg2 * am * (fh1 + fh2 * (linke_turbidity - 1.0)))
            * math.exp(0.01 * am ** 1.8)
        )
    return max(0.0, ghi)


def _read_dsr_scan_key(
    bucket: str,
    key: str,
    size: int,
    lat: float,
    lon: float,
    *,
    allow_low_sun_fill_zero: bool = False,
    station: str | None = None,
    scan_utc: datetime | None = None,
) -> dict[str, Any] | None:
    import h5py  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    req_started = _utc_iso(datetime.now(timezone.utc))
    url = f"https://{bucket}.s3.amazonaws.com/{key}"
    # Phase 1: inspect HDF5 projection & target chunk byte ranges (shared metadata
    # blocks are cached across stations, so stations 2..N hit memory in <2 ms).
    chunk_ranges: list[tuple[int, int]] = []
    ring_plan: dict[str, Any] | None = None
    line = col = 0
    raw = None
    fill = None
    scale = 1.0
    offset = 0.0
    with h5py.File(_RangeFile(url, size), "r") as handle:
        grid = _fixed_grid(lat, lon, handle["goes_imager_projection"])
        if grid is None:
            return None
        xs, ys, ds = handle["x"], handle["y"], handle["DSR"]
        x_off = float(xs.attrs["add_offset"][0])
        x_sc = float(xs.attrs["scale_factor"][0])
        y_off = float(ys.attrs["add_offset"][0])
        y_sc = float(ys.attrs["scale_factor"][0])
        col = round((grid[0] - x_off) / x_sc)
        line = round((grid[1] - y_off) / y_sc)
        n_y, n_x = ds.shape
        if not (HALF_BOX <= col < n_x - HALF_BOX and HALF_BOX <= line < n_y - HALF_BOX):
            return None
        ch = ds.chunks
        if station is not None and scan_utc is not None:
            try:
                from .sat_kt_ring_extractor import plan_goes_abi_ring_pixels_and_chunks  # noqa: PLC0415

                proj_var = handle["goes_imager_projection"]

                def _rc_fn(la_v: float, lo_v: float) -> tuple[int, int] | None:
                    g_v = _fixed_grid(la_v, lo_v, proj_var)
                    if g_v is None:
                        return None
                    return (round((g_v[1] - y_off) / y_sc), round((g_v[0] - x_off) / x_sc))

                ring_plan = plan_goes_abi_ring_pixels_and_chunks(
                    _rc_fn,
                    station_lat=float(lat),
                    station_lon=float(lon),
                    n_y=int(n_y),
                    n_x=int(n_x),
                    chunk_shape=(int(ch[0]), int(ch[1])) if (ch and len(ch) == 2) else None,
                    half_box=HALF_BOX,
                )
            except Exception:  # noqa: BLE001 -- passive kt_ring MUST NEVER affect live GOES DSR
                ring_plan = None
        if ch and len(ch) == 2 and hasattr(ds.id, "get_chunk_info_by_coord"):
            cy, cx = int(ch[0]), int(ch[1])
            coords = {
                ((r // cy) * cy, (c // cx) * cx)
                for r in (line - HALF_BOX, line + HALF_BOX)
                for c in (col - HALF_BOX, col + HALF_BOX)
            }
            if ring_plan is not None:
                for co in ring_plan.get("chunk_origins") or ():
                    coords.add((int(co[0]), int(co[1])))
            for coord in coords:
                try:
                    info = ds.id.get_chunk_info_by_coord(coord)
                    if info is not None and int(info.size) > 0:
                        chunk_ranges.append((int(info.byte_offset), int(info.size)))
                except Exception:  # noqa: BLE001 -- fallback to direct HDF5 read below
                    chunk_ranges.clear()
                    break
        if not chunk_ranges:
            box = (slice(line - HALF_BOX, line + HALF_BOX + 1), slice(col - HALF_BOX, col + HALF_BOX + 1))
            raw = ds[box].astype(float)
            fill = np.asarray(ds.attrs.get("_FillValue")).ravel()
            scale = float(np.asarray(ds.attrs["scale_factor"]).ravel()[0])
            offset = float(np.asarray(ds.attrs.get("add_offset", [0.0])).ravel()[0])
            if ring_plan is not None and station is not None and scan_utc is not None:
                try:
                    from .sat_kt_ring_extractor import extract_kt_ring_goes_abi_from_ds  # noqa: PLC0415
                    from .sat_kt_ring_store import record_kt_ring_batch_safe  # noqa: PLC0415

                    fv = float(fill[0]) if fill.size else None
                    ext = extract_kt_ring_goes_abi_from_ds(
                        ds,
                        ring_plan,
                        dt_utc=scan_utc,
                        scale=scale,
                        offset=offset,
                        fill_value=fv,
                        elev_m=_station_elevation_m(station),
                        half_box=HALF_BOX,
                    )
                    if ext["n_valid_cells"] > 0 or ext["kt_0"] is not None:
                        record_kt_ring_batch_safe([{
                            "station_id": station,
                            "scan_utc": scan_utc,
                            "source_id": NATIVE_SOURCE_ID,
                            "kt_0": ext["kt_0"],
                            "valid_mask_u16": ext["valid_mask_u16"],
                            "packed_bytes": ext["packed_bytes"],
                        }])
                except Exception:  # noqa: BLE001
                    pass

    # Phase 2: fetch pixel chunk bytes via HTTP Range completely OUTSIDE h5py's
    # global phil lock so all 4 GOES workers run network I/O in true parallel.
    if chunk_ranges:
        fetched_counter = [0]
        for byte_off, byte_sz in chunk_ranges:
            first_blk = byte_off // BLOCK
            last_blk = (byte_off + byte_sz - 1) // BLOCK
            _fetch_shared_blocks(url, size, first_blk, last_blk, fetched_counter=fetched_counter)
        # Phase 3: decode 5x5 box from memory-cached blocks (<2 ms under phil).
        with h5py.File(_RangeFile(url, size), "r") as handle:
            ds = handle["DSR"]
            box = (slice(line - HALF_BOX, line + HALF_BOX + 1), slice(col - HALF_BOX, col + HALF_BOX + 1))
            raw = ds[box].astype(float)
            fill = np.asarray(ds.attrs.get("_FillValue")).ravel()
            scale = float(np.asarray(ds.attrs["scale_factor"]).ravel()[0])
            offset = float(np.asarray(ds.attrs.get("add_offset", [0.0])).ravel()[0])
            if ring_plan is not None and station is not None and scan_utc is not None:
                try:
                    from .sat_kt_ring_extractor import extract_kt_ring_goes_abi_from_ds  # noqa: PLC0415
                    from .sat_kt_ring_store import record_kt_ring_batch_safe  # noqa: PLC0415

                    fv = float(fill[0]) if fill.size else None
                    ext = extract_kt_ring_goes_abi_from_ds(
                        ds,
                        ring_plan,
                        dt_utc=scan_utc,
                        scale=scale,
                        offset=offset,
                        fill_value=fv,
                        elev_m=_station_elevation_m(station),
                        half_box=HALF_BOX,
                    )
                    if ext["n_valid_cells"] > 0 or ext["kt_0"] is not None:
                        record_kt_ring_batch_safe([{
                            "station_id": station,
                            "scan_utc": scan_utc,
                            "source_id": NATIVE_SOURCE_ID,
                            "kt_0": ext["kt_0"],
                            "valid_mask_u16": ext["valid_mask_u16"],
                            "packed_bytes": ext["packed_bytes"],
                        }])
                except Exception:  # noqa: BLE001
                    pass

    assert raw is not None and fill is not None
    if fill.size:
        raw[raw == fill[0]] = np.nan
    values = raw * scale + offset
    good = values[np.isfinite(values)]
    req_completed = _utc_iso(datetime.now(timezone.utc))
    if not good.size:
        if allow_low_sun_fill_zero:
            return {
                "bucket": bucket,
                "s3_key": key,
                "s3_object_bytes": int(size),
                "grid_row": int(line),
                "grid_column": int(col),
                "valid_pixels": 0,
                "swr_wm2": 0.0,
                "request_started_at_utc": req_started,
                "response_completed_at_utc": req_completed,
            }
        return None
    return {
        "bucket": bucket,
        "s3_key": key,
        "s3_object_bytes": int(size),
        "grid_row": int(line),
        "grid_column": int(col),
        "valid_pixels": int(good.size),
        "swr_wm2": round(float(good.mean()), 1),
        "request_started_at_utc": req_started,
        "response_completed_at_utc": req_completed,
    }


def _read_dsr_box_with_meta(lat: float, lon: float, instant: datetime) -> dict[str, Any] | None:
    bucket = bucket_for(lon)
    scan = _scan_near(bucket, instant, PRODUCT)
    if scan is None:
        return None
    return _read_dsr_scan_key(bucket, scan[0], scan[1], lat, lon)


_LOW_SUN_FILL_ZERO_MAX_EL_DEG = 5.0


def _read_dsr_hour_from_bucket(
    bucket: str,
    lat: float,
    lon: float,
    start: datetime,
    *,
    is_overdue: bool,
    now_u: str,
    station: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return ``(full_meta, overdue_partial_meta)`` from ``bucket`` in a single pass."""
    scans = _list_hour_scans(bucket, start, PRODUCT)
    if not scans:
        return None, None
    has_final_scan = (scans[-1][0] - start) >= timedelta(minutes=FRAME_MINUTES[-1] - 2)
    # Inside the normal publish window, wait until all 6 scans arrive unless the
    # final :50 scan is already live and >= MIN_VALID_SCANS exist (skipped housekeeping scan).
    if not is_overdue:
        if len(scans) < MIN_VALID_SCANS:
            return None, None
        if len(scans) < len(FRAME_MINUTES) and not has_final_scan:
            return None, None

    def _one(item: tuple[datetime, str, int]) -> dict[str, Any] | None:
        sdt, key, size = item
        el = _solar_elevation_deg_simple(lat, lon, sdt + timedelta(minutes=5))
        if el <= 0.0:
            return {
                "bucket": bucket,
                "s3_key": f"solar_below_horizon/{bucket}/{sdt:%Y%m%dT%H%MZ}",
                "s3_object_bytes": 0,
                "grid_row": 0,
                "grid_column": 0,
                "valid_pixels": 0,
                "swr_wm2": 0.0,
                "scan_start_utc": _utc_iso(sdt),
                "_scan_dt": sdt,
                "request_started_at_utc": now_u,
                "response_completed_at_utc": now_u,
            }
        try:
            if station is not None:
                res = _read_dsr_scan_key(
                    bucket,
                    key,
                    size,
                    lat,
                    lon,
                    allow_low_sun_fill_zero=(el <= _LOW_SUN_FILL_ZERO_MAX_EL_DEG),
                    station=station,
                    scan_utc=sdt,
                )
            else:
                res = _read_dsr_scan_key(
                    bucket,
                    key,
                    size,
                    lat,
                    lon,
                    allow_low_sun_fill_zero=(el <= _LOW_SUN_FILL_ZERO_MAX_EL_DEG),
                )
        except Exception:  # noqa: BLE001
            return None
        if res is not None:
            res["scan_start_utc"] = _utc_iso(sdt)
            res["_scan_dt"] = sdt
        return res

    with ThreadPoolExecutor(max_workers=min(SCAN_FETCH_WORKERS, len(scans))) as pool:
        results = [r for r in pool.map(_one, scans) if r is not None]

    def _pack(mean_val: float, sdef: str) -> dict[str, Any]:
        first = next((r for r in results if int(r.get("valid_pixels") or 0) > 0), results[0])
        return {
            "bucket": bucket,
            "s3_key": f"{PRODUCT}/{start:%Y}/{start.timetuple().tm_yday:03d}/{start:%H}/hourly_6scan_mean",
            "s3_object_bytes": sum(int(r["s3_object_bytes"]) for r in results),
            "grid_row": int(first["grid_row"]),
            "grid_column": int(first["grid_column"]),
            "valid_pixels": int(round(sum(int(r["valid_pixels"]) for r in results) / len(results))),
            "scan_count": len(results),
            "sampling_definition": sdef,
            "scans": [
                {
                    "scan_start_utc": r["scan_start_utc"],
                    "s3_key": r["s3_key"],
                    "swr_wm2": r["swr_wm2"],
                    "valid_pixels": r["valid_pixels"],
                }
                for r in results
            ],
            "swr_wm2": mean_val,
            "request_started_at_utc": min(r["request_started_at_utc"] for r in results),
            "response_completed_at_utc": max(r["response_completed_at_utc"] for r in results),
        }

    if len(results) >= MIN_VALID_SCANS:
        mean_swr = round(sum(float(r["swr_wm2"]) for r in results) / len(results), 1)
        return _pack(mean_swr, "hourly_mean_of_6_abi_l2_dsrf_00_to_50_5x5_box"), None

    if not is_overdue or not results:
        return None, None
    has_measured_pixels = any(int(r.get("valid_pixels") or 0) > 0 for r in results)
    slot_mids = [start + timedelta(minutes=m + 5) for m in FRAME_MINUTES]
    if not has_measured_pixels:
        mean_slot_el = sum(_solar_elevation_deg_simple(lat, lon, mid) for mid in slot_mids) / len(slot_mids)
        if mean_slot_el > _LOW_SUN_FILL_ZERO_MAX_EL_DEG:
            return None, None
        mean_swr = 0.0
    else:
        elev_m = _station_elevation_m(station)
        swr_sum = sum(float(r["swr_wm2"]) for r in results)
        g_obs_sum = sum(
            _clear_sky_ghi_simple(lat, lon, r["_scan_dt"] + timedelta(minutes=5), elevation_m=elev_m)
            for r in results
        )
        g_all_mean = (
            sum(_clear_sky_ghi_simple(lat, lon, mid, elevation_m=elev_m) for mid in slot_mids) / len(slot_mids)
        )
        if g_obs_sum >= 5.0 and g_all_mean > 0.0:
            kt_eff = min(1.35, max(0.0, swr_sum / g_obs_sum))
            mean_swr = round(min(1500.0, max(0.0, g_all_mean * kt_eff)), 1)
        else:
            mean_swr = round(swr_sum / len(results), 1)
    return None, _pack(mean_swr, "hourly_solar_scaled_partial_abi_l2_dsrf_5x5_box")


def _read_dsr_hour_with_meta(
    lat: float,
    lon: float,
    hour_start_utc: datetime,
    *,
    station: str | None = None,
) -> dict[str, Any] | None:
    """Read all 10-minute ABI-L2-DSRF scans in ``hour_start_utc`` concurrently and average them.

    For sunrise/sunset transition hours where some 10-min frames are below the horizon
    (solar elevation <= 0 deg) or masked as _FillValue by NOAA's low-sun zenith cutoff
    (0 < elevation <= 5 deg), those frames contribute 0.0 W/m2 instead of dropping the
    whole hour below MIN_VALID_SCANS.

    When the primary GOES bucket (e.g. GOES-19) has an overdue L2 outage (< MIN_VALID_SCANS
    past ``PUBLISH_AFTER_HOUR_START + 15m``), prefer a complete (>= MIN_VALID_SCANS) real
    hourly measurement from the sibling GOES bucket (GOES-18 <-> GOES-19) if covered, before
    falling back to solar-geometry partial-hour scaling.
    """
    start = hour_start_utc.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    primary_bucket = bucket_for(lon)
    now_dt = datetime.now(timezone.utc)
    now_u = _utc_iso(now_dt)
    overdue_at = start + PUBLISH_AFTER_HOUR_START + timedelta(minutes=15)
    is_overdue = now_dt >= overdue_at

    prim_full, prim_partial = _read_dsr_hour_from_bucket(
        primary_bucket, lat, lon, start, is_overdue=is_overdue, now_u=now_u, station=station
    )
    if prim_full is not None:
        return prim_full
    if not is_overdue:
        return None

    sib_partial: dict[str, Any] | None = None
    sibling = _sibling_bucket(primary_bucket)
    if _goes_bucket_covers(sibling, lat, lon):
        sib_full, sib_partial = _read_dsr_hour_from_bucket(
            sibling, lat, lon, start, is_overdue=True, now_u=now_u, station=station
        )
        if sib_full is not None:
            sib_full["failover_from_bucket"] = primary_bucket
            return sib_full

    if prim_partial is not None:
        return prim_partial
    if sib_partial is not None:
        sib_partial["failover_from_bucket"] = primary_bucket
        return sib_partial
    return None


def capture_physical_dsr_hour(
    station: str,
    lat: float,
    lon: float,
    hour_start_utc: datetime,
    *,
    store: Any = None,
) -> dict[str, Any] | None:
    """Capture one completed UTC hour's official NOAA GOES ABI-L2-DSRF reading
    (mean of all 6x10-min scans :00..:50) and commit an immutable fact to PhysicalSourceStore."""
    st = str(station).strip().upper()
    start = hour_start_utc.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    end = start + timedelta(hours=1)
    if end > datetime.now(timezone.utc):
        return None
    middle = start + timedelta(minutes=30)
    sol_els = [_solar_elevation_deg_simple(lat, lon, start + timedelta(minutes=m + 5)) for m in FRAME_MINUTES]
    sol_el = max(sol_els)
    bucket = bucket_for(lon)

    if sol_el <= 0.0:
        now_u = _utc_iso(datetime.now(timezone.utc))
        meta = {
            "bucket": bucket,
            "s3_key": f"solar_below_horizon/{bucket}/{st}/{start:%Y%m%dT%H00Z}",
            "s3_object_bytes": 0,
            "grid_row": 0,
            "grid_column": 0,
            "valid_pixels": 0,
            "scan_count": 0,
            "swr_wm2": 0.0,
            "solar_elevation_deg": round(sol_el, 3),
            "sampling_definition": "solar_below_horizon_zero_swr",
            "request_started_at_utc": now_u,
            "response_completed_at_utc": now_u,
        }
    else:
        try:
            meta = _read_dsr_hour_with_meta(lat, lon, start, station=st)
        except TypeError:
            meta = _read_dsr_hour_with_meta(lat, lon, start)
        if meta is None:
            return None
        meta["solar_elevation_deg"] = round(sol_el, 3)
        meta.setdefault("sampling_definition", "hourly_mean_of_6_abi_l2_dsrf_00_to_50_5x5_box")

    raw_doc = {
        "schema": "noaa_goes_abi_l2_dsrf_hour_evidence_v1",
        "station_id": st,
        "latitude": float(lat),
        "longitude": float(lon),
        "valid_start_utc": _utc_iso(start),
        "valid_end_utc": _utc_iso(end),
        "scan_target_utc": _utc_iso(middle),
        **meta,
    }
    raw_bytes = json.dumps(raw_doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    from .physical_source_receipts import PhysicalSourceStore  # noqa: PLC0415

    target_store = store if store is not None else PhysicalSourceStore()
    PHYSICAL_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix="goes-dsrf-", suffix=".json", dir=PHYSICAL_CACHE_PATH.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw_bytes)
        record = target_store.commit(
            tmp_path,
            source_id=NATIVE_SOURCE_ID,
            remote_object_id=f"https://{meta['bucket']}.s3.amazonaws.com/{meta['s3_key']}",
            request_started_at_utc=meta["request_started_at_utc"],
            response_completed_at_utc=meta["response_completed_at_utc"],
            decoded_at_utc=_utc_iso(datetime.now(timezone.utc)),
            quantity={
                "time_kind": "interval_mean",
                "valid_start_utc": _utc_iso(start),
                "valid_end_utc": _utc_iso(end),
                "sampling_definition": meta["sampling_definition"],
                "variables": {"swr": {"unit": "W m-2", "statistic": "surface_downwelling_shortwave_interval_mean"}},
            },
            stations={
                st: {
                    "latitude": float(lat),
                    "longitude": float(lon),
                    "grid_row": int(meta["grid_row"]),
                    "grid_column": int(meta["grid_column"]),
                    "grid_id": f"NOAA_{meta['bucket']}_ABI_L2_DSRF_2KM",
                    "spatial_operator": "5x5_pixel_box_mean",
                }
            },
            decoded_values={st: {"swr": float(meta["swr_wm2"])}},
            decoder_version=NATIVE_DECODER_VERSION,
            source_role="physical_observation_reference",
            lineage_class="official_native",
        )
        return record
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _load_phys_done() -> dict[str, dict[str, float]]:
    global _PHYS_DONE
    if _PHYS_DONE is not None:
        return _PHYS_DONE
    try:
        doc = json.loads(PHYSICAL_CACHE_PATH.read_text(encoding="utf-8"))
        _PHYS_DONE = dict(doc.get("hours") or {}) if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        _PHYS_DONE = {}
    return _PHYS_DONE


def _persist_phys_done(done: dict[str, dict[str, float]]) -> None:
    keep = sorted(done)[-PHYSICAL_KEEP_HOURS:]
    for stale in set(done) - set(keep):
        done.pop(stale, None)
    PHYSICAL_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=PHYSICAL_CACHE_PATH.parent, prefix=PHYSICAL_CACHE_PATH.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"schema": "goes_dsrf_physical_v1", "written_at_utc": _utc_iso(datetime.now(timezone.utc)), "hours": done}, handle, sort_keys=True)
        os.replace(tmp, PHYSICAL_CACHE_PATH)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _phys_work() -> None:
    while True:
        station, lat, lon, hour_start = _PHYS_QUEUE.get()
        hkey = hour_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:00Z")
        tkey = (station, hkey)
        try:
            rec = capture_physical_dsr_hour(station, lat, lon, hour_start)
            val = float(rec["fact"]["facts"]["decoded_values"][station]["swr"]) if rec is not None else None
        except Exception:  # noqa: BLE001 -- retried after MISS_RETRY_SECONDS
            val = None
        with _PHYS_LOCK:
            _PHYS_PENDING.discard(tkey)
            if val is None:
                _PHYS_MISSES[tkey] = time.monotonic()
            else:
                done = _load_phys_done()
                done.setdefault(hkey, {})[station] = val
                _persist_phys_done(done)


def prefetch_physical_dsr(station: str, lat: float, lon: float, hour_starts_utc: list[datetime]) -> dict[str, float]:
    """Queue official NOAA GOES ABI-L2-DSRF physical captures on background threads (never blocks)."""
    global _PHYS_WORKER
    st = str(station).strip().upper()
    now = time.monotonic()
    out: dict[str, float] = {}
    with _PHYS_LOCK:
        _PHYS_WORKERS[:] = [t for t in _PHYS_WORKERS if t.is_alive()]
        while len(_PHYS_WORKERS) < PHYSICAL_WORKER_COUNT:
            t = threading.Thread(target=_phys_work, name=f"goes-dsr-physical-{len(_PHYS_WORKERS)}", daemon=True)
            t.start()
            _PHYS_WORKERS.append(t)
        _PHYS_WORKER = _PHYS_WORKERS[0]
        done = _load_phys_done()
        for hr in sorted(hour_starts_utc):
            start = hr.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
            hkey = start.strftime("%Y-%m-%dT%H:00Z")
            if st in (done.get(hkey) or {}):
                out[hkey] = done[hkey][st]
                continue
            tkey = (st, hkey)
            if tkey in _PHYS_PENDING or now - _PHYS_MISSES.get(tkey, -1e9) < MISS_RETRY_SECONDS:
                continue
            _PHYS_PENDING.add(tkey)
            _PHYS_QUEUE.put((st, float(lat), float(lon), start))
    return out
