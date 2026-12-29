from __future__ import annotations

import ast
import json
from pathlib import Path
import numpy as np
import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import stage_b_runtime as sb_rt
import scripts.fit_stage_b as fsb

ROOT = Path(__file__).resolve().parents[1]


def test_theta16_bounds_and_roundtrip_on_active_stage_a() -> None:
    sa_art, _ = fsb.load_base_stage_a_artifact()
    theta0 = sb_rt.extract_baseline_theta16_from_stage_a(sa_art)
    assert theta0.shape == (16,)
    # Active Stage-A baseline parameters must sit inside physical monotone bounds with zero clamping drift
    clamped = sb_rt.clamp_theta16(theta0)
    np.testing.assert_allclose(theta0, clamped, atol=1e-12)

    template_sbv2 = seb_p1.extract_stage_b_v2_params(sa_art) or {}
    s3_fs, s3_mo, sbv2 = sb_rt.unpack_theta16(theta0, template_sbv2=template_sbv2)
    assert len(s3_fs) == 11 and len(s3_mo) == 11
    assert s3_fs[3] == 0.0 and s3_mo[3] == 0.0
    assert s3_mo[4] >= s3_fs[4] - 1e-12
    np.testing.assert_allclose(s3_fs, sa_art["modes"]["FULL_SAT"]["pooling_s3_global"], atol=1e-12)
    np.testing.assert_allclose(s3_mo, sa_art["modes"]["METAR_ONLY_NO_SAT"]["pooling_s3_global"], atol=1e-12)
    for k in ("kappa_prec", "alpha_decay", "c_temp_mis", "gamma_p0", "gamma_pseb"):
        assert abs(float(sbv2[k]) - float(template_sbv2[k])) < 1e-12


def test_pointer_disabled_or_stage_a_mismatch_zero_interrupt_fallback(tmp_path: Path) -> None:
    sa_art, _ = fsb.load_base_stage_a_artifact()
    sb_rt.clear_stage_b_runtime_cache()

    ptr_p = tmp_path / "stage_b_active_pointer.json"
    fit_p = tmp_path / "stage_b_fit_v1.json"

    # 1. Missing pointer -> untouched base artifact
    doc, status = sb_rt.resolve_active_stage_b_fit(sa_art, pointer_path=ptr_p)
    assert doc is None and status == "pointer_absent"
    over0, info0 = sb_rt.maybe_overlay_active_stage_b(sa_art, pointer_path=ptr_p)
    assert info0["active"] is False and over0["content_sha256"] == sa_art["content_sha256"]

    # 2. Build a valid Stage-B fit artifact bound to `sa_art`
    theta0 = sb_rt.extract_baseline_theta16_from_stage_a(sa_art).copy()
    theta_mod = theta0.copy()
    theta_mod[11] = min(theta0[11] + 0.05, sb_rt.THETA_16_BOUNDS[11][1])
    s3_fs, s3_mo, sbv2 = sb_rt.unpack_theta16(theta_mod, template_sbv2=seb_p1.extract_stage_b_v2_params(sa_art))
    fit_doc = sb_rt.seal_stage_b_fit_doc(
        {
            "schema": sb_rt.STAGE_B_FIT_SCHEMA,
            "fitted_at_utc": "2026-12-28T18:00:00Z",
            "bound_stage_a_sha256": str(sa_art["content_sha256"]),
            "bound_stage_a_version": str(sa_art["posterior_version"]),
            "window_days": 60,
            "train_start_day": "2026-10-29",
            "train_end_day": "2026-12-27",
            "n_days": 60,
            "n_frames": 32000,
            "parameter_names": list(sb_rt.THETA_16_NAMES),
            "theta_16": [float(x) for x in theta_mod],
            "baseline_theta_16": [float(x) for x in theta0],
            "modes": {
                "FULL_SAT": {"pooling_s3_global": s3_fs, "stage_b_s_nar": 0.0, "stage_b_s_ent": 0.0},
                "METAR_ONLY_NO_SAT": {"pooling_s3_global": s3_mo, "stage_b_s_nar": 0.0, "stage_b_s_ent": 0.0},
            },
            "stage_b_v2_params": sbv2,
            "walk_forward_gate": {
                "verdict": "PASS",
                "max_train_end_minus_eval_day": -1,
                "delta_p1_ll_bps": -1.25,
                "delta_ece_bps": -2.0,
                "max_cluster5_delta_p1_ll_bps": 1.5,
                "cluster5_gate_pass": True,
            },
        }
    )
    fit_p.write_text(json.dumps(fit_doc, sort_keys=True), encoding="utf-8")

    # 3. Pointer disabled -> untouched base artifact
    sb_rt.write_stage_b_active_pointer(fit_artifact_path=fit_p, pointer_path=ptr_p, enabled=False)
    doc_dis, st_dis = sb_rt.resolve_active_stage_b_fit(sa_art, pointer_path=ptr_p)
    assert doc_dis is None and st_dis == "pointer_disabled"

    # 4. Pointer enabled -> overlays Stage-B, reseals cleanly for `mos_bayes_materializer`, keeps Stage-A & D3 intact!
    sb_rt.write_stage_b_active_pointer(fit_artifact_path=fit_p, pointer_path=ptr_p, enabled=True)
    over1, info1 = sb_rt.maybe_overlay_active_stage_b(sa_art, pointer_path=ptr_p)
    assert info1["active"] is True
    assert over1["content_sha256"] != sa_art["content_sha256"]
    assert over1["base_stage_a_content_sha256"] == sa_art["content_sha256"]
    assert over1["decoupled_stage_b_sha256"] == fit_doc["content_sha256"]
    assert over1["modes"]["FULL_SAT"]["d3_temp_params"] == sa_art["modes"]["FULL_SAT"]["d3_temp_params"]
    assert (
        over1["modes"]["FULL_SAT"]["physics_by_station_season"]
        == sa_art["modes"]["FULL_SAT"]["physics_by_station_season"]
    )
    assert float(over1["stage_b_v2_params"]["kappa_prec"]) == pytest.approx(float(theta_mod[11]))
    # Must pass `seb_p1.validate_artifact` required by `mos_bayes_materializer.build_result`
    seb_p1.validate_artifact(over1, expected_sha256=over1["content_sha256"])

    # 5. Stage-A SHA256 upgrade mismatch -> zero-interrupt automatic fallback to embedded Stage-B!
    upgraded_sa = dict(sa_art)
    upgraded_sa["content_sha256"] = "f" * 64
    doc_mis, st_mis = sb_rt.resolve_active_stage_b_fit(upgraded_sa, pointer_path=ptr_p)
    assert doc_mis is None and st_mis == "stage_a_sha256_mismatch_fallback"
    over_mis, info_mis = sb_rt.maybe_overlay_active_stage_b(upgraded_sa, pointer_path=ptr_p)
    assert info_mis["active"] is False and over_mis["content_sha256"] == "f" * 64


def test_full_fusion_16p_fitter_bounds_and_strict_lt_day_walkforward(tmp_path: Path) -> None:
    rng = np.random.default_rng(123)
    sa_art, _ = fsb.load_base_stage_a_artifact()
    anchor = sb_rt.extract_baseline_theta16_from_stage_a(sa_art)

    # Construct 20 days x 20 frames = 400 synthetic fine-grid rows
    n_days = 20
    per_day = 20
    N = n_days * per_day
    G = 169
    K = 6
    x_grid = np.linspace(-3.0, 9.0, G)[None, :]
    mu_true = rng.uniform(1.5, 4.5, size=(N, 1))
    sig_true = rng.uniform(0.7, 1.4, size=(N, 1))
    fu_single = 1.0 / (1.0 + np.exp(-(x_grid - mu_true) / (0.6 * sig_true)))
    fu4 = np.zeros((N, 4, G), dtype=np.float32)
    fu4[:, 0, :] = fu_single.astype(np.float32)
    wh4 = np.zeros((N, 4), dtype=np.float64)
    wh4[:, 0] = 1.0

    shi = np.full((N, 12), 1e6, dtype=np.float64)
    for b in range(K - 1):
        shi[:, b] = float(b + 1)
    p0_L = np.zeros((N, 12), dtype=np.float64)
    p0_L[:, :K] = 1.0 / K
    lm = np.zeros((N, 12), dtype=bool)
    lm[:, :K] = True

    day_list = [f"2026-11-{1 + (i // per_day):02d}" for i in range(N)]
    st_list = ["KLGA" if (i % 2 == 0) else "ZUUU" for i in range(N)]
    c5_list = ["C1_COAST" if (i % 2 == 0) else "C2_BASIN" for i in range(N)]

    bg = {
        "x0": np.full(N, -3.0, dtype=np.float64),
        "dx": np.full(N, 12.0 / (G - 1), dtype=np.float64),
        "w_bin": np.ones(N, dtype=np.float64),
        "Fu_4": fu4,
        "wh_4": wh4,
        "shi": shi,
        "p0_L": p0_L,
        "mu0_L": np.full(N, 3.0, dtype=np.float64),
        "sig0_L": np.full(N, 1.5, dtype=np.float64),
        "k_cnt": np.full(N, K, dtype=np.int64),
        "lm": lm,
        "b0": np.zeros(N, dtype=np.int64),
        "n_live": np.full(N, K, dtype=np.int64),
        "tv": rng.uniform(0.15, 0.85, size=N),
        "g_pk": rng.uniform(0.0, 0.5, size=N),
        "wi": np.clip(np.floor(mu_true[:, 0]).astype(np.int64), 0, K - 1),
        "has_full_sat": (np.arange(N) % 3 != 0),
        "H": np.full(N, 14, dtype=np.int32),
    }
    meta = {
        "bound_stage_a_sha256": str(sa_art["content_sha256"]),
        "bound_stage_a_version": str(sa_art["posterior_version"]),
        "p0_corpus_fingerprint": "synthetic_fp",
        "p0_v17_variant": "v17_8_test",
        "n_total": N,
        "n_days": n_days,
        "min_day": day_list[0],
        "max_day": day_list[-1],
        "d3_params": None,
        "d3_c_nar": 0.85,
        "st_list": st_list,
        "day_list": day_list,
        "c5_list": c5_list,
    }

    fit_doc = fsb.run_strict_rolling_stage_b_walkforward_and_fit(
        sa_art,
        bg,
        meta,
        window_days=15,
        min_train_days=10,
        prior_strength=0.01,
        wf_ledger_cache=tmp_path / "wf_ledger.pkl",
        force_refit_wf=True,
        workers=1,
    )
    sb_rt.validate_stage_b_fit_artifact(fit_doc, require_pass_verdict=False)
    assert fit_doc["walk_forward_gate"]["max_train_end_minus_eval_day"] == -1
    th = fit_doc["theta_16"]
    for j, (lo, hi) in enumerate(sb_rt.THETA_16_BOUNDS):
        assert lo - 1e-9 <= th[j] <= hi + 1e-9


@pytest.mark.parametrize(
    "rel_path",
    [
        "bayes_basket_target/stage_b_runtime.py",
        "bayes_basket_target/incremental_closed_days.py",
        "bayes_basket_target/stage_a_corpus_sync.py",
        "scripts/fit_stage_b.py",
        "scripts/sync_stage_a_2yr_corpus.py",
    ],
)
def test_stage_ab_modules_never_open_writable_sqlite(rel_path: str) -> None:
    import re

    src = (ROOT / rel_path).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "connect"
        ):
            kw_names = {kw.arg for kw in node.keywords}
            assert "uri" in kw_names, f"{rel_path}:{node.lineno} sqlite3.connect missing uri=True"
    assert not re.search(
        r"\b(?:INSERT\s+INTO|UPDATE\s+[A-Za-z0-9_]+\s+SET|DELETE\s+FROM|CREATE\s+TABLE|DROP\s+TABLE)\b",
        src,
        re.IGNORECASE,
    )


def test_runtime_and_l2_panel_sync_hooks_respect_decoupled_stage_b_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bayes_basket_target import mos_bayes_runtime as mbr
    import build_live_regime_l2_v29_panel as b29

    sa_art, sa_path = fsb.load_base_stage_a_artifact()
    ptr_p = tmp_path / "stage_b_active_pointer.json"
    monkeypatch.setattr(sb_rt, "DEFAULT_STAGE_B_POINTER_PATH", ptr_p)
    sb_rt.clear_stage_b_runtime_cache()

    # 1. With pointer absent, `mos_bayes_runtime._load_cached_seb_artifact` returns untouched Stage-A
    loaded0 = mbr._load_cached_seb_artifact(sa_path, expected_sha256=str(sa_art["content_sha256"]))
    assert loaded0["content_sha256"] == sa_art["content_sha256"]
    assert "decoupled_stage_b_sha256" not in loaded0

    # 2. Activate pointer to our real staged `stage_b_fit_v1.json` in `tmp_path`
    real_fit_p = sb_rt.DEFAULT_STAGE_B_FIT_PATH
    assert real_fit_p.is_file()
    real_fit_doc = json.loads(real_fit_p.read_text(encoding="utf-8"))
    if real_fit_doc["bound_stage_a_sha256"] == sa_art["content_sha256"] and real_fit_doc["walk_forward_gate"]["verdict"] == "PASS":
        sb_rt.write_stage_b_active_pointer(fit_artifact_path=real_fit_p, pointer_path=ptr_p, enabled=True)
        loaded1 = mbr._load_cached_seb_artifact(sa_path, expected_sha256=str(sa_art["content_sha256"]))
        assert loaded1["decoupled_stage_b_sha256"] == real_fit_doc["content_sha256"]
        assert loaded1["base_stage_a_content_sha256"] == sa_art["content_sha256"]
        seb_p1.validate_artifact(loaded1, expected_sha256=loaded1["content_sha256"])

        active_info = b29.resolve_active_seb_artifact()
        assert active_info["stage_b_fit_sha256"] == real_fit_doc["content_sha256"]


def test_bounded_le1215_p0_fingerprint_invariance_to_post_cutoff_daily_appends(tmp_path: Path) -> None:
    from bayes_basket_target import incremental_closed_days as icd
    import build_zero_leakage_panel_v2 as bzlp

    recs_p = tmp_path / "p0_recs.json"
    det_p = tmp_path / "p0_det.json"
    base_doc = {
        "station_days": {
            "KSFO|2026-12-15": {
                "y_c": 16.2,
                "records": [{"day": "2026-12-15", "band": "near", "y_c": 16.2}],
            }
        }
    }
    det_doc = {"stations": {"KSFO": [["2026-12-15", 16.2, {"ECMWF_IFS": 16.0}]]}}
    recs_p.write_text(json.dumps(base_doc), encoding="utf-8")
    det_p.write_text(json.dumps(det_doc), encoding="utf-8")

    fp_le_0 = bzlp.compute_p0_bounded_le1215_fingerprint(recs_p, det_p, max_day="2026-12-15")
    fp_all_0 = bzlp.compute_p0_corpus_fingerprint(recs_p)

    # Appending newly closed > 2026-12-15 days rotates full corpus fp, while bounded <=12-15 fp stays bit-identical
    base_doc["station_days"]["KSFO|2026-12-28"] = {
        "y_c": 14.8,
        "records": [{"day": "2026-12-28", "band": "near", "y_c": 14.8}],
    }
    det_doc["stations"]["KSFO"].append(["2026-12-28", 14.8, {"ECMWF_IFS": 15.1}])
    recs_p.write_text(json.dumps(base_doc), encoding="utf-8")
    det_p.write_text(json.dumps(det_doc), encoding="utf-8")

    fp_le_1 = bzlp.compute_p0_bounded_le1215_fingerprint(recs_p, det_p, max_day="2026-12-15")
    fp_all_1 = bzlp.compute_p0_corpus_fingerprint(recs_p)
    assert fp_all_1 != fp_all_0
    assert fp_le_1 == fp_le_0
    assert len(icd.compute_p0_arch_fingerprint()) == 64

    # Mutating any <= 2026-12-15 record MUST rotate the bounded <=12-15 fingerprint
    base_doc["station_days"]["KSFO|2026-12-15"]["y_c"] = 16.5
    recs_p.write_text(json.dumps(base_doc), encoding="utf-8")
    fp_le_2 = bzlp.compute_p0_bounded_le1215_fingerprint(recs_p, det_p, max_day="2026-12-15")
    assert fp_le_2 != fp_le_0
