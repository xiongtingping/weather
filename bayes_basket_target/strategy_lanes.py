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
    "min_tau_pos_a": 0.12,
    "min_tau_neg_a": 0.30,
    "max_tau_a": 0.50,
    "max_h2p_pos_a": None,
    "max_h2p_neg_a": None,
    "tau_edge_k_a": 0.0,
    "tau_mature_a": 0.25,
    "entry_local_hours_b": [12, 13, 14, 15, 16, 17, 18],
    "min_tau_b": 0.60,
    "near_peak_tau_b": 0.45,
    "near_peak_h2p_b": None,
    "use_entangled_pair_b": False,
    "min_entangle_ratio_b": 0.20,
    "min_leg_prob_b": 0.12,
    "max_bypassed_b0_mass_b": 0.22,
    "max_upper_tail_prob_b": None,
    "forbid_cold_underdog_b": False,
    "allow_b_after_dead_a": False,
    "entry_local_hours_c": [],
    "allowed_units_a": ["C"],
    "live_zones_a": [-2, -1, 1, 2],
    "live_zones_b": [0],
    "require_lower_bound_locked_b": True,
    "require_current_evidence_hour": True,
    "record_zone_zero_control": True,
    "baseline_a": "p0_mu_bucket",
    "threshold_mode_a": "sigma_fut_v1",
    "sigma_buffer_mod_a": 0.15,
    "sigma_buffer_heavy_neg_a": 0.55,
    "sigma_tilde_clip_a": [0.55, 1.60],
    "heavy_neg_threshold_a": -2.05,
    "mod_neg_threshold_a": -0.60,
    "mod_pos_threshold_a": 0.85,
    "heavy_pos_threshold_a": 1.85,
    "heavy_neg_threshold": -1.60,
    "mod_neg_threshold": -0.55,
    "mod_pos_threshold": 0.85,
    "heavy_pos_threshold": 1.50,
    "min_ask_a": 0.05,
    "max_ask_a": 0.55,
    "max_spread_a": 0.10,
    "min_ask_depth_usdc_a": 2.0,
    "max_leg_notional_usdc_a": 2.75,
    "min_abs_obs_vs_p0_b_a": 0.0,
    "forbid_mkt_mode_a": False,
    "require_non_negative_seb_edge_a": True,
    "use_calibrated_seb_shift_a": True,
    "min_seb_shift_lead_a": 0.05,
    "min_seb_edge_10h_a": 0.11,
    "min_seb_edge_a": 0.09,
    "min_seb_pair_edge_b": 0.04,
    "dedup_mode": "residual_station_day",
    "kelly_sizing_enabled": False,
    "kelly_bankroll_usdc": 100.0,
    "kelly_fraction": 0.25,
    "kelly_min_stake_usdc": 2.5,
    "kelly_max_leg_notional_usdc": 6.0,
    "max_observation_age_seconds": 3420.0,
    "require_sky_agreement_a": True,
    "sky_oppose_tolerance_c": 0.02,
    "require_wind_agreement_a": True,
    "wind_oppose_tolerance_c": 0.0,
    "require_consistent_sat_mode_a": True,
    "require_consistent_sat_mode_bc": True,
    "enable_persistence_gate_a": False,
    "min_prev_aligned_s_10h_a": 0.40,
    "min_prev_aligned_s_a": 0.20,
    "once_per_evidence_hour_a": True,
    "block_positive_zones_at_hours_a": [],
    "afternoon_max_pair_cost": 0.86,
    "afternoon_min_leg_ask": 0.03,
    "afternoon_min_leg_depth_usdc": 2.0,
    "afternoon_max_leg_notional_usdc": 4.5,
    "afternoon_max_pair_notional_usdc": 5.5,
    "postpeak_min_cooling_c": 0.4,
    "postpeak_cancel_cooling_below_c": 0.2,
    "postpeak_max_signal_s_c": 0.35,
    "postpeak_min_solar_noon_alt_deg_c": 20.0,
    "postpeak_min_ask_c": 0.40,
    "postpeak_max_taker_ask_c": 0.75,
    "postpeak_min_ask_depth_usdc_c": 3.0,
    "postpeak_max_leg_notional_usdc_c": 4.0,
    "postpeak_enable_maker_c": False,
    "postpeak_min_maker_bid_c": 0.45,
    "postpeak_max_maker_bid_c": 0.72,
    "postpeak_min_maker_spread_c": 0.03,
    "postpeak_maker_gtd_seconds_c": 900,
    "postpeak_max_attempts_c": 12,
    "postpeak_max_orders_c": 16,
    "walk_ticks": 1,
    "walk_ticks_b": 1,
    "walk_ticks_c": 0,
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
    "min_entry_tau": 0.0,
    "max_entry_hours_to_peak": 6.0,
    "enable_morning_solar_tau_gate": False,
    "stop_local_hours": [10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21],
    "max_evidence_lag_hours": 0,
    "stop_max_evidence_lag_hours": 1,
    "max_model_age_seconds": 1800.0,
    "max_observation_age_seconds": 2100.0,
    "enable_subint_quantization": True,
    "max_stop_spread": 0.05,
    "min_p_exec_mode": 0.32,
    "comode_max_gap": 0.0,
    "min_model_confirm_edge": 0.04,
    "disagree_penalty_k": 0.25,
    "brake_mode": "legacy_disagree_k",
    "brake_lcb_lambda": 0.75,
    "brake_var_c0": 0.06,
    "brake_center_c1": 0.02,
    "knife_edge_penalty_k": 0.045,
    "uncensored_sigma_penalty_k": 0.06,
    "steady_ask_depth_wall_k": 0.08,
    "prepeak_horizon_penalty_k": 0.025,
    "tau_prepeak_penalty_k": 0.0,
    "tau_prepeak_anchor": 0.30,
    "falling_knife_low_px_k": 0.0,
    "falling_knife_low_px_anchor": 0.45,
    "steady_min_kelly_f": 0.28,
    "edge_catalyst": 0.085,
    "edge_surge": 0.115,
    "edge_steady": 0.135,
    "edge_late_lock": 0.070,
    "late_lock_min_tau": 0.75,
    "spread_penalty_k": 0.35,
    "spread_free_allowance": 0.04,
    "min_ask": 0.18,
    "max_ask": 0.76,
    "max_spread": 0.18,
    "min_ask_depth_usdc": 1.50,
    "max_leg_notional_usdc": 3.85,
    "f_afternoon_start_hour": 13,
    "f_afternoon_min_tau": 0.45,
    "f_afternoon_max_ask": 0.86,
    "f_afternoon_max_leg_notional_usdc": 4.5,
    "enable_2b_cover": True,
    "min_hour_2b": 12,
    "min_tau_2b": 0.45,
    "min_pair_p_exec": 0.72,
    "min_leg_p_exec_2b": 0.18,
    "max_pair_cost_2b": 0.85,
    "min_pair_cost_2b": 0.35,
    "max_pair_spread_sum_2b": 0.24,
    "max_pair_notional_usdc": 4.5,
    "min_pair_share_ev_roi_2b": 0.06,
    "enable_maker_wide": False,
    "min_tau_maker": 0.35,
    "min_p_exec_maker": 0.65,
    "min_maker_edge": 0.20,
    "min_maker_model_confirm_edge": 0.12,
    "min_maker_bid": 0.25,
    "max_maker_bid": 0.62,
    "min_maker_spread": 0.08,
    "maker_gtd_seconds": 900,
    "maker_cancel_min_edge": 0.10,
    "dedup_mode": "residual_station_day",
    "kelly_sizing_enabled": False,
    "kelly_bankroll_usdc": 100.0,
    "kelly_fraction": 0.25,
    "kelly_min_stake_usdc": 2.5,
    "kelly_max_leg_notional_usdc": 6.0,
    "require_consistent_sat_mode": False,
    "enable_stop_loss": True,
    "stop_policy": "dual_model_mid",
    "stop_min_bid": 0.02,
    "stop_walk_ticks": 1,
    "stop_min_bid_depth_shares": 1.0,
    "stop_require_newer_evidence_hour": True,
    "enable_overpriced_tp": False,
    "tp_overpriced_margin": 0.05,
    "tp_dual_model_confirm_margin": 0.03,
    "tp_min_net_gain": 0.04,
    "tp_max_bid": 0.96,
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
    "stake_usdc": 6.0,
    "entry_local_hours": [10, 11, 12, 13, 14, 15, 16, 17],
    "max_evidence_lag_hours": 0,
    "max_model_age_seconds": 1800.0,
    "max_observation_age_seconds": 3420.0,
    "enable_subint_quantization": True,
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


def config_path(path: Path | str | None = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.environ.get(ENV_VAR, "").strip()
    return Path(override) if override else DEFAULT_PATH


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


def _venue_min_leg_notional_usdc(price: float, *, walk_ticks: int = 0) -> float:
    """Minimum Polymarket-legal single-leg notional (5-share & $1.00 marketable floor),
    evaluated at both ``price`` and ``min(0.99, price + 0.01 * walk_ticks)`` so FOK
    1-tick walk headroom never trips ``above_leg_notional_cap``."""
    p0 = min(0.99, max(0.01, float(price)))
    wt = max(0, int(walk_ticks))
    cands = [p0]
    if wt > 0:
        cands.append(min(0.99, round(p0 + 0.01 * wt, 6)))
    worst = 0.0
    for px in cands:
        min_sh = max(5.0, float(math.ceil(1.0 / px - 1e-12)))
        worst = max(worst, min_sh * px)
    return round(math.ceil(worst * 100.0 - 1e-9) / 100.0, 2)


def resolve_kelly_leg_sizing(
    *,
    eff_edge: float | None,
    price: float | None,
    cfg: Mapping[str, Any],
    fallback_stake: float,
    fallback_max_leg_notional: float,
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
        venue_floor = _venue_min_leg_notional_usdc(p_val, walk_ticks=walk_ticks)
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
    "BENCHMARK_CLUSTER_WALLETS",
    "DAILY_COST_DIALS",
    "DEFAULT_LANES",
    "DEFAULT_PATH",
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
    "resolve_kelly_leg_sizing",
    "validate_lane_daily_cost",
    "validate_lane_stake",
]
