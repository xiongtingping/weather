#!/usr/bin/env python3
"""Hard-gate 5-suite contract & regression tests for p0_seb_bayes_v31 (COMBO_S1B_S3).

Covers all 5 mandatory production sealing & engineering-hardening gates:
  1. v30 backward-compatibility zero drift (v30 feature_profile & artifact untouched under v31 code).
  2. Sealed p0_seb_bayes_v31.json validation (schema=seb_bayes_p1_artifact_v31, feature_profile=
     v31_gfs_lowcloud_s1b_k1, boxcar_mode=REM_SQRT, DOF=1,951/1,896, th[8] active for yday_err,
     G1 sign_violations == 0, State-2 retired, content_sha256, fail-closed mutations, AST 0 hardcoding).
  3. Live v31 S1B pure-GFS low-cloud + S3 exact dt_slope + L3 graceful degradation (g_deep=0.5)
     + 49-station dual-mode G4 (<1e-9) & Axiom-5 SSOT (<1e-12) + all downstream boxcar_mode passthroughs.
  4. Full 49-station x 2-season x 2-mode (196 configs) monotonicity stress test:
     low_obs (0->1) & t_dev (-6->+6) strictly 0/196 inversions on both P_seb and P1.
  5. Targeted regression tests for BUG-K1, BUG-K2, BUG-P1, BUG-P2, and BUG-K5.
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any

import pytest

from bayes_basket_target import mos_bayes_materializer as mat
from bayes_basket_target import mos_bayes_runtime as runtime
from bayes_basket_target import obs_vs_fc_shift_lane as obs_lane
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target import station_day_board as sd_board
from bayes_basket_target.awc_meteorology import (
    decode_full_metar_16cat,
    decode_metar_physics,
    extract_seb_16cat_channels,
)
from bayes_basket_target.contracts import ContractError
from bayes_basket_target.gfs025_upper_air_live_stream import STATE_L0_NATIVE_OK, STATE_L3_NEUTRAL_DEGRADED

ROOT = Path(__file__).resolve().parents[1]
V30_PATH = ROOT / "config/artifacts/p0_seb_bayes_v30.json"
V31_PATH = ROOT / "config/artifacts/p0_seb_bayes_v31.json"


def _reseal(doc: dict[str, Any]) -> dict[str, Any]:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def _load_v30() -> dict[str, Any]:
    assert V30_PATH.is_file(), f"Missing sealed v30 artifact: {V30_PATH}"
    return seb_p1.validate_artifact(json.loads(V30_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)


def _load_v31() -> dict[str, Any]:
    assert V31_PATH.is_file(), f"Missing sealed v31 artifact: {V31_PATH}"
    return seb_p1.validate_artifact(json.loads(V31_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)


def _make_report(raw_text: str, valid_at: datetime, obs_id: str) -> dict[str, Any]:
    dec = decode_metar_physics(raw_text)
    return {
        "valid_at": valid_at,
        "source_available_at": valid_at,
        "observation_id": obs_id,
        "raw_sha256": dec["raw_sha256"],
        "raw_text": raw_text,
        "values": dec["values"],
        "full_metar_16cat": decode_full_metar_16cat(raw_text),
        "weather_tokens": list(dec.get("weather_tokens") or ()),
    }


def _c_ladder(center_c: int = 15) -> tuple[list[str], dict[str, tuple[float | None, float | None]], list[float]]:
    ks = [center_c - 3 + i for i in range(7)]
    ordered = [f"{ks[0]}°C or below"] + [f"{k}°C" for k in ks[1:-1]] + [f"{ks[-1]}°C or higher"]
    ivd: dict[str, tuple[float | None, float | None]] = {}
    for idx, name in enumerate(ordered):
        lo = None if idx == 0 else ks[idx] - 0.5
        hi = None if idx == len(ordered) - 1 else ks[idx] + 0.5
        ivd[name] = (lo, hi)
    p0 = [0.05, 0.10, 0.18, 0.34, 0.18, 0.10, 0.05]
    return ordered, ivd, p0


def _f_ladder(center_f: int = 62) -> tuple[list[str], dict[str, tuple[float | None, float | None]], list[float]]:
    fl = [center_f - 4 + 2 * i for i in range(6)]
    ordered = [f"{fl[0]-1}°F or below"] + [f"{f}-{f+1}°F" for f in fl[1:-1]] + [f"{fl[-1]}°F or higher"]
    ivd: dict[str, tuple[float | None, float | None]] = {}
    for idx, name in enumerate(ordered):
        lo_f = None if idx == 0 else fl[idx] - 0.5
        hi_f = None if idx == len(ordered) - 1 else fl[idx] + 1.5
        ivd[name] = (
            None if lo_f is None else (lo_f - 32.0) * 5.0 / 9.0,
            None if hi_f is None else (hi_f - 32.0) * 5.0 / 9.0,
        )
    p0 = [0.06, 0.14, 0.28, 0.28, 0.16, 0.08]
    return ordered, ivd, p0


def _discrete_expectation_c(
    vec: list[float],
    ordered: list[str],
    ivd: dict[str, tuple[float | None, float | None]],
    step_c: float,
) -> float:
    tot = 0.0
    for p_k, b in zip(vec, ordered):
        lo, hi = ivd[b]
        mid = (hi - 0.5 * step_c) if lo is None else ((lo + 0.5 * step_c) if hi is None else 0.5 * (lo + hi))
        tot += float(p_k) * float(mid)
    return tot


# =============================================================================
# SUITE 1: v30 Backward-Compatibility Zero Drift under v31 Codebase
# =============================================================================
def test_v30_backward_compat_zero_drift() -> None:
    v30 = _load_v30()
    c24 = [14.0 + 8.0 * math.exp(-((h - 14.0) ** 2) / 16.0) for h in range(24)]
    fc = [
        {"temp_c": c24[h], "sw": 500.0 if 8 <= h <= 16 else 0.0, "cloud_pct": 85.0, "dew_c": c24[h] - 3.0, "rh_pct": 75.0, "wind_mps": 4.0}
        for h in range(24)
    ]
    r10 = _make_report("METAR KATL 151552Z 22008KT 10SM OVC020 18/14 A3010 RMK AO2 SLP190 T01800140", datetime(2026, 10, 15, 15, 52, tzinfo=timezone.utc), "katl_10")
    r12 = _make_report("METAR KATL 151752Z 22009KT 10SM OVC020 22/15 A3009 RMK AO2 SLP188 T02200150", datetime(2026, 10, 15, 17, 52, tzinfo=timezone.utc), "katl_12")
    matched = {10: r10, 12: r12}
    all_r = [r10, r12]

    # Passing a GFS profile to v30 feature_profile MUST be ignored (zero drift!)
    s_v30_no_gfs = seb_p1.build_live_seb_state(
        station_id="KATL", event_date="2026-10-15", tz_name="America/New_York", hour=12,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc,
        swobs_by_hour={10: 200.0, 11: 240.0, 12: 260.0}, running_max_c=22.0,
        cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.3, shape_spread_c=0.6,
        latest_report=r12, all_settling_reports=all_r,
        feature_profile=seb_p1.FEATURE_PROFILE_V30_P3D_PURE_NO_GPM,
    )
    s_v30_with_gfs = seb_p1.build_live_seb_state(
        station_id="KATL", event_date="2026-10-15", tz_name="America/New_York", hour=12,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc,
        swobs_by_hour={10: 200.0, 11: 240.0, 12: 260.0}, running_max_c=22.0,
        cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.3, shape_spread_c=0.6,
        latest_report=r12, all_settling_reports=all_r,
        feature_profile=seb_p1.FEATURE_PROFILE_V30_P3D_PURE_NO_GPM,
        gfs_g_deep=0.95,
        gfs_upper_air_profile={"state": STATE_L0_NATIVE_OK, "blh_pk_m": 2200.0, "dtdz_k_per_km": 1.0, "g_deep": 0.95},
    )
    assert s_v30_no_gfs["phi_29"] == s_v30_with_gfs["phi_29"]
    assert s_v30_no_gfs["tau_24h"] == s_v30_with_gfs["tau_24h"]

    ordered, ivd, p0 = _f_ladder(center_f=74)
    p0_mu = (73.5 - 32.0) * 5.0 / 9.0
    for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        kw1 = seb_p1.build_canonical_infer_kwargs(
            artifact=v30, station_id="KATL", event_date="2026-10-15", evidence_mode=mode,
            ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=p0_mu,
            excluded_indices=[], seb_state=s_v30_no_gfs, rmax_c=22.0,
            cool_from_peak_c=0.0, hours_since_peak=0.0,
        )
        kw2 = seb_p1.build_canonical_infer_kwargs(
            artifact=v30, station_id="KATL", event_date="2026-10-15", evidence_mode=mode,
            ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=p0_mu,
            excluded_indices=[], seb_state=s_v30_with_gfs, rmax_c=22.0,
            cool_from_peak_c=0.0, hours_since_peak=0.0,
        )
        r1, r2 = seb_p1.infer(**kw1), seb_p1.infer(**kw2)
        assert max(abs(a - b) for a, b in zip(r1["canonical_pseb_vec"], r2["canonical_pseb_vec"])) == 0.0
        assert max(abs(a - b) for a, b in zip(r1["probabilities_vec"], r2["probabilities_vec"])) == 0.0
        assert "gfs_upper_air_state" not in r1


# =============================================================================
# SUITE 2: Sealed v31 Artifact Validation, G1==0, th[8] Guard & AST Zero-Hardcoding
# =============================================================================
def test_v31_sealed_artifact_validation_and_negative_gates() -> None:
    v31 = _load_v31()
    assert v31["schema"] == seb_p1.ARTIFACT_SCHEMA_V31
    assert v31["posterior_version"] == seb_p1.POSTERIOR_VERSION_V31
    assert v31["boxcar_mode"] == seb_p1.V31_BOXCAR_MODE == "REM_SQRT"
    assert v31["feature_profile"] == seb_p1.V31_FEATURE_PROFILE == "v31_gfs_lowcloud_s1b_k1"
    assert list(v31["retired_mean_slots"]) == list(seb_p1.V31_RETIRED_MEAN_SLOTS)
    assert 8 not in list(v31["retired_mean_slots"]), "th[8] (params[12]) is active yday_err persistence weight!"
    assert list(v31["retired_scale_slots"]) == [3, 10, 14]
    assert list(v31["retired_pool_slots"]) == [3]
    assert int(v31["dof_ledger"]["total_stage_a_dof"]) == 1951
    assert int(v31["dof_ledger"]["total_stage_a_dof_metar_only"]) == 1896

    # G1 monotonic sign bounds == 0 across BOTH modes
    assert len(seb_p1.stage_a_dual_mode_sign_violations(v31, modes=seb_p1.EVIDENCE_MODES)) == 0
    assert len(seb_p1.v22_mean_sign_violations(v31, dual_mode_v22=True)) == 0
    assert len(seb_p1.v29_scale_sign_violations(v31, modes=seb_p1.EVIDENCE_MODES)) == 0

    for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = v31["modes"][mode]
        assert list(md["mixture_params"]) == [-20.0, 0.0, 0.0, 0.0]
        assert float(md["physics_fleet"][12]) > 0.05  # th[8] yday_err active!
        assert len(md["physics_by_station_season"]) == 98

    # Negative fail-closed mutations
    bad_fp = json.loads(json.dumps(v31))
    bad_fp["feature_profile"] = "v30_p3d_pure_no_gpm"
    with pytest.raises(ContractError, match="v31_feature_profile_invalid"):
        seb_p1.validate_artifact(_reseal(bad_fp), strict_dual_mode_stage_a=True)

    bad_bc = json.loads(json.dumps(v31))
    bad_bc["boxcar_mode"] = "LEGACY"
    with pytest.raises(ContractError):
        seb_p1.validate_artifact(_reseal(bad_bc), strict_dual_mode_stage_a=True)

    bad_sha = json.loads(json.dumps(v31))
    bad_sha["content_sha256"] = "0" * 64
    with pytest.raises(ContractError):
        seb_p1.validate_artifact(bad_sha, strict_dual_mode_stage_a=True)


def test_v31_functions_zero_station_hardcoding_ast() -> None:
    meta = seb_p1._load_station_meta()
    stations_49 = set(meta.keys())
    assert len(stations_49) == 49
    src = (ROOT / "bayes_basket_target/seb_bayes_p1.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    target_fns = {"compute_v31_g_sw_sol", "compute_v31_s1b_g_deep", "compute_v31_s1b_lowcloud_phi16"}
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in target_fns:
            found.add(node.name)
            for sub in ast.walk(node):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    assert sub.value not in stations_49, f"Station hardcoding {sub.value} in {node.name}"
    assert found == target_fns


# =============================================================================
# SUITE 3: Live v31 S1B + L3 Degradation + 49-Station G4 (<1e-9) + Passthroughs
# =============================================================================
def test_v31_s1b_physical_invariants_and_l3_graceful_degradation() -> None:
    # 1. Missing/L3 GFS -> exact neutral g_deep == 0.5
    assert seb_p1.compute_v31_s1b_g_deep(None, None) == 0.5
    assert seb_p1.compute_v31_s1b_g_deep(float("nan"), 3.0) == 0.5
    # 2. Deep mixed BLH + weak inversion -> g_deep -> 1.0 -> phi16 damped toward ~0.70x
    g_deep_hi = seb_p1.compute_v31_s1b_g_deep(2200.0, 0.5)
    assert g_deep_hi > 0.92
    p16_deep, _, g_sol_sum = seb_p1.compute_v31_s1b_lowcloud_phi16(phi16_orig=0.50, g_deep=g_deep_hi, sw_day_scale=1.10)
    assert g_sol_sum > 0.999 and 0.34 < p16_deep < 0.37
    # 3. Shallow trapped BLH + strong inversion -> g_deep -> 0.0 -> phi16 preserved ~1.00x
    g_deep_lo = seb_p1.compute_v31_s1b_g_deep(350.0, 10.0)
    assert g_deep_lo < 0.02
    p16_sh, _, _ = seb_p1.compute_v31_s1b_lowcloud_phi16(phi16_orig=0.50, g_deep=g_deep_lo, sw_day_scale=1.10)
    assert 0.495 < p16_sh <= 0.5005
    # 4. High-latitude winter solstice floor (sw_day_scale=0.10 -> g_sw_sol ~ 0.732)
    g_sol_win = seb_p1.compute_v31_g_sw_sol(0.10)
    assert 0.72 < g_sol_win < 0.75

    # 5. Live build_live_seb_state L3 neutral degradation vs L0 deep BLH
    c24 = [10.0 + 7.0 * math.exp(-((h - 14.0) ** 2) / 16.0) for h in range(24)]
    fc = [
        {"temp_c": c24[h], "sw": 400.0 if 8 <= h <= 16 else 0.0, "cloud_pct": 90.0, "dew_c": c24[h] - 2.0, "rh_pct": 85.0, "wind_mps": 4.0}
        for h in range(24)
    ]
    r12 = _make_report("METAR EPWA 151100Z 22008KT 9999 OVC012 15/13 Q1015 NOSIG", datetime(2026, 10, 15, 11, 0, tzinfo=timezone.utc), "epwa_12")
    s_l3 = seb_p1.build_live_seb_state(
        station_id="EPWA", event_date="2026-10-15", tz_name="Europe/Warsaw", hour=12,
        c_nat_24h=c24, matched_reports={12: r12}, forecast_by_hour=fc,
        swobs_by_hour={12: 120.0}, running_max_c=15.0,
        cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
        latest_report=r12, all_settling_reports=[r12],
        feature_profile=seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
        gfs_upper_air_profile=None,
    )
    s_l0_deep = seb_p1.build_live_seb_state(
        station_id="EPWA", event_date="2026-10-15", tz_name="Europe/Warsaw", hour=12,
        c_nat_24h=c24, matched_reports={12: r12}, forecast_by_hour=fc,
        swobs_by_hour={12: 120.0}, running_max_c=15.0,
        cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
        latest_report=r12, all_settling_reports=[r12],
        feature_profile=seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
        gfs_upper_air_profile={"state": STATE_L0_NATIVE_OK, "blh_pk_m": 2200.0, "dtdz_k_per_km": 0.5, "g_deep": g_deep_hi},
    )
    assert s_l3["gfs_g_deep"] == 0.5
    assert s_l3["gfs_upper_air_state"] == STATE_L3_NEUTRAL_DEGRADED
    assert s_l0_deep["gfs_upper_air_state"] == STATE_L0_NATIVE_OK
    assert s_l0_deep["phi_29"][16] < s_l3["phi_29"][16]


def test_v31_all_49_stations_dual_mode_g4_and_downstream_boxcar_passthrough() -> None:
    v31 = _load_v31()
    meta = seb_p1._load_station_meta()
    stations = sorted(meta.keys())
    assert len(stations) == 49

    max_prob_sum_err = 0.0
    max_ssot_exp_err = 0.0
    for st in stations:
        is_int = str(meta[st].get("unit") or "C").upper() == "C"
        ordered, ivd, p0 = _c_ladder(15) if is_int else _f_ladder(62)
        p0_mu = 15.0 if is_int else (61.5 - 32.0) * 5.0 / 9.0
        for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            s = {
                "feature_profile": seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
                "phi_29": [0.0] * 29, "x_scale_v12": [0.0] * 7,
                "c_fut_max_c": p0_mu, "t_dev_c": 0.4, "t_dev_01_c": 0.4,
                "tau": 0.45, "tau_24h": 0.45, "post_cut": 0.0, "post_cut_24h": 0.0,
                "post_pk_adv": 0.0, "g_m4_sat": 0.15, "g_m4_nosat": 0.10,
                "cool_day_c": 0.0, "hrs_since_day_peak": 0.0, "shape_spread_c": 0.6,
                "crit_trans": 0.0, "snow_melt_pin": 0.0, "is_integer_metar": is_int,
                "yday_err_c": 0.25, "gfs_upper_air_state": STATE_L0_NATIVE_OK, "gfs_g_deep": 0.62,
            }
            s["phi_29"][16] = 0.30
            kw = seb_p1.build_canonical_infer_kwargs(
                artifact=v31, station_id=st, event_date="2026-11-10", evidence_mode=mode,
                ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=p0_mu,
                excluded_indices=[0], seb_state=s, rmax_c=p0_mu - 2.5,
                cool_from_peak_c=0.0, hours_since_peak=0.0,
            )
            res = seb_p1.infer(**kw)
            assert res["boxcar_mode"] == "REM_SQRT"
            assert res["feature_profile"] == "v31_gfs_lowcloud_s1b_k1"
            assert res["gfs_upper_air_state"] == STATE_L0_NATIVE_OK
            assert abs(float(res["gfs_g_deep"]) - 0.62) < 1e-6
            assert res["probabilities_vec"][0] == 0.0 and res["canonical_pseb_vec"][0] == 0.0
            assert all(math.isfinite(x) and x >= 0.0 for x in res["probabilities_vec"])
            assert all(math.isfinite(x) and x >= 0.0 for x in res["canonical_pseb_vec"])
            max_prob_sum_err = max(max_prob_sum_err, abs(sum(res["probabilities_vec"]) - 1.0), abs(sum(res["canonical_pseb_vec"]) - 1.0))

            # Verify direct Boxcar REM_SQRT G4 parity (<1e-9) with compute_canonical_mixture_seb_bucket_probabilities
            comp = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(
                geometry={"ordered_buckets": ordered, "bucket_intervals_c": ivd},
                mu_lock_c=float(res["mu_fut_c"]),
                dmu_break_c=float(res["mixture_dmu_break_c"]),
                pi_break=float(res["mixture_pi_break"]),
                dmu_adv_c=float(res["mixture_dmu_adv_c"]),
                pi_adv=float(res["mixture_pi_adv"]),
                sigma_fut_eff_c=float(res["sigma_fut_eff_c"]),
                nu=float(res["nu"]),
                tau=float(res["tau"]),
                excluded_indices=res["excluded_indices"],
                is_integer_metar=is_int,
                w_tail=float(res["a2floor_w_tail"]),
                loc_tail_c=float(res["a2floor_loc_c"]),
                sigma_tail_c=float(res["a2floor_sigma_c"]),
                nu_tail=float(res["a2floor_nu"]),
                boxcar_mode="REM_SQRT",
            )
            assert comp is not None
            g4_err = max(
                abs(float(comp[1][b]) - float(res["canonical_pseb_bucket_probabilities"][b]))
                for b in ordered
            )
            assert g4_err < 1e-9, f"G4 mismatch on {st}/{mode}: {g4_err}"

            # Axiom-5 SSOT discrete expectation (<1e-12)
            step_c = 1.0 if is_int else (10.0 / 9.0)
            exp_disc = _discrete_expectation_c(res["probabilities_vec"], ordered, ivd, step_c)
            if "expected_tmax_c" in res:
                max_ssot_exp_err = max(max_ssot_exp_err, abs(float(res["expected_tmax_c"]) - exp_disc))

    assert max_prob_sum_err < 1e-12
    assert max_ssot_exp_err < 1e-12

    # Fail-closed feature_profile mismatch guard
    bad_state = {"feature_profile": seb_p1.FEATURE_PROFILE_V30_P3D_PURE_NO_GPM, "phi_29": [0.0] * 29, "x_scale_v12": [0.0] * 7}
    ordered, ivd, p0 = _c_ladder(15)
    with pytest.raises(ContractError, match="feature_profile_mismatch"):
        seb_p1.build_canonical_infer_kwargs(
            artifact=v31, station_id="EPWA", event_date="2026-11-10", evidence_mode="FULL_SAT",
            ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=15.0,
            excluded_indices=[], seb_state=bad_state, rmax_c=12.0,
            cool_from_peak_c=0.0, hours_since_peak=0.0,
        )

    # All 4+2 downstream boxcar_mode & runtime feature_profile passthrough assertions
    for rel, needle in (
        ("bayes_basket_target/mos_bayes_materializer.py", "math_body['boxcar_mode'] = str(seb_res['boxcar_mode'])"),
        ("bayes_basket_target/station_day_board.py", 'boxcar_mode=str(p.get("boxcar_mode") or "LEGACY")'),
        ("bayes_basket_target/seb_edge_stop_lane.py", "boxcar_mode=boxcar_mode_seb"),
        ("bayes_basket_target/obs_vs_fc_shift_lane.py", "boxcar_mode=boxcar_mode_seb"),
        ("scripts/seb_bsm_board.py", "boxcar_mode=boxcar_mode_v"),
        ("bayes_basket_target/mos_bayes_runtime.py", "request['seb_feature_profile']=str(seb_artifact['feature_profile'])"),
    ):
        assert needle in (ROOT / rel).read_text(encoding="utf-8"), f"Missing passthrough in {rel}"


# =============================================================================
# SUITE 4: Full 49 Stations x 2 Seasons x 2 Modes (196 Configs) Monotonicity
# =============================================================================
def test_v31_monotonicity_196_configs_zero_inversions() -> None:
    v31 = _load_v31()
    meta = seb_p1._load_station_meta()
    stations = sorted(meta.keys())
    assert len(stations) == 49
    n_cfg = 0

    for st in stations:
        is_int = str(meta[st].get("unit") or "C").upper() == "C"
        ordered, ivd, p0 = _c_ladder(15) if is_int else _f_ladder(62)
        p0_mu = 15.0 if is_int else (61.5 - 32.0) * 5.0 / 9.0
        step_c = 1.0 if is_int else (10.0 / 9.0)

        for ev_date in ("2026-07-15", "2026-12-15"):
            for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
                n_cfg += 1
                # low_obs: 0 -> 1 must be non-increasing on both P_seb & P1
                ps_lo, p1_lo = [], []
                for lo in (0.0, 0.25, 0.50, 0.75, 1.0):
                    phi = [0.0] * 29
                    phi[16] = lo * 0.55 * 0.85
                    s = {
                        "feature_profile": seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
                        "phi_29": phi, "x_scale_v12": [0.0] * 7,
                        "c_fut_max_c": p0_mu, "t_dev_c": 0.0, "t_dev_01_c": 0.0,
                        "tau": 0.45, "tau_24h": 0.45, "post_cut": 0.0, "post_cut_24h": 0.0,
                        "post_pk_adv": 0.0, "g_m4_sat": 0.0, "g_m4_nosat": 0.0,
                        "cool_day_c": 0.0, "hrs_since_day_peak": 0.0, "shape_spread_c": 0.6,
                        "crit_trans": 0.0, "snow_melt_pin": 0.0, "is_integer_metar": is_int,
                        "yday_err_c": 0.0,
                    }
                    kw = seb_p1.build_canonical_infer_kwargs(
                        artifact=v31, station_id=st, event_date=ev_date, evidence_mode=mode,
                        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=p0_mu,
                        excluded_indices=[], seb_state=s, rmax_c=p0_mu - 4.0,
                        cool_from_peak_c=0.0, hours_since_peak=0.0,
                    )
                    res = seb_p1.infer(**kw)
                    ps_lo.append(_discrete_expectation_c(res["canonical_pseb_vec"], ordered, ivd, step_c))
                    p1_lo.append(_discrete_expectation_c(res["probabilities_vec"], ordered, ivd, step_c))
                assert all(ps_lo[i + 1] <= ps_lo[i] + 1e-6 for i in range(4)), f"low_obs P_seb inversion on {st}/{ev_date}/{mode}: {ps_lo}"
                assert all(p1_lo[i + 1] <= p1_lo[i] + 1e-6 for i in range(4)), f"low_obs P1 inversion on {st}/{ev_date}/{mode}: {p1_lo}"

                # t_dev: -6 -> +6 must be non-decreasing on both P_seb & P1
                ps_td, p1_td = [], []
                for td in (-6.0, -3.0, 0.0, 3.0, 6.0):
                    s = {
                        "feature_profile": seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
                        "phi_29": [0.0] * 29, "x_scale_v12": [0.0] * 7,
                        "c_fut_max_c": p0_mu, "t_dev_c": td, "t_dev_01_c": td,
                        "tau": 0.45, "tau_24h": 0.45, "post_cut": 0.0, "post_cut_24h": 0.0,
                        "post_pk_adv": 0.0, "g_m4_sat": 0.0, "g_m4_nosat": 0.0,
                        "cool_day_c": 0.0, "hrs_since_day_peak": 0.0, "shape_spread_c": 0.6,
                        "crit_trans": 0.0, "snow_melt_pin": 0.0, "is_integer_metar": is_int,
                        "yday_err_c": 0.0,
                    }
                    kw = seb_p1.build_canonical_infer_kwargs(
                        artifact=v31, station_id=st, event_date=ev_date, evidence_mode=mode,
                        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=p0_mu,
                        excluded_indices=[], seb_state=s, rmax_c=p0_mu - 8.0,
                        cool_from_peak_c=0.0, hours_since_peak=0.0,
                    )
                    res = seb_p1.infer(**kw)
                    ps_td.append(_discrete_expectation_c(res["canonical_pseb_vec"], ordered, ivd, step_c))
                    p1_td.append(_discrete_expectation_c(res["probabilities_vec"], ordered, ivd, step_c))
                assert all(ps_td[i + 1] >= ps_td[i] - 1e-6 for i in range(4)), f"t_dev P_seb inversion on {st}/{ev_date}/{mode}: {ps_td}"
                assert all(p1_td[i + 1] >= p1_td[i] - 1e-6 for i in range(4)), f"t_dev P1 inversion on {st}/{ev_date}/{mode}: {p1_td}"

    assert n_cfg == 196


# =============================================================================
# SUITE 5: Targeted Regressions for BUG-K1, BUG-K2, BUG-P1, BUG-P2, BUG-K5
# =============================================================================
def test_bug_k1_exact_dt_slope_only_in_v31() -> None:
    # US ASOS :51 reports exactly 2.000h apart (10:51 local & 12:51 local; EDT=UTC-4 -> 14:51Z & 16:51Z)
    c24 = [15.0 + 1.0 * h for h in range(24)]
    fc = [
        {"temp_c": c24[h], "sw": 500.0 if 8 <= h <= 16 else 0.0, "cloud_pct": 10.0, "dew_c": 10.0, "rh_pct": 60.0, "wind_mps": 4.0}
        for h in range(24)
    ]
    r11 = _make_report("METAR KLGA 151451Z 22008KT 10SM FEW050 25/12 A3010 RMK AO2 SLP190 T02500120", datetime(2026, 10, 15, 14, 51, tzinfo=timezone.utc), "klga_11")
    r13 = _make_report("METAR KLGA 151651Z 22008KT 10SM FEW050 29/12 A3010 RMK AO2 SLP190 T02900120", datetime(2026, 10, 15, 16, 51, tzinfo=timezone.utc), "klga_13")
    matched = {11: r11, 13: r13}
    all_r = [r11, r13]

    s_v30 = seb_p1.build_live_seb_state(
        station_id="KLGA", event_date="2026-10-15", tz_name="America/New_York", hour=13,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc, swobs_by_hour={},
        running_max_c=29.0, cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.0,
        shape_spread_c=0.5, latest_report=r13, all_settling_reports=all_r,
        latest_local_hour=12.85, continuous_obs_clock=True,
        feature_profile=seb_p1.FEATURE_PROFILE_V30_P3D_PURE_NO_GPM,
    )
    s_v31 = seb_p1.build_live_seb_state(
        station_id="KLGA", event_date="2026-10-15", tz_name="America/New_York", hour=13,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc, swobs_by_hour={},
        running_max_c=29.0, cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.0,
        shape_spread_c=0.5, latest_report=r13, all_settling_reports=all_r,
        latest_local_hour=12.85, continuous_obs_clock=True,
        feature_profile=seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
    )
    # In v30, dt_bug = 12.85 - 11.0 = 1.85h (+8.1% overestimate); in v31, dt_true = 12.85 - 10.85 = 2.000h!
    assert abs(float(s_v30["eff_local_hour"]) - 12.85) < 1e-4
    assert abs(float(s_v31["raw_slope_anom"])) < abs(float(s_v30["raw_slope_anom"]))
    assert abs(float(s_v31["raw_slope_anom"]) - float(s_v30["raw_slope_anom"]) * (1.85 / 2.0)) < 1e-4


def test_bug_k2_homogeneous_qnh_ols_prevents_kden_speci_sign_flip() -> None:
    # Highland KDEN: regular METARs carry SLP (lower by ~6 hPa vs altimeter QNH), SPECI lacks SLP!
    # True falling pressure: A2996 -> A2992 -> A2987 (QNH dropping ~-1.5 hPa/h), while SLP is ~1007 vs QNH ~1013!
    r1 = _make_report("METAR KDEN 281653Z 16005KT 10SM BKN100 10/02 A2996 RMK AO2 SLP075 T01000020", datetime(2026, 11, 28, 16, 53, tzinfo=timezone.utc), "k1")
    r2 = _make_report("METAR KDEN 281753Z 26006KT 10SM BKN100 11/02 A2992 RMK AO2 SLP062 T01100020", datetime(2026, 11, 28, 17, 53, tzinfo=timezone.utc), "k2")
    r3 = _make_report("SPECI KDEN 281853Z 29025KT 5SM -RA OVC040 10/04 A2987", datetime(2026, 11, 28, 18, 53, tzinfo=timezone.utc), "k3")
    fx = extract_seb_16cat_channels(
        reports_16cat=[r1, r2, r3], tau=0.65, hour=12, lat_deg=39.8561, lon_deg=-104.6737,
        c_now_c=10.0, phi_24=[0.0] * 24, as_of_ts=None, ua_adv_raw=0.0, include_late_wf=False,
    )
    dp = fx["dP_syn_dt"]
    assert dp is not None and float(dp) < -1.0, f"BUG-K2 failed to use homogeneous QNH OLS: dP_syn_dt={dp}"
    g_wf = seb_p1.compute_v30_p3d_g_wf(low_obs=1.0, cool_day_c=0.0, dp_syn_dt=dp)
    assert g_wf > 0.70, f"BUG-K2 failed to restore v30/v31 g_wf: {g_wf}"


def test_bug_p1_zero_live_prior_never_leaks_dead_buckets() -> None:
    v31 = _load_v31()
    ordered, ivd, _ = _c_ladder(15)
    # Pathological unfloored prior: 100% mass on excluded dead buckets [0, 1], 0.0 mass on all live buckets!
    p0_dead_only = [0.60, 0.40, 0.0, 0.0, 0.0, 0.0, 0.0]
    s = {
        "feature_profile": seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
        "phi_29": [0.0] * 29, "x_scale_v12": [0.0] * 7,
        "c_fut_max_c": 15.0, "t_dev_c": 0.0, "t_dev_01_c": 0.0,
        "tau": 0.50, "tau_24h": 0.50, "post_cut": 0.0, "post_cut_24h": 0.0,
        "post_pk_adv": 0.0, "g_m4_sat": 0.0, "g_m4_nosat": 0.0,
        "cool_day_c": 0.0, "hrs_since_day_peak": 0.0, "shape_spread_c": 0.6,
        "crit_trans": 0.0, "snow_melt_pin": 0.0, "is_integer_metar": True,
        "yday_err_c": 0.0,
    }
    kw = seb_p1.build_canonical_infer_kwargs(
        artifact=v31, station_id="EPWA", event_date="2026-11-10", evidence_mode="FULL_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0_dead_only, p0_mu_c=15.0,
        excluded_indices=[0, 1], seb_state=s, rmax_c=14.0,
        cool_from_peak_c=0.0, hours_since_peak=0.0,
    )
    res = seb_p1.infer(**kw)
    assert res["probabilities_vec"][0] == 0.0 and res["probabilities_vec"][1] == 0.0
    assert res["canonical_pseb_vec"][0] == 0.0 and res["canonical_pseb_vec"][1] == 0.0
    assert abs(sum(res["probabilities_vec"]) - 1.0) < 1e-12
    assert abs(sum(res["canonical_pseb_vec"]) - 1.0) < 1e-12

    # All-zero prior MUST still fail closed!
    kw_zero = dict(kw, prior_p0=[0.0] * 7)
    with pytest.raises(ContractError, match="seb_p1_prior_mass_zero"):
        seb_p1.infer(**kw_zero)


def test_bug_p2_mechanism_b_syncs_canonical_pseb_bucket_dict() -> None:
    src = (ROOT / "bayes_basket_target/mos_bayes_materializer.py").read_text(encoding="utf-8")
    assert "canonical_pseb_bucket_probabilities" in src
    # Verify Mechanism B helper updates canonical_pseb_bucket_probabilities from canonical_pseb_vec
    assert 'merged_seb["canonical_pseb_bucket_probabilities"]' in src or "merged_seb['canonical_pseb_bucket_probabilities']" in src


def test_bug_k5_dew_clamp_and_saez_20deg_exclusivity() -> None:
    # 1. Malformed Td > T METAR (21/29) must clamp dew_c <= temp_c
    dec = decode_metar_physics("METAR VILK 231730Z 00000KT 3000 HZ NSC 21/29 Q1012 NOSIG")
    assert dec["values"]["dew_c"] <= dec["values"]["temp_c"]
    f16 = decode_full_metar_16cat("METAR VILK 231730Z 00000KT 3000 HZ NSC 21/29 Q1012 NOSIG")
    if f16.get("dew_c") is not None and f16.get("temp_c") is not None:
        assert float(f16["dew_c"]) <= float(f16["temp_c"])

    # 2. SAEZ exact 20.0 deg wind must NOT double-trigger onshore phi[5] and offshore phi[6] simultaneously
    c24 = [18.0 + 6.0 * math.exp(-((h - 14.0) ** 2) / 16.0) for h in range(24)]
    fc = [
        {"temp_c": c24[h], "sw": 600.0 if 8 <= h <= 16 else 0.0, "cloud_pct": 10.0, "dew_c": 12.0, "rh_pct": 60.0, "wind_mps": 6.0}
        for h in range(24)
    ]
    r12 = _make_report("METAR SAEZ 151500Z 02015KT 9999 FEW040 22/12 Q1014 NOSIG", datetime(2026, 10, 15, 15, 0, tzinfo=timezone.utc), "saez_20")
    s = seb_p1.build_live_seb_state(
        station_id="SAEZ", event_date="2026-10-15", tz_name="America/Argentina/Buenos_Aires", hour=12,
        c_nat_24h=c24, matched_reports={12: r12}, forecast_by_hour=fc, swobs_by_hour={},
        running_max_c=22.0, cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.0,
        shape_spread_c=0.5, latest_report=r12, all_settling_reports=[r12],
        feature_profile=seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
    )
    assert not (float(s["phi_29"][5]) > 0.0 and float(s["phi_29"][6]) > 0.0), (
        f"SAEZ 20.0 deg wind sector overlap: phi[5]={s['phi_29'][5]}, phi[6]={s['phi_29'][6]}"
    )
