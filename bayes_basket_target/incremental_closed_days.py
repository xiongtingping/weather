#!/usr/bin/env python3
"""100% Read-Only Incremental Hot-SSD Causal Stage-A/B Hourly Row Materializer (> 2026-12-15).

Extends the strict-as-of zero-leakage hourly evaluation & training stream seamlessly past
`2026-12-15` (`2026-12-16 .. latest_closed_day`, appending 1 newly closed day each morning
in `O(Delta_days)` ~3s/day) using ONLY production read-only stores (`?mode=ro` + `PRAGMA query_only=ON`):
  - Formal settlement truths (`settled_tmax_c`): `/Users/xiong/weather_hot/bayes_basket_target_ssot.db`
    (`basket_station_day_settlement_label`, strictly closed days `< today_utc` with `>= 40` stations).
  - Strict `< day` rolling-60d `P0 v17.8` walk-forward timelines (`p0_decision_ts <= cutoff_ts`):
    `p0_ngr_records_cache_v1.json` + hot `SSOT` `07:30L` morning P0 snapshots via `replay_p0_strict_oos`.
  - Strict D-1 frozen GFS 0.25deg upper-air (`published_at_utc / knowable_at_utc <= local 06:00`):
    `/Users/xiong/weather_hot/gfs025_upper_air_live.db` (+ cold `gfs025_upper_air_2yr.db` for `<= 2026-12-18` if mounted).
  - Strict `<= cutoff_ts - 60s` settling METARs: `/Users/xiong/weather_hot/archive.db`.
  - Strict `<= cutoff_ts` native diurnal curves & Fast-4 NWP: `/Users/xiong/weather_hot/regional_point_runs.sqlite`.
  - Strict D-1 forecasts & lag-gated (`+26m` IODC / `+20m` others) satellite SW:
    `/Users/xiong/weather_hot/mos_facts_index/*_v3.sqlite` + `data/physical_increment_evidence/facts`.
  - Strict causal upwind satellite clear-sky ring (`kt_ring`): `/Users/xiong/weather_hot/sat_kt_ring_live_v1.sqlite`.

Shared by both:
  1. `scripts/fit_stage_b.py` (Decoupled daily rolling causal Stage-B auto-fitter)
  2. `scripts/sync_stage_a_2yr_corpus.py` (Auto-incremental 2-year Stage-A training corpus refresh)
"""
from __future__ import annotations

import bisect
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import gc
import hashlib
import json
import math
from pathlib import Path
import pickle
import sqlite3
import sys
import time
from typing import Any, Mapping
from zoneinfo import ZoneInfo

import numpy as np

from . import fast4_nwp_live_lookup as f4_live
from . import p0_analog_shift as PAS
from . import p0_ngr as NGR
from . import sat_kt_ring_store as kt_store
from . import seb_bayes_p1 as seb_p1
from .awc_meteorology import (
    decode_full_metar_16cat,
    summarize_settling_temperature_trajectory,
)
from .contracts import ContractError
from .metar_precision import REMARK_RESOLUTION_C, WHOLE_DEGREE_RESOLUTION_C
from .metar_trajectory import hard_bound_excluded_buckets, quantization_safe_hard_bound_c
from .mos_native_shape import (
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
from .mos_prefix_acceptance import decode_metar_physics, hourly_axis, match_hours
from .regional_point_lane import retired_cell_row
from .settlement_basis import report_settles
from .settlement_time import hours_to_settlement
from .station_archetypes import F_UNIT_STATIONS

ROOT = Path(__file__).resolve().parents[1]
HOT = Path("/Users/xiong/weather_hot")
COLD = Path("/Volumes/weather_data/weather_cold")

SSOT_DB = HOT / "bayes_basket_target_ssot.db"
ARCHIVE_DB = HOT / "archive.db"
REGIONAL_DB = HOT / "regional_point_runs.sqlite"
GFS_LIVE_UA_DB = HOT / "gfs025_upper_air_live.db"
GFS_COLD_UA_DB = COLD / "gfs025_upper_air_2yr.db"
KT_RING_LIVE_DB = HOT / "sat_kt_ring_live_v1.sqlite"
KT_RING_BACKFILL_DB = HOT / "cache" / "sat_kt_ring_83d_backfill_v1.sqlite"
TRAIN_D1_DB = ROOT / "data" / "tmax_physics" / "train.db"
MOS_FACTS_INDEX_DIR = HOT / "mos_facts_index"
PIE_FACTS_DIR = ROOT / "data" / "physical_increment_evidence" / "facts"
PIE_OBJECTS_DIR = ROOT / "data" / "physical_increment_evidence" / "objects"
BEST_MATCH_DIR = HOT / "runtime" / "best_match_hourly"
BEST_MATCH_DIRS: tuple[Path, ...] = (
    HOT / "runtime" / "best_match_hourly",
    ROOT / "data" / "runtime" / "best_match_hourly",
)

P0_NGR_RECS_JSON = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_records_cache_v1.json"
P0_NGR_DET_HIST_JSON = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_det_history_cache_v1.json"
BASE_P0_TIMELINES_PKL = HOT / "cache" / "_zero_leak_p0_timelines_v2.pkl"
INCREMENTAL_ROWS_CACHE_PKL = HOT / "cache" / "_incremental_closed_days_seb_rows_v1.pkl"

INCREMENTAL_BASE_START_DAY = "2026-12-16"
MIN_SETTLED_STATIONS_PER_CLOSED_DAY = 40
RETENTION_DAYS = 150
RETIRED_STATIONS = frozenset({"KBKF"})
IODC_STATIONS = frozenset({"OEJN", "LLBG"})
SAT_LAG_MINUTES_IODC = 26.0
SAT_LAG_MINUTES_DEFAULT = 20.0
DAYTIME_HOURS: tuple[int, ...] = tuple(range(8, 22))


def ro_connect(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True, timeout=30.0)
    con.execute("PRAGMA query_only=ON")
    return con


def _parse_iso_ts(val: str) -> float:
    s = str(val).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return float(dt.timestamp())


def _parse_iso_dt(val: str) -> datetime:
    s = str(val).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def compute_p0_arch_fingerprint() -> str:
    """Architecture-only P0 fingerprint invariant to daily appending of new closed days."""
    h = hashlib.sha256()
    meta = {
        "families": list(NGR.FAMILIES),
        "det_products": list(NGR.DET_PRODUCTS),
        "regional_products": list(NGR.REGIONAL_PRODUCTS),
        "n_theta": int(NGR.N_THETA),
        "p0_window_days": 60,
        "p0_v17_variant": str(PAS.VARIANT_V17_8),
    }
    h.update(json.dumps(meta, sort_keys=True).encode("utf-8"))
    return h.hexdigest()


def compute_p0_corpus_fingerprint(recs_path: Path = P0_NGR_RECS_JSON) -> str:
    h = hashlib.sha256()
    meta = {
        "families": list(NGR.FAMILIES),
        "det_products": list(NGR.DET_PRODUCTS),
        "regional_products": list(NGR.REGIONAL_PRODUCTS),
        "n_theta": int(NGR.N_THETA),
        "p0_window_days": 60,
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


def discover_closed_formal_truths(
    *,
    after_day: str = "2026-12-15",
    min_stations_per_day: int = MIN_SETTLED_STATIONS_PER_CLOSED_DAY,
    ssot_db: Path = SSOT_DB,
    today_utc: str | None = None,
) -> tuple[list[str], dict[tuple[str, str], float], dict[str, str]]:
    """Return `(closed_days, truth_by_sd, tz_map)` for strictly closed settled days `> after_day`."""
    if not ssot_db.is_file():
        return [], {}, {}
    today_s = today_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    con = ro_connect(ssot_db)
    try:
        tz_map = {
            str(st).upper(): str(tz)
            for st, tz in con.execute(
                "SELECT station_id, settlement_timezone FROM calibration_station_market_timezone_binding "
                "WHERE station_id != '' AND station_id != '*'"
            )
            if str(st).upper() not in RETIRED_STATIONS
        }
        raw_by_day: dict[str, dict[str, float]] = defaultdict(dict)
        for st_r, d_r, _rev, stmax in con.execute(
            """
            SELECT station_id, event_date, truth_revision_no, settled_tmax_c
            FROM basket_station_day_settlement_label
            WHERE event_date > ? AND event_date < ? AND settled_tmax_c IS NOT NULL
            ORDER BY station_id ASC, event_date ASC, truth_revision_no ASC
            """,
            (str(after_day), str(today_s)),
        ):
            st_u = str(st_r).strip().upper()
            d_s = str(d_r).strip()
            if not st_u or st_u in RETIRED_STATIONS or st_u not in tz_map:
                continue
            val = float(stmax)
            if math.isfinite(val):
                raw_by_day[d_s][st_u] = val
    finally:
        con.close()

    closed_days = sorted(d for d, smap in raw_by_day.items() if len(smap) >= int(min_stations_per_day))
    truth_by_sd = {
        (st_u, d_s): val
        for d_s in closed_days
        for st_u, val in raw_by_day[d_s].items()
    }
    return closed_days, truth_by_sd, tz_map


def _build_incremental_p0_timelines(
    eval_days: list[str],
    tz_map: Mapping[str, str],
    *,
    recs_path: Path = P0_NGR_RECS_JSON,
    det_hist_path: Path = P0_NGR_DET_HIST_JSON,
    ssot_db: Path = SSOT_DB,
    regional_db: Path = REGIONAL_DB,
    base_timelines_pkl: Path = BASE_P0_TIMELINES_PKL,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Build strict `< day` causal rolling-60d `P0 v17.8` timelines ONLY for `eval_days`."""
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    import fit_p0_ngr as fpn  # noqa: PLC0415
    import replay_p0_strict_oos as rpso  # noqa: PLC0415
    from scripts.ssot_cold_offload import index_hint  # noqa: PLC0415

    out: dict[tuple[str, str], dict[str, Any]] = {}
    if base_timelines_pkl.is_file():
        try:
            base_doc = pickle.loads(base_timelines_pkl.read_bytes())
            for k, v in (base_doc.get("timelines") or {}).items():
                if k[1] >= "2026-12-14":
                    out[k] = v
            del base_doc
        except Exception:
            pass

    days_to_run = sorted(d for d in set(eval_days) if d > "2026-12-15")
    if not days_to_run or not recs_path.is_file():
        return out

    max_eval = max(days_to_run)
    min_eval = min(days_to_run)
    cache_doc = json.loads(recs_path.read_text(encoding="utf-8"))
    all_ngr_recs: list[dict[str, Any]] = []
    for sd_k, entry in sorted((cache_doc.get("station_days") or {}).items()):
        yv = entry.get("y_c") if isinstance(entry, dict) else None
        st_k = str(sd_k).split("|", 1)[0].upper() if "|" in str(sd_k) else ""
        for r in (entry.get("records") or ()):
            if str(r.get("day", "")) <= max_eval:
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
                if str(x[0]) <= max_eval
            ]
            for st, rows in (det_doc.get("stations") or {}).items()
        }
        del det_doc
        gc.collect()

    # Harvest causal ~07:30L morning P0 records from hot SSOT for `days_to_run`
    morn_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if ssot_db.is_file() and regional_db.is_file():
        roster = sorted(tz_map.keys())
        scon = ro_connect(ssot_db)
        try:
            envelopes_sql = fpn.ENVELOPES_SQL_TEMPLATE.format(
                hint=index_hint(scon, "basket_probability_envelope", "basket_probability_envelope_asof_idx")
            )
            truth_by_st: dict[str, dict[str, float]] = {}
            picks_by_sd: dict[tuple[str, str], dict[str, tuple]] = {}
            for st in roster:
                truth: dict[str, float] = {}
                for d_str, _rev, tmax in scon.execute(fpn.TRUTH_SQL, (st, min_eval, max_eval)):
                    if tmax is not None and str(d_str) in days_to_run:
                        truth[str(d_str)] = float(tmax)
                if not truth:
                    continue
                truth_by_st[st] = truth
                for d_str in sorted(truth):
                    best_morn: tuple[float, tuple] | None = None
                    for row in scon.execute(envelopes_sql, (st, d_str)):
                        try:
                            hrs = float(hours_to_settlement(d_str, as_of_utc=row[0], settlement_timezone=row[1]))
                        except Exception:
                            continue
                        if 16.5 - 1e-6 <= hrs <= 20.5:
                            if best_morn is None or hrs < best_morn[0]:
                                best_morn = (hrs, row)
                        elif hrs < 16.5 - 1e-6:
                            break
                    if best_morn is not None:
                        picks_by_sd[(st, d_str)] = {"near": best_morn}
        finally:
            scon.close()
        if picks_by_sd:
            rcon = ro_connect(regional_db)
            try:
                morn_recs, _ = fpn._materialize_records_from_picks(
                    rcon, roster=roster, truth_by_st=truth_by_st, picks_by_sd=picks_by_sd
                )
            finally:
                rcon.close()
            for mr in morn_recs:
                mr["band"] = "near"
                mr["is_morn_0730"] = True
                morn_by_day[str(mr["day"])].append(mr)

    terrain = NGR.load_terrain_table()
    wf_p0 = rpso.run_strict_60d_p0_v17_7_walkforward(
        all_ngr_recs,
        eval_days=days_to_run,
        tz_by_station=dict(tz_map),
        window_days=int(fpn.WINDOW_DAYS),
        min_train_days=int(fpn.MIN_TRAIN_DAYS),
        det_history=det_hist,
        extra_eval_records_by_day=morn_by_day,
        terrain_table=terrain,
        workers=min(2, max(1, len(days_to_run))),
        verbose=False,
    )
    if int(wf_p0["max_fit_end_minus_eval_day"]) > -1:
        raise RuntimeError(f"P0_FUTURE_FIT_LEAK:{wf_p0['max_fit_end_minus_eval_day']}")

    raw_by_sd: dict[tuple[str, str], list[tuple[float, dict[str, Any]]]] = defaultdict(list)
    for pred in wf_p0["predictions"]:
        st = str(pred["station"]).upper()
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
        mu_cont = mu_raw if math.isfinite(mu_raw) else float(
            p0_unmasked_mean_c(
                {
                    "ordered_buckets": ordered,
                    "bucket_intervals_c": ivd,
                    "probabilities": dict(zip(ordered, pv.tolist())),
                }
            )
        )
        band_tag = "morn0730" if pred.get("is_morn_0730") else str(pred.get("band", "unk"))
        raw_by_sd[(st, day)].append(
            (
                dec_ts,
                {
                    "ordered": ordered,
                    "ivs": ivs,
                    "p0_u": pv.astype(np.float32),
                    "p0_mu": mu_cont,
                    "src": f"p0_ngr_v17_8_60d_strict_wf_{band_tag}",
                    "decision_ts": dec_ts,
                },
            )
        )

    for k, items in raw_by_sd.items():
        items.sort(key=lambda x: x[0])
        out[k] = {"ts": [x[0] for x in items], "items": [x[1] for x in items]}
    return out


def _lookup_p0_asof(
    p0_timelines: Mapping[tuple[str, str], Mapping[str, Any]],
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
    item = dict(tl["items"][idx])
    if float(item["decision_ts"]) > float(cutoff_ts) + 1e-6:
        raise RuntimeError(f"P0_FUTURE_LEAK:{station}:{day}:{item['decision_ts']}>{cutoff_ts}")
    return item


def _load_strict_d1_upper_air(
    tz_map: Mapping[str, str],
    d_lo: str,
    d_hi: str,
    *,
    live_ua_db: Path = GFS_LIVE_UA_DB,
    cold_ua_db: Path = GFS_COLD_UA_DB,
) -> tuple[
    dict[tuple[str, str], dict[str, list[float | None]]],
    dict[tuple[str, str], dict[str, Any]],
]:
    """Load strict D-1 frozen (`knowable_ts <= local 06:00`) GFS 0.25deg upper-air & BLH profile."""
    lo_iso = (date.fromisoformat(d_lo) - timedelta(days=2)).isoformat() + "T00:00:00Z"
    hi_iso = (date.fromisoformat(d_hi) + timedelta(days=2)).isoformat() + "T12:00:00Z"
    by_st: dict[str, list[tuple[float, float, float, float, float, float, float]]] = defaultdict(list)

    if d_lo <= "2026-12-19" and cold_ua_db.is_file():
        ccon = ro_connect(cold_ua_db)
        try:
            for st, rinit, vutc, know, t925, t850, t700, blh in ccon.execute(
                """
                SELECT station_id, run_init_utc, valid_utc, knowable_at_utc, t925_c, t850_c, t700_c, blh_m
                FROM gfs025_upper_air
                WHERE valid_utc >= ? AND valid_utc <= ?
                  AND knowable_at_utc IS NOT NULL AND t850_c IS NOT NULL
                """,
                (lo_iso, hi_iso),
            ):
                by_st[str(st).upper()].append(
                    (
                        _parse_iso_ts(vutc),
                        _parse_iso_ts(know),
                        _parse_iso_ts(rinit),
                        float(t850),
                        float(t925) if t925 is not None else float("nan"),
                        float(t700) if t700 is not None else float("nan"),
                        float(blh) if blh is not None else float("nan"),
                    )
                )
        finally:
            ccon.close()

    if live_ua_db.is_file():
        lcon = ro_connect(live_ua_db)
        try:
            for st, rutc, vutc, pub_utc, t925, t850, t700, blh in lcon.execute(
                """
                SELECT station_id, run_utc, valid_utc, published_at_utc, t925_c, t850_c, t700_c, blh_m
                FROM gfs025_upper_air_live
                WHERE valid_utc >= ? AND valid_utc <= ?
                  AND published_at_utc IS NOT NULL AND t850_c IS NOT NULL
                """,
                (lo_iso, hi_iso),
            ):
                by_st[str(st).upper()].append(
                    (
                        _parse_iso_ts(vutc),
                        _parse_iso_ts(pub_utc),
                        _parse_iso_ts(rutc),
                        float(t850),
                        float(t925) if t925 is not None else float("nan"),
                        float(t700) if t700 is not None else float("nan"),
                        float(blh) if blh is not None else float("nan"),
                    )
                )
        finally:
            lcon.close()

    days_all: list[str] = []
    cur = date.fromisoformat(d_lo)
    end = date.fromisoformat(d_hi)
    while cur <= end:
        days_all.append(cur.isoformat())
        cur += timedelta(days=1)

    ua_24h: dict[tuple[str, str], dict[str, list[float | None]]] = {}
    gfs_prof_map: dict[tuple[str, str], dict[str, Any]] = {}
    grid = np.arange(24, dtype=float)

    for st, tz_s in sorted(tz_map.items()):
        tz = ZoneInfo(tz_s)
        rows_st = by_st.get(st, [])
        if not rows_st:
            continue
        for d in days_all:
            d_obj = date.fromisoformat(d)
            t0_loc = datetime(d_obj.year, d_obj.month, d_obj.day, 0, 0, tzinfo=tz).timestamp()
            t_cut = datetime(d_obj.year, d_obj.month, d_obj.day, 6, 0, tzinfo=tz).timestamp()
            t_win_lo = t0_loc - 6 * 3600.0
            t_win_hi = t0_loc + 30 * 3600.0
            best_by_vt: dict[float, tuple[float, float, float, float, float]] = {}
            for v_ts, k_ts, r_ts, t850, t925, t700, blh in rows_st:
                if k_ts > t_cut or v_ts < t_win_lo or v_ts > t_win_hi:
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

            def _interp_col(vals: np.ndarray) -> list[float | None]:
                m = np.isfinite(vals)
                if int(m.sum()) < 2:
                    return [None] * 24
                return [float(x) for x in np.interp(grid, hrs[m], vals[m])]

            c850 = _interp_col(arr850)
            c925 = _interp_col(arr925)
            c700 = _interp_col(arr700)
            cblh = _interp_col(arrblh)
            ua_24h[(st, d)] = {"t850_c": c850, "t925_c": c925, "t700_c": c700, "blh_m": cblh}

            pk_blhs = [float(cblh[h]) for h in range(11, 18) if cblh[h] is not None and math.isfinite(float(cblh[h]))]
            pk_850 = [float(c850[h]) for h in range(12, 17) if c850[h] is not None and math.isfinite(float(c850[h]))]
            pk_925 = [float(c925[h]) for h in range(12, 17) if c925[h] is not None and math.isfinite(float(c925[h]))]
            pk_700 = [float(c700[h]) for h in range(12, 17) if c700[h] is not None and math.isfinite(float(c700[h]))]
            blh_pk = max(pk_blhs) if pk_blhs else None
            dtdz: float | None = None
            if pk_850 and pk_925:
                from .gfs025_upper_air_live_stream import compute_safe_agl_dtdz  # noqa: PLC0415

                elev_st = float(seb_p1._load_station_elevations().get(st, 0.0))
                m925 = float(np.mean(pk_925))
                m850 = float(np.mean(pk_850))
                if pk_700:
                    dtdz = compute_safe_agl_dtdz(m925, m850, float(np.mean(pk_700)), elev_st)
                else:
                    th925 = (m925 + 273.15) * ((1000.0 / 925.0) ** 0.2857)
                    th850 = (m850 + 273.15) * ((1000.0 / 850.0) ** 0.2857)
                    dtdz = float((th850 - th925) / 0.70)
            gfs_prof_map[(st, d)] = {
                "blh_pk_m": blh_pk,
                "dtdz_k_per_km": dtdz,
                "g_deep": None,
                "state": "GFS_D1_PROFILE",
            }
    return ua_24h, gfs_prof_map


def _load_hot_d1_and_sat(
    meta_all: Mapping[str, Mapping[str, Any]],
    tz_map: Mapping[str, str],
    d_lo: str,
    d_hi: str,
) -> tuple[
    dict[tuple[str, str], dict[int, dict[str, float]]],
    dict[tuple[str, str], dict[int, float]],
]:
    """Load D-1 hourly forecast & measured satellite SW for `[d_lo, d_hi]` from hot SSD fact indexes."""
    d1_by_sd: dict[tuple[str, str], dict[int, dict[str, float]]] = defaultdict(lambda: defaultdict(dict))
    sat_by_sd: dict[tuple[str, str], dict[int, float]] = defaultdict(dict)
    tz_cache = {st: ZoneInfo(tz_s) for st, tz_s in tz_map.items()}

    # Layer 3 (background fallback): best_match_hourly JSONs on hot/SSD runtime dirs
    coord_to_st: dict[str, list[str]] = defaultdict(list)
    for st, m in meta_all.items():
        if st in tz_cache and m.get("latitude") is not None and m.get("longitude") is not None:
            coord_to_st[f"{float(m['latitude']):.3f},{float(m['longitude']):.3f}"].append(st)
    bm_days: list[str] = []
    cur_bm = date.fromisoformat(d_lo)
    end_bm = date.fromisoformat(d_hi)
    while cur_bm <= end_bm:
        bm_days.append(cur_bm.isoformat())
        cur_bm += timedelta(days=1)
    for bm_dir in BEST_MATCH_DIRS:
        if not bm_dir.is_dir():
            continue
        for dt in bm_days:
            for ck, sts_ck in coord_to_st.items():
                p = bm_dir / f"{ck}_{dt}.json"
                if not p.is_file():
                    continue
                try:
                    doc = json.loads(p.read_text(encoding="utf-8"))
                    hr = doc.get("hourly") or {}
                    h_units = doc.get("hourly_units") or {}
                    w_unit = str(h_units.get("wind_speed_10m") or "km/h").strip().lower()
                    w_is_mps = w_unit in {"m/s", "ms", "m s-1"}
                    times = hr.get("time") or []
                    for idx, ts in enumerate(times):
                        if not str(ts).startswith(dt):
                            continue
                        hh = int(str(ts)[11:13])
                        row: dict[str, float] = {}
                        for src_k, dst_k in (
                            ("temperature_2m", "temp"),
                            ("shortwave_radiation", "sw"),
                            ("cloud_cover", "cloud_pct"),
                            ("dew_point_2m", "dew_c"),
                            ("relative_humidity_2m", "rh_pct"),
                            ("wind_speed_10m", "wind_mps"),
                        ):
                            arr = hr.get(src_k)
                            if isinstance(arr, list) and idx < len(arr) and arr[idx] is not None:
                                vf = float(arr[idx])
                                if src_k == "wind_speed_10m" and not w_is_mps:
                                    vf /= 3.6
                                row[dst_k] = vf
                        if row:
                            for st in sts_ck:
                                d1_by_sd[(st, dt)][hh].update(row)
                except Exception:
                    continue

    # Layer 2: local SSD train.db (`forecast_d1_hourly` + `sw_measured_hourly`) for `<= 2026-12-09`
    if d_lo <= "2026-12-09" and TRAIN_D1_DB.is_file():
        con_tr = ro_connect(TRAIN_D1_DB)
        try:
            tr_lo = (date.fromisoformat(d_lo) - timedelta(days=1)).isoformat() + "T00:00:00Z"
            tr_hi = min("2026-12-09T23:59:59Z", (date.fromisoformat(d_hi) + timedelta(days=1)).isoformat() + "T23:59:59Z")
            vmap_tr = {
                "temperature_2m": "temp",
                "shortwave_radiation": "sw",
                "cloud_cover": "cloud_pct",
                "dew_point_2m": "dew_c",
                "relative_humidity_2m": "rh_pct",
                "wind_speed_10m": "wind_mps",
            }
            tr_utc_by_st_var: dict[tuple[str, str], dict[float, float]] = defaultdict(dict)
            for st_r, v_utc, var_r, val_r in con_tr.execute(
                """
                SELECT station, valid_utc, variable, value
                FROM forecast_d1_hourly
                WHERE valid_utc >= ? AND valid_utc <= ?
                  AND variable IN ('temperature_2m','shortwave_radiation','cloud_cover','dew_point_2m','relative_humidity_2m','wind_speed_10m')
                """,
                (tr_lo, tr_hi),
            ):
                st_u = str(st_r or "").upper()
                if st_u not in tz_cache or val_r is None or var_r not in vmap_tr:
                    continue
                vf = float(val_r)
                if var_r == "wind_speed_10m":
                    vf /= 3.6
                ts_v = _parse_iso_ts(str(v_utc))
                tr_utc_by_st_var[(st_u, vmap_tr[var_r])][ts_v] = vf
                dt_loc = datetime.fromtimestamp(ts_v, tz=timezone.utc).astimezone(tz_cache[st_u])
                d_l = dt_loc.date().isoformat()
                if dt_loc.minute == 0 and d_lo <= d_l <= d_hi:
                    d1_by_sd[(st_u, d_l)][dt_loc.hour][vmap_tr[var_r]] = vf

            # Populate half-hour settlement zones (e.g. VILK/VECC UTC+5:30) via exact ±30m average
            for st_u, tz_o in tz_cache.items():
                for d_l in bm_days:
                    if d_l > "2026-12-09":
                        continue
                    d_o = date.fromisoformat(d_l)
                    t0_ts = datetime(d_o.year, d_o.month, d_o.day, 0, 0, tzinfo=tz_o).timestamp()
                    if int(round(t0_ts)) % 3600 == 0:
                        continue
                    for hh in range(24):
                        at_ts = datetime(d_o.year, d_o.month, d_o.day, hh, 0, tzinfo=tz_o).timestamp()
                        for out_k in ("temp", "sw", "cloud_pct", "dew_c", "rh_pct", "wind_mps"):
                            mp_sv = tr_utc_by_st_var.get((st_u, out_k))
                            if mp_sv and (at_ts - 1800.0) in mp_sv and (at_ts + 1800.0) in mp_sv:
                                d1_by_sd[(st_u, d_l)][hh][out_k] = 0.5 * (
                                    mp_sv[at_ts - 1800.0] + mp_sv[at_ts + 1800.0]
                                )

            for st_r, h_utc, sw_v in con_tr.execute(
                """
                SELECT station, hour_utc, sw_wm2
                FROM sw_measured_hourly
                WHERE hour_utc >= ? AND hour_utc <= ?
                  AND sw_wm2 IS NOT NULL
                """,
                (tr_lo, tr_hi),
            ):
                st_u = str(st_r or "").upper()
                if st_u not in tz_cache:
                    continue
                dt_loc = _parse_iso_dt(str(h_utc)).astimezone(tz_cache[st_u])
                d_l = dt_loc.date().isoformat()
                if d_lo <= d_l <= d_hi:
                    sat_by_sd[(st_u, d_l)][dt_loc.hour] = float(sw_v)
        finally:
            con_tr.close()

    # Layer 1 (highest priority): PhysicalSourceStore facts & raw D-1 blobs (`objects/<sha256>.blob`)
    def _find_fact(fk_l: str) -> Path | None:
        p1 = PIE_FACTS_DIR / f"{fk_l}.json"
        if p1.is_file():
            return p1
        p2 = PIE_FACTS_DIR / fk_l[:2] / f"{fk_l}.json"
        if p2.is_file():
            return p2
        return None

    def _find_blob(sha_l: str) -> Path | None:
        if not sha_l:
            return None
        p1 = PIE_OBJECTS_DIR / f"{sha_l}.blob"
        if p1.is_file():
            return p1
        p2 = PIE_OBJECTS_DIR / sha_l[:2] / f"{sha_l}.blob"
        if p2.is_file():
            return p2
        return None

    idx_dbs = sorted(
        (p for p in MOS_FACTS_INDEX_DIR.glob("*_v3.sqlite") if p.is_file() and p.stat().st_size >= 32768),
        key=lambda p: p.stat().st_mtime_ns,
    )
    ve_lo = (date.fromisoformat(d_lo) - timedelta(days=1)).isoformat() + "T00:00:00Z"
    ve_hi = (date.fromisoformat(d_hi) + timedelta(days=2)).isoformat() + "T00:00:00Z"
    seen_d1: set[str] = set()
    seen_sat: set[str] = set()

    for db in idx_dbs:
        con = ro_connect(db)
        try:
            d1_rows = con.execute(
                "SELECT hex(fact_key), station_id, target_date FROM fact_index "
                "WHERE kind=1 AND target_date BETWEEN ? AND ?",
                (d_lo, d_hi),
            ).fetchall()
            sat_rows = con.execute(
                "SELECT hex(fact_key), station_id, valid_end_utc FROM fact_index "
                "WHERE kind=2 AND valid_end_utc BETWEEN ? AND ?",
                (ve_lo, ve_hi),
            ).fetchall()
        finally:
            con.close()

        for fk_raw, st_raw, td_raw in d1_rows:
            fk = str(fk_raw).lower()
            st = str(st_raw or "").upper()
            td = str(td_raw or "")
            if fk in seen_d1 or not st or not td or st not in tz_cache:
                continue
            seen_d1.add(fk)
            fp = _find_fact(fk)
            if fp is None:
                continue
            try:
                doc = json.loads(fp.read_text(encoding="utf-8"))
                facts_obj = doc.get("facts") or {}
                tz = tz_cache[st]
                # 1) Decode all 6 `*_previous_day1` quantities from raw `objects/<source_object_sha256>.blob`
                #    identically to `mos_forecast_reference.read_forecast` (`facts.decoded_values` only holds `swr`).
                sha_raw = str(facts_obj.get("source_object_sha256") or "").strip().lower()
                bp = _find_blob(sha_raw)
                if bp is not None:
                    bdoc = json.loads(bp.read_text(encoding="utf-8"))
                    hr_b = bdoc.get("hourly") or {}
                    units_b = bdoc.get("hourly_units") or {}
                    times_b = hr_b.get("time") or []
                    ts_to_i: dict[float, int] = {}
                    for i_t, t_str in enumerate(times_b):
                        if t_str is not None:
                            ts_to_i[_parse_iso_ts(str(t_str))] = i_t
                    d_td = date.fromisoformat(td)
                    for src_k, out_k in (
                        ("temperature_2m_previous_day1", "temp"),
                        ("shortwave_radiation_previous_day1", "sw"),
                        ("cloud_cover_previous_day1", "cloud_pct"),
                        ("dew_point_2m_previous_day1", "dew_c"),
                        ("relative_humidity_2m_previous_day1", "rh_pct"),
                        ("wind_speed_10m_previous_day1", "wind_mps"),
                    ):
                        arr_b = hr_b.get(src_k)
                        if not isinstance(arr_b, list) or len(arr_b) != len(times_b):
                            continue
                        u_str = str(units_b.get(src_k) or "").strip().lower()
                        wind_div_kmh = (out_k == "wind_mps") and (u_str in {"km/h", "kmh"})
                        for hh_loc in range(24):
                            at_ts = datetime(d_td.year, d_td.month, d_td.day, hh_loc, 0, tzinfo=tz).timestamp()
                            val_f: float | None = None
                            if at_ts in ts_to_i:
                                v_raw = arr_b[ts_to_i[at_ts]]
                                if v_raw is not None:
                                    val_f = float(v_raw)
                            elif (at_ts - 1800.0) in ts_to_i and (at_ts + 1800.0) in ts_to_i:
                                v0 = arr_b[ts_to_i[at_ts - 1800.0]]
                                v1 = arr_b[ts_to_i[at_ts + 1800.0]]
                                if v0 is not None and v1 is not None:
                                    val_f = 0.5 * (float(v0) + float(v1))
                            if val_f is not None and math.isfinite(val_f):
                                if out_k == "cloud_pct" and val_f <= 1.05 and u_str not in {"%"}:
                                    val_f *= 100.0
                                elif wind_div_kmh:
                                    val_f /= 3.6
                                d1_by_sd[(st, td)][hh_loc][out_k] = val_f

                # 2) Overlay `decoded_values` (e.g. `swr` or legacy decoded variables)
                dv = (facts_obj.get("decoded_values") or {}).get(st) or {}
                for vk, out_k in (
                    ("swr", "sw"),
                    ("temperature_2m", "temp"),
                    ("temp_c", "temp"),
                    ("cloud_cover", "cloud_pct"),
                    ("relative_humidity_2m", "rh_pct"),
                    ("dew_point_2m", "dew_c"),
                    ("wind_speed_10m", "wind_mps"),
                ):
                    vd = dv.get(vk)
                    if not isinstance(vd, Mapping):
                        continue
                    ts_list = vd.get("valid_end_utc") or vd.get("valid_at_utc") or []
                    vals = vd.get("values") or []
                    for ts_s, val in zip(ts_list, vals):
                        if val is None:
                            continue
                        dt_loc = _parse_iso_dt(str(ts_s)).astimezone(tz)
                        if dt_loc.date().isoformat() == td:
                            vf = float(val)
                            if out_k == "cloud_pct" and vf <= 1.05:
                                vf *= 100.0
                            elif vk == "wind_speed_10m":
                                vf /= 3.6
                            d1_by_sd[(st, td)][dt_loc.hour][out_k] = vf
            except Exception:
                continue

        for fk_raw, _st_col, ve_utc in sat_rows:
            fk = str(fk_raw).lower()
            if fk in seen_sat or not ve_utc:
                continue
            seen_sat.add(fk)
            fp = _find_fact(fk)
            if fp is None:
                continue
            try:
                doc = json.loads(fp.read_text(encoding="utf-8"))
                dv_all = (doc.get("facts") or {}).get("decoded_values") or {}
                dt_end = _parse_iso_dt(str(ve_utc))
                dt_mid_utc = dt_end - timedelta(minutes=30)
                for st_k, st_val in dv_all.items():
                    st_u = str(st_k).upper()
                    if st_u not in tz_cache or not isinstance(st_val, Mapping):
                        continue
                    v_raw = (
                        st_val.get("swr")
                        if "swr" in st_val
                        else (st_val.get("dsrf") if "dsrf" in st_val else st_val.get("sis"))
                    )
                    tz = tz_cache[st_u]
                    if isinstance(v_raw, Mapping):
                        vals = v_raw.get("values") or []
                        ts_list = v_raw.get("valid_end_utc") or [str(ve_utc)]
                        for ts_s, val in zip(ts_list, vals):
                            if val is None:
                                continue
                            dt_m = _parse_iso_dt(str(ts_s)).astimezone(tz) - timedelta(minutes=30)
                            td_l = dt_m.date().isoformat()
                            if d_lo <= td_l <= d_hi:
                                sat_by_sd[(st_u, td_l)][dt_m.hour] = float(val)
                    elif v_raw is not None:
                        dt_m = dt_mid_utc.astimezone(tz)
                        td_l = dt_m.date().isoformat()
                        if d_lo <= td_l <= d_hi:
                            sat_by_sd[(st_u, td_l)][dt_m.hour] = float(v_raw)
            except Exception:
                continue

    return {k: dict(v) for k, v in d1_by_sd.items()}, dict(sat_by_sd)


def _load_station_archive_metars_ro(
    station: str,
    lo_iso: str,
    hi_iso: str,
    *,
    archive_db: Path = ARCHIVE_DB,
) -> list[dict[str, Any]]:
    """Read raw AWC METAR/SPECI observations from hot `archive.db` and decode with canonical production parser."""
    if not archive_db.is_file():
        return []
    con = ro_connect(archive_db)
    try:
        try:
            rows = con.execute(
                """
                SELECT report_type, valid_at, reported_temperature_c, raw_text
                FROM reported_trajectory_observations
                WHERE station_id = ? AND source_lane = 'awc'
                  AND valid_at >= ? AND valid_at <= ?
                  AND COALESCE(correction_suspected, 0) = 0
                ORDER BY valid_at ASC
                """,
                (station, lo_iso, hi_iso),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = con.execute(
                """
                SELECT report_type, valid_at, reported_temperature_c, raw_text
                FROM reported_trajectory_observations
                WHERE station_id = ? AND source_lane = 'awc'
                  AND valid_at >= ? AND valid_at <= ?
                ORDER BY valid_at ASC
                """,
                (station, lo_iso, hi_iso),
            ).fetchall()
    finally:
        con.close()

    from .metar_precision import remark_temperature_c  # noqa: PLC0415

    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    dedup_rank: dict[tuple[str, str], tuple[int, int]] = {}
    for rtype, valid_at, temp_col, raw_text in rows:
        raw_s = str(raw_text or "").strip()
        if not raw_s and temp_col is None:
            continue
        v_str = str(valid_at)
        try:
            v_dt = _parse_iso_dt(v_str)
            v_ts = float(v_dt.timestamp())
        except Exception:
            continue
        phys: dict[str, Any] = {}
        if raw_s:
            try:
                phys = dict(decode_metar_physics(raw_s))
            except ContractError:
                phys = {}
        if phys.get("report_is_nil"):
            continue
        cat16 = decode_full_metar_16cat(raw_s) if raw_s else {}
        vals = dict(phys.get("values") or {})
        eff_type = str(rtype or "METAR").strip().upper()
        if raw_s.upper().startswith("SPECI") or eff_type == "SPECI":
            eff_type = "SPECI"
        else:
            eff_type = "METAR"
        key = (v_str, eff_type)
        has_subdeg = 1 if (raw_s and remark_temperature_c(raw_s) is not None) else 0
        cand_rank = (has_subdeg, len(raw_s))
        prev_rank = dedup_rank.get(key)
        if prev_rank is not None and cand_rank <= prev_rank:
            continue
        t_c: float | None = None
        if isinstance(cat16, Mapping) and cat16.get("valid") and cat16.get("temp_c") is not None:
            t_c = float(cat16["temp_c"])
        elif vals.get("temp_c") is not None:
            t_c = float(vals["temp_c"])
        elif temp_col is not None and math.isfinite(float(temp_col)):
            t_c = float(temp_col)
            vals["temp_c"] = t_c
        if t_c is None or not math.isfinite(float(t_c)):
            continue
        vals["temp_c"] = float(t_c)
        dedup_rank[key] = cand_rank
        rec = {
            "observation_id": f"{station}:{v_dt.strftime('%Y-%m-%dT%H:%M:%SZ')}",
            "station_id": station,
            "report_type": eff_type,
            "eff_type": eff_type,
            "valid_at": v_dt,
            "valid_at_utc": v_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "valid_dt": v_dt,
            "valid_ts": v_ts,
            "values": vals,
            "full_metar_16cat": cat16,
            "weather_tokens": list(phys.get("weather_tokens") or ()),
            "raw_sha256": phys.get("raw_sha256") or hashlib.sha256(raw_s.encode("utf-8")).hexdigest(),
            "temp_c": float(t_c),
            "reported_temperature_c": float(t_c),
            "raw_text": raw_s,
            "slp_hpa": cat16.get("slp_hpa") if isinstance(cat16, Mapping) else None,
            "qnh_hpa": cat16.get("qnh_hpa") if isinstance(cat16, Mapping) else None,
        }
        dedup[key] = rec
    out = list(dedup.values())
    out.sort(key=lambda r: float(r["valid_ts"]))
    return out


def _load_native_runs_by_day_ro(
    station: str,
    d_lo: str,
    d_hi: str,
    *,
    sys_ids: tuple[str, ...],
    regional_db: Path = REGIONAL_DB,
) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if not regional_db.is_file():
        return out
    con = ro_connect(regional_db)
    marks = ",".join("?" * len(sys_ids))
    try:
        for d_str, sid, rinit, know, hjson, csha, ev in con.execute(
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
                know_ts = _parse_iso_ts(str(know))
            except Exception:
                continue
            out[str(d_str)].append(
                {
                    "station_id": station,
                    "target_local_date": str(d_str),
                    "ensemble_system_id": str(sid),
                    "run_init_utc": str(rinit),
                    "knowable_at_utc": str(know),
                    "hourly_c_json": str(hjson),
                    "content_sha256": str(csha),
                    "_knowable_ts": know_ts,
                }
            )
    finally:
        con.close()
    return out


def sync_incremental_closed_day_rows(
    *,
    shape_aggregation_mode: str = SHAPE_AGGREGATION_DELTA_STITCH_V4_P5,
    feature_profile: str = seb_p1.V36_FEATURE_PROFILE,
    cache_path: Path = INCREMENTAL_ROWS_CACHE_PKL,
    ssot_db: Path = SSOT_DB,
    force_rebuild: bool = False,
) -> dict[str, Any]:
    """Incrementally materialize & cache strict-as-of hourly rows for all closed days `> 2026-12-15`."""
    t0 = time.time()
    p0_fp = compute_p0_corpus_fingerprint()
    p0_arch_fp = compute_p0_arch_fingerprint()
    closed_days, truth_by_sd, tz_map = discover_closed_formal_truths(
        after_day="2026-12-15",
        ssot_db=ssot_db,
    )
    cutoff_keep = (datetime.now(timezone.utc).date() - timedelta(days=RETENTION_DAYS)).isoformat()

    existing_rows_by_day: dict[str, list[dict[str, Any]]] = {}
    cached_fp_matched = False
    if not force_rebuild and cache_path.is_file():
        try:
            doc = pickle.loads(cache_path.read_bytes())
            arch_ok = doc.get("p0_corpus_fingerprint") == p0_fp or (
                doc.get("p0_arch_fingerprint") in (None, p0_arch_fp)
            )
            if (
                doc.get("schema") == "incremental_closed_days_seb_rows_v1"
                and arch_ok
                and doc.get("shape_aggregation_mode") == shape_aggregation_mode
                and doc.get("feature_profile") == feature_profile
                and isinstance(doc.get("rows_by_day"), dict)
            ):
                stats_prev = doc.get("stats") if isinstance(doc.get("stats"), Mapping) else {}
                sample_ok = bool(stats_prev.get("d1_raw_blob_v2") == 1)
                for _rl in doc["rows_by_day"].values():
                    if isinstance(_rl, list) and _rl:
                        sample_ok = sample_ok and ("dtr_fc_c" in (_rl[0].get("state") or {}))
                        break
                if sample_ok:
                    cached_fp_matched = bool(doc.get("p0_corpus_fingerprint") == p0_fp)
                    for d_k, r_list in doc["rows_by_day"].items():
                        if str(d_k) >= cutoff_keep and isinstance(r_list, list) and r_list:
                            existing_rows_by_day[str(d_k)] = r_list
        except Exception:
            existing_rows_by_day = {}

    missing_days = [d for d in closed_days if d not in existing_rows_by_day]
    if not missing_days:
        if not cached_fp_matched and existing_rows_by_day:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_p0 = cache_path.with_suffix(".pkl.tmp")
            tmp_p0.write_bytes(
                pickle.dumps(
                    {
                        "schema": "incremental_closed_days_seb_rows_v1",
                        "built_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "p0_corpus_fingerprint": p0_fp,
                        "p0_arch_fingerprint": p0_arch_fp,
                        "shape_aggregation_mode": shape_aggregation_mode,
                        "feature_profile": feature_profile,
                        "days": sorted(existing_rows_by_day.keys()),
                        "rows_by_day": existing_rows_by_day,
                        "stats": {"d1_raw_blob_v2": 1},
                    },
                    protocol=pickle.HIGHEST_PROTOCOL,
                )
            )
            tmp_p0.replace(cache_path)
        all_rows = [r for d in sorted(existing_rows_by_day) for r in existing_rows_by_day[d]]
        return {
            "ok": True,
            "skipped": True,
            "closed_days": sorted(existing_rows_by_day.keys()),
            "new_days_built": [],
            "rows": all_rows,
            "p0_corpus_fingerprint": p0_fp,
            "elapsed_s": round(time.time() - t0, 3),
        }

    if shape_aggregation_mode == SHAPE_AGGREGATION_DELTA_STITCH_V4_P5:
        shape_sys_ids = SHAPE_SYSTEM_IDS_V4_P5
    elif shape_aggregation_mode == SHAPE_AGGREGATION_DELTA_STITCH_V3:
        shape_sys_ids = SHAPE_SYSTEM_IDS_V3
    else:
        shape_sys_ids = SHAPE_SYSTEM_IDS_V2
    skill_path = default_skill_path_for_mode(shape_aggregation_mode)
    static_skill = load_shape_skill_mae(skill_path)
    meta_all = seb_p1._load_station_meta()

    min_new = min(missing_days)
    max_new = max(missing_days)
    prev_min = (date.fromisoformat(min_new) - timedelta(days=1)).isoformat()
    needed_p0_days = sorted(
        set(missing_days) | {(date.fromisoformat(d) - timedelta(days=1)).isoformat() for d in missing_days}
    )

    p0_tl = _build_incremental_p0_timelines(needed_p0_days, tz_map, ssot_db=ssot_db)
    gfs_ua, gfs_prof_map = _load_strict_d1_upper_air(tz_map, prev_min, max_new)
    d1_map, sat_map = _load_hot_d1_and_sat(meta_all, tz_map, prev_min, max_new)

    lo_metar_iso = (date.fromisoformat(prev_min) - timedelta(days=1)).isoformat() + "T00:00:00Z"
    hi_metar_iso = (date.fromisoformat(max_new) + timedelta(days=2)).isoformat() + "T06:00:00Z"

    new_rows_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    stats = Counter()

    for station in sorted(tz_map.keys()):
        st_days = [d for d in missing_days if (station, d) in truth_by_sd]
        if not st_days:
            continue
        zone = tz_map[station]
        is_int = station not in F_UNIT_STATIONS
        sat_lag_m = SAT_LAG_MINUTES_IODC if station in IODC_STATIONS else SAT_LAG_MINUTES_DEFAULT

        metar_all = _load_station_archive_metars_ro(station, lo_metar_iso, hi_metar_iso)
        if not metar_all:
            stats["skip_no_station_metar"] += len(st_days)
            continue
        native_by_day = _load_native_runs_by_day_ro(station, prev_min, max_new, sys_ids=shape_sys_ids)

        all_st_days = sorted(
            set(st_days) | {(date.fromisoformat(d) - timedelta(days=1)).isoformat() for d in st_days}
        )
        settling_by_day: dict[str, list[dict[str, Any]]] = {}
        yday_summary: dict[str, tuple[float | None, dict[int, float]]] = {}
        axes_by_day: dict[str, list[datetime]] = {}
        for d in all_st_days:
            try:
                axis_d = list(hourly_axis(d, zone))
            except Exception:
                tz_obj = ZoneInfo(zone)
                d_o = date.fromisoformat(d)
                t0_u = datetime(d_o.year, d_o.month, d_o.day, 0, 0, tzinfo=tz_obj).astimezone(timezone.utc)
                axis_d = [(t0_u + timedelta(hours=hh)).astimezone(tz_obj) for hh in range(24)]
            axes_by_day[d] = axis_d
            d0_ts = axis_d[0].timestamp()
            d1_ts = (axis_d[-1] + timedelta(hours=1)).timestamp()
            day_reps = [
                r for r in metar_all if d0_ts <= r["valid_ts"] < d1_ts and report_settles(station, d, r["eff_type"])
            ]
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

        for d in st_days:
            yt = float(truth_by_sd[(station, d)])
            day_reps = settling_by_day.get(d, [])
            if len(day_reps) < 3:
                stats["skip_few_metars"] += 1
                continue
            ua_day = gfs_ua.get((station, d))
            if ua_day is None:
                stats["skip_no_gfs_ua"] += 1
                continue
            axis = axes_by_day[d]
            prev_d = (date.fromisoformat(d) - timedelta(days=1)).isoformat()
            prev_axis = axes_by_day[prev_d]
            prev_08_ts = prev_axis[8].astimezone(timezone.utc).timestamp()
            yday_p0 = _lookup_p0_asof(p0_tl, station, prev_d, prev_08_ts)
            yday_tmax, yday_hourly = yday_summary.get(prev_d, (None, {}))
            if yday_tmax is not None and yday_p0 is not None:
                raw_yd = max(-6.0, min(6.0, float(yday_tmax) - float(yday_p0["p0_mu"])))
                prod_yday_err, _ = seb_p1.filter_yday_err_for_peak_lock(raw_yd, yday_hourly)
            else:
                prod_yday_err = 0.0

            fc_map = d1_map.get((station, d), {})
            fc_rows: list[dict[str, float | None]] = []
            om_raw: list[float] = []
            for hh in range(24):
                f_h = fc_map.get(hh, {})
                fc_rows.append(
                    {
                        "dew_c": f_h.get("dew_c"),
                        "rh_pct": f_h.get("rh_pct"),
                        "wind_mps": f_h.get("wind_mps"),
                        "sw": f_h.get("sw"),
                        "cloud_pct": f_h.get("cloud_pct"),
                    }
                )
                tv_h = f_h.get("temp")
                om_raw.append(float("nan") if tv_h is None else float(tv_h))
            om_arr = np.asarray(om_raw, dtype=float)
            good_om = np.flatnonzero(np.isfinite(om_arr))
            if len(good_om) >= 12:
                om_24 = np.interp(np.arange(24, dtype=float), good_om.astype(float), om_arr[good_om])
                om_shape: np.ndarray | None = om_24 - float(np.max(om_24))
            else:
                om_shape = None

            sw_day = {int(k): float(v) for k, v in sat_map.get((station, d), {}).items() if v is not None}
            sd_runs = native_by_day.get(d, [])
            yday_ua_day = gfs_ua.get((station, prev_d))
            gfs_prof = gfs_prof_map.get((station, d))

            for H in DAYTIME_HOURS:
                minute_cut = 25
                cutoff_dt = axis[H] + timedelta(minutes=minute_cut)
                cutoff_ts = cutoff_dt.astimezone(timezone.utc).timestamp()
                obs_ceil_ts = cutoff_ts - 60.0
                p0_item = _lookup_p0_asof(p0_tl, station, d, cutoff_ts)
                if p0_item is None:
                    stats["skip_no_p0"] += 1
                    continue
                reps_h = [r for r in day_reps if r["valid_ts"] <= obs_ceil_ts]
                if not reps_h:
                    continue
                matched = match_hours(reps_h, axis, H)
                if H not in matched:
                    continue
                traj_h = summarize_settling_temperature_trajectory(reps_h, ref_time=None)
                rm = traj_h.get("running_max_c")
                if rm is None or not math.isfinite(float(rm)):
                    continue
                rm_f = float(rm)
                cool = float(traj_h["cooling_from_peak_c"])
                hrs_pk = float(traj_h["hours_since_peak"])
                cool_unc = traj_h["cooling_uncertainty_c"]
                latest = traj_h["latest_report"]
                lat_lh = float(seb_p1.resolve_obs_local_hour(H, axis[H], latest, continuous_obs_clock=True))

                sat_locked = 0 if (float(minute_cut) >= sat_lag_m) else 1
                max_sw_h = min(H - 1, 17) if sat_locked == 1 else min(H, 17)
                sw_clip = {hh: vv for hh, vv in sw_day.items() if 6 <= hh <= max_sw_h}
                sat_min_end = max(6, min(H, 17) - 1)
                has_full_sat = bool(H > 6 and sw_clip and all(hh in sw_clip for hh in range(6, sat_min_end + 1)))

                cand_runs = [r for r in sd_runs if float(r["_knowable_ts"]) <= cutoff_ts]
                sh27: np.ndarray | None = None
                sp27 = 0.5
                has_nat = False
                if cand_runs:
                    as_of_iso = cutoff_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    try:
                        doc_sh = build_native_shape_from_runs(
                            cand_runs,
                            station_id=station,
                            event_date=d,
                            settlement_timezone=zone,
                            as_of_utc=as_of_iso,
                            computed_at_utc=as_of_iso,
                            aggregation_mode=shape_aggregation_mode,
                            skill_mae=static_skill,
                            require_24h_axis=False,
                        )
                        sh27 = np.asarray(doc_sh["shape_c_24"], dtype=float)
                        sp27 = float(doc_sh["shape_spread_c_24"][int(H)])
                        has_nat = True
                    except ContractError:
                        sh27 = None
                if sh27 is None and om_shape is not None:
                    sh27 = om_shape.copy()
                if sh27 is None:
                    stats["skip_no_shape"] += 1
                    continue

                if shape_aggregation_mode == SHAPE_AGGREGATION_DELTA_STITCH_V4_P5:
                    p0_mu = float(
                        p0_discrete_mean_c(
                            {
                                "ordered_buckets": p0_item["ordered"],
                                "bucket_intervals_c": dict(zip(p0_item["ordered"], p0_item["ivs"])),
                                "probabilities": dict(
                                    zip(p0_item["ordered"], [float(x) for x in p0_item["p0_u"]])
                                ),
                            }
                        )
                    )
                else:
                    p0_mu = float(p0_item["p0_mu"])
                c24 = p0_mu + sh27

                st_v = seb_p1.build_live_seb_state(
                    station_id=station,
                    event_date=d,
                    tz_name=zone,
                    hour=H,
                    c_nat_24h=c24.tolist(),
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
                if st_v is None:
                    continue

                ordered = list(p0_item["ordered"])
                ivs = list(p0_item["ivs"])
                ub_map = {b: hi for b, (_, hi) in zip(ordered, ivs)}
                peak_is_sub = bool(traj_h.get("peak_is_subdegree"))
                peak_res_c = REMARK_RESOLUTION_C if peak_is_sub else WHOLE_DEGREE_RESOLUTION_C
                hb_f = float(quantization_safe_hard_bound_c(rm_f, ub_map, resolution_c=peak_res_c))
                ex_names = set(hard_bound_excluded_buckets(ordered, ub_map, hb_f))
                ex_idx = [bi for bi, b in enumerate(ordered) if b in ex_names]

                # Hydrate canonical v37.1 (`lo_6h`, `upwind_kt_40km_gsol`) & v37.2 (`dt_1h_c`, `fast4_nwp_phi`)
                kt_primary_db = KT_RING_LIVE_DB if KT_RING_LIVE_DB.is_file() else (
                    KT_RING_BACKFILL_DB if KT_RING_BACKFILL_DB.is_file() else None
                )
                kt_store.hydrate_v37_1_live_state_ro_safe(
                    st_v,
                    station_id=station,
                    obs_utc=obs_ceil_ts,
                    kt_ring_db_path=kt_primary_db,
                    archive_db_path=ARCHIVE_DB,
                )
                if (
                    abs(float(st_v.get("upwind_kt_40km_gsol") or 0.0)) <= 1e-12
                    and KT_RING_BACKFILL_DB.is_file()
                    and kt_primary_db != KT_RING_BACKFILL_DB
                ):
                    tau24_fb = st_v.get("tau_24h", st_v.get("tau"))
                    rem24_fb = (
                        1.0 - max(0.0, min(1.0, float(tau24_fb)))
                        if (tau24_fb is not None and math.isfinite(float(tau24_fb)))
                        else None
                    )
                    upw_fb = kt_store.resolve_live_upwind_kt_40km_gsol_safe(
                        station_id=station,
                        obs_utc=obs_ceil_ts,
                        wind_dir_deg=st_v.get("wdir_obs_deg"),
                        wind_spd_ms=st_v.get("wspd_obs_ms"),
                        rem_24=rem24_fb,
                        solar_elev_deg=st_v.get("solar_elev_deg"),
                        db_path=KT_RING_BACKFILL_DB,
                    )
                    if abs(float(upw_fb)) > 1e-12:
                        st_v["upwind_kt_40km_gsol"] = round(float(upw_fb), 6)
                f4_live.hydrate_v37_2_live_state_ro_safe(
                    st_v,
                    station_id=station,
                    target_local_date=d,
                    obs_utc=obs_ceil_ts,
                    timezone_name=zone,
                    rmax_c=hb_f,
                    reports=reps_h,
                    regional_db_path=REGIONAL_DB,
                    archive_db_path=ARCHIVE_DB,
                    enforce_live_lag_floor=True,
                )

                wi = -1
                for bi, (lo_b, hi_b) in enumerate(ivs):
                    ok_lo = (lo_b is None) or (yt >= lo_b - 1e-9)
                    ok_hi = (hi_b is None) or (yt < hi_b - 1e-9)
                    if ok_lo and ok_hi:
                        wi = bi
                        break
                if wi < 0:
                    wi = len(ordered) - 1 if (ivs[-1][0] is not None and yt >= ivs[-1][0]) else 0

                if float(p0_item["decision_ts"]) > float(cutoff_ts) + 1e-6:
                    raise RuntimeError(f"P0_FUTURE_LEAK:{station}:{d}:H{H}")

                new_rows_by_day[d].append(
                    {
                        "st": station,
                        "day": d,
                        "H": int(H),
                        "cutoff_min": minute_cut,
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
                        "state": st_v,
                    }
                )
                stats["built_rows"] += 1

    kt_store.close_cached_ro_connections()
    f4_live.close_cached_connections()

    merged_by_day = dict(existing_rows_by_day)
    for d, r_list in new_rows_by_day.items():
        if r_list:
            merged_by_day[d] = r_list
    merged_by_day = {d: merged_by_day[d] for d in sorted(merged_by_day) if d >= cutoff_keep}

    stats["d1_raw_blob_v2"] = 1
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = cache_path.with_suffix(".pkl.tmp")
    payload = {
        "schema": "incremental_closed_days_seb_rows_v1",
        "built_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "p0_corpus_fingerprint": p0_fp,
        "p0_arch_fingerprint": p0_arch_fp,
        "shape_aggregation_mode": shape_aggregation_mode,
        "feature_profile": feature_profile,
        "days": sorted(merged_by_day.keys()),
        "rows_by_day": merged_by_day,
        "stats": dict(stats),
    }
    tmp_p.write_bytes(pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL))
    tmp_p.replace(cache_path)
    gc.collect()

    all_rows = [r for d in sorted(merged_by_day) for r in merged_by_day[d]]
    return {
        "ok": True,
        "skipped": False,
        "closed_days": sorted(merged_by_day.keys()),
        "new_days_built": sorted(new_rows_by_day.keys()),
        "n_new_rows": sum(len(v) for v in new_rows_by_day.values()),
        "rows": all_rows,
        "p0_corpus_fingerprint": p0_fp,
        "stats": dict(stats),
        "elapsed_s": round(time.time() - t0, 2),
    }
