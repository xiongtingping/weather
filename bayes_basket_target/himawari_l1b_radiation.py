"""Measured surface shortwave for East Asia stations derived from official NOAA AWS
Himawari-9 AHI Level-1b visible reflectance (Band 2, 0.51 um, 1 km) via Heliosat-2.

Fallback source when JAXA P-Tree L3 SWR is unavailable (user ruling 2026-12-08):
- Upstream: ``https://noaa-himawari9.s3.amazonaws.com/AHI-L1b-FLDK/`` (anonymous public
  NOAA Open Data Dissemination bucket, ~15 min latency after 10-min scan).
- Coverage: all 8 East Asia stations outside EUMETSAT IODC coverage
  (``ZBAA, ZSQD, ZSPD, RCSS, RPLL, RKSI, RKPK, RJTT``) using only 3 zonal HSD segments
  (``S0210``, ``S0310``, ``S0410``, ~26 MB compressed per scan).
- Preceding-hour mean ``[HH:00Z, (HH+1):00Z]`` is the arithmetic mean of all 6 scans
  ``[HH:00Z, HH:10Z, HH:20Z, HH:30Z, HH:40Z, HH:50Z]`` (``MIN_VALID_FRAMES = 4``).
- Strict causal OOS validation vs official JAXA P-Tree L3 SWR (train 2026-11-12..14,
  blind OOS 2026-11-15..18, 15 APAC stations, N=548): ``V3_RAY_GLOB_AM`` (0.51 um Rayleigh
  path-reflectance subtraction + two-way transmittance + global RHO_G_SURF=0.1258 +
  elevation-corrected Ineichen + 3-param airmass Kc + cos_sza<=0.10 grazing guardrail):
  Bias +1.98 W/m2 (+0.66%), MAE 34.9 W/m2, RMSE 49.4 W/m2, r=0.9701; clear-sky el<25 deg
  cold drift cut 85% (-6.77% -> -1.03%) and 5-15 deg cut 81% (-13.18% -> -2.52%).
- Commits immutable ``official_native`` multi-station hourly facts (explicitly tagged
  ``NOAA_HIMAWARI9_L1B_HELIOSAT`` / ``himawari_l1b_b02_heliosat_6scan_mean_v1``) to
  ``PhysicalSourceStore`` on a dedicated background thread (never blocks callers,
  never writes SSOT).
"""

from __future__ import annotations

import bz2
from concurrent.futures import ThreadPoolExecutor
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import queue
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
BUCKET = "noaa-himawari9"
BASE_URL = f"https://{BUCKET}.s3.amazonaws.com"

NATIVE_PRODUCT = "himawari_l1b_heliosat_v1"
NATIVE_SOURCE_ID = "NOAA_HIMAWARI9_L1B_HELIOSAT"
NATIVE_DECODER_VERSION = "himawari_l1b_b02_heliosat_6scan_mean_v1"
LABEL = "Himawari-9 L1b 物理反演（NOAA AWS）"
VIA = "NOAA AWS Himawari-9 L1b（Heliosat-2 六帧全取均值），整点后约 10–15 分钟"

EAST_ASIA_STATIONS: tuple[str, ...] = (
    "ZBAA", "ZSQD", "ZSPD", "RCSS", "RPLL", "RKSI", "RKPK", "RJTT",
    "ZUUU", "ZUCK", "ZHHH", "ZGGG", "ZGSZ", "WMKK", "WSSS", "NZWN",
)
SEG_STATIONS: dict[str, tuple[str, ...]] = {
    "S0210": ("ZBAA", "ZSQD", "RKSI", "RKPK", "RJTT"),
    "S0310": ("ZSPD", "RCSS", "ZUUU", "ZUCK", "ZHHH", "ZGGG", "ZGSZ"),
    "S0410": ("RPLL",),
    "S0510": ("WMKK", "WSSS"),
    "S0910": ("NZWN",),
}

# V3_RAY_GLOB_AM physical calibration (4 global constants, 0 station albedo DOF, net -13 params):
# 0.51 um finite-optical-depth Rayleigh path reflectance + two-way transmittance + single snow-free
# land albedo RHO_G_SURF (immune to overcast-train poisoning) + elevation-corrected Ineichen GHI
# + 3-param airmass-corrected Kc + cos_sza <= 0.10 (el <= 5.74 deg) grazing guardrail.
CALIBRATION_VERSION = "v3_ray_glob_am"
HIMAWARI_SUB_LON_DEG = 140.7
R_EARTH_KM = 6371.0
R_SAT_KM = 42164.0
TAU_RAYLEIGH_B02_SEA = (
    0.008569 * (0.51 ** -4) * (1.0 + 0.0113 * (0.51 ** -2) + 0.00013 * (0.51 ** -4))
)
RHO_G_SURF = 0.1258
RHO_CLOUD = 0.82
LINKE_TURBIDITY = 3.2
KC_SLOPE = 0.7996
KC_INTERCEPT = 0.1866
KC_AIRMASS_COEF = 0.0278
MIN_COS_SZA = 0.10
TERRAIN_PATH = ROOT / "data" / "runtime" / "listing_forecast_f_terrain_v1.json"
_STATION_ELEV_CACHE: dict[str, float] | None = None

FRAME_MINUTES: tuple[int, ...] = (0, 10, 20, 30, 40, 50)
MIN_VALID_FRAMES = 4
PUBLISH_AFTER_FRAME = timedelta(minutes=12, seconds=30)
PUBLISH_AFTER_HOUR_START = timedelta(minutes=62, seconds=30)
PARTIAL_SEGMENT_GRACE = timedelta(seconds=90)
FRAME_FETCH_CONCURRENCY = 3

CACHE_PATH = ROOT / "data" / "runtime" / "himawari_l1b_heliosat_v1.json"
CACHE_SCHEMA = "himawari_l1b_heliosat_v1"
KEEP_HOURS = 96
MAX_SEG_BZ2_BYTES = 20 * 1024 * 1024
MAX_SEG_RAW_BYTES = 32 * 1024 * 1024
MIN_FREE_BYTES = 2 * 1024 ** 3
MAX_RSS_BYTES = 1024 ** 3
RESIDENT_MAX_RSS_BYTES = 4 * 1024 ** 3
CONNECT_TIMEOUT_SECONDS = 10.0
REQUEST_TIMEOUT_SECONDS = 30.0
MAX_ATTEMPT_WALL_SECONDS = 45.0
PROXY_STICKY_SECONDS = 1800.0
MISS_RETRY_SECONDS = 25.0

_LOCK = threading.Lock()
_LOCAL = threading.local()
_STATE: dict[str, Any] | None = None
_STATE_MTIME_NS: int | None = None
_SIDECAR_FRAMES: dict[str, dict[str, float | None]] = {}
_SIDECAR_MTIME_NS: int | None = None
_SIDECAR_PATH_SEEN: Path | None = None
LIVE_SIDECAR_FILENAME = "seb_bsm_himawari_l1b_live_frames_v1.json"
LIVE_SIDECAR_SCHEMA = "seb_bsm_himawari_l1b_live_frames_v1"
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


def _segment_url(dt_utc: datetime, seg: str) -> str:
    u = dt_utc.astimezone(timezone.utc)
    return (
        f"{BASE_URL}/AHI-L1b-FLDK/{u:%Y/%m/%d/%H%M}/"
        f"HS_H09_{u:%Y%m%d_%H%M}_B02_FLDK_R10_{seg}.DAT.bz2"
    )


def solar_geometry(lat_deg: float, lon_deg: float, dt_utc: datetime) -> tuple[float, float]:
    """Return (cos_sza, earth_sun_factor_e0) using Spencer (1971)."""
    u = dt_utc.astimezone(timezone.utc)
    doy = u.timetuple().tm_yday
    hour_utc = u.hour + u.minute / 60.0 + u.second / 3600.0
    g = 2.0 * math.pi * (doy - 1 + (hour_utc - 12.0) / 24.0) / 365.0
    e0 = (
        1.000110
        + 0.034221 * math.cos(g)
        + 0.001280 * math.sin(g)
        + 0.000719 * math.cos(2 * g)
        + 0.000077 * math.sin(2 * g)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(g)
        + 0.070257 * math.sin(g)
        - 0.006758 * math.cos(2 * g)
        + 0.000907 * math.sin(2 * g)
        - 0.002697 * math.cos(3 * g)
        + 0.001480 * math.sin(3 * g)
    )
    eqtime_min = 229.18 * (
        0.000075
        + 0.001868 * math.cos(g)
        - 0.032077 * math.sin(g)
        - 0.014615 * math.cos(2 * g)
        - 0.040849 * math.sin(2 * g)
    )
    tst_min = (hour_utc * 60.0 + eqtime_min + 4.0 * lon_deg) % 1440.0
    ha = math.radians(tst_min / 4.0 - 180.0)
    lat = math.radians(lat_deg)
    cos_sza = math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(ha)
    return cos_sza, e0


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


def himawari_viewing_geometry(
    lat_deg: float, lon_deg: float, dt_utc: datetime
) -> tuple[float, float, float, float]:
    """Return ``(cos_sza, e0, cos_vza, cos_scat_angle)`` for Himawari-9 (0N, 140.7E)."""
    u = dt_utc.astimezone(timezone.utc)
    doy = u.timetuple().tm_yday
    hour_utc = u.hour + u.minute / 60.0 + u.second / 3600.0
    g = 2.0 * math.pi * (doy - 1 + (hour_utc - 12.0) / 24.0) / 365.0
    e0 = (
        1.000110
        + 0.034221 * math.cos(g)
        + 0.001280 * math.sin(g)
        + 0.000719 * math.cos(2 * g)
        + 0.000077 * math.sin(2 * g)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(g)
        + 0.070257 * math.sin(g)
        - 0.006758 * math.cos(2 * g)
        + 0.000907 * math.sin(2 * g)
        - 0.002697 * math.cos(3 * g)
        + 0.001480 * math.sin(3 * g)
    )
    eqtime_min = 229.18 * (
        0.000075
        + 0.001868 * math.cos(g)
        - 0.032077 * math.sin(g)
        - 0.014615 * math.cos(2 * g)
        - 0.040849 * math.sin(2 * g)
    )
    tst_min = (hour_utc * 60.0 + eqtime_min + 4.0 * lon_deg) % 1440.0
    ha = math.radians(tst_min / 4.0 - 180.0)
    lat_r = math.radians(lat_deg)
    cos_sza = math.sin(lat_r) * math.sin(decl) + math.cos(lat_r) * math.cos(decl) * math.cos(ha)

    dlon_r = math.radians(lon_deg - HIMAWARI_SUB_LON_DEG)
    cos_psi = math.cos(lat_r) * math.cos(dlon_r)
    sin_psi = math.sqrt(max(0.0, 1.0 - cos_psi * cos_psi))
    rad_c = R_SAT_KM * cos_psi - R_EARTH_KM
    tan_c = R_SAT_KM * sin_psi
    dist = math.hypot(rad_c, tan_c)
    cos_vza = max(0.05, rad_c / max(dist, 1e-6))

    s_e = -math.cos(decl) * math.sin(ha)
    s_n = math.sin(decl) * math.cos(lat_r) - math.cos(decl) * math.sin(lat_r) * math.cos(ha)
    s_u = cos_sza
    v_e = (-R_SAT_KM * math.sin(dlon_r)) / max(dist, 1e-6)
    v_n = (-R_SAT_KM * math.sin(lat_r) * math.cos(dlon_r)) / max(dist, 1e-6)
    v_u = cos_vza
    cos_theta = max(-1.0, min(1.0, -(s_e * v_e + s_n * v_n + s_u * v_u)))
    return cos_sza, e0, cos_vza, cos_theta


def rayleigh_correct_b02_albedo(
    alb_mean: float,
    cos_sza: float,
    cos_vza: float,
    cos_scat_angle: float,
    elevation_m: float = 0.0,
) -> tuple[float, float, float]:
    """Finite-optical-depth 0.51 um Rayleigh path-reflectance & two-way transmittance correction.

    Returns ``(rho_surf, rho_ray_exact, t_two_way)``.
    """
    rho_toa = float(alb_mean) / max(float(cos_sza), 0.05)
    tau_r = TAU_RAYLEIGH_B02_SEA * math.exp(-max(0.0, float(elevation_m)) / 8000.0)
    p_r = 0.75 * (1.0 + float(cos_scat_angle) * float(cos_scat_angle))
    inv_ms = 1.0 / max(float(cos_sza), 0.08)
    inv_mv = 1.0 / max(float(cos_vza), 0.15)
    m_tot = tau_r * (inv_ms + inv_mv)
    finite_od = (1.0 - math.exp(-m_tot)) / max(m_tot, 1e-6)
    rho_ray_exact = (tau_r * p_r) / (4.0 * max(float(cos_sza), 0.08) * max(float(cos_vza), 0.15)) * finite_od
    t_two_way = math.exp(-0.5 * m_tot)
    rho_surf = (rho_toa - rho_ray_exact) / max(t_two_way, 0.35)
    return rho_surf, rho_ray_exact, t_two_way


def clear_sky_ghi_ineichen(
    cos_sza: float,
    e0: float,
    linke_turbidity: float = LINKE_TURBIDITY,
    elevation_m: float = 0.0,
) -> float:
    """Ineichen-Perez (2002) clear-sky GHI (W/m2) with optional altitude correction.

    At ``elevation_m == 0.0`` (default), matches the sea-level formula bit-for-bit.
    """
    if cos_sza <= 0.02:
        return 0.0
    i0 = 1361.0 * e0
    sza_deg = math.degrees(math.acos(min(1.0, max(-1.0, cos_sza))))
    am = 1.0 / (cos_sza + 0.50572 * max(0.1, 96.07995 - sza_deg) ** -1.6364)
    h_m = max(0.0, float(elevation_m))
    if h_m == 0.0:
        ghi = 0.868 * i0 * cos_sza * math.exp(-0.0387 * am * linke_turbidity) * math.exp(0.01 * am ** 1.8)
    else:
        fh1 = math.exp(-h_m / 8000.0)
        fh2 = math.exp(-h_m / 1250.0)
        cg1 = 5.09e-5 * h_m + 0.868
        cg2 = 3.92e-5 * h_m + 0.0387
        ghi = (
            cg1
            * i0
            * cos_sza
            * math.exp(-cg2 * am * (fh1 + fh2 * (linke_turbidity - 1.0)))
            * math.exp(0.01 * am ** 1.8)
        )
    return max(0.0, ghi)


def heliosat_kc(cloud_index: float) -> float:
    """Standard Heliosat-2 cloud index -> clear-sky index Kc."""
    if cloud_index < -0.2:
        return 1.2
    if cloud_index < 0.8:
        return 1.0 - cloud_index
    if cloud_index < 1.1:
        return 2.0667 - 3.6667 * cloud_index + 1.6667 * cloud_index * cloud_index
    return 0.05


def invert_heliosat_swr(
    station_id: str,
    alb_mean: float,
    lat_deg: float,
    lon_deg: float,
    scan_utc: datetime,
    *,
    elevation_m: float | None = None,
) -> float:
    """Invert Himawari-9 B02 solar-uncorrected albedo to surface downward shortwave (W/m2).

    Uses ``V3_RAY_GLOB_AM``: 0.51 um Rayleigh atmospheric path correction + global snow-free
    surface albedo ``RHO_G_SURF`` + elevation-corrected Ineichen clear-sky GHI + 3-parameter
    airmass-corrected ``Kc``, with ``cos_sza <= MIN_COS_SZA`` (0.10, el <= 5.74 deg) guardrail.
    """
    if not math.isfinite(float(alb_mean)):
        return 0.0
    cos_sza, e0, cos_vza, cos_theta = himawari_viewing_geometry(lat_deg, lon_deg, scan_utc)
    if cos_sza <= MIN_COS_SZA:
        return 0.0
    elev = _station_elevation_m(station_id) if elevation_m is None else max(0.0, float(elevation_m))
    rho_surf, _, _ = rayleigh_correct_b02_albedo(float(alb_mean), cos_sza, cos_vza, cos_theta, elev)
    n = (rho_surf - RHO_G_SURF) / (RHO_CLOUD - RHO_G_SURF)
    kc = heliosat_kc(n)
    am_term = 1.0 / max(cos_sza, 0.15) - 1.0
    kc_cal = max(0.0, KC_SLOPE * kc + KC_INTERCEPT + KC_AIRMASS_COEF * am_term)
    ghi_clr = clear_sky_ghi_ineichen(cos_sza, e0, LINKE_TURBIDITY, elevation_m=elev)
    swr = kc_cal * ghi_clr
    if not math.isfinite(swr) or swr < 0.0:
        return 0.0
    return round(min(swr, 1500.0), 2)


def _is_station_night(station_id: str, scan_utc: datetime) -> bool:
    c = station_coordinates(station_id)
    cos_sza, _ = solar_geometry(float(c["latitude"]), float(c["longitude"]), scan_utc)
    return cos_sza <= MIN_COS_SZA


def _is_hour_pure_night(stations: tuple[str, ...], hour_start_utc: datetime) -> bool:
    for m in FRAME_MINUTES:
        fdt = hour_start_utc + timedelta(minutes=m)
        for sid in stations:
            if not _is_station_night(sid, fdt):
                return False
    return True


def _client(route: str):
    import certifi  # noqa: PLC0415
    import httpx  # noqa: PLC0415

    key = "client_" + route
    client = getattr(_LOCAL, key, None)
    if client is None:
        client = httpx.Client(
            verify=certifi.where(),
            trust_env=(route == "proxy"),
            timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
            headers={"User-Agent": "weather-himawari-l1b/1.0"},
        )
        setattr(_LOCAL, key, client)
    return client


def _http_get(url: str, *, max_bytes: int = MAX_SEG_BZ2_BYTES) -> tuple[bytes, dict[str, str]]:
    global _PREFER_PROXY_UNTIL
    last_err: Exception | None = None
    now_mono = time.monotonic()
    routes = ("proxy", "direct") if now_mono < _PREFER_PROXY_UNTIL else ("direct", "proxy")
    direct_failed = False
    for route in routes:
        deadline = time.monotonic() + MAX_ATTEMPT_WALL_SECONDS
        try:
            with _client(route).stream("GET", url) as resp:
                if resp.status_code == 404:
                    raise FileNotFoundError(f"himawari_l1b_not_found:{url}")
                if resp.status_code != 200:
                    last_err = RuntimeError(f"himawari_l1b_http_{resp.status_code}")
                    if route == "direct":
                        direct_failed = True
                    continue
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_bytes():
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"himawari_l1b_attempt_wall_timeout:{route}")
                    total += len(chunk)
                    if total > max_bytes:
                        raise RuntimeError("himawari_l1b_response_byte_cap")
                    chunks.append(chunk)
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                if route == "proxy" and direct_failed:
                    _PREFER_PROXY_UNTIL = time.monotonic() + PROXY_STICKY_SECONDS
                return b"".join(chunks), hdrs
        except FileNotFoundError:
            raise
        except Exception as exc:  # noqa: BLE001
            if route == "direct":
                direct_failed = True
            last_err = exc
    raise RuntimeError(f"himawari_l1b_fetch_failed:{type(last_err).__name__ if last_err else 'unknown'}:{last_err}")


def decode_hsd_segment(
    raw_bytes: bytes,
    *,
    stations: tuple[str, ...],
    scan_utc: datetime,
) -> tuple[dict[str, float | None], dict[str, dict[str, Any]]]:
    """Decode one decompressed Himawari-9 B02 HSD segment and invert SWR for stations in it."""
    if len(raw_bytes) > MAX_SEG_RAW_BYTES:
        raise ValueError("himawari_l1b_raw_byte_cap")
    pos = 0
    blocks: dict[int, bytes] = {}
    for i in range(1, 12):
        if pos + 3 > len(raw_bytes):
            raise ValueError("himawari_l1b_truncated_header")
        bnum, blen = struct.unpack_from("<BH", raw_bytes, pos)
        if bnum != i or pos + blen > len(raw_bytes):
            raise ValueError(f"himawari_l1b_bad_block:{bnum}!={i}")
        blocks[i] = raw_bytes[pos : pos + blen]
        pos += blen
    _, n_cols, n_lines = struct.unpack_from("<HHH", blocks[2], 3)
    expected = n_lines * n_cols * 2
    if pos + expected > len(raw_bytes):
        raise ValueError("himawari_l1b_truncated_data")
    sub_lon, cfac, lfac, coff, loff, rs, req, rpol = struct.unpack_from("<dLLffddd", blocks[3], 3)
    _, _, _, err_val, out_val, gain, const = struct.unpack_from("<HdHHHdd", blocks[5], 3)
    c_prime = struct.unpack_from("<d", blocks[5], 35)[0]
    _, _, first_line = struct.unpack_from("<BBH", blocks[7], 3)

    data = np.frombuffer(raw_bytes, dtype="<u2", offset=pos, count=n_lines * n_cols).reshape(n_lines, n_cols)
    e2 = 1.0 - (rpol / req) ** 2
    lon0 = math.radians(sub_lon)

    values: dict[str, float | None] = {}
    grid_meta: dict[str, dict[str, Any]] = {}
    for sid in stations:
        c = station_coordinates(sid)
        lat_deg, lon_deg = float(c["latitude"]), float(c["longitude"])
        if _is_station_night(sid, scan_utc):
            values[sid] = 0.0
            grid_meta[sid] = {
                "latitude": lat_deg,
                "longitude": lon_deg,
                "spatial_operator": "solar_below_horizon_zero_swr",
            }
            continue
        phi, lam = math.radians(lat_deg), math.radians(lon_deg)
        phi_c = math.atan((1.0 - e2) * math.tan(phi))
        rc = rpol / math.sqrt(1.0 - e2 * math.cos(phi_c) ** 2)
        sx = rs - rc * math.cos(phi_c) * math.cos(lam - lon0)
        sy = -rc * math.cos(phi_c) * math.sin(lam - lon0)
        sz = rc * math.sin(phi_c)
        x = math.degrees(math.atan(-sy / sx))
        y = math.degrees(math.asin(-sz / math.sqrt(sx * sx + sy * sy + sz * sz)))
        col = coff + x * (2.0 ** -16) * cfac
        line = loff + y * (2.0 ** -16) * lfac
        li = int(round(line)) - first_line
        ci = int(round(col)) - 1
        if not (2 <= li < n_lines - 2 and 2 <= ci < n_cols - 2):
            values[sid] = None
            continue
        box = data[li - 2 : li + 3, ci - 2 : ci + 3]
        good = box[(box != err_val) & (box != out_val)]
        if good.size == 0:
            values[sid] = None
            continue
        alb_mean = float(((good.astype(np.float64) * gain + const) * c_prime).mean())
        swr = invert_heliosat_swr(sid, alb_mean, lat_deg, lon_deg, scan_utc)
        values[sid] = swr
        grid_meta[sid] = {
            "latitude": lat_deg,
            "longitude": lon_deg,
            "grid_row": int(round(line)),
            "grid_column": int(round(col)),
            "valid_pixels": int(good.size),
            "b02_albedo_mean": round(alb_mean, 5),
            "spatial_operator": "5x5_1km_b02_heliosat2_v1",
            "calibration_version": CALIBRATION_VERSION,
        }
    try:
        from .sat_kt_ring_extractor import extract_kt_ring_himawari_hsd  # noqa: PLC0415
        from .sat_kt_ring_store import record_kt_ring_batch_safe  # noqa: PLC0415

        ring_rows: list[dict[str, Any]] = []
        for sid, gm in grid_meta.items():
            if gm.get("spatial_operator") == "solar_below_horizon_zero_swr":
                continue
            lat_d = float(gm["latitude"])
            lon_d = float(gm["longitude"])
            elev_m = float(_station_elevation_m(sid)) if "_station_elevation_m" in globals() else 0.0

            def _inv_fn(alb_v: float, la_v: float, lo_v: float, dt_v: datetime, _sid: str = sid) -> float | None:
                return invert_heliosat_swr(_sid, alb_v, la_v, lo_v, dt_v)

            ext = extract_kt_ring_himawari_hsd(
                data,
                first_line=int(first_line),
                coff=float(coff),
                loff=float(loff),
                cfac=float(cfac),
                lfac=float(lfac),
                gain=float(gain),
                const=float(const),
                c_prime=float(c_prime),
                err_val=int(err_val),
                out_val=int(out_val),
                invert_swr_fn=_inv_fn,
                station_lat=lat_d,
                station_lon=lon_d,
                dt_utc=scan_utc,
                elev_m=elev_m,
                half_box=2,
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
    except Exception:  # noqa: BLE001 -- passive kt_ring MUST NEVER affect live Himawari L1b SWR
        pass
    return values, grid_meta


def _rss_limit_bytes() -> int:
    return RESIDENT_MAX_RSS_BYTES if os.environ.get("PM_TARGET_PRODUCTION_WRITER") == "1" else MAX_RSS_BYTES


def fetch_frame(
    dt_utc: datetime,
    *,
    stations: tuple[str, ...] = EAST_ASIA_STATIONS,
    fetcher: Callable[..., tuple[bytes, dict[str, str]]] = _http_get,
) -> dict[str, Any]:
    """Fetch only the daytime HSD segments needed for ``stations`` at ``dt_utc``."""
    assert_process_memory_budget(projected_bytes=96 * 1024 ** 2, limit=_rss_limit_bytes())
    station_set = set(stations)
    values: dict[str, float | None] = {}
    grid_meta: dict[str, dict[str, Any]] = {}
    seg_records: list[dict[str, Any]] = []
    req_started: str | None = None
    resp_completed: str | None = None
    missing_any = False

    seg_tasks: list[tuple[str, tuple[str, ...], str]] = []
    for seg, seg_sts in SEG_STATIONS.items():
        active = tuple(s for s in seg_sts if s in station_set)
        if not active:
            continue
        if all(_is_station_night(s, dt_utc) for s in active):
            for s in active:
                c = station_coordinates(s)
                values[s] = 0.0
                grid_meta[s] = {
                    "latitude": float(c["latitude"]),
                    "longitude": float(c["longitude"]),
                    "spatial_operator": "solar_below_horizon_zero_swr",
                }
            continue
        seg_tasks.append((seg, active, _segment_url(dt_utc, seg)))

    def _run_seg(task: tuple[str, tuple[str, ...], str]):
        seg, active, url = task
        started = _utc_iso(datetime.now(timezone.utc))
        bz2_bytes, headers = fetcher(url, max_bytes=MAX_SEG_BZ2_BYTES)
        completed = _utc_iso(datetime.now(timezone.utc))
        raw_bytes = bz2.decompress(bz2_bytes)
        seg_vals, seg_meta = decode_hsd_segment(raw_bytes, stations=active, scan_utc=dt_utc)
        rec = {
            "segment": seg,
            "url": url,
            "bz2_bytes": len(bz2_bytes),
            "bz2_sha256": hashlib.sha256(bz2_bytes).hexdigest(),
            "last_modified": headers.get("last-modified"),
        }
        del raw_bytes, bz2_bytes
        return started, completed, seg_vals, seg_meta, rec

    missing_segments: list[str] = []
    failed_segments: list[str] = []
    last_seg_err: Exception | None = None

    if len(seg_tasks) <= 1:
        seg_results = []
        for task in seg_tasks:
            try:
                seg_results.append(_run_seg(task))
            except FileNotFoundError:
                missing_any = True
                missing_segments.append(task[0])
            except Exception as exc:  # noqa: BLE001
                failed_segments.append(task[0])
                last_seg_err = exc
    else:
        seg_results = []
        with ThreadPoolExecutor(max_workers=min(4, len(seg_tasks))) as pool:
            futs = [(task[0], pool.submit(_run_seg, task)) for task in seg_tasks]
            for seg_name, fut in futs:
                try:
                    seg_results.append(fut.result())
                except FileNotFoundError:
                    missing_any = True
                    missing_segments.append(seg_name)
                except Exception as exc:  # noqa: BLE001
                    failed_segments.append(seg_name)
                    last_seg_err = exc

    for started, completed, seg_vals, seg_meta, rec in seg_results:
        if req_started is None or started < req_started:
            req_started = started
        if resp_completed is None or completed > resp_completed:
            resp_completed = completed
        values.update(seg_vals)
        grid_meta.update(seg_meta)
        seg_records.append(rec)

    if not seg_records and seg_tasks:
        if missing_any and not failed_segments:
            raise FileNotFoundError(f"himawari_l1b_frame_missing:{_scan_key(dt_utc)}")
        if last_seg_err is not None:
            raise last_seg_err
        if missing_any:
            raise FileNotFoundError(f"himawari_l1b_frame_missing:{_scan_key(dt_utc)}")
    now_u = _utc_iso(datetime.now(timezone.utc))
    return {
        "scan_utc": _scan_key(dt_utc),
        "segments": seg_records,
        "missing_segments": missing_segments,
        "failed_segments": failed_segments,
        "request_started_at_utc": req_started or now_u,
        "response_completed_at_utc": resp_completed or now_u,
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


def _load_sidecar_frames() -> dict[str, dict[str, float | None]]:
    """Read-only view of ``seb_bsm`` live 10-min L1b sidecar frames to avoid
    downloading the same S3 HSD segments twice across processes."""
    global _SIDECAR_FRAMES, _SIDECAR_MTIME_NS, _SIDECAR_PATH_SEEN
    sidecar_path = CACHE_PATH.parent / LIVE_SIDECAR_FILENAME
    try:
        mtime_ns = sidecar_path.stat().st_mtime_ns
    except OSError:
        _SIDECAR_FRAMES = {}
        _SIDECAR_MTIME_NS = None
        _SIDECAR_PATH_SEEN = sidecar_path
        return {}
    if _SIDECAR_PATH_SEEN == sidecar_path and mtime_ns == _SIDECAR_MTIME_NS:
        return _SIDECAR_FRAMES
    parsed_frames: dict[str, dict[str, float | None]] = {}
    try:
        doc = json.loads(sidecar_path.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and doc.get("schema") == LIVE_SIDECAR_SCHEMA:
            raw_frames = doc.get("frames")
            if isinstance(raw_frames, dict):
                for skey, row in raw_frames.items():
                    if not isinstance(row, dict):
                        continue
                    cleaned = {
                        str(st): float(val)
                        for st, val in row.items()
                        if val is not None
                    }
                    if cleaned:
                        parsed_frames[str(skey)] = cleaned
    except (OSError, ValueError, TypeError):
        parsed_frames = {}
    _SIDECAR_FRAMES = parsed_frames
    _SIDECAR_MTIME_NS = mtime_ns
    _SIDECAR_PATH_SEEN = sidecar_path
    return _SIDECAR_FRAMES


def _merged_cached_frames(state: dict[str, Any]) -> dict[str, dict[str, float | None]]:
    """Merge read-only live sidecar frames underneath resident ``state['frames']``."""
    sidecar = _load_sidecar_frames()
    own = state.get("frames") or {}
    if not sidecar:
        return dict(own)
    merged: dict[str, dict[str, float | None]] = {}
    for skey in set(sidecar) | set(own):
        row: dict[str, float | None] = {}
        sc_row = sidecar.get(skey)
        if isinstance(sc_row, dict):
            row.update(sc_row)
        own_row = own.get(skey)
        if isinstance(own_row, dict):
            for st, val in own_row.items():
                if val is not None or st not in row:
                    row[st] = val
        if row:
            merged[skey] = row
    return merged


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
    state["committed"] = sorted({k for k in state.get("committed", []) if k >= cutoff_h})
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(CACHE_PATH.parent).free < MIN_FREE_BYTES:
        return
    payload = json.dumps(
        {
            "schema": CACHE_SCHEMA,
            "written_at_utc": _utc_iso(datetime.now(timezone.utc)),
            "hours": state["hours"],
            "frames": state["frames"],
            "committed": state["committed"],
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    fd, tmp_path = tempfile.mkstemp(prefix=".himawari-l1b-", suffix=".tmp", dir=CACHE_PATH.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_path, CACHE_PATH)
        _STATE_MTIME_NS = CACHE_PATH.stat().st_mtime_ns
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def capture_physical_hour(
    hour_start_utc: datetime,
    *,
    stations: tuple[str, ...] = EAST_ASIA_STATIONS,
    store: Any | None = None,
    fetcher: Callable[..., tuple[bytes, dict[str, str]]] = _http_get,
    cached_frames: dict[str, dict[str, float | None]] | None = None,
) -> dict[str, Any] | None:
    """Capture one completed UTC hour (3x20-min scans :10/:30/:50) of Himawari-9 L1b
    Heliosat-2 SWR and commit an immutable ``official_native`` multi-station fact."""
    start = hour_start_utc.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    end = start + timedelta(hours=1)
    now_dt = datetime.now(timezone.utc)
    if end > now_dt:
        return None

    per_station_pts: dict[str, list[tuple[int, float]]] = {sid: [] for sid in stations}
    frame_records: list[dict[str, Any]] = []
    stations_meta: dict[str, dict[str, Any]] = {}
    missing_scans: list[str] = []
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
                "grid_id": "NOAA_HIMAWARI9_AHI_B02_1KM_HELIOSAT",
                "spatial_operator": "solar_below_horizon_zero_swr",
            }
            decoded_values[sid] = {"swr": 0.0}
        sampling_def = "solar_below_horizon_zero_swr"
    else:
        uncached_slots: list[tuple[int, datetime, str, dict[str, float | None] | None, tuple[str, ...]]] = []
        for m in FRAME_MINUTES:
            fdt = start + timedelta(minutes=m)
            skey = _scan_key(fdt)
            cached_vals = (
                cached_frames[skey]
                if (cached_frames is not None and skey in cached_frames and isinstance(cached_frames[skey], dict))
                else None
            )
            missing_stations = (
                tuple(sid for sid in stations if sid not in cached_vals)
                if cached_vals is not None
                else stations
            )
            if cached_vals is not None and not missing_stations:
                frame_records.append({"scan_utc": skey, "from_cache": True})
                for sid in stations:
                    v = cached_vals.get(sid)
                    if v is not None:
                        per_station_pts[sid].append((m, float(v)))
                continue
            uncached_slots.append((m, fdt, skey, cached_vals, missing_stations))

        def _fetch_slot(slot: tuple[int, datetime, str, dict[str, float | None] | None, tuple[str, ...]]):
            m_val, fdt, skey, cached_vals, missing_stations = slot
            try:
                return m_val, fdt, skey, cached_vals, fetch_frame(fdt, stations=missing_stations, fetcher=fetcher), False, None
            except FileNotFoundError:
                return m_val, fdt, skey, cached_vals, None, True, None
            except Exception as exc:  # noqa: BLE001
                return m_val, fdt, skey, cached_vals, None, False, exc

        if fetcher is _http_get and len(uncached_slots) > 1:
            workers = min(FRAME_FETCH_CONCURRENCY, len(uncached_slots))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="hima-l1b-frame") as pool:
                fetched_slots = list(pool.map(_fetch_slot, uncached_slots))
        else:
            fetched_slots = [_fetch_slot(slot) for slot in uncached_slots]

        errored_scans: list[str] = []
        partial_segment_scans: list[str] = []
        last_slot_err: Exception | None = None
        for m, _fdt, skey, cached_vals, fres, is_missing, slot_err in fetched_slots:
            if is_missing or slot_err is not None or fres is None:
                if cached_vals:
                    partial_segment_scans.append(skey)
                    frame_records.append({"scan_utc": skey, "from_cache_partial": True})
                    for sid in stations:
                        v = cached_vals.get(sid)
                        if v is not None:
                            per_station_pts[sid].append((m, float(v)))
                elif is_missing:
                    missing_scans.append(skey)
                else:
                    errored_scans.append(skey)
                    if slot_err is not None:
                        last_slot_err = slot_err
                continue
            if req_started is None or fres["request_started_at_utc"] < req_started:
                req_started = fres["request_started_at_utc"]
            if resp_completed is None or fres["response_completed_at_utc"] > resp_completed:
                resp_completed = fres["response_completed_at_utc"]
            merged_vals = dict(cached_vals) if cached_vals is not None else {}
            merged_vals.update(fres["values"])
            newly_decoded_frames[skey] = merged_vals
            if fres.get("missing_segments") or fres.get("failed_segments"):
                partial_segment_scans.append(skey)
            frame_records.append({
                "scan_utc": skey,
                "segments": fres["segments"],
                **({"from_cache_partial": True} if cached_vals is not None else {}),
            })
            for sid, gm in (fres.get("grid_meta") or {}).items():
                stations_meta[sid] = {
                    **gm,
                    "grid_id": "NOAA_HIMAWARI9_AHI_B02_1KM_HELIOSAT",
                }
            for sid in stations:
                v = merged_vals.get(sid)
                if v is not None:
                    per_station_pts[sid].append((m, float(v)))

        if errored_scans and not frame_records and not newly_decoded_frames and last_slot_err is not None:
            raise last_slot_err

        last_frame_dt = start + timedelta(minutes=FRAME_MINUTES[-1])
        is_overdue = now_dt >= (last_frame_dt + PUBLISH_AFTER_FRAME + timedelta(minutes=25))
        present_scans = [str(r.get("scan_utc") or "") for r in frame_records if r.get("scan_utc")]
        latest_present_scan = max(present_scans) if present_scans else ""
        # If every missing scan is strictly older than an already-published later scan
        # (e.g. Himawari-9 daily 02:40Z housekeeping skip once 02:50Z is already live)
        # and enough frames are available (>= MIN_VALID_FRAMES), commit immediately
        # instead of stalling 25 minutes past the publication grace window.
        only_skipped_earlier_scans = bool(
            missing_scans
            and not errored_scans
            and latest_present_scan
            and all(ms < latest_present_scan for ms in missing_scans)
            and len(present_scans) >= MIN_VALID_FRAMES
        )
        # Wait briefly (up to PARTIAL_SEGMENT_GRACE = 90s after :02:30) when sequential
        # S3 segment uploads (e.g. S0410/S0910) or a transient segment error leave a scan
        # incomplete; save all decoded frames so retry fetches only the lagging segment.
        if (
            partial_segment_scans
            and now_dt < last_frame_dt + PUBLISH_AFTER_FRAME + PARTIAL_SEGMENT_GRACE
        ):
            return {
                "status": "waiting_frames",
                "missing_scans": sorted(set(missing_scans + errored_scans + partial_segment_scans)),
                "newly_decoded_frames": newly_decoded_frames,
            }
        if (
            (errored_scans or (missing_scans and not only_skipped_earlier_scans))
            and not is_overdue
        ):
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
            elif all(_is_station_night(sid, start + timedelta(minutes=m)) for m in FRAME_MINUTES):
                decoded_values[sid] = {"swr": 0.0}
            elif is_overdue and missing_scans and not errored_scans and pts:
                c = station_coordinates(sid)
                slat, slon = float(c["latitude"]), float(c["longitude"])
                elev_m = _station_elevation_m(sid)

                def _g_at(m_min: int) -> float:
                    csz, e0 = solar_geometry(slat, slon, start + timedelta(minutes=m_min))
                    return clear_sky_ghi_ineichen(csz, e0, LINKE_TURBIDITY, elevation_m=elev_m)

                swr_sum = sum(v for _, v in pts)
                g_obs_sum = sum(_g_at(m) for m, _ in pts)
                g_all_mean = sum(_g_at(m) for m in FRAME_MINUTES) / len(FRAME_MINUTES)
                if g_obs_sum >= 5.0 and g_all_mean > 0.0:
                    kt_eff = min(1.35, max(0.0, swr_sum / g_obs_sum))
                    scaled = round(min(1500.0, max(0.0, g_all_mean * kt_eff)), 2)
                else:
                    scaled = round(swr_sum / len(pts), 2)
                decoded_values[sid] = {"swr": scaled}
                used_solar_scaled = True
        if not decoded_values:
            return None
        for sid in decoded_values:
            if sid not in stations_meta:
                c = station_coordinates(sid)
                stations_meta[sid] = {
                    "latitude": float(c["latitude"]),
                    "longitude": float(c["longitude"]),
                    "grid_id": "NOAA_HIMAWARI9_AHI_B02_1KM_HELIOSAT",
                    "spatial_operator": "5x5_1km_b02_heliosat2_v1",
                }
        now_u = _utc_iso(datetime.now(timezone.utc))
        req_started = req_started or now_u
        resp_completed = resp_completed or now_u
        sampling_def = (
            "hourly_solar_scaled_partial_6_b02_scans_00_to_50_heliosat2_v1"
            if used_solar_scaled
            else "hourly_mean_of_6_b02_scans_00_to_50_heliosat2_v1"
        )

    raw_doc = {
        "schema": "himawari_l1b_heliosat_hour_evidence_v1",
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
    fd, tmp_path = tempfile.mkstemp(prefix="himawari-l1b-", suffix=".json", dir=CACHE_PATH.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw_bytes)
        record = target_store.commit(
            tmp_path,
            source_id=NATIVE_SOURCE_ID,
            remote_object_id=f"{BASE_URL}/AHI-L1b-FLDK/hourly_heliosat_v1/{start:%Y%m%dT%H00Z}",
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
            "hour_key": _hour_key(start),
            "fact_key_sha256": record["fact"]["fact_key_sha256"],
            "values": {sid: decoded_values[sid]["swr"] for sid in decoded_values},
            "newly_decoded_frames": newly_decoded_frames,
        }
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _work() -> None:
    while True:
        _tier, _prio, _seq, kind, target_dt = _QUEUE.get()
        if kind == "SCAN":
            skey = _scan_key(target_dt)
            try:
                with _LOCK:
                    state = _load_state()
                    merged_frames = _merged_cached_frames(state)
                    cached_row = merged_frames.get(skey)
                    missing_sts = (
                        tuple(sid for sid in EAST_ASIA_STATIONS if sid not in cached_row or cached_row.get(sid) is None)
                        if isinstance(cached_row, dict)
                        else EAST_ASIA_STATIONS
                    )
                    if not missing_sts and isinstance(cached_row, dict):
                        own_row = (state.get("frames") or {}).get(skey)
                        if not (isinstance(own_row, dict) and all(own_row.get(sid) is not None for sid in EAST_ASIA_STATIONS)):
                            prev_row = dict(own_row or {}) if isinstance(own_row, dict) else {}
                            prev_row.update(cached_row)
                            state["frames"][skey] = prev_row
                            _persist_state(state)
                        continue
                partial_scan = False
                if all(_is_station_night(sid, target_dt) for sid in missing_sts):
                    vals: dict[str, float | None] | None = {sid: 0.0 for sid in missing_sts}
                else:
                    fres = fetch_frame(target_dt, stations=missing_sts)
                    vals = dict(fres["values"])
                    partial_scan = bool(fres.get("missing_segments") or fres.get("failed_segments"))
                with _LOCK:
                    state = _load_state()
                    if vals is not None:
                        prev_row = dict((state.get("frames") or {}).get(skey) or {})
                        if isinstance(cached_row, dict):
                            for sid, val in cached_row.items():
                                if sid not in prev_row and val is not None:
                                    prev_row[sid] = val
                        prev_row.update(vals)
                        state["frames"][skey] = prev_row
                        if partial_scan:
                            _MISSES[skey] = time.monotonic()
                        else:
                            _MISSES.pop(skey, None)
                        _persist_state(state)
                    else:
                        _MISSES[skey] = time.monotonic()
            except Exception:  # noqa: BLE001
                with _LOCK:
                    _MISSES[skey] = time.monotonic()
            finally:
                with _LOCK:
                    _PENDING_SCANS.discard(skey)
                _QUEUE.task_done()
            continue

        hour_start = target_dt
        hkey = _hour_key(hour_start)
        try:
            with _LOCK:
                state = _load_state()
                existing_row = (state.get("hours") or {}).get(hkey)
                if (
                    hkey in set(state.get("committed") or [])
                    and isinstance(existing_row, dict)
                    and all(st in existing_row for st in EAST_ASIA_STATIONS)
                ):
                    continue
                cached_frames = _merged_cached_frames(state)
            res = capture_physical_hour(hour_start, cached_frames=cached_frames)
            now_mono = time.monotonic()
            with _LOCK:
                state = _load_state()
                if isinstance(res, dict) and res.get("newly_decoded_frames"):
                    for skey, vals in res["newly_decoded_frames"].items():
                        prev_row = dict((state.get("frames") or {}).get(skey) or {})
                        prev_row.update(vals)
                        state["frames"][skey] = prev_row
                if isinstance(res, dict) and res.get("status") == "committed":
                    state["hours"][hkey] = res["values"]
                    if hkey not in state["committed"]:
                        state["committed"].append(hkey)
                    _MISSES.pop(hkey, None)
                    _STATUS["last_read_at_utc"] = _utc_iso(datetime.now(timezone.utc))
                    _STATUS["last_error"] = None
                    _persist_state(state)
                else:
                    if isinstance(res, dict) and res.get("newly_decoded_frames"):
                        _persist_state(state)
                    _MISSES[hkey] = now_mono
        except Exception as exc:  # noqa: BLE001
            with _LOCK:
                _MISSES[hkey] = time.monotonic()
                _STATUS["last_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        finally:
            with _LOCK:
                _PENDING_HOURS.discard(hkey)
            _QUEUE.task_done()


def _ensure_worker() -> None:
    global _WORKER
    if _WORKER is None or not _WORKER.is_alive():
        _WORKER = threading.Thread(target=_work, name="himawari-l1b-reader", daemon=True)
        _WORKER.start()


def prefetch_physical_hours(hours_utc: list[datetime]) -> None:
    """Non-blocking enqueue of completed UTC hours for background capture + commit."""
    now_dt = datetime.now(timezone.utc)
    now_mono = time.monotonic()
    with _LOCK:
        state = _load_state()
        committed = set(state.get("committed") or [])
        hours_map = state.get("hours") or {}
        to_enqueue: list[datetime] = []
        for dt in hours_utc:
            start = dt.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
            min_ready = start + (
                timedelta(hours=1) if _is_hour_pure_night(EAST_ASIA_STATIONS, start) else PUBLISH_AFTER_HOUR_START
            )
            if min_ready > now_dt:
                continue
            hkey = _hour_key(start)
            row = hours_map.get(hkey)
            all_stations_present = isinstance(row, dict) and all(st in row for st in EAST_ASIA_STATIONS)
            if (hkey in committed and all_stations_present) or hkey in _PENDING_HOURS:
                continue
            if now_mono - _MISSES.get(hkey, -1e9) < MISS_RETRY_SECONDS:
                continue
            _PENDING_HOURS.add(hkey)
            to_enqueue.append(start)
        if to_enqueue:
            _ensure_worker()
            for start in to_enqueue:
                _QUEUE.put((0, -start.timestamp(), next(_SEQ), "HOUR", start))


def prefetch_intra_hour_scans(now_utc: datetime | None = None) -> list[str]:
    """Pre-fetch already-published 10-min scans (:00..:40) of the current UTC hour so
    the top-of-hour commit only needs to fetch the final :50 scan (~12s instead of ~3m)."""
    now_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    hour_start = now_dt.replace(minute=0, second=0, microsecond=0)
    now_mono = time.monotonic()
    queued: list[str] = []
    with _LOCK:
        state = _load_state()
        frames = _merged_cached_frames(state)
        to_enqueue: list[datetime] = []
        for m in FRAME_MINUTES[:-1]:
            fdt = hour_start + timedelta(minutes=m)
            if fdt + PUBLISH_AFTER_FRAME > now_dt:
                continue
            skey = _scan_key(fdt)
            cached = frames.get(skey)
            if isinstance(cached, dict) and all(st in cached and cached.get(st) is not None for st in EAST_ASIA_STATIONS):
                continue
            if skey in _PENDING_SCANS or now_mono - _MISSES.get(skey, -1e9) < MISS_RETRY_SECONDS:
                continue
            _PENDING_SCANS.add(skey)
            to_enqueue.append(fdt)
            queued.append(skey)
        if to_enqueue:
            _ensure_worker()
            for fdt in to_enqueue:
                _QUEUE.put((1, -fdt.timestamp(), next(_SEQ), "SCAN", fdt))
    return queued


def measured(station: str, hours_utc: list[datetime]) -> dict[str, float | None]:
    """Return cached hourly SWR values for ``station`` and enqueue missing completed hours."""
    out: dict[str, float | None] = {}
    missing: list[datetime] = []
    with _LOCK:
        state = _load_state()
        hours_map = state.get("hours") or {}
        for dt in hours_utc:
            hkey = _hour_key(dt)
            row = hours_map.get(hkey)
            if isinstance(row, dict) and station in row:
                out[hkey] = row[station]
            else:
                missing.append(dt)
    if missing:
        prefetch_physical_hours(missing)
    return out


def latest_scan(station: str) -> dict[str, Any] | None:
    """Return the most recent cached 10-min scan reading for ``station`` (if fresh <= 2h)."""
    cutoff = _scan_key(datetime.now(timezone.utc) - timedelta(hours=2))
    with _LOCK:
        state = _load_state()
        frames = state.get("frames") or {}
        for skey in sorted(frames, reverse=True):
            if skey < cutoff:
                break
            row = frames.get(skey)
            if isinstance(row, dict) and row.get(station) is not None:
                v = float(row[station])
                return {"scan_utc": skey, "sw_wm2": v, "swr_wm2": v, "read_at_utc": state.get("written_at_utc")}
    return None


def status() -> dict[str, Any]:
    with _LOCK:
        return dict(_STATUS)
