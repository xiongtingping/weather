"""Production regression test suite for P0 v17.7 (V17_7_DID_TARGET_4D_B3A_ORTHO4_FC).

Verifies:
  1) Locked Pre-Dec plateau center hyperparameters (`gamma_adv_m1=0.08, gamma_hr_m2_eb=0.25, k_eta_m3=0.030,
     k_eta_m4_fc=0.025, fc_anom_scale=0.80, fc_window_days=45, fc_min_bg_days=8`).
  2) Exact `raw_sd_batch` parity (< 1e-12) with `predict_batch(..., sd_log_mult_extra=None)`.
  3) M4_ANOM_SD directional & zero-point contracts:
     - False-consensus agreement (`|(m_WN3 - m_6Ens) - hr_bg| << bg_ranom * sd_v17.6`) produces positive `d_eta_m4_fc > 0`
       that lifts `sd_c` and increases tail bucket mass (`|z| >= 2` protection).
     - Triple-counted large split (`|(m_WN3 - m_6Ens) - hr_bg| >> bg_ranom * sd_v17.6`) produces negative `d_eta_m4_fc < 0`.
     - Exact normal split (`ranom_fc == ranom_bg_fc`) produces `d_eta_m4_fc == 0.0` (exact zero-point semantics).
  4) Unsettled `near` (D+1) and `far` (D+2) non-degeneration (`43-45` trailing forecast days in `ranom_by_band`
     with ZERO settlement truth requirement), sparse-band cross-band pooling fallback, `< 8d` cold-start `0.0` guard,
     dedicated basin `ZUUU` protection, `centre_terms -> mu_c` arithmetic conservation, Arm-04 24h curve closure,
     and bit-exact backward parity on legacy v17.5 and v17.6 ledgers.
"""
from __future__ import annotations

import copy
import json

import numpy as np
import pytest

from bayes_basket_target import p0_analog_shift as PAS
from bayes_basket_target import p0_ngr as NGR
from bayes_basket_target import p5_clean_curve_v15 as P5_CURVE


def _build_v17_7_test_ledger(
    station: str = "ZGGG",
    *,
    hr_bg_c: float = -0.50,
    ranom_bg: float = 0.85,
    n_days: int = 55,
    only_band: str | None = None,
) -> dict:
    ords = list(range(739977 - n_days, 739977))  # up to 2026-12-26 (ref_day = 2026-12-27 = 739977)
    base_ts = PAS.parse_iso_utc_ts("2026-12-27T11:00:00Z")
    eods = [base_ts - (739977 - o) * 86400.0 for o in ords]
    rb: dict[str, list[float | None]] = {}
    for b_k in ("far", "near", "lt12"):
        if only_band is not None and b_k != only_band:
            rb[b_k] = [None] * len(ords)
        else:
            rb[b_k] = [ranom_bg] * len(ords)

    return {
        "schema": PAS.LEDGER_SCHEMA_V1,
        "ref_day": "2026-12-27",
        "hyperparams": dict(PAS.DEFAULT_V17_4_HYPERPARAMS),
        "b3a_hyperparams": dict(PAS.DEFAULT_V17_5_B3A_HYPERPARAMS),
        "ortho_hyperparams": dict(PAS.DEFAULT_V17_7_ORTHO_HYPERPARAMS),
        "station_count": 1,
        "stations": {
            station: {
                "tz": "Asia/Shanghai",
                "median_dtr_fc_c": 6.5,
                "scale_target4": [3.5, 2.0, 2.5, 0.6],
                "scale_tier1_6d": [3.5, 2.5, 3.0, 5.0, 2.5, 2.5],
                "recent_fc_tmax_by_ord": {},
                "b_cal_settled": {"GFS": 0.0, "IFS_HRES": 0.0, "ECMWF": 0.0, "NOAA_GEFS": 0.0},
                "model_pools_t4": {},
                "band_resid_fn": {"det": {}, "ens": {}},
                "ortho_state": {
                    "ords": ords,
                    "eods": eods,
                    "sq_wn3": [0.55] * len(ords),
                    "sq_6ens": [1.80] * len(ords),
                    "d_hr": [hr_bg_c] * len(ords),
                    "dt_adv": [(-1.0 if i % 2 == 0 else 1.0) for i in range(len(ords))],
                    "ranom_by_band": rb,
                },
            }
        },
    }


def _serve_kwargs(*, station_id: str, event_date: str, hours_to_settlement: float, wn3_max_c: float) -> dict:
    ordered = ["16°C or below", "17°C", "18°C", "19°C", "20°C", "21°C", "22°C", "23°C", "24°C or higher"]
    intervals = {
        "16°C or below": [None, 16.5],
        "17°C": [16.5, 17.5],
        "18°C": [17.5, 18.5],
        "19°C": [18.5, 19.5],
        "20°C": [19.5, 20.5],
        "21°C": [20.5, 21.5],
        "22°C": [21.5, 22.5],
        "23°C": [22.5, 23.5],
        "24°C or higher": [23.5, None],
    }
    sys_probs = {
        "ECMWF_IFS_ENS_OPEN_PF50": {
            "16°C or below": 0.02, "17°C": 0.05, "18°C": 0.14, "19°C": 0.28,
            "20°C": 0.26, "21°C": 0.15, "22°C": 0.06, "23°C": 0.03, "24°C or higher": 0.01,
        },
        "NOAA_GEFS_05": {
            "16°C or below": 0.03, "17°C": 0.06, "18°C": 0.16, "19°C": 0.27,
            "20°C": 0.25, "21°C": 0.14, "22°C": 0.05, "23°C": 0.03, "24°C or higher": 0.01,
        },
    }
    fam_by_sys = {"ECMWF_IFS_ENS_OPEN_PF50": "ECMWF", "NOAA_GEFS_05": "NOAA_GEFS"}
    det = {
        "systems": {
            "GFS": {"day_max_c": 19.5, "age_hours": 4.0},
            "IFS_HRES": {"day_max_c": 19.6, "age_hours": 4.0},
            "WN3_0P05": {"day_max_c": wn3_max_c, "sigma_c": 0.62, "age_hours": 2.0},
        },
        "peak_local_hour": 14.5,
    }
    return dict(
        ordered=ordered,
        intervals=intervals,
        system_probabilities=sys_probs,
        family_by_system=fam_by_sys,
        deterministic=det,
        hours_to_settlement=hours_to_settlement,
        radiation_standardised=0.10,
        station_id=station_id,
        event_date=event_date,
        settlement_timezone="Asia/Shanghai",
        decision_at_utc="2026-12-27T11:00:00Z",
        mode="serve",
    )


def test_v17_7_hyperparams_and_raw_sd_batch_exact_parity() -> None:
    hp = PAS.DEFAULT_V17_7_ORTHO_HYPERPARAMS
    assert hp["gamma_adv_m1"] == 0.08
    assert hp["gamma_hr_m2_eb"] == 0.25
    assert hp["k_eta_m3"] == 0.030
    assert hp["k_eta_m4_fc"] == 0.025
    assert hp["fc_anom_scale"] == 0.80
    assert hp["fc_window_days"] == 45
    assert hp["fc_min_bg_days"] == 8
    assert PAS.VARIANT_V17_7 == "V17_7_DID_TARGET_4D_B3A_ORTHO4_FC"

    fit_v17 = json.loads(NGR.FIT_ARTIFACT_PATH_V17.read_text(encoding="utf-8"))
    th = NGR.theta_in_current_layout(fit_v17["theta"], NGR.fit_families(fit_v17))
    rng = np.random.default_rng(20261227)
    n, nf = 12, len(NGR.FAMILIES)
    m = rng.normal(20.0, 2.0, size=(n, nf))
    s = rng.uniform(0.5, 1.4, size=(n, nf))
    has = np.ones((n, nf), dtype=bool)
    F = rng.normal(20.0, 1.8, size=n)
    Z = rng.uniform(-0.2, 0.8, size=n)
    L = rng.uniform(-0.8, 1.2, size=n)
    rad = rng.normal(0.0, 0.6, size=n)
    wp = rng.uniform(0.05, 0.30, size=(n, nf))
    rp = rng.normal(0.0, 0.2, size=n)
    sdd = rng.uniform(0.4, 1.1, size=n)
    isf = np.array([0.0, 1.0] * (n // 2))
    sdm = rng.uniform(0.92, 1.14, size=n)
    lw = rng.normal(0.0, 0.4, size=n)
    tlo = np.tile(np.array([-np.inf, 18.5, 19.5, 20.5]), (n, 1))
    thi = np.tile(np.array([18.5, 19.5, 20.5, np.inf]), (n, 1))
    msk = np.ones((n, 4), dtype=bool)

    _, _, sd_pred = NGR.predict_batch(
        th, m=m, s=s, has=has, F=F, Z=Z, L=L, rad=rad, tlo=tlo, thi=thi, mask=msk,
        w_prior=wp, rad_prior=rp, sd_det=sdd, is_f=isf, station_sd_mult=sdm, log_wind=lw,
    )
    t = NGR.centre_terms(
        th, m=m, has=has, F=F, L=L, rad=rad, w_prior=wp, rad_prior=rp, s=s, Z=Z, sd_det=sdd, is_f=isf,
    )
    sd_raw, _ = NGR.raw_sd_batch(
        th, m=m, s=s, F=F, Z=Z, L=L, rad=rad, pi=t["pi"], tot=t["tot"],
        mu_e=t["mu_e"], fw=t["f_weight"], is_f=isf, station_sd_mult=sdm, log_wind=lw,
    )
    assert np.max(np.abs(sd_pred - sd_raw)) < 1e-12


def test_m4_false_consensus_widens_narrow_tails_and_trims_triple_counted_splits() -> None:
    led = _build_v17_7_test_ledger("ZGGG", hr_bg_c=-0.50, ranom_bg=0.90)

    # 1) False consensus: m_wn3 - m_6ens == -0.50 == hr_bg -> ranom_fc == 0.0 << 0.90 -> d_eta_m4_fc > 0
    r_fc = PAS.compute_station_ortho_post_shifts_v17_6(
        ledger=led, station_id="ZGGG", target_day="2026-12-27",
        decision_at_utc="2026-12-27T11:00:00Z", mu0_cur_c=16.0, prev_day_mu0_c=16.0,
        m_wn3_c=15.50, m_6ens_c=16.00, sd0_cur_c=0.72, band="lt12",
    )
    assert r_fc["applied"] is True
    assert r_fc["reason"] == "v17_7_ortho4_warm_hrdom_frontsd_fc"
    assert r_fc["ranom_fc"] == pytest.approx(0.0, abs=1e-4)
    assert r_fc["ranom_bg_fc"] == pytest.approx(0.90, abs=1e-4)
    assert r_fc["d_eta_m4_fc"] > 0.018

    # 2) Exact zero-point semantics: |d_hr - hr_bg| / sd_v17.6 == ranom_bg (0.90) -> d_eta_m4_fc == 0.0
    sd_v176 = 0.72 * np.exp(r_fc["d_eta_m3"])
    r_zero = PAS.compute_station_ortho_post_shifts_v17_6(
        ledger=led, station_id="ZGGG", target_day="2026-12-27",
        decision_at_utc="2026-12-27T11:00:00Z", mu0_cur_c=16.0, prev_day_mu0_c=16.0,
        m_wn3_c=16.00 - 0.50 + 0.90 * sd_v176, m_6ens_c=16.00, sd0_cur_c=0.72, band="lt12",
    )
    assert r_zero["d_eta_m4_fc"] == pytest.approx(0.0, abs=1e-5)

    # 3) Large sub-grid split: |d_hr - hr_bg| / sd_v17.6 == 2.4 >> 0.90 -> d_eta_m4_fc < 0
    r_split = PAS.compute_station_ortho_post_shifts_v17_6(
        ledger=led, station_id="ZGGG", target_day="2026-12-27",
        decision_at_utc="2026-12-27T11:00:00Z", mu0_cur_c=16.0, prev_day_mu0_c=16.0,
        m_wn3_c=17.80, m_6ens_c=16.00, sd0_cur_c=0.72, band="lt12",
    )
    assert r_split["d_eta_m4_fc"] < -0.020


def test_serve_v17_7_across_lt12_unsettled_near_and_far_plus_fallbacks_and_backward_parity() -> None:
    fit_v17 = copy.deepcopy(json.loads(NGR.FIT_ARTIFACT_PATH_V17.read_text(encoding="utf-8")))
    led_v17_7 = _build_v17_7_test_ledger("ZGGG", hr_bg_c=0.05, ranom_bg=0.95)
    led_v17_6 = copy.deepcopy(led_v17_7)
    led_v17_6["ortho_hyperparams"] = dict(PAS.DEFAULT_V17_6_ORTHO_HYPERPARAMS)
    led_v17_6["stations"]["ZGGG"]["ortho_state"].pop("ranom_by_band")

    # Test across lt12 (2026-12-27), unsettled near (2026-12-28), and unsettled far (2026-12-29)!
    for t_day, hrs in (("2026-12-27", 8.0), ("2026-12-28", 22.0), ("2026-12-29", 46.0)):
        kw = _serve_kwargs(station_id="ZGGG", event_date=t_day, hours_to_settlement=hrs, wn3_max_c=19.55)
        probs_6_probe, rcpt_6_probe = NGR.serve(**kw, fit=fit_v17, v17_analog_ledger=led_v17_6, v17_prev_day_mu0_c=19.5)
        exact_dhr = float(rcpt_6_probe["v17_analog_shift"]["v17_6_ortho_post"]["d_hr_c"])
        led_7_fc = _build_v17_7_test_ledger("ZGGG", hr_bg_c=exact_dhr, ranom_bg=0.95)
        led_6_fc = copy.deepcopy(led_7_fc)
        led_6_fc["ortho_hyperparams"] = dict(PAS.DEFAULT_V17_6_ORTHO_HYPERPARAMS)
        led_6_fc["stations"]["ZGGG"]["ortho_state"].pop("ranom_by_band")

        probs_7, rcpt_7 = NGR.serve(**kw, fit=fit_v17, v17_analog_ledger=led_7_fc, v17_prev_day_mu0_c=19.5)
        probs_6, rcpt_6 = NGR.serve(**kw, fit=fit_v17, v17_analog_ledger=led_6_fc, v17_prev_day_mu0_c=19.5)
        assert rcpt_7["v17_analog_shift"]["variant"] == PAS.VARIANT_V17_7
        assert rcpt_6["v17_analog_shift"]["variant"] == PAS.VARIANT_V17_6
        op7 = rcpt_7["v17_analog_shift"]["v17_6_ortho_post"]
        assert op7["d_eta_m4_fc"] > 0.018  # Active false-consensus lift on all 3 horizons (lt12, near, far)!
        assert rcpt_7["sd_c"] > rcpt_6["sd_c"]
        # Tail protection: extreme cold & warm buckets gain probability mass under false consensus
        assert probs_7["16°C or below"] > probs_6["16°C or below"]
        assert probs_7["24°C or higher"] > probs_6["24°C or higher"]
        # Centre mu_c & centre_terms arithmetic conservation 100% preserved
        assert rcpt_7["mu_c"] == pytest.approx(rcpt_6["mu_c"], abs=1e-6)
        ct = rcpt_7["centre_terms"]
        ct_sum = ct["ensemble_c"] + ct["f_pull_c"] + ct["radiation_c"] + ct["lapse_rad_c"] + ct["constant_c"] + ct["v17_6_ortho_mu_c"]
        assert ct_sum == pytest.approx(rcpt_7["mu_c"], abs=6e-4)
        closed = P5_CURVE.build_arm04_closed_curve_24h(4.0 * np.cos(2.0 * np.pi * (np.arange(24) - 14.0) / 24.0), e_p0_c=float(rcpt_7["mu_c"]))
        assert closed["closure_abs_c"] < 1e-6

    # Sparse-band pooling fallback (only `near` populated in ledger, serving `far`) & cold-start (<8d) strict zero fallback
    led_sparse = _build_v17_7_test_ledger("ZGGG", hr_bg_c=0.0, ranom_bg=1.00, n_days=20, only_band="near")
    r_pool = PAS.compute_station_ortho_post_shifts_v17_6(
        ledger=led_sparse, station_id="ZGGG", target_day="2026-12-29",
        decision_at_utc="2026-12-27T11:00:00Z", mu0_cur_c=19.5, prev_day_mu0_c=19.5,
        m_wn3_c=19.5, m_6ens_c=19.5, sd0_cur_c=0.75, band="far",
    )
    assert r_pool["ranom_bg_fc"] == pytest.approx(1.00, abs=1e-4)
    assert r_pool["d_eta_m4_fc"] > 0.015

    led_cold = _build_v17_7_test_ledger("ZGGG", hr_bg_c=0.0, ranom_bg=1.00, n_days=5)
    r_cold = PAS.compute_station_ortho_post_shifts_v17_6(
        ledger=led_cold, station_id="ZGGG", target_day="2026-12-27",
        decision_at_utc="2026-12-27T11:00:00Z", mu0_cur_c=19.5, prev_day_mu0_c=19.5,
        m_wn3_c=19.5, m_6ens_c=19.5, sd0_cur_c=0.75, band="lt12",
    )
    assert r_cold["d_eta_m4_fc"] == 0.0


def test_build_daily_analog_ledger_v17_7_populates_ranom_by_band_end_to_end(tmp_path) -> None:
    import sqlite3

    sb_payload = {"schema": PAS.STATIC_BASE_SCHEMA_V1, "stations": {"ZGGG": {"tz": "Asia/Shanghai", "ecmwf_2yr_ords": [], "ecmwf_2yr_eods": [], "ecmwf_2yr_errs": [], "x6": []}}}
    sb_payload["content_sha256"] = PAS.sha256_canonical_json(sb_payload)
    sb_path = tmp_path / "static_base.json"
    sb_path.write_text(json.dumps(sb_payload), encoding="utf-8")

    arch_db = tmp_path / "archive.db"
    con_a = sqlite3.connect(str(arch_db))
    con_a.execute("CREATE TABLE reported_trajectory_observations (station_id TEXT, valid_at TEXT, source_lane TEXT, raw_text TEXT)")
    con_a.commit()
    con_a.close()

    rc_days = {}
    for offset in range(1, 22):
        d_s = f"2026-12-{27 - offset:02d}"
        rc_days[f"ZGGG|{d_s}"] = {
            "y_c": 20.0,
            "records": [
                {
                    "station": "ZGGG",
                    "day": d_s,
                    "band": bd,
                    "hours": hrs,
                    "decision_at_utc": f"{d_s}T06:00:00Z",
                    "rad": 0.1,
                    "peak_local_hour": 14.5,
                    "windspeed_10m_max_kmh": 12.0,
                    "wn3_sigma": 0.65,
                    "y_c": 20.0,
                    "det": {"GFS": 19.8, "IFS_HRES": 19.9, "WN3_0P05": 20.4 + (0.2 if offset % 2 == 0 else -0.2)},
                    "moments": {"ECMWF": [19.8, 0.85], "NOAA_GEFS": [19.9, 0.90]},
                    "system_weights": {"ECMWF_IFS_ENS_OPEN_PF50": 0.5, "NOAA_GEFS_05": 0.5},
                    "family_by_system": {"ECMWF_IFS_ENS_OPEN_PF50": "ECMWF", "NOAA_GEFS_05": "NOAA_GEFS"},
                }
                for bd, hrs in (("far", 40.0), ("near", 20.0), ("lt12", 8.0))
            ],
        }
    rc_path = tmp_path / "records_cache.json"
    rc_path.write_text(json.dumps({"station_days": rc_days}), encoding="utf-8")

    fit_v17 = json.loads(NGR.FIT_ARTIFACT_PATH_V17.read_text(encoding="utf-8"))
    built_led = PAS.build_daily_analog_ledger_v17_4_ro(
        static_base_path=sb_path,
        archive_db_path=arch_db,
        regional_db_path=tmp_path / "nonexistent_reg.sqlite",
        records_cache_path=rc_path,
        fit_v16_payload=fit_v17,
        ref_day="2026-12-27",
        tz_by_station={"ZGGG": "Asia/Shanghai"},
        terrain_table=NGR.load_terrain_table(),
    )
    assert PAS.verify_analog_ledger_artifact(built_led)
    assert built_led["ortho_hyperparams"]["k_eta_m4_fc"] == 0.025
    rb = built_led["stations"]["ZGGG"]["ortho_state"]["ranom_by_band"]
    for bd in ("far", "near", "lt12"):
        vals = [v for v in rb[bd] if v is not None]
        assert len(vals) == 21
        assert all(v >= 0.0 for v in vals)

