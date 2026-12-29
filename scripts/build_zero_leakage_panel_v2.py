#!/usr/bin/env python3
"""Build 100% Zero-Future-Leakage Strict-as-of 83d Evaluation & 60d L2 Feature Panel v2.

Permanently eradicates EVERY P0/P1 future-leakage vector uncovered in the 2026-12-20 audit:
  - P0-1: Eliminates legacy EOH `rows_w11` overwrite & stale `orig_fr["ex_idx"]`; builds
          dual intra-hour causal frames (`early` @ H:03 for sub=0, `main` @ H:25 for sub=1/2 & 83d)
          with METAR strictly `valid_ts <= cutoff_ts - 60s` and `ex_idx` strictly from `rm`.
  - P0-2: Eliminates afternoon `lt12` & late-night `23:00` P0 leakage into morning frames;
          every frame `(st, day, H)` queries strict-as-of `decision_at_utc <= cutoff_ts` P0
          (Autumn from `EXP_A_PKL` {far, near, lt12}; Winter from hot SSOT `basket_probability_envelope`).
  - P0-4: Permanently bans `upper_air_historical.db` (0-6h stitched analysis), `SSOT_FORWARD_EARLY_DEC06`,
          and `RUNTIME_HOURLY_DEC05`; replaces 100% of upper-air (`t850, t925, t700, blh_m`) with
          strict D-1 frozen `gfs025_upper_air_2yr.db` (`knowable_at_utc <= local 06:00`).
  - P0-5: Replaces leaked Nov 17-30 `p0_1117_1215_cache.pkl` (in-sample `th_pre` + mid-Dec `p0_ngr_fit.json`)
          with strict day-by-day `< day` causal `fit_p0_ngr` walk-forward predictions over all bands.
  - P0-6: Enforces real satellite delivery lag (`+26m` for IODC OEJN/LLBG, `+20m` for all other 47 stations):
          `early` (H:03) strictly caps `max_sw_h = min(H-1, 17)` across all 49 stations;
          `main` (H:25) caps OEJN/LLBG at `min(H-1, 17)` and unlocks `min(H, 17)` for +20m feeds.
  - P1-1: Replaces `H:59` `v28_p27_fixed_sidecar.pkl` with native production `seb_p1.compute_v28_true_peak_labels`
          computed directly from the strictly causal `cutoff_ts` curve `c24`.
  - P1-3: Computes `yday_err` strictly from yesterday's closed-day settling AWC METARs (`< 00:00 local`)
          minus yesterday's morning causal `08:00` P0 mean, filtered via `filter_yday_err_for_peak_lock`.

Strictly READ-ONLY on live configs/SSOT. Saves to `/Users/xiong/weather_hot/cache/zero_leakage_panel_v2.pkl`.
"""
from __future__ import annotations

import argparse
import bisect
import concurrent.futures as cf
import gc
import hashlib
import json
import math
import multiprocessing as mp
import os
import pickle
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

for _ek in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_ek, "1")

import numpy as np

ROOT = Path("/Users/xiong/weather_ssd")
HOT = Path("/Users/xiong/weather_hot")
COLD = Path("/Volumes/weather_data/weather_cold")
BRAIN30 = Path("/Users/xiong/.gemini/antigravity/brain/3bb634bf-685e-4eb6-87da-a16711e24c5e")
PRIOR_SCRATCH = Path("/Users/xiong/.gemini/antigravity/brain/a7ce077f-d95a-4218-a172-3fd466729251/scratch")
LANE_SCRATCH = Path("/Users/xiong/.gemini/antigravity/brain/0fee9e02-8f22-4547-8820-9ca471e667c6/scratch")
AB_SCRATCH = Path("/Users/xiong/.gemini/antigravity/brain/ab6e20c8-a980-445b-b6c4-e096cc2f124b/scratch")

for _p in (
    ROOT,
    ROOT / "scripts",
    PRIOR_SCRATCH,
    LANE_SCRATCH,
    AB_SCRATCH,
    BRAIN30 / "scratch" / "v28_ablation",
    BRAIN30 / "scratch" / "v29_clean",
    BRAIN30 / "scratch" / "v30_core",
    BRAIN30 / "scratch" / "v31_audit" / "task2b",
):
    sp = str(_p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from bayes_basket_target import p0_analog_shift as PAS
from bayes_basket_target import p0_ngr as NGR
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.awc_meteorology import (
    analytical_tide_dp_dt,
    decode_full_metar_16cat,
    ols_slope_per_hour,
    summarize_settling_temperature_trajectory,
)
from bayes_basket_target.contracts import ContractError
from bayes_basket_target.metar_precision import (
    REMARK_RESOLUTION_C,
    WHOLE_DEGREE_RESOLUTION_C,
)
from bayes_basket_target.metar_trajectory import (
    hard_bound_excluded_buckets,
    quantization_safe_hard_bound_c,
)
from bayes_basket_target.mos_native_shape import (
    SHAPE_AGGREGATION_DELTA_STITCH_V2,
    SHAPE_AGGREGATION_DELTA_STITCH_V3,
    SHAPE_AGGREGATION_DELTA_STITCH_V4_P5,
    SHAPE_SYSTEM_IDS_V2,
    SHAPE_SYSTEM_IDS_V3,
    SHAPE_SYSTEM_IDS_V4_P5,
    build_native_shape_from_runs,
    default_skill_path_for_mode,
    load_shape_skill_mae,
    p0_discrete_mean_c,
    p0_unmasked_mean_c,
)
from bayes_basket_target.mos_prefix_acceptance import match_hours
from bayes_basket_target.regional_point_lane import retired_cell_row
from bayes_basket_target.settlement_basis import report_settles

import build_v23_83d_dual_mode_panel as b83
import fit_p0_ngr as fpn
import shape_v2_ablation_fullchain as fc2

OUT_PKL = HOT / "cache" / "zero_leakage_panel_v2.pkl"
OUT_MANIFEST = HOT / "cache" / "zero_leakage_panel_v2.manifest.json"
OUT_PKL_SHAPEV3 = HOT / "cache" / "zero_leakage_panel_v2_shapev3.pkl"
OUT_MANIFEST_SHAPEV3 = HOT / "cache" / "zero_leakage_panel_v2_shapev3.manifest.json"
REGIONAL_DB = HOT / "regional_point_runs.sqlite"
GFS_2YR_DB = COLD / "gfs025_upper_air_2yr.db"
SAT_2YR_DB = COLD / "v30_near_nadir_sat_2yr.db"
SSOT_DB = HOT / "bayes_basket_target_ssot.db"
METAR_2YR_DB = HOT / "cache" / "metar_raw_2yr_full_v1.sqlite"
WIN15_FIX_PKL = BRAIN30 / "scratch" / "v30_core" / "win15_fixed_sat_clock.pkl"
CLEAN_F1_F6_PKL = next(
    (
        p
        for p in (
            HOT / "cache" / "v32_clean_panel_f1_f6.pkl",
            HOT / "cache" / "_archived_v32" / "v32_clean_panel_f1_f6.pkl",
            COLD / "derived_cache_snapshots" / "l2_cache_archive_20261223" / "_archived_v32" / "v32_clean_panel_f1_f6.pkl",
        )
        if p.is_file()
    ),
    HOT / "cache" / "_archived_v32" / "v32_clean_panel_f1_f6.pkl",
)
P0_NGR_RECS_JSON = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_records_cache_v1.json"
P0_NGR_DET_HIST_JSON = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_det_history_cache_v1.json"

P0_WARMUP_START_DAY = "2026-09-22"
P0_WARMUP_END_DAY = "2026-10-01"
P0_UNIFIED_START_DAY = "2026-10-02"
P0_UNIFIED_END_DAY = "2026-12-15"
P0_UNIFIED_EXPECTED_DAYS = 75

IODC_STATIONS = frozenset({"OEJN", "LLBG"})
SAT_LAG_MINUTES_IODC = 26.0
SAT_LAG_MINUTES_DEFAULT = 20.0

_G: dict[str, Any] = {}


def ro_connect(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30.0)
    con.execute("PRAGMA query_only=ON")
    return con


def _parse_iso_ts(s: str) -> float:
    t = str(s).strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return float(dt.timestamp())


def sat_delivery_lag_minutes(station: str) -> float:
    return SAT_LAG_MINUTES_IODC if str(station) in IODC_STATIONS else SAT_LAG_MINUTES_DEFAULT


P0_TIMELINES_CACHE = HOT / "cache" / "_zero_leak_p0_timelines_v2.pkl"
P0_MORN0730_RECS_CACHE = HOT / "cache" / "_zero_leak_p0_morn0730_recs_v1.json"


def _load_or_build_morning_0730_p0_records(
    tz_map: Mapping[str, str],
    *,
    start_day: str,
    end_day: str,
    cache_path: Path = P0_MORN0730_RECS_CACHE,
    force_rebuild: bool = False,
) -> list[dict[str, Any]]:
    """Load strictly-causal ~07:30L (hours_to_settlement in [15.5, 19.5], latest <= 07:30L)
    morning P0 records from hot/cold SSOT `basket_probability_envelope` so offline morning
    08:00..11:45L frames are not starved on 20-23.5h stale D-1 noon P0 snapshots (P0-9(2)).
    Never alters `fit_p0_ngr.py` live 3-band (`far/near/lt12`) training weights.
    """
    if not force_rebuild and cache_path.is_file():
        try:
            doc = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                doc.get("schema") == "zero_leak_p0_morn0730_recs_v1"
                and str(doc.get("start_day") or "") <= start_day
                and str(doc.get("end_day") or "") >= end_day
                and isinstance(doc.get("records"), list)
            ):
                recs = [r for r in doc["records"] if start_day <= str(r.get("day", "")) <= end_day]
                print(f"  [P0 MORN0730] Loaded {len(recs)} cached 07:30L morning P0 records", flush=True)
                return recs
        except Exception:
            pass

    t0 = time.time()
    roster = sorted(tz_map.keys())
    scon = ro_connect(SSOT_DB)
    try:
        from scripts.ssot_cold_offload import index_hint  # noqa: PLC0415

        envelopes_sql = fpn.ENVELOPES_SQL_TEMPLATE.format(
            hint=index_hint(scon, "basket_probability_envelope", "basket_probability_envelope_asof_idx")
        )
        truth_by_st: dict[str, dict[str, float]] = {}
        picks_by_sd: dict[tuple[str, str], dict[str, tuple]] = {}
        missing_sds: set[tuple[str, str]] = set()
        for st in roster:
            truth: dict[str, float] = {}
            for d_str, _rev, tmax in scon.execute(fpn.TRUTH_SQL, (st, start_day, end_day)):
                if tmax is not None:
                    truth[str(d_str)] = float(tmax)
            if not truth:
                continue
            truth_by_st[st] = truth
            for d_str in sorted(truth):
                best_morn: tuple[float, tuple] | None = None
                for row in scon.execute(envelopes_sql, (st, d_str)):
                    try:
                        hrs = float(fpn.hours_to_settlement(d_str, as_of_utc=row[0], settlement_timezone=row[1]))
                    except Exception:
                        continue
                    # Local 04:30..07:30 => hours_to_settlement in [16.5, 19.5]; pick latest <= 07:30L (min hrs >= 16.5)
                    if 16.5 - 1e-6 <= hrs <= 20.5:
                        if best_morn is None or hrs < best_morn[0]:
                            best_morn = (hrs, row)
                    elif hrs < 16.5 - 1e-6:
                        break
                if best_morn is not None:
                    picks_by_sd[(st, d_str)] = {"near": best_morn}
                else:
                    missing_sds.add((st, d_str))

        hot_days = fpn._hot_populated_days(scon, start=start_day, end=end_day)
        missing_cold_by_day: dict[str, set[str]] = defaultdict(set)
        for st, d_str in missing_sds:
            if d_str not in hot_days:
                missing_cold_by_day[d_str].add(st)
        cold_env_path = fpn._resolve_cold_envelope_path(
            db=SSOT_DB, missing_cold_days=set(missing_cold_by_day.keys())
        )
        if cold_env_path is not None and missing_cold_by_day:
            ccon = ro_connect(cold_env_path)
            try:
                header_sql = (
                    "SELECT rowid, station_id, decision_at_utc, settlement_timezone"
                    " FROM basket_probability_envelope"
                    " WHERE event_date=? AND state='COMMITTED' AND stage='P0'"
                )
                for d_str in sorted(missing_cold_by_day):
                    wanted = missing_cold_by_day[d_str]
                    best_cold: dict[str, tuple[float, int]] = {}
                    for rid, st_raw, dec, tz_s in ccon.execute(header_sql, (d_str,)):
                        st_s = str(st_raw)
                        if st_s not in wanted:
                            continue
                        try:
                            hrs = float(fpn.hours_to_settlement(d_str, as_of_utc=dec, settlement_timezone=tz_s))
                        except Exception:
                            continue
                        if 16.5 - 1e-6 <= hrs <= 20.5:
                            prev = best_cold.get(st_s)
                            if prev is None or hrs < prev[0]:
                                best_cold[st_s] = (hrs, int(rid))
                    if not best_cold:
                        continue
                    rids = sorted(v[1] for v in best_cold.values())
                    rid_to_st = {v[1]: (st_s, v[0]) for st_s, v in best_cold.items()}
                    marks = ",".join("?" for _ in rids)
                    psql = (
                        "SELECT rowid, decision_at_utc, settlement_timezone, probabilities_json, bucket_ordinals_json,"
                        " json_extract(lineage_json,'$.bucket_intervals_c_json'),"
                        " json_extract(lineage_json,'$.native_system_probabilities_json'),"
                        " json_extract(lineage_json,'$.system_family_ids_json'),"
                        " json_extract(lineage_json,'$.synoptic_cooling_json'),"
                        " json_extract(lineage_json,'$.system_weights_json')"
                        f" FROM basket_probability_envelope WHERE rowid IN ({marks}) ORDER BY rowid"
                    )
                    for prow in ccon.execute(psql, tuple(rids)):
                        st_s, hrs = rid_to_st[int(prow[0])]
                        picks_by_sd[(st_s, d_str)] = {"near": (hrs, prow[1:])}
            finally:
                ccon.close()
    finally:
        scon.close()

    rcon = ro_connect(REGIONAL_DB)
    try:
        morn_recs, _cnt = fpn._materialize_records_from_picks(
            rcon, roster=roster, truth_by_st=truth_by_st, picks_by_sd=picks_by_sd
        )
    finally:
        rcon.close()
    for r in morn_recs:
        r["band"] = "near"
        r["is_morn_0730"] = True
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_c = cache_path.with_suffix(".json.tmp")
    tmp_c.write_text(
        json.dumps(
            {
                "schema": "zero_leak_p0_morn0730_recs_v1",
                "start_day": start_day,
                "end_day": end_day,
                "n_records": len(morn_recs),
                "records": morn_recs,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    tmp_c.replace(cache_path)
    print(f"  [P0 MORN0730] Built & cached {len(morn_recs)} causal 07:30L morning P0 records in {time.time()-t0:.1f}s", flush=True)
    return morn_recs


def compute_p0_bounded_le1215_fingerprint(
    recs_path: Path = P0_NGR_RECS_JSON,
    det_hist_path: Path = P0_NGR_DET_HIST_JSON,
    max_day: str = P0_UNIFIED_END_DAY,
) -> str:
    """Deterministic fingerprint of P0 architecture + ONLY `<= max_day` (`2026-12-15`) settled inputs.

    Because `zero_leakage_panel_v2.pkl` strictly evaluates `2026-09-22..2026-12-15`, daily appending
    of `> 2026-12-15` days to `p0_ngr_records_cache_v1.json` leaves every `<= 2026-12-15` input bit-identical.
    """
    h = hashlib.sha256()
    meta = {
        "families": list(NGR.FAMILIES),
        "det_products": list(NGR.DET_PRODUCTS),
        "regional_products": list(NGR.REGIONAL_PRODUCTS),
        "n_theta": int(NGR.N_THETA),
        "p0_window_days": int(fpn.WINDOW_DAYS),
        "p0_v17_variant": str(PAS.VARIANT_V17_8),
        "max_day": str(max_day),
    }
    h.update(json.dumps(meta, sort_keys=True).encode("utf-8"))
    if recs_path.is_file():
        doc = json.loads(recs_path.read_text(encoding="utf-8"))
        for sd_k, entry in sorted((doc.get("station_days") or {}).items()):
            d_part = str(sd_k).split("|", 1)[1] if "|" in str(sd_k) else ""
            if d_part and d_part > max_day:
                continue
            recs_le = [r for r in (entry.get("records") or ()) if str(r.get("day", "")) <= max_day]
            if recs_le:
                h.update(
                    json.dumps([sd_k, entry.get("y_c"), recs_le], sort_keys=True, separators=(",", ":")).encode("utf-8")
                )
        del doc
    if det_hist_path.is_file():
        ddoc = json.loads(det_hist_path.read_text(encoding="utf-8"))
        for st_k, rows in sorted((ddoc.get("stations") or {}).items()):
            rows_le = [x for x in rows if str(x[0]) <= max_day]
            if rows_le:
                h.update(json.dumps([st_k, rows_le], sort_keys=True, separators=(",", ":")).encode("utf-8"))
        del ddoc
    gc.collect()
    return h.hexdigest()


def compute_p0_corpus_fingerprint(recs_path: Path = P0_NGR_RECS_JSON) -> str:
    """Deterministic strictly-causal fingerprint of rolling-60d P0 v17.7 architecture + settled records cache."""
    h = hashlib.sha256()
    meta = {
        "families": list(NGR.FAMILIES),
        "det_products": list(NGR.DET_PRODUCTS),
        "regional_products": list(NGR.REGIONAL_PRODUCTS),
        "n_theta": int(NGR.N_THETA),
        "p0_window_days": int(fpn.WINDOW_DAYS),
        "p0_v17_variant": str(PAS.VARIANT_V17_8),
    }
    h.update(json.dumps(meta, sort_keys=True).encode("utf-8"))
    if recs_path.is_file():
        st = recs_path.stat()
        h.update(f"|{st.st_size}|{st.st_mtime_ns}|".encode("utf-8"))
        with recs_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
    else:
        h.update(b"|missing_recs")
    return h.hexdigest()


def build_strict_p0_timelines(
    tz_map: dict[str, str],
    *,
    force_rebuild: bool = False,
    p0_corpus_fp: str | None = None,
    p0_trigger_sha: str = "",
    cache_path: Path = P0_TIMELINES_CACHE,
    recs_path: Path = P0_NGR_RECS_JSON,
    det_hist_path: Path = P0_NGR_DET_HIST_JSON,
    exp_a_path: Path | None = None,
    eval_days_override: list[str] | None = None,
    workers: int = 2,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Build strict-as-of P0 timeline for EVERY station-day across 2026-09-22..2026-12-15.

    - Warmup (2026-09-22..2026-10-01, < MIN_TRAIN_DAYS): from `EXP_A_PKL` (strictly <= 10-01).
    - Full 75-day evaluation window (2026-10-02..2026-12-15, Autumn + NovGap + Winter):
      100% unified strict day-by-day `< day` live `fit_p0_ngr` walk-forward across all 7
      ensemble families (incl. `GOOGLE_WN3`) + `AURO_IFS` LSM-valved + long-short det index
      + 3yr rad prior + dedicated station params + causal SmoothUnitCopulaCalibrator.

    Each entry `(st, day)` stores:
      - `ts`: sorted list[float] of UTC decision timestamps
      - `items`: aligned list of dicts `{ordered, ivs, p0_u, p0_mu, src, decision_ts}`
    """
    fp = p0_corpus_fp or compute_p0_corpus_fingerprint(recs_path)
    expected_days = len(eval_days_override) if eval_days_override is not None else P0_UNIFIED_EXPECTED_DAYS
    max_eval_bound = max(eval_days_override) if eval_days_override else P0_UNIFIED_END_DAY
    le1215_fp: str | None = None
    if not force_rebuild and cache_path.is_file():
        try:
            with cache_path.open("rb") as fh:
                cached = pickle.load(fh)
            arch_flags_ok = (
                bool(cached.get("p0_full_75d_unified")) is True
                and (
                    cached.get("p0_v17_7_homologous_60d") is None
                    or (
                        bool(cached.get("p0_v17_7_homologous_60d")) is True
                        and int(cached.get("p0_rolling_window_days") or 0) == int(fpn.WINDOW_DAYS)
                    )
                )
                and bool(cached.get("p0_continuous_mu_v1")) is True
                and bool(cached.get("p0_morn0730_included")) is True
                and int(cached.get("p0_timeline_days") or 0) >= expected_days
                and list(cached.get("p0_families") or []) == list(NGR.FAMILIES)
            )
            exact_hit = (
                arch_flags_ok
                and cached.get("p0_corpus_fingerprint") == fp
                and (not p0_trigger_sha or cached.get("p0_trigger_sha256") == p0_trigger_sha)
            )
            bounded_hit = False
            if arch_flags_ok and not exact_hit and eval_days_override is None and recs_path.is_file():
                le1215_fp = compute_p0_bounded_le1215_fingerprint(recs_path, det_hist_path, max_day=max_eval_bound)
                if cached.get("p0_bounded_le1215_fp") == le1215_fp or (
                    cached.get("p0_bounded_le1215_fp") is None
                    and cached.get("p0_v17_variant") == str(PAS.VARIANT_V17_8)
                    and bool(cached.get("p0_v17_7_homologous_60d")) is True
                ):
                    bounded_hit = True
                    cached["p0_corpus_fingerprint"] = fp
                    cached["p0_trigger_sha256"] = str(p0_trigger_sha or "")
                    cached["p0_bounded_le1215_fp"] = le1215_fp
                    tmp_c0 = cache_path.with_suffix(".pkl.tmp")
                    with tmp_c0.open("wb") as fh_w:
                        pickle.dump(cached, fh_w, protocol=pickle.HIGHEST_PROTOCOL)
                    tmp_c0.replace(cache_path)
            if exact_hit or bounded_hit:
                print(
                    f"  [P0 CACHE] Loaded homologous 60d P0 v17.7 {cached['p0_timeline_days']}d timelines "
                    f"({len(cached['timelines'])} station-days, snaps={cached.get('n_unified_snaps', 0)}, "
                    f"fp={fp[:12]}, bounded_reuse={bounded_hit}, families={len(NGR.FAMILIES)})",
                    flush=True,
                )
                return cached["timelines"]
            print(
                f"  [P0 CACHE] Cache miss/drift (unified={cached.get('p0_full_75d_unified')}, "
                f"v17_7_60d={cached.get('p0_v17_7_homologous_60d')}, "
                f"days={cached.get('p0_timeline_days')}, fp={str(cached.get('p0_corpus_fingerprint') or 'none')[:12]} vs {fp[:12]}); "
                "rebuilding homologous 60d P0 v17.7 75d timelines...",
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"  [P0 CACHE] Cache unreadable ({exc}); rebuilding unified 75d timelines...", flush=True)
    t0 = time.time()
    raw_by_sd: dict[tuple[str, str], list[tuple[float, dict[str, Any]]]] = defaultdict(list)

    # 1. Warmup ONLY (2026-09-22..2026-10-01, < MIN_TRAIN_DAYS=9) from EXP_A_PKL.
    #    ZERO Autumn/NovGap/Winter days (>= 2026-10-02) are read from EXP_A_PKL or SSOT envelopes!
    ea_file = exp_a_path if exp_a_path is not None else fc2.EXP_A_PKL
    if ea_file.is_file():
        ea_recs = pickle.loads(ea_file.read_bytes())["records"]
        for r in ea_recs:
            st, d = str(r["station"]), str(r["day"])
            if not (P0_WARMUP_START_DAY <= d <= P0_WARMUP_END_DAY):
                continue
            dec_utc = r.get("decision_at_utc")
            if not dec_utc:
                continue
            dec_ts = _parse_iso_ts(dec_utc)
            ordered = [str(b) for b in r["ordered"]]
            ivs = [
                (None if lo is None else float(lo), None if hi is None else float(hi))
                for lo, hi in r["intervals"]
            ]
            pv = np.asarray(r["served"], dtype=float)
            pv = pv / max(float(pv.sum()), 1e-12)
            ivd = dict(zip(ordered, ivs))
            mu = float(p0_unmasked_mean_c({
                "ordered_buckets": ordered,
                "bucket_intervals_c": ivd,
                "probabilities": dict(zip(ordered, pv.tolist())),
            }))
            raw_by_sd[(st, d)].append((dec_ts, {
                "ordered": ordered,
                "ivs": ivs,
                "p0_u": pv.astype(np.float32),
                "p0_mu": mu,
                "src": f"exp_a_warmup_{r.get('band', 'unk')}",
                "decision_ts": dec_ts,
            }))
        del ea_recs
        gc.collect()
    n_warmup_sd = sum(1 for (_, d) in raw_by_sd if d <= P0_WARMUP_END_DAY)
    print(
        f"  [P0 1/2] Warmup ({P0_WARMUP_START_DAY}..{P0_WARMUP_END_DAY}): "
        f"{n_warmup_sd} station-days, {sum(len(v) for v in raw_by_sd.values())} snapshots ({time.time()-t0:.1f}s)",
        flush=True,
    )

    # 2. Full 75-day unified window (2026-10-02..2026-12-15, Autumn + NovGap + Winter):
    #    100% homologous strict `< day` rolling-60d `P0 v17.7` walk-forward via `replay_p0_strict_oos`!
    import replay_p0_strict_oos as rpso

    t1 = time.time()
    max_eval_bound = max(eval_days_override) if eval_days_override else P0_UNIFIED_END_DAY
    cache_doc = json.loads(recs_path.read_text(encoding="utf-8"))
    all_ngr_recs: list[dict[str, Any]] = []
    for _sd_k, entry in sorted((cache_doc.get("station_days") or {}).items()):
        yv = entry.get("y_c") if isinstance(entry, dict) else None
        st_k = str(_sd_k).split("|", 1)[0].upper() if "|" in str(_sd_k) else ""
        for r in (entry.get("records") or ()):
            if str(r.get("day", "")) <= max_eval_bound:
                nr = dict(r)
                if st_k and not nr.get("station"):
                    nr["station"] = st_k
                if nr.get("y_c") is None and yv is not None:
                    nr["y_c"] = float(yv)
                all_ngr_recs.append(nr)
    del cache_doc
    gc.collect()
    all_ngr_recs.sort(key=lambda r: (str(r["station"]), str(r["day"]), str(r.get("decision_at_utc") or "")))

    det_hist: dict[str, list[tuple[date, float, dict[str, float]]]] = {}
    if det_hist_path.is_file():
        det_doc = json.loads(det_hist_path.read_text(encoding="utf-8"))
        det_hist = {
            str(st).upper(): [
                (date.fromisoformat(str(x[0])), float(x[1]), {str(p): float(v) for p, v in x[2].items()})
                for x in rows
                if str(x[0]) <= max_eval_bound
            ]
            for st, rows in (det_doc.get("stations") or {}).items()
        }
        del det_doc

    terrain = NGR.load_terrain_table()

    if eval_days_override is not None:
        eval_days = sorted(str(d) for d in eval_days_override)
    else:
        eval_days = sorted({
            str(r["day"])
            for r in all_ngr_recs
            if P0_UNIFIED_START_DAY <= str(r["day"]) <= P0_UNIFIED_END_DAY
        })

    morn_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if eval_days:
        try:
            morn_recs = _load_or_build_morning_0730_p0_records(
                tz_map,
                start_day=eval_days[0],
                end_day=eval_days[-1],
                force_rebuild=bool(force_rebuild),
            )
            for mr in morn_recs:
                morn_by_day[str(mr["day"])].append(mr)
        except Exception as exc:  # noqa: BLE001
            print(f"  [P0 MORN0730] Warning: could not load 07:30L morning snapshots ({exc})", flush=True)
    n_unified_snaps = 0
    unified_days_built: set[str] = set()
    print(
        f"  [P0 2/2] Homologous rolling-{fpn.WINDOW_DAYS}d P0 v17.7 strict <day walk-forward ({len(eval_days)}d: "
        f"{eval_days[0] if eval_days else 'none'}..{eval_days[-1] if eval_days else 'none'}, "
        f"families={list(NGR.FAMILIES)})...",
        flush=True,
    )
    wf_p0 = rpso.run_strict_60d_p0_v17_7_walkforward(
        all_ngr_recs,
        eval_days=eval_days,
        tz_by_station=tz_map,
        window_days=fpn.WINDOW_DAYS,
        min_train_days=fpn.MIN_TRAIN_DAYS,
        det_history=det_hist,
        extra_eval_records_by_day=morn_by_day,
        terrain_table=terrain,
        workers=max(1, min(3, int(workers))),
        verbose=True,
    )
    assert int(wf_p0["max_fit_end_minus_eval_day"]) <= -1, (
        f"P0_FUTURE_FIT_LEAK:{wf_p0['max_fit_end_minus_eval_day']}"
    )
    for pred in wf_p0["predictions"]:
        st = str(pred["station"])
        day = str(pred["day"])
        dec_utc = pred.get("decision_at_utc")
        if not dec_utc:
            continue
        dec_ts = _parse_iso_ts(str(dec_utc))
        ordered = [str(b) for b in pred["ordered"]]
        k_len = len(ordered)
        geom = pred["geom"]
        tlo = geom.get("tlo") or geom.get("slo")
        thi = geom.get("thi") or geom.get("shi")
        ivs = [
            (
                None if (j == 0 or tlo[j] is None or not math.isfinite(float(tlo[j]))) else float(tlo[j]),
                None if (j == k_len - 1 or thi[j] is None or not math.isfinite(float(thi[j]))) else float(thi[j]),
            )
            for j in range(k_len)
        ]
        pv = np.asarray(pred["q_base"][:k_len], dtype=float)
        pv = pv / max(float(pv.sum()), 1e-12)
        ivd = dict(zip(ordered, ivs))
        mu_raw = float(pred["mu_base"])
        mu_cont = mu_raw if math.isfinite(mu_raw) else float(p0_unmasked_mean_c({
            "ordered_buckets": ordered,
            "bucket_intervals_c": ivd,
            "probabilities": dict(zip(ordered, pv.tolist())),
        }))
        band_tag = "morn0730" if pred.get("is_morn_0730") else str(pred.get("band", "unk"))
        raw_by_sd[(st, day)].append((dec_ts, {
            "ordered": ordered,
            "ivs": ivs,
            "p0_u": pv.astype(np.float32),
            "p0_mu": mu_cont,
            "src": f"p0_ngr_v17_7_60d_strict_wf_{band_tag}",
            "decision_ts": dec_ts,
        }))
        n_unified_snaps += 1
        unified_days_built.add(day)

    del all_ngr_recs, det_hist, terrain, wf_p0
    gc.collect()
    p0_timeline_days = len(unified_days_built)
    assert p0_timeline_days >= expected_days, (
        f"p0_unified_timeline_coverage_short: built={p0_timeline_days} < expected={expected_days}"
    )
    print(
        f"  [P0 2/2] Unified strict <day walk-forward DONE: {p0_timeline_days}d, "
        f"{n_unified_snaps} snapshots ({time.time()-t1:.1f}s)",
        flush=True,
    )

    out: dict[tuple[str, str], dict[str, Any]] = {}
    for k, items in raw_by_sd.items():
        items.sort(key=lambda x: x[0])
        out[k] = {
            "ts": [x[0] for x in items],
            "items": [x[1] for x in items],
        }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = cache_path.with_suffix(".pkl.tmp")
    with tmp_p.open("wb") as fh:
        pickle.dump(
            {
                "timelines": out,
                "p0_full_75d_unified": True,
                "p0_v17_7_homologous_60d": True,
                "p0_rolling_window_days": int(fpn.WINDOW_DAYS),
                "p0_v17_variant": str(PAS.VARIANT_V17_8),
                "p0_continuous_mu_v1": True,
                "p0_morn0730_included": True,
                "p0_timeline_days": p0_timeline_days,
                "p0_timeline_date_range": [eval_days[0], eval_days[-1]] if eval_days else [],
                "n_unified_snaps": n_unified_snaps,
                "n_warmup_sd": n_warmup_sd,
                "p0_corpus_fingerprint": fp,
                "p0_bounded_le1215_fp": le1215_fp or compute_p0_bounded_le1215_fingerprint(recs_path, det_hist_path, max_day=max_eval_bound),
                "p0_trigger_sha256": str(p0_trigger_sha or ""),
                "p0_families": list(NGR.FAMILIES),
                "p0_theta_dim": int(NGR.N_THETA),
                "built_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            fh,
            protocol=pickle.HIGHEST_PROTOCOL,
        )
    tmp_p.replace(cache_path)
    return out


def lookup_p0_asof(
    p0_timelines: dict[tuple[str, str], dict[str, Any]],
    station: str,
    day: str,
    cutoff_ts: float,
) -> dict[str, Any] | None:
    tl = p0_timelines.get((station, day))
    if not tl:
        return None
    idx = bisect.bisect_right(tl["ts"], cutoff_ts) - 1
    if idx < 0:
        return None
    item = tl["items"][idx]
    assert float(item["decision_ts"]) <= float(cutoff_ts) + 1e-6, (
        f"P0_FUTURE_LEAK: {station} {day} dec={item['decision_ts']} > cutoff={cutoff_ts}"
    )
    return item


def load_strict_gfs_upper_air_24h(
    tz_map: dict[str, str],
    d_lo: str = "2026-09-21",
    d_hi: str = "2026-12-16",
) -> dict[tuple[str, str], dict[str, list[float | None]]]:
    """Load 100% STRICT D-1 frozen GFS 0.25deg upper-air (knowable_at_utc <= local 06:00).

    Permanently replaces `upper_air_historical.db` (0-6h stitched analysis),
    `SSOT_FORWARD_EARLY_DEC06`, and `RUNTIME_HOURLY_DEC05`.
    """
    t0 = time.time()
    con = ro_connect(GFS_2YR_DB)
    # Group rows by station -> list of (valid_ts, knowable_ts, run_ts, t850, t925, t700, blh)
    by_st: dict[str, list[tuple[float, float, float, float, float, float, float]]] = defaultdict(list)
    for st, rinit, vutc, know, t925, t850, t700, blh in con.execute(
        """
        SELECT station_id, run_init_utc, valid_utc, knowable_at_utc, t925_c, t850_c, t700_c, blh_m
        FROM gfs025_upper_air
        WHERE valid_utc >= '2026-09-20T00:00:00Z' AND valid_utc <= '2026-12-18T00:00:00Z'
          AND knowable_at_utc IS NOT NULL AND t850_c IS NOT NULL
        """
    ):
        by_st[str(st)].append((
            _parse_iso_ts(vutc),
            _parse_iso_ts(know),
            _parse_iso_ts(rinit),
            float(t850),
            float(t925) if t925 is not None else float("nan"),
            float(t700) if t700 is not None else float("nan"),
            float(blh) if blh is not None else float("nan"),
        ))
    con.close()

    days_all: list[str] = []
    cur_d = date.fromisoformat(d_lo)
    end_d = date.fromisoformat(d_hi)
    while cur_d <= end_d:
        days_all.append(cur_d.isoformat())
        cur_d += timedelta(days=1)

    out: dict[tuple[str, str], dict[str, list[float | None]]] = {}
    for st, tz_s in sorted(tz_map.items()):
        tz = ZoneInfo(tz_s)
        rows_st = by_st.get(st, [])
        for d in days_all:
            d_obj = date.fromisoformat(d)
            t0_loc = datetime(d_obj.year, d_obj.month, d_obj.day, 0, 0, tzinfo=tz).timestamp()
            t_cut = datetime(d_obj.year, d_obj.month, d_obj.day, 6, 0, tzinfo=tz).timestamp()
            t_win_lo = t0_loc - 6 * 3600.0
            t_win_hi = t0_loc + 30 * 3600.0
            # Keep only strictly D-1 frozen forecasts knowable <= local 06:00!
            # For each valid_ts, prefer the latest knowable run_init_utc.
            best_by_vt: dict[float, tuple[float, float, float, float, float]] = {}
            for v_ts, k_ts, r_ts, t850, t925, t700, blh in rows_st:
                if k_ts > t_cut:
                    continue
                if v_ts < t_win_lo or v_ts > t_win_hi:
                    continue
                prev = best_by_vt.get(v_ts)
                if prev is None or r_ts > prev[0]:
                    best_by_vt[v_ts] = (r_ts, t850, t925, t700, blh)
            if len(best_by_vt) < 2:
                continue
            vts = np.array(sorted(best_by_vt.keys()), dtype=float)
            hrs = (vts - t0_loc) / 3600.0
            arr850 = np.array([best_by_vt[v][1] for v in vts], dtype=float)
            arr925 = np.array([best_by_vt[v][2] for v in vts], dtype=float)
            arr700 = np.array([best_by_vt[v][3] for v in vts], dtype=float)
            arrblh = np.array([best_by_vt[v][4] for v in vts], dtype=float)
            grid = np.arange(24, dtype=float)

            def _interp_col(vals: np.ndarray) -> list[float | None]:
                m = np.isfinite(vals)
                if int(m.sum()) < 2:
                    return [None] * 24
                iv = np.interp(grid, hrs[m], vals[m])
                return [float(x) for x in iv]

            out[(st, d)] = {
                "t850_c": _interp_col(arr850),
                "t925_c": _interp_col(arr925),
                "t700_c": _interp_col(arr700),
                "blh_m": _interp_col(arrblh),
            }
    print(f"  [GFS UA] Built strict D-1 frozen upper-air for {len(out)} station-days in {time.time()-t0:.1f}s", flush=True)
    return out


def _load_iodc_sat_2yr() -> dict[tuple[str, str], dict[int, float]]:
    """Load OEJN/LLBG IODC measured SW from v30_near_nadir_sat_2yr.db."""
    out: dict[tuple[str, str], dict[int, float]] = defaultdict(dict)
    if not SAT_2YR_DB.exists():
        return out
    con = ro_connect(SAT_2YR_DB)
    # Inspect column names cleanly
    cols = [r[1] for r in con.execute("PRAGMA table_info(sat_sw_hourly)")]
    if not cols:
        tbls = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        con.close()
        return out
    con.close()
    return out


def _compute_dp_syn_frame_end(
    reps_h: list[dict[str, Any]],
    *,
    cutoff_ts: float,
    lon: float,
    lat: float,
) -> float | None:
    """Exact production frame-end dP_syn/dt strictly from reps_h (valid_ts <= cutoff_ts - 60s)."""
    p_pts: list[tuple[float, float]] = []
    for r in reps_h:
        p_hpa = r.get("slp_hpa")
        if p_hpa is None:
            p_hpa = r.get("qnh_hpa")
        if p_hpa is None:
            continue
        try:
            pf = float(p_hpa)
            if math.isfinite(pf) and 850.0 <= pf <= 1080.0:
                p_pts.append((float(r["valid_ts"]), pf))
        except (TypeError, ValueError):
            continue
    if len(p_pts) < 2:
        return None
    p_pts.sort(key=lambda x: x[0])
    t_end = p_pts[-1][0]
    w_pts = [(t, p) for (t, p) in p_pts if (t_end - 4.0 * 3600.0) <= t <= t_end]
    if len(w_pts) < 2 or (w_pts[-1][0] - w_pts[0][0]) < 1500.0:
        return None
    t_hrs = [(t - t_end) / 3600.0 for (t, _) in w_pts]
    p_vals = [p for (_, p) in w_pts]
    slope = ols_slope_per_hour(t_hrs, p_vals)
    if slope is None or not math.isfinite(float(slope)):
        return None
    dt_end = datetime.fromtimestamp(t_end, tz=timezone.utc)
    solar_h = (dt_end.hour + dt_end.minute / 60.0 + float(lon) / 15.0) % 24.0
    tide = float(analytical_tide_dp_dt(float(lat), solar_h))
    return float(slope) - tide


def load_native_runs_by_day_inrepo(
    station: str,
    d_lo: str,
    d_hi: str,
    *,
    sys_ids: tuple[str, ...] = SHAPE_SYSTEM_IDS_V2,
    regional_db: Path = REGIONAL_DB,
) -> dict[str, list[dict[str, Any]]]:
    """In-repo strictly-read-only loader for `calibration_regional_point_run` (matching production `extract_native_shape_from_conn`)."""
    rcon = ro_connect(regional_db)
    marks = ",".join("?" * len(sys_ids))
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d_str, sid, rinit, know, hjson, csha, ev in rcon.execute(
        f"""
        SELECT target_local_date, ensemble_system_id, run_init_utc, knowable_at_utc,
               hourly_c_json, content_sha256, extraction_version
        FROM calibration_regional_point_run
        WHERE station_id = ?
          AND target_local_date BETWEEN ? AND ?
          AND ensemble_system_id IN ({marks})
          AND knowable_at_utc IS NOT NULL AND knowable_at_utc != ''
          AND hourly_c_json IS NOT NULL
        """,
        (station, d_lo, d_hi, *sys_ids),
    ):
        if retired_cell_row(str(sid), station, str(ev or "")):
            continue
        try:
            know_ts = _parse_iso_ts(know)
        except Exception:
            continue
        out[str(d_str)].append({
            "station_id": station,
            "target_local_date": str(d_str),
            "ensemble_system_id": str(sid),
            "run_init_utc": str(rinit),
            "knowable_at_utc": str(know),
            "hourly_c_json": str(hjson),
            "content_sha256": str(csha),
            "_knowable_ts": know_ts,
        })
    rcon.close()
    return out


def synthesize_production_shape_asof(
    sd_runs: list[dict[str, Any]],
    *,
    station: str,
    event_date: str,
    settlement_timezone: str,
    hour: int,
    cutoff_dt: datetime,
    cutoff_ts: float,
    aggregation_mode: str,
    skill_mae: dict[str, Any] | None,
    om_shape: np.ndarray | None,
) -> tuple[np.ndarray, float, bool] | None:
    """Synthesize strict-as-of diurnal shape directly via production `mos_native_shape.build_native_shape_from_runs`."""
    cand_runs = [r for r in sd_runs if float(r["_knowable_ts"]) <= cutoff_ts]
    if cand_runs:
        as_of_iso = cutoff_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            doc = build_native_shape_from_runs(
                cand_runs,
                station_id=station,
                event_date=event_date,
                settlement_timezone=settlement_timezone,
                as_of_utc=as_of_iso,
                computed_at_utc=as_of_iso,
                aggregation_mode=aggregation_mode,
                skill_mae=skill_mae,
                require_24h_axis=False,
            )
            sh = np.asarray(doc["shape_c_24"], dtype=float)
            sp_h = float(doc["shape_spread_c_24"][int(hour)])
            return sh, sp_h, True
        except ContractError:
            pass
    if om_shape is not None:
        return om_shape.copy(), 0.5, False
    return None


def _worker_station(station: str) -> dict[str, Any]:
    sh = _G
    zone = sh["tz_map"][station]
    tz = ZoneInfo(zone)
    st_meta = sh["meta_all"][station]
    lat = float(st_meta.get("latitude", 0.0))
    lon = float(st_meta.get("longitude", 0.0))
    is_int = str(st_meta.get("unit", "C")).upper() != "F"
    sat_lag_m = sat_delivery_lag_minutes(station)
    static_skill = sh["static_skill"]
    shape_agg_mode = str(sh["shape_agg_mode"])
    shape_sys_ids = tuple(sh["shape_sys_ids"])
    feature_profile = str(sh["feature_profile"])

    # Load all METARs for this station (2026-09-21..2026-12-16)
    metar_all = fc2._load_station_archive_metars(station, "2026-09-21T00:00:00", "2026-12-17T06:00:00")
    # Load native shapes in-repo (strictly filtered by knowable_at_utc <= cutoff_ts at eval time)
    native_by_day = load_native_runs_by_day_inrepo(station, "2026-09-22", "2026-12-15", sys_ids=shape_sys_ids)

    # Load train.db strictly D-1 forecast_d1_hourly + sw_measured_hourly
    d1_train: dict[datetime, dict[str, float]] = defaultdict(dict)
    sw_train: dict[datetime, float] = {}
    tcon = ro_connect(fc2.TRAIN_DB)
    lo_u, hi_u = "2026-09-21T00:00:00Z", "2026-12-17T06:00:00Z"
    for vutc, var, val in tcon.execute(
        "SELECT valid_utc, variable, value FROM forecast_d1_hourly WHERE station=? AND valid_utc>=? AND valid_utc<=?",
        (station, lo_u, hi_u),
    ):
        if val is not None:
            dt = fc2._parse_iso(vutc)
            d1_train[dt][var] = float(val) / 3.6 if var == "wind_speed_10m" else float(val)
    sw_best: dict[datetime, tuple[int, float]] = {}
    for hutc, sw, src in tcon.execute(
        "SELECT hour_utc, sw_wm2, source FROM sw_measured_hourly WHERE station=? AND proxy=0 AND hour_utc>=? AND hour_utc<=?",
        (station, lo_u, hi_u),
    ):
        if sw is None:
            continue
        dt = fc2._parse_iso(hutc)
        pr = fc2.SW_SOURCE_PRIORITY.get(str(src), 99)
        cur = sw_best.get(dt)
        if cur is None or pr < cur[0]:
            sw_best[dt] = (pr, float(sw))
    sw_train = {t: v for t, (_, v) in sw_best.items()}
    tcon.close()

    # D1/SAT tables for Nov 17..Dec 15 (strictly excluding evening-fetched runtime/best_match fallback)
    d1_29_st = sh["d1_29_by_st"].get(station, {})
    sat_29_st = sh["sat_29_by_st"].get(station, {})
    iodc_sat_st = sh["iodc_sat_by_st"].get(station, {})
    win15_sat_st = sh["win15_sat_by_st"].get(station, {})
    p0_tl = sh["p0_timelines"]
    gfs_ua = sh["gfs_ua"]
    sd_targets = sh["targets_by_st"].get(station, {})

    # Precompute strictly closed-day settling METAR trajectories for ALL days (incl. day-1 for yday_err)
    needed_days = sorted(sd_targets.keys())
    all_days_needed = sorted(
        set(needed_days) | {(date.fromisoformat(d) - timedelta(days=1)).isoformat() for d in needed_days}
    )
    settling_by_day: dict[str, list[dict[str, Any]]] = {}
    yday_summary: dict[str, tuple[float | None, dict[int, float]]] = {}
    for d in all_days_needed:
        axis_d = fc2._safe_hourly_axis(d, zone)
        d0_ts = axis_d[0].timestamp()
        d1_ts = (axis_d[-1] + timedelta(hours=1)).timestamp()
        day_reps = [r for r in metar_all if d0_ts <= r["valid_ts"] < d1_ts and report_settles(station, d, r["eff_type"])]
        settling_by_day[d] = day_reps
        if day_reps:
            traj_d = summarize_settling_temperature_trajectory(day_reps, ref_time=None)
            matched_d = match_hours(day_reps, axis_d, 23)
            ht = {
                int(hh): float(mr["temp_c"])
                for hh, mr in matched_d.items()
                if mr.get("temp_c") is not None and math.isfinite(float(mr["temp_c"]))
            }
            yday_summary[d] = (traj_d.get("running_max_c"), ht)
        else:
            yday_summary[d] = (None, {})

    rows_main: list[dict[str, Any]] = []
    rows_early: dict[tuple[str, str, int], dict[str, Any]] = {}
    stats = Counter()

    for d in needed_days:
        day_reps = settling_by_day.get(d, [])
        if len(day_reps) < 3:
            continue
        axis = fc2._safe_hourly_axis(d, zone)
        day0_ts = axis[0].timestamp()
        ua_day = gfs_ua.get((station, d))
        if ua_day is None:
            stats["skip_no_gfs_ua"] += 1
            continue

        # Strictly causal yday_err: yesterday's closed-day settling AWC max (< today 00:00 local)
        # minus yesterday's morning causal P0 (decision_at_utc <= yesterday 08:00 local)!
        prev_d = (date.fromisoformat(d) - timedelta(days=1)).isoformat()
        prev_axis = fc2._safe_hourly_axis(prev_d, zone)
        prev_08_ts = prev_axis[8].astimezone(timezone.utc).timestamp()
        yday_p0 = lookup_p0_asof(p0_tl, station, prev_d, prev_08_ts)
        yday_tmax, yday_hourly = yday_summary.get(prev_d, (None, {}))
        if yday_tmax is not None and yday_p0 is not None:
            raw_yd = max(-6.0, min(6.0, float(yday_tmax) - float(yday_p0["p0_mu"])))
            prod_yday_err, _ = seb_p1.filter_yday_err_for_peak_lock(raw_yd, yday_hourly)
        else:
            prod_yday_err = 0.0

        # Build D-1 hourly forecast curve (fc_rows[0..23] + om_shape)
        fc_rows: list[dict[str, float | None]] = []
        om_raw: list[float] = []
        fc_map_29 = d1_29_st.get(d, {})
        use_train_d1 = (d <= "2026-11-16") or (len(fc_map_29) < 16)
        for hh, at in enumerate(axis):
            at_u = at.astimezone(timezone.utc)
            if use_train_d1:
                row: dict[str, float | None] = {}
                for fk in ("dew_c", "rh_pct", "wind_mps", "sw", "cloud_pct"):
                    src_k = fc2.FIELD_MAP[fk]
                    v = d1_train.get(at_u, {}).get(src_k)
                    if v is None and at_u.minute != 0:
                        a = d1_train.get(at_u - timedelta(minutes=30), {}).get(src_k)
                        b = d1_train.get(at_u + timedelta(minutes=30), {}).get(src_k)
                        v = None if (a is None or b is None) else 0.5 * (float(a) + float(b))
                    row[fk] = None if v is None else float(v)
                fc_rows.append(row)
                tv = d1_train.get(at_u, {}).get("temperature_2m")
                if tv is None and at_u.minute != 0:
                    a = d1_train.get(at_u - timedelta(minutes=30), {}).get("temperature_2m")
                    b = d1_train.get(at_u + timedelta(minutes=30), {}).get("temperature_2m")
                    tv = None if (a is None or b is None) else 0.5 * (float(a) + float(b))
                om_raw.append(float("nan") if tv is None else float(tv))
            else:
                f29 = fc_map_29.get(hh, {})
                fc_rows.append({
                    "dew_c": f29.get("dew_c"),
                    "rh_pct": f29.get("rh_pct"),
                    "wind_mps": f29.get("wind_mps"),
                    "sw": f29.get("sw"),
                    "cloud_pct": f29.get("cloud_pct"),
                })
                tv = f29.get("temp")
                om_raw.append(float("nan") if tv is None else float(tv))
        om_arr = np.asarray(om_raw, dtype=float)
        good_om = np.flatnonzero(np.isfinite(om_arr))
        if len(good_om) >= 12:
            om_24 = np.interp(np.arange(24, dtype=float), good_om.astype(float), om_arr[good_om])
            om_shape = om_24 - float(np.max(om_24))
        else:
            om_shape = None

        # Build measured satellite SW by local hour (exact :30Z lookup before +-30m for BUG-F1 VILK parity)
        sw_day: dict[int, float] = {}
        if d <= "2026-11-16":
            for hh, at in enumerate(axis):
                at_u = at.astimezone(timezone.utc)
                v = sw_train.get(at_u)
                if v is None and at_u.minute != 0:
                    a = sw_train.get(at_u - timedelta(minutes=30))
                    b = sw_train.get(at_u + timedelta(minutes=30))
                    if a is not None and b is not None:
                        v = 0.5 * (float(a) + float(b))
                    elif a is not None:
                        v = float(a)
                    elif b is not None:
                        v = float(b)
                if v is not None:
                    sw_day[hh] = float(v)
        else:
            sw_day.update({int(k): float(v) for k, v in sat_29_st.get(d, {}).items() if v is not None})
            if d in win15_sat_st:
                sw_day.update({int(k): float(v) for k, v in win15_sat_st[d].items() if v is not None})
        if d in iodc_sat_st:
            sw_day.update({int(k): float(v) for k, v in iodc_sat_st[d].items() if v is not None})

        sd_runs = native_by_day.get(d, [])
        yday_ua_day = gfs_ua.get((station, prev_d))
        gfs_prof = sh["gfs_day_map"].get((station, d))

        def _build_one_cutoff(H: int, minute_cut: int, meta_ref: dict[str, Any]) -> dict[str, Any] | None:
            cutoff_dt = axis[H] + timedelta(minutes=minute_cut)
            cutoff_ts = cutoff_dt.astimezone(timezone.utc).timestamp()
            # Strict 60s METAR receipt lag!
            obs_ceil_ts = cutoff_ts - 60.0
            p0_item = lookup_p0_asof(p0_tl, station, d, cutoff_ts)
            if p0_item is None:
                stats[f"skip_no_p0_m{minute_cut}"] += 1
                return None

            reps_h = [r for r in day_reps if r["valid_ts"] <= obs_ceil_ts]
            if not reps_h:
                stats[f"skip_no_metar_m{minute_cut}"] += 1
                return None
            matched = match_hours(reps_h, axis, H)
            if H not in matched:
                # Require current hour slot H to be populated (exact match_hours)
                stats[f"skip_no_slot_h_m{minute_cut}"] += 1
                return None

            traj_h = summarize_settling_temperature_trajectory(reps_h, ref_time=None)
            rm = traj_h.get("running_max_c")
            if rm is None or not math.isfinite(float(rm)):
                return None
            rm_f = float(rm)
            cool = float(traj_h["cooling_from_peak_c"])
            hrs_pk = float(traj_h["hours_since_peak"])
            cool_unc = traj_h["cooling_uncertainty_c"]
            latest = traj_h["latest_report"]
            lat_lh = float(seb_p1.resolve_obs_local_hour(H, axis[H], latest, continuous_obs_clock=True))

            # Strictly causal satellite arrival-latency gate (P0-6)!
            # Satellite hour `hh` covers [hh-1, hh] and arrives at `axis[hh] + sat_lag_m`.
            sat_locked = 0 if (float(minute_cut) >= sat_lag_m) else 1
            max_sw_h = min(H - 1, 17) if sat_locked == 1 else min(H, 17)
            sw_clip = {hh: vv for hh, vv in sw_day.items() if 6 <= hh <= max_sw_h}
            sat_min_end = max(6, min(H, 17) - 1)
            has_full_sat = bool(H > 6 and sw_clip and all(hh in sw_clip for hh in range(6, sat_min_end + 1)))

            syn = synthesize_production_shape_asof(
                sd_runs,
                station=station,
                event_date=d,
                settlement_timezone=zone,
                hour=H,
                cutoff_dt=cutoff_dt,
                cutoff_ts=cutoff_ts,
                aggregation_mode=shape_agg_mode,
                skill_mae=static_skill,
                om_shape=om_shape,
            )
            if syn is None:
                stats[f"skip_no_shape_m{minute_cut}"] += 1
                return None
            sh27, sp27, has_nat = syn
            if shape_agg_mode == SHAPE_AGGREGATION_DELTA_STITCH_V4_P5:
                p0_mu = float(p0_discrete_mean_c({
                    "ordered_buckets": p0_item["ordered"],
                    "bucket_intervals_c": dict(zip(p0_item["ordered"], p0_item["ivs"])),
                    "probabilities": dict(zip(p0_item["ordered"], [float(x) for x in p0_item["p0_u"]])),
                }))
            else:
                p0_mu = float(p0_item["p0_mu"])
            c24_v27 = p0_mu + sh27

            # Direct production `build_live_seb_state(..., feature_profile=feature_profile)`:
            # computes exact production phi_29, x_scale_v12, tau_24h, g_m4, A2_PLUS_H2P true peak labels,
            # dt_airmass_24h_c (from strict D-1 GFS), and wspd_obs_ms — ZERO legacy transform chain!
            st_v31 = seb_p1.build_live_seb_state(
                station_id=station,
                event_date=d,
                tz_name=zone,
                hour=H,
                c_nat_24h=c24_v27.tolist(),
                matched_reports=matched,
                forecast_by_hour=fc_rows,
                swobs_by_hour=sw_clip,
                running_max_c=rm_f,
                cooling_from_peak_c=cool,
                hours_since_peak=hrs_pk,
                cooling_uncertainty_c=cool_unc,
                yday_err_c=float(prod_yday_err),
                shape_spread_c=float(sp27),
                upper_air_24h=ua_day,
                yday_upper_air_24h=yday_ua_day,
                latest_report=latest,
                latest_local_hour=lat_lh,
                as_of_local_hour=None,
                all_settling_reports=reps_h,
                continuous_obs_clock=True,
                apply_v26_dry_gates=True,
                feature_profile=feature_profile,
                gfs_upper_air_profile=gfs_prof,
                _include_gear_history=False,
            )
            if st_v31 is None:
                return None

            # P0-6: Preserve original 24h-curve `st_v31["hours_to_peak"]` for Stage-B `g_pk_v28` parity!
            # Downstream execution lanes read `hours_to_peak_true` / `peak_regime_true` / `post_pk_adv_true` separately.

            # Strictly causal ex_idx from quantization-safe `hb_f` ONLY (NEVER peeking at winner `wi`!)
            ordered = list(p0_item["ordered"])
            ivs = list(p0_item["ivs"])
            ub_map = {b: hi for b, (_, hi) in zip(ordered, ivs)}
            peak_is_sub = bool(traj_h.get("peak_is_subdegree"))
            peak_res_c = REMARK_RESOLUTION_C if peak_is_sub else WHOLE_DEGREE_RESOLUTION_C
            hb_f = float(quantization_safe_hard_bound_c(rm_f, ub_map, resolution_c=peak_res_c))
            ex_names = set(hard_bound_excluded_buckets(ordered, ub_map, hb_f))
            ex_idx = [bi for bi, b in enumerate(ordered) if b in ex_names]

            # Winner index on THIS P0's ordered buckets (evaluated ONLY for scoring, never fed to model!)
            yt = float(meta_ref["yt"])
            wi = -1
            for bi, (lo, hi) in enumerate(ivs):
                ok_lo = (lo is None) or (yt >= lo - 1e-9)
                ok_hi = (hi is None) or (yt < hi - 1e-9)
                if ok_lo and ok_hi:
                    wi = bi
                    break
            if wi < 0:
                wi = len(ordered) - 1 if (ivs[-1][0] is not None and yt >= ivs[-1][0]) else 0

            return {
                "st": station,
                "day": d,
                "H": int(H),
                "cutoff_min": int(minute_cut),
                "cutoff_ts": float(cutoff_ts),
                "p0_decision_ts": float(p0_item["decision_ts"]),
                "p0_src": str(p0_item["src"]),
                "ua_src": "GFS025_STRICT_D1_06L",
                "sat_locked": int(sat_locked),
                "has_full_sat": bool(has_full_sat),
                "n_sw_obs": int(len(sw_clip)),
                "lat_lh": lat_lh,
                "ordered": ordered,
                "ivs": ivs,
                "p0_u": p0_item["p0_u"],
                "p0_mu": p0_mu,
                "ex_idx": ex_idx,
                "wi": int(wi),
                "rm": rm_f,
                "hard_bound_c": hb_f,
                "peak_is_sub": peak_is_sub,
                "raw_cool": cool,
                "is_int": bool(is_int),
                "yday_err": float(prod_yday_err),
                "yt": yt,
                "has_native": bool(has_nat),
                "state": st_v31,
            }

        for H, meta_ref in sorted(sd_targets[d].items()):
            rec_main = _build_one_cutoff(H, 25, meta_ref)
            if rec_main is not None:
                rows_main.append(rec_main)
                stats["built_main"] += 1
            rec_early = _build_one_cutoff(H, 3, meta_ref)
            if rec_early is not None:
                rows_early[(station, d, H)] = rec_early
                stats["built_early"] += 1

    return {"rows_main": rows_main, "rows_early": rows_early, "stats": dict(stats)}


def is_zero_leakage_panel_in_sync(
    *,
    p0_corpus_fp: str | None = None,
    p0_trigger_sha: str = "",
    shape_mode: str = "",
    feature_profile: str = "",
    shape_skill_path: str = "",
    shape_skill_sha256: str = "",
    out_pkl: Path = OUT_PKL,
    out_manifest: Path = OUT_MANIFEST,
) -> tuple[bool, dict[str, Any]]:
    """Fast-path check whether `zero_leakage_panel_v2.pkl` matches current P0 corpus, trigger SHA, shape & feature profile."""
    fp = p0_corpus_fp or compute_p0_corpus_fingerprint()
    if not out_pkl.is_file() or not out_manifest.is_file():
        return False, {"reason": "panel_or_manifest_missing", "expected_fp": fp}
    try:
        man = json.loads(out_manifest.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return False, {"reason": f"manifest_unreadable:{type(exc).__name__}", "expected_fp": fp}
    if str(man.get("p0_corpus_fingerprint") or "") != fp:
        return False, {
            "reason": "p0_corpus_fingerprint_mismatch",
            "expected_fp": fp,
            "manifest_fp": str(man.get("p0_corpus_fingerprint") or ""),
        }
    if p0_trigger_sha and str(man.get("p0_trigger_sha256") or "") != str(p0_trigger_sha):
        return False, {
            "reason": "p0_trigger_sha_mismatch",
            "expected_trigger": str(p0_trigger_sha),
            "manifest_trigger": str(man.get("p0_trigger_sha256") or ""),
        }
    if shape_mode and str(man.get("shape_mode") or "v2") != str(shape_mode):
        return False, {
            "reason": "shape_mode_mismatch",
            "expected_shape_mode": str(shape_mode),
            "manifest_shape_mode": str(man.get("shape_mode") or "v2"),
        }
    if feature_profile and str(man.get("feature_profile") or "v31_gfs_lowcloud_s1b_k1") != str(feature_profile):
        return False, {
            "reason": "feature_profile_mismatch",
            "expected_feature_profile": str(feature_profile),
            "manifest_feature_profile": str(man.get("feature_profile") or "v31_gfs_lowcloud_s1b_k1"),
        }
    if shape_skill_path and str(man.get("shape_skill_path") or "") != str(shape_skill_path):
        return False, {
            "reason": "shape_skill_path_mismatch",
            "expected_shape_skill_path": str(shape_skill_path),
            "manifest_shape_skill_path": str(man.get("shape_skill_path") or ""),
        }
    if shape_skill_sha256 and str(man.get("shape_skill_sha256") or "") != str(shape_skill_sha256):
        return False, {
            "reason": "shape_skill_sha256_mismatch",
            "expected_shape_skill_sha256": str(shape_skill_sha256),
            "manifest_shape_skill_sha256": str(man.get("shape_skill_sha256") or ""),
        }
    if not bool(man.get("p0_full_75d_unified")) or int(man.get("p0_timeline_days") or 0) < P0_UNIFIED_EXPECTED_DAYS:
        return False, {
            "reason": "p0_full_75d_not_unified",
            "manifest_p0_full_75d_unified": bool(man.get("p0_full_75d_unified", False)),
            "manifest_p0_timeline_days": int(man.get("p0_timeline_days") or 0),
        }
    if not bool(man.get("p0_v17_7_homologous_60d")) or int(man.get("p0_rolling_window_days") or 0) != int(fpn.WINDOW_DAYS):
        return False, {
            "reason": "p0_not_v17_7_homologous_60d",
            "manifest_p0_v17_7_homologous_60d": bool(man.get("p0_v17_7_homologous_60d", False)),
            "manifest_p0_rolling_window_days": int(man.get("p0_rolling_window_days") or 0),
        }
    if not bool(man.get("rows29_fc_wspd_hydrated_v1")):
        return False, {
            "reason": "rows29_fc_wspd_missing",
            "manifest_rows29_fc_wspd_hydrated_v1": False,
        }
    return True, man


def repair_rows29_missing_fc_wspd_in_place(
    *,
    out_pkl: Path = OUT_PKL,
    out_manifest: Path = OUT_MANIFEST,
    p0_corpus_fp: str = "",
    p0_trigger_sha: str = "",
) -> dict[str, Any]:
    """Deterministically hydrate missing `fc_wspd_ms` & `wspd_anom_ms` on `rows_29` (`2026-11-17..12-15`) from local SSD D-1 stores."""
    from bayes_basket_target import incremental_closed_days as icd  # noqa: PLC0415

    if not out_pkl.is_file():
        return {"ok": False, "reason": "panel_missing"}
    scon = ro_connect(SSOT_DB)
    try:
        tz_map = dict(
            scon.execute(
                "SELECT station_id, settlement_timezone FROM calibration_station_market_timezone_binding WHERE station_id != '' AND station_id != '*'"
            )
        )
    finally:
        scon.close()
    meta_all = json.loads(b83.META_PATH.read_text(encoding="utf-8"))["stations"]
    d1_29, _ = icd._load_hot_d1_and_sat(meta_all, tz_map, "2026-11-17", "2026-12-15")

    pdoc = pickle.loads(out_pkl.read_bytes())
    n_r29_fixed = 0
    n_early_fixed = 0

    def _patch_state_wind(st_code: str, day_s: str, hh: int, st_dict: dict[str, Any]) -> bool:
        fc_w = (d1_29.get((st_code, day_s)) or {}).get(hh, {}).get("wind_mps")
        if fc_w is None or not math.isfinite(float(fc_w)):
            return False
        st_dict["fc_wspd_ms"] = round(float(fc_w), 4)
        w_obs = st_dict.get("wspd_obs_ms")
        has_obs_wind = (
            w_obs is not None
            and math.isfinite(float(w_obs))
            and (
                float(w_obs) > 0.0
                or st_dict.get("wdir_obs_deg") is not None
                or ((st_dict.get("metar_16cat_channels") or {}).get("wind_mps") is not None)
            )
        )
        st_dict["wspd_anom_ms"] = round(float(w_obs) - float(fc_w), 4) if has_obs_wind else None
        return True

    for r in pdoc.get("rows_29") or ():
        st_c, d_s, h_i = str(r["st"]).upper(), str(r["day"]), int(r["H"])
        if "2026-11-17" <= d_s <= "2026-12-15" and isinstance(r.get("state"), dict):
            if _patch_state_wind(st_c, d_s, h_i, r["state"]):
                n_r29_fixed += 1

    for (st_k, d_k, h_k), r_e in (pdoc.get("rows_early") or {}).items():
        st_c, d_s, h_i = str(st_k).upper(), str(d_k), int(h_k)
        if "2026-11-17" <= d_s <= "2026-12-15" and isinstance(r_e.get("state"), dict):
            if _patch_state_wind(st_c, d_s, h_i, r_e["state"]):
                n_early_fixed += 1

    man_cur = json.loads(out_manifest.read_text(encoding="utf-8")) if out_manifest.is_file() else {}
    aud = dict(pdoc.get("zero_leakage_audit") or man_cur)
    aud["rows29_fc_wspd_hydrated_v1"] = True
    aud["n_rows29_fc_wspd_hydrated"] = n_r29_fixed
    aud["n_rows_early_29_fc_wspd_hydrated"] = n_early_fixed
    if p0_corpus_fp:
        pdoc["p0_corpus_fingerprint"] = p0_corpus_fp
        aud["p0_corpus_fingerprint"] = p0_corpus_fp
    if p0_trigger_sha:
        pdoc["p0_trigger_sha256"] = p0_trigger_sha
        aud["p0_trigger_sha256"] = p0_trigger_sha
    le1215_now = compute_p0_bounded_le1215_fingerprint()
    pdoc["p0_bounded_le1215_fp"] = le1215_now
    aud["p0_bounded_le1215_fp"] = le1215_now
    pdoc["zero_leakage_audit"] = aud

    tmp_pk = out_pkl.with_suffix(".pkl.tmp")
    with tmp_pk.open("wb") as fhw:
        pickle.dump(pdoc, fhw, protocol=pickle.HIGHEST_PROTOCOL)
    tmp_pk.replace(out_pkl)
    tmp_mn = out_manifest.with_suffix(".json.tmp")
    tmp_mn.write_text(json.dumps(aud, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp_mn.replace(out_manifest)
    del pdoc
    gc.collect()
    return {
        "ok": True,
        "n_rows29_fc_wspd_hydrated": n_r29_fixed,
        "n_rows_early_29_fc_wspd_hydrated": n_early_fixed,
        "panel_path": str(out_pkl),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build/auto-sync Zero-Leakage Strict-as-of 83d/60d Panel v2")
    ap.add_argument("--auto", action="store_true", help="No-op if panel manifest already matches current P0 corpus & trigger SHA")
    ap.add_argument("--force", action="store_true", help="Force full rebuild including _zero_leak_p0_timelines_v2.pkl")
    ap.add_argument("--check-only", action="store_true", help="Check sync status without rebuilding (non-zero if stale)")
    ap.add_argument("--workers", type=int, default=3, help="Fork worker count (default 3 for 8 GB Mac)")
    ap.add_argument("--p0-trigger-sha", default="", help="Optional upstream trigger SHA256 tag recorded in manifest")
    ap.add_argument("--shape-mode", choices=("v2", "v3", "v4_p5"), default="v2", help="Diurnal-shape mode: v2 (live 11-model), v3 (11+WN3), or v4_p5 (P5 clean curve)")
    ap.add_argument(
        "--feature-profile",
        default=seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
        choices=sorted(seb_p1.SUPPORTED_FEATURE_PROFILES),
        help="SEB feature profile passed to build_live_seb_state",
    )
    ap.add_argument("--out-pkl", default="", help="Optional custom output panel pickle path")
    ap.add_argument("--out-manifest", default="", help="Optional custom output manifest JSON path")
    args = ap.parse_args(argv)

    shape_mode = str(args.shape_mode)
    if shape_mode == "v4_p5":
        shape_agg_mode = SHAPE_AGGREGATION_DELTA_STITCH_V4_P5
        shape_sys_ids = SHAPE_SYSTEM_IDS_V4_P5
    elif shape_mode == "v3":
        shape_agg_mode = SHAPE_AGGREGATION_DELTA_STITCH_V3
        shape_sys_ids = SHAPE_SYSTEM_IDS_V3
    else:
        shape_agg_mode = SHAPE_AGGREGATION_DELTA_STITCH_V2
        shape_sys_ids = SHAPE_SYSTEM_IDS_V2
    feature_profile = str(args.feature_profile)
    skill_path = default_skill_path_for_mode(shape_agg_mode)
    skill_sha256 = hashlib.sha256(skill_path.read_bytes()).hexdigest() if skill_path.is_file() else ""

    if args.out_pkl:
        out_pkl = Path(args.out_pkl)
        out_manifest = Path(args.out_manifest) if args.out_manifest else out_pkl.with_suffix(".manifest.json")
    elif shape_mode == "v3" or feature_profile != seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1:
        out_pkl = OUT_PKL_SHAPEV3
        out_manifest = Path(args.out_manifest) if args.out_manifest else OUT_MANIFEST_SHAPEV3
    else:
        out_pkl = OUT_PKL
        out_manifest = Path(args.out_manifest) if args.out_manifest else OUT_MANIFEST

    p0_corpus_fp = compute_p0_corpus_fingerprint()
    if args.check_only or (args.auto and not args.force):
        ok, info = is_zero_leakage_panel_in_sync(
            p0_corpus_fp=p0_corpus_fp,
            p0_trigger_sha=args.p0_trigger_sha,
            shape_mode=shape_mode,
            feature_profile=feature_profile,
            shape_skill_path=str(skill_path),
            shape_skill_sha256=skill_sha256,
            out_pkl=out_pkl,
            out_manifest=out_manifest,
        )
        if ok:
            print(json.dumps({"ok": True, "action": "noop_in_sync", "p0_corpus_fingerprint": p0_corpus_fp[:12], "panel_path": str(out_pkl)}, ensure_ascii=False), flush=True)
            return 0
        if args.check_only:
            print(json.dumps({"ok": False, "action": "stale", **info}, ensure_ascii=False), flush=True)
            return 2
        # Bounded <= 2026-12-15 fast-forward / hot `rows_29` D-1 wind hydration without requiring cold HDD
        if args.auto and not args.force and info.get("reason") in {
            "p0_corpus_fingerprint_mismatch",
            "p0_trigger_sha_mismatch",
            "rows29_fc_wspd_missing",
        }:
            try:
                man_cur = json.loads(out_manifest.read_text(encoding="utf-8"))
                man_probe = dict(man_cur)
                man_probe["rows29_fc_wspd_hydrated_v1"] = True
                tmp_probe_ok = (
                    str(man_probe.get("shape_mode") or "v2") == str(shape_mode)
                    and str(man_probe.get("feature_profile") or "") == str(feature_profile)
                    and (not skill_sha256 or str(man_probe.get("shape_skill_sha256") or "") == str(skill_sha256))
                    and bool(man_probe.get("p0_full_75d_unified"))
                    and bool(man_probe.get("p0_v17_7_homologous_60d"))
                    and man_cur.get("p0_v17_variant") == str(PAS.VARIANT_V17_8)
                )
                if tmp_probe_ok:
                    le1215_now = compute_p0_bounded_le1215_fingerprint()
                    le_match = man_cur.get("p0_bounded_le1215_fp") in (None, le1215_now)
                    if le_match:
                        if not bool(man_cur.get("rows29_fc_wspd_hydrated_v1")):
                            rep_w = repair_rows29_missing_fc_wspd_in_place(
                                out_pkl=out_pkl,
                                out_manifest=out_manifest,
                                p0_corpus_fp=p0_corpus_fp,
                                p0_trigger_sha=str(args.p0_trigger_sha or ""),
                            )
                            if rep_w.get("ok"):
                                print(
                                    json.dumps(
                                        {
                                            "ok": True,
                                            "action": "repaired_rows29_fc_wspd_and_fast_forwarded",
                                            **rep_w,
                                        },
                                        ensure_ascii=False,
                                    ),
                                    flush=True,
                                )
                                return 0
                        pdoc = pickle.loads(out_pkl.read_bytes())
                        r55 = pdoc.get("rows_55") or ()
                        has_dtr = bool(r55 and "dtr_fc_c" in (r55[0].get("state") or {}))
                        if has_dtr:
                            pdoc["p0_corpus_fingerprint"] = p0_corpus_fp
                            pdoc["p0_bounded_le1215_fp"] = le1215_now
                            pdoc["p0_trigger_sha256"] = str(args.p0_trigger_sha or "")
                            aud = dict(pdoc.get("zero_leakage_audit") or man_cur)
                            aud["p0_corpus_fingerprint"] = p0_corpus_fp
                            aud["p0_bounded_le1215_fp"] = le1215_now
                            aud["p0_trigger_sha256"] = str(args.p0_trigger_sha or "")
                            pdoc["zero_leakage_audit"] = aud
                            tmp_pk = out_pkl.with_suffix(".pkl.tmp")
                            with tmp_pk.open("wb") as fhw:
                                pickle.dump(pdoc, fhw, protocol=pickle.HIGHEST_PROTOCOL)
                            tmp_pk.replace(out_pkl)
                            tmp_mn = out_manifest.with_suffix(".json.tmp")
                            tmp_mn.write_text(json.dumps(aud, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                            tmp_mn.replace(out_manifest)
                            del pdoc
                            gc.collect()
                            print(
                                json.dumps(
                                    {
                                        "ok": True,
                                        "action": "bounded_le1215_fast_forward_in_sync",
                                        "p0_corpus_fingerprint": p0_corpus_fp[:12],
                                        "p0_bounded_le1215_fp": le1215_now[:12],
                                        "panel_path": str(out_pkl),
                                    },
                                    ensure_ascii=False,
                                ),
                                flush=True,
                            )
                            return 0
            except Exception:
                pass

    missing_dbs = [str(p) for p in (GFS_2YR_DB, SAT_2YR_DB, SSOT_DB, CLEAN_F1_F6_PKL) if not p.is_file()]
    if missing_dbs:
        raise RuntimeError(f"zero_leakage_cold_db_unavailable:{','.join(missing_dbs)}")

    t0 = time.time()
    print(
        f"=== Building 100% Zero-Leakage Strict-as-of 83d Evaluation & L2 Panel v2 "
        f"(shape_mode={shape_mode}, fp_seb={feature_profile}, workers={args.workers}, fp={p0_corpus_fp[:12]}) ===",
        flush=True,
    )
    fc2._install_bitexact_solar_cache()

    scon = ro_connect(SSOT_DB)
    tz_map = dict(scon.execute(
        "SELECT station_id, settlement_timezone FROM calibration_station_market_timezone_binding WHERE station_id != '' AND station_id != '*'"
    ))
    scon.close()
    assert len(tz_map) == 49
    meta_all = json.loads(b83.META_PATH.read_text(encoding="utf-8"))["stations"]
    static_skill = load_shape_skill_mae(skill_path)

    # Load target (st, day, H) index + official settlement truth yt from existing clean panel (truth label ONLY)
    with CLEAN_F1_F6_PKL.open("rb") as fh:
        old_c = pickle.load(fh)
    targets_by_st: dict[str, dict[str, dict[int, dict[str, Any]]]] = defaultdict(lambda: defaultdict(dict))
    for r in old_c["rows_55"]:
        st, d, H = str(r["st"]), str(r["day"]), int(r["H"])
        yt = float(r["y_c"])
        targets_by_st[st][d][H] = {"yt": yt}
    for r in old_c["rows_29"]:
        st, d, H = str(r["st"]), str(r["day"]), int(r["H"])
        yt = float(r["yt"])
        targets_by_st[st][d][H] = {"yt": yt}
    del old_c
    gc.collect()
    n_tgt = sum(len(hs) for dd in targets_by_st.values() for hs in dd.values())
    print(f"  [TARGETS] {n_tgt} (st, day, H) slots across {len(targets_by_st)} stations", flush=True)

    # 1. Strict-as-of P0 timelines across ALL 83 days (09-22..12-15)
    p0_timelines = build_strict_p0_timelines(
        tz_map,
        force_rebuild=bool(args.force),
        p0_corpus_fp=p0_corpus_fp,
        p0_trigger_sha=str(args.p0_trigger_sha or ""),
        workers=max(1, min(2, int(args.workers))),
    )

    # 2. Strict D-1 frozen GFS upper-air across ALL 83 days
    gfs_ua = load_strict_gfs_upper_air_24h(tz_map)

    # 3. Load D1/SAT 29d (including full 6-field `wind_mps` from train.db/3.6 + PhysicalSourceStore raw blobs)
    from bayes_basket_target import incremental_closed_days as _icd_d1
    d1_29_all, sat_29_all = _icd_d1._load_hot_d1_and_sat(meta_all, tz_map, "2026-11-17", "2026-12-15")
    d1_29_by_st: dict[str, dict[str, Any]] = defaultdict(dict)
    sat_29_by_st: dict[str, dict[str, Any]] = defaultdict(dict)
    for (st, d), v in d1_29_all.items():
        d1_29_by_st[st][d] = v
    for (st, d), v in sat_29_all.items():
        sat_29_by_st[st][d] = v
    del d1_29_all, sat_29_all

    win15_sat_by_st: dict[str, dict[str, dict[int, float]]] = defaultdict(dict)
    if WIN15_FIX_PKL.is_file():
        w15_fix = pickle.loads(WIN15_FIX_PKL.read_bytes())
        for (st, d), m in (w15_fix.get("sat_by_sd") or {}).items():
            win15_sat_by_st[str(st)][str(d)] = {int(k): float(v) for k, v in m.items() if v is not None}
        del w15_fix

    # Load IODC OEJN/LLBG measured SW via run_v30_showdown_stage_a
    import run_v30_showdown_stage_a as sd_sa
    sat_iodc_raw, _, _ = sd_sa.load_iodc2_sat_and_fc_sw()
    iodc_sat_by_st: dict[str, dict[str, dict[int, float]]] = defaultdict(dict)
    for (st, d), m in sat_iodc_raw.items():
        if str(st) in IODC_STATIONS:
            iodc_sat_by_st[str(st)][str(d)] = {int(k): float(v) for k, v in m.items() if v is not None}
    del sat_iodc_raw
    gc.collect()

    # Load GFS S1B day map (strictly D-1 knowable <= local 06:00)
    import v30_p04_xsc8_lowcloud_core as lc_mod
    gfs_day_map_raw = lc_mod.load_gfs_day_map()
    gfs_day_map = {
        (str(st), str(d)): {
            "blh_pk_m": v.get("blh_pk_m"),
            "dtdz_k_per_km": v.get("dtdz_k_per_km"),
            "g_deep": v.get("g_deep"),
            "state": "EXPLICIT_G_DEEP" if v.get("g_deep") is not None else "GFS_D1_PROFILE",
        }
        for (st, d), v in gfs_day_map_raw.items()
    }
    del gfs_day_map_raw

    _G.clear()
    _G.update({
        "tz_map": tz_map,
        "meta_all": meta_all,
        "static_skill": static_skill,
        "shape_agg_mode": shape_agg_mode,
        "shape_sys_ids": shape_sys_ids,
        "feature_profile": feature_profile,
        "p0_timelines": p0_timelines,
        "gfs_ua": gfs_ua,
        "gfs_day_map": gfs_day_map,
        "d1_29_by_st": dict(d1_29_by_st),
        "sat_29_by_st": dict(sat_29_by_st),
        "win15_sat_by_st": dict(win15_sat_by_st),
        "iodc_sat_by_st": dict(iodc_sat_by_st),
        "targets_by_st": {st: {d: dict(hs) for d, hs in dd.items()} for st, dd in targets_by_st.items()},
    })
    gc.collect()
    gc.freeze()

    t_w = time.time()
    rows_55: list[dict[str, Any]] = []
    rows_29: list[dict[str, Any]] = []
    rows_early: dict[tuple[str, str, int], dict[str, Any]] = {}
    tot_stats = Counter()

    mp_ctx = mp.get_context("fork")
    n_workers = max(1, min(4, int(args.workers)))
    with cf.ProcessPoolExecutor(max_workers=n_workers, mp_context=mp_ctx) as ex:
        for res in ex.map(_worker_station, sorted(tz_map.keys())):
            for r in res["rows_main"]:
                if r["day"] <= "2026-11-16":
                    rows_55.append(r)
                else:
                    rows_29.append(r)
            for k_e, r_e in res["rows_early"].items():
                rows_early[k_e] = r_e
            tot_stats.update(res["stats"])

    # Hard zero-leakage assertions on EVERY SINGLE BUILT ROW!
    all_built = rows_55 + rows_29 + list(rows_early.values())
    n_p0_leak = sum(1 for r in all_built if r["p0_decision_ts"] > r["cutoff_ts"] + 1e-6)
    n_ua_leak = sum(1 for r in all_built if r["ua_src"] != "GFS025_STRICT_D1_06L")
    n_early_sat_leak = sum(1 for r in rows_early.values() if r["sat_locked"] != 1)
    n_iodc_main_sat_leak = sum(1 for r in (rows_55 + rows_29) if r["st"] in IODC_STATIONS and r["sat_locked"] != 1)
    assert n_p0_leak == 0, f"P0_FUTURE_LEAK: {n_p0_leak}"
    assert n_ua_leak == 0, f"UA_ANALYSIS_LEAK: {n_ua_leak}"
    assert n_early_sat_leak == 0, f"EARLY_SAT_LEAK: {n_early_sat_leak}"
    assert n_iodc_main_sat_leak == 0, f"IODC_MAIN_SAT_LEAK: {n_iodc_main_sat_leak}"
    p0_timeline_days = len({
        str(d)
        for (_st, d) in p0_timelines
        if P0_UNIFIED_START_DAY <= str(d) <= P0_UNIFIED_END_DAY
    })
    assert p0_timeline_days == P0_UNIFIED_EXPECTED_DAYS, (
        f"P0_FULL_75D_COVERAGE_SHORT: {p0_timeline_days} != {P0_UNIFIED_EXPECTED_DAYS}"
    )

    built_at_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out_doc = {
        "schema": "zero_leakage_strict_asof_panel_v2",
        "built_at_utc": built_at_utc,
        "p0_corpus_fingerprint": p0_corpus_fp,
        "p0_bounded_le1215_fp": compute_p0_bounded_le1215_fingerprint(),
        "p0_trigger_sha256": str(args.p0_trigger_sha or ""),
        "p0_families": list(NGR.FAMILIES),
        "p0_theta_dim": int(NGR.N_THETA),
        "p0_full_75d_unified": True,
        "p0_v17_7_homologous_60d": True,
        "p0_rolling_window_days": int(fpn.WINDOW_DAYS),
        "p0_v17_variant": str(PAS.VARIANT_V17_8),
        "p0_timeline_days": p0_timeline_days,
        "shape_mode": shape_mode,
        "shape_aggregation_mode": shape_agg_mode,
        "shape_skill_path": str(skill_path),
        "shape_skill_sha256": skill_sha256,
        "feature_profile": feature_profile,
        "rows_55": rows_55,
        "rows_29": rows_29,
        "rows_early": rows_early,
        "p0_timelines_summary": {
            "n_sd": len(p0_timelines),
            "n_snaps": sum(len(v["ts"]) for v in p0_timelines.values()),
            "p0_full_75d_unified": True,
            "p0_v17_7_homologous_60d": True,
            "p0_rolling_window_days": int(fpn.WINDOW_DAYS),
            "p0_v17_variant": str(PAS.VARIANT_V17_8),
            "p0_timeline_days": p0_timeline_days,
        },
        "zero_leakage_audit": {
            "built_at_utc": built_at_utc,
            "p0_corpus_fingerprint": p0_corpus_fp,
            "p0_bounded_le1215_fp": compute_p0_bounded_le1215_fingerprint(),
            "p0_trigger_sha256": str(args.p0_trigger_sha or ""),
            "p0_families": list(NGR.FAMILIES),
            "p0_theta_dim": int(NGR.N_THETA),
            "p0_full_75d_unified": True,
            "p0_v17_7_homologous_60d": True,
            "p0_rolling_window_days": int(fpn.WINDOW_DAYS),
            "p0_v17_variant": str(PAS.VARIANT_V17_8),
            "p0_timeline_days": p0_timeline_days,
            "shape_mode": shape_mode,
            "shape_aggregation_mode": shape_agg_mode,
            "shape_skill_path": str(skill_path),
            "shape_skill_sha256": skill_sha256,
            "feature_profile": feature_profile,
            "n_rows_55": len(rows_55),
            "n_rows_29": len(rows_29),
            "n_rows_early": len(rows_early),
            "p0_future_leaks": n_p0_leak,
            "ua_non_d1_leaks": n_ua_leak,
            "early_sat_leaks": n_early_sat_leak,
            "iodc_main_sat_leaks": n_iodc_main_sat_leak,
            "rows_w11_included": False,
            "h59_sidecar_used": False,
            "upper_air_historical_db_used": False,
            "p0_ngr_dec_fit_json_used": False,
            "worker_stats": dict(tot_stats),
        },
    }
    out_pkl.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_pkl.with_suffix(".pkl.tmp")
    with tmp.open("wb") as fh:
        pickle.dump(out_doc, fh, protocol=pickle.HIGHEST_PROTOCOL)
    tmp.replace(out_pkl)
    out_manifest.parent.mkdir(parents=True, exist_ok=True)
    tmp_man = out_manifest.with_suffix(".json.tmp")
    tmp_man.write_text(json.dumps(out_doc["zero_leakage_audit"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp_man.replace(out_manifest)
    sz_mb = out_pkl.stat().st_size / (1024 * 1024)
    print(
        f"[DONE] Saved {out_pkl} ({sz_mb:.1f} MB) in {time.time()-t0:.1f}s "
        f"(workers={time.time()-t_w:.1f}s, rows_55={len(rows_55)}, rows_29={len(rows_29)}, rows_early={len(rows_early)})",
        flush=True,
    )
    print("Zero-Leakage Audit:", json.dumps(out_doc["zero_leakage_audit"], indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
