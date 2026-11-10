"""M15 reading (PROTOCOL_M15.md): the card fitted on physical evidence only,
without the report's temperature (气温差, 已观测最高温) -- and the steps down
to satellite only and the station bias alone.  Walk-forward by month from
2026-01, same process as M14; writes reading_m15_<utc>.json beside this file.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tmax_physics_m1_ingest_20261020"))
import evaluate as e  # noqa: E402
from fit_board import cloud_columns  # noqa: E402
from m8_eval import rmax_column  # noqa: E402

HOURS = (9, 11, 13, 15)
TEST_FROM = "2026-01-01"
B = {k: i for i, k in enumerate(e.B_FEATS)}   # sw, rh, dew, wind, tdev, rain
# arm -> (B_FEATS kept, rmax at 12 h+, cloud columns kept (0 low cloud, 1 sun ahead), physics term)
ARMS = {
    "current": (("sw", "rh", "dew", "wind", "tdev", "rain"), True, (0, 1), True),
    "no_temp": (("sw", "rh", "dew", "wind", "rain"), False, (0, 1), True),
    "no_temp_rh": (("sw", "dew", "wind", "rain"), False, (0, 1), True),
    "satellite": (("sw",), False, (1,), True),
    "bias_only": ((), False, (), False),
}


def _ci(err_a, err_b, P, days, dpos, rng):
    diff = err_a - err_b
    per = np.zeros(len(days)); cnt = np.zeros(len(days))
    for p, dd in zip(P, diff):
        per[dpos[p[0]]] += dd; cnt[dpos[p[0]]] += 1
    boots = [per[k].sum() / cnt[k].sum() for k in (rng.integers(0, len(days), len(days)) for _ in range(2000))]
    lo, hi = np.percentile(boots, [2.5, 97.5])
    return round(float(diff.mean()), 4), [round(float(lo), 4), round(float(hi), 4)]


def main() -> int:
    rows = json.loads(e.DAYS.read_text())
    e.CHECK_HOURS = HOURS
    D = e.Data(rows)
    day_str = np.array(D.dates)[D.day]
    full = {H: D.F[H].copy() for H in HOURS}
    rmax = {H: rmax_column(rows, H) for H in HOURS if H >= 12}
    cloud = {H: cloud_columns(rows, H) for H in HOURS}

    def design(arm: str, H: int) -> np.ndarray:
        keep, use_rmax, cl, _ = ARMS[arm]
        cols = [full[H][:, B[k]] for k in keep]
        if use_rmax and H >= 12:
            cols.append(rmax[H])
        cols += [cloud[H][:, j] for j in cl]
        return np.column_stack(cols) if cols else np.zeros((D.n, 0))

    preds = {a: [] for a in ARMS}
    for month in sorted({d[:7] for d in D.dates if d >= TEST_FROM}):
        train = day_str < month + "-01"
        test = np.flatnonzero(np.char.startswith(day_str.astype(str), month))
        if not test.size or not train.any():
            continue
        cphys = e.fit_phys(D, train)
        for H in HOURS:
            for arm, spec in ARMS.items():
                D.F[H] = design(arm, H)
                cp = cphys if spec[3] else None
                f = e.fit_linear(D, train, H, cp, True)
                X = np.column_stack([D.F[H], cphys[D.st] * D.G[H]]) if cp is not None else D.F[H]
                ic = np.where(np.isnan(f["icpt"]), f["icpt_fallback"], f["icpt"])
                mu = ic[D.st[test]] + np.einsum("ij,ij->i", X[test], f["coef"][D.st[test]])
                preds[arm] += [(day_str[i], H, float(D.y[i]), float(v)) for i, v in zip(test, mu)]
    rng = np.random.default_rng(20261110)
    days = sorted({p[0] for p in preds["current"]})
    dpos = {d: i for i, d in enumerate(days)}
    err = {a: np.array([abs(p[2] - p[3]) for p in P]) for a, P in preds.items()}
    summary = {"protocol": "PROTOCOL_M15.md", "test_from": TEST_FROM, "hours": HOURS, "n_test_days": len(days),
               "written_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "arms": {}}
    for a, P in preds.items():
        entry = {"n": len(P), "mae_c": round(float(err[a].mean()), 4),
                 "by_hour_mae": {str(H): round(float(np.mean([abs(p[2] - p[3]) for p in P if p[1] == H])), 4) for H in HOURS}}
        if a != "current":
            entry["vs_current"] = _ci(err[a], err["current"], P, days, dpos, rng)
        if a != "bias_only":
            entry["vs_bias_only"] = _ci(err[a], err["bias_only"], P, days, dpos, rng)
        summary["arms"][a] = entry
    out = HERE / f"reading_m15_{summary['written_at_utc'].replace(':', '').replace('-', '')}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
