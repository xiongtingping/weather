"""Permanent anti-future-leakage regression guards for the L2 CLOB backtest pipeline.

Locks down the confirmed P0/P1 backtest leakage vectors audited on 2026-12-20:
  1. `build_live_regime_l2_v29_panel.py` MUST NOT overwrite cleaned `rows_29` with legacy
     EOH `rows_w11`, MUST NOT import/call `H:59` `apply_live_3177f070e_contract`, and MUST
     compute `ex_idx` strictly from `src["rm"]` rather than stale EOH `orig_fr["ex_idx"]`.
  2. `replay_live_regime_clob.frame_leaks_future_vs_book` & `resolve_causal_checkpoint_frame`
     MUST reject any frame containing:
       - future dead buckets (`ex_fr - causal_ex_idx != empty`)
       - future higher running max (`fr["rmax_c"] > bk["rmax_asof"]`)
       - future METAR timestamp (`fr["eff_local_hour"] > H + local_minute/60`)
     (reproducing real historical cases: MMMX 2026-10-03 09:06 vs 09:13 SPECI,
     KSFO 2026-09-25 09:01 vs 09:14 SPECI, EDDM 2026-12-02 13:03 vs 13:50 METAR).
  3. `refresh_l2_backtest_summary.py` MUST NOT falsely claim Stage-A is strict OOS on f83.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import replay_live_regime_clob as rlc


def test_panel_builder_has_no_rows_w11_overwrite_or_h59_sidecar() -> None:
    src = (SCRIPTS_DIR / "build_live_regime_l2_v29_panel.py").read_text(encoding="utf-8")
    assert 'cache["rows_w11"]' not in src, "P0-1 regression: rows_w11 EOH overwrite reintroduced!"
    assert "apply_live_3177f070e_contract" not in src, "P1-1 regression: H:59 sidecar reintroduced!"
    assert "orig_fr.get(\"ex_idx\")" not in src, "P0-1b regression: stale orig_fr ex_idx reintroduced!"
    assert "hard_bound_excluded_buckets" in src


def test_refresh_summary_does_not_falsely_claim_f83_stage_a_strict_oos() -> None:
    src = (SCRIPTS_DIR / "refresh_l2_backtest_summary.py").read_text(encoding="utf-8")
    assert "Stage-A 在 OOS45 为 strict OOS" not in src
    assert "leakage_audit" in src
    assert "L2_FUTURE_LEAKAGE_DETECTED" in src


def test_frame_leaks_future_vs_book_blocks_all_three_leak_modes() -> None:
    # 1. MMMX 2026-10-03 09:06 (sub=0): causal rmax=16.0, ex=[0]; frame ate 09:13 18.0C SPECI
    bk_mmmx = {"local_minute": 6, "rmax_asof": 16.0, "causal_ex_idx": [0], "matched_metar_h": 9}
    fr_mmmx_future = {"rmax_c": 18.0, "ex_idx": [0, 1, 2], "eff_local_hour": 9.2167}
    assert rlc.frame_leaks_future_vs_book(fr_mmmx_future, bk_mmmx, H=9) == "future_dead_bucket"

    # 2. Future rmax_c without changing bucket boundary (still future!)
    fr_rmax_leak = {"rmax_c": 16.4, "ex_idx": [0], "eff_local_hour": 9.05}
    assert rlc.frame_leaks_future_vs_book(fr_rmax_leak, bk_mmmx, H=9) == "future_rmax_c"

    # 3. EDDM 2026-12-02 13:03 (sub=0): same rmax/ex_idx, but frame ate 13:50 METAR!
    bk_eddm = {"local_minute": 3, "rmax_asof": -1.0, "causal_ex_idx": [0], "matched_metar_h": 13}
    fr_eddm_future_clock = {"rmax_c": -1.0, "ex_idx": [0], "eff_local_hour": 13.8333}
    assert rlc.frame_leaks_future_vs_book(fr_eddm_future_clock, bk_eddm, H=13) == "future_metar_clock"

    # 4. Clean causal routine :56 ASOS report (KSFO 08:56 -> eff_local_hour=8.9333) at 09:01 (sub=0)
    bk_ksfo = {"local_minute": 1, "rmax_asof": 17.2, "causal_ex_idx": [0], "matched_metar_h": 9}
    fr_ksfo_clean = {"rmax_c": 17.2, "ex_idx": [0], "eff_local_hour": 8.9333}
    assert rlc.frame_leaks_future_vs_book(fr_ksfo_clean, bk_ksfo, H=9) is None

    # 5. Clean frame where book later saw a hotter SPECI (bk hotter than fr is strictly causal!)
    bk_later = {"local_minute": 45, "rmax_asof": 19.0, "causal_ex_idx": [0, 1, 2], "matched_metar_h": 9}
    assert rlc.frame_leaks_future_vs_book(fr_ksfo_clean, bk_later, H=9) is None


def test_resolve_causal_checkpoint_frame_rejects_entry_and_degrades_stop_on_future_frame() -> None:
    st, day = "MMMX", "2026-10-03"
    frames = {
        (st, day, 8): {"rmax_c": 16.0, "ex_idx": [0], "eff_local_hour": 7.7667},
        (st, day, 9): {"rmax_c": 18.0, "ex_idx": [0, 1, 2], "eff_local_hour": 9.2167},
    }
    bk_sub0 = {"local_minute": 6, "rmax_asof": 16.0, "causal_ex_idx": [0], "matched_metar_h": 9}

    # max_lag=0 (entry): MUST return (None, None) rather than leaking 09:13 SPECI into 09:06!
    ev_h0, fr0 = rlc.resolve_causal_checkpoint_frame(
        frames, bk_sub0, key=(st, day, 9, 0), max_evidence_lag_hours=0
    )
    assert ev_h0 is None and fr0 is None

    # max_lag=1 (stop-loss): MUST causally fall back to clean H=8 frame!
    ev_h1, fr1 = rlc.resolve_causal_checkpoint_frame(
        frames, bk_sub0, key=(st, day, 9, 0), max_evidence_lag_hours=1
    )
    assert ev_h1 == 8 and fr1 is frames[(st, day, 8)]

    # When `frames_early` (H:03, sat_locked=1) is supplied, sub=0 MUST use `frames_early`, NEVER `frames` (H:25)!
    frames_early = {
        (st, day, 9): {"rmax_c": 16.0, "ex_idx": [0], "eff_local_hour": 8.7667, "sat_locked": 1},
    }
    ev_e, fr_e = rlc.resolve_causal_checkpoint_frame(
        frames, bk_sub0, key=(st, day, 9, 0), max_evidence_lag_hours=0, frames_early=frames_early
    )
    assert ev_e == 9 and fr_e is frames_early[(st, day, 9)]


def test_zero_leakage_v2_scripts_ban_legacy_leaks_and_prefer_per_frame_p0() -> None:
    import ast

    b_src = (SCRIPTS_DIR / "build_zero_leakage_panel_v2.py").read_text(encoding="utf-8")
    tree = ast.parse(b_src)
    # Inspect all executable string literals (excluding docstrings)
    doc_nodes = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                doc_nodes.add(id(node.body[0].value))
    code_strings = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_nodes
    ]
    joined = "\n".join(code_strings)
    assert "upper_air_historical.db" not in joined
    assert "p0_ngr_fit.json" not in joined
    assert "v28_p27_fixed_sidecar" not in joined
    assert "GFS025_STRICT_D1_06L" in joined

    r_src = (SCRIPTS_DIR / "replay_live_regime_clob.py").read_text(encoding="utf-8")
    o_src = (SCRIPTS_DIR / "optimize_joint_portfolio_l2.py").read_text(encoding="utf-8")
    assert 'fr.get("p0_probs")' in r_src
    assert 'fr.get("p0_probs")' in o_src


def test_l2_panel_builder_prefers_zero_leakage_v2_with_early_frames_and_causal_p0() -> None:
    p_src = (SCRIPTS_DIR / "build_live_regime_l2_v29_panel.py").read_text(encoding="utf-8")
    s_src = (SCRIPTS_DIR / "refresh_l2_backtest_summary.py").read_text(encoding="utf-8")
    assert "zero_leakage_panel_v2.pkl" in p_src
    assert '"frames_early": sf_early' in p_src
    assert '"p0_probs": dict(zip(ord_b, p0_u))' in p_src
    assert '"zero_leakage_panel_v2": True' in p_src
    assert '"zero_leakage_panel_v2": is_zl_v2' in s_src
    assert '"n_frames_early": len(panel.get("frames_early") or {})' in s_src
    assert '"gfs_strict_d1_upper_air"' in s_src
    assert '"sat_delivery_lag_gated"' in s_src


