"""Google WeatherNext 3 (``res_0p05`` station-head 2m temperature) Zarr v3 collector.

Streams only the required 49-station inner chunks (``[1, 48, 45, 45]``) directly
from ``gs://weathernext_3_0_0_statistics/zarr/predictions.zarr/res_0p05`` over
direct HTTPS (zero proxy contention, zero ``.venv`` package mutations, zero disk
writes) using:
  - ``ctypes`` -> ``/opt/homebrew/lib/libzstd.dylib`` + pure-Python Blosc1 unshuffle.
  - Headless ``launchd``-safe OAuth Bearer token via ``gcloud auth print-access-token``
    (cached 30 min in memory, auto-refreshed on HTTP 401; fails closed per cycle).
  - Exact causal ``knowable_at_utc`` from GCS sentinel object
    ``zarr/sentinels/<YYYY-MM-DDTHH>/res_0p05/success`` ``timeCreated``.
  - Every run fetches ``station_head_temperature_2m_{mean, p10, p90}`` together
    (64-member calibrated quantiles; p10 > p90 fails closed to mean-only).
  - 6-hourly cycles (``00/06/12/18Z``, 360h horizon): reads lead shards ``0`` & ``1``
    (``f001..f096``, ~57 MB/run for 3 vars) covering ``far``, ``near``, and ``lt12``.
  - Interim hourly cycles (the other 20 inits, 48h horizon, +6.46h publish lag):
    reads lead shard ``0`` (``f001..f048``, ~29 MB/run for 3 vars).
"""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import ctypes
from datetime import date, datetime, timedelta, timezone
import json
import os
import shutil
import struct
import subprocess
import threading
import time
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote

import certifi
import numpy as np
import urllib3

from .contracts import ContractError
from .pass_deadline import PassDeadlineExceeded, deadline_spent

SYSTEM_ID = "GOOGLE_WN3_0P05_STAT_MEAN"
PRODUCT_ID = "WN3_0P05"
TRANSPORT_PROVIDER_ID = "GOOGLE_GCS_WEATHERNEXT3_ZARR_V3"
EXTRACTION_VERSION = "google_wn3_0p05_station_head_v1"

BUCKET = "weathernext_3_0_0_statistics"
VAR_NAME = "station_head_temperature_2m_mean"
VAR_P10 = "station_head_temperature_2m_p10"
VAR_P90 = "station_head_temperature_2m_p90"
# Output key -> Zarr variable, fetched together for every run (same shard /
# inner-chunk layout, so one coordinate map and one tail index walk per var).
RUN_VARIABLES: tuple[tuple[str, str], ...] = (
    ("hourly_c", VAR_NAME),
    ("hourly_p10", VAR_P10),
    ("hourly_p90", VAR_P90),
)
ZARR_ROOT = "zarr/predictions.zarr/res_0p05"
BASE_INIT_UTC = datetime(2024, 1, 1, 0, tzinfo=timezone.utc)
SIX_HOURLY_CYCLES = frozenset({0, 6, 12, 18})
SIX_HOURLY_HORIZON_HOURS = 96
INTERIM_HORIZON_HOURS = 48
HISTORICAL_6H_LAG_HOURS = 9.0
HISTORICAL_INTERIM_LAG_HOURS = 7.0
SHARD_Y = 405
SHARD_X = 360
INNER_Y = 45
INNER_X = 45
INNER_T = 48
SHARD_TAIL_BYTES = 1156  # 9 * 8 * 2 * 8 bytes + 4-byte crc32c
MAX_CHUNK_BYTES = 8 * 1024 * 1024
FETCH_WORKERS = 8
TOKEN_TTL_SEC = 1800.0  # refresh every 30 min (tokens last 60 min)
DEFAULT_GCLOUD_PATH = "/Users/xiong/google-cloud-sdk/bin/gcloud"
DEFAULT_ZSTD_PATHS = (
    "/opt/homebrew/lib/libzstd.dylib",
    "/usr/local/lib/libzstd.dylib",
)

_POOL_LOCK = threading.Lock()
_ZSTD_LOCK = threading.Lock()
_TOKEN_LOCK = threading.Lock()
_COORD_LOCK = threading.Lock()
_POOL: urllib3.PoolManager | None = None
_ZSTD_LIB: Any = None
_TOKEN: str = ""
_TOKEN_TS: float = 0.0
_COORD_CACHE: tuple[np.ndarray, np.ndarray] | None = None


class WeatherNextPassDeadlineExceeded(PassDeadlineExceeded):
    """Wall-clock pass deadline expired inside a WeatherNext 3 fetch."""


def _gcloud_bin() -> str:
    found = shutil.which("gcloud")
    if found:
        return found
    env_bin = os.environ.get("PM_GCLOUD_BIN", "").strip()
    if env_bin and os.path.isfile(env_bin):
        return env_bin
    if os.path.isfile(DEFAULT_GCLOUD_PATH):
        return DEFAULT_GCLOUD_PATH
    raise ContractError("weathernext_gcloud_not_found")


def _load_zstd() -> Any:
    global _ZSTD_LIB
    if _ZSTD_LIB is not None:
        return _ZSTD_LIB
    with _ZSTD_LOCK:
        if _ZSTD_LIB is not None:
            return _ZSTD_LIB
        env_lib = os.environ.get("PM_LIBZSTD_PATH", "").strip()
        candidates = ([env_lib] if env_lib else []) + list(DEFAULT_ZSTD_PATHS)
        for path in candidates:
            if not path or not os.path.isfile(path):
                continue
            lib = ctypes.CDLL(path)
            lib.ZSTD_getFrameContentSize.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
            lib.ZSTD_getFrameContentSize.restype = ctypes.c_ulonglong
            lib.ZSTD_decompress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
            lib.ZSTD_decompress.restype = ctypes.c_size_t
            lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
            lib.ZSTD_isError.restype = ctypes.c_uint
            _ZSTD_LIB = lib
            return lib
    raise ContractError("weathernext_libzstd_unavailable")


def _zstd_decompress(data: bytes, expected_size: int | None = None, *, lib: Any = None) -> bytes:
    zstd = lib or _load_zstd()
    if expected_size is None:
        sz = int(zstd.ZSTD_getFrameContentSize(data, len(data)))
        if sz >= (1 << 63) or sz <= 0 or sz > MAX_CHUNK_BYTES:
            raise ContractError(f"weathernext_zstd_frame_size_invalid:{sz}")
        expected_size = sz
    if expected_size > MAX_CHUNK_BYTES:
        raise ContractError(f"weathernext_zstd_size_over_cap:{expected_size}")
    out = ctypes.create_string_buffer(expected_size)
    ret = int(zstd.ZSTD_decompress(out, expected_size, data, len(data)))
    if zstd.ZSTD_isError(ret):
        raise ContractError(f"weathernext_zstd_decompress_failed:{ret}")
    return out.raw[:ret]


def blosc1_decompress(buf: bytes, *, lib: Any = None) -> bytes:
    """Decode a Blosc1 (zstd + optional byte-shuffle/split) inner chunk into raw bytes."""

    if len(buf) < 16:
        raise ContractError("weathernext_blosc_header_short")
    _ver, _verlz, flags, typesize, nbytes, blocksize, _cbytes = struct.unpack_from("<BBBBIII", buf, 0)
    if nbytes <= 0 or nbytes > MAX_CHUNK_BYTES or typesize <= 0:
        raise ContractError(f"weathernext_blosc_header_invalid:{nbytes}:{typesize}")
    if flags & 0x04:
        raise ContractError("weathernext_blosc_bitshuffle_unsupported")
    memcpyed = bool(flags & 0x02)
    if memcpyed:
        return buf[16 : 16 + nbytes]
    dosplit = not (flags & 0x10)
    shuffled = bool(flags & 0x01)
    nblocks = (nbytes + blocksize - 1) // blocksize
    bstarts = struct.unpack_from(f"<{nblocks}I", buf, 16)
    out = bytearray(nbytes)
    for bi in range(nblocks):
        bstart = bstarts[bi]
        blk_uncomp = min(blocksize, nbytes - bi * blocksize)
        if dosplit:
            pos = bstart
            streams = []
            s_expected = blk_uncomp // typesize
            for _ in range(typesize):
                slen = struct.unpack_from("<i", buf, pos)[0]
                pos += 4
                if slen == s_expected:
                    streams.append(buf[pos : pos + slen])
                    pos += slen
                elif slen == 0:
                    streams.append(bytes(s_expected))
                else:
                    streams.append(_zstd_decompress(buf[pos : pos + slen], s_expected, lib=lib))
                    pos += slen
            if shuffled:
                arr = np.stack([np.frombuffer(st, dtype=np.uint8) for st in streams], axis=1)
                out[bi * blocksize : bi * blocksize + blk_uncomp] = arr.tobytes()
            else:
                out[bi * blocksize : bi * blocksize + blk_uncomp] = b"".join(streams)
        else:
            slen = struct.unpack_from("<i", buf, bstart)[0]
            bpos = bstart + 4
            if slen == blk_uncomp:
                raw_blk = buf[bpos : bpos + slen]
            elif slen == 0:
                raw_blk = bytes(blk_uncomp)
            else:
                raw_blk = _zstd_decompress(buf[bpos : bpos + slen], blk_uncomp, lib=lib)
            if shuffled:
                arr = np.frombuffer(raw_blk, dtype=np.uint8).reshape(typesize, -1).T
                out[bi * blocksize : bi * blocksize + blk_uncomp] = arr.tobytes()
            else:
                out[bi * blocksize : bi * blocksize + blk_uncomp] = raw_blk
    return bytes(out)


def _pool() -> urllib3.PoolManager:
    global _POOL
    if _POOL is not None:
        return _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            return _POOL
        _POOL = urllib3.PoolManager(
            num_pools=4,
            maxsize=24,
            cert_reqs="CERT_REQUIRED",
            ca_certs=certifi.where(),
            timeout=urllib3.Timeout(connect=10.0, read=35.0),
            retries=urllib3.Retry(total=3, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504)),
        )
        return _POOL


def close_client() -> None:
    global _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            _POOL.clear()
            _POOL = None


def get_access_token(
    *,
    force: bool = False,
    token_cmd: Callable[[], str] | None = None,
) -> str:
    """Return a cached OAuth Bearer token (refreshed every 30 min or on forced 401 retry)."""

    global _TOKEN, _TOKEN_TS
    now = time.monotonic()
    if not force and _TOKEN and (now - _TOKEN_TS) < TOKEN_TTL_SEC:
        return _TOKEN
    with _TOKEN_LOCK:
        now = time.monotonic()
        if not force and _TOKEN and (now - _TOKEN_TS) < TOKEN_TTL_SEC:
            return _TOKEN
        if token_cmd is not None:
            tok = str(token_cmd()).strip()
        else:
            gcloud = _gcloud_bin()
            try:
                tok = subprocess.check_output(
                    [gcloud, "auth", "print-access-token"],
                    text=True,
                    stderr=subprocess.PIPE,
                    timeout=20.0,
                ).strip()
            except Exception as exc:  # noqa: BLE001
                raise ContractError(f"weathernext_auth_failed:{type(exc).__name__}") from exc
        if not tok:
            raise ContractError("weathernext_auth_empty_token")
        _TOKEN = tok
        _TOKEN_TS = time.monotonic()
        return _TOKEN


def _clear_token_cache() -> None:
    global _TOKEN, _TOKEN_TS
    with _TOKEN_LOCK:
        _TOKEN = ""
        _TOKEN_TS = 0.0


def _gcs_request(
    obj: str,
    *,
    alt_media: bool = True,
    byte_range: str | None = None,
    token_fn: Callable[..., str] | None = None,
    request_fn: Callable[..., Any] | None = None,
) -> tuple[int, bytes]:
    if deadline_spent():
        raise WeatherNextPassDeadlineExceeded("weathernext_pass_deadline_exceeded")
    suffix = "?alt=media" if alt_media else ""
    url = f"https://storage.googleapis.com/storage/v1/b/{BUCKET}/o/{quote(obj, safe='')}{suffix}"
    get_tok = token_fn or get_access_token
    req = request_fn or _pool().request
    for attempt in range(2):
        if deadline_spent():
            raise WeatherNextPassDeadlineExceeded("weathernext_pass_deadline_exceeded")
        tok = get_tok(force=(attempt > 0))
        headers = {"Authorization": f"Bearer {tok}"}
        if byte_range:
            headers["Range"] = byte_range
        resp = req("GET", url, headers=headers)
        status = int(getattr(resp, "status", getattr(resp, "status_code", 0)))
        data = bytes(getattr(resp, "data", getattr(resp, "content", b"")))
        if status == 401 and attempt == 0:
            continue
        return status, data
    return 401, b""


def sentinel_object(run_init: datetime) -> str:
    stamp = run_init.astimezone(timezone.utc)
    return f"zarr/sentinels/{stamp:%Y-%m-%dT%H}/res_0p05/success"


def sentinel_time_created(
    run_init: datetime,
    *,
    token_fn: Callable[..., str] | None = None,
    request_fn: Callable[..., Any] | None = None,
) -> datetime | None:
    """Return exact GCS sentinel ``timeCreated`` (UTC) if this init is ready, else ``None``."""

    status, data = _gcs_request(
        sentinel_object(run_init),
        alt_media=False,
        token_fn=token_fn,
        request_fn=request_fn,
    )
    if status != 200 or not data:
        return None
    try:
        meta = json.loads(data.decode("utf-8"))
        tc = str(meta.get("timeCreated") or "").strip()
        if not tc:
            return None
        return datetime.fromisoformat(tc.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:  # noqa: BLE001
        return None


def run_published(
    run_init: datetime,
    *,
    token_fn: Callable[..., str] | None = None,
    request_fn: Callable[..., Any] | None = None,
) -> bool:
    """One lightweight GCS sentinel metadata check: is this init ready?"""

    try:
        return sentinel_time_created(run_init, token_fn=token_fn, request_fn=request_fn) is not None
    except ContractError:
        return False


def _load_coords(
    *,
    token_fn: Callable[..., str] | None = None,
    request_fn: Callable[..., Any] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    global _COORD_CACHE
    if _COORD_CACHE is not None:
        return _COORD_CACHE
    with _COORD_LOCK:
        if _COORD_CACHE is not None:
            return _COORD_CACHE
        st_lat, raw_lat = _gcs_request(
            f"{ZARR_ROOT}/lat/c/0", alt_media=True, token_fn=token_fn, request_fn=request_fn,
        )
        st_lon, raw_lon = _gcs_request(
            f"{ZARR_ROOT}/lon/c/0", alt_media=True, token_fn=token_fn, request_fn=request_fn,
        )
        if st_lat != 200 or st_lon != 200:
            raise ContractError(f"weathernext_coords_unavailable:{st_lat}:{st_lon}")
        lat = np.frombuffer(_zstd_decompress(raw_lat), dtype="<f4").copy()
        lon = np.frombuffer(_zstd_decompress(raw_lon), dtype="<f4").copy()
        _COORD_CACHE = (lat, lon)
        return _COORD_CACHE


def horizon_hours_for(run_init: datetime) -> int:
    hour = run_init.astimezone(timezone.utc).hour
    return SIX_HOURLY_HORIZON_HOURS if hour in SIX_HOURLY_CYCLES else INTERIM_HORIZON_HOURS


def local_day_steps(
    *, run_init: datetime, event_date: date, utc_offset_hours: int,
    settlement_timezone: str | None = None,
) -> list[int]:
    """Forecast hours (1..horizon) of ``run_init`` falling inside the station's local calendar day."""

    from zoneinfo import ZoneInfo  # noqa: PLC0415

    stamp = run_init.astimezone(timezone.utc)
    if settlement_timezone:
        zone = ZoneInfo(settlement_timezone)
        start_utc = datetime.combine(event_date, datetime.min.time(), tzinfo=zone).astimezone(timezone.utc)
        end_utc = (datetime.combine(event_date, datetime.min.time(), tzinfo=zone) + timedelta(days=1)).astimezone(timezone.utc)
    else:
        start_utc = datetime.combine(event_date, datetime.min.time(), tzinfo=timezone.utc) - timedelta(hours=utc_offset_hours)
        end_utc = start_utc + timedelta(days=1)
    max_step = horizon_hours_for(stamp)
    return [
        step for step in range(1, max_step + 1)
        if start_utc <= stamp + timedelta(hours=step) < end_utc
    ]


def shard_object_path(run_init: datetime, lead_shard: int, sy: int, sx: int, *, var: str = VAR_NAME) -> str:
    stamp = run_init.astimezone(timezone.utc)
    t_idx = int((stamp - BASE_INIT_UTC).total_seconds() // 3600)
    if t_idx < 0:
        raise ContractError("weathernext_init_before_epoch")
    return f"{ZARR_ROOT}/{var}/c/{t_idx}/{int(lead_shard)}/{int(sy)}/{int(sx)}"


def fetch_run_for_targets(
    *,
    run_init: datetime,
    targets: Sequence[Mapping[str, Any]],
    token_fn: Callable[..., str] | None = None,
    request_fn: Callable[..., Any] | None = None,
    coords_fn: Callable[[], tuple[np.ndarray, np.ndarray]] | None = None,
    sentinel_fn: Callable[[datetime], datetime | None] | None = None,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Fetch WeatherNext 3 ``res_0p05`` hourly mean + p10 + p90 curves for ``targets`` (zero disk writes).

    Reads lead shard ``0`` (``f001..f048``) and, when 6-hourly targets need
    steps ``49..96``, lead shard ``1`` (``f049..f096``) of every variable in
    ``RUN_VARIABLES`` in one parallel pass.  Fails closed (returns ``{}``)
    when the sentinel is absent or auth/decoding of the mean fails for this
    run; a station-day whose p10/p90 are missing or crossed (p10 > p90)
    carries the mean only (no ``hourly_p10`` / ``hourly_p90`` keys).
    """

    stamp = run_init.astimezone(timezone.utc)
    wanted: dict[tuple[str, str], list[int]] = {}
    for target in targets:
        key = (str(target["station_id"]).upper(), target["event_date"].isoformat())
        wanted[key] = local_day_steps(
            run_init=stamp,
            event_date=target["event_date"],
            utc_offset_hours=int(target.get("utc_offset_hours", 0)),
            settlement_timezone=str(target.get("settlement_timezone") or "") or None,
        )
    union = sorted({step for steps in wanted.values() for step in steps})
    if not union:
        return {}

    # 1. Confirm sentinel readiness and capture exact causal timeCreated.
    get_sent = sentinel_fn or (lambda dt: sentinel_time_created(dt, token_fn=token_fn, request_fn=request_fn))
    try:
        sent_dt = get_sent(stamp)
    except ContractError:
        return {}
    if sent_dt is None:
        return {}

    # 2. Load 0.05-deg lat/lon coordinate arrays and map each target station to shard/inner cell.
    get_coords = coords_fn or (lambda: _load_coords(token_fn=token_fn, request_fn=request_fn))
    try:
        lat_arr, lon_arr = get_coords()
    except ContractError:
        return {}

    stations: dict[str, tuple[float, float]] = {}
    for target in targets:
        stations.setdefault(
            str(target["station_id"]).upper(),
            (float(target["latitude"]), float(target["longitude"])),
        )
    shard_inner_sts: dict[tuple[int, int], dict[tuple[int, int], list[tuple[str, int, int]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for st, (la, lo) in sorted(stations.items()):
        j = int(np.argmin(np.abs(lat_arr - la)))
        i = int(np.argmin(np.abs(lon_arr - (lo % 360.0))))
        sy, sx = j // SHARD_Y, i // SHARD_X
        iy, ix = (j % SHARD_Y) // INNER_Y, (i % SHARD_X) // INNER_X
        ly, lx = (j % SHARD_Y) % INNER_Y, (i % SHARD_X) % INNER_X
        shard_inner_sts[(sy, sx)][(iy, ix)].append((st, ly, lx))

    lead_shards = sorted({(step - 1) // INNER_T for step in union})
    shard_keys = [
        (var, ls, sy, sx)
        for _key, var in RUN_VARIABLES
        for ls in lead_shards
        for (sy, sx) in sorted(shard_inner_sts)
    ]

    # 3. Fetch shard tail indices (1,156 B each) in parallel.
    def _fetch_idx(item: tuple[str, int, int, int]) -> tuple[tuple[str, int, int, int], np.ndarray | None]:
        var, ls, sy, sx = item
        obj = shard_object_path(stamp, ls, sy, sx, var=var)
        status, raw = _gcs_request(
            obj, alt_media=True, byte_range=f"bytes=-{SHARD_TAIL_BYTES}",
            token_fn=token_fn, request_fn=request_fn,
        )
        if status not in (200, 206) or len(raw) < SHARD_TAIL_BYTES:
            return item, None
        idx_arr = np.frombuffer(raw[-SHARD_TAIL_BYTES:-4], dtype="<u8").reshape(
            SHARD_Y // INNER_Y, SHARD_X // INNER_X, 2
        )
        return item, idx_arr

    idx_map: dict[tuple[str, int, int, int], np.ndarray] = {}
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
        for key_s, idx_arr in pool.map(_fetch_idx, shard_keys):
            if idx_arr is not None:
                idx_map[key_s] = idx_arr

        # 4. Fetch & decode required inner chunks of every variable in parallel.
        chunk_jobs: list[tuple[str, int, str, int, int, list[tuple[str, int, int]]]] = []
        for _key, var in RUN_VARIABLES:
            for ls in lead_shards:
                for (sy, sx), inners in sorted(shard_inner_sts.items()):
                    idx_arr = idx_map.get((var, ls, sy, sx))
                    if idx_arr is None:
                        continue
                    obj = shard_object_path(stamp, ls, sy, sx, var=var)
                    for (iy, ix), st_list in sorted(inners.items()):
                        off, nlen = int(idx_arr[iy, ix, 0]), int(idx_arr[iy, ix, 1])
                        if off == 0xFFFFFFFFFFFFFFFF or nlen <= 0 or nlen > MAX_CHUNK_BYTES:
                            continue
                        chunk_jobs.append((var, ls, obj, off, nlen, st_list))

        def _fetch_chunk(
            job: tuple[str, int, str, int, int, list[tuple[str, int, int]]],
        ) -> tuple[str, int, dict[str, list[float]]]:
            var, ls, obj, off, nlen, st_list = job
            status, raw = _gcs_request(
                obj, alt_media=True, byte_range=f"bytes={off}-{off + nlen - 1}",
                token_fn=token_fn, request_fn=request_fn,
            )
            if status not in (200, 206) or len(raw) != nlen:
                return var, ls, {}
            dec = blosc1_decompress(raw)
            arr = np.frombuffer(dec, dtype="<f4").reshape(INNER_T, INNER_Y, INNER_X)
            out_st: dict[str, list[float]] = {}
            for st, ly, lx in st_list:
                vals = arr[:, ly, lx] - 273.15
                out_st[st] = [float(v) for v in vals]
            del arr, dec, raw
            return var, ls, out_st

        by_var_step: dict[str, dict[int, dict[str, float]]] = {
            var: defaultdict(dict) for _key, var in RUN_VARIABLES
        }
        futs = [pool.submit(_fetch_chunk, j) for j in chunk_jobs]
        for fut in as_completed(futs):
            var, ls, out_st = fut.result()
            for st, vals in out_st.items():
                for h_idx, val_c in enumerate(vals):
                    if np.isfinite(val_c) and -70.0 < val_c < 65.0:
                        step = ls * INNER_T + h_idx + 1
                        by_var_step[var][step][st] = round(val_c, 3)

    by_step = by_var_step[VAR_NAME]
    if not by_step:
        return {}

    source_url = (
        f"gs://{BUCKET}/{ZARR_ROOT}/{VAR_NAME}"
        f"#init={stamp:%Y-%m-%dT%H}Z&horizon={horizon_hours_for(stamp)}h"
    )
    # Causal knowable_at: exact sentinel timeCreated when 0 < lag <= 24h;
    # otherwise conservative cycle-appropriate fallback (9h 6-hourly / 7h interim).
    lag_h = (sent_dt - stamp).total_seconds() / 3600.0
    if 0.0 < lag_h <= 24.0:
        knowable_dt = sent_dt
    else:
        fb_h = HISTORICAL_6H_LAG_HOURS if stamp.hour in SIX_HOURLY_CYCLES else HISTORICAL_INTERIM_LAG_HOURS
        knowable_dt = stamp + timedelta(hours=fb_h)

    results: dict[tuple[str, str], dict[str, Any]] = {}
    by_p10 = by_var_step[VAR_P10]
    by_p90 = by_var_step[VAR_P90]
    for key, steps in wanted.items():
        st_u = key[0]
        curve = {step: by_step[step][st_u] for step in steps if step in by_step and st_u in by_step[step]}
        if not curve:
            continue
        entry: dict[str, Any] = {
            "hourly_c": curve,
            "hours_wanted": len(steps),
            "source_url": source_url,
            "knowable_at": knowable_dt,
        }
        p10 = {step: by_p10[step][st_u] for step in curve if step in by_p10 and st_u in by_p10[step]}
        p90 = {step: by_p90[step][st_u] for step in curve if step in by_p90 and st_u in by_p90[step]}
        # Quantiles ride along only when they cover every mean step and never cross.
        if (
            len(p10) == len(curve) and len(p90) == len(curve)
            and all(p10[s] <= p90[s] + 1e-6 for s in curve)
        ):
            entry["hourly_p10"] = p10
            entry["hourly_p90"] = p90
        results[key] = entry
    return results


__all__ = [
    "BUCKET",
    "EXTRACTION_VERSION",
    "PRODUCT_ID",
    "SYSTEM_ID",
    "TRANSPORT_PROVIDER_ID",
    "VAR_NAME",
    "VAR_P10",
    "VAR_P90",
    "RUN_VARIABLES",
    "WeatherNextPassDeadlineExceeded",
    "blosc1_decompress",
    "close_client",
    "fetch_run_for_targets",
    "get_access_token",
    "horizon_hours_for",
    "local_day_steps",
    "run_published",
    "sentinel_object",
    "sentinel_time_created",
    "shard_object_path",
]
