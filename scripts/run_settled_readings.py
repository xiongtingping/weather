#!/usr/bin/env python3
"""The settled-day readings' entry: ``estimate_hit_readings`` or
``first_forecast_readings`` with envelopes and market books read whole.

2026-11-10 (user 「全部搬走」): market books stay hot one event day, envelopes
three, and these readings judge settled station-days (and re-judge them when
a truth or a method arrives late).  The package may not reach for the cold
tier (charter 238), so the job attaches it here, as ``run_board_readings``
does.  Until now both read the hot SSOT only and lost the envelopes of any
day re-judged past the three-day window.

usage: scripts/run_settled_readings.py estimate_hit_readings|first_forecast_readings
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.ssot_cold_offload import BOOK_HISTORY_TABLES, attach_cold_history  # noqa: E402

READINGS = ("estimate_hit_readings", "first_forecast_readings")


def _with_history(conn) -> None:  # noqa: ANN001
    attach_cold_history(conn, BOOK_HISTORY_TABLES)


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in READINGS:
        print(f"usage: run_settled_readings.py {'|'.join(READINGS)}", file=sys.stderr)
        return 2
    importlib.import_module(f"bayes_basket_target.{argv[0]}").main(prepare=_with_history)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
