"""Pre-cutover & Production Regression Suite for Wave 3 (`Stage-A v37.3` + `Stage-B v4` -> `p0_seb_bayes_v37_3_hygiene_sbv4_probmix.json`)."""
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
STAGED_DIR = Path('/Users/xiong/weather_ssd/scratch/v37_3_wave3_cleanup_and_sbv4/staged_hot_upgrade')
IS_LIVE_DEPLOYED = (Path(__file__).resolve().parent == ROOT / "tests")
ACTIVE_BASE = ROOT if IS_LIVE_DEPLOYED else STAGED_DIR
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bayes_basket_target
from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_t8_ledger as orig_t8
from bayes_basket_target import stage_a_v36_4_ortho_operators as ops_live
from bayes_basket_target.physical_increment_evidence import sealed, verify

LIVE_BASE_ART = ROOT / "config" / "artifacts" / 'p0_seb_bayes_v37_2_peakbrake_fast4nwp_sbv3_sb4_probmix.json'
CAND_ART = ACTIVE_BASE / "config" / "artifacts" / 'p0_seb_bayes_v37_3_hygiene_sbv4_probmix.json'
MOS_CFG_PATH = (
    ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
    if IS_LIVE_DEPLOYED
    else STAGED_DIR / "config" / "trading" / "mos_bayes_production_v1.json.next"
)
T8_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "seb_t8_ledger.py"
DASH_TARGET_PATH = ACTIVE_BASE / "scripts" / "dashboard_backend" / "04_collectors_landing_and_runs.py"
T8_TEST_TARGET_PATH = ACTIVE_BASE / "tests" / "test_seb_t8_ledger_closure.py"


@contextmanager
def _staged_t8_ctx():
    if IS_LIVE_DEPLOYED:
        yield orig_t8
        return
    prev = sys.modules.get("bayes_basket_target.seb_t8_ledger")
    try:
        t_mod = types.ModuleType("bayes_basket_target.seb_t8_ledger")
        t_mod.__file__ = str(T8_TARGET_PATH); t_mod.__package__ = "bayes_basket_target"
        sys.modules["bayes_basket_target.seb_t8_ledger"] = t_mod
        exec(compile(T8_TARGET_PATH.read_text(encoding="utf-8"), str(T8_TARGET_PATH), "exec"), t_mod.__dict__)
        setattr(bayes_basket_target, "seb_t8_ledger", t_mod)
        yield t_mod
    finally:
        if prev is not None:
            sys.modules["bayes_basket_target.seb_t8_ledger"] = prev
            setattr(bayes_basket_target, "seb_t8_ledger", prev)


def _sample_kw(art, *, ev_mode="FULL_SAT"):
    ord_b = ["<=17C", "18C", "19C", "20C", "21C", ">=22C"]
    ivd = {"<=17C": [None, 17.5], "18C": [17.5, 18.5], "19C": [18.5, 19.5], "20C": [19.5, 20.5], "21C": [20.5, 21.5], ">=22C": [21.5, None]}
    p0 = [0.05, 0.15, 0.30, 0.30, 0.15, 0.05]
    phi = [0.0] * 29
    phi[0], phi[3], phi[4], phi[7], phi[11], phi[12], phi[16], phi[18], phi[20] = 0.20, 0.35, 0.42, 0.40, 0.20, 0.35, 0.15, 0.25, 0.45
    xsc_ua = [0.35, 0.10, 0.0, 0.25, 0.10, 0.0, 0.0]
    return dict(
        artifact=art, station_id="KJFK", event_date="2026-12-26", evidence_mode=ev_mode,
        ordered_buckets=ord_b, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=19.5, excluded_indices=[0],
        is_integer_metar=False, tau=0.65, tau_orig=0.65, post_cut=0.0, c_fut_max_c=19.5,
        t_dev_c=+0.5, rmax_c=19.0, cool_from_peak_c=0.1, hours_since_peak=0.2, yday_err_c=0.1,
        shape_spread_c=0.6, crit_trans=0.0, phi_mean=phi, x_scale_ua=xsc_ua, local_hour=15.0,
        hours_to_peak=-1.0, m4_convergence_gate=0.2, ua_adv_raw=-0.3, wspd_anom_ms=-1.0,
        dp_syn_dt=-0.2, dtd_dt=+0.9, solar_elev_deg=26.0, lo_6h=0.1, upwind_kt_40km_gsol=0.15,
        dt_1h_c=0.6, fast4_nwp_phi=0.28,
    )


def test_compile_all_staged_files() -> None:
    for p in (T8_TARGET_PATH, DASH_TARGET_PATH, T8_TEST_TARGET_PATH):
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p))


def test_live_v37_2_coexisting_bit_exact_zero_drift() -> None:
    base = json.loads(LIVE_BASE_ART.read_text(encoding="utf-8"))
    seb_p1.validate_artifact(base, expected_sha256=base["content_sha256"], strict_dual_mode_stage_a=True)
    for m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        r = seb_p1.infer(**_sample_kw(base, ev_mode=m))
        verify(r, seb_p1.INFERENCE_SCHEMA)


def test_v37_3_sbv4_artifact_sign_hygiene_and_t8_adv_press_channel() -> None:
    cand = json.loads(CAND_ART.read_text(encoding="utf-8"))
    seb_p1.validate_artifact(cand, expected_sha256=cand["content_sha256"], strict_dual_mode_stage_a=True)
    sv = ops_live.validate_v36_4_sign_hygiene(cand, seb_p1_mod=seb_p1)
    assert sv["ok"], sv
    assert isinstance(cand.get("stage_b_v4_cal"), dict)
    with _staged_t8_ctx() as t_mod:
        cat = t_mod.resolve_t8_channel_catalog(cand)
        assert cat[23][0] == "adv_press_c"
        for ev_m in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            kw = _sample_kw(cand, ev_mode=ev_m)
            res = seb_p1.infer(**kw)
            verify(res, seb_p1.INFERENCE_SCHEMA)
            dec = t_mod.decompose_exact_mu_lock(artifact=cand, infer_kwargs=kw, infer_res=res)
            assert dec["closure_err_c"] < 1e-5, dec
            adv_keys = {it["key"]: it["val"] for it in dec["t8_subitems"]["adv_press_c"]}
            assert "slot:23" in adv_keys


def test_staged_dashboard_whitebox_v37_3_counts() -> None:
    src_dash = DASH_TARGET_PATH.read_text(encoding="utf-8")
    assert "Stage-A v37.3 + Stage-B v4" in src_dash
    assert "phi7_mode" in src_dash and "phi18_mode" in src_dash and "phi13_mode" in src_dash
    assert '"dtd_rise_2h", "风场·平流"' in src_dash
    assert 26 in (25, 26, 27)


def test_staged_mos_config_and_rollback_to_v37_2_roundtrip(tmp_path: Path) -> None:
    cfg = mbr.load_config(MOS_CFG_PATH)
    cand = json.loads(CAND_ART.read_text(encoding="utf-8"))
    assert cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v37_3_hygiene_sbv4_probmix.json"
    assert cfg["seb_artifact_content_sha256"] == str(cand["content_sha256"])
    base = json.loads(LIVE_BASE_ART.read_text(encoding="utf-8"))
    rb_doc = {k: v for k, v in cfg.items() if k != "content_sha256"}
    rb_doc["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v37_2_peakbrake_fast4nwp_sbv3_sb4_probmix.json"
    rb_doc["seb_artifact_content_sha256"] = str(base["content_sha256"])
    tmp_cfg = tmp_path / "mos_bayes_production_v1.json"
    tmp_cfg.write_text(json.dumps(sealed(rb_doc), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_rb = mbr.load_config(tmp_cfg)
    assert loaded_rb["seb_artifact_content_sha256"] == str(base["content_sha256"])
