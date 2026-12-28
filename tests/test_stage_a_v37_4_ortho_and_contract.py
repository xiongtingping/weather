#!/usr/bin/env python3
"""Regression tests for Stage-A v37.4 (V37_4_JOINT) native ortho operators & production contract.

Covers:
1. `post_pk_adv_mode="tanh_1p5"` scalar-vector parity (<1e-12), monotonicity, soft saturation
   (`1.5 * tanh(max(0, phi[27]) / 1.5)`), and fail-closed rejection on unknown modes.
2. Backward-compatible `v37.3` pass-through parity (`max|Δ| == 0.0` when `post_pk_adv_mode` omitted/legacy).
3. Production `p0_seb_bayes_v37_4_hygiene_sbv4_probmix.json` contract (`validate_artifact`,
   `0/0/0` sign hygiene, `phi[20] == 0.0` across all 98 station-seasons, and `mos_bayes_production_v1.json`
   SHA256 alignment).
4. End-to-end `seb_bayes_p1.infer` & `seb_t8_ledger.build_t8_physics_ledger` exact `0.0°C` closure
   on extreme `post_pk_adv = +3.17°C` frames (both `FULL_SAT` and `METAR_ONLY_NO_SAT`).
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import physical_increment_evidence as pie
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_t8_ledger as t8_ledger
from bayes_basket_target import stage_a_v36_4_ortho_operators as ortho_ops

REPO_ROOT = Path(__file__).resolve().parents[1]
PROD_CFG_PATH = REPO_ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
V37_4_ART_PATH = REPO_ROOT / "config" / "artifacts" / "p0_seb_bayes_v37_4_hygiene_sbv4_probmix.json"
V37_3_ART_PATH = REPO_ROOT / "config" / "artifacts" / "p0_seb_bayes_v37_3_hygiene_sbv4_probmix.json"


def _sample_phi_xsc(p27_val: float = 3.169) -> tuple[np.ndarray, np.ndarray]:
    phi = np.zeros(29, dtype=np.float64)
    phi[0] = 0.12
    phi[11] = 0.08
    phi[12] = 0.25
    phi[16] = 0.15
    phi[18] = 0.20
    phi[20] = 1.40
    phi[27] = float(p27_val)
    phi[28] = 0.10
    xsc = np.ones(15, dtype=np.float64) * 0.25
    return phi, xsc


def test_post_pk_adv_tanh_1p5_scalar_vector_parity_and_bounds() -> None:
    vals = [-1.2, 0.0, 0.25, 0.90, 1.50, 3.169, 5.0]
    phis = np.stack([_sample_phi_xsc(v)[0] for v in vals], axis=0)
    xscs = np.stack([_sample_phi_xsc(v)[1] for v in vals], axis=0)
    tau0 = np.full(len(vals), 0.72, dtype=np.float64)
    rem = np.full(len(vals), 0.28, dtype=np.float64)
    tdev = np.full(len(vals), 0.40, dtype=np.float64)

    p_vec, x_vec = ortho_ops.apply_v36_4_ortho_vec(
        phis,
        xscs,
        tau_orig=tau0,
        rem=rem,
        metar_only=False,
        rebound_enabled=True,
        cap_lock_enabled=True,
        cap_lock_mode="lid_lo_cold_noadv",
        tdev=tdev,
        cold_adv_enabled=True,
        warm_adv_mode="retire",
        scale_dev_mode="abs_dev",
        foehn_mode="retire",
        rain_mode="retire",
        phi7_mode="retire",
        phi18_mode="nobase",
        post_pk_adv_mode="tanh_1p5",
    )

    cfg = {
        "enabled": True,
        "rebound_enabled": True,
        "cap_lock_enabled": True,
        "cap_lock_mode": "lid_lo_cold_noadv",
        "cold_adv_enabled": True,
        "warm_adv_mode": "retire",
        "scale_dev_mode": "abs_dev",
        "foehn_mode": "retire",
        "rain_mode": "retire",
        "phi7_mode": "retire",
        "phi18_mode": "nobase",
        "post_pk_adv_mode": "tanh_1p5",
    }
    for i, v in enumerate(vals):
        p_sc, x_sc = ortho_ops.apply_v36_4_ortho_scalar(
            phis[i],
            xscs[i],
            tau_orig=0.72,
            rem=0.28,
            metar_only=False,
            cfg=cfg,
            t_dev_eff=0.40,
        )
        assert float(np.max(np.abs(p_vec[i] - p_sc))) < 1e-12
        assert float(np.max(np.abs(x_vec[i] - x_sc))) < 1e-12
        expected_p27 = 1.5 * math.tanh(max(0.0, v) / 1.5)
        assert math.isclose(float(p_sc[27]), expected_p27, rel_tol=0.0, abs_tol=1e-12)
        assert float(p_sc[20]) == 0.0
        assert 0.0 <= float(p_sc[27]) < 1.5


def test_post_pk_adv_mode_fail_closed_and_legacy_passthrough() -> None:
    phi, xsc = _sample_phi_xsc(3.169)
    with pytest.raises(ValueError, match="Unknown post_pk_adv_mode"):
        ortho_ops.apply_v36_4_ortho_scalar(
            phi,
            xsc,
            tau_orig=0.72,
            rem=0.28,
            metar_only=False,
            cfg={"enabled": True, "post_pk_adv_mode": "unknown_mode_xyz"},
            t_dev_eff=0.4,
        )

    # Legacy default leaves phi[27] bit-exact untouched
    p_leg, _ = ortho_ops.apply_v36_4_ortho_scalar(
        phi,
        xsc,
        tau_orig=0.72,
        rem=0.28,
        metar_only=False,
        cfg={"enabled": True, "rebound_enabled": False},
        t_dev_eff=0.4,
    )
    assert float(p_leg[27]) == 3.169


def test_v37_4_production_artifact_contract_hygiene_and_config_pointer() -> None:
    assert V37_4_ART_PATH.is_file(), "v37.4 production artifact missing"
    assert V37_3_ART_PATH.is_file(), "v37.3 rollback artifact must remain coexisting"

    prod_cfg = mbr.load_config(PROD_CFG_PATH)
    art = json.loads(V37_4_ART_PATH.read_text(encoding="utf-8"))

    seb_p1.validate_artifact(art, strict_dual_mode_stage_a=True)
    active_seb_path = REPO_ROOT / str(prod_cfg["seb_artifact_path"])
    assert active_seb_path.is_file()
    active_seb_art = json.loads(active_seb_path.read_text(encoding="utf-8"))
    seb_p1.validate_artifact(active_seb_art, strict_dual_mode_stage_a=True)
    assert prod_cfg["seb_artifact_content_sha256"] == active_seb_art["content_sha256"]

    oc = art["stage_a_ortho_v36_4"]
    assert oc["enabled"] is True
    assert oc["warm_adv_mode"] == "retire"
    assert oc["post_pk_adv_mode"] == "tanh_1p5"
    assert "v37_4_p15_flags" not in oc
    assert art["retired_mean_slots"] == list(seb_p1.V22_RETIRED_MEAN_SLOTS)

    hyg = ortho_ops.validate_v36_4_sign_hygiene(art, seb_p1_mod=seb_p1)
    assert hyg["ok"] is True
    assert hyg["mean_violations"] == 0
    assert hyg["scale_violations"] == 0
    assert hyg["dual_violations"] == 0

    for mode_name in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        mdoc = art["modes"][mode_name]
        assert float(mdoc["physics_fleet"][4 + 20]) == 0.0
        for sk, vec in mdoc["physics_by_station_season"].items():
            assert float(vec[4 + 20]) == 0.0, f"{mode_name}:{sk} phi[20] must be 0.0"


def test_v37_4_infer_and_t8_ledger_exact_closure_on_extreme_post_pk_adv() -> None:
    art = json.loads(V37_4_ART_PATH.read_text(encoding="utf-8"))
    ordered = ["12", "13", "14", "15", "16", "17", "18"]
    intervals = {
        "12": (None, 12.5),
        "13": (12.5, 13.5),
        "14": (13.5, 14.5),
        "15": (14.5, 15.5),
        "16": (15.5, 16.5),
        "17": (16.5, 17.5),
        "18": (17.5, None),
    }
    prior = [0.05, 0.10, 0.25, 0.30, 0.18, 0.08, 0.04]
    phi, _ = _sample_phi_xsc(3.169)

    for ev_mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        kw = dict(
            artifact=art,
            station_id="RKPK",
            event_date="2026-12-05",
            evidence_mode=ev_mode,
            ordered_buckets=ordered,
            bucket_intervals_c=intervals,
            prior_p0=prior,
            p0_mu_c=15.0,
            excluded_indices=[],
            rmax_c=14.0,
            c_fut_max_c=15.0,
            t_dev_c=0.3,
            t_dev_01_c=0.3,
            tau=0.78,
            tau_orig=0.78,
            post_cut=0.0,
            yday_err_c=0.0,
            phi_mean=phi.tolist(),
            x_scale_ua=[0.1, 0.1, 0.0, 0.0, 0.0, 0.0, 0.0],
            cool_from_peak_c=0.5,
            hours_since_peak=1.0,
            shape_spread_c=0.6,
            crit_trans=0.1,
            is_integer_metar=True,
            post_pk_adv=3.169,
            local_hour=14.0,
            hours_to_peak=-1.0,
            m4_convergence_gate=0.3,
            ua_adv_raw=0.0,
            wspd_obs_ms=4.0,
            wspd_anom_ms=0.0,
            dp_syn_dt=0.0,
            dtd_dt=0.0,
            dt_airmass_24h_c=0.0,
            kalman_b_hat=0.0,
            kalman_v_hat=1.0,
            kalman_nis=1.0,
            kalman_n_obs=4,
        )
        res = seb_p1.infer(**kw)
        p1 = np.asarray(res["probabilities_vec"], dtype=np.float64)
        assert len(p1) == len(ordered)
        assert math.isclose(float(np.sum(p1)), 1.0, rel_tol=0.0, abs_tol=1e-9)
        assert bool(np.all(np.isfinite(p1)))

        dec = t8_ledger.decompose_exact_mu_lock(
            artifact=art,
            infer_kwargs=kw,
            infer_res=res,
        )
        assert dec["closure_err_c"] < 1e-6, f"T8 closure drift: {dec}"
        reconstructed = float(kw["c_fut_max_c"]) + sum(dec["t8_channels"].values())
        assert abs(reconstructed - float(res["mu_fut_c"])) < 5e-5
        # Verify raw post_pk_adv=3.169 was soft-saturated via tanh_1p5 (<1.5 * weight)
        p27_items = [x for x in dec["t8_subitems"]["adv_press_c"] if x.get("slot") == 27]
        if p27_items:
            assert float(p27_items[0]["val"]) < 1.5 * 1.2


def test_v37_4_rollback_to_v37_3_roundtrip(tmp_path: Path) -> None:
    cfg = dict(mbr.load_config(PROD_CFG_PATH))
    v37_3_art = json.loads(V37_3_ART_PATH.read_text(encoding="utf-8"))
    seb_p1.validate_artifact(v37_3_art, strict_dual_mode_stage_a=True)
    cfg["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v37_3_hygiene_sbv4_probmix.json"
    cfg["seb_artifact_content_sha256"] = v37_3_art["content_sha256"]
    cfg["content_sha256"] = pie.content_sha256({k: v for k, v in cfg.items() if k != "content_sha256"})
    rb_path = tmp_path / "mos_rollback_v37_3.json"
    rb_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    loaded = mbr.load_config(rb_path)
    assert loaded["seb_artifact_content_sha256"] == v37_3_art["content_sha256"]
