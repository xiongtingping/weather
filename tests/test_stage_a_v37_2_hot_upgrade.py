"""Pre-cutover & Production Regression Suite for Stage-A v37.2 (`W3_JOINT_V37_2_A4` -> `p0_seb_bayes_v37_2_peakbrake_fast4nwp_sbv3_sb4_probmix.json`)."""
from __future__ import annotations

import ast
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import sys
import types

import numpy as np
import pytest

ROOT = Path('/Users/xiong/weather_ssd')
STAGED_DIR = Path('/Users/xiong/weather_ssd/scratch/v37_2_wave2_coldpool_peakphase/staged_hot_upgrade')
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

LIVE_BASE_ART = ROOT / "config" / "artifacts" / 'p0_seb_bayes_v37_1_cloud_coldpool_sbv3_sb4_probmix.json'
CAND_ART = ACTIVE_BASE / "config" / "artifacts" / 'p0_seb_bayes_v37_2_peakbrake_fast4nwp_sbv3_sb4_probmix.json'
MOS_CFG_PATH = (
    ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
    if IS_LIVE_DEPLOYED
    else STAGED_DIR / "config" / "trading" / "mos_bayes_production_v1.json.next"
)
ORTHO_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "stage_a_v36_4_ortho_operators.py"
FAST4_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "fast4_nwp_live_lookup.py"
SEB_P1_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "seb_bayes_p1.py"
T8_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "seb_t8_ledger.py"
PREFIX_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "mos_prefix_acceptance.py"
DASH_TARGET_PATH = ACTIVE_BASE / "scripts" / "dashboard_backend" / "04_collectors_landing_and_runs.py"
BOARD_TARGET_PATH = ACTIVE_BASE / "scripts" / "seb_bsm_board.py"


@contextmanager
def _staged_ctx():
    if IS_LIVE_DEPLOYED:
        from bayes_basket_target import fast4_nwp_live_lookup as live_f4
        yield orig_seb_p1, orig_ortho, orig_t8, live_f4
        return
    prev = {
        k: sys.modules.get(k)
        for k in (
            "bayes_basket_target.stage_a_v36_4_ortho_operators",
            "bayes_basket_target.fast4_nwp_live_lookup",
            "bayes_basket_target.seb_bayes_p1",
            "bayes_basket_target.seb_t8_ledger",
        )
    }
    prev_ss_seb = SS.seb_p1
    try:
        o_mod = types.ModuleType("bayes_basket_target.stage_a_v36_4_ortho_operators")
        o_mod.__file__ = str(ORTHO_TARGET_PATH); o_mod.__package__ = "bayes_basket_target"
        sys.modules["bayes_basket_target.stage_a_v36_4_ortho_operators"] = o_mod
        exec(compile(ORTHO_TARGET_PATH.read_text(encoding="utf-8"), str(ORTHO_TARGET_PATH), "exec"), o_mod.__dict__)
        setattr(bayes_basket_target, "stage_a_v36_4_ortho_operators", o_mod)

        f4_mod = types.ModuleType("bayes_basket_target.fast4_nwp_live_lookup")
        f4_mod.__file__ = str(FAST4_TARGET_PATH); f4_mod.__package__ = "bayes_basket_target"
        sys.modules["bayes_basket_target.fast4_nwp_live_lookup"] = f4_mod
        exec(compile(FAST4_TARGET_PATH.read_text(encoding="utf-8"), str(FAST4_TARGET_PATH), "exec"), f4_mod.__dict__)
        setattr(bayes_basket_target, "fast4_nwp_live_lookup", f4_mod)

        p_mod = types.ModuleType("bayes_basket_target.seb_bayes_p1")
        p_mod.__file__ = str(SEB_P1_TARGET_PATH); p_mod.__package__ = "bayes_basket_target"
        sys.modules["bayes_basket_target.seb_bayes_p1"] = p_mod
        exec(compile(SEB_P1_TARGET_PATH.read_text(encoding="utf-8"), str(SEB_P1_TARGET_PATH), "exec"), p_mod.__dict__)
        setattr(bayes_basket_target, "seb_bayes_p1", p_mod)
        SS.seb_p1 = p_mod; SS._INFER_PARAM_NAMES = None

        t_mod = types.ModuleType("bayes_basket_target.seb_t8_ledger")
        t_mod.__file__ = str(T8_TARGET_PATH); t_mod.__package__ = "bayes_basket_target"
        sys.modules["bayes_basket_target.seb_t8_ledger"] = t_mod
        exec(compile(T8_TARGET_PATH.read_text(encoding="utf-8"), str(T8_TARGET_PATH), "exec"), t_mod.__dict__)
        setattr(bayes_basket_target, "seb_t8_ledger", t_mod)
        yield p_mod, o_mod, t_mod, f4_mod
    finally:
        for k, m in prev.items():
            if m is not None:
                sys.modules[k] = m
                setattr(bayes_basket_target, k.split(".")[-1], m)
            else:
                sys.modules.pop(k, None)
        SS.seb_p1 = prev_ss_seb; SS._INFER_PARAM_NAMES = None


def _sample_kw(art, *, ev_mode="FULL_SAT", dt_1h_c=0.6, fast4_nwp_phi=0.28):
    ord_b = ["<=17C", "18C", "19C", "20C", "21C", ">=22C"]
    ivd = {"<=17C": [None, 17.5], "18C": [17.5, 18.5], "19C": [18.5, 19.5], "20C": [19.5, 20.5], "21C": [20.5, 21.5], ">=22C": [21.5, None]}
    p0 = [0.05, 0.15, 0.30, 0.30, 0.15, 0.05]
    phi = [0.0] * 29
    phi[0], phi[3], phi[4], phi[7], phi[11], phi[12], phi[16], phi[18], phi[20] = 0.20, 0.35, 0.42, 0.40, 0.20, 0.35, 0.15, 0.25, 0.45
    xsc_ua = [0.35, 0.10, 0.0, 0.25, 0.10, 0.0, 0.0]
    kw = dict(
        artifact=art, station_id="KJFK", event_date="2026-12-26", evidence_mode=ev_mode,
        ordered_buckets=ord_b, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=19.5, excluded_indices=[0],
        is_integer_metar=False, tau=0.65, tau_orig=0.65, post_cut=0.0, c_fut_max_c=19.5,
        t_dev_c=+0.5, rmax_c=19.0, cool_from_peak_c=0.1, hours_since_peak=0.2, yday_err_c=0.1,
        shape_spread_c=0.6, crit_trans=0.0, phi_mean=phi, x_scale_ua=xsc_ua, local_hour=15.0,
        hours_to_peak=-1.0, m4_convergence_gate=0.2, ua_adv_raw=-0.3, wspd_anom_ms=-1.0,
        dp_syn_dt=-0.2, dtd_dt=+0.4, solar_elev_deg=26.0, lo_6h=0.1, upwind_kt_40km_gsol=0.15,
    )
    if dt_1h_c is not None:
        kw["dt_1h_c"] = dt_1h_c
    if fast4_nwp_phi is not None:
        kw["fast4_nwp_phi"] = fast4_nwp_phi
    return kw


def test_zero_tls_and_compile_all_staged_files() -> None:
    src = ORTHO_TARGET_PATH.read_text(encoding="utf-8")
    assert "_TLS" not in src and "threading.local" not in src
    for p in (ORTHO_TARGET_PATH, FAST4_TARGET_PATH, SEB_P1_TARGET_PATH, T8_TARGET_PATH, PREFIX_TARGET_PATH, DASH_TARGET_PATH, BOARD_TARGET_PATH):
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p))


def test_live_v37_1_coexisting_bit_exact_zero_drift() -> None:
    base = json.loads(LIVE_BASE_ART.read_text(encoding="utf-8"))
    orig_outs = {m: orig_seb_p1.infer(**_sample_kw(base, ev_mode=m, dt_1h_c=None, fast4_nwp_phi=None)) for m in ("FULL_SAT", "METAR_ONLY_NO_SAT")}
    with _staged_ctx() as (p_mod, _o, _t, _f4):
        p_mod.validate_artifact(base, expected_sha256=base["content_sha256"], strict_dual_mode_stage_a=True)
        for m, r_o in orig_outs.items():
            r_s = p_mod.infer(**_sample_kw(base, ev_mode=m, dt_1h_c=0.6, fast4_nwp_phi=0.28))
            verify(r_s, p_mod.INFERENCE_SCHEMA)
            assert float(np.max(np.abs(np.asarray(r_o["probabilities_vec"]) - np.asarray(r_s["probabilities_vec"])))) == 0.0
            assert float(np.max(np.abs(np.asarray(r_o["canonical_pseb_vec"]) - np.asarray(r_s["canonical_pseb_vec"])))) == 0.0


def test_v37_2_phi14_bit_invariant_dual_mode_phi4_phi6_and_t8_chips() -> None:
    cand = json.loads(CAND_ART.read_text(encoding="utf-8"))
    base = json.loads(LIVE_BASE_ART.read_text(encoding="utf-8"))
    cfg_v372 = cand["stage_a_ortho_v36_4"]
    cfg_v371 = base["stage_a_ortho_v36_4"]
    assert 4 not in cfg_v372["sat_zero_slots_metar_only"]
    assert 4 in cfg_v372["reactivated_mean_slots"] and 6 in cfg_v372["reactivated_mean_slots"]

    with _staged_ctx() as (p_mod, o_mod, t_mod, _f4):
        p_mod.validate_artifact(cand, expected_sha256=cand["content_sha256"], strict_dual_mode_stage_a=True)
        sv = o_mod.validate_v36_4_sign_hygiene(cand, seb_p1_mod=p_mod)
        assert sv["ok"], sv

        # Bit-exact phi[14] invariance when phi[4] is non-zero in legacy input
        phi_in = np.zeros(29); phi_in[4] = 0.75; phi_in[11] = 0.35; phi_in[12] = 0.40; phi_in[16] = 0.20
        xsc_in = np.zeros(15)
        for mo in (False, True):
            p_old, _ = o_mod.apply_v36_4_ortho_scalar(
                phi_in, xsc_in, tau_orig=0.5, rem=0.5, metar_only=mo, cfg=cfg_v371,
                t_dev_eff=-1.2, ua_adv_raw=0.0, is_integer_metar=False, lo_6h=0.1, upwind_kt_40km_gsol=0.1,
            )
            p_new, _ = o_mod.apply_v36_4_ortho_scalar(
                phi_in, xsc_in, tau_orig=0.5, rem=0.5, metar_only=mo, cfg=cfg_v372,
                t_dev_eff=-1.2, ua_adv_raw=0.0, is_integer_metar=False, lo_6h=0.1, upwind_kt_40km_gsol=0.1,
                hours_to_peak=-1.0, dt_1h_c=0.6, cool_rmax_c=0.1, solar_elev_deg=25.0, fast4_nwp_phi=0.35,
            )
            assert float(p_new[14]) == float(p_old[14]), f"phi[14] drifted in metar_only={mo}"
            assert float(p_new[4]) == pytest.approx(0.35)
            assert float(p_new[6]) > 0.0

        for ev_m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            kw = _sample_kw(cand, ev_mode=ev_m, dt_1h_c=0.6, fast4_nwp_phi=0.28)
            res = p_mod.infer(**kw)
            verify(res, p_mod.INFERENCE_SCHEMA)
            dec = t_mod.decompose_exact_mu_lock(artifact=cand, infer_kwargs=kw, infer_res=res)
            assert dec["closure_err_c"] < 1e-5, dec
            tb_keys = {it["key"]: it["val"] for it in dec["t8_subitems"]["traj_base_c"]}
            assert tb_keys.get("slot:6", 0.0) < 0.0
            assert tb_keys.get("slot:4", 0.0) > 0.0
            ev_labels = {c["label"] for c in dec["t8_evidence"]["traj_base_c"]}
            assert "四快NWP余窗" in ev_labels and "过峰波峰刹车" in ev_labels


def test_fast4_nwp_fail_closed_missing_db(tmp_path: Path) -> None:
    with _staged_ctx() as (_p, _o, _t, f4_mod):
        v = f4_mod.lookup_fast4_nwp_feature(
            station_id="KJFK", target_local_date="2026-12-26", obs_utc="2026-12-26T15:00:00Z",
            rem_24=0.5, timezone_name="America/New_York", db_path=tmp_path / "missing.sqlite",
        )
        assert v == 0.0


def test_staged_seb_p1_passes_ast_magic_whitelist() -> None:
    tree = ast.parse(SEB_P1_TARGET_PATH.read_text(encoding="utf-8"), filename=str(SEB_P1_TARGET_PATH))
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for fn in ast_mod.V34_SEB_P1_FUNCTIONS:
        rep = ast_mod.audit_ast_subtree(funcs[fn], fn)
        assert rep["passed"], rep


def test_staged_mos_config_and_rollback_to_v37_1_roundtrip(tmp_path: Path) -> None:
    cfg = mbr.load_config(MOS_CFG_PATH)
    cand = json.loads(CAND_ART.read_text(encoding="utf-8"))
    assert cfg["seb_artifact_path"] in {
        "config/artifacts/p0_seb_bayes_v37_2_peakbrake_fast4nwp_sbv3_sb4_probmix.json",
        "config/artifacts/p0_seb_bayes_v37_3_hygiene_sbv4_probmix.json",
    }
    if cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v37_2_peakbrake_fast4nwp_sbv3_sb4_probmix.json":
        assert cfg["seb_artifact_content_sha256"] == str(cand["content_sha256"])
    else:
        assert len(str(cfg["seb_artifact_content_sha256"])) == 64
    base = json.loads(LIVE_BASE_ART.read_text(encoding="utf-8"))
    rb_doc = {k: v for k, v in cfg.items() if k != "content_sha256"}
    rb_doc["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v37_1_cloud_coldpool_sbv3_sb4_probmix.json"
    rb_doc["seb_artifact_content_sha256"] = str(base["content_sha256"])
    tmp_cfg = tmp_path / "mos_bayes_production_v1.json"
    tmp_cfg.write_text(json.dumps(sealed(rb_doc), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_rb = mbr.load_config(tmp_cfg)
    assert loaded_rb["seb_artifact_content_sha256"] == str(base["content_sha256"])
