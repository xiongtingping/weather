"""Comprehensive unit & integration tests for P1_PHYS_PRIMARY Zero-Hardcoded-Clock Physical Timing Architecture:

1. Cross-lane decoupling (`dedup_mode = "decouple_a_resonance_b"`):
   - Live Sub-lane A (`A_morning_1b`) holds NEVER block `seb_edge_stop` on other buckets;
   - Live `seb_edge_stop` holds NEVER block Sub-lane A on other buckets;
   - Live Sub-lane B (`B_afternoon_2b`) holds STILL enforce `same_bucket_resonance` with `seb_edge_stop`;
   - `allow_b_after_dead_a = True`: Sub-lane B unlocks once an earlier Sub-lane A bucket enters `hard_excluded_buckets`.
2. Zero-hardcoded-clock 2D physical coordinates (`tau x hours_to_peak`) & continuous solar edge in Sub-lane A:
   - `09h` early-sunrise warm shift (`tau=0.140 >= 0.138, h2p=5.28 <= 5.4`, e.g. NZWN/RKSI) passes without any `10h` clock clip;
   - `10h` west-of-timezone dawn shot (`tau=0.065 < 0.138`, e.g. LEMD) is blocked;
   - Long-day early warm shift (`tau=0.16, h2p=5.8 > 5.4`) is blocked unless `overnight_locked`;
   - Cold shift (`z < 0`) requires `tau >= 0.30` and `h2p <= 4.2`;
   - Continuous solar edge `sublane_a_required_edge` smoothly decays from `0.108` at `tau=0.138` to `0.090` at `tau >= 0.25`.
3. Sub-lane B near-peak/afternoon physical phase & `select_entangled_pair_b`:
   - Near-peak phase (`tau=0.48 >= 0.45 & h2p=1.2 <= 1.5`) opens `SUB_LANE_B` and falls through cleanly from `SUB_LANE_A` `zone=0`;
   - `select_entangled_pair_b` rejects `<0.15` dying parasite legs (`0.08 + 0.70`), bypasses dying `b0` (`P1(b0)=0.10 <= 0.22`) to select genuinely entangled `(b0+1, b0+2)`, and orders the thinner ask-depth leg first (`pair_leg_index == 1`).
4. Hybrid `seb_edge_stop` zero-clock physical timing + non-double-stacked `max(h2p_pen, tau_pen)` + live WS 60m low-price falling-knife guard:
   - `solar_tau_entry_refusal` (`tau < 0.16`) & `hours_to_peak_entry_refusal` (`h2p > 4.8`) with frontal-lock exemptions;
   - Non-double-stacked `max(prepeak_horizon_penalty, prepeak_solar_tau_penalty)` (`max(0.025, 0.018) == 0.025`, never `0.043`);
   - Pure-`tau` `TAKER_2B` (`min_hour_2b=0`, `tau>=0.45` at `local_hour=11`), US `°F` afternoon cap (`tau>=0.45`), and `LOCK_CAP` late-lock (`tau>=0.75`, not `local_hour>=15` at `tau=0.52`);
   - Bounded live WS rolling 60m ask-drop ring buffer (`record_and_compute_live_ws_ask_drops`) + 1-DOF `low_price_falling_knife_penalty`.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bayes_basket_target import lane_common, lane_orders, strategy_lanes  # noqa: E402
from bayes_basket_target import obs_vs_fc_shift_lane as O  # noqa: E402
from bayes_basket_target import seb_edge_stop_lane as S  # noqa: E402
from tests.test_seb_edge_stop_lane import (  # noqa: E402
    GEOM_C,
    ORDERED_C,
    _fill_transport,
    _insert_p1_envelope,
    _insert_ws_snapshot,
    _seed_store,
)


def test_sublane_a_zero_clock_2d_physical_gates_and_continuous_solar_edge() -> None:
    cfg = strategy_lanes.lane_settings(strategy_lanes.LANE_OBS_VS_FC_SHIFT)

    # 1a) Live FINAL_ALL3 1-DOF Kelly edge floor: min_kelly_f_a * (1 - price) = 0.15 * (1 - price)
    assert O.sublane_a_required_edge(tau=0.35, ev_hour=10, first_h_for_edge=10, cfg=cfg, price=0.30) == pytest.approx(0.105)
    assert O.sublane_a_required_edge(tau=0.45, ev_hour=12, first_h_for_edge=10, cfg=cfg, price=0.60) == pytest.approx(0.060)
    # 1b) Legacy continuous solar edge remains backward-compatible when explicitly configured
    legacy_solar_cfg = {**cfg, "min_kelly_f_a": 0.0, "min_seb_edge_a": 0.09, "tau_edge_k_a": 0.16, "tau_mature_a": 0.25}
    assert O.sublane_a_required_edge(tau=0.138, ev_hour=9, first_h_for_edge=9, cfg=legacy_solar_cfg) == pytest.approx(0.10792)
    assert O.sublane_a_required_edge(tau=0.25, ev_hour=9, first_h_for_edge=9, cfg=legacy_solar_cfg) == pytest.approx(0.09)
    assert O.sublane_a_required_edge(tau=0.40, ev_hour=12, first_h_for_edge=9, cfg=legacy_solar_cfg) == pytest.approx(0.09)

    # 2) Warm shift (z > 0): h2p <= 5.4 allowed (e.g. NZWN 09:35 h2p=5.28, RKSI h2p=5.35); h2p=5.8 blocked unless overnight_locked
    assert O.sublane_a_shift_horizon_refusal(
        zone=1, hours_to_peak=5.35, max_h2p_pos_a=5.4, max_h2p_neg_a=4.2
    ) is None
    assert O.sublane_a_shift_horizon_refusal(
        zone=1, hours_to_peak=5.80, max_h2p_pos_a=5.4, max_h2p_neg_a=4.2
    ) == "warm_shift_h2p_too_early:5.80>5.40"
    assert O.sublane_a_shift_horizon_refusal(
        zone=1, hours_to_peak=5.80, max_h2p_pos_a=5.4, max_h2p_neg_a=4.2, overnight_locked=True
    ) is None

    # 3) Cold shift (z < 0): requires tau >= 0.30 AND h2p <= 4.2 (exempt when overnight_locked)
    assert O.sublane_a_cold_shift_solar_tau_refusal(
        zone=-1, local_hour=10, tau=0.26, min_tau_neg_a=0.30
    ) == "cold_shift_tau_too_early:0.260<0.30"
    assert O.sublane_a_cold_shift_solar_tau_refusal(
        zone=-1, local_hour=11, tau=0.30, min_tau_neg_a=0.30
    ) is None
    assert O.sublane_a_shift_horizon_refusal(
        zone=-2, hours_to_peak=4.60, max_h2p_pos_a=5.4, max_h2p_neg_a=4.2
    ) == "cold_shift_h2p_too_early:4.60>4.20"
    assert O.sublane_a_shift_horizon_refusal(
        zone=-2, hours_to_peak=3.80, max_h2p_pos_a=5.4, max_h2p_neg_a=4.2
    ) is None


def test_sublane_b_near_peak_phase_and_entangled_pair_selector() -> None:
    cfg = strategy_lanes.lane_settings(strategy_lanes.LANE_OBS_VS_FC_SHIFT)

    # 1) Pure physical phase: tau >= 0.58 OR (tau >= 0.45 and hours_to_peak <= 1.5)
    assert O.sublane_b_solar_tau_refusal(
        local_hour=13, tau=0.48, min_tau_b=0.58, hours_to_peak=2.4, near_peak_tau_b=0.45, near_peak_h2p_b=1.5
    ) == "sublane_b_tau_too_early:0.480<0.58"
    assert O.sublane_b_solar_tau_refusal(
        local_hour=13, tau=0.48, min_tau_b=0.58, hours_to_peak=1.2, near_peak_tau_b=0.45, near_peak_h2p_b=1.5
    ) is None
    assert O.sublane_b_solar_tau_refusal(
        local_hour=15, tau=0.60, min_tau_b=0.58, hours_to_peak=2.0, near_peak_tau_b=0.45, near_peak_h2p_b=1.5
    ) is None

    # 2) Entangled pair selector bypasses dying b0 ("19°C" @ ask=0.07, P1=0.08 <= 0.22)
    #    and picks genuinely entangled ("20°C" @ 0.36 + "21°C" @ 0.38) while rejecting lopsided parasite pairs!
    rows_by_b = {
        "<=18°C": {"bucket": "<=18°C", "price_tick_size": 0.01, "ask_available": True, "ask_levels": [{"price": 0.01, "shares": 50.0}], "bid_levels": []},
        "19°C": {"bucket": "19°C", "price_tick_size": 0.01, "ask_available": True, "ask_levels": [{"price": 0.07, "shares": 60.0}], "bid_levels": [{"price": 0.05, "shares": 30.0}]},
        "20°C": {"bucket": "20°C", "price_tick_size": 0.01, "ask_available": True, "ask_levels": [{"price": 0.36, "shares": 25.0}], "bid_levels": [{"price": 0.34, "shares": 25.0}]},
        "21°C": {"bucket": "21°C", "price_tick_size": 0.01, "ask_available": True, "ask_levels": [{"price": 0.38, "shares": 10.0}], "bid_levels": [{"price": 0.36, "shares": 20.0}]},
        "22°C": {"bucket": "22°C", "price_tick_size": 0.01, "ask_available": True, "ask_levels": [{"price": 0.08, "shares": 40.0}], "bid_levels": [{"price": 0.06, "shares": 20.0}]},
        "23°C": {"bucket": "23°C", "price_tick_size": 0.01, "ask_available": True, "ask_levels": [{"price": 0.02, "shares": 40.0}], "bid_levels": []},
        ">=24°C": {"bucket": ">=24°C", "price_tick_size": 0.01, "ask_available": True, "ask_levels": [{"price": 0.01, "shares": 40.0}], "bid_levels": []},
    }
    p1 = {"<=18°C": 0.0, "19°C": 0.08, "20°C": 0.43, "21°C": 0.42, "22°C": 0.05, "23°C": 0.01, ">=24°C": 0.01}
    pseb = {"<=18°C": 0.0, "19°C": 0.07, "20°C": 0.44, "21°C": 0.43, "22°C": 0.04, "23°C": 0.01, ">=24°C": 0.01}
    reg = {b: {"tick_size": 0.01, "min_size": 5.0, "accepting_orders": 1, "yes_token": f"tok_{i}"} for i, b in enumerate(ORDERED_C)}

    sel = O.select_entangled_pair_b(
        ordered=ORDERED_C,
        rows_by_bucket=rows_by_b,
        registry_rows=reg,
        p1_probs=p1,
        seb_probs=pseb,
        hard_excluded_buckets=["<=18°C"],
        min_live_idx=1,  # "19°C" is min_live_idx, but dying (ask=0.07, P1=0.08)
        stake_b=4.0,
        cfg=cfg,
    )
    assert sel["selected"] is True
    assert (sel["b1_name"], sel["b2_name"]) == ("20°C", "21°C")

    # Under FINAL_ALL3 live cfg (min_kelly_f_b=0.25, max_bypassed_b0_mass_b retired),
    # when lower bucket "19°C" steals 0.30 probability mass, (20°C, 21°C) pair has negative edge (-0.090 < 0.065) -> refused by pair_kelly_edge_low!
    p1_heavy_b0 = {**p1, "19°C": 0.30, "20°C": 0.33, "21°C": 0.32}
    sel_blk = O.select_entangled_pair_b(
        ordered=ORDERED_C,
        rows_by_bucket=rows_by_b,
        registry_rows=reg,
        p1_probs=p1_heavy_b0,
        seb_probs=pseb,
        hard_excluded_buckets=["<=18°C"],
        min_live_idx=1,
        stake_b=4.0,
        cfg=cfg,
    )
    assert sel_blk["selected"] is False
    assert (sel_blk["b1_name"], sel_blk["b2_name"]) == ("20°C", "21°C")
    assert str(sel_blk["refusal"]).startswith("pair_kelly_edge_low:")
    # Explicit legacy max_bypassed_b0_mass_b=0.22 still refuses pair_lower_bound_unlocked cleanly
    sel_blk_leg = O.select_entangled_pair_b(
        ordered=ORDERED_C,
        rows_by_bucket=rows_by_b,
        registry_rows=reg,
        p1_probs=p1_heavy_b0,
        seb_probs=pseb,
        hard_excluded_buckets=["<=18°C"],
        min_live_idx=1,
        stake_b=4.0,
        cfg={**cfg, "max_bypassed_b0_mass_b": 0.22, "min_kelly_f_b": 0.0},
    )
    assert sel_blk_leg["selected"] is False
    assert (sel_blk_leg["b1_name"], sel_blk_leg["b2_name"]) == ("20°C", "21°C")
    assert sel_blk_leg["refusal"] == "pair_lower_bound_unlocked:20°C_gt_19°C"

    # When (20°C, 21°C) IS unlocked (19°C=0.08 <= 0.22) but overpriced (0.50+0.42=0.92 > 0.86),
    # refusal must preserve pair_cost_above_cap on (20°C, 21°C) instead of being overwritten by 23°C_gt_19°C!
    rows_overpriced = {
        **rows_by_b,
        "20°C": {**rows_by_b["20°C"], "ask_levels": [{"price": 0.50, "shares": 10.0}]},
        "21°C": {**rows_by_b["21°C"], "ask_levels": [{"price": 0.42, "shares": 10.0}]},
    }
    sel_expensive = O.select_entangled_pair_b(
        ordered=ORDERED_C,
        rows_by_bucket=rows_overpriced,
        registry_rows=reg,
        p1_probs=p1,
        seb_probs=pseb,
        hard_excluded_buckets=["<=18°C"],
        min_live_idx=1,
        stake_b=4.0,
        cfg=cfg,
    )
    assert sel_expensive["selected"] is False
    assert (sel_expensive["b1_name"], sel_expensive["b2_name"]) == ("20°C", "21°C")
    assert str(sel_expensive["refusal"]).startswith("pair_cost_above_cap:")

    # When a single bucket dominates (20°C=0.88, neighbors 0.06 & 0.07 < 0.15), refusal must report
    # pair_leg_ask_low on (20°C, 21°C), NOT pair_lower_bound_unlocked on far-tail 23°C!
    rows_solo = {
        **rows_by_b,
        "19°C": {**rows_by_b["19°C"], "ask_levels": [{"price": 0.06, "shares": 20.0}]},
        "20°C": {**rows_by_b["20°C"], "ask_levels": [{"price": 0.88, "shares": 20.0}]},
        "21°C": {**rows_by_b["21°C"], "ask_levels": [{"price": 0.07, "shares": 20.0}]},
    }
    sel_solo = O.select_entangled_pair_b(
        ordered=ORDERED_C,
        rows_by_bucket=rows_solo,
        registry_rows=reg,
        p1_probs={**p1, "19°C": 0.05, "20°C": 0.86, "21°C": 0.07},
        seb_probs={**pseb, "19°C": 0.05, "20°C": 0.86, "21°C": 0.07},
        hard_excluded_buckets=["<=18°C"],
        min_live_idx=1,
        stake_b=4.0,
        cfg=cfg,
    )
    assert sel_solo["selected"] is False
    assert (sel_solo["b1_name"], sel_solo["b2_name"]) == ("20°C", "21°C")
    assert str(sel_solo["refusal"]).startswith("pair_leg_ask_low:0.070<")

    # S4 symmetric upper warming-tail lock:
    # 1) Upper tail probability > 0.15 must refuse `pair_upper_tail_prob_high`!
    p1_up_hot = {"<=18°C": 0.0, "19°C": 0.05, "20°C": 0.38, "21°C": 0.39, "22°C": 0.16, "23°C": 0.01, ">=24°C": 0.01}
    ps_up_hot = {"<=18°C": 0.0, "19°C": 0.05, "20°C": 0.39, "21°C": 0.38, "22°C": 0.16, "23°C": 0.01, ">=24°C": 0.01}
    sel_up_prob = O.select_entangled_pair_b(
        ordered=ORDERED_C,
        rows_by_bucket=rows_by_b,
        registry_rows=reg,
        p1_probs=p1_up_hot,
        seb_probs=ps_up_hot,
        hard_excluded_buckets=["<=18°C"],
        min_live_idx=1,
        stake_b=4.0,
        cfg={**cfg, "max_upper_tail_prob_b": 0.15, "forbid_cold_underdog_b": True},
    )
    assert sel_up_prob["selected"] is False
    assert (sel_up_prob["b1_name"], sel_up_prob["b2_name"]) == ("20°C", "21°C")
    assert str(sel_up_prob["refusal"]).startswith("pair_upper_tail_prob_high:")

    # 2) Upper bucket ask >= cold leg ask (22°C=0.40 >= 20°C=0.35) must refuse `pair_cold_underdog_upper_hot`!
    rows_up_hot = {
        **rows_by_b,
        "20°C": {**rows_by_b["20°C"], "ask_levels": [{"price": 0.35, "shares": 10.0}]},
        "21°C": {**rows_by_b["21°C"], "ask_levels": [{"price": 0.38, "shares": 10.0}]},
        "22°C": {**rows_by_b["22°C"], "ask_levels": [{"price": 0.40, "shares": 40.0}]},
    }
    sel_up_ask = O.select_entangled_pair_b(
        ordered=ORDERED_C,
        rows_by_bucket=rows_up_hot,
        registry_rows=reg,
        p1_probs=p1,
        seb_probs=pseb,
        hard_excluded_buckets=["<=18°C"],
        min_live_idx=1,
        stake_b=4.0,
        cfg={**cfg, "max_upper_tail_prob_b": 0.15, "forbid_cold_underdog_b": True},
    )
    assert sel_up_ask["selected"] is False
    # Disabling forbid_cold_underdog_b immediately selects (20°C, 21°C), proving forbid_cold_underdog_b blocked it!
    sel_up_no_guard = O.select_entangled_pair_b(
        ordered=ORDERED_C,
        rows_by_bucket=rows_up_hot,
        registry_rows=reg,
        p1_probs=p1,
        seb_probs=pseb,
        hard_excluded_buckets=["<=18°C"],
        min_live_idx=1,
        stake_b=4.0,
        cfg={**cfg, "max_upper_tail_prob_b": 0.15, "forbid_cold_underdog_b": False},
    )
    assert sel_up_no_guard["selected"] is True
    assert (sel_up_no_guard["b1_name"], sel_up_no_guard["b2_name"]) == ("20°C", "21°C")
    # Live config must match S4
    assert cfg["max_upper_tail_prob_b"] == pytest.approx(0.15)
    assert cfg["forbid_cold_underdog_b"] is True


def test_seb_zero_clock_gates_non_double_stacked_prepeak_and_falling_knife(monkeypatch) -> None:
    cfg = strategy_lanes.lane_settings(strategy_lanes.LANE_SEB_EDGE_STOP)

    # 1) 2D physical entry gates (tau >= 0.16 & h2p <= 4.8): Pack B B1 drops p_peak_locked>=0.65 loophole,
    #    requiring empirically verified overnight cold-front peak lock (rmax >= p0_mu & cool >= 0.8C & post_pk_adv <= 0.05).
    assert S.solar_tau_entry_refusal(tau=0.11, min_entry_tau=0.16, p_peak_locked=0.20) == "entry_solar_tau_too_early:0.110<0.16"
    assert S.solar_tau_entry_refusal(tau=0.11, min_entry_tau=0.16, p_peak_locked=0.70, peak_regime="COLD_FRONT") == "entry_solar_tau_too_early:0.110<0.16"
    assert S.solar_tau_entry_refusal(
        tau=0.11, min_entry_tau=0.16, p_peak_locked=0.70, peak_regime="COLD_FRONT",
        rmax_c=22.0, cooling_from_peak_c=1.0, p0_mu_c=20.0,
    ) is None
    assert S.solar_tau_entry_refusal(tau=0.11, min_entry_tau=0.16, p_peak_locked=0.80, peak_regime="NOCTURNAL_WARM_ADV") == "entry_solar_tau_too_early:0.110<0.16"
    assert S.hours_to_peak_entry_refusal(local_hour=9, hours_to_peak=5.2, max_entry_hours_to_peak=4.8) == "hours_to_peak_too_early:5.20>4.80"
    assert S.hours_to_peak_entry_refusal(local_hour=9, hours_to_peak=4.6, max_entry_hours_to_peak=4.8) is None

    # 2) Pure-tau LOCK_CAP late lock (explicit legacy cfg)
    legacy_reg_cfg = {
        **cfg,
        "edge_catalyst": 0.085,
        "edge_late_lock": 0.070,
        "late_lock_min_tau": 0.75,
        "f_afternoon_max_ask": 0.86,
        "f_afternoon_min_tau": 0.45,
        "f_afternoon_max_leg_notional_usdc": 4.50,
        "prepeak_horizon_penalty_k": 0.025,
        "tau_prepeak_penalty_k": 0.18,
        "tau_prepeak_anchor": 0.30,
        "open_peak_edge_floor": 0.0,
    }
    assert S.regime_required_edge(seb_regime=S.REGIME_LOCK_CAP, local_hour=15, tau=0.52, cfg=legacy_reg_cfg, lock_late_confirmed=True) == pytest.approx(0.085)
    assert S.regime_required_edge(seb_regime=S.REGIME_LOCK_CAP, local_hour=13, tau=0.76, cfg=legacy_reg_cfg, lock_late_confirmed=True) == pytest.approx(0.070)

    # 3) Live FINAL_ALL3 uses uniform max_ask=0.76 across all 49 stations; legacy f_afternoon_max_ask remains opt-in
    assert S.effective_1b_caps(cfg=cfg, settlement_unit="F", local_hour=11, stake_usdc=3.0, tau=0.46) == pytest.approx((0.76, 3.90))
    assert S.effective_1b_caps(cfg=legacy_reg_cfg, settlement_unit="F", local_hour=11, stake_usdc=3.0, tau=0.46) == pytest.approx((0.86, 4.50))
    assert S.effective_1b_caps(cfg=legacy_reg_cfg, settlement_unit="F", local_hour=13, stake_usdc=3.0, tau=0.35) == pytest.approx((0.76, 3.90))

    # 4) Non-double-stacked max(h2p_pen, tau_pen) + 1-DOF low-price falling-knife guard in select_seb_bsm_p1_action
    p1 = {"<=18°C": 0.0, "19°C": 0.05, "20°C": 0.56, "21°C": 0.25, "22°C": 0.10, "23°C": 0.03, ">=24°C": 0.01}
    ps = {"<=18°C": 0.0, "19°C": 0.04, "20°C": 0.56, "21°C": 0.26, "22°C": 0.10, "23°C": 0.03, ">=24°C": 0.01}
    belief = S.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1, p_seb=ps,
        mu_fut_c=20.1, tau=0.20, cooling_from_peak_c=0.0, rad_forcing_c=0.25, wind_forcing_c=0.10,
        p_peak_locked=0.15, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0,
        hard_excluded_buckets=["<=18°C"], p0_mu_c=19.8,
    )
    assert belief is not None
    # At h2p=4.0: h2p_raw = 0.025*(4.0-3.0) = 0.025; at tau=0.20: tau_add = 0.18*(0.30-0.20) = 0.018.
    # Non-double-stacked prepeak_horizon_penalty MUST be max(0.025, 0.018) = 0.025 (NOT 0.043!).
    mk_books = lambda ask20, drop60: [
        {
            "bucket": b,
            "price_tick_size": 0.01,
            "ask_available": True,
            "ask_drop_60m": (drop60 if b == "20°C" else 0.0),
            "ask_levels": [{"price": (ask20 if b == "20°C" else 0.20), "shares": 40.0}],
            "bid_levels": [{"price": max(0.01, round((ask20 if b == "20°C" else 0.20) - 0.02, 2)), "shares": 40.0}],
        }
        for b in ORDERED_C
    ]
    # Steady book (drop60 = 0.0) at ask=0.24 -> edge = 0.56 - 0.24 = 0.32 >> req_edge -> SELECTED!
    sel_steady = S.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=belief, book_buckets=mk_books(0.24, 0.0),
        hard_excluded_buckets=["<=18°C"], local_hour=10, settlement_unit="C", hours_to_peak=4.0, cfg=legacy_reg_cfg,
    )
    assert sel_steady["selected"] is not None
    assert sel_steady["selected"]["prepeak_horizon_penalty"] == pytest.approx(0.025)
    assert sel_steady["selected"]["prepeak_tau_penalty"] == pytest.approx(0.018)
    assert sel_steady["selected"]["falling_knife_penalty"] == pytest.approx(0.0)

    # Steep low-price falling knife (ask crashed 0.52 -> 0.24, drop60 = -0.28) at edge just above uniform Kelly floor:
    # uniform kelly floor = 0.28 * (1 - 0.24) = 0.2128; flat edge = 0.48 - 0.24 = 0.24 >= 0.2128 -> PASSES;
    # fk_pen = 0.35 * 0.28 * (1 - 0.24) = 0.07448 -> raises req_edge to 0.28728 > 0.24 and BLOCKS catching the falling knife!
    p1_marg = {"<=18°C": 0.0, "19°C": 0.12, "20°C": 0.48, "21°C": 0.22, "22°C": 0.10, "23°C": 0.05, ">=24°C": 0.03}
    belief_marg = S.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1_marg, p_seb=p1_marg,
        mu_fut_c=20.1, tau=0.35, cooling_from_peak_c=0.0, rad_forcing_c=0.25, wind_forcing_c=0.10,
        p_peak_locked=0.15, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0,
        hard_excluded_buckets=["<=18°C"], p0_mu_c=19.8,
    )
    sel_ok_flat = S.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=belief_marg, book_buckets=mk_books(0.24, 0.0),
        hard_excluded_buckets=["<=18°C"], local_hour=11, settlement_unit="C", hours_to_peak=2.8, cfg=cfg,
    )
    assert sel_ok_flat["selected"] is not None and sel_ok_flat["selected"]["execution_mode"] == S.MODE_TAKER_1B

    sel_blk_knife = S.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=belief_marg, book_buckets=mk_books(0.24, -0.28),
        hard_excluded_buckets=["<=18°C"], local_hour=11, settlement_unit="C", hours_to_peak=2.8, cfg=cfg,
    )
    assert sel_blk_knife["selected"] is None
    assert sel_blk_knife["best_raw"]["falling_knife_penalty"] == pytest.approx(0.07448)

    # 5) Bounded live WS rolling 60m ask-drop ring buffer computes exact causal drop60 without mutating snapshot_id
    monkeypatch.setenv("PM_LIVE_WS_ASK_RING_PATH", "0")
    lane_common._LIVE_WS_ASK_RING.clear()
    b0 = [{"bucket": "20°C", "ask_available": True, "ask_levels": [{"price": 0.44, "shares": 20.0}], "bid_levels": []}]
    b1 = [{"bucket": "20°C", "ask_available": True, "ask_levels": [{"price": 0.24, "shares": 20.0}], "bid_levels": []}]
    out0 = lane_common.record_and_compute_live_ws_ask_drops(
        station_id="ZSPD", event_date="2026-12-17", buckets=b0, observed_at="2026-12-17T02:00:00Z"
    )
    assert out0[0]["ask_drop_60m"] == pytest.approx(0.0)
    out1 = lane_common.record_and_compute_live_ws_ask_drops(
        station_id="ZSPD", event_date="2026-12-17", buckets=b1, observed_at="2026-12-17T02:35:00Z"
    )
    assert out1[0]["ask_drop_60m"] == pytest.approx(-0.20)
    lane_common._LIVE_WS_ASK_RING.clear()


def test_decouple_a_resonance_b_end_to_end_both_directions_and_dead_a_unlocks_b(
    tmp_path, monkeypatch
) -> None:
    """End-to-end DB verification:
    1) Live OBS_A hold on '19°C' does NOT block SEB from buying '21°C' under decouple_a_resonance_b!
    2) Live OBS_B hold on '19°C'+'20°C' DOES block SEB from buying conflicting '21°C'!
    3) Live SEB hold on '19°C' does NOT block OBS_A from planning '22°C'!
    4) Dead OBS_A hold on '19°C' (in hard_excluded_buckets) unlocks afternoon OBS_B when allow_b_after_dead_a=True!
    """
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(S, "assert_mos_current_root", lambda *a, **kw: None)
    monkeypatch.setattr(O, "assert_mos_current_root", lambda *a, **kw: None)

    # --- 1) Live OBS_A on '19°C' does NOT block SEB buying '21°C' ---
    conn, _p0_sha = _seed_store(tmp_path / "a_no_blk_seb", mu_fut_c=21.2, sigma_fut_c=0.45, evidence_hour=12)
    O.ensure_lane_schema(conn)
    conn.execute(
        """
        INSERT INTO obs_vs_fc_shift_lane_evaluation (
            evaluation_id, lane, sub_lane, station_id, event_date, bucket, side,
            evaluated_at_utc, local_hour, evidence_hour, rule_version, shadow_control,
            sent, filled_shares
        ) VALUES (
            'obs_a_live', 'obs_vs_fc_shift', 'A_morning_1b', 'ZUUU', '2026-12-01',
            '19°C', 'YES', '2026-12-01T02:05:00Z', 10, 10, 'v15', 0, 1, 6.0
        )
        """
    )
    conn.commit()
    asks_live = {"<=18°C": 0.01, "19°C": 0.08, "20°C": 0.18, "21°C": 0.34, "22°C": 0.18, "23°C": 0.05, ">=24°C": 0.02}
    bids_live = {b: max(0.01, round(v - 0.03, 2)) for b, v in asks_live.items()}
    _insert_ws_snapshot(
        conn, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T04:06:00Z", asks=asks_live, bids=bids_live,
    )
    cfg_seb = {
        **strategy_lanes.lane_settings(strategy_lanes.LANE_SEB_EDGE_STOP),
        "enabled": True,
        "live_ws_book": False,
    }
    sent_seb: list = []
    rec_ok = S.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent_seb),
        now_utc="2026-12-01T04:06:10Z",
        live_submit_authorized=True,
        settings=cfg_seb,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_ok["filled"] == 1 and len(sent_seb) == 1
    assert sent_seb[0][1]["token_id"] == "tok_ZUUU_3"  # 21°C bought freely despite live OBS_A on 19°C!

    # --- 2) Under legacy decouple_a_resonance_b, live OBS_B on '19°C' blocks SEB on '21°C';
    #        under active P1 dedup_mode='none', SEB_1B buys '21°C' freely with ZERO OBS_B interference! ---
    conn_b, _ = _seed_store(tmp_path / "b_blks_seb", mu_fut_c=21.2, sigma_fut_c=0.45, evidence_hour=14)
    O.ensure_lane_schema(conn_b)
    conn_b.execute(
        """
        INSERT INTO obs_vs_fc_shift_lane_evaluation (
            evaluation_id, lane, sub_lane, station_id, event_date, bucket, side,
            evaluated_at_utc, local_hour, evidence_hour, rule_version, shadow_control,
            sent, filled_shares
        ) VALUES (
            'obs_b_live', 'obs_vs_fc_shift', 'B_afternoon_2b', 'ZUUU', '2026-12-01',
            '19°C', 'YES', '2026-12-01T06:01:00Z', 14, 14, 'v15', 0, 1, 6.0
        )
        """
    )
    conn_b.commit()
    _insert_ws_snapshot(
        conn_b, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T06:06:00Z", asks=asks_live, bids=bids_live,
    )
    sent_seb_b_legacy: list = []
    rec_blk_b = S.execute_seb_edge_stop(
        conn_b,
        transport=_fill_transport(sent_seb_b_legacy),
        now_utc="2026-12-01T06:06:10Z",
        live_submit_authorized=True,
        settings={**cfg_seb, "dedup_mode": "decouple_a_resonance_b"},
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_blk_b["filled"] == 0 and sent_seb_b_legacy == []

    # Active live P1 setting (`dedup_mode="none"`): OBS_B NEVER blocks SEB_1B!
    assert cfg_seb["dedup_mode"] == "none"
    sent_seb_b_live: list = []
    rec_free_b = S.execute_seb_edge_stop(
        conn_b,
        transport=_fill_transport(sent_seb_b_live),
        now_utc="2026-12-01T06:06:15Z",
        live_submit_authorized=True,
        settings=cfg_seb,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_free_b["filled"] == 1 and len(sent_seb_b_live) == 1
    assert sent_seb_b_live[0][1]["token_id"] == "tok_ZUUU_3"

    # --- 3) Live SEB on '19°C' does NOT block OBS_A planning '22°C' (at tau=0.36 >= 0.35!) ---
    conn_a, p0_sha_a = _seed_store(tmp_path / "seb_no_blk_a", mu_fut_c=22.1, sigma_fut_c=0.45, evidence_hour=9)
    S.ensure_lane_schema(conn_a)
    O.ensure_lane_schema(conn_a)
    _insert_p1_envelope(
        conn_a, checkpoint_id="p1_h09_warm", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T01:05:00Z", fresh_until_utc="2026-12-01T04:05:00Z",
        evidence_hour=9, mu_fut_c=22.1, sigma_fut_c=0.45, tau=0.36, hours_to_peak=4.8, p0_root_sha=p0_sha_a,
    )
    conn_a.execute(
        """
        INSERT INTO seb_edge_stop_lane_evaluation (
            evaluation_id, lane, action, station_id, event_date, bucket, side,
            evaluated_at_utc, local_hour, evidence_hour, rule_version, sent, filled_shares
        ) VALUES (
            'seb_live_1', 'seb_edge_stop', 'BUY', 'ZUUU', '2026-12-01',
            '19°C', 'YES', '2026-12-01T01:02:00Z', 9, 9, 'v3', 1, 6.0
        )
        """
    )
    conn_a.commit()
    asks_a = {"<=18°C": 0.01, "19°C": 0.05, "20°C": 0.12, "21°C": 0.26, "22°C": 0.28, "23°C": 0.14, ">=24°C": 0.04}
    bids_a = {b: max(0.01, round(v - 0.02, 2)) for b, v in asks_a.items()}
    _insert_ws_snapshot(
        conn_a, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T01:06:00Z", asks=asks_a, bids=bids_a,
    )
    cfg_obs = {
        **strategy_lanes.lane_settings(strategy_lanes.LANE_OBS_VS_FC_SHIFT),
        "enabled": True,
        "live_ws_book": False,
        "max_observation_age_seconds": None,
        "require_sky_agreement_a": False,
        "require_wind_agreement_a": False,
        "require_consistent_sat_mode_a": False,
    }
    plan_a = O.plan_obs_vs_fc_shift(
        conn_a, None, now_utc="2026-12-01T01:06:10Z", cfg=cfg_obs,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert len(plan_a["plans"]) == 1
    assert plan_a["plans"][0]["bucket"] == "22°C"
    assert plan_a["plans"][0]["sub_lane"] == O.SUB_LANE_A

    # --- 4) Dead OBS_A hold on '19°C' unlocks afternoon OBS_B entangled pair ('20°C'+'21°C') ---
    conn_ab, p0_sha_ab = _seed_store(tmp_path / "dead_a_unlocks_b", mu_fut_c=20.5, sigma_fut_c=0.45, evidence_hour=15)
    O.ensure_lane_schema(conn_ab)
    conn_ab.execute(
        """
        INSERT INTO obs_vs_fc_shift_lane_evaluation (
            evaluation_id, lane, sub_lane, station_id, event_date, bucket, side,
            evaluated_at_utc, local_hour, evidence_hour, rule_version, shadow_control,
            sent, filled_shares
        ) VALUES (
            'obs_a_dead_morning', 'obs_vs_fc_shift', 'A_morning_1b', 'ZUUU', '2026-12-01',
            '19°C', 'YES', '2026-12-01T02:05:00Z', 10, 10, 'v15', 0, 1, 6.0
        )
        """
    )
    conn_ab.commit()
    _insert_p1_envelope(
        conn_ab, checkpoint_id="p1_h15_entangled", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T07:05:00Z", fresh_until_utc="2026-12-01T09:05:00Z",
        evidence_hour=15, mu_fut_c=20.5, sigma_fut_c=0.52, tau=0.68,
        excluded_indices=[0, 1], hard_excluded="<=18°C,19°C", p0_root_sha=p0_sha_ab,
    )
    asks_b = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.36, "21°C": 0.38, "22°C": 0.12, "23°C": 0.03, ">=24°C": 0.01}
    bids_b = {b: max(0.01, round(v - 0.02, 2)) for b, v in asks_b.items()}
    _insert_ws_snapshot(
        conn_ab, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T07:06:00Z", asks=asks_b, bids=bids_b,
    )
    cfg_obs_b = {**cfg_obs, "require_consistent_sat_mode_bc": False}
    plan_b = O.plan_obs_vs_fc_shift(
        conn_ab, None, now_utc="2026-12-01T07:06:10Z", cfg=cfg_obs_b,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert len(plan_b["plans"]) == 2
    assert {p["bucket"] for p in plan_b["plans"]} == {"20°C", "21°C"}
    assert [p["pair_leg_index"] for p in plan_b["plans"]] == [1, 2]


def test_adversarial_redteam_pure_engineering_fixes(tmp_path, monkeypatch) -> None:
    """Regression suite for 4 deterministic engineering bugs caught during red-team audit:
    1) Falsy-zero `tau=0.0` pre-dawn MUST NOT teleport to `0.50` in `compute_seb_bsm_p1_joint_belief`,
       `effective_1b_caps`, or `select_seb_bsm_p1_action` (`TAKER_2B`);
    2) Missing `tau=None` / `hours_to_peak=None` outside legacy fallback hours (`[10..17]` / `[10..12]`)
       MUST fail closed under widened `[7..20]` / `[7..17]` outer windows;
    3) Non-terminal `seb_edge_stop` FOK order (`reconcile_required`) on another bucket MUST NOT block
       `obs_vs_fc_shift` Sub-lane A on an unrelated bucket;
    4) Out-of-order stale WS manifest fallback (`obs_ts < dq[-1][0]`) MUST NOT overwrite newer ask ring entries.
    """
    monkeypatch.setenv("PM_LIVE_WS_ASK_RING_PATH", "0")
    cfg_seb = strategy_lanes.lane_settings(strategy_lanes.LANE_SEB_EDGE_STOP)

    # 1) Exact pre-dawn tau=0.0 stays 0.0 (never teleports to 0.50!)
    probs_p1 = {b: p for b, p in zip(ORDERED_C, [0.02, 0.05, 0.12, 0.40, 0.36, 0.03, 0.02])}
    probs_ps = {b: p for b, p in zip(ORDERED_C, [0.02, 0.05, 0.12, 0.36, 0.40, 0.03, 0.02])}
    belief_dawn = S.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C,
        geometry=GEOM_C,
        p1_probabilities=probs_p1,
        p_seb=probs_ps,
        mu_fut_c=21.3,
        tau=0.0,
        p_peak_locked=0.70,
        peak_regime="FRONTAL_LOCK",
    )
    assert belief_dawn is not None
    assert belief_dawn["tau"] == 0.0
    eff_ask_dawn, _ = S.effective_1b_caps(
        cfg=cfg_seb, settlement_unit="F", local_hour=7, stake_usdc=3.0, tau=belief_dawn["tau"]
    )
    assert eff_ask_dawn == pytest.approx(0.76)
    book_2b = [
        {
            "bucket": b,
            "price_tick_size": 0.01,
            "ask_available": True,
            "ask_levels": [{"price": ak, "shares": 80.0}],
            "bid_levels": [{"price": max(0.01, round(ak - 0.02, 2)), "shares": 80.0}],
        }
        for b, ak in zip(ORDERED_C, [0.02, 0.05, 0.12, 0.32, 0.31, 0.05, 0.03])
    ]
    sel_dawn = S.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C,
        belief=belief_dawn,
        book_buckets=book_2b,
        hard_excluded_buckets=[],
        blocked_buckets=[],
        local_hour=7,
        settlement_unit="C",
        hours_to_peak=5.5,
        cfg=cfg_seb,
    )
    assert sel_dawn["selected"] is None  # TAKER_2B stays locked at tau=0.0 < 0.45!

    # 2) Missing metadata fail-closed outside legacy fallback hours, backward-compatible inside fallback hours
    assert (
        S.solar_tau_entry_refusal(tau=None, min_entry_tau=0.16, local_hour=7)
        == "entry_solar_tau_missing_outside_fallback_h7"
    )
    assert S.solar_tau_entry_refusal(tau=None, min_entry_tau=0.16, local_hour=11) is None
    assert (
        O.sublane_a_shift_horizon_refusal(
            zone=1, hours_to_peak=None, max_h2p_pos_a=5.4, max_h2p_neg_a=4.2, local_hour=7
        )
        == "shift_h2p_missing_outside_fallback_h7"
    )
    assert (
        O.sublane_a_shift_horizon_refusal(
            zone=1, hours_to_peak=None, max_h2p_pos_a=5.4, max_h2p_neg_a=4.2, local_hour=10
        )
        is None
    )

    # 3) Cross-lane `reconcile_required` FOK order on '19°C' does NOT block OBS_A on '22°C'
    monkeypatch.setattr(O, "assert_mos_current_root", lambda *a, **kw: None)
    monkeypatch.setattr(
        O,
        "open_buy_orders_on_station_day",
        lambda conn, st, d: [
            {
                "order_intent_id": "seb_int_other",
                "bucket": "19°C",
                "state": "reconcile_required",
                "lane": "seb_edge_stop",
                "post_only": False,
            }
        ],
    )
    conn_c, p0_sha_c = _seed_store(tmp_path / "inflight_decoupled", mu_fut_c=22.1, sigma_fut_c=0.45, evidence_hour=9)
    O.ensure_lane_schema(conn_c)
    _insert_p1_envelope(
        conn_c,
        checkpoint_id="p1_h10_dec",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T02:05:30Z",
        fresh_until_utc="2026-12-01T04:05:00Z",
        evidence_hour=10,
        mu_fut_c=22.1,
        sigma_fut_c=0.45,
        tau=0.36,
        p0_root_sha=p0_sha_c,
    )
    asks_a = {"<=18°C": 0.01, "19°C": 0.05, "20°C": 0.12, "21°C": 0.26, "22°C": 0.28, "23°C": 0.14, ">=24°C": 0.04}
    bids_a = {b: max(0.01, round(v - 0.02, 2)) for b, v in asks_a.items()}
    _insert_ws_snapshot(
        conn_c,
        seq=2,
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        observed_at="2026-12-01T02:06:00Z",
        asks=asks_a,
        bids=bids_a,
    )
    cfg_obs = {
        **strategy_lanes.lane_settings(strategy_lanes.LANE_OBS_VS_FC_SHIFT),
        "enabled": True,
        "live_ws_book": False,
        "max_observation_age_seconds": None,
        "require_sky_agreement_a": False,
        "require_wind_agreement_a": False,
        "require_consistent_sat_mode_a": False,
    }
    plan_ok = O.plan_obs_vs_fc_shift(
        conn_c, None, now_utc="2026-12-01T02:06:10Z", cfg=cfg_obs,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert len(plan_ok["plans"]) == 1 and plan_ok["plans"][0]["bucket"] == "22°C"

    # 4) Out-of-order stale WS manifest fallback never overwrites newer ring ask
    lane_common._LIVE_WS_ASK_RING.clear()
    try:
        b_hi = [{"bucket": "20°C", "ask_available": True, "ask_levels": [{"price": 0.45, "shares": 50.0}], "bid_levels": []}]
        b_lo = [{"bucket": "20°C", "ask_available": True, "ask_levels": [{"price": 0.22, "shares": 50.0}], "bid_levels": []}]
        b_stale = [{"bucket": "20°C", "ask_available": True, "ask_levels": [{"price": 0.44, "shares": 50.0}], "bid_levels": []}]
        lane_common.record_and_compute_live_ws_ask_drops(
            station_id="ZUUU", event_date="2026-12-18", buckets=b_hi, observed_at="2026-12-18T09:40:00Z"
        )
        lane_common.record_and_compute_live_ws_ask_drops(
            station_id="ZUUU", event_date="2026-12-18", buckets=b_lo, observed_at="2026-12-18T10:10:00Z"
        )
        lane_common.record_and_compute_live_ws_ask_drops(
            station_id="ZUUU", event_date="2026-12-18", buckets=b_stale, observed_at="2026-12-18T10:09:30Z"
        )
        dq = list(lane_common._LIVE_WS_ASK_RING[("ZUUU", "2026-12-18", "20°C")])
        assert dq[-1][1] == pytest.approx(0.22)
    finally:
        lane_common._LIVE_WS_ASK_RING.clear()


def test_l5b_dual_bucket_001_tick_cent_grid_walk_parity() -> None:
    """L5b: `dual_bucket_equal_payout_take` walks `<0.01` tick books by `0.01` (`1¢`) per step
    instead of `0.001` (`0.1¢`), sweeping sub-cent ask depth cleanly across both legs.
    """
    book1 = {
        "bucket": "20°C",
        "ask_available": True,
        "bid_available": True,
        "ask_levels": [{"price": 0.400, "shares": 2.0}, {"price": 0.405, "shares": 60.0}],
        "bid_levels": [{"price": 0.39, "shares": 30.0}],
    }
    book2 = {
        "bucket": "21°C",
        "ask_available": True,
        "bid_available": True,
        "ask_levels": [{"price": 0.380, "shares": 2.0}, {"price": 0.386, "shares": 60.0}],
        "bid_levels": [{"price": 0.37, "shares": 30.0}],
    }
    res = O.dual_bucket_equal_payout_take(
        book1,
        book2,
        3.00,
        tick_size_1=0.001,
        tick_size_2=0.001,
        walk_ticks=1,
        max_pair_cost=0.86,
        min_leg_ask=0.04,
        min_leg_depth_usdc=2.0,
        max_leg_notional_usdc=3.75,
        max_pair_notional_usdc=4.50,
    )
    assert res["refusal"] is None, res
    assert res["legs"][0]["limit_price"] == pytest.approx(0.41)
    assert res["legs"][1]["limit_price"] == pytest.approx(0.39)
    assert res["pair_cost_sum"] == pytest.approx(0.80)
    assert min(res["legs"][0]["shares"], res["legs"][1]["shares"]) > res["total_cost_usdc"]


def test_l5a_paused_seb_edge_stop_prewarms_live_ws_ask_ring_readonly(tmp_path, monkeypatch) -> None:
    """L5a: While `live_paused.flag` is active, `execute_seb_edge_stop` performs a strictly
    read-only WS snapshot sweep to keep `live_ws_ask_ring` populated (zero DB writes, zero orders),
    so unpausing 15 minutes later immediately detects a 60m falling-knife ask drop (`0s` blind window).
    """
    import hashlib
    import json
    from bayes_basket_target.market_ingress import MANIFEST_SCHEMA, _canonical

    ring_file = tmp_path / "live_ws_ask_ring_v1.json"
    monkeypatch.setenv("PM_LIVE_WS_ASK_RING_PATH", str(ring_file))
    lane_common._LIVE_WS_ASK_RING.clear()
    lane_common._LIVE_WS_RING_LOADED_PATH = None
    lane_common._LIVE_WS_RING_LAST_FLUSH_MONO = 0.0

    try:
        conn, _ = _seed_store(
            tmp_path / "paused_warm",
            mu_fut_c=20.2,
            sigma_fut_c=0.45,
            evidence_hour=13,
            decision_at_utc="2026-12-01T05:00:00Z",
            fresh_until_utc="2026-12-01T07:00:00Z",
            book_observed_at="2026-12-01T05:00:00Z",
        )
        reg_rows = [
            {
                "slug": f"zuuu-2026-12-01-{idx}",
                "event_date": "2026-12-01",
                "station_id": "ZUUU",
                "settlement_timezone": "Asia/Shanghai",
                "outcome": b_name,
                "yes_token": f"tok_ZUUU_{idx}",
                "market_id": f"mkt_{idx}",
                "lower": (None if idx == 0 else float(18 + idx)),
                "upper": (None if idx == len(ORDERED_C) - 1 else float(18 + idx)),
                "order_min_size": 5.0,
                "order_price_min_tick_size": 0.01,
            }
            for idx, b_name in enumerate(ORDERED_C)
        ]
        monkeypatch.setattr(
            lane_common,
            "_load_registry",
            lambda *a, **kw: {"ZUUU|2026-12-01": reg_rows},
        )
        S.ensure_lane_schema(conn)
        shard_dir = tmp_path / "market_ws_quote_shards"
        shard_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = tmp_path / "target_market_manifest.json"

        def _write_manifest(ask_20c: float, obs_at: str) -> None:
            asks_map = {
                "<=18°C": 0.02, "19°C": 0.08, "20°C": ask_20c,
                "21°C": 0.35, "22°C": 0.15, "23°C": 0.04, ">=24°C": 0.02,
            }
            quotes_by_token = {}
            for idx, b_name in enumerate(ORDERED_C):
                tok = f"tok_ZUUU_{idx}"
                pa = asks_map[b_name]
                pb = max(0.01, round(pa - 0.02, 2))
                quotes_by_token[tok] = {
                    "token_id": tok,
                    "side": "YES",
                    "best_ask": pa,
                    "best_bid": pb,
                    "asks": [{"price": pa, "size": 50.0}],
                    "bids": [{"price": pb, "size": 50.0}],
                    "book_observed_at": obs_at,
                    "created_at": obs_at,
                    "tick_size": 0.01,
                }
            nested = {
                "schema": MANIFEST_SCHEMA,
                "source": "official_polymarket_clob_websocket",
                "evidence_only": True,
                "authorizes_order": False,
                "state": "connected",
                "scope_key": "ZUUU|2026-12-01",
                "target_local_date": "2026-12-01",
                "expected_shards": 1,
                "active_shards": [0],
                "quote_storage": "inline_v1",
                "quotes_by_token": quotes_by_token,
            }
            nested["snapshot_sha256"] = hashlib.sha256(_canonical(nested)).hexdigest()
            manifest_path.write_text(
                json.dumps({"state": "connected", "scope_manifests": {"ZUUU|2026-12-01": nested}}),
                encoding="utf-8",
            )

        pause_flag = tmp_path / "live_paused.flag"
        pause_flag.write_text("paused\n", encoding="utf-8")
        _write_manifest(0.36, "2026-12-01T05:00:00Z")

        sent_orders: list = []
        rec_paused = S.execute_seb_edge_stop(
            conn,
            transport=_fill_transport(sent_orders),
            now_utc="2026-12-01T05:00:05Z",
            live_submit_authorized=True,
            settings={"enabled": True, "live_ws_book": True},
            ws_manifest_path=manifest_path,
            pause_flag_path=pause_flag,
        )
        assert rec_paused["state"] == "live_paused"
        assert rec_paused["evaluated"] == 0 and rec_paused["submitted"] == 0 and sent_orders == []
        n_eval_rows = conn.execute(f"SELECT COUNT(*) FROM {S.EVALUATION_TABLE}").fetchone()[0]
        assert n_eval_rows == 0
        assert ("ZUUU", "2026-12-01", "20°C") in lane_common._LIVE_WS_ASK_RING
        assert ring_file.is_file()

        # 15 minutes later (within [300s, 4500s] 60m ring window), 20°C crashes from 0.36 -> 0.16 (-0.20 delta):
        _write_manifest(0.16, "2026-12-01T05:15:00Z")
        root_now = lane_common._ws_manifest_root(manifest_path)
        snap_now = lane_common.live_ws_snapshot(
            conn,
            root_now,
            station_id="ZUUU",
            event_date="2026-12-01",
            now_utc="2026-12-01T05:15:05Z",
            include_listing_days=True,
        )
        assert snap_now is not None
        row_20c = next(r for r in snap_now["buckets"] if r["bucket"] == "20°C")
        assert row_20c["ask_drop_60m"] == pytest.approx(-0.20)
        assert S.low_price_falling_knife_penalty(
            ask_drop_60m=row_20c["ask_drop_60m"], best_ask=0.16, fk_k=0.35
        ) == pytest.approx(0.35 * 0.20 * (1.0 - 0.16))
    finally:
        lane_common._LIVE_WS_ASK_RING.clear()
        lane_common._LIVE_WS_RING_LOADED_PATH = None


def test_l3_near_peak_obs_a_refusal_cleanly_falls_through_to_obs_b(tmp_path, monkeypatch) -> None:
    """L3: When `tau in [0.45, 0.50)` and `hours_to_peak <= 1.5h` on a °C station,
    a non-zero Sub-lane A shift (`z_a = +1`) that refuses in Sub-lane A logs its refusal
    and seamlessly falls through on the same cycle to evaluate and plan Sub-lane B (`OBS_B`).
    When `hours_to_peak = 2.4h > 1.5h`, it does NOT fall through.
    """
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(O, "assert_mos_current_root", lambda *a, **kw: None)

    # P0 base mode in _seed_store is 21°C (0.42); mu_fut_c=21.75 shifts SEB mode to 22°C (z_a = +1).
    # Set rad_forcing_c=-0.15 (< -0.02) so Sub-lane A refuses with `sky_forcing_opposes`,
    # while market mode is 21°C (z_bc = 0) and 21°C+22°C asks = 0.42+0.36 = 0.78 <= 0.86!
    conn, p0_sha = _seed_store(tmp_path / "l3_ok", mu_fut_c=21.75, sigma_fut_c=0.52, evidence_hour=13)
    O.ensure_lane_schema(conn)
    _insert_p1_envelope(
        conn,
        checkpoint_id="p1_l3_nearpeak",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T05:05:00Z",
        fresh_until_utc="2026-12-01T07:05:00Z",
        evidence_hour=13,
        mu_fut_c=21.75,
        sigma_fut_c=0.52,
        tau=0.47,
        hours_to_peak=1.1,
        rad_forcing_c=-0.15,
        excluded_indices=[0, 1, 2],
        hard_excluded="<=18°C,19°C,20°C",
        p0_root_sha=p0_sha,
    )
    asks = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.01, "21°C": 0.42, "22°C": 0.36, "23°C": 0.12, ">=24°C": 0.03}
    bids = {b: max(0.01, round(v - 0.02, 2)) for b, v in asks.items()}
    _insert_ws_snapshot(
        conn, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T05:06:00Z", asks=asks, bids=bids,
    )
    cfg = {
        **strategy_lanes.lane_settings(strategy_lanes.LANE_OBS_VS_FC_SHIFT),
        "enabled": True,
        "live_ws_book": False,
        "max_observation_age_seconds": None,
        "require_consistent_sat_mode_a": False,
        "require_consistent_sat_mode_bc": False,
        "require_sky_agreement_a": True,
    }
    res = O.plan_obs_vs_fc_shift(
        conn, None, now_utc="2026-12-01T05:06:10Z", cfg=cfg,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert len(res["plans"]) == 2
    assert all(p["sub_lane"] == O.SUB_LANE_B for p in res["plans"])
    assert {p["bucket"] for p in res["plans"]} == {"21°C", "22°C"}
    a_evals = [e for e in res["evaluations"] if e["sub_lane"] == O.SUB_LANE_A]
    assert len(a_evals) == 1 and str(a_evals[0]["refusal"]).startswith("sky_forcing_opposes")

    # Converse guard: when tau = 0.40 (< min_tau_b=0.45), Sub-lane B MUST NOT open!
    conn_far, p0_sha_far = _seed_store(tmp_path / "l3_far", mu_fut_c=21.75, sigma_fut_c=0.52, evidence_hour=13)
    O.ensure_lane_schema(conn_far)
    _insert_p1_envelope(
        conn_far,
        checkpoint_id="p1_l3_far",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T05:05:00Z",
        fresh_until_utc="2026-12-01T07:05:00Z",
        evidence_hour=13,
        mu_fut_c=21.75,
        sigma_fut_c=0.52,
        tau=0.40,
        hours_to_peak=2.4,
        rad_forcing_c=-0.15,
        excluded_indices=[0, 1, 2],
        hard_excluded="<=18°C,19°C,20°C",
        p0_root_sha=p0_sha_far,
    )
    _insert_ws_snapshot(
        conn_far, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T05:06:00Z", asks=asks, bids=bids,
    )
    res_far = O.plan_obs_vs_fc_shift(
        conn_far, None, now_utc="2026-12-01T05:06:10Z", cfg=cfg,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert res_far["plans"] == []


def test_l1_obs_b_half_filled_pair_completes_missing_leg2_then_locks(tmp_path, monkeypatch) -> None:
    """L1 (OBS_B): When thinner Leg 1 fills and thicker Leg 2 FOK-kills on Cycle 1:
    - Cycle 2 (+2s < 5s) enforces `fok_retry_wait` instead of locking station-day as `held`;
    - Cycle 3 (+8s >= 5s) completes ONLY missing Leg 2 under the exact original `pair_group_id`;
    - Cycle 4 (+20s) sees both legs filled (`completed_pair_b == True`) and skips `held`.
    """
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(O, "assert_mos_current_root", lambda *a, **kw: None)

    conn, p0_sha = _seed_store(tmp_path / "l1_obs_b", mu_fut_c=20.55, sigma_fut_c=0.52, evidence_hour=15)
    O.ensure_lane_schema(conn)
    _insert_p1_envelope(
        conn,
        checkpoint_id="p1_l1_obsb",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T07:05:00Z",
        fresh_until_utc="2026-12-01T09:05:00Z",
        evidence_hour=15,
        mu_fut_c=20.55,
        sigma_fut_c=0.52,
        tau=0.70,
        hours_to_peak=0.0,
        excluded_indices=[0, 1],
        hard_excluded="<=18°C,19°C",
        p0_root_sha=p0_sha,
    )
    # 20°C (tok_ZUUU_2) thinner depth 10 sh ($3.60) sent first; 21°C (tok_ZUUU_3) thicker 40 sh ($16.80) sent second!
    asks = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.36, "21°C": 0.42, "22°C": 0.12, "23°C": 0.03, ">=24°C": 0.01}
    bids = {b: max(0.01, round(v - 0.02, 2)) for b, v in asks.items()}
    _insert_ws_snapshot(
        conn, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T07:06:00Z", asks=asks, bids=bids,
        depths={"20°C": 10.0, "21°C": 40.0},
    )
    cfg = {
        **strategy_lanes.lane_settings(strategy_lanes.LANE_OBS_VS_FC_SHIFT),
        "enabled": True,
        "live_ws_book": False,
        "max_observation_age_seconds": None,
        "require_consistent_sat_mode_bc": False,
        "fok_retry_seconds": 5.0,
    }
    sent_calls: list = []
    fill_helper_obs = _fill_transport(sent_calls, fill=True)

    def half_fill_transport(path, payload):
        if len(sent_calls) == 1:
            sent_calls.append((path, payload))
            return {"ok": False, "error": "order couldn't be fully filled. FOK orders are fully filled or killed."}
        return fill_helper_obs(path, payload)

    r1 = O.execute_obs_vs_fc_shift(
        conn, None, transport=half_fill_transport, now_utc="2026-12-01T07:06:05Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert r1["planned"] == 2 and r1["filled"] == 1 and len(sent_calls) == 2
    pair_gid_orig = r1["receipts"][0]["pair_group_id"]
    assert pair_gid_orig

    # +2s (< 5s FOK cooldown): throttled by fok_retry_wait, NOT held!
    r2 = O.execute_obs_vs_fc_shift(
        conn, None, transport=half_fill_transport, now_utc="2026-12-01T07:06:07Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert r2["planned"] == 0 and r2["skipped"].get("fok_retry_wait") == 1

    # +8s (>= 5s): completes ONLY missing 21°C Leg 2 under original pair_group_id!
    r3 = O.execute_obs_vs_fc_shift(
        conn, None, transport=half_fill_transport, now_utc="2026-12-01T07:06:13Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert r3["planned"] == 1 and r3["filled"] == 1 and len(sent_calls) == 3
    assert r3["receipts"][0]["bucket"] == "21°C"
    assert r3["receipts"][0]["pair_group_id"] == pair_gid_orig

    # +20s: both legs now filled -> locked as held!
    r4 = O.execute_obs_vs_fc_shift(
        conn, None, transport=half_fill_transport, now_utc="2026-12-01T07:06:25Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert r4["planned"] == 0 and r4["skipped"].get("held") == 1


def test_l1_seb_2b_half_fill_leg2_completion_and_stranded_single_leg_stop_loss(tmp_path, monkeypatch) -> None:
    """L1 (SEB_2B):
    Path A: Half-filled `TAKER_2B` pair completes missing Leg 2 after 5s FOK cooldown under
            the same `pair_group_id`, after which `_open_own_positions` skips the complete 2-leg pair.
    Path B: When Leg 2 ask jumps so `px1 + px2 > 0.85` (cannot complete), the stranded 1-leg position
            is INCLUDED in `_open_own_positions`; on the next `evidence_hour` when Leg 1 becomes
            `hard_excluded` dead with `0.18` bid, `_run_stop_loss_pass` triggers `SELL_STOP` and
            salvages the bid value!
    """
    from bayes_basket_target import exit_orders

    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(S, "assert_mos_current_root", lambda *a, **kw: None)

    asks_2b = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.35, "21°C": 0.38, "22°C": 0.12, "23°C": 0.05, ">=24°C": 0.03}
    bids_2b = {b: max(0.01, round(v - 0.02, 2)) for b, v in asks_2b.items()}
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "enable_2b_cover": True,
        "fok_retry_seconds": 5.0,
    }

    # --- Path A: Half-fill -> +2s fok_retry_cooldown -> +8s completes Leg 2 -> integrated pair locked ---
    conn_a, _ = _seed_store(
        tmp_path / "seb_2b_comp",
        mu_fut_c=20.58, sigma_fut_c=0.52, tau=0.80, cooling_from_peak_c=0.45,
        evidence_hour=13, decision_at_utc="2026-12-01T05:05:00Z",
        fresh_until_utc="2026-12-01T07:05:00Z", book_observed_at="2026-12-01T05:06:00Z",
        hard_excluded="<=18°C,19°C", excluded_indices=[0, 1],
        asks=asks_2b, bids=bids_2b, depths={"20°C": 8.0, "21°C": 40.0},  # 20°C thinner -> sent first!
    )
    sent_a: list = []
    fill_helper_a = _fill_transport(sent_a, fill=True)

    def seb_half_fill_tx(path, payload):
        if len(sent_a) == 1:
            sent_a.append((path, payload))
            return {"ok": False, "error": "order couldn't be fully filled. FOK orders are fully filled or killed."}
        return fill_helper_a(path, payload)

    ra1 = S.execute_seb_edge_stop(
        conn_a, transport=seb_half_fill_tx, now_utc="2026-12-01T05:06:05Z",
        live_submit_authorized=True, settings=cfg, admission=lambda s, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert ra1["planned"] == 2 and ra1["filled"] == 1 and len(sent_a) == 2
    # Stranded 1-leg position IS visible in _open_own_positions before Leg 2 completes!
    open_mid = S._open_own_positions(conn_a, now_utc="2026-12-01T05:06:06Z", lookback_days=1)
    assert len(open_mid) == 1 and open_mid[0]["bucket"] == "20°C"

    # +2s: fok_retry_cooldown
    ra2 = S.execute_seb_edge_stop(
        conn_a, transport=seb_half_fill_tx, now_utc="2026-12-01T05:06:07Z",
        live_submit_authorized=True, settings=cfg, admission=lambda s, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert ra2["planned"] == 0 and ra2["skipped"].get("fok_retry_cooldown") == 1

    # +8s: completes 21°C Leg 2 under original pair_group_id!
    ra3 = S.execute_seb_edge_stop(
        conn_a, transport=seb_half_fill_tx, now_utc="2026-12-01T05:06:13Z",
        live_submit_authorized=True, settings=cfg, admission=lambda s, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert ra3["planned"] == 1 and ra3["filled"] == 1 and len(sent_a) == 3
    assert ra3["receipts"][0]["bucket"] == "21°C"
    # Now both legs are filled -> excluded from single-leg stop-loss & locked on station-day!
    assert S._open_own_positions(conn_a, now_utc="2026-12-01T05:06:20Z", lookback_days=1) == []
    ra4 = S.execute_seb_edge_stop(
        conn_a, transport=seb_half_fill_tx, now_utc="2026-12-01T05:06:20Z",
        live_submit_authorized=True, settings=cfg, admission=lambda s, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert ra4["planned"] == 0 and ra4["skipped"].get("already_filled_station_day") == 1

    # --- Path B: Half-fill -> Leg 2 jumps above 0.85 cap -> Next hour Leg 1 dies -> SELL_STOP salvages Leg 1! ---
    conn_b, p0_sha_b = _seed_store(
        tmp_path / "seb_2b_stop",
        mu_fut_c=20.58, sigma_fut_c=0.52, tau=0.80, cooling_from_peak_c=0.45,
        evidence_hour=13, decision_at_utc="2026-12-01T05:05:00Z",
        fresh_until_utc="2026-12-01T07:05:00Z", book_observed_at="2026-12-01T05:06:00Z",
        hard_excluded="<=18°C,19°C", excluded_indices=[0, 1],
        asks=asks_2b, bids=bids_2b, depths={"20°C": 8.0, "21°C": 40.0},
    )
    sent_b: list = []
    fill_helper_b = _fill_transport(sent_b, fill=True)

    def seb_stop_tx(path, payload):
        if len(sent_b) == 1:
            sent_b.append((path, payload))
            return {"ok": False, "error": "order couldn't be fully filled. FOK orders are fully filled or killed."}
        return fill_helper_b(path, payload)

    rb1 = S.execute_seb_edge_stop(
        conn_b, transport=seb_stop_tx, now_utc="2026-12-01T05:06:05Z",
        live_submit_authorized=True, settings=cfg, admission=lambda s, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rb1["filled"] == 1  # 20°C filled at 0.38, 21°C FOK-killed!

    # 21°C ask jumps to 0.56 (0.38 + 0.56 = 0.94 > 0.85) -> Cycle 2 refuses completion & does NOT buy another bucket!
    asks_jump = {**asks_2b, "21°C": 0.56}
    bids_jump = {b: max(0.01, round(v - 0.02, 2)) for b, v in asks_jump.items()}
    _insert_ws_snapshot(
        conn_b, seq=3, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T05:06:15Z", asks=asks_jump, bids=bids_jump,
    )
    rb2 = S.execute_seb_edge_stop(
        conn_b, transport=seb_stop_tx, now_utc="2026-12-01T05:06:20Z",
        live_submit_authorized=True, settings=cfg, admission=lambda s, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rb2["planned"] == 0 and any(r.startswith("pair_cost_above_cap") for r in rb2["refusals"])

    # Next hour (ev_hour=14): T_max climbs to 21.1°C so 20°C enters hard_excluded_buckets while bid=0.18!
    _insert_p1_envelope(
        conn_b,
        checkpoint_id="p1_h14_20dead",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T06:02:00Z",
        fresh_until_utc="2026-12-01T08:02:00Z",
        evidence_hour=14,
        mu_fut_c=21.4,
        sigma_fut_c=0.40,
        tau=0.90,
        hours_to_peak=0.0,
        excluded_indices=[0, 1, 2],
        hard_excluded="<=18°C,19°C,20°C",
        p0_root_sha=p0_sha_b,
    )
    asks_h14 = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.21, "21°C": 0.88, "22°C": 0.10, "23°C": 0.02, ">=24°C": 0.01}
    bids_h14 = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.18, "21°C": 0.85, "22°C": 0.08, "23°C": 0.01, ">=24°C": 0.01}
    _insert_ws_snapshot(
        conn_b, seq=4, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T06:03:00Z", asks=asks_h14, bids=bids_h14,
    )
    held_sh_20 = S._open_own_positions(conn_b, now_utc="2026-12-01T06:03:05Z", lookback_days=1)[0]["bought_shares"]
    rb3 = S.execute_seb_edge_stop(
        conn_b,
        transport=seb_stop_tx,
        now_utc="2026-12-01T06:03:10Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda s, c: {"admitted": True},
        pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": float(held_sh_20)},
    )
    assert rb3["stop_loss"]["triggered"] == 1 and rb3["stop_loss"]["filled"] == 1
    assert rb3["stop_loss"]["receipts"][0]["bucket"] == "20°C"
    assert rb3["stop_loss"]["receipts"][0]["action"] == S.ACTION_SELL_STOP

