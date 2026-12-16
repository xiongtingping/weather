#!/usr/bin/env python3
"""Contract tests for p0_seb_bayes_v18 (COMBO:P2_DROP+P25_DROP Stage-A + frozen v16/v17 Stage-B)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError

ROOT = Path(__file__).resolve().parents[1]
V18_PATH = ROOT / "config/artifacts/p0_seb_bayes_v18.json"
V17_PATH = ROOT / "config/artifacts/p0_seb_bayes_v17.json"


def _load_v18() -> dict:
    return seb_p1.validate_artifact(json.loads(V18_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v18_sealed_with_v17_kept_for_rollback_and_stage_b_frozen():
    v18 = _load_v18()
    v17 = seb_p1.validate_artifact(json.loads(V17_PATH.read_text(encoding="utf-8")))
    assert v18["schema"] == seb_p1.ARTIFACT_SCHEMA_V18
    assert v18["posterior_version"] == seb_p1.POSTERIOR_VERSION_V18 == "p0_seb_bayes_v18"
    assert v17["schema"] == seb_p1.ARTIFACT_SCHEMA_V17
    assert v18["continuous_obs_clock"] is True
    assert v18["n_mean_flux"] == seb_p1.N_MEAN_FLUX_V12 == 29
    assert v18["retired_mean_slots"] == [2, 15, 17, 23, 25]
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = v18["modes"][m]
        assert md["m4_rho_damp_kappa"] == pytest.approx(0.45, abs=1e-9)
        assert len(md["physics_by_station_season"]) >= 96
        assert all(len(v) == seb_p1.N_PHYSICS_PARAMS_V12 for v in md["physics_by_station_season"].values())
        assert md["pooling_s3_global"] == v17["modes"][m]["pooling_s3_global"]


def test_v18_zero_sign_violations_and_frozen_slots():
    v18 = _load_v18()
    assert seb_p1.v15_sign_violations(v18) == []
    fs = v18["modes"]["FULL_SAT"]
    for vec in [fs["physics_fleet"], *fs["physics_by_station_season"].values()]:
        for j in seb_p1.V18_RETIRED_MEAN_SLOTS:
            assert vec[4 + j] == 0.0
    ns = v18["modes"]["METAR_ONLY_NO_SAT"]
    for vec in [ns["physics_fleet"], *ns["physics_by_station_season"].values()]:
        for j in (*seb_p1.V15_RETIRED_MEAN_SLOTS, 0, 1):
            assert vec[4 + j] == 0.0


def test_v18_validator_rejects_sign_violation_and_nonzero_retired_slot():
    bad_sign = json.loads(json.dumps(_load_v18()))
    key = sorted(bad_sign["modes"]["FULL_SAT"]["physics_by_station_season"])[0]
    bad_sign["modes"]["FULL_SAT"]["physics_by_station_season"][key][4 + 3] = 0.25
    with pytest.raises(ContractError, match="v15_sign_violation"):
        seb_p1.validate_artifact(_reseal(bad_sign))

    for bad_slot in (2, 25):
        bad_ret = json.loads(json.dumps(_load_v18()))
        bad_ret["modes"]["FULL_SAT"]["physics_fleet"][4 + bad_slot] = -0.1 if bad_slot == 2 else 0.1
        with pytest.raises(ContractError, match="v15_frozen_slot_nonzero"):
            seb_p1.validate_artifact(_reseal(bad_ret))


def test_v18_purify_phi_freezes_slots_in_place_without_shifting():
    phi = [float(i + 1) * 0.1 for i in range(29)]
    out = seb_p1.v18_purify_phi(phi, "EPWA")
    assert len(out) == 29
    for j in (2, 6, 15, 17, 23, 25):
        assert out[j] == 0.0
    for j in (0, 1, 3, 4, 5, 9, 11, 16, 19, 20, 22, 24, 26, 27, 28):
        assert out[j] == pytest.approx(phi[j])
    assert seb_p1.v18_purify_phi(phi, "KLAX")[6] == pytest.approx(phi[6])


def test_v18_infer_emits_v18_and_purifies_internally():
    v18 = _load_v18()
    ordered = ["10", "11", "12", "13", "14"]
    ivd = {"10": [None, 10.5], "11": [10.5, 11.5], "12": [11.5, 12.5], "13": [12.5, 13.5], "14": [13.5, None]}
    rng = np.random.default_rng(18)
    phi = [float(x) for x in rng.uniform(0.0, 0.4, 29)]
    kw = dict(
        station_id="EPWA", event_date="2026-12-16", evidence_mode="FULL_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=[0.1, 0.2, 0.4, 0.2, 0.1], p0_mu_c=12.0,
        excluded_indices=[], is_integer_metar=True, tau=0.45, post_cut=1.0, c_fut_max_c=12.2, t_dev_c=-0.3,
        rmax_c=9.0, cool_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.1, shape_spread_c=0.6,
        crit_trans=0.1, x_scale_ua=[0.0] * 7, tau_orig=0.42, local_hour=11.0,
        peak_regime="NORMAL_SOLAR", post_pk_adv=0.0, m4_convergence_gate=0.2,
    )
    raw = seb_p1.infer(artifact=v18, phi_mean=phi, **kw)
    pre = seb_p1.infer(artifact=v18, phi_mean=seb_p1.v18_purify_phi(phi, "EPWA"), **kw)
    assert raw["posterior_version"] == "p0_seb_bayes_v18"
    assert raw["probabilities_vec"] == pre["probabilities_vec"]
    assert raw["mu_fut_eff_c"] == pre["mu_fut_eff_c"]
