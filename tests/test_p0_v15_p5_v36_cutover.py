"""Cutover regression contracts for P0 v15 (R9_TRUE_HSURF) + P5 Clean 24h Curve + Stage-A/B v36 (Arm_EF_COMBO)."""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import listing_forecast_f_terrain as terrain
from bayes_basket_target import mos_native_shape as M
from bayes_basket_target import native_ensemble_oos as NOOS
from bayes_basket_target import p0_ngr as NGR
from bayes_basket_target import p5_clean_curve_v15 as P5
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError, P0_MOS_POSTERIOR_VERSION
from bayes_basket_target.current_model_scope import event_floor, version_scope

ROOT = Path(__file__).resolve().parents[1]


def test_contract1_backfill_clock_hygiene() -> None:
    eff_bf = NOOS.apply_backfill_clock_hygiene(
        system_id="NOAA_MLWP_AURO_IFS_025",
        run_init_utc="2026-11-10T00:00:00Z",
        knowable_at_utc="2026-11-10T08:27:36Z",
        archive_query_at_utc="2026-11-15T04:00:00Z",
        live_lag_floor_h=11.17,
    )
    dt_bf = datetime.fromisoformat(eff_bf.replace("Z", "+00:00"))
    dt_10z = datetime(2026, 11, 10, 10, 0, 0, tzinfo=timezone.utc)
    assert dt_bf > dt_10z
    assert abs((dt_bf - datetime(2026, 11, 10, 0, 0, 0, tzinfo=timezone.utc)).total_seconds() / 3600.0 - 11.17) < 1e-4

    eff_live = NOOS.apply_backfill_clock_hygiene(
        system_id="UKMO_GLOBAL_10KM_NATIVE_POINT",
        run_init_utc="2026-11-10T00:00:00Z",
        knowable_at_utc="2026-11-10T05:45:00Z",
        archive_query_at_utc="2026-11-10T05:46:00Z",
        live_lag_floor_h=8.50,
    )
    assert eff_live == "2026-11-10T05:45:00Z"


def test_contract2_p1_cloudy_asymmetry_and_analytic_grad() -> None:
    dz_table = {
        "IFS_HRES": {"KDEN": 5.0},
        "GFS": {"KDEN": 5.0},
        **{f"FAM:{fam}": {"KDEN": 5.0} for fam in NGR.FAMILIES},
    }
    for r_sun in (2.5, 1.0, 0.2, 0.0):
        val = NGR.compute_cloudy_lapse_rad_scalar(
            station_id="KDEN",
            rad_eff=r_sun,
            det_products_present=("IFS_HRES", "GFS"),
            seated_families=NGR.FAMILIES,
            family_prior_weights=[1.0] * len(NGR.FAMILIES),
            dz_table=dz_table,
        )
        assert val == 0.0

    v_c1 = NGR.compute_cloudy_lapse_rad_scalar(
        station_id="KDEN",
        rad_eff=-0.5,
        det_products_present=("IFS_HRES", "GFS"),
        seated_families=NGR.FAMILIES,
        family_prior_weights=[1.0] * len(NGR.FAMILIES),
        dz_table=dz_table,
    )
    v_c2 = NGR.compute_cloudy_lapse_rad_scalar(
        station_id="KDEN",
        rad_eff=-2.0,
        det_products_present=("IFS_HRES", "GFS"),
        seated_families=NGR.FAMILIES,
        family_prior_weights=[1.0] * len(NGR.FAMILIES),
        dz_table=dz_table,
    )
    assert v_c1 < 0.0 and v_c2 < v_c1

    # Verify exact analytic gradient on beta_lapse_rad slot (index MU_LAPSE_RAD_IDX)
    rng = np.random.default_rng(20261224)
    n, K, nf = 12, 7, len(NGR.FAMILIES)
    m = rng.normal(18.0, 1.5, (n, nf))
    s = rng.uniform(0.7, 1.4, (n, nf))
    has = np.ones((n, nf), bool)
    F = rng.normal(18.0, 1.5, n)
    Z = np.log(rng.uniform(0.3, 1.0, n) + 0.2)
    L = rng.uniform(-0.8, 0.8, n)
    rad = rng.normal(-0.5, 1.0, n)
    edges = np.array([15.5, 16.5, 17.5, 18.5, 19.5, 20.5])
    tlo = np.tile(np.concatenate([[-np.inf], edges]), (n, 1))
    thi = np.tile(np.concatenate([edges, [np.inf]]), (n, 1))
    mask = np.ones((n, K), bool)
    win = rng.integers(1, K - 1, n)
    lapse_rad = rng.normal(-0.4, 0.6, n)

    th = NGR.initial_theta()
    th[NGR.MU_LAPSE_RAD_IDX] = 0.22
    loss0, grad = NGR.logscore_and_grad(
        th, m=m, s=s, has=has, F=F, Z=Z, L=L, rad=rad, tlo=tlo, thi=thi, mask=mask, win=win,
        reg_l2=NGR.THETA_REG_VEC, lapse_rad=lapse_rad,
    )
    eps = 1e-6
    th_p = th.copy()
    th_p[NGR.MU_LAPSE_RAD_IDX] += eps
    th_m = th.copy()
    th_m[NGR.MU_LAPSE_RAD_IDX] -= eps
    lp, _ = NGR.logscore_and_grad(
        th_p, m=m, s=s, has=has, F=F, Z=Z, L=L, rad=rad, tlo=tlo, thi=thi, mask=mask, win=win,
        reg_l2=NGR.THETA_REG_VEC, lapse_rad=lapse_rad,
    )
    lm, _ = NGR.logscore_and_grad(
        th_m, m=m, s=s, has=has, F=F, Z=Z, L=L, rad=rad, tlo=tlo, thi=thi, mask=mask, win=win,
        reg_l2=NGR.THETA_REG_VEC, lapse_rad=lapse_rad,
    )
    fd = (lp - lm) / (2.0 * eps)
    assert math.isfinite(loss0)
    assert abs(float(grad[NGR.MU_LAPSE_RAD_IDX]) - fd) < 1e-6


def test_contract3_p5_zero_gibbs_ringing_and_dual_anchor_closure() -> None:
    # Cold-front plateau -> cliff -> flat floor must have strictly 0.000000 C Gibbs overshoot
    xs = np.array([0.0, 3.0, 6.0, 9.0, 12.0, 15.0, 18.0, 21.0])
    ys = np.array([20.0, 20.0, 20.0, 12.0, 8.0, 8.0, 8.0, 8.0])
    qx = np.arange(24, dtype=float)
    out = P5.guarded_cubic_spline_eval(xs, ys, qx)
    assert float(np.max(out)) <= 20.0 + 1e-12
    assert float(np.min(out)) >= 8.0 - 1e-12

    # Build V4_P5 native shape with Charter 267 (ARPEGE rejected/ignored, strict re-zeroing)
    t0 = datetime(2026, 11, 10, 0, 0, tzinfo=timezone.utc)
    hourly_a = {
        (t0 + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ"): 15.0 + 6.0 * math.sin(math.pi * max(0, h - 6) / 14.0)
        for h in range(0, 24, 3)
    }
    hourly_b = {
        (t0 + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ"): 14.0 + 5.5 * math.sin(math.pi * max(0, h - 5) / 14.0)
        for h in range(0, 24)
    }
    runs = [
        {
            "station_id": "EGLC",
            "target_local_date": "2026-11-10",
            "ensemble_system_id": "ECMWF_IFS_HRES_NATIVE_POINT",
            "run_init_utc": "2026-11-09T12:00:00Z",
            "knowable_at_utc": "2026-11-09T18:00:00Z",
            "hourly_c_json": json.dumps(hourly_a),
            "content_sha256": "a" * 64,
        },
        {
            "station_id": "EGLC",
            "target_local_date": "2026-11-10",
            "ensemble_system_id": "UKMO_GLOBAL_10KM_NATIVE_POINT",
            "run_init_utc": "2026-11-09T12:00:00Z",
            "knowable_at_utc": "2026-11-09T18:00:00Z",
            "hourly_c_json": json.dumps(hourly_b),
            "content_sha256": "b" * 64,
        },
        {
            "station_id": "EGLC",
            "target_local_date": "2026-11-10",
            "ensemble_system_id": "METEOFRANCE_ARPEGE_GLOBAL_POINT",
            "run_init_utc": "2026-11-09T12:00:00Z",
            "knowable_at_utc": "2026-11-09T18:00:00Z",
            "hourly_c_json": json.dumps(hourly_b),
            "content_sha256": "c" * 64,
        },
    ]
    doc = M.build_native_shape_from_runs(
        runs,
        station_id="EGLC",
        event_date="2026-11-10",
        settlement_timezone="UTC",
        as_of_utc="2026-11-10T08:00:00Z",
        computed_at_utc="2026-11-10T08:00:00Z",
        aggregation_mode=M.SHAPE_AGGREGATION_DELTA_STITCH_V4_P5,
    )
    assert "ARPEGE" not in doc["systems_used"]
    assert abs(max(doc["shape_c_24"])) < 1e-12
    M.validate_native_shape_evidence(
        doc,
        station_id="EGLC",
        event_date="2026-11-10",
        settlement_timezone="UTC",
        as_of_utc="2026-11-10T08:00:00Z",
        computed_at_utc="2026-11-10T08:00:00Z",
    )

    ref = {
        "ordered_buckets": ["18°C", "19°C", "20°C"],
        "bucket_intervals_c": {"18°C": [None, 18.5], "19°C": [18.5, 19.5], "20°C": [19.5, None]},
        "probabilities": {"18°C": 0.2, "19°C": 0.5, "20°C": 0.3},
        "p0_ngr_mu_c": 19.42,
    }
    e_p0 = M.p0_discrete_mean_c(ref)
    anchor = M.p0_curve_anchor_c(ref, shape_aggregation_mode=M.SHAPE_AGGREGATION_DELTA_STITCH_V4_P5)
    c_24 = [anchor + s for s in doc["shape_c_24"]]
    assert abs(e_p0 - max(c_24)) < 1e-12


def test_contract4_v15_schema_guard_and_terrain_v2() -> None:
    assert NGR.RULE_VERSION == "p0_ngr_v15"
    assert NGR.N_THETA == len(NGR.FAMILIES) + 24
    t2 = terrain.read(terrain.TERRAIN_PATH_V2)
    assert t2 is not None and t2["schema"] == "listing_forecast_f_terrain_v2"
    for fam, sid in NGR.ENSEMBLE_TERRAIN_SYSTEM_BY_FAMILY.items():
        if fam != "GOOGLE_WN3":
            assert sid in t2["systems"], f"Missing native ensemble HSURF for {fam}"

    th = [round(float(x), 6) for x in NGR.initial_theta()]
    th[NGR.MU_LAPSE_RAD_IDX] = 0.12
    good = {
        "schema": NGR.FIT_SCHEMA,
        "theta_dim": len(th),
        "theta_names": list(NGR.THETA_NAMES),
        "theta_named": dict(zip(NGR.THETA_NAMES, th)),
        "theta": th,
    }
    assert NGR.validate_v15_fit_artifact(good)
    bad_len = dict(good, theta=th[:-1])
    assert not NGR.validate_v15_fit_artifact(bad_len)
    bad_sign = dict(good, theta=th[:-1] + [-0.05], theta_named={**good["theta_named"], "beta_lapse_rad": -0.05})
    assert not NGR.validate_v15_fit_artifact(bad_sign)


def test_contract5_v36_arm_ef_and_sealed_artifact() -> None:
    phi = [1.0] * 29
    out = seb_p1.v36_apply_arm_ef_transforms(phi, rh_obs_pct=50.0, sw_day_scale=0.5)
    assert abs(out[4] - (0.5 ** 4)) < 1e-12
    assert abs(out[0] - 2.0) < 1e-12
    out_fb = seb_p1.v36_apply_arm_ef_transforms(phi, rh_obs_pct=None, sw_day_scale=0.05)
    assert abs(out_fb[4] - (0.75 ** 4)) < 1e-12
    assert abs(out_fb[0] - (1.0 / 0.15)) < 1e-12

    art_path = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36.json"
    doc = json.loads(art_path.read_text(encoding="utf-8"))
    seb_p1.validate_artifact(doc, expected_sha256=doc["content_sha256"], strict_dual_mode_stage_a=True)
    assert doc["schema"] == seb_p1.ARTIFACT_SCHEMA_V36
    assert doc["posterior_version"] == P0_MOS_POSTERIOR_VERSION == "p0_seb_bayes_v36"
    assert doc["feature_profile"] == seb_p1.V36_FEATURE_PROFILE
    assert doc["shape_aggregation_mode"] == seb_p1.V36_SHAPE_AGGREGATION_MODE
    expected_rule = (NGR.load_fit_artifact() or {}).get("rule") or NGR.RULE_VERSION
    assert version_scope() == {"p0_ngr_rule": expected_rule, "p1_posterior_version": "p0_seb_bayes_v36"}
    assert event_floor() == ("2026-12-24" if expected_rule == "p0_ngr_v16" else "2026-12-23")
