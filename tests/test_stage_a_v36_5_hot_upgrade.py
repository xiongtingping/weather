"""Production regression & hot-upgrade safety suite for Stage-A v36.5 (`phi[21]` obs-confirmed cold adv `TIER_A`)."""
from __future__ import annotations

import ast
import copy
import json
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import stage_a_v36_4_ortho_operators as ortho_ops
from bayes_basket_target.physical_increment_evidence import sealed, verify
import tests.test_v34_ast_magic_whitelist as ast_mod

ROOT = Path(__file__).resolve().parents[1]
V36_4B_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36_4b_rebound_caplock_probmix_sbv2.json"
V36_5_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36_5_coldadv_rebound_caplock_probmix_sbv2.json"
PROD_CFG_PATH = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"


def _sample_infer_kwargs(
    art: dict,
    *,
    ev_mode: str = "FULL_SAT",
    t_dev: float = -1.2,
    ua_adv_raw: float | None = -0.8,
    tau: float = 0.45,
) -> dict:
    ord_b = ["<=17C", "18C", "19C", "20C", "21C", ">=22C"]
    ivd = {
        "<=17C": [None, 17.5],
        "18C": [17.5, 18.5],
        "19C": [18.5, 19.5],
        "20C": [19.5, 20.5],
        "21C": [20.5, 21.5],
        ">=22C": [21.5, None],
    }
    p0 = [0.05, 0.15, 0.30, 0.30, 0.15, 0.05]
    phi = [0.0] * 29
    phi[16], phi[18], phi[20] = 0.25, 0.15, -0.35
    xsc_ua = [0.25, 0.10, 0.0, 0.25, 0.10, 0.0, 0.0]
    return dict(
        artifact=art,
        station_id="ZGGG",
        event_date="2026-12-25",
        evidence_mode=ev_mode,
        ordered_buckets=ord_b,
        bucket_intervals_c=ivd,
        prior_p0=p0,
        p0_mu_c=19.5,
        excluded_indices=[0],
        is_integer_metar=True,
        tau=tau,
        tau_orig=tau,
        post_cut=0.0,
        c_fut_max_c=19.5,
        t_dev_c=t_dev,
        rmax_c=17.5,
        cool_from_peak_c=0.4,
        hours_since_peak=0.3,
        yday_err_c=0.1,
        shape_spread_c=0.6,
        crit_trans=0.0,
        phi_mean=phi,
        x_scale_ua=xsc_ua,
        local_hour=13.5,
        hours_to_peak=1.0,
        m4_convergence_gate=0.2,
        ua_adv_raw=ua_adv_raw,
        solar_elev_deg=38.0,
    )


def test_v36_5_artifact_and_production_config_live_load() -> None:
    cfg = mbr.load_config(PROD_CFG_PATH)
    cand = json.loads(V36_5_PATH.read_text(encoding="utf-8"))
    assert cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v36_5_coldadv_rebound_caplock_probmix_sbv2.json"
    assert cfg["seb_artifact_content_sha256"] == str(cand["content_sha256"])

    val = mbr._load_cached_seb_artifact(V36_5_PATH, expected_sha256=cfg["seb_artifact_content_sha256"])
    assert val["artifact_version"] == "p0_seb_bayes_v36_5_coldadv_rebound_caplock_probmix_sbv2"
    assert val["stage_a_ortho_v36_4"]["cold_adv_enabled"] is True
    hyg = ortho_ops.validate_v36_4_sign_hygiene(val, seb_p1_mod=seb_p1)
    assert hyg["ok"] and hyg["mean_violations"] == 0 and hyg["scale_violations"] == 0 and hyg["dual_violations"] == 0


def test_v36_4b_coexisting_passthrough_and_rollback_roundtrip(tmp_path: Path) -> None:
    v36_4b = json.loads(V36_4B_PATH.read_text(encoding="utf-8"))
    seb_p1.validate_artifact(v36_4b, expected_sha256=v36_4b["content_sha256"], strict_dual_mode_stage_a=True)
    for ev_mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        r = seb_p1.infer(**_sample_infer_kwargs(v36_4b, ev_mode=ev_mode, t_dev=-1.2, ua_adv_raw=-0.9))
        verify(r, seb_p1.INFERENCE_SCHEMA)
        assert abs(sum(r["probabilities_vec"]) - 1.0) < 1e-6

    live_doc = json.loads(PROD_CFG_PATH.read_text(encoding="utf-8"))
    rb_doc = {k: v for k, v in live_doc.items() if k != "content_sha256"}
    rb_doc["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v36_4b_rebound_caplock_probmix_sbv2.json"
    rb_doc["seb_artifact_content_sha256"] = str(v36_4b["content_sha256"])
    tmp_cfg = tmp_path / "mos_bayes_production_v1.json"
    tmp_cfg.write_text(json.dumps(sealed(rb_doc), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_rb = mbr.load_config(tmp_cfg)
    val_rb = mbr._load_cached_seb_artifact(V36_4B_PATH, expected_sha256=loaded_rb["seb_artifact_content_sha256"])
    assert val_rb["content_sha256"] == v36_4b["content_sha256"]


def test_v36_5_fail_closed_sign_gates_and_guardrails() -> None:
    cand = json.loads(V36_5_PATH.read_text(encoding="utf-8"))
    seb_p1.validate_artifact(cand, expected_sha256=cand["content_sha256"], strict_dual_mode_stage_a=True)

    for sl, bad_val in ((10, +0.05), (14, -0.05), (21, +0.05)):
        bad = copy.deepcopy(cand)
        bad["modes"]["FULL_SAT"]["physics_fleet"][4 + sl] = bad_val
        bad = seb_p1._seal(bad)
        with pytest.raises(seb_p1.ContractError, match="sign_violation"):
            seb_p1.validate_artifact(bad)

    with pytest.raises(ValueError):
        ortho_ops.apply_v36_4_ortho_scalar(
            np.zeros(29), np.zeros(14), tau_orig=0.3, rem=0.7, metar_only=False,
            cfg={"enabled": True, "cold_adv_enabled": True},
            t_dev_eff=None, ua_adv_raw=-0.8,
        )
    with pytest.raises(ValueError):
        ortho_ops.apply_v36_4_ortho_scalar(
            np.zeros(29), np.zeros(14), tau_orig=0.3, rem=0.7, metar_only=False,
            cfg={"enabled": True, "cold_adv_enabled": True},
            t_dev_eff=-1.0, ua_adv_raw=float("nan"),
        )


def test_v36_5_cold_adv_zero_point_and_confirmed_downward_physics() -> None:
    cand = json.loads(V36_5_PATH.read_text(encoding="utf-8"))
    cand_off = copy.deepcopy(cand)
    cand_off["stage_a_ortho_v36_4"]["cold_adv_enabled"] = False

    # 1) Warm surface (t_dev >= 0), warm upper-air (ua_adv >= 0), or missing ua_adv -> exact zero shift!
    for td_v, ua_v in ((+0.5, -1.2), (-1.5, +0.8), (-1.5, None)):
        r_on = seb_p1.infer(**_sample_infer_kwargs(cand, t_dev=td_v, ua_adv_raw=ua_v))
        r_off = seb_p1.infer(**_sample_infer_kwargs(cand_off, t_dev=td_v, ua_adv_raw=ua_v))
        assert abs(r_on["mu_fut_c"] - r_off["mu_fut_c"]) < 1e-12
        assert abs(r_on["sigma_fut_c"] - r_off["sigma_fut_c"]) < 1e-12

    # 2) Obs-confirmed upper-air cold advection (ua_adv < 0 & t_dev < 0) -> strictly downward shift!
    r_cold = seb_p1.infer(**_sample_infer_kwargs(cand, t_dev=-1.5, ua_adv_raw=-1.2))
    r_base = seb_p1.infer(**_sample_infer_kwargs(cand_off, t_dev=-1.5, ua_adv_raw=-1.2))
    assert r_cold["mu_fut_c"] < r_base["mu_fut_c"]
    assert abs(sum(r_cold["probabilities_vec"]) - 1.0) < 1e-9


def test_live_seb_p1_passes_v34_ast_magic_whitelist() -> None:
    seb_path = ROOT / "bayes_basket_target" / "seb_bayes_p1.py"
    tree = ast.parse(seb_path.read_text(encoding="utf-8"), filename=str(seb_path))
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for fn in ast_mod.V34_SEB_P1_FUNCTIONS:
        rep = ast_mod.audit_ast_subtree(funcs[fn], fn)
        assert rep["passed"], rep
