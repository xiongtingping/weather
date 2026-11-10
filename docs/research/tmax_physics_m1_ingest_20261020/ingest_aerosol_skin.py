"""Aerosol and surface skin temperature history for the M1 store (user 2026-11-10
「补」, after PROTOCOL_M15 found neither in the store).  The board's own sources:

  * ``cams`` -- CAMS aerosol optical depth (550 nm) and dust (µg/m³), hourly,
    every fleet station, through Open-Meteo's air-quality API (the board's
    aerosol forecast, ``station_day_board._open_meteo_aerosol``); a model
    analysis/forecast, ``aggregator_republisher`` -> ``aerosol_cams_hourly``.
    One unit = one 14-day window for all stations (one weight per location),
    charged to its own time-boxed quota lane before the call.
  * ``goes`` -- NOAA GOES ABI L2 measured skin temperature (``LST2KMF``,
    clear sky, 3x3 px, DQF<=1) and aerosol optical depth (``AODF``, 5x5 px,
    DQF<=1) at local 09/11/13/15 h for the Americas stations the board reads
    from GOES (``SKIN_LON_WEST < lon < SKIN_LON_EAST``) -> ``goes_surface_hourly``.
    GOES-East is GOES-16 up to 2025-04-07 and GOES-19 after; GOES-West
    (west of 110W) is GOES-18.  One unit = one bucket x one UTC hour; each
    file is opened once for every station in it.

Resumable via ``fetch_log``; budgeted foreground runs (``--budget`` seconds).
Research only: nothing here feeds P0/P1, a lane or an order.

    .venv/bin/python docs/research/tmax_physics_m1_ingest_20261020/ingest_aerosol_skin.py --task cams
    .venv/bin/python docs/research/tmax_physics_m1_ingest_20261020/ingest_aerosol_skin.py --task goes --budget 540
"""

from __future__ import annotations

import argparse
import json
import ssl
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import store  # noqa: E402

from bayes_basket_target import goes_surface_radiation as goes  # noqa: E402
from bayes_basket_target import open_meteo_quota as quota  # noqa: E402
from bayes_basket_target.station_day_board import OPEN_METEO_AIR_QUALITY, SKIN_LON_EAST, SKIN_LON_WEST  # noqa: E402
from bayes_basket_target.station_registry import _COORDINATES  # noqa: E402

LANE = "research_tmax_m15"
WINDOW_DAYS = 14
GOES_HOURS = (9, 11, 13, 15)
EAST_SWITCH = datetime(2025, 4, 7, tzinfo=timezone.utc)
THREADS = 8

SCHEMA = """
CREATE TABLE IF NOT EXISTS aerosol_cams_hourly (
  station TEXT NOT NULL, valid_utc TEXT NOT NULL, aod REAL, dust_ugm3 REAL, source TEXT NOT NULL,
  PRIMARY KEY (station, valid_utc, source));
CREATE TABLE IF NOT EXISTS goes_surface_hourly (
  station TEXT NOT NULL, hour_utc TEXT NOT NULL, kind TEXT NOT NULL, value REAL, source TEXT NOT NULL,
  scan_key TEXT, PRIMARY KEY (station, hour_utc, kind));
"""
_SSL = ssl.create_default_context(cafile=__import__("certifi").where())


# --- CAMS -----------------------------------------------------------------
def cams(conn, budget_s: float, t0: float) -> str:
    stations = sorted(_COORDINATES)
    end = datetime.now(timezone.utc).date() - timedelta(days=1)
    have = store.done(conn, "cams")
    d = date.fromisoformat(store.START)
    while d <= end:
        a, b = d, min(end, d + timedelta(days=WINDOW_DAYS - 1))
        d += timedelta(days=WINDOW_DAYS)
        unit = a.isoformat()
        if unit in have:
            continue
        if time.time() - t0 > budget_s or not store.disk_ok():
            return "budget"
        try:
            quota.charge(LANE, len(stations))
        except quota.QuotaRefused as exc:
            return f"quota refused: {exc}"
        q = {"latitude": ",".join(str(_COORDINATES[s][0]) for s in stations),
             "longitude": ",".join(str(_COORDINATES[s][1]) for s in stations),
             "hourly": "aerosol_optical_depth,dust", "start_date": a.isoformat(), "end_date": b.isoformat(),
             "timezone": "UTC"}
        req = urllib.request.Request(OPEN_METEO_AIR_QUALITY + "?" + urllib.parse.urlencode(q),
                                     headers={"User-Agent": "weather-research-m1"})
        try:
            got = json.loads(urllib.request.urlopen(req, timeout=180, context=_SSL).read(100 * 1024 * 1024))
        except urllib.error.HTTPError as exc:
            body = exc.read(2000).decode("utf-8", "replace")
            if quota.classify(body, exc.code) == "day":
                quota.mark_exhausted()
            store.mark(conn, "cams", unit, "error", f"http {exc.code}: {body[:200]}")
            conn.commit()
            continue
        except Exception as exc:  # noqa: BLE001 -- retried next run
            store.mark(conn, "cams", unit, "error", f"{type(exc).__name__}: {exc}")
            conn.commit()
            continue
        got = got if isinstance(got, list) else [got]
        rows = []
        for st, r in zip(stations, got):
            h = r.get("hourly") or {}
            for t, aod, dust in zip(h.get("time") or [], h.get("aerosol_optical_depth") or [], h.get("dust") or []):
                rows.append((st, t + ":00Z", aod, dust, "OPEN_METEO_CAMS_aggregator"))
        conn.executemany("INSERT OR REPLACE INTO aerosol_cams_hourly VALUES (?,?,?,?,?)", rows)
        store.mark(conn, "cams", unit, "ok", f"{len(rows)} rows")
        conn.commit()
        time.sleep(1.0)
    return "complete"


# --- GOES -----------------------------------------------------------------
def americas() -> list[str]:
    return sorted(s for s, (_lat, lon) in _COORDINATES.items() if SKIN_LON_WEST < lon < SKIN_LON_EAST)


def bucket(lon: float, instant: datetime) -> str:
    if lon < -110.0:
        return "noaa-goes18"
    return "noaa-goes16" if instant < EAST_SWITCH else "noaa-goes19"


def goes_units(tz: dict[str, str], start: date, end: date) -> dict[tuple[str, str], list[str]]:
    """(bucket, UTC hour ISO) -> stations."""

    out: dict[tuple[str, str], list[str]] = {}
    for st in americas():
        lon = _COORDINATES[st][1]
        zone = ZoneInfo(tz[st])
        d = start
        while d <= end:
            for h in GOES_HOURS:
                at = datetime(d.year, d.month, d.day, h, tzinfo=zone).astimezone(timezone.utc)
                out.setdefault((bucket(lon, at), at.strftime("%Y-%m-%dT%H:%M:%SZ")), []).append(st)
            d += timedelta(days=1)
    return out


def _read_many(bkt: str, product: str, var: str, half: int, max_dqf: int, instant: datetime,
               stations: list[str]) -> tuple[str | None, dict[str, float | None]]:
    """goes._read_box for several stations on one opened file."""

    import h5py  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    scan = goes._scan_near(bkt, instant, product)
    if scan is None:
        return None, {}
    key, size = scan
    out: dict[str, float | None] = {}
    with h5py.File(goes._RangeFile(f"https://{bkt}.s3.amazonaws.com/{key}", size), "r") as handle:
        xs, ys, ds = handle["x"], handle["y"], handle[var]
        sf = float(np.asarray(ds.attrs["scale_factor"]).ravel()[0])
        ao = float(np.asarray(ds.attrs.get("add_offset", [0.0])).ravel()[0])
        fill = np.asarray(ds.attrs.get("_FillValue")).ravel()
        n_y, n_x = ds.shape
        for st in stations:
            lat, lon = _COORDINATES[st]
            grid = goes._fixed_grid(lat, lon, handle["goes_imager_projection"])
            if grid is None:
                out[st] = None
                continue
            col = round((grid[0] - float(xs.attrs["add_offset"][0])) / float(xs.attrs["scale_factor"][0]))
            line = round((grid[1] - float(ys.attrs["add_offset"][0])) / float(ys.attrs["scale_factor"][0]))
            if not (half <= col < n_x - half and half <= line < n_y - half):
                out[st] = None
                continue
            box = (slice(line - half, line + half + 1), slice(col - half, col + half + 1))
            raw = ds[box].astype(float)
            if fill.size:
                raw[raw == fill[0]] = np.nan
            raw[handle["DQF"][box] > max_dqf] = np.nan
            good = (raw * sf + ao)[np.isfinite(raw)]
            out[st] = None if not good.size else float(good.mean())
    return key, out


def _goes_unit(bkt: str, at_iso: str, stations: list[str]) -> list[tuple]:
    at = datetime.fromisoformat(at_iso.replace("Z", "+00:00"))
    rows = []
    key, lst = _read_many(bkt, goes.LST_PRODUCT, "LST", goes.LST_HALF_BOX, goes.LST_MAX_DQF, at, stations)
    for st in stations:
        v = lst.get(st)
        rows.append((st, at_iso, "lst_c", None if v is None else round(v - 273.15, 2), f"{bkt}:{goes.LST_PRODUCT}", key))
    key, aod = _read_many(bkt, goes.AOD_PRODUCT, "AOD", goes.HALF_BOX, goes.AOD_MAX_DQF, at, stations)
    for st in stations:
        v = aod.get(st)
        rows.append((st, at_iso, "aod", None if v is None else round(max(v, 0.0), 3), f"{bkt}:{goes.AOD_PRODUCT}", key))
    return rows


def goes_run(conn, budget_s: float, t0: float) -> str:
    goes.MAX_FETCH_BYTES = 96 * 1024 * 1024
    tz = store.timezones()
    end = datetime.now(timezone.utc).date() - timedelta(days=1)
    todo = goes_units(tz, date.fromisoformat(store.START), end)
    have = store.done(conn, "goes_surface")
    pending = [(k, v) for k, v in sorted(todo.items(), key=lambda kv: kv[0][1], reverse=True)
               if f"{k[0]}|{k[1]}" not in have]
    print(f"goes units: {len(todo)} total, {len(pending)} pending")
    done_n = 0
    with ThreadPoolExecutor(THREADS) as pool:
        i = 0
        while i < len(pending):
            if time.time() - t0 > budget_s or not store.disk_ok():
                return f"budget ({done_n} units this run, {len(pending) - i} left)"
            batch = pending[i:i + THREADS * 4]
            i += len(batch)
            futs = {pool.submit(_goes_unit, b, at, sts): (b, at) for (b, at), sts in batch}
            for fut, (b, at) in futs.items():
                unit = f"{b}|{at}"
                try:
                    rows = fut.result(timeout=600)
                    conn.executemany("INSERT OR REPLACE INTO goes_surface_hourly VALUES (?,?,?,?,?,?)", rows)
                    store.mark(conn, "goes_surface", unit, "ok", f"{sum(r[3] is not None for r in rows)} values")
                    done_n += 1
                except Exception as exc:  # noqa: BLE001 -- retried next run
                    store.mark(conn, "goes_surface", unit, "error", f"{type(exc).__name__}: {str(exc)[:200]}")
            conn.commit()
    return f"complete ({done_n} units this run)"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True, choices=("cams", "goes"))
    ap.add_argument("--budget", type=float, default=540.0)
    args = ap.parse_args()
    t0 = time.time()
    conn = store.connect()
    conn.executescript(SCHEMA)
    state = cams(conn, args.budget, t0) if args.task == "cams" else goes_run(conn, args.budget, t0)
    print(args.task, state)
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
