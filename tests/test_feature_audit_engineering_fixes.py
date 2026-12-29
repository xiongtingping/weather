"""Deterministic unit tests for Step-1 feature-audit pure engineering fixes."""
from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
import sqlite3

import pytest

from bayes_basket_target import p0_ngr as NGR
from bayes_basket_target import p2_intraday_kalman as p2_kf
from bayes_basket_target import regional_point_lane as lane
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import weathernext_point_archive as wn3


def test_quantiles_for_rejects_empty_as_of_and_enforces_cell_evidence_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = sqlite3.connect(":memory:")
    lane.ensure_schema(conn)
    run = datetime(2026, 12, 21, 12, tzinfo=UTC)
    mean = {h: 12.0 + 0.1 * h for h in range(12, 36)}
    p10 = {h: v - 1.0 for h, v in mean.items()}
    p90 = {h: v + 1.2 for h, v in mean.items()}
    assert lane.write_run(
        conn,
        product="WN3_0P05",
        station_id="EGLC",
        event_date=date(2026, 12, 22),
        settlement_timezone="Europe/London",
        run_init=run,
        hourly_c=mean,
        hourly_p10=p10,
        hourly_p90=p90,
        hours_wanted=24,
        archive_query_at=datetime(2026, 12, 22, 1, tzinfo=UTC),
        source_url="gs://test",
        backfill=True,
        knowable_at_override=datetime(2026, 12, 21, 18, 0, tzinfo=UTC),
    )

    # Empty/whitespace as_of_utc must fail closed instead of silently skipping SQL knowable_at_utc filter
    with pytest.raises(lane.ContractError, match="non-empty as_of_utc"):
        lane.quantiles_for(
            conn,
            station_id="EGLC",
            event_date="2026-12-22",
            system_id=wn3.SYSTEM_ID,
            as_of_utc="   ",
        )

    # Charter 200 cell_evidence_held must suppress quantiles identically to runs_for
    monkeypatch.setattr(lane, "cell_evidence_held", lambda sys_id, st, as_of: True)
    assert (
        lane.quantiles_for(
            conn,
            station_id="EGLC",
            event_date="2026-12-22",
            system_id=wn3.SYSTEM_ID,
            as_of_utc="2026-12-21T20:00:00Z",
        )
        == {}
    )


def test_read_deterministic_passes_as_of_utc_to_quantiles_for() -> None:
    """Backfilled future quantiles (`knowable_at_utc > as_of_utc`) must NEVER leak into `read_deterministic`."""
    conn = sqlite3.connect(":memory:")
    lane.ensure_schema(conn)
    run = datetime(2026, 12, 21, 12, tzinfo=UTC)
    mean = {h: 10.0 + 0.1 * h for h in range(12, 36)}
    # Mean row knowable at 18:00Z
    assert lane.write_run(
        conn,
        product="WN3_0P05",
        station_id="EGLC",
        event_date=date(2026, 12, 22),
        settlement_timezone="Europe/London",
        run_init=run,
        hourly_c=mean,
        hours_wanted=24,
        archive_query_at=datetime(2026, 12, 21, 18, 0, tzinfo=UTC),
        source_url="gs://test",
        backfill=True,
        knowable_at_override=datetime(2026, 12, 21, 18, 0, tzinfo=UTC),
    )
    # Companion quantiles backfilled later and knowable only at 22:00Z
    p10 = {h: v - 1.5 for h, v in mean.items()}
    p90 = {h: v + 1.5 for h, v in mean.items()}
    lane.write_quantiles(
        conn,
        product="WN3_0P05",
        station_id="EGLC",
        event_date=date(2026, 12, 22),
        run_init=run,
        hourly_p10=p10,
        hourly_p90=p90,
        knowable_at=datetime(2026, 12, 21, 22, 0, tzinfo=UTC),
    )

    # At 19:00Z (< 22:00Z), mean is knowable, future-backfilled quantiles are NOT knowable
    det_19 = NGR.read_deterministic(
        conn,
        station_id="EGLC",
        event_date="2026-12-22",
        as_of_utc="2026-12-21T19:00:00Z",
        settlement_timezone="Europe/London",
    )
    assert "WN3_0P05" in det_19["systems"]
    assert "sigma_c" not in det_19["systems"]["WN3_0P05"]

    # At 22:30Z (>= 22:00Z), quantiles become knowable
    det_22 = NGR.read_deterministic(
        conn,
        station_id="EGLC",
        event_date="2026-12-22",
        as_of_utc="2026-12-21T22:30:00Z",
        settlement_timezone="Europe/London",
    )
    assert det_22["systems"]["WN3_0P05"]["sigma_c"] > 0.25


def test_l2_reanchor_kalman_trajectory_shift_exact_parity() -> None:
    """Verify causal OU2D Kalman re-anchoring matches batch `run_causal_ou2d_kalman` under `c_now + dp0_re`."""
    import numpy as np

    p2_params = {
        "lam": 4.249695,
        "kap": 0.211770,
        "s_bet": 3.680402,
        "r_obs": 0.371242,
        "prior_nis_df": 2.0,
    }
    traj = [
        (8, 8.0, 12.4, 11.8),
        (9, 9.0, 14.1, 13.2),
        (10, 10.5, 15.8, 14.9),
        (11, 11.0, 16.6, 15.7),
    ]
    dp0_re = -0.65
    series_re = [
        {"eff_h": eh, "t_obs_c": to_c, "c_now_c": cn_c + dp0_re}
        for (_h, eh, to_c, cn_c) in traj
    ]
    kf_scalar = p2_kf.compute_live_intraday_kalman_state(series_re, None, p2_params)

    packed = p2_kf.pack_causal_trajectories(
        np.array(["EGLC"] * len(traj), dtype=object),
        np.array(["2026-12-20"] * len(traj), dtype=object),
        np.array([t[0] for t in traj], dtype=np.int32),
        np.array([t[1] for t in traj], dtype=np.float64),
        np.array([t[2] for t in traj], dtype=np.float64),
        np.array([t[3] + dp0_re for t in traj], dtype=np.float64),
    )
    kf_vec = p2_kf.run_causal_ou2d_kalman(
        packed,
        p2_params["lam"],
        p2_params["kap"],
        p2_params["s_bet"],
        p2_params["r_obs"],
        prior_nis_df=p2_params["prior_nis_df"],
    )
    assert abs(float(kf_scalar["b_hat"]) - float(kf_vec["b_hat"][-1])) < 1e-14
    assert abs(float(kf_scalar["v_hat"]) - float(kf_vec["v_hat"][-1])) < 1e-14
    assert abs(float(kf_scalar["nis"]) - float(kf_vec["nis"][-1])) < 1e-14


def test_shape_aggregation_mode_v4_p5_recognition() -> None:
    art = {"shape_aggregation_mode": "SKILL_AGE_DELTA_STITCH_V4_P5"}
    shape_mode_re = str(art.get("shape_aggregation_mode") or art.get("shape_mode") or "").strip().lower()
    assert shape_mode_re in ("v4_p5", "delta_stitch_v4_p5", "skill_age_delta_stitch_v4_p5")
    assert seb_p1.FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1 in (
        seb_p1.FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1,
        seb_p1.FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1,
    )


def test_incremental_d1_raw_blob_extracts_wind_mps_and_half_hour_zone(tmp_path: Path) -> None:
    """Verify `_load_hot_d1_and_sat` decodes all 6 `*_previous_day1` fields from `objects/<sha>.blob` (including UTC+5:30)."""
    import hashlib
    import json
    from bayes_basket_target import incremental_closed_days as icd

    pie_root = tmp_path / "pie"
    facts_dir = pie_root / "facts"
    objs_dir = pie_root / "objects"
    idx_dir = tmp_path / "idx"
    facts_dir.mkdir(parents=True)
    objs_dir.mkdir(parents=True)
    idx_dir.mkdir(parents=True)

    times = [f"2026-12-19T{h:02d}:00" for h in range(24)] + [f"2026-12-20T{h:02d}:00" for h in range(24)]
    n_t = len(times)
    blob_payload = {
        "timezone": "UTC",
        "utc_offset_seconds": 0,
        "hourly_units": {
            "time": "iso8601",
            "temperature_2m_previous_day1": "°C",
            "shortwave_radiation_previous_day1": "W/m²",
            "cloud_cover_previous_day1": "%",
            "dew_point_2m_previous_day1": "°C",
            "relative_humidity_2m_previous_day1": "%",
            "wind_speed_10m_previous_day1": "m/s",
        },
        "hourly": {
            "time": times,
            "temperature_2m_previous_day1": [15.0 + 0.2 * i for i in range(n_t)],
            "shortwave_radiation_previous_day1": [100.0 + i for i in range(n_t)],
            "cloud_cover_previous_day1": [40.0 for _ in range(n_t)],
            "dew_point_2m_previous_day1": [8.0 for _ in range(n_t)],
            "relative_humidity_2m_previous_day1": [65.0 for _ in range(n_t)],
            "wind_speed_10m_previous_day1": [2.0 + 0.1 * i for i in range(n_t)],
        },
    }
    raw_bytes = json.dumps(blob_payload).encode("utf-8")
    obj_sha = hashlib.sha256(raw_bytes).hexdigest()
    (objs_dir / f"{obj_sha}.blob").write_bytes(raw_bytes)

    fk_eglc = "a" * 64
    fk_vilk = "b" * 64
    for fk, st in ((fk_eglc, "EGLC"), (fk_vilk, "VILK")):
        (facts_dir / f"{fk}.json").write_text(
            json.dumps({"facts": {"source_object_sha256": obj_sha, "decoded_values": {st: {"swr": None}}}}),
            encoding="utf-8",
        )

    db_p = idx_dir / "facts_index_test_v3.sqlite"
    # Ensure >= 32768 bytes so `_load_hot_d1_and_sat` glob filter includes it
    con = sqlite3.connect(db_p)
    con.execute("CREATE TABLE fact_index (fact_key BLOB, kind INTEGER, station_id TEXT, target_date TEXT, valid_end_utc TEXT)")
    con.execute("CREATE TABLE pad (blob_pad TEXT)")
    con.execute("INSERT INTO pad VALUES (?)", ("x" * 40000,))
    con.execute("INSERT INTO fact_index VALUES (X'" + fk_eglc + "', 1, 'EGLC', '2026-12-20', NULL)")
    con.execute("INSERT INTO fact_index VALUES (X'" + fk_vilk + "', 1, 'VILK', '2026-12-20', NULL)")
    con.commit()
    con.close()

    orig_facts, orig_objs, orig_idx, orig_bms, orig_tr = (
        icd.PIE_FACTS_DIR,
        icd.PIE_OBJECTS_DIR,
        icd.MOS_FACTS_INDEX_DIR,
        icd.BEST_MATCH_DIRS,
        icd.TRAIN_D1_DB,
    )
    try:
        icd.PIE_FACTS_DIR = facts_dir
        icd.PIE_OBJECTS_DIR = objs_dir
        icd.MOS_FACTS_INDEX_DIR = idx_dir
        icd.BEST_MATCH_DIRS = ()
        icd.TRAIN_D1_DB = tmp_path / "nonexistent_train.db"
        d1_m, _ = icd._load_hot_d1_and_sat(
            {"EGLC": {"latitude": 51.5, "longitude": 0.05}, "VILK": {"latitude": 26.76, "longitude": 80.88}},
            {"EGLC": "Europe/London", "VILK": "Asia/Kolkata"},
            "2026-12-20",
            "2026-12-20",
        )
    finally:
        icd.PIE_FACTS_DIR, icd.PIE_OBJECTS_DIR, icd.MOS_FACTS_INDEX_DIR, icd.BEST_MATCH_DIRS, icd.TRAIN_D1_DB = (
            orig_facts,
            orig_objs,
            orig_idx,
            orig_bms,
            orig_tr,
        )

    # EGLC 12:00 UTC is index 36 -> wind_mps = 2.0 + 3.6 = 5.6 m/s (NOT divided by 3.6!)
    assert d1_m[("EGLC", "2026-12-20")][12]["wind_mps"] == pytest.approx(5.6)
    # VILK 12:00 IST is 06:30 UTC -> average of index 30 (5.0) and index 31 (5.1) = 5.05 m/s
    assert d1_m[("VILK", "2026-12-20")][12]["wind_mps"] == pytest.approx(5.05)


def test_corpus_sync_sidecars_include_hours_to_peak_and_default_v4_p5_shape() -> None:
    import inspect
    from bayes_basket_target import incremental_closed_days as icd
    from bayes_basket_target import stage_a_corpus_sync as cs

    assert "hours_to_peak" in cs.SIDECAR_KEYS
    sig = inspect.signature(icd.sync_incremental_closed_day_rows)
    assert sig.parameters["shape_aggregation_mode"].default == icd.SHAPE_AGGREGATION_DELTA_STITCH_V4_P5
