"""Unit tests for Sub-lane A asymmetric cold-shift solar-progress gate (A1a, min_tau_neg_a=0.25)."""
from __future__ import annotations

import json
from pathlib import Path

from bayes_basket_target import obs_vs_fc_shift_lane as L
from bayes_basket_target import strategy_lanes

ROOT = Path(__file__).resolve().parents[1]


def test_sublane_a_cold_shift_solar_tau_refusal_asymmetric_behavior() -> None:
    """A1a: z < 0 requires tau >= 0.25 (fallback h >= 11); z >= 0 is completely exempt."""
    # Warm shifts (z > 0) and neutral control (z == 0) are never blocked at any early tau
    for z in (0, 1, 2):
        assert L.sublane_a_cold_shift_solar_tau_refusal(
            zone=z, local_hour=9, tau=0.12, min_tau_neg_a=0.25
        ) is None
        assert L.sublane_a_cold_shift_solar_tau_refusal(
            zone=z, local_hour=9, tau=None, min_tau_neg_a=0.25
        ) is None

    # Cold shifts (z < 0) below 0.25 are deferred
    for z in (-1, -2):
        assert L.sublane_a_cold_shift_solar_tau_refusal(
            zone=z, local_hour=10, tau=0.18, min_tau_neg_a=0.25
        ) == "cold_shift_tau_too_early:0.180<0.25"
        assert L.sublane_a_cold_shift_solar_tau_refusal(
            zone=z, local_hour=10, tau=0.249, min_tau_neg_a=0.25
        ) == "cold_shift_tau_too_early:0.249<0.25"
        # At or above 0.25 -> allowed
        assert L.sublane_a_cold_shift_solar_tau_refusal(
            zone=z, local_hour=11, tau=0.25, min_tau_neg_a=0.25
        ) is None
        assert L.sublane_a_cold_shift_solar_tau_refusal(
            zone=z, local_hour=11, tau=0.258, min_tau_neg_a=0.25
        ) is None
        # Missing tau -> safe fallback >= 11h
        assert L.sublane_a_cold_shift_solar_tau_refusal(
            zone=z, local_hour=10, tau=None, min_tau_neg_a=0.25
        ) == "cold_shift_tau_missing_before_h11"
        assert L.sublane_a_cold_shift_solar_tau_refusal(
            zone=z, local_hour=11, tau=None, min_tau_neg_a=0.25
        ) is None

    # Disabled cleanly when min_tau_neg_a is None or <= 0
    assert L.sublane_a_cold_shift_solar_tau_refusal(
        zone=-2, local_hour=9, tau=0.12, min_tau_neg_a=None
    ) is None
    assert L.sublane_a_cold_shift_solar_tau_refusal(
        zone=-2, local_hour=9, tau=0.12, min_tau_neg_a=0.0
    ) is None


def test_cold_shift_tau_refusal_does_not_lock_hour() -> None:
    """Deferred cold-shift refusals must NOT lock the hour so :30 / next-hour frames re-evaluate."""
    assert "cold_shift_tau_too_early" not in L._STRATEGY_LOCK_REFUSAL_PREFIXES
    assert "cold_shift_tau_missing_before_h11" not in L._STRATEGY_LOCK_REFUSAL_PREFIXES


def test_production_config_and_defaults_enable_a1a() -> None:
    """Both defaults and production strategy_lanes_v1.json pin min_tau_pos_a=min_tau_neg_a=0.35 under v35."""
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["min_tau_neg_a"] == 0.35
    doc = json.loads((ROOT / "config" / "trading" / "strategy_lanes_v1.json").read_text())
    cfg = doc["lanes"]["obs_vs_fc_shift"]
    assert cfg["min_tau_neg_a"] == 0.35
    assert cfg["min_tau_pos_a"] == 0.35
    assert cfg["max_tau_a"] == 0.5
