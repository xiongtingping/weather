#!/usr/bin/env python3
"""Contract tests for sealed p0_seb_bayes_v26 (GRAND_3_M3_C3_H2b, 0 extra DOF, dual-mode five-cluster ALL GREEN)."""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from scipy.special import expit

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.awc_meteorology import (
    decode_full_metar_16cat,
    decode_metar_physics,
    extract_seb_16cat_channels,
)
from bayes_basket_target.contracts import ContractError, P0_MOS_POSTERIOR_VERSION
from scripts import seb_bsm_board as board

ROOT = Path(__file__).resolve().parents[1]
V25_PATH = ROOT / "config/artifacts/p0_seb_bayes_v25.json"
V26_PATH = ROOT / "config/artifacts/p0_seb_bayes_v26.json"
MOS_CFG_PATH = ROOT / "config/trading/mos_bayes_production_v1.json"
SEB_CFG_PATH = ROOT / "config/trading/seb_bayes_p1_v1.json"
FOUR_GATE_PATH = ROOT / "docs/research/seb_bayes_p1_v26_20261217/four_gate_v26.json"
ARCHIVE_DB = Path("/Users/xiong/weather_hot/archive.db")


def _load_v26() -> dict:
    return seb_p1.validate_artifact(json.loads(V26_PATH.read_text(encoding="utf-8")))


def _load_v25() -> dict:
    return seb_p1.validate_artifact(json.loads(V25_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v26_dual_mode_monotonic_gates_and_production_pinning() -> None:
    v26 = _load_v26()
    assert v26["schema"] == seb_p1.ARTIFACT_SCHEMA_V26 == "seb_bayes_p1_artifact_v26"
    assert v26["posterior_version"] == seb_p1.POSTERIOR_VERSION_V26 == P0_MOS_POSTERIOR_VERSION == "p0_seb_bayes_v26"
    assert v26["retired_mean_slots"] == list(seb_p1.V26_RETIRED_MEAN_SLOTS)
    assert v26["retired_scale_slots"] == list(seb_p1.V26_RETIRED_SCALE_SLOTS)
    assert v26["retired_pool_slots"] == list(seb_p1.V26_RETIRED_POOL_SLOTS) == [3]

    # ZERO dual-mode Stage-A sign violations across BOTH FULL_SAT and METAR_ONLY_NO_SAT
    assert seb_p1.stage_a_dual_mode_sign_violations(v26) == []
    assert seb_p1.v22_mean_sign_violations(v26, dual_mode_v22=True) == []
    assert seb_p1.v22_scale_sign_violations(v26, modes=seb_p1.EVIDENCE_MODES) == []

    for mode_name in seb_p1.EVIDENCE_MODES:
        md = v26["modes"][mode_name]
        assert len(md["adv_mixture_params"]) == seb_p1.N_ADV_MIXTURE_PARAMS_V21 == 3
        assert md["mixture_params"][1] >= 0.0 and md["mixture_params"][3] >= 0.0
        assert md["adv_mixture_params"][1] >= 0.0 and 0.0 <= md["adv_mixture_params"][2] <= 3.0
        assert float(md["pooling_s3_global"][3]) == 0.0
        assert float(md["pooling_s3_global"][8]) >= 0.0
        fl_nu = float(md["physics_fleet"][48])
        assert len(md["physics_by_station_season"]) == 98  # all 49 stations x 2 seasons
        for key, vec in [("fleet", md["physics_fleet"])] + list(md["physics_by_station_season"].items()):
            assert len(vec) == 49
            assert float(vec[1]) >= 0.0, f"{mode_name}:{key}:a1<0"
            if mode_name == "METAR_ONLY_NO_SAT":
                assert float(vec[4 + 0]) == 0.0 and float(vec[4 + 1]) == 0.0
            for j in seb_p1.V26_RETIRED_MEAN_SLOTS:
                assert float(vec[4 + j]) == 0.0
            for k in seb_p1.V26_RETIRED_SCALE_SLOTS:
                assert float(vec[33 + k]) == 0.0
            assert float(vec[48]) == pytest.approx(fl_nu, abs=1e-9)

    mos_cfg = json.loads(MOS_CFG_PATH.read_text(encoding="utf-8"))
    assert mos_cfg["posterior_version"] == "p0_seb_bayes_v26"
    assert mos_cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v26.json"
    assert mos_cfg["seb_artifact_content_sha256"] == v26["content_sha256"]
    seb_cfg = json.loads(SEB_CFG_PATH.read_text(encoding="utf-8"))
    assert seb_cfg["posterior_version"] == "p0_seb_bayes_v26"
    assert seb_cfg["artifact_path"] == "config/artifacts/p0_seb_bayes_v26.json"
    assert seb_cfg["artifact_content_sha256"] == v26["content_sha256"]

    assert FOUR_GATE_PATH.is_file()
    fg = json.loads(FOUR_GATE_PATH.read_text(encoding="utf-8"))
    assert fg["all_pass"] is True
    assert fg["G1_schema_bounds_v26"]["content_sha256"] == v26["content_sha256"]
    g2 = fg["G2_dual_mode_oos_and_winter_blind"]
    assert g2["g2_cluster_max_delta_p1_fs"] <= 0.0010
    assert g2["g2_cluster_max_delta_p1_mo"] <= 0.0010
    for mode_name in seb_p1.EVIDENCE_MODES:
        cl40 = g2["oos_40d_causal15_1008_1116"][mode_name]["by_cluster_delta_p1_ll"]
        cl15 = g2["winter_15d_blind_69d_to_15d"][mode_name]["by_cluster_delta_p1_ll"]
        assert len(cl40) == 5 and max(cl40.values()) <= 0.0010
        assert len(cl15) == 5 and max(cl15.values()) <= 0.0010


def test_v26_validator_rejects_any_dual_mode_violation_by_default() -> None:
    v26 = _load_v26()
    for mode_name in seb_p1.EVIDENCE_MODES:
        for label, mutator, err_token in [
            ("neg_a1", lambda d, m=mode_name: d["modes"][m]["physics_fleet"].__setitem__(1, -0.02), "a1_sign_invalid"),
            ("ret_sc3", lambda d, m=mode_name: d["modes"][m]["physics_fleet"].__setitem__(33 + 3, 0.05), "scale_sign_violation"),
            ("ret_sc10", lambda d, m=mode_name: d["modes"][m]["physics_fleet"].__setitem__(33 + 10, 0.05), "scale_sign_violation"),
            ("neg_sc8", lambda d, m=mode_name: d["modes"][m]["physics_fleet"].__setitem__(33 + 8, -0.05), "scale_sign_violation"),
            ("neg_mix1", lambda d, m=mode_name: d["modes"][m]["mixture_params"].__setitem__(1, -0.02), "mix_sign_invalid"),
            ("nonzero_bp", lambda d, m=mode_name: d["modes"][m]["pooling_s3_global"].__setitem__(3, 0.01), "frozen_pool_slot_nonzero"),
        ]:
            bad = json.loads(json.dumps(v26))
            mutator(bad)
            with pytest.raises(ContractError) as ei:
                seb_p1.validate_artifact(_reseal(bad))
            assert err_token in str(ei.value), f"{mode_name}:{label}: got {ei.value}"


def test_v26_three_zero_dof_mechanisms_monotonicity_and_missing_fallbacks() -> None:
    # 1. M3_PHI9_DD_DRYLINE
    assert seb_p1.compute_v26_dryline_bowen_gate(None) == pytest.approx(0.50, abs=1e-15)
    assert seb_p1.compute_v26_dryline_bowen_gate(float("nan")) == pytest.approx(0.50, abs=1e-15)
    assert seb_p1.compute_v26_dryline_bowen_gate(5.5) == pytest.approx(0.50, abs=1e-15)
    m3_vals = [seb_p1.compute_v26_dryline_bowen_gate(dd) for dd in (-2.0, 0.0, 2.0, 5.5, 9.0, 15.0, 25.0)]
    assert all(m3_vals[i] < m3_vals[i + 1] for i in range(len(m3_vals) - 1))
    assert m3_vals[1] < 0.07 and m3_vals[-2] > 0.99

    # 2. H2b_CB_EVAP
    exp_missing = float(expit((8.0 - 5.0) / 3.0))
    assert seb_p1.compute_v26_cb_evap_gate(None) == pytest.approx(exp_missing, abs=1e-15)
    assert seb_p1.compute_v26_cb_evap_gate(float("nan")) == pytest.approx(exp_missing, abs=1e-15)
    assert seb_p1.compute_v26_cb_evap_gate(5.0) == pytest.approx(0.50, abs=1e-15)
    assert seb_p1.compute_v26_cb_evap_gate(-5.0) == pytest.approx(seb_p1.compute_v26_cb_evap_gate(0.0), abs=1e-15)
    assert seb_p1.compute_v26_cb_evap_gate(50.0) == pytest.approx(seb_p1.compute_v26_cb_evap_gate(35.0), abs=1e-15)
    h2b_vals = [seb_p1.compute_v26_cb_evap_gate(dd) for dd in (0.0, 2.0, 5.0, 8.0, 14.0, 25.0, 35.0)]
    assert all(h2b_vals[i] < h2b_vals[i + 1] for i in range(len(h2b_vals) - 1))

    # 3. C3_LOWSUN_ADV
    assert seb_p1.compute_v26_lowsun_adv_deadzone(None) == pytest.approx(seb_p1.compute_v26_lowsun_adv_deadzone(0.0), abs=1e-15)
    assert seb_p1.compute_v26_lowsun_adv_deadzone(-10.0) == pytest.approx(seb_p1.compute_v26_lowsun_adv_deadzone(0.0), abs=1e-15)
    assert seb_p1.compute_v26_lowsun_adv_deadzone(14.0) == pytest.approx(0.04 + 0.21 * 0.5, abs=1e-15)
    dz_vals = [seb_p1.compute_v26_lowsun_adv_deadzone(el) for el in (0.0, 5.0, 10.0, 14.0, 20.0, 35.0, 60.0, 90.0)]
    assert all(dz_vals[i] < dz_vals[i + 1] for i in range(len(dz_vals) - 1))
    assert 0.04 < dz_vals[0] < 0.045
    assert 0.249 < dz_vals[-1] <= 0.25
    for el in (0.0, 7.5, 14.0, 30.0, 75.0):
        dz = seb_p1.compute_v26_lowsun_adv_deadzone(el)
        assert seb_p1.compute_v26_lowsun_eff_slope(0.20, el) == pytest.approx(0.20 + (0.25 - dz), abs=1e-15)


def test_v26_c3_lowsun_adv_gated_strictly_on_v26_and_v25_bit_identical() -> None:
    v25 = _load_v25()
    v26 = _load_v26()
    ordered = ["0", "1", "2", "3", "4", "5"]
    ivd = {
        "0": [None, 0.5], "1": [0.5, 1.5], "2": [1.5, 2.5],
        "3": [2.5, 3.5], "4": [3.5, 4.5], "5": [4.5, None],
    }
    p0 = [0.05, 0.15, 0.25, 0.30, 0.15, 0.10]
    phi = [0.0] * 29
    phi[7] = 0.10
    kw = dict(
        station_id="EFHK", event_date="2026-12-10", evidence_mode="FULL_SAT",
        ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=3.2,
        excluded_indices=[], is_integer_metar=True, tau=0.45, post_cut=1.0,
        c_fut_max_c=3.5, t_dev_c=-1.8, rmax_c=1.0, cool_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5, crit_trans=0.0,
        phi_mean=phi, x_scale_ua=[0.0] * 7, tau_orig=0.45, local_hour=12.0,
        m4_convergence_gate=0.0, ua_adv_raw=0.0, raw_slope_anom=0.20,
    )

    # v25 must be 100% BIT-IDENTICAL regardless of solar_elev_deg!
    r25_none = seb_p1.infer(artifact=v25, **kw)
    r25_low = seb_p1.infer(artifact=v25, solar_elev_deg=4.0, **kw)
    r25_high = seb_p1.infer(artifact=v25, solar_elev_deg=60.0, **kw)
    assert r25_none["probabilities_vec"] == r25_low["probabilities_vec"] == r25_high["probabilities_vec"]
    assert r25_none["canonical_pseb_vec"] == r25_low["canonical_pseb_vec"] == r25_high["canonical_pseb_vec"]
    assert r25_none["mixture_pi_adv"] == r25_low["mixture_pi_adv"] == r25_high["mixture_pi_adv"] == 0.0
    assert r25_none["mu_fut_c"] == r25_low["mu_fut_c"] == r25_high["mu_fut_c"]

    # v26: low sun lowers deadzone so raw_slope_anom=0.20 activates pi_adv > 0, WITHOUT touching mu_lock!
    r26_low = seb_p1.infer(artifact=v26, solar_elev_deg=4.0, **kw)
    r26_high = seb_p1.infer(artifact=v26, solar_elev_deg=60.0, **kw)
    assert r26_low["posterior_version"] == "p0_seb_bayes_v26"
    assert r26_low["mixture_pi_adv"] > 0.01
    assert r26_high["mixture_pi_adv"] == 0.0
    assert r26_low["mu_fut_c"] == r26_high["mu_fut_c"]  # left branch mu_lock strictly untouched!

    # Analytical fallback when solar_elev_deg is omitted: matches explicit solar_elevation_deg to < 1e-12
    meta_efhk = seb_p1._load_station_meta()["EFHK"]
    el_efhk = seb_p1.solar_elevation_deg(
        float(meta_efhk["latitude"]), float(meta_efhk["longitude"]),
        "2026-12-10", str(meta_efhk["settlement_timezone"]), 12.0,
    )
    r26_auto = seb_p1.infer(artifact=v26, **kw)
    r26_expl = seb_p1.infer(artifact=v26, solar_elev_deg=el_efhk, **kw)
    assert r26_auto["mixture_pi_adv"] == pytest.approx(r26_expl["mixture_pi_adv"], abs=1e-12)
    for a, b in zip(r26_auto["probabilities_vec"], r26_expl["probabilities_vec"]):
        assert a == pytest.approx(b, abs=1e-12)


def test_v26_build_live_seb_state_m3_h2b_exact_parity_below_1e9() -> None:
    c24 = [14.0, 13.5, 13.0, 12.8, 12.6, 12.5, 13.0, 14.2, 16.0, 18.0, 20.0, 21.5,
           23.0, 24.0, 24.8, 25.0, 24.4, 23.2, 21.5, 19.8, 18.2, 17.0, 16.0, 15.2]
    fc = [
        {"temp_c": c24[h], "om_temp_c": c24[h], "dew_c": 14.0, "rh_pct": 55.0,
         "wind_mps": 4.0, "sw": 600.0 if 7 <= h <= 17 else 0.0, "cloud_pct": 20.0}
        for h in range(24)
    ]

    def _mk_cb_rep(h: int, tc: float, td: float | None) -> dict:
        td_tok = f"{int(round(tc)):02d}/{int(round(td)):02d}" if td is not None else f"{int(round(tc)):02d}///"
        raw = f"SPECI KDAL 15{h:02d}00Z 21012KT 6000 +TSRA SCT025CB {td_tok} A2992"
        d_leg = decode_metar_physics(raw)
        vals = dict(d_leg["values"])
        vals["temp_c"] = tc
        if td is not None:
            vals["dew_c"] = td
        else:
            vals.pop("dew_c", None)
            vals.pop("dewpoint_c", None)
        f16 = decode_full_metar_16cat(raw)
        if td is None:
            f16 = dict(f16)
            f16["dew_c"] = None
        return {
            "valid_at": datetime(2026, 7, 15, h, 0, tzinfo=timezone.utc),
            "raw_text": raw,
            "weather_tokens": list(d_leg["weather_tokens"]),
            "values": vals,
            "full_metar_16cat": f16,
        }

    for label, tc, td in [("dryline", 24.0, 10.0), ("humid", 24.0, 22.0), ("missing_td", 24.0, None)]:
        rep = _mk_cb_rep(13, tc, td)
        kw = dict(
            station_id="KDAL", event_date="2026-07-15", tz_name="America/Chicago", hour=13,
            c_nat_24h=c24, matched_reports={13: rep}, forecast_by_hour=fc,
            swobs_by_hour={13: 580.0}, running_max_c=tc, cooling_from_peak_c=0.0,
            hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
            latest_report=rep, all_settling_reports=[rep],
        )
        st_v25 = seb_p1.build_live_seb_state(apply_v26_dry_gates=False, **kw)
        st_v26 = seb_p1.build_live_seb_state(apply_v26_dry_gates=True, **kw)

        dd_v = (tc - td) if td is not None else None
        g_dry = seb_p1.compute_v26_dryline_bowen_gate(dd_v)
        g_evap = seb_p1.compute_v26_cb_evap_gate(dd_v)

        # Exact analytical offline calculation matching build_live_seb_state() to < 1e-9!
        meta_kdal = seb_p1._load_station_meta()["KDAL"]
        sch = seb_p1.compute_solar_progress(
            lat_deg=float(meta_kdal["latitude"]), lon_deg=float(meta_kdal["longitude"]),
            event_date="2026-07-15", tz_name="America/Chicago", c_nat_24h=c24, local_hour=13.0,
        )
        tau_ex = float(sch["tau"])
        act_ex = (0.15 + 0.85 * min(1.0, tau_ex / 0.18)) * (1.0 - tau_ex)
        sw_sc = seb_p1.astronomical_clear_sky_day_scale(
            float(meta_kdal["latitude"]), float(meta_kdal["longitude"]), "2026-07-15", "America/Chicago"
        )
        b_raw = max(-1.5, min(1.5, (14.0 - float(td)) / 5.0)) * sw_sc if td is not None else 0.0
        exp_phi9 = round(b_raw * act_ex * g_dry, 6)
        assert abs(st_v26["phi_29"][9] - exp_phi9) < 1e-9, label

        fx16_ex = extract_seb_16cat_channels(
            reports_16cat=[rep], tau=tau_ex, hour=13,
            lat_deg=float(meta_kdal["latitude"]), lon_deg=float(meta_kdal["longitude"]),
            c_now_c=float(c24[13]), phi_24=st_v25["phi_24"], as_of_ts=None,
            ua_adv_raw=float(st_v25["ua_adv_raw"]), include_late_wf=False,
        )
        raw_phi_now = float(fx16_ex["phi_now"])
        assert raw_phi_now > 0.0
        exp_phi26 = round(raw_phi_now * g_evap, 6)
        assert abs(st_v26["phi_29"][26] - exp_phi26) < 1e-9, label
        # All other 27 slots are 100% bit-identical!
        for j in range(29):
            if j not in (9, 26):
                assert st_v26["phi_29"][j] == st_v25["phi_29"][j], f"{label}:slot{j}"

    # Dryline amplifies both M3 & H2b strongly relative to humid air
    st_dry = seb_p1.build_live_seb_state(
        station_id="KDAL", event_date="2026-07-15", tz_name="America/Chicago", hour=13,
        c_nat_24h=c24, matched_reports={13: _mk_cb_rep(13, 24.0, 10.0)}, forecast_by_hour=fc,
        swobs_by_hour={13: 580.0}, running_max_c=24.0, cooling_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
        latest_report=_mk_cb_rep(13, 24.0, 10.0), all_settling_reports=[_mk_cb_rep(13, 24.0, 10.0)],
    )
    st_hum = seb_p1.build_live_seb_state(
        station_id="KDAL", event_date="2026-07-15", tz_name="America/Chicago", hour=13,
        c_nat_24h=c24, matched_reports={13: _mk_cb_rep(13, 24.0, 22.0)}, forecast_by_hour=fc,
        swobs_by_hour={13: 580.0}, running_max_c=24.0, cooling_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
        latest_report=_mk_cb_rep(13, 24.0, 22.0), all_settling_reports=[_mk_cb_rep(13, 24.0, 22.0)],
    )
    assert st_dry["phi_29"][26] > 2.5 * st_hum["phi_29"][26]


def test_v26_real_archive_metar_live_vs_offline_parity_below_1e9() -> None:
    if not ARCHIVE_DB.is_file():
        pytest.skip("archive.db unavailable")
    v26 = _load_v26()
    con = sqlite3.connect(f"file:{ARCHIVE_DB}?mode=ro", uri=True, timeout=10.0)
    con.execute("PRAGMA query_only=ON")
    rows = con.execute("""
        SELECT station_id, valid_at, raw_text
        FROM reported_trajectory_observations
        WHERE station_id IN ('EPWA', 'EFHK', 'KDAL', 'KLAX', 'ZUUU', 'OEJN', 'MMMX', 'LTAC')
          AND raw_text IS NOT NULL AND length(raw_text) > 20
        ORDER BY valid_at DESC
        LIMIT 80
    """).fetchall()
    con.close()
    if not rows:
        pytest.skip("no real reported_trajectory_observations rows found")

    meta_all = seb_p1._load_station_meta()
    ordered = ["10", "11", "12", "13", "14", "15"]
    ivd = {
        "10": [None, 10.5], "11": [10.5, 11.5], "12": [11.5, 12.5],
        "13": [12.5, 13.5], "14": [13.5, 14.5], "15": [14.5, None],
    }
    p0 = [0.05, 0.15, 0.25, 0.30, 0.15, 0.10]
    checked = 0
    for st, rep_ts, raw in rows:
        st = str(st).upper()
        meta = meta_all.get(st)
        if not meta:
            continue
        d_leg = decode_metar_physics(str(raw))
        f16 = decode_full_metar_16cat(str(raw))
        tv = f16.get("temp_c") if f16.get("temp_c") is not None else d_leg["values"].get("temp_c")
        if tv is None:
            continue
        t_c = float(tv)
        c24 = [t_c - 2.0 + 4.0 * max(0.0, math.sin(max(0.0, (h - 6) / 12.0) * math.pi)) for h in range(24)]
        fc = [{"temp_c": c24[h], "om_temp_c": c24[h], "dew_c": t_c - 6.0, "rh_pct": 55.0, "wind_mps": 3.5, "sw": 500.0 if 7 <= h <= 16 else 0.0, "cloud_pct": 25.0} for h in range(24)]
        rep = {
            "valid_at": datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            "raw_text": str(raw),
            "weather_tokens": list(d_leg["weather_tokens"]),
            "values": dict(d_leg["values"]),
            "full_metar_16cat": f16,
        }
        tz_name = str(meta.get("settlement_timezone") or "UTC")
        kw = dict(
            station_id=st, event_date="2026-12-10", tz_name=tz_name, hour=12,
            c_nat_24h=c24, matched_reports={12: rep}, forecast_by_hour=fc,
            swobs_by_hour={12: 450.0}, running_max_c=t_c, cooling_from_peak_c=0.0,
            hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
            latest_report=rep, all_settling_reports=[rep],
        )
        st_live = seb_p1.build_live_seb_state(apply_v26_dry_gates=True, **kw)
        # Exact analytical offline parity on M3, H2b, and C3 (< 1e-9!)
        td_v = seb_p1.extract_canonical_report_dew(rep)
        t_obs_ex, _ = seb_p1.extract_canonical_report_temperature(rep)
        dd_v = (float(t_obs_ex) - float(td_v)) if (t_obs_ex is not None and td_v is not None) else None
        sw_sc = seb_p1.astronomical_clear_sky_day_scale(float(meta["latitude"]), float(meta["longitude"]), "2026-12-10", tz_name)
        sch_ex = seb_p1.compute_solar_progress(
            lat_deg=float(meta["latitude"]), lon_deg=float(meta["longitude"]),
            event_date="2026-12-10", tz_name=tz_name, c_nat_24h=c24, local_hour=12.0,
        )
        tau_ex = float(sch_ex["tau"])
        act_ex = (0.15 + 0.85 * min(1.0, tau_ex / 0.18)) * (1.0 - tau_ex)
        b_raw = max(-1.5, min(1.5, ((t_c - 6.0) - float(td_v)) / 5.0)) * sw_sc if td_v is not None else 0.0
        g_dry_off = float(expit(max(-20.0, min(20.0, (dd_v - 5.5) / 2.0)))) if dd_v is not None else 0.50
        dd_h2b = max(0.0, min(35.0, dd_v)) if dd_v is not None else 8.0
        g_evap_off = float(expit(max(-20.0, min(20.0, (dd_h2b - 5.0) / 3.0))))
        assert abs(st_live["phi_29"][9] - round(b_raw * act_ex * g_dry_off, 6)) < 1e-9
        assert abs(st_live["phi_29"][26] - round(float(st_live["metar_16cat_channels"]["phi_now"]) * g_evap_off, 6)) < 1e-9

        # Live infer(v26) vs offline C3 slope parity < 1e-9
        res_live = seb_p1.infer(
            artifact=v26, station_id=st, event_date="2026-12-10", evidence_mode="FULL_SAT",
            ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=12.5,
            excluded_indices=[], is_integer_metar=bool(st_live["is_integer_metar"]),
            tau=float(st_live["tau_24h"]), post_cut=float(st_live["post_cut_24h"]),
            c_fut_max_c=float(st_live["c_fut_max_c"]), t_dev_c=float(st_live["t_dev_c"]),
            rmax_c=11.0, cool_from_peak_c=float(st_live["cool_day_c"]),
            hours_since_peak=float(st_live["hrs_since_day_peak"]), yday_err_c=0.0,
            shape_spread_c=0.5, crit_trans=float(st_live["crit_trans"]),
            phi_mean=st_live["phi_29"], x_scale_ua=st_live["x_scale_v12"],
            t_dev_01_c=st_live.get("t_dev_01_c"), tau_orig=tau_ex,
            local_hour=float(st_live["local_hour_for_tail"]),
            m4_convergence_gate=float(st_live["g_m4_sat"]),
            ua_adv_raw=float(st_live["ua_adv_raw"]),
            raw_slope_anom=0.22,
            solar_elev_deg=float(st_live["solar_elev_deg"]),
        )
        # Recompute offline using v25 schema + pre-transformed slope to prove exact C3 equivalence
        v26_as_v25_schema = dict(v26)
        v26_as_v25_schema["schema"] = seb_p1.ARTIFACT_SCHEMA_V25
        el_v = float(st_live["solar_elev_deg"])
        sin_el = math.sin(math.radians(max(0.0, min(90.0, el_v))))
        dz_el = 0.04 + 0.21 * float(expit(max(-20.0, min(20.0, (sin_el - math.sin(math.radians(14.0))) / 0.06))))
        sl_off = 0.22 + (0.25 - dz_el)
        res_off = seb_p1.infer(
            artifact=v26_as_v25_schema, station_id=st, event_date="2026-12-10", evidence_mode="FULL_SAT",
            ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=12.5,
            excluded_indices=[], is_integer_metar=bool(st_live["is_integer_metar"]),
            tau=float(st_live["tau_24h"]), post_cut=float(st_live["post_cut_24h"]),
            c_fut_max_c=float(st_live["c_fut_max_c"]), t_dev_c=float(st_live["t_dev_c"]),
            rmax_c=11.0, cool_from_peak_c=float(st_live["cool_day_c"]),
            hours_since_peak=float(st_live["hrs_since_day_peak"]), yday_err_c=0.0,
            shape_spread_c=0.5, crit_trans=float(st_live["crit_trans"]),
            phi_mean=st_live["phi_29"], x_scale_ua=st_live["x_scale_v12"],
            t_dev_01_c=st_live.get("t_dev_01_c"), tau_orig=tau_ex,
            local_hour=float(st_live["local_hour_for_tail"]),
            m4_convergence_gate=float(st_live["g_m4_sat"]),
            ua_adv_raw=float(st_live["ua_adv_raw"]),
            raw_slope_anom=sl_off,
        )
        assert abs(res_live["mixture_pi_adv"] - res_off["mixture_pi_adv"]) < 1e-12
        for a, b in zip(res_live["probabilities_vec"], res_off["probabilities_vec"]):
            assert abs(a - b) < 1e-12
        for a, b in zip(res_live["canonical_pseb_vec"], res_off["canonical_pseb_vec"]):
            assert abs(a - b) < 1e-12
        checked += 1
    assert checked >= 20


def test_v26_infer_and_board_six_channel_waterfall_closes_below_1e9() -> None:
    v26 = _load_v26()
    ordered = ["13", "14", "15", "16", "17", "18"]
    ivd = {
        "13": [None, 13.5], "14": [13.5, 14.5], "15": [14.5, 15.5],
        "16": [15.5, 16.5], "17": [16.5, 17.5], "18": [17.5, None],
    }
    geom = seb_p1.finite_geometry(ordered, ivd)
    p0 = [0.05, 0.10, 0.20, 0.30, 0.25, 0.10]
    phi = [0.15] * 29
    phi[5] = 0.65
    phi[6] = 0.40
    phi[9] = 0.35
    phi[16] = 0.25
    phi[26] = 0.30
    phi[27] = 0.40

    for st in ("KLAX", "EPWA", "KDAL", "EFHK"):
        for mode_name in seb_p1.EVIDENCE_MODES:
            res = seb_p1.infer(
                artifact=v26, station_id=st, event_date="2026-12-10", evidence_mode=mode_name,
                ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=16.0,
                excluded_indices=[0], is_integer_metar=(st in ("EPWA", "EFHK")), tau=0.55, post_cut=1.5,
                c_fut_max_c=16.2, t_dev_c=-0.8, rmax_c=14.0, cool_from_peak_c=0.75,
                hours_since_peak=0.8, yday_err_c=0.4, shape_spread_c=0.6, crit_trans=0.3,
                phi_mean=phi, x_scale_ua=[0.2, 0.3, 1.5, 0.1, 0.2, 0.1, 0.3],
                tau_orig=0.55, local_hour=13.0, m4_convergence_gate=(0.15 if mode_name == "FULL_SAT" else 0.0),
                ua_adv_raw=0.4, raw_slope_anom=0.22, solar_elev_deg=8.0,
            )
            assert res["posterior_version"] == "p0_seb_bayes_v26"
            md = v26["modes"][mode_name]
            params = md["physics_by_station_season"][f"{st}:cool"]
            phi_p = seb_p1.v26_purify_phi(phi, st, metar_only=(mode_name == "METAR_ONLY_NO_SAT"))
            tdev_eff = -0.8 + seb_p1.compute_v22_midday_rebound_c(
                tau_orig=0.55, cool=0.75, hrs=0.8, is_integer_metar=(st in ("EPWA", "EFHK"))
            )
            ch = board._compute_t8_channels(
                phi=phi_p, th=params[4:33], rho_eff=float(res["rho_effective"]),
                t_dev_eff=tdev_eff, yday_err_c=0.4, b0_rem_c=float(params[3]) * (1.0 - 0.55),
            )
            assert 16.2 + sum(ch.values()) == pytest.approx(float(res["mu_fut_c"]), abs=3e-5)
            gm4 = 0.15 if mode_name == "FULL_SAT" else 0.0
            rho_exact = (1.0 / (1.0 + math.exp(-(float(params[0]) + float(params[1]) * 0.55 + float(params[2]) * 0.55 * 0.55)))) * (
                1.0 - float(md.get("m4_rho_damp_kappa", 0.0)) * gm4
            )
            exact_sum = (
                rho_exact * tdev_eff
                + float(params[3]) * (1.0 - 0.55)
                + sum(float(phi_p[j]) * float(params[4 + j]) for j in range(29))
                + 0.4 * (1.0 - rho_exact) * float(params[4 + 8])
            )
            assert 16.2 + exact_sum == pytest.approx(float(res["mu_fut_c"]), abs=1e-9)

            comp = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(
                geometry=geom, mu_lock_c=float(res["mu_fut_c"]),
                dmu_break_c=float(res["mixture_dmu_break_c"]), pi_break=float(res["mixture_pi_break"]),
                dmu_adv_c=float(res["mixture_dmu_adv_c"]), pi_adv=float(res["mixture_pi_adv"]),
                sigma_fut_eff_c=float(res["sigma_fut_eff_c"]), nu=float(res["nu"]),
                tau=0.55, excluded_indices=res["excluded_indices"], is_integer_metar=(st in ("EPWA", "EFHK")),
                w_tail=float(res["a2floor_w_tail"]), loc_tail_c=float(res["a2floor_loc_c"]),
                sigma_tail_c=float(res["a2floor_sigma_c"]), nu_tail=float(res["a2floor_nu"]),
            )
            assert comp is not None
            _, lane_map = comp
            for b in ordered:
                assert lane_map[b] == pytest.approx(res["canonical_pseb_bucket_probabilities"][b], abs=1e-9)
