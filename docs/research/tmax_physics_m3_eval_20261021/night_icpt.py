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


PENDING = e.DAYS.with_name("m3_station_days_pending.json")


def pending_rows() -> list[dict]:
    try:
        return json.loads(PENDING.read_text())
    except (OSError, ValueError):
        return []


def pending_x(r: dict, H: int) -> list[float] | None:
    """The fit's features and physics column of a closed day whose sunshine is not whole yet:
    0..6 h read no sunshine; 7 and 8 h only when 06..H is measured (later hours take the forecast,
    which is what the physics term blends in anyway)."""

    g = 0.0
    if H > 6:
        if any(v is None for v in r["sw_obs"][:H - 5]) or any(v is None for v in r["sw_fc"]):
            return None
        g = e.core.delta_t(1.0, [f if o is None else o for o, f in zip(r["sw_obs"], r["sw_fc"])], r["sw_fc"], H)
    f = e.night_feats(r, H)
    return [0.0 if f[k] is None else float(f[k]) for k in e.B_FEATS] + [g]


def entry(D: "e.Data", fit: dict, before: str, pending: list[dict] | None = None) -> dict:
    """Intercepts from the store days strictly before ``before``, and from the closed days still
    waiting for their sunshine (``pending``; M16: 0..8 h residuals need not wait for the satellite)."""

    extra: dict[str, list[dict]] = {}
    for r in pending or []:
        if r["date"] < before:
            extra.setdefault(r["station"], []).append(r)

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
            cs = float(phys_c.get(s, fit["phys"].get("fleet_c", 0.0)))
            for p in extra.get(s, []):
                x = pending_x(p, H)
                if x is None:
                    continue
                x[-1] *= cs
                r = np.append(r, p["tmax"] - p["tmax_fc"] - float(np.dot(x, coef)))
                w = np.append(w, 0.5 ** ((ref - date.fromisoformat(p["date"]).toordinal()) / HALF_LIFE_DAYS))
            n_eff = float(w.sum() ** 2 / (w ** 2).sum())
            k = n_eff / (n_eff + K_SHRINK)
            out.setdefault(s, {})[str(H)] = round(k * float((w * r).sum() / w.sum()) + (1 - k) * float(own["icpt_c"]), 4)
    return out


# M17 (reading_m17_20261113*, user 2026-11-13 「13:00 推算 20.9°C，但是今日最高温是20」): 9..23 h too.  There the
# whole-window intercept ran warm against the settled maximum (the card above it on 0.64 of station-hours, 0.74 at
# 17 h): the weighted median of the card's own recent errors, half-life 14 days, cut the MAE 0.422 -> 0.396 C
# (95% [-0.027, -0.024]; 17 h 0.167 -> 0.141, 20 h 0.127 -> 0.100) and the share to 0.56.
DAY_HOURS = tuple(range(9, 24))
DAY_HALF_LIFE_DAYS = 14.0
DAY_LOOKBACK_DAYS = 75


def _wmedian(r: np.ndarray, w: np.ndarray) -> float:
    o = np.argsort(r)
    c = np.cumsum(w[o])
    return float(r[o][np.searchsorted(c, 0.5 * c[-1])])


def day_entry(rows: list[dict], fit: dict, before: str) -> dict:
    """9..23 h: the card's intercept plus the shrunk weighted median of (settled - card) over the store
    days of the DAY_LOOKBACK_DAYS before ``before``, the card read through the board's own ``_composite_at``."""

    import forward  # noqa: PLC0415
    from bayes_basket_target import station_day_board as board  # noqa: PLC0415

    ref = date.fromisoformat(before).toordinal()
    lo = date.fromordinal(ref - DAY_LOOKBACK_DAYS).isoformat()
    res: dict[tuple[str, int], list[tuple[float, float]]] = {}
    for r in rows:
        if not (lo <= r["date"] < before):
            continue
        br = {int(x["hour"]): x for x in forward.board_rows(r)}
        y = r["tmax"] - r["tmax_fc"]
        age = ref - date.fromisoformat(r["date"]).toordinal()
        for H in DAY_HOURS:
            if str(H) not in fit["by_hour"] or r["station"] not in (fit["by_hour"][str(H)].get("stations") or {}):
                continue
            p = board._composite_at(br, r["station"], fit, H)
            if p is not None:
                res.setdefault((r["station"], H), []).append((y - p["total_c"], 0.5 ** (age / DAY_HALF_LIFE_DAYS)))
    out: dict[str, dict[str, float]] = {}
    for (s, H), xs in res.items():
        r_, w = np.array([x[0] for x in xs]), np.array([x[1] for x in xs])
        n_eff = float(w.sum() ** 2 / (w ** 2).sum())
        own = fit["by_hour"][str(H)]["stations"][s]
        out.setdefault(s, {})[str(H)] = round(float(own["icpt_c"]) + n_eff / (n_eff + K_SHRINK) * _wmedian(r_, w), 4)
    return out


# M18 (reading_m18_20261113*, user 2026-11-13 「做」): yesterday's maximum error at 0..8 h.
AR_CAP_C = 3.0
AR_MEAN_HALF_LIFE_DAYS = 14.0
AR_FIT_DAYS = 180


def ar_entry(D: "e.Data", fit: dict, before: str, pending: list[dict]) -> dict:
    """``ymean``: each station's EW14 mean of y over the closed days before ``before`` (store and pending).
    ``beta``: per hour, the fleet's least-squares slope through the origin of (y - the 0..8 h card as the
    daily entries make it, read through d-2) on the capped (yesterday's y - EW14 mean through d-2), over
    the AR_FIT_DAYS before ``before``."""

    day_str = np.array(D.dates)[D.day]
    ordn = np.array([date.fromisoformat(x).toordinal() for x in day_str])
    ref = date.fromisoformat(before).toordinal()
    keep = ordn < ref
    phys_c = fit.get("phys", {}).get("c", {})
    ymean: dict[str, float] = {}
    num = {H: 0.0 for H in HOURS}
    den = {H: 0.0 for H in HOURS}
    for i, s in enumerate(D.stations):
        idx = np.flatnonzero(keep & (D.st == i))
        if idx.size < 5:
            continue
        idx = idx[np.argsort(ordn[idx])]
        o, y = ordn[idx], D.y[idx]
        extra = sorted((date.fromisoformat(r["date"]).toordinal(), r["tmax"] - r["tmax_fc"]) for r in pending
                       if r["station"] == s and r["date"] < before)
        oa = np.concatenate([o, [x[0] for x in extra]]); ya = np.concatenate([y, [x[1] for x in extra]])
        w = 0.5 ** ((ref - oa) / AR_MEAN_HALF_LIFE_DAYS)
        ymean[s] = round(float((w * ya).sum() / w.sum()), 4)
        dev = np.zeros(len(o))
        recent = np.flatnonzero(o >= ref - AR_FIT_DAYS)
        cuts = np.searchsorted(o, o - 1)                    # days <= d-2
        for j in recent:
            c = cuts[j]
            if j == 0 or o[j - 1] != o[j] - 1 or c < 5:
                continue
            wj = 0.5 ** ((o[j] - o[:c]) / AR_MEAN_HALF_LIFE_DAYS)
            dev[j] = min(AR_CAP_C, max(-AR_CAP_C, y[j - 1] - float((wj * y[:c]).sum() / wj.sum())))
        for H in HOURS:
            own = ((fit["by_hour"].get(str(H)) or {}).get("stations") or {}).get(s)
            if not own:
                continue
            X = np.column_stack([D.F[H][idx], float(phys_c.get(s, fit["phys"].get("fleet_c", 0.0))) * D.G[H][idx]])
            r = y - X @ np.array(own["coef"], float)
            for j in recent:
                c = cuts[j]
                if dev[j] == 0.0:
                    continue
                wj = 0.5 ** ((o[j] - o[:c]) / HALF_LIFE_DAYS)
                k = float(wj.sum() ** 2 / (wj ** 2).sum()); k = k / (k + K_SHRINK)
                base = k * float((wj * r[:c]).sum() / wj.sum()) + (1 - k) * float(own["icpt_c"])
                num[H] += (r[j] - base) * dev[j]
                den[H] += dev[j] ** 2
    return {"cap_c": AR_CAP_C, "ymean": ymean,
            "beta": {str(H): round(num[H] / den[H], 4) for H in HOURS if den[H] > 0}}


def main() -> int:
    import argparse  # noqa: PLC0415

    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", type=int, default=0)
    args = ap.parse_args()
    rows = json.loads(e.DAYS.read_text())
    e.CHECK_HOURS = HOURS
    D = e.Data(rows)
    fit = _fit()
    pend = pending_rows()
    try:
        state = json.loads(OUT.read_text())
    except (OSError, ValueError):
        state = {"entries": {}}
    today = datetime.now(timezone.utc).date()
    for back in range(args.backfill, -1, -1):
        serve_from = (today - timedelta(days=back)).isoformat()
        got = entry(D, fit, serve_from, pend)
        for s, hours in day_entry(rows, fit, serve_from).items():
            got.setdefault(s, {}).update(hours)
        if got:
            state["entries"][serve_from] = {"fit_version": fit.get("version"), "stations": got,
                                            "ar": ar_entry(D, fit, serve_from, pend)}
    keys = sorted(state["entries"])[-KEEP:]
    state = {"schema": "tmax_composite_night_icpt_v1",
             "method": f"0..8 h: EW{int(HALF_LIFE_DAYS)} residual mean shrunk to the card's intercept (k={K_SHRINK:g}); "
                       f"9..23 h: the intercept plus the shrunk weighted median (half-life {int(DAY_HALF_LIFE_DAYS)} d) of settled - card",
             "lineage": "docs/research/tmax_physics_m3_eval_20261021 PROTOCOL_M12 (b095b538), reading_m12; half-life PROTOCOL_M16 (9b36727a), reading_m16; 9..23 h PROTOCOL_M17 (635da794), reading_m17; yesterday's error PROTOCOL_M18 (4611136a), reading_m18",
             "fit_version": fit.get("version"), "written_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "newest_store_day": max(D.dates), "newest_pending_day": max((r["date"] for r in pend), default=None),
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
