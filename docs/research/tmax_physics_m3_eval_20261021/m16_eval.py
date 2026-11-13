"""M16 reading (PROTOCOL_M16.md): half-life, median and store lag of the 0..8 h intercepts."""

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
BASE = "ew30_lag3"
ARMS = [f"{kind}{h}_lag{L}" for kind, h in (("ew", 7), ("ew", 14), ("ew", 30), ("med", 14), ("med", 30)) for L in (1, 3)]


def wmedian(r: np.ndarray, w: np.ndarray) -> float:
    o = np.argsort(r)
    c = np.cumsum(w[o])
    return float(r[o][np.searchsorted(c, 0.5 * c[-1])])


def main() -> int:
    rows = json.loads(e.DAYS.read_text())
    e.CHECK_HOURS = HOURS
    D = e.Data(rows)
    day_str = np.array(D.dates)[D.day]
    months = sorted({d[:7] for d in D.dates if d >= TEST_FROM})
    preds = {a: defaultdict(list) for a in ARMS}
    for month in months:
        start = month + "-01"
        train = day_str < start
        cphys = e.fit_phys(D, train)
        test_idx = np.flatnonzero(np.char.startswith(day_str.astype(str), month))
        if not test_idx.size:
            continue
        for H in HOURS:
            fm = e.fit_linear(D, train, H, cphys, True)
            X = np.column_stack([D.F[H], cphys[D.st] * D.G[H]])
            feat = np.einsum("ij,ij->i", X, fm["coef"][D.st])
            resid = D.y - feat
            icpt0 = np.where(np.isnan(fm["icpt"]), fm["icpt_fallback"], fm["icpt"])
            order = {s: np.flatnonzero(D.st == s)[np.argsort(day_str[D.st == s])] for s in np.unique(D.st[test_idx])}
            ords = {s: np.array([date.fromisoformat(x).toordinal() for x in day_str[idx]]) for s, idx in order.items()}
            for i in test_idx:
                s, d = int(D.st[i]), date.fromisoformat(day_str[i]).toordinal()
                base = float(icpt0[s])
                for L in (1, 3):
                    cut = int(np.searchsorted(ords[s], d - L + 1))   # days <= d-L
                    for kind, h in (("ew", 7), ("ew", 14), ("ew", 30), ("med", 14), ("med", 30)):
                        mu = base
                        if cut:
                            age = (d - ords[s][:cut]).astype(float)
                            w = 0.5 ** (age / h)
                            r = resid[order[s][:cut]]
                            n_eff = w.sum() ** 2 / (w ** 2).sum()
                            k = n_eff / (n_eff + K_SHRINK)
                            c = float((w * r).sum() / w.sum()) if kind == "ew" else wmedian(r, w)
                            mu = k * c + (1 - k) * base
                        preds[f"{kind}{h}_lag{L}"][H].append((day_str[i], float(D.y[i]), mu + float(feat[i])))
    rng = np.random.default_rng(20261113)
    summary: dict = {"protocol": "PROTOCOL_M16.md", "test_from": TEST_FROM, "baseline": BASE,
                     "written_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "arms": {}}
    pooled = {a: [p for H in HOURS for p in preds[a][H]] for a in ARMS}
    days = sorted({p[0] for p in pooled[BASE]})
    dpos = {d: i for i, d in enumerate(days)}
    base_err = np.abs(np.array([p[1] - p[2] for p in pooled[BASE]]))
    for a in ARMS:
        P = pooled[a]
        y = np.array([p[1] for p in P]); mu = np.array([p[2] for p in P])
        err = np.abs(y - mu)
        entry = {"n": len(P), "mae_c": round(float(err.mean()), 4), "bias_card_minus_truth_c": round(float((mu - y).mean()), 4),
                 "card_positive_share": round(float((mu > 0).mean()), 3), "truth_positive_share": round(float((y > 0).mean()), 3),
                 "card_above_truth_share": round(float((mu > y).mean()), 3)}
        if a != BASE:
            diff = err - base_err
            per_day = np.zeros(len(days)); cnt = np.zeros(len(days))
            for p, dd in zip(P, diff):
                per_day[dpos[p[0]]] += dd; cnt[dpos[p[0]]] += 1
            boots = [per_day[pick].sum() / cnt[pick].sum() for pick in rng.integers(0, len(days), (2000, len(days)))]
            lo, hi = np.percentile(boots, [2.5, 97.5])
            entry.update(mae_diff_vs_baseline_c=round(float(diff.mean()), 4), ci95=[round(float(lo), 4), round(float(hi), 4)],
                         passes=bool(hi < 0))
        summary["arms"][a] = entry
    out = HERE / f"reading_m16_{summary['written_at_utc'].replace(':', '').replace('-', '')}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    for a, v in summary["arms"].items():
        print(a, v)
    print("written", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
