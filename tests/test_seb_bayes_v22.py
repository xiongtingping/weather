#!/usr/bin/env python3
"""Contract tests for p0_seb_bayes_v22 (V22_W1_ZERO_COMP + SB_EXACT + R1_INT_ONLY_SMOOTH + H2_DAY_PRIMARY, dual-mode)."""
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
V22_PATH = ROOT / "config/artifacts/p0_seb_bayes_v22.json"
V21_PATH = ROOT / "config/artifacts/p0_seb_bayes_v21.json"


def _load_v22() -> dict:
    return seb_p1.validate_artifact(json.loads(V22_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v22_sealed_full_sat_zero_sign_violations_retired_zeros_and_global_nu():
    v22 = _load_v22()
    v21 = seb_p1.validate_artifact(json.loads(V21_PATH.read_text(encoding="utf-8")))
    assert v22["schema"] == seb_p1.ARTIFACT_SCHEMA_V22
    assert v22["posterior_version"] == seb_p1.POSTERIOR_VERSION_V22 == "p0_seb_bayes_v22"
    assert v21["schema"] == seb_p1.ARTIFACT_SCHEMA_V21
    assert v22["continuous_obs_clock"] is True
    assert v22["n_mean_flux"] == seb_p1.N_MEAN_FLUX_V12 == 29
    assert v22["retired_mean_slots"] == [2, 10, 14, 15, 17, 21, 23, 25]
    assert v22["retired_scale_slots"] == [3, 10]
    # Hard sealing gates: ZERO mean sign violations & ZERO scale sign violations
    assert seb_p1.v22_mean_sign_violations(v22) == []
    assert seb_p1.v22_scale_sign_violations(v22) == []
    # METAR_ONLY_NO_SAT strictly carried forward untouched from sealed v21
    assert v22["modes"]["METAR_ONLY_NO_SAT"] == v21["modes"]["METAR_ONLY_NO_SAT"]

    md = v22["modes"]["FULL_SAT"]
    assert len(md["adv_mixture_params"]) == seb_p1.N_ADV_MIXTURE_PARAMS_V21 == 3
    assert md["mixture_params"][1] >= 0.0 and md["mixture_params"][3] >= 0.0
    assert md["adv_mixture_params"][1] >= 0.0 and md["adv_mixture_params"][2] >= 0.0
    assert len(md["pooling_s3_global"]) == seb_p1.N_POOL_S3_V11 == 11
    fl = md["physics_fleet"]
    fl_nu = float(fl[48])
    for key, vec in [("fleet", fl)] + list(md["physics_by_station_season"].items()):
        assert len(vec) == 49
        for j in (2, 10, 14, 15, 17, 21, 23, 25):
            assert float(vec[4 + j]) == 0.0, f"FULL_SAT:{key}:phi[{j}]"
        for k in (3, 10):
            assert float(vec[33 + k]) == 0.0, f"FULL_SAT:{key}:xsc[{k}]"
        # Global pooled Student-t nu identical across fleet and all 98 station-seasons
        assert float(vec[48]) == pytest.approx(fl_nu, abs=1e-9)


def test_v22_validator_rejects_scale_sign_flips_nonzero_retired_scale_and_unpooled_nu():
    v22 = _load_v22()

    # Negative uncertainty-widening scale weight (col[8] shallow_blh_sc) rejected
    bad_sc = json.loads(json.dumps(v22))
    bad_sc["modes"]["FULL_SAT"]["physics_fleet"][33 + 8] = -0.05
    with pytest.raises(ContractError, match="v22_scale_sign_violation"):
        seb_p1.validate_artifact(_reseal(bad_sc))

    # Nonzero retired scale slot col[10] rejected
    bad_ret = json.loads(json.dumps(v22))
    sk0 = next(iter(bad_ret["modes"]["FULL_SAT"]["physics_by_station_season"]))
    bad_ret["modes"]["FULL_SAT"]["physics_by_station_season"][sk0][33 + 10] = 0.02
    with pytest.raises(ContractError, match="v22_scale_sign_violation"):
        seb_p1.validate_artifact(_reseal(bad_ret))

    # Unpooled station-season nu rejected
    bad_nu = json.loads(json.dumps(v22))
    sk1 = next(iter(bad_nu["modes"]["FULL_SAT"]["physics_by_station_season"]))
    bad_nu["modes"]["FULL_SAT"]["physics_by_station_season"][sk1][48] += 0.25
    with pytest.raises(ContractError, match="v22_scale_sign_violation"):
        seb_p1.validate_artifact(_reseal(bad_nu))


def test_v22_r1_smooth_rebound_zero_on_us_subdeg_and_smooth_col7_and_waterfall_closure():
    v22 = _load_v22()
    # R1_INT_ONLY_SMOOTH: strictly 0 on sub-degree ASOS, smooth non-cliff on integer METAR
    assert seb_p1.compute_v22_midday_rebound_c(tau_orig=0.55, cool=0.80, hrs=0.5, is_integer_metar=False) == 0.0
    r_mid = seb_p1.compute_v22_midday_rebound_c(tau_orig=0.55, cool=0.80, hrs=0.5, is_integer_metar=True)
    assert 0.30 < r_mid < 0.55
    # Continuity across legacy tau=0.35 / cool=1.05 / hrs=1.50 boundaries (no abrupt step jump!)
    r_lo = seb_p1.compute_v22_midday_rebound_c(tau_orig=0.349, cool=0.80, hrs=0.5, is_integer_metar=True)
    r_hi = seb_p1.compute_v22_midday_rebound_c(tau_orig=0.351, cool=0.80, hrs=0.5, is_integer_metar=True)
    assert abs(r_hi - r_lo) < 0.01
    # Smooth col[7] continuous across tau=0.40
    s_lo = seb_p1.compute_v22_scale_hrs_post_peak(tau_orig=0.399, hrs=3.0)
    s_hi = seb_p1.compute_v22_scale_hrs_post_peak(tau_orig=0.401, hrs=3.0)
    assert abs(s_hi - s_lo) < 0.03

    # End-to-end infer + 6-channel board waterfall exact closure (< 1e-12 C) on FULL_SAT
    ordered = ["13", "14", "15", "16", "17", "18"]
    ivd = {
        "13": [None, 13.5], "14": [13.5, 14.5], "15": [14.5, 15.5],
        "16": [15.5, 16.5], "17": [16.5, 17.5], "18": [17.5, None],
    }
    geom = seb_p1.finite_geometry(ordered, ivd)
    p0 = [0.05, 0.10, 0.20, 0.30, 0.25, 0.10]
    phi = [0.15] * 29
    phi[16] = 0.25
    phi[27] = 0.40
    for mode_name in ("FULL_SAT",):
        res = seb_p1.infer(
            artifact=v22, station_id="EPWA", event_date="2026-11-07", evidence_mode=mode_name,
            ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=16.0,
            excluded_indices=[0], is_integer_metar=True, tau=0.55, post_cut=1.5,
            c_fut_max_c=16.2, t_dev_c=-0.8, rmax_c=14.0, cool_from_peak_c=0.75,
            hours_since_peak=0.8, yday_err_c=0.4, shape_spread_c=0.6, crit_trans=0.3,
            phi_mean=phi, x_scale_ua=[0.2, 0.3, 1.5, 0.1, 0.2, 0.1, 0.3],
            tau_orig=0.55, local_hour=13.0, m4_convergence_gate=0.15,
            ua_adv_raw=0.4, raw_slope_anom=0.8,
        )
        assert res["posterior_version"] == "p0_seb_bayes_v22"
        # Verify retired scale col[3] (post_cut) & col[10] (x_scale_ua[2]) have ZERO effect on sigma_fut_c!
        res_alt = seb_p1.infer(
            artifact=v22, station_id="EPWA", event_date="2026-11-07", evidence_mode=mode_name,
            ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=16.0,
            excluded_indices=[0], is_integer_metar=True, tau=0.55, post_cut=5.0,
            c_fut_max_c=16.2, t_dev_c=-0.8, rmax_c=14.0, cool_from_peak_c=0.75,
            hours_since_peak=0.8, yday_err_c=0.4, shape_spread_c=0.6, crit_trans=0.3,
            phi_mean=phi, x_scale_ua=[0.2, 0.3, 9.9, 0.1, 0.2, 0.1, 0.3],
            tau_orig=0.55, local_hour=13.0, m4_convergence_gate=0.15,
            ua_adv_raw=0.4, raw_slope_anom=0.8,
        )
        assert res["sigma_fut_c"] == pytest.approx(res_alt["sigma_fut_c"], abs=1e-12)
        # Verify 6-channel board waterfall exact additivity closure on mu_lock (< 1e-12 C)
        md = v22["modes"][mode_name]
        params = md["physics_by_station_season"]["EPWA:cool"]
        phi_p = seb_p1.v22_purify_phi(phi, "EPWA", metar_only=(mode_name != "FULL_SAT"))
        tdev_eff = -0.8 + seb_p1.compute_v22_midday_rebound_c(
            tau_orig=0.55, cool=0.75, hrs=0.8, is_integer_metar=True
        )
        ch = board._compute_t8_channels(
            phi=phi_p, th=params[4:33], rho_eff=float(res["rho_effective"]),
            t_dev_eff=tdev_eff, yday_err_c=0.4, b0_rem_c=float(params[3]) * (1.0 - 0.55),
        )
        # Display-rounded (5-decimal) channels close within 3e-5 C, and exact unrounded channels within 1e-9 C
        assert 16.2 + sum(ch.values()) == pytest.approx(float(res["mu_fut_c"]), abs=3e-5)
        rho_exact = (1.0 / (1.0 + math.exp(-(float(params[0]) + float(params[1]) * 0.55 + float(params[2]) * 0.55 * 0.55)))) * (1.0 - float(md.get("m4_rho_damp_kappa", 0.0)) * 0.15)
        exact_sum = (
            rho_exact * tdev_eff
            + float(params[3]) * (1.0 - 0.55)
            + sum(float(phi_p[j]) * float(params[4 + j]) for j in range(29))
            + 0.4 * (1.0 - rho_exact) * float(params[4 + 8])
        )
        assert 16.2 + exact_sum == pytest.approx(float(res["mu_fut_c"]), abs=1e-9)
        # Canonical P_seb parity with lane helper
        comp = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(
            geometry=geom, mu_lock_c=float(res["mu_fut_c"]),
            dmu_break_c=float(res["mixture_dmu_break_c"]), pi_break=float(res["mixture_pi_break"]),
            dmu_adv_c=float(res["mixture_dmu_adv_c"]), pi_adv=float(res["mixture_pi_adv"]),
            sigma_fut_eff_c=float(res["sigma_fut_eff_c"]), nu=float(res["nu"]),
            tau=0.55, excluded_indices=res["excluded_indices"], is_integer_metar=True,
            w_tail=float(res["a2floor_w_tail"]), loc_tail_c=float(res["a2floor_loc_c"]),
            sigma_tail_c=float(res["a2floor_sigma_c"]), nu_tail=float(res["a2floor_nu"]),
        )
        assert comp is not None
        _, lane_map = comp
        for b in ordered:
            assert lane_map[b] == pytest.approx(res["canonical_pseb_bucket_probabilities"][b], abs=1e-7)


def test_v22_h2_day_primary_hours_to_peak_anti_jitter():
    """Bimodal midnight-vs-afternoon NORMAL_SOLAR curve must anchor hours_to_peak on daytime solar peak."""
    # Hour 0 = 10.05 C (slight nocturnal carry-over), afternoon hour 15 = 10.00 C, fut_g > -0.3 => NORMAL_SOLAR!
    c24 = [10.05, 9.2, 8.8, 8.5, 8.3, 8.2, 8.1, 8.2, 8.6, 9.0, 9.3, 9.5, 9.7, 9.85, 9.95, 10.00, 9.8, 9.4, 9.0, 8.7, 8.5, 8.3, 8.2, 8.1]
    fc = [{"temp_c": c24[h], "om_temp_c": c24[h], "dew_c": 6.0, "rh_pct": 70.0, "wind_mps": 3.0, "sw": 250.0 if 8 <= h <= 16 else 0.0, "cloud_pct": 50.0} for h in range(24)]
    matched = {
        10: {
            "valid_at": datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
            "weather_tokens": [],
            "values": {
                "temp_c": 9.0, "dew_c": 6.0, "rh_pct": 75.0, "wind_mps": 3.0, "wind_direction_deg": 200,
                "mos_low_cloud_proxy": 0.4, "mos_eff_cloud_proxy": 0.5, "visibility_m": 10000.0,
                "optical_obscuration_proxy": 0.0, "precip_reported_in_body": False,
            },
        }
    }
    st = seb_p1.build_live_seb_state(
        station_id="LFPB", event_date="2026-12-16", tz_name="UTC", hour=10,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc,
        swobs_by_hour={10: 200.0}, running_max_c=9.0, cooling_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
    )
    assert st["peak_regime"] == "NORMAL_SOLAR"
    assert st["peak_hour_day_local"] == 15
    # Under H2_DAY_PRIMARY, hours_to_peak is ~+5.0h (15h - 10h), NOT -10.0h (0h - 10h)!
    assert 4.5 <= float(st["hours_to_peak"]) <= 5.5
