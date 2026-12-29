"""Production regression test suite for P0 v17.6 (V17_6_DID_TARGET_4D_B3A_ORTHO3).

Verifies:
  1) Locked Pre-Dec plateau center C3 hyperparameters (`gamma_adv_m1=0.08, gamma_hr_m2_eb=0.25, k_eta_m3=0.030`).
  2) Live Hot-SSOT `mu0(d - 1)` Anti-Pitfall Guarantee:
     - Queries committed `+stage='P0'` envelopes (`decision_at_utc <= as_of_utc`) directly from hot SSOT
       with ZERO `< ref_day` truth requirement, so unsettled tomorrow (`near`) and day-after-tomorrow (`far`)
       never degenerate to `0.0`.
     - Reads non-recursive `mu_base_v17_5_c` (with seamless fallback to `mu_c` on pre-v17.6 envelopes)
       and strictly blocks future envelopes (`decision_at_utc > as_of_utc`).
  3) Continuous dimensionless `M2_EB` precision dominance valve `g_hr in [0, 1]` with strict settled
     EOD cutoff (`eods <= dec_ts`) and smooth shutdown when `6Ens` outperforms `WN3`.
  4) Dedicated sided-radiation basin protection (`ZUUU` untouched), 100% `centre_terms -> mu_c`
     arithmetic conservation, Arm-04 24h curve closure (< 1e-6), and bit-exact backward parity
     on legacy v17.4 / v17.5 ledgers (`max|dP0| == 0.0`).
"""
from __future__ import annotations

import copy
import json
import sqlite3

import numpy as np
import pytest

from bayes_basket_target import p0_analog_shift as PAS
from bayes_basket_target import p0_ngr as NGR
from bayes_basket_target import p5_clean_curve_v15 as P5_CURVE


def _build_v17_6_test_ledger(station: str = "ZGGG", *, sq_w: float = 0.45, sq_6: float = 3.20) -> dict:
    ords = list(range(739910, 739975))
    # EODs strictly settled up to ord 739973 (<= 2026-12-26T23:59:59Z); ord 739974 unsettled far in future
    base_ts = PAS.parse_iso_utc_ts("2026-12-27T11:00:00Z")
    eods = [
        (base_ts - (739975 - o) * 86400.0) if o <= 739973 else (base_ts + 90000.0)
        for o in ords
    ]
    # Poison unsettled last row (ord 739974) with huge sq_wn3=999 to verify EOD guard blocks it!
    sq_w_list = [sq_w if o <= 739973 else 999.0 for o in ords]
    sq_6_list = [sq_6 if o <= 739973 else 0.01 for o in ords]
    dt_adv_list = [(-1.0 if i % 2 == 0 else 1.0) for i in range(len(ords))]
    d_hr_list = [0.10] * len(ords)

    return {
        "schema": PAS.LEDGER_SCHEMA_V1,
        "ref_day": "2026-12-27",
        "hyperparams": dict(PAS.DEFAULT_V17_4_HYPERPARAMS),
        "b3a_hyperparams": dict(PAS.DEFAULT_V17_5_B3A_HYPERPARAMS),
        "ortho_hyperparams": dict(PAS.DEFAULT_V17_6_ORTHO_HYPERPARAMS),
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
                    "sq_wn3": sq_w_list,
                    "sq_6ens": sq_6_list,
                    "d_hr": d_hr_list,
                    "dt_adv": dt_adv_list,
                },
            }
        },
    }


def _serve_kwargs(*, station_id: str, event_date: str, hours_to_settlement: float, wn3_max_c: float = 20.6) -> dict:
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
            "WN3_0P05": {"day_max_c": wn3_max_c, "sigma_c": 0.65, "age_hours": 2.0},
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
        radiation_standardised=0.15,
        station_id=station_id,
        event_date=event_date,
        settlement_timezone="Asia/Shanghai",
        decision_at_utc="2026-12-27T11:00:00Z",
        mode="serve",
    )


def test_v17_6_hyperparams_locked_to_c3_plateau_center() -> None:
    hp = PAS.DEFAULT_V17_6_ORTHO_HYPERPARAMS
    assert hp["gamma_adv_m1"] == 0.08
    assert hp["gamma_hr_m2_eb"] == 0.25
    assert hp["k_eta_m3"] == 0.030
    assert PAS.VARIANT_V17_6 == "V17_6_DID_TARGET_4D_B3A_ORTHO3"


def test_live_ssot_prev_day_mu0_unsettled_near_and_far_non_degeneration_and_no_recursion() -> None:
    """Critical anti-pitfall test: unsettled today (for `near` tomorrow) and unsettled tomorrow (for `far` D+2)
    must resolve `mu0(d - 1)` from hot SSOT committed P0 envelopes (`decision_at_utc <= as_of_utc`) using
    non-recursive `mu_base_v17_5_c` (or fallback `mu_c`), never degenerating to `0.0` and never leaking future commits.
    """
    con = sqlite3.connect(":memory:")
    con.execute(
        """
        CREATE TABLE basket_probability_envelope (
            station_id TEXT,
            event_date TEXT,
            state TEXT,
            stage TEXT,
            decision_at_utc TEXT,
            lineage_json TEXT
        )
        """
    )
    con.execute(
        "CREATE INDEX basket_probability_envelope_asof_idx ON basket_probability_envelope(station_id, event_date, state, decision_at_utc)"
    )
    # 1) Unsettled today (2026-12-27):
    #    - 10:00Z committed v17.6 envelope with mu_base_v17_5_c=15.00, shifted mu_c=15.35 (must read 15.00!)
    #    - 14:00Z FUTURE committed envelope with mu_base_v17_5_c=29.00 (must NOT leak at 11:00Z!)
    con.execute(
        "INSERT INTO basket_probability_envelope VALUES (?, ?, 'COMMITTED', 'P0', ?, ?)",
        ("ZGGG", "2026-12-27", "2026-12-27T10:00:00Z", json.dumps({"p0_ngr_json": json.dumps({"mu_base_v17_5_c": 15.00, "mu_c": 15.35})})),
    )
    con.execute(
        "INSERT INTO basket_probability_envelope VALUES (?, ?, 'COMMITTED', 'P0', ?, ?)",
        ("ZGGG", "2026-12-27", "2026-12-27T14:00:00Z", json.dumps({"p0_ngr_json": json.dumps({"mu_base_v17_5_c": 29.00, "mu_c": 29.00})})),
    )
    # 2) Unsettled tomorrow (2026-12-28): pre-v17.6 envelope (no mu_base_v17_5_c, only mu_c=16.20)
    con.execute(
        "INSERT INTO basket_probability_envelope VALUES (?, ?, 'COMMITTED', 'P0', ?, ?)",
        ("ZGGG", "2026-12-28", "2026-12-27T10:05:00Z", json.dumps({"p0_ngr_json": json.dumps({"mu_c": 16.20})})),
    )

    fit_v17 = copy.deepcopy(json.loads(NGR.FIT_ARTIFACT_PATH_V17.read_text(encoding="utf-8")))
    led = _build_v17_6_test_ledger("ZGGG", sq_w=0.45, sq_6=3.20)

    # Test A: `near` tomorrow (2026-12-28, unsettled prev_day 2026-12-27 absent from ledger!)
    kw_near = _serve_kwargs(station_id="ZGGG", event_date="2026-12-28", hours_to_settlement=22.0, wn3_max_c=21.0)
    probs_near, rcpt_near = NGR.serve(**kw_near, fit=fit_v17, v17_analog_ledger=led, v17_dtr_fc_c=6.5, ssot_conn=con)
    v17_n = rcpt_near["v17_analog_shift"]
    op_n = v17_n["v17_6_ortho_post"]
    assert v17_n["variant"] == PAS.VARIANT_V17_6
    assert op_n["applied"] is True
    assert op_n["prev_day_source"] == "ssot_live_conn"
    # Must read non-recursive mu_base_v17_5_c=15.00 (NOT 15.35, NOT future 29.00!)
    assert op_n["prev_day_mu0_c"] == pytest.approx(15.00, abs=1e-4)
    assert op_n["dt_adv_c"] == pytest.approx(rcpt_near["mu_base_v17_5_c"] - 15.00, abs=1e-3)
    assert op_n["d_mu_adv_c"] > 0.02  # Strong warm surge (+5C) produces positive M1 lag compensation
    assert op_n["d_mu_hr_c"] > 0.02   # WN3 warmer than 6Ens with high WN3 skill produces positive M2_EB pull
    assert op_n["d_eta"] > 0.005      # Large |dt_adv| produces positive M3 frontal volatility widening
    assert abs(sum(probs_near.values()) - 1.0) < 1e-9

    # Test B: `far` day-after-tomorrow (2026-12-29, unsettled prev_day 2026-12-28 pre-v17.6 mu_c=16.20 fallback!)
    kw_far = _serve_kwargs(station_id="ZGGG", event_date="2026-12-29", hours_to_settlement=46.0, wn3_max_c=21.0)
    probs_far, rcpt_far = NGR.serve(**kw_far, fit=fit_v17, v17_analog_ledger=led, v17_dtr_fc_c=6.5, ssot_conn=con)
    op_f = rcpt_far["v17_analog_shift"]["v17_6_ortho_post"]
    assert op_f["applied"] is True
    assert op_f["prev_day_mu0_c"] == pytest.approx(16.20, abs=1e-4)
    assert op_f["dt_adv_c"] is not None and op_f["dt_adv_c"] > 2.0
    assert op_f["d_mu_adv_c"] > 0.01

    # Test C: 100% centre_terms arithmetic conservation -> mu_c & Arm-04 closure
    ct = rcpt_near["centre_terms"]
    ct_sum = (
        ct["ensemble_c"]
        + ct["f_pull_c"]
        + ct["radiation_c"]
        + ct["lapse_rad_c"]
        + ct["constant_c"]
        + ct["v17_6_ortho_mu_c"]
    )
    assert ct_sum == pytest.approx(rcpt_near["mu_c"], abs=6e-4)
    hrs = np.arange(24, dtype=float)
    shape = 4.5 * np.cos(2.0 * np.pi * (hrs - 14.0) / 24.0)
    closed = P5_CURVE.build_arm04_closed_curve_24h(shape, e_p0_c=float(rcpt_near["mu_c"]))
    assert closed["closure_abs_c"] < 1e-6
    con.close()


def test_m2_eb_skill_dominance_valve_shuts_when_6ens_outperforms_wn3() -> None:
    # Case 1: WN3 dominates (sq_w=0.40 vs sq_6=3.60) & poison unsettled row (999.0) blocked -> high g_hr > 0.60
    led_wn3_dom = _build_v17_6_test_ledger("ZGGG", sq_w=0.40, sq_6=3.60)
    r_dom = PAS.compute_station_ortho_post_shifts_v17_6(
        ledger=led_wn3_dom, station_id="ZGGG", target_day="2026-12-28",
        decision_at_utc="2026-12-27T11:00:00Z", mu0_cur_c=20.0, prev_day_mu0_c=20.0,
        m_wn3_c=21.2, m_6ens_c=19.2,
    )
    assert r_dom["applied"] is True
    assert r_dom["g_hr_dom"] > 0.55
    assert r_dom["d_mu_hr_c"] > 0.08

    # Case 2: 6Ens outperforms WN3 (sq_w=2.80 > sq_6=1.20, e.g. SH summer transition) -> raw_dom == 0.0, shrunk strongly down!
    led_6ens_dom = _build_v17_6_test_ledger("SAEZ", sq_w=2.80, sq_6=1.20)
    r_sub = PAS.compute_station_ortho_post_shifts_v17_6(
        ledger=led_6ens_dom, station_id="SAEZ", target_day="2026-12-28",
        decision_at_utc="2026-12-27T11:00:00Z", mu0_cur_c=28.0, prev_day_mu0_c=28.0,
        m_wn3_c=29.2, m_6ens_c=27.2,
    )
    assert r_sub["g_hr_dom"] < 0.13
    assert r_sub["d_mu_hr_c"] < 0.30 * r_dom["d_mu_hr_c"]


def test_dedicated_basin_zuuu_protected_and_legacy_v17_5_bit_exact() -> None:
    fit_v17 = copy.deepcopy(json.loads(NGR.FIT_ARTIFACT_PATH_V17.read_text(encoding="utf-8")))
    # 1) Dedicated station ZUUU gets 0.0 ortho post shift so sided radiation closure is 100% untouched
    led_zuuu = _build_v17_6_test_ledger("ZUUU", sq_w=0.40, sq_6=3.00)
    kw_z = _serve_kwargs(station_id="ZUUU", event_date="2026-12-28", hours_to_settlement=18.0, wn3_max_c=14.0)
    _, rcpt_z = NGR.serve(**kw_z, fit=fit_v17, v17_analog_ledger=led_zuuu, v17_prev_day_mu0_c=8.0)
    assert rcpt_z["v17_analog_shift"]["v17_6_ortho_post"]["applied"] is False
    assert rcpt_z["v17_analog_shift"]["v17_6_ortho_post"]["reason"] == "dedicated_sided_rad_station_protected"
    assert "v17_6_ortho_mu_c" not in rcpt_z["centre_terms"]

    # 2) Legacy v17.5 ledger (without ortho_hyperparams) serves bit-for-bit identically (0.0 drift)
    led_v17_5 = _build_v17_6_test_ledger("ZGGG")
    led_v17_5.pop("ortho_hyperparams")
    led_v17_5["stations"]["ZGGG"].pop("ortho_state")
    kw_g = _serve_kwargs(station_id="ZGGG", event_date="2026-12-28", hours_to_settlement=18.0)
    p_a, r_a = NGR.serve(**kw_g, fit=fit_v17, v17_analog_ledger=led_v17_5, v17_prev_day_mu0_c=12.0)
    p_b, _ = NGR.serve(**kw_g, fit=fit_v17, v17_analog_ledger=led_v17_5, v17_prev_day_mu0_c=None)
    assert r_a["v17_analog_shift"]["variant"] == PAS.VARIANT_V17_5
    assert max(abs(p_a[k] - p_b[k]) for k in kw_g["ordered"]) == 0.0


def test_target4d_and_tier1_dt_adv_live_ssot_prev_fc_tmax_non_degeneration_and_whitebox_closure(monkeypatch) -> None:
    """Locks fix for `4D·dT_adv 0%` on unsettled `near` / `far` & cross-timezone `lt12` serves:
      - Even when `recent_fc_tmax_by_ord == {}` (unsettled yesterday/today absent from closed-day ledger),
        `TARGET_4D[2] = dT_adv` and `TIER1_6D` (`dT_adv` + cross-day `DD_safe`) resolve strictly causal
        `decision_at_utc <= as_of_utc` raw pre-shift `fc_tmax_c` from hot SSOT committed P0 envelopes.
      - Blocks future commits (`decision_at_utc > as_of_utc`), avoids recursive `mu_c` feedback,
        blocks unsettled `eod(d-1) > dec_ts` static ledger entries under `strict_as_of=True`,
        and preserves 100% `station_day_board` whitebox Tier-1 anchor parity.
    """
    from bayes_basket_target import station_day_board as SDB

    con = sqlite3.connect(":memory:")
    con.execute(
        """
        CREATE TABLE basket_probability_envelope (
            station_id TEXT,
            event_date TEXT,
            state TEXT,
            stage TEXT,
            decision_at_utc TEXT,
            lineage_json TEXT
        )
        """
    )
    con.execute(
        "CREATE INDEX basket_probability_envelope_asof_idx ON basket_probability_envelope(station_id, event_date, state, decision_at_utc)"
    )
    # Unsettled today 2026-12-27 (decision local day): raw pre-shift fc_tmax = 14.50C (while post-shift mu_c = 15.90C)
    rc_today = {
        "mu_base_v17_5_c": 14.80,
        "mu_c": 15.90,
        "deterministic": {"GFS": {"day_max_c": 14.40}, "IFS_HRES": {"day_max_c": 14.60}},
        "family_moments": {"ECMWF": [14.50, 0.80], "NOAA_GEFS": [14.50, 0.90]},
        "v17_analog_shift": {"target4_vec": [14.50, 6.0, 0.0, 0.50], "fc_tmax_c": 14.50},
    }
    con.execute(
        "INSERT INTO basket_probability_envelope VALUES (?, ?, 'COMMITTED', 'P0', ?, ?)",
        ("ZGGG", "2026-12-27", "2026-12-27T10:00:00Z", json.dumps({"p0_ngr_json": json.dumps(rc_today)})),
    )
    # Future poison at 14:00Z (> 11:00Z as_of_utc): must NOT leak!
    rc_today_poison = copy.deepcopy(rc_today)
    rc_today_poison["deterministic"] = {"GFS": {"day_max_c": 45.0}, "IFS_HRES": {"day_max_c": 45.0}}
    rc_today_poison["family_moments"] = {"ECMWF": [45.0, 0.80], "NOAA_GEFS": [45.0, 0.90]}
    con.execute(
        "INSERT INTO basket_probability_envelope VALUES (?, ?, 'COMMITTED', 'P0', ?, ?)",
        ("ZGGG", "2026-12-27", "2026-12-27T14:00:00Z", json.dumps({"p0_ngr_json": json.dumps(rc_today_poison)})),
    )
    # Unsettled tomorrow 2026-12-28 (for `far` 2026-12-29): raw pre-shift fc_tmax = 16.00C
    rc_tmr = {
        "mu_base_v17_5_c": 16.10,
        "mu_c": 16.80,
        "v17_analog_shift": {"target4_vec": [16.00, 6.2, 1.50, 0.55]},
    }
    con.execute(
        "INSERT INTO basket_probability_envelope VALUES (?, ?, 'COMMITTED', 'P0', ?, ?)",
        ("ZGGG", "2026-12-28", "2026-12-27T10:05:00Z", json.dumps({"p0_ngr_json": json.dumps(rc_tmr)})),
    )

    fit_v17 = copy.deepcopy(json.loads(NGR.FIT_ARTIFACT_PATH_V17.read_text(encoding="utf-8")))
    led = _build_v17_6_test_ledger("ZGGG", sq_w=0.45, sq_6=3.20)
    ords_t1 = [739550 + i * 4 for i in range(30)]
    eods_t1 = [1730000000.0 + i * 4 * 86400.0 for i in range(30)]
    led["stations"]["ZGGG"]["tier1_ecmwf_2yr_6d"] = {
        "ords": ords_t1,
        "eods": eods_t1,
        "errs": [-0.8 if i < 15 else 0.7 for i in range(30)],
        "x6": [[20.0, 4.0, 5.5, 1015.0, 1.0, 2.0] if i < 15 else [10.0, -4.0, 12.0, 1025.0, -2.0, -4.0] for i in range(30)],
    }
    air_obs = {"td_c": 9.0, "slp_hpa": 1015.5, "u_wind_mps": 1.1, "v_wind_mps": 1.9, "valid_at_utc": "2026-12-27T10:30:00Z"}

    # 1) `near` tomorrow (2026-12-28) with empty `recent_fc_tmax_by_ord`: TARGET_4D dT_adv must be nonzero!
    kw_near = _serve_kwargs(station_id="ZGGG", event_date="2026-12-28", hours_to_settlement=22.0, wn3_max_c=20.6)
    _, rcpt_near = NGR.serve(**kw_near, fit=fit_v17, v17_analog_ledger=led, v17_dtr_fc_c=6.5, v17_airmass_obs=air_obs, ssot_conn=con)
    v17_n = rcpt_near["v17_analog_shift"]
    assert v17_n["prev_fc_source"] == "ssot_live_conn"
    assert v17_n["prev_fc_tmax_c"] == pytest.approx(14.50, abs=1e-4)  # NOT recursive mu_c=15.90, NOT future 45.0!
    assert v17_n["target4_vec"][2] == pytest.approx(v17_n["fc_tmax_c"] - 14.50, abs=2e-3)
    assert abs(v17_n["target4_vec"][2]) > 4.0

    # 2) `far` day-after-tomorrow (2026-12-29): dT_adv uses 2026-12-28 (16.00C), DD_safe uses decision local day 2026-12-27 (14.50C - 9.0C = 5.50C)!
    kw_far = _serve_kwargs(station_id="ZGGG", event_date="2026-12-29", hours_to_settlement=46.0, wn3_max_c=20.6)
    _, rcpt_far = NGR.serve(**kw_far, fit=fit_v17, v17_analog_ledger=led, v17_dtr_fc_c=6.5, v17_airmass_obs=air_obs, ssot_conn=con)
    v17_f = rcpt_far["v17_analog_shift"]
    assert v17_f["prev_fc_tmax_c"] == pytest.approx(16.00, abs=1e-4)
    assert v17_f["target4_vec"][2] == pytest.approx(v17_f["fc_tmax_c"] - 16.00, abs=2e-3)
    assert v17_f["tier1_detail"]["dd_safe_c"] == pytest.approx(14.50 - 9.0, abs=1e-2)

    # 3) Station board whitebox reconstructs identical Tier-1 DiD anchor from receipt
    monkeypatch.setattr(NGR, "load_fit_artifact", lambda path=None, pointer_path=None: fit_v17)
    monkeypatch.setattr(NGR, "load_v17_analog_ledger", lambda path=None: led)
    axis = [{"bucket": k, "ordinal": i, "centre_c": 16.0 + i} for i, k in enumerate(kw_near["ordered"])]
    brief = SDB._ngr_brief(
        {NGR.LINEAGE_KEY: json.dumps(rcpt_near), "system_family_ids_json": json.dumps(kw_near["family_by_system"])},
        axis, station="ZGGG", day="2026-12-28", decided_at_utc="2026-12-27T11:00:00Z",
    )
    assert brief["v17_whitebox"]["anc_did_c"] == pytest.approx(v17_n["anc_did_c"], abs=1e-4)

    # 4) Under `strict_as_of=True`, unsettled static ledger entry (`eod(2026-12-27) = 15:59:59Z > 11:00:00Z`) is blocked if no as-of SSOT exists
    led_unsettled = copy.deepcopy(led)
    led_unsettled["stations"]["ZGGG"]["recent_fc_tmax_by_ord"] = {str( PAS.date.fromisoformat("2026-12-27").toordinal() ): 33.0}
    sh_strict = PAS.compute_station_coarse_shifts_v17_4(
        ledger=led_unsettled,
        station_id="ZGGG",
        target_day="2026-12-28",
        decision_at_utc="2026-12-27T11:00:00Z",
        fc_tmax_c=19.5,
        dtr_fc_c=6.5,
        sigma_ens_fc_c=0.5,
        airmass_obs=None,
        ens_fams=("ECMWF",),
        det_prods=("GFS",),
        b_cal_by_model={"ECMWF": 0.0, "GFS": 0.0},
        strict_as_of=True,
    )
    assert sh_strict["prev_fc_tmax_c"] is None
    assert sh_strict["target4_vec"][2] == 0.0
    con.close()
