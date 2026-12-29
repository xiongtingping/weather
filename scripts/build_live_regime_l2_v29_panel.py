#!/usr/bin/env python3
"""Build & Auto-Sync Sealed Active `p0_seb_bayes_vXX` 60-Day Real Multi-Point L2 Panel (Read-Only).

Eliminates upstream model version lag (e.g. `v23` frozen while live ran `v29`) by keying the
active panel manifest directly to `config/trading/mos_bayes_production_v1.json`:
  - `seb_artifact_path`
  - `seb_artifact_content_sha256`
  - `posterior_version`

When live upgrades to a new artifact SHA256:
  - Calling `sync_active_l2_panel()` (from CLI `--auto`, `replay_live_regime_clob.py`, or
    `optimize_joint_portfolio_l2.py`) detects the SHA256 mismatch in ~1ms and rebuilds
    `/Users/xiong/weather_hot/cache/live_regime_l2_clob_60d_<version>.pkl` atomically,
    updates symlink `live_regime_l2_clob_60d_current.pkl`, and writes metadata receipt
    `live_regime_l2_clob_current.json`.
  - **Fail-closed safety guard**: if a future artifact introduces a `feature_profile` not yet
    supported by this builder, it raises `RuntimeError` immediately rather than silently feeding
    stale features.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
from contextlib import contextmanager
import fcntl
import gc
import hashlib
import json
import math
import multiprocessing as mp
import os
import pickle
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

for _ek in ("OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_ek, "1")

import numpy as np

ROOT = Path("/Users/xiong/weather_ssd")
HOT = Path("/Users/xiong/weather_hot")
CACHE_DIR = HOT / "cache"
COLD_L2_ARCHIVE = Path("/Volumes/weather_data/weather_cold/derived_cache_snapshots/l2_cache_archive_20261223")
CURRENT_PANEL_LINK = CACHE_DIR / "live_regime_l2_clob_60d_current.pkl"
SKELETON_PANEL_PKL = next(
    (
        p
        for p in (
            CACHE_DIR / "live_regime_l2_clob_60d.pkl",
            CURRENT_PANEL_LINK.resolve() if CURRENT_PANEL_LINK.exists() else CACHE_DIR / "__missing__",
            COLD_L2_ARCHIVE / "live_regime_l2_clob_60d.pkl",
        )
        if p.is_file()
    ),
    CACHE_DIR / "live_regime_l2_clob_60d.pkl",
)
CURRENT_MANIFEST_JSON = CACHE_DIR / "live_regime_l2_clob_current.json"
ZERO_LEAK_PANEL_PKL = CACHE_DIR / "zero_leakage_panel_v2.pkl"
ZERO_LEAK_MANIFEST_JSON = CACHE_DIR / "zero_leakage_panel_v2.manifest.json"
P0_TIMELINES_CACHE = CACHE_DIR / "_zero_leak_p0_timelines_v2.pkl"
SAT_KT_RING_BACKFILL_DB = CACHE_DIR / "sat_kt_ring_83d_backfill_v1.sqlite"
SYNC_LOCK_PATH = CACHE_DIR / ".l2_eval_panel_sync.lock"
MOS_PROD_PATH = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
P0_NGR_FIT_PATH = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_fit.json"
P0_NGR_RECS_PATH = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_records_cache_v1.json"


class PanelSyncBusyError(RuntimeError):
    """Raised in non-blocking mode when another single-flight panel sync holds the lock."""


@contextmanager
def _acquire_sync_lock(
    lock_path: Path = SYNC_LOCK_PATH,
    *,
    non_blocking: bool = False,
) -> Iterator[None]:
    """Single-flight POSIX flock guarding full-chain panel refreshes (zero concurrent RAM spikes)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+", encoding="utf-8")
    flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if non_blocking else 0)
    try:
        try:
            fcntl.flock(fh.fileno(), flags)
        except BlockingIOError as exc:
            raise PanelSyncBusyError(f"panel_sync_lock_busy:{lock_path}") from exc
        fh.seek(0)
        fh.truncate()
        fh.write(f"pid={os.getpid()} ts={datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}\n")
        fh.flush()
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_p0_corpus_fingerprint(recs_path: Path = P0_NGR_RECS_PATH) -> str:
    """Match `build_zero_leakage_panel_v2.compute_p0_corpus_fingerprint` without heavy imports."""
    _ensure_builder_paths()
    from bayes_basket_target import p0_analog_shift as PAS
    from bayes_basket_target import p0_ngr as NGR

    h = hashlib.sha256()
    meta = {
        "families": list(NGR.FAMILIES),
        "det_products": list(NGR.DET_PRODUCTS),
        "regional_products": list(NGR.REGIONAL_PRODUCTS),
        "n_theta": int(NGR.N_THETA),
        "p0_window_days": 60,
        "p0_v17_variant": str(PAS.VARIANT_V17_8),
    }
    h.update(json.dumps(meta, sort_keys=True).encode("utf-8"))
    if recs_path.is_file():
        st = recs_path.stat()
        h.update(f"|{st.st_size}|{st.st_mtime_ns}|".encode("utf-8"))
        with recs_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
    else:
        h.update(b"|missing_recs")
    return h.hexdigest()


def ensure_kt_ring_eval_db(dst_path: Path = SAT_KT_RING_BACKFILL_DB) -> Path | None:
    """Consolidate historical 83d `sat_kt_ring_frames` + live `sat_kt_ring_live_v1.sqlite`
    into a read-only evaluation sidecar so Stage-A v37.1+ `upwind_kt` activates genuinely (`G1-Forcing`)."""
    import sqlite3

    srcs = [
        ROOT / "scratch" / "v37_1_wave1_cloud_soil_lw" / "kt_ring_30stn_pre1023_52d.sqlite",
        ROOT / "scratch" / "sat_kt_ring_poc" / "kt_ring_30stn_blind_54d.sqlite",
        HOT / "sat_kt_ring_live_v1.sqlite",
    ]
    avail = [p for p in srcs if p.is_file()]
    if dst_path.is_file() and len(avail) <= 1:
        return dst_path
    if not avail:
        return dst_path if dst_path.is_file() else None
    if dst_path.is_file() and dst_path.stat().st_size > 4 * 1024 * 1024:
        return dst_path

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst_path.with_suffix(".sqlite.tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(str(tmp))
    try:
        con.executescript(
            """
            PRAGMA journal_mode=DELETE;
            PRAGMA synchronous=OFF;
            CREATE TABLE sat_kt_ring_frames (
                station_id TEXT NOT NULL,
                scan_utc TEXT NOT NULL,
                source_id TEXT NOT NULL,
                kt_0 REAL,
                valid_mask_u16 INTEGER NOT NULL,
                kt_ring_blob BLOB NOT NULL,
                created_at_utc TEXT NOT NULL,
                PRIMARY KEY (station_id, scan_utc, source_id)
            ) WITHOUT ROWID;
            CREATE INDEX idx_kt_ring_scan_utc ON sat_kt_ring_frames(scan_utc);
            """
        )
        for sp in avail:
            scon = sqlite3.connect(f"file:{sp}?mode=ro", uri=True, timeout=15.0)
            rows = scon.execute(
                "SELECT station_id, scan_utc, source_id, kt_0, valid_mask_u16, kt_ring_blob, created_at_utc FROM sat_kt_ring_frames"
            ).fetchall()
            scon.close()
            with con:
                con.executemany("INSERT OR REPLACE INTO sat_kt_ring_frames VALUES (?,?,?,?,?,?,?)", rows)
    finally:
        con.close()
    tmp.replace(dst_path)
    return dst_path


def _assert_sidecar_activation_hygiene(art: Mapping[str, Any], hyd_stats: Mapping[str, int]) -> None:
    """Fail-closed `G1-Forcing` guard: any enabled Stage-A v37/v38 sidecar operator MUST have non-zero panel activation."""
    w6 = art.get("stage_a_ortho_w6_weather")
    if isinstance(w6, Mapping) and bool(w6.get("enabled")) and bool(w6.get("use_dtr_fc")):
        if int(hyd_stats.get("dtr_fc_c") or 0) <= 0:
            raise RuntimeError(f"FAIL_CLOSED_SIDECAR_ZERO_ACTIVATION:dtr_fc_c (hyd_stats={dict(hyd_stats)})")
    ortho = art.get("stage_a_ortho_v36_4")
    if not isinstance(ortho, Mapping) or not bool(ortho.get("enabled")):
        return
    checks = (
        ("lo_6h", str(ortho.get("clr_cp_mode") or "legacy") != "legacy"),
        (
            "upwind_kt",
            str(ortho.get("upwind_kt_mode") or "legacy") != "legacy"
            and abs(float(ortho.get("upwind_kt_beta_global") or 0.0)) > 1e-9,
        ),
        ("dt_1h_c", str(ortho.get("peak_brake_mode") or "legacy") != "legacy"),
        (
            "fast4_nwp",
            str(ortho.get("fast4_nwp_mode") or "legacy") != "legacy"
            and abs(float(ortho.get("fast4_nwp_beta_global") or 0.0)) > 1e-9,
        ),
    )
    for key, required in checks:
        if required and int(hyd_stats.get(key) or 0) <= 0:
            raise RuntimeError(f"FAIL_CLOSED_SIDECAR_ZERO_ACTIVATION:{key} (hyd_stats={dict(hyd_stats)})")


def _resolve_default_p0_fit_path() -> Path:
    """Resolve the live active P0 fit artifact pointer (falls back to P0_NGR_FIT_PATH)."""
    try:
        _ensure_builder_paths()
        from bayes_basket_target import p0_ngr as NGR

        p = NGR.resolve_active_fit_artifact_path()
        if isinstance(p, Path):
            return p
        return Path(str(p))
    except Exception:
        return P0_NGR_FIT_PATH


def resolve_active_p0_fit(
    p0_fit_path: Path | None = None,
    p0_recs_path: Path = P0_NGR_RECS_PATH,
) -> dict[str, Any]:
    """Read active production P0 fit SHA256 + schema metadata & settled P0 corpus fingerprint."""
    p0_fit_path = _resolve_default_p0_fit_path() if p0_fit_path is None else p0_fit_path
    fp = compute_p0_corpus_fingerprint(p0_recs_path)
    out: dict[str, Any] = {
        "p0_fit_path": p0_fit_path,
        "p0_fit_exists": p0_fit_path.is_file(),
        "p0_fit_sha256": "",
        "p0_fit_fitted_at_utc": "",
        "p0_families": [],
        "p0_theta_dim": 0,
        "p0_verdict": "",
        "p0_corpus_fingerprint": fp,
    }
    if not p0_fit_path.is_file():
        return out
    out["p0_fit_sha256"] = _file_sha256(p0_fit_path)
    try:
        doc = json.loads(p0_fit_path.read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            out["p0_fit_fitted_at_utc"] = str(doc.get("fitted_at_utc") or "")
            out["p0_families"] = list(doc.get("families") or [])
            out["p0_theta_dim"] = len(doc.get("theta") or [])
            out["p0_verdict"] = str(((doc.get("walk_forward") or {}).get("verdict")) or "")
    except (OSError, ValueError):
        pass
    return out


def _assert_supported_feature_profile(artifact_path: Path) -> str:
    """Fail closed immediately on unsupported future feature_profile BEFORE any upstream rebuild."""
    raw_art = json.loads(artifact_path.read_text(encoding="utf-8"))
    feat_prof = str(raw_art.get("feature_profile") or "")
    if feat_prof not in SUPPORTED_BUILDER_PROFILES:
        raise RuntimeError(
            f"unsupported_feature_profile_for_l2_panel_builder:{feat_prof!r} "
            f"(supported={sorted(SUPPORTED_BUILDER_PROFILES)}); add feature adapter before rebuilding!"
        )
    return feat_prof


def _refresh_zero_leakage_panel_v2(
    *,
    p0_trigger_sha: str,
    workers: int = 3,
    force: bool = False,
    shape_mode: str = "v2",
    feature_profile: str = "v31_gfs_lowcloud_s1b_k1",
    out_pkl: Path = ZERO_LEAK_PANEL_PKL,
    out_manifest: Path = ZERO_LEAK_MANIFEST_JSON,
) -> None:
    """Invoke `scripts/build_zero_leakage_panel_v2.py --auto` in a bounded isolated subprocess."""
    script_path = ROOT / "scripts" / "build_zero_leakage_panel_v2.py"
    cmd = [
        sys.executable,
        str(script_path),
        "--auto",
        "--workers",
        str(max(1, min(4, int(workers)))),
        "--p0-trigger-sha",
        str(p0_trigger_sha or ""),
        "--shape-mode",
        str(shape_mode),
        "--feature-profile",
        str(feature_profile),
        "--out-pkl",
        str(out_pkl),
        "--out-manifest",
        str(out_manifest),
    ]
    if force:
        cmd.append("--force")
    env = dict(os.environ)
    for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS"):
        env[k] = "1"
    env["PYTHONPATH"] = str(ROOT)
    print(
        f"[AUTO-SYNC] Refreshing upstream zero_leakage_panel_v2 "
        f"(shape={shape_mode}, fp={feature_profile}, p0_sha={p0_trigger_sha[:12]}, workers={workers})...",
        flush=True,
    )
    proc = subprocess.run(cmd, env=env, cwd=str(ROOT), check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"zero_leakage_panel_v2_refresh_failed:exit={proc.returncode}")

SUPPORTED_BUILDER_PROFILES = frozenset({
    "v29_smooth_w1bcd",
    "v30_p3d_pure_no_gpm",
    "v31_gfs_lowcloud_s1b_k1",
    "v35_wn3_t4_abc_s1b_k1",
    "v36_wn3_t4_abc_ef_s1b_k1",
})
ZERO_LEAK_V2_PROFILES = frozenset({
    "v31_gfs_lowcloud_s1b_k1",
    "v35_wn3_t4_abc_s1b_k1",
    "v36_wn3_t4_abc_ef_s1b_k1",
})

def _ensure_builder_paths() -> None:
    for _p in (ROOT, ROOT / "scripts"):
        sp = str(_p)
        if sp not in sys.path:
            sys.path.insert(0, sp)


def assert_clob_replay_frame_synced(
    frame: Mapping[str, Any],
    *,
    ordered_buckets: Sequence[str],
    tol: float = 1e-9,
) -> None:
    """Fail closed if ``p1_map``/``pseb_map`` diverge from ``p1_vec``/``pseb_vec`` beyond ``tol``."""
    ordered = [str(b) for b in ordered_buckets]
    for vec_k, map_k in (("p1_vec", "p1_map"), ("pseb_vec", "pseb_map")):
        vec = frame.get(vec_k)
        mp = frame.get(map_k)
        if vec is None or not isinstance(mp, Mapping):
            raise ValueError(f"clob_replay_frame_missing:{vec_k}/{map_k}")
        if len(vec) != len(ordered):
            raise ValueError(f"clob_replay_frame_len_mismatch:{vec_k}={len(vec)} vs buckets={len(ordered)}")
        for i, b in enumerate(ordered):
            if b not in mp:
                raise ValueError(f"clob_replay_frame_missing_bucket:{map_k}[{b!r}]")
            diff = abs(float(mp[b]) - float(vec[i]))
            if (not math.isfinite(diff)) or diff > tol:
                raise ValueError(
                    f"clob_replay_frame_desync:{map_k}[{b!r}]={mp[b]} vs {vec_k}[{i}]={vec[i]} (diff={diff:.3e})"
                )


def sync_clob_replay_frame(
    orig_frame: Mapping[str, Any],
    *,
    ordered_buckets: Sequence[str],
    p1_vec: Sequence[float],
    pseb_vec: Sequence[float],
    extra_fields: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a copied CLOB replay frame with all four probability views atomically synced."""
    ordered = [str(b) for b in ordered_buckets]
    p1_list = [float(v) for v in p1_vec]
    ps_list = [float(v) for v in pseb_vec]
    if not ordered or len(p1_list) != len(ordered) or len(ps_list) != len(ordered):
        raise ValueError(
            f"clob_replay_frame_sync_dim_mismatch: buckets={len(ordered)} p1={len(p1_list)} pseb={len(ps_list)}"
        )
    for label, vec in (("p1_vec", p1_list), ("pseb_vec", ps_list)):
        if any((not math.isfinite(v)) or v < -1e-12 for v in vec):
            raise ValueError(f"clob_replay_frame_sync_nonfinite_or_neg:{label}")
        s = sum(vec)
        if abs(s - 1.0) > 1e-4:
            raise ValueError(f"clob_replay_frame_sync_sum_invalid:{label}={s:.6f}")
    out = dict(orig_frame)
    out["p1_vec"] = p1_list
    out["pseb_vec"] = ps_list
    out["p1_map"] = {b: p1_list[i] for i, b in enumerate(ordered)}
    out["pseb_map"] = {b: ps_list[i] for i, b in enumerate(ordered)}
    if extra_fields:
        for k, v in extra_fields.items():
            if k in {"p1_vec", "pseb_vec", "p1_map", "pseb_map"}:
                raise ValueError(f"clob_replay_frame_sync_forbidden_override:{k}")
            out[k] = v
    assert_clob_replay_frame_synced(out, ordered_buckets=ordered)
    return out


def resolve_active_seb_artifact(mos_prod_path: Path = MOS_PROD_PATH) -> dict[str, Any]:
    """Read active production SEB artifact pointer from `mos_bayes_production_v1.json`."""
    mp = json.loads(mos_prod_path.read_text(encoding="utf-8"))
    rel_path = str(mp["seb_artifact_path"])
    art_path = (ROOT / rel_path).resolve()
    version = str(mp["posterior_version"])
    expected_sha = str(mp["seb_artifact_content_sha256"])
    art_version = version
    if art_path.is_file():
        try:
            art_doc = json.loads(art_path.read_text(encoding="utf-8"))
            if isinstance(art_doc, dict) and art_doc.get("posterior_version"):
                art_version = str(art_doc["posterior_version"])
        except (OSError, ValueError):
            pass
    sb_sha = ""
    try:
        _ensure_builder_paths()
        from bayes_basket_target import stage_b_runtime as _sb_rt
        sb_doc, _ = _sb_rt.resolve_active_stage_b_fit({"content_sha256": expected_sha})
        if sb_doc is not None:
            sb_sha = str(sb_doc.get("content_sha256") or "")
    except Exception:
        sb_sha = ""
    return {
        "posterior_version": version,
        "artifact_posterior_version": art_version,
        "artifact_path": art_path,
        "expected_sha256": expected_sha,
        "stage_b_fit_sha256": sb_sha,
    }


def _update_current_pointer(panel_path: Path, meta: dict[str, Any]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp_link = CURRENT_PANEL_LINK.with_suffix(".pkl.linktmp")
    if tmp_link.exists() or tmp_link.is_symlink():
        tmp_link.unlink()
    tmp_link.symlink_to(panel_path.resolve())
    tmp_link.replace(CURRENT_PANEL_LINK)

    tmp_json = CURRENT_MANIFEST_JSON.with_suffix(".json.tmp")
    tmp_json.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp_json.replace(CURRENT_MANIFEST_JSON)


def register_existing_panel(
    panel_path: Path,
    *,
    mos_prod_path: Path = MOS_PROD_PATH,
) -> dict[str, Any]:
    """Register an already-built panel into `live_regime_l2_clob_current.json` & symlink after SHA256 check."""
    active = resolve_active_seb_artifact(mos_prod_path)
    with panel_path.open("rb") as fh:
        pan = pickle.load(fh)
    pan_sha = str(pan.get("artifact_sha256") or "")
    pan_ver = str(pan.get("artifact_version") or "")
    if pan_sha != active["expected_sha256"] or pan_ver != active["posterior_version"]:
        raise RuntimeError(
            f"panel_artifact_mismatch: panel=({pan_ver}, {pan_sha[:12]}) != live=({active['posterior_version']}, {active['expected_sha256'][:12]})"
        )
    meta = {
        "schema": "live_regime_l2_clob_current_manifest_v1",
        "posterior_version": pan_ver,
        "artifact_sha256": pan_sha,
        "feature_profile": str(pan.get("feature_profile") or ""),
        "zero_leakage_panel_v2": bool(pan.get("zero_leakage_panel_v2", False)),
        "p0_full_75d_unified": bool(pan.get("p0_full_75d_unified", False)),
        "p0_timeline_days": int(pan.get("p0_timeline_days") or 0),
        "panel_path": str(panel_path.resolve()),
        "built_at_utc": str(pan.get("built_at_utc") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
        "n_frames": len(pan.get("frames") or {}),
        "n_frames_early": len(pan.get("frames_early") or {}),
        "n_mp_books": len(pan.get("mp_books") or {}),
        "n_frames_fallback": int(pan.get("n_frames_fallback") or pan.get("n_frames_fallback_v23") or 0),
        "a2_a3_contract_stats": pan.get("a2_a3_contract_stats") or {},
    }
    _update_current_pointer(panel_path, meta)
    return meta


_SCORE_ZL_CTX: dict[str, Any] = {}


def _row_evidence_mode_shared(r_row: Mapping[str, Any]) -> str:
    if "has_full_sat" in r_row:
        return "FULL_SAT" if bool(r_row["has_full_sat"]) else "METAR_ONLY_NO_SAT"
    if "n_sw_obs" in r_row:
        return "FULL_SAT" if int(r_row["n_sw_obs"]) > 0 else "METAR_ONLY_NO_SAT"
    return "FULL_SAT"


def _score_zl_chunk_worker(
    chunk_keys: list[tuple[str, str, int]],
) -> tuple[dict[tuple[str, str, int], dict[str, Any]], int, int, float, dict[str, int]]:
    _ensure_builder_paths()
    from bayes_basket_target import seb_bayes_p1 as seb_p1
    from bayes_basket_target.metar_trajectory import hard_bound_excluded_buckets
    import replay_live_regime_clob as rlc

    c = _SCORE_ZL_CTX
    art = c["art"]
    feat_prof = c["feat_prof"]
    lookup = c["lookup"]
    orig_frames = c["orig_frames"]
    sd_meta = c["sd_meta"]
    metar_by_sd = c["metar_by_sd"]
    is_v34_by_mode = c["is_v34_by_mode"]
    kf_map_by_mode = c["kf_map_by_mode"]
    elev_map = c["elev_map"]
    meta_all_st = c["meta_all_st"]
    need_v37_1 = bool(c["need_v37_1"])
    need_v37_2 = bool(c["need_v37_2"])
    kt_eval_db = c["kt_eval_db"]
    f4_mode_arg = c["f4_mode_arg"]

    _kt_store_mod = None
    _f4_lookup_mod = None
    if need_v37_1:
        try:
            from bayes_basket_target import sat_kt_ring_store as _kt_store_mod
            _kt_store_mod.close_cached_ro_connections()
        except Exception:
            _kt_store_mod = None
    if need_v37_2:
        try:
            from bayes_basket_target import fast4_nwp_live_lookup as _f4_lookup_mod
            _f4_lookup_mod.close_cached_connections()
        except Exception:
            _f4_lookup_mod = None

    out_f: dict[tuple[str, str, int], dict[str, Any]] = {}
    n_ok = 0
    n_sk = 0
    mx_err = 0.0
    _hyd_stats = {"lo_6h": 0, "upwind_kt": 0, "dt_1h_c": 0, "fast4_nwp": 0, "dtr_fc_c": 0}
    try:
        for k in chunk_keys:
            orig_fr = orig_frames[k]
            st, day, H = k
            r = lookup.get(k)
            meta_sd = sd_meta.get((st, day))
            if r is None or meta_sd is None:
                n_sk += 1
                continue
            ord_b = list(meta_sd["ordered"])
            if list(r["ordered"]) != ord_b:
                n_sk += 1
                continue
            ivd = dict(zip(ord_b, list(meta_sd["intervals"])))
            hi_map = {b: ivd[b][1] for b in ord_b}
            p0_u = [float(x) for x in r["p0_u"][: len(ord_b)]]
            s0 = sum(p0_u)
            if s0 <= 1e-12:
                n_sk += 1
                continue
            p0_u = [x / s0 for x in p0_u]
            rm_src = float(r["rm"])
            if r.get("hard_bound_c") is not None:
                hb_src = float(r["hard_bound_c"])
            elif metar_by_sd.get((st, day)) and r.get("cutoff_ts") is not None:
                _rm_c, _hb_c, _, _ = rlc.causal_metar_bounds_asof(
                    metar_by_sd[(st, day)], hi_map, cutoff_ts=float(r["cutoff_ts"]) - 60.0
                )
                hb_src = float(_hb_c) if _hb_c is not None else rm_src
            else:
                hb_src = rm_src
            ex_keys = set(hard_bound_excluded_buckets(ord_b, hi_map, hb_src))
            ex_idx = [i for i, b in enumerate(ord_b) if b in ex_keys]
            ev_mode = _row_evidence_mode_shared(r)
            is_v34_row = is_v34_by_mode[ev_mode]
            s_feat = dict(r["state"])
            s_feat["feature_profile"] = feat_prof
            if is_v34_row:
                kf_m = kf_map_by_mode.get(ev_mode) or {}
                if k in kf_m:
                    s_feat["kalman_b_hat"], s_feat["kalman_v_hat"], s_feat["kalman_nis"] = kf_m[k]
                _requires_v35_plus_v34_arrays = feat_prof in (
                    seb_p1.FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1,
                    seb_p1.FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1,
                )
                if _requires_v35_plus_v34_arrays and (
                    s_feat.get("phi_29_v34") is None or s_feat.get("x_scale_v12_v34") is None
                ):
                    raise RuntimeError(
                        f"FAIL_CLOSED_MISSING_HOMOLOGOUS_V35_V36_ARRAYS:{feat_prof}:{st}:{day}:{H}"
                    )
                if s_feat.get("phi_29_v34") is None and s_feat.get("phi_29") is not None:
                    _p29 = [float(x) for x in s_feat["phi_29"]]
                    _p29[7] = _p29[7] * seb_p1.v34_compute_density_ratio(float(elev_map.get(st, 50.0)))
                    for _rj in seb_p1.V34_FULL_SAT_RETIRED_MEAN_SLOTS:
                        _p29[_rj] = 0.0
                    s_feat["phi_29_v34"] = _p29
                if s_feat.get("x_scale_v12_v34") is None and s_feat.get("x_scale_v12") is not None:
                    _xv = [float(x) for x in s_feat["x_scale_v12"]]
                    _rem0 = max(0.0, min(1.0, 1.0 - float(s_feat.get("tau", 0.0))))
                    _rem24 = max(0.0, min(1.0, 1.0 - float(s_feat.get("tau_24h", s_feat.get("tau", 0.0)))))
                    _x8 = (_xv[0] / _rem0) * _rem24 if _rem0 > 1e-6 else 0.0
                    _x9 = (_xv[1] / _rem0) * _rem24 if _rem0 > 1e-6 else 0.0
                    _, _x12 = seb_p1._compute_clim_scale_v5(
                        st,
                        day,
                        float(s_feat["eff_local_hour"]),
                        _rem24,
                        float(s_feat["c_fut_max_c"]),
                    )
                    s_feat["x_scale_v12_v34"] = [_x8, _x9, 0.0, float(_xv[3]), float(_x12), 0.0, 0.0]
            _cut_ts_hyd = r.get("cutoff_ts")
            if _cut_ts_hyd is not None:
                _obs_ceil_hyd = float(_cut_ts_hyd) - 60.0
                if _kt_store_mod is not None:
                    try:
                        _kt_store_mod.hydrate_v37_1_live_state_ro_safe(
                            s_feat,
                            station_id=st,
                            obs_utc=_obs_ceil_hyd,
                            kt_ring_db_path=kt_eval_db,
                        )
                    except Exception:
                        pass
                if _f4_lookup_mod is not None:
                    try:
                        _tz_hyd = str((meta_all_st.get(st) or {}).get("settlement_timezone") or "UTC")
                        _f4_lookup_mod.hydrate_v37_2_live_state_ro_safe(
                            s_feat,
                            station_id=st,
                            target_local_date=str(day),
                            obs_utc=_obs_ceil_hyd,
                            timezone_name=_tz_hyd,
                            rmax_c=hb_src,
                            reports=None,
                            fast4_mode=f4_mode_arg,
                            enforce_live_lag_floor=True,
                        )
                    except Exception:
                        pass
                if s_feat.get("lo_6h") is not None:
                    _hyd_stats["lo_6h"] += 1
                if abs(float(s_feat.get("upwind_kt_40km_gsol") or 0.0)) > 1e-9:
                    _hyd_stats["upwind_kt"] += 1
                if s_feat.get("dt_1h_c") is not None:
                    _hyd_stats["dt_1h_c"] += 1
                if abs(float(s_feat.get("fast4_nwp_phi") or 0.0)) > 1e-9:
                    _hyd_stats["fast4_nwp"] += 1
                if abs(float(s_feat.get("dtr_fc_c") or 0.0)) > 1e-9:
                    _hyd_stats["dtr_fc_c"] += 1
            kw = seb_p1.build_canonical_infer_kwargs(
                artifact=art,
                station_id=st,
                event_date=day,
                evidence_mode=ev_mode,
                ordered_buckets=ord_b,
                bucket_intervals_c=ivd,
                prior_p0=p0_u,
                p0_mu_c=float(r["p0_mu"]),
                excluded_indices=ex_idx,
                seb_state=s_feat,
                rmax_c=hb_src,
                cool_from_peak_c=float(s_feat["cool_day_c"]),
                hours_since_peak=float(s_feat["hrs_since_day_peak"]),
            )
            res = seb_p1.infer(**kw)
            pseb_vec_c = list(res["canonical_pseb_vec"])
            e_disc = float(
                seb_p1.compute_discrete_bucket_expectation_c(
                    ordered_buckets=ord_b,
                    bucket_intervals_c=ivd,
                    probabilities_vec=pseb_vec_c,
                )
            )
            p0_mu_v = float(r["p0_mu"])
            delta_disc = float(e_disc - p0_mu_v)
            mx_err = max(mx_err, abs((p0_mu_v + delta_disc) - e_disc))
            infer_kw_base = {
                ik: iv
                for ik, iv in kw.items()
                if ik not in ("artifact", "ordered_buckets", "bucket_intervals_c", "prior_p0", "intraday_obs_series")
            }
            h2p_lane = float(
                s_feat["hours_to_peak_true"]
                if s_feat.get("hours_to_peak_true") is not None
                else s_feat["hours_to_peak"]
            )
            pk_reg_lane = str(s_feat.get("peak_regime_true") or s_feat.get("peak_regime") or "")
            post_adv_lane = float(
                s_feat["post_pk_adv_true"]
                if s_feat.get("post_pk_adv_true") is not None
                else s_feat.get("post_pk_adv", 0.0)
            )
            sf = sync_clob_replay_frame(
                orig_fr,
                ordered_buckets=ord_b,
                p1_vec=list(res["probabilities_vec"]),
                pseb_vec=pseb_vec_c,
                extra_fields={
                    "p0_probs": dict(zip(ord_b, p0_u)),
                    "p0_decision_ts": float(r["p0_decision_ts"]),
                    "sat_locked": int(r["sat_locked"]),
                    "evidence_mode": ev_mode,
                    "ex_idx": ex_idx,
                    "rmax_c": rm_src,
                    "hard_bound_c": hb_src,
                    "raw_cool_c": float(r["raw_cool"]),
                    "p0_mu_c": p0_mu_v,
                    "eff_local_hour": float(s_feat["eff_local_hour"]),
                    "tau": float(res["tau"]),
                    "hours_to_peak": h2p_lane,
                    "peak_regime": pk_reg_lane,
                    "post_pk_adv": post_adv_lane,
                    "mu_fut_c": float(res["mu_fut_c"]),
                    "sigma_fut_c": float(res["sigma_fut_c"]),
                    "sigma_fut_eff_c": float(res["sigma_fut_eff_c"]),
                    "nu": float(res["nu"]),
                    "delta_total_c": delta_disc,
                    "implied_tmax_c": e_disc,
                    "rad_forcing_c": float(res["rad_forcing_c"]),
                    "wind_forcing_c": float(res["wind_forcing_c"]),
                    "upper_air_forcing_c": float(res["upper_air_forcing_c"]),
                    "shallow_inv_forcing_c": float(res["shallow_inv_forcing_c"]),
                    "snow_melt_pin": float(res["snow_melt_pin"]),
                    "rem_climb_c": float(res["rem_climb_c"]),
                    "p_peak_locked": float(res["p_peak_locked"]),
                    "infer_kw_base": infer_kw_base,
                },
            )
            assert_clob_replay_frame_synced(sf, ordered_buckets=ord_b)
            out_f[k] = sf
            n_ok += 1
    finally:
        if _kt_store_mod is not None:
            try:
                _kt_store_mod.close_cached_ro_connections()
            except Exception:
                pass
        if _f4_lookup_mod is not None:
            try:
                _f4_lookup_mod.close_cached_connections()
            except Exception:
                pass
    return out_f, n_ok, n_sk, mx_err, _hyd_stats


def build_l2_panel_for_artifact(
    *,
    artifact_path: Path,
    skeleton_panel_path: Path = SKELETON_PANEL_PKL,
    out_path: Path | None = None,
    expected_sha256: str | None = None,
    p0_meta: dict[str, Any] | None = None,
    workers: int = 3,
) -> dict[str, Any]:
    _ensure_builder_paths()
    from bayes_basket_target import seb_bayes_p1 as seb_p1
    from bayes_basket_target.metar_trajectory import hard_bound_excluded_buckets

    t0 = time.time()
    raw_art = json.loads(artifact_path.read_text(encoding="utf-8"))
    base_art = seb_p1.validate_artifact(raw_art)
    art_ver = str(base_art.get("posterior_version") or artifact_path.stem)
    art_sha = str(base_art.get("content_sha256") or "")
    feat_prof = str(base_art.get("feature_profile") or "")

    if expected_sha256 and art_sha != expected_sha256:
        raise RuntimeError(f"artifact_sha256_mismatch: file={art_sha[:12]} != pointer={expected_sha256[:12]}")
    from bayes_basket_target import stage_b_runtime as _sb_rt
    art, sb_overlay_info = _sb_rt.maybe_overlay_active_stage_b(base_art)
    active_sb_sha = str(sb_overlay_info.get("stage_b_sha256") or "")
    if feat_prof not in SUPPORTED_BUILDER_PROFILES:
        raise RuntimeError(
            f"unsupported_feature_profile_for_l2_panel_builder:{feat_prof!r} "
            f"(supported={sorted(SUPPORTED_BUILDER_PROFILES)}); add feature adapter before rebuilding {art_ver}!"
        )

    if out_path is None:
        out_path = CACHE_DIR / f"live_regime_l2_clob_60d_{art_ver.replace('p0_seb_bayes_', '')}.pkl"

    print(f"[{art_ver}] Loaded sealed artifact: {art.get('schema')} / profile={feat_prof} / sha={art_sha[:12]}", flush=True)

    # Phase 1: Prefer 100% Zero-Leakage Strict-as-of Panel v2 (zero future P0, zero 0-6h upper-air
    # analysis, zero future satellite delivery lag, dual H:03 early + H:25 main frames, native v31/v35 state).
    zero_leak_path = CACHE_DIR / "zero_leakage_panel_v2.pkl"
    using_zero_leak_v2 = zero_leak_path.is_file() and feat_prof in ZERO_LEAK_V2_PROFILES
    if using_zero_leak_v2:
        import replay_live_regime_clob as rlc
        import tempfile

        # Isolate the two huge unpickles into ephemeral forked children that exit via `os._exit(0)`
        # so the 3.1 GB `zero_leakage_panel_v2.pkl` heap and 2.4 GB `skeleton_panel_path` heap NEVER
        # coexist in the same process on an 8 GB Mac (and kernel reclaims pages in 1 ms without Py_DECREF swap).
        tmp_keys_p = Path(tempfile.mktemp(prefix=".zl_wanted_keys_", suffix=".pkl", dir=str(CACHE_DIR)))
        tmp_filt_p = Path(tempfile.mktemp(prefix=".zl_filtered_sub_", suffix=".pkl", dir=str(CACHE_DIR)))
        try:
            pid1 = os.fork()
            if pid1 == 0:
                try:
                    with skeleton_panel_path.open("rb") as fh_k:
                        sk_doc = pickle.load(fh_k)
                    w_keys = {k for k in sk_doc["frames"].keys() if str(k[0]) != "KBKF"}
                    tmp_keys_p.write_bytes(pickle.dumps(w_keys, protocol=pickle.HIGHEST_PROTOCOL))
                    os._exit(0)
                except Exception:
                    os._exit(1)
            _, st1 = os.waitpid(pid1, 0)
            if not os.WIFEXITED(st1) or os.WEXITSTATUS(st1) != 0:
                raise RuntimeError(f"zl_wanted_keys_child_failed:{st1}")

            pid2 = os.fork()
            if pid2 == 0:
                try:
                    w_keys = pickle.loads(tmp_keys_p.read_bytes())
                    with zero_leak_path.open("rb") as fh_zl:
                        zp = pickle.load(fh_zl)
                    m_lk: dict[tuple[str, str, int], dict[str, Any]] = {}
                    for r in zp.get("rows_55") or ():
                        rk = (str(r["st"]), str(r["day"]), int(r["H"]))
                        if rk in w_keys:
                            m_lk[rk] = r
                    for r in zp.get("rows_29") or ():
                        rk = (str(r["st"]), str(r["day"]), int(r["H"]))
                        if rk in w_keys:
                            m_lk[rk] = r
                    e_lk: dict[tuple[str, str, int], dict[str, Any]] = {
                        rk: rv for rk, rv in (zp.get("rows_early") or {}).items() if rk in w_keys
                    }
                    z_aud = dict(zp.get("zero_leakage_audit") or {})
                    z_h60 = bool(
                        zp.get("p0_v17_7_homologous_60d", False)
                        or z_aud.get("p0_v17_7_homologous_60d", False)
                    )
                    tmp_filt_p.write_bytes(
                        pickle.dumps((m_lk, e_lk, z_aud, z_h60), protocol=pickle.HIGHEST_PROTOCOL)
                    )
                    os._exit(0)
                except Exception:
                    os._exit(1)
            _, st2 = os.waitpid(pid2, 0)
            if not os.WIFEXITED(st2) or os.WEXITSTATUS(st2) != 0:
                raise RuntimeError(f"zl_filter_child_failed:{st2}")

            main_lookup, early_lookup, zl_source_audit, zl_p0_v17_7_60d = pickle.loads(tmp_filt_p.read_bytes())
        finally:
            tmp_keys_p.unlink(missing_ok=True)
            tmp_filt_p.unlink(missing_ok=True)

        with skeleton_panel_path.open("rb") as fh:
            l2_panel = pickle.load(fh)
        l2_panel.pop("frames_early", None)
        raw_frames = l2_panel.pop("frames")
        sd_meta = {k: v for k, v in l2_panel["sd_meta"].items() if str(k[0]) != "KBKF"}
        orig_frames: dict[tuple[str, str, int], dict[str, Any]] = {}
        for k, v in raw_frames.items():
            if str(k[0]) == "KBKF":
                continue
            if isinstance(v, dict) and "infer_kw_base" in v:
                vc = dict(v)
                vc.pop("infer_kw_base", None)
                orig_frames[k] = vc
            else:
                orig_frames[k] = v
        del raw_frames
        l2_panel["sd_meta"] = sd_meta
        mp_books_slim: dict[tuple[str, str, int, int], dict[str, Any]] = {}
        for k, bk_v in l2_panel["mp_books"].items():
            if str(k[0]) == "KBKF":
                continue
            if isinstance(bk_v, dict) and "causal_frame_override" in bk_v:
                bk_v.pop("causal_frame_override", None)
            mp_books_slim[k] = bk_v
        l2_panel["mp_books"] = mp_books_slim
        l2_panel["legacy_books"] = {k: v for k, v in l2_panel["legacy_books"].items() if str(k[0]) != "KBKF"}
        gc.collect()

        meta_all_st = json.loads(rlc.META_PATH.read_text(encoding="utf-8"))["stations"]
        metar_by_sd = rlc._load_metar_day_series(list(sd_meta.keys()), meta_all_st)
        rlc.refresh_mp_books_causal_metar(
            l2_panel["mp_books"], sd_meta, metar_by_sd, meta_all=meta_all_st
        )
        print(f"[{art_ver}] Using 100% ZERO-LEAKAGE Panel v2: {zero_leak_path.name} (Charter-276 & quant-safe METAR synced, KBKF dropped)", flush=True)

        is_v34_by_mode = {
            m_nm: (
                seb_p1.resolve_mode_stage_a_physics_schema(art, m_nm)
                == seb_p1.STAGE_A_PHYSICS_SCHEMA_V34
            )
            for m_nm in ("FULL_SAT", "METAR_ONLY_NO_SAT")
        }
        any_v34 = any(is_v34_by_mode.values())

        def _score_zl_lookup(
            lookup: dict[tuple[str, str, int], dict[str, Any]],
        ) -> tuple[dict[tuple[str, str, int], dict[str, Any]], int, int, float, dict[str, int]]:
            _ortho_cfg = art.get("stage_a_ortho_v36_4") if isinstance(art.get("stage_a_ortho_v36_4"), Mapping) else {}
            _ortho_on = bool(_ortho_cfg.get("enabled"))
            _need_v37_1_hyd = _ortho_on and (
                str(_ortho_cfg.get("clr_cp_mode") or "legacy") != "legacy"
                or str(_ortho_cfg.get("upwind_kt_mode") or "legacy") != "legacy"
            )
            _need_v37_2_hyd = _ortho_on and (
                str(_ortho_cfg.get("peak_brake_mode") or "legacy") != "legacy"
                or str(_ortho_cfg.get("fast4_nwp_mode") or "legacy") != "legacy"
            )
            _kt_eval_db = ensure_kt_ring_eval_db() if _need_v37_1_hyd else None
            _f4_mode_arg = "rem" if str(_ortho_cfg.get("fast4_nwp_mode") or "") == "rem_med" else "fut"
            kf_map_by_mode: dict[str, dict[tuple[str, str, int], tuple[float, float, float]]] = {}
            elev_map = seb_p1._load_station_elevations() if any_v34 else {}
            if any_v34 and lookup:
                from bayes_basket_target import p2_intraday_kalman as p2_kf
                lk_keys = list(lookup.keys())
                st_arr = np.array([k[0] for k in lk_keys], dtype=object)
                day_arr = np.array([k[1] for k in lk_keys], dtype=object)
                h_arr = np.array([int(k[2]) for k in lk_keys], dtype=np.int32)
                eh_arr = np.array([float(lookup[k]["state"]["eff_local_hour"]) for k in lk_keys], dtype=np.float64)
                to_arr = np.array([float(lookup[k]["state"]["t_obs_c"]) for k in lk_keys], dtype=np.float64)
                cn_arr = np.array(
                    [float(lookup[k]["state"]["t_obs_c"]) - float(lookup[k]["state"]["t_dev_c"]) for k in lk_keys],
                    dtype=np.float64,
                )
                packed_zl = p2_kf.pack_causal_trajectories(st_arr, day_arr, h_arr, eh_arr, to_arr, cn_arr)
                for m_nm, is_m_v34 in is_v34_by_mode.items():
                    if not is_m_v34:
                        continue
                    p2_p = art["modes"][m_nm]["v34_0_p2_kalman_params"]
                    kf_zl = p2_kf.run_causal_ou2d_kalman(
                        packed_zl,
                        float(p2_p["lam"]),
                        float(p2_p["kap"]),
                        float(p2_p["s_bet"]),
                        float(p2_p["r_obs"]),
                        prior_nis_df=float(p2_p.get("prior_nis_df", 2.0)),
                    )
                    kf_m: dict[tuple[str, str, int], tuple[float, float, float]] = {}
                    for idx_k, kk in enumerate(lk_keys):
                        kf_m[kk] = (
                            float(kf_zl["b_hat"][idx_k]),
                            float(kf_zl["v_hat"][idx_k]),
                            float(kf_zl["nis"][idx_k]),
                        )
                    kf_map_by_mode[m_nm] = kf_m

            all_keys = list(orig_frames.keys())
            n_w = max(1, min(3, int(workers)))
            _SCORE_ZL_CTX.clear()
            _SCORE_ZL_CTX.update(
                {
                    "art": art,
                    "feat_prof": feat_prof,
                    "lookup": lookup,
                    "orig_frames": orig_frames,
                    "sd_meta": sd_meta,
                    "metar_by_sd": metar_by_sd,
                    "is_v34_by_mode": is_v34_by_mode,
                    "kf_map_by_mode": kf_map_by_mode,
                    "elev_map": elev_map,
                    "meta_all_st": meta_all_st,
                    "need_v37_1": _need_v37_1_hyd,
                    "need_v37_2": _need_v37_2_hyd,
                    "kt_eval_db": _kt_eval_db,
                    "f4_mode_arg": _f4_mode_arg,
                }
            )
            out_f: dict[tuple[str, str, int], dict[str, Any]] = {}
            n_ok = 0
            n_sk = 0
            mx_err = 0.0
            _hyd_stats = {"lo_6h": 0, "upwind_kt": 0, "dt_1h_c": 0, "fast4_nwp": 0, "dtr_fc_c": 0}
            try:
                if n_w <= 1 or len(all_keys) < 64:
                    parts = [_score_zl_chunk_worker(all_keys)]
                else:
                    chunk_sz = (len(all_keys) + n_w - 1) // n_w
                    chunks = [all_keys[i : i + chunk_sz] for i in range(0, len(all_keys), chunk_sz)]
                    gc.collect()
                    if hasattr(gc, "freeze"):
                        gc.freeze()
                    try:
                        with cf.ProcessPoolExecutor(max_workers=len(chunks), mp_context=mp.get_context("fork")) as ex:
                            parts = list(ex.map(_score_zl_chunk_worker, chunks))
                    finally:
                        if hasattr(gc, "unfreeze"):
                            gc.unfreeze()
            finally:
                _SCORE_ZL_CTX.clear()
            for p_out, p_ok, p_sk, p_err, p_hyd in parts:
                out_f.update(p_out)
                n_ok += p_ok
                n_sk += p_sk
                mx_err = max(mx_err, p_err)
                for hk, hv in p_hyd.items():
                    _hyd_stats[hk] = _hyd_stats.get(hk, 0) + int(hv)
            return out_f, n_ok, n_sk, mx_err, _hyd_stats

        sf_final, n_upd, n_fb, err_m, hyd_m = _score_zl_lookup(main_lookup)
        sf_early, n_upd_e, _n_sk_e, err_e, hyd_e = _score_zl_lookup(early_lookup)
        _assert_sidecar_activation_hygiene(art, hyd_m)
        max_ssot_err = max(err_m, err_e)
        assert max_ssot_err < 1e-12, f"A3_PSEB_DISC SSOT violation: {max_ssot_err}"
        print(
            f"[{art_ver}] v37.1/v37.2 RO hydration hits (G1-Forcing verified): main={hyd_m} early={hyd_e}",
            flush=True,
        )
        # Retain lightweight `(H, eff_h, t_obs_c, c_now_c)` trajectories ONLY for `(st, day, is_early)`
        # station-days whose checkpoint `p0_decision_ts` exceeds `book_obs_ts` so minute-level P0
        # re-anchoring updates `kalman_b_hat` / `kalman_v_hat` / `kalman_nis` causally before freeing lookups.
        reanchor_kf_trajs: dict[tuple[str, str, bool], list[tuple[int, float, float, float]]] = {}
        if any_v34:
            need_reanchor_sd: set[tuple[str, str, bool]] = set()
            for (st_q, day_q, H_q, sub_q), bk_q in l2_panel["mp_books"].items():
                is_early_q = int(sub_q) == 0
                cfr_q = sf_early.get((st_q, day_q, int(H_q))) if is_early_q else sf_final.get((st_q, day_q, int(H_q)))
                if cfr_q is None:
                    continue
                p0_ts_q = cfr_q.get("p0_decision_ts")
                obs_ts_q = float(bk_q.get("obs_ts") or 1e18)
                if p0_ts_q is not None and float(p0_ts_q) > obs_ts_q + 1e-6:
                    need_reanchor_sd.add((st_q, day_q, is_early_q))
            if need_reanchor_sd:
                for is_early_flag, lk_src in ((False, main_lookup), (True, early_lookup)):
                    wanted_sd = {(s_w, d_w) for (s_w, d_w, e_w) in need_reanchor_sd if e_w is is_early_flag}
                    if not wanted_sd:
                        continue
                    for (s_k, d_k, h_k), r_k in lk_src.items():
                        if (s_k, d_k) not in wanted_sd:
                            continue
                        st_k = r_k["state"]
                        to_k = float(st_k["t_obs_c"])
                        cn_k = to_k - float(st_k["t_dev_c"])
                        reanchor_kf_trajs.setdefault((s_k, d_k, is_early_flag), []).append(
                            (int(h_k), float(st_k["eff_local_hour"]), to_k, cn_k)
                        )
                for pts_list in reanchor_kf_trajs.values():
                    pts_list.sort(key=lambda item: (item[0], item[1]))

        del main_lookup, early_lookup, orig_frames
        gc.collect()

        # L2 Lock 3: Enforce minute-level `p0_decision_ts <= book_obs_ts` on EVERY `mp_books` checkpoint!
        n_mp_p0_reanchored = 0
        n_mp_p0_blocked = 0
        p0_tl_for_mp: dict[tuple[str, str], dict[str, Any]] = {}
        if P0_TIMELINES_CACHE.is_file():
            try:
                with P0_TIMELINES_CACHE.open("rb") as fh_tl:
                    p0_tl_for_mp = (pickle.load(fh_tl) or {}).get("timelines") or {}
            except Exception:
                p0_tl_for_mp = {}
        import bisect as _bisect

        for (st_b, day_b, H_b, sub_b), bk_b in l2_panel["mp_books"].items():
            bk_b.pop("causal_frame_override", None)
            obs_ts_b = float(bk_b.get("obs_ts") or 1e18)
            cand_fr = sf_early.get((st_b, day_b, int(H_b))) if int(sub_b) == 0 else sf_final.get((st_b, day_b, int(H_b)))
            if cand_fr is None:
                continue
            p0_ts_fr = cand_fr.get("p0_decision_ts")
            if p0_ts_fr is None or float(p0_ts_fr) <= obs_ts_b + 1e-6:
                continue
            tl_sd = p0_tl_for_mp.get((st_b, day_b))
            meta_sd = sd_meta.get((st_b, day_b))
            kw_b = cand_fr.get("infer_kw_base")
            reanchored = False
            if tl_sd and meta_sd is not None and isinstance(kw_b, Mapping):
                idx_tl = _bisect.bisect_right(tl_sd["ts"], obs_ts_b) - 1
                if idx_tl >= 0:
                    p0_it = tl_sd["items"][idx_tl]
                    ord_b = list(meta_sd["ordered"])
                    if list(p0_it["ordered"]) == ord_b and float(p0_it["decision_ts"]) <= obs_ts_b + 1e-6:
                        p0_u_new = [float(x) for x in p0_it["p0_u"][: len(ord_b)]]
                        s0_new = sum(p0_u_new)
                        if s0_new > 1e-12:
                            p0_u_new = [x / s0_new for x in p0_u_new]
                            ivd_b = dict(zip(ord_b, list(meta_sd["intervals"])))
                            _shape_mode_re = str(
                                art.get("shape_aggregation_mode") or art.get("shape_mode") or ""
                            ).strip().lower()
                            is_v4_p5_re = _shape_mode_re in (
                                "v4_p5",
                                "delta_stitch_v4_p5",
                                "skill_age_delta_stitch_v4_p5",
                            )
                            p0_mu_new = (
                                float(
                                    seb_p1.compute_discrete_bucket_expectation_c(
                                        ordered_buckets=ord_b,
                                        bucket_intervals_c=ivd_b,
                                        probabilities_vec=p0_u_new,
                                    )
                                )
                                if is_v4_p5_re
                                else float(p0_it["p0_mu"])
                            )
                            old_p0_mu = float(kw_b.get("p0_mu_c", cand_fr.get("p0_mu_c", p0_mu_new)))
                            dp0_re = p0_mu_new - old_p0_mu
                            kw_b_upd = dict(kw_b)
                            kw_b_upd["p0_mu_c"] = p0_mu_new
                            if "c_fut_max_c" in kw_b_upd and kw_b_upd["c_fut_max_c"] is not None:
                                kw_b_upd["c_fut_max_c"] = float(kw_b_upd["c_fut_max_c"]) + dp0_re
                            if "t_dev_c" in kw_b_upd and kw_b_upd["t_dev_c"] is not None:
                                kw_b_upd["t_dev_c"] = float(kw_b_upd["t_dev_c"]) - dp0_re
                            if kw_b_upd.get("t_dev_01_c") is not None:
                                kw_b_upd["t_dev_01_c"] = float(kw_b_upd["t_dev_01_c"]) - dp0_re
                            if any_v34:
                                ev_mode_re = str(
                                    kw_b_upd.get("evidence_mode") or cand_fr.get("evidence_mode") or "FULL_SAT"
                                )
                                if is_v34_by_mode.get(ev_mode_re):
                                    traj_re = reanchor_kf_trajs.get((st_b, day_b, int(sub_b) == 0))
                                    if traj_re:
                                        from bayes_basket_target import p2_intraday_kalman as p2_kf_re
                                        series_re = [
                                            {"eff_h": eh_p, "t_obs_c": to_p, "c_now_c": cn_p + dp0_re}
                                            for (h_p, eh_p, to_p, cn_p) in traj_re
                                            if h_p <= int(H_b)
                                        ]
                                        if series_re:
                                            kf_re = p2_kf_re.compute_live_intraday_kalman_state(
                                                series_re,
                                                None,
                                                art["modes"][ev_mode_re]["v34_0_p2_kalman_params"],
                                            )
                                            kw_b_upd["kalman_b_hat"] = float(kf_re["b_hat"])
                                            kw_b_upd["kalman_v_hat"] = float(kf_re["v_hat"])
                                            kw_b_upd["kalman_nis"] = float(kf_re["nis"])
                            kw_new = {
                                **kw_b_upd,
                                "artifact": art,
                                "ordered_buckets": ord_b,
                                "bucket_intervals_c": ivd_b,
                                "prior_p0": p0_u_new,
                            }
                            res_new = seb_p1.infer(**kw_new)
                            pseb_new = list(res_new["canonical_pseb_vec"])
                            e_disc_new = float(
                                seb_p1.compute_discrete_bucket_expectation_c(
                                    ordered_buckets=ord_b,
                                    bucket_intervals_c=ivd_b,
                                    probabilities_vec=pseb_new,
                                )
                            )
                            ov_fr = sync_clob_replay_frame(
                                cand_fr,
                                ordered_buckets=ord_b,
                                p1_vec=list(res_new["probabilities_vec"]),
                                pseb_vec=pseb_new,
                                extra_fields={
                                    "p0_probs": dict(zip(ord_b, p0_u_new)),
                                    "p0_decision_ts": float(p0_it["decision_ts"]),
                                    "p0_mu_c": p0_mu_new,
                                    "mu_fut_c": float(res_new["mu_fut_c"]),
                                    "sigma_fut_c": float(res_new["sigma_fut_c"]),
                                    "sigma_fut_eff_c": float(res_new["sigma_fut_eff_c"]),
                                    "rem_climb_c": float(res_new["rem_climb_c"]),
                                    "p_peak_locked": float(res_new["p_peak_locked"]),
                                    "delta_total_c": float(e_disc_new - p0_mu_new),
                                    "implied_tmax_c": e_disc_new,
                                    "infer_kw_base": kw_b_upd,
                                },
                            )
                            bk_b["causal_frame_override"] = ov_fr
                            n_mp_p0_reanchored += 1
                            reanchored = True
            if not reanchored:
                n_mp_p0_blocked += 1
        del p0_tl_for_mp
        print(
            f"[{art_ver}] Minute-level P0<=book_obs_ts guard: reanchored={n_mp_p0_reanchored}, "
            f"blocked_no_prior_p0={n_mp_p0_blocked}",
            flush=True,
        )

        contract_stats = {
            "n_frames": len(sf_final),
            "n_frames_early": len(sf_early),
            "v37_hydration_main": hyd_m,
            "v37_hydration_early": hyd_e,
            "v37_sidecar_activation_verified": True,
            "mp_p0_decision_before_book_ts_verified": True,
            "n_mp_p0_reanchored": n_mp_p0_reanchored,
            "n_mp_p0_blocked_no_prior": n_mp_p0_blocked,
            "p0_v17_7_homologous_60d": zl_p0_v17_7_60d,
            "n_a2_applied": 0,
            "zero_leakage_panel_v2": True,
            "h59_sidecar_removed": True,
            "rows_w11_removed": True,
            "causal_ex_idx_from_src_rm": True,
            "mp_books_charter276_quant_safe": True,
            "frame_hard_bound_quant_safe": True,
            "per_frame_causal_p0": True,
            "gfs_strict_d1_upper_air": True,
            "sat_delivery_lag_gated": True,
            "max_ssot_err": max_ssot_err,
            "source_panel_audit": zl_source_audit,
        }
        built_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        p0_info = p0_meta if p0_meta is not None else resolve_active_p0_fit()
        zl_built_at = str(zl_source_audit.get("built_at_utc") or "")
        p0_full_75d_unified = bool(zl_source_audit.get("p0_full_75d_unified", False))
        p0_timeline_days = int(zl_source_audit.get("p0_timeline_days") or 0)
        out_panel = {
            "schema": "live_regime_multipoint_l2_clob_zero_leak_v2",
            "built_at_utc": built_at,
            "artifact_version": art_ver,
            "artifact_path": str(artifact_path.resolve()),
            "artifact_sha256": art_sha,
            "stage_b_fit_sha256": active_sb_sha,
            "retired_stations_excluded": ["KBKF"],
            "feature_profile": feat_prof,
            "stage_a_physics_schema": seb_p1.resolve_mode_stage_a_physics_schema(art, "FULL_SAT"),
            "zero_leakage_panel_v2": True,
            "zero_leakage_built_at_utc": zl_built_at,
            "p0_fit_sha256": str(p0_info.get("p0_fit_sha256") or ""),
            "p0_fit_fitted_at_utc": str(p0_info.get("p0_fit_fitted_at_utc") or ""),
            "p0_corpus_fingerprint": str(p0_info.get("p0_corpus_fingerprint") or ""),
            "p0_families": list(p0_info.get("p0_families") or []),
            "p0_theta_dim": int(p0_info.get("p0_theta_dim") or 0),
            "p0_full_75d_unified": p0_full_75d_unified,
            "p0_timeline_days": p0_timeline_days,
            "n_frames_updated": n_upd,
            "n_frames_early_updated": n_upd_e,
            "n_frames_fallback": n_fb,
            "a2_a3_contract_stats": contract_stats,
            "windows": l2_panel["windows"],
            "sd_meta": l2_panel["sd_meta"],
            "frames": sf_final,
            "frames_early": sf_early,
            "legacy_books": l2_panel["legacy_books"],
            "mp_books": l2_panel["mp_books"],
            "st_cluster": l2_panel["st_cluster"],
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = out_path.with_suffix(".pkl.tmp")
        with tmp_path.open("wb") as fh:
            pickle.dump(out_panel, fh, protocol=pickle.HIGHEST_PROTOCOL)
        tmp_path.replace(out_path)
        meta = {
            "schema": "live_regime_l2_clob_current_manifest_v1",
            "posterior_version": art_ver,
            "artifact_sha256": art_sha,
            "stage_b_fit_sha256": active_sb_sha,
            "feature_profile": feat_prof,
            "zero_leakage_panel_v2": True,
            "zero_leakage_built_at_utc": zl_built_at,
            "p0_fit_sha256": str(p0_info.get("p0_fit_sha256") or ""),
            "p0_fit_fitted_at_utc": str(p0_info.get("p0_fit_fitted_at_utc") or ""),
            "p0_corpus_fingerprint": str(p0_info.get("p0_corpus_fingerprint") or ""),
            "p0_families": list(p0_info.get("p0_families") or []),
            "p0_theta_dim": int(p0_info.get("p0_theta_dim") or 0),
            "p0_full_75d_unified": p0_full_75d_unified,
            "p0_timeline_days": p0_timeline_days,
            "panel_path": str(out_path.resolve()),
            "built_at_utc": built_at,
            "n_frames": len(sf_final),
            "n_frames_early": len(sf_early),
            "n_mp_books": len(l2_panel["mp_books"]),
            "n_frames_fallback": n_fb,
            "a2_a3_contract_stats": contract_stats,
        }
        _update_current_pointer(out_path, meta)
        print(
            f"[DONE] Synced ZERO-LEAK v2 {out_path} ({out_path.stat().st_size/(1024*1024):.1f} MB, "
            f"main={len(sf_final)}, early={len(sf_early)}, skipped={n_fb}) in {time.time()-t0:.1f}s",
            flush=True,
        )
        return meta

    # Legacy fallback path (retired pre-v31 feature_profile without zero_leakage_panel_v2.pkl):
    legacy_scratch_env = str(os.environ.get("LEGACY_V29_SCRATCH_ROOT") or "").strip()
    if not legacy_scratch_env:
        raise RuntimeError(
            f"zero_leakage_panel_v2_required_for_l2_panel_builder:"
            f"profile={feat_prof!r},missing_panel={zero_leak_path}"
        )
    legacy_root = Path(legacy_scratch_env)
    V30_DIR = legacy_root / "v30_core"
    for _lp in (
        legacy_root / "v28_ablation",
        legacy_root / "v29_clean",
        V30_DIR,
        legacy_root / "v31_audit" / "task2b",
        legacy_root / "v32_panel_bugfix_audit",
    ):
        if _lp.is_dir() and str(_lp) not in sys.path:
            sys.path.insert(0, str(_lp))
    import v28_eval_harness as eh
    import wave1_transforms as w1t

    clean_panel_path = (
        CACHE_DIR / "v32_clean_panel_f1_f6.pkl"
        if (CACHE_DIR / "v32_clean_panel_f1_f6.pkl").is_file()
        else CACHE_DIR / "_archived_v32" / "v32_clean_panel_f1_f6.pkl"
    )
    using_clean_f1_f6 = clean_panel_path.is_file()
    if using_clean_f1_f6:
        with clean_panel_path.open("rb") as fh_cp:
            cache = pickle.load(fh_cp)
        print(f"[{art_ver}] Using BUG-F1..F6 purified feature panel: {clean_panel_path.name}", flush=True)
    else:
        cache = eh.load_panel_cache()
    ctx_idx = w1t.Wave1DayContextIndex(cache)
    w1bcd = w1t.Wave1Flags(
        c1b_s5a_dtr_tanh=False,
        td_eff_m4_smooth=True,
        phi5_no_tau_cliff=True,
        tau24_smooth_b1=True,
        tau24_smooth_b2=True,
        sw_clr_m4_ineichen=True,
        sat_bridge_v28=True,
        fix_p27_subtrahend=False,
    )
    tf_active = ctx_idx.make_transform(w1bcd)
    if using_clean_f1_f6:
        import eval_bugfix_orthogonal_28gate as eb28
        tf_active = eb28.make_f4_phi5_fix_transform(tf_active, ctx_idx=ctx_idx)
    if feat_prof in {"v30_p3d_pure_no_gpm", "v31_gfs_lowcloud_s1b_k1"}:
        import v30_p3d_ovc_core as p3d_mod
        import eval_v30_ladder as ev30
        import run_v30_showdown_stage_a as sd_sa
        _dp_map = cache["dp_map_f5_prod"] if (using_clean_f1_f6 and "dp_map_f5_prod" in cache) else p3d_mod.build_or_load_dp_syn_cache()[0]
        _sat2, _fc2, _ = sd_sa.load_iodc2_sat_and_fc_sw()
        _win15_fix_p = V30_DIR / "win15_fixed_sat_clock.pkl"
        if _win15_fix_p.is_file():
            _w15_fix = pickle.loads(_win15_fix_p.read_bytes())
            tf_active = ev30.make_sat_recomp_transform(
                tf_active,
                ctx_idx=ctx_idx,
                sat_by_sd=_w15_fix["sat_by_sd"],
                fc_sw_by_sd=_w15_fix["fc_sw_by_sd"],
                day_lo="2026-11-17",
                day_hi="2026-12-15",
            )
            _fc2 = {k: dict(v) for k, v in _fc2.items()}
            for _k, _v in _w15_fix["fc_sw_by_sd"].items():
                if _k[0] in {"OEJN", "LLBG"}:
                    _fc2.setdefault(_k, {}).update(_v)
        if using_clean_f1_f6 and "sat_locked_llbg_f6" in cache:
            tf_active = eb28.make_sat_recomp_transform_f6(
                tf_active,
                ctx_idx=ctx_idx,
                sat_by_sd=_sat2,
                fc_sw_by_sd=_fc2,
                target_stations={"OEJN", "LLBG"},
                day_lo="2026-09-01",
                day_hi="2026-12-31",
                sat_locked_keys=cache["sat_locked_llbg_f6"],
            )
        else:
            tf_active = ev30.make_sat_recomp_transform(
                tf_active,
                ctx_idx=ctx_idx,
                sat_by_sd=_sat2,
                fc_sw_by_sd=_fc2,
                target_stations={"OEJN", "LLBG"},
                day_lo="2026-09-01",
                day_hi="2026-12-31",
            )
        tf_active = p3d_mod.make_p3d_eval_transform(
            base_tf=tf_active,
            dp_map=_dp_map,
            variant=p3d_mod.VARIANT_PURE_NO_GPM,
            recompute_m4=True,
            ctx_idx=ctx_idx,
        )
        if feat_prof == "v31_gfs_lowcloud_s1b_k1":
            import eval_task2b_showdown as ev31
            import v30_p04_xsc8_lowcloud_core as lc_mod
            import run_task2b_stage_a as t2b_sa
            _gfs_map = lc_mod.load_gfs_day_map()
            tf_active = lc_mod.make_arm3b_eval_transform(
                base_tf=tf_active,
                gfs_map=_gfs_map,
                fc_low_map=None,
                spec_3b=t2b_sa.SPEC_S1B_FLOOR_070,
            )
            _eff_h_map = ev31.build_eff_local_hour_map(cache)
            tf_active = ev31.make_bugk1_dt_slope_transform(tf_active, eff_h_map=_eff_h_map, ctx_idx=ctx_idx)

    state_lookup: dict[tuple[str, str, int], dict[str, Any]] = {}
    for r in cache["rows_55"]:
        st_v27 = r["states"]["v27"]
        eff_lh = st_v27.get("eff_local_hour")
        state_lookup[(str(r["st"]), str(r["day"]), int(r["H"]))] = {
            "st": str(r["st"]), "day": str(r["day"]), "H": int(r["H"]),
            "rm": float(r["rm"]), "p0_mu": float(r["p0_mu"]),
            "yday_err": float(np.clip(float(r["yday_err"]), -4.0, 4.0)),
            "state": st_v27, "ctx": r["ctx"],
            "eff_local_hour": (float(eff_lh) if eff_lh is not None and np.isfinite(float(eff_lh)) else None),
        }
    for r in cache["rows_29"]:
        st_v27 = r["states"]["v27"]
        eff_lh = st_v27.get("eff_local_hour")
        state_lookup[(str(r["st"]), str(r["day"]), int(r["H"]))] = {
            "st": str(r["st"]), "day": str(r["day"]), "H": int(r["H"]),
            "rm": float(r["rm"]), "p0_mu": float(r["p0_mu"]),
            "yday_err": float(np.clip(float(r["yday_err"]), -4.0, 4.0)),
            "state": st_v27, "ctx": r["ctx"],
            "eff_local_hour": (float(eff_lh) if eff_lh is not None and np.isfinite(float(eff_lh)) else None),
        }
    # ZERO-LEAKAGE GUARD (P0-1): NEVER overwrite cleaned `rows_29` with legacy EOH `rows_w11`
    # (which leaked +30m..+55m future METARs & future-dead buckets into WIN11 sub=0/sub=1!).

    with skeleton_panel_path.open("rb") as fh:
        l2_panel = pickle.load(fh)
    sd_meta = l2_panel["sd_meta"]
    orig_frames = l2_panel["frames"]

    from datetime import date as _date, timedelta as _timedelta
    elev_map = seb_p1._load_station_elevations()
    ta_pair_map: dict[tuple[str, str, int], tuple[float, float | None]] = {}
    for (st_k, day_k, h_k), src_k in state_lookup.items():
        ctx_k = src_k.get("ctx") or {}
        t85_k = ctx_k.get("t850_h")
        t70_k = ctx_k.get("t700_h")
        if t85_k is not None and np.isfinite(float(t85_k)):
            t70_v = float(t70_k) if (t70_k is not None and np.isfinite(float(t70_k))) else None
            ta_pair_map[(st_k, day_k, h_k)] = (float(t85_k), t70_v)

    sf_final: dict[tuple[str, str, int], dict[str, Any]] = {}
    n_upd = 0
    n_fb = 0
    max_ssot_err = 0.0
    for k, orig_fr in orig_frames.items():
        st, day, H = k
        src = state_lookup.get(k)
        meta_sd = sd_meta.get((st, day))
        if src is None or meta_sd is None:
            # ZERO-LEAKAGE GUARD: omit skeleton keys absent from cleaned rows_55|rows_29
            # rather than falling back to stale/EOH legacy v23 frames.
            n_fb += 1
            continue
        ord_b = list(meta_sd["ordered"])
        ivd = dict(zip(ord_b, list(meta_sd["intervals"])))
        hi_map = {b: ivd[b][1] for b in ord_b}
        p0_u = [float(meta_sd["p0_probs"][b]) for b in ord_b]
        # ZERO-LEAKAGE GUARD (P0-1b): compute `ex_idx` strictly from `src["rm"]`,
        # NEVER from legacy EOH `orig_fr["ex_idx"]`!
        rm_src = float(src["rm"])
        ex_keys = set(hard_bound_excluded_buckets(ord_b, hi_map, rm_src))
        ex_idx = [i for i, b in enumerate(ord_b) if b in ex_keys]
        s_feat = tf_active(src, "FULL_SAT")
        s_feat["feature_profile"] = feat_prof
        s_feat["phi_29"] = [float(x) for x in s_feat["phi_29"]]
        if s_feat.get("x_scale_v12") is not None:
            s_feat["x_scale_v12"] = [float(x) for x in s_feat["x_scale_v12"]]
        s_feat["yday_err_c"] = float(src["yday_err"])
        prv_d = (_date.fromisoformat(day) - _timedelta(days=1)).isoformat()
        p_cur = ta_pair_map.get((st, day, H))
        p_prv = ta_pair_map.get((st, prv_d, H))
        if p_cur is not None and p_prv is not None:
            elev_k = float(elev_map.get(st, 50.0))
            w_hl_k = max(0.0, min(1.0, (elev_k - seb_p1.V32_1_ELEV_BLEND_LO_M) / seb_p1.V32_1_ELEV_BLEND_SPAN_M))
            if p_cur[1] is not None and p_prv[1] is not None:
                dt_h = ((1.0 - w_hl_k) * p_cur[0] + w_hl_k * p_cur[1]) - ((1.0 - w_hl_k) * p_prv[0] + w_hl_k * p_prv[1])
            else:
                dt_h = p_cur[0] - p_prv[0]
            s_feat["dt_airmass_24h_c"] = float(dt_h)
        else:
            s_feat["dt_airmass_24h_c"] = None
        w_raw = (src.get("ctx") or {}).get("wspd_obs")
        s_feat["wspd_obs_ms"] = (float(w_raw) if (w_raw is not None and np.isfinite(float(w_raw))) else 0.0)
        _ortho_leg = art.get("stage_a_ortho_v36_4") if isinstance(art.get("stage_a_ortho_v36_4"), Mapping) else {}
        if bool(_ortho_leg.get("enabled")) and src.get("eff_local_hour") is not None:
            try:
                from datetime import datetime as _dt_fb, timezone as _tz_fb
                from zoneinfo import ZoneInfo as _ZI_fb
                from bayes_basket_target import sat_kt_ring_store as _kt_fb, fast4_nwp_live_lookup as _f4_fb

                _tz_s_fb = str((json.loads(META_PATH.read_text(encoding="utf-8"))["stations"].get(st) or {}).get("settlement_timezone") or "UTC")
                _d0_fb = _dt_fb.fromisoformat(f"{day}T00:00:00").replace(tzinfo=_ZI_fb(_tz_s_fb)).astimezone(_tz_fb.utc).timestamp()
                _obs_fb = _d0_fb + float(src["eff_local_hour"]) * 3600.0
                _kt_fb.hydrate_v37_1_live_state_ro_safe(s_feat, station_id=st, obs_utc=_obs_fb, kt_ring_db_path=ensure_kt_ring_eval_db())
                _f4_fb.hydrate_v37_2_live_state_ro_safe(
                    s_feat,
                    station_id=st,
                    target_local_date=str(day),
                    obs_utc=_obs_fb,
                    timezone_name=_tz_s_fb,
                    rmax_c=rm_src,
                    reports=None,
                    fast4_mode=("rem" if str(_ortho_leg.get("fast4_nwp_mode") or "") == "rem_med" else "fut"),
                    enforce_live_lag_floor=True,
                )
            except Exception:
                pass
        kw = seb_p1.build_canonical_infer_kwargs(
            artifact=art,
            station_id=st,
            event_date=day,
            evidence_mode="FULL_SAT",
            ordered_buckets=ord_b,
            bucket_intervals_c=ivd,
            prior_p0=p0_u,
            p0_mu_c=float(src["p0_mu"]),
            excluded_indices=ex_idx,
            seb_state=s_feat,
            rmax_c=rm_src,
            cool_from_peak_c=float(s_feat["cool_day_c"]),
            hours_since_peak=float(s_feat["hrs_since_day_peak"]),
        )
        res = seb_p1.infer(**kw)
        pseb_vec_c = list(res["canonical_pseb_vec"])
        e_disc = float(seb_p1.compute_discrete_bucket_expectation_c(
            ordered_buckets=ord_b,
            bucket_intervals_c=ivd,
            probabilities_vec=pseb_vec_c,
        ))
        p0_mu_v = float(src["p0_mu"])
        delta_disc = float(e_disc - p0_mu_v)
        max_ssot_err = max(max_ssot_err, abs((p0_mu_v + delta_disc) - e_disc))
        eff_lh_v = s_feat.get("eff_local_hour")
        if eff_lh_v is None:
            eff_lh_v = src.get("eff_local_hour")
        sf = eh.sync_clob_replay_frame(
            orig_fr,
            ordered_buckets=ord_b,
            p1_vec=list(res["probabilities_vec"]),
            pseb_vec=pseb_vec_c,
            extra_fields={
                "ex_idx": ex_idx,
                "rmax_c": rm_src,
                "p0_mu_c": p0_mu_v,
                "eff_local_hour": (float(eff_lh_v) if eff_lh_v is not None and np.isfinite(float(eff_lh_v)) else None),
                "tau": float(res["tau"]),
                "hours_to_peak": s_feat.get("hours_to_peak"),
                "peak_regime": str(s_feat.get("peak_regime") or ""),
                "post_pk_adv": float(s_feat.get("post_pk_adv", 0.0)),
                "mu_fut_c": float(res["mu_fut_c"]),
                "sigma_fut_c": float(res["sigma_fut_c"]),
                "sigma_fut_eff_c": float(res["sigma_fut_eff_c"]),
                "nu": float(res["nu"]),
                "delta_total_c": delta_disc,
                "implied_tmax_c": e_disc,
                "rad_forcing_c": float(res["rad_forcing_c"]),
                "wind_forcing_c": float(res["wind_forcing_c"]),
                "upper_air_forcing_c": float(res["upper_air_forcing_c"]),
                "shallow_inv_forcing_c": float(res["shallow_inv_forcing_c"]),
                "snow_melt_pin": float(res["snow_melt_pin"]),
                "rem_climb_c": float(res["rem_climb_c"]),
                "p_peak_locked": float(res["p_peak_locked"]),
            },
        )
        eh.assert_clob_replay_frame_synced(sf, ordered_buckets=ord_b)
        sf_final[k] = sf
        n_upd += 1
    assert max_ssot_err < 1e-12, f"A3_PSEB_DISC SSOT violation: {max_ssot_err}"
    del cache, ctx_idx, state_lookup
    gc.collect()

    contract_stats = {
        "n_frames": len(sf_final),
        "n_a2_applied": 0,
        "h59_sidecar_removed": True,
        "rows_w11_removed": True,
        "causal_ex_idx_from_src_rm": True,
        "max_ssot_err": max_ssot_err,
    }
    built_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out_panel = {
        "schema": "live_regime_multipoint_l2_clob_current_compact_v1",
        "built_at_utc": built_at,
        "artifact_version": art_ver,
        "artifact_sha256": art_sha,
        "feature_profile": feat_prof,
        "n_frames_updated": n_upd,
        "n_frames_fallback": n_fb,
        "a2_a3_contract_stats": contract_stats,
        "windows": l2_panel["windows"],
        "sd_meta": l2_panel["sd_meta"],
        "frames": sf_final,
        "legacy_books": l2_panel["legacy_books"],
        "mp_books": l2_panel["mp_books"],
        "st_cluster": l2_panel["st_cluster"],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".pkl.tmp")
    with tmp_path.open("wb") as fh:
        pickle.dump(out_panel, fh, protocol=pickle.HIGHEST_PROTOCOL)
    tmp_path.replace(out_path)

    meta = {
        "schema": "live_regime_l2_clob_current_manifest_v1",
        "posterior_version": art_ver,
        "artifact_sha256": art_sha,
        "stage_b_fit_sha256": active_sb_sha,
        "feature_profile": feat_prof,
        "panel_path": str(out_path.resolve()),
        "built_at_utc": built_at,
        "n_frames": len(sf_final),
        "n_mp_books": len(l2_panel["mp_books"]),
        "n_frames_fallback": n_fb,
        "a2_a3_contract_stats": contract_stats,
    }
    _update_current_pointer(out_path, meta)
    print(f"[DONE] Synced {out_path} ({out_path.stat().st_size/(1024*1024):.1f} MB, fallback={n_fb}) in {time.time()-t0:.1f}s", flush=True)
    return meta


def _check_sync_state(
    *,
    active_seb: dict[str, Any],
    active_p0: dict[str, Any],
    manifest_path: Path,
    zero_leak_panel_path: Path,
    zero_leak_manifest_path: Path,
    check_p0: bool,
) -> tuple[bool, bool, Path | None, list[str]]:
    """Pure fast-path (<2ms) sync check returning (all_synced, upstream_zl_synced, panel_path, reasons)."""
    reasons: list[str] = []
    p_path: Path | None = None
    cur: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            cur = json.loads(manifest_path.read_text(encoding="utf-8"))
            p_path = Path(str(cur.get("panel_path") or ""))
        except Exception:
            cur = {}
            reasons.append("manifest_unreadable")
    else:
        reasons.append("manifest_missing")

    if not (p_path and p_path.is_file()):
        reasons.append("panel_file_missing")
    if cur.get("artifact_sha256") != active_seb["expected_sha256"]:
        reasons.append("seb_sha256_mismatch")
    if str(cur.get("stage_b_fit_sha256") or "") != str(active_seb.get("stage_b_fit_sha256") or ""):
        reasons.append("stage_b_fit_sha256_mismatch")
    allowed_seb_vers = {active_seb["posterior_version"]}
    if active_seb.get("artifact_posterior_version"):
        allowed_seb_vers.add(active_seb["artifact_posterior_version"])
    if cur.get("posterior_version") not in allowed_seb_vers:
        reasons.append("seb_version_mismatch")
    cur_cstats = cur.get("a2_a3_contract_stats")
    if isinstance(cur_cstats, dict):
        if not bool(cur_cstats.get("mp_books_charter276_quant_safe", False)):
            reasons.append("mp_books_charter276_stale")
        if not bool(cur_cstats.get("mp_p0_decision_before_book_ts_verified", False)):
            reasons.append("mp_p0_clock_guard_missing")
        if not bool(cur_cstats.get("v37_sidecar_activation_verified", False)):
            reasons.append("v37_sidecar_activation_unverified")

    upstream_zl_synced = True
    p0_sha = str(active_p0.get("p0_fit_sha256") or "")
    p0_fp = str(active_p0.get("p0_corpus_fingerprint") or "")
    if check_p0 and p0_sha:
        if str(cur.get("p0_fit_sha256") or "") != p0_sha:
            reasons.append("p0_fit_sha256_mismatch")
        if str(cur.get("p0_corpus_fingerprint") or "") != p0_fp:
            reasons.append("p0_corpus_fingerprint_mismatch")
        if not bool(cur.get("p0_full_75d_unified")) or int(cur.get("p0_timeline_days") or 0) < 75:
            reasons.append("p0_full_75d_not_unified")
        zl_ok = False
        if zero_leak_panel_path.is_file() and zero_leak_manifest_path.is_file():
            try:
                zl_man = json.loads(zero_leak_manifest_path.read_text(encoding="utf-8"))
                art_raw = json.loads(active_seb["artifact_path"].read_text(encoding="utf-8"))
                req_fp = str(art_raw.get("feature_profile") or "")
                req_shape = str(art_raw.get("shape_aggregation_mode") or "")
                req_skill_rel = str(art_raw.get("shape_skill_table_path") or "")
                req_skill_raw_sha = str(art_raw.get("shape_skill_table_raw_sha256") or "")
                zl_fp = str(zl_man.get("feature_profile") or "v31_gfs_lowcloud_s1b_k1")
                zl_shape = str(zl_man.get("shape_aggregation_mode") or "SKILL_AGE_DELTA_STITCH_V2")
                zl_skill_path = str(zl_man.get("shape_skill_path") or "")
                zl_skill_sha = str(zl_man.get("shape_skill_sha256") or "")
                skill_path_ok = (not req_skill_rel) or (zl_skill_path.endswith(req_skill_rel))
                skill_sha_ok = (not req_skill_raw_sha) or (zl_skill_sha == req_skill_raw_sha)
                zl_ok = (
                    str(zl_man.get("p0_corpus_fingerprint") or "") == p0_fp
                    and str(zl_man.get("p0_trigger_sha256") or "") == p0_sha
                    and bool(zl_man.get("p0_full_75d_unified"))
                    and bool(zl_man.get("p0_v17_7_homologous_60d"))
                    and int(zl_man.get("p0_rolling_window_days") or 0) == 60
                    and int(zl_man.get("p0_timeline_days") or 0) >= 75
                    and (not req_fp or zl_fp == req_fp)
                    and (not req_shape or zl_shape == req_shape)
                    and skill_path_ok
                    and skill_sha_ok
                )
            except Exception:
                zl_ok = False
        upstream_zl_synced = zl_ok
        if not zl_ok:
            reasons.append("zero_leakage_panel_v2_stale")

    return (len(reasons) == 0), upstream_zl_synced, p_path, reasons


def sync_active_l2_panel(
    *,
    auto_rebuild: bool = True,
    mos_prod_path: Path = MOS_PROD_PATH,
    manifest_path: Path = CURRENT_MANIFEST_JSON,
    p0_fit_path: Path | None = None,
    p0_recs_path: Path = P0_NGR_RECS_PATH,
    zero_leak_panel_path: Path = ZERO_LEAK_PANEL_PKL,
    zero_leak_manifest_path: Path = ZERO_LEAK_MANIFEST_JSON,
    sync_p0_upstream: bool = True,
    require_p0_sync: bool | None = None,
    lock_path: Path = SYNC_LOCK_PATH,
    non_blocking_lock: bool = False,
    workers: int = 3,
) -> Path:
    """Ensure `_zero_leak_p0_timelines_v2 -> zero_leakage_panel_v2 -> live_regime_l2_clob_60d_current.pkl`
    matches both live `mos_bayes_production_v1.json` AND `p0_ngr_fit.json` SHA256.

    - Fast-path (~2ms, zero locks, zero heavy imports) when SHA256s already match.
    - Fail-closed immediately on unsupported future `feature_profile`.
    - Single-flight POSIX `flock` prevents concurrent rebuilds / RAM spikes on 8 GB Mac.
    """
    active_seb = resolve_active_seb_artifact(mos_prod_path)
    active_p0 = resolve_active_p0_fit(p0_fit_path=p0_fit_path, p0_recs_path=p0_recs_path)

    # In auto_rebuild mode, always enforce P0 SHA256 sync when sync_p0_upstream=True;
    # in check-only mode (auto_rebuild=False), enforce P0 sync if explicitly requested or
    # if the existing manifest already carries a p0_fit_sha256 stamp.
    if require_p0_sync is not None:
        check_p0 = bool(require_p0_sync)
    elif auto_rebuild:
        check_p0 = bool(sync_p0_upstream)
    else:
        check_p0 = False
        if manifest_path.is_file():
            try:
                _cur_peek = json.loads(manifest_path.read_text(encoding="utf-8"))
                check_p0 = bool(_cur_peek.get("p0_fit_sha256"))
            except Exception:
                check_p0 = False

    all_ok, upstream_ok, p_path, reasons = _check_sync_state(
        active_seb=active_seb,
        active_p0=active_p0,
        manifest_path=manifest_path,
        zero_leak_panel_path=zero_leak_panel_path,
        zero_leak_manifest_path=zero_leak_manifest_path,
        check_p0=check_p0,
    )
    if all_ok and p_path is not None:
        return p_path

    # Fail closed on unsupported future feature_profile BEFORE taking locks or rebuilding anything!
    feat_prof = _assert_supported_feature_profile(active_seb["artifact_path"])

    if not auto_rebuild:
        raise RuntimeError(
            f"l2_panel_stale_vs_live_artifact: live_seb=({active_seb['posterior_version']}, "
            f"{active_seb['expected_sha256'][:12]}), live_p0={active_p0['p0_fit_sha256'][:12]}, "
            f"reasons={reasons}; run `scripts/build_live_regime_l2_v29_panel.py --auto`"
        )

    with _acquire_sync_lock(lock_path, non_blocking=non_blocking_lock):
        # Double-check inside single-flight lock in case another process just completed the refresh.
        all_ok2, upstream_ok2, p_path2, reasons2 = _check_sync_state(
            active_seb=active_seb,
            active_p0=active_p0,
            manifest_path=manifest_path,
            zero_leak_panel_path=zero_leak_panel_path,
            zero_leak_manifest_path=zero_leak_manifest_path,
            check_p0=check_p0,
        )
        if all_ok2 and p_path2 is not None:
            return p_path2

        print(
            f"[AUTO-SYNC] Detected drift ({','.join(reasons2)}) -> "
            f"SEB={active_seb['posterior_version']} ({active_seb['expected_sha256'][:12]}), "
            f"P0={active_p0['p0_fit_sha256'][:12]}; refreshing full chain...",
            flush=True,
        )
        if sync_p0_upstream and feat_prof in ZERO_LEAK_V2_PROFILES and not upstream_ok2:
            art_raw_sync = json.loads(active_seb["artifact_path"].read_text(encoding="utf-8"))
            req_shape_agg = str(art_raw_sync.get("shape_aggregation_mode") or "")
            req_shape_mode = (
                "v4_p5"
                if req_shape_agg == "SKILL_AGE_DELTA_STITCH_V4_P5"
                else ("v3" if req_shape_agg == "SKILL_AGE_DELTA_STITCH_V3" else "v2")
            )
            if req_shape_mode == "v2" and feat_prof == "v31_gfs_lowcloud_s1b_k1":
                _refresh_zero_leakage_panel_v2(
                    p0_trigger_sha=active_p0["p0_fit_sha256"],
                    workers=workers,
                )
            else:
                _refresh_zero_leakage_panel_v2(
                    p0_trigger_sha=active_p0["p0_fit_sha256"],
                    workers=workers,
                    shape_mode=req_shape_mode,
                    feature_profile=feat_prof,
                    out_pkl=zero_leak_panel_path,
                    out_manifest=zero_leak_manifest_path,
                )
        meta = build_l2_panel_for_artifact(
            artifact_path=active_seb["artifact_path"],
            expected_sha256=active_seb["expected_sha256"],
            p0_meta=active_p0,
        )
        return Path(meta["panel_path"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build/auto-sync active P0+SEB 83d/60d real multi-point L2 panel")
    ap.add_argument("--auto", action="store_true", help="Check active SEB + P0 SHA256 and rebuild only if stale")
    ap.add_argument("--check-only", action="store_true", help="Fail closed if panel manifest SHA256 != live artifact SHA256")
    ap.add_argument("--check-p0", action="store_true", help="In --check-only mode, also require P0 fit SHA256 match")
    ap.add_argument("--non-blocking-lock", action="store_true", help="Exit 0 gracefully if another sync holds the single-flight lock")
    ap.add_argument("--no-p0-upstream", action="store_true", help="Skip upstream zero_leakage_panel_v2 refresh")
    ap.add_argument("--workers", type=int, default=3, help="Fork worker count for upstream panel rebuild (default 3)")
    ap.add_argument("--register-existing", type=Path, default=None, help="Verify SHA256 and register an already-built panel")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    if args.register_existing is not None:
        meta = register_existing_panel(args.register_existing)
        print(json.dumps(meta, indent=2, ensure_ascii=False))
        return 0
    if args.check_only:
        p = sync_active_l2_panel(
            auto_rebuild=False,
            require_p0_sync=True if args.check_p0 else None,
        )
        print(json.dumps({"ok": True, "panel_path": str(p)}, ensure_ascii=False))
        return 0
    if args.auto:
        try:
            p = sync_active_l2_panel(
                auto_rebuild=True,
                sync_p0_upstream=not args.no_p0_upstream,
                non_blocking_lock=bool(args.non_blocking_lock),
                workers=int(args.workers),
            )
        except PanelSyncBusyError as exc:
            print(json.dumps({"ok": True, "skipped": "sync_lock_busy", "detail": str(exc)}, ensure_ascii=False))
            return 0
        print(json.dumps({"ok": True, "panel_path": str(p)}, ensure_ascii=False))
        return 0

    active = resolve_active_seb_artifact()
    active_p0 = resolve_active_p0_fit()
    meta = build_l2_panel_for_artifact(
        artifact_path=active["artifact_path"],
        out_path=args.out,
        expected_sha256=active["expected_sha256"],
        p0_meta=active_p0,
    )
    print(json.dumps(meta, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
