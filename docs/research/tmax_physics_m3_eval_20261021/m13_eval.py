"""M13 reading (PROTOCOL_M13.md): sunshine/radiation weights amplified, observed
low cloud, and sunshine ahead, against the board's composite at 9/11/13/15 h.
Walk-forward by month from 2026-01; writes reading_m13_<utc>.json beside this file.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tmax_physics_m1_ingest_20261020"))
import evaluate as e  # noqa: E402
import store  # noqa: E402
from m8_eval import rmax_column  # noqa: E402

HOURS = (9, 11, 13, 15)
FIRST = 6                      # the rows' day arrays are local 06..17
TEST_FROM = "2026-01-01"
LOW_FT = 6500.0
COVER = {"FEW": 1.5, "SCT": 3.5, "BKN": 6.0, "OVC": 8.0, "VV": 8.0}
ARMS = ("current", "amp2", "amp3", "lowcloud", "sunahead", "both")


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def low_cloud(rows: list[dict]) -> dict[tuple[str, str], list[float]]:
    """(station, date) -> low-cloud fraction at local 06..17 (nearest report within 30 min; 0 unknown)."""

    tz = store.timezones()
    conn = sqlite3.connect(f"file:{store.DB}?mode=ro", uri=True, timeout=60.0)
    out = {}
    want = defaultdict(set)
    for r in rows:
        want[r["station"]].add(r["date"])
    for st, days in want.items():
        rep = sorted((_ts(t), s) for t, s in conn.execute(
            "SELECT valid_utc, sky_json FROM metar_hourly WHERE station=?", (st,)))
        ts = [x[0] for x in rep]
        zone = ZoneInfo(tz[st])
        for d in days:
            y, m, dd = map(int, d.split("-"))
            vals = []
            for h in range(FIRST, 18):
                s = datetime(y, m, dd, h, tzinfo=zone).astimezone(timezone.utc)
                i = bisect_left(ts, s)
                best = min((rep[j] for j in (i - 1, i) if 0 <= j < len(rep)),
                           key=lambda x: abs((x[0] - s).total_seconds()), default=None)
                frac = 0.0
                if best and abs((best[0] - s).total_seconds()) <= 1800 and best[1]:
                    for cover, base in json.loads(best[1]):
                        if cover in COVER and base is not None and float(base) <= LOW_FT:
                            frac = max(frac, COVER[cover] / 8.0)
                vals.append(frac)
            out[(st, d)] = vals
    conn.close()
    return out


def sun_ahead(r: dict, H: int) -> float:
    fc, ob = r["sw_fc"], r["sw_obs"]
    k = None
    for h in range(min(H, 17), FIRST - 1, -1):
        if fc[h - FIRST] is not None and fc[h - FIRST] > 50 and ob[h - FIRST] is not None:
            k = h
            break
    if k is None:
        return 0.0
    ratio = min(max(ob[k - FIRST] / fc[k - FIRST], 0.0), 1.5)
    rest = sum(v for v in fc[H + 1 - FIRST:] if v is not None) * 0.0036 if H < 17 else 0.0
    return (ratio - 1.0) * rest


def main() -> int:
    rows = json.loads(e.DAYS.read_text())
    e.CHECK_HOURS = HOURS
    D = e.Data(rows)
    low = low_cloud(rows)
    day_str = np.array(D.dates)[D.day]
    extra = {H: {"lowcloud": np.array([low[(r["station"], r["date"])][min(H, 17) - FIRST] for r in rows]),
                 "sunahead": np.array([sun_ahead(r, H) for r in rows])} for H in HOURS}
    base_F = {H: (np.column_stack([D.F[H], rmax_column(rows, H)]) if H >= 12 else D.F[H]) for H in HOURS}
    preds = {a: [] for a in ARMS}
    for month in sorted({d[:7] for d in D.dates if d >= TEST_FROM}):
        start = month + "-01"
        train = day_str < start
        test = np.flatnonzero(np.char.startswith(day_str.astype(str), month))
        if not test.size or not train.any():
            continue
        cphys = e.fit_phys(D, train)
        for H in HOURS:
            G = cphys[D.st] * D.G[H]
            cols = {"current": [], "lowcloud": ["lowcloud"], "sunahead": ["sunahead"], "both": ["lowcloud", "sunahead"]}
            fits = {}
            for arm, add in cols.items():
                D.F[H] = np.column_stack([base_F[H]] + [extra[H][a] for a in add]) if add else base_F[H]
                fm = e.fit_linear(D, train, H, cphys, True)
                X = np.column_stack([D.F[H], G])
                fits[arm] = (fm, X)
            fm, X = fits["current"]
            icpt = np.where(np.isnan(fm["icpt"]), fm["icpt_fallback"], fm["icpt"])
            for arm, (f, Xa) in fits.items():
                ic = np.where(np.isnan(f["icpt"]), f["icpt_fallback"], f["icpt"])
                mu = ic[D.st[test]] + np.einsum("ij,ij->i", Xa[test], f["coef"][D.st[test]])
                preds[arm] += [(day_str[i], H, float(D.y[i]), float(v)) for i, v in zip(test, mu)]
            # amplified sunshine: sw (column 0) and phys (last) times m, intercept re-centred on the training days
            for arm, mult in (("amp2", 2.0), ("amp3", 3.0)):
                coef = fm["coef"].copy()
                coef[:, 0] *= mult
                coef[:, -1] *= mult
                feat = np.einsum("ij,ij->i", X, coef[D.st])
                ic = icpt.copy()
                for s in np.unique(D.st[train]):
                    sel = train & (D.st == s)
                    ic[s] = float(np.mean(D.y[sel] - feat[sel]))
                mu = ic[D.st[test]] + feat[test]
                preds[arm] += [(day_str[i], H, float(D.y[i]), float(v)) for i, v in zip(test, mu)]
    rng = np.random.default_rng(20261106)
    base = {(p[0], p[1], k): abs(p[2] - p[3]) for k, p in enumerate(preds["current"])}
    days = sorted({p[0] for p in preds["current"]})
    dpos = {d: i for i, d in enumerate(days)}
    summary = {"protocol": "PROTOCOL_M13.md", "test_from": TEST_FROM, "hours": HOURS,
               "written_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "arms": {}}
    b_err = np.array([abs(p[2] - p[3]) for p in preds["current"]])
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
            boots = [per[pick].sum() / cnt[pick].sum() for pick in (rng.integers(0, len(days), len(days)) for _ in range(2000))]
            lo, hi = np.percentile(boots, [2.5, 97.5])
            entry.update(mae_diff_vs_current_c=round(float(diff.mean()), 4), ci95=[round(float(lo), 4), round(float(hi), 4)],
                         passes=bool(hi < 0))
        summary["arms"][a] = entry
    passing = [a for a in ARMS if a != "current" and summary["arms"][a]["passes"]]
    summary["chosen"] = min(passing, key=lambda a: summary["arms"][a]["mae_c"]) if passing else None
    out = HERE / f"reading_m13_{summary['written_at_utc'].replace(':', '').replace('-', '')}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
