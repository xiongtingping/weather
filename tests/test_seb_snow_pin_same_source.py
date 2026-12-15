#!/usr/bin/env python3
"""The SEB-BSM board's G6/R11 snow-melt state and P1 phi[22] share one definition (no latch, same band)."""
from __future__ import annotations

import math

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.seb_bsm import gates_regimes, seb_physics


def test_p1_and_board_import_the_same_snow_pin_function():
    assert seb_p1.snow_melt_pin_strength is seb_physics.snow_melt_pin_strength
    assert gates_regimes.snow_melt_pin_strength is seb_physics.snow_melt_pin_strength


def test_snow_pin_definition_band_and_strength():
    f = seb_physics.snow_melt_pin_strength
    assert f(-3.0, True, True) == 0.0          # below the melt band: no pin (EPWA 09:00, -3°C)
    assert f(3.5, True, True) == 0.0           # above the band
    assert f(0.3, False, True) == 0.0          # no frozen weather seen today
    assert f(0.3, True, True) == 1.0
    assert math.isclose(f(-2.0, True, False), 0.65 * math.exp(-((-2.3 / 1.8) ** 2)))
    assert f(None, True, True) == 0.0


def test_r11_prior_has_no_near_zero_bonus_without_snow_evidence():
    src = open(gates_regimes.__file__, encoding="utf-8").read()
    assert '"R11_SNOW_MELT_ISOTHERMAL": (0.0 if (-3.0 <= max_t_day <= 3.5) else -2.5)' in src
    assert "slope_cph <= 0.35" not in src.split("# G6")[1].split("# G7")[0]  # latch/slope path removed
