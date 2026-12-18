"""G4 live-materializer vs offline-evaluator parity & pure-engineering safety guards.

Locks down three structural safeguards verified in the P2 Stage-A audit:
1. Live ``mos_bayes_materializer.py`` vs ``seb_bayes_p1.build_canonical_infer_kwargs(...)``
   parameter-assembly parity across BOTH ``FULL_SAT`` and ``METAR_ONLY_NO_SAT``, explicitly
   verifying that ``m4_convergence_gate`` passes live ``g_m4_sat`` / ``g_m4_nosat`` and never
   silently drops ``g_m4_nosat`` to ``0.0``.
2. Fail-closed G4 detection on sealed ``config/artifacts/p0_seb_bayes_v27.json``: when
   ``METAR_ONLY_NO_SAT.m4_rho_damp_kappa > 0``, hardcoding ``gm4 = 0.0`` offline triggers an
   immediate ``ContractError`` in ``assert_g4_materializer_m4_parity`` and measurable drift vs
   canonical live inference.
3. ``build_live_seb_state()`` defaults ``_include_gear_history=False`` (zero 17x recursive call
   explosion), and defensively clamps ``t_dev_01_c <= t_dev_c`` so stale 16-cat sub-degree readings
   can never bypass the ``t_obs <= running_max_c - cooling_from_peak_c`` hard invariant.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from bayes_basket_target import mos_bayes_materializer as mat
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.awc_meteorology import decode_full_metar_16cat, decode_metar_physics
from bayes_basket_target.contracts import ContractError

ROOT = Path(__file__).resolve().parents[1]
V27_ARTIFACT_PATH = ROOT / "config/artifacts/p0_seb_bayes_v27.json"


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


def _build_clear_cold_midday_state(*, station_id: str = "KATL", hour: int = 11) -> dict[str, Any]:
    """Construct a realistic clear-sky midday frame where M4 convergence gate fires strongly."""
    c24 = [10.0 + 10.0 * math.exp(-((h - 14.5) ** 2) / 18.0) for h in range(24)]
    fc = [
        {
            "temp_c": c24[h],
            "sw": max(0.0, 680.0 * math.sin(math.pi * (h - 6) / 12.0)) if 6 <= h <= 18 else 0.0,
            "cloud_pct": 5.0,
            "dew_c": c24[h] - 10.0,
            "rh_pct": 42.0,
            "wind_mps": 3.0,
        }
        for h in range(24)
    ]
    # Cold morning that is rapidly warming (t_dev < -1.5, slope_anom > +0.6, clear sky -> g_m4_nosat > 0.3)
    r_prev = _make_report(
        f"METAR {station_id} 15{hour-2:02d}53Z 22006KT 10SM CLR 09/00 A3015 RMK AO2 T00900000",
        datetime(2026, 12, 15, hour - 2, 53, tzinfo=timezone.utc),
        "obs_prev",
    )
    r_now = _make_report(
        f"METAR {station_id} 15{hour:02d}53Z 22007KT 10SM CLR 14/02 A3014 RMK AO2 T01420020",
        datetime(2026, 12, 15, hour, 53, tzinfo=timezone.utc),
        "obs_now",
    )
    swobs = {h: fc[h]["sw"] * 1.02 for h in range(7, hour + 1)}
    return seb_p1.build_live_seb_state(
        station_id=station_id,
        event_date="2026-12-15",
        tz_name="America/New_York",
        hour=hour,
        c_nat_24h=c24,
        matched_reports={hour - 2: r_prev, hour: r_now},
        forecast_by_hour=fc,
        swobs_by_hour=swobs,
        running_max_c=14.2,
        cooling_from_peak_c=0.0,
        hours_since_peak=0.0,
        yday_err_c=0.0,
        shape_spread_c=0.55,
        latest_report=r_now,
        all_settling_reports=[r_prev, r_now],
    )


def _sample_ladder() -> tuple[list[str], dict[str, tuple[float | None, float | None]], list[float]]:
    ordered = ["16°C or below", "17°C", "18°C", "19°C", "20°C", "21°C", "22°C or higher"]
    intervals: dict[str, tuple[float | None, float | None]] = {
        "16°C or below": (None, 16.5),
        "17°C": (16.5, 17.5),
        "18°C": (17.5, 18.5),
        "19°C": (18.5, 19.5),
        "20°C": (19.5, 20.5),
        "21°C": (20.5, 21.5),
        "22°C or higher": (21.5, None),
    }
    prior = [0.05, 0.10, 0.18, 0.28, 0.22, 0.12, 0.05]
    return ordered, intervals, prior


def test_g4_v27_metar_only_m4_omission_is_caught_fail_closed() -> None:
    """Sealed v27 METAR_ONLY_NO_SAT has m4_rho_damp_kappa=0.45; offline gm4=0.0 MUST trigger G4 breach."""
    v27 = seb_p1.validate_artifact(
        json.loads(V27_ARTIFACT_PATH.read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    assert float(v27["modes"]["METAR_ONLY_NO_SAT"].get("m4_rho_damp_kappa") or 0.0) > 0.0

    st = _build_clear_cold_midday_state(station_id="KATL", hour=11)
    assert st["g_m4_nosat"] > 0.25, f"expected active g_m4_nosat, got {st['g_m4_nosat']}"
    assert st["g_m4_sat"] > 0.25, f"expected active g_m4_sat, got {st['g_m4_sat']}"

    # 1. Offline evaluator hardcoding gm4=0.0 MUST fail closed on METAR_ONLY_NO_SAT and FULL_SAT
    for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        with pytest.raises(ContractError, match=f"g4_m4_gate_parity_breach:{mode}"):
            seb_p1.assert_g4_materializer_m4_parity(
                artifact=v27,
                evidence_mode=mode,
                offline_m4_gate=0.0,
                live_seb_state=st,
            )

    # 2. Missing gate key in seb_state with require_present=True MUST fail closed
    st_missing = {k: v for k, v in st.items() if k != "g_m4_nosat"}
    with pytest.raises(ContractError, match="seb_p1_m4_gate_missing:METAR_ONLY_NO_SAT:g_m4_nosat"):
        seb_p1.resolve_canonical_m4_gate(
            v27, evidence_mode="METAR_ONLY_NO_SAT", seb_state=st_missing, require_present=True
        )

    # 3. Canonical resolver passes G4 guard and proves gm4=0.0 causes real probability drift vs live
    ordered, intervals, prior = _sample_ladder()
    live_kwargs = seb_p1.build_canonical_infer_kwargs(
        artifact=v27,
        station_id="KATL",
        event_date="2026-12-15",
        evidence_mode="METAR_ONLY_NO_SAT",
        ordered_buckets=ordered,
        bucket_intervals_c=intervals,
        prior_p0=prior,
        p0_mu_c=20.0,
        excluded_indices=[],
        seb_state=st,
        rmax_c=14.2,
        cool_from_peak_c=0.0,
        hours_since_peak=0.0,
        require_m4_gate_present=True,
    )
    assert live_kwargs["m4_convergence_gate"] == pytest.approx(st["g_m4_nosat"], abs=0.0)
    assert (
        seb_p1.assert_g4_materializer_m4_parity(
            artifact=v27,
            evidence_mode="METAR_ONLY_NO_SAT",
            offline_m4_gate=live_kwargs["m4_convergence_gate"],
            live_seb_state=st,
        )
        == st["g_m4_nosat"]
    )

    res_live = seb_p1.infer(**live_kwargs)
    res_buggy_zero = seb_p1.infer(**{**live_kwargs, "m4_convergence_gate": 0.0})
    max_dp_seb = max(abs(a - b) for a, b in zip(res_live["canonical_pseb_vec"], res_buggy_zero["canonical_pseb_vec"]))
    assert max_dp_seb > 0.005, f"expected measurable drift when dropping g_m4_nosat, got {max_dp_seb}"
    assert res_live["m4_convergence_gate"] == pytest.approx(st["g_m4_nosat"], abs=1e-6)


def test_g4_materializer_code_contract_matches_canonical_infer_kwargs() -> None:
    """Verify mos_bayes_materializer.py assembly mirrors build_canonical_infer_kwargs across both modes."""
    src = Path(mat.__file__).read_text(encoding="utf-8")
    # Confirm live materializer passes g_m4_sat for FULL_SAT and g_m4_nosat for METAR_ONLY_NO_SAT
    assert "seb_state.get('g_m4_sat' if seb_mode == 'FULL_SAT' else 'g_m4_nosat', 0.0)" in src
    assert "seb_state.get('t_dev_01_c')" in src
    assert "seb_state.get('tau_24h', seb_state['tau'])" in src

    v27 = seb_p1.validate_artifact(
        json.loads(V27_ARTIFACT_PATH.read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )
    st = _build_clear_cold_midday_state(station_id="KATL", hour=11)
    ordered, intervals, prior = _sample_ladder()

    for ev_mode, seb_mode in (("FULL_SAT_MOS", "FULL_SAT"), ("METAR_ONLY_NO_SAT", "METAR_ONLY_NO_SAT")):
        # Exact mirror of mos_bayes_materializer.py:486-569
        mat_m4 = float(st.get("g_m4_sat" if seb_mode == "FULL_SAT" else "g_m4_nosat", 0.0))
        canon_kw = seb_p1.build_canonical_infer_kwargs(
            artifact=v27,
            station_id="KATL",
            event_date="2026-12-15",
            evidence_mode=seb_mode,
            ordered_buckets=ordered,
            bucket_intervals_c=intervals,
            prior_p0=prior,
            p0_mu_c=20.0,
            excluded_indices=[],
            seb_state=st,
            rmax_c=14.2,
            cool_from_peak_c=0.0,
            hours_since_peak=0.0,
            require_m4_gate_present=True,
        )
        assert canon_kw["m4_convergence_gate"] == mat_m4
        assert canon_kw["tau"] == float(st["tau_24h"])
        assert canon_kw["tau_orig"] == float(st["tau"])
        assert canon_kw["t_dev_c"] == float(st["t_dev_01_c"])
        assert canon_kw["phi_mean"] == list(st["phi_29"])
        assert canon_kw["x_scale_ua"] == list(st["x_scale_v12"])
        res_canon = seb_p1.infer(**canon_kw)
        assert res_canon["evidence_mode"] == seb_mode
        assert res_canon["m4_convergence_gate"] == pytest.approx(mat_m4, abs=1e-6)


def test_build_live_seb_state_default_does_not_trigger_recursive_gear_history(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default build_live_seb_state() must run once (no 17x recursion) and omit retired rho_gear_seq."""
    c24 = [10.0 + 8.0 * math.exp(-((h - 14.5) ** 2) / 18.0) for h in range(24)]
    fc = [
        {"temp_c": c24[h], "sw": 400.0 if 7 <= h <= 17 else 0.0, "cloud_pct": 25.0, "dew_c": c24[h] - 6.0, "rh_pct": 55.0}
        for h in range(24)
    ]
    matched = {}
    all_reps = []
    for h in range(6, 17):
        rec = _make_report(
            f"METAR EGLL 15{h:02d}50Z 25010KT 9999 SCT030 {int(round(c24[h]))}/08 Q1016",
            datetime(2026, 12, 15, h, 50, tzinfo=timezone.utc),
            f"obs_{h}",
        )
        matched[h] = rec
        all_reps.append(rec)

    orig_fn = seb_p1.build_live_seb_state
    calls = 0

    def _counting_wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return orig_fn(*args, **kwargs)

    monkeypatch.setattr(seb_p1, "build_live_seb_state", _counting_wrapper)

    st_default = seb_p1.build_live_seb_state(
        station_id="EGLL",
        event_date="2026-12-15",
        tz_name="Europe/London",
        hour=16,
        c_nat_24h=c24,
        matched_reports=matched,
        forecast_by_hour=fc,
        swobs_by_hour={h: 380.0 for h in range(7, 17)},
        running_max_c=18.0,
        cooling_from_peak_c=1.0,
        hours_since_peak=2.0,
        yday_err_c=0.0,
        shape_spread_c=0.5,
        latest_report=matched[16],
        all_settling_reports=all_reps,
    )
    assert calls == 1, f"expected 1 call without gear recursion, got {calls}"
    assert "rho_gear_seq_full" not in st_default
    assert "rho_gear_seq_metar" not in st_default

    # Legacy opt-in (_include_gear_history=True) remains intact for historical v8/v9 tests
    calls = 0
    st_legacy = seb_p1.build_live_seb_state(
        station_id="EGLL",
        event_date="2026-12-15",
        tz_name="Europe/London",
        hour=16,
        c_nat_24h=c24,
        matched_reports=matched,
        forecast_by_hour=fc,
        swobs_by_hour={h: 380.0 for h in range(7, 17)},
        running_max_c=18.0,
        cooling_from_peak_c=1.0,
        hours_since_peak=2.0,
        yday_err_c=0.0,
        shape_spread_c=0.5,
        latest_report=matched[16],
        all_settling_reports=all_reps,
        _include_gear_history=True,
    )
    assert calls > 1
    assert len(st_legacy["rho_gear_seq_full"]) == 11
    assert len(st_legacy["rho_gear_seq_metar"]) == 11


def test_tdev01_defensive_clamp_enforces_running_max_minus_cooling_invariant() -> None:
    """t_dev_01_c must never exceed clamped t_dev_c when cooling_from_peak_c implies a cooler latest temp."""
    c24 = [15.0 + 8.0 * math.exp(-((h - 14.5) ** 2) / 18.0) for h in range(24)]
    fc = [
        {"temp_c": c24[h], "sw": 500.0 if 7 <= h <= 17 else 0.0, "cloud_pct": 10.0, "dew_c": 10.0, "rh_pct": 50.0}
        for h in range(24)
    ]
    # Stale 16-cat sub-degree report shows 23.0°C, while external cooling implies latest temp is 20.5°C
    r_stale_warm = _make_report(
        "METAR KMIA 151553Z 12010KT 10SM CLR 23/12 A3010 RMK AO2 T02300120",
        datetime(2026, 12, 15, 15, 53, tzinfo=timezone.utc),
        "obs_warm",
    )
    st = seb_p1.build_live_seb_state(
        station_id="KMIA",
        event_date="2026-12-15",
        tz_name="America/New_York",
        hour=15,
        c_nat_24h=c24,
        matched_reports={15: r_stale_warm},
        forecast_by_hour=fc,
        swobs_by_hour={h: 500.0 for h in range(7, 16)},
        running_max_c=23.0,
        cooling_from_peak_c=2.5,
        hours_since_peak=0.5,
        yday_err_c=0.0,
        shape_spread_c=0.5,
        latest_report=r_stale_warm,
        all_settling_reports=[r_stale_warm],
    )
    assert st["t_obs_c"] == pytest.approx(20.5, abs=1e-4)
    assert st["t_dev_01_c"] is not None
    assert st["t_dev_01_c"] <= st["t_dev_c"] + 1e-6
    assert st["t_dev_01_c"] == pytest.approx(st["t_dev_c"], abs=1e-5)
