"""Pre-cutover Regression & Hot-Upgrade Safety Suite for Stage-A v36.7 (`V36_7_C3_JOINT_XSC5A_RET4_RET6` -> `p0_seb_bayes_v36_7_c3_joint_xsc5a_ret4_ret6_probmix_sbv2.json`)."""
from __future__ import annotations

from contextlib import contextmanager
import ast
import copy
import importlib.util
import json
from pathlib import Path
import sys

import numpy as np
import pytest

ROOT = Path('/Users/xiong/weather_ssd')
STAGED_DIR = Path('/Users/xiong/weather_ssd/scratch/v36_7_full_spectrum_xray/staged_hot_upgrade')
IS_LIVE_DEPLOYED = (Path(__file__).resolve().parent == ROOT / "tests")
ACTIVE_BASE = ROOT if IS_LIVE_DEPLOYED else STAGED_DIR
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import seb_bayes_p1 as orig_seb_p1
from bayes_basket_target import stage_a_v36_4_ortho_operators as orig_ortho_ops
from bayes_basket_target.physical_increment_evidence import sealed, verify
import tests.test_v34_ast_magic_whitelist as ast_mod

V36_6_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36_6_obs_mirror20_cold21_probmix_sbv2.json"
V36_7_ART = ACTIVE_BASE / "config" / "artifacts" / 'p0_seb_bayes_v36_7_c3_joint_xsc5a_ret4_ret6_probmix_sbv2.json'
MOS_CFG_PATH = (
    ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
    if IS_LIVE_DEPLOYED
    else STAGED_DIR / "config" / "trading" / "mos_bayes_production_v1.json.next"
)
SEB_P1_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "seb_bayes_p1.py"
SCALE_DEV_MODE = 'abs_dev'
FOEHN_MODE = 'retire'
RAIN_MODE = 'retire'


@contextmanager
def _staged_modules_ctx():
    if IS_LIVE_DEPLOYED:
        yield orig_ortho_ops, orig_seb_p1
        return

    import bayes_basket_target

    prev_op = sys.modules.get("bayes_basket_target.stage_a_v36_4_ortho_operators")
    prev_attr = getattr(bayes_basket_target, "stage_a_v36_4_ortho_operators", None)
    try:
        op_spec = importlib.util.spec_from_file_location(
            "bayes_basket_target.stage_a_v36_4_ortho_operators",
            STAGED_DIR / "bayes_basket_target" / "stage_a_v36_4_ortho_operators.py",
        )
        op_mod = importlib.util.module_from_spec(op_spec)
        sys.modules[op_spec.name] = op_mod
        op_spec.loader.exec_module(op_mod)
        setattr(bayes_basket_target, "stage_a_v36_4_ortho_operators", op_mod)

        seb_spec = importlib.util.spec_from_file_location(
            "_staged_seb_bayes_p1_v36_7_test",
            STAGED_DIR / "bayes_basket_target" / "seb_bayes_p1.py",
        )
        seb_mod = importlib.util.module_from_spec(seb_spec)
        seb_mod.__package__ = "bayes_basket_target"
        sys.modules[seb_spec.name] = seb_mod
        seb_spec.loader.exec_module(seb_mod)
        yield op_mod, seb_mod
    finally:
        if prev_op is not None:
            sys.modules["bayes_basket_target.stage_a_v36_4_ortho_operators"] = prev_op
        else:
            sys.modules.pop("bayes_basket_target.stage_a_v36_4_ortho_operators", None)
        if prev_attr is not None:
            setattr(bayes_basket_target, "stage_a_v36_4_ortho_operators", prev_attr)


def _sample_infer_kwargs(
    art,
    *,
    ev_mode="FULL_SAT",
    t_dev=-1.5,
    ua_adv_raw=-0.8,
    phi4=0.35,
    phi6=0.40,
    phi20=0.45,
    tau=0.45,
    cool_from_peak_c=0.3,
    hours_since_peak=0.2,
):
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
    phi[0], phi[4], phi[6], phi[7], phi[11] = 0.20, phi4, phi6, 0.15, 0.20
    phi[12], phi[16], phi[18], phi[20] = 0.35, 0.15, 0.10, phi20
    xsc_ua = [0.20, 0.10, 0.0, 0.25, 0.10, 0.0, 0.0]
    return dict(
        artifact=art,
        station_id="ZUCK",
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
        cool_from_peak_c=cool_from_peak_c,
        hours_since_peak=hours_since_peak,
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


def test_live_v36_6_coexisting_bit_exact_passthrough() -> None:
    import bayes_basket_target

    v36_6 = json.loads(V36_6_PATH.read_text(encoding="utf-8"))
    cases = [
        (ev_mode, td_v, ua_v)
        for ev_mode in ("FULL_SAT", "METAR_ONLY_NO_SAT")
        for td_v, ua_v in ((-1.4, -0.9), (+1.4, +0.9))
    ]
    # Compute true untouched live baseline BEFORE loading staged modules into sys.modules
    sys.modules["bayes_basket_target.stage_a_v36_4_ortho_operators"] = orig_ortho_ops
    setattr(bayes_basket_target, "stage_a_v36_4_ortho_operators", orig_ortho_ops)
    orig_out = {}
    for case in cases:
        ev_mode, td_v, ua_v = case
        kw = _sample_infer_kwargs(v36_6, ev_mode=ev_mode, t_dev=td_v, ua_adv_raw=ua_v)
        orig_out[case] = orig_seb_p1.infer(**kw)

    with _staged_modules_ctx() as (_op, staged_seb):
        staged_seb.validate_artifact(v36_6, expected_sha256=v36_6["content_sha256"], strict_dual_mode_stage_a=True)
        for case in cases:
            ev_mode, td_v, ua_v = case
            kw = _sample_infer_kwargs(v36_6, ev_mode=ev_mode, t_dev=td_v, ua_adv_raw=ua_v)
            r_orig = orig_out[case]
            r_stg = staged_seb.infer(**kw)
            verify(r_stg, staged_seb.INFERENCE_SCHEMA)
            assert float(np.max(np.abs(np.array(r_orig["probabilities_vec"]) - np.array(r_stg["probabilities_vec"])))) == 0.0
            assert r_orig["mu_fut_c"] == r_stg["mu_fut_c"]
            assert r_orig["sigma_fut_c"] == r_stg["sigma_fut_c"]


def test_v36_7_validation_and_fail_closed_sign_gates() -> None:
    cand = json.loads(V36_7_ART.read_text(encoding="utf-8"))
    with _staged_modules_ctx() as (op_mod, staged_seb):
        staged_seb.validate_artifact(cand, expected_sha256=cand["content_sha256"], strict_dual_mode_stage_a=True)
        hyg = op_mod.validate_v36_4_sign_hygiene(cand, seb_p1_mod=staged_seb)
        assert hyg["ok"] and hyg["mean_violations"] == 0 and hyg["scale_violations"] == 0 and hyg["dual_violations"] == 0

        for sl, bad_val in ((10, +0.05), (14, -0.05), (20, -0.05), (21, +0.05)):
            bad = copy.deepcopy(cand)
            bad["modes"]["FULL_SAT"]["physics_fleet"][4 + sl] = bad_val
            bad = staged_seb._seal(bad)
            with pytest.raises(staged_seb.ContractError, match="sign_violation"):
                staged_seb.validate_artifact(bad)

        if SCALE_DEV_MODE in ("cold_dev", "abs_dev"):
            bad_sc = copy.deepcopy(cand)
            bad_sc["modes"]["FULL_SAT"]["physics_fleet"][33 + 5] = -0.05
            bad_sc = staged_seb._seal(bad_sc)
            with pytest.raises(staged_seb.ContractError, match="sign_violation"):
                staged_seb.validate_artifact(bad_sc)

        if FOEHN_MODE == "retire":
            bad_f = copy.deepcopy(cand)
            bad_f["modes"]["FULL_SAT"]["physics_fleet"][4 + 6] = +0.05
            bad_f = staged_seb._seal(bad_f)
            with pytest.raises(staged_seb.ContractError, match="sign_violation"):
                staged_seb.validate_artifact(bad_f)

        if RAIN_MODE == "retire":
            bad_r = copy.deepcopy(cand)
            bad_r["modes"]["FULL_SAT"]["physics_fleet"][4 + 4] = -0.05
            bad_r = staged_seb._seal(bad_r)
            with pytest.raises(staged_seb.ContractError, match="sign_violation"):
                staged_seb.validate_artifact(bad_r)


def test_v36_7_physics_zero_point_and_monotonic_behavior() -> None:
    cand = json.loads(V36_7_ART.read_text(encoding="utf-8"))
    with _staged_modules_ctx() as (op_mod, staged_seb):
        if SCALE_DEV_MODE == "cold_dev":
            cand_leg = copy.deepcopy(cand)
            cand_leg["stage_a_ortho_v36_4"]["scale_dev_mode"] = "legacy"
            # Warm surface (t_dev >= 0): cold_dev zero-point strictly inactive
            r_w1 = staged_seb.infer(**_sample_infer_kwargs(cand, t_dev=+1.5, ua_adv_raw=+0.5))
            r_w0 = staged_seb.infer(**_sample_infer_kwargs(cand_leg, t_dev=+1.5, ua_adv_raw=+0.5))
            assert abs(r_w1["sigma_fut_c"] - r_w0["sigma_fut_c"]) < 1e-12
            # Cold departure (t_dev < 0): sigma_fut_c >= legacy
            r_c1 = staged_seb.infer(**_sample_infer_kwargs(cand, t_dev=-2.5, ua_adv_raw=-0.5))
            r_c0 = staged_seb.infer(**_sample_infer_kwargs(cand_leg, t_dev=-2.5, ua_adv_raw=-0.5))
            assert r_c1["sigma_fut_c"] >= r_c0["sigma_fut_c"] - 1e-12
            verify(r_c1, staged_seb.INFERENCE_SCHEMA)
        elif SCALE_DEV_MODE == "abs_dev":
            cand_leg = copy.deepcopy(cand)
            cand_leg["stage_a_ortho_v36_4"]["scale_dev_mode"] = "legacy"
            # Zero-point (t_dev == 0 & cool_from_peak_c == 0 -> t_dev_eff == 0.0): abs_dev strictly inactive
            r_z1 = staged_seb.infer(**_sample_infer_kwargs(cand, t_dev=0.0, ua_adv_raw=0.0, cool_from_peak_c=0.0, hours_since_peak=0.0))
            r_z0 = staged_seb.infer(**_sample_infer_kwargs(cand_leg, t_dev=0.0, ua_adv_raw=0.0, cool_from_peak_c=0.0, hours_since_peak=0.0))
            assert abs(r_z1["sigma_fut_c"] - r_z0["sigma_fut_c"]) < 1e-12
            # Symmetric cold & warm departures: sigma_fut_c >= legacy
            for td_chk, ua_chk in ((-2.5, -0.5), (+2.5, +0.5)):
                r_a1 = staged_seb.infer(**_sample_infer_kwargs(cand, t_dev=td_chk, ua_adv_raw=ua_chk))
                r_a0 = staged_seb.infer(**_sample_infer_kwargs(cand_leg, t_dev=td_chk, ua_adv_raw=ua_chk))
                assert r_a1["sigma_fut_c"] >= r_a0["sigma_fut_c"] - 1e-12
                verify(r_a1, staged_seb.INFERENCE_SCHEMA)

        if RAIN_MODE == "retire":
            # Verify phi[4] retirement happens AFTER phi[14] convective rebound reads rain_unit
            phi_in = np.zeros(29, dtype=np.float64)
            phi_in[0], phi_in[4], phi_in[7], phi_in[11], phi_in[12] = 0.25, 0.40, 0.20, 0.25, 0.35
            xsc_in = np.zeros(15, dtype=np.float64)
            p_ret, _ = op_mod.apply_v36_4_ortho_scalar(
                phi_in, xsc_in, tau_orig=0.35, rem=0.65, metar_only=False,
                cfg=cand["stage_a_ortho_v36_4"], t_dev_eff=-1.0, ua_adv_raw=-0.3,
            )
            cfg_leg_rain = dict(cand["stage_a_ortho_v36_4"], rain_mode="legacy")
            p_leg, _ = op_mod.apply_v36_4_ortho_scalar(
                phi_in, xsc_in, tau_orig=0.35, rem=0.65, metar_only=False,
                cfg=cfg_leg_rain, t_dev_eff=-1.0, ua_adv_raw=-0.3,
            )
            assert p_ret[4] == 0.0
            assert abs(float(p_ret[14]) - float(p_leg[14])) == 0.0 and float(p_ret[14]) > 0.0


def test_staged_seb_p1_passes_v34_ast_magic_whitelist() -> None:
    tree = ast.parse(SEB_P1_TARGET_PATH.read_text(encoding="utf-8"), filename=str(SEB_P1_TARGET_PATH))
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for fn in ast_mod.V34_SEB_P1_FUNCTIONS:
        rep = ast_mod.audit_ast_subtree(funcs[fn], fn)
        assert rep["passed"], rep


def test_staged_mos_production_config_and_rollback_roundtrip(tmp_path: Path) -> None:
    cfg = mbr.load_config(MOS_CFG_PATH)
    cand = json.loads(V36_7_ART.read_text(encoding="utf-8"))
    if IS_LIVE_DEPLOYED:
        assert cfg["seb_artifact_path"] in {
            "config/artifacts/p0_seb_bayes_v36_7_c3_joint_xsc5a_ret4_ret6_probmix_sbv2.json",
            "config/artifacts/p0_seb_bayes_v36_8_f4_joint_3chan_ta_probmix_sbv2.json",
            "config/artifacts/p0_seb_bayes_v36_8_f4_sbv3_sb4_probmix.json",
            "config/artifacts/p0_seb_bayes_v37_0_a5_joint_winners_sbv3_sb4_probmix.json",
            "config/artifacts/p0_seb_bayes_v37_1_cloud_coldpool_sbv3_sb4_probmix.json",
            "config/artifacts/p0_seb_bayes_v37_2_peakbrake_fast4nwp_sbv3_sb4_probmix.json",
            "config/artifacts/p0_seb_bayes_v37_3_hygiene_sbv4_probmix.json",
        }
        assert len(str(cfg["seb_artifact_content_sha256"])) == 64
    else:
        assert cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v36_7_c3_joint_xsc5a_ret4_ret6_probmix_sbv2.json"
        assert cfg["seb_artifact_content_sha256"] == str(cand["content_sha256"])

    v36_6 = json.loads(V36_6_PATH.read_text(encoding="utf-8"))
    rb_doc = {k: v for k, v in cfg.items() if k != "content_sha256"}
    rb_doc["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v36_6_obs_mirror20_cold21_probmix_sbv2.json"
    rb_doc["seb_artifact_content_sha256"] = str(v36_6["content_sha256"])
    tmp_cfg = tmp_path / "mos_bayes_production_v1.json"
    tmp_cfg.write_text(json.dumps(sealed(rb_doc), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_rb = mbr.load_config(tmp_cfg)
    assert loaded_rb["seb_artifact_content_sha256"] == str(v36_6["content_sha256"])
