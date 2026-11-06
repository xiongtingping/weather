#!/usr/bin/env python3
"""The station board's 历史同日 card from the airport's own reports (user 2026-11-06 「改用机场实测」:
ERA5's grid cell read ZUUU 2021-11-07 as 8.0 C, the airport's METARs 10.0 C).

For every fleet station, IEM's ASOS/METAR archive (routine and special reports, local time from the
settlement-timezone binding) for 2016..last year: the local day's highest reported temperature, kept
only when reports cover at least 18 distinct local hours and the highest is within 6 C of the
second-highest report (a lone spike is dropped, not trusted).  Written to
data/runtime/same_day_climatology_metar_v1.json as station -> "MM-DD" -> [[year, tmax_c], ...].
A reader of IEM (aggregator_republisher) and of the SSOT's timezone binding; writes that file only.
Board display only, never a model input.

    python3 scripts/build_same_day_climatology_metar.py [--stations ZUUU,KLGA] [--first-year 2016]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import ssl
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SSOT = ROOT / "data" / "bayes_basket_target_ssot.db"
OUT = ROOT / "data" / "runtime" / "same_day_climatology_metar_v1.json"
URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
MIN_HOURS = 18
MAX_SPIKE_C = 6.0
MAX_BYTES = 80 * 1024 * 1024
_SSL = ssl.create_default_context(cafile=__import__("certifi").where())


def stations_and_zones() -> dict[str, str]:
    conn = sqlite3.connect(f"file:{SSOT}?mode=ro", uri=True, timeout=60.0)
    try:
        listed = [r[0] for r in conn.execute(
            "SELECT DISTINCT station_id FROM calibration_station_same_day_climatology WHERE station_id<>''")]
        zones = dict(conn.execute("SELECT station_id, settlement_timezone FROM calibration_station_market_timezone_binding"))
    finally:
        conn.close()
    return {s: zones[s] for s in listed if s in zones}


def fetch(station: str, zone: str, first: int, last: int) -> list[tuple[str, int, float]]:
    params = [("station", station), ("data", "tmpf"), ("year1", first), ("month1", 1), ("day1", 1),
              ("year2", last + 1), ("month2", 1), ("day2", 1), ("tz", zone), ("format", "onlycomma"),
              ("latlon", "no"), ("missing", "M"), ("trace", "T"), ("direct", "no"),
              ("report_type", 3), ("report_type", 4)]
    req = urllib.request.Request(URL + "?" + urllib.parse.urlencode(params), headers={"User-Agent": "weather-board-climatology"})
    raw = urllib.request.urlopen(req, timeout=600, context=_SSL).read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise RuntimeError("response over the size bound")
    out = []
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8", "replace"))):
        t = row.get("tmpf")
        if t in (None, "", "M"):
            continue
        valid = row["valid"]
        out.append((valid[:10], int(valid[11:13]), (float(t) - 32.0) * 5.0 / 9.0))
    return out


def daily_max(obs: list[tuple[str, int, float]]) -> dict[str, float]:
    by_day: dict[str, list[tuple[int, float]]] = defaultdict(list)
    for day, hour, c in obs:
        by_day[day].append((hour, c))
    out = {}
    for day, xs in by_day.items():
        if len({h for h, _ in xs}) < MIN_HOURS:
            continue
        vals = sorted((c for _, c in xs), reverse=True)
        if len(vals) > 1 and vals[0] - vals[1] > MAX_SPIKE_C:
            continue
        out[day] = round(vals[0], 1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stations", default="")
    ap.add_argument("--first-year", type=int, default=2016)
    args = ap.parse_args()
    zones = stations_and_zones()
    if args.stations:
        zones = {s: zones[s] for s in args.stations.split(",") if s in zones}
    last = datetime.now(timezone.utc).year - 1
    try:
        state = json.loads(OUT.read_text())
    except (OSError, ValueError):
        state = {"stations": {}}
    report = {}
    for st, zone in sorted(zones.items()):
        try:
            days = daily_max(fetch(st, zone, args.first_year, last))
        except Exception as exc:  # noqa: BLE001 -- the station keeps what it had; the rest go on
            report[st] = f"failed: {type(exc).__name__}: {str(exc)[:80]}"
            continue
        md: dict[str, list[list[float]]] = defaultdict(list)
        for day, v in sorted(days.items()):
            md[day[5:]].append([int(day[:4]), v])
        state["stations"][st] = dict(md)
        report[st] = f"{len(days)} days, {min(days)[:4] if days else '-'}..{max(days)[:4] if days else '-'}"
        print(st, report[st], flush=True)
        time.sleep(2.0)
    state.update({"schema": "same_day_climatology_metar_v1",
                  "source": "IEM ASOS/METAR archive (routine + special reports), aggregator_republisher",
                  "rule": f"local-day max of reported temperature; >= {MIN_HOURS} local hours reported; "
                          f"max within {MAX_SPIKE_C:g} C of the second-highest report",
                  "years": [args.first_year, last], "built_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")))
    tmp.replace(OUT)
    failed = {k: v for k, v in report.items() if v.startswith("failed")}
    print("written", OUT, len(state["stations"]), "stations;", "failed:", failed or "none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
