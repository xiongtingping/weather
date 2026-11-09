"""The deterministic capture's whole-pass clock (2026-11-09 timeout_killed).

Twelve products' own budgets plus their deadline margins sum past the
hosted 1800 s timeout; the pass clock must keep the worst case inside it.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "capture_deterministic_forward", ROOT / "scripts" / "capture_deterministic_forward.py")
CAP = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CAP)

HOSTED_TIMEOUT_SEC = 1800.0


def _budget(product: str) -> float:
    from bayes_basket_target.regional_point_lane import NATIVE_DETERMINISTIC_PRODUCTS

    return CAP.NATIVE_BUDGET_OVERRIDE_SEC.get(product, (
        CAP.NATIVE_BUDGET_SEC_PER_PRODUCT
        if product in NATIVE_DETERMINISTIC_PRODUCTS else CAP.BUDGET_SEC_PER_PRODUCT))


def test_every_product_running_to_its_deadline_ends_inside_the_hosted_timeout():
    elapsed = 0.0
    for product in CAP.PRODUCTS:
        seconds = CAP.product_seconds(_budget(product), elapsed)
        if seconds is None:
            break
        elapsed += seconds + CAP.DEADLINE_MARGIN_SEC  # each runs into its deadline
    assert elapsed <= CAP.PASS_BUDGET_SEC
    assert CAP.PASS_BUDGET_SEC + 120.0 < HOSTED_TIMEOUT_SEC  # physics skip and shadow


def test_without_the_pass_clock_the_worst_case_would_pass_the_kill():
    worst = sum(_budget(p) + CAP.DEADLINE_MARGIN_SEC for p in CAP.PRODUCTS)
    assert worst > HOSTED_TIMEOUT_SEC


def test_a_product_gets_its_own_budget_while_the_clock_has_room():
    assert CAP.product_seconds(120.0, 0.0) == 120.0


def test_the_last_product_is_cut_to_what_is_left_and_then_not_started():
    assert CAP.product_seconds(240.0, 1100.0) == CAP.PASS_BUDGET_SEC - 1100.0 - 60.0
    assert CAP.product_seconds(120.0, CAP.PASS_BUDGET_SEC - 100.0) is None
