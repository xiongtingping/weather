"""Charter 207: holes in the AWC reports we hold are re-asked, per station.

2026-09-21: AWC went quiet ~15:55Z-01:24Z and KORD's afternoon never arrived.
2026-11-12: the machine was off 08:44Z-01:00Z; the old clock-driven catch-up
read its hole from poll receipts the METAR fast lane had already refreshed,
never ran, and seven station-days settled on a morning.  The backfill now
reads the evidence itself.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import scripts.weather_basket_yes_daemon as daemon

NOW = datetime(2026, 11, 13, 1, 0, tzinfo=timezone.utc)


def _iso(stamp: datetime) -> str:
    return stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def db(rows: dict[str, list[datetime]]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE reported_trajectory_observations("
        "station_id TEXT, source_lane TEXT, valid_at TEXT)"
    )
    for station, stamps in rows.items():
        conn.executemany(
            "INSERT INTO reported_trajectory_observations VALUES(?,?,?)",
            [(station, "awc", _iso(stamp)) for stamp in stamps],
        )
    # Another lane's rows never stand in for AWC's.
    conn.execute(
        "INSERT INTO reported_trajectory_observations VALUES('KLGA','madis_hfmetar',?)",
        (_iso(NOW - timedelta(hours=10)),),
    )
    return conn


def hourly(start: datetime, end: datetime) -> list[datetime]:
    out, cursor = [], start
    while cursor <= end:
        out.append(cursor)
        cursor += timedelta(hours=1)
    return out


class Ingress:
    def __init__(self) -> None:
        self.polls: list[dict] = []

    def process_source_poll(self, poll, **_kwargs):
        self.polls.append(poll)
        return {"new_observation_count": len(poll.get("reports") or [])}


def fetcher(size: int = 5):
    asked: list[tuple[list[str], float]] = []

    def fetch(group, *, hours, timeout):
        asked.append((list(group), hours))
        return {
            "reports": [{"station_id": group[0], "raw_text": f"METAR {i}"} for i in range(size)],
            "transport": "official_awc_raw_metar_batch_direct",
        }

    return fetch, asked


HEALTHY = {"reports": [{"raw_text": "x"}], "station_errors": []}


def run(conn, stations, state, fetch, *, poll=HEALTHY, now=NOW):
    return daemon.awc_evidence_gap_backfill(
        conn, Ingress(), stations, state=state, main_poll=poll,
        now=now, fetch=fetch, sleep=lambda _s: None,
    )


def test_a_shutdown_hole_is_found_from_the_reports_held() -> None:
    # 2026-11-12 shape: reports to 08:20Z, nothing until 19:50Z, then hourly.
    stamps = hourly(NOW - timedelta(hours=40), datetime(2026, 11, 12, 8, 20, tzinfo=timezone.utc))
    stamps += hourly(datetime(2026, 11, 12, 19, 50, tzinfo=timezone.utc), NOW - timedelta(minutes=10))
    gaps = daemon.awc_station_gaps(db({"KLGA": stamps}), "KLGA", now=NOW)
    assert gaps == [(
        datetime(2026, 11, 12, 8, 0, tzinfo=timezone.utc),
        datetime(2026, 11, 12, 19, 50, tzinfo=timezone.utc),
    )]


def test_a_station_on_cadence_is_left_alone() -> None:
    conn = db({"EGLC": hourly(NOW - timedelta(hours=70), NOW - timedelta(minutes=20))})
    fetch, asked = fetcher()
    result = run(conn, ["EGLC"], {}, fetch)
    assert result["state"] == "idle"
    assert asked == []


def test_each_holed_station_is_asked_alone_back_to_its_oldest_hole() -> None:
    now_ok = hourly(NOW - timedelta(hours=60), NOW - timedelta(minutes=10))
    holed = [s for s in now_ok if not (NOW - timedelta(hours=17) < s < NOW - timedelta(hours=5))]
    conn = db({"KLGA": holed, "LTFM": holed, "EGLC": now_ok})
    fetch, asked = fetcher()
    result = run(conn, ["KLGA", "LTFM", "EGLC"], {}, fetch)
    assert result["state"] == "backfilled"
    assert sorted(group for group, _ in asked) == [["KLGA"], ["LTFM"]]
    # Oldest hole opens at NOW-17h: 17 hours plus one of margin.
    assert all(hours == 18 for _, hours in asked)
    assert result["new_observation_count"] == 10


def test_a_stale_tail_counts_as_a_hole() -> None:
    conn = db({"KMIA": hourly(NOW - timedelta(hours=30), NOW - timedelta(hours=6))})
    fetch, asked = fetcher()
    run(conn, ["KMIA"], {}, fetch)
    assert asked == [(["KMIA"], 7)]


def test_a_hole_awc_cannot_fill_is_not_asked_every_poll() -> None:
    stamps = [s for s in hourly(NOW - timedelta(hours=30), NOW - timedelta(minutes=5))
              if not (NOW - timedelta(hours=12) < s < NOW - timedelta(hours=8))]
    conn = db({"RKPK": stamps})
    fetch, asked = fetcher(size=0)
    state: dict = {}
    run(conn, ["RKPK"], state, fetch)
    state["next_pass_at"] = 0.0
    run(conn, ["RKPK"], state, fetch)
    assert len(asked) == 1  # inside the cooldown
    for _ in range(5):
        # Age every remembered attempt past the cooldown.
        for seen in state["attempts"].values():
            seen["at"] -= daemon.AWC_BACKFILL_RETRY_COOLDOWN
        state["next_pass_at"] = 0.0
        run(conn, ["RKPK"], state, fetch)
    assert len(asked) == daemon.AWC_BACKFILL_MAX_ATTEMPTS


def test_many_holed_stations_are_spread_over_successive_polls() -> None:
    stations = [f"K{i:03d}" for i in range(daemon.AWC_BACKFILL_MAX_STATIONS_PER_PASS + 5)]
    stale = hourly(NOW - timedelta(hours=30), NOW - timedelta(hours=10))
    conn = db({station: stale for station in stations})
    fetch, asked = fetcher()
    state: dict = {}
    first = run(conn, stations, state, fetch)
    assert first["stations_deferred"] == 5
    assert state["next_pass_at"] <= daemon.time.monotonic()  # due again at once
    run(conn, stations, state, fetch)
    assert sorted(group[0] for group, _ in asked) == sorted(stations)


def test_nothing_is_asked_while_awc_is_failing() -> None:
    conn = db({"KLGA": hourly(NOW - timedelta(hours=30), NOW - timedelta(hours=10))})
    fetch, asked = fetcher()
    result = run(conn, ["KLGA"], {}, fetch,
                 poll={"reports": [], "station_errors": ["KLGA:URLError"]})
    assert result["state"] == "deferred_source_unhealthy"
    assert asked == []
