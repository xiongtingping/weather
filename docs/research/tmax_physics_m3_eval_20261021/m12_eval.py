"""M12 reading (PROTOCOL_M12.md): night/early-morning (0..8 h) station intercepts
that follow recent days, against the card's whole-window intercept.  Strictly
as of each test day: coefficients from the month's start, intercepts from the
closed days before the day.  Writes reading_m12_<utc>.json beside this file.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import evaluate as e  # noqa: E402

HOURS = tuple(range(0, 9))
TEST_FROM = "2026-05-01"
K_SHRINK = 10.0
ARMS = ("current", "ew30", "ew60", "season")


def _doy(d: str) -> int:
    return date.fromisoformat(d).timetuple().tm_yday


def main() -> int:
    rows = json.loads(e.DAYS.read_text())
    e.CHECK_HOURS = HOURS
    D = e.Data(rows)
    dates = np.array(D.dates)
    day_str = dates[D.day]
    months = sorted({d[:7] for d in D.dates if d >= TEST_FROM})
    preds = {a: defaultdict(list) for a in ARMS}   # arm -> H -> [(test_day, y, mu)]
    for month in months:
        start = month + "-01"
        train = day_str < start
        cphys = e.fit_phys(D, train)
        test_idx = np.flatnonzero((day_str >= start) & (np.char.startswith(day_str.astype(str), month)))
        if not test_idx.size:
            continue
        for H in HOURS:
            fm = e.fit_linear(D, train, H, cphys, True)
            X = np.column_stack([D.F[H], cphys[D.st] * D.G[H]])
            feat = np.einsum("ij,ij->i", X, fm["coef"][D.st])
            resid = D.y - feat                       # what each arm's intercept estimates
            icpt0 = np.where(np.isnan(fm["icpt"]), fm["icpt_fallback"], fm["icpt"])
            # Each station's days in date order: a test day reads the prefix before it.
            order = {s: np.flatnonzero(D.st == s)[np.argsort(day_str[D.st == s])] for s in np.unique(D.st[test_idx])}
            ords = {s: np.array([date.fromisoformat(x).toordinal() for x in day_str[idx]]) for s, idx in order.items()}
            doys = {s: np.array([_doy(x) for x in day_str[idx]]) for s, idx in order.items()}
            for i in test_idx:
                s, d = int(D.st[i]), day_str[i]
                base = float(icpt0[s])
                cut = int(np.searchsorted(ords[s], date.fromisoformat(d).toordinal()))
                out = {"current": base}
                if cut:
                    past = order[s][:cut]
                    age = (date.fromisoformat(d).toordinal() - ords[s][:cut]).astype(float)
                    r = resid[past]
                    for name, half in (("ew30", 30.0), ("ew60", 60.0)):
                        w = 0.5 ** (age / half)
                        n_eff = w.sum() ** 2 / (w ** 2).sum()
                        k = n_eff / (n_eff + K_SHRINK)
                        out[name] = k * float((w * r).sum() / w.sum()) + (1 - k) * base
                    dd = np.abs(doys[s][:cut] - _doy(d))
                    near = np.minimum(dd, 366 - dd) <= 30
                    if near.any():
                        n = float(near.sum())
                        out["season"] = n / (n + K_SHRINK) * float(r[near].mean()) + K_SHRINK / (n + K_SHRINK) * base
                for a in ARMS:
                    mu = out.get(a, base) + float(feat[i])
                    preds[a][H].append((d, float(D.y[i]), mu))
    rng = np.random.default_rng(20261106)
    summary: dict = {"protocol": "PROTOCOL_M12.md", "test_from": TEST_FROM,
                     "written_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "arms": {}}
    pooled = {a: [p for H in HOURS for p in preds[a][H]] for a in ARMS}
    days = sorted({p[0] for p in pooled["current"]})
    dpos = {d: i for i, d in enumerate(days)}
    for a in ARMS:
        P = pooled[a]
        y = np.array([p[1] for p in P]); mu = np.array([p[2] for p in P])
        err = np.abs(y - mu)
        entry = {"n": len(P), "mae_c": round(float(err.mean()), 4), "bias_c": round(float((mu - y).mean()), 4),
                 "pred_positive_share": round(float((mu > 0).mean()), 3), "truth_positive_share": round(float((y > 0).mean()), 3),
                 "by_hour_mae": {str(H): round(float(np.mean([abs(p[1] - p[2]) for p in preds[a][H]])), 4) for H in HOURS}}
        if a != "current":
            base = np.abs(np.array([p[1] - p[2] for p in pooled["current"]]))
            diff = err - base
            per_day = np.zeros(len(days)); cnt = np.zeros(len(days))
            for p, dd in zip(P, diff):
                per_day[dpos[p[0]]] += dd; cnt[dpos[p[0]]] += 1
            boots = []
            for _ in range(2000):
                pick = rng.integers(0, len(days), len(days))
                boots.append(per_day[pick].sum() / cnt[pick].sum())
            lo, hi = np.percentile(boots, [2.5, 97.5])
            entry["mae_diff_vs_current_c"] = round(float(diff.mean()), 4)
            entry["ci95"] = [round(float(lo), 4), round(float(hi), 4)]
            entry["passes"] = bool(hi < 0)
        summary["arms"][a] = entry
    passing = [a for a in ARMS if a != "current" and summary["arms"][a]["passes"]]
    summary["chosen"] = min(passing, key=lambda a: summary["arms"][a]["mae_c"]) if passing else None
    out = HERE / f"reading_m12_{summary['written_at_utc'].replace(':', '').replace('-', '')}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    print("written", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
