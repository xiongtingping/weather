"""WeatherNext 3 Phase 2: 24 cycles/day capture, mean+p10+p90 quantiles, and
GOOGLE_WN3 as the 7th ensemble family of p0_ngr.

Covers:
1. 24-cycle planner with bounded interim lookback (18 h live, full reach on backfill)
   and the 96 h / 48 h horizons.
2. Parallel mean + p10 + p90 Zarr v3 decode in ``fetch_run_for_targets``; a crossed
   p10 > p90 pair fails closed to mean-only.
3. Companion quantile table: ``write_run`` / ``write_quantiles`` / ``quantiles_for``
   (idempotent, crossed pairs never stored, missing table reads empty).
4. ``wn3_spread_sigma`` (floor, post-midnight splice) and ``read_deterministic``
   end-to-end ``sigma_c``.
5. 7-family layout (N_THETA = 30) and exact (< 1e-12) parity between the fit's
   test-path (``attach_wn3_family_moments`` + ``Batch.predict``) and ``serve``.
6. A pre-Phase-2 six-family fit serves bit-for-bit as before (theta remap, WN3 unseated).
7. ``fit_wn3_family_p2_stats`` equals ``fit_v9_aux_stats``'s own P2 for GOOGLE_WN3.
"""

from __future__ import annotations

import json
import math
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from bayes_basket_target import p0_ngr as NGR  # noqa: E402
from bayes_basket_target import regional_point_lane as lane  # noqa: E402
from bayes_basket_target import weathernext_point_archive as wn3  # noqa: E402
from tests.test_weathernext3_collector_and_p0 import (  # noqa: E402
    _FakeResp, _make_blosc1_zstd_chunk, _make_zarr_shard, _zstd_compress,
)

UTC = timezone.utc
ORDER = ["20°C or below", "21°C", "22°C", "23°C", "24°C", "25°C or higher"]
INTERVALS = {
    "20°C or below": [None, 20.5], "21°C": [20.5, 21.5], "22°C": [21.5, 22.5],
    "23°C": [22.5, 23.5], "24°C": [23.5, 24.5], "25°C or higher": [24.5, None],
}
SYS_PROBS = {
    "ECMWF_IFS_ENS_OPEN_PF50": {"20°C or below": 0.02, "21°C": 0.18, "22°C": 0.45, "23°C": 0.25, "24°C": 0.08, "25°C or higher": 0.02},
    "NOAA_GEFS_05": {"20°C or below": 0.1, "21°C": 0.3, "22°C": 0.35, "23°C": 0.15, "24°C": 0.07, "25°C or higher": 0.03},
    "DWD_ICON_GLOBAL_EPS": {"20°C or below": 0.04, "21°C": 0.16, "22°C": 0.38, "23°C": 0.28, "24°C": 0.1, "25°C or higher": 0.04},
}
FAM_MAP = {"ECMWF_IFS_ENS_OPEN_PF50": "ECMWF", "NOAA_GEFS_05": "NOAA_GEFS", "DWD_ICON_GLOBAL_EPS": "DWD_ICON_EPS"}
SYS_W = {"ECMWF_IFS_ENS_OPEN_PF50": 0.42, "NOAA_GEFS_05": 0.23, "DWD_ICON_GLOBAL_EPS": 0.35}
DET_VALUES = {"AIFS": 22.9, "IFS_HRES": 23.0, "GFS": 23.1, "ICON_GLOBAL": 22.7, "GDPS": 23.4, "WN3_0P05": 23.3}
DET_AGES = {"AIFS": 9.0, "IFS_HRES": 10.5, "GFS": 6.0, "ICON_GLOBAL": 7.5, "GDPS": 11.0, "WN3_0P05": 6.6}


# ---------------------------------------------------------------------------
# 1. planner


def test_24_cycle_planner_bounds_interim_lookback_and_horizons() -> None:
    assert lane.RUN_CYCLE_HOURS["WN3_0P05"] == tuple(range(24))
    assert lane.product_horizon_hours("WN3_0P05", datetime(2026, 12, 22, 6, tzinfo=UTC)) == 96
    assert lane.product_horizon_hours("WN3_0P05", datetime(2026, 12, 22, 7, tzinfo=UTC)) == 48
    now = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
    tiers = lane._candidate_run_tiers("WN3_0P05", now, date(2026, 12, 23), "Europe/London")
    hours = sorted((r.day, r.hour) for r in tiers)
    # latest = now - 6.2 h -> 13:48Z; 6-hourly reach 24 h (>= 12-21 20:00Z); interim reach 18 h (>= 12-22 02:00Z).
    assert hours == [(22, 0), (22, 2), (22, 3), (22, 4), (22, 5), (22, 6), (22, 7), (22, 8),
                     (22, 9), (22, 10), (22, 11), (22, 12), (22, 13)]
    backfill = lane._candidate_run_tiers("WN3_0P05", now, date(2026, 12, 23), "Europe/London", backfill=True)
    assert datetime(2026, 12, 22, 1, tzinfo=UTC) in backfill  # interim bound is live-only
    assert datetime(2026, 12, 21, 19, tzinfo=UTC) in backfill


# ---------------------------------------------------------------------------
# 2. collector: mean + p10 + p90 in one pass


def _three_var_fake(run_6h: datetime, *, cross_step: int | None = None):
    lat_arr = np.linspace(-90.0, 90.0, 3601, dtype="<f4")
    lon_arr = np.linspace(0.0, 359.95, 7200, dtype="<f4")
    la, lo = 29.719, 106.642  # ZUCK
    j = int(np.argmin(np.abs(lat_arr - la)))
    i = int(np.argmin(np.abs(lon_arr - (lo % 360.0))))
    sy, sx = j // wn3.SHARD_Y, i // wn3.SHARD_X
    iy, ix = (j % wn3.SHARD_Y) // wn3.INNER_Y, (i % wn3.SHARD_X) // wn3.INNER_X
    ly, lx = (j % wn3.SHARD_Y) % wn3.INNER_Y, (i % wn3.SHARD_X) % wn3.INNER_X

    def _arr(base_c: float, slope: float, lead_shard: int) -> np.ndarray:
        a = np.full((wn3.INNER_T, wn3.INNER_Y, wn3.INNER_X), 290.0, dtype="<f4")
        for h in range(wn3.INNER_T):
            step = lead_shard * wn3.INNER_T + h + 1
            a[h, ly, lx] = np.float32(273.15 + base_c + slope * step)
        return a

    obj_map = {
        f"{wn3.ZARR_ROOT}/lat/c/0": _zstd_compress(lat_arr.tobytes()),
        f"{wn3.ZARR_ROOT}/lon/c/0": _zstd_compress(lon_arr.tobytes()),
    }
    for ls in (0, 1):
        mean = _arr(18.0, 0.05, ls)
        p10 = _arr(16.5, 0.05, ls)
        p90 = _arr(19.7, 0.05, ls)
        if cross_step is not None and (cross_step - 1) // wn3.INNER_T == ls:
            h = (cross_step - 1) % wn3.INNER_T
            p10[h, ly, lx] = np.float32(273.15 + 30.0)  # p10 above p90 -> broken decode
        for var, arr in ((wn3.VAR_NAME, mean), (wn3.VAR_P10, p10), (wn3.VAR_P90, p90)):
            obj_map[wn3.shard_object_path(run_6h, ls, sy, sx, var=var)] = _make_zarr_shard(
                {(iy, ix): _make_blosc1_zstd_chunk(arr)}
            )
    sent = {wn3.sentinel_object(run_6h): json.dumps({"timeCreated": "2026-12-21T19:27:20Z"}).encode()}
    requested: list[str] = []

    def _req(method: str, url: str, headers: dict[str, str]) -> _FakeResp:
        from urllib.parse import unquote
        obj = unquote(url.split("/o/", 1)[1].split("?", 1)[0])
        if obj in sent and "?alt=media" not in url:
            return _FakeResp(200, sent[obj])
        if obj not in obj_map:
            return _FakeResp(404, b"")
        requested.append(obj)
        blob = obj_map[obj]
        rng = headers.get("Range")
        if rng:
            spec = rng.replace("bytes=", "")
            if spec.startswith("-"):
                return _FakeResp(206, blob[-int(spec[1:]):])
            a, b = (int(x) for x in spec.split("-"))
            return _FakeResp(206, blob[a:b + 1])
        return _FakeResp(200, blob)

    targets = [
        {"station_id": "ZUCK", "latitude": la, "longitude": lo, "event_date": d,
         "utc_offset_hours": 8, "settlement_timezone": "Asia/Shanghai"}
        for d in (date(2026, 12, 22), date(2026, 12, 24))
    ]
    return targets, _req, requested


def test_fetch_reads_mean_p10_p90_together_and_crossed_pairs_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    run_6h = datetime(2026, 12, 21, 12, tzinfo=UTC)
    monkeypatch.setattr(wn3, "_COORD_CACHE", None)
    targets, req, requested = _three_var_fake(run_6h)
    res = wn3.fetch_run_for_targets(run_init=run_6h, targets=targets, token_fn=lambda force=False: "t", request_fn=req)
    for key in (("ZUCK", "2026-12-22"), ("ZUCK", "2026-12-24")):
        e = res[key]
        assert set(e["hourly_p10"]) == set(e["hourly_c"]) == set(e["hourly_p90"])
        for s in e["hourly_c"]:
            assert e["hourly_p10"][s] < e["hourly_c"][s] < e["hourly_p90"][s]
    assert res[("ZUCK", "2026-12-24")]["hourly_p90"][52] == pytest.approx(19.7 + 0.05 * 52, abs=1e-3)
    for var in (wn3.VAR_NAME, wn3.VAR_P10, wn3.VAR_P90):
        assert any(f"/{var}/c/" in p and "/1/" in p.split(f"/{var}/c/")[1][:12] for p in requested), var

    monkeypatch.setattr(wn3, "_COORD_CACHE", None)
    targets, req, _ = _three_var_fake(run_6h, cross_step=10)
    res_x = wn3.fetch_run_for_targets(run_init=run_6h, targets=targets, token_fn=lambda force=False: "t", request_fn=req)
    assert "hourly_p10" not in res_x[("ZUCK", "2026-12-22")]  # step 10 crossed -> mean only
    assert res_x[("ZUCK", "2026-12-22")]["hourly_c"]
    assert "hourly_p10" in res_x[("ZUCK", "2026-12-24")]  # the other day is untouched
    monkeypatch.setattr(wn3, "_COORD_CACHE", None)


# ---------------------------------------------------------------------------
# 3. companion quantile table


def test_write_run_stores_quantiles_idempotently_and_refuses_crossed_pairs() -> None:
    conn = sqlite3.connect(":memory:")
    lane.ensure_schema(conn)
    assert lane.quantiles_for(conn, station_id="EGLC", event_date="2026-12-22", system_id=wn3.SYSTEM_ID) == {}
    run = datetime(2026, 12, 21, 12, tzinfo=UTC)
    mean = {h: 10.0 + 0.1 * h for h in range(12, 36)}
    p10 = {h: v - 1.0 for h, v in mean.items()}
    p90 = {h: v + 1.5 for h, v in mean.items()}
    kw = dict(product="WN3_0P05", station_id="EGLC", event_date=date(2026, 12, 22),
              settlement_timezone="Europe/London", run_init=run, hours_wanted=24,
              archive_query_at=datetime(2026, 12, 22, 3, tzinfo=UTC), source_url="gs://x",
              backfill=True, knowable_at_override=datetime(2026, 12, 21, 19, 27, tzinfo=UTC))
    assert lane.write_run(conn, hourly_c=mean, hourly_p10=p10, hourly_p90=p90, **kw) is True
    assert lane.write_run(conn, hourly_c=mean, hourly_p10=p10, hourly_p90=p90, **kw) is False
    q = lane.quantiles_for(conn, station_id="EGLC", event_date="2026-12-22", system_id=wn3.SYSTEM_ID)
    assert list(q) == ["2026-12-21T12:00:00Z"]
    assert q["2026-12-21T12:00:00Z"][0]["2026-12-22T00:00:00Z"] == pytest.approx(10.2)
    assert q["2026-12-21T12:00:00Z"][1]["2026-12-22T00:00:00Z"] == pytest.approx(12.7)
    (n, kn), = conn.execute(f"SELECT COUNT(*), MAX(knowable_at_utc) FROM {lane.QUANTILE_TABLE}").fetchall()
    assert n == 1 and kn == "2026-12-21T19:27:00Z"
    # as-of filter
    assert lane.quantiles_for(conn, station_id="EGLC", event_date="2026-12-22", system_id=wn3.SYSTEM_ID,
                              as_of_utc="2026-12-21T19:00:00Z") == {}

    crossed = dict(p10)
    crossed[20] = p90[20] + 0.5
    kw2 = dict(kw, run_init=datetime(2026, 12, 21, 13, tzinfo=UTC))
    assert lane.write_run(conn, hourly_c={h - 1: v for h, v in mean.items()},
                          hourly_p10={h - 1: v for h, v in crossed.items()},
                          hourly_p90={h - 1: v for h, v in p90.items()}, **kw2) is True
    assert conn.execute(f"SELECT COUNT(*) FROM {lane.QUANTILE_TABLE}").fetchone()[0] == 1
    assert lane.quantiles_ordered({1: 1.0}, {1: 1.0}) and not lane.quantiles_ordered({1: 2.0}, {1: 1.0})
    assert not lane.quantiles_ordered({1: 1.0}, {2: 2.0}) and not lane.quantiles_ordered(None, {1: 1.0})
    with pytest.raises(lane.ContractError):
        lane.write_quantiles(conn, product="GFS", station_id="EGLC", event_date=date(2026, 12, 22),
                             run_init=run, hourly_p10=p10, hourly_p90=p90, knowable_at=run)


# ---------------------------------------------------------------------------
# 4. spread sigma and read_deterministic


def _curve(run: datetime, steps: range, base: float) -> dict[str, float]:
    return {lane._iso(run + timedelta(hours=s)): base + 0.01 * s for s in steps}


def test_wn3_spread_sigma_floor_and_post_midnight_splice() -> None:
    tz = "Europe/London"  # UTC in December
    r_prior = datetime(2026, 12, 21, 12, tzinfo=UTC)
    r_new = datetime(2026, 12, 22, 3, tzinfo=UTC)
    rows = [
        {"ensemble_system_id": wn3.SYSTEM_ID, "run_init_utc": lane._iso(r_new), "knowable_at_utc": "2026-12-22T09:30:00Z",
         "hourly_c": _curve(r_new, range(1, 21), 10.0)},
        {"ensemble_system_id": wn3.SYSTEM_ID, "run_init_utc": lane._iso(r_prior), "knowable_at_utc": "2026-12-21T19:00:00Z",
         "hourly_c": _curve(r_prior, range(12, 36), 10.0)},
    ]
    p10_new = {k: 11.0 for k in _curve(r_new, range(1, 21), 0.0)}
    p90_new = {k: 14.0 for k in p10_new}
    p10_pr = {k: (12.0 if k < "2026-12-22T04:00:00Z" else 5.0) for k in _curve(r_prior, range(12, 36), 0.0)}
    p90_pr = {k: (16.0 if k < "2026-12-22T04:00:00Z" else 6.0) for k in p10_pr}
    quantiles = {lane._iso(r_new): (p10_new, p90_new), lane._iso(r_prior): (p10_pr, p90_pr)}
    kw = dict(rows=rows, quantiles=quantiles, event_date="2026-12-22", settlement_timezone=tz,
              as_of_utc="2026-12-22T12:00:00Z")
    # newest run starts 04:00Z: [00:00, 04:00) spliced from the prior run -> max p10 12, max p90 16.
    assert NGR.wn3_spread_sigma(run_init_utc=lane._iso(r_new), **kw) == round((16.0 - 12.0) / NGR.WN3_Z90_MINUS_Z10, 4)
    # the prior run alone (issued before midnight): no splice; its in-day max p10 12, p90 16.
    assert NGR.wn3_spread_sigma(run_init_utc=lane._iso(r_prior), **kw) == round(4.0 / NGR.WN3_Z90_MINUS_Z10, 4)
    # before the newest run was knowable the splice cannot see it (and it is not chosen)
    narrow = {lane._iso(r_new): ({k: 11.0 for k in p10_new}, {k: 11.2 for k in p10_new})}
    assert NGR.wn3_spread_sigma(run_init_utc=lane._iso(r_new), rows=rows[:1], quantiles=narrow,
                                event_date="2026-12-22", settlement_timezone=tz,
                                as_of_utc="2026-12-22T12:00:00Z") == NGR.WN3_SIGMA_FLOOR_C
    assert NGR.wn3_spread_sigma(run_init_utc="2026-12-20T00:00:00Z", **kw) is None


def test_read_deterministic_carries_wn3_sigma_end_to_end() -> None:
    conn = sqlite3.connect(":memory:")
    lane.ensure_schema(conn)
    run = datetime(2026, 12, 21, 12, tzinfo=UTC)
    mean = {h: 8.0 + 0.2 * (h % 24) for h in range(12, 36)}
    p10 = {h: v - 1.1 for h, v in mean.items()}
    p90 = {h: v + 1.9 for h, v in mean.items()}
    lane.write_run(
        conn, product="WN3_0P05", station_id="EGLC", event_date=date(2026, 12, 22),
        settlement_timezone="Europe/London", run_init=run, hourly_c=mean, hours_wanted=24,
        archive_query_at=datetime(2026, 12, 22, tzinfo=UTC), source_url="gs://x", backfill=True,
        knowable_at_override=datetime(2026, 12, 21, 19, tzinfo=UTC), hourly_p10=p10, hourly_p90=p90,
    )
    det = NGR.read_deterministic(conn, station_id="EGLC", event_date="2026-12-22",
                                 as_of_utc="2026-12-22T06:00:00Z", settlement_timezone="Europe/London")
    e = det["systems"]["WN3_0P05"]
    assert e["day_max_c"] == pytest.approx(max(mean.values()), abs=1e-3)
    expect = round(max(NGR.WN3_SIGMA_FLOOR_C, (max(p90.values()) - max(p10.values())) / NGR.WN3_Z90_MINUS_Z10), 4)
    assert e["sigma_c"] == pytest.approx(expect, abs=1e-9)
    # without the companion table the mean still serves, sigma absent
    conn2 = sqlite3.connect(":memory:")
    lane.ensure_schema(conn2)
    lane.write_run(
        conn2, product="WN3_0P05", station_id="EGLC", event_date=date(2026, 12, 22),
        settlement_timezone="Europe/London", run_init=run, hourly_c=mean, hours_wanted=24,
        archive_query_at=datetime(2026, 12, 22, tzinfo=UTC), source_url="gs://x", backfill=True,
        knowable_at_override=datetime(2026, 12, 21, 19, tzinfo=UTC),
    )
    e2 = NGR.read_deterministic(conn2, station_id="EGLC", event_date="2026-12-22",
                                as_of_utc="2026-12-22T06:00:00Z", settlement_timezone="Europe/London")["systems"]["WN3_0P05"]
    assert "sigma_c" not in e2 and e2["day_max_c"] == pytest.approx(e["day_max_c"])


# ---------------------------------------------------------------------------
# 5./6. 7-family serving parity and pre-Phase-2 compatibility


def _theta7() -> list[float]:
    th = NGR.initial_theta()
    nf = len(NGR.FAMILIES)
    th[:nf] = [0.15, 0.05, -0.2, 0.0, 0.1, -0.05, 0.6]  # beta_GOOGLE_WN3 = 0.6
    th[nf + 0] = 0.05   # a
    th[nf + 1] = 0.35   # w0
    th[nf + 2] = -0.04  # w1
    th[nf + 3] = -0.3   # c0
    th[nf + 5] = 0.8    # c2
    th[nf + 6] = 0.4    # c3
    th[nf + 7] = 0.12   # r_warm
    th[nf + 8] = 0.06   # r_cold
    th[nf + 10] = 0.3   # alpha_rad
    th[nf + 15] = -0.05  # w_prec
    th[nf + 16] = 0.04   # log_skew0
    th[nf + 17] = 0.03   # k_asym
    th[NGR.MU_CLD_LAT_IDX] = -0.05
    th[NGR.SD_RAD_IDX] = -0.02
    th[NGR.MU_PEAK_OFF_NOON_IDX] = -0.01
    th[NGR.SD_LOG_WIND_IDX] = -0.04
    return [float(x) for x in th]


def _fit7() -> dict:
    return {
        "schema": NGR.FIT_SCHEMA, "fitted_at_utc": "2026-12-22T03:36:00Z",
        "families": list(NGR.FAMILIES), "theta": _theta7(), "walk_forward": {"verdict": "PASS"},
        "bias": {"AIFS": 0.9, "IFS_HRES": 0.8, "GFS": 0.6, "ICON_GLOBAL": 0.7, "GDPS": 0.8, "WN3_0P05": 0.21},
        "station_bias": {"WN3_0P05": {"EGLC": [0.35, 0.55]}, "GFS": {"EGLC": [0.4, 0.3]}},
        "station_mae": {"WN3_0P05": {"EGLC": 0.7}, "GFS": {"EGLC": 1.2}},
        "fleet_mae": {"AIFS": 1.03, "IFS_HRES": 1.04, "GFS": 1.11, "ICON_GLOBAL": 0.91, "GDPS": 1.19, "WN3_0P05": 0.76},
        "inv_mae_power": NGR.DET_INV_MAE_POWER,
        "det_band_offset": {"WN3_0P05": {"far": 0.2, "near": -0.15, "lt12": 0.0}},
        "ens_band_offset": {"ECMWF": {"far": 0.1, "near": 0.05, "lt12": 0.0},
                            "GOOGLE_WN3": {"far": 0.12, "near": 0.07, "lt12": 0.0}},
        "ens_skill_mult": {"ECMWF": {"EGLC": 1.1}, "NOAA_GEFS": {"EGLC": 0.8}, "GOOGLE_WN3": {"EGLC": 1.35}},
        "all_band_ens_skill": True,
        "station_rad_prior": {"EGLC": 0.2}, "station_sd_mult": {"EGLC": 1.05},
        "copula_calibrator": {"C": [0.01, 0.02, -0.01, 0.005], "F": [-0.01, 0.01, 0.0, 0.0]},
        "station_dedicated": {}, "sflux_stations": [],
    }


def _det(sigma: float | None = 0.9) -> dict:
    systems = {p: {"day_max_c": v, "age_hours": DET_AGES[p], "run_init_utc": "2026-12-21T12:00:00Z"}
               for p, v in DET_VALUES.items()}
    if sigma is not None:
        systems["WN3_0P05"]["sigma_c"] = sigma
    return {"state": "ok", "systems": systems, "peak_local_hour": 14.0}


def _serve(fit: dict, terrain, *, det=None, hours: float = 20.0):
    return NGR.serve(
        ordered=ORDER, intervals=INTERVALS, system_probabilities=SYS_PROBS, family_by_system=FAM_MAP,
        deterministic=det or _det(), hours_to_settlement=hours, radiation_standardised=0.6, fit=fit,
        station_id="EGLC", system_weights=SYS_W, terrain_table=terrain, mode="serve",
        cloudcover_mean_pct=40.0, latitude_deg=51.5, windspeed_10m_max_kmh=15.0,
    )


def test_seven_family_layout_and_exact_train_serve_parity() -> None:
    import fit_p0_ngr as FIT  # noqa: PLC0415

    assert NGR.FAMILIES == NGR.NATIVE_ENSEMBLE_FAMILIES + ("GOOGLE_WN3",)
    assert NGR.N_THETA == len(NGR.THETA_NAMES) == len(NGR.THETA_BOUNDS) == len(NGR.THETA_REG_VEC) == 30
    assert NGR.THETA_NAMES[6] == "beta_GOOGLE_WN3" and "WN3_0P05" in NGR.DET_PRODUCTS
    terrain = NGR.load_terrain_table()
    fit = _fit7()
    for hours in (60.0, 20.0, 6.0):  # far / near / lt12
        vec, receipt = _serve(fit, terrain, hours=hours)
        assert receipt["wn3_family_seated"] is True and "GOOGLE_WN3" in receipt["family_priors"]
        geom = NGR.geometry(ORDER, INTERVALS)
        rec = {
            "station": "EGLC", "day": "2026-12-22", "band": NGR.lead_band(hours),
            "decision_at_utc": "2026-12-21T20:00:00Z", "hours": hours, "ordered": ORDER, "geom": geom,
            "moments": NGR.family_moments(SYS_PROBS, FAM_MAP, ORDER, geom), "winner": 2,
            "pure_pool": [1.0 / 6.0] * 6, "y_c": 22.0, "rad": 0.6, "peak_local_hour": 14.0,
            "det": dict(DET_VALUES), "det_ages": dict(DET_AGES), "system_weights": dict(SYS_W),
            "family_by_system": dict(FAM_MAP), "wn3_sigma": 0.9,
            "cloudcover_mean_pct": 40.0, "latitude_deg": 51.5, "windspeed_10m_max_kmh": 15.0,
        }
        test = FIT.attach_wn3_family_moments(
            [rec], is_train=False, bias_fleet=fit["bias"]["WN3_0P05"],
            st_bias_map=fit["station_bias"]["WN3_0P05"], loo_lookup={},
            det_bo_wn3=fit["det_band_offset"]["WN3_0P05"],
        )
        assert test[0]["moments"]["GOOGLE_WN3"] == receipt["family_moments"]["GOOGLE_WN3"]
        bt = FIT.Batch(
            test, fit["bias"], station_bias=fit["station_bias"], terrain_table=terrain,
            station_mae=fit["station_mae"], fleet_mae=fit["fleet_mae"],
            station_rad_prior=fit["station_rad_prior"], station_dedicated={},
            det_band_offset=fit["det_band_offset"], sflux_stations=[], inv_mae_power=fit["inv_mae_power"],
            ens_band_offset=fit["ens_band_offset"], ens_skill_mult=fit["ens_skill_mult"],
            station_sd_mult=fit["station_sd_mult"], copula_calibrator=fit["copula_calibrator"],
        )
        assert bt.has[0, NGR.FAMILIES.index("GOOGLE_WN3")]
        q = bt.predict(fit["theta"])
        diff = max(abs(float(q[0, i]) - vec[k]) for i, k in enumerate(ORDER))
        assert diff < 1e-12, (hours, diff)
    # m_cal = raw + band offset + EB station bias (near band)
    _vec, rcp = _serve(fit, terrain, hours=20.0)
    b = 0.21 + 0.55 * (0.35 - 0.21)
    assert rcp["family_moments"]["GOOGLE_WN3"] == [round(23.3 - 0.15 + b, 4), 0.9]
    # no spread -> family not seated, mean still a deterministic member
    _v2, r2 = _serve(fit, terrain, det=_det(None))
    assert r2["wn3_family_seated"] is False and "GOOGLE_WN3" not in r2["family_moments"]


def test_a_six_family_fit_serves_bit_for_bit_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    terrain = NGR.load_terrain_table()
    fit6 = _fit7()
    th7 = fit6["theta"]
    fit6["families"] = list(NGR.NATIVE_ENSEMBLE_FAMILIES)
    fit6["theta"] = th7[:6] + th7[7:]
    fit6["ens_band_offset"].pop("GOOGLE_WN3")
    fit6["ens_skill_mult"].pop("GOOGLE_WN3")
    assert len(fit6["theta"]) == 29
    vec_new, rec_new = _serve(fit6, terrain)
    assert rec_new["wn3_family_seated"] is False and rec_new["fit_families"] == list(NGR.NATIVE_ENSEMBLE_FAMILIES)
    no_families = dict(fit6)
    no_families.pop("families")
    assert NGR.fit_families(no_families) == NGR.NATIVE_ENSEMBLE_FAMILIES  # inferred from len 29

    # Reference: the module in its pre-Phase-2 six-family layout.
    nf = 6
    for name, val in (
        ("FAMILIES", NGR.NATIVE_ENSEMBLE_FAMILIES), ("N_THETA_V10", nf + 12), ("N_THETA_V11", nf + 19),
        ("N_THETA_V12", nf + 21), ("N_THETA", nf + 23), ("SD_FLOOR_IDX", nf + 18),
        ("MU_CLD_LAT_IDX", nf + 19), ("SD_RAD_IDX", nf + 20), ("MU_PEAK_OFF_NOON_IDX", nf + 21),
        ("SD_LOG_WIND_IDX", nf + 22),
    ):
        monkeypatch.setattr(NGR, name, val)
    vec_ref, rec_ref = _serve(fit6, terrain)
    assert max(abs(vec_new[k] - vec_ref[k]) for k in ORDER) < 1e-12
    assert rec_new["mu_c"] == rec_ref["mu_c"] and rec_new["sd_c"] == rec_ref["sd_c"]


# ---------------------------------------------------------------------------
# 7. the WN3 family's P2 stats are fit_v9_aux_stats's own P2


def test_wn3_family_p2_stats_match_fit_v9_aux_stats() -> None:
    import fit_p0_ngr as FIT  # noqa: PLC0415

    rng = np.random.default_rng(7)
    recs = []
    stations = ["EGLC", "KLAX", "ZUCK", "RJTT", "SBGR"]
    for si, st in enumerate(stations):
        for d in range(45):
            day = (date(2026, 10, 1) + timedelta(days=d)).isoformat()
            y = 20.0 + si + rng.normal(0, 1.0)
            for band, hours, shift in (("far", 50.0, 0.6), ("near", 24.0, 0.3), ("lt12", 6.0, 0.0)):
                wn = y + shift + rng.normal(0, 0.8)
                recs.append({
                    "station": st, "day": day, "band": band, "hours": hours, "y_c": y,
                    "decision_at_utc": f"{day}T00:00:00Z",
                    "det": {"AIFS": y + rng.normal(0, 1.2), "WN3_0P05": wn},
                    "moments": {"ECMWF": [y + rng.normal(0, 1.0), 1.2]},
                    "system_weights": {"ECMWF_IFS_ENS_OPEN_PF50": 1.0},
                    "family_by_system": {"ECMWF_IFS_ENS_OPEN_PF50": "ECMWF"},
                    "wn3_sigma": 0.8 + 0.1 * si,
                })
    ref = date(2026, 11, 20)
    aux = FIT.fit_v9_aux_stats(recs, ref_day=ref, terrain_table=None)
    train, _test, ens_bo, ens_sk = FIT.with_wn3_family(recs, [], aux, ref)
    assert all("GOOGLE_WN3" in r["moments"] for r in train)
    full = FIT.fit_v9_aux_stats(train, ref_day=ref, terrain_table=None)
    assert ens_bo.get("GOOGLE_WN3") == full["ens_band_offset"].get("GOOGLE_WN3")
    assert ens_sk.get("GOOGLE_WN3") == full["ens_skill_mult"].get("GOOGLE_WN3")
    assert ens_bo["GOOGLE_WN3"]["far"] != 0.0 and len(ens_sk["GOOGLE_WN3"]) == len(stations)
    # LOO bias in training: the record's own day is excluded from its WN3 centre
    loo = aux["loo_lookup"][("WN3_0P05", "EGLC")]
    r0 = next(r for r in train if r["station"] == "EGLC" and r["band"] == "lt12")
    d_ord = date.fromisoformat(r0["day"]).toordinal()
    assert r0["moments"]["GOOGLE_WN3"][0] == round(r0["det"]["WN3_0P05"] + float(loo.get(d_ord, aux["bias"]["WN3_0P05"])), 4)
    assert math.isfinite(r0["system_weights"][NGR.WN3_ENS_SYSTEM])
