"""M15 addendum 1 reading (PROTOCOL_M15.md 补记一): aerosol (CAMS, every
station) and GOES measured skin temperature / aerosol optical depth (the
Americas) on top of the physics-only arms.  Same walk-forward as m15_eval;
writes reading_m15b_<utc>.json beside this file.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tmax_physics_m1_ingest_20261020"))
import evaluate as e  # noqa: E402
import store  # noqa: E402
from fit_board import cloud_columns  # noqa: E402
from m8_eval import rmax_column  # noqa: E402

from bayes_basket_target.station_day_board import SKIN_LON_EAST, SKIN_LON_WEST  # noqa: E402
from bayes_basket_target.station_registry import _COORDINATES  # noqa: E402

HOURS = (9, 11, 13, 15)
GOES_HOURS = (9, 11, 13, 15)
TEST_FROM = "2026-01-01"
B = {k: i for i, k in enumerate(e.B_FEATS)}
BASE = {   # (B_FEATS kept, rmax at 12 h+)
    "current": (("sw", "rh", "dew", "wind", "tdev", "rain"), True),
    "no_temp": (("sw", "rh", "dew", "wind", "rain"), False),
    "no_temp_rh": (("sw", "dew", "wind", "rain"), False),
}
ALL_ARMS = {"no_temp_rh": ("no_temp_rh", ()), "no_temp_rh+cams": ("no_temp_rh", ("cams_aod", "cams_dust")),
            "no_temp+cams": ("no_temp", ("cams_aod", "cams_dust")), "current+cams": ("current", ("cams_aod", "cams_dust")),
            "current": ("current", ())}
AM_ARMS = {"no_temp_rh": ("no_temp_rh", ()), "no_temp_rh+skin": ("no_temp_rh", ("skin_dev",)),
           "no_temp_rh+skin+aod": ("no_temp_rh", ("skin_dev", "aod_dev")),
           "no_temp_rh+skin+aod+cams": ("no_temp_rh", ("skin_dev", "aod_dev", "cams_aod", "cams_dust")),
           "current": ("current", ()), "current+skin": ("current", ("skin_dev",))}


def _hour_utc(d: str, h: int, zone: ZoneInfo) -> datetime:
    y, m, dd = map(int, d.split("-"))
    return datetime(y, m, dd, h, tzinfo=zone).astimezone(timezone.utc)


def extras(rows: list[dict]) -> tuple[dict, dict]:
    """per H: name -> column; and coverage counts."""

    tz = store.timezones()
    conn = sqlite3.connect(f"file:{store.DB}?mode=ro", uri=True, timeout=60.0)
    cams: dict[str, dict[str, tuple]] = {}
    for st, t, aod, dust in conn.execute("SELECT station, valid_utc, aod, dust_ugm3 FROM aerosol_cams_hourly"):
        cams.setdefault(st, {})[t] = (aod, dust)
    gs: dict[tuple[str, str, str], float] = {}
    for st, t, kind, v in conn.execute("SELECT station, hour_utc, kind, value FROM goes_surface_hourly WHERE value IS NOT NULL"):
        gs[(st, t, kind)] = v
    goes_done = ({u.split("|", 1)[1] for u in store.done(conn, "goes_lst")}
                 & {u.split("|", 1)[1] for u in store.done(conn, "goes_aod")})
    conn.close()
    iso = lambda x: x.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    out = {H: {k: np.zeros(len(rows)) for k in ("cams_aod", "cams_dust", "skin_dev", "aod_dev")} for H in HOURS}
    cov = {"cams_rows": 0, "goes_rows": 0, "skin_any": 0, "aod_any": 0}
    has_cams = np.zeros(len(rows), bool)
    has_goes = np.zeros(len(rows), bool)
    for i, r in enumerate(rows):
        st, zone = r["station"], ZoneInfo(tz[r["station"]])
        c = cams.get(st, {})
        hourly = []
        for h in range(6, 18):
            at = _hour_utc(r["date"], h, zone).replace(minute=0)
            hourly.append(c.get(iso(at)))
        has_cams[i] = all(v is not None and v[0] is not None for v in hourly)
        stamps = {h: iso(_hour_utc(r["date"], h, zone)) for h in GOES_HOURS}
        has_goes[i] = all(s in goes_done for s in stamps.values())
        for H in HOURS:
            seen = [v for v in hourly[:H - 5] if v is not None and v[0] is not None]
            if has_cams[i] and seen:
                out[H]["cams_aod"][i] = float(np.mean([v[0] for v in seen]))
                out[H]["cams_dust"][i] = float(np.mean([v[1] or 0.0 for v in seen]))
            for h in sorted((g for g in GOES_HOURS if g <= H), reverse=True):
                lst = gs.get((st, stamps[h], "lst_c"))
                tf = r["t_fc"][h - 6]
                if lst is not None and tf is not None:
                    out[H]["skin_dev"][i] = lst - tf
                    break
            for h in sorted((g for g in GOES_HOURS if g <= H), reverse=True):
                aod = gs.get((st, stamps[h], "aod"))
                cv = hourly[h - 6]
                if aod is not None and cv is not None and cv[0] is not None:
                    out[H]["aod_dev"][i] = aod - cv[0]
                    break
    cov["cams_rows"] = int(has_cams.sum())
    cov["goes_rows"] = int(has_goes.sum())
    cov["skin_any_at_15"] = int((out[15]["skin_dev"] != 0).sum())
    cov["aod_any_at_15"] = int((out[15]["aod_dev"] != 0).sum())
    return out, {"coverage": cov, "has_cams": has_cams, "has_goes": has_goes}


def _ci(err_a, err_b, P, days, dpos, rng):
    diff = err_a - err_b
    per = np.zeros(len(days)); cnt = np.zeros(len(days))
    for p, dd in zip(P, diff):
        per[dpos[p[0]]] += dd; cnt[dpos[p[0]]] += 1
    boots = [per[k].sum() / cnt[k].sum() for k in (rng.integers(0, len(days), len(days)) for _ in range(2000))]
    lo, hi = np.percentile(boots, [2.5, 97.5])
    return round(float(diff.mean()), 4), [round(float(lo), 4), round(float(hi), 4)]


def run(rows: list[dict], X: dict, arms: dict, ref: str, rng) -> dict:
    e.CHECK_HOURS = HOURS
    D = e.Data(rows)
    day_str = np.array(D.dates)[D.day]
    full = {H: D.F[H].copy() for H in HOURS}
    rmax = {H: rmax_column(rows, H) for H in HOURS if H >= 12}
    cloud = {H: cloud_columns(rows, H) for H in HOURS}

    def design(arm: str, H: int) -> np.ndarray:
        base, add = arms[arm]
        keep, use_rmax = BASE[base]
        cols = [full[H][:, B[k]] for k in keep]
        if use_rmax and H >= 12:
            cols.append(rmax[H])
        cols += [cloud[H][:, 0], cloud[H][:, 1]]
        cols += [X[H][k] for k in add]
        return np.column_stack(cols)

    preds = {a: [] for a in arms}
    for month in sorted({d[:7] for d in D.dates if d >= TEST_FROM}):
        train = day_str < month + "-01"
        test = np.flatnonzero(np.char.startswith(day_str.astype(str), month))
        if not test.size or not train.any():
            continue
        cphys = e.fit_phys(D, train)
        for H in HOURS:
            for arm in arms:
                D.F[H] = design(arm, H)
                f = e.fit_linear(D, train, H, cphys, True)
                Xd = np.column_stack([D.F[H], cphys[D.st] * D.G[H]])
                ic = np.where(np.isnan(f["icpt"]), f["icpt_fallback"], f["icpt"])
                mu = ic[D.st[test]] + np.einsum("ij,ij->i", Xd[test], f["coef"][D.st[test]])
                preds[arm] += [(day_str[i], H, float(D.y[i]), float(v)) for i, v in zip(test, mu)]
    days = sorted({p[0] for p in preds[ref]})
    dpos = {d: i for i, d in enumerate(days)}
    err = {a: np.array([abs(p[2] - p[3]) for p in P]) for a, P in preds.items()}
    res = {"n_rows": len(rows), "n_stations": len(D.stations), "n_test_days": len(days), "reference": ref, "arms": {}}
    for a, P in preds.items():
        entry = {"n": len(P), "mae_c": round(float(err[a].mean()), 4),
                 "by_hour_mae": {str(H): round(float(np.mean([abs(p[2] - p[3]) for p in P if p[1] == H])), 4) for H in HOURS}}
        if a != ref:
            entry["vs_" + ref] = _ci(err[a], err[ref], P, days, dpos, rng)
        res["arms"][a] = entry
    return res


def main() -> int:
    rows_all = json.loads(e.DAYS.read_text())
    X_all, meta = extras(rows_all)
    rng = np.random.default_rng(20261110)
    summary = {"protocol": "PROTOCOL_M15.md 补记一", "test_from": TEST_FROM, "hours": HOURS,
               "coverage": meta["coverage"], "written_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    keep = np.flatnonzero(meta["has_cams"])
    rows = [rows_all[i] for i in keep]
    X = {H: {k: v[keep] for k, v in X_all[H].items()} for H in HOURS}
    summary["all_stations"] = run(rows, X, ALL_ARMS, "no_temp_rh", rng)
    am = np.array([SKIN_LON_WEST < _COORDINATES[r["station"]][1] < SKIN_LON_EAST for r in rows_all])
    keep = np.flatnonzero(am & meta["has_goes"] & meta["has_cams"])
    rows = [rows_all[i] for i in keep]
    X = {H: {k: v[keep] for k, v in X_all[H].items()} for H in HOURS}
    summary["americas"] = run(rows, X, AM_ARMS, "no_temp_rh", rng) if rows else {"skipped": "no GOES rows yet"}
    summary["americas"]["date_range"] = [min(r["date"] for r in rows), max(r["date"] for r in rows)] if rows else None
    out = HERE / f"reading_m15b_{summary['written_at_utc'].replace(':', '').replace('-', '')}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
