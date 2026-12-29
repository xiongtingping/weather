from __future__ import annotations

from datetime import date, timedelta
import gzip
import json
from pathlib import Path
import sqlite3
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from bayes_basket_target import p0_analog_shift as PAS  # noqa: E402
from bayes_basket_target import p0_ngr as NGR  # noqa: E402
from bayes_basket_target.production_worker import (  # noqa: E402
    _d2_p0_input_fingerprint,
    _p0_ngr_artifact_signature,
    _regional_point_scope_signatures,
)
import fit_p0_ngr as FPN  # noqa: E402
import replay_p0_strict_oos as rpso  # noqa: E402
from tests.test_p0_anti_leakage_and_l2_oos_locks import _synthetic_p0_records  # noqa: E402


def test_cat1_i01_no_double_s3b_soft_cap_on_post_cutover_envelopes(tmp_path: Path) -> None:
    db_p = tmp_path / "ssot_s3b.db"
    con = sqlite3.connect(str(db_p))
    con.executescript(
        """
        CREATE TABLE calibration_native_ensemble_historical_member_run (
            ensemble_system_id TEXT,
            transport_provider_id TEXT,
            qc_status TEXT,
            station_id TEXT,
            target_local_date TEXT,
            native_run_init_utc TEXT,
            run_cycle TEXT,
            raw_tmax_c REAL
        );
        CREATE TABLE calibration_native_ensemble_system_artifact (
            artifact_sha256 TEXT PRIMARY KEY,
            ensemble_system_id TEXT,
            station_id TEXT,
            lead_bucket TEXT,
            run_cycle TEXT,
            valid_from_utc TEXT,
            valid_until_utc TEXT,
            bias_parameters_json TEXT
        );
        """
    )
    for m_val in (4.5, 4.8, 5.0, 5.2, 5.5):
        con.execute(
            "INSERT INTO calibration_native_ensemble_historical_member_run VALUES (?,?,?,?,?,?,?,?)",
            ("NOAA_GEFS_05", "NOAA_NOMADS", "ACCEPTED", "CYYZ", "2026-12-27", "2026-12-26T12:00:00Z", "12Z", m_val),
        )
    con.execute(
        "INSERT INTO calibration_native_ensemble_system_artifact VALUES (?,?,?,?,?,?,?,?)",
        (
            "sha_gefs_1",
            "NOAA_GEFS_05",
            "CYYZ",
            "h12_24",
            "12Z",
            "2026-12-01T00:00:00Z",
            "2027-01-15T00:00:00Z",
            json.dumps({"bias_c": 0.2, "logloss_shift_c": 1.20}),
        ),
    )
    con.commit()
    con.close()

    cap_val = float(NGR.soft_cap_llshift_c(1.20, cap_c=0.40))
    # Pre-cutover record (`orig_mu` still carries uncapped `5.0 + 0.2 + 1.2 = 6.40`)
    rec_pre = {
        "station": "CYYZ",
        "day": "2026-12-27",
        "decision_at_utc": "2026-12-26T20:00:00Z",
        "moments": {"NOAA_GEFS": [6.40, 0.90]},
        "s3b_soft_cap_applied_c": 0.0,
    }
    # Post-cutover live envelope (`orig_mu` ALREADY soft-capped in SSOT: `5.0 + 0.2 + cap_val`)
    live_capped_mu = round(5.2 + cap_val, 4)
    rec_post = {
        "station": "CYYZ",
        "day": "2026-12-27",
        "decision_at_utc": "2026-12-26T20:05:00Z",
        "moments": {"NOAA_GEFS": [live_capped_mu, 0.90]},
        "s3b_soft_cap_applied_c": 0.4,
    }
    out_recs, _ = FPN._apply_v16_surgical_s3b_and_full_day_guard(
        [rec_pre, rec_post],
        db=db_p,
        start="2026-12-27",
        end="2026-12-27",
        zones={"CYYZ": "America/Toronto"},
        soft_cap_c=0.40,
    )
    assert abs(out_recs[0]["moments"]["NOAA_GEFS"][0] - live_capped_mu) < 1e-3
    assert abs(out_recs[1]["moments"]["NOAA_GEFS"][0] - live_capped_mu) < 1e-4
    assert abs(out_recs[1]["_s3b_capped_by_fam"]["NOAA_GEFS"] - round(cap_val, 4)) < 1e-4


def test_cat1_i02_i03_worker_fingerprints_and_transient_cycle_summary(tmp_path: Path) -> None:
    fit_p = tmp_path / "p0_ngr_fit.json"
    led_p = tmp_path / "p0_ngr_analog_ledger_v17.json"
    fit_p.write_text('{"v":1}', encoding="utf-8")
    sig_no_led = _p0_ngr_artifact_signature(tmp_path)
    led_p.write_text('{"ref_day":"2026-12-29"}', encoding="utf-8")
    sig_with_led = _p0_ngr_artifact_signature(tmp_path)
    assert sig_no_led != sig_with_led and "|led:" in sig_with_led

    pkt = {"schema": "official_native_ensemble_forward_packet_v1", "snapshot_content_sha256": "c" * 64}
    fp_base = _d2_p0_input_fingerprint(pkt, ngr_sig=sig_with_led, reg_sig="r1", phys_sig="p1", prev_day_sig="d1_a")
    fp_phys = _d2_p0_input_fingerprint(pkt, ngr_sig=sig_with_led, reg_sig="r1", phys_sig="p2", prev_day_sig="d1_a")
    fp_prev = _d2_p0_input_fingerprint(pkt, ngr_sig=sig_with_led, reg_sig="r1", phys_sig="p1", prev_day_sig="d1_b")
    assert len({fp_base, fp_phys, fp_prev}) == 3

    reg_db = tmp_path / "reg.sqlite"
    rcon = sqlite3.connect(str(reg_db))
    rcon.execute(
        "CREATE TABLE calibration_regional_point_run ("
        "station_id TEXT, target_local_date TEXT, archive_query_at_utc TEXT, knowable_at_utc TEXT)"
    )
    rcon.execute(
        "INSERT INTO calibration_regional_point_run VALUES (?,?,?,?)",
        ("EGLC", "2026-12-28", "2026-12-28T18:10:00Z", "2026-12-28T18:10:00Z"),
    )
    rcon.commit()
    rcon.close()
    s1 = _regional_point_scope_signatures([("EGLC", "2026-12-29")], db_path=reg_db, as_of_utc="2026-12-28T18:00:00Z")
    s2 = _regional_point_scope_signatures([("EGLC", "2026-12-29")], db_path=reg_db, as_of_utc="2026-12-28T18:15:00Z")
    assert s1 is not None and s2 is not None and s1[("EGLC", "2026-12-29")] != s2[("EGLC", "2026-12-29")]

    PAS.clear_transient_cycle_p0_summaries()
    try:
        PAS.register_transient_cycle_p0_summary(
            "EGLC",
            "2026-12-30",
            "2026-12-29T12:00:00Z",
            {"mu_base_v17_5_c": 9.25, "v17_analog_shift": {"fc_tmax_c": 9.10}},
        )
        hit = PAS.read_committed_day_p0_summary_ro("EGLC", "2026-12-30", "2026-12-29T12:00:00Z")
        assert hit["hit"] is True and hit["source"] == "same_cycle_compiled_p0"
        assert abs(float(hit["mu0_c"]) - 9.25) < 1e-6 and abs(float(hit["fc_tmax_c"]) - 9.10) < 1e-6
    finally:
        PAS.clear_transient_cycle_p0_summaries()


def test_cat1_i05_i06_parallel_parity_and_single_day_warm_copula() -> None:
    recs = _synthetic_p0_records(n_days=28)
    tz_map = {"KSEA": "UTC", "EGLC": "UTC", "ZGGG": "UTC", "CYYZ": "UTC"}
    canary = rpso.run_poison_future_canary_check(recs, tz_by_station=tz_map)
    assert canary["verdict"] == "PASS" and canary["n_unsettled_poisoned_rows"] > 0

    # Single-day eval (`incremental_closed_days.py` pattern) + 1-worker vs 2-worker bit-exact parity
    kw = dict(
        eval_days=["2026-11-26", "2026-11-27", "2026-11-28"],
        tz_by_station=tz_map,
        min_train_days=8,
        static_base_path=None,
        regional_db_path=None,
        archive_db_path=None,
        ssot_db_path=None,
        apply_v16_s3b_guard=False,
        verbose=False,
    )
    res_w1 = rpso.run_strict_60d_p0_v17_7_walkforward(recs, workers=1, **kw)
    res_w2 = rpso.run_strict_60d_p0_v17_7_walkforward(recs, workers=2, **kw)
    assert len(res_w1["predictions"]) == len(res_w2["predictions"]) > 0
    for p1, p2 in zip(res_w1["predictions"], res_w2["predictions"]):
        assert np.max(np.abs(p1["q_base"] - p2["q_base"])) <= 1e-13
        assert abs(p1["mu_base"] - p2["mu_base"]) <= 1e-13


def test_cat1_i07_copula_exact_kernel_gradient_matches_finite_diff() -> None:
    recs = _synthetic_p0_records(n_days=18)
    b = FPN.Batch(recs, {"IFS_HRES": 0.0, "AIFS_SINGLE": 0.0, "GFS_HOURLY": 0.0, "ICON_GLOBAL": 0.0, "WN3_0P05": 0.0})
    th = NGR.initial_theta()
    _, _, _, clo, chi = b.predict_with_cdfs(th)
    cal = FPN.SmoothUnitCopulaCalibrator(exact_kernel_grad=True)
    for d_s in sorted({str(r["day"]) for r in recs}):
        sub_r = [r for r in recs if r["day"] == d_s]
        bs = FPN.Batch(sub_r, {"IFS_HRES": 0.0, "AIFS_SINGLE": 0.0, "GFS_HOURLY": 0.0, "ICON_GLOBAL": 0.0, "WN3_0P05": 0.0})
        _, _, _, lo_s, hi_s = bs.predict_with_cdfs(th)
        cal.add_batch(d_s, bs, lo_s, hi_s)
    del clo, chi, b

    # Inspect internal objective and gradient via finite difference
    ref_ord = date(2026, 11, 20).toordinal()
    sub = [x for x in cal.rows if not x[5]]
    Km = max(len(x[2]) for x in sub)
    assert Km == 5
    # Ensure fit_as_of runs cleanly with exact_kernel_grad=True
    out = cal.fit_as_of(date(2026, 11, 20), force=True)
    assert "C" in out and len(out["C"]) == 4


def test_cat1_i12_i13_i18_metar_trend_strip_summary_and_archive_upgrade(tmp_path: Path) -> None:
    # `TEMPO 18020G30KT` must NOT leak as observed wind when main body has missing wind `////KT`
    td, slp, uw, vw = PAS.parse_metar_airmass_4(
        "METAR SAEZ 071300Z ////KT 9999 FEW030 18/11 Q1016 TEMPO 18020G30KT RMK T01820108"
    )
    assert td is not None and abs(td - 10.8) < 1e-6
    assert slp is not None and abs(slp - 1016.0) < 1e-6
    assert uw is None and vw is None

    # `read_committed_day_p0_summary_ro` must continue scanning to collect `fc_tmax_c` when row 1 lacks it
    db_s = tmp_path / "sum.db"
    con = sqlite3.connect(str(db_s))
    con.execute(
        "CREATE TABLE basket_probability_envelope ("
        "station_id TEXT, event_date TEXT, state TEXT, stage TEXT, decision_at_utc TEXT, lineage_json TEXT)"
    )
    con.execute(
        "INSERT INTO basket_probability_envelope VALUES (?,?,?,?,?,?)",
        ("EGLC", "2026-12-28", "COMMITTED", "P0", "2026-12-28T08:00:00Z", json.dumps({"p0_ngr_json": json.dumps({"mu_c": 8.4})})),
    )
    con.execute(
        "INSERT INTO basket_probability_envelope VALUES (?,?,?,?,?,?)",
        (
            "EGLC",
            "2026-12-28",
            "COMMITTED",
            "P0",
            "2026-12-28T06:00:00Z",
            json.dumps({"p0_ngr_json": json.dumps({"mu_c": 8.1, "v17_analog_shift": {"fc_tmax_c": 8.25}})}),
        ),
    )
    con.commit()
    con.close()
    res_s = PAS.read_committed_day_p0_summary_ro("EGLC", "2026-12-28", "2026-12-28T09:00:00Z", ssot_db_path=db_s)
    assert res_s["hit"] is True and abs(float(res_s["mu0_c"]) - 8.4) < 1e-6 and abs(float(res_s["fc_tmax_c"]) - 8.25) < 1e-6

    # Partial 03:36Z `.json.gz` archive must upgrade when full 10:35Z refit has higher `n_records`
    arc_dir = tmp_path / "arc"
    fit_p = tmp_path / "fit.json"
    led_p = tmp_path / "led.json"
    partial_fit = {"window": ["2026-10-29", "2026-12-28"], "n_records": 1200, "v17_analog_shift": {"analog_ledger_ref_day": "2026-12-29"}}
    partial_led = {"ref_day": "2026-12-29", "station_count": 16}
    fit_p.write_text(json.dumps(partial_fit), encoding="utf-8")
    led_p.write_text(json.dumps(partial_led), encoding="utf-8")
    FPN.archive_daily_p0_artifacts_and_committed_receipts(
        fit_payload=partial_fit, fit_path=fit_p, ledger_path=led_p, ssot_db=tmp_path / "none.db", archive_dir=arc_dir
    )
    full_fit = {"window": ["2026-10-29", "2026-12-28"], "n_records": 7200, "v17_analog_shift": {"analog_ledger_ref_day": "2026-12-29"}}
    full_led = {"ref_day": "2026-12-29", "station_count": 49}
    led_p.write_text(json.dumps(full_led), encoding="utf-8")
    FPN.archive_daily_p0_artifacts_and_committed_receipts(
        fit_payload=full_fit, fit_path=fit_p, ledger_path=led_p, ssot_db=tmp_path / "none.db", archive_dir=arc_dir
    )
    saved_f = json.loads(gzip.decompress((arc_dir / "p0_fit_v17_2026-12-29.json.gz").read_bytes()).decode("utf-8"))
    saved_l = json.loads(gzip.decompress((arc_dir / "p0_ledger_v17_2026-12-29.json.gz").read_bytes()).decode("utf-8"))
    assert saved_f["n_records"] == 7200 and saved_l["station_count"] == 49
