"""Daily night/early-morning intercepts of the composite ΔT card (PROTOCOL_M12,
reading_m12_20261106*: EW30 beat the whole-window intercept at every hour 0..8,
MAE 1.144 -> 1.079 C, bias +0.12 -> +0.05 C; user 2026-11-06 「重新拟合夜间清晨的数据」).

For each station and hour 0..8: the card's own coefficients, the residual
``y - X.coef`` of every closed station-day in the store, weighted by
0.5 ** (age / 7 days) (30 days until M16, 2026-11-13), shrunk to the card's intercept with n_eff/(n_eff+10).
Each entry is keyed by the first local day it may serve (the day after the
newest store day it read), so the board and the forward record read, for an
event day, only an entry computed from days before it.

    python3 night_icpt.py              # today's entry
    python3 night_icpt.py --backfill 30   # also the 30 days before, each from its own past
Writes data/runtime/tmax_composite/night_icpt_v1.json (kept: the newest 120 entries).
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import evaluate as e  # noqa: E402

HOURS = tuple(range(0, 9))
# M16 (reading_m16_20261113*, user 2026-11-13 「重新拟合」): EW7 beat EW30 at the store's real 3-day lag,
# MAE 1.088 -> 1.077 C (95% [-0.016, -0.007]); the share of warm-side cards did not move (0.70 against truth 0.60).
HALF_LIFE_DAYS = 7.0
K_SHRINK = 10.0
KEEP = 120
OUT = e.ROOT / "data" / "runtime" / "tmax_composite" / "night_icpt_v1.json"
FITS = (e.ROOT / "data" / "runtime" / "tmax_composite" / "tmax_composite_shift_v1.json",
        e.ROOT / "config" / "ui" / "tmax_composite_shift_v1.json")


def _fit() -> dict:
    for p in FITS:
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            continue
    raise SystemExit("no composite fit to read")


def entry(D: "e.Data", fit: dict, before: str) -> dict:
    """Intercepts from the store days strictly before ``before``."""

    day_str = np.array(D.dates)[D.day]
    keep = day_str < before
    if not keep.any():
        return {}
    ref = date.fromisoformat(before).toordinal()
    age = np.array([ref - date.fromisoformat(x).toordinal() for x in day_str], float)
    w_all = 0.5 ** (age / HALF_LIFE_DAYS)
    phys_c = fit.get("phys", {}).get("c", {})
    out: dict[str, dict[str, float]] = {}
    for H in HOURS:
        line = fit["by_hour"].get(str(H))
        if not line:
            continue
        for i, s in enumerate(D.stations):
            own = (line.get("stations") or {}).get(s)
            if not own:
                continue
            m = keep & (D.st == i)
            if not m.any():
                continue
            coef = np.array(own["coef"], float)
            X = np.column_stack([D.F[H][m], float(phys_c.get(s, fit["phys"].get("fleet_c", 0.0))) * D.G[H][m]])
            r = D.y[m] - X @ coef
            w = w_all[m]
            n_eff = float(w.sum() ** 2 / (w ** 2).sum())
            k = n_eff / (n_eff + K_SHRINK)
            out.setdefault(s, {})[str(H)] = round(k * float((w * r).sum() / w.sum()) + (1 - k) * float(own["icpt_c"]), 4)
    return out


def main() -> int:
    import argparse  # noqa: PLC0415

    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", type=int, default=0)
    args = ap.parse_args()
    rows = json.loads(e.DAYS.read_text())
    e.CHECK_HOURS = HOURS
    D = e.Data(rows)
    fit = _fit()
    try:
        state = json.loads(OUT.read_text())
    except (OSError, ValueError):
        state = {"entries": {}}
    today = datetime.now(timezone.utc).date()
    for back in range(args.backfill, -1, -1):
        serve_from = (today - timedelta(days=back)).isoformat()
        got = entry(D, fit, serve_from)
        if got:
            state["entries"][serve_from] = {"fit_version": fit.get("version"), "stations": got}
    keys = sorted(state["entries"])[-KEEP:]
    state = {"schema": "tmax_composite_night_icpt_v1",
             "method": f"EW{int(HALF_LIFE_DAYS)} residual mean shrunk to the card's intercept (k={K_SHRINK:g}), hours 0..8",
             "lineage": "docs/research/tmax_physics_m3_eval_20261021 PROTOCOL_M12 (b095b538), reading_m12; half-life PROTOCOL_M16 (9b36727a), reading_m16",
             "fit_version": fit.get("version"), "written_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "rule": "an event day reads the newest entry keyed on or before it and computed on the card's own fit version; "
                     "each entry reads only store days before its key",
             "entries": {k: state["entries"][k] for k in keys}}
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    tmp.replace(OUT)
    print("written", OUT, len(keys), "entries; newest", keys[-1] if keys else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
