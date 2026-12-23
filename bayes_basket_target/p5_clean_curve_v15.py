"""P5 Clean 24h Benchmark Curve Kernel (`p5_clean_curve_v15`).

Pure-domain helpers for `SKILL_AGE_DELTA_STITCH_V4_P5` (ZERO added free regression parameters):
1. `UKMO_GLOBAL` period-end -> period-midpoint timestamp alignment (`-0.5h` for PT01H <= 54h lead,
   `-1.5h` for PT03H > 54h lead), eliminating systematic late peak-phase bias.
2. Guarded Natural `CubicSpline` sub-step afternoon peak recovery on coarse (`>= 1.5h`) grids
   with strict anti-ringing monotonic ramp/plateau envelopes (zero Gibbs ringing on cold fronts).
3. Charter 267 aligned 11-model diurnal shape product whitelist (`P5_SHAPE_PRODUCTS_CHARTER267`,
   excluding `ARPEGE`, including `WN3_0P05`).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Sequence

import numpy as np
from scipy.interpolate import CubicSpline, PchipInterpolator

SPLINE_EXTREMUM_OVERSHOOT_FRAC = 0.35
SPLINE_EXTREMUM_OVERSHOOT_MAX_C = 1.50
UKMO_SYSTEM_ID = "UKMO_GLOBAL_10KM_NATIVE_POINT"
UKMO_PT01H_MAX_LEAD_H = 54.0

# Charter 267 aligned diurnal curve whitelist (excludes ARPEGE; matches active P0 deterministic roster).
P5_SHAPE_PRODUCTS_CHARTER267: tuple[str, ...] = (
    "IFS_HRES",
    "GFS_HOURLY",
    "GFS",
    "GDPS",
    "ICON_GLOBAL",
    "UKMO_GLOBAL",
    "HRRR",
    "NBM",
    "ICON_EU",
    "MSM",
    "WN3_0P05",
)


def _parse_utc(ts: str) -> datetime:
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(timezone.utc)


def shift_ukmo_period_end_to_midpoint(
    pts_utc: Sequence[tuple[datetime, float]],
    *,
    run_init_utc: str | datetime | None = None,
) -> list[tuple[datetime, float]]:
    """Shift UKMO_GLOBAL period-end timestamps back by 0.5h (PT01H, <=54h) or 1.5h (PT03H, >54h)."""
    if not pts_utc:
        return []
    init_dt = (
        run_init_utc.astimezone(timezone.utc)
        if isinstance(run_init_utc, datetime)
        else (_parse_utc(run_init_utc) if isinstance(run_init_utc, str) and run_init_utc else None)
    )
    ordered = sorted(pts_utc, key=lambda p: p[0])
    out: list[tuple[datetime, float]] = []
    for idx, (dt_u, val) in enumerate(ordered):
        if init_dt is not None:
            lead_h = (dt_u - init_dt).total_seconds() / 3600.0
            half_step_s = 1800.0 if lead_h <= UKMO_PT01H_MAX_LEAD_H + 1e-6 else 5400.0
        else:
            if idx > 0:
                gap_h = (dt_u - ordered[idx - 1][0]).total_seconds() / 3600.0
            elif len(ordered) > 1:
                gap_h = (ordered[1][0] - dt_u).total_seconds() / 3600.0
            else:
                gap_h = 1.0
            half_step_s = 1800.0 if gap_h <= 1.5 else 5400.0
        shifted_dt = datetime.fromtimestamp(dt_u.timestamp() - half_step_s, tz=timezone.utc)
        out.append((shifted_dt, float(val)))
    return out


def guarded_cubic_spline_eval(xs: np.ndarray, ys: np.ndarray, query_x: np.ndarray) -> np.ndarray:
    """Natural CubicSpline with physical anti-ringing guardrails.

    - On strictly monotonic ramps and flat plateaus (e.g. cold-front cliffs), clamps output inside
      `[min(y_k, y_{k+1}), max(y_k, y_{k+1})]` so zero Gibbs ringing occurs.
    - On intervals adjacent to a strict local extremum (opposing non-zero slopes), permits smooth
      cubic apex recovery bounded by `SPLINE_EXTREMUM_OVERSHOOT_FRAC * min(|dy_l|, |dy_r|)`
      (capped at `SPLINE_EXTREMUM_OVERSHOOT_MAX_C`).
    """
    xs = np.asarray(xs, dtype=float)
    ys = np.asarray(ys, dtype=float)
    qx = np.clip(np.asarray(query_x, dtype=float), xs[0], xs[-1])
    m = len(xs)
    if m < 4:
        return np.asarray(PchipInterpolator(xs, ys)(qx), dtype=float)

    raw_vals = np.asarray(CubicSpline(xs, ys, bc_type="natural")(qx), dtype=float)
    slopes = np.diff(ys) / np.maximum(np.diff(xs), 1e-6)
    dy_abs = np.abs(np.diff(ys))

    seg_idx = np.clip(np.searchsorted(xs, qx, side="right") - 1, 0, m - 2)
    out = raw_vals.copy()
    for qi in range(len(qx)):
        k = int(seg_idx[qi])
        yk0, yk1 = float(ys[k]), float(ys[k + 1])
        lo_b = min(yk0, yk1)
        hi_b = max(yk0, yk1)

        is_left_peak = (k > 0) and (slopes[k - 1] > 0.0) and (slopes[k] < 0.0)
        is_right_peak = (k + 1 < m - 1) and (slopes[k] > 0.0) and (slopes[k + 1] < 0.0)
        is_left_trough = (k > 0) and (slopes[k - 1] < 0.0) and (slopes[k] > 0.0)
        is_right_trough = (k + 1 < m - 1) and (slopes[k] < 0.0) and (slopes[k + 1] > 0.0)

        cap_hi = 0.0
        if is_left_peak:
            amp_l = min(float(dy_abs[k - 1]), float(dy_abs[k]))
            cap_hi = max(cap_hi, min(SPLINE_EXTREMUM_OVERSHOOT_FRAC * amp_l, SPLINE_EXTREMUM_OVERSHOOT_MAX_C))
        if is_right_peak:
            amp_r = min(float(dy_abs[k]), float(dy_abs[k + 1]))
            cap_hi = max(cap_hi, min(SPLINE_EXTREMUM_OVERSHOOT_FRAC * amp_r, SPLINE_EXTREMUM_OVERSHOOT_MAX_C))

        cap_lo = 0.0
        if is_left_trough:
            amp_l = min(float(dy_abs[k - 1]), float(dy_abs[k]))
            cap_lo = max(cap_lo, min(SPLINE_EXTREMUM_OVERSHOOT_FRAC * amp_l, SPLINE_EXTREMUM_OVERSHOOT_MAX_C))
        if is_right_trough:
            amp_r = min(float(dy_abs[k]), float(dy_abs[k + 1]))
            cap_lo = max(cap_lo, min(SPLINE_EXTREMUM_OVERSHOOT_FRAC * amp_r, SPLINE_EXTREMUM_OVERSHOOT_MAX_C))

        allow_hi = hi_b + cap_hi
        allow_lo = lo_b - cap_lo
        if out[qi] > allow_hi:
            out[qi] = allow_hi
        elif out[qi] < allow_lo:
            out[qi] = allow_lo
    return out
