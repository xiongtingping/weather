"""Production regression & safety suite for Stage-A v36.2 Continuous Soft-Season Interpolation."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import stage_a_v36_2_soft_season as SS
from bayes_basket_target.physical_increment_evidence import sealed, verify

ROOT = Path(__file__).resolve().parents[1]
V36_1_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36_1_sbv2_nextgen.json"
V36_2_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36_2_softseason_sbv2.json"
V36_3_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36_3_probmix_sbv2.json"
PROD_CFG_PATH = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"


def test_v36_2_artifact_passes_strict_production_schema_and_zero_sign_violations() -> None:
    doc = json.loads(V36_2_PATH.read_text(encoding="utf-8"))
    val = seb_p1.validate_artifact(doc, expected_sha256=doc["content_sha256"], strict_dual_mode_stage_a=True)
    assert len(seb_p1.stage_a_dual_mode_sign_violations(val)) == 0
    ss = doc["stage_a_soft_season"]
    assert ss["schema"] == SS.SOFT_SEASON_SCHEMA_V1 and ss["enabled"] is True
    assert len(ss["station_climatology_c"]) == 48


def test_hemisphere_symmetry_and_thermal_modulation() -> None:
    clim = {"ZGGG": [25.0, 6.0], "SAEZ": [22.0, 6.0]}
    w_nh = SS.compute_soft_warm_weight("ZGGG", "2026-10-10", 25.0, clim)
    w_sh = SS.compute_soft_warm_weight("SAEZ", "2026-10-10", 22.0, clim)
    assert 0.15 < w_nh < 0.50 and 0.50 < w_sh < 0.85
    assert abs((w_nh + w_sh) - 1.0) < 1e-6
    w_hot = SS.compute_soft_warm_weight("ZGGG", "2026-10-10", 33.0, clim)
    w_cold = SS.compute_soft_warm_weight("ZGGG", "2026-10-10", 14.0, clim)
    assert w_hot > w_nh > w_cold


def test_dual_mode_convex_interpolation_preserves_zero_sign_violations_all_48_stations() -> None:
    doc = json.loads(V36_2_PATH.read_text(encoding="utf-8"))
    clim = doc["stage_a_soft_season"]["station_climatology_c"]
    for m_nm in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        pm = doc["modes"][m_nm]["physics_by_station_season"]
        for st in sorted(clim):
            pw, pc = pm.get(f"{st}:warm"), pm.get(f"{st}:cool")
            if pw is None or pc is None:
                continue
            for w in (0.0, 0.25, 0.50, 0.75, 1.0):
                p_soft = SS.interpolate_stage_a_params(pw, pc, w)
                sv, rv = SS.check_interpolated_vec_sign_violations(p_soft, evidence_mode=m_nm, base_art=doc)
                assert sv == 0 and rv == 0


def test_native_infer_v36_1_bit_exact_passthrough_and_v36_2_disabled_fail_closed() -> None:
    art_361 = json.loads(V36_1_PATH.read_text(encoding="utf-8"))
    art_362 = json.loads(V36_2_PATH.read_text(encoding="utf-8"))
    art_362_off = copy.deepcopy(art_362)
    art_362_off["stage_a_soft_season"]["enabled"] = False

    ordered = ["18°C or below", "19°C", "20°C", "21°C", "22°C", "23°C", "24°C", "25°C", "26°C or higher"]
    ivd = {
        "18°C or below": [None, 18.5], "19°C": [18.5, 19.5], "20°C": [19.5, 20.5],
        "21°C": [20.5, 21.5], "22°C": [21.5, 22.5], "23°C": [22.5, 23.5],
        "24°C": [23.5, 24.5], "25°C": [24.5, 25.5], "26°C or higher": [25.5, None],
    }
    p0 = [0.02, 0.05, 0.12, 0.22, 0.28, 0.17, 0.09, 0.03, 0.02]
    kw = dict(
        station_id="ZGGG", event_date="2026-10-10", evidence_mode="METAR_ONLY_NO_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=25.5,
        excluded_indices=[], is_integer_metar=True, tau=0.45, post_cut=0.0,
        c_fut_max_c=25.5, t_dev_c=0.4, rmax_c=22.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5, crit_trans=0.0,
        phi_mean=[0.0] * 29, x_scale_ua=[0.0] * 7, local_hour=11.0, peak_hour_local=14.0, hours_to_peak=3.0,
    )
    r_361 = seb_p1.infer(artifact=art_361, **kw)
    r_off = seb_p1.infer(artifact=art_362_off, **kw)
    r_on = seb_p1.infer(artifact=art_362, **kw)

    # Verify sealed inference schema passes canonical verification
    verify(r_361, seb_p1.INFERENCE_SCHEMA)
    verify(r_on, seb_p1.INFERENCE_SCHEMA)
    assert "soft_season_w_warm" not in r_361
    assert "soft_season_w_warm" not in r_off
    assert max(abs(a - b) for a, b in zip(r_361["probabilities_vec"], r_off["probabilities_vec"])) == 0.0
    assert 0.2 < r_on["soft_season_w_warm"] < 0.8
    assert abs(sum(r_on["probabilities_vec"]) - 1.0) < 1e-6

    # Native infer must match hook parity bit-for-bit
    with SS.soft_season_infer_hook(enabled=True):
        r_hook = seb_p1.infer(artifact=art_362, **kw)
    assert max(abs(a - b) for a, b in zip(r_on["probabilities_vec"], r_hook["probabilities_vec"])) == 0.0


def test_cutover_and_rollback_mos_bayes_config_seal_and_load_roundtrip(tmp_path: Path) -> None:
    base_doc = json.loads(PROD_CFG_PATH.read_text(encoding="utf-8"))
    art_362 = json.loads(V36_2_PATH.read_text(encoding="utf-8"))
    art_361 = json.loads(V36_1_PATH.read_text(encoding="utf-8"))

    # 1) Cutover seal -> v36.2
    doc_v362 = dict(base_doc)
    doc_v362.pop("content_sha256", None)
    doc_v362["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v36_2_softseason_sbv2.json"
    doc_v362["seb_artifact_content_sha256"] = str(art_362["content_sha256"])
    tmp_cfg = tmp_path / "mos_bayes_production_v1.json"
    tmp_cfg.write_text(json.dumps(sealed(doc_v362), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_362 = mbr.load_config(tmp_cfg)
    val_362 = mbr._load_cached_seb_artifact(V36_2_PATH, expected_sha256=loaded_362["seb_artifact_content_sha256"])
    assert val_362["artifact_version"] == "p0_seb_bayes_v36_2_softseason_sbv2"

    # 2) Rollback seal -> v36.1
    doc_v361 = dict(loaded_362)
    doc_v361.pop("content_sha256", None)
    doc_v361["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v36_1_sbv2_nextgen.json"
    doc_v361["seb_artifact_content_sha256"] = str(art_361["content_sha256"])
    tmp_cfg.write_text(json.dumps(sealed(doc_v361), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_361 = mbr.load_config(tmp_cfg)
    val_361 = mbr._load_cached_seb_artifact(V36_1_PATH, expected_sha256=loaded_361["seb_artifact_content_sha256"])
    assert val_361["content_sha256"] == art_361["content_sha256"]


def test_v36_3_probmix_artifact_schema_and_exact_law_of_total_variance() -> None:
    import math
    doc_363 = json.loads(V36_3_PATH.read_text(encoding="utf-8"))
    val = seb_p1.validate_artifact(doc_363, expected_sha256=doc_363["content_sha256"], strict_dual_mode_stage_a=True)
    assert len(seb_p1.stage_a_dual_mode_sign_violations(val)) == 0
    ss = doc_363["stage_a_soft_season"]
    assert ss["enabled"] is True and ss["mode"] == SS.EXACT_PROBMIX_MODE
    assert ss["decl_k"] == SS.DEFAULT_DECL_K and ss["therm_k"] == SS.DEFAULT_V36_3_THERM_K
    assert len(ss["station_climatology_c"]) == 48

    ordered = ["17°C or below", "18°C", "19°C", "20°C", "21°C", "22°C", "23°C", "24°C or higher"]
    ivd = {
        "17°C or below": [None, 17.5], "18°C": [17.5, 18.5], "19°C": [18.5, 19.5],
        "20°C": [19.5, 20.5], "21°C": [20.5, 21.5], "22°C": [21.5, 22.5],
        "23°C": [22.5, 23.5], "24°C or higher": [23.5, None],
    }
    p0 = [0.02, 0.05, 0.14, 0.28, 0.25, 0.15, 0.08, 0.03]
    kw = dict(
        station_id="KSFO", event_date="2026-10-25", evidence_mode="METAR_ONLY_NO_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=20.6,
        excluded_indices=[], is_integer_metar=True, tau=0.52, post_cut=0.0,
        c_fut_max_c=20.6, t_dev_c=0.3, rmax_c=19.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5, crit_trans=0.0,
        phi_mean=[0.0] * 29, x_scale_ua=[0.0] * 7, local_hour=13.0, peak_hour_local=15.0, hours_to_peak=2.0,
    )
    r_363 = seb_p1.infer(artifact=doc_363, **kw)
    verify(r_363, seb_p1.INFERENCE_SCHEMA)
    assert r_363["soft_season_mode"] == SS.EXACT_PROBMIX_MODE
    assert r_363["artifact_content_sha256"] == doc_363["content_sha256"]

    # Verify exact Law of Total Variance & exact mixture probabilities against pure warm/cool heads
    art_w = SS.strip_soft_and_force_season(doc_363, "KSFO", "2026-10-25", "METAR_ONLY_NO_SAT", "warm")
    art_c = SS.strip_soft_and_force_season(doc_363, "KSFO", "2026-10-25", "METAR_ONLY_NO_SAT", "cool")
    r_w = seb_p1.infer(artifact=art_w, **kw)
    r_c = seb_p1.infer(artifact=art_c, **kw)
    ww = SS.compute_soft_warm_weight("KSFO", "2026-10-25", 20.6, ss["station_climatology_c"], decl_k=3.5, therm_k=0.35)
    sig_ltv = math.sqrt(ww * r_w["sigma_fut_eff_c"] ** 2 + (1.0 - ww) * r_c["sigma_fut_eff_c"] ** 2 + ww * (1.0 - ww) * (r_w["mu_fut_c"] - r_c["mu_fut_c"]) ** 2)
    assert abs(r_363["sigma_fut_eff_c"] - sig_ltv) < 1e-8
    # Exact ProbMix must eliminate Jensen deficit relative to geometric mean sigma
    sig_geom = (r_w["sigma_fut_eff_c"] ** ww) * (r_c["sigma_fut_eff_c"] ** (1.0 - ww))
    assert r_363["sigma_fut_eff_c"] > sig_geom


def test_v36_3_cutover_and_rollback_to_v36_2_seal_roundtrip(tmp_path: Path) -> None:
    base_doc = json.loads(PROD_CFG_PATH.read_text(encoding="utf-8"))
    art_363 = json.loads(V36_3_PATH.read_text(encoding="utf-8"))
    art_362 = json.loads(V36_2_PATH.read_text(encoding="utf-8"))

    doc_363 = dict(base_doc)
    doc_363.pop("content_sha256", None)
    doc_363["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v36_3_probmix_sbv2.json"
    doc_363["seb_artifact_content_sha256"] = str(art_363["content_sha256"])
    tmp_cfg = tmp_path / "mos_bayes_production_v1.json"
    tmp_cfg.write_text(json.dumps(sealed(doc_363), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_363 = mbr.load_config(tmp_cfg)
    val_363 = mbr._load_cached_seb_artifact(V36_3_PATH, expected_sha256=loaded_363["seb_artifact_content_sha256"])
    assert val_363["artifact_version"] == "p0_seb_bayes_v36_3_probmix_sbv2"

    doc_362 = dict(loaded_363)
    doc_362.pop("content_sha256", None)
    doc_362["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v36_2_softseason_sbv2.json"
    doc_362["seb_artifact_content_sha256"] = str(art_362["content_sha256"])
    tmp_cfg.write_text(json.dumps(sealed(doc_362), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_362 = mbr.load_config(tmp_cfg)
    val_362 = mbr._load_cached_seb_artifact(V36_2_PATH, expected_sha256=loaded_362["seb_artifact_content_sha256"])
    assert val_362["content_sha256"] == art_362["content_sha256"]
