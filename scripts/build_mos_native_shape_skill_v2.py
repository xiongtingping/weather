#!/usr/bin/env python3
"""Build strictly-causal pre-eval diurnal-shape skill table `mos_native_shape_skill_v2.json`.

Computes EWMA-decayed, fleet-shrunk diurnal-shape MAE across all 12 `SHAPE_PRODUCTS_V3`
products (`SHAPE_PRODUCTS_V2 + ("WN3_0P05",)`, i.e. `GOOGLE_WN3_0P05_STAT_MEAN`) using
ONLY strictly pre-eval local dates (`< 2026-10-08`, ZERO overlap with `2026-10-08..2026-12-15`).

Strictly read-only on all SQLite databases (`?mode=ro`, `PRAGMA query_only=ON`).
Never touches `config/ui/mos_native_shape_skill_v1.json`.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any
from zoneinfo import ZoneInfo

for _ek in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_ek, "1")

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
HOT = Path("/Users/xiong/weather_hot")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target.contracts import content_sha256
from bayes_basket_target.mos_forecast_reference import hourly_axis
from bayes_basket_target.mos_native_shape import (
    DEFAULT_SKILL_PATH_V2,
    PROD_OF_SYS_V3,
    SHAPE_AGE_CAP_HOURS,
    SHAPE_AGE_DECAY_HOURS,
    SHAPE_MAE_FLOOR_C,
    SHAPE_PRODUCTS_V3,
    _parse_local_hourly_curve_meta,
)
from bayes_basket_target.regional_point_lane import SYSTEM_IDS, retired_cell_row
from bayes_basket_target.settlement_basis import report_settles

SSOT_DB = HOT / "bayes_basket_target_ssot.db"
ARCHIVE_DB = HOT / "archive.db"
REGIONAL_DB = HOT / "regional_point_runs.sqlite"

GLOBAL_PRIOR_PRODUCTS: tuple[str, ...] = (
    "IFS_HRES",
    "GFS_HOURLY",
    "GFS",
    "GDPS",
    "UKMO_GLOBAL",
    "ARPEGE",
)

_RMK_T_RE = re.compile(r"\bT([01])(\d{3})([01]\d{3})?\b")


def _ro_conn(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30.0)
    con.execute("PRAGMA query_only=ON")
    return con


def _parse_iso(ts: str) -> datetime:
    s = str(ts).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _safe_t0_ts(event_date: str, tz_name: str) -> float:
    try:
        return hourly_axis(event_date, tz_name)[0].timestamp()
    except Exception:
        d0 = date.fromisoformat(event_date)
        return datetime(d0.year, d0.month, d0.day, 0, 0, tzinfo=ZoneInfo(tz_name)).astimezone(timezone.utc).timestamp()


def _fast_obs_temp(raw_txt: str, reported_c: float | None) -> float | None:
    if " NIL" in raw_txt or " COR " in raw_txt:
        return None
    idx = raw_txt.find(" RMK ")
    if idx >= 0:
        m = _RMK_T_RE.search(raw_txt[idx:])
        if m:
            sign = -1.0 if m.group(1) == "1" else 1.0
            return sign * (int(m.group(2)) / 10.0)
    if reported_c is not None and math.isfinite(float(reported_c)):
        return float(reported_c)
    return None


def load_obs_shapes_49(
    archive_db: Path,
    tz_map: dict[str, str],
    d_lo: str,
    d_hi: str,
) -> dict[tuple[str, str], np.ndarray]:
    """Load daily observed hourly diurnal shapes `T_obs(h) - max(T_obs)` from archive.db AWC settling reports."""
    acon = _ro_conn(archive_db)
    u_lo = (date.fromisoformat(d_lo) - timedelta(days=2)).isoformat() + "T00:00:00"
    u_hi = (date.fromisoformat(d_hi) + timedelta(days=2)).isoformat() + "T00:00:00"

    by_st_day: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    for st in sorted(tz_map):
        tz_obj = ZoneInfo(tz_map[st])
        rows = acon.execute(
            """
            SELECT report_type, valid_at, reported_temperature_c, raw_text
            FROM reported_trajectory_observations
            WHERE station_id = ? AND valid_at >= ? AND valid_at <= ?
              AND source_lane = 'awc' AND correction_suspected = 0
            ORDER BY valid_at ASC
            """,
            (st, u_lo, u_hi),
        ).fetchall()
        for rtype, v_at, rep_c, raw_txt in rows:
            if not raw_txt:
                continue
            raw_s = str(raw_txt)
            tc = _fast_obs_temp(raw_s, rep_c)
            if tc is None:
                continue
            head = raw_s.strip().split()[:1]
            is_speci = (str(rtype or "").strip().upper() == "SPECI") or (head == ["SPECI"])
            eff_type = "SPECI" if is_speci else "METAR"
            loc = _parse_iso(v_at).astimezone(tz_obj)
            d_str = loc.date().isoformat()
            if d_str < d_lo or d_str > d_hi:
                continue
            if not report_settles(st, d_str, eff_type):
                continue
            lh = float(loc.hour) + float(loc.minute) / 60.0
            by_st_day[(st, d_str)].append((lh, tc))
    acon.close()

    out: dict[tuple[str, str], np.ndarray] = {}
    for (st, d_str), pts in by_st_day.items():
        if len(pts) < 12:
            continue
        h_obs = np.full(24, np.nan, dtype=float)
        for h in range(24):
            best_dt = 0.6
            best_t = np.nan
            for lh, tv in pts:
                dt = abs(lh - h)
                if dt < best_dt:
                    best_dt = dt
                    best_t = tv
            h_obs[h] = best_t
        if int(np.sum(np.isfinite(h_obs))) < 16:
            continue
        obs_max = float(np.nanmax(h_obs))
        out[(st, d_str)] = h_obs - obs_max
    return out


def build_skill_v2(
    *,
    ssot_db: Path = SSOT_DB,
    archive_db: Path = ARCHIVE_DB,
    regional_db: Path = REGIONAL_DB,
    d_lo: str = "2026-07-15",
    d_hi: str = "2026-10-07",
    decay_days: float = 25.0,
    shrink_n0: float = 40.0,
    mae_floor_c: float = SHAPE_MAE_FLOOR_C,
    cutoff_local_hour: float = 10.5,
) -> dict[str, Any]:
    """Compute strictly-causal skill table for all 12 `SHAPE_PRODUCTS_V3` products."""
    if d_hi >= "2026-10-08":
        raise ValueError(f"STRICT_CAUSAL_VIOLATION: d_hi={d_hi} must be < 2026-10-08")
    t0 = time.time()
    scon = _ro_conn(ssot_db)
    tz_map = dict(
        scon.execute(
            "SELECT station_id, settlement_timezone "
            "FROM calibration_station_market_timezone_binding "
            "WHERE station_id != '' AND station_id != '*'"
        )
    )
    scon.close()
    assert len(tz_map) == 49, f"Expected 49 stations, got {len(tz_map)}"

    obs_shapes = load_obs_shapes_49(archive_db, tz_map, d_lo, d_hi)
    ref_day = date.fromisoformat(d_hi) + timedelta(days=1)

    rcon = _ro_conn(regional_db)
    sys_ids = tuple(SYSTEM_IDS[p] for p in SHAPE_PRODUCTS_V3)
    marks = ",".join("?" * len(sys_ids))

    errs: dict[tuple[str, str, str], float] = {}
    for st, zone in sorted(tz_map.items()):
        by_dp: dict[tuple[str, str], list[tuple[float, float, str]]] = defaultdict(list)
        for d_s, sid, ri, kn, hj, ev in rcon.execute(
            f"SELECT target_local_date, ensemble_system_id, run_init_utc, knowable_at_utc, hourly_c_json, extraction_version "
            f"FROM calibration_regional_point_run "
            f"WHERE station_id = ? AND target_local_date BETWEEN ? AND ? "
            f"AND ensemble_system_id IN ({marks}) "
            f"AND knowable_at_utc IS NOT NULL AND knowable_at_utc != '' "
            f"AND hourly_c_json IS NOT NULL",
            (st, d_lo, d_hi, *sys_ids),
        ):
            if retired_cell_row(str(sid), st, str(ev or "")):
                continue
            prod = PROD_OF_SYS_V3.get(str(sid))
            if not prod:
                continue
            try:
                it = _parse_iso(ri).timestamp()
                kt = _parse_iso(kn).timestamp()
            except Exception:
                continue
            by_dp[(str(d_s), prod)].append((it, kt, str(hj)))

        for (d_s, prod), cands in by_dp.items():
            obs_sh = obs_shapes.get((st, d_s))
            if obs_sh is None:
                continue
            cut_ts = _safe_t0_ts(d_s, zone) + float(cutoff_local_hour) * 3600.0
            for _it, _kt, hj in sorted((c for c in cands if c[1] <= cut_ts), reverse=True):
                try:
                    parsed = _parse_local_hourly_curve_meta(hj, event_date=d_s, settlement_timezone=zone)
                except Exception:
                    break
                if parsed is None:
                    continue
                sh = parsed[0] - float(np.max(parsed[0]))
                valid = np.isfinite(obs_sh)
                if np.any(valid):
                    errs[(st, d_s, prod)] = float(np.mean(np.abs(sh[valid] - obs_sh[valid])))
                break
    rcon.close()

    fl_num: dict[str, float] = defaultdict(float)
    fl_den: dict[str, float] = defaultdict(float)
    st_num: dict[tuple[str, str], float] = defaultdict(float)
    st_den: dict[tuple[str, str], float] = defaultdict(float)
    raw_days: dict[str, int] = {p: 0 for p in SHAPE_PRODUCTS_V3}
    date_bounds: dict[str, list[str]] = {}

    for (st, d_s, prod), mae_val in errs.items():
        age = float((ref_day - date.fromisoformat(d_s)).days)
        w = math.exp(-age / float(decay_days))
        fl_num[prod] += w * mae_val
        fl_den[prod] += w
        st_num[(st, prod)] += w * mae_val
        st_den[(st, prod)] += w
        raw_days[prod] += 1
        if prod not in date_bounds:
            date_bounds[prod] = [d_s, d_s]
        else:
            if d_s < date_bounds[prod][0]:
                date_bounds[prod][0] = d_s
            if d_s > date_bounds[prod][1]:
                date_bounds[prod][1] = d_s

    fleet: dict[str, float] = {}
    for p in SHAPE_PRODUCTS_V3:
        if fl_den[p] > 0.0:
            fleet[p] = round(max(float(mae_floor_c), fl_num[p] / fl_den[p]), 4)

    # Strictly causal prior for any product with 0 pre-eval archive rows (e.g., ICON_GLOBAL started 2026-10-10)
    prior_fallback_products: list[str] = []
    scored_global_maes = [fleet[p] for p in GLOBAL_PRIOR_PRODUCTS if p in fleet]
    global_prior_mae = round(float(np.median(scored_global_maes)), 4) if scored_global_maes else 1.25
    for p in SHAPE_PRODUCTS_V3:
        if p not in fleet:
            fleet[p] = global_prior_mae
            prior_fallback_products.append(p)

    stations: dict[str, dict[str, float]] = {}
    for st in sorted(tz_map):
        st_map: dict[str, float] = {}
        for p in SHAPE_PRODUCTS_V3:
            den = st_den.get((st, p), 0.0)
            if den > 0.0:
                val = (st_num[(st, p)] + float(shrink_n0) * fleet[p]) / (den + float(shrink_n0))
                st_map[p] = round(max(float(mae_floor_c), val), 4)
        stations[st] = st_map

    body: dict[str, Any] = {
        "schema": "mos_native_shape_skill_v2",
        "fitted_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window": [d_lo, d_hi],
        "strict_causal_max_date": d_hi,
        "ref_day": ref_day.isoformat(),
        "cutoff_local_hour": float(cutoff_local_hour),
        "decay_days": float(decay_days),
        "shrink_n0": float(shrink_n0),
        "mae_floor_c": float(mae_floor_c),
        "age_decay_hours": float(SHAPE_AGE_DECAY_HOURS),
        "age_cap_hours": float(SHAPE_AGE_CAP_HOURS),
        "metric": "mae24 newest run knowable <= 10:30 local, production PCHIP parser, vs AWC obs shape",
        "products": list(SHAPE_PRODUCTS_V3),
        "raw_scored_days": {p: int(raw_days[p]) for p in SHAPE_PRODUCTS_V3},
        "product_scored_windows": {p: date_bounds.get(p) for p in SHAPE_PRODUCTS_V3},
        "prior_fallback_products": prior_fallback_products,
        "global_prior_mae_c": global_prior_mae,
        "n_obs_station_days": len(obs_shapes),
        "elapsed_s": round(time.time() - t0, 2),
        "fleet": {p: fleet[p] for p in sorted(fleet)},
        "stations": stations,
    }
    body["content_sha256"] = content_sha256(body)
    return body


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build strictly-causal mos_native_shape_skill_v2.json (< 2026-10-08)")
    ap.add_argument("--start-date", default="2026-07-15", help="Start local date (inclusive)")
    ap.add_argument("--end-date", default="2026-10-07", help="End local date (inclusive, must be < 2026-10-08)")
    ap.add_argument("--out", default=str(DEFAULT_SKILL_PATH_V2), help="Output JSON path")
    ap.add_argument("--decay-days", type=float, default=25.0)
    ap.add_argument("--shrink-n0", type=float, default=40.0)
    args = ap.parse_args(argv)

    out_path = Path(args.out).resolve()
    v1_path = (ROOT / "config" / "ui" / "mos_native_shape_skill_v1.json").resolve()
    if out_path == v1_path:
        raise SystemExit("REFUSED: never overwrite pinned mos_native_shape_skill_v1.json!")

    doc = build_skill_v2(
        d_lo=str(args.start_date),
        d_hi=str(args.end_date),
        decay_days=float(args.decay_days),
        shrink_n0=float(args.shrink_n0),
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=False, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(out_path)
    summary = {
        "out": str(out_path),
        "window": doc["window"],
        "content_sha256": doc["content_sha256"],
        "n_obs_station_days": doc["n_obs_station_days"],
        "raw_scored_days": doc["raw_scored_days"],
        "prior_fallback_products": doc["prior_fallback_products"],
        "fleet": doc["fleet"],
        "elapsed_s": doc["elapsed_s"],
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
