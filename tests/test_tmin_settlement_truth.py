"""Unit tests for Charter-276 Daily `T_min` settlement truth & cold-spike guard."""
from __future__ import annotations

from bayes_basket_target.tmin_settlement_truth import (
    celsius_to_settled_integer,
    compute_station_day_tmin_summary,
    is_routine_metar_report,
    match_polymarket_bucket_label,
    parse_polymarket_temp_bucket_bounds_c,
    qualifying_observation_temperature_c,
    round_half_up_int,
)


def test_polymarket_official_rounding_worked_examples() -> None:
    # Exact worked examples quoted verbatim from Polymarket Amsterdam (C) & NYC (F) rules:
    assert round_half_up_int(13.9) == 14
    assert round_half_up_int(17.4) == 17
    assert round_half_up_int(16.5) == 17
    assert round_half_up_int(-1.7) == -2
    assert round_half_up_int(-8.5) == -8

    assert celsius_to_settled_integer(18.3, "F") == 65   # 64.94°F -> 65°F
    assert celsius_to_settled_integer(17.8, "F") == 64   # 64.04°F -> 64°F
    assert celsius_to_settled_integer(19.0, "F") == 66   # 66.20°F -> 66°F
    assert celsius_to_settled_integer(-22.5, "F") == -8  # -8.50°F -> -8°F


def test_routine_filter_and_rmk_vs_body_extraction() -> None:
    assert is_routine_metar_report("METAR RJTT 282100Z 34008KT 9999 FEW030 03/M04 Q1022") is True
    assert is_routine_metar_report("RJTT 282130Z 34008KT 9999 FEW030 02/M04 Q1022") is True
    assert is_routine_metar_report("SPECI RJTT 282115Z 34015KT 9999 FEW030 01/M05 Q1022") is False

    # Sub-degree RMK T10171022 == -1.7°C overrides whole-degree M02
    assert qualifying_observation_temperature_c(
        "KLGA 291151Z 31011KT 10SM CLR M02/M02 A3012 RMK AO2 SLP201 T10171022"
    ) == (-1.7, 0.1)
    # Whole-degree body fallback when RMK T-group absent
    assert qualifying_observation_temperature_c(
        "ZSPD 282200Z 32004MPS CAVOK M01/M04 Q1028 NOSIG"
    ) == (-1.0, 1.0)


def test_bimodal_overturn_and_cold_spike_quarantine() -> None:
    obs = [
        # Morning radiative low at 06:00 UTC (06:00 London): 4°C
        {"valid_utc": "2026-12-20T06:00:00Z", "raw_text": "EGLC 200600Z 24005KT 9999 FEW020 04/02 Q1015"},
        # Unphysical -6°C single-frame glitch at 06:30 UTC (-10°C sudden drop)
        {"valid_utc": "2026-12-20T06:30:00Z", "raw_text": "EGLC 200630Z 24005KT 9999 FEW020 M06/02 Q1015"},
        # Next routine METAR at 07:00 UTC bounces right back to 5°C -> quarantines 06:30 glitch
        {"valid_utc": "2026-12-20T07:00:00Z", "raw_text": "EGLC 200700Z 24006KT 9999 FEW020 05/02 Q1015"},
        # Midday warm plateau: 9°C
        {"valid_utc": "2026-12-20T13:00:00Z", "raw_text": "EGLC 201300Z 26010KT 9999 SCT030 09/03 Q1016"},
        # Evening frontal drop at 23:20 UTC: 2°C (genuinely undercuts morning 4°C!)
        {"valid_utc": "2026-12-20T23:20:00Z", "raw_text": "EGLC 202320Z 35012KT 9999 CLR 02/M01 Q1024"},
        # Next routine report confirms 2°C (no bounce -> not a spike)
        {"valid_utc": "2026-12-20T23:50:00Z", "raw_text": "EGLC 202350Z 35011KT 9999 CLR 02/M01 Q1025"},
        # SPECI at 01°C ignored by Charter 276
        {"valid_utc": "2026-12-20T23:55:00Z", "raw_text": "SPECI EGLC 202355Z 35014KT 9999 CLR 01/M02 Q1025"},
    ]
    summary = compute_station_day_tmin_summary(
        obs,
        settlement_timezone="Europe/London",
        settlement_unit="C",
        apply_cold_spike_guard=True,
    )
    assert summary is not None
    assert summary["quarantined_cold_spikes"] == 1
    assert summary["settled_tmin_int"] == 2
    assert summary["am_min_int"] == 4
    assert summary["pm_min_int"] == 2
    assert summary["win_window"] == "PM_EVENING"
    assert summary["overturned_after_10h"] is True
    assert summary["overturn_drop_int"] == 2

    buckets = ["1°C or below", "2°C", "3°C", "4°C", "5°C or higher"]
    assert match_polymarket_bucket_label(summary["settled_tmin_int"], buckets) == "2°C"

    # Verify exact Celsius geometry partition (contiguous, non-overlapping, covering (-inf, +inf))
    c_bounds = [parse_polymarket_temp_bucket_bounds_c(b) for b in buckets]
    assert all(b is not None for b in c_bounds)
    assert c_bounds[0] == (-float("inf"), 1.5, "C")
    assert c_bounds[1] == (1.5, 2.5, "C")
    assert c_bounds[-1] == (4.5, float("inf"), "C")

    f_buckets = ["33°F or below", "34°F to 35°F", "36°F to 37°F", "38°F or higher"]
    f_bounds = [parse_polymarket_temp_bucket_bounds_c(b) for b in f_buckets]
    assert all(b is not None for b in f_bounds)
    for idx in range(len(f_bounds) - 1):
        assert abs(f_bounds[idx][1] - f_bounds[idx + 1][0]) < 1e-12
