#!/usr/bin/env python3
"""Contract tests for p0_seb_bayes_v17 (V17_BASE 2-yr full same-source Stage-A + frozen v16 Stage-B)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError

ROOT = Path(__file__).resolve().parents[1]
V17_PATH = ROOT / "config/artifacts/p0_seb_bayes_v17.json"
V16_PATH = ROOT / "config/artifacts/p0_seb_bayes_v16.json"


def _load_v17() -> dict:
    return seb_p1.validate_artifact(json.loads(V17_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v17_sealed_with_v16_kept_for_rollback_and_stage_b_frozen():
    v17 = _load_v17()
    v16 = seb_p1.validate_artifact(json.loads(V16_PATH.read_text(encoding="utf-8")))
    assert v17["schema"] == seb_p1.ARTIFACT_SCHEMA_V17
    assert v17["posterior_version"] == seb_p1.POSTERIOR_VERSION_V17 == "p0_seb_bayes_v17"
    assert v16["schema"] == seb_p1.ARTIFACT_SCHEMA_V16
    assert v17["continuous_obs_clock"] is True
    assert v17["n_mean_flux"] == seb_p1.N_MEAN_FLUX_V12 == 29
    assert v17["retired_mean_slots"] == [15, 17, 23]
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = v17["modes"][m]
        assert md["m4_rho_damp_kappa"] == pytest.approx(0.45, abs=1e-9)
        assert len(md["physics_by_station_season"]) >= 96
        assert all(len(v) == seb_p1.N_PHYSICS_PARAMS_V12 for v in md["physics_by_station_season"].values())
        assert md["pooling_s3_global"] == v16["modes"][m]["pooling_s3_global"]


def test_v17_zero_sign_violations_and_frozen_slots():
    v17 = _load_v17()
    assert seb_p1.v15_sign_violations(v17) == []
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = v17["modes"][m]
        vecs = [md["physics_fleet"], *md["physics_by_station_season"].values()]
        for vec in vecs:
            for j in seb_p1.V15_RETIRED_MEAN_SLOTS:
                assert vec[4 + j] == 0.0
            if m == "METAR_ONLY_NO_SAT":
                assert vec[4] == 0.0 and vec[5] == 0.0


def test_v17_validator_rejects_sign_violation_and_nonzero_retired_slot():
    bad_sign = json.loads(json.dumps(_load_v17()))
    key = sorted(bad_sign["modes"]["FULL_SAT"]["physics_by_station_season"])[0]
    bad_sign["modes"]["FULL_SAT"]["physics_by_station_season"][key][4 + 2] = 0.25
    with pytest.raises(ContractError, match="v15_sign_violation"):
        seb_p1.validate_artifact(_reseal(bad_sign))

    bad_ret = json.loads(json.dumps(_load_v17()))
    bad_ret["modes"]["FULL_SAT"]["physics_fleet"][4 + 15] = 0.1
    with pytest.raises(ContractError, match="v15_frozen_slot_nonzero"):
        seb_p1.validate_artifact(_reseal(bad_ret))


def test_v17_infer_emits_v17_and_purifies_internally():
    v17 = _load_v17()
    ordered = ["10", "11", "12", "13", "14"]
    ivd = {"10": [None, 10.5], "11": [10.5, 11.5], "12": [11.5, 12.5], "13": [12.5, 13.5], "14": [13.5, None]}
    rng = np.random.default_rng(17)
    phi = [float(x) for x in rng.uniform(0.0, 0.4, 29)]
    kw = dict(
        station_id="EPWA", event_date="2026-12-16", evidence_mode="FULL_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=[0.1, 0.2, 0.4, 0.2, 0.1], p0_mu_c=12.0,
        excluded_indices=[], is_integer_metar=True, tau=0.45, post_cut=1.0, c_fut_max_c=12.2, t_dev_c=-0.3,
        rmax_c=9.0, cool_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.1, shape_spread_c=0.6,
        crit_trans=0.1, x_scale_ua=[0.0] * 7, tau_orig=0.42, local_hour=11.0,
        peak_regime="NORMAL_SOLAR", post_pk_adv=0.0, m4_convergence_gate=0.2,
    )
    raw = seb_p1.infer(artifact=v17, phi_mean=phi, **kw)
    pre = seb_p1.infer(artifact=v17, phi_mean=seb_p1.v15_purify_phi(phi, "EPWA"), **kw)
    assert raw["posterior_version"] == "p0_seb_bayes_v17"
    assert raw["probabilities_vec"] == pre["probabilities_vec"]
    assert raw["mu_fut_eff_c"] == pre["mu_fut_eff_c"]
