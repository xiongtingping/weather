#!/usr/bin/env python3
"""Contract tests for sealed p0_seb_bayes_v24 (dual-mode Stage-A full monotonic closure)."""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError
from scripts import seb_bsm_board as board

ROOT = Path(__file__).resolve().parents[1]
V23_PATH = ROOT / "config/artifacts/p0_seb_bayes_v23.json"
V24_PATH = ROOT / "config/artifacts/p0_seb_bayes_v24.json"


def _load_v24() -> dict:
    return seb_p1.validate_artifact(json.loads(V24_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v24_full_sat_frozen_bit_identical_and_metar_only_dual_mode_monotonic_gates() -> None:
    v23 = seb_p1.validate_artifact(json.loads(V23_PATH.read_text(encoding="utf-8")))
    v24 = _load_v24()

    assert v24["schema"] == seb_p1.ARTIFACT_SCHEMA_V24
    assert v24["posterior_version"] == seb_p1.POSTERIOR_VERSION_V24 == "p0_seb_bayes_v24"
    assert v24["retired_mean_slots"] == list(seb_p1.V24_RETIRED_MEAN_SLOTS)
    assert v24["retired_scale_slots"] == list(seb_p1.V24_RETIRED_SCALE_SLOTS)
    assert v24["retired_pool_slots"] == [3]

    # FULL_SAT 100% bit-identical to sealed v23
    assert v24["modes"]["FULL_SAT"] == v23["modes"]["FULL_SAT"]

    # ZERO dual-mode Stage-A sign violations across BOTH FULL_SAT and METAR_ONLY_NO_SAT!
    assert seb_p1.stage_a_dual_mode_sign_violations(v24) == []
    assert seb_p1.v22_mean_sign_violations(v24, dual_mode_v22=True) == []
    assert seb_p1.v22_scale_sign_violations(v24, modes=seb_p1.EVIDENCE_MODES) == []

    # Verify METAR_ONLY_NO_SAT specific invariants
    mo = v24["modes"]["METAR_ONLY_NO_SAT"]
    assert len(mo["adv_mixture_params"]) == seb_p1.N_ADV_MIXTURE_PARAMS_V21 == 3
    assert mo["mixture_params"][1] >= 0.0 and mo["mixture_params"][3] >= 0.0
    assert mo["adv_mixture_params"][1] >= 0.0 and 0.0 <= mo["adv_mixture_params"][2] <= 3.0
    assert float(mo["pooling_s3_global"][3]) == 0.0
    assert float(mo["pooling_s3_global"][8]) >= 0.0
    fl_nu = float(mo["physics_fleet"][48])
    for key, vec in [("fleet", mo["physics_fleet"])] + list(mo["physics_by_station_season"].items()):
        assert len(vec) == 49
        assert float(vec[1]) >= 0.0, f"METAR_ONLY:{key}:a1<0"
        assert float(vec[4 + 0]) == 0.0 and float(vec[4 + 1]) == 0.0
        for j in seb_p1.V24_RETIRED_MEAN_SLOTS:
            assert float(vec[4 + j]) == 0.0
        for k in seb_p1.V24_RETIRED_SCALE_SLOTS:
            assert float(vec[33 + k]) == 0.0
        assert float(vec[48]) == pytest.approx(fl_nu, abs=1e-9)


def test_v24_validator_rejects_any_metar_only_stage_a_violation_by_default() -> None:
    v24 = _load_v24()
    for label, mutator, err_token in [
        ("neg_a1", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"].__setitem__(1, -0.02), "a1_sign_invalid"),
        ("ret_sc3", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"].__setitem__(33 + 3, 0.05), "scale_sign_violation"),
        ("ret_sc10", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"].__setitem__(33 + 10, 0.05), "scale_sign_violation"),
        ("neg_sc8", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"].__setitem__(33 + 8, -0.05), "scale_sign_violation"),
        ("neg_mix1", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["mixture_params"].__setitem__(1, -0.02), "mix_sign_invalid"),
        ("nonzero_sat0", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"].__setitem__(4 + 0, 0.05), "mean_sign_violation"),
        ("nonzero_bp", lambda d: d["modes"]["METAR_ONLY_NO_SAT"]["pooling_s3_global"].__setitem__(3, 0.01), "frozen_pool_slot_nonzero"),
    ]:
        bad = json.loads(json.dumps(v24))
        mutator(bad)
        with pytest.raises(ContractError) as ei:
            seb_p1.validate_artifact(_reseal(bad))
        assert err_token in str(ei.value), f"{label}: got {ei.value}"


def test_v24_infer_full_sat_bit_identical_and_metar_only_waterfall_closes() -> None:
    v23 = seb_p1.validate_artifact(json.loads(V23_PATH.read_text(encoding="utf-8")))
    v24 = _load_v24()
    ordered = ["13", "14", "15", "16", "17", "18"]
    ivd = {
        "13": [None, 13.5], "14": [13.5, 14.5], "15": [14.5, 15.5],
        "16": [15.5, 16.5], "17": [16.5, 17.5], "18": [17.5, None],
    }
    p0 = [0.05, 0.10, 0.20, 0.30, 0.25, 0.10]
    phi = [0.15] * 29
    phi[16] = 0.25
    phi[26] = 0.30
    phi[27] = 0.40

    kw_base = dict(
        station_id="EPWA", event_date="2026-12-10",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=16.0,
        excluded_indices=[0], is_integer_metar=True, tau=0.55, post_cut=1.5,
        c_fut_max_c=16.2, t_dev_c=-0.8, rmax_c=14.0, cool_from_peak_c=0.75,
        hours_since_peak=0.8, yday_err_c=0.4, shape_spread_c=0.6, crit_trans=0.3,
        phi_mean=phi, x_scale_ua=[0.2, 0.3, 1.5, 0.1, 0.2, 0.1, 0.3],
        tau_orig=0.55, local_hour=13.0, m4_convergence_gate=0.15,
        ua_adv_raw=0.4, raw_slope_anom=0.8,
    )

    # 1. FULL_SAT bit-identical to sealed v23
    r23_fs = seb_p1.infer(artifact=v23, evidence_mode="FULL_SAT", **kw_base)
    r24_fs = seb_p1.infer(artifact=v24, evidence_mode="FULL_SAT", **kw_base)
    assert r24_fs["posterior_version"] == "p0_seb_bayes_v24"
    assert r24_fs["probabilities_vec"] == pytest.approx(r23_fs["probabilities_vec"], abs=1e-12)
    assert r24_fs["canonical_pseb_vec"] == pytest.approx(r23_fs["canonical_pseb_vec"], abs=1e-12)
    assert r24_fs["mu_fut_c"] == pytest.approx(r23_fs["mu_fut_c"], abs=1e-12)

    # 2. METAR_ONLY_NO_SAT: retired scale [3, 10] have zero effect, and 6-channel waterfall closes!
    r24_mo = seb_p1.infer(artifact=v24, evidence_mode="METAR_ONLY_NO_SAT", **kw_base)
    kw_alt = dict(kw_base, post_cut=5.0, x_scale_ua=[0.2, 0.3, 9.9, 0.1, 0.2, 0.1, 0.3])
    r24_mo_alt = seb_p1.infer(artifact=v24, evidence_mode="METAR_ONLY_NO_SAT", **kw_alt)
    assert r24_mo["sigma_fut_c"] == pytest.approx(r24_mo_alt["sigma_fut_c"], abs=1e-12)

    md_mo = v24["modes"]["METAR_ONLY_NO_SAT"]
    params = md_mo["physics_by_station_season"]["EPWA:cool"]
    phi_p = seb_p1.v24_purify_phi(phi, "EPWA", metar_only=True)
    assert phi_p[0] == 0.0 and phi_p[1] == 0.0 and phi_p[26] == pytest.approx(0.30)
    tdev_eff = -0.8 + seb_p1.compute_v22_midday_rebound_c(
        tau_orig=0.55, cool=0.75, hrs=0.8, is_integer_metar=True
    )
    ch = board._compute_t8_channels(
        phi=phi_p, th=params[4:33], rho_eff=float(r24_mo["rho_effective"]),
        t_dev_eff=tdev_eff, yday_err_c=0.4, b0_rem_c=float(params[3]) * (1.0 - 0.55),
    )
    assert 16.2 + sum(ch.values()) == pytest.approx(float(r24_mo["mu_fut_c"]), abs=3e-5)
    rho_exact = (1.0 / (1.0 + math.exp(-(float(params[0]) + float(params[1]) * 0.55 + float(params[2]) * 0.55 * 0.55)))) * (
        1.0 - float(md_mo.get("m4_rho_damp_kappa", 0.0)) * 0.15
    )
    exact_sum = (
        rho_exact * tdev_eff
        + float(params[3]) * (1.0 - 0.55)
        + sum(float(phi_p[j]) * float(params[4 + j]) for j in range(29))
        + 0.4 * (1.0 - rho_exact) * float(params[4 + 8])
    )
    assert 16.2 + exact_sum == pytest.approx(float(r24_mo["mu_fut_c"]), abs=1e-9)
