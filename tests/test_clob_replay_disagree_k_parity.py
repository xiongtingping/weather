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
    assert abs(float(jc_rlc[key]["disagree_penalty_k"]) - live_k) < 1e-12
    assert abs(float(jc_jp[key]["joint"]["disagree_penalty_k"]) - live_k) < 1e-12
    # When live_k == 0.0, P_exec must equal exact min(P1, P_seb) with zero penalty subtraction
    if live_k == 0.0:
        assert abs(float(jc_rlc[key]["p_exec"]["20°C"]) - 0.55) < 1e-6
        assert abs(float(jc_jp[key]["joint"]["p_exec"]["20°C"]) - 0.55) < 1e-6

    # Explicit historical override (e.g. 0.25) must still work when intentionally requested
    jc_rlc_25 = rlc.precompute_multipoint_joints(panel, disagree_k=0.25)
    jc_jp_25 = jpl2.precompute_multipoint_states(panel, disagree_k=0.25)
    assert abs(float(jc_rlc_25[key]["disagree_penalty_k"]) - 0.25) < 1e-12
    assert abs(float(jc_jp_25[key]["joint"]["disagree_penalty_k"]) - 0.25) < 1e-12
    assert float(jc_rlc_25[key]["p_exec"]["20°C"]) < 0.55 - 0.03
