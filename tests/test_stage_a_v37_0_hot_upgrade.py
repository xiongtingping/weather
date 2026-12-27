"""Pre-cutover & Production Regression Suite for Stage-A v37.0 (`A5_JOINT_WINNERS` -> `p0_seb_bayes_v37_0_a5_joint_winners_sbv3_sb4_probmix.json`)."""
from __future__ import annotations

import ast
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import types

import numpy as np
import pytest

ROOT = Path('/Users/xiong/weather_ssd')
STAGED_DIR = Path('/Users/xiong/weather_ssd/scratch/v37_0_inner_bleed_cleanup_arena/staged_hot_upgrade')
IS_LIVE_DEPLOYED = (Path(__file__).resolve().parent == ROOT / "tests")
ACTIVE_BASE = ROOT if IS_LIVE_DEPLOYED else STAGED_DIR
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bayes_basket_target
from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import seb_bayes_p1 as orig_seb_p1
from bayes_basket_target import seb_t8_ledger as orig_t8
from bayes_basket_target import stage_a_v36_2_soft_season as SS
from bayes_basket_target import stage_a_v36_4_ortho_operators as orig_ortho
from bayes_basket_target.physical_increment_evidence import sealed, verify
import tests.test_v34_ast_magic_whitelist as ast_mod

LIVE_BASE_ART = ROOT / "config" / "artifacts" / 'p0_seb_bayes_v36_8_f4_sbv3_sb4_probmix.json'
CAND_ART = ACTIVE_BASE / "config" / "artifacts" / 'p0_seb_bayes_v37_0_a5_joint_winners_sbv3_sb4_probmix.json'
MOS_CFG_PATH = (
    ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
    if IS_LIVE_DEPLOYED
    else STAGED_DIR / "config" / "trading" / "mos_bayes_production_v1.json.next"
)
ORTHO_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "stage_a_v36_4_ortho_operators.py"
SEB_P1_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "seb_bayes_p1.py"
T8_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "seb_t8_ledger.py"


@contextmanager
def _staged_ctx():
    if IS_LIVE_DEPLOYED:
        yield orig_seb_p1, orig_ortho, orig_t8
        return
    prev_ortho = sys.modules.get("bayes_basket_target.stage_a_v36_4_ortho_operators")
    prev_seb = sys.modules.get("bayes_basket_target.seb_bayes_p1")
    prev_t8 = sys.modules.get("bayes_basket_target.seb_t8_ledger")
    prev_ss_seb = SS.seb_p1
    try:
        o_mod = types.ModuleType("bayes_basket_target.stage_a_v36_4_ortho_operators")
        o_mod.__file__ = str(ORTHO_TARGET_PATH); o_mod.__package__ = "bayes_basket_target"
        exec(compile(ORTHO_TARGET_PATH.read_text(encoding="utf-8"), str(ORTHO_TARGET_PATH), "exec"), o_mod.__dict__)
        sys.modules["bayes_basket_target.stage_a_v36_4_ortho_operators"] = o_mod
        setattr(bayes_basket_target, "stage_a_v36_4_ortho_operators", o_mod)

        p_mod = types.ModuleType("bayes_basket_target.seb_bayes_p1")
        p_mod.__file__ = str(SEB_P1_TARGET_PATH); p_mod.__package__ = "bayes_basket_target"
        exec(compile(SEB_P1_TARGET_PATH.read_text(encoding="utf-8"), str(SEB_P1_TARGET_PATH), "exec"), p_mod.__dict__)
        sys.modules["bayes_basket_target.seb_bayes_p1"] = p_mod
        setattr(bayes_basket_target, "seb_bayes_p1", p_mod)
        SS.seb_p1 = p_mod; SS._INFER_PARAM_NAMES = None

        t_mod = types.ModuleType("bayes_basket_target.seb_t8_ledger")
        t_mod.__file__ = str(T8_TARGET_PATH); t_mod.__package__ = "bayes_basket_target"
        exec(compile(T8_TARGET_PATH.read_text(encoding="utf-8"), str(T8_TARGET_PATH), "exec"), t_mod.__dict__)
        sys.modules["bayes_basket_target.seb_t8_ledger"] = t_mod
        setattr(bayes_basket_target, "seb_t8_ledger", t_mod)
        yield p_mod, o_mod, t_mod
    finally:
        if prev_ortho is not None:
            sys.modules["bayes_basket_target.stage_a_v36_4_ortho_operators"] = prev_ortho
            setattr(bayes_basket_target, "stage_a_v36_4_ortho_operators", prev_ortho)
        if prev_seb is not None:
            sys.modules["bayes_basket_target.seb_bayes_p1"] = prev_seb
            setattr(bayes_basket_target, "seb_bayes_p1", prev_seb)
        if prev_t8 is not None:
            sys.modules["bayes_basket_target.seb_t8_ledger"] = prev_t8
            setattr(bayes_basket_target, "seb_t8_ledger", prev_t8)
        SS.seb_p1 = prev_ss_seb; SS._INFER_PARAM_NAMES = None


def _sample_kw(art, *, ev_mode="FULL_SAT", is_int=True):
    ord_b = ["<=17C", "18C", "19C", "20C", "21C", ">=22C"]
    ivd = {"<=17C": [None, 17.5], "18C": [17.5, 18.5], "19C": [18.5, 19.5], "20C": [19.5, 20.5], "21C": [20.5, 21.5], ">=22C": [21.5, None]}
    p0 = [0.05, 0.15, 0.30, 0.30, 0.15, 0.05]
    phi = [0.0] * 29
    phi[0], phi[3], phi[7], phi[11], phi[12], phi[16], phi[18], phi[20] = 0.20, 0.35, 0.40, 0.20, 0.35, 0.15, 0.25, 0.45
    xsc_ua = [0.35, 0.10, 0.0, 0.25, 0.10, 0.0, 0.0]
    return dict(
        artifact=art, station_id="ZUCK", event_date="2026-12-25", evidence_mode=ev_mode,
        ordered_buckets=ord_b, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=19.5, excluded_indices=[0],
        is_integer_metar=is_int, tau=0.45, tau_orig=0.45, post_cut=0.0, c_fut_max_c=19.5,
        t_dev_c=-1.2, rmax_c=17.5, cool_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.1,
        shape_spread_c=0.6, crit_trans=0.0, phi_mean=phi, x_scale_ua=xsc_ua, local_hour=13.5,
        hours_to_peak=1.0, m4_convergence_gate=0.2, ua_adv_raw=-0.6, wspd_anom_ms=-2.0,
        dp_syn_dt=-0.8, dtd_dt=+0.9, solar_elev_deg=38.0,
    )


def test_zero_tls_and_fail_closed_subdeg() -> None:
    src = ORTHO_TARGET_PATH.read_text(encoding="utf-8")
    assert "_TLS" not in src and "threading.local" not in src
    with _staged_ctx() as (_p, o_mod, _t):
        with pytest.raises(ValueError, match="is_integer_metar"):
            o_mod.apply_v36_4_ortho_scalar(
                np.zeros(29), np.zeros(15), tau_orig=0.4, rem=0.6, metar_only=False,
                cfg={"phi7_mode": "subdeg_only", "cap_lock_enabled": False},
                is_integer_metar=None,
            )


def test_live_v36_8_sb4_coexisting_bit_exact_zero_drift() -> None:
    base = json.loads(LIVE_BASE_ART.read_text(encoding="utf-8"))
    orig_outs = {m: orig_seb_p1.infer(**_sample_kw(base, ev_mode=m)) for m in ("FULL_SAT", "METAR_ONLY_NO_SAT")}
    with _staged_ctx() as (p_mod, _o, _t):
        p_mod.validate_artifact(base, expected_sha256=base["content_sha256"], strict_dual_mode_stage_a=True)
        for m, r_o in orig_outs.items():
            r_s = p_mod.infer(**_sample_kw(base, ev_mode=m))
            verify(r_s, p_mod.INFERENCE_SCHEMA)
            assert float(np.max(np.abs(np.asarray(r_o["probabilities_vec"]) - np.asarray(r_s["probabilities_vec"])))) == 0.0
            assert float(np.max(np.abs(np.asarray(r_o["canonical_pseb_vec"]) - np.asarray(r_s["canonical_pseb_vec"])))) == 0.0


def test_v37_0_champion_hygiene_t8_closure_and_phi3_phi7_semantics() -> None:
    cand = json.loads(CAND_ART.read_text(encoding="utf-8"))
    with _staged_ctx() as (p_mod, o_mod, t_mod):
        p_mod.validate_artifact(cand, expected_sha256=cand["content_sha256"], strict_dual_mode_stage_a=True)
        sv = o_mod.validate_v36_4_sign_hygiene(cand, seb_p1_mod=p_mod)
        assert sv["ok"], sv
        for ev_m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            for is_int in (True, False):
                kw = _sample_kw(cand, ev_mode=ev_m, is_int=is_int)
                res = p_mod.infer(**kw)
                verify(res, p_mod.INFERENCE_SCHEMA)
                dec = t_mod.decompose_exact_mu_lock(artifact=cand, infer_kwargs=kw, infer_res=res)
                assert dec["closure_err_c"] < 1e-5, dec
        # Verify METAR_ONLY rescues phi[3] while still zeroing [0,1,2,4], and subdeg_only zeros phi[7] iff is_int=True
        cfg = cand["stage_a_ortho_v36_4"]
        p_in = np.zeros(29); p_in[0] = 0.5; p_in[3] = 0.4; p_in[7] = 0.6
        p_mo_int, _ = o_mod.apply_v36_4_ortho_scalar(p_in, np.zeros(15), tau_orig=0.4, rem=0.6, metar_only=True, cfg=cfg, t_dev_eff=-0.5, ua_adv_raw=0.0, is_integer_metar=True)
        p_mo_sub, _ = o_mod.apply_v36_4_ortho_scalar(p_in, np.zeros(15), tau_orig=0.4, rem=0.6, metar_only=True, cfg=cfg, t_dev_eff=-0.5, ua_adv_raw=0.0, is_integer_metar=False)
        assert p_mo_int[0] == 0.0 and p_mo_int[3] == pytest.approx(0.4) and p_mo_int[7] == 0.0
        assert p_mo_sub[3] == pytest.approx(0.4) and p_mo_sub[7] == pytest.approx(0.6)


def test_staged_seb_p1_passes_ast_magic_whitelist() -> None:
    tree = ast.parse(SEB_P1_TARGET_PATH.read_text(encoding="utf-8"), filename=str(SEB_P1_TARGET_PATH))
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for fn in ast_mod.V34_SEB_P1_FUNCTIONS:
        rep = ast_mod.audit_ast_subtree(funcs[fn], fn)
        assert rep["passed"], rep


def test_staged_mos_config_and_rollback_to_v36_8_sb4_roundtrip(tmp_path: Path) -> None:
    cfg = mbr.load_config(MOS_CFG_PATH)
    cand = json.loads(CAND_ART.read_text(encoding="utf-8"))
    assert cfg["seb_artifact_path"] in {
        "config/artifacts/p0_seb_bayes_v37_0_a5_joint_winners_sbv3_sb4_probmix.json",
        "config/artifacts/p0_seb_bayes_v37_1_cloud_coldpool_sbv3_sb4_probmix.json",
        "config/artifacts/p0_seb_bayes_v37_2_peakbrake_fast4nwp_sbv3_sb4_probmix.json",
        "config/artifacts/p0_seb_bayes_v37_3_hygiene_sbv4_probmix.json",
    }
    if cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v37_0_a5_joint_winners_sbv3_sb4_probmix.json":
        assert cfg["seb_artifact_content_sha256"] == str(cand["content_sha256"])
    else:
        assert len(str(cfg["seb_artifact_content_sha256"])) == 64

    base = json.loads(LIVE_BASE_ART.read_text(encoding="utf-8"))
    rb_doc = {k: v for k, v in cfg.items() if k != "content_sha256"}
    rb_doc["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v36_8_f4_sbv3_sb4_probmix.json"
    rb_doc["seb_artifact_content_sha256"] = str(base["content_sha256"])
    tmp_cfg = tmp_path / "mos_bayes_production_v1.json"
    tmp_cfg.write_text(json.dumps(sealed(rb_doc), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_rb = mbr.load_config(tmp_cfg)
    assert loaded_rb["seb_artifact_content_sha256"] == str(base["content_sha256"])
