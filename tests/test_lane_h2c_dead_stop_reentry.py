"""Unit & integration tests for H2c clean unlocks:

1. ``seb_edge_stop`` Round-2 unlock after ``SELL_STOP`` exit (strictly next evidence_hour,
   blocks exited bucket, enforces max_entries_per_station_day=2, never re-enters on live hold).
2. ``seb_edge_stop`` Round-2 unlock when prior 1B hold becomes physically dead
   (in ``hard_excluded_buckets``) even if bid < stop_min_bid prevents selling.
3. Cross-lane ``same_bucket_resonance`` dead-bucket filter in both ``seb_edge_stop``
   and ``obs_vs_fc_shift``: live holds still block conflicting buckets, whereas
   hard-excluded (physically dead) holds no longer block live buckets on the peer lane.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bayes_basket_target import exit_orders, lane_orders  # noqa: E402
from bayes_basket_target import obs_vs_fc_shift_lane as O  # noqa: E402
from bayes_basket_target import seb_edge_stop_lane as L  # noqa: E402
from bayes_basket_target import strategy_lanes  # noqa: E402
from tests.test_seb_edge_stop_lane import (  # noqa: E402
    _fill_transport,
    _insert_p1_envelope,
    _insert_ws_snapshot,
    _seed_store,
)


def test_seb_sell_stop_unlocks_round2_next_hour_and_blocks_exited_bucket(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    conn, p0_sha = _seed_store(tmp_path, mu_fut_c=20.0, sigma_fut_c=0.45, evidence_hour=11)
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "enable_overpriced_tp": False,
        "enable_stop_loss": True,
        "max_entries_per_station_day": 2,
    }
    sent: list = []

    # 11h: Round 1 buys "20°C" @ 0.36
    rec1 = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T03:06:10Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": 8.0},
    )
    assert rec1["filled"] == 1 and len(sent) == 1
    sh_r1 = float(sent[0][1]["size"])
    assert sent[0][1]["side"] == "BUY" and sent[0][1]["token_id"] == "tok_ZUUU_2"  # 20°C

    # Still 11h with live hold -> strictly blocked as already_filled_station_day
    rec_hold = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T03:15:00Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": sh_r1},
    )
    assert rec_hold["filled"] == 0 and len(sent) == 1
    assert rec_hold["skipped"].get("already_filled_station_day", 0) == 1

    # 12h: Weather cools sharply to 19°C -> "20°C" loses (bid 0.25 < 0.36) and dual models invalidate (P1/Pseb << 0.265).
    # SELL_STOP exits "20°C" at 12h; Round 2 MUST wait for next evidence_hour (13h) — no same-hour stop-and-reverse churn!
    _insert_p1_envelope(
        conn,
        checkpoint_id="p1_h12_cool",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T04:05:00Z",
        fresh_until_utc="2026-12-01T06:05:00Z",
        evidence_hour=12,
        mu_fut_c=19.0,
        sigma_fut_c=0.45,
        p0_root_sha=p0_sha,
    )
    asks_12 = {"<=18°C": 0.03, "19°C": 0.35, "20°C": 0.28, "21°C": 0.08, "22°C": 0.04, "23°C": 0.02, ">=24°C": 0.01}
    bids_12 = {"<=18°C": 0.01, "19°C": 0.32, "20°C": 0.25, "21°C": 0.05, "22°C": 0.02, "23°C": 0.01, ">=24°C": 0.01}
    _insert_ws_snapshot(
        conn,
        seq=2,
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        observed_at="2026-12-01T04:06:00Z",
        asks=asks_12,
        bids=bids_12,
    )
    rec2_stop = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T04:06:10Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": sh_r1},
    )
    assert rec2_stop["stop_loss"]["filled"] == 1
    assert rec2_stop["filled"] == 0
    assert rec2_stop["skipped"].get("reentry_wait_next_evidence_hour", 0) == 1
    assert len(sent) == 2
    assert sent[1][1]["side"] == "SELL" and sent[1][1]["token_id"] == "tok_ZUUU_2"

    # 13h: Next evidence hour (ev_hour=13 > last_exit_ev_hour=12) -> Round 2 unlocks and buys "19°C" @ 0.36!
    _insert_p1_envelope(
        conn,
        checkpoint_id="p1_h13_cool_r2",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T05:05:00Z",
        fresh_until_utc="2026-12-01T07:05:00Z",
        evidence_hour=13,
        mu_fut_c=19.0,
        sigma_fut_c=0.45,
        p0_root_sha=p0_sha,
    )
    _insert_ws_snapshot(
        conn,
        seq=3,
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        observed_at="2026-12-01T05:06:00Z",
        asks=asks_12,
        bids=bids_12,
    )
    rec2_buy = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T05:06:10Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": 0.0},
    )
    assert rec2_buy["filled"] == 1
    assert len(sent) == 3
    assert sent[2][1]["side"] == "BUY" and sent[2][1]["token_id"] == "tok_ZUUU_1"  # 19°C

    # Verify audit trail records round2_reentry_reason == "stop"
    feat_raw = conn.execute(
        "SELECT features_json FROM seb_edge_stop_lane_evaluation"
        " WHERE action='BUY' AND bucket='19°C' AND filled_shares > 0"
    ).fetchone()[0]
    assert json.loads(feat_raw)["round2_reentry_reason"] == "stop"

    # 14h: Even if Round 2 also stops out, station-day is strictly capped at max_entries_per_station_day=2!
    sh_r2 = float(sent[2][1]["size"])
    _insert_p1_envelope(
        conn,
        checkpoint_id="p1_h14_warm",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T06:05:00Z",
        fresh_until_utc="2026-12-01T08:05:00Z",
        evidence_hour=14,
        mu_fut_c=21.0,
        sigma_fut_c=0.45,
        p0_root_sha=p0_sha,
    )
    asks_14 = {"<=18°C": 0.01, "19°C": 0.26, "20°C": 0.25, "21°C": 0.35, "22°C": 0.12, "23°C": 0.04, ">=24°C": 0.02}
    bids_14 = {"<=18°C": 0.01, "19°C": 0.23, "20°C": 0.21, "21°C": 0.32, "22°C": 0.09, "23°C": 0.02, ">=24°C": 0.01}
    _insert_ws_snapshot(
        conn,
        seq=4,
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        observed_at="2026-12-01T06:06:00Z",
        asks=asks_14,
        bids=bids_14,
    )
    rec3 = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T06:06:10Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": sh_r2},
    )
    assert rec3["stop_loss"]["filled"] == 1
    assert rec3["filled"] == 0
    assert rec3["skipped"].get("already_filled_station_day", 0) == 1


def test_seb_dead_bucket_hold_unsellable_unlocks_round2_next_hour(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    conn, p0_sha = _seed_store(tmp_path, mu_fut_c=20.0, sigma_fut_c=0.45, evidence_hour=11)
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "enable_overpriced_tp": False,
        "enable_stop_loss": True,
        "max_entries_per_station_day": 2,
    }
    sent: list = []

    # 11h: Round 1 buys "20°C" @ 0.36
    rec1 = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T03:06:10Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": 8.0},
    )
    assert rec1["filled"] == 1 and len(sent) == 1
    sh_r1 = float(sent[0][1]["size"])

    # Same hour 11h: even if "20°C" becomes hard-excluded immediately, MUST wait for next evidence_hour!
    _insert_p1_envelope(
        conn,
        checkpoint_id="p1_h11_dead_same_h",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T03:35:00Z",
        fresh_until_utc="2026-12-01T05:35:00Z",
        evidence_hour=11,
        mu_fut_c=21.2,
        sigma_fut_c=0.45,
        excluded_indices=[0, 1, 2],
        hard_excluded="<=18°C,19°C,20°C",
        p0_root_sha=p0_sha,
    )
    asks_dead = {"<=18°C": 0.002, "19°C": 0.002, "20°C": 0.002, "21°C": 0.42, "22°C": 0.18, "23°C": 0.05, ">=24°C": 0.02}
    bids_dead = {"<=18°C": 0.001, "19°C": 0.001, "20°C": 0.001, "21°C": 0.39, "22°C": 0.15, "23°C": 0.03, ">=24°C": 0.01}
    _insert_ws_snapshot(
        conn,
        seq=2,
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        observed_at="2026-12-01T03:36:00Z",
        asks=asks_dead,
        bids=bids_dead,
    )
    rec_same_h = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T03:36:10Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": sh_r1},
    )
    assert rec_same_h["filled"] == 0 and len(sent) == 1
    assert rec_same_h["skipped"].get("reentry_wait_next_evidence_hour", 0) == 1

    # 12h: "20°C" is physically dead (hard_excluded) and unsellable (bid=0.001 < stop_min_bid=0.02).
    # Round 2 unlocks on dead_bucket and buys live mode "21°C"!
    _insert_p1_envelope(
        conn,
        checkpoint_id="p1_h12_dead",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T04:05:00Z",
        fresh_until_utc="2026-12-01T06:05:00Z",
        evidence_hour=12,
        mu_fut_c=21.2,
        sigma_fut_c=0.45,
        excluded_indices=[0, 1, 2],
        hard_excluded="<=18°C,19°C,20°C",
        p0_root_sha=p0_sha,
    )
    _insert_ws_snapshot(
        conn,
        seq=3,
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        observed_at="2026-12-01T04:06:00Z",
        asks=asks_dead,
        bids=bids_dead,
    )
    rec2 = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T04:06:10Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": sh_r1},
    )
    assert rec2["stop_loss"]["filled"] == 0  # bid 0.001 < 0.02 -> could not sell dead shares
    assert rec2["filled"] == 1 and len(sent) == 2
    assert sent[1][1]["side"] == "BUY" and sent[1][1]["token_id"] == "tok_ZUUU_3"  # 21°C

    feat_raw = conn.execute(
        "SELECT features_json FROM seb_edge_stop_lane_evaluation"
        " WHERE action='BUY' AND bucket='21°C' AND filled_shares > 0"
    ).fetchone()[0]
    assert json.loads(feat_raw)["round2_reentry_reason"] == "dead_bucket"


def test_cross_lane_same_bucket_resonance_ignores_physically_dead_holds_both_directions(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    monkeypatch.setattr(O, "assert_mos_current_root", lambda *a, **kw: None)

    # --- Direction A: OBS_A holds "19°C". While alive it blocks SEB buying "21°C"; once dead, SEB buys "21°C". ---
    conn, p0_sha = _seed_store(tmp_path, mu_fut_c=21.2, sigma_fut_c=0.45, evidence_hour=12)
    O.ensure_lane_schema(conn)
    conn.execute(
        """
        INSERT INTO obs_vs_fc_shift_lane_evaluation (
            evaluation_id, lane, sub_lane, station_id, event_date, bucket, side,
            evaluated_at_utc, local_hour, evidence_hour, rule_version, shadow_control,
            sent, filled_shares
        ) VALUES (
            'obs_dead_1', 'obs_vs_fc_shift', 'A_morning_1b', 'ZUUU', '2026-12-01',
            '19°C', 'YES', '2026-12-01T02:05:00Z', 10, 10, 'v14', 0, 1, 6.0
        )
        """
    )
    conn.commit()
    asks_live = {"<=18°C": 0.01, "19°C": 0.08, "20°C": 0.18, "21°C": 0.40, "22°C": 0.18, "23°C": 0.05, ">=24°C": 0.02}
    bids_live = {b: max(0.01, round(v - 0.03, 2)) for b, v in asks_live.items()}
    _insert_ws_snapshot(
        conn, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T04:06:00Z", asks=asks_live, bids=bids_live,
    )
    cfg_seb = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "dedup_mode": "same_bucket_resonance",
    }
    sent_seb: list = []

    # 1) "19°C" is STILL ALIVE -> same_bucket_resonance blocks SEB buying "21°C"
    rec_blocked = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent_seb),
        now_utc="2026-12-01T04:06:10Z",
        live_submit_authorized=True,
        settings=cfg_seb,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_blocked["filled"] == 0 and sent_seb == []

    # 2) Now "19°C" enters hard_excluded_buckets (physically dead) -> SEB buys "21°C"!
    _insert_p1_envelope(
        conn,
        checkpoint_id="p1_h12_19_dead",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T04:10:00Z",
        fresh_until_utc="2026-12-01T06:10:00Z",
        evidence_hour=12,
        mu_fut_c=21.2,
        sigma_fut_c=0.45,
        excluded_indices=[0, 1],
        hard_excluded="<=18°C,19°C",
        p0_root_sha=p0_sha,
    )
    _insert_ws_snapshot(
        conn, seq=3, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T04:10:00Z", asks=asks_live, bids=bids_live,
    )
    rec_unblocked = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent_seb),
        now_utc="2026-12-01T04:10:10Z",
        live_submit_authorized=True,
        settings=cfg_seb,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_unblocked["filled"] == 1 and len(sent_seb) == 1
    assert sent_seb[0][1]["token_id"] == "tok_ZUUU_3"  # 21°C

    # --- Direction B: SEB holds "19°C" (unsold). While alive it blocks OBS_A on "22°C"; once dead, OBS_A proceeds. ---
    conn2, p0_sha2 = _seed_store(tmp_path / "dir_b", mu_fut_c=22.1, sigma_fut_c=0.45, evidence_hour=11)
    L.ensure_lane_schema(conn2)
    O.ensure_lane_schema(conn2)
    conn2.execute(
        """
        INSERT INTO seb_edge_stop_lane_evaluation (
            evaluation_id, lane, action, station_id, event_date, bucket, side,
            evaluated_at_utc, local_hour, evidence_hour, rule_version, sent, filled_shares
        ) VALUES (
            'seb_dead_1', 'seb_edge_stop', 'BUY', 'ZUUU', '2026-12-01',
            '19°C', 'YES', '2026-12-01T02:05:00Z', 10, 10, 'v3', 1, 6.0
        )
        """
    )
    conn2.commit()
    asks_a = {"<=18°C": 0.01, "19°C": 0.05, "20°C": 0.12, "21°C": 0.30, "22°C": 0.32, "23°C": 0.14, ">=24°C": 0.04}
    bids_a = {b: max(0.01, round(v - 0.03, 2)) for b, v in asks_a.items()}
    _insert_ws_snapshot(
        conn2, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T03:06:00Z", asks=asks_a, bids=bids_a,
    )
    cfg_obs = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "dedup_mode": "same_bucket_resonance",
        "enable_morning_solar_tau_gate_a": False,
        "max_tau_a": 0.80,
        "require_sky_agreement_a": False,
        "require_wind_agreement_a": False,
        "require_consistent_sat_mode_a": False,
        "once_per_evidence_hour_a": False,
    }

    # 1) "19°C" is STILL ALIVE -> OBS_A on "22°C" refused with cross_lane_seb_conflict_bucket
    plan_blk = O.plan_obs_vs_fc_shift(
        conn2,
        None,
        now_utc="2026-12-01T03:06:10Z",
        cfg=cfg_obs,
        gate=lambda st, c: {"admitted": True},
        manifest_root=lambda: None,
    )
    assert plan_blk["plans"] == []
    assert any(ev.get("refusal") == "cross_lane_seb_conflict_bucket" for ev in plan_blk["evaluations"])

    # 2) "19°C" enters hard_excluded_buckets (physically dead) -> OBS_A plans "22°C" without conflict!
    _insert_p1_envelope(
        conn2,
        checkpoint_id="p1_h11_19_dead_obs",
        station="ZUUU",
        day="2026-12-01",
        tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T03:10:00Z",
        fresh_until_utc="2026-12-01T05:10:00Z",
        evidence_hour=11,
        mu_fut_c=22.1,
        sigma_fut_c=0.45,
        tau=0.35,
        excluded_indices=[0, 1],
        hard_excluded="<=18°C,19°C",
        p0_root_sha=p0_sha2,
    )
    _insert_ws_snapshot(
        conn2, seq=3, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T03:10:00Z", asks=asks_a, bids=bids_a,
    )
    plan_ok = O.plan_obs_vs_fc_shift(
        conn2,
        None,
        now_utc="2026-12-01T03:10:10Z",
        cfg=cfg_obs,
        gate=lambda st, c: {"admitted": True},
        manifest_root=lambda: None,
    )
    assert len(plan_ok["plans"]) == 1
    assert plan_ok["plans"][0]["bucket"] == "22°C"
