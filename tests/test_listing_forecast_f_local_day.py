"""Regression test: listing_forecast_f.compute keeps local_today for western-hemisphere stations."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

from bayes_basket_target import listing_forecast_f as LF
from bayes_basket_target import listing_forecast_f_mos as M


def test_compute_includes_local_today_when_utc_rolls_over(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE calibration_regional_point_run (x INT)")
    s1, s2, gfs = M.SYSTEMS[0], M.SYSTEMS[1], M.GFS_SYSTEM_ID
    ukmo = M.UKMO_SYSTEM_ID
    # 2026-12-25T03:01Z is 2026-12-24T19:01 PST at KSFO (local_today < utc_today)
    # and 2026-12-25T11:01 CST at ZUUU (local_today == utc_today).
    now = datetime(2026, 12, 25, 3, 1, tzinfo=timezone.utc)
    days = [date(2026, 12, d) for d in range(10, 21)]
    truths = {}
    for st in ("KSFO", "KLAX", "ZUUU"):
        for d in days:
            truths[(st, d.isoformat())] = 15.0 if st != "ZUUU" else 10.0

    def fake_maxima(_conn, *, station_id, event_date, as_of_utc, settlement_timezone, systems=None):
        base = {
            s1: {"tmax_c": 14.5, "run_init_utc": "2026-12-24T18:00:00Z", "knowable_at_utc": "2026-12-24T23:00:00Z"},
            s2: {"tmax_c": 15.0, "run_init_utc": "2026-12-24T18:00:00Z", "knowable_at_utc": "2026-12-24T23:00:00Z"},
            gfs: {"tmax_c": 15.5, "run_init_utc": "2026-12-24T18:00:00Z", "knowable_at_utc": "2026-12-24T23:00:00Z"},
            ukmo: {"tmax_c": 14.8, "run_init_utc": "2026-12-24T18:00:00Z", "knowable_at_utc": "2026-12-24T23:30:00Z"},
        }
        if systems is not None:
            return {k: v for k, v in base.items() if k in systems}
        return {k: v for k, v in base.items() if k in LF.F_SYSTEM_IDS}

    table = {
        "schema": "listing_forecast_f_terrain_v1",
        "built_at_utc": "2026-12-24T00:00:00Z",
        "systems": {
            s: {st: {"offset_c": 0.2} for st in ("KSFO", "KLAX", "ZUUU")}
            for s in (s1, s2, gfs)
        },
    }
    ksfo_cfg = {
        "admitted": True, "rule": M.DEDICATED_RULE_V2, "hl": 40.0, "n0": 3.0, "power": 1.5,
        "gamma_d0": 0.25, "gamma_preday": 0.5, "seasonal_rad_d0": False, "seasonal_rad_preday": False,
        "use_regional_d0": False, "use_sflux": False,
    }
    seen_rad_days: dict[str, list[date]] = {}

    def fake_rad_z(_c, *, station, days, latitude_deg):
        seen_rad_days[station] = list(days)
        return {d: 0.8 for d in days}

    monkeypatch.setattr(LF, "system_maxima", fake_maxima)
    monkeypatch.setattr(LF, "formal_truths", lambda _c, **_k: truths)
    monkeypatch.setattr(LF.terrain, "read", lambda: table)
    monkeypatch.setattr(LF, "_HISTORY_CACHE", {})
    monkeypatch.setattr(LF, "_HISTORY_CACHE_V3", {})
    monkeypatch.setattr(LF, "_HISTORY_CACHE_DEDICATED", {})
    monkeypatch.setattr(LF, "_HISTORY_CACHE_ALL", {})
    monkeypatch.setattr(LF, "_HISTORY_PREV_CACHE", {})
    monkeypatch.setattr(LF, "_LADDER_CACHE", {})
    monkeypatch.setattr(LF, "_HISTORY_GENERATION", [None])
    monkeypatch.setattr(M, "load_station_dedicated_params", lambda path=None: {"KSFO": ksfo_cfg})
    monkeypatch.setattr(M, "load_native_rad_rows", lambda st: [
        (date(2025, 1, 1) + timedelta(days=i), (i % 5 - 2) * 0.6, 0.8 * max((i % 5 - 2) * 0.6, 0.0))
        for i in range(60)
    ] if st == "KSFO" else [])
    monkeypatch.setattr(M, "station_rad_z_by_day", fake_rad_z)

    out = LF.compute(
        conn,
        now=now,
        roster=[
            ("KSFO", 37.62, -122.37, "America/Los_Angeles"),
            ("KLAX", 33.94, -118.41, "America/Los_Angeles"),
            ("ZUUU", 30.58, 103.95, "Asia/Shanghai"),
        ],
    )
    sd = out["station_days"]
    # Dedicated western station (KSFO) keeps local today 2026-12-24 with D0 gamma and rad_z.
    for day_str in ("2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"):
        assert f"KSFO|{day_str}" in sd and sd[f"KSFO|{day_str}"]["state"] == "READY"
    assert sd["KSFO|2026-12-24"]["dedicated"]["gamma"] == pytest.approx(0.25)
    assert sd["KSFO|2026-12-25"]["dedicated"]["gamma"] == pytest.approx(0.50)
    assert date(2026, 12, 24) in seen_rad_days["KSFO"]
    # Non-dedicated western station (KLAX) also keeps local today 2026-12-24.
    for day_str in ("2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"):
        assert f"KLAX|{day_str}" in sd and sd[f"KLAX|{day_str}"]["state"] == "READY"
    # Eastern station (ZUUU) stays at today..D+2 (3 days, no extraneous D-1).
    assert "ZUUU|2026-12-24" not in sd
    for day_str in ("2026-12-25", "2026-12-26", "2026-12-27"):
        assert f"ZUUU|{day_str}" in sd and sd[f"ZUUU|{day_str}"]["state"] == "READY"
