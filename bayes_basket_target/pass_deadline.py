"""One wall clock for a capture pass, checked where the requests are.

A capture lane's per-pass seconds budget is checked between units of work
-- between station-days, between runs -- and one unit is many ranged
requests, each retrying against an ``httpx`` timeout that is a
BETWEEN-BYTES bound, not a total.  A mirror that trickles never trips it.
Measured 2026-09-10 on the MSM lane: a SUCCESSFUL pass took 16m59s at 0%
CPU, and the same lane's clock read ``timeout_killed`` at its 1,800-second
subprocess budget having written nothing.  A bound between fetches does not
bound a fetch.

So the deadline lives here, armed once per pass, and the archive clients
check it before each request and before each retry -- never mid-response,
so a request that has started is allowed to finish and nothing is left
half read.  What is unreached is simply still missing, which the next pass
plans again.

Thread-local: a capture process arms it once and exits, and a test or a
caller in another thread is never bounded by somebody else's clock.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .contracts import ContractError


class PassDeadlineExceeded(ContractError):
    """The pass ran out of wall clock inside a fetch, not between them.

    Not a fault.  A caller reports it as a spent budget, never beside
    network failures -- that would make a healthy lane read as a failing
    one -- and stops, because continuing hands the next unit a clock that is
    already gone.
    """


_DEADLINE_LOCAL = threading.local()


@contextmanager
def pass_deadline(seconds: float | None) -> Iterator[None]:
    """Bound every request this thread issues by one wall clock."""

    previous = getattr(_DEADLINE_LOCAL, "deadline", None)
    _DEADLINE_LOCAL.deadline = (
        None if seconds is None else time.monotonic() + float(seconds)
    )
    try:
        yield
    finally:
        _DEADLINE_LOCAL.deadline = previous


def set_pass_deadline(seconds: float | None) -> None:
    """Arm the deadline for this thread without wrapping the caller in a block.

    A ``with`` around a whole ``main`` would re-indent working code to bound
    it, and re-indenting working code is how a bounding change becomes a
    behaviour change.  A one-shot capture process arms this once and exits.
    """

    _DEADLINE_LOCAL.deadline = (
        None if seconds is None else time.monotonic() + float(seconds)
    )


def deadline_spent() -> bool:
    deadline = getattr(_DEADLINE_LOCAL, "deadline", None)
    return deadline is not None and time.monotonic() >= deadline


def seconds_left() -> float | None:
    """What the caller has left, so a receipt can say it stopped for time."""

    deadline = getattr(_DEADLINE_LOCAL, "deadline", None)
    return None if deadline is None else deadline - time.monotonic()


__all__ = [
    "PassDeadlineExceeded",
    "deadline_spent",
    "pass_deadline",
    "seconds_left",
    "set_pass_deadline",
]


# The writer lease.  The resident admits one SSOT writer at a time and hands
# the slot to the hosted sweeps between production cycles, so however long a
# sweep runs is how long production waits.  Each sweep used to size its own
# pass from its own constants (900s, 1200s, 1500s), each one patched after
# the incident it caused, and nothing at the scheduler said what a slot may
# cost.  The resident now says it, once, in this environment variable when it
# starts a sweep; a lane with a pass budget clamps to it here and asks for
# the next pass with ``hosted_sweep:continue`` when work is left.
WRITER_LEASE_ENV = "PM_WRITER_LEASE_SEC"
# The line a sliced sweep prints when it stopped inside its lease with work
# left; the resident brings it due again after a short delay instead of its
# whole interval.  The daemon and the paper ledger spell the same line.
HOSTED_SWEEP_CONTINUE_MARKER = "hosted_sweep:continue"
# The line a capture prints when it stopped because it could not take the
# SSOT write lock.  Distinct from the continue marker because the two say
# opposite things about the pass: continue means "I did my slice and there
# is more", this means "I did none of it and the reason was not mine".  The
# resident records it as its own last_state -- so the lane reads blocked on
# the board and its COMPLETION stamp does not advance -- and brings it due
# again after the short delay, which is safe here and nowhere else: a
# capture is writer-turn exempt, so retrying it soon takes no turn from
# production, and it stops at its first blocked write rather than spending
# the network it cannot store.
HOSTED_SWEEP_WRITE_BLOCKED_MARKER = "hosted_sweep:write_blocked"


def announce_write_blocked(detail: str) -> None:
    """Say the pass stopped on the write lock, in the two places it is read.

    The human line is for whoever opens the sweep's output tail; the marker
    is for the resident.  Spelled together here so a lane cannot print one
    without the other -- a lane that says it was blocked but omits the
    marker reads as a clean, empty, successful pass.
    """

    print(f"  写锁挡下，本轮停在：{detail}")
    print(HOSTED_SWEEP_WRITE_BLOCKED_MARKER)


#: The SSOT's WAL ceiling (``resource_bounds.MAX_TARGET_WAL_BYTES``), raised
#: before a pass writes anything.  It is a moment, not a defect: the WAL is
#: pinned by a long reader and the resident truncates it once the reader lets
#: go, so a pass refused here is blocked the way a busy write lock blocks it.
_WAL_CEILING_TAIL = "target_database_wal_bytes_exceeded"


def output_names_wal_ceiling(text: str) -> bool:
    """Did a dead sweep die on the SSOT's WAL ceiling?

    2026-10-27: settlement_truth was refused at 08:19Z on a WAL over 512 MiB,
    recorded as ``failed``, and so waited its whole three-hour interval --
    truth for every closed day held back -- while the WAL was back under
    200 MiB within the hour.
    """

    return _WAL_CEILING_TAIL in str(text or "")


def writer_lease_seconds(default: float) -> float:
    """``default`` clamped to the writer lease the resident granted, if any.

    Unset, empty or unparsable means "no lease" -- a pass run by hand keeps
    its own budget -- and a lease below zero is refused the same way.
    """

    raw = os.environ.get(WRITER_LEASE_ENV, "").strip()
    if not raw:
        return float(default)
    try:
        lease = float(raw)
    except ValueError:
        return float(default)
    if lease <= 0.0:
        return float(default)
    return min(float(default), lease)


_REPO_ROOT = Path(__file__).resolve().parents[1]
#: Where a pass about to be killed leaves its threads' stacks.
STALL_DUMP_DIR = _REPO_ROOT / "data" / "runtime" / "stall_dumps"


def report_stall_before_kill(
    lane: str, *, hosted_timeout_sec: float = 1800.0, margin_sec: float = 120.0,
) -> threading.Timer:
    """Say where the pass is stuck shortly before the host kills it.

    2026-11-10: two capture lanes read ``timeout_killed`` with nothing in the
    kept 300-character tail but the shell's ``Terminated`` line -- the ICON-EU
    pass had printed nothing after its start line, so no reader could tell
    a hung fetch from a held lock or a swapping import.  A daemon timer,
    ``margin_sec`` before the hosted timeout, writes every thread's stack to
    ``STALL_DUMP_DIR/<lane>.txt`` and prints one line naming the main
    thread's innermost frame in this repository.  It never stops the pass;
    a pass that finishes first never fires it.
    """

    def fire() -> None:
        try:
            frames = sys._current_frames()  # noqa: SLF001 -- diagnostics only
            main = frames.get(threading.main_thread().ident)
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            text = [f"{lane} {stamp}"]
            for ident, frame in frames.items():
                text.append(f"--- thread {ident}")
                text.extend(traceback.format_stack(frame))
            STALL_DUMP_DIR.mkdir(parents=True, exist_ok=True)
            (STALL_DUMP_DIR / f"{lane}.txt").write_text("\n".join(text), encoding="utf-8")
            where = "?"
            if main is not None:
                root = str(_REPO_ROOT)
                own = [f for f in traceback.extract_stack(main) if f.filename.startswith(root)]
                last = own[-1] if own else traceback.extract_stack(main)[-1]
                where = f"{os.path.relpath(last.filename, root)}:{last.lineno} {last.name}"
            print(f"[{stamp}] 将被强杀：主线程停在 {where}（全栈 stall_dumps/{lane}.txt）",
                  file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001 -- a diagnostic never fails the pass
            pass

    timer = threading.Timer(max(1.0, float(hosted_timeout_sec) - float(margin_sec)), fire)
    timer.daemon = True
    timer.start()
    return timer
