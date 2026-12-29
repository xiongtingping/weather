"""Permanent anti-drift regression tests for Option-1 live strategy & multi-point L2 replay judges.

Locks down all 5 historical conflict root causes found in the 2026-12-19 zero-drift audit:
  1. `match_hours` slot-H clock parity (routine `:40–:56` METARs on US ASOS F / MMMX / EU stations
     map to slot `H`, `ev_h == H`, `lag == 0`, NEVER truncated to `H-1` by `int(loc.hour)`).
  2. Strict `max_evidence_lag_hours` enforcement across ALL sub-checkpoints `sub in (0, 1, 2)`
     (zero hardcoded `sub == 0` `H-1` bypass).
  3. `materialize_book_rows` attaches `ask_drop_60m` so `select_seb_bsm_p1_action` evaluates
     `falling_knife_low_px_k` natively ONCE (zero omission, zero double-counting) and preserves
     native `TAKER_1B -> TAKER_2B` fallthrough.
  4. Both `replay_live_regime_clob` and `optimize_joint_portfolio_l2` share the exact same
     canonical `resolve_checkpoint_evidence_hour`, `materialize_book_rows`, `attach_joint_auxiliary_fields`,
     `disagree_penalty_k`, and `max_evidence_lag_hours` contracts.
  5. Option-1 live config invariants in `config/trading/strategy_lanes_v1.json` and
     `bayes_basket_target/seb_edge_stop_lane.py`.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target.mos_increment_likelihood import finite_geometry
from bayes_basket_target.strategy_lanes import load_strategy_lanes
import optimize_joint_portfolio_l2 as jpl2
import replay_live_regime_clob as rlc


def test_option1_strategy_config_and_kernel_invariants() -> None:
    lanes = load_strategy_lanes()["lanes"]
    cfg = lanes["seb_edge_stop"]
    assert cfg["brake_mode"] == "p1_entropy_brake"
    assert cfg["brake_entropy_c"] == pytest.approx(0.025)
    assert cfg["disagree_penalty_k"] == pytest.approx(0.0)
    assert cfg["stop_policy"] == "p1_bid_net"
    assert cfg["require_bayes_product_dominance_1b"] is True
    assert cfg["steady_min_kelly_f"] == pytest.approx(0.28)
    assert cfg["falling_knife_low_px_k"] == pytest.approx(0.35)
    assert "falling_knife_low_px_anchor" not in cfg
    assert cfg["min_entry_tau"] == pytest.approx(0.25)
    assert cfg["max_entry_hours_to_peak"] == pytest.approx(0.0)
    assert cfg["min_ask"] == pytest.approx(0.01)
    assert cfg["min_model_confirm_edge"] == pytest.approx(0.0)
    assert cfg["max_ask"] == pytest.approx(0.85)
    assert cfg["max_leg_notional_usdc"] == pytest.approx(4.5)
    assert cfg["kelly_sizing_enabled"] is False
    assert cfg["max_evidence_lag_hours"] == 0
    assert cfg["dedup_mode"] == "none"
    for retired_seb_key in (
        "open_peak_edge_floor", "brake_lcb_lambda", "brake_var_c0", "brake_center_c1",
        "edge_catalyst", "edge_surge", "edge_steady", "edge_late_lock",
        "tau_prepeak_penalty_k", "tau_prepeak_anchor",
        "knife_edge_penalty_k", "uncensored_sigma_penalty_k",
        "steady_ask_depth_wall_k", "prepeak_horizon_penalty_k",
        "f_afternoon_max_ask", "f_afternoon_min_tau", "late_lock_min_tau",
    ):
        assert retired_seb_key not in cfg

    cfg_obs = lanes["obs_vs_fc_shift"]
    assert cfg_obs["enable_sub_lane_b"] is False
    assert cfg_obs["allowed_units_a"] == ["C", "F"]
    assert cfg_obs["min_tau_pos_a"] == pytest.approx(0.25)
    assert cfg_obs["min_tau_neg_a"] == pytest.approx(0.25)
    assert cfg_obs["max_tau_a"] == pytest.approx(0.55)
    assert cfg["mode_inversion_1b_bayes_kelly_bypass"] is True
    assert cfg_obs["min_kelly_f_a"] == pytest.approx(0.15)
    assert cfg_obs["min_seb_edge_a"] == pytest.approx(0.0)
    assert cfg_obs["min_ask_a"] == pytest.approx(0.01)
    assert cfg_obs["logit_market_prior_lambda_a"] == pytest.approx(0.0)
    assert cfg_obs["enable_p0_variance_precision_ratio_a"] is True
    assert cfg_obs["p0_variance_cap_at_bucket_width_a"] is True
    assert cfg_obs["cold_upper_cushion_sigma_k_a"] == pytest.approx(0.45)
    assert cfg_obs["forbid_open_tail_bucket_a"] is True
    assert cfg_obs["taker_require_min_order_shares_a"] is True
    assert cfg_obs["max_ask_a"] == pytest.approx(0.85)
    assert cfg["pair_min_leg_ask"] == pytest.approx(0.01)
    assert cfg["enable_zero_magic_2b_v_bracket"] is True
    assert cfg["logit_market_prior_lambda_2b"] == pytest.approx(0.0)
    assert cfg["min_pair_p_exec"] == pytest.approx(0.0)
    assert cfg["min_leg_p_exec_2b"] == pytest.approx(0.0)
    assert cfg["min_pair_share_ev_roi_2b"] == pytest.approx(0.0)
    assert cfg_obs["min_tau_b"] == pytest.approx(0.45)
    assert cfg_obs["min_kelly_f_b"] == pytest.approx(0.25)
    assert cfg_obs["require_zone_zero_b"] is False
    assert cfg_obs["use_pure_p1_b"] is True
    assert cfg_obs["dedup_mode"] == "decouple_a_yield_b"
    assert cfg_obs["max_upper_tail_prob_b"] == pytest.approx(0.15)
    assert cfg_obs["max_bypassed_b0_mass_b"] == pytest.approx(0.22)
    assert cfg_obs["max_leg_spread_b"] == pytest.approx(0.10)
    assert cfg_obs["forbid_cold_underdog_b"] is True
    assert cfg_obs["kelly_sizing_enabled"] is False
    for retired_obs_key in (
        "max_h2p_pos_a", "max_h2p_neg_a", "tau_edge_k_a", "tau_mature_a",
        "min_seb_edge_10h_a", "near_peak_tau_b", "near_peak_h2p_b",
        "min_entangle_ratio_b", "min_leg_prob_b",
    ):
        assert retired_obs_key not in cfg_obs

    # Open-peak continuous upstream-probability floor: 0.145 * (1 - eff_peak_locked)
    assert seb_lane.open_peak_edge_floor(p_peak_locked=0.0, open_edge=0.145) == pytest.approx(0.145)
    assert seb_lane.open_peak_edge_floor(p_peak_locked=0.60, open_edge=0.145) == pytest.approx(0.058)
    assert seb_lane.open_peak_edge_floor(p_peak_locked=1.0, open_edge=0.145) == pytest.approx(0.0)
    assert seb_lane.open_peak_edge_floor(
        p_peak_locked=0.85, peak_regime="NOCTURNAL_WARM_ADV", open_edge=0.145
    ) == pytest.approx(0.145)
    assert seb_lane.open_peak_edge_floor(
        p_peak_locked=0.85, post_pk_adv=0.08, open_edge=0.145
    ) == pytest.approx(0.145)

    # P1-anchored formula: max(0, P1 - 0.25 * |P1 - P_seb|) (NOT min(P1, P_seb))
    ordered = ["<=18°C", "19°C", "20°C", ">=21°C"]
    geom = finite_geometry(ordered, {"<=18°C": [None, 18.5], "19°C": [18.5, 19.5], "20°C": [19.5, 20.5], ">=21°C": [20.5, None]})
    j = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered,
        geometry=geom,
        p1_probabilities={"<=18°C": 0.05, "19°C": 0.55, "20°C": 0.30, ">=21°C": 0.10},
        p_seb={"<=18°C": 0.05, "19°C": 0.35, "20°C": 0.50, ">=21°C": 0.10},
        mu_fut_c=19.4,
        tau=0.50,
    )
    assert j is not None
    assert j["p_exec"]["19°C"] == pytest.approx(0.55 - 0.25 * 0.20, abs=1e-6)
    assert j["p_exec"]["20°C"] == pytest.approx(0.30 - 0.25 * 0.20, abs=1e-6)

    # Seller-wall elasticity strictly STEADY-only; Kelly floor covers ALL 3 regimes
    assert seb_lane.steady_ask_depth_wall_penalty(seb_regime=seb_lane.REGIME_SURGE_SWING, ask_depth_usdc=80.0, stake_usdc=3.0, wall_k=0.08) == 0.0
    assert seb_lane.steady_ask_depth_wall_penalty(seb_regime=seb_lane.REGIME_LOCK_CAP, ask_depth_usdc=80.0, stake_usdc=3.0, wall_k=0.08) == 0.0
    assert seb_lane.steady_ask_depth_wall_penalty(seb_regime=seb_lane.REGIME_STEADY, ask_depth_usdc=80.0, stake_usdc=3.0, wall_k=0.08) > 0.0
    for reg in (seb_lane.REGIME_STEADY, seb_lane.REGIME_LOCK_CAP, seb_lane.REGIME_SURGE_SWING):
        assert seb_lane.steady_min_kelly_edge_floor(seb_regime=reg, best_ask=0.30, min_kelly_f=0.28) == pytest.approx(0.196, abs=1e-6)


def test_match_hours_clock_maps_asos_and_mmmx_routine_reports_to_slot_h() -> None:
    tz_ny = ZoneInfo("America/New_York")
    tz_mx = ZoneInfo("America/Mexico_City")
    d_obj = datetime(2026, 10, 15).date()

    # KLGA routine METAR at 09:53 local MUST match slot H=10 by 10:03, 10:25, and 10:45
    klga_953 = datetime(2026, 10, 15, 9, 53, tzinfo=tz_ny).timestamp()
    for minute in (3, 25, 45):
        cutoff = datetime(2026, 10, 15, 10, minute, tzinfo=tz_ny).timestamp() - 60.0
        assert rlc._matched_metar_hour_asof([klga_953], d_obj=d_obj, tz=tz_ny, H=10, cutoff_ts=cutoff) == 10

    # MMMX routine METAR at 10:42 local MUST match slot H=11 by 11:03
    mmmx_1042 = datetime(2026, 10, 15, 10, 42, tzinfo=tz_mx).timestamp()
    cutoff_mx = datetime(2026, 10, 15, 11, 3, tzinfo=tz_mx).timestamp() - 60.0
    assert rlc._matched_metar_hour_asof([mmmx_1042], d_obj=d_obj, tz=tz_mx, H=11, cutoff_ts=cutoff_mx) == 11

    # Half-hour :30 report MUST NOT be stolen prematurely by next hour H=11 (belongs to H=10)
    eham_1030 = datetime(2026, 10, 15, 10, 30, tzinfo=tz_ny).timestamp()
    cutoff_early = datetime(2026, 10, 15, 11, 3, tzinfo=tz_ny).timestamp() - 60.0
    assert rlc._matched_metar_hour_asof([eham_1030], d_obj=d_obj, tz=tz_ny, H=11, cutoff_ts=cutoff_early) == 10


def test_resolve_checkpoint_evidence_hour_strictly_enforces_max_lag_without_sub0_bypass() -> None:
    key_sub0 = ("ZGGG", "2026-10-15", 10, 0)
    key_sub1 = ("ZGGG", "2026-10-15", 10, 1)
    stale_bk = {"matched_metar_h": 9, "last_metar_h": 9}
    fresh_bk = {"matched_metar_h": 10, "last_metar_h": 9}  # ASOS-style case where old int(loc.hour) broke!

    # max_lag=0 MUST reject stale H-1 even at sub=0 (no hardcoded sub==0 bypass!)
    assert rlc.resolve_checkpoint_evidence_hour(stale_bk, key=key_sub0, max_evidence_lag_hours=0) is None
    assert rlc.resolve_checkpoint_evidence_hour(stale_bk, key=key_sub1, max_evidence_lag_hours=0) is None
    # max_lag=1 admits lag=1 cleanly
    assert rlc.resolve_checkpoint_evidence_hour(stale_bk, key=key_sub0, max_evidence_lag_hours=1) == 9
    # `matched_metar_h` takes precedence over broken `last_metar_h`
    assert rlc.resolve_checkpoint_evidence_hour(fresh_bk, key=key_sub0, max_evidence_lag_hours=0) == 10


def test_materialize_book_rows_and_joint_helpers_shared_with_zero_double_count() -> None:
    ordered = ["<=19°C", "20°C", "21°C", ">=22°C"]
    bk = {
        "ticks": (0.01, 0.01, 0.01, 0.01),
        "ask_lvls": (((0.05, 50.0),), ((0.28, 50.0),), ((0.40, 50.0),), ((0.14, 50.0),)),
        "bid_lvls": (((0.03, 50.0),), ((0.25, 50.0),), ((0.37, 50.0),), ((0.11, 50.0),)),
        "ask_drop_60m": (0.0, -0.15, -0.02, 0.0),
    }
    rows_rlc = rlc.materialize_book_rows(ordered, bk)
    rows_jp = jpl2._materialize_book_rows(ordered, bk)
    assert rows_rlc == rows_jp
    assert rows_rlc[1]["ask_drop_60m"] == pytest.approx(-0.15)
    assert jpl2.resolve_live_disagree_penalty_k() == rlc.resolve_live_disagree_penalty_k() == pytest.approx(0.0)
    assert jpl2.resolve_live_brake_config()["brake_mode"] == rlc.resolve_live_brake_config()["brake_mode"] == "p1_entropy_brake"
    assert jpl2.resolve_live_brake_config()["brake_entropy_c"] == rlc.resolve_live_brake_config()["brake_entropy_c"] == pytest.approx(0.025)
    assert jpl2.resolve_live_max_evidence_lag_hours() == rlc.resolve_live_max_evidence_lag_hours() == 0

    # Verify native falling-knife penalty fires ONCE inside select_seb_bsm_p1_action
    geom = finite_geometry(ordered, {"<=19°C": [None, 19.5], "20°C": [19.5, 20.5], "21°C": [20.5, 21.5], ">=22°C": [21.5, None]})
    j = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered,
        geometry=geom,
        p1_probabilities={"<=19°C": 0.05, "20°C": 0.55, "21°C": 0.30, ">=22°C": 0.10},
        p_seb={"<=19°C": 0.05, "20°C": 0.55, "21°C": 0.30, ">=22°C": 0.10},
        mu_fut_c=20.0,
        tau=0.50,
    )
    j = rlc.attach_joint_auxiliary_fields(
        j,
        {"tau": 0.50, "hours_to_peak": 2.0, "p_peak_locked": 0.40, "peak_regime": "NORMAL_SOLAR", "post_pk_adv": 0.0, "rmax_c": 19.5, "raw_cool_c": 0.0, "p0_mu_c": 20.1},
    )
    assert j is not None and j["rmax_c"] == pytest.approx(19.5) and j["p0_mu_c"] == pytest.approx(20.1)
    cfg = {
        **load_strategy_lanes()["lanes"]["seb_edge_stop"],
        "enable_2b_cover": False,
        "steady_min_kelly_f": 0.0,
        "mode_inversion_1b_veto_to_2b": False,
    }
    res = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=j, book_buckets=rows_rlc, local_hour=13, cfg=cfg
    )
    expected_fk = round(0.35 * 0.15 * (1.0 - 0.28), 6)
    assert res["selected"] is not None
    assert res["selected"]["falling_knife_penalty"] == pytest.approx(expected_fk, abs=1e-6)
    assert res["selected"]["req_edge"] >= expected_fk


def test_active_l2_panel_manifest_matches_production_seb_artifact() -> None:
    import build_live_regime_l2_v29_panel as sync_mod

    active = sync_mod.resolve_active_seb_artifact()
    assert sync_mod.CURRENT_MANIFEST_JSON.exists(), "live_regime_l2_clob_current.json missing"
    cur = json.loads(sync_mod.CURRENT_MANIFEST_JSON.read_text(encoding="utf-8"))
    assert cur["posterior_version"] in {
        active["posterior_version"],
        active.get("artifact_posterior_version", active["posterior_version"]),
    }
    assert cur["artifact_sha256"] == active["expected_sha256"]
    assert Path(cur["panel_path"]).exists()
    assert rlc.DEFAULT_CACHE_PKL.is_symlink() or rlc.DEFAULT_CACHE_PKL.exists()
    assert jpl2.CACHE_PKL == rlc.DEFAULT_CACHE_PKL
    resolved = sync_mod.sync_active_l2_panel(auto_rebuild=False)
    assert resolved == Path(cur["panel_path"])


def test_l2_panel_builder_fails_closed_on_unsupported_feature_profile(tmp_path: Path) -> None:
    import build_live_regime_l2_v29_panel as sync_mod
    from unittest.mock import patch

    fake_art = tmp_path / "p0_seb_bayes_v99.json"
    fake_art.write_text(json.dumps({"posterior_version": "p0_seb_bayes_v99", "content_sha256": "abc", "feature_profile": "v99_future_unknown"}))
    with patch("bayes_basket_target.seb_bayes_p1.validate_artifact", return_value={"posterior_version": "p0_seb_bayes_v99", "content_sha256": "abc", "feature_profile": "v99_future_unknown"}):
        with pytest.raises(RuntimeError, match="unsupported_feature_profile_for_l2_panel_builder"):
            sync_mod.build_l2_panel_for_artifact(artifact_path=fake_art)


def test_optimize_joint_portfolio_enforces_obs_vs_p0_sign_parity() -> None:
    """`optimize_joint_portfolio_l2` must match `obs_vs_fc_shift_lane` `min_abs_obs_vs_p0_b_a` sign guard."""
    ordered = ["<=18°C", "19°C", "20°C", ">=21°C"]
    geom = finite_geometry(
        ordered,
        {"<=18°C": [None, 18.5], "19°C": [18.5, 19.5], "20°C": [19.5, 20.5], ">=21°C": [20.5, None]},
    )
    day = "2026-10-17"
    st = "ZHHH"
    H, sub = 12, 0
    bk = {
        "ticks": (0.01, 0.01, 0.01, 0.01),
        "asks": (0.05, 0.25, 0.50, 0.10),
        "bids": (0.03, 0.23, 0.48, 0.08),
        "ask_lvls": (((0.05, 50.0),), ((0.25, 50.0),), ((0.50, 50.0),), ((0.10, 50.0),)),
        "bid_lvls": (((0.03, 50.0),), ((0.23, 50.0),), ((0.48, 50.0),), ((0.08, 50.0),)),
        "bid_depth_sh": (50.0, 50.0, 50.0, 50.0),
        "ask_drop_60m": (0.0, 0.0, 0.0, 0.0),
        "local_minute": 3,
    }
    fr = {
        "tau": 0.35, "hours_to_peak": 3.0, "p_peak_locked": 0.20, "peak_regime": "NORMAL_SOLAR",
        "post_pk_adv": 0.0, "rmax_c": 18.0, "raw_cool_c": 0.0, "p0_mu_c": 20.0,
        "delta_total_c": 0.05, "mu_fut_c": 19.0, "rad_forcing_c": -0.10, "wind_forcing_c": 0.0,
        "sigma_fut_c": 1.0, "snow_melt_pin": 0.0,
    }
    panel = {
        "frames": {(st, day, H): fr},
        "mp_books": {(st, day, H, sub): bk},
        "sd_meta": {(st, day): {
            "ordered": ordered, "geom": geom,
            "p0_probs": {"<=18°C": 0.05, "19°C": 0.25, "20°C": 0.55, ">=21°C": 0.15},
            "is_int": True, "unit": "C", "winner": 1, "season": "AUTUMN",
        }},
    }

    joint = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered,
        geometry=geom,
        p1_probabilities={"<=18°C": 0.05, "19°C": 0.55, "20°C": 0.30, ">=21°C": 0.10},
        p_seb={"<=18°C": 0.05, "19°C": 0.55, "20°C": 0.30, ">=21°C": 0.10},
        mu_fut_c=19.2,
        tau=0.35,
    )

    def _run_with_obs_vs_p0(val: float) -> dict:
        jc = {(st, day, H, sub): {
            "fr": fr, "ev_h": H, "ex_set": set(), "hard_ex": [], "hard_ex_set": set(),
            "p1_vec": [0.05, 0.55, 0.30, 0.10],
            "pseb_vec": [0.05, 0.55, 0.30, 0.10],
            "joint": joint,
            "reading": {
                "state": "complete", "min_live_idx": 0, "p0_base_bucket": "20°C",
                "obs_vs_p0_b": val, "zone_bc": 0, "afternoon_primary_clamped": False,
                "mkt_mode_idx": 2, "afternoon_k1_idx": 1, "afternoon_k2_idx": 2,
            },
            "b_rows": None,
        }}
        return jpl2.simulate_joint_portfolio(
            panel, [day], params={"pure_physical": True, "enable_seb_2b": False, "min_ask_seb": 9.9}, joint_cache=jc
        )

    res_mismatch = _run_with_obs_vs_p0(+0.05)  # z_a=-1 but obs_vs_p0_b > 0 -> MUST be blocked
    assert len(res_mismatch["by_lane"]["OBS_A"]) == 0
    assert res_mismatch["stats"].get("a_blocked_by_obs_vs_p0_mismatch", 0) == 1

    res_aligned = _run_with_obs_vs_p0(-0.05)  # z_a=-1 and obs_vs_p0_b < 0 -> allowed
    assert len(res_aligned["by_lane"]["OBS_A"]) == 1


def test_replay_judges_honor_max_entries_per_station_day(monkeypatch) -> None:
    """Both L2 judges must honor ``max_entries_per_station_day`` from strategy config without hardcoded ``2``."""
    ordered = ["<=18°C", "19°C", "20°C", ">=21°C"]
    geom = finite_geometry(
        ordered,
        {"<=18°C": [None, 18.5], "19°C": [18.5, 19.5], "20°C": [19.5, 20.5], ">=21°C": [20.5, None]},
    )
    st, day = "ZSPD", "2026-10-20"
    bk11 = {
        "ticks": (0.01, 0.01, 0.01, 0.01),
        "asks": (0.05, 0.45, 0.30, 0.20), "bids": (0.03, 0.43, 0.28, 0.18),
        "ask_lvls": (((0.05, 50.0),), ((0.45, 50.0),), ((0.30, 50.0),), ((0.20, 50.0),)),
        "bid_lvls": (((0.03, 50.0),), ((0.43, 50.0),), ((0.28, 50.0),), ((0.18, 50.0),)),
        "ask_depth_usd": (2.5, 22.5, 15.0, 10.0), "bid_depth_sh": (50.0, 50.0, 50.0, 50.0),
        "ask_drop_60m": (0.0, 0.0, 0.0, 0.0), "causal_ex_idx": (), "local_minute": 3,
    }
    # At H=12 bucket 1 ("19°C") becomes physically dead -> H2c unlocks Round 2 onto bucket 2 ("20°C") when max=2
    bk12 = {
        **bk11,
        "asks": (0.0, 0.0, 0.50, 0.35), "bids": (0.0, 0.0, 0.48, 0.33),
        "ask_lvls": ((), (), ((0.50, 50.0),), ((0.35, 50.0),)),
        "bid_lvls": ((), (), ((0.48, 50.0),), ((0.33, 50.0),)),
        "ask_depth_usd": (0.0, 0.0, 25.0, 17.5), "causal_ex_idx": (0, 1),
    }
    fr11 = {
        "tau": 0.45, "hours_to_peak": 2.5, "p_peak_locked": 0.20, "peak_regime": "NORMAL_SOLAR",
        "post_pk_adv": 0.0, "rmax_c": 18.8, "raw_cool_c": 0.0, "p0_mu_c": 19.2,
        "delta_total_c": 0.0, "rad_forcing_c": 0.0, "wind_forcing_c": 0.0,
        "sigma_fut_c": 0.7, "snow_melt_pin": 0.0, "knife_edge_risk": 0.0,
    }
    fr12 = {**fr11, "tau": 0.60, "hours_to_peak": 1.5, "rmax_c": 19.8}
    p0_probs = {"<=18°C": 0.05, "19°C": 0.45, "20°C": 0.40, ">=21°C": 0.10}
    panel = {
        "frames": {(st, day, 11): fr11, (st, day, 12): fr12},
        "mp_books": {(st, day, 11, 0): bk11, (st, day, 12, 0): bk12},
        "sd_meta": {(st, day): {
            "ordered": ordered, "geom": geom, "p0_probs": p0_probs,
            "is_int": True, "unit": "C", "winner": 2, "season": "AUTUMN",
        }},
    }
    j11 = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=18°C": 0.02, "19°C": 0.75, "20°C": 0.18, ">=21°C": 0.05},
        p_seb={"<=18°C": 0.02, "19°C": 0.75, "20°C": 0.18, ">=21°C": 0.05},
        mu_fut_c=19.1, tau=0.45, brake_mode="lcb_var_brake", p0_probabilities=p0_probs,
    )
    j12 = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.80, ">=21°C": 0.20},
        p_seb={"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.80, ">=21°C": 0.20},
        hard_excluded_buckets=["<=18°C", "19°C"],
        mu_fut_c=20.1, tau=0.60, brake_mode="lcb_var_brake", p0_probabilities=p0_probs,
    )
    rd_dummy = {"state": "incomplete"}
    jc = {
        (st, day, 11, 0): {
            "fr": fr11, "ev_h": 11, "ex_set": set(), "hard_ex": [], "hard_ex_set": set(),
            "p1_vec": [0.02, 0.75, 0.18, 0.05], "pseb_vec": [0.02, 0.75, 0.18, 0.05],
            "joint": j11, "reading": rd_dummy, "b_rows": None,
        },
        (st, day, 12, 0): {
            "fr": fr12, "ev_h": 12, "ex_set": {0, 1}, "hard_ex": ["<=18°C", "19°C"], "hard_ex_set": {"<=18°C", "19°C"},
            "p1_vec": [0.0, 0.0, 0.80, 0.20], "pseb_vec": [0.0, 0.0, 0.80, 0.20],
            "joint": j12, "reading": rd_dummy, "b_rows": None,
        },
    }
    orig_load = jpl2.load_strategy_lanes

    def _load_with_cap(cap: int):
        import copy
        doc = copy.deepcopy(orig_load())
        doc["lanes"]["seb_edge_stop"]["max_entries_per_station_day"] = cap
        return doc

    monkeypatch.setattr(jpl2, "load_strategy_lanes", lambda: _load_with_cap(2))
    r2 = jpl2.simulate_joint_portfolio(panel, [day], params={"pure_physical": True}, joint_cache=jc)
    assert len(r2["by_lane"]["SEB_1B"]) == 2

    monkeypatch.setattr(jpl2, "load_strategy_lanes", lambda: _load_with_cap(1))
    r1 = jpl2.simulate_joint_portfolio(panel, [day], params={"pure_physical": True}, joint_cache=jc)
    assert len(r1["by_lane"]["SEB_1B"]) == 1


def test_causal_metar_enforces_charter276_speci_exclusion_and_us_f_quantization_safety(tmp_path: Path) -> None:
    """Regression guard for Stop #12 (KORD 2026-11-03 70-71°F) & Stop #14 (KATL 2026-11-04 70-71°F):

    1. Post-2026-10-23 (Charter 276 `routine_metar_only_from`): non-settling `SPECI` observations
       (e.g. `SPECI KORD 031842Z ... T02220161` = 22.2°C or `SPECI KATL 042147Z ... 22/21` = 22.0°C)
       MUST NOT advance `rmax_asof` or kill the winning `70-71°F` bucket (`hi = 21.9444°C`),
       nor advance `matched_metar_h`.
    2. Whole-degree Celsius reports lacking `RMK Tsnnn` (`resolution_c = 1.0°C`, e.g. `22/21` on a
       US `2°F` ladder) MUST shift `hard_bound_asof` via `quantization_safe_hard_bound_c` (`22.0 -> 21.5°C`)
       so `70-71°F` (`hi = 21.9444°C`) is never falsely hard-excluded, whereas an exact sub-degree
       `RMK T0220...` (`resolution_c = 0.1°C`) DOES exclude `70-71°F`.
    """
    import sqlite3

    arch_db = tmp_path / "archive.db"
    con = sqlite3.connect(str(arch_db))
    con.execute(
        """
        CREATE TABLE reported_trajectory_observations (
            observation_id TEXT PRIMARY KEY,
            source_lane TEXT,
            station_id TEXT,
            report_type TEXT,
            valid_at TEXT,
            reported_temperature_c REAL,
            raw_text TEXT,
            canonical_committed_at TEXT,
            correction_suspected INTEGER
        )
        """
    )
    rows = [
        # KORD 2026-11-03 (post-10-23): SPECI at 18:42Z (22.2C) must be ignored; routine METAR at 18:51Z is 21.7C
        (
            "kord_sp", "awc", "KORD", "SPECI", "2026-11-03T18:42:00.000Z", 22.2,
            "SPECI KORD 031842Z 19017G27KT 10SM BKN028 BKN070 22/16 A2985 RMK AO2 T02220161 $",
            "2026-11-03T18:43:00.000Z", 0,
        ),
        (
            "kord_mt", "awc", "KORD", "METAR", "2026-11-03T18:51:00.000Z", 21.7,
            "METAR KORD 031851Z 19017G30KT 10SM BKN028 BKN070 BKN250 22/16 A2985 RMK AO2 SLP104 T02170161 $",
            "2026-11-03T18:53:00.000Z", 0,
        ),
        # KATL 2026-10-06 (pre-10-23): routine whole-degree METAR without RMK T-group (22/16 -> 22.0C, res=1.0C)
        (
            "katl_whole", "awc", "KATL", "METAR", "2026-10-06T18:52:00.000Z", 22.0,
            "METAR KATL 061852Z 09011KT 9SM SCT015 22/16 A3014 RMK AO2",
            "2026-10-06T18:54:00.000Z", 0,
        ),
        # KATL 2026-10-07: exact sub-degree RMK T02200160 (22.0C, res=0.1C)
        (
            "katl_sub", "awc", "KATL", "METAR", "2026-10-07T18:52:00.000Z", 22.0,
            "METAR KATL 071852Z 09011KT 9SM SCT015 22/16 A3014 RMK AO2 SLP204 T02200160",
            "2026-10-07T18:54:00.000Z", 0,
        ),
    ]
    con.executemany(
        "INSERT INTO reported_trajectory_observations VALUES (?,?,?,?,?,?,?,?,?)",
        rows,
    )
    con.commit()
    con.close()

    meta_all = {
        "KORD": {"settlement_timezone": "America/Chicago", "unit": "F"},
        "KATL": {"settlement_timezone": "America/New_York", "unit": "F"},
    }
    series = rlc._load_metar_day_series(
        [("KORD", "2026-11-03"), ("KATL", "2026-10-06"), ("KATL", "2026-10-07")],
        meta_all,
        archive_db_path=arch_db,
        metar_db_path=tmp_path / "missing_metar.sqlite",
    )

    ordered_f = ["<=67°F", "68-69°F", "70-71°F", ">=72°F"]
    ivs_f = [
        (None, (67.5 - 32.0) * 5.0 / 9.0),
        ((67.5 - 32.0) * 5.0 / 9.0, (69.5 - 32.0) * 5.0 / 9.0),
        ((69.5 - 32.0) * 5.0 / 9.0, (71.5 - 32.0) * 5.0 / 9.0),  # hi = 21.944444C
        ((71.5 - 32.0) * 5.0 / 9.0, None),
    ]
    hi_map_f = {b: hi for b, (_, hi) in zip(ordered_f, ivs_f)}

    # 1) KORD 2026-11-03: non-settling SPECI 22.2C dropped -> rmax_asof = 21.7C, 70-71°F (idx 2) stays ALIVE!
    assert len(series[("KORD", "2026-11-03")]) == 1
    rm_kord, hb_kord, _, _ = rlc.causal_metar_bounds_asof(
        series[("KORD", "2026-11-03")], hi_map_f, cutoff_ts=1e12
    )
    assert rm_kord == pytest.approx(21.7)
    assert hb_kord == pytest.approx(21.7)
    ex_kord = rlc.hard_bound_excluded_buckets(ordered_f, hi_map_f, hb_kord)
    assert "70-71°F" not in ex_kord
    assert list(ex_kord) == ["<=67°F", "68-69°F"]

    # 2) KATL 2026-10-06: whole-degree 22C without RMK T (res=1.0C) -> rmax=22.0, hard_bound=21.5 -> 70-71°F stays ALIVE!
    rm_whole, hb_whole, _, _ = rlc.causal_metar_bounds_asof(
        series[("KATL", "2026-10-06")], hi_map_f, cutoff_ts=1e12
    )
    assert rm_whole == pytest.approx(22.0)
    assert hb_whole == pytest.approx(21.5)
    ex_whole = rlc.hard_bound_excluded_buckets(ordered_f, hi_map_f, hb_whole)
    assert "70-71°F" not in ex_whole

    # 3) KATL 2026-10-07: sub-degree RMK T0220 (22.0C = 71.6F -> 72F, res=0.1C) -> hard_bound=22.0 -> 70-71°F IS excluded!
    rm_sub, hb_sub, _, _ = rlc.causal_metar_bounds_asof(
        series[("KATL", "2026-10-07")], hi_map_f, cutoff_ts=1e12
    )
    assert rm_sub == pytest.approx(22.0)
    assert hb_sub == pytest.approx(22.0)
    ex_sub = rlc.hard_bound_excluded_buckets(ordered_f, hi_map_f, hb_sub)
    assert "70-71°F" in ex_sub


def test_plan_a_replay_judges_pass_stop_walk_ticks_and_honor_p1_bid_net() -> None:
    """Verify live seb_edge_stop_lane and both L2 replay judges share identical production
    select_seb_bsm_p1_action (require_bayes_product_dominance_1b) and evaluate_stop_loss_mid
    (p1_bid_net) contracts with zero drift."""
    import inspect

    rlc_src = inspect.getsource(rlc.simulate_seb_regime)
    ojp_src = inspect.getsource(jpl2.simulate_joint_portfolio)
    assert "select_seb_bsm_p1_action(" in rlc_src and "evaluate_stop_loss_mid(" in rlc_src and "stop_policy=" in rlc_src
    assert "select_seb_bsm_p1_action(" in ojp_src and "evaluate_stop_loss_mid(" in ojp_src and "stop_policy=" in ojp_src
    # Confirm live config flows into evaluate_stop_loss_mid cleanly (both explicit and default stop_walk_ticks=1)
    cfg_seb = load_strategy_lanes()["lanes"]["seb_edge_stop"]
    assert cfg_seb["stop_policy"] == "p1_bid_net"
    assert cfg_seb["require_bayes_product_dominance_1b"] is True
    ev_def = seb_lane.evaluate_stop_loss_mid(
        entry_px=0.40,
        p_seb_bucket=0.25,
        p1_bucket=0.25,
        best_bid=0.23,
        best_ask=0.28,
        stop_min_bid=float(cfg_seb["stop_min_bid"]),
        max_stop_spread=float(cfg_seb["max_stop_spread"]),
        stop_policy=str(cfg_seb["stop_policy"]),
    )
    ev_exp = seb_lane.evaluate_stop_loss_mid(
        entry_px=0.40,
        p_seb_bucket=0.25,
        p1_bucket=0.25,
        best_bid=0.23,
        best_ask=0.28,
        stop_min_bid=float(cfg_seb["stop_min_bid"]),
        max_stop_spread=float(cfg_seb["max_stop_spread"]),
        stop_policy=str(cfg_seb["stop_policy"]),
        stop_walk_ticks=int(cfg_seb["stop_walk_ticks"]),
        tick_size=0.01,
    )
    assert ev_def == ev_exp
    assert ev_def["exec_sell_px"] == pytest.approx(0.22)
    assert ev_def["trigger"] is False


def test_plan_i1a_obsa_variance_precision_ratio_keeps_rkpk_blocks_zggg_and_seb2b_blocks_ksfo() -> None:
    """Plan I-1a (`λ_A = 0.0` zero market shrinkage + 0-DOF `min(1, Var(P0)/sigma_fut^2)` on `OBS_A`,
    paired with `λ_2B = 0.06` on `TAKER_2B`):
    1) Preserves `RKPK 12-25 9°C @ 0.10` 100% unshrunk (`sigma_fut=0.5339 < sigma_P0 -> g_prec=1.0`,
       `P_eff(9°C)=0.4900 > P_eff(8°C)=0.4694`, capturing the 9x contrarian reversal!);
    2) Blocks variance-inflated fat-tail `ZGGG 12-14 17°C @ 0.148` (`Var(P0)=0.81, sigma_fut=1.60 -> g_prec=0.3164`,
       `P_eff=0.310 * 0.3164 = 0.0981 < ask 0.148`) with zero market-price dependency;
    3) Keeps parasitic `KSFO 12-24 2B` (`52-53°F @ 0.085 + 54-55°F @ 0.388`) blocked via `λ_2B = 0.06`.
    """
    from bayes_basket_target import obs_vs_fc_shift_lane as obs_lane
    from bayes_basket_target.strategy_lanes import p0_intraday_variance_precision_ratio

    # 1) RKPK 2026-12-25 12:06 KST: P0=[7°C:0.163, 8°C:0.556, 9°C:0.239, 10°C:0.042], sigma_fut=0.5339°C
    ord_rk = ["<=7°C", "8°C", "9°C", ">=10°C"]
    geom_rk = finite_geometry(
        ord_rk,
        {"<=7°C": [None, 7.5], "8°C": [7.5, 8.5], "9°C": [8.5, 9.5], ">=10°C": [9.5, None]},
    )
    bk_rk = rlc.materialize_book_rows(
        ord_rk,
        {
            "ticks": (0.01, 0.01, 0.01, 0.01),
            "ask_lvls": (((0.03, 50.0),), ((0.93, 50.0),), ((0.10, 50.0),), ((0.02, 50.0),)),
            "bid_lvls": (((0.01, 50.0),), ((0.87, 50.0),), ((0.06, 50.0),), ((0.01, 50.0),)),
        },
    )
    rd_rk = obs_lane.obs_vs_fc_shift_reading(
        p0_probabilities={"<=7°C": 0.163, "8°C": 0.556, "9°C": 0.239, ">=10°C": 0.042},
        geometry=geom_rk,
        p0_mu_c=8.4788,
        delta_v10_c=0.103,
        sky_forcing_c=-0.0035,
        book_buckets=bk_rk,
        hard_excluded_buckets=["<=7°C"],
        baseline_a="p0_mu_bucket",
        sigma_fut_c=0.5339,
        threshold_mode_a="sigma_fut_v1",
    )
    assert rd_rk["state"] == "complete"
    assert rd_rk["p0_variance_precision_ratio"] == pytest.approx(1.0)
    assert 0.4900 * rd_rk["p0_variance_precision_ratio"] == pytest.approx(0.4900)

    # 2) ZGGG 2026-12-14 variance-inflated fat-tail shift: Var(P0)=0.81°C², sigma_fut=1.60°C
    g_zggg = p0_intraday_variance_precision_ratio(0.81, 1.60)
    assert g_zggg == pytest.approx(0.81 / 2.56, abs=1e-6)
    p_eff_zggg = 0.310 * g_zggg
    assert p_eff_zggg < 0.148  # Fat-tail 31% probability shrinks to 9.8% (< ask 0.148 -> blocked!)

    # 3) KSFO 2026-12-24 13:08 PST TAKER_2B: pe=(0.300, 0.442), quotes=(0.078/0.085, 0.380/0.388)
    ordered = ["50-51°F", "52-53°F", "54-55°F", "56-57°F"]
    belief = {
        "seb_regime": "STEADY",
        "pure_p1_mode": True,
        "tau": 0.55,
        "min_live_idx": 1,
        "mode_idx": 2,
        "mode_bucket": "54-55°F",
        "mode_p_exec": 0.442,
        "p1": {"50-51°F": 0.0, "52-53°F": 0.320, "54-55°F": 0.462, "56-57°F": 0.218},
        "p_seb": {"50-51°F": 0.0, "52-53°F": 0.320, "54-55°F": 0.462, "56-57°F": 0.218},
        "p_exec": {"50-51°F": 0.0, "52-53°F": 0.300, "54-55°F": 0.442, "56-57°F": 0.198},
    }
    bk = {
        "ticks": (0.001, 0.001, 0.001, 0.001),
        "ask_lvls": (((0.002, 50.0),), ((0.085, 50.0),), ((0.388, 50.0),), ((0.510, 50.0),)),
        "bid_lvls": (((0.001, 50.0),), ((0.078, 50.0),), ((0.380, 50.0),), ((0.490, 50.0),)),
        "ask_drop_60m": (0.0, 0.0, 0.0, 0.0),
    }
    books = rlc.materialize_book_rows(ordered, bk)
    base_cfg = {
        **load_strategy_lanes()["lanes"]["seb_edge_stop"],
        "enable_maker_wide": False,
        "pair_min_leg_ask": 0.01,
    }
    # Without 0-magic V-bracket (legacy λ=0.0, 0.72/0.18): KSFO 2B slips through (0.300 + 0.442 = 0.742 >= 0.72)
    sel_legacy = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=ordered,
        belief=belief,
        book_buckets=books,
        hard_excluded_buckets=["50-51°F"],
        local_hour=13,
        settlement_unit="F",
        cfg={
            **base_cfg,
            "enable_zero_magic_2b_v_bracket": False,
            "logit_market_prior_lambda_2b": 0.0,
            "min_pair_p_exec": 0.72,
            "min_leg_p_exec_2b": 0.18,
            "min_pair_cost_2b": 0.35,
            "max_pair_cost_2b": 0.85,
        },
    )
    assert sel_legacy["selected"] is not None
    assert sel_legacy["selected"]["execution_mode"] == "TAKER_2B"

    # With live 0-magic V-bracket B5a (λ=0.0, zero 0.72/0.18/0.35/0.85/0.06 magic numbers):
    # KSFO 2B is cleanly blocked by 0-DOF Bayesian union posterior dominance (pi_Bayes_pair = 0.651 < 1 - f_K = 0.72)!
    sel_live = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=ordered,
        belief=belief,
        book_buckets=books,
        hard_excluded_buckets=["50-51°F"],
        local_hour=13,
        settlement_unit="F",
        cfg=base_cfg,
    )
    assert sel_live["selected"] is None


def test_optimize_joint_portfolio_enforces_cold_upper_cushion_parity() -> None:
    """`optimize_joint_portfolio_l2` must enforce `cold_upper_cushion_sigma_k_a=0.45` on OBS_A cold shifts (`z_a < 0`)."""
    ordered = ["<=18°C", "19°C", "20°C", ">=21°C"]
    geom = finite_geometry(
        ordered,
        {"<=18°C": [None, 18.5], "19°C": [18.5, 19.5], "20°C": [19.5, 20.5], ">=21°C": [20.5, None]},
    )
    day = "2026-10-18"
    st = "ZGSZ"
    H, sub = 12, 0
    bk = {
        "ticks": (0.01, 0.01, 0.01, 0.01),
        "asks": (0.05, 0.22, 0.52, 0.10),
        "bids": (0.03, 0.20, 0.50, 0.08),
        "ask_lvls": (((0.05, 50.0),), ((0.22, 50.0),), ((0.52, 50.0),), ((0.10, 50.0),)),
        "bid_lvls": (((0.03, 50.0),), ((0.20, 50.0),), ((0.50, 50.0),), ((0.08, 50.0),)),
        "bid_depth_sh": (50.0, 50.0, 50.0, 50.0),
        "ask_drop_60m": (0.0, 0.0, 0.0, 0.0),
        "local_minute": 3,
    }
    p0_probs = {"<=18°C": 0.05, "19°C": 0.25, "20°C": 0.55, ">=21°C": 0.15}
    joint = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered,
        geometry=geom,
        p1_probabilities={"<=18°C": 0.05, "19°C": 0.55, "20°C": 0.30, ">=21°C": 0.10},
        p_seb={"<=18°C": 0.05, "19°C": 0.55, "20°C": 0.30, ">=21°C": 0.10},
        mu_fut_c=19.2,
        tau=0.38,
    )

    def _run_with_mu(mu_fut_val: float) -> dict:
        fr = {
            "tau": 0.38, "hours_to_peak": 2.8, "p_peak_locked": 0.15, "peak_regime": "NORMAL_SOLAR",
            "post_pk_adv": 0.0, "rmax_c": 18.6, "raw_cool_c": 0.0, "p0_mu_c": 20.0,
            "delta_total_c": -0.66, "mu_fut_c": mu_fut_val, "rad_forcing_c": -0.10, "wind_forcing_c": -0.05,
            "sigma_fut_c": 0.68, "snow_melt_pin": 0.0,
        }
        panel = {
            "frames": {(st, day, H): fr},
            "mp_books": {(st, day, H, sub): bk},
            "sd_meta": {(st, day): {
                "ordered": ordered, "geom": geom, "p0_probs": p0_probs,
                "is_int": True, "unit": "C", "winner": 1, "season": "AUTUMN",
            }},
        }
        jc = {(st, day, H, sub): {
            "fr": fr, "ev_h": H, "ex_set": set(), "hard_ex": [], "hard_ex_set": set(),
            "p1_vec": [0.05, 0.55, 0.30, 0.10],
            "pseb_vec": [0.05, 0.55, 0.30, 0.10],
            "joint": joint,
            "reading": {
                "state": "complete", "min_live_idx": 0, "p0_base_bucket": "20°C",
                "obs_vs_p0_b": -0.66, "zone_bc": 0, "afternoon_primary_clamped": False,
                "mkt_mode_idx": 2, "afternoon_k1_idx": 1, "afternoon_k2_idx": 2,
            },
            "b_rows": None,
        }}
        return jpl2.simulate_joint_portfolio(
            panel, [day], params={"pure_physical": True, "enable_seb_2b": False, "min_ask_seb": 9.9}, joint_cache=jc
        )

    # Thin upper cushion on target "19°C" (hi_c=19.5): (19.5 - 19.34) / 0.68 = 0.24σ < 0.45σ -> blocked!
    res_thin = _run_with_mu(19.34)
    assert len(res_thin["by_lane"]["OBS_A"]) == 0

    # Sufficient upper cushion on target "19°C" (hi_c=19.5): (19.5 - 19.12) / 0.68 = 0.56σ >= 0.45σ -> admitted!
    res_safe = _run_with_mu(19.12)
    assert len(res_safe["by_lane"]["OBS_A"]) == 1


def test_optimize_joint_portfolio_matches_live_s1_8_wind_and_0999_recycle_friction() -> None:
    """`optimize_joint_portfolio_l2` must share `obs_vs_fc_shift_lane`'s exact S1-8 `mkt_mode` wind
    direction helper and `0.999` (`0.001`-tick) recycle-friction net-edge deduction."""
    ordered = ["<=18°C", "19°C", "20°C", ">=21°C"]
    geom = finite_geometry(
        ordered,
        {"<=18°C": [None, 18.5], "19°C": [18.5, 19.5], "20°C": [19.5, 20.5], ">=21°C": [20.5, None]},
    )
    day, st, H, sub = "2026-10-19", "LIMC", 12, 0
    p0_probs = {"<=18°C": 0.05, "19°C": 0.25, "20°C": 0.55, ">=21°C": 0.15}
    joint = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered,
        geometry=geom,
        p1_probabilities={"<=18°C": 0.10, "19°C": 0.55, "20°C": 0.25, ">=21°C": 0.10},
        p_seb={"<=18°C": 0.10, "19°C": 0.55, "20°C": 0.25, ">=21°C": 0.10},
        mu_fut_c=19.0,
        tau=0.40,
    )

    # 1) S1-8 wind parity: z_a=-1 (target "19°C" idx=1 < P0 "20°C" idx=2), while market crashed to "<=18°C" (mkt_mode_idx=0).
    # Because target idx 1 > mkt_mode_idx 0, wind_dir=+1 -> cold wind -0.05 MUST be blocked in L2 judge just like production!
    bk_s18 = {
        "ticks": (0.01, 0.01, 0.01, 0.01),
        "asks": (0.55, 0.22, 0.15, 0.08),
        "bids": (0.53, 0.20, 0.13, 0.06),
        "ask_lvls": (((0.55, 50.0),), ((0.22, 50.0),), ((0.15, 50.0),), ((0.08, 50.0),)),
        "bid_lvls": (((0.53, 50.0),), ((0.20, 50.0),), ((0.13, 50.0),), ((0.06, 50.0),)),
        "bid_depth_sh": (50.0, 50.0, 50.0, 50.0),
        "ask_drop_60m": (0.0, 0.0, 0.0, 0.0),
        "local_minute": 3,
    }
    fr_s18 = {
        "tau": 0.40, "hours_to_peak": 2.5, "p_peak_locked": 0.10, "peak_regime": "NORMAL_SOLAR",
        "post_pk_adv": 0.0, "rmax_c": 18.2, "raw_cool_c": 0.0, "p0_mu_c": 20.0,
        "delta_total_c": -1.0, "mu_fut_c": 19.0, "rad_forcing_c": -0.10, "wind_forcing_c": -0.05,
        "sigma_fut_c": 0.70, "snow_melt_pin": 0.0,
    }
    panel_s18 = {
        "frames": {(st, day, H): fr_s18},
        "mp_books": {(st, day, H, sub): bk_s18},
        "sd_meta": {(st, day): {"ordered": ordered, "geom": geom, "p0_probs": p0_probs, "is_int": True, "unit": "C", "winner": 1, "season": "AUTUMN"}},
    }
    jc_s18 = {(st, day, H, sub): {
        "fr": fr_s18, "ev_h": H, "ex_set": set(), "hard_ex": [], "hard_ex_set": set(),
        "p1_vec": [0.10, 0.55, 0.25, 0.10], "pseb_vec": [0.10, 0.55, 0.25, 0.10], "joint": joint,
        "reading": {
            "state": "complete", "min_live_idx": 0, "p0_base_bucket": "20°C",
            "obs_vs_p0_b": -1.0, "zone_bc": 0, "afternoon_primary_clamped": False,
            "mkt_mode_idx": 0, "afternoon_k1_idx": 0, "afternoon_k2_idx": 1,
        },
        "b_rows": None,
    }}
    res_s18 = jpl2.simulate_joint_portfolio(
        panel_s18, [day], params={"pure_physical": True, "enable_seb_2b": False, "min_ask_seb": 9.9}, joint_cache=jc_s18
    )
    assert len(res_s18["by_lane"]["OBS_A"]) == 0

    # 2) 0.999 recycle friction parity on 0.001-tick book vs 0.01-tick book (ask=0.50 -> 5*0.50=$2.50 <= $2.75 cap):
    # At ask=0.50, bid=0.48 (sp=0.02 -> sp_pen=0.01), req_e_a = 0.15*(1-0.50) = 0.075.
    # Choose target_p = 0.5853:
    # - On 0.01-tick (fric=0.0): net_e_a = 0.5853 - 0.50 - 0.01 = 0.0753 >= 0.075 -> ADMITTED
    # - On 0.001-tick (fric=0.001): net_e_a = 0.5853*0.999 - 0.50 - 0.01 = 0.07471 < 0.075 -> REFUSED
    def _run_borderline_tick(tk: float) -> int:
        bk_t = {
            "ticks": (tk, tk, tk, tk),
            "asks": (0.04, 0.50, 0.40, 0.06),
            "bids": (0.02, 0.48, 0.38, 0.04),
            "ask_lvls": (((0.04, 50.0),), ((0.50, 50.0),), ((0.40, 50.0),), ((0.06, 50.0),)),
            "bid_lvls": (((0.02, 50.0),), ((0.48, 50.0),), ((0.38, 50.0),), ((0.04, 50.0),)),
            "bid_depth_sh": (50.0, 50.0, 50.0, 50.0),
            "ask_drop_60m": (0.0, 0.0, 0.0, 0.0),
            "local_minute": 3,
        }
        panel_t = {**panel_s18, "mp_books": {(st, day, H, sub): bk_t}}
        jc_t = {(st, day, H, sub): {
            **jc_s18[(st, day, H, sub)],
            "pseb_vec": [0.05, 0.5853, 0.28, 0.0847],
            "reading": {
                **jc_s18[(st, day, H, sub)]["reading"],
                "mkt_mode_idx": 1,
                "p0_variance_precision_ratio": 1.0,
                "p0_variance_precision_ratio_i1b": 1.0,
            },
        }}
        out_t = jpl2.simulate_joint_portfolio(
            panel_t, [day], params={"pure_physical": True, "enable_seb_2b": False, "min_ask_seb": 9.9}, joint_cache=jc_t
        )
        return len(out_t["by_lane"]["OBS_A"])

    assert _run_borderline_tick(0.01) == 1
    assert _run_borderline_tick(0.001) == 0

    # 3) C6 zero-magic parity in L2 judge:
    # (a) Open-tail bucket target ("<=18°C", idx=0, z_a=-2 vs P0 "20°C") MUST be refused by forbid_open_tail_bucket_a=True;
    # (b) High-ask >=0.60 target ("19°C", 5*0.60=$3.00 > $2.75 cap) MUST be refused by taker_require_min_order_shares_a=True;
    # (c) Chaotic P0 variance (e.g. Var(P0)=4.0°C², sigma_fut=1.5°C -> I-1a=1.0, I-1b=1.0/2.25=0.4444) MUST shrink target_p via I-1b!
    bk_open = {
        "ticks": (0.01, 0.01, 0.01, 0.01),
        "asks": (0.25, 0.35, 0.30, 0.10),
        "bids": (0.23, 0.33, 0.28, 0.08),
        "ask_lvls": (((0.25, 50.0),), ((0.35, 50.0),), ((0.30, 50.0),), ((0.10, 50.0),)),
        "bid_lvls": (((0.23, 50.0),), ((0.33, 50.0),), ((0.28, 50.0),), ((0.08, 50.0),)),
        "bid_depth_sh": (50.0, 50.0, 50.0, 50.0),
        "ask_drop_60m": (0.0, 0.0, 0.0, 0.0),
        "local_minute": 3,
    }
    fr_open = {**fr_s18, "delta_total_c": -2.2, "mu_fut_c": 17.6, "sigma_fut_c": 0.65}
    panel_open = {**panel_s18, "frames": {(st, day, H): fr_open}, "mp_books": {(st, day, H, sub): bk_open}}
    jc_open = {(st, day, H, sub): {
        **jc_s18[(st, day, H, sub)],
        "fr": fr_open,
        "pseb_vec": [0.62, 0.22, 0.10, 0.06],
        "reading": {**jc_s18[(st, day, H, sub)]["reading"], "mkt_mode_idx": 1, "p0_variance_precision_ratio_i1b": 1.0},
    }}
    assert len(jpl2.simulate_joint_portfolio(
        panel_open, [day], params={"pure_physical": True, "enable_seb_2b": False, "min_ask_seb": 9.9}, joint_cache=jc_open
    )["by_lane"]["OBS_A"]) == 0
    assert len(jpl2.simulate_joint_portfolio(
        panel_open, [day],
        params={"pure_physical": True, "enable_seb_2b": False, "min_ask_seb": 9.9, "forbid_open_tail_bucket_a": False},
        joint_cache=jc_open,
    )["by_lane"]["OBS_A"]) == 1

    # Chaotic P0: I-1a=1.0 would admit (0.45 - 0.25 - 0.01 = 0.19 >= 0.1125), while I-1b=0.4444 shrinks 0.45*0.4444=0.20 < 0.25 -> refused!
    bk_i1b = {
        "ticks": (0.01, 0.01, 0.01, 0.01),
        "asks": (0.05, 0.25, 0.55, 0.15),
        "bids": (0.03, 0.23, 0.53, 0.13),
        "ask_lvls": (((0.05, 50.0),), ((0.25, 50.0),), ((0.55, 50.0),), ((0.15, 50.0),)),
        "bid_lvls": (((0.03, 50.0),), ((0.23, 50.0),), ((0.53, 50.0),), ((0.13, 50.0),)),
        "bid_depth_sh": (50.0, 50.0, 50.0, 50.0),
        "ask_drop_60m": (0.0, 0.0, 0.0, 0.0),
        "local_minute": 3,
    }
    fr_i1b = {**fr_s18, "mu_fut_c": 18.6, "sigma_fut_c": 1.50}
    p0_chaotic = {"<=18°C": 0.45, "19°C": 0.05, "20°C": 0.05, ">=21°C": 0.45}
    panel_i1b = {
        "frames": {(st, day, H): fr_i1b},
        "mp_books": {(st, day, H, sub): bk_i1b},
        "sd_meta": {(st, day): {**panel_s18["sd_meta"][(st, day)], "p0_probs": p0_chaotic}},
    }
    jc_i1b = {(st, day, H, sub): {
        **jc_s18[(st, day, H, sub)],
        "fr": fr_i1b,
        "pseb_vec": [0.10, 0.45, 0.30, 0.15],
        "reading": {
            **jc_s18[(st, day, H, sub)]["reading"],
            "mkt_mode_idx": 2,
            "p0_variance_precision_ratio": 1.0,
            "p0_variance_precision_ratio_i1b": 1.0 / (1.50 * 1.50),
        },
    }}
    assert len(jpl2.simulate_joint_portfolio(
        panel_i1b, [day], params={"pure_physical": True, "enable_seb_2b": False, "min_ask_seb": 9.9}, joint_cache=jc_i1b
    )["by_lane"]["OBS_A"]) == 0
    assert len(jpl2.simulate_joint_portfolio(
        panel_i1b, [day],
        params={"pure_physical": True, "enable_seb_2b": False, "min_ask_seb": 9.9, "p0_variance_cap_at_bucket_width_a": False},
        joint_cache=jc_i1b,
    )["by_lane"]["OBS_A"]) == 1


def test_resolve_2b_notional_caps_production_judge_parity() -> None:
    """Verify Scheme P1 `resolve_2b_notional_caps` eliminates the legacy 2.25x live inflation
    at active `stake_usdc=4.0` while scaling proportionally when `stake_usdc` is dialled above `max_leg_notional_usdc`."""
    from bayes_basket_target import seb_edge_stop_lane as seb_lane
    from bayes_basket_target import strategy_lanes

    live_seb = strategy_lanes.lane_settings(strategy_lanes.LANE_SEB_EDGE_STOP)
    ps, ml, mp, mc_sh = seb_lane.resolve_2b_notional_caps(live_seb)
    assert (ps, ml, mp) == (3.0, 4.5, 4.5)
    assert mc_sh == pytest.approx(0.90)

    # Dialled 2x above 4.5 (`stake_usdc = 9.0`) -> proportional 2x notional caps with invariant 0.90/share cost ceiling
    ps2, ml2, mp2, mc_sh2 = seb_lane.resolve_2b_notional_caps({**live_seb, "stake_usdc": 9.0})
    assert (ps2, ml2, mp2) == (6.0, 9.0, 9.0)
    assert mc_sh2 == pytest.approx(0.90)






