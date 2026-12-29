from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import zlib

import pytest

import bayes_basket_target.expansion_temp_pipeline as pipe
from bayes_basket_target.expansion_temp_pipeline import (
    ensure_daily_tmin_causal_artifact,
    evaluate_and_execute_expansion_lanes,
    materialize_closed_truth_and_reconcile_pnl,
    open_expansion_ssot,
    serve_live_daily_tmin_envelopes,
    serve_live_macro_giss_envelopes,
    sync_registry_and_latest_books,
    walk_l2_ask_book,
)
from scripts.archive_expansion_temp_l2_frames import SCHEMA_DDL as L2_SCHEMA_DDL


def _build_synthetic_giss_table() -> str:
    lines = ["Year   Jan  Feb  Mar  Apr  May  Jun  Jul  Aug  Sep  Oct  Nov  Dec    J-D"]
    for y in range(1951, 2026):
        val = 5 if y <= 1980 else min(135, 30 + (y - 1980) * 2)
        cols = " ".join(f"{val:4d}" for _ in range(12))
        lines.append(f"{y:4d}  {cols}   {val:4d}")
    lines.append("2026   120  125  128  122  115  119  121  126  124  129  127 ****   ****")
    return "\n".join(lines) + "\n"


def _build_synthetic_era5_csv() -> str:
    from datetime import date, timedelta

    lines = ["date,2t,clim_91-20,ano_91-20,status"]
    cur = date(1951, 1, 1)
    while cur <= date(2026, 12, 27):
        base = 13.0 if 1951 <= cur.year <= 1980 else (14.28 if cur.year == 2026 else 13.6)
        lines.append(f"{cur.isoformat()},{base:.3f},13.200,{base - 13.2:.3f},FINAL")
        cur += timedelta(days=1)
    return "\n".join(lines) + "\n"


def _seed_test_databases(tmp_path: Path) -> tuple[Path, Path, Path]:
    l2_dir = tmp_path / "l2_archive"
    l2_dir.mkdir(parents=True, exist_ok=True)
    l2_db = l2_dir / "expansion_temp_l2_frames_2026_12.sqlite"
    c_l2 = sqlite3.connect(str(l2_db))
    c_l2.executescript(L2_SCHEMA_DDL)

    # 1) LFPG (clean intraday active day 2026-12-29, mode around 2°C)
    lfpg_buckets = [
        {"i": 0, "b": "0°C or below", "tok": "tok_lfpg_0", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.08, 30.0]], "d": [[0.06, 30.0]]},
        {"i": 1, "b": "1°C", "tok": "tok_lfpg_1", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.20, 40.0]], "d": [[0.18, 40.0]]},
        {"i": 2, "b": "2°C", "tok": "tok_lfpg_2", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.32, 50.0]], "d": [[0.30, 50.0]]},
        {"i": 3, "b": "3°C", "tok": "tok_lfpg_3", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.25, 30.0]], "d": [[0.22, 30.0]]},
        {"i": 4, "b": "4°C or higher", "tok": "tok_lfpg_4", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.15, 30.0]], "d": [[0.12, 30.0]]},
    ]
    # 2) EGLC (active day 2026-12-29 where sub-hourly MADIS/ASOS soft-undercuts the mode bucket!)
    eglc_buckets = [
        {"i": 0, "b": "0°C or below", "tok": "tok_eglc_0", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.10, 30.0]], "d": [[0.08, 30.0]]},
        {"i": 1, "b": "1°C", "tok": "tok_eglc_1", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.20, 40.0]], "d": [[0.18, 40.0]]},
        {"i": 2, "b": "2°C", "tok": "tok_eglc_2", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.30, 50.0]], "d": [[0.28, 50.0]]},
        {"i": 3, "b": "3°C or higher", "tok": "tok_eglc_3", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.25, 30.0]], "d": [[0.22, 30.0]]},
    ]
    # 3) GISS December 2026 Anomaly
    giss_buckets = [
        {"i": 0, "b": "<1.35ºC", "tok": "tok_giss_lt135", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.72, 60.0]], "d": [[0.70, 60.0]]},
        {"i": 1, "b": "1.35–1.39ºC", "tok": "tok_giss_135", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.20, 40.0]], "d": [[0.18, 40.0]]},
        {"i": 2, "b": ">1.39ºC", "tok": "tok_giss_gt139", "t": 0.01, "m": 5.0, "ts": 1, "a": [[0.10, 40.0]], "d": [[0.08, 40.0]]},
    ]

    slot = "2026-12-29T13:00Z"
    obs_iso = "2026-12-29T13:00:05Z"
    with c_l2:
        for fam, sc, ek, slug, tz_n, unit_n, bkts in [
            ("DAILY_TMIN", "LFPG", "2026-12-29", "lowest-temperature-in-paris-on-december-29-2026", "UTC", "C", lfpg_buckets),
            ("DAILY_TMIN", "EGLC", "2026-12-29", "lowest-temperature-in-london-on-december-29-2026", "UTC", "C", eglc_buckets),
            ("MACRO_GISS_LOTI", "GISS_LOTI_ANOMALY", "december-2026-temperature-increase-c", "december-2026-temperature-increase-c", "UTC", "0.01C", giss_buckets),
        ]:
            comp = zlib.compress(json.dumps(bkts).encode("utf-8"))
            c_l2.execute(
                "INSERT INTO official_expansion_l2_frames VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (fam, sc, ek, slot, slug, "2026-12-29", 13, 0, tz_n, unit_n, obs_iso, "sha", len(bkts), len(bkts), len(bkts), comp),
            )
    c_l2.close()

    # Create deterministic forecast DB (`regional_point_runs.sqlite`)
    det_db = tmp_path / "regional_point_runs.sqlite"
    c_det = sqlite3.connect(str(det_db))
    c_det.execute(
        """
        CREATE TABLE calibration_regional_point_run (
            ensemble_system_id TEXT,
            station_id TEXT,
            target_local_date TEXT,
            run_init_utc TEXT,
            knowable_at_utc TEXT,
            hourly_c_json TEXT
        )
        """
    )
    # Curve minimum at 06Z = 2.0°C, afternoon warms to 7.0°C, evening cools only to 4.5°C -> strong daytime lock on 2°C!
    curve_2c = {
        f"2026-12-29T{h:02d}:00:00Z": (2.0 + abs(h - 6) * 0.6 if h <= 14 else 6.8 - (h - 14) * 0.22)
        for h in range(24)
    }
    with c_det:
        for st in ("LFPG", "EGLC"):
            for sys_id in ("ECMWF_IFS_HRES_NATIVE_POINT", "DWD_ICON_GLOBAL_13KM_NATIVE_POINT"):
                c_det.execute(
                    "INSERT INTO calibration_regional_point_run VALUES (?,?,?,?,?,?)",
                    (sys_id, st, "2026-12-29", "2026-12-28T12:00:00Z", "2026-12-28T18:00:00Z", json.dumps(curve_2c)),
                )
    c_det.close()

    # Create observations DB (`archive.db`)
    arch_db = tmp_path / "archive.db"
    c_arch = sqlite3.connect(str(arch_db))
    c_arch.execute(
        """
        CREATE TABLE reported_trajectory_observations (
            source_lane TEXT,
            station_id TEXT,
            valid_at TEXT,
            report_type TEXT,
            reported_temperature_c REAL,
            raw_text TEXT,
            canonical_committed_at TEXT
        )
        """
    )
    with c_arch:
        # LFPG routine METARs through 12:30Z: minimum 2.0°C at 06:00Z, plus an uncorroborated RMK 21099 (-9.9°C) sensor spike at 11:00Z
        lfpg_obs = [
            ("awc", "LFPG", "2026-12-29T03:00:00Z", "METAR", 3.0, "METAR LFPG 290300Z 05005KT CAVOK 03/01 Q1022"),
            ("awc", "LFPG", "2026-12-29T06:00:00Z", "METAR", 2.0, "METAR LFPG 290600Z 04004KT CAVOK 02/00 Q1023"),
            ("awc", "LFPG", "2026-12-29T09:00:00Z", "METAR", 4.0, "METAR LFPG 290900Z 06006KT FEW030 04/01 Q1024"),
            ("awc", "LFPG", "2026-12-29T11:00:00Z", "METAR", 5.0, "METAR LFPG 291100Z 06006KT FEW030 05/01 Q1024 RMK T00500010 21099"),
            ("awc", "LFPG", "2026-12-29T12:30:00Z", "METAR", 6.0, "METAR LFPG 291230Z 06007KT SCT035 06/01 Q1024"),
        ]
        # EGLC routine METARs show 2.0°C, BUT a sub-hourly MADIS 5m report at 06:25Z recorded +0.2°C (< 1.5°C lower bound of 2°C bucket!)
        eglc_obs = [
            ("awc", "EGLC", "2026-12-29T06:00:00Z", "METAR", 2.0, "METAR EGLC 290600Z 04004KT CAVOK 02/00 Q1023"),
            ("madis_5m", "EGLC", "2026-12-29T06:25:00Z", "HFMETAR", 0.2, "METAR EGLC 290625Z AUTO 00/M01 RMK T00021008"),
            ("awc", "EGLC", "2026-12-29T12:30:00Z", "METAR", 6.0, "METAR EGLC 291230Z 06007KT SCT035 06/01 Q1024"),
        ]
        for s_lane, st, va, rt, tc, rtxt in lfpg_obs + eglc_obs:
            c_arch.execute(
                "INSERT INTO reported_trajectory_observations VALUES (?,?,?,?,?,?,?)",
                (s_lane, st, va, rt, tc, rtxt, va),
            )
    c_arch.close()
    return l2_dir, det_db, arch_db


def test_fok_cent_quantum_and_multilevel_l2_walk() -> None:
    # Price 0.32 requires multiples of 0.25 shares so `0.32 * shares` is whole cents
    w = walk_l2_ask_book(
        [[0.31, 3.0], [0.32, 20.0]],
        stake_usdc=2.60,
        tick_size=0.01,
        walk_ticks=1,
        max_ask=0.85,
    )
    assert w is not None and w["executable"] is True
    assert w["limit_price"] == 0.32
    assert w["shares"] >= 5.0
    assert (round(w["limit_price"] * 1000) * round(w["shares"] * 100)) % 1000 == 0
    assert w["vwap_price"] < w["limit_price"]

    # High-price bucket (ask = 0.65) with small target stake ($2.00) lifts cleanly to 5.00 shares ($3.25)
    w_hi = walk_l2_ask_book(
        [[0.65, 10.0]],
        stake_usdc=2.0,
        tick_size=0.01,
        walk_ticks=1,
        max_ask=0.85,
    )
    assert w_hi is not None and w_hi["executable"] is True
    assert w_hi["shares"] == 5.0
    assert w_hi["notional_usdc"] == 3.25


def test_e2e_shadow_forward_subhourly_undercut_and_next_day_truth_settlement(tmp_path: Path) -> None:
    l2_dir, det_db, arch_db = _seed_test_databases(tmp_path)
    ssot_conn = open_expansion_ssot(tmp_path / "expansion_temp_ssot.db")
    now_utc = datetime(2026, 12, 29, 13, 2, 0, tzinfo=timezone.utc)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    slot_utc, latest_books = sync_registry_and_latest_books(ssot_conn, l2_archive_dir=l2_dir, now_iso=now_iso)
    assert slot_utc == "2026-12-29T13:00Z"
    assert len(latest_books) == 3

    art = ensure_daily_tmin_causal_artifact(
        ssot_conn,
        stations_tz_unit={"LFPG": ("UTC", "C"), "EGLC": ("UTC", "C")},
        now_utc=now_utc,
        archive_db_path=tmp_path / "empty_train_arch.db",
        det_db_path=det_db,
    )
    assert art["sign_violations"] == 0

    n_tmin = serve_live_daily_tmin_envelopes(
        ssot_conn,
        latest_books=latest_books,
        artifact=art,
        now_utc=now_utc,
        archive_db_path=arch_db,
        det_db_path=det_db,
        ens_db_path=tmp_path / "none_ens.db",
        gfs_live_db_path=tmp_path / "none_gfs.db",
        main_ssot_db_path=tmp_path / "none_ssot.db",
    )
    assert n_tmin == 2

    n_giss = serve_live_macro_giss_envelopes(
        ssot_conn,
        latest_books=latest_books,
        giss_text=_build_synthetic_giss_table(),
        era5_2t_text=_build_synthetic_era5_csv(),
        nwp_traj_01c={},
        now_utc=now_utc,
    )
    assert n_giss == 1

    lanes_cfg = {
        "execution_mode": "shadow_forward_no_live",
        "lanes": {
            "daily_tmin_sbl": {
                "enabled": True,
                "live_submit_authorized": False,
                "strategy_id": "daily_tmin_sbl_v1",
                "stake_usdc": 3.0,
                "min_stake_usdc": 1.5,
                "kelly_bankroll_usdc": 40.0,
                "max_daily_cost_usdc": 24.0,
                "shannon_entropy_brake_c_h": 0.02,
                "kelly_fraction": 0.25,
                "spread_penalty_frac": 0.50,
                "min_net_edge": 0.02,
                "min_ask": 0.05,
                "max_ask": 0.85,
                "max_spread": 0.10,
                "min_ask_depth_usdc": 3.0,
                "walk_ticks": 1,
                "max_book_age_seconds": 600.0,
                "max_observation_age_seconds": 4500.0,
                "enable_subhourly_soft_undercut_guard": True,
                "allow_pre_day_p0_entries": False,
                "min_entry_tau_info": 0.25,
                "one_entry_per_scope": True,
                "recycle_fee_per_win_share_usdc": 0.001,
            },
            "macro_giss_loti": {
                "enabled": True,
                "live_submit_authorized": False,
                "strategy_id": "macro_giss_loti_v1",
                "stake_usdc": 5.0,
                "min_stake_usdc": 2.5,
                "kelly_bankroll_usdc": 100.0,
                "max_monthly_cost_usdc": 25.0,
                "shannon_entropy_brake_c_h": 0.02,
                "kelly_fraction": 0.20,
                "spread_penalty_frac": 0.50,
                "min_net_edge": 0.03,
                "min_ask": 0.04,
                "max_ask": 0.96,
                "max_spread": 0.12,
                "min_ask_depth_usdc": 5.0,
                "walk_ticks": 1,
                "max_book_age_seconds": 900.0,
                "one_entry_per_scope": True,
                "recycle_fee_per_win_share_usdc": 0.001,
            },
        },
    }

    def _forbidden_transport(_path: str, _payload: dict) -> dict:
        raise AssertionError("Gateway transport MUST NOT be called in shadow_forward_no_live mode!")

    exec_res = evaluate_and_execute_expansion_lanes(
        ssot_conn,
        slot_utc=slot_utc,
        latest_books=latest_books,
        lanes_config=lanes_cfg,
        now_utc=now_utc,
        transport=_forbidden_transport,
    )
    assert exec_res["decisions_evaluated"] == 3
    assert exec_res["live_sent"] == 0
    assert exec_res["shadow_filled"] >= 1

    # Verify EGLC was blocked by sub-hourly MADIS soft-undercut guard!
    eglc_dec = ssot_conn.execute(
        "SELECT decided_state, reason_code FROM expansion_trade_decisions WHERE scope_id='EGLC'"
    ).fetchone()
    assert eglc_dec == ("REFUSED", "REFUSED_SUBHOURLY_SOFT_UNDERCUT")

    # Verify LFPG minted a valid SHADOW_FILLED intent with production `build_place_order_payload` JSON
    lfpg_intent = ssot_conn.execute(
        "SELECT bucket, intent_state, fill_price, fill_shares, fill_cost_usdc, gateway_payload_json "
        "FROM expansion_order_intents WHERE scope_id='LFPG'"
    ).fetchone()
    assert lfpg_intent is not None
    assert lfpg_intent[0] == "2°C"
    assert lfpg_intent[1] == "SHADOW_FILLED"
    gw_payload = json.loads(lfpg_intent[5])
    assert gw_payload["strategy_id"] == "daily_tmin_sbl_v1"
    assert gw_payload["order_type"] == "FOK"
    assert gw_payload["post_only"] is False
    assert gw_payload["fok_price_cap"] == gw_payload["price"]
    assert (round(gw_payload["price"] * 1000) * round(gw_payload["size"] * 100)) % 1000 == 0

    # Re-evaluating on a second slot must deduplicate (`ALREADY_ENTERED_ON_SCOPE`)
    exec_res_2 = evaluate_and_execute_expansion_lanes(
        ssot_conn,
        slot_utc="2026-12-29T13:05Z",
        latest_books=latest_books,
        lanes_config=lanes_cfg,
        now_utc=now_utc,
        transport=_forbidden_transport,
    )
    assert exec_res_2["shadow_filled"] == 0
    lfpg_dec_2 = ssot_conn.execute(
        "SELECT reason_code FROM expansion_trade_decisions WHERE scope_id='LFPG' AND slot_utc='2026-12-29T13:05Z'"
    ).fetchone()
    assert lfpg_dec_2[0] == "ALREADY_ENTERED_ON_SCOPE"

    # Next-day settlement finality check:
    # 1) At 2026-12-30T00:15Z with only a post-midnight SPECI (no next-day routine METAR yet), must NOT finalize
    c_arch = sqlite3.connect(str(arch_db))
    with c_arch:
        c_arch.execute(
            "INSERT INTO reported_trajectory_observations VALUES (?,?,?,?,?,?,?)",
            ("awc", "LFPG", "2026-12-30T00:10:00Z", "SPECI", 4.0, "SPECI LFPG 300010Z 05005KT 4000 BR 04/03 Q1023", "2026-12-30T00:10:00Z"),
        )
    s_premature = materialize_closed_truth_and_reconcile_pnl(
        ssot_conn,
        now_utc=datetime(2026, 12, 30, 0, 15, 0, tzinfo=timezone.utc),
        lanes_config=lanes_cfg,
        archive_db_path=arch_db,
    )
    assert s_premature["truths_finalized"] == 0

    # 2) Once next-day first routine METAR arrives at 2026-12-30T00:30Z,LFPG settles to 2°C (ignoring RMK 21099 spike!)
    with c_arch:
        c_arch.execute(
            "INSERT INTO reported_trajectory_observations VALUES (?,?,?,?,?,?,?)",
            ("awc", "LFPG", "2026-12-30T00:30:00Z", "METAR", 4.0, "METAR LFPG 300030Z 05005KT CAVOK 04/02 Q1023", "2026-12-30T00:30:00Z"),
        )
    c_arch.close()

    s_final = materialize_closed_truth_and_reconcile_pnl(
        ssot_conn,
        now_utc=datetime(2026, 12, 30, 0, 35, 0, tzinfo=timezone.utc),
        lanes_config=lanes_cfg,
        archive_db_path=arch_db,
    )
    assert s_final["truths_finalized"] == 1
    assert s_final["intents_settled"] == 1

    tr_row = ssot_conn.execute(
        "SELECT settled_int, winning_bucket, p1_log_score FROM expansion_settlement_truth WHERE scope_id='LFPG'"
    ).fetchone()
    assert tr_row[0] == 2
    assert tr_row[1] == "2°C"
    assert tr_row[2] is not None and tr_row[2] > 0.0

    settled_intent = ssot_conn.execute(
        "SELECT settled_win, settled_winning_bucket, settled_pnl_usdc, fill_shares, fill_cost_usdc "
        "FROM expansion_order_intents WHERE scope_id='LFPG'"
    ).fetchone()
    assert settled_intent[0] == 1
    assert settled_intent[1] == "2°C"
    expected_pnl = round(settled_intent[3] * (1.0 - 0.001) - settled_intent[4], 4)
    assert settled_intent[2] == pytest.approx(expected_pnl, abs=1e-4)
    ssot_conn.close()


def test_authorized_production_live_gateway_submission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    l2_dir, det_db, arch_db = _seed_test_databases(tmp_path)
    ssot_conn = open_expansion_ssot(tmp_path / "expansion_live_test.db")
    now_utc = datetime(2026, 12, 29, 13, 2, 0, tzinfo=timezone.utc)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    slot_utc, latest_books = sync_registry_and_latest_books(ssot_conn, l2_archive_dir=l2_dir, now_iso=now_iso)
    art = ensure_daily_tmin_causal_artifact(
        ssot_conn,
        stations_tz_unit={"LFPG": ("UTC", "C")},
        now_utc=now_utc,
        archive_db_path=tmp_path / "empty_arch.db",
        det_db_path=det_db,
    )
    serve_live_daily_tmin_envelopes(
        ssot_conn,
        latest_books=latest_books,
        artifact=art,
        now_utc=now_utc,
        archive_db_path=arch_db,
        det_db_path=det_db,
        ens_db_path=tmp_path / "none_ens.db",
        gfs_live_db_path=tmp_path / "none_gfs.db",
        main_ssot_db_path=tmp_path / "none_ssot.db",
    )

    monkeypatch.setenv("PM_LIVE_INTENT", "1")
    monkeypatch.setattr(pipe, "PAUSE_FLAG_PATH", tmp_path / "non_existent_pause.flag")

    captured_calls: list[tuple[str, dict]] = []

    def _mock_gateway_transport(path: str, payload: dict) -> dict:
        captured_calls.append((path, dict(payload)))
        sh = float(payload["size"])
        px = float(payload["price"])
        return {
            "ok": True,
            "orderID": "0xexp_live_order_001",
            "status": "matched",
            "size_matched": sh,
            "exchange_response": {
                "orderID": "0xexp_live_order_001",
                "status": "matched",
                "size_matched": f"{sh:.2f}",
                "takingAmount": f"{sh:.2f}",
                "makingAmount": f"{sh * px:.2f}",
            },
        }

    live_cfg = {
        "execution_mode": "production_live",
        "lanes": {
            "daily_tmin_sbl": {
                "enabled": True,
                "live_submit_authorized": True,
                "strategy_id": "daily_tmin_sbl_v1",
                "stake_usdc": 3.0,
                "min_stake_usdc": 1.5,
                "kelly_bankroll_usdc": 40.0,
                "max_daily_cost_usdc": 24.0,
                "shannon_entropy_brake_c_h": 0.02,
                "kelly_fraction": 0.25,
                "spread_penalty_frac": 0.50,
                "min_net_edge": 0.02,
                "min_ask": 0.05,
                "max_ask": 0.85,
                "max_spread": 0.10,
                "min_ask_depth_usdc": 3.0,
                "walk_ticks": 1,
                "max_book_age_seconds": 600.0,
                "max_observation_age_seconds": 4500.0,
                "enable_subhourly_soft_undercut_guard": True,
                "allow_pre_day_p0_entries": False,
                "min_entry_tau_info": 0.25,
                "one_entry_per_scope": True,
            },
            "macro_giss_loti": {"enabled": False},
        },
    }

    res = evaluate_and_execute_expansion_lanes(
        ssot_conn,
        slot_utc=slot_utc,
        latest_books=latest_books,
        lanes_config=live_cfg,
        now_utc=now_utc,
        transport=_mock_gateway_transport,
    )
    assert res["live_sent"] == 1
    assert len(captured_calls) == 1
    gw_path, gw_payload = captured_calls[0]
    assert gw_path == "/place-order"
    assert gw_payload["strategy_id"] == "daily_tmin_sbl_v1"
    assert gw_payload["token_id"] == "tok_lfpg_2"
    assert gw_payload["order_type"] == "FOK"
    assert gw_payload["post_only"] is False

    row = ssot_conn.execute(
        "SELECT execution_mode, intent_state, fill_shares, fill_price FROM expansion_order_intents WHERE scope_id='LFPG'"
    ).fetchone()
    assert row[0] == "production_live"
    assert row[1] == "LIVE_FILLED"
    assert row[2] == pytest.approx(gw_payload["size"], abs=1e-4)
    assert row[3] == pytest.approx(gw_payload["price"], abs=1e-4)
    ssot_conn.close()
