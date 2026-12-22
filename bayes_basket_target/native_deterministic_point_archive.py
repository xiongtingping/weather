"""Charter 267 (二): native deterministic global runs, 2 m temperature at points.

User ruling 2026-10-11 「接入确定性预报源」.  The benchmark cluster's first trade
on a station-day sits at the bucket of a calibrated centre of the deterministic
global models (benchmark research rounds 32-35), and it trades minutes after
listing, before the market has a mode.  The deterministic family (charter 201)
already holds AIFS Single natively and IFS 9 km / UKMO / CMA through the
aggregator relay; this module adds the deterministic runs the publishers serve
themselves, so the listing-time forecast F (charter 267 (三)) can be built from
native bytes only:

* ``IFS_HRES`` -- ECMWF IFS HRES 0.25 degree, ECMWF open data on the GCS mirror
  the AIFS lane already reads (``ifs/0p25/oper``, 00Z/06Z/12Z/18Z, 3-hourly
  steps; JSON ``.index``); cell by the run's own ``lsm``.  06Z/18Z sit in the
  same ``oper`` directory under the same names, to 144 h (measured 2026-11-07:
  the 06 日 18Z run's 49 steps landed 00:27-00:30Z, 6.5 h after init); read
  since user 2026-11-07 「接进来」 -- with 00Z/12Z only, the board's HRES
  arrow compared 12Z with 00Z while the relay's compared 18Z with 12Z.
* ``GFS`` -- NOAA GFS 0.25 degree, ``noaa-gfs-bdp-pds`` (four cycles, 3-hourly;
  wgrib2 ``.idx``); cell by the run's own ``LAND`` at f000.
* ``AIGFS`` -- NOAA's AI GFS 0.25 degree, ``noaa-nws-graphcastgfs-pds``
  (``aigfs.YYYYMMDD/HH/model/atmos/grib2/aigfs.tHHz.sfc.fFFF.grib2``, four cycles,
  6-hourly; ``.idx``); cell by GFS's ``LAND`` of the same init.
* ``GDPS`` -- ECCC GEM global 15 km, the MSC Datamart
  (``YYYYMMDD/WXO-DD/model_gdps/15km/HH/FFF/..._AirTemp_AGL-2m_LatLon0.15_PTFFFH.grib2``,
  00Z/12Z, 3-hourly, one message a file); cell by GFS's ``LAND`` of the same init.

Charter 267 补记二 (user 「接」 to ICON, UKMO and ARPEGE natively, 2026-10-11):

* ``ICON_GLOBAL`` -- DWD ICON global 13 km on its icosahedral grid, DWD open
  data (``icon/grib/HH/t_2m/icon_global_icosahedral_single-level_YYYYMMDDHH_FFF_
  T_2M.grib2.bz2``, one bz2 message a step, all four cycles read at 3-hourly steps;
  each cycle directory holds only its newest run, so nothing is backfillable).
  The grid is ``unstructured_grid``: eccodes cannot search it, so the run's own
  time-invariant ``CLAT``/``CLON``/``FR_LAND`` place every station once (the
  ``nearest_land_cell_v1`` rule on the grid's own land fraction), cached by
  point count, and each step is one ``values`` read picked at those cells.
* ``ARPEGE`` -- Meteo-France ARPEGE 0.25 degree, the PNT bucket on OVH
  (``pnt/<run>/arpege/025/SP1/arpege__025__SP1__<000H024H|025H048H|049H072H|
  073H102H>__<run>.grib2``, all four cycles; hourly to 48 h, 3-hourly after).  The
  packages carry fourteen surface fields, ~0.74 GB a run, with no index, and the
  bucket serves ~1.4 MB/s a stream (measured 10-11), so a package is never
  downloaded: it is cut into ``ARPEGE_SEGMENT_BYTES`` segments, each segment
  resynchronised to its first GRIB header and walked header by header (256
  bytes a message) in parallel, the segments proven contiguous end to end, and
  only the 2 m temperature messages are then read -- ~35 MB a run.  Cell by
  GFS's ``LAND`` of the same init (same 0.25 degree grid).
* ``UKMO_GLOBAL`` -- Met Office global 10 km, the Met Office's AWS open data
  (``met-office-atmospheric-model-data/global-deterministic-10km/<run>/<valid>-
  PT<lead>H00M-temperature_at_screen_level_max-PT01H.nc`` to 54 h, ``-PT03H``
  after; four cycles, all read, 06Z/18Z to 69 h).  Period maxima, not instants: a day's
  maximum from them misses no peak.  NetCDF4/HDF5, 128 x 128 gzip chunks, and
  the bucket serves ~50 KB/s a connection from here (measured 10-11), so a
  file is never downloaded: h5py (installed in the project venv for this,
  补记三) opens it over cached range reads only to resolve the byte address of
  the chunks holding the stations (``get_chunk_info_by_coord``); the metadata
  blocks h5py needs sit at the same offsets file after file, so they are
  prefetched in parallel from the previous file's pattern (h5py's global lock
  would serialise them otherwise); the chunks are then fetched in parallel and
  inflated here.  Cell by GFS's ``LAND`` of the same init.

Each run is read one step at a time (one ranged read or one small file), the
field decoded once for every station that wants the step and dropped -- a pass
holds one field per worker.  A day's maximum is the largest 2 m value on the
local day's steps, the same form as AIFS Single (charter 201): the instantaneous
3/6-hourly values sit below the true maximum, a standing offset the F
calibration takes.  Rows land in ``calibration_regional_point_run`` beside the
family; none is an ensemble member, none reaches P0, P0-M or P1 (charter 267
keeps them out of ``deterministic_forecast_family.FAMILY_SYSTEM_IDS``).
"""

from __future__ import annotations

import bz2
import io
import json
import math
import os
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import httpx

from .contracts import ContractError
from .network_retry import NetworkUnavailable
from .noaa_conus_archive import GridPointReader, nearest_land_points, nearest_point_kelvin  # noqa: F401
from .nwp_direct_transport import DirectFirstHttpxClient, force_proxy_enabled, resolve_fallback_proxy
from .pass_deadline import PassDeadlineExceeded, deadline_pool_map, deadline_spent

ECMWF_BASE_URL = "https://ecmwf-forecasts.s3.amazonaws.com"
ECMWF_FALLBACK_BASE_URL = "https://storage.googleapis.com/ecmwf-open-data"
GFS_BASE_URL = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
AIGFS_BASE_URL = "https://noaa-nws-graphcastgfs-pds.s3.amazonaws.com"
ECCC_BASE_URL = "https://dd.weather.gc.ca"
ECCC_FALLBACK_BASE_URL = "https://hpfx.collab.science.gc.ca"
_ECCC_FALLBACK_TTL_SEC = 600.0
_eccc_prefer_fallback_until: float = 0.0
DWD_ICON_BASE_URL = "https://opendata.dwd.de/weather/nwp/v1/m/icon/p"
ARPEGE_BASE_URL = "https://meteofrance-pnt.s3.rbx.io.cloud.ovh.net/pnt"
# ARPEGE 0.25 SP1 packages: (name, first step, last step).
ARPEGE_GROUPS = (("000H024H", 0, 24), ("025H048H", 25, 48), ("049H072H", 49, 72), ("073H102H", 73, 102))
ARPEGE_SEGMENT_BYTES = 16 * 1024 * 1024
ARPEGE_HEADER_BYTES = 256
ARPEGE_RESYNC_BYTES = 1024 * 1024
ARPEGE_MAX_MESSAGES = 4000
ARPEGE_WORKERS = 16
# GRIB2 identity of the 2 m temperature: (discipline, category, number,
# product template, first surface type, first surface value).
ARPEGE_T2M = (0, 0, 0, 0, 103, 2)
# ICON global: one bz2 message a step (~3.3 MB compressed, ~6 MB raw).
ICON_MAX_BZ2_BYTES = 12 * 1024 * 1024
ICON_MAX_MESSAGE_BYTES = 24 * 1024 * 1024
ICON_GRID_POINT_COUNTS = frozenset({2949120})
ICON_GRID_CACHE = Path(__file__).resolve().parents[1] / "data" / "runtime" / "official_nwp_sources" / "icon_global" / "grid"
UKMO_BASE_URL = "https://met-office-atmospheric-model-data.s3.eu-west-2.amazonaws.com/global-deterministic-10km"
UKMO_HOURLY_LAST_STEP = 54
# The 06Z/18Z runs' last file (measured 2026-11-07: +69 h present, +72 h absent).
UKMO_SHORT_CYCLE_LAST_STEP = 69
UKMO_BLOCK_BYTES = 64 * 1024
UKMO_MAX_FILE_BLOCKS = 64  # metadata blocks a file may pull before failing closed
UKMO_MAX_CHUNK_BYTES = 1024 * 1024
UKMO_FIELD = "air_temperature"
# Bound nested step x chunk concurrency (4 x 4 = 16 instead of 8 x 6 = 48) so
# slow Met Office S3 transfers through the local egress proxy do not exhaust
# the httpx connection pool (PoolTimeout on 2026-11-27).
UKMO_STEP_WORKERS = 4
UKMO_CHUNK_WORKERS = 4
# NOAA-OAR Global ML Weather Prediction (Microsoft Aurora IFS 0.25 deg, AWS Open Data S3).
MLWP_BASE_URL = "https://noaa-oar-mlwp-data.s3.amazonaws.com"
MLWP_MIN_FILE_BYTES = 500_000_000  # reject truncated S3 uploads (observed ~72 MB corrupt files)
MLWP_HEADER_BYTES = 262_144
MLWP_MAX_CHUNK_BYTES = 12 * 1024 * 1024
MLWP_STEP_WORKERS = 8
# D+2's afternoon at every roster station from a run issued the day before D+1.
MAX_CAPTURE_STEP = 96
FETCH_WORKERS = 4
# One GRIB message: the largest field read here (GDPS 0.15 degree, 2.9 M points)
# is about 1.3 MB; anything far above that is not a single 2 m field.
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
MAX_INDEX_BYTES = 2 * 1024 * 1024
_TIMEOUT = httpx.Timeout(60.0, connect=15.0)
_LIMITS = httpx.Limits(max_connections=128, max_keepalive_connections=64)
_ATTEMPTS = 3
_client_lock = threading.Lock()
_client_instance: httpx.Client | None = None


class NativeDeterministicPassDeadlineExceeded(PassDeadlineExceeded):
    """The pass ran out of wall clock inside a native deterministic fetch."""


@dataclass(frozen=True)
class ProductSpec:
    """Where one product's runs live and how one step is read."""

    product: str
    cycles: tuple[int, ...]
    step_hours: int
    index_kind: str  # "ecmwf_json" | "noaa_idx" | "whole_file" | "dwd_bz2" | "arpege_package" | "hdf5_chunks"
    mask: str  # "ecmwf_lsm" | "gfs_land" | "gfs_sflux_land" | "gdps_land" | "icon_fr_land" | "ukmo_10km_land"
    explicit_steps: tuple[int, ...] | None = None
    # (cycle hour, last step) for cycles the publisher runs shorter than the
    # capture reach: a step past it is never asked for (a 404 there would
    # fail the whole run), and the lane's horizon reads the same number.
    last_step_by_cycle: tuple[tuple[int, int], ...] = ()

    def steps(self, cycle_hour: int | None = None) -> list[int]:
        out = (
            list(self.explicit_steps) if self.explicit_steps is not None
            else list(range(0, MAX_CAPTURE_STEP + 1, self.step_hours))
        )
        last = dict(self.last_step_by_cycle).get(cycle_hour) if cycle_hour is not None else None
        return out if last is None else [step for step in out if step <= last]


SPECS: Mapping[str, ProductSpec] = {
    "IFS_HRES": ProductSpec("IFS_HRES", (0, 6, 12, 18), 3, "ecmwf_json", "ecmwf_lsm"),
    "GFS": ProductSpec("GFS", (0, 6, 12, 18), 3, "noaa_idx", "gfs_land"),
    "AIGFS": ProductSpec("AIGFS", (0, 6, 12, 18), 6, "noaa_idx", "gfs_land"),
    "GDPS": ProductSpec("GDPS", (0, 12), 3, "whole_file", "gdps_land"),
    # User 2026-11-07 「其他确定性预报也增加轮次」: every cycle each publisher
    # issues (measured 11-07 on the 06 日 runs).  ICON 06Z/18Z run to 120 h
    # (00Z/12Z 180 h); ARPEGE 06Z/18Z carry the same four SP1 packages to
    # 102 h; UKMO 06Z/18Z stop at 69 h (00Z/12Z past 96 h).  GDPS issues 00Z
    # and 12Z only: the Datamart has no 06/18 directory.
    "ICON_GLOBAL": ProductSpec("ICON_GLOBAL", (0, 6, 12, 18), 3, "dwd_bz2", "icon_fr_land"),
    "ARPEGE": ProductSpec("ARPEGE", (0, 6, 12, 18), 3, "arpege_package", "gfs_land"),
    # 补记三 (user 10-11 「用逐小时步取日最高温（先从 GFS 试）」): GFS's own
    # hourly files to f120, the same objects read at every hour -- a research
    # arm until the paired test rules on it.
    "GFS_HOURLY": ProductSpec("GFS_HOURLY", (0, 6, 12, 18), 1, "noaa_idx", "gfs_land"),
    # 补记六 (user 「加」 10-12): GFS on its own ~13 km Gaussian flux grid, the
    # period maximum ``TMAX:2 m`` (hourly temperature's maximum since the last
    # six-hour boundary) read every 3 h -- the station value the listing-time
    # F_v3 builds on.  Same S3 bucket, ``sfluxgrb`` files; the grid's own LAND
    # places the stations.  ~1.9 MB a message.
    "GFS_SFLUX": ProductSpec("GFS_SFLUX", (0, 6, 12, 18), 3, "noaa_idx", "gfs_sflux_land"),
    # Hourly maxima to 54 h, 3-hourly maxima after (the files the run publishes).
    "UKMO_GLOBAL": ProductSpec(
        "UKMO_GLOBAL", (0, 6, 12, 18), 3, "hdf5_chunks", "ukmo_10km_land",
        explicit_steps=tuple(range(1, UKMO_HOURLY_LAST_STEP + 1)) + tuple(range(57, MAX_CAPTURE_STEP + 1, 3)),
        last_step_by_cycle=((6, UKMO_SHORT_CYCLE_LAST_STEP), (18, UKMO_SHORT_CYCLE_LAST_STEP)),
    ),
    # 2026-12-22: NOAA-OAR / Microsoft Aurora 0.25 deg IFS-initialized AI forecast
    # (00Z/12Z, 6-hourly steps f012..f096 via HDF5 t2 chunk range-get; ~4-6 MB/run).
    "AURO_IFS": ProductSpec(
        "AURO_IFS", (0, 12), 6, "mlwp_hdf5_chunks", "ifs_0p25_lsm",
        explicit_steps=tuple(range(12, MAX_CAPTURE_STEP + 1, 6)),
    ),
}


# Products whose run is tens of MB or more over slow links: they yield to
# production when the supply watch says production's own fetches are failing.
# Proxy-heavy global deterministic products that yield when the egress proxy is
# strained.  ICON_GLOBAL connects directly to opendata.dwd.de (bypassing the
# local egress proxy), so it does not contend for proxy bandwidth.
HEAVY_PRODUCTS = frozenset({"ARPEGE", "UKMO_GLOBAL"})


def production_network_strained() -> str:
    """The supply watch's egress reading when it is fresh and red or amber
    (production's captures losing fetches to the network), else "".  A stale
    or unreadable watch says nothing and does not hold anything back."""

    try:
        from . import supply_watch  # noqa: PLC0415

        gate = supply_watch.egress_send_gate()
        if gate.get("watch") != "fresh":
            return ""
        health = str(gate.get("egress_health") or "")
    except Exception:  # noqa: BLE001 - an unreadable watch does not hold
        return ""
    return health if health in {"red", "amber"} else ""


def _utc(run_init: datetime) -> datetime:
    return run_init.astimezone(timezone.utc)


def step_url(product: str, run_init: datetime, step: int) -> str:
    """The GRIB object that carries ``product``'s 2 m field at ``step``."""

    stamp = _utc(run_init)
    step = int(step)
    if product == "IFS_HRES":
        return (
            f"{ECMWF_BASE_URL}/{stamp:%Y%m%d}/{stamp:%H}z/ifs/0p25/oper/"
            f"{stamp:%Y%m%d%H}0000-{step}h-oper-fc.grib2"
        )
    if product in ("GFS", "GFS_HOURLY"):
        return (
            f"{GFS_BASE_URL}/gfs.{stamp:%Y%m%d}/{stamp:%H}/atmos/"
            f"gfs.t{stamp:%H}z.pgrb2.0p25.f{step:03d}"
        )
    if product == "GFS_SFLUX":
        return (
            f"{GFS_BASE_URL}/gfs.{stamp:%Y%m%d}/{stamp:%H}/atmos/"
            f"gfs.t{stamp:%H}z.sfluxgrbf{step:03d}.grib2"
        )
    if product == "AIGFS":
        return (
            f"{AIGFS_BASE_URL}/aigfs.{stamp:%Y%m%d}/{stamp:%H}/model/atmos/grib2/"
            f"aigfs.t{stamp:%H}z.sfc.f{step:03d}.grib2"
        )
    if product == "GDPS":
        return (
            f"{ECCC_BASE_URL}/{stamp:%Y%m%d}/WXO-DD/model_gdps/15km/{stamp:%H}/{step:03d}/"
            f"{stamp:%Y%m%d}T{stamp:%H}Z_MSC_GDPS_AirTemp_AGL-2m_LatLon0.15_PT{step:03d}H.grib2"
        )
    if product == "ICON_GLOBAL":
        return (
            f"{DWD_ICON_BASE_URL}/T_2M/r/{stamp:%Y-%m-%dT%H:%M}/s/"
            f"PT{step:03d}H00M.grib2"
        )
    if product == "UKMO_GLOBAL":
        valid = stamp + timedelta(hours=step)
        period = "PT01H" if step <= UKMO_HOURLY_LAST_STEP else "PT03H"
        return (
            f"{UKMO_BASE_URL}/{stamp:%Y%m%dT%H%M}Z/"
            f"{valid:%Y%m%dT%H%M}Z-PT{step:04d}H00M-temperature_at_screen_level_max-{period}.nc"
        )
    if product == "ARPEGE":
        run = f"{stamp:%Y-%m-%dT%H}:00:00Z"
        return f"{ARPEGE_BASE_URL}/{run}/arpege/025/SP1/arpege__025__SP1__{arpege_group(step)}__{run}.grib2"
    if product == "AURO_IFS":
        return (
            f"{MLWP_BASE_URL}/AURO_v100_IFS/{stamp:%Y}/{stamp:%m%d}/"
            f"AURO_v100_IFS_{stamp:%Y%m%d%H}_f000_f240_06.nc"
        )
    raise ContractError("native_deterministic_product_unknown")


def arpege_group(step: int) -> str:
    """The SP1 package that carries ``step``."""

    for name, first, last in ARPEGE_GROUPS:
        if first <= int(step) <= last:
            return name
    raise ContractError("native_deterministic_arpege_step_out_of_range")


def icon_invariant_url(run_init: datetime, field: str) -> str:
    """One of the run's own time-invariant grid fields (``CLAT``/``CLON``/``FR_LAND``)."""

    stamp = _utc(run_init)
    return (
        f"{DWD_ICON_BASE_URL}/{field.upper()}/r/{stamp:%Y-%m-%dT%H:%M}/s/"
        "PT000H00M.grib2"
    )


def index_url(product: str, run_init: datetime, step: int) -> str | None:
    url = step_url(product, run_init, step)
    kind = SPECS[product].index_kind
    if kind == "ecmwf_json":
        return url[: -len(".grib2")] + ".index"
    if kind == "noaa_idx":
        return url + ".idx"
    return None


def run_directory_url(product: str, run_init: datetime) -> str:
    url = step_url(product, run_init, 0)
    return url.rsplit("/", 2 if product == "GDPS" else 1)[0] + "/"


# ---------------------------------------------------------------------------
# ARPEGE: a package's message table, without downloading the package
# ---------------------------------------------------------------------------

def parse_grib2_header(head: bytes) -> tuple[int, tuple[int, ...] | None] | None:
    """(total length, identity) of the GRIB2 message whose first bytes are ``head``.

    The identity is ``(discipline, category, number, template, surface type,
    surface value, forecast hours)`` from sections 0 and 4, or None when section
    4 lies past ``head``.  None for bytes that are not a GRIB2 message start.
    """

    if len(head) < 16 or head[:4] != b"GRIB" or head[7] != 2:
        return None
    total = struct.unpack(">Q", head[8:16])[0]
    if not 16 < total < (64 << 20):
        return None
    position = 16
    while position + 5 <= len(head):
        length = struct.unpack(">I", head[position:position + 4])[0]
        number = head[position + 4]
        if length < 5:
            return None
        if number == 4:
            section = head[position:position + length]
            if len(section) < 28:
                return total, None
            unit = section[17]
            value = struct.unpack(">I", section[18:22])[0]
            if unit == 1:
                hours = value
            elif unit == 0:
                hours = value / 60.0
            else:
                return total, None
            identity = (
                head[6], section[9], section[10], struct.unpack(">H", section[7:9])[0],
                section[22], struct.unpack(">I", section[24:28])[0], hours,
            )
            return total, identity
        position += length
    return total, None


_ARPEGE_TABLES: dict[str, list[tuple[int, int, tuple[int, ...] | None]]] = {}
_ARPEGE_LOCK = threading.Lock()


def _resync(url: str, start: int, stop: int, get: Callable[..., bytes | None]) -> int | None:
    """The first offset in [start, stop) where a GRIB2 header begins."""

    cursor = start
    while cursor < stop:
        window = get(url, {"Range": f"bytes={cursor}-{min(stop, cursor + ARPEGE_RESYNC_BYTES) + 15}"},
                     cap=ARPEGE_RESYNC_BYTES + 16)
        if not window:
            return None
        found = 0
        while True:
            found = window.find(b"GRIB", found)
            if found < 0 or cursor + found >= stop:
                break
            if parse_grib2_header(window[found:found + 16]) is not None:
                return cursor + found
            found += 1
        cursor += ARPEGE_RESYNC_BYTES
    return None


def arpege_message_table(
    url: str, *, size: int, get: Callable[..., bytes | None] | None = None,
    workers: int = ARPEGE_WORKERS,
) -> list[tuple[int, int, tuple[int, ...] | None]]:
    """Every message of one package: (offset, length, identity), in order.

    Segments are walked in parallel, each from its first header; a header
    found by resynchronising is trusted only because the table is then proven
    contiguous from byte 0 to the end -- a false match breaks the chain and the
    package fails closed.
    """

    fetch = get or _get
    starts = list(range(0, int(size), ARPEGE_SEGMENT_BYTES))

    def walk(index: int) -> list[tuple[int, int, tuple[int, ...] | None]]:
        start = starts[index]
        stop = starts[index + 1] if index + 1 < len(starts) else int(size)
        offset = 0 if start == 0 else _resync(url, start, stop, fetch)
        out: list[tuple[int, int, tuple[int, ...] | None]] = []
        while offset is not None and offset < stop:
            head = fetch(url, {"Range": f"bytes={offset}-{offset + ARPEGE_HEADER_BYTES - 1}"},
                         cap=ARPEGE_HEADER_BYTES)
            parsed = parse_grib2_header(head or b"")
            if parsed is None:
                raise ContractError("native_deterministic_arpege_header_invalid")
            out.append((offset, parsed[0], parsed[1]))
            offset += parsed[0]
            if len(out) > ARPEGE_MAX_MESSAGES:
                raise ContractError("native_deterministic_arpege_too_many_messages")
        return out

    segments = list(deadline_pool_map(max(1, int(workers)), walk, range(len(starts))))
    table = sorted({entry for segment in segments for entry in segment})
    position = 0
    for offset, length, _identity in table:
        if offset != position:
            raise ContractError("native_deterministic_arpege_table_not_contiguous")
        position = offset + length
    if position != int(size):
        raise ContractError("native_deterministic_arpege_table_not_contiguous")
    return table


def prepare_arpege(run_init: datetime, steps: Sequence[int]) -> dict[str, int]:
    """Build (once) the tables of the packages ``steps`` need; message counts."""

    groups = sorted({arpege_group(step) for step in steps})
    urls = {group: step_url("ARPEGE", run_init, next(s for s in steps if arpege_group(s) == group))
            for group in groups}

    def build(group: str) -> tuple[str, int | None]:
        url = urls[group]
        with _ARPEGE_LOCK:
            cached = _ARPEGE_TABLES.get(url)
        if cached is None:
            if deadline_spent():
                raise NativeDeterministicPassDeadlineExceeded(
                    "native_deterministic_pass_deadline_exceeded"
                )
            try:
                response = _client_for(url).head(url)
            except httpx.HTTPError as exc:
                raise NetworkUnavailable(
                    f"native_deterministic_unreachable:{type(exc).__name__}"
                ) from exc
            if response.status_code in (403, 404):
                return group, None
            if response.status_code != 200:
                raise NetworkUnavailable(
                    f"native_deterministic_unreachable:http_{response.status_code}"
                )
            # The packages share the connection budget.
            cached = arpege_message_table(
                url, size=int(response.headers["content-length"]),
                workers=max(1, ARPEGE_WORKERS // max(1, len(groups))),
            )
            with _ARPEGE_LOCK:
                if len(_ARPEGE_TABLES) >= 16:
                    _ARPEGE_TABLES.pop(next(iter(_ARPEGE_TABLES)))
                _ARPEGE_TABLES[url] = cached
        return group, len(cached)

    return {
        group: count
        for group, count in deadline_pool_map(max(1, len(groups)), build, groups)
        if count is not None
    }


def _read_arpege(run_init: datetime, step: int) -> bytes | None:
    url = step_url("ARPEGE", run_init, step)
    with _ARPEGE_LOCK:
        table = _ARPEGE_TABLES.get(url)
    if table is None:
        prepare_arpege(run_init, [step])
        with _ARPEGE_LOCK:
            table = _ARPEGE_TABLES.get(url)
    for offset, length, identity in table or ():
        if identity and identity[:6] == ARPEGE_T2M and float(identity[6]) == float(step):
            return _get(url, {"Range": f"bytes={offset}-{offset + length - 1}"}, cap=MAX_MESSAGE_BYTES)
    return None


def _read_bz2_message(url: str) -> bytes | None:
    """One DWD GRIB2 message (raw ``.grib2`` under v1/m, or legacy ``.grib2.bz2``)."""

    raw = _get(url, cap=ICON_MAX_MESSAGE_BYTES)
    if raw is None:
        return None
    if raw[:4] == b"GRIB":
        return raw
    decompressor = bz2.BZ2Decompressor()
    message = decompressor.decompress(raw, max_length=ICON_MAX_MESSAGE_BYTES)
    if not decompressor.eof:
        raise ContractError("native_deterministic_object_over_cap")
    return message


_direct_client_instance: httpx.Client | None = None


def _direct_client() -> httpx.Client:
    global _direct_client_instance
    if _direct_client_instance is None:
        with _client_lock:
            if _direct_client_instance is None:
                _direct_client_instance = httpx.Client(
                    timeout=_TIMEOUT,
                    limits=_LIMITS,
                    proxy=None,
                    trust_env=False,
                )
    return _direct_client_instance


def _client_for(url: str) -> DirectFirstHttpxClient | httpx.Client:
    return _client()


def _client() -> DirectFirstHttpxClient:
    global _client_instance
    if _client_instance is None:
        with _client_lock:
            if _client_instance is None:
                _client_instance = DirectFirstHttpxClient(
                    fallback_proxy=resolve_fallback_proxy(),
                    force_proxy=force_proxy_enabled("PM_DET_USE_PROXY"),
                    timeout=_TIMEOUT,
                    limits=_LIMITS,
                )
    return _client_instance


def close_client() -> None:
    global _client_instance, _direct_client_instance
    with _client_lock:
        if _client_instance is not None:
            _client_instance.close()
            _client_instance = None
        if _direct_client_instance is not None:
            _direct_client_instance.close()
            _direct_client_instance = None
    _clear_message_cache()


def _candidate_urls(url: str) -> tuple[str, ...]:
    """Official mirror failover (ECCC dd <-> hpfx; ECMWF AWS S3 -> GCS)."""
    if url.startswith(ECCC_BASE_URL + "/"):
        fallback = ECCC_FALLBACK_BASE_URL + url[len(ECCC_BASE_URL):]
        if time.monotonic() < _eccc_prefer_fallback_until:
            return (fallback, url)
        return (url, fallback)
    if url.startswith(ECMWF_BASE_URL + "/"):
        return (url, ECMWF_FALLBACK_BASE_URL + url[len(ECMWF_BASE_URL):])
    return (url,)


def _note_eccc_success(primary: str, used: str) -> None:
    global _eccc_prefer_fallback_until
    if used != primary and used.startswith(ECCC_FALLBACK_BASE_URL + "/"):
        _eccc_prefer_fallback_until = time.monotonic() + _ECCC_FALLBACK_TTL_SEC


def _get(url: str, headers: Mapping[str, str] | None = None, *, cap: int) -> bytes | None:
    last = "no_attempt"
    for _attempt in range(_ATTEMPTS):
        if deadline_spent():
            raise NativeDeterministicPassDeadlineExceeded(
                "native_deterministic_pass_deadline_exceeded"
            )
        for target in _candidate_urls(url):
            try:
                response = _client_for(target).get(target, headers=dict(headers or {}))
            except httpx.HTTPError as exc:
                last = f"{type(exc).__name__}: {str(exc)[:80]}"
                continue
            if response.status_code in (403, 404):
                _note_eccc_success(url, target)
                return None
            if response.status_code in (200, 206):
                body = response.content
                if len(body) > cap:
                    raise ContractError("native_deterministic_object_over_cap")
                _note_eccc_success(url, target)
                return body
            last = f"http_{response.status_code}"
    # The publisher never said whether the object exists (``network_retry``).
    raise NetworkUnavailable(f"native_deterministic_unreachable:{last}")


def parse_ecmwf_index(text: str, *, param: str) -> tuple[int, int] | None:
    """(offset, length) of the surface message ``param`` in an ECMWF JSON index."""

    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get("param") == param and item.get("levtype") == "sfc":
            return int(item["_offset"]), int(item["_length"])
    return None


def parse_noaa_idx(text: str, *, field: str) -> tuple[int, int | None] | None:
    """(offset, length or None for the file's last message) of ``field``.

    ``field`` is the wgrib2 inventory's ``VAR:LEVEL`` pair, e.g.
    ``TMP:2 m above ground``; the length runs to the next record's offset.
    """

    records: list[tuple[int, str]] = []
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) < 5:
            continue
        try:
            records.append((int(parts[1]), f"{parts[3]}:{parts[4]}"))
        except ValueError:
            continue
    for position, (offset, name) in enumerate(records):
        if name == field:
            if position + 1 < len(records):
                return offset, records[position + 1][0] - offset
            return offset, None
    return None


FIELD_2T = {"IFS_HRES": "2t", "GFS": "TMP:2 m above ground", "GFS_HOURLY": "TMP:2 m above ground",
            "AIGFS": "TMP:2 m above ground", "GFS_SFLUX": "TMAX:2 m above ground"}

# Bounded in-process cache for immutable messages shared across products within
# one deterministic sweep (GFS 3h steps reused by GFS_HOURLY; GFS f000 LAND mask
# reused by GFS/GFS_HOURLY/AIGFS/GDPS/ARPEGE/UKMO_GLOBAL).  Cleared on
# close_client() so resident memory stays bounded.
_SHARED_MESSAGE_CACHE_MAX_BYTES = 24 * 1024 * 1024
_SHARED_MESSAGE_CACHE_LOCK = threading.Lock()
_SHARED_MESSAGE_CACHE: dict[tuple[str, str], bytes] = {}
_SHARED_MESSAGE_CACHE_BYTES = 0


def _clear_message_cache() -> None:
    global _SHARED_MESSAGE_CACHE_BYTES
    with _SHARED_MESSAGE_CACHE_LOCK:
        _SHARED_MESSAGE_CACHE.clear()
        _SHARED_MESSAGE_CACHE_BYTES = 0


def _is_shared_cacheable(product: str, step: int, wanted: str) -> bool:
    if wanted in ("LAND:surface", "lsm"):
        return True
    return product in ("GFS", "GFS_HOURLY") and (int(step) % 3 == 0)


def read_message(product: str, run_init: datetime, step: int, *, field: str | None = None) -> bytes | None:
    """One 2 m (or mask) message at one step, by the product's own index."""

    global _SHARED_MESSAGE_CACHE_BYTES
    spec = SPECS[product]
    url = step_url(product, run_init, step)
    if spec.index_kind in ("hdf5_chunks", "mlwp_hdf5_chunks"):
        raise ContractError("native_deterministic_ukmo_reads_values_not_messages")
    if spec.index_kind == "dwd_bz2":
        return _read_bz2_message(url)
    if spec.index_kind == "arpege_package":
        return _read_arpege(run_init, step)
    if spec.index_kind == "whole_file":
        return _get(url, cap=MAX_MESSAGE_BYTES)
    wanted = field or FIELD_2T[product]
    cacheable = _is_shared_cacheable(product, step, wanted)
    cache_key = (url, wanted)
    if cacheable:
        with _SHARED_MESSAGE_CACHE_LOCK:
            cached = _SHARED_MESSAGE_CACHE.get(cache_key)
            if cached is not None:
                return cached
    raw = _get(str(index_url(product, run_init, step)), cap=MAX_INDEX_BYTES)
    if raw is None:
        return None
    text = raw.decode("utf-8", "replace")
    if spec.index_kind == "ecmwf_json":
        span = parse_ecmwf_index(text, param=wanted)
        if span is None:
            return None
        start, length = span
        rng = f"bytes={start}-{start + length - 1}"
    else:
        span2 = parse_noaa_idx(text, field=wanted)
        if span2 is None:
            return None
        start, length2 = span2
        rng = f"bytes={start}-" if length2 is None else f"bytes={start}-{start + length2 - 1}"
    body = _get(url, {"Range": rng}, cap=MAX_MESSAGE_BYTES)
    if body is not None and cacheable and len(body) <= _SHARED_MESSAGE_CACHE_MAX_BYTES:
        with _SHARED_MESSAGE_CACHE_LOCK:
            if cache_key not in _SHARED_MESSAGE_CACHE:
                while (
                    _SHARED_MESSAGE_CACHE
                    and _SHARED_MESSAGE_CACHE_BYTES + len(body) > _SHARED_MESSAGE_CACHE_MAX_BYTES
                ):
                    _oldest_key, oldest_val = _SHARED_MESSAGE_CACHE.popitem()
                    _SHARED_MESSAGE_CACHE_BYTES -= len(oldest_val)
                _SHARED_MESSAGE_CACHE[cache_key] = body
                _SHARED_MESSAGE_CACHE_BYTES += len(body)
    return body


_NATIVE_LAND_MASK_DIR = Path(
    os.environ.get("PM_ENSEMBLE_LAND_MASK_DIR")
    or Path(__file__).resolve().parents[1] / "data" / "runtime" / "official_nwp_sources" / "land_masks"
)
_GDPS_MASK_LOCK = threading.Lock()
_GDPS_MASK_MEM: dict[str, bytes] = {}
_UKMO_CELLS_LOCK = threading.Lock()
_UKMO_CELLS_MEM: dict[str, dict[str, dict[str, Any]]] = {}
GDPS_LAND_WATER_FIELD = "LandWaterProportion_Sfc"
UKMO_OCEAN_OROG_MAX_M = 80.0
UKMO_OCEAN_DIURNAL_MAX_K = 0.8
UKMO_LAND_DIURNAL_MIN_K = 1.0
UKMO_SNOW_ISO_MAX_K = 274.5
UKMO_LAND_SEARCH_MAX_KM = 40.0


def _load_gdps_land_mask(run_init: datetime, *, cache_dir: Path | None = None) -> bytes | None:
    """Load GDPS 0.15 deg native LandWaterProportion GRIB2 mask (disk-cached, ~245 KB)."""

    folder = Path(cache_dir) if cache_dir is not None else _NATIVE_LAND_MASK_DIR
    grib_path = folder / "gdps_0p15.grib2"
    cache_key = str(grib_path.resolve())
    with _GDPS_MASK_LOCK:
        cached = _GDPS_MASK_MEM.get(cache_key)
    if cached is not None:
        return cached
    if grib_path.is_file():
        raw = grib_path.read_bytes()
        if len(raw) >= 16 and raw[:4] == b"GRIB" and raw[-4:] == b"7777":
            with _GDPS_MASK_LOCK:
                _GDPS_MASK_MEM[cache_key] = raw
            return raw

    base = _utc(run_init).replace(minute=0, second=0, microsecond=0)
    base = base.replace(hour=(base.hour // 12) * 12)
    for k in range(4):
        cand = base - timedelta(hours=12 * k)
        url = step_url("GDPS", cand, 0).replace("AirTemp_AGL-2m", GDPS_LAND_WATER_FIELD)
        raw = _get(url, cap=MAX_MESSAGE_BYTES)
        if raw is not None and len(raw) >= 16 and raw[:4] == b"GRIB" and raw[-4:] == b"7777":
            folder.mkdir(parents=True, exist_ok=True)
            tmp = grib_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_bytes(raw)
            os.replace(tmp, grib_path)
            with _GDPS_MASK_LOCK:
                _GDPS_MASK_MEM[cache_key] = raw
            return raw
    return None


def mask_message(product: str, run_init: datetime) -> bytes | None:
    """The land field that places the stations for ``product``'s run."""

    spec = SPECS[product]
    if spec.mask == "ecmwf_lsm":
        return read_message(product, run_init, 0, field="lsm")
    if spec.mask == "gfs_sflux_land":
        # The flux grid's own LAND at f000: a different grid from pgrb2 0.25.
        return read_message("GFS_SFLUX", run_init, 0, field="LAND:surface")
    if spec.mask == "gdps_land":
        # GDPS's own 0.15 deg LandWaterProportion_Sfc (static disk-cached ~245 KB).
        return _load_gdps_land_mask(run_init)
    # GFS's own analysis LAND at the same init; AIGFS shares GFS's 0.25 deg grid.
    return read_message("GFS", run_init, 0, field="LAND:surface")


def run_published(product: str, run_init: datetime, step: int | None = None) -> bool:
    """Is the run out to the step the lane needs?  One small read."""

    spec = SPECS[product]
    wanted = int(step if step is not None else spec.steps(_utc(run_init).hour)[-1])
    url = index_url(product, run_init, wanted)
    if url is None:
        primary = step_url(product, run_init, wanted)
        last = "no_attempt"
        for _attempt in range(_ATTEMPTS):
            for target in _candidate_urls(primary):
                try:
                    response = _client_for(target).head(target)
                except httpx.HTTPError as exc:
                    last = f"{type(exc).__name__}: {str(exc)[:80]}"
                    continue
                if response.status_code == 200:
                    _note_eccc_success(primary, target)
                    if spec.index_kind == "mlwp_hdf5_chunks":
                        clen = response.headers.get("Content-Length")
                        if clen is not None and clen.isdigit() and int(clen) < MLWP_MIN_FILE_BYTES:
                            return False
                    return True
                if response.status_code in (403, 404):
                    _note_eccc_success(primary, target)
                    return False
                last = f"http_{response.status_code}"
        raise NetworkUnavailable(f"native_deterministic_unreachable:{last}")
    return _get(url, cap=MAX_INDEX_BYTES) is not None


def local_day_steps(
    *, product: str, run_init: datetime, event_date: date, utc_offset_hours: int,
) -> list[int]:
    start = datetime.combine(event_date, datetime.min.time(), tzinfo=timezone.utc) - timedelta(
        hours=utc_offset_hours
    )
    stamp = _utc(run_init)
    return [
        step for step in SPECS[product].steps(stamp.hour)
        if start <= stamp + timedelta(hours=step) < start + timedelta(days=1)
    ]


class RegularLatLonReader:
    """Stations out of global regular latitude/longitude fields, fast.

    ``GridPointReader`` proves CONUS layouts and leaves an unproven layout to
    the eccodes search, which is right and slow: the GDPS 0.15 degree field
    (2400 x 1201) cost 0.27 s a station a step, 442 s for one run of the
    roster (measured 2026-10-11).  On a ``regular_ll`` grid the nearest cell
    is arithmetic -- the rounded offset from the first grid point in each
    direction -- so one ``values`` read serves every station.  Not trusted
    either: on the first message of each grid every station is re-read by
    ``nearest_point_kelvin`` and keeps its index only where the two values
    agree exactly; any other station, or any non-``regular_ll`` grid, is read
    the slow way.  The fast path never returns a value the search would not.
    """

    def __init__(self, points: "list[tuple[float, float]]", *, slow=nearest_point_kelvin) -> None:
        self._points = [(float(lat), float(lon)) for lat, lon in points]
        self._indexes: dict[str, list[int | None]] = {}
        self._slow = slow

    @staticmethod
    def _string(library: Any, handle: Any, key: bytes) -> str | None:
        import ctypes  # noqa: PLC0415

        library.codes_get_string.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_size_t),
        ]
        library.codes_get_string.restype = ctypes.c_int
        buffer = ctypes.create_string_buffer(128)
        length = ctypes.c_size_t(128)
        if library.codes_get_string(handle, key, buffer, ctypes.byref(length)) != 0:
            return None
        return buffer.value.decode("ascii", "replace")

    @staticmethod
    def _double(library: Any, handle: Any, key: bytes) -> float | None:
        import ctypes  # noqa: PLC0415

        value = ctypes.c_double()
        library.codes_get_double.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_double)]
        library.codes_get_double.restype = ctypes.c_int
        if library.codes_get_double(handle, key, ctypes.byref(value)) != 0:
            return None
        return float(value.value)

    def _derive(self, library: Any, handle: Any, message: bytes, values: Any) -> list[int | None]:
        long_ = GridPointReader._long
        grid = self._string(library, handle, b"gridType")
        if grid not in ("regular_ll", "regular_gg"):
            return [None] * len(self._points)
        ni, nj = long_(library, handle, b"Ni"), long_(library, handle, b"Nj")
        lat0 = self._double(library, handle, b"latitudeOfFirstGridPointInDegrees")
        lon0 = self._double(library, handle, b"longitudeOfFirstGridPointInDegrees")
        di = self._double(library, handle, b"iDirectionIncrementInDegrees")
        dj = self._double(library, handle, b"jDirectionIncrementInDegrees")
        i_neg = long_(library, handle, b"iScansNegatively")
        j_pos = long_(library, handle, b"jScansPositively")
        j_cons = long_(library, handle, b"jPointsAreConsecutive")
        if None in (ni, nj, lat0, lon0, di, i_neg, j_pos, j_cons) or i_neg or j_cons or not di:
            return [None] * len(self._points)
        if int(ni) * int(nj) != len(values):
            return [None] * len(self._points)
        row_lats = None
        if grid == "regular_gg":
            # 补记六: a Gaussian grid's rows are not evenly spaced; the row is the
            # nearest of the grid's own latitudes (one per row, read once).
            lats = GridPointReader._array(library, handle, b"latitudes")
            if len(lats) != len(values):
                return [None] * len(self._points)
            row_lats = [float(lats[j * int(ni)]) for j in range(int(nj))]
        elif dj is None or not dj:
            return [None] * len(self._points)
        out: list[int | None] = []
        for lat, lon in self._points:
            i = int(round(((lon - lon0) % 360.0) / di)) % int(ni)
            if row_lats is not None:
                j = min(range(int(nj)), key=lambda k: abs(row_lats[k] - lat))
            else:
                j = int(round(((lat - lat0) if j_pos else (lat0 - lat)) / dj))
            if not 0 <= j < int(nj):
                out.append(None)
                continue
            index = j * int(ni) + i
            # Proof: the eccodes search must return this very value.
            kelvin, _distance = self._slow(message, latitude=lat, longitude=lon)
            out.append(index if float(values[index]) == float(kelvin) else None)
        return out

    def kelvin(self, message: bytes) -> "list[float | None]":
        import ctypes  # noqa: PLC0415

        from .dwd_icon_eps_archive import _eccodes  # noqa: PLC0415

        library = _eccodes()
        buffer = ctypes.create_string_buffer(message, len(message))
        handle = library.codes_handle_new_from_message(None, buffer, ctypes.c_size_t(len(message)))
        if not handle:
            raise ContractError("native_deterministic_message_unreadable")
        try:
            if GridPointReader._long(library, handle, b"bitmapPresent"):
                return [None] * len(self._points)
            identity = GridPointReader._grid_identity(library, handle)
            values = GridPointReader._array(library, handle, b"values")
            if identity not in self._indexes:
                self._indexes[identity] = self._derive(library, handle, message, values)
            return [
                float(values[index]) if index is not None else None
                for index in self._indexes[identity]
            ]
        finally:
            library.codes_handle_delete(handle)


# ---------------------------------------------------------------------------
# ICON global: icosahedral cells placed once from the run's own grid fields
# ---------------------------------------------------------------------------

def _decode_values(message: bytes) -> Any:
    import ctypes  # noqa: PLC0415

    from .dwd_icon_eps_archive import _eccodes  # noqa: PLC0415

    library = _eccodes()
    buffer = ctypes.create_string_buffer(message, len(message))
    handle = library.codes_handle_new_from_message(None, buffer, ctypes.c_size_t(len(message)))
    if not handle:
        raise ContractError("native_deterministic_message_unreadable")
    try:
        if GridPointReader._long(library, handle, b"bitmapPresent"):
            raise ContractError("native_deterministic_icon_bitmap_unsupported")
        return GridPointReader._array(library, handle, b"values")
    finally:
        library.codes_handle_delete(handle)


def place_on_cells(
    points: "Mapping[str, tuple[float, float]]", *, latitudes: Any, longitudes: Any, land: Any,
    stay_land_fraction_min: float | None = None,
    move_land_fraction_min: float | None = None,
) -> dict[str, dict[str, Any] | None]:
    """``nearest_land_cell_v1`` on an unstructured grid: the nearest cell when
    it meets ``STAY_LAND_FRACTION_MIN`` (0.30), else the nearest land cell
    (fraction >= ``LAND_FRACTION_MIN`` = 0.50) within
    ``max(MAX_LAND_SEARCH_KM, LAND_SEARCH_SPACINGS x local spacing)``,
    else None -- the exact dual-threshold rule ``nearest_land_points`` applies
    to regular grids."""

    import math  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415

    from .noaa_conus_archive import (  # noqa: PLC0415
        _EARTH_RADIUS_KM, LAND_FRACTION_MIN, LAND_SEARCH_SPACINGS, MAX_LAND_SEARCH_KM,
        SAMPLING_RULE, STAY_LAND_FRACTION_MIN,
    )

    stay_min = float(STAY_LAND_FRACTION_MIN if stay_land_fraction_min is None else stay_land_fraction_min)
    move_min = float(LAND_FRACTION_MIN if move_land_fraction_min is None else move_land_fraction_min)

    lat_r, lon_r = np.radians(np.asarray(latitudes, dtype=float)), np.radians(np.asarray(longitudes, dtype=float))
    sin_lat, cos_lat = np.sin(lat_r), np.cos(lat_r)
    land_arr = np.asarray(land, dtype=float)
    stay_land = land_arr >= stay_min
    move_land = land_arr >= move_min
    out: dict[str, dict[str, Any] | None] = {}
    for station, (lat, lon) in sorted(points.items()):
        p_lat, p_lon = math.radians(float(lat)), math.radians(float(lon))
        cosine = np.clip(math.sin(p_lat) * sin_lat + math.cos(p_lat) * cos_lat * np.cos(lon_r - p_lon), -1.0, 1.0)
        nearest = int(np.argmax(cosine))
        if bool(stay_land[nearest]):
            out[station] = {"index": nearest, "moved": False, "rule": SAMPLING_RULE,
                            "stay_land_min": stay_min,
                            "latitude": float(latitudes[nearest]), "longitude": float(longitudes[nearest])}
            continue
        distance = _EARTH_RADIUS_KM * np.arccos(cosine)
        to_nearest = np.clip(
            sin_lat[nearest] * sin_lat + cos_lat[nearest] * cos_lat * np.cos(lon_r - lon_r[nearest]), -1.0, 1.0,
        )
        to_nearest[nearest] = -1.0
        spacing = _EARTH_RADIUS_KM * float(np.arccos(to_nearest.max()))
        reach = max(MAX_LAND_SEARCH_KM, LAND_SEARCH_SPACINGS * spacing)
        candidates = np.flatnonzero(move_land & (distance <= reach))
        if candidates.size == 0:
            out[station] = None
            continue
        best = int(candidates[int(np.argmin(distance[candidates]))])
        out[station] = {"index": best, "moved": True, "rule": SAMPLING_RULE,
                        "stay_land_min": stay_min,
                        "latitude": float(latitudes[best]), "longitude": float(longitudes[best]),
                        "distance_km": round(float(distance[best]), 3), "grid_spacing_km": round(spacing, 3)}
    return out


def icon_station_cells(
    run_init: datetime, points: "Mapping[str, tuple[float, float]]", *, point_count: int,
    cache_dir: Path = ICON_GRID_CACHE, reader: Callable[[str], bytes | None] | None = None,
    decode: Callable[[bytes], Any] = _decode_values,
) -> dict[str, dict[str, Any] | None]:
    """Station -> cell on the ICON global grid of ``point_count`` cells (the
    count the run's own T_2M message declares).

    The grid's ``CLAT``/``CLON``/``FR_LAND`` come from the run's own
    time-invariant directory, are cached under the point count, and the
    placements are cached beside them keyed by each station's coordinates.  A
    grid of a size not listed in ``ICON_GRID_POINT_COUNTS``, or fields that do
    not match the run's count, fail closed.
    """

    import numpy as np  # noqa: PLC0415

    if int(point_count) not in ICON_GRID_POINT_COUNTS:
        raise ContractError("native_deterministic_icon_grid_invalid")
    read = reader or _read_bz2_message
    folder = cache_dir / str(int(point_count))
    folder.mkdir(parents=True, exist_ok=True)
    fields: dict[str, Any] = {}
    for field in ("CLAT", "CLON", "FR_LAND"):
        target = folder / f"{field}.npy"
        if target.exists():
            fields[field] = np.load(target)
        else:
            message = read(icon_invariant_url(run_init, field))
            if message is None:
                raise ContractError("native_deterministic_icon_grid_unavailable")
            # float32: ~1 m of position, a third of a percent of land fraction.
            fields[field] = np.asarray(decode(message), dtype=np.float32)
        if int(fields[field].size) != int(point_count):
            raise ContractError("native_deterministic_icon_grid_invalid")
    for field, values in fields.items():
        target = folder / f"{field}.npy"
        if not target.exists():
            tmp = folder / f".{field}.{threading.get_ident()}.tmp.npy"
            np.save(tmp, values)
            tmp.replace(target)
    index_path = folder / "station_cells.json"
    try:
        known = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    keyed = {f"{s}|{lat:.5f}|{lon:.5f}": s for s, (lat, lon) in points.items()}
    from .noaa_conus_archive import STAY_LAND_FRACTION_MIN  # noqa: PLC0415

    # Recompute entries that are None (previous search miss) or predate the
    # dual-threshold coastal stay rule (missing matching stay_land_min).
    missing = {
        keyed[k]: points[keyed[k]]
        for k in keyed
        if not isinstance(known.get(k), dict)
        or known[k].get("stay_land_min") != float(STAY_LAND_FRACTION_MIN)
    }
    if missing:
        placed = place_on_cells(missing, latitudes=fields["CLAT"], longitudes=fields["CLON"], land=fields["FR_LAND"])
        for station, cell in placed.items():
            lat, lon = points[station]
            known[f"{station}|{lat:.5f}|{lon:.5f}"] = cell
        tmp = index_path.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(known, sort_keys=True), encoding="utf-8")
        tmp.replace(index_path)
    return {s: known[k] for k, s in keyed.items()}


def fetch_icon_run_for_targets(
    *,
    run_init: datetime,
    targets: Sequence[Mapping[str, Any]],
    reader: Callable[[str, datetime, int], bytes | None] | None = None,
    cells: Callable[..., dict[str, dict[str, Any] | None]] | None = None,
    decode: Callable[[bytes], Any] = _decode_values,
) -> dict[tuple[str, str], dict[str, Any]]:
    """ICON global's local-day curves: one ``values`` read per step, picked at
    each station's placed cell."""

    product = "ICON_GLOBAL"
    read = reader or (lambda p, r, s: read_message(p, r, s))
    wanted: dict[tuple[str, str], list[int]] = {}
    points: dict[str, tuple[float, float]] = {}
    for target in targets:
        key = (str(target["station_id"]), target["event_date"].isoformat())
        wanted[key] = local_day_steps(
            product=product, run_init=run_init, event_date=target["event_date"],
            utc_offset_hours=int(target["utc_offset_hours"]),
        )
        points.setdefault(key[0], (float(target["latitude"]), float(target["longitude"])))
    union = sorted({step for steps in wanted.values() for step in steps})
    if not union:
        return {}
    # The first step names the grid; the cells are placed on that grid.
    first = read(product, run_init, union[0])
    if first is None:
        return {}
    first_field = decode(first)
    count = int(len(first_field))
    placed = (cells or icon_station_cells)(run_init, points, point_count=count)
    values: dict[tuple[str, str], dict[int, float]] = {key: {} for key in wanted}

    def fields():
        yield union[0], first_field
        for step, message in deadline_pool_map(
            FETCH_WORKERS, lambda s: (s, read(product, run_init, s)), union[1:]
        ):
            if message is not None:
                yield step, decode(message)

    for step, field in fields():
        if int(len(field)) != int(count):
            raise ContractError("native_deterministic_icon_grid_mismatch")
        for key, steps in wanted.items():
            cell = placed.get(key[0])
            if step not in steps or cell is None:
                continue
            kelvin = float(field[int(cell["index"])])
            if not 180.0 <= kelvin <= 340.0:
                raise ContractError("native_deterministic_value_out_of_range")
            values[key][step] = kelvin - 273.15
    results: dict[tuple[str, str], dict[str, Any]] = {}
    for key, steps in wanted.items():
        cell = placed.get(key[0])
        if cell is None:
            continue
        url = run_directory_url(product, run_init) + f"#icon_cell={int(cell['index'])}"
        results[key] = {"hourly_c": values[key], "hours_wanted": len(steps), "source_url": url}
    return results


# ---------------------------------------------------------------------------
# UKMO global: HDF5 chunks at the stations, never the file
# ---------------------------------------------------------------------------

class CachedRangeFile(io.RawIOBase):
    """A read-only file object over one remote object, read in fixed blocks.

    ``prefetch`` blocks (indices from the start; negative from the end) are
    fetched in parallel before h5py opens the file, so the reads h5py makes
    under its global lock are cache hits; a miss is fetched on demand.  The
    blocks actually touched are recorded in ``touched`` for the next file.
    """

    def __init__(self, url: str, *, get: Callable[..., bytes | None], size: int, first: bytes,
                 block: int = UKMO_BLOCK_BYTES) -> None:
        super().__init__()
        self.url, self.get, self.size, self.block = url, get, int(size), int(block)
        self.pos = 0
        self.cache: dict[int, bytes] = {0: first}
        self.touched: list[int] = []
        self.fetched = 0
        self._lock = threading.Lock()

    @property
    def blocks(self) -> int:
        return (self.size + self.block - 1) // self.block

    def _fetch(self, index: int) -> bytes:
        with self._lock:
            cached = self.cache.get(index)
        if cached is not None:
            return cached
        if self.fetched >= UKMO_MAX_FILE_BLOCKS:
            raise ContractError("native_deterministic_ukmo_metadata_over_cap")
        lo = index * self.block
        hi = min(self.size, lo + self.block) - 1
        data = self.get(self.url, {"Range": f"bytes={lo}-{hi}"}, cap=self.block)
        if data is None or len(data) != hi - lo + 1:
            raise ContractError("native_deterministic_ukmo_block_unreadable")
        with self._lock:
            self.cache[index] = data
            self.fetched += 1
        return data

    def prefetch(self, indices: Sequence[int], workers: int = UKMO_CHUNK_WORKERS) -> None:
        wanted = sorted({(i if i >= 0 else self.blocks + i) for i in indices} - set(self.cache))
        wanted = [i for i in wanted if 0 <= i < self.blocks]
        if wanted:
            list(deadline_pool_map(max(1, int(workers)), self._fetch, wanted))

    # -- the file-object protocol h5py's ``fileobj`` driver uses -----------
    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = int(offset) if whence == 0 else (self.pos + int(offset) if whence == 1 else self.size + int(offset))
        return self.pos

    def tell(self) -> int:
        return self.pos

    def readinto(self, buffer: Any) -> int:
        end = min(self.size, self.pos + len(buffer))
        out = bytearray()
        position = self.pos
        while position < end:
            index = position // self.block
            if index not in self.touched:
                self.touched.append(index)
            data = self._fetch(index)
            start = position - index * self.block
            take = min(len(data) - start, end - position)
            out += data[start:start + take]
            position += take
        buffer[:len(out)] = out
        self.pos = end
        return len(out)


# Block indices (from the start, and negative from the end) the previous file
# needed -- the next file's prefetch.
_UKMO_LEARNED_BLOCKS: list[int] = [0, -2, -1]
_UKMO_GRID: dict[tuple[int, int], tuple[Any, Any]] = {}


def ukmo_step_values(
    url: str, cells: "Mapping[str, tuple[float, float]]", *,
    get: Callable[..., bytes | None] | None = None,
    field_name: str | None = None,
) -> dict[str, float]:
    """Field value at each cell (``station -> (lat, lon)``) from one UKMO file."""

    import zlib  # noqa: PLC0415

    import h5py  # noqa: PLC0415  (project venv; charter 267 补记三)
    import numpy as np  # noqa: PLC0415

    if not cells:
        return {}
    fetch = get or _get
    first = fetch(url, {"Range": f"bytes=0-{UKMO_BLOCK_BYTES - 1}"}, cap=UKMO_BLOCK_BYTES)
    if first is None:
        return {}
    size = _ukmo_size(url, fetch)
    handle = CachedRangeFile(url, get=fetch, size=size, first=first)
    blocks = handle.blocks
    handle.prefetch([b if b < 0 else b for b in _UKMO_LEARNED_BLOCKS])
    with h5py.File(handle, "r") as h5:
        field = h5[field_name or UKMO_FIELD]
        shape = tuple(int(x) for x in field.shape)
        chunk = tuple(int(x) for x in (field.chunks or ()))
        if len(shape) != 2 or len(chunk) != 2 or field.compression not in ("gzip", None) or field.shuffle:
            raise ContractError("native_deterministic_ukmo_layout_unsupported")
        if shape not in _UKMO_GRID:
            _UKMO_GRID[shape] = (np.asarray(h5["latitude"][:], dtype=float), np.asarray(h5["longitude"][:], dtype=float))
        latitudes, longitudes = _UKMO_GRID[shape]
        index = {
            station: (int(np.argmin(np.abs(latitudes - lat))),
                      int(np.argmin(np.abs((longitudes - lon + 180.0) % 360.0 - 180.0))))
            for station, (lat, lon) in cells.items()
        }
        corners = sorted({(j // chunk[0] * chunk[0], i // chunk[1] * chunk[1]) for j, i in index.values()})
        infos = {corner: field.id.get_chunk_info_by_coord(corner) for corner in corners}
        dtype = field.dtype
        fill = field.fillvalue
        compressed = field.compression == "gzip"
    learned = [b if b < blocks - 4 else b - blocks for b in handle.touched]
    _UKMO_LEARNED_BLOCKS[:] = sorted(set(learned) | {0, -2, -1})

    def chunk_values(corner: tuple[int, int]) -> tuple[tuple[int, int], Any]:
        info = infos[corner]
        if info.byte_offset is None or not info.size:
            return corner, None
        raw = fetch(url, {"Range": f"bytes={info.byte_offset}-{info.byte_offset + info.size - 1}"},
                    cap=UKMO_MAX_CHUNK_BYTES)
        if raw is None:
            return corner, None
        payload = zlib.decompress(raw) if compressed and not (info.filter_mask & 1) else raw
        return corner, np.frombuffer(payload, dtype=dtype).reshape(chunk)

    tiles = dict(deadline_pool_map(UKMO_CHUNK_WORKERS, chunk_values, corners))
    out: dict[str, float] = {}
    for station, (j, i) in index.items():
        tile = tiles.get((j // chunk[0] * chunk[0], i // chunk[1] * chunk[1]))
        if tile is None:
            continue
        value = float(tile[j % chunk[0], i % chunk[1]])
        if value != value or (fill is not None and value == float(fill)):
            continue
        out[station] = value
    return out


def _ukmo_size(url: str, fetch: Callable[..., bytes | None]) -> int:
    for _attempt in range(_ATTEMPTS):
        if deadline_spent():
            raise NativeDeterministicPassDeadlineExceeded(
                "native_deterministic_pass_deadline_exceeded"
            )
        try:
            response = _client_for(url).head(url)
        except httpx.HTTPError:
            continue
        if response.status_code == 200:
            return int(response.headers["content-length"])
        if response.status_code in (403, 404):
            raise ContractError("native_deterministic_ukmo_size_unreadable")
    raise NetworkUnavailable("native_deterministic_ukmo_size_unreachable")


def _ukmo_is_ocean_cell(
    orog_m: float | None, diurnal_range_k: float | None, min_ts_k: float | None = None,
) -> bool:
    """Objective physical ocean detector on UKMO 10 km grid (fixed-SST sea cells).

    Excludes freezing/snow-melt isothermal land (min T_sfc <= 274.5 K and orog > 50 m,
    e.g. winter snowpack at UUWW), while catching coastal sea cells even where
    smoothed orography spills slightly above 0 m (e.g. WSSS 8 m, ZSPD 2 m).
    """

    if orog_m is None or diurnal_range_k is None:
        return False
    if min_ts_k is not None and float(min_ts_k) <= UKMO_SNOW_ISO_MAX_K and float(orog_m) > 50.0:
        return False
    return float(orog_m) <= UKMO_OCEAN_OROG_MAX_M and float(diurnal_range_k) < UKMO_OCEAN_DIURNAL_MAX_K


def _ukmo_is_land_cell(
    orog_m: float | None, diurnal_range_k: float | None, min_ts_k: float | None = None,
) -> bool:
    """Objective physical land detector on UKMO 10 km grid: requires real diurnal land cycle."""

    if diurnal_range_k is not None and float(diurnal_range_k) >= UKMO_LAND_DIURNAL_MIN_K:
        return True
    if orog_m is not None and float(orog_m) > 100.0 and min_ts_k is not None and float(min_ts_k) <= UKMO_SNOW_ISO_MAX_K:
        return True
    return False


def _ukmo_haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * 6371.0 * math.asin(min(1.0, math.sqrt(a)))


def _ukmo_resolve_uncached_cells(
    stations: Mapping[str, tuple[float, float]],
    *,
    run_init: datetime | None = None,
    step_reader: Callable[[str, Mapping[str, tuple[float, float]], str], dict[str, float]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Resolve UKMO 10 km land cells from UKMO's own orography + 24 h T_sfc diurnal range."""

    if not stations:
        return {}
    if run_init is not None:
        base_init = _utc(run_init).replace(minute=0, second=0, microsecond=0)
        base_init = base_init.replace(hour=(base_init.hour // 12) * 12)
    else:
        now = datetime.now(timezone.utc) - timedelta(hours=24)
        base_init = now.replace(hour=0, minute=0, second=0, microsecond=0)

    def _read(url: str, pts: Mapping[str, tuple[float, float]], fname: str) -> dict[str, float]:
        if step_reader is not None:
            return step_reader(url, pts, fname)
        return ukmo_step_values(url, pts, field_name=fname)

    orog_0: dict[str, float] = {}
    ts_0: dict[int, dict[str, float]] = {}
    chosen_stamp: datetime | None = None
    for k in range(4):
        cand = base_init - timedelta(hours=12 * k)
        base_url = run_directory_url("UKMO_GLOBAL", cand)
        try:
            o_try = _read(f"{base_url}{cand:%Y%m%dT%H%MZ}-PT0000H00M-height_of_orography.nc", stations, "surface_altitude")
            if not o_try:
                continue
            t_try: dict[int, dict[str, float]] = {}
            for h in (0, 6, 12, 18):
                vt = cand + timedelta(hours=h)
                t_try[h] = _read(f"{base_url}{vt:%Y%m%dT%H%MZ}-PT{h:04d}H00M-temperature_at_surface.nc", stations, "surface_temperature")
            if sum(1 for v in t_try.values() if v) >= 3:
                orog_0, ts_0, chosen_stamp = o_try, t_try, cand
                break
        except Exception:  # noqa: BLE001
            continue

    if chosen_stamp is None:
        raise ContractError("native_deterministic_ukmo_land_cells_unavailable")

    out: dict[str, dict[str, Any]] = {}
    ocean_stations: list[str] = []
    airport_diag: dict[str, tuple[float | None, float | None]] = {}
    for st, (lat, lon) in sorted(stations.items()):
        h0 = orog_0.get(st)
        t_vals = [ts_0[h][st] for h in sorted(ts_0) if st in ts_0[h]]
        rng0 = (max(t_vals) - min(t_vals)) if len(t_vals) >= 2 else None
        min_t0 = min(t_vals) if t_vals else None
        airport_diag[st] = (h0, rng0)
        if _ukmo_is_ocean_cell(h0, rng0, min_t0):
            ocean_stations.append(st)
        else:
            out[st] = {
                "req_lat": round(float(lat), 5),
                "req_lon": round(float(lon), 5),
                "latitude": round(float(lat), 5),
                "longitude": round(float(lon), 5),
                "moved": False,
                "distance_km": 0.0,
                "orog_m": round(float(h0), 1) if h0 is not None else None,
                "diurnal_range_k": round(float(rng0), 3) if rng0 is not None else None,
                "rule": "ukmo_10km_diurnal_orog_v1",
                "ref_run_init_utc": chosen_stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }

    if ocean_stations:
        cand_pts: dict[str, tuple[float, float]] = {}
        cand_meta: dict[str, list[tuple[float, str, float, float]]] = {}
        for st in ocean_stations:
            lat0, lon0 = stations[st]
            cos_lat = max(math.cos(math.radians(lat0)), 0.25)
            dlat_step = 0.09375
            dlon_step = 0.09375 / cos_lat
            items: list[tuple[float, str, float, float]] = []
            for dj in range(-4, 5):
                for di in range(-4, 5):
                    if dj == 0 and di == 0:
                        continue
                    clat = max(-89.9, min(89.9, lat0 + dj * dlat_step))
                    clon = ((lon0 + di * dlon_step + 180.0) % 360.0) - 180.0
                    dkm = _ukmo_haversine_km(lat0, lon0, clat, clon)
                    if dkm <= UKMO_LAND_SEARCH_MAX_KM:
                        ck = f"{st}|{dj:+d}|{di:+d}"
                        cand_pts[ck] = (clat, clon)
                        items.append((dkm, ck, clat, clon))
            items.sort(key=lambda x: x[0])
            cand_meta[st] = items

        base_url = run_directory_url("UKMO_GLOBAL", chosen_stamp)
        o_nb = _read(f"{base_url}{chosen_stamp:%Y%m%dT%H%MZ}-PT0000H00M-height_of_orography.nc", cand_pts, "surface_altitude")
        t_nb: dict[int, dict[str, float]] = {}
        for h in (0, 6, 12, 18):
            vt = chosen_stamp + timedelta(hours=h)
            t_nb[h] = _read(f"{base_url}{vt:%Y%m%dT%H%MZ}-PT{h:04d}H00M-temperature_at_surface.nc", cand_pts, "surface_temperature")

        for st in ocean_stations:
            lat0, lon0 = stations[st]
            h0, rng0 = airport_diag[st]
            picked: dict[str, Any] | None = None
            for dkm, ck, clat, clon in cand_meta[st]:
                hc = o_nb.get(ck)
                tv = [t_nb[h][ck] for h in sorted(t_nb) if ck in t_nb[h]]
                rc = (max(tv) - min(tv)) if len(tv) >= 2 else None
                min_tc = min(tv) if tv else None
                if _ukmo_is_land_cell(hc, rc, min_tc):
                    picked = {
                        "req_lat": round(float(lat0), 5),
                        "req_lon": round(float(lon0), 5),
                        "latitude": round(float(clat), 5),
                        "longitude": round(float(clon), 5),
                        "moved": True,
                        "distance_km": round(float(dkm), 2),
                        "orog_m": round(float(hc), 1) if hc is not None else None,
                        "diurnal_range_k": round(float(rc), 3) if rc is not None else None,
                        "airport_orog_m": round(float(h0), 1) if h0 is not None else None,
                        "airport_diurnal_range_k": round(float(rng0), 3) if rng0 is not None else None,
                        "rule": "ukmo_10km_diurnal_orog_v1",
                        "ref_run_init_utc": chosen_stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                    break
            if picked is None:
                picked = {
                    "req_lat": round(float(lat0), 5),
                    "req_lon": round(float(lon0), 5),
                    "latitude": round(float(lat0), 5),
                    "longitude": round(float(lon0), 5),
                    "moved": False,
                    "distance_km": 0.0,
                    "orog_m": round(float(h0), 1) if h0 is not None else None,
                    "diurnal_range_k": round(float(rng0), 3) if rng0 is not None else None,
                    "rule": "ukmo_10km_diurnal_orog_v1_fallback",
                    "ref_run_init_utc": chosen_stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            out[st] = picked
    return out


def ukmo_land_cells(
    stations: Mapping[str, tuple[float, float]],
    *,
    run_init: datetime | None = None,
    cache_dir: Path | None = None,
    step_reader: Callable[[str, Mapping[str, tuple[float, float]], str], dict[str, float]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return cached UKMO 10 km land cells for ``stations``, resolving any missing stations once."""

    if not stations:
        return {}
    folder = Path(cache_dir) if cache_dir is not None else _NATIVE_LAND_MASK_DIR
    cache_path = folder / "ukmo_10km_cells.json"
    mem_key = str(cache_path.resolve())

    with _UKMO_CELLS_LOCK:
        store = dict(_UKMO_CELLS_MEM.get(mem_key) or {})
    if not store and cache_path.is_file():
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and payload.get("schema") == "ukmo_10km_cells_v1":
                store = dict(payload.get("stations") or {})
                with _UKMO_CELLS_LOCK:
                    _UKMO_CELLS_MEM[mem_key] = dict(store)
        except Exception:  # noqa: BLE001
            store = {}

    missing: dict[str, tuple[float, float]] = {}
    for st, (lat, lon) in stations.items():
        entry = store.get(st)
        if (
            not isinstance(entry, dict)
            or round(float(entry.get("req_lat", -999.0)), 4) != round(float(lat), 4)
            or round(float(entry.get("req_lon", -999.0)), 4) != round(float(lon), 4)
        ):
            missing[st] = (float(lat), float(lon))

    if missing:
        resolved = _ukmo_resolve_uncached_cells(missing, run_init=run_init, step_reader=step_reader)
        store.update(resolved)
        folder.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(
            json.dumps({"schema": "ukmo_10km_cells_v1", "stations": store}, sort_keys=True, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, cache_path)
        with _UKMO_CELLS_LOCK:
            _UKMO_CELLS_MEM[mem_key] = dict(store)

    return {st: dict(store[st]) for st in stations if st in store}


def fetch_ukmo_run_for_targets(
    *,
    run_init: datetime,
    targets: Sequence[Mapping[str, Any]],
    step_values: Callable[[int, "Mapping[str, tuple[float, float]]"], dict[str, float]] | None = None,
    mask_reader: Callable[[str, datetime], bytes | None] | None = None,
    land: Callable[[bytes, list[tuple[float, float]]], list[Any]] = nearest_land_points,
) -> dict[tuple[str, str], dict[str, Any]]:
    """UKMO's local-day curves of period maxima, one chunk read per station
    group per step, placed on UKMO's own 10 km land cells (or caller-injected mask in tests)."""

    product = "UKMO_GLOBAL"
    wanted: dict[tuple[str, str], list[int]] = {}
    stations: dict[str, tuple[float, float]] = {}
    for target in targets:
        key = (str(target["station_id"]), target["event_date"].isoformat())
        wanted[key] = local_day_steps(
            product=product, run_init=run_init, event_date=target["event_date"],
            utc_offset_hours=int(target["utc_offset_hours"]),
        )
        stations.setdefault(key[0], (float(target["latitude"]), float(target["longitude"])))
    union = sorted({step for steps in wanted.values() for step in steps})
    if not union:
        return {}
    if mask_reader is not None:
        mask = mask_reader(product, run_init)
        if mask is None:
            return {}
        order = sorted(stations)
        sampled = dict(zip(order, land(mask, [stations[s] for s in order])))
    else:
        sampled = ukmo_land_cells(stations, run_init=run_init)
    cells = {s: (float(p["latitude"]), float(p["longitude"])) for s, p in sampled.items() if p is not None}
    read = step_values or (lambda step, where: ukmo_step_values(step_url(product, run_init, step), where))
    # The first file teaches the rest which metadata blocks to prefetch.
    values: dict[int, dict[str, float]] = {union[0]: read(union[0], cells)}
    for step, got in deadline_pool_map(
        UKMO_STEP_WORKERS, lambda st: (st, read(st, cells)), union[1:]
    ):
        values[step] = got
    results: dict[tuple[str, str], dict[str, Any]] = {}
    for key, steps in wanted.items():
        point = sampled.get(key[0])
        if point is None:
            continue
        curve: dict[int, float] = {}
        for step in steps:
            kelvin = values.get(step, {}).get(key[0])
            if kelvin is None:
                continue
            if not 180.0 <= kelvin <= 340.0:
                raise ContractError("native_deterministic_value_out_of_range")
            curve[step] = kelvin - 273.15
        url = run_directory_url(product, run_init)
        if point.get("moved"):
            url += f"#land_cell={float(point['latitude']):.5f},{float(point['longitude']):.5f}"
        results[key] = {"hourly_c": curve, "hours_wanted": len(steps), "source_url": url}
    return results


def _decode_mlwp_chunk_fast(
    raw: bytes, *, compressed: bool, shuffled: bool, shape: tuple[int, int],
) -> Any:
    """Decode one HDF5 float32 chunk via pure zlib + NumPy byte-unshuffle (bit-exact vs h5py)."""

    import zlib  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    buf = zlib.decompress(raw) if compressed else raw
    expected_bytes = int(shape[0]) * int(shape[1]) * 4
    if len(buf) != expected_bytes:
        raise ContractError(f"native_deterministic_mlwp_chunk_size_mismatch:{len(buf)}!={expected_bytes}")
    if shuffled:
        dec = np.frombuffer(buf, dtype=np.uint8)
        return np.ascontiguousarray(dec.reshape(4, -1).T).view(np.float32).reshape(shape)
    return np.frombuffer(buf, dtype=np.float32).reshape(shape)


def _fetch_mlwp_header(url: str) -> tuple[bytes, int, datetime | None] | None:
    """Single 256 KiB ranged GET returning ``(header_bytes, total_size, last_modified_utc)``."""

    from email.utils import parsedate_to_datetime  # noqa: PLC0415

    if deadline_spent():
        raise NativeDeterministicPassDeadlineExceeded("native_deterministic_pass_deadline_exceeded")
    last = "no_attempt"
    for _attempt in range(_ATTEMPTS):
        if deadline_spent():
            raise NativeDeterministicPassDeadlineExceeded("native_deterministic_pass_deadline_exceeded")
        try:
            response = _client_for(url).get(
                url,
                headers={"Range": f"bytes=0-{MLWP_HEADER_BYTES - 1}", "Accept-Encoding": "identity"},
            )
        except httpx.HTTPError as exc:
            last = f"{type(exc).__name__}: {str(exc)[:80]}"
            continue
        if response.status_code in (403, 404):
            return None
        if response.status_code in (200, 206):
            data = response.content
            cr = response.headers.get("Content-Range", "")
            if "/" in cr and cr.split("/")[-1].isdigit():
                size = int(cr.split("/")[-1])
            else:
                size = len(data)
            lm_dt: datetime | None = None
            lm_raw = response.headers.get("Last-Modified", "")
            if lm_raw:
                try:
                    lm_dt = parsedate_to_datetime(lm_raw).astimezone(timezone.utc)
                except Exception:  # noqa: BLE001
                    lm_dt = None
            return data, size, lm_dt
        if response.status_code in (429, 500, 502, 503, 504):
            last = f"http_{response.status_code}"
            continue
        return None
    raise NetworkUnavailable(f"native_deterministic_unreachable:{last}")


def fetch_mlwp_run_for_targets(
    *,
    product: str = "AURO_IFS",
    run_init: datetime,
    targets: Sequence[Mapping[str, Any]],
    header_fetcher: Callable[[str], tuple[bytes, int, datetime | None] | None] | None = None,
    range_fetcher: Callable[..., bytes | None] | None = None,
    land_resolver: Callable[[Mapping[str, tuple[float, float]]], Mapping[str, Mapping[str, Any]]] | None = None,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Stream only the required ``t2`` HDF5 chunks for ``AURO_IFS`` (~4-6 MB/run, zero disk writes).

    Enforces ``MLWP_MIN_FILE_BYTES`` (500 MB) to reject truncated S3 uploads fail-closed,
    resolves station cells via static ``ifs_0p25`` land mask, decodes chunks via
    ``zlib`` + NumPy unshuffle, and propagates S3 ``Last-Modified`` as ``knowable_at``.
    """

    import h5py  # noqa: PLC0415
    from . import ensemble_land_mask as elm  # noqa: PLC0415

    if product not in SPECS or SPECS[product].index_kind != "mlwp_hdf5_chunks":
        raise ContractError("native_deterministic_product_unknown")
    wanted: dict[tuple[str, str], list[int]] = {}
    for target in targets:
        key = (str(target["station_id"]), target["event_date"].isoformat())
        wanted[key] = local_day_steps(
            product=product, run_init=run_init, event_date=target["event_date"],
            utc_offset_hours=int(target["utc_offset_hours"]),
        )
    union = sorted({step for steps in wanted.values() for step in steps})
    if not union:
        return {}

    url = step_url(product, run_init, union[0])
    head_fn = header_fetcher or _fetch_mlwp_header
    head_res = head_fn(url)
    if head_res is None:
        return {}
    head_bytes, size, lm_dt = head_res
    if int(size) < MLWP_MIN_FILE_BYTES or not head_bytes:
        # Fail closed on truncated/corrupt S3 uploads (e.g. ~72 MB partial files).
        return {}

    fetch = range_fetcher or (lambda u, h=None, cap=MLWP_MAX_CHUNK_BYTES: _get(u, h, cap=cap))
    stations: dict[str, tuple[float, float]] = {}
    for target in targets:
        stations.setdefault(
            str(target["station_id"]).upper(),
            (float(target["latitude"]), float(target["longitude"])),
        )
    def _default_resolve(pts: Mapping[str, tuple[float, float]]) -> dict[str, dict[str, Any]]:
        order = sorted(pts)
        mask_msg = elm.load_mask_message("ifs_0p25")
        cells = nearest_land_points(mask_msg, [pts[s] for s in order])
        out_map: dict[str, dict[str, Any]] = {}
        for st_k, cell in zip(order, cells):
            if isinstance(cell, Mapping) and cell.get("latitude") is not None and cell.get("longitude") is not None:
                out_map[st_k] = {
                    "latitude": float(cell["latitude"]),
                    "longitude": float(cell["longitude"]),
                    "moved": bool(cell.get("moved", False)),
                }
            else:
                la, lo = pts[st_k]
                out_map[st_k] = {"latitude": float(la), "longitude": float(lo), "moved": False}
        return out_map

    resolve = land_resolver or _default_resolve
    placed = resolve(stations)

    step_hours = int(SPECS[product].step_hours)
    rf = CachedRangeFile(url, get=fetch, size=int(size), first=head_bytes, block=MLWP_HEADER_BYTES)
    try:
        with h5py.File(rf, "r") as h5:
            ds = h5["t2"]
            n_t = int(ds.shape[0])
            h_sh = (int(ds.shape[1]), int(ds.shape[2]))
            is_comp = ds.compression == "gzip"
            is_shuf = bool(ds.shuffle)
            spans: list[tuple[int, int, int, bool]] = []
            for step in union:
                k = int(step) // step_hours
                if not (0 <= k < n_t):
                    continue
                info = ds.id.get_chunk_info_by_coord((k, 0, 0))
                if info.byte_offset is not None and info.size and int(info.size) <= MLWP_MAX_CHUNK_BYTES:
                    spans.append((int(step), int(info.byte_offset), int(info.size), bool(info.filter_mask & 1)))
    except Exception:  # noqa: BLE001 -- corrupt HDF5 header/checksum fails closed
        return {}

    if not spans:
        return {}

    station_rc: list[tuple[str, int, int, dict[str, Any]]] = []
    for st, info_cell in sorted(placed.items()):
        if not info_cell:
            continue
        clat, clon = float(info_cell["latitude"]), float(info_cell["longitude"])
        j = round((90.0 - clat) / 0.25)
        i = round((clon % 360.0) / 0.25) % h_sh[1]
        if 0 <= j < h_sh[0] and 0 <= i < h_sh[1]:
            station_rc.append((st, j, i, dict(info_cell)))
    if not station_rc:
        return {}

    def _read_span(item: tuple[int, int, int, bool]) -> tuple[int, dict[str, float]]:
        step, off, sz_c, skip_f = item
        raw = fetch(url, {"Range": f"bytes={off}-{off + sz_c - 1}"}, cap=MLWP_MAX_CHUNK_BYTES)
        if not raw:
            return step, {}
        arr = _decode_mlwp_chunk_fast(
            raw,
            compressed=(is_comp and not skip_f),
            shuffled=(is_shuf and not skip_f),
            shape=h_sh,
        )
        svals: dict[str, float] = {}
        for st, j, i, _cell in station_rc:
            kelvin = float(arr[j, i])
            if 180.0 <= kelvin <= 340.0:
                temp_c = kelvin - 273.15
                if -70.0 < temp_c < 65.0:
                    svals[st] = round(temp_c, 3)
        del arr, raw
        return step, svals

    by_step: dict[int, dict[str, float]] = {}
    for step, svals in deadline_pool_map(MLWP_STEP_WORKERS, _read_span, spans):
        if svals:
            by_step[step] = svals

    results: dict[tuple[str, str], dict[str, Any]] = {}
    for key, steps in wanted.items():
        st_u = key[0].upper()
        curve = {step: by_step[step][st_u] for step in steps if step in by_step and st_u in by_step[step]}
        if not curve:
            continue
        cell_meta = placed.get(st_u) or {}
        src_url = url
        if cell_meta.get("moved"):
            src_url += f"#land_cell={float(cell_meta['latitude']):.5f},{float(cell_meta['longitude']):.5f}"
        entry: dict[str, Any] = {
            "hourly_c": curve,
            "hours_wanted": len(steps),
            "source_url": src_url,
        }
        if lm_dt is not None:
            entry["knowable_at"] = lm_dt
        results[key] = entry
    return results


def fetch_run_for_targets(
    *,
    product: str,
    run_init: datetime,
    targets: Sequence[Mapping[str, Any]],
    reader: Callable[[str, datetime, int], bytes | None] | None = None,
    mask_reader: Callable[[str, datetime], bytes | None] | None = None,
    decode: Callable[..., tuple[float, float]] = nearest_point_kelvin,
    land: Callable[[bytes, list[tuple[float, float]]], list[Any]] = nearest_land_points,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Every target's local-day curve (step -> C) from one read per step.

    ``reader``/``mask_reader``/``decode``/``land`` are the network and eccodes
    seams (tests replace them).  A station no land cell within reach can place
    is left out; a run without its mask is not read at all rather than read at
    an unchecked cell.
    """

    if product not in SPECS:
        raise ContractError("native_deterministic_product_unknown")
    if product == "ICON_GLOBAL":
        return fetch_icon_run_for_targets(run_init=run_init, targets=targets, reader=reader)
    if product == "UKMO_GLOBAL":
        return fetch_ukmo_run_for_targets(run_init=run_init, targets=targets, mask_reader=mask_reader, land=land)
    if product == "AURO_IFS":
        return fetch_mlwp_run_for_targets(product=product, run_init=run_init, targets=targets)
    read = reader or (lambda p, r, s: read_message(p, r, s))
    read_mask = mask_reader or mask_message
    wanted: dict[tuple[str, str], list[int]] = {}
    for target in targets:
        key = (str(target["station_id"]), target["event_date"].isoformat())
        wanted[key] = local_day_steps(
            product=product, run_init=run_init, event_date=target["event_date"],
            utc_offset_hours=int(target["utc_offset_hours"]),
        )
    union = sorted({step for steps in wanted.values() for step in steps})
    if not union:
        return {}
    if product == "ARPEGE" and reader is None:
        # Every package's message table in one parallel walk, before the steps.
        prepare_arpege(run_init, union)
    mask = read_mask(product, run_init)
    if mask is None:
        return {}
    stations: dict[str, tuple[float, float]] = {}
    for target in targets:
        stations.setdefault(
            str(target["station_id"]), (float(target["latitude"]), float(target["longitude"]))
        )
    order = sorted(stations)
    sampled = dict(zip(order, land(mask, [stations[s] for s in order])))
    values: dict[tuple[str, str], dict[int, float]] = {key: {} for key in wanted}
    placed = [s for s in order if sampled.get(s) is not None]
    # One grid search per station per run, proven against eccodes on the
    # first message of each grid (``GridPointReader``); a station it cannot
    # prove is read by the eccodes search itself.  Only on the real decoder:
    # a test seam replaces ``decode`` and the fast path with it.
    grid_reader = (
        RegularLatLonReader([
            (float(sampled[s]["latitude"]), float(sampled[s]["longitude"])) for s in placed
        ])
        if decode is nearest_point_kelvin else None
    )
    # Hourly products read three times the steps; their requests are latency-bound.
    workers = FETCH_WORKERS * 2 if SPECS[product].step_hours == 1 else FETCH_WORKERS
    for step, message in deadline_pool_map(
        workers, lambda s: (s, read(product, run_init, s)), union
    ):
        if message is None:
            continue
        fast = grid_reader.kelvin(message) if grid_reader is not None else [None] * len(placed)
        by_station = dict(zip(placed, fast))
        cache: dict[str, float] = {}
        for key, steps in wanted.items():
            if step not in steps:
                continue
            point = sampled.get(key[0])
            if point is None:
                continue
            if key[0] not in cache:
                kelvin = by_station.get(key[0])
                if kelvin is None:
                    kelvin, _distance = decode(
                        message, latitude=float(point["latitude"]), longitude=float(point["longitude"]),
                    )
                if not 180.0 <= float(kelvin) <= 340.0:
                    raise ContractError("native_deterministic_value_out_of_range")
                cache[key[0]] = float(kelvin) - 273.15
            values[key][step] = cache[key[0]]
    results: dict[tuple[str, str], dict[str, Any]] = {}
    for key, steps in wanted.items():
        point = sampled.get(key[0])
        if point is None:
            continue
        url = run_directory_url(product, run_init)
        if point.get("moved"):
            url += f"#land_cell={float(point['latitude']):.5f},{float(point['longitude']):.5f}"
        results[key] = {"hourly_c": values[key], "hours_wanted": len(steps), "source_url": url}
    return results


__all__ = [
    "MAX_CAPTURE_STEP", "SPECS", "arpege_group", "arpege_message_table", "close_client",
    "fetch_icon_run_for_targets", "fetch_run_for_targets", "icon_invariant_url",
    "icon_station_cells", "index_url", "local_day_steps", "mask_message",
    "HEAVY_PRODUCTS", "fetch_ukmo_run_for_targets", "parse_ecmwf_index", "production_network_strained", "parse_grib2_header", "parse_noaa_idx", "place_on_cells",
    "ukmo_land_cells", "ukmo_step_values",
    "prepare_arpege", "read_message", "run_directory_url", "run_published", "step_url",
]
