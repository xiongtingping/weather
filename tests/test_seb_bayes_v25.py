#!/usr/bin/env python3
"""Contract tests for sealed p0_seb_bayes_v25 (S2_COS25_SBSMOOTH, 0 extra DOF, dual-mode monotonic closure)."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError, P0_MOS_POSTERIOR_VERSION
from scripts import seb_bsm_board as board

ROOT = Path(__file__).resolve().parents[1]
V25_PATH = ROOT / "config/artifacts/p0_seb_bayes_v25.json"
MOS_CFG_PATH = ROOT / "config/trading/mos_bayes_production_v1.json"
FOUR_GATE_PATH = ROOT / "docs/research/seb_bayes_p1_v25_20261217/four_gate_v25.json"


def _load_v25() -> dict:
    return seb_p1.validate_artifact(json.loads(V25_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v25_dual_mode_monotonic_gates_and_production_pinning() -> None:
    v25 = _load_v25()
    assert v25["schema"] == seb_p1.ARTIFACT_SCHEMA_V25 == "seb_bayes_p1_artifact_v25"
    assert v25["posterior_version"] == seb_p1.POSTERIOR_VERSION_V25 == P0_MOS_POSTERIOR_VERSION == "p0_seb_bayes_v25"
    assert v25["retired_mean_slots"] == list(seb_p1.V25_RETIRED_MEAN_SLOTS)
    assert v25["retired_scale_slots"] == list(seb_p1.V25_RETIRED_SCALE_SLOTS)
    assert v25["retired_pool_slots"] == list(seb_p1.V25_RETIRED_POOL_SLOTS) == [3]

    # ZERO dual-mode Stage-A sign violations across BOTH FULL_SAT and METAR_ONLY_NO_SAT
    assert seb_p1.stage_a_dual_mode_sign_violations(v25) == []
    assert seb_p1.v22_mean_sign_violations(v25, dual_mode_v22=True) == []
    assert seb_p1.v22_scale_sign_violations(v25, modes=seb_p1.EVIDENCE_MODES) == []

    for mode_name in seb_p1.EVIDENCE_MODES:
        md = v25["modes"][mode_name]
        assert len(md["adv_mixture_params"]) == seb_p1.N_ADV_MIXTURE_PARAMS_V21 == 3
        assert md["mixture_params"][1] >= 0.0 and md["mixture_params"][3] >= 0.0
        assert md["adv_mixture_params"][1] >= 0.0 and 0.0 <= md["adv_mixture_params"][2] <= 3.0
        assert float(md["pooling_s3_global"][3]) == 0.0
        assert float(md["pooling_s3_global"][8]) >= 0.0
        fl_nu = float(md["physics_fleet"][48])
        for key, vec in [("fleet", md["physics_fleet"])] + list(md["physics_by_station_season"].items()):
            assert len(vec) == 49
            assert float(vec[1]) >= 0.0, f"{mode_name}:{key}:a1<0"
            if mode_name == "METAR_ONLY_NO_SAT":
                assert float(vec[4 + 0]) == 0.0 and float(vec[4 + 1]) == 0.0
            for j in seb_p1.V25_RETIRED_MEAN_SLOTS:
                assert float(vec[4 + j]) == 0.0
            for k in seb_p1.V25_RETIRED_SCALE_SLOTS:
                assert float(vec[33 + k]) == 0.0
            assert float(vec[48]) == pytest.approx(fl_nu, abs=1e-9)

    mos_cfg = json.loads(MOS_CFG_PATH.read_text(encoding="utf-8"))
    assert mos_cfg["posterior_version"] == "p0_seb_bayes_v25"
    assert mos_cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v25.json"
    assert mos_cfg["seb_artifact_content_sha256"] == v25["content_sha256"]
    assert FOUR_GATE_PATH.is_file()
    fg = json.loads(FOUR_GATE_PATH.read_text(encoding="utf-8"))
    assert fg["all_pass"] is True
    assert fg["G1_schema_bounds_v25"]["content_sha256"] == v25["content_sha256"]


def test_v25_validator_rejects_any_dual_mode_violation_by_default() -> None:
    v25 = _load_v25()
    for mode_name in seb_p1.EVIDENCE_MODES:
        for label, mutator, err_token in [
            ("neg_a1", lambda d, m=mode_name: d["modes"][m]["physics_fleet"].__setitem__(1, -0.02), "a1_sign_invalid"),
            ("ret_sc3", lambda d, m=mode_name: d["modes"][m]["physics_fleet"].__setitem__(33 + 3, 0.05), "scale_sign_violation"),
            ("ret_sc10", lambda d, m=mode_name: d["modes"][m]["physics_fleet"].__setitem__(33 + 10, 0.05), "scale_sign_violation"),
            ("neg_sc8", lambda d, m=mode_name: d["modes"][m]["physics_fleet"].__setitem__(33 + 8, -0.05), "scale_sign_violation"),
            ("neg_mix1", lambda d, m=mode_name: d["modes"][m]["mixture_params"].__setitem__(1, -0.02), "mix_sign_invalid"),
            ("nonzero_bp", lambda d, m=mode_name: d["modes"][m]["pooling_s3_global"].__setitem__(3, 0.01), "frozen_pool_slot_nonzero"),
        ]:
            bad = json.loads(json.dumps(v25))
            mutator(bad)
            with pytest.raises(ContractError) as ei:
                seb_p1.validate_artifact(_reseal(bad))
            assert err_token in str(ei.value), f"{mode_name}:{label}: got {ei.value}"


def test_v25_cos25_geometry_zero_taper_opposing_overlap_all_49_stations() -> None:
    """COS25 gap-safe C^1 cosine wind gate across all 49 stations: zero taper-induced opposing overlap."""
    tapers = seb_p1.build_station_sector_tapers(25.0)
    assert len(tapers) == 49
    geo_on, _, geo_fn = seb_p1._load_geo_sectors()

    # Spot-check exact opposing-gap geometry on key stations
    # SAEZ: onshore (20, 130) & warm (290, 20) share 20 deg -> 0 deg taper on shared boundary
    assert tapers["SAEZ"]["onshore"] == pytest.approx((20.0, 130.0, 0.0, 25.0))
    assert tapers["SAEZ"]["warm"] == pytest.approx((290.0, 20.0, 25.0, 0.0))
    assert seb_p1.sector_cos_gate(19.9, tapers["SAEZ"]["onshore"]) == 0.0
    assert seb_p1.sector_cos_gate(19.9, tapers["SAEZ"]["warm"]) == 1.0
    assert seb_p1.sector_cos_gate(20.1, tapers["SAEZ"]["onshore"]) == 1.0
    assert seb_p1.sector_cos_gate(20.1, tapers["SAEZ"]["warm"]) == 0.0

    # CYYZ: 10 deg gap (210..220) -> 5 deg taper on each facing side, 0 overlap at midpoint 215 deg
    assert tapers["CYYZ"]["onshore"] == pytest.approx((110.0, 210.0, 25.0, 5.0))
    assert tapers["CYYZ"]["warm"] == pytest.approx((220.0, 310.0, 5.0, 25.0))
    assert seb_p1.sector_cos_gate(212.5, tapers["CYYZ"]["onshore"]) == pytest.approx(0.5, abs=1e-12)
    assert seb_p1.sector_cos_gate(212.5, tapers["CYYZ"]["warm"]) == 0.0
    assert seb_p1.sector_cos_gate(215.0, tapers["CYYZ"]["onshore"]) == 0.0
    assert seb_p1.sector_cos_gate(215.0, tapers["CYYZ"]["warm"]) == 0.0

    # KLGA: 30 deg gap (185..215) -> 15 deg taper each, 0 overlap at midpoint 200 deg
    assert tapers["KLGA"]["onshore"] == pytest.approx((85.0, 185.0, 25.0, 15.0))
    assert tapers["KLGA"]["warm"] == pytest.approx((215.0, 290.0, 15.0, 25.0))
    assert seb_p1.sector_cos_gate(200.0, tapers["KLGA"]["onshore"]) == 0.0
    assert seb_p1.sector_cos_gate(200.0, tapers["KLGA"]["warm"]) == 0.0

    # KLAX: full 25 deg taper on all edges (onshore, warm, foehn)
    assert tapers["KLAX"]["onshore"] == pytest.approx((210.0, 295.0, 25.0, 25.0))
    assert tapers["KLAX"]["warm"] == pytest.approx((20.0, 105.0, 25.0, 25.0))
    assert tapers["KLAX"]["foehn"] == pytest.approx((25.0, 95.0, 25.0, 25.0))
    assert seb_p1.sector_cos_gate(197.5, tapers["KLAX"]["onshore"]) == pytest.approx(0.5, abs=1e-12)

    # Full 0.0..359.9 deg sweep across ALL 49 stations: zero taper-induced opposing overlap
    for st, sp in sorted(tapers.items()):
        on, wa, fn = sp["onshore"], sp["warm"], sp["foehn"]
        if on is None:
            continue
        on_core = geo_on[st]
        wa_core = (wa[0], wa[1]) if wa is not None else None
        fn_core = geo_fn.get(st)
        for d10 in range(3600):
            deg = d10 / 10.0
            go = seb_p1.sector_cos_gate(deg, on)
            gw = seb_p1.sector_cos_gate(deg, wa)
            gf = seb_p1.sector_cos_gate(deg, fn)
            if go > 1e-12 and (gw > 1e-12 or gf > 1e-12):
                # Only exact pre-existing shared closed endpoint (SAEZ 20.0 deg) is exempt
                core_both = seb_p1.is_angle_in_sector(deg, on_core[0], on_core[1]) and (
                    (wa_core is not None and seb_p1.is_angle_in_sector(deg, wa_core[0], wa_core[1]))
                    or (fn_core is not None and seb_p1.is_angle_in_sector(deg, fn_core[0], fn_core[1]))
                )
                assert core_both, f"{st} taper overlap at {deg} deg: go={go}, gw={gw}, gf={gf}"


def test_v25_sb_tau_smooth_gate_continuity_and_early_morning_suppression() -> None:
    """SB_TAU_SMOOTH smoothly suppresses early-morning sea-breeze false triggers and closes smoothly near sunset."""
    g_early = seb_p1.compute_sb_tau_smooth_gate(0.12)
    g_mid_open = seb_p1.compute_sb_tau_smooth_gate(0.22)
    g_peak = seb_p1.compute_sb_tau_smooth_gate(0.55)
    g_late = seb_p1.compute_sb_tau_smooth_gate(0.94)
    g_end = seb_p1.compute_sb_tau_smooth_gate(0.96)

    assert 0.14 < g_early < 0.18       # strongly damped at tau=0.12 (vs old 1.0 cliff)
    assert g_mid_open == pytest.approx(0.5, abs=1e-4)
    assert g_peak > 0.995              # fully open at midday/afternoon sea-breeze peak
    assert g_late == pytest.approx(0.5, abs=1e-4)
    assert 0.35 < g_end < 0.40

    # Strict C^inf continuity (no jumps across [0.0, 1.0])
    prev = seb_p1.compute_sb_tau_smooth_gate(0.0)
    for k in range(1, 1001):
        cur = seb_p1.compute_sb_tau_smooth_gate(k / 1000.0)
        assert abs(cur - prev) < 0.008
        prev = cur


def test_v25_infer_and_board_six_channel_waterfall_closes_below_1e9() -> None:
    v25 = _load_v25()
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
    phi[16] = 0.25
    phi[26] = 0.30
    phi[27] = 0.40

    for st in ("KLAX", "EPWA"):
        for mode_name in seb_p1.EVIDENCE_MODES:
            res = seb_p1.infer(
                artifact=v25, station_id=st, event_date="2026-12-10", evidence_mode=mode_name,
                ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=16.0,
                excluded_indices=[0], is_integer_metar=(st == "EPWA"), tau=0.55, post_cut=1.5,
                c_fut_max_c=16.2, t_dev_c=-0.8, rmax_c=14.0, cool_from_peak_c=0.75,
                hours_since_peak=0.8, yday_err_c=0.4, shape_spread_c=0.6, crit_trans=0.3,
                phi_mean=phi, x_scale_ua=[0.2, 0.3, 1.5, 0.1, 0.2, 0.1, 0.3],
                tau_orig=0.55, local_hour=13.0, m4_convergence_gate=(0.15 if mode_name == "FULL_SAT" else 0.0),
                ua_adv_raw=0.4, raw_slope_anom=0.8,
            )
            assert res["posterior_version"] == "p0_seb_bayes_v25"
            md = v25["modes"][mode_name]
            params = md["physics_by_station_season"][f"{st}:cool"]
            phi_p = seb_p1.v25_purify_phi(phi, st, metar_only=(mode_name == "METAR_ONLY_NO_SAT"))
            tdev_eff = -0.8 + seb_p1.compute_v22_midday_rebound_c(
                tau_orig=0.55, cool=0.75, hrs=0.8, is_integer_metar=(st == "EPWA")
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
                tau=0.55, excluded_indices=res["excluded_indices"], is_integer_metar=(st == "EPWA"),
                w_tail=float(res["a2floor_w_tail"]), loc_tail_c=float(res["a2floor_loc_c"]),
                sigma_tail_c=float(res["a2floor_sigma_c"]), nu_tail=float(res["a2floor_nu"]),
            )
            assert comp is not None
            _, lane_map = comp
            for b in ordered:
                assert lane_map[b] == pytest.approx(res["canonical_pseb_bucket_probabilities"][b], abs=1e-9)


def test_v25_build_live_seb_state_offline_cos25_sbsmooth_parity_below_1e9() -> None:
    """Live build_live_seb_state() matches exact offline COS25 + SB_TAU_SMOOTH formula to < 1e-9."""
    c24 = [14.0, 13.5, 13.0, 12.8, 12.6, 12.5, 12.8, 13.6, 14.8, 16.2, 17.5, 18.8,
           19.8, 20.5, 21.0, 21.2, 20.8, 20.0, 18.8, 17.5, 16.4, 15.6, 15.0, 14.5]
    fc = [
        {"temp_c": c24[h], "om_temp_c": c24[h], "dew_c": 10.0, "rh_pct": 60.0,
         "wind_mps": 4.0, "sw": 500.0 if 8 <= h <= 16 else 0.0, "cloud_pct": 20.0}
        for h in range(24)
    ]

    def _mk_rep(h: int, wdir: float, wspd: float, tc: float = 18.0, td: float = 12.0) -> dict:
        return {
            "valid_at": datetime(2026, 7, 15, h, 0, tzinfo=timezone.utc),
            "weather_tokens": [],
            "values": {
                "temp_c": tc, "dew_c": td, "rh_pct": 65.0,
                "wind_mps": wspd, "wind_direction_deg": wdir,
                "mos_low_cloud_proxy": 0.1, "mos_eff_cloud_proxy": 0.1,
                "visibility_m": 10000.0, "optical_obscuration_proxy": 0.0,
                "precip_reported_in_body": False,
            },
        }

    # Case 1: KLAX onshore mid-taper (197.5 deg -> g_dir = 0.5) at afternoon H=13 vs early H=8
    matched_klax_pm = {11: _mk_rep(11, 197.5, 6.0, 18.5, 13.0), 12: _mk_rep(12, 197.5, 6.0, 19.2, 13.2), 13: _mk_rep(13, 197.5, 6.0, 20.0, 13.5)}
    st_pm = seb_p1.build_live_seb_state(
        station_id="KLAX", event_date="2026-07-15", tz_name="America/Los_Angeles", hour=13,
        c_nat_24h=c24, matched_reports=matched_klax_pm, forecast_by_hour=fc,
        swobs_by_hour={13: 520.0}, running_max_c=20.0, cooling_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
    )
    # Exact analytical offline calculation using exact solar tau & dc_rem
    meta_klax = seb_p1._load_station_meta()["KLAX"]
    sch = seb_p1.compute_solar_progress(
        lat_deg=float(meta_klax["latitude"]), lon_deg=float(meta_klax["longitude"]),
        event_date="2026-07-15", tz_name="America/Los_Angeles", c_nat_24h=c24, local_hour=13.0,
    )
    tau_ex = float(sch["tau"])
    dc_rem_ex = max(0.0, max(c24[13:]) - c24[13])
    spec_klax = seb_p1.station_sector_taper_spec("KLAX", hemisphere="N")
    g_dir = seb_p1.sector_cos_gate(197.5, spec_klax["onshore"])
    assert g_dir == pytest.approx(0.5, abs=1e-12)
    # dtd at H=11: None -> 0.0 (mm=0.95); H=12: 0.2 (mm=0.95); H=13: 0.5 >= 0.4 (mm=1.25)
    sb_11 = g_dir * min(1.5, max(0.25, 6.0 / 6.0) * 0.95)
    sb_12 = g_dir * min(1.5, max(0.25, 6.0 / 6.0) * 0.95)
    sb_13 = g_dir * min(1.5, max(0.25, 6.0 / 6.0) * 1.25)
    sb_eff_ex = 0.20 * sb_11 + 0.30 * sb_12 + 0.50 * sb_13
    expected_phi5 = round(max(0.0, min(3.0, sb_eff_ex * max(0.35, dc_rem_ex))) * seb_p1.compute_sb_tau_smooth_gate(tau_ex), 6)
    expected_ct = round(max(0.0, min(1.5, min(0.8, sb_eff_ex * 0.6))), 5)
    assert abs(float(st_pm["phi_29"][5]) - expected_phi5) < 1e-9
    assert abs(float(st_pm["crit_trans"]) - expected_ct) < 1e-9
    assert float(st_pm["phi_29"][6]) == 0.0

    # Case 2: KLAX foehn mid-taper (12.5 deg -> 12.5 deg CCW of foehn lo=25 -> g_dir_f=0.5, warm lo=20 -> d_lo=7.5 -> g_dir_w=cos)
    matched_fn = {11: _mk_rep(11, 12.5, 5.5, 22.0, 10.0), 12: _mk_rep(12, 12.5, 5.5, 23.0, 10.0), 13: _mk_rep(13, 12.5, 5.5, 24.0, 10.0)}
    st_fn = seb_p1.build_live_seb_state(
        station_id="KLAX", event_date="2026-07-15", tz_name="America/Los_Angeles", hour=13,
        c_nat_24h=c24, matched_reports=matched_fn, forecast_by_hour=fc,
        swobs_by_hour={13: 520.0}, running_max_c=24.0, cooling_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
    )
    g_fn = seb_p1.sector_cos_gate(12.5, spec_klax["foehn"])
    g_wa = seb_p1.sector_cos_gate(12.5, spec_klax["warm"])
    fn_11 = g_fn * min(1.8, max(0.3, 5.5 / 5.5) * min(1.3, max(0.45, (12.0 - 1.5) / 8.0)))
    fn_12 = g_fn * min(1.8, max(0.3, 5.5 / 5.5) * min(1.3, max(0.45, (13.0 - 1.5) / 8.0)))
    fn_13 = g_fn * min(1.8, max(0.3, 5.5 / 5.5) * min(1.3, max(0.45, (14.0 - 1.5) / 8.0)))
    fn_eff_ex = 0.20 * fn_11 + 0.30 * fn_12 + 0.50 * fn_13
    wa_eff_ex = g_wa * min(1.2, (5.5 / 7.0) * 1.1)
    fw_ex = max(fn_eff_ex, 0.45 * wa_eff_ex)
    expected_phi6 = round(max(0.0, min(3.0, fw_ex)) * (0.3 + 0.7 * (1.0 - tau_ex)), 6)
    assert float(st_fn["phi_29"][5]) == 0.0
    assert abs(float(st_fn["phi_29"][6]) - expected_phi6) < 1e-9

    # Case 3: Pre-0.12 (H=9, tau < 0.12 -> 0.0) and early-morning (H=10, tau ~ 0.17..0.21 -> smoothly damped by SB_TAU_SMOOTH)
    matched_am9 = {7: _mk_rep(7, 250.0, 6.0, 14.5, 12.0), 8: _mk_rep(8, 250.0, 6.0, 15.0, 12.0), 9: _mk_rep(9, 250.0, 6.0, 16.0, 12.0)}
    st_am9 = seb_p1.build_live_seb_state(
        station_id="KLAX", event_date="2026-07-15", tz_name="America/Los_Angeles", hour=9,
        c_nat_24h=c24, matched_reports=matched_am9, forecast_by_hour=fc,
        swobs_by_hour={9: 320.0}, running_max_c=16.0, cooling_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
    )
    assert float(st_am9["tau"]) < 0.12
    assert float(st_am9["phi_29"][5]) == 0.0

    matched_am10 = {8: _mk_rep(8, 250.0, 6.0, 15.0, 12.0), 9: _mk_rep(9, 250.0, 6.0, 16.0, 12.0), 10: _mk_rep(10, 250.0, 6.0, 17.2, 12.0)}
    st_am10 = seb_p1.build_live_seb_state(
        station_id="KLAX", event_date="2026-07-15", tz_name="America/Los_Angeles", hour=10,
        c_nat_24h=c24, matched_reports=matched_am10, forecast_by_hour=fc,
        swobs_by_hour={10: 420.0}, running_max_c=17.2, cooling_from_peak_c=0.0,
        hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
    )
    assert 0.12 <= float(st_am10["tau"]) <= 0.22
    raw_am10_uncapped = min(3.0, 0.95 * max(0.35, max(c24[10:]) - c24[10]))
    assert 0.0 < float(st_am10["phi_29"][5]) < 0.5 * raw_am10_uncapped  # smoothly damped by SB_TAU_SMOOTH
