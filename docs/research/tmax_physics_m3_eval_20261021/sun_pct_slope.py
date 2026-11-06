"""Per station: how much the day's maximum moves per 1% of sunshine above/below the forecast
(user 2026-11-06 「单纯从日照/辐射的实况对比预报这一项，5%、10%、15%、20%等分别对最高温有多少影响」,
then 「在这里卡片里把对温度的影响显式出来」).

x = 100 * (measured - day-ahead) / day-ahead shortwave summed 06..13 h (days with >= 1000 W h/m2
forecast, |x| <= 80); y = settled Tmax - day-ahead Tmax; both less the station's own mean; one
slope per station, shrunk to the fleet's with n/(n+100).  Sunshine alone, nothing else held:
a display rule of thumb, never a model input.  Writes config/ui/sun_pct_tmax_slope_v1.json.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import evaluate as e  # noqa: E402

LAST = 13
K = 100.0
OUT = e.ROOT / "config" / "ui" / "sun_pct_tmax_slope_v1.json"


def main() -> int:
    rows = json.loads(e.DAYS.read_text())
    st, x, y = [], [], []
    for r in rows:
        f = sum(r["sw_fc"][:LAST - 5]); o = sum(r["sw_obs"][:LAST - 5])
        if f < 1000:
            continue
        p = 100.0 * (o - f) / f
        if abs(p) > 80:
            continue
        st.append(r["station"]); x.append(p); y.append(r["tmax"] - r["tmax_fc"])
    st, x, y = np.array(st), np.array(x), np.array(y)
    xs, ys = x.copy(), y.copy()
    for s in np.unique(st):
        m = st == s
        xs[m] -= xs[m].mean(); ys[m] -= ys[m].mean()
    fleet = float((xs * ys).sum() / (xs ** 2).sum())
    stations = {}
    for s in np.unique(st):
        m = st == s
        own = float((xs[m] * ys[m]).sum() / max((xs[m] ** 2).sum(), 1e-9))
        n = int(m.sum())
        stations[str(s)] = {"c_per_pct": round(fleet + n / (n + K) * (own - fleet), 5), "n": n}
    out = {"schema": "sun_pct_tmax_slope_v1", "fitted_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "window": [min(r["date"] for r in rows), max(r["date"] for r in rows)],
           "x": "100 * (measured - day-ahead) / day-ahead shortwave, 06..13 h", "y": "settled Tmax - day-ahead Tmax",
           "note": "sunshine alone, station means removed, shrunk to the fleet (k=100); display only",
           "fleet_c_per_pct": round(fleet, 5), "stations": stations}
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print("fleet", round(fleet, 4), "ZUUU", stations.get("ZUUU"), "stations", len(stations))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
