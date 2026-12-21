"""Regression tests for Red-Team Pack A deterministic engineering bugfixes."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

import pytest

from bayes_basket_target import lane_common as LC
from bayes_basket_target import obs_vs_fc_shift_lane as OBS
from bayes_basket_target import seb_edge_stop_lane as SEB


def _book_row(bucket: str, ask: float | None, bid: float | None, *, ask_levels: list[dict[str, float]] | None = None, tick: float = 0.01) -> dict[str, Any]:
    return {
        "bucket": bucket,
        "ask_available": ask is not None,
        "ask_levels": ask_levels if ask_levels is not None else ([{"price": ask, "shares": 50.0}] if ask is not None else []),
        "bid_levels": [{"price": bid, "shares": 50.0}] if bid is not None else [],
        "price_tick_size": tick,
    }


def test_small_stake_taker_subcent_tick_cap_stays_on_grid() -> None:
    """BUG-8: _walked_candidate on tick=0.001 must stay on 0.001 grid when capped."""
    row = _book_row(
        "20°C",
        0.992,
        0.990,
        ask_levels=[{"price": 0.992, "shares": 2.0}, {"price": 0.995, "shares": 20.0}],
        tick=0.001,
    )
    res = OBS.small_stake_taker_take(
        row,
        6.0,
        tick_size=0.001,
        min_shares=5.0,
        walk_ticks=1,
        min_ask_depth_usdc=2.0,
        max_leg_notional_usdc=10.0,
        max_price_cap=0.9954,
        walk_only_when_needed=True,
    )
    assert res["refusal"] is None
    assert res["limit_price"] == pytest.approx(0.995)


def test_missing_bid_fails_closed_on_seb_1b_and_2b() -> None:
    """BUG-8: missing best_bid must fail closed instead of faking a tight 0.08 / 0.06 spread."""
    ordered = ["19°C", "20°C", "21°C"]
    belief = {
        "seb_regime": "STEADY",
        "mode_bucket": "20°C",
        "mode_idx": 1,
        "min_live_bucket": "19°C",
        "min_live_idx": 0,
        "mode_p_exec": 0.65,
        "p1": {"19°C": 0.25, "20°C": 0.65, "21°C": 0.10},
        "p_seb": {"19°C": 0.25, "20°C": 0.65, "21°C": 0.10},
        "p_exec": {"19°C": 0.25, "20°C": 0.65, "21°C": 0.10},
        "tau": 0.55,
        "p_peak_locked": 0.50,
    }
    books_no_bid = [
        _book_row("19°C", 0.15, None),
        _book_row("20°C", 0.35, None),
        _book_row("21°C", 0.08, None),
    ]
    cfg = {**SEB.SEB_EDGE_STOP_DEFAULT_SETTINGS, "enable_maker_wide": False}
    res = SEB.select_seb_bsm_p1_action(
        ordered_buckets=ordered,
        belief=belief,
        book_buckets=books_no_bid,
        hard_excluded_buckets=(),
        blocked_buckets=(),
        local_hour=13,
        settlement_unit="C",
        hours_to_peak=2.0,
        cfg=cfg,
    )
    assert res["selected"] is None

    books_with_bid = [
        _book_row("19°C", 0.15, 0.12),
        _book_row("20°C", 0.35, 0.32),
        _book_row("21°C", 0.08, 0.05),
    ]
    res_ok = SEB.select_seb_bsm_p1_action(
        ordered_buckets=ordered,
        belief=belief,
        book_buckets=books_with_bid,
        hard_excluded_buckets=(),
        blocked_buckets=(),
        local_hour=13,
        settlement_unit="C",
        hours_to_peak=2.0,
        cfg=cfg,
    )
    assert res_ok["selected"] is not None
    assert res_ok["selected"]["execution_mode"] == SEB.MODE_TAKER_1B


def test_frontal_peak_lock_exempt_vetoes_nocturnal_warm_adv_before_overnight() -> None:
    """BUG-6: NOCTURNAL_WARM_ADV must veto even when overnight_locked conditions hold."""
    assert SEB._is_frontal_peak_lock_exempt(
        p_peak_locked=0.80,
        peak_regime="NOCTURNAL_WARM_ADV",
        post_pk_adv=0.10,
        rmax_c=22.0,
        cooling_from_peak_c=1.2,
        p0_mu_c=20.0,
    ) is False
    assert SEB._is_frontal_peak_lock_exempt(
        p_peak_locked=0.50,
        peak_regime="NORMAL",
        post_pk_adv=0.0,
        rmax_c=22.0,
        cooling_from_peak_c=1.2,
        p0_mu_c=20.0,
    ) is True


def test_live_ws_ring_tracks_ask_mid_short_and_loads_legacy_2tuple(tmp_path: Path) -> None:
    """BUG-2: live WS ring records ask+mid, computes mid_drop_60m & short drops, and reads legacy 2-tuple JSON."""
    ring_file = tmp_path / "live_ws_ask_ring_v1.json"
    t0 = 1_766_000_000.0
    ring_file.write_text(
        json.dumps({
            "schema": "live_ws_ask_ring_v1",
            "updated_ts": t0,
            "series": {
                "ZUUU|2026-12-21|10°C": [[t0 - 1200.0, 0.55], [t0 - 600.0, 0.52]],
            },
        }),
        encoding="utf-8",
    )
    LC._LIVE_WS_ASK_RING.clear()
    LC._LIVE_WS_RING_LOADED_PATH = None
    LC._LIVE_WS_RING_LAST_FLUSH_MONO = 0.0

    iso0 = datetime.fromtimestamp(t0, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    iso1 = datetime.fromtimestamp(t0 + 120.0, tz=timezone.utc).isoformat().replace("+00:00", "Z")

    shard_dir = tmp_path / "market_ws_quote_shards"
    shard_dir.mkdir()
    out0 = LC.record_and_compute_live_ws_ask_drops(
        station_id="ZUUU",
        event_date="2026-12-21",
        buckets=[_book_row("10°C", 0.54, 0.24)],
        observed_at=iso0,
        shard_dir=shard_dir,
    )
    assert out0[0]["ask_drop_60m"] == pytest.approx(-0.01)
    assert out0[0]["mid_drop_60m"] == pytest.approx(0.39 - 0.55)

    out1 = LC.record_and_compute_live_ws_ask_drops(
        station_id="ZUUU",
        event_date="2026-12-21",
        buckets=[_book_row("10°C", 0.40, 0.20)],
        observed_at=iso1,
        shard_dir=shard_dir,
    )
    assert out1[0]["ask_drop_short"] == pytest.approx(0.40 - 0.54)
    assert out1[0]["mid_drop_short"] == pytest.approx(0.30 - 0.39)
    LC._LIVE_WS_ASK_RING.clear()
    LC._LIVE_WS_RING_LOADED_PATH = None


def test_obs_a_fail_closed_on_unrecognized_seb_prob_kind_and_preserves_features(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BUG-1 & BUG-8: unknown seb_prob_kind must fail closed (never bypass max_spread_a),
    and features_json must keep cal_seb_a metadata when kelly_sizing_enabled triggers."""
    from tests.test_obs_vs_fc_shift_lane import _seed_store
    from bayes_basket_target import lane_orders, strategy_lanes

    OBS._STATION_UNIT_MEMO.clear()
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(OBS, "assert_mos_current_root", lambda *a, **kw: None)

    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "use_calibrated_seb_shift_a": True,
        "max_spread_a": 0.10,
        "stake_usdc": 2.0,
    }
    asks = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.38, "21°C": 0.42, "22°C": 0.25, "23°C": 0.10, ">=24°C": 0.04}
    bids = {"<=18°C": 0.005, "19°C": 0.02, "20°C": 0.15, "21°C": 0.38, "22°C": 0.22, "23°C": 0.08, ">=24°C": 0.02}
    conn = _seed_store(
        tmp_path / "fail_closed_kind",
        p0_mu_c=21.0,
        delta_v10_c=-1.2,
        sky_forcing_c=-0.10,
        wind_forcing_c=-0.10,
        evidence_hour=10,
        decision_at_utc="2026-12-01T02:05:00Z",
        fresh_until_utc="2026-12-01T04:05:00Z",
        book_observed_at="2026-12-01T02:06:00Z",
        asks=asks,
        bids=bids,
        seb_student_t={"mu_fut_c": 19.8, "sigma_fut_c": 0.70, "nu": 5.0, "tau": 0.35, "excluded_indices": []},
    )
    OBS.ensure_lane_schema(conn)
    real_reader = OBS._latest_v10_physical_inputs

    def _unknown_kind_reader(c: Any, st: str, day: str, at: str) -> tuple[dict[str, Any] | None, str | None]:
        inp, err = real_reader(c, st, day, at)
        if inp is not None:
            inp = dict(inp)
            inp["seb_prob_kind"] = "future_unrecognized_seb_kind_v99"
        return inp, err

    res = OBS.plan_obs_vs_fc_shift(
        conn,
        None,
        now_utc="2026-12-01T02:06:30Z",
        cfg=cfg,
        gate=lambda st, c: {"admitted": True},
        manifest_root=lambda: None,
        read_inputs=_unknown_kind_reader,
    )
    assert res["plans"] == []
    assert any(k.startswith("calibrated_seb_unavailable:") for k in res["skipped"])

    # Also verify features_json retains cal_seb_a metadata when kelly_sizing_enabled=True
    bids_tight = {"<=18°C": 0.005, "19°C": 0.02, "20°C": 0.34, "21°C": 0.38, "22°C": 0.22, "23°C": 0.08, ">=24°C": 0.02}
    asks_tight = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.36, "21°C": 0.42, "22°C": 0.25, "23°C": 0.10, ">=24°C": 0.04}
    conn2 = _seed_store(
        tmp_path / "feat_preserve",
        p0_mu_c=21.0,
        delta_v10_c=-1.2,
        sky_forcing_c=-0.10,
        wind_forcing_c=-0.10,
        evidence_hour=10,
        decision_at_utc="2026-12-01T02:05:00Z",
        fresh_until_utc="2026-12-01T04:05:00Z",
        book_observed_at="2026-12-01T02:06:00Z",
        asks=asks_tight,
        bids=bids_tight,
        seb_student_t={"mu_fut_c": 19.8, "sigma_fut_c": 0.55, "nu": 5.0, "tau": 0.35, "excluded_indices": []},
    )
    OBS.ensure_lane_schema(conn2)
    res2 = OBS.plan_obs_vs_fc_shift(
        conn2,
        None,
        now_utc="2026-12-01T02:06:30Z",
        cfg={**cfg, "kelly_sizing_enabled": True, "min_kelly_f_a": 0.05},
        gate=lambda st, c: {"admitted": True},
        manifest_root=lambda: None,
    )
    assert res2["evaluations"]
    fj = json.loads(res2["evaluations"][0]["features_json"])
    assert fj.get("cal_seb_a") is True
    assert fj.get("seb_prob_kind") == "seb_subint_student_t"
    assert fj.get("kelly_sizing_enabled") is True


def test_dead_bucket_stop_loss_bypasses_same_ev_hour_and_sat_degraded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BUG-5: a physically dead bucket must liquidate immediately even within the same
    evidence_hour (:30/SPECI kill) or while satellite_degraded_today is True."""
    import sqlite3
    from bayes_basket_target import lane_orders

    conn = sqlite3.connect(tmp_path / "stop_dead.db")
    SEB.ensure_lane_schema(conn)
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(
        SEB,
        "_open_own_positions",
        lambda *a, **kw: [{
            "station_id": "ZUUU",
            "event_date": "2026-12-01",
            "settlement_timezone": "Asia/Shanghai",
            "bucket": "20°C",
            "token_id": "tok_20c",
            "entry_price": 0.45,
            "entry_evidence_hour": 14,
            "remaining_shares": 10.0,
            "buy_intent_ids": ["seb_buy_1"],
            "open_sell": False,
        }],
    )
    monkeypatch.setattr(
        SEB,
        "_book",
        lambda *a, **kw: (
            {
                "snapshot_id": "snap_1",
                "book_source": "official_ws",
                "observed_at": "2026-12-01T06:35:00Z",
                "age_seconds": 5.0,
                "buckets": [_book_row("20°C", 0.10, 0.06)],
            },
            None,
        ),
    )
    monkeypatch.setattr(
        SEB,
        "_registry_rows",
        lambda *a, **kw: {"20°C": {"yes_token": "tok_20c", "accepting_orders": 1, "tick_size": 0.01, "min_size": 5.0}},
    )
    sent_orders: list[dict[str, Any]] = []
    monkeypatch.setattr(
        SEB,
        "send_exit_sell",
        lambda *a, **kw: (
            sent_orders.append(kw),
            {"exchange_post_started": True, "matched_size": 10.0, "matched_notional_usdc": 0.50, "state": "filled"},
        )[1],
    )
    fake_inputs = {
        "evidence_hour": 14,  # SAME evidence_hour as entry!
        "model_age_seconds": 30.0,
        "satellite_degraded_today": True,  # Satellite degraded!
        "hard_excluded_buckets": ["20°C"],  # Bucket is PHYSICALLY DEAD!
        "p_seb": {"20°C": 0.0},
        "p1": {"20°C": 0.0},
        "p_exec": {"20°C": 0.0},
        "seb_regime": "STEADY",
        "posterior_version": "p0_seb_bayes_v32",
        "evidence_mode": "METAR_ONLY",
        "satellite_source_mode": "DEGRADED",
        "p0_root_checkpoint_id": "p0_1",
        "model_envelope_id": "env_1",
        "model_decision_at_utc": "2026-12-01T06:34:00Z",
    }
    res = SEB._run_stop_loss_pass(
        conn,
        None,
        now_utc="2026-12-01T06:35:00Z",
        cfg={**SEB.SEB_EDGE_STOP_DEFAULT_SETTINGS, "require_consistent_sat_mode": True, "stop_require_newer_evidence_hour": True},
        manifest_root=lambda: None,
        transport=lambda *a, **kw: {},
        live_submit_authorized=True,
        read_inputs=lambda *a, **kw: (fake_inputs, None),
        position_reader=lambda tok: {"ok": True, "shares": 10.0},
    )
    assert res["triggered"] == 1
    assert res["filled"] == 1
    assert len(sent_orders) == 1
    assert sent_orders[0]["price"] == pytest.approx(0.05)
