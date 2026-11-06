"""M14 reading (PROTOCOL_M14.md): cloud cover observed vs the day-ahead forecast,
on top of the board's current feature set (M13).  Walk-forward by month from
2026-01; writes reading_m14_<utc>.json beside this file.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timezone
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

HOURS = (9, 11, 13, 15)
FIRST = 6
TEST_FROM = "2026-01-01"
COVER = {"FEW": 1.5, "SCT": 3.5, "BKN": 6.0, "OVC": 8.0, "VV": 8.0}
CLEAR = {"NSC", "CLR", "SKC", "NCD", "CAVOK"}
ARMS = ("current", "dev", "devmean", "both")


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _total(sky: str | None) -> float | None:
    if not sky:
        return None
    layers = json.loads(sky)
    if not layers:
        return 0.0
    got = [COVER[c] / 8.0 for c, _b in layers if c in COVER]
    if got:
        return max(got)
    return 0.0 if any(c in CLEAR for c, _b in layers) else None


def cloud_dev(rows: list[dict]) -> dict[tuple[str, str], list[float | None]]:
    """(station, date) -> observed total cloud minus day-ahead total cloud at local 06..17 (None unknown)."""

    tz = store.timezones()
    conn = sqlite3.connect(f"file:{store.DB}?mode=ro", uri=True, timeout=60.0)
    want = defaultdict(set)
    for r in rows:
        want[r["station"]].add(r["date"])
    out = {}
    for st, days in want.items():
        rep = sorted((_ts(t), s) for t, s in conn.execute("SELECT valid_utc, sky_json FROM metar_hourly WHERE station=?", (st,)))
        ts = [x[0] for x in rep]
        fc = {_ts(t): v for t, v in conn.execute(
            "SELECT valid_utc, value FROM forecast_d1_hourly WHERE station=? AND variable='cloud_cover' AND value IS NOT NULL", (st,))}
        zone = ZoneInfo(tz[st])
        for d in days:
            y, m, dd = map(int, d.split("-"))
            vals = []
            for h in range(FIRST, 18):
                s = datetime(y, m, dd, h, tzinfo=zone).astimezone(timezone.utc)
                i = bisect_left(ts, s)
                best = min((rep[j] for j in (i - 1, i) if 0 <= j < len(rep)),
                           key=lambda x: abs((x[0] - s).total_seconds()), default=None)
                ob = _total(best[1]) if best and abs((best[0] - s).total_seconds()) <= 1800 else None
                f = fc.get(s)
                vals.append(None if ob is None or f is None else ob - float(f) / 100.0)
            out[(st, d)] = vals
    conn.close()
    return out


def main() -> int:
    rows = json.loads(e.DAYS.read_text())
    e.CHECK_HOURS = HOURS
    D = e.Data(rows)
    dev = cloud_dev(rows)
    day_str = np.array(D.dates)[D.day]
    extra = {}
    for H in HOURS:
        at = [dev[(r["station"], r["date"])][H - FIRST] for r in rows]
        mean = [[v for v in dev[(r["station"], r["date"])][:H - FIRST + 1] if v is not None] for r in rows]
        extra[H] = {"dev": np.array([0.0 if v is None else v for v in at]),
                    "devmean": np.array([float(np.mean(v)) if v else 0.0 for v in mean])}
    known = float(np.mean([v is not None for vs in dev.values() for v in vs]))
    base_F = {H: np.column_stack(([D.F[H], rmax_column(rows, H)] if H >= 12 else [D.F[H]]) + [cloud_columns(rows, H)])
              for H in HOURS}
    preds = {a: [] for a in ARMS}
    adds = {"current": [], "dev": ["dev"], "devmean": ["devmean"], "both": ["dev", "devmean"]}
    for month in sorted({d[:7] for d in D.dates if d >= TEST_FROM}):
        train = day_str < month + "-01"
        test = np.flatnonzero(np.char.startswith(day_str.astype(str), month))
        if not test.size or not train.any():
            continue
        cphys = e.fit_phys(D, train)
        for H in HOURS:
            G = cphys[D.st] * D.G[H]
            for arm, add in adds.items():
                D.F[H] = np.column_stack([base_F[H]] + [extra[H][a] for a in add])
                f = e.fit_linear(D, train, H, cphys, True)
                X = np.column_stack([D.F[H], G])
                ic = np.where(np.isnan(f["icpt"]), f["icpt_fallback"], f["icpt"])
                mu = ic[D.st[test]] + np.einsum("ij,ij->i", X[test], f["coef"][D.st[test]])
                preds[arm] += [(day_str[i], H, float(D.y[i]), float(v)) for i, v in zip(test, mu)]
    rng = np.random.default_rng(20261106)
    days = sorted({p[0] for p in preds["current"]})
    dpos = {d: i for i, d in enumerate(days)}
    b_err = np.array([abs(p[2] - p[3]) for p in preds["current"]])
    summary = {"protocol": "PROTOCOL_M14.md", "test_from": TEST_FROM, "hours": HOURS, "cloud_dev_known_share": round(known, 3),
               "written_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "arms": {}}
    for a in ARMS:
        P = preds[a]
        err = np.array([abs(p[2] - p[3]) for p in P])
        entry = {"n": len(P), "mae_c": round(float(err.mean()), 4),
                 "by_hour_mae": {str(H): round(float(np.mean([abs(p[2] - p[3]) for p in P if p[1] == H])), 4) for H in HOURS}}
        if a != "current":
            diff = err - b_err
            per = np.zeros(len(days)); cnt = np.zeros(len(days))
            for p, dd in zip(P, diff):
                per[dpos[p[0]]] += dd; cnt[dpos[p[0]]] += 1
            boots = [per[k].sum() / cnt[k].sum() for k in (rng.integers(0, len(days), len(days)) for _ in range(2000))]
            lo, hi = np.percentile(boots, [2.5, 97.5])
            entry.update(mae_diff_vs_current_c=round(float(diff.mean()), 4), ci95=[round(float(lo), 4), round(float(hi), 4)],
                         passes=bool(hi < 0))
        summary["arms"][a] = entry
    passing = [a for a in ARMS if a != "current" and summary["arms"][a]["passes"]]
    summary["chosen"] = min(passing, key=lambda a: summary["arms"][a]["mae_c"]) if passing else None
    out = HERE / f"reading_m14_{summary['written_at_utc'].replace(':', '').replace('-', '')}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
