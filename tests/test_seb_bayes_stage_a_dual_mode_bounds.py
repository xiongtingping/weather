#!/usr/bin/env python3
"""Contract & optimizer tests for Stage-A dual-mode native monotonic bounds (FULL_SAT + METAR_ONLY_NO_SAT)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError
from scripts import fit_seb_bayes_p1 as fitter

ROOT = Path(__file__).resolve().parents[1]
V23_PATH = ROOT / "config/artifacts/p0_seb_bayes_v23.json"


def _load_v23() -> dict:
    return seb_p1.validate_artifact(json.loads(V23_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def _make_clean_dual_mode_doc() -> dict:
    """Build a synthetic dual-mode artifact where METAR_ONLY_NO_SAT satisfies all v22+ native Stage-A bounds."""
    doc = _load_v23()
    fs = json.loads(json.dumps(doc["modes"]["FULL_SAT"]))
    # Zero satellite slots [0, 1] for METAR_ONLY_NO_SAT while keeping all v22 scale/mean/a1/mixture bounds clean
    fs["physics_fleet"][4 + 0] = 0.0
    fs["physics_fleet"][4 + 1] = 0.0
    for sk, vec in fs["physics_by_station_season"].items():
        vec[4 + 0] = 0.0
        vec[4 + 1] = 0.0
    doc["modes"]["METAR_ONLY_NO_SAT"] = fs
    return _reseal(doc)


@pytest.mark.parametrize("mode", ["FULL_SAT", "METAR_ONLY_NO_SAT"])
def test_canonical_stage_a_physics_and_mixture_bounds_locked_both_modes(mode: str) -> None:
    phys_b, mix_b = fitter.build_stage_a_fitter_bounds(
        evidence_mode=mode,
        foehn_enabled=False,
        fixed_raw_nu=1.3794,
    )
    assert len(phys_b) == seb_p1.N_PHYSICS_PARAMS_V12 == 49
    # 1. a1 >= 0 natively locked in both modes
    assert phys_b[1][0] >= 0.0 and phys_b[1][1] > 0.0
    # 2. Mean V22 bounds + retired slots == (0, 0) + unconfigured foehn [6] == (0, 0)
    for j in seb_p1.V22_RETIRED_MEAN_SLOTS:
        assert phys_b[4 + j] == (0.0, 0.0)
    assert phys_b[4 + 6] == (0.0, 0.0)
    if mode == "METAR_ONLY_NO_SAT":
        assert phys_b[4 + 0] == (0.0, 0.0)
        assert phys_b[4 + 1] == (0.0, 0.0)
    else:
        assert phys_b[4 + 0][0] == 0.0 and phys_b[4 + 0][1] > 0.0
        assert phys_b[4 + 1][0] == 0.0 and phys_b[4 + 1][1] > 0.0
    # 3. Scale V22_SCALE_SIGN_BOUNDS + retired [3, 10] == (0, 0) in BOTH modes
    for k in (1, 4, 5, 8, 9, 11, 12, 13):
        assert phys_b[33 + k][0] == 0.0 and phys_b[33 + k][1] > 0.0, f"{mode}: xsc[{k}]={phys_b[33 + k]}"
    for k in seb_p1.V22_RETIRED_SCALE_SLOTS:
        assert phys_b[33 + k] == (0.0, 0.0), f"{mode}: retired xsc[{k}]={phys_b[33 + k]}"
    # 4. Pooled raw_nu pinned natively
    assert phys_b[48] == (1.3794, 1.3794)
    # 5. Mixture bounds: mixture_params[1] >= 0, [2] == 0, [3] >= 0, adv[1..2] >= 0 in BOTH modes
    assert mix_b["mixture_params"][1][0] == 0.0 and mix_b["mixture_params"][1][1] > 0.0
    assert mix_b["mixture_params"][2] == (0.0, 0.0)
    assert mix_b["mixture_params"][3][0] == 0.0
    assert mix_b["x9"][1][0] == 0.0 and mix_b["x9"][2][0] == 0.0
    assert mix_b["x9"][7][0] == 0.0 and mix_b["x9"][8] == (0.0, 3.0)


def test_fit_tobit_v7_enforces_native_lbfgsb_bounds_on_metar_only_and_rejects_relaxed_bounds() -> None:
    rng = np.random.default_rng(42)
    n = 120
    n_mean, n_sc = seb_p1.N_MEAN_FLUX_V12, seb_p1.N_SCALE_FEAT_V12
    n_par = seb_p1.N_PHYSICS_PARAMS_V12
    tau = rng.uniform(0.1, 0.9, size=n)
    xsc = np.zeros((n, n_sc), dtype=float)
    xsc[:, 0] = 1.0
    xsc[:, 1] = 1.0 - tau
    xsc[:, 3] = rng.uniform(0.0, 3.0, size=n)   # retired post_cut_24h
    xsc[:, 4] = rng.uniform(0.0, 2.0, size=n)   # widening shape_spread_c
    xsc[:, 8] = rng.uniform(-1.0, 1.0, size=n)  # widening shallow_blh_sc
    xsc[:, 10] = rng.uniform(0.0, 2.0, size=n)  # retired x_scale_extra
    phi = rng.normal(0.0, 0.3, size=(n, n_mean))
    cfut = np.full(n, 20.0, dtype=float)
    tdev = rng.normal(0.0, 1.5, size=n)
    # Deliberately adversarial signal pushing a1 and scale weights negative
    y_true = cfut - 0.5 * tau * tdev + rng.normal(0.0, 0.4, size=n)
    data = {
        "tau": tau,
        "cfut": cfut,
        "t_dev_eff": tdev,
        "phi": phi,
        "yday_err": rng.normal(0.0, 0.5, size=n),
        "xsc": xsc,
        "sig_floor": np.full(n, 0.14, dtype=float),
        "y_true": y_true,
        "cbnd": y_true - 5.0,
        "is_cens": np.zeros(n, dtype=bool),
        "row_w": np.ones(n, dtype=float),
    }
    mask = np.ones(n, dtype=bool)
    # Start from infeasible/negative prior values to verify native solver feasibility & zero drift
    prior = np.zeros(n_par, dtype=float)
    prior[1] = -0.5       # negative a1 -> must be clipped/solved >= 0
    prior[4 + 0] = 0.5    # satellite slot -> must be 0.0
    prior[33 + 3] = 0.4   # retired scale [3] -> must be 0.0
    prior[33 + 10] = 0.7  # retired scale [10] -> must be 0.0
    prior[33 + 8] = -0.3  # widening scale [8] -> must be >= 0
    prior[48] = 1.2
    reg = np.full(n_par, 1e-3, dtype=float)

    bounds_mo = seb_p1.build_stage_a_physics_bounds(
        evidence_mode="METAR_ONLY_NO_SAT",
        fixed_raw_nu=1.2,
    )
    out = fitter._fit_tobit_v7(
        data, mask, prior, reg,
        cfut_key="cfut", phi_key="phi", xsc_key="xsc", cbnd_key="cbnd",
        n_mean=n_mean, n_sc=n_sc, bounds=bounds_mo, metar_only=True, maxiter=30,
    )
    assert out[1] >= 0.0
    assert out[4 + 0] == 0.0 and out[4 + 1] == 0.0
    assert out[33 + 3] == 0.0 and out[33 + 10] == 0.0
    for k in (1, 4, 5, 8, 9, 11, 12, 13):
        assert out[33 + k] >= 0.0
    assert out[48] == pytest.approx(1.2, abs=1e-12)

    # Relaxing ANY required bound must fail closed before running L-BFGS-B
    bad_a1 = list(bounds_mo)
    bad_a1[1] = (-1.0, 12.0)
    with pytest.raises(ValueError, match="stage_a_a1_bound_not_nonnegative"):
        fitter._fit_tobit_v7(
            data, mask, prior, reg,
            cfut_key="cfut", phi_key="phi", xsc_key="xsc", cbnd_key="cbnd",
            n_mean=n_mean, n_sc=n_sc, bounds=bad_a1, metar_only=True, maxiter=5,
        )

    bad_ret = list(bounds_mo)
    bad_ret[33 + 10] = (0.0, 1.0)
    with pytest.raises(ValueError, match="stage_a_scale_bound_violates_v22"):
        fitter._fit_tobit_v7(
            data, mask, prior, reg,
            cfut_key="cfut", phi_key="phi", xsc_key="xsc", cbnd_key="cbnd",
            n_mean=n_mean, n_sc=n_sc, bounds=bad_ret, metar_only=True, maxiter=5,
        )

    bad_sc8 = list(bounds_mo)
    bad_sc8[33 + 8] = (-1.0, 1.5)
    with pytest.raises(ValueError, match="stage_a_scale_bound_violates_v22"):
        fitter._fit_tobit_v7(
            data, mask, prior, reg,
            cfut_key="cfut", phi_key="phi", xsc_key="xsc", cbnd_key="cbnd",
            n_mean=n_mean, n_sc=n_sc, bounds=bad_sc8, metar_only=True, maxiter=5,
        )


def test_fit_stage_a_mixture_lbfgsb_locks_mixture_params_1_nonnegative_on_metar_only() -> None:
    # Quadratic objective whose unconstrained minimum has x[1] = -0.8 and x[7] = -0.5
    target = np.array([-1.0, -0.8, 0.25, -0.1, 0.1, -0.05, -1.5, -0.5, 0.4], dtype=float)

    def _loss_grad(x: np.ndarray) -> tuple[float, np.ndarray]:
        diff = x - target
        return 0.5 * float(np.dot(diff, diff)), diff

    x0 = np.array([-1.0, -0.5, 0.2, 0.0, 0.0, 0.0, -1.0, -0.2, 0.2], dtype=float)
    out = fitter.fit_stage_a_mixture_lbfgsb(
        _loss_grad, x0, evidence_mode="METAR_ONLY_NO_SAT", include_adv=True, maxiter=40,
    )
    assert out[1] == pytest.approx(0.0, abs=1e-12)  # mixture_params[1] (a1_zbrk) natively locked >= 0
    assert out[2] == pytest.approx(0.25, abs=1e-6)  # k_brk >= 0
    assert out[7] == pytest.approx(0.0, abs=1e-12)  # adv b2_ua_adv >= 0
    assert out[8] == pytest.approx(0.4, abs=1e-6)   # adv k1_cold_gap_adv in [0, 3]


def test_dual_mode_validator_catches_metar_only_violations_while_preserving_v23_live_load() -> None:
    # 1. Sealed live v23 artifact still validates cleanly under default mode (v21 METAR_ONLY carry-forward)
    v23 = _load_v23()
    assert seb_p1.v22_scale_sign_violations(v23) == []
    # FULL_SAT passes strict check with 0 violations
    assert seb_p1.stage_a_dual_mode_sign_violations(v23, modes=("FULL_SAT",)) == []
    # Dual-mode strict check accurately detects legacy v21 METAR_ONLY_NO_SAT violations
    v23_dual_bad = seb_p1.stage_a_dual_mode_sign_violations(v23)
    assert any("METAR_ONLY_NO_SAT:mixture_params[1]=" in s for s in v23_dual_bad)
    assert any("METAR_ONLY_NO_SAT:fleet:xsc[3]=" in s for s in v23_dual_bad)
    assert any("METAR_ONLY_NO_SAT:fleet:xsc[10]=" in s for s in v23_dual_bad)
    assert any(":xsc[9]=" in s and s.startswith("METAR_ONLY_NO_SAT:") for s in v23_dual_bad)

    # 2. Even on v23 default validate_artifact, negative a1 is now rejected on BOTH modes
    bad_a1_mo = json.loads(json.dumps(v23))
    bad_a1_mo["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"][1] = -0.05
    with pytest.raises(ContractError, match="a1_sign_invalid"):
        seb_p1.validate_artifact(_reseal(bad_a1_mo))

    # 3. Clean dual-mode artifact passes strict_dual_mode_stage_a=True with 0 violations
    clean = _make_clean_dual_mode_doc()
    assert seb_p1.stage_a_dual_mode_sign_violations(clean) == []
    seb_p1.validate_artifact(clean, strict_dual_mode_stage_a=True)

    # 4. Mutating ANY of the 4 required METAR_ONLY_NO_SAT constraints fails strict dual-mode validation
    for label, mutator, expected_token in [
        ("negative_a1", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"].__setitem__(1, -0.01), "a1_sign_invalid"),
        ("nonzero_retired_sc3", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"].__setitem__(33 + 3, 0.02), "xsc[3]"),
        ("nonzero_retired_sc10", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"].__setitem__(33 + 10, 0.02), "xsc[10]"),
        ("negative_widening_sc8", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"].__setitem__(33 + 8, -0.02), "xsc[8]"),
        ("negative_mix1", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["mixture_params"].__setitem__(1, -0.05), "mixture_params[1]"),
    ]:
        bad = json.loads(json.dumps(clean))
        mutator(bad)
        with pytest.raises(ContractError) as ei:
            seb_p1.validate_artifact(_reseal(bad), strict_dual_mode_stage_a=True)
        assert expected_token in str(ei.value), f"{label}: got {ei.value}"
