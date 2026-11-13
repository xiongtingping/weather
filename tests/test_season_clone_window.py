"""Charter 62 boundary clones only for the next few days (2026-11-13, user 「两个都做」)."""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import native_ensemble_oos as oos  # noqa: E402
from bayes_basket_target.station_season import season_bins_for_window  # noqa: E402


def _labels(station: str, at: datetime) -> tuple[str, ...]:
    return season_bins_for_window(station, *oos.serve_label_window(at))


def test_a_month_before_the_boundary_emits_one_label():
    # KLGA reads DESCENT through November and TROUGH from December.
    at = datetime(2026, 11, 13, 1, 0, tzinfo=timezone.utc)
    assert _labels("KLGA", at) == ("DESCENT",)


def test_the_new_label_is_cloned_in_time_for_every_event_out_to_d_plus_2():
    for hours_before in range(0, 24 * 3 + 1, 6):
        at = datetime(2026, 12, 1, tzinfo=timezone.utc) - timedelta(hours=hours_before)
        assert "TROUGH" in _labels("KLGA", at), hours_before
        assert "DESCENT" in _labels("KLGA", at)  # today's label still served first
    # D+2 of an emission the day before the boundary is past it.
    start, end = oos.serve_label_window(datetime(2026, 11, 29, 23, 0, tzinfo=timezone.utc))
    assert date.fromisoformat(end) >= date(2026, 11, 29) + timedelta(days=3)


def test_the_window_is_the_lead_not_the_validity():
    start, end = oos.serve_label_window(datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc))
    assert (start, end) == ("2026-11-12", "2026-11-17")
    assert oos.SEASON_CLONE_LEAD_DAYS < oos.DEFAULT_VALID_DAYS
