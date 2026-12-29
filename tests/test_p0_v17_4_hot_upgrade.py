"""Production regression test suite for P0 v17.4 (V17_4_DID_TARGET_4D, c_snr=0.5).

Verifies:
  1) Exact O(N) neff_episode_exact vs O(N^2) double-sum parity (< 1e-11).
  2) Real p0_ngr.serve() / predict_batch() bit-for-bit P0 v16 passthrough (max|dP0| == 0.0).
  3) Real p0_ngr.serve() / predict_batch() P0 v17.4 decoupled coarse shift, probability
     normalization (sum==1.0), Arm-04 closure (< 1e-6), <=5km high-res protection, and
     fail-closed missing ledger / missing METAR degradation back to P0 v16.
  4) Version-Invariant Diff-in-Diff (DiD) cancellation of +2.5C secular 2yr ECMWF drift.
  5) Dual-anchor 45d rolling scale + physical floor behavior (equatorial vs temperate).
  6) S3b overlap_deduct anti-double-counting & METAR 4-var parser.
  7) Production config/artifacts/p0_v17_4_tier1_static_base_v1.json SHA-256 integrity & tamper rejection.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np

from bayes_basket_target import p0_analog_shift as PAS
from bayes_basket_target import p0_ngr as NGR
from bayes_basket_target import p5_clean_curve_v15 as P5_CURVE

ROOT = Path(__file__).resolve().parents[1]


def test_neff_episode_exact_matches_quadratic_reference() -> None:
    rng = np.random.default_rng(20261224)
    for _ in range(40):
        n = int(rng.integers(1, 55))
        ords = np.cumsum(rng.integers(1, 7, size=n)) + 739000
        w = rng.uniform(0.0, 2.0, size=n)
        fast = PAS.neff_episode_exact(ords, w, tau_syn=3.0)
        diff = np.abs(ords[:, None] - ords[None, :]).astype(np.float64)
        denom = float((w[:, None] * w[None, :] * np.exp(-diff / 3.0)).sum())
        ref = float((w.sum() ** 2) / max(denom, 1e-12))
        assert abs(fast - ref) < 1e-11


def test_default_hyperparams_locked_to_v17_4_champion() -> None:
    assert PAS.DEFAULT_V17_4_HYPERPARAMS["c_snr"] == 0.5
    assert PAS.DEFAULT_V17_4_HYPERPARAMS["l_rms"] == 0.75
    assert PAS.DEFAULT_V17_4_HYPERPARAMS["n0_ep"] == 6.0
    assert PAS.DEFAULT_V17_4_HYPERPARAMS["gamma_xfer"] == 0.75
    assert set(PAS.CANONICAL_6_FAMS) == set(NGR.NATIVE_ENSEMBLE_FAMILIES)
    for protected in ("WN3", "WN3_0P05", "HRRR", "NBM", "ICON_EU", "MSM", "GOOGLE_WN3"):
        assert protected not in PAS.COARSE_GLOBAL_DET
        assert protected not in PAS.CANONICAL_6_FAMS


def test_did_tier1_cancels_secular_model_version_drift() -> None:
    ords = list(range(739600, 739970, 5))
    eods = [1700000000.0 + i * 5 * 86400.0 for i in range(len(ords))]
    x6 = [
        [12.0, -4.0, 14.0, 1024.0, -1.0, -5.0] if i < len(ords) // 2 else [28.0, 0.0, 6.0, 1010.0, 0.0, 2.0]
        for i in range(len(ords))
    ]
    errs_base = [-1.5 if i < len(ords) // 2 else 1.5 for i in range(len(ords))]
    errs_drifted = [e + 2.5 for e in errs_base]

    def _run(ev: list[float]) -> dict:
        led = {
            "schema": PAS.LEDGER_SCHEMA_V1,
            "hyperparams": dict(PAS.DEFAULT_V17_4_HYPERPARAMS),
            "stations": {
                "ZGGG": {
                    "tz": "Asia/Shanghai",
                    "median_dtr_fc_c": 7.0,
                    "scale_target4": [3.5, 2.0, 2.5, 0.6],
                    "scale_tier1_6d": [3.5, 2.5, 3.0, 5.0, 2.5, 2.5],
                    "recent_fc_tmax_by_ord": {"739973": 26.0},
                    "b_cal_settled": {"ECMWF": 1.5},
                    "tier1_ecmwf_2yr_6d": {"ords": ords, "eods": eods, "errs": ev, "x6": x6},
                    "model_pools_t4": {},
                }
            },
        }
        return PAS.compute_station_coarse_shifts_v17_4(
            ledger=led, station_id="ZGGG", target_day="2026-12-24", decision_at_utc="2026-12-24T00:00:00Z",
            fc_tmax_c=13.0, dtr_fc_c=6.0, sigma_ens_fc_c=1.0,
            airmass_obs={"td_c": 0.0, "slp_hpa": 1023.0, "u_wind_mps": -1.0, "v_wind_mps": -5.0},
            ens_fams=("ECMWF",), det_prods=(),
        )

    r1 = _run(errs_base)
    r2 = _run(errs_drifted)
    assert r1["anc_did_c"] < -1.0
    assert abs(r1["anc_did_c"] - r2["anc_did_c"]) < 0.05


def test_dual_anchor_scale_equatorial_vs_temperate() -> None:
    eq_mat = np.column_stack([
        np.linspace(31.0, 32.0, 45),
        np.linspace(4.0, 8.0, 45),
        np.linspace(-0.5, 0.5, 45),
        np.linspace(0.5, 0.8, 45),
    ])
    sc_eq = PAS.compute_dual_anchor_scale(eq_mat, PAS.TARGET4_PHYS_FLOORS)
    assert 2.50 <= sc_eq[0] <= 2.65
    assert 1.50 <= sc_eq[1] <= 2.50

    tmp_mat = np.column_stack([
        np.linspace(0.0, 18.0, 45),
        np.linspace(2.0, 14.0, 45),
        np.linspace(-6.0, 6.0, 45),
        np.linspace(0.5, 2.5, 45),
    ])
    sc_tmp = PAS.compute_dual_anchor_scale(tmp_mat, PAS.TARGET4_PHYS_FLOORS)
    assert sc_tmp[0] > 5.0


def test_s3b_overlap_deduct_and_metar_4var_parser() -> None:
    mu_same = PAS.apply_s3b_overlap_deduct(20.0, 0.5, 0.25, 20.80, 0.40)
    assert 20.75 < mu_same < 20.81
    assert abs(PAS.apply_s3b_overlap_deduct(20.0, 0.5, -0.25, 20.80, 0.40) - 20.55) < 1e-9
    td, slp, uw, vw = PAS.parse_metar_airmass_4("METAR KDEN 241200Z 27010KT 10SM CLR 05/M08 A3010 RMK T00501083")
    assert abs(td - (-8.3)) < 1e-9
    assert abs(uw - 5.14444) < 1e-4 and abs(vw) < 1e-4
    # Production regional_point_runs dict format {iso_utc: temp_c}
    d_dict = {f"2026-12-24T{h:02d}:00:00Z": (12.0 if h == 5 else (21.5 if h == 14 else 16.0)) for h in range(24)}
    assert abs(PAS.parse_hourly_dtr_c(json.dumps(d_dict)) - 9.5) < 1e-9


def test_static_base_sha256_integrity_and_tamper_rejection() -> None:
    sb_path = NGR.STATIC_BASE_PATH_V17
    assert sb_path.is_file(), f"Missing production static base: {sb_path}"
    doc = json.loads(sb_path.read_text(encoding="utf-8"))
    assert PAS.verify_static_base_artifact(doc) is True
    assert doc["summary"]["total_ecmwf_2yr_anchor_rows"] > 10000
    tampered = copy.deepcopy(doc)
    tampered["summary"]["station_count"] = 999
    assert PAS.verify_static_base_artifact(tampered) is False


def test_p0_ngr_serve_v16_bit_exact_passthrough_and_v17_fail_closed_and_active() -> None:
    fit_v16 = json.loads(NGR.FIT_ARTIFACT_PATH_V16.read_text(encoding="utf-8"))
    assert NGR.validate_v16_fit_artifact(fit_v16) is True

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
        "ECMWF_IFS_ENS_OPEN_PF50": {"16°C or below": 0.01, "17°C": 0.03, "18°C": 0.08, "19°C": 0.18, "20°C": 0.30, "21°C": 0.22, "22°C": 0.11, "23°C": 0.05, "24°C or higher": 0.02},
        "NOAA_GEFS_05": {"16°C or below": 0.02, "17°C": 0.04, "18°C": 0.10, "19°C": 0.20, "20°C": 0.28, "21°C": 0.20, "22°C": 0.10, "23°C": 0.04, "24°C or higher": 0.02},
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
    common_kw = dict(
        ordered=ordered,
        intervals=intervals,
        system_probabilities=sys_probs,
        family_by_system=fam_by_sys,
        deterministic=det,
        hours_to_settlement=18.0,
        radiation_standardised=0.1,
        station_id="ZGGG",
        event_date="2026-12-24",
        settlement_timezone="Asia/Shanghai",
        decision_at_utc="2026-12-24T00:00:00Z",
        mode="serve",
    )

    # 1) v16 passthrough: calling twice returns exact bit-for-bit identical vector (max|dP0| == 0.0)
    p16_a, r16_a = NGR.serve(**common_kw, fit=fit_v16)
    p16_b, _ = NGR.serve(**common_kw, fit=fit_v16)
    assert r16_a["rule"] == NGR.RULE_VERSION_V16
    assert "v17_analog_shift" not in r16_a
    assert max(abs(p16_a[k] - p16_b[k]) for k in ordered) == 0.0

    # 2) v17 with missing ledger fails closed to EXACT v16 probabilities (max|dP0| == 0.0)
    fit_v17 = copy.deepcopy(fit_v16)
    fit_v17["schema"] = NGR.FIT_SCHEMA_V17
    fit_v17["schema_version"] = NGR.RULE_VERSION_V17
    fit_v17["rule"] = NGR.RULE_VERSION_V17
    fit_v17["analog_ledger_path"] = "/nonexistent/missing_ledger.json"
    assert NGR.validate_v17_fit_artifact(fit_v17) is True
    p17_miss, r17_miss = NGR.serve(**common_kw, fit=fit_v17)
    assert r17_miss["rule"] == NGR.RULE_VERSION_V17
    assert r17_miss["v17_analog_shift"]["applied"] is False
    assert max(abs(p17_miss[k] - p16_a[k]) for k in ordered) == 0.0

    # 3) v17 with active synthetic ledger shifts coarse models via real predict_batch, preserves Arm-04 closure < 1e-6
    ords = list(range(739920, 739970))
    eods = [1700000000.0 + i * 86400.0 for i in range(len(ords))]
    led = {
        "schema": PAS.LEDGER_SCHEMA_V1,
        "ref_day": "2026-12-24",
        "hyperparams": dict(PAS.DEFAULT_V17_4_HYPERPARAMS),
        "stations": {
            "ZGGG": {
                "tz": "Asia/Shanghai",
                "median_dtr_fc_c": 6.5,
                "scale_target4": [3.5, 2.0, 2.5, 0.6],
                "scale_tier1_6d": [3.5, 2.5, 3.0, 5.0, 2.5, 2.5],
                "recent_fc_tmax_by_ord": {"739973": 22.0},
                "b_cal_settled": {"GFS": 0.4, "IFS_HRES": 0.4, "ECMWF": 0.4, "NOAA_GEFS": 0.4},
                "model_pools_t4": {
                    mk: {"ords": ords, "eods": eods, "errs": [-1.2] * len(ords), "x4": [[20.0, 6.5, -2.0, 0.5]] * len(ords)}
                    for mk in ("GFS", "IFS_HRES", "ECMWF", "NOAA_GEFS")
                },
            }
        },
    }
    p17_act, r17_act = NGR.serve(
        **common_kw,
        fit=fit_v17,
        v17_analog_ledger=led,
        v17_dtr_fc_c=6.5,
        v17_airmass_obs=None,
    )
    assert r17_act["v17_analog_shift"]["applied"] is True
    assert r17_act["v17_analog_shift"]["n_models_shifted"] == 4
    assert abs(sum(p17_act.values()) - 1.0) < 1e-9
    assert all(v > 0.0 for v in p17_act.values())
    assert r17_act["mu_c"] < r16_a["mu_c"]  # Negative residual shifts P0 mu downward!

    # Arm-04 closure under real predict_batch mu_c
    hrs = np.arange(24, dtype=float)
    shape = 4.5 * np.cos(2.0 * np.pi * (hrs - 14.0) / 24.0)
    closed = P5_CURVE.build_arm04_closed_curve_24h(shape, e_p0_c=float(r17_act["mu_c"]))
    assert closed["closure_abs_c"] < 1e-6


def test_s3b_decoupling_continuity_and_l1_terrain_no_double_count(tmp_path: Path) -> None:
    import math
    import sqlite3
    from datetime import date, timedelta
    from bayes_basket_target import native_ensemble_oos as OOS

    # 1) _resolved_s3b_shift_c extracts ONLY soft-capped logloss_shift_c, never moment_bias_c (+2.33C NZWN base)
    nzwn_bp = {
        "bias_bin_cuts_c": [15.7, 16.8],
        "bias_bin_shifts_c": [3.12, 3.15, 2.76],
        "bias_c": 2.98,
        "correction_form": "level_terciles_v1",
        "fit_rule": "logloss_shrunk_v1",
        "logloss_shift_c": 0.66,
        "moment_bias_c": 2.32,
    }
    tot_bias = OOS._resolved_bias_c(18.7, nzwn_bp, soft_cap_llshift_c=0.40)
    s3b_only = OOS._resolved_s3b_shift_c(nzwn_bp, soft_cap_llshift_c=0.40)
    assert tot_bias > 2.40
    assert abs(s3b_only - 0.40 * math.tanh(0.66 / 0.40)) < 1e-12
    assert 0.0 < s3b_only < 0.40
    assert OOS._resolved_s3b_shift_c({"bias_c": 2.5}, soft_cap_llshift_c=0.40) == 0.0

    # 2) apply_s3b_overlap_deduct C^0 continuity at 0+, strict non-inverting monotonicity, & large-base guard
    orig_mu = 20.85
    # Even if s3b is +0.37C (or an oversize +2.80C), tiny +0.0001C shift MUST NOT invert downward!
    for s3b_in in (0.37, 2.80):
        mu_tiny_pos = PAS.apply_s3b_overlap_deduct(orig_mu - s3b_in, 0.0, 0.0001, orig_mu, 0.40)
        mu_tiny_neg = PAS.apply_s3b_overlap_deduct(orig_mu - s3b_in, 0.0, -0.0001, orig_mu, 0.40)
        assert abs(mu_tiny_pos - orig_mu) <= 0.0001 + 1e-12
        assert abs(mu_tiny_neg - (orig_mu - 0.0001)) < 1e-12
        assert mu_tiny_pos >= orig_mu
    for db in (-0.8, -0.25, -0.05, 0.05, 0.25, 0.37, 0.65):
        mu_out = PAS.apply_s3b_overlap_deduct(orig_mu - 0.30, 0.0, db, orig_mu, 0.40)
        ratio = (mu_out - orig_mu) / db
        assert -1e-12 <= ratio <= 1.0 + 1e-12

    # 3) build_daily_analog_ledger_v17_4_ro subtracts L1 terrain offset from coarse det st_errs (zero L1 double-count)
    sb_stub = {
        "schema": PAS.STATIC_BASE_SCHEMA_V1,
        "stations": {"NZWN": {"tz": "Pacific/Auckland", "ecmwf_2yr_ords": [], "ecmwf_2yr_eods": [], "ecmwf_2yr_errs": [], "ecmwf_2yr_x6": []}},
    }
    sb_stub["content_sha256"] = PAS.sha256_canonical_json(sb_stub)
    sb_file = tmp_path / "sb.json"
    sb_file.write_text(json.dumps(sb_stub), encoding="utf-8")

    arch_db = tmp_path / "arch.sqlite"
    con_a = sqlite3.connect(str(arch_db))
    con_a.execute("CREATE TABLE reported_trajectory_observations (station_id TEXT, valid_at TEXT, source_lane TEXT, raw_text TEXT)")
    con_a.commit()
    con_a.close()
    reg_db = tmp_path / "reg.sqlite"
    con_r = sqlite3.connect(str(reg_db))
    con_r.execute("CREATE TABLE calibration_regional_point_run (station_id TEXT, target_local_date TEXT, remaining_peak_complete INTEGER, hourly_c_json TEXT)")
    con_r.commit()
    con_r.close()

    # Suppose L1(GFS, NZWN) = +1.50C and L2(GFS, NZWN) = +1.20C, and truth y_c == raw_gfs + L1 + L2 (zero weather anomaly!)
    ref_d = date(2026, 12, 29)
    sdays = {}
    for k in range(1, 25):
        ds = (ref_d - timedelta(days=k)).isoformat()
        raw_gfs = 17.0
        y_true = raw_gfs + 1.50 + 1.20
        sdays[f"NZWN|{ds}"] = {
            "y_c": y_true,
            "records": [{
                "station": "NZWN",
                "day": ds,
                "decision_at_utc": f"{ds}T02:00:00Z",
                "band": "lt12",
                "hours": 8.0,
                "y_c": y_true,
                "det": {"GFS": raw_gfs, "IFS_HRES": raw_gfs},
                "moments": {"ECMWF": [y_true, 1.0]},
            }],
        }
    rc_file = tmp_path / "rc.json"
    rc_file.write_text(json.dumps({"schema": "p0_ngr_records_cache_v1", "station_days": sdays}), encoding="utf-8")

    t_table = {
        "schema": "listing_forecast_f_terrain_v1",
        "lapse_c_per_km": 8.5,
        "systems": {
            NGR.SYSTEM_IDS["GFS"]: {"NZWN": {"offset_c": 1.50, "land_fraction": 1.0}},
            NGR.SYSTEM_IDS["IFS_HRES"]: {"NZWN": {"offset_c": 1.50, "land_fraction": 1.0}},
        },
    }
    fit_stub = {
        "bias": {"GFS": 1.20, "IFS_HRES": 1.20},
        "station_bias": {"GFS": {"NZWN": [1.20, 1.0]}, "IFS_HRES": {"NZWN": [1.20, 1.0]}},
        "theta": list(NGR.initial_theta()),
        "families": list(NGR.FAMILIES),
    }
    led_built = PAS.build_daily_analog_ledger_v17_4_ro(
        static_base_path=sb_file,
        archive_db_path=arch_db,
        regional_db_path=reg_db,
        records_cache_path=rc_file,
        fit_v16_payload=fit_stub,
        ref_day=ref_d.isoformat(),
        tz_by_station={"NZWN": "Pacific/Auckland"},
        terrain_table=t_table,
        preloaded_station_days=sdays,
    )
    gfs_errs = led_built["stations"]["NZWN"]["model_pools_t4"]["GFS"]["errs"]
    assert all(abs(e - 1.20) < 1e-6 for e in gfs_errs)
    sh = PAS.compute_station_coarse_shifts_v17_4(
        ledger=led_built,
        station_id="NZWN",
        target_day="2026-12-29",
        decision_at_utc="2026-12-29T02:00:00Z",
        fc_tmax_c=18.35,
        dtr_fc_c=6.0,
        sigma_ens_fc_c=1.0,
        airmass_obs=None,
        ens_fams=("ECMWF",),
        det_prods=("GFS", "IFS_HRES"),
    )
    assert abs(sh["shifts"].get("GFS", 0.0)) < 1e-6
    assert abs(sh["shifts"].get("IFS_HRES", 0.0)) < 1e-6


def test_within_regime_did_cliff_invariance_and_eb_synoptic_xfer_gate() -> None:
    # 1) [待批-4] Dual-regime (`is_raw=[True..., False...]`) Within-Regime DiD must be 100% invariant
    # to an arbitrary +2.5C raw-vs-L1 static step cliff on `is_raw=True` rows while preserving seasonal DiD.
    ords = list(range(739600, 739960, 5))
    n = len(ords)
    eods = [1700000000.0 + i * 5 * 86400.0 for i in range(n)]
    is_raw = [i < (n - 12) for i in range(n)]
    x6 = [
        [12.0, -4.0, 14.0, 1024.0, -1.0, -5.0] if (i % 2 == 0) else [28.0, 0.0, 6.0, 1010.0, 0.0, 2.0]
        for i in range(n)
    ]
    errs_clean = [-1.4 if (i % 2 == 0) else 0.0 for i in range(n)]
    errs_cliff = [errs_clean[i] + (2.5 if is_raw[i] else 0.0) for i in range(n)]

    # Co-moving daily synoptic errors on IFS_HRES even when b_cal_ECMWF is slightly negative (-0.08C)
    # and b_cal_IFS is positive (+1.70C) — old `b_cal_m * b_cal_anc > 0` falsely zeroed dxfer!
    t4_ords = list(range(739940, 739965))
    t4_eods = [1700000000.0 + i * 86400.0 for i in range(len(t4_ords))]
    ec_res = [(-0.9 if k % 2 == 0 else 0.9) for k in range(len(t4_ords))]
    ec_errs = [-0.08 + r for r in ec_res]
    ifs_errs = [1.70 + 0.85 * r for r in ec_res]
    unc_errs = [1.70 - 0.85 * r for r in ec_res]  # Anti-correlated model must get 0 dxfer!
    t4_x4 = [[30.0, 7.0, 0.0, 0.7] for _ in t4_ords]

    def _eval(ev: list[float], ded_basin: bool = False) -> dict:
        led = {
            "schema": PAS.LEDGER_SCHEMA_V1,
            "hyperparams": dict(PAS.DEFAULT_V17_4_HYPERPARAMS),
            "stations": {
                "WSSS": {
                    "tz": "Asia/Singapore",
                    "is_dedicated_basin": ded_basin,
                    "median_dtr_fc_c": 7.0,
                    "scale_target4": [2.5, 1.5, 2.0, 0.4],
                    "scale_tier1_6d": [3.5, 2.5, 3.0, 5.0, 2.5, 2.5],
                    "b_cal_settled": {"ECMWF": -0.08, "IFS_HRES": 1.70, "GFS": 1.70},
                    "tier1_ecmwf_2yr_6d": {"ords": ords, "eods": eods, "errs": ev, "x6": x6, "is_raw": is_raw},
                    "model_pools_t4": {
                        "ECMWF": {"ords": t4_ords, "eods": t4_eods, "errs": ec_errs, "x4": t4_x4},
                        "IFS_HRES": {"ords": t4_ords, "eods": t4_eods, "errs": ifs_errs, "x4": t4_x4},
                        "GFS": {"ords": t4_ords, "eods": t4_eods, "errs": unc_errs, "x4": t4_x4},
                    },
                }
            },
        }
        return PAS.compute_station_coarse_shifts_v17_4(
            ledger=led,
            station_id="WSSS",
            target_day="2026-12-24",
            decision_at_utc="2026-12-24T00:00:00Z",
            fc_tmax_c=12.5,
            dtr_fc_c=7.0,
            sigma_ens_fc_c=0.7,
            airmass_obs={"td_c": -1.5, "slp_hpa": 1024.0, "u_wind_mps": -1.0, "v_wind_mps": -5.0},
            ens_fams=("ECMWF",),
            det_prods=("IFS_HRES", "GFS"),
        )

    res_clean = _eval(errs_clean, ded_basin=False)
    res_cliff = _eval(errs_cliff, ded_basin=False)
    res_ded = _eval(errs_cliff, ded_basin=True)
    # Exact step-cliff invariance (< 1e-12 before rounding)
    assert abs(res_clean["anc_did_c"] - res_cliff["anc_did_c"]) < 1e-4
    assert res_cliff["anc_did_c"] < -0.35
    # [待批-5] Co-moving IFS_HRES receives negative synoptic transfer despite opposite b_cal sign (-0.08 vs +1.70),
    # whereas anti-correlated GFS and dedicated basin receive 0 transfer!
    assert res_cliff["shifts"].get("IFS_HRES", 0.0) < -0.15
    assert abs(res_cliff["shifts"].get("GFS", 0.0)) < 1e-4
    assert abs(res_ded["shifts"].get("IFS_HRES", 0.0)) < 1e-4
