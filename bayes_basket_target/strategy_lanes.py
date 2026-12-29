"""Active strategy-lane switches and per-lane settings.

User ruling 2026-12-02 (「只保留：实况偏移线车道，去掉清理其他车道」;
保留 0.999 回收与 basket 停买单内核):

* ``obs_vs_fc_shift`` -- 实况偏移线 (active entry lane, Sub-lane A + B).
* ``certain_win_recycle`` -- 0.999 回收 (active exit/recycle lane for won legs).
* ``basket`` -- core basket compile path kept paused (``enabled: false``) so
  P0/P1 production compilation continues without sending basket BUYs.

All other standalone entry/exit lanes (tiebreak, p1_tail, p1_consensus,
proper_bet, tail_short, copy_follow, pair_maker, fade_p0, consensus_noon,
mos_v3_maker, mis_bought_leg_exit) were retired and removed on 2026-12-02.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SCHEMA = "basket_strategy_lanes_v1"
ENV_VAR = "PM_STRATEGY_LANES_PATH"
DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "trading" / "strategy_lanes_v1.json"
ACTIVE_POINTER_PATH = Path(__file__).resolve().parents[1] / "config" / "trading" / "strategy_lanes_active_pointer.json"
_SEB_V2_BOOL_FLAGS: tuple[str, ...] = (
    "mode_inversion_1b_veto_to_2b",
    "mode_inversion_1b_bayes_kelly_bypass",
    "min5_post_rounding_net_ev_filter",
    "enable_zero_magic_2b_v_bracket",
)

KNOWN_STAGES: tuple[str, ...] = ("P0", "P1")

LANE_BASKET = "basket"
LANE_CERTAIN_WIN_RECYCLE = "certain_win_recycle"
LANE_OBS_VS_FC_SHIFT = "obs_vs_fc_shift"
LANE_SEB_EDGE_STOP = "seb_edge_stop"
LANE_TAIL_OVERPRICED_NO = "tail_overpriced_no"

KNOWN_LANES: tuple[str, ...] = (
    LANE_BASKET,
    LANE_CERTAIN_WIN_RECYCLE,
    LANE_OBS_VS_FC_SHIFT,
    LANE_SEB_EDGE_STOP,
    LANE_TAIL_OVERPRICED_NO,
)

BENCHMARK_CLUSTER_WALLETS: tuple[str, ...] = (
    "0x8fbd7cf5f806f563080864694415829f7229a959",
    "0x6fdd2bda5c031d551f588f176535f061a29a0b07",
    "0x5bae7577f470244ce8e678d20693eee2b8ffed25",
    "0x30200b893530920f253846199a153e6ac725df2b",
    "0x0e0e8174e213ff2c2ccb30c5652a7b7d77c72d75",
    "0x7076cb961e87bd22199445d02fe22973510cd0d9",
    "0x7d640ebd20cf136bee351100438bba44ca2e07f8",
    "0xf4d89f7e8c2fc8d2303e0f6b63cdff37fe304c91",
)

#: 实况偏移线 (user rulings 2026-12-01): off in defaults so a missing file
#: never starts spending on a new lane; switched on in strategy_lanes_v1.json.
OBS_VS_FC_SHIFT_DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": False,
    "rule": "obs_vs_fc_v10_ab_complementary_yes_taker_v1",
    "stake_usdc": 1.0,
    "stake_usdc_a": None,
    "stake_usdc_b": None,
    "enable_sub_lane_a": True,
    "enable_sub_lane_b": True,
    "enable_sub_lane_c": False,
    "entry_local_hours_a": [8, 9, 10, 11, 12, 13, 14, 15],
    "min_tau_pos_a": 0.35,
    "min_tau_neg_a": 0.35,
    "max_tau_a": 0.50,
    "entry_local_hours_b": [9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20],
    "min_tau_b": 0.45,
    "require_zone_zero_b": False,
    "use_entangled_pair_b": True,
    "use_pure_p1_b": True,
    "max_upper_tail_prob_b": 0.15,
    "forbid_cold_underdog_b": True,
    "allow_b_after_dead_a": True,
    "entry_local_hours_c": [],
    "allowed_units_a": ["C"],
    "live_zones_a": [-2, -1, 1, 2],
    "require_lower_bound_locked_b": True,
    "max_bypassed_b0_mass_b": 0.22,
    "require_current_evidence_hour": True,
    "record_zone_zero_control": True,
    "baseline_a": "p0_mu_bucket",
    "min_ask_a": 0.05,
    "max_ask_a": 0.76,
    "logit_market_prior_lambda_a": 0.0,
    "enable_p0_variance_precision_ratio_a": False,
    "p0_variance_cap_at_bucket_width_a": False,
    "forbid_open_tail_bucket_a": False,
    "cold_upper_cushion_sigma_k_a": 0.0,
    "max_spread_a": 0.10,
    "spread_penalty_frac_a": 0.50,
    "spread_penalty_free_a": 0.0,
    "min_ask_depth_usdc_a": 2.0,
    "max_leg_notional_usdc_a": 2.75,
    "taker_require_min_order_shares_a": False,
    "min_abs_obs_vs_p0_b_a": 0.0,
    "forbid_mkt_mode_a": False,
    "require_non_negative_seb_edge_a": True,
    "use_calibrated_seb_shift_a": True,
    "min_seb_shift_lead_a": 0.0,
    "min_kelly_f_a": 0.15,
    "min_seb_edge_a": 0.0,
    "min_kelly_f_b": 0.25,
    "min_seb_pair_edge_b": 0.04,
    "dedup_mode": "decouple_a_yield_b",
    "kelly_sizing_enabled": False,
    "max_observation_age_seconds": 3420.0,
    "require_sky_agreement_a": False,
    "require_wind_agreement_a": True,
    "wind_oppose_tolerance_c": 0.0,
    "require_consistent_sat_mode_a": True,
    "require_consistent_sat_mode_bc": True,
    "enable_persistence_gate_a": False,
    "once_per_evidence_hour_a": True,
    "block_positive_zones_at_hours_a": [],
    "afternoon_max_pair_cost": 0.86,
    "max_pair_spread_sum_b": 0.24,
    "max_leg_spread_b": 0.10,
    "afternoon_min_leg_ask": 0.15,
    "afternoon_min_leg_depth_usdc": 2.0,
    "afternoon_max_leg_notional_usdc": 4.5,
    "afternoon_max_pair_notional_usdc": 5.5,
    "walk_ticks": 1,
    "walk_ticks_b": 1,
    "max_attempts_per_bucket": 3,
    "max_orders_per_bucket": 8,
    "unsent_retry_seconds": 300.0,
    "fok_retry_seconds": 5.0,
    "max_daily_cost_usdc": 60.0,
    "taker_fee_rate": 0.0,
    "send_book_fresh_seconds": 60.0,
    "live_ws_book": True,
    "lookback_days": 1,
}

#: SEB-BSM x P1 众数体制混合执行线 (user ruling 2026-12-06 v2 upgrade):
#: off in defaults so a missing file never starts spending; switched on in
#: strategy_lanes_v1.json.
SEB_EDGE_STOP_DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": False,
    "rule": "seb_bsm_p1_mode_hybrid_v3",
    "stake_usdc": 2.0,
    "pair_stake_usdc": 3.0,
    "entry_local_hours": [9, 10, 11, 12, 13, 14, 15, 16, 17, 18],
    "min_entry_tau": 0.30,
    "max_entry_hours_to_peak": 0.0,
    "enable_morning_solar_tau_gate": False,
    "stop_local_hours": [10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21],
    "max_evidence_lag_hours": 0,
    "stop_max_evidence_lag_hours": 1,
    "max_model_age_seconds": 1800.0,
    "max_observation_age_seconds": 2100.0,
    "enable_subint_quantization": True,
    "max_stop_spread": 0.05,
    "min_p_exec_mode": 0.0,
    "comode_max_gap": 0.0,
    "min_model_confirm_edge": 0.04,
    "disagree_penalty_k": 0.0,
    "brake_mode": "p1_entropy_brake",
    "brake_entropy_c": 0.055,
    "falling_knife_low_px_k": 0.35,
    "steady_min_kelly_f": 0.28,
    "spread_penalty_k": 0.35,
    "spread_free_allowance": 0.04,
    "min_ask": 0.18,
    "max_ask": 0.76,
    "max_spread": 0.10,
    "require_bayes_product_dominance_1b": True,
    "mode_inversion_1b_veto_to_2b": False,
    "mode_inversion_1b_bayes_kelly_bypass": False,
    "min5_post_rounding_net_ev_filter": False,
    "enable_zero_magic_2b_v_bracket": False,
    "min_ask_depth_usdc": 1.50,
    "max_leg_notional_usdc": 3.85,
    "enable_2b_cover": True,
    "min_hour_2b": 0,
    "min_tau_2b": 0.45,
    "pair_min_leg_ask": 0.04,
    "logit_market_prior_lambda_2b": 0.0,
    "min_pair_p_exec": 0.72,
    "min_leg_p_exec_2b": 0.18,
    "max_pair_cost_2b": 0.85,
    "min_pair_cost_2b": 0.35,
    "max_pair_spread_sum_2b": 0.24,
    "max_pair_notional_usdc": 4.5,
    "min_pair_share_ev_roi_2b": 0.06,
    "enable_maker_wide": False,
    "dedup_mode": "none",
    "kelly_sizing_enabled": False,
    "require_consistent_sat_mode": False,
    "enable_stop_loss": True,
    "stop_policy": "p1_bid_net",
    "stop_min_bid": 0.02,
    "stop_walk_ticks": 1,
    "stop_min_bid_depth_shares": 1.0,
    "stop_require_newer_evidence_hour": True,
    "enable_overpriced_tp": False,
    "max_entries_per_station_day": 2,
    "walk_ticks": 1,
    "max_attempts_per_bucket": 3,
    "max_orders_per_bucket": 8,
    "max_stop_attempts_per_leg": 4,
    "unsent_retry_seconds": 180.0,
    "fok_retry_seconds": 5.0,
    "max_daily_cost_usdc": 60.0,
    "taker_fee_rate": 0.0,
    "send_book_fresh_seconds": 60.0,
    "live_ws_book": True,
    "lookback_days": 1,
}

#: 双模极低概率远端错价桶买 NO 线 (user ruling 2026-12-11: 立项推荐档 A，默认关闭实盘):
#: off in defaults AND shipped disabled in strategy_lanes_v1.json until operator switches it on.
TAIL_OVERPRICED_NO_DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": False,
    "rule": "tail_overpriced_no_tier_a_v1",
    "selection_mode": "legacy_v1",
    "stake_usdc": 6.0,
    "max_leg_notional_usdc": 6.0,
    "entry_local_hours": [10, 11, 12, 13, 14, 15, 16, 17],
    "min_entry_tau": 0.25,
    "max_evidence_lag_hours": 0,
    "max_model_age_seconds": 1800.0,
    "max_observation_age_seconds": 3420.0,
    "enable_subint_quantization": True,
    "brake_entropy_c": 0.025,
    "steady_min_kelly_f": 0.28,
    "max_yes_prob_kelly_mult": 0.5,
    "spread_penalty_k": 0.35,
    "spread_free_allowance": 0.04,
    "falling_knife_k": 0.35,
    "max_no_ask": 0.85,
    "max_model_prob": 0.10,
    "min_yes_bid": 0.18,
    "max_yes_bid": 0.85,
    "max_spread": 0.12,
    "min_no_edge": 0.06,
    "min_bid_depth_shares": 5.0,
    "min_no_depth_usdc": 2.0,
    "kelly_sizing_enabled": True,
    "kelly_bankroll_usdc": 100.0,
    "kelly_fraction": 0.25,
    "kelly_min_stake_usdc": 2.5,
    "kelly_max_leg_notional_usdc": 6.0,
    "forbid_own_yes_same_bucket": True,
    "station_day_complement": False,
    "yes_retry_yield_seconds": 360.0,
    "forbid_upper_open_bucket": False,
    "forbid_mkt_mode": False,
    "use_bayes_posterior_max": False,
    "use_dual_pseb": True,
    "warm_side_guard": "none",
    "max_live_filled_orders_cap": 0,
    "canary_started_at_utc": None,
    "require_consistent_sat_mode": False,
    "max_entries_per_station_day": 1,
    "walk_ticks": 1,
    "max_attempts_per_bucket": 3,
    "max_orders_per_bucket": 6,
    "unsent_retry_seconds": 180.0,
    "fok_retry_seconds": 5.0,
    "max_daily_cost_usdc": 60.0,
    "taker_fee_rate": 0.0,
    "send_book_fresh_seconds": 60.0,
    "live_ws_book": True,
    "lookback_days": 1,
}

STAKE_DIALS: dict[str, dict[str, Any]] = {
    LANE_OBS_VS_FC_SHIFT: {"lane": LANE_OBS_VS_FC_SHIFT, "field": "stake_usdc", "bounds": (1.0, 100.0), "step": 1.0},
    "obs_vs_fc_shift_a": {"lane": LANE_OBS_VS_FC_SHIFT, "field": "stake_usdc_a", "bounds": (1.0, 100.0), "step": 1.0},
    "obs_vs_fc_shift_b": {"lane": LANE_OBS_VS_FC_SHIFT, "field": "stake_usdc_b", "bounds": (2.0, 100.0), "step": 1.0},
    LANE_SEB_EDGE_STOP: {"lane": LANE_SEB_EDGE_STOP, "field": "stake_usdc", "bounds": (3.0, 100.0), "step": 1.0},
    LANE_TAIL_OVERPRICED_NO: {"lane": LANE_TAIL_OVERPRICED_NO, "field": "stake_usdc", "bounds": (3.0, 100.0), "step": 1.0},
}

DAILY_COST_DIALS: dict[str, dict[str, Any]] = {
    LANE_OBS_VS_FC_SHIFT: {"bounds": (10.0, 10000.0), "step": 10.0},
    LANE_SEB_EDGE_STOP: {"bounds": (10.0, 10000.0), "step": 10.0},
    LANE_TAIL_OVERPRICED_NO: {"bounds": (10.0, 10000.0), "step": 10.0},
}

DEFAULT_LANES: dict[str, dict[str, Any]] = {
    LANE_BASKET: {"enabled": False},
    LANE_CERTAIN_WIN_RECYCLE: {"enabled": True},
    LANE_OBS_VS_FC_SHIFT: dict(OBS_VS_FC_SHIFT_DEFAULT_SETTINGS),
    LANE_SEB_EDGE_STOP: dict(SEB_EDGE_STOP_DEFAULT_SETTINGS),
    LANE_TAIL_OVERPRICED_NO: dict(TAIL_OVERPRICED_NO_DEFAULT_SETTINGS),
}


def _resolve_active_pointer_path() -> Path | None:
    """Resolve co-existing ``strategy_lanes_active_pointer.json`` if present and valid."""
    try:
        if not ACTIVE_POINTER_PATH.is_file():
            return None
        doc = json.loads(ACTIVE_POINTER_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    raw = str(doc.get("config_path") or "").strip()
    if not raw:
        return None
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = ACTIVE_POINTER_PATH.parents[2] / candidate
    return candidate if candidate.is_file() else None


def config_path(path: Path | str | None = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.environ.get(ENV_VAR, "").strip()
    if override:
        return Path(override)
    pointed = _resolve_active_pointer_path()
    return pointed if pointed is not None else DEFAULT_PATH


def load_strategy_lanes(path: Path | str | None = None) -> dict[str, Any]:
    """The lane table, read fresh: file, defaults, or unreadable (every lane paused)."""

    target = config_path(path)
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {
            "schema": SCHEMA,
            "source": "defaults",
            "path": str(target),
            "lanes": {name: dict(value) for name, value in DEFAULT_LANES.items()},
        }
    except OSError as exc:
        return _unreadable(target, f"{type(exc).__name__}:{exc}")
    try:
        document = json.loads(raw)
    except ValueError as exc:
        return _unreadable(target, f"json:{exc}")
    if not isinstance(document, dict) or not isinstance(document.get("lanes"), dict):
        return _unreadable(target, "lanes_missing")
    lanes: dict[str, dict[str, Any]] = {}
    for name in KNOWN_LANES:
        declared = document["lanes"].get(name)
        merged = dict(DEFAULT_LANES[name])
        if isinstance(declared, dict):
            merged.update(declared)
        elif declared is not None:
            return _unreadable(target, f"lane_not_a_table:{name}")
        if name == LANE_SEB_EDGE_STOP:
            for flag in _SEB_V2_BOOL_FLAGS:
                if not isinstance(merged.get(flag), bool):
                    return _unreadable(target, f"lane_bool_invalid:{name}.{flag}")
        lanes[name] = merged
    return {
        "schema": SCHEMA,
        "source": "file",
        "path": str(target),
        "updated_at_utc": document.get("updated_at_utc"),
        "lanes": lanes,
    }


def _unreadable(target: Path, reason: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "source": "unreadable",
        "reason": reason,
        "path": str(target),
        "lanes": {
            name: {**dict(DEFAULT_LANES[name]), "enabled": False}
            for name in KNOWN_LANES
        },
    }


def lane_settings(name: str, path: Path | str | None = None) -> dict[str, Any]:
    lane = str(name or "").strip()
    if lane not in KNOWN_LANES:
        raise ValueError(f"strategy_lane_unknown:{lane}")
    return dict(load_strategy_lanes(path)["lanes"][lane])


def lane_enabled(name: str, path: Path | str | None = None) -> bool:
    """Whether the operator has this lane switched on.  Only ``True`` is on."""

    return lane_settings(name, path).get("enabled") is True


LANES_WITHOUT_MARKET_BOOKS = frozenset({LANE_CERTAIN_WIN_RECYCLE})


def book_reading_lane_enabled(path: Path | str | None = None) -> bool:
    """Whether any operator-enabled lane reads market_ws's subscribed books."""

    return any(
        settings.get("enabled") is True
        for name, settings in load_strategy_lanes(path)["lanes"].items()
        if name not in LANES_WITHOUT_MARKET_BOOKS
    )


def opening_stages(settings: Mapping[str, Any]) -> frozenset[str]:
    declared = settings.get("opening_stages")
    if not isinstance(declared, (list, tuple)):
        raise ValueError(f"opening_stages_not_a_list:{declared!r}")
    stages = frozenset(str(stage).strip().upper() for stage in declared)
    unknown = sorted(stages - set(KNOWN_STAGES))
    if unknown:
        raise ValueError(f"opening_stages_unknown:{','.join(unknown)}")
    return stages


def validate_lane_stake(lane: str, value: Any) -> float:
    """A stake a dialled lane may be set to: finite, inside its bounds, to the cent."""

    name = str(lane or "").strip()
    if name not in STAKE_DIALS:
        raise ValueError(f"stake_dial_unknown:{name}")
    try:
        stake = round(float(value), 2)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name}_stake_not_a_number") from exc
    if not math.isfinite(stake):
        raise ValueError(f"{name}_stake_not_finite")
    low, high = STAKE_DIALS[name]["bounds"]
    if not (low <= stake <= high):
        raise ValueError(f"{name}_stake_out_of_bounds:{low}..{high}")
    return stake


def validate_lane_daily_cost(lane: str, value: Any) -> float:
    """A daily cost cap a dialled lane may be set to: finite, inside bounds, step-aligned."""

    name = str(lane or "").strip()
    if name not in DAILY_COST_DIALS:
        raise ValueError(f"daily_cost_dial_unknown:{name}")
    try:
        cap = round(float(value), 2)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name}_daily_cost_not_a_number") from exc
    if not math.isfinite(cap):
        raise ValueError(f"{name}_daily_cost_not_finite")
    dial = DAILY_COST_DIALS[name]
    low, high = dial["bounds"]
    if not (low <= cap <= high):
        raise ValueError(f"{name}_daily_cost_out_of_bounds:{low}..{high}")
    step = float(dial.get("step") or 10.0)
    if step > 0 and abs((cap / step) - round(cap / step)) > 1e-6:
        raise ValueError(f"{name}_daily_cost_not_a_multiple_of_{step:g}")
    return cap


DEFAULT_VENUE_MIN_TICK_PRICE = 0.01


def p0_intraday_variance_precision_ratio(
    p0_var_c2: float | None,
    sigma_fut_c: float | None,
    *,
    bucket_width_c: float | None = None,
    cap_at_bucket_width: bool = False,
) -> float:
    """0-DOF Gaussian Fisher-information precision ratio.

    - Legacy ``I-1a`` (``cap_at_bucket_width=False``): ``min(1.0, Var_disc(P0) / sigma_fut^2)``.
    - Upgraded ``I-1b`` (``cap_at_bucket_width=True`` with ``bucket_width_c = w > 0``):
      adds Sheppard's exact uniform within-bucket variance ``w^2 / 12`` so ultra-sharp ``P0`` days
      are not under-counted by discrete binning, and caps the numerator at a single settlement
      bucket width squared ``w^2`` (``min(1.0, min(Var_disc(P0) + w^2/12, w^2) / sigma_fut^2)``)
      so chaotic frontal-split ``P0`` days still shrink single-bucket certainty when ``sigma_fut > w``.
    """
    if p0_var_c2 is None or sigma_fut_c is None:
        return 1.0
    v0 = float(p0_var_c2)
    sf = float(sigma_fut_c)
    if not (math.isfinite(v0) and math.isfinite(sf)) or sf <= 1e-6:
        return 1.0
    if cap_at_bucket_width and bucket_width_c is not None:
        bw = float(bucket_width_c)
        if math.isfinite(bw) and bw > 1e-6:
            v_cont = max(0.0, v0) + (bw * bw) / 12.0
            eff_num = min(v_cont, bw * bw)
            vf = sf * sf
            if vf <= eff_num:
                return 1.0
            return round(min(1.0, eff_num / vf), 6)
    if v0 <= 1e-6:
        return 1.0
    vf = sf * sf
    if vf <= v0:
        return 1.0
    return round(min(1.0, v0 / vf), 6)


def shrink_prob_logit_market_prior(
    p_raw: float | None,
    *,
    ask: float | None,
    bid: float | None,
    tick_size: float | None = DEFAULT_VENUE_MIN_TICK_PRICE,
    mkt_lambda: float | None = 0.0,
) -> float:
    """Continuous zero-anchor Bayesian log-odds shrinkage toward market midpoint:
    ``logit(p_eff) = (1 - mkt_lambda) * logit(p_raw) + mkt_lambda * logit(mid)``.

    Returns ``float(p_raw)`` unchanged when ``mkt_lambda <= 0`` or quotes are absent.
    """
    if p_raw is None:
        return 0.0
    p_f = float(p_raw)
    if not math.isfinite(p_f) or p_f <= 0.0:
        return 0.0
    if mkt_lambda is None:
        return p_f
    lam = float(mkt_lambda)
    if not math.isfinite(lam) or lam <= 0.0:
        return p_f
    if ask is None:
        return p_f
    a_f = float(ask)
    if not (math.isfinite(a_f) and 0.0 < a_f < 1.0):
        return p_f
    lam = min(1.0, lam)
    tk = (
        float(tick_size)
        if (tick_size is not None and math.isfinite(float(tick_size)) and float(tick_size) > 0.0)
        else DEFAULT_VENUE_MIN_TICK_PRICE
    )
    b_floor = 0.5 * tk
    a_v = max(1e-4, min(1.0 - 1e-4, a_f))
    b_f = float(bid) if (bid is not None and math.isfinite(float(bid)) and float(bid) > 0.0) else b_floor
    b_v = max(b_floor, min(a_v, b_f))
    mid_v = max(b_floor, min(1.0 - b_floor, 0.5 * (a_v + b_v)))

    p_c = max(1e-6, min(1.0 - 1e-6, p_f))
    lp = (1.0 - lam) * math.log(p_c / (1.0 - p_c)) + lam * math.log(mid_v / (1.0 - mid_v))
    if lp >= 0.0:
        z = math.exp(-min(lp, 60.0))
        out = 1.0 / (1.0 + z)
    else:
        z = math.exp(max(lp, -60.0))
        out = z / (1.0 + z)
    return round(out, 6)


def _venue_min_leg_notional_usdc(
    price: float,
    *,
    walk_ticks: int = 0,
    min_shares: float = 5.0,
) -> float:
    """Minimum Polymarket-legal single-leg notional (share floor & $1.00 marketable floor),
    evaluated at both ``price`` and ``min(0.99, price + 0.01 * walk_ticks)`` so FOK
    1-tick walk headroom never trips ``above_leg_notional_cap``."""
    p0 = min(0.99, max(0.01, float(price)))
    wt = max(0, int(walk_ticks))
    m_sh = max(0.0, float(min_shares))
    cands = [p0]
    if wt > 0:
        cands.append(min(0.99, round(p0 + 0.01 * wt, 6)))
    worst = 0.0
    for px in cands:
        min_sh = max(m_sh, float(math.ceil(1.0 / px - 1e-12)))
        worst = max(worst, min_sh * px)
    return round(math.ceil(worst * 100.0 - 1e-9) / 100.0, 2)


def resolve_kelly_leg_sizing(
    *,
    eff_edge: float | None,
    price: float | None,
    cfg: Mapping[str, Any],
    fallback_stake: float,
    fallback_max_leg_notional: float,
    min_shares: float = 5.0,
) -> tuple[float, float]:
    """Compute ``(target_stake_usdc, hard_max_leg_notional_usdc)`` using fractional Kelly when enabled.

    When ``kelly_sizing_enabled`` is False (default in fallback settings), preserves the exact
    ``(fallback_stake, fallback_max_leg_notional)`` behavior. When enabled, binds the Kelly
    target stake directly to the lane's user-configured stake dial (``fallback_stake``),
    applying binary-option fractional Kelly ``bankroll * kelly_fraction * max(0, eff_edge) / max(0.15, 1 - price)``
    clamped strictly to ``[min(dial_cap, kelly_min_stake_usdc), dial_cap]``.

    To prevent Polymarket's 5-share / ``$1.00`` venue minimum order floor from silently blocking
    legal high-price legs (e.g. ``LOCK_CAP`` at ``ask >= 0.61`` with ``stake=3.0U`` or ``OBS_A``
    at ``ask >= 0.21`` with ``stake=1.0U``), ``hard_cap`` is lifted *only* to the exact minimum
    legal venue notional required at ``price`` (including ``walk_ticks`` headroom), and is
    strictly bounded above by ``max(dial_cap, fallback_max_leg_notional)`` so scope price/notional
    ceilings (e.g. ``3.90U / 4.50U / 2.75U``) are never exceeded.
    """
    if not bool(cfg.get("kelly_sizing_enabled", False)):
        return float(fallback_stake), float(fallback_max_leg_notional)
    try:
        bankroll = max(0.0, float(cfg.get("kelly_bankroll_usdc", 100.0)))
        frac = max(0.0, float(cfg.get("kelly_fraction", 0.25)))
        dial_cap = float(fallback_stake)
        if not (math.isfinite(dial_cap) and dial_cap > 0.0):
            dial_cap = float(cfg.get("kelly_max_leg_notional_usdc", 6.0))
        dial_cap = max(1.0, dial_cap)
        fb_max = float(fallback_max_leg_notional)
        scope_ceiling = max(dial_cap, fb_max) if (math.isfinite(fb_max) and fb_max > 0.0) else dial_cap
        min_stake = min(dial_cap, max(1.0, float(cfg.get("kelly_min_stake_usdc", 2.5))))
        walk_ticks = max(0, int(cfg.get("walk_ticks", 0) or 0))
    except (TypeError, ValueError):
        return float(fallback_stake), float(fallback_max_leg_notional)
    if not (math.isfinite(bankroll) and math.isfinite(frac) and math.isfinite(min_stake) and math.isfinite(dial_cap)):
        return float(fallback_stake), float(fallback_max_leg_notional)

    p_val: float | None = None
    if price is not None:
        try:
            cand_p = float(price)
            if math.isfinite(cand_p):
                p_val = cand_p
        except (TypeError, ValueError):
            p_val = None

    hard_cap = dial_cap
    if p_val is not None:
        venue_floor = _venue_min_leg_notional_usdc(
            p_val,
            walk_ticks=walk_ticks,
            min_shares=min_shares,
        )
        if venue_floor > dial_cap:
            hard_cap = min(scope_ceiling, venue_floor)

    if eff_edge is None or p_val is None:
        return round(min(dial_cap, max(min_stake, float(fallback_stake))), 2), round(hard_cap, 2)
    try:
        e_val = float(eff_edge)
    except (TypeError, ValueError):
        return round(min(dial_cap, max(min_stake, float(fallback_stake))), 2), round(hard_cap, 2)
    if not math.isfinite(e_val):
        return round(min(dial_cap, max(min_stake, float(fallback_stake))), 2), round(hard_cap, 2)
    p_clamped = min(0.99, max(0.01, p_val))
    raw = bankroll * frac * max(0.0, e_val) / max(0.15, 1.0 - p_clamped)
    target = round(min(dial_cap, max(min_stake, raw)), 2)
    return target, round(hard_cap, 2)


__all__ = [
    "ACTIVE_POINTER_PATH",
    "BENCHMARK_CLUSTER_WALLETS",
    "DAILY_COST_DIALS",
    "DEFAULT_LANES",
    "DEFAULT_PATH",
    "DEFAULT_VENUE_MIN_TICK_PRICE",
    "ENV_VAR",
    "KNOWN_LANES",
    "KNOWN_STAGES",
    "LANE_BASKET",
    "LANE_CERTAIN_WIN_RECYCLE",
    "LANE_OBS_VS_FC_SHIFT",
    "LANE_SEB_EDGE_STOP",
    "LANE_TAIL_OVERPRICED_NO",
    "LANES_WITHOUT_MARKET_BOOKS",
    "OBS_VS_FC_SHIFT_DEFAULT_SETTINGS",
    "SEB_EDGE_STOP_DEFAULT_SETTINGS",
    "TAIL_OVERPRICED_NO_DEFAULT_SETTINGS",
    "SCHEMA",
    "STAKE_DIALS",
    "book_reading_lane_enabled",
    "config_path",
    "lane_enabled",
    "lane_settings",
    "load_strategy_lanes",
    "opening_stages",
    "p0_intraday_variance_precision_ratio",
    "resolve_kelly_leg_sizing",
    "shrink_prob_logit_market_prior",
    "validate_lane_daily_cost",
    "validate_lane_stake",
]
