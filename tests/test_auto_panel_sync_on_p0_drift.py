"""Unit tests for automatic SHA256-triggered L2 evaluation panel chain refresh:
  _zero_leak_p0_timelines_v2 -> zero_leakage_panel_v2 -> live_regime_l2_clob_60d_current.pkl

Verifies all five mandatory invariants:
  1. < 0.1s fast-path no-op when live SEB + P0 SHA256s match manifests.
  2. Automatic full-chain refresh trigger when `p0_ngr_fit.json` SHA256 or records cache drifts.
  3. Single-flight POSIX `flock` prevents concurrent duplicate rebuilds (`PanelSyncBusyError`).
  4. Strictly read-only executor (`HOSTED_SWEEP_WRITE_DOMAIN["sync_l2_eval_panel"] == "none"`,
     zero SSOT writer slot usage, executable sweep script, dashboard P0 sync visibility).
  5. Fail-closed on unsupported future `feature_profile` BEFORE any upstream rebuild.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import build_live_regime_l2_v29_panel as sync_mod  # noqa: E402


def _setup_synced_fixture(tmp_path: Path, *, feat_prof: str = "v31_gfs_lowcloud_s1b_k1") -> dict[str, Path]:
    art_path = tmp_path / "p0_seb_bayes_v34.json"
    art_doc = {
        "posterior_version": "p0_seb_bayes_v34",
        "content_sha256": "a" * 64,
        "feature_profile": feat_prof,
    }
    art_path.write_text(json.dumps(art_doc), encoding="utf-8")

    mos_prod = tmp_path / "mos_bayes_production_v1.json"
    mos_prod.write_text(json.dumps({
        "posterior_version": "p0_seb_bayes_v34",
        "seb_artifact_path": str(art_path),
        "seb_artifact_content_sha256": "a" * 64,
    }), encoding="utf-8")

    p0_fit = tmp_path / "p0_ngr_fit.json"
    p0_fit.write_text(json.dumps({
        "fitted_at_utc": "2026-12-22T11:08:00Z",
        "families": ["ECMWF", "ECMWF_AIFS", "NOAA_GEFS", "NOAA_AIGEFS", "DWD_ICON_EPS", "ECCC_GEM", "GOOGLE_WN3"],
        "theta": [0.0] * 30,
        "walk_forward": {"verdict": "PASS"},
    }), encoding="utf-8")
    p0_sha = hashlib.sha256(p0_fit.read_bytes()).hexdigest()

    p0_recs = tmp_path / "p0_ngr_records_cache_v1.json"
    p0_recs.write_text(json.dumps({"schema": "p0_ngr_records_cache_v1", "station_days": {}}), encoding="utf-8")
    p0_fp = sync_mod.compute_p0_corpus_fingerprint(p0_recs)

    zl_panel = tmp_path / "zero_leakage_panel_v2.pkl"
    zl_panel.write_bytes(b"zl-panel-bytes")
    zl_manifest = tmp_path / "zero_leakage_panel_v2.manifest.json"
    zl_manifest.write_text(json.dumps({
        "built_at_utc": "2026-12-22T11:10:00Z",
        "p0_corpus_fingerprint": p0_fp,
        "p0_trigger_sha256": p0_sha,
        "p0_full_75d_unified": True,
        "p0_timeline_days": 75,
    }), encoding="utf-8")

    l2_panel = tmp_path / "live_regime_l2_clob_60d_v34.pkl"
    l2_panel.write_bytes(b"l2-panel-bytes")
    l2_manifest = tmp_path / "live_regime_l2_clob_current.json"
    l2_manifest.write_text(json.dumps({
        "schema": "live_regime_l2_clob_current_manifest_v1",
        "posterior_version": "p0_seb_bayes_v34",
        "artifact_sha256": "a" * 64,
        "feature_profile": feat_prof,
        "p0_fit_sha256": p0_sha,
        "p0_corpus_fingerprint": p0_fp,
        "p0_families": ["ECMWF", "ECMWF_AIFS", "NOAA_GEFS", "NOAA_AIGEFS", "DWD_ICON_EPS", "ECCC_GEM", "GOOGLE_WN3"],
        "p0_theta_dim": 30,
        "p0_full_75d_unified": True,
        "p0_timeline_days": 75,
        "panel_path": str(l2_panel),
    }), encoding="utf-8")

    return {
        "art": art_path,
        "mos": mos_prod,
        "p0_fit": p0_fit,
        "p0_recs": p0_recs,
        "zl_panel": zl_panel,
        "zl_manifest": zl_manifest,
        "l2_panel": l2_panel,
        "l2_manifest": l2_manifest,
        "lock": tmp_path / ".sync.lock",
    }


def test_fast_path_noop_under_100ms_when_seb_and_p0_sha256_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = _setup_synced_fixture(tmp_path)
    called: list[str] = []
    monkeypatch.setattr(sync_mod, "_refresh_zero_leakage_panel_v2", lambda **kw: called.append("zl"))
    monkeypatch.setattr(sync_mod, "build_l2_panel_for_artifact", lambda **kw: called.append("l2"))

    t0 = time.perf_counter()
    resolved = sync_mod.sync_active_l2_panel(
        auto_rebuild=True,
        mos_prod_path=fx["mos"],
        manifest_path=fx["l2_manifest"],
        p0_fit_path=fx["p0_fit"],
        p0_recs_path=fx["p0_recs"],
        zero_leak_panel_path=fx["zl_panel"],
        zero_leak_manifest_path=fx["zl_manifest"],
        lock_path=fx["lock"],
    )
    elapsed = time.perf_counter() - t0
    assert resolved == fx["l2_panel"]
    assert called == []
    assert elapsed < 0.1, f"expected <0.1s fast-path no-op, got {elapsed:.4f}s"


def test_p0_fit_sha256_drift_triggers_full_chain_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = _setup_synced_fixture(tmp_path)
    # Simulate a daily fit_p0_ngr update changing p0_ngr_fit.json SHA256
    fx["p0_fit"].write_text(json.dumps({
        "fitted_at_utc": "2026-12-23T03:36:00Z",
        "families": ["ECMWF", "ECMWF_AIFS", "NOAA_GEFS", "NOAA_AIGEFS", "DWD_ICON_EPS", "ECCC_GEM", "GOOGLE_WN3"],
        "theta": [0.1] * 30,
        "walk_forward": {"verdict": "PASS"},
    }), encoding="utf-8")
    new_p0_sha = hashlib.sha256(fx["p0_fit"].read_bytes()).hexdigest()

    events: list[tuple[str, dict[str, Any]]] = []

    def _fake_zl(*, p0_trigger_sha: str, workers: int = 3, force: bool = False) -> None:
        events.append(("zl", {"p0_trigger_sha": p0_trigger_sha, "workers": workers}))
        fx["zl_manifest"].write_text(json.dumps({
            "built_at_utc": "2026-12-23T03:40:00Z",
            "p0_corpus_fingerprint": sync_mod.compute_p0_corpus_fingerprint(fx["p0_recs"]),
            "p0_trigger_sha256": p0_trigger_sha,
            "p0_full_75d_unified": True,
            "p0_timeline_days": 75,
        }), encoding="utf-8")

    def _fake_l2(*, artifact_path: Path, expected_sha256: str | None = None, p0_meta: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
        events.append(("l2", {"p0_fit_sha256": (p0_meta or {}).get("p0_fit_sha256")}))
        return {"panel_path": str(fx["l2_panel"])}

    monkeypatch.setattr(sync_mod, "_refresh_zero_leakage_panel_v2", _fake_zl)
    monkeypatch.setattr(sync_mod, "build_l2_panel_for_artifact", _fake_l2)

    resolved = sync_mod.sync_active_l2_panel(
        auto_rebuild=True,
        mos_prod_path=fx["mos"],
        manifest_path=fx["l2_manifest"],
        p0_fit_path=fx["p0_fit"],
        p0_recs_path=fx["p0_recs"],
        zero_leak_panel_path=fx["zl_panel"],
        zero_leak_manifest_path=fx["zl_manifest"],
        lock_path=fx["lock"],
        workers=3,
    )
    assert resolved == fx["l2_panel"]
    assert [e[0] for e in events] == ["zl", "l2"]
    assert events[0][1] == {"p0_trigger_sha": new_p0_sha, "workers": 3}
    assert events[1][1] == {"p0_fit_sha256": new_p0_sha}


def test_single_flight_flock_prevents_concurrent_duplicate_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = _setup_synced_fixture(tmp_path)
    # Trigger drift so sync_active_l2_panel attempts to acquire the single-flight lock
    fx["p0_fit"].write_text(json.dumps({"fitted_at_utc": "2026-12-23T04:00:00Z"}), encoding="utf-8")

    called: list[str] = []
    monkeypatch.setattr(sync_mod, "_refresh_zero_leakage_panel_v2", lambda **kw: called.append("zl"))
    monkeypatch.setattr(sync_mod, "build_l2_panel_for_artifact", lambda **kw: called.append("l2"))

    # Hold exclusive POSIX lock in another open file descriptor
    holder = fx["lock"].open("a+", encoding="utf-8")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with pytest.raises(sync_mod.PanelSyncBusyError, match="panel_sync_lock_busy"):
            sync_mod.sync_active_l2_panel(
                auto_rebuild=True,
                mos_prod_path=fx["mos"],
                manifest_path=fx["l2_manifest"],
                p0_fit_path=fx["p0_fit"],
                p0_recs_path=fx["p0_recs"],
                zero_leak_panel_path=fx["zl_panel"],
                zero_leak_manifest_path=fx["zl_manifest"],
                lock_path=fx["lock"],
                non_blocking_lock=True,
            )
        assert called == []
    finally:
        fcntl.flock(holder.fileno(), fcntl.LOCK_UN)
        holder.close()


def test_fail_closed_on_unsupported_feature_profile_before_upstream_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = _setup_synced_fixture(tmp_path, feat_prof="v99_unsupported_future_profile")
    # Force drift so sync_active_l2_panel leaves fast-path
    fx["p0_fit"].write_text(json.dumps({"fitted_at_utc": "2026-12-23T05:00:00Z"}), encoding="utf-8")

    called: list[str] = []
    monkeypatch.setattr(sync_mod, "_refresh_zero_leakage_panel_v2", lambda **kw: called.append("zl"))
    monkeypatch.setattr(sync_mod, "build_l2_panel_for_artifact", lambda **kw: called.append("l2"))

    with pytest.raises(RuntimeError, match="unsupported_feature_profile_for_l2_panel_builder"):
        sync_mod.sync_active_l2_panel(
            auto_rebuild=True,
            mos_prod_path=fx["mos"],
            manifest_path=fx["l2_manifest"],
            p0_fit_path=fx["p0_fit"],
            p0_recs_path=fx["p0_recs"],
            zero_leak_panel_path=fx["zl_panel"],
            zero_leak_manifest_path=fx["zl_manifest"],
            lock_path=fx["lock"],
        )
    assert called == []


def test_read_only_executor_wiring_and_dashboard_p0_sync_visibility(tmp_path: Path) -> None:
    import calibration_dashboard as C  # noqa: PLC0415
    from scripts import weather_basket_yes_daemon as daemon  # noqa: PLC0415

    # 1. Strictly read-only writer-independent executor (zero SSOT writer slot usage)
    sweep_names = [row[0] for row in daemon.HOSTED_SWEEPS]
    assert "sync_l2_eval_panel" in sweep_names
    assert daemon.HOSTED_SWEEP_WRITE_DOMAIN.get("sync_l2_eval_panel") == "none"
    assert daemon.HOSTED_SWEEP_WRITE_DOMAIN.get("fit_p0_ngr") == "none"
    assert "sync_l2_eval_panel" in daemon.WRITER_INDEPENDENT_SWEEPS
    assert daemon.sweep_finish_serves_writer_turn("sync_l2_eval_panel") is False

    # 2. Sweep script exists, is executable, enforces OMP_NUM_THREADS=1 and single_instance
    sweep_sh = ROOT / "scripts" / "sync_l2_eval_panel_sweep.sh"
    assert sweep_sh.is_file()
    assert bool(sweep_sh.stat().st_mode & stat.S_IXUSR)
    sh_txt = sweep_sh.read_text(encoding="utf-8")
    assert "OMP_NUM_THREADS=1" in sh_txt
    assert "single_instance sync_l2_eval_panel" in sh_txt
    assert "--auto --non-blocking-lock" in sh_txt

    # 3. build_zero_leakage_panel_v2 fingerprint matches & supports 7-family GOOGLE_WN3
    zl_src = (ROOT / "scripts" / "build_zero_leakage_panel_v2.py").read_text(encoding="utf-8")
    assert "fpn.with_wn3_family" in zl_src

    # 4. Dashboard collect_l2_eval_panel surfaces p0_fit_sha256 drift cleanly
    fx = _setup_synced_fixture(tmp_path)
    arch_dir = tmp_path / "l2_arch"
    arch_dir.mkdir()
    collect_fn = C.collect_l2_eval_panel
    synced = collect_fn(
        manifest_path=fx["l2_manifest"],
        prod_cfg_path=fx["mos"],
        archive_dir=arch_dir,
        p0_fit_path=fx["p0_fit"],
    )
    assert synced["in_sync"] is True
    assert synced["p0_in_sync"] is True
    assert "p0_fit_sha256_mismatch" not in synced["mismatch_reasons"]

    # Mutate p0_ngr_fit.json -> dashboard flags p0_fit_sha256_mismatch
    fx["p0_fit"].write_text(json.dumps({"fitted_at_utc": "2026-12-23T06:00:00Z"}), encoding="utf-8")
    drifted = collect_fn(
        manifest_path=fx["l2_manifest"],
        prod_cfg_path=fx["mos"],
        archive_dir=arch_dir,
        p0_fit_path=fx["p0_fit"],
    )
    assert drifted["in_sync"] is False
    assert drifted["p0_in_sync"] is False
    assert "p0_fit_sha256_mismatch" in drifted["mismatch_reasons"]


def test_unified_75d_p0_timelines_cache_hit_and_fail_closed_leak_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pickle  # noqa: PLC0415
    import build_zero_leakage_panel_v2 as bzl  # noqa: PLC0415
    from bayes_basket_target import p0_ngr as NGR  # noqa: PLC0415

    # 1. Legacy manifest missing p0_full_75d_unified MUST be flagged stale in both sync checkers
    fx = _setup_synced_fixture(tmp_path)
    zl_doc = json.loads(fx["zl_manifest"].read_text(encoding="utf-8"))
    zl_doc.pop("p0_full_75d_unified", None)
    fx["zl_manifest"].write_text(json.dumps(zl_doc), encoding="utf-8")
    ok_zl, info_zl = bzl.is_zero_leakage_panel_in_sync(
        p0_corpus_fp=zl_doc["p0_corpus_fingerprint"],
        p0_trigger_sha=zl_doc["p0_trigger_sha256"],
        out_pkl=fx["zl_panel"],
        out_manifest=fx["zl_manifest"],
    )
    assert ok_zl is False
    assert info_zl["reason"] == "p0_full_75d_not_unified"

    called: list[str] = []
    monkeypatch.setattr(sync_mod, "_refresh_zero_leakage_panel_v2", lambda **kw: called.append("zl"))
    monkeypatch.setattr(
        sync_mod,
        "build_l2_panel_for_artifact",
        lambda **kw: (called.append("l2"), {"panel_path": str(fx["l2_panel"])})[1],
    )
    sync_mod.sync_active_l2_panel(
        auto_rebuild=True,
        mos_prod_path=fx["mos"],
        manifest_path=fx["l2_manifest"],
        p0_fit_path=fx["p0_fit"],
        p0_recs_path=fx["p0_recs"],
        zero_leak_panel_path=fx["zl_panel"],
        zero_leak_manifest_path=fx["zl_manifest"],
        lock_path=fx["lock"],
    )
    assert called == ["zl", "l2"]

    # 2. Unified 75d P0 timelines cache hit keyed by (p0_trigger_sha256, p0_families, p0_full_75d_unified=True)
    cache_pkl = tmp_path / "_zero_leak_p0_timelines_v2.pkl"
    fake_fp = "fp_unified_test"
    fake_sha = "sha_unified_test"
    sample_tl = {
        ("KLAX", "2026-10-02"): {
            "ts": [1790920000.0],
            "items": [{
                "ordered": ["20C", "21C"],
                "ivs": [(None, 20.5), (20.5, None)],
                "p0_u": [0.4, 0.6],
                "p0_mu": 20.6,
                "src": "p0_ngr_unified_strict_wf_near",
                "decision_ts": 1790920000.0,
            }],
        }
    }
    with cache_pkl.open("wb") as fh:
        pickle.dump({
            "timelines": sample_tl,
            "p0_full_75d_unified": True,
            "p0_continuous_mu_v1": True,
            "p0_morn0730_included": True,
            "p0_timeline_days": 75,
            "n_unified_snaps": 9999,
            "p0_corpus_fingerprint": fake_fp,
            "p0_trigger_sha256": fake_sha,
            "p0_families": list(NGR.FAMILIES),
        }, fh)
    loaded = bzl.build_strict_p0_timelines(
        {"KLAX": "America/Los_Angeles"},
        force_rebuild=False,
        p0_corpus_fp=fake_fp,
        p0_trigger_sha=fake_sha,
        cache_path=cache_pkl,
    )
    assert loaded == sample_tl

    # 3. Fail-closed future-leak guard in lookup_p0_asof
    leaked_tl = {
        ("KLAX", "2026-10-02"): {
            "ts": [1790920000.0],
            "items": [{"decision_ts": 1790925000.0}],  # decision_ts > ts (corrupted/leaked)
        }
    }
    with pytest.raises(AssertionError, match="P0_FUTURE_LEAK"):
        bzl.lookup_p0_asof(leaked_tl, "KLAX", "2026-10-02", 1790920000.0)
    # Causal query strictly before first snapshot returns None (never peeks future!)
    assert bzl.lookup_p0_asof(sample_tl, "KLAX", "2026-10-02", 1790919999.0) is None
    assert bzl.lookup_p0_asof(sample_tl, "KLAX", "2026-10-02", 1790920000.0) is not None
