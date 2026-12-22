"""Guard test: CLOB L2 replay precompute functions must dynamically track live `disagree_penalty_k`
in `config/trading/strategy_lanes_v1.json` (never stale hardcoded `0.25`)."""
from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from bayes_basket_target.mos_increment_likelihood import finite_geometry
import optimize_joint_portfolio_l2 as jpl2
import replay_live_regime_clob as rlc


def _live_cfg_disagree_k() -> float:
    cfg = json.loads((ROOT / "config/trading/strategy_lanes_v1.json").read_text(encoding="utf-8"))
    return float(cfg["lanes"]["seb_edge_stop"]["disagree_penalty_k"])


def _mini_l2_panel() -> dict:
    ordered = ["<=19°C", "20°C", "21°C", ">=22°C"]
    ivs = [(None, 19.5), (19.5, 20.5), (20.5, 21.5), (21.5, None)]
    geom = finite_geometry(ordered, dict(zip(ordered, ivs)))
    p0_probs = {"<=19°C": 0.10, "20°C": 0.40, "21°C": 0.35, ">=22°C": 0.15}
    p1_vec = [0.05, 0.55, 0.30, 0.10]
    pseb_vec = [0.02, 0.72, 0.21, 0.05]
    st, day, H, sub = "ZGGG", "2026-10-15", 13, 2
    return {
        "sd_meta": {
            (st, day): {
                "ordered": ordered,
                "intervals": ivs,
                "geom": geom,
                "p0_probs": p0_probs,
                "is_int": True,
                "season": "AUTUMN",
                "unit": "C",
                "winner_k": 1,
            }
        },
        "frames": {
            (st, day, H): {
                "ordered": ordered,
                "ex_idx": [],
                "p1_vec": p1_vec,
                "pseb_vec": pseb_vec,
                "p1_map": dict(zip(ordered, p1_vec)),
                "pseb_map": dict(zip(ordered, pseb_vec)),
                "p0_mu_c": 20.55,
                "mu_fut_c": 20.10,
                "sigma_fut_c": 0.55,
                "sigma_fut_eff_c": 0.62,
                "nu": 6.0,
                "tau": 0.60,
                "raw_cool_c": 0.4,
                "cool_day_c": 0.4,
                "rad_forcing_c": -0.1,
                "wind_forcing_c": 0.0,
                "upper_air_forcing_c": 0.0,
                "shallow_inv_forcing_c": 0.0,
                "snow_melt_pin": 0.0,
                "rem_climb_c": 0.2,
                "rmax_c": 20.0,
                "p_peak_locked": 0.72,
                "peak_regime": "NORMAL_SOLAR",
                "post_pk_adv": 0.0,
                "hours_to_peak": 1.0,
                "delta_total_c": -0.25,
            }
        },
        "mp_books": {
            (st, day, H, sub): {
                "last_metar_h": H,
                "causal_ex_idx": [],
                "ticks": [0.01, 0.01, 0.01, 0.01],
                "asks": [0.05, 0.48, 0.35, 0.14],
                "bids": [0.03, 0.45, 0.32, 0.11],
                "ask_lvls": [
                    [(0.05, 50.0)],
                    [(0.48, 50.0)],
                    [(0.35, 50.0)],
                    [(0.14, 50.0)],
                ],
                "bid_lvls": [
                    [(0.03, 50.0)],
                    [(0.45, 50.0)],
                    [(0.32, 50.0)],
                    [(0.11, 50.0)],
                ],
            }
        },
    }


def test_precompute_signatures_and_resolvers_match_live_strategy_lanes():
    live_k = _live_cfg_disagree_k()
    sig_rlc = inspect.signature(rlc.precompute_multipoint_joints)
    sig_jp = inspect.signature(jpl2.precompute_multipoint_states)
    assert sig_rlc.parameters["disagree_k"].default is None
    assert sig_jp.parameters["disagree_k"].default is None
    assert rlc.resolve_live_disagree_penalty_k() == live_k
    assert jpl2.resolve_live_disagree_penalty_k() == live_k


def test_precompute_default_stamps_live_disagree_k_and_allows_explicit_override():
    live_k = _live_cfg_disagree_k()
    panel = _mini_l2_panel()
    key = ("ZGGG", "2026-10-15", 13, 2)

    jc_rlc = rlc.precompute_multipoint_joints(panel)
    jc_jp = jpl2.precompute_multipoint_states(panel)
    live_brake = rlc.resolve_live_brake_config()
    assert abs(float(jc_rlc[key]["disagree_penalty_k"]) - live_k) < 1e-12
    assert abs(float(jc_jp[key]["joint"]["disagree_penalty_k"]) - live_k) < 1e-12
    assert jc_rlc[key]["brake_mode"] == live_brake["brake_mode"]
    assert jc_jp[key]["joint"]["brake_mode"] == live_brake["brake_mode"]
    assert abs(float(jc_rlc[key]["p_exec"]["20°C"]) - float(jc_jp[key]["joint"]["p_exec"]["20°C"])) < 1e-12
    if live_brake["brake_mode"] == "p1_entropy_brake":
        # Pure-P1 entropy brake: P_exec(20°C) = P1(20°C) - c_H * H_norm(P1), completely invariant to P_seb
        import math
        p1_v = [0.05, 0.55, 0.30, 0.10]
        h_norm = -sum(p * math.log(p) for p in p1_v) / math.log(4.0)
        exp_pe = round(max(0.0, 0.55 - live_brake["brake_entropy_c"] * h_norm), 6)
        assert abs(float(jc_rlc[key]["p_exec"]["20°C"]) - exp_pe) < 1e-6
        assert abs(float(jc_jp[key]["joint"]["p_exec"]["20°C"]) - exp_pe) < 1e-6
    elif live_k == 0.0:
        assert abs(float(jc_rlc[key]["p_exec"]["20°C"]) - 0.55) < 1e-6
        assert abs(float(jc_jp[key]["joint"]["p_exec"]["20°C"]) - 0.55) < 1e-6

    # Explicit historical override (e.g. 0.25) must still work when intentionally requested
    jc_rlc_25 = rlc.precompute_multipoint_joints(panel, disagree_k=0.25)
    jc_jp_25 = jpl2.precompute_multipoint_states(panel, disagree_k=0.25)
    assert abs(float(jc_rlc_25[key]["disagree_penalty_k"]) - 0.25) < 1e-12
    assert abs(float(jc_jp_25[key]["joint"]["disagree_penalty_k"]) - 0.25) < 1e-12
    assert float(jc_rlc_25[key]["p_exec"]["20°C"]) < 0.55 - 0.03


def test_pure_p1_entropy_brake_is_strictly_invariant_to_stage_a_pseb_and_plock():
    """Guard test: under active `p1_entropy_brake`, changing Stage-A `P_seb` & `p_peak_locked`
    must cause ZERO drift in `P_exec`, 1B/2B selection, or `p1_mid` stop-loss."""
    from bayes_basket_target import seb_edge_stop_lane as seb_lane
    from bayes_basket_target.strategy_lanes import load_strategy_lanes

    panel_a = _mini_l2_panel()
    panel_b = _mini_l2_panel()
    key = ("ZGGG", "2026-10-15", 13, 2)
    # Perturb Stage-A private P_seb (even flipping its mode!) and p_peak_locked wildly while keeping P1 identical
    fr_b = panel_b["frames"][("ZGGG", "2026-10-15", 13)]
    fr_b["pseb_vec"] = [0.40, 0.15, 0.35, 0.10]
    fr_b["pseb_map"] = dict(zip(fr_b["ordered"], fr_b["pseb_vec"]))
    fr_b["p_peak_locked"] = 0.02

    ja = rlc.precompute_multipoint_joints(panel_a)[key]
    jb = rlc.precompute_multipoint_joints(panel_b)[key]
    assert ja["p_exec"] == jb["p_exec"]
    assert ja["mode_bucket"] == jb["mode_bucket"] == "20°C"
    assert ja["p_peak_locked"] == jb["p_peak_locked"] == 0.05  # P1[b0], never Stage-A P_seb[b0]

    cfg = load_strategy_lanes()["lanes"]["seb_edge_stop"]
    book_rows = [
        {"bucket": "20°C", "price_tick_size": 0.01, "ask_available": True,
         "ask_levels": [{"price": 0.30, "shares": 50.0}], "bid_levels": [{"price": 0.28, "shares": 50.0}],
         "ask_drop_60m": 0.0, "mid_drop_60m": 0.0},
    ]
    sel_a = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=fr_b["ordered"], belief=ja, book_buckets=book_rows, local_hour=13, cfg=cfg
    )
    sel_b = seb_lane.select_seb_bsm_p1_action(
        ordered_buckets=fr_b["ordered"], belief=jb, book_buckets=book_rows, local_hour=13, cfg=cfg
    )
    assert sel_a["selected"] is not None and sel_b["selected"] is not None
    assert sel_a["selected"]["bucket"] == sel_b["selected"]["bucket"] == "20°C"
    assert sel_a["selected"]["req_edge"] == sel_b["selected"]["req_edge"] == round(0.28 * (1.0 - 0.30), 6)

    # Pure-P1 stop-loss (`p1_mid`) ignores Stage-A P_seb
    st_a = seb_lane.evaluate_stop_loss_mid(
        entry_px=0.45, p_seb_bucket=0.90, p1_bucket=0.25, best_bid=0.30, best_ask=0.32, stop_policy="p1_mid"
    )
    st_b = seb_lane.evaluate_stop_loss_mid(
        entry_px=0.45, p_seb_bucket=0.05, p1_bucket=0.25, best_bid=0.30, best_ask=0.32, stop_policy="p1_mid"
    )
    assert st_a == st_b and st_a["trigger"] is True
