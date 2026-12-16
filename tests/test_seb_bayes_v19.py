#!/usr/bin/env python3
"""Contract tests for p0_seb_bayes_v19 (Step-ABC atomic physics-cleanliness Stage-A + frozen Stage-B)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import awc_meteorology as awc_met
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError
from scripts import seb_bsm_board as board

ROOT = Path(__file__).resolve().parents[1]
V19_PATH = ROOT / "config/artifacts/p0_seb_bayes_v19.json"
V18_PATH = ROOT / "config/artifacts/p0_seb_bayes_v18.json"


def _load_v19() -> dict:
    return seb_p1.validate_artifact(json.loads(V19_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v19_sealed_with_v18_kept_for_rollback_and_stage_b_frozen():
    v19 = _load_v19()
    v18 = seb_p1.validate_artifact(json.loads(V18_PATH.read_text(encoding="utf-8")))
    assert v19["schema"] == seb_p1.ARTIFACT_SCHEMA_V19
    assert v19["posterior_version"] == seb_p1.POSTERIOR_VERSION_V19 == "p0_seb_bayes_v19"
    assert v18["schema"] == seb_p1.ARTIFACT_SCHEMA_V18
    assert v19["continuous_obs_clock"] is True
    assert v19["n_mean_flux"] == seb_p1.N_MEAN_FLUX_V12 == 29
    assert v19["retired_mean_slots"] == [2, 10, 14, 15, 17, 21, 23, 25]
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = v19["modes"][m]
        assert md["m4_rho_damp_kappa"] == pytest.approx(0.45, abs=1e-9)
        assert len(md["physics_by_station_season"]) >= 96
        assert all(len(v) == seb_p1.N_PHYSICS_PARAMS_V12 for v in md["physics_by_station_season"].values())
        assert md["pooling_s3_global"] == v18["modes"][m]["pooling_s3_global"]


def test_v19_zero_sign_violations_zero_free_slots_and_eight_retired_slots():
    v19 = _load_v19()
    assert len(seb_p1.V19_THETA_SIGN_BOUNDS) == 29
    assert seb_p1.v19_sign_violations(v19) == []
    fs = v19["modes"]["FULL_SAT"]
    for vec in [fs["physics_fleet"], *fs["physics_by_station_season"].values()]:
        for j in seb_p1.V19_RETIRED_MEAN_SLOTS:
            assert vec[4 + j] == 0.0
        # Newly locked slots in v19: 7>=0, 8>=0, 13<=0, 26<=0, 28<=0
        assert vec[4 + 7] >= 0.0
        assert vec[4 + 8] >= 0.0
        assert vec[4 + 13] <= 0.0
        assert vec[4 + 26] <= 0.0
        assert vec[4 + 28] <= 0.0
    ns = v19["modes"]["METAR_ONLY_NO_SAT"]
    for vec in [ns["physics_fleet"], *ns["physics_by_station_season"].values()]:
        for j in (*seb_p1.V15_RETIRED_MEAN_SLOTS, 0, 1):
            assert vec[4 + j] == 0.0


def test_v19_validator_rejects_sign_violation_and_nonzero_retired_slot():
    base = _load_v19()
    key = sorted(base["modes"]["FULL_SAT"]["physics_by_station_season"])[0]
    # theta[26] > 0 (flipped to <=0 cold pool), theta[7] < 0, theta[28] > 0 must all be rejected
    for bad_idx, bad_val in ((26, 0.05), (7, -0.05), (8, -0.05), (13, 0.05), (28, 0.05)):
        bad_sign = json.loads(json.dumps(base))
        bad_sign["modes"]["FULL_SAT"]["physics_by_station_season"][key][4 + bad_idx] = bad_val
        with pytest.raises(ContractError, match="v15_sign_violation"):
            seb_p1.validate_artifact(_reseal(bad_sign))

    # Newly retired slots (10, 14, 21) must fail closed if nonzero
    for bad_slot in (10, 14, 21):
        bad_ret = json.loads(json.dumps(base))
        bad_ret["modes"]["FULL_SAT"]["physics_fleet"][4 + bad_slot] = 0.05
        with pytest.raises(ContractError, match="v15_sign_violation|v15_frozen_slot_nonzero"):
            seb_p1.validate_artifact(_reseal(bad_ret))


def test_v19_purify_phi_freezes_eight_slots_in_place_without_shifting():
    phi = [float(i + 1) * 0.1 for i in range(29)]
    out = seb_p1.v19_purify_phi(phi, "EPWA")
    assert len(out) == 29
    for j in (2, 6, 10, 14, 15, 17, 21, 23, 25):
        assert out[j] == 0.0
    for j in (0, 1, 3, 4, 5, 7, 8, 9, 11, 12, 13, 16, 18, 19, 20, 22, 24, 26, 27, 28):
        assert out[j] == pytest.approx(phi[j])
    assert seb_p1.v19_purify_phi(phi, "KLAX")[6] == pytest.approx(phi[6])


def test_v19_infer_emits_v19_and_purifies_internally():
    v19 = _load_v19()
    ordered = ["10", "11", "12", "13", "14"]
    ivd = {"10": [None, 10.5], "11": [10.5, 11.5], "12": [11.5, 12.5], "13": [12.5, 13.5], "14": [13.5, None]}
    rng = np.random.default_rng(19)
    phi = [float(x) for x in rng.uniform(0.0, 0.4, 29)]
    kw = dict(
        station_id="EPWA", event_date="2026-12-16", evidence_mode="FULL_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=[0.1, 0.2, 0.4, 0.2, 0.1], p0_mu_c=12.0,
        excluded_indices=[], is_integer_metar=True, tau=0.45, post_cut=1.0, c_fut_max_c=12.2, t_dev_c=-0.3,
        rmax_c=9.0, cool_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.1, shape_spread_c=0.6,
        crit_trans=0.1, x_scale_ua=[0.0] * 7, tau_orig=0.42, local_hour=11.0,
        peak_regime="NORMAL_SOLAR", post_pk_adv=0.0, m4_convergence_gate=0.2,
    )
    raw = seb_p1.infer(artifact=v19, phi_mean=phi, **kw)
    pre = seb_p1.infer(artifact=v19, phi_mean=seb_p1.v19_purify_phi(phi, "EPWA"), **kw)
    assert raw["posterior_version"] == "p0_seb_bayes_v19"
    assert raw["probabilities_vec"] == pre["probabilities_vec"]
    assert raw["mu_fut_eff_c"] == pre["mu_fut_eff_c"]


def test_v19_atomic_16cat_channels_clear_sky_zero_and_cb_cold_pool_cooling():
    t0 = 1765500000.0
    # Clear sky with zero cap (no inversion, no low cloud, no fog) => phi_entrain == 0.0 and phi_now == 0.0
    clear_reps = [
        {"valid_ts": t0 - 3600.0, "raw_text": "METAR EPWA 121000Z 24008KT 9999 CAVOK 15/08 Q1018"},
        {"valid_ts": t0, "raw_text": "METAR EPWA 121100Z 24010KT 9999 CAVOK 17/07 Q1018"},
    ]
    fx_clear = awc_met.extract_seb_16cat_channels(
        reports_16cat=clear_reps, tau=0.45, hour=11, lat_deg=52.16, lon_deg=20.97,
        c_now_c=16.0, phi_24=[0.0] * 24, as_of_ts=None,
    )
    assert fx_clear["phi_entrain"] == 0.0
    assert fx_clear["phi_now"] == 0.0

    # Forecaster TREND alone (no CB/TCU, no SPECI rain) => phi_now == 0.0 (TREND retired)
    trend_reps = [
        {"valid_ts": t0, "raw_text": "METAR ZGGG 121100Z 18008KT 9999 SCT030 28/20 Q1012 BECMG 1213 CAVOK"},
    ]
    fx_trend = awc_met.extract_seb_16cat_channels(
        reports_16cat=trend_reps, tau=0.50, hour=11, lat_deg=23.39, lon_deg=113.30,
        c_now_c=28.0, phi_24=[0.0] * 24, as_of_ts=None,
    )
    assert fx_trend["phi_now"] == 0.0

    # Convective CB + SPECI rain => phi_now > 0.0 and paired with theta[26] <= 0 gives <= 0°C cooling
    cb_reps = [
        {"valid_ts": t0 - 1800.0, "raw_text": "METAR ZGGG 121300Z 18012KT 6000 FEW020CB 31/24 Q1008"},
        {"valid_ts": t0, "raw_text": "SPECI ZGGG 121330Z 20018G28KT 2500 +TSRA BKN015CB 27/24 Q1009"},
    ]
    fx_cb = awc_met.extract_seb_16cat_channels(
        reports_16cat=cb_reps, tau=0.60, hour=13, lat_deg=23.39, lon_deg=113.30,
        c_now_c=31.0, phi_24=[0.0] * 24, as_of_ts=None,
    )
    assert fx_cb["phi_now"] > 0.0
    v19 = _load_v19()
    th26_fleet = float(v19["modes"]["FULL_SAT"]["physics_fleet"][4 + 26])
    assert th26_fleet <= 0.0
    assert th26_fleet * fx_cb["phi_now"] <= 0.0


def test_v19_board_waterfall_channel_indices_cover_exact_21_active_slots():
    all_idx = [j for idxs in board.T8_CHANNEL_INDICES.values() for j in idxs]
    assert len(all_idx) == len(set(all_idx)) == 21
    assert set(all_idx) | set(seb_p1.V19_RETIRED_MEAN_SLOTS) == set(range(29))
    assert set(all_idx).isdisjoint(set(seb_p1.V19_RETIRED_MEAN_SLOTS))


def test_v19_metar_only_guards_phi26_against_legacy_positive_theta_warming():
    v19 = _load_v19()
    phi_cb = [0.0] * 29
    phi_cb[26] = 1.5
    phi_zero = [0.0] * 29
    assert seb_p1.v19_purify_phi(phi_cb, "ZGGG", metar_only=True)[26] == 0.0
    ordered = ["26", "27", "28", "29", "30"]
    ivd = {"26": [None, 26.5], "27": [26.5, 27.5], "28": [27.5, 28.5], "29": [28.5, 29.5], "30": [29.5, None]}
    kw = dict(
        station_id="ZGGG", event_date="2026-07-15", evidence_mode="METAR_ONLY_NO_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=[0.1, 0.2, 0.4, 0.2, 0.1], p0_mu_c=28.0,
        excluded_indices=[], is_integer_metar=True, tau=0.55, post_cut=0.5, c_fut_max_c=28.2, t_dev_c=-0.5,
        rmax_c=27.0, cool_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
        crit_trans=0.0, x_scale_ua=[0.0] * 7, tau_orig=0.55, local_hour=13.0,
        peak_regime="NORMAL_SOLAR", post_pk_adv=0.0, m4_convergence_gate=0.1,
    )
    res_cb = seb_p1.infer(artifact=v19, phi_mean=phi_cb, **kw)
    res_z = seb_p1.infer(artifact=v19, phi_mean=phi_zero, **kw)
    assert res_cb["mu_fut_c"] == pytest.approx(res_z["mu_fut_c"], abs=1e-12)
    assert res_cb["probabilities_vec"] == res_z["probabilities_vec"]
