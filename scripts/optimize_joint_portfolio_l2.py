#!/usr/bin/env python3
"""Strictly Read-Only Joint Portfolio (OBS_A + OBS_B + SEB_1B + SEB_2B) Backtester & Optimizer
on the 60-Day Real Multi-Point L2 CLOB Live-Regime Benchmark (`live_regime_l2_clob_60d.pkl`).

Evaluates all 5 strategic dimensions under a 100% ZERO-HARDCODED-CLOCK Physical Timing Architecture:
  1. De-conflict Sub-lane A (`OBS_A`) from Hybrid lane (`SEB_1B/SEB_2B`): Sub-lane A never blocks
     Hybrid lane opening, and Hybrid lane never blocks Sub-lane A.
  2. Asymmetric physical readiness for Sub-lane A (`min_tau_pos_a`, `max_h2p_pos_a`, `min_tau_neg_a`,
     `max_h2p_neg_a`, continuous `tau_edge_k_a`) — zero hardcoded `10h`/`11h`/`min_seb_edge_10h_a`.
  3. Sub-lane B (`OBS_B`) pure physical afternoon/near-peak phase (`tau >= min_tau_b` OR
     `tau >= near_peak_tau_b & hours_to_peak <= near_peak_h2p_b`) + `select_entangled_pair_b`.
  4. Hybrid lane (`SEB`) 2D physical readiness (`min_tau_seb`, `max_h2p_seb`, frontal-lock exempt),
     non-double-stacked `max(h2p_pen, tau_pen)`, pure-`tau` `TAKER_2B`/`LOCK_CAP`/US-`F` gates,
     and continuous 1-DOF low-price falling-knife protection (`fk60_low_seb_k`).
  5. Joint cross-season (AUTUMN_34D strict OOS + WINTER_11D strict OOS = 45d OOS, plus ALL_60D),
     All-49 & Active-45 stations, Five-Cluster (`C1..C5`), order retention, and miskilled-winner audit.

100% READ-ONLY. Never edits production configs or SSOT.
"""
from __future__ import annotations

import copy
import json
import math
import os
import pickle
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

for _ek in ("OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_ek, "1")

import numpy as np

ROOT = Path("/Users/xiong/weather_ssd")
HOT = Path("/Users/xiong/weather_hot")
CACHE_PKL = HOT / "cache" / "live_regime_l2_clob_60d_current.pkl"
EXCL_PATH = ROOT / "config/trading/live_station_exclusions_v1.json"
OUT_JSON = HOT / "cache" / "joint_portfolio_l2_optimization_report.json"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import obs_vs_fc_shift_lane as obs_lane
from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target.lane_common import is_overnight_frontal_peak_locked, morning_solar_tau_refusal
from bayes_basket_target.strategy_lanes import (
    load_strategy_lanes,
    resolve_kelly_leg_sizing,
    shrink_prob_logit_market_prior,
)

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import replay_live_regime_clob as _rlc

RETIRED_STATIONS = _rlc.RETIRED_STATIONS

CLUSTERS_5 = {
    "C1_COAST": (
        "KLAX", "KSFO", "FACT", "LLBG", "LTFM", "RJTT", "RCSS", "RKSI", "NZWN", "OEJN", "KLGA",
        "CYYZ", "EGLC", "EHAM", "KHOU", "KORD", "KSEA", "RKPK", "RPLL", "SAEZ", "WMKK", "WSSS", "ZSPD", "ZSQD",
    ),
    "C2_BASIN": ("ZUCK", "ZUUU", "ZHHH", "LIMC"),
    "C3_HIGHLAND": ("MMMX", "KDEN", "LTAC", "SBGR", "LEMD", "ZBAA"),
    "C4_HIGHLAT": ("EDDM", "EFHK", "EPWA", "LFPB", "UUWW"),
    "C5_DRYLINE_MONSOON": ("KAUS", "KDAL", "KATL", "VILK", "OPKC", "MPMG", "ZGGG", "ZGSZ", "KMIA"),
}
ST_TO_CLUSTER5 = {st: cname for cname, sts in CLUSTERS_5.items() for st in sts}


def resolve_live_disagree_penalty_k() -> float:
    """Read active live `seb_edge_stop.disagree_penalty_k` from `strategy_lanes_v1.json`."""
    return _rlc.resolve_live_disagree_penalty_k()


def resolve_live_brake_config(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Read active live `seb_edge_stop` brake mode & parameters from `strategy_lanes_v1.json`."""
    return _rlc.resolve_live_brake_config(cfg)


def resolve_live_max_evidence_lag_hours(cfg: Mapping[str, Any] | None = None) -> int:
    """Read active live `max_evidence_lag_hours` matching `seb_edge_stop_lane._evidence_clock_refusal`."""
    return _rlc.resolve_live_max_evidence_lag_hours(cfg)


def precompute_multipoint_states(
    panel: Mapping[str, Any],
    disagree_k: float | None = None,
    *,
    max_evidence_lag_hours: int | None = None,
    slot_h_map: Mapping[tuple[str, str, int, int], int | None] | None = None,
    brake_mode: str | None = None,
    brake_entropy_c: float | None = None,
    brake_lcb_lambda: float | None = None,
    brake_var_c0: float | None = None,
    brake_center_c1: float | None = None,
) -> dict[tuple[str, str, int, int], dict[str, Any]]:
    """Precompute `joint`, `obs_vs_fc_shift_reading`, and causal vectors under canonical `match_hours`,
    `max_evidence_lag_hours`, and active `strategy_lanes_v1` brake config (shared SSOT with `replay_live_regime_clob`)."""
    t0 = time.time()
    live_brake = resolve_live_brake_config()
    eff_disagree_k = live_brake["disagree_penalty_k"] if disagree_k is None else float(disagree_k)
    if brake_mode is not None:
        eff_brake_mode = str(brake_mode).strip().lower()
    elif disagree_k is not None:
        eff_brake_mode = "legacy_disagree_k"
    else:
        eff_brake_mode = live_brake["brake_mode"]
    eff_ent_c = live_brake["brake_entropy_c"] if brake_entropy_c is None else float(brake_entropy_c)
    eff_lam = live_brake["brake_lcb_lambda"] if brake_lcb_lambda is None else float(brake_lcb_lambda)
    eff_c0 = live_brake["brake_var_c0"] if brake_var_c0 is None else float(brake_var_c0)
    eff_c1 = live_brake["brake_center_c1"] if brake_center_c1 is None else float(brake_center_c1)
    eff_max_lag = resolve_live_max_evidence_lag_hours() if max_evidence_lag_hours is None else max(0, int(max_evidence_lag_hours))
    try:
        stop_max_lag = max(eff_max_lag, int(load_strategy_lanes()["lanes"]["seb_edge_stop"].get("stop_max_evidence_lag_hours", 1)))
    except Exception:
        stop_max_lag = max(eff_max_lag, 1)
    eff_slot_map = _rlc.build_causal_slot_arrival_map(panel) if slot_h_map is None else slot_h_map
    frames = panel["frames"]
    frames_early = panel.get("frames_early")
    mp_books = panel["mp_books"]
    sd_meta = panel["sd_meta"]
    cache: dict[tuple[str, str, int, int], dict[str, Any]] = {}
    for (st, day, H, sub), bk in mp_books.items():
        if H < 7 or H > 22:
            continue
        ev_h, fr = _rlc.resolve_causal_checkpoint_frame(
            frames, bk, key=(st, day, H, sub), max_evidence_lag_hours=stop_max_lag,
            slot_h_map=eff_slot_map, frames_early=frames_early,
        )
        if ev_h is None or fr is None:
            continue
        ev_lag = int(H - ev_h)
        meta = sd_meta[(st, day)]
        ordered = meta["ordered"]
        K = len(ordered)
        ex_set = set(bk.get("causal_ex_idx") or ())
        if ev_h < H:
            ex_set |= set(fr["ex_idx"])
        if len(ex_set) >= K:
            continue
        p1_vec, pseb_vec, fr = _rlc.recompute_causal_probs_native(
            panel,
            meta=meta,
            fr=fr,
            ex_set=ex_set,
            hard_bound_c=bk.get("hard_bound_asof"),
        )
        hard_ex = [ordered[i] for i in sorted(ex_set)]
        b_rows = _materialize_book_rows(ordered, bk)
        p0_probs_eff = fr.get("p0_probs") or meta.get("p0_probs")
        joint = seb_lane.compute_seb_bsm_p1_joint_belief(
            ordered_buckets=ordered, geometry=meta["geom"],
            p1_probabilities=dict(zip(ordered, p1_vec)), p_seb=dict(zip(ordered, pseb_vec)),
            mu_fut_c=fr["mu_fut_c"], tau=fr["tau"], cooling_from_peak_c=fr["raw_cool_c"],
            rad_forcing_c=fr["rad_forcing_c"], wind_forcing_c=fr["wind_forcing_c"],
            upper_air_forcing_c=fr["upper_air_forcing_c"], shallow_inv_forcing_c=fr["shallow_inv_forcing_c"],
            snow_melt_pin=fr["snow_melt_pin"], rem_climb_c=fr["rem_climb_c"],
            p_peak_locked=fr["p_peak_locked"], peak_regime=fr["peak_regime"],
            post_pk_adv=fr["post_pk_adv"], hard_excluded_buckets=hard_ex,
            is_integer_metar=bool(meta["is_int"]), disagree_penalty_k=eff_disagree_k,
            sigma_fut_eff_c=fr["sigma_fut_eff_c"], p0_mu_c=fr["p0_mu_c"],
            brake_mode=eff_brake_mode, brake_entropy_c=eff_ent_c, brake_lcb_lambda=eff_lam,
            brake_var_c0=eff_c0, brake_center_c1=eff_c1,
            p0_probabilities=p0_probs_eff,
        )
        joint = _rlc.attach_joint_auxiliary_fields(joint, fr)
        reading = obs_lane.obs_vs_fc_shift_reading(
            p0_probabilities=p0_probs_eff, geometry=meta["geom"], p0_mu_c=fr["p0_mu_c"],
            delta_v10_c=fr["delta_total_c"], sky_forcing_c=fr["rad_forcing_c"],
            book_buckets=b_rows, hard_excluded_buckets=hard_ex,
            baseline_a="p0_mu_bucket", sigma_fut_c=fr["sigma_fut_c"], threshold_mode_a="sigma_fut_v1",
        )
        cache[(st, day, H, sub)] = {
            "fr": fr, "ev_h": ev_h, "ev_lag": ev_lag, "ex_set": ex_set, "hard_ex": hard_ex, "hard_ex_set": set(hard_ex),
            "p1_vec": p1_vec, "pseb_vec": pseb_vec, "joint": joint, "reading": reading, "b_rows": None,
        }
    print(f"[PRECOMP] Precomputed {len(cache)} multi-point checkpoint states (entry_lag={eff_max_lag}, stop_lag={stop_max_lag}) in {time.time()-t0:.1f}s", flush=True)
    return cache


def _renorm_causal_probs(vec: Sequence[float], ex_set: set[int]) -> list[float]:
    raw = [0.0 if i in ex_set else float(v) for i, v in enumerate(vec)]
    s = sum(raw)
    return [v / s for v in raw] if s > 1e-12 else list(vec)


def _materialize_book_rows(ordered: Sequence[str], bk: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Delegate directly to canonical `replay_live_regime_clob.materialize_book_rows` (includes `ask_drop_60m`)."""
    return _rlc.materialize_book_rows(ordered, bk)


def _consume_book_rows(
    base_rows: Sequence[Mapping[str, Any]],
    used_usd_by_idx: Mapping[int, float],
) -> list[dict[str, Any]]:
    if not used_usd_by_idx:
        return list(base_rows)
    out: list[dict[str, Any]] = []
    for k, row in enumerate(base_rows):
        u = float(used_usd_by_idx.get(k, 0.0))
        if u <= 1e-9 or not row.get("ask_levels"):
            out.append(dict(row))
            continue
        rem_u = u
        new_lvls = []
        for lv in row["ask_levels"]:
            px, sh = float(lv["price"]), float(lv["shares"])
            lv_usd = px * sh
            if rem_u >= lv_usd - 1e-9:
                rem_u -= lv_usd
                continue
            if rem_u > 0.0:
                sh = max(0.0, (lv_usd - rem_u) / px)
                rem_u = 0.0
            if sh > 1e-6:
                new_lvls.append({"price": px, "shares": round(sh, 4)})
        r2 = dict(row)
        r2["ask_levels"] = new_lvls
        r2["ask_available"] = bool(new_lvls)
        out.append(r2)
    return out


def select_entangled_pair_b(
    *,
    ordered: Sequence[str],
    book_rows: Sequence[Mapping[str, Any]],
    asks: Sequence[float | None],
    p1_vec: Sequence[float],
    pseb_vec: Sequence[float],
    ex_set: set[int],
    min_live_idx: int,
    mkt_mode_idx: int,
    cfg_obs: Mapping[str, Any],
    entangled_cfg: Mapping[str, Any],
) -> tuple[int, int, dict[str, Any]] | None:
    """Select the genuinely entangled adjacent live bucket pair `(k1, k2)` around `mkt_mode_idx`.

    Eliminates the 3 legacy failure modes:
      1. Blind `signal_s >= 0` direction choice ignoring which neighbor actually has market/model mass;
      2. Rigid `min(k1, k2) == min_live_idx` handcuff forcing pairing with a dying `0.04~0.11` lower bucket `b0`
         when temperature is already battling between `(b0+1, b0+2)`;
      3. `min_leg_ask = 0.03` allowing lopsided `0.74 + 0.08` solo-bucket + dead-parasite-leg trades.
    """
    K = len(ordered)
    pure_p1_b = bool(entangled_cfg.get("use_pure_p1_b", cfg_obs.get("use_pure_p1_b", False)))
    eff_pseb_vec = p1_vec if pure_p1_b else pseb_vec
    min_leg_ask = float(entangled_cfg.get("min_leg_ask_b", cfg_obs.get("afternoon_min_leg_ask", 0.15)))
    min_ratio = float(entangled_cfg.get("min_entangle_ratio_b", cfg_obs.get("min_entangle_ratio_b", 0.0) or 0.0))
    min_leg_prob = float(entangled_cfg.get("min_leg_prob_b", cfg_obs.get("min_leg_prob_b", 0.0) or 0.0))
    max_b0_bypass = float(entangled_cfg.get("max_bypassed_b0_mass", cfg_obs.get("max_bypassed_b0_mass_b", 1.0) if cfg_obs.get("max_bypassed_b0_mass_b") is not None else 1.0))
    max_upper_prob_raw = entangled_cfg.get("max_upper_tail_prob_b", cfg_obs.get("max_upper_tail_prob_b"))
    max_upper_prob = float(max_upper_prob_raw) if max_upper_prob_raw is not None else None
    forbid_cold_underdog = bool(entangled_cfg.get("forbid_cold_underdog_b", cfg_obs.get("forbid_cold_underdog_b", False)))
    relax_b0_lock = bool(entangled_cfg.get("relax_b0_lock_b", bool(cfg_obs.get("use_entangled_pair_b", False))))
    scan_all_adj = bool(entangled_cfg.get("scan_all_adjacent_b", bool(cfg_obs.get("use_entangled_pair_b", False))))
    min_eb = float(entangled_cfg.get("min_seb_pair_edge_b", cfg_obs.get("min_seb_pair_edge_b", 0.04) or 0.0))
    min_kelly_b = float(entangled_cfg.get("min_kelly_f_b", cfg_obs.get("min_kelly_f_b", 0.0) or 0.0))
    max_pair_cost = float(entangled_cfg.get("max_pair_cost_b", cfg_obs.get("afternoon_max_pair_cost", 0.86)))
    max_pair_sp_raw = entangled_cfg.get("max_pair_spread_sum_b", cfg_obs.get("max_pair_spread_sum_b"))
    max_pair_sp = float(max_pair_sp_raw) if max_pair_sp_raw is not None else None
    max_leg_sp_raw = entangled_cfg.get("max_leg_spread_b", cfg_obs.get("max_leg_spread_b"))
    max_leg_sp = float(max_leg_sp_raw) if max_leg_sp_raw is not None else None

    cand_pairs: list[tuple[int, int]] = []
    if scan_all_adj:
        for k in range(min_live_idx, K - 1):
            if k not in ex_set and (k + 1) not in ex_set:
                cand_pairs.append((k, k + 1))
    else:
        for k_lo, k_hi in ((mkt_mode_idx - 1, mkt_mode_idx), (mkt_mode_idx, mkt_mode_idx + 1)):
            if k_lo >= min_live_idx and k_hi < K and k_lo not in ex_set and k_hi not in ex_set:
                if (k_lo, k_hi) not in cand_pairs:
                    cand_pairs.append((k_lo, k_hi))

    best_choice: tuple[float, int, int, dict[str, Any]] | None = None
    for i1, i2 in cand_pairs:
        if not relax_b0_lock and i1 != min_live_idx:
            continue
        # If relaxing b0 lock, only allow i1 > min_live_idx when lower buckets `< i1` have minor mass (e.g. ask < 0.20 or P1 < 0.15)
        if relax_b0_lock and i1 > min_live_idx:
            lower_alive_mass = sum(float(p1_vec[j]) for j in range(min_live_idx, i1) if j not in ex_set)
            if lower_alive_mass > max_b0_bypass + 1e-9:
                continue

        a1, a2 = asks[i1], asks[i2]
        if a1 is None or a2 is None:
            continue
        q1_b, q2_b = obs_lane.yes_quote(book_rows[i1]), obs_lane.yes_quote(book_rows[i2])
        bb1_b, bb2_b = q1_b.get("bid"), q2_b.get("bid")
        if bb1_b is None or bb2_b is None:
            continue
        sp1_b = float(a1) - float(bb1_b)
        sp2_b = float(a2) - float(bb2_b)
        if max_pair_sp is not None and max_pair_sp > 0.0:
            if (sp1_b + sp2_b) > max_pair_sp + 1e-9:
                continue
        if max_leg_sp is not None and max_leg_sp > 0.0:
            if max(sp1_b, sp2_b) > max_leg_sp + 1e-9:
                continue
        lo_a, hi_a = min(float(a1), float(a2)), max(float(a1), float(a2))
        if lo_a < min_leg_ask - 1e-9:
            continue
        if hi_a > 0 and (lo_a / hi_a) < min_ratio - 1e-9:
            continue
        if min_leg_prob > 0.0:
            if min(float(p1_vec[i1]), float(eff_pseb_vec[i1])) < min_leg_prob - 1e-9:
                continue
            if min(float(p1_vec[i2]), float(eff_pseb_vec[i2])) < min_leg_prob - 1e-9:
                continue
        if max_upper_prob is not None and max_upper_prob < 1.0:
            up_p1 = sum(float(p1_vec[j]) for j in range(i2 + 1, K) if j not in ex_set)
            up_ps = sum(float(eff_pseb_vec[j]) for j in range(i2 + 1, K) if j not in ex_set)
            if max(up_p1, up_ps) > max_upper_prob + 1e-9:
                continue
        if forbid_cold_underdog:
            up_asks = [float(asks[j]) for j in range(i2 + 1, K) if j not in ex_set and asks[j] is not None]
            if (max(up_asks) if up_asks else 0.0) >= float(a1) - 1e-9:
                continue

        pt = obs_lane.dual_bucket_equal_payout_take(
            book_rows[i1], book_rows[i2],
            float(cfg_obs.get("stake_usdc_b", 4.0)),
            tick_size_1=book_rows[i1].get("price_tick_size") or 0.01,
            tick_size_2=book_rows[i2].get("price_tick_size") or 0.01,
            min_shares_1=5.0, min_shares_2=5.0,
            walk_ticks=int(cfg_obs.get("walk_ticks_b", 1)),
            max_pair_cost=max_pair_cost,
            min_leg_ask=min_leg_ask,
            min_leg_depth_usdc=float(cfg_obs.get("afternoon_min_leg_depth_usdc", 2.0)),
            max_leg_notional_usdc=max(float(cfg_obs.get("afternoon_max_leg_notional_usdc", 4.5)), round(float(cfg_obs.get("stake_usdc_b", 4.0)) * 1.25, 2)),
            max_pair_notional_usdc=max(float(cfg_obs.get("afternoon_max_pair_notional_usdc", 5.5)), round(float(cfg_obs.get("stake_usdc_b", 4.0)) * 1.50, 2)),
        )
        if pt.get("refusal"):
            continue
        l1, l2 = pt["legs"][0], pt["legs"][1]
        q1, q2 = float(l1["shares"]), float(l2["shares"])
        tot_c = float(pt["total_cost_usdc"])
        pair_csum = float(pt["pair_cost_sum"])
        p_seb_pair = float(eff_pseb_vec[i1] + eff_pseb_vec[i2])
        p1_pair = float(p1_vec[i1] + p1_vec[i2])
        ev_seb = q1 * float(eff_pseb_vec[i1]) + q2 * float(eff_pseb_vec[i2])
        ev_p1 = q1 * float(p1_vec[i1]) + q2 * float(p1_vec[i2])
        ev_min = min(ev_seb, ev_p1)
        p_min_pair = min(p1_pair, p_seb_pair)
        if min_kelly_b > 0.0:
            if (p_min_pair - pair_csum) < round(min_kelly_b * max(0.0, 1.0 - pair_csum), 6) - 1e-9:
                continue
        elif p_seb_pair < pair_csum + min_eb - 1e-12:
            continue
        if min_eb > 0.0 and (tot_c <= 0.0 or ev_min < tot_c * (1.0 + min_eb) - 1e-9):
            continue
        exp_roi = (ev_min / tot_c) - 1.0
        # Score by conservative expected ROI * entanglement quality
        score = exp_roi + 0.05 * p_min_pair
        if best_choice is None or score > best_choice[0]:
            best_choice = (score, i1, i2, pt)

    if best_choice is None:
        return None
    return best_choice[1], best_choice[2], best_choice[3]


def simulate_joint_portfolio(
    panel: Mapping[str, Any],
    days_subset: Sequence[str],
    *,
    params: Mapping[str, Any] | None = None,
    joint_cache: Mapping[tuple[str, str, int, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Simulate full 4-sub-lane joint portfolio (`OBS_A`, `OBS_B`, `SEB_1B`, `SEB_2B`)
    on the 60d Real Multi-Point L2 CLOB Live-Regime panel.
    """
    p = dict(params or {})
    if joint_cache is None:
        joint_cache = precompute_multipoint_states(panel)
    lanes_doc = load_strategy_lanes()["lanes"]
    cfg_obs = copy.deepcopy(lanes_doc["obs_vs_fc_shift"])
    cfg_seb = copy.deepcopy(lanes_doc["seb_edge_stop"])
    entry_max_lag_eff = max(0, int(cfg_seb.get("max_evidence_lag_hours", 0)))
    stop_max_lag_eff = max(entry_max_lag_eff, int(cfg_seb.get("stop_max_evidence_lag_hours", 1)))

    # --- 1. Cross-lane dedup decoupling & pure-physical mode ---
    pure_phys = bool(p.get("pure_physical", False))
    obs_dedup_mode = str(p.get("obs_dedup_mode", cfg_obs.get("dedup_mode", "decouple_a_yield_b"))).strip().lower()
    seb_dedup_mode = str(p.get("seb_dedup_mode", cfg_seb.get("dedup_mode", "none"))).strip().lower()
    decouple_a_seb = bool(p.get("decouple_a_seb", pure_phys or obs_dedup_mode in {"decouple_a_resonance_b", "decouple_a_yield_b"} or seb_dedup_mode == "none"))
    seb_ignore_obs_b = bool(p.get("seb_ignore_obs_b", seb_dedup_mode == "none"))
    obs_b_yield_active_seb = bool(p.get("obs_b_yield_active_seb", obs_dedup_mode == "decouple_a_yield_b"))
    seb_before_obs_b = bool(p.get("seb_before_obs_b", obs_b_yield_active_seb or seb_ignore_obs_b))
    use_pure_p1_b = bool(p.get("use_pure_p1_b", cfg_obs.get("use_pure_p1_b", False)))

    # --- 2. Sub-lane A physical timing & quality knobs (100% bound to strategy_lanes_v1.json) ---
    min_h_a = int(p.get("min_hour_a", min(cfg_obs["entry_local_hours_a"])))
    min_h_neg_a = int(p.get("min_hour_neg_a", min_h_a))
    max_h_a = int(p.get("max_hour_a", max(cfg_obs["entry_local_hours_a"])))
    hours_a = {int(h) for h in cfg_obs["entry_local_hours_a"] if min_h_a <= int(h) <= max_h_a}
    raw_units_a = p.get("allowed_units_a", cfg_obs.get("allowed_units_a"))
    allowed_units_a = {str(u).strip().upper() for u in (raw_units_a or ("C",)) if str(u).strip()}
    min_tau_pos_a = float(p.get("min_tau_pos_a", cfg_obs.get("min_tau_pos_a", 0.35)))
    min_tau_neg_a = float(p.get("min_tau_neg_a", cfg_obs.get("min_tau_neg_a", 0.35)))
    max_tau_a = float(p.get("max_tau_a", cfg_obs.get("max_tau_a", 0.50)))
    max_h2p_pos_a = float(p.get("max_h2p_pos_a", cfg_obs.get("max_h2p_pos_a") or 99.0))
    max_h2p_neg_a = float(p.get("max_h2p_neg_a", cfg_obs.get("max_h2p_neg_a") or 99.0))
    tau_edge_k_a = float(p.get("tau_edge_k_a", cfg_obs.get("tau_edge_k_a", 0.0) or 0.0))
    tau_mature_a = float(p.get("tau_mature_a", cfg_obs.get("tau_mature_a", 0.25) or 0.25))
    min_ask_a = float(p.get("min_ask_a", cfg_obs.get("min_ask_a", 0.01)))
    max_ask_a = float(p.get("max_ask_a", cfg_obs.get("max_ask_a", 0.76)))
    lam_mkt_a = max(0.0, float(p.get("logit_market_prior_lambda_a", cfg_obs.get("logit_market_prior_lambda_a", 0.0)) or 0.0))
    enable_p0_var_prec_a = bool(
        p.get("enable_p0_variance_precision_ratio_a", cfg_obs.get("enable_p0_variance_precision_ratio_a", False))
    )
    cap_var_bkt_w_a = bool(
        p.get("p0_variance_cap_at_bucket_width_a", cfg_obs.get("p0_variance_cap_at_bucket_width_a", False))
    )
    forbid_open_tail_a = bool(
        p.get("forbid_open_tail_bucket_a", cfg_obs.get("forbid_open_tail_bucket_a", False))
    )
    cold_cush_sig_k_a = max(
        0.0,
        float(p.get("cold_upper_cushion_sigma_k_a", cfg_obs.get("cold_upper_cushion_sigma_k_a", 0.0)) or 0.0),
    )
    raw_zones_a = p.get("live_zones_a", cfg_obs.get("live_zones_a"))
    live_zones_a = {int(z) for z in (raw_zones_a if raw_zones_a is not None else (-2, -1, 1, 2))}
    min_edge_a_first = float(p.get("min_seb_edge_10h_a", cfg_obs.get("min_seb_edge_10h_a", 0.0) or 0.0))
    min_edge_a_rest = float(p.get("min_seb_edge_a", cfg_obs.get("min_seb_edge_a", 0.0) or 0.0))
    min_kelly_f_a = float(p.get("min_kelly_f_a", cfg_obs.get("min_kelly_f_a", 0.0) or 0.0))
    use_p_exec_a = bool(p.get("use_p_exec_a", False))
    fk60_a_k = float(p.get("fk60_a_k", 0.0))
    skip_a_sub0_early = bool(p.get("skip_a_sub0_early", False))

    # --- 3. Sub-lane B physical timing & entangled-pair selection knobs (100% bound to strategy_lanes_v1.json) ---
    use_entangled_b = bool(p.get("use_entangled_b", cfg_obs.get("use_entangled_pair_b", True)))
    min_tau_b = float(p.get("min_tau_b", cfg_obs.get("min_tau_b", 0.45)))
    near_peak_tau_b = float(p.get("near_peak_tau_b", cfg_obs.get("near_peak_tau_b", 9.0) if cfg_obs.get("near_peak_tau_b") is not None else 9.0))
    near_peak_h2p_b = float(p.get("near_peak_h2p_b", cfg_obs.get("near_peak_h2p_b") if cfg_obs.get("near_peak_h2p_b") is not None else -99.0))
    req_zone0_b = bool(p.get("require_zone_zero_b", cfg_obs.get("require_zone_zero_b", False)))
    enable_b = bool(p.get("enable_sub_lane_b", cfg_obs.get("enable_sub_lane_b", True)))
    min_h_b = int(p.get("min_hour_b", min(cfg_obs["entry_local_hours_b"])))
    hours_b = ({int(h) for h in cfg_obs["entry_local_hours_b"] if int(h) >= min_h_b} if enable_b else set())
    allow_b_after_a = bool(p.get("allow_b_after_dead_a", cfg_obs.get("allow_b_after_dead_a", True)))

    # --- 4. Hybrid lane (SEB) physical timing, non-double-stacked tau/h2p, and falling-knife knobs ---
    min_h_seb = int(p.get("min_hour_seb", min(cfg_seb.get("entry_local_hours", range(9, 19)))))
    hours_seb = {int(h) for h in cfg_seb.get("entry_local_hours", range(7, 21))} if pure_phys else {int(h) for h in cfg_seb.get("entry_local_hours", range(7, 21)) if int(h) >= min_h_seb}
    if pure_phys:
        cfg_seb["min_hour_2b"] = 0
    min_tau_seb = float(p.get("min_tau_seb", cfg_seb.get("min_entry_tau", 0.30) or 0.0))
    max_h2p_seb = float(p.get("max_h2p_seb", cfg_seb.get("max_entry_hours_to_peak", 0.0) or 0.0))
    tau_edge_k_seb = float(p.get("tau_edge_k_seb", cfg_seb.get("tau_prepeak_penalty_k", 0.0) or 0.0))
    tau_anchor_seb = float(p.get("tau_anchor_seb", cfg_seb.get("tau_prepeak_anchor", 0.30) or 0.30))
    skip_seb_open_sub0 = bool(p.get("skip_seb_open_sub0", False))
    fk60_seb_k = float(p.get("fk60_seb_k", 0.0))
    fk60_low_seb_k = float(p.get("fk60_low_seb_k", cfg_seb.get("falling_knife_low_px_k", 0.0) or 0.0))
    all_regime_kelly_f = float(p.get("all_regime_kelly_f", 0.0))
    low_px_shrink_w = float(p.get("low_px_shrink_w", 0.0))
    mkt_shrink_w = float(p.get("mkt_shrink_w", 0.0))
    # Route knobs directly into `cfg_seb` so `select_seb_bsm_p1_action` evaluates them natively ONCE (zero double-counting!)
    cfg_seb["tau_prepeak_penalty_k"] = tau_edge_k_seb
    cfg_seb["tau_prepeak_anchor"] = tau_anchor_seb
    cfg_seb["falling_knife_low_px_k"] = fk60_low_seb_k
    if "min_ask_seb" in p:
        cfg_seb["min_ask"] = float(p["min_ask_seb"])
    if "steady_min_kelly_f" in p:
        cfg_seb["steady_min_kelly_f"] = float(p["steady_min_kelly_f"])
    if "brake_entropy_c" in p:
        cfg_seb["brake_entropy_c"] = float(p["brake_entropy_c"])
    if all_regime_kelly_f > 0.0:
        cfg_seb["steady_min_kelly_f"] = max(float(cfg_seb.get("steady_min_kelly_f", 0.0) or 0.0), all_regime_kelly_f)
    if "pair_min_leg_ask_seb" in p:
        cfg_seb["pair_min_leg_ask"] = float(p["pair_min_leg_ask_seb"])
    if "logit_market_prior_lambda_2b" in p:
        cfg_seb["logit_market_prior_lambda_2b"] = float(p["logit_market_prior_lambda_2b"])
    if "enable_zero_magic_2b_v_bracket" in p:
        cfg_seb["enable_zero_magic_2b_v_bracket"] = bool(p["enable_zero_magic_2b_v_bracket"])
    if "mode_inversion_1b_veto_to_2b" in p:
        cfg_seb["mode_inversion_1b_veto_to_2b"] = bool(p["mode_inversion_1b_veto_to_2b"])
    if "mode_inversion_1b_bayes_kelly_bypass" in p:
        cfg_seb["mode_inversion_1b_bayes_kelly_bypass"] = bool(p["mode_inversion_1b_bayes_kelly_bypass"])
    enable_seb_2b = bool(p.get("enable_seb_2b", True))

    frames = panel["frames"]
    mp_books = panel["mp_books"]
    sd_meta = panel["sd_meta"]
    st_cluster = panel.get("st_cluster") or {}
    days_set = set(days_subset)

    stop_hours = {int(h) for h in cfg_seb.get("stop_local_hours", range(7, 23))} if pure_phys else {int(h) for h in cfg_seb.get("stop_local_hours", range(7, 23))}
    daily_cap_obs = float(cfg_obs.get("max_daily_cost_usdc", 50.0))
    daily_cap_seb = float(cfg_seb.get("max_daily_cost_usdc", 50.0))
    max_seb_entries = max(1, int(p.get("max_entries_per_station_day", cfg_seb.get("max_entries_per_station_day", 2))))
    disagree_k = float(cfg_seb.get("disagree_penalty_k", 0.0))

    by_day_sds: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for st, d in sd_meta:
        if d in days_set and st not in RETIRED_STATIONS:
            by_day_sds[d].append((st, d))

    trades_by_lane: dict[str, list[dict[str, Any]]] = {"OBS_A": [], "OBS_B": [], "SEB_1B": [], "SEB_2B": []}
    stats = defaultdict(int)
    stop_min_sell_sh = float(cfg_seb.get("min_shares", 5.0))
    stop_min_bid_sh = float(cfg_seb.get("stop_min_bid_depth_shares", 1.0))

    for day in sorted(by_day_sds):
        spend_obs = 0.0
        spend_seb = 0.0

        # Per-station intraday state + first eligible hour for OBS_A
        st_ctx: dict[str, dict[str, Any]] = {}
        events: list[tuple[float, str, int, int]] = []
        for st, _ in by_day_sds[day]:
            first_elig_a_h: int | None = None
            for h_chk in sorted(hours_a):
                fr_c = frames.get((st, day, h_chk))
                if fr_c is None:
                    continue
                if float(fr_c["tau"]) >= min_tau_pos_a - 1e-9 and morning_solar_tau_refusal(
                    lane_kind="obs_vs_fc_shift_a", local_hour=h_chk, tau=fr_c["tau"],
                    rmax_c=fr_c["rmax_c"], cooling_from_peak_c=fr_c["raw_cool_c"],
                    p0_mu_c=fr_c["p0_mu_c"], snow_melt_pin=fr_c["snow_melt_pin"], max_morning_hour=15,
                ) is None and obs_lane.sublane_a_solar_tau_upper_refusal(
                    local_hour=h_chk, tau=fr_c["tau"], max_tau_a=max_tau_a,
                ) is None:
                    first_elig_a_h = h_chk
                    break
            st_ctx[st] = {
                "obs_a_entered": False,
                "obs_b_entered": False,
                "obs_a_bkts": set(),
                "obs_b_bkts": set(),
                "seb_open_pos": None,
                "seb_rounds": 0,
                "seb_has_2b": False,
                "seb_exited_bkts": set(),
                "used_depth": defaultdict(float),
                "first_elig_a_h": first_elig_a_h,
            }
            for H in range(7, 23):
                for sub in (0, 1, 2):
                    if (st, day, H, sub) not in joint_cache:
                        continue
                    bk_e = mp_books.get((st, day, H, sub))
                    if bk_e is None:
                        continue
                    sort_ts = float(bk_e.get("obs_ts") or (H * 3600 + sub * 1200))
                    events.append((sort_ts, st, H, sub))
        # P0-7: Global UTC `obs_ts` chronological ordering across all stations for daily budget parity
        events.sort(key=lambda x: (x[0], x[1], x[2], x[3]))

        for _sort_ts, st, H, sub in events:
            meta = sd_meta[(st, day)]
            ordered = meta["ordered"]
            K = len(ordered)
            geom = meta["geom"]
            p0_probs = meta["p0_probs"]
            is_int = bool(meta["is_int"])
            st_unit = str(meta["unit"])
            winner_k = int(meta["winner"])
            cluster = ST_TO_CLUSTER5.get(st, st_cluster.get(st, "UNKNOWN"))

            sc = st_ctx[st]
            obs_a_entered = sc["obs_a_entered"]
            obs_b_entered = sc["obs_b_entered"]
            obs_a_bkts = sc["obs_a_bkts"]
            obs_b_bkts = sc["obs_b_bkts"]
            seb_open_pos = sc["seb_open_pos"]
            seb_rounds = sc["seb_rounds"]
            seb_has_2b = sc["seb_has_2b"]
            seb_exited_bkts = sc["seb_exited_bkts"]
            used_depth = sc["used_depth"]
            first_elig_a_h = sc["first_elig_a_h"]

            st_state = joint_cache.get((st, day, H, sub))
            if st_state is None:
                continue
            bk = mp_books[(st, day, H, sub)]
            fr = st_state["fr"]
            ev_h = st_state["ev_h"]
            ev_lag = int(st_state.get("ev_lag", int(H - ev_h)))
            if ev_lag > stop_max_lag_eff:
                continue
            ex_set = st_state["ex_set"]
            p1_vec = st_state["p1_vec"]
            pseb_vec = st_state["pseb_vec"]
            hard_ex = st_state["hard_ex"]
            hard_ex_set = st_state["hard_ex_set"]
            joint = st_state["joint"]
            pre_reading = st_state["reading"]
            base_book_rows = st_state["b_rows"]
            drop60 = bk.get("ask_drop_60m") or ([0.0] * K)
            bid_sh_arr = bk.get("bid_depth_sh") or ([0.0] * K)
            ticks_arr = bk.get("ticks") or (0.01,) * K
            loc_min = int(bk.get("local_minute", 45))
            if joint is None and seb_open_pos is None:
                continue

            # ----------------------------------------------------------
            # STEP A: Active SELL_STOP on open SEB 1B position (real L2, min_shares=5.0, partial fill stays open!)
            # ----------------------------------------------------------
            if (
                bool(cfg_seb.get("enable_stop_loss", True))
                and seb_open_pos is not None
                and len(seb_open_pos["buckets"]) == 1
                and H in stop_hours
                and ((seb_open_pos["buckets"][0] in ex_set) or ev_h > seb_open_pos["entry_ev_h"])
            ):
                bk_i = seb_open_pos["buckets"][0]
                bb = bk["bids"][bk_i]
                ba = bk["asks"][bk_i]
                bsh = float(bid_sh_arr[bk_i])
                is_dead = bk_i in ex_set
                tick_st = float(ticks_arr[bk_i] if bk_i < len(ticks_arr) and ticks_arr[bk_i] else 0.01)
                st_min_bid_cfg = float(cfg_seb.get("stop_min_bid", 0.02))
                st_max_sp_cfg = float(cfg_seb.get("max_stop_spread", 0.05))
                st_walk_cfg = int(cfg_seb.get("stop_walk_ticks", 1))
                seb_pure_p1_st = seb_lane.is_pure_p1_mode(cfg=cfg_seb)
                st_pol_raw = str(cfg_seb.get("stop_policy") or "p1_mid").strip().lower()
                st_pol_eff = "p1_mid" if (seb_pure_p1_st and st_pol_raw == "dual_model_mid") else st_pol_raw
                st_ev = seb_lane.evaluate_stop_loss_mid(
                    entry_px=seb_open_pos["eff_price"],
                    p_seb_bucket=float(pseb_vec[bk_i]),
                    best_bid=bb, best_ask=ba, p1_bucket=float(p1_vec[bk_i]),
                    is_dead_bucket=is_dead, stop_min_bid=st_min_bid_cfg, max_stop_spread=st_max_sp_cfg,
                    stop_policy=st_pol_eff, stop_walk_ticks=st_walk_cfg, tick_size=tick_st,
                )
                rem_open_sh = float(seb_open_pos.get("remaining_shares", seb_open_pos["shares"]))
                target_sell_sh = rem_open_sh
                rem_after_fak = max(0.0, rem_open_sh - bsh)
                if 1e-6 < rem_after_fak < stop_min_sell_sh - 1e-6:
                    trimmed_sh = math.floor((rem_open_sh - stop_min_sell_sh) * 100.0 + 1e-9) / 100.0
                    target_sell_sh = trimmed_sh if trimmed_sh + 1e-9 >= stop_min_sell_sh else 0.0
                sold_sh = min(target_sell_sh, bsh)
                if st_ev["trigger"] and bb is not None and bsh >= stop_min_bid_sh and sold_sh >= stop_min_sell_sh - 1e-9:
                    stop_step = max(tick_st, 0.01) if tick_st < 0.01 else tick_st
                    spx = max(st_min_bid_cfg, round(float(bb) - st_walk_cfg * stop_step, 6))
                    new_rem_sh = max(0.0, rem_open_sh - sold_sh)
                    stop_proc = float(seb_open_pos.get("stop_proceeds", 0.0)) + spx * sold_sh
                    seb_open_pos["stop_proceeds"] = round(stop_proc, 6)
                    seb_open_pos["remaining_shares"] = round(new_rem_sh, 4)
                    rem_rec = _rlc.recycle_friction_usdc(new_rem_sh, seb_open_pos.get("entry_tick_size"), bool(seb_open_pos["hit"]))
                    rem_pay = (new_rem_sh - rem_rec) if seb_open_pos["hit"] else 0.0
                    seb_open_pos["pnl_net"] = round(stop_proc + rem_pay - seb_open_pos["cost_net"], 4)
                    if new_rem_sh < 1e-6:
                        seb_open_pos["exit_type"] = "SELL_STOP"
                        seb_exited_bkts.add(ordered[bk_i])
                        seb_open_pos = None
                        sc["seb_open_pos"] = None
                    else:
                        seb_open_pos["exit_type"] = "PARTIAL_SELL_STOP"

            # H2c unlock if all open SEB buckets are physically dead
            if seb_open_pos is not None and all(bi in ex_set for bi in seb_open_pos["buckets"]) and H > seb_open_pos["entry_h"]:
                for bi in seb_open_pos["buckets"]:
                    seb_exited_bkts.add(ordered[bi])
                seb_open_pos = None
                sc["seb_open_pos"] = None

            # Entries strictly enforce `max_evidence_lag_hours` (matching live `seb_edge_stop_lane` & `obs_vs_fc_shift_lane`)
            if ev_lag > entry_max_lag_eff:
                continue

            seb_active_bkts = {ordered[bi] for bi in seb_open_pos["buckets"]} if seb_open_pos is not None else set()
            used_now = {k_i: v for (hh, ss, k_i), v in used_depth.items() if hh == H and ss == sub}

            tau_val = float(fr["tau"])
            h2p_val = fr.get("hours_to_peak")
            _j_plk = joint.get("p_peak_locked") if isinstance(joint, Mapping) else None
            eff_p_lock_val = float(_j_plk if _j_plk is not None else (fr.get("p_peak_locked") or 0.0))
            post_adv_val = float(fr.get("post_pk_adv") or 0.0)
            overnight_locked = is_overnight_frontal_peak_locked(
                rmax_c=fr["rmax_c"], cooling_from_peak_c=fr["raw_cool_c"], p0_mu_c=fr["p0_mu_c"],
            )
            is_noct_adv = (
                str(fr.get("peak_regime") or "").strip().upper() == "NOCTURNAL_WARM_ADV"
                or post_adv_val > 0.05 + 1e-9
            )
            frontal_locked = (not is_noct_adv) and overnight_locked

            # ----------------------------------------------------------
            # STEP B1: Sub-lane A (`OBS_A`, morning shift; unit scope bound to `allowed_units_a`)
            # ----------------------------------------------------------
            unit_a = "C" if is_int else "F"
            unit_ok_a = (not allowed_units_a) or (unit_a in allowed_units_a)
            can_a = (not obs_a_entered) and (not obs_b_entered) and (H in hours_a) and unit_ok_a and (joint is not None)
            if can_a and not (skip_a_sub0_early and sub == 0 and H <= min_h_a):
                if pure_phys:
                    tau_a_ok = (min_tau_pos_a - 1e-9 <= tau_val < max_tau_a - 1e-9) or (overnight_locked and tau_val < max_tau_a - 1e-9)
                else:
                    tau_low_ref = morning_solar_tau_refusal(
                        lane_kind="obs_vs_fc_shift_a", local_hour=H, tau=tau_val,
                        rmax_c=fr["rmax_c"], cooling_from_peak_c=fr["raw_cool_c"],
                        p0_mu_c=fr["p0_mu_c"], snow_melt_pin=fr["snow_melt_pin"], max_morning_hour=15,
                    )
                    tau_hi_ref = obs_lane.sublane_a_solar_tau_upper_refusal(
                        local_hour=H, tau=tau_val, max_tau_a=max_tau_a,
                    )
                    tau_a_ok = (tau_low_ref is None and tau_hi_ref is None and tau_val >= min_tau_pos_a - 1e-9)
                if tau_a_ok:
                    if base_book_rows is None:
                        base_book_rows = _materialize_book_rows(ordered, bk)
                    book_rows_a = _consume_book_rows(base_book_rows, used_now)
                    p0_probs_cur = fr.get("p0_probs") or p0_probs
                    reading = pre_reading if (pre_reading is not None and not used_now) else obs_lane.obs_vs_fc_shift_reading(
                        p0_probabilities=p0_probs_cur, geometry=geom, p0_mu_c=fr["p0_mu_c"],
                        delta_v10_c=fr["delta_total_c"], sky_forcing_c=fr["rad_forcing_c"],
                        book_buckets=book_rows_a, hard_excluded_buckets=hard_ex,
                        baseline_a="p0_mu_bucket", sigma_fut_c=fr["sigma_fut_c"], threshold_mode_a="sigma_fut_v1",
                    )
                    if reading.get("state") == "complete":
                        ml_i = int(reading["min_live_idx"])
                        p0_base_i = ordered.index(str(reading["p0_base_bucket"]))
                        live_ks = [i for i in range(ml_i, K) if i not in ex_set]
                        if live_ks:
                            if use_p_exec_a:
                                sel_vec = [float(joint["p_exec"].get(b, 0.0)) for b in ordered]
                            elif lam_mkt_a > 0.0:
                                sel_vec = [
                                    shrink_prob_logit_market_prior(
                                        float(pseb_vec[i]),
                                        ask=bk["asks"][i],
                                        bid=bk["bids"][i],
                                        tick_size=(ticks_arr[i] if i < len(ticks_arr) else 0.01),
                                        mkt_lambda=lam_mkt_a,
                                    )
                                    if (i not in ex_set and bk["asks"][i] is not None)
                                    else float(pseb_vec[i])
                                    for i in range(K)
                                ]
                            else:
                                sel_vec = pseb_vec
                            mode_i = max(live_ks, key=lambda idx: float(sel_vec[idx]))
                            bkt_a = ordered[mode_i]
                            g_prec_a = obs_lane.resolve_sublane_a_variance_precision_ratio(
                                reading=reading,
                                sigma_fut_c=fr["sigma_fut_c"],
                                enable_ratio=enable_p0_var_prec_a,
                                cap_at_bucket_width=cap_var_bkt_w_a,
                                geometry=geom,
                            )
                            open_tail_ref = obs_lane.sublane_a_open_tail_bucket_refusal(
                                geometry=geom,
                                bucket=bkt_a,
                                forbid_open_tail_bucket_a=forbid_open_tail_a,
                            )
                            target_p = round(float(sel_vec[mode_i]) * g_prec_a, 6)
                            p0_base_p = round(float(sel_vec[p0_base_i]) * g_prec_a, 6) if p0_base_i not in ex_set else 0.0
                            z_a = 0 if mode_i == p0_base_i else max(-2, min(2, mode_i - p0_base_i))

                            cold_ref = None
                            if z_a < 0:
                                if tau_val < min_tau_neg_a - 1e-9 and not overnight_locked:
                                    cold_ref = "cold_shift_tau_too_early"
                                elif h2p_val is not None and float(h2p_val) > max_h2p_neg_a + 1e-9 and not overnight_locked:
                                    cold_ref = "cold_shift_h2p_too_early"
                                elif (not pure_phys) and H < min_h_neg_a:
                                    cold_ref = "cold_shift_before_min_hour"
                                if cold_ref is None and cold_cush_sig_k_a > 0.0:
                                    mu_fut_chk = (
                                        float(fr["mu_fut_c"])
                                        if fr.get("mu_fut_c") is not None
                                        else (float(fr["p0_mu_c"]) + float(fr["delta_total_c"]))
                                    )
                                    cold_ref = obs_lane.sublane_a_cold_upper_cushion_refusal(
                                        zone=z_a,
                                        bucket=bkt_a,
                                        geometry=geom,
                                        mu_fut_c=mu_fut_chk,
                                        sigma_fut_c=fr["sigma_fut_c"],
                                        cushion_sigma_k=cold_cush_sig_k_a,
                                        overnight_locked=overnight_locked,
                                    )
                            elif z_a > 0:
                                if h2p_val is not None and float(h2p_val) > max_h2p_pos_a + 1e-9 and not overnight_locked:
                                    cold_ref = "warm_shift_h2p_too_early"
                            # De-conflict check: if decouple_a_seb=True, SEB never blocks Sub-lane A!
                            conflict_a = False
                            if not decouple_a_seb and seb_active_bkts and bkt_a not in seb_active_bkts:
                                conflict_a = True
                                stats["a_blocked_by_seb"] += 1

                            min_obs_p0_raw = cfg_obs.get("min_abs_obs_vs_p0_b_a")
                            obs_p0_ok = True
                            if min_obs_p0_raw is not None:
                                min_obs_p0 = float(min_obs_p0_raw)
                                obs_p0 = float(reading["obs_vs_p0_b"])
                                if (z_a < 0 and obs_p0 > -min_obs_p0 + 1e-12) or (z_a > 0 and obs_p0 < min_obs_p0 - 1e-12):
                                    obs_p0_ok = False
                                    stats["a_blocked_by_obs_vs_p0_mismatch"] += 1

                            sky_c, wind_c = fr["rad_forcing_c"], fr["wind_forcing_c"]
                            req_sky_a = bool(cfg_obs.get("require_sky_agreement_a", False))
                            sky_tol_a = float(cfg_obs.get("sky_oppose_tolerance_c", 0.02))
                            req_wind_a = bool(cfg_obs.get("require_wind_agreement_a", True))
                            wind_tol_a = float(cfg_obs.get("wind_oppose_tolerance_c", 0.0))
                            min_lead_a = float(cfg_obs.get("min_seb_shift_lead_a", 0.0))
                            sp_pen_frac_a = float(cfg_obs.get("spread_penalty_frac_a", 0.50))
                            sp_pen_free_a = float(cfg_obs.get("spread_penalty_free_a", 0.0))
                            sky_ok = (not req_sky_a) or (not ((z_a > 0 and sky_c < -sky_tol_a - 1e-12) or (z_a < 0 and sky_c > sky_tol_a + 1e-12)))
                            wind_ok = (not req_wind_a) or (
                                obs_lane.sublane_a_wind_forcing_refusal(
                                    zone=z_a,
                                    bucket=bkt_a,
                                    ordered_buckets=ordered,
                                    mkt_mode_bucket=str(reading.get("mkt_mode_bucket") or ""),
                                    mkt_mode_idx=(int(reading["mkt_mode_idx"]) if reading.get("mkt_mode_idx") is not None else None),
                                    wind_forcing_c=wind_c,
                                    wind_oppose_tolerance_c=wind_tol_a,
                                )
                                is None
                            )
                            lead_ok = target_p >= p0_base_p + min_lead_a - 1e-12

                            ak, bbid = bk["asks"][mode_i], bk["bids"][mode_i]
                            sp_a = (float(ak) - float(bbid)) if (ak is not None and bbid is not None) else None
                            sp_pen_a = sp_pen_frac_a * max(0.0, sp_a - sp_pen_free_a) if sp_a is not None else 0.0
                            if (
                                z_a in live_zones_a and cold_ref is None and open_tail_ref is None and not conflict_a
                                and obs_p0_ok and lead_ok and sky_ok and wind_ok and ak is not None and bbid is not None
                                and sp_a is not None and sp_a >= -1e-12
                                and min_ask_a - 1e-12 <= float(ak) <= max_ask_a + 1e-12
                                and sp_a <= float(cfg_obs["max_spread_a"]) + 1e-12
                            ):
                                tick_a = book_rows_a[mode_i].get("price_tick_size") or (ticks_arr[mode_i] if mode_i < len(ticks_arr) else 0.01)
                                fric_a = obs_lane.sublane_a_recycle_friction_per_share(tick_size=tick_a)
                                eff_target_p = target_p * (1.0 - fric_a)
                                fk_pen_a = fk60_a_k * max(0.0, -float(drop60[mode_i]))
                                est_edge_a = eff_target_p - float(ak) - sp_pen_a - fk_pen_a
                                min_sh_a = (
                                    5.0
                                    if bool(
                                        p.get(
                                            "taker_require_min_order_shares_a",
                                            cfg_obs.get("taker_require_min_order_shares_a", False),
                                        )
                                    )
                                    else 0.0
                                )
                                t_stake_a, max_leg_a = resolve_kelly_leg_sizing(
                                    eff_edge=est_edge_a, price=float(ak), cfg=cfg_obs,
                                    fallback_stake=float(cfg_obs.get("stake_usdc_a", 1.5)),
                                    fallback_max_leg_notional=float(cfg_obs.get("max_leg_notional_usdc_a", 2.75)),
                                    min_shares=min_sh_a,
                                )
                                take_a = obs_lane.small_stake_taker_take(
                                    book_rows_a[mode_i], t_stake_a,
                                    tick_size=tick_a,
                                    min_shares=min_sh_a, walk_ticks=int(cfg_obs.get("walk_ticks", 1)),
                                    min_ask_depth_usdc=float(cfg_obs.get("min_ask_depth_usdc_a", 2.0)),
                                    max_leg_notional_usdc=max_leg_a, max_price_cap=max_ask_a,
                                )
                                if not take_a.get("refusal"):
                                    px_a = float(take_a["limit_price"])
                                    sh_a = float(take_a["shares"])
                                    cost_a = float(take_a["cost_usdc"])
                                    if pure_phys:
                                        base_req_a = min_edge_a_rest + tau_edge_k_a * max(0.0, tau_mature_a - tau_val)
                                        kelly_req_a = (min_kelly_f_a * max(0.0, 1.0 - px_a)) if min_kelly_f_a > 0.0 else 0.0
                                        req_e_a = round(max(base_req_a, kelly_req_a) + fk_pen_a, 6)
                                    else:
                                        first_h = first_elig_a_h if first_elig_a_h is not None else min_h_a
                                        base_req_a = min_edge_a_first if H <= first_h else min_edge_a_rest
                                        kelly_req_a = (min_kelly_f_a * max(0.0, 1.0 - px_a)) if min_kelly_f_a > 0.0 else 0.0
                                        req_e_a = round(max(base_req_a, kelly_req_a) + fk_pen_a, 6)
                                    net_e_a = eff_target_p - px_a - sp_pen_a
                                    if net_e_a >= req_e_a - 1e-12 and eff_target_p >= px_a - 1e-12 and (spend_obs + cost_a <= daily_cap_obs + 1e-9):
                                        hit_a = (winner_k == mode_i)
                                        rec_c = _rlc.recycle_friction_usdc(sh_a, tick_a, hit_a)
                                        pnl_a = round((sh_a - rec_c if hit_a else 0.0) - cost_a, 4)
                                        trades_by_lane["OBS_A"].append({
                                            "lane": "OBS_A", "station": st, "day": day, "season": meta["season"],
                                            "cluster": cluster, "H": H, "sub": sub, "minute": loc_min,
                                            "tau": round(tau_val, 4), "zone": z_a, "buckets": (mode_i,),
                                            "bucket": bkt_a, "hit": hit_a, "eff_price": round(px_a, 4),
                                            "p_exec": round(target_p, 4), "shares": round(sh_a, 4),
                                            "cost_net": round(cost_a, 4), "pnl_net": pnl_a,
                                            "drop60": round(float(drop60[mode_i]), 4), "exit_type": "HOLD",
                                        })
                                        obs_a_entered = True
                                        sc["obs_a_entered"] = True
                                        obs_a_bkts.add(bkt_a)
                                        spend_obs += cost_a
                                        used_depth[(H, sub, mode_i)] += cost_a
                                        used_now[mode_i] = used_depth[(H, sub, mode_i)]

            # ----------------------------------------------------------
            # STEP B2 / STEP C helpers (order: OBS_A -> SEB -> OBS_B under P1,
            # or legacy OBS_A -> OBS_B -> SEB when seb_before_obs_b=False)
            # ----------------------------------------------------------
            def _run_step_obs_b() -> None:
                nonlocal base_book_rows, obs_b_entered, spend_obs
                seb_active_bkts_b = {ordered[bi] for bi in seb_open_pos["buckets"]} if seb_open_pos is not None else set()
                if obs_b_yield_active_seb and seb_active_bkts_b:
                    return
                a_blocks_b = obs_a_entered and not (allow_b_after_a and obs_a_bkts.issubset(hard_ex_set))
                can_b = (not obs_b_entered) and (not a_blocks_b) and (H in hours_b)
                if not can_b:
                    return
                if pure_phys:
                    tau_b_ok = (tau_val >= min_tau_b - 1e-9) or (
                        tau_val >= near_peak_tau_b - 1e-9 and h2p_val is not None and float(h2p_val) <= near_peak_h2p_b + 1e-9
                    )
                else:
                    tau_b_ok = (obs_lane.sublane_b_solar_tau_refusal(local_hour=H, tau=fr["tau"], min_tau_b=min_tau_b) is None)
                if not tau_b_ok:
                    return
                if base_book_rows is None:
                    base_book_rows = _materialize_book_rows(ordered, bk)
                book_rows_b = _consume_book_rows(base_book_rows, used_now)
                p0_probs_cur_b = fr.get("p0_probs") or p0_probs
                reading_b = pre_reading if (pre_reading is not None and not used_now) else obs_lane.obs_vs_fc_shift_reading(
                    p0_probabilities=p0_probs_cur_b, geometry=geom, p0_mu_c=fr["p0_mu_c"],
                    delta_v10_c=fr["delta_total_c"], sky_forcing_c=fr["rad_forcing_c"],
                    book_buckets=book_rows_b, hard_excluded_buckets=hard_ex,
                    baseline_a="p0_mu_bucket", sigma_fut_c=fr["sigma_fut_c"], threshold_mode_a="sigma_fut_v1",
                )
                if not (reading_b.get("state") == "complete" and ((not req_zone0_b) or (int(reading_b["zone_bc"]) == 0 and not reading_b.get("afternoon_primary_clamped")))):
                    return
                ml_i = int(reading_b["min_live_idx"])
                mkt_i = int(reading_b["mkt_mode_idx"])
                eff_pseb_b = p1_vec if use_pure_p1_b else pseb_vec
                chosen_b = None
                if use_entangled_b:
                    chosen_b = select_entangled_pair_b(
                        ordered=ordered, book_rows=book_rows_b, asks=bk["asks"],
                        p1_vec=p1_vec, pseb_vec=eff_pseb_b, ex_set=ex_set,
                        min_live_idx=ml_i, mkt_mode_idx=mkt_i,
                        cfg_obs=cfg_obs, entangled_cfg={**p, "use_pure_p1_b": use_pure_p1_b},
                    )
                else:
                    k1 = int(reading_b["afternoon_k1_idx"])
                    k2 = reading_b["afternoon_k2_idx"]
                    if k2 is not None and min(k1, int(k2)) == ml_i:
                        k2_i = int(k2)
                        pt = obs_lane.dual_bucket_equal_payout_take(
                            book_rows_b[k1], book_rows_b[k2_i],
                            float(cfg_obs.get("stake_usdc_b", 4.0)),
                            tick_size_1=book_rows_b[k1].get("price_tick_size") or 0.01,
                            tick_size_2=book_rows_b[k2_i].get("price_tick_size") or 0.01,
                            min_shares_1=5.0, min_shares_2=5.0,
                            walk_ticks=int(cfg_obs.get("walk_ticks_b", 1)),
                            max_pair_cost=float(cfg_obs.get("afternoon_max_pair_cost", 0.86)),
                            min_leg_ask=float(cfg_obs.get("afternoon_min_leg_ask", 0.03)),
                            min_leg_depth_usdc=float(cfg_obs.get("afternoon_min_leg_depth_usdc", 2.0)),
                            max_leg_notional_usdc=max(float(cfg_obs.get("afternoon_max_leg_notional_usdc", 4.5)), round(float(cfg_obs.get("stake_usdc_b", 4.0)) * 1.25, 2)),
                            max_pair_notional_usdc=max(float(cfg_obs.get("afternoon_max_pair_notional_usdc", 5.5)), round(float(cfg_obs.get("stake_usdc_b", 4.0)) * 1.50, 2)),
                        )
                        if not pt.get("refusal"):
                            l1, l2 = pt["legs"][0], pt["legs"][1]
                            q1, q2 = float(l1["shares"]), float(l2["shares"])
                            tot_c = float(pt["total_cost_usdc"])
                            min_eb = float(cfg_obs.get("min_seb_pair_edge_b", 0.04))
                            p_seb_pair = float(eff_pseb_b[k1] + eff_pseb_b[k2_i])
                            ev_min = min(q1 * float(eff_pseb_b[k1]) + q2 * float(eff_pseb_b[k2_i]), q1 * float(p1_vec[k1]) + q2 * float(p1_vec[k2_i]))
                            if p_seb_pair >= float(pt["pair_cost_sum"]) + min_eb - 1e-12 and tot_c > 0 and ev_min >= tot_c * (1.0 + min_eb) - 1e-9:
                                chosen_b = (k1, k2_i, pt)
                if chosen_b is None:
                    return
                i1, i2, pt = chosen_b
                b1_nm, b2_nm = ordered[i1], ordered[i2]
                conflict_b = bool(seb_active_bkts_b and not seb_active_bkts_b.issubset({b1_nm, b2_nm}))
                tot_c = float(pt["total_cost_usdc"])
                if not conflict_b and (spend_obs + tot_c <= daily_cap_obs + 1e-9):
                    l1, l2 = pt["legs"][0], pt["legs"][1]
                    q1, c1 = float(l1["shares"]), float(l1["cost_usdc"])
                    q2, c2 = float(l2["shares"]), float(l2["cost_usdc"])
                    hit_b = winner_k in (i1, i2)
                    win_sh = q1 if winner_k == i1 else (q2 if winner_k == i2 else 0.0)
                    win_tick_b = (book_rows_b[i1].get("price_tick_size") or ticks_arr[i1]) if winner_k == i1 else ((book_rows_b[i2].get("price_tick_size") or ticks_arr[i2]) if winner_k == i2 else None)
                    rec_c = _rlc.recycle_friction_usdc(win_sh, win_tick_b, hit_b)
                    pnl_b = round((win_sh - rec_c if hit_b else 0.0) - tot_c, 4)
                    min_leg_px = min(float(l1["limit_price"]), float(l2["limit_price"]))
                    p_exec_b_rec = (
                        float(p1_vec[i1] + p1_vec[i2])
                        if use_pure_p1_b
                        else float(min(p1_vec[i1] + p1_vec[i2], pseb_vec[i1] + pseb_vec[i2]))
                    )
                    trades_by_lane["OBS_B"].append({
                        "lane": "OBS_B", "station": st, "day": day, "season": meta["season"],
                        "cluster": cluster, "H": H, "sub": sub, "minute": loc_min,
                        "tau": round(float(fr["tau"]), 4), "buckets": (i1, i2),
                        "bucket": f"{b1_nm}+{b2_nm}", "hit": hit_b,
                        "eff_price": round(float(pt["pair_cost_sum"]), 4),
                        "min_leg_px": round(min_leg_px, 4),
                        "p_exec": round(p_exec_b_rec, 4),
                        "shares": round(min(q1, q2), 2),
                        "cost_net": round(tot_c, 4), "pnl_net": pnl_b,
                        "drop60": 0.0, "exit_type": "HOLD",
                    })
                    obs_b_entered = True
                    sc["obs_b_entered"] = True
                    obs_b_bkts.update({b1_nm, b2_nm})
                    spend_obs += tot_c
                    used_depth[(H, sub, i1)] += c1
                    used_depth[(H, sub, i2)] += c2
                    used_now[i1] = used_depth[(H, sub, i1)]
                    used_now[i2] = used_depth[(H, sub, i2)]

            def _run_step_seb() -> None:
                nonlocal base_book_rows, seb_open_pos, seb_rounds, seb_has_2b, spend_seb
                can_seb = (seb_open_pos is None) and (seb_rounds < max_seb_entries) and (not seb_has_2b) and (H in hours_seb) and (joint is not None)
                if not (can_seb and not (skip_seb_open_sub0 and sub == 0 and H <= min_h_seb)):
                    return
                # P1-10: Pass pure-P1 `joint["p_peak_locked"]` (NOT Stage-A `fr["p_peak_locked"]`) to entry gates!
                h2p_ref = seb_lane.hours_to_peak_entry_refusal(
                    local_hour=H, hours_to_peak=h2p_val,
                    max_entry_hours_to_peak=max_h2p_seb,
                    p_peak_locked=eff_p_lock_val, peak_regime=fr["peak_regime"],
                    post_pk_adv=fr["post_pk_adv"], rmax_c=fr["rmax_c"],
                    cooling_from_peak_c=fr["raw_cool_c"], p0_mu_c=fr["p0_mu_c"],
                )
                tau_ref = seb_lane.solar_tau_entry_refusal(
                    tau=tau_val, min_entry_tau=min_tau_seb, local_hour=H,
                    p_peak_locked=eff_p_lock_val, peak_regime=fr["peak_regime"],
                    post_pk_adv=fr["post_pk_adv"], rmax_c=fr["rmax_c"],
                    cooling_from_peak_c=fr["raw_cool_c"], p0_mu_c=fr["p0_mu_c"],
                )
                if h2p_ref is not None or tau_ref is not None:
                    return
                if seb_ignore_obs_b:
                    eff_obs_held: set[str] = set()
                else:
                    eff_obs_held = (obs_b_bkts - hard_ex_set) if decouple_a_seb else ((obs_a_bkts | obs_b_bkts) - hard_ex_set)
                    if (not decouple_a_seb) and (obs_a_bkts - hard_ex_set):
                        stats["seb_checked_under_live_a"] += 1
                blocked_bkts = ({b for b in ordered if b not in eff_obs_held} if eff_obs_held else set()) | seb_exited_bkts

                joint_seb = _rlc.attach_joint_auxiliary_fields(joint, fr)
                if mkt_shrink_w > 0.0 or low_px_shrink_w > 0.0:
                    joint_seb = dict(joint_seb)
                    new_pe = dict(joint_seb.get("p_exec") or {})
                    for k_i, b_nm in enumerate(ordered):
                        ba_k, bb_k = bk["asks"][k_i], bk["bids"][k_i]
                        if ba_k is None:
                            continue
                        mid_k = 0.5 * (ba_k + bb_k) if bb_k is not None else ba_k
                        pe1 = float(new_pe.get(b_nm, 0.0))
                        if mkt_shrink_w > 0.0:
                            pe1 = (1.0 - mkt_shrink_w) * pe1 + mkt_shrink_w * mid_k
                        if low_px_shrink_w > 0.0:
                            w_eff = low_px_shrink_w * (max(0.0, 1.0 - mid_k / 0.50) ** 2)
                            pe1 = (1.0 - w_eff) * pe1 + w_eff * mid_k
                        new_pe[b_nm] = round(pe1, 6)
                    joint_seb["p_exec"] = new_pe
                    live_idx_s = [i for i in range(K) if i not in ex_set]
                    if live_idx_s:
                        joint_seb["mode_p_exec"] = max(float(new_pe.get(ordered[i], 0.0)) for i in live_idx_s)
                        best_i_s = max(live_idx_s, key=lambda idx: (float(new_pe.get(ordered[idx], 0.0)), -idx))
                        joint_seb["mode_bucket"] = ordered[best_i_s]

                if base_book_rows is None:
                    base_book_rows = _materialize_book_rows(ordered, bk)
                book_rows_s = _consume_book_rows(base_book_rows, used_now)
                sel_wrap = seb_lane.select_seb_bsm_p1_action(
                    ordered_buckets=ordered, belief=joint_seb, book_buckets=book_rows_s,
                    hard_excluded_buckets=hard_ex, blocked_buckets=sorted(blocked_bkts),
                    local_hour=H, settlement_unit=st_unit, hours_to_peak=h2p_val,
                    cfg=cfg_seb,
                )
                selected = sel_wrap.get("selected") if isinstance(sel_wrap, Mapping) and "selected" in sel_wrap else sel_wrap
                if isinstance(selected, Mapping) and selected.get("execution_mode") == "TAKER_1B":
                    bkt_s = str(selected["bucket"])
                    bk_i = ordered.index(bkt_s)
                    d60 = float(drop60[bk_i])
                    extra_pen = fk60_seb_k * max(0.0, -d60)
                    adj_ed = float(selected.get("adj_edge") or 0.0)
                    req_ed = float(selected.get("req_edge") or 0.08)
                    wall_pen = max(0.0, float(selected.get("steady_wall_penalty") or 0.0))
                    h2p_pen = max(0.0, float(selected.get("prepeak_horizon_penalty") or 0.0))
                    fk_pen_native = max(0.0, float(selected.get("falling_knife_penalty") or 0.0))
                    req_tot = round(req_ed + extra_pen, 6)
                    if extra_pen <= 0.0 or adj_ed >= req_tot - 1e-9:
                        tau_for_caps = tau_val if (cfg_seb.get("f_afternoon_min_tau") is not None or bool(cfg_seb.get("min_entry_tau"))) else None
                        eff_max_ask, scope_max_leg = seb_lane.effective_1b_caps(
                            cfg=cfg_seb, settlement_unit=st_unit, local_hour=H,
                            stake_usdc=float(cfg_seb.get("stake_usdc", 3.0)), tau=tau_for_caps,
                        )
                        sp_pen_s = float(cfg_seb.get("spread_penalty_k", 0.35))
                        sp_free_s = float(cfg_seb.get("spread_free_allowance", 0.04))
                        sp_v_s = selected.get("spread")
                        sp_cost_s = round(sp_pen_s * max(0.0, float(sp_v_s) - sp_free_s), 6) if sp_v_s is not None else 0.0
                        seb_pure_p1_1b = seb_lane.is_pure_p1_mode(belief=joint_seb, cfg=cfg_seb)
                        min_conf_s = float(cfg_seb.get("min_model_confirm_edge", 0.04))
                        conf_cap_s = (
                            round(float(selected["p1"]) - min_conf_s, 6)
                            if seb_pure_p1_1b
                            else round(min(float(selected["p1"]), float(selected["p_seb"])) - min_conf_s, 6)
                        )
                        max_buy_cap = min(eff_max_ask, round(float(selected["p_exec"]) - req_tot - sp_cost_s, 6), conf_cap_s)
                        t_stake, hard_cap = resolve_kelly_leg_sizing(
                            eff_edge=adj_ed - wall_pen - h2p_pen - fk_pen_native - extra_pen,
                            price=float(selected["best_ask"]), cfg=cfg_seb,
                            fallback_stake=float(cfg_seb.get("stake_usdc", 3.0)),
                            fallback_max_leg_notional=scope_max_leg,
                        )
                        tick_s = book_rows_s[bk_i].get("price_tick_size") or (ticks_arr[bk_i] if bk_i < len(ticks_arr) else 0.01)
                        sized = obs_lane.small_stake_taker_take(
                            book_rows_s[bk_i], t_stake,
                            tick_size=tick_s,
                            min_shares=5.0, walk_ticks=int(cfg_seb.get("walk_ticks", 1)),
                            min_ask_depth_usdc=float(cfg_seb.get("min_ask_depth_usdc", 1.50)),
                            max_leg_notional_usdc=hard_cap, max_price_cap=max_buy_cap,
                            walk_only_when_needed=True,
                        )
                        if not sized.get("refusal"):
                            px_s = float(sized["limit_price"])
                            sh_s = float(sized["shares"])
                            cost_s = float(sized["cost_usdc"])
                            min5_1b_ok = True
                            if bool(cfg_seb.get("min5_post_rounding_net_ev_filter", False)):
                                fric_1b_s = 0.001 if float(tick_s or 0.01) <= 0.001 + 1e-9 else 0.0
                                min5_1b_ok = (
                                    seb_lane.min5_post_rounding_net_ev_1b_refusal(
                                        shares=sh_s,
                                        cost_usdc=cost_s,
                                        p_exec=float(selected["p_exec"]),
                                        p1=float(p1_vec[bk_i]),
                                        req_edge=req_tot,
                                        spread=(float(sp_v_s) if sp_v_s is not None else None),
                                        spread_penalty_k=sp_pen_s,
                                        spread_free_allowance=sp_free_s,
                                        min_model_confirm_edge=min_conf_s,
                                        recycle_friction_per_share=fric_1b_s,
                                    )
                                    is None
                                )
                            if min5_1b_ok and spend_seb + cost_s <= daily_cap_seb + 1e-9:
                                hit_s = (winner_k == bk_i)
                                rec_c = _rlc.recycle_friction_usdc(sh_s, tick_s, hit_s)
                                pnl_s = round((sh_s - rec_c if hit_s else 0.0) - cost_s, 4)
                                tr_s = {
                                    "lane": "SEB_1B", "station": st, "day": day, "season": meta["season"],
                                    "cluster": cluster, "H": H, "entry_h": H, "entry_ev_h": ev_h,
                                    "sub": sub, "minute": loc_min, "tau": round(tau_val, 4),
                                    "regime": str(selected.get("seb_regime") or "STEADY"),
                                    "buckets": (bk_i,), "bucket": bkt_s, "hit": hit_s,
                                    "eff_price": round(px_s, 4),
                                    "p_exec": round(float(selected["p_exec"]), 4),
                                    "shares": round(sh_s, 4), "remaining_shares": round(sh_s, 4),
                                    "entry_tick_size": float(tick_s or 0.01),
                                    "cost_net": round(cost_s, 4),
                                    "pnl_net": pnl_s, "drop60": round(d60, 4), "exit_type": "HOLD",
                                }
                                trades_by_lane["SEB_1B"].append(tr_s)
                                seb_open_pos = tr_s
                                sc["seb_open_pos"] = tr_s
                                seb_rounds += 1
                                sc["seb_rounds"] = seb_rounds
                                spend_seb += cost_s
                                used_depth[(H, sub, bk_i)] += cost_s
                                used_now[bk_i] = used_depth[(H, sub, bk_i)]
                elif enable_seb_2b and isinstance(selected, Mapping) and selected.get("execution_mode") == "TAKER_2B" and seb_rounds == 0:
                    b1_s, b2_s = selected["buckets"]
                    i1, i2 = ordered.index(str(b1_s)), ordered.index(str(b2_s))
                    min_leg_2b = max(0.01, float(p.get("pair_min_leg_ask_seb", cfg_seb.get("pair_min_leg_ask", 0.04))))
                    min_ratio_2b = float(p.get("pair_min_ratio_seb", 0.0))
                    a1_s, a2_s = bk["asks"][i1], bk["asks"][i2]
                    ratio_ok = True
                    if min_ratio_2b > 0.0 and a1_s is not None and a2_s is not None and max(a1_s, a2_s) > 0:
                        ratio_ok = (min(a1_s, a2_s) / max(a1_s, a2_s)) >= min_ratio_2b - 1e-9
                    d60_2b = min(float(drop60[i1]), float(drop60[i2]))
                    fk_pen_2b = fk60_seb_k * max(0.0, -d60_2b)
                    if ratio_ok and (fk_pen_2b <= 0.0 or float(selected["adj_edge"]) >= float(selected["req_edge"]) + fk_pen_2b - 1e-9):
                        pair_stake, max_leg_n, base_pair_cap_2b, max_cost_per_min_sh_2b = seb_lane.resolve_2b_notional_caps(cfg_seb)
                        eff_pair_stake, kelly_leg_cap_2b = resolve_kelly_leg_sizing(
                            eff_edge=float(selected["adj_edge"]) - fk_pen_2b,
                            price=float(selected["pair_cost_sum"]),
                            cfg=cfg_seb,
                            fallback_stake=pair_stake,
                            fallback_max_leg_notional=max_leg_n,
                        )
                        eff_leg_cap_2b = max(max_leg_n, kelly_leg_cap_2b)
                        eff_pair_cap_2b = (
                            max(5.5, min(7.5, round(eff_pair_stake * 1.4, 2)))
                            if bool(cfg_seb.get("kelly_sizing_enabled", False))
                            else base_pair_cap_2b
                        )
                        tick_2b_1 = book_rows_s[i1].get("price_tick_size") or (ticks_arr[i1] if i1 < len(ticks_arr) else 0.01)
                        tick_2b_2 = book_rows_s[i2].get("price_tick_size") or (ticks_arr[i2] if i2 < len(ticks_arr) else 0.01)
                        pt2 = obs_lane.dual_bucket_equal_payout_take(
                            book_rows_s[i1], book_rows_s[i2],
                            eff_pair_stake,
                            tick_size_1=tick_2b_1,
                            tick_size_2=tick_2b_2,
                            min_shares_1=5.0, min_shares_2=5.0,
                            walk_ticks=int(cfg_seb.get("walk_ticks", 1)),
                            max_pair_cost=(0.99 if bool(cfg_seb.get("enable_zero_magic_2b_v_bracket", False)) else float(cfg_seb.get("max_pair_cost_2b", 0.85))),
                            min_leg_ask=min_leg_2b,
                            min_leg_depth_usdc=float(cfg_seb.get("min_ask_depth_usdc", 1.50)),
                            max_leg_notional_usdc=eff_leg_cap_2b,
                            max_pair_notional_usdc=eff_pair_cap_2b,
                        )
                        if not pt2.get("refusal"):
                            # P0-7: Post-walk confirm & spread-adjusted Kelly edge re-check matching `seb_edge_stop_lane.py`
                            seb_pure_p1_2b = seb_lane.is_pure_p1_mode(belief=joint_seb, cfg=cfg_seb)
                            walked_csum_2b = float(pt2["pair_cost_sum"])
                            min_conf_2b = float(cfg_seb.get("min_model_confirm_edge", 0.04))
                            leg_probs_2b = selected.get("leg_probs")
                            if isinstance(leg_probs_2b, Sequence) and len(leg_probs_2b) == 2:
                                lp1_2b, lp2_2b = leg_probs_2b[0], leg_probs_2b[1]
                                p1_1_w, p1_2_w = float(lp1_2b["p1"]), float(lp2_2b["p1"])
                                ps_1_w, ps_2_w = float(lp1_2b["p_seb"]), float(lp2_2b["p_seb"])
                                pe_sum_2b = float(lp1_2b["p_exec"]) + float(lp2_2b["p_exec"])
                            else:
                                p1_1_w, p1_2_w = float(p1_vec[i1]), float(p1_vec[i2])
                                ps_1_w, ps_2_w = float(pseb_vec[i1]), float(pseb_vec[i2])
                                pe_sum_2b = float(joint_seb["p_exec"][str(b1_s)]) + float(joint_seb["p_exec"][str(b2_s)])
                            p1_sum_2b = p1_1_w + p1_2_w
                            ps_sum_2b = ps_1_w + ps_2_w
                            if p1_sum_2b < walked_csum_2b + min_conf_2b - 1e-9 or ((not seb_pure_p1_2b) and ps_sum_2b < walked_csum_2b + min_conf_2b - 1e-9):
                                return
                            sp_pen_2b = float(cfg_seb.get("spread_penalty_k", 0.35))
                            sp_free_2b = float(cfg_seb.get("spread_free_allowance", 0.04))
                            sp_sum_2b = float(selected.get("spread") or 0.0)
                            adj_ed_2b_walk = round(pe_sum_2b - walked_csum_2b - sp_pen_2b * max(0.0, sp_sum_2b - 2.0 * sp_free_2b), 6)
                            steady_kf_2b = max(0.0, float(cfg_seb.get("steady_min_kelly_f") or 0.0))
                            req_2b_walk = (
                                round(steady_kf_2b * max(0.0, 1.0 - walked_csum_2b), 6)
                                if steady_kf_2b > 0.0
                                else float(selected.get("req_edge") or 0.085)
                            )
                            if adj_ed_2b_walk < req_2b_walk + fk_pen_2b - 1e-9:
                                return

                            l1, l2 = pt2["legs"][0], pt2["legs"][1]
                            q1, c1 = float(l1["shares"]), float(l1["cost_usdc"])
                            q2, c2 = float(l2["shares"]), float(l2["cost_usdc"])
                            tot_c = float(pt2["total_cost_usdc"])
                            if bool(cfg_seb.get("enable_zero_magic_2b_v_bracket", False)):
                                tau_for_caps_2b = tau_val if (cfg_seb.get("f_afternoon_min_tau") is not None or bool(cfg_seb.get("min_entry_tau"))) else None
                                eff_max_ask_2b, _ = seb_lane.effective_1b_caps(
                                    cfg=cfg_seb, settlement_unit=st_unit, local_hour=H,
                                    stake_usdc=float(cfg_seb.get("stake_usdc", 3.0)), tau=tau_for_caps_2b,
                                )
                                if float(l1["limit_price"]) > eff_max_ask_2b + 1e-9 or float(l2["limit_price"]) > eff_max_ask_2b + 1e-9:
                                    return
                                pe1_w = float(lp1_2b["p_exec"]) if (isinstance(leg_probs_2b, Sequence) and len(leg_probs_2b) == 2) else float(joint_seb["p_exec"][str(b1_s)])
                                pe2_w = float(lp2_2b["p_exec"]) if (isinstance(leg_probs_2b, Sequence) and len(leg_probs_2b) == 2) else float(joint_seb["p_exec"][str(b2_s)])
                                if seb_lane.post_rounding_2b_conditional_kelly_refusal(
                                    shares_1=q1, shares_2=q2, pe_1=pe1_w, pe_2=pe2_w,
                                    total_cost_usdc=tot_c, spread_sum=sp_sum_2b,
                                    steady_min_kelly_f=steady_kf_2b,
                                    spread_penalty_k=sp_pen_2b, spread_free_allowance=sp_free_2b,
                                    extra_edge_req=fk_pen_2b,
                                    max_cost_per_min_share=max_cost_per_min_sh_2b,
                                ) is not None:
                                    return
                            ev_p1_2b = q1 * p1_1_w + q2 * p1_2_w
                            ev_ps_2b = q1 * ps_1_w + q2 * ps_2_w
                            ev_min = ev_p1_2b if seb_pure_p1_2b else min(ev_ps_2b, ev_p1_2b)
                            min_ev_roi_2b = float(cfg_seb.get("min_pair_share_ev_roi_2b", 0.06))
                            min5_2b_ok = True
                            if bool(cfg_seb.get("min5_post_rounding_net_ev_filter", False)):
                                fric_2b_s = 0.001 if min(float(tick_2b_1 or 0.01), float(tick_2b_2 or 0.01)) <= 0.001 + 1e-9 else 0.0
                                min5_2b_ok = (
                                    seb_lane.min5_post_rounding_net_ev_2b_refusal(
                                        shares_1=q1,
                                        shares_2=q2,
                                        p1_1=p1_1_w,
                                        p1_2=p1_2_w,
                                        total_cost_usdc=tot_c,
                                        min_pair_share_ev_roi_2b=min_ev_roi_2b,
                                        recycle_friction_per_share=fric_2b_s,
                                    )
                                    is None
                                )
                            if min5_2b_ok and tot_c > 0 and ev_min >= tot_c * (1.0 + min_ev_roi_2b) - 1e-9 and (spend_seb + tot_c <= daily_cap_seb + 1e-9):
                                hit_2 = winner_k in (i1, i2)
                                win_sh = q1 if winner_k == i1 else (q2 if winner_k == i2 else 0.0)
                                win_tick_2 = tick_2b_1 if winner_k == i1 else (tick_2b_2 if winner_k == i2 else None)
                                rec_c = _rlc.recycle_friction_usdc(win_sh, win_tick_2, hit_2)
                                pnl_2 = round((win_sh - rec_c if hit_2 else 0.0) - tot_c, 4)
                                tr_2 = {
                                    "lane": "SEB_2B", "station": st, "day": day, "season": meta["season"],
                                    "cluster": cluster, "H": H, "entry_h": H, "entry_ev_h": ev_h,
                                    "sub": sub, "minute": loc_min, "tau": round(tau_val, 4),
                                    "regime": "TAKER_2B", "buckets": (i1, i2),
                                    "bucket": f"{b1_s}+{b2_s}", "hit": hit_2,
                                    "eff_price": round(walked_csum_2b, 4),
                                    "min_leg_px": round(min(float(l1["limit_price"]), float(l2["limit_price"])), 4),
                                    "p_exec": round(float(selected["p_exec"]), 4) if seb_pure_p1_2b else round(float(min(p1_sum_2b, ps_sum_2b)), 4),
                                    "shares": round(min(q1, q2), 2), "cost_net": round(tot_c, 4),
                                    "pnl_net": pnl_2, "drop60": round(d60_2b, 4), "exit_type": "HOLD",
                                }
                                trades_by_lane["SEB_2B"].append(tr_2)
                                seb_open_pos = tr_2
                                sc["seb_open_pos"] = tr_2
                                seb_rounds += 1
                                sc["seb_rounds"] = seb_rounds
                                seb_has_2b = True
                                sc["seb_has_2b"] = True
                                spend_seb += tot_c
                                used_depth[(H, sub, i1)] += c1
                                used_depth[(H, sub, i2)] += c2
                                used_now[i1] = used_depth[(H, sub, i1)]
                                used_now[i2] = used_depth[(H, sub, i2)]

            if seb_before_obs_b:
                _run_step_seb()
                _run_step_obs_b()
            else:
                _run_step_obs_b()
                _run_step_seb()

    all_trades = trades_by_lane["OBS_A"] + trades_by_lane["OBS_B"] + trades_by_lane["SEB_1B"] + trades_by_lane["SEB_2B"]
    return {"by_lane": trades_by_lane, "all": all_trades, "stats": dict(stats)}


def summarize(trades: Sequence[Mapping[str, Any]], days_list: Sequence[str]) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {"n": 0, "wr": 0.0, "cost": 0.0, "pnl": 0.0, "roi": 0.0, "sharpe": 0.0, "max_dd": 0.0, "avg_px": 0.0}
    w = sum(1 for t in trades if t["hit"])
    cost = sum(float(t["cost_net"]) for t in trades)
    pnl = sum(float(t["pnl_net"]) for t in trades)
    by_d = defaultdict(float)
    for t in trades:
        by_d[t["day"]] += float(t["pnl_net"])
    daily = [by_d.get(d, 0.0) for d in sorted(days_list)]
    mu = float(np.mean(daily))
    sd = float(np.std(daily, ddof=1)) if len(daily) > 1 else 0.0
    sharpe = (mu / sd * math.sqrt(365.0)) if sd > 1e-9 else 0.0
    eq = peak = max_dd = 0.0
    for v in daily:
        eq += v
        peak = max(peak, eq)
        max_dd = min(max_dd, eq - peak)
    avg_px = sum(float(t["eff_price"]) for t in trades) / n
    return {
        "n": n, "wr": round(w / n * 100.0, 1), "cost": round(cost, 2),
        "pnl": round(pnl, 2), "roi": round(pnl / cost * 100.0, 1) if cost > 0 else 0.0,
        "sharpe": round(sharpe, 2), "max_dd": round(max_dd, 2), "avg_px": round(avg_px * 100.0, 1),
    }


def compare_portfolio(base_trades: Sequence[Mapping[str, Any]], cand_trades: Sequence[Mapping[str, Any]], days_list: Sequence[str]) -> dict[str, Any]:
    b_map = {(t["lane"], t["day"], t["station"], t["bucket"]): t for t in base_trades}
    c_map = {(t["lane"], t["day"], t["station"], t["bucket"]): t for t in cand_trades}
    dropped = [b_map[k] for k in b_map if k not in c_map]
    added = [c_map[k] for k in c_map if k not in b_map]
    mw = [t for t in dropped if t["pnl_net"] > 0]
    al = [t for t in dropped if t["pnl_net"] <= 0]
    aw = [t for t in added if t["pnl_net"] > 0]
    ad_l = [t for t in added if t["pnl_net"] <= 0]
    bd = defaultdict(float); cd = defaultdict(float)
    for t in base_trades: bd[t["day"]] += float(t["pnl_net"])
    for t in cand_trades: cd[t["day"]] += float(t["pnl_net"])
    diffs = np.array([cd.get(d, 0.0) - bd.get(d, 0.0) for d in sorted(days_list)], float)
    rng = np.random.default_rng(20261217)
    boot = rng.choice(diffs, size=(4000, len(diffs)), replace=True).sum(axis=1)
    p_gt0 = float(np.mean(boot > 0.0) * 100.0)
    return {
        "boot_p_gt0": round(p_gt0, 1),
        "miskilled_w_n": len(mw), "miskilled_w_pnl": round(sum(t["pnl_net"] for t in mw), 2),
        "avoided_l_n": len(al), "avoided_l_pnl": round(sum(t["pnl_net"] for t in al), 2),
        "added_w_n": len(aw), "added_w_pnl": round(sum(t["pnl_net"] for t in aw), 2),
        "added_l_n": len(ad_l), "added_l_pnl": round(sum(t["pnl_net"] for t in ad_l), 2),
    }


def main() -> int:
    t0 = time.time()
    panel_path = _rlc.resolve_default_l2_panel_path(auto_rebuild=True)
    with panel_path.open("rb") as fh:
        panel = pickle.load(fh)
    print(f"[PANEL] Using SHA256-synced active panel: {panel_path} (ver={panel.get('artifact_version', 'v23')})", flush=True)
    excl_doc = json.loads(EXCL_PATH.read_text())
    barred = {r["station"] for r in excl_doc["excluded_stations"]}

    aut49 = sorted(panel["windows"]["AUTUMN_49D"])
    aut34 = sorted(panel["windows"]["AUTUMN_34D"])
    win11 = sorted(panel["windows"]["WINTER_11D"])
    oos45 = sorted(set(aut34) | set(win11))
    all60 = sorted(set(aut49) | set(win11))
    phys_cut, pool_cut = _rlc.resolve_panel_train_cutoffs(panel)
    oos45_tag = _rlc.classify_window_oos_status(oos45, physics_train_cutoff=phys_cut, pool_train_cutoff=pool_cut)
    print(f"[LOADED] Multi-Point Real L2 Panel: mp_books={len(panel['mp_books'])}, barred={sorted(barred)}, window_tag={oos45_tag} (pool_cutoff={pool_cut})")
    jcache = precompute_multipoint_states(panel)

    b_ent = {
        "use_entangled_b": True, "min_tau_b": 0.58, "near_peak_tau_b": 0.45, "near_peak_h2p_b": 1.5,
        "min_leg_ask_b": 0.15, "min_entangle_ratio_b": 0.20, "min_leg_prob_b": 0.12,
        "relax_b0_lock_b": True, "scan_all_adjacent_b": True, "allow_b_after_dead_a": True,
    }
    experiments = [
        ("00_LIVE_HEAD_BASE", {}),
        ("01_DECOUPLE_A_SEB", {"decouple_a_seb": True}),
        ("02_ZEROCLOCK_DECOUPLE_ENTB", {
            "pure_physical": True, "decouple_a_seb": True,
            "min_tau_pos_a": 0.12, "max_h2p_pos_a": 99.0, "min_tau_neg_a": 0.25,
            "tau_edge_k_a": 0.16, "tau_mature_a": 0.25, "min_ask_a": 0.05,
            **b_ent,
        }),
        ("P1_PHYS_PRIMARY_90RET", {
            "pure_physical": True, "decouple_a_seb": True,
            "min_tau_pos_a": 0.138, "max_h2p_pos_a": 5.4,
            "min_tau_neg_a": 0.30, "max_h2p_neg_a": 4.2,
            "tau_edge_k_a": 0.16, "tau_mature_a": 0.25, "min_ask_a": 0.05,
            **b_ent,
            "min_tau_seb": 0.16, "max_h2p_seb": 4.8,
            "tau_edge_k_seb": 0.18, "tau_anchor_seb": 0.30,
            "fk60_low_seb_k": 0.45,
        }),
        ("P1_PHYS_ASK08_90RET", {
            "pure_physical": True, "decouple_a_seb": True,
            "min_tau_pos_a": 0.138, "max_h2p_pos_a": 5.4,
            "min_tau_neg_a": 0.30, "max_h2p_neg_a": 4.2,
            "tau_edge_k_a": 0.16, "tau_mature_a": 0.25, "min_ask_a": 0.08,
            **b_ent,
            "min_tau_seb": 0.16, "max_h2p_seb": 4.8,
            "tau_edge_k_seb": 0.18, "tau_anchor_seb": 0.30,
            "fk60_low_seb_k": 0.45,
        }),
        ("P2_PHYS_STAGGER_TAU20_H45", {
            "pure_physical": True, "decouple_a_seb": True,
            "min_tau_pos_a": 0.138, "max_h2p_pos_a": 5.5, "min_tau_neg_a": 0.30,
            "tau_edge_k_a": 0.16, "tau_mature_a": 0.25, "min_ask_a": 0.08,
            **b_ent,
            "min_tau_seb": 0.20, "max_h2p_seb": 4.5,
            "tau_edge_k_seb": 0.18, "tau_anchor_seb": 0.32,
            "fk60_low_seb_k": 0.45,
        }),
        ("P3_PHYS_DEEPSTAGGER_TAU24", {
            "pure_physical": True, "decouple_a_seb": True,
            "min_tau_pos_a": 0.138, "max_h2p_pos_a": 5.5, "min_tau_neg_a": 0.30,
            "tau_edge_k_a": 0.16, "tau_mature_a": 0.25, "min_ask_a": 0.08,
            **b_ent,
            "min_tau_seb": 0.24, "max_h2p_seb": 4.2,
            "tau_edge_k_seb": 0.20, "tau_anchor_seb": 0.34,
            "fk60_low_seb_k": 0.50,
        }),
    ]

    results = {}
    base_45_n = None
    base_45_trades = None
    print(f"\n================ JOINT 4-SUB-LANE PORTFOLIO OPTIMIZATION (45d/60d [{oos45_tag}: pool_cutoff={pool_cut}] REAL MULTI-POINT L2) ================")
    hdr = f"{'Experiment':<30} | {'45d n(Ret%)':>12} {'WR%':>5} {'PnL($)':>8} {'ROI%':>6} {'Sh':>5} {'P>0':>5} {'DD($)':>7} | {'AUT34($/n)':>12} {'WIN11($/n)':>11} | {'A($/n)':>10} {'B($/n)':>10} {'SEB($/n)':>11} | {'Act45_45d($)'}"
    print(hdr)
    print("-" * len(hdr))

    for name, prm in experiments:
        sim = simulate_joint_portfolio(panel, all60, params=prm, joint_cache=jcache)
        all_t = sim["all"]
        t45 = [t for t in all_t if t["day"] in set(oos45)]
        t34 = [t for t in all_t if t["day"] in set(aut34)]
        t11 = [t for t in all_t if t["day"] in set(win11)]
        t45_act = [t for t in t45 if t["station"] not in barred]
        if base_45_n is None:
            base_45_n = len(t45)
            base_45_trades = list(t45)
        ret_pct = (len(t45) / base_45_n * 100.0) if base_45_n else 100.0
        cmp45 = compare_portfolio(base_45_trades or t45, t45, oos45)

        s60 = summarize(all_t, all60)
        s45 = summarize(t45, oos45)
        s34 = summarize(t34, aut34)
        s11 = summarize(t11, win11)
        s45_act = summarize(t45_act, oos45)

        sa = summarize([t for t in t45 if t["lane"] == "OBS_A"], oos45)
        sb = summarize([t for t in t45 if t["lane"] == "OBS_B"], oos45)
        ss = summarize([t for t in t45 if t["lane"] in ("SEB_1B", "SEB_2B")], oos45)

        by_cl = {}
        for cl in sorted(CLUSTERS_5.keys()):
            by_cl[cl] = summarize([t for t in t45 if t["cluster"] == cl], oos45)

        results[name] = {
            "params": prm, "oos45": s45, "aut34": s34, "win11": s11, "all60": s60,
            "act45_oos45": s45_act, "retention_45d_pct": round(ret_pct, 1),
            "cmp45": cmp45,
            "lanes_45d": {"OBS_A": sa, "OBS_B": sb, "SEB": ss},
            "clusters_45d": by_cl,
            "lanes_win11": {
                "OBS_A": summarize([t for t in t11 if t["lane"] == "OBS_A"], win11),
                "OBS_B": summarize([t for t in t11 if t["lane"] == "OBS_B"], win11),
                "SEB": summarize([t for t in t11 if t["lane"] in ("SEB_1B", "SEB_2B")], win11),
            },
        }
        print(
            f"{name:<30} | {s45['n']:>3} ({ret_pct:>5.1f}%) {s45['wr']:>5.1f} {s45['pnl']:>+8.2f} {s45['roi']:>+5.1f}% {s45['sharpe']:>+5.2f} {cmp45['boot_p_gt0']:>4.1f}% {s45['max_dd']:>+7.2f} | "
            f"{s34['pnl']:>+6.1f}/{s34['n']:<3d}  {s11['pnl']:>+6.1f}/{s11['n']:<2d}  | "
            f"{sa['pnl']:>+5.1f}/{sa['n']:<3d} {sb['pnl']:>+5.1f}/{sb['n']:<2d}  {ss['pnl']:>+6.1f}/{ss['n']:<3d} | "
            f"{s45_act['pnl']:>+7.2f} ({s45_act['roi']:>+5.1f}%)",
            flush=True,
        )

    OUT_JSON.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"\n[DONE] Saved full joint portfolio report to {OUT_JSON} in {time.time()-t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
