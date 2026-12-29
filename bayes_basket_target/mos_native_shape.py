"""Pure native multi-model diurnal shape extraction for ``p0_mos_bayes_v4``.

Replaces Open-Meteo ``best_match D1``'s temperature curve with the bound P0
unmasked mean shifted by the strictly-as-of rolling median diurnal shape across
official native deterministic models (``calibration_regional_point_run``).

This module performs only bounded read/arithmetic work and grants neither OOS
nor serving authority on its own.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timezone
import json
import math
from pathlib import Path
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
from scipy.interpolate import PchipInterpolator

from .contracts import ContractError
from .mos_forecast_reference import hourly_axis
from .mos_increment_likelihood import finite_geometry
from .p5_clean_curve_v15 import (
    P5_SHAPE_PRODUCTS_CHARTER267,
    UKMO_SYSTEM_ID,
    guarded_cubic_spline_eval,
    shift_ukmo_period_end_to_midpoint,
)
from .physical_increment_evidence import COLLECTION_CLASS, instant, number, sealed, sha, verify
from .regional_point_lane import SYSTEM_IDS

SCHEMA = 'mos_native_diurnal_shape_v1'
SCHEMA_V2 = 'mos_native_diurnal_shape_v2'
TEMPERATURE_REFERENCE_MODE_OM = 'OPEN_METEO_BEST_MATCH_D1'
TEMPERATURE_REFERENCE_MODE_NATIVE = 'P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE'
TEMPERATURE_REFERENCE_MODES = frozenset({
    TEMPERATURE_REFERENCE_MODE_OM,
    TEMPERATURE_REFERENCE_MODE_NATIVE,
})
SHAPE_AGGREGATION_MEDIAN = 'UNWEIGHTED_MEDIAN_V1'
SHAPE_AGGREGATION_SKILL_AGE = 'SKILL_AGE_WEIGHTED_MEAN_V1'
SHAPE_AGGREGATION_DELTA_STITCH_V2 = 'SKILL_AGE_DELTA_STITCH_V2'
SHAPE_AGGREGATION_DELTA_STITCH_V3 = 'SKILL_AGE_DELTA_STITCH_V3'
SHAPE_AGGREGATION_DELTA_STITCH_V4_P5 = 'SKILL_AGE_DELTA_STITCH_V4_P5'
SHAPE_AGGREGATION_DELTA_STITCH_MODES = frozenset({
    SHAPE_AGGREGATION_DELTA_STITCH_V2,
    SHAPE_AGGREGATION_DELTA_STITCH_V3,
    SHAPE_AGGREGATION_DELTA_STITCH_V4_P5,
})
SHAPE_AGGREGATION_SKILL_MODES = frozenset({
    SHAPE_AGGREGATION_SKILL_AGE,
    SHAPE_AGGREGATION_DELTA_STITCH_V2,
    SHAPE_AGGREGATION_DELTA_STITCH_V3,
    SHAPE_AGGREGATION_DELTA_STITCH_V4_P5,
})
SHAPE_AGGREGATION_MODES = frozenset({
    SHAPE_AGGREGATION_MEDIAN,
    SHAPE_AGGREGATION_SKILL_AGE,
    SHAPE_AGGREGATION_DELTA_STITCH_V2,
    SHAPE_AGGREGATION_DELTA_STITCH_V3,
    SHAPE_AGGREGATION_DELTA_STITCH_V4_P5,
})
SHAPE_RES_3H_WEIGHT_MULT = 0.50
SHAPE_3H_MEDIAN_STEP_THRESHOLD_H = 1.5
SHAPE_UNREZEROED_MAX_FLOOR_C = -3.0
SHAPE_PRODUCTS: tuple[str, ...] = (
    'IFS_HRES',
    'GFS',
    'GDPS',
    'ICON_GLOBAL',
    'UKMO_GLOBAL',
    'HRRR',
    'NBM',
    'ICON_EU',
    'MSM',
)
SHAPE_PRODUCTS_V2: tuple[str, ...] = (
    'IFS_HRES',
    'GFS_HOURLY',
    'GFS',
    'GDPS',
    'ICON_GLOBAL',
    'UKMO_GLOBAL',
    'ARPEGE',
    'HRRR',
    'NBM',
    'ICON_EU',
    'MSM',
)
SHAPE_PRODUCTS_V3: tuple[str, ...] = SHAPE_PRODUCTS_V2 + ('WN3_0P05',)
SHAPE_PRODUCTS_V4_P5: tuple[str, ...] = P5_SHAPE_PRODUCTS_CHARTER267
SHAPE_SYSTEM_IDS: tuple[str, ...] = tuple(SYSTEM_IDS[p] for p in SHAPE_PRODUCTS)
SHAPE_SYSTEM_IDS_V2: tuple[str, ...] = tuple(SYSTEM_IDS[p] for p in SHAPE_PRODUCTS_V2)
SHAPE_SYSTEM_IDS_V3: tuple[str, ...] = tuple(SYSTEM_IDS[p] for p in SHAPE_PRODUCTS_V3)
SHAPE_SYSTEM_IDS_V4_P5: tuple[str, ...] = tuple(SYSTEM_IDS[p] for p in SHAPE_PRODUCTS_V4_P5)
PROD_OF_SYS: dict[str, str] = {SYSTEM_IDS[p]: p for p in SHAPE_PRODUCTS}
PROD_OF_SYS_V2: dict[str, str] = {SYSTEM_IDS[p]: p for p in SHAPE_PRODUCTS_V2}
PROD_OF_SYS_V3: dict[str, str] = {SYSTEM_IDS[p]: p for p in SHAPE_PRODUCTS_V3}
PROD_OF_SYS_V4_P5: dict[str, str] = {SYSTEM_IDS[p]: p for p in SHAPE_PRODUCTS_V4_P5}
MAX_SHAPE_ROWS = 768
SHAPE_AGE_DECAY_HOURS = 36.0
SHAPE_AGE_CAP_HOURS = 48.0
SHAPE_MAE_FLOOR_C = 0.4
SHAPE_SPREAD_CAP_C = 6.0
DEFAULT_SKILL_PATH = Path(__file__).resolve().parents[1] / 'config' / 'ui' / 'mos_native_shape_skill_v1.json'
DEFAULT_SKILL_PATH_V2 = Path(__file__).resolve().parents[1] / 'config' / 'ui' / 'mos_native_shape_skill_v2.json'
DEFAULT_SKILL_PATH_V3 = Path(__file__).resolve().parents[1] / 'config' / 'ui' / 'mos_native_shape_skill_v3.json'


def default_skill_path_for_mode(aggregation_mode: str) -> Path:
    """Resolve canonical diurnal-shape skill table path for an aggregation mode."""
    if aggregation_mode in (SHAPE_AGGREGATION_DELTA_STITCH_V3, SHAPE_AGGREGATION_DELTA_STITCH_V4_P5):
        return DEFAULT_SKILL_PATH_V3
    return DEFAULT_SKILL_PATH

_SHAPE_FIELDS = frozenset({
    'schema',
    'station_id',
    'event_date',
    'settlement_timezone',
    'as_of_utc',
    'computed_at_utc',
    'temperature_reference_mode',
    'systems_used',
    'run_inits_by_system',
    'knowable_at_by_system',
    'row_content_sha256s',
    'shape_c_24',
    'collection_class',
    'serving_eligible',
    'formal_oos_eligible',
    'content_sha256',
})
_SHAPE_FIELDS_V2 = _SHAPE_FIELDS | frozenset({
    'shape_aggregation_mode',
    'weights_by_system',
    'shape_spread_c_24',
})


_SKILL_MAE_CACHE: dict[str, tuple[tuple[int, int, int, int], dict[str, Any]]] = {}


def load_shape_skill_mae(path: Path | str = DEFAULT_SKILL_PATH) -> dict[str, Any] | None:
    """Load bounded causal per-station x model diurnal shape MAE table if present."""
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        return None
    sig = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
    key = str(p)
    hit = _SKILL_MAE_CACHE.get(key)
    if hit is not None and hit[0] == sig:
        return {'fleet': dict(hit[1]['fleet']), 'stations': dict(hit[1]['stations'])}
    try:
        raw = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(raw, Mapping):
        return None
    fleet = raw.get('fleet')
    stations = raw.get('stations')
    if not isinstance(fleet, Mapping) or not isinstance(stations, Mapping):
        return None
    parsed = {'fleet': dict(fleet), 'stations': dict(stations)}
    _SKILL_MAE_CACHE[key] = (sig, parsed)
    return {'fleet': dict(parsed['fleet']), 'stations': dict(parsed['stations'])}


def _skill_mae_for(skill_mae: Mapping[str, Any] | None, station_id: str, prod: str) -> float:
    if not isinstance(skill_mae, Mapping):
        return 1.0
    st_map = (skill_mae.get('stations') or {}).get(station_id)
    if isinstance(st_map, Mapping) and prod in st_map:
        try:
            v = float(st_map[prod])
            if math.isfinite(v) and v > 0.0:
                return max(v, SHAPE_MAE_FLOOR_C)
        except (TypeError, ValueError):
            pass
    fl_map = skill_mae.get('fleet') or {}
    if isinstance(fl_map, Mapping) and prod in fl_map:
        try:
            v = float(fl_map[prod])
            if math.isfinite(v) and v > 0.0:
                return max(v, SHAPE_MAE_FLOOR_C)
        except (TypeError, ValueError):
            pass
    return 1.05


def _parse_local_hourly_curve_meta(
    hourly_json: str,
    *,
    event_date: str,
    settlement_timezone: str,
    require_24h_axis: bool = True,
    use_p5_clean: bool = False,
    system_id: str = '',
    run_init_utc: str | None = None,
) -> tuple[np.ndarray, np.ndarray, bool, float] | None:
    """Parse & interpolate one native deterministic curve onto local 0..23h.

    Returns ``(arr_24, cov_mask_24, is_3h_run, med_step_h)`` where:
      - ``arr_24`` is the 24-hour curve (PCHIP for V1..V3; guarded Natural CubicSpline on
        coarse ``>=1.5h`` grids + UKMO period-midpoint shift when ``use_p5_clean=True``),
      - ``cov_mask_24`` marks hours truly inside ``[x_arr[0], x_arr[-1]]`` (for S4b delta stitching),
      - ``is_3h_run`` dynamically detects coarse 3-hourly runs from native daytime knot spacing (S1b).
    """
    if require_24h_axis:
        axis = hourly_axis(event_date, settlement_timezone)
        t0_s = axis[0].timestamp()
    else:
        try:
            day = date.fromisoformat(event_date)
            zone = ZoneInfo(settlement_timezone)
        except (ValueError, TypeError, KeyError) as exc:
            raise ContractError('MOS_LOCAL_DAY_INVALID') from exc
        t0_s = datetime.combine(day, time(), zone).astimezone(timezone.utc).timestamp()
    if not isinstance(hourly_json, str):
        return None
    try:
        raw = json.loads(hourly_json)
    except (ValueError, TypeError):
        return None
    if not isinstance(raw, dict) or len(raw) < 5:
        return None
    pts_utc: list[tuple[datetime, float]] = []
    for k, v in raw.items():
        if v is None:
            continue
        try:
            dt_u = instant(k)
            val = number(v)
        except ContractError:
            continue
        pts_utc.append((dt_u, val))
    if use_p5_clean and system_id == UKMO_SYSTEM_ID:
        pts_utc = shift_ukmo_period_end_to_midpoint(pts_utc, run_init_utc=run_init_utc)
    pts: list[tuple[float, float]] = []
    for dt_u, val in pts_utc:
        h_rel = (dt_u.timestamp() - t0_s) / 3600.0
        if -6.0 <= h_rel <= 30.0:
            pts.append((h_rel, val))
    if len(pts) < 5:
        return None
    pts.sort(key=lambda item: item[0])
    xs: list[float] = []
    ys: list[float] = []
    for h_rel, val in pts:
        if xs and abs(h_rel - xs[-1]) < 1e-6:
            ys[-1] = val
        else:
            xs.append(h_rel)
            ys.append(val)
    if len(xs) < 5 or xs[0] > 9.0 or xs[-1] < 16.0:
        return None
    x_arr = np.asarray(xs, dtype=float)
    y_arr = np.asarray(ys, dtype=float)
    diffs = np.diff(x_arr)
    in_day = (x_arr >= -0.5) & (x_arr <= 23.5)
    x_day = x_arr[in_day]
    med_step = float(np.median(np.diff(x_day))) if len(x_day) >= 3 else float(np.median(diffs))
    is_3h_run = med_step > SHAPE_3H_MEDIAN_STEP_THRESHOLD_H
    hours_grid = np.arange(24, dtype=float)
    if use_p5_clean and med_step >= SHAPE_3H_MEDIAN_STEP_THRESHOLD_H:
        out = guarded_cubic_spline_eval(x_arr, y_arr, hours_grid)
    else:
        interp = PchipInterpolator(x_arr, y_arr, extrapolate=False)
        query = np.clip(hours_grid, x_arr[0], x_arr[-1])
        out = np.asarray(interp(query), dtype=float)
    if out.shape != (24,) or not np.all(np.isfinite(out)):
        return None
    cov_mask = (hours_grid >= x_arr[0] - 1e-6) & (hours_grid <= x_arr[-1] + 1e-6)
    return out, cov_mask, is_3h_run, med_step


def interpolate_local_hourly_curve(
    hourly_json: str,
    *,
    event_date: str,
    settlement_timezone: str,
    require_24h_axis: bool = True,
) -> list[float] | None:
    """Interpolate one sparse or 3-hourly native deterministic curve onto local 0..23h."""
    parsed = _parse_local_hourly_curve_meta(
        hourly_json,
        event_date=event_date,
        settlement_timezone=settlement_timezone,
        require_24h_axis=require_24h_axis,
    )
    if parsed is None:
        return None
    return [float(x) for x in parsed[0]]


def _extract_p0_ngr_mu_c(reference: Mapping[str, Any]) -> float | None:
    """Extract exact continuous untruncated P0 NGR mean ``mu_c`` if carried on the reference."""
    raw_mu = reference.get('p0_ngr_mu_c')
    if not isinstance(raw_mu, bool) and isinstance(raw_mu, (int, float)) and math.isfinite(float(raw_mu)):
        return float(raw_mu)
    lineage = reference.get('lineage')
    if isinstance(lineage, Mapping):
        raw_ngr = lineage.get('p0_ngr_json')
        ngr_doc: Any = None
        if isinstance(raw_ngr, Mapping):
            ngr_doc = raw_ngr
        elif isinstance(raw_ngr, str) and raw_ngr.strip().startswith('{'):
            try:
                ngr_doc = json.loads(raw_ngr)
            except ValueError:
                ngr_doc = None
        if isinstance(ngr_doc, Mapping):
            mu_v = ngr_doc.get('mu_c')
            if not isinstance(mu_v, bool) and isinstance(mu_v, (int, float)) and math.isfinite(float(mu_v)):
                return float(mu_v)
    return None


def p0_discrete_mean_c(reference: Mapping[str, Any]) -> float:
    """Compute discrete bucket-weighted prior mean (°C) using canonical finite geometry."""
    try:
        ordered = reference['ordered_buckets']
        intervals = reference['bucket_intervals_c']
        probs = reference['probabilities']
        geom = finite_geometry(ordered, intervals)
    except (KeyError, TypeError) as exc:
        raise ContractError('MOS_P0_PRIOR_MEAN_UNAVAILABLE') from exc
    if not isinstance(probs, Mapping):
        raise ContractError('MOS_P0_PRIOR_MEAN_UNAVAILABLE')
    raw_p: list[float] = []
    for key in ordered:
        if key not in probs:
            raise ContractError('MOS_P0_PRIOR_MEAN_UNAVAILABLE')
        val = number(probs[key])
        if val < 0.0:
            raise ContractError('MOS_P0_PRIOR_MEAN_UNAVAILABLE')
        raw_p.append(val)
    total = math.fsum(raw_p)
    if not math.isfinite(total) or total <= 0.0:
        raise ContractError('MOS_P0_PRIOR_MEAN_UNAVAILABLE')
    mu = math.fsum(
        (pi / total) * 0.5 * (lo + hi)
        for pi, lo, hi in zip(raw_p, geom['slo'], geom['shi'])
    )
    if not math.isfinite(mu):
        raise ContractError('MOS_P0_PRIOR_MEAN_UNAVAILABLE')
    return float(mu)


def p0_unmasked_mean_c(reference: Mapping[str, Any]) -> float:
    """Compute unmasked prior mean ``mu_P0`` (°C), preferring exact untruncated ``p0_ngr_mu_c``."""
    disc_mu = p0_discrete_mean_c(reference)
    ngr_mu = _extract_p0_ngr_mu_c(reference)
    return ngr_mu if ngr_mu is not None else disc_mu


def p0_curve_anchor_c(
    reference: Mapping[str, Any],
    *,
    shape_aggregation_mode: str | None = None,
) -> float:
    """Resolve the P0 scalar anchor for 24h benchmark curve ``c_fut(h) = anchor + shape_c_24[h]``.

    - For ``SKILL_AGE_DELTA_STITCH_V4_P5`` (P5 dual-anchor conservation): strictly returns
      the calibrated discrete expectation ``E[T_max | P0]`` (``p0_discrete_mean_c``) so that
      paired with strictly re-zeroed ``shape_c_24`` (``max_h shape_c_24 == 0``),
      ``|E[T_max | P0] - max_h c_fut(h)| < 1e-12`` holds identically on every frame.
    - For legacy modes (``V1/V2/V3``): preserves ``p0_unmasked_mean_c(reference)`` bit-for-bit.
    """
    if shape_aggregation_mode == SHAPE_AGGREGATION_DELTA_STITCH_V4_P5:
        return p0_discrete_mean_c(reference)
    return p0_unmasked_mean_c(reference)


def build_native_shape_from_runs(
    runs: Sequence[Mapping[str, Any]],
    *,
    station_id: str,
    event_date: str,
    settlement_timezone: str,
    as_of_utc: str,
    computed_at_utc: str,
    aggregation_mode: str = SHAPE_AGGREGATION_DELTA_STITCH_V2,
    skill_mae: Mapping[str, Any] | None = None,
    require_24h_axis: bool = True,
) -> dict[str, Any]:
    """Build strictly-as-of rolling multi-model diurnal shape from candidate runs."""
    if aggregation_mode not in SHAPE_AGGREGATION_MODES:
        raise ContractError('MOS_NATIVE_SHAPE_AGGREGATION_INVALID')
    cutoff = instant(as_of_utc)
    computed = instant(computed_at_utc)
    if cutoff > computed:
        raise ContractError('MOS_NATIVE_SHAPE_CLOCK_INVALID')
    if require_24h_axis:
        hourly_axis(event_date, settlement_timezone)
    use_v4_p5 = aggregation_mode == SHAPE_AGGREGATION_DELTA_STITCH_V4_P5
    use_v3 = aggregation_mode == SHAPE_AGGREGATION_DELTA_STITCH_V3
    use_v2 = aggregation_mode in SHAPE_AGGREGATION_SKILL_MODES
    use_delta_stitch = aggregation_mode in SHAPE_AGGREGATION_DELTA_STITCH_MODES
    prod_map = (
        PROD_OF_SYS_V4_P5
        if use_v4_p5
        else (PROD_OF_SYS_V3 if use_v3 else (PROD_OF_SYS_V2 if use_v2 else PROD_OF_SYS))
    )
    cands_by_sys: dict[str, list[tuple[tuple[Any, ...], datetime, str, str, str, str]]] = {}
    for row in runs:
        if row.get('station_id') != station_id or row.get('target_local_date') != event_date:
            continue
        sid = row.get('ensemble_system_id')
        if sid not in prod_map:
            continue
        know_u = row.get('knowable_at_utc')
        init_u = row.get('run_init_utc')
        hjson = row.get('hourly_c_json')
        csha = row.get('content_sha256')
        if not know_u or not init_u or not isinstance(hjson, str):
            continue
        know_dt = instant(know_u)
        if know_dt > cutoff:
            continue
        init_dt = instant(init_u)
        row_sha = sha(csha)
        rank = (init_dt, know_dt, row_sha)
        cands_by_sys.setdefault(sid, []).append((rank, init_dt, str(init_u), str(know_u), hjson, row_sha))

    # For each system, select the newest knowable run that covers a valid full
    # diurnal cycle (xs[0] <= 9.0 .. xs[-1] >= 16.0). Late-afternoon/evening
    # partial runs only cover the remaining hours of the local day and must not
    # evict an earlier complete full-day run of the same system.
    # In v2 skill-age modes, prefer 1-hourly GFS_HOURLY over 3-hourly GFS when valid;
    # fall back to GFS if GFS_HOURLY is absent or fails interpolation.
    curves_by_prod: dict[str, tuple[np.ndarray, datetime, str, str, str, np.ndarray, bool]] = {}
    for sid in sorted(cands_by_sys):
        for _, init_dt, init_u, know_u, hjson, row_sha in sorted(
            cands_by_sys[sid], key=lambda item: item[0], reverse=True
        ):
            parsed = _parse_local_hourly_curve_meta(
                hjson,
                event_date=event_date,
                settlement_timezone=settlement_timezone,
                require_24h_axis=require_24h_axis,
                use_p5_clean=use_v4_p5,
                system_id=sid,
                run_init_utc=init_u,
            )
            if parsed is None:
                continue
            arr, cov_mask, is_3h_run, _ = parsed
            prod = prod_map[sid]
            curves_by_prod[prod] = (
                arr - float(np.max(arr)),
                init_dt,
                init_u,
                know_u,
                row_sha,
                cov_mask,
                is_3h_run,
            )
            break

    if use_v2 and 'GFS_HOURLY' in curves_by_prod and 'GFS' in curves_by_prod:
        curves_by_prod.pop('GFS')

    if not curves_by_prod:
        raise ContractError('MOS_NATIVE_SHAPE_UNAVAILABLE')

    systems_sorted = sorted(curves_by_prod)
    shapes = [curves_by_prod[p][0] for p in systems_sorted]
    cov_masks = [curves_by_prod[p][5] for p in systems_sorted]
    run_inits_by_system = {p: curves_by_prod[p][2] for p in systems_sorted}
    knowable_at_by_system = {p: curves_by_prod[p][3] for p in systems_sorted}
    row_content_sha256s = sorted(curves_by_prod[p][4] for p in systems_sorted)

    if not use_v2:
        sh_med = np.median(np.vstack(shapes), axis=0)
        sh_med = sh_med - float(np.max(sh_med))
        if not np.all(np.isfinite(sh_med)):
            raise ContractError('MOS_NATIVE_SHAPE_NONFINITE')
        shape_c_24 = [0.0 if x == 0.0 else float(x) for x in sh_med]
        return sealed({
            'schema': SCHEMA,
            'station_id': station_id,
            'event_date': event_date,
            'settlement_timezone': settlement_timezone,
            'as_of_utc': as_of_utc,
            'computed_at_utc': computed_at_utc,
            'temperature_reference_mode': TEMPERATURE_REFERENCE_MODE_NATIVE,
            'systems_used': systems_sorted,
            'run_inits_by_system': run_inits_by_system,
            'knowable_at_by_system': knowable_at_by_system,
            'row_content_sha256s': row_content_sha256s,
            'shape_c_24': shape_c_24,
            'collection_class': COLLECTION_CLASS,
            'serving_eligible': False,
            'formal_oos_eligible': False,
        })

    ages_s = [
        (cutoff - curves_by_prod[p][1]).total_seconds()
        for p in systems_sorted
    ]
    # Shift by min(capped_age) before exp() so the common exp(-cutoff / tau)
    # factor cancels analytically rather than via float division.  When every
    # run is strictly inside [0, SHAPE_AGE_CAP_HOURS), relative ages depend
    # solely on init_dt differences, eliminating 1-ULP wall-clock wobble in
    # shape_c_24 / kalman_state across 60s P1 idempotency refreshes.
    if all(0.0 <= a < SHAPE_AGE_CAP_HOURS * 3600.0 for a in ages_s):
        newest_init = max(curves_by_prod[p][1] for p in systems_sorted)
        rel_ages_h = [
            (newest_init - curves_by_prod[p][1]).total_seconds() / 3600.0
            for p in systems_sorted
        ]
    else:
        capped_ages_h = [
            min(max(0.0, a / 3600.0), SHAPE_AGE_CAP_HOURS)
            for a in ages_s
        ]
        min_age_h = min(capped_ages_h)
        rel_ages_h = [a - min_age_h for a in capped_ages_h]

    raw_weights: list[float] = []
    for p, rel_age_h in zip(systems_sorted, rel_ages_h):
        is_3h_run = curves_by_prod[p][6]
        mae_p = _skill_mae_for(skill_mae, station_id, p)
        w_p = (1.0 / (max(mae_p, SHAPE_MAE_FLOOR_C) ** 2)) * math.exp(
            -rel_age_h / SHAPE_AGE_DECAY_HOURS
        )
        if use_delta_stitch and is_3h_run:
            w_p *= SHAPE_RES_3H_WEIGHT_MULT
        raw_weights.append(w_p)
    w_arr = np.asarray(raw_weights, dtype=float)
    w_sum = float(np.sum(w_arr))
    if not math.isfinite(w_sum) or w_sum <= 0.0:
        raise ContractError('MOS_NATIVE_SHAPE_NONFINITE')
    w_norm = w_arr / w_sum
    mat = np.vstack(shapes)
    m_ref = np.sum(mat * w_norm[:, None], axis=0)
    if use_delta_stitch:
        # S4b_MASK_DELTA_STITCH: integrate coverage-masked hourly consensus deltas
        # so partial-day model boundaries never inject flat-clamping or step jumps.
        cov_mat = np.vstack(cov_masks)
        d_bar = np.zeros(23, dtype=float)
        for h in range(1, 24):
            m_cov = cov_mat[:, h - 1] & cov_mat[:, h]
            if np.any(m_cov):
                wm = w_norm[m_cov]
                wm = wm / float(np.sum(wm))
                d_bar[h - 1] = float(np.sum((mat[m_cov, h] - mat[m_cov, h - 1]) * wm))
            else:
                d_bar[h - 1] = float(np.sum((mat[:, h] - mat[:, h - 1]) * w_norm))
        curve_int = np.zeros(24, dtype=float)
        curve_int[1:] = np.cumsum(d_bar)
        core_mask = np.all(cov_mat[:, 10:17], axis=1)
        if np.any(core_mask):
            wc = w_norm[core_mask]
            wc = wc / float(np.sum(wc))
            core_level = float(np.mean(np.sum(mat[core_mask, 10:17] * wc[:, None], axis=0)))
        else:
            core_level = float(np.mean(np.sum(mat[:, 10:17] * w_norm[:, None], axis=0)))
        mean_raw = curve_int + (core_level - float(np.mean(curve_int[10:17])))
        if use_v4_p5:
            # P5 strict re-zeroing: eliminate S5A_UNREZEROED_DEFICIT Jensen sag so
            # max_h(shape_c_24) === 0.0 and max_h(E[T_max | P0] + shape_c_24) === E[T_max | P0].
            sh_w = mean_raw - float(np.max(mean_raw))
        else:
            # S5A_UNREZEROED_DEFICIT (legacy V2/V3): preserve conditional deficit E[T(h) - T_max] <= 0.
            mx_raw = float(np.max(mean_raw))
            if mx_raw > 0.0:
                sh_w = mean_raw - mx_raw
            elif mx_raw < SHAPE_UNREZEROED_MAX_FLOOR_C:
                sh_w = mean_raw + (SHAPE_UNREZEROED_MAX_FLOOR_C - mx_raw)
            else:
                sh_w = mean_raw
    else:
        sh_w = m_ref - float(np.max(m_ref))
    if len(shapes) >= 2:
        var = np.sum(w_norm[:, None] * ((mat - m_ref[None, :]) ** 2), axis=0)
        sp_arr = np.minimum(np.sqrt(np.maximum(var, 0.0)), SHAPE_SPREAD_CAP_C)
    else:
        sp_arr = np.zeros(24, dtype=float)
    if not np.all(np.isfinite(sh_w)) or not np.all(np.isfinite(sp_arr)):
        raise ContractError('MOS_NATIVE_SHAPE_NONFINITE')
    shape_c_24 = [0.0 if x == 0.0 else float(x) for x in sh_w]
    shape_spread_c_24 = [0.0 if x == 0.0 else round(float(x), 6) for x in sp_arr]
    weights_by_system = {p: round(float(w_norm[i]), 6) for i, p in enumerate(systems_sorted)}
    return sealed({
        'schema': SCHEMA_V2,
        'station_id': station_id,
        'event_date': event_date,
        'settlement_timezone': settlement_timezone,
        'as_of_utc': as_of_utc,
        'computed_at_utc': computed_at_utc,
        'temperature_reference_mode': TEMPERATURE_REFERENCE_MODE_NATIVE,
        'shape_aggregation_mode': aggregation_mode,
        'systems_used': systems_sorted,
        'weights_by_system': weights_by_system,
        'run_inits_by_system': run_inits_by_system,
        'knowable_at_by_system': knowable_at_by_system,
        'row_content_sha256s': row_content_sha256s,
        'shape_c_24': shape_c_24,
        'shape_spread_c_24': shape_spread_c_24,
        'collection_class': COLLECTION_CLASS,
        'serving_eligible': False,
        'formal_oos_eligible': False,
    })


def extract_native_shape_from_conn(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    settlement_timezone: str,
    as_of_utc: str,
    computed_at_utc: str,
    aggregation_mode: str = SHAPE_AGGREGATION_DELTA_STITCH_V2,
    skill_mae: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read bounded native deterministic runs for one station-day and build diurnal shape."""
    if aggregation_mode not in SHAPE_AGGREGATION_MODES:
        raise ContractError('MOS_NATIVE_SHAPE_AGGREGATION_INVALID')
    hourly_axis(event_date, settlement_timezone)
    if aggregation_mode == SHAPE_AGGREGATION_DELTA_STITCH_V4_P5:
        sys_ids = SHAPE_SYSTEM_IDS_V4_P5
    elif aggregation_mode == SHAPE_AGGREGATION_DELTA_STITCH_V3:
        sys_ids = SHAPE_SYSTEM_IDS_V3
    elif aggregation_mode in SHAPE_AGGREGATION_SKILL_MODES:
        sys_ids = SHAPE_SYSTEM_IDS_V2
    else:
        sys_ids = SHAPE_SYSTEM_IDS
    marks = ','.join('?' * len(sys_ids))
    from .regional_point_lane import retired_cell_row  # noqa: PLC0415

    try:
        rows = conn.execute(
            f'SELECT station_id, target_local_date, ensemble_system_id, run_init_utc,'
            f' knowable_at_utc, hourly_c_json, content_sha256, extraction_version'
            f' FROM calibration_regional_point_run'
            f' WHERE station_id=? AND target_local_date=?'
            f' AND ensemble_system_id IN ({marks})'
            f" AND knowable_at_utc IS NOT NULL AND knowable_at_utc != ''"
            f' AND COALESCE(active_for_serving, 1) = 1'
            f' AND COALESCE(cell_evidence_held, 0) = 0'
            f' AND hourly_c_json IS NOT NULL'
            f' LIMIT {MAX_SHAPE_ROWS + 1}',
            (station_id, event_date, *sys_ids),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = conn.execute(
            f'SELECT station_id, target_local_date, ensemble_system_id, run_init_utc,'
            f' knowable_at_utc, hourly_c_json, content_sha256, extraction_version'
            f' FROM calibration_regional_point_run'
            f' WHERE station_id=? AND target_local_date=?'
            f' AND ensemble_system_id IN ({marks})'
            f" AND knowable_at_utc IS NOT NULL AND knowable_at_utc != ''"
            f' AND hourly_c_json IS NOT NULL'
            f' LIMIT {MAX_SHAPE_ROWS + 1}',
            (station_id, event_date, *sys_ids),
        ).fetchall()
    if len(rows) > MAX_SHAPE_ROWS:
        raise ContractError('MOS_NATIVE_SHAPE_ROW_CAP')
    runs = [
        {
            'station_id': r[0],
            'target_local_date': r[1],
            'ensemble_system_id': r[2],
            'run_init_utc': r[3],
            'knowable_at_utc': r[4],
            'hourly_c_json': r[5],
            'content_sha256': r[6],
        }
        for r in rows
        if not retired_cell_row(str(r[2]), str(r[0]), str(r[7] or ''))
    ]
    return build_native_shape_from_runs(
        runs,
        station_id=station_id,
        event_date=event_date,
        settlement_timezone=settlement_timezone,
        as_of_utc=as_of_utc,
        computed_at_utc=computed_at_utc,
        aggregation_mode=aggregation_mode,
        skill_mae=skill_mae,
    )


def validate_native_shape_evidence(
    doc: Mapping[str, Any],
    *,
    station_id: str,
    event_date: str,
    settlement_timezone: str,
    as_of_utc: str,
    computed_at_utc: str,
) -> dict[str, Any]:
    """Validate one sealed ``mos_native_diurnal_shape_v1`` or ``v2`` evidence object."""
    if not isinstance(doc, Mapping):
        raise ContractError('MOS_NATIVE_SHAPE_FIELDS_INVALID')
    schema = doc.get('schema')
    if schema == SCHEMA_V2:
        if set(doc) != _SHAPE_FIELDS_V2:
            raise ContractError('MOS_NATIVE_SHAPE_FIELDS_INVALID')
        verify(doc, SCHEMA_V2)
        agg_mode_pre = doc.get('shape_aggregation_mode')
        if agg_mode_pre not in SHAPE_AGGREGATION_SKILL_MODES:
            raise ContractError('MOS_NATIVE_SHAPE_AGGREGATION_INVALID')
        allowed_products = (
            set(SHAPE_PRODUCTS_V4_P5)
            if agg_mode_pre == SHAPE_AGGREGATION_DELTA_STITCH_V4_P5
            else (
                set(SHAPE_PRODUCTS_V3)
                if agg_mode_pre == SHAPE_AGGREGATION_DELTA_STITCH_V3
                else set(SHAPE_PRODUCTS_V2)
            )
        )
    else:
        if set(doc) != _SHAPE_FIELDS:
            raise ContractError('MOS_NATIVE_SHAPE_FIELDS_INVALID')
        verify(doc, SCHEMA)
        allowed_products = set(SHAPE_PRODUCTS)
    if (doc['station_id'], doc['event_date'], doc['settlement_timezone']) != (
        station_id, event_date, settlement_timezone,
    ):
        raise ContractError('MOS_NATIVE_SHAPE_SCOPE_MISMATCH')
    hourly_axis(event_date, settlement_timezone)
    cutoff = instant(as_of_utc)
    computed = instant(computed_at_utc)
    if instant(doc['as_of_utc']) != cutoff or not cutoff <= instant(doc['computed_at_utc']) <= computed:
        raise ContractError('MOS_NATIVE_SHAPE_CLOCK_INVALID')
    if doc['temperature_reference_mode'] != TEMPERATURE_REFERENCE_MODE_NATIVE:
        raise ContractError('MOS_TEMPERATURE_REFERENCE_MODE_INVALID')
    if (doc['collection_class'] != COLLECTION_CLASS
            or doc['serving_eligible'] is not False
            or doc['formal_oos_eligible'] is not False):
        raise ContractError('MOS_NATIVE_SHAPE_AUTHORITY_INVALID')
    systems = doc['systems_used']
    if (not isinstance(systems, list) or not systems
            or any(not isinstance(s, str) for s in systems)
            or len(set(systems)) != len(systems)
            or systems != sorted(systems)
            or set(systems) - allowed_products):
        raise ContractError('MOS_NATIVE_SHAPE_SYSTEMS_INVALID')
    inits = doc['run_inits_by_system']
    knows = doc['knowable_at_by_system']
    if (not isinstance(inits, Mapping) or not isinstance(knows, Mapping)
            or set(inits) != set(systems) or set(knows) != set(systems)):
        raise ContractError('MOS_NATIVE_SHAPE_SYSTEM_BINDINGS_INVALID')
    for sys_name in systems:
        instant(inits[sys_name])
        if instant(knows[sys_name]) > cutoff:
            raise ContractError('MOS_NATIVE_SHAPE_FUTURE_RUN')
    row_shas = doc['row_content_sha256s']
    if (not isinstance(row_shas, list) or len(row_shas) != len(systems)
            or len(set(row_shas)) != len(systems)
            or any(sha(h) != h for h in row_shas)
            or row_shas != sorted(row_shas)):
        raise ContractError('MOS_NATIVE_SHAPE_ROW_HASHES_INVALID')
    shape_vals = doc['shape_c_24']
    if not isinstance(shape_vals, list) or len(shape_vals) != 24:
        raise ContractError('MOS_NATIVE_SHAPE_VECTOR_INVALID')
    vals = [number(v) for v in shape_vals]
    if schema == SCHEMA_V2:
        agg_mode = doc['shape_aggregation_mode']
        if agg_mode not in SHAPE_AGGREGATION_SKILL_MODES:
            raise ContractError('MOS_NATIVE_SHAPE_AGGREGATION_INVALID')
        if agg_mode == SHAPE_AGGREGATION_DELTA_STITCH_V4_P5:
            if any(v > 1e-9 or v < -60.0 for v in vals) or abs(max(vals)) > 1e-9:
                raise ContractError('MOS_NATIVE_SHAPE_VECTOR_INVALID')
        elif agg_mode in SHAPE_AGGREGATION_DELTA_STITCH_MODES:
            if any(v > 1e-9 or v < -60.0 for v in vals) or not (SHAPE_UNREZEROED_MAX_FLOOR_C - 1e-9 <= max(vals) <= 1e-9):
                raise ContractError('MOS_NATIVE_SHAPE_VECTOR_INVALID')
        else:
            if any(v > 1e-9 or v < -60.0 for v in vals) or abs(max(vals)) > 1e-9:
                raise ContractError('MOS_NATIVE_SHAPE_VECTOR_INVALID')
        weights = doc['weights_by_system']
        if not isinstance(weights, Mapping) or set(weights) != set(systems):
            raise ContractError('MOS_NATIVE_SHAPE_WEIGHTS_INVALID')
        w_vals = [number(weights[s]) for s in systems]
        if any(w <= 0.0 for w in w_vals) or abs(math.fsum(w_vals) - 1.0) > 1e-3:
            raise ContractError('MOS_NATIVE_SHAPE_WEIGHTS_INVALID')
        sp_vals = doc['shape_spread_c_24']
        if not isinstance(sp_vals, list) or len(sp_vals) != 24:
            raise ContractError('MOS_NATIVE_SHAPE_SPREAD_INVALID')
        sp_nums = [number(v) for v in sp_vals]
        if any(v < 0.0 or v > SHAPE_SPREAD_CAP_C + 1e-6 for v in sp_nums):
            raise ContractError('MOS_NATIVE_SHAPE_SPREAD_INVALID')
    else:
        if any(v > 1e-9 or v < -60.0 for v in vals) or abs(max(vals)) > 1e-9:
            raise ContractError('MOS_NATIVE_SHAPE_VECTOR_INVALID')
    return dict(doc)


validate_native_shape_doc = validate_native_shape_evidence
