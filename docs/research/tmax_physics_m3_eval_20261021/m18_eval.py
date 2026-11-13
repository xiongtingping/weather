"""M18 reading (PROTOCOL_M18.md): yesterday's maximum error as a term of the 0..8 h card."""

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

HOURS = tuple(range(0, 9))
TEST_FROM = "2026-05-01"
K_SHRINK = 10.0
ARMS = ("base", "ar", "ar_cap")


def main() -> int:
    rows = json.loads(e.DAYS.read_text())
    e.CHECK_HOURS = HOURS
    D = e.Data(rows)
    day_str = np.array(D.dates)[D.day]
    ordn = np.array([date.fromisoformat(x).toordinal() for x in day_str])
    # e(d): yesterday's y less the EW14 mean of y through d-2, per station.
    ev = np.zeros(D.n)
    for s in np.unique(D.st):
        idx = np.flatnonzero(D.st == s); idx = idx[np.argsort(ordn[idx])]
        o, y = ordn[idx], D.y[idx]
        for j, i in enumerate(idx):
            if j == 0 or o[j - 1] != o[j] - 1:
                continue
            m = o <= o[j] - 2
            if m.sum() < 5:
                continue
            w = 0.5 ** ((o[j] - o[m]) / 14.0)
            ev[i] = y[j - 1] - float((w * y[m]).sum() / w.sum())
    months = sorted({d[:7] for d in D.dates if d >= TEST_FROM})
    preds = {a: defaultdict(list) for a in ARMS}
    betas: dict = {}
    for month in months:
        start = month + "-01"
        train = day_str < start
        lo = (date.fromisoformat(start) - timedelta(days=180)).isoformat()
        cphys = e.fit_phys(D, train)
        use = np.flatnonzero((day_str >= lo) & ((day_str < start) | np.char.startswith(day_str.astype(str), month)))
        for H in HOURS:
            fm = e.fit_linear(D, train, H, cphys, True)
            X = np.column_stack([D.F[H], cphys[D.st] * D.G[H]])
            feat = np.einsum("ij,ij->i", X, fm["coef"][D.st])
            resid = D.y - feat
            icpt0 = np.where(np.isnan(fm["icpt"]), fm["icpt_fallback"], fm["icpt"])
            base = np.full(D.n, np.nan)
            for s in np.unique(D.st[use]):
                idx = np.flatnonzero(D.st == s); idx = idx[np.argsort(ordn[idx])]
                o = ordn[idx]
                for i in idx[day_str[idx] >= lo]:
                    cut = int(np.searchsorted(o, ordn[i] - 1))        # days <= d-2
                    mu = float(icpt0[s])
                    if cut:
                        w = 0.5 ** ((ordn[i] - o[:cut]) / 7.0)
                        k = w.sum() ** 2 / (w ** 2).sum(); k = k / (k + K_SHRINK)
                        mu = k * float((w * resid[idx[:cut]]).sum() / w.sum()) + (1 - k) * mu
                    base[i] = mu + feat[i]
            tr = use[day_str[use] < start]; te = use[day_str[use] >= start]
            r = D.y[tr] - base[tr]
            b = float((r * ev[tr]).sum() / max((ev[tr] ** 2).sum(), 1e-9))
            ec = np.clip(ev, -3.0, 3.0)
            bc = float((r * ec[tr]).sum() / max((ec[tr] ** 2).sum(), 1e-9))
            betas.setdefault(month, {})[str(H)] = [round(b, 3), round(bc, 3)]
            for i in te:
                preds["base"][H].append((day_str[i], float(D.y[i]), float(base[i])))
                preds["ar"][H].append((day_str[i], float(D.y[i]), float(base[i] + b * ev[i])))
                preds["ar_cap"][H].append((day_str[i], float(D.y[i]), float(base[i] + bc * ec[i])))
        print(month, betas[month], flush=True)
    rng = np.random.default_rng(20261113)
    summary: dict = {"protocol": "PROTOCOL_M18.md", "test_from": TEST_FROM, "betas": betas,
                     "written_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "arms": {}}
    pooled = {a: [p for H in HOURS for p in preds[a][H]] for a in ARMS}
    days = sorted({p[0] for p in pooled["base"]}); pos = {d: i for i, d in enumerate(days)}
    berr = np.abs(np.array([p[1] - p[2] for p in pooled["base"]]))
    for a in ARMS:
        P = pooled[a]
        y = np.array([p[1] for p in P]); mu = np.array([p[2] for p in P]); err = np.abs(y - mu)
        ent = {"n": len(P), "mae_c": round(float(err.mean()), 4), "bias_card_minus_truth_c": round(float((mu - y).mean()), 4),
               "card_above_truth_share": round(float((mu > y).mean()), 3),
               "by_hour_mae": {str(H): round(float(np.mean([abs(p[1] - p[2]) for p in preds[a][H]])), 4) for H in HOURS}}
        if a != "base":
            diff = err - berr
            per = np.zeros(len(days)); cnt = np.zeros(len(days))
            for p, dd in zip(P, diff):
                per[pos[p[0]]] += dd; cnt[pos[p[0]]] += 1
            boots = [per[i].sum() / cnt[i].sum() for i in rng.integers(0, len(days), (2000, len(days)))]
            lo_, hi_ = np.percentile(boots, [2.5, 97.5])
            ent.update(mae_diff_c=round(float(diff.mean()), 4), ci95=[round(float(lo_), 4), round(float(hi_), 4)], passes=bool(hi_ < 0))
        summary["arms"][a] = ent
        print(a, ent)
    out = HERE / f"reading_m18_{summary['written_at_utc'].replace(':', '').replace('-', '')}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    print("written", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
