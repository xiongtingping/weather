#!/usr/bin/env python3
"""Read-Only Auto-Refresh Builder for `live_regime_l2_clob_backtest_summary.json`.

Computes exact current live-config (`strategy_lanes_v1.json`) multi-point L2 metrics
on the SHA256-synced active evaluation panel (`live_regime_l2_clob_60d_current.pkl`):
  - `SEB_ONLY` (via `replay_live_regime_clob`) and `JOINT_4LANE` (via `optimize_joint_portfolio_l2`)
  - Windows: `OOS45`, `AUT34`, `WIN11`, `ALL60` (`Active-45` & `All-49`)
  - Sub-lanes (`OBS_A`, `OBS_B`, `SEB_1B`, `SEB_2B`) & 5 terrain clusters (`C1..C5`)
  - Midday fake nocturnal warm advection (`12–14h`) & `OOS45` `P1_LL` / `P_seb_LL` when present on panel

Tracks BOTH `artifact_sha256` (model) AND `strategy_lanes_sha256` (live config), so `--auto`
skips in ~2ms when up-to-date and automatically refreshes after any model OR strategy change.
Never modifies live trading code, configs, or SSOT.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
import pickle
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

for _ek in ("OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_ek, "1")

ROOT = Path("/Users/xiong/weather_ssd")
HOT = Path("/Users/xiong/weather_hot")
CACHE_DIR = HOT / "cache"
SUMMARY_PATH = CACHE_DIR / "live_regime_l2_clob_backtest_summary.json"
EXCL_PATH = ROOT / "config" / "trading" / "live_station_exclusions_v1.json"
LANES_PATH = ROOT / "config" / "trading" / "strategy_lanes_v1.json"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from bayes_basket_target import strategy_lanes as sl_mod  # noqa: E402
import build_post_cutoff_l2_blind_panel as bpc  # noqa: E402
import optimize_joint_portfolio_l2 as ojp  # noqa: E402
import replay_live_regime_clob as rlc  # noqa: E402


def compute_strategy_lanes_sha256(lanes_path: Path | None = None) -> str:
    """Canonical SHA256 over the active `obs_vs_fc_shift` + `seb_edge_stop` lane dicts."""
    eff_path = sl_mod.config_path() if lanes_path is None else Path(lanes_path)
    doc = json.loads(eff_path.read_text(encoding="utf-8"))
    lanes = doc.get("lanes") or {}
    payload = {
        "obs_vs_fc_shift": lanes.get("obs_vs_fc_shift") or {},
        "seb_edge_stop": lanes.get("seb_edge_stop") or {},
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _cluster_pnl(trades: list[dict[str, Any]]) -> dict[str, float]:
    out = {}
    for ck in ("C1", "C2", "C3", "C4", "C5"):
        out[ck] = round(sum(float(t["pnl_net"]) for t in trades if str(t.get("cluster") or "").startswith(ck)), 2)
    return out


def _seb_metrics(trades: list[dict[str, Any]], days_list: list[str]) -> dict[str, Any]:
    s = ojp.summarize(trades, days_list)
    stopped = sum(1 for t in trades if t.get("exit_type") == "SELL_STOP")
    out = dict(s)
    out["stopped"] = int(stopped)
    return out


def _run_seb_only(panel: dict[str, Any], days_list: list[str], barred: set[str], jcache: dict[Any, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Run `SEB_ONLY` by delegating directly to `optimize_joint_portfolio_l2` with `OBS_A/B` disabled."""
    res = ojp.simulate_joint_portfolio(
        panel,
        days_list,
        params={"pure_physical": True, "min_ask_a": 9.9, "max_pair_cost_b": -1.0},
        joint_cache=jcache,
    )
    all49 = [t for t in res["all"] if t["lane"] in ("SEB_1B", "SEB_2B")]
    act45 = [t for t in all49 if t["station"] not in barred]
    return act45, all49


def _compute_panel_ll_and_nwa(panel: dict[str, Any], oos45_set: set[str], barred: set[str]) -> dict[str, float | None]:
    import math
    nwa_n = nwa_tot = 0
    ll_p0 = ll_p1 = ll_ps = ll_n = ll_p0_n = 0.0
    eps = 1e-6
    sd_meta = panel["sd_meta"]
    for (st, day, H), fr in panel["frames"].items():
        if st in barred or day not in oos45_set:
            continue
        if 12 <= int(H) <= 14:
            nwa_tot += 1
            if str(fr.get("peak_regime") or "").upper() == "NOCTURNAL_WARM_ADV" or float(fr.get("post_pk_adv") or 0.0) > 0.15:
                nwa_n += 1
        meta = sd_meta.get((st, day))
        if not meta:
            continue
        wk = int(meta["winner"])
        p1 = fr.get("p1_vec") or fr.get("p1_probs")
        ps = fr.get("pseb_vec") or fr.get("pseb_probs")
        if p1 is not None and ps is not None and 0 <= wk < len(p1) and 0 <= wk < len(ps):
            ll_p1 -= math.log(max(eps, float(p1[wk])))
            ll_ps -= math.log(max(eps, float(ps[wk])))
            ll_n += 1.0
            p0_raw = fr.get("p0_probs") or meta.get("p0_probs")
            ordered = fr.get("ordered") or meta.get("ordered")
            p0_w: float | None = None
            if isinstance(p0_raw, dict) and ordered and 0 <= wk < len(ordered):
                val = p0_raw.get(ordered[wk])
                if val is not None:
                    p0_w = float(val)
            elif isinstance(p0_raw, (list, tuple)) and 0 <= wk < len(p0_raw):
                p0_w = float(p0_raw[wk])
            if p0_w is not None:
                ll_p0 -= math.log(max(eps, p0_w))
                ll_p0_n += 1.0
    return {
        "nwa_12_14_pct": round(100.0 * nwa_n / nwa_tot, 2) if nwa_tot > 0 else None,
        "oos45_p0_ll": round(ll_p0 / ll_p0_n, 5) if ll_p0_n > 0 else None,
        "oos45_p1_ll": round(ll_p1 / ll_n, 5) if ll_n > 0 else None,
        "oos45_pseb_ll": round(ll_ps / ll_n, 5) if ll_n > 0 else None,
    }


def _short_ver_label(ver: str) -> str:
    """Compact human-readable short tag for chart axes (e.g. `p0_seb_bayes_v36_8_f4_sbv3_sb4_probmix` -> `v36.8+`)."""
    s = str(ver or "").strip()
    if s.startswith("p0_seb_bayes_"):
        s = s[len("p0_seb_bayes_"):]
    parts = s.split("_")
    if len(parts) >= 2 and parts[0].startswith("v") and parts[1] and parts[1][0].isdigit():
        base = f"{parts[0]}.{parts[1]}"
        if "sbv3" in parts or "sb4" in parts:
            return base + "b"
        return base
    return parts[0] if parts else (s or "—")


def _collect_calibration_history(
    *,
    existing: dict[str, Any] | None,
    cur_doc: dict[str, Any],
    oos45_set: set[str],
    barred: set[str],
    cache_dir: Path = CACHE_DIR,
    max_points: int = 16,
) -> list[dict[str, Any]]:
    """Build & persist authentic multi-version OOS45 LogLoss history from versioned 60d panels.

    Reuses already-cached entries in `existing["calibration_history"]` so subsequent runs
    do zero extra `.pkl` reads, and only scans uncached `live_regime_l2_clob_60d_v*.pkl` files.
    """
    by_ver: dict[str, dict[str, Any]] = {}
    order_vers: list[str] = []

    def _upsert(rec: dict[str, Any]) -> None:
        v = str(rec.get("posterior_version") or "").strip()
        if not v or rec.get("oos45_p1_ll") is None:
            return
        if v not in by_ver:
            order_vers.append(v)
        prev_rec = by_ver.get(v) or {}
        p0_val = rec.get("oos45_p0_ll") if rec.get("oos45_p0_ll") is not None else prev_rec.get("oos45_p0_ll")
        ps_val = rec.get("oos45_pseb_ll") if rec.get("oos45_pseb_ll") is not None else prev_rec.get("oos45_pseb_ll")
        nwa_val = rec.get("nwa_12_14_pct") if rec.get("nwa_12_14_pct") is not None else prev_rec.get("nwa_12_14_pct")
        by_ver[v] = {
            "posterior_version": v,
            "label": str(rec.get("label") or _short_ver_label(v)),
            "artifact_sha256_short": str(rec.get("artifact_sha256_short") or prev_rec.get("artifact_sha256_short") or ""),
            "oos45_p0_ll": round(float(p0_val), 5) if p0_val is not None else None,
            "oos45_p1_ll": round(float(rec["oos45_p1_ll"]), 5),
            "oos45_pseb_ll": round(float(ps_val), 5) if ps_val is not None else None,
            "nwa_12_14_pct": round(float(nwa_val), 2) if nwa_val is not None else None,
        }

    if isinstance(existing, dict) and isinstance(existing.get("calibration_history"), list):
        for item in existing["calibration_history"]:
            if isinstance(item, dict):
                _upsert(item)

    # Backfill any versioned 60d panels sitting on SSD cache not yet recorded (or missing oos45_p0_ll)
    if cache_dir.is_dir():
        cands = sorted(
            (p for p in cache_dir.glob("live_regime_l2_clob_60d_v*.pkl") if p.is_file()),
            key=lambda p: (p.stat().st_mtime, p.name),
        )
        for pkl_p in cands:
            stem_ver = "p0_seb_bayes_" + pkl_p.stem[len("live_regime_l2_clob_60d_"):]
            if stem_ver in by_ver and by_ver[stem_ver].get("oos45_p0_ll") is not None:
                continue
            try:
                with pkl_p.open("rb") as fh:
                    pnl = pickle.load(fh)
                if not isinstance(pnl, dict) or not isinstance(pnl.get("frames"), dict):
                    continue
                p_ver = str(pnl.get("posterior_version") or stem_ver).strip()
                if p_ver in by_ver and by_ver[p_ver].get("oos45_p0_ll") is not None:
                    del pnl
                    gc.collect()
                    continue
                p_sha = str(pnl.get("artifact_sha256") or "")[:12]
                d = _compute_panel_ll_and_nwa(pnl, oos45_set, barred)
                if d.get("oos45_p1_ll") is not None:
                    _upsert({
                        "posterior_version": p_ver,
                        "label": _short_ver_label(p_ver),
                        "artifact_sha256_short": p_sha,
                        "oos45_p0_ll": d["oos45_p0_ll"],
                        "oos45_p1_ll": d["oos45_p1_ll"],
                        "oos45_pseb_ll": d["oos45_pseb_ll"],
                        "nwa_12_14_pct": d["nwa_12_14_pct"],
                    })
                del pnl
                gc.collect()
            except Exception:  # noqa: BLE001
                continue

    # Ensure previous & current live points are always up-to-date and current sits at tail
    prev_doc = (existing or {}).get("previous") if isinstance(existing, dict) else None
    if isinstance(prev_doc, dict) and prev_doc.get("oos45_p1_ll") is not None:
        _upsert(prev_doc)
    if cur_doc.get("oos45_p1_ll") is not None:
        cur_v = str(cur_doc.get("posterior_version") or "").strip()
        if cur_v in order_vers:
            order_vers.remove(cur_v)
            order_vers.append(cur_v)
        _upsert(cur_doc)

    hist = [by_ver[v] for v in order_vers if v in by_ver]
    return hist[-max_points:] if max_points > 0 else hist


def _build_rule_label() -> str:
    doc = sl_mod.load_strategy_lanes()
    obs = (doc.get("lanes") or {}).get("obs_vs_fc_shift") or {}
    seb = (doc.get("lanes") or {}).get("seb_edge_stop") or {}
    b_mode = str(seb.get("brake_mode") or "p1_entropy_brake").strip().lower()
    if b_mode == "p1_entropy_brake":
        c_h = seb.get("brake_entropy_c", 0.055)
        parts = [f"众数桶车道 P1_ENT(cH={c_h})"]
    elif b_mode == "lcb_var_brake":
        lam = seb.get("brake_lcb_lambda", 0.75)
        c0 = seb.get("brake_var_c0", 0.06)
        c1 = seb.get("brake_center_c1", 0.02)
        parts = [f"Brake_LCB_VAR06 (λ={lam}/c0={c0}/c1={c1})"]
    else:
        dis_k = seb.get("disagree_penalty_k", 0.25)
        parts = [f"P_exec=max(0, P1-{dis_k}*|P1-P_seb|)"]
    if seb.get("min_entry_tau") is not None:
        h2p = seb.get("max_entry_hours_to_peak")
        if h2p is not None and float(h2p) > 0:
            parts.append(f"众数桶车道 τ≥{float(seb['min_entry_tau']):.2f}/h2p≤{h2p}h")
        else:
            parts.append(f"众数桶车道 τ≥{float(seb['min_entry_tau']):.2f}(无时钟)")
    if seb.get("require_bayes_product_dominance_1b"):
        parts.append("1B乘积占优门")
    if seb.get("mode_inversion_1b_veto_to_2b"):
        if seb.get("mode_inversion_1b_bayes_kelly_bypass"):
            parts.append("1B零魔数倒挂门(π_Bayes≥1-fK不跌直通)")
        else:
            parts.append("1B零魔数倒挂门")
    if seb.get("enable_zero_magic_2b_v_bracket"):
        parts.append("2B零魔数V型括号(B5a·注水等赔)")
    sp_pol = str(seb.get("stop_policy") or "").strip().lower()
    if seb.get("enable_stop_loss", True) and sp_pol == "p1_bid_net":
        parts.append("p1_bid_net止损")
    if seb.get("max_ask") is not None:
        parts.append(f"卖一≤{float(seb['max_ask']):.2f}")
    tp_a = obs.get("min_tau_pos_a")
    tn_a = obs.get("min_tau_neg_a")
    tm_a = obs.get("max_tau_a")
    units_a = [str(u).strip().upper() for u in (obs.get("allowed_units_a") or ("C",)) if str(u).strip()]
    scope_a = "全49站(C+F)" if ("C" in units_a and "F" in units_a) else (f"{'/'.join(units_a)}站" if units_a else "全49站")
    if tp_a is not None and tn_a is not None and tm_a is not None:
        if float(tp_a) != float(tn_a):
            parts.append(f"早盘A({scope_a})非对称τ(热{float(tp_a):.2f}/冷{float(tn_a):.2f}..{float(tm_a):.2f})")
        else:
            parts.append(f"早盘A({scope_a}) τ[{float(tp_a):.2f}..{float(tm_a):.2f})")
    if obs.get("enable_p0_variance_precision_ratio_a"):
        parts.append("早盘偏移A零参桶宽封顶方差比(I-1b)" if obs.get("p0_variance_cap_at_bucket_width_a") else "早盘偏移A零参方差精度比(I-1a)")
    if float(obs.get("cold_upper_cushion_sigma_k_a") or 0.0) > 0.0:
        parts.append(f"早盘A冷上界≥{float(obs['cold_upper_cushion_sigma_k_a']):g}σ")
    if obs.get("forbid_open_tail_bucket_a"):
        parts.append("早盘A禁开口桶")
    if obs.get("taker_require_min_order_shares_a") is False:
        st_a = obs.get("stake_usdc_a") if obs.get("stake_usdc_a") is not None else obs.get("stake_usdc", 1.5)
        parts.append(f"早盘A吃单免5股({st_a:g}U平注)")
    else:
        st_a = obs.get("stake_usdc_a") if obs.get("stake_usdc_a") is not None else obs.get("stake_usdc", 1.5)
        parts.append(f"早盘A原生5股可回收({st_a:g}U)")
    if obs.get("enable_sub_lane_b") is False:
        parts.append("双桶兜底关")
    elif obs.get("use_pure_p1_b") and str(obs.get("dedup_mode") or "") == "decouple_a_yield_b":
        parts.append("早盘偏移A→众数桶车道→双桶兜底车道(纯P1让行)")
    return " · ".join(parts)


def refresh_summary(
    *,
    auto: bool = False,
    keep_previous: bool = False,
    summary_path: Path = SUMMARY_PATH,
) -> dict[str, Any]:
    t0 = time.time()
    lanes_sha = compute_strategy_lanes_sha256()
    panel_path = rlc.resolve_default_l2_panel_path(auto_rebuild=True)
    manifest_path = CACHE_DIR / "live_regime_l2_clob_current.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    active_ver = str(manifest.get("posterior_version") or "")
    active_sha = str(manifest.get("artifact_sha256") or "")

    existing = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else None
    pc_sync = {"ok": False}
    try:
        pc_sync = bpc.sync_post_cutoff_l2_panel(force=False)
    except Exception as exc:  # noqa: BLE001
        pc_sync = {"ok": False, "error": str(exc)}
    pc_n_sd = int((((pc_sync.get("manifest") or {}).get("binding_stats") or {}).get("n_sd_meta")) or 0)
    if auto and isinstance(existing, dict):
        cur_old = existing.get("current") or {}
        old_pc = cur_old.get("post_cutoff_oos") or {}
        if (
            str(cur_old.get("posterior_version") or "") == active_ver
            and str(cur_old.get("artifact_sha256") or "") == active_sha
            and str(existing.get("strategy_lanes_sha256") or "") == lanes_sha
            and isinstance(existing.get("window_oos_classification"), dict)
            and (not pc_sync.get("ok") or int(old_pc.get("n_station_days") or 0) == pc_n_sd)
        ):
            return {"ok": True, "skipped": True, "reason": "already_in_sync", "posterior_version": active_ver, "strategy_lanes_sha256": lanes_sha[:12]}

    with open(panel_path, "rb") as fh:
        panel = pickle.load(fh)
    barred = {r["station"] for r in json.loads(EXCL_PATH.read_text(encoding="utf-8"))["excluded_stations"]}
    aut49 = sorted(panel["windows"]["AUTUMN_49D"])
    aut34 = sorted(panel["windows"]["AUTUMN_34D"])
    win11 = sorted(panel["windows"]["WINTER_11D"])
    oos45 = sorted(set(aut34) | set(win11))
    all60 = sorted(set(aut49) | set(win11))
    aut34_set, win11_set, oos45_set = set(aut34), set(win11), set(oos45)

    jcache = ojp.precompute_multipoint_states(panel)

    # 1) JOINT_4LANE (exact live strategy_lanes_v1.json)
    j_oos = ojp.simulate_joint_portfolio(panel, oos45, params={"pure_physical": True}, joint_cache=jcache)
    j_60 = ojp.simulate_joint_portfolio(panel, all60, params={"pure_physical": True}, joint_cache=jcache)
    j_oos_49 = j_oos["all"]
    j_oos_45 = [t for t in j_oos_49 if t["station"] not in barred]
    j_60_49 = j_60["all"]
    j_60_45 = [t for t in j_60_49 if t["station"] not in barred]
    j_aut34_45 = [t for t in j_oos_45 if t["day"] in aut34_set]
    j_win11_45 = [t for t in j_oos_45 if t["day"] in win11_set]

    # 2) SEB_ONLY (exact live strategy_lanes_v1.json, OBS_A/B disabled)
    s_oos_45, s_oos_49 = _run_seb_only(panel, oos45, barred, jcache)
    s_60_45, _ = _run_seb_only(panel, all60, barred, jcache)
    s_aut34_45 = [t for t in s_oos_45 if t["day"] in aut34_set]
    s_win11_45 = [t for t in s_oos_45 if t["day"] in win11_set]

    # Carry forward exact LL / NWA metrics if panel itself doesn't embed p1_vec/pseb_vec per frame.
    diag = _compute_panel_ll_and_nwa(panel, oos45_set, barred)
    prev_cur = (existing or {}).get("current") if isinstance(existing, dict) else None
    if isinstance(prev_cur, dict) and str(prev_cur.get("artifact_sha256") or "") == active_sha:
        for k in ("nwa_12_14_pct", "oos45_p0_ll", "oos45_p1_ll", "oos45_pseb_ll"):
            if diag.get(k) is None and prev_cur.get(k) is not None:
                diag[k] = prev_cur[k]

    # Hard zero-leakage audit across every admitted entry checkpoint (ev_lag == 0)
    mp_books = panel.get("mp_books") or {}
    leak_counts = {
        "future_dead_bucket": 0,
        "future_rmax_c": 0,
        "future_metar_clock": 0,
        "future_p0_decision_ts": 0,
        "future_p1_decision_ts": 0,
    }
    n_entry_ckpts = 0
    for k_ck, st_ck in jcache.items():
        if int(st_ck.get("ev_lag", 0)) != 0:
            continue
        n_entry_ckpts += 1
        bk_ck = mp_books.get(k_ck) or {}
        reason = rlc.frame_leaks_future_vs_book(st_ck["fr"], bk_ck, H=int(k_ck[2]))
        if reason is not None:
            leak_counts[reason] = leak_counts.get(reason, 0) + 1
    assert sum(leak_counts.values()) == 0, f"L2_FUTURE_LEAKAGE_DETECTED: {leak_counts}"
    phys_cut, pool_cut = rlc.resolve_panel_train_cutoffs(panel)
    win_oos_cls = {
        "physics_train_cutoff": phys_cut,
        "pool_train_cutoff": pool_cut,
        "ALL60": rlc.classify_window_oos_status(all60, physics_train_cutoff=phys_cut, pool_train_cutoff=pool_cut),
        "OOS45": rlc.classify_window_oos_status(oos45, physics_train_cutoff=phys_cut, pool_train_cutoff=pool_cut),
        "AUT34": rlc.classify_window_oos_status(aut34, physics_train_cutoff=phys_cut, pool_train_cutoff=pool_cut),
        "WIN11": rlc.classify_window_oos_status(win11, physics_train_cutoff=phys_cut, pool_train_cutoff=pool_cut),
    }

    # Evaluate strictly post-cutoff (> pool_train_cutoff) real multi-level L2 blind panel!
    post_cutoff_doc: dict[str, Any] | None = None
    if bpc.OUT_PANEL_PKL.is_file():
        with bpc.OUT_PANEL_PKL.open("rb") as fh_pc:
            pc_panel = pickle.load(fh_pc)
        pc_full_days = sorted(pc_panel["windows"].get("DEC_POST_CUTOFF_FULL_DAYS") or ())
        pc_all_days = sorted(pc_panel["windows"].get("DEC_POST_CUTOFF_ALL_SETTLED") or pc_full_days)
        pc_eval_days = pc_full_days if pc_full_days else pc_all_days
        pc_status = rlc.classify_window_oos_status(
            pc_eval_days,
            physics_train_cutoff=phys_cut,
            pool_train_cutoff=pool_cut,
        )
        assert pc_status == "STRICT_POST_CUTOFF_OOS", f"POST_CUTOFF_OOS_VIOLATION:{pc_status}"
        win_oos_cls["DEC_POST_CUTOFF_OOS"] = pc_status
        pc_jcache = ojp.precompute_multipoint_states(pc_panel)
        pc_leaks = 0
        pc_ckpts = 0
        pc_mp = pc_panel.get("mp_books") or {}
        for k_p, st_p in pc_jcache.items():
            if int(st_p.get("ev_lag", 0)) != 0:
                continue
            pc_ckpts += 1
            if rlc.frame_leaks_future_vs_book(st_p["fr"], pc_mp.get(k_p) or {}, H=int(k_p[2])) is not None:
                pc_leaks += 1
        assert pc_leaks == 0, f"POST_CUTOFF_L2_FUTURE_LEAK_DETECTED:{pc_leaks}"
        pc_j4_res = ojp.simulate_joint_portfolio(pc_panel, pc_eval_days, params={"pure_physical": True}, joint_cache=pc_jcache)
        pc_j4_49 = pc_j4_res["all"]
        pc_j4_act = [t for t in pc_j4_49 if t["station"] not in barred]
        pc_s_act, pc_s_49 = _run_seb_only(pc_panel, pc_eval_days, barred, pc_jcache)
        pc_diag = _compute_panel_ll_and_nwa(pc_panel, set(pc_eval_days), barred)
        post_cutoff_doc = {
            "oos_status": pc_status,
            "effective_blind_cutoff": pc_panel.get("effective_blind_cutoff"),
            "days": pc_eval_days,
            "n_days": len(pc_eval_days),
            "all_settled_days": pc_all_days,
            "n_station_days": len(pc_panel.get("sd_meta") or {}),
            "served_seb_versions_histogram": pc_panel.get("served_seb_versions_histogram") or {},
            "zero_leak_entry_checkpoints_checked": pc_ckpts,
            "p0_ll": pc_diag["oos45_p0_ll"],
            "p1_ll": pc_diag["oos45_p1_ll"],
            "pseb_ll": pc_diag["oos45_pseb_ll"],
            "seb_act": _seb_metrics(pc_s_act, pc_eval_days),
            "seb_all49": _seb_metrics(pc_s_49, pc_eval_days),
            "j4_act": ojp.summarize(pc_j4_act, pc_eval_days),
            "j4_all49": ojp.summarize(pc_j4_49, pc_eval_days),
            "j4_clusters_act": _cluster_pnl(pc_j4_act),
            "j4_lanes_act": {
                ln: ojp.summarize([t for t in pc_j4_act if t["lane"] == ln], pc_eval_days)
                for ln in ("OBS_A", "OBS_B", "SEB_1B", "SEB_2B")
            },
        }
        del pc_panel, pc_jcache
        gc.collect()

    cstats = panel.get("a2_a3_contract_stats") or {}
    is_zl_v2 = bool(panel.get("zero_leakage_panel_v2", False) or cstats.get("zero_leakage_panel_v2", False))
    leakage_audit = {
        "n_entry_checkpoints_checked": n_entry_ckpts,
        "future_dead_bucket": leak_counts["future_dead_bucket"],
        "future_rmax_c": leak_counts["future_rmax_c"],
        "future_metar_clock": leak_counts["future_metar_clock"],
        "future_p0_decision_ts": leak_counts["future_p0_decision_ts"],
        "future_p1_decision_ts": leak_counts["future_p1_decision_ts"],
        "zero_leakage_panel_v2": is_zl_v2,
        "p0_full_75d_unified": bool(panel.get("p0_full_75d_unified", False)),
        "p0_v17_7_homologous_60d": bool(
            cstats.get("p0_v17_7_homologous_60d", False)
            or (manifest.get("a2_a3_contract_stats") or {}).get("p0_v17_7_homologous_60d", False)
        ),
        "mp_p0_decision_before_book_ts_verified": bool(cstats.get("mp_p0_decision_before_book_ts_verified", False)),
        "v37_sidecar_activation_verified": bool(cstats.get("v37_sidecar_activation_verified", False)),
        "p0_timeline_days": int(panel.get("p0_timeline_days") or 0),
        "n_frames_early": len(panel.get("frames_early") or {}),
        "per_frame_causal_p0": bool(cstats.get("per_frame_causal_p0", False)),
        "gfs_strict_d1_upper_air": bool(cstats.get("gfs_strict_d1_upper_air", False)),
        "sat_delivery_lag_gated": bool(cstats.get("sat_delivery_lag_gated", False)),
        "rows_w11_removed": bool(cstats.get("rows_w11_removed", False)),
        "h59_sidecar_removed": bool(cstats.get("h59_sidecar_removed", False)),
        "causal_ex_idx_from_src_rm": bool(cstats.get("causal_ex_idx_from_src_rm", False)),
    }

    cur_doc = {
        "tag": f"{active_ver.upper()}_LIVE",
        "posterior_version": active_ver,
        "artifact_version": active_ver,
        "artifact_sha256": active_sha,
        "artifact_sha256_short": active_sha[:12],
        "strategy_lanes_sha256": lanes_sha,
        "strategy_lanes_sha256_short": lanes_sha[:12],
        "n_frames": len(panel.get("frames") or {}),
        "nwa_12_14_pct": diag["nwa_12_14_pct"],
        "oos45_p0_ll": diag["oos45_p0_ll"],
        "oos45_p1_ll": diag["oos45_p1_ll"],
        "oos45_pseb_ll": diag["oos45_pseb_ll"],
        "seb_act45_oos45": _seb_metrics(s_oos_45, oos45),
        "seb_all49_oos45": _seb_metrics(s_oos_49, oos45),
        "seb_act45_aut34": _seb_metrics(s_aut34_45, aut34),
        "seb_act45_win11": _seb_metrics(s_win11_45, win11),
        "seb_act45_all60": _seb_metrics(s_60_45, all60),
        "seb_clusters_act45": _cluster_pnl(s_oos_45),
        "j4_act45_oos45": ojp.summarize(j_oos_45, oos45),
        "j4_all49_oos45": ojp.summarize(j_oos_49, oos45),
        "j4_act45_aut34": ojp.summarize(j_aut34_45, aut34),
        "j4_act45_win11": ojp.summarize(j_win11_45, win11),
        "j4_act45_all60": ojp.summarize(j_60_45, all60),
        "j4_clusters_act45": _cluster_pnl(j_oos_45),
        "j4_lanes_act45_oos45": {
            ln: ojp.summarize([t for t in j_oos_45 if t["lane"] == ln], oos45)
            for ln in ("OBS_A", "OBS_B", "SEB_1B", "SEB_2B")
        },
        "window_oos_classification": win_oos_cls,
        "post_cutoff_oos": post_cutoff_doc,
    }

    if keep_previous and isinstance(existing, dict) and isinstance(existing.get("current"), dict):
        prev_doc = existing.get("previous") if isinstance(existing.get("previous"), dict) else existing.get("current")
    elif isinstance(existing, dict) and isinstance(existing.get("current"), dict):
        prev_doc = existing["current"] if existing["current"].get("artifact_sha256") != active_sha else existing.get("previous")
    else:
        prev_doc = None

    cal_history = _collect_calibration_history(
        existing=existing,
        cur_doc=cur_doc,
        oos45_set=oos45_set,
        barred=barred,
    )
    j4_roi = cur_doc["j4_act45_oos45"]["roi"]
    disc_lo = round(j4_roi * 0.5, 1)
    disc_hi = round(j4_roi * 0.7, 1)
    n_active = max(0, 49 - len(barred))
    summary = {
        "schema": "live_regime_l2_clob_backtest_summary_v1",
        "protocol": (
            f"ZERO_LEAK_V2 · match_hours · max_lag=0 · 官方 WS 多档 L2 · :03(sat锁)/:25/:45 · 逐帧因果P0 · 冻结D-1 GFS · 0.999 摩擦 · Active-{n_active}"
            if is_zl_v2
            else f"PROD_MATCH_LAG0 · match_hours · max_lag=0 · 官方 WS 多档 L2 · :03/:25/:45 · 0.999 摩擦 · Active-{n_active} · 零帧内未来报文"
        ),
        "n_active_stations": n_active,
        "rule_label": _build_rule_label(),
        "strategy_lanes_sha256": lanes_sha,
        "strategy_lanes_sha256_short": lanes_sha[:12],
        "evaluated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_report": str(panel_path),
        "post_cutoff_oos_panel": str(bpc.OUT_PANEL_PKL) if bpc.OUT_PANEL_PKL.is_file() else None,
        "window_oos_classification": win_oos_cls,
        "leakage_audit": leakage_audit,
        "disclosure": (
            f"【样本内池化重叠 vs 截点后真盲测物理隔离】60d/OOS45 历史回归面板已 100% 升级为同源 60d P0 v17.7 + G1-Forcing 侧车全激活 + 分钟级 P0<=book_obs_ts（0 帧未来违例），"
            f"但因现役 {active_ver} pool_train_cutoff={pool_cut} 覆盖 09-23..12-15，60d/OOS45 统一标为 [IN_SAMPLE_POOL_OVERLAP]；"
            f"真正零重叠盲测以 `post_cutoff_oos`（[STRICT_POST_CUTOFF_OOS] > {pool_cut}）为准，前向预期 ROI 按 5–7 折折现（+{disc_lo}%~+{disc_hi}%）。"
        ),
        "post_cutoff_oos": post_cutoff_doc,
        "current": cur_doc,
        "previous": prev_doc,
        "calibration_history": cal_history,
    }
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = summary_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, summary_path)
    return {
        "ok": True,
        "skipped": False,
        "elapsed_s": round(time.time() - t0, 1),
        "posterior_version": active_ver,
        "artifact_sha256_short": active_sha[:12],
        "strategy_lanes_sha256_short": lanes_sha[:12],
        "j4_act45_oos45": cur_doc["j4_act45_oos45"],
        "obs_b_act45_oos45": cur_doc["j4_lanes_act45_oos45"]["OBS_B"],
        "seb_act45_oos45": cur_doc["seb_act45_oos45"],
    }


def refresh_calibration_history_only(summary_path: Path = SUMMARY_PATH) -> dict[str, Any]:
    """Fast (~10s) backfill of `calibration_history` into an existing synced summary JSON."""
    t0 = time.time()
    existing = json.loads(summary_path.read_text(encoding="utf-8"))
    panel_path = rlc.resolve_default_l2_panel_path(auto_rebuild=False)
    with open(panel_path, "rb") as fh:
        panel = pickle.load(fh)
    barred = {r["station"] for r in json.loads(EXCL_PATH.read_text(encoding="utf-8"))["excluded_stations"]}
    oos45_set = set(panel["windows"]["AUTUMN_34D"]) | set(panel["windows"]["WINTER_11D"])
    del panel
    hist = _collect_calibration_history(
        existing=existing,
        cur_doc=existing.get("current") or {},
        oos45_set=oos45_set,
        barred=barred,
    )
    existing["calibration_history"] = hist
    hist_by_ver = {str(x.get("posterior_version") or ""): x for x in hist}
    for slot_k in ("current", "previous"):
        slot = existing.get(slot_k)
        if isinstance(slot, dict):
            sv = str(slot.get("posterior_version") or "").strip()
            matched = hist_by_ver.get(sv)
            if matched and matched.get("oos45_p0_ll") is not None:
                slot["oos45_p0_ll"] = matched["oos45_p0_ll"]
    tmp = summary_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, summary_path)
    return {"ok": True, "n_versions": len(hist), "elapsed_s": round(time.time() - t0, 1), "versions": [x["label"] for x in hist]}


def main() -> int:
    ap = argparse.ArgumentParser(description="Auto-refresh L2 evaluation panel backtest summary JSON")
    ap.add_argument("--auto", action="store_true", help="Skip recomputation if model SHA256 and strategy_lanes SHA256 match")
    ap.add_argument("--keep-previous", action="store_true", help="Keep existing `previous` baseline during same-model config updates")
    ap.add_argument("--refresh-history-only", action="store_true", help="Backfill multi-version calibration_history without re-simulating L2")
    args = ap.parse_args()
    if args.refresh_history_only:
        res = refresh_calibration_history_only()
    else:
        res = refresh_summary(auto=args.auto, keep_previous=args.keep_previous)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
