#!/usr/bin/env python3
"""Contract tests for p0_seb_bayes_v15 (Exp-A1: two-level sign-bounded Stage-A, in-place slot freeze)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError

ROOT = Path(__file__).resolve().parents[1]
V15_PATH = ROOT / "config/artifacts/p0_seb_bayes_v15.json"
V14_PATH = ROOT / "config/artifacts/p0_seb_bayes_v14.json"


def _load_v15() -> dict:
    return seb_p1.validate_artifact(json.loads(V15_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v15_sealed_with_v14_kept_for_rollback():
    v15 = _load_v15()
    v14 = seb_p1.validate_artifact(json.loads(V14_PATH.read_text(encoding="utf-8")))
    assert v15["schema"] == seb_p1.ARTIFACT_SCHEMA_V15
    assert v15["posterior_version"] == seb_p1.POSTERIOR_VERSION_V15 == "p0_seb_bayes_v15"
    assert v14["schema"] == seb_p1.ARTIFACT_SCHEMA_V14
    assert v15["continuous_obs_clock"] is True
    assert v15["n_mean_flux"] == seb_p1.N_MEAN_FLUX_V12 == 29
    assert v15["retired_mean_slots"] == [15, 17, 23]
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = v15["modes"][m]
        assert md["m4_rho_damp_kappa"] == pytest.approx(0.45, abs=1e-9)
        assert len(md["physics_by_station_season"]) >= 96
        assert all(len(v) == seb_p1.N_PHYSICS_PARAMS_V12 for v in md["physics_by_station_season"].values())


def test_v15_zero_sign_violations_and_frozen_slots():
    v15 = _load_v15()
    assert seb_p1.v15_sign_violations(v15) == []
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        md = v15["modes"][m]
        vecs = [md["physics_fleet"], *md["physics_by_station_season"].values()]
        for vec in vecs:
            for j in seb_p1.V15_RETIRED_MEAN_SLOTS:
                assert vec[4 + j] == 0.0
            if m == "METAR_ONLY_NO_SAT":
                assert vec[4] == 0.0 and vec[5] == 0.0


def test_v15_validator_rejects_sign_violation():
    bad = json.loads(json.dumps(_load_v15()))
    key = sorted(bad["modes"]["FULL_SAT"]["physics_by_station_season"])[0]
    bad["modes"]["FULL_SAT"]["physics_by_station_season"][key][4 + 2] = 0.25  # cloud_surplus must be <= 0
    with pytest.raises(ContractError, match="v15_sign_violation"):
        seb_p1.validate_artifact(_reseal(bad))


def test_v15_validator_rejects_nonzero_retired_slot():
    bad = json.loads(json.dumps(_load_v15()))
    bad["modes"]["METAR_ONLY_NO_SAT"]["physics_fleet"][4 + 15] = 0.1
    with pytest.raises(ContractError, match="v15_frozen_slot_nonzero"):
        seb_p1.validate_artifact(_reseal(bad))


def test_v15_purify_phi_freezes_slots_in_place_without_shifting():
    phi = [float(i + 1) for i in range(29)]
    out = seb_p1.v15_purify_phi(phi, "EGLL_NOT_CONFIGURED")
    assert len(out) == 29
    for j in range(29):
        if j in (6, 15, 17, 23):
            assert out[j] == 0.0
        else:
            assert out[j] == phi[j]
    # Configured warm-offshore / downslope-foehn stations keep phi[6]
    assert seb_p1.v15_purify_phi(phi, "KLAX")[6] == phi[6]
    assert seb_p1.v15_purify_phi(phi, "KDAL")[6] == phi[6]
    assert seb_p1.v15_purify_phi(phi, "ZSPD")[6] == phi[6]
    # Station without either sector loses the global default warm-sector fallback
    assert not seb_p1.v15_foehn_warm_configured("EPWA")
    assert seb_p1.v15_purify_phi(phi, "EPWA")[6] == 0.0


def _infer_kwargs(phi: list[float], station: str) -> dict:
    ordered = ["10", "11", "12", "13", "14"]
    ivd = {"10": [None, 10.5], "11": [10.5, 11.5], "12": [11.5, 12.5], "13": [12.5, 13.5], "14": [13.5, None]}
    return dict(
        station_id=station, event_date="2026-12-15", evidence_mode="FULL_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=[0.1, 0.2, 0.4, 0.2, 0.1], p0_mu_c=12.0,
        excluded_indices=[], is_integer_metar=True, tau=0.45, post_cut=1.0, c_fut_max_c=12.2, t_dev_c=-0.3,
        rmax_c=9.0, cool_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.1, shape_spread_c=0.6,
        crit_trans=0.1, phi_mean=phi, x_scale_ua=[0.0] * 7, tau_orig=0.42, local_hour=11.0,
        peak_regime="NORMAL_SOLAR", post_pk_adv=0.0, m4_convergence_gate=0.2,
    )


def test_v15_infer_applies_purification_internally():
    v15 = _load_v15()
    rng = np.random.default_rng(15)
    phi = [float(x) for x in rng.uniform(0.0, 0.4, 29)]
    raw = seb_p1.infer(artifact=v15, **_infer_kwargs(phi, "EPWA"))
    pre = seb_p1.infer(artifact=v15, **_infer_kwargs(seb_p1.v15_purify_phi(phi, "EPWA"), "EPWA"))
    assert raw["posterior_version"] == "p0_seb_bayes_v15"
    assert raw["probabilities_vec"] == pre["probabilities_vec"]
    assert raw["mu_fut_eff_c"] == pre["mu_fut_eff_c"]
    phi_hot = list(phi)
    phi_hot[6] += 5.0
    phi_hot[17] += 5.0
    phi_hot[23] += 5.0
    hot = seb_p1.infer(artifact=v15, **_infer_kwargs(phi_hot, "EPWA"))
    assert hot["probabilities_vec"] == raw["probabilities_vec"]
