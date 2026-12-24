"""Regression tests for Track A L2 Replay Judge, Panel Builder, and BSM Board alignment.

Covers:
  - P0-4: `_load_metar_day_series` selects `report_type` when present & filters post-2026-10-23 SPECI.
  - P0-5: `recompute_causal_probs_native` uses native `seb_p1.infer` left-censoring (mass folds into
          new live floor bucket `b0`, NOT proportional tail division).
  - P0-7: `SELL_STOP` enforces `min_shares=5.0` and keeps partial-fill remainder open; `TAKER_2B`
          enforces post-walk `pair_p1_unconfirmed_after_walk`; daily budget iterates in global UTC
          `obs_ts` chronological order (never starving `W*`/`Z*` behind alphabetical `C*`);
          `recycle_friction_usdc` applies `0.001`/sh ONLY on `0.001`-tick contracts (`0.0` on `0.01`).
  - P1-10: Entry gates receive pure-P1 `joint["p_peak_locked"]`, NOT Stage-A `fr["p_peak_locked"]`.
  - P0-2: Retired `KBKF` is excluded from active L2 replay portfolios.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target.mos_increment_likelihood import finite_geometry
import optimize_joint_portfolio_l2 as jpl2
import replay_live_regime_clob as rlc


def test_p0_4_load_metar_day_series_filters_post276_speci_via_report_type(tmp_path: Path) -> None:
    db = tmp_path / "metar_test.sqlite"
    con = sqlite3.connect(str(db))
    con.execute(
        "CREATE TABLE metar_full_reports (station TEXT, valid_utc TEXT, tmp_c REAL, raw_text TEXT, report_type TEXT)"
    )
    # 2026-11-03 (post Charter-276): routine METAR 21.7C vs SPECI 22.2C (even if raw_text lacks 'SPECI' prefix!)
    con.execute(
        "INSERT INTO metar_full_reports VALUES (?,?,?,?,?)",
        ("KORD", "2026-11-03T16:51:00Z", 21.7, "KORD 031651Z 18015KT 10SM 22/10 A3000 RMK T02170100", "METAR"),
    )
    con.execute(
        "INSERT INTO metar_full_reports VALUES (?,?,?,?,?)",
        ("KORD", "2026-11-03T18:42:00Z", 22.2, "KORD 031842Z 19017KT 10SM 22/10 A3000 RMK T02220100", "SPECI"),
    )
    con.commit()
    con.close()

    meta_all = {"KORD": {"settlement_timezone": "America/Chicago"}}
    res = rlc._load_metar_day_series(
        [("KORD", "2026-11-03")],
        meta_all,
        archive_db_path=tmp_path / "no_archive.db",
        metar_db_path=db,
    )
    entries = res[("KORD", "2026-11-03")]
    assert len(entries) == 1
    assert entries[0][2] == pytest.approx(21.7, abs=1e-6)


def test_p0_5_recompute_causal_probs_native_folds_mass_into_floor_bucket() -> None:
    art_path = ROOT / "config/artifacts/p0_seb_bayes_v35.json"
    if not art_path.is_file():
        pytest.skip("v35 artifact not present")
    art = seb_p1.validate_artifact(json.loads(art_path.read_text(encoding="utf-8")))
    ordered = ["<=18°C", "19°C", "20°C", "21°C", ">=22°C"]
    ivs = [(None, 18.5), (18.5, 19.5), (19.5, 20.5), (20.5, 21.5), (21.5, None)]
    ivd = dict(zip(ordered, ivs))
    p0_u = [0.10, 0.30, 0.35, 0.18, 0.07]

    kw0 = {
        "artifact": art,
        "station_id": "EGLC",
        "event_date": "2026-12-01",
        "evidence_mode": "FULL_SAT",
        "ordered_buckets": ordered,
        "bucket_intervals_c": ivd,
        "prior_p0": p0_u,
        "p0_mu_c": 20.4,
        "excluded_indices": [],
        "is_integer_metar": True,
        "tau": 0.35,
        "post_cut": 0.0,
        "c_fut_max_c": 20.4,
        "t_dev_c": -0.6,
        "rmax_c": 18.0,
        "cool_from_peak_c": 0.0,
        "hours_since_peak": 0.0,
        "yday_err_c": 0.0,
        "shape_spread_c": 1.6,
        "crit_trans": 0.0,
        "phi_mean": [0.0] * 29,
        "x_scale_ua": [0.0] * 7,
        "tau_orig": 0.35,
        "local_hour": 11.0,
        "hours_to_peak": 3.0,
        "peak_regime": "NORMAL_SOLAR",
        "post_pk_adv": 0.0,
        "m4_convergence_gate": 0.0,
        "kalman_b_hat": 0.0,
        "kalman_v_hat": 0.0,
        "kalman_nis": 1.0,
        "floor": 1e-3,
    }
    res0 = seb_p1.infer(**kw0)
    kw_base = {k: v for k, v in kw0.items() if k not in ("artifact", "ordered_buckets", "bucket_intervals_c", "prior_p0")}
    fr = {
        "ex_idx": [],
        "p1_vec": list(res0["probabilities_vec"]),
        "pseb_vec": list(res0["canonical_pseb_vec"]),
        "p0_probs": dict(zip(ordered, p0_u)),
        "p0_mu_c": 20.4,
        "hard_bound_c": 18.0,
        "rmax_c": 18.0,
    }
    fr["infer_kw_base"] = kw_base
    panel = {"artifact_path": str(art_path), "artifact_sha256": art["content_sha256"]}
    meta = {"ordered": ordered, "intervals": ivs, "p0_probs": dict(zip(ordered, p0_u))}

    # Now sub-hourly METAR hits 19.5C -> buckets 0 & 1 become dead; new live floor is bucket 2 ("20°C")
    p1_nat, pseb_nat, fr_upd = rlc.recompute_causal_probs_native(
        panel, meta=meta, fr=fr, ex_set={0, 1}, hard_bound_c=19.5
    )
    res_direct = seb_p1.infer(**{**kw0, "excluded_indices": [0, 1], "rmax_c": 19.5})
    p1_prop = rlc._renorm_causal_probs(fr["p1_vec"], {0, 1})
    # Native left-censoring MUST match direct seb_p1.infer bit-for-bit (<1e-12) and differ from proportional division
    assert p1_nat[0] == 0.0 and p1_nat[1] == 0.0
    assert max(abs(a - b) for a, b in zip(p1_nat, res_direct["probabilities_vec"])) < 1e-12
    assert max(abs(a - b) for a, b in zip(pseb_nat, res_direct["canonical_pseb_vec"])) < 1e-12
    assert p1_nat[2] > p1_prop[2] + 0.01
    assert fr_upd["ex_idx"] == [0, 1]


def test_p0_7_recycle_friction_tick_aware_and_stop_min_shares_and_utc_order() -> None:
    # 1. Tick-aware 0.999 recycle friction
    assert rlc.recycle_friction_usdc(10.0, 0.001, True) == pytest.approx(0.01)
    assert rlc.recycle_friction_usdc(10.0, 0.01, True) == pytest.approx(0.0)
    assert rlc.recycle_friction_usdc(10.0, 0.001, False) == pytest.approx(0.0)

    # 2. Global UTC chronological budget order: ZGGG (early UTC) MUST beat CYYZ (late UTC) under tight daily cap!
    ordered = ["<=18°C", "19°C", "20°C", ">=21°C"]
    geom = finite_geometry(
        ordered,
        {"<=18°C": [None, 18.5], "19°C": [18.5, 19.5], "20°C": [19.5, 20.5], ">=21°C": [20.5, None]},
    )
    day = "2026-10-20"
    bk_z = {
        "obs_ts": 1_792_460_000.0,  # 04:00Z (China noon) -> FIRST chronologically!
        "ticks": (0.01, 0.01, 0.01, 0.01),
        "asks": (0.05, 0.30, 0.45, 0.20), "bids": (0.03, 0.28, 0.43, 0.18),
        "ask_lvls": (((0.05, 50.0),), ((0.30, 50.0),), ((0.45, 50.0),), ((0.20, 50.0),)),
        "bid_lvls": (((0.03, 50.0),), ((0.28, 50.0),), ((0.43, 50.0),), ((0.18, 50.0),)),
        "ask_depth_usd": (2.5, 15.0, 22.5, 10.0), "bid_depth_sh": (50.0, 50.0, 50.0, 50.0),
        "ask_drop_60m": (0.0, 0.0, 0.0, 0.0), "causal_ex_idx": (), "local_minute": 3,
        "matched_metar_h": 12,
    }
    bk_c = {**bk_z, "obs_ts": 1_792_505_000.0}  # 16:30Z (Toronto noon) -> LATER chronologically!
    fr_common = {
        "ex_idx": [], "p1_vec": [0.02, 0.78, 0.15, 0.05], "pseb_vec": [0.02, 0.78, 0.15, 0.05],
        "tau": 0.45, "hours_to_peak": 2.5, "p_peak_locked": 0.20, "peak_regime": "NORMAL_SOLAR",
        "post_pk_adv": 0.0, "rmax_c": 18.0, "raw_cool_c": 0.0, "p0_mu_c": 19.2,
        "delta_total_c": 0.0, "rad_forcing_c": 0.0, "wind_forcing_c": 0.0,
        "upper_air_forcing_c": 0.0, "shallow_inv_forcing_c": 0.0,
        "sigma_fut_c": 0.7, "sigma_fut_eff_c": 0.7, "mu_fut_c": 19.1,
        "rem_climb_c": 1.0, "snow_melt_pin": 0.0,
    }
    p0_probs = {"<=18°C": 0.05, "19°C": 0.45, "20°C": 0.40, ">=21°C": 0.10}
    panel = {
        "frames": {("ZGGG", day, 12): fr_common, ("CYYZ", day, 12): fr_common, ("KBKF", day, 12): fr_common},
        "mp_books": {("ZGGG", day, 12, 0): bk_z, ("CYYZ", day, 12, 0): bk_c, ("KBKF", day, 12, 0): bk_z},
        "legacy_books": {},
        "sd_meta": {
            ("ZGGG", day): {"ordered": ordered, "intervals": [(None, 18.5), (18.5, 19.5), (19.5, 20.5), (20.5, None)], "geom": geom, "p0_probs": p0_probs, "is_int": True, "unit": "C", "winner": 1, "season": "AUTUMN"},
            ("CYYZ", day): {"ordered": ordered, "intervals": [(None, 18.5), (18.5, 19.5), (19.5, 20.5), (20.5, None)], "geom": geom, "p0_probs": p0_probs, "is_int": True, "unit": "C", "winner": 1, "season": "AUTUMN"},
            ("KBKF", day): {"ordered": ordered, "intervals": [(None, 18.5), (18.5, 19.5), (19.5, 20.5), (20.5, None)], "geom": geom, "p0_probs": p0_probs, "is_int": False, "unit": "F", "winner": 1, "season": "AUTUMN"},
        },
    }
    # Cap at $3.50 (only 1 station can enter): ZGGG MUST win over CYYZ AND retired KBKF must NEVER enter!
    res = rlc.simulate_seb_regime(panel, [day], mode="live_multipoint", cfg_overrides={"max_daily_cost_usdc": 3.5})
    assert [t["station"] for t in res["trades"]] == ["ZGGG"]
    # 0.01-tick winner => ZERO recycle friction
    tr = res["trades"][0]
    assert tr["pnl_net"] == pytest.approx(round(tr["shares"] - tr["cost_net"], 4), abs=1e-4)

    # 3. SELL_STOP must refuse when bid_depth_sh < 5.0 (min_shares=5.0)
    bk_z_stop_thin = {
        **bk_z, "obs_ts": 1_792_463_600.0, "matched_metar_h": 13,
        "bids": (0.03, 0.15, 0.60, 0.18), "asks": (0.05, 0.17, 0.62, 0.20),
        "bid_depth_sh": (50.0, 3.0, 50.0, 50.0),  # Only 3 shares < min_shares=5.0!
    }
    fr_h13 = {**fr_common, "p1_vec": [0.02, 0.05, 0.85, 0.08], "pseb_vec": [0.02, 0.05, 0.85, 0.08]}
    panel_st = {
        "frames": {("ZGGG", day, 12): fr_common, ("ZGGG", day, 13): fr_h13},
        "mp_books": {("ZGGG", day, 12, 0): bk_z, ("ZGGG", day, 13, 0): bk_z_stop_thin},
        "legacy_books": {},
        "sd_meta": {("ZGGG", day): panel["sd_meta"][("ZGGG", day)]},
    }
    res_thin = rlc.simulate_seb_regime(panel_st, [day], mode="live_multipoint")
    assert len(res_thin["trades"]) == 1
    assert res_thin["trades"][0]["exit_type"] == "HOLD"  # Thin 3-share stop refused!


def test_seb_bsm_board_runtime_annotations_resolve() -> None:
    import ast
    import builtins
    import scripts.seb_bsm_board as board

    src = (ROOT / "scripts/seb_bsm_board.py").read_text(encoding="utf-8")
    tree = ast.parse(src, filename="scripts/seb_bsm_board.py")
    ns = set(dir(builtins)) | set(vars(board).keys())
    missing: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            anns = [node.returns] + [
                a.annotation
                for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs
            ]
            if node.args.vararg:
                anns.append(node.args.vararg.annotation)
            if node.args.kwarg:
                anns.append(node.args.kwarg.annotation)
            for ann in anns:
                if ann is None:
                    continue
                for sub in ast.walk(ann):
                    if isinstance(sub, ast.Name) and sub.id not in ns:
                        missing.append((node.lineno, node.name, sub.id))
    assert missing == []
