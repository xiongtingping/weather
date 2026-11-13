"""M17 reading (PROTOCOL_M17.md): 9..23 h intercepts that follow recent days, through the board's own card."""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import evaluate as e  # noqa: E402
import fit_board  # noqa: E402
import forward  # noqa: E402
from bayes_basket_target import station_day_board as board  # noqa: E402

HOURS = tuple(range(9, 24))
TEST_FROM = "2026-05-01"
K_SHRINK = 10.0
LAG = 3
WARMUP_DAYS = 75
ARMS = ("current", "ew7", "ew14", "med7", "med14")


def wmedian(r, w):
    o = np.argsort(r)
    c = np.cumsum(w[o])
    return float(r[o][np.searchsorted(c, 0.5 * c[-1])])


def main() -> int:
    rows = json.loads(e.DAYS.read_text())
    months = sorted({r["date"][:7] for r in rows if r["date"] >= TEST_FROM})
    preds = {a: defaultdict(list) for a in ARMS}   # arm -> H -> (day, y, mu)
    for month in months:
        start = month + "-01"
        fit = fit_board.build([r for r in rows if r["date"] < start])
        lo = (date.fromisoformat(start) - timedelta(days=WARMUP_DAYS)).isoformat()
        series = defaultdict(list)                 # (station, H) -> [(ordinal, date, y, card)]
        for r in rows:
            if not (lo <= r["date"] and (r["date"] < start or r["date"].startswith(month))):
                continue
            br = {int(x["hour"]): x for x in forward.board_rows(r)}
            y = r["tmax"] - r["tmax_fc"]
            for H in HOURS:
                p = board._composite_at(br, r["station"], fit, H)
                if p is not None:
                    series[(r["station"], H)].append((date.fromisoformat(r["date"]).toordinal(), r["date"], y, p["total_c"]))
        for (s, H), xs in series.items():
            xs.sort()
            o = np.array([x[0] for x in xs]); res = np.array([x[2] - x[3] for x in xs])
            for od, d, y, card in xs:
                if not d.startswith(month):
                    continue
                m = o <= od - LAG
                adj = {a: 0.0 for a in ARMS}
                if m.any():
                    for h in (7, 14):
                        w = 0.5 ** ((od - o[m]) / h)
                        k = (w.sum() ** 2 / (w ** 2).sum()); k = k / (k + K_SHRINK)
                        adj[f"ew{h}"] = k * float((w * res[m]).sum() / w.sum())
                        adj[f"med{h}"] = k * wmedian(res[m], w)
                for a in ARMS:
                    preds[a][H].append((d, y, card + adj[a]))
        print(month, "done", flush=True)
    rng = np.random.default_rng(20261113)
    summary: dict = {"protocol": "PROTOCOL_M17.md", "test_from": TEST_FROM, "lag_days": LAG,
                     "written_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "arms": {}}

    def stats(a, P, B):
        y = np.array([p[1] for p in P]); mu = np.array([p[2] for p in P]); err = np.abs(y - mu)
        out = {"n": len(P), "mae_c": round(float(err.mean()), 4), "bias_card_minus_truth_c": round(float((mu - y).mean()), 4),
               "card_above_truth_share": round(float((mu > y).mean()), 3)}
        if a != "current":
            diff = err - np.abs(np.array([p[1] - p[2] for p in B]))
            days = sorted({p[0] for p in P}); pos = {d: i for i, d in enumerate(days)}
            per = np.zeros(len(days)); cnt = np.zeros(len(days))
            for p, dd in zip(P, diff):
                per[pos[p[0]]] += dd; cnt[pos[p[0]]] += 1
            boots = [per[i].sum() / cnt[i].sum() for i in rng.integers(0, len(days), (2000, len(days)))]
            lo_, hi_ = np.percentile(boots, [2.5, 97.5])
            out.update(mae_diff_c=round(float(diff.mean()), 4), ci95=[round(float(lo_), 4), round(float(hi_), 4)], passes=bool(hi_ < 0))
        return out

    for a in ARMS:
        summary["arms"][a] = {"pooled": stats(a, [p for H in HOURS for p in preds[a][H]], [p for H in HOURS for p in preds["current"][H]]),
                              "by_hour": {str(H): stats(a, preds[a][H], preds["current"][H]) for H in HOURS}}
    out = HERE / f"reading_m17_{summary['written_at_utc'].replace(':', '').replace('-', '')}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    for a in ARMS:
        print(a, summary["arms"][a]["pooled"])
        for H in (9, 11, 13, 14, 15, 17, 20):
            print("   ", H, summary["arms"][a]["by_hour"][str(H)])
    print("written", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
