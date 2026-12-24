"""Unit tests for P0 v16 production cutover (L0: surgical S3b soft-cap, full-day guard, pointer, Arm-04 closure)."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import mos_native_shape as MNS
from bayes_basket_target import native_ensemble_oos as OOS
from bayes_basket_target import native_ensemble_p0 as NP0
from bayes_basket_target import p0_ngr as NGR
from bayes_basket_target import p5_clean_curve_v15 as P5
from bayes_basket_target.contracts import ContractError


def _make_fit(schema: str = NGR.FIT_SCHEMA_V16) -> dict:
    th = [0.0] * NGR.N_THETA
    th[len(NGR.FAMILIES) + 5] = 1.0
    th[len(NGR.FAMILIES) + 9] = 2.0
    rule = NGR.RULE_VERSION_V16 if schema == NGR.FIT_SCHEMA_V16 else NGR.RULE_VERSION
    payload = {
        "schema": schema,
        "schema_version": rule,
        "rule": rule,
        "fitted_at_utc": "2026-12-24T00:00:00Z",
        "families": list(NGR.FAMILIES),
        "theta_dim": len(th),
        "theta_names": list(NGR.THETA_NAMES),
        "theta_named": dict(zip(NGR.THETA_NAMES, th)),
        "theta": th,
        "bias": {p: 0.0 for p in NGR.DET_PRODUCTS},
        "station_bias": {},
        "station_mae": {},
        "fleet_mae": {},
        "walk_forward": {"verdict": "PASS", "n_days": 45, "n": 6000},
    }
    if schema == NGR.FIT_SCHEMA_V16:
        payload["half_bucket_llshift_soft_cap_c"] = NGR.HALF_BUCKET_LLSHIFT_SOFT_CAP_C
        payload["full_day_ensemble_guard"] = True
        payload["arm04_curve_rule"] = P5.ARM04_CURVE_RULE
    return payload


def _simple_ladder() -> tuple[list[str], dict[str, tuple[float | None, float | None]]]:
    ordered = [f"{t}C" for t in range(0, 12)]
    intervals: dict[str, tuple[float | None, float | None]] = {}
    for i, lbl in enumerate(ordered):
        lo = None if i == 0 else float(i) - 0.5
        hi = None if i == len(ordered) - 1 else float(i) + 0.5
        intervals[lbl] = (lo, hi)
    return ordered, intervals


def _gaussian_bucket_probs(
    ordered: list[str],
    intervals: dict[str, tuple[float | None, float | None]],
    mu: float,
    sd: float,
) -> dict[str, float]:
    def _phi(z: float) -> float:
        return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))

    out: dict[str, float] = {}
    for k in ordered:
        lo, hi = intervals[k]
        p_lo = 0.0 if lo is None else _phi((lo - mu) / sd)
        p_hi = 1.0 if hi is None else _phi((hi - mu) / sd)
        out[k] = max(p_hi - p_lo, 1e-6)
    tot = sum(out.values())
    return {k: v / tot for k, v in out.items()}


def test_half_bucket_soft_cap_llshift_math():
    assert NGR.HALF_BUCKET_LLSHIFT_SOFT_CAP_C == pytest.approx(0.40)
    assert NGR.RULE_VERSION == "p0_ngr_v15"
    assert NGR.RULE_VERSION_V16 == "p0_ngr_v16"
    assert NGR.FIT_SCHEMA == "bayes_basket_target_p0_ngr_fit_v15"
    assert NGR.FIT_SCHEMA_V16 == "bayes_basket_target_p0_ngr_fit_v16"
    assert NGR.FIT_SCHEMA_V16 in NGR.SUPPORTED_FIT_SCHEMAS

    # Antisymmetry, exact formula, saturation < 0.40, small-x linearity
    assert NGR.soft_cap_llshift_c(0.0) == 0.0
    for x in (0.05, 0.20, 0.40, 1.25, 3.0):
        expected = 0.40 * math.tanh(x / 0.40)
        assert NGR.soft_cap_llshift_c(x) == pytest.approx(expected, rel=1e-12)
        assert NGR.soft_cap_llshift_c(-x) == pytest.approx(-expected, rel=1e-12)
        assert abs(NGR.soft_cap_llshift_c(x)) < 0.40
    # Strict monotonicity
    xs = [-2.5, -1.0, -0.4, -0.1, 0.0, 0.1, 0.4, 1.0, 2.5]
    ys = [NGR.soft_cap_llshift_c(x) for x in xs]
    assert all(ys[i] < ys[i + 1] for i in range(len(ys) - 1))
    # Non-finite fails safe to 0.0
    assert NGR.soft_cap_llshift_c(float("nan")) == 0.0
    assert NGR.soft_cap_llshift_c(float("inf")) == 0.0


def test_is_full_day_ensemble_run_contract():
    # EFHK (Europe/Helsinki, UTC+2 in winter): 2026-12-09 local 00:00 == 2026-12-08T22:00:00Z
    assert NGR.is_full_day_ensemble_run("2026-12-08T18:00:00Z", "2026-12-09", "Europe/Helsinki") is True
    assert NGR.is_full_day_ensemble_run("2026-12-08T22:00:00Z", "2026-12-09", "Europe/Helsinki") is True
    assert NGR.is_full_day_ensemble_run("2026-12-09T00:00:00Z", "2026-12-09", "Europe/Helsinki") is False
    assert NGR.is_full_day_ensemble_run("2026-12-09T06:00:00Z", "2026-12-09", "Europe/Helsinki") is False

    # KAUS (America/Chicago, UTC-6 in winter): 2026-12-22 local 00:00 == 2026-12-22T06:00:00Z
    assert NGR.is_full_day_ensemble_run("2026-12-22T06:00:00Z", "2026-12-22", "America/Chicago") is True
    assert NGR.is_full_day_ensemble_run("2026-12-22T12:00:00Z", "2026-12-22", "America/Chicago") is False

    # ZUUU (Asia/Shanghai, UTC+8): 2026-12-22 local 00:00 == 2026-12-21T16:00:00Z
    assert NGR.is_full_day_ensemble_run("2026-12-21T12:00:00Z", "2026-12-22", "Asia/Shanghai") is True
    assert NGR.is_full_day_ensemble_run("2026-12-21T18:00:00Z", "2026-12-22", "Asia/Shanghai") is False

    # Naive / empty / invalid timestamps fail closed
    assert NGR.is_full_day_ensemble_run(None, "2026-12-22", "UTC") is False
    assert NGR.is_full_day_ensemble_run("", "2026-12-22", "UTC") is False
    assert NGR.is_full_day_ensemble_run("2026-12-21T18:00:00", "2026-12-22", "UTC") is False
    assert NGR.is_full_day_ensemble_run(datetime(2026, 12, 21, 18, 0), "2026-12-22", "UTC") is False
    assert NGR.is_full_day_ensemble_run(
        datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc), "2026-12-22", "UTC",
    ) is True


def test_pointer_resolution_precedence_and_30s_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    legacy_path = tmp_path / "p0_ngr_fit.json"
    v16_path = tmp_path / "p0_ngr_fit_v16.json"
    explicit_path = tmp_path / "explicit_fit.json"
    pointer_path = tmp_path / "p0_ngr_active_pointer.json"

    legacy_path.write_text(json.dumps(_make_fit(NGR.FIT_SCHEMA)), encoding="utf-8")
    v16_path.write_text(json.dumps(_make_fit(NGR.FIT_SCHEMA_V16)), encoding="utf-8")
    explicit_path.write_text(json.dumps(_make_fit(NGR.FIT_SCHEMA)), encoding="utf-8")

    monkeypatch.delenv("PM_P0_NGR_FIT_PATH", raising=False)
    monkeypatch.delenv("PM_P0_NGR_FIT", raising=False)
    monkeypatch.setattr(NGR, "_DEFAULT_FIT_ARTIFACT_PATH", legacy_path)
    monkeypatch.setattr(NGR, "FIT_ARTIFACT_PATH", legacy_path)
    monkeypatch.setattr(NGR, "ACTIVE_POINTER_PATH", pointer_path)
    NGR._FIT_CACHE.clear()

    # 1. Without pointer -> legacy v15
    assert NGR.resolve_active_fit_artifact_path() == legacy_path
    loaded = NGR.load_fit_artifact()
    assert loaded is not None and loaded["schema"] == NGR.FIT_SCHEMA

    # 2. Atomic pointer flip -> v16 immediately (no stale cache!)
    pointer_path.write_text(
        json.dumps({"active_namespace": "p0_ngr_v16", "artifact_path": str(v16_path)}),
        encoding="utf-8",
    )
    assert NGR.resolve_active_fit_artifact_path() == v16_path
    loaded_v16 = NGR.load_fit_artifact()
    assert loaded_v16 is not None and loaded_v16["schema"] == NGR.FIT_SCHEMA_V16

    # 3. Env override beats pointer
    monkeypatch.setenv("PM_P0_NGR_FIT_PATH", str(legacy_path))
    assert NGR.resolve_active_fit_artifact_path() == legacy_path
    loaded_env = NGR.load_fit_artifact()
    assert loaded_env is not None and loaded_env["schema"] == NGR.FIT_SCHEMA

    # 4. Explicit path arg beats env override
    assert NGR.resolve_active_fit_artifact_path(explicit_path) == explicit_path

    # 5. 30s rollback: clear env and delete pointer -> instantly back to legacy v15
    monkeypatch.delenv("PM_P0_NGR_FIT_PATH")
    pointer_path.unlink()
    assert NGR.resolve_active_fit_artifact_path() == legacy_path
    loaded_rb = NGR.load_fit_artifact()
    assert loaded_rb is not None and loaded_rb["schema"] == NGR.FIT_SCHEMA


def test_v16_fit_validation_and_serve_full_day_guard():
    fit_v16 = _make_fit(NGR.FIT_SCHEMA_V16)
    assert NGR.validate_v16_fit_artifact(fit_v16) is True
    assert NGR.validate_v15_fit_artifact(fit_v16) is False

    bad_cap = dict(fit_v16, half_bucket_llshift_soft_cap_c=0.0)
    assert NGR.validate_v16_fit_artifact(bad_cap) is False
    bad_cap_hi = dict(fit_v16, half_bucket_llshift_soft_cap_c=1.5)
    assert NGR.validate_v16_fit_artifact(bad_cap_hi) is False
    bad_guard = dict(fit_v16, full_day_ensemble_guard="yes")
    assert NGR.validate_v16_fit_artifact(bad_guard) is False

    ordered, intervals = _simple_ladder()
    sys_probs = {
        "ECMWF_IFS_ENS_OPEN_PF50": _gaussian_bucket_probs(ordered, intervals, 5.0, 1.0),
        "DWD_ICON_GLOBAL_EPS": _gaussian_bucket_probs(ordered, intervals, 1.5, 0.8),
    }
    fam_by_sys = {
        "ECMWF_IFS_ENS_OPEN_PF50": "ECMWF",
        "DWD_ICON_GLOBAL_EPS": "DWD_ICON_EPS",
    }
    det = {
        "systems": {
            "IFS_HRES": {"day_max_c": 5.0},
            "GFS": {"day_max_c": 5.1},
            "ICON_GLOBAL": {"day_max_c": 4.9},
        }
    }

    # EFHK 2026-12-09: DWD_ICON 06Z is post-midnight truncated (1.5 C), ECMWF 18Z prev day is full-day (5.0 C)
    probs, receipt = NGR.serve(
        ordered=ordered,
        intervals=intervals,
        system_probabilities=sys_probs,
        family_by_system=fam_by_sys,
        deterministic=det,
        hours_to_settlement=10.0,
        radiation_standardised=0.0,
        fit=fit_v16,
        station_id="EFHK",
        run_init_utc_by_system={
            "ECMWF_IFS_ENS_OPEN_PF50": "2026-12-08T18:00:00Z",
            "DWD_ICON_GLOBAL_EPS": "2026-12-09T06:00:00Z",
        },
        event_date="2026-12-09",
        settlement_timezone="Europe/Helsinki",
    )
    assert receipt["rule"] == NGR.RULE_VERSION_V16
    assert receipt["full_day_ensemble_guard"] is True
    assert receipt["half_bucket_llshift_soft_cap_c"] == pytest.approx(0.40)
    assert receipt["post_midnight_filtered_systems"] == ["DWD_ICON_GLOBAL_EPS"]
    assert "DWD_ICON_EPS" not in receipt["family_moments"]
    assert "ECMWF" in receipt["family_moments"]
    assert abs(sum(probs.values()) - 1.0) < 1e-6

    # All systems post-midnight -> fail closed
    with pytest.raises(ContractError, match="FAIL_CLOSED_NO_P0:p0_ngr_NO_SEATED_FAMILY"):
        NGR.serve(
            ordered=ordered,
            intervals=intervals,
            system_probabilities=sys_probs,
            family_by_system=fam_by_sys,
            deterministic=det,
            hours_to_settlement=10.0,
            radiation_standardised=0.0,
            fit=fit_v16,
            station_id="EFHK",
            run_init_utc_by_system={
                "ECMWF_IFS_ENS_OPEN_PF50": "2026-12-09T00:00:00Z",
                "DWD_ICON_GLOBAL_EPS": "2026-12-09T06:00:00Z",
            },
            event_date="2026-12-09",
            settlement_timezone="Europe/Helsinki",
        )


def test_surgical_s3b_soft_cap_in_oos_and_native_p0():
    # Constant form with large logloss_shift_c = +1.20 C
    params_const = {"correction_form": "constant", "bias_c": 2.0, "logloss_shift_c": 1.20}
    assert OOS._resolved_bias_c(10.0, params_const) == pytest.approx(2.0)
    expected_delta = 0.40 * math.tanh(1.20 / 0.40) - 1.20
    assert OOS._resolved_bias_c(10.0, params_const, soft_cap_llshift_c=0.40) == pytest.approx(2.0 + expected_delta)

    # Binned level_terciles_v1 form preserves tercile bin and soft-caps ONLY logloss_shift_c
    params_binned = {
        "correction_form": OOS.BIAS_CORRECTION_FORM,
        "bias_c": 1.0,
        "bias_bin_cuts_c": [5.0, 15.0],
        "bias_bin_shifts_c": [-0.5, 0.8, 1.9],
        "logloss_shift_c": -1.50,
    }
    assert OOS._resolved_bias_c(10.0, params_binned) == pytest.approx(0.8)
    expected_delta_neg = 0.40 * math.tanh(-1.50 / 0.40) - (-1.50)
    assert OOS._resolved_bias_c(10.0, params_binned, soft_cap_llshift_c=0.40) == pytest.approx(0.8 + expected_delta_neg)

    # _calibrated_system_probability shifts the centre by exact surgical delta
    ordered, intervals = _simple_ladder()
    vals = [4.0, 4.5, 5.0, 5.5, 6.0]
    p_leg = NP0._calibrated_system_probability(
        values=vals,
        intervals=intervals,
        bias_parameters=params_const,
        spread_parameters={"spread_factor": 1.0},
        reliability_parameters={"reliability_weight": 1.0, "climate_samples_c": vals},
    )
    p_v16 = NP0._calibrated_system_probability(
        values=vals,
        intervals=intervals,
        bias_parameters=params_const,
        spread_parameters={"spread_factor": 1.0},
        reliability_parameters={"reliability_weight": 1.0, "climate_samples_c": vals},
        soft_cap_llshift_c=0.40,
    )
    # Positive ll_shift=+1.20 capped down to ~+0.398 -> v16 mean shifts cooler than legacy
    mean_leg = sum(i * p_leg[k] for i, k in enumerate(ordered))
    mean_v16 = sum(i * p_v16[k] for i, k in enumerate(ordered))
    assert mean_v16 < mean_leg - 0.5


def test_arm04_closed_curve_24h_zero_closure():
    # Build synthetic diurnal shape from WN3_0P05 + UKMO_GLOBAL under SHAPE_AGGREGATION_DELTA_STITCH_V4_P5
    day = "2026-12-22"
    tz = "UTC"
    hours = [f"2026-12-22T{h:02d}:00:00Z" for h in range(24)]
    wn3_curve = {ts: round(10.0 + 6.0 * math.sin((h - 6) * math.pi / 16.0), 3) for h, ts in enumerate(hours)}
    ukmo_curve = {ts: round(10.5 + 5.8 * math.sin((h - 7) * math.pi / 16.0), 3) for h, ts in enumerate(hours)}
    runs = [
        {
            "station_id": "EGLC",
            "target_local_date": day,
            "ensemble_system_id": NGR.SYSTEM_IDS["WN3_0P05"],
            "run_init_utc": "2026-12-21T18:00:00Z",
            "knowable_at_utc": "2026-12-21T21:00:00Z",
            "content_sha256": "a" * 64,
            "hourly_c_json": json.dumps(wn3_curve),
        },
        {
            "station_id": "EGLC",
            "target_local_date": day,
            "ensemble_system_id": P5.UKMO_SYSTEM_ID,
            "run_init_utc": "2026-12-21T18:00:00Z",
            "knowable_at_utc": "2026-12-21T21:30:00Z",
            "content_sha256": "b" * 64,
            "hourly_c_json": json.dumps(ukmo_curve),
        },
    ]
    doc = MNS.build_native_shape_from_runs(
        runs,
        station_id="EGLC",
        event_date=day,
        settlement_timezone=tz,
        as_of_utc="2026-12-22T06:00:00Z",
        computed_at_utc="2026-12-22T06:01:00Z",
        aggregation_mode=MNS.SHAPE_AGGREGATION_DELTA_STITCH_V4_P5,
    )
    assert "WN3_0P05" in doc["systems_used"]
    assert "UKMO_GLOBAL" in doc["systems_used"]
    assert abs(max(doc["shape_c_24"])) < 1e-9

    e_p0 = 16.4285
    closed = P5.build_arm04_closed_curve_24h(doc["shape_c_24"], e_p0_c=e_p0)
    assert closed["curve_rule"] == P5.ARM04_CURVE_RULE
    assert closed["closure_abs_c"] <= P5.ARM04_CLOSURE_TOL_C
    assert abs(max(closed["curve_c_24"]) - e_p0) < 1e-12
    assert closed["c_fut_max_c"] == pytest.approx(e_p0, abs=1e-12)
    assert 0 <= closed["t_peak_h"] <= 23
    assert closed["curve_c_24"][closed["t_peak_h"]] == pytest.approx(e_p0, abs=1e-12)

    # Also verifies forced re-zero even when input shape has non-zero peak
    unzeroed = [v - 0.35 for v in doc["shape_c_24"]]
    closed2 = P5.build_arm04_closed_curve_24h(unzeroed, e_p0_c=e_p0)
    assert abs(max(closed2["curve_c_24"]) - e_p0) < 1e-12
    assert np.allclose(closed2["curve_c_24"], closed["curve_c_24"], atol=1e-12)


def test_coexisting_v16_live_artifact_if_present():
    v16_path = NGR.FIT_ARTIFACT_PATH_V16
    legacy_path = NGR._DEFAULT_FIT_ARTIFACT_PATH
    if not v16_path.is_file():
        pytest.skip("p0_ngr_fit_v16.json not generated yet")
    payload = json.loads(v16_path.read_text(encoding="utf-8"))
    assert NGR.validate_v16_fit_artifact(payload) is True
    assert payload["schema"] == NGR.FIT_SCHEMA_V16
    assert payload["rule"] == NGR.RULE_VERSION_V16
    assert payload["half_bucket_llshift_soft_cap_c"] == pytest.approx(0.40)
    assert payload["full_day_ensemble_guard"] is True
    assert (payload.get("walk_forward") or {}).get("verdict") == "PASS"
    # Legacy v15 artifact must remain co-existing and untouched
    assert legacy_path.is_file()
    leg = json.loads(legacy_path.read_text(encoding="utf-8"))
    assert leg["schema"] == NGR.FIT_SCHEMA
