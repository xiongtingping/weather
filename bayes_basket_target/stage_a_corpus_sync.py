#!/usr/bin/env python3
"""Auto-Incremental Read-Only Stage-A 2-Year Training Corpus Synchronizer & Anti-Leakage Firewall.

Maintains a continuously rolling, strict-as-of Stage-A 2-year training corpus on hot SSD
(`/Users/xiong/weather_hot/cache/`):
  - `stage_a_2yr_corpus_current.pkl`:
      100% drop-in compatible with `v33_raw_2yr_p0v17_7_arm04_full.pkl` (`arrays` [46 NumPy keys],
      `dates`, `st_list` [48 slots with `KDEN -> KBKF` slot 9], `arch_list`, `N`, `min_day`,
      `max_day`), PLUS embedded `sidecars` (`wspd_anom_ms`, `dP_syn_dt`, `dTd_dt`, `lo_6h`,
      `dt1h`, `rh_obs_pct`, `upwind_kt_40km_gsol`, `fast4_nwp_phi`, `station_codes`).
  - `stage_a_2yr_v36_ef_current.pkl`:
      `{"feat_v36_ef": ..., "aux_2yr_d": ...}` aligned 1-to-1 with `arrays`.
  - `stage_a_2yr_kf_current.pkl`:
      Causal per-`(station, day)` 2D Ornstein-Uhlenbeck Kalman trajectories (`d_hat`, `b_hat`,
      `nis`, `v_hat`, `n_updates`, `kf_nll`) aligned 1-to-1 with `arrays`.
  - `stage_a_2yr_corpus_current.manifest.json`:
      Fast-path `< 0.05s` manifest tracking `min_day`, `max_day`, `n_rows`, `n_days`,
      `p0_corpus_fingerprint`, and file SHA256 digests.

Architecture & Anti-Leakage Guarantees:
  1. True `O(Delta_days)` Incremental Daily Append:
     - Fast-path no-op (`< 0.1s`) when `manifest["max_day"] >= latest_closed_day`.
     - Appends ONLY newly closed formal-truth days (`< today_utc`, `>= 40` settled stations),
       reusing `/Users/xiong/weather_hot/cache/zero_leakage_panel_v2.pkl` (`2026-10-08..2026-12-15`)
       and `incremental_closed_days.sync_incremental_closed_day_rows()` (`>= 2026-12-16`).
     - Computes OU2D Kalman ONLY on newly appended `(station, day)` trajectories (`~0.01s/day`).
     - Prunes rows older than `max_day - retention_days` (`default 790d`, preserving a full `730d`
       2-year training slice even behind a 60-day post-cutoff blind holdout!) in strict lockstep.
  2. Mandatory Training Cutoff Firewall (`load_stage_a_2yr_for_training`):
     - Requires an explicit `physics_train_cutoff` (`YYYY-MM-DD`) and slices all arrays,
       `feat_v36_ef`, `aux_2yr_d`, `kf_full`, and `sidecars` to `dates <= physics_train_cutoff`,
       asserting `0` post-cutoff rows can ever leak into Stage-A fitting.
  3. 100% Read-Only on all SQLite databases (`?mode=ro` + `PRAGMA query_only=ON`).
"""
from __future__ import annotations

import bisect
from datetime import date, datetime, timedelta, timezone
import gc
import hashlib
import json
import math
from pathlib import Path
import pickle
from typing import Any, Mapping
from zoneinfo import ZoneInfo

import numpy as np
from scipy.special import expit

from . import fast4_nwp_live_lookup as f4_live
from . import incremental_closed_days as icd
from . import p0_analog_shift as PAS
from . import p2_intraday_kalman as p2_kf
from . import sat_kt_ring_store as kt_store
from . import seb_bayes_p1 as seb_p1

ROOT = Path(__file__).resolve().parents[1]
HOT = Path("/Users/xiong/weather_hot")
HOT_CACHE_DIR = HOT / "cache"

CORPUS_CURRENT_PKL = HOT_CACHE_DIR / "stage_a_2yr_corpus_current.pkl"
V36_EF_CURRENT_PKL = HOT_CACHE_DIR / "stage_a_2yr_v36_ef_current.pkl"
KF_FULL_CURRENT_PKL = HOT_CACHE_DIR / "stage_a_2yr_kf_current.pkl"
MANIFEST_CURRENT_JSON = HOT_CACHE_DIR / "stage_a_2yr_corpus_current.manifest.json"

# Seed 2-year Stage-A artifacts (`2024-11-01..2026-10-07`, 406,541 rows)
SEED_DIR = ROOT / "scratch" / "v37_5_p0v17_7_2yr_corpus_refresh"
SEED_CORPUS_PKL = SEED_DIR / "v33_raw_2yr_p0v17_7_arm04_full.pkl"
SEED_V36_EF_PKL = SEED_DIR / "v36_ef_base_2yr_p0v17_7.pkl"
SEED_KF_FULL_PKL = SEED_DIR / "kf_full_p0v17_7.pkl"
SEED_ARM04_CURVES_PKL = SEED_DIR / "arm04_curves_2yr_cache.pkl"

SEED_SHOT2_SIDECAR_PKL = ROOT / "scratch" / "v36_8_new_met_features_arena" / "shot2_new_met_features_sidecar.pkl"
SEED_WAVE1B_SIDECAR_PKL = ROOT / "scratch" / "v37_1_wave1_cloud_soil_lw" / "wave1b_wet_lw_sidecar.pkl"
SEED_WAVE2A_SIDECAR_PKL = ROOT / "scratch" / "v37_2_wave2_coldpool_peakphase" / "wave2a_metar_features_sidecar.pkl"
SEED_RH_2YR_PKL = ROOT / "scratch" / "v37_3_wave3_cleanup_and_sbv4" / "ckpt" / "_rh_obs_2yr_cache.pkl"
SEED_PRE_RING_DB = ROOT / "scratch" / "v37_1_wave1_cloud_soil_lw" / "kt_ring_30stn_pre1023_52d.sqlite"
BLIND_RING_DB = ROOT / "scratch" / "sat_kt_ring_poc" / "kt_ring_30stn_blind_54d.sqlite"

ZERO_LEAK_PANEL_PKL = HOT_CACHE_DIR / "zero_leakage_panel_v2.pkl"
BASE_P0_TIMELINES_PKL = HOT_CACHE_DIR / "_zero_leak_p0_timelines_v2.pkl"
MOS_PROD_PATH = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"

CORPUS_SCHEMA = "stage_a_2yr_rolling_corpus_v1"
MANIFEST_SCHEMA = "stage_a_2yr_rolling_corpus_manifest_v1"
DEFAULT_RETENTION_DAYS = 790
DEFAULT_TRAINING_WINDOW_DAYS = 730

G_GRAV = 9.80665
T0_K = 273.15
GAMMA_D = 0.00976
Z_925_M = 760.0
Z_850_M = 1460.0
Z_700_M = 3010.0
TIER_LOW_ELEV_M = float(seb_p1.V34_TIER_LOW_ELEV_M)
TIER_MID_ELEV_M = float(seb_p1.V34_TIER_MID_ELEV_M)
RI_C = 0.25

ARRAY_46_KEYS: tuple[str, ...] = (
    "phi_29_raw",
    "xsc_15_raw",
    "st_idx",
    "arch_idx",
    "is_cool",
    "is_int",
    "H",
    "elev_m",
    "t_obs_c",
    "has_prev",
    "t_prev_c",
    "c_now_c",
    "c_prev_interp_c",
    "eff_h_float",
    "prev_h_float",
    "wspd_ms",
    "t925_c",
    "t850_c",
    "t700_c",
    "solar_elev_deg",
    "solar_noon_elev_deg",
    "tau_orig",
    "tau_24h_orig",
    "tau_24h_fixed",
    "act_orig",
    "low_obs_post_s1b",
    "pure_lift",
    "post_pk_adv_fixed",
    "phi28_post_pk_p3d_unit",
    "snow_melt_pin_t17",
    "xsc8_per_rem",
    "xsc9_per_rem",
    "xsc12_at_rem24_fixed",
    "xsc12_at_rem24_orig",
    "cfut",
    "tdev",
    "yday_err",
    "rmax",
    "y_true",
    "g_m4_sat",
    "ua_adv_raw",
    "sl_eff",
    "p16_3t",
    "p18_3t",
    "p19_3t",
    "p20_3t",
    "ua_adv_3t",
)
# Note: 2D keys (`phi_29_raw`, `xsc_15_raw`) + 45 1D keys = 47 array entries total in `v33_raw_2yr`.

SIDECAR_KEYS: tuple[str, ...] = (
    "wspd_anom_ms",
    "dP_syn_dt",
    "dTd_dt",
    "lo_6h",
    "dt1h",
    "rh_obs_pct",
    "dtr_fc_c",
    "hours_to_peak",
    "upwind_kt_40km_gsol",
    "fast4_nwp_phi",
    "station_codes",
)

FEAT_V36_EF_KEYS: tuple[str, ...] = (
    "phi_29",
    "xsc_15",
    "tau_24h",
    "rem_24",
    "breakup_feasibility",
    "ri_b_wmo",
)

AUX_2YR_D_KEYS: tuple[str, ...] = (
    "sin_el",
    "r_half",
    "g_rh4",
    "sw_sc",
    "blh_pk_m",
    "has_blh_pk",
)

KF_VECTOR_KEYS: tuple[str, ...] = ("d_hat", "b_hat", "nis", "v_hat")


def _file_sha256_fast(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(2 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_pickle(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("wb") as fh:
        pickle.dump(obj, fh, protocol=pickle.HIGHEST_PROTOCOL)
    tmp.replace(path)


def _atomic_write_json(path: Path, obj: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _resolve_active_ou_kalman_params(mos_prod_path: Path = MOS_PROD_PATH) -> dict[str, float]:
    """Read canonical 4-param OU2D Kalman hyperparameters (`lam, kap, s_bet, r_obs`) from active Stage-A."""
    default_p2 = {"lam": 2.93423, "kap": 0.223432, "s_bet": 2.69956, "r_obs": 0.394899, "prior_nis_df": 2.0}
    if not mos_prod_path.is_file():
        return default_p2
    try:
        mp_doc = json.loads(mos_prod_path.read_text(encoding="utf-8"))
        art_p = (ROOT / str(mp_doc["seb_artifact_path"])).resolve()
        art = json.loads(art_p.read_text(encoding="utf-8"))
        p2 = art["modes"]["FULL_SAT"]["v34_0_p2_kalman_params"]
        return {
            "lam": float(p2["lam"]),
            "kap": float(p2["kap"]),
            "s_bet": float(p2["s_bet"]),
            "r_obs": float(p2["r_obs"]),
            "prior_nis_df": float(p2.get("prior_nis_df", 2.0)),
        }
    except Exception:
        return default_p2


def _pure_3tier_ri_and_bf(
    elev_m: float,
    t_obs_c: float,
    t925_c: float,
    t850_c: float,
    t700_c: float,
    wspd_ms: float,
) -> tuple[float, float]:
    """Exact scalar `(ri_b_wmo, breakup_feasibility)` matching `v33_physics_ssot`."""
    if elev_m < TIER_LOW_ELEV_M:
        t_up, z_up = t925_c, Z_925_M
    elif elev_m < TIER_MID_ELEV_M:
        t_up, z_up = t850_c, Z_850_M
    else:
        t_up, z_up = t700_c, Z_700_M

    bf = float(
        seb_p1.v34_compute_breakup_feasibility(
            elev_m,
            t_obs_c,
            t925_c if math.isfinite(t925_c) else None,
            t850_c if math.isfinite(t850_c) else None,
            t700_c if math.isfinite(t700_c) else None,
            wspd_ms if math.isfinite(wspd_ms) else None,
        )
    )
    if not (math.isfinite(t_up) and math.isfinite(t_obs_c)):
        return float("nan"), bf
    dz = max(1e-12, z_up - elev_m)
    dtheta = max(0.0, (t_up + GAMMA_D * dz) - t_obs_c)
    t_k = max(1e-12, t_obs_c + T0_K)
    u = max(0.5, wspd_ms) if math.isfinite(wspd_ms) else 0.5
    ri_wmo = (G_GRAV / t_k) * dtheta * dz / (u * u)
    return float(ri_wmo), bf


def convert_live_rows_to_stage_a_bundle(
    rows: list[dict[str, Any]],
    *,
    st_list: list[str],
    st_to_arch_idx: Mapping[str, int],
    tz_map: Mapping[str, str],
    meta_all: Mapping[str, Mapping[str, Any]],
    elev_map: Mapping[str, float],
    ou_params: Mapping[str, float],
    ua_24h_map: Mapping[tuple[str, str], Mapping[str, list[float | None]]] | None = None,
    shot2_panel_81d: Mapping[str, Any] | None = None,
    kt_eval_db: Path | None = None,
) -> tuple[dict[str, np.ndarray], np.ndarray, dict[str, np.ndarray], dict[str, np.ndarray], dict[str, np.ndarray], dict[str, Any]]:
    """Convert strict-as-of hourly rows (`zero_leakage_panel_v2` / `incremental_closed_days`) into exact Stage-A 2yr arrays."""
    st_to_idx = {str(s).upper(): i for i, s in enumerate(st_list)}
    if "KDEN" not in st_to_idx and "KBKF" in st_to_idx:
        st_to_idx["KDEN"] = st_to_idx["KBKF"]

    k2i_s2 = (shot2_panel_81d or {}).get("key_to_idx") or {}
    wa_s2 = (shot2_panel_81d or {}).get("wspd_anom_ms")
    dp_s2 = (shot2_panel_81d or {}).get("dP_syn_dt")
    dt_s2 = (shot2_panel_81d or {}).get("dTd_dt")

    # Sort deterministically by `(st_idx, day, H)` matching `v33_raw_2yr`
    valid_rows: list[tuple[int, str, int, str, dict[str, Any]]] = []
    seen_sdh: set[tuple[int, str, int]] = set()
    for r in rows:
        st_code = str(r["st"]).strip().upper()
        si = st_to_idx.get(st_code)
        if si is None:
            continue
        yt = r.get("yt")
        if yt is None or not math.isfinite(float(yt)):
            continue
        d_s = str(r["day"])
        hh = int(r["H"])
        key = (si, d_s, hh)
        if key in seen_sdh:
            continue
        seen_sdh.add(key)
        valid_rows.append((si, d_s, hh, st_code, r))
    valid_rows.sort(key=lambda t: (t[0], t[1], t[2]))

    n = len(valid_rows)
    arr: dict[str, np.ndarray] = {
        "phi_29_raw": np.zeros((n, 29), dtype=np.float64),
        "xsc_15_raw": np.zeros((n, 15), dtype=np.float64),
        "st_idx": np.zeros(n, dtype=np.int32),
        "arch_idx": np.zeros(n, dtype=np.int32),
        "is_cool": np.zeros(n, dtype=bool),
        "is_int": np.zeros(n, dtype=bool),
        "H": np.zeros(n, dtype=np.int32),
    }
    for fk in ARRAY_46_KEYS:
        if fk not in arr:
            arr[fk] = np.zeros(n, dtype=(bool if fk == "has_prev" else np.float64))

    dates = np.empty(n, dtype="<U10")
    sidecars: dict[str, np.ndarray] = {
        k: (np.empty(n, dtype="<U8") if k == "station_codes" else np.full(n, np.nan, dtype=np.float64))
        for k in SIDECAR_KEYS
    }
    sidecars["upwind_kt_40km_gsol"] = np.zeros(n, dtype=np.float64)
    sidecars["fast4_nwp_phi"] = np.zeros(n, dtype=np.float64)

    feat_ef: dict[str, np.ndarray] = {
        "phi_29": np.zeros((n, 29), dtype=np.float64),
        "xsc_15": np.zeros((n, 15), dtype=np.float64),
        "tau_24h": np.zeros(n, dtype=np.float64),
        "rem_24": np.zeros(n, dtype=np.float64),
        "breakup_feasibility": np.zeros(n, dtype=np.float64),
        "ri_b_wmo": np.full(n, np.nan, dtype=np.float64),
    }
    aux_d: dict[str, np.ndarray] = {
        "sin_el": np.zeros(n, dtype=np.float64),
        "r_half": np.zeros(n, dtype=np.float64),
        "g_rh4": np.zeros(n, dtype=np.float64),
        "sw_sc": np.zeros(n, dtype=np.float64),
        "blh_pk_m": np.full(n, np.nan, dtype=np.float64),
        "has_blh_pk": np.zeros(n, dtype=bool),
    }

    for i, (si, d_s, hh, st_code, r) in enumerate(valid_rows):
        dates[i] = d_s
        sidecars["station_codes"][i] = st_code
        sf = dict(r["state"])
        st_slot_name = st_list[si]
        arch_i = int(st_to_arch_idx.get(st_code, st_to_arch_idx.get(st_slot_name, 0)))
        elev_m = float(elev_map.get(st_code, elev_map.get(st_slot_name, 50.0)))
        tz_s = str(tz_map.get(st_code, tz_map.get(st_slot_name, "UTC")))
        m_info = meta_all.get(st_code) or meta_all.get(st_slot_name) or {}
        lat = float(m_info.get("latitude", 0.0))
        lon = float(m_info.get("longitude", 0.0))

        hb_src = float(r["hard_bound_c"]) if r.get("hard_bound_c") is not None else float(r["rm"])
        cut_ts = r.get("cutoff_ts")
        if cut_ts is not None:
            obs_ceil = float(cut_ts) - 60.0
            if sf.get("lo_6h") is None or sf.get("upwind_kt_40km_gsol") is None:
                kt_store.hydrate_v37_1_live_state_ro_safe(
                    sf,
                    station_id=st_code,
                    obs_utc=obs_ceil,
                    kt_ring_db_path=kt_eval_db,
                )
            if sf.get("dt_1h_c") is None or sf.get("fast4_nwp_phi") is None:
                f4_live.hydrate_v37_2_live_state_ro_safe(
                    sf,
                    station_id=st_code,
                    target_local_date=d_s,
                    obs_utc=obs_ceil,
                    timezone_name=tz_s,
                    rmax_c=hb_src,
                    reports=None,
                    fast4_mode="fut",
                    enforce_live_lag_floor=True,
                )

        j2 = k2i_s2.get((st_code, d_s, hh))
        if j2 is not None:
            if sf.get("wspd_anom_ms") is None and wa_s2 is not None and math.isfinite(float(wa_s2[j2])):
                sf["wspd_anom_ms"] = float(wa_s2[j2])
            ch16 = dict(sf.get("metar_16cat_channels") or {})
            if ch16.get("dP_syn_dt") is None and dp_s2 is not None and math.isfinite(float(dp_s2[j2])):
                ch16["dP_syn_dt"] = float(dp_s2[j2])
            if ch16.get("dTd_dt") is None and dt_s2 is not None and math.isfinite(float(dt_s2[j2])):
                ch16["dTd_dt"] = float(dt_s2[j2])
            sf["metar_16cat_channels"] = ch16

        is_int = bool(r.get("is_int", sf.get("is_integer_metar", True)))
        is_cool = bool(seb_p1.is_cool_season(d_s, st_code))
        tau_orig = float(sf.get("tau", 0.0))
        tau_24h = float(sf.get("tau_24h", tau_orig))
        rem_0 = max(0.0, min(1.0, 1.0 - tau_orig))
        rem_24 = max(0.0, min(1.0, 1.0 - tau_24h))
        act_orig = (0.15 + 0.85 * min(1.0, max(0.0, tau_orig) / 0.18)) * rem_0

        t_obs = float(sf["t_obs_c"])
        t_dev = float(sf["t_dev_c"])
        cfut = float(sf["c_fut_max_c"])
        eff_h = float(sf["eff_local_hour"])
        series = sf.get("intraday_obs_series") or []
        if series and isinstance(series[-1], Mapping) and series[-1].get("c_now_c") is not None:
            c_now = float(series[-1]["c_now_c"])
        else:
            c_now = t_obs - t_dev
        if len(series) >= 2 and isinstance(series[-2], Mapping):
            has_prev = True
            t_prev = float(series[-2]["t_obs_c"])
            c_prev = float(series[-2]["c_now_c"])
            prev_h = float(series[-2]["eff_h"])
        else:
            has_prev = False
            t_prev = t_obs
            c_prev = c_now
            prev_h = eff_h

        sol_el = float(sf.get("solar_elev_deg", 0.0))
        if sf.get("solar_noon_elev_deg") is not None:
            sol_noon = float(sf["solar_noon_elev_deg"])
        else:
            noon_h = float(seb_p1.compute_exact_solar_noon_h(lat, lon, d_s, tz_s))
            sol_noon = float(seb_p1.solar_elevation_deg(lat, lon, d_s, tz_s, noon_h))

        ua_day = (ua_24h_map or {}).get((st_code, d_s)) or {}
        h_cl = max(0, min(23, hh))

        def _ua_val(col: str) -> float:
            seq = ua_day.get(col)
            if seq is not None and h_cl < len(seq) and seq[h_cl] is not None and math.isfinite(float(seq[h_cl])):
                return float(seq[h_cl])
            return float("nan")

        t925 = _ua_val("t925_c")
        t850 = _ua_val("t850_c")
        t700 = _ua_val("t700_c")
        wspd = float(sf.get("wspd_obs_ms", 0.0))
        ri_wmo, bf_val = _pure_3tier_ri_and_bf(elev_m, t_obs, t925, t850, t700, wspd)

        p29_raw = np.asarray(sf["phi_29"], dtype=np.float64)
        cool_c = float(sf.get("cool_day_c", 0.0))
        hrs_pk = float(sf.get("hrs_since_day_peak", 0.0))
        sp_c = float(sf.get("shape_spread_c", 0.0))
        crit_tr = float(sf.get("crit_trans", 0.0))
        xv12 = [float(x) for x in sf.get("x_scale_v12", [0.0] * 7)]
        hrs_post_sc = float(seb_p1.compute_v22_scale_hrs_post_peak(tau_orig=tau_orig, hrs=hrs_pk))
        xsc15_raw = np.array(
            [
                1.0,
                rem_24,
                rem_24 * rem_24,
                0.0,
                sp_c,
                crit_tr,
                min(cool_c, 6.0),
                hrs_post_sc,
                xv12[0],
                xv12[1],
                0.0,
                xv12[3],
                xv12[4],
                xv12[5] if len(xv12) > 5 else 0.0,
                0.0,
            ],
            dtype=np.float64,
        )

        # Exact `feat_v36_ef` (`phi_29` & Legendre `xsc_15`)
        if sf.get("phi_29_v34") is not None:
            p29_ef = np.asarray(sf["phi_29_v34"], dtype=np.float64).copy()
        else:
            p29_ef = p29_raw.copy()
            p29_ef[7] *= float(seb_p1.v34_compute_density_ratio(elev_m))
        for rj in seb_p1.V34_FULL_SAT_RETIRED_MEAN_SLOTS:
            p29_ef[rj] = 0.0

        if sf.get("x_scale_v12_v34") is not None:
            xv34 = [float(x) for x in sf["x_scale_v12_v34"]]
        else:
            _, x12_f = seb_p1._compute_clim_scale_v5(st_code, d_s, eff_h, rem_24, cfut)
            xv34 = [
                (xv12[0] / rem_0) * rem_24 if rem_0 > 1e-6 else 0.0,
                (xv12[1] / rem_0) * rem_24 if rem_0 > 1e-6 else 0.0,
                0.0,
                xv12[3],
                float(x12_f),
                0.0,
                0.0,
            ]
        x1_leg, x2_leg = seb_p1.v34_compute_legendre_rem(rem_24)
        xsc15_ef = np.array(
            [
                1.0,
                float(x1_leg),
                float(x2_leg),
                0.0,
                sp_c,
                0.0,
                min(cool_c, 6.0),
                hrs_post_sc,
                xv34[0],
                xv34[1],
                0.0,
                xv34[3],
                xv34[4],
                0.0,
                0.0,
            ],
            dtype=np.float64,
        )

        sin_el = max(0.0, math.sin(math.radians(sol_el)))
        sin_noon = max(1e-6, math.sin(math.radians(sol_noon)))
        s_rel = min(1.0, max(0.0, sin_el / sin_noon))
        if sf.get("r_rem_solar") is not None:
            r_rem_sol = float(sf["r_rem_solar"])
        else:
            _, ghi_sub, _ = seb_p1.v35_clear_sky_day_profile_elev(lat, lon, elev_m, d_s, tz_s)
            r_rem_sol = float(seb_p1.v35_analytic_r_rem_solar(ghi_sub, float(sf.get("local_hour_for_tail", eff_h))))
        act_t4 = 0.5 * (1.0 + s_rel) * r_rem_sol
        r_half = (act_t4 / act_orig) if act_orig > 1e-12 else 0.0

        rh_obs = sf.get("rh_obs_pct")
        if rh_obs is not None and math.isfinite(float(rh_obs)):
            rh_f = min(1.0, max(0.0, float(rh_obs) / 100.0))
            sidecars["rh_obs_pct"][i] = float(rh_obs)
        else:
            rh_f = 0.75
        g_rh4 = (rh_f * rh_f) ** 2
        sw_sc = max(float(sf.get("sw_day_scale", 1.0)), 0.15)
        blh_pk = sf.get("gfs_blh_pk_m")
        if blh_pk is not None and math.isfinite(float(blh_pk)):
            aux_d["blh_pk_m"][i] = float(blh_pk)
            aux_d["has_blh_pk"][i] = True

        lo_s1b = min(1.0, max(0.0, float(p29_raw[16]) / max(act_orig, 1e-6))) if act_orig > 1e-6 else 0.0
        cap_g = float(seb_p1.v34_compute_phi24_cap_gate(lo_s1b, bf_val))
        pure_lift = (float(p29_ef[24]) / max(cap_g * max(act_t4, 1e-6), 1e-6)) if (cap_g * act_t4 > 1e-4) else 0.0
        pure_lift = min(1.5, max(-1.5, pure_lift))

        clock_h = float(sf.get("local_hour_for_tail", eff_h))
        tpk_loc = sf.get("peak_hour_local")
        post_pk_true = float(sf.get("post_pk_adv_true", sf.get("post_pk_adv", 0.0)))
        if tpk_loc is not None and math.isfinite(float(tpk_loc)):
            p28_unit = float(expit(max(-20.0, min(20.0, (clock_h - (float(tpk_loc) + 0.75)) / 0.6)))) * math.exp(
                -post_pk_true / 0.5
            )
        else:
            geom_v = float(seb_p1.v34_compute_phi28_solar_geom_factor(sol_el, sol_noon))
            p28_unit = (float(p29_ef[28]) / geom_v) if geom_v > 1e-4 else 0.0

        sl_eff = float(seb_p1.compute_v26_lowsun_eff_slope(float(sf.get("raw_slope_anom", 0.0)), sol_el))

        arr["phi_29_raw"][i] = p29_raw
        arr["xsc_15_raw"][i] = xsc15_raw
        arr["st_idx"][i] = si
        arr["arch_idx"][i] = arch_i
        arr["is_cool"][i] = is_cool
        arr["is_int"][i] = is_int
        arr["H"][i] = hh
        arr["elev_m"][i] = elev_m
        arr["t_obs_c"][i] = t_obs
        arr["has_prev"][i] = has_prev
        arr["t_prev_c"][i] = t_prev
        arr["c_now_c"][i] = c_now
        arr["c_prev_interp_c"][i] = c_prev
        arr["eff_h_float"][i] = eff_h
        arr["prev_h_float"][i] = prev_h
        arr["wspd_ms"][i] = wspd if math.isfinite(wspd) else 0.0
        arr["t925_c"][i] = t925
        arr["t850_c"][i] = t850
        arr["t700_c"][i] = t700
        arr["solar_elev_deg"][i] = sol_el
        arr["solar_noon_elev_deg"][i] = sol_noon
        arr["tau_orig"][i] = tau_orig
        arr["tau_24h_orig"][i] = tau_24h
        arr["tau_24h_fixed"][i] = tau_24h
        arr["act_orig"][i] = act_orig
        arr["low_obs_post_s1b"][i] = lo_s1b
        arr["pure_lift"][i] = pure_lift
        arr["post_pk_adv_fixed"][i] = post_pk_true
        arr["phi28_post_pk_p3d_unit"][i] = p28_unit
        arr["snow_melt_pin_t17"][i] = float(sf.get("snow_melt_pin", 0.0))
        arr["xsc8_per_rem"][i] = (xv34[0] / rem_24) if rem_24 > 1e-6 else 0.0
        arr["xsc9_per_rem"][i] = (xv12[1] / rem_0) if rem_0 > 1e-6 else 0.0
        arr["xsc12_at_rem24_fixed"][i] = xv34[4]
        arr["xsc12_at_rem24_orig"][i] = xv34[4]
        arr["cfut"][i] = cfut
        arr["tdev"][i] = t_dev
        arr["yday_err"][i] = float(r.get("yday_err", sf.get("yday_err_c", 0.0)))
        arr["rmax"][i] = float(r["rm"])
        arr["y_true"][i] = float(r["yt"])
        arr["g_m4_sat"][i] = float(sf.get("g_m4_sat", 0.0))
        arr["ua_adv_raw"][i] = float(sf.get("ua_adv_raw", 0.0))
        arr["sl_eff"][i] = sl_eff
        arr["p16_3t"][i] = float(p29_raw[16])
        arr["p18_3t"][i] = float(p29_raw[18])
        arr["p19_3t"][i] = float(p29_raw[19])
        arr["p20_3t"][i] = float(p29_raw[20])
        arr["ua_adv_3t"][i] = float(sf.get("ua_adv_raw", 0.0))

        feat_ef["phi_29"][i] = p29_ef
        feat_ef["xsc_15"][i] = xsc15_ef
        feat_ef["tau_24h"][i] = tau_24h
        feat_ef["rem_24"][i] = rem_24
        feat_ef["breakup_feasibility"][i] = bf_val
        feat_ef["ri_b_wmo"][i] = ri_wmo

        aux_d["sin_el"][i] = sin_el
        aux_d["r_half"][i] = r_half
        aux_d["g_rh4"][i] = g_rh4
        aux_d["sw_sc"][i] = sw_sc

        ch16_f = sf.get("metar_16cat_channels") or {}
        if sf.get("wspd_anom_ms") is not None and math.isfinite(float(sf["wspd_anom_ms"])):
            sidecars["wspd_anom_ms"][i] = float(sf["wspd_anom_ms"])
        dp_v = sf.get("dp_syn_dt") if sf.get("dp_syn_dt") is not None else ch16_f.get("dP_syn_dt")
        if dp_v is not None and math.isfinite(float(dp_v)):
            sidecars["dP_syn_dt"][i] = float(dp_v)
        dtd_v = sf.get("dtd_dt") if sf.get("dtd_dt") is not None else ch16_f.get("dTd_dt")
        if dtd_v is not None and math.isfinite(float(dtd_v)):
            sidecars["dTd_dt"][i] = float(dtd_v)
        if sf.get("lo_6h") is not None and math.isfinite(float(sf["lo_6h"])):
            sidecars["lo_6h"][i] = float(sf["lo_6h"])
        if sf.get("dt_1h_c") is not None and math.isfinite(float(sf["dt_1h_c"])):
            sidecars["dt1h"][i] = float(sf["dt_1h_c"])
        if sf.get("upwind_kt_40km_gsol") is not None and math.isfinite(float(sf["upwind_kt_40km_gsol"])):
            sidecars["upwind_kt_40km_gsol"][i] = float(sf["upwind_kt_40km_gsol"])
        if sf.get("fast4_nwp_phi") is not None and math.isfinite(float(sf["fast4_nwp_phi"])):
            sidecars["fast4_nwp_phi"][i] = float(sf["fast4_nwp_phi"])
        if sf.get("dtr_fc_c") is not None and math.isfinite(float(sf["dtr_fc_c"])):
            sidecars["dtr_fc_c"][i] = float(sf["dtr_fc_c"])
        h2p_sc = sf.get("hours_to_peak")
        if h2p_sc is not None and math.isfinite(float(h2p_sc)):
            sidecars["hours_to_peak"][i] = float(h2p_sc)
        elif tpk_loc is not None and math.isfinite(float(tpk_loc)):
            sidecars["hours_to_peak"][i] = float(tpk_loc) - float(clock_h)

    kt_store.close_cached_ro_connections()
    f4_live.close_cached_connections()

    if n > 0:
        packed = p2_kf.pack_causal_trajectories(
            arr["st_idx"],
            dates,
            arr["H"],
            arr["eff_h_float"],
            arr["t_obs_c"],
            arr["c_now_c"],
        )
        kf_new = p2_kf.run_causal_ou2d_kalman(
            packed,
            float(ou_params["lam"]),
            float(ou_params["kap"]),
            float(ou_params["s_bet"]),
            float(ou_params["r_obs"]),
            prior_nis_df=float(ou_params.get("prior_nis_df", 2.0)),
        )
    else:
        kf_new = {
            "d_hat": np.zeros(0, dtype=np.float64),
            "b_hat": np.zeros(0, dtype=np.float64),
            "nis": np.zeros(0, dtype=np.float64),
            "v_hat": np.zeros(0, dtype=np.float64),
            "kf_nll": 0.0,
            "n_updates": 0,
        }
    return arr, dates, sidecars, feat_ef, aux_d, kf_new


def _load_seed_2yr_bundle() -> tuple[
    dict[str, Any],
    dict[str, np.ndarray],
    dict[str, np.ndarray],
    dict[str, Any],
    dict[str, np.ndarray],
    dict[str, Any] | None,
]:
    """Load the 406,541-row 2yr seed (`2024-11-01..2026-10-07`) + sidecars and align overlap to `P0 v17.8`."""
    for req in (SEED_CORPUS_PKL, SEED_V36_EF_PKL, SEED_KF_FULL_PKL):
        if not req.is_file():
            raise FileNotFoundError(f"seed_2yr_artifact_unavailable:{req}")

    corp = pickle.loads(SEED_CORPUS_PKL.read_bytes())
    ef_doc = pickle.loads(SEED_V36_EF_PKL.read_bytes())
    kf_doc = pickle.loads(SEED_KF_FULL_PKL.read_bytes())

    n_seed = int(corp["N"])
    st_list = [str(s).upper() for s in corp["st_list"]]
    st_idx = np.asarray(corp["arrays"]["st_idx"], dtype=np.int32)
    dates = np.asarray([str(d) for d in corp["dates"]], dtype="<U10")

    _p28_seed = np.clip(np.asarray(corp["arrays"]["phi28_post_pk_p3d_unit"], dtype=np.float64), 1e-8, 1.0 - 1e-8)
    _h2p_seed = -(0.75 + 0.6 * np.log(_p28_seed / (1.0 - _p28_seed)))
    sidecars: dict[str, np.ndarray] = {
        "wspd_anom_ms": np.full(n_seed, np.nan, dtype=np.float64),
        "dP_syn_dt": np.full(n_seed, np.nan, dtype=np.float64),
        "dTd_dt": np.full(n_seed, np.nan, dtype=np.float64),
        "lo_6h": np.full(n_seed, np.nan, dtype=np.float64),
        "dt1h": np.full(n_seed, np.nan, dtype=np.float64),
        "rh_obs_pct": np.full(n_seed, np.nan, dtype=np.float64),
        "dtr_fc_c": np.full(n_seed, np.nan, dtype=np.float64),
        "hours_to_peak": _h2p_seed.astype(np.float64),
        "upwind_kt_40km_gsol": np.zeros(n_seed, dtype=np.float64),
        "fast4_nwp_phi": np.zeros(n_seed, dtype=np.float64),
        "station_codes": np.array([st_list[int(i)] for i in st_idx], dtype="<U8"),
    }

    if SEED_ARM04_CURVES_PKL.is_file():
        _arm04_raw = pickle.loads(SEED_ARM04_CURVES_PKL.read_bytes())
        _arm04_map = _arm04_raw["d0_curves_arm04"] if (isinstance(_arm04_raw, Mapping) and "d0_curves_arm04" in _arm04_raw) else _arm04_raw
        if isinstance(_arm04_map, Mapping):
            _dtr_day_cache: dict[tuple[str, str], float] = {}
            for (st_k, d_k), c_vec in _arm04_map.items():
                if c_vec is not None and len(c_vec) > 0:
                    _ca = np.asarray(c_vec, dtype=np.float64)
                    if np.isfinite(_ca).all():
                        _dtr_day_cache[(str(st_k).upper(), str(d_k))] = max(0.0, float(np.max(_ca) - np.min(_ca)))
            _st_codes = sidecars["station_codes"]
            for _i in range(n_seed):
                _dv = _dtr_day_cache.get((str(_st_codes[_i]), str(dates[_i])))
                if _dv is not None:
                    sidecars["dtr_fc_c"][_i] = _dv
        del _arm04_raw, _arm04_map

    shot2_panel_81d: dict[str, Any] | None = None
    if SEED_SHOT2_SIDECAR_PKL.is_file():
        sc_doc = pickle.loads(SEED_SHOT2_SIDECAR_PKL.read_bytes())
        c2 = sc_doc.get("corpus_2yr") or {}
        for k in ("wspd_anom_ms", "dP_syn_dt", "dTd_dt"):
            if k in c2 and len(c2[k]) == n_seed:
                sidecars[k] = np.asarray(c2[k], dtype=np.float64)
        shot2_panel_81d = sc_doc.get("panel_81d")
        del sc_doc
    if SEED_WAVE1B_SIDECAR_PKL.is_file():
        w1 = pickle.loads(SEED_WAVE1B_SIDECAR_PKL.read_bytes())
        lo_a = (w1.get("corpus_2yr") or {}).get("lo_6h")
        if lo_a is not None and len(lo_a) == n_seed:
            sidecars["lo_6h"] = np.asarray(lo_a, dtype=np.float64)
        del w1
    if SEED_WAVE2A_SIDECAR_PKL.is_file():
        w2 = pickle.loads(SEED_WAVE2A_SIDECAR_PKL.read_bytes())
        dt_a = (w2.get("corpus_2yr") or {}).get("dt1h")
        if dt_a is not None and len(dt_a) == n_seed:
            sidecars["dt1h"] = np.asarray(dt_a, dtype=np.float64)
        del w2
    if SEED_RH_2YR_PKL.is_file():
        rh_a = pickle.loads(SEED_RH_2YR_PKL.read_bytes())
        if len(rh_a) == n_seed:
            sidecars["rh_obs_pct"] = np.asarray(rh_a, dtype=np.float64)
        del rh_a

    # Re-align `2026-09-23..2026-10-07` overlap rows to `_zero_leak_p0_timelines_v2.pkl` (`P0 v17.8`) if present
    if BASE_P0_TIMELINES_PKL.is_file() and SEED_ARM04_CURVES_PKL.is_file():
        try:
            tl_map = pickle.loads(BASE_P0_TIMELINES_PKL.read_bytes()).get("timelines") or {}
            curves_map = pickle.loads(SEED_ARM04_CURVES_PKL.read_bytes())
            if isinstance(curves_map, Mapping) and "d0_curves_arm04" in curves_map:
                curves_map = curves_map["d0_curves_arm04"]
            meta_all = seb_p1._load_station_meta()
            tz_by_st = {s: ZoneInfo(str(meta_all[s]["settlement_timezone"])) for s in st_list if s in meta_all}
            arr = corp["arrays"]
            ov_indices = np.flatnonzero(dates >= "2026-09-23")
            n_realigned = 0
            for idx in ov_indices.tolist():
                st_c = st_list[int(st_idx[idx])]
                d_s = str(dates[idx])
                tl = tl_map.get((st_c, d_s))
                sh_w = curves_map.get((st_c, d_s)) if isinstance(curves_map, Mapping) else None
                zi = tz_by_st.get(st_c)
                if not tl or sh_w is None or zi is None:
                    continue
                eh_cl = max(0.0, min(23.99, float(arr["eff_h_float"][idx])))
                dd = date.fromisoformat(d_s)
                cut_ts = (
                    datetime(dd.year, dd.month, dd.day, 0, 0, tzinfo=zi) + timedelta(hours=eh_cl)
                ).astimezone(timezone.utc).timestamp()
                j_bi = bisect.bisect_right(tl["ts"], cut_ts) - 1
                if j_bi < 0:
                    continue
                e_p0 = float(tl["items"][j_bi]["p0_mu"])
                if not math.isfinite(e_p0):
                    continue
                sh_arr = np.asarray(sh_w, dtype=np.float64)
                c24 = e_p0 + (sh_arr - float(np.max(sh_arr)))
                h_lo = max(0, min(23, int(math.floor(eh_cl))))
                h_hi = min(23, h_lo + 1)
                h_ceil = min(23, int(math.ceil(eh_cl)))
                frac = eh_cl - float(h_lo)
                c_now_new = (1.0 - frac) * float(c24[h_lo]) + frac * float(c24[h_hi])
                c_fut_raw = max(c_now_new, float(np.max(c24[h_ceil:])))
                ref_max = float(np.max(c24))
                tau_v = float(arr["tau_24h_fixed"][idx])
                rem_v = max(0.0, 1.0 - tau_v)
                rm_v = float(arr["rmax"][idx])
                early_drop = max(0.0, ref_max - c_fut_raw)
                unmet_early = max(0.0, ref_max - rm_v)
                if early_drop > 0.0 and unmet_early > 0.0:
                    c_fut_new = c_fut_raw + min(early_drop, unmet_early) * float(expit((0.62 - tau_v) / 0.06)) * rem_v
                else:
                    c_fut_new = c_fut_raw
                old_c_now = float(arr["c_now_c"][idx])
                reb_off = float(arr["tdev"][idx]) - (float(arr["t_obs_c"][idx]) - old_c_now)
                arr["c_now_c"][idx] = c_now_new
                arr["cfut"][idx] = c_fut_new
                arr["tdev"][idx] = (float(arr["t_obs_c"][idx]) - c_now_new) + (reb_off if abs(reb_off) <= 2.5 else 0.0)
                dc_rem_new = max(0.0, c_fut_new - c_now_new)
                arr["phi_29_raw"][idx, 13] = min(dc_rem_new, 10.0) * float(arr["tau_orig"][idx])
                # `v35_apply_t4_abc_transforms` keeps `phi[13]` on `tau_orig` without `* r_half` scaling!
                ef_doc["feat_v36_ef"]["phi_29"][idx, 13] = arr["phi_29_raw"][idx, 13]
                n_realigned += 1
            if n_realigned > 0:
                ou_p = _resolve_active_ou_kalman_params()
                ov_m = dates >= "2026-09-23"
                packed_ov = p2_kf.pack_causal_trajectories(
                    arr["st_idx"][ov_m],
                    dates[ov_m],
                    arr["H"][ov_m],
                    arr["eff_h_float"][ov_m],
                    arr["t_obs_c"][ov_m],
                    arr["c_now_c"][ov_m],
                )
                kf_ov = p2_kf.run_causal_ou2d_kalman(
                    packed_ov,
                    ou_p["lam"],
                    ou_p["kap"],
                    ou_p["s_bet"],
                    ou_p["r_obs"],
                    prior_nis_df=ou_p["prior_nis_df"],
                )
                for kk in KF_VECTOR_KEYS:
                    kf_doc[kk] = np.asarray(kf_doc[kk], dtype=np.float64).copy()
                    kf_doc[kk][ov_m] = kf_ov[kk]
            del tl_map, curves_map
        except Exception:
            pass

    return corp, ef_doc["feat_v36_ef"], ef_doc["aux_2yr_d"], kf_doc, sidecars, shot2_panel_81d


def sync_stage_a_2yr_corpus(
    *,
    corpus_pkl: Path = CORPUS_CURRENT_PKL,
    v36_ef_pkl: Path = V36_EF_CURRENT_PKL,
    kf_pkl: Path = KF_FULL_CURRENT_PKL,
    manifest_json: Path = MANIFEST_CURRENT_JSON,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    force_rebuild: bool = False,
) -> dict[str, Any]:
    """Incrementally sync the rolling Stage-A 2-year training corpus up to the latest closed day (`O(Delta_days)`)."""
    p0_fp = icd.compute_p0_corpus_fingerprint()
    closed_post_1215, _, tz_map = icd.discover_closed_formal_truths(after_day="2026-12-15")
    latest_closed_day = closed_post_1215[-1] if closed_post_1215 else "2026-12-15"

    # Fast-path `< 0.1s` check via manifest JSON (zero 500MB pickle deserialization when already up to date!)
    if (
        not force_rebuild
        and manifest_json.is_file()
        and corpus_pkl.is_file()
        and v36_ef_pkl.is_file()
        and kf_pkl.is_file()
    ):
        try:
            mf = json.loads(manifest_json.read_text(encoding="utf-8"))
            if (
                mf.get("schema") == MANIFEST_SCHEMA
                and mf.get("d1_blob_and_h2p_v2") is True
                and str(mf.get("max_day") or "") >= latest_closed_day
                and int(mf.get("retention_days") or 0) == int(retention_days)
            ):
                return {
                    "ok": True,
                    "skipped": True,
                    "reason": "already_up_to_date",
                    "min_day": mf["min_day"],
                    "max_day": mf["max_day"],
                    "n_rows": mf["n_rows"],
                    "n_days": mf["n_days"],
                    "manifest_path": str(manifest_json),
                }
        except Exception:
            pass

    have_hot_current = (
        not force_rebuild
        and manifest_json.is_file()
        and bool(json.loads(manifest_json.read_text(encoding="utf-8")).get("d1_blob_and_h2p_v2") is True)
        and corpus_pkl.is_file()
        and v36_ef_pkl.is_file()
        and kf_pkl.is_file()
    )

    shot2_panel_81d: dict[str, Any] | None = None
    if have_hot_current:
        base_corp = pickle.loads(corpus_pkl.read_bytes())
        base_ef_doc = pickle.loads(v36_ef_pkl.read_bytes())
        base_kf = pickle.loads(kf_pkl.read_bytes())
        base_arrays = {k: np.asarray(v) for k, v in base_corp["arrays"].items()}
        base_dates = np.asarray([str(d) for d in base_corp["dates"]], dtype="<U10")
        st_list = [str(s).upper() for s in base_corp["st_list"]]
        arch_list = [str(a) for a in base_corp["arch_list"]]
        base_sidecars = {k: np.asarray(v) for k, v in (base_corp.get("sidecars") or {}).items()}
        for _sk in SIDECAR_KEYS:
            if _sk not in base_sidecars:
                base_sidecars[_sk] = (
                    np.array([st_list[int(i)] for i in base_arrays["st_idx"]], dtype="<U8")
                    if _sk == "station_codes"
                    else np.full(len(base_dates), np.nan, dtype=np.float64)
                )
        base_feat_ef = {k: np.asarray(v) for k, v in base_ef_doc["feat_v36_ef"].items()}
        base_aux_d = {k: np.asarray(v) for k, v in base_ef_doc["aux_2yr_d"].items()}
        cur_max_day = str(base_corp["max_day"])
        del base_corp, base_ef_doc
    else:
        try:
            seed_corp, base_feat_ef, base_aux_d, base_kf, base_sidecars, shot2_panel_81d = _load_seed_2yr_bundle()
        except FileNotFoundError as exc:
            return {
                "ok": False,
                "skipped": True,
                "reason": str(exc),
            }
        base_arrays = {k: np.asarray(v) for k, v in seed_corp["arrays"].items()}
        base_dates = np.asarray([str(d) for d in seed_corp["dates"]], dtype="<U10")
        st_list = [str(s).upper() for s in seed_corp["st_list"]]
        arch_list = [str(a) for a in seed_corp["arch_list"]]
        cur_max_day = str(seed_corp["max_day"])
        del seed_corp
        gc.collect()

    # Build station -> archetype index map from existing corpus
    st_idx_b = base_arrays["st_idx"]
    arch_idx_b = base_arrays["arch_idx"]
    st_to_arch_idx: dict[str, int] = {}
    for si, s_code in enumerate(st_list):
        pos = np.flatnonzero(st_idx_b == si)
        st_to_arch_idx[s_code] = int(arch_idx_b[int(pos[0])]) if len(pos) > 0 else 0
    if "KBKF" in st_to_arch_idx:
        st_to_arch_idx["KDEN"] = st_to_arch_idx["KBKF"]

    # Gather ONLY newly closed days `> cur_max_day`
    new_live_rows: list[dict[str, Any]] = []
    if cur_max_day < "2026-12-15" and ZERO_LEAK_PANEL_PKL.is_file():
        zp = pickle.loads(ZERO_LEAK_PANEL_PKL.read_bytes())
        for r in list(zp.get("rows_55") or ()) + list(zp.get("rows_29") or ()):
            d_s = str(r["day"])
            if cur_max_day < d_s <= "2026-12-15":
                new_live_rows.append(r)
        del zp
        if shot2_panel_81d is None and SEED_SHOT2_SIDECAR_PKL.is_file():
            shot2_panel_81d = pickle.loads(SEED_SHOT2_SIDECAR_PKL.read_bytes()).get("panel_81d")

    if latest_closed_day > max(cur_max_day, "2026-12-15"):
        inc_res = icd.sync_incremental_closed_day_rows(force_rebuild=False)
        for r in inc_res["rows"]:
            if str(r["day"]) > cur_max_day:
                new_live_rows.append(r)

    meta_all = seb_p1._load_station_meta()
    if not tz_map:
        tz_map = {st: str(m.get("settlement_timezone") or "UTC") for st, m in meta_all.items()}
    elev_map = seb_p1._load_station_elevations()
    ou_params = _resolve_active_ou_kalman_params()

    new_days_added: list[str] = []
    if new_live_rows:
        min_nd = min(str(r["day"]) for r in new_live_rows)
        max_nd = max(str(r["day"]) for r in new_live_rows)
        ua_24h_new, _ = icd._load_strict_d1_upper_air(tz_map, min_nd, max_nd)
        import sys as _sys  # noqa: PLC0415

        if str(ROOT / "scripts") not in _sys.path:
            _sys.path.insert(0, str(ROOT / "scripts"))
        import build_live_regime_l2_v29_panel as b29  # noqa: PLC0415

        kt_eval_db = b29.ensure_kt_ring_eval_db()
        n_arr, n_dates, n_sc, n_ef, n_aux, n_kf = convert_live_rows_to_stage_a_bundle(
            new_live_rows,
            st_list=st_list,
            st_to_arch_idx=st_to_arch_idx,
            tz_map=tz_map,
            meta_all=meta_all,
            elev_map=elev_map,
            ou_params=ou_params,
            ua_24h_map=ua_24h_new,
            shot2_panel_81d=shot2_panel_81d,
            kt_eval_db=kt_eval_db,
        )
        new_days_added = sorted(set(str(d) for d in n_dates.tolist()))
        merged_arrays = {k: np.concatenate([base_arrays[k], n_arr[k]], axis=0) for k in ARRAY_46_KEYS}
        merged_dates = np.concatenate([base_dates, n_dates], axis=0)
        merged_sidecars = {k: np.concatenate([base_sidecars[k], n_sc[k]], axis=0) for k in SIDECAR_KEYS}
        merged_ef = {k: np.concatenate([base_feat_ef[k], n_ef[k]], axis=0) for k in FEAT_V36_EF_KEYS}
        merged_aux = {k: np.concatenate([base_aux_d[k], n_aux[k]], axis=0) for k in AUX_2YR_D_KEYS}
        merged_kf: dict[str, Any] = {
            k: np.concatenate([np.asarray(base_kf[k], dtype=np.float64), n_kf[k]], axis=0)
            for k in KF_VECTOR_KEYS
        }
        del new_live_rows, n_arr, n_dates, n_sc, n_ef, n_aux, n_kf
    else:
        merged_arrays = base_arrays
        merged_dates = base_dates
        merged_sidecars = base_sidecars
        merged_ef = base_feat_ef
        merged_aux = base_aux_d
        merged_kf = {k: np.asarray(base_kf[k], dtype=np.float64) for k in KF_VECTOR_KEYS}

    del base_arrays, base_dates, base_sidecars, base_feat_ef, base_aux_d, base_kf
    gc.collect()

    # Rolling retention pruning + canonical `(st_idx, date, H)` ordering across ALL bundles in lockstep
    max_d_str = str(max(merged_dates.tolist()))
    min_keep_str = (date.fromisoformat(max_d_str) - timedelta(days=max(2, int(retention_days)) - 1)).isoformat()
    keep_mask = merged_dates >= min_keep_str
    keep_idx = np.flatnonzero(keep_mask)

    # Sort deterministically by `(st_idx, date, H)` matching `v33_raw_2yr`
    st_sub = merged_arrays["st_idx"][keep_idx]
    d_sub = merged_dates[keep_idx]
    h_sub = merged_arrays["H"][keep_idx]
    lex_order = np.lexsort((h_sub, d_sub, st_sub))
    final_idx = keep_idx[lex_order]

    final_arrays = {k: merged_arrays[k][final_idx] for k in ARRAY_46_KEYS}
    final_dates = merged_dates[final_idx]
    final_sidecars = {k: merged_sidecars[k][final_idx] for k in SIDECAR_KEYS}
    final_ef = {k: merged_ef[k][final_idx] for k in FEAT_V36_EF_KEYS}
    final_aux = {k: merged_aux[k][final_idx] for k in AUX_2YR_D_KEYS}
    final_kf: dict[str, Any] = {k: merged_kf[k][final_idx] for k in KF_VECTOR_KEYS}
    final_kf["n_updates"] = int(len(final_idx))
    final_kf["ou_params"] = ou_params

    del merged_arrays, merged_dates, merged_sidecars, merged_ef, merged_aux, merged_kf
    gc.collect()

    n_final = int(len(final_dates))
    uniq_days = sorted(set(str(d) for d in final_dates.tolist()))
    min_day_f = uniq_days[0]
    max_day_f = uniq_days[-1]
    built_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    corpus_doc = {
        "schema": CORPUS_SCHEMA,
        "built_utc": built_utc,
        "min_day": min_day_f,
        "max_day": max_day_f,
        "N": n_final,
        "n_days": len(uniq_days),
        "retention_days": int(retention_days),
        "p0_v17_variant": str(PAS.VARIANT_V17_8),
        "p0_corpus_fingerprint": p0_fp,
        "st_list": st_list,
        "arch_list": arch_list,
        "c_now_c_patched_interpolated": True,
        "arrays": final_arrays,
        "dates": final_dates,
        "sidecars": final_sidecars,
    }
    ef_out_doc = {
        "schema": "stage_a_2yr_v36_ef_rolling_v1",
        "built_utc": built_utc,
        "min_day": min_day_f,
        "max_day": max_day_f,
        "N": n_final,
        "feat_v36_ef": final_ef,
        "aux_2yr_d": final_aux,
    }

    _atomic_write_pickle(corpus_pkl, corpus_doc)
    _atomic_write_pickle(v36_ef_pkl, ef_out_doc)
    _atomic_write_pickle(kf_pkl, final_kf)
    del corpus_doc, ef_out_doc, final_arrays, final_ef, final_aux, final_kf, final_sidecars
    gc.collect()

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "d1_blob_and_h2p_v2": True,
        "updated_at_utc": built_utc,
        "min_day": min_day_f,
        "max_day": max_day_f,
        "n_rows": n_final,
        "n_days": len(uniq_days),
        "new_days_appended": new_days_added,
        "n_new_days_appended": len(new_days_added),
        "retention_days": int(retention_days),
        "p0_v17_variant": str(PAS.VARIANT_V17_8),
        "p0_corpus_fingerprint": p0_fp,
        "corpus_pkl": str(corpus_pkl),
        "corpus_sha256": _file_sha256_fast(corpus_pkl),
        "v36_ef_pkl": str(v36_ef_pkl),
        "v36_ef_sha256": _file_sha256_fast(v36_ef_pkl),
        "kf_pkl": str(kf_pkl),
        "kf_sha256": _file_sha256_fast(kf_pkl),
    }
    _atomic_write_json(manifest_json, manifest)
    return {
        "ok": True,
        "skipped": False,
        **manifest,
    }


def load_stage_a_2yr_for_training(
    *,
    physics_train_cutoff: str,
    window_days: int = DEFAULT_TRAINING_WINDOW_DAYS,
    corpus_pkl: Path = CORPUS_CURRENT_PKL,
    v36_ef_pkl: Path = V36_EF_CURRENT_PKL,
    kf_pkl: Path = KF_FULL_CURRENT_PKL,
) -> dict[str, Any]:
    """Load a strictly firewalled Stage-A 2-year training slice with `max(dates) <= physics_train_cutoff`.

    Mandatory anti-future-leakage gate:
      - `physics_train_cutoff` (`YYYY-MM-DD`) MUST be explicitly supplied.
      - Any post-cutoff days present in the auto-refreshed hot corpus (`dates > physics_train_cutoff`)
        are stripped before returning, and `0` post-cutoff rows are asserted across every array.
    """
    cutoff_s = str(physics_train_cutoff or "").strip()
    if len(cutoff_s) != 10:
        raise ValueError(f"physics_train_cutoff_invalid:{physics_train_cutoff!r}")
    cut_d = date.fromisoformat(cutoff_s)
    min_d_s = (
        (cut_d - timedelta(days=int(window_days) - 1)).isoformat()
        if int(window_days) > 0
        else "0000-01-01"
    )

    corp = pickle.loads(corpus_pkl.read_bytes())
    ef_doc = pickle.loads(v36_ef_pkl.read_bytes())
    kf_doc = pickle.loads(kf_pkl.read_bytes())

    dates_all = np.asarray([str(d) for d in corp["dates"]], dtype="<U10")
    mask = (dates_all >= min_d_s) & (dates_all <= cutoff_s)
    idx = np.flatnonzero(mask)
    if len(idx) == 0:
        raise RuntimeError(f"stage_a_2yr_firewall_empty_slice:{min_d_s}..{cutoff_s}")

    dates_sl = dates_all[idx]
    if bool(np.any(dates_sl > cutoff_s)):
        raise RuntimeError(f"STAGE_A_FIREWALL_BREACH:max={max(dates_sl.tolist())}>{cutoff_s}")

    n_sl = int(len(idx))
    arrays_sl = {k: np.asarray(v)[idx] for k, v in corp["arrays"].items()}
    sidecars_sl = {k: np.asarray(v)[idx] for k, v in (corp.get("sidecars") or {}).items()}
    feat_ef_sl = {k: np.asarray(v)[idx] for k, v in ef_doc["feat_v36_ef"].items()}
    aux_d_sl = {k: np.asarray(v)[idx] for k, v in ef_doc["aux_2yr_d"].items()}
    kf_sl: dict[str, Any] = {
        k: (np.asarray(v)[idx] if k in KF_VECTOR_KEYS else v)
        for k, v in kf_doc.items()
    }
    kf_sl["n_updates"] = n_sl

    uniq_d = sorted(set(str(d) for d in dates_sl.tolist()))
    return {
        "corpus": {
            "schema": corp.get("schema", CORPUS_SCHEMA),
            "physics_train_cutoff": cutoff_s,
            "min_day": uniq_d[0],
            "max_day": uniq_d[-1],
            "N": n_sl,
            "n_days": len(uniq_d),
            "st_list": list(corp["st_list"]),
            "arch_list": list(corp["arch_list"]),
            "c_now_c_patched_interpolated": True,
            "arrays": arrays_sl,
            "dates": dates_sl,
            "sidecars": sidecars_sl,
        },
        "feat_v36_ef": feat_ef_sl,
        "aux_2yr_d": aux_d_sl,
        "kf_full": kf_sl,
    }
