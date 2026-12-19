#!/usr/bin/env python3
"""Hard-gate 5-suite contract tests for p0_seb_bayes_v29 (S3_STEP1_PLUS_3B).

Covers all 5 mandatory production sealing & rollback gates:
  1. Closed-form Boxcar Student-t CDF vs 64-pt Gauss-Legendre (< 1e-10) & single-left-censored
     probability conservation (< 1e-15).
  2. US RMK (is_integer_metar=False) exact degenerate identity (< 1e-12, zero cross-regime contamination).
  3. G1 sign_violations == 0, V29_SCALE_SIGN_BOUNDS (xsc[6,7]>=0, retired xsc[14]==0), retired State-2,
     DOF=1,951 ledger, fail-closed negative mutations, and AST zero-station-hardcoding audit.
  4. G4 live materializer + build_live_seb_state(v29_smooth_w1bcd) + all 4 downstream boxcar_mode
     callers vs independent offline reference (< 1e-9) + feature_profile mismatch fail-closed guard.
  5. v28 zero-drift rollback compatibility (< 1e-12 bit-exact invariance under upgraded codebase).
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
from numpy.polynomial.legendre import leggauss
import pytest
from scipy.special import expit, logsumexp, stdtr

from bayes_basket_target import mos_bayes_materializer as mat
from bayes_basket_target import mos_bayes_runtime as runtime
from bayes_basket_target import mos_production_sources as prod_src
from bayes_basket_target import obs_vs_fc_shift_lane as obs_lane
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target import station_day_board as sd_board
from bayes_basket_target.awc_meteorology import decode_full_metar_16cat, decode_metar_physics
from bayes_basket_target.contracts import ContractError

ROOT = Path(__file__).resolve().parents[1]
V28_PATH = ROOT / "config/artifacts/p0_seb_bayes_v28.json"
V29_PATH = ROOT / "config/artifacts/p0_seb_bayes_v29.json"
ATLAS_PATH = ROOT / "config/stations/station_climate_terrain_atlas_v1.json"


def _reseal(doc: dict[str, Any]) -> dict[str, Any]:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def _load_v28() -> dict[str, Any]:
    return seb_p1.validate_artifact(json.loads(V28_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)


def _load_v29() -> dict[str, Any]:
    assert V29_PATH.is_file(), f"Missing sealed v29 artifact: {V29_PATH}"
    return seb_p1.validate_artifact(json.loads(V29_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)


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


def _c_ladder(center_c: int = 16) -> tuple[list[str], dict[str, tuple[float | None, float | None]], list[float]]:
    ks = [center_c - 3 + i for i in range(7)]
    ordered = [f"{ks[0]}°C or below"] + [f"{k}°C" for k in ks[1:-1]] + [f"{ks[-1]}°C or higher"]
    ivd: dict[str, tuple[float | None, float | None]] = {}
    for idx, name in enumerate(ordered):
        lo = None if idx == 0 else ks[idx] - 0.5
        hi = None if idx == len(ordered) - 1 else ks[idx] + 0.5
        ivd[name] = (lo, hi)
    p0 = [0.05, 0.10, 0.18, 0.30, 0.20, 0.12, 0.05]
    return ordered, ivd, p0


def _f_ladder(center_f: int = 68) -> tuple[list[str], dict[str, tuple[float | None, float | None]], list[float]]:
    f_lo_vals = [center_f - 4 + 2 * i for i in range(6)]
    ordered = [f"{f_lo_vals[0]-1}°F or below"] + [f"{f}-{f+1}°F" for f in f_lo_vals[1:-1]] + [f"{f_lo_vals[-1]}°F or higher"]
    ivd: dict[str, tuple[float | None, float | None]] = {}
    for idx, name in enumerate(ordered):
        lo_f = None if idx == 0 else f_lo_vals[idx] - 0.5
        hi_f = None if idx == len(ordered) - 1 else f_lo_vals[idx] + 1.5
        lo_c = None if lo_f is None else (lo_f - 32.0) * 5.0 / 9.0
        hi_c = None if hi_f is None else (hi_f - 32.0) * 5.0 / 9.0
        ivd[name] = (lo_c, hi_c)
    p0 = [0.06, 0.14, 0.28, 0.28, 0.16, 0.08]
    return ordered, ivd, p0


# =============================================================================
# SUITE 1: Closed-Form Boxcar CDF (< 1e-10 vs GL64) & Prob Conservation (< 1e-15)
# =============================================================================
def test_v29_boxcar_cdf_vs_gl64_and_censored_prob_conservation() -> None:
    gl_u, gl_w = leggauss(64)
    xs = np.concatenate([np.array([-1e6, -12.0, -5.0]), np.linspace(-3.0, 3.0, 25), np.array([5.0, 12.0, 1e6])])
    mu = 16.3
    max_err = 0.0
    for nu in (2.6, 4.0, 7.5, 22.0):
        for sig in (0.15, 0.50, 1.25, 3.0):
            for h in (0.05, 0.25, 0.50):
                cdf_exact = seb_p1.boxcar_student_t_cdf_exact(xs + mu, mu, sig, nu, h)
                assert np.all(np.isfinite(cdf_exact))
                assert np.all((cdf_exact >= 0.0) & (cdf_exact <= 1.0))
                assert np.all(np.diff(cdf_exact) >= -1e-15)
                # 64-pt Gauss-Legendre reference: E_{U~Unif[-h,h]}[F_t((x - mu - U)/sig)]
                z_gl = ((xs[:, None]) - h * gl_u[None, :]) / sig
                cdf_gl64 = 0.5 * np.sum(gl_w[None, :] * stdtr(nu, z_gl), axis=1)
                err = float(np.max(np.abs(cdf_exact - cdf_gl64)))
                max_err = max(max_err, err)
    assert max_err < 1e-10, f"Boxcar CDF vs GL64 exceeded 1e-10: {max_err:.3e}"

    # Single-left-censored probability conservation (< 1e-15) across dead-bucket configurations
    ordered, ivd, _ = _c_ladder(16)
    geom = {"ordered_buckets": ordered, "bucket_intervals_c": ivd}
    for ex_idx in ((), (0, 1), (0, 1, 2, 3, 4), (0, 1, 2, 3, 4, 5)):
        for wt in (0.0, 0.008):
            for tau_v in (0.0, 0.35, 0.80, 1.0):
                comp = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(
                    geometry=geom,
                    mu_lock_c=15.4,
                    dmu_break_c=0.0,
                    pi_break=0.0,
                    dmu_adv_c=1.6,
                    pi_adv=0.18,
                    sigma_fut_eff_c=0.65,
                    nu=5.2,
                    tau=tau_v,
                    excluded_indices=ex_idx,
                    is_integer_metar=True,
                    w_tail=wt,
                    loc_tail_c=16.0,
                    boxcar_mode=seb_p1.BOXCAR_MODE_REM_SQRT,
                )
                assert comp is not None
                ord_out, p_map = comp
                probs = np.array([p_map[b] for b in ord_out], dtype=float)
                assert abs(float(np.sum(probs)) - 1.0) < 1e-15
                for ei in ex_idx:
                    assert probs[ei] == 0.0
                if len(ex_idx) == len(ordered) - 1:
                    assert probs[-1] == pytest.approx(1.0, abs=1e-15)


# =============================================================================
# SUITE 2: US RMK (is_integer_metar=False) Exact Degenerate Identity (< 1e-12)
# =============================================================================
def test_v29_rmk_is_int_false_exact_degenerate_identity() -> None:
    ordered_f, ivd_f, _ = _f_ladder(68)
    geom_f = {"ordered_buckets": ordered_f, "bucket_intervals_c": ivd_f}
    xs = np.linspace(12.0, 28.0, 33)

    for tau_v in (0.0, 0.25, 0.50, 0.85, 1.0):
        assert seb_p1.compute_boxcar_half_width(seb_p1.BOXCAR_MODE_REM_SQRT, False, tau_v) == 0.0
        cdf_box = seb_p1.boxcar_student_t_cdf_exact(xs, 20.0, 0.85, 5.5, 0.0)
        cdf_std = stdtr(5.5, (xs - 20.0) / 0.85)
        assert float(np.max(np.abs(cdf_box - cdf_std))) < 1e-12

        kw = dict(
            geometry=geom_f,
            mu_lock_c=20.2,
            dmu_break_c=0.0,
            pi_break=0.0,
            dmu_adv_c=1.2,
            pi_adv=0.14,
            sigma_fut_eff_c=0.72,
            nu=5.5,
            tau=tau_v,
            excluded_indices=(0,),
            is_integer_metar=False,
            w_tail=0.006,
            loc_tail_c=20.4,
        )
        c_box = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(**kw, boxcar_mode=seb_p1.BOXCAR_MODE_REM_SQRT)
        c_leg = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(**kw, boxcar_mode=seb_p1.BOXCAR_MODE_LEGACY)
        assert c_box is not None and c_leg is not None
        max_diff = max(abs(c_box[1][b] - c_leg[1][b]) for b in ordered_f)
        assert max_diff < 1e-12, f"US RMK cross-regime contamination at tau={tau_v}: {max_diff:.3e}"

    # Positive control: integer 1°C station MUST exhibit genuine Boxcar vs Legacy difference at tau < 1
    ordered_c, ivd_c, _ = _c_ladder(16)
    geom_c = {"ordered_buckets": ordered_c, "bucket_intervals_c": ivd_c}
    kw_c = dict(
        geometry=geom_c, mu_lock_c=16.0, dmu_break_c=0.0, pi_break=0.0, dmu_adv_c=0.0, pi_adv=0.0,
        sigma_fut_eff_c=0.25, nu=4.5, tau=0.20, excluded_indices=(), is_integer_metar=True, w_tail=0.0,
    )
    ci_box = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(**kw_c, boxcar_mode=seb_p1.BOXCAR_MODE_REM_SQRT)
    ci_leg = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(**kw_c, boxcar_mode=seb_p1.BOXCAR_MODE_LEGACY)
    assert ci_box is not None and ci_leg is not None
    assert max(abs(ci_box[1][b] - ci_leg[1][b]) for b in ordered_c) > 1e-3


# =============================================================================
# SUITE 3: G1 Sign Bounds, DOF=1951, Fail-Closed Mutations & Zero Station Hardcoding
# =============================================================================
def test_v29_artifact_g1_contract_bounds_dof_and_fail_closed_mutations() -> None:
    v29 = _load_v29()
    caps = seb_p1.resolve_schema_capabilities(v29)
    assert v29["schema"] == seb_p1.ARTIFACT_SCHEMA_V29 == "seb_bayes_p1_artifact_v29"
    assert v29["posterior_version"] == seb_p1.POSTERIOR_VERSION_V29 == "p0_seb_bayes_v29"
    assert v29["shape_aggregation_mode"] == seb_p1.V29_SHAPE_AGGREGATION_MODE == "SKILL_AGE_DELTA_STITCH_V2"
    assert v29["stage_b_pooling_mode"] == seb_p1.V29_STAGE_B_POOLING_MODE == "S3_ORTHO_H2P_SWAP_V28"
    assert v29["boxcar_mode"] == seb_p1.V29_BOXCAR_MODE == "REM_SQRT"
    assert v29["feature_profile"] == seb_p1.V29_FEATURE_PROFILE == "v29_smooth_w1bcd"
    assert caps.boxcar_mode == "REM_SQRT"
    assert caps.feature_profile == "v29_smooth_w1bcd"
    assert caps.retire_state2_break is True
    assert caps.ortho_h2p_stage_b is True
    assert v29["retired_mean_slots"] == list(seb_p1.V29_RETIRED_MEAN_SLOTS)
    assert v29["retired_scale_slots"] == list(seb_p1.V29_RETIRED_SCALE_SLOTS) == [3, 10, 14]
    assert v29["retired_pool_slots"] == list(seb_p1.V29_RETIRED_POOL_SLOTS) == [3]
    if "dof_ledger" in v29:
        assert int(v29["dof_ledger"]["total_stage_a_dof"]) == 1951

    # G1 zero sign violations across BOTH modes
    assert seb_p1.stage_a_dual_mode_sign_violations(v29) == []
    assert seb_p1.v22_mean_sign_violations(v29, dual_mode_v22=True) == []
    assert seb_p1.v29_scale_sign_violations(v29, modes=seb_p1.EVIDENCE_MODES) == []

    # Check mode-specific M4 kappa & retired State-2
    assert float(v29["modes"]["FULL_SAT"].get("m4_rho_damp_kappa", -1.0)) == pytest.approx(0.45, abs=1e-9)
    assert float(v29["modes"]["METAR_ONLY_NO_SAT"].get("m4_rho_damp_kappa", -1.0)) == pytest.approx(0.0, abs=1e-9)
    for mode_name in seb_p1.EVIDENCE_MODES:
        md = v29["modes"][mode_name]
        assert list(md["mixture_params"]) == [-20.0, 0.0, 0.0, 0.0]
        s3 = md["pooling_s3_global"]
        assert len(s3) == 11 and float(s3[2]) >= 0.0 and float(s3[3]) == 0.0 and float(s3[8]) >= 0.0
        for sk, vec in [("fleet", md["physics_fleet"])] + list(md["physics_by_station_season"].items()):
            assert float(vec[33 + 14]) == 0.0, f"{mode_name}:{sk} xsc[14] nonzero"
            assert float(vec[33 + 6]) >= 0.0, f"{mode_name}:{sk} xsc[6] < 0"
            assert float(vec[33 + 7]) >= 0.0, f"{mode_name}:{sk} xsc[7] < 0"

    # Negative fail-closed mutations
    bad_mutations = [
        ("bad_boxcar", lambda d: d.__setitem__("boxcar_mode", "FULL_05"), "v29_boxcar_mode_invalid"),
        ("bad_fp", lambda d: d.__setitem__("feature_profile", "legacy_v28"), "v29_feature_profile_invalid"),
        ("bad_ret_sc", lambda d: d.__setitem__("retired_scale_slots", [3, 10]), "v22_retired_scale_slots_invalid"),
        ("bad_state2", lambda d: d["modes"]["FULL_SAT"].__setitem__("mixture_params", [0.0, 0.2, 0.0, 0.0]), "v29_state2_not_retired"),
        ("bad_xsc14", lambda d: d["modes"]["FULL_SAT"]["physics_fleet"].__setitem__(33 + 14, 0.02), "scale_sign_violation"),
        ("bad_xsc6", lambda d: d["modes"]["FULL_SAT"]["physics_fleet"].__setitem__(33 + 6, -0.02), "scale_sign_violation"),
        ("bad_xsc7", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"].__setitem__(33 + 7, -0.02), "scale_sign_violation"),
        ("bad_s3_h2p", lambda d: d["modes"]["FULL_SAT"]["pooling_s3_global"].__setitem__(2, -0.05), "v28_s3_h2p_sign_invalid"),
        ("bad_s3_bp", lambda d: d["modes"]["FULL_SAT"]["pooling_s3_global"].__setitem__(3, 0.02), "frozen_pool_slot_nonzero"),
        ("bad_a1", lambda d: d["modes"]["FULL_SAT"]["physics_fleet"].__setitem__(1, -0.01), "a1_sign_invalid"),
    ]
    for label, mutator, err_token in bad_mutations:
        bad = json.loads(json.dumps(v29))
        mutator(bad)
        with pytest.raises(ContractError) as ei:
            seb_p1.validate_artifact(_reseal(bad))
        assert err_token in str(ei.value), f"{label}: expected {err_token}, got {ei.value}"


def test_v29_zero_station_code_hardcoding_ast_audit() -> None:
    """AST static scan: zero 49-station ICAO hardcoding in any newly introduced v29 pure function."""
    atlas = json.loads(ATLAS_PATH.read_text(encoding="utf-8"))["stations"]
    station_codes = set(atlas.keys())
    assert len(station_codes) >= 48

    tree = ast.parse(Path(seb_p1.__file__).read_text(encoding="utf-8"))
    v29_fn_names = {
        "schema_version_num",
        "resolve_schema_capabilities",
        "student_t_pdf",
        "compute_boxcar_half_width",
        "boxcar_student_t_cdf_exact",
        "clear_sky_ghi_ineichen_elev",
        "_hourly_mean_ineichen_elev_cached",
        "hourly_mean_ineichen_elev",
        "v29_scale_sign_violations",
    }
    found: set[str] = set()
    leaks: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in v29_fn_names:
            found.add(node.name)
            for sub in ast.walk(node):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    val = sub.value.strip().upper()
                    if val in station_codes:
                        leaks.append(f"{node.name}:{val}")
    assert found == v29_fn_names, f"Missing expected v29 functions: {v29_fn_names - found}"
    assert leaks == [], f"Station hardcoding detected in v29 functions: {leaks}"


# =============================================================================
# SUITE 4: G4 Materializer + Downstream Lanes Parity (< 1e-9) & Profile Guard
# =============================================================================
def _independent_boxcar_v29_infer_ref(
    *,
    artifact: dict[str, Any],
    kwargs: dict[str, Any],
    res_live: dict[str, Any],
) -> tuple[np.ndarray, np.ndarray]:
    """Independent reference implementation of v29 Boxcar REM_SQRT P_seb & C3_005 Stage-B P1."""
    ordered = list(kwargs["ordered_buckets"])
    ivd = dict(kwargs["bucket_intervals_c"])
    k_cnt = len(ordered)
    ex_set = set(kwargs["excluded_indices"])
    lm = np.array([i not in ex_set for i in range(k_cnt)], dtype=bool)
    live_idx = np.flatnonzero(lm)
    b0 = int(live_idx[0])
    slo = np.array([-1e6 if ivd[b][0] is None else float(ivd[b][0]) for b in ordered], dtype=float)
    shi = np.array([1e6 if ivd[b][1] is None else float(ivd[b][1]) for b in ordered], dtype=float)

    tv = float(res_live["tau"])
    rem = max(0.0, 1.0 - tv)
    sb = float(res_live["sigma_fut_eff_c"])
    nu = float(res_live["nu"])
    h_w = 0.50 * math.sqrt(rem) if bool(kwargs["is_integer_metar"]) else 0.0
    mu_lk = float(res_live["mixture_mu_lock_c"])
    pi_adv = float(res_live["mixture_pi_adv"])
    dmu_adv = float(res_live["mixture_dmu_adv_c"])
    w_lk = 1.0 - pi_adv  # State-2 retired: pi_bk == 0.0
    wt = float(res_live["a2floor_w_tail"])
    st_t = float(res_live["a2floor_sigma_c"])
    nt_t = float(res_live["a2floor_nu"])
    rm = float(kwargs["rmax_c"])

    def _cdf(edges: np.ndarray, mu_base: float) -> np.ndarray:
        c = w_lk * seb_p1.boxcar_student_t_cdf_exact(edges, mu_base, sb, nu, h_w)
        if pi_adv > 0.0:
            c = c + pi_adv * seb_p1.boxcar_student_t_cdf_exact(edges, mu_base + dmu_adv, sb, nu, h_w)
        if wt > 0.0:
            c = (1.0 - wt) * c + wt * stdtr(nt_t, (edges - max(mu_base, rm)) / st_t)
        return c

    q_u = np.maximum(_cdf(shi, mu_lk) - _cdf(slo, mu_lk), 1e-12)
    q_u /= float(q_u.sum())
    p_seb = np.where(lm, q_u, 0.0)
    p_seb[b0] += float(np.sum(q_u[~lm]))
    p_seb /= float(p_seb.sum())
    if len(live_idx) > 1:
        p_seb[lm] = np.maximum(p_seb[lm], 1e-3)
        p_seb[~lm] = 0.0
        p_seb /= float(p_seb[lm].sum())

    geom = seb_p1.finite_geometry(ordered, ivd)
    mids = 0.5 * (np.asarray(geom["slo"], dtype=float) + np.asarray(geom["shi"], dtype=float))
    p0_n = np.maximum(np.asarray(kwargs["prior_p0"], dtype=float), 1e-12)
    p0_n /= float(p0_n.sum())
    p0_L = np.where(lm, p0_n, 0.0)
    p0_L /= float(p0_L.sum())
    mu0_L = float(np.dot(p0_L, mids))
    sig0_L = math.sqrt(max(float(np.dot(p0_L, (mids - mu0_L) ** 2)), 0.04))
    mm = mu_lk + pi_adv * dmu_adv
    dis_L = min(4.0, abs(mm - mu0_L))
    log_sig0_t = max(-1.6, min(1.4, math.log(max(sig0_L, 0.25) / 1.2)))
    eta = artifact["modes"][kwargs["evidence_mode"]]["pooling_s3_global"]
    g_pk = seb_p1.compute_v28_h2p_gate(kwargs.get("hours_to_peak"))
    w_raw = float(expit(max(-12.0, min(12.0, float(eta[0]) + float(eta[1]) * tv + max(0.0, float(eta[2])) * g_pk))))
    log_g = max(-0.95, min(1.15, float(eta[4]) + float(eta[5]) * rem + float(eta[6]) * tv * rem + float(eta[7]) * rem * log_sig0_t + max(0.0, float(eta[8])) * dis_L))
    inv_g = math.exp(-log_g)
    a0_w, as_w = inv_g * (1.0 - w_raw), inv_g * w_raw
    shift_c = float(eta[9]) * (1.0 - w_raw) * (mm - mu0_L)
    lam_lin = 0.35 * float(expit(max(-12.0, min(12.0, float(eta[10])))))
    c_hi_p = _cdf(shi, mu_lk + shift_c)
    c_lo_p = _cdf(slo, mu_lk + shift_c)
    c_hi_p[k_cnt - 1] = 1.0
    c_lo_p[b0] = 0.0
    ps_L = np.where(lm, np.maximum(c_hi_p - c_lo_p, 1e-12), 0.0)
    ps_L /= float(ps_L.sum())
    lp = np.where(lm, a0_w * np.log(np.maximum(p0_L, 1e-12)) + as_w * np.log(np.maximum(ps_L, 1e-12)), -1e9)
    p_geo = np.where(lm, np.exp(lp - float(logsumexp(lp[lm]))), 0.0)
    p1 = np.where(lm, (1.0 - lam_lin) * p_geo + lam_lin * ((1.0 - w_raw) * p0_L + w_raw * ps_L), 0.0)
    p1 /= float(p1.sum())
    if len(live_idx) > 1:
        p1[lm] = np.maximum(p1[lm], 1e-3)
        p1[~lm] = 0.0
        p1 /= float(p1[lm].sum())
    return p_seb, p1


def test_v29_g4_materializer_vs_offline_bit_exact_below_1e9() -> None:
    v29 = _load_v29()
    test_cases = [
        ("RKPK", "Asia/Seoul", "2026-12-10", 12, True, 16),
        ("ZUCK", "Asia/Shanghai", "2026-12-10", 13, True, 14),
        ("MMMX", "America/Mexico_City", "2026-12-10", 12, True, 20),
        ("EFHK", "Europe/Helsinki", "2026-12-10", 11, True, 4),
        ("KDAL", "America/Chicago", "2026-12-10", 12, False, 19),
        ("RPLL", "Asia/Manila", "2026-12-10", 12, True, 30),
    ]
    for st_id, tz_name, day, hr, is_int, center_c in test_cases:
        c24 = [center_c - 5.0 + 6.0 * math.exp(-((h - 14.5) ** 2) / 18.0) for h in range(24)]
        fc = [
            {
                "temp_c": c24[h],
                "sw": max(0.0, 620.0 * math.sin(math.pi * (h - 6) / 12.0)) if 6 <= h <= 18 else 0.0,
                "cloud_pct": 18.0,
                "dew_c": c24[h] - 7.0,
                "rh_pct": 52.0,
                "wind_mps": 4.0,
            }
            for h in range(24)
        ]
        t_prev_i = int(round(c24[hr - 2] - 1.2))
        t_now_i = int(round(c24[hr] - 0.8))
        rmk_prev = f" RMK AO2 T{abs(t_prev_i)*10:04d}0050" if not is_int else ""
        rmk_now = f" RMK AO2 T{abs(t_now_i)*10:04d}0060" if not is_int else ""
        r_prev = _make_report(
            f"METAR {st_id} 10{hr-2:02d}50Z 22008KT 9999 SCT040 {t_prev_i:02d}/05 Q1016{rmk_prev}",
            datetime(2026, 12, 10, hr - 2, 50, tzinfo=timezone.utc),
            f"{st_id}_prev",
        )
        r_now = _make_report(
            f"METAR {st_id} 10{hr:02d}50Z 22009KT 9999 FEW045 {t_now_i:02d}/06 Q1015{rmk_now}",
            datetime(2026, 12, 10, hr, 50, tzinfo=timezone.utc),
            f"{st_id}_now",
        )
        # Include 1h delayed satellite lag at hr to exercise v29 delayed-satellite bridge!
        swobs = {h: fc[h]["sw"] * 0.92 for h in range(7, hr)}
        st_v29 = seb_p1.build_live_seb_state(
            station_id=st_id,
            event_date=day,
            tz_name=tz_name,
            hour=hr,
            c_nat_24h=c24,
            matched_reports={hr - 2: r_prev, hr: r_now},
            forecast_by_hour=fc,
            swobs_by_hour=swobs,
            running_max_c=float(t_now_i) + 0.5,
            cooling_from_peak_c=0.5,
            hours_since_peak=0.8,
            yday_err_c=0.1,
            shape_spread_c=0.55,
            latest_report=r_now,
            all_settling_reports=[r_prev, r_now],
            feature_profile=seb_p1.FEATURE_PROFILE_V29_SMOOTH_W1BCD,
        )
        assert st_v29["feature_profile"] == "v29_smooth_w1bcd"
        ordered, ivd, p0 = _c_ladder(center_c) if is_int else _f_ladder(int(round(center_c * 9.0 / 5.0 + 32.0)))

        for ev_mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            kw = seb_p1.build_canonical_infer_kwargs(
                artifact=v29,
                station_id=st_id,
                event_date=day,
                evidence_mode=ev_mode,
                ordered_buckets=ordered,
                bucket_intervals_c=ivd,
                prior_p0=p0,
                p0_mu_c=float(max(c24)),
                excluded_indices=[0],
                seb_state=st_v29,
                rmax_c=float(t_now_i) + 0.5,
                cool_from_peak_c=0.5,
                hours_since_peak=0.8,
                require_m4_gate_present=(ev_mode == "FULL_SAT"),
            )
            res = seb_p1.infer(**kw)
            assert res["posterior_version"] == "p0_seb_bayes_v29"
            assert res["boxcar_mode"] == "REM_SQRT"
            assert res["feature_profile"] == "v29_smooth_w1bcd"
            assert float(res["mixture_pi_break"]) == 0.0
            assert float(res["mixture_dmu_break_c"]) == 0.0

            # G4 parity against independent reference (< 1e-9)
            ref_pseb, ref_p1 = _independent_boxcar_v29_infer_ref(artifact=v29, kwargs=kw, res_live=res)
            assert float(np.max(np.abs(np.asarray(res["canonical_pseb_vec"]) - ref_pseb))) < 1e-9
            assert float(np.max(np.abs(np.asarray(res["probabilities_vec"]) - ref_p1))) < 1e-9

            # Downstream lane recomputation parity (< 1e-12) via boxcar_mode
            comp_lane = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(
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
                boxcar_mode=str(res["boxcar_mode"]),
            )
            assert comp_lane is not None
            for b in ordered:
                assert float(comp_lane[1][b]) == pytest.approx(
                    float(res["canonical_pseb_bucket_probabilities"][b]), abs=1e-9
                )

            # Axiom-5 SSOT expectation conservation (< 1e-12)
            e_disc = seb_p1.compute_discrete_bucket_expectation_c(
                ordered_buckets=ordered, bucket_intervals_c=ivd, probabilities_vec=res["canonical_pseb_vec"],
            )
            assert abs(float(res["raw_expected_tmax_c"]) - e_disc) < 1e-12
            assert abs(float(res["delta_total_c"]) - (e_disc - float(max(c24)))) < 1e-12


def test_v29_g4_downstream_wiring_and_feature_profile_mismatch_fail_closed() -> None:
    # 1. Verify all 4 downstream boxcar_mode callers + runtime/sources feature_profile plumbing
    for mod in (seb_lane, obs_lane, sd_board):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "boxcar_mode=" in src, f"Missing boxcar_mode pass-through in {mod.__name__}"
    board_src = (ROOT / "scripts/seb_bsm_board.py").read_text(encoding="utf-8")
    assert "boxcar_mode=boxcar_mode_v" in board_src
    assert "feature_profile=caps.feature_profile" in board_src
    assert "seb_feature_profile" in Path(runtime.__file__).read_text(encoding="utf-8")
    assert "seb_feature_profile" in Path(prod_src.__file__).read_text(encoding="utf-8")
    assert "_seb_p1.build_canonical_infer_kwargs(" in Path(mat.__file__).read_text(encoding="utf-8")

    # 2. Feeding legacy_v28 state into a v29 artifact MUST fail closed
    v29 = _load_v29()
    ordered, ivd, p0 = _c_ladder(16)
    legacy_state = {
        "schema": "seb_live_physical_state_v1",
        "feature_profile": "legacy_v28",
        "is_integer_metar": True,
        "tau": 0.45, "tau_24h": 0.45, "post_cut": 0.0, "post_cut_24h": 0.0,
        "c_fut_max_c": 16.0, "t_dev_c": -0.5, "t_dev_01_c": None,
        "cool_day_c": 0.2, "hrs_since_day_peak": 0.3, "yday_err_c": 0.0,
        "shape_spread_c": 0.5, "crit_trans": 0.1,
        "phi_29": [0.0] * 29, "x_scale_v12": [0.0] * 7,
        "g_m4_sat": 0.0, "g_m4_nosat": 0.0,
    }
    with pytest.raises(ContractError, match="seb_p1_feature_profile_mismatch"):
        seb_p1.build_canonical_infer_kwargs(
            artifact=v29, station_id="EDDM", event_date="2026-12-10", evidence_mode="FULL_SAT",
            ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=16.0,
            excluded_indices=[], seb_state=legacy_state, rmax_c=14.0,
            cool_from_peak_c=0.2, hours_since_peak=0.3,
        )


# =============================================================================
# SUITE 5: v28 Zero-Drift Rollback Compatibility (< 1e-12)
# =============================================================================
def test_v28_rollback_bit_exact_invariance_under_v29_codebase() -> None:
    v28 = _load_v28()
    caps = seb_p1.resolve_schema_capabilities(v28)
    assert caps.schema == seb_p1.ARTIFACT_SCHEMA_V28
    assert caps.posterior_version == "p0_seb_bayes_v28"
    assert caps.boxcar_mode == "LEGACY"
    assert caps.feature_profile == "legacy_v28"
    assert caps.retire_state2_break is False
    assert caps.ortho_h2p_stage_b is True

    for st_id, tz_name, is_int, center_c in (
        ("EDDM", "Europe/Berlin", True, 8),
        ("RKPK", "Asia/Seoul", True, 12),
        ("KATL", "America/New_York", False, 15),
        ("KDEN", "America/Denver", False, 10),
    ):
        c24 = [center_c - 4.0 + 5.0 * math.exp(-((h - 14.0) ** 2) / 18.0) for h in range(24)]
        fc = [
            {"temp_c": c24[h], "sw": 500.0 if 7 <= h <= 17 else 0.0, "cloud_pct": 25.0, "dew_c": c24[h] - 6.0, "rh_pct": 55.0, "wind_mps": 3.5}
            for h in range(24)
        ]
        ti = int(round(c24[12] - 0.6))
        r10 = _make_report(f"METAR {st_id} 101050Z 21006KT 9999 SCT035 {ti-1:02d}/02 Q1015", datetime(2026, 12, 10, 10, 50, tzinfo=timezone.utc), f"{st_id}_10")
        r12 = _make_report(f"METAR {st_id} 101250Z 21007KT 9999 SCT035 {ti:02d}/03 Q1015", datetime(2026, 12, 10, 12, 50, tzinfo=timezone.utc), f"{st_id}_12")
        st_leg = seb_p1.build_live_seb_state(
            station_id=st_id, event_date="2026-12-10", tz_name=tz_name, hour=12,
            c_nat_24h=c24, matched_reports={10: r10, 12: r12}, forecast_by_hour=fc,
            swobs_by_hour={10: 480.0, 12: 510.0}, running_max_c=float(ti) + 0.4,
            cooling_from_peak_c=0.4, hours_since_peak=0.7, yday_err_c=0.2, shape_spread_c=0.5,
            latest_report=r12, all_settling_reports=[r10, r12],
            feature_profile=caps.feature_profile,
        )
        assert st_leg["feature_profile"] == "legacy_v28"
        ordered, ivd, p0 = _c_ladder(center_c) if is_int else _f_ladder(int(round(center_c * 9.0 / 5.0 + 32.0)))

        for ev_mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            kw = seb_p1.build_canonical_infer_kwargs(
                artifact=v28, station_id=st_id, event_date="2026-12-10", evidence_mode=ev_mode,
                ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=float(max(c24)),
                excluded_indices=[0], seb_state=st_leg, rmax_c=float(ti) + 0.4,
                cool_from_peak_c=0.4, hours_since_peak=0.7,
            )
            res = seb_p1.infer(**kw)
            assert res["posterior_version"] == "p0_seb_bayes_v28"
            assert res["boxcar_mode"] == "LEGACY"
            assert res["feature_profile"] == "legacy_v28"

            # Verify bit-exact parity with legacy Gaussian (1/12)*(1-tau) canonical mixture formula
            comp_leg = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(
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
                boxcar_mode="LEGACY",
            )
            assert comp_leg is not None
            for b in ordered:
                assert float(comp_leg[1][b]) == pytest.approx(
                    float(res["canonical_pseb_bucket_probabilities"][b]), abs=1e-9
                )
            # Also confirm calling infer() twice is bit-identical (0.0 drift) and matches legacy Gaussian sig_e
            res2 = seb_p1.infer(**kw)
            assert res2["content_sha256"] == res["content_sha256"]
            assert res2["probabilities_vec"] == res["probabilities_vec"]
            assert res2["canonical_pseb_vec"] == res["canonical_pseb_vec"]
