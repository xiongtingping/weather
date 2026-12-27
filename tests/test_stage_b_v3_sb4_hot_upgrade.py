"""Pre-cutover & Production Regression Suite for Stage-B v3 SB4 (`SB4_PRE1023_CAUSAL` -> `p0_seb_bayes_v36_8_f4_sbv3_sb4_probmix.json`)."""
from __future__ import annotations

import ast
from contextlib import contextmanager
import copy
import json
from pathlib import Path
import sys
import types

import numpy as np
import pytest

ROOT = Path('/Users/xiong/weather_ssd')
STAGED_DIR = Path('/Users/xiong/weather_ssd/scratch/stage_b_v3_sb4_arena/staged_hot_upgrade')
IS_LIVE_DEPLOYED = (Path(__file__).resolve().parent == ROOT / "tests")
ACTIVE_BASE = ROOT if IS_LIVE_DEPLOYED else STAGED_DIR
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import seb_bayes_p1 as orig_seb_p1
from bayes_basket_target import stage_a_v36_2_soft_season as SS
from bayes_basket_target.physical_increment_evidence import sealed, verify
import tests.test_v34_ast_magic_whitelist as ast_mod

V36_8_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36_8_f4_joint_3chan_ta_probmix_sbv2.json"
V36_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36.json"
SB4_ART = ACTIVE_BASE / "config" / "artifacts" / 'p0_seb_bayes_v36_8_f4_sbv3_sb4_probmix.json'
MOS_CFG_PATH = (
    ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
    if IS_LIVE_DEPLOYED
    else STAGED_DIR / "config" / "trading" / "mos_bayes_production_v1.json.next"
)
SEB_P1_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "seb_bayes_p1.py"
EXP_GAMMA_P0 = 1.07675
EXP_GAMMA_PSEB = 0.9776


@contextmanager
def _staged_seb_ctx():
    if IS_LIVE_DEPLOYED:
        SS.seb_p1 = orig_seb_p1
        SS._INFER_PARAM_NAMES = None
        yield orig_seb_p1
        return
    prev_ss_seb = SS.seb_p1
    try:
        seb_src = SEB_P1_TARGET_PATH.read_text(encoding="utf-8")
        seb_mod = types.ModuleType("_staged_seb_bayes_p1_sbv3_test")
        seb_mod.__file__ = str(ROOT / "bayes_basket_target" / "seb_bayes_p1.py")
        seb_mod.__package__ = "bayes_basket_target"
        sys.modules[seb_mod.__name__] = seb_mod
        exec(compile(seb_src, str(SEB_P1_TARGET_PATH), "exec"), seb_mod.__dict__)
        SS.seb_p1 = seb_mod
        SS._INFER_PARAM_NAMES = None
        yield seb_mod
    finally:
        SS.seb_p1 = prev_ss_seb
        SS._INFER_PARAM_NAMES = None


def _sample_infer_kwargs(art, *, ev_mode="FULL_SAT", tau=0.45):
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
    phi[0], phi[7], phi[11], phi[12], phi[16], phi[18], phi[20] = 0.20, 0.15, 0.20, 0.35, 0.15, 0.10, 0.45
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
        t_dev_c=-1.2,
        rmax_c=17.5,
        cool_from_peak_c=0.0,
        hours_since_peak=0.0,
        yday_err_c=0.1,
        shape_spread_c=0.6,
        crit_trans=0.0,
        phi_mean=phi,
        x_scale_ua=xsc_ua,
        local_hour=13.5,
        hours_to_peak=1.0,
        m4_convergence_gate=0.2,
        ua_adv_raw=-0.6,
        wspd_anom_ms=-2.0,
        dp_syn_dt=-0.8,
        dtd_dt=+0.9,
        solar_elev_deg=38.0,
    )


def test_live_v36_8_f4_coexisting_bit_exact_zero_drift() -> None:
    v36_8 = json.loads(V36_8_PATH.read_text(encoding="utf-8"))
    SS.seb_p1 = orig_seb_p1
    SS._INFER_PARAM_NAMES = None
    orig_outs = {}
    for ev_m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        for tau in (0.15, 0.55, 0.85):
            orig_outs[(ev_m, tau)] = orig_seb_p1.infer(**_sample_infer_kwargs(v36_8, ev_mode=ev_m, tau=tau))

    with _staged_seb_ctx() as staged_seb:
        staged_seb.validate_artifact(v36_8, expected_sha256=v36_8["content_sha256"], strict_dual_mode_stage_a=True)
        sb = staged_seb.extract_stage_b_v2_params(v36_8)
        assert sb is not None and sb["gamma_p0"] == 1.0 and sb["gamma_pseb"] == 1.0
        for (ev_m, tau), r_o in orig_outs.items():
            r_s = staged_seb.infer(**_sample_infer_kwargs(v36_8, ev_mode=ev_m, tau=tau))
            verify(r_s, staged_seb.INFERENCE_SCHEMA)
            assert float(np.max(np.abs(np.asarray(r_o["probabilities_vec"]) - np.asarray(r_s["probabilities_vec"])))) == 0.0
            assert float(np.max(np.abs(np.asarray(r_o["canonical_pseb_vec"]) - np.asarray(r_s["canonical_pseb_vec"])))) == 0.0
            assert r_s["stage_b_v2_diagnostics"]["gamma_p0"] == 1.0
            assert r_s["stage_b_v2_diagnostics"]["gamma_pseb"] == 1.0


def test_sb4_active_logpool_and_exact_pseb_invariance() -> None:
    v36_8 = json.loads(V36_8_PATH.read_text(encoding="utf-8"))
    cand = json.loads(SB4_ART.read_text(encoding="utf-8"))
    assert cand["modes"] == v36_8["modes"]  # 100% identical Stage-A v36.8 F4 weights

    with _staged_seb_ctx() as staged_seb:
        staged_seb.validate_artifact(cand, expected_sha256=cand["content_sha256"], strict_dual_mode_stage_a=True)
        sb = staged_seb.extract_stage_b_v2_params(cand)
        assert sb is not None
        assert sb["gamma_p0"] == pytest.approx(EXP_GAMMA_P0, abs=1e-9)
        assert sb["gamma_pseb"] == pytest.approx(EXP_GAMMA_PSEB, abs=1e-9)

        for ev_m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            r_base = staged_seb.infer(**_sample_infer_kwargs(v36_8, ev_mode=ev_m, tau=0.45))
            r_sb4 = staged_seb.infer(**_sample_infer_kwargs(cand, ev_mode=ev_m, tau=0.45))
            verify(r_sb4, staged_seb.INFERENCE_SCHEMA)
            # Stage-A canonical_pseb_vec MUST be bit-exact invariant to Stage-B gamma_p0/gamma_pseb!
            assert float(np.max(np.abs(np.asarray(r_base["canonical_pseb_vec"]) - np.asarray(r_sb4["canonical_pseb_vec"])))) == 0.0
            # P1 MUST reflect active (gamma_p0, gamma_pseb) sharpness adjustment
            assert float(np.max(np.abs(np.asarray(r_base["probabilities_vec"]) - np.asarray(r_sb4["probabilities_vec"])))) > 1e-4
            assert r_sb4["stage_b_v2_diagnostics"]["gamma_p0"] == pytest.approx(EXP_GAMMA_P0, abs=1e-9)
            assert r_sb4["stage_b_v2_diagnostics"]["gamma_pseb"] == pytest.approx(EXP_GAMMA_PSEB, abs=1e-9)


def test_short_circuit_identity_and_fail_closed_gamma_validation() -> None:
    v36 = json.loads(V36_PATH.read_text(encoding="utf-8"))
    with _staged_seb_ctx() as staged_seb:
        # All gates zero + default gammas -> None (identity short-circuit)
        art_zero = copy.deepcopy(v36)
        art_zero["stage_b_v2_params"] = {"kappa_prec": 0.0, "beta_prec": 0.0, "alpha_decay": 0.0, "gamma_p0": 1.0, "gamma_pseb": 1.0}
        assert staged_seb.extract_stage_b_v2_params(art_zero) is None

        # All gates zero + NON-default gamma_p0 -> MUST NOT short-circuit to None!
        art_gamma_only = copy.deepcopy(v36)
        art_gamma_only["stage_b_v2_params"] = {"kappa_prec": 0.0, "beta_prec": 0.0, "alpha_decay": 0.0, "gamma_p0": 1.08, "gamma_pseb": 0.96}
        sb_g = staged_seb.extract_stage_b_v2_params(art_gamma_only)
        assert sb_g is not None and sb_g["gamma_p0"] == pytest.approx(1.08) and sb_g["gamma_pseb"] == pytest.approx(0.96)

        # Fail-closed range & non-finite checks
        for bad_p, pat in (
            ({"gamma_p0": 0.49, "gamma_pseb": 1.0}, "gamma_p0_range"),
            ({"gamma_p0": 2.01, "gamma_pseb": 1.0}, "gamma_p0_range"),
            ({"gamma_p0": 1.0, "gamma_pseb": 0.49}, "gamma_pseb_range"),
            ({"gamma_p0": 1.0, "gamma_pseb": 2.01}, "gamma_pseb_range"),
            ({"gamma_p0": float("nan"), "gamma_pseb": 1.0}, "gamma_p0_nonfinite"),
            ({"gamma_p0": 1.0, "gamma_pseb": float("inf")}, "gamma_pseb_nonfinite"),
        ):
            bad = copy.deepcopy(v36)
            bad["stage_b_v2_params"] = bad_p
            with pytest.raises(staged_seb.ContractError, match=pat):
                staged_seb.extract_stage_b_v2_params(bad)


def test_staged_seb_p1_passes_ast_magic_whitelist() -> None:
    tree = ast.parse(SEB_P1_TARGET_PATH.read_text(encoding="utf-8"), filename=str(SEB_P1_TARGET_PATH))
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for fn in ast_mod.V34_SEB_P1_FUNCTIONS:
        rep = ast_mod.audit_ast_subtree(funcs[fn], fn)
        assert rep["passed"], rep


def test_staged_mos_config_and_rollback_to_v36_8_roundtrip(tmp_path: Path) -> None:
    cfg = mbr.load_config(MOS_CFG_PATH)
    cand = json.loads(SB4_ART.read_text(encoding="utf-8"))
    assert cfg["seb_artifact_path"] in {
        "config/artifacts/p0_seb_bayes_v36_8_f4_sbv3_sb4_probmix.json",
        "config/artifacts/p0_seb_bayes_v37_0_a5_joint_winners_sbv3_sb4_probmix.json",
        "config/artifacts/p0_seb_bayes_v37_1_cloud_coldpool_sbv3_sb4_probmix.json",
        "config/artifacts/p0_seb_bayes_v37_2_peakbrake_fast4nwp_sbv3_sb4_probmix.json",
        "config/artifacts/p0_seb_bayes_v37_3_hygiene_sbv4_probmix.json",
    }
    if cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v36_8_f4_sbv3_sb4_probmix.json":
        assert cfg["seb_artifact_content_sha256"] == str(cand["content_sha256"])
    else:
        assert len(str(cfg["seb_artifact_content_sha256"])) == 64

    v36_8 = json.loads(V36_8_PATH.read_text(encoding="utf-8"))
    rb_doc = {k: v for k, v in cfg.items() if k != "content_sha256"}
    rb_doc["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v36_8_f4_joint_3chan_ta_probmix_sbv2.json"
    rb_doc["seb_artifact_content_sha256"] = str(v36_8["content_sha256"])
    tmp_cfg = tmp_path / "mos_bayes_production_v1.json"
    tmp_cfg.write_text(json.dumps(sealed(rb_doc), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_rb = mbr.load_config(tmp_cfg)
    assert loaded_rb["seb_artifact_content_sha256"] == str(v36_8["content_sha256"])
