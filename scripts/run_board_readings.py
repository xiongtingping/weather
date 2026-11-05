#!/usr/bin/env python3
"""The board-readings job's entry: ``bayes_basket_target.board_readings`` with
the probability history read whole.

Charter 284 补记三 (2026-11-05, user 「按这个原则改」): envelopes and the bridge
history go cold three event days after their day, and the readings' windows
(seats 45 days, traded calibration since 09-06, valuation 28) reach far past
that.  The package may not reach for the cold tier (charter 238), so the job
attaches it here, on each reading's connection.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import board_readings  # noqa: E402
from scripts.ssot_cold_offload import ENVELOPE_HISTORY_TABLES, attach_cold_history  # noqa: E402


def _with_history(conn) -> None:  # noqa: ANN001
    attach_cold_history(conn, ENVELOPE_HISTORY_TABLES)


if __name__ == "__main__":
    raise SystemExit(board_readings.main(sys.argv[1:], prepare=_with_history))
