from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3

import numpy as np
import pytest

from bayes_basket_target import (
    deterministic_forecast_family as FAM,
    expansion_temp_pipeline as ETP,
    fast4_nwp_live_lookup as F4,
    incremental_closed_days as ICD,
    metar_precision as MP,
    native_deterministic_point_archive as NDPA,
    p0_analog_shift as PAS,
    regional_point_lane as RPL,
    station_day_board as SDB,
)


def test_s2_01_dt_1h_nested_reports_and_asos_51_no_self_difference(tmp_path: Path) -> None:
    # 1) Nested live report structure (`values.temp_c` / `full_metar_16cat.temp_c`) + :51 ASOS evaluated at :25
    reps = [
        {"valid_at_utc": "2026-12-29T10:51:00Z", "values": {"temp_c": 18.3}},
        {"valid_at_utc": "2026-12-29T11:51:00Z", "full_metar_16cat": {"valid": True, "temp_c": 20.0}},
    ]
    dt1 = F4.compute_dt_1h_c_from_reports(reps, "2026-12-29T12:25:00Z", t_now_c=20.0)
    assert dt1 == pytest.approx(1.7, abs=1e-4)

    # Single report at 11:51 evaluated at 12:25 with t_now_c == T(11:51) must return None, never fake 0.0
    dt_single = F4.compute_dt_1h_c_from_reports(reps[1:], "2026-12-29T12:25:00Z", t_now_c=20.0)
    assert dt_single is None

    # 2) `query_dt_1h_c_from_archive_ro_safe` excludes `+30s` future leak, `correction_suspected=1`, and truncated dupes
    db = tmp_path / "arch.db"
    con = sqlite3.connect(db)
    con.execute(
        """
        CREATE TABLE reported_trajectory_observations (
            station_id TEXT, source_lane TEXT, report_type TEXT,
            valid_at TEXT, reported_temperature_c REAL, raw_text TEXT,
            correction_suspected INTEGER DEFAULT 0
        )
        """
    )
    con.executemany(
        "INSERT INTO reported_trajectory_observations VALUES (?,?,?,?,?,?,?)",
        [
            ("KORD", "awc", "METAR", "2026-12-29T10:51:00Z", 5.0, "METAR KORD 291051Z 05/01 RMK T00500011", 0),
            ("KORD", "awc", "METAR", "2026-12-29T11:51:00Z", 6.0, "METAR KORD 291151Z 06/01", 0),
            ("KORD", "awc", "METAR", "2026-12-29T11:51:00Z", 5.6, "METAR KORD 291151Z 06/01 RMK T00560011", 0),
            ("KORD", "awc", "SPECI", "2026-12-29T12:00:30Z", 9.9, "SPECI KORD 291200Z 10/01", 0),
            ("KORD", "awc", "SPECI", "2026-12-29T11:55:00Z", 15.0, "SPECI KORD 291155Z 15/01", 1),
        ],
    )
    con.commit()
    con.close()
    got_sql = F4.query_dt_1h_c_from_archive_ro_safe("KORD", "2026-12-29T12:00:00Z", t_now_c=5.6, archive_db_path=db)
    assert got_sql == pytest.approx(0.6, abs=1e-4)


def test_s2_02_and_s2_06_metar_missing_dew_rmk_and_incremental_dedup(tmp_path: Path) -> None:
    # Missing-dewpoint ASOS sub-degree remark `T0254////` & negative `T1017////`
    assert MP.remark_temperature_c("METAR KDAL 291853Z 18010KT 10SM CLR 25/M01 A3002 RMK AO2 T0254////") == pytest.approx(25.4)
    assert MP.official_temperature_c(
        "METAR KDEN 291253Z 27008KT 10SM FEW120 M02/M15 A3010 RMK AO2 T1017////",
        whole_degree_c=-2.0,
    ) == pytest.approx((-1.7, 0.1))

    # Incremental closed days dedupes same-(valid_at, eff_type) keeping sub-degree RMK over truncated whole-degree
    db = tmp_path / "arch_klga.db"
    con = sqlite3.connect(db)
    con.execute(
        """
        CREATE TABLE reported_trajectory_observations (
            station_id TEXT, source_lane TEXT, report_type TEXT,
            valid_at TEXT, reported_temperature_c REAL, raw_text TEXT,
            correction_suspected INTEGER DEFAULT 0
        )
        """
    )
    con.executemany(
        "INSERT INTO reported_trajectory_observations VALUES (?,?,?,?,?,?,?)",
        [
            ("KLGA", "awc", "METAR", "2026-12-29T02:51:00Z", 5.6, "METAR KLGA 290251Z 31012KT 10SM SCT045 06/03 A3005 RMK AO2 T00560028", 0),
            ("KLGA", "awc", "METAR", "2026-12-29T02:51:00Z", 6.0, "METAR KLGA 290251Z 31012KT 10SM SCT045 06/03 A3005", 0),
            ("KLGA", "awc", "SPECI", "2026-12-29T03:10:00Z", 12.0, "SPECI KLGA 290310Z 31012KT 10SM SCT045 12/03 A3005", 1),
        ],
    )
    con.commit()
    con.close()
    reps = ICD._load_station_archive_metars_ro("KLGA", "2026-12-29T00:00:00Z", "2026-12-29T06:00:00Z", archive_db=db)
    assert len(reps) == 1
    assert reps[0]["values"]["temp_c"] == pytest.approx(5.6)


def test_p0_04_and_p0_05a_ukmo_period_max_and_truncated_dtr() -> None:
    # 1) UKMO_GLOBAL at EGLC (UTC+0): 00:00Z is 100% previous day -> excluded; 24:00Z -> included
    ukmo_sid = FAM.SYSTEM_IDS["UKMO_GLOBAL"]
    eglc_row = {
        "ensemble_system_id": ukmo_sid,
        "run_init_utc": "2026-12-28T12:00:00Z",
        "knowable_at_utc": "2026-12-28T16:30:00Z",
        "hourly_c": {
            "2026-12-29T00:00:00Z": 16.8,  # Dec 28 23:00-24:00 PT01H -> must be excluded!
            "2026-12-29T03:00:00Z": 9.1,
            "2026-12-29T12:00:00Z": 11.4,
            "2026-12-29T15:00:00Z": 12.2,
            "2026-12-29T18:00:00Z": 11.9,
            "2026-12-30T00:00:00Z": 12.6,  # Dec 29 23:00-24:00 PT01H -> must be included!
        },
    }
    got_eglc = FAM.feature_at(
        None,
        station_id="EGLC",
        event_date="2026-12-29",
        as_of_utc="2026-12-28T18:00:00Z",
        settlement_timezone="Europe/London",
        systems=[ukmo_sid],
        rows=[eglc_row],
        prev_rows=[],
    )[ukmo_sid]
    assert got_eglc["day_max_c"] == pytest.approx(12.6)

    # 2) UKMO_GLOBAL at KLGA (UTC-5, start_utc=05:00Z):
    # - step <= 54 (PT01H): 06:00Z spans [05:00Z, 06:00Z] (00:00-01:00 EST today) -> INCLUDED
    # - step > 54 (PT03H): 06:00Z spans [03:00Z, 06:00Z] (22:00-01:00 EST, 67% prev day) -> EXCLUDED
    klga_near_row = {
        "ensemble_system_id": ukmo_sid,
        "run_init_utc": "2026-12-28T12:00:00Z",  # 06:00Z on Dec 29 is step=18 (<=54, PT01H)
        "knowable_at_utc": "2026-12-28T16:30:00Z",
        "hourly_c": {
            "2026-12-29T05:00:00Z": 19.0,  # [04Z,05Z] prev day -> excluded
            "2026-12-29T06:00:00Z": 14.5,  # [05Z,06Z] PT01H today -> INCLUDED
            "2026-12-29T18:00:00Z": 11.0,
            "2026-12-29T21:00:00Z": 12.0,
            "2026-12-30T00:00:00Z": 10.5,
        },
    }
    got_klga_near = FAM.feature_at(
        None, station_id="KLGA", event_date="2026-12-29", as_of_utc="2026-12-28T18:00:00Z",
        settlement_timezone="America/New_York", systems=[ukmo_sid], rows=[klga_near_row], prev_rows=[],
    )[ukmo_sid]
    assert got_klga_near["day_max_c"] == pytest.approx(14.5)

    klga_far_row = {
        "ensemble_system_id": ukmo_sid,
        "run_init_utc": "2026-12-26T12:00:00Z",  # 06:00Z on Dec 29 is step=66 (>54, PT03H [03Z,06Z])
        "knowable_at_utc": "2026-12-26T16:30:00Z",
        "hourly_c": {
            "2026-12-29T06:00:00Z": 19.0,  # [03Z,06Z] PT03H mid 04:30Z < 05:00Z -> EXCLUDED!
            "2026-12-29T09:00:00Z": 8.5,   # [06Z,09Z] PT03H -> included
            "2026-12-29T18:00:00Z": 11.0,
            "2026-12-29T21:00:00Z": 12.2,
            "2026-12-30T00:00:00Z": 10.5,
        },
    }
    got_klga_far = FAM.feature_at(
        None, station_id="KLGA", event_date="2026-12-29", as_of_utc="2026-12-28T18:00:00Z",
        settlement_timezone="America/New_York", systems=[ukmo_sid], rows=[klga_far_row], prev_rows=[],
    )[ukmo_sid]
    assert got_klga_far["day_max_c"] == pytest.approx(12.2)

    # 3) `write_run` for UKMO_GLOBAL stores clean in-day forecast_tmax_c
    mem = sqlite3.connect(":memory:")
    RPL.ensure_schema(mem)
    RPL.write_run(
        mem,
        product="UKMO_GLOBAL",
        station_id="EGLC",
        event_date=date(2026, 12, 29),
        settlement_timezone="Europe/London",
        run_init=datetime(2026, 12, 28, 12, tzinfo=timezone.utc),
        hourly_c={12: 17.5, 15: 9.0, 24: 11.4, 27: 12.2, 30: 11.9, 36: 12.6},
        hours_wanted=5,
        archive_query_at=datetime(2026, 12, 28, 16, 30, tzinfo=timezone.utc),
        source_url="s3://ukmo",
    )
    stored = mem.execute(f"SELECT forecast_tmax_c FROM {RPL.TABLE}").fetchone()[0]
    assert stored == pytest.approx(12.6)

    # 4) `parse_hourly_dtr_c` rejects post-midnight 15h truncated curve dict while accepting full-day >=18h dict
    trunc_15h = {f"2026-12-29T{h:02d}:00:00Z": float(10 + (h - 8)) for h in range(8, 24)}  # 16 points, 15h span
    assert PAS.parse_hourly_dtr_c(trunc_15h) is None
    full_23h = {f"2026-12-29T{h:02d}:00:00Z": float(5 + abs(h - 6)) for h in range(0, 24)}
    assert PAS.parse_hourly_dtr_c(full_23h) == pytest.approx(17.0)


def test_e02_tmin_resolution_bound_to_minimum_report_and_wb_cross_lane_sells() -> None:
    anc = [(float(h), 10.0 - 4.0 * np.cos((h - 5.0) * np.pi / 12.0)) for h in range(24)]
    lo_c = np.array([-np.inf, 5.0, 6.0], dtype=np.float64)
    hi_c = np.array([5.0, 6.0, np.inf], dtype=np.float64)

    # Morning minimum 5.0C had NO RMK (1.0C res), afternoon 12.3C had RMK -> r_res_c MUST remain 1.0!
    pts_whole_min = [
        (5.0, 5.0, "METAR EGLC 290500Z 24008KT 9999 FEW030 05/03 Q1018"),
        (14.0, 12.3, "METAR EGLC 291400Z 24010KT 9999 SCT040 12/04 Q1016 RMK T01230040"),
    ]
    fr_whole = ETP.build_single_intraday_sbl_frame(
        anchored_curve=anc, p0_sd_c=1.0, p0_df=8.0, obs_pts=pts_whole_min, h_eval=14.5,
        lo_c=lo_c, hi_c=hi_c, lc24=None, t925_now=None, dt925_cool=0.0,
    )
    assert fr_whole is not None and fr_whole["r_res_c"] == pytest.approx(1.0)

    # Morning minimum 5.4C HAD RMK T0054////, afternoon 12.0C had NO RMK -> r_res_c MUST be 0.1!
    pts_sub_min = [
        (5.0, 5.4, "METAR KDAL 291100Z 18006KT 10SM CLR 05/01 A3010 RMK AO2 T0054////"),
        (14.0, 12.0, "METAR KDAL 292000Z 18010KT 10SM CLR 12/01 A3008"),
    ]
    fr_sub = ETP.build_single_intraday_sbl_frame(
        anchored_curve=anc, p0_sd_c=1.0, p0_df=8.0, obs_pts=pts_sub_min, h_eval=14.5,
        lo_c=lo_c, hi_c=hi_c, lc24=None, t925_now=None, dt925_cool=0.0,
    )
    assert fr_sub is not None and fr_sub["r_res_c"] == pytest.approx(0.1)

    # `_p1_brief` preserves `canonical_pseb_vec` and `posterior_version`
    mos_doc = {
        "evidence_hour": 13,
        "evidence_phase": "AFTERNOON",
        "delta_total_c": 0.42,
        "forecast_tmax_c": 11.5,
        "geometry": {"ordered_buckets": ["11°C", "12°C", "13°C"]},
        "math_receipt": {"mu_c": 11.92, "probabilities": [0.15, 0.65, 0.20]},
        "seb_bayes_p1": {
            "tau": 0.62,
            "mu_fut_c": 11.88,
            "sigma_fut_c": 0.65,
            "nu": 7.5,
            "b0_index": 0,
            "canonical_pseb_vec": [0.10, 0.72, 0.18],
            "a2floor_w_tail": 0.04,
            "a2floor_loc_c": 11.80,
            "a2floor_sigma_c": 1.15,
            "a2floor_nu": 4.0,
        },
    }
    brief = SDB._p1_brief(
        {
            "version": "p0_seb_bayes_v36",
            "lineage": {"mos_bayes_update_json": json.dumps(mos_doc)},
        }
    )
    assert brief["seb"]["canonical_pseb_vec"] == pytest.approx([0.10, 0.72, 0.18])
    assert brief["seb"]["posterior_version"] == "p0_seb_bayes_v36"


def test_wb6_cross_lane_same_bucket_sell_allocation_no_double_count() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "dash_04",
        Path(__file__).resolve().parents[1] / "scripts" / "dashboard_backend" / "04_collectors_landing_and_runs.py",
    )
    assert spec is not None and spec.loader is not None
    ns: dict[str, object] = {
        "__name__": "dash_04",
        "sqlite3": sqlite3,
        "_table_exists": lambda c, name: bool(
            c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        ),
        "re": __import__("re"),
        "Any": object,
    }
    src = Path(spec.origin).read_text(encoding="utf-8")
    start_idx = src.index("def _load_actual_reconciled_flows(")
    end_idx = src.index("def _bucket_center_c(")
    exec(compile(src[start_idx:end_idx], spec.origin, "exec"), ns)
    fn = ns["_load_actual_reconciled_flows"]

    con = sqlite3.connect(":memory:")
    con.executescript(
        """
        CREATE TABLE basket_target_execution_cycles (cycle_id TEXT, station_id TEXT, event_date TEXT);
        CREATE TABLE basket_target_order_intents (
            order_intent_id TEXT, cycle_id TEXT, bucket TEXT, order_action TEXT,
            side TEXT, limit_price REAL, live_submit_authorized INTEGER, created_at TEXT
        );
        CREATE TABLE basket_target_order_reconciliations (
            order_intent_id TEXT, filled_size REAL, filled_notional_usdc REAL
        );
        INSERT INTO basket_target_execution_cycles VALUES ('c_obs', 'EGLC', '2026-12-29'), ('c_seb', 'EGLC', '2026-12-29'), ('c_rec', 'EGLC', '2026-12-29');
        INSERT INTO basket_target_order_intents VALUES
            ('obs_buy_1', 'c_obs', '12°C', 'BUY', 'YES', 0.30, 1, '2026-12-29T10:00:00Z'),
            ('seb_buy_1', 'c_seb', '12°C', 'BUY', 'YES', 0.35, 1, '2026-12-29T11:00:00Z'),
            ('recycle_sell_1', 'c_rec', '12°C', 'SELL', 'YES', 0.999, 1, '2026-12-29T15:00:00Z');
        INSERT INTO basket_target_order_reconciliations VALUES
            ('obs_buy_1', 5.0, 1.50),
            ('seb_buy_1', 10.0, 3.50),
            ('recycle_sell_1', 6.0, 5.994);
        """
    )
    actuals, sell_pool, sold_by_buy = fn(con)  # type: ignore[operator]
    assert actuals["obs_buy_1"] == pytest.approx((5.0, 1.50))
    assert actuals["seb_buy_1"] == pytest.approx((10.0, 3.50))
    # 6.0 sold shares ($5.994) split 1:2 across OBS (5 sh) and SEB (10 sh) -> 2.0 sh + 4.0 sh = 6.0 sh exact!
    obs_sh, obs_pr, obs_k = sold_by_buy["obs_buy_1"]
    seb_sh, seb_pr, seb_k = sold_by_buy["seb_buy_1"]
    assert obs_sh == pytest.approx(2.0)
    assert seb_sh == pytest.approx(4.0)
    assert obs_pr + seb_pr == pytest.approx(5.994)
    assert obs_k == "RECYCLE_999" and seb_k == "RECYCLE_999"


def test_lane_common_empty_bid_no_drop_and_tail_no_stub_quote_and_noct_adv(tmp_path: Path) -> None:
    from bayes_basket_target import lane_common as LC, tail_overpriced_no_lane as TNO

    # 1) [待批-1] Empty bid book (`best_bid=None, best_ask=0.40`) followed 15m later by `best_bid=0.35, best_ask=0.40`
    # must detect `no_drop_60m == +0.35` (never fake `prev_bk == 0.40 -> 0.0`!), while `<45s` merge keeps low bid.
    sdir = tmp_path / "shards"
    sdir.mkdir(parents=True, exist_ok=True)
    LC._LIVE_WS_ASK_RING.clear()
    LC._LIVE_WS_RING_LOADED_PATH = None
    LC._LIVE_WS_RING_LOADED_MTIME_NS = None
    LC._LIVE_WS_RING_LAST_FLUSH_MONO = 0.0
    r0 = LC.record_and_compute_live_ws_ask_drops(
        station_id="ZZTEST",
        event_date="2026-12-29",
        buckets=[{"bucket": "20°C", "bid_levels": [], "ask_levels": [{"price": 0.40, "shares": 50.0}]}],
        observed_at="2026-12-29T10:00:00Z",
        shard_dir=sdir,
    )
    assert r0[0]["no_drop_60m"] == pytest.approx(0.0)
    # Within <45s (10:00:15Z), a higher quote arrives: ring must preserve the 0.0 low bid watermark!
    LC.record_and_compute_live_ws_ask_drops(
        station_id="ZZTEST",
        event_date="2026-12-29",
        buckets=[
            {
                "bucket": "20°C",
                "bid_levels": [{"price": 0.30, "shares": 25.0}],
                "ask_levels": [{"price": 0.42, "shares": 50.0}],
            }
        ],
        observed_at="2026-12-29T10:00:15Z",
        shard_dir=sdir,
    )
    r2 = LC.record_and_compute_live_ws_ask_drops(
        station_id="ZZTEST",
        event_date="2026-12-29",
        buckets=[
            {
                "bucket": "20°C",
                "bid_levels": [{"price": 0.35, "shares": 30.0}],
                "ask_levels": [{"price": 0.40, "shares": 50.0}],
            }
        ],
        observed_at="2026-12-29T10:15:00Z",
        shard_dir=sdir,
    )
    assert r2[0]["ask_drop_60m"] == pytest.approx(-0.02)
    assert r2[0]["no_drop_60m"] == pytest.approx(0.35)

    # 2) [待批-2a] Wide stub quote (`0.01/0.99`) or ask-only (`None/0.98`) must NEVER hijack `mkt_mode_idx`
    def _bk(b: str, bid: float | None, ask: float | None) -> dict[str, object]:
        return {
            "bucket": b,
            "bid_levels": ([{"price": bid, "shares": 40.0}] if bid is not None else []),
            "ask_levels": ([{"price": ask, "shares": 40.0}] if ask is not None else []),
        }

    ordered = ["19°C", "20°C", "21°C", "22°C"]
    p1_probs = {"19°C": 0.55, "20°C": 0.08, "21°C": 0.35, "22°C": 0.02}
    by_b = {
        "19°C": _bk("19°C", 0.30, 0.33),
        "20°C": _bk("20°C", 0.42, 0.44),  # True market favorite (mid=0.43)
        "21°C": _bk("21°C", 0.01, 0.99),  # Zombie wide spread
        "22°C": _bk("22°C", None, 0.98),  # Unquoted bid
    }
    _, mkt_idx = TNO._compute_bayes_posterior_and_mkt_mode(
        ordered_buckets=ordered, p1_probabilities=p1_probs, by_bucket=by_b, live_idxs=[0, 1, 2, 3], max_spread_cap=0.10,
    )
    assert mkt_idx == 1  # Strictly "20°C", never hijacked by "21°C" or "22°C"!

    # 3) [待批-2b] `NOCTURNAL_WARM_ADV` (`post_pk_adv > 0.05`) blocks premature warm-side `is_peak_passed`
    w3_books = [
        _bk("18°C", 0.72, 0.75),
        _bk("19°C", 0.35, 0.38),  # Warm side (`i=1 > p1_mode_idx=0`)
        _bk("20°C", 0.01, 0.99),
    ]
    sel_noct = TNO.select_zero_magic_w3_no_candidate(
        ordered_buckets=["18°C", "19°C", "20°C"],
        p1_probabilities={"18°C": 0.75, "19°C": 0.02, "20°C": 0.23},
        p_seb={"18°C": 0.75, "19°C": 0.02, "20°C": 0.23},
        book_buckets=w3_books,
        geometry={"upper": [18.5, 19.5, None]},
        tau=0.55,
        p_peak_locked=0.80,
        post_pk_adv=0.25,
        peak_regime="NOCTURNAL_WARM_ADV",
        cooling_from_peak_c=0.9,
        sigma_fut_eff_c=0.6,
        cfg={"warm_side_guard": "cold_or_locked"},
    )
    assert sel_noct["selected"] is None
    assert sel_noct["refusal"] == "warm_side_pre_peak_ratchet"


def test_stage_a_phi6_nocturnal_warm_adv_damping_homology() -> None:
    from bayes_basket_target import stage_a_v36_4_ortho_operators as ortho_ops

    # Normal solar peak (`post_pk_adv_true == 0`): 1.5h past afternoon peak -> positive h_minus_tpk == +1.5h
    ht_solar = ortho_ops.compute_homologous_h_minus_tpk_scalar(
        local_hour=16.0, peak_hour_local=14.5, hours_to_peak=-1.5, post_pk_adv_true=0.0,
    )
    assert ht_solar == pytest.approx(1.5, abs=1e-6)

    # Nocturnal warm advection (`post_pk_adv_true == 2.5C` after afternoon solar dip): damps h_minus_tpk << 0
    # so `phi[6]` afternoon solar crest brake (`g_post = expit(ht / 0.8)`) turns off cleanly!
    ht_noct = ortho_ops.compute_homologous_h_minus_tpk_scalar(
        local_hour=16.0, peak_hour_local=14.5, hours_to_peak=-1.5, post_pk_adv_true=2.5,
    )
    assert ht_noct is not None and ht_noct < -1.5

    cfg = {"enabled": True, "peak_brake_mode": "v7_sun10_crest"}
    phi_in = np.zeros(29, dtype=np.float64)
    xsc_in = np.zeros(15, dtype=np.float64)
    p_sol, _ = ortho_ops.apply_v36_4_ortho_scalar(
        phi_in, xsc_in, tau_orig=0.72, rem=0.28, metar_only=False, cfg=cfg,
        hours_to_peak=-1.5, dt_1h_c=0.1, cool_rmax_c=0.0, solar_elev_deg=22.0,
        local_hour=16.0, peak_hour_local=14.5, post_pk_adv_true=0.0,
    )
    p_noct, _ = ortho_ops.apply_v36_4_ortho_scalar(
        phi_in, xsc_in, tau_orig=0.72, rem=0.28, metar_only=False, cfg=cfg,
        hours_to_peak=-1.5, dt_1h_c=0.1, cool_rmax_c=0.0, solar_elev_deg=22.0,
        local_hour=16.0, peak_hour_local=14.5, post_pk_adv_true=2.5,
    )
    assert p_sol[6] > 0.35
    assert p_noct[6] < 0.08 * p_sol[6]


