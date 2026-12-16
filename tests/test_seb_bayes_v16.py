#!/usr/bin/env python3
"""Contract tests for p0_seb_bayes_v16 (S2a_ADV_CAP: same-source Bug A/B fix + phi[20] warm-advection cap)."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import awc_meteorology as awc_m
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError

ROOT = Path(__file__).resolve().parents[1]
V16_PATH = ROOT / "config/artifacts/p0_seb_bayes_v16.json"
V15_PATH = ROOT / "config/artifacts/p0_seb_bayes_v15.json"


def _load_v16() -> dict:
    return seb_p1.validate_artifact(json.loads(V16_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v16_sealed_with_v15_kept_for_rollback():
    v16 = _load_v16()
    v15 = seb_p1.validate_artifact(json.loads(V15_PATH.read_text(encoding="utf-8")))
    assert v16["schema"] == seb_p1.ARTIFACT_SCHEMA_V16
    assert v16["posterior_version"] == seb_p1.POSTERIOR_VERSION_V16 == "p0_seb_bayes_v16"
    assert v15["schema"] == seb_p1.ARTIFACT_SCHEMA_V15
    assert v16["continuous_obs_clock"] is True
    assert v16["n_mean_flux"] == seb_p1.N_MEAN_FLUX_V12 == 29
    assert v16["retired_mean_slots"] == [15, 17, 23]
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = v16["modes"][m]
        assert md["m4_rho_damp_kappa"] == pytest.approx(0.45, abs=1e-9)
        assert len(md["physics_by_station_season"]) >= 96
        assert all(len(v) == seb_p1.N_PHYSICS_PARAMS_V12 for v in md["physics_by_station_season"].values())


def test_v16_zero_sign_violations_and_frozen_slots():
    v16 = _load_v16()
    assert seb_p1.v15_sign_violations(v16) == []
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = v16["modes"][m]
        vecs = [md["physics_fleet"], *md["physics_by_station_season"].values()]
        for vec in vecs:
            for j in seb_p1.V15_RETIRED_MEAN_SLOTS:
                assert vec[4 + j] == 0.0
            if m == "METAR_ONLY_NO_SAT":
                assert vec[4] == 0.0 and vec[5] == 0.0


def test_v16_validator_rejects_sign_violation_and_nonzero_retired_slot():
    bad_sign = json.loads(json.dumps(_load_v16()))
    key = sorted(bad_sign["modes"]["FULL_SAT"]["physics_by_station_season"])[0]
    bad_sign["modes"]["FULL_SAT"]["physics_by_station_season"][key][4 + 2] = 0.25
    with pytest.raises(ContractError, match="v15_sign_violation"):
        seb_p1.validate_artifact(_reseal(bad_sign))

    bad_ret = json.loads(json.dumps(_load_v16()))
    bad_ret["modes"]["FULL_SAT"]["physics_fleet"][4 + 23] = 0.1
    with pytest.raises(ContractError, match="v15_frozen_slot_nonzero"):
        seb_p1.validate_artifact(_reseal(bad_ret))


def test_v16_bug_a_phi25_reads_ua_adv_not_blh_vent_and_drops_retired_phi23():
    rep_16 = [{"valid_ts": 1765857600.0, "valid": True, "pressure_hpa": 1015.0}]
    phi_a = [0.0] * 24
    phi_a[20] = 0.75
    phi_a[21] = -1.50
    phi_a[23] = 1.25
    ch_a = awc_m.extract_seb_16cat_channels(
        reports_16cat=rep_16, tau=0.35, hour=11, lat_deg=23.4, lon_deg=113.3, c_now_c=15.0,
        phi_24=phi_a, ua_adv_raw=0.75, include_late_wf=False,
    )
    phi_b = list(phi_a)
    phi_b[21] = 2.00
    phi_b[23] = -2.00
    ch_b = awc_m.extract_seb_16cat_channels(
        reports_16cat=rep_16, tau=0.35, hour=11, lat_deg=23.4, lon_deg=113.3, c_now_c=15.0,
        phi_24=phi_b, ua_adv_raw=0.75, include_late_wf=False,
    )
    assert ch_a["phi_adv_syn"] == pytest.approx(ch_b["phi_adv_syn"], abs=1e-12)
    assert ch_a["phi_adv_syn"] > 0.0

    # Changing ua_adv_raw / phi_24[20] directly moves phi_adv_syn in the same direction
    ch_neg = awc_m.extract_seb_16cat_channels(
        reports_16cat=rep_16, tau=0.35, hour=11, lat_deg=23.4, lon_deg=113.3, c_now_c=15.0,
        phi_24=phi_a, ua_adv_raw=-0.75, include_late_wf=False,
    )
    assert ch_neg["phi_adv_syn"] < ch_a["phi_adv_syn"]


def test_v16_bug_b_phi9_uses_same_source_om_temp_c_when_available():
    c_nat = [12.0 + 4.0 * math.sin(math.pi * max(0, h - 6) / 12.0) for h in range(24)]
    rep = {
        "temperature_c": 14.0,
        "dewpoint_c": 12.0,
        "cloud_cover_low": 0.2,
        "wind_speed_mps": 2.0,
        "wind_direction_deg": 90.0,
        "precip_mm": 0.0,
        "raw_text": "ZGGG 160200Z 09004KT 9999 FEW020 14/12 Q1016",
    }
    fc_a = {h: {"temp_c": c_nat[h], "om_temp_c": 15.0, "dewpoint_c": 12.0, "cloud_cover": 0.2, "shortwave_radiation_wm2": 450.0, "precip_mm": 0.0} for h in range(24)}
    fc_b = {h: {**fc_a[h], "temp_c": c_nat[h] + 3.0} for h in range(24)}  # P0 shifted +3C, om_temp_c unchanged
    st_a = seb_p1.build_live_seb_state(
        station_id="ZGGG", event_date="2026-12-16", tz_name="Asia/Shanghai", hour=10,
        c_nat_24h=c_nat, matched_reports={10: rep}, forecast_by_hour=fc_a, swobs_by_hour={10: 450.0},
        running_max_c=14.0, cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.0,
        shape_spread_c=0.5, upper_air_24h=None, latest_report=rep, all_settling_reports=[rep],
    )
    st_b = seb_p1.build_live_seb_state(
        station_id="ZGGG", event_date="2026-12-16", tz_name="Asia/Shanghai", hour=10,
        c_nat_24h=[x + 3.0 for x in c_nat], matched_reports={10: rep}, forecast_by_hour=fc_b, swobs_by_hour={10: 450.0},
        running_max_c=14.0, cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.0,
        shape_spread_c=0.5, upper_air_24h=None, latest_report=rep, all_settling_reports=[rep],
    )
    assert st_a["phi_29"][9] == pytest.approx(st_b["phi_29"][9], abs=1e-12)


def test_v16_phi20_warm_advection_damped_under_thick_cloud_and_inversion():
    warm_ua = {
        "t850_c": [8.0 + 0.4 * h for h in range(24)],
        "t925_c": [12.0 + 0.4 * h for h in range(24)],
        "blh_m": [450.0] * 24,  # shallow BLH so low obs_temp creates strong shallow_inv_trap
    }
    base_kw = dict(
        elevation_m=50.0, hour=10, tau=0.35, rem=0.65, act=0.65,
        c_fut_max_c=18.0, rh_obs_pct=80.0, upper_air_24h=warm_ua, cap_warm_adv=True,
    )
    phi_clr, _, raw_clr = seb_p1.compute_upper_air_operators_v3(low_obs=0.0, t_obs_c=22.0, **base_kw)
    phi_ovc, _, raw_ovc = seb_p1.compute_upper_air_operators_v3(low_obs=1.0, t_obs_c=22.0, **base_kw)
    phi_inv, _, raw_inv = seb_p1.compute_upper_air_operators_v3(low_obs=1.0, t_obs_c=12.0, **base_kw)  # strong shallow inversion
    assert phi_clr[0] == 0.0  # no inversion at 22C
    assert phi_inv[0] > 0.0   # shallow inversion active at 12C
    assert phi_clr[2] > 0.0
    assert phi_ovc[2] == pytest.approx(phi_clr[2] * 0.25, abs=1e-5)
    assert phi_inv[2] < phi_ovc[2]
    # Uncapped raw upper-air advection preserved identically for phi[25]
    assert raw_clr == pytest.approx(raw_ovc, abs=1e-12)
    assert raw_clr == pytest.approx(raw_inv, abs=1e-12)

    # Cold advection (<0) is NOT damped by warm-advection capping
    cold_ua = {
        "t850_c": [18.0 - 0.4 * h for h in range(24)],
        "t925_c": [20.0 - 0.4 * h for h in range(24)],
        "blh_m": [450.0] * 24,
    }
    cold_kw = {**base_kw, "upper_air_24h": cold_ua}
    c_clr, _, _ = seb_p1.compute_upper_air_operators_v3(low_obs=0.0, t_obs_c=22.0, **cold_kw)
    c_ovc, _, _ = seb_p1.compute_upper_air_operators_v3(low_obs=1.0, t_obs_c=12.0, **cold_kw)
    assert c_clr[2] < 0.0
    assert c_ovc[2] == pytest.approx(c_clr[2], abs=1e-12)


def test_v16_infer_emits_v16_and_purifies_internally():
    v16 = _load_v16()
    ordered = ["10", "11", "12", "13", "14"]
    ivd = {"10": [None, 10.5], "11": [10.5, 11.5], "12": [11.5, 12.5], "13": [12.5, 13.5], "14": [13.5, None]}
    rng = np.random.default_rng(16)
    phi = [float(x) for x in rng.uniform(0.0, 0.4, 29)]
    kw = dict(
        station_id="EPWA", event_date="2026-12-16", evidence_mode="FULL_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=[0.1, 0.2, 0.4, 0.2, 0.1], p0_mu_c=12.0,
        excluded_indices=[], is_integer_metar=True, tau=0.45, post_cut=1.0, c_fut_max_c=12.2, t_dev_c=-0.3,
        rmax_c=9.0, cool_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.1, shape_spread_c=0.6,
        crit_trans=0.1, x_scale_ua=[0.0] * 7, tau_orig=0.42, local_hour=11.0,
        peak_regime="NORMAL_SOLAR", post_pk_adv=0.0, m4_convergence_gate=0.2,
    )
    raw = seb_p1.infer(artifact=v16, phi_mean=phi, **kw)
    pre = seb_p1.infer(artifact=v16, phi_mean=seb_p1.v15_purify_phi(phi, "EPWA"), **kw)
    assert raw["posterior_version"] == "p0_seb_bayes_v16"
    assert raw["probabilities_vec"] == pre["probabilities_vec"]
    assert raw["mu_fut_eff_c"] == pre["mu_fut_eff_c"]
