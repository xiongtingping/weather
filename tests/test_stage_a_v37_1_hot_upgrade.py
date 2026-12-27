"""Pre-cutover & Production Regression Suite for Stage-A v37.1 (`J3_JOINT_V37_1` -> `p0_seb_bayes_v37_1_cloud_coldpool_sbv3_sb4_probmix.json`)."""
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
STAGED_DIR = Path('/Users/xiong/weather_ssd/scratch/v37_1_wave1_cloud_soil_lw/joint_v37_1/staged_hot_upgrade')
IS_LIVE_DEPLOYED = (Path(__file__).resolve().parent == ROOT / "tests")
ACTIVE_BASE = ROOT if IS_LIVE_DEPLOYED else STAGED_DIR
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bayes_basket_target
from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import sat_kt_ring_extractor as ktr
from bayes_basket_target import sat_kt_ring_store as orig_kt_store
from bayes_basket_target import seb_bayes_p1 as orig_seb_p1
from bayes_basket_target import seb_t8_ledger as orig_t8
from bayes_basket_target import stage_a_v36_2_soft_season as SS
from bayes_basket_target import stage_a_v36_4_ortho_operators as orig_ortho
from bayes_basket_target.physical_increment_evidence import sealed, verify
import tests.test_v34_ast_magic_whitelist as ast_mod

LIVE_BASE_ART = ROOT / "config" / "artifacts" / 'p0_seb_bayes_v37_0_a5_joint_winners_sbv3_sb4_probmix.json'
CAND_ART = ACTIVE_BASE / "config" / "artifacts" / 'p0_seb_bayes_v37_1_cloud_coldpool_sbv3_sb4_probmix.json'
MOS_CFG_PATH = (
    ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
    if IS_LIVE_DEPLOYED
    else STAGED_DIR / "config" / "trading" / "mos_bayes_production_v1.json.next"
)
ORTHO_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "stage_a_v36_4_ortho_operators.py"
KT_STORE_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "sat_kt_ring_store.py"
SEB_P1_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "seb_bayes_p1.py"
T8_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "seb_t8_ledger.py"
PREFIX_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "mos_prefix_acceptance.py"


@contextmanager
def _staged_ctx():
    if IS_LIVE_DEPLOYED:
        yield orig_seb_p1, orig_ortho, orig_t8, orig_kt_store
        return
    prev = {
        k: sys.modules.get(k)
        for k in (
            "bayes_basket_target.stage_a_v36_4_ortho_operators",
            "bayes_basket_target.sat_kt_ring_store",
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

        k_mod = types.ModuleType("bayes_basket_target.sat_kt_ring_store")
        k_mod.__file__ = str(KT_STORE_TARGET_PATH); k_mod.__package__ = "bayes_basket_target"
        sys.modules["bayes_basket_target.sat_kt_ring_store"] = k_mod
        exec(compile(KT_STORE_TARGET_PATH.read_text(encoding="utf-8"), str(KT_STORE_TARGET_PATH), "exec"), k_mod.__dict__)
        setattr(bayes_basket_target, "sat_kt_ring_store", k_mod)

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
        yield p_mod, o_mod, t_mod, k_mod
    finally:
        for k, m in prev.items():
            if m is not None:
                sys.modules[k] = m
                setattr(bayes_basket_target, k.split(".")[-1], m)
        SS.seb_p1 = prev_ss_seb; SS._INFER_PARAM_NAMES = None


def _sample_kw(art, *, ev_mode="FULL_SAT", is_int=True, lo_6h=0.1, upwind_kt_40km_gsol=0.18):
    ord_b = ["<=17C", "18C", "19C", "20C", "21C", ">=22C"]
    ivd = {"<=17C": [None, 17.5], "18C": [17.5, 18.5], "19C": [18.5, 19.5], "20C": [19.5, 20.5], "21C": [20.5, 21.5], ">=22C": [21.5, None]}
    p0 = [0.05, 0.15, 0.30, 0.30, 0.15, 0.05]
    phi = [0.0] * 29
    phi[0], phi[3], phi[7], phi[11], phi[12], phi[16], phi[18], phi[20] = 0.20, 0.35, 0.40, 0.20, 0.35, 0.15, 0.25, 0.45
    xsc_ua = [0.35, 0.10, 0.0, 0.25, 0.10, 0.0, 0.0]
    kw = dict(
        artifact=art, station_id="ZUCK", event_date="2026-12-25", evidence_mode=ev_mode,
        ordered_buckets=ord_b, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=19.5, excluded_indices=[0],
        is_integer_metar=is_int, tau=0.45, tau_orig=0.45, post_cut=0.0, c_fut_max_c=19.5,
        t_dev_c=-1.8, rmax_c=17.5, cool_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.1,
        shape_spread_c=0.6, crit_trans=0.0, phi_mean=phi, x_scale_ua=xsc_ua, local_hour=12.5,
        hours_to_peak=2.0, m4_convergence_gate=0.2, ua_adv_raw=-0.6, wspd_anom_ms=-2.0,
        dp_syn_dt=-0.8, dtd_dt=+0.9, solar_elev_deg=38.0,
    )
    if lo_6h is not None:
        kw["lo_6h"] = lo_6h
    if upwind_kt_40km_gsol is not None:
        kw["upwind_kt_40km_gsol"] = upwind_kt_40km_gsol
    return kw


def test_zero_tls_and_compile_all_staged_files() -> None:
    src = ORTHO_TARGET_PATH.read_text(encoding="utf-8")
    assert "_TLS" not in src and "threading.local" not in src
    for p in (ORTHO_TARGET_PATH, KT_STORE_TARGET_PATH, SEB_P1_TARGET_PATH, T8_TARGET_PATH, PREFIX_TARGET_PATH):
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p))


def test_live_v37_0_coexisting_bit_exact_zero_drift() -> None:
    base = json.loads(LIVE_BASE_ART.read_text(encoding="utf-8"))
    orig_outs = {m: orig_seb_p1.infer(**_sample_kw(base, ev_mode=m, lo_6h=None, upwind_kt_40km_gsol=None)) for m in ("FULL_SAT", "METAR_ONLY_NO_SAT")}
    with _staged_ctx() as (p_mod, _o, _t, _k):
        p_mod.validate_artifact(base, expected_sha256=base["content_sha256"], strict_dual_mode_stage_a=True)
        for m, r_o in orig_outs.items():
            r_s = p_mod.infer(**_sample_kw(base, ev_mode=m, lo_6h=0.1, upwind_kt_40km_gsol=0.25))
            verify(r_s, p_mod.INFERENCE_SCHEMA)
            assert float(np.max(np.abs(np.asarray(r_o["probabilities_vec"]) - np.asarray(r_s["probabilities_vec"])))) == 0.0
            assert float(np.max(np.abs(np.asarray(r_o["canonical_pseb_vec"]) - np.asarray(r_s["canonical_pseb_vec"])))) == 0.0


def test_v37_1_joint_hygiene_t8_dual_slot_closure_and_fail_closed() -> None:
    cand = json.loads(CAND_ART.read_text(encoding="utf-8"))
    with _staged_ctx() as (p_mod, o_mod, t_mod, _k):
        p_mod.validate_artifact(cand, expected_sha256=cand["content_sha256"], strict_dual_mode_stage_a=True)
        sv = o_mod.validate_v36_4_sign_hygiene(cand, seb_p1_mod=p_mod)
        assert sv["ok"], sv
        for ev_m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            kw = _sample_kw(cand, ev_mode=ev_m, lo_6h=0.05, upwind_kt_40km_gsol=0.20)
            res = p_mod.infer(**kw)
            verify(res, p_mod.INFERENCE_SCHEMA)
            dec = t_mod.decompose_exact_mu_lock(artifact=cand, infer_kwargs=kw, infer_res=res)
            assert dec["closure_err_c"] < 1e-5, dec
            sw_keys = {it["key"]: it["val"] for it in dec["t8_subitems"]["sw_rad_c"]}
            assert sw_keys.get("slot:17", 0.0) > 0.0
            assert sw_keys.get("slot:26", 0.0) > 0.0
        # Fail-closed 0.0 when lo_6h=None or upwind_kt_40km_gsol=None or t_dev >= 0
        cfg = cand["stage_a_ortho_v36_4"]
        p_fc, _ = o_mod.apply_v36_4_ortho_scalar(
            np.zeros(29), np.zeros(15), tau_orig=0.4, rem=0.6, metar_only=False, cfg=cfg,
            t_dev_eff=-2.0, ua_adv_raw=0.0, is_integer_metar=True, lo_6h=None, upwind_kt_40km_gsol=None,
        )
        assert float(p_fc[17]) == 0.0 and float(p_fc[26]) == 0.0
        p_warm, _ = o_mod.apply_v36_4_ortho_scalar(
            np.zeros(29), np.zeros(15), tau_orig=0.4, rem=0.6, metar_only=False, cfg=cfg,
            t_dev_eff=+1.5, ua_adv_raw=0.0, is_integer_metar=True, lo_6h=0.0, upwind_kt_40km_gsol=0.0,
        )
        assert float(p_warm[17]) == 0.0


def test_kt_ring_ro_lookup_and_upwind_math(tmp_path: Path) -> None:
    with _staged_ctx() as (_p, _o, _t, k_mod):
        dbp = tmp_path / "kt_ring_test.sqlite"
        ring = np.full((8, 2), 0.70, dtype=np.float32)
        ring[0, 1] = 0.90  # North 40km sunny
        vm = np.ones((8, 2), dtype=bool)
        packed = ktr.pack_kt_ring_bytes(ring, vm)
        n = k_mod.record_kt_ring_batch(
            [{"station_id": "RJTT", "scan_utc": "2026-12-25T02:00Z", "source_id": "NOAA_HIMAWARI9_L1B_HELIOSAT", "kt_0": 0.40, "valid_mask_u16": 65535, "packed_bytes": packed}],
            db_path=dbp,
        )
        assert n == 1
        # Too recent (<15m) -> None; valid (30m) -> hit; stale (>90m) -> None
        assert k_mod.query_latest_kt_ring_before_safe("RJTT", "2026-12-25T02:10:00Z", db_path=dbp) is None
        hit = k_mod.query_latest_kt_ring_before_safe("RJTT", "2026-12-25T02:30:00Z", db_path=dbp)
        assert hit is not None and hit["kt_0"] == pytest.approx(0.40)
        assert k_mod.query_latest_kt_ring_before_safe("RJTT", "2026-12-25T04:00:00Z", db_path=dbp) is None
        val = k_mod.compute_upwind_kt_40km_gsol(kt_0=0.40, kt_ring=hit["kt_ring"], valid_mask=hit["valid_mask"], wind_dir_deg=0.0, wind_spd_ms=5.0, rem_24=0.5, solar_elev_deg=30.0)
        assert val > 0.0
        # Calm wind / night -> strictly 0.0
        assert k_mod.compute_upwind_kt_40km_gsol(kt_0=0.40, kt_ring=hit["kt_ring"], valid_mask=hit["valid_mask"], wind_dir_deg=0.0, wind_spd_ms=0.2, rem_24=0.5, solar_elev_deg=30.0) == 0.0
        assert k_mod.compute_upwind_kt_40km_gsol(kt_0=0.40, kt_ring=hit["kt_ring"], valid_mask=hit["valid_mask"], wind_dir_deg=0.0, wind_spd_ms=5.0, rem_24=0.5, solar_elev_deg=-5.0) == 0.0
        k_mod.close_cached_ro_connections()


def test_staged_seb_p1_passes_ast_magic_whitelist() -> None:
    tree = ast.parse(SEB_P1_TARGET_PATH.read_text(encoding="utf-8"), filename=str(SEB_P1_TARGET_PATH))
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for fn in ast_mod.V34_SEB_P1_FUNCTIONS:
        rep = ast_mod.audit_ast_subtree(funcs[fn], fn)
        assert rep["passed"], rep


def test_staged_mos_config_and_rollback_to_v37_0_roundtrip(tmp_path: Path) -> None:
    cfg = mbr.load_config(MOS_CFG_PATH)
    cand = json.loads(CAND_ART.read_text(encoding="utf-8"))
    assert cfg["seb_artifact_path"] in {
        "config/artifacts/p0_seb_bayes_v37_1_cloud_coldpool_sbv3_sb4_probmix.json",
        "config/artifacts/p0_seb_bayes_v37_2_peakbrake_fast4nwp_sbv3_sb4_probmix.json",
        "config/artifacts/p0_seb_bayes_v37_3_hygiene_sbv4_probmix.json",
    }
    if cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v37_1_cloud_coldpool_sbv3_sb4_probmix.json":
        assert cfg["seb_artifact_content_sha256"] == str(cand["content_sha256"])
    else:
        assert len(str(cfg["seb_artifact_content_sha256"])) == 64
    base = json.loads(LIVE_BASE_ART.read_text(encoding="utf-8"))
    rb_doc = {k: v for k, v in cfg.items() if k != "content_sha256"}
    rb_doc["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v37_0_a5_joint_winners_sbv3_sb4_probmix.json"
    rb_doc["seb_artifact_content_sha256"] = str(base["content_sha256"])
    tmp_cfg = tmp_path / "mos_bayes_production_v1.json"
    tmp_cfg.write_text(json.dumps(sealed(rb_doc), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_rb = mbr.load_config(tmp_cfg)
    assert loaded_rb["seb_artifact_content_sha256"] == str(base["content_sha256"])
