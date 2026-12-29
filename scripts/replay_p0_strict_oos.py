#!/usr/bin/env python3
"""Permanent, Strictly Read-Only Layer-1 `P0` Rolling-60d OOS Replay Judge & Canary Gate.

Eliminates all 4 historical P0 backtest failure modes:
  1) BANS backward scoring with a future `p0_ngr_fit_v17.json` / `p0_ngr_analog_ledger_v17.json`
     (`max_fit_end_minus_eval_day == -1` enforced on every evaluation day).
  2) Enforces true production `WINDOW_DAYS = 60` rolling window (`[ref_d - 60d, ref_d - 1d]`)
     and BANS deprecated un-windowed 110d research pickles (`v16_clean_states_82d.pkl`,
     `v17_5_clean_82d_batches.pkl`).
  3) Runs the 100% homologous production P0 chain (`v16 S3b` 0.40C soft-cap + full-day guard
     + 2yr long-short det `ls_over` + `v17.4 TARGET_4D/Tier-1 DiD` with causal `< day` `b_cal`
     + `v17.5 B3a` + `v17.6 Ortho3` + `v17.7 M4_ANOM_SD`), shared with `build_zero_leakage_panel_v2.py`.
  4) Executes a mandatory Poison-Future Canary Self-Test (`+50C` truth & forecast poison injected
     on `day >= T`, asserting `max |ΔP0(day < T)| == 0.0`) before emitting any scorecard.

Usage:
  /Users/xiong/weather_hot/.venv/bin/python scripts/replay_p0_strict_oos.py --canary-only
  /Users/xiong/weather_hot/.venv/bin/python scripts/replay_p0_strict_oos.py --start 2026-12-01 --end 2026-12-26
"""
from __future__ import annotations

import os
for _ek in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_ek, "1")

import argparse
import bisect
from collections import defaultdict
import concurrent.futures as cf
import copy
from datetime import date, datetime, timedelta, timezone
import gc
import json
import math
import multiprocessing as mp
from pathlib import Path
import pickle
import sqlite3
import subprocess
import sys
import time
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
HOT = Path("/Users/xiong/weather_hot")
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from bayes_basket_target import p0_analog_shift as PAS  # noqa: E402
from bayes_basket_target import p0_ngr as NGR  # noqa: E402
import fit_p0_ngr as FPN  # noqa: E402

BANNED_RESEARCH_PICKLE_NAMES: frozenset[str] = frozenset({
    "v16_clean_states_82d.pkl",
    "v17_5_clean_82d_batches.pkl",
})

CLUSTERS_5: dict[str, tuple[str, ...]] = {
    "C1_COAST": (
        "KLAX", "KSFO", "FACT", "LLBG", "LTFM", "RJTT", "RCSS", "RKSI", "NZWN", "OEJN", "KLGA",
        "CYYZ", "EGLC", "EHAM", "KHOU", "KORD", "KSEA", "RKPK", "RPLL", "SAEZ", "WMKK", "WSSS", "ZSPD", "ZSQD",
    ),
    "C2_BASIN": ("ZUCK", "ZUUU", "ZHHH", "LIMC"),
    "C3_HIGHLAND": ("MMMX", "KDEN", "LTAC", "SBGR", "LEMD", "ZBAA"),
    "C4_HIGHLAT": ("EDDM", "EFHK", "EPWA", "LFPB", "UUWW"),
    "C5_DRYLINE_MONSOON": ("KAUS", "KDAL", "KATL", "VILK", "OPKC", "MPMG", "ZGGG", "ZGSZ", "KMIA"),
}
ST_TO_CLUSTER: dict[str, str] = {st: cl for cl, sts in CLUSTERS_5.items() for st in sts}


def assert_not_deprecated_research_pickle(path: Path | str) -> None:
    """Hard block against using un-windowed 110d expanding-window research pickles as P0 baselines."""
    p = Path(path)
    if p.name in BANNED_RESEARCH_PICKLE_NAMES or p.with_suffix(p.suffix + ".DEPRECATED_NON60D_DO_NOT_USE.json").is_file():
        raise RuntimeError(
            f"DEPRECATED_NON60D_RESEARCH_PICKLE_BANNED:{p} "
            "(missing WINDOW_DAYS=60 rolling cutoff; use scripts/replay_p0_strict_oos.py instead)"
        )


def _git_fingerprint() -> dict[str, Any]:
    try:
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True, timeout=5).strip()
    except Exception:  # noqa: BLE001
        sha = "unknown"
    return {"git_head_sha": sha, "git_head_short": sha[:10]}


def _day_boot_ci(per_day_vals: Mapping[str, Sequence[float]], seed: int = 20261228, draws: int = 2000) -> tuple[float, float]:
    days = sorted(d for d, vs in per_day_vals.items() if vs)
    if not days:
        return (0.0, 0.0)
    sums = np.array([float(np.sum(per_day_vals[d])) for d in days], dtype=np.float64)
    cnts = np.array([len(per_day_vals[d]) for d in days], dtype=np.float64)
    rng = np.random.default_rng(seed)
    picks = rng.integers(0, len(days), size=(draws, len(days)))
    boot = sums[picks].sum(axis=1) / np.maximum(cnts[picks].sum(axis=1), 1.0)
    return float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))


P0_RAW_DTR_METAR_CACHE = HOT / "cache" / "_p0_judge_dtr_metar_raw_v1.pkl"
P0_V16_S3B_MOMENTS_CACHE = HOT / "cache" / "_p0_judge_v16_s3b_moments_v1.pkl"
METAR_2YR_SIDECAR_DB = HOT / "cache" / "metar_raw_2yr_full_v1.sqlite"
_P0_WF_G: dict[str, Any] = {}


def _load_bulk_dtr_and_metar_ro(
    *,
    stations: Sequence[str],
    start_day: str,
    end_day: str,
    regional_db_path: Path | None,
    archive_db_path: Path | None,
) -> tuple[dict[tuple[str, str], list[tuple[str, float]]], dict[str, tuple[list[float], list[tuple[float | None, float | None, float | None, float | None]]]]]:
    """Bulk read-only load of immutable raw DTR_fc & METAR airmass series across `[start_day - 145d, end_day]`.

    Uses streaming row iteration (`NOT INDEXED`, zero `fetchall()` RAM spike on 8 GB Mac), prefers the
    compact `metar_raw_2yr_full_v1.sqlite` sidecar for `<= 2026-12-10` so `archive.db` is only touched for
    recent hot days, and maintains an incremental raw-only SSD cache (`ZERO` truth labels, `ZERO` fitted params)
    when called on default production DB paths.
    """
    st_set = {str(s).upper() for s in stations}
    d_lo = (date.fromisoformat(start_day) - timedelta(days=145)).isoformat()
    use_prod_cache = (
        regional_db_path is not None
        and archive_db_path is not None
        and Path(regional_db_path) == Path(NGR._DEFAULT_REGIONAL_DB_PATH)
        and Path(archive_db_path) == Path(NGR._DEFAULT_ARCHIVE_DB_PATH)
        and not os.environ.get("PYTEST_CURRENT_TEST")
    )

    cached_dtr: dict[tuple[str, str], list[tuple[str, float]]] = {}
    cached_metar: dict[str, tuple[list[float], list[tuple[float | None, float | None, float | None, float | None]]]] = {}
    c_min_d = ""
    c_max_d = ""
    if use_prod_cache and P0_RAW_DTR_METAR_CACHE.is_file():
        try:
            with P0_RAW_DTR_METAR_CACHE.open("rb") as fh:
                cdoc = pickle.load(fh)
            if (
                isinstance(cdoc, dict)
                and cdoc.get("schema") == "p0_judge_dtr_metar_raw_v1"
                and st_set.issubset(set(cdoc.get("stations") or ()))
            ):
                c_min_d = str(cdoc.get("min_day") or "")
                c_max_d = str(cdoc.get("max_day") or "")
                # Only short-circuit when `end_day` was already >1 full UTC day behind `c_max_d`
                # (100% closed across all timezones when cached); otherwise always re-query the
                # tail 2 days so midday runs never freeze partial-day METARs or regional DTRs.
                settled_cache_cutoff = (
                    (date.fromisoformat(c_max_d) - timedelta(days=2)).isoformat()
                    if len(c_max_d) == 10
                    else ""
                )
                if c_min_d <= d_lo and settled_cache_cutoff and end_day <= settled_cache_cutoff:
                    return cdoc["dtr_runs"], cdoc["metar_idx"]
                if c_min_d <= d_lo and c_max_d:
                    cached_dtr = dict(cdoc.get("dtr_runs") or {})
                    cached_metar = dict(cdoc.get("metar_idx") or {})
        except Exception:  # noqa: BLE001
            cached_dtr = {}
            cached_metar = {}

    tail_refresh_lo = (
        max(d_lo, (date.fromisoformat(min(c_max_d, end_day)) - timedelta(days=1)).isoformat())
        if (cached_dtr and c_min_d <= d_lo and len(c_max_d) == 10)
        else d_lo
    )
    q_dtr_lo = tail_refresh_lo
    dtr_runs: dict[tuple[str, str], list[tuple[str, float]]] = defaultdict(list)
    for k_sd, v_sd in cached_dtr.items():
        if k_sd[1] < q_dtr_lo:
            dtr_runs[k_sd] = list(v_sd)

    if regional_db_path is not None and Path(regional_db_path).is_file() and q_dtr_lo <= end_day:
        con_r = sqlite3.connect(f"file:{regional_db_path}?mode=ro", uri=True, timeout=30.0)
        con_r.execute("PRAGMA query_only=ON")
        span_days = (date.fromisoformat(end_day) - date.fromisoformat(q_dtr_lo)).days
        try:
            if span_days <= 20:
                for st_u in sorted(st_set):
                    for d_s, r_init, k_at, hj in con_r.execute(
                        """
                        SELECT target_local_date, COALESCE(run_init_utc, ''), COALESCE(knowable_at_utc, ''), hourly_c_json
                        FROM calibration_regional_point_run
                        WHERE station_id = ? AND target_local_date >= ? AND target_local_date <= ?
                          AND remaining_peak_complete = 1
                          AND hourly_c_json IS NOT NULL AND hourly_c_json != ''
                        """,
                        (st_u, q_dtr_lo, end_day),
                    ):
                        dv = PAS.parse_hourly_dtr_c(hj)
                        if dv is not None:
                            eff_u = max(str(r_init), str(k_at)) if k_at else str(r_init)
                            dtr_runs[(st_u, str(d_s))].append((eff_u, float(dv)))
            else:
                try:
                    cur_r = con_r.execute(
                        """
                        SELECT station_id, target_local_date, COALESCE(run_init_utc, ''), COALESCE(knowable_at_utc, ''), hourly_c_json
                        FROM calibration_regional_point_run NOT INDEXED
                        WHERE target_local_date >= ? AND target_local_date <= ?
                          AND remaining_peak_complete = 1
                          AND hourly_c_json IS NOT NULL AND hourly_c_json != ''
                        """,
                        (q_dtr_lo, end_day),
                    )
                except sqlite3.OperationalError:
                    cur_r = con_r.execute(
                        """
                        SELECT station_id, target_local_date, COALESCE(run_init_utc, ''), COALESCE(knowable_at_utc, ''), hourly_c_json
                        FROM calibration_regional_point_run
                        WHERE target_local_date >= ? AND target_local_date <= ?
                          AND remaining_peak_complete = 1
                          AND hourly_c_json IS NOT NULL AND hourly_c_json != ''
                        """,
                        (q_dtr_lo, end_day),
                    )
                for st_r, d_s, r_init, k_at, hj in cur_r:
                    st_u = str(st_r).upper()
                    if st_u not in st_set:
                        continue
                    dv = PAS.parse_hourly_dtr_c(hj)
                    if dv is not None:
                        eff_u = max(str(r_init), str(k_at)) if k_at else str(r_init)
                        dtr_runs[(st_u, str(d_s))].append((eff_u, float(dv)))
        finally:
            con_r.close()

    metar_idx: dict[str, tuple[list[float], list[tuple[float | None, float | None, float | None, float | None]]]] = {}
    if archive_db_path is not None and Path(archive_db_path).is_file():
        q_met_lo = (
            max(d_lo, (date.fromisoformat(min(c_max_d, end_day)) - timedelta(days=1)).isoformat())
            if (cached_metar and c_min_d <= d_lo and len(c_max_d) == 10)
            else d_lo
        )
        sidecar_ok = use_prod_cache and METAR_2YR_SIDECAR_DB.is_file() and q_met_lo <= "2026-12-10"
        by_st_pts: dict[str, dict[float, tuple[float | None, float | None, float | None, float | None]]] = {}
        for st_u in sorted(st_set):
            pts: dict[float, tuple[float | None, float | None, float | None, float | None]] = {}
            if st_u in cached_metar:
                for ts_c, air_c in zip(cached_metar[st_u][0], cached_metar[st_u][1]):
                    pts[float(ts_c)] = air_c
            by_st_pts[st_u] = pts

        if sidecar_ok:
            con_m = sqlite3.connect(f"file:{METAR_2YR_SIDECAR_DB}?mode=ro", uri=True, timeout=30.0)
            con_m.execute("PRAGMA query_only=ON")
            m_lo_iso = f"{q_met_lo}T00:00:00Z"
            m_hi_iso = f"{min(end_day, '2026-12-10')}T23:59:59Z"
            try:
                for st_u in sorted(st_set):
                    pts = by_st_pts[st_u]
                    for vat, rtxt in con_m.execute(
                        """
                        SELECT valid_utc, raw_text FROM metar_full_reports
                        WHERE station = ? AND valid_utc >= ? AND valid_utc <= ?
                          AND raw_text IS NOT NULL AND raw_text != ''
                        ORDER BY valid_utc ASC
                        """,
                        (st_u, m_lo_iso, m_hi_iso),
                    ):
                        t4 = PAS.parse_metar_airmass_4(str(rtxt))
                        if any(x is not None for x in t4):
                            pts[PAS.parse_iso_utc_ts(str(vat))] = t4
            finally:
                con_m.close()

        arch_lo_day = max(q_met_lo, "2026-12-10") if sidecar_ok else q_met_lo
        if arch_lo_day <= end_day:
            con_a = sqlite3.connect(f"file:{archive_db_path}?mode=ro", uri=True, timeout=30.0)
            con_a.execute("PRAGMA query_only=ON")
            lo_iso = f"{arch_lo_day}T00:00:00.000Z"
            hi_iso = f"{end_day}T23:59:59.999Z"
            try:
                for st_u in sorted(st_set):
                    pts = by_st_pts[st_u]
                    for vat, rtxt in con_a.execute(
                        """
                        SELECT valid_at, raw_text FROM reported_trajectory_observations
                        WHERE source_lane = 'awc' AND station_id = ? AND valid_at >= ? AND valid_at <= ?
                          AND raw_text IS NOT NULL AND raw_text != ''
                        ORDER BY valid_at ASC
                        """,
                        (st_u, lo_iso, hi_iso),
                    ):
                        t4 = PAS.parse_metar_airmass_4(str(rtxt))
                        if any(x is not None for x in t4):
                            pts[PAS.parse_iso_utc_ts(str(vat))] = t4
            finally:
                con_a.close()

        for st_u in sorted(st_set):
            s_ts = sorted(by_st_pts[st_u])
            metar_idx[st_u] = (s_ts, [by_st_pts[st_u][t] for t in s_ts])

    if use_prod_cache:
        try:
            P0_RAW_DTR_METAR_CACHE.parent.mkdir(parents=True, exist_ok=True)
            tmp_c = P0_RAW_DTR_METAR_CACHE.with_suffix(".pkl.tmp")
            with tmp_c.open("wb") as fh:
                pickle.dump(
                    {
                        "schema": "p0_judge_dtr_metar_raw_v1",
                        "min_day": min(c_min_d, d_lo) if c_min_d else d_lo,
                        "max_day": max(c_max_d, end_day) if c_max_d else end_day,
                        "stations": sorted(st_set),
                        "dtr_runs": dict(dtr_runs),
                        "metar_idx": metar_idx,
                    },
                    fh,
                    protocol=pickle.HIGHEST_PROTOCOL,
                )
            tmp_c.replace(P0_RAW_DTR_METAR_CACHE)
        except Exception:  # noqa: BLE001
            pass
    return dtr_runs, metar_idx


def _lookup_dtr_asof(dtr_runs: Mapping[tuple[str, str], Sequence[tuple[str, float]]], st_u: str, day_s: str, dec_u: str) -> float | None:
    items = dtr_runs.get((st_u, day_s))
    if not items:
        return None
    vals = [v for eff_u, v in items if not eff_u or eff_u <= dec_u]
    return float(np.median(vals)) if vals else None


def _lookup_air_asof(
    metar_idx: Mapping[str, tuple[Sequence[float], Sequence[tuple[float | None, float | None, float | None, float | None]]]],
    st_u: str,
    dec_ts: float,
) -> dict[str, float] | None:
    pair = metar_idx.get(st_u)
    if not pair:
        return None
    ts_l, air_l = pair
    idx = bisect.bisect_right(ts_l, dec_ts - 60.0) - 1
    td_v = slp_v = uw_v = vw_v = None
    while idx >= 0 and (dec_ts - float(ts_l[idx])) <= 18.0 * 3600.0:
        a0, a1, a2, a3 = air_l[idx]
        if td_v is None and a0 is not None:
            td_v = a0
        if slp_v is None and a1 is not None:
            slp_v = a1
        if uw_v is None and a2 is not None:
            uw_v = a2
        if vw_v is None and a3 is not None:
            vw_v = a3
        if None not in (td_v, slp_v, uw_v, vw_v):
            return {"td_c": float(td_v), "slp_hpa": float(slp_v), "u_wind_mps": float(uw_v), "v_wind_mps": float(vw_v)}
        idx -= 1
    return None


def _apply_v16_s3b_cached(
    combined_records: list[dict[str, Any]],
    *,
    db: Path,
    zones: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Apply strictly causal v16 S3b 0.40C soft-cap + full-day guard with immutable per-record SSD caching."""
    if not combined_records:
        return []
    use_cache = (Path(db) == Path(FPN.DB)) and not os.environ.get("PYTEST_CURRENT_TEST")
    cached_map: dict[tuple[str, str, str], tuple[dict[str, list[float]], dict[str, float]]] = {}
    if use_cache and P0_V16_S3B_MOMENTS_CACHE.is_file():
        try:
            with P0_V16_S3B_MOMENTS_CACHE.open("rb") as fh:
                cdoc = pickle.load(fh)
            if isinstance(cdoc, dict) and cdoc.get("schema") == "p0_judge_v16_s3b_moments_v3":
                cached_map = dict(cdoc.get("entries") or {})
        except Exception:  # noqa: BLE001
            cached_map = {}

    missing: list[dict[str, Any]] = []
    for r in combined_records:
        rk = (str(r["station"]).upper(), str(r["day"]), str(r.get("decision_at_utc") or ""))
        if rk not in cached_map:
            missing.append(r)

    if missing:
        m_start = min(str(r["day"]) for r in missing)
        m_end = max(str(r["day"]) for r in missing)
        v16_miss, _ = FPN._apply_v16_surgical_s3b_and_full_day_guard(
            missing,
            db=Path(db),
            start=m_start,
            end=m_end,
            zones=dict(zones),
            soft_cap_c=NGR.HALF_BUCKET_LLSHIFT_SOFT_CAP_C,
        )
        for r_aft in v16_miss:
            rk = (str(r_aft["station"]).upper(), str(r_aft["day"]), str(r_aft.get("decision_at_utc") or ""))
            dmap = {
                str(fk): float(sv)
                for fk, sv in (r_aft.get("_s3b_capped_by_fam") or {}).items()
                if isinstance(sv, (int, float)) and math.isfinite(float(sv))
            }
            cached_map[rk] = ({str(fk): [float(mv[0]), float(mv[1])] for fk, mv in (r_aft.get("moments") or {}).items()}, dmap)
        if use_cache:
            try:
                P0_V16_S3B_MOMENTS_CACHE.parent.mkdir(parents=True, exist_ok=True)
                tmp_v = P0_V16_S3B_MOMENTS_CACHE.with_suffix(".pkl.tmp")
                with tmp_v.open("wb") as fh:
                    pickle.dump({"schema": "p0_judge_v16_s3b_moments_v3", "entries": cached_map}, fh, protocol=pickle.HIGHEST_PROTOCOL)
                tmp_v.replace(P0_V16_S3B_MOMENTS_CACHE)
            except Exception:  # noqa: BLE001
                pass

    out: list[dict[str, Any]] = []
    for r in combined_records:
        rk = (str(r["station"]).upper(), str(r["day"]), str(r.get("decision_at_utc") or ""))
        nr = dict(r)
        hit = cached_map.get(rk)
        if hit is not None:
            nr["moments"] = {k: list(v) for k, v in hit[0].items()}
            nr["_s3b_delta_by_fam"] = dict(hit[1])
        else:
            nr["_s3b_delta_by_fam"] = {}
        out.append(nr)
    return out


def _cut_0336_utc_ts(d_obj: date) -> float:
    """Canonical Charter 281 daily `03:36:00Z` read-only `fit_p0_ngr` cutoff timestamp."""
    return datetime(d_obj.year, d_obj.month, d_obj.day, 3, 36, 0, tzinfo=timezone.utc).timestamp()


def _fit_one_causal_day_spec(spec: tuple[str, bool]) -> dict[str, Any] | None:
    """Execute one strictly causal `< fit_d` AND `eod_utc <= fit_cut_ts` rolling-60d fit.

    Shared 100% identically between 1-worker and multi-worker fork pools so chunking never alters
    a single floating-point digit (`--workers 1` == `--workers 4` bit-for-bit).
    """
    fit_d_iso, need_ledger = spec
    g = _P0_WF_G
    recs_work = g["recs_work"]
    eod_by_sdo = g["eod_by_sdo"]
    pit_by_fit_d = g["pit_by_fit_d"]
    eval_by_fit_d = g["eval_by_fit_d"]
    window_days = g["window_days"]
    min_train_days = g["min_train_days"]
    t_table = g["t_table"]
    rad_store = g["rad_store"]
    ls_det_idx = g["ls_det_idx"]
    dtr_runs = g["dtr_runs"]
    metar_idx = g["metar_idx"]
    build_ledger_fn = g["build_ledger_fn"]
    n6 = len(NGR.NATIVE_ENSEMBLE_FAMILIES)

    ref_d = date.fromisoformat(fit_d_iso)
    ref_ord = ref_d.toordinal()
    fit_cut_ts = _cut_0336_utc_ts(ref_d)
    win_lo_iso = (ref_d - timedelta(days=window_days)).isoformat()

    train_raw = [
        r for r in recs_work
        if win_lo_iso <= str(r["day"]) < fit_d_iso
        and eod_by_sdo[(str(r["station"]).upper(), int(r["_day_ord"]))] <= fit_cut_ts
    ]
    pit_raw = pit_by_fit_d.get(fit_d_iso) or []
    eval_raw = eval_by_fit_d.get(fit_d_iso) or []
    n_tr_days = len({str(r["day"]) for r in train_raw})
    if (not pit_raw and not eval_raw) or n_tr_days < min_train_days:
        return None

    max_tr_day = max(str(r["day"]) for r in train_raw)
    min_tr_day = min(str(r["day"]) for r in train_raw)
    max_tr_ord = date.fromisoformat(max_tr_day).toordinal()
    if max_tr_ord >= ref_ord or min_tr_day < win_lo_iso:
        raise RuntimeError(f"FAIL_CLOSED_P0_JUDGE_WINDOW_VIOLATION:fit_d={fit_d_iso},train=[{min_tr_day},{max_tr_day}]")

    diff_days = -1
    if eval_raw:
        min_ev_ord = min(int(r["_day_ord"]) for r in eval_raw)
        min_ev_dec_ts = min(float(r["_dec_ts"]) for r in eval_raw)
        max_tr_eod_ts = max(eod_by_sdo[(str(r["station"]).upper(), int(r["_day_ord"]))] for r in train_raw)
        diff_days = max_tr_ord - min_ev_ord
        if diff_days >= 0 or max_tr_eod_ts > min_ev_dec_ts:
            raise RuntimeError(
                f"FAIL_CLOSED_P0_JUDGE_EOD_LEAK:fit_d={fit_d_iso},diff={diff_days},"
                f"max_tr_eod={max_tr_eod_ts}>min_ev_dec={min_ev_dec_ts}"
            )

    aux_b = FPN.fit_v9_aux_stats(train_raw, ref_day=ref_d, terrain_table=t_table)
    ls_ov = FPN.query_long_short_det_as_of(
        ls_det_idx, ref_d, aux_b["det_band_offset"], aux_b,
        max_eod_ts=fit_cut_ts, eod_by_sdo=eod_by_sdo,
    )
    aux = {**aux_b, **ls_ov}
    bias, st_bias, st_mae, fl_mae = aux["bias"], aux["station_bias"], aux["station_mae"], aux["fleet_mae"]

    # Deduplicate combined test records (`pit_raw` + `eval_raw`) by identity while tracking membership
    combined_test_raw: list[dict[str, Any]] = []
    seen_test_keys: set[tuple[str, str, str, bool]] = set()
    for r_t in pit_raw + eval_raw:
        tk = (
            str(r_t["station"]).upper(),
            str(r_t["day"]),
            str(r_t.get("decision_at_utc") or ""),
            bool(r_t.get("is_morn_0730")),
        )
        if tk not in seen_test_keys:
            seen_test_keys.add(tk)
            combined_test_raw.append(r_t)

    train_w, combined_test_w, ens_bo, ens_sk = FPN.with_wn3_family(train_raw, combined_test_raw, aux, ref_d)
    rad_prior = rad_store.as_of(ref_d)
    ic_off = FPN.fit_icon_eps_cycle_offsets(train_w, ref_d)

    b_tr0 = FPN.Batch(
        train_w, bias, station_bias=st_bias, terrain_table=t_table,
        station_mae=st_mae, fleet_mae=fl_mae, station_rad_prior=rad_prior,
        loo_lookup=aux["loo_lookup"], det_band_offset=aux["det_band_offset"],
        sflux_stations=aux["sflux_stations"], inv_mae_power=NGR.DET_INV_MAE_POWER,
        ens_band_offset=ens_bo, ens_skill_mult=ens_sk, icon_eps_cycle_offsets_c=ic_off,
    )
    if not b_tr0.records:
        return None

    # Exact 2-pass production `fit_p0_ngr.py` sequence (`theta0 -> sd_mult -> theta -> sd_mult`)
    theta0 = FPN.fit_theta(b_tr0, None, maxiter=120)
    st_sd_map, tr_sd_arr = FPN.fit_station_sd_mult(b_tr0, theta0, ref_d)
    b_tr0.station_sd_mult = tr_sd_arr
    th_fit = FPN.fit_theta(b_tr0, theta0, maxiter=80)
    st_sd_map, _ = FPN.fit_station_sd_mult(b_tr0, th_fit, ref_d)

    st_ded = FPN.fit_dedicated_station_params(
        train_w, th_fit, bias, station_bias=st_bias, terrain_table=t_table,
        station_mae=st_mae, fleet_mae=fl_mae, station_rad_prior=rad_prior,
        rad_prior_store=rad_store, ref_day=ref_d,
        det_band_offset=aux["det_band_offset"], sflux_stations=aux["sflux_stations"],
        inv_mae_power=NGR.DET_INV_MAE_POWER,
        ens_band_offset=ens_bo, ens_skill_mult=ens_sk,
        icon_eps_cycle_offsets_c=ic_off,
    )

    pit_key_set = {
        (str(r["station"]).upper(), str(r["day"]), str(r.get("decision_at_utc") or ""), bool(r.get("is_morn_0730")))
        for r in pit_raw
    }
    pit_w = [
        r for r in combined_test_w
        if (str(r["station"]).upper(), str(r["day"]), str(r.get("decision_at_utc") or ""), bool(r.get("is_morn_0730"))) in pit_key_set
        and not r.get("is_morn_0730")
    ]
    v16_pit_entries: list[tuple[str, Any, np.ndarray, np.ndarray, list[float]]] = []
    if pit_w:
        by_pit_ev_d: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r_p in pit_w:
            by_pit_ev_d[str(r_p["day"])].append(r_p)
        for ev_d_pit, rlist_pit in sorted(by_pit_ev_d.items()):
            bt_v16_p = FPN.Batch(
                rlist_pit,
                bias, station_bias=st_bias, terrain_table=t_table,
                station_mae=st_mae, fleet_mae=fl_mae, station_rad_prior=rad_prior,
                station_dedicated=st_ded, det_band_offset=aux["det_band_offset"],
                sflux_stations=aux["sflux_stations"], inv_mae_power=NGR.DET_INV_MAE_POWER,
                ens_band_offset=ens_bo, ens_skill_mult=ens_sk, station_sd_mult=st_sd_map,
                copula_calibrator=None, icon_eps_cycle_offsets_c=ic_off,
            )
            if bt_v16_p.records:
                _, _, _, clo_o, chi_o = bt_v16_p.predict_with_cdfs(th_fit)
                ev_ord_pit = date.fromisoformat(ev_d_pit).toordinal()
                eods_pit = [eod_by_sdo[(bt_v16_p.stations[i], ev_ord_pit)] for i in range(len(bt_v16_p.records))]
                v16_pit_entries.append((ev_d_pit, bt_v16_p, clo_o, chi_o, eods_pit))

    if not need_ledger:
        return {
            "fit_d": fit_d_iso,
            "fit_cut_ts": fit_cut_ts,
            "diff_days": diff_days,
            "warm": th_fit,
            "v16_pit_entries": v16_pit_entries,
            "has_eval": False,
        }

    led_day = build_ledger_fn(
        ref_d, fit_cut_ts=fit_cut_ts, aux=aux, ens_bo=ens_bo, ens_sk=ens_sk, icon_cyc_off=ic_off,
        th_vec=th_fit, st_sd_map=st_sd_map, rad_prior_map=rad_prior, st_ded_map=st_ded,
    )

    max_test_ev_ord = max((int(r["_day_ord"]) for r in combined_test_w), default=ref_ord)
    max_test_dec_ts = max((float(r["_dec_ts"]) for r in combined_test_w), default=fit_cut_ts)
    # Forecast-only as-of index (`ZERO` `y_c` truth read!) covering `[ref_ord - 5, max_test_ev_ord)` with `ts_p <= max_test_dec_ts`
    inter_fc_raw = [
        r for r in recs_work
        if (ref_ord - 5) <= int(r["_day_ord"]) <= max_test_ev_ord
        and float(r["_dec_ts"]) <= max_test_dec_ts
    ]
    inter_fc_w = FPN.attach_wn3_family_moments(
        inter_fc_raw,
        is_train=False,
        bias_fleet=float((bias or {}).get(NGR.WN3_PRODUCT, 0.0)),
        st_bias_map=(st_bias or {}).get(NGR.WN3_PRODUCT) or {},
        loo_lookup=aux.get("loo_lookup") or {},
        det_bo_wn3=(aux.get("det_band_offset") or {}).get(NGR.WN3_PRODUCT) or {},
    )
    fc_asof_idx: dict[tuple[str, int], list[tuple[float, float]]] = defaultdict(list)
    for r_fc in inter_fc_w:
        do_fc = int(r_fc["_day_ord"])
        pool_fc = [float(v) for v in (r_fc.get("det") or {}).values() if math.isfinite(float(v))] + [
            float(mv[0]) for mv in (r_fc.get("moments") or {}).values() if mv and math.isfinite(float(mv[0]))
        ]
        if pool_fc:
            fc_asof_idx[(str(r_fc["station"]).upper(), do_fc)].append((float(r_fc["_dec_ts"]), float(np.median(pool_fc))))
    for k_fc in fc_asof_idx:
        fc_asof_idx[k_fc].sort(key=lambda x: x[0])

    shifted_test: list[dict[str, Any]] = []
    for r in combined_test_w:
        st_u = str(r["station"]).upper()
        d_s = str(r["day"])
        d_o_r = int(r["_day_ord"])
        du = str(r.get("decision_at_utc") or f"{d_s}T00:00:00Z")
        dts = float(r["_dec_ts"])
        bd = str(r.get("band") or NGR.lead_band(r.get("hours")) or "lt12")
        det_v = dict(r.get("det") or {})
        mom_v = {k: list(v) for k, v in (r.get("moments") or {}).items()}
        pool = [float(v) for v in det_v.values() if math.isfinite(float(v))] + [float(mv[0]) for mv in mom_v.values() if mv and math.isfinite(float(mv[0]))]
        fc_tmax = float(np.median(pool)) if pool else None
        sig_fc = float(np.std(pool)) if len(pool) >= 3 else 0.8
        dtr_v = _lookup_dtr_asof(dtr_runs, st_u, d_s, du)
        air_v = _lookup_air_asof(metar_idx, st_u, dts)
        # `st_bias` was strictly fitted on `eod_utc <= fit_cut_ts <= dts`, so zero unsettled truth is present
        bcal_causal = PAS.compute_causal_bcal_asof(
            ledger=led_day, station_id=st_u, target_day=d_s, decision_at_utc=du,
            fleet_bias_map=bias, station_bias_map=st_bias,
        )
        prev_fcs = [v for ts_p, v in fc_asof_idx.get((st_u, d_o_r - 1), ()) if ts_p <= dts]
        prev_fc_asof = prev_fcs[-1] if prev_fcs else None
        dec_loc_fc_asof: float | None = None
        if air_v is not None:
            tz_r = str(((led_day.get("stations") or {}).get(st_u) or {}).get("tz") or "UTC")
            dec_loc_ord = datetime.fromtimestamp(dts, tz=timezone.utc).astimezone(ZoneInfo(tz_r)).date().toordinal()
            if dec_loc_ord < d_o_r:
                loc_fcs = [v for ts_p, v in fc_asof_idx.get((st_u, dec_loc_ord), ()) if ts_p <= dts]
                dec_loc_fc_asof = loc_fcs[-1] if loc_fcs else None
        sh174 = PAS.compute_station_coarse_shifts_v17_4(
            ledger=led_day, station_id=st_u, target_day=d_s, decision_at_utc=du,
            fc_tmax_c=fc_tmax, dtr_fc_c=dtr_v, sigma_ens_fc_c=sig_fc,
            airmass_obs=air_v, ens_fams=tuple(mom_v.keys()), det_prods=tuple(det_v.keys()),
            b_cal_by_model=bcal_causal, strict_as_of=True,
            prev_fc_tmax_c=prev_fc_asof, dec_loc_fc_tmax_c=dec_loc_fc_asof,
            prev_fc_source=("wf_asof_history" if prev_fc_asof is not None else None),
            is_dedicated_basin=bool(isinstance(st_ded.get(st_u), Mapping) and "bw" in st_ded[st_u]),
        )
        s3b_d_map = r.get("_s3b_delta_by_fam") or {}
        for dk, dc in (sh174.get("shifts") or {}).items():
            if dk in PAS.COARSE_GLOBAL_DET and dk in det_v:
                det_v[dk] = float(det_v[dk]) + float(dc)
            if dk in PAS.CANONICAL_6_FAMS and dk in mom_v:
                orig_m = float(mom_v[dk][0])
                s3b_f = float(s3b_d_map.get(dk, 0.0))
                mom_v[dk][0] = PAS.apply_s3b_overlap_deduct(orig_m - s3b_f, 0.0, float(dc), orig_m, NGR.HALF_BUCKET_LLSHIFT_SOFT_CAP_C)
        b3a = PAS.compute_station_band_resid_shifts_b3a(
            ledger=led_day, station_id=st_u, target_day=d_s, decision_at_utc=du,
            band=bd, ens_fams=tuple(mom_v.keys()), det_prods=tuple(det_v.keys()),
        )
        for dk, dc in (b3a.get("det_shifts") or {}).items():
            if dk in PAS.B3A_DET_MODELS and dk in det_v:
                det_v[dk] = float(det_v[dk]) + float(dc)
        for ek, dc in (b3a.get("ens_shifts") or {}).items():
            if ek in PAS.B3A_ENS_MODELS and ek in mom_v:
                mom_v[ek][0] = float(mom_v[ek][0]) + float(dc)
        nr = dict(r)
        nr["det"] = det_v
        nr["moments"] = mom_v
        shifted_test.append(nr)

    bt_sh = FPN.Batch(
        shifted_test, bias, station_bias=st_bias, terrain_table=t_table,
        station_mae=st_mae, fleet_mae=fl_mae, station_rad_prior=rad_prior,
        station_dedicated=st_ded, det_band_offset=aux["det_band_offset"],
        sflux_stations=aux["sflux_stations"], inv_mae_power=NGR.DET_INV_MAE_POWER,
        ens_band_offset=ens_bo, ens_skill_mult=ens_sk, station_sd_mult=st_sd_map,
        copula_calibrator=None, icon_eps_cycle_offsets_c=ic_off,
    )
    tx = NGR.centre_terms(
        th_fit, m=bt_sh.m, has=bt_sh.has, F=bt_sh.F, L=bt_sh.L, rad=bt_sh.rad,
        w_prior=bt_sh.w_prior, rad_prior=bt_sh.rad_prior, s=bt_sh.s, Z=bt_sh.Z,
        sd_det=bt_sh.sd_det, is_f=bt_sh.is_f, cld_lat=bt_sh.cld_lat,
        peak_off_noon=bt_sh.peak_off_noon, lapse_rad=bt_sh.lapse_rad,
    )
    rt = np.where(
        bt_sh.ded_mask,
        bt_sh.ded_c0 + bt_sh.ded_bw * np.maximum(bt_sh.rad, 0.0) + bt_sh.ded_bc * np.minimum(bt_sh.rad, 0.0),
        tx["rad_warm"] + tx["rad_cold"] + tx["rad_prior"] + tx["cloud_lat"] + tx["peak_off_noon"],
    )
    mu175 = tx["mu_e"] + tx["a"] + tx["f_pull"] + rt + tx["lapse_rad"]
    sd0_x, _ = NGR.raw_sd_batch(
        th_fit, m=bt_sh.m, s=bt_sh.s, F=bt_sh.F, Z=bt_sh.Z, L=bt_sh.L, rad=bt_sh.rad,
        pi=tx["pi"], tot=tx["tot"], mu_e=tx["mu_e"], fw=tx["f_weight"], is_f=bt_sh.is_f,
        dedicated_mask=bt_sh.ded_mask, dedicated_sd_mult=bt_sh.ded_sd_mult,
        station_sd_mult=bt_sh.station_sd_mult, log_wind=bt_sh.log_wind,
    )
    led_ortho_slim = {
        "schema": led_day["schema"],
        "ref_day": led_day["ref_day"],
        "ortho_hyperparams": led_day["ortho_hyperparams"],
        "stations": {
            st_k: {"tz": blk["tz"], "ortho_state": blk["ortho_state"]}
            for st_k, blk in (led_day.get("stations") or {}).items()
        },
    }
    eval_key_set = {
        (str(r["station"]).upper(), str(r["day"]), str(r.get("decision_at_utc") or ""), bool(r.get("is_morn_0730")))
        for r in eval_raw
    }
    return {
        "fit_d": fit_d_iso,
        "fit_cut_ts": fit_cut_ts,
        "diff_days": diff_days,
        "warm": th_fit.copy(),
        "v16_pit_entries": v16_pit_entries,
        "has_eval": bool(eval_raw),
        "eval_key_set": eval_key_set,
        "bt_sh": bt_sh,
        "mu175": mu175,
        "sd0_x": sd0_x,
        "pi6": tx["pi"][:, :n6].copy(),
        "led_ortho": led_ortho_slim,
        "hook_ctx": (
            {
                "aux": aux,
                "ens_bo": ens_bo,
                "ens_sk": ens_sk,
                "ic_off": ic_off,
                "st_sd_map": st_sd_map,
                "rad_prior": rad_prior,
                "st_ded": st_ded,
                "b_tr0": b_tr0,
                "led_day": led_day,
            }
            if g.get("keep_hook_ctx")
            else None
        ),
    }


def _p0_wf_worker_chunk(chunk_specs: list[tuple[str, bool]]) -> list[dict[str, Any]]:
    """Fork worker executing independent strictly causal rolling-60d fits for a chunk of `fit_d` specs."""
    out_days: list[dict[str, Any]] = []
    for spec in chunk_specs:
        res = _fit_one_causal_day_spec(spec)
        if res is not None:
            out_days.append(res)
    return out_days


def run_strict_60d_p0_v17_7_walkforward(
    all_records: Sequence[Mapping[str, Any]],
    *,
    eval_days: Sequence[str],
    tz_by_station: Mapping[str, str],
    window_days: int = FPN.WINDOW_DAYS,
    min_train_days: int = FPN.MIN_TRAIN_DAYS,
    det_history: Mapping[str, list[tuple[date, float, dict[str, float]]]] | None = None,
    extra_eval_records_by_day: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    static_base_path: Path | None = NGR.STATIC_BASE_PATH_V17,
    regional_db_path: Path | None = NGR._DEFAULT_REGIONAL_DB_PATH,
    archive_db_path: Path | None = NGR._DEFAULT_ARCHIVE_DB_PATH,
    ssot_db_path: Path | None = FPN.DB,
    apply_v16_s3b_guard: bool = True,
    terrain_table: Mapping[str, Any] | None = None,
    candidate_theta_hook: Callable[[dict[str, Any]], np.ndarray] | None = None,
    workers: int = 1,
    verbose: bool = True,
) -> dict[str, Any]:
    """Canonical strict `< day` rolling-60d `P0 v17.7` walk-forward engine (shared by P0 Judge & L2 Panel v2).

    Hard invariants asserted on every single day `day`:
      - `train_raw` strictly satisfies `(day - window_days) <= r['day'] < day` (`max_fit_end_minus_eval_day <= -1`).
      - All v17.4 TARGET_4D / Tier-1 DiD, v17.5 B3a, and v17.6/v17.7 Ortho4 histories strictly filter
        `(ords < d_o) & (eods <= dec_ts)` with causal `< day` `b_cal` (`0` future leakage).
    """
    if int(window_days) != FPN.WINDOW_DAYS:
        raise ValueError(f"NON_CANONICAL_WINDOW_DAYS:{window_days}!={FPN.WINDOW_DAYS}")

    eval_days_sorted = sorted({str(d) for d in eval_days})
    if not eval_days_sorted:
        return {"days": [], "n_scored": 0, "predictions": [], "max_fit_end_minus_eval_day": -1}

    min_eval_d = eval_days_sorted[0]
    max_eval_d = eval_days_sorted[-1]
    hist_start = (date.fromisoformat(min_eval_d) - timedelta(days=max(window_days + 20, 145))).isoformat()

    recs_work: list[dict[str, Any]] = [
        copy.deepcopy(dict(r))
        for r in all_records
        if hist_start <= str(r.get("day") or "") <= max_eval_d
    ]
    recs_work.sort(key=lambda r: (str(r["station"]).upper(), str(r["day"]), str(r.get("decision_at_utc") or "")))

    extra_by_d: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if extra_eval_records_by_day:
        for d_k, xlist in extra_eval_records_by_day.items():
            if min_eval_d <= str(d_k) <= max_eval_d:
                for xr in xlist:
                    extra_by_d[str(d_k)].append(copy.deepcopy(dict(xr)))

    if apply_v16_s3b_guard and ssot_db_path is not None and Path(ssot_db_path).is_file():
        combined_for_v16 = recs_work + [xr for d_k in sorted(extra_by_d) for xr in extra_by_d[d_k]]
        combined_for_v16.sort(key=lambda r: (str(r["station"]).upper(), str(r["day"]), str(r.get("decision_at_utc") or "")))
        v16_out = _apply_v16_s3b_cached(combined_for_v16, db=Path(ssot_db_path), zones=dict(tz_by_station))
        recs_work = [r for r in v16_out if not r.get("is_morn_0730")]
        extra_by_d.clear()
        for r in v16_out:
            if r.get("is_morn_0730"):
                extra_by_d[str(r["day"])].append(r)

    t_table = terrain_table if terrain_table is not None else NGR.load_terrain_table()
    rad_store = FPN.ThreeYearRadPriorStore(t_table)
    det_hist_clean: dict[str, list[tuple[date, float, dict[str, float]]]] = {}
    if det_history:
        for st_k, items in det_history.items():
            det_hist_clean[str(st_k).upper()] = [
                (d_obj, float(yv), dict(pmap))
                for (d_obj, yv, pmap) in items
                if d_obj.isoformat() <= max_eval_d
            ]
    ls_det_idx = FPN.build_aligned_long_short_det_index(det_hist_clean, recs_work, t_table)

    all_stations = sorted({str(r["station"]).upper() for r in recs_work} | {str(s).upper() for s in tz_by_station})
    from bayes_basket_target import listing_forecast_f_terrain as _ter  # noqa: PLC0415

    static_det_l1_off: dict[tuple[str, str], float | None] = {}
    for st_u in all_stations:
        for p in PAS.B3A_DET_MODELS:
            if NGR._product_retired_for_station(p, st_u) or NGR.det_lsm_weight(p, st_u, t_table) <= 0.0:
                static_det_l1_off[(st_u, p)] = None
            else:
                off_c = _ter.offset_c(t_table, system_id=NGR.SYSTEM_IDS[p], station_id=st_u) if (t_table is not None and NGR.SYSTEM_IDS.get(p)) else None
                static_det_l1_off[(st_u, p)] = float(off_c) if off_c is not None else 0.0

    dtr_runs, metar_idx = _load_bulk_dtr_and_metar_ro(
        stations=all_stations,
        start_day=min_eval_d,
        end_day=max_eval_d,
        regional_db_path=regional_db_path,
        archive_db_path=archive_db_path,
    )

    sb_doc: dict[str, Any] = {"stations": {}}
    if static_base_path is not None and Path(static_base_path).is_file():
        loaded_sb = json.loads(Path(static_base_path).read_text(encoding="utf-8"))
        if PAS.verify_static_base_artifact(loaded_sb):
            sb_doc = loaded_sb

    # Stamp `_day_ord` and `_dec_ts` once and build per-(station, day_ord) EOD UTC timestamps
    by_sd_recs: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in recs_work:
        d_s_r = str(r["day"])
        r["_day_ord"] = date.fromisoformat(d_s_r).toordinal()
        r["_dec_ts"] = PAS.parse_iso_utc_ts(str(r.get("decision_at_utc") or f"{d_s_r}T00:00:00Z"))
        by_sd_recs[(str(r["station"]).upper(), d_s_r)].append(r)
    for d_x, xlist in extra_by_d.items():
        d_o_x = date.fromisoformat(str(d_x)).toordinal()
        for xr in xlist:
            xr["_day_ord"] = d_o_x
            xr["_dec_ts"] = PAS.parse_iso_utc_ts(str(xr.get("decision_at_utc") or f"{d_x}T00:00:00Z"))

    eod_by_sdo: dict[tuple[str, int], float] = {}
    for (st_u, d_s), _rlist in sorted(by_sd_recs.items()):
        d_o = date.fromisoformat(d_s).toordinal()
        tz_s = str(tz_by_station.get(st_u) or ((sb_doc.get("stations") or {}).get(st_u) or {}).get("tz") or "UTC")
        tz_obj = ZoneInfo(tz_s)
        d_dt = date.fromisoformat(d_s)
        eod_by_sdo[(st_u, d_o)] = datetime(d_dt.year, d_dt.month, d_dt.day, 23, 59, 59, tzinfo=tz_obj).astimezone(timezone.utc).timestamp()
    for d_x, xlist in extra_by_d.items():
        d_o_x = date.fromisoformat(str(d_x)).toordinal()
        d_dt_x = date.fromisoformat(str(d_x))
        for xr in xlist:
            st_x = str(xr["station"]).upper()
            if (st_x, d_o_x) not in eod_by_sdo:
                tz_s = str(tz_by_station.get(st_x) or ((sb_doc.get("stations") or {}).get(st_x) or {}).get("tz") or "UTC")
                eod_by_sdo[(st_x, d_o_x)] = datetime(d_dt_x.year, d_dt_x.month, d_dt_x.day, 23, 59, 59, tzinfo=ZoneInfo(tz_s)).astimezone(timezone.utc).timestamp()
    for st_h, items_h in det_hist_clean.items():
        tz_s = str(tz_by_station.get(st_h) or ((sb_doc.get("stations") or {}).get(st_h) or {}).get("tz") or "UTC")
        tz_obj = ZoneInfo(tz_s)
        for d_obj_h, _yv_h, _pm_h in items_h:
            o_h = d_obj_h.toordinal()
            if (st_h, o_h) not in eod_by_sdo:
                eod_by_sdo[(st_h, o_h)] = datetime(d_obj_h.year, d_obj_h.month, d_obj_h.day, 23, 59, 59, tzinfo=tz_obj).astimezone(timezone.utc).timestamp()

    def _build_causal_ledger_for_day(
        ref_d: date,
        *,
        fit_cut_ts: float,
        aux: Mapping[str, Any],
        ens_bo: Mapping[str, Any],
        ens_sk: Mapping[str, Any],
        icon_cyc_off: Mapping[str, Any],
        th_vec: np.ndarray,
        st_sd_map: Mapping[str, float],
        rad_prior_map: Mapping[str, float],
        st_ded_map: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Build strictly `< ref_d` AND `eod_utc <= fit_cut_ts` (forecast `dec_ts <= fit_cut_ts`) in-memory ledger."""
        ref_ord = ref_d.toordinal()
        fleet_b = aux["bias"]
        st_b = aux["station_bias"]
        det_bo = aux["det_band_offset"]
        st_mae = aux["station_mae"]
        fl_mae = aux["fleet_mae"]
        sflux_sts = aux["sflux_stations"]
        beta_by_fam = {fam: float(th_vec[j]) for j, fam in enumerate(NGR.FAMILIES)}
        w0_fit = float(th_vec[len(NGR.FAMILIES) + 1])
        sq_cap = float(PAS.DEFAULT_V17_6_ORTHO_HYPERPARAMS["skill_sq_cap_c2"])

        stations_out: dict[str, Any] = {}
        for st_u in all_stations:
            sb_st = (sb_doc.get("stations") or {}).get(st_u) or {}
            tz_s = str(tz_by_station.get(st_u) or sb_st.get("tz") or "UTC")
            tz_obj = ZoneInfo(tz_s)
            ded_cfg = st_ded_map.get(st_u)
            is_ded_sided = bool(isinstance(ded_cfg, Mapping) and "bw" in ded_cfg)

            fc_st: dict[int, float] = {}
            sig_st: dict[int, float] = {}
            dtr_st: dict[int, float] = {}
            t1_x6_st: dict[int, list[float]] = {}
            err_st: dict[str, dict[int, float]] = defaultdict(dict)

            for o in range(ref_ord - 140, ref_ord):
                d_s = date.fromordinal(o).isoformat()
                rlist_raw = by_sd_recs.get((st_u, d_s))
                if not rlist_raw:
                    continue
                rlist_asof = [rec for rec in rlist_raw if float(rec["_dec_ts"]) <= fit_cut_ts]
                if not rlist_asof:
                    continue
                best_r = sorted(rlist_asof, key=lambda x: str(x.get("decision_at_utc") or ""))[-1]
                du_b = str(best_r.get("decision_at_utc") or f"{d_s}T00:00:00Z")
                dec_ts_b = float(best_r["_dec_ts"])
                settled_ok = eod_by_sdo.get((st_u, o), float("inf")) <= fit_cut_ts
                yv = best_r.get("y_c") if settled_ok else None
                y_ok = settled_ok and yv is not None and math.isfinite(float(yv))
                y_f = float(yv) if y_ok else 0.0
                vals_fc: list[float] = []
                for p, v in (best_r.get("det") or {}).items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                        vals_fc.append(float(v))
                        if y_ok and p in PAS.COARSE_GLOBAL_DET:
                            off_static = static_det_l1_off.get((st_u, p))
                            if off_static is not None:
                                err_st[p][o] = y_f - (float(v) + off_static)
                for fam, mv in (best_r.get("moments") or {}).items():
                    if isinstance(mv, (list, tuple)) and mv and math.isfinite(float(mv[0])):
                        vals_fc.append(float(mv[0]))
                        if y_ok and fam in PAS.CANONICAL_6_FAMS:
                            err_st[fam][o] = y_f - float(mv[0])
                if vals_fc:
                    fc_v = float(np.median(vals_fc))
                    sig_v = float(np.std(vals_fc)) if len(vals_fc) >= 3 else 0.8
                    fc_st[o] = fc_v
                    sig_st[o] = sig_v
                    dv = _lookup_dtr_asof(dtr_runs, st_u, d_s, du_b)
                    if dv is not None:
                        dtr_st[o] = dv
                    fc_prev = fc_st.get(o - 1)
                    dt_adv = (fc_v - float(fc_prev)) if fc_prev is not None else 0.0
                    d_dt = date.fromordinal(o)
                    cut6_ts = min(dec_ts_b, datetime(d_dt.year, d_dt.month, d_dt.day, 6, 0, tzinfo=tz_obj).astimezone(timezone.utc).timestamp())
                    air6 = _lookup_air_asof(metar_idx, st_u, cut6_ts)
                    if air6 is not None:
                        t1_x6_st[o] = [
                            round(fc_v, 4), round(dt_adv, 4), round(fc_v - air6["td_c"], 4),
                            round(air6["slp_hpa"], 4), round(air6["u_wind_mps"], 4), round(air6["v_wind_mps"], 4),
                        ]

            dtr_vals_hist = [dtr_st[o] for o in range(ref_ord - 140, ref_ord) if o in dtr_st]
            med_dtr = float(np.median(dtr_vals_hist)) if dtr_vals_hist else 6.0
            t4_by_o: dict[int, list[float]] = {}
            t4_45: list[list[float]] = []
            t1_45: list[list[float]] = []
            for o in range(ref_ord - 140, ref_ord):
                if o not in fc_st:
                    continue
                fcv = fc_st[o]
                fcp = fc_st.get(o - 1)
                dta = (fcv - fcp) if fcp is not None else 0.0
                dv = dtr_st.get(o)
                v4_raw = [fcv, (dv if dv is not None else float("nan")), dta, sig_st.get(o, 0.8)]
                t4_by_o[o] = [fcv, (dv if dv is not None else med_dtr), dta, sig_st.get(o, 0.8)]
                if o >= ref_ord - 45:
                    t4_45.append(v4_raw)
                    if o in t1_x6_st:
                        t1_45.append(t1_x6_st[o])

            sc_t4 = PAS.compute_dual_anchor_scale(np.asarray(t4_45, float), PAS.TARGET4_PHYS_FLOORS) if t4_45 else np.asarray(PAS.TARGET4_PHYS_FLOORS)
            sc_t1 = PAS.compute_dual_anchor_scale(np.asarray(t1_45, float), PAS.TIER1_6D_PHYS_FLOORS) if t1_45 else np.asarray(PAS.TIER1_6D_PHYS_FLOORS)

            raw_sb_o = list(sb_st.get("ecmwf_2yr_ords") or ())
            raw_sb_eo = list(sb_st.get("ecmwf_2yr_eods") or ())
            raw_sb_er = list(sb_st.get("ecmwf_2yr_errs") or ())
            raw_sb_x6 = list(sb_st.get("ecmwf_2yr_x6") or ())
            keep_sb = [i for i, o in enumerate(raw_sb_o) if int(o) < ref_ord and float(raw_sb_eo[i]) <= fit_cut_ts]
            sb_o, sb_eo, sb_er, sb_x6 = PAS.align_static_tier1_x6_causal(
                [int(raw_sb_o[i]) for i in keep_sb],
                [float(raw_sb_eo[i]) for i in keep_sb],
                [float(raw_sb_er[i]) for i in keep_sb],
                [raw_sb_x6[i] for i in keep_sb],
            )
            n_sb = len(sb_o)
            a_ords = list(sb_o)
            a_eods = list(sb_eo[:n_sb])
            a_errs = list(sb_er[:n_sb])
            a_x6 = list(sb_x6[:n_sb])
            a_iraw = [True] * n_sb
            seen_a = set(a_ords)
            for o, err_v in sorted(err_st.get(PAS.TIER1_ANCHOR_FAM, {}).items()):
                if o < ref_ord and o not in seen_a and o in t1_x6_st and eod_by_sdo.get((st_u, o), float("inf")) <= fit_cut_ts:
                    a_ords.append(o)
                    a_eods.append(eod_by_sdo[(st_u, o)])
                    a_errs.append(round(err_v, 4))
                    a_x6.append(t1_x6_st[o])
                    a_iraw.append(False)
            oidx = sorted(range(len(a_ords)), key=lambda idx: a_ords[idx])
            t1_blk = (
                {
                    "ords": [a_ords[i] for i in oidx],
                    "eods": [a_eods[i] for i in oidx],
                    "errs": [a_errs[i] for i in oidx],
                    "x6": [a_x6[i] for i in oidx],
                    "is_raw": [a_iraw[i] for i in oidx],
                }
                if oidx else None
            )

            mpools: dict[str, Any] = {}
            for mk in PAS.COARSE_GLOBAL_DET + PAS.CANONICAL_6_FAMS:
                emap = err_st.get(mk) or {}
                mo = [
                    o for o in sorted(emap)
                    if (ref_ord - 125) <= o < ref_ord
                    and o in t4_by_o
                    and eod_by_sdo.get((st_u, o), float("inf")) <= fit_cut_ts
                ]
                if mo:
                    mpools[mk] = {
                        "ords": mo,
                        "eods": [eod_by_sdo[(st_u, o)] for o in mo],
                        "errs": [round(emap[o], 4) for o in mo],
                        "x4": [t4_by_o[o] for o in mo],
                    }

            bcal_settled: dict[str, float] = {}
            for mk in PAS.COARSE_GLOBAL_DET + PAS.CANONICAL_6_FAMS:
                sb_m = (st_b.get(mk) or {}).get(st_u)
                bf = float(fleet_b.get(mk, 0.0))
                if isinstance(sb_m, (list, tuple)) and len(sb_m) >= 2:
                    bcal_settled[mk] = round(bf + float(sb_m[1]) * (float(sb_m[0]) - bf), 4)
                elif mk in mpools and len(mpools[mk]["ords"]) >= 3:
                    mp_o = np.asarray(mpools[mk]["ords"], float)
                    mp_e = np.asarray(mpools[mk]["errs"], float)
                    w_bg = 0.5 ** (np.maximum(0.0, float(ref_ord) - mp_o) / 40.0)
                    bcal_settled[mk] = round(PAS.huber_m_estimate(mp_e, w_bg, 1.5, 1.0), 4)
                elif mk in fleet_b:
                    bcal_settled[mk] = round(bf, 4)

            # B3a & Ortho4 strictly `< ref_ord` AND `eod_utc <= fit_cut_ts` / `dec_ts <= fit_cut_ts`
            b3a_det: dict[str, dict[str, dict[int, float]]] = {}
            b3a_ens: dict[str, dict[str, dict[int, float]]] = {}
            sq_w_d: dict[int, list[float]] = {}
            sq_6_d: dict[int, list[float]] = {}
            dhr_d: dict[int, list[float]] = {}
            mu0_d: dict[int, float] = {}
            fc_rows_st: list[tuple[Any, ...]] = []

            for o in range(ref_ord - 140, ref_ord):
                d_s = date.fromordinal(o).isoformat()
                recs_sd_raw = by_sd_recs.get((st_u, d_s))
                if not recs_sd_raw:
                    continue
                recs_sd = [rec for rec in recs_sd_raw if float(rec["_dec_ts"]) <= fit_cut_ts]
                if not recs_sd:
                    continue
                settled_o = eod_by_sdo.get((st_u, o), float("inf")) <= fit_cut_ts
                for rec in recs_sd:
                    b_nm = str(rec.get("band") or NGR.lead_band(rec.get("hours")) or "lt12").strip()
                    ry = rec.get("y_c") if settled_o else None
                    ry_ok = settled_o and ry is not None and math.isfinite(float(ry))
                    ry_f = float(ry) if ry_ok else 0.0
                    rec_det = rec.get("det") or {}
                    rec_mom = rec.get("moments") or {}
                    ic_fl = rec.get("icon_eps_is_6h_cycle")

                    if ry_ok and b_nm in PAS.B3A_BAND_RESID_ACTIVE_BANDS:
                        for p in PAS.B3A_DET_MODELS:
                            rv = rec_det.get(p)
                            if not isinstance(rv, (int, float)) or isinstance(rv, bool) or not math.isfinite(float(rv)):
                                continue
                            off_static = static_det_l1_off.get((st_u, p))
                            if off_static is None:
                                continue
                            vl1 = float(rv) + off_static
                            bf = float(fleet_b.get(p, 0.0))
                            sbe = (st_b.get(p) or {}).get(st_u)
                            beff = (bf + float(sbe[1]) * (float(sbe[0]) - bf)) if (isinstance(sbe, (list, tuple)) and len(sbe) >= 2) else bf
                            bop = float((det_bo.get(p) or {}).get(b_nm, 0.0))
                            b3a_det.setdefault(b_nm, {}).setdefault(p, {})[o] = round(ry_f - (vl1 + bop + beff), 4)
                            if p == NGR.WN3_PRODUCT:
                                sbe_w = (st_b.get(p) or {}).get(st_u)
                                mcw = NGR.wn3_calibrated_mean(float(rv), band=b_nm, bias_fleet=float(fleet_b.get(p, 0.0)), det_band_offset_wn3=det_bo.get(p), station_bias_entry=(sbe_w if isinstance(sbe_w, (list, tuple)) and len(sbe_w) >= 2 else None))
                                ebw = float((ens_bo.get(NGR.WN3_FAMILY) or {}).get(b_nm, 0.0))
                                b3a_ens.setdefault(b_nm, {}).setdefault(NGR.WN3_FAMILY, {})[o] = round(ry_f - (mcw + ebw), 4)
                        for fam in PAS.CANONICAL_6_FAMS:
                            mv = rec_mom.get(fam)
                            if isinstance(mv, (list, tuple)) and mv and math.isfinite(float(mv[0])):
                                muf = float(mv[0])
                                if fam == "DWD_ICON_EPS" and isinstance(icon_cyc_off, Mapping):
                                    if ic_fl == 1:
                                        muf += float(icon_cyc_off.get("delta_6h_c", 0.0))
                                    elif ic_fl == 0:
                                        muf += float(icon_cyc_off.get("delta_3h_c", 0.0))
                                ebf = float((ens_bo.get(fam) or {}).get(b_nm, 0.0))
                                b3a_ens.setdefault(b_nm, {}).setdefault(fam, {})[o] = round(ry_f - (muf + ebf), 4)

                    mw_o = mcal_wo = None
                    rw_w = rec_det.get(NGR.WN3_PRODUCT)
                    if isinstance(rw_w, (int, float)) and not isinstance(rw_w, bool) and math.isfinite(float(rw_w)):
                        sbe_w = (st_b.get(NGR.WN3_PRODUCT) or {}).get(st_u)
                        mcal_wo = NGR.wn3_calibrated_mean(float(rw_w), band=b_nm, bias_fleet=float(fleet_b.get(NGR.WN3_PRODUCT, 0.0)), det_band_offset_wn3=det_bo.get(NGR.WN3_PRODUCT), station_bias_entry=(sbe_w if isinstance(sbe_w, (list, tuple)) and len(sbe_w) >= 2 else None))
                        mw_o = mcal_wo + float((ens_bo.get(NGR.WN3_FAMILY) or {}).get(b_nm, 0.0))
                    raw_mom6 = {
                        fam_m: [float(mv_m[0]), max(float(mv_m[1]) if len(mv_m) >= 2 and math.isfinite(float(mv_m[1])) else 1.0, 0.1)]
                        for fam_m, mv_m in rec_mom.items()
                        if fam_m in PAS.CANONICAL_6_FAMS and isinstance(mv_m, (list, tuple)) and mv_m and math.isfinite(float(mv_m[0]))
                    }
                    pri6_list = NGR.family_priors(
                        raw_mom6,
                        system_weights=rec.get("system_weights"),
                        family_by_system=rec.get("family_by_system"),
                    ) if raw_mom6 else []
                    pri6 = dict(zip(NGR.FAMILIES, pri6_list))
                    num6 = den6 = 0.0
                    for fam in PAS.CANONICAL_6_FAMS:
                        mv = raw_mom6.get(fam)
                        if mv is not None:
                            muf = float(mv[0])
                            if fam == "DWD_ICON_EPS" and isinstance(icon_cyc_off, Mapping):
                                if ic_fl == 1:
                                    muf += float(icon_cyc_off.get("delta_6h_c", 0.0))
                                elif ic_fl == 0:
                                    muf += float(icon_cyc_off.get("delta_3h_c", 0.0))
                            muf += float((ens_bo.get(fam) or {}).get(b_nm, 0.0))
                            skf = float((ens_sk.get(fam) or {}).get(st_u, 1.0))
                            p_base = float(pri6.get(fam, 0.0))
                            if p_base <= 0.0:
                                continue
                            pif = p_base * max(skf, 1e-4) * math.exp(max(-8.0, min(8.0, beta_by_fam.get(fam, 0.0))))
                            num6 += pif * muf
                            den6 += pif
                    m6_o = (num6 / den6) if den6 > 1e-12 else None
                    if mw_o is not None and m6_o is not None:
                        dhr_d.setdefault(o, []).append(mw_o - m6_o)
                        if o >= ref_ord - 80:
                            if ry_ok:
                                sq_w_d.setdefault(o, []).append(min((ry_f - mw_o) ** 2, sq_cap))
                                sq_6_d.setdefault(o, []).append(min((ry_f - m6_o) ** 2, sq_cap))
                            if b_nm in ("far", "near", "lt12") and mcal_wo is not None and not is_ded_sided:
                                hrs_o = rec.get("hours")
                                L_o = float(NGR.lead_covariate(hrs_o if hrs_o is not None else 12.0))
                                pk_o = rec.get("peak_local_hour")
                                rmult = NGR.MIDNIGHT_PEAK_RAD_MULT if (isinstance(pk_o, (int, float)) and not isinstance(pk_o, bool) and float(pk_o) < NGR.MIDNIGHT_PEAK_HOUR_CUTOFF) else 1.0
                                rad_o = float(rec.get("rad") or 0.0) * rmult
                                lw_o = NGR.log_wind_feature(rec.get("windspeed_10m_max_kmh"))
                                det_cl = {str(pk_d): float(pv_d) for pk_d, pv_d in rec_det.items() if isinstance(pv_d, (int, float)) and not isinstance(pv_d, bool) and math.isfinite(float(pv_d))}
                                df_o = NGR.det_features(det_cl, fleet_b, station_id=st_u, station_bias=st_b, hours_to_settlement=hrs_o, terrain_table=t_table, station_mae=st_mae, fleet_mae=fl_mae, det_band_offset=det_bo, sflux_stations=sflux_sts, inv_mae_power=NGR.DET_INV_MAE_POWER)
                                F_o = float(df_o[0]) if df_o is not None else float(mw_o)
                                Z_o = float(df_o[1]) if df_o is not None else 0.0
                                sdd_o = float(df_o[2]) if (df_o is not None and len(df_o) >= 3) else 0.5
                                wsig = max(float(rec.get("wn3_sigma") or 0.65), NGR.WN3_SIGMA_FLOOR_C)
                                rmom = {fm: [float(mv[0]), max(float(mv[1]), 0.1)] for fm, mv in rec_mom.items() if fm in PAS.CANONICAL_6_FAMS and isinstance(mv, (list, tuple)) and len(mv) >= 2}
                                nm_o, sw_o, fb_o = NGR.wn3_family_inputs(rmom, rec.get("system_weights"), rec.get("family_by_system"), m_cal=mcal_wo, sigma=wsig)
                                pri_o = NGR.family_priors(nm_o, system_weights=sw_o, family_by_system=fb_o)
                                adj_m_o, adj_p_o = NGR.adjust_ensemble_inputs(nm_o, pri_o, station_id=st_u, hours_to_settlement=hrs_o, ens_band_offset=ens_bo, ens_skill_mult=ens_sk, all_band_skill=True, icon_eps_cycle=("06Z" if ic_fl == 1 else ("00Z" if ic_fl == 0 else None)), icon_eps_cycle_offsets_c=icon_cyc_off)
                                fc_rows_st.append((
                                    o, b_nm, mw_o - m6_o,
                                    [adj_m_o.get(fk, (0.0, 1.0))[0] for fk in NGR.FAMILIES],
                                    [adj_m_o.get(fk, (0.0, 1.0))[1] for fk in NGR.FAMILIES],
                                    [fk in adj_m_o for fk in NGR.FAMILIES],
                                    adj_p_o, F_o, Z_o, sdd_o, L_o, rad_o, lw_o,
                                ))

                if o >= ref_ord - 77:
                    best_r = sorted(recs_sd, key=lambda x: str(x.get("decision_at_utc") or ""))[-1]
                    b_b = str(best_r.get("band") or NGR.lead_band(best_r.get("hours")) or "lt12").strip()
                    det_b = {str(pk): float(pv) for pk, pv in (best_r.get("det") or {}).items() if isinstance(pv, (int, float)) and not isinstance(pv, bool) and math.isfinite(float(pv))}
                    df_b = NGR.det_features(det_b, fleet_b, station_id=st_u, station_bias=st_b, hours_to_settlement=best_r.get("hours"), terrain_table=t_table, station_mae=st_mae, fleet_mae=fl_mae, det_band_offset=det_bo, sflux_stations=sflux_sts, inv_mae_power=NGR.DET_INV_MAE_POWER)
                    num_eb = den_eb = 0.0
                    for fam, mvb in (best_r.get("moments") or {}).items():
                        if fam in PAS.CANONICAL_6_FAMS and isinstance(mvb, (list, tuple)) and mvb:
                            ebf = float((ens_bo.get(fam) or {}).get(b_b, 0.0))
                            skf = float((ens_sk.get(fam) or {}).get(st_u, 1.0))
                            pif = max(skf, 1e-4) * math.exp(max(-8.0, min(8.0, beta_by_fam.get(fam, 0.0))))
                            num_eb += pif * (float(mvb[0]) + ebf)
                            den_eb += pif
                    if NGR.WN3_PRODUCT in det_b:
                        sbe_wb = (st_b.get(NGR.WN3_PRODUCT) or {}).get(st_u)
                        mwb = NGR.wn3_calibrated_mean(float(det_b[NGR.WN3_PRODUCT]), band=b_b, bias_fleet=float(fleet_b.get(NGR.WN3_PRODUCT, 0.0)), det_band_offset_wn3=det_bo.get(NGR.WN3_PRODUCT), station_bias_entry=(sbe_wb if isinstance(sbe_wb, (list, tuple)) and len(sbe_wb) >= 2 else None)) + float((ens_bo.get(NGR.WN3_FAMILY) or {}).get(b_b, 0.0))
                        skw = float((ens_sk.get(NGR.WN3_FAMILY) or {}).get(st_u, 1.0))
                        piw = max(skw, 1e-4) * math.exp(max(-8.0, min(8.0, beta_by_fam.get(NGR.WN3_FAMILY, 0.0))))
                        num_eb += piw * mwb
                        den_eb += piw
                    if den_eb > 1e-12:
                        mue_b = num_eb / den_eb
                        fb_v = float(df_b[0]) if df_b is not None else mue_b
                        fwb = min(max(w0_fit, 0.05), 0.95)
                        mu0_d[o] = (1.0 - fwb) * mue_b + fwb * fb_v

            def _pack_b3a(src_b: Mapping[str, Mapping[str, Mapping[int, float]]]) -> dict[str, Any]:
                out_b: dict[str, Any] = {}
                for b_nm in PAS.B3A_BAND_RESID_ACTIVE_BANDS:
                    pk_m = {}
                    for mk, dmap in (src_b.get(b_nm) or {}).items():
                        os_m = [o for o in sorted(dmap) if o < ref_ord and eod_by_sdo.get((st_u, o), float("inf")) <= fit_cut_ts]
                        if os_m:
                            pk_m[mk] = {"ords": os_m, "eods": [eod_by_sdo[(st_u, o)] for o in os_m], "resids": [dmap[o] for o in os_m]}
                    if pk_m:
                        out_b[b_nm] = pk_m
                return out_b

            o_days_75 = sorted(
                o for o in (set(mu0_d) | set(dhr_d))
                if (ref_ord - 75) <= o < ref_ord
                and eod_by_sdo.get((st_u, o), float("inf")) <= fit_cut_ts
            )
            ranom_st_b: dict[str, dict[int, list[float]]] = {"far": {}, "near": {}, "lt12": {}}
            if fc_rows_st and not is_ded_sided and o_days_75:
                n_fc = len(fc_rows_st)
                m_mat = np.asarray([ri[3] for ri in fc_rows_st], float)
                s_mat = np.asarray([ri[4] for ri in fc_rows_st], float)
                h_mat = np.asarray([ri[5] for ri in fc_rows_st], bool)
                wp_mat = np.asarray([ri[6] for ri in fc_rows_st], float)
                F_v = np.asarray([ri[7] for ri in fc_rows_st], float)
                Z_v = np.asarray([ri[8] for ri in fc_rows_st], float)
                sdd_v = np.asarray([ri[9] for ri in fc_rows_st], float)
                L_v = np.asarray([ri[10] for ri in fc_rows_st], float)
                rad_v = np.asarray([ri[11] for ri in fc_rows_st], float)
                lw_v = np.asarray([ri[12] for ri in fc_rows_st], float)
                isf_v = np.full(n_fc, 1.0 if st_u in FPN.F_UNIT_STATIONS else 0.0, float)
                rp_v = np.full(n_fc, float(rad_prior_map.get(st_u, 0.0)), float)
                sdm_v = np.full(n_fc, float(st_sd_map.get(st_u, 1.0)), float)
                tfc = NGR.centre_terms(th_vec, m=m_mat, has=h_mat, F=F_v, L=L_v, rad=rad_v, w_prior=wp_mat, rad_prior=rp_v, s=s_mat, Z=Z_v, sd_det=sdd_v, is_f=isf_v)
                sd0_v, _ = NGR.raw_sd_batch(th_vec, m=m_mat, s=s_mat, F=F_v, Z=Z_v, L=L_v, rad=rad_v, pi=tfc["pi"], tot=tfc["tot"], mu_e=tfc["mu_e"], fw=tfc["f_weight"], is_f=isf_v, station_sd_mult=sdm_v, log_wind=lw_v)
                dhr_mean = {ok: float(np.mean(vs)) for ok, vs in dhr_d.items() if vs}
                dt_all = {ok: float(mu0_d[ok] - mu0_d[ok - 1]) for ok in sorted(mu0_d) if (ok - 1) in mu0_d}
                hr_bg_o, eta_m3_o = {}, {}
                for od in o_days_75:
                    phr = [vh for oh, vh in dhr_mean.items() if (od - 60) <= oh < od]
                    hr_bg_o[od] = float(np.mean(phr)) if len(phr) >= 8 else 0.0
                    if od in dt_all:
                        pdt = [abs(vd) for od2, vd in dt_all.items() if (od - 60) <= od2 < od]
                        aam = float(np.mean(pdt)) if len(pdt) >= 8 else 1.50
                        aas = math.sqrt((float(np.std(pdt)) ** 2 if len(pdt) >= 8 else 0.0) + 4.0)
                        eta_m3_o[od] = float(np.clip(0.030 * math.tanh((abs(dt_all[od]) - aam) / aas), -0.35, 0.35))
                    else:
                        eta_m3_o[od] = 0.0
                oset = set(o_days_75)
                for ifc, ri in enumerate(fc_rows_st):
                    ofc, bfc, dhr_fc = int(ri[0]), str(ri[1]), float(ri[2])
                    if ofc in oset and bfc in ranom_st_b:
                        sd176 = max(float(sd0_v[ifc]) * math.exp(eta_m3_o.get(ofc, 0.0)), 0.25)
                        ranom_st_b[bfc].setdefault(ofc, []).append(abs(dhr_fc - hr_bg_o.get(ofc, 0.0)) / sd176)

            stations_out[st_u] = {
                "tz": tz_s,
                "is_dedicated_basin": is_ded_sided,
                "median_dtr_fc_c": round(med_dtr, 3),
                "scale_target4": [round(float(x), 4) for x in sc_t4],
                "scale_tier1_6d": [round(float(x), 4) for x in sc_t1],
                "recent_fc_tmax_by_ord": {str(o): round(fc_st[o], 3) for o in range(ref_ord - 7, ref_ord) if o in fc_st},
                "tier1_ecmwf_2yr_6d": t1_blk,
                "model_pools_t4": mpools,
                "b_cal_settled": bcal_settled,
                "band_resid_fn": {"det": _pack_b3a(b3a_det), "ens": _pack_b3a(b3a_ens)},
                "ortho_state": {
                    "ords": o_days_75,
                    "eods": [eod_by_sdo[(st_u, o)] for o in o_days_75],
                    "sq_wn3": [round(float(np.mean(sq_w_d[o])), 4) if sq_w_d.get(o) else None for o in o_days_75],
                    "sq_6ens": [round(float(np.mean(sq_6_d[o])), 4) if sq_6_d.get(o) else None for o in o_days_75],
                    "d_hr": [round(float(np.mean(dhr_d[o])), 4) if dhr_d.get(o) else None for o in o_days_75],
                    "dt_adv": [round(float(mu0_d[o] - mu0_d[o - 1]), 4) if (o in mu0_d and (o - 1) in mu0_d) else None for o in o_days_75],
                    "ranom_by_band": {
                        bk: [round(float(np.mean(ranom_st_b[bk][o])), 4) if ranom_st_b[bk].get(o) else None for o in o_days_75]
                        for bk in ("far", "near", "lt12")
                    },
                },
            }

        return {
            "schema": PAS.LEDGER_SCHEMA_V1,
            "ref_day": ref_d.isoformat(),
            "hyperparams": dict(PAS.DEFAULT_V17_4_HYPERPARAMS),
            "b3a_hyperparams": dict(PAS.DEFAULT_V17_5_B3A_HYPERPARAMS),
            "ortho_hyperparams": dict(PAS.DEFAULT_V17_7_ORTHO_HYPERPARAMS),
            "station_count": len(stations_out),
            "stations": stations_out,
        }

    t0 = time.time()
    eval_day_set = set(eval_days_sorted)

    def _settled_train_day_count(fd_obj: date) -> int:
        fd_iso = fd_obj.isoformat()
        w_lo = (fd_obj - timedelta(days=window_days)).isoformat()
        c_ts = _cut_0336_utc_ts(fd_obj)
        return len({
            str(r["day"]) for r in recs_work
            if w_lo <= str(r["day"]) < fd_iso
            and eod_by_sdo[(str(r["station"]).upper(), int(r["_day_ord"]))] <= c_ts
        })

    settled_cnt_memo: dict[date, int] = {}

    def _resolve_active_fit_day(r_obj: Mapping[str, Any]) -> str | None:
        ev_d = date.fromisoformat(str(r_obj["day"]))
        dec_ts = float(r_obj["_dec_ts"])
        dec_u_d = datetime.fromtimestamp(dec_ts, tz=timezone.utc).date()
        cand_fd = dec_u_d if dec_ts >= _cut_0336_utc_ts(dec_u_d) else (dec_u_d - timedelta(days=1))
        fd = min(cand_fd, ev_d)
        cnt = settled_cnt_memo.get(fd)
        if cnt is None:
            cnt = _settled_train_day_count(fd)
            settled_cnt_memo[fd] = cnt
        if cnt >= min_train_days:
            return fd.isoformat()
        # Tiny synthetic fixture fallback: advance up to `ev_d` ONLY if `_cut_0336_utc_ts(fd2) <= dec_ts`
        cur_fd = fd + timedelta(days=1)
        while cur_fd <= ev_d and _cut_0336_utc_ts(cur_fd) <= dec_ts:
            cnt2 = settled_cnt_memo.get(cur_fd)
            if cnt2 is None:
                cnt2 = _settled_train_day_count(cur_fd)
                settled_cnt_memo[cur_fd] = cnt2
            if cnt2 >= min_train_days:
                return cur_fd.isoformat()
            cur_fd += timedelta(days=1)
        return None

    eval_by_fit_d: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in recs_work:
        if str(r["day"]) in eval_day_set:
            fd_s = _resolve_active_fit_day(r)
            if fd_s is not None:
                eval_by_fit_d[fd_s].append(r)
    for d_x in eval_days_sorted:
        for xr in extra_by_d.get(d_x, ()):
            fd_s = _resolve_active_fit_day(xr)
            if fd_s is not None:
                eval_by_fit_d[fd_s].append(xr)

    if not eval_by_fit_d:
        return {
            "days": [],
            "n_scored": 0,
            "predictions": [],
            "window_days": int(window_days),
            "max_fit_end_minus_eval_day": -1,
            "elapsed_s": round(time.time() - t0, 2),
        }

    min_eval_fit_d = date.fromisoformat(min(eval_by_fit_d))
    max_eval_fit_d = date.fromisoformat(max(eval_by_fit_d))
    warmup_lo_d = min_eval_fit_d - timedelta(days=45)
    pit_by_fit_d: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in recs_work:
        if r.get("is_morn_0730"):
            continue
        if str(r["day"]) < warmup_lo_d.isoformat():
            continue
        fd_s = _resolve_active_fit_day(r)
        if fd_s is not None and warmup_lo_d.isoformat() <= fd_s <= max_eval_fit_d.isoformat():
            pit_by_fit_d[fd_s].append(r)

    all_fit_days_sorted = sorted(set(eval_by_fit_d) | set(pit_by_fit_d))
    mu_warmup_cutoff = (min_eval_fit_d - timedelta(days=3)).isoformat()
    fit_specs: list[tuple[str, bool]] = [
        (fd_s, bool(fd_s in eval_by_fit_d or fd_s >= mu_warmup_cutoff))
        for fd_s in all_fit_days_sorted
    ]

    n_workers = max(1, min(4, int(workers)))
    _P0_WF_G.clear()
    _P0_WF_G.update({
        "recs_work": recs_work,
        "eod_by_sdo": eod_by_sdo,
        "pit_by_fit_d": pit_by_fit_d,
        "eval_by_fit_d": eval_by_fit_d,
        "window_days": window_days,
        "min_train_days": min_train_days,
        "t_table": t_table,
        "rad_store": rad_store,
        "ls_det_idx": ls_det_idx,
        "dtr_runs": dtr_runs,
        "metar_idx": metar_idx,
        "build_ledger_fn": _build_causal_ledger_for_day,
        "keep_hook_ctx": bool(candidate_theta_hook is not None),
    })
    day_results: list[dict[str, Any]] = []
    try:
        if n_workers > 1 and len(fit_specs) >= 4 and candidate_theta_hook is None:
            # Interleave specs round-robin so light warmup specs and heavy ledger specs balance evenly across workers
            chunks = [fit_specs[w_i::n_workers] for w_i in range(n_workers)]
            chunks = [c for c in chunks if c]
            gc.collect()
            gc.freeze()
            try:
                if verbose:
                    print(
                        f"  [P0 60d Judge] Parallel Stage-1 ({len(eval_by_fit_d)} eval fits + "
                        f"{len(fit_specs) - len(eval_by_fit_d)} Copula warmup fits across {len(chunks)} workers)...",
                        flush=True,
                    )
                mp_ctx = mp.get_context("fork")
                with cf.ProcessPoolExecutor(max_workers=len(chunks), mp_context=mp_ctx) as ex:
                    for chunk_out in ex.map(_p0_wf_worker_chunk, chunks):
                        day_results.extend(chunk_out)
            finally:
                if hasattr(gc, "unfreeze"):
                    gc.unfreeze()
        else:
            day_results = _p0_wf_worker_chunk(fit_specs)
    finally:
        _P0_WF_G.clear()

    day_results.sort(key=lambda x: x["fit_d"])
    copula = FPN.SmoothUnitCopulaCalibrator(half_life_days=40.0, rel_weight=6.0)
    mu0_hist_by_sdo: dict[tuple[str, int], list[tuple[float, float]]] = defaultdict(list)
    predictions: list[dict[str, Any]] = []
    max_fit_end_minus_eval = -999
    wn3_i = list(NGR.FAMILIES).index("GOOGLE_WN3")
    n6 = len(NGR.NATIVE_ENSEMBLE_FAMILIES)

    for di, dres in enumerate(day_results):
        fit_d_iso = str(dres["fit_d"])
        ref_d = date.fromisoformat(fit_d_iso)
        fit_cut_ts = float(dres["fit_cut_ts"])

        # 1) Fit Copula strictly on past out-of-sample PITs whose `eod_utc <= fit_cut_ts` BEFORE adding today's PITs!
        copula_params = copula.fit_as_of(ref_d, max_eod_ts=fit_cut_ts) if ("bt_sh" in dres and dres["has_eval"]) else {}

        # 2) Update `mu0_hist_by_sdo` and score `eval` records if present
        if "bt_sh" in dres:
            bt_sh = dres["bt_sh"]
            th_vec = dres["warm"]
            mu175 = dres["mu175"]
            sd0_x = dres["sd0_x"]
            pi6_mat = dres["pi6"]
            led_use = dres["led_ortho"]
            eval_keys = dres["eval_key_set"]

            for idx_i, rr in enumerate(bt_sh.records):
                do_i = int(rr["_day_ord"])
                dts_i = float(rr["_dec_ts"])
                mu0_hist_by_sdo[(bt_sh.stations[idx_i], do_i)].append((dts_i, float(mu175[idx_i])))
                mu0_hist_by_sdo[(bt_sh.stations[idx_i], do_i)].sort(key=lambda x: x[0])

            if dres["has_eval"]:
                max_fit_end_minus_eval = max(max_fit_end_minus_eval, int(dres["diff_days"]))

                def _predict_with_ortho_res(
                    th_use: np.ndarray,
                    led_ortho_use: Mapping[str, Any],
                    mu175_use: np.ndarray,
                    sd0_use: np.ndarray,
                    pi6_use: np.ndarray,
                ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
                    n_r = len(bt_sh.records)
                    d_mu = np.zeros(n_r, float)
                    d_eta = np.zeros(n_r, float)
                    for idx_i, rr in enumerate(bt_sh.records):
                        st_i = bt_sh.stations[idx_i]
                        ds_i = str(rr["day"])
                        do_i = int(rr["_day_ord"])
                        du_i = str(rr.get("decision_at_utc") or f"{ds_i}T00:00:00Z")
                        dts_i = float(rr["_dec_ts"])
                        prevs = [v for ts_p, v in mu0_hist_by_sdo.get((st_i, do_i - 1), ()) if ts_p <= dts_i]
                        pi6 = pi6_use[idx_i]
                        m6_v = float((pi6 * bt_sh.m[idx_i, :n6]).sum() / float(pi6.sum())) if float(pi6.sum()) > 1e-12 else None
                        mw_v = float(bt_sh.m[idx_i, wn3_i]) if bt_sh.has[idx_i, wn3_i] else None
                        ores = PAS.compute_station_ortho_post_shifts_v17_6(
                            ledger=led_ortho_use, station_id=st_i, target_day=ds_i, decision_at_utc=du_i,
                            mu0_cur_c=float(mu175_use[idx_i]), prev_day_mu0_c=(prevs[-1] if prevs else None),
                            m_wn3_c=mw_v, m_6ens_c=m6_v, is_dedicated_basin=bool(bt_sh.ded_mask[idx_i]),
                            sd0_cur_c=float(sd0_use[idx_i]), band=bt_sh.bands[idx_i],
                        )
                        if ores.get("applied"):
                            d_mu[idx_i] = float(ores.get("d_mu_c", 0.0))
                            d_eta[idx_i] = float(ores.get("d_eta", 0.0))
                    return NGR.predict_batch(
                        th_use, m=bt_sh.m, s=bt_sh.s, has=bt_sh.has, F=bt_sh.F, Z=bt_sh.Z, L=bt_sh.L, rad=bt_sh.rad,
                        tlo=bt_sh.tlo, thi=bt_sh.thi, mask=bt_sh.mask, w_prior=bt_sh.w_prior, rad_prior=bt_sh.rad_prior,
                        dedicated_mask=bt_sh.ded_mask, dedicated_bw=bt_sh.ded_bw, dedicated_bc=bt_sh.ded_bc,
                        dedicated_c0=bt_sh.ded_c0, dedicated_sd_mult=bt_sh.ded_sd_mult, sd_det=bt_sh.sd_det,
                        is_f=bt_sh.is_f, station_sd_mult=bt_sh.station_sd_mult, bands=bt_sh.bands,
                        copula_calibrator=copula_params, cld_lat=bt_sh.cld_lat, peak_off_noon=bt_sh.peak_off_noon,
                        log_wind=bt_sh.log_wind, lapse_rad=bt_sh.lapse_rad, mu_offset_c=d_mu, sd_log_mult_extra=d_eta,
                    )

                q_base, mu_base, sd_base = _predict_with_ortho_res(th_vec, led_use, mu175, sd0_x, pi6_mat)
                q_cand = mu_cand = None
                if candidate_theta_hook is not None and dres.get("hook_ctx") is not None:
                    hctx = dres["hook_ctx"]
                    th_cand = candidate_theta_hook({
                        "day": fit_d_iso, "ref_day": ref_d, "theta_base": th_vec.copy(),
                        "batch_train": hctx["b_tr0"], "ledger": hctx["led_day"],
                    })
                    led_cand = _build_causal_ledger_for_day(
                        ref_d, fit_cut_ts=fit_cut_ts, aux=hctx["aux"], ens_bo=hctx["ens_bo"],
                        ens_sk=hctx["ens_sk"], icon_cyc_off=hctx["ic_off"], th_vec=th_cand,
                        st_sd_map=hctx["st_sd_map"], rad_prior_map=hctx["rad_prior"], st_ded_map=hctx["st_ded"],
                    )
                    tx_c = NGR.centre_terms(
                        th_cand, m=bt_sh.m, has=bt_sh.has, F=bt_sh.F, L=bt_sh.L, rad=bt_sh.rad,
                        w_prior=bt_sh.w_prior, rad_prior=bt_sh.rad_prior, s=bt_sh.s, Z=bt_sh.Z,
                        sd_det=bt_sh.sd_det, is_f=bt_sh.is_f, cld_lat=bt_sh.cld_lat,
                        peak_off_noon=bt_sh.peak_off_noon, lapse_rad=bt_sh.lapse_rad,
                    )
                    rt_c = np.where(
                        bt_sh.ded_mask,
                        bt_sh.ded_c0 + bt_sh.ded_bw * np.maximum(bt_sh.rad, 0.0) + bt_sh.ded_bc * np.minimum(bt_sh.rad, 0.0),
                        tx_c["rad_warm"] + tx_c["rad_cold"] + tx_c["rad_prior"] + tx_c["cloud_lat"] + tx_c["peak_off_noon"],
                    )
                    mu175_c = tx_c["mu_e"] + tx_c["a"] + tx_c["f_pull"] + rt_c + tx_c["lapse_rad"]
                    sd0_c, _ = NGR.raw_sd_batch(
                        th_cand, m=bt_sh.m, s=bt_sh.s, F=bt_sh.F, Z=bt_sh.Z, L=bt_sh.L, rad=bt_sh.rad,
                        pi=tx_c["pi"], tot=tx_c["tot"], mu_e=tx_c["mu_e"], fw=tx_c["f_weight"], is_f=bt_sh.is_f,
                        dedicated_mask=bt_sh.ded_mask, dedicated_sd_mult=bt_sh.ded_sd_mult,
                        station_sd_mult=bt_sh.station_sd_mult, log_wind=bt_sh.log_wind,
                    )
                    q_cand, mu_cand, _ = _predict_with_ortho_res(th_cand, led_cand, mu175_c, sd0_c, tx_c["pi"][:, :n6])

                sc_b = bt_sh.scores(q_base)
                sc_c = bt_sh.scores(q_cand) if q_cand is not None else None
                for idx_i, rr in enumerate(bt_sh.records):
                    rk_e = (
                        bt_sh.stations[idx_i],
                        str(rr["day"]),
                        str(rr.get("decision_at_utc") or ""),
                        bool(rr.get("is_morn_0730")),
                    )
                    if rk_e not in eval_keys:
                        continue
                    k_len = len(rr["ordered"])
                    predictions.append({
                        "station": bt_sh.stations[idx_i],
                        "day": str(rr["day"]),
                        "band": str(bt_sh.bands[idx_i]),
                        "is_morn_0730": bool(rr.get("is_morn_0730")),
                        "decision_at_utc": str(rr.get("decision_at_utc") or ""),
                        "ordered": [str(b) for b in rr["ordered"]],
                        "geom": rr["geom"],
                        "winner": int(bt_sh.win[idx_i]),
                        "y_c": float(rr["y_c"]) if rr.get("y_c") is not None else float("nan"),
                        "q_base": q_base[idx_i, :k_len].copy(),
                        "mu_base": float(mu_base[idx_i]),
                        "sd_base": float(sd_base[idx_i]),
                        "ls_base": float(sc_b["logscore"][idx_i]),
                        "crps_base": float(sc_b["crps"][idx_i]),
                        "q_cand": None if q_cand is None else q_cand[idx_i, :k_len].copy(),
                        "mu_cand": None if mu_cand is None else float(mu_cand[idx_i]),
                        "ls_cand": None if sc_c is None else float(sc_c["logscore"][idx_i]),
                        "crps_cand": None if sc_c is None else float(sc_c["crps"][idx_i]),
                    })

        # 3) Record out-of-sample PIT rows stamped with true `eod_utc` so future fits only see them once settled
        for ev_d_pit, bt_v16_p, clo_o, chi_o, eods_pit in dres["v16_pit_entries"]:
            copula.add_batch(ev_d_pit, bt_v16_p, clo_o, chi_o, eod_ts_by_row=eods_pit)

        if verbose and ((di + 1) % 20 == 0 or (di + 1) == len(day_results)):
            print(f"  [P0 60d Judge] {di+1}/{len(day_results)} (fit={fit_d_iso}) scored={len(predictions)} ({time.time()-t0:.1f}s)", flush=True)

    predictions.sort(key=lambda p: (str(p["day"]), str(p["station"]), str(p["decision_at_utc"]), bool(p["is_morn_0730"])))
    return {
        "days": sorted({p["day"] for p in predictions}),
        "n_scored": sum(1 for p in predictions if not p["is_morn_0730"]),
        "predictions": predictions,
        "window_days": int(window_days),
        "max_fit_end_minus_eval_day": int(max_fit_end_minus_eval if max_fit_end_minus_eval > -999 else -1),
        "elapsed_s": round(time.time() - t0, 2),
    }


def run_poison_future_canary_check(
    all_records: Sequence[Mapping[str, Any]],
    *,
    tz_by_station: Mapping[str, str],
    canary_days: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Mandatory anti-leakage canary: inject `+50.0C` fake truth & forecast on day `T`,
    assert `max |ΔP0(day == T-1)| == 0.0` (`<= 1e-15`)!
    """
    avail_days = sorted({str(r["day"]) for r in all_records if r.get("day")})
    if len(avail_days) < FPN.MIN_TRAIN_DAYS + 2:
        raise RuntimeError(f"FAIL_CLOSED_POISON_CANARY_INSUFFICIENT_DAYS:{len(avail_days)}")
    if canary_days is None:
        d_prev, d_poison = avail_days[-2], avail_days[-1]
    else:
        d_prev, d_poison = canary_days

    cut_lo = (date.fromisoformat(d_prev) - timedelta(days=15)).isoformat()
    sub_clean = [copy.deepcopy(dict(r)) for r in all_records if cut_lo <= str(r["day"]) <= d_poison and str(r["station"]).upper() in {"KSEA", "ZGGG", "EGLC", "CYYZ"}]
    sub_poison = copy.deepcopy(sub_clean)
    n_poisoned = 0
    for r in sub_poison:
        if str(r["day"]) >= d_poison:
            r["y_c"] = float(r.get("y_c") or 15.0) + 50.0
            r["det"] = {k: float(v) + 50.0 for k, v in (r.get("det") or {}).items() if isinstance(v, (int, float))}
            r["moments"] = {k: [float(mv[0]) + 50.0, float(mv[1])] for k, mv in (r.get("moments") or {}).items() if isinstance(mv, (list, tuple)) and len(mv) >= 2}
            n_poisoned += 1
    if n_poisoned == 0:
        raise RuntimeError(f"FAIL_CLOSED_POISON_CANARY_EMPTY_TARGET:{d_poison}")

    kw_c = dict(
        eval_days=[d_prev, d_poison],
        tz_by_station=tz_by_station,
        min_train_days=8,
        static_base_path=None,
        regional_db_path=None,
        archive_db_path=None,
        ssot_db_path=None,
        apply_v16_s3b_guard=False,
        verbose=False,
    )
    res_clean = run_strict_60d_p0_v17_7_walkforward(sub_clean, **kw_c)
    res_poison = run_strict_60d_p0_v17_7_walkforward(sub_poison, **kw_c)

    map_c = {(p["station"], p["day"], p["band"]): p for p in res_clean["predictions"] if p["day"] == d_prev}
    map_p = {(p["station"], p["day"], p["band"]): p for p in res_poison["predictions"] if p["day"] == d_prev}
    if not map_c or set(map_c) != set(map_p):
        raise RuntimeError("FAIL_CLOSED_POISON_CANARY_KEY_MISMATCH")

    max_q_diff = 0.0
    max_mu_diff = 0.0
    for k in sorted(map_c):
        max_q_diff = max(max_q_diff, float(np.max(np.abs(map_c[k]["q_base"] - map_p[k]["q_base"]))))
        max_mu_diff = max(max_mu_diff, abs(float(map_c[k]["mu_base"]) - float(map_p[k]["mu_base"])))

    if max_q_diff > 1e-14 or max_mu_diff > 1e-14:
        raise RuntimeError(
            f"FAIL_CLOSED_POISON_CANARY_TRIPPED:max_q_diff={max_q_diff:.3e},max_mu_diff={max_mu_diff:.3e}"
        )

    # Check B: Cross-timezone unsettled `d-1` / `d-2` truth (`eod_utc > decision_at_utc`) & afternoon forecast canary!
    # Verifies that `far` (decided on T-2) and `near` (decided on T-1 before T-1 local EOD) of day T
    # have ZERO exposure (`<= 1e-14`) to unsettled `T-1` truth (`y_c`) or `T-1` afternoon `lt12` forecasts.
    tz_multi = {
        "KSEA": "America/Los_Angeles",
        "CYYZ": "America/Toronto",
        "EGLC": "Europe/London",
        "ZGGG": "Asia/Shanghai",
    }
    sub_tz_clean: list[dict[str, Any]] = []
    for r in sub_clean:
        rc = copy.deepcopy(dict(r))
        st_c = str(rc["station"]).upper()
        d_c = date.fromisoformat(str(rc["day"]))
        tz_c = ZoneInfo(tz_multi.get(st_c, "UTC"))
        eod_c = datetime(d_c.year, d_c.month, d_c.day, 23, 59, 59, tzinfo=tz_c).astimezone(timezone.utc)
        bd_c = str(rc.get("band") or "lt12")
        lead_h = 52.0 if bd_c == "far" else (28.0 if bd_c == "near" else 10.0)
        rc["hours"] = lead_h
        rc["decision_at_utc"] = (eod_c - timedelta(hours=lead_h)).strftime("%Y-%m-%dT%H:%M:%SZ")
        sub_tz_clean.append(rc)

    # Determine the latest `far` decision timestamp on `d_poison` (all ~T-2..T-1 early, strictly before `d_prev` EOD)
    t_far_decs = [
        PAS.parse_iso_utc_ts(r["decision_at_utc"])
        for r in sub_tz_clean
        if str(r["day"]) == d_poison and str(r.get("band")) == "far"
    ]
    max_t_far_ts = max(t_far_decs) if t_far_decs else 0.0
    sub_tz_poison = copy.deepcopy(sub_tz_clean)
    n_unsettled_poisoned = 0
    for r in sub_tz_poison:
        if str(r["day"]) == d_prev:
            # Poison `d_prev` (`T-1`) truth AND any `d_prev` forecast decided strictly after `max_t_far_ts`
            r["y_c"] = float(r.get("y_c") or 15.0) + 50.0
            if PAS.parse_iso_utc_ts(r["decision_at_utc"]) > max_t_far_ts:
                r["det"] = {k: float(v) + 50.0 for k, v in (r.get("det") or {}).items() if isinstance(v, (int, float))}
                r["moments"] = {
                    k: [float(mv[0]) + 50.0, float(mv[1])]
                    for k, mv in (r.get("moments") or {}).items()
                    if isinstance(mv, (list, tuple)) and len(mv) >= 2
                }
            n_unsettled_poisoned += 1
        elif str(r["day"]) >= d_poison:
            r["y_c"] = float(r.get("y_c") or 15.0) + 50.0

    kw_tz = {**kw_c, "tz_by_station": tz_multi}
    res_tz_clean = run_strict_60d_p0_v17_7_walkforward(sub_tz_clean, **kw_tz)
    res_tz_poison = run_strict_60d_p0_v17_7_walkforward(sub_tz_poison, **kw_tz)
    map_tz_c = {
        (p["station"], p["day"], p["band"]): p
        for p in res_tz_clean["predictions"]
        if p["day"] == d_poison and p["band"] == "far"
    }
    map_tz_p = {
        (p["station"], p["day"], p["band"]): p
        for p in res_tz_poison["predictions"]
        if p["day"] == d_poison and p["band"] == "far"
    }
    if map_tz_c:
        if set(map_tz_c) != set(map_tz_p):
            raise RuntimeError("FAIL_CLOSED_POISON_CANARY_UNSETTLED_KEY_MISMATCH")
        for k in sorted(map_tz_c):
            qd = float(np.max(np.abs(map_tz_c[k]["q_base"] - map_tz_p[k]["q_base"])))
            md = abs(float(map_tz_c[k]["mu_base"]) - float(map_tz_p[k]["mu_base"]))
            max_q_diff = max(max_q_diff, qd)
            max_mu_diff = max(max_mu_diff, md)
        if max_q_diff > 1e-14 or max_mu_diff > 1e-14:
            raise RuntimeError(
                f"FAIL_CLOSED_UNSETTLED_EOD_CANARY_TRIPPED:max_q_diff={max_q_diff:.3e},max_mu_diff={max_mu_diff:.3e}"
            )

    return {
        "verdict": "PASS",
        "checked_day": d_prev,
        "poisoned_day": d_poison,
        "n_poisoned_rows": n_poisoned,
        "n_unsettled_poisoned_rows": n_unsettled_poisoned,
        "n_checked_rows": len(map_c) + len(map_tz_c),
        "max_prob_diff": max_q_diff,
        "max_mu_diff_c": max_mu_diff,
    }


def summarize_p0_judge_predictions(predictions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    rows = [p for p in predictions if not p.get("is_morn_0730")]
    if not rows:
        return {"n_scored": 0}
    ls_b = np.array([float(p["ls_base"]) for p in rows], float)
    cr_b = np.array([float(p["crps_base"]) for p in rows], float)
    sq_b = np.array([(float(p["y_c"]) - float(p["mu_base"])) ** 2 for p in rows if math.isfinite(float(p["y_c"]))], float)
    cl_b: dict[str, list[float]] = defaultdict(list)
    bd_b: dict[str, list[float]] = defaultdict(list)
    for p in rows:
        cl = ST_TO_CLUSTER.get(str(p["station"]).upper())
        if cl:
            cl_b[cl].append(float(p["ls_base"]))
        bd_b[str(p["band"])].append(float(p["ls_base"]))
    out: dict[str, Any] = {
        "n_scored": len(rows),
        "n_days": len({p["day"] for p in rows}),
        "base_v17_7_60d": {
            "logscore": round(float(np.mean(ls_b)), 5),
            "crps": round(float(np.mean(cr_b)), 5),
            "rmse_c": round(float(np.sqrt(np.mean(sq_b))), 4) if len(sq_b) else None,
            "by_band_ls": {b: round(float(np.mean(bd_b[b])), 5) for b in ("far", "near", "lt12") if bd_b[b]},
            "clusters_ls": {c: round(float(np.mean(cl_b[c])), 5) for c in sorted(CLUSTERS_5) if cl_b[c]},
        },
    }
    if any(p.get("ls_cand") is not None for p in rows):
        dls = np.array([float(p["ls_cand"]) - float(p["ls_base"]) for p in rows], float)
        dcr = np.array([float(p["crps_cand"]) - float(p["crps_base"]) for p in rows], float)
        by_d: dict[str, list[float]] = defaultdict(list)
        cl_d: dict[str, list[float]] = defaultdict(list)
        for p in rows:
            dv = float(p["ls_cand"]) - float(p["ls_base"])
            by_d[str(p["day"])].append(dv)
            cl = ST_TO_CLUSTER.get(str(p["station"]).upper())
            if cl:
                cl_d[cl].append(dv)
        c5 = {c: round(float(np.mean(cl_d[c])), 5) for c in sorted(CLUSTERS_5) if cl_d[c]}
        ci_lo, ci_hi = _day_boot_ci(by_d)
        out["candidate_vs_base"] = {
            "d_logscore": round(float(np.mean(dls)), 5),
            "day_boot_ci95": [round(ci_lo, 5), round(ci_hi, 5)],
            "d_crps": round(float(np.mean(dcr)), 5),
            "clusters_dls": c5,
            "max_cluster_dls": round(max(c5.values()), 5) if c5 else None,
            "g2_cluster_gate": "PASS" if (c5 and max(c5.values()) <= 0.0010) else "VETO_FAIL",
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Official Read-Only Rolling-60d P0 Strict-OOS Judge")
    ap.add_argument("--start", default="2026-12-01", help="First OOS evaluation date (YYYY-MM-DD)")
    ap.add_argument("--end", default="2026-12-26", help="Last OOS evaluation date (YYYY-MM-DD)")
    ap.add_argument("--records-cache", type=Path, default=FPN.RECORDS_CACHE_PATH)
    ap.add_argument("--det-hist-cache", type=Path, default=FPN.DET_HIST_CACHE_PATH)
    ap.add_argument("--canary-only", action="store_true", help="Run mandatory poison-future canary check and exit")
    ap.add_argument("--workers", type=int, default=4, help="Fork worker count for multi-day P0 walk-forward (1..4)")
    ap.add_argument("--out-json", type=Path, default=None)
    args = ap.parse_args()

    assert_not_deprecated_research_pickle(args.records_cache)
    rec_doc = json.loads(args.records_cache.read_text(encoding="utf-8"))
    all_recs: list[dict[str, Any]] = []
    for k_sd, entry in sorted((rec_doc.get("station_days") or {}).items()):
        yv = entry.get("y_c") if isinstance(entry, Mapping) else None
        recs = entry.get("records") if isinstance(entry, Mapping) else entry
        st_k = str(k_sd).split("|", 1)[0].upper() if "|" in str(k_sd) else ""
        for r in (recs or ()):
            nr = dict(r)
            if st_k and not nr.get("station"):
                nr["station"] = st_k
            if nr.get("y_c") is None and yv is not None:
                nr["y_c"] = float(yv)
            all_recs.append(nr)

    tz_map: dict[str, str] = {}
    if NGR.STATIC_BASE_PATH_V17.is_file():
        sb = json.loads(NGR.STATIC_BASE_PATH_V17.read_text(encoding="utf-8"))
        for st_k, blk in (sb.get("stations") or {}).items():
            if isinstance(blk, Mapping) and blk.get("tz"):
                tz_map[str(st_k).upper()] = str(blk["tz"])

    canary = run_poison_future_canary_check(all_recs, tz_by_station=tz_map)
    fp_hdr = {
        **_git_fingerprint(),
        "judge": "scripts/replay_p0_strict_oos.py",
        "rolling_window_days": FPN.WINDOW_DAYS,
        "v16_s3b_overlap_deduct": True,
        "v17_variant": PAS.VARIANT_V17_8,
        "poison_future_canary": canary,
    }
    if args.canary_only:
        print(json.dumps({"fingerprint": fp_hdr, "verdict": "CANARY_PASS"}, ensure_ascii=False, indent=2))
        return 0

    det_hist: dict[str, list[tuple[date, float, dict[str, float]]]] = {}
    if args.det_hist_cache.is_file():
        ddoc = json.loads(args.det_hist_cache.read_text(encoding="utf-8"))
        det_hist = {
            str(st).upper(): [(date.fromisoformat(str(x[0])), float(x[1]), {str(p): float(v) for p, v in x[2].items()}) for x in rows]
            for st, rows in (ddoc.get("stations") or {}).items()
        }

    eval_days = sorted({str(r["day"]) for r in all_recs if args.start <= str(r["day"]) <= args.end})
    wf_res = run_strict_60d_p0_v17_7_walkforward(
        all_recs,
        eval_days=eval_days,
        tz_by_station=tz_map,
        det_history=det_hist,
        workers=max(1, min(4, int(args.workers))),
    )
    fp_hdr["max_fit_end_minus_eval_day"] = wf_res["max_fit_end_minus_eval_day"]
    assert wf_res["max_fit_end_minus_eval_day"] <= -1, "FUTURE_FIT_LEAK_DETECTED"
    summary = summarize_p0_judge_predictions(wf_res["predictions"])
    report = {"fingerprint": fp_hdr, "window": [args.start, args.end], "elapsed_s": wf_res["elapsed_s"], "summary": summary}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
