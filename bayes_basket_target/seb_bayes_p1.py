"""Pure-domain Physical State-Space Bayesian P1 engine (SEB-Bayes P1, v1).

Unifies intraday physical temperature estimation and P1 bucket probability
calibration into ONE closed-form, deterministic, zero-RNG state-space model:

    T_max = max(R_t, T_fut(t)),    T_fut(t) ~ StudentT(mu_fut(t), sigma_fut(t), nu)

fused via 3-phase solar-progress Tempered Bayes (log-linear pooling) with the
full pre-day P0 bucket distribution (``p0_ngr_v10``) on exact market registry
geometry (``finite_geometry``, Charter 53 compliant for both 1°C and 2°F).

Outputs BOTH from a single deterministic evaluation:
  - ``probabilities``: calibrated P1 bucket vector P(T_max in B_k)
  - ``raw_expected_tmax_c`` & ``delta_total_c`` & ``rad_forcing_c``:
    direct closed-form physical E[max(R_t, T_fut)] and radiative forcing for
    ``obs_vs_fc_shift`` sub-lanes A/B/C.

Pure domain module: zero database I/O, zero network I/O, zero randomness,
strict fail-closed validation on all inputs and sealed artifacts.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import lru_cache
import json
import math
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
from scipy.special import expit, gammaln, logsumexp, stdtr

from .awc_meteorology import (
    cooling_rounding_uncertainty_c,
    extract_canonical_report_dew,
    extract_canonical_report_rh,
    extract_canonical_report_temperature,
    extract_seb_16cat_channels,
)
from .contracts import ContractError, content_sha256
from .himawari_l1b_radiation import clear_sky_ghi_ineichen, solar_geometry
from .mos_increment_likelihood import finite_geometry
from .seb_bsm.seb_physics import snow_melt_pin_strength
from .seb_bsm.terrain_profiles import is_angle_in_sector

ROOT = Path(__file__).resolve().parents[1]
ARCHETYPES_PATH = ROOT / "config" / "stations" / "station_archetypes_and_regimes_v1.json"
TERRAIN_PATH = ROOT / "data" / "runtime" / "listing_forecast_f_terrain_v1.json"
CLIM_8YR_PATH = ROOT / "config" / "stations" / "station_8yr_hourly_clim_v1.json"
_STATION_META_CACHE: dict[str, dict[str, Any]] | None = None
_STATION_META_MTIME: tuple[int, int] | None = None
_STATION_ELEV_CACHE: dict[str, float] | None = None
_STATION_ELEV_MTIME: tuple[int, int] | None = None
_CLIM_8YR_CACHE: dict[str, Any] | None = None
_CLIM_8YR_MTIME: tuple[int, int] | None = None
_GEO_SECTORS_CACHE: tuple[dict[str, tuple[float, float]], dict[str, tuple[float, float]], dict[str, tuple[float, float]]] | None = None
_CLEAR_SKY_SCALE_CACHE: dict[tuple[float, float, str, str], float] = {}

ARTIFACT_SCHEMA_V1 = "seb_bayes_p1_artifact_v1"
ARTIFACT_SCHEMA_V2 = "seb_bayes_p1_artifact_v2"
ARTIFACT_SCHEMA_V3 = "seb_bayes_p1_artifact_v3"
ARTIFACT_SCHEMA_V4 = "seb_bayes_p1_artifact_v4"
ARTIFACT_SCHEMA_V5 = "seb_bayes_p1_artifact_v5"
ARTIFACT_SCHEMA_V6 = "seb_bayes_p1_artifact_v6"
ARTIFACT_SCHEMA_V7 = "seb_bayes_p1_artifact_v7"
ARTIFACT_SCHEMA_V8 = "seb_bayes_p1_artifact_v8"
ARTIFACT_SCHEMA = "seb_bayes_p1_artifact_v9"
ARTIFACT_SCHEMA_V9 = ARTIFACT_SCHEMA
ARTIFACT_SCHEMA_V10 = "seb_bayes_p1_artifact_v10"
ARTIFACT_SCHEMA_V11 = "seb_bayes_p1_artifact_v11"
ARTIFACT_SCHEMA_V12 = "seb_bayes_p1_artifact_v12"
ARTIFACT_SCHEMA_V13 = "seb_bayes_p1_artifact_v13"
ARTIFACT_SCHEMA_V14 = "seb_bayes_p1_artifact_v14"
ARTIFACT_SCHEMA_V15 = "seb_bayes_p1_artifact_v15"
ARTIFACT_SCHEMA_V16 = "seb_bayes_p1_artifact_v16"
ARTIFACT_SCHEMA_V17 = "seb_bayes_p1_artifact_v17"
ARTIFACT_SCHEMA_V18 = "seb_bayes_p1_artifact_v18"
ARTIFACT_SCHEMA_V19 = "seb_bayes_p1_artifact_v19"
ARTIFACT_SCHEMA_V20 = "seb_bayes_p1_artifact_v20"
ARTIFACT_SCHEMA_V21 = "seb_bayes_p1_artifact_v21"
ARTIFACT_SCHEMA_V22 = "seb_bayes_p1_artifact_v22"
ARTIFACT_SCHEMA_V23 = "seb_bayes_p1_artifact_v23"
ARTIFACT_SCHEMA_V24 = "seb_bayes_p1_artifact_v24"
ARTIFACT_SCHEMA_V25 = "seb_bayes_p1_artifact_v25"
ARTIFACT_SCHEMA_V26 = "seb_bayes_p1_artifact_v26"
ARTIFACT_SCHEMA_V27 = "seb_bayes_p1_artifact_v27"
ARTIFACT_SCHEMA_V28 = "seb_bayes_p1_artifact_v28"
ARTIFACT_SCHEMA_V29 = "seb_bayes_p1_artifact_v29"
ARTIFACT_SCHEMA_V30 = "seb_bayes_p1_artifact_v30"
ARTIFACT_SCHEMA_V31 = "seb_bayes_p1_artifact_v31"
ARTIFACT_SCHEMA_V32 = "seb_bayes_p1_artifact_v32"
ARTIFACT_SCHEMA_V32_1 = "seb_bayes_p1_artifact_v32_1"
ARTIFACT_SCHEMA_V34 = "seb_bayes_p1_artifact_v34"
ARTIFACT_SCHEMA_V35 = "seb_bayes_p1_artifact_v35"
ARTIFACT_SCHEMA_V35_1 = "seb_bayes_p1_artifact_v35_1"
ARTIFACT_SCHEMA_V36 = "seb_bayes_p1_artifact_v36"
INFERENCE_SCHEMA = "seb_bayes_p1_inference_v1"
POSTERIOR_VERSION = "p0_seb_bayes_v9"
POSTERIOR_VERSION_V11 = "p0_seb_bayes_v11"
POSTERIOR_VERSION_V12 = "p0_seb_bayes_v12"
POSTERIOR_VERSION_V13 = "p0_seb_bayes_v13"
POSTERIOR_VERSION_V14 = "p0_seb_bayes_v14"
POSTERIOR_VERSION_V15 = "p0_seb_bayes_v15"
POSTERIOR_VERSION_V16 = "p0_seb_bayes_v16"
POSTERIOR_VERSION_V17 = "p0_seb_bayes_v17"
POSTERIOR_VERSION_V18 = "p0_seb_bayes_v18"
POSTERIOR_VERSION_V19 = "p0_seb_bayes_v19"
POSTERIOR_VERSION_V20 = "p0_seb_bayes_v20"
POSTERIOR_VERSION_V21 = "p0_seb_bayes_v21"
POSTERIOR_VERSION_V22 = "p0_seb_bayes_v22"
POSTERIOR_VERSION_V23 = "p0_seb_bayes_v23"
POSTERIOR_VERSION_V24 = "p0_seb_bayes_v24"
POSTERIOR_VERSION_V25 = "p0_seb_bayes_v25"
POSTERIOR_VERSION_V26 = "p0_seb_bayes_v26"
POSTERIOR_VERSION_V27 = "p0_seb_bayes_v27"
POSTERIOR_VERSION_V28 = "p0_seb_bayes_v28"
POSTERIOR_VERSION_V29 = "p0_seb_bayes_v29"
POSTERIOR_VERSION_V30 = "p0_seb_bayes_v30"
POSTERIOR_VERSION_V31 = "p0_seb_bayes_v31"
POSTERIOR_VERSION_V32 = "p0_seb_bayes_v32"
POSTERIOR_VERSION_V32_1 = "p0_seb_bayes_v32_1"
POSTERIOR_VERSION_V34 = "p0_seb_bayes_v34"
POSTERIOR_VERSION_V35 = "p0_seb_bayes_v35"
POSTERIOR_VERSION_V35_1 = "p0_seb_bayes_v35_1"
POSTERIOR_VERSION_V36 = "p0_seb_bayes_v36"
SUPPORTED_ARTIFACT_SCHEMAS: frozenset[str] = frozenset(
    [f"seb_bayes_p1_artifact_v{i}" for i in range(1, 33)]
    + [ARTIFACT_SCHEMA_V32_1, ARTIFACT_SCHEMA_V34, ARTIFACT_SCHEMA_V35, ARTIFACT_SCHEMA_V35_1, ARTIFACT_SCHEMA_V36]
)
SUPPORTED_POSTERIOR_VERSIONS: tuple[str, ...] = tuple(
    [f"p0_seb_bayes_v{i}" for i in range(1, 33)]
    + [POSTERIOR_VERSION_V32_1, POSTERIOR_VERSION_V34, POSTERIOR_VERSION_V35, POSTERIOR_VERSION_V35_1, POSTERIOR_VERSION_V36]
)
STAGE_A_PHYSICS_SCHEMA_LEGACY: str = "v32_1_legacy"
STAGE_A_PHYSICS_SCHEMA_V34: str = "v34_ou_nis_frz"
SUPPORTED_STAGE_A_PHYSICS_SCHEMAS: frozenset[str] = frozenset({
    STAGE_A_PHYSICS_SCHEMA_LEGACY,
    STAGE_A_PHYSICS_SCHEMA_V34,
})
V34_FULL_SAT_RETIRED_MEAN_SLOTS: tuple[int, ...] = (1, 2, 10, 14, 15, 17, 21, 23, 25, 26)
V34_FULL_SAT_RETIRED_SCALE_SLOTS: tuple[int, ...] = (3, 5, 10, 13, 14)
V34_EXPECTED_STAGE_A_DOF: int = 1712
V34_EXPECTED_EXTRA_PARADIGM_DOF: int = 6
V34_EXPECTED_TOTAL_DOF: int = 1718
V34_MAGIC_BUDGET_CAP: int = 376
# Strictly whitelisted textbook physics, ISA & WMO constants for v34 clean physics kernels
V34_G_GRAV: float = 9.80665
V34_GAMMA_D: float = 0.00976
V34_RI_C: float = 0.25
V34_H_SCALE_M: float = 8434.5
V34_T0_K: float = 273.15
V34_TIER_LOW_ELEV_M: float = 550.0
V34_TIER_MID_ELEV_M: float = 1350.0
V34_Z_925_M: float = 760.0
V34_Z_850_M: float = 1460.0
V34_Z_700_M: float = 3010.0
V34_EPS: float = 1e-6
V34_DEG_TO_RAD: float = math.pi / 180.0
V34_FROZEN_OR_SNOW_CODES: tuple[str, ...] = ("SN", "SG", "PL", "IC", "FZ")
BOXCAR_MODE_LEGACY: str = "LEGACY"
BOXCAR_MODE_NONE: str = "NONE"
BOXCAR_MODE_REM_SQRT: str = "REM_SQRT"
SUPPORTED_BOXCAR_MODES: frozenset[str] = frozenset({BOXCAR_MODE_LEGACY, BOXCAR_MODE_NONE, BOXCAR_MODE_REM_SQRT})
FEATURE_PROFILE_LEGACY_V28: str = "legacy_v28"
FEATURE_PROFILE_V29_SMOOTH_W1BCD: str = "v29_smooth_w1bcd"
FEATURE_PROFILE_V30_P3D_PURE_NO_GPM: str = "v30_p3d_pure_no_gpm"
FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1: str = "v31_gfs_lowcloud_s1b_k1"
FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1: str = "v35_wn3_t4_abc_s1b_k1"
FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1: str = "v36_wn3_t4_abc_ef_s1b_k1"
SUPPORTED_FEATURE_PROFILES: frozenset[str] = frozenset({
    FEATURE_PROFILE_LEGACY_V28,
    FEATURE_PROFILE_V29_SMOOTH_W1BCD,
    FEATURE_PROFILE_V30_P3D_PURE_NO_GPM,
    FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
    FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1,
    FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1,
})
V35_T4_ACTIVE_ACT_PHI_SLOTS: tuple[int, ...] = (0, 3, 4, 7, 9, 11, 16, 18, 19, 20, 22, 24)
V35_SHAPE_AGGREGATION_MODE: str = "SKILL_AGE_DELTA_STITCH_V3"
V35_FEATURE_PROFILE: str = FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1
V35_MAGIC_BUDGET_CAP: int = 373
V36_SHAPE_AGGREGATION_MODE: str = "SKILL_AGE_DELTA_STITCH_V4_P5"
V36_FEATURE_PROFILE: str = FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1
V36_ARM_EF_RH_FALLBACK: float = 0.75
V36_ARM_EF_SW_SCALE_FLOOR: float = 0.15
# Stage-B v2 (SB_03_BIDIR_2DOF): artifact-driven bidirectional Bayesian precision restoration
# & sunrise-inversion-hardened midday expectation-mismatch prior decay (zero effect when absent).
STAGE_B_V2_REQUIRED_MISMATCH_SOURCE: str = "stage_a_v36_expectation_divergence"
STAGE_B_V2_KAPPA_PREC_MAX: float = 1.5
STAGE_B_V2_BETA_PREC_MAX: float = 8.0
STAGE_B_V2_Q_PREC_LO: float = 1.0
STAGE_B_V2_Q_PREC_HI: float = 4.0
STAGE_B_V2_DEFAULT_Q_PREC: float = 2.0
STAGE_B_V2_ALPHA_DECAY_MAX: float = 5.0
STAGE_B_V2_P_TAU_LO: float = 1.5
STAGE_B_V2_P_TAU_HI: float = 4.0
STAGE_B_V2_DEFAULT_P_TAU: float = 2.0
STAGE_B_V2_CTEMP_MIS_MAX: float = 1.5
STAGE_B_V2_DEFAULT_CTEMP_MIS: float = 0.50
STAGE_B_V2_SIGMA_JOINT_FLOOR_C: float = 0.35
STAGE_B_V2_SIG0_FLOOR_C: float = 0.25
STAGE_B_V2_SIG0_REF_C: float = 1.20
STAGE_B_V2_LOG_SIG0_LO: float = -1.60
STAGE_B_V2_LOG_SIG0_HI: float = 1.40
STAGE_B_V2_DIS_CAP_C: float = 4.00
STAGE_B_V2_ETA_CLIP: float = 12.0
STAGE_B_V2_LOG_G_LO: float = -0.95
STAGE_B_V2_LOG_G_HI: float = 1.15
STAGE_B_V2_LAM_SCALE: float = 0.35
STAGE_B_V2_CLOSS_FLOOR: float = 0.15
STAGE_B_V2_GMIS_LOG_FLOOR: float = 0.05
STAGE_B_V2_NEG_INF_LOGIT: float = -1e9
STAGE_B_V2_EPS_PROB: float = 1e-12
STAGE_B_V2_GAMMA_DEFAULT: float = 1.0
STAGE_B_V2_GAMMA_LO: float = 0.5
STAGE_B_V2_GAMMA_HI: float = 2.0
M4_RHO_DAMP_KAPPA_MAX = 0.45
# v15 (Exp-A1): 29 mean slots stay at fixed indices; retired slots are zeroed in place (never shifted).
V15_RETIRED_MEAN_SLOTS: tuple[int, ...] = (15, 17, 23)
# v18 (P2_DROP+P25_DROP): also retire mismatched cloud_surplus (2) and double-counted inverted phi_adv_syn (25) in place.
V18_RETIRED_MEAN_SLOTS: tuple[int, ...] = (2, 15, 17, 23, 25)
# v19 (Step-ABC atomic): also retire post_cut (10), rmax_warm_mem (14), and pre-market ua_blh_vent (21) in place (-294 DOF).
V19_RETIRED_MEAN_SLOTS: tuple[int, ...] = (2, 10, 14, 15, 17, 21, 23, 25)
# v20 (CLEAN_CORE final zeroing): same 8 retired slots & 29-slot complete sign bounds; 0 extra DOF.
V20_RETIRED_MEAN_SLOTS: tuple[int, ...] = V19_RETIRED_MEAN_SLOTS
# v21 (E2d_ADV_COLDPAD): same 8 retired slots & frozen v20 21-slot theta_map; +3 global monotonic advection-breakthrough scalars.
V21_RETIRED_MEAN_SLOTS: tuple[int, ...] = V20_RETIRED_MEAN_SLOTS
# v22 (V22_W1_ZERO_COMP + SB_EXACT + R1_INT_ONLY_SMOOTH + H2_DAY_PRIMARY):
# Stage-A 100% final closure on FULL_SAT (METAR_ONLY_NO_SAT carried forward untouched from v21):
# same 8 retired mean slots, 2 retired scale slots (3, 10) zeroed in place (fixed 15-dim layout, never shifted),
# native monotonic bounds on all uncertainty-widening scale cols (incl. centered col[8]>=0), global pooled nu (-293 DOF).
V22_RETIRED_MEAN_SLOTS: tuple[int, ...] = V21_RETIRED_MEAN_SLOTS
V22_RETIRED_SCALE_SLOTS: tuple[int, ...] = (3, 10)
# v23 (Stage-B Plan A final closure): Stage-A 100% frozen from sealed v22 (FULL_SAT + METAR_ONLY_NO_SAT);
# Stage-B S3_COND_M1_PRESERVE_P0_11 retires zero-value redundant slot [3] (bp / rprec_L) in place (== 0.0,
# keeping fixed 11-dim array layout), locks k_dis [8] >= 0.0, refitted on 83d cross-season causal panel.
V23_RETIRED_MEAN_SLOTS: tuple[int, ...] = V22_RETIRED_MEAN_SLOTS
V23_RETIRED_SCALE_SLOTS: tuple[int, ...] = V22_RETIRED_SCALE_SLOTS
V23_RETIRED_POOL_SLOTS: tuple[int, ...] = (3,)
# v24 (Dual-mode Stage-A full monotonic closure): FULL_SAT 100% frozen from sealed v23;
# METAR_ONLY_NO_SAT refitted natively under V22_THETA_SIGN_BOUNDS (+ sat [0,1]==0) + V22_SCALE_SIGN_BOUNDS
# (+ retired [3,10]==0, pooled nu) + mixture_params[1]>=0 + a1>=0 + R1_INT_ONLY_SMOOTH + smooth col[7]
# + 83d cross-season Stage-B S3 (10 active scalars, bp[3]==0, k_dis[8]>=0).
V24_RETIRED_MEAN_SLOTS: tuple[int, ...] = V23_RETIRED_MEAN_SLOTS
V24_RETIRED_SCALE_SLOTS: tuple[int, ...] = V23_RETIRED_SCALE_SLOTS
V24_RETIRED_POOL_SLOTS: tuple[int, ...] = V23_RETIRED_POOL_SLOTS
# v25 (S2_COS25_SBSMOOTH, 0 extra fitted DOF): gap-safe C^1 cosine-tapered wind sectors
# (taper_max = 25 deg, zero opposing-sector overlap) + smooth C^inf sea-breeze maturity gate
# expit((tau - 0.22)/0.06) * expit((0.94 - tau)/0.04) on phi[5] (sb_onshore), dual-mode
# Stage-A native monotonic refit + 83d cross-season Stage-B S3 (10 active scalars, bp[3]==0, k_dis[8]>=0).
V25_RETIRED_MEAN_SLOTS: tuple[int, ...] = V24_RETIRED_MEAN_SLOTS
V25_RETIRED_SCALE_SLOTS: tuple[int, ...] = V24_RETIRED_SCALE_SLOTS
V25_RETIRED_POOL_SLOTS: tuple[int, ...] = V24_RETIRED_POOL_SLOTS
V25_WIND_SECTOR_TAPER_MAX_DEG: float = 25.0
# v26 (GRAND_3_M3_C3_H2b, 0 extra fitted DOF): three orthogonal 0-DOF continuous physical mechanisms
# on top of v25 (COS25 + SB_TAU_SMOOTH):
#   - M3_PHI9_DD_DRYLINE: dry-air dewpoint-depression gate expit((dd - 5.5)/2.0) (fallback 0.50) on phi[9]
#   - H2b_CB_EVAP: sub-cloud dry-evaporation cold-pool gate expit((clip(dd, 0, 35) - 5.0)/3.0) (fallback dd=8.0) on phi[26]
#   - C3_LOWSUN_ADV: solar-elevation deadzone dz_el = 0.04 + 0.21*expit((sin(el) - sin(14 deg))/0.06) in 3rd-state pi_adv
# Dual-mode native monotonic Stage-A refit + 83d cross-season Stage-B S3 (99.91% Full-UA, 10 active scalars, bp[3]==0, k_dis[8]>=0).
V26_RETIRED_MEAN_SLOTS: tuple[int, ...] = V25_RETIRED_MEAN_SLOTS
V26_RETIRED_SCALE_SLOTS: tuple[int, ...] = V25_RETIRED_SCALE_SLOTS
V26_RETIRED_POOL_SLOTS: tuple[int, ...] = V25_RETIRED_POOL_SLOTS
V26_LOWSUN_SIN14: float = math.sin(math.radians(14.0))
# v27 (Plan B: SKILL_AGE_DELTA_STITCH_V2 = S7C_S4b_S1b050_S5A + frozen v26 Stage-A + refitted 10-param Stage-B S3):
# Stage-A bit-identical to sealed v26 across both FULL_SAT and METAR_ONLY_NO_SAT; paired with
# mos_native_shape.SHAPE_AGGREGATION_DELTA_STITCH_V2 (S4b differential edge stitching, S1b 3h x0.50,
# S5A unrezeroed conditional deficit <= 0) and 83d Full-UA Stage-B S3 refit (bp[3]==0, k_dis[8]>=0).
V27_RETIRED_MEAN_SLOTS: tuple[int, ...] = V26_RETIRED_MEAN_SLOTS
V27_RETIRED_SCALE_SLOTS: tuple[int, ...] = V26_RETIRED_SCALE_SLOTS
V27_RETIRED_POOL_SLOTS: tuple[int, ...] = V26_RETIRED_POOL_SLOTS
V27_SHAPE_AGGREGATION_MODE: str = "SKILL_AGE_DELTA_STITCH_V2"
# v28 (Stage-B C3_005, 0 extra fitted DOF): Stage-A 100% bit-identical to sealed v27/v26 across BOTH modes;
# Stage-B S3_ORTHO_H2P_SWAP_V28 replaces legacy asymmetric temperature coupling with exact orthogonal
# factorization a0_w = beta*(1 - w), as_w = beta*w (w_eff = w, symmetric k_dis temperature damping) and
# swaps tv^2 in slot [2] for monotonic causal peak-proximity gate g_pk = expit(-hours_to_peak / 2.0) (a_h2p >= 0).
V28_RETIRED_MEAN_SLOTS: tuple[int, ...] = V27_RETIRED_MEAN_SLOTS
V28_RETIRED_SCALE_SLOTS: tuple[int, ...] = V27_RETIRED_SCALE_SLOTS
V28_RETIRED_POOL_SLOTS: tuple[int, ...] = V27_RETIRED_POOL_SLOTS
V28_SHAPE_AGGREGATION_MODE: str = V27_SHAPE_AGGREGATION_MODE
V28_STAGE_B_POOLING_MODE: str = "S3_ORTHO_H2P_SWAP_V28"
V28_H2P_GATE_SCALE_H: float = 2.0
# v29 (S3_STEP1_PLUS_3B): A1_M2B 1,951-DOF (-47.8% vs v28) continuous atmospheric-density
# exp(-elev/8500)<=0.938 2-Pass EB + is_int-decoupled xsc[0..2] EB + retired xsc[14] & State-2 BREAK
# + 0-DOF exact closed-form Student-t Boxcar REM_SQRT + Wave 1b/1c smooth features + causal C3_005 Stage-B.
V29_RETIRED_MEAN_SLOTS: tuple[int, ...] = V28_RETIRED_MEAN_SLOTS
V29_RETIRED_SCALE_SLOTS: tuple[int, ...] = (3, 10, 14)
V29_RETIRED_POOL_SLOTS: tuple[int, ...] = V28_RETIRED_POOL_SLOTS
V29_SHAPE_AGGREGATION_MODE: str = V28_SHAPE_AGGREGATION_MODE
V29_STAGE_B_POOLING_MODE: str = V28_STAGE_B_POOLING_MODE
V29_BOXCAR_MODE: str = BOXCAR_MODE_REM_SQRT
V29_FEATURE_PROFILE: str = FEATURE_PROFILE_V29_SMOOTH_W1BCD
V29_RETIRED_STATE2_MIXTURE_PARAMS: tuple[float, float, float, float] = (-20.0, 0.0, 0.0, 0.0)
V29_EXPECTED_STAGE_A_DOF: int = 1951
V29_DELAYED_SAT_BRIDGE_PARAMS: tuple[float, float, float, float] = (0.65, 0.15, 0.72, 0.65)
V29_M4_MIN_CLR_WM2: float = 30.0
# v30 (RC1_ANCHOR_1A_IODC2, 0 extra fitted DOF): 1,951-DOF Boxcar REM_SQRT + P3D_PURE_NO_GPM
# (0-DOF continuous OVC longwave-blanket x falling-pressure warm-front multiplicative gate on
# phi[28] and conditional tau_24h holdback; no unconditional g_pm -> zero midnight cold-front
# degradation, strictly 0.0 drift on clear-sky nights) + near-nadir IODC routing on OEJN/LLBG.
V30_RETIRED_MEAN_SLOTS: tuple[int, ...] = V29_RETIRED_MEAN_SLOTS
V30_RETIRED_SCALE_SLOTS: tuple[int, ...] = V29_RETIRED_SCALE_SLOTS
V30_RETIRED_POOL_SLOTS: tuple[int, ...] = V29_RETIRED_POOL_SLOTS
V30_SHAPE_AGGREGATION_MODE: str = V29_SHAPE_AGGREGATION_MODE
V30_STAGE_B_POOLING_MODE: str = V29_STAGE_B_POOLING_MODE
V30_BOXCAR_MODE: str = BOXCAR_MODE_REM_SQRT
V30_FEATURE_PROFILE: str = FEATURE_PROFILE_V30_P3D_PURE_NO_GPM
V30_EXPECTED_STAGE_A_DOF: int = V29_EXPECTED_STAGE_A_DOF
V30_P3D_COOL0_SCALE_C: float = 0.80
V30_P3D_OVC_LO_CUT: float = 0.25
V30_P3D_OVC_SPAN: float = 0.65
V30_P3D_DP3_MID_HPA: float = 1.20
V30_P3D_DP3_SCALE_HPA: float = 0.65
V30_P3D_DP3_S0: float = float(1.0 / (1.0 + math.exp(V30_P3D_DP3_MID_HPA / V30_P3D_DP3_SCALE_HPA)))
V30_P3D_PM_OFFSET_H: float = 0.50
V30_P3D_PM_SCALE_H: float = 0.60
V30_P3D_TV_MID: float = 0.55
V30_P3D_TV_SCALE: float = 0.06
V30_P3D_HOLD_REM_MAX: float = 0.25
# v31 (COMBO_S1B_S3, 0 extra fitted DOF): 1,951-DOF Boxcar REM_SQRT + P3D_PURE_NO_GPM +
# S1B pure-GFS floor x solstice shortwave-floor low-cloud gate on phi[16] + S3 (BUG-K1) exact
# obs-timestamp dt_slope denominator on phi[7] / g_m4 (th[8]/yday_err remains active).
V31_RETIRED_MEAN_SLOTS: tuple[int, ...] = V30_RETIRED_MEAN_SLOTS
V31_RETIRED_SCALE_SLOTS: tuple[int, ...] = V30_RETIRED_SCALE_SLOTS
V31_RETIRED_POOL_SLOTS: tuple[int, ...] = V30_RETIRED_POOL_SLOTS
V31_SHAPE_AGGREGATION_MODE: str = V30_SHAPE_AGGREGATION_MODE
V31_STAGE_B_POOLING_MODE: str = V30_STAGE_B_POOLING_MODE
V31_BOXCAR_MODE: str = BOXCAR_MODE_REM_SQRT
V31_FEATURE_PROFILE: str = FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1
V31_EXPECTED_STAGE_A_DOF: int = V30_EXPECTED_STAGE_A_DOF
V31_S1B_BASE_MULT: float = 0.70
V31_S1B_TRAP_BOOST: float = 0.30
V31_S1B_G_DEEP_FALLBACK: float = 0.50
V31_S1B_BLH_MID_M: float = 950.0
V31_S1B_BLH_SCALE_M: float = 250.0
V31_S1B_DTDZ_MID: float = 4.5
V31_S1B_DTDZ_SCALE: float = 1.5
V31_S1B_SW_SOL_FLOOR: float = 0.72
V31_S1B_SW_SOL_SPAN: float = 0.28
V31_S1B_SW_SOL_MID: float = 0.35
V31_S1B_SW_SOL_SCALE: float = 0.08
# v32 (04B_PLUS_COMBO085 / 04A Form-3 decoupled architecture): Stage-A frozen from v31 +
# optional 3-param fine-grid D3 temperature calibration (enable_d3=true/false) with 0-DOF
# continuous narrow guard (c_nar=0.85) + 100% pure-NumPy Stage-B Fritsch-Carlson PCHIP
# rigid CDF shift & outer-temp serial log-odds.
V32_STAGE_B_POOLING_MODE: str = "S3_SERIAL_PCHIP_D3_V32"
V32_D3_FINE_PAD: int = 6
V32_D3_FINE_STEP_FRAC: float = 0.125
V32_D3_CNAR_DEFAULT: float = 0.85
# v32.1 (Arm-H1_COLD_ONLY + A2b_M4_PECLET + clean 83d D3+S3 refit):
# +2 global physical scalars (h1_cold_k_air, a2b_peclet_k), 0-DOF hydrostatic elevation blend
# (T850->T700 over [600m, 1400m]), pivot=3.0°C one-way cold-breaks-warm yday_err annealing,
# and sea-breeze/wind Péclet suppression of M4 clear-sky damping.
V32_1_ELEV_BLEND_LO_M: float = 600.0
V32_1_ELEV_BLEND_SPAN_M: float = 800.0
V32_1_H1_COLD_PIVOT_C: float = 3.0
V32_1_PECLET_WSPD_OFFSET_MS: float = 4.0
V32_1_PECLET_WSPD_COEF: float = 0.15
_SCHEMA_OR_VER_RE = re.compile(r"^(?:seb_bayes_p1_artifact|p0_seb_bayes)_v(\d+)(?:_(\d+))?$")


@dataclass(frozen=True)
class SchemaCapabilities:
    """Single canonical capability dispatch table for SEB-Bayes P1 artifact versions."""

    version_num: int
    schema: str
    posterior_version: str
    boxcar_mode: str
    feature_profile: str
    retire_state2_break: bool
    ortho_h2p_stage_b: bool
    strict_dual_mode_stage_a: bool
    lock_xsc67_ge0: bool
    retired_scale_slots: tuple[int, ...]
    retired_pool_slots: tuple[int, ...]
    serial_pchip_stage_b: bool
    is_v36_plus: bool
    is_v35_plus: bool
    is_v34_plus: bool
    is_v32_1_plus: bool
    is_v32_plus: bool
    is_v31_plus: bool
    is_v30_plus: bool
    is_v29_plus: bool
    is_v28_plus: bool
    is_v27_plus: bool
    is_v26_plus: bool
    is_v24_plus: bool
    is_v23_plus: bool
    is_v22_plus: bool
    is_v21_plus: bool
    is_v19_plus: bool
    is_v15_plus: bool
    is_v14_plus: bool
    is_v12_plus: bool
    is_v11_plus: bool
    is_v9_plus: bool
    is_v8_art: bool
    is_v8_plus: bool
    is_v6_plus: bool
    is_v5_plus: bool
    is_v3_plus: bool
    is_v2_plus: bool


def schema_version_tuple(schema_or_version: str | None) -> tuple[int, int]:
    """Parse ``(major, minor)`` SEB version tuple from artifact schema or posterior version."""
    if not isinstance(schema_or_version, str):
        return (0, 0)
    m = _SCHEMA_OR_VER_RE.match(schema_or_version.strip())
    if not m:
        return (0, 0)
    return (int(m.group(1)), int(m.group(2)) if m.group(2) is not None else 0)


def schema_version_num(schema_or_version: str | None) -> int:
    """Parse numeric major SEB version from artifact schema or posterior version (0 if unrecognized)."""
    return schema_version_tuple(schema_or_version)[0]


def resolve_schema_capabilities(artifact_or_schema: Mapping[str, Any] | str) -> SchemaCapabilities:
    """Resolve canonical capabilities for any supported SEB artifact dict or schema string."""
    if isinstance(artifact_or_schema, Mapping):
        raw_schema = str(artifact_or_schema.get("schema") or ARTIFACT_SCHEMA)
        doc_map: Mapping[str, Any] = artifact_or_schema
    else:
        raw_schema = str(artifact_or_schema or "")
        doc_map = {}
    if raw_schema not in SUPPORTED_ARTIFACT_SCHEMAS:
        raise ContractError("seb_p1_artifact_schema_invalid")
    ver, minor = schema_version_tuple(raw_schema)
    is_v36 = ver >= 36
    is_v35 = ver >= 35
    is_v34 = ver >= 34
    is_v32_1 = (ver, minor) >= (32, 1)
    is_v32 = ver >= 32
    is_v31 = ver >= 31
    is_v30 = ver >= 30
    is_v29 = ver >= 29
    boxcar_mode = str(doc_map.get("boxcar_mode") or (V29_BOXCAR_MODE if is_v29 else BOXCAR_MODE_LEGACY))
    default_fp = (
        V36_FEATURE_PROFILE
        if is_v36
        else (
            V35_FEATURE_PROFILE
            if is_v35
            else (
                V31_FEATURE_PROFILE
                if is_v31
                else (V30_FEATURE_PROFILE if is_v30 else (V29_FEATURE_PROFILE if is_v29 else FEATURE_PROFILE_LEGACY_V28))
            )
        )
    )
    feature_profile = str(doc_map.get("feature_profile") or default_fp)
    default_pv = f"p0_seb_bayes_v{ver}_{minor}" if minor > 0 else f"p0_seb_bayes_v{ver}"
    post_ver = str(doc_map.get("posterior_version") or default_pv)
    return SchemaCapabilities(
        version_num=ver,
        schema=raw_schema,
        posterior_version=post_ver,
        boxcar_mode=boxcar_mode,
        feature_profile=feature_profile,
        retire_state2_break=is_v29,
        ortho_h2p_stage_b=(ver >= 28),
        strict_dual_mode_stage_a=(ver >= 24),
        lock_xsc67_ge0=is_v29,
        retired_scale_slots=(V29_RETIRED_SCALE_SLOTS if is_v29 else (V22_RETIRED_SCALE_SLOTS if ver >= 22 else ())),
        retired_pool_slots=(V29_RETIRED_POOL_SLOTS if ver >= 23 else ()),
        serial_pchip_stage_b=is_v32,
        is_v36_plus=is_v36,
        is_v35_plus=is_v35,
        is_v34_plus=is_v34,
        is_v32_1_plus=is_v32_1,
        is_v32_plus=is_v32,
        is_v31_plus=is_v31,
        is_v30_plus=is_v30,
        is_v29_plus=is_v29,
        is_v28_plus=(ver >= 28),
        is_v27_plus=(ver >= 27),
        is_v26_plus=(ver >= 26),
        is_v24_plus=(ver >= 24),
        is_v23_plus=(ver >= 23),
        is_v22_plus=(ver >= 22),
        is_v21_plus=(ver >= 21),
        is_v19_plus=(ver >= 19),
        is_v15_plus=(ver >= 15),
        is_v14_plus=(ver >= 14),
        is_v12_plus=(ver >= 12),
        is_v11_plus=(ver >= 11),
        is_v9_plus=(ver >= 9),
        is_v8_art=(ver == 8),
        is_v8_plus=(ver >= 8),
        is_v6_plus=(ver >= 6),
        is_v5_plus=(ver >= 5),
        is_v3_plus=(ver >= 3),
        is_v2_plus=(ver >= 2),
    )
# v15 unidirectional thermodynamic sign bounds on theta[j] (artifact param index = 4 + j); (lo, hi), None = open.
V15_THETA_SIGN_BOUNDS: dict[int, tuple[float | None, float | None]] = {
    0: (0.0, None),   # pers_acc
    1: (0.0, None),   # sw_ratio_anom
    2: (None, 0.0),   # cloud_surplus
    3: (None, 0.0),   # obsc_mid_haze
    4: (None, 0.0),   # bowen_wet_rain
    5: (None, 0.0),   # sb_onshore
    6: (0.0, None),   # foehn_warm (configured downslope/offshore sectors only)
    9: (0.0, None),   # bowen_dry_anom
    11: (0.0, None),  # low_cloud_clear
    12: (None, 0.0),  # post_peak_sig
    16: (None, 0.0),  # low_obs_val
    17: (None, 0.0),  # rh_anom_val (retired slot)
    18: (None, 0.0),  # ua_shallow_inv
    19: (0.0, None),  # ua_deep_mix
    20: (0.0, None),  # ua_adv
    22: (None, 0.0),  # snow_melt_pin
    23: (0.0, None),  # late_adv_surge (retired slot)
    24: (0.0, None),  # phi_entrain
    25: (0.0, None),  # phi_adv_syn
    26: (0.0, None),  # phi_now
    27: (0.0, None),  # post_pk_adv
}
# v19 complete 29-slot thermodynamic sign bounds (ZERO FREE slots: 21 active monotonic + 8 retired fixed 0.0).
V19_THETA_SIGN_BOUNDS: dict[int, tuple[float | None, float | None]] = {
    0: (0.0, None),   # pers_acc (2h sat SWR)
    1: (0.0, None),   # sw_ratio_anom (inst sat SWR)
    2: (0.0, 0.0),    # retired v18 (cloud_surplus)
    3: (None, 0.0),   # vis_ob_pure (ground visibility/haze extinction)
    4: (None, 0.0),   # rain_frac_pure (daytime cumulative rain fraction)
    5: (None, 0.0),   # sb_onshore
    6: (0.0, None),   # foehn_warm (configured downslope/offshore sectors only)
    7: (0.0, None),   # slope_anom (2h dT/dt anomaly, locked >=0 in v19)
    8: (0.0, None),   # yday_err (persistence, locked >=0 in v19)
    9: (0.0, None),   # bowen_dry_anom
    10: (0.0, 0.0),   # retired v19 (post_cut)
    11: (0.0, None),  # low_clr_2h_pure (continuous 2h low-cloud clearing)
    12: (None, 0.0),  # post_peak_sig_day
    13: (None, 0.0),  # dc_rem_late (locked <=0 in v19)
    14: (0.0, 0.0),   # retired v19 (rmax_warm_mem_day)
    15: (0.0, 0.0),   # retired v15
    16: (None, 0.0),  # low_obs_val
    17: (0.0, 0.0),   # retired v15 (rh_anom_val)
    18: (None, 0.0),  # ua_shallow_inv
    19: (0.0, None),  # ua_deep_mix
    20: (0.0, None),  # ua_adv (low-cloud/inversion capped >0)
    21: (0.0, 0.0),   # retired v19 (pre-market ua_blh_vent -> P0)
    22: (None, 0.0),  # snow_melt_pin
    23: (0.0, 0.0),   # retired v15 (late_adv_surge)
    24: (0.0, None),  # phi_entrain (atomic ceiling/fog lift x cap gate)
    25: (0.0, 0.0),   # retired v18 (phi_adv_syn)
    26: (None, 0.0),  # conv_cb_speci (atomic convective CB/SPECI cold pool <=0 in v19)
    27: (0.0, None),  # post_pk_adv
    28: (None, 0.0),  # thermal_exh (locked <=0 in v19)
}
V20_THETA_SIGN_BOUNDS: dict[int, tuple[float | None, float | None]] = V19_THETA_SIGN_BOUNDS
V21_THETA_SIGN_BOUNDS: dict[int, tuple[float | None, float | None]] = V20_THETA_SIGN_BOUNDS
V22_THETA_SIGN_BOUNDS: dict[int, tuple[float | None, float | None]] = V21_THETA_SIGN_BOUNDS
# v22 monotonic scale bounds on x_scale[0..14] (artifact param index = 4 + 29 + k = 33 + k):
#   - Uncertainty-widening cols [1, 4, 5, 8, 9, 11, 12, 13] strictly >= 0 (col[8] centered continuous -> d(sigma)/d(blh) <= 0 everywhere)
#   - Retired hard-step col[3] (post_cut_24h) and composite col[10] (x_scale_extra) strictly (0.0, 0.0) in place
V22_SCALE_SIGN_BOUNDS: dict[int, tuple[float | None, float | None]] = {
    1: (0.0, None),   # rem
    3: (0.0, 0.0),    # retired v22 (post_cut_24h hard-step cliff)
    4: (0.0, None),   # shape_spread_c
    5: (0.0, None),   # crit_trans
    8: (0.0, None),   # shallow_blh_sc (centered at 700m; >=0 => deeper BLH strictly narrows sigma)
    9: (0.0, None),   # inv_breakup_uncert
    10: (0.0, 0.0),   # retired v22 (x_scale_extra additive composite / base salary / tau>=0.75 step)
    11: (0.0, None),  # clim_rem_sd_log
    12: (0.0, None),  # clim_tail_ext
    13: (0.0, None),  # post_pk_adv_sc
}
# v29 monotonic scale bounds: locks cool_day[6]>=0, hrs_post_pk[7]>=0, and retires thermal_exh_sc[14]==0 in place.
V29_SCALE_SIGN_BOUNDS: dict[int, tuple[float | None, float | None]] = {
    **V22_SCALE_SIGN_BOUNDS,
    6: (0.0, None),   # cool_day_c (>= 0 monotonic widening)
    7: (0.0, None),   # hrs_since_day_peak (>= 0 monotonic widening)
    14: (0.0, 0.0),   # retired v29 (thermal_exh_sc inverted sign)
}
# Native Stage-A monotonic bounds shared symmetrically by FULL_SAT and METAR_ONLY_NO_SAT:
#   - dynamics[1] = a1 (solar-progress conduction slope in rho(tau)) >= 0
#   - mixture_params[1] = a1_zbrk (radiation fog-break entrainment slope) >= 0, [2] >= 0, [3] >= 0
#   - adv_mixture_params[1] = b2_ua_adv >= 0, [2] = k1_cold_gap_adv in [0, 3]
V22_DYNAMICS_SIGN_BOUNDS: dict[int, tuple[float | None, float | None]] = {
    1: (0.0, None),   # a1 >= 0 (solar conduction grows with tau)
}
V22_MIXTURE_SIGN_BOUNDS: dict[int, tuple[float | None, float | None]] = {
    1: (0.0, None),   # a1_zbrk >= 0
    2: (0.0, None),   # a2_zdry >= 0 (0.0 when retired/unused)
    3: (0.0, None),   # k_brk >= 0
}
V22_ADV_MIXTURE_SIGN_BOUNDS: dict[int, tuple[float | None, float | None]] = {
    1: (0.0, None),   # b2_ua_adv >= 0
    2: (0.0, 3.0),    # k1_cold_gap_adv in [0, 3]
}
METAR_ONLY_SAT_MEAN_SLOTS: tuple[int, ...] = (0, 1)
SOUTHERN_HEMISPHERE_STATIONS = frozenset({"FACT", "NZWN", "SAEZ", "SBGR"})
N_SEB_CAL_PARAMS = 4      # [b_rad_seb, s0, s1, s2] per solar phase (pure physical, zero P0 input)
N_SEB_CAL_PARAMS_V10 = 5  # read-only compatibility for archived v10 envelopes
N_MEAN_FLUX_V11 = 27      # v3(24) + 3 orthogonal 16-cat METAR channels [phi_entrain, phi_adv_syn, phi_now]
N_PHYSICS_PARAMS_V11 = 4 + N_MEAN_FLUX_V11 + 13 + 1  # = 45
N_MEAN_FLUX_V12 = 29      # v11(27) + 2 peak-hour channels [post_pk_adv, thermal_exh]
N_SCALE_FEAT_V12 = 15     # v11(13) + 2 peak-hour scale channels [0.25*post_pk_adv, thermal_exh]
N_PHYSICS_PARAMS_V12 = 4 + N_MEAN_FLUX_V12 + N_SCALE_FEAT_V12 + 1  # = 49
P12_EPS_TAIL = 0.008      # 0-DOF decoupled heavy-tail cushion weight at h=0 (decays as sqrt((23-h)/23), 0 at h>=23)
P12_SIGMA_TAIL_C = 1.25   # 0-DOF decoupled heavy-tail scale (°C)
P12_NU_TAIL = 5.0         # 0-DOF decoupled heavy-tail Student-t df
N_MIXTURE_PARAMS_V11 = 4  # [a0, a1_zbrk, a2_zdry, k_brk] (A2_TWO_STATE_MIXTURE radiation branch)
N_ADV_MIXTURE_PARAMS_V21 = 3  # [b0_adv, b2_ua_adv>=0, k1_cold_gap_adv>=0] (v21 E2d_ADV_COLDPAD advection branch)
N_SEB_SCAL_V11 = 3        # [s0, s1, s2] (OOF canonical P_seb scale calibration)
N_POOL_S3_V11 = 11        # [a0, a1, a2, bp, g0, g1, g_mid, g_sig0, k_dis, c_deshrink, raw_lam]

PHASE_SPLINE_WIDTH = 0.07
COOL_DECAY_C = 0.85

EVIDENCE_MODES = frozenset({"FULL_SAT", "METAR_ONLY_NO_SAT"})
PHASE_KEYS = ("growth", "peak", "decay")
PROBABILITY_FLOOR = 1e-3

# v3 physical parameter layout (40 scalars per station x season; v2=37, v1=31):
#   0..2  : a0, a1, a2  -> boundary-layer coupling rho(tau) = sigmoid(a0 + a1*tau + a2*tau^2)
#   3     : b0          -> 2-yr training nuisance intercept (zeroed when anchored on p0_ngr_v10)
#   4..27 : theta[0..23]-> 18 surface/radiative fluxes (29 onshore + 13 foehn, solar-tau gated)
#                          + 4 solar-adaptive upper-air/BLH operators [18..21]
#                          + [22] snow_melt_pin * act (<= 0: 0°C snow/freezing-phase latent pin)
#                          + [23] late_adv_surge (>= 0: nocturnal warm-front late advection)
#   28..38: sc[0..10]   -> 8 base scale features + 2 upper-air scale features
#                          + [10] snow_or_late_adv_uncert (>= 0: melting/nocturnal spread widening)
#   39    : raw_nu      -> Student-t df = 2.5 + exp(clip(raw_nu, -2.5, 3.2))
N_MEAN_FLUX_V1 = 18
N_SCALE_FEAT_V1 = 8
N_PHYSICS_PARAMS_V1 = 4 + N_MEAN_FLUX_V1 + N_SCALE_FEAT_V1 + 1  # = 31

N_MEAN_FLUX_V2 = 22
N_SCALE_FEAT_V2 = 10
N_PHYSICS_PARAMS_V2 = 4 + N_MEAN_FLUX_V2 + N_SCALE_FEAT_V2 + 1  # = 37

N_MEAN_FLUX = 24
N_SCALE_FEAT_V3 = 11
N_PHYSICS_PARAMS_V3 = 4 + N_MEAN_FLUX + N_SCALE_FEAT_V3 + 1  # = 40
N_SCALE_FEAT = 13  # v3(11) + [11] clim_rem_sd_log + [12] clim_tail_ext (strictly pre-2024 8yr METAR)
N_PHYSICS_PARAMS = 4 + N_MEAN_FLUX + N_SCALE_FEAT + 1  # = 42
N_POOL_PARAMS_V3 = 11  # [e0, e1, e2, e_cool, c_off, c_deshrink, b_rad, k0, k1, k_mid, k_p0]
N_POOL_PARAMS = 13     # + [k_dis_cold (>=0), raw_lam (lam_lin = 0.35*sigmoid(raw_lam))]
N_RHO_GEARBOX_FEATS = 6
N_RHO_GEARBOX_PARAMS = 8  # [w_sun_cold, w_sun, w_cap, w_adv, w_slope, w_cool, raw_mem, raw_shock]

IDX_TH = slice(4, 4 + N_MEAN_FLUX)
IDX_SC = slice(4 + N_MEAN_FLUX, 4 + N_MEAN_FLUX + N_SCALE_FEAT)
IDX_NU = 4 + N_MEAN_FLUX + N_SCALE_FEAT


def _finite_float(value: Any, reason: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.number)):
        raise ContractError(reason)
    out = float(value)
    if not math.isfinite(out):
        raise ContractError(reason)
    return out


def _seal(doc: Mapping[str, Any]) -> dict[str, Any]:
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    return {**body, "content_sha256": content_sha256(body)}


def is_cool_season(event_date: str, station_id: str | None = None) -> bool:
    """Hemisphere-aware meteorological cool season (Apr..Sep for SH stations; Oct..Mar default)."""
    d = date.fromisoformat(str(event_date))
    if station_id is not None and str(station_id).strip().upper() in SOUTHERN_HEMISPHERE_STATIONS:
        return d.month in (4, 5, 6, 7, 8, 9)
    return d.month in (10, 11, 12, 1, 2, 3)


YDAY_LOCK_EARLY_LAST_HOUR = 7
YDAY_LOCK_LATE_FIRST_HOUR = 20
YDAY_LOCK_DAYTIME_START_HOUR = 9
YDAY_LOCK_DAYTIME_END_HOUR = 18
YDAY_LOCK_EXCESS_C = 1.0
YDAY_LOCK_PEAK_TOL_C = 0.05
YDAY_LOCK_MIN_DAYTIME_HOURS = 4


def filter_yday_err_for_peak_lock(
    raw_yday_err_c: float,
    hourly_temps: Mapping[int, float] | Sequence[float | None] | None,
) -> tuple[float, dict[str, Any]]:
    """Mask yesterday's residual when yesterday's Tmax was locked outside daytime solar hours.

    When a midnight cold-front passage (peak_last_hour <= 7) or late-night warm-front surge
    (peak_first_hour >= 20) locks yesterday's calendar-day maximum >= 1.0°C above yesterday's
    daytime (09..18h) maximum, the resulting yday_err_c reflects a transient synoptic passage
    rather than persistent forecast bias and reverses sign on the next day.
    """
    raw_val = _finite_float(raw_yday_err_c, "seb_p1_yday_nonfinite")
    valid: dict[int, float] = {}
    if isinstance(hourly_temps, Mapping):
        for hk, tv in hourly_temps.items():
            if tv is None or isinstance(tv, bool):
                continue
            try:
                hi = int(hk)
                tf = float(tv)
            except (TypeError, ValueError):
                continue
            if 0 <= hi <= 23 and math.isfinite(tf):
                prev = valid.get(hi)
                valid[hi] = tf if prev is None else max(prev, tf)
    elif isinstance(hourly_temps, Sequence) and not isinstance(hourly_temps, (str, bytes)):
        for hi, tv in enumerate(hourly_temps[:24]):
            if tv is None or isinstance(tv, bool):
                continue
            try:
                tf = float(tv)
            except (TypeError, ValueError):
                continue
            if math.isfinite(tf):
                valid[hi] = tf

    day_vals = [
        t for h, t in valid.items()
        if YDAY_LOCK_DAYTIME_START_HOUR <= h <= YDAY_LOCK_DAYTIME_END_HOUR
    ]
    if len(day_vals) < YDAY_LOCK_MIN_DAYTIME_HOURS:
        return raw_val, {
            "state": "APPLIED_INSUFFICIENT_HOURLY_TRAJ",
            "raw_yday_err_c": round(raw_val, 5),
            "effective_yday_err_c": round(raw_val, 5),
            "observed_hours": len(valid),
            "daytime_hours": len(day_vals),
        }

    series_max = max(valid.values())
    daytime_max = max(day_vals)
    excess = series_max - daytime_max
    peak_hours = sorted(h for h, t in valid.items() if t >= series_max - YDAY_LOCK_PEAK_TOL_C)
    pk_first = peak_hours[0]
    pk_last = peak_hours[-1]

    is_early_lock = pk_last <= YDAY_LOCK_EARLY_LAST_HOUR and excess >= YDAY_LOCK_EXCESS_C
    is_late_lock = pk_first >= YDAY_LOCK_LATE_FIRST_HOUR and excess >= YDAY_LOCK_EXCESS_C
    if is_early_lock or is_late_lock:
        lock_kind = "MIDNIGHT_FRONTAL_LOCK" if is_early_lock else "LATE_NIGHT_WARM_LOCK"
        return 0.0, {
            "state": "NON_DAYTIME_PEAK_MASKED",
            "lock_kind": lock_kind,
            "raw_yday_err_c": round(raw_val, 5),
            "effective_yday_err_c": 0.0,
            "peak_first_hour": int(pk_first),
            "peak_last_hour": int(pk_last),
            "series_max_c": round(series_max, 3),
            "daytime_max_c": round(daytime_max, 3),
            "non_day_excess_c": round(excess, 3),
            "observed_hours": len(valid),
        }

    return raw_val, {
        "state": "APPLIED",
        "raw_yday_err_c": round(raw_val, 5),
        "effective_yday_err_c": round(raw_val, 5),
        "peak_first_hour": int(pk_first),
        "peak_last_hour": int(pk_last),
        "series_max_c": round(series_max, 3),
        "daytime_max_c": round(daytime_max, 3),
        "non_day_excess_c": round(excess, 3),
        "observed_hours": len(valid),
    }


def solar_phase_key(tau: float) -> str:
    """Three physical diurnal boundary-layer phases on solar progress tau in [0, 1]."""
    if tau < 0.40:
        return "growth"
    if tau < 0.82:
        return "peak"
    return "decay"


def smooth_phase_weights(tau: float, width: float = PHASE_SPLINE_WIDTH) -> tuple[float, float, float]:
    """C^inf partition-of-unity spline basis across growth/peak/decay (eliminates 0.40/0.82 step jumps)."""
    g1 = float(expit((float(tau) - 0.40) / width))
    g2 = float(expit((float(tau) - 0.82) / width))
    return 1.0 - g1, g1 * (1.0 - g2), g1 * g2


def solar_elevation_deg(lat_deg: float, lon_deg: float, event_date: str, tz_name: str, local_hour: float) -> float:
    """Analytical solar elevation angle (degrees) at local clock hour."""
    d = date.fromisoformat(str(event_date))
    doy = d.timetuple().tm_yday
    tz = ZoneInfo(str(tz_name))
    dt_noon = datetime(d.year, d.month, d.day, 12, 0, tzinfo=tz)
    tz_off_h = (dt_noon.utcoffset().total_seconds() / 3600.0) if dt_noon.utcoffset() else 0.0
    b = 2.0 * math.pi * (doy - 81) / 364.0
    eot_min = 9.87 * math.sin(2.0 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)
    decl_rad = math.radians(23.44 * math.sin(2.0 * math.pi * (284 + doy) / 365.0))
    solar_time = float(local_hour) + (4.0 * (float(lon_deg) - 15.0 * tz_off_h) + eot_min) / 60.0
    ha_rad = math.radians(15.0 * (solar_time - 12.0))
    lat_rad = math.radians(float(lat_deg))
    sin_el = math.sin(lat_rad) * math.sin(decl_rad) + math.cos(lat_rad) * math.cos(decl_rad) * math.cos(ha_rad)
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_el))))


def astronomical_clear_sky_day_scale(
    lat_deg: float,
    lon_deg: float,
    event_date: str,
    tz_name: str,
) -> float:
    """Astronomical clear-sky daytime radiation capacity clip(sum(ghi_clr[6..15]) / 4000.0, 0.2, 1.8).

    Integrates Spencer (1971) solar geometry + Ineichen-Perez (2002) clear-sky GHI
    across the 10 local hour-ending intervals H=6..15 ([H-1, H] sampled at +5,15,25,35,45,55m),
    decoupling daytime shortwave physical capacity from NWP cloud-forecast errors.
    """
    lat_f = float(lat_deg)
    lon_f = float(lon_deg)
    d_str = str(event_date).strip()[:10]
    tz_str = str(tz_name).strip() or "UTC"
    ck = (round(lat_f, 4), round(lon_f, 4), d_str, tz_str)
    cached = _CLEAR_SKY_SCALE_CACHE.get(ck)
    if cached is not None:
        return cached
    d_obj = date.fromisoformat(d_str)
    tz = ZoneInfo(tz_str)
    clr_sum10 = 0.0
    for h_end in range(6, 16):
        s6 = 0.0
        for m_off in (5, 15, 25, 35, 45, 55):
            dt_loc = datetime(d_obj.year, d_obj.month, d_obj.day, h_end - 1, m_off, tzinfo=tz)
            csza, e0 = solar_geometry(lat_f, lon_f, dt_loc.astimezone(timezone.utc))
            s6 += clear_sky_ghi_ineichen(csza, e0)
        clr_sum10 += s6 / 6.0
    scale = max(0.2, min(1.8, clr_sum10 / 4000.0))
    if len(_CLEAR_SKY_SCALE_CACHE) >= 4096:
        _CLEAR_SKY_SCALE_CACHE.clear()
    _CLEAR_SKY_SCALE_CACHE[ck] = scale
    return scale


def compute_solar_progress(
    *,
    lat_deg: float,
    lon_deg: float,
    event_date: str,
    tz_name: str,
    c_nat_24h: Sequence[float],
    local_hour: float,
) -> dict[str, float]:
    """Compute continuous solar thermal progress tau(h) in [0, 1] and post_cut(h) >= 0."""
    c24 = np.asarray(c_nat_24h, dtype=float)
    if c24.shape != (24,) or not np.isfinite(c24).all():
        raise ContractError("seb_p1_native_curve_invalid")
    h_val = _finite_float(local_hour, "seb_p1_local_hour_invalid")
    if not (0.0 <= h_val <= 24.0):
        raise ContractError("seb_p1_local_hour_range")

    grid = np.linspace(0.0, 24.0, 97)
    elevs = np.array(
        [solar_elevation_deg(lat_deg, lon_deg, event_date, tz_name, float(h)) for h in grid],
        dtype=float,
    )
    noon_i = int(np.argmax(elevs))
    t_noon = float(grid[noon_i])
    noon_elev = float(elevs[noon_i])

    t_sr = max(4.5, t_noon - 6.0)
    for i in range(noon_i):
        if elevs[i] < 0.0 <= elevs[i + 1]:
            t_sr = float(grid[i] + (-elevs[i]) / max(elevs[i + 1] - elevs[i], 1e-6) * 0.25)
            break

    t_ss = min(22.5, t_noon + 6.0)
    for i in range(noon_i, len(grid) - 1):
        if elevs[i] >= 0.0 > elevs[i + 1]:
            t_ss = float(grid[i] + elevs[i] / max(elevs[i] - elevs[i + 1], 1e-6) * 0.25)
            break

    elev_thresh = min(12.0, 0.40 * noon_elev) if noon_elev > 2.0 else 0.0
    t_elev_cut = None
    for i in range(noon_i, len(grid) - 1):
        if elevs[i] >= elev_thresh > elevs[i + 1]:
            t_elev_cut = float(grid[i] + (elevs[i] - elev_thresh) / max(elevs[i] - elevs[i + 1], 1e-6) * 0.25)
            break

    day_hrs = [hh for hh in range(24) if t_sr <= hh <= min(23.0, t_ss + 2.0)] or list(range(8, 20))
    t_nat_peak = float(max(day_hrs, key=lambda hh: float(c24[hh])))
    base_cut = t_elev_cut if t_elev_cut is not None else max(t_noon + 2.0, t_ss - 0.75)
    t_cut = max(base_cut, t_nat_peak + 0.75)
    t_cut = max(t_noon + 1.5, min(max(t_noon + 1.5, t_ss + 0.5), t_cut))

    sin_pos = np.maximum(0.0, np.sin(np.radians(elevs)))
    cum_sin = np.zeros(97, dtype=float)
    cum_sin[1:] = np.cumsum(0.5 * (sin_pos[:-1] + sin_pos[1:]) * 0.25)

    def _interp_cum(hv: float) -> float:
        fi = max(0.0, min(96.0, hv * 4.0))
        i0 = int(fi)
        i1 = min(96, i0 + 1)
        return float(cum_sin[i0] + (fi - i0) * (cum_sin[i1] - cum_sin[i0]))

    tot_int = max(_interp_cum(t_cut) - _interp_cum(t_sr), 1e-3)
    if h_val <= t_sr:
        tau = 0.0
        post_cut = 0.0
    elif h_val >= t_cut:
        tau = 1.0
        post_cut = h_val - t_cut
    else:
        tau = max(0.0, min(1.0, (_interp_cum(h_val) - _interp_cum(t_sr)) / tot_int))
        post_cut = 0.0

    return {
        "t_sunrise": t_sr,
        "t_noon": t_noon,
        "t_cutoff": t_cut,
        "t_sunset": t_ss,
        "tau": tau,
        "post_cut": post_cut,
    }


def student_t_pdf(z: float, nu: float) -> float:
    log_c = float(gammaln(0.5 * (nu + 1.0)) - gammaln(0.5 * nu) - 0.5 * math.log(nu * math.pi))
    return float(math.exp(log_c - 0.5 * (nu + 1.0) * math.log1p((z * z) / nu)))


def censored_student_t_expectation(mu_fut: float, sigma_fut: float, nu: float, r_hard: float) -> float:
    """Exact closed-form E[max(R, T_fut)] for T_fut ~ StudentT(mu_fut, sigma_fut, nu > 1)."""
    sig = max(float(sigma_fut), 1e-6)
    z_r = max(-80.0, min(80.0, (float(r_hard) - float(mu_fut)) / sig))
    cdf_r = float(stdtr(nu, z_r))
    pdf_r = student_t_pdf(z_r, nu)
    upside = sig * ((nu + z_r * z_r) / max(nu - 1.0, 1e-6)) * pdf_r
    return float(r_hard) * cdf_r + float(mu_fut) * (1.0 - cdf_r) + upside


def censored_bucket_logprobs(
    mu_fut: float,
    sigma_fut: float,
    nu: float,
    bucket_intervals: Sequence[Sequence[float | None]],
    excluded_indices: Sequence[int] = (),
) -> np.ndarray:
    """Closed-form log q_SEB(T_max in B_k) under exact extremum law T_max = max(R_t, T_fut)."""
    k_cnt = len(bucket_intervals)
    ex_set = {int(i) for i in excluded_indices}
    live = [i for i in range(k_cnt) if i not in ex_set]
    if not live:
        live = list(range(k_cnt))
    b0 = live[0]
    sig = max(float(sigma_fut), 1e-6)
    log_q = np.full(k_cnt, -np.inf, dtype=float)

    for idx in live:
        lo, hi = bucket_intervals[idx]
        if idx == b0:
            prob = 1.0 if hi is None else float(stdtr(nu, (float(hi) - mu_fut) / sig))
        else:
            z_lo = (float(lo) - mu_fut) / sig
            if hi is None:
                prob = float(stdtr(nu, -z_lo))
            else:
                z_hi = (float(hi) - mu_fut) / sig
                if z_lo > 0.0:
                    prob = float(stdtr(nu, -z_lo) - stdtr(nu, -z_hi))
                else:
                    prob = float(stdtr(nu, z_hi) - stdtr(nu, z_lo))
        log_q[idx] = math.log(max(prob, 1e-300))

    log_q[live] -= float(logsumexp(log_q[live]))
    return log_q


def compute_pure_seb_bucket_probabilities(
    *,
    geometry: Mapping[str, Any],
    mu_fut_c: float,
    sigma_fut_c: float,
    nu: float,
    excluded_indices: Sequence[int] = (),
    hard_excluded_buckets: Sequence[str] = (),
) -> tuple[list[str], dict[str, float]] | None:
    """Closed-form unquantized pure physical ``P_seb(T_max in B_k)`` without ``P0`` pooling."""
    try:
        mu_f = _finite_float(mu_fut_c, "seb_prob_mu")
        sig_f = _finite_float(sigma_fut_c, "seb_prob_sig")
        nu_f = _finite_float(nu, "seb_prob_nu")
    except ContractError:
        return None
    if sig_f <= 0.0 or nu_f <= 1.0:
        return None
    ordered_raw = geometry.get("ordered_buckets")
    intervals_map = geometry.get("bucket_intervals_c")
    if (
        not isinstance(ordered_raw, Sequence)
        or isinstance(ordered_raw, (str, bytes))
        or not ordered_raw
        or not isinstance(intervals_map, Mapping)
    ):
        return None
    ordered = [str(b) for b in ordered_raw]
    intervals: list[tuple[float | None, float | None]] = []
    for b in ordered:
        iv = intervals_map.get(b)
        if not isinstance(iv, Sequence) or len(iv) != 2:
            return None
        intervals.append((iv[0], iv[1]))

    ex_set: set[int] = set()
    for idx in excluded_indices or ():
        try:
            ii = int(idx)
        except (TypeError, ValueError):
            continue
        if 0 <= ii < len(ordered):
            ex_set.add(ii)
    hard_set = {str(b) for b in (hard_excluded_buckets or ())}
    for i, b in enumerate(ordered):
        if b in hard_set:
            ex_set.add(i)
    if len(ex_set) >= len(ordered):
        return None

    log_q = censored_bucket_logprobs(mu_f, sig_f, nu_f, intervals, excluded_indices=sorted(ex_set))
    probs: dict[str, float] = {}
    total = 0.0
    for i, b in enumerate(ordered):
        val = 0.0 if (i in ex_set or not math.isfinite(float(log_q[i]))) else float(math.exp(float(log_q[i])))
        if not math.isfinite(val) or val < 0.0:
            return None
        probs[b] = val
        total += val
    if total <= 0.0 or not math.isfinite(total):
        return None
    return ordered, {b: round(v / total, 8) for b, v in probs.items()}


def _geometry_bucket_width_c(geometry: Mapping[str, Any]) -> float | None:
    w_raw = geometry.get("open_tail_width_c")
    if isinstance(w_raw, (int, float, np.number)) and not isinstance(w_raw, bool):
        wf = float(w_raw)
        if math.isfinite(wf) and wf > 0.0:
            return wf
    slo = geometry.get("slo")
    shi = geometry.get("shi")
    if isinstance(slo, Sequence) and isinstance(shi, Sequence) and len(slo) == len(shi) and len(slo) > 0:
        widths = [
            float(hi) - float(lo)
            for lo, hi in zip(slo, shi)
            if lo is not None and hi is not None and float(hi) > float(lo)
        ]
        if widths:
            return float(np.median(widths))
    intervals_map = geometry.get("bucket_intervals_c")
    if isinstance(intervals_map, Mapping):
        widths = [
            float(iv[1]) - float(iv[0])
            for iv in intervals_map.values()
            if isinstance(iv, Sequence) and len(iv) == 2 and iv[0] is not None and iv[1] is not None and float(iv[1]) > float(iv[0])
        ]
        if widths:
            return float(np.median(widths))
    return None


def compute_subint_seb_bucket_probabilities(
    *,
    geometry: Mapping[str, Any],
    mu_fut_c: float,
    sigma_fut_c: float,
    nu: float,
    tau: float | None = None,
    cooling_from_peak_c: float | None = 0.0,
    rad_forcing_c: float | None = 0.0,
    wind_forcing_c: float | None = 0.0,
    upper_air_forcing_c: float | None = 0.0,
    shallow_inv_forcing_c: float | None = 0.0,
    excluded_indices: Sequence[int] = (),
    hard_excluded_buckets: Sequence[str] = (),
    is_integer_metar: bool | None = None,
    scale_by_remaining_heating: bool = False,
) -> tuple[list[str], dict[str, float]] | None:
    """Canonical sub-integer METAR quantized ``P_seb(B1)`` with explicit dual-lane variance mode.

    Intentional validated variance split (2026-12-09 ruling):
      - ``scale_by_remaining_heating=True``  -> ``+(1/12) * (1 - tau)``:
        Used by ``obs_vs_fc_shift`` (Sub-lanes A/B) and board Lane-A ``P_seb`` display so
        post-peak afternoon distributions sharpen as remaining solar heating ``1 - tau -> 0``.
      - ``scale_by_remaining_heating=False`` -> ``+(1/12)``:
        Used by ``seb_edge_stop`` hybrid ``P_exec`` fusion & stop-loss so late-afternoon
        single-bucket positions retain full 1°C integer rounding-boundary buffer.
    """
    bw_c = _geometry_bucket_width_c(geometry)
    if bw_c is None:
        return None
    eff_int = bool(bw_c < 1.05) if is_integer_metar is None else bool(is_integer_metar)
    if not eff_int:
        return compute_pure_seb_bucket_probabilities(
            geometry=geometry,
            mu_fut_c=mu_fut_c,
            sigma_fut_c=sigma_fut_c,
            nu=nu,
            excluded_indices=excluded_indices,
            hard_excluded_buckets=hard_excluded_buckets,
        )
    try:
        mu_f = _finite_float(mu_fut_c, "seb_subint_mu")
        sig_f = _finite_float(sigma_fut_c, "seb_subint_sig")
    except ContractError:
        return None
    tv_raw = 0.5 if tau is None else float(tau)
    tv = max(0.0, min(1.0, tv_raw if math.isfinite(tv_raw) else 0.5))
    cool_raw = 0.0 if cooling_from_peak_c is None else float(cooling_from_peak_c)
    cool = max(0.0, cool_raw if math.isfinite(cool_raw) else 0.0)
    rf = float(rad_forcing_c) if (rad_forcing_c is not None and math.isfinite(float(rad_forcing_c))) else 0.0
    wf = float(wind_forcing_c) if (wind_forcing_c is not None and math.isfinite(float(wind_forcing_c))) else 0.0
    uf = float(upper_air_forcing_c) if (upper_air_forcing_c is not None and math.isfinite(float(upper_air_forcing_c))) else 0.0
    inv_overlap = (
        float(shallow_inv_forcing_c)
        if (shallow_inv_forcing_c is not None and math.isfinite(float(shallow_inv_forcing_c)))
        else 0.0
    )
    net_f = rf + wf + uf - inv_overlap

    peak_bias_c = (
        0.14 * (1.0 - min(1.0, tv / 0.85))
        if (cool < 0.05 and tv < 0.80 and net_f > -0.10)
        else 0.0
    )
    q_var = (1.0 / 12.0) * (1.0 - tv) if scale_by_remaining_heating else (1.0 / 12.0)
    sig_sub = math.hypot(sig_f, math.sqrt(max(0.0, q_var)))
    return compute_pure_seb_bucket_probabilities(
        geometry=geometry,
        mu_fut_c=mu_f + peak_bias_c,
        sigma_fut_c=sig_sub,
        nu=nu,
        excluded_indices=excluded_indices,
        hard_excluded_buckets=hard_excluded_buckets,
    )


def parabolic_peak_24h(c_arr: Sequence[float] | np.ndarray) -> float:
    """Sub-hourly 3-point parabolic interpolation of the 24h NWP temperature peak."""
    arr = np.asarray(c_arr, dtype=float)
    h_star = int(np.argmax(arr))
    if 1 <= h_star <= 22:
        ym, y0, yp = float(arr[h_star - 1]), float(arr[h_star]), float(arr[h_star + 1])
        denom = ym - 2.0 * y0 + yp
        if denom < -1e-6:
            dh = max(-0.5, min(0.5, 0.5 * (ym - yp) / denom))
            return float(h_star) + dh
    return float(h_star)


def compute_p7_peak_hour_features(
    c_nat_24h: Sequence[float] | np.ndarray | None,
    hour: float,
    t_sunrise: float,
    t_sunset: float,
    tau_orig: float,
    elev_deg: float,
    post_cut_orig: float = 0.0,
    *,
    smooth_tau24: bool = False,
) -> tuple[float, float, float, float, float]:
    """P7_V12_FINAL morning-isolated peak-hour features (0 extra DOF, graceful fallback).

    Returns ``(tau_24h, post_cut_24h, fut_gain, post_pk_adv, thermal_exh)``.
    - Morning normal heating (``h <= t_noon``, non-early-cold-front):
      ``post_pk_adv ≈ 0``, ``thermal_exh ≈ 0``, ``tau_24h == tau_orig``.
    - ``smooth_tau24=True`` (v29 Wave 1b-iv): C^inf smooth Branch 1 & Branch 2 matching
      ``wave1_transforms.py`` bit-for-bit.
    - Missing/non-finite ``c_nat_24h``: zero-jump fallback to ``(tau_orig, post_cut_orig, 0, 0, 0)``.
    """
    tv0 = max(0.0, min(1.0, float(tau_orig)))
    pc0 = max(0.0, min(6.0, float(post_cut_orig)))
    if c_nat_24h is None or len(c_nat_24h) != 24:
        return tv0, pc0, 0.0, 0.0, 0.0
    c_arr = np.asarray(c_nat_24h, dtype=float)
    if not np.isfinite(c_arr).all():
        return tv0, pc0, 0.0, 0.0, 0.0

    h_f = max(0.0, min(23.99, float(hour)))
    h_i = max(0, min(23, int(math.floor(h_f))))
    h_hi = min(23, h_i + 1)
    frac = h_f - float(h_i)
    c_h = (1.0 - frac) * float(c_arr[h_i]) + frac * float(c_arr[h_hi])
    sr = float(t_sunrise)
    ss = float(t_sunset)
    noon = 0.5 * (sr + ss)
    fut_g = (float(np.max(c_arr[h_i + 1 :])) - c_h) if h_i < 23 else 0.0
    t_pk_24h = parabolic_peak_24h(c_arr)
    h_star = int(np.argmax(c_arr))

    # Daytime radiative window [t_sr, t_ss + 1] primary peak
    day_lo = max(0, int(math.floor(sr)))
    day_hi = min(23, int(math.ceil(ss + 1.0)))
    if day_hi < day_lo:
        day_lo, day_hi = 8, 18
    h_pk_day = max(range(day_lo, day_hi + 1), key=lambda u: float(c_arr[u]))

    # True post-noon / post-day-peak secondary warm advection (strictly suppressed in morning)
    gate_pm = float(expit(max(-20.0, min(20.0, (h_f - (noon + 0.5)) / 0.6))))
    u_start = max(h_i, h_pk_day) + 1
    if u_start < 24:
        sec_gain = max(0.0, float(np.max(c_arr[u_start:])) - c_h)
    else:
        sec_gain = 0.0
    post_pk_adv = max(0.0, min(5.0, gate_pm * sec_gain))

    # Morning-clean tau_24h: untouched on normal mornings (h <= noon & h_star >= 7)
    tau_24 = tv0
    if smooth_tau24:
        is_orig_b1 = post_pk_adv > 0.15 and tv0 > 0.50
        raw_b2 = max(tv0, min(0.95, 0.55 + 0.04 * (h_f - 7.0))) if (not is_orig_b1 and h_star < 7 and fut_g <= -0.3 and h_f >= 7.0) else tv0
        if raw_b2 > tv0 + 1e-6:
            g_b2 = float(expit(max(-20.0, min(20.0, (h_f - 4.5) / 0.8))))
            tau_24 = tv0 + g_b2 * (raw_b2 - tv0)
        elif post_pk_adv > 0.0:
            g_tv = float(expit(max(-20.0, min(20.0, (tv0 - 0.50) / 0.05))))
            hold_rem = min(0.45, 0.45 * (post_pk_adv / (post_pk_adv + 1.8))) * g_tv
            tau_24 = min(tv0, 1.0 - hold_rem)
    else:
        if post_pk_adv > 0.15 and tv0 > 0.50:
            hold_rem = min(0.45, 0.45 * (post_pk_adv / (post_pk_adv + 1.8)))
            tau_24 = min(tv0, 1.0 - hold_rem)
        elif h_star < 7 and fut_g <= -0.3 and h_f >= 7.0:
            tau_24 = max(tv0, min(0.95, 0.55 + 0.04 * (h_f - 7.0)))

    post24 = max(0.0, h_f - max(ss, t_pk_24h)) if post_pk_adv <= 0.3 else 0.0
    thermal_exh = float(
        expit(max(-20.0, min(20.0, (10.0 - float(elev_deg)) / 3.0)))
        * expit(max(-20.0, min(20.0, (h_f - (t_pk_24h + 0.75)) / 0.6)))
        * math.exp(-post_pk_adv / 0.5)
    )
    return float(tau_24), float(min(6.0, post24)), float(fut_g), float(post_pk_adv), float(thermal_exh)


def compute_true_post_peak_risk_labels(
    c_nat_24h: Sequence[float] | np.ndarray | None,
    hour: float,
    t_sunrise: float,
    t_sunset: float,
) -> tuple[float, str | None, float | None]:
    """Decoupled downstream risk-control labels (0 DOF, permanently decoupled from Stage-A ``phi[27]``).

    Measures true post-day-peak secondary warm advection relative to the daytime primary peak
    ``c_pk_day = c_arr[h_pk_day]`` (instead of current-hour ``c_h``), eliminating ~97.5% midday
    clear-sky ``NOCTURNAL_WARM_ADV`` false triggers while leaving ``phi[27]``/``xsc[13]``/``tau_24h``
    and all ``P_seb``/``P1`` probabilities bit-identical.

    Returns ``(post_pk_adv_true, peak_regime_true, hours_to_peak_true)``.
    """
    if c_nat_24h is None or len(c_nat_24h) != 24:
        return 0.0, None, None
    c_arr = np.asarray(c_nat_24h, dtype=float)
    if not np.isfinite(c_arr).all():
        return 0.0, None, None

    h_f = max(0.0, min(23.99, float(hour)))
    h_i = max(0, min(23, int(math.floor(h_f))))
    h_hi = min(23, h_i + 1)
    frac = h_f - float(h_i)
    c_h = (1.0 - frac) * float(c_arr[h_i]) + frac * float(c_arr[h_hi])
    sr = float(t_sunrise)
    ss = float(t_sunset)
    noon = 0.5 * (sr + ss)
    fut_g = (float(np.max(c_arr[h_i + 1 :])) - c_h) if h_i < 23 else 0.0
    t_pk_24h = parabolic_peak_24h(c_arr)
    h_star = int(np.argmax(c_arr))

    day_lo = max(0, int(math.floor(sr)))
    day_hi = min(23, int(math.ceil(ss + 1.0)))
    if day_hi < day_lo:
        day_lo, day_hi = 8, 18
    h_pk_day = max(range(day_lo, day_hi + 1), key=lambda u: float(c_arr[u]))
    c_pk_day = float(c_arr[h_pk_day])

    gate_pm = float(expit(max(-20.0, min(20.0, (h_f - (noon + 0.5)) / 0.6))))
    u_start = max(h_i, h_pk_day) + 1
    if u_start < 24:
        sec_gain_true = max(0.0, float(np.max(c_arr[u_start:])) - c_pk_day)
    else:
        sec_gain_true = 0.0
    post_pk_adv_true = max(0.0, min(5.0, gate_pm * sec_gain_true))

    if post_pk_adv_true > 0.15 or t_pk_24h >= ss + 1.5:
        peak_regime_true = "NOCTURNAL_WARM_ADV"
    elif h_star < 7 and fut_g <= -0.3:
        peak_regime_true = "EARLY_COLD_FRONT"
    else:
        peak_regime_true = "NORMAL_SOLAR"

    if peak_regime_true == "NORMAL_SOLAR":
        t_pk_eff = float(h_pk_day)
        if day_lo < h_pk_day < day_hi:
            ym = float(c_arr[h_pk_day - 1])
            y0 = float(c_arr[h_pk_day])
            yp = float(c_arr[h_pk_day + 1])
            den = ym - 2.0 * y0 + yp
            if abs(den) > 1e-9 and den < 0.0:
                t_pk_eff = float(h_pk_day) + max(-0.5, min(0.5, 0.5 * (ym - yp) / den))
        hours_to_peak_true = round(t_pk_eff - h_f, 2)
    else:
        hours_to_peak_true = round(t_pk_24h - h_f, 2)

    return float(post_pk_adv_true), peak_regime_true, float(hours_to_peak_true)


def compute_discrete_bucket_expectation_c(
    *,
    ordered_buckets: Sequence[str],
    bucket_intervals_c: Mapping[str, Sequence[float | None]],
    probabilities_vec: Sequence[float] | np.ndarray,
) -> float:
    """Axiom-5 SSOT discrete bucket expectation ``E_disc(P) = sum_k P_k * m_k`` (0 DOF).

    Uses the exact ``finite_geometry`` midpoint convention (median interior width ``w`` for
    open lower/upper tail cells: ``hi - 0.5*w`` and ``lo + 0.5*w``), matching both
    ``p0_mu_c`` and ``obs_vs_fc_shift_lane._geometry_width_and_centers`` across 1°C and 2°F ladders.
    """
    k_cnt = len(ordered_buckets)
    if k_cnt == 0 or len(probabilities_vec) != k_cnt:
        raise ContractError("seb_p1_ssot_expectation_axis_mismatch")
    widths: list[float] = []
    parsed_ivs: list[tuple[float | None, float | None]] = []
    for b in ordered_buckets:
        raw = bucket_intervals_c.get(b)
        if not isinstance(raw, Sequence) or len(raw) != 2:
            raise ContractError("seb_p1_ssot_expectation_interval_invalid")
        lo = None if raw[0] is None else _finite_float(raw[0], "seb_p1_ssot_expectation_lo_nonfinite")
        hi = None if raw[1] is None else _finite_float(raw[1], "seb_p1_ssot_expectation_hi_nonfinite")
        if lo is None and hi is None:
            raise ContractError("seb_p1_ssot_expectation_open_both_ends")
        if lo is not None and hi is not None:
            w = hi - lo
            if w <= 0.0 or not math.isfinite(w):
                raise ContractError("seb_p1_ssot_expectation_width_invalid")
            widths.append(w)
        parsed_ivs.append((lo, hi))
    if not widths:
        raise ContractError("seb_p1_ssot_expectation_finite_width_required")
    widths.sort()
    tail_w = widths[len(widths) // 2]

    p_arr = np.asarray(probabilities_vec, dtype=float)
    if not np.isfinite(p_arr).all() or np.any(p_arr < 0.0):
        raise ContractError("seb_p1_ssot_expectation_probs_invalid")
    p_sum = float(p_arr.sum())
    if p_sum <= 0.0 or not math.isfinite(p_sum):
        raise ContractError("seb_p1_ssot_expectation_probs_empty")
    p_norm = p_arr / p_sum

    centers = np.empty(k_cnt, dtype=float)
    for i, (lo, hi) in enumerate(parsed_ivs):
        low_c = (hi - tail_w) if lo is None else lo  # type: ignore[operator]
        high_c = (lo + tail_w) if hi is None else hi  # type: ignore[operator]
        centers[i] = 0.5 * (low_c + high_c)
    return float(np.dot(p_norm, centers))


def student_t_pdf(z: np.ndarray, nu: float | np.ndarray) -> np.ndarray:
    """Standardized Student-t probability density function ``f_t(z; nu)``."""
    c = np.exp(gammaln(0.5 * (nu + 1.0)) - gammaln(0.5 * nu)) / np.sqrt(nu * math.pi)
    return c * np.power(1.0 + (z * z) / nu, -0.5 * (nu + 1.0))


def compute_boxcar_half_width(
    boxcar_mode: str,
    is_integer_metar: bool | np.ndarray,
    tau: float | np.ndarray,
) -> float | np.ndarray:
    """0-DOF physical finite-support rounding half-width ``h >= 0`` (°C) for Boxcar convolution.

    - ``is_integer_metar=False`` (sub-degree RMK stations): strictly ``0.0`` (zero cross-regime contamination).
    - ``boxcar_mode == "REM_SQRT"`` & ``is_integer_metar=True``: ``h = 0.50 * sqrt(max(0, 1 - tau))``.
    - ``boxcar_mode in {"LEGACY", "NONE"}``: strictly ``0.0``.
    """
    mode = str(boxcar_mode or BOXCAR_MODE_LEGACY)
    if mode not in SUPPORTED_BOXCAR_MODES:
        raise ContractError(f"seb_p1_boxcar_mode_invalid:{mode}")
    if mode in (BOXCAR_MODE_LEGACY, BOXCAR_MODE_NONE):
        if isinstance(tau, np.ndarray) or isinstance(is_integer_metar, np.ndarray):
            return np.zeros_like(np.asarray(tau, dtype=float), dtype=float)
        return 0.0
    if isinstance(is_integer_metar, np.ndarray) or isinstance(tau, np.ndarray):
        ii = np.asarray(is_integer_metar, dtype=bool)
        tv = np.clip(np.asarray(tau, dtype=float), 0.0, 1.0)
        return np.where(ii, 0.50 * np.sqrt(np.maximum(0.0, 1.0 - tv)), 0.0)
    if not bool(is_integer_metar):
        return 0.0
    tv_f = max(0.0, min(1.0, float(tau)))
    return 0.50 * math.sqrt(max(0.0, 1.0 - tv_f))


def boxcar_student_t_cdf_exact(
    x: np.ndarray,
    mu: float | np.ndarray,
    sig: float | np.ndarray,
    nu: float | np.ndarray,
    half_width: float | np.ndarray,
) -> np.ndarray:
    """Vectorized exact closed-form Boxcar ``Unif[-h, +h]`` convolution of Student-t CDF (``nu > 1``).

      ``G_t(z; nu) = z * F_t(z; nu) + ((nu + z^2) / (nu - 1)) * f_t(z; nu)``
      ``F_{X+U}(x) = (sig / (2h)) * [G_t((x + h - mu)/sig) - G_t((x - h - mu)/sig)]``

    Applies exact reflection ``F_{X+U}(x) = 1 - F_{(-X)+U}(-x)`` when ``z1 > 0`` to eliminate
    catastrophic floating-point cancellation at extreme right tails (e.g., open bucket edge ``+1e6``).
    When ``h <= 1e-9``, degenerates identically to ``stdtr(nu, (x - mu) / sig)``.
    """
    x_a, mu_a, sig_a, nu_a, h_a = np.broadcast_arrays(
        np.asarray(x, dtype=float),
        np.asarray(mu, dtype=float),
        np.asarray(sig, dtype=float),
        np.asarray(nu, dtype=float),
        np.asarray(half_width, dtype=float),
    )
    out = np.empty_like(x_a, dtype=float)
    m_zero = h_a <= 1e-9
    if np.any(m_zero):
        out[m_zero] = stdtr(nu_a[m_zero], (x_a[m_zero] - mu_a[m_zero]) / sig_a[m_zero])
    m_box = ~m_zero
    if np.any(m_box):
        xb, mub, sigb, nub, hb = x_a[m_box], mu_a[m_box], sig_a[m_box], nu_a[m_box], h_a[m_box]
        z1 = (xb - hb - mub) / sigb
        z2 = (xb + hb - mub) / sigb
        pos = z1 > 0.0
        neg = ~pos
        res_b = np.empty_like(xb, dtype=float)
        if np.any(neg):
            z1n, z2n, nun = z1[neg], z2[neg], nub[neg]
            inv_nm1 = 1.0 / (nun - 1.0)
            sc = sigb[neg] / (2.0 * hb[neg])
            g1 = z1n * stdtr(nun, z1n) + ((nun + z1n * z1n) * inv_nm1) * student_t_pdf(z1n, nun)
            g2 = z2n * stdtr(nun, z2n) + ((nun + z2n * z2n) * inv_nm1) * student_t_pdf(z2n, nun)
            res_b[neg] = np.clip(sc * (g2 - g1), 0.0, 1.0)
        if np.any(pos):
            u1, u2, nup = -z2[pos], -z1[pos], nub[pos]
            inv_nm1 = 1.0 / (nup - 1.0)
            sc = sigb[pos] / (2.0 * hb[pos])
            g1 = u1 * stdtr(nup, u1) + ((nup + u1 * u1) * inv_nm1) * student_t_pdf(u1, nup)
            g2 = u2 * stdtr(nup, u2) + ((nup + u2 * u2) * inv_nm1) * student_t_pdf(u2, nup)
            res_b[pos] = np.clip(1.0 - sc * (g2 - g1), 0.0, 1.0)
        out[m_box] = res_b
    return out


def clear_sky_ghi_ineichen_elev(
    cos_sza: float,
    e0: float,
    elev_m: float,
    linke_turbidity: float = 3.2,
) -> float:
    """Ineichen-Perez (2002) clear-sky GHI (W/m^2) with exact altitude correction."""
    if cos_sza <= 0.02:
        return 0.0
    i0 = 1361.0 * float(e0)
    csza = min(1.0, max(-1.0, float(cos_sza)))
    sza_deg = math.degrees(math.acos(csza))
    am = 1.0 / (csza + 0.50572 * (max(0.1, 96.07995 - sza_deg) ** -1.6364))
    h_m = max(0.0, float(elev_m))
    fh1 = math.exp(-h_m / 8000.0)
    fh2 = math.exp(-h_m / 1250.0)
    cg1 = 5.09e-5 * h_m + 0.868
    cg2 = 3.92e-5 * h_m + 0.0387
    ghi = (
        cg1
        * i0
        * csza
        * math.exp(-cg2 * am * (fh1 + fh2 * (float(linke_turbidity) - 1.0)))
        * math.exp(0.01 * (am ** 1.8))
    )
    return max(0.0, float(ghi))


@lru_cache(maxsize=65536)
def _hourly_mean_ineichen_elev_cached(
    lat_r: float,
    lon_r: float,
    event_date: str,
    tz_name: str,
    hour_end: int,
    elev_r: float,
    tl_r: float,
) -> float:
    h_end = max(1, min(23, int(hour_end)))
    d_obj = date.fromisoformat(event_date)
    tz = ZoneInfo(tz_name)
    h_start = h_end - 1
    acc = 0.0
    for m_off in (5, 15, 25, 35, 45, 55):
        dt_loc = datetime(d_obj.year, d_obj.month, d_obj.day, h_start, m_off, tzinfo=tz)
        csza, e0 = solar_geometry(lat_r, lon_r, dt_loc.astimezone(timezone.utc))
        acc += clear_sky_ghi_ineichen_elev(csza, e0, elev_r, linke_turbidity=tl_r)
    return acc / 6.0


def hourly_mean_ineichen_elev(
    lat: float,
    lon: float,
    event_date: str,
    tz_name: str,
    hour_end: int,
    elev_m: float,
    linke_turbidity: float = 3.2,
) -> float:
    """Preceding-hour ``[H-1, H]`` 6-point mean clear-sky GHI (W/m^2) aligned with ``swobs_by_hour[H]``."""
    return _hourly_mean_ineichen_elev_cached(
        round(float(lat), 5),
        round(float(lon), 5),
        str(event_date),
        str(tz_name),
        int(hour_end),
        round(float(elev_m), 1),
        round(float(linke_turbidity), 3),
    )


def compute_canonical_mixture_seb_bucket_probabilities(
    *,
    geometry: Mapping[str, Any],
    mu_lock_c: float,
    dmu_break_c: float,
    pi_break: float,
    sigma_fut_eff_c: float,
    nu: float,
    tau: float | None = None,
    excluded_indices: Sequence[int] = (),
    hard_excluded_buckets: Sequence[str] = (),
    is_integer_metar: bool | None = None,
    floor: float = PROBABILITY_FLOOR,
    w_tail: float = 0.0,
    loc_tail_c: float | None = None,
    sigma_tail_c: float = P12_SIGMA_TAIL_C,
    nu_tail: float = P12_NU_TAIL,
    dmu_adv_c: float = 0.0,
    pi_adv: float = 0.0,
    boxcar_mode: str = BOXCAR_MODE_LEGACY,
) -> tuple[list[str], dict[str, float]] | None:
    """Single canonical Stage-A ``P_seb`` (v11–v28 legacy Gaussian variance OR v29 exact Boxcar ``REM_SQRT``).

    Exact closed-form Lock / Cloud-Break / Advection-Break Student-t mixture CDF with single
    left-censoring onto ``b0``. When ``boxcar_mode == "REM_SQRT"``, uses exact closed-form
    Boxcar convolution ``h = 0.50*sqrt(1-tau)`` on integer METARs (``0.0`` on sub-degree RMK)
    with pure ``sigma_fut_eff_c`` (zero legacy ``+(1/12)*(1-tau)`` Gaussian variance leakage).
    Shared identically by ``seb_bayes_p1``, both live trading lanes, ``station_day_board``,
    and ``seb_bsm_board``.
    """
    ordered = geometry.get("ordered_buckets")
    intervals_map = geometry.get("bucket_intervals_c")
    if (
        not isinstance(ordered, Sequence)
        or isinstance(ordered, (str, bytes))
        or not ordered
        or not isinstance(intervals_map, Mapping)
    ):
        return None
    try:
        mu_lk = float(mu_lock_c)
        dmu_bk = max(0.0, float(dmu_break_c))
        pi_bk = max(0.0, min(0.55, float(pi_break)))
        dmu_ad = max(0.0, min(8.0, float(dmu_adv_c)))
        pi_ad = max(0.0, min(0.55, float(pi_adv)))
        sig_b = max(float(sigma_fut_eff_c), 1e-4)
        nu_v = float(nu)
    except (TypeError, ValueError):
        return None
    if not (
        math.isfinite(mu_lk)
        and math.isfinite(dmu_bk)
        and math.isfinite(pi_bk)
        and math.isfinite(dmu_ad)
        and math.isfinite(pi_ad)
        and math.isfinite(sig_b)
        and math.isfinite(nu_v)
        and nu_v > 1.0
    ):
        return None
    if pi_bk + pi_ad > 0.65:
        _sc = 0.65 / (pi_bk + pi_ad)
        pi_bk *= _sc
        pi_ad *= _sc
    w_lk = 1.0 - pi_bk - pi_ad

    if is_integer_metar is None:
        bw = _geometry_bucket_width_c(geometry)
        is_int = bool(bw is not None and bw <= 1.05)
    else:
        is_int = bool(is_integer_metar)
    tv = max(0.0, min(1.0, float(tau) if (tau is not None and math.isfinite(float(tau))) else 0.5))
    rem = 1.0 - tv
    b_mode = str(boxcar_mode or BOXCAR_MODE_LEGACY)
    if b_mode not in SUPPORTED_BOXCAR_MODES:
        return None
    use_boxcar = b_mode == BOXCAR_MODE_REM_SQRT
    h_box = float(compute_boxcar_half_width(b_mode, is_int, tv)) if use_boxcar else 0.0
    sig_e = sig_b if use_boxcar else math.sqrt(sig_b * sig_b + ((1.0 / 12.0) * rem if is_int else 0.0))

    ord_list = [str(b) for b in ordered]
    k_cnt = len(ord_list)
    hard_ex_set = {str(b) for b in hard_excluded_buckets if b}
    ex_set = {int(i) for i in excluded_indices if 0 <= int(i) < k_cnt}
    for idx, b_name in enumerate(ord_list):
        if b_name in hard_ex_set:
            ex_set.add(idx)
    if len(ex_set) >= k_cnt:
        return None
    live_mask = np.array([i not in ex_set for i in range(k_cnt)], dtype=bool)
    live_ks = [i for i in range(k_cnt) if live_mask[i]]
    if not live_ks:
        return None

    slo = np.empty(k_cnt, dtype=float)
    shi = np.empty(k_cnt, dtype=float)
    for i, b_name in enumerate(ord_list):
        iv = intervals_map.get(b_name)
        if not isinstance(iv, Sequence) or len(iv) != 2:
            return None
        slo[i] = -1e6 if iv[0] is None else float(iv[0])
        shi[i] = 1e6 if iv[1] is None else float(iv[1])

    if use_boxcar:
        c_hi = w_lk * boxcar_student_t_cdf_exact(shi, mu_lk, sig_b, nu_v, h_box)
        c_lo = w_lk * boxcar_student_t_cdf_exact(slo, mu_lk, sig_b, nu_v, h_box)
        if pi_bk > 0.0:
            c_hi = c_hi + pi_bk * boxcar_student_t_cdf_exact(shi, mu_lk + dmu_bk, sig_b, nu_v, h_box)
            c_lo = c_lo + pi_bk * boxcar_student_t_cdf_exact(slo, mu_lk + dmu_bk, sig_b, nu_v, h_box)
        if pi_ad > 0.0:
            c_hi = c_hi + pi_ad * boxcar_student_t_cdf_exact(shi, mu_lk + dmu_ad, sig_b, nu_v, h_box)
            c_lo = c_lo + pi_ad * boxcar_student_t_cdf_exact(slo, mu_lk + dmu_ad, sig_b, nu_v, h_box)
    else:
        c_hi = w_lk * stdtr(nu_v, (shi - mu_lk) / sig_e)
        c_lo = w_lk * stdtr(nu_v, (slo - mu_lk) / sig_e)
        if pi_bk > 0.0:
            c_hi = c_hi + pi_bk * stdtr(nu_v, (shi - (mu_lk + dmu_bk)) / sig_e)
            c_lo = c_lo + pi_bk * stdtr(nu_v, (slo - (mu_lk + dmu_bk)) / sig_e)
        if pi_ad > 0.0:
            c_hi = c_hi + pi_ad * stdtr(nu_v, (shi - (mu_lk + dmu_ad)) / sig_e)
            c_lo = c_lo + pi_ad * stdtr(nu_v, (slo - (mu_lk + dmu_ad)) / sig_e)
    wt = max(0.0, min(0.25, float(w_tail))) if math.isfinite(float(w_tail)) else 0.0
    if wt > 0.0:
        lt_c = float(loc_tail_c) if (loc_tail_c is not None and math.isfinite(float(loc_tail_c))) else mu_lk
        st_c = max(float(sigma_tail_c), 0.1) if math.isfinite(float(sigma_tail_c)) else P12_SIGMA_TAIL_C
        nt_v = max(float(nu_tail), 1.5) if math.isfinite(float(nu_tail)) else P12_NU_TAIL
        c_hi = (1.0 - wt) * c_hi + wt * stdtr(nt_v, (shi - lt_c) / st_c)
        c_lo = (1.0 - wt) * c_lo + wt * stdtr(nt_v, (slo - lt_c) / st_c)
    q_u = np.maximum(c_hi - c_lo, 1e-12)
    q_u /= max(float(q_u.sum()), 1e-300)

    b0 = live_ks[0]
    p_seb = np.zeros(k_cnt, dtype=float)
    p_seb[live_mask] = q_u[live_mask]
    p_seb[b0] += float(np.sum(q_u[~live_mask]))
    s = float(p_seb[live_mask].sum())
    if s <= 0.0 or not math.isfinite(s):
        return None
    p_seb /= s
    if floor > 0.0 and len(live_ks) > 1:
        p_seb[live_mask] = np.maximum(p_seb[live_mask], float(floor))
        p_seb[~live_mask] = 0.0
        p_seb /= float(p_seb[live_mask].sum())
    return ord_list, {ord_list[i]: float(p_seb[i]) for i in range(k_cnt)}


def compute_rho_gearbox_features(
    t_dev_eff_c: float,
    phi: Sequence[float],
    cool_from_peak_c: float,
    *,
    metar_only: bool,
) -> tuple[float, float, float, float, float, float]:
    """Compute 6 zero-intercept physical boundary-layer persistence features for v8 rho(H) gearbox."""
    sw_term = 0.0 if metar_only else float(phi[1])
    sun_clear = max(-1.5, min(2.5, sw_term + 0.75 * float(phi[11]) + 0.45 * float(phi[9])))
    cloud_wet_cap = max(0.0, min(2.5, float(phi[2]) + 0.80 * float(phi[4]) + 0.50 * float(phi[16])))
    adv_wind = max(-2.0, min(2.0, float(phi[5]) - 0.80 * float(phi[6])))
    slope_surge = max(-2.0, min(2.0, float(phi[7]) / 1.5))
    post_cool = 1.0 - math.exp(-max(0.0, float(cool_from_peak_c)) / COOL_DECAY_C)
    sgn_td = math.tanh(float(t_dev_eff_c))
    is_cold = max(0.0, -sgn_td)
    return (
        round(max(0.0, sun_clear) * is_cold, 6),
        round(sun_clear, 6),
        round(cloud_wet_cap, 6),
        round(adv_wind, 6),
        round(sgn_td * slope_surge, 6),
        round(post_cool, 6),
    )


def eval_rho_gearbox_logit(
    gear_seq: Sequence[Sequence[float]],
    gear_params: Sequence[float],
) -> float:
    """Evaluate 2-yr BPTT-trained recursive shock-reset Markov persistence logit u_bsm(H)."""
    if len(gear_params) != N_RHO_GEARBOX_PARAMS:
        raise ContractError("seb_p1_gearbox_params_dim_invalid")
    if not gear_seq:
        return 0.0
    w0, w1, w2, w3, w4, w5 = (
        _finite_float(gear_params[i], "seb_p1_gearbox_param_nonfinite")
        for i in range(N_RHO_GEARBOX_FEATS)
    )
    raw_mem = max(-5.0, min(5.0, _finite_float(gear_params[6], "seb_p1_gearbox_param_nonfinite")))
    raw_shk = max(-5.0, min(3.0, _finite_float(gear_params[7], "seb_p1_gearbox_param_nonfinite")))
    k_shk = math.exp(raw_shk)

    u = 0.0
    prev_f: tuple[float, float, float, float, float, float] | None = None
    for step in gear_seq:
        if isinstance(step, (str, bytes)) or not isinstance(step, Sequence) or len(step) != N_RHO_GEARBOX_FEATS:
            raise ContractError("seb_p1_gearbox_step_dim_invalid")
        f0 = _finite_float(step[0], "seb_p1_gearbox_feat_nonfinite")
        f1 = _finite_float(step[1], "seb_p1_gearbox_feat_nonfinite")
        f2 = _finite_float(step[2], "seb_p1_gearbox_feat_nonfinite")
        f3 = _finite_float(step[3], "seb_p1_gearbox_feat_nonfinite")
        f4 = _finite_float(step[4], "seb_p1_gearbox_feat_nonfinite")
        f5 = _finite_float(step[5], "seb_p1_gearbox_feat_nonfinite")
        emit = w0 * f0 + w1 * f1 + w2 * f2 + w3 * f3 + w4 * f4 + w5 * f5
        if prev_f is None:
            u = emit
        else:
            d_sun = abs(f1 - prev_f[1])
            d_cap = abs(f2 - prev_f[2])
            slp_rev = max(0.0, -f4)
            shock = max(0.0, min(3.0, d_sun + 0.8 * d_cap + 1.0 * slp_rev))
            alpha = float(expit(max(-12.0, min(12.0, raw_mem - k_shk * shock))))
            u = alpha * u + emit
        prev_f = (f0, f1, f2, f3, f4, f5)
    return float(u)


def compute_m4_convergence_gate(
    *,
    t_dev_eff_c: float,
    raw_slope_anom: float,
    is_integer_metar: bool,
    kt_eff: float,
    tau_24h: float,
) -> float:
    """v14 M4 four-fold smooth convergence damping gate G_m4 in [0, 1].

    Activates only when all four physical witnesses concur:
    (1) significant negative temperature deviation (t_dev_eff < -0.35°C),
    (2) SNR-denoised positive 2h warming convergence slope,
    (3) clear-sky / radiation adequacy witness (K_t > 0.55), and
    (4) remaining diurnal heating window (1 - tau_24h).
    """
    sig_q = 0.29 if is_integer_metar else 0.03
    sl = float(raw_slope_anom) if math.isfinite(float(raw_slope_anom)) else 0.0
    snr_w = (sl * sl) / (sl * sl + 0.5 * sig_q * sig_q + 1e-6)
    s_rate = sl * snr_w
    td = float(t_dev_eff_c) if math.isfinite(float(t_dev_eff_c)) else 0.0
    kt = max(0.0, min(1.0, float(kt_eff) if math.isfinite(float(kt_eff)) else 0.0))
    tv24 = max(0.0, min(1.0, float(tau_24h) if math.isfinite(float(tau_24h)) else 1.0))
    g_td = float(expit(max(-20.0, min(20.0, (-td - 0.35) / 0.35))))
    g_sl = float(expit(max(-20.0, min(20.0, (s_rate - 0.15) / 0.25))))
    g_rad = float(expit(max(-20.0, min(20.0, (kt - 0.55) / 0.12))))
    return float(g_td * g_sl * g_rad * max(0.0, 1.0 - tv24))


def compute_v22_midday_rebound_c(
    *,
    tau_orig: float,
    cool: float,
    hrs: float,
    is_integer_metar: bool,
) -> float:
    """v22 R1_INT_ONLY_SMOOTH: smooth 4-sigmoid midday sub-integer METAR rebound (strictly 0 on sub-degree ASOS)."""
    if (not is_integer_metar) or cool <= 0.0:
        return 0.0
    g_t1 = float(expit(max(-20.0, min(20.0, (float(tau_orig) - 0.35) / 0.05))))
    g_t2 = float(expit(max(-20.0, min(20.0, (0.78 - float(tau_orig)) / 0.05))))
    g_cl = float(expit(max(-20.0, min(20.0, (1.05 - float(cool)) / 0.15))))
    g_hr = float(expit(max(-20.0, min(20.0, (1.50 - float(hrs)) / 0.30))))
    return float(0.65 * float(cool) * g_t1 * g_t2 * g_cl * g_hr)


def compute_v22_scale_hrs_post_peak(*, tau_orig: float, hrs: float) -> float:
    """v22 G4c_SMOOTH_7_ONLY: smooth sigmoid gate expit((tau_orig-0.40)/0.08) * min(hrs, 8)."""
    g7 = float(expit(max(-20.0, min(20.0, (float(tau_orig) - 0.40) / 0.08))))
    return float(g7 * min(max(float(hrs), 0.0), 8.0))


def compute_exact_solar_noon_h(lat_deg: float, lon_deg: float, event_date: str, tz_name: str) -> float:
    """Exact analytical local solar noon (hours), shared bit-for-bit by v30 train and live inference."""
    del lat_deg
    tz = ZoneInfo(str(tz_name or "UTC"))
    d = date.fromisoformat(str(event_date))
    doy = d.timetuple().tm_yday
    dt_noon = datetime(d.year, d.month, d.day, 12, 0, tzinfo=tz)
    tz_off_h = (dt_noon.utcoffset().total_seconds() / 3600.0) if dt_noon.utcoffset() else 0.0
    b = 2.0 * math.pi * (doy - 81) / 364.0
    eot_min = 9.87 * math.sin(2.0 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)
    shift_h = (4.0 * (float(lon_deg) - 15.0 * tz_off_h) + eot_min) / 60.0
    return float(12.0 - shift_h)


def _v30_scalar_expit(x: float) -> float:
    xc = max(-20.0, min(20.0, float(x)))
    if xc >= 0.0:
        z = math.exp(-xc)
        return 1.0 / (1.0 + z)
    z = math.exp(xc)
    return z / (1.0 + z)


def compute_v30_p3d_g_wf(
    *,
    low_obs: float,
    cool_day_c: float,
    dp_syn_dt: float | None,
) -> float:
    """v30 0-DOF continuous multiplicative OVC longwave-blanket x falling-pressure warm-front gate in [0, 1].

    Strictly 0.0 whenever ``low_obs <= 0.25``, ``dp_syn_dt >= 0.0``, or ``dp_syn_dt`` is missing/non-finite.
    """
    lo = float(low_obs) if (low_obs is not None and math.isfinite(float(low_obs))) else 0.0
    if lo <= V30_P3D_OVC_LO_CUT:
        return 0.0
    if dp_syn_dt is None:
        return 0.0
    dp_v = float(dp_syn_dt)
    if (not math.isfinite(dp_v)) or dp_v >= 0.0:
        return 0.0
    cool = max(0.0, float(cool_day_c)) if (cool_day_c is not None and math.isfinite(float(cool_day_c))) else 0.0
    g_cool0 = math.exp(-cool / V30_P3D_COOL0_SCALE_C)
    g_ovc = min(1.0, (lo - V30_P3D_OVC_LO_CUT) / V30_P3D_OVC_SPAN)
    dp3 = 3.0 * dp_v
    raw_s = _v30_scalar_expit((-dp3 - V30_P3D_DP3_MID_HPA) / V30_P3D_DP3_SCALE_HPA)
    g_dp = max(0.0, (raw_s - V30_P3D_DP3_S0) / (1.0 - V30_P3D_DP3_S0))
    return max(0.0, min(1.0, g_cool0 * g_ovc * g_dp))


def compute_v30_p3d_pure_no_gpm(
    *,
    phi28_orig: float,
    tau_orig: float,
    tau_24h_orig: float,
    local_hour: float,
    noon_h: float,
    low_obs: float,
    cool_day_c: float,
    dp_syn_dt: float | None,
) -> tuple[float, float, float]:
    """Apply v30 ``P3D_PURE_NO_GPM`` operator returning ``(phi28_new, tau_24h_new, g_wf)``.

    No unconditional ``g_pm`` multiplier on ``phi[28]`` (prevents high-latitude midnight cold-front
    degradation); pure conditional damping ``phi[28] * (1 - g_wf)`` plus conditional afternoon/evening
    warm-front holdback ``tau_24h_new = min(tau_24h_orig, 1 - 0.25 * g_wf * g_pm * g_tv)``.
    """
    p28 = float(phi28_orig)
    tv0 = float(tau_orig)
    tv24 = float(tau_24h_orig)
    g_wf = compute_v30_p3d_g_wf(low_obs=low_obs, cool_day_c=cool_day_c, dp_syn_dt=dp_syn_dt)
    p28_new = p28 * (1.0 - g_wf)
    if g_wf > 0.0:
        g_pm = _v30_scalar_expit((float(local_hour) - (float(noon_h) + V30_P3D_PM_OFFSET_H)) / V30_P3D_PM_SCALE_H)
        g_tv = _v30_scalar_expit((tv0 - V30_P3D_TV_MID) / V30_P3D_TV_SCALE)
        hold_wf = V30_P3D_HOLD_REM_MAX * g_wf * g_pm * g_tv
        tv24_new = min(tv24, 1.0 - hold_wf)
    else:
        tv24_new = tv24
    return float(p28_new), float(tv24_new), float(g_wf)


def compute_v31_g_sw_sol(sw_day_scale: float | None) -> float:
    """0-DOF continuous astronomical solstice shortwave-floor gate in [0.72, 1.00]."""
    sw = float(sw_day_scale) if (sw_day_scale is not None and math.isfinite(float(sw_day_scale))) else 1.0
    return float(
        V31_S1B_SW_SOL_FLOOR
        + V31_S1B_SW_SOL_SPAN * _v30_scalar_expit((sw - V31_S1B_SW_SOL_MID) / V31_S1B_SW_SOL_SCALE)
    )


def compute_v31_s1b_g_deep(blh_pk_m: float | None, dtdz_k_per_km: float | None) -> float:
    """0-DOF continuous GFS deep-mixing gate g_deep(BLH_pk, dtheta/dz) in [0, 1] (0.5 fallback if missing)."""
    if (
        blh_pk_m is None
        or dtdz_k_per_km is None
        or (not math.isfinite(float(blh_pk_m)))
        or (not math.isfinite(float(dtdz_k_per_km)))
    ):
        return V31_S1B_G_DEEP_FALLBACK
    g_blh = _v30_scalar_expit((float(blh_pk_m) - V31_S1B_BLH_MID_M) / V31_S1B_BLH_SCALE_M)
    g_un = _v30_scalar_expit((V31_S1B_DTDZ_MID - float(dtdz_k_per_km)) / V31_S1B_DTDZ_SCALE)
    return float(g_blh * g_un)


def compute_v31_s1b_lowcloud_phi16(
    *,
    phi16_orig: float,
    sw_day_scale: float | None,
    g_deep: float | None = None,
    blh_pk_m: float | None = None,
    dtdz_k_per_km: float | None = None,
) -> tuple[float, float, float]:
    """v31 S1B_B1_FLOOR_070 (0 DOF): pure-GFS floor x solstice shortwave-floor low-cloud gate on phi[16].

    Returns ``(phi16_new, g_deep_eff, g_sw_sol)`` where:
      ``phi16_new = phi16_orig * (0.70 + 0.30 * (1.0 - g_deep_eff)) * g_sw_sol``
    """
    if g_deep is not None and math.isfinite(float(g_deep)):
        gd = max(0.0, min(1.0, float(g_deep)))
    elif blh_pk_m is not None and dtdz_k_per_km is not None:
        gd = compute_v31_s1b_g_deep(blh_pk_m, dtdz_k_per_km)
    else:
        gd = V31_S1B_G_DEEP_FALLBACK
    g_sol = compute_v31_g_sw_sol(sw_day_scale)
    mult = (V31_S1B_BASE_MULT + V31_S1B_TRAP_BOOST * (1.0 - gd)) * g_sol
    return float(float(phi16_orig) * mult), float(gd), float(g_sol)


def compute_v28_h2p_gate(hours_to_peak: float | None, *, scale_h: float = V28_H2P_GATE_SCALE_H) -> float:
    """0-DOF continuous causal peak-proximity gate ``expit(-hours_to_peak / 2.0)`` (fallback 0.50)."""
    if hours_to_peak is None:
        return 0.5
    try:
        h2p = float(hours_to_peak)
    except (TypeError, ValueError):
        return 0.5
    if not math.isfinite(h2p):
        return 0.5
    return float(expit(max(-12.0, min(12.0, -h2p / float(scale_h)))))


def compute_v32_1_hydro_airmass_dt_c(
    *,
    elevation_m: float,
    hour: int,
    upper_air_24h: Mapping[str, Sequence[float | None]] | None,
    yday_upper_air_24h: Mapping[str, Sequence[float | None]] | None,
    elev_blend_lo_m: float = V32_1_ELEV_BLEND_LO_M,
    elev_blend_span_m: float = V32_1_ELEV_BLEND_SPAN_M,
) -> float | None:
    """0-DOF hydrostatic elevation-blended signed 24h upper-air temperature change (today - yday, °C).

    ``w_hl = clip((elev_m - 600) / 800, 0, 1)``, ``T_air = (1 - w_hl) * T850 + w_hl * T700``.
    Falls back to ``T850`` when ``T700`` is missing; returns ``None`` if either day lacks finite ``T850``.
    """
    if not isinstance(upper_air_24h, Mapping) or not isinstance(yday_upper_air_24h, Mapping):
        return None
    h_idx = max(0, min(23, int(hour)))
    w_hl = max(0.0, min(1.0, (float(elevation_m) - float(elev_blend_lo_m)) / max(float(elev_blend_span_m), 1.0)))

    def _extract_pair(ua_map: Mapping[str, Sequence[float | None]]) -> tuple[float | None, float | None]:
        t85_arr = ua_map.get("t850_c")
        if not isinstance(t85_arr, Sequence) or h_idx >= len(t85_arr) or t85_arr[h_idx] is None:
            return None, None
        try:
            t85 = float(t85_arr[h_idx])
        except (TypeError, ValueError):
            return None, None
        if not math.isfinite(t85):
            return None, None
        t70: float | None = None
        t70_arr = ua_map.get("t700_c")
        if isinstance(t70_arr, Sequence) and h_idx < len(t70_arr) and t70_arr[h_idx] is not None:
            try:
                t70_v = float(t70_arr[h_idx])
                if math.isfinite(t70_v):
                    t70 = t70_v
            except (TypeError, ValueError):
                t70 = None
        return t85, t70

    t85_cur, t70_cur = _extract_pair(upper_air_24h)
    t85_prv, t70_prv = _extract_pair(yday_upper_air_24h)
    if t85_cur is None or t85_prv is None:
        return None
    # Strictly same pressure level across both days: blend with T700 only if BOTH days have finite T700.
    if t70_cur is not None and t70_prv is not None:
        t_cur = (1.0 - w_hl) * t85_cur + w_hl * t70_cur
        t_prv = (1.0 - w_hl) * t85_prv + w_hl * t70_prv
    else:
        t_cur = t85_cur
        t_prv = t85_prv
    return float(t_cur - t_prv)


def compute_v32_1_h1_cold_yday_gate(
    *,
    yday_err_c: float,
    dt_airmass_24h_c: float | None,
    k_air: float,
    pivot_c: float = V32_1_H1_COLD_PIVOT_C,
) -> float:
    """Asymmetric one-way cold-breaks-warm persistence annealing gate ``g_H1 in (0, 1]``.

    Active strictly when ``yday_err_c > 0`` AND ``dt_airmass_24h_c < -pivot_c``:
    ``g_H1 = exp(-k_air * max(0, -dt_airmass_24h_c - pivot_c))``.
    Strictly ``1.0`` on ``yday_err_c <= 0``, warming/neutral airmass, missing upper-air, or ``k_air <= 0``.
    """
    k_v = float(k_air)
    if k_v <= 0.0 or dt_airmass_24h_c is None:
        return 1.0
    try:
        dt_v = float(dt_airmass_24h_c)
        yd_v = float(yday_err_c)
    except (TypeError, ValueError):
        return 1.0
    if not (math.isfinite(dt_v) and math.isfinite(yd_v)) or yd_v <= 0.0:
        return 1.0
    z_cold = max(0.0, -dt_v - float(pivot_c))
    if z_cold <= 0.0:
        return 1.0
    return float(math.exp(-k_v * z_cold))


def compute_v32_1_a2b_peclet_m4_mult(
    *,
    phi_sb: float,
    wspd_obs_ms: float | None,
    k_pec: float,
    wspd_offset_ms: float = V32_1_PECLET_WSPD_OFFSET_MS,
    wspd_coef: float = V32_1_PECLET_WSPD_COEF,
) -> float:
    """Sea-breeze / advective Péclet suppression multiplier ``f_pec in (0, 1]`` on M4 clear-sky damping.

    ``peclet_drive = max(0, phi[5]) + wspd_coef * max(0, wspd_obs_ms - wspd_offset_ms)``,
    ``f_pec = exp(-k_pec * peclet_drive)``. Strictly ``1.0`` when ``k_pec <= 0``.
    """
    k_v = float(k_pec)
    if k_v <= 0.0:
        return 1.0
    sb_v = max(0.0, float(phi_sb)) if math.isfinite(float(phi_sb)) else 0.0
    w_v = 0.0
    if wspd_obs_ms is not None:
        try:
            wf = float(wspd_obs_ms)
            if math.isfinite(wf):
                w_v = wf
        except (TypeError, ValueError):
            w_v = 0.0
    drive = sb_v + max(0.0, float(wspd_coef)) * max(0.0, w_v - max(0.0, float(wspd_offset_ms)))
    if drive <= 0.0:
        return 1.0
    return float(math.exp(-k_v * drive))


def resolve_mode_stage_a_physics_schema(
    artifact: Mapping[str, Any],
    evidence_mode: str,
) -> str:
    """Resolve per-mode ``stage_a_physics_schema`` with top-level fallback (fail-closed on unknown)."""
    modes = artifact.get("modes")
    mode_doc = modes.get(evidence_mode) if isinstance(modes, Mapping) else None
    raw = None
    if isinstance(mode_doc, Mapping) and mode_doc.get("stage_a_physics_schema") is not None:
        raw = str(mode_doc.get("stage_a_physics_schema"))
    elif artifact.get("stage_a_physics_schema") is not None:
        raw = str(artifact.get("stage_a_physics_schema"))
    else:
        raw = STAGE_A_PHYSICS_SCHEMA_LEGACY
    if raw not in SUPPORTED_STAGE_A_PHYSICS_SCHEMAS:
        raise ContractError(f"seb_p1_stage_a_physics_schema_invalid:{evidence_mode}:{raw}")
    return raw


def v34_pure_3tier_layer_select(
    elev_m: float,
    t925_c: float | None,
    t850_c: float | None,
    t700_c: float | None,
) -> tuple[float | None, float]:
    """Select strictly above-ground upper-air temperature and standard ISA altitude [m] (PURE_3TIER)."""
    e = float(elev_m)
    ok925 = t925_c is not None and math.isfinite(float(t925_c))
    ok850 = t850_c is not None and math.isfinite(float(t850_c))
    ok700 = t700_c is not None and math.isfinite(float(t700_c))
    if e < V34_TIER_LOW_ELEV_M:
        if ok925:
            return float(t925_c), V34_Z_925_M
        if ok850:
            return float(t850_c), V34_Z_850_M
        if ok700:
            return float(t700_c), V34_Z_700_M
        return None, V34_Z_925_M
    if e < V34_TIER_MID_ELEV_M:
        if ok850:
            return float(t850_c), V34_Z_850_M
        if ok700:
            return float(t700_c), V34_Z_700_M
        return None, V34_Z_850_M
    if ok700:
        return float(t700_c), V34_Z_700_M
    return None, V34_Z_700_M


def v34_compute_ri_b_sfc(
    elev_m: float,
    t_obs_c: float,
    t_upper_c: float | None,
    z_upper_m: float,
    wspd_ms: float | None,
) -> float | None:
    """Surface bulk Richardson number Ri_b = (g / T_K) * max(0, dtheta) * dz / u^2 (inf at calm/missing)."""
    if t_upper_c is None or not math.isfinite(float(t_upper_c)) or not math.isfinite(float(t_obs_c)):
        return None
    dz = max(V34_EPS, float(z_upper_m) - float(elev_m))
    dtheta = max(0.0, (float(t_upper_c) + V34_GAMMA_D * dz) - float(t_obs_c))
    t_k = max(V34_EPS, float(t_obs_c) + V34_T0_K)
    if wspd_ms is None or not math.isfinite(float(wspd_ms)) or float(wspd_ms) <= 0.0:
        return math.inf
    u = float(wspd_ms)
    return float((V34_G_GRAV / t_k) * dtheta * dz / (u * u))


def v34_compute_breakup_feasibility(
    elev_m: float,
    t_obs_c: float,
    t925_c: float | None,
    t850_c: float | None,
    t700_c: float | None,
    wspd_ms: float | None,
) -> float:
    """Dimensionless inversion breakup feasibility 1 / (1 + Ri_b / RI_C) in [0, 1] (0.0 at calm/missing)."""
    t_up, z_up = v34_pure_3tier_layer_select(elev_m, t925_c, t850_c, t700_c)
    ri = v34_compute_ri_b_sfc(elev_m, t_obs_c, t_up, z_up, wspd_ms)
    if ri is None or not math.isfinite(ri):
        return 0.0
    return float(1.0 / (1.0 + ri / V34_RI_C))


def v34_report_has_frozen_or_snow(rec: Mapping[str, Any] | None) -> bool:
    """T1-7 unified frozen/snow detector (`full_metar_16cat.has_frozen` -> `weather_tokens`/`wx_tokens`)."""
    if not isinstance(rec, Mapping):
        return False
    f16 = rec.get("full_metar_16cat") if isinstance(rec.get("full_metar_16cat"), Mapping) else None
    if f16 is not None and "has_frozen" in f16:
        return bool(f16.get("has_frozen"))
    toks = rec.get("weather_tokens")
    if toks is None and isinstance(rec.get("values"), Mapping):
        toks = rec["values"].get("weather_tokens")
    if toks is None and f16 is not None:
        toks = f16.get("wx_tokens")
    if isinstance(toks, str):
        toks = toks.split()
    if not isinstance(toks, Sequence):
        return False
    for tok in toks:
        t = str(tok or "").strip().upper()
        if not t or t.startswith("VC"):
            continue
        if any(code in t for code in V34_FROZEN_OR_SNOW_CODES):
            return True
    return False


def v34_compute_phi24_cap_gate(low_obs_post_s1b: float, breakup_feasibility: float) -> float:
    """T1-2 dimensionless cap-breakup gate: `low_obs_post_s1b / (1 + Ri_b / RI_C)` in [0, 1]."""
    lo = max(0.0, min(1.0, float(low_obs_post_s1b)))
    bf = max(0.0, min(1.0, float(breakup_feasibility)))
    return float(lo * bf)


def v34_compute_solar_sin_pos(solar_elev_deg: float) -> float:
    """Exact astronomical `S_sun = max(0.0, sin(solar_elev_deg))`."""
    return max(0.0, math.sin(float(solar_elev_deg) * V34_DEG_TO_RAD))


def v34_compute_phi28_solar_geom_factor(solar_elev_deg: float, solar_noon_elev_deg: float) -> float:
    """T1-5 continuous zero-threshold geometric factor `1 - sin_pos(el) / max(sin_pos(el_noon), eps)`."""
    s_cur = v34_compute_solar_sin_pos(solar_elev_deg)
    s_noon = v34_compute_solar_sin_pos(solar_noon_elev_deg)
    if s_noon <= V34_EPS:
        return 1.0
    return max(0.0, min(1.0, 1.0 - s_cur / max(s_noon, V34_EPS)))


def v34_compute_density_ratio(elev_m: float) -> float:
    """T3-2 exact ISA thin-air density ratio `rho_air / rho_0 = exp(-max(0, elev_m) / H_SCALE_M)`."""
    return float(math.exp(-max(0.0, float(elev_m)) / V34_H_SCALE_M))


def v34_compute_legendre_rem(rem: float) -> tuple[float, float]:
    """T3-3 orthogonalized Legendre remaining-horizon pair `(rem, rem * (1 - rem))`."""
    r = max(0.0, min(1.0, float(rem)))
    return r, r * (1.0 - r)


@lru_cache(maxsize=24 * 180)
def v35_clear_sky_day_profile_elev(
    lat_deg: float,
    lon_deg: float,
    elev_m: float,
    event_date: str,
    tz_name: str,
) -> tuple[tuple[float, ...], tuple[float, ...], float]:
    """Altitude-corrected sunrise-to-sunset Ineichen clear-sky profile (0 magic literals)."""
    from datetime import timedelta as _td

    d_obj = date.fromisoformat(str(event_date).strip()[:10])
    tz = ZoneInfo(str(tz_name).strip() or "UTC")
    n_sub = 2 + 2 + 2
    ghi_h: list[float] = []
    ghi_sub: list[float] = []
    for hh in range(24):
        acc = 0.0
        dt_base = datetime(d_obj.year, d_obj.month, d_obj.day, hh, 0, tzinfo=tz)
        for mi in range(n_sub):
            dt_loc = dt_base + _td(seconds=int(round((float(mi) + 0.5) * 3600.0 / float(n_sub))))
            csza, e0 = solar_geometry(float(lat_deg), float(lon_deg), dt_loc.astimezone(timezone.utc))
            val = float(clear_sky_ghi_ineichen_elev(csza, e0, float(elev_m)))
            ghi_sub.append(val)
            acc += val
        ghi_h.append(acc / float(n_sub))
    return tuple(ghi_h), tuple(ghi_sub), float(sum(ghi_h))


def v35_analytic_r_rem_solar(ghi_sub: Sequence[float], eff_h_float: float) -> float:
    """Exact analytic remaining clear-sky solar energy fraction R_rem(t; z) in [0, 1] (0 magic)."""
    n_tot = len(ghi_sub)
    total = float(sum(ghi_sub)) if n_tot > 0 else 0.0
    if total <= 1e-12:
        return 0.0
    pos = max(0.0, min(float(n_tot), float(eff_h_float) * (float(n_tot) / 24.0)))
    idx0 = int(math.floor(pos))
    if idx0 >= n_tot:
        return 0.0
    rem_e = float(sum(ghi_sub[idx0:])) - (pos - float(idx0)) * float(ghi_sub[idx0])
    return max(0.0, min(1.0, rem_e / total))


def v35_compute_t4_act_ratio(
    act_orig: float,
    r_rem_solar: float,
    solar_elev_deg: float,
    solar_noon_elev_deg: float,
) -> tuple[float, float]:
    """Exact T4_ZERO_MAGIC_HALF_SOLAR envelope `act_t4 = 0.5*(1 + s_rel)*r_rem_solar` & ratio vs `act_orig`."""
    sin_el = v34_compute_solar_sin_pos(solar_elev_deg)
    sin_noon = max(V34_EPS, math.sin(float(solar_noon_elev_deg) * V34_DEG_TO_RAD))
    s_rel = max(0.0, min(1.0, sin_el / sin_noon))
    r_rem = max(0.0, min(1.0, float(r_rem_solar)))
    act_t4 = 0.5 * (1.0 + s_rel) * r_rem
    act_f = float(act_orig)
    ratio = (act_t4 / act_f) if act_f > V34_EPS else 0.0
    return ratio, act_t4


def v35_apply_t4_abc_transforms(
    phi_29_v34: Sequence[float],
    x_scale_v12_v34: Sequence[float],
    *,
    act_orig: float,
    r_rem_solar: float,
    solar_elev_deg: float,
    solar_noon_elev_deg: float,
) -> tuple[list[float], list[float], float]:
    """Apply exact 0-DOF `T4_ZERO_MAGIC_HALF_SOLAR` + `Arm_ABC_COMBO` onto v34 feature vectors."""
    phi = [float(v) for v in phi_29_v34]
    xsc = [float(v) for v in x_scale_v12_v34]
    r_half, act_t4 = v35_compute_t4_act_ratio(
        act_orig=act_orig,
        r_rem_solar=r_rem_solar,
        solar_elev_deg=solar_elev_deg,
        solar_noon_elev_deg=solar_noon_elev_deg,
    )
    for j in V35_T4_ACTIVE_ACT_PHI_SLOTS:
        phi[j] = phi[j] * r_half
    sin_el = v34_compute_solar_sin_pos(solar_elev_deg)
    phi[16] = phi[16] * (1.0 - sin_el)
    xsc[1] = xsc[1] * sin_el
    phi[9] = max(0.0, phi[9]) * sin_el
    for rj in V34_FULL_SAT_RETIRED_MEAN_SLOTS:
        phi[rj] = 0.0
    return phi, xsc, act_t4


def v36_apply_arm_ef_transforms(
    phi_29_v34: Sequence[float],
    *,
    rh_obs_pct: float | None,
    sw_day_scale: float | None,
) -> list[float]:
    """Apply 0-DOF, 0-magic ``Arm_EF_COMBO`` onto v35 T4+ABC feature vector ``phi_29_v34``.

    - Arm-E (RH^4 saturation gate on precip/wet evaporative cooling ``phi[4]``):
      ``phi[4] *= clip(rh_obs_pct / 100.0, 0.0, 1.0) ** 4`` (neutral fallback ``0.75`` when RH absent).
    - Arm-F (de-double-counted solar-scale normalization on satellite radiation anomaly ``phi[0]``):
      ``phi[0] /= max(sw_day_scale, 0.15)``.
    """
    phi = [float(v) for v in phi_29_v34]
    if rh_obs_pct is not None and math.isfinite(float(rh_obs_pct)):
        rh_f = max(0.0, min(1.0, float(rh_obs_pct) / 100.0))
    else:
        rh_f = V36_ARM_EF_RH_FALLBACK
    r2 = rh_f * rh_f
    phi[4] = phi[4] * (r2 * r2)
    sw_sc = (
        max(float(sw_day_scale), V36_ARM_EF_SW_SCALE_FLOOR)
        if (sw_day_scale is not None and math.isfinite(float(sw_day_scale)) and float(sw_day_scale) > 0.0)
        else 1.0
    )
    phi[0] = phi[0] / sw_sc
    for rj in V34_FULL_SAT_RETIRED_MEAN_SLOTS:
        phi[rj] = 0.0
    return phi


def v34_apply_kalman_stage_a_modulation(
    mu_lk: float,
    sb_base: float,
    rem: float,
    b_hat: float,
    v_hat: float,
    w_beta: float,
    c_nis: float,
    *,
    nis: float = 1.0,
    c_nis_fast: float = 0.0,
) -> tuple[float, float, float]:
    """Apply P2 2D OU drift & two-timescale (cumulative v_hat + transient shock NIS) variance scaling strictly before D3 and Stage-B."""
    r = max(0.0, min(1.0, float(rem)))
    c_n = max(0.0, float(c_nis))
    c_nf = max(0.0, float(c_nis_fast))
    vh = max(float(v_hat), 1e-12)
    log_scale = 0.5 * c_n * math.log(vh)
    if c_nf > 0.0:
        log_scale += 0.5 * c_nf * math.log1p(max(0.0, float(nis) - 1.0))
    nis_scale = math.exp(log_scale)
    mu_out = float(mu_lk) + float(w_beta) * float(b_hat) * r
    sb_out = max(float(sb_base) * nis_scale, 1e-4)
    return float(mu_out), float(sb_out), float(nis_scale)


def _artifact_dims(schema: str) -> tuple[int, int, int, int]:
    caps = resolve_schema_capabilities(schema)
    if caps.is_v12_plus:
        return N_PHYSICS_PARAMS_V12, N_MEAN_FLUX_V12, N_SCALE_FEAT_V12, N_POOL_S3_V11
    if caps.version_num == 11:
        return N_PHYSICS_PARAMS_V11, N_MEAN_FLUX_V11, N_SCALE_FEAT, N_POOL_S3_V11
    if caps.is_v5_plus:
        return N_PHYSICS_PARAMS, N_MEAN_FLUX, N_SCALE_FEAT, N_POOL_PARAMS
    if caps.version_num == 4:
        return N_PHYSICS_PARAMS_V3, N_MEAN_FLUX, N_SCALE_FEAT_V3, N_POOL_PARAMS
    if caps.version_num == 3:
        return N_PHYSICS_PARAMS_V3, N_MEAN_FLUX, N_SCALE_FEAT_V3, N_POOL_PARAMS_V3
    if caps.version_num == 2:
        return N_PHYSICS_PARAMS_V2, N_MEAN_FLUX_V2, N_SCALE_FEAT_V2, N_POOL_PARAMS_V3
    if caps.version_num == 1:
        return N_PHYSICS_PARAMS_V1, N_MEAN_FLUX_V1, N_SCALE_FEAT_V1, N_POOL_PARAMS_V3
    raise ContractError("seb_p1_artifact_schema_invalid")


def validate_artifact(
    doc: Mapping[str, Any],
    *,
    expected_sha256: str | None = None,
    strict_dual_mode_stage_a: bool = False,
) -> dict[str, Any]:
    """Fail-closed validation of a sealed SEB-Bayes P1 parameter artifact (v29..v11, or v9..v1)."""
    if not isinstance(doc, Mapping) or doc.get("schema") not in SUPPORTED_ARTIFACT_SCHEMAS:
        raise ContractError("seb_p1_artifact_schema_invalid")
    caps = resolve_schema_capabilities(doc)
    art_schema = caps.schema
    eff_strict_dual = bool(strict_dual_mode_stage_a or caps.strict_dual_mode_stage_a)
    req_phys_dim, _, _, req_pool_dim = _artifact_dims(art_schema)
    digest = doc.get("content_sha256")
    if not isinstance(digest, str) or len(digest) != 64:
        raise ContractError("seb_p1_artifact_digest_missing")
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    if content_sha256(body) != digest:
        raise ContractError("seb_p1_artifact_digest_mismatch")
    if expected_sha256 is not None and digest != expected_sha256:
        raise ContractError("seb_p1_artifact_digest_pinned_mismatch")

    if caps.is_v11_plus:
        if caps.is_v12_plus:
            if "continuous_obs_clock" in doc and not isinstance(doc.get("continuous_obs_clock"), bool):
                raise ContractError("seb_p1_artifact_continuous_obs_clock_invalid")
            expected_shape_agg = (
                V36_SHAPE_AGGREGATION_MODE
                if caps.is_v36_plus
                else (V35_SHAPE_AGGREGATION_MODE if caps.is_v35_plus else V27_SHAPE_AGGREGATION_MODE)
            )
            if caps.is_v27_plus and doc.get("shape_aggregation_mode") != expected_shape_agg:
                raise ContractError(
                    "seb_p1_artifact_v36_shape_aggregation_mode_invalid"
                    if caps.is_v36_plus
                    else (
                        "seb_p1_artifact_v35_shape_aggregation_mode_invalid"
                        if caps.is_v35_plus
                        else "seb_p1_artifact_v27_shape_aggregation_mode_invalid"
                    )
                )
            expected_sb_mode = V32_STAGE_B_POOLING_MODE if caps.is_v32_plus else V28_STAGE_B_POOLING_MODE
            if caps.is_v28_plus and doc.get("stage_b_pooling_mode") != expected_sb_mode:
                raise ContractError(
                    "seb_p1_artifact_v32_stage_b_pooling_mode_invalid"
                    if caps.is_v32_plus
                    else "seb_p1_artifact_v28_stage_b_pooling_mode_invalid"
                )
            if caps.is_v29_plus:
                if doc.get("boxcar_mode") != V29_BOXCAR_MODE:
                    raise ContractError("seb_p1_artifact_v29_boxcar_mode_invalid")
                expected_fp = (
                    V36_FEATURE_PROFILE
                    if caps.is_v36_plus
                    else (
                        V35_FEATURE_PROFILE
                        if caps.is_v35_plus
                        else (
                            V31_FEATURE_PROFILE
                            if caps.is_v31_plus
                            else (V30_FEATURE_PROFILE if caps.is_v30_plus else V29_FEATURE_PROFILE)
                        )
                    )
                )
                if doc.get("feature_profile") != expected_fp:
                    raise ContractError(
                        "seb_p1_artifact_v36_feature_profile_invalid"
                        if caps.is_v36_plus
                        else (
                            "seb_p1_artifact_v35_feature_profile_invalid"
                            if caps.is_v35_plus
                            else (
                                "seb_p1_artifact_v31_feature_profile_invalid"
                                if caps.is_v31_plus
                                else (
                                    "seb_p1_artifact_v30_feature_profile_invalid"
                                    if caps.is_v30_plus
                                    else "seb_p1_artifact_v29_feature_profile_invalid"
                                )
                            )
                        )
                    )
                if "dof_ledger" in doc:
                    dl = doc.get("dof_ledger")
                    if caps.is_v34_plus:
                        if (
                            not isinstance(dl, Mapping)
                            or int(dl.get("stage_a_unique_96ss") or 0) != V34_EXPECTED_STAGE_A_DOF
                            or int(dl.get("extra_paradigm_dof") or 0) != V34_EXPECTED_EXTRA_PARADIGM_DOF
                            or int(dl.get("total_dof") or 0) != V34_EXPECTED_TOTAL_DOF
                        ):
                            raise ContractError("seb_p1_artifact_v34_dof_ledger_invalid")
                    elif not isinstance(dl, Mapping) or int(dl.get("total_stage_a_dof") or 0) != V29_EXPECTED_STAGE_A_DOF:
                        raise ContractError("seb_p1_artifact_v29_dof_ledger_invalid")
                if caps.is_v34_plus:
                    if doc.get("stage_a_physics_schema") not in SUPPORTED_STAGE_A_PHYSICS_SCHEMAS:
                        raise ContractError("seb_p1_artifact_v34_stage_a_schema_invalid")
                    if "magic_count_true" in doc and int(doc.get("magic_count_true") or 0) > V34_MAGIC_BUDGET_CAP:
                        raise ContractError("seb_p1_artifact_v34_magic_budget_exceeded")
            a2f = doc.get("a2floor_params")
            if isinstance(a2f, Mapping):
                eps_t = _finite_float(a2f.get("eps_tail", P12_EPS_TAIL), "seb_p1_artifact_a2floor_nonfinite")
                sig_t = _finite_float(a2f.get("sigma_tail_c", P12_SIGMA_TAIL_C), "seb_p1_artifact_a2floor_nonfinite")
                nu_t = _finite_float(a2f.get("nu_tail", P12_NU_TAIL), "seb_p1_artifact_a2floor_nonfinite")
                if not (0.0 <= eps_t <= 0.25 and 0.1 <= sig_t <= 10.0 and 1.5 <= nu_t <= 50.0):
                    raise ContractError("seb_p1_artifact_a2floor_range_invalid")
        modes = doc.get("modes")
        if not isinstance(modes, Mapping):
            raise ContractError("seb_p1_artifact_modes_invalid")
        for mode_name in EVIDENCE_MODES:
            m = modes.get(mode_name)
            if not isinstance(m, Mapping):
                raise ContractError(f"seb_p1_artifact_mode_missing:{mode_name}")
            # Strictly forbid legacy 363-param Stage-B overrides & gearbox in v11+ (T8)
            for forbidden in ("rho_gearbox_params", "pooling_climate_overrides", "pooling_station_overrides"):
                if forbidden in m and m.get(forbidden):
                    raise ContractError(f"seb_p1_artifact_v11_forbids:{forbidden}:{mode_name}")
            phys = m.get("physics_by_station_season")
            if not isinstance(phys, Mapping) or not phys:
                raise ContractError(f"seb_p1_artifact_physics_empty:{mode_name}")
            for sk, pvec in phys.items():
                if not isinstance(pvec, Sequence) or len(pvec) != req_phys_dim:
                    raise ContractError(f"seb_p1_artifact_phys_dim:{mode_name}:{sk}")
                for v in pvec:
                    _finite_float(v, f"seb_p1_artifact_phys_nonfinite:{mode_name}:{sk}")
            mix_par = m.get("mixture_params")
            if isinstance(mix_par, (str, bytes)) or not isinstance(mix_par, Sequence) or len(mix_par) != N_MIXTURE_PARAMS_V11:
                raise ContractError(f"seb_p1_artifact_mix_dim:{mode_name}")
            mix_f = [_finite_float(v, f"seb_p1_artifact_mix_nonfinite:{mode_name}") for v in mix_par]
            if caps.is_v29_plus:
                if (
                    abs(mix_f[0] - V29_RETIRED_STATE2_MIXTURE_PARAMS[0]) > 1e-9
                    or any(abs(mix_f[i]) > 1e-9 for i in (1, 2, 3))
                ):
                    raise ContractError(f"seb_p1_artifact_v29_state2_not_retired:{mode_name}")
            elif caps.version_num == 11 or caps.is_v24_plus or (caps.is_v21_plus and mode_name == "FULL_SAT"):
                if mix_f[1] < -1e-9 or mix_f[2] < -1e-9 or mix_f[3] < -1e-9:
                    raise ContractError(f"seb_p1_artifact_mix_sign_invalid:{mode_name}")
            else:
                if not (-1.5 <= mix_f[1] <= 3.0) or mix_f[2] < -1e-9 or mix_f[3] < -1e-9:
                    raise ContractError(f"seb_p1_artifact_mix_sign_invalid:{mode_name}")
            if caps.is_v21_plus:
                adv_par = m.get("adv_mixture_params")
                if mode_name == "FULL_SAT" or caps.is_v24_plus or adv_par is not None:
                    if isinstance(adv_par, (str, bytes)) or not isinstance(adv_par, Sequence) or len(adv_par) != N_ADV_MIXTURE_PARAMS_V21:
                        raise ContractError(f"seb_p1_artifact_adv_mix_dim:{mode_name}")
                    adv_f = [_finite_float(v, f"seb_p1_artifact_adv_mix_nonfinite:{mode_name}") for v in adv_par]
                    if not (-6.0 <= adv_f[0] <= 4.0) or adv_f[1] < -1e-9 or adv_f[2] < -1e-9 or adv_f[2] > 3.0:
                        raise ContractError(f"seb_p1_artifact_adv_mix_sign_invalid:{mode_name}")
            s_cal = m.get("s_cal_oof_3")
            if isinstance(s_cal, (str, bytes)) or not isinstance(s_cal, Sequence) or len(s_cal) != N_SEB_SCAL_V11:
                raise ContractError(f"seb_p1_artifact_scal_dim:{mode_name}")
            for sv in s_cal:
                if abs(_finite_float(sv, f"seb_p1_artifact_scal_nonfinite:{mode_name}")) > 5.0:
                    raise ContractError(f"seb_p1_artifact_scal_range:{mode_name}")
            if "m4_rho_damp_kappa" in m:
                kap_v = _finite_float(m.get("m4_rho_damp_kappa"), f"seb_p1_artifact_m4_kappa_nonfinite:{mode_name}")
                if not (0.0 <= kap_v <= M4_RHO_DAMP_KAPPA_MAX + 1e-9):
                    raise ContractError(f"seb_p1_artifact_m4_kappa_range:{mode_name}")
            s3_eta = m.get("pooling_s3_global")
            if isinstance(s3_eta, (str, bytes)) or not isinstance(s3_eta, Sequence) or len(s3_eta) != N_POOL_S3_V11:
                raise ContractError(f"seb_p1_artifact_s3_dim:{mode_name}")
            s3_f = [_finite_float(v, f"seb_p1_artifact_s3_nonfinite:{mode_name}") for v in s3_eta]
            if s3_f[3] < -1e-9 or s3_f[8] < -1e-9:
                raise ContractError(f"seb_p1_artifact_s3_sign_invalid:{mode_name}")
            if caps.ortho_h2p_stage_b and s3_f[2] < -1e-9:
                raise ContractError(f"seb_p1_artifact_v28_s3_h2p_sign_invalid:{mode_name}")
            if caps.is_v23_plus and any(float(s3_f[pi]) != 0.0 for pi in caps.retired_pool_slots):
                raise ContractError(f"seb_p1_artifact_v23_frozen_pool_slot_nonzero:{mode_name}")
            if caps.is_v32_plus:
                if "enable_d3" in doc and not isinstance(doc.get("enable_d3"), bool):
                    raise ContractError("seb_p1_artifact_v32_enable_d3_invalid")
                d3_doc = m.get("d3_temp_params")
                if not isinstance(d3_doc, Mapping) or not isinstance(d3_doc.get("params"), Sequence) or len(d3_doc["params"]) != 3:
                    raise ContractError(f"seb_p1_artifact_v32_d3_params_invalid:{mode_name}")
                for dv in d3_doc["params"]:
                    if abs(_finite_float(dv, f"seb_p1_artifact_v32_d3_nonfinite:{mode_name}")) > 2.5:
                        raise ContractError(f"seb_p1_artifact_v32_d3_range:{mode_name}")
                cn_v = _finite_float(d3_doc.get("c_nar", V32_D3_CNAR_DEFAULT), f"seb_p1_artifact_v32_cnar_nonfinite:{mode_name}")
                if not (0.0 <= cn_v <= 5.0):
                    raise ContractError(f"seb_p1_artifact_v32_cnar_range:{mode_name}")
                if "pooling_s3_global_no_d3" in m:
                    s3_nd = m["pooling_s3_global_no_d3"]
                    if isinstance(s3_nd, (str, bytes)) or not isinstance(s3_nd, Sequence) or len(s3_nd) != N_POOL_S3_V11:
                        raise ContractError(f"seb_p1_artifact_v32_s3_nod3_dim:{mode_name}")
            if caps.is_v32_1_plus or ("v32_1_stage_a_physics" in m and m.get("v32_1_stage_a_physics") is not None):
                v32_1_p = m.get("v32_1_stage_a_physics")
                if not isinstance(v32_1_p, Mapping):
                    raise ContractError(f"seb_p1_artifact_v32_1_physics_invalid:{mode_name}")
                ka_v = _finite_float(v32_1_p.get("h1_cold_k_air", 0.0), f"seb_p1_artifact_v32_1_k_air_nonfinite:{mode_name}")
                pv_v = _finite_float(v32_1_p.get("h1_cold_pivot_c", V32_1_H1_COLD_PIVOT_C), f"seb_p1_artifact_v32_1_piv_nonfinite:{mode_name}")
                kp_v = _finite_float(v32_1_p.get("a2b_peclet_k", 0.0), f"seb_p1_artifact_v32_1_k_pec_nonfinite:{mode_name}")
                elo_v = _finite_float(v32_1_p.get("elev_blend_lo_m", V32_1_ELEV_BLEND_LO_M), f"seb_p1_artifact_v32_1_elo_nonfinite:{mode_name}")
                esp_v = _finite_float(v32_1_p.get("elev_blend_span_m", V32_1_ELEV_BLEND_SPAN_M), f"seb_p1_artifact_v32_1_esp_nonfinite:{mode_name}")
                woff_v = _finite_float(v32_1_p.get("peclet_wspd_offset_ms", V32_1_PECLET_WSPD_OFFSET_MS), f"seb_p1_artifact_v32_1_woff_nonfinite:{mode_name}")
                wcf_v = _finite_float(v32_1_p.get("peclet_wspd_coef", V32_1_PECLET_WSPD_COEF), f"seb_p1_artifact_v32_1_wcf_nonfinite:{mode_name}")
                if not (0.0 <= ka_v <= 5.0 and 0.0 <= pv_v <= 10.0 and 0.0 <= kp_v <= 5.0 and 0.0 <= elo_v <= 3000.0 and 100.0 <= esp_v <= 5000.0 and 0.0 <= woff_v <= 20.0 and 0.0 <= wcf_v <= 2.0):
                    raise ContractError(f"seb_p1_artifact_v32_1_physics_range:{mode_name}")
            mode_sa_schema = resolve_mode_stage_a_physics_schema(doc, mode_name)
            if mode_sa_schema == STAGE_A_PHYSICS_SCHEMA_V34:
                p2_p = m.get("v34_0_p2_kalman_params") if isinstance(m.get("v34_0_p2_kalman_params"), Mapping) else doc.get("v34_0_p2_kalman_params")
                if not isinstance(p2_p, Mapping):
                    raise ContractError(f"seb_p1_artifact_v34_kalman_params_missing:{mode_name}")
                lam_v = _finite_float(p2_p.get("lam"), f"seb_p1_artifact_v34_lam_nonfinite:{mode_name}")
                kap_v = _finite_float(p2_p.get("kap"), f"seb_p1_artifact_v34_kap_nonfinite:{mode_name}")
                sbet_v = _finite_float(p2_p.get("s_bet"), f"seb_p1_artifact_v34_sbet_nonfinite:{mode_name}")
                robs_v = _finite_float(p2_p.get("r_obs"), f"seb_p1_artifact_v34_robs_nonfinite:{mode_name}")
                _finite_float(p2_p.get("w_beta"), f"seb_p1_artifact_v34_wbeta_nonfinite:{mode_name}")
                cnis_v = _finite_float(p2_p.get("c_nis"), f"seb_p1_artifact_v34_cnis_nonfinite:{mode_name}")
                cnis_fast_v = _finite_float(p2_p.get("c_nis_fast", 0.0), f"seb_p1_artifact_v34_cnis_fast_nonfinite:{mode_name}")
                nu0_v = _finite_float(p2_p.get("prior_nis_df", 2.0), f"seb_p1_artifact_v34_nu0_nonfinite:{mode_name}")
                if not (lam_v > 0.0 and kap_v > 0.0 and sbet_v > 0.0 and robs_v > 0.0 and cnis_v >= 0.0 and cnis_fast_v >= 0.0 and nu0_v > 0.0):
                    raise ContractError(f"seb_p1_artifact_v34_kalman_params_range:{mode_name}")
        if caps.is_v15_plus:
            expected_retired = (
                list(V22_RETIRED_MEAN_SLOTS)
                if caps.is_v22_plus
                else list(V19_RETIRED_MEAN_SLOTS)
                if caps.is_v19_plus
                else list(V18_RETIRED_MEAN_SLOTS)
                if caps.version_num == 18
                else list(V15_RETIRED_MEAN_SLOTS)
            )
            if list(doc.get("retired_mean_slots") or []) != expected_retired:
                raise ContractError("seb_p1_artifact_v15_retired_slots_invalid")
            from . import stage_a_v36_4_ortho_operators as _v36_4_ortho
            _v36_4_cfg_val = _v36_4_ortho.get_v36_4_ortho_cfg(doc)
            _v36_4_react_set = set(_v36_4_ortho.v36_4_reactivated_mean_bounds(_v36_4_cfg_val).keys())
            _v36_7_react_scale_set = set(
                getattr(_v36_4_ortho, "v36_7_reactivated_scale_bounds", lambda _c: {})(_v36_4_cfg_val).keys()
            )
            if caps.is_v22_plus:
                if list(doc.get("retired_scale_slots") or []) != list(caps.retired_scale_slots):
                    raise ContractError("seb_p1_artifact_v22_retired_scale_slots_invalid")
                if caps.is_v23_plus and list(doc.get("retired_pool_slots") or []) != list(caps.retired_pool_slots):
                    raise ContractError("seb_p1_artifact_v23_retired_pool_slots_invalid")
                if _v36_4_cfg_val is not None:
                    _sv_rep = _v36_4_ortho.validate_v36_4_sign_hygiene(doc)
                    if not _sv_rep["ok"]:
                        raise ContractError(f"seb_p1_artifact_v36_4_sign_violation:{_sv_rep['samples']}")
                else:
                    sign_bad = v22_mean_sign_violations(doc, dual_mode_v22=eff_strict_dual)
                    if sign_bad:
                        raise ContractError(f"seb_p1_artifact_v22_mean_sign_violation:{len(sign_bad)}:{sign_bad[0]}")
                scale_bad = v22_scale_sign_violations(doc, modes=(EVIDENCE_MODES if eff_strict_dual else None))
                if scale_bad:
                    raise ContractError(f"seb_p1_artifact_v22_scale_sign_violation:{len(scale_bad)}:{scale_bad[0]}")
            else:
                sign_bad = v19_sign_violations(doc) if caps.is_v19_plus else v15_sign_violations(doc)
                if sign_bad:
                    raise ContractError(f"seb_p1_artifact_v15_sign_violation:{len(sign_bad)}:{sign_bad[0]}")
            for mode_name in EVIDENCE_MODES:
                m = modes[mode_name]
                if caps.is_v19_plus and (mode_name == "FULL_SAT" or eff_strict_dual):
                    frozen = list(V19_RETIRED_MEAN_SLOTS) + (list(METAR_ONLY_SAT_MEAN_SLOTS) if mode_name == "METAR_ONLY_NO_SAT" else [])
                elif caps.version_num == 18 and mode_name == "FULL_SAT":
                    frozen = list(V18_RETIRED_MEAN_SLOTS)
                else:
                    frozen = list(V15_RETIRED_MEAN_SLOTS) + ([0, 1] if mode_name == "METAR_ONLY_NO_SAT" else [])
                for key, vec in [("fleet", m.get("physics_fleet"))] + list(m["physics_by_station_season"].items()):
                    if isinstance(vec, (str, bytes)) or not isinstance(vec, Sequence) or len(vec) != req_phys_dim:
                        raise ContractError(f"seb_p1_artifact_phys_dim:{mode_name}:{key}")
                    if caps.is_v22_plus and float(vec[1]) < -1e-9:
                        raise ContractError(f"seb_p1_artifact_a1_sign_invalid:{mode_name}:{key}")
                    if any(float(vec[4 + j]) != 0.0 for j in frozen if j not in _v36_4_react_set):
                        raise ContractError(f"seb_p1_artifact_v15_frozen_slot_nonzero:{mode_name}:{key}")
                    if caps.is_v22_plus and (mode_name == "FULL_SAT" or eff_strict_dual) and any(float(vec[33 + k]) != 0.0 for k in caps.retired_scale_slots):
                        raise ContractError(f"seb_p1_artifact_v22_frozen_scale_slot_nonzero:{mode_name}:{key}")
                    if resolve_mode_stage_a_physics_schema(doc, mode_name) == STAGE_A_PHYSICS_SCHEMA_V34:
                        if any(float(vec[4 + j]) != 0.0 for j in V34_FULL_SAT_RETIRED_MEAN_SLOTS if j not in _v36_4_react_set):
                            raise ContractError(f"seb_p1_artifact_v34_frozen_mean_slot_nonzero:{mode_name}:{key}")
                        if any(float(vec[33 + k]) != 0.0 for k in V34_FULL_SAT_RETIRED_SCALE_SLOTS if k not in _v36_7_react_scale_set):
                            raise ContractError(f"seb_p1_artifact_v34_frozen_scale_slot_nonzero:{mode_name}:{key}")
        if eff_strict_dual and _v36_4_cfg_val is None:
            dual_bad = stage_a_dual_mode_sign_violations(doc)
            if dual_bad:
                raise ContractError(f"seb_p1_artifact_dual_mode_stage_a_violation:{len(dual_bad)}:{dual_bad[0]}")
        if doc.get("stage_b_v2_params") is not None or doc.get("stage_b_v2") is not None:
            extract_stage_b_v2_params(doc)
        return dict(doc)

    if art_schema in {ARTIFACT_SCHEMA, ARTIFACT_SCHEMA_V10, ARTIFACT_SCHEMA_V8, ARTIFACT_SCHEMA_V7, ARTIFACT_SCHEMA_V6, ARTIFACT_SCHEMA_V5, ARTIFACT_SCHEMA_V4}:
        st_cgs = doc.get("station_climate_groups")
        if not isinstance(st_cgs, Mapping) or not st_cgs:
            raise ContractError("seb_p1_artifact_climate_groups_missing")

    modes = doc.get("modes")
    if not isinstance(modes, Mapping):
        raise ContractError("seb_p1_artifact_modes_invalid")
    for mode_name in EVIDENCE_MODES:
        m = modes.get(mode_name)
        if not isinstance(m, Mapping):
            raise ContractError(f"seb_p1_artifact_mode_missing:{mode_name}")
        phys = m.get("physics_by_station_season")
        pool_fl = m.get("pooling_fleet")
        if not isinstance(phys, Mapping) or not phys:
            raise ContractError(f"seb_p1_artifact_physics_empty:{mode_name}")
        for sk, pvec in phys.items():
            if not isinstance(pvec, Sequence) or len(pvec) != req_phys_dim:
                raise ContractError(f"seb_p1_artifact_phys_dim:{mode_name}:{sk}")
        if not isinstance(pool_fl, Mapping) or set(pool_fl.keys()) != set(PHASE_KEYS):
            raise ContractError(f"seb_p1_artifact_pooling_invalid:{mode_name}")
        for pk in PHASE_KEYS:
            vec = pool_fl[pk]
            if not isinstance(vec, Sequence) or len(vec) != req_pool_dim:
                raise ContractError(f"seb_p1_artifact_pool_dim:{mode_name}:{pk}")
            for v in vec:
                _finite_float(v, f"seb_p1_artifact_pool_nonfinite:{mode_name}:{pk}")
        if art_schema == ARTIFACT_SCHEMA_V8:
            gear_vec = m.get("rho_gearbox_params")
            if isinstance(gear_vec, (str, bytes)) or not isinstance(gear_vec, Sequence) or len(gear_vec) != N_RHO_GEARBOX_PARAMS:
                raise ContractError(f"seb_p1_artifact_gearbox_dim:{mode_name}")
            for gv in gear_vec:
                gvf = _finite_float(gv, f"seb_p1_artifact_gearbox_nonfinite:{mode_name}")
                if abs(gvf) > 15.0:
                    raise ContractError(f"seb_p1_artifact_gearbox_range:{mode_name}")
        if art_schema in {ARTIFACT_SCHEMA, ARTIFACT_SCHEMA_V10}:
            if "rho_gearbox_params" in m:
                raise ContractError(f"seb_p1_artifact_v9_forbids_gearbox:{mode_name}")
            seb_cal = m.get("seb_standalone_calibration")
            if not isinstance(seb_cal, Mapping) or set(seb_cal.keys()) != set(PHASE_KEYS):
                raise ContractError(f"seb_p1_artifact_seb_cal_invalid:{mode_name}")
            req_seb_cal = N_SEB_CAL_PARAMS_V10 if art_schema == ARTIFACT_SCHEMA_V10 else N_SEB_CAL_PARAMS
            for pk in PHASE_KEYS:
                cvec = seb_cal[pk]
                if isinstance(cvec, (str, bytes)) or not isinstance(cvec, Sequence) or len(cvec) != req_seb_cal:
                    raise ContractError(f"seb_p1_artifact_seb_cal_dim:{mode_name}:{pk}")
                for cv in cvec:
                    cvf = _finite_float(cv, f"seb_p1_artifact_seb_cal_nonfinite:{mode_name}:{pk}")
                    if abs(cvf) > 10.0:
                        raise ContractError(f"seb_p1_artifact_seb_cal_range:{mode_name}:{pk}")
        for ov_field in ("pooling_climate_overrides", "pooling_station_overrides"):
            ov_map = m.get(ov_field)
            if ov_map is None:
                continue
            if not isinstance(ov_map, Mapping):
                raise ContractError(f"seb_p1_artifact_{ov_field}_invalid:{mode_name}")
            for ov_key, ph_map in ov_map.items():
                if not isinstance(ph_map, Mapping):
                    raise ContractError(f"seb_p1_artifact_{ov_field}_invalid:{mode_name}:{ov_key}")
                for pk, vec in ph_map.items():
                    if pk not in PHASE_KEYS or not isinstance(vec, Sequence) or len(vec) != req_pool_dim:
                        raise ContractError(f"seb_p1_artifact_{ov_field}_dim:{mode_name}:{ov_key}:{pk}")
                    for v in vec:
                        _finite_float(v, f"seb_p1_artifact_{ov_field}_nonfinite:{mode_name}:{ov_key}:{pk}")
    return dict(doc)


def extract_stage_b_v2_params(artifact: Mapping[str, Any]) -> dict[str, Any] | None:
    """Validate and extract Stage-B v2 bidirectional fusion parameters from an artifact.

    Supports both sealed `stage_b_v2_params` and `stage_b_v2` keys. Returns `None` when
    absent, explicitly disabled (`enabled=False`), or all active gates are zero (identity
    nesting), guaranteeing 100% bit-for-bit Stage-B v1 backward compatibility on legacy
    `v36`/`v34`/`v32` artifacts.
    """
    raw = artifact.get("stage_b_v2_params")
    if raw is None:
        raw = artifact.get("stage_b_v2")
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ContractError("seb_p1_stage_b_v2_params_invalid")
    if raw.get("enabled") is False:
        return None

    kappa_prec = _finite_float(raw.get("kappa_prec", 0.0), "seb_p1_stage_b_v2_kappa_prec_nonfinite")
    beta_prec = _finite_float(raw.get("beta_prec", 0.0), "seb_p1_stage_b_v2_beta_prec_nonfinite")
    q_prec = _finite_float(raw.get("q_prec", STAGE_B_V2_DEFAULT_Q_PREC), "seb_p1_stage_b_v2_q_prec_nonfinite")
    alpha_decay = _finite_float(raw.get("alpha_decay", 0.0), "seb_p1_stage_b_v2_alpha_decay_nonfinite")
    p_tau = _finite_float(raw.get("p_tau", STAGE_B_V2_DEFAULT_P_TAU), "seb_p1_stage_b_v2_p_tau_nonfinite")
    default_ctm = STAGE_B_V2_DEFAULT_CTEMP_MIS if alpha_decay > 0.0 else 0.0
    c_temp_mis = _finite_float(raw.get("c_temp_mis", default_ctm), "seb_p1_stage_b_v2_ctemp_mis_nonfinite")
    mismatch_source = str(raw.get("mismatch_source", STAGE_B_V2_REQUIRED_MISMATCH_SOURCE))
    sigma_joint_floor_c = _finite_float(
        raw.get("sigma_joint_floor_c", STAGE_B_V2_SIGMA_JOINT_FLOOR_C),
        "seb_p1_stage_b_v2_sigma_joint_floor_nonfinite",
    )
    gamma_p0 = _finite_float(
        raw.get("gamma_p0", STAGE_B_V2_GAMMA_DEFAULT),
        "seb_p1_stage_b_v2_gamma_p0_nonfinite",
    )
    gamma_pseb = _finite_float(
        raw.get("gamma_pseb", STAGE_B_V2_GAMMA_DEFAULT),
        "seb_p1_stage_b_v2_gamma_pseb_nonfinite",
    )

    if mismatch_source != STAGE_B_V2_REQUIRED_MISMATCH_SOURCE:
        raise ContractError(f"seb_p1_stage_b_v2_mismatch_source_invalid:{mismatch_source}")
    if not (0.0 <= kappa_prec <= STAGE_B_V2_KAPPA_PREC_MAX):
        raise ContractError(f"seb_p1_stage_b_v2_kappa_prec_range:{kappa_prec}")
    if not (0.0 <= beta_prec <= STAGE_B_V2_BETA_PREC_MAX):
        raise ContractError(f"seb_p1_stage_b_v2_beta_prec_range:{beta_prec}")
    if not (STAGE_B_V2_Q_PREC_LO <= q_prec <= STAGE_B_V2_Q_PREC_HI):
        raise ContractError(f"seb_p1_stage_b_v2_q_prec_range:{q_prec}")
    if not (0.0 <= alpha_decay <= STAGE_B_V2_ALPHA_DECAY_MAX):
        raise ContractError(f"seb_p1_stage_b_v2_alpha_decay_range:{alpha_decay}")
    if not (STAGE_B_V2_P_TAU_LO <= p_tau <= STAGE_B_V2_P_TAU_HI):
        raise ContractError(f"seb_p1_stage_b_v2_p_tau_range:{p_tau}")
    if not (0.0 <= c_temp_mis <= STAGE_B_V2_CTEMP_MIS_MAX):
        raise ContractError(f"seb_p1_stage_b_v2_ctemp_mis_range:{c_temp_mis}")
    if sigma_joint_floor_c <= 0.0:
        raise ContractError(f"seb_p1_stage_b_v2_sigma_joint_floor_range:{sigma_joint_floor_c}")
    if not (STAGE_B_V2_GAMMA_LO <= gamma_p0 <= STAGE_B_V2_GAMMA_HI):
        raise ContractError(f"seb_p1_stage_b_v2_gamma_p0_range:{gamma_p0}")
    if not (STAGE_B_V2_GAMMA_LO <= gamma_pseb <= STAGE_B_V2_GAMMA_HI):
        raise ContractError(f"seb_p1_stage_b_v2_gamma_pseb_range:{gamma_pseb}")

    if (
        kappa_prec == 0.0
        and beta_prec == 0.0
        and alpha_decay == 0.0
        and gamma_p0 == STAGE_B_V2_GAMMA_DEFAULT
        and gamma_pseb == STAGE_B_V2_GAMMA_DEFAULT
    ):
        return None
    return {
        "kappa_prec": kappa_prec,
        "beta_prec": beta_prec,
        "q_prec": q_prec,
        "alpha_decay": alpha_decay,
        "p_tau": p_tau,
        "c_temp_mis": c_temp_mis,
        "mismatch_source": mismatch_source,
        "sigma_joint_floor_c": sigma_joint_floor_c,
        "gamma_p0": gamma_p0,
        "gamma_pseb": gamma_pseb,
    }


def _infer_stage_b_v2_serial_pchip_frame(
    *,
    sb_pchip: Any,
    x0: float,
    dx: float,
    w_bin: float,
    F_u_1d: np.ndarray,
    shi_raw: np.ndarray,
    p0_L_1d: np.ndarray,
    mu0_L: float,
    sig0_L: float,
    k_cnt: int,
    live_mask_1d: np.ndarray,
    b0: int,
    n_live: int,
    tau: float,
    g_pk: float,
    s3: Sequence[float],
    stage_b_v2_params: Mapping[str, Any],
    d3_params: Mapping[str, Any] | None = None,
    s_nar: float = 0.0,
    s_ent: float = 0.0,
    floor: float = PROBABILITY_FLOOR,
) -> dict[str, Any]:
    """Single-frame Stage-B v2 bidirectional precision-restoration & mismatch-decay PCHIP fusion."""
    x0_a = np.array([float(x0)], dtype=np.float64)
    dx_a = np.array([float(dx)], dtype=np.float64)
    wb_a = np.array([float(w_bin)], dtype=np.float64)
    F_a = np.maximum.accumulate(np.clip(np.asarray(F_u_1d, dtype=np.float64)[None, :], 0.0, 1.0), axis=1)
    shi_a = np.asarray(shi_raw, dtype=np.float64)[None, :]
    p0_a = np.asarray(p0_L_1d, dtype=np.float64)[None, :]
    lm_a = np.asarray(live_mask_1d, dtype=bool)[None, :]
    kc_a = np.array([int(k_cnt)], dtype=np.int64)
    b0_a = np.array([int(b0)], dtype=np.int64)
    nl_a = np.array([int(n_live)], dtype=np.int64)
    tv_a = np.array([float(tau)], dtype=np.float64)
    gpk_a = np.array([float(g_pk)], dtype=np.float64)
    m0_a = np.array([float(mu0_L)], dtype=np.float64)
    s0_a = np.array([float(sig0_L)], dtype=np.float64)

    if d3_params is not None and isinstance(d3_params.get("params"), Sequence):
        t_vec = [float(v) for v in d3_params["params"]]
        c_nar = float(d3_params.get("c_nar", sb_pchip.D3_CNAR_DEFAULT))
        F_cal, mu_cal, sig_cal, inv_t_eff = sb_pchip.apply_d3_temp_fine_cdf_narrow(
            x0_a, dx_a, F_a, wb_a, t_vec, tv_a, c_nar=c_nar,
        )
    else:
        _, _, mu_cal, sig_cal = sb_pchip.fine_cdf_to_density_mean_sd(x0_a, dx_a, F_a)
        F_cal = F_a
        inv_t_eff = np.ones(1, dtype=np.float64)

    slopes_cal = sb_pchip.pchip_precompute_slopes(F_cal)
    ps_unsh = sb_pchip.extract_market_pseb_from_cdf(
        x0_a, dx_a, F_cal, shi_a, kc_a, lm_a, b0_a, nl_a, floor=0.0, slopes=slopes_cal,
    )
    p_seb_cal = sb_pchip.apply_floor_live(ps_unsh, lm_a, nl_a, floor=floor)

    # Canonical bucket midpoints reconstructed from right edges & bin width
    mid = np.zeros((1, int(k_cnt)), dtype=np.float64)
    mid[0, 0] = shi_a[0, 0] - 0.5 * wb_a[0]
    if k_cnt > 1:
        mid[0, 1:] = 0.5 * (shi_a[0, :-1] + shi_a[0, 1:])
        mid[0, k_cnt - 1] = shi_a[0, k_cnt - 2] + 0.5 * wb_a[0]
    e_pseb_live = float(np.sum(np.where(lm_a[0], ps_unsh[0], 0.0) * mid[0]))

    tv_cl = max(0.0, min(1.0, float(tau)))
    rem_v = max(0.0, 1.0 - float(tau))
    s0_v = max(float(sig0_L), 0.0)
    ss_v = max(float(sig_cal[0]), 0.0)
    s0_fl = max(s0_v, STAGE_B_V2_SIG0_FLOOR_C)
    ss_fl = max(ss_v, STAGE_B_V2_SIG0_FLOOR_C)

    ls0 = max(
        STAGE_B_V2_LOG_SIG0_LO,
        min(STAGE_B_V2_LOG_SIG0_HI, math.log(s0_fl / STAGE_B_V2_SIG0_REF_C)),
    )
    diff_live = float(mu_cal[0]) - float(mu0_L)
    dis_f = min(STAGE_B_V2_DIS_CAP_C, abs(diff_live))
    nar_term = max(0.0, float(s_nar)) * max(0.0, math.log(float(w_bin) / max(ss_v, 0.25 * float(w_bin))))
    if float(s_ent) > 0.0:
        ent_term = max(0.0, float(s_ent)) * (1.0 - float(sb_pchip.compute_norm_entropy_live(ps_unsh, lm_a, nl_a)[0]))
    else:
        ent_term = 0.0

    # Base Stage-B v1 pooling weight
    w_raw = float(
        sb_pchip.expit_np(
            max(
                -STAGE_B_V2_ETA_CLIP,
                min(STAGE_B_V2_ETA_CLIP, float(s3[0]) + float(s3[1]) * float(tau) + max(0.0, float(s3[2])) * float(g_pk)),
            )
        )
    )

    kappa_prec = float(stage_b_v2_params["kappa_prec"])
    beta_prec = float(stage_b_v2_params["beta_prec"])
    q_prec = float(stage_b_v2_params["q_prec"])
    alpha_decay = float(stage_b_v2_params["alpha_decay"])
    p_tau = float(stage_b_v2_params["p_tau"])
    c_temp_mis = float(stage_b_v2_params["c_temp_mis"])
    sig_joint_floor = float(stage_b_v2_params["sigma_joint_floor_c"])

    # Optional morning weight attenuation (default beta_prec = 0.0)
    if beta_prec > 0.0:
        excess_var = max(0.0, (ss_fl / s0_fl) ** 2 - 1.0)
        g_prec = 1.0 / (1.0 + beta_prec * (max(0.0, 1.0 - tv_cl) ** q_prec) * excess_var)
    else:
        g_prec = 1.0
    w_seb_gated = w_raw * g_prec

    # Gate (b): Sunrise-inversion-hardened midday expectation-mismatch prior decay
    sigma_joint = max(math.hypot(s0_v, ss_v), sig_joint_floor)
    z_stage_a = abs(e_pseb_live - float(mu0_L)) / sigma_joint
    if alpha_decay > 0.0:
        g_mis = max(0.0, min(1.0, 1.0 / (1.0 + alpha_decay * (tv_cl ** p_tau) * (z_stage_a * z_stage_a))))
    else:
        g_mis = 1.0
    w_p0_base = 1.0 - w_seb_gated
    w_p0_eff = w_p0_base * g_mis
    w_eff = w_seb_gated / max(w_seb_gated + w_p0_eff, STAGE_B_V2_EPS_PROB)

    # Gate (a): Morning Bayesian precision restoration (<= 0 when sig_seb > sig0 at low tau)
    r_var = min(1.0, (s0_fl / ss_fl) ** 2)
    c_loss = max(STAGE_B_V2_CLOSS_FLOOR, 1.0 - w_eff * (1.0 - r_var))
    delta_log_g_prec = kappa_prec * (rem_v ** q_prec) * math.log(c_loss) if kappa_prec > 0.0 else 0.0
    # Gate (b) paired disagreement cushion (>= 0 when g_mismatch < 1)
    delta_log_g_mis = (
        -c_temp_mis * math.log(max(g_mis, STAGE_B_V2_GMIS_LOG_FLOOR))
        if (c_temp_mis > 0.0 and alpha_decay > 0.0)
        else 0.0
    )

    log_g = max(
        STAGE_B_V2_LOG_G_LO,
        min(
            STAGE_B_V2_LOG_G_HI,
            float(s3[4])
            + float(s3[5]) * rem_v
            + float(s3[6]) * float(tau) * rem_v
            + float(s3[7]) * rem_v * ls0
            + max(0.0, float(s3[8])) * dis_f
            + nar_term
            + ent_term
            + delta_log_g_prec
            + delta_log_g_mis,
        ),
    )
    inv_g = math.exp(-log_g)
    lam_v = float(
        STAGE_B_V2_LAM_SCALE
        * sb_pchip.expit_np(max(-STAGE_B_V2_ETA_CLIP, min(STAGE_B_V2_ETA_CLIP, float(s3[10]))))
    )

    shift_c = float(s3[9]) * (1.0 - w_eff) * diff_live
    c_hi_p = sb_pchip.pchip_eval_batch_np(x0_a, dx_a, F_cal, shi_a - shift_c, slopes=slopes_cal)
    ps_L = sb_pchip.cdf_edges_to_live_probs(c_hi_p, kc_a, lm_a, b0_a, nl_a, floor=0.0)

    gamma_p0 = float(stage_b_v2_params.get("gamma_p0", STAGE_B_V2_GAMMA_DEFAULT))
    gamma_pseb = float(stage_b_v2_params.get("gamma_pseb", STAGE_B_V2_GAMMA_DEFAULT))
    log_p0 = np.where(lm_a, np.log(np.maximum(p0_a, STAGE_B_V2_EPS_PROB)), STAGE_B_V2_NEG_INF_LOGIT)
    log_ps = np.where(lm_a, np.log(np.maximum(ps_L, STAGE_B_V2_EPS_PROB)), STAGE_B_V2_NEG_INF_LOGIT)
    if gamma_p0 == STAGE_B_V2_GAMMA_DEFAULT and gamma_pseb == STAGE_B_V2_GAMMA_DEFAULT:
        lp = np.where(lm_a, inv_g * (log_p0 + w_eff * (log_ps - log_p0)), STAGE_B_V2_NEG_INF_LOGIT)
    else:
        lp = np.where(
            lm_a,
            inv_g * (gamma_p0 * (1.0 - w_eff) * log_p0 + gamma_pseb * w_eff * log_ps),
            STAGE_B_V2_NEG_INF_LOGIT,
        )
    p_geo = np.where(lm_a, np.exp(lp - sb_pchip.logsumexp_np(lp, axis=1, keepdims=True)), 0.0)
    p1_raw = np.where(lm_a, (1.0 - lam_v) * p_geo + lam_v * ((1.0 - w_eff) * p0_a + w_eff * ps_L), 0.0)
    p1 = sb_pchip.apply_floor_live(p1_raw, lm_a, nl_a, floor=floor)

    return {
        "p1": p1[0],
        "p_seb_cal": p_seb_cal[0],
        "w_raw": w_raw,
        "w_eff": w_eff,
        "lam_lin": lam_v,
        "inv_g": inv_g,
        "inv_t_seb": float(inv_t_eff[0]),
        "shift_c": shift_c,
        "dis": dis_f,
        "mu_seb_cal_u": float(mu_cal[0]),
        "sig_seb_cal_u": float(sig_cal[0]),
        "stage_b_v2_diagnostics": {
            "g_prec": round(g_prec, 6),
            "c_loss": round(c_loss, 6),
            "g_mismatch": round(g_mis, 6),
            "z_stage_a": round(z_stage_a, 6),
            "sigma_joint_c": round(sigma_joint, 6),
            "w_raw": round(w_raw, 6),
            "w_p0_eff": round(w_p0_eff, 6),
            "w_eff": round(w_eff, 6),
            "inv_g": round(inv_g, 6),
            "kappa_prec": kappa_prec,
            "alpha_decay": alpha_decay,
            "c_temp_mis": c_temp_mis,
            "p_tau": p_tau,
            "q_prec": q_prec,
            "gamma_p0": gamma_p0,
            "gamma_pseb": gamma_pseb,
        },
    }


def infer(
    *,
    artifact: Mapping[str, Any],
    station_id: str,
    event_date: str,
    evidence_mode: str,
    ordered_buckets: Sequence[str],
    bucket_intervals_c: Mapping[str, Sequence[float | None]],
    prior_p0: Sequence[float],
    p0_mu_c: float,
    excluded_indices: Sequence[int],
    is_integer_metar: bool,
    tau: float,
    post_cut: float,
    c_fut_max_c: float,
    t_dev_c: float,
    rmax_c: float,
    cool_from_peak_c: float,
    hours_since_peak: float,
    yday_err_c: float,
    shape_spread_c: float,
    crit_trans: float,
    phi_18: Sequence[float] | None = None,
    phi_mean: Sequence[float] | None = None,
    x_scale_ua: Sequence[float] = (0.0, 0.0),
    snow_melt_pin: float | None = None,
    rho_gear_seq: Sequence[Sequence[float]] | None = None,
    t_dev_01_c: float | None = None,
    tau_orig: float | None = None,
    local_hour: float | None = None,
    peak_hour_local: float | None = None,
    peak_hour_day_local: int | None = None,
    peak_regime: str | None = None,
    hours_to_peak: float | None = None,
    post_pk_adv: float | None = None,
    peak_regime_true: str | None = None,
    hours_to_peak_true: float | None = None,
    post_pk_adv_true: float | None = None,
    m4_convergence_gate: float = 0.0,
    ua_adv_raw: float | None = None,
    raw_slope_anom: float | None = None,
    solar_elev_deg: float | None = None,
    gfs_upper_air_state: str | None = None,
    gfs_g_deep: float | None = None,
    dt_airmass_24h_c: float | None = None,
    wspd_obs_ms: float | None = None,
    wspd_anom_ms: float | None = None,
    dp_syn_dt: float | None = None,
    dtd_dt: float | None = None,
    rh_obs_pct: float | None = None,
    lo_6h: float | None = None,
    upwind_kt_40km_gsol: float | None = None,
    dt_1h_c: float | None = None,
    fast4_nwp_phi: float | None = None,
    dtr_fc_c: float | None = None,
    intraday_obs_series: Sequence[Mapping[str, Any]] | None = None,
    kalman_b_hat: float | None = None,
    kalman_v_hat: float | None = None,
    kalman_nis: float | None = None,
    kalman_n_obs: int | None = None,
    kalman_last_obs_ts: str | None = None,
    floor: float = PROBABILITY_FLOOR,
) -> dict[str, Any]:
    """Single-step closed-form SEB-Bayes P1 inference (v26/v25..v11 default + read-only v9..v1 compatible)."""
    _ss_top = artifact.get("stage_a_soft_season") if isinstance(artifact, Mapping) else None
    if isinstance(_ss_top, Mapping) and _ss_top.get("enabled") is True and _ss_top.get("mode") == "exact_probmix":
        from . import stage_a_v36_2_soft_season as _soft_season
        _pm_out = _soft_season.maybe_infer_exact_probmix(infer, dict(locals()))
        if _pm_out is not None:
            return _pm_out
    st = str(station_id).strip().upper()
    if evidence_mode not in EVIDENCE_MODES:
        raise ContractError("seb_p1_evidence_mode_invalid")
    caps = resolve_schema_capabilities(artifact)
    art_schema = caps.schema
    req_phys_dim, req_phi_dim, req_sc_dim, _ = _artifact_dims(art_schema)
    is_v29_art = caps.is_v29_plus
    is_v28_art = caps.ortho_h2p_stage_b
    is_v26_art = caps.is_v26_plus
    is_v24_art = caps.is_v24_plus
    is_v22_art = caps.is_v22_plus
    is_v21_art = caps.is_v21_plus
    is_v14_art = caps.is_v14_plus
    is_v12_art = caps.is_v12_plus
    is_v11_art = caps.is_v11_plus
    is_v9_plus = caps.is_v9_plus
    is_v8_art = caps.is_v8_art
    is_v8_plus = caps.is_v8_plus
    is_v6_art = caps.is_v6_plus
    is_v5_art = caps.is_v5_plus
    is_v3_plus = caps.is_v3_plus
    is_v2_plus = caps.is_v2_plus

    geom = finite_geometry(list(ordered_buckets), dict(bucket_intervals_c))
    intervals = [geom["bucket_intervals_c"][k] for k in ordered_buckets]
    k_cnt = len(intervals)
    p = np.asarray([_finite_float(v, "seb_p1_prior_nonfinite") for v in prior_p0], dtype=float)
    if p.shape != (k_cnt,) or np.any(p < 0.0):
        raise ContractError("seb_p1_prior_invalid")

    ex_set = {int(i) for i in excluded_indices if 0 <= int(i) < k_cnt}
    if len(ex_set) >= k_cnt:
        ex_set = set()
    p_m = p.copy()
    for i in ex_set:
        p_m[i] = 0.0
    mass = float(p_m.sum())
    if mass <= 0.0 or not math.isfinite(mass):
        if float(p.sum()) <= 0.0 or not math.isfinite(float(p.sum())):
            raise ContractError("seb_p1_prior_mass_zero")
        live_idx_prior = [i for i in range(k_cnt) if i not in ex_set]
        if live_idx_prior:
            p_m = np.zeros(k_cnt, dtype=float)
            p_m[live_idx_prior] = 1.0 / float(len(live_idx_prior))
            mass = 1.0
        else:
            p_m = p.copy()
            mass = float(p_m.sum())
            ex_set = set()
    p_m /= mass

    slo = np.asarray(geom["slo"], dtype=float)
    shi = np.asarray(geom["shi"], dtype=float)
    mid = 0.5 * (slo + shi)
    p0_full = p / max(float(p.sum()), 1e-12)
    mu_p0_full = float(np.dot(p0_full, mid))
    sig_p0 = math.sqrt(max(0.09, float(np.dot(p0_full, (mid - mu_p0_full) ** 2))))
    log_sig_p0_rel = math.log(max(0.35, min(4.0, sig_p0)) / 1.2)
    mu_p0_masked = float(np.dot(p_m, mid))

    mode_doc = artifact["modes"][evidence_mode]
    mode_stage_a_schema = resolve_mode_stage_a_physics_schema(artifact, evidence_mode)
    is_v34_ou_nis = mode_stage_a_schema == STAGE_A_PHYSICS_SCHEMA_V34
    cool_flag = is_cool_season(event_date, st) if is_v9_plus else is_cool_season(event_date)
    season_key = "cool" if cool_flag else "warm"
    phys_map = mode_doc["physics_by_station_season"]
    soft_season_w_warm: float | None = None
    ss_cfg = artifact.get("stage_a_soft_season")
    if isinstance(ss_cfg, Mapping) and ss_cfg.get("enabled") is True:
        from . import stage_a_v36_2_soft_season as _soft_season
        _pw_ss = phys_map.get(f"{st}:warm")
        _pc_ss = phys_map.get(f"{st}:cool")
        if _pw_ss is not None and _pc_ss is not None and len(_pw_ss) == req_phys_dim and len(_pc_ss) == req_phys_dim:
            _p0_mu_ss = float(p0_mu_c) if (p0_mu_c is not None and math.isfinite(float(p0_mu_c))) else float(mu_p0_full)
            soft_season_w_warm = _soft_season.compute_soft_warm_weight(
                st,
                event_date,
                _p0_mu_ss,
                ss_cfg.get("station_climatology_c") or {},
                decl_k=float(ss_cfg.get("decl_k", _soft_season.DEFAULT_DECL_K)),
                therm_k=float(ss_cfg.get("therm_k", _soft_season.DEFAULT_THERM_K)),
            )
            params_raw = _soft_season.interpolate_stage_a_params(_pw_ss, _pc_ss, soft_season_w_warm)
        else:
            params_raw = phys_map.get(f"{st}:{season_key}") or phys_map.get(f"{st}:all") or mode_doc.get("physics_fleet")
    else:
        params_raw = phys_map.get(f"{st}:{season_key}") or phys_map.get(f"{st}:all") or mode_doc.get("physics_fleet")
    if params_raw is None or len(params_raw) != req_phys_dim:
        raise ContractError(f"seb_p1_station_params_missing:{st}:{season_key}")
    params = np.asarray(params_raw, dtype=float)

    raw_phi = phi_mean if phi_mean is not None else phi_18
    if raw_phi is None:
        raise ContractError("seb_p1_phi_missing")
    phi_list = [_finite_float(v, "seb_p1_phi_nonfinite") for v in raw_phi]
    if len(phi_list) < req_phi_dim and len(phi_list) in {N_MEAN_FLUX_V1, N_MEAN_FLUX_V2, N_MEAN_FLUX, N_MEAN_FLUX_V11}:
        phi_list = phi_list + [0.0] * (req_phi_dim - len(phi_list))
    elif len(phi_list) > req_phi_dim and len(phi_list) in {N_MEAN_FLUX_V2, N_MEAN_FLUX, N_MEAN_FLUX_V11, N_MEAN_FLUX_V12}:
        phi_list = phi_list[:req_phi_dim]
    if is_v24_art:
        phi_list = v24_purify_phi(phi_list, st, metar_only=(evidence_mode != "FULL_SAT"))
    elif art_schema in {ARTIFACT_SCHEMA_V22, ARTIFACT_SCHEMA_V23}:
        phi_list = v22_purify_phi(phi_list, st, metar_only=(evidence_mode != "FULL_SAT"))
    elif art_schema in {ARTIFACT_SCHEMA_V19, ARTIFACT_SCHEMA_V20, ARTIFACT_SCHEMA_V21}:
        phi_list = v19_purify_phi(phi_list, st, metar_only=(evidence_mode != "FULL_SAT"))
    elif art_schema == ARTIFACT_SCHEMA_V18:
        phi_list = v18_purify_phi(phi_list, st) if evidence_mode == "FULL_SAT" else v15_purify_phi(phi_list, st)
    elif art_schema in {ARTIFACT_SCHEMA_V15, ARTIFACT_SCHEMA_V16, ARTIFACT_SCHEMA_V17}:
        phi_list = v15_purify_phi(phi_list, st)
    phi = np.asarray(phi_list, dtype=float)
    if phi.shape != (req_phi_dim,):
        raise ContractError("seb_p1_phi_dim_invalid")
    if is_v34_ou_nis:
        for rj in V34_FULL_SAT_RETIRED_MEAN_SLOTS:
            if rj < req_phi_dim:
                phi[rj] = 0.0

    tv = max(0.0, min(1.0, _finite_float(tau, "seb_p1_tau_nonfinite")))
    rem = 1.0 - tv
    pc = max(0.0, min(6.0, _finite_float(post_cut, "seb_p1_post_cut_nonfinite")))
    cool = max(0.0, _finite_float(cool_from_peak_c, "seb_p1_cool_nonfinite"))
    hrs = max(0.0, _finite_float(hours_since_peak, "seb_p1_hrs_nonfinite"))
    td = (
        _finite_float(t_dev_01_c, "seb_p1_tdev01_nonfinite")
        if (is_v11_art and t_dev_01_c is not None)
        else _finite_float(t_dev_c, "seb_p1_tdev_nonfinite")
    )
    rm = _finite_float(rmax_c, "seb_p1_rmax_nonfinite")
    cfut = _finite_float(c_fut_max_c, "seb_p1_cfut_nonfinite")
    yd = max(-4.0, min(4.0, _finite_float(yday_err_c, "seb_p1_yday_nonfinite")))
    sp = max(0.0, min(2.5, _finite_float(shape_spread_c, "seb_p1_spread_nonfinite")))
    ct = max(0.0, min(1.5, _finite_float(crit_trans, "seb_p1_crit_nonfinite")))
    p0_mu = _finite_float(p0_mu_c, "seb_p1_p0_mu_nonfinite")

    # Sub-integer 1°C METAR midday continuity:
    # - v24 (BOTH modes) & v22/v23 FULL_SAT (R1_INT_ONLY_SMOOTH): strictly integer METARs only + smooth 4-sigmoid continuous gate
    # - v11..v21 & v22/v23 METAR_ONLY_NO_SAT carry-forward: archived legacy rule kept verbatim for exact parity
    is_v22_fs = bool(is_v24_art or (is_v22_art and evidence_mode == "FULL_SAT"))
    tv0 = max(0.0, min(1.0, _finite_float(tau_orig, "seb_p1_tau_orig_nonfinite"))) if tau_orig is not None else tv
    tv_reb = tv0 if is_v12_art else tv
    if is_v22_fs:
        t_dev_eff = td + compute_v22_midday_rebound_c(
            tau_orig=tv_reb, cool=cool, hrs=hrs, is_integer_metar=bool(is_integer_metar)
        )
    else:
        t_dev_eff = td + (
            0.65 * cool
            if ((is_v11_art or is_integer_metar) and 0.35 <= tv_reb < 0.78 and 0.0 < cool <= 1.05 and hrs <= 1.5)
            else 0.0
        )
    sig_fl = 0.20 if is_integer_metar else 0.14

    a0, a1, a2 = float(params[0]), float(params[1]), float(params[2])
    th = params[4 : 4 + req_phi_dim]
    sc = params[4 + req_phi_dim : 4 + req_phi_dim + req_sc_dim]
    nu_lo_c, nu_hi_c = (-2.0, 3.0) if is_v12_art else (-2.5, 3.2)
    nu = 2.5 + math.exp(max(nu_lo_c, min(nu_hi_c, float(params[4 + req_phi_dim + req_sc_dim]))))
    if is_v22_fs:
        # v22 FULL_SAT (V22_W1_ZERO_COMP): col[3] (post_cut_24h) retired=0.0, col[7] smoothed via expit((tau_orig-0.40)/0.08)
        if is_v34_ou_nis:
            rem_leg1, rem_leg2 = v34_compute_legendre_rem(rem)
            base_scale = [
                1.0, rem_leg1, rem_leg2, 0.0, sp, 0.0, min(cool, 6.0),
                compute_v22_scale_hrs_post_peak(tau_orig=tv_reb, hrs=hrs),
            ]
        else:
            base_scale = [
                1.0, rem, rem * rem, 0.0, sp, ct, min(cool, 6.0),
                compute_v22_scale_hrs_post_peak(tau_orig=tv_reb, hrs=hrs),
            ]
    else:
        # Note: v12 base_scale uses tv_reb (tau_orig) for hrs>=0.40 gate matching training xsc_v5_all[:, 7]
        base_scale = [1.0, rem, rem * rem, pc, sp, ct, min(cool, 6.0), min(hrs, 8.0) if tv_reb >= 0.40 else 0.0]
    if is_v12_art:
        ua_sc = [_finite_float(v, "seb_p1_uasc_nonfinite") for v in x_scale_ua]
        if len(ua_sc) == 2:
            ua_sc = ua_sc + [0.0, 0.0, 0.0, 0.0, 0.0]
        elif len(ua_sc) == 3:
            ua_sc = ua_sc + [0.0, 0.0, 0.0, 0.0]
        elif len(ua_sc) == 5:
            ua_sc = ua_sc + [0.0, 0.0]
        if len(ua_sc) != 7:
            raise ContractError("seb_p1_uasc_dim_invalid")
        if is_v22_fs:
            # v22+: retire col[10] (ua_sc[2]) in place=0.0; v29+: also retire col[14] (ua_sc[6] thermal_exh_sc)=0.0
            ua_sc[2] = 0.0
            if is_v29_art:
                ua_sc[6] = 0.0
            if is_v34_ou_nis:
                ua_sc[5] = 0.0
        x_scale = np.array(base_scale + ua_sc, dtype=float)
    elif is_v5_art:
        ua_sc = [_finite_float(v, "seb_p1_uasc_nonfinite") for v in x_scale_ua]
        if len(ua_sc) == 2:
            ua_sc = ua_sc + [0.0, 0.0, 0.0]
        elif len(ua_sc) == 3:
            ua_sc = ua_sc + [0.0, 0.0]
        elif len(ua_sc) == 7:
            ua_sc = ua_sc[:5]
        if len(ua_sc) != 5:
            raise ContractError("seb_p1_uasc_dim_invalid")
        x_scale = np.array(base_scale + ua_sc, dtype=float)
    elif is_v3_plus:
        ua_sc = [_finite_float(v, "seb_p1_uasc_nonfinite") for v in x_scale_ua]
        if len(ua_sc) == 5:
            ua_sc = ua_sc[:3]
        elif len(ua_sc) == 2:
            ua_sc = ua_sc + [0.0]
        if len(ua_sc) != 3:
            raise ContractError("seb_p1_uasc_dim_invalid")
        x_scale = np.array(base_scale + ua_sc, dtype=float)
    elif is_v2_plus:
        ua_sc = [_finite_float(v, "seb_p1_uasc_nonfinite") for v in x_scale_ua]
        if len(ua_sc) in (3, 5):
            ua_sc = ua_sc[:2]
        if len(ua_sc) != 2:
            raise ContractError("seb_p1_uasc_dim_invalid")
        x_scale = np.array(base_scale + ua_sc, dtype=float)
    else:
        x_scale = np.array(base_scale, dtype=float)

    _v36_4_cfg_inf = artifact.get("stage_a_ortho_v36_4") if isinstance(artifact, Mapping) else None
    if isinstance(_v36_4_cfg_inf, Mapping) and _v36_4_cfg_inf.get("enabled") is True:
        from . import stage_a_v36_4_ortho_operators as _v36_4_ortho
        phi, x_scale = _v36_4_ortho.apply_v36_4_ortho_scalar(
            phi,
            x_scale,
            tau_orig=tv0,
            rem=rem,
            metar_only=(evidence_mode != "FULL_SAT"),
            cfg=_v36_4_cfg_inf,
            t_dev_eff=t_dev_eff,
            ua_adv_raw=ua_adv_raw,
            wspd_anom_ms=wspd_anom_ms,
            dp_syn_dt=dp_syn_dt,
            dtd_dt=dtd_dt,
            is_integer_metar=bool(is_integer_metar),
            rh_obs_pct=rh_obs_pct,
            lo_6h=lo_6h,
            upwind_kt_40km_gsol=upwind_kt_40km_gsol,
            hours_to_peak=hours_to_peak,
            dt_1h_c=dt_1h_c,
            cool_rmax_c=cool,
            solar_elev_deg=solar_elev_deg,
            elev_m=_load_station_elevations().get(st),
            fast4_nwp_phi=fast4_nwp_phi,
            wspd_obs_ms=wspd_obs_ms,
            local_hour=local_hour,
            peak_hour_local=peak_hour_local,
            post_pk_adv_true=post_pk_adv_true,
            post_pk_adv=post_pk_adv,
        )

    u_bsm = 0.0
    if is_v8_art:
        gear_params = mode_doc.get("rho_gearbox_params")
        if isinstance(gear_params, (str, bytes)) or not isinstance(gear_params, Sequence) or len(gear_params) != N_RHO_GEARBOX_PARAMS:
            raise ContractError(f"seb_p1_gearbox_params_missing:{evidence_mode}")
        eff_gear_seq: Sequence[Sequence[float]] = (
            rho_gear_seq
            if rho_gear_seq is not None
            else (
                compute_rho_gearbox_features(
                    t_dev_eff,
                    phi,
                    cool,
                    metar_only=(evidence_mode == "METAR_ONLY_NO_SAT"),
                ),
            )
        )
        u_bsm = eval_rho_gearbox_logit(eff_gear_seq, gear_params)
    rho0 = float(expit(max(-15.0, min(15.0, a0 + a1 * tv + a2 * tv * tv + u_bsm))))
    m4_kap = float(mode_doc.get("m4_rho_damp_kappa") or 0.0) if is_v14_art else 0.0
    g_m4_v = (
        max(0.0, min(1.0, _finite_float(m4_convergence_gate, "seb_p1_m4_gate_nonfinite")))
        if m4_kap > 0.0
        else 0.0
    )
    v32_1_phys = (
        mode_doc.get("v32_1_stage_a_physics")
        if isinstance(mode_doc.get("v32_1_stage_a_physics"), Mapping)
        else None
    )
    v32_1_k_air = float(v32_1_phys.get("h1_cold_k_air") or 0.0) if v32_1_phys is not None else 0.0
    v32_1_piv = float(v32_1_phys.get("h1_cold_pivot_c", V32_1_H1_COLD_PIVOT_C)) if v32_1_phys is not None else V32_1_H1_COLD_PIVOT_C
    v32_1_k_pec = float(v32_1_phys.get("a2b_peclet_k") or 0.0) if v32_1_phys is not None else 0.0
    v32_1_woff = float(v32_1_phys.get("peclet_wspd_offset_ms", V32_1_PECLET_WSPD_OFFSET_MS)) if v32_1_phys is not None else V32_1_PECLET_WSPD_OFFSET_MS
    v32_1_wcf = float(v32_1_phys.get("peclet_wspd_coef", V32_1_PECLET_WSPD_COEF)) if v32_1_phys is not None else V32_1_PECLET_WSPD_COEF
    v32_1_f_pec = (
        compute_v32_1_a2b_peclet_m4_mult(
            phi_sb=float(phi[5]),
            wspd_obs_ms=wspd_obs_ms,
            k_pec=v32_1_k_pec,
            wspd_offset_ms=v32_1_woff,
            wspd_coef=v32_1_wcf,
        )
        if (m4_kap > 0.0 and v32_1_k_pec > 0.0)
        else 1.0
    )
    v32_1_g_h1 = (
        compute_v32_1_h1_cold_yday_gate(
            yday_err_c=yd,
            dt_airmass_24h_c=dt_airmass_24h_c,
            k_air=v32_1_k_air,
            pivot_c=v32_1_piv,
        )
        if v32_1_k_air > 0.0
        else 1.0
    )
    g_m4_eff = g_m4_v * v32_1_f_pec
    rho = rho0 * (1.0 - m4_kap * g_m4_eff)
    yd_eff = yd * v32_1_g_h1
    b0_rem = (float(params[3]) * rem) if is_v12_art else 0.0
    if is_v34_ou_nis:
        rho_base_v34 = rho0 * (1.0 - m4_kap * g_m4_v)
        yday_contrib_base_v34 = float(th[8]) * (yd * (1.0 - rho_base_v34))
        mu_fut = cfut + rho_base_v34 * t_dev_eff + b0_rem + float(np.dot(phi, th)) + yday_contrib_base_v34
    else:
        rho_base_v34 = rho
        yday_contrib_base_v34 = 0.0
        mu_fut = cfut + rho * t_dev_eff + b0_rem + float(np.dot(phi, th)) + float(th[8]) * (yd_eff * (1.0 - rho))
    sigma_fut = sig_fl + math.exp(max(-4.5, min(2.5, float(np.dot(x_scale, sc)))))

    if is_v11_art:
        # =====================================================================
        # v11 (T8) / v12 (P7_V12_FINAL): FROZEN Stage-A A2_TWO_STATE_MIXTURE (+ A2FLOOR in v12)
        # + Stage-B S3_COND_M1_PRESERVE_P0_11 (11 global scalars, zero 0.14 magic bias, zero ZUUU override)
        # =====================================================================
        mix_par = [float(v) for v in mode_doc["mixture_params"]]
        s_cal = [float(v) for v in mode_doc["s_cal_oof_3"]]
        s3_eta = [float(v) for v in mode_doc["pooling_s3_global"]]

        act = (0.15 + 0.85 * min(1.0, tv / 0.18)) * rem
        act_orig = (0.15 + 0.85 * min(1.0, tv0 / 0.18)) * (1.0 - tv0) if is_v12_art else act
        low_obs = min(1.0, max(0.0, float(phi[16]) / max(act_orig, 1e-4)))
        z_brk = max(-2.0, min(2.5, float(phi[24]) / max(act_orig, 1e-4)))
        ag_h = float(expit(max(-20.0, min(20.0, (0.82 - tv) / 0.08)))) if is_v12_art else min(1.0, act / 0.15)
        if caps.retire_state2_break:
            pi_bk = 0.0
            dmu_bk = 0.0
        else:
            pi_bk = min(0.55, max(0.0, low_obs * ag_h * float(expit(max(-8.0, min(8.0, mix_par[0] + mix_par[1] * z_brk))))))
            dmu_bk = max(0.0, -float(phi[16] * th[16])) + max(0.0, float(mix_par[3])) * low_obs * act
        mu_lk = float(mu_fut)

        # v21 (E2d_ADV_COLDPAD): orthogonal 3rd-state advection/frontal breakthrough branch (+3 global scalars)
        pi_adv = 0.0
        dmu_adv = 0.0
        adv_par_raw = mode_doc.get("adv_mixture_params") if is_v21_art else None
        if isinstance(adv_par_raw, Sequence) and not isinstance(adv_par_raw, (str, bytes)) and len(adv_par_raw) == N_ADV_MIXTURE_PARAMS_V21:
            b0_adv = float(adv_par_raw[0])
            b2_ua_adv = max(0.0, float(adv_par_raw[1]))
            k1_adv = max(0.0, float(adv_par_raw[2]))
            p27_v = max(0.0, float(phi[27])) if len(phi) > 27 else 0.0
            ua_v = max(0.0, _finite_float(ua_adv_raw, "seb_p1_ua_adv_nonfinite")) if ua_adv_raw is not None else 0.0
            if raw_slope_anom is not None:
                sl_raw_v = _finite_float(raw_slope_anom, "seb_p1_raw_slope_nonfinite")
            else:
                sl_raw_v = (float(phi[7]) / max(act_orig, 1e-4)) if (len(phi) > 7 and act_orig > 1e-4) else 0.0
            if is_v26_art:
                if solar_elev_deg is not None and math.isfinite(float(solar_elev_deg)):
                    sol_el_v = float(solar_elev_deg)
                elif local_hour is not None and math.isfinite(float(local_hour)):
                    _st_meta = _load_station_meta().get(st)
                    if isinstance(_st_meta, Mapping) and _st_meta.get("latitude") is not None and _st_meta.get("longitude") is not None:
                        sol_el_v = solar_elevation_deg(
                            float(_st_meta["latitude"]),
                            float(_st_meta["longitude"]),
                            str(event_date),
                            str(_st_meta.get("settlement_timezone") or "UTC"),
                            float(local_hour),
                        )
                    else:
                        sol_el_v = 0.0
                else:
                    sol_el_v = 0.0
                sl_eff_v = compute_v26_lowsun_eff_slope(sl_raw_v, sol_el_v)
                surge_v = max(0.0, sl_eff_v - 0.25)
            else:
                surge_v = max(0.0, sl_raw_v - 0.25)
            cold_gap = max(0.0, cfut - mu_lk)
            syn_drive = max(p27_v, 0.75 * ua_v)
            adv_drive = max(syn_drive, 0.80 * surge_v)
            pad_gate = max(0.0, min(1.0, (cold_gap + p27_v) / 1.5))
            g_adv = pad_gate * (adv_drive / (adv_drive + 0.5))
            pi_adv = min(0.55, max(0.0, g_adv * float(expit(max(-8.0, min(8.0, b0_adv + b2_ua_adv * ua_v))))))
            dmu_adv = min(8.0, max(0.0, k1_adv * cold_gap))
            pi_tot = pi_bk + pi_adv
            if pi_tot > 0.65:
                scale_pi = 0.65 / pi_tot
                pi_bk *= scale_pi
                pi_adv *= scale_pi
        w_lk = 1.0 - pi_bk - pi_adv

        s0_c, s1_c, s2_c = s_cal[0], s_cal[1], s_cal[2]
        sb = max(sigma_fut * math.exp(max(-0.85, min(0.85, s0_c + s1_c * rem + s2_c * tv * rem))), 1e-4)

        kalman_diag: dict[str, Any] | None = None
        if is_v34_ou_nis:
            from . import p2_intraday_kalman as _p2_kf

            p2_params = (
                mode_doc.get("v34_0_p2_kalman_params")
                if isinstance(mode_doc.get("v34_0_p2_kalman_params"), Mapping)
                else artifact.get("v34_0_p2_kalman_params")
            )
            if not isinstance(p2_params, Mapping):
                raise ContractError(f"seb_p1_artifact_v34_kalman_params_missing:{evidence_mode}")
            w_beta_kf = float(p2_params["w_beta"])
            c_nis_kf = max(0.0, float(p2_params["c_nis"]))
            c_nis_fast_kf = max(0.0, float(p2_params.get("c_nis_fast", 0.0)))
            if intraday_obs_series is not None:
                kf_st = _p2_kf.compute_live_intraday_kalman_state(intraday_obs_series, None, p2_params)
            elif kalman_b_hat is not None or kalman_v_hat is not None:
                bh_in = _finite_float(kalman_b_hat if kalman_b_hat is not None else 0.0, "seb_p1_kf_bhat_nonfinite")
                vh_in = max(_finite_float(kalman_v_hat if kalman_v_hat is not None else 1.0, "seb_p1_kf_vhat_nonfinite"), 1e-12)
                nis_in = _finite_float(kalman_nis if kalman_nis is not None else 1.0, "seb_p1_kf_nis_nonfinite")
                _fb_log_sc = 0.5 * c_nis_kf * math.log(vh_in) + (
                    0.5 * c_nis_fast_kf * math.log1p(max(0.0, nis_in - 1.0)) if c_nis_fast_kf > 0.0 else 0.0
                )
                kf_st = {
                    "enabled": True,
                    "d_hat": 0.0,
                    "b_hat": bh_in,
                    "v_hat": vh_in,
                    "nis": nis_in,
                    "nis_scale": math.exp(_fb_log_sc),
                    "n_obs": int(kalman_n_obs) if kalman_n_obs is not None else 0,
                    "n_updates": max(0, int(kalman_n_obs) - 1) if kalman_n_obs is not None else 0,
                    "last_obs_ts": kalman_last_obs_ts,
                    "last_eff_h": float(local_hour) if (local_hour is not None and math.isfinite(float(local_hour))) else None,
                }
            else:
                kf_st = {
                    "enabled": True,
                    "d_hat": 0.0,
                    "b_hat": 0.0,
                    "v_hat": 1.0,
                    "nis": 1.0,
                    "nis_scale": 1.0,
                    "n_obs": 0,
                    "n_updates": 0,
                    "last_obs_ts": None,
                    "last_eff_h": None,
                }
            mu_lk, sb, nis_scale_kf = v34_apply_kalman_stage_a_modulation(
                mu_lk,
                sb,
                rem,
                float(kf_st["b_hat"]),
                float(kf_st["v_hat"]),
                w_beta_kf,
                c_nis_kf,
                nis=float(kf_st["nis"]),
                c_nis_fast=c_nis_fast_kf,
            )
            if v32_1_k_air > 0.0:
                mu_lk += yday_contrib_base_v34 * (v32_1_g_h1 - 1.0)
            if m4_kap > 0.0 and v32_1_k_pec > 0.0:
                mu_lk += (rho0 * m4_kap * g_m4_v) * (t_dev_eff - float(th[8]) * yd) * (1.0 - v32_1_f_pec)
            kalman_diag = {
                "enabled": True,
                "d_hat": float(kf_st["d_hat"]),
                "b_hat": float(kf_st["b_hat"]),
                "v_hat": float(kf_st["v_hat"]),
                "nis": float(kf_st["nis"]),
                "nis_scale": float(nis_scale_kf),
                "n_obs": int(kf_st["n_obs"]),
                "n_updates": int(kf_st["n_updates"]),
                "last_obs_ts": kf_st["last_obs_ts"],
                "last_eff_h": kf_st["last_eff_h"],
            }
        elif caps.is_v34_plus:
            kalman_diag = {
                "enabled": False,
                "d_hat": 0.0,
                "b_hat": 0.0,
                "v_hat": 1.0,
                "nis": 1.0,
                "nis_scale": 1.0,
                "n_obs": 0,
                "n_updates": 0,
                "last_obs_ts": None,
                "last_eff_h": None,
            }

        mu_bk = mu_lk + dmu_bk
        mu_adv = mu_lk + dmu_adv
        use_boxcar = caps.boxcar_mode == BOXCAR_MODE_REM_SQRT
        h_box = float(compute_boxcar_half_width(caps.boxcar_mode, bool(is_integer_metar), tv)) if use_boxcar else 0.0
        sig_e = sb if use_boxcar else math.sqrt(sb * sb + ((1.0 / 12.0) * rem if is_integer_metar else 0.0))

        # 0-DOF decoupled heavy-tail cushion (v12+ A2FLOOR): strictly 0 when h >= 23 or v11
        w_tail = 0.0
        sig_tail_c = P12_SIGMA_TAIL_C
        nu_tail_v = P12_NU_TAIL
        if is_v12_art:
            a2f = artifact.get("a2floor_params") if isinstance(artifact.get("a2floor_params"), Mapping) else {}
            eps_tail_v = float(a2f.get("eps_tail", P12_EPS_TAIL))
            sig_tail_c = float(a2f.get("sigma_tail_c", P12_SIGMA_TAIL_C))
            nu_tail_v = float(a2f.get("nu_tail", P12_NU_TAIL))
            if eps_tail_v > 0.0 and local_hour is not None and math.isfinite(float(local_hour)) and float(local_hour) < 23.0:
                w_tail = eps_tail_v * math.sqrt(max(0.0, min(1.0, (23.0 - float(local_hour)) / 23.0)))

        # 1. Single Canonical P_seb (closed-form mixture Student-t / Boxcar REM_SQRT + A2FLOOR, single left-censoring)
        ex_sorted = sorted(ex_set)
        live_mask = np.array([i not in ex_set for i in range(k_cnt)], dtype=bool)
        if not np.any(live_mask):
            live_mask = np.ones(k_cnt, dtype=bool)
            ex_set = set()
            ex_sorted = []
        live_idx = [i for i in range(k_cnt) if live_mask[i]]
        b0 = live_idx[0]

        slo_raw = np.array([-1e6 if iv[0] is None else float(iv[0]) for iv in intervals], dtype=float)
        shi_raw = np.array([1e6 if iv[1] is None else float(iv[1]) for iv in intervals], dtype=float)

        def _mix_cdf(edges: np.ndarray, mu_base: float) -> np.ndarray:
            if use_boxcar:
                c = w_lk * boxcar_student_t_cdf_exact(edges, mu_base, sb, nu, h_box)
                if pi_bk > 0.0:
                    c = c + pi_bk * boxcar_student_t_cdf_exact(edges, mu_base + dmu_bk, sb, nu, h_box)
                if pi_adv > 0.0:
                    c = c + pi_adv * boxcar_student_t_cdf_exact(edges, mu_base + dmu_adv, sb, nu, h_box)
            else:
                c = w_lk * stdtr(nu, (edges - mu_base) / sig_e)
                if pi_bk > 0.0:
                    c = c + pi_bk * stdtr(nu, (edges - (mu_base + dmu_bk)) / sig_e)
                if pi_adv > 0.0:
                    c = c + pi_adv * stdtr(nu, (edges - (mu_base + dmu_adv)) / sig_e)
            if w_tail > 0.0:
                lt = max(mu_base, rm)
                c = (1.0 - w_tail) * c + w_tail * stdtr(nu_tail_v, (edges - lt) / sig_tail_c)
            return c

        loc_tail_seb = max(mu_lk, rm)
        sbv2_diag: dict[str, Any] | None = None
        if caps.serial_pchip_stage_b:
            # v32+ Form-3 decoupled path (supports enable_d3=True [04B_PLUS] & enable_d3=False [04A]):
            # Stage-A evaluates _mix_cdf ONCE on uniform fine grid; Stage-B is 100% pure NumPy.
            from . import stage_b_serial_pchip as _sb_pchip

            p0_n = np.maximum(p, 1e-12)
            p0_n /= max(float(p0_n.sum()), 1e-300)
            p0_L = np.where(live_mask, p0_n, 0.0)
            p0_L_sum = float(p0_L.sum())
            p0_L = (p0_L / p0_L_sum) if p0_L_sum > 0.0 else p0_n.copy()
            mu0_L = float(np.dot(p0_L, mid))
            sig0_L = math.sqrt(max(float(np.dot(p0_L, (mid - mu0_L) ** 2)), 0.04))
            d3_cfg = mode_doc.get("d3_temp_params") if isinstance(mode_doc.get("d3_temp_params"), Mapping) else {}
            enable_d3 = bool(artifact.get("enable_d3", d3_cfg.get("enable_d3", True)))
            pad_v = int(d3_cfg.get("pad", V32_D3_FINE_PAD))
            step_v = float(d3_cfg.get("step_frac", V32_D3_FINE_STEP_FRAC))
            x0_f, dx_f, w_bin_f, x_fine = _sb_pchip.build_fine_grid_1d(
                shi_raw, slo_raw, k_cnt, pad=pad_v, step_frac=step_v,
            )
            F_u_fine = np.maximum.accumulate(np.clip(_mix_cdf(x_fine, mu_lk), 0.0, 1.0))
            g_pk_v28 = compute_v28_h2p_gate(hours_to_peak)
            eff_s3 = (
                s3_eta
                if enable_d3
                else mode_doc.get("pooling_s3_global_no_d3", s3_eta)
            )
            sbv2_params = extract_stage_b_v2_params(artifact)
            if sbv2_params is not None:
                v32_out = _infer_stage_b_v2_serial_pchip_frame(
                    sb_pchip=_sb_pchip,
                    x0=x0_f,
                    dx=dx_f,
                    w_bin=w_bin_f,
                    F_u_1d=F_u_fine,
                    shi_raw=shi_raw,
                    p0_L_1d=p0_L,
                    mu0_L=mu0_L,
                    sig0_L=sig0_L,
                    k_cnt=k_cnt,
                    live_mask_1d=live_mask,
                    b0=b0,
                    n_live=len(live_idx),
                    tau=tv,
                    g_pk=g_pk_v28,
                    s3=eff_s3,
                    stage_b_v2_params=sbv2_params,
                    d3_params=(d3_cfg if enable_d3 else None),
                    s_nar=(float(mode_doc.get("stage_b_s_nar", 0.0)) if enable_d3 else 0.0),
                    s_ent=(float(mode_doc.get("stage_b_s_ent", 0.0)) if enable_d3 else 0.0),
                    floor=float(floor),
                )
                p_seb_v = np.asarray(v32_out["p_seb_cal"], dtype=float)
                out = np.asarray(v32_out["p1"], dtype=float)
                w_eff = float(v32_out["w_eff"])
                lam_lin = float(v32_out["lam_lin"])
                sbv2_diag = dict(v32_out["stage_b_v2_diagnostics"])
            else:
                v32_out = _sb_pchip.infer_v32_serial_pchip_frame(
                    x0=x0_f,
                    dx=dx_f,
                    w_bin=w_bin_f,
                    F_u_1d=F_u_fine,
                    shi_raw=shi_raw,
                    p0_L_1d=p0_L,
                    mu0_L=mu0_L,
                    sig0_L=sig0_L,
                    k_cnt=k_cnt,
                    live_mask_1d=live_mask,
                    b0=b0,
                    n_live=len(live_idx),
                    tau=tv,
                    g_pk=g_pk_v28,
                    s3=eff_s3,
                    d3_params=(d3_cfg if enable_d3 else None),
                    s_nar=(float(mode_doc.get("stage_b_s_nar", 0.0)) if enable_d3 else 0.0),
                    s_ent=(float(mode_doc.get("stage_b_s_ent", 0.0)) if enable_d3 else 0.0),
                    floor=float(floor),
                )
                p_seb_v = np.asarray(v32_out["p_seb_cal"], dtype=float)
                out = np.asarray(v32_out["p1"], dtype=float)
                w_eff = float(v32_out["w_raw"])
                lam_lin = float(v32_out["lam_lin"])
        else:
            # Backward-compatible v11..v31 path: 100% bit-exact zero drift preserved.
            c_hi_s = _mix_cdf(shi_raw, mu_lk)
            c_lo_s = _mix_cdf(slo_raw, mu_lk)
            q_u = np.maximum(c_hi_s - c_lo_s, 1e-12)
            q_u /= max(float(q_u.sum()), 1e-300)
            p_seb_v = np.zeros(k_cnt, dtype=float)
            p_seb_v[live_mask] = q_u[live_mask]
            p_seb_v[b0] += float(np.sum(q_u[~live_mask]))
            p_seb_v /= max(float(p_seb_v[live_mask].sum()), 1e-300)
            if floor > 0.0 and len(live_idx) > 1:
                p_seb_v[live_mask] = np.maximum(p_seb_v[live_mask], float(floor))
                p_seb_v[~live_mask] = 0.0
                p_seb_v /= float(p_seb_v[live_mask].sum())

            # 2. Stage-B S3_COND_M1_PRESERVE_P0_11 / S3_ORTHO_H2P_SWAP_V28: Condition-First {b >= b_obs}
            p0_n = np.maximum(p, 1e-12)
            p0_n /= max(float(p0_n.sum()), 1e-300)
            p0_L = np.where(live_mask, p0_n, 0.0)
            p0_L_sum = float(p0_L.sum())
            p0_L = (p0_L / p0_L_sum) if p0_L_sum > 0.0 else p0_n.copy()
            mu0_L = float(np.dot(p0_L, mid))
            sig0_L = math.sqrt(max(float(np.dot(p0_L, (mid - mu0_L) ** 2)), 0.04))

            mid_tr = tv * rem
            mm = mu_lk + pi_bk * dmu_bk + pi_adv * dmu_adv
            rprec_L = max(-2.5, min(2.5, math.log(max(sig0_L, 0.15) / max(sig_e, 0.15))))
            dis_L = min(4.0, abs(mm - mu0_L))
            log_sig0_t = max(-1.6, min(1.4, math.log(max(sig0_L, 0.25) / 1.2)))

            if is_v28_art:
                # v28/v29 (C3_005): exact orthogonal weight/temperature factorization + monotonic causal hours_to_peak gate
                g_pk_v28 = compute_v28_h2p_gate(hours_to_peak)
                w_raw = float(expit(max(-12.0, min(12.0, s3_eta[0] + s3_eta[1] * tv + max(0.0, s3_eta[2]) * g_pk_v28))))
                log_g = s3_eta[4] + s3_eta[5] * rem + s3_eta[6] * mid_tr + s3_eta[7] * rem * log_sig0_t + max(0.0, s3_eta[8]) * dis_L
                inv_g = math.exp(-max(-0.95, min(1.15, log_g)))
                a0_w = inv_g * (1.0 - w_raw)
                as_w = inv_g * w_raw
                w_eff = w_raw
            else:
                w_raw = float(expit(max(-12.0, min(12.0, s3_eta[0] + s3_eta[1] * tv + s3_eta[2] * tv * tv + s3_eta[3] * rprec_L))))
                log_g = s3_eta[4] + s3_eta[5] * rem + s3_eta[6] * mid_tr + s3_eta[7] * rem * log_sig0_t + s3_eta[8] * dis_L
                inv_g = math.exp(-max(-0.95, min(1.15, log_g)))
                a0_w = 1.0 - w_raw
                as_w = w_raw * inv_g
                w_eff = as_w / max(a0_w + as_w, 1e-6)
            shift_c = s3_eta[9] * (1.0 - w_raw) * (mm - mu0_L)
            lam_lin = 0.35 * float(expit(max(-12.0, min(12.0, s3_eta[10]))))

            mlk_c = mu_lk + shift_c
            c_hi_p = _mix_cdf(shi_raw, mlk_c)
            c_lo_p = _mix_cdf(slo_raw, mlk_c)
            c_hi_p[k_cnt - 1] = 1.0
            c_lo_p[b0] = 0.0
            ps_L = np.where(live_mask, np.maximum(c_hi_p - c_lo_p, 1e-12), 0.0)
            ps_L /= max(float(ps_L.sum()), 1e-300)

            lp = np.full(k_cnt, -1e9, dtype=float)
            lp[live_mask] = a0_w * np.log(np.maximum(p0_L[live_mask], 1e-12)) + as_w * np.log(np.maximum(ps_L[live_mask], 1e-12))
            lp_m = float(logsumexp(lp[live_mask]))
            p_geo = np.zeros(k_cnt, dtype=float)
            p_geo[live_mask] = np.exp(lp[live_mask] - lp_m)
            out = np.where(live_mask, (1.0 - lam_lin) * p_geo + lam_lin * ((1.0 - w_eff) * p0_L + w_eff * ps_L), 0.0)
            out /= max(float(out.sum()), 1e-300)
            if floor > 0.0 and len(live_idx) > 1:
                out[live_mask] = np.maximum(out[live_mask], float(floor))
                out[~live_mask] = 0.0
                out /= float(out[live_mask].sum())

        if not np.isfinite(out).all() or np.any(out < 0.0) or abs(float(out.sum()) - 1.0) > 1e-9:
            raise ContractError("seb_p1_posterior_invalid")

        t_imp_mix = w_lk * censored_student_t_expectation(mu_lk, sig_e, nu, rm)
        if pi_bk > 0.0:
            t_imp_mix += pi_bk * censored_student_t_expectation(mu_bk, sig_e, nu, rm)
        if pi_adv > 0.0:
            t_imp_mix += pi_adv * censored_student_t_expectation(mu_adv, sig_e, nu, rm)
        # Axiom-5 SSOT (A3_PSEB_DISC): derive implied_tmax_c / delta_total_c uniquely from E_disc(P_seb)
        t_imp_ssot = compute_discrete_bucket_expectation_c(
            ordered_buckets=ordered_buckets,
            bucket_intervals_c=bucket_intervals_c,
            probabilities_vec=p_seb_v,
        )
        delta_total = float(t_imp_ssot - p0_mu)
        shallow_inv_forcing = float(phi[18] * th[18])
        entrain_forcing = float(phi[24] * th[24])
        pressure_forcing = float(phi[25] * th[25])
        rad_forcing = float(
            phi[0] * th[0] + phi[1] * th[1] + phi[2] * th[2] + phi[3] * th[3] + phi[11] * th[11]
            + shallow_inv_forcing + phi[22] * th[22] + entrain_forcing + phi[26] * th[26]
        )
        wind_forcing = float(phi[5] * th[5] + phi[6] * th[6])
        wspd_anom_forcing = float(phi[15] * th[15] + phi[17] * th[17])
        upper_air_forcing = float(
            shallow_inv_forcing + phi[19] * th[19] + phi[20] * th[20] + phi[21] * th[21] + phi[23] * th[23]
        )
        eff_snow_pin = (
            max(0.0, _finite_float(snow_melt_pin, "seb_p1_snow_pin_nonfinite"))
            if snow_melt_pin is not None
            else max(0.0, float(phi[22]))
        )
        ph_key = solar_phase_key(tv)
        post_ver = caps.posterior_version
        receipt_v11: dict[str, Any] = {
            "schema": INFERENCE_SCHEMA,
            "posterior_version": post_ver,
            "boxcar_mode": caps.boxcar_mode,
            "feature_profile": caps.feature_profile,
            "station_id": st,
            "event_date": str(event_date),
            "evidence_mode": evidence_mode,
            "solar_phase": ph_key,
            "tau": round(tv, 10),
            "probabilities": {ordered_buckets[i]: float(out[i]) for i in k_range(k_cnt)},
            "probabilities_vec": [float(v) for v in out],
            "canonical_pseb_bucket_probabilities": {ordered_buckets[i]: float(p_seb_v[i]) for i in k_range(k_cnt)},
            "canonical_pseb_vec": [float(v) for v in p_seb_v],
            "forecast_tmax_c": round(p0_mu, 5),
            "c_fut_max_c": round(cfut, 5),
            "rmax_c": round(rm, 5),
            "rem_climb_c": round(cfut - rm, 5),
            "snow_melt_pin": round(eff_snow_pin, 5),
            "raw_expected_tmax_c": float(t_imp_ssot),
            "expected_tmax_eff_c": float(t_imp_ssot),
            "implied_tmax_c": float(t_imp_ssot),
            "continuous_censored_tmax_c": round(t_imp_mix, 5),
            "delta_total_c": float(delta_total),
            "sky_forcing_c": round(rad_forcing, 5),
            "rad_forcing_c": round(rad_forcing, 5),
            "wind_forcing_c": round(wind_forcing, 5),
            "wspd_anom_forcing_c": round(wspd_anom_forcing, 5),
            "upper_air_forcing_c": round(upper_air_forcing, 5),
            "shallow_inv_forcing_c": round(shallow_inv_forcing, 5),
            "entrain_forcing_c": round(entrain_forcing, 5),
            "pressure_forcing_c": round(pressure_forcing, 5),
            "mu_fut_c": round(mu_lk, 10),
            "mu_fut_eff_c": round(mu_lk, 10),
            "mixture_mu_lock_c": round(mu_lk, 10),
            "mixture_mu_break_c": round(mu_bk, 10),
            "mixture_dmu_break_c": round(dmu_bk, 10),
            "mixture_pi_break": round(pi_bk, 10),
            "mixture_mu_adv_c": round(mu_adv, 10),
            "mixture_dmu_adv_c": round(dmu_adv, 10),
            "mixture_pi_adv": round(pi_adv, 10),
            "a2floor_w_tail": round(w_tail, 10),
            "a2floor_loc_c": round(loc_tail_seb, 10),
            "a2floor_sigma_c": round(sig_tail_c, 6),
            "a2floor_nu": round(nu_tail_v, 6),
            "peak_hour_local": round(float(peak_hour_local), 3) if (peak_hour_local is not None and math.isfinite(float(peak_hour_local))) else None,
            "peak_hour_day_local": int(peak_hour_day_local) if peak_hour_day_local is not None else None,
            "peak_regime": str(peak_regime) if peak_regime else None,
            "hours_to_peak": round(float(hours_to_peak), 2) if (hours_to_peak is not None and math.isfinite(float(hours_to_peak))) else None,
            "post_pk_adv": round(float(post_pk_adv), 4) if (post_pk_adv is not None and math.isfinite(float(post_pk_adv))) else None,
            "peak_regime_true": str(peak_regime_true) if peak_regime_true else None,
            "hours_to_peak_true": round(float(hours_to_peak_true), 2) if (hours_to_peak_true is not None and math.isfinite(float(hours_to_peak_true))) else None,
            "post_pk_adv_true": round(float(post_pk_adv_true), 4) if (post_pk_adv_true is not None and math.isfinite(float(post_pk_adv_true))) else None,
            "sigma_fut_c": round(sigma_fut, 6),
            "sigma_fut_eff_c": round(sb, 10),
            "sigma_fut_half_eff_c": round(sb, 10),
            "nu": round(nu, 8),
            "w_seb": round(w_eff, 5),
            "lam_lin": round(lam_lin, 5),
            "p_peak_locked": round(float(p_seb_v[b0]), 5),
            "b0_index": int(b0),
            "excluded_indices": ex_sorted,
            "rho_effective": round(rho, 5),
            "m4_rho_damp_kappa": round(m4_kap, 6),
            "m4_convergence_gate": round(g_m4_v, 6),
            "clim_rem_sd_log": round(float(x_scale[11]), 5),
            "clim_tail_ext": round(float(x_scale[12]), 5),
            "artifact_content_sha256": str(artifact.get("content_sha256") or ""),
        }
        if caps.is_v31_plus:
            receipt_v11["gfs_upper_air_state"] = str(gfs_upper_air_state) if gfs_upper_air_state else None
            receipt_v11["gfs_g_deep"] = (
                round(float(gfs_g_deep), 6)
                if (gfs_g_deep is not None and math.isfinite(float(gfs_g_deep)))
                else V31_S1B_G_DEEP_FALLBACK
            )
        if caps.is_v32_1_plus or v32_1_phys is not None:
            receipt_v11["v32_1_h1_yday_gate"] = round(v32_1_g_h1, 6)
            receipt_v11["v32_1_a2b_peclet_mult"] = round(v32_1_f_pec, 6)
            receipt_v11["v32_1_dt_airmass_24h_c"] = (
                round(float(dt_airmass_24h_c), 5)
                if (dt_airmass_24h_c is not None and math.isfinite(float(dt_airmass_24h_c)))
                else None
            )
            receipt_v11["v32_1_wspd_obs_ms"] = (
                round(float(wspd_obs_ms), 4)
                if (wspd_obs_ms is not None and math.isfinite(float(wspd_obs_ms)))
                else None
            )
        if caps.is_v34_plus or is_v34_ou_nis:
            receipt_v11["stage_a_physics_schema"] = mode_stage_a_schema
            if kalman_diag is not None:
                receipt_v11["kalman_state"] = kalman_diag
        if sbv2_diag is not None:
            receipt_v11["stage_b_v2_diagnostics"] = sbv2_diag
        if soft_season_w_warm is not None:
            receipt_v11["soft_season_w_warm"] = round(soft_season_w_warm, 5)
        return _seal(receipt_v11)

    raw_expected_tmax = censored_student_t_expectation(mu_fut, sigma_fut, nu, rm)
    delta_total = raw_expected_tmax - p0_mu
    shallow_inv_forcing = float(phi[18] * th[18]) if is_v2_plus else 0.0
    rad_forcing = float(
        phi[0] * th[0] + phi[1] * th[1] + phi[2] * th[2] + phi[3] * th[3] + phi[11] * th[11]
        + shallow_inv_forcing
        + (phi[22] * th[22] if is_v3_plus else 0.0)
    )
    wind_forcing = float(phi[5] * th[5] + phi[6] * th[6])
    wspd_anom_forcing = float(phi[15] * th[15] + phi[17] * th[17]) if len(phi) > 17 else 0.0
    upper_air_forcing = (
        float(
            shallow_inv_forcing + phi[19] * th[19] + phi[20] * th[20] + phi[21] * th[21]
            + (phi[23] * th[23] if is_v3_plus else 0.0)
        )
        if is_v2_plus
        else 0.0
    )

    # 3-phase Tempered Bayes pooling with pre-day P0 bucket distribution
    # v4+ precedence: station override (e.g. ZUUU) -> Koppen climate group override -> fleet
    # v6 blends growth/peak/decay via C^inf smooth partition-of-unity spline weights,
    # uses continuous cooling 1 - exp(-cool / 0.85), and convolves remaining-heating-weighted
    # 1°C integer-METAR quantization variance +(1/12)*rem on integer stations.
    ph_key = solar_phase_key(tv)
    pool_st_overrides = mode_doc.get("pooling_station_overrides") or {}
    pool_cg_overrides = mode_doc.get("pooling_climate_overrides") or {}
    station_cg = (artifact.get("station_climate_groups") or {}).get(st)

    def _eta_for_phase(pk_name: str) -> np.ndarray:
        raw_vec = (
            (pool_st_overrides.get(st) or {}).get(pk_name)
            or ((pool_cg_overrides.get(station_cg) or {}).get(pk_name) if station_cg else None)
            or mode_doc["pooling_fleet"][pk_name]
        )
        return np.asarray(raw_vec, dtype=float)

    if is_v6_art:
        w_g, w_p, w_d = smooth_phase_weights(tv)
        eta = w_g * _eta_for_phase("growth") + w_p * _eta_for_phase("peak") + w_d * _eta_for_phase("decay")
    else:
        w_g, w_p, w_d = smooth_phase_weights(tv)
        eta = _eta_for_phase(ph_key)

    cool_feat = (1.0 - math.exp(-cool / COOL_DECAY_C)) if is_v6_art else (1.0 if cool > 0.0 else 0.0)
    seb_cal_map = mode_doc.get("seb_standalone_calibration") if isinstance(mode_doc.get("seb_standalone_calibration"), Mapping) else None
    if seb_cal_map is not None and set(seb_cal_map.keys()) == set(PHASE_KEYS):
        cal_vec = (
            w_g * np.asarray(seb_cal_map["growth"], dtype=float)
            + w_p * np.asarray(seb_cal_map["peak"], dtype=float)
            + w_d * np.asarray(seb_cal_map["decay"], dtype=float)
        )
        c_loc_seb = float(cal_vec[4]) if len(cal_vec) >= 5 else 0.0
        mu_fut_eff = mu_fut + c_loc_seb * (1.0 - cool_feat) + float(cal_vec[0]) * rad_forcing * rem
        lk_seb = max(-0.85, min(0.85, float(cal_vec[1] + cal_vec[2] * rem + cal_vec[3] * (tv * rem))))
        sigma_fut_eff = max(sigma_fut * math.exp(lk_seb), 1e-5)
        sigma_fut_half_eff = max(sigma_fut * math.exp(0.5 * lk_seb), 1e-5)
        expected_tmax_eff = censored_student_t_expectation(mu_fut_eff, sigma_fut_eff, nu, rm)
    else:
        mu_fut_eff = mu_fut
        sigma_fut_eff = sigma_fut
        sigma_fut_half_eff = sigma_fut
        expected_tmax_eff = raw_expected_tmax
    e0, e1, e2, e_cool, c_off, c_deshrink, b_rad, k0, k1, k_mid, k_p0 = [float(v) for v in eta[:11]]
    is_v4_pool = len(eta) >= N_POOL_PARAMS
    k_dis_cold = max(0.0, float(eta[11])) if is_v4_pool else 0.0
    lam_lin = (0.35 * float(expit(max(-12.0, min(12.0, float(eta[12])))))) if is_v4_pool else 0.0
    dis_cold = min(4.0, max(0.0, mu_p0_masked - mu_fut)) if is_v4_pool else 0.0
    k_dis_term = k_dis_cold * dis_cold

    w_seb = float(expit(max(-12.0, min(12.0, e0 + e1 * tv + e2 * tv * tv + e_cool * cool_feat))))
    mu_eff = (
        mu_fut
        + c_deshrink * (1.0 - w_seb) * (mu_fut - mu_p0_masked)
        + c_off * (mu_p0_masked - p0_mu)
        + b_rad * rad_forcing * rem
    )
    log_k_hi = 1.4 if is_v4_pool else 1.1
    log_k = max(-1.1, min(log_k_hi, k0 + k1 * rem + k_mid * (tv * rem) + k_p0 * rem * log_sig_p0_rel + k_dis_term))
    sig_base = max(sigma_fut * math.exp(log_k), 1e-5)
    sig_eff = math.sqrt(sig_base * sig_base + (1.0 / 12.0) * rem) if (is_v6_art and is_integer_metar) else sig_base

    log_q = censored_bucket_logprobs(mu_eff, sig_eff, nu, intervals, excluded_indices=sorted(ex_set))
    live_mask = p_m > 0.0
    live_idx = [i for i in range(k_cnt) if live_mask[i]]
    b0 = live_idx[0]

    log_post = np.full(k_cnt, -np.inf, dtype=float)
    log_post[live_mask] = (1.0 - w_seb) * np.log(np.maximum(p_m[live_mask], 1e-300)) + w_seb * log_q[live_mask]
    log_post[live_mask] -= float(logsumexp(log_post[live_mask]))
    p_geo_live = np.exp(log_post[live_mask])

    out = np.zeros(k_cnt, dtype=float)
    if lam_lin > 0.0:
        p_seb_live = np.exp(log_q[live_mask])
        p_seb_live /= max(float(p_seb_live.sum()), 1e-300)
        p_lin_live = (1.0 - w_seb) * p_m[live_mask] + w_seb * p_seb_live
        out[live_mask] = (1.0 - lam_lin) * p_geo_live + lam_lin * p_lin_live
    else:
        out[live_mask] = p_geo_live

    if floor > 0.0 and len(live_idx) > 1:
        out[live_mask] = np.maximum(out[live_mask], float(floor))
        out[~live_mask] = 0.0
        out /= float(out.sum())

    if not np.isfinite(out).all() or np.any(out < 0.0) or abs(float(out.sum()) - 1.0) > 1e-9:
        raise ContractError("seb_p1_posterior_invalid")

    p_peak_locked = float(math.exp(log_q[b0])) if math.isfinite(log_q[b0]) else 0.0
    post_ver = str(artifact.get("posterior_version") or POSTERIOR_VERSION)
    eff_snow_pin = (
        max(0.0, _finite_float(snow_melt_pin, "seb_p1_snow_pin_nonfinite"))
        if snow_melt_pin is not None
        else (max(0.0, float(phi[22])) if is_v3_plus and len(phi) > 22 else 0.0)
    )
    receipt: dict[str, Any] = {
        "schema": INFERENCE_SCHEMA,
        "posterior_version": post_ver,
        "station_id": st,
        "event_date": str(event_date),
        "evidence_mode": evidence_mode,
        "solar_phase": ph_key,
        "tau": round(tv, 5),
        "probabilities": {ordered_buckets[i]: float(out[i]) for i in k_range(k_cnt)},
        "probabilities_vec": [float(v) for v in out],
        "forecast_tmax_c": round(p0_mu, 5),
        "c_fut_max_c": round(cfut, 5),
        "rmax_c": round(rm, 5),
        "rem_climb_c": round(cfut - rm, 5),
        "snow_melt_pin": round(eff_snow_pin, 5),
        "raw_expected_tmax_c": round(raw_expected_tmax, 5),
        "delta_total_c": round(delta_total, 5),
        "sky_forcing_c": round(rad_forcing, 5),
        "rad_forcing_c": round(rad_forcing, 5),
        "wind_forcing_c": round(wind_forcing, 5),
        "wspd_anom_forcing_c": round(wspd_anom_forcing, 5),
        "upper_air_forcing_c": round(upper_air_forcing, 5),
        "shallow_inv_forcing_c": round(shallow_inv_forcing, 5),
        "mu_fut_c": round(mu_fut, 5),
        "sigma_fut_c": round(sigma_fut, 5),
        "nu": round(nu, 4),
        "w_seb": round(w_seb, 5),
        "p_peak_locked": round(p_peak_locked, 5),
        "b0_index": int(b0),
        "excluded_indices": sorted(ex_set),
        "artifact_content_sha256": str(artifact.get("content_sha256") or ""),
    }
    if is_v4_pool:
        receipt["k_dis_cold_term"] = round(k_dis_term, 5)
        receipt["lam_lin"] = round(lam_lin, 5)
        if station_cg:
            receipt["climate_group"] = str(station_cg)
    if is_v5_art:
        receipt["clim_rem_sd_log"] = round(float(x_scale[11]), 5)
        receipt["clim_tail_ext"] = round(float(x_scale[12]), 5)
    if is_v8_plus:
        receipt["u_bsm_rho_logit"] = round(u_bsm, 5)
        receipt["rho_effective"] = round(rho, 5)
    if is_v9_plus or seb_cal_map is not None:
        receipt["mu_fut_eff_c"] = round(mu_fut_eff, 5)
        receipt["sigma_fut_eff_c"] = round(sigma_fut_eff, 5)
        receipt["sigma_fut_half_eff_c"] = round(sigma_fut_half_eff, 5)
        receipt["expected_tmax_eff_c"] = round(expected_tmax_eff, 5)
    return _seal(receipt)


def k_range(n: int) -> range:
    return range(n)


def _load_clim_8yr() -> dict[str, Any]:
    global _CLIM_8YR_CACHE, _CLIM_8YR_MTIME
    sig = None
    if CLIM_8YR_PATH.is_file():
        st_f = CLIM_8YR_PATH.stat()
        sig = (st_f.st_mtime_ns, st_f.st_size)
    if _CLIM_8YR_CACHE is None or _CLIM_8YR_MTIME != sig:
        if CLIM_8YR_PATH.is_file():
            doc = json.loads(CLIM_8YR_PATH.read_text(encoding="utf-8"))
            _CLIM_8YR_CACHE = dict(doc.get("stations") or {})
        else:
            _CLIM_8YR_CACHE = {}
        _CLIM_8YR_MTIME = sig
    return _CLIM_8YR_CACHE


def _compute_clim_scale_v5(
    station_id: str,
    event_date: str,
    eff_local_hour: float,
    rem: float,
    c_fut_max_c: float,
) -> tuple[float, float]:
    """Compute strictly-causal pre-2024 8-year observed climatology scale features:
      - clim_rem_sd_log : log(rem_sd_24(st, m, h) / 1.2)
      - clim_tail_ext   : excess beyond 8yr [tmax_p05, tmax_p95] / tmax_sd * rem
    """
    st_c = _load_clim_8yr().get(str(station_id).strip().upper())
    if not isinstance(st_c, Mapping):
        return 0.0, 0.0
    m_str = str(date.fromisoformat(str(event_date)).month)
    mc = (st_c.get("monthly") or {}).get(m_str)
    if not isinstance(mc, Mapping):
        return 0.0, 0.0
    rem_sd_24 = mc.get("rem_sd_24") or ()
    if len(rem_sd_24) == 24:
        hf = max(0.0, min(23.0, float(eff_local_hour)))
        h0 = int(hf)
        h1 = min(23, h0 + 1)
        frac = hf - float(h0)
        rem_sd = max(0.20, (1.0 - frac) * float(rem_sd_24[h0]) + frac * float(rem_sd_24[h1]))
        clim_rem_sd_log = max(-1.8, min(1.2, math.log(rem_sd / 1.2)))
    else:
        clim_rem_sd_log = 0.0
    tmax_p05 = float(mc.get("tmax_p05", -50.0))
    tmax_p95 = float(mc.get("tmax_p95", 50.0))
    tmax_sd = max(1.0, float(mc.get("tmax_sd", 3.0)))
    tail_exc = max(0.0, float(c_fut_max_c) - tmax_p95) + max(0.0, tmax_p05 - float(c_fut_max_c))
    clim_tail_ext = max(0.0, min(2.0, tail_exc / tmax_sd)) * float(rem)
    return round(clim_rem_sd_log, 6), round(clim_tail_ext, 6)


def _load_station_elevations() -> dict[str, float]:
    global _STATION_ELEV_CACHE, _STATION_ELEV_MTIME
    sig = None
    if TERRAIN_PATH.is_file():
        st_f = TERRAIN_PATH.stat()
        sig = (st_f.st_mtime_ns, st_f.st_size)
    if _STATION_ELEV_CACHE is None or _STATION_ELEV_MTIME != sig:
        elevs: dict[str, float] = {}
        if TERRAIN_PATH.is_file():
            doc = json.loads(TERRAIN_PATH.read_text(encoding="utf-8"))
            for sys_map in (doc.get("systems") or {}).values():
                if not isinstance(sys_map, Mapping):
                    continue
                for st_id, rec in sys_map.items():
                    if isinstance(rec, Mapping) and rec.get("station_elevation_m") is not None:
                        elevs[str(st_id).upper()] = float(rec["station_elevation_m"])
        _STATION_ELEV_CACHE = elevs
        _STATION_ELEV_MTIME = sig
    return _STATION_ELEV_CACHE


def compute_upper_air_operators_v3(
    *,
    elevation_m: float,
    hour: int,
    tau: float,
    rem: float,
    act: float,
    t_obs_c: float,
    c_fut_max_c: float,
    low_obs: float,
    rh_obs_pct: float | None,
    upper_air_24h: Mapping[str, Sequence[float | None]] | None,
    t_sunrise: float = 6.5,
    t_noon: float = 12.5,
    t_cutoff: float = 16.5,
    cap_warm_adv: bool = True,
) -> tuple[tuple[float, float, float, float], tuple[float, float], float]:
    """Solar-adaptive upper-air & BLH physical operator builder shared by v3 training and live P1."""
    if not upper_air_24h:
        return (0.0, 0.0, 0.0, 0.0), (0.0, 0.0), 0.0

    t850 = upper_air_24h.get("t850_c") or ()
    t925 = upper_air_24h.get("t925_c") or ()
    t700 = upper_air_24h.get("t700_c") or ()
    blh = upper_air_24h.get("blh_m") or ()
    if len(t850) < 24 and len(t700) < 24:
        return (0.0, 0.0, 0.0, 0.0), (0.0, 0.0), 0.0

    h_c = max(0, min(23, int(hour)))
    elev = float(elevation_m)

    if elev >= 950.0:
        up_arr, z_up = (t700, 3010.0) if (len(t700) == 24 and t700[h_c] is not None) else (t850, 1500.0)
        if elev >= 1350.0 or len(t850) < 24 or t850[h_c] is None:
            low_arr, z_low = up_arr, z_up
        else:
            low_arr, z_low = t850, 1500.0
    else:
        up_arr, z_up = t850, 1460.0
        if elev < 550.0 and len(t925) == 24 and t925[h_c] is not None:
            low_arr, z_low = t925, 760.0
        else:
            low_arr, z_low = t850, 1460.0

    t_low_now = low_arr[h_c] if h_c < len(low_arr) else None
    if t_low_now is None:
        return (0.0, 0.0, 0.0, 0.0), (0.0, 0.0), 0.0

    h_pk_lo = max(8, min(15, int(round(float(t_noon) - 1.0))))
    h_pk_hi = max(h_pk_lo + 1, min(21, int(round(float(t_cutoff)))))
    blh_aft = [float(blh[k]) for k in range(h_pk_lo, h_pk_hi + 1) if k < len(blh) and blh[k] is not None]
    blh_pk = max(blh_aft) if blh_aft else 900.0

    dz_low = max(100.0, z_low - elev)
    inv_excess_c = (float(t_low_now) + 0.0060 * dz_low) - float(t_obs_c)
    s_inv = max(0.0, min(2.0, (inv_excess_c - 1.0) / 4.0))

    rh_wet = max(0.0, min(1.0, (float(rh_obs_pct) - 60.0) / 40.0)) if rh_obs_pct is not None else 0.3
    moist_trap = 0.30 + 0.70 * max(max(0.0, min(1.0, float(low_obs))), rh_wet)
    f_shallow = max(0.0, min(1.3, (800.0 - blh_pk) / 550.0))
    shallow_inv_trap = max(0.0, min(2.0, s_inv * f_shallow * moist_trap)) * float(act)

    dz_up = max(200.0, z_up - elev)
    pk_start = min(h_pk_hi, max(h_pk_lo, h_c))
    pot_vals = [
        float(up_arr[k]) + 0.0095 * dz_up
        for k in range(pk_start, h_pk_hi + 1)
        if k < len(up_arr) and up_arr[k] is not None
    ]
    theta_up_pk = max(pot_vals) if pot_vals else (float(t_low_now) + 0.0095 * dz_low)
    e_pot = max(0.0, min(1.8, (theta_up_pk - float(c_fut_max_c)) / 3.5))
    f_deep = max(0.0, min(1.5, (blh_pk - 850.0) / 900.0))
    # v20 CLEAN_CORE (D1c_P19_SQ_OVC): nonlinear overcast-zeroing optical gate (1 - lo^2)
    # strictly zeros deep-mix surge under 100% overcast while preserving scattered-cloud convection.
    lo_dm = max(0.0, min(1.0, float(low_obs)))
    deep_mix_surge = max(0.0, min(2.0, f_deep * e_pot * max(0.0, 1.0 - lo_dm * lo_dm))) * float(act)

    h_early = max(5, min(10, int(round(float(t_sunrise) + 0.5))))
    h_late = max(h_early + 3, min(21, int(round(float(t_cutoff) - 0.5))))
    t_up_e = up_arr[h_early] if h_early < len(up_arr) else None
    t_up_l = up_arr[h_late] if h_late < len(up_arr) else None
    if t_up_e is not None and t_up_l is not None:
        upper_adv_raw = max(-2.0, min(2.0, (float(t_up_l) - float(t_up_e)) / 3.5))
    else:
        upper_adv_raw = 0.0
    upper_adv_trend = upper_adv_raw * float(act)
    if cap_warm_adv and upper_adv_trend > 0.0:
        lo_c = max(0.0, min(1.0, float(low_obs)))
        s_inv_raw = (shallow_inv_trap / float(act)) if float(act) > 1e-4 else 0.0
        cap_20 = max(0.0, min(1.0, (1.0 - 0.75 * (lo_c ** 1.2)) * math.exp(-0.65 * max(0.0, s_inv_raw))))
        upper_adv_trend = upper_adv_trend * cap_20

    blh_vent_anom = max(-1.2, min(1.8, (blh_pk - 950.0) / 750.0)) * float(act)

    shallow_blh_sc = max(-1.0, min(1.2, (700.0 - blh_pk) / 550.0)) * float(rem)
    z_brk = (blh_pk - 700.0) / 380.0
    inv_breakup_uncert = max(0.0, min(1.8, s_inv * math.exp(-(z_brk * z_brk)))) * float(rem)

    return (
        (
            round(shallow_inv_trap, 6),
            round(deep_mix_surge, 6),
            round(upper_adv_trend, 6),
            round(blh_vent_anom, 6),
        ),
        (
            round(shallow_blh_sc, 6),
            round(inv_breakup_uncert, 6),
        ),
        round(upper_adv_raw, 6),
    )


def _load_station_meta() -> dict[str, dict[str, Any]]:
    global _STATION_META_CACHE, _STATION_META_MTIME
    st_f = ARCHETYPES_PATH.stat()
    sig = (st_f.st_mtime_ns, st_f.st_size)
    if _STATION_META_CACHE is None or _STATION_META_MTIME != sig:
        doc = json.loads(ARCHETYPES_PATH.read_text(encoding="utf-8"))
        _STATION_META_CACHE = dict(doc.get("stations") or {})
        _STATION_META_MTIME = sig
    return _STATION_META_CACHE


# Frozen v3 geographic wind sectors matching sealed config/artifacts/p0_seb_bayes_v3.json
# (29 onshore sea/lake/estuary + 13 Foehn/dryline stations) so live P1 receipts stay
# 100% hash-invariant while diagnostic SEB-BSM profiles evolve independently.
_V3_GEO_ONSHORE: dict[str, tuple[float, float]] = {
    "CYYZ": (110.0, 210.0),
    "EGLC": (45.0, 135.0),
    "EHAM": (260.0, 350.0),
    "FACT": (170.0, 290.0),
    "KHOU": (110.0, 195.0),
    "KLAX": (210.0, 295.0),
    "KLGA": (85.0, 185.0),
    "KMIA": (55.0, 155.0),
    "KORD": (30.0, 130.0),
    "KSEA": (215.0, 320.0),
    "KSFO": (240.0, 325.0),
    "LLBG": (245.0, 335.0),
    "LTFM": (315.0, 55.0),
    "MPMG": (120.0, 210.0),
    "NZWN": (145.0, 225.0),
    "OEJN": (240.0, 335.0),
    "OPKC": (195.0, 275.0),
    "RCSS": (15.0, 95.0),
    "RJTT": (90.0, 195.0),
    "RKPK": (115.0, 215.0),
    "RKSI": (210.0, 305.0),
    "RPLL": (230.0, 310.0),
    "SAEZ": (20.0, 130.0),
    "WMKK": (200.0, 295.0),
    "WSSS": (80.0, 185.0),
    "ZGGG": (135.0, 225.0),
    "ZGSZ": (155.0, 260.0),
    "ZSPD": (55.0, 155.0),
    "ZSQD": (105.0, 205.0),
}

_V3_GEO_WARM_OFFSHORE: dict[str, tuple[float, float]] = {
    "CYYZ": (220.0, 310.0),
    "EGLC": (180.0, 255.0),
    "EHAM": (120.0, 210.0),
    "FACT": (15.0, 110.0),
    "KHOU": (235.0, 320.0),
    "KLAX": (20.0, 105.0),
    "KLGA": (215.0, 290.0),
    "KMIA": (215.0, 300.0),
    "KORD": (180.0, 265.0),
    "KSEA": (70.0, 165.0),
    "KSFO": (30.0, 120.0),
    "LLBG": (75.0, 160.0),
    "LTFM": (160.0, 240.0),
    "MPMG": (315.0, 45.0),
    "NZWN": (320.0, 35.0),
    "OEJN": (45.0, 135.0),
    "OPKC": (15.0, 105.0),
    "RCSS": (190.0, 270.0),
    "RJTT": (250.0, 330.0),
    "RKPK": (260.0, 340.0),
    "RKSI": (50.0, 140.0),
    "RPLL": (50.0, 130.0),
    "SAEZ": (290.0, 20.0),
    "WMKK": (40.0, 140.0),
    "WSSS": (260.0, 340.0),
    "ZGGG": (295.0, 25.0),
    "ZGSZ": (15.0, 90.0),
    "ZSPD": (200.0, 285.0),
    "ZSQD": (265.0, 345.0),
}

_V3_GEO_DOWNSLOPE_FOEHN: dict[str, tuple[float, float]] = {
    "KDEN": (235.0, 320.0),
    "KBKF": (235.0, 320.0),
    "ZBAA": (285.0, 350.0),
    "LIMC": (325.0, 40.0),
    "EDDM": (145.0, 225.0),
    "KAUS": (235.0, 305.0),
    "KDAL": (230.0, 300.0),
    "KLAX": (25.0, 95.0),
    "KSFO": (30.0, 110.0),
    "FACT": (20.0, 105.0),
    "RJTT": (265.0, 335.0),
    "ZUUU": (280.0, 355.0),
    "ZUCK": (280.0, 355.0),
}


def _load_geo_sectors() -> tuple[dict[str, tuple[float, float]], dict[str, tuple[float, float]], dict[str, tuple[float, float]]]:
    global _GEO_SECTORS_CACHE
    if _GEO_SECTORS_CACHE is None:
        _GEO_SECTORS_CACHE = (
            dict(_V3_GEO_ONSHORE),
            dict(_V3_GEO_WARM_OFFSHORE),
            dict(_V3_GEO_DOWNSLOPE_FOEHN),
        )
    return _GEO_SECTORS_CACHE


def v15_foehn_warm_configured(station_id: str) -> bool:
    """v15: phi[6] only exists where a downslope-foehn or warm-offshore sector is configured.

    Stations without either sector no longer inherit the global (135, 225) / (315, 45) default
    warm-sector fallback (humid onshore southerlies were being scored as foehn).
    """
    st = str(station_id).strip().upper()
    _, geo_warm, geo_foehn = _load_geo_sectors()
    return st in geo_warm or st in geo_foehn


_SECTOR_TAPERS_CACHE: dict[float, dict[str, dict[str, tuple[float, float, float, float] | None]]] = {}


def _sector_side_gaps(
    sec: tuple[float, float],
    opp_secs: Sequence[tuple[float, float]],
) -> tuple[float, float]:
    """Angular distance (deg) from sec.lo (CCW) and sec.hi (CW) to nearest opposing sector."""
    if not opp_secs:
        return 180.0, 180.0
    lo = float(sec[0]) % 360.0
    hi = float(sec[1]) % 360.0
    gap_lo = 180.0
    gap_hi = 180.0
    for o_lo_raw, o_hi_raw in opp_secs:
        o_lo = float(o_lo_raw) % 360.0
        o_hi = float(o_hi_raw) % 360.0
        if is_angle_in_sector(lo, o_lo, o_hi):
            gap_lo = 0.0
        else:
            gap_lo = min(gap_lo, (lo - o_hi) % 360.0)
        if is_angle_in_sector(hi, o_lo, o_hi):
            gap_hi = 0.0
        else:
            gap_hi = min(gap_hi, (o_lo - hi) % 360.0)
    return float(gap_lo), float(gap_hi)


def build_station_sector_tapers(
    taper_max: float = V25_WIND_SECTOR_TAPER_MAX_DEG,
) -> dict[str, dict[str, tuple[float, float, float, float] | None]]:
    """Return per-station (lo, hi, taper_lo, taper_hi) for onshore, warm, foehn sectors.

    Gap-safe C^1 cosine taper (v25 COS25, 0 extra fitted DOF):
      taper_side = min(taper_max, 0.5 * gap_to_opposing_sector)
    guarantees zero taper-induced simultaneous activation of opposing onshore cooling vs
    warm-offshore / downslope-foehn heating (e.g. SAEZ 0 deg shared edge -> 0 deg taper,
    CYYZ 10 deg gap -> 5 deg each, KLGA 30 deg gap -> 15 deg each, KLAX full 25 deg taper).
    """
    t_key = float(taper_max)
    cached = _SECTOR_TAPERS_CACHE.get(t_key)
    if cached is not None:
        return cached
    meta_all = _load_station_meta()
    geo_on, geo_wa, geo_fn = _load_geo_sectors()
    out: dict[str, dict[str, tuple[float, float, float, float] | None]] = {}
    for st, minfo in meta_all.items():
        hemi = str(minfo.get("hemisphere", "N")).upper()
        osec = geo_on.get(st)
        fsec = geo_fn.get(st)
        wsec = geo_wa.get(st, (135.0, 225.0) if hemi == "N" else (315.0, 45.0))
        cfg6 = v15_foehn_warm_configured(st)
        warm_opps = ([wsec] if cfg6 else []) + ([fsec] if fsec is not None else [])
        on_opps = [osec] if osec is not None else []

        on_t = None
        if osec is not None:
            glo, ghi = _sector_side_gaps(osec, warm_opps)
            on_t = (float(osec[0]), float(osec[1]), min(t_key, 0.5 * glo), min(t_key, 0.5 * ghi))
        wa_t = None
        if cfg6 and wsec is not None:
            glo, ghi = _sector_side_gaps(wsec, on_opps)
            wa_t = (float(wsec[0]), float(wsec[1]), min(t_key, 0.5 * glo), min(t_key, 0.5 * ghi))
        fn_t = None
        if fsec is not None:
            glo, ghi = _sector_side_gaps(fsec, on_opps)
            fn_t = (float(fsec[0]), float(fsec[1]), min(t_key, 0.5 * glo), min(t_key, 0.5 * ghi))
        out[st] = {"onshore": on_t, "warm": wa_t, "foehn": fn_t}
    _SECTOR_TAPERS_CACHE[t_key] = out
    return out


def station_sector_taper_spec(
    station_id: str,
    *,
    hemisphere: str = "N",
    taper_max: float = V25_WIND_SECTOR_TAPER_MAX_DEG,
) -> dict[str, tuple[float, float, float, float] | None]:
    """Lookup (or compute for unknown synthetic station) the COS25 taper specs for one station."""
    st = str(station_id).strip().upper()
    tapers = build_station_sector_tapers(taper_max)
    if st in tapers:
        return tapers[st]
    t_key = float(taper_max)
    geo_on, geo_wa, geo_fn = _load_geo_sectors()
    hemi = str(hemisphere).upper()
    osec = geo_on.get(st)
    fsec = geo_fn.get(st)
    wsec = geo_wa.get(st, (135.0, 225.0) if hemi == "N" else (315.0, 45.0))
    cfg6 = v15_foehn_warm_configured(st)
    warm_opps = ([wsec] if cfg6 else []) + ([fsec] if fsec is not None else [])
    on_opps = [osec] if osec is not None else []
    on_t = None
    if osec is not None:
        glo, ghi = _sector_side_gaps(osec, warm_opps)
        on_t = (float(osec[0]), float(osec[1]), min(t_key, 0.5 * glo), min(t_key, 0.5 * ghi))
    wa_t = None
    if cfg6 and wsec is not None:
        glo, ghi = _sector_side_gaps(wsec, on_opps)
        wa_t = (float(wsec[0]), float(wsec[1]), min(t_key, 0.5 * glo), min(t_key, 0.5 * ghi))
    fn_t = None
    if fsec is not None:
        glo, ghi = _sector_side_gaps(fsec, on_opps)
        fn_t = (float(fsec[0]), float(fsec[1]), min(t_key, 0.5 * glo), min(t_key, 0.5 * ghi))
    return {"onshore": on_t, "warm": wa_t, "foehn": fn_t}


def sector_cos_gate(
    wdir: float | None,
    spec: tuple[float, float, float, float] | None,
) -> float:
    """Gap-safe C^1 cosine directional gate in [0, 1] for wind direction `wdir` (deg)."""
    if spec is None or wdir is None:
        return 0.0
    lo, hi, t_lo, t_hi = spec
    if is_angle_in_sector(float(wdir), lo, hi):
        return 1.0
    deg = float(wdir) % 360.0
    lo_m = float(lo) % 360.0
    hi_m = float(hi) % 360.0
    d_lo = (lo_m - deg) % 360.0
    d_hi = (deg - hi_m) % 360.0
    if d_lo <= d_hi:
        if t_lo <= 1e-6 or d_lo >= t_lo:
            return 0.0
        return 0.5 * (1.0 + math.cos(math.pi * d_lo / t_lo))
    if t_hi <= 1e-6 or d_hi >= t_hi:
        return 0.0
    return 0.5 * (1.0 + math.cos(math.pi * d_hi / t_hi))


def compute_sb_tau_smooth_gate(tau: float) -> float:
    """v25 S2_COS25_SBSMOOTH: smooth C^inf sea-breeze thermal-capping maturity gate on phi[5]
    (sb_onshore): expit((tau - 0.22) / 0.06) * expit((0.94 - tau) / 0.04) in (0, 1).
    """
    t = float(tau)
    g_open = float(expit(max(-20.0, min(20.0, (t - 0.22) / 0.06))))
    g_close = float(expit(max(-20.0, min(20.0, (0.94 - t) / 0.04))))
    return float(g_open * g_close)


def v25_purify_phi(phi: Sequence[float], station_id: str, *, metar_only: bool = False) -> list[float]:
    """v25 symmetric dual-mode in-place slot freeze (identical slot mask to v24)."""
    return v24_purify_phi(phi, station_id, metar_only=metar_only)


def compute_v26_dryline_bowen_gate(dd_c: float | None) -> float:
    """v26 M3_PHI9_DD_DRYLINE (0 DOF): continuous dry-air dewpoint-depression gate on phi[9] (bowen_dry_anom).

    g_dry = expit(clip((dd - 5.5) / 2.0, -20.0, 20.0)) when dd is finite; fallback 0.50 when dewpoint is missing.
    Suppresses humid-regime sign reversal while preserving full dryline/monsoon sensible-heating sensitivity.
    """
    if dd_c is None or not math.isfinite(float(dd_c)):
        return 0.50
    return float(expit(max(-20.0, min(20.0, (float(dd_c) - 5.5) / 2.0))))


def compute_v26_cb_evap_gate(dd_c: float | None) -> float:
    """v26 H2b_CB_EVAP (0 DOF): continuous sub-cloud dry-evaporation cold-pool gate on phi[26] (conv_cb).

    g_evap = expit(clip((clip(dd, 0.0, 35.0) - 5.0) / 3.0, -20.0, 20.0)) when dd is finite;
    fallback dd = 8.0 (expit(1.0) ~= 0.731059) when dewpoint is missing.
    """
    if dd_c is None or not math.isfinite(float(dd_c)):
        dd_eff = 8.0
    else:
        dd_eff = max(0.0, min(35.0, float(dd_c)))
    return float(expit(max(-20.0, min(20.0, (dd_eff - 5.0) / 3.0))))


def compute_v26_lowsun_adv_deadzone(solar_elev_deg: float | None) -> float:
    """v26 C3_LOWSUN_ADV (0 DOF): continuous solar-elevation deadzone dz_el in [0.04, 0.25] for 3rd-state pi_adv.

    dz_el = 0.04 + 0.21 * expit(clip((sin(radians(clip(el, 0, 90))) - sin(14 deg)) / 0.06, -20.0, 20.0)).
    At high sun, dz_el -> 0.25 (matching v21..v25); at low sun / winter high-lat, dz_el lowers smoothly
    toward 0.04 so genuine frontal warming breakthroughs activate pi_adv without modifying left-branch mu_lock.
    """
    el = float(solar_elev_deg) if (solar_elev_deg is not None and math.isfinite(float(solar_elev_deg))) else 0.0
    sin_el = math.sin(math.radians(max(0.0, min(90.0, el))))
    return float(0.04 + 0.21 * float(expit(max(-20.0, min(20.0, (sin_el - V26_LOWSUN_SIN14) / 0.06)))))


def compute_v26_lowsun_eff_slope(raw_slope_anom: float, solar_elev_deg: float | None) -> float:
    """v26 C3_LOWSUN_ADV (0 DOF): effective slope anomaly entering pi_adv surge_v = max(0, sl_eff - 0.25)."""
    sl = float(raw_slope_anom) if math.isfinite(float(raw_slope_anom)) else 0.0
    dz_el = compute_v26_lowsun_adv_deadzone(solar_elev_deg)
    return float(sl + (0.25 - dz_el))


def v26_purify_phi(phi: Sequence[float], station_id: str, *, metar_only: bool = False) -> list[float]:
    """v26 symmetric dual-mode in-place slot freeze (identical slot mask to v24/v25)."""
    return v24_purify_phi(phi, station_id, metar_only=metar_only)


def v15_purify_phi(phi: Sequence[float], station_id: str) -> list[float]:
    """v15 in-place slot freeze: zero retired slots and unconfigured-station phi[6]; indices never shift."""
    out = [float(v) for v in phi]
    for j in V15_RETIRED_MEAN_SLOTS:
        if j < len(out):
            out[j] = 0.0
    if len(out) > 6 and not v15_foehn_warm_configured(station_id):
        out[6] = 0.0
    return out


def v18_purify_phi(phi: Sequence[float], station_id: str) -> list[float]:
    """v18 in-place slot freeze: zero retired slots (2, 15, 17, 23, 25) and unconfigured-station phi[6]; indices never shift."""
    out = [float(v) for v in phi]
    for j in V18_RETIRED_MEAN_SLOTS:
        if j < len(out):
            out[j] = 0.0
    if len(out) > 6 and not v15_foehn_warm_configured(station_id):
        out[6] = 0.0
    return out


def v24_purify_phi(phi: Sequence[float], station_id: str, *, metar_only: bool = False) -> list[float]:
    """v24 symmetric dual-mode in-place slot freeze (indices never shift):
    - BOTH FULL_SAT and METAR_ONLY_NO_SAT: zero V24_RETIRED_MEAN_SLOTS (2, 10, 14, 15, 17, 21, 23, 25)
      and unconfigured phi[6], keeping phi[26] (conv_cb_speci <= 0) active on BOTH modes.
    - METAR_ONLY_NO_SAT additionally zeroes satellite slots [0, 1].
    """
    out = [float(v) for v in phi]
    for j in V24_RETIRED_MEAN_SLOTS:
        if j < len(out):
            out[j] = 0.0
    if metar_only:
        for sj in METAR_ONLY_SAT_MEAN_SLOTS:
            if sj < len(out):
                out[sj] = 0.0
    if len(out) > 6 and not v15_foehn_warm_configured(station_id):
        out[6] = 0.0
    return out


def v22_purify_phi(phi: Sequence[float], station_id: str, *, metar_only: bool = False) -> list[float]:
    """v22 in-place slot freeze (indices never shift):
    - FULL_SAT: zero V22_RETIRED_MEAN_SLOTS (2, 10, 14, 15, 17, 21, 23, 25) and unconfigured phi[6].
    - METAR_ONLY_NO_SAT: frozen v16..v21 carry-forward guard via v19_purify_phi(..., metar_only=True).
    """
    return v19_purify_phi(phi, station_id, metar_only=metar_only)


def v22_mean_sign_violations(
    doc: Mapping[str, Any],
    *,
    tol: float = 0.0,
    dual_mode_v22: bool = False,
) -> list[str]:
    """Every mean theta[0..28] outside v22 monotonic sign bounds.

    Default ``dual_mode_v22=False`` matches sealed v22/v23 (FULL_SAT: V22 0 FREE; METAR_ONLY: v21 carry-forward).
    When ``dual_mode_v22=True``, BOTH FULL_SAT and METAR_ONLY_NO_SAT are checked strictly against V22_THETA_SIGN_BOUNDS
    (plus METAR_ONLY_NO_SAT satellite slots [0, 1] == 0.0).
    """
    if not dual_mode_v22:
        return v19_sign_violations(doc, tol=tol)
    bad: list[str] = []
    modes = doc.get("modes") if isinstance(doc, Mapping) else None
    if not isinstance(modes, Mapping):
        return ["modes_missing"]
    for mode_name in sorted(EVIDENCE_MODES):
        m = modes.get(mode_name)
        if not isinstance(m, Mapping):
            bad.append(f"{mode_name}:missing")
            continue
        vecs: list[tuple[str, Any]] = [("fleet", m.get("physics_fleet"))]
        phys = m.get("physics_by_station_season")
        if isinstance(phys, Mapping):
            vecs.extend(sorted(phys.items()))
        for key, vec in vecs:
            if not isinstance(vec, Sequence) or isinstance(vec, (str, bytes)):
                bad.append(f"{mode_name}:{key}:invalid")
                continue
            for j, (lo, hi) in V22_THETA_SIGN_BOUNDS.items():
                if 4 + j >= len(vec):
                    continue
                val = float(vec[4 + j])
                if lo is not None and val < lo - tol:
                    bad.append(f"{mode_name}:{key}:phi[{j}]={val:.6f}<{lo}")
                if hi is not None and val > hi + tol:
                    bad.append(f"{mode_name}:{key}:phi[{j}]={val:.6f}>{hi}")
            if mode_name == "METAR_ONLY_NO_SAT":
                for sj in METAR_ONLY_SAT_MEAN_SLOTS:
                    if 4 + sj < len(vec) and abs(float(vec[4 + sj])) > tol:
                        bad.append(f"{mode_name}:{key}:sat_phi[{sj}]={float(vec[4 + sj]):.6f}!=0")
    return bad


def build_stage_a_physics_bounds(
    *,
    evidence_mode: str,
    n_mean: int = N_MEAN_FLUX_V12,
    n_sc: int = N_SCALE_FEAT_V12,
    foehn_enabled: bool = True,
    fixed_raw_nu: float | None = None,
    enforce_v22_mean_bounds: bool = True,
) -> list[tuple[float, float]]:
    """Build native L-BFGS-B Stage-A physics bounds identically for FULL_SAT and METAR_ONLY_NO_SAT.

    Native solver constraints enforced on BOTH evidence modes (zero post-hoc clipping):
      - dynamics[1] (a1) >= 0.0: (0.0, 12.0)
      - mean[0..n_mean-1]: V22_THETA_SIGN_BOUNDS (29-dim) or V15_THETA_SIGN_BOUNDS (legacy 24-dim);
        METAR_ONLY_NO_SAT additionally pins satellite slots [0, 1] to (0.0, 0.0);
        unconfigured stations pin foehn_warm [6] to (0.0, 0.0).
      - scale[0..n_sc-1]: V22_SCALE_SIGN_BOUNDS on BOTH modes — uncertainty-widening slots
        [1, 4, 5, 8, 9, 11, 12, 13] >= 0.0 and retired slots [3, 10] strictly (0.0, 0.0) in place.
      - raw_nu: pinned to (fixed_raw_nu, fixed_raw_nu) when pooling fleet nu, else (-2.0, 3.0).
    """
    if evidence_mode not in EVIDENCE_MODES:
        raise ContractError(f"seb_p1_invalid_evidence_mode:{evidence_mode}")
    n_par = 4 + int(n_mean) + int(n_sc) + 1
    bounds: list[tuple[float, float]] = [(-6.0, 6.0)] * n_par
    # Dynamics [a0, a1, a2, b0]: a1 >= 0 natively locked for BOTH FULL_SAT & METAR_ONLY_NO_SAT.
    bounds[0] = (-7.0, 2.0)
    bounds[1] = (0.0, 12.0)
    bounds[2] = (-5.0, 5.0)
    bounds[3] = (-2.0, 2.0)

    mean_sign_map = (
        V22_THETA_SIGN_BOUNDS
        if (enforce_v22_mean_bounds and int(n_mean) == N_MEAN_FLUX_V12)
        else V15_THETA_SIGN_BOUNDS
    )
    for j in range(int(n_mean)):
        lo_box, hi_box = (-6.0, 6.0)
        if j in mean_sign_map:
            s_lo, s_hi = mean_sign_map[j]
            if s_lo is not None:
                lo_box = max(lo_box, float(s_lo))
            if s_hi is not None:
                hi_box = min(hi_box, float(s_hi))
        if evidence_mode == "METAR_ONLY_NO_SAT" and j in METAR_ONLY_SAT_MEAN_SLOTS:
            lo_box, hi_box = (0.0, 0.0)
        if not foehn_enabled and j == 6:
            lo_box, hi_box = (0.0, 0.0)
        bounds[4 + j] = (lo_box, hi_box)

    sc_base = 4 + int(n_mean)
    for k in range(int(n_sc)):
        lo_box, hi_box = (-4.0, 1.0) if k == 0 else (-6.0, 6.0)
        if k in V22_SCALE_SIGN_BOUNDS:
            s_lo, s_hi = V22_SCALE_SIGN_BOUNDS[k]
            if s_lo is not None:
                lo_box = max(lo_box, float(s_lo))
            if s_hi is not None:
                hi_box = min(hi_box, float(s_hi))
        bounds[sc_base + k] = (lo_box, hi_box)

    if fixed_raw_nu is not None:
        nu_v = float(fixed_raw_nu)
        bounds[sc_base + int(n_sc)] = (nu_v, nu_v)
    else:
        bounds[sc_base + int(n_sc)] = (-2.0, 3.0)
    return bounds


def build_stage_a_mixture_bounds(*, evidence_mode: str) -> dict[str, list[tuple[float, float]]]:
    """Build native L-BFGS-B Stage-A mixture & s_cal bounds symmetrically for FULL_SAT and METAR_ONLY_NO_SAT.

    Natively locks:
      - mixture_params[1] (a1_zbrk) >= 0.0: (0.0, 3.0)
      - mixture_params[2] (a2_zdry) == 0.0: (0.0, 0.0)
      - mixture_params[3] (k_brk)   >= 0.0: (0.0, 4.0)
      - adv_mixture_params[1] (b2_ua_adv) >= 0.0: (0.0, 3.0)
      - adv_mixture_params[2] (k1_cold_gap_adv) in (0.0, 3.0)
    """
    if evidence_mode not in EVIDENCE_MODES:
        raise ContractError(f"seb_p1_invalid_evidence_mode:{evidence_mode}")
    mix4 = [(-6.0, 4.0), (0.0, 3.0), (0.0, 0.0), (0.0, 4.0)]
    scal3 = [(-0.85, 0.85), (-0.85, 1.0), (-0.85, 1.2)]
    adv3 = [(-6.0, 4.0), (0.0, 3.0), (0.0, 3.0)]
    x6 = [mix4[0], mix4[1], mix4[3], *scal3]
    x9 = [*x6, *adv3]
    return {
        "mixture_params": mix4,
        "s_cal_oof_3": scal3,
        "adv_mixture_params": adv3,
        "x6": x6,
        "x9": x9,
    }


def v22_scale_sign_violations(
    doc: Mapping[str, Any],
    *,
    tol: float = 0.0,
    modes: Sequence[str] | None = None,
    require_pooled_nu: bool = True,
    scale_bounds: Mapping[int, tuple[float | None, float | None]] | None = None,
) -> list[str]:
    """Every scale weight outside V22/V29 scale sign bounds, nonzero retired slots, or non-pooled nu.

    Automatically enforces ``V29_SCALE_SIGN_BOUNDS`` (``xsc[6,7] >= 0``, retired ``xsc[14] == 0``)
    for ``v29+`` artifacts and ``V22_SCALE_SIGN_BOUNDS`` for ``v22..v28``.
    """
    bad: list[str] = []
    modes_doc = doc.get("modes") if isinstance(doc, Mapping) else None
    if not isinstance(modes_doc, Mapping):
        return ["modes_missing"]
    eff_bounds = (
        scale_bounds
        if scale_bounds is not None
        else (V29_SCALE_SIGN_BOUNDS if schema_version_num(str(doc.get("schema") or "")) >= 29 else V22_SCALE_SIGN_BOUNDS)
    )
    target_modes = ("FULL_SAT",) if modes is None else tuple(sorted(set(modes)))
    for mode_name in target_modes:
        m = modes_doc.get(mode_name)
        if not isinstance(m, Mapping):
            bad.append(f"{mode_name}:missing")
            continue
        fleet = m.get("physics_fleet")
        if not isinstance(fleet, Sequence) or isinstance(fleet, (str, bytes)) or len(fleet) < 49:
            bad.append(f"{mode_name}:fleet:invalid")
            continue
        fl_nu = float(fleet[48])
        vecs: list[tuple[str, Any]] = [("fleet", fleet)]
        phys = m.get("physics_by_station_season")
        if isinstance(phys, Mapping):
            vecs.extend(sorted(phys.items()))
        for key, vec in vecs:
            if not isinstance(vec, Sequence) or isinstance(vec, (str, bytes)) or len(vec) < 49:
                bad.append(f"{mode_name}:{key}:invalid")
                continue
            for k, (lo, hi) in eff_bounds.items():
                val = float(vec[33 + k])
                if lo is not None and val < lo - tol:
                    bad.append(f"{mode_name}:{key}:xsc[{k}]={val:.6f}<{lo}")
                if hi is not None and val > hi + tol:
                    bad.append(f"{mode_name}:{key}:xsc[{k}]={val:.6f}>{hi}")
            if require_pooled_nu and abs(float(vec[48]) - fl_nu) > max(tol, 1e-9):
                bad.append(f"{mode_name}:{key}:nu_not_pooled:{float(vec[48]):.6f}!={fl_nu:.6f}")
    return bad


def v29_scale_sign_violations(
    doc: Mapping[str, Any],
    *,
    tol: float = 0.0,
    modes: Sequence[str] = ("FULL_SAT", "METAR_ONLY_NO_SAT"),
    require_pooled_nu: bool = True,
) -> list[str]:
    """Strict v29 scale monotonic gate (``V29_SCALE_SIGN_BOUNDS``: ``xsc[6,7]>=0``, retired ``[3,10,14]==0``)."""
    return v22_scale_sign_violations(
        doc,
        tol=tol,
        modes=modes,
        require_pooled_nu=require_pooled_nu,
        scale_bounds=V29_SCALE_SIGN_BOUNDS,
    )


def stage_a_dual_mode_sign_violations(
    doc: Mapping[str, Any],
    *,
    tol: float = 0.0,
    modes: Sequence[str] = ("FULL_SAT", "METAR_ONLY_NO_SAT"),
    require_pooled_nu: bool = True,
    enforce_v22_mean_for_metar_only: bool = True,
) -> list[str]:
    """Strict Stage-A monotonic gate across BOTH FULL_SAT and METAR_ONLY_NO_SAT.

    Checks every vector (fleet + all station-seasons) and global mixture params for:
      1. dynamics[1] = a1 >= 0.0
      2. mean theta[0..28] in V22_THETA_SIGN_BOUNDS (plus METAR_ONLY_NO_SAT sat slots [0,1] == 0.0)
      3. scale xsc[0..14] in V22_SCALE_SIGN_BOUNDS (8 cols >= 0.0, retired [3,10] == 0.0, pooled nu)
      4. mixture_params[1] >= 0.0, mixture_params[2] >= 0.0, mixture_params[3] >= 0.0
      5. adv_mixture_params (when present): b2_ua_adv >= 0.0, 0.0 <= k1_cold_gap_adv <= 3.0
    """
    bad: list[str] = []
    modes_doc = doc.get("modes") if isinstance(doc, Mapping) else None
    if not isinstance(modes_doc, Mapping):
        return ["modes_missing"]
    target_modes = tuple(sorted(set(modes)))
    for mode_name in target_modes:
        m = modes_doc.get(mode_name)
        if not isinstance(m, Mapping):
            bad.append(f"{mode_name}:missing")
            continue
        fleet = m.get("physics_fleet")
        vecs: list[tuple[str, Any]] = [("fleet", fleet)]
        phys = m.get("physics_by_station_season")
        if isinstance(phys, Mapping):
            vecs.extend(sorted(phys.items()))
        mean_bounds = (
            V22_THETA_SIGN_BOUNDS
            if (mode_name == "FULL_SAT" or enforce_v22_mean_for_metar_only)
            else V15_THETA_SIGN_BOUNDS
        )
        for key, vec in vecs:
            if not isinstance(vec, Sequence) or isinstance(vec, (str, bytes)) or len(vec) < 49:
                bad.append(f"{mode_name}:{key}:invalid")
                continue
            for di, (dlo, dhi) in V22_DYNAMICS_SIGN_BOUNDS.items():
                dval = float(vec[di])
                if dlo is not None and dval < dlo - tol:
                    bad.append(f"{mode_name}:{key}:dyn[{di}]={dval:.6f}<{dlo}")
                if dhi is not None and dval > dhi + tol:
                    bad.append(f"{mode_name}:{key}:dyn[{di}]={dval:.6f}>{dhi}")
            for j, (lo, hi) in mean_bounds.items():
                val = float(vec[4 + j])
                if lo is not None and val < lo - tol:
                    bad.append(f"{mode_name}:{key}:phi[{j}]={val:.6f}<{lo}")
                if hi is not None and val > hi + tol:
                    bad.append(f"{mode_name}:{key}:phi[{j}]={val:.6f}>{hi}")
            if mode_name == "METAR_ONLY_NO_SAT":
                for sj in METAR_ONLY_SAT_MEAN_SLOTS:
                    sval = float(vec[4 + sj])
                    if abs(sval) > tol:
                        bad.append(f"{mode_name}:{key}:sat_phi[{sj}]={sval:.6f}!=0")
        mix_par = m.get("mixture_params")
        if not isinstance(mix_par, Sequence) or isinstance(mix_par, (str, bytes)) or len(mix_par) != N_MIXTURE_PARAMS_V11:
            bad.append(f"{mode_name}:mixture_params:invalid")
        else:
            for mi, (mlo, mhi) in V22_MIXTURE_SIGN_BOUNDS.items():
                mval = float(mix_par[mi])
                if mlo is not None and mval < mlo - tol:
                    bad.append(f"{mode_name}:mixture_params[{mi}]={mval:.6f}<{mlo}")
                if mhi is not None and mval > mhi + tol:
                    bad.append(f"{mode_name}:mixture_params[{mi}]={mval:.6f}>{mhi}")
        adv_par = m.get("adv_mixture_params")
        if adv_par is not None:
            if not isinstance(adv_par, Sequence) or isinstance(adv_par, (str, bytes)) or len(adv_par) != N_ADV_MIXTURE_PARAMS_V21:
                bad.append(f"{mode_name}:adv_mixture_params:invalid")
            else:
                for ai, (alo, ahi) in V22_ADV_MIXTURE_SIGN_BOUNDS.items():
                    aval = float(adv_par[ai])
                    if alo is not None and aval < alo - tol:
                        bad.append(f"{mode_name}:adv_mixture_params[{ai}]={aval:.6f}<{alo}")
                    if ahi is not None and aval > ahi + tol:
                        bad.append(f"{mode_name}:adv_mixture_params[{ai}]={aval:.6f}>{ahi}")
    bad.extend(
        v22_scale_sign_violations(
            doc,
            tol=tol,
            modes=target_modes,
            require_pooled_nu=require_pooled_nu,
        )
    )
    return bad


def v19_purify_phi(phi: Sequence[float], station_id: str, *, metar_only: bool = False) -> list[float]:
    """v19 in-place slot freeze (indices never shift):
    - FULL_SAT: zero retired slots (2, 10, 14, 15, 17, 21, 23, 25) and unconfigured phi[6].
    - METAR_ONLY_NO_SAT (v16 carry-forward): zero v15 retired slots, unconfigured phi[6], and phi[26]
      so v19 positive conv_cb_speci>=0 never multiplies legacy carry-forward theta[26]>=0 into warming.
    """
    if metar_only:
        out = v15_purify_phi(phi, station_id)
        if len(out) > 26:
            out[26] = 0.0
        return out
    out = [float(v) for v in phi]
    for j in V19_RETIRED_MEAN_SLOTS:
        if j < len(out):
            out[j] = 0.0
    if len(out) > 6 and not v15_foehn_warm_configured(station_id):
        out[6] = 0.0
    return out


def v19_sign_violations(doc: Mapping[str, Any], *, tol: float = 0.0) -> list[str]:
    """Every theta outside its v19 complete 29-slot monotonic sign bound (FULL_SAT: 0 FREE slots; METAR_ONLY: v15 carry-forward)."""
    bad: list[str] = []
    modes = doc.get("modes") if isinstance(doc, Mapping) else None
    if not isinstance(modes, Mapping):
        return ["modes_missing"]
    for mode_name in sorted(EVIDENCE_MODES):
        m = modes.get(mode_name)
        if not isinstance(m, Mapping):
            bad.append(f"{mode_name}:missing")
            continue
        bounds = V19_THETA_SIGN_BOUNDS if mode_name == "FULL_SAT" else V15_THETA_SIGN_BOUNDS
        vecs: list[tuple[str, Any]] = [("fleet", m.get("physics_fleet"))]
        phys = m.get("physics_by_station_season")
        if isinstance(phys, Mapping):
            vecs.extend(sorted(phys.items()))
        for key, vec in vecs:
            if not isinstance(vec, Sequence) or isinstance(vec, (str, bytes)):
                bad.append(f"{mode_name}:{key}:invalid")
                continue
            for j, (lo, hi) in bounds.items():
                if 4 + j >= len(vec):
                    continue
                val = float(vec[4 + j])
                if lo is not None and val < lo - tol:
                    bad.append(f"{mode_name}:{key}:phi[{j}]={val:.6f}<{lo}")
                if hi is not None and val > hi + tol:
                    bad.append(f"{mode_name}:{key}:phi[{j}]={val:.6f}>{hi}")
    return bad


def v15_sign_violations(doc: Mapping[str, Any], *, tol: float = 0.0) -> list[str]:
    """Every theta outside its v15 thermodynamic sign bound (fleet + every station-season, both modes)."""
    bad: list[str] = []
    modes = doc.get("modes") if isinstance(doc, Mapping) else None
    if not isinstance(modes, Mapping):
        return ["modes_missing"]
    for mode_name in sorted(EVIDENCE_MODES):
        m = modes.get(mode_name)
        if not isinstance(m, Mapping):
            bad.append(f"{mode_name}:mode_missing")
            continue
        vecs: list[tuple[str, Any]] = [("fleet", m.get("physics_fleet"))]
        phys = m.get("physics_by_station_season")
        if isinstance(phys, Mapping):
            vecs.extend(sorted(phys.items()))
        for key, vec in vecs:
            if isinstance(vec, (str, bytes)) or not isinstance(vec, Sequence):
                bad.append(f"{mode_name}:{key}:vector_missing")
                continue
            for j, (lo, hi) in V15_THETA_SIGN_BOUNDS.items():
                if 4 + j >= len(vec):
                    bad.append(f"{mode_name}:{key}:theta{j}:missing")
                    continue
                v = float(vec[4 + j])
                if (lo is not None and v < lo - tol) or (hi is not None and v > hi + tol):
                    bad.append(f"{mode_name}:{key}:theta{j}={v:.6g}")
    return bad


def _report_has_frozen_or_snow(rec: Mapping[str, Any] | None) -> bool:
    if not isinstance(rec, Mapping):
        return False
    toks = rec.get("weather_tokens")
    if toks is None and isinstance(rec.get("values"), Mapping):
        toks = rec["values"].get("weather_tokens")
    if isinstance(toks, str):
        toks = toks.split()
    if not isinstance(toks, Sequence):
        return False
    for tok in toks:
        t = str(tok or "").strip().upper()
        if not t or t.startswith("VC"):
            continue
        if any(code in t for code in ("SN", "SG", "PL", "IC", "FZ")):
            return True
    return False


def _compute_daytime_peak_cooling(
    *,
    t_obs: float,
    eff_h_float: float,
    h_clamped: int,
    t_sunrise: float,
    eff_reports: Mapping[int, Mapping[str, Any]],
    all_settling_reports: Sequence[Mapping[str, Any]] | None,
    tz_name: str,
    event_date: str,
    raw_cool_c: float,
    raw_hrs: float,
    latest_is_subdegree: bool = False,
    raw_cool_uncertainty_c: float = 0.0,
) -> tuple[float, float, float]:
    """Separate daytime radiative peak cooling from predawn/nocturnal warm highs.

    Hard censoring floor (`rmax_c`) always keeps the full-day 00:00..now maximum.
    Post-peak thermal deduction (`post_peak_signal`, scale `cool/hrs`) only counts
    cooling from a daytime peak attained at or after local sunrise, preventing a
    00:53 warm-night high from being misclassified as post-peak cooling while the
    morning is actively warming.
    """
    sr = float(t_sunrise)
    if eff_h_float < sr:
        return 0.0, 0.0, 0.0

    day_pts: list[tuple[float, float, bool]] = [(eff_h_float, float(t_obs), bool(latest_is_subdegree))]
    h_sr = max(0, min(23, int(math.floor(sr))))
    tz_obj: ZoneInfo | None = None
    day0_ts: float | None = None
    try:
        tz_obj = ZoneInfo(str(tz_name))
        d0 = date.fromisoformat(str(event_date))
        day0_ts = datetime(d0.year, d0.month, d0.day, 0, 0, tzinfo=tz_obj).timestamp()
    except Exception:
        tz_obj = None
        day0_ts = None

    for h_i in range(h_sr, h_clamped + 1):
        rec = eff_reports.get(h_i)
        if not isinstance(rec, Mapping):
            continue
        t_v, is_sub = extract_canonical_report_temperature(rec)
        if t_v is None:
            continue
        h_pt = float(h_i)
        v_dt = rec.get("valid_at")
        if isinstance(v_dt, datetime) and day0_ts is not None:
            h_pt = (v_dt.timestamp() - day0_ts) / 3600.0
        if sr - 1e-6 <= h_pt <= eff_h_float + 1e-6:
            day_pts.append((h_pt, float(t_v), bool(is_sub)))

    if all_settling_reports is not None and day0_ts is not None:
        for r_s in all_settling_reports:
            if not isinstance(r_s, Mapping):
                continue
            v_dt = r_s.get("valid_at")
            if not isinstance(v_dt, datetime):
                continue
            t_v, is_sub = extract_canonical_report_temperature(r_s)
            if t_v is None:
                continue
            h_pt = (v_dt.timestamp() - day0_ts) / 3600.0
            if sr - 1e-6 <= h_pt <= eff_h_float + 1e-6:
                day_pts.append((h_pt, float(t_v), bool(is_sub)))

    # If caller passed only the current-hour snapshot (e.g. synthetic test), fall back
    # to raw_cool_c/raw_hrs ONLY when the implied peak hour is at or after sunrise.
    if len(day_pts) <= 2 and all(abs(hp - eff_h_float) < 1e-3 for hp, _, _ in day_pts):
        peak_h_est = eff_h_float - max(0.0, float(raw_hrs))
        if peak_h_est < sr - 0.25:
            return 0.0, 0.0, 0.0
        return max(0.0, float(raw_cool_c)), max(0.0, float(raw_hrs)), max(0.0, float(raw_cool_uncertainty_c))

    peak_day_t = max(tp for _, tp, _ in day_pts)
    cool_day = max(0.0, peak_day_t - float(t_obs))
    if cool_day <= 1e-9:
        return 0.0, 0.0, 0.0
    peak_day_h, _, peak_day_sub = max(
        ((hp, tp, sub) for hp, tp, sub in day_pts if tp >= peak_day_t - 1e-6),
        key=lambda item: item[0],
    )
    hrs_day = max(0.0, eff_h_float - peak_day_h)
    cool_day_unc = float(cooling_rounding_uncertainty_c(peak_day_sub, bool(latest_is_subdegree)))
    return float(cool_day), float(hrs_day), cool_day_unc


def resolve_obs_local_hour(
    hour: int,
    axis_hour_dt: datetime,
    latest_report: Mapping[str, Any] | None,
    *,
    continuous_obs_clock: bool = False,
) -> float | None:
    """Single canonical observation-clock resolver shared by live prefix acceptance and board.

    - ``continuous_obs_clock=True`` (v13): preserves exact minute-level ``valid_at`` including
      early routine reports (e.g. 13:50 -> 13.8333 in slot 14, 16:53 -> 16.8833 in slot 17).
    - ``continuous_obs_clock=False`` (v12 rollback): clamps negative offsets to 0.0 (integer slot).
    """
    if not isinstance(latest_report, Mapping):
        return None
    valid_at = latest_report.get("valid_at")
    if not isinstance(valid_at, datetime):
        return None
    raw_offset_h = (valid_at - axis_hour_dt).total_seconds() / 3600.0
    if continuous_obs_clock:
        return max(0.0, min(23.99, float(hour) + raw_offset_h))
    return float(hour) + max(0.0, raw_offset_h)


def build_live_seb_state(
    *,
    station_id: str,
    event_date: str,
    tz_name: str,
    hour: int,
    c_nat_24h: Sequence[float],
    matched_reports: Mapping[int, Mapping[str, Any]],
    forecast_by_hour: Mapping[int, Mapping[str, Any]] | Sequence[Mapping[str, Any]],
    swobs_by_hour: Mapping[int, float],
    running_max_c: float | None,
    cooling_from_peak_c: float,
    hours_since_peak: float,
    yday_err_c: float,
    shape_spread_c: float,
    upper_air_24h: Mapping[str, Sequence[float | None]] | None = None,
    yday_upper_air_24h: Mapping[str, Sequence[float | None]] | None = None,
    latest_report: Mapping[str, Any] | None = None,
    latest_local_hour: float | None = None,
    as_of_local_hour: float | None = None,
    all_settling_reports: Sequence[Mapping[str, Any]] | None = None,
    cooling_uncertainty_c: float | None = None,
    continuous_obs_clock: bool = False,
    apply_v26_dry_gates: bool = True,
    feature_profile: str = FEATURE_PROFILE_LEGACY_V28,
    gfs_g_deep: float | None = None,
    gfs_upper_air_profile: Mapping[str, Any] | None = None,
    _include_gear_history: bool = False,
) -> dict[str, Any]:
    """Build exact 18-op SEB physical state from verified live MOS prefix sources.

    Zero network/DB I/O; uses only static map geometry (shoreline/mountain azimuths)
    and verified observations up to `hour`.
    ``feature_profile="v29_smooth_w1bcd"`` enables Wave 1b/1c 0-DOF smooth gates,
    altitude-corrected Ineichen-Perez ``[H-1,H]`` ``sw_clr_m4``, and recalibrated
    delayed-satellite bridge while ``"legacy_v28"`` preserves bit-exact v28 parity.
    ``feature_profile="v31_gfs_lowcloud_s1b_k1"`` adds 0-DOF pure-GFS low-cloud
    modulation (`S1B`) and exact observation-timestamp `dt_slope` (`S3`/`BUG-K1`).
    """
    eff_feature_profile = str(feature_profile or FEATURE_PROFILE_LEGACY_V28)
    if eff_feature_profile not in SUPPORTED_FEATURE_PROFILES:
        raise ContractError(f"seb_p1_feature_profile_invalid:{eff_feature_profile}")
    is_v36_arm_ef = eff_feature_profile == FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1
    is_v35_wn3_t4_abc = eff_feature_profile in {
        FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1,
        FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1,
    }
    is_v31_s1b_k1 = eff_feature_profile in {
        FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
        FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1,
        FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1,
    }
    is_v30_p3d = eff_feature_profile in {
        FEATURE_PROFILE_V30_P3D_PURE_NO_GPM,
        FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
        FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1,
        FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1,
    }
    is_v29_smooth = eff_feature_profile in {
        FEATURE_PROFILE_V29_SMOOTH_W1BCD,
        FEATURE_PROFILE_V30_P3D_PURE_NO_GPM,
        FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
        FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1,
        FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1,
    }
    st = str(station_id).strip().upper()
    meta = _load_station_meta().get(st, {})
    lat = float(meta.get("latitude", 35.0))
    lon = float(meta.get("longitude", 0.0))
    is_us_f = str(meta.get("unit", "C")).upper() == "F"
    hemi = str(meta.get("hemisphere", "N")).upper()

    taper_spec = station_sector_taper_spec(st, hemisphere=hemi)
    onshore_spec = taper_spec["onshore"]
    warm_spec = taper_spec["warm"]
    foehn_spec = taper_spec["foehn"]

    h_clamped = max(0, min(23, int(hour)))
    eff_h_float = float(h_clamped)
    if latest_local_hour is not None and math.isfinite(float(latest_local_hour)):
        lat_h_v = float(latest_local_hour)
        if continuous_obs_clock:
            # v13 continuous event-driven clock: allow early reports (e.g. 13:50 -> 13.8333 in slot 14)
            # as well as sub-hourly reports (e.g. 14:30 -> 14.5) bounded cleanly within [0.0, 23.99].
            eff_h_float = max(0.0, min(min(23.99, float(h_clamped) + 0.99), lat_h_v))
        elif lat_h_v > eff_h_float:
            eff_h_float = min(float(h_clamped) + 0.99, lat_h_v)

    c24 = np.asarray(c_nat_24h, dtype=float)
    # Physical clock strictly anchored to observation report timestamp `eff_h_float`
    # (never extrapolated forward by refresh wall-clock `as_of_local_hour`), ensuring
    # bit-identical idempotency when the same report is re-evaluated across refreshes.
    _ = as_of_local_hour
    clock_h_float = eff_h_float

    sch = compute_solar_progress(
        lat_deg=lat, lon_deg=lon, event_date=event_date, tz_name=tz_name,
        c_nat_24h=c24, local_hour=clock_h_float,
    )
    tau = float(sch["tau"])
    rem = 1.0 - tau
    post_cut = float(sch["post_cut"])
    act = (0.15 + 0.85 * min(1.0, tau / 0.18)) * rem

    if continuous_obs_clock:
        # Floor-based continuous linear interpolation with extremum-preserving c_fut_max_raw:
        # strictly covers [c_now(eff_h_float)] + list(c24[ceil(eff_h_float):]) so no integer peak is missed.
        h_lo = max(0, min(23, int(math.floor(eff_h_float))))
        h_hi_interp = min(23, h_lo + 1)
        h_ceil = min(23, int(math.ceil(eff_h_float)))
        frac_rep = eff_h_float - float(h_lo)
        c_now = (1.0 - frac_rep) * float(c24[h_lo]) + frac_rep * float(c24[h_hi_interp])
        c_fut_max_raw = max(c_now, float(np.max(c24[h_ceil:])))
    else:
        sub_frac_rep = eff_h_float - float(h_clamped)
        if sub_frac_rep > 0.0:
            h_next = min(23, h_clamped + 1)
            c_now = (1.0 - sub_frac_rep) * float(c24[h_clamped]) + sub_frac_rep * float(c24[h_next])
        else:
            c_now = float(c24[h_clamped])

        sub_frac_clk = clock_h_float - float(h_clamped)
        if sub_frac_clk > 0.0:
            h_next_c = min(23, h_clamped + 1)
            c_clock = (1.0 - sub_frac_clk) * float(c24[h_clamped]) + sub_frac_clk * float(c24[h_next_c])
            c_fut_max_raw = max(c_clock, float(np.max(c24[h_next_c:])))
        else:
            c_fut_max_raw = float(np.max(c24[h_clamped:]))
    dc_rem = max(0.0, c_fut_max_raw - c_now)

    # v7 pre-peak falsified early/predawn-peak re-anchoring (0 extra DOF):
    # When the diurnal curve placed its nominal daily peak before h_clamped (c_fut_max_raw < ref_max_c)
    # AND actual observations have not reached ref_max_c (running_max_c < ref_max_c),
    # restore remaining daytime heating potential strictly during pre-peak solar progress
    # (tau < 0.62, active_heat -> 0 on normal afternoon post-peak cooling).
    ref_max_c = float(np.max(c24))
    if running_max_c is not None and math.isfinite(float(running_max_c)):
        early_drop = max(0.0, ref_max_c - c_fut_max_raw)
        unmet_early = max(0.0, ref_max_c - float(running_max_c))
        if early_drop > 0.0 and unmet_early > 0.0:
            prepeak_gate = float(expit((0.62 - tau) / 0.06))
            active_heat = prepeak_gate * math.exp(-max(0.0, float(cooling_from_peak_c)) / 0.60) * rem
            c_fut_max = c_fut_max_raw + min(early_drop, unmet_early) * active_heat
        else:
            c_fut_max = c_fut_max_raw
    else:
        c_fut_max = c_fut_max_raw

    # Overlay newer sub-hourly settling report (e.g. :30 METAR / SPECI) on the
    # current hour slot so t_obs and physical surface features remain strictly
    # synchronized with running_max_c and cooling_from_peak_c.
    eff_reports: dict[int, Mapping[str, Any]] = dict(matched_reports)
    if isinstance(latest_report, Mapping) and isinstance(latest_report.get("values"), Mapping):
        cur_matched = eff_reports.get(h_clamped)
        use_latest = False
        if not isinstance(cur_matched, Mapping):
            use_latest = True
        else:
            lat_v = latest_report.get("valid_at")
            cur_v = cur_matched.get("valid_at")
            if lat_v is not None and cur_v is not None:
                if lat_v > cur_v:
                    use_latest = True
            elif latest_report is not cur_matched:
                use_latest = True
        if use_latest:
            eff_reports[h_clamped] = latest_report

    def _val(h_i: int, *keys: str) -> Any:
        rec = eff_reports.get(h_i)
        if not isinstance(rec, Mapping):
            return None
        for key in keys:
            if key == "temp_c":
                tv, _ = extract_canonical_report_temperature(rec)
                if tv is not None:
                    return tv
            elif key in ("dew_c", "dewpoint_c"):
                dv = extract_canonical_report_dew(rec)
                if dv is not None:
                    return dv
            elif key == "rh_pct":
                rv = extract_canonical_report_rh(rec)
                if rv is not None:
                    return rv
            else:
                vals = rec.get("values")
                if isinstance(vals, Mapping):
                    v = vals.get(key)
                    if v is not None:
                        return v
        return None

    def _fc_hour(h_i: int) -> Mapping[str, Any]:
        if isinstance(forecast_by_hour, Mapping):
            v = forecast_by_hour.get(h_i)
            return v if isinstance(v, Mapping) else {}
        if isinstance(forecast_by_hour, Sequence) and 0 <= h_i < len(forecast_by_hour):
            v = forecast_by_hour[h_i]
            return v if isinstance(v, Mapping) else {}
        return {}

    cur_rec = eff_reports.get(h_clamped)
    t_obs_v, latest_is_subdegree = extract_canonical_report_temperature(cur_rec)
    has_raw_or_f16 = bool(
        isinstance(cur_rec, Mapping)
        and (isinstance(cur_rec.get("full_metar_16cat"), Mapping) or bool(cur_rec.get("raw_text")))
    )
    if t_obs_v is not None:
        t_obs = float(t_obs_v)
    elif running_max_c is not None and math.isfinite(float(running_max_c)):
        t_obs = float(running_max_c) - max(0.0, float(cooling_from_peak_c))
    else:
        t_obs = c_now
    # Hard invariant: t_obs must never exceed running_max_c - cooling_from_peak_c.
    # Otherwise sub-integer rebound (+0.65 * cool) and rmax_warm_mem falsely
    # push mu_fut upward from a stale pre-cooling hourly temperature.
    if running_max_c is not None and math.isfinite(float(running_max_c)):
        implied_latest_t = float(running_max_c) - max(0.0, float(cooling_from_peak_c))
        if t_obs > implied_latest_t + 1e-6:
            t_obs = implied_latest_t
    t_dev = max(-12.0, min(12.0, t_obs - c_now))

    slope_anom = 0.0
    if h_clamped >= 8:
        t_prev = _val(h_clamped - 2, "temp_c")
        if t_prev is not None:
            if is_v31_s1b_k1:
                prev_h_float: float | None = None
                prev_rec = eff_reports.get(h_clamped - 2)
                if isinstance(prev_rec, Mapping) and isinstance(prev_rec.get("valid_at"), datetime):
                    try:
                        tz_obj = ZoneInfo(str(tz_name))
                        d_ev = date.fromisoformat(str(event_date))
                        axis_prev = datetime(d_ev.year, d_ev.month, d_ev.day, h_clamped - 2, 0, tzinfo=tz_obj)
                        prev_h_float = resolve_obs_local_hour(
                            h_clamped - 2,
                            axis_prev,
                            prev_rec,
                            continuous_obs_clock=bool(continuous_obs_clock),
                        )
                    except Exception:
                        prev_h_float = None
                dt_raw = (eff_h_float - prev_h_float) if prev_h_float is not None else None
                dt_slope = max(1.0, dt_raw) if (dt_raw is not None and dt_raw >= 0.5) else 2.0
            else:
                dt_slope = max(1.0, eff_h_float - float(h_clamped - 2))
            slope_anom = max(
                -3.5,
                min(3.5, (t_obs - float(t_prev)) / dt_slope - (c_now - float(c24[h_clamped - 2])) / dt_slope),
            )

    # Astronomical clear-sky daytime shortwave capacity scale (Ineichen GHI[6..15] / 4000.0)
    sw_day_scale = astronomical_clear_sky_day_scale(lat, lon, str(event_date), tz_name)

    pers_acc = 0.0
    sw_ratio_anom = 0.0
    last_sw_h: int | None = None
    last_sr = 0.0
    pers_at_last_sw = 0.0
    sw_top = min(h_clamped, 17)
    for hh in range(6, sw_top + 1):
        sf_raw = _fc_hour(hh).get("sw")
        sf_h = float(sf_raw) if sf_raw is not None else 0.0
        so_h = swobs_by_hour.get(hh)
        if so_h is not None and sf_h >= 40.0:
            sr = max(-1.2, min(1.2, (float(so_h) - sf_h) / max(sf_h, 80.0))) * sw_day_scale
            pers_acc = 0.65 * pers_acc + sr
            last_sw_h = hh
            last_sr = sr
            pers_at_last_sw = pers_acc
            if hh == h_clamped:
                sw_ratio_anom = sr
        else:
            pers_acc *= 0.65
    # Dual-clock delayed-satellite bridge: when current-hour METAR has arrived at h_clamped
    # while geostationary satellite SWR lags by 1..3h (last_sw_h < h_clamped), preserve the
    # delayed satellite radiation anomaly modulated by fresh METAR cloud-cover change from
    # last_sw_h -> h_clamped instead of zeroing sw_ratio_anom.
    if (
        6 <= h_clamped <= 17
        and swobs_by_hour.get(h_clamped) is None
        and last_sw_h is not None
        and 1 <= (h_clamped - last_sw_h) <= 3
    ):
        sat_lag = h_clamped - last_sw_h
        sf_now_raw = _fc_hour(h_clamped).get("sw")
        sf_now = float(sf_now_raw) if sf_now_raw is not None else 0.0
        if sf_now >= 40.0:
            c_now_proxy = _val(h_clamped, "mos_eff_cloud_proxy")
            c_sat_proxy = _val(last_sw_h, "mos_eff_cloud_proxy")
            delta_cloud = (
                float(c_now_proxy) - float(c_sat_proxy)
                if (c_now_proxy is not None and c_sat_proxy is not None)
                else 0.0
            )
            sr_dec, dc_w, p_dec, p_w = V29_DELAYED_SAT_BRIDGE_PARAMS if is_v29_smooth else (0.78, 0.45, 0.85, 0.50)
            bridged_sr = max(
                -1.2,
                min(1.2, (sr_dec ** sat_lag) * last_sr - dc_w * delta_cloud * sw_day_scale),
            )
            sw_ratio_anom = bridged_sr
            pers_acc = (p_dec ** sat_lag) * pers_at_last_sw + p_w * bridged_sr

    cloud_surplus_sw = 0.0
    obsc_mid_haze = 0.0
    bowen_wet_rain = 0.0
    bowen_dry_anom = 0.0
    low_cloud_clear = 0.0
    sb_onshore = 0.0
    foehn_warm = 0.0
    crit_trans = 0.0
    low_obs_val = 0.0
    rh_anom_val = 0.0

    # Snow/freezing-phase prefix scan across 0..h_clamped (0°C melting-point latent pin)
    snow_seen_today = False
    for hs in range(0, h_clamped + 1):
        if _report_has_frozen_or_snow(matched_reports.get(hs)):
            snow_seen_today = True
    if all_settling_reports is not None:
        cur_valid_cap = (
            eff_reports[h_clamped].get("valid_at")
            if isinstance(eff_reports.get(h_clamped), Mapping)
            else None
        )
        for r_s in all_settling_reports:
            if not isinstance(r_s, Mapping):
                continue
            v_s = r_s.get("valid_at")
            if isinstance(cur_valid_cap, datetime) and isinstance(v_s, datetime) and v_s > cur_valid_cap:
                continue
            if _report_has_frozen_or_snow(r_s):
                snow_seen_today = True
    frozen_now = _report_has_frozen_or_snow(eff_reports.get(h_clamped))
    if frozen_now:
        snow_seen_today = True
    snow_melt_pin = snow_melt_pin_strength(t_obs, snow_seen_today, frozen_now)

    if 6 <= h_clamped <= 20:
        # Bowen dryness & RH anomaly
        td_obs = _val(h_clamped, "dew_c", "dewpoint_c")
        rh_obs = _val(h_clamped, "rh_pct")
        fc_h = _fc_hour(h_clamped)
        fc_dew = fc_h.get("dew_c") if fc_h.get("dew_c") is not None else fc_h.get("dew")
        fc_rh = fc_h.get("rh_pct") if fc_h.get("rh_pct") is not None else fc_h.get("rh")
        if h_clamped <= 17:
            if td_obs is not None and fc_dew is not None:
                # v20 CLEAN_CORE (D2a_P9_BIDIR_DEW): pure bidirectional dewpoint anomaly (0% T_obs algebraic leak;
                # positive = drier than forecast -> warming, negative = moister than forecast -> cooling).
                bowen_dry_anom = max(-1.5, min(1.5, (float(fc_dew) - float(td_obs)) / 5.0)) * sw_day_scale
            if rh_obs is not None and fc_rh is not None:
                rh_anom_val = max(-2.0, min(2.0, (float(rh_obs) - float(fc_rh)) / 25.0))

        # Cloud surplus, mid-cloud, obscuration, low-cloud clearing
        co_now = _val(h_clamped, "mos_eff_cloud_proxy")
        lo_now = _val(h_clamped, "mos_low_cloud_proxy")
        if lo_now is not None:
            low_obs_val = float(lo_now)
            if h_clamped <= 17:
                prev_lo = _val(max(6, h_clamped - 2), "mos_low_cloud_proxy")
                if prev_lo is not None:
                    low_cloud_clear = max(0.0, float(prev_lo) - low_obs_val) * sw_day_scale
                if 0.45 <= low_obs_val <= 0.90 and sw_day_scale > 0.25:
                    crit_trans += 0.6 * sw_day_scale

        if 7 <= h_clamped <= 17:
            surps = []
            for hc in range(max(6, h_clamped - 3), h_clamped + 1):
                co = _val(hc, "mos_eff_cloud_proxy")
                cf_pct = _fc_hour(hc).get("cloud_pct")
                if co is not None and cf_pct is not None:
                    surps.append(max(0.0, float(co) - float(cf_pct) / 100.0))
            if surps:
                cloud_surplus_sw = max(0.0, min(1.8, (sum(surps) / len(surps)) * sw_day_scale))
            obs_vals = []
            for ho in range(max(6, h_clamped - 2), h_clamped + 1):
                ob = _val(ho, "optical_obscuration_proxy")
                if ob is not None:
                    cf_pct = _fc_hour(ho).get("cloud_pct")
                    cf_f = float(cf_pct) / 100.0 if cf_pct is not None else 0.5
                    obs_vals.append(float(ob) * (1.0 - 0.6 * cf_f))
            vis_ob = max(0.0, min(1.8, (sum(obs_vals) / len(obs_vals)) * sw_day_scale)) if obs_vals else 0.0
            # v19 atomic (C2_P3_VIS_ONLY): pure ground visibility/haze optical obscuration (strips +0.45*mid_c composite)
            obsc_mid_haze = vis_ob

        if 7 <= h_clamped <= 16:
            wet_v = []
            for hw in range(6, h_clamped + 1):
                pr = _val(hw, "precip_reported_in_body")
                if pr is not None:
                    wet_v.append(1.0 if pr else 0.0)
            if wet_v:
                bowen_wet_rain += max(0.0, min(1.8, (sum(wet_v) / len(wet_v)) * sw_day_scale))

        # Static geographic wind-sector signals (29 onshore sea/lake + 13 foehn/dryline, solar-tau gated)
        raw_sb: dict[int, float] = {}
        raw_fn: dict[int, float] = {}
        had_heavy_deck = False
        min_morn_vis = 10000.0
        for hw in range(4, h_clamped + 1):
            wdir = _val(hw, "wind_direction_deg", "wind_dir_deg")
            wspd_v = _val(hw, "wind_mps")
            wspd = float(wspd_v) if wspd_v is not None else 0.0
            tc_w = _val(hw, "temp_c")
            td_w = _val(hw, "dew_c", "dewpoint_c")
            dd_w = max(0.0, float(tc_w) - float(td_w)) if (tc_w is not None and td_w is not None) else 4.0
            td_prev = _val(hw - 2, "dew_c", "dewpoint_c")
            if td_prev is None:
                td_prev = _val(hw - 1, "dew_c", "dewpoint_c")
            dtd = (float(td_w) - float(td_prev)) if (td_w is not None and td_prev is not None) else 0.0
            lo_w = float(_val(hw, "mos_low_cloud_proxy") or 0.0)
            _vis_w_raw = _val(hw, "visibility_m", "vis_m")
            vis_w = float(_vis_w_raw) if (_vis_w_raw is not None and math.isfinite(float(_vis_w_raw))) else 10000.0
            if 6 <= hw <= 12:
                if lo_w >= 0.70 or vis_w <= 3500.0:
                    had_heavy_deck = True
                min_morn_vis = min(min_morn_vis, vis_w)

            sb_v = 0.0
            if onshore_spec is not None and wdir is not None and wspd >= 2.5:
                g_dir_sb = sector_cos_gate(float(wdir), onshore_spec)
                if g_dir_sb > 0.0:
                    cool_warm_sea = abs(lat) >= 24.0 and tc_w is not None and float(tc_w) < 15.0 and dtd >= 0.4
                    if not cool_warm_sea:
                        mm = 1.25 if dtd >= 0.4 else (0.95 if (dtd >= -0.3 or dd_w <= 7.0) else 0.45)
                        sb_v = g_dir_sb * min(1.5, max(0.25, wspd / 6.0) * mm)
            raw_sb[hw] = sb_v

            fn_v = 0.0
            if foehn_spec is not None and wdir is not None and wspd >= 2.5:
                g_dir_fn = sector_cos_gate(float(wdir), foehn_spec)
                if g_dir_fn > 0.0 and (dd_w >= 3.5 or dtd <= -0.5):
                    dm = min(1.3, max(0.45, (dd_w - 1.5) / 8.0))
                    fn_v = g_dir_fn * min(1.8, max(0.3, wspd / 5.5) * dm)
            raw_fn[hw] = fn_v

        sb_eff = 0.20 * raw_sb.get(h_clamped - 2, 0.0) + 0.30 * raw_sb.get(h_clamped - 1, 0.0) + 0.50 * raw_sb.get(h_clamped, 0.0)
        fn_eff = 0.20 * raw_fn.get(h_clamped - 2, 0.0) + 0.30 * raw_fn.get(h_clamped - 1, 0.0) + 0.50 * raw_fn.get(h_clamped, 0.0)
        if onshore_spec is not None and sb_eff > 0.0 and (is_v29_smooth or 0.12 <= tau <= 0.96):
            sb_onshore = max(0.0, min(3.0, sb_eff * max(0.35, dc_rem))) * compute_sb_tau_smooth_gate(tau)
            crit_trans += min(0.8, sb_eff * 0.6)

        wdir_now = _val(h_clamped, "wind_direction_deg", "wind_dir_deg")
        wspd_now = float(_val(h_clamped, "wind_mps") or 0.0)
        dd_now = max(0.0, t_obs - float(td_obs)) if td_obs is not None else 4.0
        g_dir_wa = sector_cos_gate(float(wdir_now), warm_spec) if (wdir_now is not None and warm_spec is not None) else 0.0
        if (
            g_dir_wa > 0.0
            and onshore_spec is not None
            and wdir_now is not None
            and sector_cos_gate(float(wdir_now), onshore_spec) > 0.0
        ):
            # Shared closed-endpoint tie-break (e.g. SAEZ 20.0 deg shared between onshore [20,130] and warm [290,20]):
            # never activate opposing cooling & warm-offshore sectors simultaneously at a single boundary angle.
            g_dir_wa = 0.0
        wa_eff = (
            g_dir_wa * min(1.2, (wspd_now / 7.0) * (1.1 if dd_now >= 4.0 else 0.7))
            if (g_dir_wa > 0.0 and wspd_now >= 2.0)
            else 0.0
        )
        foehn_warm = max(fn_eff, 0.45 * wa_eff) if (fn_eff > 0.0 and wa_eff > 0.0) else (fn_eff + 0.45 * wa_eff)

        _vis_now_raw = _val(h_clamped, "visibility_m", "vis_m")
        vis_now = float(_vis_now_raw) if (_vis_now_raw is not None and math.isfinite(float(_vis_now_raw))) else 10000.0
        if 0.08 <= tau <= 0.92 and had_heavy_deck and low_obs_val <= 0.45 and (vis_now >= min_morn_vis + 500.0 or vis_now >= 5000.0):
            # v19 atomic (C3_P11_CLEAR_ONLY): keep scale crit_trans only; phi[11] is pure continuous 2h clearing rate
            crit_trans += 0.4 * sw_day_scale
        # v19 atomic (C4_P4_RAIN_FRAC): phi[4] is pure cumulative daytime rain fraction (strips +0.60 instant blend)

    cool_val = max(0.0, float(cooling_from_peak_c))
    hrs_val = max(0.0, float(hours_since_peak))
    if cooling_uncertainty_c is not None and math.isfinite(float(cooling_uncertainty_c)):
        cool_unc_c = max(0.0, float(cooling_uncertainty_c))
    elif has_raw_or_f16:
        # Infer worst-case integer-rounding half-width from the actual settling sequence
        seq_for_unc: list[Mapping[str, Any]] = []
        if all_settling_reports is not None and len(all_settling_reports) > 0:
            seq_for_unc = [r for r in all_settling_reports if isinstance(r, Mapping)]
        else:
            seq_for_unc = [r for r in eff_reports.values() if isinstance(r, Mapping)]
        temp_sub_pairs = []
        for r_u in seq_for_unc:
            tv_u, sub_u = extract_canonical_report_temperature(r_u)
            if tv_u is not None:
                temp_sub_pairs.append((tv_u, sub_u))
        if temp_sub_pairs:
            max_tv_u = max(t for t, _ in temp_sub_pairs)
            peak_sub_u = any(sub for t, sub in temp_sub_pairs if t >= max_tv_u - 1e-9)
            cool_unc_c = float(cooling_rounding_uncertainty_c(peak_sub_u, latest_is_subdegree))
        else:
            cool_unc_c = 0.0
    else:
        cool_unc_c = 0.0
    cool_day_val, hrs_day_val, cool_day_unc_c = _compute_daytime_peak_cooling(
        t_obs=t_obs,
        eff_h_float=eff_h_float,
        h_clamped=h_clamped,
        t_sunrise=float(sch["t_sunrise"]),
        eff_reports=eff_reports,
        all_settling_reports=all_settling_reports,
        tz_name=tz_name,
        event_date=str(event_date),
        raw_cool_c=cool_val,
        raw_hrs=hrs_val,
        latest_is_subdegree=latest_is_subdegree,
        raw_cool_uncertainty_c=cool_unc_c,
    )
    # Unified precision + integer-rounding uncertainty guard:
    # With RMK sub-degree readings (cool_unc_c == 0.0), confirmed_cool_val == cool_val.
    # With integer-only readings (cool_unc_c == 1.0), a 2°C integer diff spans ~1-3°C true diff
    # and cannot alone confirm crossing the 1.5°C hard pre-peak threshold.
    confirmed_cool_val = max(0.0, cool_val - cool_unc_c)
    post_peak_signal = (
        (min(cool_val, 6.0) + 0.35 * min(hrs_val, 8.0))
        if (tau >= 0.72 or confirmed_cool_val >= 1.5)
        else 0.0
    )
    confirmed_cool_day = max(0.0, cool_day_val - cool_day_unc_c)
    gate_post_day = max(
        float(expit(max(-20.0, min(20.0, (tau - 0.65) / 0.08)))),
        float(expit(max(-20.0, min(20.0, (confirmed_cool_day - 2.0) / 0.4))))
        * float(expit(max(-20.0, min(20.0, (tau - 0.45) / 0.06)))),
    )
    # v20 CLEAN_CORE (D3a_P12_COOL_ONLY): pure daytime post-peak cooling magnitude (strips +0.35*hrs composite;
    # elapsed post-peak decay is carried orthogonally by phi[28] thermal_exh).
    post_peak_signal_day = gate_post_day * min(cool_day_val, 6.0)
    dc_rem_late = min(dc_rem, 5.0) * tau
    rmax_warm_mem = min(cool_val, 3.0) if (tau < 0.72 and confirmed_cool_val < 1.5) else 0.0
    rmax_warm_mem_day = min(cool_day_val, 3.0) * (1.0 - gate_post_day)

    td_obs_now = _val(h_clamped, "dew_c", "dewpoint_c")
    dd_obs_now: float | None = (
        max(0.0, t_obs - float(td_obs_now))
        if (td_obs_now is not None and math.isfinite(float(td_obs_now)))
        else None
    )
    g_dry_v26 = compute_v26_dryline_bowen_gate(dd_obs_now) if apply_v26_dry_gates else 1.0
    g_evap_v26 = compute_v26_cb_evap_gate(dd_obs_now) if apply_v26_dry_gates else 1.0

    phi_18 = [
        round(max(-2.5, min(2.5, pers_acc)) * act, 6),
        round(sw_ratio_anom * act, 6),
        round(cloud_surplus_sw * act, 6),
        round(max(-2.0, min(2.5, obsc_mid_haze)) * act, 6),
        round(max(0.0, min(2.5, bowen_wet_rain)) * act, 6),
        round(max(0.0, min(3.0, sb_onshore)), 6),
        round(max(0.0, min(3.0, foehn_warm)) * (0.3 + 0.7 * rem), 6),
        round(slope_anom * act, 6),
        0.0,
        round(bowen_dry_anom * act * g_dry_v26, 6),
        round(min(post_cut, 6.0), 6),
        round(max(0.0, min(2.0, low_cloud_clear)) * act, 6),
        round(post_peak_signal, 6),
        round(dc_rem_late, 6),
        round(rmax_warm_mem, 6),
        0.0,
        round(low_obs_val * act, 6),
        round(rh_anom_val * act, 6),
    ]
    rh_obs_now = _val(h_clamped, "rh_pct")
    elev_m = float(_load_station_elevations().get(st, 50.0))
    p4_ua, s2_ua, ua_adv_raw = compute_upper_air_operators_v3(
        elevation_m=elev_m,
        hour=h_clamped,
        tau=tau,
        rem=rem,
        act=act,
        t_obs_c=t_obs,
        c_fut_max_c=c_fut_max_raw,
        low_obs=low_obs_val,
        rh_obs_pct=float(rh_obs_now) if rh_obs_now is not None else None,
        upper_air_24h=upper_air_24h,
        t_sunrise=float(sch["t_sunrise"]),
        t_noon=float(sch["t_noon"]),
        t_cutoff=float(sch["t_cutoff"]),
    )
    if tau >= 0.78:
        late_adv_surge = min(2.0, 0.55 * max(0.0, dc_rem) + 0.45 * max(0.0, ua_adv_raw))
    elif h_clamped < 18:
        day_rem_max = float(np.max(c24[max(6, h_clamped) : 18]))
        eve_max = float(np.max(c24[18:24]))
        eve_climb = max(0.0, eve_max - day_rem_max)
        late_adv_surge = min(2.0, 0.65 * eve_climb * (0.35 + 0.65 * rem)) if eve_climb > 0.05 else 0.0
    else:
        late_adv_surge = 0.0
    x_scale_extra = min(
        1.8,
        snow_melt_pin * (0.35 + 0.65 * rem)
        + (min(1.2, max(0.0, dc_rem)) if tau >= 0.75 else 0.0),
    )
    phi_22 = phi_18 + list(p4_ua)
    phi_24 = phi_22 + [round(snow_melt_pin * act, 6), round(late_adv_surge, 6)]
    x_scale_v3 = [s2_ua[0], s2_ua[1], round(x_scale_extra, 6)]
    clim_sd_log, clim_tail_ext = _compute_clim_scale_v5(st, event_date, eff_h_float, rem, c_fut_max_raw)
    x_scale_v5 = x_scale_v3 + [clim_sd_log, clim_tail_ext]
    is_int_metar = bool(not is_us_f)

    # Same-source 16-category METAR orthogonal channels (strictly additive; zero v9 drift!)
    rep_seq_16: Sequence[Mapping[str, Any]] = (
        all_settling_reports
        if (all_settling_reports is not None and len(all_settling_reports) > 0)
        else [r for r in eff_reports.values() if isinstance(r, Mapping)]
    )
    # Anchor 16-cat 90m window strictly to the latest report's own valid_ts (as_of_ts=None)
    # so repeated wall-clock refreshes on the same report never drift phi_now.
    fx16 = extract_seb_16cat_channels(
        reports_16cat=rep_seq_16,
        tau=tau,
        hour=h_clamped,
        lat_deg=lat,
        lon_deg=lon,
        c_now_c=c_now,
        phi_24=phi_24,
        as_of_ts=None,
        ua_adv_raw=ua_adv_raw,
        include_late_wf=False,
    )
    phi_27 = phi_24 + [
        round(float(fx16["phi_entrain"]), 6),
        round(float(fx16["phi_adv_syn"]), 6),
        round(float(fx16["phi_now"]) * g_evap_v26, 6),
    ]

    # v12 (P7_V12_FINAL) / v29 (smooth Wave 1b-iv) morning-isolated peak-hour channels (0 extra DOF)
    elev_deg = solar_elevation_deg(lat, lon, str(event_date), tz_name, clock_h_float)
    tau_24h, post_cut_24h, fut_g_24h, post_pk_adv, thermal_exh = compute_p7_peak_hour_features(
        c24,
        clock_h_float,
        float(sch["t_sunrise"]),
        float(sch["t_sunset"]),
        tau,
        elev_deg,
        post_cut_orig=post_cut,
        smooth_tau24=is_v29_smooth,
    )
    t_pk_24h_val: float | None = None
    h_pk_day_val: int | None = None
    peak_regime_val: str | None = None
    hours_to_peak_val: float | None = None
    dtr_fc_val: float | None = None
    if len(c24) == 24 and np.isfinite(c24).all():
        dtr_fc_val = round(max(0.0, float(np.max(c24) - np.min(c24))), 5)
        t_pk_24h_val = float(parabolic_peak_24h(c24))
        h_star_24 = int(np.argmax(c24))
        sr_f, ss_f = float(sch["t_sunrise"]), float(sch["t_sunset"])
        d_lo = max(0, int(math.floor(sr_f)))
        d_hi = min(23, int(math.ceil(ss_f + 1.0)))
        if d_hi < d_lo:
            d_lo, d_hi = 8, 18
        h_pk_day_val = max(range(d_lo, d_hi + 1), key=lambda u: float(c24[u]))
        if post_pk_adv > 0.15 or t_pk_24h_val >= ss_f + 1.5:
            peak_regime_val = "NOCTURNAL_WARM_ADV"
        elif h_star_24 < 7 and fut_g_24h <= -0.3:
            peak_regime_val = "EARLY_COLD_FRONT"
        else:
            peak_regime_val = "NORMAL_SOLAR"
        # v22 H2_DAY_PRIMARY: under NORMAL_SOLAR (not NOCTURNAL_WARM_ADV / EARLY_COLD_FRONT),
        # anchor hours_to_peak on the daytime primary solar peak (parabolic-refined within [d_lo, d_hi])
        # so bimodal midnight-vs-afternoon curves never jump +/-15h.
        if peak_regime_val == "NORMAL_SOLAR" and h_pk_day_val is not None:
            t_pk_eff = float(h_pk_day_val)
            if d_lo < h_pk_day_val < d_hi:
                ym = float(c24[h_pk_day_val - 1])
                y0 = float(c24[h_pk_day_val])
                yp = float(c24[h_pk_day_val + 1])
                den = ym - 2.0 * y0 + yp
                if abs(den) > 1e-9 and den < 0.0:
                    t_pk_eff = float(h_pk_day_val) + max(-0.5, min(0.5, 0.5 * (ym - yp) / den))
            hours_to_peak_val = round(t_pk_eff - float(clock_h_float), 2)
        else:
            hours_to_peak_val = round(t_pk_24h_val - float(clock_h_float), 2)
    # A2_PLUS_H2P (0 DOF): permanently decoupled downstream risk-control labels relative to c_pk_day;
    # NEVER modifies phi_29[27], x_scale_v12[13], tau_24h, or Stage-A/B probabilities.
    post_pk_adv_true, peak_regime_true_val, hours_to_peak_true_val = compute_true_post_peak_risk_labels(
        c24, clock_h_float, float(sch["t_sunrise"]), float(sch["t_sunset"]),
    )
    phi_29 = list(phi_27) + [round(post_pk_adv, 6), round(thermal_exh, 6)]
    phi_29[12] = round(post_peak_signal_day, 6)
    phi_29[14] = round(rmax_warm_mem_day, 6)
    x_scale_v12 = x_scale_v5 + [round(post_pk_adv * 0.25, 6), round(thermal_exh, 6)]
    v30_p3d_g_wf = 0.0
    if is_v30_p3d:
        noon_exact_h = compute_exact_solar_noon_h(lat, lon, str(event_date), tz_name)
        p28_v30, tv24_v30, v30_p3d_g_wf = compute_v30_p3d_pure_no_gpm(
            phi28_orig=float(phi_29[28]),
            tau_orig=float(tau),
            tau_24h_orig=float(tau_24h),
            local_hour=float(clock_h_float),
            noon_h=noon_exact_h,
            low_obs=float(low_obs_val),
            cool_day_c=float(cool_day_val),
            dp_syn_dt=fx16.get("dP_syn_dt"),
        )
        if abs(p28_v30 - float(phi_29[28])) > 1e-15:
            phi_29[28] = round(p28_v30, 10)
            thermal_exh = p28_v30
        if abs(tv24_v30 - float(tau_24h)) > 1e-15:
            tau_24h = tv24_v30
    v31_gfs_g_deep: float | None = None
    v31_gfs_g_sw_sol: float | None = None
    v31_gfs_ua_state: str | None = None
    v31_gfs_blh_pk_m: float | None = None
    v31_gfs_dtdz: float | None = None
    if is_v31_s1b_k1:
        gd_in: float | None = gfs_g_deep
        blh_in: float | None = None
        dtdz_in: float | None = None
        if isinstance(gfs_upper_air_profile, Mapping):
            if gd_in is None and gfs_upper_air_profile.get("g_deep") is not None:
                gd_in = float(gfs_upper_air_profile["g_deep"])
            if gfs_upper_air_profile.get("blh_pk_m") is not None:
                blh_in = float(gfs_upper_air_profile["blh_pk_m"])
            if gfs_upper_air_profile.get("dtdz_k_per_km") is not None:
                dtdz_in = float(gfs_upper_air_profile["dtdz_k_per_km"])
            if gfs_upper_air_profile.get("state") is not None:
                v31_gfs_ua_state = str(gfs_upper_air_profile["state"])
        p16_v31, v31_gfs_g_deep, v31_gfs_g_sw_sol = compute_v31_s1b_lowcloud_phi16(
            phi16_orig=float(phi_29[16]),
            sw_day_scale=sw_day_scale,
            g_deep=gd_in,
            blh_pk_m=blh_in,
            dtdz_k_per_km=dtdz_in,
        )
        phi_29[16] = round(p16_v31, 10)
        v31_gfs_blh_pk_m = blh_in
        v31_gfs_dtdz = dtdz_in
        if v31_gfs_ua_state is None:
            v31_gfs_ua_state = "EXPLICIT_G_DEEP" if gd_in is not None else "L3_NEUTRAL_DEGRADED"

    # v14 M4 four-fold smooth convergence damping gates (FULL_SAT & METAR_ONLY_NO_SAT)
    act_m4 = (0.15 + 0.85 * min(1.0, tau / 0.18)) * (1.0 - tau)
    raw_slope_m4 = (float(phi_29[7]) / max(act_m4, 1e-4)) if act_m4 > 1e-4 else 0.0
    tdev_01_clamped: float | None = float(fx16["tdev_01"]) if fx16.get("tdev_01") is not None else None
    if tdev_01_clamped is not None and running_max_c is not None and math.isfinite(float(running_max_c)):
        max_allowed_tdev = max(
            -12.0,
            min(12.0, (float(running_max_c) - max(0.0, float(cooling_from_peak_c))) - c_now),
        )
        if tdev_01_clamped > max_allowed_tdev + 1e-6:
            tdev_01_clamped = max_allowed_tdev
    td_raw_m4 = tdev_01_clamped if tdev_01_clamped is not None else float(t_dev)
    if is_v29_smooth:
        td_raw_m4 = min(td_raw_m4, float(t_dev))
        td_eff_m4 = td_raw_m4 + compute_v22_midday_rebound_c(
            tau_orig=tau,
            cool=cool_day_val,
            hrs=hrs_day_val,
            is_integer_metar=is_int_metar,
        )
    else:
        td_eff_m4 = td_raw_m4 + (
            0.65 * cool_day_val
            if (0.35 <= tau < 0.78 and 0.0 < cool_day_val <= 1.05 and hrs_day_val <= 1.5)
            else 0.0
        )
    lo_m4 = max(0.0, min(1.0, float(low_obs_val)))
    el_m4 = float(elev_deg) if math.isfinite(float(elev_deg)) else 0.0
    swo_m4 = swobs_by_hour.get(h_clamped)
    if is_v29_smooth:
        if el_m4 > 3.0 and 6 <= h_clamped <= 17:
            sw_clr_m4 = hourly_mean_ineichen_elev(lat, lon, str(event_date), tz_name, h_clamped, elev_m)
        else:
            sw_clr_m4 = 0.0
        if swo_m4 is not None and math.isfinite(float(swo_m4)) and sw_clr_m4 > V29_M4_MIN_CLR_WM2:
            kt_sat_m4 = max(0.0, min(1.0, float(swo_m4) / sw_clr_m4))
        else:
            kt_sat_m4 = 1.0 - lo_m4
    else:
        sw_clr_m4 = max(60.0, 950.0 * max(0.0, math.sin(math.radians(max(0.0, el_m4))))) if el_m4 > 3.0 else 0.0
        if swo_m4 is not None and math.isfinite(float(swo_m4)) and sw_clr_m4 > 60.0:
            kt_sat_m4 = max(0.0, min(1.0, float(swo_m4) / sw_clr_m4))
        else:
            kt_sat_m4 = 1.0 - lo_m4
    kt_nosat_m4 = 1.0 - lo_m4
    g_m4_sat = compute_m4_convergence_gate(
        t_dev_eff_c=td_eff_m4,
        raw_slope_anom=raw_slope_m4,
        is_integer_metar=is_int_metar,
        kt_eff=kt_sat_m4,
        tau_24h=tau_24h,
    )
    g_m4_nosat = compute_m4_convergence_gate(
        t_dev_eff_c=td_eff_m4,
        raw_slope_anom=raw_slope_m4,
        is_integer_metar=is_int_metar,
        kt_eff=kt_nosat_m4,
        tau_24h=tau_24h,
    )

    out_state: dict[str, Any] = {
        "schema": "seb_live_physical_state_v1",
        "feature_profile": eff_feature_profile,
        "is_integer_metar": is_int_metar,
        "tau": round(tau, 6),
        "tau_24h": round(tau_24h, 10) if is_v30_p3d else round(tau_24h, 6),
        "g_m4_sat": round(g_m4_sat, 10) if is_v30_p3d else round(g_m4_sat, 6),
        "g_m4_nosat": round(g_m4_nosat, 10) if is_v30_p3d else round(g_m4_nosat, 6),
        "post_cut": round(min(post_cut, 6.0), 6),
        "post_cut_24h": round(min(post_cut_24h, 6.0), 6),
        "post_pk_adv": round(post_pk_adv, 6),
        "thermal_exh": round(thermal_exh, 6),
        "peak_hour_local": round(t_pk_24h_val, 3) if t_pk_24h_val is not None else None,
        "peak_hour_day_local": h_pk_day_val,
        "peak_regime": peak_regime_val,
        "hours_to_peak": hours_to_peak_val,
        "post_pk_adv_true": round(post_pk_adv_true, 6),
        "peak_regime_true": peak_regime_true_val,
        "hours_to_peak_true": hours_to_peak_true_val,
        "cool_day_c": round(cool_day_val, 5),
        "hrs_since_day_peak": round(hrs_day_val, 4),
        "cooling_uncertainty_c": round(cool_unc_c, 4),
        "latest_is_subdegree": bool(latest_is_subdegree),
        "solar_elev_deg": round(float(elev_deg), 4),
        "local_hour_for_tail": round(float(clock_h_float), 4),
        "c_fut_max_c": round(c_fut_max, 5),
        "dtr_fc_c": dtr_fc_val,
        "t_obs_c": round(t_obs, 4),
        "eff_local_hour": round(eff_h_float, 4),
        "t_dev_c": round(t_dev, 5),
        "t_dev_01_c": round(tdev_01_clamped, 5) if tdev_01_clamped is not None else None,
        "yday_err_c": round(max(-4.0, min(4.0, float(yday_err_c))), 5),
        "shape_spread_c": round(max(0.0, min(2.5, float(shape_spread_c))), 5),
        "sw_day_scale": round(sw_day_scale, 5),
        "crit_trans": round(max(0.0, min(1.5, crit_trans)), 5),
        "snow_melt_pin": round(snow_melt_pin, 5),
        "phi_18": phi_18,
        "phi_22": phi_22,
        "phi_24": phi_24,
        "phi_27": phi_27,
        "phi_29": phi_29,
        "metar_16cat_channels": {
            "matched": bool(fx16["matched"]),
            "phi_entrain": round(float(fx16["phi_entrain"]), 6),
            "phi_adv_syn": round(float(fx16["phi_adv_syn"]), 6),
            "phi_now": round(float(fx16["phi_now"]), 6),
            "dP_syn_dt": fx16["dP_syn_dt"],
            "dTd_dt": fx16["dTd_dt"],
        },
        "x_scale_ua": list(s2_ua),
        "x_scale_v3": x_scale_v3,
        "x_scale_v5": x_scale_v5,
        "x_scale_v12": x_scale_v12,
        "raw_slope_anom": round(float(slope_anom), 6),
        "ua_adv_raw": round(float(ua_adv_raw), 6),
        "upper_air_active": bool(upper_air_24h is not None),
        "dt_airmass_24h_c": (
            round(float(_dt_air_v32_1), 5)
            if (
                _dt_air_v32_1 := compute_v32_1_hydro_airmass_dt_c(
                    elevation_m=elev_m,
                    hour=h_clamped,
                    upper_air_24h=upper_air_24h,
                    yday_upper_air_24h=yday_upper_air_24h,
                )
            )
            is not None
            else None
        ),
        "wspd_obs_ms": round(
            float(_w_obs_v32_1)
            if (
                (_w_obs_v32_1 := (
                    _val(h_clamped, "wind_mps")
                    if _val(h_clamped, "wind_mps") is not None
                    else (
                        (matched_reports.get(h_clamped) or {}).get("values", {}).get("wind_mps")
                        if isinstance((matched_reports.get(h_clamped) or {}).get("values"), Mapping)
                        else None
                    )
                ))
                is not None
                and math.isfinite(float(_w_obs_v32_1))
            )
            else 0.0,
            4,
        ),
    }
    _fc_w_v36_8_raw = _fc_hour(h_clamped).get("wind_mps")
    _fc_w_v36_8 = (
        round(float(_fc_w_v36_8_raw), 4)
        if (_fc_w_v36_8_raw is not None and math.isfinite(float(_fc_w_v36_8_raw)))
        else None
    )
    _w_obs_v36_8 = (
        float(_w_obs_v32_1)
        if (_w_obs_v32_1 is not None and math.isfinite(float(_w_obs_v32_1)))
        else None
    )
    out_state["fc_wspd_ms"] = _fc_w_v36_8
    out_state["rh_obs_pct"] = round(float(rh_obs_now), 2) if rh_obs_now is not None else None
    _wdir_v37_1 = _val(h_clamped, "wind_direction_deg", "wind_dir_deg")
    out_state["wdir_obs_deg"] = (
        round(float(_wdir_v37_1) % 360.0, 2)
        if (_wdir_v37_1 is not None and math.isfinite(float(_wdir_v37_1)))
        else None
    )
    out_state["wspd_anom_ms"] = (
        round(_w_obs_v36_8 - float(_fc_w_v36_8_raw), 4)
        if (_w_obs_v36_8 is not None and _fc_w_v36_8 is not None)
        else None
    )
    if is_v31_s1b_k1:
        out_state["gfs_upper_air_state"] = v31_gfs_ua_state
        out_state["gfs_g_deep"] = (
            round(float(v31_gfs_g_deep), 6) if v31_gfs_g_deep is not None else V31_S1B_G_DEEP_FALLBACK
        )
        out_state["gfs_g_sw_sol"] = (
            round(float(v31_gfs_g_sw_sol), 6) if v31_gfs_g_sw_sol is not None else 1.0
        )
        out_state["gfs_blh_pk_m"] = v31_gfs_blh_pk_m
        out_state["gfs_dtdz_k_per_km"] = v31_gfs_dtdz

    # v34 clean physics (SUB_noT11_noT31) + deduplicated causal intraday Kalman series (strictly additive)
    def _ua_v34(key: str) -> float | None:
        if upper_air_24h and key in upper_air_24h:
            arr_u = upper_air_24h[key]
            if arr_u is not None and h_clamped < len(arr_u) and arr_u[h_clamped] is not None:
                fv = float(arr_u[h_clamped])
                if math.isfinite(fv):
                    return fv
        if isinstance(gfs_upper_air_profile, Mapping) and gfs_upper_air_profile.get(key) is not None:
            fv = float(gfs_upper_air_profile[key])
            if math.isfinite(fv):
                return fv
        return None

    _wspd_v34_raw = _val(h_clamped, "wind_mps")
    if _wspd_v34_raw is None and isinstance((matched_reports.get(h_clamped) or {}).get("values"), Mapping):
        _wspd_v34_raw = (matched_reports.get(h_clamped) or {}).get("values", {}).get("wind_mps")
    _wspd_v34 = (
        float(_wspd_v34_raw)
        if (_wspd_v34_raw is not None and math.isfinite(float(_wspd_v34_raw)))
        else None
    )
    _bf_v34 = v34_compute_breakup_feasibility(
        elev_m,
        t_obs,
        _ua_v34("t925_c"),
        _ua_v34("t850_c"),
        _ua_v34("t700_c"),
        _wspd_v34,
    )
    _lo_s1b_v34 = max(0.0, min(1.0, float(phi_29[16]) / max(act, 1e-6))) if act > 1e-6 else 0.0
    _phi_v34 = [float(x) for x in phi_29]
    _phi_v34[24] = float(fx16.get("pure_lift", 0.0)) * v34_compute_phi24_cap_gate(_lo_s1b_v34, _bf_v34) * act
    _phi_v34[7] = float(phi_29[7]) * v34_compute_density_ratio(elev_m)
    _noon_v34 = compute_exact_solar_noon_h(lat, lon, str(event_date), tz_name)
    _sol_noon_el_v34 = solar_elevation_deg(lat, lon, str(event_date), tz_name, _noon_v34)
    _geom_v34 = v34_compute_phi28_solar_geom_factor(float(elev_deg), float(_sol_noon_el_v34))
    _p28_base_v34 = (
        float(expit(max(-20.0, min(20.0, (float(clock_h_float) - (float(t_pk_24h_val) + 0.75)) / 0.6))))
        * math.exp(-float(post_pk_adv_true) / 0.5)
        if t_pk_24h_val is not None
        else 0.0
    )
    _g_wf_v34 = (
        float(v30_p3d_g_wf)
        if is_v30_p3d
        else float(
            compute_v30_p3d_g_wf(
                low_obs=float(low_obs_val),
                cool_day_c=float(cool_day_val),
                dp_syn_dt=fx16.get("dP_syn_dt"),
            )
        )
    )
    _phi_v34[28] = _geom_v34 * _p28_base_v34 * (1.0 - _g_wf_v34)
    _snow_seen_v34 = False
    for hs in range(0, h_clamped + 1):
        if v34_report_has_frozen_or_snow(matched_reports.get(hs)):
            _snow_seen_v34 = True
    if all_settling_reports is not None:
        _cur_cap_v34 = cur_rec.get("valid_at") if isinstance(cur_rec, Mapping) else None
        for r_s in all_settling_reports:
            if not isinstance(r_s, Mapping):
                continue
            v_s = r_s.get("valid_at")
            if isinstance(_cur_cap_v34, datetime) and isinstance(v_s, datetime) and v_s > _cur_cap_v34:
                continue
            if v34_report_has_frozen_or_snow(r_s):
                _snow_seen_v34 = True
    _frozen_now_v34 = v34_report_has_frozen_or_snow(cur_rec)
    if _frozen_now_v34:
        _snow_seen_v34 = True
    _phi_v34[22] = float(snow_melt_pin_strength(t_obs, _snow_seen_v34, _frozen_now_v34)) * act
    for rj in V34_FULL_SAT_RETIRED_MEAN_SLOTS:
        _phi_v34[rj] = 0.0

    _rem24_v34 = max(0.0, min(1.0, 1.0 - float(tau_24h)))
    _xsc8_v34 = (float(s2_ua[0]) / rem) * _rem24_v34 if rem > 1e-6 else 0.0
    _xsc9_v34 = (float(s2_ua[1]) / rem) * _rem24_v34 if rem > 1e-6 else 0.0
    _, _xsc12_v34 = _compute_clim_scale_v5(st, event_date, eff_h_float, _rem24_v34, c_fut_max_raw)
    _xsc_v12_v34 = [_xsc8_v34, _xsc9_v34, 0.0, float(clim_sd_log), float(_xsc12_v34), 0.0, 0.0]

    _r_rem_v35: float | None = None
    _act_t4_v35: float | None = None
    if is_v35_wn3_t4_abc:
        _, _ghi_sub_v35, _ = v35_clear_sky_day_profile_elev(
            float(lat), float(lon), float(elev_m), str(event_date), tz_name,
        )
        _r_rem_v35 = v35_analytic_r_rem_solar(_ghi_sub_v35, float(clock_h_float))
        _phi_v34, _xsc_v12_v34, _act_t4_v35 = v35_apply_t4_abc_transforms(
            _phi_v34,
            _xsc_v12_v34,
            act_orig=float(act),
            r_rem_solar=_r_rem_v35,
            solar_elev_deg=float(elev_deg),
            solar_noon_elev_deg=float(_sol_noon_el_v34),
        )
    if is_v36_arm_ef:
        _rh_v36 = extract_canonical_report_rh(cur_rec) if isinstance(cur_rec, Mapping) else None
        if _rh_v36 is None:
            _rh_v36_raw = _val(h_clamped, "rh_pct")
            if _rh_v36_raw is not None and math.isfinite(float(_rh_v36_raw)):
                _rh_v36 = float(_rh_v36_raw)
        _phi_v34 = v36_apply_arm_ef_transforms(
            _phi_v34,
            rh_obs_pct=_rh_v36,
            sw_day_scale=float(sw_day_scale),
        )

    from . import p2_intraday_kalman as _p2_kf_state

    _cap_obs_ts = cur_rec.get("valid_at") if (isinstance(cur_rec, Mapping) and isinstance(cur_rec.get("valid_at"), datetime)) else None
    _intraday_obs_series = _p2_kf_state.build_dedup_intraday_obs_series(
        matched_reports=matched_reports,
        all_settling_reports=all_settling_reports,
        latest_report=latest_report,
        c_nat_24h=c24,
        event_date=str(event_date),
        tz_name=str(tz_name),
        hour=h_clamped,
        max_eff_h=(None if _cap_obs_ts is not None else eff_h_float),
        max_obs_ts=_cap_obs_ts,
    )
    out_state["phi_29_v34"] = _phi_v34
    out_state["x_scale_v12_v34"] = _xsc_v12_v34
    out_state["intraday_obs_series"] = _intraday_obs_series
    if is_v35_wn3_t4_abc:
        out_state["r_rem_solar"] = round(float(_r_rem_v35 or 0.0), 10)
        out_state["solar_noon_elev_deg"] = round(float(_sol_noon_el_v34), 4)
        out_state["act_t4"] = round(float(_act_t4_v35 or 0.0), 10)
    if _include_gear_history:
        rho_gear_seq_full: list[list[float]] = []
        rho_gear_seq_metar: list[list[float]] = []
        if 6 <= h_clamped <= 23:
            for hh in range(6, h_clamped):
                rec_hh = matched_reports.get(hh)
                if not isinstance(rec_hh, Mapping):
                    continue
                t_hh_raw, sub_hh = extract_canonical_report_temperature(rec_hh)
                if t_hh_raw is None:
                    continue
                t_hh = float(t_hh_raw)
                seen_p: list[tuple[int, float, Any, bool]] = []
                prefix_reports: dict[int, Mapping[str, Any]] = {}
                for h_p in range(0, hh + 1):
                    r_p = matched_reports.get(h_p)
                    if isinstance(r_p, Mapping):
                        prefix_reports[h_p] = r_p
                        tv_p, sub_p = extract_canonical_report_temperature(r_p)
                        if tv_p is not None:
                            seen_p.append((h_p, float(tv_p), r_p.get("valid_at"), sub_p))
                v_cur = rec_hh.get("valid_at")
                if all_settling_reports is not None and isinstance(v_cur, datetime):
                    for r_s in all_settling_reports:
                        if not isinstance(r_s, Mapping):
                            continue
                        v_s = r_s.get("valid_at")
                        if not isinstance(v_s, datetime) or v_s > v_cur:
                            continue
                        tv_s, sub_s = extract_canonical_report_temperature(r_s)
                        if tv_s is not None:
                            seen_p.append((hh, float(tv_s), v_s, sub_s))
                rm_hh = max(tp for _, tp, _, _ in seen_p) if seen_p else t_hh
                cool_hh = max(0.0, rm_hh - t_hh)
                hrs_hh = 0.0
                cool_unc_hh = 0.0
                if seen_p:
                    pk_entries = [(hp, tp, vp, sp_u) for hp, tp, vp, sp_u in seen_p if tp >= rm_hh - 1e-9]
                    peak_sub_hh = any(sp_u for _, _, _, sp_u in pk_entries)
                    cool_unc_hh = float(cooling_rounding_uncertainty_c(peak_sub_hh, sub_hh))
                    dt_pks = [vp for _, _, vp, _ in pk_entries if isinstance(vp, datetime)]
                    if dt_pks and isinstance(v_cur, datetime):
                        hrs_hh = max(0.0, (v_cur - max(dt_pks)).total_seconds() / 3600.0)
                    else:
                        h_pk, _, v_pk, _ = pk_entries[-1]
                        if isinstance(v_pk, datetime) and isinstance(v_cur, datetime):
                            hrs_hh = max(0.0, (v_cur - v_pk).total_seconds() / 3600.0)
                        else:
                            hrs_hh = float(max(0, hh - h_pk))
                sub_st = build_live_seb_state(
                    station_id=st,
                    event_date=event_date,
                    tz_name=tz_name,
                    hour=hh,
                    c_nat_24h=c24,
                    matched_reports=prefix_reports,
                    forecast_by_hour=forecast_by_hour,
                    swobs_by_hour=swobs_by_hour,
                    running_max_c=rm_hh,
                    cooling_from_peak_c=cool_hh,
                    hours_since_peak=hrs_hh,
                    yday_err_c=yday_err_c,
                    shape_spread_c=shape_spread_c,
                    upper_air_24h=upper_air_24h,
                    latest_report=None,
                    latest_local_hour=None,
                    as_of_local_hour=None,
                    all_settling_reports=all_settling_reports,
                    cooling_uncertainty_c=cool_unc_hh,
                    apply_v26_dry_gates=apply_v26_dry_gates,
                    _include_gear_history=False,
                )
                tau_hh = float(sub_st["tau"])
                td_hh = float(sub_st["t_dev_c"])
                phi_hh = sub_st["phi_24"]
                t_dev_eff_hh = td_hh + (
                    0.65 * cool_hh
                    if (is_int_metar and 0.35 <= tau_hh < 0.78 and 0.0 < cool_hh <= 1.05 and hrs_hh <= 1.5)
                    else 0.0
                )
                rho_gear_seq_full.append(
                    list(compute_rho_gearbox_features(t_dev_eff_hh, phi_hh, cool_hh, metar_only=False))
                )
                rho_gear_seq_metar.append(
                    list(compute_rho_gearbox_features(t_dev_eff_hh, phi_hh, cool_hh, metar_only=True))
                )
            t_dev_eff_cur = t_dev + (
                0.65 * cool_val
                if (is_int_metar and 0.35 <= tau < 0.78 and 0.0 < cool_val <= 1.05 and hrs_val <= 1.5)
                else 0.0
            )
            rho_gear_seq_full.append(
                list(compute_rho_gearbox_features(t_dev_eff_cur, phi_24, cool_val, metar_only=False))
            )
            rho_gear_seq_metar.append(
                list(compute_rho_gearbox_features(t_dev_eff_cur, phi_24, cool_val, metar_only=True))
            )
        out_state["rho_gear_seq_full"] = rho_gear_seq_full
        out_state["rho_gear_seq_metar"] = rho_gear_seq_metar
    return out_state


def resolve_canonical_m4_gate(
    artifact: Mapping[str, Any],
    *,
    evidence_mode: str,
    seb_state: Mapping[str, Any],
    require_present: bool = False,
) -> float:
    """Single canonical M4 convergence gate resolver shared by live materializer and offline G4 harnesses.

    - Returns ``0.0`` for pre-v14 schemas lacking M4 damping.
    - Reads ``g_m4_sat`` for ``FULL_SAT`` and ``g_m4_nosat`` for ``METAR_ONLY_NO_SAT``.
    - When ``require_present=True`` and ``mode_doc.get('m4_rho_damp_kappa') > 0``, fails closed
      with ``ContractError`` if the corresponding gate key is absent or non-finite in ``seb_state``.
    """
    if evidence_mode not in EVIDENCE_MODES:
        raise ContractError(f"seb_p1_invalid_evidence_mode:{evidence_mode}")
    caps = resolve_schema_capabilities(artifact)
    if not caps.is_v14_plus:
        return 0.0
    gate_key = "g_m4_sat" if evidence_mode == "FULL_SAT" else "g_m4_nosat"
    modes = artifact.get("modes")
    mode_doc = modes.get(evidence_mode) if isinstance(modes, Mapping) else None
    kappa = float(mode_doc.get("m4_rho_damp_kappa") or 0.0) if isinstance(mode_doc, Mapping) else 0.0
    raw = seb_state.get(gate_key)
    if raw is None:
        if require_present and kappa > 0.0:
            raise ContractError(f"seb_p1_m4_gate_missing:{evidence_mode}:{gate_key}")
        return 0.0
    return _finite_float(raw, f"seb_p1_m4_gate_nonfinite:{gate_key}")


def build_canonical_infer_kwargs(
    *,
    artifact: Mapping[str, Any],
    station_id: str,
    event_date: str,
    evidence_mode: str,
    ordered_buckets: Sequence[str],
    bucket_intervals_c: Mapping[str, Sequence[float | None]],
    prior_p0: Sequence[float],
    p0_mu_c: float,
    excluded_indices: Sequence[int],
    seb_state: Mapping[str, Any],
    rmax_c: float,
    cool_from_peak_c: float,
    hours_since_peak: float,
    floor: float = PROBABILITY_FLOOR,
    require_m4_gate_present: bool = False,
) -> dict[str, Any]:
    """Assemble canonical ``seb_bayes_p1.infer(...)`` kwargs shared by live materializer and offline G4 harnesses.

    Enforces single-authority schema dispatch via ``resolve_schema_capabilities(artifact)`` and
    fail-closed ``feature_profile`` alignment for v29+ artifacts.
    """
    if evidence_mode not in EVIDENCE_MODES:
        raise ContractError(f"seb_p1_invalid_evidence_mode:{evidence_mode}")
    caps = resolve_schema_capabilities(artifact)
    if caps.is_v29_plus:
        state_fp = str(seb_state.get("feature_profile") or FEATURE_PROFILE_LEGACY_V28)
        if state_fp != caps.feature_profile:
            raise ContractError(f"seb_p1_feature_profile_mismatch:art={caps.feature_profile}:state={state_fp}")
    is_v12_seb = caps.is_v12_plus
    is_v11_seb = caps.is_v11_plus
    gear_key = "rho_gear_seq_full" if evidence_mode == "FULL_SAT" else "rho_gear_seq_metar"
    if is_v12_seb:
        phi_arg = list(
            seb_state.get("phi_29")
            or (list(seb_state.get("phi_27") or (list(seb_state["phi_24"]) + [0.0, 0.0, 0.0])) + [0.0, 0.0])
        )
        x_scale_arg = list(
            seb_state.get("x_scale_v12")
            or seb_state.get("x_scale_v5")
            or seb_state.get("x_scale_v3")
            or seb_state.get("x_scale_ua")
            or (0.0, 0.0)
        )
        tau_arg = _finite_float(seb_state.get("tau_24h", seb_state["tau"]), "seb_p1_tau_nonfinite")
        post_cut_arg = _finite_float(seb_state.get("post_cut_24h", seb_state["post_cut"]), "seb_p1_post_cut_nonfinite")
        tau_orig_arg: float | None = _finite_float(seb_state["tau"], "seb_p1_tau_orig_nonfinite")
        cool_arg = (
            _finite_float(seb_state["cool_day_c"], "seb_p1_cool_nonfinite")
            if seb_state.get("cool_day_c") is not None
            else _finite_float(cool_from_peak_c, "seb_p1_cool_nonfinite")
        )
        hrs_arg = (
            _finite_float(seb_state["hrs_since_day_peak"], "seb_p1_hrs_nonfinite")
            if seb_state.get("hrs_since_day_peak") is not None
            else _finite_float(hours_since_peak, "seb_p1_hrs_nonfinite")
        )
        local_h_arg: float | None = (
            _finite_float(seb_state["local_hour_for_tail"], "seb_p1_local_hour_nonfinite")
            if seb_state.get("local_hour_for_tail") is not None
            else (
                _finite_float(seb_state["eff_local_hour"], "seb_p1_local_hour_nonfinite")
                if seb_state.get("eff_local_hour") is not None
                else None
            )
        )
    else:
        phi_arg = (
            list(seb_state.get("phi_27") or (list(seb_state["phi_24"]) + [0.0, 0.0, 0.0]))
            if is_v11_seb
            else list(seb_state.get("phi_24") or seb_state.get("phi_22") or seb_state["phi_18"])
        )
        x_scale_arg = list(
            seb_state.get("x_scale_v5")
            or seb_state.get("x_scale_v3")
            or seb_state.get("x_scale_ua")
            or (0.0, 0.0)
        )
        tau_arg = _finite_float(seb_state["tau"], "seb_p1_tau_nonfinite")
        post_cut_arg = _finite_float(seb_state["post_cut"], "seb_p1_post_cut_nonfinite")
        tau_orig_arg = None
        cool_arg = _finite_float(cool_from_peak_c, "seb_p1_cool_nonfinite")
        hrs_arg = _finite_float(hours_since_peak, "seb_p1_hrs_nonfinite")
        local_h_arg = None
    tdev_arg = (
        _finite_float(seb_state["t_dev_01_c"], "seb_p1_tdev01_nonfinite")
        if (is_v11_seb and seb_state.get("t_dev_01_c") is not None)
        else _finite_float(seb_state["t_dev_c"], "seb_p1_tdev_nonfinite")
    )
    m4_gate = resolve_canonical_m4_gate(
        artifact,
        evidence_mode=evidence_mode,
        seb_state=seb_state,
        require_present=require_m4_gate_present,
    )
    kwargs_out: dict[str, Any] = {
        "artifact": artifact,
        "station_id": station_id,
        "event_date": event_date,
        "evidence_mode": evidence_mode,
        "ordered_buckets": list(ordered_buckets),
        "bucket_intervals_c": bucket_intervals_c,
        "prior_p0": list(prior_p0),
        "p0_mu_c": _finite_float(p0_mu_c, "seb_p1_p0_mu_nonfinite"),
        "excluded_indices": list(excluded_indices),
        "is_integer_metar": bool(seb_state["is_integer_metar"]),
        "tau": tau_arg,
        "post_cut": post_cut_arg,
        "c_fut_max_c": _finite_float(seb_state["c_fut_max_c"], "seb_p1_cfut_nonfinite"),
        "t_dev_c": tdev_arg,
        "rmax_c": _finite_float(rmax_c, "seb_p1_rmax_nonfinite"),
        "cool_from_peak_c": cool_arg,
        "hours_since_peak": hrs_arg,
        "yday_err_c": _finite_float(seb_state["yday_err_c"], "seb_p1_yday_nonfinite"),
        "shape_spread_c": _finite_float(seb_state["shape_spread_c"], "seb_p1_spread_nonfinite"),
        "crit_trans": _finite_float(seb_state["crit_trans"], "seb_p1_crit_nonfinite"),
        "phi_mean": phi_arg,
        "x_scale_ua": x_scale_arg,
        "rho_gear_seq": seb_state.get(gear_key) if gear_key in seb_state else None,
        "tau_orig": tau_orig_arg,
        "local_hour": local_h_arg,
        "peak_hour_local": seb_state.get("peak_hour_local"),
        "peak_hour_day_local": seb_state.get("peak_hour_day_local"),
        "peak_regime": seb_state.get("peak_regime"),
        "hours_to_peak": seb_state.get("hours_to_peak"),
        "post_pk_adv": seb_state.get("post_pk_adv"),
        "peak_regime_true": seb_state.get("peak_regime_true"),
        "hours_to_peak_true": seb_state.get("hours_to_peak_true"),
        "post_pk_adv_true": seb_state.get("post_pk_adv_true"),
        "m4_convergence_gate": m4_gate,
        "ua_adv_raw": seb_state.get("ua_adv_raw"),
        "raw_slope_anom": seb_state.get("raw_slope_anom"),
        "solar_elev_deg": seb_state.get("solar_elev_deg"),
        "floor": floor,
    }
    if caps.is_v31_plus:
        kwargs_out["gfs_upper_air_state"] = seb_state.get("gfs_upper_air_state")
        kwargs_out["gfs_g_deep"] = seb_state.get("gfs_g_deep")
    if caps.is_v32_1_plus:
        kwargs_out["dt_airmass_24h_c"] = seb_state.get("dt_airmass_24h_c")
        kwargs_out["wspd_obs_ms"] = seb_state.get("wspd_obs_ms")
    if resolve_mode_stage_a_physics_schema(artifact, evidence_mode) == STAGE_A_PHYSICS_SCHEMA_V34:
        if seb_state.get("phi_29_v34") is not None:
            kwargs_out["phi_mean"] = list(seb_state["phi_29_v34"])
        if seb_state.get("x_scale_v12_v34") is not None:
            kwargs_out["x_scale_ua"] = list(seb_state["x_scale_v12_v34"])
        if seb_state.get("intraday_obs_series") is not None:
            kwargs_out["intraday_obs_series"] = seb_state["intraday_obs_series"]
        if seb_state.get("kalman_b_hat") is not None:
            kwargs_out["kalman_b_hat"] = seb_state["kalman_b_hat"]
        if seb_state.get("kalman_v_hat") is not None:
            kwargs_out["kalman_v_hat"] = seb_state["kalman_v_hat"]
        if seb_state.get("kalman_nis") is not None:
            kwargs_out["kalman_nis"] = seb_state["kalman_nis"]
        if seb_state.get("kalman_n_obs") is not None:
            kwargs_out["kalman_n_obs"] = seb_state["kalman_n_obs"]
        if seb_state.get("kalman_last_obs_ts") is not None:
            kwargs_out["kalman_last_obs_ts"] = seb_state["kalman_last_obs_ts"]
        _wa_v36_8 = seb_state.get("wspd_anom_ms")
        if _wa_v36_8 is not None:
            kwargs_out["wspd_anom_ms"] = _wa_v36_8
        _m16_v36_8 = seb_state.get("metar_16cat_channels") if isinstance(seb_state.get("metar_16cat_channels"), Mapping) else {}
        _dp_v36_8 = _m16_v36_8.get("dP_syn_dt") if _m16_v36_8.get("dP_syn_dt") is not None else seb_state.get("dp_syn_dt")
        if _dp_v36_8 is not None:
            kwargs_out["dp_syn_dt"] = _dp_v36_8
        _dt_v36_8 = _m16_v36_8.get("dTd_dt") if _m16_v36_8.get("dTd_dt") is not None else seb_state.get("dtd_dt")
        if _dt_v36_8 is not None:
            kwargs_out["dtd_dt"] = _dt_v36_8
        _rh_v37_0 = seb_state.get("rh_obs_pct")
        if _rh_v37_0 is not None:
            kwargs_out["rh_obs_pct"] = _rh_v37_0
        _lo6_v37_1 = seb_state.get("lo_6h")
        if _lo6_v37_1 is not None:
            kwargs_out["lo_6h"] = _lo6_v37_1
        _upw_v37_1 = seb_state.get("upwind_kt_40km_gsol")
        if _upw_v37_1 is not None:
            kwargs_out["upwind_kt_40km_gsol"] = _upw_v37_1
        _dt1_v37_2 = seb_state.get("dt_1h_c")
        if _dt1_v37_2 is not None:
            kwargs_out["dt_1h_c"] = _dt1_v37_2
        _f4_v37_2 = seb_state.get("fast4_nwp_phi")
        if _f4_v37_2 is not None:
            kwargs_out["fast4_nwp_phi"] = _f4_v37_2
        _dtr_fc_v38 = seb_state.get("dtr_fc_c")
        if _dtr_fc_v38 is not None:
            kwargs_out["dtr_fc_c"] = _finite_float(_dtr_fc_v38, "seb_p1_dtr_fc_nonfinite")
    return kwargs_out


def assert_g4_materializer_m4_parity(
    *,
    artifact: Mapping[str, Any],
    evidence_mode: str,
    offline_m4_gate: float,
    live_seb_state: Mapping[str, Any],
    tol: float = 1e-9,
) -> float:
    """Fail-closed G4 guard catching offline-vs-live M4 convergence gate omissions (e.g. ``gm4=0.0``)."""
    if evidence_mode not in EVIDENCE_MODES:
        raise ContractError(f"seb_p1_invalid_evidence_mode:{evidence_mode}")
    modes = artifact.get("modes")
    mode_doc = modes.get(evidence_mode) if isinstance(modes, Mapping) else None
    kappa = float(mode_doc.get("m4_rho_damp_kappa") or 0.0) if isinstance(mode_doc, Mapping) else 0.0
    live_gate = resolve_canonical_m4_gate(
        artifact,
        evidence_mode=evidence_mode,
        seb_state=live_seb_state,
        require_present=(kappa > 0.0),
    )
    off_gate = _finite_float(offline_m4_gate, "seb_p1_offline_m4_gate_nonfinite")
    if kappa > 0.0 and abs(off_gate - live_gate) > float(tol):
        raise ContractError(
            f"g4_m4_gate_parity_breach:{evidence_mode}:kappa={kappa:.4f}:"
            f"offline={off_gate:.6f}:live={live_gate:.6f}"
        )
    return live_gate
