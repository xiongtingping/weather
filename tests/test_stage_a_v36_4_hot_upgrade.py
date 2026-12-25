"""Production regression & hot-upgrade safety suite for Stage-A v36.4b (`phi[10]` cap-lock + `phi[14]` rebound `TIER_A`)."""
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
V36_3_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36_3_probmix_sbv2.json"
V36_4B_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36_4b_rebound_caplock_probmix_sbv2.json"
PROD_CFG_PATH = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"


def _sample_infer_kwargs(
    art: dict,
    *,
    ev_mode: str = "FULL_SAT",
    cool: float = 0.0,
    hrs: float = 0.0,
    phi0: float = 0.0,
    phi4: float = 0.0,
    phi7: float = 0.0,
    phi11: float = 0.0,
    phi12: float = 0.0,
    phi16: float = 0.0,
    phi18: float = 0.0,
    xsc8: float = 0.0,
    tau: float = 0.45,
    t_dev: float = -0.3,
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
    phi[0], phi[4], phi[7], phi[11], phi[12], phi[16], phi[18] = (
        phi0, phi4, phi7, phi11, phi12, phi16, phi18
    )
    xsc_ua = [xsc8, 0.10, 0.0, 0.25, 0.10, 0.0, 0.0]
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
        rmax_c=18.0,
        cool_from_peak_c=cool,
        hours_since_peak=hrs,
        yday_err_c=0.1,
        shape_spread_c=0.6,
        crit_trans=0.0,
        phi_mean=phi,
        x_scale_ua=xsc_ua,
        local_hour=13.5,
        hours_to_peak=1.0,
        m4_convergence_gate=0.2,
        solar_elev_deg=38.0,
    )


def test_v36_4b_artifact_and_production_config_live_load() -> None:
    cfg = mbr.load_config(PROD_CFG_PATH)
    cand = json.loads(V36_4B_PATH.read_text(encoding="utf-8"))
    assert cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v36_4b_rebound_caplock_probmix_sbv2.json"
    assert cfg["seb_artifact_content_sha256"] == str(cand["content_sha256"])

    val = mbr._load_cached_seb_artifact(V36_4B_PATH, expected_sha256=cfg["seb_artifact_content_sha256"])
    assert val["artifact_version"] == "p0_seb_bayes_v36_4b_rebound_caplock_probmix_sbv2"
    hyg = ortho_ops.validate_v36_4_sign_hygiene(val, seb_p1_mod=seb_p1)
    assert hyg["ok"] and hyg["mean_violations"] == 0 and hyg["scale_violations"] == 0 and hyg["dual_violations"] == 0


def test_v36_3_passthrough_and_rollback_roundtrip(tmp_path: Path) -> None:
    v36_3 = json.loads(V36_3_PATH.read_text(encoding="utf-8"))
    seb_p1.validate_artifact(v36_3, expected_sha256=v36_3["content_sha256"], strict_dual_mode_stage_a=True)
    for ev_mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        r = seb_p1.infer(**_sample_infer_kwargs(v36_3, ev_mode=ev_mode, cool=1.2, hrs=1.0, phi0=0.3, phi4=0.2, phi7=0.2, phi11=0.3, phi12=1.2))
        verify(r, seb_p1.INFERENCE_SCHEMA)
        assert abs(sum(r["probabilities_vec"]) - 1.0) < 1e-6

    # Rollback seal -> v36.3 roundtrip
    live_doc = json.loads(PROD_CFG_PATH.read_text(encoding="utf-8"))
    rb_doc = {k: v for k, v in live_doc.items() if k != "content_sha256"}
    rb_doc["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v36_3_probmix_sbv2.json"
    rb_doc["seb_artifact_content_sha256"] = str(v36_3["content_sha256"])
    tmp_cfg = tmp_path / "mos_bayes_production_v1.json"
    tmp_cfg.write_text(json.dumps(sealed(rb_doc), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_rb = mbr.load_config(tmp_cfg)
    val_rb = mbr._load_cached_seb_artifact(V36_3_PATH, expected_sha256=loaded_rb["seb_artifact_content_sha256"])
    assert val_rb["content_sha256"] == v36_3["content_sha256"]


def test_v36_4b_fail_closed_sign_gates_and_guardrails() -> None:
    cand = json.loads(V36_4B_PATH.read_text(encoding="utf-8"))
    seb_p1.validate_artifact(cand, expected_sha256=cand["content_sha256"], strict_dual_mode_stage_a=True)

    # 1) Violating phi[14] >= 0 must fail closed via sign gate
    bad_reb = copy.deepcopy(cand)
    bad_reb["modes"]["FULL_SAT"]["physics_fleet"][4 + 14] = -0.05
    bad_reb = seb_p1._seal(bad_reb)
    with pytest.raises(seb_p1.ContractError, match="sign_violation"):
        seb_p1.validate_artifact(bad_reb)

    # 2) Violating phi[10] <= 0 must fail closed via sign gate
    bad_cap = copy.deepcopy(cand)
    bad_cap["modes"]["FULL_SAT"]["physics_fleet"][4 + 10] = +0.05
    bad_cap = seb_p1._seal(bad_cap)
    with pytest.raises(seb_p1.ContractError, match="sign_violation"):
        seb_p1.validate_artifact(bad_cap)

    # 3) Missing t_dev_eff or unknown cap_lock_mode must fail closed
    with pytest.raises(ValueError):
        ortho_ops.apply_v36_4_ortho_scalar(
            np.zeros(29), np.zeros(14), tau_orig=0.3, rem=0.7, metar_only=False,
            cfg={"enabled": True, "cap_lock_enabled": True, "cap_lock_mode": "lid_lo_cold_noadv"},
            t_dev_eff=None,
        )
    with pytest.raises(ValueError):
        ortho_ops.apply_v36_4_ortho_scalar(
            np.zeros(29), np.zeros(14), tau_orig=0.3, rem=0.7, metar_only=False,
            cfg={"enabled": True, "cap_lock_enabled": True, "cap_lock_mode": "unknown_mode"},
            t_dev_eff=-1.0,
        )


def test_v36_4b_orthogonal_physics_regimes() -> None:
    cand = json.loads(V36_4B_PATH.read_text(encoding="utf-8"))
    cand_off = copy.deepcopy(cand)
    cand_off["stage_a_ortho_v36_4"]["rebound_enabled"] = False
    cand_off["stage_a_ortho_v36_4"]["cap_lock_enabled"] = False

    # 1) Dry deep-PBL morning: exact zero morning sigma inflation & zero shift
    kw_morn_on = _sample_infer_kwargs(cand, cool=0.0, hrs=0.0, phi0=0.25, phi4=0.0, phi7=0.15, phi11=0.1, phi12=0.0, phi16=0.0, phi18=0.0, xsc8=-0.5, tau=0.15)
    kw_morn_off = _sample_infer_kwargs(cand_off, cool=0.0, hrs=0.0, phi0=0.25, phi4=0.0, phi7=0.15, phi11=0.1, phi12=0.0, phi16=0.0, phi18=0.0, xsc8=-0.5, tau=0.15)
    r_on = seb_p1.infer(**kw_morn_on)
    r_off = seb_p1.infer(**kw_morn_off)
    assert abs(r_on["sigma_fut_c"] - r_off["sigma_fut_c"]) < 1e-12
    assert abs(r_on["mu_fut_c"] - r_off["mu_fut_c"]) < 1e-12

    # 2) Post-shower midday clearing: positive upward mu rebound
    kw_reb_on = _sample_infer_kwargs(cand, cool=1.5, hrs=0.8, phi0=0.35, phi4=0.25, phi7=0.30, phi11=0.35, phi12=1.5, tau=0.50)
    kw_reb_off = _sample_infer_kwargs(cand_off, cool=1.5, hrs=0.8, phi0=0.35, phi4=0.25, phi7=0.30, phi11=0.35, phi12=1.5, tau=0.50)
    rr_on = seb_p1.infer(**kw_reb_on)
    rr_off = seb_p1.infer(**kw_reb_off)
    assert rr_on["mu_fut_c"] > rr_off["mu_fut_c"]
    assert abs(sum(rr_on["probabilities_vec"]) - 1.0) < 1e-9

    # 3) Cold-pool low stratus under shallow inversion lid: downward cap-lock shift
    kw_cap_on = _sample_infer_kwargs(cand, cool=0.0, hrs=0.0, phi0=-0.1, phi4=0.0, phi7=0.0, phi11=0.0, phi12=0.0, phi16=0.6, phi18=0.5, xsc8=0.6, tau=0.35, t_dev=-1.5)
    kw_cap_off = _sample_infer_kwargs(cand_off, cool=0.0, hrs=0.0, phi0=-0.1, phi4=0.0, phi7=0.0, phi11=0.0, phi12=0.0, phi16=0.6, phi18=0.5, xsc8=0.6, tau=0.35, t_dev=-1.5)
    rc_on = seb_p1.infer(**kw_cap_on)
    rc_off = seb_p1.infer(**kw_cap_off)
    assert rc_on["mu_fut_c"] < rc_off["mu_fut_c"]
    assert abs(sum(rc_on["probabilities_vec"]) - 1.0) < 1e-9


def test_live_seb_p1_passes_v34_ast_magic_whitelist() -> None:
    seb_path = ROOT / "bayes_basket_target" / "seb_bayes_p1.py"
    tree = ast.parse(seb_path.read_text(encoding="utf-8"), filename=str(seb_path))
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for fn in ast_mod.V34_SEB_P1_FUNCTIONS:
        rep = ast_mod.audit_ast_subtree(funcs[fn], fn)
        assert rep["passed"], rep
