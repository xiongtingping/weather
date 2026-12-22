#!/usr/bin/env python3
"""Is the family's next global run out?  The deterministic capture's doorbell.

Charter 201, the same doorbell charter 152 gave CMA: the capture writes the
SSOT and lives on the sweep queue at a six-hourly product's half cadence,
which the queue's drain rate pays for (``test_the_ssot_sweep_queue_fits_its_
drain_rate``); a run can land anywhere in that window.  So this pass asks the
cheap question per product -- is the newest run the lane still wants
published? -- with SSOT ``mode=ro`` and one request each (AIFS: one index
read on the GCS mirror; relays: one one-location one-hour call, charged to
the Open-Meteo budget), and writes one JSON file.  The daemon makes the
capture due when a product's answer turns yes (``honour_deterministic_probe``).
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DB = ROOT / "data" / "bayes_basket_target_ssot.db"
STATE = ROOT / "data" / "runtime" / "deterministic_run_probe.json"
# Charter 267 (二): native deterministic products ring the same bell;
# IFS9KM/UKMO10 Open-Meteo relays retired on 2026-11-30.
PRODUCTS = ("AIFS", "IFS_HRES", "GFS", "AIGFS", "GDPS", "ICON_GLOBAL", "ARPEGE", "UKMO_GLOBAL", "GFS_SFLUX", "GFS_HOURLY", "AURO_IFS", "WN3_0P05")
# Twelve independent HTTP probes serially take ~58 s even with zero retries
# (measured 2026-11-24) and cross the 120 s sweep timeout on any cold-boot or
# single-source stall.  Plan all twelve off SSOT first (~2 s), close the DB so
# no WAL frame is pinned across network I/O, then probe concurrently.
PROBE_WORKERS = 6


def main() -> int:
    from bayes_basket_target import aifs_single_point_archive as aifs  # noqa: PLC0415
    from bayes_basket_target import native_deterministic_point_archive as native  # noqa: PLC0415
    from bayes_basket_target import open_meteo_quota  # noqa: PLC0415
    from bayes_basket_target.network_retry import (  # noqa: PLC0415
        is_network_error, note_network_failure,
    )
    from bayes_basket_target import open_meteo_relay_archive as relay  # noqa: PLC0415
    from bayes_basket_target import weathernext_point_archive as wn3  # noqa: PLC0415
    from bayes_basket_target.deterministic_forecast_family import (  # noqa: PLC0415
        product_roster,
    )
    from bayes_basket_target.regional_point_lane import (  # noqa: PLC0415
        NATIVE_DETERMINISTIC_PRODUCTS, RELAY_PRODUCTS, plan_p1,
    )

    now = datetime.now(timezone.utc)
    state: dict = {"checked_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "products": {}}
    tasks: list[tuple[str, datetime, tuple[float, float] | None]] = []
    try:
        conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
        try:
            for product in PRODUCTS:
                entry: dict = {"newest_wanted_run_utc": None, "published": False}
                state["products"][product] = entry
                try:
                    stations = product_roster(conn, product)
                    plan = plan_p1(conn, product=product, now=now, stations=stations, max_runs=2)
                    if not plan:
                        continue
                    newest = plan[0]["run_init"]
                    entry["newest_wanted_run_utc"] = newest.strftime("%Y-%m-%dT%H:%M:%SZ")
                    if product in RELAY_PRODUCTS:
                        if open_meteo_quota.exhausted(now):
                            entry["error"] = "open_meteo_day_exhausted"
                            continue
                        _station, lat, lon, _zone = stations[0]
                        tasks.append((product, newest, (lat, lon)))
                    elif product in ("AIFS", "WN3_0P05") or product in NATIVE_DETERMINISTIC_PRODUCTS:
                        tasks.append((product, newest, None))
                except Exception as exc:  # noqa: BLE001 -- a failed probe only means "ask again"
                    entry["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        finally:
            conn.close()

        if tasks:
            # Initialise shared httpx clients on the main thread before fan-out.
            if any(p == "AIFS" for p, _, _ in tasks):
                aifs._client()
            if any(p in NATIVE_DETERMINISTIC_PRODUCTS for p, _, _ in tasks):
                native._client()
            if any(p in RELAY_PRODUCTS for p, _, _ in tasks):
                relay._client()
            if any(p == "WN3_0P05" for p, _, _ in tasks):
                wn3._pool()

            def _probe_one(
                product: str, newest: datetime, point: tuple[float, float] | None,
            ) -> tuple[str, bool | None, str | None, BaseException | None]:
                last_exc: BaseException | None = None
                for attempt in range(2):
                    try:
                        if product == "AIFS":
                            return (product, bool(aifs.run_published(newest)), None, None)
                        if product == "WN3_0P05":
                            return (product, bool(wn3.run_published(newest)), None, None)
                        if product in NATIVE_DETERMINISTIC_PRODUCTS:
                            return (product, bool(native.run_published(product, newest)), None, None)
                        assert point is not None
                        return (product, bool(relay.run_published(product, newest, point)), None, None)
                    except Exception as exc:  # noqa: BLE001 -- a failed probe only means "ask again"
                        last_exc = exc
                        if attempt == 0 and is_network_error(exc):
                            time.sleep(1.0)
                            continue
                        return (product, None, f"{type(exc).__name__}: {str(exc)[:120]}", exc)
                assert last_exc is not None
                return (product, None, f"{type(last_exc).__name__}: {str(last_exc)[:120]}", last_exc)

            with ThreadPoolExecutor(max_workers=min(PROBE_WORKERS, len(tasks))) as pool:
                futures = [pool.submit(_probe_one, p, n, pt) for p, n, pt in tasks]
                for future in as_completed(futures):
                    product, published, error, exc = future.result()
                    entry = state["products"][product]
                    if error is not None:
                        entry["error"] = error
                        if exc is not None and is_network_error(exc):
                            note_network_failure(f"{product} {error}")
                    else:
                        entry["published"] = bool(published)
    except Exception as exc:  # noqa: BLE001
        state["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    finally:
        aifs.close_client()
        native.close_client()
        relay.close_client()
        wn3.close_client()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True))
    tmp.replace(STATE)
    for product, entry in state["products"].items():
        print(f"{product} 探测：想要 {entry.get('newest_wanted_run_utc') or '—'}，"
              f"{'已发布' if entry.get('published') else '未发布'}"
              + (f"（{entry['error']}）" if entry.get("error") else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
