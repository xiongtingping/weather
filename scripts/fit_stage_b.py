#!/usr/bin/env python3
"""Decoupled Daily Read-Only Full-Fusion (16-DOF) Stage-B Auto-Fitter & Walk-Forward Gate.

Mirrors `scripts/fit_p0_ngr.py` for Layer-3 (`Stage-B` `P0 x P_seb_cal -> P1` fusion):
  1. Keeps `Stage-A` (`config/artifacts/p0_seb_bayes_vXX.json`, including `D3` standalone
     fine-grid temperature calibration) sealed and immutable.
  2. Incrementally maintains a compact, pure-probability Stage-A fine-grid cache
     (`/Users/xiong/weather_hot/cache/stage_b_rolling_bgrid_v1.npz` + `.meta.json`) across
     all closed formal-truth days (`zero_leakage_panel_v2.pkl` `<= 2026-12-15` +
     `incremental_closed_days.sync_incremental_closed_day_rows()` `>= 2026-12-16`), keyed
     by `(bound_stage_a_sha256, p0_corpus_fingerprint)`.
  3. Runs strict `< day` rolling-60d causal walk-forward OOS validation (`max(train_day - eval_day) == -1`,
     incremental ledger cached per day so daily runs evaluate in < 2s!) checking:
       - Overall `P1 LogLoss` (`delta_p1_ll_bps <= 0.0`)
       - `Top-1 ECE` calibration (`delta_ece_bps <= +15.0`)
       - Five terrain clusters `G2-Cluster` (`max_cluster5_delta_p1_ll_bps <= +10.0`, i.e. `+0.0010` nats)
  4. Fits all 16 bounded Stage-B parameters (`s3[0..10]` dual-mode with `s3[3]==0.0` &
     `s3_mo[4] >= s3_fs[4]`, plus `stage_b_v2_params`) on the latest rolling 60 closed days
     and writes `data/runtime/bayes_basket_target_nwp/stage_b_fit_v1.json` (+ dated snapshot).
  5. Pointer update policy:
     - `--stage-only` (or when `stage_b_active_pointer.json` does not exist yet and `--activate-pointer`
       is not passed): stages `stage_b_fit_v1.json` without activating live serving pointer.
     - `--auto-pointer` (used by daily `fit_stage_b_sweep.sh`): updates `stage_b_active_pointer.json`
       ONLY IF `stage_b_active_pointer.json` is already `enabled == True` AND `verdict == "PASS"`.
     - `--activate-pointer`: explicitly activates `stage_b_active_pointer.json` (requires `verdict == "PASS"`).

100% READ-ONLY on all SQLite databases (`?mode=ro` + `PRAGMA query_only=ON`).
Apple Silicon 8 GB RAM compliant (`OMP=1`, `<= 3` fork workers with `gc.freeze()`).
"""
from __future__ import annotations

import os

for _ek in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ.setdefault(_ek, "1")

import argparse
import concurrent.futures as cf
from datetime import date, datetime, timedelta, timezone
import gc
import json
import math
import multiprocessing as mp
from pathlib import Path
import pickle
import resource
import sys
import time
from typing import Any, Mapping, Sequence

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
HOT = Path("/Users/xiong/weather_hot")
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from bayes_basket_target import fast4_nwp_live_lookup as f4_live  # noqa: E402
from bayes_basket_target import incremental_closed_days as icd  # noqa: E402
from bayes_basket_target import p0_analog_shift as PAS  # noqa: E402
from bayes_basket_target import p2_intraday_kalman as p2_kf  # noqa: E402
from bayes_basket_target import sat_kt_ring_store as kt_store  # noqa: E402
from bayes_basket_target import seb_bayes_p1 as seb_p1  # noqa: E402
from bayes_basket_target import stage_a_w6_ortho_weather_experts as w6_wx  # noqa: E402
from bayes_basket_target import stage_b_runtime as sb_rt  # noqa: E402
from bayes_basket_target.metar_trajectory import hard_bound_excluded_buckets  # noqa: E402
import build_live_regime_l2_v29_panel as b29  # noqa: E402
import replay_p0_strict_oos as rpso  # noqa: E402

MOS_PROD_PATH = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
ZERO_LEAK_PANEL_PKL = HOT / "cache" / "zero_leakage_panel_v2.pkl"
BGRID_CACHE_NPZ = HOT / "cache" / "stage_b_rolling_bgrid_v1.npz"
BGRID_CACHE_META = HOT / "cache" / "stage_b_rolling_bgrid_v1.meta.json"
WF_LEDGER_CACHE_PKL = HOT / "cache" / "stage_b_wf_ledger_v1.pkl"
ARCHIVE_FIT_DIR = HOT / "cache" / "stage_b_daily_fit_archive"

WINDOW_DAYS_DEFAULT = 60
MIN_TRAIN_DAYS_DEFAULT = 15
RETENTION_BGRID_DAYS = 110
PRIOR_STRENGTH_DEFAULT = 0.0025
K_MAX = 12
G_FINE = 169
MAX_EXPERTS = 4

_EXTRACT_CTX: dict[str, Any] = {}


def _rss_mb() -> float:
    raw = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return round(raw / (1024.0 * 1024.0) if sys.platform == "darwin" else raw / 1024.0, 1)


def load_base_stage_a_artifact(
    artifact_path: Path | None = None,
    *,
    mos_prod_path: Path = MOS_PROD_PATH,
) -> tuple[dict[str, Any], Path]:
    """Load the sealed Stage-A JSON artifact directly (without any decoupled Stage-B overlay)."""
    if artifact_path is not None:
        p = Path(artifact_path).resolve()
        raw = json.loads(p.read_text(encoding="utf-8"))
        art = seb_p1.validate_artifact(raw, expected_sha256=str(raw.get("content_sha256") or "") or None)
        return art, p
    mp_doc = json.loads(mos_prod_path.read_text(encoding="utf-8"))
    rel = str(mp_doc["seb_artifact_path"])
    p = (ROOT / rel).resolve()
    exp_sha = str(mp_doc["seb_artifact_content_sha256"])
    raw = json.loads(p.read_text(encoding="utf-8"))
    art = seb_p1.validate_artifact(raw, expected_sha256=exp_sha)
    return art, p


def extract_strictly_causal_pre_cutoff_theta16(stage_a_art: Mapping[str, Any]) -> np.ndarray:
    """Extract strictly causal pre-`10-23` Stage-B baseline anchor (zero `>= 10-23` peeking) when available."""
    theta_live = sb_rt.extract_baseline_theta16_from_stage_a(stage_a_art)
    regimes = stage_a_art.get("stage_b_v2_regimes")
    sbv4_cal = stage_a_art.get("stage_b_v4_cal")
    out = theta_live.copy()
    if isinstance(sbv4_cal, Mapping):
        # Undo post-10-22 delta_s3_4 fit so pre-pool-cutoff walk-forward anchor has zero >=10-23 peeking
        params_full = sbv4_cal.get("params") or {}
        d_fs = float(params_full.get("delta_s3_4_fs", 0.0))
        s3_4_orig = float(stage_a_art["modes"]["FULL_SAT"]["pooling_s3_global"][4]) - d_fs
        out[3] = s3_4_orig
        out[4] = 0.0
    if isinstance(regimes, Mapping) and isinstance(regimes.get("pre1023"), Mapping):
        pre = regimes["pre1023"]
        out[11] = max(0.0, float(pre.get("kappa_prec", out[11])))
        out[12] = max(0.0, float(pre.get("alpha_decay", out[12])))
        out[13] = max(0.0, float(pre.get("c_temp_mis", out[13])))
        out[14] = float(pre.get("gamma_p0", out[14]))
        out[15] = float(pre.get("gamma_pseb", out[15]))
    return sb_rt.clamp_theta16(out)


def _extract_bgrid_worker(span: tuple[int, int]) -> dict[str, Any]:
    """Fork worker capturing exact Stage-A N-expert fine-grid CDFs via `seb_p1.infer`."""
    c = _EXTRACT_CTX
    rows = c["rows"]
    art = c["art"]
    elev_map = c["elev_map"]
    tz_map = c["tz_map"]
    kf_by_mode = c["kf_by_mode"]
    kt_eval_db = c["kt_eval_db"]
    f4_mode = c["f4_mode"]
    is_w6 = bool(c["is_w6"])

    captured: list[dict[str, Any]] = []
    orig_sb2 = seb_p1._infer_stage_b_v2_serial_pchip_frame

    def _cap_sb2(**kw: Any) -> dict[str, Any]:
        captured.append(dict(kw))
        return orig_sb2(**kw)

    x0_l, dx_l, wb_l = [], [], []
    Fu_l, wh_l = [], []
    shi_l, p0L_l, mu0_l, sig0_l = [], [], [], []
    kc_l, lm_l, b0_l, nl_l = [], [], [], []
    tv_l, gpk_l, wi_l, fs_l, H_l = [], [], [], [], []
    st_l, day_l, c5_l = [], [], []
    parity_samples: list[dict[str, Any]] = []

    for idx in range(span[0], span[1]):
        r = rows[idx]
        st = str(r["st"]).upper()
        day = str(r["day"])
        H = int(r["H"])
        if st not in rpso.ST_TO_CLUSTER:
            continue
        yt = float(r["yt"]) if r.get("yt") is not None else float("nan")
        if not math.isfinite(yt):
            continue
        ord_b = [str(b) for b in r["ordered"]]
        K = len(ord_b)
        if K <= 1 or K > K_MAX:
            continue
        ivs = list(r["ivs"])
        ivd = dict(zip(ord_b, ivs))
        hi_map = {b: ivd[b][1] for b in ord_b}
        p0_u = [float(x) for x in r["p0_u"][:K]]
        s0 = sum(p0_u)
        if s0 <= 1e-12:
            continue
        p0_u = [x / s0 for x in p0_u]
        hb_src = float(r["hard_bound_c"]) if r.get("hard_bound_c") is not None else float(r["rm"])
        ex_set = set(hard_bound_excluded_buckets(ord_b, hi_map, hb_src))
        ex_idx = [bi for bi, b in enumerate(ord_b) if b in ex_set]
        wi = int(r["wi"])
        if wi < 0 or wi >= K or wi in ex_idx or (K - len(ex_idx)) < 1:
            continue

        has_fs = bool(r.get("has_full_sat", True))
        ev_mode = "FULL_SAT" if has_fs else "METAR_ONLY_NO_SAT"
        sf = dict(r["state"])
        sf["feature_profile"] = str(art.get("feature_profile") or "")

        kf_m = (kf_by_mode.get(ev_mode) or {}).get((st, day, H))
        if kf_m is not None:
            sf["kalman_b_hat"], sf["kalman_v_hat"], sf["kalman_nis"] = kf_m

        if sf.get("phi_29_v34") is None and sf.get("phi_29") is not None:
            p29 = [float(x) for x in sf["phi_29"]]
            p29[7] *= seb_p1.v34_compute_density_ratio(float(elev_map.get(st, 50.0)))
            for rj in seb_p1.V34_FULL_SAT_RETIRED_MEAN_SLOTS:
                p29[rj] = 0.0
            sf["phi_29_v34"] = p29
        if sf.get("x_scale_v12_v34") is None and sf.get("x_scale_v12") is not None:
            xv = [float(x) for x in sf["x_scale_v12"]]
            rem0 = max(0.0, min(1.0, 1.0 - float(sf.get("tau", 0.0))))
            rem24 = max(0.0, min(1.0, 1.0 - float(sf.get("tau_24h", sf.get("tau", 0.0)))))
            _, x12 = seb_p1._compute_clim_scale_v5(
                st, day, float(sf["eff_local_hour"]), rem24, float(sf["c_fut_max_c"])
            )
            sf["x_scale_v12_v34"] = [
                (xv[0] / rem0) * rem24 if rem0 > 1e-6 else 0.0,
                (xv[1] / rem0) * rem24 if rem0 > 1e-6 else 0.0,
                0.0,
                float(xv[3]),
                float(x12),
                0.0,
                0.0,
            ]

        cut_ts = r.get("cutoff_ts")
        if cut_ts is not None:
            obs_ceil = float(cut_ts) - 60.0
            if sf.get("lo_6h") is None or sf.get("upwind_kt_40km_gsol") is None:
                kt_store.hydrate_v37_1_live_state_ro_safe(
                    sf,
                    station_id=st,
                    obs_utc=obs_ceil,
                    kt_ring_db_path=kt_eval_db,
                )
            if sf.get("dt_1h_c") is None or sf.get("fast4_nwp_phi") is None:
                f4_live.hydrate_v37_2_live_state_ro_safe(
                    sf,
                    station_id=st,
                    target_local_date=day,
                    obs_utc=obs_ceil,
                    timezone_name=str(tz_map.get(st, "UTC")),
                    rmax_c=hb_src,
                    reports=None,
                    fast4_mode=f4_mode,
                    enforce_live_lag_floor=True,
                )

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
            seb_state=sf,
            rmax_c=hb_src,
            cool_from_peak_c=float(sf["cool_day_c"]),
            hours_since_peak=float(sf["hrs_since_day_peak"]),
        )

        captured.clear()
        seb_p1._infer_stage_b_v2_serial_pchip_frame = _cap_sb2  # type: ignore[assignment]
        try:
            res = seb_p1.infer(**kw)
        finally:
            seb_p1._infer_stage_b_v2_serial_pchip_frame = orig_sb2  # type: ignore[assignment]

        if not captured:
            continue

        fu4 = np.zeros((MAX_EXPERTS, G_FINE), dtype=np.float32)
        wh4 = np.zeros(MAX_EXPERTS, dtype=np.float64)
        ok_grid = True
        if is_w6 and "w6_w_rad_wx" in res:
            ww = float(res["soft_season_w_warm"])
            wr = float(res["w6_w_rad_wx"])
            wx_sh = float((art.get("stage_a_ortho_w6_weather") or {}).get("wx_share", w6_wx.DEFAULT_WX_SHARE))
            bg_sh = 1.0 - wx_sh
            raw_ws = [bg_sh * ww, bg_sh * (1.0 - ww), wx_sh * wr, wx_sh * (1.0 - wr)]
            active_slots = [hi for hi, wv in enumerate(raw_ws) if wv > w6_wx.BOUNDARY_EPS]
            if len(captured) != len(active_slots):
                continue
            w_tot = sum(raw_ws[hi] for hi in active_slots)
            for ci, hi in enumerate(active_slots):
                fu_c = np.asarray(captured[ci]["F_u_1d"], dtype=np.float32)
                if fu_c.shape != (G_FINE,):
                    ok_grid = False
                    break
                fu4[hi] = fu_c
                wh4[hi] = raw_ws[hi] / w_tot
        elif len(captured) == 2:
            ww = float(res.get("soft_season_w_warm", 0.5))
            for ci, wv in ((0, ww), (1, 1.0 - ww)):
                fu_c = np.asarray(captured[ci]["F_u_1d"], dtype=np.float32)
                if fu_c.shape != (G_FINE,):
                    ok_grid = False
                    break
                fu4[ci] = fu_c
                wh4[ci] = wv
        else:
            fu_c = np.asarray(captured[0]["F_u_1d"], dtype=np.float32)
            if fu_c.shape != (G_FINE,):
                ok_grid = False
            else:
                fu4[0] = fu_c
                wh4[0] = 1.0
        if not ok_grid:
            continue

        ck0 = captured[0]
        shi_pad = np.full(K_MAX, 1e6, dtype=np.float64)
        p0L_pad = np.zeros(K_MAX, dtype=np.float64)
        lm_pad = np.zeros(K_MAX, dtype=bool)
        shi_pad[:K] = np.asarray(ck0["shi_raw"][:K], dtype=np.float64)
        p0L_pad[:K] = np.asarray(ck0["p0_L_1d"][:K], dtype=np.float64)
        lm_pad[:K] = np.asarray(ck0["live_mask_1d"][:K], dtype=bool)

        loc_i = len(st_l)
        x0_l.append(float(ck0["x0"]))
        dx_l.append(float(ck0["dx"]))
        wb_l.append(float(ck0["w_bin"]))
        Fu_l.append(fu4)
        wh_l.append(wh4)
        shi_l.append(shi_pad)
        p0L_l.append(p0L_pad)
        mu0_l.append(float(ck0["mu0_L"]))
        sig0_l.append(float(ck0["sig0_L"]))
        kc_l.append(int(ck0["k_cnt"]))
        lm_l.append(lm_pad)
        b0_l.append(int(ck0["b0"]))
        nl_l.append(int(ck0["n_live"]))
        tv_l.append(float(ck0["tau"]))
        gpk_l.append(float(ck0["g_pk"]))
        wi_l.append(wi)
        fs_l.append(has_fs)
        H_l.append(H)
        st_l.append(st)
        day_l.append(day)
        c5_l.append(str(rpso.ST_TO_CLUSTER[st]))

        if len(parity_samples) < 12 and (loc_i % 350 == 0):
            parity_samples.append(
                {
                    "loc_idx": loc_i,
                    "K": K,
                    "p1_live": [float(v) for v in res["probabilities_vec"]],
                    "pseb_live": [float(v) for v in res["canonical_pseb_vec"]],
                }
            )

    kt_store.close_cached_ro_connections()
    f4_live.close_cached_connections()
    return {
        "x0": np.array(x0_l, dtype=np.float64),
        "dx": np.array(dx_l, dtype=np.float64),
        "w_bin": np.array(wb_l, dtype=np.float64),
        "Fu_4": np.array(Fu_l, dtype=np.float32) if Fu_l else np.zeros((0, MAX_EXPERTS, G_FINE), dtype=np.float32),
        "wh_4": np.array(wh_l, dtype=np.float64) if wh_l else np.zeros((0, MAX_EXPERTS), dtype=np.float64),
        "shi": np.array(shi_l, dtype=np.float64) if shi_l else np.zeros((0, K_MAX), dtype=np.float64),
        "p0_L": np.array(p0L_l, dtype=np.float64) if p0L_l else np.zeros((0, K_MAX), dtype=np.float64),
        "mu0_L": np.array(mu0_l, dtype=np.float64),
        "sig0_L": np.array(sig0_l, dtype=np.float64),
        "k_cnt": np.array(kc_l, dtype=np.int64),
        "lm": np.array(lm_l, dtype=bool) if lm_l else np.zeros((0, K_MAX), dtype=bool),
        "b0": np.array(b0_l, dtype=np.int64),
        "n_live": np.array(nl_l, dtype=np.int64),
        "tv": np.array(tv_l, dtype=np.float64),
        "g_pk": np.array(gpk_l, dtype=np.float64),
        "wi": np.array(wi_l, dtype=np.int64),
        "has_full_sat": np.array(fs_l, dtype=bool),
        "H": np.array(H_l, dtype=np.int32),
        "st_list": st_l,
        "day_list": day_l,
        "c5_list": c5_l,
        "parity_samples": parity_samples,
    }


def _extract_rows_to_bgrid(
    rows: list[dict[str, Any]],
    stage_a_art: Mapping[str, Any],
    *,
    tz_map: Mapping[str, str],
    workers: int = 3,
) -> tuple[dict[str, np.ndarray], list[str], list[str], list[str], list[dict[str, Any]]]:
    """Extract Stage-A N-expert fine-grid arrays for `rows` using `<= 3` fork workers."""
    arr_keys = (
        "x0",
        "dx",
        "w_bin",
        "Fu_4",
        "wh_4",
        "shi",
        "p0_L",
        "mu0_L",
        "sig0_L",
        "k_cnt",
        "lm",
        "b0",
        "n_live",
        "tv",
        "g_pk",
        "wi",
        "has_full_sat",
        "H",
    )
    if not rows:
        empty = {
            k: np.zeros((0,), dtype=np.float64)
            for k in arr_keys
            if k not in ("Fu_4", "wh_4", "shi", "p0_L", "lm", "k_cnt", "b0", "n_live", "wi", "has_full_sat", "H")
        }
        empty["Fu_4"] = np.zeros((0, MAX_EXPERTS, G_FINE), dtype=np.float32)
        empty["wh_4"] = np.zeros((0, MAX_EXPERTS), dtype=np.float64)
        empty["shi"] = np.zeros((0, K_MAX), dtype=np.float64)
        empty["p0_L"] = np.zeros((0, K_MAX), dtype=np.float64)
        empty["lm"] = np.zeros((0, K_MAX), dtype=bool)
        for ik in ("k_cnt", "b0", "n_live", "wi"):
            empty[ik] = np.zeros((0,), dtype=np.int64)
        empty["has_full_sat"] = np.zeros((0,), dtype=bool)
        empty["H"] = np.zeros((0,), dtype=np.int32)
        return empty, [], [], [], []

    # Causal per-(station, day) OU2D Kalman precomputation
    st_arr = np.array([str(r["st"]).upper() for r in rows], dtype=object)
    day_arr = np.array([str(r["day"]) for r in rows], dtype=object)
    h_arr = np.array([int(r["H"]) for r in rows], dtype=np.int32)
    eh_arr = np.array([float(r["state"]["eff_local_hour"]) for r in rows], dtype=np.float64)
    to_arr = np.array([float(r["state"]["t_obs_c"]) for r in rows], dtype=np.float64)
    cn_arr = np.array(
        [float(r["state"]["t_obs_c"]) - float(r["state"]["t_dev_c"]) for r in rows],
        dtype=np.float64,
    )
    packed = p2_kf.pack_causal_trajectories(st_arr, day_arr, h_arr, eh_arr, to_arr, cn_arr)
    kf_by_mode: dict[str, dict[tuple[str, str, int], tuple[float, float, float]]] = {}
    for m_nm in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        if seb_p1.resolve_mode_stage_a_physics_schema(stage_a_art, m_nm) != seb_p1.STAGE_A_PHYSICS_SCHEMA_V34:
            continue
        p2_p = stage_a_art["modes"][m_nm]["v34_0_p2_kalman_params"]
        kf_res = p2_kf.run_causal_ou2d_kalman(
            packed,
            float(p2_p["lam"]),
            float(p2_p["kap"]),
            float(p2_p["s_bet"]),
            float(p2_p["r_obs"]),
            prior_nis_df=float(p2_p.get("prior_nis_df", 2.0)),
        )
        kf_by_mode[m_nm] = {
            (str(st_arr[i]), str(day_arr[i]), int(h_arr[i])): (
                float(kf_res["b_hat"][i]),
                float(kf_res["v_hat"][i]),
                float(kf_res["nis"][i]),
            )
            for i in range(len(rows))
        }
    del st_arr, day_arr, h_arr, eh_arr, to_arr, cn_arr, packed

    ortho_cfg = stage_a_art.get("stage_a_ortho_v36_4") if isinstance(stage_a_art.get("stage_a_ortho_v36_4"), Mapping) else {}
    f4_mode = "rem" if str(ortho_cfg.get("fast4_nwp_mode") or "") == "rem_med" else "fut"
    kt_eval_db = b29.ensure_kt_ring_eval_db()
    elev_map = seb_p1._load_station_elevations()
    is_w6 = bool((stage_a_art.get("stage_a_ortho_w6_weather") or {}).get("enabled"))

    n_rows = len(rows)
    n_w = max(1, min(3, int(workers)))
    n_chunks = max(1, n_w * 4)
    step = max(1, (n_rows + n_chunks - 1) // n_chunks)
    spans = [(i, min(n_rows, i + step)) for i in range(0, n_rows, step)]

    _EXTRACT_CTX.clear()
    _EXTRACT_CTX.update(
        {
            "rows": rows,
            "art": stage_a_art,
            "elev_map": elev_map,
            "tz_map": dict(tz_map),
            "kf_by_mode": kf_by_mode,
            "kt_eval_db": kt_eval_db,
            "f4_mode": f4_mode,
            "is_w6": is_w6,
        }
    )
    gc.collect()
    try:
        if n_w <= 1 or n_rows < 1200:
            parts = [_extract_bgrid_worker(sp) for sp in spans]
        else:
            if hasattr(gc, "freeze"):
                gc.freeze()
            try:
                with cf.ProcessPoolExecutor(max_workers=n_w, mp_context=mp.get_context("fork")) as ex:
                    parts = list(ex.map(_extract_bgrid_worker, spans))
            finally:
                if hasattr(gc, "unfreeze"):
                    gc.unfreeze()
    finally:
        _EXTRACT_CTX.clear()

    arrays = {k: np.concatenate([p[k] for p in parts], axis=0) for k in arr_keys}
    st_l: list[str] = []
    day_l: list[str] = []
    c5_l: list[str] = []
    parity_samples: list[dict[str, Any]] = []
    off = 0
    for p in parts:
        for s in p["parity_samples"]:
            if len(parity_samples) < 32:
                parity_samples.append(
                    {
                        "idx": off + int(s["loc_idx"]),
                        "K": int(s["K"]),
                        "p1_live": s["p1_live"],
                        "pseb_live": s["pseb_live"],
                    }
                )
        st_l.extend(p["st_list"])
        day_l.extend(p["day_list"])
        c5_l.extend(p["c5_list"])
        off += len(p["st_list"])
    return arrays, st_l, day_l, c5_l, parity_samples


def sync_rolling_stage_b_bgrid(
    stage_a_art: Mapping[str, Any],
    *,
    bgrid_npz: Path = BGRID_CACHE_NPZ,
    bgrid_meta: Path = BGRID_CACHE_META,
    zl_panel_pkl: Path = ZERO_LEAK_PANEL_PKL,
    workers: int = 3,
    force_rebuild: bool = False,
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """Incrementally build/append the rolling Stage-B fine-grid `.npz` bundle (`O(Delta_days)`)."""
    t0 = time.time()
    sa_sha = str(stage_a_art["content_sha256"])
    p0_fp = icd.compute_p0_corpus_fingerprint()
    shape_mode = str(stage_a_art.get("shape_aggregation_mode") or icd.SHAPE_AGGREGATION_DELTA_STITCH_V3)
    feat_prof = str(stage_a_art.get("feature_profile") or seb_p1.V36_FEATURE_PROFILE)

    # 1. Sync post-2026-12-15 closed formal-truth days on hot SSD (`O(Delta_days)`)
    inc_res = icd.sync_incremental_closed_day_rows(
        shape_aggregation_mode=shape_mode,
        feature_profile=feat_prof,
        force_rebuild=force_rebuild,
    )
    inc_rows = list(inc_res["rows"])
    inc_days = set(inc_res["closed_days"])

    arr_keys = (
        "x0",
        "dx",
        "w_bin",
        "Fu_4",
        "wh_4",
        "shi",
        "p0_L",
        "mu0_L",
        "sig0_L",
        "k_cnt",
        "lm",
        "b0",
        "n_live",
        "tv",
        "g_pk",
        "wi",
        "has_full_sat",
        "H",
    )

    cached_arrays: dict[str, np.ndarray] | None = None
    cached_meta: dict[str, Any] | None = None
    cached_days: set[str] = set()
    if not force_rebuild and bgrid_npz.is_file() and bgrid_meta.is_file():
        try:
            mc = json.loads(bgrid_meta.read_text(encoding="utf-8"))
            p0_arch_ok = mc.get("p0_corpus_fingerprint") == p0_fp or (
                mc.get("p0_v17_variant") in (None, "", str(PAS.VARIANT_V17_8))
            )
            if (
                mc.get("schema") == "stage_b_rolling_bgrid_v1"
                and mc.get("bound_stage_a_sha256") == sa_sha
                and p0_arch_ok
            ):
                with np.load(bgrid_npz, allow_pickle=False) as zf:
                    cached_arrays = {k: zf[k] for k in arr_keys}
                cached_meta = mc
                cached_days = set(mc.get("day_list") or ())
        except Exception:
            cached_arrays = None
            cached_meta = None

    # Determine which days need extraction
    need_zl_base = cached_arrays is None or not any(d <= "2026-12-15" for d in cached_days)
    missing_inc_days = sorted(d for d in inc_days if d not in cached_days)

    if not need_zl_base and not missing_inc_days and cached_arrays is not None and cached_meta is not None:
        if cached_meta.get("p0_corpus_fingerprint") != p0_fp:
            cached_meta = dict(cached_meta)
            cached_meta["p0_corpus_fingerprint"] = p0_fp
            cached_meta["p0_v17_variant"] = str(PAS.VARIANT_V17_8)
            tmp_m0 = bgrid_meta.with_suffix(".json.tmp")
            tmp_m0.write_text(json.dumps(cached_meta, ensure_ascii=False), encoding="utf-8")
            tmp_m0.replace(bgrid_meta)
        return cached_arrays, cached_meta

    _, _, tz_map = icd.discover_closed_formal_truths(after_day="2026-12-01")
    if not tz_map:
        tz_map = {st: str(m.get("settlement_timezone") or "UTC") for st, m in seb_p1._load_station_meta().items()}

    rows_to_extract: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, int]] = set()
    if need_zl_base and zl_panel_pkl.is_file():
        zp = pickle.loads(zl_panel_pkl.read_bytes())
        for r in list(zp.get("rows_55") or ()) + list(zp.get("rows_29") or ()):
            st = str(r["st"]).upper()
            d = str(r["day"])
            hh = int(r["H"])
            if d < "2026-10-03" or st not in rpso.ST_TO_CLUSTER or (st, d, hh) in seen_keys:
                continue
            seen_keys.add((st, d, hh))
            rows_to_extract.append(r)
        del zp
        gc.collect()

    target_inc_set = inc_days if need_zl_base else set(missing_inc_days)
    for r in inc_rows:
        st = str(r["st"]).upper()
        d = str(r["day"])
        hh = int(r["H"])
        if d in target_inc_set and st in rpso.ST_TO_CLUSTER and (st, d, hh) not in seen_keys:
            seen_keys.add((st, d, hh))
            rows_to_extract.append(r)

    new_arrays, new_st, new_day, new_c5, new_parity = _extract_rows_to_bgrid(
        rows_to_extract,
        stage_a_art,
        tz_map=tz_map,
        workers=workers,
    )

    if not need_zl_base and cached_arrays is not None and cached_meta is not None:
        merged_arrays = {k: np.concatenate([cached_arrays[k], new_arrays[k]], axis=0) for k in arr_keys}
        st_all = list(cached_meta["st_list"]) + new_st
        day_all = list(cached_meta["day_list"]) + new_day
        c5_all = list(cached_meta["c5_list"]) + new_c5
        parity_all = list(cached_meta.get("parity_samples") or ())
    else:
        merged_arrays = new_arrays
        st_all = new_st
        day_all = new_day
        c5_all = new_c5
        parity_all = new_parity

    # Enforce rolling retention (`RETENTION_BGRID_DAYS`) sorted chronologically
    if day_all:
        max_d_obj = date.fromisoformat(max(day_all))
        min_keep_d = (max_d_obj - timedelta(days=RETENTION_BGRID_DAYS)).isoformat()
        keep_idx = np.array(
            [i for i, d in enumerate(day_all) if d >= min_keep_d],
            dtype=np.int64,
        )
        # Sort by (day, station, H) for clean chronological slicing
        order = sorted(
            range(len(keep_idx)),
            key=lambda j: (day_all[int(keep_idx[j])], st_all[int(keep_idx[j])], int(merged_arrays["H"][int(keep_idx[j])])),
        )
        final_idx = keep_idx[np.array(order, dtype=np.int64)]
        # Re-map parity sample indices if rebuilding from scratch
        idx_remap = {int(old_i): new_i for new_i, old_i in enumerate(final_idx.tolist())}
        remapped_parity = []
        for ps in parity_all:
            oi = int(ps["idx"])
            if oi in idx_remap:
                np_s = dict(ps)
                np_s["idx"] = idx_remap[oi]
                remapped_parity.append(np_s)
        merged_arrays = {k: merged_arrays[k][final_idx] for k in arr_keys}
        st_all = [st_all[int(i)] for i in final_idx]
        day_all = [day_all[int(i)] for i in final_idx]
        c5_all = [c5_all[int(i)] for i in final_idx]
        parity_all = remapped_parity[:32]

    d3_cfg = stage_a_art["modes"]["FULL_SAT"].get("d3_temp_params") or {}
    enable_d3 = bool(stage_a_art.get("enable_d3", d3_cfg.get("enable_d3", True)))
    d3_params = list(d3_cfg.get("params") or ()) if enable_d3 else None
    c_nar = float(d3_cfg.get("c_nar", 0.85))

    # Verify bit-exact parity against live `seb_p1.infer` on captured parity samples!
    max_dp1, max_dps = 0.0, 0.0
    if parity_all and len(st_all) > 0:
        s_idx = np.array([int(s["idx"]) for s in parity_all], dtype=np.int64)
        preps_s = [
            sb_rt.prep_expert_d3_matrix(merged_arrays, s_idx, merged_arrays["Fu_4"][s_idx, h, :], d3_params, c_nar=c_nar)
            for h in range(MAX_EXPERTS)
        ]
        s3_fs0 = [float(x) for x in stage_a_art["modes"]["FULL_SAT"]["pooling_s3_global"]]
        s3_mo0 = [float(x) for x in stage_a_art["modes"]["METAR_ONLY_NO_SAT"]["pooling_s3_global"]]
        sbv2_0 = seb_p1.extract_stage_b_v2_params(stage_a_art) or {}
        out_s = sb_rt.forward_stage_b_multi_expert(
            preps_s,
            merged_arrays["wh_4"][s_idx],
            s3_fs0,
            s3_mo0,
            merged_arrays["has_full_sat"][s_idx],
            sbv2_0,
        )
        for j, ps in enumerate(parity_all):
            K = int(ps["K"])
            max_dp1 = max(max_dp1, float(np.max(np.abs(out_s["p1"][j, :K] - np.array(ps["p1_live"])))))
            max_dps = max(max_dps, float(np.max(np.abs(out_s["ps_cal"][j, :K] - np.array(ps["pseb_live"])))))
        if max_dp1 > 1e-5 or max_dps > 1e-5:
            raise RuntimeError(f"STAGE_B_LIVE_PARITY_DRIFT:max_dp1={max_dp1:.2e},max_dps={max_dps:.2e}")

    bgrid_npz.parent.mkdir(parents=True, exist_ok=True)
    tmp_npz = bgrid_npz.parent / (bgrid_npz.stem + ".tmp.npz")
    np.savez_compressed(tmp_npz, **merged_arrays)
    tmp_npz.replace(bgrid_npz)

    uniq_days = sorted(set(day_all))
    meta_out = {
        "schema": "stage_b_rolling_bgrid_v1",
        "built_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bound_stage_a_sha256": sa_sha,
        "bound_stage_a_version": str(stage_a_art.get("artifact_version") or stage_a_art.get("posterior_version") or ""),
        "p0_corpus_fingerprint": p0_fp,
        "p0_v17_variant": str(PAS.VARIANT_V17_8),
        "n_total": len(st_all),
        "n_days": len(uniq_days),
        "min_day": uniq_days[0] if uniq_days else "",
        "max_day": uniq_days[-1] if uniq_days else "",
        "enable_d3": enable_d3,
        "d3_params": d3_params,
        "d3_c_nar": c_nar,
        "max_live_parity_dp1": max_dp1,
        "max_live_parity_dpseb": max_dps,
        "parity_samples": parity_all,
        "st_list": st_all,
        "day_list": day_all,
        "c5_list": c5_all,
        "elapsed_s": round(time.time() - t0, 2),
    }
    tmp_meta = bgrid_meta.with_suffix(".json.tmp")
    tmp_meta.write_text(json.dumps(meta_out, ensure_ascii=False), encoding="utf-8")
    tmp_meta.replace(bgrid_meta)
    return merged_arrays, meta_out


_WF_FIT_CTX: dict[str, Any] = {}


def _fit_single_wf_day_worker(job: tuple[str, str, np.ndarray]) -> tuple[str, list[float]]:
    d, d_lo, anchor_d = job
    c = _WF_FIT_CTX
    days = c["days"]
    tr_mask = (days >= d_lo) & (days < d)
    fit_d = sb_rt.fit_stage_b_full_fusion_16p(
        sb_rt.slice_prepared_experts(c["preps_all"], tr_mask),
        c["wh4"][tr_mask],
        c["has_fs"][tr_mask],
        c["wi"][tr_mask],
        days[tr_mask],
        anchor_d,
        template_sbv2=c["template_sbv2"],
        prior_strength=float(c["prior_strength"]),
        warm_start=anchor_d,
    )
    return d, [float(x) for x in fit_d["theta_16"]]


def run_strict_rolling_stage_b_walkforward_and_fit(
    stage_a_art: Mapping[str, Any],
    bg: Mapping[str, np.ndarray],
    meta: Mapping[str, Any],
    *,
    window_days: int = WINDOW_DAYS_DEFAULT,
    min_train_days: int = MIN_TRAIN_DAYS_DEFAULT,
    prior_strength: float = PRIOR_STRENGTH_DEFAULT,
    wf_ledger_cache: Path | None = WF_LEDGER_CACHE_PKL,
    force_refit_wf: bool = False,
    workers: int = 3,
) -> dict[str, Any]:
    """Run strict `< day` rolling causal walk-forward across closed days + final rolling-60d fit."""
    t0 = time.time()
    n_tot = int(meta["n_total"])
    idx_all = np.arange(n_tot, dtype=np.int64)
    days = np.asarray(meta["day_list"], dtype=object)
    c5 = np.asarray(meta["c5_list"], dtype=object)
    sts = np.asarray(meta["st_list"], dtype=object)
    wi = np.asarray(bg["wi"], dtype=np.int64)
    wh4 = np.asarray(bg["wh_4"], dtype=np.float64)
    has_fs = np.asarray(bg["has_full_sat"], dtype=bool)

    d3_params = meta.get("d3_params")
    c_nar = float(meta.get("d3_c_nar", 0.85))
    preps_all = [
        sb_rt.prep_expert_d3_matrix(bg, idx_all, bg["Fu_4"][:, h, :], d3_params, c_nar=c_nar)
        for h in range(MAX_EXPERTS)
    ]

    template_sbv2 = seb_p1.extract_stage_b_v2_params(stage_a_art) or {}
    theta_sealed_live = sb_rt.extract_baseline_theta16_from_stage_a(stage_a_art)
    theta_pre_causal = extract_strictly_causal_pre_cutoff_theta16(stage_a_art)
    pool_cutoff = str(stage_a_art.get("pool_train_cutoff") or "2026-12-16")

    uniq_days = sorted(set(str(d) for d in days.tolist()))
    # Evaluate strict `< day` walk-forward on all days with >= min_train_days prior days (starting >= 2026-10-23)
    eval_days: list[str] = []
    for d in uniq_days:
        if d < "2026-10-23":
            continue
        d_lo = (date.fromisoformat(d) - timedelta(days=int(window_days))).isoformat()
        n_tr_d = sum(1 for ud in uniq_days if d_lo <= ud < d)
        if n_tr_d >= int(min_train_days):
            eval_days.append(d)

    p0_arch_key = str(meta.get("p0_v17_variant") or PAS.VARIANT_V17_8)
    ledger_key = (
        f"{meta['bound_stage_a_sha256']}|{p0_arch_key}|"
        f"w{int(window_days)}|m{int(min_train_days)}|reg{float(prior_strength):.6f}"
    )
    legacy_ledger_key = (
        f"{meta['bound_stage_a_sha256']}|{meta['p0_corpus_fingerprint']}|"
        f"w{int(window_days)}|m{int(min_train_days)}|reg{float(prior_strength):.6f}"
    )
    cached_day_thetas: dict[str, list[float]] = {}
    if not force_refit_wf and wf_ledger_cache is not None and wf_ledger_cache.is_file():
        try:
            ld = pickle.loads(wf_ledger_cache.read_bytes())
            if ld.get("ledger_key") in (ledger_key, legacy_ledger_key) and isinstance(ld.get("day_thetas"), dict):
                cached_day_thetas = {str(k): [float(x) for x in v] for k, v in ld["day_thetas"].items()}
        except Exception:
            cached_day_thetas = {}

    day_thetas: dict[str, np.ndarray] = {}
    max_train_minus_eval = -999
    missing_jobs: list[tuple[str, str, np.ndarray]] = []

    for d in eval_days:
        d_obj = date.fromisoformat(d)
        d_lo = (d_obj - timedelta(days=int(window_days))).isoformat()
        tr_days_d = [ud for ud in uniq_days if d_lo <= ud < d]
        max_tr_d = max(tr_days_d)
        gap_days = (date.fromisoformat(max_tr_d) - d_obj).days
        max_train_minus_eval = max(max_train_minus_eval, gap_days)
        if gap_days > -1:
            raise RuntimeError(f"STAGE_B_FUTURE_LEAK:max_train={max_tr_d}>=eval={d}")

        # Strictly causal anchor for day `d`: never uses `theta_sealed_live` before `pool_train_cutoff`!
        anchor_d = theta_sealed_live if d >= pool_cutoff else theta_pre_causal
        if d in cached_day_thetas and len(cached_day_thetas[d]) == len(sb_rt.THETA_16_NAMES):
            day_thetas[d] = sb_rt.clamp_theta16(cached_day_thetas[d])
        else:
            missing_jobs.append((d, d_lo, anchor_d))

    n_newly_fitted_days = len(missing_jobs)
    if missing_jobs:
        n_w = max(1, min(3, int(workers), len(missing_jobs)))
        _WF_FIT_CTX.clear()
        _WF_FIT_CTX.update(
            {
                "days": days,
                "preps_all": preps_all,
                "wh4": wh4,
                "has_fs": has_fs,
                "wi": wi,
                "template_sbv2": template_sbv2,
                "prior_strength": float(prior_strength),
            }
        )
        gc.collect()
        try:
            if n_w <= 1:
                for jb in missing_jobs:
                    d_out, th_list = _fit_single_wf_day_worker(jb)
                    day_thetas[d_out] = sb_rt.clamp_theta16(th_list)
            else:
                if hasattr(gc, "freeze"):
                    gc.freeze()
                try:
                    with cf.ProcessPoolExecutor(max_workers=n_w, mp_context=mp.get_context("fork")) as ex:
                        for d_out, th_list in ex.map(_fit_single_wf_day_worker, missing_jobs):
                            day_thetas[d_out] = sb_rt.clamp_theta16(th_list)
                finally:
                    if hasattr(gc, "unfreeze"):
                        gc.unfreeze()
        finally:
            _WF_FIT_CTX.clear()

    if wf_ledger_cache is not None:
        wf_ledger_cache.parent.mkdir(parents=True, exist_ok=True)
        tmp_l = wf_ledger_cache.with_suffix(".pkl.tmp")
        tmp_l.write_bytes(
            pickle.dumps(
                {
                    "ledger_key": ledger_key,
                    "day_thetas": {d: [float(x) for x in v] for d, v in day_thetas.items()},
                },
                protocol=pickle.HIGHEST_PROTOCOL,
            )
        )
        tmp_l.replace(wf_ledger_cache)

    # Assemble out-of-sample `< day` walk-forward predictions on `eval_days`
    eval_set = set(eval_days)
    ev_mask = np.array([str(d) in eval_set for d in days.tolist()], dtype=bool)
    ev_indices = np.flatnonzero(ev_mask)
    n_ev = len(ev_indices)

    p1_wf = np.zeros((n_ev, K_MAX), dtype=np.float64)
    p1_causal_base = np.zeros((n_ev, K_MAX), dtype=np.float64)
    p1_sealed_live = np.zeros((n_ev, K_MAX), dtype=np.float64)

    s3_fs_pre, s3_mo_pre, sbv2_pre = sb_rt.unpack_theta16(theta_pre_causal, template_sbv2=template_sbv2)
    s3_fs_live, s3_mo_live, sbv2_live = sb_rt.unpack_theta16(theta_sealed_live, template_sbv2=template_sbv2)

    ev_days_sub = days[ev_mask]
    for d in eval_days:
        loc_m = ev_days_sub == d
        glob_m = days == d
        preps_d = sb_rt.slice_prepared_experts(preps_all, glob_m)
        s3_fs_d, s3_mo_d, sbv2_d = sb_rt.unpack_theta16(day_thetas[d], template_sbv2=template_sbv2)
        out_wf_d = sb_rt.forward_stage_b_multi_expert(preps_d, wh4[glob_m], s3_fs_d, s3_mo_d, has_fs[glob_m], sbv2_d)
        p1_wf[loc_m] = out_wf_d["p1"]

        out_live_d = sb_rt.forward_stage_b_multi_expert(
            preps_d, wh4[glob_m], s3_fs_live, s3_mo_live, has_fs[glob_m], sbv2_live
        )
        p1_sealed_live[loc_m] = out_live_d["p1"]

        if d >= pool_cutoff:
            p1_causal_base[loc_m] = out_live_d["p1"]
        else:
            out_pre_d = sb_rt.forward_stage_b_multi_expert(
                preps_d, wh4[glob_m], s3_fs_pre, s3_mo_pre, has_fs[glob_m], sbv2_pre
            )
            p1_causal_base[loc_m] = out_pre_d["p1"]

    def _summarize_window(sub_mask: np.ndarray, base_probs: np.ndarray) -> dict[str, Any]:
        if not np.any(sub_mask):
            return {"available": False, "n_frames": 0, "n_days": 0}
        p_fit = p1_wf[sub_mask]
        p_bas = base_probs[sub_mask]
        wi_s = wi[ev_mask][sub_mask]
        d_s = ev_days_sub[sub_mask]
        c5_s = c5[ev_mask][sub_mask]
        st_s = sts[ev_mask][sub_mask]

        sc_fit = sb_rt.score_stage_b_predictions(p_fit, wi_s)
        sc_bas = sb_rt.score_stage_b_predictions(p_bas, wi_s)
        dll = sc_fit["ll_vec"] - sc_bas["ll_vec"]
        ci_lo, ci_hi, p_win = sb_rt.day_bootstrap_ci_bps(d_s, dll)
        c5_bps = {
            cl: round(10000.0 * float(np.mean(dll[c5_s == cl])), 2)
            for cl in sb_rt.CLUSTERS_5
            if np.any(c5_s == cl)
        }
        max_c5 = round(max(c5_bps.values()), 2) if c5_bps else 0.0
        uniq_d_s = sorted(set(str(x) for x in d_s.tolist()))
        day_wins = sum(1 for ud in uniq_d_s if float(np.mean(dll[d_s == ud])) < 0.0)
        uniq_st_s = sorted(set(str(x) for x in st_s.tolist()))
        st_wins = sum(1 for us in uniq_st_s if float(np.mean(dll[st_s == us])) < 0.0)
        return {
            "available": True,
            "eval_start_day": uniq_d_s[0],
            "eval_end_day": uniq_d_s[-1],
            "n_eval_days": len(uniq_d_s),
            "n_eval_frames": int(len(wi_s)),
            "baseline_p1_ll": sc_bas["p1_ll"],
            "fitted_p1_ll": sc_fit["p1_ll"],
            "delta_p1_ll_bps": round(10000.0 * float(np.mean(dll)), 2),
            "day_bootstrap_ci95_bps": [ci_lo, ci_hi],
            "day_win_prob_pct": p_win,
            "days_better": f"{day_wins}/{len(uniq_d_s)}",
            "stations_better": f"{st_wins}/{len(uniq_st_s)}",
            "baseline_ece_bps": sc_bas["ece_bps"],
            "fitted_ece_bps": sc_fit["ece_bps"],
            "delta_ece_bps": round(sc_fit["ece_bps"] - sc_bas["ece_bps"], 2),
            "baseline_overconf_pp": sc_bas["overconf_pp"],
            "fitted_overconf_pp": sc_fit["overconf_pp"],
            "baseline_brier": sc_bas["brier"],
            "fitted_brier": sc_fit["brier"],
            "cluster5_delta_p1_ll_bps": c5_bps,
            "max_cluster5_delta_p1_ll_bps": max_c5,
            "cluster5_gate_pass": bool(max_c5 <= sb_rt.MAX_CLUSTER5_REGRESSION_BPS),
        }

    # Window 1: Full causal walk-forward window (`>= 2026-10-23` .. latest closed day) vs strictly causal baseline
    full_causal_wf = _summarize_window(np.ones(n_ev, dtype=bool), p1_causal_base)
    # Window 2: Strictly post-cutoff live blind window (`>= pool_train_cutoff`, e.g. `2026-12-16..2026-12-27`)
    # vs actual live sealed Stage-B (`theta_sealed_live` is 100% frozen OOS here!)
    post_cut_mask = ev_days_sub >= pool_cutoff
    post_cutoff_blind_wf = _summarize_window(post_cut_mask, p1_sealed_live)
    # Window 3: Recent rolling-60d causal walk-forward gate (used as the continuous daily production gate)
    latest_day = uniq_days[-1]
    gate_lo = (date.fromisoformat(latest_day) - timedelta(days=int(window_days) - 1)).isoformat()
    recent_60d_mask = ev_days_sub >= gate_lo
    recent_60d_wf = _summarize_window(recent_60d_mask, p1_causal_base)

    # Production gate decision: requires recent-60d causal WF LogLoss <= 0, ECE drift <= +15 bps, and 5-cluster <= +10 bps
    gate_ok = bool(
        recent_60d_wf.get("available")
        and float(recent_60d_wf["delta_p1_ll_bps"]) <= 0.0
        and float(recent_60d_wf["delta_ece_bps"]) <= sb_rt.MAX_ECE_DRIFT_BPS
        and bool(recent_60d_wf["cluster5_gate_pass"])
    )
    verdict = "PASS" if gate_ok else "HOLD_BASELINE"

    # Final production Stage-B fit on the latest rolling `window_days` closed days (`<= latest_day`)
    live_train_lo = (date.fromisoformat(latest_day) - timedelta(days=int(window_days) - 1)).isoformat()
    live_tr_mask = (days >= live_train_lo) & (days <= latest_day)
    live_anchor = theta_sealed_live if latest_day >= pool_cutoff else theta_pre_causal
    final_fit = sb_rt.fit_stage_b_full_fusion_16p(
        sb_rt.slice_prepared_experts(preps_all, live_tr_mask),
        wh4[live_tr_mask],
        has_fs[live_tr_mask],
        wi[live_tr_mask],
        days[live_tr_mask],
        live_anchor,
        template_sbv2=template_sbv2,
        prior_strength=float(prior_strength),
        warm_start=live_anchor,
    )
    live_tr_days = sorted(set(str(x) for x in days[live_tr_mask].tolist()))

    wf_gate_doc = {
        "verdict": verdict,
        "max_train_end_minus_eval_day": int(max_train_minus_eval),
        "n_newly_fitted_wf_days": int(n_newly_fitted_days),
        **{k: v for k, v in recent_60d_wf.items() if k != "available"},
        "full_causal_walk_forward": full_causal_wf,
        "post_cutoff_blind_vs_sealed_live": post_cutoff_blind_wf,
    }

    fit_payload = sb_rt.seal_stage_b_fit_doc(
        {
            "schema": sb_rt.STAGE_B_FIT_SCHEMA,
            "fitted_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "bound_stage_a_sha256": str(meta["bound_stage_a_sha256"]),
            "bound_stage_a_version": str(meta["bound_stage_a_version"]),
            "p0_v17_variant": str(meta["p0_v17_variant"]),
            "p0_corpus_fingerprint": str(meta["p0_corpus_fingerprint"]),
            "window_days": int(window_days),
            "min_train_days": int(min_train_days),
            "prior_strength": float(prior_strength),
            "train_start_day": live_tr_days[0],
            "train_end_day": live_tr_days[-1],
            "n_days": len(live_tr_days),
            "n_frames": int(final_fit["n_train_rows"]),
            "parameter_names": list(sb_rt.THETA_16_NAMES),
            "theta_16": [round(float(x), 6) for x in final_fit["theta_16"]],
            "theta_named": {
                nm: round(float(val), 6)
                for nm, val in zip(sb_rt.THETA_16_NAMES, final_fit["theta_16"])
            },
            "baseline_theta_16": [round(float(x), 6) for x in live_anchor],
            "modes": {
                "FULL_SAT": {
                    "pooling_s3_global": [round(float(x), 6) for x in final_fit["s3_fs"]],
                    "stage_b_s_nar": 0.0,
                    "stage_b_s_ent": 0.0,
                },
                "METAR_ONLY_NO_SAT": {
                    "pooling_s3_global": [round(float(x), 6) for x in final_fit["s3_mo"]],
                    "stage_b_s_nar": 0.0,
                    "stage_b_s_ent": 0.0,
                },
            },
            "stage_b_v2_params": {
                k: (round(float(v), 6) if isinstance(v, float) else v)
                for k, v in final_fit["stage_b_v2_params"].items()
            },
            "optimizer": {
                "nit": final_fit["nit"],
                "nfev": final_fit["nfev"],
                "converged": final_fit["converged"],
                "train_obj": final_fit["train_obj"],
                "effective_prior_reg": final_fit["effective_prior_reg"],
            },
            "walk_forward_gate": wf_gate_doc,
            "elapsed_s": round(time.time() - t0, 2),
        }
    )
    sb_rt.validate_stage_b_fit_artifact(fit_payload, require_pass_verdict=False)
    return fit_payload


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Fit decoupled 16-DOF Stage-B on rolling closed days with <day OOS gate")
    ap.add_argument("--days", type=int, default=WINDOW_DAYS_DEFAULT, help="Rolling training window days (default 60)")
    ap.add_argument("--min-train-days", type=int, default=MIN_TRAIN_DAYS_DEFAULT)
    ap.add_argument("--prior-strength", type=float, default=PRIOR_STRENGTH_DEFAULT)
    ap.add_argument("--workers", type=int, default=3, help="Max fork workers for new-day bgrid extraction (<=3)")
    ap.add_argument("--stage-a-artifact", default="", help="Optional explicit Stage-A JSON path")
    ap.add_argument("--out", default=str(sb_rt.DEFAULT_STAGE_B_FIT_PATH), help="Output stage_b_fit_v1.json path")
    ap.add_argument("--pointer", default=str(sb_rt.DEFAULT_STAGE_B_POINTER_PATH), help="Active pointer JSON path")
    ap.add_argument("--stage-only", action="store_true", help="Write artifact & report without touching live pointer")
    ap.add_argument("--auto-pointer", action="store_true", help="Refresh live pointer iff already enabled & verdict==PASS")
    ap.add_argument("--activate-pointer", action="store_true", help="Enable live pointer (requires verdict==PASS)")
    ap.add_argument("--force-rebuild-bgrid", action="store_true")
    ap.add_argument("--force-refit-wf", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(list(argv) if argv is not None else None)

    t0 = time.time()
    sa_art, sa_path = load_base_stage_a_artifact(Path(args.stage_a_artifact) if args.stage_a_artifact else None)
    print(
        f"[STAGE-B FIT 1/3] Loaded sealed Stage-A: {sa_path.name} (sha={sa_art['content_sha256'][:12]}, RSS={_rss_mb()} MB)",
        flush=True,
    )

    bg, meta = sync_rolling_stage_b_bgrid(
        sa_art,
        workers=max(1, min(3, int(args.workers))),
        force_rebuild=bool(args.force_rebuild_bgrid),
    )
    print(
        f"[STAGE-B FIT 2/3] Synced rolling fine-grid cache: N={meta['n_total']:,} frames across "
        f"{meta['n_days']}d ({meta['min_day']}..{meta['max_day']}), parity_dP1={meta['max_live_parity_dp1']:.2e} "
        f"(RSS={_rss_mb()} MB)",
        flush=True,
    )

    fit_doc = run_strict_rolling_stage_b_walkforward_and_fit(
        sa_art,
        bg,
        meta,
        window_days=int(args.days),
        min_train_days=int(args.min_train_days),
        prior_strength=float(args.prior_strength),
        force_refit_wf=bool(args.force_refit_wf),
        workers=max(1, min(3, int(args.workers))),
    )
    wf = fit_doc["walk_forward_gate"]
    print(
        f"[STAGE-B FIT 3/3] Verdict={wf['verdict']} | Recent-{args.days}d <day WF ({wf['eval_start_day']}..{wf['eval_end_day']}, "
        f"n={wf['n_eval_frames']:,}): dP1_LL={wf['delta_p1_ll_bps']:+.2f} bps CI95={wf['day_bootstrap_ci95_bps']} "
        f"(P_win={wf['day_win_prob_pct']:.1f}%, days={wf['days_better']}) | ECE: {wf['baseline_ece_bps']:.1f} -> "
        f"{wf['fitted_ece_bps']:.1f} bps ({wf['delta_ece_bps']:+.1f}) | maxC5={wf['max_cluster5_delta_p1_ll_bps']:+.2f} bps | "
        f"total={time.time()-t0:.1f}s (RSS={_rss_mb()} MB)",
        flush=True,
    )

    if args.dry_run:
        return 0

    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    # Idempotency guard: if existing stage_b_fit_v1.json already has identical Stage-A SHA, P0 corpus
    # fingerprint, train window, frame count, and theta_16, preserve its fitted_at_utc & content_sha256
    # so 30m periodic sweeps never trigger spurious 25m L2 panel rebuilds.
    if out_p.is_file():
        try:
            prev_doc = json.loads(out_p.read_text(encoding="utf-8"))
            same_keys = ("bound_stage_a_sha256", "p0_corpus_fingerprint", "train_start_day", "train_end_day", "n_frames", "theta_16")
            if (
                all(prev_doc.get(k) == fit_doc.get(k) for k in same_keys)
                and (prev_doc.get("walk_forward_gate") or {}).get("verdict") == wf["verdict"]
                and sb_rt.canonical_stage_b_sha256(prev_doc) == prev_doc.get("content_sha256")
            ):
                fit_doc = prev_doc
        except Exception:
            pass
    tmp_out = out_p.with_suffix(".json.tmp")
    body_txt = json.dumps(fit_doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    tmp_out.write_text(body_txt, encoding="utf-8")
    tmp_out.replace(out_p)

    # Save dated snapshot in hot archive
    ARCHIVE_FIT_DIR.mkdir(parents=True, exist_ok=True)
    snap_p = ARCHIVE_FIT_DIR / f"stage_b_fit_v1_{fit_doc['train_end_day']}.json"
    tmp_s = snap_p.with_suffix(".json.tmp")
    tmp_s.write_text(body_txt, encoding="utf-8")
    tmp_s.replace(snap_p)

    ptr_p = Path(args.pointer)
    ptr_action = "staged_only"
    if not args.stage_only:
        if args.activate_pointer:
            if wf["verdict"] != "PASS":
                raise RuntimeError(f"stage_b_pointer_activation_refused_verdict:{wf['verdict']}")
            sb_rt.write_stage_b_active_pointer(
                fit_artifact_path=out_p,
                pointer_path=ptr_p,
                enabled=True,
                note="explicit_activate_pointer",
            )
            ptr_action = "pointer_activated"
        elif args.auto_pointer and ptr_p.is_file():
            try:
                cur_ptr = json.loads(ptr_p.read_text(encoding="utf-8"))
            except Exception:
                cur_ptr = {}
            if cur_ptr.get("enabled") is True and wf["verdict"] == "PASS":
                sb_rt.write_stage_b_active_pointer(
                    fit_artifact_path=out_p,
                    pointer_path=ptr_p,
                    enabled=True,
                    note="daily_auto_fit_pass",
                )
                ptr_action = "pointer_auto_refreshed"
            elif cur_ptr.get("enabled") is True:
                ptr_action = f"pointer_kept_previous_on_{wf['verdict']}"

    print(
        json.dumps(
            {
                "ok": True,
                "verdict": wf["verdict"],
                "artifact_path": str(out_p),
                "content_sha256": fit_doc["content_sha256"],
                "bound_stage_a_sha256": fit_doc["bound_stage_a_sha256"],
                "train_window": f"{fit_doc['train_start_day']}..{fit_doc['train_end_day']}",
                "pointer_action": ptr_action,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
