"""Unit, conservation, sign-hygiene, and censoring tests for `tmin_four_layer_engine.py`."""
from __future__ import annotations

import math
import numpy as np

from bayes_basket_target.tmin_four_layer_engine import (
    P0_TMIN_DEFAULT_THETA,
    STAGE_A_DEFAULT_THETA,
    STAGE_B_DEFAULT_THETA,
    bimodal_midday_distance,
    build_synthetic_market_geometry_c,
    censor_p0_with_running_ceiling,
    decode_metar_sbl_observables,
    fuse_stage_b_tmin,
    predict_p0_tmin_single,
    predict_stage_a_tmin_frame,
    upper_censored_tmin_bucket_probs,
    validate_stage_a_tmin_sign_hygiene,
    winning_bucket_index,
)


def test_geometry_and_upper_censored_survival_conservation() -> None:
    lo_c, hi_c, ranges = build_synthetic_market_geometry_c(5, "C", n_buckets=11)
    assert len(lo_c) == 11
    assert winning_bucket_index(5, ranges) == 5

    # Exact sub-degree RMK reading R_t^min = 4.2°C -> every bucket >= 5°C (`lo_c >= 4.5`) MUST be strictly 0.0!
    probs = upper_censored_tmin_bucket_probs(
        mu_rem_c=6.5,  # evening expected to stay mild (6.5°C > 4.2°C) -> 4°C bucket should lock high mass!
        sd_rem_c=1.0,
        df=8.0,
        r_min_c=4.2,
        r_resolution_c=0.1,
        lo_c=lo_c,
        hi_c=hi_c,
    )
    assert math.isclose(float(np.sum(probs)), 1.0, rel_tol=0.0, abs_tol=1e-12)
    idx_4c = winning_bucket_index(4, ranges)
    idx_5c = winning_bucket_index(5, ranges)
    assert probs[idx_4c] > 0.90
    assert np.all(probs[idx_5c:] == 0.0)


def test_whole_degree_fahrenheit_straddle_uncertainty_and_sign_hygiene() -> None:
    # Whole-degree body reading 18°C (= 64.4°F, true range [17.5, 18.5) = [63.5°F, 65.3°F))
    # straddles [62-63°F] (<63.5°F) and [64-65°F] ([63.5, 65.5°F)), and even slightly [65.3 < 65.5].
    lo_c, hi_c, ranges = build_synthetic_market_geometry_c(64, "F", n_buckets=11)
    probs = upper_censored_tmin_bucket_probs(
        mu_rem_c=22.0,
        sd_rem_c=1.0,
        df=8.0,
        r_min_c=18.0,
        r_resolution_c=1.0,
        lo_c=lo_c,
        hi_c=hi_c,
    )
    assert math.isclose(float(np.sum(probs)), 1.0, rel_tol=0.0, abs_tol=1e-12)
    idx_66_67 = winning_bucket_index(66, ranges)
    assert probs[idx_66_67] == 0.0  # >= 65.5°F (18.61°C) is strictly above 18.5°C ceiling -> dead!

    hyg = validate_stage_a_tmin_sign_hygiene(STAGE_A_DEFAULT_THETA)
    assert hyg["sign_violations"] == 0
    assert hyg["verdict"] == "PASS"


def test_metar_sbl_decoder_and_stage_b_fusion() -> None:
    obs = decode_metar_sbl_observables("METAR ZUUU 282200Z 02003MPS 0800 FG BKN004 03/03 Q1024")
    assert obs["cloud_frac"] == 0.75
    assert obs["has_fog"] == 1.0
    assert obs["dew_dep_c"] == 0.0
    assert obs["qnh_hpa"] == 1024.0

    lo_c, hi_c, _ = build_synthetic_market_geometry_c(3, "C", n_buckets=11)
    rec = {
        "mu_ens_c": 3.2, "sd_ens_c": 1.1, "f_det_c": 3.0, "z_det_c": 0.6,
        "kappa_bimodal": 0.5, "r_lw_anom": 0.2, "lo_c": lo_c, "hi_c": hi_c,
    }
    p0, mu0, sd0, df0 = predict_p0_tmin_single(rec, P0_TMIN_DEFAULT_THETA)
    assert math.isclose(float(np.sum(p0)), 1.0, abs_tol=1e-12)

    p0_cens = censor_p0_with_running_ceiling(mu0, sd0, df0, 3.0, 1.0, lo_c, hi_c)
    fr = {
        "x6": [0.4, 0.3, 0.0, 0.5, 0.0, 0.0],
        "mu_rem_base_c": 3.1, "tau_info": 0.6, "p0_sd_c": sd0,
        "dt_now_c": 0.4, "r_min_c": 3.0, "r_res_c": 1.0,
        "lo_c": lo_c, "hi_c": hi_c,
    }
    p_sbl, _, _ = predict_stage_a_tmin_frame(fr, STAGE_A_DEFAULT_THETA)
    assert bimodal_midday_distance(7.0) == 0.0
    assert bimodal_midday_distance(22.0) == 0.0
    assert math.isclose(bimodal_midday_distance(14.5), 1.0, abs_tol=1e-12)
    p1 = fuse_stage_b_tmin(p0_cens, p_sbl, 0.6, STAGE_B_DEFAULT_THETA, local_hour=14.5)
    assert math.isclose(float(np.sum(p1)), 1.0, abs_tol=1e-12)
    assert np.all(p1[p0_cens == 0.0] == 0.0)
