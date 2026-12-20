#!/usr/bin/env python3
"""Production hard-gate test suite for v32 Form-3 decoupled serial PCHIP architecture & Execution v2 brakes.

Verifies all mandatory Commit-A production guardrails directly against repository code and sealed artifacts:
  1. AST pure-NumPy isolation of `bayes_basket_target/stage_b_serial_pchip.py` (zero scipy/CDF/Boxcar/Student-t).
  2. Sealed `config/artifacts/p0_seb_bayes_v32.json` fail-closed validation (content_sha256, d3_temp_params, sign bounds).
  3. Backward compatibility of `config/artifacts/p0_seb_bayes_v31.json` & active live pointers untouched (Commit A inactive).
  4. Hard probability invariants on `p0_seb_bayes_v32.json`: max_dead_prob == 0.0, max|sum-1| < 1e-12, Axiom-5 SSOT < 1e-12.
  5. Full 49-station x 2-season x 2-mode (196 configs) monotonicity stress test: 0/196 inversions on P_seb_cal & P1.
  6. Asynchronous intra-day P0 refresh (p0_L != p0_L_ref) zero-innovation identity & invariant checks.
  7. Dual-route `enable_d3=False` (04A) & `enable_d3=True` (04B_PLUS) invariant and SSOT verification.
  8. Execution v2 `strategy_lanes_v2.json` & `seb_edge_stop_lane.py` Brake_LCB_VAR06 guards + legacy_disagree_k parity.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
PCHIP_PATH = ROOT / "bayes_basket_target" / "stage_b_serial_pchip.py"
V31_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v31.json"
V32_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v32.json"
LANES_V1_PATH = ROOT / "config" / "trading" / "strategy_lanes_v1.json"
LANES_V2_PATH = ROOT / "config" / "trading" / "strategy_lanes_v2.json"

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_edge_stop_lane as seb_es
from bayes_basket_target import stage_b_serial_pchip as sb_pchip
from bayes_basket_target import strategy_lanes as sl_mod
from bayes_basket_target.contracts import ContractError


def _c_ladder(center_c: int = 16) -> tuple[list[str], dict[str, tuple[float | None, float | None]], list[float]]:
    ks = [center_c - 4 + i for i in range(9)]
    ordered = [f"{ks[0]}°C or below"] + [f"{k}°C" for k in ks[1:-1]] + [f"{ks[-1]}°C or higher"]
    ivd: dict[str, tuple[float | None, float | None]] = {}
    for i, name in enumerate(ordered):
        lo = None if i == 0 else ks[i] - 0.5
        hi = None if i == len(ordered) - 1 else ks[i] + 0.5
        ivd[name] = (lo, hi)
    p0 = [0.02, 0.05, 0.11, 0.20, 0.24, 0.20, 0.11, 0.05, 0.02]
    return ordered, ivd, p0


def _f_ladder(center_f: int = 64) -> tuple[list[str], dict[str, tuple[float | None, float | None]], list[float]]:
    fl = [center_f - 6 + 2 * i for i in range(7)]
    ordered = [f"{fl[0]-1}°F or below"] + [f"{f}-{f+1}°F" for f in fl[1:-1]] + [f"{fl[-1]}°F or higher"]
    ivd: dict[str, tuple[float | None, float | None]] = {}
    for i, name in enumerate(ordered):
        lo_f = None if i == 0 else fl[i] - 0.5
        hi_f = None if i == len(ordered) - 1 else fl[i] + 1.5
        ivd[name] = (
            None if lo_f is None else (lo_f - 32.0) * 5.0 / 9.0,
            None if hi_f is None else (hi_f - 32.0) * 5.0 / 9.0,
        )
    p0 = [0.04, 0.10, 0.20, 0.32, 0.20, 0.10, 0.04]
    return ordered, ivd, p0


def _base_state(*, low_obs: float = 0.2, t_dev_c: float = 0.0, tau: float = 0.45, is_int: bool = True) -> dict[str, Any]:
    phi = [0.0] * 29
    phi[16] = float(low_obs) * (1.0 - tau)
    phi[17] = 0.0
    x_scale = [0.0] * 7
    x_scale[0] = 0.0
    return {
        "feature_profile": "v31_gfs_lowcloud_s1b_k1",
        "tau": float(tau),
        "tau_24h": float(tau),
        "t_obs_c": 14.0 + float(t_dev_c),
        "t_dev_c": float(t_dev_c),
        "t_dev_01_c": float(t_dev_c),
        "cool_day_c": 0.0,
        "hrs_since_day_peak": 0.0,
        "is_integer_metar": bool(is_int),
        "solar_elev_deg": 42.0,
        "g_m4_sat": 0.0,
        "g_m4_nosat": 0.0,
        "c_fut_max_c": 16.0,
        "phi_29": phi,
        "x_scale_v12": x_scale,
        "yday_err_c": 0.0,
        "hours_to_peak": 3.0,
        "peak_hour_local": 15.0,
        "peak_hour_day_local": 15,
        "peak_regime": "NORMAL_SOLAR",
        "post_pk_adv": 0.0,
        "gfs_upper_air_state": "L0_NATIVE_OK",
        "gfs_g_deep": 0.65,
    }


def _infer_kwargs(
    *,
    artifact: dict[str, Any],
    st: str,
    event_date: str,
    evidence_mode: str,
    state: dict[str, Any],
    ordered: list[str],
    ivd: dict[str, tuple[float | None, float | None]],
    p0: list[float],
    p0_mu_c: float,
    ex_idx: list[int],
    rmax_c: float,
) -> dict[str, Any]:
    return {
        "station_id": st,
        "event_date": event_date,
        "evidence_mode": evidence_mode,
        "artifact": artifact,
        "ordered_buckets": ordered,
        "bucket_intervals_c": ivd,
        "prior_p0": p0,
        "p0_mu_c": p0_mu_c,
        "excluded_indices": ex_idx,
        "rmax_c": rmax_c,
        "tau": float(state["tau"]),
        "post_cut": 0.0,
        "c_fut_max_c": float(state["c_fut_max_c"]),
        "phi_mean": list(state["phi_29"]),
        "x_scale_ua": list(state["x_scale_v12"]),
        "t_dev_c": float(state["t_dev_c"]),
        "t_dev_01_c": float(state["t_dev_01_c"]),
        "cool_from_peak_c": float(state["cool_day_c"]),
        "hours_since_peak": float(state["hrs_since_day_peak"]),
        "shape_spread_c": 0.8,
        "crit_trans": 0.0,
        "is_integer_metar": bool(state["is_integer_metar"]),
        "m4_convergence_gate": float(state["g_m4_sat"]),
        "yday_err_c": float(state["yday_err_c"]),
        "hours_to_peak": float(state["hours_to_peak"]),
        "peak_hour_local": float(state["peak_hour_local"]),
        "peak_hour_day_local": int(state["peak_hour_day_local"]),
        "peak_regime": str(state["peak_regime"]),
        "post_pk_adv": float(state["post_pk_adv"]),
        "local_hour": 12.0,
        "solar_elev_deg": float(state["solar_elev_deg"]),
        "gfs_upper_air_state": str(state["gfs_upper_air_state"]),
        "gfs_g_deep": float(state["gfs_g_deep"]),
    }


def test_1_stage_b_serial_pchip_ast_pure_numpy_isolation() -> None:
    """AST guard: stage_b_serial_pchip.py imports ONLY __future__, typing, numpy (zero CDF/Boxcar/Student-t)."""
    src = PCHIP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_modules.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported_modules.add(node.module.split(".")[0])
    assert imported_modules <= {"__future__", "typing", "numpy"}, f"Forbidden imports: {imported_modules}"

    forbidden_tokens = ("scipy", "stdtr", "boxcar", "mix_cdf", "seb_bayes", "student")
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and any(t in node.id.lower() for t in forbidden_tokens):
            hits.append(node.id)
        elif isinstance(node, ast.Attribute) and any(t in node.attr.lower() for t in forbidden_tokens):
            hits.append(node.attr)
    assert hits == [], f"Forbidden parametric CDF tokens in AST: {hits}"


def test_2_sealed_v32_artifact_validation_and_fail_closed() -> None:
    """Sealed config/artifacts/p0_seb_bayes_v32.json passes strict validation and fails closed on tampering."""
    raw = json.loads(V32_PATH.read_text(encoding="utf-8"))
    art = seb_p1.validate_artifact(raw, strict_dual_mode_stage_a=True)
    assert art["schema"] == "seb_bayes_p1_artifact_v32"
    assert art["posterior_version"] == "p0_seb_bayes_v32"
    assert art["stage_b_pooling_mode"] == "S3_SERIAL_PCHIP_D3_V32"
    assert art["feature_profile"] == "v31_gfs_lowcloud_s1b_k1"
    for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        d3 = art["modes"][mode]["d3_temp_params"]
        assert len(d3["params"]) == 3
        assert abs(float(d3["c_nar"]) - 0.85) < 1e-12

    bad_d3 = copy.deepcopy(raw)
    del bad_d3["modes"]["FULL_SAT"]["d3_temp_params"]
    bad_d3 = seb_p1._seal({k: v for k, v in bad_d3.items() if k != "content_sha256"})
    with pytest.raises(ContractError, match="v32_d3_params_invalid"):
        seb_p1.validate_artifact(bad_d3, strict_dual_mode_stage_a=True)

    bad_cnar = copy.deepcopy(raw)
    bad_cnar["modes"]["FULL_SAT"]["d3_temp_params"]["c_nar"] = -0.1
    bad_cnar = seb_p1._seal({k: v for k, v in bad_cnar.items() if k != "content_sha256"})
    with pytest.raises(ContractError, match="v32_cnar_range"):
        seb_p1.validate_artifact(bad_cnar, strict_dual_mode_stage_a=True)


def test_3_v31_backward_compatibility_and_invariants() -> None:
    """Production seb_bayes_p1 cleanly loads & infers p0_seb_bayes_v31.json across C/F ladders & dual modes."""
    v31 = seb_p1.validate_artifact(json.loads(V31_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)
    assert v31["schema"] == "seb_bayes_p1_artifact_v31"
    assert v31["posterior_version"] == "p0_seb_bayes_v31"

    cases = [
        ("CYYZ", "2026-10-15", "FULL_SAT", *_c_ladder(16), 16.0, [0, 1], 13.6, True),
        ("CYYZ", "2026-10-15", "METAR_ONLY_NO_SAT", *_c_ladder(16), 16.0, [0, 1], 13.6, True),
        ("KLGA", "2026-12-05", "FULL_SAT", *_f_ladder(64), 17.8, [0], 15.0, False),
        ("MMMX", "2026-12-10", "METAR_ONLY_NO_SAT", *_c_ladder(21), 21.0, [0, 1, 2], 19.6, True),
    ]
    for st, day, em, ordered, ivd, p0, p0_mu, ex_idx, rmax, is_int in cases:
        state = _base_state(low_obs=0.35, t_dev_c=0.8, tau=0.52, is_int=is_int)
        res = seb_p1.infer(
            **_infer_kwargs(
                artifact=v31, st=st, event_date=day, evidence_mode=em,
                state=state, ordered=ordered, ivd=ivd, p0=p0, p0_mu_c=p0_mu, ex_idx=ex_idx, rmax_c=rmax,
            )
        )
        p1 = np.asarray(res["probabilities_vec"], dtype=float)
        ps = np.asarray(res["canonical_pseb_vec"], dtype=float)
        lm = np.array([i not in set(ex_idx) for i in range(len(ordered))], dtype=bool)
        assert sb_pchip.verify_probability_invariants(p1[None, :], lm[None, :])["max_dead_prob"] == 0.0
        assert sb_pchip.verify_probability_invariants(ps[None, :], lm[None, :])["max_dead_prob"] == 0.0
        assert abs(float(p1.sum()) - 1.0) < 1e-12
        assert abs(float(ps.sum()) - 1.0) < 1e-12


def test_4_v32_invariants_and_axiom5_ssot() -> None:
    """v32 enforces dead_prob == 0.0, |sum(P)-1| < 1e-12, and Axiom-5 SSOT < 1e-12 on C & F ladders."""
    v32 = seb_p1.validate_artifact(json.loads(V32_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)
    cases = [
        ("CYYZ", "2026-10-15", "FULL_SAT", *_c_ladder(16), 16.0, [0, 1, 2], 14.6, True),
        ("CYYZ", "2026-10-15", "METAR_ONLY_NO_SAT", *_c_ladder(16), 16.0, [0, 1], 13.6, True),
        ("KLGA", "2026-12-05", "FULL_SAT", *_f_ladder(64), 17.8, [0, 1], 16.1, False),
        ("MMMX", "2026-12-10", "FULL_SAT", *_c_ladder(21), 21.0, [0, 1, 2], 19.6, True),
        ("ZUCK", "2026-12-12", "METAR_ONLY_NO_SAT", *_c_ladder(10), 10.0, [0, 1], 8.6, True),
    ]
    for st, day, em, ordered, ivd, p0, p0_mu, ex_idx, rmax, is_int in cases:
        state = _base_state(low_obs=0.4, t_dev_c=-0.6, tau=0.60, is_int=is_int)
        res = seb_p1.infer(
            **_infer_kwargs(
                artifact=v32, st=st, event_date=day, evidence_mode=em,
                state=state, ordered=ordered, ivd=ivd, p0=p0, p0_mu_c=p0_mu, ex_idx=ex_idx, rmax_c=rmax,
            )
        )
        p1 = np.asarray(res["probabilities_vec"], dtype=float)
        ps = np.asarray(res["canonical_pseb_vec"], dtype=float)
        lm = np.array([i not in set(ex_idx) for i in range(len(ordered))], dtype=bool)
        inv_p1 = sb_pchip.verify_probability_invariants(p1[None, :], lm[None, :])
        inv_ps = sb_pchip.verify_probability_invariants(ps[None, :], lm[None, :])
        assert inv_p1["max_dead_prob"] == 0.0
        assert inv_ps["max_dead_prob"] == 0.0
        assert inv_p1["max_sum_err"] < 1e-12
        assert inv_ps["max_sum_err"] < 1e-12

        e_disc = seb_p1.compute_discrete_bucket_expectation_c(
            ordered_buckets=ordered, bucket_intervals_c=ivd, probabilities_vec=ps,
        )
        assert abs(float(res["implied_tmax_c"]) - float(e_disc)) < 1e-12
        assert abs(float(res["delta_total_c"]) - (float(e_disc) - p0_mu)) < 1e-12


def test_5_v32_full_196_config_monotonicity_zero_inversions() -> None:
    """49 stations x 2 seasons x 2 modes = 196 configs: 0/196 inversions on both P_seb_cal & P1."""
    v32 = seb_p1.validate_artifact(json.loads(V32_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)
    ordered, ivd, p0 = _c_ladder(16)
    p0_mu = 16.0
    ex_idx = [0, 1]
    rmax = 13.6

    n_configs = 0
    inv_low_ps = inv_low_p1 = 0
    inv_tdev_ps = inv_tdev_p1 = 0

    for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        phys_keys = sorted(v32["modes"][mode]["physics_by_station_season"].keys())
        assert len(phys_keys) == 98, f"Expected 98 station-seasons, got {len(phys_keys)}"
        for sk in phys_keys:
            st, season = sk.split(":")
            day = "2026-07-15" if season == "warm" else "2026-12-15"
            n_configs += 1

            e_ps_lo, e_p1_lo = [], []
            for lo_v in (0.0, 0.5, 1.0):
                state = _base_state(low_obs=lo_v, t_dev_c=0.0, tau=0.40, is_int=True)
                res = seb_p1.infer(
                    **_infer_kwargs(
                        artifact=v32, st=st, event_date=day, evidence_mode=mode,
                        state=state, ordered=ordered, ivd=ivd, p0=p0, p0_mu_c=p0_mu, ex_idx=ex_idx, rmax_c=rmax,
                    )
                )
                e_ps_lo.append(float(res["implied_tmax_c"]))
                e_p1_lo.append(
                    float(
                        seb_p1.compute_discrete_bucket_expectation_c(
                            ordered_buckets=ordered, bucket_intervals_c=ivd, probabilities_vec=res["probabilities_vec"],
                        )
                    )
                )
            if e_ps_lo[-1] > e_ps_lo[0] + 1e-6:
                inv_low_ps += 1
            if e_p1_lo[-1] > e_p1_lo[0] + 1e-6:
                inv_low_p1 += 1

            e_ps_td, e_p1_td = [], []
            for td_v in (-4.0, 0.0, 4.0):
                state = _base_state(low_obs=0.2, t_dev_c=td_v, tau=0.45, is_int=True)
                res = seb_p1.infer(
                    **_infer_kwargs(
                        artifact=v32, st=st, event_date=day, evidence_mode=mode,
                        state=state, ordered=ordered, ivd=ivd, p0=p0, p0_mu_c=p0_mu, ex_idx=ex_idx, rmax_c=rmax,
                    )
                )
                e_ps_td.append(float(res["implied_tmax_c"]))
                e_p1_td.append(
                    float(
                        seb_p1.compute_discrete_bucket_expectation_c(
                            ordered_buckets=ordered, bucket_intervals_c=ivd, probabilities_vec=res["probabilities_vec"],
                        )
                    )
                )
            if e_ps_td[-1] < e_ps_td[0] - 1e-6:
                inv_tdev_ps += 1
            if e_p1_td[-1] < e_p1_td[0] - 1e-6:
                inv_tdev_p1 += 1

    assert n_configs == 196
    assert inv_low_ps == 0, f"low_obs P_seb_cal inversions: {inv_low_ps}/196"
    assert inv_low_p1 == 0, f"low_obs P1 inversions: {inv_low_p1}/196"
    assert inv_tdev_ps == 0, f"t_dev P_seb_cal inversions: {inv_tdev_ps}/196"
    assert inv_tdev_p1 == 0, f"t_dev P1 inversions: {inv_tdev_p1}/196"


def test_6_async_p0_refresh_zero_innovation_identity() -> None:
    """Under zero innovation (ps_L == p0_L_ref), outer-temp serial update yields 0.0 stale-prior leakage."""
    v32 = json.loads(V32_PATH.read_text(encoding="utf-8"))
    s3 = v32["modes"]["FULL_SAT"]["pooling_s3_global"]

    k_cnt = 9
    shi_raw = np.array([12.5, 13.5, 14.5, 15.5, 16.5, 17.5, 18.5, 19.5, 1e6], dtype=float)
    slo_raw = np.array([-1e6, 12.5, 13.5, 14.5, 15.5, 16.5, 17.5, 18.5, 19.5], dtype=float)
    mid = np.array([12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 19.0, 20.0], dtype=float)
    x0, dx, w_bin, x_fine = sb_pchip.build_fine_grid_1d(shi_raw, slo_raw, k_cnt)

    F_ref = np.maximum.accumulate(np.clip(0.5 * (1.0 + np.tanh((x_fine - 16.0) / 1.5)), 0.0, 1.0))
    lm = np.array([False, True, True, True, True, True, True, True, True], dtype=bool)
    p0_ref = sb_pchip.extract_market_pseb_from_cdf(
        np.array([x0]), np.array([dx]), F_ref[None, :], shi_raw[None, :],
        np.array([k_cnt]), lm[None, :], np.array([1]), np.array([8]), floor=0.0,
    )[0]
    mu0_ref = float(np.dot(p0_ref, mid))
    sig0_ref = float(math.sqrt(max(float(np.dot(p0_ref, (mid - mu0_ref) ** 2)), 0.04)))

    F_new = np.maximum.accumulate(np.clip(0.5 * (1.0 + np.tanh((x_fine - 17.5) / 1.5)), 0.0, 1.0))
    p0_new = sb_pchip.extract_market_pseb_from_cdf(
        np.array([x0]), np.array([dx]), F_new[None, :], shi_raw[None, :],
        np.array([k_cnt]), lm[None, :], np.array([1]), np.array([8]), floor=0.0,
    )[0]
    mu0_new = float(np.dot(p0_new, mid))
    sig0_new = float(math.sqrt(max(float(np.dot(p0_new, (mid - mu0_new) ** 2)), 0.04)))

    s3_nolam = list(s3)
    s3_nolam[10] = -12.0
    out_ser = sb_pchip.forward_arm04b_plus(
        x0=np.array([x0]), dx=np.array([dx]), F_u=F_ref[None, :],
        mu_seb_u=np.array([mu0_ref]), sig_seb_u=np.array([sig0_ref]), w_bin=np.array([w_bin]),
        shi_mkt=shi_raw[None, :], p0_L=p0_new[None, :], mu0_L=np.array([mu0_new]), sig0_L=np.array([sig0_new]),
        k_cnt=np.array([k_cnt]), live_mask=lm[None, :], b0=np.array([1]), n_live=np.array([8]),
        tau=np.array([0.45]), g_pk=np.array([0.0]), s3=s3_nolam,
        p0_L_ref=p0_ref[None, :], mu0_L_ref=np.array([mu0_ref]), floor=0.0,
    )
    inv_g = float(out_ser["inv_g"][0])
    lp_pure = np.where(lm, inv_g * np.log(np.maximum(p0_new, 1e-12)), -1e9)
    p_pure = np.where(lm, np.exp(lp_pure - float(sb_pchip.logsumexp_np(lp_pure[None, :], axis=1, keepdims=False)[0])), 0.0)
    assert float(np.max(np.abs(out_ser["p1"][0] - p_pure))) < 5e-6
    inv_chk = sb_pchip.verify_probability_invariants(out_ser["p1"], lm[None, :])
    assert inv_chk["max_dead_prob"] == 0.0
    assert inv_chk["max_sum_err"] < 1e-12


def test_7_v32_dual_route_enable_d3_true_04b_plus() -> None:
    """p0_seb_bayes_v32.json defaults to enable_d3=True (04B_PLUS) and cleanly supports enable_d3=False (04A)."""
    raw = json.loads(V32_PATH.read_text(encoding="utf-8"))
    assert raw.get("enable_d3") is True
    art_04b = seb_p1.validate_artifact(raw, strict_dual_mode_stage_a=True)
    raw_04a = copy.deepcopy(raw)
    raw_04a["enable_d3"] = False
    art_04a = seb_p1.validate_artifact(
        seb_p1._seal({k: v for k, v in raw_04a.items() if k != "content_sha256"}),
        strict_dual_mode_stage_a=True,
    )
    ordered, ivd, p0 = _c_ladder(16)
    state = _base_state(low_obs=0.30, t_dev_c=0.4, tau=0.50, is_int=True)
    kw_a = _infer_kwargs(
        artifact=art_04a, st="CYYZ", event_date="2026-10-15", evidence_mode="FULL_SAT",
        state=state, ordered=ordered, ivd=ivd, p0=p0, p0_mu_c=16.0, ex_idx=[0, 1], rmax_c=13.6,
    )
    kw_b = dict(kw_a, artifact=art_04b)
    ra = seb_p1.infer(**kw_a)
    rb = seb_p1.infer(**kw_b)
    lm = np.array([i not in {0, 1} for i in range(len(ordered))], dtype=bool)
    for r in (ra, rb):
        inv_p1 = sb_pchip.verify_probability_invariants(np.asarray(r["probabilities_vec"])[None, :], lm[None, :])
        inv_ps = sb_pchip.verify_probability_invariants(np.asarray(r["canonical_pseb_vec"])[None, :], lm[None, :])
        assert inv_p1["max_dead_prob"] == 0.0 and inv_ps["max_dead_prob"] == 0.0
        assert inv_p1["max_sum_err"] < 1e-12 and inv_ps["max_sum_err"] < 1e-12
        e_disc = seb_p1.compute_discrete_bucket_expectation_c(
            ordered_buckets=ordered, bucket_intervals_c=ivd, probabilities_vec=r["canonical_pseb_vec"],
        )
        assert abs(float(r["implied_tmax_c"]) - float(e_disc)) < 1e-12
    assert float(np.max(np.abs(np.asarray(rb["canonical_pseb_vec"]) - np.asarray(ra["canonical_pseb_vec"])))) > 1e-3


def test_8_exec_v2_brake_lcb_var06_and_legacy_parity() -> None:
    """strategy_lanes_v2.json SHA256, Brake_LCB_VAR06 monotonicity/guards, and legacy_disagree_k default parity."""
    lanes_v2 = json.loads(LANES_V2_PATH.read_text(encoding="utf-8"))
    body = {k: v for k, v in lanes_v2.items() if k != "content_sha256"}
    expected_sha = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    assert lanes_v2["content_sha256"] == expected_sha
    v32_raw = json.loads(V32_PATH.read_text(encoding="utf-8"))
    v32_04b = copy.deepcopy(v32_raw)
    v32_04b["enable_d3"] = True
    v32_04b_sha = seb_p1._seal({k: v for k, v in v32_04b.items() if k != "content_sha256"})["content_sha256"]
    assert lanes_v2["upstream_artifact_sha256"] == v32_04b_sha

    seb_cfg_v2 = lanes_v2["lanes"]["seb_edge_stop"]
    assert seb_cfg_v2["brake_mode"] == "lcb_var_brake"
    assert abs(float(seb_cfg_v2["brake_lcb_lambda"]) - 0.75) < 1e-12
    assert abs(float(seb_cfg_v2["brake_var_c0"]) - 0.06) < 1e-12
    assert abs(float(seb_cfg_v2["brake_center_c1"]) - 0.02) < 1e-12

    # Active v1 strategy_lanes loader uses zero-leakage calibrated legacy_disagree_k(0.25) + min_entry_tau=0.30
    # while preserving brake_lcb_* fields for instant rollback.
    loaded_v1 = sl_mod.load_strategy_lanes(LANES_V1_PATH)
    seb_v1 = loaded_v1["lanes"]["seb_edge_stop"]
    assert seb_v1.get("brake_mode") == "legacy_disagree_k"
    assert abs(float(seb_v1["disagree_penalty_k"]) - 0.25) < 1e-12
    assert abs(float(seb_v1["min_entry_tau"]) - 0.30) < 1e-12
    assert abs(float(seb_v1["max_entry_hours_to_peak"]) - 4.2) < 1e-12
    assert abs(float(seb_v1["brake_lcb_lambda"]) - 0.75) < 1e-12
    assert abs(float(seb_v1["brake_var_c0"]) - 0.06) < 1e-12
    assert abs(float(seb_v1["brake_center_c1"]) - 0.02) < 1e-12

    ordered, ivd, p0_list = _c_ladder(16)
    geom = seb_p1.finite_geometry(ordered, ivd)
    p1_map = {b: v for b, v in zip(ordered, [0.0, 0.0, 0.05, 0.18, 0.45, 0.22, 0.07, 0.02, 0.01])}
    ps_map = {b: v for b, v in zip(ordered, [0.0, 0.0, 0.08, 0.25, 0.36, 0.20, 0.08, 0.02, 0.01])}
    p0_map = {b: v for b, v in zip(ordered, p0_list)}
    hard_ex = ordered[:2]

    j_def = seb_es.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom, p1_probabilities=p1_map, p_seb=ps_map,
        mu_fut_c=16.0, tau=0.55, hard_excluded_buckets=hard_ex, disagree_penalty_k=0.25, p0_mu_c=16.0,
    )
    j_leg = seb_es.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom, p1_probabilities=p1_map, p_seb=ps_map,
        mu_fut_c=16.0, tau=0.55, hard_excluded_buckets=hard_ex, disagree_penalty_k=0.25, p0_mu_c=16.0,
        brake_mode="legacy_disagree_k",
    )
    assert j_def is not None and j_leg is not None
    for b in ordered:
        assert j_def["p_exec"][b] == j_leg["p_exec"][b]
    assert j_def["p_exec"]["16°C"] == pytest.approx(0.45 - 0.25 * abs(0.45 - 0.36), abs=1e-6)

    j_v2 = seb_es.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom, p1_probabilities=p1_map, p_seb=ps_map,
        mu_fut_c=16.0, tau=0.55, hard_excluded_buckets=hard_ex,
        brake_mode="lcb_var_brake", brake_lcb_lambda=0.75, brake_var_c0=0.06, brake_center_c1=0.02,
        p0_probabilities=p0_map, p0_mu_c=16.0,
    )
    assert j_v2 is not None
    for b in hard_ex:
        assert j_v2["p_exec"][b] == 0.0
    for b in ordered:
        assert 0.0 <= j_v2["p_exec"][b] <= j_v2["p1"][b] + 1e-6

    j_hi_c0 = seb_es.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom, p1_probabilities=p1_map, p_seb=ps_map,
        mu_fut_c=16.0, tau=0.55, hard_excluded_buckets=hard_ex,
        brake_mode="lcb_var_brake", brake_lcb_lambda=0.75, brake_var_c0=0.12, brake_center_c1=0.02,
        p0_probabilities=p0_map, p0_mu_c=16.0,
    )
    j_hi_c1 = seb_es.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom, p1_probabilities=p1_map, p_seb=ps_map,
        mu_fut_c=16.0, tau=0.55, hard_excluded_buckets=hard_ex,
        brake_mode="lcb_var_brake", brake_lcb_lambda=0.75, brake_var_c0=0.06, brake_center_c1=0.08,
        p0_probabilities=p0_map, p0_mu_c=16.0,
    )
    assert j_hi_c0 is not None and j_hi_c1 is not None
    for b in ordered:
        assert j_hi_c0["p_exec"][b] <= j_v2["p_exec"][b] + 1e-9
        assert j_hi_c1["p_exec"][b] <= j_v2["p_exec"][b] + 1e-9

    with pytest.raises(ValueError, match="unsupported_seb_brake_mode"):
        seb_es.compute_seb_bsm_p1_joint_belief(
            ordered_buckets=ordered, geometry=geom, p1_probabilities=p1_map, p_seb=ps_map,
            mu_fut_c=16.0, tau=0.55, hard_excluded_buckets=hard_ex, brake_mode="invalid_mode",
        )


def test_9_normalize_inputs_belief_tracks_lcb_var_params_and_p0() -> None:
    """_normalize_inputs_belief recomputes when brake_mode or LCB params differ and uses p0_probabilities."""
    ordered, ivd, p0_list = _c_ladder(16)
    geom = seb_p1.finite_geometry(ordered, ivd)
    p1_map = {b: v for b, v in zip(ordered, [0.0, 0.0, 0.05, 0.18, 0.45, 0.22, 0.07, 0.02, 0.01])}
    ps_map = {b: v for b, v in zip(ordered, [0.0, 0.0, 0.08, 0.25, 0.36, 0.20, 0.08, 0.02, 0.01])}
    p0_map = {b: v for b, v in zip(ordered, p0_list)}
    hard_ex = ordered[:2]
    j_leg = seb_es.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom, p1_probabilities=p1_map, p_seb=ps_map,
        mu_fut_c=16.0, tau=0.55, hard_excluded_buckets=hard_ex, disagree_penalty_k=0.25, p0_mu_c=16.0,
        brake_mode="legacy_disagree_k",
    )
    inputs = {
        "ordered_buckets": ordered, "geometry": geom, "p1": p1_map, "p_seb": ps_map,
        "p0_probabilities": p0_map, "mu_fut_c": 16.0, "tau": 0.55, "p0_mu_c": 16.0,
        "hard_excluded_buckets": hard_ex, "belief": j_leg,
    }
    cfg_lcb = {
        "disagree_penalty_k": 0.25, "brake_mode": "lcb_var_brake",
        "brake_lcb_lambda": 0.75, "brake_var_c0": 0.06, "brake_center_c1": 0.02,
    }
    norm_lcb = seb_es._normalize_inputs_belief(inputs, cfg=cfg_lcb)
    assert norm_lcb is not None and norm_lcb["brake_mode"] == "lcb_var_brake"
    assert abs(float(norm_lcb["brake_var_c0"]) - 0.06) < 1e-12
    assert norm_lcb["p_exec"]["16°C"] != j_leg["p_exec"]["16°C"]
    inputs_lcb = dict(inputs, belief=norm_lcb)
    norm_c0 = seb_es._normalize_inputs_belief(inputs_lcb, cfg=dict(cfg_lcb, brake_var_c0=0.12))
    assert norm_c0 is not None and abs(float(norm_c0["brake_var_c0"]) - 0.12) < 1e-12
    assert norm_c0["p_exec"]["16°C"] < norm_lcb["p_exec"]["16°C"]


def test_10_board_replay_live_three_way_pexec_parity() -> None:
    """Three-way SSOT parity (<1e-12): station_day_board == L2 replay judges == live seb_edge_stop_lane."""
    import sys
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import optimize_joint_portfolio_l2 as jpl2
    import replay_live_regime_clob as rlc
    from bayes_basket_target import station_day_board as sdb

    ordered, ivd, p0_list = _c_ladder(16)
    geom = seb_p1.finite_geometry(ordered, ivd)
    p0_map = {b: float(v) for b, v in zip(ordered, p0_list)}
    p1_vec = [0.0, 0.0, 0.05, 0.18, 0.46, 0.21, 0.07, 0.02, 0.01]
    ps_vec = [0.0, 0.0, 0.07, 0.24, 0.37, 0.22, 0.07, 0.02, 0.01]
    p1_map = {b: float(v) for b, v in zip(ordered, p1_vec)}
    ps_map = {b: float(v) for b, v in zip(ordered, ps_vec)}
    hard_ex = ordered[:2]
    cfg_live = sl_mod.load_strategy_lanes(LANES_V1_PATH)["lanes"]["seb_edge_stop"]

    # 1. Live seb_edge_stop_lane reference P_exec
    j_live = seb_es.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom, p1_probabilities=p1_map, p_seb=ps_map,
        mu_fut_c=16.05, tau=0.55, cooling_from_peak_c=0.1, rad_forcing_c=0.15,
        wind_forcing_c=-0.05, upper_air_forcing_c=0.0, shallow_inv_forcing_c=0.0,
        snow_melt_pin=0.0, rem_climb_c=0.8, p_peak_locked=0.35, peak_regime="NORMAL_SOLAR",
        post_pk_adv=0.0, hard_excluded_buckets=hard_ex, is_integer_metar=True,
        disagree_penalty_k=float(cfg_live["disagree_penalty_k"]),
        sigma_fut_eff_c=0.72, p0_mu_c=16.0,
        brake_mode=str(cfg_live["brake_mode"]),
        brake_lcb_lambda=float(cfg_live["brake_lcb_lambda"]),
        brake_var_c0=float(cfg_live["brake_var_c0"]),
        brake_center_c1=float(cfg_live["brake_center_c1"]),
        p0_probabilities=p0_map,
    )
    assert j_live is not None and j_live["brake_mode"] == str(cfg_live["brake_mode"])

    # 2. Dashboard station_day_board._joint_exec_from_lineage (consumes canonical_pseb_vec + active lcb_var_brake + p0)
    lineage = {
        "hard_excluded_buckets": ",".join(hard_ex),
        "mos_bayes_update_json": json.dumps({
            "geometry": geom,
            "forecast_tmax_c": 16.0,
            "math_receipt": {"cooling_from_peak_c": 0.1},
            "seb_bayes_p1": {
                "canonical_pseb_vec": ps_vec,
                "mu_fut_c": 16.05, "mu_fut_eff_c": 16.05,
                "sigma_fut_c": 0.68, "sigma_fut_eff_c": 0.72, "nu": 6.0,
                "excluded_indices": [0, 1], "tau": 0.55,
                "rad_forcing_c": 0.15, "wind_forcing_c": -0.05,
                "upper_air_forcing_c": 0.0, "shallow_inv_forcing_c": 0.0,
                "snow_melt_pin": 0.0, "rem_climb_c": 0.8,
                "p_peak_locked": 0.35, "peak_regime": "NORMAL_SOLAR", "post_pk_adv": 0.0,
            },
        }),
    }
    board_pexec, _ = sdb._joint_exec_from_lineage(lineage, p1_map, p0_vector=p0_map)
    assert board_pexec is not None

    # 3. Offline L2 replay judges (replay_live_regime_clob + optimize_joint_portfolio_l2)
    st, day, H, sub = "ZGGG", "2026-10-15", 13, 2
    panel = {
        "sd_meta": {(st, day): {
            "ordered": ordered, "geom": geom, "p0_probs": p0_map,
            "is_int": True, "unit": "C", "winner": 4, "season": "AUTUMN",
        }},
        "frames": {(st, day, H): {
            "ordered": ordered, "ex_idx": [0, 1], "p1_vec": p1_vec, "pseb_vec": ps_vec,
            "p0_mu_c": 16.0, "mu_fut_c": 16.05, "sigma_fut_c": 0.68, "sigma_fut_eff_c": 0.72,
            "nu": 6.0, "tau": 0.55, "raw_cool_c": 0.1, "rad_forcing_c": 0.15,
            "wind_forcing_c": -0.05, "upper_air_forcing_c": 0.0, "shallow_inv_forcing_c": 0.0,
            "snow_melt_pin": 0.0, "rem_climb_c": 0.8, "rmax_c": 13.6,
            "p_peak_locked": 0.35, "peak_regime": "NORMAL_SOLAR", "post_pk_adv": 0.0,
            "hours_to_peak": 1.5, "delta_total_c": 0.05,
        }},
        "mp_books": {(st, day, H, sub): {
            "last_metar_h": H, "matched_metar_h": H, "causal_ex_idx": [0, 1],
            "ticks": [0.01] * len(ordered),
            "asks": [0.01, 0.01, 0.06, 0.20, 0.42, 0.22, 0.08, 0.03, 0.02],
            "bids": [0.005, 0.005, 0.04, 0.18, 0.40, 0.20, 0.06, 0.02, 0.01],
            "ask_lvls": [[(px, 50.0)] for px in [0.01, 0.01, 0.06, 0.20, 0.42, 0.22, 0.08, 0.03, 0.02]],
            "bid_lvls": [[(px, 50.0)] for px in [0.005, 0.005, 0.04, 0.18, 0.40, 0.20, 0.06, 0.02, 0.01]],
        }},
    }
    key = (st, day, H, sub)
    jc_rlc = rlc.precompute_multipoint_joints(panel)[key]
    jc_jp = jpl2.precompute_multipoint_states(panel)[key]["joint"]
    assert jc_rlc["brake_mode"] == str(cfg_live["brake_mode"])
    assert jc_jp["brake_mode"] == str(cfg_live["brake_mode"])

    for b in ordered:
        v_live = float(j_live["p_exec"][b])
        assert abs(float(board_pexec[b]) - v_live) < 1e-12
        assert abs(float(jc_rlc["p_exec"][b]) - v_live) < 1e-12
        assert abs(float(jc_jp["p_exec"][b]) - v_live) < 1e-12
    # Confirm non-vacuous difference vs the alternative brake mode
    alt_mode = "lcb_var_brake" if str(cfg_live["brake_mode"]) == "legacy_disagree_k" else "legacy_disagree_k"
    j_alt = seb_es.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom, p1_probabilities=p1_map, p_seb=ps_map,
        mu_fut_c=16.05, tau=0.55, hard_excluded_buckets=hard_ex,
        disagree_penalty_k=0.25, brake_mode=alt_mode,
        brake_lcb_lambda=0.75, brake_var_c0=0.06, brake_center_c1=0.02,
        p0_probabilities=p0_map,
    )
    assert j_alt is not None
    assert max(abs(float(j_live["p_exec"][b]) - float(j_alt["p_exec"][b])) for b in ordered) > 1e-2


