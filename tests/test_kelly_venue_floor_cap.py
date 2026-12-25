"""Regression tests for Stage-C `resolve_kelly_leg_sizing` Polymarket 5-share venue floor fix."""
from __future__ import annotations

import pytest

from bayes_basket_target import obs_vs_fc_shift_lane as obs_lane
from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target import strategy_lanes


def _book_row(ask: float, depth_shares: float = 50.0, bid: float | None = None) -> dict:
    b = max(0.01, round(ask - 0.02, 2)) if bid is None else bid
    return {
        "bucket": "T",
        "price_tick_size": 0.01,
        "ask_available": True,
        "ask_levels": [{"price": round(ask, 4), "shares": depth_shares}],
        "bid_levels": [{"price": round(b, 4), "shares": 100.0}],
    }


def test_seb_lock_cap_high_ask_admits_exact_5_shares_within_scope_ceiling() -> None:
    """`seb_edge_stop` C-station LOCK_CAP at ask=0.70 (walk=0.71, 5 sh = $3.55 <= $3.90)
    must not be silently rejected by dial_cap=3.0U, and must buy ONLY the minimum 5 shares."""
    cfg = {
        "kelly_sizing_enabled": True,
        "kelly_bankroll_usdc": 100.0,
        "kelly_fraction": 0.25,
        "kelly_min_stake_usdc": 2.5,
        "kelly_max_leg_notional_usdc": 6.0,
        "stake_usdc": 3.0,
        "max_ask": 0.76,
        "max_leg_notional_usdc": 3.85,
        "walk_ticks": 1,
    }
    eff_max_ask, scope_cap = seb_lane.effective_1b_caps(cfg=cfg, settlement_unit="C", local_hour=14, stake_usdc=3.0)
    assert eff_max_ask == pytest.approx(0.76)
    assert scope_cap == pytest.approx(3.90)

    target, hard_cap = strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.19, price=0.70, cfg=cfg, fallback_stake=3.0, fallback_max_leg_notional=scope_cap,
    )
    assert target == pytest.approx(3.0)
    assert hard_cap == pytest.approx(3.55)  # exact 5 * 0.71, NOT lifted all the way to 3.90!

    sized = obs_lane.small_stake_taker_take(
        _book_row(0.70, depth_shares=40.0),
        target,
        tick_size=0.01,
        min_shares=5.0,
        walk_ticks=1,
        min_ask_depth_usdc=1.50,
        max_leg_notional_usdc=hard_cap,
        max_price_cap=eff_max_ask,
        walk_only_when_needed=False,
    )
    assert sized["refusal"] is None
    assert sized["shares"] == pytest.approx(5.0)
    assert sized["limit_price"] == pytest.approx(0.71)
    assert sized["cost_usdc"] == pytest.approx(3.55)


def test_seb_us_f_afternoon_high_ask_admits_5_shares_and_blocks_over_ceiling() -> None:
    """US F afternoon unlocks ask up to 0.86 (5*0.86=$4.30 <= $4.50), while C-station
    above 0.78 (5*0.79=$3.95 > $3.90) remains strictly blocked."""
    cfg = {
        "kelly_sizing_enabled": True,
        "kelly_bankroll_usdc": 100.0,
        "kelly_fraction": 0.25,
        "kelly_min_stake_usdc": 2.5,
        "kelly_max_leg_notional_usdc": 6.0,
        "stake_usdc": 3.0,
        "max_ask": 0.76,
        "max_leg_notional_usdc": 3.85,
        "f_afternoon_start_hour": 13,
        "f_afternoon_max_ask": 0.86,
        "f_afternoon_max_leg_notional_usdc": 4.5,
        "walk_ticks": 1,
    }
    f_max_ask, f_cap = seb_lane.effective_1b_caps(cfg=cfg, settlement_unit="F", local_hour=15, stake_usdc=3.0)
    assert f_max_ask == pytest.approx(0.86) and f_cap == pytest.approx(4.50)
    t_f, hc_f = strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.12, price=0.85, cfg=cfg, fallback_stake=3.0, fallback_max_leg_notional=f_cap,
    )
    assert (t_f, hc_f) == (3.0, 4.30)
    sz_f = obs_lane.small_stake_taker_take(
        _book_row(0.85), t_f, tick_size=0.01, min_shares=5.0, walk_ticks=1,
        min_ask_depth_usdc=1.50, max_leg_notional_usdc=hc_f, max_price_cap=f_max_ask, walk_only_when_needed=False,
    )
    assert sz_f["refusal"] is None and sz_f["shares"] == pytest.approx(5.0) and sz_f["cost_usdc"] == pytest.approx(4.30)

    # C-station out-of-bounds price (0.80 -> walk 0.81 -> 5*0.81=$4.05 > $3.90) MUST still be refused!
    _, c_cap = seb_lane.effective_1b_caps(cfg=cfg, settlement_unit="C", local_hour=15, stake_usdc=3.0)
    t_c, hc_c = strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.12, price=0.80, cfg=cfg, fallback_stake=3.0, fallback_max_leg_notional=c_cap,
    )
    assert (t_c, hc_c) == (3.0, 3.90)
    sz_c = obs_lane.small_stake_taker_take(
        _book_row(0.80), t_c, tick_size=0.01, min_shares=5.0, walk_ticks=1,
        min_ask_depth_usdc=1.50, max_leg_notional_usdc=hc_c, max_price_cap=0.85, walk_only_when_needed=False,
    )
    assert sz_c["refusal"] is not None and sz_c["refusal"].startswith("above_leg_notional_cap")


def test_obs_a_dial_1u_admits_exact_venue_floor_and_never_upsizes() -> None:
    """`obs_vs_fc_shift` Sub-lane A (`stake_usdc_a=1.0`, `max_leg_notional_usdc_a=2.75`)
    must admit ask=0.45 (5 sh = $2.25) and ask=0.11 ($1.00 floor -> 10 sh = $1.10),
    never exceeding $2.75 ceiling and never upsizing low-price legal orders."""
    cfg = {
        "kelly_sizing_enabled": True,
        "kelly_bankroll_usdc": 100.0,
        "kelly_fraction": 0.25,
        "kelly_min_stake_usdc": 2.5,
        "kelly_max_leg_notional_usdc": 6.0,
        "walk_ticks": 1,
    }
    # Mid price ask=0.45 (walk=0.46 -> 5*0.46=$2.30 <= $2.75)
    t1, hc1 = strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.15, price=0.45, cfg=cfg, fallback_stake=1.0, fallback_max_leg_notional=2.75,
    )
    assert (t1, hc1) == (1.0, 2.30)
    sz1 = obs_lane.small_stake_taker_take(
        _book_row(0.45), t1, tick_size=0.01, min_shares=5.0, walk_ticks=1,
        min_ask_depth_usdc=2.0, max_leg_notional_usdc=hc1, max_price_cap=0.55,
    )
    assert sz1["refusal"] is None and sz1["shares"] == pytest.approx(5.0) and sz1["cost_usdc"] == pytest.approx(2.25)

    # Low price ask=0.11 (ceil(1/0.11)=10 sh -> $1.10 <= $2.75)
    t2, hc2 = strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.15, price=0.11, cfg=cfg, fallback_stake=1.0, fallback_max_leg_notional=2.75,
    )
    assert t2 == pytest.approx(1.0) and hc2 == pytest.approx(1.10)
    sz2 = obs_lane.small_stake_taker_take(
        _book_row(0.11, depth_shares=100.0), t2, tick_size=0.01, min_shares=5.0, walk_ticks=1,
        min_ask_depth_usdc=2.0, max_leg_notional_usdc=hc2, max_price_cap=0.55,
    )
    assert sz2["refusal"] is None and sz2["shares"] == pytest.approx(10.0) and sz2["cost_usdc"] == pytest.approx(1.10)

    # Out-of-bounds ask=0.56 (5*0.56=$2.80 > $2.75) stays strictly refused!
    t3, hc3 = strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.15, price=0.56, cfg=cfg, fallback_stake=1.0, fallback_max_leg_notional=2.75,
    )
    assert (t3, hc3) == (1.0, 2.75)
    sz3 = obs_lane.small_stake_taker_take(
        _book_row(0.56), t3, tick_size=0.01, min_shares=5.0, walk_ticks=1,
        min_ask_depth_usdc=2.0, max_leg_notional_usdc=hc3, max_price_cap=0.60,
    )
    assert sz3["refusal"] is not None and sz3["refusal"].startswith("above_leg_notional_cap")


def test_low_kelly_edge_mid_price_never_upsizes_beyond_kelly_target() -> None:
    """When 5 shares fit inside dial_cap, hard_cap stays strictly equal to dial_cap and
    low Kelly edge orders stay sized to Kelly target (never inflated to fallback_max_leg_notional)."""
    cfg = {
        "kelly_sizing_enabled": True,
        "kelly_bankroll_usdc": 100.0,
        "kelly_fraction": 0.25,
        "kelly_min_stake_usdc": 2.5,
        "kelly_max_leg_notional_usdc": 6.0,
        "walk_ticks": 1,
    }
    t, hc = strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.08, price=0.35, cfg=cfg, fallback_stake=6.0, fallback_max_leg_notional=7.8,
    )
    assert t == pytest.approx(3.08)
    assert hc == pytest.approx(6.0)
    sz = obs_lane.small_stake_taker_take(
        _book_row(0.35, depth_shares=100.0), t, tick_size=0.01, min_shares=5.0, walk_ticks=1,
        min_ask_depth_usdc=1.50, max_leg_notional_usdc=hc, max_price_cap=0.76, walk_only_when_needed=False,
    )
    assert sz["refusal"] is None and sz["cost_usdc"] <= 3.08 + 1e-6


def test_obs_a_option_b_fok_no_min5_and_1p5u_flat_stake() -> None:
    """Option B: Sub-lane A FOK taker orders omit resting 5-share floor (`min_shares=0.0`),
    honoring `$1.00` marketable notional floor + `stake_usdc_a=1.50` + `max_leg_notional_usdc_a=2.75`."""
    active = strategy_lanes.load_strategy_lanes()["lanes"]["obs_vs_fc_shift"]
    assert active["taker_require_min_order_shares_a"] is False
    assert active["stake_usdc_a"] == pytest.approx(1.5)
    assert active["max_leg_notional_usdc_a"] == pytest.approx(2.75)

    # EPWA 5°C @ 0.60 (formerly blocked by 5*0.61=$3.05 > $2.75) -> 2.0 sh = $1.20
    sz_epwa = obs_lane.small_stake_taker_take(
        _book_row(0.60, depth_shares=23.08),
        1.5,
        tick_size=0.01,
        min_shares=0.0,
        walk_ticks=1,
        min_ask_depth_usdc=2.0,
        max_leg_notional_usdc=2.75,
        max_price_cap=0.76,
    )
    assert sz_epwa["refusal"] is None
    assert sz_epwa["shares"] == pytest.approx(2.0)
    assert sz_epwa["cost_usdc"] == pytest.approx(1.20)

    # EHAM 12°C @ 0.75 (upper ask band) -> 2.0 sh = $1.50 <= $2.75
    sz_eham = obs_lane.small_stake_taker_take(
        _book_row(0.75, depth_shares=25.0),
        1.5,
        tick_size=0.01,
        min_shares=0.0,
        walk_ticks=1,
        min_ask_depth_usdc=2.0,
        max_leg_notional_usdc=2.75,
        max_price_cap=0.76,
    )
    assert sz_eham["refusal"] is None
    assert sz_eham["shares"] == pytest.approx(2.0)
    assert sz_eham["cost_usdc"] == pytest.approx(1.50)

    # Mid-price ask=0.45 -> true 1.50U flat stake (3.0 sh = $1.35) instead of forced 5.0 sh ($2.25)
    sz_mid = obs_lane.small_stake_taker_take(
        _book_row(0.45, depth_shares=20.0),
        1.5,
        tick_size=0.01,
        min_shares=0.0,
        walk_ticks=1,
        min_ask_depth_usdc=2.0,
        max_leg_notional_usdc=2.75,
        max_price_cap=0.76,
    )
    assert sz_mid["refusal"] is None
    assert sz_mid["shares"] == pytest.approx(3.0)
    assert sz_mid["cost_usdc"] == pytest.approx(1.35)
