"""Regression tests for Red-Team Pack B SP10 (B1 + B3a + B3c + B4a + active SELL_STOP)."""
from __future__ import annotations

import pytest

from bayes_basket_target import obs_vs_fc_shift_lane as OBS
from bayes_basket_target import seb_edge_stop_lane as SEB
from bayes_basket_target import strategy_lanes


def _row(bucket: str, ask: float, bid: float, *, ask_drop_60m: float = 0.0, mid_drop_60m: float = 0.0, shares: float = 50.0) -> dict:
    return {
        "bucket": bucket,
        "ask_available": True,
        "ask_levels": [{"price": ask, "shares": shares}],
        "bid_levels": [{"price": bid, "shares": shares}],
        "price_tick_size": 0.01,
        "ask_drop_60m": ask_drop_60m,
        "mid_drop_60m": mid_drop_60m,
    }


def test_pack_b_live_config_values_and_active_sell_stop() -> None:
    lanes = strategy_lanes.load_strategy_lanes()["lanes"]
    seb = lanes["seb_edge_stop"]
    obs = lanes["obs_vs_fc_shift"]
    assert seb["max_spread"] == pytest.approx(0.10)
    assert seb["spread_penalty_k"] == pytest.approx(0.35)
    assert seb["enable_stop_loss"] is True
    assert seb["stop_policy"] == "p1_bid_net"
    assert seb["require_bayes_product_dominance_1b"] is True
    assert obs["max_spread_a"] == pytest.approx(0.10)
    assert obs["max_pair_spread_sum_b"] == pytest.approx(0.24)


def test_pack_b1_drops_p_peak_locked_early_tau_loophole_and_aligns_adv_005() -> None:
    # Pre-sunrise high p_peak_locked=0.85 WITHOUT empirical overnight cooling must NOT exempt tau < 0.30
    assert SEB.solar_tau_entry_refusal(
        tau=0.05, min_entry_tau=0.30, local_hour=8,
        p_peak_locked=0.85, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0,
        rmax_c=15.0, cooling_from_peak_c=0.0, p0_mu_c=18.0,
    ) is not None
    # Empirical overnight cold-front peak lock with post_pk_adv <= 0.05 IS exempt
    assert SEB.solar_tau_entry_refusal(
        tau=0.05, min_entry_tau=0.30, local_hour=8,
        p_peak_locked=0.40, peak_regime="NORMAL_SOLAR", post_pk_adv=0.04,
        rmax_c=22.0, cooling_from_peak_c=1.0, p0_mu_c=20.0,
    ) is None
    # Weak post-peak advection (0.08 > 0.05) vetoes exemption!
    assert SEB.solar_tau_entry_refusal(
        tau=0.05, min_entry_tau=0.30, local_hour=8,
        p_peak_locked=0.85, peak_regime="NORMAL_SOLAR", post_pk_adv=0.08,
        rmax_c=22.0, cooling_from_peak_c=1.0, p0_mu_c=20.0,
    ) is not None


def test_pack_b3c_obs_b_rejects_wide_pair_spread_and_seb_1b_enforces_010() -> None:
    ordered = ["21°C", "22°C", "23°C", "24°C"]
    # MMMX-style 0.29 + 0.16 = 0.45 pair spread must be rejected under max_pair_spread_sum_b=0.24
    rows_wide = {
        "21°C": _row("21°C", 0.05, 0.03),
        "22°C": _row("22°C", 0.55, 0.26),  # sp=0.29
        "23°C": _row("23°C", 0.26, 0.10),  # sp=0.16 -> sum=0.45 > 0.24!
        "24°C": _row("24°C", 0.05, 0.03),
    }
    probs = {"21°C": 0.02, "22°C": 0.62, "23°C": 0.34, "24°C": 0.02}
    cfg_obs = {**strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS, "max_pair_spread_sum_b": 0.24}
    sel_wide = OBS.select_entangled_pair_b(
        ordered=ordered,
        rows_by_bucket=rows_wide,
        registry_rows={},
        p1_probs=probs,
        seb_probs=probs,
        hard_excluded_buckets=("21°C",),
        min_live_idx=1,
        stake_b=3.0,
        cfg=cfg_obs,
    )
    assert sel_wide["selected"] is False
    assert "pair_spread_too_wide" in str(sel_wide.get("refusal"))

    # Tight spread (0.04 + 0.04 = 0.08 <= 0.24) selects cleanly
    rows_tight = {
        "21°C": _row("21°C", 0.05, 0.03),
        "22°C": _row("22°C", 0.55, 0.51),
        "23°C": _row("23°C", 0.26, 0.22),
        "24°C": _row("24°C", 0.05, 0.03),
    }
    sel_ok = OBS.select_entangled_pair_b(
        ordered=ordered,
        rows_by_bucket=rows_tight,
        registry_rows={},
        p1_probs=probs,
        seb_probs=probs,
        hard_excluded_buckets=("21°C",),
        min_live_idx=1,
        stake_b=3.0,
        cfg=cfg_obs,
    )
    assert sel_ok["selected"] is True


def test_pack_b4a_seb_1b_falling_knife_uses_min_ask_and_mid_drop() -> None:
    ordered = ["19°C", "20°C", "21°C"]
    belief = {
        "seb_regime": "STEADY",
        "mode_bucket": "20°C",
        "mode_idx": 1,
        "min_live_bucket": "19°C",
        "min_live_idx": 0,
        "mode_p_exec": 0.56,
        "p1": {"19°C": 0.24, "20°C": 0.56, "21°C": 0.20},
        "p_seb": {"19°C": 0.24, "20°C": 0.56, "21°C": 0.20},
        "p_exec": {"19°C": 0.24, "20°C": 0.56, "21°C": 0.20},
        "tau": 0.55,
        "p_peak_locked": 0.50,
    }
    cfg = {**SEB.SEB_EDGE_STOP_DEFAULT_SETTINGS, "enable_maker_wide": False, "enable_2b_cover": False}
    # Steady book (ask=0.35, bid=0.31, sp=0.04, raw edge=0.21 >= kelly 0.28*0.65=0.182) -> SELECTED
    books_calm = [
        _row("19°C", 0.15, 0.12),
        _row("20°C", 0.35, 0.31, ask_drop_60m=0.0, mid_drop_60m=0.0),
        _row("21°C", 0.12, 0.09),
    ]
    r_calm = SEB.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief, book_buckets=books_calm,
        hard_excluded_buckets=(), blocked_buckets=(), local_hour=13, settlement_unit="C", hours_to_peak=2.0, cfg=cfg,
    )
    assert r_calm["selected"] is not None

    # Stale ask (ask_drop_60m=0.0) BUT mid collapsed (mid_drop_60m=-0.25) -> fk_pen = 0.35*0.25*0.65 = 0.0569
    # req_edge = 0.182 + 0.0569 = 0.2389 > adj_edge 0.21 -> BLOCKED!
    books_mid_crash = [
        _row("19°C", 0.15, 0.12),
        _row("20°C", 0.35, 0.31, ask_drop_60m=0.0, mid_drop_60m=-0.25),
        _row("21°C", 0.12, 0.09),
    ]
    r_crash = SEB.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief, book_buckets=books_mid_crash,
        hard_excluded_buckets=(), blocked_buckets=(), local_hour=13, settlement_unit="C", hours_to_peak=2.0, cfg=cfg,
    )
    assert r_crash["selected"] is None
    assert r_crash["best_raw"]["eff_drop_60m"] == pytest.approx(-0.25)
    assert r_crash["best_raw"]["falling_knife_penalty"] > 0.05
