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
    assert cfg["brake_entropy_c"] == pytest.approx(0.055)
    assert cfg["disagree_penalty_k"] == pytest.approx(0.0)
    assert cfg["stop_policy"] == "p1_mid"
    assert cfg["steady_min_kelly_f"] == pytest.approx(0.28)
    assert cfg["falling_knife_low_px_k"] == pytest.approx(0.35)
    assert "falling_knife_low_px_anchor" not in cfg
    assert cfg["min_entry_tau"] == pytest.approx(0.30)
    assert cfg["max_entry_hours_to_peak"] == pytest.approx(0.0)
    assert cfg["max_ask"] == pytest.approx(0.76)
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
    assert cfg_obs["min_tau_pos_a"] == pytest.approx(0.30)
    assert cfg_obs["min_tau_neg_a"] == pytest.approx(0.30)
    assert cfg_obs["max_tau_a"] == pytest.approx(0.50)
    assert cfg_obs["min_kelly_f_a"] == pytest.approx(0.15)
    assert cfg_obs["min_seb_edge_a"] == pytest.approx(0.0)
    assert cfg_obs["min_ask_a"] == pytest.approx(0.05)
    assert cfg_obs["max_ask_a"] == pytest.approx(0.76)
    assert cfg_obs["min_tau_b"] == pytest.approx(0.45)
    assert cfg_obs["min_kelly_f_b"] == pytest.approx(0.25)
    assert cfg_obs["require_zone_zero_b"] is False
    assert cfg_obs["use_pure_p1_b"] is True
    assert cfg_obs["dedup_mode"] == "decouple_a_yield_b"
    assert cfg_obs["max_upper_tail_prob_b"] == pytest.approx(0.15)
    assert cfg_obs["forbid_cold_underdog_b"] is True
    assert cfg_obs["kelly_sizing_enabled"] is False
    for retired_obs_key in (
        "max_h2p_pos_a", "max_h2p_neg_a", "tau_edge_k_a", "tau_mature_a",
        "min_seb_edge_10h_a", "near_peak_tau_b", "near_peak_h2p_b",
        "min_entangle_ratio_b", "min_leg_prob_b", "max_bypassed_b0_mass_b",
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
    assert jpl2.resolve_live_brake_config()["brake_entropy_c"] == rlc.resolve_live_brake_config()["brake_entropy_c"] == pytest.approx(0.055)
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
    assert cur["posterior_version"] == active["posterior_version"]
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
        "delta_total_c": 0.05, "rad_forcing_c": -0.10, "wind_forcing_c": 0.0,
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
        "asks": (0.05, 0.30, 0.45, 0.20), "bids": (0.03, 0.28, 0.43, 0.18),
        "ask_lvls": (((0.05, 50.0),), ((0.30, 50.0),), ((0.45, 50.0),), ((0.20, 50.0),)),
        "bid_lvls": (((0.03, 50.0),), ((0.28, 50.0),), ((0.43, 50.0),), ((0.18, 50.0),)),
        "ask_depth_usd": (2.5, 15.0, 22.5, 10.0), "bid_depth_sh": (50.0, 50.0, 50.0, 50.0),
        "ask_drop_60m": (0.0, 0.0, 0.0, 0.0), "causal_ex_idx": (), "local_minute": 3,
    }
    # At H=12 bucket 1 ("19°C") becomes physically dead -> H2c unlocks Round 2 onto bucket 2 ("20°C") when max=2
    bk12 = {
        **bk11,
        "asks": (0.0, 0.0, 0.35, 0.65), "bids": (0.0, 0.0, 0.33, 0.63),
        "ask_lvls": ((), (), ((0.35, 50.0),), ((0.65, 50.0),)),
        "bid_lvls": ((), (), ((0.33, 50.0),), ((0.63, 50.0),)),
        "ask_depth_usd": (0.0, 0.0, 17.5, 32.5), "causal_ex_idx": (0, 1),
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
