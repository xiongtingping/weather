"""Ranged capture of JMA MSM 2-metre temperature for one grid cell.

Why this family exists at all: RCSS is the one station that failed all five
dimensions of the systemic-failure diagnosis, and the bias layer has been
unable to correct it all month -- +5.75C of correction applied and +1.4C of
centre error still standing.  The reason is resolution.  Songshan sits on the
floor of the Taipei basin at eight metres, ringed by 500-1000m hills; a 25 km
global cell averages the hills into the airfield and runs structurally cold.
MSM's 5 km cell ``[451,25]`` sits at ~60 m hypsometric terrain height -- much
closer to the basin floor than coarse global grids, and elevated above the 8 m
airfield enough that L1 terrain lapse correction still matters.  Measured
day-ahead against sixty days of settled truth, its distribution beat the served
posterior on CRPS, NLL and Brier, and kept beating it with the three best days
removed.

Why the capture is ranged.  JMA writes each file as a *single* GRIB2 message
with sections 4-5-6-7 repeated once per field, so a message-level walk finds
one message the size of the whole object and concludes there is nothing to
range into.  There is: a field's section group is about 356 KB against the
file's 75 MB, and the group can be lifted out and re-assembled with the
shared sections into a single-field message eccodes opens.  Measured
2026-08-27 on a real file: 366 KB downloaded instead of 75 MB, 210x.

Groups are near-regular in size, so the field wanted is found by estimating
its index from the stride and walking the short distance from there rather
than from the front -- a hundred groups of walking is a hundred round trips
that buy nothing.

One connection with keep-alive, for the reason the ECMWF archive states in
its own client: a fresh client per range re-handshakes every time, and the
first version of this took 146 seconds for one field because of it.
"""

from __future__ import annotations

import ctypes
import struct
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Mapping

import httpx

from .contracts import ContractError
from .pass_deadline import (
    PassDeadlineExceeded,
    deadline_spent as _deadline_spent,
    pass_deadline,
    seconds_left as pass_deadline_seconds_left,
    set_pass_deadline,
)
from .dwd_icon_eps_archive import _eccodes
from .resource_bounds import assert_process_memory_budget

SYSTEM_ID = "JMA_MSM_POINT"
FAMILY_ID = "JMA_MSM"
PROVIDER_ID = "JMA_RJTD"
TRANSPORT_PROVIDER_ID = "RISH_KYOTO_JMA_ARCHIVE"
# The roster this lane is ruled in at, from the 46-pair sweep.  RKSI
# missed the NLL gate on that window and is captured anyway: the corpus
# is what future gates re-ask, and a station that stops being captured
# can never earn the seat back.  It lives here, not in the capture
# script, because the board reports the ruling too -- and a board that
# infers the roster from which rows exist yet would call a station whose
# turn has not come "measured reversed", which is a different claim.
CAPTURE_STATIONS = (
    ("RCSS", 25.0697, 121.5525, "Asia/Taipei"),
    ("RJTT", 35.553, 139.781, "Asia/Tokyo"),
    ("RKPK", 35.179, 128.938, "Asia/Seoul"),
    ("RKSI", 37.469, 126.451, "Asia/Seoul"),
    # Added 2026-09-07.  These two were never in the 46-pair sweep, and are
    # captured on the newer criterion: this is the only regional system
    # measured to help P1 (-0.634 nat over 46 station-days, charter 99),
    # its domain begins at 120E, and both of these fall inside it -- the
    # real GRIB transport returns a full local day for each.  Capture is
    # not admission; the serving gate decides separately, per system, and
    # a station never captured can never be measured at all.
    ("ZSPD", 31.146, 121.800, "Asia/Shanghai"),
    ("ZSQD", 36.362, 120.087, "Asia/Shanghai"),
)
ARCHIVE_ROOT = (
    "http://database.rish.kyoto-u.ac.jp/arch/jmadata/data/gpv/original"
)
# The published surface products, and the forecast-hour span each covers.
# Named rather than derived: a file that does not exist is a capture gap and
# should say so, not be silently skipped by a range computation.
SURFACE_SPANS = (
    (0, 15, "FH00-15"),
    (16, 33, "FH16-33"),
    (34, 39, "FH34-39"),
    (40, 51, "FH40-51"),
    (52, 78, "FH52-78"),
)
# 2-metre temperature: discipline 0, category 0, number 0, above ground.
PARAM_CATEGORY = 0
PARAM_NUMBER = 0
SURFACE_TYPE = 103
# Hypsometric terrain derivation fields (FH=0 in Lsurf): PRMSL (3,1,101) & PRES (3,0,1).
PRMSL_SPEC = (3, 1, 101)
PRES_SPEC = (3, 0, 1)
TMP2M_SPEC = (PARAM_CATEGORY, PARAM_NUMBER, SURFACE_TYPE)
DRY_AIR_R = 287.05
STANDARD_G = 9.80665
# Lateral boundary relaxation / sponge guard: reject cells within 10 grid steps
# (~55-60 km) of any domain edge (e.g. ZSQD at col=1, 5.6 km from 120.0E).
MIN_BOUNDARY_CELLS = 10
# Measured on 2026-08-26: 34 + 21 + 6 + 364363.  Only ever a starting guess
# for where to look; every candidate is confirmed by reading its own header.
NOMINAL_GROUP_STRIDE = 364_424
FIRST_GROUP_OFFSET = 109
MAX_WALK_GROUPS = 24

_CLIENT_LOCAL = threading.local()


def _client() -> httpx.Client:
    client = getattr(_CLIENT_LOCAL, "client", None)
    if client is None:
        client = httpx.Client(
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(60.0),
            limits=httpx.Limits(
                max_connections=1,
                max_keepalive_connections=1,
                keepalive_expiry=60.0,
            ),
        )
        _CLIENT_LOCAL.client = client
    return client


def close_client() -> None:
    """Release this thread's connection.  Callers own process lifetime."""

    client = getattr(_CLIENT_LOCAL, "client", None)
    if client is not None:
        client.close()
        _CLIENT_LOCAL.client = None


@dataclass(frozen=True)
class MsmField:
    """One decoded field and the provenance that makes it citable."""

    run_init_utc: str
    forecast_hour: int
    value_c: float
    grid_row: int
    grid_col: int
    grid_elevation_hint: str
    source_url: str
    bytes_downloaded: int


def file_url(run_init: datetime, span_label: str) -> str:
    stamp = run_init.strftime("%Y%m%d%H%M%S")
    return (
        f"{ARCHIVE_ROOT}/{run_init:%Y/%m/%d}"
        f"/Z__C_RJTD_{stamp}_MSM_GPV_Rjp_Lsurf_{span_label}_grib2.bin"
    )


# A third-party mirror times out and drops connections; the ICON lane is on
# record for how brittle a regional capture path can be.  A transient network
# fault is not evidence about the archive and must not be allowed to look
# like one, so ranges retry with backoff and only a real status refuses.
RANGE_ATTEMPTS = 4
RANGE_BACKOFF_SECONDS = 2.0
MAX_RANGE_BYTES = 8 * 1024 * 1024
MAX_RUN_RANGE_BYTES = 64 * 1024 * 1024
MAX_RUN_RANGES = 4096
_RUN_RANGE_LOCAL = threading.local()


class JmaMsmPassDeadlineExceeded(PassDeadlineExceeded):
    """The pass ran out of wall clock inside a fetch, not between them.

    The clock itself is ``pass_deadline``'s, shared with the other archive
    clients; this lane's name for it stays so its callers read the same.
    """


def _range(url: str, start: int, length: int) -> bytes:
    if length <= 0:
        return b""
    if length > MAX_RANGE_BYTES:
        raise ContractError("jma_msm_archive_range_too_large")
    end = start + length - 1
    last: Exception | None = None
    for attempt in range(RANGE_ATTEMPTS):
        # A partial response is discarded if the pass deadline is spent.
        if _deadline_spent():
            raise JmaMsmPassDeadlineExceeded(
                "jma_msm_archive_pass_deadline_exceeded"
            )
        try:
            with _client().stream(
                "GET", url,
                headers={"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"},
            ) as response:
                status = response.status_code
                if status == 206:
                    span, _, object_size = response.headers.get("Content-Range", "").partition("/")
                    if span != f"bytes {start}-{end}" or not object_size.isdecimal() or int(object_size) <= end:
                        raise ContractError("jma_msm_archive_range_mismatch")
                    data = bytearray()
                    for chunk in response.iter_raw(chunk_size=16 * 1024):
                        if _deadline_spent():
                            raise JmaMsmPassDeadlineExceeded("jma_msm_archive_pass_deadline_exceeded")
                        if len(data) + len(chunk) > length:
                            raise ContractError("jma_msm_archive_range_too_long")
                        data.extend(chunk)
                    if len(data) != length:
                        raise ContractError("jma_msm_archive_range_short")
                    return bytes(data)
        except httpx.HTTPError as exc:
            last = exc
            # The pooled connection may be the thing that died; drop it so
            # the retry dials fresh rather than reusing a broken socket.
            close_client()
            if _deadline_spent():
                raise JmaMsmPassDeadlineExceeded(
                    "jma_msm_archive_pass_deadline_exceeded"
                ) from exc
            time.sleep(RANGE_BACKOFF_SECONDS * (attempt + 1))
            continue
        if status in (429, 500, 502, 503, 504):
            last = ContractError(f"jma_msm_archive_range_status_{status}")
            if _deadline_spent():
                raise JmaMsmPassDeadlineExceeded(
                    "jma_msm_archive_pass_deadline_exceeded"
                ) from last
            time.sleep(RANGE_BACKOFF_SECONDS * (attempt + 1))
            continue
        raise ContractError(f"jma_msm_archive_range_status_{status}")
    raise ContractError(
        f"jma_msm_archive_range_unreachable:{type(last).__name__}"
    )


@dataclass
class _RunRanges:
    """One run's verified ranges, shared by every station and local day."""

    run_init: datetime
    chunks: dict[tuple[str, int, int], bytes] = field(default_factory=dict)
    downloaded: int = 0

    def read(self, url: str, start: int, length: int) -> bytes:
        if _deadline_spent():
            raise JmaMsmPassDeadlineExceeded("jma_msm_archive_pass_deadline_exceeded")
        key = (url, start, length)
        cached = self.chunks.get(key)
        if cached is not None:
            return cached
        if len(self.chunks) >= MAX_RUN_RANGES or self.downloaded + length > MAX_RUN_RANGE_BYTES:
            raise ContractError("jma_msm_archive_run_range_budget_exceeded")
        data = _range(url, start, length)
        self.chunks[key] = data
        self.downloaded += len(data)
        return data


def _section_header(
    url: str, offset: int, read: Callable[[str, int, int], bytes] = _range,
) -> tuple[int, int]:
    head = read(url, offset, 5)
    if len(head) < 5:
        raise ContractError("jma_msm_archive_section_header_short")
    return struct.unpack(">I", head[0:4])[0], head[4]


def _shared_prefix(
    url: str, read: Callable[[str, int, int], bytes] = _range,
) -> tuple[bytes, dict[int, bytes], int]:
    """Message header plus the sections every field in the file shares."""

    head = read(url, 0, 16)
    if len(head) < 16 or head[:4] != b"GRIB" or head[7] != 2:
        raise ContractError("jma_msm_archive_not_grib2")
    prefix = read(url, 16, 4096)
    position = 0
    shared: dict[int, bytes] = {}
    while position + 5 <= len(prefix):
        length = struct.unpack(">I", prefix[position:position + 4])[0]
        section = prefix[position + 4]
        if section not in (1, 2, 3) or length <= 0:
            break
        if position + length > len(prefix):
            raise ContractError("jma_msm_archive_shared_section_truncated")
        shared[section] = prefix[position:position + length]
        position += length
    if 1 not in shared or 3 not in shared:
        raise ContractError("jma_msm_archive_shared_sections_missing")
    return head, shared, 16 + position


def _group_at(url: str, offset: int) -> tuple[int, int, int] | None:
    """Read one section-4 product definition: (category, number, hour)."""

    length, section = _section_header(url, offset)
    if section != 4:
        return None
    body = _range(url, offset, length)
    if len(body) < 23:
        raise ContractError("jma_msm_archive_product_section_short")
    return body[9], body[10], struct.unpack(">I", body[18:22])[0], body[22]


def _group_total(url: str, offset: int) -> int:
    total = 0
    cursor = offset
    for _ in range(4):
        length, _section = _section_header(url, cursor)
        total += length
        cursor += length
    return total


def _grid_cell_index(
    latitude: float,
    longitude: float,
    *,
    ni: int,
    nj: int,
    first_lat: float,
    first_lon: float,
    di: float,
    dj: float,
    j_scans_positively: int = 0,
    i_scans_negatively: int = 0,
    min_boundary_cells: int = MIN_BOUNDARY_CELLS,
) -> tuple[int, int, int]:
    """Signed regular lat-lon cell index with explicit domain and sponge-zone guards.

    Never uses ``abs()``: a station west of ``first_lon`` (e.g. < 120.0E) or
    north of ``first_lat`` produces a negative index and fails closed rather
    than mirroring back inside the grid.
    """

    if ni <= 0 or nj <= 0 or di <= 0.0 or dj <= 0.0:
        raise ContractError("jma_msm_archive_grid_geometry_invalid")
    row = round(
        (latitude - first_lat) / dj if j_scans_positively else (first_lat - latitude) / dj
    )
    col = round(
        (first_lon - longitude) / di if i_scans_negatively else (longitude - first_lon) / di
    )
    if not (0 <= row < nj and 0 <= col < ni):
        raise ContractError("jma_msm_archive_station_outside_grid")
    margin = max(0, int(min_boundary_cells))
    if margin and (
        row < margin or row >= nj - margin or col < margin or col >= ni - margin
    ):
        raise ContractError("jma_msm_archive_station_in_boundary_zone")
    return row, col, row * ni + col


def _decode_grid_message(
    head: bytes, shared: dict[int, bytes], group: bytes,
) -> tuple[list[float], dict[str, Any]]:
    """Decode one re-assembled single-field GRIB2 message into flat values + geometry."""

    body = b"".join(shared[key] for key in sorted(shared))
    message = (
        head[:8]
        + struct.pack(">Q", 16 + len(body) + len(group) + 4)
        + body + group + b"7777"
    )
    library = _eccodes()
    buffer = ctypes.create_string_buffer(message, len(message))
    handle = library.codes_handle_new_from_message(
        None, buffer, ctypes.c_size_t(len(message))
    )
    if not handle:
        raise ContractError("jma_msm_archive_message_unreadable")
    try:
        def gl(key: str, *, default: int | None = None) -> int:
            out = ctypes.c_long()
            if library.codes_get_long(
                handle, key.encode(), ctypes.byref(out)
            ) != 0:
                if default is not None:
                    return default
                raise ContractError(f"jma_msm_archive_key_missing_{key}")
            return out.value

        size = ctypes.c_size_t()
        library.codes_get_size(handle, b"values", ctypes.byref(size))
        values = (ctypes.c_double * size.value)()
        count = ctypes.c_size_t(size.value)
        library.codes_get_double_array(
            handle, b"values", values, ctypes.byref(count)
        )
        ni = gl("Ni")
        nj = gl("Nj", default=(size.value // ni if ni > 0 else 0))
        geom = {
            "ni": ni,
            "nj": nj,
            "size": int(size.value),
            "first_lat": gl("latitudeOfFirstGridPoint") / 1e6,
            "first_lon": gl("longitudeOfFirstGridPoint") / 1e6,
            "di": gl("iDirectionIncrement") / 1e6,
            "dj": gl("jDirectionIncrement") / 1e6,
            "j_scans_positively": gl("jScansPositively", default=0),
            "i_scans_negatively": gl("iScansNegatively", default=0),
        }
        return [float(values[i]) for i in range(size.value)], geom
    finally:
        library.codes_handle_delete(handle)


def _decode_cell(
    head: bytes, shared: dict[int, bytes], group: bytes,
    latitude: float, longitude: float,
) -> tuple[float, str]:
    """One cell out of a re-assembled single-field message."""

    values, geom = _decode_grid_message(head, shared, group)
    row, col, cell = _grid_cell_index(
        latitude,
        longitude,
        ni=geom["ni"],
        nj=geom["nj"],
        first_lat=geom["first_lat"],
        first_lon=geom["first_lon"],
        di=geom["di"],
        dj=geom["dj"],
        j_scans_positively=geom["j_scans_positively"],
        i_scans_negatively=geom["i_scans_negatively"],
    )
    if not 0 <= cell < geom["size"]:
        raise ContractError("jma_msm_archive_station_outside_grid")
    kelvin = float(values[cell])
    if not 180.0 <= kelvin <= 340.0:
        raise ContractError("jma_msm_archive_value_out_of_range")
    return (
        kelvin - 273.15,
        f"[{row},{col}] {geom['first_lat']:.3f}N/{geom['first_lon']:.3f}E"
        f" step {geom['di']:.4f}x{geom['dj']:.4f}",
    )


def fetch_field(
    *, run_init: datetime, forecast_hour: int, latitude: float,
    longitude: float,
) -> MsmField:
    """The 2-metre temperature at one grid cell, in Celsius."""

    span = next(
        (label for low, high, label in SURFACE_SPANS
         if low <= forecast_hour <= high),
        None,
    )
    if span is None:
        raise ContractError("jma_msm_archive_forecast_hour_unpublished")
    url = file_url(run_init, span)
    downloaded = 0

    head, shared, first_group = _shared_prefix(url)
    downloaded += 16 + 4096
    total = struct.unpack(">Q", head[8:16])[0]

    # Walk group by group from the first one, reading each group's whole
    # front matter in a single range: sections 4, 5 and 6 are 34, 21 and 6
    # bytes and section 7's header is five more, so seventy bytes yields both
    # the product definition and every length needed to step over the field.
    # An estimate-and-jump was tried first and is not sound -- an estimated
    # offset does not land on a section boundary, and a walk that starts off
    # one reads garbage where a header should be.  One request per group over
    # a hundred groups is a second or two on a kept-alive connection; it was
    # only slow when every range spawned its own process.
    found: int | None = None
    offset = first_group
    groups = 0
    while offset < total - 4 and groups < 400:
        front = _range(url, offset, 70)
        downloaded += 70
        if len(front) < 66:
            break
        length4 = struct.unpack(">I", front[0:4])[0]
        if front[4] != 4 or length4 < 23:
            break
        category, number = front[9], front[10]
        hour = struct.unpack(">I", front[18:22])[0]
        surface = front[22]
        groups += 1
        if (
            category == PARAM_CATEGORY
            and number == PARAM_NUMBER
            and surface == SURFACE_TYPE
            and hour == forecast_hour
        ):
            found = offset
            break
        cursor = offset + length4
        stride = length4
        ok = True
        for _ in range(3):
            relative = cursor - offset
            if relative + 5 <= len(front):
                length = struct.unpack(
                    ">I", front[relative:relative + 4]
                )[0]
            else:
                length, _section = _section_header(url, cursor)
                downloaded += 5
            if length <= 0:
                ok = False
                break
            cursor += length
            stride += length
        if not ok:
            break
        offset += stride

    group = b""
    cursor = found
    for _ in range(4):
        length, _section = _section_header(url, cursor)
        group += _range(url, cursor, length)
        downloaded += length + 5
        cursor += length

    values, geom = _decode_grid_message(head, shared, group)
    row, col, cell = _grid_cell_index(
        latitude,
        longitude,
        ni=geom["ni"],
        nj=geom["nj"],
        first_lat=geom["first_lat"],
        first_lon=geom["first_lon"],
        di=geom["di"],
        dj=geom["dj"],
        j_scans_positively=geom["j_scans_positively"],
        i_scans_negatively=geom["i_scans_negatively"],
    )
    if not 0 <= cell < geom["size"]:
        raise ContractError("jma_msm_archive_station_outside_grid")
    kelvin = float(values[cell])
    # A physically impossible value is a decode fault, not weather.
    if not 180.0 <= kelvin <= 340.0:
        raise ContractError("jma_msm_archive_value_out_of_range")

    return MsmField(
        run_init_utc=run_init.astimezone(timezone.utc)
        .isoformat().replace("+00:00", "Z"),
        forecast_hour=forecast_hour,
        value_c=kelvin - 273.15,
        grid_row=row,
        grid_col=col,
        grid_elevation_hint=f"{geom['first_lat']:.3f}N/{geom['first_lon']:.3f}E"
                            f" step {geom['di']:.4f}x{geom['dj']:.4f}",
        source_url=url,
        bytes_downloaded=downloaded,
    )


def fetch_hypsometric_elevations(
    *, run_init: datetime, points: Mapping[str, tuple[float, float]],
) -> dict[str, dict[str, Any]]:
    """Derive exact JMA_MSM model terrain elevation (m) from FH00 PRMSL, PRES & T2m.

    JMA_MSM ``Lsurf`` GRIB2 does not publish a separate orography field, but
    its ``FH00`` surface pressure (PRES, cat=3 num=0 surf=1) and mean sea-level
    pressure (PRMSL, cat=3 num=1 surf=101) recover the static model elevation
    via the hypsometric equation ``H = (R_d * T / g) * ln(PRMSL / PRES)``.
    """

    import math  # noqa: PLC0415

    if not points:
        return {}
    url = file_url(run_init, "FH00-15")
    head, shared, first_group = _shared_prefix(url)
    total = struct.unpack(">Q", head[8:16])[0]
    wanted_specs = {
        PRMSL_SPEC: "prmsl",
        PRES_SPEC: "pres",
        TMP2M_SPEC: "t2m",
    }
    grids: dict[str, list[float]] = {}
    geom: dict[str, Any] | None = None
    offset = first_group
    groups = 0
    while offset < total - 4 and groups < 32 and len(grids) < len(wanted_specs):
        front = _range(url, offset, 70)
        if len(front) < 66 or front[4] != 4:
            break
        length4 = struct.unpack(">I", front[0:4])[0]
        cat, num = front[9], front[10]
        hour = struct.unpack(">I", front[18:22])[0]
        surface = front[22]
        groups += 1
        lengths = [length4]
        cursor = offset + length4
        for _ in range(3):
            rel = cursor - offset
            if rel + 5 <= len(front):
                ln = struct.unpack(">I", front[rel:rel + 4])[0]
            else:
                ln, _ = _section_header(url, cursor)
            if ln <= 0:
                lengths = []
                break
            lengths.append(ln)
            cursor += ln
        if not lengths:
            break
        key = wanted_specs.get((cat, num, surface))
        if hour == 0 and key is not None and key not in grids:
            group_size = sum(lengths)
            group = front[:group_size]
            if len(group) < group_size:
                group += _range(url, offset + len(group), group_size - len(group))
            vals, g = _decode_grid_message(head, shared, group)
            grids[key] = vals
            geom = g
        offset += sum(lengths)

    if geom is None or len(grids) < len(wanted_specs):
        raise ContractError("jma_msm_archive_hypsometric_fields_missing")

    out: dict[str, dict[str, Any]] = {}
    for station, (lat, lon) in sorted(points.items()):
        row, col, cell = _grid_cell_index(
            float(lat),
            float(lon),
            ni=geom["ni"],
            nj=geom["nj"],
            first_lat=geom["first_lat"],
            first_lon=geom["first_lon"],
            di=geom["di"],
            dj=geom["dj"],
            j_scans_positively=geom["j_scans_positively"],
            i_scans_negatively=geom["i_scans_negatively"],
        )
        prmsl = float(grids["prmsl"][cell])
        pres = float(grids["pres"][cell])
        t_k = float(grids["t2m"][cell])
        if prmsl <= 0.0 or pres <= 0.0 or not (180.0 <= t_k <= 340.0):
            raise ContractError("jma_msm_archive_hypsometric_value_invalid")
        height_m = (DRY_AIR_R * t_k / STANDARD_G) * math.log(prmsl / pres)
        cell_lat = (
            geom["first_lat"] + row * geom["dj"]
            if geom["j_scans_positively"]
            else geom["first_lat"] - row * geom["dj"]
        )
        cell_lon = (
            geom["first_lon"] - col * geom["di"]
            if geom["i_scans_negatively"]
            else geom["first_lon"] + col * geom["di"]
        )
        out[str(station).upper()] = {
            "cell_lat": round(cell_lat, 5),
            "cell_lon": round(cell_lon, 5),
            "height_m": round(max(0.0, height_m), 1),
            "source": f"{url}#hypsometric(PRMSL,PRES,TMP2m)",
        }
    return out


def local_day_hours(
    *, run_init: datetime, event_date: date, utc_offset_hours: int
) -> list[int]:
    """Forecast hours of this run that fall inside the station's local day.

    The day a market settles on is the station's own calendar day, so which
    forecast hours matter is a property of the station's offset and not of
    the run.  Hours outside what the run publishes are dropped by the caller
    when the file that would hold them does not exist.
    """

    start_local = datetime.combine(
        event_date, datetime.min.time(), tzinfo=timezone.utc
    ) - timedelta(hours=utc_offset_hours)
    hours = []
    for step in range(0, 79):
        stamp = run_init + timedelta(hours=step)
        if start_local <= stamp < start_local + timedelta(days=1):
            hours.append(step)
    return hours


def fetch_day_maximum(
    *, run_init: datetime, event_date: date, utc_offset_hours: int,
    latitude: float, longitude: float,
) -> dict[str, Any]:
    """The forecast daily maximum for one station's local day, in one walk.

    Calling ``fetch_field`` once per hour restarts the section walk every
    time, and the walk is the expensive half -- measured, twenty-four hours
    cost 478 seconds that way against twenty-two for a single field.  Every
    hour a file holds is collected in one pass instead, so the cost is one
    walk per file rather than one per hour.
    """

    wanted = set(local_day_hours(
        run_init=run_init, event_date=event_date,
        utc_offset_hours=utc_offset_hours,
    ))
    ranges = getattr(_RUN_RANGE_LOCAL, "ranges", None)
    if ranges is None or ranges.run_init != run_init:
        ranges = _RunRanges(run_init)
        _RUN_RANGE_LOCAL.ranges = ranges
    assert_process_memory_budget(projected_bytes=MAX_RUN_RANGE_BYTES - ranges.downloaded + MAX_RANGE_BYTES)
    downloaded_before = ranges.downloaded
    by_span: dict[str, list[int]] = {}
    for hour in sorted(wanted):
        for low, high, label in SURFACE_SPANS:
            if low <= hour <= high:
                by_span.setdefault(label, []).append(hour)
                break

    values: dict[int, float] = {}
    geometry = ""
    for label, hours in sorted(by_span.items()):
        url = file_url(run_init, label)
        try:
            head, shared, first_group = _shared_prefix(url, ranges.read)
        except ContractError as exc:
            # A file the archive has not published is a gap in the day, and
            # the caller decides whether a partial day is usable.  It is not
            # an error here.
            if str(exc) != "jma_msm_archive_range_status_404":
                raise
            continue
        total = struct.unpack(">Q", head[8:16])[0]
        remaining = set(hours)
        offset = first_group
        groups = 0
        while offset < total - 4 and groups < 400 and remaining:
            front = ranges.read(url, offset, 70)
            if len(front) < 66 or front[4] != 4:
                break
            length4 = struct.unpack(">I", front[0:4])[0]
            category, number = front[9], front[10]
            hour = struct.unpack(">I", front[18:22])[0]
            surface = front[22]
            groups += 1
            lengths = [length4]
            cursor = offset + length4
            for _ in range(3):
                relative = cursor - offset
                if relative + 5 <= len(front):
                    length = struct.unpack(
                        ">I", front[relative:relative + 4]
                    )[0]
                else:
                    length, _section = _section_header(url, cursor, ranges.read)
                if length <= 0:
                    lengths = []
                    break
                lengths.append(length)
                cursor += length
            if not lengths:
                break
            if (
                category == PARAM_CATEGORY
                and number == PARAM_NUMBER
                and surface == SURFACE_TYPE
                and hour in remaining
            ):
                group_size = sum(lengths)
                group = front[:group_size]
                if len(group) < group_size:
                    group += ranges.read(url, offset + len(group), group_size - len(group))
                value, geometry = _decode_cell(
                    head, shared, group, latitude, longitude
                )
                values[hour] = value
                remaining.discard(hour)
            offset += sum(lengths)

    if not values:
        raise ContractError("jma_msm_archive_day_empty")
    return {
        "run_init_utc": run_init.astimezone(timezone.utc)
        .isoformat().replace("+00:00", "Z"),
        "event_date": event_date.isoformat(),
        "forecast_tmax_c": max(values.values()),
        # Charter 95 (P1 lane): the curve itself, forecast hour -> °C.
        "hourly_c": dict(sorted(values.items())),
        "hours_covered": sorted(values),
        "hours_wanted": sorted(wanted),
        "complete": set(values) == wanted,
        "grid_geometry": geometry,
        "bytes_downloaded": ranges.downloaded - downloaded_before,
    }
