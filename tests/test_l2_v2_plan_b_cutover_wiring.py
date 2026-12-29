"""Focused unit tests for L2 v2 Locked Plan B (Arm-05) production cutover wiring.

Covers:
  1. `strategy_lanes.py` co-existing pointer resolution precedence:
     explicit path > `PM_STRATEGY_LANES_PATH` env > `strategy_lanes_active_pointer.json` > `strategy_lanes_v1.json`,
     plus instant 30s rollback fallback & fail-closed bool validation.
  2. Co-existing `config/trading/strategy_lanes_v2.json` sealed SHA256 & Plan B flags,
     while legacy `config/trading/strategy_lanes_v1.json` remains 100% unchanged (`False` defaults).
  3. `seb_edge_stop_lane.py` Arm-04 (`mode_inversion_1b_veto_to_2b`):
     1B veto -> clean fallthrough to `TAKER_2B`, clear refusal when no `2B` qualifies,
     and 100% bit-for-bit legacy parity when flag is `False`.
  4. `seb_edge_stop_lane.py` Arm-05 (`min5_post_rounding_net_ev_filter`):
     exact post-5-share rounding & `0.999` recycle-friction net EV gate on `TAKER_1B` and `TAKER_2B`
     both at pure helper level and inside `plan_seb_edge_stop` (never affecting OBS).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target import strategy_lanes
from bayes_basket_target.mos_increment_likelihood import finite_geometry

ROOT = Path(__file__).resolve().parents[1]
LANES_V1_PATH = ROOT / "config" / "trading" / "strategy_lanes_v1.json"
LANES_V2_PATH = ROOT / "config" / "trading" / "strategy_lanes_v2.json"
EXPECTED_LANES_V2_SHA256 = "5b63c1fc0a1018096377668461fbaf50f8b568a1d3abf42b37af8defe87a82ce"


def test_strategy_lanes_v2_coexists_with_exact_sha256_and_v1_defaults_false() -> None:
    assert LANES_V1_PATH.is_file()
    assert LANES_V2_PATH.is_file()

    actual_sha = hashlib.sha256(LANES_V2_PATH.read_bytes()).hexdigest()
    assert actual_sha == EXPECTED_LANES_V2_SHA256

    v1 = strategy_lanes.load_strategy_lanes(LANES_V1_PATH)
    assert v1["source"] == "file"
    seb_v1 = v1["lanes"]["seb_edge_stop"]
    assert seb_v1["mode_inversion_1b_veto_to_2b"] is False
    assert seb_v1["mode_inversion_1b_bayes_kelly_bypass"] is False
    assert seb_v1["min5_post_rounding_net_ev_filter"] is False
    assert seb_v1["min_ask"] == pytest.approx(0.01)
    assert seb_v1["min_model_confirm_edge"] == pytest.approx(0.0)
    assert v1["lanes"]["obs_vs_fc_shift"]["cold_upper_cushion_sigma_k_a"] == pytest.approx(0.0)
    assert v1["lanes"]["obs_vs_fc_shift"]["p0_variance_cap_at_bucket_width_a"] is False
    assert v1["lanes"]["obs_vs_fc_shift"]["forbid_open_tail_bucket_a"] is False

    v2 = strategy_lanes.load_strategy_lanes(LANES_V2_PATH)
    assert v2["source"] == "file"
    seb_v2 = v2["lanes"]["seb_edge_stop"]
    obs_v2 = v2["lanes"]["obs_vs_fc_shift"]
    assert seb_v2["brake_mode"] == "p1_entropy_brake"
    assert seb_v2["brake_entropy_c"] == pytest.approx(0.025)
    assert seb_v2["min_ask"] == pytest.approx(0.01)
    assert seb_v2["min_model_confirm_edge"] == pytest.approx(0.0)
    assert seb_v2["mode_inversion_1b_veto_to_2b"] is True
    assert seb_v2["mode_inversion_1b_bayes_kelly_bypass"] is True
    assert seb_v2["min5_post_rounding_net_ev_filter"] is True
    assert seb_v2["enable_zero_magic_2b_v_bracket"] is True
    assert seb_v2["pair_min_leg_ask"] == pytest.approx(0.01)
    assert seb_v2["logit_market_prior_lambda_2b"] == pytest.approx(0.0)
    assert seb_v2["min_pair_p_exec"] == pytest.approx(0.0)
    assert seb_v2["min_leg_p_exec_2b"] == pytest.approx(0.0)
    assert seb_v2["min_pair_cost_2b"] == pytest.approx(0.02)
    assert seb_v2["max_pair_cost_2b"] == pytest.approx(0.99)
    assert seb_v2["min_pair_share_ev_roi_2b"] == pytest.approx(0.0)
    assert obs_v2["enable_sub_lane_b"] is False
    assert obs_v2["min_tau_pos_a"] == pytest.approx(0.25)
    assert obs_v2["min_tau_neg_a"] == pytest.approx(0.25)
    assert obs_v2["max_tau_a"] == pytest.approx(0.55)
    assert obs_v2["min_ask_a"] == pytest.approx(0.01)
    assert obs_v2["logit_market_prior_lambda_a"] == pytest.approx(0.0)
    assert obs_v2["enable_p0_variance_precision_ratio_a"] is True
    assert obs_v2["p0_variance_cap_at_bucket_width_a"] is True
    assert obs_v2["cold_upper_cushion_sigma_k_a"] == pytest.approx(0.45)
    assert obs_v2["forbid_open_tail_bucket_a"] is True
    assert obs_v2["taker_require_min_order_shares_a"] is True


def test_strategy_lanes_pointer_resolution_precedence_and_30s_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ptr_file = tmp_path / "strategy_lanes_active_pointer.json"
    v1_copy = tmp_path / "v1.json"
    v2_copy = tmp_path / "v2.json"
    env_copy = tmp_path / "env_override.json"
    v1_copy.write_text(LANES_V1_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    v2_copy.write_text(LANES_V2_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    env_copy.write_text(LANES_V1_PATH.read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setattr(strategy_lanes, "ACTIVE_POINTER_PATH", ptr_file)
    monkeypatch.setattr(strategy_lanes, "DEFAULT_PATH", v1_copy)
    monkeypatch.delenv(strategy_lanes.ENV_VAR, raising=False)

    # 1. No pointer file -> falls back to DEFAULT_PATH (v1)
    assert strategy_lanes.config_path() == v1_copy
    assert strategy_lanes.lane_settings("seb_edge_stop")["mode_inversion_1b_veto_to_2b"] is False

    # 2. Pointer switched to v2 -> resolves v2 (Plan B)
    ptr_file.write_text(
        json.dumps({"active_namespace": "strategy_lanes_v2", "config_path": str(v2_copy)}),
        encoding="utf-8",
    )
    assert strategy_lanes.config_path() == v2_copy
    seb_active = strategy_lanes.lane_settings("seb_edge_stop")
    assert seb_active["brake_entropy_c"] == pytest.approx(0.025)
    assert seb_active["mode_inversion_1b_veto_to_2b"] is True
    assert seb_active["min5_post_rounding_net_ev_filter"] is True

    # 3. Env override takes precedence over pointer
    monkeypatch.setenv(strategy_lanes.ENV_VAR, str(env_copy))
    assert strategy_lanes.config_path() == env_copy
    # Explicit path argument takes precedence over env override
    assert strategy_lanes.config_path(v2_copy) == v2_copy
    monkeypatch.delenv(strategy_lanes.ENV_VAR, raising=False)

    # 4. 30s atomic rollback: pointer switched back to v1 -> instantly restores v1
    ptr_file.write_text(
        json.dumps({"active_namespace": "strategy_lanes_v1", "config_path": str(v1_copy)}),
        encoding="utf-8",
    )
    assert strategy_lanes.config_path() == v1_copy
    assert strategy_lanes.lane_settings("seb_edge_stop")["mode_inversion_1b_veto_to_2b"] is False

    # 5. Missing target or corrupt pointer -> safely falls back to DEFAULT_PATH (v1)
    ptr_file.write_text(json.dumps({"config_path": str(tmp_path / "does_not_exist.json")}), encoding="utf-8")
    assert strategy_lanes.config_path() == v1_copy
    ptr_file.write_text("{corrupt json", encoding="utf-8")
    assert strategy_lanes.config_path() == v1_copy


def test_strategy_lanes_bool_validator_fails_closed_on_string_flag(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad_lanes.json"
    doc = json.loads(LANES_V2_PATH.read_text(encoding="utf-8"))
    doc["lanes"]["seb_edge_stop"]["mode_inversion_1b_veto_to_2b"] = "false"
    bad_file.write_text(json.dumps(doc), encoding="utf-8")

    loaded = strategy_lanes.load_strategy_lanes(bad_file)
    assert loaded["source"] == "unreadable"
    assert "lane_bool_invalid:seb_edge_stop.mode_inversion_1b_veto_to_2b" in loaded["reason"]
    assert loaded["lanes"]["seb_edge_stop"]["enabled"] is False


def _sample_mode_inversion_setup() -> tuple[list[str], dict[str, Any], list[dict[str, Any]]]:
    ordered = ["<=18°C", "19°C", "20°C", ">=21°C"]
    geom = finite_geometry(
        ordered,
        {
            "<=18°C": [None, 18.5],
            "19°C": [18.5, 19.5],
            "20°C": [19.5, 20.5],
            ">=21°C": [20.5, None],
        },
    )
    # Model P1 favors 19°C (0.50) with strong entangled neighbor 20°C (0.44);
    # market mid favors 20°C (0.37) over 19°C (0.24) -> mode inversion!
    # Combined pair ask = 0.25 + 0.38 = 0.63; P1 sum = 0.94 -> strong TAKER_2B fallback.
    p1 = {"<=18°C": 0.03, "19°C": 0.50, "20°C": 0.44, ">=21°C": 0.03}
    belief = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered,
        geometry=geom,
        p1_probabilities=p1,
        p_seb=p1,
        mu_fut_c=19.4,
        tau=0.60,
        brake_mode="p1_entropy_brake",
        brake_entropy_c=0.062,
    )
    assert belief is not None
    books = [
        {"bucket": "<=18°C", "best_bid": 0.01, "best_ask": 0.03, "ask_levels": [{"price": 0.03, "shares": 50.0}], "bid_levels": [{"price": 0.01, "shares": 50.0}]},
        {"bucket": "19°C", "best_bid": 0.20, "best_ask": 0.22, "ask_levels": [{"price": 0.22, "shares": 50.0}], "bid_levels": [{"price": 0.20, "shares": 50.0}]},
        {"bucket": "20°C", "best_bid": 0.36, "best_ask": 0.38, "ask_levels": [{"price": 0.38, "shares": 50.0}], "bid_levels": [{"price": 0.36, "shares": 50.0}]},
        {"bucket": ">=21°C", "best_bid": 0.01, "best_ask": 0.03, "ask_levels": [{"price": 0.03, "shares": 50.0}], "bid_levels": [{"price": 0.01, "shares": 50.0}]},
    ]
    return ordered, belief, books


def test_mode_inversion_1b_veto_routes_to_2b_and_preserves_legacy_when_off() -> None:
    ordered, belief, books = _sample_mode_inversion_setup()
    base_cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "brake_mode": "p1_entropy_brake",
        "brake_entropy_c": 0.062,
        "require_bayes_product_dominance_1b": False,
        "steady_min_kelly_f": 0.28,
        "enable_2b_cover": True,
        "min_tau_2b": 0.45,
        "enable_maker_wide": False,
    }

    # Legacy (flag False): picks TAKER_1B on 19°C
    res_off = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=ordered,
        belief=belief,
        book_buckets=books,
        local_hour=14,
        cfg={**base_cfg, "mode_inversion_1b_veto_to_2b": False},
    )
    assert res_off["selected"] is not None
    assert res_off["selected"]["execution_mode"] == seb_lane.MODE_TAKER_1B
    assert res_off["selected"]["bucket"] == "19°C"

    # Plan B (flag True): vetoes inverted 19°C 1B and cleanly falls through to TAKER_2B (19°C+20°C)
    res_on = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=ordered,
        belief=belief,
        book_buckets=books,
        local_hour=14,
        cfg={**base_cfg, "mode_inversion_1b_veto_to_2b": True},
    )
    assert res_on["selected"] is not None
    assert res_on["selected"]["execution_mode"] == seb_lane.MODE_TAKER_2B
    assert res_on["selected"]["buckets"] == ("19°C", "20°C")
    assert res_on["best_raw"].get("mode_inversion_1b_vetoed") is True
    assert res_on["best_raw"].get("market_mode_bucket") == "20°C"

    # Plan B (flag True) when no valid 2B exists -> logs clear mode_inversion_1b_vetoed refusal
    res_no_2b = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=ordered,
        belief=belief,
        book_buckets=books,
        local_hour=14,
        cfg={**base_cfg, "mode_inversion_1b_veto_to_2b": True, "enable_2b_cover": False},
    )
    assert res_no_2b["selected"] is None
    assert str(res_no_2b["refusal"]).startswith("mode_inversion_1b_vetoed:19°C<mkt_mode=20°C")


def test_min5_post_rounding_net_ev_helpers_1b_and_2b() -> None:
    # 1B: borderline edge passes before 0.001 recycle friction, fails after recycle friction
    err_1b = seb_lane.min5_post_rounding_net_ev_1b_refusal(
        shares=5.0,
        cost_usdc=3.50,  # eff_px = 0.70
        p_exec=0.7842,   # raw edge = 0.0842 >= 0.0840, but 0.7842 * 0.999 - 0.70 = 0.083416 < 0.0840
        p1=0.80,
        req_edge=0.084,
        spread=0.04,
    )
    assert err_1b is not None and err_1b.startswith("min5_1b_net_ev_fail:")

    ok_1b = seb_lane.min5_post_rounding_net_ev_1b_refusal(
        shares=5.0,
        cost_usdc=3.00,  # eff_px = 0.60
        p_exec=0.78,
        p1=0.82,
        req_edge=0.112,
        spread=0.04,
    )
    assert ok_1b is None

    # 2B: 5-share rounding on expensive leg leaves share-weighted net ROI below +6% after 0.999 friction
    err_2b = seb_lane.min5_post_rounding_net_ev_2b_refusal(
        shares_1=5.0,
        shares_2=5.0,
        p1_1=0.45,
        p1_2=0.40,
        total_cost_usdc=4.01,  # gross EV = 4.25 (+5.98%), net after 0.999 = 4.24575 -> ROI +5.88% < 6.0%
        min_pair_share_ev_roi_2b=0.06,
    )
    assert err_2b is not None and err_2b.startswith("min5_2b_net_ev_fail:")

    ok_2b = seb_lane.min5_post_rounding_net_ev_2b_refusal(
        shares_1=5.0,
        shares_2=5.0,
        p1_1=0.50,
        p1_2=0.42,
        total_cost_usdc=3.80,
        min_pair_share_ev_roi_2b=0.06,
    )
    assert ok_2b is None


def test_plan_seb_edge_stop_min5_net_ev_filter_flag_controls_1b_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end check inside `plan_seb_edge_stop`: flag False admits borderline 1B, flag True refuses."""
    conn = sqlite3.connect(":memory:")
    seb_lane.ensure_lane_schema(conn)
    ordered = ["<=18°C", "19°C", "20°C", ">=21°C"]
    geom = finite_geometry(
        ordered,
        {
            "<=18°C": [None, 18.5],
            "19°C": [18.5, 19.5],
            "20°C": [19.5, 20.5],
            ">=21°C": [20.5, None],
        },
    )
    # Construct borderline 1B at ask=0.70, req_edge = 0.28*(1-0.70) = 0.0840.
    # Choose p1 so p_exec = 0.7843 (passes 0.7843 - 0.70 = 0.0843 >= 0.0840 when flag=False,
    # but fails 0.7843 * 0.999 - 0.70 = 0.083516 < 0.0840 when min5_post_rounding_net_ev_filter=True!).
    p1_map = {"<=18°C": 0.02, "19°C": 0.8115, "20°C": 0.1485, ">=21°C": 0.02}
    belief = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered,
        geometry=geom,
        p1_probabilities=p1_map,
        p_seb=p1_map,
        mu_fut_c=19.0,
        tau=0.65,
        brake_mode="p1_entropy_brake",
        brake_entropy_c=0.062,
    )
    assert belief is not None
    # Verify borderline condition: raw adj_edge >= 0.084, post-0.999 net_edge < 0.084
    pe_19 = belief["p_exec"]["19°C"]
    assert 0.7840 <= pe_19 < 0.7848, f"Adjust test fixture p1_map; got pe_19={pe_19}"

    fake_inputs = {
        "model_envelope_id": "env_test",
        "posterior_version": "p0_seb_bayes_v36_1",
        "model_decision_at_utc": "2026-12-24T13:55:00Z",
        "model_age_seconds": 300.0,
        "model_envelope_sha256": "a" * 64,
        "p0_root_checkpoint_id": "p0_root_test",
        "p0_root_content_sha256": "b" * 64,
        "geometry": geom,
        "ordered_buckets": ordered,
        "bucket_width_c": 1.0,
        "mu_fut_c": 19.0,
        "sigma_fut_c": 0.5,
        "nu": 6.0,
        "p0_mu_c": 19.0,
        "rmax_c": 18.8,
        "p1": belief["p1"],
        "p_seb": belief["p_seb"],
        "p_exec": belief["p_exec"],
        "belief": belief,
        "seb_regime": belief["seb_regime"],
        "p_peak_locked": belief["p_peak_locked"],
        "peak_regime": "NORMAL_SOLAR",
        "post_pk_adv": 0.0,
        "hours_to_peak": 1.0,
        "cooling_from_peak_c": 0.0,
        "rad_forcing_c": 0.0,
        "wind_forcing_c": 0.0,
        "upper_air_forcing_c": 0.0,
        "shallow_inv_forcing_c": 0.0,
        "evidence_hour": 14,
        "hard_excluded_buckets": [],
        "evidence_mode": "FULL_SAT_MOS",
        "satellite_source_mode": "LIVE",
        "satellite_degraded_today": False,
        "tau": 0.65,
        "canonical_observation_event_id": "obs_1",
        "suspend_lock_cap": False,
    }
    fake_book = {
        "snapshot_id": "snap_1",
        "book_source": "official_ws",
        "observed_at": "2026-12-24T13:59:50Z",
        "age_seconds": 10.0,
        "buckets": [
            {"bucket": "<=18°C", "token_id": "t0", "best_bid": 0.01, "best_ask": 0.03, "ask_levels": [{"price": 0.03, "shares": 50.0}], "bid_levels": [{"price": 0.01, "shares": 50.0}]},
            {"bucket": "19°C", "token_id": "t1", "best_bid": 0.68, "best_ask": 0.70, "ask_levels": [{"price": 0.70, "shares": 50.0}], "bid_levels": [{"price": 0.68, "shares": 50.0}]},
            {"bucket": "20°C", "token_id": "t2", "best_bid": 0.13, "best_ask": 0.16, "ask_levels": [{"price": 0.16, "shares": 50.0}], "bid_levels": [{"price": 0.13, "shares": 50.0}]},
            {"bucket": ">=21°C", "token_id": "t3", "best_bid": 0.01, "best_ask": 0.03, "ask_levels": [{"price": 0.03, "shares": 50.0}], "bid_levels": [{"price": 0.01, "shares": 50.0}]},
        ],
    }

    monkeypatch.setattr(seb_lane, "_active_v10_scopes", lambda *a, **kw: [("EGLL", "2026-12-24", "UTC")])
    monkeypatch.setattr(seb_lane, "_book", lambda *a, **kw: (fake_book, None))
    monkeypatch.setattr(seb_lane, "_station_settlement_unit", lambda *a, **kw: "C")
    monkeypatch.setattr(
        seb_lane,
        "_registry_rows",
        lambda *a, **kw: {"19°C": {"yes_token": "t1", "tick_size": 0.01, "min_size": 5.0, "accepting_orders": 1}},
    )
    monkeypatch.setattr(seb_lane, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(seb_lane, "open_buy_orders_on_station_day", lambda *a, **kw: [])
    monkeypatch.setattr(seb_lane, "canonical_observation_freshness_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(seb_lane, "observation_transit_or_stale_floor_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(seb_lane, "madis_soft_bucket_exceeded_refusal", lambda *a, **kw: None)

    base_cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "stake_usdc": 3.0,
        "brake_mode": "p1_entropy_brake",
        "brake_entropy_c": 0.062,
        "steady_min_kelly_f": 0.28,
        "walk_ticks": 0,
        "enable_2b_cover": False,
        "enable_maker_wide": False,
    }

    # With flag False: borderline 1B is planned cleanly
    res_off = seb_lane.plan_seb_edge_stop(
        conn,
        None,
        now_utc="2026-12-24T14:00:00Z",
        cfg={**base_cfg, "min5_post_rounding_net_ev_filter": False},
        gate=lambda st, c: {"admitted": True},
        manifest_root=lambda: None,
        read_inputs=lambda *a, **kw: (fake_inputs, None),
    )
    assert len(res_off["plans"]) == 1
    assert res_off["plans"][0]["bucket"] == "19°C"

    # With flag True: same borderline 1B is refused with min5_1b_net_ev_fail
    conn2 = sqlite3.connect(":memory:")
    seb_lane.ensure_lane_schema(conn2)
    res_on = seb_lane.plan_seb_edge_stop(
        conn2,
        None,
        now_utc="2026-12-24T14:00:00Z",
        cfg={**base_cfg, "min5_post_rounding_net_ev_filter": True},
        gate=lambda st, c: {"admitted": True},
        manifest_root=lambda: None,
        read_inputs=lambda *a, **kw: (fake_inputs, None),
    )
    assert len(res_on["plans"]) == 0
    assert any(str(e.get("refusal") or "").startswith("min5_1b_net_ev_fail:") for e in res_on["evaluations"])


def test_zero_magic_1b_mode_inversion_and_low_ask_unlock() -> None:
    """Verify Option-1 (Z1b) eliminates all 3 1B magic thresholds cleanly."""
    ordered = ["<=17°C", "18°C", "19°C", "20°C", ">=21°C"]
    geom = finite_geometry(
        ordered,
        {
            "<=17°C": [None, 17.5],
            "18°C": [17.5, 18.5],
            "19°C": [18.5, 19.5],
            "20°C": [19.5, 20.5],
            ">=21°C": [20.5, None],
        },
    )
    def _mk_bkt(b: str, bid: float, ask: float) -> dict[str, Any]:
        return {
            "bucket": b,
            "best_bid": bid,
            "best_ask": ask,
            "bid_levels": [{"price": bid, "shares": 50.0}],
            "ask_levels": [{"price": ask, "shares": 50.0}],
        }

    # 1. Blind spot of retired 0.72/0.18 cutoffs: P1(19°C)=0.42, P1(20°C)=0.14 (sum=0.56 < 0.72 and 0.14 < 0.18),
    # yet market consensus still favors 20°C (mid=0.35 > mid(19°C)=0.13) -> 0-magic gate MUST veto solo 1B!
    p1_scattered = {"<=17°C": 0.04, "18°C": 0.25, "19°C": 0.42, "20°C": 0.14, ">=21°C": 0.15}
    by_bkt_scattered = {
        "<=17°C": _mk_bkt("<=17°C", 0.01, 0.03),
        "18°C": _mk_bkt("18°C", 0.18, 0.20),
        "19°C": _mk_bkt("19°C", 0.12, 0.14),
        "20°C": _mk_bkt("20°C", 0.34, 0.36),
        ">=21°C": _mk_bkt(">=21°C", 0.10, 0.12),
    }
    inv_hit, mkt_bkt = seb_lane.detect_mode_inversion_1b(
        ordered_buckets=ordered,
        selected_bucket="19°C",
        p1_map=p1_scattered,
        by_bucket=by_bkt_scattered,
        min_live_idx=0,
    )
    assert inv_hit is True and mkt_bkt == "20°C"

    # 2. Stale high quote on physically exceeded dead floor bucket (< min_live_idx) MUST be ignored
    by_bkt_dead_floor = {
        "<=17°C": _mk_bkt("<=17°C", 0.60, 0.64),  # dead exceeded floor with stale quote
        "18°C": _mk_bkt("18°C", 0.05, 0.07),
        "19°C": _mk_bkt("19°C", 0.11, 0.13),
        "20°C": _mk_bkt("20°C", 0.06, 0.08),
        ">=21°C": _mk_bkt(">=21°C", 0.02, 0.04),
    }
    inv_dead, mkt_live = seb_lane.detect_mode_inversion_1b(
        ordered_buckets=ordered,
        selected_bucket="19°C",
        p1_map=p1_scattered,
        by_bucket=by_bkt_dead_floor,
        min_live_idx=1,
    )
    assert inv_dead is False and mkt_live == "19°C"

    # 3. Low-ask (< 0.18) 1B unlock when leading the live book and passing Kelly edge
    p1_low_ask = {"<=17°C": 0.0, "18°C": 0.16, "19°C": 0.52, "20°C": 0.16, ">=21°C": 0.16}
    belief_low = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered,
        geometry=geom,
        p1_probabilities=p1_low_ask,
        p_seb=p1_low_ask,
        mu_fut_c=19.0,
        tau=0.55,
        hard_excluded_buckets=["<=17°C"],
        brake_mode="p1_entropy_brake",
        brake_entropy_c=0.062,
    )
    assert belief_low is not None
    books_low = [
        _mk_bkt("<=17°C", 0.01, 0.02),
        _mk_bkt("18°C", 0.07, 0.09),
        _mk_bkt("19°C", 0.10, 0.12),
        _mk_bkt("20°C", 0.07, 0.09),
        _mk_bkt(">=21°C", 0.07, 0.09),
    ]
    active_seb_cfg = strategy_lanes.load_strategy_lanes(LANES_V2_PATH)["lanes"]["seb_edge_stop"]
    sel_low = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=ordered,
        belief=belief_low,
        book_buckets=books_low,
        hard_excluded_buckets=["<=17°C"],
        local_hour=14,
        cfg=active_seb_cfg,
    )
    assert sel_low["selected"] is not None
    assert sel_low["selected"]["execution_mode"] == seb_lane.MODE_TAKER_1B
    assert sel_low["selected"]["bucket"] == "19°C"
    assert sel_low["selected"]["best_ask"] == pytest.approx(0.12)


def test_zero_magic_2b_b5a_v_bracket_and_conditional_kelly() -> None:
    """Verify Plan B5a replaces all 6 2B magic numbers with 0-new-param V-bracket & conditional Kelly."""
    # 1. RKPK 12-19 style single-leg ask > max_ask (0.79 > 0.76) rejected even if csum=0.84
    assert seb_lane.check_zero_magic_2b_v_bracket(
        pe1=0.503, pe2=0.425, ask1=0.05, ask2=0.79, max_leg_ask=0.76, steady_min_kelly_f=0.28, pi_bayes_pair=0.95
    ) is False

    # 2. V-envelope rejects both high-sum unimodal parasite (0.84 + 0.09) and low-sum wide-tail (0.54 + 0.18)
    assert seb_lane.check_zero_magic_2b_v_bracket(
        pe1=0.84, pe2=0.09, ask1=0.68, ask2=0.04, max_leg_ask=0.76, steady_min_kelly_f=0.28, pi_bayes_pair=0.93
    ) is False
    assert seb_lane.check_zero_magic_2b_v_bracket(
        pe1=0.54, pe2=0.18, ask1=0.35, ask2=0.12, max_leg_ask=0.76, steady_min_kelly_f=0.28, pi_bayes_pair=0.78
    ) is False

    # 3. Admits analytical vertex (~0.641 + 0.180) and OPKC 12-19 cross-boundary hedge (0.327 @ 0.12 + 0.487 @ 0.53)
    assert seb_lane.check_zero_magic_2b_v_bracket(
        pe1=0.641, pe2=0.180, ask1=0.48, ask2=0.12, max_leg_ask=0.76, steady_min_kelly_f=0.28, pi_bayes_pair=0.85
    ) is True
    assert seb_lane.check_zero_magic_2b_v_bracket(
        pe1=0.327, pe2=0.487, ask1=0.12, ask2=0.53, max_leg_ask=0.76, steady_min_kelly_f=0.28, pi_bayes_pair=0.86
    ) is True

    # 4. Rejects when outside market leader drags pi_Bayes(pair) below 1 - f_K (0.65 < 0.72)
    assert seb_lane.check_zero_magic_2b_v_bracket(
        pe1=0.300, pe2=0.442, ask1=0.085, ask2=0.388, max_leg_ask=0.76, steady_min_kelly_f=0.28, pi_bayes_pair=0.651
    ) is False

    # 5. Post-5-share rounding conditional-payout Kelly conservation:
    # Keeps asymmetric cheap-leg multi-share winner (q1=10 @ 0.08, q2=5 @ 0.50, tot_c=3.30)
    assert seb_lane.post_rounding_2b_conditional_kelly_refusal(
        shares_1=10.0, shares_2=5.0, pe_1=0.25, pe_2=0.55,
        total_cost_usdc=3.30, spread_sum=0.06, steady_min_kelly_f=0.28,
    ) is None
    # Rejects thin post-rounding ticket where 5-share rounding eroded conditional Kelly fraction below 0.28
    err_thin = seb_lane.post_rounding_2b_conditional_kelly_refusal(
        shares_1=5.0, shares_2=5.0, pe_1=0.35, pe_2=0.48,
        total_cost_usdc=4.05, spread_sum=0.08, steady_min_kelly_f=0.28,
    )
    assert err_thin is not None and err_thin.startswith("post_round_2b_kelly_fail:")

    # 6. Scheme P1 scale-invariant per-share cost cap (`max_cost_per_min_share = 4.5 / 5.0 = 0.90`):
    # Blocks dial-scaled penny-win ticket (e.g. stake dial=9U where thin main leg stayed at 5 shares / $4.99 cost -> 0.998 > 0.90)
    err_cost_sh = seb_lane.post_rounding_2b_conditional_kelly_refusal(
        shares_1=13.16, shares_2=5.0, pe_1=0.545, pe_2=0.393,
        total_cost_usdc=4.99, spread_sum=0.068, steady_min_kelly_f=0.28,
        max_cost_per_min_share=0.90,
    )
    assert err_cost_sh is not None and err_cost_sh.startswith("post_round_2b_min_share_cost_high:")
    # Admits balanced KORD-style 5+5 shares @ $4.40 (`4.40 / 5.0 = 0.88 <= 0.90`, `pe_sum = 0.964`)
    assert seb_lane.post_rounding_2b_conditional_kelly_refusal(
        shares_1=5.0, shares_2=5.0, pe_1=0.47, pe_2=0.494,
        total_cost_usdc=4.40, spread_sum=0.06, steady_min_kelly_f=0.28,
        max_cost_per_min_share=0.90,
    ) is None


def test_c2_mode_inversion_1b_bayes_kelly_bypass_and_falling_knife_guard() -> None:
    """Verify C2 (B2d) 0-DOF single-bucket Bayes-Kelly bypass (`pi_Bayes >= 1 - f_K` & `drop60 >= 0`):
      1. Stale market mode (mid 0.35 > 0.21) with overwhelming unimodal P1 (0.86 vs 0.10)
         where `pi_Bayes(19°C) >= 0.72` and `ask_drop_60m >= 0` bypasses dead-end veto -> `TAKER_1B`
         (whereas 2B B5a rejects the 0.10 weak leg).
      2. Identical probabilities with active 60m price drop (`ask_drop_60m = -0.04 < 0`)
         MUST still veto `TAKER_1B` to prevent winter falling-knife catches.
      3. Bimodal setup (`P1 = 0.50 vs 0.44`, `pi_Bayes = 0.39 < 0.72`) still vetoes `1B` -> `TAKER_2B`.
      4. When `mode_inversion_1b_bayes_kelly_bypass=False`, legacy 100% inversion veto holds.
    """
    ordered = ["<=18°C", "19°C", "20°C", ">=21°C"]
    geom = finite_geometry(
        ordered,
        {
            "<=18°C": [None, 18.5],
            "19°C": [18.5, 19.5],
            "20°C": [19.5, 20.5],
            ">=21°C": [20.5, None],
        },
    )
    p1_unimodal = {"<=18°C": 0.02, "19°C": 0.86, "20°C": 0.10, ">=21°C": 0.02}
    belief = seb_lane.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered,
        geometry=geom,
        p1_probabilities=p1_unimodal,
        p_seb=p1_unimodal,
        mu_fut_c=19.0,
        tau=0.55,
        brake_mode="p1_entropy_brake",
        brake_entropy_c=0.062,
    )
    assert belief is not None

    def _books(drop60_19: float) -> list[dict[str, Any]]:
        return [
            {"bucket": "<=18°C", "best_bid": 0.01, "best_ask": 0.03, "ask_drop_60m": 0.0, "mid_drop_60m": 0.0,
             "ask_levels": [{"price": 0.03, "shares": 50.0}], "bid_levels": [{"price": 0.01, "shares": 50.0}]},
            {"bucket": "19°C", "best_bid": 0.20, "best_ask": 0.22, "ask_drop_60m": drop60_19, "mid_drop_60m": drop60_19,
             "ask_levels": [{"price": 0.22, "shares": 50.0}], "bid_levels": [{"price": 0.20, "shares": 50.0}]},
            {"bucket": "20°C", "best_bid": 0.34, "best_ask": 0.36, "ask_drop_60m": 0.0, "mid_drop_60m": 0.0,
             "ask_levels": [{"price": 0.36, "shares": 50.0}], "bid_levels": [{"price": 0.34, "shares": 50.0}]},
            {"bucket": ">=21°C", "best_bid": 0.01, "best_ask": 0.03, "ask_drop_60m": 0.0, "mid_drop_60m": 0.0,
             "ask_levels": [{"price": 0.03, "shares": 50.0}], "bid_levels": [{"price": 0.01, "shares": 50.0}]},
        ]

    active_cfg = strategy_lanes.load_strategy_lanes(LANES_V2_PATH)["lanes"]["seb_edge_stop"]

    # Case 1: Steady stale book (`drop60 == 0.0`) -> `pi_Bayes(19°C) = (0.86*0.21)/(0.86*0.21+0.10*0.35+0.04*0.02) = 0.833 >= 0.72` -> TAKER_1B!
    res_steady = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=ordered,
        belief=belief,
        book_buckets=_books(0.0),
        local_hour=14,
        cfg=active_cfg,
    )
    assert res_steady["selected"] is not None
    assert res_steady["selected"]["execution_mode"] == seb_lane.MODE_TAKER_1B
    assert res_steady["selected"]["bucket"] == "19°C"
    assert res_steady["selected"]["mode_inversion_1b_bayes_kelly_bypassed"] is True
    assert res_steady["selected"]["mode_inversion_1b_pi_bayes"] >= 0.72

    # Case 2: Active 60m falling knife (`drop60 == -0.04 < 0`) -> bypass refused, 2B B5a also rejects 10% leg -> None!
    res_drop = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=ordered,
        belief=belief,
        book_buckets=_books(-0.04),
        local_hour=14,
        cfg=active_cfg,
    )
    assert res_drop["selected"] is None
    assert str(res_drop["refusal"]).startswith("mode_inversion_1b_vetoed:19°C<mkt_mode=20°C")

    # Case 3: Bimodal setup (`pi_Bayes(19°C) < 0.72`) with active C2 config -> still vetoes 1B cleanly to TAKER_2B!
    ord_bi, bel_bi, bks_bi = _sample_mode_inversion_setup()
    res_bi = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=ord_bi,
        belief=bel_bi,
        book_buckets=bks_bi,
        local_hour=14,
        cfg={**active_cfg, "require_bayes_product_dominance_1b": False},
    )
    assert res_bi["selected"] is not None
    assert res_bi["selected"]["execution_mode"] == seb_lane.MODE_TAKER_2B
    assert res_bi["selected"]["buckets"] == ("19°C", "20°C")

    # Case 4: Bypass flag False -> legacy 100% inversion veto even on steady unimodal book
    res_flag_off = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=ordered,
        belief=belief,
        book_buckets=_books(0.0),
        local_hour=14,
        cfg={**active_cfg, "mode_inversion_1b_bayes_kelly_bypass": False},
    )
    assert res_flag_off["selected"] is None
    assert str(res_flag_off["refusal"]).startswith("mode_inversion_1b_vetoed:19°C<mkt_mode=20°C")
