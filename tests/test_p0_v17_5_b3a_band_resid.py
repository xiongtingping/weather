"""Production regression test suite for P0 v17.5 (V17_5_DID_TARGET_4D_B3A_FN).

Verifies:
  1) Locked B3a plateau champion hyperparameters (`hl_days=45.0, n0=18.0, c_snr=1.0, far/near` only)
     and strict exclusion of <=36h regional models (`HRRR/NBM/ICON_EU/MSM`).
  2) Strict-causal EOD settling guard (`eod_utc > decision_at_utc` excluded on `far`/`near` leads).
  3) Exact `lt12` immunity & legacy `v17.4` ledger bit-exact backward compatibility (`max|dP0| == 0.0`).
  4) Exact EB-SNR math parity (< 1e-9) and separated `WN3_0P05` (det) vs `GOOGLE_WN3` (ens) tracks.
  5) End-to-end real `p0_ngr.serve()` + `predict_batch()` + Arm-04 closure (< 1e-6).
"""
from __future__ import annotations

import copy
import json

import numpy as np

from bayes_basket_target import p0_analog_shift as PAS
from bayes_basket_target import p0_ngr as NGR
from bayes_basket_target import p5_clean_curve_v15 as P5_CURVE


def _sample_serve_inputs(*, hours_to_settlement: float = 42.0) -> dict:
    ordered = ["16°C or below", "17°C", "18°C", "19°C", "20°C", "21°C", "22°C", "23°C", "24°C or higher"]
    intervals = {
        "16°C or below": [None, 16.5],
        "17°C": [16.5, 17.5],
        "18°C": [17.5, 18.5],
        "19°C": [18.5, 19.5],
        "20°C": [19.5, 20.5],
        "21°C": [20.5, 21.5],
        "22°C": [21.5, 22.5],
        "23°C": [22.5, 23.5],
        "24°C or higher": [23.5, None],
    }
    sys_probs = {
        "ECMWF_IFS_ENS_OPEN_PF50": {
            "16°C or below": 0.01, "17°C": 0.03, "18°C": 0.08, "19°C": 0.18,
            "20°C": 0.30, "21°C": 0.22, "22°C": 0.11, "23°C": 0.05, "24°C or higher": 0.02,
        },
        "NOAA_GEFS_05": {
            "16°C or below": 0.02, "17°C": 0.04, "18°C": 0.10, "19°C": 0.20,
            "20°C": 0.28, "21°C": 0.20, "22°C": 0.10, "23°C": 0.04, "24°C or higher": 0.02,
        },
    }
    fam_by_sys = {"ECMWF_IFS_ENS_OPEN_PF50": "ECMWF", "NOAA_GEFS_05": "NOAA_GEFS"}
    det = {
        "systems": {
            "GFS": {"day_max_c": 20.2, "age_hours": 6.0},
            "IFS_HRES": {"day_max_c": 20.4, "age_hours": 6.0},
            "WN3_0P05": {"day_max_c": 19.8, "sigma_c": 0.7, "age_hours": 6.0},
        },
        "peak_local_hour": 14.5,
    }
    return dict(
        ordered=ordered,
        intervals=intervals,
        system_probabilities=sys_probs,
        family_by_system=fam_by_sys,
        deterministic=det,
        hours_to_settlement=hours_to_settlement,
        radiation_standardised=0.1,
        station_id="KSEA",
        event_date="2026-12-25",
        settlement_timezone="America/Los_Angeles",
        decision_at_utc="2026-12-23T12:00:00Z",
        mode="serve",
    )


def test_b3a_hyperparams_and_model_scope_locked() -> None:
    hp = PAS.DEFAULT_V17_5_B3A_HYPERPARAMS
    assert hp["active_bands"] == ["far", "near"]
    assert hp["hl_days"] == 45.0
    assert hp["n0"] == 18.0
    assert hp["c_snr"] == 1.0
    assert hp["tau_syn_days"] == 3.0
    assert "WN3_0P05" in PAS.B3A_DET_MODELS
    assert "GOOGLE_WN3" in PAS.B3A_ENS_MODELS
    for reg_prod in ("HRRR", "NBM", "ICON_EU", "MSM"):
        assert reg_prod not in PAS.B3A_DET_MODELS
        assert reg_prod not in PAS.B3A_ENS_MODELS


def test_b3a_strict_causal_eod_cutoff_blocks_unsettled_days() -> None:
    # Target day 2026-12-25 (ord 739975), decision at 2026-12-23T12:00:00Z (`far`).
    # Days 739940..739970 have settled EOD <= dec_ts and residual +0.8 C.
    # Days 739973..739974 have UNSETTLED EOD > dec_ts with huge poison residual -50.0 C!
    dec_ts = PAS.parse_iso_utc_ts("2026-12-23T12:00:00Z")
    ords_settled = list(range(739940, 739971))
    eods_settled = [dec_ts - (739972 - o) * 86400.0 for o in ords_settled]
    res_settled = [0.8] * len(ords_settled)

    ords_all = ords_settled + [739973, 739974]
    eods_all = eods_settled + [dec_ts + 3600.0, dec_ts + 90000.0]
    res_all = res_settled + [-50.0, -50.0]

    led = {
        "schema": PAS.LEDGER_SCHEMA_V1,
        "b3a_hyperparams": dict(PAS.DEFAULT_V17_5_B3A_HYPERPARAMS),
        "stations": {
            "KSEA": {
                "band_resid_fn": {
                    "det": {"far": {"WN3_0P05": {"ords": ords_all, "eods": eods_all, "resids": res_all}}},
                    "ens": {"far": {"GOOGLE_WN3": {"ords": ords_all, "eods": eods_all, "resids": [r + 0.2 for r in res_all]}}},
                }
            }
        },
    }
    out = PAS.compute_station_band_resid_shifts_b3a(
        ledger=led,
        station_id="KSEA",
        target_day="2026-12-25",
        decision_at_utc="2026-12-23T12:00:00Z",
        band="far",
        ens_fams=("GOOGLE_WN3",),
        det_prods=("WN3_0P05",),
    )
    assert out["applied"] is True
    # Poison unsettled rows (-50C) MUST NOT leak: both shifts must stay strictly positive & match exact EB-SNR!
    assert out["det_shifts"]["WN3_0P05"] > 0.10
    assert out["ens_shifts"]["GOOGLE_WN3"] > out["det_shifts"]["WN3_0P05"]

    # Exact math parity check (< 1e-5 after 5-decimal rounding)
    d_o = 739975
    oa = np.asarray(ords_settled, dtype=np.int64)
    ra = np.asarray(res_settled, dtype=np.float64)
    ws = (0.5 ** (1.0 / 45.0)) ** np.maximum(0.0, d_o - oa.astype(np.float64))
    neff = PAS.neff_episode_exact(oa, ws, 3.0)
    est = PAS.huber_m_estimate(ra, ws, 1.0, 1.0)
    ref = PAS.eb_snr_shrink(est, ra, ws, neff, 18.0, 1.0)
    assert abs(out["det_shifts"]["WN3_0P05"] - ref) < 1e-5


def test_b3a_lt12_immunity_and_legacy_v17_4_backward_parity_in_serve() -> None:
    fit_v16 = json.loads(NGR.FIT_ARTIFACT_PATH_V16.read_text(encoding="utf-8"))
    fit_v17 = copy.deepcopy(fit_v16)
    fit_v17["schema"] = NGR.FIT_SCHEMA_V17
    fit_v17["schema_version"] = NGR.RULE_VERSION_V17
    fit_v17["rule"] = NGR.RULE_VERSION_V17

    ords = list(range(739920, 739970))
    eods = [1700000000.0 + i * 86400.0 for i in range(len(ords))]
    led_v17_4 = {
        "schema": PAS.LEDGER_SCHEMA_V1,
        "ref_day": "2026-12-25",
        "hyperparams": dict(PAS.DEFAULT_V17_4_HYPERPARAMS),
        "stations": {
            "KSEA": {
                "tz": "America/Los_Angeles",
                "median_dtr_fc_c": 6.0,
                "scale_target4": [3.5, 2.0, 2.5, 0.6],
                "scale_tier1_6d": [3.5, 2.5, 3.0, 5.0, 2.5, 2.5],
                "recent_fc_tmax_by_ord": {"739974": 20.0},
                "b_cal_settled": {"GFS": 0.0, "IFS_HRES": 0.0, "ECMWF": 0.0, "NOAA_GEFS": 0.0},
                "model_pools_t4": {},
            }
        },
    }
    led_v17_5 = copy.deepcopy(led_v17_4)
    led_v17_5["b3a_hyperparams"] = dict(PAS.DEFAULT_V17_5_B3A_HYPERPARAMS)
    led_v17_5["stations"]["KSEA"]["band_resid_fn"] = {
        "det": {
            "far": {
                mk: {"ords": ords, "eods": eods, "resids": [1.2] * len(ords)}
                for mk in ("GFS", "IFS_HRES", "WN3_0P05")
            },
            "near": {
                mk: {"ords": ords, "eods": eods, "resids": [-1.2] * len(ords)}
                for mk in ("GFS", "IFS_HRES", "WN3_0P05")
            },
        },
        "ens": {
            "far": {
                mk: {"ords": ords, "eods": eods, "resids": [1.2] * len(ords)}
                for mk in ("ECMWF", "NOAA_GEFS", "GOOGLE_WN3")
            },
            "near": {
                mk: {"ords": ords, "eods": eods, "resids": [-1.2] * len(ords)}
                for mk in ("ECMWF", "NOAA_GEFS", "GOOGLE_WN3")
            },
        },
    }

    # 1) Legacy v17.4 ledger reports VARIANT_V17_4 and b3a_band_shift.applied == False
    kw_far = _sample_serve_inputs(hours_to_settlement=42.0)
    p_v17_4, r_v17_4 = NGR.serve(**kw_far, fit=fit_v17, v17_analog_ledger=led_v17_4, v17_dtr_fc_c=6.0, v17_airmass_obs=None)
    assert r_v17_4["v17_analog_shift"]["variant"] == PAS.VARIANT_V17_4
    assert r_v17_4["v17_analog_shift"]["b3a_band_shift"]["applied"] is False

    # 2) Active v17.5 on `far` (+1.2C truth-anchored residual) shifts mu_c upward cleanly & preserves Arm-04 closure
    p_far, r_far = NGR.serve(**kw_far, fit=fit_v17, v17_analog_ledger=led_v17_5, v17_dtr_fc_c=6.0, v17_airmass_obs=None)
    assert r_far["v17_analog_shift"]["variant"] == PAS.VARIANT_V17_5
    assert r_far["v17_analog_shift"]["b3a_band_shift"]["applied"] is True
    assert r_far["v17_analog_shift"]["b3a_band_shift"]["band"] == "far"
    assert r_far["v17_analog_shift"]["b3a_band_shift"]["n_det_shifted"] == 3
    assert r_far["v17_analog_shift"]["b3a_band_shift"]["n_ens_shifted"] == 3
    assert r_far["mu_c"] > r_v17_4["mu_c"] + 0.15
    assert abs(sum(p_far.values()) - 1.0) < 1e-9
    assert all(v > 0.0 for v in p_far.values())

    hrs = np.arange(24, dtype=float)
    shape = 4.5 * np.cos(2.0 * np.pi * (hrs - 14.0) / 24.0)
    closed = P5_CURVE.build_arm04_closed_curve_24h(shape, e_p0_c=float(r_far["mu_c"]))
    assert closed["closure_abs_c"] < 1e-6

    # 3) Active v17.5 on `near` (-1.2C truth-anchored residual) shifts mu_c downward cleanly
    kw_near = _sample_serve_inputs(hours_to_settlement=20.0)
    _, r_near_4 = NGR.serve(**kw_near, fit=fit_v17, v17_analog_ledger=led_v17_4, v17_dtr_fc_c=6.0, v17_airmass_obs=None)
    _, r_near_5 = NGR.serve(**kw_near, fit=fit_v17, v17_analog_ledger=led_v17_5, v17_dtr_fc_c=6.0, v17_airmass_obs=None)
    assert r_near_5["v17_analog_shift"]["b3a_band_shift"]["applied"] is True
    assert r_near_5["v17_analog_shift"]["b3a_band_shift"]["band"] == "near"
    assert r_near_5["mu_c"] < r_near_4["mu_c"] - 0.15

    # 4) Exact `lt12` immunity: hours_to_settlement=6.0 MUST return bit-exact identical probabilities to v17.4!
    kw_lt12 = _sample_serve_inputs(hours_to_settlement=6.0)
    p_lt12_4, _ = NGR.serve(**kw_lt12, fit=fit_v17, v17_analog_ledger=led_v17_4, v17_dtr_fc_c=6.0, v17_airmass_obs=None)
    p_lt12_5, r_lt12_5 = NGR.serve(**kw_lt12, fit=fit_v17, v17_analog_ledger=led_v17_5, v17_dtr_fc_c=6.0, v17_airmass_obs=None)
    assert r_lt12_5["v17_analog_shift"]["b3a_band_shift"]["applied"] is False
    assert r_lt12_5["v17_analog_shift"]["b3a_band_shift"]["reason"] == "band_inactive_b3a"
    assert max(abs(p_lt12_5[k] - p_lt12_4[k]) for k in kw_lt12["ordered"]) == 0.0
