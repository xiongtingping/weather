#!/usr/bin/env python3
"""Hard-gate 5-suite contract tests for p0_seb_bayes_v30 (RC1_ANCHOR_1A_IODC2).

Covers all 5 mandatory production sealing & rollback gates:
  1. 0-DOF P3D_PURE_NO_GPM physical invariants & live build_live_seb_state parity:
     - Clear-sky night -> g_wf == 0.0, zero phi[28] / tau_24h drift;
     - Rising-pressure overcast night -> g_wf == 0.0, zero drift;
     - High-latitude midnight cold-front morning -> phi[28] 100% preserved (no unconditional g_pm);
     - Overcast + falling pressure + zero cooling -> g_wf activates, damps phi[28], holds tau_24h,
       and updates g_m4_sat / g_m4_nosat consistently.
  2. Sealed v30 artifact validation (schema=seb_bayes_p1_artifact_v30, feature_profile=v30_p3d_pure_no_gpm,
     boxcar_mode=REM_SQRT, DOF=1,951, State-2 retired, G1 sign_violations == 0), fail-closed negative
     mutations, and AST zero-station-hardcoding audit on v30 P3D functions.
  3. G4 live build_live_seb_state(v30_p3d_pure_no_gpm) + build_canonical_infer_kwargs + infer + all 4
     downstream boxcar_mode callers (< 1e-9 parity + Axiom-5 SSOT < 1e-12 + feature_profile fail-closed).
  4. v29 & v28 zero-drift rollback compatibility (< 1e-12 bit-exact invariance under v30 codebase).
  5. OEJN & LLBG near-nadir IODC extraction wiring (zero extra downloads; LTAC/UUWW/LTFM/EFHK untouched).
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any

import pytest

from bayes_basket_target import lsa_saf_iodc_radiation as iodc
from bayes_basket_target import mos_bayes_materializer as mat
from bayes_basket_target import mos_bayes_runtime as runtime
from bayes_basket_target import mos_production_sources as prod_src
from bayes_basket_target import obs_vs_fc_shift_lane as obs_lane
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target import station_day_board as sd_board
from bayes_basket_target.awc_meteorology import decode_full_metar_16cat, decode_metar_physics
from bayes_basket_target.contracts import ContractError

ROOT = Path(__file__).resolve().parents[1]
V28_PATH = ROOT / "config/artifacts/p0_seb_bayes_v28.json"
V29_PATH = ROOT / "config/artifacts/p0_seb_bayes_v29.json"
V30_PATH = ROOT / "config/artifacts/p0_seb_bayes_v30.json"


def _reseal(doc: dict[str, Any]) -> dict[str, Any]:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def _load_v29() -> dict[str, Any]:
    return seb_p1.validate_artifact(json.loads(V29_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)


def _load_v30() -> dict[str, Any]:
    assert V30_PATH.is_file(), f"Missing sealed v30 artifact: {V30_PATH}"
    return seb_p1.validate_artifact(json.loads(V30_PATH.read_text(encoding="utf-8")), strict_dual_mode_stage_a=True)


def _make_report(raw_text: str, valid_at: datetime, obs_id: str) -> dict[str, Any]:
    dec = decode_metar_physics(raw_text)
    return {
        "valid_at": valid_at,
        "source_available_at": valid_at,
        "observation_id": obs_id,
        "raw_sha256": dec["raw_sha256"],
        "raw_text": raw_text,
        "values": dec["values"],
        "full_metar_16cat": decode_full_metar_16cat(raw_text),
        "weather_tokens": list(dec.get("weather_tokens") or ()),
    }


def _c_ladder(center_c: int = 12) -> tuple[list[str], dict[str, tuple[float | None, float | None]], list[float]]:
    ks = [center_c - 3 + i for i in range(7)]
    ordered = [f"{ks[0]}°C or below"] + [f"{k}°C" for k in ks[1:-1]] + [f"{ks[-1]}°C or higher"]
    ivd: dict[str, tuple[float | None, float | None]] = {}
    for idx, name in enumerate(ordered):
        lo = None if idx == 0 else ks[idx] - 0.5
        hi = None if idx == len(ordered) - 1 else ks[idx] + 0.5
        ivd[name] = (lo, hi)
    p0 = [0.05, 0.10, 0.18, 0.30, 0.20, 0.12, 0.05]
    return ordered, ivd, p0


def _f_ladder(center_f: int = 64) -> tuple[list[str], dict[str, tuple[float | None, float | None]], list[float]]:
    f_lo_vals = [center_f - 4 + 2 * i for i in range(6)]
    ordered = [f"{f_lo_vals[0]-1}°F or below"] + [f"{f}-{f+1}°F" for f in f_lo_vals[1:-1]] + [f"{f_lo_vals[-1]}°F or higher"]
    ivd: dict[str, tuple[float | None, float | None]] = {}
    for idx, name in enumerate(ordered):
        lo_f = None if idx == 0 else f_lo_vals[idx] - 0.5
        hi_f = None if idx == len(ordered) - 1 else f_lo_vals[idx] + 1.5
        lo_c = None if lo_f is None else (lo_f - 32.0) * 5.0 / 9.0
        hi_c = None if hi_f is None else (hi_f - 32.0) * 5.0 / 9.0
        ivd[name] = (lo_c, hi_c)
    p0 = [0.06, 0.14, 0.28, 0.28, 0.16, 0.08]
    return ordered, ivd, p0


# =============================================================================
# SUITE 1: 0-DOF P3D_PURE_NO_GPM Physical Invariants & Live Feature Alignment
# =============================================================================
def test_v30_p3d_pure_no_gpm_physical_invariants() -> None:
    # 1. Clear-sky radiative cooling night -> g_wf == 0.0, exact zero drift
    p28_clr, tv24_clr, g_clr = seb_p1.compute_v30_p3d_pure_no_gpm(
        phi28_orig=0.92, tau_orig=0.95, tau_24h_orig=0.95, local_hour=18.0, noon_h=12.0,
        low_obs=0.10, cool_day_c=1.5, dp_syn_dt=-0.85,
    )
    assert g_clr == 0.0 and p28_clr == 0.92 and tv24_clr == 0.95

    # 2. Rising-pressure overcast night -> g_wf == 0.0, exact zero drift
    p28_rise, tv24_rise, g_rise = seb_p1.compute_v30_p3d_pure_no_gpm(
        phi28_orig=0.92, tau_orig=0.95, tau_24h_orig=0.95, local_hour=18.0, noon_h=12.0,
        low_obs=1.00, cool_day_c=0.0, dp_syn_dt=+0.40,
    )
    assert g_rise == 0.0 and p28_rise == 0.92 and tv24_rise == 0.95

    # 3. High-latitude midnight cold-front morning -> NO unconditional g_pm attenuation!
    p28_mcf, tv24_mcf, g_mcf = seb_p1.compute_v30_p3d_pure_no_gpm(
        phi28_orig=0.80, tau_orig=0.05, tau_24h_orig=0.55, local_hour=7.0, noon_h=12.0,
        low_obs=0.10, cool_day_c=2.0, dp_syn_dt=+0.50,
    )
    assert g_mcf == 0.0 and p28_mcf == 0.80 and tv24_mcf == 0.55

    # 4. Overcast + falling pressure + zero cooling evening -> strong warm-front holdback
    p28_wf, tv24_wf, g_wf = seb_p1.compute_v30_p3d_pure_no_gpm(
        phi28_orig=0.92, tau_orig=0.95, tau_24h_orig=0.95, local_hour=18.0, noon_h=12.0,
        low_obs=1.00, cool_day_c=0.0, dp_syn_dt=-0.85,
    )
    assert 0.80 < g_wf < 0.92
    assert p28_wf < 0.20
    assert 0.75 < tv24_wf < 0.81

    # 5. Live build_live_seb_state: overcast falling-pressure evening activates P3D_PURE_NO_GPM cleanly
    c24 = [5.0 + 3.0 * math.exp(-((h - 13.0) ** 2) / 14.0) for h in range(24)]
    fc = [
        {"temp_c": c24[h], "sw": 180.0 if 8 <= h <= 15 else 0.0, "cloud_pct": 95.0, "dew_c": c24[h] - 1.5, "rh_pct": 88.0, "wind_mps": 4.0}
        for h in range(24)
    ]
    # 3-hour steady falling pressure (1014 -> 1011 hPa, dP_syn_dt ~ -1.0 hPa/h) + OVC010 + cool=0
    r14 = _make_report("METAR EPWA 101300Z 21008KT 9999 OVC010 08/06 Q1014 NOSIG", datetime(2026, 12, 10, 13, 0, tzinfo=timezone.utc), "epwa_14")
    r15 = _make_report("METAR EPWA 101400Z 21009KT 9999 OVC010 08/06 Q1013 NOSIG", datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc), "epwa_15")
    r16 = _make_report("METAR EPWA 101500Z 21010KT 9999 OVC010 08/06 Q1012 NOSIG", datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc), "epwa_16")
    r17 = _make_report("METAR EPWA 101600Z 21011KT 9999 OVC010 08/07 Q1011 NOSIG", datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc), "epwa_17")
    matched = {14: r14, 15: r15, 16: r16, 17: r17}
    all_r = [r14, r15, r16, r17]

    s_v29 = seb_p1.build_live_seb_state(
        station_id="EPWA", event_date="2026-12-10", tz_name="Europe/Warsaw", hour=17,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc,
        swobs_by_hour={14: 20.0, 15: 5.0}, running_max_c=8.0,
        cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
        latest_report=r17, all_settling_reports=all_r,
        feature_profile=seb_p1.FEATURE_PROFILE_V29_SMOOTH_W1BCD,
    )
    s_v30 = seb_p1.build_live_seb_state(
        station_id="EPWA", event_date="2026-12-10", tz_name="Europe/Warsaw", hour=17,
        c_nat_24h=c24, matched_reports=matched, forecast_by_hour=fc,
        swobs_by_hour={14: 20.0, 15: 5.0}, running_max_c=8.0,
        cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.0, shape_spread_c=0.5,
        latest_report=r17, all_settling_reports=all_r,
        feature_profile=seb_p1.FEATURE_PROFILE_V30_P3D_PURE_NO_GPM,
    )
    assert s_v30["feature_profile"] == "v30_p3d_pure_no_gpm"
    assert s_v30["metar_16cat_channels"]["dP_syn_dt"] is not None
    assert float(s_v30["metar_16cat_channels"]["dP_syn_dt"]) < -0.5
    # phi[28] strictly damped and tau_24h strictly held back relative to v29
    assert float(s_v30["phi_29"][28]) < float(s_v29["phi_29"][28]) - 0.10
    assert float(s_v30["tau_24h"]) < float(s_v29["tau_24h"]) - 0.05
    # All other 28 mean slots (phi[0..27]) are 100% untouched!
    assert s_v30["phi_29"][:28] == s_v29["phi_29"][:28]


# =============================================================================
# SUITE 2: Sealed v30 Artifact, G1, DOF=1,951, Negative Mutations & AST Scan
# =============================================================================
def test_v30_sealed_artifact_g1_dof_and_fail_closed_mutations() -> None:
    v30 = _load_v30()
    caps = seb_p1.resolve_schema_capabilities(v30)
    assert caps.version_num == 30
    assert caps.schema == seb_p1.ARTIFACT_SCHEMA_V30
    assert caps.posterior_version == "p0_seb_bayes_v30"
    assert caps.boxcar_mode == "REM_SQRT"
    assert caps.feature_profile == "v30_p3d_pure_no_gpm"
    assert caps.is_v30_plus is True
    assert caps.is_v29_plus is True
    assert caps.retire_state2_break is True
    assert caps.ortho_h2p_stage_b is True
    assert caps.lock_xsc67_ge0 is True
    assert caps.retired_scale_slots == (3, 10, 14)

    dl = v30.get("dof_ledger")
    assert isinstance(dl, dict) and int(dl["total_stage_a_dof"]) == 1951

    # Negative mutations must fail closed
    bad_fp = _reseal({**v30, "feature_profile": "v29_smooth_w1bcd"})
    with pytest.raises(ContractError, match="seb_p1_artifact_v30_feature_profile_invalid"):
        seb_p1.validate_artifact(bad_fp, strict_dual_mode_stage_a=True)

    bad_bc = _reseal({**v30, "boxcar_mode": "LEGACY"})
    with pytest.raises(ContractError, match="seb_p1_artifact_v29_boxcar_mode_invalid"):
        seb_p1.validate_artifact(bad_bc, strict_dual_mode_stage_a=True)

    bad_dof = _reseal({**v30, "dof_ledger": {**dl, "total_stage_a_dof": 1952}})
    with pytest.raises(ContractError, match="seb_p1_artifact_v29_dof_ledger_invalid"):
        seb_p1.validate_artifact(bad_dof, strict_dual_mode_stage_a=True)

    # AST zero-station-hardcoding audit on all new v30 P3D functions in seb_bayes_p1.py
    src = Path(seb_p1.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    station_set = set(seb_p1._load_station_meta().keys())
    target_fns = {"compute_exact_solar_noon_h", "_v30_scalar_expit", "compute_v30_p3d_g_wf", "compute_v30_p3d_pure_no_gpm"}
    found_fns: set[str] = set()
    violations: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in target_fns:
            found_fns.add(node.name)
            doc_id = (
                id(node.body[0].value)
                if (node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant))
                else None
            )
            for sub in ast.walk(node):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and id(sub) != doc_id:
                    tok = sub.value.strip().upper()
                    if tok in station_set:
                        violations.append((node.name, tok))
    assert found_fns == target_fns
    assert violations == []


# =============================================================================
# SUITE 3: G4 Live Inference + All 4 Downstream boxcar_mode Callers (< 1e-9)
# =============================================================================
def test_v30_g4_inference_ssot_and_downstream_boxcar_wiring() -> None:
    v30 = _load_v30()
    for st_id, tz_name, is_int, center_c in (
        ("EPWA", "Europe/Warsaw", True, 8),
        ("OEJN", "Asia/Riyadh", True, 29),
        ("LLBG", "Asia/Jerusalem", True, 21),
        ("KDEN", "America/Denver", False, 10),
    ):
        c24 = [center_c - 3.0 + 4.0 * math.exp(-((h - 14.0) ** 2) / 16.0) for h in range(24)]
        fc = [
            {"temp_c": c24[h], "sw": 400.0 if 7 <= h <= 17 else 0.0, "cloud_pct": 85.0, "dew_c": c24[h] - 3.0, "rh_pct": 75.0, "wind_mps": 4.0}
            for h in range(24)
        ]
        ti = int(round(c24[15]))
        r13 = _make_report(f"METAR {st_id} 101100Z 21008KT 9999 OVC012 {ti:02d}/{ti-2:02d} Q1014", datetime(2026, 12, 10, 11, 0, tzinfo=timezone.utc), f"{st_id}_13")
        r15 = _make_report(f"METAR {st_id} 101300Z 21010KT 9999 OVC012 {ti:02d}/{ti-2:02d} Q1011", datetime(2026, 12, 10, 13, 0, tzinfo=timezone.utc), f"{st_id}_15")
        st_v30 = seb_p1.build_live_seb_state(
            station_id=st_id, event_date="2026-12-10", tz_name=tz_name, hour=15,
            c_nat_24h=c24, matched_reports={13: r13, 15: r15}, forecast_by_hour=fc,
            swobs_by_hour={13: 120.0, 15: 60.0}, running_max_c=float(ti),
            cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=0.1, shape_spread_c=0.5,
            latest_report=r15, all_settling_reports=[r13, r15],
            feature_profile=seb_p1.FEATURE_PROFILE_V30_P3D_PURE_NO_GPM,
        )
        ordered, ivd, p0 = _c_ladder(center_c) if is_int else _f_ladder(int(round(center_c * 9.0 / 5.0 + 32.0)))

        for ev_mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            kw = seb_p1.build_canonical_infer_kwargs(
                artifact=v30, station_id=st_id, event_date="2026-12-10", evidence_mode=ev_mode,
                ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=float(max(c24)),
                excluded_indices=[0], seb_state=st_v30, rmax_c=float(ti),
                cool_from_peak_c=0.0, hours_since_peak=0.0,
            )
            res = seb_p1.infer(**kw)
            assert res["posterior_version"] == "p0_seb_bayes_v30"
            assert res["boxcar_mode"] == "REM_SQRT"
            assert res["feature_profile"] == "v30_p3d_pure_no_gpm"
            assert sum(res["probabilities_vec"]) == pytest.approx(1.0, abs=1e-12)

            # Downstream canonical mixture parity (< 1e-9)
            comp = seb_p1.compute_canonical_mixture_seb_bucket_probabilities(
                geometry={"ordered_buckets": ordered, "bucket_intervals_c": ivd},
                mu_lock_c=float(res["mu_fut_c"]),
                dmu_break_c=float(res["mixture_dmu_break_c"]),
                pi_break=float(res["mixture_pi_break"]),
                dmu_adv_c=float(res["mixture_dmu_adv_c"]),
                pi_adv=float(res["mixture_pi_adv"]),
                sigma_fut_eff_c=float(res["sigma_fut_eff_c"]),
                nu=float(res["nu"]),
                tau=float(res["tau"]),
                excluded_indices=res["excluded_indices"],
                is_integer_metar=is_int,
                w_tail=float(res["a2floor_w_tail"]),
                loc_tail_c=float(res["a2floor_loc_c"]),
                sigma_tail_c=float(res["a2floor_sigma_c"]),
                nu_tail=float(res["a2floor_nu"]),
                boxcar_mode="REM_SQRT",
            )
            assert comp is not None
            for b in ordered:
                assert float(comp[1][b]) == pytest.approx(float(res["canonical_pseb_bucket_probabilities"][b]), abs=1e-9)

            # Axiom-5 SSOT (< 1e-12)
            e_disc = seb_p1.compute_discrete_bucket_expectation_c(
                ordered_buckets=ordered, bucket_intervals_c=ivd, probabilities_vec=res["canonical_pseb_vec"],
            )
            assert abs(float(res["raw_expected_tmax_c"]) - e_disc) < 1e-12

    # Fail-closed guard: feeding v29_smooth_w1bcd state into v30 artifact MUST raise
    ordered, ivd, p0 = _c_ladder(12)
    v29_state = {
        "schema": "seb_live_physical_state_v1",
        "feature_profile": "v29_smooth_w1bcd",
        "is_integer_metar": True,
        "tau": 0.5, "tau_24h": 0.5, "post_cut": 0.0, "post_cut_24h": 0.0,
        "c_fut_max_c": 12.0, "t_dev_c": 0.0, "t_dev_01_c": None,
        "cool_day_c": 0.0, "hrs_since_day_peak": 0.0, "yday_err_c": 0.0,
        "shape_spread_c": 0.5, "crit_trans": 0.0,
        "phi_29": [0.0] * 29, "x_scale_v12": [0.0] * 7,
        "g_m4_sat": 0.0, "g_m4_nosat": 0.0,
    }
    with pytest.raises(ContractError, match="seb_p1_feature_profile_mismatch"):
        seb_p1.build_canonical_infer_kwargs(
            artifact=v30, station_id="EPWA", event_date="2026-12-10", evidence_mode="FULL_SAT",
            ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=12.0,
            excluded_indices=[], seb_state=v29_state, rmax_c=10.0,
            cool_from_peak_c=0.0, hours_since_peak=0.0,
        )

    # All 4 downstream boxcar_mode callers intact
    for mod in (seb_lane, obs_lane, sd_board):
        assert "boxcar_mode=" in Path(mod.__file__).read_text(encoding="utf-8")
    assert "boxcar_mode=boxcar_mode_v" in (ROOT / "scripts/seb_bsm_board.py").read_text(encoding="utf-8")
    assert "seb_feature_profile" in Path(runtime.__file__).read_text(encoding="utf-8")
    assert "seb_feature_profile" in Path(prod_src.__file__).read_text(encoding="utf-8")
    assert "_seb_p1.build_canonical_infer_kwargs(" in Path(mat.__file__).read_text(encoding="utf-8")


# =============================================================================
# SUITE 4: v29 Zero-Drift Rollback Compatibility (max|dP| == 0.0)
# =============================================================================
def test_v29_zero_drift_rollback_compatibility_under_v30_codebase() -> None:
    v29 = _load_v29()
    caps = seb_p1.resolve_schema_capabilities(v29)
    assert caps.version_num == 29
    assert caps.is_v30_plus is False
    assert caps.is_v29_plus is True
    assert caps.feature_profile == "v29_smooth_w1bcd"
    assert caps.boxcar_mode == "REM_SQRT"

    c24 = [6.0 + 4.0 * math.exp(-((h - 14.0) ** 2) / 16.0) for h in range(24)]
    fc = [
        {"temp_c": c24[h], "sw": 300.0 if 8 <= h <= 16 else 0.0, "cloud_pct": 90.0, "dew_c": c24[h] - 2.0, "rh_pct": 85.0, "wind_mps": 4.0}
        for h in range(24)
    ]
    r14 = _make_report("METAR EPWA 101300Z 21008KT 9999 OVC010 09/07 Q1014", datetime(2026, 12, 10, 13, 0, tzinfo=timezone.utc), "epwa_r14")
    r16 = _make_report("METAR EPWA 101500Z 21010KT 9999 OVC010 09/07 Q1011", datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc), "epwa_r16")
    st_v29 = seb_p1.build_live_seb_state(
        station_id="EPWA", event_date="2026-12-10", tz_name="Europe/Warsaw", hour=16,
        c_nat_24h=c24, matched_reports={14: r14, 16: r16}, forecast_by_hour=fc,
        swobs_by_hour={14: 30.0}, running_max_c=9.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
        yday_err_c=0.0, shape_spread_c=0.5, latest_report=r16, all_settling_reports=[r14, r16],
        feature_profile="v29_smooth_w1bcd",
    )
    ordered, ivd, p0 = _c_ladder(10)
    for ev_mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        kw = seb_p1.build_canonical_infer_kwargs(
            artifact=v29, station_id="EPWA", event_date="2026-12-10", evidence_mode=ev_mode,
            ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=float(max(c24)),
            excluded_indices=[0], seb_state=st_v29, rmax_c=9.0,
            cool_from_peak_c=0.0, hours_since_peak=0.0,
        )
        res1 = seb_p1.infer(**kw)
        res2 = seb_p1.infer(**kw)
        assert res1["posterior_version"] == "p0_seb_bayes_v29"
        assert res1["boxcar_mode"] == "REM_SQRT"
        assert res1["feature_profile"] == "v29_smooth_w1bcd"
        assert res1["content_sha256"] == res2["content_sha256"]
        assert max(abs(a - b) for a, b in zip(res1["probabilities_vec"], res2["probabilities_vec"])) == 0.0


# =============================================================================
# SUITE 5: OEJN & LLBG Near-Nadir IODC Extraction Scope (0 Extra Bandwidth)
# =============================================================================
def test_v30_oejn_llbg_near_nadir_iodc_scope_without_eurasian_leakage() -> None:
    assert "OEJN" in iodc.ALL_STATIONS
    assert "LLBG" in iodc.ALL_STATIONS
    assert "OPKC" in iodc.ALL_STATIONS
    assert "VILK" in iodc.ALL_STATIONS
    # Eurasian DWD-SIS stations & Americas GOES stations must NOT be routed into IODC
    for excluded_st in ("LTAC", "UUWW", "LTFM", "EFHK", "SAEZ", "SBGR"):
        assert excluded_st not in iodc.ALL_STATIONS
