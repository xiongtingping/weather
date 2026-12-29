"""Charter 281: P0 as one distributional regression (NGR) over the calibrated systems
and the pure native deterministic forecasts.

v1 (2026-10-25, user ruling 「按 N2 形态重建 P0」): one distributional regression
replaces the post-certificate ensemble layers and F shift, fitted daily and
gated by charter 240.
v2 (2026-10-27, 补记三): lead term floored to whole hours (``lead_covariate``).
v3 (2026-11-25, user ruling 「落地」 on ``docs/research/p0_ngr_v3_eval_20261125``;
A6 vs v2: LogScore -0.01056 [-0.01929, -0.00148], CRPS -0.00693, 31/51 days,
all three lead bands and both halves improved):
  - Drops the three Open-Meteo relays (IFS9KM/UKMO10/CMA); uses only the seven
    native global deterministic models (AIFS, IFS_HRES, GFS, AIGFS, GDPS,
    ICON_GLOBAL, UKMO_GLOBAL) plus the four native high-resolution regional
    models (HRRR, NBM, ICON_EU, MSM) inside ``<= 36 h``.
  - Applies L1 elevation lapse-rate terrain correction (``listing_forecast_f_terrain``)
    and L2 25-day decay-weighted empirical-Bayes station-shrunk bias per product.
  - Replaces the Gaussian CDF with a heavy-tailed Student-t CDF (fitted ``df``)
    and weak L2 regularisation (``REG_L2 = 1e-4``).

v4 (2026-11-26, user ruling 「做2、3、4」 on ``docs/research/p0_ngr_v4_eval_20261126``;
A1_station_prior vs v3 on 51 walk-forward days, n=6,951: LogScore -0.00602
[-0.00957, -0.00268], CRPS -0.00316 [-0.00521, -0.00130], Brier -0.00216
[-0.00372, -0.00071], 35/51 days, H1 -0.00325 / H2 -0.00857, far/near/lt12 all < 0):
  - Incorporates Charter 242 per-station x model shrunk weights ``w_st`` as the
    prior in NGR's ensemble pooling: ``pi_f = max(w_st_f, 1e-4) * exp(beta_f)``,
    renormalised over seated families (falling back to uniform prior 1 when absent).

v5 (2026-11-27, user ruling 「c3落地」 on ``docs/research/p0_ngr_v5b_eval_20261127``;
C3_best_improving_all vs v4 on 52 walk-forward days, n=7,099: LogScore -0.00712
[-0.01233, -0.00173], CRPS -0.00398 [-0.00722, -0.00066], Brier -0.00319
[-0.00530, -0.00107], 32/52 days, H1 -0.00782 / H2 -0.00646, far/near/lt12 all < 0):
  - Adds out-of-window 3-year EB station radiation slope deviation prior
    ``delta_r_3yr[s]`` scaled by one global scalar ``alpha_rad`` in ``mu``.
  - Replaces equal-weight median deterministic ``F`` with causal station
    inverse-MAE weighted mean (and weighted spread ``Z``).
  - Uses leave-one-day-out (LOO) L2 station bias on training batches to eliminate
    in-sample L2 leakage, plus one global short-lead scale term ``c4 * max(-L, 0)``.

v6 (2026-11-28, user ruling 「方案 A」 on ``docs/research/p0_ngr_rad_v6_eval_20261128``;
R2_2yr_native_target vs v5 on 52 walk-forward days, n=7,099: LogScore -0.00439
[-0.00896, +0.00005], 34/52 days, H1 -0.00510 / H2 -0.00370, far/near/lt12 all < 0,
ZUUU full -0.0374 / 10d -0.1170, vs v4 -0.01151, vs fallback -0.05244; 0 extra params):
  - Switches ``station_rad_prior`` regression target from Open-Meteo D1 residual
    to 2-year pure-native causal L1+L2 deterministic ``F_nat`` residual
    (lifting ``alpha_rad`` from 0.232 -> 0.597 by removing proxy attenuation),
    aligns ``Kt`` standardisation to live Charter 160's 180-day trailing window,
    and inherits ``KBKF``'s prior for ``KDEN`` until KDEN accumulates 30 days.

v7 (2026-11-28, user ruling 「极致进攻套餐」 on ``docs/research/zuuu_extreme_opt_20261128``;
Z7_sided_plus_sd on ZUUU vs v6: 52d LogScore -0.0462, 10d -0.2043 & Hit +13.33pp,
z^2 med 1.43 -> 0.53; other 48 stations untouched at v6):
  - Attaches causal unattenuated 2-year pure-native warm/cold sided radiation slopes
    ``(bw, bc, c0)`` + causal Student-t scale multiplier ``sd_mult`` for dedicated
    priority basin station ``ZUUU`` (``station_dedicated``), leaving the remaining
    48 stations strictly identical to ``p0_ngr_v6``.

v8 (2026-11-28, user ruling 「1＋2 一并做」):
  - Upgrades ``ZUUU``'s deterministic input inside ``p0_ngr`` to prefer native 13 km
    ``GFS_SFLUX`` over 0.25 degree GFS, with 120-day causal unpooled 25d L2 station
    biases ``det_bias`` and sharp inverse-MAE^2 weights ``det_weights`` (``n0 = 5``;
    ZUUU 52d walk-forward LogScore -0.00746, 10d -0.01108 vs v7), leaving all other
    48 stations bit-for-bit unchanged.

v9 (2026-11-28, user ruling 「p1+p2+p3」 single-system calibration & pooling upgrade;
52 walk-forward days, n=7,109 vs v8: 44/52 days better, LogScore -0.00558
[-0.00697, -0.00411], CRPS -0.00306 [-0.00392, -0.00218], Brier -0.00187
[-0.00243, -0.00132], H1 -0.00627 / H2 -0.00493, far -0.00972 / near -0.00616 / lt12 -0.00097):
  - P1 deterministic single-system calibration: expands official L1 terrain table to
    all 11 native deterministic systems (adding ``UKMO_GLOBAL``, ``ICON_EU``, ``HRRR``,
    ``NBM`` URMA 2.5 km), adds causal paired forecast-drift lead-band L2 offsets
    ``det_band_offset`` (``far``/``near`` vs ``lt12``), enables causal per-station
    13 km ``GFS_SFLUX`` selection ``sflux_stations`` (margin 0.05 C), and sharpens
    fleet deterministic pooling weights to inverse-MAE^2 (``inv_mae_power = 2.0``).
  - P2 ensemble single-system calibration: adds causal paired ensemble lead-band
    offsets ``ens_band_offset`` and ``>=12h`` shrunk station x family inverse-MAE^1.25
    skill multipliers ``ens_skill_mult`` over Charter 242 priors (preserving ``ZUUU``
    dedicated parameters; P3 extra spread/SLP un-shrink terms tested on 52d walk-forward
    and refused under Charter 240 LogScore).

v14 (2026-12-18, user ruling 「改」, ``D3a_ENS_RMSE_P20``; 76d strict-as-of walk-forward
n=10,389 vs v13: LogScore -0.00031, CRPS -0.00020, Brier -0.00011, 43/76 days, all 3 bands
& 3 months & H1/H2 improved, max cluster dLS +0.00052 <= +0.0010, 0 extra DOF):
  - Upgrades ``ens_skill_mult`` estimation in ``fit_v9_aux_stats`` (P2b) from ``>=12h``
    ``1/MAE^1.25`` (``n0=25``, floor ``0.35 C``) to all-band including ``lt12``
    ``1/RMSE^2.0`` (``n0=20``, floor ``0.40 C``), penalising large ensemble outliers
    quadratically while keeping serving ``adjust_ensemble_inputs(..., all_band_skill=True)``
    identical with 0 added parameters.

Model (``predict_batch`` is the one implementation scored by the fit and called
by serving):

    pi_f   = w_prior_f * exp(beta_f), renormalised over the families seated
    mu_E   = sum pi_f m_f / sum pi_f
    S_E^2  = sum pi_f s_f^2 / sum pi_f + sum pi_f (m_f - mu_E)^2 / sum pi_f
    mu     = mu_E + a + (w0 + w1 L)(F - mu_E) + r_w max(r, 0) + r_c min(r, 0) + alpha_rad * delta_r_s * r
    log sd = c0 + c1 L + c2 log S_E + c3 Z + c4 max(-L, 0)
    df     = DF_MIN + exp(clip(log_df, -3.0, 4.5))
    P(k)   = T_df((hi_k - mu)/sd) - T_df((lo_k - mu)/sd), charter 224's floor last.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import math
import os
import statistics
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import numpy as np
from scipy.special import gammaln, ndtr, ndtri, stdtr

from . import listing_forecast_f_terrain as terrain
from .contracts import ContractError
from .materialization import PROBABILITY_MODEL_ZERO_FLOOR, floor_probabilities
from .regional_point_lane import SYSTEM_IDS
from .station_archetypes import F_UNIT_STATIONS

RULE_VERSION = "p0_ngr_v15"
RULE_VERSION_V16 = "p0_ngr_v16"
RULE_VERSION_V17 = "p0_ngr_v17"
#: Half-bucket (<0.5 C) physical soft-cap on single-system ``logloss_shift_c``
#: (`0.40 * tanh(shift / 0.40)`). Bounds OOS logloss-shift extrapolation to less
#: than one half of a 1 C settlement bucket while staying near-linear for small
#: shifts (verified on 82d strict-as-of walk-forward across all 5 clusters).
HALF_BUCKET_LLSHIFT_SOFT_CAP_C: float = 0.40
CLOUD_LAT_REF_DEG = 45.0
DEDICATED_SIDED_STATIONS: tuple[str, ...] = ("ZUUU",)
DET_INV_MAE_POWER = 2.0
SFLUX_SWITCH_MARGIN_C = 0.015
STATION_BIAS_RATIO_SCALE = 0.75
STATION_MAE_SHRINK_N0 = 5.0
STATION_MAE_FLOOR_C = 0.26
DET_RUN_AGE_FREE_HOURS = 3.0
DET_RUN_AGE_CAP_HOURS = 30.0
DET_RUN_AGE_DECAY_HOURS = 36.0
REGIONAL_PROXIMITY_HOURS = 24.0
REGIONAL_PROXIMITY_BOOST = 0.35
BASIN_GATE_MIN_N = 400
BASIN_GATE_MIN_R2 = 0.080
BASIN_GATE_MIN_F_ASYM = 28.0
BASIN_GATE_MIN_BW = 1.10
BASIN_GATE_BC_BOUNDS: tuple[float, float] = (-0.35, -0.05)
BASIN_DEDICATED_RAD_SCALE = 0.65
BASIN_SEASONAL_KAPPA = 1.0
BASIN_SEASONAL_C0_RIDGE = 100.0
DET_BAND_OFFSET_SHRINK_N0 = 20.0
ENS_BAND_OFFSET_SHRINK_N0 = 25.0
ENS_SKILL_POWER = 2.0
ENS_SKILL_SHRINK_N0 = 20.0
ENS_SKILL_FLOOR_C = 0.40
LINEAGE_KEY = "p0_ngr_json"
INVERSION_FOG_TABLE = "calibration_station_forecast_inversion_fog_version"
FIT_SCHEMA_V1 = "bayes_basket_target_p0_ngr_fit_v1"
FIT_SCHEMA = "bayes_basket_target_p0_ngr_fit_v15"
FIT_SCHEMA_V16 = "bayes_basket_target_p0_ngr_fit_v16"
FIT_SCHEMA_V17 = "bayes_basket_target_p0_ngr_fit_v17"
SUPPORTED_FIT_SCHEMAS: frozenset[str] = frozenset({FIT_SCHEMA_V1, FIT_SCHEMA, FIT_SCHEMA_V16, FIT_SCHEMA_V17})
ENSEMBLE_TERRAIN_SYSTEM_BY_FAMILY: Mapping[str, str] = {
    "ECMWF": "ECMWF_IFS_ENS_OPEN_PF50",
    "ECMWF_AIFS": "ECMWF_AIFS_ENS_GLOBAL",
    "NOAA_GEFS": "NOAA_GEFS_05",
    "NOAA_AIGEFS": "NOAA_AIGEFS_OPS_025",
    "DWD_ICON_EPS": "DWD_ICON_GLOBAL_EPS",
    "ECCC_GEM": "ECCC_GEM_GLOBAL_ENS",
    "GOOGLE_WN3": "GOOGLE_WN3_0P05_STAT_MEAN",
}
ROOT = Path(__file__).resolve().parents[1]
_RUNTIME_NWP_DIR = ROOT / "data" / "runtime" / "bayes_basket_target_nwp"
_DEFAULT_FIT_ARTIFACT_PATH = _RUNTIME_NWP_DIR / "p0_ngr_fit.json"
FIT_ARTIFACT_PATH_V16 = _RUNTIME_NWP_DIR / "p0_ngr_fit_v16.json"
FIT_ARTIFACT_PATH_V17 = _RUNTIME_NWP_DIR / "p0_ngr_fit_v17.json"
ANALOG_LEDGER_PATH_V17 = _RUNTIME_NWP_DIR / "p0_ngr_analog_ledger_v17.json"
STATIC_BASE_PATH_V17 = ROOT / "config" / "artifacts" / "p0_v17_4_tier1_static_base_v1.json"
_HOT_DATA_ROOT = Path("/Users/xiong/weather_hot")
_DEFAULT_ARCHIVE_DB_PATH = _HOT_DATA_ROOT / "archive.db"
_DEFAULT_REGIONAL_DB_PATH = _HOT_DATA_ROOT / "regional_point_runs.sqlite"
_DEFAULT_SSOT_DB_PATH = ROOT / "data" / "bayes_basket_target_ssot.db"
ACTIVE_POINTER_PATH = _RUNTIME_NWP_DIR / "p0_ngr_active_pointer.json"
FIT_ARTIFACT_PATH = Path(
    os.environ.get("PM_P0_NGR_FIT_PATH")
    or os.environ.get("PM_P0_NGR_FIT")
    or _DEFAULT_FIT_ARTIFACT_PATH
)
#: ``serve`` serves an admitted artifact; ``shadow`` records the NGR vector and serves the fallback.
MODE = os.environ.get("PM_P0_NGR_MODE", "serve").strip().lower()
#: The six native global ensemble families (Charter 212/270 registry), read off
#: the P0 envelope's native system probabilities.  Charter 212's ">= 2
#: independent families" gate (``NO_SEATED_FAMILY``) is judged on these only.
NATIVE_ENSEMBLE_FAMILIES: tuple[str, ...] = ("ECMWF", "ECMWF_AIFS", "NOAA_GEFS", "NOAA_AIGEFS", "DWD_ICON_EPS", "ECCC_GEM")
#: WeatherNext 3 Phase 2 (user-approved 2026-12-22, verified 80d WF4 dLS -0.07008,
#: 5/5 clusters, 13/13 live sentinel days): Google WN3 res_0p05 64-member
#: calibrated statistics seated as a 7th ensemble family -- strictly causal
#: debiased mean (det bias + band offset, LOO in training) with
#: sigma = max(0.25, (max p90 - max p10) / 2.5631) over the local day.
WN3_FAMILY = "GOOGLE_WN3"
FAMILIES: tuple[str, ...] = NATIVE_ENSEMBLE_FAMILIES + (WN3_FAMILY,)
WN3_PRODUCT = "WN3_0P05"
#: Pseudo system id carrying the WN3 family's Charter 242 prior weight (the mean
#: of the envelope's positive system weights) through ``family_priors``.
WN3_ENS_SYSTEM = "GOOGLE_WN3_0P05_ENS"
WN3_Z90_MINUS_Z10 = 2.5631031310892007  # 2 * Phi^-1(0.90)
WN3_SIGMA_FLOOR_C = 0.25
#: Pure native global deterministic roster (v3: Open-Meteo relays removed;
#: 2026-12-22: AURO_IFS added with universal L1 lsm valve; WN3_0P05 5km station-head added).
DET_PRODUCTS: tuple[str, ...] = (
    "AIFS", "IFS_HRES", "GFS", "AIGFS", "GDPS", "ICON_GLOBAL", "UKMO_GLOBAL", "AURO_IFS", "WN3_0P05",
)
# Universal 0-DOF continuous land-purity valve for coarse 0.25-deg AI models trained
# on cell-averaged ERA5 T2m without sub-grid land/ocean tiling:
#   g(lsm) = clip((lsm - 0.50) / 0.35, 0.0, 1.0) ** 2
# Verified on strict 80-day 5-cluster P0 walk-forward (L1_LSM_CONT_50_85):
#   dLS = -0.00259 [-0.00387, -0.00131], max cluster = C1_COAST = -0.00068 (all 5 < 0).
LSM_VALVE_PRODUCTS: frozenset[str] = frozenset({"AURO_IFS"})
LSM_VALVE_LO: float = 0.50
LSM_VALVE_HI: float = 0.85
LSM_VALVE_POWER: float = 2.0
#: Pure native high-resolution regional deterministic models, active for <= REGIONAL_MAX_HOURS.
REGIONAL_PRODUCTS: tuple[str, ...] = ("HRRR", "NBM", "ICON_EU", "MSM")
ALL_DET_PRODUCTS: tuple[str, ...] = DET_PRODUCTS + REGIONAL_PRODUCTS
DET_SYSTEM_IDS: frozenset[str] = frozenset(SYSTEM_IDS[p] for p in ALL_DET_PRODUCTS)
_PRODUCT_OF_SYSTEM = {SYSTEM_IDS[p]: p for p in ALL_DET_PRODUCTS}
REGIONAL_MAX_HOURS = 36.0
MIN_DET = 3
HALF_LIFE_DAYS = 25.0
MIN_NEFF = 3.0
DF_MIN = 2.5
LOG_DF_CLIP = (-3.0, 4.5)
REG_L2 = 1e-4


def lead_covariate(hours_to_settlement: float) -> float:
    """L, the regression's lead term: hours to settlement floored to the hour.

    v2 (2026-10-27, user ruling 「Round the lead to whole hours」): the
    continuous hours moved P0 a little every ~6-minute cycle, so every cycle
    wrote a new P0 and P1 replayed its whole observation chain on it -- P0
    3.3k -> 10k envelopes a day, P1 8.8k -> 29.9k, the bridge, update proofs
    and training facts x3.3, and the store hit its ceiling 10-27 03:40Z.
    Floored, a scope's P0 moves on an hour boundary or new evidence only.
    Serving, the daily fit and the root replay all read L here.
    """

    return (math.floor(float(hours_to_settlement)) - 36.0) / 24.0


FLOOR = 1e-3
N_THETA_V10 = len(FAMILIES) + 12
N_THETA_V11 = len(FAMILIES) + 19
N_THETA_V12 = len(FAMILIES) + 21
N_THETA_V14 = len(FAMILIES) + 23
N_THETA = len(FAMILIES) + 24
SD_FLOOR_IDX = len(FAMILIES) + 18
MU_CLD_LAT_IDX = len(FAMILIES) + 19
SD_RAD_IDX = len(FAMILIES) + 20
MU_PEAK_OFF_NOON_IDX = len(FAMILIES) + 21
SD_LOG_WIND_IDX = len(FAMILIES) + 22
MU_LAPSE_RAD_IDX = len(FAMILIES) + 23
MU_CLD_LAT_BOUNDS: tuple[float, float] = (-1.5, 0.0)
SD_RAD_BOUNDS: tuple[float, float] = (-0.35, 0.0)
MU_PEAK_OFF_NOON_BOUNDS: tuple[float, float] = (-0.5, 0.0)
SD_LOG_WIND_BOUNDS: tuple[float, float] = (-0.35, 0.0)
MU_LAPSE_RAD_BOUNDS: tuple[float, float] = (0.0, 0.60)
PEAK_OFF_NOON_CENTER_H = 14.5
PEAK_OFF_NOON_DEADZONE_H = 1.0
LOG_WIND_CENTER = 2.6
#: Theta layout: one log-multiplier per family (6 native + GOOGLE_WN3), 12 v10 core scalars,
#: 7 v11 calibration scalars,
#: + 2 v12 C8_CLD_LAT_SD physical scalars (mu_cld_lat <= 0, sd_rad <= 0),
#: + 2 v13 C2_WIND_SD+PEAK physical scalars (mu_peak_off_noon <= 0, sd_log_wind <= 0),
#: + 1 v15 P1_CLOUDY cloudy-sided unified-17+ dynamic lapse scalar (beta_lapse_rad >= 0).
THETA_NAMES: tuple[str, ...] = tuple(f"beta_{f}" for f in FAMILIES) + (
    "a", "w0", "w1", "c0", "c1", "c2", "c3", "r_warm", "r_cold", "log_df", "alpha_rad", "c4",
    "a_f", "c_f", "c_gap", "w_prec", "log_skew0", "k_asym", "sd_floor",
    "mu_cld_lat", "sd_rad",
    "mu_peak_off_noon", "sd_log_wind",
    "beta_lapse_rad",
)
THETA_REG_VEC: tuple[float, ...] = (REG_L2,) * N_THETA_V10 + (
    1.5e-3, 1.5e-3, 2.0e-3, 2.0e-3, 2.0e-3, 2.0e-3, 2.0e-3,
    2.0e-3, 2.0e-3,
    2.0e-3, 2.0e-3,
    2.0e-3,
)
THETA_BOUNDS: tuple[tuple[float | None, float | None], ...] = (
    ((None, None),) * N_THETA_V11
    + (MU_CLD_LAT_BOUNDS, SD_RAD_BOUNDS, MU_PEAK_OFF_NOON_BOUNDS, SD_LOG_WIND_BOUNDS, MU_LAPSE_RAD_BOUNDS)
)
SD_FLOOR_CAP_C = 0.55
LOG_SKEW0_CLIP = (-0.35, 0.35)
K_ASYM_CLIP = (-0.30, 0.30)
LOG_GAMMA_CLIP = (-0.45, 0.45)
#: Charter 240 on the walk-forward: scored decisions from here (the current
#: ensemble chain, charter 255), at least this many event days.
SCORE_FROM_DECISION_UTC = "2026-10-01T00:00:00Z"
VERDICT_MIN_EVENT_DAYS = 20

_FIT_CACHE: dict[str, Any] = {}
_TERRAIN_CACHE: dict[str, Any] = {}


def theta_df(theta: Sequence[float]) -> float | None:
    """Student-t degrees of freedom from theta, or None for legacy Gaussian theta."""

    nf = len(FAMILIES)
    if len(theta) < nf + 10:
        return None
    val = float(np.clip(float(theta[nf + 9]), LOG_DF_CLIP[0], LOG_DF_CLIP[1]))
    return DF_MIN + math.exp(val)


_THETA_TAIL_LENGTHS = (12, 19, 21, 23, 24)  # v10 / v11 / v12 / v14 / v15 non-family scalars


def fit_families(fit: Mapping[str, Any] | None) -> tuple[str, ...]:
    """The family layout a fit artifact's theta was written in.

    The artifact's own ``families`` list when present; otherwise inferred from
    the theta length (current layout vs the pre-Phase-2 six native families).
    """

    fams = (fit or {}).get("families")
    if isinstance(fams, (list, tuple)) and fams and all(isinstance(f, str) for f in fams):
        return tuple(str(f) for f in fams)
    n = len((fit or {}).get("theta") or ())
    if n in {len(NATIVE_ENSEMBLE_FAMILIES) + k for k in _THETA_TAIL_LENGTHS}:
        return NATIVE_ENSEMBLE_FAMILIES
    return FAMILIES


def theta_in_current_layout(theta: Sequence[float], families: Sequence[str]) -> list[float]:
    """Re-index a theta written under ``families`` into the current ``FAMILIES`` layout.

    A family the artifact never fitted gets a neutral 0.0 log-multiplier; it is
    never seated either (serving only attaches families the artifact fitted),
    so a pre-Phase-2 six-family fit serves bit-for-bit as before.
    """

    fams = tuple(families)
    vals = [float(x) for x in theta]
    if fams == FAMILIES:
        return vals
    beta = {f: vals[i] for i, f in enumerate(fams) if i < len(vals)}
    return [beta.get(f, 0.0) for f in FAMILIES] + vals[len(fams):]


# ---------------------------------------------------------------------------
# Geometry and inputs.


def geometry(ordered: Sequence[str], intervals: Mapping[str, Sequence[float | None]]) -> dict[str, list[float]]:
    """Source cells (open bucket cut at the median bucket width) and target bounds."""

    widths = [float(hi) - float(lo) for lo, hi in (intervals[k] for k in ordered) if lo is not None and hi is not None]
    w = statistics.median(widths) if widths else 1.0
    slo, shi, tlo, thi = [], [], [], []
    for key in ordered:
        lo, hi = intervals[key]
        slo.append(float(lo) if lo is not None else float(hi) - w)
        shi.append(float(hi) if hi is not None else float(lo) + w)
        tlo.append(float(lo) if lo is not None else -math.inf)
        thi.append(float(hi) if hi is not None else math.inf)
    return {"slo": slo, "shi": shi, "tlo": tlo, "thi": thi}


def vector_moments(vector: Sequence[float], geom: Mapping[str, Sequence[float]]) -> tuple[float, float]:
    """Mean and standard deviation of a bucket vector read as uniform within each cell."""

    v = np.asarray(vector, float)
    v = v / v.sum()
    slo, shi = np.asarray(geom["slo"]), np.asarray(geom["shi"])
    mid, width = (slo + shi) / 2.0, shi - slo
    mu = float((v * mid).sum())
    var = float((v * (mid - mu) ** 2).sum() + (v * width ** 2).sum() / 12.0)
    return mu, math.sqrt(max(var, 1e-4))


def family_moments(
    system_probabilities: Mapping[str, Mapping[str, float]],
    family_by_system: Mapping[str, str],
    ordered: Sequence[str],
    geom: Mapping[str, Sequence[float]],
) -> dict[str, list[float]]:
    """Per seated family [m_f, s_f]; several systems of a family are pooled equally."""

    pooled: dict[str, list[list[float]]] = {}
    for system, vec in system_probabilities.items():
        family = str(family_by_system.get(system, system))
        if family not in FAMILIES or not isinstance(vec, Mapping) or not set(ordered) <= set(vec):
            continue
        pooled.setdefault(family, []).append([float(vec[k]) for k in ordered])
    out = {}
    for family, vectors in pooled.items():
        mean_vec = np.mean(np.asarray(vectors), axis=0)
        out[family] = list(vector_moments(mean_vec, geom))
    return out


def load_terrain_table(path: Path | None = None) -> dict[str, Any] | None:
    """L1 elevation lapse-rate table (prefers v2 unified 17+ native HSURF table), cached on mtime."""

    if path is not None:
        target = Path(path)
    elif terrain.TERRAIN_PATH_V2.is_file():
        target = terrain.TERRAIN_PATH_V2
    else:
        target = Path(terrain.TERRAIN_PATH)
    try:
        stamp = target.stat().st_mtime_ns
    except OSError:
        return None
    cached = _TERRAIN_CACHE.get(str(target))
    if cached and cached[0] == stamp:
        return cached[1]
    payload = terrain.read(target)
    if payload is None:
        return None
    _TERRAIN_CACHE.clear()
    _TERRAIN_CACHE[str(target)] = (stamp, payload)
    return payload


def build_dz_hm_table(terrain_table: Mapping[str, Any] | None) -> dict[str, dict[str, float]]:
    """Extract hectometer grid-minus-station elevation offset ``(height_m - elev_m) / 100.0``
    for all deterministic products and native ensemble families in ``terrain_table``."""

    if not isinstance(terrain_table, Mapping):
        return {}
    systems = terrain_table.get("systems")
    if not isinstance(systems, Mapping):
        return {}
    out: dict[str, dict[str, float]] = {}
    for prod in (*ALL_DET_PRODUCTS, "GFS_SFLUX"):
        sid = SYSTEM_IDS.get(prod)
        st_map = systems.get(sid) if sid else None
        if not isinstance(st_map, Mapping):
            continue
        dz_p: dict[str, float] = {}
        for st, info in st_map.items():
            if not isinstance(info, Mapping):
                continue
            hm, se = info.get("height_m"), info.get("station_elevation_m")
            if isinstance(hm, (int, float)) and isinstance(se, (int, float)):
                dz_p[str(st).upper()] = (float(hm) - float(se)) / 100.0
        if dz_p:
            out[prod] = dz_p
    for fam, sid in ENSEMBLE_TERRAIN_SYSTEM_BY_FAMILY.items():
        st_map = systems.get(sid)
        if not isinstance(st_map, Mapping):
            continue
        dz_f: dict[str, float] = {}
        for st, info in st_map.items():
            if not isinstance(info, Mapping):
                continue
            hm, se = info.get("height_m"), info.get("station_elevation_m")
            if isinstance(hm, (int, float)) and isinstance(se, (int, float)):
                dz_f[str(st).upper()] = (float(hm) - float(se)) / 100.0
        if dz_f:
            out[f"FAM:{fam}"] = dz_f
    return out


def compute_cloudy_lapse_rad_scalar(
    *,
    station_id: str | None,
    rad_eff: float,
    det_products_present: Sequence[str],
    seated_families: Sequence[str],
    family_prior_weights: Mapping[str, float] | Sequence[float] | None,
    dz_table: Mapping[str, Mapping[str, float]] | None,
    station_mae: Mapping[str, Mapping[str, float]] | None = None,
    fleet_mae: Mapping[str, float] | None = None,
) -> float:
    """P1_CLOUDY unified-17+ dynamic lapse covariate: ``min(rad_eff, 0.0) * (dz_hm / 5.0)``.

    Thermodynamic asymmetry: static L1 already applies 8.5 C/km (near the 9.8 C/km dry-adiabatic
    ceiling). Strictly 0.0 on sunny days (``rad_eff >= 0``); monotonically flattens excessive L1
    warming/cooling on overcast/inversion days (``rad_eff < 0``) when ``beta_lapse_rad >= 0``.
    """

    r_neg = min(float(rad_eff), 0.0)
    if abs(r_neg) < 1e-9 or not station_id or not dz_table:
        return 0.0
    st = str(station_id).upper()
    det_num, det_den = 0.0, 0.0
    for p in det_products_present:
        pm = dz_table.get(p)
        if pm and st in pm:
            mae_p = float((station_mae or {}).get(p, {}).get(st, (fleet_mae or {}).get(p, 1.0)))
            wp = 1.0 / (max(mae_p, 0.40) ** 2)
            det_num += wp * float(pm[st])
            det_den += wp
    dz_det = (det_num / det_den) if det_den > 1e-9 else 0.0

    ens_num, ens_den = 0.0, 0.0
    for j, fam in enumerate(FAMILIES):
        if fam not in seated_families:
            continue
        fm = dz_table.get(f"FAM:{fam}")
        if fm and st in fm:
            if isinstance(family_prior_weights, Mapping):
                wf_j = max(float(family_prior_weights.get(fam, 1.0)), 1e-6)
            elif family_prior_weights is not None and j < len(family_prior_weights):
                wf_j = max(float(family_prior_weights[j]), 1e-6)
            else:
                wf_j = 1.0
            ens_num += wf_j * float(fm[st])
            ens_den += wf_j
    dz_ens = (ens_num / ens_den) if ens_den > 1e-9 else dz_det
    dz_hm = 0.55 * dz_det + 0.45 * dz_ens
    return float(r_neg * (dz_hm / 5.0))


def _product_retired_for_station(product: str, station_id: str | None) -> bool:
    """True when ``product``'s active extraction version is retired at ``station_id``."""

    if not station_id:
        return False
    from .regional_point_lane import EXTRACTION_VERSIONS, retired_cell_row  # noqa: PLC0415

    sid = SYSTEM_IDS.get(product)
    ver = EXTRACTION_VERSIONS.get(product)
    if not sid or not ver:
        return False
    return retired_cell_row(sid, str(station_id), ver)


def det_lsm_weight(
    product: str,
    station_id: str | None,
    terrain_table: Mapping[str, Any] | None,
) -> float:
    """Single-source-of-truth continuous land-purity reliability multiplier g(lsm) in [0, 1].

    For ``LSM_VALVE_PRODUCTS`` (coarse 0.25-deg AI models), maps static
    ``land_fraction`` from ``terrain_table`` through
    ``clip((lsm - 0.50) / 0.35, 0.0, 1.0) ** 2``:
      - ``lsm <= 0.50`` -> ``0.0`` (omitted from ``apply_terrain`` and weighting)
      - ``0.50 < lsm < 0.85`` -> smooth quadratic attenuation (applied via ``mae_eff = mae / sqrt(g)``)
      - ``lsm >= 0.85`` -> ``1.0`` (full weight)
    Returns ``1.0`` for all other products or when ``land_fraction`` is unavailable.
    """

    if product not in LSM_VALVE_PRODUCTS or not station_id or terrain_table is None:
        return 1.0
    sid = SYSTEM_IDS.get(product)
    if not sid:
        return 1.0
    lsm = terrain.land_fraction(terrain_table, system_id=sid, station_id=str(station_id).upper())
    if lsm is None:
        return 1.0
    if lsm <= LSM_VALVE_LO:
        return 0.0
    if lsm >= LSM_VALVE_HI:
        return 1.0
    return ((float(lsm) - LSM_VALVE_LO) / (LSM_VALVE_HI - LSM_VALVE_LO)) ** LSM_VALVE_POWER


def apply_terrain(
    values: Mapping[str, float],
    *,
    station_id: str | None,
    terrain_table: Mapping[str, Any] | None,
    products: Sequence[str] = ALL_DET_PRODUCTS,
    prefer_gfs_sflux: bool = False,
) -> dict[str, float]:
    """Apply L1 elevation lapse-rate offsets where the terrain table carries the product."""

    out: dict[str, float] = {}
    for product in products:
        source = "GFS_SFLUX" if (prefer_gfs_sflux and product == "GFS" and "GFS_SFLUX" in values) else product
        if source not in values:
            continue
        if _product_retired_for_station(source, station_id):
            continue
        if det_lsm_weight(source, station_id, terrain_table) <= 0.0:
            continue
        val = float(values[source])
        if station_id and terrain_table is not None:
            sid = SYSTEM_IDS.get(source)
            if sid:
                off = terrain.offset_c(terrain_table, system_id=sid, station_id=station_id)
                if off is not None:
                    val += float(off)
        out[product] = val
    return out


def lead_band(hours_to_settlement: float | None) -> str | None:
    """Discrete lead band (``far`` >36h, ``near`` 12..36h, ``lt12`` 0..12h) for L2 band offsets."""

    if hours_to_settlement is None:
        return None
    h = float(hours_to_settlement)
    if h > 36.0:
        return "far"
    if h >= 12.0:
        return "near"
    if h > 0.0:
        return "lt12"
    return None


def read_deterministic(
    conn: Any, *, station_id: str, event_date: str, as_of_utc: str, settlement_timezone: str,
    rows: Sequence[Mapping[str, Any]] | None = None,
    quantiles: Mapping[str, tuple[Mapping[str, float], Mapping[str, float]]] | None = None,
) -> dict[str, Any]:
    """The pure native deterministic day maxima knowable at ``as_of_utc``. Never raises.

    For ``WN3_0P05`` the entry also carries ``sigma_c`` (WeatherNext 3 64-member
    spread of the same run, ``wn3_spread_sigma``) when its p10/p90 are stored;
    ``quantiles`` lets a caller that already read the station-day hand them in.
    """

    from .deterministic_forecast_family import feature_at  # noqa: PLC0415
    from .regional_point_lane import quantiles_for, runs_for  # noqa: PLC0415

    sys_list = sorted(DET_SYSTEM_IDS | ({SYSTEM_IDS["GFS_SFLUX"]} if "GFS_SFLUX" in SYSTEM_IDS else set()))
    try:
        if rows is None and conn is not None:
            rows = runs_for(conn, station_id=station_id, event_date=event_date, as_of_utc=as_of_utc)
        features = feature_at(
            conn, station_id=station_id, event_date=event_date, as_of_utc=as_of_utc,
            settlement_timezone=settlement_timezone, systems=sys_list, rows=rows,
        )
    except Exception as exc:  # noqa: BLE001
        return {"state": "ERROR", "error": f"{type(exc).__name__}: {str(exc)[:160]}", "systems": {}}
    as_of_dt: datetime | None = None
    try:
        as_of_dt = datetime.fromisoformat(str(as_of_utc).replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:  # noqa: BLE001
        as_of_dt = None
    systems = {}
    peak_hours: list[float] = []
    sflux_sid = SYSTEM_IDS.get("GFS_SFLUX")
    for system_id, feature in sorted(features.items()):
        product = "GFS_SFLUX" if str(system_id) == sflux_sid else _PRODUCT_OF_SYSTEM.get(str(system_id))
        if product is not None:
            init_str = str(feature.get("run_init_utc") or "")
            entry: dict[str, Any] = {
                "day_max_c": round(float(feature["day_max_c"]), 3),
                "run_init_utc": init_str,
            }
            if as_of_dt is not None and init_str:
                try:
                    init_dt = datetime.fromisoformat(init_str.replace("Z", "+00:00")).astimezone(timezone.utc)
                    entry["age_hours"] = round(max(0.0, (as_of_dt - init_dt).total_seconds() / 3600.0), 2)
                except Exception:  # noqa: BLE001
                    pass
            pk_h = feature.get("peak_local_hour")
            if isinstance(pk_h, (int, float)) and not isinstance(pk_h, bool):
                entry["peak_local_hour"] = round(float(pk_h), 2)
                peak_hours.append(float(pk_h))
            systems[product] = entry
    wn3_entry = systems.get(WN3_PRODUCT)
    if wn3_entry is not None and wn3_entry.get("run_init_utc"):
        try:
            wn3_sid = SYSTEM_IDS[WN3_PRODUCT]
            q_map = quantiles
            if q_map is None:
                q_map = quantiles_for(
                    conn,
                    station_id=station_id,
                    event_date=event_date,
                    system_id=wn3_sid,
                    as_of_utc=as_of_utc,
                )
            sigma = wn3_spread_sigma(
                rows=[r for r in (rows or ()) if str(r.get("ensemble_system_id")) == wn3_sid],
                quantiles=q_map or {},
                event_date=event_date,
                settlement_timezone=settlement_timezone,
                as_of_utc=as_of_utc,
                run_init_utc=str(wn3_entry["run_init_utc"]),
            )
        except Exception:  # noqa: BLE001 -- spread is optional evidence; the mean stands alone
            sigma = None
        if sigma is not None:
            wn3_entry["sigma_c"] = sigma
    median_peak_h = round(float(np.median(peak_hours)), 2) if peak_hours else None
    return {"state": "ok", "systems": systems, "peak_local_hour": median_peak_h}


def _utc_points(curve: Mapping[str, Any] | None) -> list[tuple[datetime, float]]:
    pts: list[tuple[datetime, float]] = []
    for stamp, val in (curve or {}).items():
        try:
            when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone(timezone.utc)
            fv = float(val)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fv):
            pts.append((when, fv))
    pts.sort(key=lambda item: item[0])
    return pts


def wn3_spread_sigma(
    *,
    rows: Sequence[Mapping[str, Any]],
    quantiles: Mapping[str, tuple[Mapping[str, float], Mapping[str, float]]],
    event_date: str,
    settlement_timezone: str,
    as_of_utc: str,
    run_init_utc: str,
) -> float | None:
    """WeatherNext 3 day-max spread of the run ``feature_at`` chose, or None.

    ``(max p90 - max p10) / 2.5631`` over the station's local day of that run's
    calibrated per-hour quantiles, floored at 0.25 C.  When the run was issued
    after local midnight, the truncated ``[00:00, first valid)`` hours are
    spliced from the newest knowable run issued at or before midnight that has
    in-day hours -- the same splice ``feature_at`` applies to the mean.
    """

    from zoneinfo import ZoneInfo  # noqa: PLC0415

    chosen = quantiles.get(str(run_init_utc))
    if not chosen:
        return None
    zone = ZoneInfo(settlement_timezone)
    day = date.fromisoformat(str(event_date))
    start_utc = datetime.combine(day, datetime.min.time(), tzinfo=zone).astimezone(timezone.utc)
    end_utc = (datetime.combine(day, datetime.min.time(), tzinfo=zone) + timedelta(days=1)).astimezone(timezone.utc)
    d10 = [v for t, v in _utc_points(chosen[0]) if start_utc <= t < end_utc]
    d90 = [v for t, v in _utc_points(chosen[1]) if start_utc <= t < end_utc]
    max_p10 = max(d10) if d10 else None
    max_p90 = max(d90) if d90 else None
    newest_init = datetime.fromisoformat(str(run_init_utc).replace("Z", "+00:00")).astimezone(timezone.utc)
    if newest_init > start_utc and max_p10 is not None and max_p90 is not None:
        eligible = sorted(
            (r for r in rows if str(r.get("knowable_at_utc") or "") <= str(as_of_utc)),
            key=lambda r: str(r["run_init_utc"]), reverse=True,
        )
        newest_row = next((r for r in eligible if str(r["run_init_utc"]) == str(run_init_utc)), None)
        newest_in_day = [
            t for t, _v in _utc_points((newest_row or {}).get("hourly_c")) if start_utc <= t < end_utc
        ]
        cutoff = newest_in_day[0] if newest_in_day else newest_init
        if cutoff > start_utc:
            for prior in eligible:
                prior_init = datetime.fromisoformat(
                    str(prior["run_init_utc"]).replace("Z", "+00:00")
                ).astimezone(timezone.utc)
                if prior_init > start_utc:
                    continue
                if not any(start_utc <= t < end_utc for t, _v in _utc_points(prior.get("hourly_c"))):
                    continue
                pq = quantiles.get(str(prior["run_init_utc"]))
                if pq:
                    early_10 = [v for t, v in _utc_points(pq[0]) if start_utc <= t < cutoff]
                    early_90 = [v for t, v in _utc_points(pq[1]) if start_utc <= t < cutoff]
                    if early_10:
                        max_p10 = max(max_p10, max(early_10))
                    if early_90:
                        max_p90 = max(max_p90, max(early_90))
                break
    if max_p10 is None or max_p90 is None:
        return None
    return round(max(WN3_SIGMA_FLOOR_C, (max_p90 - max_p10) / WN3_Z90_MINUS_Z10), 4)


def wn3_calibrated_mean(
    raw_day_max_c: float,
    *,
    band: str | None,
    bias_fleet: float,
    det_band_offset_wn3: Mapping[str, float] | None = None,
    station_bias_entry: Sequence[float] | None = None,
    loo_bias: float | None = None,
) -> float:
    """The GOOGLE_WN3 family centre: raw WN3 day max + det band offset + bias.

    Training passes the leave-one-day-out bias (``loo_bias``); serving passes
    the EB-shrunk station bias ``[b_s, k]`` exactly as ``det_features`` does.
    """

    bo = float((det_band_offset_wn3 or {}).get(str(band or "lt12"), 0.0))
    if loo_bias is not None:
        b = float(loo_bias)
    elif station_bias_entry:
        b = float(bias_fleet) + float(station_bias_entry[1]) * (float(station_bias_entry[0]) - float(bias_fleet))
    else:
        b = float(bias_fleet)
    return float(raw_day_max_c) + bo + b


def wn3_family_inputs(
    moments: Mapping[str, Sequence[float]],
    system_weights: Mapping[str, Any] | None,
    family_by_system: Mapping[str, str] | None,
    *,
    m_cal: float,
    sigma: float,
) -> tuple[dict[str, list[float]], dict[str, Any], dict[str, str]]:
    """Seat GOOGLE_WN3 as one more family: ``[m_cal, sigma]`` plus its prior weight.

    The prior weight is the mean of the envelope's positive system weights
    (one average native system), carried by the pseudo system ``WN3_ENS_SYSTEM``.
    One function for training and serving, so both seat it identically.
    """

    nm = {f: list(v) for f, v in moments.items()}
    nm[WN3_FAMILY] = [round(float(m_cal), 4), float(sigma)]
    sw = dict(system_weights or {})
    fb = dict(family_by_system or {})
    pos_w = [float(v) for v in sw.values() if v is not None and float(v) > 0.0]
    sw[WN3_ENS_SYSTEM] = float(np.mean(pos_w)) if pos_w else (1.0 / 6.0)
    fb[WN3_ENS_SYSTEM] = WN3_FAMILY
    return nm, sw, fb


def read_pre_event_inversion_fog(
    conn: Any,
    *,
    station_id: str,
    event_date: str,
    as_of_utc: str,
) -> dict[str, Any]:
    """Read-only as-of pre-event morning fog/humidity & 850hPa inversion metrics.

    Strictly observational/shadow for ``p0_ngr`` receipts (never alters mu/sd/probabilities).
    Never raises: missing table or absent as-of row returns ``{"state": "UNAVAILABLE"}``.
    """

    try:
        row = conn.execute(
            f"SELECT captured_at_utc, morning_rh_mean_pct, morning_dewpoint_dep_c,"
            " morning_temp_2m_08h_c, temp_850hpa_08h_c, inversion_850_2m_08h_c,"
            " windspeed_10m_max, precipitation_sum, capture_mode,"
            " daytime_rh_10_15h_pct, daytime_wind_10_15h_kmh"
            f" FROM {INVERSION_FOG_TABLE}"
            " WHERE station_id=? AND local_date=? AND capture_mode='forward'"
            " AND captured_at_utc<=?"
            " ORDER BY captured_at_utc DESC LIMIT 1",
            (str(station_id), str(event_date), str(as_of_utc)),
        ).fetchone()
    except Exception:  # noqa: BLE001
        return {"state": "UNAVAILABLE"}
    if row is None:
        return {"state": "UNAVAILABLE"}
    return {
        "state": "READONLY",
        "captured_at_utc": str(row[0]),
        "morning_rh_mean_pct": None if row[1] is None else round(float(row[1]), 2),
        "morning_dewpoint_dep_c": None if row[2] is None else round(float(row[2]), 3),
        "morning_temp_2m_08h_c": None if row[3] is None else round(float(row[3]), 3),
        "temp_850hpa_08h_c": None if row[4] is None else round(float(row[4]), 3),
        "inversion_850_2m_08h_c": None if row[5] is None else round(float(row[5]), 3),
        "windspeed_10m_max": None if row[6] is None else round(float(row[6]), 2),
        "precipitation_sum": None if row[7] is None else round(float(row[7]), 3),
        "capture_mode": str(row[8]),
        "daytime_rh_10_15h_pct": None if row[9] is None else round(float(row[9]), 2),
        "daytime_wind_10_15h_kmh": None if row[10] is None else round(float(row[10]), 2),
    }


def det_features(
    values: Mapping[str, float],
    bias: Mapping[str, float],
    *,
    station_id: str | None = None,
    station_bias: Mapping[str, Mapping[str, Sequence[float]]] | None = None,
    hours_to_settlement: float | None = None,
    terrain_table: Mapping[str, Any] | None = None,
    station_mae: Mapping[str, Mapping[str, float]] | None = None,
    fleet_mae: Mapping[str, float] | None = None,
    det_band_offset: Mapping[str, Mapping[str, float]] | None = None,
    sflux_stations: Sequence[str] | set[str] | None = None,
    inv_mae_power: float = 1.0,
    ages: Mapping[str, float] | None = None,
    return_sd: bool = False,
) -> tuple[float, float] | tuple[float, float, float] | None:
    """F (inverse-MAE^p + run-age freshness weighted mean when MAE supplied, else median) and Z = log(SD + 0.2)."""

    use_regional = hours_to_settlement is not None and float(hours_to_settlement) <= REGIONAL_MAX_HOURS
    products = ALL_DET_PRODUCTS if use_regional else DET_PRODUCTS
    st_upper = str(station_id).upper() if station_id else ""
    sflux_set = {str(s).upper() for s in (sflux_stations or ())}
    prefer_sflux = bool(st_upper and st_upper in sflux_set and "GFS_SFLUX" in values and "GFS_SFLUX" in bias)
    l1 = apply_terrain(
        values, station_id=station_id, terrain_table=terrain_table,
        products=products, prefer_gfs_sflux=prefer_sflux,
    )
    band = lead_band(hours_to_settlement)
    use_inv_mae = bool(station_mae or fleet_mae)
    pwr = float(inv_mae_power)
    h_val = None if hours_to_settlement is None else float(hours_to_settlement)
    corrected: list[float] = []
    weights: list[float] = []
    for product, val in l1.items():
        stat_key = "GFS_SFLUX" if (prefer_sflux and product == "GFS") else product
        b_fleet = float(bias.get(stat_key, 0.0))
        if station_id and station_bias and stat_key in station_bias and station_id in station_bias[stat_key]:
            b_s, k = station_bias[stat_key][station_id]
            b = b_fleet + float(k) * (float(b_s) - b_fleet)
        else:
            b = b_fleet
        b_off = float(((det_band_offset or {}).get(stat_key) or {}).get(band, 0.0)) if band else 0.0
        corrected.append(val + b_off + b)
        if use_inv_mae:
            mae_val = None
            if station_id and station_mae and stat_key in station_mae and station_id in station_mae[stat_key]:
                mae_val = float(station_mae[stat_key][station_id])
            elif fleet_mae and stat_key in fleet_mae:
                mae_val = float(fleet_mae[stat_key])
            mae_eff = max(mae_val if mae_val is not None else 1.0, STATION_MAE_FLOOR_C)
            lsm_w = det_lsm_weight(stat_key, station_id, terrain_table)
            if 0.0 < lsm_w < 1.0:
                mae_eff = mae_eff / math.sqrt(lsm_w)
            w = (1.0 / mae_eff) ** pwr
            if ages:
                age_h = ages.get(stat_key, ages.get(product))
                if isinstance(age_h, (int, float)) and not isinstance(age_h, bool):
                    w *= math.exp(-min(max(float(age_h) - DET_RUN_AGE_FREE_HOURS, 0.0), DET_RUN_AGE_CAP_HOURS) / DET_RUN_AGE_DECAY_HOURS)
            if ages and product in REGIONAL_PRODUCTS and h_val is not None and h_val <= REGIONAL_PROXIMITY_HOURS:
                w *= 1.0 + REGIONAL_PROXIMITY_BOOST * max(0.0, (REGIONAL_PROXIMITY_HOURS - h_val) / REGIONAL_PROXIMITY_HOURS)
            weights.append(w)
    if len(corrected) < MIN_DET:
        return None
    if not use_inv_mae:
        sd_raw = float(np.std(corrected))
        med = statistics.median(corrected)
        z_raw = math.log(sd_raw + 0.2)
        return (med, z_raw, max(sd_raw, 0.05)) if return_sd else (med, z_raw)
    c_arr = np.asarray(corrected, float)
    w_arr = np.asarray(weights, float)
    w_arr = w_arr / float(w_arr.sum())
    mu_w = float(np.dot(w_arr, c_arr))
    sd_w = math.sqrt(max(float(np.dot(w_arr, (c_arr - mu_w) ** 2)), 0.0))
    z_w = math.log(sd_w + 0.2)
    return (mu_w, z_w, max(sd_w, 0.05)) if return_sd else (mu_w, z_w)


# ---------------------------------------------------------------------------
# The model: one implementation, batched, with fast exact gradient.


MIN_FAMILY_PRIOR = 1e-4


def family_priors(
    moments: Mapping[str, Sequence[float]],
    *,
    system_weights: Mapping[str, Any] | None = None,
    family_by_system: Mapping[str, str] | None = None,
) -> list[float]:
    """Per-family Charter 242 station x model shrunk weight prior (uniform 1.0 when absent)."""

    if not system_weights or not family_by_system:
        return [1.0] * len(FAMILIES)
    fam_w: dict[str, float] = {}
    for sys_id, raw_w in system_weights.items():
        if raw_w is None:
            continue
        w_val = float(raw_w)
        if w_val <= 0.0:
            continue
        fam = str(family_by_system.get(sys_id, sys_id))
        if fam in moments:
            fam_w[fam] = fam_w.get(fam, 0.0) + w_val
    seated = [f for f in FAMILIES if f in moments]
    tot = sum(fam_w.get(f, 0.0) for f in seated)
    if tot <= 1e-6 or not seated:
        return [1.0] * len(FAMILIES)
    return [
        max(fam_w.get(f, 0.0) / tot, MIN_FAMILY_PRIOR) if f in moments else 1.0
        for f in FAMILIES
    ]


def adjust_ensemble_inputs(
    moments: Mapping[str, Sequence[float]],
    priors: Sequence[float],
    *,
    station_id: str | None = None,
    hours_to_settlement: float | None = None,
    ens_band_offset: Mapping[str, Mapping[str, float]] | None = None,
    ens_skill_mult: Mapping[str, Mapping[str, float]] | None = None,
    all_band_skill: bool = True,
    icon_eps_cycle: str | None = None,
    icon_eps_cycle_offsets_c: Mapping[str, float] | None = None,
) -> tuple[dict[str, tuple[float, float]], list[float]]:
    """Apply P2 causal ensemble lead-band offsets, P4 ICON_EPS cycle-phase offset & station skill prior sharpening."""

    adj_m: dict[str, tuple[float, float]] = {f: (float(v[0]), float(v[1])) for f, v in moments.items()}
    adj_p: list[float] = [float(x) for x in priors]
    if icon_eps_cycle_offsets_c and icon_eps_cycle and "DWD_ICON_EPS" in adj_m:
        cyc = str(icon_eps_cycle).strip().upper()
        if cyc in ("06Z", "18Z"):
            d_ic = float(icon_eps_cycle_offsets_c.get("delta_6h_c", 0.0))
        elif cyc in ("00Z", "12Z"):
            d_ic = float(icon_eps_cycle_offsets_c.get("delta_3h_c", 0.0))
        else:
            d_ic = 0.0
        if abs(d_ic) > 1e-9:
            mf_ic, sf_ic = adj_m["DWD_ICON_EPS"]
            adj_m["DWD_ICON_EPS"] = (mf_ic + d_ic, sf_ic)
    if not (ens_band_offset or ens_skill_mult) or not adj_m:
        return adj_m, adj_p
    st_u = str(station_id).upper() if station_id else ""
    band = lead_band(hours_to_settlement)
    if ens_band_offset and band:
        for fam, (mf, sf) in list(adj_m.items()):
            bo = float(((ens_band_offset.get(fam) or {}).get(band, 0.0)))
            if bo:
                adj_m[fam] = (mf + bo, sf)
    if ens_skill_mult and st_u and (all_band_skill or band != "lt12"):
        seated_idx = [i for i, f in enumerate(FAMILIES) if f in adj_m]
        if seated_idx:
            for i in seated_idx:
                fam = FAMILIES[i]
                mult = float(((ens_skill_mult.get(fam) or {}).get(st_u, 1.0)))
                adj_p[i] = max(adj_p[i] * mult, MIN_FAMILY_PRIOR)
            s_tot = sum(adj_p[i] for i in seated_idx)
            if s_tot > 1e-6:
                for i in seated_idx:
                    adj_p[i] = max(adj_p[i] / s_tot, MIN_FAMILY_PRIOR)
    return adj_m, adj_p


def cloud_lat_feature(
    cloudcover_mean_pct: Any,
    latitude_deg: Any,
    *,
    rad_mult: float = 1.0,
) -> float:
    """Dimensionless latitude-weighted pre-event cloud covariate ``((cld - 0.5) * |lat| / 45) * rad_mult``.

    Uses strict-as-of forward ``cloudcover_mean`` (0..100%) and station latitude; returns ``0.0``
    (neutral) when either input is absent or non-finite so missing cloud data never fails closed.
    """

    if (
        cloudcover_mean_pct is None
        or isinstance(cloudcover_mean_pct, bool)
        or latitude_deg is None
        or isinstance(latitude_deg, bool)
    ):
        return 0.0
    try:
        cld_f = float(cloudcover_mean_pct) / 100.0
        lat_f = float(latitude_deg)
    except (TypeError, ValueError):
        return 0.0
    if not (math.isfinite(cld_f) and math.isfinite(lat_f)):
        return 0.0
    cld_c = max(0.0, min(1.0, cld_f)) - 0.5
    return cld_c * (abs(lat_f) / CLOUD_LAT_REF_DEG) * float(rad_mult)


def peak_off_noon_feature(peak_local_hour: Any) -> float:
    """Hours the forecast daily Tmax peak deviates beyond the normal afternoon window
    (13:30–15:30 local): ``max(0, |peak_hour - 14.5| - 1.0)`` (p0_ngr_v13).
    Returns ``0.0`` (neutral) when absent or non-finite."""

    if peak_local_hour is None or isinstance(peak_local_hour, bool):
        return 0.0
    try:
        pk = float(peak_local_hour)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(pk):
        return 0.0
    return max(0.0, abs(pk - PEAK_OFF_NOON_CENTER_H) - PEAK_OFF_NOON_DEADZONE_H)


def log_wind_feature(windspeed_10m_max_kmh: Any) -> float:
    """Centered log daily-max 10m wind speed ``ln(1 + max(0, wind_kmh)) - 2.6`` (p0_ngr_v13).
    Returns ``0.0`` (neutral) when absent or non-finite."""

    if windspeed_10m_max_kmh is None or isinstance(windspeed_10m_max_kmh, bool):
        return 0.0
    try:
        w = float(windspeed_10m_max_kmh)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(w):
        return 0.0
    return math.log1p(max(0.0, w)) - LOG_WIND_CENTER


def _prec_ratio_feature(s_e: np.ndarray, Z: np.ndarray, sd_det: np.ndarray | None) -> np.ndarray:
    sd_d = np.maximum(np.exp(Z) - 0.2, 0.05) if sd_det is None else np.asarray(sd_det, float)
    return np.clip(np.log(np.maximum(s_e, 1e-3) / np.maximum(sd_d, 0.25)), -1.5, 1.5)


def centre_terms(
    theta: Sequence[float], *, m: np.ndarray, has: np.ndarray, F: np.ndarray, L: np.ndarray, rad: np.ndarray,
    w_prior: np.ndarray | None = None, rad_prior: np.ndarray | None = None,
    s: np.ndarray | None = None, Z: np.ndarray | None = None,
    sd_det: np.ndarray | None = None, is_f: np.ndarray | None = None,
    cld_lat: np.ndarray | None = None,
    peak_off_noon: np.ndarray | None = None,
    lapse_rad: np.ndarray | None = None,
) -> dict[str, np.ndarray]:
    """The centre's parts: mu = mu_e + constant_c + f_pull + rad_warm + rad_cold + rad_prior + cloud_lat + peak_off_noon + lapse_rad."""

    theta = np.asarray(theta, float)
    nf = len(FAMILIES)
    a, w0, w1, _c0, _c1, _c2, _c3, rw, rc = theta[nf:nf + 9]
    prior = 1.0 if w_prior is None else np.asarray(w_prior, float)
    pi = np.where(has, prior * np.exp(np.clip(theta[:nf], -8.0, 8.0))[None, :], 0.0)
    tot = pi.sum(1)
    mu_e = (pi * m).sum(1) / tot

    a_f = float(theta[nf + 12]) if len(theta) >= nf + 13 else 0.0
    w_prec = float(theta[nf + 15]) if len(theta) >= nf + 16 else 0.0
    is_f_arr = np.zeros_like(mu_e) if is_f is None else np.asarray(is_f, float)
    const_term = a + a_f * is_f_arr

    f_weight = w0 + w1 * L
    if abs(w_prec) > 0.0 and s is not None and (Z is not None or sd_det is not None):
        within = (pi * (s ** 2)).sum(1) / tot
        between = (pi * ((m - mu_e[:, None]) ** 2)).sum(1) / tot
        s_e = np.sqrt(np.maximum(within + between, 1e-6))
        z_use = np.zeros_like(mu_e) if Z is None else Z
        f_weight = np.clip(f_weight + w_prec * _prec_ratio_feature(s_e, z_use, sd_det), 0.02, 0.98)

    rp_term = (
        float(theta[nf + 10]) * np.asarray(rad_prior, float) * rad
        if (len(theta) >= nf + 11 and rad_prior is not None)
        else 0.0 * mu_e
    )
    cld_term = (
        float(theta[MU_CLD_LAT_IDX]) * np.asarray(cld_lat, float)
        if (len(theta) > MU_CLD_LAT_IDX and cld_lat is not None)
        else 0.0 * mu_e
    )
    peak_term = (
        float(theta[MU_PEAK_OFF_NOON_IDX]) * np.asarray(peak_off_noon, float)
        if (len(theta) > MU_PEAK_OFF_NOON_IDX and peak_off_noon is not None)
        else 0.0 * mu_e
    )
    lapse_term = (
        float(np.clip(theta[MU_LAPSE_RAD_IDX], *MU_LAPSE_RAD_BOUNDS)) * np.asarray(lapse_rad, float)
        if (len(theta) > MU_LAPSE_RAD_IDX and lapse_rad is not None)
        else 0.0 * mu_e
    )
    return {"pi": pi, "tot": tot, "mu_e": mu_e, "a": const_term, "f_weight": f_weight,
            "f_pull": f_weight * (F - mu_e), "rad_warm": rw * np.maximum(rad, 0.0),
            "rad_cold": rc * np.minimum(rad, 0.0), "rad_prior": rp_term, "cloud_lat": cld_term,
            "peak_off_noon": peak_term, "lapse_rad": lapse_term}


def _student_t_cdf(z: np.ndarray, df: float) -> np.ndarray:
    out = np.empty_like(z, dtype=float)
    pos = np.isposinf(z)
    neg = np.isneginf(z)
    fin = ~(pos | neg)
    out[pos] = 1.0
    out[neg] = 0.0
    if np.any(fin):
        out[fin] = stdtr(df, z[fin])
    return out


def _student_t_pdf(z: np.ndarray, df: float) -> np.ndarray:
    out = np.zeros_like(z, dtype=float)
    fin = np.isfinite(z)
    if np.any(fin):
        zf = z[fin]
        log_c = gammaln(0.5 * (df + 1.0)) - gammaln(0.5 * df) - 0.5 * math.log(df * math.pi)
        out[fin] = np.exp(log_c - 0.5 * (df + 1.0) * np.log1p((zf * zf) / df))
    return out


def _skewed_t_cdf_and_grads(
    z: np.ndarray, df: float, gamma_1d: np.ndarray, *, want_grad: bool = False,
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray | None]:
    """Fernandez-Steel (1998) unimodal Skewed Student-t CDF + exact dF/dz and dF/d(log_gamma)."""

    g = np.asarray(gamma_1d, float)[:, None]
    g2 = g * g
    inv1g2 = 1.0 / (1.0 + g2)
    w_neg = 2.0 * inv1g2
    w_pos = 2.0 * g2 * inv1g2
    c_pdf = 2.0 * g * inv1g2

    cdf = np.empty_like(z, float)
    pdf = np.zeros_like(z, float) if want_grad else None
    d_lg = np.zeros_like(z, float) if want_grad else None

    pos_inf = np.isposinf(z)
    neg_inf = np.isneginf(z)
    fin = ~(pos_inf | neg_inf)
    cdf[pos_inf] = 1.0
    cdf[neg_inf] = 0.0

    if np.any(fin):
        zf = z[fin]
        gf = np.broadcast_to(g, z.shape)[fin]
        wn = np.broadcast_to(w_neg, z.shape)[fin]
        wp = np.broadcast_to(w_pos, z.shape)[fin]
        cp = np.broadcast_to(c_pdf, z.shape)[fin]

        neg = zf < 0.0
        cf = np.empty_like(zf)
        if np.any(neg):
            zn = zf[neg] * gf[neg]
            cf[neg] = wn[neg] * _student_t_cdf(zn, df)
        pos = ~neg
        if np.any(pos):
            zp = zf[pos] / gf[pos]
            cf[pos] = 1.0 - wp[pos] * (1.0 - _student_t_cdf(zp, df))
        cf = np.clip(cf, 0.0, 1.0)
        cdf[fin] = cf

        if want_grad:
            pf = np.empty_like(zf)
            dlf = np.empty_like(zf)
            if np.any(neg):
                zn = zf[neg] * gf[neg]
                pdf_n = _student_t_pdf(zn, df)
                pf[neg] = cp[neg] * pdf_n
                dlf[neg] = -wp[neg] * cf[neg] + wn[neg] * zn * pdf_n
            if np.any(pos):
                zp = zf[pos] / gf[pos]
                pdf_p = _student_t_pdf(zp, df)
                pf[pos] = cp[pos] * pdf_p
                dlf[pos] = -wn[pos] * (1.0 - cf[pos]) - cp[pos] * zf[pos] * pdf_p
            pdf[fin] = pf
            d_lg[fin] = dlf

    return cdf, pdf, d_lg


def apply_copula_cdf(u: np.ndarray, params: Sequence[float]) -> np.ndarray:
    """Strictly monotone 4-parameter Smooth Gaussian-Copula CDF recalibrator:
        zt(z) = alpha + exp(log_beta)*z + gamma*(z / sqrt(1 + 0.25*z^2)) + delta*log(1 + 0.25*z^2),
    with |log_beta| <= 0.30, |gamma| <= 0.22, |delta| <= 0.22 -> d(zt)/dz >= 0.37 > 0 everywhere.
    """

    p = np.asarray(params, float)
    if len(p) < 4 or np.all(np.abs(p[:4]) < 1e-8):
        return u
    al = float(np.clip(p[0], -0.35, 0.35))
    be = math.exp(float(np.clip(p[1], -0.30, 0.30)))
    ga = float(np.clip(p[2], -0.22, 0.22))
    de = float(np.clip(p[3], -0.22, 0.22))
    out = np.empty_like(u, float)
    pos1 = u >= (1.0 - 1e-12)
    neg0 = u <= 1e-12
    mid = ~(pos1 | neg0)
    out[pos1] = 1.0
    out[neg0] = 0.0
    if np.any(mid):
        z = ndtri(np.clip(u[mid], 1e-12, 1.0 - 1e-12))
        r2 = 1.0 + 0.25 * z * z
        out[mid] = ndtr(al + be * z + ga * (z / np.sqrt(r2)) + de * np.log(r2))
    return out


def _resolve_copula_cell_params(
    copula_calibrator: Mapping[str, Sequence[float]] | None,
    *,
    is_f: bool,
    band: str | None = None,
) -> Sequence[float] | None:
    if not isinstance(copula_calibrator, Mapping) or not copula_calibrator:
        return None
    u_key = "F" if is_f else "C"
    if band and f"{u_key}:{band}" in copula_calibrator:
        return copula_calibrator[f"{u_key}:{band}"]
    return copula_calibrator.get(u_key)


def raw_sd_batch(
    theta: Sequence[float],
    *,
    m: np.ndarray,
    s: np.ndarray,
    F: np.ndarray,
    Z: np.ndarray,
    L: np.ndarray,
    rad: np.ndarray,
    pi: np.ndarray,
    tot: np.ndarray,
    mu_e: np.ndarray,
    fw: np.ndarray,
    is_f: np.ndarray | None = None,
    dedicated_mask: np.ndarray | None = None,
    dedicated_sd_mult: np.ndarray | None = None,
    station_sd_mult: np.ndarray | None = None,
    log_wind: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Exact pre-ortho NGR scale ``sd_0`` and ensemble spread ``s_e`` (shared across train/ledger/serve)."""

    theta_arr = np.asarray(theta, float)
    nf = len(FAMILIES)
    n = len(F)
    c0, c1, c2, c3 = theta_arr[nf + 3:nf + 7]
    is_f_arr = np.zeros(n, float) if is_f is None else np.asarray(is_f, float)
    dmask = np.zeros(n, bool) if dedicated_mask is None else np.asarray(dedicated_mask, bool)

    within = (pi * s ** 2).sum(1) / tot
    between = (pi * (m - mu_e[:, None]) ** 2).sum(1) / tot
    var_e = np.maximum(within + between, 1e-6)
    s_e = np.sqrt(var_e)

    c_f = float(theta_arr[nf + 13]) if len(theta_arr) >= nf + 14 else 0.0
    c_gap_root = float(theta_arr[nf + 14]) if len(theta_arr) >= nf + 15 else 0.0
    c_gap = c_gap_root * c_gap_root
    dfe = F - mu_e
    fwc = np.clip(fw, 0.1, 0.9)
    var_c = var_e + c_gap * fwc * (1.0 - fwc) * (dfe ** 2)
    log_sc = 0.5 * np.log(np.maximum(var_c, 1e-6))

    eta = c0 + c_f * is_f_arr + c1 * L + c2 * log_sc + c3 * Z
    if len(theta_arr) >= nf + 12:
        eta = eta + float(theta_arr[nf + 11]) * np.maximum(-L, 0.0)
    if len(theta_arr) > SD_RAD_IDX:
        sd_rad_w = float(theta_arr[SD_RAD_IDX])
        if abs(sd_rad_w) > 0.0:
            eta = eta + np.where(dmask, 0.0, sd_rad_w * rad)
    if len(theta_arr) > SD_LOG_WIND_IDX and log_wind is not None:
        sd_wind_w = float(theta_arr[SD_LOG_WIND_IDX])
        if abs(sd_wind_w) > 0.0:
            eta = eta + np.where(dmask, 0.0, sd_wind_w * np.asarray(log_wind, float))
    sd = np.exp(np.clip(eta, -3.0, 2.5))
    if dedicated_mask is not None and dedicated_sd_mult is not None and np.any(dmask):
        sd = np.where(dmask, sd * np.asarray(dedicated_sd_mult, float), sd)
    if station_sd_mult is not None:
        sd = np.where(dmask, sd, sd * np.asarray(station_sd_mult, float))
    if len(theta_arr) >= nf + 19:
        sd_fl = float(np.clip(theta_arr[nf + 18], -SD_FLOOR_CAP_C, SD_FLOOR_CAP_C))
        if abs(sd_fl) > 0.0:
            sd = np.where(dmask, sd, np.sqrt(sd ** 2 + sd_fl ** 2))
    return sd, s_e


def predict_batch(
    theta: Sequence[float], *, m: np.ndarray, s: np.ndarray, has: np.ndarray, F: np.ndarray, Z: np.ndarray,
    L: np.ndarray, rad: np.ndarray, tlo: np.ndarray, thi: np.ndarray, mask: np.ndarray,
    w_prior: np.ndarray | None = None, rad_prior: np.ndarray | None = None,
    dedicated_mask: np.ndarray | None = None,
    dedicated_bw: np.ndarray | None = None,
    dedicated_bc: np.ndarray | None = None,
    dedicated_c0: np.ndarray | None = None,
    dedicated_sd_mult: np.ndarray | None = None,
    sd_det: np.ndarray | None = None,
    is_f: np.ndarray | None = None,
    station_sd_mult: np.ndarray | None = None,
    bands: Sequence[str | None] | None = None,
    copula_calibrator: Mapping[str, Sequence[float]] | None = None,
    return_cdfs: bool = False,
    cld_lat: np.ndarray | None = None,
    peak_off_noon: np.ndarray | None = None,
    log_wind: np.ndarray | None = None,
    lapse_rad: np.ndarray | None = None,
    mu_offset_c: np.ndarray | None = None,
    sd_log_mult_extra: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Bucket probabilities (floored), mu and sd for n decisions (arrays n x families / n x buckets)."""

    theta = np.asarray(theta, float)
    nf = len(FAMILIES)
    n = len(F)
    is_f_arr = np.zeros(n, float) if is_f is None else np.asarray(is_f, float)
    dmask = np.zeros(n, bool) if dedicated_mask is None else np.asarray(dedicated_mask, bool)

    t = centre_terms(
        theta, m=m, has=has, F=F, L=L, rad=rad, w_prior=w_prior, rad_prior=rad_prior,
        s=s, Z=Z, sd_det=sd_det, is_f=is_f_arr, cld_lat=cld_lat, peak_off_noon=peak_off_noon,
        lapse_rad=lapse_rad,
    )
    pi, tot, mu_e, fw = t["pi"], t["tot"], t["mu_e"], t["f_weight"]

    rad_total = t["rad_warm"] + t["rad_cold"] + t["rad_prior"] + t["cloud_lat"] + t["peak_off_noon"]
    if (dedicated_mask is not None and dedicated_bw is not None
            and dedicated_bc is not None and dedicated_c0 is not None and np.any(dmask)):
        ded_rad = (
            np.asarray(dedicated_c0, float)
            + np.asarray(dedicated_bw, float) * np.maximum(rad, 0.0)
            + np.asarray(dedicated_bc, float) * np.minimum(rad, 0.0)
        )
        rad_total = np.where(dmask, ded_rad, rad_total)
    mu = mu_e + t["a"] + t["f_pull"] + rad_total + t["lapse_rad"]
    dfe = F - mu_e

    sd, s_e = raw_sd_batch(
        theta,
        m=m,
        s=s,
        F=F,
        Z=Z,
        L=L,
        rad=rad,
        pi=pi,
        tot=tot,
        mu_e=mu_e,
        fw=fw,
        is_f=is_f_arr,
        dedicated_mask=dedicated_mask,
        dedicated_sd_mult=dedicated_sd_mult,
        station_sd_mult=station_sd_mult,
        log_wind=log_wind,
    )
    if mu_offset_c is not None:
        mu = mu + np.where(dmask, 0.0, np.asarray(mu_offset_c, float))
    if sd_log_mult_extra is not None:
        sd = np.where(dmask, sd, sd * np.exp(np.clip(np.asarray(sd_log_mult_extra, float), -0.35, 0.35)))

    lo = np.where(np.isfinite(tlo), (tlo - mu[:, None]) / sd[:, None], -np.inf)
    hi = np.where(np.isfinite(thi), (thi - mu[:, None]) / sd[:, None], np.inf)
    df = theta_df(theta)
    if df is not None:
        l_sk0 = float(np.clip(theta[nf + 16], *LOG_SKEW0_CLIP)) if len(theta) >= nf + 17 else 0.0
        k_asy = float(np.clip(theta[nf + 17], *K_ASYM_CLIP)) if len(theta) >= nf + 18 else 0.0
        if abs(l_sk0) > 1e-9 or abs(k_asy) > 1e-9:
            asy = np.tanh(dfe / np.maximum(s_e, 0.5))
            lg_vec = np.clip(l_sk0 + k_asy * asy, *LOG_GAMMA_CLIP)
            clo, _, _ = _skewed_t_cdf_and_grads(lo, df, np.exp(lg_vec), want_grad=False)
            chi, _, _ = _skewed_t_cdf_and_grads(hi, df, np.exp(lg_vec), want_grad=False)
        else:
            clo = _student_t_cdf(lo, df)
            chi = _student_t_cdf(hi, df)
    else:
        clo = ndtr(lo)
        chi = ndtr(hi)

    clo_raw, chi_raw = clo, chi
    if copula_calibrator:
        clo = clo.copy()
        chi = chi.copy()
        is_f_bool = is_f_arr > 0.5
        if bands is not None:
            groups: dict[tuple[bool, str | None], list[int]] = {}
            for row_i in range(n):
                if not dmask[row_i]:
                    groups.setdefault((bool(is_f_bool[row_i]), bands[row_i]), []).append(row_i)
            for (uf, bd), idxs in groups.items():
                cp = _resolve_copula_cell_params(copula_calibrator, is_f=uf, band=bd)
                if cp is not None:
                    sel = np.asarray(idxs, int)
                    clo[sel] = apply_copula_cdf(clo[sel], cp)
                    chi[sel] = apply_copula_cdf(chi[sel], cp)
        else:
            for uf in (False, True):
                sel = (~dmask) & (is_f_bool == uf)
                if np.any(sel):
                    cp = _resolve_copula_cell_params(copula_calibrator, is_f=uf, band=None)
                    if cp is not None:
                        clo[sel] = apply_copula_cdf(clo[sel], cp)
                        chi[sel] = apply_copula_cdf(chi[sel], cp)

    q = np.where(mask, np.clip(chi - clo, 0.0, None), 0.0)
    q = np.where(mask, np.maximum(q, FLOOR), 0.0)
    q_norm = q / q.sum(1, keepdims=True)
    if return_cdfs:
        return q_norm, mu, sd, clo_raw, chi_raw
    return q_norm, mu, sd


def logscore_and_grad(
    theta: Sequence[float], *, m: np.ndarray, s: np.ndarray, has: np.ndarray, F: np.ndarray, Z: np.ndarray,
    L: np.ndarray, rad: np.ndarray, tlo: np.ndarray, thi: np.ndarray, mask: np.ndarray, win: np.ndarray,
    w_prior: np.ndarray | None = None, rad_prior: np.ndarray | None = None,
    dedicated_mask: np.ndarray | None = None,
    dedicated_bw: np.ndarray | None = None,
    dedicated_bc: np.ndarray | None = None,
    dedicated_c0: np.ndarray | None = None,
    dedicated_sd_mult: np.ndarray | None = None,
    sd_det: np.ndarray | None = None,
    is_f: np.ndarray | None = None,
    station_sd_mult: np.ndarray | None = None,
    reg_l2: float | Sequence[float] = REG_L2, base_x0: np.ndarray | None = None,
    cld_lat: np.ndarray | None = None,
    peak_off_noon: np.ndarray | None = None,
    log_wind: np.ndarray | None = None,
    lapse_rad: np.ndarray | None = None,
) -> tuple[float, np.ndarray]:
    """Mean LogScore (+ optional L2 penalty) and exact analytic gradient for L-BFGS-B."""

    theta = np.asarray(theta, float)
    nf = len(FAMILIES)
    n = len(win)
    idx = np.arange(n)
    beta = theta[:nf]
    beta_c = np.clip(beta, -8.0, 8.0)
    a, w0, w1, c0, c1, c2, c3, rw, rc = theta[nf:nf + 9]

    has_f_unit = len(theta) >= nf + 14
    has_gap = len(theta) >= nf + 15
    has_prec = len(theta) >= nf + 16
    has_skew = len(theta) >= nf + 18
    has_floor = len(theta) >= nf + 19
    has_cld_lat = len(theta) > MU_CLD_LAT_IDX
    has_sd_rad = len(theta) > SD_RAD_IDX
    has_peak_off = len(theta) > MU_PEAK_OFF_NOON_IDX
    has_sd_wind = len(theta) > SD_LOG_WIND_IDX
    has_lapse = len(theta) > MU_LAPSE_RAD_IDX and lapse_rad is not None

    a_f = float(theta[nf + 12]) if has_f_unit else 0.0
    c_f = float(theta[nf + 13]) if has_f_unit else 0.0
    c_gap_root = float(theta[nf + 14]) if has_gap else 0.0
    c_gap = c_gap_root * c_gap_root
    w_prec = float(theta[nf + 15]) if has_prec else 0.0
    l_sk0_raw = float(theta[nf + 16]) if has_skew else 0.0
    k_asy_raw = float(theta[nf + 17]) if has_skew else 0.0
    l_sk0 = float(np.clip(l_sk0_raw, *LOG_SKEW0_CLIP))
    k_asy = float(np.clip(k_asy_raw, *K_ASYM_CLIP))
    sd_fl_raw = float(theta[nf + 18]) if has_floor else 0.0
    sd_fl = float(np.clip(sd_fl_raw, -SD_FLOOR_CAP_C, SD_FLOOR_CAP_C))
    mu_cld_lat_w = float(theta[MU_CLD_LAT_IDX]) if has_cld_lat else 0.0
    sd_rad_w = float(theta[SD_RAD_IDX]) if has_sd_rad else 0.0
    mu_peak_off_w = float(theta[MU_PEAK_OFF_NOON_IDX]) if has_peak_off else 0.0
    sd_wind_w = float(theta[SD_LOG_WIND_IDX]) if has_sd_wind else 0.0
    beta_lap = float(np.clip(theta[MU_LAPSE_RAD_IDX], *MU_LAPSE_RAD_BOUNDS)) if has_lapse else 0.0

    is_f_arr = np.zeros(n, float) if is_f is None else np.asarray(is_f, float)
    dmask = np.zeros(n, bool) if dedicated_mask is None else np.asarray(dedicated_mask, bool)
    cld_lat_arr = None if cld_lat is None else np.asarray(cld_lat, float)
    peak_off_arr = None if peak_off_noon is None else np.asarray(peak_off_noon, float)
    log_wind_arr = None if log_wind is None else np.asarray(log_wind, float)
    lapse_arr = None if lapse_rad is None else np.asarray(lapse_rad, float)

    prior = 1.0 if w_prior is None else np.asarray(w_prior, float)
    pi = np.where(has, prior * np.exp(beta_c)[None, :], 0.0)
    tot = pi.sum(1)
    p_norm = pi / tot[:, None]
    mu_e = (p_norm * m).sum(1)
    e2 = (p_norm * (s * s + m * m)).sum(1)
    var_e = np.maximum(e2 - mu_e * mu_e, 1e-6)
    s_e = np.sqrt(var_e)

    sd_d = np.maximum(np.exp(Z) - 0.2, 0.05) if sd_det is None else np.asarray(sd_det, float)
    raw_log_prec = np.log(s_e / np.maximum(sd_d, 0.25))
    prec_r = np.clip(raw_log_prec, -1.5, 1.5) if has_prec else np.zeros(n)
    fw_raw = w0 + w1 * L + (w_prec * prec_r if has_prec else 0.0)
    use_fw_clip = has_prec and abs(w_prec) > 0.0
    fw = np.clip(fw_raw, 0.02, 0.98) if use_fw_clip else fw_raw

    rad_p = np.maximum(rad, 0.0)
    rad_n = np.minimum(rad, 0.0)
    rp_arr = None if rad_prior is None else np.asarray(rad_prior, float)
    rad_term = rw * rad_p + rc * rad_n
    if len(theta) >= nf + 11 and rp_arr is not None:
        rad_term = rad_term + float(theta[nf + 10]) * rp_arr * rad
    if has_cld_lat and cld_lat_arr is not None:
        rad_term = rad_term + mu_cld_lat_w * cld_lat_arr
    if has_peak_off and peak_off_arr is not None:
        rad_term = rad_term + mu_peak_off_w * peak_off_arr
    if (dedicated_mask is not None and dedicated_bw is not None
            and dedicated_bc is not None and dedicated_c0 is not None and np.any(dmask)):
        ded_rad = (
            np.asarray(dedicated_c0, float)
            + np.asarray(dedicated_bw, float) * rad_p
            + np.asarray(dedicated_bc, float) * rad_n
        )
        rad_term = np.where(dmask, ded_rad, rad_term)

    dfe = F - mu_e
    mu = mu_e + a + a_f * is_f_arr + fw * dfe + rad_term
    if has_lapse and lapse_arr is not None:
        mu = mu + beta_lap * lapse_arr

    fwc = np.clip(fw, 0.1, 0.9)
    var_c = var_e + c_gap * fwc * (1.0 - fwc) * (dfe ** 2)
    log_sc = 0.5 * np.log(np.maximum(var_c, 1e-6))

    neg_L = np.maximum(-L, 0.0)
    eta = c0 + c_f * is_f_arr + c1 * L + c2 * log_sc + c3 * Z
    if len(theta) >= nf + 12:
        eta = eta + float(theta[nf + 11]) * neg_L
    if has_sd_rad and abs(sd_rad_w) > 0.0:
        eta = eta + np.where(dmask, 0.0, sd_rad_w * rad)
    if has_sd_wind and log_wind_arr is not None and abs(sd_wind_w) > 0.0:
        eta = eta + np.where(dmask, 0.0, sd_wind_w * log_wind_arr)
    eta_c = np.clip(eta, -3.0, 2.5)
    sd_r = np.exp(eta_c)
    mult = np.ones(n, float)
    if dedicated_mask is not None and dedicated_sd_mult is not None and np.any(dmask):
        mult = np.where(dmask, np.asarray(dedicated_sd_mult, float), mult)
    if station_sd_mult is not None:
        mult = np.where(dmask, mult, mult * np.asarray(station_sd_mult, float))
    sd_m = sd_r * mult
    sd = np.where(dmask, sd_m, np.sqrt(sd_m * sd_m + sd_fl * sd_fl)) if (has_floor and abs(sd_fl) > 0.0) else sd_m

    fin_lo = np.isfinite(tlo)
    fin_hi = np.isfinite(thi)
    lo = np.where(fin_lo, (tlo - mu[:, None]) / sd[:, None], -np.inf)
    hi = np.where(fin_hi, (thi - mu[:, None]) / sd[:, None], np.inf)

    df = theta_df(theta)
    asy_feat = np.tanh(dfe / np.maximum(s_e, 0.5)) if has_skew else np.zeros(n)
    lg_unclipped = l_sk0 + k_asy * asy_feat
    lg_vec = np.clip(lg_unclipped, *LOG_GAMMA_CLIP) if has_skew else np.zeros(n)
    gam = np.exp(lg_vec)

    if df is not None:
        if has_skew:
            clo, pdf_lo, dlg_lo = _skewed_t_cdf_and_grads(lo, df, gam, want_grad=True)
            chi, pdf_hi, dlg_hi = _skewed_t_cdf_and_grads(hi, df, gam, want_grad=True)
            raw = np.where(mask, np.clip(chi - clo, 0.0, None), 0.0)
        else:
            raw = np.where(mask, np.clip(_student_t_cdf(hi, df) - _student_t_cdf(lo, df), 0.0, None), 0.0)
            pdf_hi = _student_t_pdf(hi, df)
            pdf_lo = _student_t_pdf(lo, df)
            dlg_lo = dlg_hi = None
    else:
        raw = np.where(mask, np.clip(ndtr(hi) - ndtr(lo), 0.0, None), 0.0)
        inv_sqrt2pi = 1.0 / math.sqrt(2.0 * math.pi)
        pdf_hi = np.where(fin_hi, inv_sqrt2pi * np.exp(-0.5 * np.where(fin_hi, hi, 0.0) ** 2), 0.0)
        pdf_lo = np.where(fin_lo, inv_sqrt2pi * np.exp(-0.5 * np.where(fin_lo, lo, 0.0) ** 2), 0.0)
        dlg_lo = dlg_hi = None

    floored = np.where(mask, np.maximum(raw, FLOOR), 0.0)
    row_sum = floored.sum(1)
    q_win = floored[idx, win] / row_sum
    loss = float(-np.log(q_win).mean())

    g_fl = np.where(mask, (1.0 / n) / row_sum[:, None], 0.0)
    g_fl[idx, win] -= (1.0 / n) / floored[idx, win]
    g_raw = np.where(mask & (raw > FLOOR), g_fl, 0.0)

    hi_f = np.where(fin_hi, hi, 0.0)
    lo_f = np.where(fin_lo, lo, 0.0)
    g_mu = (g_raw * (pdf_lo - pdf_hi)).sum(1) / sd
    g_sd = (g_raw * (lo_f * pdf_lo - hi_f * pdf_hi)).sum(1) / sd
    eta_active = (eta > -3.0) & (eta < 2.5)
    g_eta = np.where(eta_active, g_sd * ((sd_m * sd_m) / sd), 0.0)

    grad = np.zeros_like(theta)
    in_fw = ((fw_raw > 0.02) & (fw_raw < 0.98)) if use_fw_clip else np.ones(n, bool)
    fw_g = np.where(in_fw, g_mu, 0.0)
    in_fwc = in_fw & (fw > 0.1) & (fw < 0.9)

    g_vc = g_eta * (0.5 * c2 / np.maximum(var_c, 1e-6))
    # Total derivative wrt fw (through mu = mu_e + fw*dfe AND through var_c = var_e + c_gap*fwc*(1-fwc)*dfe^2)
    g_fw_total = fw_g * dfe + np.where(in_fwc, g_vc * c_gap * (1.0 - 2.0 * fwc) * (dfe ** 2), 0.0)

    g_mu_e = g_mu * (1.0 - fw) - 2.0 * g_vc * c_gap * fwc * (1.0 - fwc) * dfe
    g_var_e = g_vc.copy()
    if has_prec and abs(w_prec) > 0.0:
        in_pr = (raw_log_prec > -1.5) & (raw_log_prec < 1.5)
        g_var_e += np.where(in_pr, g_fw_total * w_prec * (0.5 / var_e), 0.0)

    if df is not None and has_skew and dlg_hi is not None and dlg_lo is not None:
        sk_act = (lg_unclipped > LOG_GAMMA_CLIP[0]) & (lg_unclipped < LOG_GAMMA_CLIP[1])
        g_lg = np.where(sk_act, (g_raw * (dlg_hi - dlg_lo)).sum(1), 0.0)
        if LOG_SKEW0_CLIP[0] < l_sk0_raw < LOG_SKEW0_CLIP[1]:
            grad[nf + 16] = float(g_lg.sum())
        if K_ASYM_CLIP[0] < k_asy_raw < K_ASYM_CLIP[1]:
            grad[nf + 17] = float((g_lg * asy_feat).sum())
        if abs(k_asy) > 0.0:
            se_c = np.maximum(s_e, 0.5)
            dtanh = (1.0 - asy_feat * asy_feat) * k_asy * g_lg
            g_mu_e -= dtanh / se_c
            g_var_e -= np.where(s_e > 0.5, dtanh * (dfe / (se_c * se_c)) * (0.5 / s_e), 0.0)

    u = g_mu_e[:, None] * m + g_var_e[:, None] * (s * s + m * m - 2.0 * mu_e[:, None] * m)
    u_bar = (p_norm * u).sum(1, keepdims=True)
    g_beta = (p_norm * (u - u_bar)).sum(0)
    grad[:nf] = np.where((beta > -8.0) & (beta < 8.0), g_beta, 0.0)

    not_ded = ~dmask
    grad[nf + 0] = g_mu.sum()
    grad[nf + 1] = g_fw_total.sum()
    grad[nf + 2] = (g_fw_total * L).sum()
    grad[nf + 3] = g_eta.sum()
    grad[nf + 4] = (g_eta * L).sum()
    grad[nf + 5] = (g_eta * log_sc).sum()
    grad[nf + 6] = (g_eta * Z).sum()
    grad[nf + 7] = (g_mu * np.where(not_ded, rad_p, 0.0)).sum()
    grad[nf + 8] = (g_mu * np.where(not_ded, rad_n, 0.0)).sum()

    if df is not None:
        log_df_val = float(theta[nf + 9])
        if LOG_DF_CLIP[0] < log_df_val < LOG_DF_CLIP[1]:
            eps = 1e-4
            df_p = DF_MIN + math.exp(min(log_df_val + eps, LOG_DF_CLIP[1]))
            if has_skew:
                clo_p, _, _ = _skewed_t_cdf_and_grads(lo, df_p, gam, want_grad=False)
                chi_p, _, _ = _skewed_t_cdf_and_grads(hi, df_p, gam, want_grad=False)
                raw_p = np.where(mask, np.clip(chi_p - clo_p, 0.0, None), 0.0)
            else:
                raw_p = np.where(mask, np.clip(_student_t_cdf(hi, df_p) - _student_t_cdf(lo, df_p), 0.0, None), 0.0)
            fl_p = np.where(mask, np.maximum(raw_p, FLOOR), 0.0)
            loss_p = float(-np.log(fl_p[idx, win] / fl_p.sum(1)).mean())
            grad[nf + 9] = (loss_p - loss) / eps

    if len(theta) >= nf + 11 and rp_arr is not None:
        grad[nf + 10] = (g_mu * np.where(not_ded, rp_arr * rad, 0.0)).sum()
    if len(theta) >= nf + 12:
        grad[nf + 11] = (g_eta * neg_L).sum()
    if has_f_unit:
        grad[nf + 12] = (g_mu * is_f_arr).sum()
        grad[nf + 13] = (g_eta * is_f_arr).sum()
    if has_gap:
        grad[nf + 14] = float((2.0 * c_gap_root * g_vc * fwc * (1.0 - fwc) * (dfe ** 2)).sum())
    if has_prec:
        grad[nf + 15] = float((g_fw_total * prec_r).sum())
    if has_floor and (-SD_FLOOR_CAP_C < sd_fl_raw < SD_FLOOR_CAP_C):
        grad[nf + 18] = float((np.where(not_ded, g_sd * (sd_fl / sd), 0.0)).sum())
    if has_cld_lat and cld_lat_arr is not None:
        grad[MU_CLD_LAT_IDX] = float((g_mu * np.where(not_ded, cld_lat_arr, 0.0)).sum())
    if has_sd_rad:
        grad[SD_RAD_IDX] = float((g_eta * np.where(not_ded, rad, 0.0)).sum())
    if has_peak_off and peak_off_arr is not None:
        grad[MU_PEAK_OFF_NOON_IDX] = float((g_mu * np.where(not_ded, peak_off_arr, 0.0)).sum())
    if has_sd_wind and log_wind_arr is not None:
        grad[SD_LOG_WIND_IDX] = float((g_eta * np.where(not_ded, log_wind_arr, 0.0)).sum())
    if has_lapse and lapse_arr is not None:
        grad[MU_LAPSE_RAD_IDX] = float((g_mu * lapse_arr).sum())

    reg_arr = np.asarray(reg_l2, float)
    if np.any(reg_arr > 0.0):
        ref = initial_theta() if base_x0 is None else np.asarray(base_x0, float)
        if len(ref) != len(theta):
            tmp = np.zeros_like(theta)
            m_len = min(len(ref), len(theta))
            tmp[:m_len] = ref[:m_len]
            ref = tmp
        diff = theta - ref
        if reg_arr.ndim == 0:
            rv = float(reg_arr)
            loss += rv * float(np.dot(diff, diff))
            grad += 2.0 * rv * diff
        else:
            loss += float(np.dot(reg_arr, diff * diff))
            grad += 2.0 * reg_arr * diff

    return loss, grad


def initial_theta() -> np.ndarray:
    theta = np.zeros(N_THETA)
    theta[len(FAMILIES) + 5] = 1.0  # c2: sd follows the ensemble spread
    theta[len(FAMILIES) + 9] = 2.0  # log_df: df ~ 9.9
    return theta


# ---------------------------------------------------------------------------
# The artifact and serving (Zero-fallback fail-closed: decoupled from retired old chain).


def soft_cap_llshift_c(
    raw_shift_c: float,
    *,
    cap_c: float = HALF_BUCKET_LLSHIFT_SOFT_CAP_C,
) -> float:
    """Smooth half-bucket soft-cap ``cap * tanh(shift / cap)`` on single-system ``logloss_shift_c``."""

    val = float(raw_shift_c)
    cap = float(cap_c)
    if not math.isfinite(val):
        return 0.0
    if not math.isfinite(cap) or cap <= 0.0:
        return val
    return cap * math.tanh(val / cap)


def local_day_start_utc(event_date: str | date, tz_name: str) -> datetime | None:
    """UTC instant corresponding to local 00:00 of ``event_date`` in ``tz_name``."""

    if not tz_name:
        return None
    try:
        d_obj = event_date if isinstance(event_date, date) and not isinstance(event_date, datetime) else date.fromisoformat(str(event_date)[:10])
        zone = ZoneInfo(str(tz_name))
        return datetime(d_obj.year, d_obj.month, d_obj.day, 0, 0, 0, tzinfo=zone).astimezone(timezone.utc)
    except Exception:  # noqa: BLE001
        return None


def is_full_day_ensemble_run(
    native_run_init_utc: str | datetime | None,
    event_date: str | date,
    tz_name: str,
) -> bool:
    """True iff ``native_run_init_utc <= local 00:00`` (full-day ensemble contract, zero post-midnight truncation)."""

    if native_run_init_utc is None:
        return False
    day_start = local_day_start_utc(event_date, tz_name)
    if day_start is None:
        return False
    if isinstance(native_run_init_utc, datetime):
        init_dt = native_run_init_utc
    else:
        raw = str(native_run_init_utc).strip()
        if not raw:
            return False
        try:
            init_dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return False
    if init_dt.tzinfo is None or init_dt.utcoffset() is None:
        return False
    return init_dt.astimezone(timezone.utc) <= day_start


def resolve_active_fit_artifact_path(
    path: Path | str | None = None,
    *,
    pointer_path: Path | None = None,
) -> Path:
    """Resolve active P0 NGR fit artifact path with atomic pointer support and 30s rollback.

    Precedence:
      1. Explicit ``path`` argument.
      2. Env ``PM_P0_NGR_FIT_PATH`` (or legacy ``PM_P0_NGR_FIT``).
      3. Pointer JSON ``p0_ngr_active_pointer.json["artifact_path"]`` (when present & target exists).
      4. Legacy ``FIT_ARTIFACT_PATH`` (``data/runtime/bayes_basket_target_nwp/p0_ngr_fit.json``).
    """

    if path is not None:
        return Path(path)
    env_override = (os.environ.get("PM_P0_NGR_FIT_PATH") or os.environ.get("PM_P0_NGR_FIT") or "").strip()
    if env_override:
        return Path(env_override)
    # Respect tests that monkeypatch ``p0_ngr.FIT_ARTIFACT_PATH`` directly unless an explicit
    # ``pointer_path`` was supplied.
    if pointer_path is not None or FIT_ARTIFACT_PATH == _DEFAULT_FIT_ARTIFACT_PATH:
        ptr = Path(pointer_path or ACTIVE_POINTER_PATH)
        if ptr.is_file():
            try:
                meta = json.loads(ptr.read_text(encoding="utf-8"))
                if isinstance(meta, Mapping):
                    art = str(meta.get("artifact_path") or "").strip()
                    if art:
                        art_path = Path(art)
                        if art_path.is_file():
                            return art_path
            except (OSError, ValueError):
                pass
    return Path(FIT_ARTIFACT_PATH)


def _validate_fit_artifact_common(
    payload: Mapping[str, Any],
    *,
    expected_schema: str,
    expected_rule: str,
) -> bool:
    if payload.get("schema") != expected_schema:
        return False
    raw_th = payload.get("theta")
    fams = fit_families(payload)
    expected_len = len(fams) + (N_THETA - len(FAMILIES))
    if not isinstance(raw_th, list) or len(raw_th) not in (expected_len, len(fams) + 23):
        return False
    if "theta_dim" in payload and int(payload.get("theta_dim", -1)) != len(raw_th):
        return False
    names = payload.get("theta_names")
    require_names = payload.get("schema_version") == expected_rule
    if require_names and not isinstance(names, list):
        return False
    if names is not None:
        if not isinstance(names, list):
            return False
        expected_names = THETA_NAMES if fams == FAMILIES else tuple(f"beta_{f}" for f in fams) + THETA_NAMES[len(FAMILIES):]
        if tuple(names) != expected_names[: len(raw_th)]:
            return False
    named = payload.get("theta_named")
    if isinstance(named, Mapping):
        expected_names = THETA_NAMES if fams == FAMILIES else tuple(f"beta_{f}" for f in fams) + THETA_NAMES[len(FAMILIES):]
        exp_slice = expected_names[: len(raw_th)]
        if set(named.keys()) != set(exp_slice):
            return False
        for idx_t, nm in enumerate(exp_slice):
            try:
                v_arr = float(raw_th[idx_t])
                v_map = float(named[nm])
            except (TypeError, ValueError):
                return False
            if not (math.isfinite(v_arr) and math.isfinite(v_map)) or abs(v_arr - v_map) > 1e-6:
                return False
    try:
        vals = [float(x) for x in raw_th]
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(x) for x in vals):
        return False
    if len(vals) == expected_len:
        beta_lap = vals[-1]
        if not (MU_LAPSE_RAD_BOUNDS[0] - 1e-9 <= beta_lap <= MU_LAPSE_RAD_BOUNDS[1] + 1e-9):
            return False
    return True


def validate_v15_fit_artifact(payload: Mapping[str, Any]) -> bool:
    """Fail-closed structural guard for ``bayes_basket_target_p0_ngr_fit_v15`` artifacts."""

    return _validate_fit_artifact_common(
        payload,
        expected_schema=FIT_SCHEMA,
        expected_rule=RULE_VERSION,
    )


def validate_v16_fit_artifact(payload: Mapping[str, Any]) -> bool:
    """Fail-closed structural guard for ``bayes_basket_target_p0_ngr_fit_v16`` artifacts."""

    if not _validate_fit_artifact_common(
        payload,
        expected_schema=FIT_SCHEMA_V16,
        expected_rule=RULE_VERSION_V16,
    ):
        return False
    cap = payload.get("half_bucket_llshift_soft_cap_c")
    if cap is not None:
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not (0.0 < float(cap) <= 1.0):
            return False
    guard = payload.get("full_day_ensemble_guard")
    if guard is not None and not isinstance(guard, bool):
        return False
    return True


def validate_v17_fit_artifact(payload: Mapping[str, Any]) -> bool:
    """Fail-closed structural guard for ``bayes_basket_target_p0_ngr_fit_v17`` artifacts."""

    if not _validate_fit_artifact_common(
        payload,
        expected_schema=FIT_SCHEMA_V17,
        expected_rule=RULE_VERSION_V17,
    ):
        return False
    cap = payload.get("half_bucket_llshift_soft_cap_c")
    if cap is not None:
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not (0.0 < float(cap) <= 1.0):
            return False
    guard = payload.get("full_day_ensemble_guard")
    if guard is not None and not isinstance(guard, bool):
        return False
    v17_meta = payload.get("v17_analog_shift")
    if v17_meta is not None and not isinstance(v17_meta, Mapping):
        return False
    return True


_ANALOG_LEDGER_CACHE: dict[str, tuple[int, dict[str, Any]]] = {}


def load_v17_analog_ledger(path: Path | str | None = None) -> dict[str, Any] | None:
    """Load & SHA-256 verify daily P0 v17.4 analog ledger (cached on ``(path, mtime_ns)``, fail-closed ``None``)."""
    from . import p0_analog_shift as _pas  # noqa: PLC0415

    target = Path(path) if path else ANALOG_LEDGER_PATH_V17
    try:
        stamp = target.stat().st_mtime_ns
    except OSError:
        return None
    ck = str(target)
    cached = _ANALOG_LEDGER_CACHE.get(ck)
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not _pas.verify_analog_ledger_artifact(payload):
        return None
    _ANALOG_LEDGER_CACHE.clear()
    _ANALOG_LEDGER_CACHE[ck] = (stamp, payload)
    return payload


def load_fit_artifact(
    path: Path | None = None,
    *,
    pointer_path: Path | None = None,
) -> dict[str, Any] | None:
    """The daily fit, resolved via active pointer and cached on ``(resolved_path, mtime_ns)``."""

    target = resolve_active_fit_artifact_path(path, pointer_path=pointer_path)
    try:
        stamp = target.stat().st_mtime_ns
    except OSError:
        return None
    cache_key = str(target)
    cached = _FIT_CACHE.get(cache_key)
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("schema") not in SUPPORTED_FIT_SCHEMAS:
        return None
    schema = payload.get("schema")
    if schema == FIT_SCHEMA and not validate_v15_fit_artifact(payload):
        return None
    if schema == FIT_SCHEMA_V16 and not validate_v16_fit_artifact(payload):
        return None
    if schema == FIT_SCHEMA_V17 and not validate_v17_fit_artifact(payload):
        return None
    _FIT_CACHE.clear()
    _FIT_CACHE[cache_key] = (stamp, payload)
    return payload


MIDNIGHT_PEAK_HOUR_CUTOFF = 6.0
MIDNIGHT_PEAK_RAD_MULT = 0.5


def pure_ensemble_pool_vector(
    ordered: Sequence[str],
    system_probabilities: Mapping[str, Mapping[str, float]],
    system_weights: Mapping[str, Any] | None = None,
) -> dict[str, float]:
    """Pure Layer-1 weighted single-system ensemble pool (floored & normalised; reference only, never served as fallback)."""

    valid_sys = [
        sys_id for sys_id, vec in (system_probabilities or {}).items()
        if isinstance(vec, Mapping) and set(ordered) <= set(vec)
    ]
    if not valid_sys:
        u = 1.0 / max(len(ordered), 1)
        return {str(k): u for k in ordered}
    raw_w = {
        s: max(float((system_weights or {}).get(s, 1.0) or 0.0), 0.0)
        for s in valid_sys
    }
    w_tot = sum(raw_w.values())
    if w_tot <= 1e-12:
        raw_w = {s: 1.0 for s in valid_sys}
        w_tot = float(len(valid_sys))
    raw_pool = {
        str(k): sum((raw_w[s] / w_tot) * float(system_probabilities[s][k]) for s in valid_sys)
        for k in ordered
    }
    floored, _ = floor_probabilities(raw_pool)
    return floored


def assert_no_future_fit_leak(
    fit: Mapping[str, Any] | None,
    *,
    event_date: str | None,
    decision_at_utc: str | None,
    ledger: Mapping[str, Any] | None = None,
    b_cal_override_provided: bool = False,
) -> None:
    """Hard fail-closed anti-time-travel guard for historical replay/backtest/eval of P0 NGR.

    Raises ``ContractError('FAIL_CLOSED_FUTURE_FIT_LEAK:...')`` immediately whenever:
      1) ``event_date`` or ``decision_at_utc`` is missing in strict replay mode;
      2) ``fit['window'][1] >= event_date`` (fit training window overlaps or post-dates ``event_date``);
      3) ``fit['fitted_at_utc'] > decision_at_utc`` (fit artifact created after ``decision_at_utc``);
      4) ``ledger['ref_day'] > event_date`` without an explicit ``< event_date`` ``b_cal`` override.
    """
    from . import p0_analog_shift as _pas  # noqa: PLC0415

    if not isinstance(fit, Mapping):
        raise ContractError("FAIL_CLOSED_NO_P0:p0_ngr_NO_FIT")
    ev_day = str(event_date or "").strip()
    dec_u = str(decision_at_utc or "").strip()
    if not ev_day or not dec_u:
        raise ContractError("FAIL_CLOSED_FUTURE_FIT_LEAK:missing_event_date_or_decision_at_utc_in_strict_mode")

    win = fit.get("window")
    if isinstance(win, (list, tuple)) and len(win) >= 2 and win[1]:
        win_end = str(win[1]).strip()
        if win_end >= ev_day:
            raise ContractError(
                f"FAIL_CLOSED_FUTURE_FIT_LEAK:fit_window_end={win_end}>=event_date={ev_day}"
            )
    fitted_u = str(fit.get("fitted_at_utc") or "").strip()
    if fitted_u:
        try:
            fit_ts = _pas.parse_iso_utc_ts(fitted_u)
            dec_ts = _pas.parse_iso_utc_ts(dec_u)
        except Exception as exc:  # noqa: BLE001
            raise ContractError(f"FAIL_CLOSED_FUTURE_FIT_LEAK:invalid_timestamp:{exc}") from exc
        if fit_ts > dec_ts + 1e-6:
            raise ContractError(
                f"FAIL_CLOSED_FUTURE_FIT_LEAK:fitted_at_utc={fitted_u}>decision_at_utc={dec_u}"
            )
    if isinstance(ledger, Mapping):
        led_ref = str(ledger.get("ref_day") or "").strip()
        if led_ref and led_ref > ev_day and not b_cal_override_provided:
            raise ContractError(
                f"FAIL_CLOSED_FUTURE_FIT_LEAK:ledger_ref_day={led_ref}>event_date={ev_day}_without_causal_bcal"
            )


REPLAY_STRICT_MODES: frozenset[str] = frozenset({"replay", "replay_strict", "eval", "backtest"})


def serve(
    *,
    ordered: Sequence[str],
    intervals: Mapping[str, Sequence[float | None]],
    system_probabilities: Mapping[str, Mapping[str, float]],
    family_by_system: Mapping[str, str],
    deterministic: Mapping[str, Any],
    hours_to_settlement: float | None,
    radiation_standardised: Any,
    fit: Mapping[str, Any] | None,
    station_id: str | None = None,
    system_weights: Mapping[str, Any] | None = None,
    terrain_table: Mapping[str, Any] | None = None,
    mode: str | None = None,
    inversion_fog_readonly: Mapping[str, Any] | None = None,
    model_peak_local_hour: float | None = None,
    cloudcover_mean_pct: Any = None,
    latitude_deg: Any = None,
    windspeed_10m_max_kmh: Any = None,
    icon_eps_cycle: str | None = None,
    run_init_utc_by_system: Mapping[str, Any] | None = None,
    event_date: str | None = None,
    settlement_timezone: str | None = None,
    full_day_replaced_systems: Mapping[str, Any] | None = None,
    decision_at_utc: str | None = None,
    s3b_bias_by_system: Mapping[str, float] | None = None,
    v17_analog_ledger: Mapping[str, Any] | None = None,
    v17_dtr_fc_c: float | None = None,
    v17_airmass_obs: Mapping[str, Any] | None = None,
    v17_prev_day_mu0_c: float | None = None,
    v17_prev_day_fc_tmax_c: float | None = None,
    v17_b_cal_by_model: Mapping[str, float] | None = None,
    strict_as_of: bool = False,
    ssot_conn: Any = None,
    ssot_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
    regional_db_path: Path | str | None = None,
) -> tuple[dict[str, float], dict[str, Any]]:
    """The vector P0 serves and its receipt.

    Decoupled from the retired old chain (user ruling 2026-12-09 「不要退至旧链！宁愿停摆，
    也不要黑箱退化！解耦旧链」): missing inputs, non-serve mode, or a non-passing walk-forward
    gate fail closed via ``ContractError('FAIL_CLOSED_NO_P0:p0_ngr_<reason>')``.
    When ``strict_as_of=True`` or ``mode in {'replay', 'replay_strict', 'eval', 'backtest'}``,
    enforces ``assert_no_future_fit_leak`` on line 1 to physically block future-fit time travel.
    """

    mode = MODE if mode is None else mode
    mode_norm = str(mode).strip().lower()
    enforce_strict_as_of = bool(strict_as_of) or (mode_norm in REPLAY_STRICT_MODES)
    if mode != "serve" and mode_norm not in REPLAY_STRICT_MODES:
        raise ContractError("FAIL_CLOSED_NO_P0:p0_ngr_MODE_SHADOW")
    if fit is None or not fit.get("theta"):
        raise ContractError("FAIL_CLOSED_NO_P0:p0_ngr_NO_FIT")
    if enforce_strict_as_of:
        assert_no_future_fit_leak(
            fit,
            event_date=event_date,
            decision_at_utc=decision_at_utc,
            ledger=v17_analog_ledger,
            b_cal_override_provided=(v17_b_cal_by_model is not None),
        )
    verdict = ((fit.get("walk_forward") or {}).get("verdict"))
    if verdict != "PASS":
        raise ContractError("FAIL_CLOSED_NO_P0:p0_ngr_GATE_NOT_PASSED")
    if hours_to_settlement is None:
        raise ContractError("FAIL_CLOSED_NO_P0:p0_ngr_NO_HOURS_TO_SETTLEMENT")

    is_v17 = bool(fit.get("schema") == FIT_SCHEMA_V17)
    is_v16 = bool(is_v17 or fit.get("schema") == FIT_SCHEMA_V16 or fit.get("full_day_ensemble_guard"))
    effective_sys_probs: Mapping[str, Mapping[str, float]] = system_probabilities
    post_midnight_filtered_systems: list[str] = []
    if is_v16 and run_init_utc_by_system and event_date and settlement_timezone:
        filtered_probs: dict[str, Mapping[str, float]] = {}
        for sys_id, vec in system_probabilities.items():
            init_raw = run_init_utc_by_system.get(sys_id)
            if init_raw is not None and str(init_raw).strip() and not is_full_day_ensemble_run(
                init_raw, event_date, settlement_timezone,
            ):
                post_midnight_filtered_systems.append(str(sys_id))
                continue
            filtered_probs[sys_id] = vec
        effective_sys_probs = filtered_probs

    det_systems = dict((deterministic or {}).get("systems") or {})
    geom = geometry(ordered, intervals)
    moments = family_moments(effective_sys_probs, family_by_system, ordered, geom)
    if not moments:
        raise ContractError("FAIL_CLOSED_NO_P0:p0_ngr_NO_SEATED_FAMILY")

    # A fit written before a family existed serves in the current layout with
    # that family unseated (bit-for-bit its own behaviour).
    fitted_families = fit_families(fit)
    theta = theta_in_current_layout(fit["theta"], fitted_families)
    st_u = str(station_id).upper() if station_id else ""
    sw_eff: Mapping[str, Any] | None = system_weights
    fb_eff: Mapping[str, str] = family_by_system
    wn3_seated = False
    wn3_sys = det_systems.get(WN3_PRODUCT) or {}
    wn3_raw = wn3_sys.get("day_max_c")
    wn3_sig = wn3_sys.get("sigma_c")
    if (
        WN3_FAMILY in fitted_families
        and WN3_FAMILY not in moments
        and isinstance(wn3_raw, (int, float)) and not isinstance(wn3_raw, bool)
        and isinstance(wn3_sig, (int, float)) and not isinstance(wn3_sig, bool)
        and math.isfinite(float(wn3_raw)) and math.isfinite(float(wn3_sig))
    ):
        sb_wn3 = (fit.get("station_bias") or {}).get(WN3_PRODUCT) or {}
        sb_entry = (sb_wn3.get(station_id) or sb_wn3.get(st_u)) if station_id else None
        m_cal = wn3_calibrated_mean(
            float(wn3_raw),
            band=lead_band(hours_to_settlement) or "lt12",
            bias_fleet=float((fit.get("bias") or {}).get(WN3_PRODUCT, 0.0)),
            det_band_offset_wn3=(fit.get("det_band_offset") or {}).get(WN3_PRODUCT),
            station_bias_entry=sb_entry,
        )
        moments, sw_eff, fb_eff = wn3_family_inputs(
            moments, system_weights, family_by_system, m_cal=m_cal, sigma=float(wn3_sig),
        )
        wn3_seated = True

    priors = family_priors(moments, system_weights=sw_eff, family_by_system=fb_eff)
    values = {k: float(v["day_max_c"]) for k, v in det_systems.items()}
    ages = {
        k: float(v["age_hours"])
        for k, v in det_systems.items()
        if isinstance((v or {}).get("age_hours"), (int, float)) and not isinstance((v or {}).get("age_hours"), bool)
    }
    rad = float(radiation_standardised) if isinstance(radiation_standardised, (int, float)) else 0.0
    peak_h_raw = model_peak_local_hour
    if peak_h_raw is None and isinstance(deterministic, Mapping):
        peak_h_raw = deterministic.get("peak_local_hour")
    peak_h = (
        float(peak_h_raw)
        if isinstance(peak_h_raw, (int, float)) and not isinstance(peak_h_raw, bool)
        else None
    )
    rad_mult = MIDNIGHT_PEAK_RAD_MULT if (peak_h is not None and peak_h < MIDNIGHT_PEAK_HOUR_CUTOFF) else 1.0
    rad_eff = rad * rad_mult
    lat_val = latitude_deg
    if lat_val is None and station_id:
        try:
            from .station_registry import station_coordinates  # noqa: PLC0415
            lat_val = float(station_coordinates(str(station_id))["latitude"])
        except Exception:  # noqa: BLE001
            lat_val = None
    cld_pct_val = (
        float(cloudcover_mean_pct)
        if isinstance(cloudcover_mean_pct, (int, float)) and not isinstance(cloudcover_mean_pct, bool) and math.isfinite(float(cloudcover_mean_pct))
        else None
    )
    cld_lat_val = cloud_lat_feature(cld_pct_val, lat_val, rad_mult=rad_mult)
    peak_off_noon_val = peak_off_noon_feature(peak_h)
    wind_raw = windspeed_10m_max_kmh
    if wind_raw is None and isinstance(inversion_fog_readonly, Mapping):
        wind_raw = inversion_fog_readonly.get("windspeed_10m_max")
    wind_kmh_val = (
        float(wind_raw)
        if isinstance(wind_raw, (int, float)) and not isinstance(wind_raw, bool) and math.isfinite(float(wind_raw))
        else None
    )
    log_wind_val = log_wind_feature(wind_kmh_val)

    ded_map = fit.get("station_dedicated") or {}
    ded_cfg = (ded_map.get(station_id) or ded_map.get(st_u)) if station_id else None
    sflux_stations = fit.get("sflux_stations") or ()
    t_table = (
        load_terrain_table()
        if (station_id and terrain_table is None and (fit.get("terrain_loaded") or fit.get("station_bias") or sflux_stations))
        else terrain_table
    )
    v17_diag: dict[str, Any] | None = None
    v17_shifts: dict[str, float] = {}
    b3a_det_shifts: dict[str, float] = {}
    b3a_ens_shifts: dict[str, float] = {}
    led_eff: Mapping[str, Any] | None = None
    dec_eff_v17 = ""
    prev_p0_ssot_info: dict[str, Any] | None = None
    eff_ssot_path_v17: Path | str | None = ssot_db_path
    if is_v17:
        from . import p0_analog_shift as _pas  # noqa: PLC0415

        if eff_ssot_path_v17 is None and ssot_conn is None and v17_analog_ledger is None:
            eff_ssot_path_v17 = _DEFAULT_SSOT_DB_PATH
        v17_meta = fit.get("v17_analog_shift") if isinstance(fit.get("v17_analog_shift"), Mapping) else {}
        led_eff = v17_analog_ledger
        if led_eff is None:
            led_path_raw = (v17_meta or {}).get("analog_ledger_path") or fit.get("analog_ledger_path")
            led_eff = load_v17_analog_ledger(led_path_raw)
        if enforce_strict_as_of and isinstance(led_eff, Mapping):
            assert_no_future_fit_leak(
                fit,
                event_date=event_date,
                decision_at_utc=decision_at_utc,
                ledger=led_eff,
                b_cal_override_provided=(v17_b_cal_by_model is not None),
            )
        if isinstance(led_eff, Mapping) and st_u and event_date:
            dec_eff = str(decision_at_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
            dec_eff_v17 = dec_eff
            fc_pool = [float(v) for v in values.values() if math.isfinite(float(v))] + [
                float(mv[0]) for mv in moments.values() if math.isfinite(float(mv[0]))
            ]
            fc_tmax_val = float(np.median(fc_pool)) if fc_pool else None
            sig_fc_val = float(np.std(fc_pool)) if len(fc_pool) >= 3 else 0.8
            dtr_val = v17_dtr_fc_c
            dtr_src = "caller"
            if dtr_val is None:
                dtr_val = _pas.read_station_dtr_fc_ro(
                    regional_db_path or _DEFAULT_REGIONAL_DB_PATH, st_u, str(event_date), dec_eff,
                )
                dtr_src = "regional_point_runs_ro" if dtr_val is not None else "ledger_station_median"
            air_obs = v17_airmass_obs
            if air_obs is None:
                air_obs = _pas.read_latest_metar_airmass_ro(
                    archive_db_path or _DEFAULT_ARCHIVE_DB_PATH, st_u, dec_eff,
                )
            prev_fc_use = v17_prev_day_fc_tmax_c
            prev_fc_src: str | None = "caller" if prev_fc_use is not None else None
            if prev_fc_use is None or (v17_prev_day_mu0_c is None and isinstance(led_eff.get("ortho_hyperparams"), Mapping)):
                prev_p0_ssot_info = _pas.read_committed_prev_day_p0_mu0_ro(
                    st_u,
                    str(event_date),
                    dec_eff,
                    ssot_conn=ssot_conn,
                    ssot_db_path=eff_ssot_path_v17,
                )
                if prev_fc_use is None and prev_p0_ssot_info.get("fc_tmax_c") is not None:
                    prev_fc_use = float(prev_p0_ssot_info["fc_tmax_c"])
                    prev_fc_src = str(prev_p0_ssot_info.get("source") or "ssot")
            dec_loc_fc_use: float | None = None
            if air_obs is not None and (ssot_conn is not None or eff_ssot_path_v17 is not None):
                try:
                    st_tz_s = str(
                        settlement_timezone
                        or (((led_eff.get("stations") or {}).get(st_u) or {}).get("tz"))
                        or "UTC"
                    )
                    d_ord_cur = date.fromisoformat(str(event_date)).toordinal()
                    dec_loc_d = datetime.fromtimestamp(
                        _pas.parse_iso_utc_ts(dec_eff), tz=timezone.utc
                    ).astimezone(ZoneInfo(st_tz_s)).date()
                    if dec_loc_d.toordinal() < (d_ord_cur - 1):
                        loc_info = _pas.read_committed_day_p0_summary_ro(
                            st_u,
                            dec_loc_d.isoformat(),
                            dec_eff,
                            ssot_conn=ssot_conn,
                            ssot_db_path=eff_ssot_path_v17,
                        )
                        if loc_info.get("fc_tmax_c") is not None:
                            dec_loc_fc_use = float(loc_info["fc_tmax_c"])
                except Exception:  # noqa: BLE001
                    dec_loc_fc_use = None
            is_ded_st = bool(isinstance(ded_map.get(st_u), Mapping) and "bw" in ded_map[st_u])
            sh_res = _pas.compute_station_coarse_shifts_v17_4(
                ledger=led_eff,
                station_id=st_u,
                target_day=str(event_date),
                decision_at_utc=dec_eff,
                fc_tmax_c=fc_tmax_val,
                dtr_fc_c=dtr_val,
                sigma_ens_fc_c=sig_fc_val,
                airmass_obs=air_obs,
                ens_fams=tuple(moments.keys()),
                det_prods=tuple(values.keys()),
                b_cal_by_model=v17_b_cal_by_model,
                strict_as_of=enforce_strict_as_of,
                prev_fc_tmax_c=prev_fc_use,
                dec_loc_fc_tmax_c=dec_loc_fc_use,
                prev_fc_source=prev_fc_src,
                is_dedicated_basin=is_ded_st,
            )
            v17_shifts = {str(k): float(v) for k, v in (sh_res.get("shifts") or {}).items() if math.isfinite(float(v))}
            # Apply coarse global deterministic shifts directly BEFORE det_features (<=5km protected!)
            for det_k, delta_c in v17_shifts.items():
                if det_k in _pas.COARSE_GLOBAL_DET and det_k in values:
                    values[det_k] = float(values[det_k]) + delta_c

            # P0 v17.5 B3a truth-anchored station x lead-band (`far`/`near`) EB-SNR shifts
            b3a_res = _pas.compute_station_band_resid_shifts_b3a(
                ledger=led_eff,
                station_id=st_u,
                target_day=str(event_date),
                decision_at_utc=dec_eff,
                band=lead_band(hours_to_settlement),
                ens_fams=tuple(moments.keys()),
                det_prods=tuple(values.keys()),
            )
            b3a_det_shifts = {
                str(k): float(v) for k, v in (b3a_res.get("det_shifts") or {}).items() if math.isfinite(float(v))
            }
            b3a_ens_shifts = {
                str(k): float(v) for k, v in (b3a_res.get("ens_shifts") or {}).items() if math.isfinite(float(v))
            }
            for det_k, delta_c in b3a_det_shifts.items():
                if det_k in _pas.B3A_DET_MODELS and det_k in values:
                    values[det_k] = float(values[det_k]) + delta_c

            has_b3a_pool = isinstance(led_eff.get("b3a_hyperparams"), Mapping) or bool(b3a_res.get("applied"))
            all_b3a_vals = list(b3a_det_shifts.values()) + list(b3a_ens_shifts.values())
            v17_diag = {
                "variant": _pas.VARIANT_V17_5 if has_b3a_pool else _pas.VARIANT_V17_4,
                "applied": bool(sh_res.get("applied")),
                "reason": str(sh_res.get("reason") or ""),
                "anc_did_c": float(sh_res.get("anc_did_c", 0.0)),
                "n_models_shifted": len(v17_shifts),
                "mean_coarse_shift_c": round(float(np.mean(list(v17_shifts.values()))), 4) if v17_shifts else 0.0,
                "coarse_shifts_c": {k: round(float(v), 4) for k, v in sorted(v17_shifts.items())},
                "target4_vec": sh_res.get("target4_vec"),
                "fc_tmax_c": sh_res.get("fc_tmax_c"),
                "prev_fc_tmax_c": sh_res.get("prev_fc_tmax_c"),
                "dec_loc_fc_tmax_c": dec_loc_fc_use,
                "prev_fc_source": sh_res.get("prev_fc_source"),
                "dtr_source": dtr_src,
                "metar_hit": air_obs is not None,
                "airmass_obs": dict(air_obs) if isinstance(air_obs, Mapping) else None,
                "tier1_detail": sh_res.get("tier1_detail"),
                "ledger_ref_day": str(led_eff.get("ref_day") or ""),
                "b3a_band_shift": {
                    "applied": bool(b3a_res.get("applied")),
                    "reason": str(b3a_res.get("reason") or ""),
                    "band": str(b3a_res.get("band") or ""),
                    "n_det_shifted": len(b3a_det_shifts),
                    "n_ens_shifted": len(b3a_ens_shifts),
                    "mean_b3a_shift_c": round(float(np.mean(all_b3a_vals)), 4) if all_b3a_vals else 0.0,
                    "det_shifts_c": {k: round(float(v), 4) for k, v in sorted(b3a_det_shifts.items())},
                    "ens_shifts_c": {k: round(float(v), 4) for k, v in sorted(b3a_ens_shifts.items())},
                },
            }
        else:
            v17_diag = {
                "variant": _pas.VARIANT_V17_5 if isinstance((v17_meta or {}).get("b3a_hyperparams"), Mapping) else _pas.VARIANT_V17_4,
                "applied": False,
                "reason": "fail_closed_v16_passthrough_missing_ledger_or_event_date",
                "anc_did_c": 0.0,
                "n_models_shifted": 0,
                "mean_coarse_shift_c": 0.0,
            }

    features = det_features(
        values,
        fit.get("bias") or {},
        station_id=station_id,
        station_bias=fit.get("station_bias"),
        hours_to_settlement=hours_to_settlement,
        terrain_table=t_table,
        station_mae=fit.get("station_mae"),
        fleet_mae=fit.get("fleet_mae"),
        det_band_offset=fit.get("det_band_offset"),
        sflux_stations=sflux_stations,
        inv_mae_power=float(fit.get("inv_mae_power") or 1.0),
        ages=ages or None,
        return_sd=True,
    )
    if features is None:
        raise ContractError("FAIL_CLOSED_NO_P0:p0_ngr_TOO_FEW_DETERMINISTIC")
    F, Z, sd_det_val = float(features[0]), float(features[1]), float(features[2])

    adj_moments, adj_priors = adjust_ensemble_inputs(
        moments,
        priors,
        station_id=station_id,
        hours_to_settlement=hours_to_settlement,
        ens_band_offset=fit.get("ens_band_offset"),
        ens_skill_mult=fit.get("ens_skill_mult"),
        all_band_skill=bool(fit.get("all_band_ens_skill", True)),
        icon_eps_cycle=icon_eps_cycle,
        icon_eps_cycle_offsets_c=fit.get("icon_eps_cycle_offsets_c"),
    )
    if is_v17 and (v17_shifts or b3a_ens_shifts):
        from . import p0_analog_shift as _pas  # noqa: PLC0415

        s3b_cap_c = float(fit.get("half_bucket_llshift_soft_cap_c") or HALF_BUCKET_LLSHIFT_SOFT_CAP_C)
        s3b_by_fam: dict[str, list[float]] = {}
        if isinstance(s3b_bias_by_system, Mapping):
            for sys_id, sb_v in s3b_bias_by_system.items():
                fam_k = fb_eff.get(sys_id)
                if fam_k in _pas.CANONICAL_6_FAMS and isinstance(sb_v, (int, float)) and math.isfinite(float(sb_v)):
                    s3b_by_fam.setdefault(fam_k, []).append(float(sb_v))
        adj_moments = dict(adj_moments)
        ens_net_v17_shifts_c: dict[str, float] = {}
        ens_s3b_deduct_c: dict[str, float] = {}
        ens_s3b_by_fam_c: dict[str, float] = {}
        for fam_k, svals in s3b_by_fam.items():
            if svals:
                ens_s3b_by_fam_c[fam_k] = round(float(np.mean(svals)), 4)
        for fam_k, delta_c in v17_shifts.items():
            if fam_k in _pas.CANONICAL_6_FAMS and fam_k in adj_moments:
                orig_mu, orig_sd = float(adj_moments[fam_k][0]), float(adj_moments[fam_k][1])
                s3b_f = float(np.mean(s3b_by_fam[fam_k])) if s3b_by_fam.get(fam_k) else 0.0
                mu_shifted = _pas.apply_s3b_overlap_deduct(
                    raw_mean=orig_mu - s3b_f,
                    b_cal=0.0,
                    delta_b=delta_c,
                    orig_mu=orig_mu,
                    soft_cap_c=s3b_cap_c,
                )
                net_d = mu_shifted - orig_mu
                ens_net_v17_shifts_c[fam_k] = round(float(net_d), 4)
                if abs(delta_c - net_d) > 1e-5:
                    ens_s3b_deduct_c[fam_k] = round(float(delta_c - net_d), 4)
                adj_moments[fam_k] = (mu_shifted, orig_sd)
        for fam_k, delta_c in b3a_ens_shifts.items():
            if fam_k in _pas.B3A_ENS_MODELS and fam_k in adj_moments:
                orig_mu, orig_sd = float(adj_moments[fam_k][0]), float(adj_moments[fam_k][1])
                adj_moments[fam_k] = (orig_mu + delta_c, orig_sd)
        if isinstance(v17_diag, dict):
            v17_diag["ens_net_v17_shifts_c"] = dict(sorted(ens_net_v17_shifts_c.items()))
            if ens_s3b_by_fam_c:
                v17_diag["ens_s3b_by_fam_c"] = dict(sorted(ens_s3b_by_fam_c.items()))
            if ens_s3b_deduct_c:
                v17_diag["ens_s3b_overlap_deduct_c"] = dict(sorted(ens_s3b_deduct_c.items()))
    L = lead_covariate(hours_to_settlement)
    rp_map = fit.get("station_rad_prior") or {}
    rp_val = float(rp_map.get(station_id, rp_map.get(st_u, 0.0))) if station_id else 0.0
    rp_arr = np.array([rp_val])
    is_f_arr = np.array([1.0 if st_u in F_UNIT_STATIONS else 0.0])
    st_sd_map = fit.get("station_sd_mult") or {}
    st_sd_val = float(st_sd_map.get(station_id, st_sd_map.get(st_u, 1.0))) if station_id else 1.0

    if isinstance(ded_cfg, Mapping) and "bw" in ded_cfg:
        ded_kw: dict[str, Any] = dict(
            dedicated_mask=np.array([True]),
            dedicated_bw=np.array([float(ded_cfg.get("bw", 0.0))]),
            dedicated_bc=np.array([float(ded_cfg.get("bc", 0.0))]),
            dedicated_c0=np.array([float(ded_cfg.get("c0", 0.0)) * rad_mult]),
            dedicated_sd_mult=np.array([float(ded_cfg.get("sd_mult", 1.0))]),
        )
    else:
        ded_kw = {}

    m = np.array([[adj_moments.get(f, [0.0, 1.0])[0] for f in FAMILIES]])
    s = np.array([[adj_moments.get(f, [0.0, 1.0])[1] for f in FAMILIES]])
    has = np.array([[f in adj_moments for f in FAMILIES]])
    wp = np.array([adj_priors])
    band_lbl = lead_band(hours_to_settlement)
    copula_cal = fit.get("copula_calibrator")

    cld_lat_arr = np.array([cld_lat_val])
    peak_off_arr = np.array([peak_off_noon_val])
    log_wind_arr = np.array([log_wind_val])
    dz_table = build_dz_hm_table(t_table)
    lapse_rad_val = compute_cloudy_lapse_rad_scalar(
        station_id=station_id,
        rad_eff=rad_eff,
        det_products_present=tuple(values.keys()),
        seated_families=tuple(adj_moments.keys()),
        family_prior_weights=adj_priors,
        dz_table=dz_table,
        station_mae=fit.get("station_mae"),
        fleet_mae=fit.get("fleet_mae"),
    )
    lapse_rad_arr = np.array([lapse_rad_val])
    terms = centre_terms(
        theta, m=m, has=has, F=np.array([F]), L=np.array([L]),
        rad=np.array([rad_eff]), w_prior=wp, rad_prior=rp_arr,
        s=s, Z=np.array([Z]), sd_det=np.array([sd_det_val]), is_f=is_f_arr,
        cld_lat=cld_lat_arr, peak_off_noon=peak_off_arr, lapse_rad=lapse_rad_arr,
    )
    is_ded_sided = bool(isinstance(ded_cfg, Mapping) and "bw" in ded_cfg)
    if is_ded_sided:
        rad_tot_0 = (
            float(ded_cfg.get("c0", 0.0)) * rad_mult
            + float(ded_cfg.get("bw", 0.0)) * max(rad_eff, 0.0)
            + float(ded_cfg.get("bc", 0.0)) * min(rad_eff, 0.0)
        )
    else:
        rad_tot_0 = float(
            terms["rad_warm"][0] + terms["rad_cold"][0] + terms["rad_prior"][0]
            + terms["cloud_lat"][0] + terms["peak_off_noon"][0]
        )
    mu_base_v17_5_c = float(
        terms["mu_e"][0] + terms["a"][0] + terms["f_pull"][0] + rad_tot_0 + terms["lapse_rad"][0]
    )

    mu_off_arr: np.ndarray | None = None
    sd_eta_arr: np.ndarray | None = None
    ortho_v17_6_res: dict[str, Any] | None = None
    if (
        is_v17
        and isinstance(led_eff, Mapping)
        and isinstance(led_eff.get("ortho_hyperparams"), Mapping)
        and st_u
        and event_date
        and dec_eff_v17
    ):
        from . import p0_analog_shift as _pas  # noqa: PLC0415

        prev_mu0_use = v17_prev_day_mu0_c
        prev_src = "caller"
        if prev_mu0_use is None:
            prev_info = prev_p0_ssot_info
            if prev_info is None:
                prev_info = _pas.read_committed_prev_day_p0_mu0_ro(
                    st_u,
                    str(event_date),
                    dec_eff_v17,
                    ssot_conn=ssot_conn,
                    ssot_db_path=eff_ssot_path_v17,
                )
            prev_mu0_use = prev_info.get("mu0_c")
            prev_src = str(prev_info.get("source") or "none")

        n_nat6 = len(NATIVE_ENSEMBLE_FAMILIES)
        pi_6 = terms["pi"][0, :n_nat6]
        m_6ens_val = (
            float((pi_6 * m[0, :n_nat6]).sum() / float(pi_6.sum()))
            if float(pi_6.sum()) > 1e-12
            else None
        )
        m_wn3_val = float(adj_moments[WN3_FAMILY][0]) if WN3_FAMILY in adj_moments else None
        sd0_cur_arr, _ = raw_sd_batch(
            theta,
            m=m,
            s=s,
            F=np.array([F]),
            Z=np.array([Z]),
            L=np.array([L]),
            rad=np.array([rad_eff]),
            pi=terms["pi"],
            tot=terms["tot"],
            mu_e=terms["mu_e"],
            fw=terms["f_weight"],
            is_f=is_f_arr,
            station_sd_mult=np.array([st_sd_val]),
            log_wind=log_wind_arr,
            dedicated_mask=ded_kw.get("dedicated_mask"),
            dedicated_sd_mult=ded_kw.get("dedicated_sd_mult"),
        )
        ortho_v17_6_res = _pas.compute_station_ortho_post_shifts_v17_6(
            ledger=led_eff,
            station_id=st_u,
            target_day=str(event_date),
            decision_at_utc=dec_eff_v17,
            mu0_cur_c=mu_base_v17_5_c,
            prev_day_mu0_c=prev_mu0_use,
            m_wn3_c=m_wn3_val,
            m_6ens_c=m_6ens_val,
            is_dedicated_basin=is_ded_sided,
            prev_day_source=prev_src,
            sd0_cur_c=float(sd0_cur_arr[0]),
            band=band_lbl,
        )
        if ortho_v17_6_res.get("applied"):
            mu_off_arr = np.array([float(ortho_v17_6_res.get("d_mu_c", 0.0))])
            sd_eta_arr = np.array([float(ortho_v17_6_res.get("d_eta", 0.0))])
        if isinstance(v17_diag, dict):
            st_ost = ((led_eff.get("stations") or {}).get(st_u) or {}).get("ortho_state")
            if isinstance(st_ost, Mapping):
                has_m4_fc = (
                    float((led_eff.get("ortho_hyperparams") or {}).get("k_eta_m4_fc") or 0.0) > 0.0
                    and isinstance(st_ost.get("ranom_by_band"), Mapping)
                )
                if has_m4_fc and str(led_eff.get("variant") or "") == _pas.VARIANT_V17_8:
                    v17_diag["variant"] = _pas.VARIANT_V17_8
                else:
                    v17_diag["variant"] = _pas.VARIANT_V17_7 if has_m4_fc else _pas.VARIANT_V17_6
            v17_diag["v17_6_ortho_post"] = ortho_v17_6_res

    q, mu, sd = predict_batch(
        theta, m=m, s=s, has=has, F=np.array([F]), Z=np.array([Z]), L=np.array([L]),
        rad=np.array([rad_eff]), tlo=np.array([geom["tlo"]]), thi=np.array([geom["thi"]]),
        mask=np.ones((1, len(ordered)), bool), w_prior=wp, rad_prior=rp_arr,
        sd_det=np.array([sd_det_val]), is_f=is_f_arr, station_sd_mult=np.array([st_sd_val]),
        bands=[band_lbl], copula_calibrator=copula_cal, cld_lat=cld_lat_arr,
        peak_off_noon=peak_off_arr, log_wind=log_wind_arr, lapse_rad=lapse_rad_arr,
        mu_offset_c=mu_off_arr, sd_log_mult_extra=sd_eta_arr, **ded_kw,
    )
    ngr = {k: float(q[0, i]) for i, k in enumerate(ordered)}
    pure_pool = pure_ensemble_pool_vector(ordered, effective_sys_probs, system_weights)
    df_val = theta_df(theta)
    ct_dict = {
        "ensemble_c": round(float(terms["mu_e"][0]), 4),
        "f_weight": round(float(terms["f_weight"][0]), 4),
        "f_pull_c": round(float(terms["f_pull"][0]), 4),
        "radiation_c": round(float(terms["rad_warm"][0] + terms["rad_cold"][0] + terms["rad_prior"][0] + terms["cloud_lat"][0] + terms["peak_off_noon"][0]), 4),
        "rad_prior_c": round(float(terms["rad_prior"][0]), 4),
        "cloud_lat_c": round(float(terms["cloud_lat"][0]), 4),
        "peak_off_noon_c": round(float(terms["peak_off_noon"][0]), 4),
        "lapse_rad_c": round(float(terms["lapse_rad"][0]), 4),
        "constant_c": round(float(terms["a"][0]), 4),
    }
    if ortho_v17_6_res is not None and ortho_v17_6_res.get("applied"):
        ct_dict["v17_6_ortho_mu_c"] = round(float(ortho_v17_6_res.get("d_mu_c", 0.0)), 4)
        ct_dict["v17_6_ortho_adv_c"] = round(float(ortho_v17_6_res.get("d_mu_adv_c", 0.0)), 4)
        ct_dict["v17_6_ortho_hr_c"] = round(float(ortho_v17_6_res.get("d_mu_hr_c", 0.0)), 4)
    if isinstance(ded_cfg, Mapping) and "bw" in ded_cfg:
        ded_rad_c = (
            float(ded_cfg.get("c0", 0.0)) * rad_mult
            + float(ded_cfg.get("bw", 0.0)) * max(rad_eff, 0.0)
            + float(ded_cfg.get("bc", 0.0)) * min(rad_eff, 0.0)
        )
        ct_dict["radiation_c"] = round(ded_rad_c, 4)
        ct_dict["dedicated_rad_c"] = round(ded_rad_c, 4)
        ct_dict["cloud_lat_c"] = 0.0
        ct_dict["peak_off_noon_c"] = 0.0

    sflux_selected = bool(
        st_u and st_u in {str(x).upper() for x in sflux_stations} and "GFS_SFLUX" in (fit.get("bias") or {})
    )
    det_gfs_src = (
        "GFS_SFLUX"
        if (sflux_selected and "GFS_SFLUX" in values)
        else ("GFS" if "GFS" in values else None)
    )
    receipt: dict[str, Any] = {
        "rule": RULE_VERSION_V17 if is_v17 else (RULE_VERSION_V16 if fit.get("schema") == FIT_SCHEMA_V16 else RULE_VERSION),
        "mode": mode,
        "state": "SERVED",
        "fit_fitted_at_utc": fit.get("fitted_at_utc"),
        "fit_verdict": verdict,
        "deterministic": det_systems,
        "family_moments": moments,
        "adj_family_moments": {str(k): [round(float(v[0]), 6), round(float(v[1]), 6)] for k, v in adj_moments.items()},
        "family_priors": {FAMILIES[i]: round(adj_priors[i], 6) for i in range(len(FAMILIES)) if FAMILIES[i] in adj_moments},
        "fit_families": list(fitted_families),
        "wn3_family_seated": wn3_seated,
        "radiation_standardised": rad,
        "cloudcover_mean_pct": None if cld_pct_val is None else round(cld_pct_val, 2),
        "cloud_lat_feature": round(cld_lat_val, 5),
        "model_peak_local_hour": None if peak_h is None else round(peak_h, 2),
        "peak_off_noon_feature": round(peak_off_noon_val, 4),
        "windspeed_10m_max_kmh": None if wind_kmh_val is None else round(wind_kmh_val, 2),
        "log_wind_feature": round(log_wind_val, 5),
        "lapse_rad_feature": round(lapse_rad_val, 5),
        "icon_eps_cycle": icon_eps_cycle,
        "midnight_peak_rad_mult": rad_mult,
        "hours_to_settlement": hours_to_settlement,
        "f_c": round(F, 4),
        "z": round(Z, 4),
        "sd_det_c": round(sd_det_val, 4),
        "L": round(L, 4),
        "mu_c": round(float(mu[0]), 4),
        "sd_c": round(float(sd[0]), 4),
        "df": None if df_val is None else round(df_val, 2),
        "station_rad_prior": round(rp_val, 5),
        "station_sd_mult": round(st_sd_val, 5),
        "copula_calibrated": bool(copula_cal and not (isinstance(ded_cfg, Mapping) and "bw" in ded_cfg)),
        "station_dedicated": dict(ded_cfg) if isinstance(ded_cfg, Mapping) else None,
        "det_gfs_source": det_gfs_src,
        "centre_terms": ct_dict,
        "pure_ensemble_pool_probabilities": {k: round(float(pure_pool[k]), 10) for k in ordered},
        "ngr_probabilities": {k: round(float(ngr[k]), 10) for k in ordered},
    }
    if is_v16:
        receipt["half_bucket_llshift_soft_cap_c"] = float(
            fit.get("half_bucket_llshift_soft_cap_c") or HALF_BUCKET_LLSHIFT_SOFT_CAP_C
        )
        receipt["full_day_ensemble_guard"] = True
        receipt["post_midnight_filtered_systems"] = sorted(post_midnight_filtered_systems)
        if full_day_replaced_systems:
            receipt["full_day_replaced_systems"] = dict(full_day_replaced_systems)
    if v17_diag is not None:
        receipt["v17_analog_shift"] = v17_diag
        receipt["mu_base_v17_5_c"] = round(float(mu_base_v17_5_c), 4)
    if isinstance(inversion_fog_readonly, Mapping):
        receipt["inversion_fog_readonly"] = dict(inversion_fog_readonly)
    return ngr, receipt
