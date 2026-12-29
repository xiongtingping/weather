#!/usr/bin/env python3
"""Charter 281 (p0_ngr_v3): fit P0's Student-t distributional regression on settled station-days.

One record per station-day x band (>36 h, 12-36 h, <12 h): the band's first P0
decision, its inputs (the seated systems' calibrated vectors and families, the
radiation score, the pure native deterministic day maxima knowable then, the
hours to settlement), the vector the older layers serve without the regression
(the fallback) and the truth. Writes one JSON artifact the P0 compile reads:

    bias          each native deterministic product's 25d-decay fleet median bias
    station_bias  per-product empirical-Bayes shrunk station bias [b_s, k]
    theta         the Student-t NGR parameters (``p0_ngr.THETA_NAMES``), fitted
                  on the mean bucket LogScore + weak L2 reg with analytic grad
    walk_forward  each event day from SCORE_FROM scored under the bias and theta
                  fitted on the days before it, against the fallback; charter 240's
                  verdict -- serving's precondition

SSOT ``mode=ro``; writes no database.

    python3 scripts/fit_p0_ngr.py [--days 60] [--stations ZUUU,EGLC] [--dry-run]
"""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import defaultdict
import gc
import json
import math
import os
import sqlite3
import statistics
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

import numpy as np
from scipy.optimize import minimize
from scipy.special import ndtr, ndtri

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import native_ensemble_oos as OOS  # noqa: E402
from bayes_basket_target import p0_ngr as NGR  # noqa: E402
from bayes_basket_target import p5_clean_curve_v15 as P5_CURVE  # noqa: E402
from bayes_basket_target.delta_v2_settlement_label import _winning_bucket  # noqa: E402
from bayes_basket_target.listing_forecast_f_mos import load_station_dedicated_params  # noqa: E402
from bayes_basket_target.regional_point_lane import runs_for  # noqa: E402
from bayes_basket_target.settlement_time import hours_to_settlement  # noqa: E402
from bayes_basket_target.station_archetypes import F_UNIT_STATIONS, archetype_of  # noqa: E402

INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)

DB = ROOT / "data" / "bayes_basket_target_ssot.db"
WINDOW_DAYS = 60
MIN_TRAIN_DAYS = 8
BOOTSTRAP_DRAWS = 2000
BOOTSTRAP_SEED = 281
#: ``+stage`` keeps the planner on the as-of index on the history view, where
#: no INDEXED BY can be given (charter 284 补记三: 1.6 s a seek otherwise).
ENVELOPES_SQL_TEMPLATE = (
    "SELECT decision_at_utc, settlement_timezone, probabilities_json, bucket_ordinals_json,"
    " json_extract(lineage_json,'$.bucket_intervals_c_json'),"
    " json_extract(lineage_json,'$.native_system_probabilities_json'),"
    " json_extract(lineage_json,'$.system_family_ids_json'),"
    " json_extract(lineage_json,'$.synoptic_cooling_json'),"
    " json_extract(lineage_json,'$.system_weights_json'),"
    " json_extract(lineage_json,'$.run_cycle_by_system_json'),"
    " json_extract(lineage_json,'$.p0_ngr_json')"
    " FROM basket_probability_envelope{hint}"
    " WHERE station_id=? AND event_date=? AND state='COMMITTED' AND +stage='P0'"
    " ORDER BY decision_at_utc"
)
ENVELOPES_SQL = ENVELOPES_SQL_TEMPLATE.format(hint=" INDEXED BY basket_probability_envelope_asof_idx")
TRUTH_SQL = (
    "SELECT event_date, truth_revision_no, settled_tmax_c FROM basket_station_day_settlement_label"
    " WHERE station_id=? AND event_date>=? AND event_date<=? ORDER BY event_date, truth_revision_no"
)


def _json(text, default):
    try:
        value = json.loads(text) if text else default
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _band(hours: float) -> str | None:
    if hours > 36.0:
        return "far"
    if hours >= 12.0:
        return "near"
    if hours > 0.0:
        return "lt12"
    return None


RECORDS_CACHE_PATH = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_records_cache_v1.json"
RECORDS_CACHE_RETENTION_DAYS = 120


def _hot_populated_days(conn: sqlite3.Connection, *, start: str, end: str) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute(
            "SELECT event_date FROM basket_probability_envelope"
            " WHERE +stage='P0' AND state='COMMITTED' AND event_date>=? AND event_date<=?"
            " GROUP BY event_date HAVING COUNT(*) >= 150",
            (start, end),
        )
    }


def _resolve_cold_envelope_path(*, db: Path, missing_cold_days: set[str]) -> Path | None:
    """Return the standalone cold ``basket_probability_envelope`` DB path only when uncached offloaded days exist.

    Decoupled from hot SSOT connection (no ``ATTACH`` onto ``conn``): reading cold USB HDD envelopes on a
    separate read-only connection holds zero snapshot on ``bayes_basket_target_ssot.db-wal`` and never
    aborts when hot WAL crosses ``WAL_YIELD_BYTES``.
    """
    from scripts.ssot_cold_offload import (  # noqa: PLC0415
        MANIFEST,
        PRODUCTION_SSOT,
        OffloadedVolumeMissing,
        _moved_tables,
        assert_present,
        cold_path,
        cold_tier_root,
    )

    if not missing_cold_days:
        return None
    try:
        if db.resolve() != PRODUCTION_SSOT.resolve():
            return None
    except OSError:
        return None
    moved = _moved_tables(MANIFEST)
    table = "basket_probability_envelope"
    base = cold_tier_root()
    if base is None:
        if table in moved:
            raise OffloadedVolumeMissing(
                f"{table} has cold rows but the cold tier is switched off (PM_COLD_TIER_ROOT='')"
            )
        return None
    if table in moved:
        assert_present(base, what="cold tier")
    cpath = cold_path(base, table)
    if not cpath.is_file():
        if table in moved:
            raise FileNotFoundError(f"{table} has cold rows but no cold file at {cpath}")
        return None
    return cpath


def _load_records_cache(path: Path | None, *, min_keep_day: str) -> dict[str, dict[str, Any]]:
    if path is None or not path.exists():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(doc, dict) or doc.get("schema") != "p0_ngr_records_cache_v1":
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, val in (doc.get("station_days") or {}).items():
        if not isinstance(key, str) or "|" not in key or not isinstance(val, dict):
            continue
        st, day = key.split("|", 1)
        if day >= min_keep_day and isinstance(val.get("records"), list) and val.get("y_c") is not None:
            cleaned_records = []
            for rec in val["records"]:
                if isinstance(rec, dict) and isinstance(rec.get("det"), dict):
                    retired_prods = [p for p in rec["det"] if NGR._product_retired_for_station(str(p), st)]
                    if retired_prods:
                        rec = dict(rec)
                        rec["det"] = {p: v for p, v in rec["det"].items() if p not in retired_prods}
                        if isinstance(rec.get("det_ages"), dict):
                            rec["det_ages"] = {p: v for p, v in rec["det_ages"].items() if p not in retired_prods}
                cleaned_records.append(rec)
            out[key] = {**val, "records": cleaned_records}
    return out


def _pick_band_rows(conn: sqlite3.Connection, sql: str, station: str, day: str) -> dict[str, tuple]:
    picked: dict[str, tuple] = {}
    for row in conn.execute(sql, (station, day)):
        try:
            hours = float(hours_to_settlement(day, as_of_utc=row[0], settlement_timezone=row[1]))
        except Exception:  # noqa: BLE001
            continue
        band = _band(hours)
        if band is not None and band not in picked:
            picked[band] = (hours, row)
        if len(picked) == 3:
            break
    return picked


def _collect_hot_truth_and_picks(
    conn: sqlite3.Connection,
    *,
    start: str,
    end: str,
    stations: list[str] | None,
    cached_sds: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[list[str], dict[str, dict[str, float]], dict[tuple[str, str], dict[str, tuple]], set[tuple[str, str]]]:
    from scripts.ssot_cold_offload import index_hint  # noqa: PLC0415

    envelopes_sql = ENVELOPES_SQL_TEMPLATE.format(
        hint=index_hint(conn, "basket_probability_envelope", "basket_probability_envelope_asof_idx")
    )
    roster = stations or [r[0] for r in conn.execute("SELECT station_id FROM calibration_station_registry ORDER BY station_id")]
    truth_by_st: dict[str, dict[str, float]] = {}
    hot_picks: dict[tuple[str, str], dict[str, tuple]] = {}
    missing_sds: set[tuple[str, str]] = set()
    for station in roster:
        truth: dict[str, float] = {}
        for day, _rev, tmax in conn.execute(TRUTH_SQL, (station, start, end)):
            if tmax is not None:
                truth[str(day)] = float(tmax)
        if not truth:
            continue
        truth_by_st[station] = truth
        for day in sorted(truth):
            hit = (cached_sds or {}).get(f"{station}|{day}")
            if hit is not None and abs(float(hit["y_c"]) - truth[day]) < 1e-4:
                continue
            missing_sds.add((station, day))
            p = _pick_band_rows(conn, envelopes_sql, station, day)
            if p:
                hot_picks[(station, day)] = p
    return roster, truth_by_st, hot_picks, missing_sds


def _merge_cold_picks(
    cold_conn: sqlite3.Connection,
    missing_cold_sds_by_day: Mapping[str, set[str]],
    picks_by_sd: dict[tuple[str, str], dict[str, tuple]],
) -> None:
    """Two-stage rowid-first 1-pass-per-day cold envelope scan for uncached offloaded days only."""
    header_sql = (
        "SELECT rowid, station_id, decision_at_utc, settlement_timezone"
        " FROM basket_probability_envelope"
        " WHERE event_date=? AND state='COMMITTED' AND stage='P0'"
    )
    for day in sorted(missing_cold_sds_by_day):
        wanted_sts = missing_cold_sds_by_day[day]
        if not wanted_sts:
            continue
        best_by_st_band: dict[tuple[str, str], tuple[str, float, int]] = {}
        for rowid, st_raw, dec, tz in cold_conn.execute(header_sql, (day,)):
            st = str(st_raw)
            if st not in wanted_sts:
                continue
            try:
                hours = float(hours_to_settlement(day, as_of_utc=dec, settlement_timezone=tz))
            except Exception:  # noqa: BLE001
                continue
            band = _band(hours)
            if band is None:
                continue
            prev = best_by_st_band.get((st, band))
            if prev is None or str(dec) < prev[0]:
                best_by_st_band[(st, band)] = (str(dec), hours, int(rowid))
        if not best_by_st_band:
            continue
        rids = sorted({info[2] for info in best_by_st_band.values()})
        rid_to_key = {info[2]: (sb_key, info[1]) for sb_key, info in best_by_st_band.items()}
        marks = ",".join("?" for _ in rids)
        payload_sql = (
            "SELECT rowid, decision_at_utc, settlement_timezone, probabilities_json, bucket_ordinals_json,"
            " json_extract(lineage_json,'$.bucket_intervals_c_json'),"
            " json_extract(lineage_json,'$.native_system_probabilities_json'),"
            " json_extract(lineage_json,'$.system_family_ids_json'),"
            " json_extract(lineage_json,'$.synoptic_cooling_json'),"
            " json_extract(lineage_json,'$.system_weights_json'),"
            " json_extract(lineage_json,'$.run_cycle_by_system_json'),"
            " json_extract(lineage_json,'$.p0_ngr_json')"
            f" FROM basket_probability_envelope WHERE rowid IN ({marks}) ORDER BY rowid"
        )
        for prow in cold_conn.execute(payload_sql, tuple(rids)):
            (st, band), c_hours = rid_to_key[int(prow[0])]
            c_row = prow[1:]
            cur = picks_by_sd.setdefault((st, day), {})
            existing = cur.get(band)
            if existing is None or str(c_row[0]) < str(existing[1][0]):
                cur[band] = (c_hours, c_row)


def _materialize_records_from_picks(
    reg_conn: sqlite3.Connection,
    *,
    roster: list[str],
    truth_by_st: Mapping[str, Mapping[str, float]],
    picks_by_sd: Mapping[tuple[str, str], Mapping[str, tuple]],
) -> tuple[list[dict], dict]:
    records: list[dict] = []
    counts = {"stations": len(truth_by_st), "station_days": 0, "picked": 0, "no_systems": 0, "no_winner": 0}
    for station in roster:
        truth = truth_by_st.get(station)
        if not truth:
            continue
        for day in sorted(truth):
            picked = picks_by_sd.get((station, day))
            if not picked:
                continue
            counts["station_days"] += 1
            rows = runs_for(reg_conn, station_id=station, event_date=day, as_of_utc="9999-12-31T23:59:59Z")
            for band, (hours, prow_tup) in picked.items():
                ngrj = None
                if len(prow_tup) >= 11:
                    dec, tz, pj, oj, ivj, sysj, famj, radj, swj, cycj, ngrj = prow_tup[:11]
                elif len(prow_tup) >= 10:
                    dec, tz, pj, oj, ivj, sysj, famj, radj, swj, cycj = prow_tup[:10]
                else:
                    dec, tz, pj, oj, ivj, sysj, famj, radj, swj = prow_tup[:9]
                    cycj = None
                counts["picked"] += 1
                ordinals, intervals = _json(oj, {}), _json(ivj, {})
                ordered = sorted(ordinals, key=lambda k: ordinals[k])
                served = {k: float(v) for k, v in _json(pj, {}).items()}
                geom = NGR.geometry(ordered, intervals)
                fam_map = _json(famj, {})
                sys_probs = _json(sysj, {})
                sys_weights = _json(swj, {})
                cyc_map = _json(cycj, {})
                ngr_doc = _json(ngrj, {})
                s3b_cap_live = ngr_doc.get("half_bucket_llshift_soft_cap_c")
                s3b_soft_cap_applied = (
                    round(float(s3b_cap_live), 4)
                    if isinstance(s3b_cap_live, (int, float)) and not isinstance(s3b_cap_live, bool) and float(s3b_cap_live) > 0.0
                    else 0.0
                )
                ic_cyc = str(cyc_map.get("DWD_ICON_GLOBAL_EPS") or "").strip().upper()
                icon_is_6h = 1 if ic_cyc in ("06Z", "18Z") else (0 if ic_cyc in ("00Z", "12Z") else -1)
                moments = NGR.family_moments(sys_probs, fam_map, ordered, geom)
                if not moments:
                    counts["no_systems"] += 1
                    continue
                winner = _winning_bucket(official_tmax_c=truth[day], bucket_intervals=intervals)
                if winner is None or winner not in served:
                    counts["no_winner"] += 1
                    continue
                pure_pool = NGR.pure_ensemble_pool_vector(ordered, sys_probs, sys_weights)
                z = _json(radj, {}).get("standardised")
                det = NGR.read_deterministic(reg_conn, station_id=station, event_date=day, as_of_utc=dec,
                                             settlement_timezone=tz, rows=rows)
                det_systems = det.get("systems") or {}
                det_ages = {
                    k: float(v["age_hours"])
                    for k, v in det_systems.items()
                    if isinstance((v or {}).get("age_hours"), (int, float))
                }
                rec_out = {
                    "station": station, "day": day, "band": band, "decision_at_utc": dec, "hours": hours,
                    "ordered": ordered, "geom": geom, "moments": moments, "winner": ordered.index(winner),
                    "pure_pool": [pure_pool[k] for k in ordered], "y_c": truth[day],
                    "rad": float(z) if isinstance(z, (int, float)) else 0.0,
                    "peak_local_hour": det.get("peak_local_hour"),
                    "det": {k: float(v["day_max_c"]) for k, v in det_systems.items()},
                    "det_ages": det_ages,
                    "system_weights": sys_weights, "family_by_system": fam_map,
                    "icon_eps_is_6h_cycle": icon_is_6h,
                    "s3b_soft_cap_applied_c": s3b_soft_cap_applied,
                }
                wn3_sig = (det_systems.get(NGR.WN3_PRODUCT) or {}).get("sigma_c")
                if isinstance(wn3_sig, (int, float)):
                    rec_out["wn3_sigma"] = float(wn3_sig)
                records.append(rec_out)
    return records, counts


def _load_forward_physics_and_lats(
    conn: sqlite3.Connection,
    *,
    start: str,
    end: str,
) -> tuple[
    dict[tuple[str, str], list[tuple[str, float]]],
    dict[tuple[str, str], list[tuple[str, float]]],
    dict[str, float],
]:
    """Load strict-as-of forward ``cloudcover_mean``, ``windspeed_10m_max``, and station latitudes in Phase 1 (<0.2s)."""

    cloud_by_sd: dict[tuple[str, str], list[tuple[str, float]]] = defaultdict(list)
    wind_by_sd: dict[tuple[str, str], list[tuple[str, float]]] = defaultdict(list)
    lat_map: dict[str, float] = {}
    try:
        for st, d, cap, cld, wmax in conn.execute(
            "SELECT station_id, local_date, captured_at_utc, cloudcover_mean, windspeed_10m_max"
            " FROM calibration_station_forecast_physics_version"
            " WHERE capture_mode='forward' AND (cloudcover_mean IS NOT NULL OR windspeed_10m_max IS NOT NULL)"
            " AND local_date>=? AND local_date<=?"
            " ORDER BY station_id, local_date, captured_at_utc",
            (start, end),
        ):
            key = (str(st).upper(), str(d))
            cap_s = str(cap)
            if cld is not None:
                cloud_by_sd[key].append((cap_s, float(cld)))
            if wmax is not None:
                wind_by_sd[key].append((cap_s, float(wmax)))
    except sqlite3.Error:
        pass
    try:
        for st, lat in conn.execute(
            "SELECT DISTINCT station_id, latitude FROM calibration_station_forecast_physics"
            " WHERE latitude IS NOT NULL"
        ):
            lat_map[str(st).upper()] = float(lat)
    except sqlite3.Error:
        pass
    return cloud_by_sd, wind_by_sd, lat_map


def _load_forward_cloudcover_and_lats(
    conn: sqlite3.Connection,
    *,
    start: str,
    end: str,
) -> tuple[dict[tuple[str, str], list[tuple[str, float]]], dict[str, float]]:
    cloud_by_sd, _wind_by_sd, lat_map = _load_forward_physics_and_lats(conn, start=start, end=end)
    return cloud_by_sd, lat_map


def _attach_asof_cloud_lat(
    records: list[dict],
    cloud_by_sd: Mapping[tuple[str, str], list[tuple[str, float]]],
    lat_map: Mapping[str, float],
    terrain_table: Mapping[str, Any] | None = None,
    wind_by_sd: Mapping[tuple[str, str], list[tuple[str, float]]] | None = None,
) -> bool:
    """Attach strict-as-of forward ``cloudcover_mean_pct``, ``windspeed_10m_max_kmh``,
    and ``latitude_deg`` to records in-place.

    Returns True if any record was newly populated or updated.
    """

    terrain_lats = _station_lats_from_terrain(terrain_table)
    changed = False
    for r in records:
        st = str(r.get("station", "")).upper()
        day = str(r.get("day", ""))
        dec = str(r.get("decision_at_utc", ""))
        if "cloudcover_mean_pct" not in r:
            cands = cloud_by_sd.get((st, day))
            val: float | None = None
            if cands:
                for cap, cld in cands:
                    if cap <= dec:
                        val = cld
                    else:
                        break
            r["cloudcover_mean_pct"] = None if val is None else round(float(val), 2)
            changed = True
        if wind_by_sd is not None and "windspeed_10m_max_kmh" not in r:
            wcands = wind_by_sd.get((st, day))
            wval: float | None = None
            if wcands:
                for cap, wmax in wcands:
                    if cap <= dec:
                        wval = wmax
                    else:
                        break
            r["windspeed_10m_max_kmh"] = None if wval is None else round(float(wval), 2)
            changed = True
        if r.get("latitude_deg") is None:
            lat = lat_map.get(st, terrain_lats.get(st))
            if lat is not None:
                r["latitude_deg"] = round(float(lat), 5)
                changed = True
    return changed


def collect(conn, *, start: str, end: str, stations: list[str] | None) -> tuple[list[dict], dict]:
    roster, truth_by_st, hot_picks, _missing = _collect_hot_truth_and_picks(
        conn, start=start, end=end, stations=stations,
    )
    cloud_by_sd, wind_by_sd, lat_map = _load_forward_physics_and_lats(conn, start=start, end=end)
    records, counts = _materialize_records_from_picks(
        conn, roster=roster, truth_by_st=truth_by_st, picks_by_sd=hot_picks,
    )
    _attach_asof_cloud_lat(records, cloud_by_sd, lat_map, wind_by_sd=wind_by_sd)
    return records, counts


def _wmedian(values: list[float], weights: list[float]) -> float:
    pairs = sorted(zip(values, weights))
    half = sum(weights) / 2.0
    acc = 0.0
    for val, w in pairs:
        acc += w
        if acc >= half:
            return val
    return pairs[-1][0]


def _wmedian_np(e: np.ndarray, w: np.ndarray) -> float:
    order = np.argsort(e)
    es, ws = e[order], w[order]
    cs = np.cumsum(ws)
    pos = int(np.searchsorted(cs, 0.5 * cs[-1], side="left"))
    return float(es[min(pos, len(es) - 1)])


M3_DAYS_JSON = ROOT / "data" / "tmax_physics" / "m3_station_days.json"
NATIVE_RAD_HIST_JSON = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "native_rad_prior_history_v1.json"


def _ra_mj_day(lat_deg: float, doy: int) -> float:
    phi = math.radians(lat_deg)
    dr = 1.0 + 0.033 * math.cos(2.0 * math.pi * doy / 365.0)
    delta = 0.409 * math.sin(2.0 * math.pi * doy / 365.0 - 1.39)
    x = max(-1.0, min(1.0, -math.tan(phi) * math.tan(delta)))
    ws = math.acos(x)
    ra = (24.0 * 60.0 / math.pi) * 0.0820 * dr * (
        ws * math.sin(phi) * math.sin(delta) + math.cos(phi) * math.cos(delta) * math.sin(ws)
    )
    return max(ra, 1.0)


def _station_lats_from_terrain(terrain_table: Mapping[str, Any] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for _sys_id, st_map in ((terrain_table or {}).get("systems") or {}).items():
        if not isinstance(st_map, dict):
            continue
        for st, info in st_map.items():
            st_u = str(st).upper()
            if st_u not in out and isinstance(info, dict) and info.get("cell_lat") is not None:
                out[st_u] = float(info["cell_lat"])
    return out


class ThreeYearRadPriorStore:
    """Strictly causal (< ref_day) 2-year pure-native EB station radiation slope deviation (v6 R2).

    Uses 180-day trailing clearness-index z-scores ``z180`` and causal L1+L2 native
    deterministic residuals ``err_nat`` from ``native_rad_prior_history_v1.json``,
    with Denver same-city baseline inheritance (``KDEN <- KBKF``) when KDEN < 30 days.
    """

    def __init__(
        self,
        terrain_table: Mapping[str, Any] | None = None,
        *,
        nat_hist_path: Path = NATIVE_RAD_HIST_JSON,
    ):
        del terrain_table  # kept for call-site compatibility
        self.by_st: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        self._cache: dict[int, dict[str, float]] = {}
        if not nat_hist_path.exists():
            return
        try:
            doc = json.loads(nat_hist_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(doc, dict) or doc.get("schema") != "p0_ngr_native_rad_prior_history_v1":
            return
        for st, rows in (doc.get("stations") or {}).items():
            if not isinstance(rows, list) or not rows:
                continue
            parsed = [
                (date.fromisoformat(str(item[0])).toordinal(), float(item[1]), float(item[2]))
                for item in rows
                if isinstance(item, (list, tuple)) and len(item) >= 3
            ]
            if not parsed:
                continue
            parsed.sort(key=lambda x: x[0])
            self.by_st[str(st).upper()] = (
                np.array([x[0] for x in parsed], int),
                np.array([x[1] for x in parsed], float),
                np.array([x[2] for x in parsed], float),
            )

    def as_of(self, ref_day: date) -> dict[str, float]:
        ref_ord = ref_day.toordinal()
        if ref_ord in self._cache:
            return self._cache[ref_ord]
        raw_b: dict[str, float] = {}
        var_b: dict[str, float] = {}
        for st, (d_ords, z180s, errs) in self.by_st.items():
            cnt = int(np.searchsorted(d_ords, ref_ord, side="left"))
            if cnt < 30:
                continue
            z = z180s[:cnt]
            y = errs[:cnt]
            zc = z - float(np.mean(z))
            yc = y - float(np.mean(y))
            denom = float(np.dot(zc, zc))
            if denom < 10.0:
                continue
            b = float(np.dot(zc, yc) / denom)
            resid = yc - b * zc
            s2 = float(np.dot(resid, resid) / max(cnt - 2, 1))
            raw_b[st] = b
            var_b[st] = s2 / denom
        out: dict[str, float] = {}
        if len(raw_b) >= 3:
            sts = sorted(raw_b)
            vb = np.array([raw_b[s] for s in sts], float)
            vv = np.array([var_b[s] for s in sts], float)
            w = 1.0 / np.maximum(vv, 1e-6)
            mu_f = float(np.dot(w, vb) / np.sum(w))
            tau2 = max(float(np.var(vb, ddof=1)) - float(np.mean(vv)), 0.0)
            if tau2 > 1e-6:
                for s in sts:
                    sh = tau2 / (tau2 + var_b[s])
                    out[s] = round(float(np.clip(sh * (raw_b[s] - mu_f), -1.2, 1.2)), 5)
        if "KDEN" not in out and "KBKF" in out:
            out["KDEN"] = out["KBKF"]
        self._cache[ref_ord] = out
        return out

    def sided_diagnostics_as_of(self, ref_day: date, station: str) -> dict[str, float] | None:
        """Strictly causal (< ref_day) 2-year sided OLS slopes + R^2 + asymmetry F-statistic."""
        tup = self.by_st.get(str(station).upper())
        if tup is None:
            return None
        d_ords, z180s, errs = tup
        cnt = int(np.searchsorted(d_ords, ref_day.toordinal(), side="left"))
        if cnt < 60:
            return None
        z = z180s[:cnt]
        y = errs[:cnt]
        zp, zn = np.maximum(z, 0.0), np.minimum(z, 0.0)
        if float(np.dot(zp, zp)) < 8.0 or float(np.dot(zn, zn)) < 8.0:
            return None
        X = np.column_stack([np.ones(cnt), zp, zn])
        b = np.linalg.solve(X.T @ X + np.diag([0.0, 2.0, 2.0]), X.T @ y)
        res = y - X @ b
        s2 = float(np.dot(res, res) / max(cnt - 3, 1))
        tss = max(float(np.dot(y - np.mean(y), y - np.mean(y))), 1e-6)
        r2 = 1.0 - float(np.dot(res, res)) / tss
        Xs = np.column_stack([np.ones(cnt), z])
        bs = np.linalg.lstsq(Xs, y, rcond=None)[0]
        rss_sym = float(np.sum((y - Xs @ bs) ** 2))
        rss_sid = float(np.sum(res ** 2))
        f_asym = (rss_sym - rss_sid) / max(s2, 1e-6)
        return {
            "n": cnt,
            "r2": round(float(r2), 5),
            "f_asym": round(float(f_asym), 3),
            "bw": round(float(b[1]), 5),
            "bc": round(float(b[2]), 5),
            "c0": round(float(b[0] - np.mean(y)), 5),
        }

    def sided_as_of(self, ref_day: date, station: str) -> dict[str, float] | None:
        """Strictly causal (< ref_day) unattenuated 2-year warm/cold sided OLS slopes for one station."""
        diag = self.sided_diagnostics_as_of(ref_day, station)
        if diag is None:
            return None
        return {"bw": diag["bw"], "bc": diag["bc"], "c0": diag["c0"]}

    def sided_seasonal_as_of(
        self,
        ref_day: date,
        station: str,
        *,
        kappa: float = NGR.BASIN_SEASONAL_KAPPA,
        c0_ridge: float = NGR.BASIN_SEASONAL_C0_RIDGE,
    ) -> dict[str, float] | None:
        """Strictly causal (< ref_day) cosine-seasonal weighted sided slopes with
        ridge-shrunk c0 and non-negative physical cold-slope floor (``bc >= 0``)
        for non-anchor basin-gate stations (e.g. ZBAA, ZUCK)."""
        tup = self.by_st.get(str(station).upper())
        if tup is None:
            return None
        d_ords, z180s, errs = tup
        cnt = int(np.searchsorted(d_ords, ref_day.toordinal(), side="left"))
        if cnt < 60:
            return None
        ords = d_ords[:cnt]
        z = z180s[:cnt]
        y = errs[:cnt]
        zp, zn = np.maximum(z, 0.0), np.minimum(z, 0.0)
        if float(np.dot(zp, zp)) < 8.0 or float(np.dot(zn, zn)) < 8.0:
            return None
        ref_angle = 2.0 * math.pi * ref_day.timetuple().tm_yday / 365.25
        angles = np.array(
            [2.0 * math.pi * date.fromordinal(int(o)).timetuple().tm_yday / 365.25 for o in ords],
            dtype=float,
        )
        w = np.exp(float(kappa) * np.cos(angles - ref_angle))
        y_centered = y - float(np.average(y, weights=w))
        X = np.column_stack([np.ones(cnt), zp, zn])
        b = np.linalg.solve(
            (X * w[:, None]).T @ X + np.diag([float(c0_ridge), 3.0, 3.0]),
            (X * w[:, None]).T @ y_centered,
        )
        return {
            "bw": round(float(b[1]), 5),
            "bc": round(max(float(b[2]), 0.0), 5),
            "c0": round(float(b[0]), 5),
        }

    def basin_dedicated_stations_as_of(self, ref_day: date) -> list[str]:
        """Stations clearing the causal 2-year basin-inversion sided radiation physical gate."""
        bc_lo, bc_hi = NGR.BASIN_GATE_BC_BOUNDS
        admitted = set(NGR.DEDICATED_SIDED_STATIONS)
        for st in sorted(self.by_st):
            if st in admitted:
                continue
            d = self.sided_diagnostics_as_of(ref_day, st)
            if d is None:
                continue
            if (
                d["n"] >= NGR.BASIN_GATE_MIN_N
                and d["r2"] >= NGR.BASIN_GATE_MIN_R2
                and d["f_asym"] >= NGR.BASIN_GATE_MIN_F_ASYM
                and d["bw"] >= NGR.BASIN_GATE_MIN_BW
                and bc_lo <= d["bc"] <= bc_hi
            ):
                admitted.add(st)
        return sorted(admitted)


def _wmed_loo_for_series(
    d_ords: np.ndarray,
    errs: np.ndarray,
    *,
    ref_ord: int,
    decay_base: float,
    b_fleet: float,
    ratio: float,
) -> dict[int, float]:
    """Vectorized O(N) leave-one-day-out shrunk L2 bias per unique day ordinal."""

    out: dict[int, float] = {}
    if not math.isfinite(ratio) or len(d_ords) < 2:
        return out
    w_all = decay_base ** np.maximum(0, ref_ord - d_ords)
    order = np.argsort(errs, kind="mergesort")
    es_s = errs[order]
    ws_s = w_all[order]
    os_s = d_ords[order]
    cs_w = np.cumsum(ws_s)
    w_tot = float(cs_w[-1])
    w2_tot = float((ws_s * ws_s).sum())
    for i in range(len(es_s)):
        w_ex = float(ws_s[i])
        ws_rem = w_tot - w_ex
        w2_rem = w2_tot - w_ex * w_ex
        if ws_rem <= 0.0 or w2_rem <= 0.0:
            continue
        neff = (ws_rem * ws_rem) / w2_rem
        if neff < NGR.MIN_NEFF:
            continue
        half = 0.5 * ws_rem
        if i > 0 and cs_w[i - 1] >= half:
            pos = int(np.searchsorted(cs_w[:i], half, side="left"))
            b_s = float(es_s[pos])
        else:
            pos = int(np.searchsorted(cs_w[i + 1:], half + w_ex, side="left")) + i + 1
            b_s = float(es_s[min(pos, len(es_s) - 1)])
        k = neff / (neff + ratio)
        out[int(os_s[i])] = b_fleet + k * (b_s - b_fleet)
    return out


def fit_v9_aux_stats(
    records: list[dict],
    *,
    ref_day: date | None = None,
    terrain_table: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Fit P1+P2 v9 single-system stats: L2 + paired det_band_offset + sflux_stations + ens P2."""

    empty = {
        "bias": {}, "station_bias": {}, "station_mae": {}, "fleet_mae": {},
        "prod_ratio": {}, "sd_errors": {}, "loo_lookup": {},
        "det_band_offset": {}, "sflux_stations": [],
        "ens_band_offset": {}, "ens_skill_mult": {},
    }
    if not records:
        return empty
    ref = ref_day or (date.fromisoformat(max(r["day"] for r in records)) + timedelta(days=1))
    ref_ord = ref.toordinal()
    decay_base = 0.5 ** (1.0 / NGR.HALF_LIFE_DAYS)
    all_det_prods = (*NGR.DET_PRODUCTS, "GFS_SFLUX", *NGR.REGIONAL_PRODUCTS)

    by_sd: dict[tuple[str, str], dict] = {}
    by_sdb: dict[tuple[str, str, str], dict] = {}
    for r in records:
        key = (r["station"], r["day"])
        prev = by_sd.get(key)
        if prev is None or r["hours"] < prev["hours"]:
            by_sd[key] = r
        b_lbl = r.get("band") or NGR.lead_band(r.get("hours"))
        if b_lbl:
            by_sdb[(r["station"], r["day"], str(b_lbl))] = r

    # Pre-evaluate L1 terrain per record needed in by_sd / by_sdb once
    l1_by_id: dict[int, dict[str, float]] = {}
    for r in set(map(id, by_sd.values())) | set(map(id, by_sdb.values())):
        pass
    for rec in (*by_sd.values(), *by_sdb.values()):
        rid = id(rec)
        if rid not in l1_by_id:
            l1_by_id[rid] = NGR.apply_terrain(
                rec["det"], station_id=rec["station"], terrain_table=terrain_table, products=all_det_prods,
            )

    # P1b: paired deterministic lead-band offset (truth y cancels out: L1_lt12 - L1_band)
    det_band_offset: dict[str, dict[str, float]] = {}
    for prod in all_det_prods:
        is_reg = prod in NGR.REGIONAL_PRODUCTS
        bo_p = {"far": 0.0, "near": 0.0, "lt12": 0.0}
        for b_nm in ("far", "near"):
            diffs, ws = [], []
            for (st, day_str), r_s in by_sd.items():
                if (r_s.get("band") or NGR.lead_band(r_s.get("hours"))) != "lt12":
                    continue
                r_b = by_sdb.get((st, day_str, b_nm))
                if r_b is None:
                    continue
                if is_reg and float(r_b["hours"]) > NGR.REGIONAL_MAX_HOURS:
                    continue
                l1_s, l1_b = l1_by_id[id(r_s)], l1_by_id[id(r_b)]
                if prod in l1_s and prod in l1_b:
                    diffs.append(float(l1_s[prod] - l1_b[prod]))
                    ws.append(decay_base ** max(0, ref_ord - date.fromisoformat(day_str).toordinal()))
            if len(diffs) >= 20:
                da, wa = np.asarray(diffs, float), np.asarray(ws, float)
                neff = float(wa.sum() ** 2 / float((wa * wa).sum()))
                sh = neff / (neff + NGR.DET_BAND_OFFSET_SHRINK_N0)
                bo_p[b_nm] = round(float(sh * _wmedian_np(da, wa)), 4)
        if bo_p["far"] != 0.0 or bo_p["near"] != 0.0:
            det_band_offset[prod] = bo_p

    fleet_bias: dict[str, float] = {}
    station_bias: dict[str, dict[str, list[float]]] = {}
    station_mae: dict[str, dict[str, float]] = {}
    fleet_mae: dict[str, float] = {}
    prod_ratio: dict[str, float] = {}
    sd_errors: dict[str, dict[str, tuple[np.ndarray, np.ndarray]]] = defaultdict(dict)
    loo_lookup: dict[tuple[str, str], dict[int, float]] = {}

    for product in all_det_prods:
        is_reg = product in NGR.REGIONAL_PRODUCTS
        bo_map = det_band_offset.get(product) or {}
        st_pairs: dict[str, list[tuple[int, float]]] = defaultdict(list)
        for (st, day_str), r in by_sd.items():
            if is_reg and float(r["hours"]) > NGR.REGIONAL_MAX_HOURS:
                continue
            l1 = l1_by_id[id(r)]
            if product in l1:
                b_lbl = str(r.get("band") or NGR.lead_band(r.get("hours")) or "lt12")
                adj_v = l1[product] + float(bo_map.get(b_lbl, 0.0))
                st_pairs[st].append((date.fromisoformat(day_str).toordinal(), float(r["y_c"]) - adj_v))
        if not st_pairs:
            continue
        all_e_parts, all_w_parts = [], []
        stats: dict[str, tuple[float, float]] = {}
        raw_mae: dict[str, tuple[float, float]] = {}
        within: list[tuple[float, float]] = []
        for st, pairs in st_pairs.items():
            pairs.sort(key=lambda x: x[0])
            d_ords = np.array([x[0] for x in pairs], int)
            errs = np.array([x[1] for x in pairs], float)
            sd_errors[product][st] = (d_ords, errs)
            w = decay_base ** np.maximum(0, ref_ord - d_ords)
            all_e_parts.append(errs)
            all_w_parts.append(w)
            w_sum = float(w.sum())
            neff = float((w_sum * w_sum) / float((w * w).sum()))
            b_s = _wmedian_np(errs, w)
            if len(errs) > 1:
                mu = float((w * errs).sum() / w_sum)
                within.append((float((w * (errs - mu) ** 2).sum() / w_sum), w_sum))
            stats[st] = (b_s, neff)
            raw_mae[st] = (float((w * np.abs(errs - b_s)).sum() / w_sum), neff)

        ae = np.concatenate(all_e_parts)
        aw = np.concatenate(all_w_parts)
        b_fleet = _wmedian_np(ae, aw)
        fleet_bias[product] = round(float(b_fleet), 4)
        fm = max(float((aw * np.abs(ae - b_fleet)).sum() / float(aw.sum())), 0.3)
        fleet_mae[product] = round(fm, 4)

        sigma2 = (sum(a * b for a, b in within) / sum(b for _, b in within)) if within else 0.0
        elig = [(b, n) for b, n in stats.values() if n >= NGR.MIN_NEFF]
        tau2 = 0.0
        if len(elig) >= 2:
            bs = np.array([b for b, _ in elig])
            tau2 = max(float(bs.var(ddof=1)) - statistics.mean(sigma2 / n for _, n in elig), 0.0)
        ratio = (sigma2 / tau2) if (tau2 > 0 and sigma2 > 0) else math.inf
        if math.isfinite(ratio):
            ratio *= NGR.STATION_BIAS_RATIO_SCALE
        prod_ratio[product] = ratio

        ks: dict[str, list[float]] = {}
        ms: dict[str, float] = {}
        for st, (b_s, neff) in sorted(stats.items()):
            k = 0.0 if (neff < NGR.MIN_NEFF or not math.isfinite(ratio)) else neff / (neff + ratio)
            ks[st] = [round(float(b_s), 4), round(float(k), 4)]
            mae_s, _ = raw_mae[st]
            k_w = neff / (neff + NGR.STATION_MAE_SHRINK_N0)
            ms[st] = round(max(fm + k_w * (mae_s - fm), NGR.STATION_MAE_FLOOR_C), 4)
            d_o_s, e_s = sd_errors[product][st]
            loo_lookup[(product, st)] = _wmed_loo_for_series(
                d_o_s, e_s, ref_ord=ref_ord, decay_base=decay_base, b_fleet=float(b_fleet), ratio=ratio,
            )
        station_bias[product] = ks
        station_mae[product] = ms

    gm_map = station_mae.get("GFS") or {}
    sm_map = station_mae.get("GFS_SFLUX") or {}
    sflux_stations = sorted(
        st for st in (set(gm_map) & set(sm_map))
        if sm_map[st] + NGR.SFLUX_SWITCH_MARGIN_C < gm_map[st]
    )

    # P2a: paired ensemble lead-band offset (m_lt12 - m_band)
    ens_band_offset: dict[str, dict[str, float]] = {}
    for fam in NGR.FAMILIES:
        bo_f = {"far": 0.0, "near": 0.0, "lt12": 0.0}
        for b_nm in ("far", "near"):
            diffs, ws = [], []
            for (st, day_str), r_s in by_sd.items():
                if (r_s.get("band") or NGR.lead_band(r_s.get("hours"))) != "lt12":
                    continue
                r_s_mom = r_s.get("moments") or {}
                if fam not in r_s_mom:
                    continue
                r_b = by_sdb.get((st, day_str, b_nm))
                r_b_mom = (r_b.get("moments") or {}) if r_b is not None else {}
                if fam not in r_b_mom:
                    continue
                diffs.append(float(r_s_mom[fam][0] - r_b_mom[fam][0]))
                ws.append(decay_base ** max(0, ref_ord - date.fromisoformat(day_str).toordinal()))
            if len(diffs) >= 30:
                da, wa = np.asarray(diffs, float), np.asarray(ws, float)
                neff = float(wa.sum() ** 2 / float((wa * wa).sum()))
                sh = neff / (neff + NGR.ENS_BAND_OFFSET_SHRINK_N0)
                bo_f[b_nm] = round(float(sh * _wmedian_np(da, wa)), 4)
        if bo_f["far"] != 0.0 or bo_f["near"] != 0.0:
            ens_band_offset[fam] = bo_f

    # P2b (p0_ngr_v14 / D3a_ENS_RMSE_P20): all-band (including lt12) shrunk
    # station x family inverse-RMSE^2.0 skill multiplier (n0=20, floor=0.40 C),
    # plus diagnostic-only shrunk MAE (ens_station_mae / ens_fleet_mae, n0=5,
    # matching deterministic MAE convention; read-only, never alters weights).
    ens_skill_mult: dict[str, dict[str, float]] = {}
    ens_station_mae: dict[str, dict[str, float]] = {}
    ens_fleet_mae: dict[str, float] = {}
    for fam in NGR.FAMILIES:
        bo_f = ens_band_offset.get(fam) or {}
        st_sq: dict[str, dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
        st_abs: dict[str, dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
        for (st, day_str, b_nm), r_b in by_sdb.items():
            r_b_mom = r_b.get("moments") or {}
            if fam not in r_b_mom:
                continue
            mf = float(r_b_mom[fam][0]) + float(bo_f.get(b_nm, 0.0))
            err = float(r_b["y_c"]) - mf
            ord_d = date.fromisoformat(day_str).toordinal()
            st_sq[st][ord_d].append(err * err)
            st_abs[st][ord_d].append(abs(err))
        if len(st_sq) < 3:
            continue
        all_sq, all_abs, all_w = [], [], []
        raw_m_e: dict[str, tuple[float, float]] = {}
        raw_mae_e: dict[str, tuple[float, float]] = {}
        for st, by_o in st_sq.items():
            do_a = np.array(sorted(by_o), int)
            sq_a = np.array([float(np.mean(by_o[o])) for o in do_a], float)
            abs_a = np.array([float(np.mean(st_abs[st][o])) for o in do_a], float)
            w = decay_base ** np.maximum(0, ref_ord - do_a)
            all_sq.append(sq_a)
            all_abs.append(abs_a)
            all_w.append(w)
            ws = float(w.sum())
            neff = float((ws * ws) / max(float((w * w).sum()), 1e-9))
            raw_m_e[st] = (float((w * sq_a).sum() / ws), neff)
            raw_mae_e[st] = (float((w * abs_a).sum() / ws), neff)
        asq, aabs, aw = np.concatenate(all_sq), np.concatenate(all_abs), np.concatenate(all_w)
        aw_sum = float(aw.sum())
        fleet_rmse = max(math.sqrt(float((aw * asq).sum() / aw_sum)), NGR.ENS_SKILL_FLOOR_C)
        f_mae = max(float((aw * aabs).sum() / aw_sum), NGR.STATION_MAE_FLOOR_C)
        ens_fleet_mae[fam] = round(f_mae, 4)
        mult_map: dict[str, float] = {}
        mae_map: dict[str, float] = {}
        for st, (mse_s, neff) in sorted(raw_m_e.items()):
            rmse_raw = math.sqrt(max(mse_s, 0.01))
            rmse_shrunk = max(
                fleet_rmse + (neff / (neff + NGR.ENS_SKILL_SHRINK_N0)) * (rmse_raw - fleet_rmse),
                NGR.ENS_SKILL_FLOOR_C,
            )
            mult_map[st] = round(float((fleet_rmse / rmse_shrunk) ** NGR.ENS_SKILL_POWER), 5)
            mae_raw = raw_mae_e[st][0]
            mae_shrunk = max(
                f_mae + (neff / (neff + NGR.STATION_MAE_SHRINK_N0)) * (mae_raw - f_mae),
                NGR.STATION_MAE_FLOOR_C,
            )
            mae_map[st] = round(float(mae_shrunk), 4)
        ens_skill_mult[fam] = mult_map
        ens_station_mae[fam] = mae_map

    return {
        "bias": fleet_bias, "station_bias": station_bias,
        "station_mae": station_mae, "fleet_mae": fleet_mae,
        "prod_ratio": prod_ratio, "sd_errors": sd_errors, "loo_lookup": loo_lookup,
        "det_band_offset": det_band_offset, "sflux_stations": sflux_stations,
        "ens_band_offset": ens_band_offset, "ens_skill_mult": ens_skill_mult,
        "ens_station_mae": ens_station_mae, "ens_fleet_mae": ens_fleet_mae,
    }


# ---------------------------------------------------------------------------
# WeatherNext 3 Phase 2: GOOGLE_WN3 as the 7th ensemble family (verified math of
# scratch/p0_ablation_wn3_full.py WF3/WF4: _attach_wn3_family_moments +
# _fit_wn3_family_p2_stats), wired into the walk-forward and the final fit.


def attach_wn3_family_moments(
    rows: list[dict],
    *,
    is_train: bool,
    bias_fleet: float,
    st_bias_map: Mapping[str, Any],
    loo_lookup: Mapping[tuple[str, str], Mapping[int, float]],
    det_bo_wn3: Mapping[str, float],
) -> list[dict]:
    """Seat strictly causal (LOO on train, ``< ref_day`` station bias on test) GOOGLE_WN3.

    A record without a stored WN3 spread (``wn3_sigma``) or WN3 day max is
    returned unchanged: the family is simply not seated there.
    """

    out: list[dict] = []
    prod = NGR.WN3_PRODUCT
    for r in rows:
        sig = r.get("wn3_sigma")
        raw_m = (r.get("det") or {}).get(prod)
        if sig is None or raw_m is None:
            out.append(r)
            continue
        st = str(r["station"])
        st_u = st.upper()
        band = str(r.get("band") or NGR.lead_band(r.get("hours")) or "lt12")
        if is_train:
            d_ord = date.fromisoformat(str(r["day"])).toordinal()
            loo = (loo_lookup.get((prod, st)) or loo_lookup.get((prod, st_u)) or {})
            m_cal = NGR.wn3_calibrated_mean(
                float(raw_m), band=band, bias_fleet=bias_fleet, det_band_offset_wn3=det_bo_wn3,
                loo_bias=float(loo.get(d_ord, bias_fleet)),
            )
        else:
            sb = st_bias_map.get(st) or st_bias_map.get(st_u)
            m_cal = NGR.wn3_calibrated_mean(
                float(raw_m), band=band, bias_fleet=bias_fleet, det_band_offset_wn3=det_bo_wn3,
                station_bias_entry=sb or None,
            )
        nm, sw, fb = NGR.wn3_family_inputs(
            r.get("moments") or {}, r.get("system_weights"), r.get("family_by_system"),
            m_cal=m_cal, sigma=float(sig),
        )
        nr = dict(r)
        nr["moments"] = nm
        nr["system_weights"] = sw
        nr["family_by_system"] = fb
        out.append(nr)
    return out


def fit_wn3_family_p2_stats(
    train_records: list[dict],
    ref_day: date,
) -> tuple[dict[str, float] | None, dict[str, float] | None]:
    """P2a/P2b of ``fit_v9_aux_stats`` for GOOGLE_WN3 on the attached training records."""

    fam = NGR.WN3_FAMILY
    ref_ord = ref_day.toordinal()
    decay_base = 0.5 ** (1.0 / NGR.HALF_LIFE_DAYS)
    by_sd: dict[tuple[str, str], dict[str, Any]] = {}
    by_sdb: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in train_records:
        key = (r["station"], r["day"])
        prev = by_sd.get(key)
        if prev is None or r["hours"] < prev["hours"]:
            by_sd[key] = r
        b_lbl = r.get("band") or NGR.lead_band(r.get("hours"))
        if b_lbl:
            by_sdb[(r["station"], r["day"], str(b_lbl))] = r

    bo_f = {"far": 0.0, "near": 0.0, "lt12": 0.0}
    for b_nm in ("far", "near"):
        diffs, ws = [], []
        for (st, day_str), r_s in by_sd.items():
            if (r_s.get("band") or NGR.lead_band(r_s.get("hours"))) != "lt12":
                continue
            m_s = (r_s.get("moments") or {}).get(fam)
            r_b = by_sdb.get((st, day_str, b_nm))
            m_b = (r_b.get("moments") or {}).get(fam) if r_b is not None else None
            if m_s is None or m_b is None:
                continue
            diffs.append(float(m_s[0] - m_b[0]))
            ws.append(decay_base ** max(0, ref_ord - date.fromisoformat(day_str).toordinal()))
        if len(diffs) >= 30:
            da, wa = np.asarray(diffs, float), np.asarray(ws, float)
            neff = float(wa.sum() ** 2 / float((wa * wa).sum()))
            sh = neff / (neff + NGR.ENS_BAND_OFFSET_SHRINK_N0)
            bo_f[b_nm] = round(float(sh * _wmedian_np(da, wa)), 4)
    bo_out = bo_f if (bo_f["far"] != 0.0 or bo_f["near"] != 0.0) else None

    st_sq: dict[str, dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
    for (st, day_str, b_nm), r_b in by_sdb.items():
        m_b = (r_b.get("moments") or {}).get(fam)
        if m_b is None:
            continue
        mf = float(m_b[0]) + float(bo_f.get(b_nm, 0.0))
        err = float(r_b["y_c"]) - mf
        st_sq[st][date.fromisoformat(day_str).toordinal()].append(err * err)
    if len(st_sq) < 3:
        return bo_out, None
    all_sq, all_w = [], []
    raw_m_e: dict[str, tuple[float, float]] = {}
    for st, by_o in st_sq.items():
        do_a = np.array(sorted(by_o), int)
        sq_a = np.array([float(np.mean(by_o[o])) for o in do_a], float)
        w = decay_base ** np.maximum(0, ref_ord - do_a)
        all_sq.append(sq_a)
        all_w.append(w)
        ws_t = float(w.sum())
        neff = float((ws_t * ws_t) / max(float((w * w).sum()), 1e-9))
        raw_m_e[st] = (float((w * sq_a).sum() / ws_t), neff)
    asq, aw = np.concatenate(all_sq), np.concatenate(all_w)
    fleet_rmse = max(math.sqrt(float((aw * asq).sum() / float(aw.sum()))), NGR.ENS_SKILL_FLOOR_C)
    mult_map: dict[str, float] = {}
    for st, (mse_s, neff) in sorted(raw_m_e.items()):
        rmse_raw = math.sqrt(max(mse_s, 0.01))
        rmse_shrunk = max(
            fleet_rmse + (neff / (neff + NGR.ENS_SKILL_SHRINK_N0)) * (rmse_raw - fleet_rmse),
            NGR.ENS_SKILL_FLOOR_C,
        )
        mult_map[st] = round(float((fleet_rmse / rmse_shrunk) ** NGR.ENS_SKILL_POWER), 5)
    return bo_out, mult_map


def with_wn3_family(
    train_raw: list[dict],
    test_raw: list[dict],
    aux: Mapping[str, Any],
    ref_day: date,
) -> tuple[list[dict], list[dict], dict[str, Any], dict[str, Any]]:
    """(train, test, ens_band_offset, ens_skill_mult) with GOOGLE_WN3 seated.

    No-op (inputs returned as-is) when the family is not in ``NGR.FAMILIES``.
    """

    ens_bo = dict(aux.get("ens_band_offset") or {})
    ens_sk = dict(aux.get("ens_skill_mult") or {})
    if NGR.WN3_FAMILY not in NGR.FAMILIES:
        return train_raw, test_raw, ens_bo, ens_sk
    prod = NGR.WN3_PRODUCT
    bf = float((aux.get("bias") or {}).get(prod, 0.0))
    sb = (aux.get("station_bias") or {}).get(prod) or {}
    bo = (aux.get("det_band_offset") or {}).get(prod) or {}
    loo = aux.get("loo_lookup") or {}
    train = attach_wn3_family_moments(
        train_raw, is_train=True, bias_fleet=bf, st_bias_map=sb, loo_lookup=loo, det_bo_wn3=bo,
    )
    test = attach_wn3_family_moments(
        test_raw, is_train=False, bias_fleet=bf, st_bias_map=sb, loo_lookup=loo, det_bo_wn3=bo,
    ) if test_raw else []
    w_bo, w_sk = fit_wn3_family_p2_stats(train, ref_day)
    if w_bo is not None:
        ens_bo[NGR.WN3_FAMILY] = w_bo
    if w_sk is not None:
        ens_sk[NGR.WN3_FAMILY] = w_sk
    return train, test, ens_bo, ens_sk


def fit_l2_bias(
    records: list[dict],
    *,
    ref_day: date | None = None,
    terrain_table: Mapping[str, Any] | None = None,
) -> tuple[dict[str, float], dict[str, dict[str, list[float]]]]:
    """Fleet & empirical-Bayes station-shrunk bias per product (wrapper over ``fit_v9_aux_stats``)."""

    aux = fit_v9_aux_stats(records, ref_day=ref_day, terrain_table=terrain_table)
    return aux["bias"], aux["station_bias"]


def fit_bias(
    records: list[dict],
    *,
    ref_day: date | None = None,
    terrain_table: Mapping[str, Any] | None = None,
) -> dict[str, float]:
    """Fleet bias per product (wrapper over ``fit_l2_bias``)."""

    return fit_l2_bias(records, ref_day=ref_day, terrain_table=terrain_table)[0]


def _loo_det_features(
    r: dict,
    bias: Mapping[str, float],
    *,
    terrain_table: Mapping[str, Any] | None,
    station_mae: Mapping[str, Mapping[str, float]] | None,
    fleet_mae: Mapping[str, float] | None,
    loo_lookup: Mapping[tuple[str, str], Mapping[int, float]] | None = None,
    det_band_offset: Mapping[str, Mapping[str, float]] | None = None,
    sflux_stations: set[str] | None = None,
    inv_mae_power: float = 1.0,
    ages: Mapping[str, float] | None = None,
    return_sd: bool = False,
) -> tuple[float, float] | tuple[float, float, float] | None:
    """Compute det_features for a training row with leave-one-day-out station L2 bias."""
    st = str(r["station"])
    st_u = st.upper()
    hours = r.get("hours")
    h_val = None if hours is None else float(hours)
    use_regional = h_val is not None and h_val <= NGR.REGIONAL_MAX_HOURS
    products = NGR.ALL_DET_PRODUCTS if use_regional else NGR.DET_PRODUCTS
    prefer_sflux = bool(sflux_stations and st_u in sflux_stations and "GFS_SFLUX" in r["det"] and "GFS_SFLUX" in bias)
    l1 = NGR.apply_terrain(
        r["det"], station_id=st, terrain_table=terrain_table,
        products=products, prefer_gfs_sflux=prefer_sflux,
    )
    excl_ord = date.fromisoformat(str(r["day"])).toordinal()
    band = NGR.lead_band(hours)
    use_inv_mae = bool(station_mae or fleet_mae)
    pwr = float(inv_mae_power)
    corrected: list[float] = []
    weights: list[float] = []
    for prod, val in l1.items():
        stat_key = "GFS_SFLUX" if (prefer_sflux and prod == "GFS") else prod
        b_fleet = float(bias.get(stat_key, 0.0))
        if loo_lookup is not None:
            b = float((loo_lookup.get((stat_key, st)) or loo_lookup.get((stat_key, st_u)) or {}).get(excl_ord, b_fleet))
        else:
            b = b_fleet
        b_off = float(((det_band_offset or {}).get(stat_key) or {}).get(band, 0.0)) if band else 0.0
        corrected.append(val + b_off + b)
        if use_inv_mae:
            mae_val = None
            if station_mae and stat_key in station_mae:
                st_m = station_mae[stat_key]
                if st in st_m:
                    mae_val = float(st_m[st])
                elif st_u in st_m:
                    mae_val = float(st_m[st_u])
            if mae_val is None and fleet_mae and stat_key in fleet_mae:
                mae_val = float(fleet_mae[stat_key])
            mae_eff = max(mae_val if mae_val is not None else 1.0, NGR.STATION_MAE_FLOOR_C)
            lsm_w = NGR.det_lsm_weight(stat_key, st, terrain_table)
            if 0.0 < lsm_w < 1.0:
                mae_eff = mae_eff / math.sqrt(lsm_w)
            w = (1.0 / mae_eff) ** pwr
            if ages:
                age_h = ages.get(stat_key, ages.get(prod))
                if isinstance(age_h, (int, float)) and not isinstance(age_h, bool):
                    w *= math.exp(-min(max(float(age_h) - NGR.DET_RUN_AGE_FREE_HOURS, 0.0), NGR.DET_RUN_AGE_CAP_HOURS) / NGR.DET_RUN_AGE_DECAY_HOURS)
            if ages and prod in NGR.REGIONAL_PRODUCTS and h_val is not None and h_val <= NGR.REGIONAL_PROXIMITY_HOURS:
                w *= 1.0 + NGR.REGIONAL_PROXIMITY_BOOST * max(0.0, (NGR.REGIONAL_PROXIMITY_HOURS - h_val) / NGR.REGIONAL_PROXIMITY_HOURS)
            weights.append(w)
    if len(corrected) < NGR.MIN_DET:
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


def build_aligned_long_short_det_index(
    det_hist_all: Mapping[str, list[tuple[date, float, dict[str, float]]]] | None,
    records: list[dict],
    terrain_table: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Index L1 deterministic errors across 120d D-1 12Z history and lt12 envelopes for 49-station Long-Short debiasing."""
    if not det_hist_all:
        return None
    all_prods = (*NGR.ALL_DET_PRODUCTS, "GFS_SFLUX")
    d1_series: dict[tuple[str, str], dict[int, float]] = defaultdict(dict)
    lt12_series: dict[tuple[str, str], dict[int, float]] = defaultdict(dict)
    reg_near_series: dict[tuple[str, str], dict[int, float]] = defaultdict(dict)
    for st, rows in det_hist_all.items():
        st_u = str(st).upper()
        for d_obj, tr, det_m in rows:
            d_ord = d_obj.toordinal()
            l1 = NGR.apply_terrain(det_m, station_id=st_u, terrain_table=terrain_table, products=all_prods, prefer_gfs_sflux=False)
            for p, val in l1.items():
                d1_series[(st_u, p)][d_ord] = float(tr) - float(val)
    for r in records:
        b_lbl = r.get("band") or NGR.lead_band(r.get("hours"))
        st_u = str(r["station"]).upper()
        d_ord = date.fromisoformat(str(r["day"])).toordinal()
        if b_lbl == "lt12":
            l1 = NGR.apply_terrain(r["det"], station_id=st_u, terrain_table=terrain_table, products=all_prods, prefer_gfs_sflux=False)
            for p, val in l1.items():
                lt12_series[(st_u, p)][d_ord] = float(r["y_c"]) - float(val)
        elif b_lbl == "near":
            l1_r = NGR.apply_terrain(r["det"], station_id=st_u, terrain_table=terrain_table, products=NGR.REGIONAL_PRODUCTS, prefer_gfs_sflux=False)
            for p, val in l1_r.items():
                reg_near_series[(st_u, p)][d_ord] = float(r["y_c"]) - float(val)
    return {
        "d1": {k: (np.array(sorted(m), int), np.array([m[o] for o in sorted(m)], float)) for k, m in d1_series.items()},
        "lt12": {k: (np.array(sorted(m), int), np.array([m[o] for o in sorted(m)], float)) for k, m in lt12_series.items()},
        "reg_near": {k: (np.array(sorted(m), int), np.array([m[o] for o in sorted(m)], float)) for k, m in reg_near_series.items()},
        "ded_f_cfg": load_station_dedicated_params(),
    }


def query_long_short_det_as_of(
    idx_store: Mapping[str, Any] | None,
    ref_day: date,
    det_bo: Mapping[str, Mapping[str, float]],
    aux_v9: Mapping[str, Any],
    *,
    max_eod_ts: float | None = None,
    eod_by_sdo: Mapping[tuple[str, int], float] | None = None,
) -> dict[str, Any]:
    """Causal (< ref_day, and eod_utc <= max_eod_ts when given) 120d long + 6.5d short deterministic debiasing & MAE."""
    if not idx_store:
        return {}
    ref_ord = ref_day.toordinal()
    min_120 = ref_ord - 120
    ded_f_cfg = idx_store["ded_f_cfg"]
    d1_map = idx_store["d1"]
    lt12_map = idx_store["lt12"]
    reg_near_map = idx_store.get("reg_near") or {}
    all_prods = (*NGR.ALL_DET_PRODUCTS, "GFS_SFLUX")
    dec_short = 0.5 ** (1.0 / 6.5)
    check_eod = max_eod_ts is not None and eod_by_sdo is not None

    st_bias_out: dict[str, dict[str, list[float]]] = {}
    st_mae_out: dict[str, dict[str, float]] = {}
    loo_out: dict[tuple[str, str], dict[int, float]] = dict(aux_v9["loo_lookup"])

    for p in all_prods:
        if p not in aux_v9["bias"]:
            continue
        bf = float(aux_v9["bias"][p])
        fm = float(aux_v9["fleet_mae"].get(p, 1.0))
        bo_near = float((det_bo.get(p) or {}).get("near", 0.0))
        v9_sb = aux_v9["station_bias"].get(p) or {}
        v9_sm = aux_v9["station_mae"].get(p) or {}
        sb_p: dict[str, list[float]] = {}
        sm_p: dict[str, float] = {}
        sts = (
            {str(s).upper() for s in v9_sb}
            | {st for (st, pr) in d1_map if pr == p}
            | {st for (st, pr) in reg_near_map if pr == p}
        )
        for st in sts:
            cfg = ded_f_cfg.get(st)
            hl_l = float(cfg["hl"]) if cfg else 40.0
            dec_l = 0.5 ** (1.0 / max(hl_l, 20.0))
            tup_lt = lt12_map.get((st, p))
            tup_d1 = d1_map.get((st, p))
            tup_rn = reg_near_map.get((st, p))
            merged_d: dict[int, float] = {}
            if p in NGR.REGIONAL_PRODUCTS:
                # P4 (p0_ngr_v15): unlock 120d near-band debiasing history for regional high-res models
                if tup_d1 is not None:
                    o1, e1 = tup_d1
                    lo1 = int(np.searchsorted(o1, min_120, side="left"))
                    hi1 = int(np.searchsorted(o1, ref_ord, side="left"))
                    for oo, ee in zip(o1[lo1:hi1], e1[lo1:hi1]):
                        oo_i = int(oo)
                        if check_eod and eod_by_sdo.get((st, oo_i), 0.0) > max_eod_ts:
                            continue
                        merged_d[oo_i] = float(ee) - bo_near
                if tup_rn is not None:
                    orn, ern = tup_rn
                    lorn = int(np.searchsorted(orn, min_120, side="left"))
                    hirn = int(np.searchsorted(orn, ref_ord, side="left"))
                    for oo, ee in zip(orn[lorn:hirn], ern[lorn:hirn]):
                        oo_i = int(oo)
                        if check_eod and eod_by_sdo.get((st, oo_i), 0.0) > max_eod_ts:
                            continue
                        merged_d[oo_i] = float(ee) - bo_near
            elif tup_d1 is not None:
                o1, e1 = tup_d1
                lo1 = int(np.searchsorted(o1, min_120, side="left"))
                hi1 = int(np.searchsorted(o1, ref_ord, side="left"))
                for oo, ee in zip(o1[lo1:hi1], e1[lo1:hi1]):
                    oo_i = int(oo)
                    if check_eod and eod_by_sdo.get((st, oo_i), 0.0) > max_eod_ts:
                        continue
                    merged_d[oo_i] = float(ee) - bo_near
            if tup_lt is not None:
                o0, e0 = tup_lt
                lo0 = int(np.searchsorted(o0, min_120, side="left"))
                hi0 = int(np.searchsorted(o0, ref_ord, side="left"))
                for oo, ee in zip(o0[lo0:hi0], e0[lo0:hi0]):
                    oo_i = int(oo)
                    if check_eod and eod_by_sdo.get((st, oo_i), 0.0) > max_eod_ts:
                        continue
                    merged_d[oo_i] = float(ee)
            if len(merged_d) < 4:
                if st in v9_sb:
                    sb_p[st] = list(v9_sb[st])
                    sm_p[st] = float(v9_sm.get(st, fm))
                continue
            ords = np.array(sorted(merged_d), int)
            errs = np.array([merged_d[o] for o in ords], float)
            wl = dec_l ** np.maximum(0, ref_ord - ords)
            wls = float(wl.sum())
            nl = (wls * wls) / float((wl * wl).sum())
            bl = _wmedian_np(errs, wl)
            kl = nl / (nl + 8.0)
            ws = dec_short ** np.maximum(0, ref_ord - ords)
            wss = float(ws.sum())
            ns = (wss * wss) / float((ws * ws).sum())
            b_long_shrunk = bf + kl * (bl - bf)
            d_short = (ns / (ns + 14.0)) * _wmedian_np(errs - b_long_shrunk, ws) if ns >= 2.0 else 0.0
            b_final = b_long_shrunk + d_short
            sb_p[st] = [round(float(b_final), 4), 1.0]
            mae_l = float((wl * np.abs(errs - b_long_shrunk)).sum() / wls)
            km = nl / (nl + NGR.STATION_MAE_SHRINK_N0)
            sm_p[st] = round(max(fm + km * (mae_l - fm), NGR.STATION_MAE_FLOOR_C), 4)
            loo_out[(p, st)] = _wmed_loo_for_series(ords, errs, ref_ord=ref_ord, decay_base=dec_l, b_fleet=bf, ratio=8.0)
        st_bias_out[p] = sb_p
        st_mae_out[p] = sm_p

    gm = st_mae_out.get("GFS") or {}
    sm = st_mae_out.get("GFS_SFLUX") or {}
    sf_sts = {str(s).upper() for s in aux_v9["sflux_stations"]}
    for st in set(gm) & set(sm):
        cfg = ded_f_cfg.get(st)
        if (cfg and cfg.get("use_sflux")) or (sm[st] + NGR.SFLUX_SWITCH_MARGIN_C < gm[st]):
            sf_sts.add(st)
    return {
        "station_bias": st_bias_out,
        "station_mae": st_mae_out,
        "loo_lookup": loo_out,
        "sflux_stations": sorted(sf_sts),
    }


def fit_icon_eps_cycle_offsets(train_records: list[dict], ref_day: date) -> dict[str, float]:
    """P4 (p0_ngr_v15): causal (< ref_day) ICON_EPS 00Z/12Z (3h) vs 06Z/18Z (6h) cycle-phase offset."""
    ref_ord = ref_day.toordinal()
    dec = 0.5 ** (1.0 / 35.0)
    e3, w3, e6, w6 = [], [], [], []
    for r in train_records:
        tag = int(r.get("icon_eps_is_6h_cycle", -1))
        if tag not in (0, 1):
            continue
        mom = (r.get("moments") or {}).get("DWD_ICON_EPS")
        if not mom or len(mom) < 1:
            continue
        err = float(r["y_c"]) - float(mom[0])
        w = dec ** max(0, ref_ord - date.fromisoformat(str(r["day"])).toordinal())
        if tag == 1:
            e6.append(err)
            w6.append(w)
        else:
            e3.append(err)
            w3.append(w)
    if len(e3) < 40 or len(e6) < 40:
        return {"delta_3h_c": 0.0, "delta_6h_c": 0.0}
    w3a, e3a = np.asarray(w3, float), np.asarray(e3, float)
    w6a, e6a = np.asarray(w6, float), np.asarray(e6, float)
    m3 = float(np.dot(w3a, e3a) / float(w3a.sum()))
    m6 = float(np.dot(w6a, e6a) / float(w6a.sum()))
    w_tot = float(w3a.sum() + w6a.sum())
    m_pool = (float(np.dot(w3a, e3a)) + float(np.dot(w6a, e6a))) / max(w_tot, 1e-9)
    n3 = (float(w3a.sum()) ** 2) / max(float((w3a * w3a).sum()), 1e-9)
    n6 = (float(w6a.sum()) ** 2) / max(float((w6a * w6a).sum()), 1e-9)
    k3 = n3 / (n3 + 25.0)
    k6 = n6 / (n6 + 25.0)
    return {
        "delta_3h_c": round(k3 * (m3 - m_pool), 5),
        "delta_6h_c": round(k6 * (m6 - m_pool), 5),
    }


class Batch:
    """The records with enough inputs, as arrays for ``predict_batch`` and ``logscore_and_grad``."""

    def __init__(
        self,
        records: list[dict],
        bias: Mapping[str, float],
        *,
        station_bias: Mapping[str, Mapping[str, list[float]]] | None = None,
        terrain_table: Mapping[str, Any] | None = None,
        station_mae: Mapping[str, Mapping[str, float]] | None = None,
        fleet_mae: Mapping[str, float] | None = None,
        station_rad_prior: Mapping[str, float] | None = None,
        station_dedicated: Mapping[str, Mapping[str, Any]] | None = None,
        loo_lookup: Mapping[tuple[str, str], Mapping[int, float]] | None = None,
        det_band_offset: Mapping[str, Mapping[str, float]] | None = None,
        sflux_stations: list[str] | set[str] | None = None,
        inv_mae_power: float = 1.0,
        ens_band_offset: Mapping[str, Mapping[str, float]] | None = None,
        ens_skill_mult: Mapping[str, Mapping[str, float]] | None = None,
        all_band_ens_skill: bool = True,
        station_sd_mult: Mapping[str, float] | np.ndarray | None = None,
        copula_calibrator: Mapping[str, list[float]] | None = None,
        icon_eps_cycle_offsets_c: Mapping[str, float] | None = None,
    ):
        keep, feats = [], []
        ded_map = station_dedicated or {}
        sflux_set = {str(s).upper() for s in (sflux_stations or ())}
        use_loo = loo_lookup is not None
        for r in records:
            st_r = str(r.get("station", ""))
            r_ages = r.get("det_ages") or None
            if use_loo:
                f = _loo_det_features(
                    r, bias, terrain_table=terrain_table,
                    station_mae=station_mae, fleet_mae=fleet_mae,
                    loo_lookup=loo_lookup,
                    det_band_offset=det_band_offset, sflux_stations=sflux_set,
                    inv_mae_power=inv_mae_power, ages=r_ages, return_sd=True,
                )
            else:
                f = NGR.det_features(
                    r["det"],
                    bias,
                    station_id=st_r,
                    station_bias=station_bias,
                    hours_to_settlement=r.get("hours"),
                    terrain_table=terrain_table,
                    station_mae=station_mae,
                    fleet_mae=fleet_mae,
                    det_band_offset=det_band_offset,
                    sflux_stations=sflux_set,
                    inv_mae_power=inv_mae_power,
                    ages=r_ages,
                    return_sd=True,
                )
            if f is not None:
                keep.append(r)
                feats.append(f)
        self.records = keep
        n, K, nf = len(keep), max((len(r["ordered"]) for r in keep), default=1), len(NGR.FAMILIES)
        self.m, self.s, self.has = np.zeros((n, nf)), np.ones((n, nf)), np.zeros((n, nf), bool)
        self.w_prior = np.ones((n, nf))
        self.tlo, self.thi = np.full((n, K), np.inf), np.full((n, K), np.inf)
        self.mask, self.fb = np.zeros((n, K), bool), np.zeros((n, K))
        self.win = np.array([r["winner"] for r in keep], int)
        self.F = np.array([float(f[0]) for f in feats])
        self.Z = np.array([float(f[1]) for f in feats])
        self.sd_det = np.array([float(f[2]) for f in feats])
        self.L = np.array([NGR.lead_covariate(r["hours"]) for r in keep])

        rad_eff_list: list[float] = []
        rad_mult_list: list[float] = []
        for r in keep:
            pk = r.get("peak_local_hour")
            rm = (
                NGR.MIDNIGHT_PEAK_RAD_MULT
                if (isinstance(pk, (int, float)) and not isinstance(pk, bool) and float(pk) < NGR.MIDNIGHT_PEAK_HOUR_CUTOFF)
                else 1.0
            )
            rad_mult_list.append(rm)
            rad_eff_list.append(float(r["rad"]) * rm)
        self.rad_mult = np.array(rad_mult_list, float)
        self.rad = np.array(rad_eff_list, float)
        terrain_lats = _station_lats_from_terrain(terrain_table)
        self.cld_lat = np.array(
            [
                NGR.cloud_lat_feature(
                    r.get("cloudcover_mean_pct"),
                    r.get("latitude_deg") if r.get("latitude_deg") is not None else terrain_lats.get(str(r.get("station", "")).upper()),
                    rad_mult=rm,
                )
                for r, rm in zip(keep, rad_mult_list)
            ],
            float,
        )
        self.peak_off_noon = np.array([NGR.peak_off_noon_feature(r.get("peak_local_hour")) for r in keep], float)
        self.log_wind = np.array([NGR.log_wind_feature(r.get("windspeed_10m_max_kmh")) for r in keep], float)

        rp_map = station_rad_prior or {}
        self.stations = [str(r.get("station", "")).upper() for r in keep]
        self.bands = [r.get("band") or NGR.lead_band(r.get("hours")) for r in keep]
        self.is_f = np.array([1.0 if st in F_UNIT_STATIONS else 0.0 for st in self.stations], float)
        self.rad_prior = np.array([float(rp_map.get(r.get("station", ""), rp_map.get(st, 0.0))) for r, st in zip(keep, self.stations)], float)

        ded_cfgs = [(ded_map.get(r.get("station", "")) or ded_map.get(st) or {}) for r, st in zip(keep, self.stations)]
        self.ded_mask = np.array(["bw" in cfg for cfg in ded_cfgs], bool)
        self.ded_bw = np.array([float(cfg.get("bw", 0.0)) for cfg in ded_cfgs], float)
        self.ded_bc = np.array([float(cfg.get("bc", 0.0)) for cfg in ded_cfgs], float)
        self.ded_c0 = np.array([float(cfg.get("c0", 0.0)) * rm for cfg, rm in zip(ded_cfgs, rad_mult_list)], float)
        self.ded_sd_mult = np.array([float(cfg.get("sd_mult", 1.0)) for cfg in ded_cfgs], float)

        if isinstance(station_sd_mult, np.ndarray) and len(station_sd_mult) == n:
            self.station_sd_mult = station_sd_mult.astype(float)
        elif isinstance(station_sd_mult, Mapping):
            self.station_sd_mult = np.array([
                float(station_sd_mult.get(r.get("station", ""), station_sd_mult.get(st, 1.0)))
                for r, st in zip(keep, self.stations)
            ], float)
        else:
            self.station_sd_mult = np.ones(n, float)
        self.copula_calibrator = copula_calibrator
        dz_table = NGR.build_dz_hm_table(terrain_table)
        self.lapse_rad = np.zeros(n, float)

        for i, r in enumerate(keep):
            k = len(r["ordered"])
            self.tlo[i, :k], self.thi[i, :k], self.mask[i, :k] = r["geom"]["tlo"], r["geom"]["thi"], True
            base_priors = NGR.family_priors(
                r["moments"],
                system_weights=r.get("system_weights"),
                family_by_system=r.get("family_by_system"),
            )
            tag_ic = int(r.get("icon_eps_is_6h_cycle", -1))
            ic_cyc = "06Z" if tag_ic == 1 else ("00Z" if tag_ic == 0 else None)
            adj_m, adj_p = NGR.adjust_ensemble_inputs(
                r["moments"],
                base_priors,
                station_id=str(r.get("station", "")),
                hours_to_settlement=r.get("hours"),
                ens_band_offset=ens_band_offset,
                ens_skill_mult=ens_skill_mult,
                all_band_skill=all_band_ens_skill,
                icon_eps_cycle=ic_cyc,
                icon_eps_cycle_offsets_c=icon_eps_cycle_offsets_c,
            )
            self.w_prior[i] = adj_p
            for j, fam in enumerate(NGR.FAMILIES):
                if fam in adj_m:
                    self.m[i, j], self.s[i, j] = adj_m[fam]
                    self.has[i, j] = True
            self.lapse_rad[i] = NGR.compute_cloudy_lapse_rad_scalar(
                station_id=self.stations[i],
                rad_eff=float(self.rad[i]),
                det_products_present=tuple((r.get("det") or {}).keys()),
                seated_families=tuple(adj_m.keys()),
                family_prior_weights=adj_p,
                dz_table=dz_table,
                station_mae=station_mae,
                fleet_mae=fleet_mae,
            )

            # Decoupled pure Layer-1 single-system ensemble linear pool baseline
            raw_pool = r.get("pure_pool") or r.get("fallback")
            if raw_pool is not None:
                arr_p = np.maximum(np.asarray(raw_pool, float), NGR.FLOOR)
                self.fb[i, :k] = arr_p / float(arr_p.sum())
            else:
                w_act = np.where(self.has[i], self.w_prior[i], 0.0)
                w_act = w_act / max(float(w_act.sum()), 1e-9)
                pq = np.zeros(k)
                for j in range(nf):
                    if self.has[i, j]:
                        zl = np.where(np.isfinite(self.tlo[i, :k]), (self.tlo[i, :k] - self.m[i, j]) / max(self.s[i, j], 0.35), -np.inf)
                        zh = np.where(np.isfinite(self.thi[i, :k]), (self.thi[i, :k] - self.m[i, j]) / max(self.s[i, j], 0.35), np.inf)
                        pq += w_act[j] * np.clip(ndtr(zh) - ndtr(zl), 0.0, None)
                pq = np.maximum(pq, NGR.FLOOR)
                self.fb[i, :k] = pq / float(pq.sum())

    def predict(self, theta, *, copula_calibrator: Mapping[str, list[float]] | None = None):
        cal_use = self.copula_calibrator if copula_calibrator is None else copula_calibrator
        return NGR.predict_batch(
            theta, m=self.m, s=self.s, has=self.has, F=self.F, Z=self.Z, L=self.L,
            rad=self.rad, tlo=self.tlo, thi=self.thi, mask=self.mask,
            w_prior=self.w_prior, rad_prior=self.rad_prior,
            dedicated_mask=self.ded_mask, dedicated_bw=self.ded_bw,
            dedicated_bc=self.ded_bc, dedicated_c0=self.ded_c0,
            dedicated_sd_mult=self.ded_sd_mult,
            sd_det=self.sd_det, is_f=self.is_f,
            station_sd_mult=self.station_sd_mult,
            bands=self.bands, copula_calibrator=cal_use,
            cld_lat=self.cld_lat,
            peak_off_noon=self.peak_off_noon, log_wind=self.log_wind,
            lapse_rad=self.lapse_rad,
        )[0]

    def predict_with_cdfs(self, theta):
        return NGR.predict_batch(
            theta, m=self.m, s=self.s, has=self.has, F=self.F, Z=self.Z, L=self.L,
            rad=self.rad, tlo=self.tlo, thi=self.thi, mask=self.mask,
            w_prior=self.w_prior, rad_prior=self.rad_prior,
            dedicated_mask=self.ded_mask, dedicated_bw=self.ded_bw,
            dedicated_bc=self.ded_bc, dedicated_c0=self.ded_c0,
            dedicated_sd_mult=self.ded_sd_mult,
            sd_det=self.sd_det, is_f=self.is_f,
            station_sd_mult=self.station_sd_mult,
            bands=self.bands, copula_calibrator=None, return_cdfs=True,
            cld_lat=self.cld_lat,
            peak_off_noon=self.peak_off_noon, log_wind=self.log_wind,
            lapse_rad=self.lapse_rad,
        )

    def loss_and_grad(self, theta, *, reg_l2: float | tuple[float, ...] = NGR.THETA_REG_VEC, base_x0: np.ndarray | None = None):
        return NGR.logscore_and_grad(
            theta, m=self.m, s=self.s, has=self.has, F=self.F, Z=self.Z, L=self.L, rad=self.rad,
            tlo=self.tlo, thi=self.thi, mask=self.mask, win=self.win, w_prior=self.w_prior,
            rad_prior=self.rad_prior, dedicated_mask=self.ded_mask, dedicated_bw=self.ded_bw,
            dedicated_bc=self.ded_bc, dedicated_c0=self.ded_c0, dedicated_sd_mult=self.ded_sd_mult,
            sd_det=self.sd_det, is_f=self.is_f, station_sd_mult=self.station_sd_mult,
            reg_l2=reg_l2, base_x0=base_x0, cld_lat=self.cld_lat,
            peak_off_noon=self.peak_off_noon, log_wind=self.log_wind,
            lapse_rad=self.lapse_rad,
        )

    def scores(self, q) -> dict[str, np.ndarray]:
        idx = np.arange(len(q))
        o = np.zeros_like(q)
        o[idx, self.win] = 1.0
        return {
            "logscore": -np.log(q[idx, self.win]),
            "brier": ((q - o) ** 2).sum(1),
            "crps": ((np.cumsum(q, 1) - np.cumsum(o, 1)) ** 2 * self.mask).sum(1),
        }


def fit_theta(batch: Batch, warm=None, *, maxiter: int | None = None) -> np.ndarray:
    base_x0 = NGR.initial_theta()
    x0 = base_x0.copy() if warm is None else np.asarray(warm, float)
    iters = (180 if warm is None else 35) if maxiter is None else int(maxiter)
    bounds = NGR.THETA_BOUNDS[: len(x0)] if len(x0) <= len(NGR.THETA_BOUNDS) else None
    res = minimize(
        lambda t: batch.loss_and_grad(t, reg_l2=NGR.THETA_REG_VEC[: len(t)], base_x0=base_x0[: len(t)]),
        x0, jac=True, method="L-BFGS-B", bounds=bounds, options={"maxiter": iters, "ftol": 1e-8},
    )
    return res.x


def fit_station_sd_mult(batch: Batch, theta: np.ndarray, ref_day: date) -> tuple[dict[str, float], np.ndarray]:
    """Causal (< ref_day, prefix-only in training) non-basin 46-station EB residual volatility multiplier."""
    if len(batch.records) < 40:
        return {}, np.ones(len(batch.records), float)
    th_no_fl = np.asarray(theta, float).copy()
    if len(th_no_fl) > NGR.SD_FLOOR_IDX:
        th_no_fl[NGR.SD_FLOOR_IDX] = 0.0
    _q, mu_t, sd_t = NGR.predict_batch(
        th_no_fl, m=batch.m, s=batch.s, has=batch.has, F=batch.F, Z=batch.Z, L=batch.L,
        rad=batch.rad, tlo=batch.tlo, thi=batch.thi, mask=batch.mask,
        w_prior=batch.w_prior, rad_prior=batch.rad_prior,
        dedicated_mask=batch.ded_mask, dedicated_bw=batch.ded_bw,
        dedicated_bc=batch.ded_bc, dedicated_c0=batch.ded_c0,
        dedicated_sd_mult=batch.ded_sd_mult,
        sd_det=batch.sd_det, is_f=batch.is_f,
        cld_lat=batch.cld_lat,
        peak_off_noon=batch.peak_off_noon, log_wind=batch.log_wind,
        lapse_rad=batch.lapse_rad,
    )
    df_v = NGR.theta_df(th_no_fl) or 10.0
    # Clipped Student-t unit second moment E[clip(T_df, -4.5, 4.5)^2] via deterministic quantile grid
    u_grid = np.linspace(0.001, 0.999, 999)
    from scipy.special import stdtrit  # noqa: PLC0415
    tz2 = float(np.mean(np.clip(stdtrit(df_v, u_grid), -4.5, 4.5) ** 2))
    ro = ref_day.toordinal()
    dec = 0.5 ** (1.0 / 35.0)
    do = np.array([date.fromisoformat(str(r["day"])).toordinal() for r in batch.records], int)
    wa = dec ** np.maximum(0, ro - do)
    y_c = np.array([float(r["y_c"]) for r in batch.records], float)
    z2r = (np.clip((y_c - mu_t) / np.maximum(sd_t, 0.25), -4.5, 4.5) ** 2) / max(tz2, 0.5)

    st_rows: dict[str, list[int]] = defaultdict(list)
    grp_items: dict[tuple[bool, str], list[tuple[float, float]]] = defaultdict(list)
    for i, st in enumerate(batch.stations):
        if batch.ded_mask[i]:
            continue
        st_rows[st].append(i)
        grp_items[(bool(batch.is_f[i] > 0.5), archetype_of(st))].append((float(z2r[i]), float(wa[i])))
    gp_map: dict[tuple[bool, str], float] = {}
    for g, it in grp_items.items():
        vs = np.array([x[0] for x in it], float)
        ws = np.array([x[1] for x in it], float)
        wss = float(ws.sum())
        ne = (wss * wss) / max(float((ws * ws).sum()), 1e-9)
        gp_map[g] = 1.0 + (ne / (ne + 65.0)) * (float((ws * vs).sum() / wss) - 1.0)

    sm_map: dict[str, float] = {}
    tr_m = np.ones(len(batch.records), float)
    for st, idxs in sorted(st_rows.items()):
        ia = np.array(idxs, int)
        gp = gp_map.get((bool(batch.is_f[ia[0]] > 0.5), archetype_of(st)), 1.0)
        vs, ws, d_sub = z2r[ia], wa[ia], do[ia]
        wss = float(ws.sum())
        ne = (wss * wss) / max(float((ws * ws).sum()), 1e-9)
        vst = gp + (ne / (ne + 40.0)) * (float((ws * vs).sum() / wss) - gp)
        sm_map[st] = round(float(math.sqrt(np.clip(vst, 0.84, 1.32))), 5)

        ord_t = np.argsort(d_sub, kind="mergesort")
        vs_o, ws_o, do_o = vs[ord_t], ws[ord_t], d_sub[ord_t]
        c_ws, c_w2, c_wv = np.cumsum(ws_o), np.cumsum(ws_o * ws_o), np.cumsum(ws_o * vs_o)
        first_pos = np.searchsorted(do_o, do_o, side="left")
        for k_p, orig_row in enumerate(ia[ord_t]):
            fp = int(first_pos[k_p])
            if fp < 5:
                tr_m[orig_row] = float(math.sqrt(np.clip(gp, 0.84, 1.32)))
            else:
                w_p, w2_p, wv_p = float(c_ws[fp - 1]), float(c_w2[fp - 1]), float(c_wv[fp - 1])
                nep = (w_p * w_p) / max(w2_p, 1e-9)
                vp = gp + (nep / (nep + 40.0)) * ((wv_p / w_p) - gp)
                tr_m[orig_row] = float(math.sqrt(np.clip(vp, 0.84, 1.32)))
    return sm_map, tr_m


class SmoothUnitCopulaCalibrator:
    """Fast strictly causal (< ref_day) 4-param Smooth Monotone Gaussian-Copula CDF Recalibrator (C vs F units)."""

    def __init__(self, half_life_days: float = 40.0, rel_weight: float = 6.0, *, exact_kernel_grad: bool = False):
        self.rows: list[tuple[Any, ...]] = []
        self.half_life = half_life_days
        self.rel_weight = rel_weight
        self.exact_kernel_grad = bool(exact_kernel_grad)
        self._warm: dict[str, np.ndarray] = {}
        self._last_ord = -999999
        self._last_max_eod_ts: float | None = None
        self._cached: dict[str, list[float]] = {}

    def add_batch(
        self,
        day: str,
        batch: Batch,
        clo: np.ndarray,
        chi: np.ndarray,
        *,
        eod_ts_by_row: Sequence[float] | None = None,
    ) -> None:
        d_ord = date.fromisoformat(day).toordinal()
        for i in range(len(batch.records)):
            k = int(batch.mask[i].sum())
            eod_i = float(eod_ts_by_row[i]) if (eod_ts_by_row is not None and i < len(eod_ts_by_row)) else None
            self.rows.append((
                d_ord, bool(batch.is_f[i] > 0.5),
                clo[i, :k].copy(), chi[i, :k].copy(),
                int(batch.win[i]), bool(batch.ded_mask[i]),
                eod_i,
            ))

    def _fit_sub(self, sub: list[tuple], ref_ord: int, prior_p: np.ndarray, x_init: np.ndarray, *, reg_strength: float) -> np.ndarray:
        n = len(sub)
        if n < 60:
            return prior_p.copy()
        Km = max(len(x[2]) for x in sub)
        ULO, UHI = np.zeros((n, Km)), np.ones((n, Km))
        M = np.zeros((n, Km), bool)
        O = np.zeros((n, Km))
        W = np.array([x[4] for x in sub], int)
        ords = np.array([x[0] for x in sub], int)
        dec = 0.5 ** (1.0 / self.half_life)
        rw = dec ** np.maximum(0, ref_ord - ords)
        rw = rw / float(rw.sum())
        for i, x in enumerate(sub):
            k = len(x[2])
            ULO[i, :k], UHI[i, :k], M[i, :k], O[i, x[4]] = x[2], x[3], True, 1.0
        idx = np.arange(n)

        p1_lo, n0_lo = ULO >= (1.0 - 1e-12), ULO <= 1e-12
        m_lo = ~(p1_lo | n0_lo) & M
        ZLO, SLO, LLO = np.zeros((n, Km)), np.zeros((n, Km)), np.zeros((n, Km))
        if np.any(m_lo):
            zl = ndtri(np.clip(ULO[m_lo], 1e-12, 1.0 - 1e-12))
            r2l = 1.0 + 0.25 * zl * zl
            ZLO[m_lo], SLO[m_lo], LLO[m_lo] = zl, zl / np.sqrt(r2l), np.log(r2l)

        p1_hi, n0_hi = UHI >= (1.0 - 1e-12), UHI <= 1e-12
        m_hi = ~(p1_hi | n0_hi) & M
        ZHI, SHI, LHI = np.zeros((n, Km)), np.zeros((n, Km)), np.zeros((n, Km))
        if np.any(m_hi):
            zh = ndtri(np.clip(UHI[m_hi], 1e-12, 1.0 - 1e-12))
            r2h = 1.0 + 0.25 * zh * zh
            ZHI[m_hi], SHI[m_hi], LHI[m_hi] = zh, zh / np.sqrt(r2h), np.log(r2h)

        centers = np.array([0.008, 0.022, 0.05, 0.095, 0.16, 0.25, 0.36, 0.48, 0.62])
        widths = np.array([0.010, 0.016, 0.025, 0.038, 0.052, 0.068, 0.080, 0.090, 0.110])
        RW_M = np.where(M, rw[:, None], 0.0)[M]
        RW_M_SUM = float(RW_M.sum())
        OF = O[M]
        rw_rel = self.rel_weight

        def obj_and_grad(p: np.ndarray) -> tuple[float, np.ndarray]:
            al, lb, ga, de = float(p[0]), float(p[1]), float(p[2]), float(p[3])
            be = math.exp(lb)
            clo = np.where(p1_lo, 1.0, 0.0)
            phi_lo = np.zeros((n, Km))
            if np.any(m_lo):
                zt_lo = al + be * ZLO[m_lo] + ga * SLO[m_lo] + de * LLO[m_lo]
                clo[m_lo] = ndtr(zt_lo)
                phi_lo[m_lo] = INV_SQRT_2PI * np.exp(-0.5 * zt_lo * zt_lo)
            chi = np.where(p1_hi, 1.0, 0.0)
            phi_hi = np.zeros((n, Km))
            if np.any(m_hi):
                zt_hi = al + be * ZHI[m_hi] + ga * SHI[m_hi] + de * LHI[m_hi]
                chi[m_hi] = ndtr(zt_hi)
                phi_hi[m_hi] = INV_SQRT_2PI * np.exp(-0.5 * zt_hi * zt_hi)

            diff_c = chi - clo
            rq = np.where(M, np.maximum(diff_c, 0.0), 0.0)
            fl = np.where(M, np.maximum(rq, NGR.FLOOR), 0.0)
            rs = fl.sum(1, keepdims=True)
            q = fl / rs
            nll = float(-np.sum(rw * np.log(q[idx, W])))
            brier_res = np.where(M, q - O, 0.0)
            brier = float(np.sum(rw * (brier_res ** 2).sum(1)))

            g_q = 0.30 * rw[:, None] * brier_res
            g_q[idx, W] -= rw / q[idx, W]
            rel = 0.0
            if rw_rel > 0.0:
                qf = q[M]
                d_fo = qf - OF
                diff_mat = (qf[:, None] - centers[None, :]) / widths[None, :]
                kw_mat = RW_M[:, None] * np.exp(-0.5 * (diff_mat ** 2))
                ks_vec = kw_mat.sum(0)
                vk = ks_vec > 1e-5
                g_qf = np.zeros_like(qf)
                if np.any(vk):
                    bias_vec = (kw_mat[:, vk] * d_fo[:, None]).sum(0) / ks_vec[vk]
                    rel += float(np.sum((ks_vec[vk] / RW_M_SUM) * (bias_vec ** 2)))
                    if self.exact_kernel_grad:
                        # Exact derivative of sum_c (N_c^2 / S_c) / RW_M_SUM wrt q_i, including dk_ic/dq_i:
                        diff_vk = diff_mat[:, vk] / widths[None, vk]
                        coef = (
                            2.0 * bias_vec[None, :]
                            - diff_vk * (2.0 * d_fo[:, None] * bias_vec[None, :] - (bias_vec[None, :] ** 2))
                        ) / RW_M_SUM
                        g_qf += (kw_mat[:, vk] * coef).sum(1)
                    else:
                        g_qf += kw_mat[:, vk] @ (2.0 * bias_vec / RW_M_SUM)
                arg_m = q.argmax(1)
                mb = float(np.dot(rw, q[idx, arg_m] - (arg_m == W).astype(float)))
                rel += 0.5 * (mb * mb)
                g_q[idx, arg_m] += rw_rel * mb * rw
                g_q_rel = np.zeros_like(q)
                g_q_rel[M] = rw_rel * g_qf
                g_q += g_q_rel

            dot_gq = (g_q * q).sum(1, keepdims=True)
            g_fl = np.where(M, (g_q - dot_gq) / rs, 0.0)
            g_raw = np.where(M & (diff_c > NGR.FLOOR), g_fl, 0.0)
            d_hi, d_lo = g_raw * phi_hi, -g_raw * phi_lo
            grad = np.array([
                float((d_hi + d_lo).sum()),
                float((be * (d_hi * ZHI + d_lo * ZLO)).sum()),
                float((d_hi * SHI + d_lo * SLO).sum()),
                float((d_hi * LHI + d_lo * LLO).sum()),
            ], float)
            d_p = p - prior_p
            return nll + 0.15 * brier + rw_rel * rel + reg_strength * float(np.dot(d_p, d_p)), grad + 2.0 * reg_strength * d_p

        bounds = [(-0.35, 0.35), (-0.30, 0.30), (-0.22, 0.22), (-0.22, 0.22)]
        res = minimize(obj_and_grad, x_init, jac=True, method="L-BFGS-B", bounds=bounds, options={"maxiter": 28, "ftol": 1e-8})
        return res.x.copy()

    def fit_as_of(
        self,
        ref_day: date,
        *,
        force: bool = False,
        max_eod_ts: float | None = None,
    ) -> dict[str, list[float]]:
        ref_ord = ref_day.toordinal()
        if max_eod_ts is None:
            past = [x for x in self.rows if (ref_ord - 75) <= x[0] < ref_ord and not x[5]]
        else:
            past = [
                x for x in self.rows
                if (ref_ord - 75) <= x[0] < ref_ord
                and not x[5]
                and (len(x) < 7 or x[6] is None or float(x[6]) <= max_eod_ts)
            ]
        n_days = len({x[0] for x in past})
        if n_days < 14:
            return {}
        if (
            not force
            and max_eod_ts is None
            and self._last_max_eod_ts is None
            and (ref_ord - self._last_ord < 5)
            and self._cached
        ):
            return self._cached
        zero = np.zeros(4, float)
        pg = self._fit_sub(past, ref_ord, zero, self._warm.get("glob", zero), reg_strength=0.14)
        self._warm["glob"] = pg
        out: dict[str, list[float]] = {}
        for uf, u_key in ((False, "C"), (True, "F")):
            sub_u = [x for x in past if x[1] == uf]
            pu = self._fit_sub(sub_u, ref_ord, pg, self._warm.get(u_key, pg), reg_strength=0.28)
            self._warm[u_key] = pu
            out[u_key] = [round(float(v), 6) for v in pu]
        self._last_ord = ref_ord
        self._last_max_eod_ts = max_eod_ts
        self._cached = out
        return out


def _boot(per_day: dict[str, list[float]]) -> tuple[float, float]:
    days = sorted(per_day)
    sums = np.array([sum(per_day[d]) for d in days])
    cnts = np.array([len(per_day[d]) for d in days])
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    picks = rng.integers(0, len(days), (BOOTSTRAP_DRAWS, len(days)))
    stats = sums[picks].sum(1) / cnts[picks].sum(1)
    return float(np.percentile(stats, 2.5)), float(np.percentile(stats, 97.5))


DEDICATED_DET_HISTORY_DAYS = 120
DET_HIST_CACHE_PATH = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_det_history_cache_v1.json"


def load_dedicated_det_history(
    conn: sqlite3.Connection,
    *,
    until_day: date,
    stations: list[str] | set[str] | tuple[str, ...] | None = None,
    cache_path: Path | None = DET_HIST_CACHE_PATH,
    preloaded_zones: Mapping[str, str] | None = None,
    preloaded_truths: Mapping[tuple[str, str], float] | None = None,
) -> dict[str, list[tuple[date, float, dict[str, float]]]]:
    """Load 120-day settled deterministic history (incl. GFS_SFLUX) across target stations with incremental JSON cache."""
    from bayes_basket_target import listing_forecast_f as LF  # noqa: PLC0415
    from bayes_basket_target.deterministic_forecast_family import feature_at, global_roster  # noqa: PLC0415
    from bayes_basket_target.regional_point_lane import SYSTEM_IDS  # noqa: PLC0415

    if preloaded_zones is not None:
        zones = dict(preloaded_zones)
    else:
        try:
            zones = {st: tz for st, _lat, _lon, tz in global_roster(conn)}
        except Exception:  # noqa: BLE001
            return {}
    target_stations = sorted({str(s).upper() for s in (stations if stations is not None else zones)})
    if not target_stations:
        return {}
    since = until_day - timedelta(days=DEDICATED_DET_HISTORY_DAYS)
    if preloaded_truths is not None:
        truths = dict(preloaded_truths)
    else:
        try:
            truths = LF.formal_truths(conn, since=since, until=until_day)
        except Exception:  # noqa: BLE001
            return {}

    cached_by_st: dict[str, dict[str, tuple[float, dict[str, float]]]] = defaultdict(dict)
    if cache_path is not None and cache_path.exists():
        try:
            raw_doc = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(raw_doc, dict) and raw_doc.get("schema") == "p0_ngr_det_history_cache_v1":
                for st_k, items in (raw_doc.get("stations") or {}).items():
                    if isinstance(items, list):
                        st_u = str(st_k).upper()
                        for ds, tr_v, dm in items:
                            if since.isoformat() <= str(ds) <= until_day.isoformat() and isinstance(dm, dict):
                                cleaned_dm = {
                                    str(p): float(v)
                                    for p, v in dm.items()
                                    if not NGR._product_retired_for_station(str(p), st_u)
                                }
                                cached_by_st[st_u][str(ds)] = (float(tr_v), cleaned_dm)
        except Exception:  # noqa: BLE001
            cached_by_st.clear()

    prod_sids = sorted({SYSTEM_IDS[p] for p in (*NGR.ALL_DET_PRODUCTS, "GFS_SFLUX") if p in SYSTEM_IDS})
    inv_sid = {SYSTEM_IDS[p]: p for p in (*NGR.ALL_DET_PRODUCTS, "GFS_SFLUX") if p in SYSTEM_IDS}
    dirty = False
    out: dict[str, list[tuple[date, float, dict[str, float]]]] = {}

    truths_by_st: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for (s_id, ds), tr in sorted(truths.items()):
        truths_by_st[str(s_id).upper()].append((str(ds), float(tr)))

    for st in target_stations:
        tz = zones.get(st)
        if not tz:
            continue
        st_cache = cached_by_st[st]
        st_rows: list[tuple[date, float, dict[str, float]]] = []
        for ds, tr in truths_by_st.get(st, ()):
            hit = st_cache.get(ds)
            if hit is not None and abs(hit[0] - tr) < 1e-4:
                st_rows.append((date.fromisoformat(ds), tr, hit[1]))
                continue
            d = date.fromisoformat(ds)
            as_of = f"{(d - timedelta(days=1)).isoformat()}T12:00:00Z"
            try:
                feats = feature_at(
                    conn, station_id=st, event_date=ds, as_of_utc=as_of,
                    settlement_timezone=tz, systems=prod_sids,
                )
            except Exception:  # noqa: BLE001
                continue
            det_m = {inv_sid[k]: round(float(v["day_max_c"]), 3) for k, v in feats.items() if k in inv_sid}
            if det_m:
                st_cache[ds] = (tr, det_m)
                st_rows.append((d, tr, det_m))
                dirty = True
        if st_rows:
            out[st] = st_rows

    if dirty and cache_path is not None:
        try:
            serial = {
                "schema": "p0_ngr_det_history_cache_v1",
                "stations": {
                    st_k: [[ds, round(tv, 4), dm] for ds, (tv, dm) in sorted(dmap.items())]
                    for st_k, dmap in sorted(cached_by_st.items()) if dmap
                },
            }
            _write(cache_path, serial)
        except Exception:  # noqa: BLE001
            pass
    return out


def fit_dedicated_station_params(
    train_records: list[dict],
    theta: np.ndarray,
    bias: Mapping[str, float],
    *,
    station_bias: Mapping[str, Mapping[str, list[float]]] | None,
    terrain_table: Mapping[str, Any] | None,
    station_mae: Mapping[str, Mapping[str, float]] | None,
    fleet_mae: Mapping[str, float] | None,
    station_rad_prior: Mapping[str, float] | None,
    rad_prior_store: ThreeYearRadPriorStore | None,
    ref_day: date,
    det_band_offset: Mapping[str, Mapping[str, float]] | None = None,
    sflux_stations: list[str] | set[str] | None = None,
    inv_mae_power: float = NGR.DET_INV_MAE_POWER,
    ens_band_offset: Mapping[str, Mapping[str, float]] | None = None,
    ens_skill_mult: Mapping[str, Mapping[str, float]] | None = None,
    icon_eps_cycle_offsets_c: Mapping[str, float] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build strictly causal (< ref_day) dedicated basin sided-radiation overrides (ZUUU + causal 2yr basin gate)."""
    if rad_prior_store is None:
        return {}
    df_val = NGR.theta_df(theta) or 10.0
    t_var = df_val / max(df_val - 2.0, 1.0)
    nf = len(NGR.FAMILIES)
    rw_g = float(theta[nf + 7]) if len(theta) > nf + 8 else 0.0
    rc_g = float(theta[nf + 8]) if len(theta) > nf + 8 else 0.0
    ar_g = float(theta[nf + 10]) if len(theta) > nf + 10 else 0.0
    target_stations = rad_prior_store.basin_dedicated_stations_as_of(ref_day)
    out: dict[str, dict[str, Any]] = {}
    for st in target_stations:
        sided = rad_prior_store.sided_as_of(ref_day, st)
        if sided is None:
            continue
        is_anchor = st in NGR.DEDICATED_SIDED_STATIONS
        if is_anchor:
            by_d: dict[str, dict] = {}
            for r in train_records:
                if r.get("station") == st and str(r["day"]) < ref_day.isoformat():
                    d = str(r["day"])
                    if d not in by_d or float(r["hours"]) < float(by_d[d]["hours"]):
                        by_d[d] = r
            sd_mult = 1.0
            if len(by_d) >= 5:
                b_st = Batch(
                    list(by_d.values()), bias, station_bias=station_bias, terrain_table=terrain_table,
                    station_mae=station_mae, fleet_mae=fleet_mae, station_rad_prior=station_rad_prior,
                    station_dedicated={st: {**sided, "sd_mult": 1.0}},
                    det_band_offset=det_band_offset, sflux_stations=sflux_stations,
                    inv_mae_power=inv_mae_power,
                    ens_band_offset=ens_band_offset, ens_skill_mult=ens_skill_mult,
                    icon_eps_cycle_offsets_c=icon_eps_cycle_offsets_c,
                )
                if len(b_st.records) >= 5:
                    th_sym = np.asarray(theta, float).copy()
                    if len(th_sym) > NGR.SD_FLOOR_IDX:
                        th_sym[NGR.SD_FLOOR_IDX] = 0.0
                    _q, mu_st, sd_st = NGR.predict_batch(
                        th_sym, m=b_st.m, s=b_st.s, has=b_st.has, F=b_st.F, Z=b_st.Z, L=b_st.L,
                        rad=b_st.rad, tlo=b_st.tlo, thi=b_st.thi, mask=b_st.mask,
                        w_prior=b_st.w_prior, rad_prior=b_st.rad_prior,
                        dedicated_mask=b_st.ded_mask, dedicated_bw=b_st.ded_bw,
                        dedicated_bc=b_st.ded_bc, dedicated_c0=b_st.ded_c0,
                        sd_det=b_st.sd_det, is_f=b_st.is_f,
                        cld_lat=b_st.cld_lat,
                        peak_off_noon=b_st.peak_off_noon, log_wind=b_st.log_wind,
                        lapse_rad=b_st.lapse_rad,
                    )
                    y_arr = np.array([float(r["y_c"]) for r in b_st.records], float)
                    errs = np.clip(y_arr - mu_st, -6.0, 6.0)
                    z2_vals = (errs / np.maximum(sd_st, 0.2)) ** 2 / t_var
                    w_s = len(z2_vals) / (len(z2_vals) + 15.0)
                    sd_mult = math.sqrt(max(0.7, min(1.8, 1.0 + w_s * (float(np.mean(z2_vals)) - 1.0))))
            out[st] = {**sided, "sd_mult": round(float(sd_mult), 5)}
        else:
            sided_seas = rad_prior_store.sided_seasonal_as_of(ref_day, st) or sided
            rp = float((station_rad_prior or {}).get(st, 0.0))
            v9_w = rw_g + ar_g * rp
            v9_c = rc_g + ar_g * rp
            sc = NGR.BASIN_DEDICATED_RAD_SCALE
            out[st] = {
                "bw": round(float(sc * sided_seas["bw"] + (1.0 - sc) * v9_w), 5),
                "bc": round(max(float(sc * sided_seas["bc"] + (1.0 - sc) * v9_c), 0.0), 5),
                "c0": round(float(sc * sided_seas["c0"]), 5),
                "sd_mult": 1.0,
            }
    return out


def walk_forward(
    records: list[dict],
    *,
    terrain_table: Mapping[str, Any] | None = None,
    rad_prior_store: ThreeYearRadPriorStore | None = None,
    dedicated_det_history: Mapping[str, list[tuple[date, float, dict[str, float]]]] | None = None,
    return_copula_for_day: date | None = None,
) -> dict | tuple[dict, dict[str, list[float]]]:
    """Strict causal (< day) walk-forward scored against decoupled pure Layer-1 single-system ensemble pool."""

    ls_det_idx = build_aligned_long_short_det_index(dedicated_det_history, records, terrain_table)
    days = sorted({r["day"] for r in records})
    per: dict[str, dict[str, list[float]]] = {k: {} for k in ("logscore", "brier", "crps")}
    bands: dict[str, list[float]] = {}
    warm = None
    copula = SmoothUnitCopulaCalibrator(half_life_days=40.0, rel_weight=6.0)

    for day in days:
        test_raw = [r for r in records if r["day"] == day and r["decision_at_utc"] >= NGR.SCORE_FROM_DECISION_UTC]
        train_raw = [r for r in records if r["day"] < day]
        if not test_raw or len({r["day"] for r in train_raw}) < MIN_TRAIN_DAYS:
            continue
        ref_d = date.fromisoformat(day)
        aux_base = fit_v9_aux_stats(train_raw, ref_day=ref_d, terrain_table=terrain_table)
        ls_over = query_long_short_det_as_of(ls_det_idx, ref_d, aux_base["det_band_offset"], aux_base)
        aux = {**aux_base, **ls_over}
        bias, st_bias, st_mae, fl_mae = aux["bias"], aux["station_bias"], aux["station_mae"], aux["fleet_mae"]
        train, test, ens_bo, ens_sk = with_wn3_family(train_raw, test_raw, aux, ref_d)
        rad_prior = rad_prior_store.as_of(ref_d) if rad_prior_store is not None else {}
        icon_cyc_off = fit_icon_eps_cycle_offsets(train, ref_d)

        b_tr0 = Batch(
            train, bias, station_bias=st_bias, terrain_table=terrain_table,
            station_mae=st_mae, fleet_mae=fl_mae, station_rad_prior=rad_prior,
            loo_lookup=aux["loo_lookup"],
            det_band_offset=aux["det_band_offset"], sflux_stations=aux["sflux_stations"],
            inv_mae_power=NGR.DET_INV_MAE_POWER,
            ens_band_offset=ens_bo, ens_skill_mult=ens_sk,
            icon_eps_cycle_offsets_c=icon_cyc_off,
        )
        if not b_tr0.records:
            continue
        ref_th = NGR.initial_theta() if warm is None else warm
        st_sd_map, tr_sd_arr = fit_station_sd_mult(b_tr0, ref_th, ref_d)
        b_tr0.station_sd_mult = tr_sd_arr
        warm = fit_theta(b_tr0, warm)
        if st_sd_map == {}:
            st_sd_map, _ = fit_station_sd_mult(b_tr0, warm, ref_d)

        st_ded = fit_dedicated_station_params(
            train, warm, bias, station_bias=st_bias, terrain_table=terrain_table,
            station_mae=st_mae, fleet_mae=fl_mae, station_rad_prior=rad_prior,
            rad_prior_store=rad_prior_store, ref_day=ref_d,
            det_band_offset=aux["det_band_offset"], sflux_stations=aux["sflux_stations"],
            inv_mae_power=NGR.DET_INV_MAE_POWER,
            ens_band_offset=ens_bo, ens_skill_mult=ens_sk,
            icon_eps_cycle_offsets_c=icon_cyc_off,
        )
        copula_params = copula.fit_as_of(ref_d)
        bt = Batch(
            test, bias, station_bias=st_bias, terrain_table=terrain_table,
            station_mae=st_mae, fleet_mae=fl_mae, station_rad_prior=rad_prior,
            station_dedicated=st_ded,
            det_band_offset=aux["det_band_offset"], sflux_stations=aux["sflux_stations"],
            inv_mae_power=NGR.DET_INV_MAE_POWER,
            ens_band_offset=ens_bo, ens_skill_mult=ens_sk,
            station_sd_mult=st_sd_map,
            copula_calibrator=copula_params,
            icon_eps_cycle_offsets_c=icon_cyc_off,
        )
        if not bt.records:
            continue
        _q_raw, _mu, _sd, clo_raw, chi_raw = bt.predict_with_cdfs(warm)
        q_pred = bt.predict(warm, copula_calibrator=copula_params)
        copula.add_batch(day, bt, clo_raw, chi_raw)

        s_ngr, s_fb = bt.scores(q_pred), bt.scores(bt.fb)
        for k in per:
            per[k][day] = list(s_ngr[k] - s_fb[k])
        for r, d in zip(bt.records, s_ngr["logscore"] - s_fb["logscore"]):
            bands.setdefault(r["band"], []).append(float(d))

    out: dict = {
        "n_days": len(per["logscore"]),
        "n": sum(len(v) for v in per["logscore"].values()),
        "baseline": "pure_single_system_ensemble_pool",
    }
    if not out["n"]:
        out["verdict"] = "INSUFFICIENT"
        return (out, {}) if return_copula_for_day is not None else out
    for k, by_day in per.items():
        allv = [x for v in by_day.values() for x in v]
        lo, hi = _boot(by_day)
        out[k] = {"delta": round(float(np.mean(allv)), 5), "ci": [round(lo, 5), round(hi, 5)]}
    out["days_better"] = sum(1 for v in per["logscore"].values() if np.mean(v) < 0)
    out["by_band"] = {b: {"n": len(v), "delta_logscore": round(float(np.mean(v)), 5)} for b, v in sorted(bands.items())}
    ls = out["logscore"]
    if out["n_days"] < NGR.VERDICT_MIN_EVENT_DAYS:
        out["verdict"] = "INSUFFICIENT"
    elif ls["ci"][1] < 0 and out["crps"]["ci"][0] <= 0 and out["brier"]["ci"][0] <= 0:
        out["verdict"] = "PASS"
    else:
        out["verdict"] = "REFUSED"
    if return_copula_for_day is not None:
        return out, copula.fit_as_of(return_copula_for_day, force=True)
    return out


_V16_PUBLISH_LAG_H: Mapping[str, float] = {
    "ECMWF": 7.0,
    "ECMWF_AIFS": 7.0,
    "NOAA_GEFS": 4.0,
    "NOAA_AIGEFS": 4.0,
    "DWD_ICON_EPS": 4.0,
    "ECCC_GEM": 4.0,
}


def _apply_v16_surgical_s3b_and_full_day_guard(
    records: list[dict],
    *,
    db: Path,
    start: str,
    end: str,
    zones: Mapping[str, str],
    soft_cap_c: float = NGR.HALF_BUCKET_LLSHIFT_SOFT_CAP_C,
) -> tuple[list[dict], dict[str, int]]:
    """Apply P0 v16 surgical S3b 0.40 C soft-cap + full-day (``<= local 00:00``) guard in memory.

    Reads SSOT strictly read-only (``?mode=ro``, ``PRAGMA query_only=ON``) via covering index
    ``calibration_native_member_skill_idx`` and never mutates the shared v15 records cache.
    """

    if not records:
        return [], {}
    canon_fams = tuple(NGR.NATIVE_ENSEMBLE_FAMILIES)
    sys_by_fam = {f: NGR.ENSEMBLE_TERRAIN_SYSTEM_BY_FAMILY[f] for f in canon_fams}
    fam_by_sys = {sid: f for f, sid in sys_by_fam.items()}
    sids = tuple(sys_by_fam.values())
    start_iso = f"{start}T00:00:00Z"

    sys_art_idx: dict[tuple[str, str, str, str], tuple[list[str], list[tuple[str, dict[str, Any]]]]] = {}
    fd_runs: dict[tuple[str, str, str], list[tuple[str, str, str, float, float]]] = defaultdict(list)

    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=120)
    conn.execute("PRAGMA query_only=ON")
    try:
        # 1. Load causal single-system calibration artifacts (tiny projection -> low RAM)
        raw_arts: dict[tuple[str, str, str, str], list[tuple[str, str, dict[str, Any]]]] = defaultdict(list)
        marks = ",".join("?" for _ in sids)
        for esid, st, lb, rc, vf, vu, bp_json in conn.execute(
            f"SELECT ensemble_system_id, station_id, lead_bucket, run_cycle, "
            f"valid_from_utc, valid_until_utc, bias_parameters_json "
            f"FROM calibration_native_ensemble_system_artifact "
            f"WHERE ensemble_system_id IN ({marks}) AND valid_until_utc >= ?",
            (*sids, start_iso),
        ):
            try:
                bp_full = json.loads(bp_json) if bp_json else None
            except (TypeError, ValueError):
                continue
            if not isinstance(bp_full, dict):
                continue
            bp_slim: dict[str, Any] = {
                "correction_form": bp_full.get("correction_form") or "constant",
                "bias_c": float(bp_full.get("bias_c") or 0.0),
                "logloss_shift_c": float(bp_full.get("logloss_shift_c") or 0.0),
            }
            if bp_full.get("correction_form") == OOS.BIAS_CORRECTION_FORM:
                bp_slim["bias_bin_cuts_c"] = list(bp_full.get("bias_bin_cuts_c") or ())
                bp_slim["bias_bin_shifts_c"] = list(bp_full.get("bias_bin_shifts_c") or ())
            raw_arts[(str(esid), str(st).upper(), str(lb), str(rc))].append((str(vf), str(vu), bp_slim))
        for k_art, items in raw_arts.items():
            items.sort(key=lambda x: x[0])
            sys_art_idx[k_art] = ([x[0] for x in items], [(x[1], x[2]) for x in items])
        del raw_arts

        # 2. Load full-day (native_run_init_utc <= local 00:00) member moments via covering index
        for sid in sids:
            fam = fam_by_sys[sid]
            lag_h = _V16_PUBLISH_LAG_H.get(fam, 4.0)
            tp_row = conn.execute(
                "SELECT transport_provider_id FROM calibration_native_ensemble_historical_member_run "
                "WHERE ensemble_system_id=? LIMIT 1",
                (sid,),
            ).fetchone()
            if not tp_row or not tp_row[0]:
                continue
            tp_id = str(tp_row[0])
            try:
                cur = conn.execute(
                    "SELECT station_id, target_local_date, native_run_init_utc, run_cycle, "
                    "AVG(raw_tmax_c), AVG(raw_tmax_c * raw_tmax_c), COUNT(*) "
                    "FROM calibration_native_ensemble_historical_member_run "
                    "INDEXED BY calibration_native_member_skill_idx "
                    "WHERE ensemble_system_id=? AND transport_provider_id=? AND qc_status='ACCEPTED' "
                    "AND target_local_date>=? AND target_local_date<=? "
                    "GROUP BY station_id, target_local_date, native_run_init_utc, run_cycle",
                    (sid, tp_id, start, end),
                )
            except sqlite3.OperationalError:
                cur = conn.execute(
                    "SELECT station_id, target_local_date, native_run_init_utc, run_cycle, "
                    "AVG(raw_tmax_c), AVG(raw_tmax_c * raw_tmax_c), COUNT(*) "
                    "FROM calibration_native_ensemble_historical_member_run "
                    "WHERE ensemble_system_id=? AND qc_status='ACCEPTED' "
                    "AND target_local_date>=? AND target_local_date<=? "
                    "GROUP BY station_id, target_local_date, native_run_init_utc, run_cycle",
                    (sid, start, end),
                )
            for st_r, d_r, ri_u, rc_r, m1, m2, cnt in cur:
                if not cnt or int(cnt) < 5 or m1 is None or m2 is None or not ri_u:
                    continue
                st_u = str(st_r).upper()
                d_s = str(d_r)
                tz_s = zones.get(st_u) or zones.get(str(st_r)) or "UTC"
                if not NGR.is_full_day_ensemble_run(str(ri_u), d_s, tz_s):
                    continue
                try:
                    ri_dt = datetime.fromisoformat(str(ri_u).replace("Z", "+00:00")).astimezone(timezone.utc)
                except ValueError:
                    continue
                eff_k = (ri_dt + timedelta(hours=lag_h)).strftime("%Y-%m-%dT%H:%M:%SZ")
                mean_v = float(m1)
                var_v = max(0.0, float(m2) - mean_v * mean_v)
                sd_v = max(0.25, math.sqrt(var_v))
                fd_runs[(st_u, d_s, fam)].append((eff_k, str(ri_u), str(rc_r), mean_v, sd_v))
        # Backfill `s3b_soft_cap_applied_c` for cached post-cutover (>= 2026-12-23) envelopes so live
        # `v16`/`v17` envelopes that already applied `half_bucket_llshift_soft_cap_c` in SSOT are NEVER
        # double-subtracted a second time.
        try:
            for r_chk in records:
                if "s3b_soft_cap_applied_c" in r_chk:
                    continue
                d_chk = str(r_chk.get("day") or "")
                if d_chk < "2026-12-23":
                    r_chk["s3b_soft_cap_applied_c"] = 0.0
                    continue
                row_cap = conn.execute(
                    "SELECT json_extract(lineage_json,'$.p0_ngr_json') FROM basket_probability_envelope"
                    " WHERE station_id=? AND event_date=? AND decision_at_utc=? AND state='COMMITTED' AND +stage='P0' LIMIT 1",
                    (str(r_chk.get("station") or "").upper(), d_chk, str(r_chk.get("decision_at_utc") or "")),
                ).fetchone()
                ngr_chk = _json(row_cap[0], {}) if (row_cap and row_cap[0]) else {}
                cap_v = ngr_chk.get("half_bucket_llshift_soft_cap_c")
                r_chk["s3b_soft_cap_applied_c"] = (
                    round(float(cap_v), 4)
                    if isinstance(cap_v, (int, float)) and not isinstance(cap_v, bool) and float(cap_v) > 0.0
                    else 0.0
                )
        except sqlite3.Error:
            pass
    finally:
        conn.close()

    for k_fd in fd_runs:
        fd_runs[k_fd].sort(key=lambda x: x[0])

    def _lookup_bp(esid: str, st_u: str, lb: str, rc: str, dec_u: str) -> dict[str, Any] | None:
        entry = sys_art_idx.get((esid, st_u, lb, rc))
        if entry is None:
            return None
        vfs, payloads = entry
        idx = bisect_right(vfs, dec_u) - 1
        while idx >= 0:
            vu, bp = payloads[idx]
            if vu > dec_u:
                return bp
            idx -= 1
        return None

    n_native_kept = 0
    n_postmid_replaced = 0
    n_ll_capped = 0
    n_fallback = 0
    out_records: list[dict] = []

    for r in records:
        st_u = str(r["station"]).upper()
        day_s = str(r["day"])
        dec_u = str(r["decision_at_utc"])
        tz_s = zones.get(st_u) or zones.get(str(r["station"])) or "UTC"
        ds_dt = NGR.local_day_start_utc(day_s, tz_s)
        try:
            dec_dt = datetime.fromisoformat(dec_u.replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            dec_dt = None
        is_post_mid_dec = bool(ds_dt is not None and dec_dt is not None and dec_dt > ds_dt)

        m_out: dict[str, list[float]] = {}
        s3b_capped_out: dict[str, float] = {}
        for fam, mv in (r.get("moments") or {}).items():
            orig_mu, orig_sd = float(mv[0]), float(mv[1])
            if fam not in sys_by_fam or ds_dt is None:
                m_out[fam] = [round(orig_mu, 4), round(orig_sd, 4)]
                continue
            cand = fd_runs.get((st_u, day_s, fam))
            best_run = None
            if cand:
                for row_fd in cand:
                    if row_fd[0] <= dec_u:
                        if best_run is None or row_fd[1] >= best_run[1]:
                            best_run = row_fd
                    else:
                        break
            if best_run is None:
                m_out[fam] = [round(orig_mu, 4), round(orig_sd, 4)]
                n_fallback += 1
                continue
            _eff_k, ri_u, rc_s, rm_raw, rsd_raw = best_run
            ri_dt = datetime.fromisoformat(ri_u.replace("Z", "+00:00")).astimezone(timezone.utc)
            lh = (ds_dt - ri_dt).total_seconds() / 3600.0
            lb = "h00_12" if lh < 12.0 else ("h12_24" if lh < 24.0 else ("h24_48" if lh < 48.0 else "h48_plus"))
            bp = _lookup_bp(sys_by_fam[fam], st_u, lb, rc_s, dec_u)
            if bp is None:
                m_out[fam] = [round(orig_mu, 4), round(orig_sd, 4)]
                n_fallback += 1
                continue
            b_served = OOS._resolved_bias_c(rm_raw, bp)
            ll_shift = float(bp.get("logloss_shift_c") or 0.0)
            if abs(ll_shift) > soft_cap_c:
                n_ll_capped += 1
            s3b_capped = NGR.soft_cap_llshift_c(ll_shift, cap_c=soft_cap_c)
            s3b_capped_out[fam] = round(float(s3b_capped), 4)
            dcap = s3b_capped - ll_shift
            mu_fd = rm_raw + b_served
            sd_v = orig_sd
            already_soft_capped = float(r.get("s3b_soft_cap_applied_c") or 0.0) > 1e-6
            if already_soft_capped:
                # Live `compile_native_ensemble_p0` (`>= v16`) already applied both full-day replacement
                # and `soft_cap_llshift_c` to `orig_mu`; applying `dcap` again would double-subtract!
                mu_v = orig_mu
                n_native_kept += 1
            elif is_post_mid_dec and (orig_mu < mu_fd - 1.5 or (orig_sd < 0.45 and abs(orig_mu - mu_fd) > 1.5)):
                mu_v = mu_fd + dcap
                if orig_sd < 0.45:
                    sd_v = max(orig_sd, rsd_raw)
                n_postmid_replaced += 1
            else:
                mu_v = orig_mu + dcap
                n_native_kept += 1
            m_out[fam] = [round(mu_v, 4), round(sd_v, 4)]
        nr = dict(r)
        nr["moments"] = m_out
        nr["_s3b_capped_by_fam"] = s3b_capped_out
        out_records.append(nr)

    del sys_art_idx, fd_runs
    gc.collect()
    return out_records, {
        "s3b_fullday_entries_applied": n_native_kept + n_postmid_replaced,
        "s3b_native_fullday_softcapped": n_native_kept,
        "s3b_postmid_cliff_replaced": n_postmid_replaced,
        "ll_shift_gt_soft_cap_count": n_ll_capped,
        "s3b_fallback_entries": n_fallback,
    }


def fit(
    db: Path,
    *,
    now: datetime,
    stations: list[str] | None,
    days: int,
    v16: bool = True,
    v17: bool = True,
    write_ledger: bool = True,
    ledger_out_path: Path | None = None,
    write_records_cache: bool = True,
) -> dict:
    if v17:
        v16 = True
    from bayes_basket_target import listing_forecast_f as LF  # noqa: PLC0415
    from bayes_basket_target.deterministic_forecast_family import global_roster  # noqa: PLC0415
    from bayes_basket_target.regional_point_store import HOT_REGIONAL_POINT_DB, attach_regional_point_store  # noqa: PLC0415
    from scripts.ssot_cold_offload import PRODUCTION_SSOT  # noqa: PLC0415

    started = time.time()
    today = now.astimezone(timezone.utc).date()
    until_d = today - timedelta(days=1)
    start, end = (today - timedelta(days=days)).isoformat(), until_d.isoformat()
    terrain_table = NGR.load_terrain_table()
    rad_prior_store = ThreeYearRadPriorStore(terrain_table)

    is_prod_db = False
    try:
        is_prod_db = db.resolve() == PRODUCTION_SSOT.resolve()
    except OSError:
        is_prod_db = False
    min_keep_day = (today - timedelta(days=RECORDS_CACHE_RETENTION_DAYS)).isoformat()
    rec_cache = _load_records_cache(RECORDS_CACHE_PATH if is_prod_db else None, min_keep_day=min_keep_day)

    # Phase 1: Hot SSD SSOT read only (<1s; closes immediately so hot SSOT WAL is never pinned across cold HDD I/O).
    hot_conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=120)
    hot_conn.execute("PRAGMA query_only=ON")
    try:
        hot_pop_days = _hot_populated_days(hot_conn, start=start, end=end)
        roster, truth_by_st, picks_by_sd, missing_sds = _collect_hot_truth_and_picks(
            hot_conn, start=start, end=end, stations=stations, cached_sds=rec_cache,
        )
        try:
            zones = {st: tz for st, _lat, _lon, tz in global_roster(hot_conn)}
        except Exception:  # noqa: BLE001
            zones = {}
        try:
            hist_truths = LF.formal_truths(
                hot_conn, since=until_d - timedelta(days=DEDICATED_DET_HISTORY_DAYS), until=until_d,
            )
        except Exception:  # noqa: BLE001
            hist_truths = {}
        cloud_by_sd, wind_by_sd, lat_map = _load_forward_physics_and_lats(hot_conn, start=start, end=end)
    finally:
        hot_conn.close()

    # Phase 2: Standalone cold envelope DB read ONLY for uncached offloaded days (0 IOPS in daily steady state).
    missing_cold_by_day: dict[str, set[str]] = defaultdict(set)
    for st_m, day_m in missing_sds:
        if day_m not in hot_pop_days:
            missing_cold_by_day[day_m].add(st_m)
    cold_env_path = _resolve_cold_envelope_path(db=db, missing_cold_days=set(missing_cold_by_day))
    cold_attached = bool(cold_env_path is not None or any(d not in hot_pop_days for st_t in truth_by_st.values() for d in st_t))
    if cold_env_path is not None:
        cold_conn = sqlite3.connect(f"file:{cold_env_path}?mode=ro", uri=True, timeout=120)
        cold_conn.execute("PRAGMA query_only=ON")
        try:
            _merge_cold_picks(cold_conn, missing_cold_by_day, picks_by_sd)
        finally:
            cold_conn.close()

    # Phase 3: Standalone regional/deterministic point sidecar SSD read (isolated from hot SSOT WAL).
    if is_prod_db and HOT_REGIONAL_POINT_DB.is_file() and not HOT_REGIONAL_POINT_DB.is_symlink():
        reg_conn = sqlite3.connect(f"file:{HOT_REGIONAL_POINT_DB}?mode=ro", uri=True, timeout=120)
        reg_conn.execute("PRAGMA query_only=ON")
    else:
        reg_conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=120)
        attach_regional_point_store(reg_conn, read_only=True)
        reg_conn.execute("PRAGMA query_only=ON")
    try:
        missing_truth_by_st: dict[str, dict[str, float]] = {}
        for st_m, day_m in missing_sds:
            if st_m in truth_by_st and day_m in truth_by_st[st_m]:
                missing_truth_by_st.setdefault(st_m, {})[day_m] = truth_by_st[st_m][day_m]
        fresh_records, fresh_counts = _materialize_records_from_picks(
            reg_conn, roster=roster, truth_by_st=missing_truth_by_st, picks_by_sd=picks_by_sd,
        )
        all_det_hist = load_dedicated_det_history(
            reg_conn, until_day=until_d, stations=stations,
            preloaded_zones=zones, preloaded_truths=hist_truths,
        )
    finally:
        reg_conn.close()

    _attach_asof_cloud_lat(fresh_records, cloud_by_sd, lat_map, terrain_table, wind_by_sd=wind_by_sd)
    cache_dirty = False
    if is_prod_db:
        if fresh_records:
            by_new_sd: dict[str, list[dict]] = defaultdict(list)
            for rec in fresh_records:
                by_new_sd[f"{rec['station']}|{rec['day']}"].append(rec)
            for key_sd, rlist in by_new_sd.items():
                st_k, d_k = key_sd.split("|", 1)
                rec_cache[key_sd] = {"y_c": float(truth_by_st[st_k][d_k]), "records": rlist}
            cache_dirty = True

    records: list[dict] = []
    cached_sd_hits = 0
    cached_rec_hits = 0
    for station in roster:
        st_truth = truth_by_st.get(station) or {}
        for day in sorted(st_truth):
            if (station, day) in missing_sds:
                continue
            hit = rec_cache.get(f"{station}|{day}")
            if hit and hit.get("records"):
                if _attach_asof_cloud_lat(hit["records"], cloud_by_sd, lat_map, terrain_table, wind_by_sd=wind_by_sd):
                    cache_dirty = True
                cached_sd_hits += 1
                cached_rec_hits += len(hit["records"])
                records.extend(hit["records"])
    if is_prod_db and cache_dirty and write_records_cache and stations is None:
        try:
            _write(RECORDS_CACHE_PATH, {"schema": "p0_ngr_records_cache_v1", "station_days": rec_cache})
        except Exception:  # noqa: BLE001
            pass
    records.extend(fresh_records)
    records.sort(key=lambda r: (str(r["station"]), str(r["day"]), str(r["decision_at_utc"])))
    v16_transform_counts: dict[str, int] | None = None
    if v16:
        records, v16_transform_counts = _apply_v16_surgical_s3b_and_full_day_guard(
            records,
            db=db,
            start=start,
            end=end,
            zones=zones,
            soft_cap_c=NGR.HALF_BUCKET_LLSHIFT_SOFT_CAP_C,
        )
    counts = {
        "stations": len(truth_by_st),
        "station_days": fresh_counts["station_days"] + cached_sd_hits,
        "picked": fresh_counts["picked"] + cached_rec_hits,
        "no_systems": fresh_counts["no_systems"],
        "no_winner": fresh_counts["no_winner"],
        "cached_station_days": cached_sd_hits,
    }
    collected = time.time() - started

    ls_det_idx = build_aligned_long_short_det_index(all_det_hist, records, terrain_table)
    aux_base = fit_v9_aux_stats(records, ref_day=today, terrain_table=terrain_table)
    ls_over = query_long_short_det_as_of(ls_det_idx, today, aux_base["det_band_offset"], aux_base)
    aux = {**aux_base, **ls_over}
    # GOOGLE_WN3 seated on every record as training rows (LOO bias), like b_tr0.
    fit_records, _no_test, ens_band_offset, ens_skill_mult = with_wn3_family(records, [], aux, today)

    bias, station_bias = aux["bias"], aux["station_bias"]
    station_mae, fleet_mae = aux["station_mae"], aux["fleet_mae"]
    station_rad_prior = rad_prior_store.as_of(today)
    icon_cyc_off = fit_icon_eps_cycle_offsets(fit_records, today)

    batch0 = Batch(
        fit_records, bias, station_bias=station_bias, terrain_table=terrain_table,
        station_mae=station_mae, fleet_mae=fleet_mae, station_rad_prior=station_rad_prior,
        loo_lookup=aux["loo_lookup"],
        det_band_offset=aux["det_band_offset"], sflux_stations=aux["sflux_stations"],
        inv_mae_power=NGR.DET_INV_MAE_POWER,
        ens_band_offset=ens_band_offset, ens_skill_mult=ens_skill_mult,
        icon_eps_cycle_offsets_c=icon_cyc_off,
    )
    theta0 = fit_theta(batch0, maxiter=200)
    station_sd_mult, tr_sd_arr = fit_station_sd_mult(batch0, theta0, today)
    batch0.station_sd_mult = tr_sd_arr
    theta = fit_theta(batch0, theta0, maxiter=80)
    station_sd_mult, _ = fit_station_sd_mult(batch0, theta, today)

    station_dedicated = fit_dedicated_station_params(
        fit_records, theta, bias, station_bias=station_bias, terrain_table=terrain_table,
        station_mae=station_mae, fleet_mae=fleet_mae, station_rad_prior=station_rad_prior,
        rad_prior_store=rad_prior_store, ref_day=today,
        det_band_offset=aux["det_band_offset"], sflux_stations=aux["sflux_stations"],
        inv_mae_power=NGR.DET_INV_MAE_POWER,
        ens_band_offset=ens_band_offset, ens_skill_mult=ens_skill_mult,
        icon_eps_cycle_offsets_c=icon_cyc_off,
    )
    forward, copula_calibrator = walk_forward(
        records, terrain_table=terrain_table, rad_prior_store=rad_prior_store,
        dedicated_det_history=all_det_hist, return_copula_for_day=today,
    )
    df_val = NGR.theta_df(theta)
    theta_rounded = [round(float(t), 6) for t in theta]
    ens_station_mae = {k: dict(v) for k, v in (aux.get("ens_station_mae") or {}).items()}
    ens_fleet_mae = dict(aux.get("ens_fleet_mae") or {})
    if NGR.WN3_FAMILY in NGR.FAMILIES:
        if NGR.WN3_FAMILY not in ens_station_mae and NGR.WN3_PRODUCT in station_mae:
            ens_station_mae[NGR.WN3_FAMILY] = dict(station_mae[NGR.WN3_PRODUCT])
        if NGR.WN3_FAMILY not in ens_fleet_mae and NGR.WN3_PRODUCT in fleet_mae:
            ens_fleet_mae[NGR.WN3_FAMILY] = round(float(fleet_mae[NGR.WN3_PRODUCT]), 4)

    payload_out: dict[str, Any] = {
        "schema": NGR.FIT_SCHEMA_V17 if v17 else (NGR.FIT_SCHEMA_V16 if v16 else NGR.FIT_SCHEMA),
        "schema_version": NGR.RULE_VERSION_V17 if v17 else (NGR.RULE_VERSION_V16 if v16 else NGR.RULE_VERSION),
        "rule": NGR.RULE_VERSION_V17 if v17 else (NGR.RULE_VERSION_V16 if v16 else NGR.RULE_VERSION),
        "fitted_at_utc": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window": [start, end], "families": list(NGR.FAMILIES),
        "det_products": list(NGR.DET_PRODUCTS), "regional_products": list(NGR.REGIONAL_PRODUCTS),
        "theta_dim": len(theta_rounded),
        "theta_names": list(NGR.THETA_NAMES),
        "theta_named": {nm: val for nm, val in zip(NGR.THETA_NAMES, theta_rounded)},
        "theta": theta_rounded, "df": None if df_val is None else round(df_val, 3),
        "icon_eps_cycle_offsets_c": icon_cyc_off,
        "terrain_schema": str((terrain_table or {}).get("schema") or ""),
        "bias": bias, "station_bias": station_bias,
        "station_mae": station_mae, "fleet_mae": fleet_mae,
        "inv_mae_power": NGR.DET_INV_MAE_POWER,
        "det_band_offset": aux["det_band_offset"],
        "sflux_stations": aux["sflux_stations"],
        "ens_band_offset": ens_band_offset,
        "ens_skill_mult": ens_skill_mult,
        "ens_station_mae": ens_station_mae,
        "ens_fleet_mae": ens_fleet_mae,
        "all_band_ens_skill": True,
        "station_rad_prior": station_rad_prior,
        "station_sd_mult": station_sd_mult,
        "copula_calibrator": copula_calibrator,
        "station_dedicated": station_dedicated,
        "terrain_loaded": terrain_table is not None,
        "cold_history_attached": cold_attached,
        "n_records": len(batch0.records), "n_days": len({r["day"] for r in batch0.records}),
        "score_from_decision_utc": NGR.SCORE_FROM_DECISION_UTC, "walk_forward": forward,
        "counts": counts, "elapsed_seconds": {"collect": round(collected, 1), "total": round(time.time() - started, 1)},
    }
    if v16:
        payload_out["half_bucket_llshift_soft_cap_c"] = NGR.HALF_BUCKET_LLSHIFT_SOFT_CAP_C
        payload_out["full_day_ensemble_guard"] = True
        payload_out["arm04_curve_rule"] = P5_CURVE.ARM04_CURVE_RULE
        payload_out["v16_transform_counts"] = v16_transform_counts or {}
    if v17:
        from bayes_basket_target import p0_analog_shift as PAS  # noqa: PLC0415

        t_led = time.time()
        led_lo_iso = (today - timedelta(days=145)).isoformat()
        older_raw: list[dict] = []
        if is_prod_db and rec_cache:
            for key_sd, sd_entry in rec_cache.items():
                if not isinstance(sd_entry, Mapping):
                    continue
                rlist_c = sd_entry.get("records")
                if not isinstance(rlist_c, list) or not rlist_c:
                    continue
                st_c, d_c = (str(key_sd).split("|", 1) if "|" in str(key_sd) else (str(rlist_c[0].get("station") or ""), str(rlist_c[0].get("day") or "")))
                if led_lo_iso <= d_c < start:
                    yc_v = sd_entry.get("y_c")
                    for r_old in rlist_c:
                        if isinstance(r_old, Mapping):
                            rc_copy = dict(r_old)
                            if rc_copy.get("y_c") is None and yc_v is not None:
                                rc_copy["y_c"] = float(yc_v)
                            older_raw.append(rc_copy)
        older_v16: list[dict] = []
        if older_raw:
            older_raw.sort(key=lambda r: (str(r["station"]), str(r["day"]), str(r["decision_at_utc"])))
            older_end_iso = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
            older_v16, _ = _apply_v16_surgical_s3b_and_full_day_guard(
                older_raw,
                db=db,
                start=led_lo_iso,
                end=older_end_iso,
                zones=zones,
                soft_cap_c=NGR.HALF_BUCKET_LLSHIFT_SOFT_CAP_C,
            )
        preloaded_sdays: dict[str, dict[str, Any]] | None = None
        combined_led_recs = older_v16 + list(records)
        if combined_led_recs:
            preloaded_sdays = {}
            for r_v16 in combined_led_recs:
                k_sd = f"{r_v16['station']}|{r_v16['day']}"
                blk = preloaded_sdays.get(k_sd)
                if blk is None:
                    blk = {"y_c": r_v16.get("y_c"), "records": []}
                    preloaded_sdays[k_sd] = blk
                elif blk.get("y_c") is None and r_v16.get("y_c") is not None:
                    blk["y_c"] = r_v16.get("y_c")
                blk["records"].append(r_v16)
        ledger = PAS.build_daily_analog_ledger_v17_4_ro(
            static_base_path=NGR.STATIC_BASE_PATH_V17,
            archive_db_path=NGR._DEFAULT_ARCHIVE_DB_PATH,
            regional_db_path=HOT_REGIONAL_POINT_DB,
            records_cache_path=RECORDS_CACHE_PATH,
            fit_v16_payload=payload_out,
            ref_day=today.isoformat(),
            tz_by_station=zones,
            terrain_table=terrain_table,
            ssot_db_path=DB,
            preloaded_station_days=preloaded_sdays,
        )
        target_ledger_path = ledger_out_path if ledger_out_path is not None else NGR.ANALOG_LEDGER_PATH_V17
        if write_ledger and (stations is None or ledger_out_path is not None):
            _write(target_ledger_path, ledger)
        payload_out["analog_ledger_path"] = str(target_ledger_path)
        payload_out["v17_analog_shift"] = {
            "variant": PAS.VARIANT_V17_8,
            "hyperparams": dict(PAS.DEFAULT_V17_4_HYPERPARAMS),
            "b3a_hyperparams": dict(PAS.DEFAULT_V17_5_B3A_HYPERPARAMS),
            "ortho_hyperparams": dict(PAS.DEFAULT_V17_7_ORTHO_HYPERPARAMS),
            "static_base_path": str(NGR.STATIC_BASE_PATH_V17),
            "static_base_sha256": str(ledger["static_base_sha256"]),
            "analog_ledger_path": str(target_ledger_path),
            "analog_ledger_sha256": str(ledger["content_sha256"]),
            "analog_ledger_ref_day": str(ledger["ref_day"]),
            "analog_ledger_station_count": int(ledger["station_count"]),
            "ledger_build_seconds": round(time.time() - t_led, 2),
        }
    return payload_out


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".p0_ngr_fit_", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, indent=1, sort_keys=True)
    os.replace(tmp, path)


P0_DAILY_FIT_ARCHIVE_DIR = Path("/Users/xiong/weather_hot/cache/p0_daily_fit_archive")
P0_COMMITTED_RECEIPTS_DB = Path("/Users/xiong/weather_hot/cache/p0_committed_receipts_90d.sqlite")
P0_DAILY_FIT_RETENTION_DAYS = 180
P0_COMMITTED_RECEIPTS_RETENTION_DAYS = 100


def archive_daily_p0_artifacts_and_committed_receipts(
    *,
    fit_payload: Mapping[str, Any] | None = None,
    fit_path: Path | None = None,
    ledger_path: Path | None = None,
    ssot_db: Path = DB,
    archive_dir: Path = P0_DAILY_FIT_ARCHIVE_DIR,
    receipts_db: Path = P0_COMMITTED_RECEIPTS_DB,
    lookback_days: int = 16,
    min_day_rows: int = 150,
) -> dict[str, Any]:
    """Archive immutable date-stamped P0 fit + ledger `.json.gz` snapshots & harvest hot SSOT
    committed morning `P0` receipts (`far`, `near`, `lt12`, `morn0730`) into a lightweight
    90-day SSD sidecar immune to `ssot_cold_offload_sweep.sh`.
    """
    import gzip  # noqa: PLC0415

    eff_fit_path = fit_path or NGR.FIT_ARTIFACT_PATH_V17
    if fit_payload is None and eff_fit_path.is_file():
        fit_payload = json.loads(eff_fit_path.read_text(encoding="utf-8"))
    eff_led_path = ledger_path or NGR.ANALOG_LEDGER_PATH_V17

    archived_files: list[str] = []
    ref_day_str = ""
    if isinstance(fit_payload, Mapping):
        v17_meta = fit_payload.get("v17_analog_shift") if isinstance(fit_payload.get("v17_analog_shift"), Mapping) else {}
        ref_day_str = str((v17_meta or {}).get("analog_ledger_ref_day") or "").strip()
        if not ref_day_str:
            win = fit_payload.get("window")
            if isinstance(win, (list, tuple)) and len(win) >= 2 and win[1]:
                ref_day_str = (date.fromisoformat(str(win[1])) + timedelta(days=1)).isoformat()
        if not ref_day_str:
            ref_day_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        archive_dir.mkdir(parents=True, exist_ok=True)
        fit_gz = archive_dir / f"p0_fit_v17_{ref_day_str}.json.gz"
        should_write_fit_gz = not fit_gz.is_file()
        if not should_write_fit_gz:
            try:
                with gzip.open(fit_gz, "rt", encoding="utf-8") as gzf_old:
                    old_fit_doc = json.load(gzf_old)
                old_n_rec = int((old_fit_doc or {}).get("n_records") or 0)
                new_n_rec = int(fit_payload.get("n_records") or 0)
                if new_n_rec > old_n_rec:
                    should_write_fit_gz = True
            except Exception:  # noqa: BLE001
                should_write_fit_gz = True
        if should_write_fit_gz:
            tmp_fgz = fit_gz.with_suffix(".gz.tmp")
            with gzip.open(tmp_fgz, "wt", encoding="utf-8") as gzf:
                json.dump(fit_payload, gzf, sort_keys=True, separators=(",", ":"))
            os.replace(tmp_fgz, fit_gz)
        archived_files.append(str(fit_gz))

        if eff_led_path.is_file():
            led_doc = json.loads(eff_led_path.read_text(encoding="utf-8"))
            led_ref = str(led_doc.get("ref_day") or ref_day_str)
            led_gz = archive_dir / f"p0_ledger_v17_{led_ref}.json.gz"
            should_write_led_gz = not led_gz.is_file() or should_write_fit_gz
            if not should_write_led_gz:
                try:
                    with gzip.open(led_gz, "rt", encoding="utf-8") as gzl_old:
                        old_led_doc = json.load(gzl_old)
                    if int(led_doc.get("station_count") or 0) > int((old_led_doc or {}).get("station_count") or 0):
                        should_write_led_gz = True
                except Exception:  # noqa: BLE001
                    should_write_led_gz = True
            if should_write_led_gz:
                tmp_lgz = led_gz.with_suffix(".gz.tmp")
                with gzip.open(tmp_lgz, "wt", encoding="utf-8") as gzl:
                    json.dump(led_doc, gzl, sort_keys=True, separators=(",", ":"))
                os.replace(tmp_lgz, led_gz)
            archived_files.append(str(led_gz))

        # Prune fit/ledger snapshots older than retention window
        try:
            cut_iso = (date.fromisoformat(ref_day_str) - timedelta(days=P0_DAILY_FIT_RETENTION_DAYS)).isoformat()
            for p_old in archive_dir.glob("p0_*_v17_*.json.gz"):
                stem_d = p_old.name.split("_v17_", 1)[-1].split(".json.gz", 1)[0]
                if len(stem_d) == 10 and stem_d < cut_iso:
                    p_old.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass

    # Harvest hot SSOT committed P0 receipts (`far`, `near`, `lt12`, `morn0730`) before cold offload!
    n_upserted = 0
    hot_days_harvested: list[str] = []
    if ssot_db.is_file():
        receipts_db.parent.mkdir(parents=True, exist_ok=True)
        today_u = datetime.now(timezone.utc).date()
        start_h = (today_u - timedelta(days=max(3, int(lookback_days)))).isoformat()
        end_h = (today_u + timedelta(days=3)).isoformat()

        rcon = sqlite3.connect(str(receipts_db), timeout=10.0)
        try:
            rcon.execute("PRAGMA journal_mode=WAL")
            rcon.execute("PRAGMA busy_timeout=5000")
            rcon.execute(
                """
                CREATE TABLE IF NOT EXISTS p0_committed_morning_receipts (
                    station_id TEXT NOT NULL,
                    event_date TEXT NOT NULL,
                    band_slot TEXT NOT NULL,
                    decision_at_utc TEXT NOT NULL,
                    settlement_timezone TEXT NOT NULL,
                    hours_to_settlement REAL NOT NULL,
                    bucket_ordinals_json TEXT NOT NULL,
                    bucket_intervals_c_json TEXT NOT NULL,
                    probabilities_json TEXT NOT NULL,
                    p0_ngr_json TEXT NOT NULL,
                    harvested_at_utc TEXT NOT NULL,
                    PRIMARY KEY (station_id, event_date, band_slot)
                ) WITHOUT ROWID
                """
            )
            rcon.execute(
                "CREATE INDEX IF NOT EXISTS idx_p0_comm_rcpt_day ON p0_committed_morning_receipts(event_date)"
            )
            already_days = {
                str(d_r): int(cnt_r)
                for d_r, cnt_r in rcon.execute(
                    "SELECT event_date, COUNT(*) FROM p0_committed_morning_receipts WHERE event_date >= ? GROUP BY event_date",
                    (start_h,),
                )
            }

            scon = sqlite3.connect(f"file:{ssot_db}?mode=ro", uri=True, timeout=15.0)
            scon.execute("PRAGMA query_only=ON")
            try:
                if int(min_day_rows) == 150:
                    pop_days = sorted(_hot_populated_days(scon, start=start_h, end=end_h))
                else:
                    pop_days = sorted(
                        str(r[0])
                        for r in scon.execute(
                            "SELECT event_date FROM basket_probability_envelope"
                            " WHERE +stage='P0' AND state='COMMITTED' AND event_date>=? AND event_date<=?"
                            " GROUP BY event_date HAVING COUNT(*) >= ?",
                            (start_h, end_h, max(1, int(min_day_rows))),
                        )
                    )
                target_days = [d_p for d_p in pop_days if already_days.get(d_p, 0) < 160 or d_p >= (today_u - timedelta(days=2)).isoformat()]
                has_pub_idx = any(
                    str(r[1]) == "basket_probability_envelope_publisher_scope_idx"
                    for r in scon.execute("PRAGMA index_list(basket_probability_envelope)").fetchall()
                )
                idx_clause = " INDEXED BY basket_probability_envelope_publisher_scope_idx" if has_pub_idx else ""
                hdr_sql = (
                    "SELECT rowid, station_id, decision_at_utc, settlement_timezone"
                    f" FROM basket_probability_envelope{idx_clause}"
                    " WHERE state='COMMITTED' AND event_date=? AND stage='P0'"
                )
                row_sql = (
                    "SELECT bucket_ordinals_json, probabilities_json,"
                    " json_extract(lineage_json, '$.bucket_intervals_c_json'),"
                    " json_extract(lineage_json, '$.p0_ngr_json')"
                    " FROM basket_probability_envelope WHERE rowid=?"
                )
                now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                batch_rows: list[tuple[Any, ...]] = []
                for d_p in target_days:
                    best_band: dict[tuple[str, str], tuple[str, float, int, str]] = {}
                    best_m0730: dict[str, tuple[float, str, int, str]] = {}
                    for rid, st_raw, dec_u, tz_s in scon.execute(hdr_sql, (d_p,)):
                        st_u = str(st_raw or "").strip().upper()
                        if not st_u or not dec_u or not tz_s:
                            continue
                        try:
                            hrs = float(hours_to_settlement(event_date=d_p, settlement_timezone=str(tz_s), as_of_utc=str(dec_u)))
                        except Exception:  # noqa: BLE001
                            continue
                        bd = _band(hrs)
                        if bd in ("far", "near", "lt12"):
                            kb = (st_u, bd)
                            prev_b = best_band.get(kb)
                            if prev_b is None or str(dec_u) < prev_b[0]:
                                best_band[kb] = (str(dec_u), hrs, int(rid), str(tz_s))
                        if 16.5 - 1e-6 <= hrs <= 20.5:
                            prev_m = best_m0730.get(st_u)
                            if prev_m is None or hrs < prev_m[0]:
                                best_m0730[st_u] = (hrs, str(dec_u), int(rid), str(tz_s))

                    chosen: list[tuple[str, str, str, float, int, str]] = [
                        (st_u, bd, dec_u, hrs, rid, tz_s)
                        for (st_u, bd), (dec_u, hrs, rid, tz_s) in sorted(best_band.items())
                    ]
                    for st_u, (hrs, dec_u, rid, tz_s) in sorted(best_m0730.items()):
                        chosen.append((st_u, "morn0730", dec_u, hrs, rid, tz_s))

                    for st_u, b_slot, dec_u, hrs, rid, tz_s in chosen:
                        prow = scon.execute(row_sql, (rid,)).fetchone()
                        if not prow or not prow[0] or not prow[1] or not prow[2] or not prow[3]:
                            continue
                        batch_rows.append((
                            st_u, d_p, b_slot, dec_u, tz_s, round(float(hrs), 4),
                            str(prow[0]), str(prow[2]), str(prow[1]), str(prow[3]), now_iso,
                        ))
                    if chosen:
                        hot_days_harvested.append(d_p)
                if batch_rows:
                    rcon.executemany(
                        """
                        INSERT OR REPLACE INTO p0_committed_morning_receipts (
                            station_id, event_date, band_slot, decision_at_utc, settlement_timezone,
                            hours_to_settlement, bucket_ordinals_json, bucket_intervals_c_json,
                            probabilities_json, p0_ngr_json, harvested_at_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        batch_rows,
                    )
                    n_upserted = len(batch_rows)
                prune_cut = (today_u - timedelta(days=P0_COMMITTED_RECEIPTS_RETENTION_DAYS)).isoformat()
                rcon.execute("DELETE FROM p0_committed_morning_receipts WHERE event_date < ?", (prune_cut,))
                rcon.commit()
            finally:
                scon.close()
        finally:
            rcon.close()

    return {
        "ref_day": ref_day_str,
        "archived_files": archived_files,
        "receipts_db": str(receipts_db),
        "hot_days_harvested": hot_days_harvested,
        "n_receipts_upserted": n_upserted,
    }


def _spawn_auto_panel_sync() -> bool:
    """Best-effort detached read-only refresh of the L2 eval panel chain after production P0 fit writes."""
    import subprocess  # noqa: PLC0415

    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("PM_DISABLE_AUTO_PANEL_SYNC") == "1":
        return False
    sweep = ROOT / "scripts" / "sync_l2_eval_panel_sweep.sh"
    if not sweep.is_file():
        return False
    log_path = Path("/Users/xiong/weather_hot/cache/auto_panel_sync.log")
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS"):
            env[k] = "1"
        with log_path.open("a", encoding="utf-8") as log_fh:
            subprocess.Popen(
                ["bash", str(sweep)],
                cwd=str(ROOT),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=log_fh,
                start_new_session=True,
                close_fds=True,
            )
        return True
    except OSError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DB)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--stations", default="")
    parser.add_argument("--days", type=int, default=WINDOW_DAYS)
    parser.add_argument("--v17", action="store_true", help="Fit unified 49-station P0 v17.8 (default active production pipeline)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-panel-sync", action="store_true", help="Skip detached auto L2 panel sync after production write")
    parser.add_argument("--archive-only", action="store_true", help="Archive current production P0 fit/ledger snapshot and harvest hot SSOT committed P0 receipts without refitting")
    args = parser.parse_args()
    if args.archive_only:
        res_arc = archive_daily_p0_artifacts_and_committed_receipts(ssot_db=args.db)
        print(json.dumps(res_arc, ensure_ascii=False, indent=2))
        return 0
    out_path: Path = args.out or NGR.FIT_ARTIFACT_PATH_V17
    stations = [s.strip().upper() for s in args.stations.split(",") if s.strip()] or None
    try:
        resolved_out = out_path.resolve()
        is_prod_out = resolved_out in (
            NGR.FIT_ARTIFACT_PATH.resolve(),
            NGR.FIT_ARTIFACT_PATH_V16.resolve(),
            NGR.FIT_ARTIFACT_PATH_V17.resolve(),
        )
    except OSError:
        is_prod_out = False
    if not args.dry_run and is_prod_out and stations is not None:
        raise SystemExit(
            "REFUSED_PARTIAL_STATION_PRODUCTION_OVERWRITE: pass --dry-run or --out <sandbox_path> when --stations subset is specified"
        )
    custom_ledger_out = (
        NGR.ANALOG_LEDGER_PATH_V17
        if is_prod_out
        else out_path.with_name(f"{out_path.stem}_analog_ledger.json")
    )
    payload = fit(
        args.db,
        now=datetime.now(timezone.utc),
        stations=stations,
        days=args.days,
        v16=True,
        v17=True,
        write_ledger=bool(not args.dry_run),
        ledger_out_path=custom_ledger_out,
        write_records_cache=bool(not args.dry_run and is_prod_out and stations is None),
    )
    wf = payload["walk_forward"]
    print(json.dumps({"schema": payload["schema"], "n_records": payload["n_records"], "n_days": payload["n_days"],
                      "df": payload["df"], "theta": dict(zip(NGR.THETA_NAMES, payload["theta"])),
                      "copula_calibrator": payload["copula_calibrator"],
                      "walk_forward": wf, "elapsed": payload["elapsed_seconds"]}, ensure_ascii=False))
    if not args.dry_run:
        _write(out_path, payload)
        print(f"wrote {out_path}")
        if is_prod_out and not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                arc_info = archive_daily_p0_artifacts_and_committed_receipts(
                    fit_payload=payload, fit_path=out_path, ledger_path=custom_ledger_out, ssot_db=args.db,
                )
                print(
                    f"archived daily P0 snapshot ({arc_info['ref_day']}) + "
                    f"upserted {arc_info['n_receipts_upserted']} hot P0 receipts"
                )
            except Exception as exc:  # noqa: BLE001
                print(f"warning: P0 snapshot/receipt archive skipped ({exc})")
        if is_prod_out and not args.no_panel_sync:
            if _spawn_auto_panel_sync():
                print("triggered detached read-only L2 eval panel auto-sync")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
