#!/usr/bin/env python3
"""Contract tests for p0_seb_bayes_v21 (E2d_ADV_COLDPAD 3-state orthogonal dual-breakthrough + frozen v20 theta & Stage-B)."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError
from scripts import seb_bsm_board as board

ROOT = Path(__file__).resolve().parents[1]
V21_PATH = ROOT / "config/artifacts/p0_seb_bayes_v21.json"
V20_PATH = ROOT / "config/artifacts/p0_seb_bayes_v20.json"


def _load_v21() -> dict:
    return seb_p1.validate_artifact(json.loads(V21_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v21_sealed_with_v20_rollback_frozen_theta_and_stage_b():
    v21 = _load_v21()
    v20 = seb_p1.validate_artifact(json.loads(V20_PATH.read_text(encoding="utf-8")))
    assert v21["schema"] == seb_p1.ARTIFACT_SCHEMA_V21
    assert v21["posterior_version"] == seb_p1.POSTERIOR_VERSION_V21 == "p0_seb_bayes_v21"
    assert v20["schema"] == seb_p1.ARTIFACT_SCHEMA_V20
    assert v21["continuous_obs_clock"] is True
    assert v21["n_mean_flux"] == seb_p1.N_MEAN_FLUX_V12 == 29
    assert v21["retired_mean_slots"] == [2, 10, 14, 15, 17, 21, 23, 25]
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = v21["modes"][m]
        assert md["physics_fleet"] == v20["modes"][m]["physics_fleet"]
        assert md["physics_by_station_season"] == v20["modes"][m]["physics_by_station_season"]
        assert md["pooling_s3_global"] == v20["modes"][m]["pooling_s3_global"]
    fs = v21["modes"]["FULL_SAT"]
    assert len(fs["adv_mixture_params"]) == seb_p1.N_ADV_MIXTURE_PARAMS_V21 == 3
    # Zero sign violations in both theta_map and mixture/adv_mixture layers
    assert seb_p1.v19_sign_violations(v21) == []
    assert fs["mixture_params"][1] >= 0.0  # fixed v20's -0.1657 sign flip on a1_zbrk
    assert fs["mixture_params"][3] >= 0.0
    assert fs["adv_mixture_params"][1] >= 0.0  # b2_ua_adv >= 0
    assert fs["adv_mixture_params"][2] >= 0.0  # k1_cold_gap_adv >= 0


def test_v21_validator_rejects_mixture_sign_flips_and_missing_adv_params():
    v21 = _load_v21()

    # Negative a1_zbrk rejected on v21 FULL_SAT
    bad_rad = json.loads(json.dumps(v21))
    bad_rad["modes"]["FULL_SAT"]["mixture_params"][1] = -0.10
    with pytest.raises(ContractError, match="mix_sign_invalid"):
        seb_p1.validate_artifact(_reseal(bad_rad))

    # Negative b2_ua_adv rejected
    bad_ua = json.loads(json.dumps(v21))
    bad_ua["modes"]["FULL_SAT"]["adv_mixture_params"][1] = -0.05
    with pytest.raises(ContractError, match="adv_mix_sign_invalid"):
        seb_p1.validate_artifact(_reseal(bad_ua))

    # Negative k1_cold_gap_adv rejected
    bad_k1 = json.loads(json.dumps(v21))
    bad_k1["modes"]["FULL_SAT"]["adv_mixture_params"][2] = -0.20
    with pytest.raises(ContractError, match="adv_mix_sign_invalid"):
        seb_p1.validate_artifact(_reseal(bad_k1))

    # Missing adv_mixture_params on FULL_SAT rejected
    bad_miss = json.loads(json.dumps(v21))
    del bad_miss["modes"]["FULL_SAT"]["adv_mixture_params"]
    with pytest.raises(ContractError, match="adv_mix_dim"):
        seb_p1.validate_artifact(_reseal(bad_miss))


def test_v21_clear_sky_advection_breakthrough_and_lane_pseb_parity():
    v21 = _load_v21()
    ordered = ["13", "14", "15", "16", "17", "18"]
    ivd = {
        "13": [None, 13.5], "14": [13.5, 14.5], "15": [14.5, 15.5],
        "16": [15.5, 16.5], "17": [16.5, 17.5], "18": [17.5, None],
    }
    geom = seb_p1.finite_geometry(ordered, ivd)
    p0 = [0.05, 0.10, 0.20, 0.30, 0.25, 0.10]

    # Clear-sky evening KSEA cold-pad scenario (lo=0 => pi_rad==0; p27=0.50 & ua=+0.4 => pi_adv>0)
    phi_adv = [0.0] * 29
    phi_adv[27] = 0.50
    base_kw = dict(
        artifact=v21, station_id="KSEA", event_date="2026-11-07", evidence_mode="FULL_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=16.2,
        excluded_indices=[0], is_integer_metar=False, tau=0.92, post_cut=0.0,
        c_fut_max_c=16.6, t_dev_c=-2.2, rmax_c=14.4, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.6, crit_trans=0.0,
        x_scale_ua=[0.0] * 7, tau_orig=0.92, local_hour=16.5,
        peak_regime="NOCTURNAL_WARM_ADV", post_pk_adv=0.50, m4_convergence_gate=0.0,
    )
    res_adv = seb_p1.infer(phi_mean=phi_adv, ua_adv_raw=0.40, raw_slope_anom=0.0, **base_kw)
    assert res_adv["posterior_version"] == "p0_seb_bayes_v21"
    assert res_adv["mixture_pi_break"] == pytest.approx(0.0, abs=1e-12)  # clear sky => radiation branch 0
    assert res_adv["mixture_pi_adv"] > 0.04
    assert res_adv["mixture_dmu_adv_c"] > 1.0
    assert res_adv["mixture_pi_break"] + res_adv["mixture_pi_adv"] <= 0.65 + 1e-12

    # Unforecasted evening surge (p27=0, ua=0, raw_slope_anom=+2.23) must also wake pi_adv!
    res_surge = seb_p1.infer(phi_mean=[0.0] * 29, ua_adv_raw=0.0, raw_slope_anom=2.23, **base_kw)
    assert res_surge["mixture_pi_adv"] > 0.05
    assert res_surge["mixture_dmu_adv_c"] > 1.0

    # Zero cold-gap & zero p27 => continuous pad_gate strictly zeroes pi_adv & dmu_adv (Iron Law #4)
    res_nogap = seb_p1.infer(
        phi_mean=[0.0] * 29, ua_adv_raw=1.0, raw_slope_anom=2.0,
        **{**base_kw, "c_fut_max_c": 14.0, "t_dev_c": 2.0},
    )
    assert res_nogap["mixture_pi_adv"] == 0.0
    assert res_nogap["mixture_dmu_adv_c"] == 0.0

    # Bit-for-bit parity with compute_canonical_mixture_seb_bucket_probabilities (used by lanes & boards)
    comp = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(
        geometry=geom,
        mu_lock_c=float(res_adv["mu_fut_c"]),
        dmu_break_c=float(res_adv["mixture_dmu_break_c"]),
        pi_break=float(res_adv["mixture_pi_break"]),
        dmu_adv_c=float(res_adv["mixture_dmu_adv_c"]),
        pi_adv=float(res_adv["mixture_pi_adv"]),
        sigma_fut_eff_c=float(res_adv["sigma_fut_eff_c"]),
        nu=float(res_adv["nu"]),
        tau=0.92,
        excluded_indices=res_adv["excluded_indices"],
        is_integer_metar=False,
        w_tail=float(res_adv["a2floor_w_tail"]),
        loc_tail_c=float(res_adv["a2floor_loc_c"]),
        sigma_tail_c=float(res_adv["a2floor_sigma_c"]),
        nu_tail=float(res_adv["a2floor_nu"]),
    )
    assert comp is not None
    _, lane_map = comp
    for b in ordered:
        assert lane_map[b] == pytest.approx(res_adv["canonical_pseb_bucket_probabilities"][b], abs=1e-7)


def test_v21_build_live_seb_state_emits_adv_inputs_and_metar_only_guards():
    v21 = _load_v21()
    c24 = [12.0 + 6.0 * math.sin(max(0.0, (h - 6) / 10.0) * math.pi) for h in range(24)]
    fc = [{"temp_c": c24[h], "om_temp_c": c24[h], "dew_c": 10.0, "rh_pct": 60.0, "wind_mps": 3.0, "sw": 400.0 if 7 <= h <= 16 else 0.0, "cloud_pct": 20.0} for h in range(24)]
    matched = {
        h: {
            "valid_at": datetime(2026, 11, 7, h, 0, tzinfo=timezone.utc),
            "weather_tokens": [],
            "values": {
                "temp_c": 14.0 + (2.0 if h == 16 else 0.0), "dew_c": 10.0, "rh_pct": 65.0,
                "wind_mps": 4.0, "wind_direction_deg": 180,
                "mos_low_cloud_proxy": 0.0, "mos_eff_cloud_proxy": 0.0,
                "visibility_m": 10000.0, "optical_obscuration_proxy": 0.0,
                "precip_reported_in_body": False,
            },
        }
        for h in range(10, 17)
    }
    ua24 = {"t850_c": [6.0 + 0.15 * h for h in range(24)], "t925_c": [10.0 + 0.15 * h for h in range(24)], "blh_m": [900.0] * 24}
    st = seb_p1.build_live_seb_state(
        station_id="KSEA", event_date="2026-11-07", tz_name="UTC", hour=16,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc,
        swobs_by_hour={h: 350.0 for h in range(10, 17)},
        running_max_c=16.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.5, upper_air_24h=ua24,
    )
    assert "raw_slope_anom" in st and math.isfinite(float(st["raw_slope_anom"]))
    assert "ua_adv_raw" in st and float(st["ua_adv_raw"]) > 0.0

    # METAR_ONLY_NO_SAT carry-forward keeps pi_adv == 0 and guards phi[26]
    ordered = ["10", "11", "12", "13", "14"]
    ivd = {"10": [None, 10.5], "11": [10.5, 11.5], "12": [11.5, 12.5], "13": [12.5, 13.5], "14": [13.5, None]}
    phi_cb = [0.0] * 29; phi_cb[26] = 1.5; phi_cb[27] = 0.6
    kw = dict(
        artifact=v21, station_id="ZGGG", event_date="2026-07-15", evidence_mode="METAR_ONLY_NO_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=[0.1, 0.2, 0.4, 0.2, 0.1], p0_mu_c=12.0,
        excluded_indices=[], is_integer_metar=True, tau=0.55, post_cut=0.5, c_fut_max_c=12.2, t_dev_c=-0.5,
        rmax_c=11.0, cool_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
        crit_trans=0.0, x_scale_ua=[0.0] * 7, tau_orig=0.55, local_hour=13.0, m4_convergence_gate=0.1,
        ua_adv_raw=0.5, raw_slope_anom=1.0,
    )
    r_cb = seb_p1.infer(phi_mean=phi_cb, **kw)
    phi_z = [0.0] * 29; phi_z[27] = 0.6
    r_z = seb_p1.infer(phi_mean=phi_z, **kw)
    assert r_cb["mixture_pi_adv"] == 0.0
    assert r_cb["mu_fut_c"] == pytest.approx(r_z["mu_fut_c"], abs=1e-12)
    assert len([j for idxs in board.T8_CHANNEL_INDICES.values() for j in idxs]) == 21
