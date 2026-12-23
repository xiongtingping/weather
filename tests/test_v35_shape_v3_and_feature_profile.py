"""Focused regression & parity tests for opt-in `SHAPE_V3` + `v35_wn3_t4_abc_s1b_k1` wiring.

Verifies:
  1. `config/ui/mos_native_shape_skill_v1.json` is 100% untouched (pinned SHA256 intact).
  2. `config/ui/mos_native_shape_skill_v2.json` is strictly causal (< 2026-10-08), sealed,
     covers all 12 `SHAPE_PRODUCTS_V3` products & 49 stations, and `WN3_0P05` is #1 fleet skill.
  3. `SHAPE_AGGREGATION_DELTA_STITCH_V3` is purely additive (`V2` ignores `WN3_0P05` and
     rejects `WN3_0P05` in validator), handles `VILK` UTC+5:30 whole-hour alignment cleanly,
     and `default_skill_path_for_mode` routes `V2 -> v1`, `V3 -> v2`.
  4. `v35_wn3_t4_abc_s1b_k1` passes the strict v34 AST zero-magic whitelist (0 violations),
     matches exact `T4_ZERO_MAGIC_HALF_SOLAR` (incl. BUG-1 `phi[7]` density & `phi[22]` snow)
     + `Arm_ABC_COMBO` to `< 1e-12`, and leaves live `v34` (`v31_gfs_lowcloud_s1b_k1`) bit-identical.
  5. In-repo `scripts/build_zero_leakage_panel_v2.py` removes external `8575f9f9` scratch deps
     and matches production `mos_native_shape.build_native_shape_from_runs` under both V2 & V3.
"""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from bayes_basket_target import mos_native_shape as M
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.contracts import ContractError, content_sha256
from bayes_basket_target.regional_point_lane import SYSTEM_IDS
from tests.test_v34_ast_magic_whitelist import audit_ast_subtree

PINNED_SKILL_V1_SHA256 = "62eedfbfd238a89d2db25b1be0665dff6997ef7a6a32298555fc62837db9bc25"
SKILL_V1_PATH = ROOT / "config" / "ui" / "mos_native_shape_skill_v1.json"
SKILL_V2_PATH = ROOT / "config" / "ui" / "mos_native_shape_skill_v2.json"
V34_ART_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v34.json"


def _make_hourly_json(
    event_date: str,
    tz_name: str,
    *,
    step_h: int = 1,
    peak_c: float = 24.0,
    amp_c: float = 6.0,
    phase_shift_h: float = 0.0,
    utc_aligned: bool = True,
) -> str:
    tz = ZoneInfo(tz_name)
    d0 = datetime.fromisoformat(event_date + "T00:00:00").replace(tzinfo=tz)
    t_start_utc = (d0 - timedelta(hours=3)).astimezone(timezone.utc)
    if utc_aligned:
        t_start_utc = t_start_utc.replace(minute=0, second=0, microsecond=0)
    out: dict[str, float] = {}
    for k in range(0, 32, step_h):
        dt_u = t_start_utc + timedelta(hours=k)
        h_loc = (dt_u - d0.astimezone(timezone.utc)).total_seconds() / 3600.0
        val = peak_c - amp_c * 0.5 * (1.0 - math.cos(math.pi * (h_loc - (14.0 + phase_shift_h)) / 12.0))
        out[dt_u.strftime("%Y-%m-%dT%H:%M:%SZ")] = round(val, 3)
    return json.dumps(out, sort_keys=True)


def _make_run(
    *,
    station_id: str,
    event_date: str,
    tz_name: str,
    product: str,
    run_init_utc: str,
    knowable_at_utc: str,
    step_h: int = 1,
    peak_c: float = 24.0,
    amp_c: float = 6.0,
    phase_shift_h: float = 0.0,
) -> dict[str, str]:
    hjson = _make_hourly_json(
        event_date, tz_name, step_h=step_h, peak_c=peak_c, amp_c=amp_c, phase_shift_h=phase_shift_h,
    )
    body = {
        "station_id": station_id,
        "target_local_date": event_date,
        "ensemble_system_id": SYSTEM_IDS[product],
        "run_init_utc": run_init_utc,
        "knowable_at_utc": knowable_at_utc,
        "hourly_c_json": hjson,
    }
    body["content_sha256"] = content_sha256(body)
    return body


def test_skill_v1_untouched_and_skill_v2_strictly_causal() -> None:
    assert hashlib.sha256(SKILL_V1_PATH.read_bytes()).hexdigest() == PINNED_SKILL_V1_SHA256
    assert M.SHAPE_PRODUCTS_V2 == (
        "IFS_HRES", "GFS_HOURLY", "GFS", "GDPS", "ICON_GLOBAL",
        "UKMO_GLOBAL", "ARPEGE", "HRRR", "NBM", "ICON_EU", "MSM",
    )
    assert M.SHAPE_PRODUCTS_V3 == M.SHAPE_PRODUCTS_V2 + ("WN3_0P05",)
    assert M.default_skill_path_for_mode(M.SHAPE_AGGREGATION_DELTA_STITCH_V2) == SKILL_V1_PATH
    assert M.default_skill_path_for_mode(M.SHAPE_AGGREGATION_DELTA_STITCH_V3) == SKILL_V2_PATH

    v2 = json.loads(SKILL_V2_PATH.read_text(encoding="utf-8"))
    assert v2["schema"] == "mos_native_shape_skill_v2"
    assert v2["strict_causal_max_date"] < "2026-10-08"
    assert v2["window"][1] < "2026-10-08"
    assert v2["products"] == list(M.SHAPE_PRODUCTS_V3)
    assert set(v2["fleet"]) == set(M.SHAPE_PRODUCTS_V3)
    assert len(v2["stations"]) == 49
    # Verify content digest seal
    digest = v2["content_sha256"]
    body = {k: v for k, v in v2.items() if k != "content_sha256"}
    assert content_sha256(body) == digest
    # WN3_0P05 has lowest strictly-causal pre-eval fleet MAE
    assert v2["fleet"]["WN3_0P05"] == min(v2["fleet"].values())


def test_shape_v2_ignores_wn3_and_shape_v3_handles_vilk_half_hour_tz() -> None:
    st, day, tz = "VILK", "2026-10-15", "Asia/Kolkata"
    as_of = "2026-10-15T06:00:00Z"  # 11:30 IST
    r_ifs = _make_run(
        station_id=st, event_date=day, tz_name=tz, product="IFS_HRES",
        run_init_utc="2026-10-14T18:00:00Z", knowable_at_utc="2026-10-15T01:00:00Z",
        step_h=3, amp_c=8.0, phase_shift_h=0.5,
    )
    r_wn3 = _make_run(
        station_id=st, event_date=day, tz_name=tz, product="WN3_0P05",
        run_init_utc="2026-10-15T00:00:00Z", knowable_at_utc="2026-10-15T05:00:00Z",
        step_h=1, amp_c=9.0, phase_shift_h=0.0,
    )
    # V2 MUST ignore WN3_0P05 completely (bit-for-bit identical with or without r_wn3)
    skill_v1 = M.load_shape_skill_mae(SKILL_V1_PATH)
    doc_v2_only = M.build_native_shape_from_runs(
        [r_ifs], station_id=st, event_date=day, settlement_timezone=tz,
        as_of_utc=as_of, computed_at_utc=as_of,
        aggregation_mode=M.SHAPE_AGGREGATION_DELTA_STITCH_V2, skill_mae=skill_v1,
    )
    doc_v2_with_wn3 = M.build_native_shape_from_runs(
        [r_ifs, r_wn3], station_id=st, event_date=day, settlement_timezone=tz,
        as_of_utc=as_of, computed_at_utc=as_of,
        aggregation_mode=M.SHAPE_AGGREGATION_DELTA_STITCH_V2, skill_mae=skill_v1,
    )
    assert doc_v2_only == doc_v2_with_wn3
    assert doc_v2_with_wn3["systems_used"] == ["IFS_HRES"]

    # V3 MUST include WN3_0P05, interpolate UTC+5:30 whole hours cleanly, and pass validation
    skill_v2 = M.load_shape_skill_mae(SKILL_V2_PATH)
    doc_v3 = M.build_native_shape_from_runs(
        [r_ifs, r_wn3], station_id=st, event_date=day, settlement_timezone=tz,
        as_of_utc=as_of, computed_at_utc=as_of,
        aggregation_mode=M.SHAPE_AGGREGATION_DELTA_STITCH_V3, skill_mae=skill_v2,
    )
    assert doc_v3["shape_aggregation_mode"] == M.SHAPE_AGGREGATION_DELTA_STITCH_V3
    assert doc_v3["systems_used"] == ["IFS_HRES", "WN3_0P05"]
    # WN3 is 1h + fresher + better skill than 3h IFS_HRES -> strictly higher weight
    assert doc_v3["weights_by_system"]["WN3_0P05"] > doc_v3["weights_by_system"]["IFS_HRES"]
    validated = M.validate_native_shape_evidence(
        doc_v3, station_id=st, event_date=day, settlement_timezone=tz,
        as_of_utc=as_of, computed_at_utc=as_of,
    )
    assert validated["systems_used"] == ["IFS_HRES", "WN3_0P05"]

    # Fail-closed check: V2 validator MUST reject WN3_0P05 if forged into a V2 doc
    bad_v2 = dict(doc_v3)
    bad_v2["shape_aggregation_mode"] = M.SHAPE_AGGREGATION_DELTA_STITCH_V2
    bad_v2.pop("content_sha256", None)
    bad_v2["content_sha256"] = content_sha256(bad_v2)
    with pytest.raises(ContractError, match="MOS_NATIVE_SHAPE_SYSTEMS_INVALID"):
        M.validate_native_shape_evidence(
            bad_v2, station_id=st, event_date=day, settlement_timezone=tz,
            as_of_utc=as_of, computed_at_utc=as_of,
        )


def test_v35_physics_functions_zero_magic_ast_whitelist() -> None:
    src = (ROOT / "bayes_basket_target" / "seb_bayes_p1.py").read_text(encoding="utf-8")
    tree = ast.parse(src, filename="seb_bayes_p1.py")
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for fname in (
        "v35_clear_sky_day_profile_elev",
        "v35_analytic_r_rem_solar",
        "v35_compute_t4_act_ratio",
        "v35_apply_t4_abc_transforms",
    ):
        assert fname in funcs, f"Missing {fname}"
        rep = audit_ast_subtree(funcs[fname], f"seb_bayes_p1.{fname}")
        assert rep["passed"], f"AST magic violation in {fname}: {json.dumps(rep, indent=2)}"


def _build_synthetic_state_inputs(station: str, event_date: str, tz_name: str, hour: int, *, snow: bool = False):
    tz = ZoneInfo(tz_name)
    d0 = datetime.fromisoformat(event_date + "T00:00:00").replace(tzinfo=tz)
    c24 = [12.0 + 8.0 * math.sin(max(0.0, (h - 6.0) / 14.0 * math.pi)) for h in range(24)]
    matched = {}
    reps = []
    for hh in range(0, hour + 1):
        vt = (d0 + timedelta(hours=hh, minutes=15)).astimezone(timezone.utc)
        t_val = 0.4 if snow else (c24[hh] + 0.6)
        rec = {
            "valid_at": vt,
            "raw_text": f"METAR {station} 150015Z 18008KT 6000 {'-SN ' if snow else ''}BKN015 01/00 Q1013",
            "weather_tokens": ["-SN"] if snow else [],
            "values": {
                "temp_c": t_val,
                "dew_c": t_val - 6.5,
                "rh_pct": 62.0,
                "wind_mps": 4.2,
                "wind_direction_deg": 180.0,
                "visibility_m": 6000.0,
                "mos_eff_cloud_proxy": 0.70,
                "mos_low_cloud_proxy": 0.65,
                "optical_obscuration_proxy": 0.20,
                "precip_reported_in_body": bool(snow),
            },
        }
        matched[hh] = rec
        reps.append(rec)
    fc_rows = [
        {"dew_c": c24[hh] - 3.0, "rh_pct": 55.0, "wind_mps": 4.0, "sw": 350.0 if 7 <= hh <= 16 else 0.0, "cloud_pct": 40.0}
        for hh in range(24)
    ]
    swobs = {hh: 260.0 for hh in range(6, min(hour, 17) + 1)}
    ua_day = {
        "t925_c": [c24[hh] - 3.0 for hh in range(24)],
        "t850_c": [c24[hh] - 7.0 for hh in range(24)],
        "t700_c": [c24[hh] - 15.0 for hh in range(24)],
        "blh_m": [900.0 + 400.0 * math.sin(max(0.0, (hh - 7.0) / 12.0 * math.pi)) for hh in range(24)],
    }
    return dict(
        station_id=station,
        event_date=event_date,
        tz_name=tz_name,
        hour=hour,
        c_nat_24h=c24,
        matched_reports=matched,
        forecast_by_hour=fc_rows,
        swobs_by_hour=swobs,
        running_max_c=max(r["values"]["temp_c"] for r in reps),
        cooling_from_peak_c=0.3,
        hours_since_peak=0.5,
        yday_err_c=0.4,
        shape_spread_c=0.8,
        upper_air_24h=ua_day,
        yday_upper_air_24h=ua_day,
        latest_report=reps[-1],
        latest_local_hour=float(hour) + 0.25,
        all_settling_reports=reps,
        continuous_obs_clock=True,
        apply_v26_dry_gates=True,
        gfs_upper_air_profile={"g_deep": 0.42, "blh_pk_m": 1200.0, "dtdz_k_per_km": 5.5, "state": "EXPLICIT_G_DEEP"},
    )


@pytest.mark.parametrize(
    "station,day,tz,hour,snow",
    [
        ("MMMX", "2026-10-15", "America/Mexico_City", 10, False),  # high elevation -> BUG-1 phi[7] density check
        ("KLAX", "2026-10-15", "America/Los_Angeles", 13, False),
        ("EDDM", "2026-12-05", "Europe/Berlin", 11, True),         # snow -> BUG-1 phi[22] check
        ("VILK", "2026-10-15", "Asia/Kolkata", 9, False),          # UTC+5:30 half-hour tz
        ("EDDM", "2026-12-05", "Europe/Berlin", 6, False),         # pre-sunrise (sin_el == 0)
    ],
)
def test_v35_feature_profile_exact_t4_abc_parity_and_v34_non_regression(
    station: str, day: str, tz: str, hour: int, snow: bool,
) -> None:
    kwargs = _build_synthetic_state_inputs(station, day, tz, hour, snow=snow)
    st_v34 = seb_p1.build_live_seb_state(**kwargs, feature_profile=seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1)
    st_v35 = seb_p1.build_live_seb_state(**kwargs, feature_profile=seb_p1.FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1)

    # Live v34 state must NEVER carry v35-only keys
    assert "r_rem_solar" not in st_v34
    assert "act_t4" not in st_v34
    assert st_v34["feature_profile"] == "v31_gfs_lowcloud_s1b_k1"
    assert st_v35["feature_profile"] == "v35_wn3_t4_abc_s1b_k1"
    # Base v31 vectors and M4 gates are bit-for-bit identical
    assert st_v35["phi_29"] == st_v34["phi_29"]
    assert st_v35["x_scale_v12"] == st_v34["x_scale_v12"]
    assert st_v35["g_m4_sat"] == st_v34["g_m4_sat"]
    assert st_v35["g_m4_nosat"] == st_v34["g_m4_nosat"]

    # Independent reference calculation of T4_ZERO_MAGIC_HALF_SOLAR + Arm_ABC_COMBO
    meta = seb_p1._load_station_meta()[station]
    elev_m = float(seb_p1._load_station_elevations().get(station, 50.0))
    lat, lon = float(meta["latitude"]), float(meta["longitude"])
    eff_h = float(kwargs["latest_local_hour"])
    tau = float(
        seb_p1.compute_solar_progress(
            lat_deg=lat, lon_deg=lon, event_date=day, tz_name=tz,
            c_nat_24h=kwargs["c_nat_24h"], local_hour=eff_h,
        )["tau"]
    )
    act_orig = (0.15 + 0.85 * min(1.0, tau / 0.18)) * (1.0 - tau)
    # Reference sub-hourly GHI using explicit [5, 15, 25, 35, 45, 55] min offsets
    d_obj = datetime.fromisoformat(day + "T00:00:00").date()
    tz_obj = ZoneInfo(tz)
    ghi_sub = []
    for hh in range(24):
        for m_off in (5, 15, 25, 35, 45, 55):
            dt_u = datetime(d_obj.year, d_obj.month, d_obj.day, hh, m_off, tzinfo=tz_obj).astimezone(timezone.utc)
            csza, e0 = seb_p1.solar_geometry(lat, lon, dt_u)
            ghi_sub.append(float(seb_p1.clear_sky_ghi_ineichen_elev(csza, e0, elev_m)))
    pos = max(0.0, min(144.0, eff_h * 6.0))
    i0 = int(math.floor(pos))
    r_rem_ref = max(0.0, min(1.0, (sum(ghi_sub[i0:]) - (pos - i0) * ghi_sub[i0]) / sum(ghi_sub))) if i0 < 144 else 0.0
    assert abs(float(st_v35["r_rem_solar"]) - r_rem_ref) < 1e-9

    el_deg = seb_p1.solar_elevation_deg(lat, lon, day, tz, eff_h)
    noon_h = seb_p1.compute_exact_solar_noon_h(lat, lon, day, tz)
    noon_deg = seb_p1.solar_elevation_deg(lat, lon, day, tz, noon_h)
    sin_el = max(0.0, math.sin(math.radians(el_deg)))
    sin_noon = max(1e-6, math.sin(math.radians(noon_deg)))
    s_rel = max(0.0, min(1.0, sin_el / sin_noon))
    r_half = (0.5 * (1.0 + s_rel) * r_rem_ref / act_orig) if act_orig > 1e-6 else 0.0

    exp_phi = list(st_v34["phi_29_v34"])
    for j in (0, 3, 4, 7, 9, 11, 16, 18, 19, 20, 22, 24):
        exp_phi[j] *= r_half
    exp_phi[16] *= (1.0 - sin_el)
    exp_phi[9] = max(0.0, exp_phi[9]) * sin_el
    for rj in seb_p1.V34_FULL_SAT_RETIRED_MEAN_SLOTS:
        exp_phi[rj] = 0.0

    exp_xsc = list(st_v34["x_scale_v12_v34"])
    exp_xsc[1] *= sin_el

    assert np.max(np.abs(np.asarray(st_v35["phi_29_v34"]) - np.asarray(exp_phi))) < 1e-12
    assert np.max(np.abs(np.asarray(st_v35["x_scale_v12_v34"]) - np.asarray(exp_xsc))) < 1e-12
    # Confirm BUG-1 phi[7] density & phi[22] snow are non-trivial when active
    if snow and act_orig > 1e-6:
        assert abs(st_v35["phi_29_v34"][22]) > 0.0
    if station == "MMMX" and act_orig > 1e-6:
        rho_mmmx = seb_p1.v34_compute_density_ratio(elev_m)
        assert rho_mmmx < 0.80
        assert abs(st_v35["phi_29_v34"][7] - st_v34["phi_29_v34"][7] * r_half) < 1e-12


def test_build_zero_leakage_panel_v2_inrepo_loader_and_v2_v3_parity() -> None:
    src = (SCRIPTS_DIR / "build_zero_leakage_panel_v2.py").read_text(encoding="utf-8")
    assert "8575f9f9" not in src
    assert "build_f1_f6_sandbox_components" not in src
    assert "build_v27_diag_cache" not in src
    assert "build_native_shape_from_runs" in src

    import build_zero_leakage_panel_v2 as bzl

    st, day, tz = "KLAX", "2026-10-15", "America/Los_Angeles"
    cutoff_dt = datetime(2026, 10, 15, 19, 25, tzinfo=timezone.utc)
    cutoff_ts = cutoff_dt.timestamp()
    r_ifs = _make_run(
        station_id=st, event_date=day, tz_name=tz, product="IFS_HRES",
        run_init_utc="2026-10-15T06:00:00Z", knowable_at_utc="2026-10-15T12:00:00Z",
        step_h=3, amp_c=7.0,
    )
    r_wn3 = _make_run(
        station_id=st, event_date=day, tz_name=tz, product="WN3_0P05",
        run_init_utc="2026-10-15T12:00:00Z", knowable_at_utc="2026-10-15T17:00:00Z",
        step_h=1, amp_c=8.0,
    )
    r_future = _make_run(
        station_id=st, event_date=day, tz_name=tz, product="WN3_0P05",
        run_init_utc="2026-10-15T18:00:00Z", knowable_at_utc="2026-10-15T20:00:00Z",
        step_h=1, amp_c=15.0,
    )
    runs = []
    for r in (r_ifs, r_wn3, r_future):
        rec = dict(r)
        rec["_knowable_ts"] = bzl._parse_iso_ts(r["knowable_at_utc"])
        runs.append(rec)

    sk_v1 = M.load_shape_skill_mae(SKILL_V1_PATH)
    sk_v2 = M.load_shape_skill_mae(SKILL_V2_PATH)
    syn_v2 = bzl.synthesize_production_shape_asof(
        runs, station=st, event_date=day, settlement_timezone=tz, hour=12,
        cutoff_dt=cutoff_dt, cutoff_ts=cutoff_ts,
        aggregation_mode=M.SHAPE_AGGREGATION_DELTA_STITCH_V2, skill_mae=sk_v1, om_shape=None,
    )
    syn_v3 = bzl.synthesize_production_shape_asof(
        runs, station=st, event_date=day, settlement_timezone=tz, hour=12,
        cutoff_dt=cutoff_dt, cutoff_ts=cutoff_ts,
        aggregation_mode=M.SHAPE_AGGREGATION_DELTA_STITCH_V3, skill_mae=sk_v2, om_shape=None,
    )
    assert syn_v2 is not None and syn_v3 is not None
    # Exact parity with direct production build_native_shape_from_runs (and future run strictly excluded)
    ref_v3 = M.build_native_shape_from_runs(
        [r_ifs, r_wn3], station_id=st, event_date=day, settlement_timezone=tz,
        as_of_utc="2026-10-15T19:25:00Z", computed_at_utc="2026-10-15T19:25:00Z",
        aggregation_mode=M.SHAPE_AGGREGATION_DELTA_STITCH_V3, skill_mae=sk_v2,
    )
    assert np.allclose(syn_v3[0], np.asarray(ref_v3["shape_c_24"]), atol=1e-12)
    assert abs(syn_v3[1] - float(ref_v3["shape_spread_c_24"][12])) < 1e-12
    assert not np.allclose(syn_v2[0], syn_v3[0], atol=1e-4)


def test_mos_production_sources_routes_v2_to_v1_and_v3_to_v2() -> None:
    src = (ROOT / "bayes_basket_target" / "mos_production_sources.py").read_text(encoding="utf-8")
    assert "default_skill_path_for_mode(shape_agg_mode)" in src
    from bayes_basket_target import mos_production_sources as mps

    assert mps.default_skill_path_for_mode(M.SHAPE_AGGREGATION_DELTA_STITCH_V2) == SKILL_V1_PATH
    assert mps.default_skill_path_for_mode(M.SHAPE_AGGREGATION_DELTA_STITCH_V3) == SKILL_V2_PATH
    assert M.SHAPE_AGGREGATION_DELTA_STITCH_V3 in mps.SHAPE_AGGREGATION_MODES
    assert M.SHAPE_AGGREGATION_DELTA_STITCH_V3 in mps.SHAPE_AGGREGATION_SKILL_MODES


def test_v35_sealed_artifact_activation_and_e2e_infer_smoke() -> None:
    from bayes_basket_target import mos_bayes_activation as mba
    from bayes_basket_target import mos_bayes_runtime as mbr
    import build_live_regime_l2_v29_panel as l2p

    # 1. Production config + v10 MOS activation replay + v35 SEB artifact validation
    cfg = mbr.load_config()
    assert cfg["posterior_version"] == "p0_seb_bayes_v35"
    assert cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v35.json"
    pkg = mba.load_activation_package(
        artifact_path=ROOT / cfg["artifact_path"],
        audit_path=ROOT / cfg["source_audit_path"],
    )
    assert pkg["artifact"]["schema"] == "mos_bayes_production_likelihood_v10"

    v35_path = ROOT / cfg["seb_artifact_path"]
    v35_raw = json.loads(v35_path.read_text(encoding="utf-8"))
    v35_art = seb_p1.validate_artifact(
        v35_raw, expected_sha256=cfg["seb_artifact_content_sha256"], strict_dual_mode_stage_a=True,
    )
    assert v35_art["schema"] == seb_p1.ARTIFACT_SCHEMA_V35
    assert v35_art["feature_profile"] == seb_p1.FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1
    assert v35_art["shape_aggregation_mode"] == M.SHAPE_AGGREGATION_DELTA_STITCH_V3
    assert v35_art["magic_count_true"] <= 376
    assert len(seb_p1.stage_a_dual_mode_sign_violations(v35_art, modes=("FULL_SAT", "METAR_ONLY_NO_SAT"))) == 0
    assert len(seb_p1.v22_mean_sign_violations(v35_art, dual_mode_v22=True)) == 0
    assert len(seb_p1.v29_scale_sign_violations(v35_art, modes=("FULL_SAT", "METAR_ONLY_NO_SAT"))) == 0

    # 2. L2 auto-sync builder accepts v35_wn3_t4_abc_s1b_k1 without fail-closed rejection
    assert seb_p1.FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1 in l2p.SUPPORTED_BUILDER_PROFILES
    assert l2p._assert_supported_feature_profile(v35_path) == seb_p1.FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1

    # 3. End-to-end build_live_seb_state -> build_canonical_infer_kwargs -> infer() across 5 diverse stations
    ordered = ["<=15C", "16C", "17C", "18C", "19C", "20C", "21C", ">=22C"]
    intervals = {
        "<=15C": (None, 15.5),
        "16C": (15.5, 16.5),
        "17C": (16.5, 17.5),
        "18C": (17.5, 18.5),
        "19C": (18.5, 19.5),
        "20C": (19.5, 20.5),
        "21C": (20.5, 21.5),
        ">=22C": (21.5, None),
    }
    prior_p0 = [0.02, 0.05, 0.10, 0.18, 0.25, 0.22, 0.12, 0.06]
    for st, tz, day, hr in (
        ("KLAX", "America/Los_Angeles", "2026-10-15", 12),
        ("MMMX", "America/Mexico_City", "2026-10-15", 11),
        ("VILK", "Asia/Kolkata", "2026-10-15", 10),
        ("ZUCK", "Asia/Shanghai", "2026-10-15", 13),
        ("KLGA", "America/New_York", "2026-10-15", 14),
    ):
        st_in = _build_synthetic_state_inputs(st, day, tz, hr)
        seb_st = seb_p1.build_live_seb_state(**st_in, feature_profile=seb_p1.FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1)
        ex_idx = [0, 1]
        inf_kw = seb_p1.build_canonical_infer_kwargs(
            artifact=v35_art,
            station_id=st,
            event_date=day,
            evidence_mode="FULL_SAT",
            ordered_buckets=ordered,
            bucket_intervals_c=intervals,
            prior_p0=prior_p0,
            p0_mu_c=19.2,
            excluded_indices=ex_idx,
            seb_state=seb_st,
            rmax_c=17.0,
            cool_from_peak_c=0.3,
            hours_since_peak=0.5,
        )
        res = seb_p1.infer(**inf_kw)
        p1_vec = [float(res["probabilities"][b]) for b in ordered]
        assert all(math.isfinite(p) and p >= 0.0 for p in p1_vec)
        assert abs(sum(p1_vec) - 1.0) < 1e-9
        assert all(p1_vec[i] == 0.0 for i in ex_idx)
        assert math.isfinite(float(res["raw_expected_tmax_c"]))
        assert res["posterior_version"] == "p0_seb_bayes_v35"


