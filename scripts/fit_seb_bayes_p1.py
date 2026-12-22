#!/usr/bin/env python3
"""Offline strictly-causal fitter & artifact sealer for SEB-Bayes P1 (v11 T8 / legacy v9).

Single-Writer Law compliant:
  - Opens SSOT strictly read-only (0 seconds SSOT write lock).
  - v11 T8 production sealer (``--seal-v11-from-locked``):
    Seals FROZEN Stage-A ``A2_TWO_STATE_MIXTURE`` (45-dim physics = 4 rho/intercept +
    27 mean-flux [v3 24 + 3 orthogonal 16-cat METAR channels] + 13 scale + 1 nu_raw,
    plus 4-dim global ``mixture_params``, fitted strictly ``< 2026-09-23`` with ZERO
    station privileges) + Stage-B ``S3_COND_M1_PRESERVE_P0_11`` (3-dim ``s_cal_oof_3`` +
    11 global scalar ``pooling_s3_global``, ZERO meteorological features, ZERO climate or
    station overrides, fitted strictly OOF ``2026-09-23..2026-11-16``) into
    ``config/artifacts/p0_seb_bayes_v11.json`` and validates fail-closed.
  - Legacy v9 refit path retains uniform Hierarchical Empirical Bayes shrinkage
    (Fleet -> 7 All-Year Terrain Archetypes -> Station x True-Hemisphere Season)
    with ZERO station-specific privilege overrides.
"""
from __future__ import annotations

import os
for _ek in ("OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_ek, "1")

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import gc
import json
import math
import multiprocessing as mp
from pathlib import Path
import pickle
import sqlite3
import sys
import tempfile
import time
import types as _types
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import numpy as np
from scipy.interpolate import PchipInterpolator
from scipy.optimize import minimize
from scipy.special import expit, stdtr

ROOT = Path(__file__).resolve().parents[1]
_FALLBACK_RESEARCH_ROOT = Path("/Volumes/weather_data/weather")
_DATA_ROOT = (
    ROOT
    if (ROOT / "docs" / "research" / "seb_bayes_p1_20261205" / "seb_panel_cache_v3.pkl").exists()
    else (_FALLBACK_RESEARCH_ROOT if _FALLBACK_RESEARCH_ROOT.exists() else ROOT)
)
RESEARCH_DIR = _DATA_ROOT / "docs" / "research" / "seb_bayes_p1_20261205"
M3_DIR = _DATA_ROOT / "docs" / "research" / "tmax_physics_m3_eval_20261021"
EVAL24_DIR = _DATA_ROOT / "docs" / "research" / "point_calibration_eval_20261124"
EVAL29_DIR = _DATA_ROOT / "docs" / "research" / "p0_mos_bayes_v9_eval_20261129"
for p in reversed((ROOT, _DATA_ROOT, RESEARCH_DIR, M3_DIR, EVAL24_DIR, EVAL29_DIR)):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bayes_basket_target import p0_ngr  # noqa: E402
from bayes_basket_target import seb_bayes_p1 as seb_p1  # noqa: E402
from bayes_basket_target.contracts import content_sha256  # noqa: E402
from bayes_basket_target.metar_trajectory import hard_bound_excluded_buckets  # noqa: E402
from bayes_basket_target.mos_increment_likelihood import finite_geometry  # noqa: E402
from bayes_basket_target.mos_native_shape import SHAPE_SYSTEM_IDS_V2  # noqa: E402
from bayes_basket_target.physical_increment_evidence import sealed as _seal_mos_config  # noqa: E402
from bayes_basket_target.regional_point_lane import SYSTEM_IDS  # noqa: E402
from docs.research.point_calibration_eval_20261124.exp_c1_bayes_p1_p2 import CHECK_HOURS, _temp_series  # noqa: E402

if "scripts.fit_mos_bayes_v7_likelihood" not in sys.modules:
    _m_v7 = _types.ModuleType("scripts.fit_mos_bayes_v7_likelihood")
    _m_v7._cool_season = seb_p1.is_cool_season  # type: ignore[attr-defined]
    sys.modules["scripts.fit_mos_bayes_v7_likelihood"] = _m_v7

import fit_eval_seb_bayes_p1 as base  # noqa: E402
import eval_seb_bayes_p1_v4 as v5_mod  # noqa: E402
import eval_seb_bayes_v2_upper_air as v2_mod  # noqa: E402
import eval_seb_bayes_v3 as v3_mod  # noqa: E402
import eval_seb_bayes_v5_clim10yr as v5_clim  # noqa: E402
import eval_seb_bayes_v6 as v6_eval  # noqa: E402
from seb_bayes_core import (  # noqa: E402
    censored_student_t_expectation,
    student_t_logcdf,
    student_t_logpdf,
    student_t_pdf,
)

DEFAULT_OUT = ROOT / "config" / "artifacts" / "p0_seb_bayes_v9.json"
DEFAULT_OUT_V11 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v11.json"
DEFAULT_OUT_V12 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v12.json"
DEFAULT_LOCKED_STAGE_A_PKL = Path(
    "/Users/xiong/.gemini/antigravity/brain/f45ee8c7-b752-469b-9f96-f3c48effdc27"
    "/scratch/seb6_worker_cache/T7_LOCKED_STAGE_A_MIX.pkl"
)
DEFAULT_LOCKED_STAGE_B_PKL = Path(
    "/Users/xiong/.gemini/antigravity/brain/f45ee8c7-b752-469b-9f96-f3c48effdc27"
    "/scratch/seb6_worker_cache/FULL_T8_LOCKED.pkl"
)
DEFAULT_TRADING_CFG = ROOT / "config" / "trading" / "seb_bayes_p1_v1.json"
DEFAULT_MOS_PROD_CFG = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
ATLAS_PATH = ROOT / "config" / "stations" / "station_climate_terrain_atlas_v1.json"
CLIM_8YR_PATH = ROOT / "config" / "stations" / "station_8yr_hourly_clim_v1.json"
HIST_NATIVE_DET_DB = _DATA_ROOT / "data" / "tmax_physics" / "native_det_historical.db"
HOT_REGIONAL_RUNS_DB = Path("/Users/xiong/weather_hot/regional_point_runs.sqlite")
STAGE_A_2YR_HOMOG_CACHE = Path("/Users/xiong/weather_hot/cache/stage_a_2yr_homog_spread_anchor_v1.pkl")
PRE_OVERLAP_CUTOFF = "2026-09-23"
_D0_SHAPE_PRODUCTS: tuple[str, ...] = (
    "IFS_HRES", "GFS", "GDPS", "ICON_GLOBAL", "UKMO_GLOBAL",
    "HRRR", "NBM", "ICON_EU", "MSM",
)
_D0_PROD_OF_SYS: dict[str, str] = {SYSTEM_IDS[p]: p for p in _D0_SHAPE_PRODUCTS if p in SYSTEM_IDS}
US_F_STATIONS = v6_eval.US_F_STATIONS
_FIT_G: dict[str, Any] = {}


def _atomic_write_json(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = (json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _parse_utc_ts(stamp: str) -> float:
    return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


def _interp_local_24h_curve(hourly_json: str, *, event_date: str, zone: ZoneInfo) -> np.ndarray | None:
    try:
        raw = json.loads(hourly_json)
    except Exception:
        return None
    if not isinstance(raw, dict) or len(raw) < 5:
        return None
    d = date.fromisoformat(event_date)
    t0_s = datetime(d.year, d.month, d.day, 0, 0, tzinfo=zone).astimezone(timezone.utc).timestamp()
    pts: list[tuple[float, float]] = []
    for k, v in raw.items():
        if v is None:
            continue
        try:
            h_rel = (_parse_utc_ts(k) - t0_s) / 3600.0
            val = float(v)
        except Exception:
            continue
        if -6.0 <= h_rel <= 30.0 and math.isfinite(val):
            pts.append((h_rel, val))
    if len(pts) < 5:
        return None
    pts.sort(key=lambda x: x[0])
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
    xa = np.asarray(xs, dtype=float)
    ya = np.asarray(ys, dtype=float)
    interp = PchipInterpolator(xa, ya, extrapolate=False)
    out = np.asarray(interp(np.clip(np.arange(24, dtype=float), xa[0], xa[-1])), dtype=float)
    return out if np.all(np.isfinite(out)) else None


def _build_dual_window_causal_peak(
    m3_rows: Sequence[Mapping[str, Any]],
    d0_prod_peaks: Mapping[tuple[str, str], Mapping[str, float]],
) -> dict[tuple[str, str], float]:
    """Strictly causal 45d-long + 6.5d-short dual-window skill-weighted native peak F_nat(st, d)
    (isomorphic to p0_ngr_v11 Layer 1+2 without future leakage; predicts strictly before observing today's Tmax).
    """
    by_day: dict[str, list[tuple[str, float, Mapping[str, float]]]] = defaultdict(list)
    for r in m3_rows:
        k = (str(r["station"]), str(r["date"]))
        peaks = d0_prod_peaks.get(k)
        if peaks:
            by_day[str(r["date"])].append((str(r["station"]), float(r["tmax"]), peaks))
    dates = sorted(by_day)
    ord_map = {d: date.fromisoformat(d).toordinal() for d in dates}

    fl_l_num: dict[str, float] = defaultdict(float)
    fl_l_den: dict[str, float] = defaultdict(float)
    st_l_num: dict[tuple[str, str], float] = defaultdict(float)
    st_l_den: dict[tuple[str, str], float] = defaultdict(float)
    st_s_num: dict[tuple[str, str], float] = defaultdict(float)
    st_s_den: dict[tuple[str, str], float] = defaultdict(float)
    fl_ae_num: dict[str, float] = defaultdict(float)
    fl_ae_den: dict[str, float] = defaultdict(float)
    st_ae_num: dict[tuple[str, str], float] = defaultdict(float)
    st_ae_den: dict[tuple[str, str], float] = defaultdict(float)

    f_nat_out: dict[tuple[str, str], float] = {}
    prev_ord: int | None = None
    for d in dates:
        cur_ord = ord_map[d]
        if prev_ord is not None and cur_ord > prev_ord:
            dt = float(cur_ord - prev_ord)
            dl = math.exp(-dt / 45.0)
            ds = math.exp(-dt / 6.5)
            dm = math.exp(-dt / 30.0)
            for k_f in list(fl_l_num):
                fl_l_num[k_f] *= dl
                fl_l_den[k_f] *= dl
                fl_ae_num[k_f] *= dm
                fl_ae_den[k_f] *= dm
            for k_s in list(st_l_num):
                st_l_num[k_s] *= dl
                st_l_den[k_s] *= dl
                st_s_num[k_s] *= ds
                st_s_den[k_s] *= ds
                st_ae_num[k_s] *= dm
                st_ae_den[k_s] *= dm
        prev_ord = cur_ord

        for st, _tmax, peaks in by_day[d]:
            debiased: list[float] = []
            weights: list[float] = []
            for p, v in peaks.items():
                fb = fl_l_num[p] / fl_l_den[p] if fl_l_den[p] > 1e-6 else 0.0
                nl = st_l_den[(st, p)]
                sb_l = st_l_num[(st, p)] / nl if nl > 1e-6 else fb
                b_long = (nl * sb_l + 8.0 * fb) / (nl + 8.0)
                ns = st_s_den[(st, p)]
                b_short = (st_s_num[(st, p)] / (ns + 14.0)) if ns >= 2.0 else 0.0
                x_p = float(v) + b_long + b_short

                f_mae = fl_ae_num[p] / fl_ae_den[p] if fl_ae_den[p] > 1e-6 else 1.15
                nm = st_ae_den[(st, p)]
                s_mae = st_ae_num[(st, p)] / nm if nm > 1e-6 else f_mae
                mae_shrunk = max(0.30, (nm * s_mae + 5.0 * f_mae) / (nm + 5.0))
                debiased.append(x_p)
                weights.append(1.0 / (mae_shrunk * mae_shrunk))
            if debiased:
                wa = np.asarray(weights, dtype=float)
                wa /= wa.sum()
                f_nat_out[(st, d)] = float(np.dot(wa, np.asarray(debiased, dtype=float)))

        for st, tmax, peaks in by_day[d]:
            for p, v in peaks.items():
                fb = fl_l_num[p] / fl_l_den[p] if fl_l_den[p] > 1e-6 else 0.0
                nl = st_l_den[(st, p)]
                sb_l = st_l_num[(st, p)] / nl if nl > 1e-6 else fb
                b_long = (nl * sb_l + 8.0 * fb) / (nl + 8.0)
                ns = st_s_den[(st, p)]
                b_short = (st_s_num[(st, p)] / (ns + 14.0)) if ns >= 2.0 else 0.0

                raw_err = tmax - float(v)
                res_after_long = raw_err - b_long
                res_full = abs(tmax - (float(v) + b_long + b_short))

                fl_l_num[p] += raw_err
                fl_l_den[p] += 1.0
                st_l_num[(st, p)] += raw_err
                st_l_den[(st, p)] += 1.0
                st_s_num[(st, p)] += res_after_long
                st_s_den[(st, p)] += 1.0
                fl_ae_num[p] += res_full
                fl_ae_den[p] += 1.0
                st_ae_num[(st, p)] += res_full
                st_ae_den[(st, p)] += 1.0

    return f_nat_out


def _build_eb_denoised_2yr_spread(
    sp24_by_sd: Mapping[tuple[str, str], np.ndarray],
    *,
    cutoff_date: str = PRE_OVERLAP_CUTOFF,
) -> dict[tuple[str, str], np.ndarray]:
    """Conjugate Empirical Bayes errors-in-variables denoising of M=2 (< cutoff_date) hourly shape_spread.

    Uses strictly < cutoff_date station-hour prior variance (nu_0=1.5 + 3h local kernel [0.25, 0.50, 0.25]),
    eliminating the M=2 Half-Normal c_4(2)=sqrt(2/pi)=0.798 downward bias and chi^2_1 zero-crossing noise
    while matching >= cutoff_date M=9 native M1 spread distribution with zero future leakage.
    """
    sum_v: dict[str, np.ndarray] = defaultdict(lambda: np.zeros(24, dtype=float))
    cnt_v: dict[str, int] = defaultdict(int)
    v_smooth_map: dict[tuple[str, str], np.ndarray] = {}
    for (st, d_s), sp_arr in sp24_by_sd.items():
        if d_s >= cutoff_date:
            continue
        v_raw = (np.asarray(sp_arr, dtype=float) ** 2) / 0.87
        v_pad = np.pad(v_raw, (1, 1), mode="edge")
        v_sm = 0.25 * v_pad[:-2] + 0.50 * v_pad[1:-1] + 0.25 * v_pad[2:]
        v_smooth_map[(st, d_s)] = v_sm
        sum_v[st] += v_raw
        cnt_v[st] += 1

    v_prior_st = {st: sum_v[st] / max(cnt_v[st], 1) for st in sum_v}
    nu0 = 1.5
    nu_eff = 2.0
    out: dict[tuple[str, str], np.ndarray] = {}
    for (st, d_s), v_sm in v_smooth_map.items():
        vp = v_prior_st[st]
        v_post = (nu0 * vp + nu_eff * v_sm) / (nu0 + nu_eff)
        out[(st, d_s)] = np.clip(np.sqrt(0.87 * np.maximum(v_post, 0.0)), 0.0, 2.5)
    return out


def build_or_load_stage_a_2yr_homog_features(
    raw_panel: Mapping[str, Any],
    m3_rows: Sequence[Mapping[str, Any]],
    arch_meta: Mapping[str, Mapping[str, Any]],
    *,
    cache_path: Path = STAGE_A_2YR_HOMOG_CACHE,
    cutoff_date: str = PRE_OVERLAP_CUTOFF,
) -> tuple[dict[tuple[str, str], np.ndarray], dict[tuple[str, str], float]]:
    """Load or build strictly-causal (< cutoff_date) 2-year EB-denoised native shape_spread
    and 45d+6.5d dual-window L1+L2 native peak anchor from read-only canonical native deterministic DBs.
    """
    st_list = list(raw_panel["st_list"])
    pre_keys = sorted({
        (str(st_list[int(si)]), str(d_s))
        for si, d_s in zip(raw_panel["st_idx"], raw_panel["date"])
        if str(d_s) < cutoff_date
    })
    if cache_path.exists():
        try:
            doc = pickle.loads(cache_path.read_bytes())
            if (
                isinstance(doc, dict)
                and doc.get("schema") == "stage_a_2yr_homog_spread_anchor_v1"
                and doc.get("cutoff_date") == cutoff_date
                and len(doc.get("sp24_eb") or {}) >= len(pre_keys)
            ):
                return doc["sp24_eb"], doc["f_nat_dual"]
        except Exception:
            pass

    tb0 = time.time()
    tz_by_st = {
        str(st): ZoneInfo(str(meta.get("settlement_timezone", "UTC")))
        for st, meta in arch_meta.items()
    }
    all_m3_pre = sorted({
        (str(r["station"]), str(r["date"]))
        for r in m3_rows
        if str(r["date"]) < cutoff_date and str(r["station"]) in tz_by_st
    })
    wanted = set(pre_keys) | set(all_m3_pre)
    min_d = min(d for _, d in wanted)
    max_d = max(d for _, d in wanted)

    all_sys_ids = tuple(sorted(set(SHAPE_SYSTEM_IDS_V2) | set(_D0_PROD_OF_SYS.keys())))
    marks = ",".join("?" * len(all_sys_ids))
    runs_06: dict[tuple[str, str], dict[str, tuple[str, str]]] = defaultdict(dict)
    runs_00: dict[tuple[str, str], dict[str, tuple[str, str]]] = defaultdict(dict)

    for db_path, seq in ((HIST_NATIVE_DET_DB, True), (HOT_REGIONAL_RUNS_DB, False)):
        if not db_path.exists():
            continue
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.execute("PRAGMA query_only=ON")
        from bayes_basket_target.regional_point_lane import retired_cell_row  # noqa: PLC0415

        sql = (
            "SELECT station_id, target_local_date, ensemble_system_id, run_init_utc, knowable_at_utc, hourly_c_json, extraction_version"
            f" FROM calibration_regional_point_run {'NOT INDEXED' if seq else ''}"
            f" WHERE ensemble_system_id IN ({marks}) AND target_local_date BETWEEN ? AND ?"
            " AND knowable_at_utc IS NOT NULL AND hourly_c_json IS NOT NULL"
        )
        for st, d_s, sid, init_u, know_u, hjson, ext_ver in conn.execute(sql, (*all_sys_ids, min_d, max_d)):
            if retired_cell_row(str(sid), str(st), str(ext_ver or "")):
                continue
            k = (str(st), str(d_s))
            if k not in wanted:
                continue
            z = tz_by_st.get(str(st))
            if z is None:
                continue
            try:
                kts = _parse_utc_ts(str(know_u))
            except Exception:
                continue
            dd = date.fromisoformat(str(d_s))
            cut_00 = datetime(dd.year, dd.month, dd.day, 0, 0, tzinfo=z).astimezone(timezone.utc).timestamp()
            cut_06 = datetime(dd.year, dd.month, dd.day, 6, 0, tzinfo=z).astimezone(timezone.utc).timestamp()
            sid_s = str(sid)
            init_s = str(init_u)
            hj_s = str(hjson)
            if sid_s in SHAPE_SYSTEM_IDS_V2 and kts <= cut_06:
                prev6 = runs_06[k].get(sid_s)
                if prev6 is None or init_s > prev6[0]:
                    runs_06[k][sid_s] = (init_s, hj_s)
            if sid_s in _D0_PROD_OF_SYS and kts <= cut_00:
                prev0 = runs_00[k].get(sid_s)
                if prev0 is None or init_s > prev0[0]:
                    runs_00[k][sid_s] = (init_s, hj_s)
        conn.close()

    t_table = p0_ngr.load_terrain_table()
    sp24_raw: dict[tuple[str, str], np.ndarray] = {}
    d0_prod_peaks: dict[tuple[str, str], dict[str, float]] = {}

    for st, d_s in sorted(wanted):
        z = tz_by_st[st]
        ccache: dict[tuple[str, str], np.ndarray | None] = {}

        rm6 = runs_06.get((st, d_s))
        if rm6 and len(rm6) >= 2:
            shapes = []
            for sid_s, (iu_s, hj_s) in rm6.items():
                ck = (sid_s, iu_s)
                if ck not in ccache:
                    ccache[ck] = _interp_local_24h_curve(hj_s, event_date=d_s, zone=z)
                c = ccache[ck]
                if c is not None:
                    shapes.append(c - float(np.max(c)))
            if len(shapes) >= 2:
                mat = np.vstack(shapes)
                var_u = np.sum((mat - np.mean(mat, axis=0, keepdims=True)) ** 2, axis=0) / float(mat.shape[0] - 1)
                sp24_raw[(st, d_s)] = np.clip(np.sqrt(0.87 * np.maximum(var_u, 0.0)), 0.0, 2.5)

        rm0 = runs_00.get((st, d_s))
        if rm0:
            raw_peaks: dict[str, float] = {}
            for sid_s, (iu_s, hj_s) in rm0.items():
                ck = (sid_s, iu_s)
                if ck not in ccache:
                    ccache[ck] = _interp_local_24h_curve(hj_s, event_date=d_s, zone=z)
                c = ccache[ck]
                if c is not None:
                    raw_peaks[_D0_PROD_OF_SYS[sid_s]] = float(np.max(c))
            if raw_peaks:
                d0_prod_peaks[(st, d_s)] = p0_ngr.apply_terrain(
                    raw_peaks, station_id=st, terrain_table=t_table, products=tuple(raw_peaks)
                )

    sp24_eb = _build_eb_denoised_2yr_spread(sp24_raw, cutoff_date=cutoff_date)
    f_nat_dual = _build_dual_window_causal_peak(m3_rows, d0_prod_peaks)
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_bytes(pickle.dumps({
            "schema": "stage_a_2yr_homog_spread_anchor_v1",
            "cutoff_date": cutoff_date,
            "sp24_eb": sp24_eb,
            "f_nat_dual": f_nat_dual,
        }, protocol=pickle.HIGHEST_PROTOCOL))
    except OSError:
        pass
    print(
        f"[INFO] Built 2-yr homogenized Stage-A spread ({len(sp24_eb):,}) & dual-window L1+L2 peak ({len(f_nat_dual):,}) "
        f"in {time.time() - tb0:.1f}s",
        flush=True,
    )
    return sp24_eb, f_nat_dual


def homogenize_stage_a_pre_overlap_raw_panel(
    raw_panel: Mapping[str, Any],
    *,
    sp_eb_map: Mapping[tuple[str, str], np.ndarray],
    f_nat_dual: Mapping[tuple[str, str], float],
    m3_rows: Sequence[Mapping[str, Any]],
    cutoff_date: str = PRE_OVERLAP_CUTOFF,
) -> dict[str, Any]:
    """Upgrade < cutoff_date 2-year Stage-A training rows to match live serving feature distributions (0 extra DOF):
      1) Replace dead constant x_scale[:, 4] == 0.55 with EB-denoised 2-year native deterministic shape_spread;
      2) Replace coarse monthly static L2 peak with strictly-causal 45d+6.5d dual-window L1+L2 native peak f_nat_dual;
      3) Enforce live build_live_seb_state invariant t_obs <= rmax - cool on < cutoff_date t_dev.
    Rows >= cutoff_date remain 100% bit-for-bit untouched.
    """
    rp = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in raw_panel.items()}
    st_list = rp["st_list"]
    st_idx = rp["st_idx"]
    dates = rp["date"]
    h_arr = rp["H"]
    rmax_arr = rp["rmax"]
    cool_arr = rp["cool_val"]
    ref_arr = rp["ref_max"]
    cfut_arr = rp["c_fut_max"]
    tdev_arr = rp["t_dev"]
    yday_arr = rp["yday_err"]
    xsc_arr = rp["x_scale"]

    m3_map = {(str(r["station"]), str(r["date"])): r for r in m3_rows}
    yday_cache: dict[tuple[str, str], float] = {}

    def _yday_dual(st: str, d_s: str) -> float:
        ck = (st, d_s)
        if ck in yday_cache:
            return yday_cache[ck]
        prev_d = (date.fromisoformat(d_s) - timedelta(days=1)).isoformat()
        pr = m3_map.get((st, prev_d))
        if pr is None:
            val = 0.0
        else:
            ref_prev = f_nat_dual.get((st, prev_d), float(pr["tmax_fc"]))
            raw_e = float(np.clip(float(pr["tmax"]) - float(ref_prev), -4.0, 4.0))
            val, _ = seb_p1.filter_yday_err_for_peak_lock(raw_e, _temp_series(pr))
        yday_cache[ck] = float(val)
        return float(val)

    temps_cache: dict[tuple[str, str], list[float | None]] = {}
    pre_idxs = np.where(dates < cutoff_date)[0]
    for i in pre_idxs:
        st = str(st_list[int(st_idx[i])])
        d_s = str(dates[i])
        H = int(h_arr[i])
        k = (st, d_s)
        sp_arr = sp_eb_map.get(k)
        if sp_arr is not None:
            xsc_arr[i, 4] = float(sp_arr[H])

        f_new = f_nat_dual.get(k)
        if f_new is None:
            continue
        d_ref = float(f_new) - float(ref_arr[i])
        if k not in temps_cache:
            r = m3_map.get(k)
            temps_cache[k] = _temp_series(r) if r is not None else []
        t_ser = temps_cache[k]
        rm_v = float(rmax_arr[i])
        cl_v = max(0.0, float(cool_arr[i]))
        t_obs_old = float(t_ser[H]) if (H < len(t_ser) and t_ser[H] is not None) else (rm_v - cl_v)
        c_now_new = (t_obs_old - float(tdev_arr[i])) + d_ref
        t_obs_sync = min(t_obs_old, rm_v - cl_v)

        ref_arr[i] = float(f_new)
        cfut_arr[i] = float(cfut_arr[i]) + d_ref
        tdev_arr[i] = float(np.clip(t_obs_sync - c_now_new, -12.0, 12.0))
        yday_arr[i] = _yday_dual(st, d_s)

    return rp


def enrich_panel_v7(
    panel_v5: dict[str, np.ndarray],
    m3_rows: Sequence[dict],
) -> dict[str, np.ndarray]:
    """Build 0-extra-DOF v7/v9 physical tensors matching live build_live_seb_state."""
    n = len(panel_v5["tau"])
    st_list = list(panel_v5["st_list"])
    st_idx = panel_v5["st_idx"]
    date_arr = panel_v5["date"]
    h_arr = panel_v5["H"]
    tau_arr = panel_v5["tau"]
    cfut_arr = panel_v5["c_fut_max"]
    ref_arr = panel_v5["ref_max"]
    rmax_arr = panel_v5["rmax"]
    cool_arr = panel_v5["cool_val"]

    rem_arr = 1.0 - tau_arr
    early_drop = np.maximum(0.0, ref_arr - cfut_arr)
    unmet_early = np.maximum(0.0, ref_arr - rmax_arr)
    prepeak_gate = expit((0.62 - tau_arr) / 0.06)
    active_heat = prepeak_gate * np.exp(-np.maximum(0.0, cool_arr) / 0.60) * rem_arr
    cfut_pre_re = cfut_arr + np.minimum(early_drop, unmet_early) * active_heat

    phi_eve = panel_v5["phi_v3"].copy()
    c_bnd_45 = panel_v5["c_bound"].copy()
    m3_map = {(r["station"], r["date"]): r for r in m3_rows}

    # True hemisphere meteorological cool-season flag for station x season keys
    is_cool_hem = panel_v5["is_cool"].copy()
    for si, st in enumerate(st_list):
        if str(st).upper() in seb_p1.SOUTHERN_HEMISPHERE_STATIONS:
            m_st = st_idx == si
            is_cool_hem[m_st] = ~is_cool_hem[m_st]

    for i in range(n):
        st = str(st_list[int(st_idx[i])])
        if st not in US_F_STATIONS and panel_v5["is_cens"][i]:
            c_bnd_45[i] = float(rmax_arr[i]) + 0.45
        tv = float(tau_arr[i])
        if tv < 0.78:
            d_s = str(date_arr[i])
            H = int(h_arr[i])
            i12 = H - 6
            r = m3_map.get((st, d_s))
            if r is not None:
                tfc = r.get("t_fc") or []
                ev_tfc = (r.get("evening") or {}).get("t_fc") or []
                if ev_tfc and tfc:
                    day_rem = [float(tfc[j]) for j in range(max(0, i12), len(tfc)) if tfc[j] is not None]
                    eve_vals = [float(x) for x in ev_tfc if x is not None]
                    if day_rem and eve_vals:
                        eve_climb = max(0.0, max(eve_vals) - max(day_rem))
                        if eve_climb > 0.05:
                            rem = 1.0 - tv
                            phi_eve[i, 23] = min(2.0, 0.65 * eve_climb * (0.35 + 0.65 * rem))

    out = dict(panel_v5)
    out["c_fut_max_pre_re"] = cfut_pre_re
    out["phi_v3_eve"] = phi_eve
    out["c_bound_45"] = c_bnd_45
    out["is_cool_hem"] = is_cool_hem
    return out


def apply_astronomical_clear_sky_scale(
    panel_v7: dict[str, np.ndarray],
    *,
    m3_rows: Sequence[Mapping[str, Any]],
    extra_map: Mapping[tuple[str, str], Mapping[str, Any]],
    seb_map: Mapping[tuple[str, str], Mapping[str, Any]],
    seb_v3_map: Mapping[tuple[str, str], Mapping[str, Any]],
    arch_meta: Mapping[str, Mapping[str, Any]],
) -> None:
    """Recompute all sw_day_scale-modulated physical operators (phi[:, 0,1,2,3,4,9,11], xsc[:, 5])
    in-place using astronomical_clear_sky_day_scale (Ineichen GHI[6..15] / 4000.0) matching live build_live_seb_state.
    """
    phi = panel_v7["phi_v3_eve"]
    xsc = panel_v7["xsc_v5_all"]
    st_list = list(panel_v7["st_list"])
    st_idx = panel_v7["st_idx"]
    dates = panel_v7["date"]
    h_arr = panel_v7["H"]
    tau_arr = panel_v7["tau"]
    m3_map = {(str(r["station"]), str(r["date"])): r for r in m3_rows}

    sd_rows: dict[tuple[int, str], list[int]] = defaultdict(list)
    for i in range(len(tau_arr)):
        sd_rows[(int(st_idx[i]), str(dates[i]))].append(i)

    for (si, d_str), idxs in sd_rows.items():
        st = str(st_list[si])
        k = (st, d_str)
        r = m3_map.get(k)
        if r is None:
            continue
        meta = arch_meta.get(st, {})
        lat = float(meta.get("latitude", 35.0))
        lon = float(meta.get("longitude", 0.0))
        tz_str = str(meta.get("settlement_timezone", "UTC"))
        is_coastal = bool(meta.get("coastal_sea_breeze", False))

        ex = extra_map.get(k)
        sb = seb_map.get(k)
        sb3 = seb_v3_map.get(k)
        swf = r.get("sw_fc") or []
        sw_obs = r.get("sw_obs") or []
        low_list = r.get("low_obs") or []
        wet_list = r.get("wet_obs") or []

        scale_old = float(np.clip(sum(float(v) for v in swf[:10] if v is not None) / 3000.0, 0.2, 1.8)) if swf else 0.5
        scale_clr = seb_p1.astronomical_clear_sky_day_scale(lat, lon, d_str, tz_str)

        idxs_sorted = sorted(idxs, key=lambda ri: int(h_arr[ri]))
        pers_acc = 0.0
        for ri in idxs_sorted:
            H = int(h_arr[ri])
            tv = float(tau_arr[ri])
            rem = 1.0 - tv
            act = (0.15 + 0.85 * min(1.0, tv / 0.18)) * rem
            idx_6_17 = H - 6

            sw_ratio_anom = 0.0
            if 0 <= idx_6_17 < 12:
                sf_h = float(swf[idx_6_17]) if (idx_6_17 < len(swf) and swf[idx_6_17] is not None) else 0.0
                so_h = float(sw_obs[idx_6_17]) if (idx_6_17 < len(sw_obs) and sw_obs[idx_6_17] is not None) else None
                if so_h is not None and sf_h >= 40.0:
                    sw_ratio_anom = float(np.clip((so_h - sf_h) / max(sf_h, 80.0), -1.2, 1.2)) * scale_clr
                    pers_acc = 0.65 * pers_acc + sw_ratio_anom
                else:
                    pers_acc = 0.65 * pers_acc
            else:
                pers_acc *= 0.65

            phi[ri, 0] = float(np.clip(pers_acc, -2.5, 2.5)) * act
            phi[ri, 1] = sw_ratio_anom * act

            if scale_clr != scale_old:
                cloud_surplus_sw = 0.0
                obsc_mid_haze = 0.0
                bowen_wet_rain = 0.0
                low_cloud_clear = 0.0
                crit_trans = 0.0
                if 0 <= idx_6_17 < 12:
                    if scale_old > 0.0:
                        phi[ri, 9] = phi[ri, 9] * (scale_clr / scale_old)
                    if idx_6_17 < len(low_list) and low_list[idx_6_17] is not None:
                        cl_now = float(low_list[idx_6_17])
                        prev_idx = max(0, idx_6_17 - 2)
                        if low_list[prev_idx] is not None:
                            low_cloud_clear = max(0.0, float(low_list[prev_idx]) - cl_now) * scale_clr
                    if ex is not None and 7 <= H <= 17:
                        c_obs_list = ex["cloud_eff_obs"]
                        c_fc_list = ex["cloud_fc"]
                        o_list = ex["obsc_obs"]
                        co = c_obs_list[idx_6_17] if idx_6_17 < len(c_obs_list) else None
                        clow = low_list[idx_6_17] if idx_6_17 < len(low_list) else 0.0
                        mid_c = float(np.clip(max(0.0, float(co) - float(clow or 0.0)), 0.0, 1.0)) if co is not None else 0.0
                        lo_j = max(0, idx_6_17 - 3)
                        surps = [
                            max(0.0, float(c_obs_list[j]) - float(c_fc_list[j]))
                            for j in range(lo_j, min(idx_6_17 + 1, len(c_obs_list)))
                            if c_obs_list[j] is not None and c_fc_list[j] is not None
                        ]
                        if surps:
                            cloud_surplus_sw = float(np.clip(np.mean(surps) * scale_clr, 0.0, 1.8))
                        obs_vals = [
                            float(o_list[j]) * (1.0 - 0.6 * float(c_fc_list[j] if c_fc_list[j] is not None else 0.5))
                            for j in range(max(0, idx_6_17 - 2), min(idx_6_17 + 1, len(o_list)))
                            if o_list[j] is not None
                        ]
                        vis_ob = float(np.clip(np.mean(obs_vals) * scale_clr, 0.0, 1.8)) if obs_vals else 0.0
                        obsc_mid_haze += vis_ob + 0.45 * mid_c
                        if clow is not None and 0.45 <= float(clow) <= 0.90 and scale_clr > 0.25:
                            crit_trans += 0.6 * scale_clr
                    if 7 <= H <= 16 and wet_list:
                        seen_w = [1.0 if wet_list[j] else 0.0 for j in range(min(idx_6_17 + 1, len(wet_list))) if wet_list[j] is not None]
                        if seen_w:
                            bowen_wet_rain += float(np.clip((sum(seen_w) / len(seen_w)) * scale_clr, 0.0, 1.8))
                    if sb is not None:
                        sb_v = float(sb["seabreeze"][idx_6_17])
                        bk_v = float(sb["breakup"][idx_6_17])
                        hz_v = float(sb["haze_lock"][idx_6_17])
                        pr_v = float(sb["precip_act"][idx_6_17])
                        if is_coastal and sb_v > 0.0:
                            crit_trans += min(0.8, sb_v * 0.6)
                        obsc_mid_haze += 0.45 * hz_v
                        low_cloud_clear += 0.50 * bk_v * scale_clr
                        bowen_wet_rain += 0.60 * pr_v
                        if bk_v > 0.0:
                            crit_trans += 0.4 * scale_clr
                phi[ri, 2] = cloud_surplus_sw * act
                phi[ri, 3] = float(np.clip(obsc_mid_haze, -2.0, 2.5)) * act
                phi[ri, 4] = float(np.clip(bowen_wet_rain, 0.0, 2.5)) * act
                lc_phi11 = float(np.clip(low_cloud_clear, 0.0, 2.0)) * act
                idx_18 = H - 6
                if sb3 is not None and 0 <= idx_18 < 18:
                    bk3 = float(sb3["breakup"][idx_18])
                    if 0.08 <= tv <= 0.92 and bk3 > 0.0 and H > 16:
                        lc_phi11 = min(2.0, lc_phi11 + 0.50 * bk3 * scale_clr * act)
                phi[ri, 11] = lc_phi11
                xsc[ri, 5] = min(crit_trans, 1.5)


def _assert_stage_a_bounds_monotonic(
    bounds: Sequence[tuple[float, float]],
    *,
    n_mean: int,
    n_sc: int,
    metar_only: bool,
) -> None:
    """Fail-closed guard: every Stage-A L-BFGS-B solve MUST natively carry monotonic bounds
    on BOTH FULL_SAT and METAR_ONLY_NO_SAT:
      - dynamics[1] (a1) >= 0.0
      - scale V22_SCALE_SIGN_BOUNDS (widening slots >= 0.0) & retired scale [3, 10] == (0.0, 0.0)
      - METAR_ONLY_NO_SAT satellite slots [0, 1] == (0.0, 0.0)
      - mean V22_THETA_SIGN_BOUNDS (when n_mean == 29)
    """
    expected_dim = 4 + int(n_mean) + int(n_sc) + 1
    if len(bounds) != expected_dim:
        raise ValueError(f"stage_a_bounds_dim_mismatch: got {len(bounds)} expected {expected_dim}")
    for i, (lo, hi) in enumerate(bounds):
        if not (math.isfinite(lo) and math.isfinite(hi)) or lo > hi:
            raise ValueError(f"stage_a_bound_invalid: idx={i} ({lo}, {hi})")
    if float(bounds[1][0]) < 0.0:
        raise ValueError(f"stage_a_a1_bound_not_nonnegative: {bounds[1]}")
    if metar_only:
        for sj in seb_p1.METAR_ONLY_SAT_MEAN_SLOTS:
            if sj < n_mean and (float(bounds[4 + sj][0]) != 0.0 or float(bounds[4 + sj][1]) != 0.0):
                raise ValueError(f"stage_a_metar_only_sat_slot_not_frozen: phi[{sj}]={bounds[4 + sj]}")
    if int(n_mean) == seb_p1.N_MEAN_FLUX_V12:
        for j, (s_lo, s_hi) in seb_p1.V22_THETA_SIGN_BOUNDS.items():
            lo, hi = bounds[4 + j]
            if s_lo is not None and float(lo) < float(s_lo) - 1e-12:
                raise ValueError(f"stage_a_mean_bound_violates_v22: phi[{j}]={bounds[4 + j]} req_lo={s_lo}")
            if s_hi is not None and float(hi) > float(s_hi) + 1e-12:
                raise ValueError(f"stage_a_mean_bound_violates_v22: phi[{j}]={bounds[4 + j]} req_hi={s_hi}")
    sc_base = 4 + int(n_mean)
    for k, (s_lo, s_hi) in seb_p1.V22_SCALE_SIGN_BOUNDS.items():
        if k >= int(n_sc):
            continue
        lo, hi = bounds[sc_base + k]
        if s_lo is not None and float(lo) < float(s_lo) - 1e-12:
            raise ValueError(f"stage_a_scale_bound_violates_v22: xsc[{k}]={bounds[sc_base + k]} req_lo={s_lo}")
        if s_hi is not None and float(hi) > float(s_hi) + 1e-12:
            raise ValueError(f"stage_a_scale_bound_violates_v22: xsc[{k}]={bounds[sc_base + k]} req_hi={s_hi}")


def _fit_tobit_v7(
    data: dict[str, np.ndarray],
    mask: np.ndarray,
    prior_mean: np.ndarray,
    reg_vec: np.ndarray,
    *,
    cfut_key: str,
    phi_key: str,
    xsc_key: str,
    cbnd_key: str,
    n_mean: int,
    n_sc: int,
    bounds: list[tuple[float, float]],
    metar_only: bool,
    maxiter: int = 70,
) -> np.ndarray:
    _assert_stage_a_bounds_monotonic(bounds, n_mean=n_mean, n_sc=n_sc, metar_only=metar_only)
    lo_arr = np.array([float(b[0]) for b in bounds], dtype=float)
    hi_arr = np.array([float(b[1]) for b in bounds], dtype=float)
    fixed_mask = np.abs(hi_arr - lo_arr) <= 1e-12

    idx = np.where(mask)[0]
    if len(idx) < 40:
        out_p = np.clip(prior_mean.copy(), lo_arr, hi_arr)
        out_p[fixed_mask] = lo_arr[fixed_mask]
        return out_p
    n_par = 4 + n_mean + n_sc + 1
    sl_th = slice(4, 4 + n_mean)
    sl_sc = slice(4 + n_mean, 4 + n_mean + n_sc)
    idx_nu = 4 + n_mean + n_sc

    tau = data["tau"][idx]
    cfut = data[cfut_key][idx]
    tdev = data["t_dev_eff"][idx]
    phi = data[phi_key][idx]
    yday = data["yday_err"][idx]
    xsc = data[xsc_key][idx]
    sfl = data["sig_floor"][idx]
    y_true = data["y_true"][idx]
    c_bnd = data[cbnd_key][idx]
    is_cens = data["is_cens"][idx]
    row_w = data["row_w"][idx]
    inv_nw = 1.0 / max(float(np.sum(row_w)), 1e-9)
    tau2 = tau * tau
    rem = 1.0 - tau
    u_mask = ~is_cens
    c_mask = is_cens

    def _nll_grad(params: np.ndarray) -> tuple[float, np.ndarray]:
        p = params.copy()
        if metar_only:
            p[4] = 0.0
            p[5] = 0.0
        a0, a1, a2, b0 = p[0], p[1], p[2], p[3]
        th = p[sl_th]
        sc = p[sl_sc]
        raw_nu = float(np.clip(p[idx_nu], -2.5, 3.2))
        nu = 2.5 + math.exp(raw_nu)

        eta_rho = np.clip(a0 + a1 * tau + a2 * tau2, -15.0, 15.0)
        rho = expit(eta_rho)
        drho = rho * (1.0 - rho)
        mu = cfut + rho * tdev + b0 * rem + phi @ th + th[8] * (yday * (1.0 - rho))
        sig_dyn = np.exp(np.clip(xsc @ sc, -4.5, 2.5))
        sigma = sfl + sig_dyn

        dmu = np.zeros_like(mu)
        dsig = np.zeros_like(sigma)
        lvec = np.zeros_like(mu)
        if np.any(u_mask):
            zu = (y_true[u_mask] - mu[u_mask]) / sigma[u_mask]
            lvec[u_mask] = -student_t_logpdf(zu, nu) + np.log(sigma[u_mask])
            den = nu + zu * zu
            dmu[u_mask] = -((nu + 1.0) * zu) / (sigma[u_mask] * den)
            dsig[u_mask] = (1.0 - ((nu + 1.0) * zu * zu) / den) / sigma[u_mask]
        if np.any(c_mask):
            zc = np.clip((c_bnd[c_mask] - mu[c_mask]) / sigma[c_mask], -50.0, 50.0)
            cdfc = np.clip(stdtr(nu, zc), 1e-300, 1.0)
            pdfc = student_t_pdf(zc, nu)
            lvec[c_mask] = -np.log(cdfc)
            imr = np.minimum(pdfc / cdfc, 1e6)
            dmu[c_mask] = imr / sigma[c_mask]
            dsig[c_mask] = (imr * zc) / sigma[c_mask]

        w_dmu = row_w * dmu * inv_nw
        w_dls = row_w * dsig * sig_dyn * inv_nw
        grad = np.zeros(n_par, dtype=float)
        glin = w_dmu * (tdev - th[8] * yday) * drho
        grad[0] = float(np.sum(glin))
        grad[1] = float(np.sum(glin * tau))
        grad[2] = float(np.sum(glin * tau2))
        grad[3] = float(np.sum(w_dmu * rem))
        grad[sl_th] = phi.T @ w_dmu
        grad[4 + 8] = float(np.sum(w_dmu * (yday * (1.0 - rho))))
        grad[sl_sc] = xsc.T @ w_dls

        eps_nu = 1e-4
        nu_p = 2.5 + math.exp(min(3.2, raw_nu + eps_nu))
        lp = 0.0
        if np.any(u_mask):
            zu = (y_true[u_mask] - mu[u_mask]) / sigma[u_mask]
            lp += float(np.sum(row_w[u_mask] * (-student_t_logpdf(zu, nu_p) + np.log(sigma[u_mask]))))
        if np.any(c_mask):
            zc = np.clip((c_bnd[c_mask] - mu[c_mask]) / sigma[c_mask], -50.0, 50.0)
            lp += float(np.sum(row_w[c_mask] * (-student_t_logcdf(zc, nu_p))))
        dloss = float(np.sum(row_w * lvec)) * inv_nw
        grad[idx_nu] = (lp * inv_nw - dloss) / eps_nu

        diff = p - prior_mean
        rloss = 0.5 * float(np.sum(reg_vec * diff * diff))
        grad += reg_vec * diff
        if metar_only:
            grad[4] = 0.0
            grad[5] = 0.0
        grad[fixed_mask] = 0.0
        return dloss + rloss, grad

    x0 = np.clip(prior_mean.copy(), lo_arr, hi_arr)
    x0[fixed_mask] = lo_arr[fixed_mask]
    if metar_only:
        x0[4] = 0.0
        x0[5] = 0.0
    res = minimize(_nll_grad, x0, method="L-BFGS-B", jac=True, bounds=bounds, options={"maxiter": maxiter, "ftol": 1e-7})
    out = res.x.copy()
    out[fixed_mask] = lo_arr[fixed_mask]
    if metar_only:
        out[4] = 0.0
        out[5] = 0.0
    if float(out[1]) < -1e-9:
        raise RuntimeError(f"stage_a_lbfgsb_a1_violation: {out[1]}")
    for k in seb_p1.V22_RETIRED_SCALE_SLOTS:
        if k < n_sc and abs(float(out[4 + n_mean + k])) > 1e-12:
            raise RuntimeError(f"stage_a_lbfgsb_retired_scale_nonzero: xsc[{k}]={out[4 + n_mean + k]}")
    return out


def _fit_stage_a_v9(
    panel_v7: dict[str, np.ndarray],
    *,
    cutoff_date: str,
    metar_only: bool,
    p5_init: np.ndarray,
    bounds_v5: list[tuple[float, float]],
) -> dict[tuple[str, bool], np.ndarray]:
    """Fit hierarchical Stage-A Tobit physics (All-Year Archetype EB Prior -> Station x True-Hemisphere Season) strictly on date < cutoff_date."""
    n_mean, n_sc = seb_p1.N_MEAN_FLUX, seb_p1.N_SCALE_FEAT
    n_par = seb_p1.N_PHYSICS_PARAMS
    sl_sc = slice(4 + n_mean, 4 + n_mean + n_sc)
    idx_nu = 4 + n_mean + n_sc

    base_mask = panel_v7["date"] < cutoff_date
    reg_fl = np.full(n_par, 1e-3, dtype=float)
    th_fl = _fit_tobit_v7(
        panel_v7, base_mask, p5_init, reg_fl,
        cfut_key="c_fut_max_pre_re", phi_key="phi_v3_eve", xsc_key="xsc_v5_all", cbnd_key="c_bound_45",
        n_mean=n_mean, n_sc=n_sc, bounds=bounds_v5, metar_only=metar_only, maxiter=95,
    )
    reg_arch = np.full(n_par, 2e-3, dtype=float)
    reg_arch[idx_nu] = 5e-3
    th_arch = {}
    for ai in range(len(panel_v7["arch_list"])):
        am = base_mask & (panel_v7["arch_idx"] == ai)
        th_arch[ai] = _fit_tobit_v7(
            panel_v7, am, th_fl, reg_arch,
            cfut_key="c_fut_max_pre_re", phi_key="phi_v3_eve", xsc_key="xsc_v5_all", cbnd_key="c_bound_45",
            n_mean=n_mean, n_sc=n_sc, bounds=bounds_v5, metar_only=metar_only, maxiter=70,
        )
    reg_st = np.full(n_par, 5e-3, dtype=float)
    reg_st[idx_nu] = 2e-2
    reg_st[sl_sc] = 1e-2
    reg_st[4 + 18 : 4 + n_mean] = 1.2e-2

    is_cool_hem = panel_v7["is_cool_hem"]
    theta_map: dict[tuple[str, bool], np.ndarray] = {}
    for si, st in enumerate(panel_v7["st_list"]):
        sm_all = base_mask & (panel_v7["st_idx"] == si)
        if not np.any(sm_all):
            continue
        ai = int(panel_v7["arch_idx"][np.where(sm_all)[0][0]])
        prior_a = th_arch[ai]
        for cf in (True, False):
            sm = sm_all & (is_cool_hem == cf)
            n_s = int(np.sum(sm))
            if n_s >= 300:
                eb = min(1.5, max(0.25, 2500.0 / float(n_s)))
                theta_map[(str(st), cf)] = _fit_tobit_v7(
                    panel_v7, sm, prior_a, reg_st * eb,
                    cfut_key="c_fut_max_pre_re", phi_key="phi_v3_eve", xsc_key="xsc_v5_all", cbnd_key="c_bound_45",
                    n_mean=n_mean, n_sc=n_sc, bounds=bounds_v5, metar_only=metar_only, maxiter=65,
                )
            else:
                theta_map[(str(st), cf)] = _fit_tobit_v7(
                    panel_v7, sm_all, prior_a, reg_st * 1.5,
                    cfut_key="c_fut_max_pre_re", phi_key="phi_v3_eve", xsc_key="xsc_v5_all", cbnd_key="c_bound_45",
                    n_mean=n_mean, n_sc=n_sc, bounds=bounds_v5, metar_only=metar_only, maxiter=45,
                )
    for cf in (True, False):
        if ("KDEN", cf) not in theta_map and ("KBKF", cf) in theta_map:
            theta_map[("KDEN", cf)] = theta_map[("KBKF", cf)].copy()
    return theta_map


def build_stage_a_fitter_bounds(
    *,
    evidence_mode: str,
    n_mean: int = seb_p1.N_MEAN_FLUX_V12,
    n_sc: int = seb_p1.N_SCALE_FEAT_V12,
    foehn_enabled: bool = True,
    fixed_raw_nu: float | None = None,
) -> tuple[list[tuple[float, float]], dict[str, list[tuple[float, float]]]]:
    """Single canonical Stage-A L-BFGS-B bounds pair (physics, mixture) for BOTH FULL_SAT & METAR_ONLY_NO_SAT.

    Symmetrically locks on BOTH evidence modes:
      - a1 (dynamics[1]) >= 0.0
      - V22_THETA_SIGN_BOUNDS (29 mean slots; + [0, 1] == 0.0 for METAR_ONLY_NO_SAT)
      - V22_SCALE_SIGN_BOUNDS (8 uncertainty-widening cols >= 0.0) & retired scale [3, 10] == (0.0, 0.0)
      - mixture_params[1] >= 0.0 (a1_zbrk), [2] == 0.0, [3] >= 0.0; adv_mixture_params[1..2] >= 0.0
    """
    phys_bounds = seb_p1.build_stage_a_physics_bounds(
        evidence_mode=evidence_mode,
        n_mean=n_mean,
        n_sc=n_sc,
        foehn_enabled=foehn_enabled,
        fixed_raw_nu=fixed_raw_nu,
        enforce_v22_mean_bounds=(int(n_mean) == seb_p1.N_MEAN_FLUX_V12),
    )
    mix_bounds = seb_p1.build_stage_a_mixture_bounds(evidence_mode=evidence_mode)
    return phys_bounds, mix_bounds


def _fit_stage_a_v22_mode(
    panel: dict[str, np.ndarray],
    *,
    cutoff_date: str,
    evidence_mode: str,
    p_init: np.ndarray,
    cfut_key: str = "c_fut_max_pre_re",
    phi_key: str = "phi_v12",
    xsc_key: str = "xsc_v22",
    cbnd_key: str = "c_bound_45",
) -> tuple[np.ndarray, dict[tuple[str, bool], np.ndarray]]:
    """Hierarchical Stage-A 49-dim Tobit fitter (Fleet -> 7 Archetypes -> Station x Season) with
    native v22 monotonic bounds & pooled nu enforced identically on FULL_SAT and METAR_ONLY_NO_SAT.
    """
    if evidence_mode not in seb_p1.EVIDENCE_MODES:
        raise ValueError(f"invalid evidence_mode={evidence_mode!r}")
    metar_only = (evidence_mode == "METAR_ONLY_NO_SAT")
    n_mean, n_sc = seb_p1.N_MEAN_FLUX_V12, seb_p1.N_SCALE_FEAT_V12
    n_par = seb_p1.N_PHYSICS_PARAMS_V12
    sl_sc = slice(4 + n_mean, 4 + n_mean + n_sc)
    idx_nu = 4 + n_mean + n_sc

    bounds_fl = seb_p1.build_stage_a_physics_bounds(
        evidence_mode=evidence_mode, n_mean=n_mean, n_sc=n_sc, foehn_enabled=True, fixed_raw_nu=None,
    )
    base_mask = panel["date"] < cutoff_date
    reg_fl = np.full(n_par, 1e-3, dtype=float)
    th_fl = _fit_tobit_v7(
        panel, base_mask, p_init, reg_fl,
        cfut_key=cfut_key, phi_key=phi_key, xsc_key=xsc_key, cbnd_key=cbnd_key,
        n_mean=n_mean, n_sc=n_sc, bounds=bounds_fl, metar_only=metar_only, maxiter=95,
    )
    fl_nu = float(th_fl[idx_nu])
    bounds_arch = seb_p1.build_stage_a_physics_bounds(
        evidence_mode=evidence_mode, n_mean=n_mean, n_sc=n_sc, foehn_enabled=True, fixed_raw_nu=fl_nu,
    )
    reg_arch = np.full(n_par, 2e-3, dtype=float)
    reg_arch[idx_nu] = 5e-3
    th_arch: dict[int, np.ndarray] = {}
    for ai in range(len(panel["arch_list"])):
        am = base_mask & (panel["arch_idx"] == ai)
        th_arch[ai] = _fit_tobit_v7(
            panel, am, th_fl, reg_arch,
            cfut_key=cfut_key, phi_key=phi_key, xsc_key=xsc_key, cbnd_key=cbnd_key,
            n_mean=n_mean, n_sc=n_sc, bounds=bounds_arch, metar_only=metar_only, maxiter=70,
        )
    reg_st = np.full(n_par, 5e-3, dtype=float)
    reg_st[idx_nu] = 2e-2
    reg_st[sl_sc] = 1e-2
    reg_st[4 + 18 : 4 + n_mean] = 1.2e-2

    is_cool_hem = panel["is_cool_hem"]
    theta_map: dict[tuple[str, bool], np.ndarray] = {}
    for si, st in enumerate(panel["st_list"]):
        sm_all = base_mask & (panel["st_idx"] == si)
        if not np.any(sm_all):
            continue
        ai = int(panel["arch_idx"][np.where(sm_all)[0][0]])
        prior_a = th_arch[ai]
        bounds_st = seb_p1.build_stage_a_physics_bounds(
            evidence_mode=evidence_mode,
            n_mean=n_mean,
            n_sc=n_sc,
            foehn_enabled=seb_p1.v15_foehn_warm_configured(str(st)),
            fixed_raw_nu=fl_nu,
        )
        for cf in (True, False):
            sm = sm_all & (is_cool_hem == cf)
            n_s = int(np.sum(sm))
            if n_s >= 300:
                eb = min(1.5, max(0.25, 2500.0 / float(n_s)))
                theta_map[(str(st), cf)] = _fit_tobit_v7(
                    panel, sm, prior_a, reg_st * eb,
                    cfut_key=cfut_key, phi_key=phi_key, xsc_key=xsc_key, cbnd_key=cbnd_key,
                    n_mean=n_mean, n_sc=n_sc, bounds=bounds_st, metar_only=metar_only, maxiter=65,
                )
            else:
                theta_map[(str(st), cf)] = _fit_tobit_v7(
                    panel, sm_all, prior_a, reg_st * 1.5,
                    cfut_key=cfut_key, phi_key=phi_key, xsc_key=xsc_key, cbnd_key=cbnd_key,
                    n_mean=n_mean, n_sc=n_sc, bounds=bounds_st, metar_only=metar_only, maxiter=45,
                )
    for cf in (True, False):
        if ("KDEN", cf) not in theta_map and ("KBKF", cf) in theta_map:
            theta_map[("KDEN", cf)] = theta_map[("KBKF", cf)].copy()
    return th_fl, theta_map


def fit_stage_a_mixture_lbfgsb(
    loss_grad_fn: Any,
    x0: Sequence[float],
    *,
    evidence_mode: str,
    include_adv: bool = True,
    maxiter: int = 80,
) -> np.ndarray:
    """Native L-BFGS-B Stage-A mixture & s_cal optimizer symmetrically locking
    ``mixture_params[1] >= 0.0`` (``a1_zbrk``), ``k_brk >= 0.0``, and advection bounds on BOTH
    ``FULL_SAT`` and ``METAR_ONLY_NO_SAT`` (zero post-hoc clipping).
    """
    mix_bounds_map = seb_p1.build_stage_a_mixture_bounds(evidence_mode=evidence_mode)
    key = "x9" if include_adv else "x6"
    bounds = mix_bounds_map[key]
    x0_arr = np.asarray(x0, dtype=float)
    if x0_arr.shape != (len(bounds),):
        raise ValueError(f"stage_a_mixture_x0_dim_mismatch: got {x0_arr.shape} expected ({len(bounds)},)")
    lo_arr = np.array([b[0] for b in bounds], dtype=float)
    hi_arr = np.array([b[1] for b in bounds], dtype=float)
    x0_cl = np.clip(x0_arr, lo_arr, hi_arr)
    res = minimize(
        loss_grad_fn,
        x0_cl,
        method="L-BFGS-B",
        jac=True,
        bounds=bounds,
        options={"maxiter": maxiter, "ftol": 1e-7},
    )
    out = np.asarray(res.x, dtype=float).copy()
    if float(out[1]) < -1e-9 or float(out[2]) < -1e-9:
        raise RuntimeError(f"stage_a_mixture_monotonic_violation:{evidence_mode}:{out.tolist()}")
    if include_adv and (float(out[7]) < -1e-9 or float(out[8]) < -1e-9 or float(out[8]) > 3.0 + 1e-9):
        raise RuntimeError(f"stage_a_adv_mixture_monotonic_violation:{evidence_mode}:{out.tolist()}")
    return out


def _predict_seb_for_pooling_v9(
    panel_v7: dict[str, np.ndarray],
    *,
    theta_map: dict[tuple[str, bool], np.ndarray],
    overlap_keys: list[tuple[str, str]],
    key_to_row: dict[tuple[str, str, int], int],
) -> dict[tuple[str, str, int], dict[str, float]]:
    n_mean, n_sc = seb_p1.N_MEAN_FLUX, seb_p1.N_SCALE_FEAT
    sl_th = slice(4, 4 + n_mean)
    sl_sc = slice(4 + n_mean, 4 + n_mean + n_sc)
    idx_nu = 4 + n_mean + n_sc
    seb_preds: dict[tuple[str, str, int], dict[str, float]] = {}
    for st, d_str in overlap_keys:
        cf = bool(seb_p1.is_cool_season(d_str, st))
        p = theta_map.get((st, cf))
        if p is None:
            continue
        idxs, hrs = [], []
        for H in CHECK_HOURS:
            ri = key_to_row.get((st, d_str, H))
            if ri is not None:
                idxs.append(ri)
                hrs.append(H)
        if not idxs:
            continue
        ia = np.asarray(idxs, dtype=int)
        tau = panel_v7["tau"][ia]
        rho = expit(np.clip(p[0] + p[1] * tau + p[2] * (tau * tau), -15.0, 15.0))
        th = p[sl_th]
        sc = p[sl_sc]
        nu = 2.5 + math.exp(float(np.clip(p[idx_nu], -2.5, 3.2)))
        phi = panel_v7["phi_v3_eve"][ia]
        mu = (
            panel_v7["c_fut_max_pre_re"][ia]
            + rho * panel_v7["t_dev_eff"][ia]
            + phi @ th
            + th[8] * (panel_v7["yday_err"][ia] * (1.0 - rho))
        )
        sig = panel_v7["sig_floor"][ia] + np.exp(np.clip(panel_v7["xsc_v5_all"][ia] @ sc, -4.5, 2.5))
        rm = panel_v7["rmax"][ia]
        t_imp = censored_student_t_expectation(mu, sig, nu, rm)
        rad_f = (
            phi[:, 0] * th[0] + phi[:, 1] * th[1] + phi[:, 2] * th[2]
            + phi[:, 3] * th[3] + phi[:, 11] * th[11] + phi[:, 18] * th[18] + phi[:, 22] * th[22]
        )
        for j, H in enumerate(hrs):
            ri = idxs[j]
            seb_preds[(st, d_str, H)] = {
                "mu_fut": float(mu[j]), "sigma_fut": float(sig[j]), "nu": float(nu),
                "t_imp": float(t_imp[j]), "tau": float(panel_v7["tau"][ri]),
                "cool": float(panel_v7["cool_val"][ri]), "hrs_since": float(panel_v7["hrs_val"][ri]),
                "rmax": float(rm[j]), "ref_max": float(panel_v7["ref_max"][ri]),
                "rad_forcing_c": float(rad_f[j]),
            }
    return seb_preds


def _seb_only_nll_grad_4(par4: np.ndarray, pk_sub: dict[str, Any], reg: float = 1e-3) -> tuple[float, np.ndarray]:
    """Analytic NLL + gradient for standalone pure-physical q_seb calibration (zero P0 input)."""
    b_rad, s0, s1, s2 = [float(v) for v in par4]
    tau = pk_sub["tau"]
    rem = 1.0 - tau
    n = len(tau)
    rows = np.arange(n)
    mu_eff = pk_sub["mu_fut"] + b_rad * pk_sub["rad_forcing"] * rem
    raw_lk = s0 + s1 * rem + s2 * (tau * rem)
    lk = np.clip(raw_lk, -0.85, 0.85)
    in_box = (raw_lk > -0.85) & (raw_lk < 0.85)
    sig_b = np.maximum(pk_sub["sigma_fut"] * np.exp(lk), 1e-4)
    sig_e = np.sqrt(sig_b * sig_b + pk_sub["q_var"])
    dsig_dlk = (sig_b * sig_b) / sig_e

    inv_s = 1.0 / sig_e[:, None]
    nu_col = pk_sub["nu"][:, None]
    z_hi = np.clip((pk_sub["hi_mat"] - mu_eff[:, None]) * inv_s, -50.0, 50.0)
    z_lo = np.clip((pk_sub["lo_mat"] - mu_eff[:, None]) * inv_s, -50.0, 50.0)
    cdf_hi = np.where(pk_sub["is_open_hi"], 1.0, stdtr(nu_col, z_hi))
    cdf_lo = np.where(pk_sub["is_b0"], 0.0, stdtr(nu_col, z_lo))
    pdf_hi = np.where(pk_sub["is_open_hi"], 0.0, v6_eval._vec_student_t_pdf(z_hi, nu_col))
    pdf_lo = np.where(pk_sub["is_b0"], 0.0, v6_eval._vec_student_t_pdf(z_lo, nu_col))

    live = pk_sub["live_mat"]
    p_raw = np.where(live, cdf_hi - cdf_lo, 0.0)
    p_cl = np.where(live, np.maximum(p_raw, 1e-300), 0.0)
    ps_sum = np.maximum(np.sum(p_cl, axis=1, keepdims=True), 1e-300)
    p_seb = p_cl / ps_sum
    above_fl = live & (p_seb > base.FLOOR)
    p_fl = np.where(live, np.maximum(p_seb, base.FLOOR), 0.0)
    pf_sum = np.maximum(np.sum(p_fl, axis=1, keepdims=True), 1e-300)
    p_fin = p_fl / pf_sum

    wk = pk_sub["winner_k"]
    rw = pk_sub["row_w"]
    w_row = rw / max(float(np.sum(rw)), 1e-9)
    loss = -float(np.sum(w_row * np.log(np.maximum(p_fin[rows, wk], 1e-12))))

    dl_dpfl = np.where(live, (w_row / pf_sum[:, 0])[:, None], 0.0)
    dl_dpfl[rows, wk] -= w_row / np.maximum(p_fl[rows, wk], 1e-12)
    dl_dpseb = np.where(above_fl, dl_dpfl, 0.0)
    dot_ps = np.sum(p_seb * dl_dpseb, axis=1, keepdims=True)
    dl_dpraw = np.where(live & (p_raw > 1e-300), (dl_dpseb - dot_ps) / ps_sum, 0.0)
    dl_dmu = np.sum(dl_dpraw * (-(pdf_hi - pdf_lo) * inv_s), axis=1)
    dl_dsig = np.sum(dl_dpraw * (-(pdf_hi * z_hi - pdf_lo * z_lo)) * inv_s, axis=1)
    dl_dlk = np.where(in_box, dl_dsig * dsig_dlk, 0.0)

    grad = np.array([
        float(np.sum(dl_dmu * (pk_sub["rad_forcing"] * rem))),
        float(np.sum(dl_dlk)),
        float(np.sum(dl_dlk * rem)),
        float(np.sum(dl_dlk * (tau * rem))),
    ], dtype=float)
    loss += 0.5 * reg * float(np.dot(par4, par4))
    grad += reg * par4
    return loss, grad


def _fit_pooling_and_standalone_cal_v9(
    seb_preds: dict[tuple[str, str, int], dict[str, float]],
    p0_by_sd: dict[tuple[str, str], dict],
    geom_by_sd: dict[tuple[str, str], dict],
    ex_by_sd_H: dict[tuple[str, str, int], tuple[list[int], int, float]],
    m3_row_map: dict[tuple[str, str], dict],
    overlap_keys: list[tuple[str, str]],
    pool_cutoff_date: str,
    cg_by_st: dict[str, str],
) -> tuple[
    dict[str, list[float]],
    dict[str, dict[str, list[float]]],
    dict[str, dict[str, list[float]]],
    dict[str, list[float]],
    int,
]:
    """Fit 3-phase Tempered Bayes P0 pooling (13 params/phase) AND standalone
    pure-physical q_seb calibration (4 params/phase, zero P0 input), strictly on closed days < pool_cutoff_date.
    """
    _by_day, flat = v6_eval.build_by_day(
        seb_preds, p0_by_sd, geom_by_sd, ex_by_sd_H, m3_row_map, overlap_keys, cg_by_st
    )
    recs = [r for r in flat if r["day"] < pool_cutoff_date and r["winner_live_idx"] >= 0]
    pk_master = v6_eval.prepack_all_records(recs)
    B_np = pk_master["B_mat"]
    day_mask = np.ones(len(pk_master["tau"]), dtype=bool)

    bounds_pool = [
        (-6.0, 5.0), (-2.0, 8.0), (-4.0, 5.0), (-2.0, 4.0),
        (-1.0, 1.0), (-0.5, 3.0), (-0.5, 2.0),
        (-1.1, 0.85), (-0.85, 1.2), (-0.5, 1.5), (-0.2, 1.5),
        (0.0, 0.70),   # k_dis_cold >= 0
        (-6.0, 3.0),   # raw_lam -> lam_lin = 0.35 * sigmoid(raw_lam)
    ]
    bounds_seb_cal = [(-0.5, 2.0), (-0.85, 0.85), (-0.85, 1.0), (-0.85, 1.2)]

    all_cgs = sorted({cg_by_st.get(st, "UNKNOWN") for st, _ in overlap_keys if st in cg_by_st})
    fleet_out: dict[str, list[float]] = {}
    clim_out: dict[str, dict[str, list[float]]] = {cg: {} for cg in all_cgs}
    seb_cal_out: dict[str, list[float]] = {}

    for ph_idx, ph_key in enumerate(seb_p1.PHASE_KEYS):
        w_ph = B_np[:, ph_idx]
        m_ph = day_mask & (w_ph > 0.03)
        pk_fl = v6_eval.slice_pk(pk_master, m_ph, cont_cool=True, subint_pow=1, extra_w=w_ph)
        k0_init = -0.25 if ph_idx == 0 else (-0.45 if ph_idx == 1 else -0.85)
        x0 = np.array([-0.8, 1.5, 1.0, -0.1, 0.0, 0.5, 0.2, k0_init, 0.2, 0.2, 0.4, 0.10, -1.8], dtype=float)
        res_fl = minimize(
            v6_eval.eval_nll_13, x0, args=(pk_fl, None, 2e-4),
            method="L-BFGS-B", jac=True, bounds=bounds_pool, options={"maxiter": 75, "ftol": 1e-7},
        )
        eta_fl = res_fl.x.copy()
        fleet_out[ph_key] = [round(float(v), 6) for v in eta_fl[:seb_p1.N_POOL_PARAMS]]

        res_cal = minimize(
            _seb_only_nll_grad_4,
            np.array([0.0, -0.35, 0.10, 0.25], dtype=float),
            args=(pk_fl, 1e-3),
            method="L-BFGS-B",
            jac=True,
            bounds=bounds_seb_cal,
            options={"maxiter": 55, "ftol": 1e-7},
        )
        seb_cal_out[ph_key] = [round(float(v), 6) for v in res_cal.x[:seb_p1.N_SEB_CAL_PARAMS]]

        cgs_sub = pk_fl["cgs_np"]
        base_rw = pk_fl["row_w"]
        eta_cg_map: dict[str, np.ndarray] = {}
        for cg in all_cgs:
            cg_m = (cgs_sub == cg)
            eff_n = float(np.sum(base_rw[cg_m]))
            if eff_n < 150.0:
                eta_cg_map[cg] = eta_fl.copy()
            else:
                pk_cg = {**pk_fl, "row_w": base_rw * np.where(cg_m, 5.0, 1.0)}
                reg_eff = 1.5e-2 * min(2.0, max(0.5, 800.0 / eff_n))
                res_cg = minimize(
                    v6_eval.eval_nll_13, eta_fl.copy(), args=(pk_cg, eta_fl, reg_eff),
                    method="L-BFGS-B", jac=True, bounds=bounds_pool, options={"maxiter": 50, "ftol": 1e-7},
                )
                eta_cg_map[cg] = res_cg.x.copy()
            clim_out[cg][ph_key] = [round(float(v), 6) for v in eta_cg_map[cg][:seb_p1.N_POOL_PARAMS]]

    return fleet_out, clim_out, {}, seb_cal_out, len(recs)


def _fit_one_mode_worker(spec: tuple[str, bool, str, str, str]) -> tuple[str, dict[str, Any]]:
    mode_name, metar_only, physics_cutoff, pool_cutoff, stage_a_oof_cutoff = spec
    tm0 = time.time()
    panel_v7 = _FIT_G["panel_v7"]
    key_to_row = _FIT_G["key_to_row"]
    overlap_keys = _FIT_G["overlap_keys"]
    p0_by_sd = _FIT_G["p0_by_sd"]
    geom_by_sd = _FIT_G["geom_by_sd"]
    ex_by_sd_H = _FIT_G["ex_by_sd_H"]
    m3_row_map = _FIT_G["m3_row_map"]
    station_climate_groups = _FIT_G["station_climate_groups"]
    p5_init = _FIT_G["p5_init"]
    bounds_by_mode = _FIT_G.get("bounds_by_mode")
    bounds_v5 = bounds_by_mode[mode_name] if isinstance(bounds_by_mode, Mapping) else _FIT_G["bounds_v5"]

    # 1. Fit out-of-fold Stage-A (< stage_a_oof_cutoff, strictly before pooling window)
    #    so Stage-B pooling & standalone q_seb calibration learn scale on genuine OOS residuals.
    if stage_a_oof_cutoff < physics_cutoff:
        th_oof = _fit_stage_a_v9(
            panel_v7,
            cutoff_date=stage_a_oof_cutoff,
            metar_only=metar_only,
            p5_init=p5_init,
            bounds_v5=bounds_v5,
        )
        seb_preds_for_pool = _predict_seb_for_pooling_v9(
            panel_v7,
            theta_map=th_oof,
            overlap_keys=overlap_keys,
            key_to_row=key_to_row,
        )
    else:
        seb_preds_for_pool = {}

    # 2. Fit full closed-day Stage-A (< physics_cutoff) for live production serving.
    theta_map = _fit_stage_a_v9(
        panel_v7,
        cutoff_date=physics_cutoff,
        metar_only=metar_only,
        p5_init=p5_init,
        bounds_v5=bounds_v5,
    )
    if not seb_preds_for_pool:
        seb_preds_for_pool = _predict_seb_for_pooling_v9(
            panel_v7,
            theta_map=theta_map,
            overlap_keys=overlap_keys,
            key_to_row=key_to_row,
        )

    pool_fl, pool_cg, pool_ov, seb_cal, n_pool_rows = _fit_pooling_and_standalone_cal_v9(
        seb_preds_for_pool,
        p0_by_sd,
        geom_by_sd,
        ex_by_sd_H,
        m3_row_map,
        overlap_keys,
        pool_cutoff,
        station_climate_groups,
    )

    phys_ser: dict[str, list[float]] = {}
    all_vecs = []
    for (st, cool_flag), vec in sorted(theta_map.items()):
        sk = "cool" if cool_flag else "warm"
        phys_ser[f"{st}:{sk}"] = [round(float(v), 6) for v in vec]
        all_vecs.append(vec)
    fleet_vec = [round(float(v), 6) for v in np.mean(all_vecs, axis=0)]

    print(
        f"[INFO] Completed {mode_name} OOF(<{stage_a_oof_cutoff})->Pool+StandaloneCal + Live(<{physics_cutoff}) "
        f"v9 fit (n_pool_rows={n_pool_rows}, seb_cal={seb_cal}) in {time.time() - tm0:.1f}s",
        flush=True,
    )
    return mode_name, {
        "physics_fleet": fleet_vec,
        "physics_by_station_season": phys_ser,
        "seb_standalone_calibration": seb_cal,
        "pooling_stage_a_oof_cutoff": stage_a_oof_cutoff,
        "pooling_fleet": pool_fl,
        "pooling_climate_overrides": pool_cg,
        "pooling_station_overrides": pool_ov,
        "n_pooling_rows": n_pool_rows,
    }


def seal_v11_from_locked(
    *,
    stage_a_pkl: Path = DEFAULT_LOCKED_STAGE_A_PKL,
    stage_b_pkl: Path = DEFAULT_LOCKED_STAGE_B_PKL,
    out_path: Path = DEFAULT_OUT_V11,
    stage_a_cutoff: str = PRE_OVERLAP_CUTOFF,
    stage_b_window: str = "2026-09-23..2026-11-16",
    pool_cutoff: str = "2026-11-17",
    n_pooling_rows: int = 30958,
) -> dict[str, Any]:
    """Seal verified locked T8 Stage-A (`A2_TWO_STATE_MIXTURE`) + Stage-B (`S3_COND_M1_PRESERVE_P0_11`)
    weights into an immutable `seb_bayes_p1_artifact_v11` (`p0_seb_bayes_v11`) JSON artifact.

    Preserves full IEEE-754 float64 precision for `< 1e-9` bit-exact parity with research T8.
    Populates both `FULL_SAT` and `METAR_ONLY_NO_SAT` (satellite SWR phi[0,1] weights zeroed)
    with ZERO legacy station privileges, ZERO Stage-B meteorological features, and ZERO overrides.
    """
    t0 = time.time()
    if not stage_a_pkl.exists():
        raise FileNotFoundError(f"Locked Stage-A pkl missing: {stage_a_pkl}")
    if not stage_b_pkl.exists():
        raise FileNotFoundError(f"Locked Stage-B pkl missing: {stage_b_pkl}")

    stage_a_doc = pickle.loads(stage_a_pkl.read_bytes())
    stage_b_doc = pickle.loads(stage_b_pkl.read_bytes())
    if not isinstance(stage_a_doc, Mapping) or not isinstance(stage_b_doc, Mapping):
        raise RuntimeError("Locked Stage-A/B pickle payloads must be mappings")

    theta_a = stage_a_doc.get("theta_map")
    mix_a = np.asarray(stage_a_doc.get("mix_par"), dtype=float)
    theta_b = stage_b_doc.get("theta_map")
    mix_b = np.asarray(stage_b_doc.get("mix_par"), dtype=float)
    s_cal_arr = np.asarray(stage_b_doc.get("s_cal_oof_3"), dtype=float)
    s3_eta_arr = np.asarray(stage_b_doc.get("eta"), dtype=float)

    if not isinstance(theta_a, Mapping) or not theta_a:
        raise RuntimeError("Locked Stage-A theta_map missing or empty")
    if isinstance(theta_b, Mapping):
        if set(theta_a.keys()) != set(theta_b.keys()):
            raise RuntimeError("Stage-A and Stage-B theta_map key sets disagree")
        for k in theta_a:
            if not np.array_equal(np.asarray(theta_a[k], dtype=float), np.asarray(theta_b[k], dtype=float)):
                raise RuntimeError(f"Stage-A and Stage-B theta_map mismatch on key {k!r}")
    if mix_b.size > 0 and not np.array_equal(mix_a, mix_b):
        raise RuntimeError("Stage-A and Stage-B mix_par disagree")

    if mix_a.shape != (seb_p1.N_MIXTURE_PARAMS_V11,) or not np.all(np.isfinite(mix_a)):
        raise RuntimeError(f"Invalid mixture_params shape/values: {mix_a}")
    if s_cal_arr.shape != (seb_p1.N_SEB_SCAL_V11,) or not np.all(np.isfinite(s_cal_arr)):
        raise RuntimeError(f"Invalid s_cal_oof_3 shape/values: {s_cal_arr}")
    if s3_eta_arr.shape != (seb_p1.N_POOL_S3_V11,) or not np.all(np.isfinite(s3_eta_arr)):
        raise RuntimeError(f"Invalid pooling_s3_global shape/values: {s3_eta_arr}")

    theta_map: dict[tuple[str, bool], np.ndarray] = {}
    for (st_raw, cf_raw), vec_raw in theta_a.items():
        st = str(st_raw).strip().upper()
        cf = bool(cf_raw)
        vec = np.asarray(vec_raw, dtype=float)
        if vec.shape != (seb_p1.N_PHYSICS_PARAMS_V11,) or not np.all(np.isfinite(vec)):
            raise RuntimeError(f"Invalid 45-dim physics vector for {(st, cf)}: shape={vec.shape}")
        if float(np.max(np.abs(vec))) > 20.0:
            raise RuntimeError(f"Physics parameter boundary blowup detected for {(st, cf)}: max|v|={np.max(np.abs(vec))}")
        theta_map[(st, cf)] = vec.copy()

    for cf in (True, False):
        if ("KDEN", cf) not in theta_map and ("KBKF", cf) in theta_map:
            theta_map[("KDEN", cf)] = theta_map[("KBKF", cf)].copy()

    stations = sorted({st for st, _ in theta_map})
    for st in stations:
        if (st, True) not in theta_map or (st, False) not in theta_map:
            raise RuntimeError(f"Incomplete cool/warm pair for station {st}")

    atlas_doc = json.loads(ATLAS_PATH.read_text(encoding="utf-8"))
    atlas_body = {k: v for k, v in atlas_doc.items() if k != "content_sha256"}
    if content_sha256(atlas_body) != atlas_doc.get("content_sha256"):
        raise RuntimeError("Stage A climate-terrain atlas content_sha256 verification failed")
    clim_doc = json.loads(CLIM_8YR_PATH.read_text(encoding="utf-8"))
    clim_body = {k: v for k, v in clim_doc.items() if k != "content_sha256"}
    if content_sha256(clim_body) != clim_doc.get("content_sha256"):
        raise RuntimeError("Pre-2024 8yr hourly climatology content_sha256 verification failed")

    mix_list = [float(v) for v in mix_a]
    s_cal_list = [float(v) for v in s_cal_arr]
    s3_eta_list = [float(v) for v in s3_eta_arr]

    phys_full: dict[str, list[float]] = {}
    phys_metar: dict[str, list[float]] = {}
    full_vecs: list[np.ndarray] = []
    metar_vecs: list[np.ndarray] = []
    for (st, cf), vec in sorted(theta_map.items()):
        sk = f"{st}:{'cool' if cf else 'warm'}"
        phys_full[sk] = [float(v) for v in vec]
        full_vecs.append(vec)
        vec_m = vec.copy()
        # Zero satellite SWR operator weights phi[0] (pers_acc*act) and phi[1] (sw_ratio_anom*act)
        vec_m[4] = 0.0
        vec_m[5] = 0.0
        phys_metar[sk] = [float(v) for v in vec_m]
        metar_vecs.append(vec_m)

    fleet_full = [float(v) for v in np.mean(full_vecs, axis=0)]
    fleet_metar = [float(v) for v in np.mean(metar_vecs, axis=0)]
    fleet_metar[4] = 0.0
    fleet_metar[5] = 0.0

    modes_doc = {
        "FULL_SAT": {
            "physics_fleet": fleet_full,
            "physics_by_station_season": phys_full,
            "mixture_params": mix_list,
            "s_cal_oof_3": s_cal_list,
            "pooling_s3_global": s3_eta_list,
            "n_pooling_rows": int(n_pooling_rows),
            "stage_a_train_cutoff": stage_a_cutoff,
            "stage_b_train_window": stage_b_window,
        },
        "METAR_ONLY_NO_SAT": {
            "physics_fleet": fleet_metar,
            "physics_by_station_season": phys_metar,
            "mixture_params": list(mix_list),
            "s_cal_oof_3": list(s_cal_list),
            "pooling_s3_global": list(s3_eta_list),
            "n_pooling_rows": int(n_pooling_rows),
            "stage_a_train_cutoff": stage_a_cutoff,
            "stage_b_train_window": stage_b_window,
            "sat_phi_indices_zeroed": [0, 1],
        },
    }

    raw_doc = {
        "schema": seb_p1.ARTIFACT_SCHEMA_V11,
        "posterior_version": seb_p1.POSTERIOR_VERSION_V11,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "physics_train_cutoff": stage_a_cutoff,
        "stage_a_oof_pool_cutoff": stage_a_cutoff,
        "pool_train_window": stage_b_window,
        "pool_train_cutoff": pool_cutoff,
        "climate_atlas_content_sha256": str(atlas_doc["content_sha256"]),
        "clim_8yr_content_sha256": str(clim_doc["content_sha256"]),
        "n_physics_params": seb_p1.N_PHYSICS_PARAMS_V11,
        "n_mean_flux": seb_p1.N_MEAN_FLUX_V11,
        "n_scale_feat": seb_p1.N_SCALE_FEAT,
        "n_mixture_params": seb_p1.N_MIXTURE_PARAMS_V11,
        "n_seb_scal_params": seb_p1.N_SEB_SCAL_V11,
        "n_pool_params": seb_p1.N_POOL_S3_V11,
        "n_rho_gearbox_params": 0,
        "southern_hemisphere_stations": sorted(seb_p1.SOUTHERN_HEMISPHERE_STATIONS),
        "v11_architecture": {
            "stage_a_variant": "A2_TWO_STATE_MIXTURE",
            "stage_b_variant": "S3_COND_M1_PRESERVE_P0_11",
            "stage_a_frozen_cutoff": stage_a_cutoff,
            "stage_b_oof_window": stage_b_window,
            "zero_stage_b_meteorological_features": True,
            "zero_climate_or_station_overrides": True,
            "zero_station_eb_privilege": True,
            "zero_014_magic_peak_bias": True,
            "single_canonical_pseb": True,
            "metar_16cat_orthogonal_channels": ["phi_entrain", "phi_adv_syn", "phi_now"],
            "sub_degree_tdev_01_c": True,
            "source_stage_a_pkl": stage_a_pkl.name,
            "source_stage_b_pkl": stage_b_pkl.name,
        },
        "charter240_benchmark": {
            "gate1_eval_window": "2026-10-08..2026-11-16",
            "gate1_n_station_hours": 22772,
            "gate1_p1_ls": 0.65914,
            "gate1_p1_crps": 0.22851,
            "gate1_p1_hit_pct": 71.72,
            "gate1_p1_cld_dls_vs_v9": -0.00093,
            "gate1_pseb_ls": 0.68318,
            "gate1_pseb_dls_vs_v9": -0.00209,
            "gate1_pseb_cld_dls_vs_v9": -0.01109,
            "gate1_gate_240_pass": True,
            "gate2_34d_clob_window": "2026-10-08..2026-11-10",
            "gate2_34d_all_orders": 531,
            "gate2_34d_all_pnl_usdc": 409.10,
            "gate2_34d_all_roi_pct": 37.52,
            "gate2_34d_lane_a_pnl_usdc": 174.51,
            "gate2_34d_lane_a_roi_pct": 80.98,
            "gate2_34d_seb_pnl_usdc": 233.12,
            "gate2_34d_seb_roi_pct": 27.87,
            "gate3_dec_10d_blind_window": "2026-12-01..2026-12-10",
            "gate3_dec_10d_n_rows": 4599,
            "gate3_dec_10d_p1_ls": 0.63726,
            "gate3_dec_10d_pseb_ls": 0.65948,
            "gate3_dec_10d_lock_gap_pp": 0.07,
            "gate3_dec_10d_clob_orders": 84,
            "gate3_dec_10d_clob_pnl_usdc": 95.35,
            "gate3_dec_10d_clob_roi_pct": 56.75,
        },
        "modes": modes_doc,
    }
    sealed_doc = {**raw_doc, "content_sha256": content_sha256(raw_doc)}
    seb_p1.validate_artifact(sealed_doc)

    _atomic_write_json(out_path, sealed_doc)
    reloaded = json.loads(out_path.read_text(encoding="utf-8"))
    seb_p1.validate_artifact(reloaded, expected_sha256=sealed_doc["content_sha256"])

    lam_lin = 0.35 * float(expit(s3_eta_list[10]))
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, "
        f"posterior_version={sealed_doc['posterior_version']}, "
        f"station_seasons={len(phys_full)}, stations={len(stations)}, "
        f"lam_lin={lam_lin:.6f}, sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc



def seal_v12_artifact(
    *,
    full_sat_fit: Mapping[str, Any],
    metar_only_fit: Mapping[str, Any],
    out_path: Path = DEFAULT_OUT_V12,
    stage_a_cutoff: str = "2026-10-08",
    stage_b_window: str = "2026-09-23..2026-10-07",
    pool_cutoff: str = "2026-10-08",
    n_pooling_rows_full: int = 8190,
    n_pooling_rows_metar: int = 8190,
) -> dict[str, Any]:
    """Seal verified dual-mode P7_V12_FINAL (`FULL_SAT` + `METAR_ONLY_NO_SAT`) into an immutable
    `seb_bayes_p1_artifact_v12` (`p0_seb_bayes_v12`) JSON artifact without touching `v11`.
    """
    t0 = time.time()
    atlas_doc = json.loads(ATLAS_PATH.read_text(encoding="utf-8"))
    atlas_body = {k: v for k, v in atlas_doc.items() if k != "content_sha256"}
    if content_sha256(atlas_body) != atlas_doc.get("content_sha256"):
        raise RuntimeError("Stage A climate-terrain atlas content_sha256 verification failed")
    clim_doc = json.loads(CLIM_8YR_PATH.read_text(encoding="utf-8"))
    clim_body = {k: v for k, v in clim_doc.items() if k != "content_sha256"}
    if content_sha256(clim_body) != clim_doc.get("content_sha256"):
        raise RuntimeError("Pre-2024 8yr hourly climatology content_sha256 verification failed")

    def _pack_mode(fit_doc: Mapping[str, Any], *, zero_sat: bool, n_pool: int) -> dict[str, Any]:
        theta_raw = fit_doc.get("theta_map")
        mix_arr = np.asarray(fit_doc.get("mix_par"), dtype=float)
        s_cal_arr = np.asarray(fit_doc.get("s_cal"), dtype=float)
        eta_arr = np.asarray(fit_doc.get("eta"), dtype=float)
        th_fl = np.asarray(fit_doc.get("th_fl"), dtype=float)

        if not isinstance(theta_raw, Mapping) or not theta_raw:
            raise RuntimeError("v12 mode theta_map missing or empty")
        if mix_arr.shape != (seb_p1.N_MIXTURE_PARAMS_V11,) or not np.all(np.isfinite(mix_arr)):
            raise RuntimeError(f"Invalid v12 mixture_params: {mix_arr}")
        if s_cal_arr.shape != (seb_p1.N_SEB_SCAL_V11,) or not np.all(np.isfinite(s_cal_arr)):
            raise RuntimeError(f"Invalid v12 s_cal_oof_3: {s_cal_arr}")
        if eta_arr.shape != (seb_p1.N_POOL_S3_V11,) or not np.all(np.isfinite(eta_arr)):
            raise RuntimeError(f"Invalid v12 pooling_s3_global: {eta_arr}")
        if th_fl.shape != (seb_p1.N_PHYSICS_PARAMS_V12,) or not np.all(np.isfinite(th_fl)):
            raise RuntimeError(f"Invalid v12 physics_fleet shape: {th_fl.shape}")

        theta_map: dict[tuple[str, bool], np.ndarray] = {}
        for (st_raw, cf_raw), vec_raw in theta_raw.items():
            st = str(st_raw).strip().upper()
            cf = bool(cf_raw)
            vec = np.asarray(vec_raw, dtype=float).copy()
            if vec.shape != (seb_p1.N_PHYSICS_PARAMS_V12,) or not np.all(np.isfinite(vec)):
                raise RuntimeError(f"Invalid 49-dim v12 physics vector for {(st, cf)}: shape={vec.shape}")
            if float(np.max(np.abs(vec))) > 20.0:
                raise RuntimeError(f"v12 physics parameter blowup for {(st, cf)}: max|v|={np.max(np.abs(vec))}")
            if zero_sat:
                vec[4] = 0.0
                vec[5] = 0.0
            theta_map[(st, cf)] = vec

        for cf in (True, False):
            if ("KDEN", cf) not in theta_map and ("KBKF", cf) in theta_map:
                theta_map[("KDEN", cf)] = theta_map[("KBKF", cf)].copy()

        stations = sorted({st for st, _ in theta_map})
        for st in stations:
            if (st, True) not in theta_map or (st, False) not in theta_map:
                raise RuntimeError(f"Incomplete cool/warm pair for station {st}")

        phys_out: dict[str, list[float]] = {}
        for (st, cf), vec in sorted(theta_map.items()):
            phys_out[f"{st}:{'cool' if cf else 'warm'}"] = [float(v) for v in vec]
        fleet_out = th_fl.copy()
        if zero_sat:
            fleet_out[4] = 0.0
            fleet_out[5] = 0.0

        mode_payload: dict[str, Any] = {
            "physics_fleet": [float(v) for v in fleet_out],
            "physics_by_station_season": phys_out,
            "mixture_params": [float(v) for v in mix_arr],
            "s_cal_oof_3": [float(v) for v in s_cal_arr],
            "pooling_s3_global": [float(v) for v in eta_arr],
            "n_pooling_rows": int(n_pool),
            "stage_a_train_cutoff": stage_a_cutoff,
            "stage_b_train_window": stage_b_window,
        }
        if zero_sat:
            mode_payload["sat_phi_indices_zeroed"] = [0, 1]
        return mode_payload

    modes_doc = {
        "FULL_SAT": _pack_mode(full_sat_fit, zero_sat=False, n_pool=n_pooling_rows_full),
        "METAR_ONLY_NO_SAT": _pack_mode(metar_only_fit, zero_sat=True, n_pool=n_pooling_rows_metar),
    }

    raw_doc = {
        "schema": seb_p1.ARTIFACT_SCHEMA_V12,
        "posterior_version": seb_p1.POSTERIOR_VERSION_V12,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "physics_train_cutoff": stage_a_cutoff,
        "stage_a_oof_pool_cutoff": "2026-09-23",
        "pool_train_window": stage_b_window,
        "pool_train_cutoff": pool_cutoff,
        "climate_atlas_content_sha256": str(atlas_doc["content_sha256"]),
        "clim_8yr_content_sha256": str(clim_doc["content_sha256"]),
        "n_physics_params": seb_p1.N_PHYSICS_PARAMS_V12,
        "n_mean_flux": seb_p1.N_MEAN_FLUX_V12,
        "n_scale_feat": seb_p1.N_SCALE_FEAT_V12,
        "n_mixture_params": seb_p1.N_MIXTURE_PARAMS_V11,
        "n_seb_scal_params": seb_p1.N_SEB_SCAL_V11,
        "n_pool_params": seb_p1.N_POOL_S3_V11,
        "n_rho_gearbox_params": 0,
        "a2floor_params": {
            "eps_tail": seb_p1.P12_EPS_TAIL,
            "sigma_tail_c": seb_p1.P12_SIGMA_TAIL_C,
            "nu_tail": seb_p1.P12_NU_TAIL,
        },
        "southern_hemisphere_stations": sorted(seb_p1.SOUTHERN_HEMISPHERE_STATIONS),
        "v12_architecture": {
            "stage_a_variant": "P7_V12_FINAL_A2_TWO_STATE_MIXTURE_A2FLOOR",
            "stage_b_variant": "S3_COND_M1_PRESERVE_P0_11_L2_ANCHORED",
            "stage_a_frozen_cutoff": stage_a_cutoff,
            "stage_b_oof_window": stage_b_window,
            "zero_stage_b_meteorological_features": True,
            "zero_climate_or_station_overrides": True,
            "zero_station_eb_privilege": True,
            "zero_014_magic_peak_bias": True,
            "single_canonical_pseb": True,
            "peak_hour_channels": ["post_pk_adv", "thermal_exh"],
            "morning_isolated_tau_24h": True,
            "dual_mode_dedicated_fit": True,
        },
        "modes": modes_doc,
    }
    sealed_doc = {**raw_doc, "content_sha256": content_sha256(raw_doc)}
    seb_p1.validate_artifact(sealed_doc)
    _atomic_write_json(out_path, sealed_doc)
    reloaded = json.loads(out_path.read_text(encoding="utf-8"))
    seb_p1.validate_artifact(reloaded, expected_sha256=sealed_doc["content_sha256"])
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, "
        f"posterior_version={sealed_doc['posterior_version']}, "
        f"sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc



DEFAULT_OUT_V15 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v15.json"
DEFAULT_V15_BASE = ROOT / "config" / "artifacts" / "p0_seb_bayes_v14.json"
DEFAULT_OUT_V16 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v16.json"
DEFAULT_V16_BASE = DEFAULT_OUT_V15
DEFAULT_OUT_V17 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v17.json"
DEFAULT_V17_BASE = DEFAULT_OUT_V16
DEFAULT_OUT_V18 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v18.json"
DEFAULT_V18_BASE = DEFAULT_OUT_V17
DEFAULT_OUT_V19 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v19.json"
DEFAULT_V19_BASE = DEFAULT_OUT_V18
V19_DEFAULT_MODEL = (
    "COMBO:A1_P10_DROP+A2_P7_P8_P28_LOCK+A3_P13_LOCK+A4_P14_DROP"
    "+B1_P21_DROP+B3_P24_ATOMIC+C2_P3_VIS_ONLY+C3_P11_CLEAR_ONLY"
    "+C4_P4_RAIN_FRAC+C5_P26_CB_ONLY"
)
DEFAULT_OUT_V20 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v20.json"
DEFAULT_V20_BASE = DEFAULT_OUT_V19
V20_DEFAULT_MODEL = "COMBO:D1c_P19_SQ_OVC+D2a_P9_BIDIR_DEW+D3a_P12_COOL_ONLY"
DEFAULT_OUT_V21 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v21.json"
DEFAULT_V21_BASE = DEFAULT_OUT_V20
V21_DEFAULT_MODEL = "E2d_ADV_COLDPAD"
DEFAULT_OUT_V22 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v22.json"
DEFAULT_OUT_V23 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v23.json"
DEFAULT_OUT_V24 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v24.json"
DEFAULT_OUT_V25 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v25.json"
DEFAULT_OUT_V26 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v26.json"
DEFAULT_OUT_V27 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v27.json"
DEFAULT_OUT_V28 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v28.json"
DEFAULT_OUT_V29 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v29.json"
DEFAULT_OUT_V30 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v30.json"
DEFAULT_OUT_V31 = ROOT / "config" / "artifacts" / "p0_seb_bayes_v31.json"
DEFAULT_V22_BASE = DEFAULT_OUT_V21
V22_DEFAULT_MODEL = "V22_W1_ZERO_COMP"


def count_v22_mean_sign_violations(
    doc: Mapping[str, Any],
    *,
    dual_mode_v22: bool = False,
) -> int:
    """Number of mean theta values outside the v22 complete 29-slot monotonic sign bounds."""
    return len(seb_p1.v22_mean_sign_violations(doc, dual_mode_v22=dual_mode_v22))


def count_v22_scale_sign_violations(
    doc: Mapping[str, Any],
    *,
    modes: Sequence[str] | None = None,
) -> int:
    """Number of scale weights outside V22_SCALE_SIGN_BOUNDS, nonzero retired [3,10], or non-pooled nu."""
    return len(seb_p1.v22_scale_sign_violations(doc, modes=modes))


def count_v29_scale_sign_violations(
    doc: Mapping[str, Any],
    *,
    modes: Sequence[str] | None = None,
) -> int:
    """Number of scale weights outside V29_SCALE_SIGN_BOUNDS (incl. xsc[6,7]>=0, retired [3,10,14]==0) or non-pooled nu."""
    fn = getattr(seb_p1, "v29_scale_sign_violations", None)
    if callable(fn):
        return len(fn(doc, modes=modes))
    bad = list(seb_p1.v22_scale_sign_violations(doc, modes=modes))
    modes_doc = doc.get("modes") if isinstance(doc, Mapping) else None
    if not isinstance(modes_doc, Mapping):
        return max(1, len(bad))
    target_modes = ("FULL_SAT",) if modes is None else tuple(sorted(set(modes)))
    for mode_name in target_modes:
        m = modes_doc.get(mode_name)
        if not isinstance(m, Mapping):
            continue
        vecs: list[tuple[str, Any]] = [("fleet", m.get("physics_fleet"))]
        phys = m.get("physics_by_station_season")
        if isinstance(phys, Mapping):
            vecs.extend(sorted(phys.items()))
        for key, vec in vecs:
            if not isinstance(vec, Sequence) or isinstance(vec, (str, bytes)) or len(vec) < 49:
                continue
            for k_idx, (lo, hi) in seb_p1.V29_SCALE_SIGN_BOUNDS.items():
                val = float(vec[33 + k_idx])
                if lo is not None and val < lo:
                    bad.append(f"{mode_name}:{key}:xsc[{k_idx}]={val:.6f}<{lo}")
                if hi is not None and val > hi:
                    bad.append(f"{mode_name}:{key}:xsc[{k_idx}]={val:.6f}>{hi}")
    return len(bad)


def count_stage_a_dual_mode_sign_violations(
    doc: Mapping[str, Any],
    *,
    modes: Sequence[str] = ("FULL_SAT", "METAR_ONLY_NO_SAT"),
) -> int:
    """Total Stage-A monotonic violations across FULL_SAT + METAR_ONLY_NO_SAT (a1, mean, scale, mixture)."""
    return len(seb_p1.stage_a_dual_mode_sign_violations(doc, modes=modes))


def count_v19_sign_violations(doc: Mapping[str, Any]) -> int:
    """Number of theta values outside the v19 complete 29-slot monotonic sign bounds."""
    return len(seb_p1.v19_sign_violations(doc))


def count_v15_sign_violations(doc: Mapping[str, Any]) -> int:
    """Number of theta values outside the v15 thermodynamic sign bounds (fleet + all station-seasons)."""
    return len(seb_p1.v15_sign_violations(doc))


def seal_v15_artifact(
    *,
    fits_pkl: Path,
    stage_b_json: Path,
    model_name: str = "Exp-A1",
    base_artifact_path: Path = DEFAULT_V15_BASE,
    out_path: Path = DEFAULT_OUT_V15,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v15` (Exp-A1) from the dual-mode two-level L-BFGS-B sign-bounded fits.

    The v14 sealed document is the structural base (continuous clock, A2FLOOR, M4 kappa, atlas/clim
    pins); only the fitted Stage-A physics, A2 mixture, s_cal and Stage-B S3 vectors are replaced,
    rounded exactly as in the strict-as-of CLOB replay. Hard gate: zero sign violations before writing.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(json.loads(Path(base_artifact_path).read_text(encoding="utf-8")))
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V14:
        raise RuntimeError(f"v15 base must be a sealed v14 artifact, got {base.get('schema')}")
    fits = pickle.loads(Path(fits_pkl).read_bytes())
    stage_b = json.loads(Path(stage_b_json).read_text(encoding="utf-8"))["stage_b_eta"]
    doc = json.loads(json.dumps({k: v for k, v in base.items() if k not in ("content_sha256", "v14_architecture")}))

    def _r8(seq: Any) -> list[float]:
        arr = np.asarray(seq, dtype=float)
        if not np.all(np.isfinite(arr)):
            raise RuntimeError("v15 non-finite fitted parameter")
        return [round(float(x), 8) for x in arr]

    for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        fobj = fits[f"{mode}__{model_name}_PRE1008"]
        md = doc["modes"][mode]
        md["physics_fleet"] = _r8(fobj["th_fl"])
        phys = {f"{st}:{'cool' if bool(cf) else 'warm'}": _r8(vec) for (st, cf), vec in sorted(fobj["theta_map"].items())}
        for st in sorted({k.split(":")[0] for k in phys}):
            if f"{st}:cool" not in phys or f"{st}:warm" not in phys:
                raise RuntimeError(f"v15 incomplete cool/warm pair for {st}")
        md["physics_by_station_season"] = phys
        md["mixture_params"] = _r8(fobj["mix_par"])
        md["s_cal_oof_3"] = _r8(fobj["s_cal"])
        md["pooling_s3_global"] = _r8(stage_b[mode][model_name])
        if mode == "METAR_ONLY_NO_SAT":
            md["sat_phi_indices_zeroed"] = [0, 1]

    doc.update({
        "schema": seb_p1.ARTIFACT_SCHEMA_V15,
        "posterior_version": seb_p1.POSTERIOR_VERSION_V15,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "retired_mean_slots": list(seb_p1.V15_RETIRED_MEAN_SLOTS),
        "theta_sign_bounds": {str(j): [lo, hi] for j, (lo, hi) in sorted(seb_p1.V15_THETA_SIGN_BOUNDS.items())},
        "v15_architecture": {
            "base": f"p0_seb_bayes_v14 ({base['content_sha256']})",
            "candidate": model_name,
            "stage_a_fit": "two-level L-BFGS-B (physics_fleet -> 7 archetypes -> 98 station-seasons) with 21 hard thermodynamic sign bounds",
            "phi6_foehn_warm": "configured downslope-foehn / warm-offshore sectors only; global (135,225)/(315,45) default warm-sector fallback removed",
            "retired_slots_frozen_in_place": "phi[15], phi[17], phi[23] zeroed at fixed indices (29-dim layout unchanged)",
            "stage_b": "S3_COND_M1_PRESERVE_P0_11 refit on 2026-09-23..2026-10-07 OOF",
            "four_gate_report": four_gate_report,
        },
    })

    sign_violations = count_v15_sign_violations(doc)
    if sign_violations != 0:
        raise RuntimeError(f"v15 sign gate failed: {sign_violations} violations {seb_p1.v15_sign_violations(doc)[:5]}")
    assert sign_violations == 0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(reloaded, expected_sha256=sealed_doc["content_sha256"])
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, sign_violations=0, "
        f"sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc



def seal_v16_artifact(
    *,
    fits_pkl: Path,
    stage_b_json: Path,
    model_name: str = "S2a_ADV_CAP",
    base_artifact_path: Path = DEFAULT_V16_BASE,
    out_path: Path = DEFAULT_OUT_V16,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v16` (S2a_ADV_CAP) from same-source two-level L-BFGS-B sign-bounded fits.

    The v15 sealed document is the structural base (29-dim layout, retired slots 15/17/23 frozen in
    place, phi[6] configured warm sectors only, continuous clock, A2FLOOR, M4 kappa); Stage-A physics,
    A2 mixture, s_cal and Stage-B S3 vectors are replaced with the same-source S2a_ADV_CAP refit
    (Bug A phi[25] fix + Bug B om_temp_c fix + phi[20] low-cloud/inversion warm-advection capping).
    Hard gate: zero thermodynamic sign violations before writing.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(json.loads(Path(base_artifact_path).read_text(encoding="utf-8")))
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V15:
        raise RuntimeError(f"v16 base must be a sealed v15 artifact, got {base.get('schema')}")
    fits = pickle.loads(Path(fits_pkl).read_bytes())
    stage_b = json.loads(Path(stage_b_json).read_text(encoding="utf-8"))["stage_b_eta"]
    doc = json.loads(json.dumps({k: v for k, v in base.items() if k not in ("content_sha256", "v15_architecture")}))

    def _r8(seq: Any) -> list[float]:
        arr = np.asarray(seq, dtype=float)
        if not np.all(np.isfinite(arr)):
            raise RuntimeError("v16 non-finite fitted parameter")
        return [round(float(x), 8) for x in arr]

    for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        fobj = fits[f"{mode}__{model_name}_PRE1008"]
        md = doc["modes"][mode]
        md["physics_fleet"] = _r8(fobj["th_fl"])
        phys = {f"{st}:{'cool' if bool(cf) else 'warm'}": _r8(vec) for (st, cf), vec in sorted(fobj["theta_map"].items())}
        for st in sorted({k.split(":")[0] for k in phys}):
            if f"{st}:cool" not in phys or f"{st}:warm" not in phys:
                raise RuntimeError(f"v16 incomplete cool/warm pair for {st}")
        md["physics_by_station_season"] = phys
        md["mixture_params"] = _r8(fobj["mix_par"])
        md["s_cal_oof_3"] = _r8(fobj["s_cal"])
        md["pooling_s3_global"] = _r8(stage_b[mode][model_name])
        if mode == "METAR_ONLY_NO_SAT":
            md["sat_phi_indices_zeroed"] = [0, 1]

    doc.update({
        "schema": seb_p1.ARTIFACT_SCHEMA_V16,
        "posterior_version": seb_p1.POSTERIOR_VERSION_V16,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "retired_mean_slots": list(seb_p1.V15_RETIRED_MEAN_SLOTS),
        "theta_sign_bounds": {str(j): [lo, hi] for j, (lo, hi) in sorted(seb_p1.V15_THETA_SIGN_BOUNDS.items())},
        "v16_architecture": {
            "base": f"p0_seb_bayes_v15 ({base['content_sha256']})",
            "candidate": model_name,
            "same_source_fixes": (
                "Bug A: phi[25] reads uncapped ua_adv_raw/phi_24[20] instead of phi_24[21] (retired phi_24[23] excluded); "
                "Bug B: phi[9] dd_fc uses same-source om_temp_c - fc_dew in NATIVE mode; "
                "Stage-A/B refit on aligned phi[12,14] daytime cooling + smooth 2C gate and fixed phi[25,26] r_rem scaling"
            ),
            "phi20_warm_adv_cap": "continuous low-cloud & shallow-inversion capping on warm upper-air advection: (1 - 0.75 * lo_c**1.2) * exp(-0.65 * max(0, s_inv_raw))",
            "stage_a_fit": "two-level L-BFGS-B (physics_fleet -> 7 archetypes -> 98 station-seasons) with 21 hard thermodynamic sign bounds",
            "retired_slots_frozen_in_place": "phi[15], phi[17], phi[23] zeroed at fixed indices (29-dim layout unchanged)",
            "stage_b": "S3_COND_M1_PRESERVE_P0_11 refit on 2026-09-23..2026-10-07 same-source OOF",
            "four_gate_report": four_gate_report,
        },
    })

    sign_violations = count_v15_sign_violations(doc)
    if sign_violations != 0:
        raise RuntimeError(f"v16 sign gate failed: {sign_violations} violations {seb_p1.v15_sign_violations(doc)[:5]}")
    assert sign_violations == 0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(reloaded, expected_sha256=sealed_doc["content_sha256"])
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, sign_violations=0, "
        f"sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc



def seal_v17_artifact(
    *,
    fits_pkl: Path,
    model_name: str = "V17_BASE",
    base_artifact_path: Path = DEFAULT_V17_BASE,
    out_path: Path = DEFAULT_OUT_V17,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v17` (V17_BASE Stage-A + frozen v16 Stage-B).

    Replaces FULL_SAT Stage-A physics, mixture_params, and s_cal_oof_3 with the 2-year 424,650-row
    full production `build_live_seb_state()` same-source refit while freezing v16 Stage-B
    `pooling_s3_global` (avoiding 15-day Stage-B refit variance) and keeping v16's validated
    0-violation METAR_ONLY_NO_SAT block intact. Hard gate: zero sign violations before writing.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(json.loads(Path(base_artifact_path).read_text(encoding="utf-8")))
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V16:
        raise RuntimeError(f"v17 base must be a sealed v16 artifact, got {base.get('schema')}")
    fits = pickle.loads(Path(fits_pkl).read_bytes())
    doc = json.loads(json.dumps({k: v for k, v in base.items() if k not in ("content_sha256", "v16_architecture")}))

    def _r8(seq: Any) -> list[float]:
        arr = np.asarray(seq, dtype=float)
        if not np.all(np.isfinite(arr)):
            raise RuntimeError("v17 non-finite fitted parameter")
        return [round(float(x), 8) for x in arr]

    fobj = fits[f"FULL_SAT__{model_name}_PRE1008"]
    md = doc["modes"]["FULL_SAT"]
    md["physics_fleet"] = _r8(fobj["th_fl"])
    phys = {f"{st}:{'cool' if bool(cf) else 'warm'}": _r8(vec) for (st, cf), vec in sorted(fobj["theta_map"].items())}
    for st in sorted({k.split(":")[0] for k in phys}):
        if f"{st}:cool" not in phys or f"{st}:warm" not in phys:
            raise RuntimeError(f"v17 incomplete cool/warm pair for {st}")
    md["physics_by_station_season"] = phys
    md["mixture_params"] = _r8(fobj["mix_par"])
    md["s_cal_oof_3"] = _r8(fobj["s_cal"])
    # Stage-B `pooling_s3_global` intentionally frozen at sealed v16 values (eliminating 15d OOF variance).

    doc.update({
        "schema": seb_p1.ARTIFACT_SCHEMA_V17,
        "posterior_version": seb_p1.POSTERIOR_VERSION_V17,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "retired_mean_slots": list(seb_p1.V15_RETIRED_MEAN_SLOTS),
        "theta_sign_bounds": {str(j): [lo, hi] for j, (lo, hi) in sorted(seb_p1.V15_THETA_SIGN_BOUNDS.items())},
        "v17_architecture": {
            "base": f"p0_seb_bayes_v16 ({base['content_sha256']})",
            "candidate": f"{model_name}_FROZEN_V16_STAGE_B",
            "panel": "2-year 48-station full build_live_seb_state() same-source rebuild (424,650/430,950 = 98.54%, zero phi[24]/phi[0,1]/phi[12,14]/phi[22] split)",
            "stage_a_fit": "two-level L-BFGS-B (physics_fleet -> 7 archetypes -> 98 station-seasons) with 21 hard thermodynamic sign bounds, 0 extra DOF",
            "retired_slots_frozen_in_place": "phi[15], phi[17], phi[23] zeroed at fixed indices (29-dim layout unchanged)",
            "stage_b": "S3_COND_M1_PRESERVE_P0_11 frozen from sealed p0_seb_bayes_v16",
            "four_gate_report": four_gate_report,
        },
    })

    sign_violations = count_v15_sign_violations(doc)
    if sign_violations != 0:
        raise RuntimeError(f"v17 sign gate failed: {sign_violations} violations {seb_p1.v15_sign_violations(doc)[:5]}")
    assert sign_violations == 0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(reloaded, expected_sha256=sealed_doc["content_sha256"])
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, sign_violations=0, "
        f"sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc



def seal_v18_artifact(
    *,
    fits_pkl: Path,
    model_name: str = "COMBO:P2_DROP+P25_DROP",
    base_artifact_path: Path = DEFAULT_V18_BASE,
    out_path: Path = DEFAULT_OUT_V18,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v18` (COMBO:P2_DROP+P25_DROP Stage-A + frozen v16/v17 Stage-B).

    Retires mismatched `phi[2]` (cloud_surplus) and double-counted inverted-sign `phi[25]` (phi_adv_syn)
    in place on FULL_SAT (-196 DOF, 29-dim layout unchanged) while freezing Stage-B `pooling_s3_global`
    and keeping the validated 0-violation METAR_ONLY_NO_SAT carry-forward block intact.
    Hard gate: zero sign violations and all retired FULL_SAT slots (2, 15, 17, 23, 25) strictly 0.0.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(json.loads(Path(base_artifact_path).read_text(encoding="utf-8")))
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V17:
        raise RuntimeError(f"v18 base must be a sealed v17 artifact, got {base.get('schema')}")
    fits = pickle.loads(Path(fits_pkl).read_bytes())
    doc = json.loads(json.dumps({k: v for k, v in base.items() if k not in ("content_sha256", "v17_architecture")}))

    def _r8(seq: Any) -> list[float]:
        arr = np.asarray(seq, dtype=float)
        if not np.all(np.isfinite(arr)):
            raise RuntimeError("v18 non-finite fitted parameter")
        return [round(float(x), 8) for x in arr]

    fobj = fits[f"FULL_SAT__{model_name}_PRE1008"]
    md = doc["modes"]["FULL_SAT"]
    md["physics_fleet"] = _r8(fobj["th_fl"])
    phys = {f"{st}:{'cool' if bool(cf) else 'warm'}": _r8(vec) for (st, cf), vec in sorted(fobj["theta_map"].items())}
    for st in sorted({k.split(":")[0] for k in phys}):
        if f"{st}:cool" not in phys or f"{st}:warm" not in phys:
            raise RuntimeError(f"v18 incomplete cool/warm pair for {st}")
    md["physics_by_station_season"] = phys
    md["mixture_params"] = _r8(fobj["mix_par"])
    md["s_cal_oof_3"] = _r8(fobj["s_cal"])
    # Stage-B `pooling_s3_global` intentionally frozen at sealed v16/v17 values.

    doc.update({
        "schema": seb_p1.ARTIFACT_SCHEMA_V18,
        "posterior_version": seb_p1.POSTERIOR_VERSION_V18,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "retired_mean_slots": list(seb_p1.V18_RETIRED_MEAN_SLOTS),
        "theta_sign_bounds": {str(j): [lo, hi] for j, (lo, hi) in sorted(seb_p1.V15_THETA_SIGN_BOUNDS.items())},
        "v18_architecture": {
            "base": f"p0_seb_bayes_v17 ({base['content_sha256']})",
            "candidate": f"{model_name}_FROZEN_V17_STAGE_B",
            "panel": "2-year 48-station full build_live_seb_state() same-source panel (424,650 rows, PRE1008)",
            "stage_a_fit": "two-level L-BFGS-B (physics_fleet -> 7 archetypes -> 98 station-seasons) with hard thermodynamic sign bounds, -196 DOF vs v17",
            "retired_slots_frozen_in_place": "FULL_SAT retires phi[2] (mismatched cloud_surplus) and phi[25] (double-counted inverted phi_adv_syn) alongside v15 phi[15,17,23] at fixed indices (29-dim layout unchanged)",
            "stage_b": "S3_COND_M1_PRESERVE_P0_11 frozen from sealed p0_seb_bayes_v16/v17",
            "four_gate_report": four_gate_report,
        },
    })

    sign_violations = count_v15_sign_violations(doc)
    if sign_violations != 0:
        raise RuntimeError(f"v18 sign gate failed: {sign_violations} violations {seb_p1.v15_sign_violations(doc)[:5]}")
    assert sign_violations == 0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(reloaded, expected_sha256=sealed_doc["content_sha256"])
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, sign_violations=0, "
        f"sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc



def seal_v19_artifact(
    *,
    fits_pkl: Path,
    model_name: str = V19_DEFAULT_MODEL,
    base_artifact_path: Path = DEFAULT_V19_BASE,
    out_path: Path = DEFAULT_OUT_V19,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v19` (Step-ABC atomic physics-cleanliness Stage-A + frozen Stage-B).

    Enforces the "one slot, one atomic physical mechanism (no hand-crafted additive composites)"
    architecture on FULL_SAT (-294 DOF vs v18, 29-dim layout unchanged):
      - Retires `phi[10]` (post_cut), `phi[14]` (rmax_warm_mem_day), and pre-market `phi[21]`
        (ua_blh_vent -> returned to P0) in place alongside v18 retired slots (2, 15, 17, 23, 25).
      - Locks all 21 active slots with hard thermodynamic sign bounds (ZERO FREE slots),
        including `phi[7]>=0`, `phi[8]>=0`, `phi[13]<=0`, `phi[28]<=0`, and `phi[26]<=0`.
      - Purifies 5 composite slots to single atomic mechanisms: `phi[3]` (ground vis/haze only),
        `phi[4]` (cumulative daytime rain fraction), `phi[11]` (continuous 2h low-cloud clearing),
        `phi[24]` (ceiling/fog lift x continuous cap gate, clear-sky floor removed), and `phi[26]`
        (pure convective CB/TCU + SPECI cold pool, forecaster TREND retired).
    Stage-B `pooling_s3_global` stays frozen at sealed v16/v17/v18 values, and the validated
    0-violation METAR_ONLY_NO_SAT carry-forward block stays intact.
    Hard gate: zero v19 sign violations and all 8 retired FULL_SAT slots strictly 0.0.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(json.loads(Path(base_artifact_path).read_text(encoding="utf-8")))
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V18:
        raise RuntimeError(f"v19 base must be a sealed v18 artifact, got {base.get('schema')}")
    fits = pickle.loads(Path(fits_pkl).read_bytes())
    doc = json.loads(json.dumps({k: v for k, v in base.items() if k not in ("content_sha256", "v18_architecture")}))

    def _r8(seq: Any) -> list[float]:
        arr = np.asarray(seq, dtype=float)
        if not np.all(np.isfinite(arr)):
            raise RuntimeError("v19 non-finite fitted parameter")
        return [round(float(x), 8) for x in arr]

    fobj = fits[f"FULL_SAT__{model_name}_PRE1008"]
    md = doc["modes"]["FULL_SAT"]
    md["physics_fleet"] = _r8(fobj["th_fl"])
    phys = {f"{st}:{'cool' if bool(cf) else 'warm'}": _r8(vec) for (st, cf), vec in sorted(fobj["theta_map"].items())}
    for st in sorted({k.split(":")[0] for k in phys}):
        if f"{st}:cool" not in phys or f"{st}:warm" not in phys:
            raise RuntimeError(f"v19 incomplete cool/warm pair for {st}")
    md["physics_by_station_season"] = phys
    md["mixture_params"] = _r8(fobj["mix_par"])
    md["s_cal_oof_3"] = _r8(fobj["s_cal"])
    # Stage-B `pooling_s3_global` intentionally frozen at sealed v16/v17/v18 values.

    doc.update({
        "schema": seb_p1.ARTIFACT_SCHEMA_V19,
        "posterior_version": seb_p1.POSTERIOR_VERSION_V19,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "retired_mean_slots": list(seb_p1.V19_RETIRED_MEAN_SLOTS),
        "theta_sign_bounds": {str(j): [lo, hi] for j, (lo, hi) in sorted(seb_p1.V19_THETA_SIGN_BOUNDS.items())},
        "v19_architecture": {
            "base": f"p0_seb_bayes_v18 ({base['content_sha256']})",
            "candidate": f"Step-ABC ({model_name}) + FROZEN_STAGE_B",
            "panel": "2-year 48-station full build_live_seb_state() atomic same-source panel (424,650 rows, PRE1008)",
            "stage_a_fit": (
                "two-level L-BFGS-B (physics_fleet -> 7 archetypes -> 98 station-seasons) "
                "with 21/21 active slots sign-locked (0 FREE slots), -294 DOF vs v18"
            ),
            "retired_slots_frozen_in_place": (
                "FULL_SAT retires phi[10] (post_cut), phi[14] (rmax_warm_mem_day), and pre-market "
                "phi[21] (ua_blh_vent -> returned to P0) alongside v18 phi[2,15,17,23,25] at fixed indices "
                "(29-dim layout unchanged)"
            ),
            "atomic_feature_purifications": {
                "phi[3]": "pure ground vis/haze extinction (stripped +0.45*mid_c)",
                "phi[4]": "pure cumulative daytime rain fraction * sw_day_scale (stripped +0.60 instant rain blend)",
                "phi[11]": "pure continuous 2h low-cloud clearing rate (stripped +0.50*bk_v step)",
                "phi[24]": "pure ceiling-lift/fog-clearing rate x continuous cap-existence gate (0.85 clear-sky floor & 4 noisy terms stripped)",
                "phi[26]": "pure convective CB/TCU + SPECI cold pool >=0 with theta[26]<=0 (forecaster TREND retired)",
            },
            "stage_b": "S3_COND_M1_PRESERVE_P0_11 frozen from sealed p0_seb_bayes_v16/v17/v18",
            "four_gate_report": four_gate_report,
        },
    })

    sign_violations = count_v19_sign_violations(doc)
    if sign_violations != 0:
        raise RuntimeError(f"v19 sign gate failed: {sign_violations} violations {seb_p1.v19_sign_violations(doc)[:5]}")
    assert sign_violations == 0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(reloaded, expected_sha256=sealed_doc["content_sha256"])
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, sign_violations=0, "
        f"retired={len(seb_p1.V19_RETIRED_MEAN_SLOTS)}, sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc



def seal_v20_artifact(
    *,
    fits_pkl: Path,
    model_name: str = V20_DEFAULT_MODEL,
    base_artifact_path: Path = DEFAULT_V20_BASE,
    out_path: Path = DEFAULT_OUT_V20,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v20` (CLEAN_CORE final physical zeroing Stage-A + frozen Stage-B).

    Completes the final 3 atomic/gating cleanups on top of v19 (0 extra DOF, 29-dim layout unchanged,
    same 8 retired slots `(2, 10, 14, 15, 17, 21, 23, 25)` and 0 FREE slots):
      - `D1c_P19_SQ_OVC`: `phi[19]` deep-mix cloud gate upgraded from `(1 - 0.65*lo)` to `(1 - lo^2)`,
        strictly zeroing deep-mix surge under 100% overcast while preserving scattered-cloud convection.
      - `D2a_P9_BIDIR_DEW`: `phi[9]` replaced with pure bidirectional dewpoint anomaly
        `clip((Td_fc - Td_obs)/5, -1.5, 1.5) * sw_day_scale * act` (0% T_obs algebraic leak;
        r(phi[9], t_dev) -> -0.01; zero-pinning 62.2% -> 41.8%).
      - `D3a_P12_COOL_ONLY`: `phi[12]` stripped of `+0.35*hrs_day` hand-crafted additive composite
        (`gate_post_day * min(cool_day, 6.0)` only; elapsed decay stays on `phi[28]`).
    Stage-B `pooling_s3_global` stays frozen at sealed v16/v17/v18/v19 values, and the validated
    0-violation METAR_ONLY_NO_SAT carry-forward block stays intact (with `v19_purify_phi(..., metar_only=True)`
    guarding `phi[26]` against legacy positive theta).
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(json.loads(Path(base_artifact_path).read_text(encoding="utf-8")))
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V19:
        raise RuntimeError(f"v20 base must be a sealed v19 artifact, got {base.get('schema')}")
    fits = pickle.loads(Path(fits_pkl).read_bytes())
    doc = json.loads(json.dumps({k: v for k, v in base.items() if k not in ("content_sha256", "v19_architecture")}))

    def _r8(seq: Any) -> list[float]:
        arr = np.asarray(seq, dtype=float)
        if not np.all(np.isfinite(arr)):
            raise RuntimeError("v20 non-finite fitted parameter")
        return [round(float(x), 8) for x in arr]

    fobj = fits[f"FULL_SAT__{model_name}_PRE1008"]
    md = doc["modes"]["FULL_SAT"]
    md["physics_fleet"] = _r8(fobj["th_fl"])
    phys = {f"{st}:{'cool' if bool(cf) else 'warm'}": _r8(vec) for (st, cf), vec in sorted(fobj["theta_map"].items())}
    for st in sorted({k.split(":")[0] for k in phys}):
        if f"{st}:cool" not in phys or f"{st}:warm" not in phys:
            raise RuntimeError(f"v20 incomplete cool/warm pair for {st}")
    md["physics_by_station_season"] = phys
    md["mixture_params"] = _r8(fobj["mix_par"])
    md["s_cal_oof_3"] = _r8(fobj["s_cal"])
    # Stage-B `pooling_s3_global` intentionally frozen at sealed v16/v17/v18/v19 values.

    doc.update({
        "schema": seb_p1.ARTIFACT_SCHEMA_V20,
        "posterior_version": seb_p1.POSTERIOR_VERSION_V20,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "retired_mean_slots": list(seb_p1.V20_RETIRED_MEAN_SLOTS),
        "theta_sign_bounds": {str(j): [lo, hi] for j, (lo, hi) in sorted(seb_p1.V20_THETA_SIGN_BOUNDS.items())},
        "v20_architecture": {
            "base": f"p0_seb_bayes_v19 ({base['content_sha256']})",
            "candidate": f"CLEAN_CORE ({model_name}) + FROZEN_STAGE_B",
            "panel": "2-year 48-station full build_live_seb_state() atomic same-source panel (424,650 rows, PRE1008)",
            "stage_a_fit": (
                "two-level L-BFGS-B (physics_fleet -> 7 archetypes -> 98 station-seasons) "
                "with 21/21 active slots sign-locked (0 FREE slots), 0 extra DOF vs v19"
            ),
            "retired_slots_frozen_in_place": "FULL_SAT retires phi[2,10,14,15,17,21,23,25] at fixed indices (29-dim layout unchanged)",
            "final_zeroing_purifications": {
                "phi[19]": "D1c_P19_SQ_OVC nonlinear overcast-zeroing optical gate (1 - lo^2) (0.00C at lo=1.00 overcast)",
                "phi[9]": "D2a_P9_BIDIR_DEW pure bidirectional dewpoint anomaly (Td_fc - Td_obs)/5 * sw_day_scale * act (0% T_obs leak)",
                "phi[12]": "D3a_P12_COOL_ONLY pure daytime post-peak cooling magnitude (stripped +0.35*hrs composite)",
            },
            "stage_b": "S3_COND_M1_PRESERVE_P0_11 frozen from sealed p0_seb_bayes_v16/v17/v18/v19",
            "four_gate_report": four_gate_report,
        },
    })

    sign_violations = count_v19_sign_violations(doc)
    if sign_violations != 0:
        raise RuntimeError(f"v20 sign gate failed: {sign_violations} violations {seb_p1.v19_sign_violations(doc)[:5]}")
    assert sign_violations == 0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(reloaded, expected_sha256=sealed_doc["content_sha256"])
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, sign_violations=0, "
        f"retired={len(seb_p1.V20_RETIRED_MEAN_SLOTS)}, sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc



def seal_v21_artifact(
    *,
    fits_pkl: Path,
    model_name: str = V21_DEFAULT_MODEL,
    base_artifact_path: Path = DEFAULT_V21_BASE,
    out_path: Path = DEFAULT_OUT_V21,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v21` (E2d_ADV_COLDPAD 3-state orthogonal dual-breakthrough + frozen v20 theta_map & Stage-B).

    Upgrades Stage-A mixture from daytime-cloud-only 2-state to 3-state orthogonal dual-breakthrough:
      - Lock state (`w_lock = 1 - pi_rad - pi_adv`): exact frozen v20 21-slot `theta_map` (0% sign reversals,
        0 FREE slots, 8 retired slots `(2, 10, 14, 15, 17, 21, 23, 25)` strictly 0.0, 6-channel waterfall unchanged).
      - Radiation cloud-break branch (`pi_rad, dmu_rad`): natively sign-locked `a1_zbrk >= 0, m3 >= 0`
        (eliminates v20's `-0.1657` sign violation on `a1_zbrk`).
      - Advection/frontal breakthrough branch (`pi_adv, dmu_adv`, +3 active global monotonic scalars):
        `adv_mixture_params = [b0_adv, b2_ua_adv >= 0, k1_cold_gap_adv >= 0]` (zero-pinned `b1_sl_adv = 0` pruned),
        driven smoothly by `adv_drive = max(phi[27], 0.75*max(0, ua_adv_raw), 0.80*max(0, raw_slope_anom - 0.25))`
        and `pad_gate = clip((cold_gap + phi[27])/1.5, 0, 1)` with `dmu_adv = k1 * max(0, c_fut_max - mu_lock)`.
      - Stage-B `pooling_s3_global` and `METAR_ONLY_NO_SAT` carry-forward remain strictly frozen from sealed v20.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(json.loads(Path(base_artifact_path).read_text(encoding="utf-8")))
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V20:
        raise RuntimeError(f"v21 base must be a sealed v20 artifact, got {base.get('schema')}")
    fits = pickle.loads(Path(fits_pkl).read_bytes())
    if model_name not in fits:
        raise RuntimeError(f"v21 model {model_name!r} not found in {fits_pkl}")
    fobj = fits[model_name]
    x_arr = np.asarray(fobj["x"], dtype=float)
    if x_arr.shape != (10,) or not np.all(np.isfinite(x_arr)):
        raise RuntimeError(f"v21 expected 10-element finite fit vector, got shape={x_arr.shape}")
    if abs(float(x_arr[7])) > 1e-8:
        raise RuntimeError(f"v21 expected pruned b1_sl_adv==0.0, got {x_arr[7]}")

    mix_par = [round(float(x_arr[0]), 8), round(float(x_arr[1]), 8), 0.0, round(float(x_arr[2]), 8)]
    s_cal = [round(float(x_arr[3]), 8), round(float(x_arr[4]), 8), round(float(x_arr[5]), 8)]
    adv_mix = [round(float(x_arr[6]), 8), round(float(x_arr[8]), 8), round(float(x_arr[9]), 8)]
    if mix_par[1] < 0.0 or mix_par[3] < 0.0 or adv_mix[1] < 0.0 or adv_mix[2] < 0.0:
        raise RuntimeError(f"v21 mixture monotonicity gate failed: mix={mix_par}, adv={adv_mix}")

    doc = json.loads(json.dumps({k: v for k, v in base.items() if k not in ("content_sha256", "v20_architecture")}))
    md = doc["modes"]["FULL_SAT"]
    md["mixture_params"] = mix_par
    md["s_cal_oof_3"] = s_cal
    md["adv_mixture_params"] = adv_mix
    # Frozen v20 physics_fleet, physics_by_station_season, pooling_s3_global, and METAR_ONLY_NO_SAT untouched.

    doc.update({
        "schema": seb_p1.ARTIFACT_SCHEMA_V21,
        "posterior_version": seb_p1.POSTERIOR_VERSION_V21,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "retired_mean_slots": list(seb_p1.V21_RETIRED_MEAN_SLOTS),
        "theta_sign_bounds": {str(j): [lo, hi] for j, (lo, hi) in sorted(seb_p1.V21_THETA_SIGN_BOUNDS.items())},
        "v21_architecture": {
            "base": f"p0_seb_bayes_v20 ({base['content_sha256']})",
            "candidate": f"DUAL_BREAKTHROUGH ({model_name}) + FROZEN_V20_THETA + FROZEN_STAGE_B",
            "panel": "2-year 48-station full build_live_seb_state() atomic same-source panel (PRE1008)",
            "stage_a_physics": "100% frozen sealed v20 21-slot theta_map (0% sign reversals, 0 FREE slots, 23.37% zero-pinning)",
            "stage_a_mixture": (
                "3-state orthogonal dual-breakthrough L-BFGS-B fit: "
                "radiation cloud-break (a1_zbrk>=0, m3>=0; eliminates v20 -0.1657 sign flip) + "
                "advection/frontal breakthrough (+3 active global monotonic scalars: b0_adv, b2_ua_adv>=0, k1_cold_gap_adv>=0; "
                "zero-pinned b1_sl_adv=0 pruned; simplex w_lock + pi_rad + pi_adv == 1)"
            ),
            "stage_b": "S3_COND_M1_PRESERVE_P0_11 frozen from sealed p0_seb_bayes_v16..v20",
            "four_gate_report": four_gate_report,
        },
    })

    sign_violations = count_v19_sign_violations(doc)
    if sign_violations != 0:
        raise RuntimeError(f"v21 sign gate failed: {sign_violations} violations {seb_p1.v19_sign_violations(doc)[:5]}")
    assert sign_violations == 0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(reloaded, expected_sha256=sealed_doc["content_sha256"])
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, sign_violations=0, "
        f"adv_mix={adv_mix}, sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc



def seal_v22_artifact(
    *,
    fits_pkl: Path,
    model_name: str = V22_DEFAULT_MODEL,
    base_artifact_path: Path = DEFAULT_V22_BASE,
    out_path: Path = DEFAULT_OUT_V22,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v22` (V22_W1_ZERO_COMP + SB_EXACT + R1_INT_ONLY_SMOOTH + H2_DAY_PRIMARY, FULL_SAT).

    Stage-A 100% final closure on FULL_SAT (METAR_ONLY_NO_SAT carried forward untouched from sealed v21):
      - Mean layer: complete 29-slot monotonic sign bounds (0 FREE slots, 0% sign reversals;
        8 retired slots `(2, 10, 14, 15, 17, 21, 23, 25)` strictly 0.0).
      - Variance/scale layer (-293 DOF): native monotonic bounds `>= 0` on all 8 uncertainty-widening cols
        `[1, 4, 5, 8, 9, 11, 12, 13]` (incl. centered continuous `col[8]` shallow_blh_sc -> `d(sigma)/d(blh) <= 0`),
        in-place frozen retirement (`== 0.0`) of hard-step `col[3]` (`post_cut_24h`) and composite `col[10]`
        (`x_scale_extra`) keeping fixed 15-dim layout without shifting, smooth `col[7]` (`expit((tau_orig-0.40)/0.08)`),
        and globally pooled Student-t `nu` identical across fleet & all 98 station-seasons.
      - Midday rebound (`R1_INT_ONLY_SMOOTH`): strictly restricted to integer METARs with smooth 4-sigmoid continuous gate.
      - Dual-breakthrough 3-state mixture + exact production Stage-B `S3_COND_M1_PRESERVE_P0_11` OOF refit (09-23..10-07).
      - Hard sealing gates: `assert mean_sign_violations == 0`, `assert scale_sign_violations == 0`,
        retired scale slots `[3, 10]` strictly `0.0`, and global pooled `nu` verified before atomic write.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(json.loads(Path(base_artifact_path).read_text(encoding="utf-8")))
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V21:
        raise RuntimeError(f"v22 base must be a sealed v21 artifact, got {base.get('schema')}")
    fits = pickle.loads(Path(fits_pkl).read_bytes())

    # Accept either winners cache ({model_name} + {model_name}+SB_EXACT) or pre-packaged FULL_SAT__{model_name}
    if f"FULL_SAT__{model_name}" in fits:
        fobj = fits[f"FULL_SAT__{model_name}"]
        eta_arr = np.asarray(fobj["s3_eta"], dtype=float)
    elif model_name in fits and f"{model_name}+SB_EXACT" in fits:
        fobj = fits[model_name]
        eta_arr = np.asarray(fits[f"{model_name}+SB_EXACT"]["eta"], dtype=float)
    else:
        raise RuntimeError(f"v22 model {model_name!r} (+SB_EXACT) not found in {fits_pkl}")

    def _pack_v22_mode(fobj_m: Mapping[str, Any], eta_m: np.ndarray, *, mode_name: str) -> tuple[dict[str, Any], float]:
        th_fl_m = np.asarray(fobj_m["th_fl"], dtype=float)
        if th_fl_m.shape != (seb_p1.N_PHYSICS_PARAMS_V12,) or not np.all(np.isfinite(th_fl_m)):
            raise RuntimeError(f"v22 {mode_name} invalid fleet theta shape={th_fl_m.shape}")
        x_m = np.asarray(fobj_m["x9"], dtype=float)
        if x_m.shape not in ((9,), (6,)) or not np.all(np.isfinite(x_m)):
            raise RuntimeError(f"v22 {mode_name} expected 6 or 9-element finite mix vector, got shape={x_m.shape}")
        if eta_m.shape != (seb_p1.N_POOL_S3_V11,) or not np.all(np.isfinite(eta_m)):
            raise RuntimeError(f"v22 {mode_name} expected 11-element finite Stage-B S3 vector, got shape={eta_m.shape}")

        fl_nu_m = round(float(th_fl_m[48]), 8)
        metar_only_m = (mode_name == "METAR_ONLY_NO_SAT")

        def _clean_vec(raw_v: np.ndarray) -> list[float]:
            v = [round(float(x), 8) for x in raw_v]
            if float(v[1]) < 0.0:
                raise RuntimeError(f"v22 {mode_name} dynamics a1<0 monotonicity gate failed: {v[1]}")
            for j in seb_p1.V22_RETIRED_MEAN_SLOTS:
                v[4 + j] = 0.0
            if metar_only_m:
                for sj in seb_p1.METAR_ONLY_SAT_MEAN_SLOTS:
                    v[4 + sj] = 0.0
            for k in seb_p1.V22_RETIRED_SCALE_SLOTS:
                v[33 + k] = 0.0
            v[48] = fl_nu_m
            return v

        fl_c = _clean_vec(th_fl_m)
        pmap_c: dict[str, list[float]] = {}
        for sk, rv in sorted(fobj_m["theta_map"].items()):
            pmap_c[str(sk)] = _clean_vec(np.asarray(rv, dtype=float))

        mix_c = [round(float(x_m[0]), 8), round(float(x_m[1]), 8), 0.0, round(float(x_m[2]), 8)]
        scal_c = [round(float(x_m[3]), 8), round(float(x_m[4]), 8), round(float(x_m[5]), 8)]
        adv_c = [round(float(x_m[6]), 8), round(float(x_m[7]), 8), round(float(x_m[8]), 8)] if x_m.shape == (9,) else None
        if mix_c[1] < 0.0 or mix_c[3] < 0.0:
            raise RuntimeError(f"v22 {mode_name} mixture monotonicity gate failed: mix={mix_c}")
        if adv_c is not None and (adv_c[1] < 0.0 or adv_c[2] < 0.0 or adv_c[2] > 3.0):
            raise RuntimeError(f"v22 {mode_name} adv_mixture monotonicity gate failed: adv={adv_c}")
        s3_c = [round(float(x), 8) for x in eta_m]
        if s3_c[3] < 0.0 or s3_c[8] < 0.0:
            raise RuntimeError(f"v22 {mode_name} Stage-B S3 sign gate failed: s3={s3_c}")
        packed_m: dict[str, Any] = {
            "physics_fleet": fl_c,
            "physics_by_station_season": pmap_c,
            "mixture_params": mix_c,
            "s_cal_oof_3": scal_c,
            "pooling_s3_global": s3_c,
        }
        if adv_c is not None:
            packed_m["adv_mixture_params"] = adv_c
        return packed_m, fl_nu_m

    fs_packed, fl_nu_raw = _pack_v22_mode(fobj, eta_arr, mode_name="FULL_SAT")
    phys_map_clean = fs_packed["physics_by_station_season"]
    mix_par = fs_packed["mixture_params"]
    s_cal = fs_packed["s_cal_oof_3"]
    adv_mix = fs_packed.get("adv_mixture_params")
    s3_clean = fs_packed["pooling_s3_global"]

    doc = json.loads(json.dumps({k: v for k, v in base.items() if k not in ("content_sha256", "v21_architecture")}))
    md = doc["modes"]["FULL_SAT"]
    md.update(fs_packed)

    has_metar_only_fit = f"METAR_ONLY_NO_SAT__{model_name}" in fits
    mo_nu_raw: float | None = None
    if has_metar_only_fit:
        fobj_mo = fits[f"METAR_ONLY_NO_SAT__{model_name}"]
        eta_mo = np.asarray(fobj_mo["s3_eta"], dtype=float)
        mo_packed, mo_nu_raw = _pack_v22_mode(fobj_mo, eta_mo, mode_name="METAR_ONLY_NO_SAT")
        doc["modes"]["METAR_ONLY_NO_SAT"].update(mo_packed)
    # Else: METAR_ONLY_NO_SAT carried forward untouched from sealed base (legacy v22 single-mode seal).

    nu_global = round(2.5 + math.exp(max(-2.0, min(3.0, fl_nu_raw))), 4)
    doc.update({
        "schema": seb_p1.ARTIFACT_SCHEMA_V22,
        "posterior_version": seb_p1.POSTERIOR_VERSION_V22,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "retired_mean_slots": list(seb_p1.V22_RETIRED_MEAN_SLOTS),
        "retired_scale_slots": list(seb_p1.V22_RETIRED_SCALE_SLOTS),
        "theta_sign_bounds": {str(j): [lo, hi] for j, (lo, hi) in sorted(seb_p1.V22_THETA_SIGN_BOUNDS.items())},
        "scale_sign_bounds": {str(k): [lo, hi] for k, (lo, hi) in sorted(seb_p1.V22_SCALE_SIGN_BOUNDS.items())},
        "v22_architecture": {
            "base": f"p0_seb_bayes_v21 ({base['content_sha256']})",
            "candidate": f"{model_name} + SB_EXACT + R1_INT_ONLY_SMOOTH + H2_DAY_PRIMARY (FULL_SAT)",
            "panel": "2-year 48-station full build_live_seb_state() atomic same-source panel (PRE1008)",
            "stage_a_mean": (
                "Complete 29-slot monotonic sign bounds (0 FREE slots, 0% sign reversals; "
                "8 retired slots [2,10,14,15,17,21,23,25] strictly 0.0) + "
                "R1_INT_ONLY_SMOOTH midday sub-integer METAR rebound (strictly 0 on sub-degree ASOS, 4-sigmoid continuous gate)"
            ),
            "stage_a_scale": (
                f"-293 DOF: native monotonic bounds >=0 on all 8 uncertainty-widening cols [1,4,5,8,9,11,12,13] "
                f"(centered continuous col[8] shallow_blh_sc -> d(sigma)/d(blh) <= 0 everywhere), "
                f"retired hard-step col[3] (post_cut_24h) & composite col[10] (x_scale_extra) frozen 0.0 in place, "
                f"smooth col[7] expit((tau_orig-0.40)/0.08)*min(hrs,8), global pooled Student-t nu={nu_global}"
            ),
            "stage_a_mixture": "3-state orthogonal dual-breakthrough L-BFGS-B refit on FULL_SAT",
            "stage_b": "Exact production S3_COND_M1_PRESERVE_P0_11 OOF refit (09-23..10-07) on FULL_SAT",
            "hours_to_peak": "H2_DAY_PRIMARY daytime solar primary peak anti-jitter under NORMAL_SOLAR",
            "metar_only_no_sat": (
                "Native dual-mode refit under V22_SCALE_SIGN_BOUNDS + retired [3,10]=0 + mixture_params[1]>=0 + a1>=0"
                if has_metar_only_fit
                else "Frozen carry-forward from sealed p0_seb_bayes_v21"
            ),
            "full_sat_summary": {
                "n_station_seasons": len(phys_map_clean),
                "nu_global": nu_global,
                "mixture_params": mix_par,
                "s_cal_oof_3": s_cal,
                "adv_mixture_params": adv_mix,
                "pooling_s3_global": s3_clean,
            },
            "four_gate_report": four_gate_report,
        },
    })

    checked_modes = ("FULL_SAT", "METAR_ONLY_NO_SAT") if has_metar_only_fit else ("FULL_SAT",)
    mean_sign_violations = count_v22_mean_sign_violations(doc, dual_mode_v22=has_metar_only_fit)
    scale_sign_violations = count_v22_scale_sign_violations(doc, modes=checked_modes)
    dual_stage_a_violations = count_stage_a_dual_mode_sign_violations(doc, modes=checked_modes)
    if mean_sign_violations != 0:
        raise RuntimeError(
            f"v22 mean sign gate failed: {mean_sign_violations} violations "
            f"{seb_p1.v22_mean_sign_violations(doc, dual_mode_v22=has_metar_only_fit)[:5]}"
        )
    if scale_sign_violations != 0:
        raise RuntimeError(f"v22 scale sign gate failed: {scale_sign_violations} violations {seb_p1.v22_scale_sign_violations(doc, modes=checked_modes)[:5]}")
    if dual_stage_a_violations != 0:
        raise RuntimeError(
            f"v22 Stage-A dual-mode monotonic gate failed: {dual_stage_a_violations} violations "
            f"{seb_p1.stage_a_dual_mode_sign_violations(doc, modes=checked_modes)[:5]}"
        )
    assert mean_sign_violations == 0
    assert scale_sign_violations == 0
    assert dual_stage_a_violations == 0
    for mode_chk, nu_chk in [("FULL_SAT", fl_nu_raw)] + ([("METAR_ONLY_NO_SAT", mo_nu_raw)] if has_metar_only_fit and mo_nu_raw is not None else []):
        m_chk = doc["modes"][mode_chk]
        for key, vec in [("fleet", m_chk["physics_fleet"])] + list(m_chk["physics_by_station_season"].items()):
            assert float(vec[1]) >= 0.0, f"v22 a1<0 in {mode_chk}:{key}"
            for k in seb_p1.V22_RETIRED_SCALE_SLOTS:
                assert float(vec[33 + k]) == 0.0, f"v22 retired scale slot {k} nonzero in {mode_chk}:{key}"
            assert abs(float(vec[48]) - nu_chk) <= 1e-9, f"v22 nu not pooled in {mode_chk}:{key}"

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc, strict_dual_mode_stage_a=has_metar_only_fit)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(
        reloaded,
        expected_sha256=sealed_doc["content_sha256"],
        strict_dual_mode_stage_a=has_metar_only_fit,
    )
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, mean_sv=0, scale_sv=0, "
        f"nu_fs={nu_global}, sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc



def seal_v23_artifact(
    *,
    stage_b_fit_json: Path,
    base_artifact_path: Path = DEFAULT_OUT_V22,
    out_path: Path = DEFAULT_OUT_V23,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v23` (Stage-B Plan A closure: 100% frozen v22 Stage-A + dual-mode 10-param 83d S3).

    Hard sealing gates:
      - Stage-A (`physics_fleet`, `physics_by_station_season`, `mixture_params`, `s_cal_oof_3`,
        `adv_mixture_params`) bit-identical to sealed `p0_seb_bayes_v22` on BOTH modes.
      - `assert mean_sign_violations == 0` and `assert scale_sign_violations == 0`.
      - Stage-B `S3_COND_M1_PRESERVE_P0_11` keeps fixed 11-dim indexing with retired redundant
        slot `[3]` (`bp`) strictly `== 0.0` and `k_dis` `[8]` strictly `>= 0.0` on BOTH modes.
      - Independent 15d winter blind gate (`2026-12-01..12-15`, trained on 69d `< 2026-12-01`)
        must record `all_winter_gates_pass == True` before sealing the full 83d (`09-23..12-15`) fit.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(json.loads(Path(base_artifact_path).read_text(encoding="utf-8")))
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V22:
        raise RuntimeError(f"v23 base must be a sealed v22 artifact, got {base.get('schema')}")
    fit_doc = json.loads(Path(stage_b_fit_json).read_text(encoding="utf-8"))
    if not bool(fit_doc.get("all_winter_gates_pass", False)):
        raise RuntimeError(f"v23 15d winter blind gate did not pass in {stage_b_fit_json}")

    doc = json.loads(json.dumps({k: v for k, v in base.items() if k != "content_sha256"}))
    mode_summaries: dict[str, Any] = {}
    for mode_name in seb_p1.EVIDENCE_MODES:
        m_fit = fit_doc["modes"][mode_name]
        eta_raw = np.asarray(m_fit["eta_83d_10p"], dtype=float)
        if eta_raw.shape != (seb_p1.N_POOL_S3_V11,) or not np.all(np.isfinite(eta_raw)):
            raise RuntimeError(f"v23 {mode_name} expected 11-element finite Stage-B S3 vector, got {eta_raw.shape}")
        s3_clean = [round(float(x), 8) for x in eta_raw]
        for pi in seb_p1.V23_RETIRED_POOL_SLOTS:
            assert s3_clean[pi] == 0.0, f"v23 retired Stage-B slot {pi} nonzero in {mode_name}: {s3_clean[pi]}"
        assert s3_clean[8] >= 0.0, f"v23 Stage-B k_dis monotonic gate failed in {mode_name}: {s3_clean[8]}"
        doc["modes"][mode_name]["pooling_s3_global"] = s3_clean
        mode_summaries[mode_name] = {
            "n_train_83d": int(m_fit["n_train_83d"]),
            "days_train_83d": int(m_fit["days_train_83d"]),
            "winter_gate_pass": bool(m_fit["winter_gate_pass"]),
            "station_wins_15d_winter": str(m_fit.get("station_wins_10p_vs_v22", "")),
            "pooling_s3_global": s3_clean,
        }

    doc.update({
        "schema": seb_p1.ARTIFACT_SCHEMA_V23,
        "posterior_version": seb_p1.POSTERIOR_VERSION_V23,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "pool_train_cutoff": "2026-12-16",
        "pool_train_window": "2026-09-23..2026-12-15 (83d cross-season causal)",
        "retired_mean_slots": list(seb_p1.V23_RETIRED_MEAN_SLOTS),
        "retired_scale_slots": list(seb_p1.V23_RETIRED_SCALE_SLOTS),
        "retired_pool_slots": list(seb_p1.V23_RETIRED_POOL_SLOTS),
        "v23_architecture": {
            "base": f"p0_seb_bayes_v22 ({base['content_sha256']})",
            "stage_a": "100% frozen bit-identical copy of sealed p0_seb_bayes_v22 (FULL_SAT + METAR_ONLY_NO_SAT)",
            "stage_b": (
                "Plan A closure (dual-mode FULL_SAT & METAR_ONLY_NO_SAT): S3_COND_M1_PRESERVE_P0_11 "
                "with fixed 11-dim layout, retired zero-value slot [3] (bp / rprec_L) == 0.0 in place "
                "(10 active global scalars), monotonic k_dis [8] >= 0.0, validated via 69d->15d blind winter "
                "OOS (2026-12-01..12-15) and refitted on full 83d cross-season causal panel (2026-09-23..12-15, reg=0.015)"
            ),
            "modes": mode_summaries,
            "four_gate_report": four_gate_report,
        },
    })

    mean_sign_violations = count_v22_mean_sign_violations(doc)
    scale_sign_violations = count_v22_scale_sign_violations(doc)
    assert mean_sign_violations == 0, f"v23 mean sign gate failed: {mean_sign_violations}"
    assert scale_sign_violations == 0, f"v23 scale sign gate failed: {scale_sign_violations}"
    for mode_name in seb_p1.EVIDENCE_MODES:
        for k_chk in ("physics_fleet", "physics_by_station_season", "mixture_params", "s_cal_oof_3", "adv_mixture_params"):
            assert doc["modes"][mode_name].get(k_chk) == base["modes"][mode_name].get(k_chk), (
                f"v23 Stage-A drift detected in {mode_name}:{k_chk}"
            )
        s3_chk = doc["modes"][mode_name]["pooling_s3_global"]
        assert float(s3_chk[3]) == 0.0 and float(s3_chk[8]) >= 0.0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(reloaded, expected_sha256=sealed_doc["content_sha256"])
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, mean_sv=0, scale_sv=0, "
        f"bp_fs=0.0, k_dis_fs={doc['modes']['FULL_SAT']['pooling_s3_global'][8]}, "
        f"k_dis_mo={doc['modes']['METAR_ONLY_NO_SAT']['pooling_s3_global'][8]}, "
        f"sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc


def seal_v24_artifact(
    *,
    candidate_json: Path,
    base_artifact_path: Path = DEFAULT_OUT_V23,
    out_path: Path = DEFAULT_OUT_V24,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v24` (Dual-mode Stage-A full monotonic closure).

    Hard sealing gates:
      - `FULL_SAT` 100% bit-identical to sealed `p0_seb_bayes_v23`.
      - `METAR_ONLY_NO_SAT` refitted natively under `V22_THETA_SIGN_BOUNDS` (+ sat `[0,1]==0`),
        `V22_SCALE_SIGN_BOUNDS` (+ retired `[3,10]==0`, globally pooled `nu`), `a1 >= 0`,
        `mixture_params[1] >= 0`, `adv_mixture_params[1..2] >= 0`, and Stage-B `bp[3]==0`, `k_dis[8]>=0`.
      - `assert count_stage_a_dual_mode_sign_violations(doc) == 0` across BOTH modes before atomic write.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(json.loads(Path(base_artifact_path).read_text(encoding="utf-8")))
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V23:
        raise RuntimeError(f"v24 base must be a sealed v23 artifact, got {base.get('schema')}")
    cand = seb_p1.validate_artifact(
        json.loads(Path(candidate_json).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if cand.get("schema") != seb_p1.ARTIFACT_SCHEMA_V24:
        raise RuntimeError(f"v24 candidate schema mismatch: got {cand.get('schema')}")

    doc = json.loads(json.dumps({k: v for k, v in cand.items() if k != "content_sha256"}))
    # Guarantee FULL_SAT is bit-identical to sealed v23
    if doc["modes"]["FULL_SAT"] != base["modes"]["FULL_SAT"]:
        raise RuntimeError("v24 FULL_SAT drift vs sealed v23 detected")
    v24_arch = dict(doc.get("v24_architecture") or {})
    v24_arch["base"] = f"p0_seb_bayes_v23 ({base['content_sha256']})"
    v24_arch["four_gate_report"] = four_gate_report
    doc["v24_architecture"] = v24_arch
    doc["fitted_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    dual_sv = count_stage_a_dual_mode_sign_violations(doc)
    assert dual_sv == 0, f"v24 dual-mode Stage-A monotonic gate failed: {dual_sv}"
    for mode_name in seb_p1.EVIDENCE_MODES:
        s3_chk = doc["modes"][mode_name]["pooling_s3_global"]
        assert float(s3_chk[3]) == 0.0 and float(s3_chk[8]) >= 0.0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc, strict_dual_mode_stage_a=True)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(
        reloaded,
        expected_sha256=sealed_doc["content_sha256"],
        strict_dual_mode_stage_a=True,
    )
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, dual_sv=0, "
        f"sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc


def seal_v25_artifact(
    *,
    candidate_json: Path,
    base_artifact_path: Path = DEFAULT_OUT_V24,
    out_path: Path = DEFAULT_OUT_V25,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v25` (`S2_COS25_SBSMOOTH`, 0 extra fitted DOF, dual-mode full monotonic closure).

    Hard sealing gates:
      - BOTH `FULL_SAT` and `METAR_ONLY_NO_SAT` natively refitted on `COS25` (gap-safe C^1 cosine wind sectors,
        taper_max=25 deg, zero opposing-sector overlap) + `SB_TAU_SMOOTH` (smooth C^inf sea-breeze maturity gate
        on `phi[5]`) with 83d cross-season Stage-B `S3` (10 active scalars, `bp[3]==0.0`, `k_dis[8]>=0.0`).
      - `assert count_stage_a_dual_mode_sign_violations(doc) == 0`,
        `assert count_v22_mean_sign_violations(doc, dual_mode_v22=True) == 0`,
        `assert count_v22_scale_sign_violations(doc, modes=seb_p1.EVIDENCE_MODES) == 0` across BOTH modes.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(
        json.loads(Path(base_artifact_path).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V24:
        raise RuntimeError(f"v25 base must be a sealed v24 artifact, got {base.get('schema')}")
    cand = seb_p1.validate_artifact(
        json.loads(Path(candidate_json).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if cand.get("schema") != seb_p1.ARTIFACT_SCHEMA_V25:
        raise RuntimeError(f"v25 candidate schema mismatch: got {cand.get('schema')}")

    doc = json.loads(json.dumps({k: v for k, v in cand.items() if k != "content_sha256"}))
    v25_arch = dict(doc.get("v25_architecture") or {})
    v25_arch["base"] = f"p0_seb_bayes_v24 ({base['content_sha256']})"
    if four_gate_report is not None:
        v25_arch["four_gate_report"] = four_gate_report
    doc["v25_architecture"] = v25_arch
    doc["fitted_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    dual_sv = count_stage_a_dual_mode_sign_violations(doc)
    mean_sv = count_v22_mean_sign_violations(doc, dual_mode_v22=True)
    scale_sv = count_v22_scale_sign_violations(doc, modes=seb_p1.EVIDENCE_MODES)
    assert dual_sv == 0, f"v25 dual-mode Stage-A monotonic gate failed: {dual_sv}"
    assert mean_sv == 0, f"v25 mean sign gate failed: {mean_sv}"
    assert scale_sv == 0, f"v25 scale sign gate failed: {scale_sv}"
    for mode_name in seb_p1.EVIDENCE_MODES:
        s3_chk = doc["modes"][mode_name]["pooling_s3_global"]
        assert float(s3_chk[3]) == 0.0 and float(s3_chk[8]) >= 0.0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc, strict_dual_mode_stage_a=True)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(
        reloaded,
        expected_sha256=sealed_doc["content_sha256"],
        strict_dual_mode_stage_a=True,
    )
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, dual_sv=0, "
        f"mean_sv=0, scale_sv=0, sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc


def seal_v26_artifact(
    *,
    candidate_json: Path,
    base_artifact_path: Path = DEFAULT_OUT_V25,
    out_path: Path = DEFAULT_OUT_V26,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v26` (`GRAND_3_M3_C3_H2b`, 0 extra fitted DOF, dual-mode full monotonic closure).

    Hard sealing gates:
      - BOTH `FULL_SAT` and `METAR_ONLY_NO_SAT` natively refitted on `GRAND_3_M3_C3_H2b`
        (`M3_PHI9_DD_DRYLINE` + `C3_LOWSUN_ADV` + `H2b_CB_EVAP` on top of `v25 COS25 + SB_TAU_SMOOTH`)
        with 83d cross-season 99.91% Full-UA Stage-B `S3` (10 active scalars, `bp[3]==0.0`, `k_dis[8]>=0.0`, all 49 stations).
      - `assert count_stage_a_dual_mode_sign_violations(doc) == 0`,
        `assert count_v22_mean_sign_violations(doc, dual_mode_v22=True) == 0`,
        `assert count_v22_scale_sign_violations(doc, modes=seb_p1.EVIDENCE_MODES) == 0` across BOTH modes.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(
        json.loads(Path(base_artifact_path).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V25:
        raise RuntimeError(f"v26 base must be a sealed v25 artifact, got {base.get('schema')}")
    cand = seb_p1.validate_artifact(
        json.loads(Path(candidate_json).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if cand.get("schema") != seb_p1.ARTIFACT_SCHEMA_V26:
        raise RuntimeError(f"v26 candidate schema mismatch: got {cand.get('schema')}")

    doc = json.loads(json.dumps({k: v for k, v in cand.items() if k != "content_sha256"}))
    v26_arch = dict(doc.get("v26_architecture") or {})
    v26_arch["base"] = f"p0_seb_bayes_v25 ({base['content_sha256']})"
    if four_gate_report is not None:
        v26_arch["four_gate_report"] = four_gate_report
    doc["v26_architecture"] = v26_arch
    doc["fitted_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    dual_sv = count_stage_a_dual_mode_sign_violations(doc)
    mean_sv = count_v22_mean_sign_violations(doc, dual_mode_v22=True)
    scale_sv = count_v22_scale_sign_violations(doc, modes=seb_p1.EVIDENCE_MODES)
    assert dual_sv == 0, f"v26 dual-mode Stage-A monotonic gate failed: {dual_sv}"
    assert mean_sv == 0, f"v26 mean sign gate failed: {mean_sv}"
    assert scale_sv == 0, f"v26 scale sign gate failed: {scale_sv}"
    for mode_name in seb_p1.EVIDENCE_MODES:
        s3_chk = doc["modes"][mode_name]["pooling_s3_global"]
        assert float(s3_chk[3]) == 0.0 and float(s3_chk[8]) >= 0.0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc, strict_dual_mode_stage_a=True)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(
        reloaded,
        expected_sha256=sealed_doc["content_sha256"],
        strict_dual_mode_stage_a=True,
    )
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, dual_sv=0, "
        f"mean_sv=0, scale_sv=0, sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc


def seal_v27_artifact(
    *,
    candidate_json: Path,
    base_artifact_path: Path = DEFAULT_OUT_V26,
    out_path: Path = DEFAULT_OUT_V27,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v27` (Plan B: SKILL_AGE_DELTA_STITCH_V2 + frozen v26 Stage-A + refitted 10-param Stage-B S3).

    Hard sealing gates:
      - Stage-A is bit-identical to sealed `p0_seb_bayes_v26` across BOTH `FULL_SAT` and `METAR_ONLY_NO_SAT`.
      - `shape_aggregation_mode == 'SKILL_AGE_DELTA_STITCH_V2'` (`S7C_S4b_S1b050_S5A`).
      - 83d Full-UA Stage-B `S3` refit (10 active scalars, `bp[3]==0.0`, `k_dis[8]>=0.0`, all 49 stations).
      - `dual_sv == 0`, `mean_sv == 0`, `scale_sv == 0` across BOTH modes.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(
        json.loads(Path(base_artifact_path).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V26:
        raise RuntimeError(f"v27 base must be a sealed v26 artifact, got {base.get('schema')}")
    cand = seb_p1.validate_artifact(
        json.loads(Path(candidate_json).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if cand.get("schema") != seb_p1.ARTIFACT_SCHEMA_V27:
        raise RuntimeError(f"v27 candidate schema mismatch: got {cand.get('schema')}")
    if cand.get("shape_aggregation_mode") != seb_p1.V27_SHAPE_AGGREGATION_MODE:
        raise RuntimeError(f"v27 candidate shape_aggregation_mode invalid: {cand.get('shape_aggregation_mode')}")

    # Assert bit-identical Stage-A freeze vs sealed v26 across both modes
    for mode_name in seb_p1.EVIDENCE_MODES:
        bm = base["modes"][mode_name]
        cm = cand["modes"][mode_name]
        for k_chk in (
            "physics_fleet",
            "physics_by_station_season",
            "mixture_params",
            "adv_mixture_params",
            "s_cal_oof_3",
            "m4_rho_damp_kappa",
        ):
            if bm.get(k_chk) != cm.get(k_chk):
                raise RuntimeError(f"v27 Stage-A freeze violation on {mode_name}.{k_chk}")
    if base.get("a2floor_params") != cand.get("a2floor_params"):
        raise RuntimeError("v27 Stage-A freeze violation on a2floor_params")

    doc = json.loads(json.dumps({k: v for k, v in cand.items() if k != "content_sha256"}))
    v27_arch = dict(doc.get("v27_architecture") or {})
    v27_arch["base"] = f"p0_seb_bayes_v26 ({base['content_sha256']})"
    if four_gate_report is not None:
        v27_arch["four_gate_report"] = four_gate_report
    doc["v27_architecture"] = v27_arch
    doc["fitted_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    dual_sv = count_stage_a_dual_mode_sign_violations(doc)
    mean_sv = count_v22_mean_sign_violations(doc, dual_mode_v22=True)
    scale_sv = count_v22_scale_sign_violations(doc, modes=seb_p1.EVIDENCE_MODES)
    assert dual_sv == 0, f"v27 dual-mode Stage-A monotonic gate failed: {dual_sv}"
    assert mean_sv == 0, f"v27 mean sign gate failed: {mean_sv}"
    assert scale_sv == 0, f"v27 scale sign gate failed: {scale_sv}"
    for mode_name in seb_p1.EVIDENCE_MODES:
        s3_chk = doc["modes"][mode_name]["pooling_s3_global"]
        assert float(s3_chk[3]) == 0.0 and float(s3_chk[8]) >= 0.0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc, strict_dual_mode_stage_a=True)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(
        reloaded,
        expected_sha256=sealed_doc["content_sha256"],
        strict_dual_mode_stage_a=True,
    )
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, dual_sv=0, "
        f"mean_sv=0, scale_sv=0, sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc


def seal_v28_artifact(
    *,
    candidate_json: Path,
    base_artifact_path: Path = DEFAULT_OUT_V27,
    out_path: Path = DEFAULT_OUT_V28,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v28` (Stage-B C3_005: S3_ORTHO_H2P_SWAP_V28 + frozen v27/v26 Stage-A).

    Hard sealing gates:
      - Stage-A is bit-identical to sealed `p0_seb_bayes_v27` across BOTH `FULL_SAT` and `METAR_ONLY_NO_SAT`.
      - `shape_aggregation_mode == 'SKILL_AGE_DELTA_STITCH_V2'`.
      - `stage_b_pooling_mode == 'S3_ORTHO_H2P_SWAP_V28'`.
      - 83d Full-UA Stage-B refit (10 active scalars, `bp[3]==0.0`, `a_h2p[2]>=0.0`, `k_dis[8]>=0.0`, all 49 stations).
      - `dual_sv == 0`, `mean_sv == 0`, `scale_sv == 0` across BOTH modes.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(
        json.loads(Path(base_artifact_path).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V27:
        raise RuntimeError(f"v28 base must be a sealed v27 artifact, got {base.get('schema')}")
    cand = seb_p1.validate_artifact(
        json.loads(Path(candidate_json).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if cand.get("schema") != seb_p1.ARTIFACT_SCHEMA_V28:
        raise RuntimeError(f"v28 candidate schema mismatch: got {cand.get('schema')}")
    if cand.get("shape_aggregation_mode") != seb_p1.V28_SHAPE_AGGREGATION_MODE:
        raise RuntimeError(f"v28 candidate shape_aggregation_mode invalid: {cand.get('shape_aggregation_mode')}")
    if cand.get("stage_b_pooling_mode") != seb_p1.V28_STAGE_B_POOLING_MODE:
        raise RuntimeError(f"v28 candidate stage_b_pooling_mode invalid: {cand.get('stage_b_pooling_mode')}")

    for mode_name in seb_p1.EVIDENCE_MODES:
        bm = base["modes"][mode_name]
        cm = cand["modes"][mode_name]
        for k_chk in (
            "physics_fleet",
            "physics_by_station_season",
            "mixture_params",
            "adv_mixture_params",
            "s_cal_oof_3",
            "m4_rho_damp_kappa",
        ):
            if bm.get(k_chk) != cm.get(k_chk):
                raise RuntimeError(f"v28 Stage-A freeze violation on {mode_name}.{k_chk}")
    if base.get("a2floor_params") != cand.get("a2floor_params"):
        raise RuntimeError("v28 Stage-A freeze violation on a2floor_params")

    doc = json.loads(json.dumps({k: v for k, v in cand.items() if k != "content_sha256"}))
    v28_arch = dict(doc.get("v28_architecture") or {})
    v28_arch["base"] = f"p0_seb_bayes_v27 ({base['content_sha256']})"
    if four_gate_report is not None:
        v28_arch["four_gate_report"] = four_gate_report
    doc["v28_architecture"] = v28_arch
    doc["fitted_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    dual_sv = count_stage_a_dual_mode_sign_violations(doc)
    mean_sv = count_v22_mean_sign_violations(doc, dual_mode_v22=True)
    scale_sv = count_v22_scale_sign_violations(doc, modes=seb_p1.EVIDENCE_MODES)
    assert dual_sv == 0, f"v28 dual-mode Stage-A monotonic gate failed: {dual_sv}"
    assert mean_sv == 0, f"v28 mean sign gate failed: {mean_sv}"
    assert scale_sv == 0, f"v28 scale sign gate failed: {scale_sv}"
    for mode_name in seb_p1.EVIDENCE_MODES:
        s3_chk = doc["modes"][mode_name]["pooling_s3_global"]
        assert float(s3_chk[2]) >= 0.0 and float(s3_chk[3]) == 0.0 and float(s3_chk[8]) >= 0.0

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc, strict_dual_mode_stage_a=True)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(
        reloaded,
        expected_sha256=sealed_doc["content_sha256"],
        strict_dual_mode_stage_a=True,
    )
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, dual_sv=0, "
        f"mean_sv=0, scale_sv=0, sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc


def seal_v29_artifact(
    *,
    candidate_json: Path,
    base_artifact_path: Path = DEFAULT_OUT_V28,
    out_path: Path = DEFAULT_OUT_V29,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v29` (`S3_STEP1_PLUS_3B`: 1,951-DOF A1_M2B + 0-DOF Boxcar REM_SQRT + C3_005 Stage-B).

    Hard sealing gates (zero station-code hardcoding, strict fail-closed):
      - Base artifact is a validated sealed `v28` artifact.
      - `schema == 'seb_bayes_p1_artifact_v29'`, `posterior_version == 'p0_seb_bayes_v29'`.
      - `shape_aggregation_mode == 'SKILL_AGE_DELTA_STITCH_V2'`,
        `stage_b_pooling_mode == 'S3_ORTHO_H2P_SWAP_V28'`,
        `boxcar_mode == 'REM_SQRT'`, `feature_profile == 'v29_smooth_w1bcd'`.
      - `retired_scale_slots == [3, 10, 14]`, `retired_pool_slots == [3]`.
      - `dof_ledger['total_stage_a_dof'] == 1951` (exact 2-pass atmospheric-density EB ledger).
      - BOTH `FULL_SAT` and `METAR_ONLY_NO_SAT`:
        * `mixture_params == [-20.0, 0.0, 0.0, 0.0]` (State-2 retired),
        * `m4_rho_damp_kappa == 0.45` (sat) / `0.0` (metar-only),
        * `s3[2] >= 0.0`, `s3[3] == 0.0`, `s3[8] >= 0.0`,
        * `dual_sv == 0`, `mean_sv == 0`, `scale_sv == 0` (incl. `xsc[6,7] >= 0.0`, `xsc[14] == 0.0`).
      - Atomic write + reload + pinned SHA-256 verification.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(
        json.loads(Path(base_artifact_path).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V28:
        raise RuntimeError(f"v29 base must be a sealed v28 artifact, got {base.get('schema')}")
    cand = seb_p1.validate_artifact(
        json.loads(Path(candidate_json).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if cand.get("schema") != seb_p1.ARTIFACT_SCHEMA_V29:
        raise RuntimeError(f"v29 candidate schema mismatch: got {cand.get('schema')}")
    if cand.get("posterior_version") != seb_p1.POSTERIOR_VERSION_V29:
        raise RuntimeError(f"v29 candidate posterior_version mismatch: got {cand.get('posterior_version')}")
    if cand.get("shape_aggregation_mode") != seb_p1.V29_SHAPE_AGGREGATION_MODE:
        raise RuntimeError(f"v29 candidate shape_aggregation_mode invalid: {cand.get('shape_aggregation_mode')}")
    if cand.get("stage_b_pooling_mode") != seb_p1.V29_STAGE_B_POOLING_MODE:
        raise RuntimeError(f"v29 candidate stage_b_pooling_mode invalid: {cand.get('stage_b_pooling_mode')}")
    if cand.get("boxcar_mode") != seb_p1.V29_BOXCAR_MODE:
        raise RuntimeError(f"v29 candidate boxcar_mode invalid: {cand.get('boxcar_mode')}")
    if cand.get("feature_profile") != seb_p1.V29_FEATURE_PROFILE:
        raise RuntimeError(f"v29 candidate feature_profile invalid: {cand.get('feature_profile')}")
    if list(cand.get("retired_scale_slots") or []) != list(seb_p1.V29_RETIRED_SCALE_SLOTS):
        raise RuntimeError(f"v29 candidate retired_scale_slots invalid: {cand.get('retired_scale_slots')}")
    if list(cand.get("retired_pool_slots") or []) != list(seb_p1.V29_RETIRED_POOL_SLOTS):
        raise RuntimeError(f"v29 candidate retired_pool_slots invalid: {cand.get('retired_pool_slots')}")
    dof_ledger = cand.get("dof_ledger")
    if not isinstance(dof_ledger, Mapping) or int(dof_ledger.get("total_stage_a_dof") or 0) != int(seb_p1.V29_EXPECTED_STAGE_A_DOF):
        raise RuntimeError(f"v29 candidate dof_ledger total_stage_a_dof invalid: {dof_ledger}")

    doc = json.loads(json.dumps({k: v for k, v in cand.items() if k != "content_sha256"}))
    v29_arch = dict(doc.get("v29_architecture") or {})
    v29_arch["base"] = f"p0_seb_bayes_v28 ({base['content_sha256']})"
    if four_gate_report is not None:
        v29_arch["four_gate_report"] = four_gate_report
    doc["v29_architecture"] = v29_arch
    doc["fitted_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    dual_sv = count_stage_a_dual_mode_sign_violations(doc)
    mean_sv = count_v22_mean_sign_violations(doc, dual_mode_v22=True)
    scale_sv = count_v29_scale_sign_violations(doc, modes=seb_p1.EVIDENCE_MODES)
    assert dual_sv == 0, f"v29 dual-mode Stage-A monotonic gate failed: {dual_sv}"
    assert mean_sv == 0, f"v29 mean sign gate failed: {mean_sv}"
    assert scale_sv == 0, f"v29 scale sign gate failed: {scale_sv}"

    exp_mix = list(seb_p1.V29_RETIRED_STATE2_MIXTURE_PARAMS)
    for mode_name in seb_p1.EVIDENCE_MODES:
        m_doc = doc["modes"][mode_name]
        mix_p = [float(x) for x in m_doc.get("mixture_params", [])]
        assert mix_p == exp_mix, f"v29 {mode_name} mixture_params must be retired {exp_mix}, got {mix_p}"
        exp_kap = 0.45 if mode_name == "FULL_SAT" else 0.0
        kap = float(m_doc.get("m4_rho_damp_kappa", -1.0))
        assert abs(kap - exp_kap) < 1e-12, f"v29 {mode_name} m4_rho_damp_kappa={kap} != {exp_kap}"
        s3_chk = m_doc["pooling_s3_global"]
        assert float(s3_chk[2]) >= 0.0 and float(s3_chk[3]) == 0.0 and float(s3_chk[8]) >= 0.0, (
            f"v29 {mode_name} Stage-B S3 constraint failed: {s3_chk}"
        )
        all_vecs = [("fleet", m_doc["physics_fleet"])] + list(sorted(m_doc["physics_by_station_season"].items()))
        for key, vec in all_vecs:
            assert float(vec[33 + 14]) == 0.0, f"v29 {mode_name}:{key} xsc[14] must be 0.0"
            assert float(vec[33 + 6]) >= 0.0, f"v29 {mode_name}:{key} xsc[6] must be >= 0.0"
            assert float(vec[33 + 7]) >= 0.0, f"v29 {mode_name}:{key} xsc[7] must be >= 0.0"

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc, strict_dual_mode_stage_a=True)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(
        reloaded,
        expected_sha256=sealed_doc["content_sha256"],
        strict_dual_mode_stage_a=True,
    )
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, dual_sv=0, "
        f"mean_sv=0, scale_sv=0, dof={int(sealed_doc['dof_ledger']['total_stage_a_dof'])}, "
        f"boxcar_mode={sealed_doc['boxcar_mode']}, feature_profile={sealed_doc['feature_profile']}, "
        f"sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc


def seal_v30_artifact(
    *,
    candidate_json: Path,
    base_artifact_path: Path = DEFAULT_OUT_V29,
    out_path: Path = DEFAULT_OUT_V30,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v30` (`RC1_ANCHOR_1A_IODC2`: 1,951-DOF Boxcar REM_SQRT + 0-DOF P3D_PURE_NO_GPM + OEJN/LLBG->IODC).

    Hard sealing gates (zero station-code hardcoding, strict fail-closed):
      - Base artifact is a validated sealed `v29` artifact.
      - `schema == 'seb_bayes_p1_artifact_v30'`, `posterior_version == 'p0_seb_bayes_v30'`.
      - `shape_aggregation_mode == 'SKILL_AGE_DELTA_STITCH_V2'`,
        `stage_b_pooling_mode == 'S3_ORTHO_H2P_SWAP_V28'`,
        `boxcar_mode == 'REM_SQRT'`, `feature_profile == 'v30_p3d_pure_no_gpm'`.
      - `retired_scale_slots == [3, 10, 14]`, `retired_pool_slots == [3]`.
      - `dof_ledger['total_stage_a_dof'] == 1951` (exact 0 extra DOF vs v29).
      - BOTH `FULL_SAT` and `METAR_ONLY_NO_SAT`:
        * `mixture_params == [-20.0, 0.0, 0.0, 0.0]` (State-2 retired),
        * `m4_rho_damp_kappa == 0.45` (sat) / `0.0` (metar-only),
        * `s3[2] >= 0.0`, `s3[3] == 0.0`, `s3[8] >= 0.0`,
        * `dual_sv == 0`, `mean_sv == 0`, `scale_sv == 0` (incl. `xsc[6,7] >= 0.0`, `xsc[14] == 0.0`).
      - Atomic write + reload + pinned SHA-256 verification.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(
        json.loads(Path(base_artifact_path).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V29:
        raise RuntimeError(f"v30 base must be a sealed v29 artifact, got {base.get('schema')}")
    cand = seb_p1.validate_artifact(
        json.loads(Path(candidate_json).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if cand.get("schema") != seb_p1.ARTIFACT_SCHEMA_V30:
        raise RuntimeError(f"v30 candidate schema mismatch: got {cand.get('schema')}")
    if cand.get("posterior_version") != seb_p1.POSTERIOR_VERSION_V30:
        raise RuntimeError(f"v30 candidate posterior_version mismatch: got {cand.get('posterior_version')}")
    if cand.get("shape_aggregation_mode") != seb_p1.V30_SHAPE_AGGREGATION_MODE:
        raise RuntimeError(f"v30 candidate shape_aggregation_mode invalid: {cand.get('shape_aggregation_mode')}")
    if cand.get("stage_b_pooling_mode") != seb_p1.V30_STAGE_B_POOLING_MODE:
        raise RuntimeError(f"v30 candidate stage_b_pooling_mode invalid: {cand.get('stage_b_pooling_mode')}")
    if cand.get("boxcar_mode") != seb_p1.V30_BOXCAR_MODE:
        raise RuntimeError(f"v30 candidate boxcar_mode invalid: {cand.get('boxcar_mode')}")
    if cand.get("feature_profile") != seb_p1.V30_FEATURE_PROFILE:
        raise RuntimeError(f"v30 candidate feature_profile invalid: {cand.get('feature_profile')}")
    if list(cand.get("retired_scale_slots") or []) != list(seb_p1.V30_RETIRED_SCALE_SLOTS):
        raise RuntimeError(f"v30 candidate retired_scale_slots invalid: {cand.get('retired_scale_slots')}")
    if list(cand.get("retired_pool_slots") or []) != list(seb_p1.V30_RETIRED_POOL_SLOTS):
        raise RuntimeError(f"v30 candidate retired_pool_slots invalid: {cand.get('retired_pool_slots')}")
    dof_ledger = cand.get("dof_ledger")
    if not isinstance(dof_ledger, Mapping) or int(dof_ledger.get("total_stage_a_dof") or 0) != int(seb_p1.V30_EXPECTED_STAGE_A_DOF):
        raise RuntimeError(f"v30 candidate dof_ledger total_stage_a_dof invalid: {dof_ledger}")

    doc = json.loads(json.dumps({k: v for k, v in cand.items() if k != "content_sha256"}))
    v30_arch = dict(doc.get("v30_architecture") or {})
    v30_arch["base"] = f"p0_seb_bayes_v29 ({base['content_sha256']})"
    if four_gate_report is not None:
        v30_arch["four_gate_report"] = four_gate_report
    doc["v30_architecture"] = v30_arch
    doc["fitted_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    dual_sv = count_stage_a_dual_mode_sign_violations(doc)
    mean_sv = count_v22_mean_sign_violations(doc, dual_mode_v22=True)
    scale_sv = count_v29_scale_sign_violations(doc, modes=seb_p1.EVIDENCE_MODES)
    assert dual_sv == 0, f"v30 dual-mode Stage-A monotonic gate failed: {dual_sv}"
    assert mean_sv == 0, f"v30 mean sign gate failed: {mean_sv}"
    assert scale_sv == 0, f"v30 scale sign gate failed: {scale_sv}"

    exp_mix = list(seb_p1.V29_RETIRED_STATE2_MIXTURE_PARAMS)
    for mode_name in seb_p1.EVIDENCE_MODES:
        m_doc = doc["modes"][mode_name]
        mix_p = [float(x) for x in m_doc.get("mixture_params", [])]
        assert mix_p == exp_mix, f"v30 {mode_name} mixture_params must be retired {exp_mix}, got {mix_p}"
        exp_kap = 0.45 if mode_name == "FULL_SAT" else 0.0
        kap = float(m_doc.get("m4_rho_damp_kappa", -1.0))
        assert abs(kap - exp_kap) < 1e-12, f"v30 {mode_name} m4_rho_damp_kappa={kap} != {exp_kap}"
        s3_chk = m_doc["pooling_s3_global"]
        assert float(s3_chk[2]) >= 0.0 and float(s3_chk[3]) == 0.0 and float(s3_chk[8]) >= 0.0, (
            f"v30 {mode_name} Stage-B S3 constraint failed: {s3_chk}"
        )
        all_vecs = [("fleet", m_doc["physics_fleet"])] + list(sorted(m_doc["physics_by_station_season"].items()))
        for key, vec in all_vecs:
            assert float(vec[33 + 14]) == 0.0, f"v30 {mode_name}:{key} xsc[14] must be 0.0"
            assert float(vec[33 + 6]) >= 0.0, f"v30 {mode_name}:{key} xsc[6] must be >= 0.0"
            assert float(vec[33 + 7]) >= 0.0, f"v30 {mode_name}:{key} xsc[7] must be >= 0.0"

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc, strict_dual_mode_stage_a=True)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(
        reloaded,
        expected_sha256=sealed_doc["content_sha256"],
        strict_dual_mode_stage_a=True,
    )
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, dual_sv=0, "
        f"mean_sv=0, scale_sv=0, dof={int(sealed_doc['dof_ledger']['total_stage_a_dof'])}, "
        f"boxcar_mode={sealed_doc['boxcar_mode']}, feature_profile={sealed_doc['feature_profile']}, "
        f"sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc


def rollback_live_to_v28(
    *,
    v28_artifact_path: Path = DEFAULT_OUT_V28,
) -> dict[str, Any]:
    """Emergency non-git idempotent rollback of all four live production pointers back to p0_seb_bayes_v28."""
    v28_doc = seb_p1.validate_artifact(
        json.loads(Path(v28_artifact_path).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if v28_doc.get("schema") != seb_p1.ARTIFACT_SCHEMA_V28:
        raise RuntimeError(f"Expected sealed v28 artifact, got {v28_doc.get('schema')}")
    pin_live_configs(Path(v28_artifact_path), v28_doc)

    contracts_path = ROOT / "bayes_basket_target" / "contracts.py"
    c_src = contracts_path.read_text(encoding="utf-8")
    c_new = c_src.replace(
        'P0_MOS_POSTERIOR_VERSION = "p0_seb_bayes_v29"',
        'P0_MOS_POSTERIOR_VERSION = "p0_seb_bayes_v28"',
    )
    if c_new != c_src:
        contracts_path.write_text(c_new, encoding="utf-8")

    scope_path = ROOT / "bayes_basket_target" / "current_model_scope.py"
    s_src = scope_path.read_text(encoding="utf-8")
    s_new = s_src.replace(
        '"p1_posterior_version": "p0_seb_bayes_v29"',
        '"p1_posterior_version": "p0_seb_bayes_v28"',
    )
    if s_new != s_src:
        scope_path.write_text(s_new, encoding="utf-8")

    print(
        f"[OK] Rolled back live production pointers to p0_seb_bayes_v28 ({v28_doc['content_sha256']}). "
        f"Restart residents via scripts/restart_resident.sh.",
        flush=True,
    )
    return v28_doc


def rollback_live_to_v29(
    *,
    v29_artifact_path: Path = DEFAULT_OUT_V29,
) -> dict[str, Any]:
    """Emergency non-git idempotent rollback of all four live production pointers back to p0_seb_bayes_v29."""
    v29_doc = seb_p1.validate_artifact(
        json.loads(Path(v29_artifact_path).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if v29_doc.get("schema") != seb_p1.ARTIFACT_SCHEMA_V29:
        raise RuntimeError(f"Expected sealed v29 artifact, got {v29_doc.get('schema')}")
    pin_live_configs(Path(v29_artifact_path), v29_doc)

    contracts_path = ROOT / "bayes_basket_target" / "contracts.py"
    c_src = contracts_path.read_text(encoding="utf-8")
    c_new = c_src.replace(
        'P0_MOS_POSTERIOR_VERSION = "p0_seb_bayes_v30"',
        'P0_MOS_POSTERIOR_VERSION = "p0_seb_bayes_v29"',
    )
    if c_new != c_src:
        contracts_path.write_text(c_new, encoding="utf-8")

    scope_path = ROOT / "bayes_basket_target" / "current_model_scope.py"
    s_src = scope_path.read_text(encoding="utf-8")
    s_new = s_src.replace(
        '"p1_posterior_version": "p0_seb_bayes_v30"',
        '"p1_posterior_version": "p0_seb_bayes_v29"',
    )
    if s_new != s_src:
        scope_path.write_text(s_new, encoding="utf-8")

    print(
        f"[OK] Rolled back live production pointers to p0_seb_bayes_v29 ({v29_doc['content_sha256']}). "
        f"Restart residents via scripts/restart_resident.sh.",
        flush=True,
    )
    return v29_doc


def seal_v31_artifact(
    *,
    candidate_json: Path,
    base_artifact_path: Path = DEFAULT_OUT_V30,
    out_path: Path = DEFAULT_OUT_V31,
    four_gate_report: str | None = None,
) -> dict[str, Any]:
    """Seal `p0_seb_bayes_v31` (`COMBO_S1B_S3`: 1,951-DOF Boxcar REM_SQRT + Pure-GFS S1B Floor 0.70 + BUG-K1 dt_slope).

    Hard sealing gates (zero station-code hardcoding, strict fail-closed):
      - Base artifact is a validated sealed `v30` artifact.
      - `schema == 'seb_bayes_p1_artifact_v31'`, `posterior_version == 'p0_seb_bayes_v31'`.
      - `shape_aggregation_mode == 'SKILL_AGE_DELTA_STITCH_V2'`,
        `stage_b_pooling_mode == 'S3_ORTHO_H2P_SWAP_V28'`,
        `boxcar_mode == 'REM_SQRT'`, `feature_profile == 'v31_gfs_lowcloud_s1b_k1'`.
      - `retired_mean_slots == [2, 10, 14, 15, 17, 21, 23, 25]` (`th[8]` / `params[12]` ACTIVE for yday_err!).
      - `retired_scale_slots == [3, 10, 14]`, `retired_pool_slots == [3]`.
      - `dof_ledger['total_stage_a_dof'] == 1951` (exact 0 extra DOF vs v30).
      - BOTH `FULL_SAT` and `METAR_ONLY_NO_SAT`:
        * `mixture_params == [-20.0, 0.0, 0.0, 0.0]` (State-2 retired),
        * `m4_rho_damp_kappa == 0.45` (sat) / `0.0` (metar-only),
        * `s3[2] >= 0.0`, `s3[3] == 0.0`, `s3[8] >= 0.0`,
        * `dual_sv == 0`, `mean_sv == 0`, `scale_sv == 0` (incl. `xsc[6,7] >= 0.0`, `xsc[14] == 0.0`).
      - Atomic write + reload + pinned SHA-256 verification.
    """
    t0 = time.time()
    base = seb_p1.validate_artifact(
        json.loads(Path(base_artifact_path).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if base.get("schema") != seb_p1.ARTIFACT_SCHEMA_V30:
        raise RuntimeError(f"v31 base must be a sealed v30 artifact, got {base.get('schema')}")
    cand = seb_p1.validate_artifact(
        json.loads(Path(candidate_json).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if cand.get("schema") != seb_p1.ARTIFACT_SCHEMA_V31:
        raise RuntimeError(f"v31 candidate schema mismatch: got {cand.get('schema')}")
    if cand.get("posterior_version") != seb_p1.POSTERIOR_VERSION_V31:
        raise RuntimeError(f"v31 candidate posterior_version mismatch: got {cand.get('posterior_version')}")
    if cand.get("shape_aggregation_mode") != seb_p1.V31_SHAPE_AGGREGATION_MODE:
        raise RuntimeError(f"v31 candidate shape_aggregation_mode invalid: {cand.get('shape_aggregation_mode')}")
    if cand.get("stage_b_pooling_mode") != seb_p1.V31_STAGE_B_POOLING_MODE:
        raise RuntimeError(f"v31 candidate stage_b_pooling_mode invalid: {cand.get('stage_b_pooling_mode')}")
    if cand.get("boxcar_mode") != seb_p1.V31_BOXCAR_MODE:
        raise RuntimeError(f"v31 candidate boxcar_mode invalid: {cand.get('boxcar_mode')}")
    if cand.get("feature_profile") != seb_p1.V31_FEATURE_PROFILE:
        raise RuntimeError(f"v31 candidate feature_profile invalid: {cand.get('feature_profile')}")
    if list(cand.get("retired_mean_slots") or []) != list(seb_p1.V31_RETIRED_MEAN_SLOTS):
        raise RuntimeError(f"v31 candidate retired_mean_slots invalid: {cand.get('retired_mean_slots')}")
    if list(cand.get("retired_scale_slots") or []) != list(seb_p1.V31_RETIRED_SCALE_SLOTS):
        raise RuntimeError(f"v31 candidate retired_scale_slots invalid: {cand.get('retired_scale_slots')}")
    if list(cand.get("retired_pool_slots") or []) != list(seb_p1.V31_RETIRED_POOL_SLOTS):
        raise RuntimeError(f"v31 candidate retired_pool_slots invalid: {cand.get('retired_pool_slots')}")
    dof_ledger = cand.get("dof_ledger")
    if not isinstance(dof_ledger, Mapping) or int(dof_ledger.get("total_stage_a_dof") or 0) != int(seb_p1.V31_EXPECTED_STAGE_A_DOF):
        raise RuntimeError(f"v31 candidate dof_ledger total_stage_a_dof invalid: {dof_ledger}")

    doc = json.loads(json.dumps({k: v for k, v in cand.items() if k != "content_sha256"}))
    v31_arch = dict(doc.get("v31_architecture") or {})
    v31_arch["base"] = f"p0_seb_bayes_v30 ({base['content_sha256']})"
    if four_gate_report is not None:
        v31_arch["four_gate_report"] = four_gate_report
    doc["v31_architecture"] = v31_arch
    doc["fitted_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    dual_sv = count_stage_a_dual_mode_sign_violations(doc)
    mean_sv = count_v22_mean_sign_violations(doc, dual_mode_v22=True)
    scale_sv = count_v29_scale_sign_violations(doc, modes=seb_p1.EVIDENCE_MODES)
    assert dual_sv == 0, f"v31 dual-mode Stage-A monotonic gate failed: {dual_sv}"
    assert mean_sv == 0, f"v31 mean sign gate failed: {mean_sv}"
    assert scale_sv == 0, f"v31 scale sign gate failed: {scale_sv}"

    exp_mix = list(seb_p1.V29_RETIRED_STATE2_MIXTURE_PARAMS)
    for mode_name in seb_p1.EVIDENCE_MODES:
        m_doc = doc["modes"][mode_name]
        mix_p = [float(x) for x in m_doc.get("mixture_params", [])]
        assert mix_p == exp_mix, f"v31 {mode_name} mixture_params must be retired {exp_mix}, got {mix_p}"
        exp_kap = 0.45 if mode_name == "FULL_SAT" else 0.0
        kap = float(m_doc.get("m4_rho_damp_kappa", -1.0))
        assert abs(kap - exp_kap) < 1e-12, f"v31 {mode_name} m4_rho_damp_kappa={kap} != {exp_kap}"
        # Guard: th[8] (params[12]) is active yday_err persistence term and MUST remain positive on fleet
        assert float(m_doc["physics_fleet"][12]) > 0.05, (
            f"v31 {mode_name} physics_fleet[12] (th[8] yday_err) unexpectedly zeroed: {m_doc['physics_fleet'][12]}"
        )
        s3_chk = m_doc["pooling_s3_global"]
        assert float(s3_chk[2]) >= 0.0 and float(s3_chk[3]) == 0.0 and float(s3_chk[8]) >= 0.0, (
            f"v31 {mode_name} Stage-B S3 constraint failed: {s3_chk}"
        )
        all_vecs = [("fleet", m_doc["physics_fleet"])] + list(sorted(m_doc["physics_by_station_season"].items()))
        for key, vec in all_vecs:
            assert float(vec[33 + 14]) == 0.0, f"v31 {mode_name}:{key} xsc[14] must be 0.0"
            assert float(vec[33 + 6]) >= 0.0, f"v31 {mode_name}:{key} xsc[6] must be >= 0.0"
            assert float(vec[33 + 7]) >= 0.0, f"v31 {mode_name}:{key} xsc[7] must be >= 0.0"

    sealed_doc = {**doc, "content_sha256": content_sha256(doc)}
    seb_p1.validate_artifact(sealed_doc, strict_dual_mode_stage_a=True)
    _atomic_write_json(Path(out_path), sealed_doc)
    reloaded = json.loads(Path(out_path).read_text(encoding="utf-8"))
    seb_p1.validate_artifact(
        reloaded,
        expected_sha256=sealed_doc["content_sha256"],
        strict_dual_mode_stage_a=True,
    )
    print(
        f"[OK] Sealed & verified {out_path} (schema={sealed_doc['schema']}, dual_sv=0, "
        f"mean_sv=0, scale_sv=0, dof={int(sealed_doc['dof_ledger']['total_stage_a_dof'])}, "
        f"boxcar_mode={sealed_doc['boxcar_mode']}, feature_profile={sealed_doc['feature_profile']}, "
        f"sha256={sealed_doc['content_sha256']}) in {time.time() - t0:.2f}s",
        flush=True,
    )
    return sealed_doc


def rollback_live_to_v30(
    *,
    v30_artifact_path: Path = DEFAULT_OUT_V30,
) -> dict[str, Any]:
    """Emergency non-git idempotent rollback of all four live production pointers back to p0_seb_bayes_v30."""
    v30_doc = seb_p1.validate_artifact(
        json.loads(Path(v30_artifact_path).read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    if v30_doc.get("schema") != seb_p1.ARTIFACT_SCHEMA_V30:
        raise RuntimeError(f"Expected sealed v30 artifact, got {v30_doc.get('schema')}")
    pin_live_configs(Path(v30_artifact_path), v30_doc)

    contracts_path = ROOT / "bayes_basket_target" / "contracts.py"
    c_src = contracts_path.read_text(encoding="utf-8")
    c_new = c_src.replace(
        'P0_MOS_POSTERIOR_VERSION = "p0_seb_bayes_v31"',
        'P0_MOS_POSTERIOR_VERSION = "p0_seb_bayes_v30"',
    )
    if c_new != c_src:
        contracts_path.write_text(c_new, encoding="utf-8")

    scope_path = ROOT / "bayes_basket_target" / "current_model_scope.py"
    s_src = scope_path.read_text(encoding="utf-8")
    s_new = s_src.replace(
        '"p1_posterior_version": "p0_seb_bayes_v31"',
        '"p1_posterior_version": "p0_seb_bayes_v30"',
    )
    if s_new != s_src:
        scope_path.write_text(s_new, encoding="utf-8")

    print(
        f"[OK] Rolled back live production pointers to p0_seb_bayes_v30 ({v30_doc['content_sha256']}). "
        f"Restart residents via scripts/restart_resident.sh.",
        flush=True,
    )
    return v30_doc


def pin_live_configs(out_path: Path, sealed_doc: Mapping[str, Any]) -> None:
    """Pin a sealed artifact as the live P1 engine in seb_bayes_p1_v1.json and mos_bayes_production_v1.json."""
    ver = str(sealed_doc["posterior_version"])
    rel = str(Path(out_path).resolve().relative_to(ROOT.resolve()))
    cfg_raw = json.loads(DEFAULT_TRADING_CFG.read_text(encoding="utf-8")) if DEFAULT_TRADING_CFG.exists() else {}
    cfg_raw.update({
        "schema": "seb_bayes_p1_production_config_v1",
        "mode": "LIVE",
        "posterior_version": ver,
        "artifact_path": rel,
        "artifact_content_sha256": sealed_doc["content_sha256"],
        "live_runtime_config_path": "config/trading/mos_bayes_production_v1.json",
    })
    _atomic_write_json(DEFAULT_TRADING_CFG, cfg_raw)
    mos_raw = json.loads(DEFAULT_MOS_PROD_CFG.read_text(encoding="utf-8"))
    mos_body = {k: v for k, v in mos_raw.items() if k != "content_sha256"}
    mos_body["posterior_version"] = ver
    mos_body["seb_artifact_path"] = rel
    mos_body["seb_artifact_content_sha256"] = sealed_doc["content_sha256"]
    mos_sealed = dict(_seal_mos_config(mos_body))
    _atomic_write_json(DEFAULT_MOS_PROD_CFG, mos_sealed)
    print(f"[OK] Pinned {ver} ({sealed_doc['content_sha256']}) in {DEFAULT_TRADING_CFG.name} and {DEFAULT_MOS_PROD_CFG.name}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Fit and seal SEB-Bayes P1 dual-mode parameter artifact (v11 T8 or legacy v9).")
    ap.add_argument("--seal-v11-from-locked", action="store_true", help="Seal immutable v11 (T8) artifact from locked Stage-A & Stage-B pkl files.")
    ap.add_argument("--stage-a-pkl", default=str(DEFAULT_LOCKED_STAGE_A_PKL), help="Locked Stage-A A2_TWO_STATE_MIXTURE pkl path.")
    ap.add_argument("--stage-b-pkl", default=str(DEFAULT_LOCKED_STAGE_B_PKL), help="Locked Stage-B S3_COND_M1_PRESERVE_P0_11 pkl path.")
    ap.add_argument("--n-pooling-rows", type=int, default=30958, help="OOF Stage-B pooling row count metadata for v11.")
    ap.add_argument("--physics-cutoff", default="2026-11-17", help="Exclusive date cutoff for 2-year Tobit physics fit.")
    ap.add_argument("--pool-cutoff", default="2026-11-17", help="Exclusive date cutoff for 3-phase P0 pooling & q_seb calibration fit.")
    ap.add_argument(
        "--stage-a-oof-cutoff",
        default="2026-09-23",
        help="Exclusive pre-pooling date cutoff for out-of-fold Stage-A predictions feeding Stage-B pooling.",
    )
    ap.add_argument("--out", default=None, help="Output path for sealed artifact JSON.")
    ap.add_argument("--update-shadow-config", action="store_true", help="Pin artifact SHA-256 in config/trading/seb_bayes_p1_v1.json.")
    ap.add_argument("--update-live-config", action="store_true", help="Pin artifact SHA-256 in config/trading/mos_bayes_production_v1.json and seb_bayes_p1_v1.json.")
    ap.add_argument("--seal-v15", action="store_true", help="Seal p0_seb_bayes_v15 (Exp-A1) from sign-bounded dual-mode fits.")
    ap.add_argument("--v15-fits-pkl", default=None, help="Dual-mode Stage-A fits pickle ({mode}__{model}_PRE1008).")
    ap.add_argument("--v15-stage-b-json", default=None, help="JSON with stage_b_eta[mode][model].")
    ap.add_argument("--v15-model", default="Exp-A1", help="Candidate name inside the fits pickle.")
    ap.add_argument("--v15-four-gate-report", default=None, help="Repo-relative path of the four-gate verification record.")
    ap.add_argument("--seal-v16", action="store_true", help="Seal p0_seb_bayes_v16 (S2a_ADV_CAP) from same-source sign-bounded fits.")
    ap.add_argument("--v16-fits-pkl", default=None, help="Dual-mode Stage-A fits pickle ({mode}__{model}_PRE1008).")
    ap.add_argument("--v16-stage-b-json", default=None, help="JSON with stage_b_eta[mode][model].")
    ap.add_argument("--v16-model", default="S2a_ADV_CAP", help="Candidate name inside the v16 fits pickle.")
    ap.add_argument("--v16-four-gate-report", default=None, help="Repo-relative path of the v16 four-gate verification record.")
    ap.add_argument("--seal-v17", action="store_true", help="Seal p0_seb_bayes_v17 (V17_BASE Stage-A + frozen v16 Stage-B).")
    ap.add_argument("--v17-fits-pkl", default=None, help="v17 Stage-A fits pickle (FULL_SAT__V17_BASE_PRE1008).")
    ap.add_argument("--v17-model", default="V17_BASE", help="Candidate name inside the v17 fits pickle.")
    ap.add_argument("--v17-four-gate-report", default=None, help="Repo-relative path of the v17 four-gate verification record.")
    ap.add_argument("--seal-v18", action="store_true", help="Seal p0_seb_bayes_v18 (COMBO:P2_DROP+P25_DROP Stage-A + frozen v16/v17 Stage-B).")
    ap.add_argument("--v18-fits-pkl", default=None, help="v18 Stage-A fits pickle (FULL_SAT__COMBO:P2_DROP+P25_DROP_PRE1008).")
    ap.add_argument("--v18-model", default="COMBO:P2_DROP+P25_DROP", help="Candidate name inside the v18 fits pickle.")
    ap.add_argument("--v18-four-gate-report", default=None, help="Repo-relative path of the v18 four-gate verification record.")
    ap.add_argument("--seal-v19", action="store_true", help="Seal p0_seb_bayes_v19 (Step-ABC atomic Stage-A + frozen Stage-B).")
    ap.add_argument("--v19-fits-pkl", default=None, help="v19 Stage-A fits pickle (FULL_SAT__<model>_PRE1008).")
    ap.add_argument("--v19-model", default=V19_DEFAULT_MODEL, help="Candidate name inside the v19 fits pickle.")
    ap.add_argument("--v19-four-gate-report", default=None, help="Repo-relative path of the v19 four-gate verification record.")
    ap.add_argument("--seal-v20", action="store_true", help="Seal p0_seb_bayes_v20 (CLEAN_CORE Stage-A + frozen Stage-B).")
    ap.add_argument("--v20-fits-pkl", default=None, help="v20 Stage-A fits pickle (FULL_SAT__<model>_PRE1008).")
    ap.add_argument("--v20-model", default=V20_DEFAULT_MODEL, help="Candidate name inside the v20 fits pickle.")
    ap.add_argument("--v20-four-gate-report", default=None, help="Repo-relative path of the v20 four-gate verification record.")
    ap.add_argument("--seal-v21", action="store_true", help="Seal p0_seb_bayes_v21 (E2d_ADV_COLDPAD 3-state mixture + frozen v20 theta & Stage-B).")
    ap.add_argument("--v21-fits-pkl", default=None, help="v21 dual-breakthrough fits pickle.")
    ap.add_argument("--v21-model", default=V21_DEFAULT_MODEL, help="Candidate name inside the v21 fits pickle.")
    ap.add_argument("--v21-four-gate-report", default=None, help="Repo-relative path of the v21 four-gate verification record.")
    ap.add_argument("--seal-v22", action="store_true", help="Seal p0_seb_bayes_v22 (V22_W1_ZERO_COMP + SB_EXACT + R1 + H2_DAY_PRIMARY dual-mode).")
    ap.add_argument("--v22-fits-pkl", default=None, help="v22 dual-mode fits pickle ({mode}__{model}).")
    ap.add_argument("--v22-model", default=V22_DEFAULT_MODEL, help="Candidate name inside the v22 fits pickle.")
    ap.add_argument("--v22-four-gate-report", default=None, help="Repo-relative path of the v22 four-gate verification record.")
    ap.add_argument("--seal-v23", action="store_true", help="Seal p0_seb_bayes_v23 (frozen v22 Stage-A + dual-mode 10-param 83d Stage-B S3).")
    ap.add_argument("--v23-stage-b-fit-json", default=None, help="v23 dual-mode winter blind + 83d Stage-B fit JSON.")
    ap.add_argument("--v23-four-gate-report", default=None, help="Repo-relative path of the v23 four-gate verification record.")
    ap.add_argument("--seal-v24", action="store_true", help="Seal p0_seb_bayes_v24 (frozen v23 FULL_SAT + dual-mode monotonic METAR_ONLY_NO_SAT).")
    ap.add_argument("--v24-candidate-json", default=None, help="Verified v24 candidate JSON path.")
    ap.add_argument("--v24-four-gate-report", default=None, help="Repo-relative path of the v24 four-gate verification record.")
    ap.add_argument("--seal-v25", action="store_true", help="Seal p0_seb_bayes_v25 (S2_COS25_SBSMOOTH dual-mode Stage-A + 83d Stage-B S3).")
    ap.add_argument("--v25-candidate-json", default=None, help="Verified v25 candidate JSON path.")
    ap.add_argument("--v25-four-gate-report", default=None, help="Repo-relative path of the v25 four-gate verification record.")
    ap.add_argument("--seal-v26", action="store_true", help="Seal p0_seb_bayes_v26 (GRAND_3_M3_C3_H2b dual-mode Stage-A + 83d Full-UA Stage-B S3).")
    ap.add_argument("--v26-candidate-json", default=None, help="Verified v26 candidate JSON path.")
    ap.add_argument("--v26-four-gate-report", default=None, help="Repo-relative path of the v26 four-gate verification record.")
    ap.add_argument("--seal-v27", action="store_true", help="Seal p0_seb_bayes_v27 (SKILL_AGE_DELTA_STITCH_V2 + frozen v26 Stage-A + 83d Full-UA Stage-B S3).")
    ap.add_argument("--v27-candidate-json", default=None, help="Verified v27 candidate JSON path.")
    ap.add_argument("--v27-four-gate-report", default=None, help="Repo-relative path of the v27 four-gate verification record.")
    ap.add_argument("--seal-v28", action="store_true", help="Seal p0_seb_bayes_v28 (Stage-B C3_005 S3_ORTHO_H2P_SWAP_V28 + frozen v27 Stage-A).")
    ap.add_argument("--v28-candidate-json", default=None, help="Verified v28 candidate JSON path.")
    ap.add_argument("--v28-four-gate-report", default=None, help="Repo-relative path of the v28 four-gate verification record.")
    ap.add_argument("--seal-v29", action="store_true", help="Seal p0_seb_bayes_v29 (S3_STEP1_PLUS_3B: 1,951-DOF A1_M2B + 0-DOF Boxcar REM_SQRT + C3_005 Stage-B).")
    ap.add_argument("--v29-candidate-json", default=None, help="Verified v29 candidate JSON path.")
    ap.add_argument("--v29-four-gate-report", default=None, help="Repo-relative path of the v29 four-gate verification record.")
    ap.add_argument("--rollback-to-v28", action="store_true", help="Emergency idempotent rollback of live production pointers back to sealed p0_seb_bayes_v28.")
    ap.add_argument("--seal-v30", action="store_true", help="Seal p0_seb_bayes_v30 (RC1_ANCHOR_1A_IODC2: 1,951-DOF Boxcar REM_SQRT + 0-DOF P3D_PURE_NO_GPM + OEJN/LLBG->IODC).")
    ap.add_argument("--v30-candidate-json", default=None, help="Verified v30 candidate JSON path.")
    ap.add_argument("--v30-four-gate-report", default=None, help="Repo-relative path of the v30 four-gate verification record.")
    ap.add_argument("--rollback-to-v29", action="store_true", help="Emergency idempotent rollback of live production pointers back to sealed p0_seb_bayes_v29.")
    ap.add_argument("--seal-v31", action="store_true", help="Seal p0_seb_bayes_v31 (COMBO_S1B_S3: 1,951-DOF Boxcar REM_SQRT + Pure-GFS S1B Floor 0.70 + BUG-K1 dt_slope).")
    ap.add_argument("--v31-candidate-json", default=None, help="Verified v31 candidate JSON path.")
    ap.add_argument("--v31-four-gate-report", default=None, help="Repo-relative path of the v31 four-gate verification record.")
    ap.add_argument("--rollback-to-v30", action="store_true", help="Emergency idempotent rollback of live production pointers back to sealed p0_seb_bayes_v30.")
    args = ap.parse_args()

    if args.rollback_to_v30:
        rollback_live_to_v30()
        return 0

    if args.rollback_to_v29:
        rollback_live_to_v29()
        return 0

    if args.rollback_to_v28:
        rollback_live_to_v28()
        return 0

    if args.seal_v31:
        if not args.v31_candidate_json:
            raise SystemExit("--seal-v31 requires --v31-candidate-json")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V31
        sealed = seal_v31_artifact(
            candidate_json=Path(args.v31_candidate_json),
            out_path=out_path,
            four_gate_report=args.v31_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v30:
        if not args.v30_candidate_json:
            raise SystemExit("--seal-v30 requires --v30-candidate-json")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V30
        sealed = seal_v30_artifact(
            candidate_json=Path(args.v30_candidate_json),
            out_path=out_path,
            four_gate_report=args.v30_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v29:
        if not args.v29_candidate_json:
            raise SystemExit("--seal-v29 requires --v29-candidate-json")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V29
        sealed = seal_v29_artifact(
            candidate_json=Path(args.v29_candidate_json),
            out_path=out_path,
            four_gate_report=args.v29_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v28:
        if not args.v28_candidate_json:
            raise SystemExit("--seal-v28 requires --v28-candidate-json")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V28
        sealed = seal_v28_artifact(
            candidate_json=Path(args.v28_candidate_json),
            out_path=out_path,
            four_gate_report=args.v28_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v27:
        if not args.v27_candidate_json:
            raise SystemExit("--seal-v27 requires --v27-candidate-json")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V27
        sealed = seal_v27_artifact(
            candidate_json=Path(args.v27_candidate_json),
            out_path=out_path,
            four_gate_report=args.v27_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v26:
        if not args.v26_candidate_json:
            raise SystemExit("--seal-v26 requires --v26-candidate-json")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V26
        sealed = seal_v26_artifact(
            candidate_json=Path(args.v26_candidate_json),
            out_path=out_path,
            four_gate_report=args.v26_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v25:
        if not args.v25_candidate_json:
            raise SystemExit("--seal-v25 requires --v25-candidate-json")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V25
        sealed = seal_v25_artifact(
            candidate_json=Path(args.v25_candidate_json),
            out_path=out_path,
            four_gate_report=args.v25_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v24:
        if not args.v24_candidate_json:
            raise SystemExit("--seal-v24 requires --v24-candidate-json")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V24
        sealed = seal_v24_artifact(
            candidate_json=Path(args.v24_candidate_json),
            out_path=out_path,
            four_gate_report=args.v24_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v23:
        if not args.v23_stage_b_fit_json:
            raise SystemExit("--seal-v23 requires --v23-stage-b-fit-json")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V23
        sealed = seal_v23_artifact(
            stage_b_fit_json=Path(args.v23_stage_b_fit_json),
            out_path=out_path,
            four_gate_report=args.v23_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v22:
        if not args.v22_fits_pkl:
            raise SystemExit("--seal-v22 requires --v22-fits-pkl")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V22
        sealed = seal_v22_artifact(
            fits_pkl=Path(args.v22_fits_pkl),
            model_name=str(args.v22_model),
            out_path=out_path,
            four_gate_report=args.v22_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v21:
        if not args.v21_fits_pkl:
            raise SystemExit("--seal-v21 requires --v21-fits-pkl")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V21
        sealed = seal_v21_artifact(
            fits_pkl=Path(args.v21_fits_pkl),
            model_name=str(args.v21_model),
            out_path=out_path,
            four_gate_report=args.v21_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v20:
        if not args.v20_fits_pkl:
            raise SystemExit("--seal-v20 requires --v20-fits-pkl")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V20
        sealed = seal_v20_artifact(
            fits_pkl=Path(args.v20_fits_pkl),
            model_name=str(args.v20_model),
            out_path=out_path,
            four_gate_report=args.v20_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v19:
        if not args.v19_fits_pkl:
            raise SystemExit("--seal-v19 requires --v19-fits-pkl")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V19
        sealed = seal_v19_artifact(
            fits_pkl=Path(args.v19_fits_pkl),
            model_name=str(args.v19_model),
            out_path=out_path,
            four_gate_report=args.v19_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v18:
        if not args.v18_fits_pkl:
            raise SystemExit("--seal-v18 requires --v18-fits-pkl")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V18
        sealed = seal_v18_artifact(
            fits_pkl=Path(args.v18_fits_pkl),
            model_name=str(args.v18_model),
            out_path=out_path,
            four_gate_report=args.v18_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v17:
        if not args.v17_fits_pkl:
            raise SystemExit("--seal-v17 requires --v17-fits-pkl")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V17
        sealed = seal_v17_artifact(
            fits_pkl=Path(args.v17_fits_pkl),
            model_name=str(args.v17_model),
            out_path=out_path,
            four_gate_report=args.v17_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v16:
        if not args.v16_fits_pkl or not args.v16_stage_b_json:
            raise SystemExit("--seal-v16 requires --v16-fits-pkl and --v16-stage-b-json")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V16
        sealed = seal_v16_artifact(
            fits_pkl=Path(args.v16_fits_pkl),
            stage_b_json=Path(args.v16_stage_b_json),
            model_name=str(args.v16_model),
            out_path=out_path,
            four_gate_report=args.v16_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v15:
        if not args.v15_fits_pkl or not args.v15_stage_b_json:
            raise SystemExit("--seal-v15 requires --v15-fits-pkl and --v15-stage-b-json")
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V15
        sealed = seal_v15_artifact(
            fits_pkl=Path(args.v15_fits_pkl),
            stage_b_json=Path(args.v15_stage_b_json),
            model_name=str(args.v15_model),
            out_path=out_path,
            four_gate_report=args.v15_four_gate_report,
        )
        if args.update_live_config:
            pin_live_configs(out_path, sealed)
        return 0

    if args.seal_v11_from_locked:
        out_path = Path(args.out) if args.out else DEFAULT_OUT_V11
        seal_v11_from_locked(
            stage_a_pkl=Path(args.stage_a_pkl),
            stage_b_pkl=Path(args.stage_b_pkl),
            out_path=out_path,
            stage_a_cutoff=args.stage_a_oof_cutoff,
            stage_b_window="2026-09-23..2026-11-16",
            pool_cutoff=args.pool_cutoff,
            n_pooling_rows=int(args.n_pooling_rows),
        )
        return 0

    if not args.out:
        args.out = str(DEFAULT_OUT)

    t0 = time.time()
    m3_rows = json.loads(base.e.DAYS.read_text(encoding="utf-8"))
    m3_by_sd = {(r["station"], r["date"]): i for i, r in enumerate(m3_rows)}
    m3_row_map = {(r["station"], r["date"]): {"tmax": float(r["tmax"])} for r in m3_rows if r["date"] >= "2026-09-01"}
    all_traj = pickle.loads(base.ALL_TRAJ_PKL.read_bytes())["traj"]
    exp_a = pickle.loads(base.EXP_A_RECS.read_bytes())["records"]
    sd_hour_models = pickle.loads(base.v9_eval.CURVE_CACHE_PKL.read_bytes())
    arch_path = ROOT / "config" / "stations" / "station_archetypes_and_regimes_v1.json"
    arch_meta = json.loads((arch_path if arch_path.exists() else base.ARCHETYPES_JSON).read_text(encoding="utf-8"))["stations"]

    band_rank = {"lt12": 2, "near": 1, "far": 0}
    p0_by_sd: dict[tuple[str, str], dict] = {}
    for r in exp_a:
        k = (r["station"], r["day"])
        if k not in p0_by_sd or band_rank[r["band"]] > band_rank[p0_by_sd[k]["band"]]:
            p0_by_sd[k] = {
                "station": r["station"], "day": r["day"], "band": r["band"],
                "ordered": r["ordered"], "intervals": r["intervals"],
                "served": r["served"], "winner": r["winner"], "y_c": r["y_c"],
            }
    del exp_a; gc.collect()
    shape_dates = {d for _, d, _ in sd_hour_models}
    del sd_hour_models; gc.collect()
    overlap_keys = sorted((st, d) for (st, d) in (set(p0_by_sd) & set(m3_by_sd)) if d in shape_dates)

    geom_by_sd: dict[tuple[str, str], dict] = {
        k: finite_geometry(p0_by_sd[k]["ordered"], dict(zip(p0_by_sd[k]["ordered"], p0_by_sd[k]["intervals"])))
        for k in overlap_keys
    }

    ex_by_sd_H = {}
    for st, d_str in overlap_keys:
        p0_rec = p0_by_sd[(st, d_str)]
        ordered = p0_rec["ordered"]
        ivd = dict(zip(ordered, p0_rec["intervals"]))
        pv = np.asarray(p0_rec["served"], float)
        t24 = all_traj.get((st, d_str))
        for H in CHECK_HOURS:
            rm = float(t24[H][0]) if (t24 is not None and H < len(t24) and t24[H][0] is not None) else float("nan")
            ex_idx = []
            if math.isfinite(rm):
                ex_keys = list(hard_bound_excluded_buckets(ordered, {kk: ivd[kk][1] for kk in ordered}, rm))
                ex_idx = [ordered.index(kk) for kk in ex_keys]
                if len(ex_idx) >= len(ordered):
                    ex_idx = []
            live_idx = [i for i in range(len(ordered)) if i not in ex_idx and float(pv[i]) > 0.0]
            ex_by_sd_H[(st, d_str, H)] = (ex_idx, live_idx[0] if live_idx else 0, 0.5)
    del all_traj; gc.collect()

    pc = pickle.loads(v5_mod.PANEL_V3_PKL.read_bytes())
    key_to_row = pc["key_to_row"]
    sp24_eb, f_nat_dual = build_or_load_stage_a_2yr_homog_features(
        pc["panel"], m3_rows, arch_meta, cutoff_date=PRE_OVERLAP_CUTOFF
    )
    raw_panel = homogenize_stage_a_pre_overlap_raw_panel(
        pc["panel"],
        sp_eb_map=sp24_eb,
        f_nat_dual=f_nat_dual,
        m3_rows=m3_rows,
        cutoff_date=PRE_OVERLAP_CUTOFF,
    )
    del pc, sp24_eb, f_nat_dual; gc.collect()
    elev_by_st = v2_mod.load_station_elevations()
    wanted_keys = {
        (str(raw_panel["st_list"][int(si)]), str(d_s))
        for si, d_s in zip(raw_panel["st_idx"], raw_panel["date"])
    }
    ua_by_sd = v2_mod.build_or_load_upper_air_local24(wanted_keys)
    seb_v3_map = pickle.loads(v3_mod.SEB_FEATS_V3_PKL.read_bytes())
    panel_v3 = v3_mod.enrich_panel_v3(raw_panel, m3_rows, arch_meta, elev_by_st, ua_by_sd, seb_v3_map)
    del raw_panel, ua_by_sd; gc.collect()

    clim_doc = json.loads(CLIM_8YR_PATH.read_text(encoding="utf-8"))
    clim_body = {k: v for k, v in clim_doc.items() if k != "content_sha256"}
    if content_sha256(clim_body) != clim_doc.get("content_sha256"):
        raise RuntimeError("Pre-2024 8yr hourly climatology content_sha256 verification failed")
    panel_v5 = v5_clim.enrich_panel_v5_clim(panel_v3, m3_rows, clim_doc["stations"])
    del panel_v3; gc.collect()
    panel_v7 = enrich_panel_v7(panel_v5, m3_rows)
    del panel_v5; gc.collect()

    extra_raw = pickle.loads(base.EXTRA_FEATS_PKL.read_bytes())
    extra_map = extra_raw["extra"] if isinstance(extra_raw, dict) and "extra" in extra_raw else extra_raw
    seb_raw = pickle.loads(base.SEB_FEATS_PKL.read_bytes())
    seb_map = seb_raw["seb"] if isinstance(seb_raw, dict) and "seb" in seb_raw else seb_raw
    apply_astronomical_clear_sky_scale(
        panel_v7,
        m3_rows=m3_rows,
        extra_map=extra_map,
        seb_map=seb_map,
        seb_v3_map=seb_v3_map,
        arch_meta=arch_meta,
    )
    del m3_rows, extra_raw, extra_map, seb_raw, seb_map, seb_v3_map; gc.collect()

    atlas_doc = json.loads(ATLAS_PATH.read_text(encoding="utf-8"))
    atlas_body = {k: v for k, v in atlas_doc.items() if k != "content_sha256"}
    if content_sha256(atlas_body) != atlas_doc.get("content_sha256"):
        raise RuntimeError("Stage A climate-terrain atlas content_sha256 verification failed")
    atlas_stations = {str(st).upper() for st in (atlas_doc.get("stations") or {}).keys()}
    station_climate_groups = {
        str(st).upper(): str(meta["archetype"])
        for st, meta in sorted(arch_meta.items())
    }
    if set(station_climate_groups.keys()) != atlas_stations or any(not v for v in station_climate_groups.values()):
        raise RuntimeError("Stage-B archetype pooling groups mismatch climate-terrain atlas station universe")

    n_mean, n_sc = seb_p1.N_MEAN_FLUX, seb_p1.N_SCALE_FEAT
    n_par = seb_p1.N_PHYSICS_PARAMS
    idx_nu = 4 + n_mean + n_sc
    p3_init = v3_mod._init_params_v3()
    p5_init = np.zeros(n_par, dtype=float)
    p5_init[:4] = p3_init[:4]
    p5_init[4 : 4 + 24] = p3_init[4 : 4 + 24]
    p5_init[4 + n_mean : 4 + n_mean + 11] = p3_init[4 + 24 : 4 + 24 + 11]
    p5_init[idx_nu] = p3_init[v3_mod.IDX_NU_V3]

    bounds_by_mode = {
        mode_name: seb_p1.build_stage_a_physics_bounds(
            evidence_mode=mode_name,
            n_mean=n_mean,
            n_sc=n_sc,
            enforce_v22_mean_bounds=(n_mean == seb_p1.N_MEAN_FLUX_V12),
        )
        for mode_name in ("FULL_SAT", "METAR_ONLY_NO_SAT")
    }
    bounds_v5 = bounds_by_mode["FULL_SAT"]

    _FIT_G.update(
        panel_v7=panel_v7,
        key_to_row=key_to_row,
        overlap_keys=overlap_keys,
        p0_by_sd=p0_by_sd,
        geom_by_sd=geom_by_sd,
        ex_by_sd_H=ex_by_sd_H,
        m3_row_map=m3_row_map,
        station_climate_groups=station_climate_groups,
        p5_init=p5_init,
        bounds_v5=bounds_v5,
        bounds_by_mode=bounds_by_mode,
    )

    specs = [
        ("FULL_SAT", False, args.physics_cutoff, args.pool_cutoff, args.stage_a_oof_cutoff),
        ("METAR_ONLY_NO_SAT", True, args.physics_cutoff, args.pool_cutoff, args.stage_a_oof_cutoff),
    ]
    ctx = mp.get_context("fork")
    with ctx.Pool(processes=2) as pool:
        mode_pairs = pool.map(_fit_one_mode_worker, specs)
    modes_doc = {m_name: m_doc for m_name, m_doc in mode_pairs}

    raw_doc = {
        "schema": seb_p1.ARTIFACT_SCHEMA,
        "posterior_version": seb_p1.POSTERIOR_VERSION,
        "fitted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "physics_train_cutoff": args.physics_cutoff,
        "pool_train_cutoff": args.pool_cutoff,
        "stage_a_oof_pool_cutoff": args.stage_a_oof_cutoff,
        "climate_atlas_content_sha256": str(atlas_doc["content_sha256"]),
        "clim_8yr_content_sha256": str(clim_doc["content_sha256"]),
        "station_climate_groups": station_climate_groups,
        "n_physics_params": seb_p1.N_PHYSICS_PARAMS,
        "n_pool_params": seb_p1.N_POOL_PARAMS,
        "n_rho_gearbox_params": 0,
        "n_seb_cal_params": seb_p1.N_SEB_CAL_PARAMS,
        "phase_keys": list(seb_p1.PHASE_KEYS),
        "southern_hemisphere_stations": sorted(seb_p1.SOUTHERN_HEMISPHERE_STATIONS),
        "v7_physical_upgrades": {
            "prepeak_falsified_early_peak_reanchor": True,
            "morning_evening_warm_front_unblind": True,
            "integer_metar_c_bound_offset_c": 0.45,
        },
        "v9_physical_upgrades": {
            "rho_gearbox_removed_16x_live_state_speedup": True,
            "southern_hemisphere_true_season_allyear_arch_bijection": True,
            "standalone_pure_physical_qseb_calibration_exported": True,
            "out_of_fold_stage_b_pooling_calibration": True,
            "downstream_b1_quantization_preserved": True,
            "astronomical_clear_sky_sw_day_scale_4000": True,
            "stage_b_pooling_aligned_to_stage_a_7_archetypes": True,
            "stage_a_2yr_eb_native_shape_spread_homogenized": True,
            "stage_a_2yr_dual_window_45d_6p5d_causal_anchor": True,
            "stage_a_2yr_subhourly_tobs_invariant_synced": True,
        },
        "charter240_benchmark": {
            "eval_window": "2026-10-08..2026-11-16",
            "n_station_hours": 22802,
            "full_sat_ls": 0.69231,
            "full_sat_dls_vs_v10": -0.02427,
            "full_sat_win_days_vs_v10": 36,
            "full_sat_on_p0_v11_ls": 0.68311,
            "full_sat_on_p0_v11_dls_vs_masked_p0": -0.30835,
            "full_sat_on_p0_v11_dls_vs_fc_sw_scale": -0.00061,
            "metar_only_ls": 0.69413,
            "metar_only_dls_vs_v10": -0.02425,
            "metar_only_win_days_vs_v10": 34,
            "standalone_pseb_raw_ls": 0.74318,
            "standalone_pseb_c37_10_12h_dls_vs_const_spread": -0.01409,
            "live_state_cpu_speedup_h16": 16.28,
            "clob_34d_oos_lane_a_kelly_pnl_usdc": 387.17,
            "clob_34d_oos_lane_a_kelly_roi_pct": 96.35,
            "clob_34d_oos_lane_a_order_retention_pct": 97.14,
            "clob_34d_oos_lane_a_mis_killed_winners": 0,
        },
        "modes": modes_doc,
    }
    sealed_doc = {**raw_doc, "content_sha256": content_sha256(raw_doc)}
    seb_p1.validate_artifact(sealed_doc)

    out_path = Path(args.out)
    _atomic_write_json(out_path, sealed_doc)
    print(
        f"[OK] Wrote & verified {out_path} (sha256={sealed_doc['content_sha256']}, "
        f"stations={len(modes_doc['FULL_SAT']['physics_by_station_season']) // 2}) in {time.time() - t0:.1f}s",
        flush=True,
    )

    if args.update_shadow_config or args.update_live_config:
        is_live = bool(args.update_live_config)
        cfg_doc = {
            "schema": "seb_bayes_p1_production_config_v1",
            "mode": "LIVE" if is_live else "SHADOW",
            "posterior_version": seb_p1.POSTERIOR_VERSION,
            "artifact_path": str(out_path.relative_to(ROOT)),
            "artifact_content_sha256": sealed_doc["content_sha256"],
            "live_runtime_config_path": "config/trading/mos_bayes_production_v1.json",
            "obs_vs_fc_shift_timp_source": "raw_expected_tmax_c",
            "notes": (
                "Active live production artifact pinned via config/trading/mos_bayes_production_v1.json."
                if is_live
                else "Shadow-parallel verification config."
            ),
        }
        _atomic_write_json(DEFAULT_TRADING_CFG, cfg_doc)
        print(f"[OK] Updated {DEFAULT_TRADING_CFG} (mode={cfg_doc['mode']}).", flush=True)

    if args.update_live_config and DEFAULT_MOS_PROD_CFG.exists():
        mos_raw = json.loads(DEFAULT_MOS_PROD_CFG.read_text(encoding="utf-8"))
        mos_body = {k: v for k, v in mos_raw.items() if k != "content_sha256"}
        mos_body["posterior_version"] = seb_p1.POSTERIOR_VERSION
        mos_body["seb_artifact_path"] = str(out_path.relative_to(ROOT))
        mos_body["seb_artifact_content_sha256"] = sealed_doc["content_sha256"]
        mos_sealed = dict(_seal_mos_config(mos_body))
        _atomic_write_json(DEFAULT_MOS_PROD_CFG, mos_sealed)
        print(
            f"[OK] Updated & sealed {DEFAULT_MOS_PROD_CFG} "
            f"(seb_sha256={sealed_doc['content_sha256']}, cfg_sha256={mos_sealed['content_sha256']}).",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
