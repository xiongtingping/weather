#!/usr/bin/env python3
"""Contract tests for p0_seb_bayes_v20 (CLEAN_CORE final physical zeroing Stage-A + frozen Stage-B)."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError
from scripts import seb_bsm_board as board

ROOT = Path(__file__).resolve().parents[1]
V20_PATH = ROOT / "config/artifacts/p0_seb_bayes_v20.json"
V19_PATH = ROOT / "config/artifacts/p0_seb_bayes_v19.json"


def _load_v20() -> dict:
    return seb_p1.validate_artifact(json.loads(V20_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v20_sealed_with_v19_kept_for_rollback_and_stage_b_frozen():
    v20 = _load_v20()
    v19 = seb_p1.validate_artifact(json.loads(V19_PATH.read_text(encoding="utf-8")))
    assert v20["schema"] == seb_p1.ARTIFACT_SCHEMA_V20
    assert v20["posterior_version"] == seb_p1.POSTERIOR_VERSION_V20 == "p0_seb_bayes_v20"
    assert v19["schema"] == seb_p1.ARTIFACT_SCHEMA_V19
    assert v20["continuous_obs_clock"] is True
    assert v20["n_mean_flux"] == seb_p1.N_MEAN_FLUX_V12 == 29
    assert v20["retired_mean_slots"] == [2, 10, 14, 15, 17, 21, 23, 25]
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = v20["modes"][m]
        assert md["m4_rho_damp_kappa"] == pytest.approx(0.45, abs=1e-9)
        assert len(md["physics_by_station_season"]) >= 96
        assert all(len(v) == seb_p1.N_PHYSICS_PARAMS_V12 for v in md["physics_by_station_season"].values())
        assert md["pooling_s3_global"] == v19["modes"][m]["pooling_s3_global"]


def test_v20_zero_sign_violations_zero_free_slots_and_retired_slots():
    v20 = _load_v20()
    assert len(seb_p1.V20_THETA_SIGN_BOUNDS) == 29
    assert seb_p1.v19_sign_violations(v20) == []
    fs = v20["modes"]["FULL_SAT"]
    for vec in [fs["physics_fleet"], *fs["physics_by_station_season"].values()]:
        for j in seb_p1.V20_RETIRED_MEAN_SLOTS:
            assert vec[4 + j] == 0.0
    # Validator rejects sign violations and nonzero retired slots on v20
    bad = json.loads(json.dumps(v20))
    key = sorted(bad["modes"]["FULL_SAT"]["physics_by_station_season"])[0]
    bad["modes"]["FULL_SAT"]["physics_by_station_season"][key][4 + 26] = 0.05
    with pytest.raises(ContractError, match="v15_sign_violation"):
        seb_p1.validate_artifact(_reseal(bad))


def test_v20_d1c_phi19_strictly_zero_under_100pct_overcast():
    ua = {"t850_c": [12.0] * 24, "t925_c": [18.0] * 24, "blh_m": [1600.0] * 24}
    p4_clr, _, _ = seb_p1.compute_upper_air_operators_v3(
        elevation_m=100.0, hour=12, tau=0.45, rem=0.55, act=0.55,
        t_obs_c=15.0, c_fut_max_c=18.0, low_obs=0.0, rh_obs_pct=50.0, upper_air_24h=ua,
    )
    p4_sct, _, _ = seb_p1.compute_upper_air_operators_v3(
        elevation_m=100.0, hour=12, tau=0.45, rem=0.55, act=0.55,
        t_obs_c=15.0, c_fut_max_c=18.0, low_obs=0.5, rh_obs_pct=65.0, upper_air_24h=ua,
    )
    p4_ovc, _, _ = seb_p1.compute_upper_air_operators_v3(
        elevation_m=100.0, hour=12, tau=0.45, rem=0.55, act=0.55,
        t_obs_c=15.0, c_fut_max_c=18.0, low_obs=1.0, rh_obs_pct=92.0, upper_air_24h=ua,
    )
    assert p4_clr[1] > 0.0
    assert p4_sct[1] == pytest.approx(p4_clr[1] * 0.75, rel=1e-4)  # 1 - 0.5^2 = 0.75
    assert p4_ovc[1] == 0.0  # 1 - 1.0^2 = 0.0 strictly zero under 100% overcast!


def test_v20_d2a_phi9_bidirectional_dewpoint_zero_tobs_leak_and_d3a_phi12_cool_only():
    c24 = [12.0 + 8.0 * math.sin(max(0.0, (h - 6) / 10.0) * math.pi) for h in range(24)]
    fc = [{"temp_c": c24[h], "om_temp_c": c24[h], "dew_c": 10.0, "rh_pct": 60.0, "wind_mps": 3.0, "sw": 500.0 if 7 <= h <= 16 else 0.0, "cloud_pct": 20.0} for h in range(24)]

    def _run(t_obs_v: float, td_obs_v: float, cool_v: float, hrs_v: float):
        matched = {
            h: {
                "valid_at": datetime(2026, 10, 15, h, 0, tzinfo=timezone.utc),
                "weather_tokens": [],
                "values": {
                    "temp_c": t_obs_v if h == 14 else 18.0,
                    "dew_c": td_obs_v if h == 14 else 10.0,
                    "rh_pct": 55.0, "wind_mps": 3.0, "wind_direction_deg": 270,
                    "mos_low_cloud_proxy": 0.1, "mos_eff_cloud_proxy": 0.1,
                    "visibility_m": 10000.0, "optical_obscuration_proxy": 0.0,
                    "precip_reported_in_body": False,
                },
            }
            for h in range(8, 15)
        }
        return seb_p1.build_live_seb_state(
            station_id="EPWA", event_date="2026-10-15", tz_name="UTC", hour=14,
            c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc,
            swobs_by_hour={h: 480.0 for h in range(8, 15)},
            running_max_c=max(t_obs_v + cool_v, 18.0), cooling_from_peak_c=cool_v, hours_since_peak=hrs_v,
            yday_err_c=0.0, shape_spread_c=0.5,
            apply_v26_dry_gates=False,
        )

    # D2a: phi[9] must be strictly invariant to T_obs (0% T_obs algebraic leak!), positive when dry, negative when moist
    st_dry_cool_t = _run(t_obs_v=16.0, td_obs_v=6.0, cool_v=0.0, hrs_v=0.0)
    st_dry_warm_t = _run(t_obs_v=22.0, td_obs_v=6.0, cool_v=0.0, hrs_v=0.0)
    st_moist = _run(t_obs_v=18.0, td_obs_v=14.0, cool_v=0.0, hrs_v=0.0)
    assert st_dry_cool_t["phi_29"][9] > 0.0
    assert st_dry_cool_t["phi_29"][9] == pytest.approx(st_dry_warm_t["phi_29"][9], abs=1e-9)
    assert st_moist["phi_29"][9] < 0.0
    assert st_moist["phi_29"][9] == pytest.approx(-st_dry_cool_t["phi_29"][9], abs=1e-9)

    # D3a: phi[12] must depend ONLY on cool_day (invariant to hrs_since_peak when cool_day is fixed)
    st_h1 = _run(t_obs_v=16.0, td_obs_v=10.0, cool_v=2.0, hrs_v=1.0)
    st_h5 = _run(t_obs_v=16.0, td_obs_v=10.0, cool_v=2.0, hrs_v=5.0)
    assert st_h1["phi_29"][12] > 0.0
    assert st_h1["phi_29"][12] == pytest.approx(st_h5["phi_29"][12], abs=1e-9)


def test_v20_infer_emits_v20_and_metar_only_guards_phi26():
    v20 = _load_v20()
    ordered = ["10", "11", "12", "13", "14"]
    ivd = {"10": [None, 10.5], "11": [10.5, 11.5], "12": [11.5, 12.5], "13": [12.5, 13.5], "14": [13.5, None]}
    phi_cb = [0.0] * 29
    phi_cb[26] = 1.5
    kw = dict(
        station_id="ZGGG", event_date="2026-07-15", ordered_buckets=ordered, bucket_intervals_c=ivd,
        prior_p0=[0.1, 0.2, 0.4, 0.2, 0.1], p0_mu_c=12.0, excluded_indices=[], is_integer_metar=True,
        tau=0.55, post_cut=0.5, c_fut_max_c=12.2, t_dev_c=-0.5, rmax_c=11.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5, crit_trans=0.0, x_scale_ua=[0.0] * 7,
        tau_orig=0.55, local_hour=13.0, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0, m4_convergence_gate=0.1,
    )
    res_fs = seb_p1.infer(artifact=v20, evidence_mode="FULL_SAT", phi_mean=phi_cb, **kw)
    assert res_fs["posterior_version"] == "p0_seb_bayes_v20"
    res_ns_cb = seb_p1.infer(artifact=v20, evidence_mode="METAR_ONLY_NO_SAT", phi_mean=phi_cb, **kw)
    res_ns_z = seb_p1.infer(artifact=v20, evidence_mode="METAR_ONLY_NO_SAT", phi_mean=[0.0] * 29, **kw)
    assert res_ns_cb["mu_fut_c"] == pytest.approx(res_ns_z["mu_fut_c"], abs=1e-12)
    assert res_ns_cb["probabilities_vec"] == res_ns_z["probabilities_vec"]
    assert len([j for idxs in board.T8_CHANNEL_INDICES.values() for j in idxs]) == 21
