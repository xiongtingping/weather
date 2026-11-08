"""The combined forward-inbox cap covers what each inbox may hold
(2026-11-08: a literal 256 under the two three-day caps failed every
production cycle once the official capture filled every station's D+2)."""

from bayes_basket_target import production_worker as w
from bayes_basket_target.fleet import expected_station_count


def test_the_combined_cap_admits_two_full_three_day_inboxes() -> None:
    per_inbox = expected_station_count() * 3
    assert w.MAX_REPUBLISHER_INBOX_PACKETS == per_inbox
    assert w.MAX_COMBINED_FORWARD_INBOX_PACKETS >= 2 * per_inbox
    # the 11-08 shape: 124 republisher + 143 official packets
    assert 124 + 143 <= w.MAX_COMBINED_FORWARD_INBOX_PACKETS
