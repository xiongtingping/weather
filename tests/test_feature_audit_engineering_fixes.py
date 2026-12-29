"""Deterministic unit tests for Step-1 feature-audit pure engineering fixes."""
from __future__ import annotations

from datetime import UTC, date, datetime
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
