"""Day-ahead low cloud, captured daily because nobody archives it (user 2026-11-06 「开始存低云预报」).

Open-Meteo's previous-runs archive answers ``cloud_cover_low_previous_day1`` with nulls only (checked
2026-11-06, ZUUU 2026-09-01..11-06: 1608 of 1608 hours null), so the low-cloud half of 「实况对比预报」
(PROTOCOL_M14 §1) cannot be backfilled.  Once a day this asks the forecast API -- best_match, the
board's model -- for every fleet station's hourly ``cloud_cover_low`` and ``cloud_cover`` over its
next two local days, and keeps them with the capture time and the lead in hours, in
``forecast_lowcloud_capture`` of the M1 store.  One multi-location call, charged to the research
lane of the quota ledger before it is made.  A reader of the network only; writes the M1 store.

    .venv/bin/python docs/research/tmax_physics_m1_ingest_20261020/capture_lowcloud.py
"""

from __future__ import annotations

import json
import ssl
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import store  # noqa: E402

from bayes_basket_target import open_meteo_quota as quota  # noqa: E402
from bayes_basket_target.station_registry import _COORDINATES  # noqa: E402

ENDPOINT = "https://api.open-meteo.com/v1/forecast"
SOURCE = "OPEN_METEO_BEST_MATCH_CAPTURE_aggregator"


def main() -> int:
    tz = store.timezones()
    stations = [s for s in sorted(_COORDINATES) if s in tz]
    now = datetime.now(timezone.utc).replace(microsecond=0)
    quota.charge("research", len(stations))
    q = {"latitude": ",".join(str(_COORDINATES[s][0]) for s in stations),
         "longitude": ",".join(str(_COORDINATES[s][1]) for s in stations),
         "hourly": "cloud_cover_low,cloud_cover", "forecast_days": 4, "timezone": "UTC"}
    ctx = ssl.create_default_context(cafile=__import__("certifi").where())
    req = urllib.request.Request(ENDPOINT + "?" + urllib.parse.urlencode(q), headers={"User-Agent": "weather-research-m1"})
    try:
        got = json.loads(urllib.request.urlopen(req, timeout=120, context=ctx).read(50 * 1024 * 1024))
    except urllib.error.HTTPError as exc:
        body = exc.read(2000).decode("utf-8", "replace")
        if quota.classify(body, exc.code) == "day":
            quota.mark_exhausted()
        raise SystemExit(f"http {exc.code}: {body[:200]}")
    got = got if isinstance(got, list) else [got]
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    for st, r in zip(stations, got):
        zone = ZoneInfo(tz[st])
        # The next two local days: the lead to the next one runs 0..24 h at a station near its
        # midnight and 10..34 h at one past noon, so both are kept and a reading later picks, per
        # valid hour, the capture whose lead is nearest the day-ahead basis it compares against.
        today = now.astimezone(zone).date()
        keep = {today + timedelta(days=1), today + timedelta(days=2)}
        h = r.get("hourly") or {}
        for t, low, tot in zip(h.get("time") or [], h.get("cloud_cover_low") or [], h.get("cloud_cover") or []):
            valid = datetime.fromisoformat(t).replace(tzinfo=timezone.utc)
            if valid.astimezone(zone).date() not in keep:
                continue
            rows.append((st, valid.strftime("%Y-%m-%dT%H:%MZ"), stamp, round((valid - now).total_seconds() / 3600, 2),
                         low, tot, SOURCE))
    conn = store.connect()
    conn.executemany("INSERT OR REPLACE INTO forecast_lowcloud_capture VALUES (?,?,?,?,?,?,?)", rows)
    store.mark(conn, "lowcloud_capture", stamp[:10], "ok", f"{len(rows)} values, {len(stations)} stations")
    conn.commit()
    conn.close()
    print("captured", len(rows), "hours for", len(stations), "stations at", stamp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
