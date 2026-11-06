"""Entry P&L reading (PROTOCOL.md): every estimate combination x entry hour, bought at the book's ask
then; chosen on the first half of the event days, judged on the second.  Read only: the
estimate_hit cache and the SSOT's committed official WS snapshots.  Writes reading_<utc>.json here.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, time as dtime, timedelta, timezone
from itertools import combinations
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from bayes_basket_target import estimate_hit_readings as E  # noqa: E402

HOURS = range(10, 17)
METHODS = ("member_bayes", "D0", "MOS", "P1", "market", "WRF", "best_match")
FEE_RATE = 0.05
MIN_N = 30
DB = ROOT / "data" / "bayes_basket_target_ssot.db"


def main() -> int:
    cache = json.loads(E.CACHE_PATH.read_text())
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=60)
    conn.execute("PRAGMA query_only=1")
    zones = E._zones(conn)
    window = timedelta(minutes=E.MARKET_WINDOW_MIN)
    asks: dict[tuple[str, str, int], dict[str, float]] = {}
    rows = []
    for key, v in cache.items():
        if not v or not v.get("truth") or not v.get("curve"):
            continue
        st, day = key.split("|")
        if st not in zones:
            continue
        for H in HOURS:
            at = datetime.combine(datetime.fromisoformat(day).date(), dtime(H), zones[st]).astimezone(timezone.utc)
            r = conn.execute(
                "SELECT buckets_json FROM basket_official_ws_snapshot WHERE station_id=? AND event_date=? AND state='COMMITTED'"
                " AND observed_at<=? AND observed_at>=? ORDER BY observed_at DESC LIMIT 1",
                (st, day, E._iso(at), E._iso(at - window))).fetchone()
            book = {}
            for b in json.loads(r[0]) if r and r[0] else []:
                a = b.get("best_ask")
                if b.get("ask_available", True) and a is not None:
                    book[str(b["bucket"])] = float(a)
            asks[(st, day, H)] = book
        rows.append((st, day, v))
    conn.close()
    days = sorted({d for _, d, _ in rows})
    half = days[: len(days) // 2]
    trades: dict[tuple[tuple[str, ...], int], list[tuple[str, float, float]]] = defaultdict(list)   # -> (day, pnl, cost)
    for st, day, v in rows:
        for H in HOURS:
            c = v["curve"].get(str(H)) or {}
            book = asks[(st, day, H)]
            for k in range(1, 6):
                for combo in combinations(METHODS, k):
                    if k == 1 and combo != ("market",):
                        continue   # the market's own mode alone is the yardstick
                    ps = [c.get(m) for m in combo]
                    if any(p is None for p in ps) or len(set(ps)) != 1:
                        continue
                    a = book.get(ps[0])
                    if a is None or a >= 0.99:
                        continue
                    fee = FEE_RATE * a * (1 - a)
                    trades[(combo, H)].append((day, (1.0 if ps[0] == v["truth"] else 0.0) - a - fee, a + fee))

    def summary(ts):
        if not ts:
            return None
        pnl = np.array([t[1] for t in ts]); cost = np.array([t[2] for t in ts])
        return {"n": len(ts), "pnl_per_share": round(float(pnl.mean()), 4), "roi": round(float(pnl.sum() / cost.sum()), 4),
                "hit": round(float(np.mean([t[1] + t[2] > 0.5 for t in ts])), 3), "avg_price": round(float(cost.mean()), 3)}

    def boot(ts, seed=20261106):
        by = defaultdict(list)
        for d, p, _ in ts:
            by[d].append(p)
        ds = sorted(by)
        rng = np.random.default_rng(seed)
        out = []
        for _ in range(2000):
            pick = rng.integers(0, len(ds), len(ds))
            xs = [p for i in pick for p in by[ds[i]]]
            out.append(np.mean(xs))
        lo, hi = np.percentile(out, [2.5, 97.5])
        return [round(float(lo), 4), round(float(hi), 4)]

    sel, test = {}, {}
    for key, ts in trades.items():
        a = [t for t in ts if t[0] in half]
        b = [t for t in ts if t[0] not in half]
        if len(a) >= MIN_N:
            sel[key] = summary(a)
        test[key] = b
    ranked = sorted(sel.items(), key=lambda kv: -kv[1]["pnl_per_share"])
    best = ranked[0][0] if ranked else None
    name = lambda k: " + ".join(k[0]) + f" @ {k[1]}h"  # noqa: E731
    out = {"protocol": "PROTOCOL.md", "written_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "days": [days[0], days[-1]], "selection_days": [half[0], half[-1]], "test_days": [days[len(half)], days[-1]],
           "fee_rate": FEE_RATE,
           "chosen": name(best) if best else None,
           "chosen_selection": sel.get(best), "chosen_test": summary(test.get(best, [])),
           "chosen_test_ci95_pnl_per_share": boot(test[best]) if best and test.get(best) else None,
           "top_selection": [{"combo": name(k), **s, "test": summary(test.get(k, []))} for k, s in ranked[:15]],
           "market_alone_all_days": {str(H): summary(trades.get((("market",), H), [])) for H in HOURS},
           "all_days_by_combo_hour": {name(k): summary(ts) for k, ts in trades.items() if len(ts) >= 2 * MIN_N}}
    path = HERE / f"reading_{out['written_at_utc'].replace(':', '').replace('-', '')}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps({k: out[k] for k in ("days", "selection_days", "test_days", "chosen", "chosen_selection", "chosen_test",
                                          "chosen_test_ci95_pnl_per_share", "market_alone_all_days")}, ensure_ascii=False, indent=1))
    print("top selection:")
    for r in out["top_selection"]:
        print(" ", r["combo"], r["n"], r["pnl_per_share"], r["roi"], "| test", r["test"])
    print("written", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
