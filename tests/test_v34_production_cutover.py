"""Hard-gate production cutover test suite for `p0_seb_bayes_v34` (Stage 1 / Commit A).

Locks all 5 mandatory production gates:
  1. 60 golden samples across all 5 clusters & E/M/L phases: production `seb_bayes_p1.infer()`
     loaded with `config/artifacts/p0_seb_bayes_v34.json` matches audited `cand_frz` `f83`
     targets to `max|dPs| < 1e-12` and `max|dP1| < 1e-12`.
  2. 35s poll idempotency: 10 consecutive calls to `build_live_seb_state()` +
     `build_canonical_infer_kwargs()` + `infer()` at identical `(station, date, obs_ts)`
     produce exact `0.0` drift across `P_seb`, `P1`, and `kalman_state["nis_scale"]`.
  3. H=14 cold-start restart self-healing: fresh stateless inference at `H=14` given intraday
     METAR/SPECI history `H=00..14` matches continuous `H=00..14` stepped inference AND
     vectorized `run_causal_ou2d_kalman` to `< 1e-12` across `P_seb`, `P1`, `b_hat`, `v_hat`.
  4. Strict `0.0` backward compatibility: `p0_seb_bayes_v32_1.json` and `p0_seb_bayes_v32.json`
     through updated `seb_bayes_p1.py` produce exact `0.0` drift vs `git show HEAD:bayes_basket_target/seb_bayes_p1.py`,
     and `v34` `METAR_ONLY_NO_SAT` (`v32_1_legacy`) matches `v32_1` `METAR_ONLY_NO_SAT` to `0.0`.
  5. `scripts/fit_seb_bayes_p1.py` has zero legacy `xsc_v13` / `phi_base` silent overwrite traps.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import subprocess
import sys
import types
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from bayes_basket_target import awc_meteorology as awc_met
from bayes_basket_target import p2_intraday_kalman as p2_kf
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError, content_sha256

ROOT = Path(__file__).resolve().parents[1]
V34_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v34.json"
V32_1_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v32_1.json"
V32_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v32.json"
GOLDEN_FIXTURE_PATH = ROOT / "tests" / "fixtures" / "v34_golden_60_infer_inputs.json"
CAND_FRZ_PATH = ROOT / "scratch" / "v34_0_paradigm_xray_and_shift" / "p0_seb_bayes_v34_rc1_cand_frz.json"


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _sample_buckets_c(lo_int: int, hi_int: int) -> tuple[list[str], dict[str, list[float | None]]]:
    labels = [f"{lo_int}°C or below"]
    ivs: dict[str, list[float | None]] = {labels[0]: [None, float(lo_int) + 0.5]}
    for t in range(lo_int + 1, hi_int):
        lbl = f"{t}°C"
        labels.append(lbl)
        ivs[lbl] = [float(t) - 0.5, float(t) + 0.5]
    top = f"{hi_int}°C or higher"
    labels.append(top)
    ivs[top] = [float(hi_int) - 0.5, None]
    return labels, ivs


def _gaussian_p0(ordered: list[str], ivs: dict[str, list[float | None]], mu: float, sig: float) -> list[float]:
    geom = seb_p1.finite_geometry(ordered, ivs)
    mids = 0.5 * (np.asarray(geom["slo"]) + np.asarray(geom["shi"]))
    w = np.exp(-0.5 * ((mids - mu) / sig) ** 2)
    w = np.maximum(w / w.sum(), 1e-3)
    w /= w.sum()
    return [float(x) for x in w]


def _make_intraday_scenario(station: str = "NZWN", event_date: str = "2026-12-20", tz_name: str = "Pacific/Auckland"):
    """Build realistic irregular-dt H=00..14 intraday METAR + :30 + SPECI report history."""
    tz = ZoneInfo(tz_name)
    d0 = datetime(2026, 12, 20, 0, 0, tzinfo=tz)
    c24 = [13.5 + 5.5 * math.sin(math.pi * max(0, h - 5) / 15.0) for h in range(24)]
    fc = {
        h: {
            "temp_c": c24[h],
            "dew_c": 10.5,
            "rh_pct": 68.0,
            "cloud_pct": 25.0,
            "sw": max(0.0, 820.0 * math.sin(math.pi * max(0, h - 6) / 14.0)),
        }
        for h in range(24)
    }
    swobs = {h: max(0.0, 760.0 * math.sin(math.pi * max(0, h - 6) / 14.0)) for h in range(6, 15)}

    # Irregular hourly + :30 + SPECI observations from 00:00..14:20 local time
    obs_specs = [
        (0, 0, 13.0, 4.0),
        (2, 0, 13.0, 4.5),
        (4, 0, 13.0, 5.0),
        (6, 0, 14.0, 5.5),
        (7, 30, 15.0, 6.0),
        (8, 0, 15.0, 6.2),
        (9, 0, 16.0, 6.8),
        (10, 0, 16.0, 7.2),
        (10, 30, 17.0, 7.5),
        (11, 0, 17.0, 8.0),
        (12, 0, 18.0, 8.5),
        (12, 30, 18.0, 9.0),
        (13, 0, 18.0, 9.2),
        (13, 45, 19.0, 9.5),  # SPECI
        (14, 0, 18.0, 9.8),
        (14, 20, 18.0, 10.0),  # latest SPECI
    ]
    all_reports: list[dict] = []
    matched_by_h: dict[int, dict] = {}
    for hh, mm, temp_c, wspd in obs_specs:
        dt_loc = d0 + timedelta(hours=hh, minutes=mm)
        rec = {
            "valid_at": dt_loc.astimezone(timezone.utc),
            "values": {
                "temp_c": float(temp_c),
                "dew_c": 11.0,
                "rh_pct": 66.0,
                "wind_direction_deg": 190.0,
                "wind_mps": float(wspd),
                "visibility_m": 10000.0,
                "mos_eff_cloud_proxy": 0.25,
                "mos_low_cloud_proxy": 0.20,
            },
        }
        all_reports.append(rec)
        if mm == 0:
            matched_by_h[hh] = rec
    ua_today = {"t925_c": [12.0] * 24, "t850_c": [6.5] * 24, "t700_c": [-1.5] * 24, "blh_m": [920.0] * 24}
    ua_yday = {"t925_c": [15.5] * 24, "t850_c": [11.0] * 24, "t700_c": [2.5] * 24, "blh_m": [900.0] * 24}
    return {
        "station": station,
        "event_date": event_date,
        "tz_name": tz_name,
        "c24": c24,
        "fc": fc,
        "swobs": swobs,
        "all_reports": all_reports,
        "matched_by_h": matched_by_h,
        "ua_today": ua_today,
        "ua_yday": ua_yday,
    }


def test_v34_artifact_sealed_and_fail_closed() -> None:
    raw = _load_json(V34_PATH)
    art = seb_p1.validate_artifact(raw, expected_sha256=raw["content_sha256"], strict_dual_mode_stage_a=True)
    assert art["schema"] == seb_p1.ARTIFACT_SCHEMA_V34
    assert art["artifact_version"] == seb_p1.POSTERIOR_VERSION_V34
    assert art["posterior_version"] == seb_p1.POSTERIOR_VERSION_V34
    assert art["stage_a_physics_schema"] == seb_p1.STAGE_A_PHYSICS_SCHEMA_V34
    assert art["enable_d3"] is True
    assert int(art["magic_count_true"]) == 376

    caps = seb_p1.resolve_schema_capabilities(art)
    assert caps.is_v34_plus is True
    assert caps.is_v32_1_plus is True
    assert caps.serial_pchip_stage_b is True
    assert seb_p1.resolve_mode_stage_a_physics_schema(art, "FULL_SAT") == seb_p1.STAGE_A_PHYSICS_SCHEMA_V34
    assert seb_p1.resolve_mode_stage_a_physics_schema(art, "METAR_ONLY_NO_SAT") == seb_p1.STAGE_A_PHYSICS_SCHEMA_LEGACY

    fs = art["modes"]["FULL_SAT"]
    assert fs["v32_1_stage_a_physics"]["h1_cold_k_air"] == pytest.approx(0.86982, abs=1e-9)
    assert fs["v32_1_stage_a_physics"]["a2b_peclet_k"] == pytest.approx(0.8725, abs=1e-9)
    assert fs["d3_temp_params"]["params"] == pytest.approx([-0.147577, -0.554352, 0.327652], abs=1e-9)
    assert fs["d3_temp_params"]["d3_params_pre1023"] == pytest.approx([-0.212482, -0.461342, 0.6], abs=1e-9)
    assert fs["pooling_s3_global"] == pytest.approx(
        [-0.509852, 0.987075, 1.484922, 0.0, -0.5352, 0.513092, 0.313355, 0.364601, 0.142331, 0.416085, -2.650686],
        abs=1e-9,
    )
    p2 = fs["v34_0_p2_kalman_params"]
    assert p2["lam"] == pytest.approx(1.991526, abs=1e-9)
    assert p2["kap"] == pytest.approx(0.216026, abs=1e-9)
    assert p2["s_bet"] == pytest.approx(2.258523, abs=1e-9)
    assert p2["r_obs"] == pytest.approx(0.413349, abs=1e-9)
    assert p2["w_beta"] == pytest.approx(0.024026, abs=1e-9)
    assert p2["c_nis"] == pytest.approx(0.177271, abs=1e-9)
    assert p2["prior_nis_df"] == pytest.approx(2.0, abs=1e-9)

    # Fail closed on tampering
    bad_sha = copy.deepcopy(raw)
    bad_sha["modes"]["FULL_SAT"]["v34_0_p2_kalman_params"]["c_nis"] = 0.5
    with pytest.raises(ContractError, match="seb_p1_artifact_digest_mismatch"):
        seb_p1.validate_artifact(bad_sha)

    # Fail closed on negative c_nis
    bad_cnis = copy.deepcopy(raw)
    bad_cnis.pop("content_sha256", None)
    bad_cnis["modes"]["FULL_SAT"]["v34_0_p2_kalman_params"]["c_nis"] = -0.05
    bad_cnis["content_sha256"] = content_sha256(bad_cnis)
    with pytest.raises(ContractError, match="seb_p1_artifact_v34_kalman_params_range"):
        seb_p1.validate_artifact(bad_cnis)

    # Fail closed on unknown stage_a_physics_schema
    bad_schema = copy.deepcopy(raw)
    bad_schema.pop("content_sha256", None)
    bad_schema["modes"]["FULL_SAT"]["stage_a_physics_schema"] = "v99_unknown"
    bad_schema["content_sha256"] = content_sha256(bad_schema)
    with pytest.raises(ContractError, match="seb_p1_stage_a_physics_schema_invalid"):
        seb_p1.validate_artifact(bad_schema)

    # Fail closed on nonzero T2 retired slot in FULL_SAT
    bad_ret = copy.deepcopy(raw)
    bad_ret.pop("content_sha256", None)
    bad_ret["modes"]["FULL_SAT"]["physics_fleet"][4 + 1] = 0.01
    bad_ret["content_sha256"] = content_sha256(bad_ret)
    with pytest.raises(ContractError, match="seb_p1_artifact_v34_frozen_mean_slot_nonzero"):
        seb_p1.validate_artifact(bad_ret)


def test_v34_60_golden_samples_parity_below_1e12() -> None:
    """Gate 1: All 60 audited golden frames (5 clusters x 3 phases) through production `seb_bayes_p1.infer()`."""
    art = seb_p1.validate_artifact(_load_json(V34_PATH), strict_dual_mode_stage_a=True)
    fixture = _load_json(GOLDEN_FIXTURE_PATH)
    samples = fixture["samples"]
    assert len(samples) == 60
    assert len({s["cluster5"] for s in samples}) == 5
    assert {s["phase_eml"] for s in samples} == {"E", "M", "L"}

    # Cross-check fixture expected_f83 directly against audited cand_frz.json when present
    if CAND_FRZ_PATH.is_file():
        cand = _load_json(CAND_FRZ_PATH)
        cand_by_idx = {int(s["idx83"]): s for s in cand["golden_samples"]["samples"]}
        for s in samples:
            assert s["expected_f83"] == cand_by_idx[int(s["idx83"])]["expected_f83"]

    max_ps_err = 0.0
    max_p1_err = 0.0
    for s in samples:
        k_cnt = int(s["k_cnt"])
        ordered = [f"b{j}" for j in range(k_cnt)]
        ivs = {
            ordered[j]: [
                None if s["slo"][j] <= -1e5 else float(s["slo"][j]),
                None if s["shi"][j] >= 1e5 else float(s["shi"][j]),
            ]
            for j in range(k_cnt)
        }
        lm = np.asarray(s["lm"], dtype=bool)
        ex_idx = [j for j in range(k_cnt) if not lm[j]]
        res = seb_p1.infer(
            artifact=art,
            station_id=str(s["station"]),
            event_date=str(s["day"]),
            evidence_mode="FULL_SAT",
            ordered_buckets=ordered,
            bucket_intervals_c=ivs,
            prior_p0=s["p0_L"],
            p0_mu_c=float(s["p0_mu_c"]),
            excluded_indices=ex_idx,
            is_integer_metar=bool(s["is_integer_metar"]),
            tau=float(s["tau"]),
            post_cut=0.0,
            c_fut_max_c=float(s["c_fut_max_c"]),
            t_dev_c=float(s["t_dev_c"]),
            rmax_c=float(s["rmax_c"]),
            cool_from_peak_c=float(s["cool_from_peak_c"]),
            hours_since_peak=float(s["hours_since_peak"]),
            yday_err_c=float(s["yday_err_c"]),
            shape_spread_c=float(s["shape_spread_c"]),
            crit_trans=float(s["crit_trans"]),
            phi_mean=s["phi_mean"],
            x_scale_ua=s["x_scale_ua"],
            tau_orig=float(s["tau_orig"]),
            local_hour=float(s["local_hour"]),
            hours_to_peak=float(s["hours_to_peak"]),
            m4_convergence_gate=float(s["m4_convergence_gate"]),
            ua_adv_raw=float(s["ua_adv_raw"]),
            raw_slope_anom=float(s["raw_slope_anom"]),
            solar_elev_deg=float(s["solar_elev_deg"]),
            dt_airmass_24h_c=s["dt_airmass_24h_c"],
            wspd_obs_ms=float(s["wspd_obs_ms"]),
            kalman_b_hat=float(s["kalman_b_hat"]),
            kalman_v_hat=float(s["kalman_v_hat"]),
        )
        ps_prod = np.asarray(res["canonical_pseb_vec"], dtype=float)
        p1_prod = np.asarray(res["probabilities_vec"], dtype=float)
        ps_exp = np.asarray(s["expected_f83"]["pseb_vec"], dtype=float)
        p1_exp = np.asarray(s["expected_f83"]["p1_vec"], dtype=float)
        max_ps_err = max(max_ps_err, float(np.max(np.abs(ps_prod - ps_exp))))
        max_p1_err = max(max_p1_err, float(np.max(np.abs(p1_prod - p1_exp))))

        # Hard probability axioms & Axiom-5 SSOT
        if np.any(~lm):
            assert float(np.max(p1_prod[~lm])) == 0.0
            assert float(np.max(ps_prod[~lm])) == 0.0
        assert abs(float(p1_prod.sum()) - 1.0) < 1e-12
        assert abs(float(ps_prod.sum()) - 1.0) < 1e-12
        assert res["kalman_state"]["enabled"] is True

    assert max_ps_err < 1e-12, f"Golden 60 P_seb drift exceeded 1e-12: {max_ps_err:.3e}"
    assert max_p1_err < 1e-12, f"Golden 60 P1 drift exceeded 1e-12: {max_p1_err:.3e}"


def test_v34_35s_poll_10x_idempotency_exact_zero_drift() -> None:
    """Gate 2: 10 consecutive 35s live polls at identical (station, date, obs_ts) have exact 0.0 drift."""
    art = seb_p1.validate_artifact(_load_json(V34_PATH), strict_dual_mode_stage_a=True)
    sc = _make_intraday_scenario()
    ordered, ivs = _sample_buckets_c(14, 24)
    p0 = _gaussian_p0(ordered, ivs, 18.8, 1.35)
    latest_rep = sc["all_reports"][-1]
    # Intentionally inject duplicate reports with identical obs_ts to stress-test deduplication
    dup_reports = list(sc["all_reports"]) + [copy.deepcopy(latest_rep), copy.deepcopy(sc["all_reports"][5])]

    results = []
    for _ in range(10):
        st = seb_p1.build_live_seb_state(
            station_id=sc["station"],
            event_date=sc["event_date"],
            tz_name=sc["tz_name"],
            hour=14,
            c_nat_24h=sc["c24"],
            matched_reports=sc["matched_by_h"],
            forecast_by_hour=sc["fc"],
            swobs_by_hour=sc["swobs"],
            running_max_c=19.0,
            cooling_from_peak_c=1.0,
            hours_since_peak=0.58,
            yday_err_c=1.5,
            shape_spread_c=0.45,
            upper_air_24h=sc["ua_today"],
            yday_upper_air_24h=sc["ua_yday"],
            latest_report=latest_rep,
            latest_local_hour=14.3333,
            all_settling_reports=dup_reports,
            continuous_obs_clock=True,
            feature_profile=seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
        )
        kw = seb_p1.build_canonical_infer_kwargs(
            artifact=art,
            station_id=sc["station"],
            event_date=sc["event_date"],
            evidence_mode="FULL_SAT",
            ordered_buckets=ordered,
            bucket_intervals_c=ivs,
            prior_p0=p0,
            p0_mu_c=18.8,
            excluded_indices=[0, 1, 2, 3, 4],
            seb_state=st,
            rmax_c=19.0,
            cool_from_peak_c=1.0,
            hours_since_peak=0.58,
        )
        results.append(seb_p1.infer(**kw))

    ref = results[0]
    assert ref["kalman_state"]["enabled"] is True
    assert ref["kalman_state"]["n_obs"] == len(sc["all_reports"])
    assert ref["kalman_state"]["last_obs_ts"] is not None
    for r in results[1:]:
        d_ps = float(np.max(np.abs(np.asarray(r["canonical_pseb_vec"]) - np.asarray(ref["canonical_pseb_vec"]))))
        d_p1 = float(np.max(np.abs(np.asarray(r["probabilities_vec"]) - np.asarray(ref["probabilities_vec"]))))
        d_nis = abs(float(r["kalman_state"]["nis_scale"]) - float(ref["kalman_state"]["nis_scale"]))
        assert d_ps == 0.0
        assert d_p1 == 0.0
        assert d_nis == 0.0
        assert r["kalman_state"] == ref["kalman_state"]


def test_v34_h14_cold_start_restart_self_healing_parity() -> None:
    """Gate 3: Cold start at H=14 from intraday history matches continuous H=00..14 run to < 1e-12."""
    art = seb_p1.validate_artifact(_load_json(V34_PATH), strict_dual_mode_stage_a=True)
    p2_params = art["modes"]["FULL_SAT"]["v34_0_p2_kalman_params"]
    sc = _make_intraday_scenario()
    ordered, ivs = _sample_buckets_c(14, 24)
    p0 = _gaussian_p0(ordered, ivs, 18.8, 1.35)

    # 1. Continuous H=00..14 stepped inference (feeding prefix reports chronologically at every step)
    stepped_results = []
    for k in range(len(sc["all_reports"])):
        prefix_all = sc["all_reports"][: k + 1]
        cur = prefix_all[-1]
        dt_loc = cur["valid_at"].astimezone(ZoneInfo(sc["tz_name"]))
        hh = dt_loc.hour
        eff_h = dt_loc.hour + dt_loc.minute / 60.0
        prefix_matched = {h: r for h, r in sc["matched_by_h"].items() if r["valid_at"] <= cur["valid_at"]}
        rmax_k = max(r["values"]["temp_c"] for r in prefix_all)
        cool_k = max(0.0, rmax_k - cur["values"]["temp_c"])
        st_k = seb_p1.build_live_seb_state(
            station_id=sc["station"],
            event_date=sc["event_date"],
            tz_name=sc["tz_name"],
            hour=hh,
            c_nat_24h=sc["c24"],
            matched_reports=prefix_matched,
            forecast_by_hour=sc["fc"],
            swobs_by_hour={h: v for h, v in sc["swobs"].items() if h <= hh},
            running_max_c=rmax_k,
            cooling_from_peak_c=cool_k,
            hours_since_peak=0.58 if k == len(sc["all_reports"]) - 1 else 0.0,
            yday_err_c=1.5,
            shape_spread_c=0.45,
            upper_air_24h=sc["ua_today"],
            yday_upper_air_24h=sc["ua_yday"],
            latest_report=cur,
            latest_local_hour=eff_h,
            all_settling_reports=prefix_all,
            continuous_obs_clock=True,
            feature_profile=seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
        )
        kw_k = seb_p1.build_canonical_infer_kwargs(
            artifact=art,
            station_id=sc["station"],
            event_date=sc["event_date"],
            evidence_mode="FULL_SAT",
            ordered_buckets=ordered,
            bucket_intervals_c=ivs,
            prior_p0=p0,
            p0_mu_c=18.8,
            excluded_indices=[0, 1, 2, 3, 4],
            seb_state=st_k,
            rmax_c=rmax_k,
            cool_from_peak_c=cool_k,
            hours_since_peak=0.58 if k == len(sc["all_reports"]) - 1 else 0.0,
        )
        stepped_results.append(seb_p1.infer(**kw_k))
    res_continuous_h14 = stepped_results[-1]

    # 2. Cold-start daemon at H=14 (shuffled report order, zero prior in-memory process state)
    shuffled_all = list(reversed(sc["all_reports"]))
    cur_h14 = sc["all_reports"][-1]
    dt_h14 = cur_h14["valid_at"].astimezone(ZoneInfo(sc["tz_name"]))
    st_cold = seb_p1.build_live_seb_state(
        station_id=sc["station"],
        event_date=sc["event_date"],
        tz_name=sc["tz_name"],
        hour=14,
        c_nat_24h=sc["c24"],
        matched_reports=sc["matched_by_h"],
        forecast_by_hour=sc["fc"],
        swobs_by_hour=sc["swobs"],
        running_max_c=19.0,
        cooling_from_peak_c=1.0,
        hours_since_peak=0.58,
        yday_err_c=1.5,
        shape_spread_c=0.45,
        upper_air_24h=sc["ua_today"],
        yday_upper_air_24h=sc["ua_yday"],
        latest_report=cur_h14,
        latest_local_hour=dt_h14.hour + dt_h14.minute / 60.0,
        all_settling_reports=shuffled_all,
        continuous_obs_clock=True,
        feature_profile=seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
    )
    kw_cold = seb_p1.build_canonical_infer_kwargs(
        artifact=art,
        station_id=sc["station"],
        event_date=sc["event_date"],
        evidence_mode="FULL_SAT",
        ordered_buckets=ordered,
        bucket_intervals_c=ivs,
        prior_p0=p0,
        p0_mu_c=18.8,
        excluded_indices=[0, 1, 2, 3, 4],
        seb_state=st_cold,
        rmax_c=19.0,
        cool_from_peak_c=1.0,
        hours_since_peak=0.58,
    )
    res_cold_h14 = seb_p1.infer(**kw_cold)

    # 3. Also cross-check against vectorized batch `run_causal_ou2d_kalman`
    series = st_cold["intraday_obs_series"]
    n_s = len(series)
    packed = p2_kf.pack_causal_trajectories(
        np.array([sc["station"]] * n_s, dtype=object),
        np.array([sc["event_date"]] * n_s, dtype=object),
        np.array([int(math.floor(x["eff_h"])) for x in series], dtype=np.int32),
        np.array([float(x["eff_h"]) for x in series], dtype=np.float64),
        np.array([float(x["t_obs_c"]) for x in series], dtype=np.float64),
        np.array([float(x["c_now_c"]) for x in series], dtype=np.float64),
    )
    vec_out = p2_kf.run_causal_ou2d_kalman(
        packed,
        float(p2_params["lam"]),
        float(p2_params["kap"]),
        float(p2_params["s_bet"]),
        float(p2_params["r_obs"]),
        prior_nis_df=float(p2_params["prior_nis_df"]),
    )

    assert float(np.max(np.abs(np.asarray(res_cold_h14["canonical_pseb_vec"]) - np.asarray(res_continuous_h14["canonical_pseb_vec"])))) < 1e-12
    assert float(np.max(np.abs(np.asarray(res_cold_h14["probabilities_vec"]) - np.asarray(res_continuous_h14["probabilities_vec"])))) < 1e-12
    assert abs(float(res_cold_h14["kalman_state"]["b_hat"]) - float(res_continuous_h14["kalman_state"]["b_hat"])) < 1e-12
    assert abs(float(res_cold_h14["kalman_state"]["v_hat"]) - float(res_continuous_h14["kalman_state"]["v_hat"])) < 1e-12
    assert abs(float(res_cold_h14["kalman_state"]["b_hat"]) - float(vec_out["b_hat"][-1])) < 1e-12
    assert abs(float(res_cold_h14["kalman_state"]["v_hat"]) - float(vec_out["v_hat"][-1])) < 1e-12
    assert res_cold_h14["kalman_state"]["n_obs"] == len(sc["all_reports"])


def test_v32_and_v32_1_exact_zero_drift_vs_git_head() -> None:
    """Gate 4: Updated seb_bayes_p1.py is bit-exact 0.0 identical to git HEAD on v32 & v32_1,
    and v34 METAR_ONLY_NO_SAT (`v32_1_legacy`) matches v32_1 METAR_ONLY_NO_SAT to exact 0.0."""
    head_src = subprocess.check_output(
        ["git", "show", "HEAD:bayes_basket_target/seb_bayes_p1.py"],
        cwd=str(ROOT),
        text=True,
    )
    head_mod = types.ModuleType("bayes_basket_target._head_seb_bayes_p1")
    head_mod.__package__ = "bayes_basket_target"
    head_mod.__file__ = str(ROOT / "bayes_basket_target" / "seb_bayes_p1.py")
    sys.modules[head_mod.__name__] = head_mod
    try:
        exec(compile(head_src, "HEAD:bayes_basket_target/seb_bayes_p1.py", "exec"), head_mod.__dict__)
    finally:
        sys.modules.pop(head_mod.__name__, None)

    art_v32_1 = seb_p1.validate_artifact(_load_json(V32_1_PATH))
    art_v32 = seb_p1.validate_artifact(_load_json(V32_PATH))
    art_v34 = seb_p1.validate_artifact(_load_json(V34_PATH))

    ordered, ivs = _sample_buckets_c(12, 24)
    p0 = _gaussian_p0(ordered, ivs, 18.2, 1.35)
    phi = [0.0] * 29
    phi[0] = 0.25
    phi[5] = 0.72
    phi[7] = 0.35
    phi[16] = 0.42
    phi[24] = 0.18
    phi[27] = 0.40
    phi[28] = 0.30
    xsc_ua = [0.15, 0.22, 0.0, 0.10, 0.08, 0.10, 0.0]

    common_frames = [
        dict(
            station_id="NZWN", event_date="2026-12-20", is_integer_metar=True,
            tau=0.66, tau_orig=0.68, c_fut_max_c=19.1, t_dev_c=-0.95, rmax_c=18.0,
            cool_from_peak_c=0.5, hours_since_peak=0.8, yday_err_c=1.6,
            shape_spread_c=0.45, crit_trans=0.3, local_hour=14.2, hours_to_peak=-1.1,
            m4_convergence_gate=0.65, dt_airmass_24h_c=-5.2, wspd_obs_ms=9.4,
        ),
        dict(
            station_id="KDEN", event_date="2026-11-12", is_integer_metar=False,
            tau=0.42, tau_orig=0.42, c_fut_max_c=17.8, t_dev_c=0.45, rmax_c=16.5,
            cool_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=-1.2,
            shape_spread_c=0.60, crit_trans=0.15, local_hour=11.5, hours_to_peak=2.4,
            m4_convergence_gate=0.20, dt_airmass_24h_c=-4.1, wspd_obs_ms=6.0,
        ),
    ]

    for art in (art_v32_1, art_v32):
        for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            for fr in common_frames:
                kw = dict(
                    artifact=art,
                    evidence_mode=mode,
                    ordered_buckets=ordered,
                    bucket_intervals_c=ivs,
                    prior_p0=p0,
                    p0_mu_c=18.2,
                    excluded_indices=[0, 1, 2],
                    post_cut=0.0,
                    phi_mean=phi,
                    x_scale_ua=xsc_ua,
                    **fr,
                )
                r_new = seb_p1.infer(**kw)
                r_old = head_mod.infer(**kw)
                assert r_new["probabilities_vec"] == r_old["probabilities_vec"]
                assert r_new["canonical_pseb_vec"] == r_old["canonical_pseb_vec"]
                assert r_new["mu_fut_c"] == r_old["mu_fut_c"]
                assert r_new["sigma_fut_eff_c"] == r_old["sigma_fut_eff_c"]
                assert r_new["rho_effective"] == r_old["rho_effective"]
                assert "kalman_state" not in r_new

    # Also verify v34 METAR_ONLY_NO_SAT (`v32_1_legacy`) matches v32_1 METAR_ONLY_NO_SAT to exact 0.0
    for fr in common_frames:
        kw_base = dict(
            evidence_mode="METAR_ONLY_NO_SAT",
            ordered_buckets=ordered,
            bucket_intervals_c=ivs,
            prior_p0=p0,
            p0_mu_c=18.2,
            excluded_indices=[0, 1, 2],
            post_cut=0.0,
            phi_mean=phi,
            x_scale_ua=xsc_ua,
            **fr,
        )
        r_v321_mo = seb_p1.infer(artifact=art_v32_1, **kw_base)
        r_v34_mo = seb_p1.infer(artifact=art_v34, **kw_base)
        assert r_v34_mo["probabilities_vec"] == r_v321_mo["probabilities_vec"]
        assert r_v34_mo["canonical_pseb_vec"] == r_v321_mo["canonical_pseb_vec"]
        assert r_v34_mo["kalman_state"]["enabled"] is False


def test_fit_seb_bayes_p1_has_no_legacy_v13_v14_overwrite_trap() -> None:
    """Gate 5: Confirm scripts/fit_seb_bayes_p1.py contains zero silent xsc_v13 / phi_base cache overwrites."""
    src = (ROOT / "scripts" / "fit_seb_bayes_p1.py").read_text(encoding="utf-8")
    assert 'v13_p["xsc_v13"]' not in src
    assert "v13_p['xsc_v13']" not in src
    assert 'v14_p["phi_base"]' not in src
    assert "v14_p['phi_base']" not in src
    assert "xsc_v13" not in src
    assert "phi_base" not in src


def test_v34_clean_physics_invariants_and_awc_parallel_lines_preserved() -> None:
    """Verify T1-2/T1-5/T1-7/T3-2/T3-3 unit invariants and awc_meteorology parallel-session preservation."""
    # T1-2 calm breakup feasibility == 0.0
    assert seb_p1.v34_compute_breakup_feasibility(50.0, 10.0, 12.0, 8.0, 0.0, 0.0) == 0.0
    assert seb_p1.v34_compute_breakup_feasibility(50.0, 10.0, 12.0, 8.0, 0.0, None) == 0.0
    assert 0.0 < seb_p1.v34_compute_breakup_feasibility(50.0, 10.0, 8.0, 4.0, -4.0, 8.0) <= 1.0
    # T1-5 continuous solar geometry
    assert seb_p1.v34_compute_phi28_solar_geom_factor(45.0, 45.0) == pytest.approx(0.0, abs=1e-12)
    assert seb_p1.v34_compute_phi28_solar_geom_factor(0.0, 45.0) == pytest.approx(1.0, abs=1e-12)
    # T1-7 unified snow/frozen detection
    assert seb_p1.v34_report_has_frozen_or_snow({"full_metar_16cat": {"has_frozen": True}}) is True
    assert seb_p1.v34_report_has_frozen_or_snow({"full_metar_16cat": {"wx_tokens": ["VCSN"]}}) is False
    assert seb_p1.v34_report_has_frozen_or_snow({"full_metar_16cat": {"wx_tokens": ["-SN"]}}) is True
    # T3-2 ISA density ratio
    assert seb_p1.v34_compute_density_ratio(0.0) == pytest.approx(1.0, abs=1e-12)
    assert seb_p1.v34_compute_density_ratio(1650.0) == pytest.approx(math.exp(-1650.0 / 8434.5), abs=1e-12)
    # T3-3 Legendre rem pair
    r1, r2 = seb_p1.v34_compute_legendre_rem(0.4)
    assert r1 == pytest.approx(0.4, abs=1e-12)
    assert r2 == pytest.approx(0.24, abs=1e-12)
    # Parallel session awc_meteorology preservation
    awc_src = (ROOT / "bayes_basket_target" / "awc_meteorology.py").read_text(encoding="utf-8")
    assert "_AUTO_CLOUD_UNKNOWN" in awc_src
    assert "_FULL_AUTO_CLOUD_UNKNOWN_RE" in awc_src
    dec = awc_met.decode_metar_physics("METAR EHAM 201200Z 22010KT 9999 ////// 08/05 Q1015")
    assert "AUTO_CLOUD_GROUP_UNRESOLVED_PRESERVED_AS_NONE" in json.dumps(dec)
