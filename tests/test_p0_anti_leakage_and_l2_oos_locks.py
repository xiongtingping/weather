from __future__ import annotations

from datetime import date, timedelta
import gzip
import json
from pathlib import Path
import sqlite3
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from bayes_basket_target import p0_analog_shift as PAS  # noqa: E402
from bayes_basket_target import p0_ngr as NGR  # noqa: E402
from bayes_basket_target.contracts import ContractError  # noqa: E402
import build_live_regime_l2_v29_panel as b29  # noqa: E402
import build_post_cutoff_l2_blind_panel as bpc  # noqa: E402
import build_zero_leakage_panel_v2 as bzlp  # noqa: E402
import fit_p0_ngr as FPN  # noqa: E402
import replay_live_regime_clob as rlc  # noqa: E402
import replay_p0_strict_oos as rpso  # noqa: E402


def _synthetic_p0_records(n_days: int = 13) -> list[dict]:
    ordered = ["10°C or below", "11°C", "12°C", "13°C", "14°C or higher"]
    geom = {
        "ordered_buckets": ordered,
        "tlo": [-50.0, 10.5, 11.5, 12.5, 13.5],
        "thi": [10.5, 11.5, 12.5, 13.5, 60.0],
        "slo": [9.5, 10.5, 11.5, 12.5, 13.5],
        "shi": [10.5, 11.5, 12.5, 13.5, 14.5],
        "open_tail_width_c": 1.0,
    }
    base_d = date(2026, 11, 1)
    recs: list[dict] = []
    for di in range(n_days):
        d_s = (base_d + timedelta(days=di)).isoformat()
        for st_i, st in enumerate(("KSEA", "EGLC", "ZGGG", "CYYZ")):
            yc = 11.8 + 0.15 * ((di + st_i) % 4)
            wi = 1 if yc < 11.5 else (2 if yc < 12.5 else 3)
            for b_nm, hrs, h_utc in (("far", 40.0, "04:00:00Z"), ("near", 20.0, "10:00:00Z"), ("lt12", 8.0, "16:00:00Z")):
                recs.append(
                    {
                        "station": st,
                        "day": d_s,
                        "band": b_nm,
                        "hours": hrs,
                        "decision_at_utc": f"{d_s}T{h_utc}",
                        "ordered": ordered,
                        "geom": geom,
                        "winner": wi,
                        "y_c": yc,
                        "rad": 0.1 * ((di % 3) - 1),
                        "cld_lat": 0.0,
                        "peak_local_hour": 14.0,
                        "windspeed_10m_max_kmh": 14.0,
                        "lapse_rad": 0.0,
                        "wn3_sigma": 0.7,
                        "icon_eps_is_6h_cycle": 0,
                        "moments": {
                            "ECMWF": [12.0, 0.9],
                            "ECMWF_AIFS": [12.1, 0.85],
                            "NOAA_GEFS": [11.9, 1.0],
                            "NOAA_AIGEFS": [12.0, 0.95],
                            "DWD_ICON_EPS": [11.8, 0.9],
                            "ECCC_GEM": [12.2, 1.05],
                        },
                        "system_weights": {"S1": 0.5, "S2": 0.5},
                        "family_by_system": {"S1": "ECMWF", "S2": "NOAA_GEFS"},
                        "det": {
                            "IFS_HRES": 12.1,
                            "AIFS_SINGLE": 12.0,
                            "GFS_HOURLY": 11.9,
                            "ICON_GLOBAL": 11.8,
                            "WN3_0P05": 12.05,
                        },
                    }
                )
    return recs


def test_p0_lock1_fail_closed_future_fit_and_ledger_leak() -> None:
    fit_future_win = {
        "window": ["2026-10-27", "2026-12-26"],
        "fitted_at_utc": "2026-12-26T03:36:00Z",
    }
    # Fit window end >= event_date must fail closed in replay/eval/backtest modes
    with pytest.raises(ContractError, match="FAIL_CLOSED_FUTURE_FIT_LEAK:fit_window_end=2026-12-26>=event_date=2026-12-26"):
        NGR.assert_no_future_fit_leak(
            fit_future_win,
            event_date="2026-12-26",
            decision_at_utc="2026-12-26T08:00:00Z",
        )
    with pytest.raises(ContractError, match="FAIL_CLOSED_FUTURE_FIT_LEAK:fit_window_end=2026-12-26>=event_date=2026-12-20"):
        NGR.assert_no_future_fit_leak(
            fit_future_win,
            event_date="2026-12-20",
            decision_at_utc="2026-12-20T08:00:00Z",
        )

    # Valid `< event_date` window but `fitted_at_utc > decision_at_utc` must also fail closed
    fit_future_clock = {
        "window": ["2026-10-20", "2026-12-19"],
        "fitted_at_utc": "2026-12-20T12:00:00Z",
    }
    with pytest.raises(ContractError, match="FAIL_CLOSED_FUTURE_FIT_LEAK:fitted_at_utc="):
        NGR.assert_no_future_fit_leak(
            fit_future_clock,
            event_date="2026-12-20",
            decision_at_utc="2026-12-20T08:00:00Z",
        )

    # Valid fit, but future ledger `ref_day > event_date` without `b_cal_override_provided` must fail closed
    fit_clean = {
        "window": ["2026-10-20", "2026-12-19"],
        "fitted_at_utc": "2026-12-20T03:36:00Z",
    }
    future_ledger = {"schema": PAS.LEDGER_SCHEMA_V1, "ref_day": "2026-12-27", "stations": {}}
    with pytest.raises(ContractError, match="FAIL_CLOSED_FUTURE_FIT_LEAK:ledger_ref_day=2026-12-27>event_date=2026-12-20"):
        NGR.assert_no_future_fit_leak(
            fit_clean,
            event_date="2026-12-20",
            decision_at_utc="2026-12-20T08:00:00Z",
            ledger=future_ledger,
            b_cal_override_provided=False,
        )

    # Supplying causal `b_cal_override_provided=True` unlocks strict causal slice replay
    NGR.assert_no_future_fit_leak(
        fit_clean,
        event_date="2026-12-20",
        decision_at_utc="2026-12-20T08:00:00Z",
        ledger=future_ledger,
        b_cal_override_provided=True,
    )

    # `mode="shadow"` keeps its original charter fail-closed error
    with pytest.raises(ContractError, match="FAIL_CLOSED_NO_P0:p0_ngr_MODE_SHADOW"):
        NGR.serve(
            ordered=["10°C or below", "11°C or higher"],
            intervals={"10°C or below": [None, 10.5], "11°C or higher": [10.5, None]},
            system_probabilities={},
            family_by_system={},
            deterministic={},
            hours_to_settlement=12.0,
            radiation_standardised=0.0,
            fit=fit_clean,
            mode="shadow",
        )


def test_p0_lock1_causal_bcal_blocks_future_poison() -> None:
    d0 = date(2026, 12, 10).toordinal()
    ords = [d0 + i for i in range(12)]
    eods = [PAS.parse_iso_utc_ts(f"{date.fromordinal(o).isoformat()}T23:59:59Z") for o in ords]
    # Days `< 2026-12-18` have ~0.2C error; days `>= 2026-12-18` are poisoned with `+50.0C`!
    cut_o = date(2026, 12, 18).toordinal()
    errs = [0.2 if o < cut_o else 50.0 for o in ords]
    ledger = {
        "schema": PAS.LEDGER_SCHEMA_V1,
        "ref_day": "2026-12-27",
        "stations": {
            "KSEA": {
                "tz": "UTC",
                "median_dtr_fc_c": 5.0,
                "scale_target4": [3.0, 2.0, 1.5, 0.5],
                "scale_tier1_6d": [3.0, 1.5, 2.0, 5.0, 2.0, 2.0],
                "b_cal_settled": {"ECMWF": 25.0},  # poisoned future settled b_cal!
                "model_pools_t4": {
                    "ECMWF": {
                        "ords": ords,
                        "eods": eods,
                        "errs": errs,
                        "x4": [[10.0, 5.0, 0.0, 0.8] for _ in ords],
                    }
                },
            }
        },
    }
    bcal = PAS.compute_causal_bcal_asof(
        ledger=ledger,
        station_id="KSEA",
        target_day="2026-12-18",
        decision_at_utc="2026-12-18T08:00:00Z",
        fleet_bias_map={"ECMWF": 0.1},
    )
    assert abs(bcal["ECMWF"] - 0.2) < 0.15, f"Future +50C poison leaked into causal b_cal: {bcal}"

    with pytest.raises(ValueError, match="FAIL_CLOSED_FUTURE_LEDGER_BCAL_LEAK"):
        PAS.compute_station_coarse_shifts_v17_4(
            ledger=ledger,
            station_id="KSEA",
            target_day="2026-12-18",
            decision_at_utc="2026-12-18T08:00:00Z",
            fc_tmax_c=10.0,
            dtr_fc_c=5.0,
            sigma_ens_fc_c=0.8,
            airmass_obs=None,
            ens_fams=("ECMWF",),
            det_prods=(),
            b_cal_by_model=None,
            strict_as_of=True,
        )


def test_p0_lock2_daily_gzip_archive_and_committed_receipts_sidecar(tmp_path: Path) -> None:
    ssot_p = tmp_path / "ssot.db"
    con = sqlite3.connect(str(ssot_p))
    con.executescript(
        """
        CREATE TABLE basket_probability_envelope (
            checkpoint_id TEXT PRIMARY KEY,
            station_id TEXT NOT NULL,
            event_date TEXT NOT NULL,
            settlement_timezone TEXT NOT NULL,
            decision_at_utc TEXT NOT NULL,
            stage TEXT NOT NULL,
            state TEXT NOT NULL,
            posterior_version TEXT,
            bucket_ordinals_json TEXT NOT NULL,
            probabilities_json TEXT NOT NULL,
            lineage_json TEXT NOT NULL
        );
        """
    )
    today_iso = date.today().isoformat()
    lin = json.dumps(
        {
            "bucket_intervals_c_json": json.dumps({"10°C or below": [None, 10.5], "11°C or higher": [10.5, None]}),
            "p0_ngr_json": json.dumps({"mu_c": 11.2, "sd_c": 0.85, "mu_base_v17_5_c": 11.15}),
        }
    )
    con.execute(
        "INSERT INTO basket_probability_envelope VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            "ckpt_p0_1",
            "EGLC",
            today_iso,
            "Europe/London",
            f"{today_iso}T07:00:00Z",
            "P0",
            "COMMITTED",
            "p0_ngr_v17_7",
            json.dumps(["10°C or below", "11°C or higher"]),
            json.dumps({"10°C or below": 0.25, "11°C or higher": 0.75}),
            lin,
        ),
    )
    con.commit()
    con.close()

    fit_p = tmp_path / "p0_ngr_fit_v17.json"
    led_p = tmp_path / "p0_ngr_analog_ledger_v17.json"
    fit_doc = {"window": ["2026-10-28", "2026-12-26"], "v17_analog_shift": {"analog_ledger_ref_day": "2026-12-27"}}
    led_doc = {"schema": PAS.LEDGER_SCHEMA_V1, "ref_day": "2026-12-27", "stations": {}}
    fit_p.write_text(json.dumps(fit_doc), encoding="utf-8")
    led_p.write_text(json.dumps(led_doc), encoding="utf-8")

    arch_dir = tmp_path / "p0_daily_fit_archive"
    rec_db = tmp_path / "p0_committed_receipts_90d.sqlite"
    res = FPN.archive_daily_p0_artifacts_and_committed_receipts(
        fit_payload=fit_doc,
        fit_path=fit_p,
        ledger_path=led_p,
        ssot_db=ssot_p,
        archive_dir=arch_dir,
        receipts_db=rec_db,
        lookback_days=5,
        min_day_rows=1,
    )
    gz_fit = arch_dir / "p0_fit_v17_2026-12-27.json.gz"
    gz_led = arch_dir / "p0_ledger_v17_2026-12-27.json.gz"
    assert gz_fit.is_file() and gz_led.is_file()
    assert json.loads(gzip.decompress(gz_fit.read_bytes()).decode("utf-8"))["window"] == ["2026-10-28", "2026-12-26"]
    assert res["n_receipts_upserted"] >= 1
    rcon = sqlite3.connect(str(rec_db))
    row = rcon.execute("SELECT station_id, p0_ngr_json FROM p0_committed_morning_receipts LIMIT 1").fetchone()
    rcon.close()
    assert row is not None and row[0] == "EGLC"
    ngr_d = json.loads(row[1])
    assert ngr_d["mu_c"] == 11.2 and ngr_d["mu_base_v17_5_c"] == 11.15


def test_p0_lock3_and_lock4_poison_canary_and_deprecated_pickle_block(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="DEPRECATED_NON60D_RESEARCH_PICKLE_BANNED"):
        rpso.assert_not_deprecated_research_pickle("/tmp/v17_5_clean_82d_batches.pkl")
    with pytest.raises(RuntimeError, match="DEPRECATED_NON60D_RESEARCH_PICKLE_BANNED"):
        rpso.assert_not_deprecated_research_pickle("/tmp/v16_clean_states_82d.pkl")

    custom_p = tmp_path / "custom_research.pkl"
    custom_p.write_bytes(b"123")
    (tmp_path / "custom_research.pkl.DEPRECATED_NON60D_DO_NOT_USE.json").write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="DEPRECATED_NON60D_RESEARCH_PICKLE_BANNED"):
        rpso.assert_not_deprecated_research_pickle(custom_p)

    recs = _synthetic_p0_records(n_days=12)
    tz_map = {"KSEA": "UTC", "EGLC": "UTC", "ZGGG": "UTC", "CYYZ": "UTC"}
    with pytest.raises(ValueError, match="NON_CANONICAL_WINDOW_DAYS"):
        rpso.run_strict_60d_p0_v17_7_walkforward(recs, eval_days=["2026-11-11"], tz_by_station=tz_map, window_days=110)

    canary = rpso.run_poison_future_canary_check(recs, tz_by_station=tz_map)
    assert canary["verdict"] == "PASS"
    assert canary["max_prob_diff"] == 0.0
    assert canary["max_mu_diff_c"] == 0.0

    skill_md = ROOT / ".agents" / "skills" / "p0-strict-oos-backtest" / "SKILL.md"
    assert skill_md.is_file()
    assert "replay_p0_strict_oos.py" in skill_md.read_text(encoding="utf-8")


def test_l2_locks_fingerprint_clock_sidecar_and_post_cutoff_separation(tmp_path: Path) -> None:
    # 1. Exact P0 corpus fingerprint parity between zero_leakage_panel_v2 and build_live_regime_l2_v29_panel
    dummy_recs = tmp_path / "recs.json"
    dummy_recs.write_text(json.dumps({"station_days": {}}), encoding="utf-8")
    assert bzlp.compute_p0_corpus_fingerprint(dummy_recs) == b29.compute_p0_corpus_fingerprint(dummy_recs)

    # 2. Fail-closed G1-Forcing sidecar zero-activation guard
    art_v37 = {
        "stage_a_ortho_v36_4": {
            "enabled": True,
            "clr_cp_mode": "full",
            "upwind_kt_mode": "gsol_40km",
            "upwind_kt_beta_global": 1.1023,
            "peak_brake_mode": "v7_sun10_crest",
            "fast4_nwp_mode": "fut_med",
            "fast4_nwp_beta_global": 0.3351,
        }
    }
    with pytest.raises(RuntimeError, match="FAIL_CLOSED_SIDECAR_ZERO_ACTIVATION:upwind_kt"):
        b29._assert_sidecar_activation_hygiene(
            art_v37,
            {"lo_6h": 100, "upwind_kt": 0, "dt_1h_c": 100, "fast4_nwp": 50},
        )
    b29._assert_sidecar_activation_hygiene(
        art_v37,
        {"lo_6h": 100, "upwind_kt": 25, "dt_1h_c": 100, "fast4_nwp": 50},
    )

    # 3. Minute-level `p0_decision_ts <= book_obs_ts` & `p1_decision_ts <= book_obs_ts` guard
    bk = {"obs_ts": 1000.0, "local_minute": 3, "matched_metar_h": 8, "rmax_asof": 10.0, "causal_ex_idx": [0]}
    fr_future_p0 = {"p0_decision_ts": 1300.0, "rmax_c": 10.0, "ex_idx": [0], "eff_local_hour": 8.0}
    assert rlc.frame_leaks_future_vs_book(fr_future_p0, bk, H=8) == "future_p0_decision_ts"
    assert rlc.resolve_causal_checkpoint_frame(
        {("KSEA", "2026-09-30", 8): fr_future_p0},
        bk,
        key=("KSEA", "2026-09-30", 8, 0),
        max_evidence_lag_hours=0,
        frames_early={("KSEA", "2026-09-30", 8): fr_future_p0},
    ) == (None, None)

    fr_reanchored = {"p0_decision_ts": 950.0, "rmax_c": 10.0, "ex_idx": [0], "eff_local_hour": 8.0}
    bk_with_ov = {**bk, "causal_frame_override": fr_reanchored}
    ev_h, chosen = rlc.resolve_causal_checkpoint_frame(
        {("KSEA", "2026-09-30", 8): fr_future_p0},
        bk_with_ov,
        key=("KSEA", "2026-09-30", 8, 0),
        max_evidence_lag_hours=0,
        frames_early={("KSEA", "2026-09-30", 8): fr_future_p0},
    )
    assert ev_h == 8 and chosen is fr_reanchored

    # 4. In-Sample Pool Overlap vs Strict Post-Cutoff OOS classification
    assert (
        rlc.classify_window_oos_status(
            ["2026-10-08", "2026-12-09"],
            physics_train_cutoff="2026-10-08",
            pool_train_cutoff="2026-12-16",
        )
        == "IN_SAMPLE_POOL_OVERLAP"
    )
    assert (
        rlc.classify_window_oos_status(
            ["2026-12-19", "2026-12-26"],
            physics_train_cutoff="2026-10-08",
            pool_train_cutoff="2026-12-16",
        )
        == "STRICT_POST_CUTOFF_OOS"
    )

    if bpc.OUT_MANIFEST_JSON.is_file():
        man_pc = json.loads(bpc.OUT_MANIFEST_JSON.read_text(encoding="utf-8"))
        assert man_pc["oos_status"] == "STRICT_POST_CUTOFF_OOS"
        assert min(man_pc["all_settled_days"]) > man_pc["pool_train_cutoff"]
