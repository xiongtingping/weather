"""report_stall_before_kill (2026-11-10): a pass about to be killed says where it is stuck."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import pass_deadline as pd  # noqa: E402


def _stuck_here(event: threading.Event) -> None:
    event.wait(10.0)


def test_the_timer_names_the_stuck_frame_and_writes_every_stack(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pd, "STALL_DUMP_DIR", tmp_path)
    released = threading.Event()
    timer = pd.report_stall_before_kill("lane_x", hosted_timeout_sec=0.0, margin_sec=0.0)
    threading.Timer(1.8, released.set).start()  # the timer fires at its 1 s floor
    _stuck_here(released)
    timer.join(3.0)
    err = capsys.readouterr().err
    assert "将被强杀" in err and "_stuck_here" in err and "stall_dumps/lane_x.txt" in err
    assert "_stuck_here" in (tmp_path / "lane_x.txt").read_text(encoding="utf-8")


def test_a_pass_that_finishes_first_never_fires(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pd, "STALL_DUMP_DIR", tmp_path)
    timer = pd.report_stall_before_kill("lane_y", hosted_timeout_sec=3600.0)
    assert timer.daemon and timer.is_alive()
    timer.cancel()
    time.sleep(0.05)
    assert not (tmp_path / "lane_y.txt").exists() and "将被强杀" not in capsys.readouterr().err
