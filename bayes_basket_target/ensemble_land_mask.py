"""Static official land-sea mask resolution for the regular-grid global ensembles.

All five regular-grid native global ensemble systems share the exact same
dual-threshold coastal land-cell rule as the deterministic point decoders
(``noaa_conus_archive.nearest_land_points``):
  - ``STAY_LAND_FRACTION_MIN = 0.30``: coastal mixed cells (e.g. KLAX 0.44,
    RJTT 0.41) stay in place to preserve marine-moderated airport climates.
  - ``LAND_FRACTION_MIN = 0.50``: pure-water nearest cells (< 0.30, e.g.
    GEFS/GEM 0.5 deg ocean/lake cells at ZSPD, CYYZ, RKPK, LTFM, KSFO, NZWN,
    OEJN, WMKK, RJTT, RKSI; AIGEFS 0.25 deg at RJTT/RKSI/WSSS/ZGSZ/ZSPD;
    IFS/AIFS 0.25 deg at WSSS) relocate to the nearest land cell (>= 0.50)
    within ``max(MAX_LAND_SEARCH_KM, LAND_SEARCH_SPACINGS * spacing)``.

Land masks are time-invariant per model grid, so each grid's official mask
GRIB2 message is fetched once and cached atomically on disk under
``data/runtime/official_nwp_sources/land_masks/`` -- adding zero network
latency or failure surface to routine ensemble capture cycles.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Any, Mapping, Sequence

from .contracts import ContractError
from .noaa_conus_archive import (
    LAND_FRACTION_MIN,
    STAY_LAND_FRACTION_MIN,
    _is_valid_grib2_message,
    _mark_range,
    _range_get,
    nearest_land_points,
)

ROOT = Path(__file__).resolve().parents[1]
LAND_MASK_DIR = Path(
    os.environ.get("PM_ENSEMBLE_LAND_MASK_DIR")
    or ROOT / "data" / "runtime" / "official_nwp_sources" / "land_masks"
)
GRID_IDS: tuple[str, ...] = ("ifs_0p25", "aifs_0p25", "gfs_0p25", "gefs_0p50")

_MEM_LOCK = threading.Lock()
_MEM_MASK_CACHE: dict[tuple[str, str], bytes] = {}


def _candidate_run_inits(run_init: datetime | None) -> list[datetime]:
    if run_init is not None:
        base = run_init.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        h = (base.hour // 12) * 12
        base = base.replace(hour=h)
    else:
        now = datetime.now(timezone.utc) - timedelta(hours=8)
        base = now.replace(hour=(now.hour // 12) * 12, minute=0, second=0, microsecond=0)
    return [base - timedelta(hours=12 * k) for k in range(4)]


def _fetch_official_mask(grid_id: str, *, run_init: datetime | None = None) -> tuple[bytes, str, datetime]:
    """Fetch one official land-sea mask GRIB2 message for ``grid_id``."""

    if grid_id not in GRID_IDS:
        raise ContractError(f"ensemble_land_mask_grid_unsupported:{grid_id}")

    candidates = _candidate_run_inits(run_init)
    if grid_id == "ifs_0p25":
        from . import native_deterministic_point_archive as native  # noqa: PLC0415

        for cand in candidates:
            msg = native.read_message("IFS_HRES", cand, 0, field="lsm")
            if _is_valid_grib2_message(msg):
                return msg, native.step_url("IFS_HRES", cand, 0) + "#lsm", cand
    elif grid_id == "aifs_0p25":
        from . import aifs_single_point_archive as aifs  # noqa: PLC0415

        for cand in candidates:
            msg = aifs._message(cand, 0, "lsm")
            if _is_valid_grib2_message(msg):
                return msg, aifs.step_stem(cand, 0) + "#lsm", cand
    elif grid_id == "gfs_0p25":
        from . import native_deterministic_point_archive as native  # noqa: PLC0415

        for cand in candidates:
            msg = native.read_message("GFS", cand, 0, field="LAND:surface")
            if _is_valid_grib2_message(msg):
                return msg, native.step_url("GFS", cand, 0) + "#LAND:surface", cand
    elif grid_id == "gefs_0p50":
        for cand in candidates:
            url = (
                f"https://noaa-gefs-pds.s3.amazonaws.com/"
                f"gefs.{cand:%Y%m%d}/{cand:%H}/atmos/pgrb2bp5/"
                f"gec00.t{cand:%H}z.pgrb2b.0p50.f000"
            )
            rng = _mark_range(url, ":LAND:surface:")
            if rng is None:
                continue
            msg = _range_get(url, *rng)
            if _is_valid_grib2_message(msg):
                return msg, url + "#LAND:surface", cand

    raise ContractError(f"ensemble_land_mask_unavailable:{grid_id}")


def load_mask_message(
    grid_id: str,
    *,
    run_init: datetime | None = None,
    cache_dir: Path | None = None,
) -> bytes:
    """Load the static official GRIB2 land-mask message for ``grid_id`` (disk-cached)."""

    if grid_id not in GRID_IDS:
        raise ContractError(f"ensemble_land_mask_grid_unsupported:{grid_id}")
    folder = Path(cache_dir) if cache_dir is not None else LAND_MASK_DIR
    mem_key = (str(folder.resolve()), grid_id)
    with _MEM_LOCK:
        cached = _MEM_MASK_CACHE.get(mem_key)
    if cached is not None:
        return cached

    grib_path = folder / f"{grid_id}.grib2"
    if grib_path.is_file():
        raw = grib_path.read_bytes()
        if _is_valid_grib2_message(raw):
            with _MEM_LOCK:
                _MEM_MASK_CACHE[mem_key] = raw
            return raw

    raw, source_url, fetched_init = _fetch_official_mask(grid_id, run_init=run_init)
    folder.mkdir(parents=True, exist_ok=True)
    tmp_grib = grib_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp_grib.write_bytes(raw)
    os.replace(tmp_grib, grib_path)

    meta_path = folder / f"{grid_id}.meta.json"
    meta = {
        "grid_id": grid_id,
        "source_url": source_url,
        "run_init_utc": fetched_init.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "stay_land_fraction_min": STAY_LAND_FRACTION_MIN,
        "move_land_fraction_min": LAND_FRACTION_MIN,
    }
    tmp_meta = meta_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp_meta.write_text(json.dumps(meta, sort_keys=True, indent=2), encoding="utf-8")
    os.replace(tmp_meta, meta_path)

    with _MEM_LOCK:
        _MEM_MASK_CACHE[mem_key] = raw
    return raw


def resolve_ensemble_points(
    grid_id: str,
    points: Sequence[tuple[str, float, float]],
    *,
    run_init: datetime | None = None,
    cache_dir: Path | None = None,
) -> list[tuple[str, float, float]]:
    """Map ``[(station, lat, lon), ...]`` onto coastal-aware land cells for ``grid_id``.

    Every real roster station resolves to a land cell (``moved=False`` when its
    nearest cell already meets ``STAY_LAND_FRACTION_MIN = 0.30``, else the
    nearest ``>= 0.50`` land cell).  Synthetic out-of-reach ocean coordinates
    (returning ``None``) retain their input coordinates so offline mock unit
    tests remain unaffected.
    """

    if not points:
        return []
    mask_msg = load_mask_message(grid_id, run_init=run_init, cache_dir=cache_dir)
    coords = [(float(lat), float(lon)) for _st, lat, lon in points]
    placed = nearest_land_points(mask_msg, coords)
    out: list[tuple[str, float, float]] = []
    for (station, lat, lon), cell in zip(points, placed):
        if isinstance(cell, Mapping) and cell.get("latitude") is not None and cell.get("longitude") is not None:
            out.append((station, float(cell["latitude"]), float(cell["longitude"])))
        else:
            out.append((station, float(lat), float(lon)))
    return out


__all__ = [
    "GRID_IDS",
    "LAND_MASK_DIR",
    "load_mask_message",
    "resolve_ensemble_points",
]
